import io
import json
import lzma
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import uuid
import zipfile
import zlib
from collections import deque
from contextlib import closing
from datetime import datetime
from pathlib import Path

from flask import Flask, abort, g, jsonify, request, send_file, send_from_directory

BASE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("PM_DB", str(BASE / "data.db")))
FILES_DIR = Path(os.environ.get("PM_FILES", str(BASE / "files")))
SETTINGS_PATH = Path(os.environ.get("PM_SETTINGS", str(BASE / "settings.json")))
FILES_DIR.mkdir(exist_ok=True)

STATUSES = ["geplant", "queue", "gedruckt", "montiert"]
STATUS_IDX = {s: i for i, s in enumerate(STATUSES)}
PRINTED_IDX = STATUS_IDX["gedruckt"]

ERRORS = {
    "object_required": ("Ein JSON-Objekt ist erforderlich.", "A JSON object is required."),
    "integer_required": ("Eine positive Ganzzahl bis 2147483647 ist erforderlich.", "A positive integer up to 2147483647 is required."),
    "link_cycle": ("Unterprojekte dürfen keinen Zyklus bilden.", "Subprojects must not form a cycle."),
    "demand_limit": ("Der Gesamtbedarf überschreitet die sichere Ganzzahlgrenze.", "Total demand exceeds the safe integer limit."),
    "invalid_links": ("Ungültige Projektverknüpfungen im Import.", "Invalid project links in import."),
    "name_required": ("Name fehlt", "Name is required"),
    "invalid_status": ("Ungültiger Status", "Invalid status"),
    "nothing_to_do": ("Keine Änderung angegeben.", "No change requested."),
    "copies_min": ("Kopien müssen >= 1 sein", "Copies must be >= 1"),
    "copies_below_printed": ("Die Kopienanzahl kann nicht kleiner als die bereits gedruckte Anzahl sein.",
                             "Total copies cannot be less than the number already printed."),
    "print_count_invalid": ("Bitte eine gültige Anzahl größer als 0 eingeben.",
                             "Enter a valid quantity greater than 0."),
    "print_count_excess": ("Es sind nur noch {remaining} Kopien offen.",
                            "Only {remaining} copies are still outstanding."),
    "unprint_count_invalid": ("Bitte eine gültige Anzahl gedruckter Kopien angeben.",
                              "Enter a valid number of printed copies."),
    "unprint_count_excess": ("Es sind nur {printed} Kopien als gedruckt erfasst.",
                             "Only {printed} copies are recorded as printed."),
    "not_in_queue": ("Dieses Teil ist nicht in der Warteschlange.",
                     "This part is not in the queue."),
    "project_missing": ("Projekt existiert nicht", "Project does not exist"),
    "project_exists": ("Ein Projekt mit dem Namen \"{name}\" existiert bereits.",
                       "A project named \"{name}\" already exists."),
    "no_file": ("Keine Datei übergeben", "No file provided"),
    "nothing_importable": ("Keine importierbare Datei gefunden", "No importable files found"),
    "batch_invalid": ("Projekt und Kopien müssen gültige positive Ganzzahlen sein.",
                      "Project and copies must be valid positive integers."),
    "batch_limit": ("Importlimit überschritten: maximal 200 Dateien, 2000 ZIP-Einträge, 8 MiB ZIP-Metadaten, 128 MiB pro Modell, 512 MiB entpackt und Kompressionsverhältnis 200:1; kein ZIP64.",
                    "Import limit exceeded: at most 200 files, 2000 ZIP entries, 8 MiB ZIP metadata, 128 MiB per model, 512 MiB expanded and compression ratio 200:1; no ZIP64."),
    "batch_bad_zip": ("Beschädigte oder nicht unterstützte ZIP-Datei", "Corrupt or unsupported ZIP file"),
    "batch_bad_entry": ("Beschädigter, verschlüsselter oder nicht unterstützter ZIP-Eintrag",
                        "Corrupt, encrypted or unsupported ZIP entry"),
    "batch_zip_no_models": ("ZIP enthält keine STL/3MF-Dateien", "ZIP contains no STL/3MF files"),
    "batch_unsupported": ("Nicht unterstützter Dateityp", "Unsupported file type"),
    "batch_empty": ("Leere Datei", "Empty file"),
    "path_missing": ("Pfad existiert nicht: {path}", "Path does not exist: {path}"),
    "bad_zip": ("Ungültige ZIP-Datei (manifest.json fehlt oder ist beschädigt)",
                "Invalid ZIP file (manifest.json missing or corrupt)"),
    "unknown_format": ("Unbekanntes Export-Format", "Unknown export format"),
    "newer_version": ("Export stammt von einer neueren Tool-Version",
                      "Export was created by a newer tool version"),
    "invalid_mode": ("Ungültiger Modus", "Invalid mode"),
    "no_zip": ("Keine ZIP-Datei übergeben", "No ZIP file provided"),
    "spool_booked": ("Spule ist mit gebuchten Teilen verknüpft",
                     "Spool is linked to printed parts"),
    "local_only": ("Diese Funktion ist nur am PC möglich, auf dem der PrintManager läuft.",
                   "This feature is only available on the computer running PrintManager."),
    "slicer_not_configured": ("Kein Slicer konfiguriert. Bitte in den Einstellungen hinterlegen.",
                              "No slicer configured. Please set it in the settings."),
    "slicer_invalid": ("Slicer-Programm nicht gefunden: {path}",
                        "Slicer executable not found: {path}"),
    "slicer_profile_missing": ("Bitte Drucker-, Prozess- und Filamentprofil auswählen.",
                               "Please select printer, process and filament profiles."),
    "slicer_profile_invalid": ("Profil nicht gefunden: {path}",
                                "Profile not found: {path}"),
    "slicer_slice_failed": ("Slicing fehlgeschlagen: {msg}",
                             "Slicing failed: {msg}"),
    "slicer_timeout": ("Slicing hat das Zeitlimit überschritten.",
                        "Slicing timed out."),
}


def terr(key, **kw):
    de, en = ERRORS[key]
    lang = request.accept_languages.best_match(["de", "en"]) or "de"
    return (en if lang == "en" else de).format(**kw)


LOCAL_ADDRS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}


def require_local():
    if (request.remote_addr or "") not in LOCAL_ADDRS:
        abort(403, terr("local_only"))


def load_settings():
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(data):
    SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def detect_slicer():
    bases = [
        os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
        os.environ.get("LOCALAPPDATA"),
    ]
    rel = [
        ("AnycubicSlicerNext", "AnycubicSlicerNext.exe"),
        ("AnycubicSlicer", "AnycubicSlicer.exe"),
    ]
    for base in bases:
        if not base:
            continue
        for folder, exe in rel:
            candidate = Path(base) / folder / exe
            if candidate.is_file():
                return str(candidate)
    return ""


PROFILE_KINDS = ("machine", "process", "filament")


def slicer_exe(settings=None):
    settings = settings if settings is not None else load_settings()
    exe = (settings.get("slicer_path") or "").strip() or detect_slicer()
    return exe if exe and Path(exe).is_file() else ""


def profile_roots():
    exe = slicer_exe()
    base = Path(exe).parent if exe else None
    system = base / "resources" / "profiles" if base else None
    user = Path(os.environ.get("APPDATA", "")) / "AnycubicSlicerNext" / "user"
    return system, user


def list_slicer_profiles():
    system, user = profile_roots()
    found = {k: {} for k in PROFILE_KINDS}
    for kind in PROFILE_KINDS:
        files = []
        if system and system.is_dir():
            files += [p for p in system.glob(f"*/{kind}/*.json")]
        if kind == "filament":
            if user and user.is_dir():
                files += [p for p in user.glob("*/filament/**/*.json")]
        elif user and user.is_dir():
            files += [p for p in user.glob(f"*/{kind}/*.json")]
        for path in files:
            if "backup" in str(path).lower():
                continue
            found[kind][str(path)] = path.stem
    return {kind: [{"name": name, "path": path}
                   for path, name in sorted(found[kind].items(), key=lambda kv: kv[1].lower())]
            for kind in PROFILE_KINDS}


def parse_duration(text):
    parts = re.findall(r"(\d+)\s*([dhms])", text or "")
    if not parts:
        return None
    factors = {"d": 1440, "h": 60, "m": 1, "s": 1 / 60}
    return round(sum(int(n) * factors[u] for n, u in parts), 2)


def profile_dirs(kind):
    system, user = profile_roots()
    dirs = []
    if system and system.is_dir():
        dirs += [d for d in system.glob(f"*/{kind}") if d.is_dir()]
    if user and user.is_dir():
        dirs += [d / kind for d in user.iterdir()
                 if d.is_dir() and "backup" not in d.name.lower() and (d / kind).is_dir()]
        if kind == "filament":
            dirs += [d for d in user.glob(f"*/{kind}/*") if d.is_dir()]
    return dirs


def resolve_profile_chain(path, kind):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return str(path)
    inherits = data.get("inherits")
    if not isinstance(inherits, str) or not inherits:
        return str(path)
    candidates = []
    if Path(inherits).suffix == ".json":
        candidates.append(Path(inherits))
    for d in profile_dirs(kind):
        candidates.append(d / f"{inherits}.json")
    parent = next((c for c in candidates if c.is_file()
                   and Path(c).resolve() != Path(path).resolve()), None)
    if not parent:
        return str(path)
    return str(parent) + ";" + str(path)


def extract_slice_stats(gcode_path):
    text = gcode_path.read_text(encoding="utf-8", errors="ignore")
    minutes = None
    m = re.search(r";\s*estimated printing time \(normal mode\)\s*=\s*(.+)", text)
    if not m:
        m = re.search(r";\s*total estimated time:\s*([^;\r\n]+)", text)
    if m:
        minutes = parse_duration(m.group(1))
    grams = None
    m = re.search(r";\s*total filament used \[g\]\s*=\s*([\d.]+)", text)
    if not m:
        m = re.search(r";\s*filament used \[g\]\s*=\s*([\d.]+)", text)
    if m:
        grams = round(float(m.group(1)), 2)
    return minutes, grams


app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 512 * 1024 * 1024  # 512 MB
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0  # kein Caching, damit Änderungen sofort ankommen


@app.after_request
def no_cache(response):
    if request.path.startswith("/static") or request.path == "/":
        response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(Exception)
def log_error(e):
    from werkzeug.exceptions import HTTPException
    code = getattr(e, "code", None) or 500
    if isinstance(e, HTTPException):
        return jsonify({"error": e.description}), code
    app.logger.exception("Fehler bei %s %s", request.method, request.path)
    return jsonify({"error": str(e)}), code


# ---------------------------------------------------------------- database

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    runs INTEGER NOT NULL DEFAULT 1,
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    child_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    quantity INTEGER NOT NULL CHECK(typeof(quantity) = 'integer' AND quantity > 0),
    UNIQUE(parent_id, child_id),
    CHECK(parent_id != child_id)
);
CREATE INDEX IF NOT EXISTS project_links_child ON project_links(child_id);
CREATE TABLE IF NOT EXISTS spools (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    material TEXT NOT NULL DEFAULT 'PLA',
    color TEXT NOT NULL DEFAULT 'unbekannt',
    color_hex TEXT NOT NULL DEFAULT '#888888',
    label TEXT NOT NULL DEFAULT '',
    total_g REAL NOT NULL DEFAULT 1000,
    remaining_g REAL NOT NULL DEFAULT 1000,
    count INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS parts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    copies INTEGER NOT NULL DEFAULT 1,
    copies_printed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'geplant',
    time_min REAL NOT NULL DEFAULT 0,
    filament_g REAL NOT NULL DEFAULT 0,
    file_path TEXT NOT NULL DEFAULT '',
    web_url TEXT NOT NULL DEFAULT '',
    file_name TEXT NOT NULL DEFAULT '',
    file_stored TEXT NOT NULL DEFAULT '',
    file_size INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 0,
    queue_pos INTEGER,
    spool_id INTEGER REFERENCES spools(id) ON DELETE SET NULL,
    spool_booked_g REAL NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    done_at TEXT
);
"""


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        db.row_factory = sqlite3.Row
        version = db.execute("PRAGMA user_version").fetchone()[0]
        legacy_links = []
        if version < 1:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "project_links" in tables:
                legacy_links = [(r[0], r[1], r[2]) for r in db.execute(
                    "SELECT parent_id, child_id, quantity FROM project_links ORDER BY parent_id, child_id")]
                db.execute("DROP TABLE project_links")
        db.executescript(SCHEMA)
        spool_cols = [r[1] for r in db.execute("PRAGMA table_info(spools)").fetchall()]
        if "count" not in spool_cols:
            db.execute("ALTER TABLE spools ADD COLUMN count INTEGER NOT NULL DEFAULT 1")
        part_cols = [r[1] for r in db.execute("PRAGMA table_info(parts)").fetchall()]
        if "copies_printed" not in part_cols:
            db.execute("ALTER TABLE parts ADD COLUMN copies_printed INTEGER NOT NULL DEFAULT 0")
            db.execute("UPDATE parts SET copies_printed = copies WHERE status IN ('gedruckt', 'montiert')")
        project_cols = [r[1] for r in db.execute("PRAGMA table_info(projects)").fetchall()]
        for col in ("notes", "url"):
            if col not in project_cols:
                db.execute(f"ALTER TABLE projects ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        if "runs" not in project_cols:
            db.execute("ALTER TABLE projects ADD COLUMN runs INTEGER NOT NULL DEFAULT 1")
        if "archived" not in project_cols:
            db.execute("ALTER TABLE projects ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
        if version < 1:
            if legacy_links:
                db.executemany("INSERT INTO project_links (parent_id, child_id, quantity) VALUES (?,?,?)",
                               [(p, c, q) for p, c, q in legacy_links if p != c])
            for parent_id, child_id, quantity in legacy_links:
                if parent_id == child_id:
                    continue
                if not db.execute("SELECT 1 FROM projects WHERE id = ?", (parent_id,)).fetchone() \
                        or not db.execute("SELECT 1 FROM projects WHERE id = ?", (child_id,)).fetchone():
                    db.execute("DELETE FROM project_links WHERE parent_id = ? AND child_id = ?",
                               (parent_id, child_id))
                    continue
                instance_id = copy_project_tree(db, child_id)
                db.execute("UPDATE project_links SET child_id = ? WHERE parent_id = ? AND child_id = ?",
                           (instance_id, parent_id, child_id))
            if legacy_links:
                normalize_all_parts(db)
            db.execute("PRAGMA user_version = 1")


def now():
    return datetime.now().isoformat(timespec="seconds")


def row_to_dict(row):
    return {k: row[k] for k in row.keys()}


def unique_project_name(db, base):
    name, suffix = base, 1
    while db.execute("SELECT 1 FROM projects WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
        suffix += 1
        name = f"{base} ({suffix})"
    return name


def copy_project_tree(db, source_id):
    copies = {}
    pending = [source_id]
    while pending:
        source = pending.pop()
        if source in copies:
            continue
        src = db.execute("SELECT * FROM projects WHERE id = ?", (source,)).fetchone()
        cur = db.execute(
            "INSERT INTO projects (name, description, notes, url, runs, archived, created_at) VALUES (?,?,?,?,?,0,?)",
            (unique_project_name(db, src["name"]), src["description"], src["notes"], src["url"],
             src["runs"], now()),
        )
        new_id = cur.lastrowid
        copies[source] = new_id
        for part in db.execute("SELECT * FROM parts WHERE project_id = ? ORDER BY id", (source,)).fetchall():
            db.execute(
                """INSERT INTO parts (project_id, name, copies, copies_printed, status, time_min, filament_g,
                   file_path, web_url, file_name, file_stored, file_size, priority, queue_pos,
                   spool_id, spool_booked_g, notes, created_at, done_at)
                   VALUES (?,?,?,0,'geplant',?,?,?,?,?,?,?,0,NULL,NULL,0,?,?,NULL)""",
                (new_id, part["name"], part["copies"], part["time_min"], part["filament_g"],
                 part["file_path"], part["web_url"], part["file_name"], part["file_stored"],
                 part["file_size"], part["notes"], now()),
            )
        for edge in db.execute("SELECT child_id FROM project_links WHERE parent_id = ?", (source,)).fetchall():
            if edge["child_id"] not in copies:
                pending.append(edge["child_id"])
    for source, new_id in copies.items():
        for edge in db.execute(
                "SELECT child_id, quantity FROM project_links WHERE parent_id = ?", (source,)).fetchall():
            db.execute("INSERT INTO project_links (parent_id, child_id, quantity) VALUES (?,?,?)",
                       (new_id, copies[edge["child_id"]], edge["quantity"]))
    return copies[source_id]


MAX_DEMAND = 2**53 - 1


def json_object():
    data = request.get_json(force=True)
    if not isinstance(data, dict):
        abort(400, terr("object_required"))
    return data


def positive_integer(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        abort(400, terr("integer_required"))
    if isinstance(value, str) and not re.fullmatch(r"[0-9]+", value):
        abort(400, terr("integer_required"))
    try:
        number = int(value)
    except ValueError:
        abort(400, terr("integer_required"))
    if not 1 <= number <= 2**31 - 1:
        abort(400, terr("integer_required"))
    return number


def project_graph(db):
    projects = {r["id"]: row_to_dict(r) for r in db.execute("SELECT * FROM projects")}
    links = [row_to_dict(r) for r in db.execute("SELECT * FROM project_links ORDER BY parent_id, child_id")]
    children = {pid: [] for pid in projects}
    parents = {pid: [] for pid in projects}
    for link in links:
        children[link["parent_id"]].append(link)
        parents[link["child_id"]].append(link)
    pending = {pid: len(parents[pid]) for pid in projects}
    ready = deque(pid for pid in projects if not pending[pid])
    multiplier = {pid: 0 for pid in projects}
    demand = {pid: 0 for pid in projects}
    order = []
    while ready:
        pid = ready.popleft()
        order.append(pid)
        pr = projects[pid]
        incoming = sum(multiplier[e["parent_id"]] * e["quantity"] for e in parents[pid]) if parents[pid] else 1
        multiplier[pid] = 0 if pr["archived"] else incoming
        demand[pid] = pr["runs"] * multiplier[pid]
        if demand[pid] > MAX_DEMAND:
            abort(400, terr("demand_limit"))
        for edge in children[pid]:
            child = edge["child_id"]
            pending[child] -= 1
            if not pending[child]:
                ready.append(child)
    if len(order) != len(projects):
        abort(400, terr("link_cycle"))
    for part in db.execute("SELECT project_id, copies FROM parts"):
        if part["copies"] * demand[part["project_id"]] > MAX_DEMAND:
            abort(400, terr("demand_limit"))
    return projects, children, parents, demand


def descendant_ids(children, pid):
    found, pending = set(), [pid]
    while pending:
        current = pending.pop()
        if current in found:
            continue
        found.add(current)
        pending.extend(e["child_id"] for e in children[current])
    return found


def descendant_project_ids(db, pid):
    found, pending = {pid}, [pid]
    while pending:
        current = pending.pop()
        for row in db.execute("SELECT child_id FROM project_links WHERE parent_id = ?", (current,)).fetchall():
            if row["child_id"] not in found:
                found.add(row["child_id"])
                pending.append(row["child_id"])
    return found


def delete_project_subtree(db, pid):
    ids = sorted(descendant_project_ids(db, pid))
    marks = ",".join("?" * len(ids))
    file_rows = db.execute(
        f"SELECT file_stored FROM parts WHERE project_id IN ({marks}) AND file_stored != ''", ids).fetchall()
    db.execute(f"DELETE FROM project_links WHERE parent_id IN ({marks}) OR child_id IN ({marks})", ids + ids)
    db.execute(f"DELETE FROM parts WHERE project_id IN ({marks})", ids)
    db.execute(f"DELETE FROM projects WHERE id IN ({marks})", ids)
    return [r["file_stored"] for r in file_rows]


def purge_unreferenced_files(db, stored_names):
    for stored in stored_names:
        if not db.execute("SELECT 1 FROM parts WHERE file_stored = ?", (stored,)).fetchone():
            (FILES_DIR / stored).unlink(missing_ok=True)


def required_copies(part, runs):
    result = max(1, int(part["copies"] or 1)) * runs
    if result > MAX_DEMAND:
        abort(400, terr("demand_limit"))
    return result


def project_runs(db, project_id):
    return project_graph(db)[3].get(project_id, 0)


def compute_part_status(db, part, new_status, runs, required=None):
    if required is None:
        required = required_copies(part, runs)
    printed = part["copies_printed"]
    if new_status != part["status"]:
        if STATUS_IDX[new_status] >= PRINTED_IDX:
            printed = max(printed, required)
        elif STATUS_IDX[part["status"]] >= PRINTED_IDX:
            printed = 0
    queue_pos = part["queue_pos"]
    if new_status == "queue" and part["status"] != "queue":
        m = db.execute("SELECT COALESCE(MAX(queue_pos), 0) m FROM parts").fetchone()
        queue_pos = m["m"] + 1
    elif new_status != "queue":
        queue_pos = None
    done_at = part["done_at"]
    if required > 0 and printed >= required and not done_at:
        done_at = now()
    elif required == 0 or printed < required:
        done_at = None
    return printed, queue_pos, done_at


def apply_part_status(db, part, new_status, runs):
    printed, queue_pos, done_at = compute_part_status(db, part, new_status, runs)
    db.execute(
        "UPDATE parts SET status=?, copies_printed=?, queue_pos=?, done_at=? WHERE id=?",
        (new_status, printed, queue_pos, done_at, part["id"]),
    )


def apply_part_spool(db, part, new_spool_id):
    old_booked = part["spool_booked_g"] or 0.0
    if part["spool_id"] == new_spool_id:
        return
    if part["spool_id"] and old_booked:
        apply_booking(db, part["spool_id"], -old_booked)
    if new_spool_id and old_booked:
        apply_booking(db, new_spool_id, old_booked)
    new_booked = old_booked if new_spool_id else 0.0
    db.execute(
        "UPDATE parts SET spool_id=?, spool_booked_g=? WHERE id=?",
        (new_spool_id, round(max(0.0, new_booked), 3), part["id"]),
    )


def normalize_project_parts(db, project_id, runs):
    parts = db.execute("SELECT * FROM parts WHERE project_id = ?", (project_id,)).fetchall()
    max_pos = db.execute("SELECT COALESCE(MAX(queue_pos), 0) m FROM parts").fetchone()["m"]
    for p in parts:
        required = required_copies(p, runs)
        if required == 0:
            if p["status"] == "queue":
                db.execute("UPDATE parts SET status='geplant', queue_pos=NULL, done_at=NULL WHERE id=?", (p["id"],))
        elif p["copies_printed"] >= required:
            if p["status"] in ("geplant", "queue"):
                db.execute(
                    "UPDATE parts SET status='gedruckt', queue_pos=NULL, done_at=COALESCE(done_at, ?) WHERE id=?",
                    (now(), p["id"]),
                )
        elif p["status"] in ("gedruckt", "montiert"):
            max_pos += 1
            db.execute(
                "UPDATE parts SET status='queue', queue_pos=?, done_at=NULL WHERE id=?",
                (max_pos, p["id"]),
            )


def normalize_all_parts(db):
    for pid, runs in project_graph(db)[3].items():
        normalize_project_parts(db, pid, runs)


def part_with_demand(row, demand):
    part = row_to_dict(row)
    part["effective_runs"] = demand[part["project_id"]]
    part["required_copies"] = required_copies(part, part["effective_runs"])
    return part


def part_totals(parts, demand):
    totals = dict.fromkeys(("parts_count", "copies_total", "copies_done", "time_open", "time_total", "filament_total", "filament_open"), 0)
    for part in parts:
        required = required_copies(part, demand[part["project_id"]])
        done = min(part["copies_printed"], required)
        totals["parts_count"] += 1
        totals["copies_total"] += required
        totals["copies_done"] += done
        totals["time_total"] += required * part["time_min"]
        totals["time_open"] += (required - done) * part["time_min"]
        totals["filament_total"] += required * part["filament_g"]
        totals["filament_open"] += (required - done) * part["filament_g"]
    return totals


def project_details(db):
    projects, children, parents, demand = project_graph(db)
    parts = [row_to_dict(r) for r in db.execute("SELECT * FROM parts")]
    aggregates = {}
    for pid in projects:
        aggregates[pid] = part_totals((p for p in parts if p["project_id"] in descendant_ids(children, pid)), demand)
    result = {}
    for pid, pr in projects.items():
        own = part_totals((p for p in parts if p["project_id"] == pid), demand)
        result[pid] = {**pr, **aggregates[pid], "own_totals": own, "effective_runs": demand[pid],
                       "children": [{"link_id": e["id"], "child_id": e["child_id"], "quantity": e["quantity"],
                                     "name": projects[e["child_id"]]["name"],
                                     "archived": projects[e["child_id"]]["archived"],
                                     "effective_runs": demand[e["child_id"]], **aggregates[e["child_id"]]}
                                    for e in children[pid]],
                       "parents": [{"link_id": e["id"], "parent_id": e["parent_id"], "quantity": e["quantity"],
                                    "name": projects[e["parent_id"]]["name"],
                                    "archived": projects[e["parent_id"]]["archived"]} for e in parents[pid]]}
    return result


# ---------------------------------------------------------------- helpers

def book_amount(filament_g, copies):
    return (filament_g or 0.0) * (copies or 0)


def consume_spool(cursor, sid, grams):
    """Zieht Gramm von einer Spulengruppe (Rest pro Spule × Anzahl)."""
    s = cursor.execute("SELECT total_g, remaining_g, count FROM spools WHERE id = ?", (sid,)).fetchone()
    if not s:
        return
    total, remaining, count = s["total_g"], s["remaining_g"], max(1, s["count"] or 1)
    want = grams
    while want > 0 and (remaining > 0 or count > 1):
        if remaining <= 0:
            count -= 1
            remaining = total
        take = min(want, remaining)
        remaining -= take
        want -= take
    cursor.execute("UPDATE spools SET remaining_g = ?, count = ? WHERE id = ?", (remaining, count, sid))


def return_spool(cursor, sid, grams):
    """Gibt Gramm an eine Spulengruppe zurück; Überschuss wird zu neuen vollen Spulen."""
    s = cursor.execute("SELECT total_g, remaining_g, count FROM spools WHERE id = ?", (sid,)).fetchone()
    if not s:
        return
    total = max(0.0, s["total_g"])
    remaining = max(0.0, s["remaining_g"]) + grams
    count = max(1, s["count"] or 1)
    while remaining > total > 0:
        count += 1
        remaining -= total
    cursor.execute("UPDATE spools SET remaining_g = ?, count = ? WHERE id = ?", (remaining, count, sid))


def apply_booking(cursor, spool_id, delta_g):
    if not spool_id or not delta_g:
        return
    if delta_g > 0:
        consume_spool(cursor, spool_id, delta_g)
    else:
        return_spool(cursor, spool_id, -delta_g)


def safe_filename(name):
    name = os.path.basename(name or "")
    name = re.sub(r'[\\/:*?"<>|]', "_", name).strip()
    return name or "teil"


def save_upload(file):
    ext = Path(file.filename).suffix or ".stl"
    stored = f"{uuid.uuid4().hex}{ext}"
    dest = FILES_DIR / stored
    file.save(dest)
    return stored, safe_filename(Path(file.filename).stem) + ext, dest.stat().st_size


BATCH_MAX_FILES = 200
BATCH_MAX_ENTRIES = 2000
BATCH_MAX_FILE_BYTES = 128 * 1024 * 1024
BATCH_MAX_TOTAL_BYTES = 512 * 1024 * 1024
BATCH_MAX_RATIO = 200
BATCH_MAX_ZIP_METADATA_BYTES = 8 * 1024 * 1024


def check_batch_zip(stream, entry_count):
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(max(0, size - 65577))
    tail = stream.read(65577)
    end = tail.rfind(b"PK\x05\x06")
    if end < 0 or len(tail) - end < 22:
        raise zipfile.BadZipFile
    count = int.from_bytes(tail[end + 10:end + 12], "little")
    metadata_size = int.from_bytes(tail[end + 12:end + 16], "little")
    if (entry_count + count > BATCH_MAX_ENTRIES
            or metadata_size > BATCH_MAX_ZIP_METADATA_BYTES
            or (end >= 20 and tail[end - 20:end - 16] == b"PK\x06\x07")):
        abort(413, terr("batch_limit"))
    stream.seek(0)


def save_batch_stream(stream, original_name, paths, budget):
    base = original_name.replace("\\", "/").rsplit("/", 1)[-1]
    ext = Path(base).suffix
    stored = f"{uuid.uuid4().hex}{ext}"
    dest = FILES_DIR / stored
    paths.append(dest)
    size = 0
    with dest.open("xb") as output:
        while True:
            try:
                chunk = stream.read(64 * 1024)
            except (OSError, lzma.LZMAError) as exc:
                if isinstance(stream, zipfile.ZipExtFile):
                    raise zipfile.BadZipFile(str(exc)) from exc
                raise
            if not chunk:
                break
            size += len(chunk)
            budget[0] += len(chunk)
            if size > BATCH_MAX_FILE_BYTES or budget[0] > BATCH_MAX_TOTAL_BYTES:
                abort(413, terr("batch_limit"))
            output.write(chunk)
    return stored, safe_filename(Path(base).stem) + ext, size


def insert_imported_part(db, project_id, name, copies, file_stored, file_name, file_size):
    cur = db.execute(
        """INSERT INTO parts (project_id, name, copies, copies_printed, status,
           file_name, file_stored, file_size, created_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (project_id, name, copies, 0, "geplant", file_name, file_stored, file_size, now()),
    )
    return cur.lastrowid


# ---------------------------------------------------------------- static

@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


# ---------------------------------------------------------------- projects

@app.get("/api/projects")
def list_projects():
    include_archived = request.args.get("include_archived") == "1"
    only_archived = request.args.get("archived") == "1"
    everything = request.args.get("all") == "1"
    projects = list(project_details(get_db()).values())
    if everything:
        selected = projects
    elif only_archived:
        selected = [p for p in projects if p["archived"]]
    else:
        selected = [p for p in projects if not p["parents"] and (include_archived or not p["archived"])]
    return jsonify(sorted(selected, key=lambda p: (p["created_at"], p["id"]), reverse=True))


@app.post("/api/projects")
def create_project():
    data = json_object()
    name = (data.get("name") or "").strip()
    if not name:
        abort(400, terr("name_required"))
    db = get_db()
    if db.execute("SELECT 1 FROM projects WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
        abort(409, terr("project_exists", name=name))
    runs = positive_integer(data.get("runs", 1))
    cur = db.execute(
        "INSERT INTO projects (name, description, notes, url, runs, archived, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (name, data.get("description", ""), data.get("notes", ""), data.get("url", ""), runs,
         1 if data.get("archived") in (1, True, "1", "true") else 0, now()),
    )
    db.commit()
    return jsonify(row_to_dict(db.execute(
        "SELECT * FROM projects WHERE id = ?", (cur.lastrowid,)).fetchone())), 201


@app.put("/api/projects/<int:pid>")
def update_project(pid):
    data = json_object()
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    row = db.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    if not row:
        abort(404)
    name = (data.get("name") or row["name"]).strip()
    if not name:
        abort(400, terr("name_required"))
    if name.lower() != row["name"].lower() and db.execute(
            "SELECT 1 FROM projects WHERE name = ? COLLATE NOCASE AND id != ?", (name, pid)).fetchone():
        abort(409, terr("project_exists", name=name))
    runs = positive_integer(data.get("runs", row["runs"]))
    archived = 1 if data.get("archived", row["archived"]) in (1, True, "1", "true") else 0
    db.execute(
        "UPDATE projects SET name = ?, description = ?, notes = ?, url = ?, runs = ?, archived = ? WHERE id = ?",
        (name, data.get("description", row["description"]),
         data.get("notes", row["notes"]), data.get("url", row["url"]), runs, archived, pid),
    )
    normalize_all_parts(db)
    db.commit()
    return jsonify(project_details(db)[pid])


@app.delete("/api/projects/<int:pid>")
def delete_project(pid):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    if not db.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
        abort(404)
    stored_files = delete_project_subtree(db, pid)
    normalize_all_parts(db)
    db.commit()
    purge_unreferenced_files(db, stored_files)
    return jsonify({"ok": True})


@app.get("/api/projects/<int:pid>")
def get_project(pid):
    row = get_db().execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    if not row:
        abort(404)
    return jsonify(project_details(get_db())[pid])


@app.post("/api/projects/<int:pid>/subprojects")
def add_subproject(pid):
    data = json_object()
    source_id = positive_integer(data.get("source_id"))
    quantity = positive_integer(data.get("quantity", 1))
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    for project_id in (pid, source_id):
        if not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
            abort(404, terr("project_missing"))
    instance_id = copy_project_tree(db, source_id)
    db.execute("INSERT INTO project_links (parent_id, child_id, quantity) VALUES (?,?,?)",
               (pid, instance_id, quantity))
    normalize_all_parts(db)
    db.commit()
    return jsonify(project_details(db)[pid]), 201


@app.route("/api/projects/<int:pid>/subprojects/<int:link_id>", methods=["PUT", "DELETE"])
def change_subproject(pid, link_id):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    link = db.execute("SELECT * FROM project_links WHERE id = ? AND parent_id = ?", (link_id, pid)).fetchone()
    if not link:
        abort(404)
    stored_files = []
    if request.method == "DELETE":
        stored_files = delete_project_subtree(db, link["child_id"])
    else:
        data = json_object()
        db.execute("UPDATE project_links SET quantity=? WHERE id=?",
                   (positive_integer(data.get("quantity")), link_id))
    normalize_all_parts(db)
    db.commit()
    purge_unreferenced_files(db, stored_files)
    return jsonify(project_details(db)[pid])


@app.post("/api/projects/<int:pid>/tree-bulk")
def tree_bulk_update(pid):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    if not db.execute("SELECT 1 FROM projects WHERE id = ?", (pid,)).fetchone():
        abort(404, terr("project_missing"))
    data = json_object()
    status = data.get("status")
    spool_raw = data.get("spool_id")
    if status is not None and status not in STATUSES:
        abort(400, terr("invalid_status"))
    spool_id = positive_integer(spool_raw) if spool_raw is not None else None
    if spool_id is not None and not db.execute("SELECT 1 FROM spools WHERE id = ?", (spool_id,)).fetchone():
        abort(404, terr("project_missing"))
    if status is None and spool_id is None:
        abort(400, terr("nothing_to_do"))
    changed = 0
    for project_id in sorted(descendant_project_ids(db, pid)):
        runs = project_runs(db, project_id)
        for part in db.execute("SELECT * FROM parts WHERE project_id = ?", (project_id,)).fetchall():
            touched = False
            if status is not None and part["status"] != status:
                apply_part_status(db, part, status, runs)
                touched = True
            if spool_id is not None and part["spool_id"] != spool_id:
                apply_part_spool(db, part, spool_id)
                touched = True
            changed += 1 if touched else 0
    normalize_all_parts(db)
    db.commit()
    return jsonify({"changed": changed})


# ---------------------------------------------------------------- parts

PART_FIELDS = ["name", "copies", "status", "time_min", "filament_g", "file_path",
               "web_url", "priority", "spool_id", "notes"]


@app.get("/api/parts")
def list_parts():
    project_id = request.args.get("project_id", type=int)
    status = request.args.get("status")
    q = ("SELECT p.*, pr.name AS project_name, pr.runs AS project_runs, "
         "s.material AS spool_material, s.color AS spool_color, s.color_hex AS spool_color_hex "
         "FROM parts p "
         "LEFT JOIN projects pr ON pr.id = p.project_id "
         "LEFT JOIN spools s ON s.id = p.spool_id")
    conds, args = [], []
    if project_id:
        conds.append("p.project_id = ?")
        args.append(project_id)
    if status:
        conds.append("p.status = ?")
        args.append(status)
    if conds:
        q += " WHERE " + " AND ".join(conds)
    order = ("CASE WHEN p.queue_pos IS NULL THEN 1 ELSE 0 END, p.queue_pos, p.priority DESC, p.id"
             if status == "queue" else "p.priority DESC, p.id")
    db = get_db()
    rows = db.execute(q + " ORDER BY " + order, args).fetchall()
    demand = project_graph(db)[3]
    parts = [part_with_demand(r, demand) for r in rows]
    if status == "queue":
        parts = [p for p in parts if p["required_copies"] > p["copies_printed"]]
    return jsonify(parts)


def validate_part(data, current=None):
    if "status" in data and data["status"] not in STATUSES:
        abort(400, terr("invalid_status"))
    if "copies" in data:
        positive_integer(data["copies"])


@app.post("/api/parts")
def create_part():
    data = request.form if request.form else (request.get_json(silent=True) or {})
    if not isinstance(data, dict):
        abort(400, terr("object_required"))
    validate_part(data)
    project_id = positive_integer(data.get("project_id"))
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    if not db.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
        abort(400, terr("project_missing"))
    name = safe_filename(data.get("name") or "Teil")
    copies = positive_integer(data.get("copies", 1))
    runs = project_runs(db, project_id)
    required_copies({"copies": copies}, runs)
    status = data.get("status") or "geplant"
    if status == "queue" and not runs:
        status = "geplant"
    file_stored, file_name, file_size = "", "", 0
    if "file" in request.files and request.files["file"].filename:
        file_stored, file_name, file_size = save_upload(request.files["file"])
        name = safe_filename(Path(file_name).stem) if data.get("name", "") == "" else name
    queue_pos = None
    if status == "queue":
        m = db.execute("SELECT COALESCE(MAX(queue_pos), 0) m FROM parts").fetchone()
        queue_pos = m["m"] + 1
    copies_printed = required_copies({"copies": copies}, project_runs(db, project_id)) \
        if STATUS_IDX[status] >= PRINTED_IDX else 0
    cur = db.execute(
        """INSERT INTO parts (project_id, name, copies, copies_printed, status, time_min, filament_g,
           file_path, web_url, file_name, file_stored, file_size, priority, queue_pos,
           spool_id, notes, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (project_id, name, copies, copies_printed, status, float(data.get("time_min") or 0),
         float(data.get("filament_g") or 0), data.get("file_path") or "",
         data.get("web_url") or "", file_name, file_stored, file_size,
         int(data.get("priority") or 0), queue_pos,
         int(data["spool_id"]) if data.get("spool_id") else None,
         data.get("notes") or "", now()),
    )
    part = db.execute("SELECT * FROM parts WHERE id = ?", (cur.lastrowid,)).fetchone()
    amount = book_amount(part["filament_g"], part["copies_printed"])
    if part["spool_id"] and amount > 0:
        apply_booking(db, part["spool_id"], amount)
        db.execute("UPDATE parts SET spool_booked_g = ? WHERE id = ?", (amount, cur.lastrowid))
    db.commit()
    return jsonify(part_with_demand(db.execute("SELECT * FROM parts WHERE id = ?", (cur.lastrowid,)).fetchone(), project_graph(db)[3])), 201


@app.post("/api/parts/batch")
def create_parts_batch():
    data = request.form
    try:
        project_id = int(data.get("project_id") or 0)
        copies = int(data.get("copies") or 1)
        if not 0 < project_id <= 2**63 - 1 or not 0 < copies <= 2**31 - 1:
            raise ValueError
    except ValueError:
        abort(400, terr("batch_invalid"))
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    if not db.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
        abort(400, terr("project_missing"))
    required_copies({"copies": copies}, project_runs(db, project_id))
    uploads = [f for f in request.files.getlist("files") if f and f.filename]
    if not uploads:
        abort(400, terr("no_file"))
    if len(uploads) > BATCH_MAX_FILES:
        abort(413, terr("batch_limit"))
    created, skipped, paths = [], [], []
    budget = [0]
    entry_count = 0
    file_count = 0

    def skip(name, reason):
        skipped.append({"name": name, "reason": reason, "message": terr("batch_" + reason)})

    def add(stored, file_name, size):
        if not size:
            paths[-1].unlink()
            skip(file_name, "empty")
            return
        part_id = insert_imported_part(
            db, project_id, safe_filename(Path(file_name).stem), copies, stored, file_name, size)
        created.append({"id": part_id, "name": file_name})

    try:
        for upload in uploads:
            ext = Path(upload.filename).suffix.lower()
            if ext in (".stl", ".3mf"):
                file_count += 1
                if file_count > BATCH_MAX_FILES:
                    abort(413, terr("batch_limit"))
                add(*save_batch_stream(upload.stream, upload.filename, paths, budget))
            elif ext == ".zip":
                try:
                    check_batch_zip(upload.stream, entry_count)
                    archive = zipfile.ZipFile(upload.stream)
                except (zipfile.BadZipFile, NotImplementedError, ValueError):
                    skip(upload.filename, "bad_zip")
                    continue
                with archive:
                    entry_count += len(archive.infolist())
                    if entry_count > BATCH_MAX_ENTRIES:
                        abort(413, terr("batch_limit"))
                    entries = [i for i in archive.infolist()
                               if not i.is_dir() and i.filename.lower().endswith((".stl", ".3mf"))]
                    file_count += len(entries)
                    if file_count > BATCH_MAX_FILES:
                        abort(413, terr("batch_limit"))
                    if not entries:
                        skip(upload.filename, "zip_no_models")
                    for entry in entries:
                        name = f"{upload.filename}: {entry.filename}"
                        if (entry.file_size > BATCH_MAX_FILE_BYTES
                                or entry.file_size + budget[0] > BATCH_MAX_TOTAL_BYTES
                                or entry.file_size > max(1, entry.compress_size) * BATCH_MAX_RATIO):
                            abort(413, terr("batch_limit"))
                        if entry.flag_bits & 1:
                            skip(name, "bad_entry")
                            continue
                        start = len(paths)
                        try:
                            with archive.open(entry) as stream:
                                saved = save_batch_stream(stream, entry.filename, paths, budget)
                        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError, ValueError, zlib.error):
                            for path in paths[start:]:
                                path.unlink(missing_ok=True)
                            skip(name, "bad_entry")
                        else:
                            add(*saved)
            else:
                skip(upload.filename, "unsupported")
        if not created:
            details = "; ".join(f"{s['name']}: {s['message']}" for s in skipped[:3])
            db.rollback()
            return jsonify({"error": terr("nothing_importable") + ": " + details,
                            "created": [], "skipped": skipped}), 400
        db.commit()
    except Exception:
        try:
            db.rollback()
        finally:
            for path in paths:
                path.unlink(missing_ok=True)
        raise
    return jsonify({"created": created, "skipped": skipped}), 201


@app.get("/api/parts/<int:pid>")
def get_part(pid):
    row = get_db().execute(
        "SELECT p.*, pr.name AS project_name, pr.runs AS project_runs, "
        "s.material AS spool_material, s.color AS spool_color, s.color_hex AS spool_color_hex "
        "FROM parts p LEFT JOIN projects pr ON pr.id = p.project_id "
        "LEFT JOIN spools s ON s.id = p.spool_id WHERE p.id = ?", (pid,)).fetchone()
    if not row:
        abort(404)
    return jsonify(part_with_demand(row, project_graph(get_db())[3]))


@app.put("/api/parts/<int:pid>")
def update_part(pid):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    part = db.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
    if not part:
        abort(404)
    data = json_object()
    validate_part(data, part)
    merged = {k: data.get(k, part[k]) for k in
              ["name", "copies", "status", "time_min", "filament_g", "file_path",
               "web_url", "priority", "spool_id", "notes"]}
    merged["copies"] = positive_integer(merged["copies"])
    merged["time_min"] = float(merged["time_min"] or 0)
    merged["filament_g"] = float(merged["filament_g"] or 0)
    merged["priority"] = int(merged["priority"] or 0)
    merged["spool_id"] = int(merged["spool_id"]) if merged["spool_id"] else None
    merged["name"] = (merged["name"] or "").strip() or part["name"]
    new_status = merged["status"]
    runs = project_runs(db, part["project_id"])
    required = required_copies(merged, runs)

    printed, queue_pos, done_at = compute_part_status(db, part, new_status, runs, required)

    old_booked = part["spool_booked_g"] or 0.0
    new_booked = old_booked
    if part["spool_id"] != merged["spool_id"]:
        if part["spool_id"] and old_booked:
            apply_booking(db, part["spool_id"], -old_booked)
        if merged["spool_id"]:
            if old_booked:
                apply_booking(db, merged["spool_id"], old_booked)
        else:
            new_booked = 0.0
    printed_delta = printed - part["copies_printed"]
    if merged["spool_id"] and printed_delta:
        delta_g = book_amount(merged["filament_g"], printed_delta)
        delta_g = max(-new_booked, delta_g)
        apply_booking(db, merged["spool_id"], delta_g)
        new_booked += delta_g
    new_booked = max(0.0, new_booked)

    db.execute(
        """UPDATE parts SET name=?, copies=?, copies_printed=?, status=?, time_min=?, filament_g=?,
           file_path=?, web_url=?, priority=?, spool_id=?, notes=?, queue_pos=?, done_at=?, spool_booked_g=?
           WHERE id=?""",
        (merged["name"], merged["copies"], printed, new_status, merged["time_min"],
         merged["filament_g"], merged["file_path"] or "", merged["web_url"] or "",
         merged["priority"], merged["spool_id"], merged["notes"] or "",
         queue_pos, done_at, round(new_booked, 3), pid),
    )
    normalize_project_parts(db, part["project_id"], runs)
    db.commit()
    return jsonify(part_with_demand(db.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone(), project_graph(db)[3]))


@app.post("/api/parts/<int:pid>/print")
def record_printed_copies(pid):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    part = db.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
    if not part:
        abort(404)
    data = json_object()
    amount = positive_integer(data.get("copies"))
    required = required_copies(part, project_runs(db, part["project_id"]))
    remaining = required - part["copies_printed"]
    if part["status"] != "queue":
        abort(400, terr("not_in_queue"))
    if amount > remaining:
        abort(400, terr("print_count_excess", remaining=remaining))

    printed = part["copies_printed"] + amount
    complete = printed >= required
    new_status = "gedruckt" if complete else "queue"
    new_queue_pos = None if complete else part["queue_pos"]
    done_at = now() if complete else None
    new_booked = part["spool_booked_g"] or 0.0
    add_g = book_amount(part["filament_g"], amount)
    if part["spool_id"] and add_g:
        apply_booking(db, part["spool_id"], add_g)
        new_booked += add_g
    db.execute(
        """UPDATE parts SET copies_printed=?, status=?, queue_pos=?, done_at=?, spool_booked_g=?
           WHERE id=?""",
        (printed, new_status, new_queue_pos, done_at, round(new_booked, 3), pid),
    )
    db.commit()
    return jsonify(part_with_demand(db.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone(), project_graph(db)[3]))


@app.post("/api/parts/<int:pid>/unprint")
def unprint_copies(pid):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    part = db.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
    if not part:
        abort(404)
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        abort(400, terr("object_required"))
    amount = positive_integer(data.get("copies", 1))
    printed = part["copies_printed"]
    if amount > printed:
        abort(400, terr("unprint_count_excess", printed=printed))

    printed -= amount
    refund = data.get("refund", True)
    if isinstance(refund, str):
        refund = refund.strip().lower() not in ("0", "false", "no", "nein")
    queue_pos = part["queue_pos"]
    if part["status"] != "queue" or queue_pos is None:
        max_pos = db.execute("SELECT COALESCE(MAX(queue_pos), 0) m FROM parts").fetchone()["m"]
        queue_pos = max_pos + 1
    old_booked = part["spool_booked_g"] or 0.0
    new_booked = old_booked
    if refund and part["spool_id"]:
        refund_g = min(old_booked, book_amount(part["filament_g"], amount))
        if refund_g:
            apply_booking(db, part["spool_id"], -refund_g)
            new_booked = old_booked - refund_g
    db.execute(
        """UPDATE parts SET copies_printed=?, status='queue', queue_pos=?, done_at=NULL,
           spool_booked_g=? WHERE id=?""",
        (printed, queue_pos, round(new_booked, 3), pid),
    )
    normalize_project_parts(db, part["project_id"], project_runs(db, part["project_id"]))
    db.commit()
    return jsonify(part_with_demand(db.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone(), project_graph(db)[3]))


@app.delete("/api/parts/<int:pid>")
def delete_part(pid):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    part = db.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
    if not part:
        abort(404)
    stored = part["file_stored"]
    if part["spool_booked_g"]:
        apply_booking(db, part["spool_id"], -part["spool_booked_g"])
    db.execute("DELETE FROM parts WHERE id = ?", (pid,))
    db.commit()
    if stored:
        f = FILES_DIR / stored
        if f.exists() and not db.execute("SELECT 1 FROM parts WHERE file_stored = ?", (stored,)).fetchone():
            f.unlink()
    return jsonify({"ok": True})


@app.post("/api/parts/<int:pid>/file")
def replace_part_file(pid):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    part = db.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
    if not part:
        abort(404)
    f = request.files.get("file")
    if not f or not f.filename:
        abort(400, terr("no_file"))
    old_stored = part["file_stored"]
    stored, fname, size = save_upload(f)
    db.execute("UPDATE parts SET file_name = ?, file_stored = ?, file_size = ? WHERE id = ?",
               (fname, stored, size, pid))
    db.commit()
    if old_stored and old_stored != stored \
            and not db.execute("SELECT 1 FROM parts WHERE file_stored = ?", (old_stored,)).fetchone():
        (FILES_DIR / old_stored).unlink(missing_ok=True)
    return jsonify(part_with_demand(db.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone(), project_graph(db)[3]))


@app.delete("/api/parts/<int:pid>/file")
def remove_part_file(pid):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    part = db.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
    if not part:
        abort(404)
    stored = part["file_stored"]
    if not stored:
        return jsonify(part_with_demand(part, project_graph(db)[3]))
    db.execute("UPDATE parts SET file_name = '', file_stored = '', file_size = 0 WHERE id = ?", (pid,))
    db.commit()
    if not db.execute("SELECT 1 FROM parts WHERE file_stored = ?", (stored,)).fetchone():
        (FILES_DIR / stored).unlink(missing_ok=True)
    return jsonify(part_with_demand(db.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone(), project_graph(db)[3]))


@app.get("/api/parts/<int:pid>/file")
def download_part_file(pid):
    part = get_db().execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
    if not part or not part["file_stored"]:
        abort(404)
    return send_from_directory(FILES_DIR, part["file_stored"],
                               as_attachment=True, download_name=part["file_name"])


@app.post("/api/parts/<int:pid>/open-explorer")
def open_explorer(pid):
    """Öffnet den Explorer mit dem hinterlegten lokalen Pfad (gleicher Rechner)."""
    part = get_db().execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
    if not part or not part["file_path"]:
        abort(404)
    p = Path(part["file_path"])
    if not p.exists():
        abort(404, terr("path_missing", path=part["file_path"]))
    subprocess.Popen(["explorer", "/select,", str(p)])
    return jsonify({"ok": True})


@app.post("/api/parts/<int:pid>/open-slicer")
def open_in_slicer(pid):
    require_local()
    part = get_db().execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
    if not part or not part["file_stored"]:
        abort(404)
    src = FILES_DIR / part["file_stored"]
    if not src.exists():
        abort(404)
    settings = load_settings()
    exe = (settings.get("slicer_path") or "").strip() or detect_slicer()
    if not exe:
        abort(400, terr("slicer_not_configured"))
    if not Path(exe).is_file():
        abort(400, terr("slicer_invalid", path=exe))
    out_dir = Path(tempfile.gettempdir()) / "printmanager"
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / safe_filename(part["file_name"] or src.name)
    shutil.copyfile(src, dest)
    args = [exe]
    exe_name = Path(exe).name.lower()
    if any(k in exe_name for k in ("anycubic", "orca", "bambu")):
        args.append("--single-instance")
    args.append(str(dest))
    subprocess.Popen(args)
    return jsonify({"ok": True})


SLICE_TIMEOUT = int(os.environ.get("PM_SLICE_TIMEOUT", "300"))


@app.post("/api/parts/<int:pid>/slice")
def slice_part(pid):
    require_local()
    part = get_db().execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
    if not part or not part["file_stored"]:
        abort(404)
    src = FILES_DIR / part["file_stored"]
    if not src.exists():
        abort(404)
    exe = slicer_exe()
    if not exe:
        abort(400, terr("slicer_not_configured"))
    settings = load_settings()
    saved = settings.get("profiles") or {}
    chosen = (request.get_json(silent=True) or {}).get("profiles") or {}
    machine = (chosen.get("machine") or saved.get("machine") or "").strip()
    process = (chosen.get("process") or saved.get("process") or "").strip()
    filament = (chosen.get("filament") or saved.get("filament") or "").strip()
    if not (machine and process and filament):
        abort(400, terr("slicer_profile_missing"))
    for profile in (machine, process, filament):
        if not Path(profile).is_file():
            abort(400, terr("slicer_profile_invalid", path=profile))

    base_tmp = Path(tempfile.gettempdir()) / "printmanager"
    base_tmp.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="slice-", dir=str(base_tmp)))
    outdir = work / "out"
    outdir.mkdir()
    input_path = work / safe_filename(part["file_name"] or src.name)
    shutil.copyfile(src, input_path)
    args = [exe, "--load-settings", machine + ";" + resolve_profile_chain(process, "process"),
            "--load-filaments", filament, "--orient", "1", "--slice", "0",
            "--outputdir", str(outdir), str(input_path)]
    try:
        result = subprocess.run(args, capture_output=True, text=True, errors="ignore",
                                timeout=SLICE_TIMEOUT)
        gcodes = sorted(outdir.rglob("*.gcode"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not gcodes:
            lines = [ln for ln in ((result.stderr or "") + "\n" + (result.stdout or "")).splitlines() if ln.strip()]
            msg = lines[-1][:200] if lines else "kein G-Code erzeugt"
            abort(400, terr("slicer_slice_failed", msg=msg))
        minutes, grams = extract_slice_stats(gcodes[0])
        if minutes is None or grams is None:
            abort(400, terr("slicer_slice_failed",
                            msg="Druckzeit oder Filament im G-Code nicht gefunden"))
        db = get_db()
        db.execute("UPDATE parts SET time_min = ?, filament_g = ? WHERE id = ?",
                   (minutes, grams, pid))
        db.commit()
        return jsonify({"ok": True, "time_min": minutes, "filament_g": grams})
    except subprocess.TimeoutExpired:
        abort(400, terr("slicer_timeout"))
    finally:
        shutil.rmtree(work, ignore_errors=True)


@app.get("/api/slicer/profiles")
def slicer_profiles():
    require_local()
    return jsonify(list_slicer_profiles())


# ---------------------------------------------------------------- settings

@app.get("/api/settings")
def get_settings():
    require_local()
    settings = load_settings()
    configured = (settings.get("slicer_path") or "").strip()
    profiles = settings.get("profiles") or {}
    return jsonify({
        "slicer_path": configured,
        "detected_path": detect_slicer(),
        "slicer_exists": bool(configured and Path(configured).is_file()),
        "profiles": {k: (profiles.get(k) or "") for k in PROFILE_KINDS},
    })


@app.put("/api/settings")
def update_settings():
    require_local()
    data = request.get_json(force=True)
    path = (data.get("slicer_path") or "").strip()
    if path and not Path(path).is_file():
        abort(400, terr("slicer_invalid", path=path))
    settings = load_settings()
    settings["slicer_path"] = path
    incoming = data.get("profiles")
    if isinstance(incoming, dict):
        profiles = settings.get("profiles") or {}
        for kind in PROFILE_KINDS:
            if kind in incoming:
                value = (incoming.get(kind) or "").strip()
                if value and not Path(value).is_file():
                    abort(400, terr("slicer_profile_invalid", path=value))
                profiles[kind] = value
        settings["profiles"] = profiles
    save_settings(settings)
    return jsonify({"slicer_path": path, "profiles": settings.get("profiles") or {}})


# ---------------------------------------------------------------- queue

@app.post("/api/queue/reorder")
def reorder_queue():
    data = request.get_json(force=True)
    ids = data.get("ids") or []
    db = get_db()
    for pos, pid in enumerate(ids, start=1):
        db.execute("UPDATE parts SET queue_pos = ? WHERE id = ?", (pos, pid))
    db.commit()
    return jsonify({"ok": True})


# ---------------------------------------------------------------- spools

@app.get("/api/spools")
def list_spools():
    db = get_db()
    demand = project_graph(db)[3]
    planned = {}
    counts = {}
    for part in db.execute("SELECT * FROM parts WHERE spool_id IS NOT NULL"):
        sid = part["spool_id"]
        counts[sid] = counts.get(sid, 0) + 1
        planned[sid] = planned.get(sid, 0) + max(0, required_copies(part, demand[part["project_id"]]) - part["copies_printed"]) * part["filament_g"]
    result = []
    for row in db.execute("SELECT * FROM spools ORDER BY created_at DESC, id DESC"):
        data = row_to_dict(row)
        data["parts_count"] = counts.get(data["id"], 0)
        data["planned_g"] = planned.get(data["id"], 0)
        data["available_g"] = (data["remaining_g"] or 0) + max(0, (data["count"] or 1) - 1) * (data["total_g"] or 0)
        data["missing_g"] = max(0, data["planned_g"] - data["available_g"])
        result.append(data)
    return jsonify(result)


SPOOL_FIELDS = ["material", "color", "color_hex", "label", "total_g", "remaining_g", "count"]


@app.post("/api/spools")
def create_spool():
    data = request.get_json(force=True)
    db = get_db()
    total = float(data.get("total_g") or 1000)
    count = max(1, int(data.get("count") or 1))
    cur = db.execute(
        "INSERT INTO spools (material, color, color_hex, label, total_g, remaining_g, count, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        ((data.get("material") or "PLA").strip(), (data.get("color") or "unbekannt").strip(),
         data.get("color_hex") or "#888888", data.get("label") or "", total,
         float(data.get("remaining_g", total)), count, now()),
    )
    db.commit()
    return jsonify(row_to_dict(db.execute("SELECT * FROM spools WHERE id = ?", (cur.lastrowid,)).fetchone())), 201


@app.put("/api/spools/<int:sid>")
def update_spool(sid):
    db = get_db()
    row = db.execute("SELECT * FROM spools WHERE id = ?", (sid,)).fetchone()
    if not row:
        abort(404)
    data = request.get_json(force=True)
    merged = {k: data.get(k, row[k]) for k in SPOOL_FIELDS}
    total = max(0.0, float(merged["total_g"] or 0))
    remaining = min(max(0.0, float(merged["remaining_g"] or 0)), total)
    count = max(1, int(merged["count"] or 1))
    db.execute(
        "UPDATE spools SET material=?, color=?, color_hex=?, label=?, total_g=?, remaining_g=?, count=? WHERE id=?",
        ((merged["material"] or "PLA").strip(), (merged["color"] or "unbekannt").strip(),
         merged["color_hex"] or "#888888", merged["label"] or "", total, remaining, count, sid),
    )
    db.commit()
    return jsonify(row_to_dict(db.execute("SELECT * FROM spools WHERE id = ?", (sid,)).fetchone()))


@app.post("/api/spools/<int:sid>/refill")
def refill_spool(sid):
    db = get_db()
    row = db.execute("SELECT * FROM spools WHERE id = ?", (sid,)).fetchone()
    if not row:
        abort(404)
    add = float(request.get_json(force=True).get("amount_g") or 0)
    if add > 0:
        return_spool(db, sid, add)
    db.commit()
    return jsonify(row_to_dict(db.execute("SELECT * FROM spools WHERE id = ?", (sid,)).fetchone()))


@app.delete("/api/spools/<int:sid>")
def delete_spool(sid):
    db = get_db()
    booked = db.execute("SELECT COALESCE(SUM(spool_booked_g),0) s FROM parts WHERE spool_id = ? AND spool_booked_g > 0",
                        (sid,)).fetchone()["s"]
    if booked:
        abort(400, terr("spool_booked"))
    db.execute("UPDATE parts SET spool_id = NULL WHERE spool_id = ?", (sid,))
    db.execute("DELETE FROM spools WHERE id = ?", (sid,))
    db.commit()
    return jsonify({"ok": True})


# ---------------------------------------------------------------- export / import

EXPORT_FORMAT = "printmanager-export"
EXPORT_VERSION = 5

PART_EXPORT_FIELDS = ["name", "copies", "copies_printed", "status", "time_min", "filament_g", "file_path",
                      "web_url", "file_name", "file_stored", "file_size", "priority",
                      "queue_pos", "spool_booked_g", "notes", "created_at", "done_at"]
SPOOL_EXPORT_FIELDS = ["material", "color", "color_hex", "label", "total_g",
                       "remaining_g", "count", "created_at"]


def _build_export(db, kind, project_ids):
    if kind != "full":
        children = project_graph(db)[1]
        project_ids = sorted(set().union(*(descendant_ids(children, pid) for pid in project_ids)))
    if kind == "full":
        spools = db.execute("SELECT * FROM spools ORDER BY id").fetchall()
        projects = db.execute("SELECT * FROM projects ORDER BY id").fetchall()
    else:
        spools = db.execute(
            "SELECT DISTINCT s.* FROM spools s JOIN parts p ON p.spool_id = s.id "
            f"WHERE p.project_id IN ({','.join('?' * len(project_ids))}) ORDER BY s.id",
            project_ids).fetchall()
        projects = db.execute(
            f"SELECT * FROM projects WHERE id IN ({','.join('?' * len(project_ids))}) ORDER BY id",
            project_ids).fetchall()
    spool_index = {s["id"]: i for i, s in enumerate(spools)}
    project_index = {p["id"]: i for i, p in enumerate(projects)}
    manifest = {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "kind": kind,
        "created_at": now(),
        "spools": [{k: s[k] for k in SPOOL_EXPORT_FIELDS} for s in spools],
        "projects": [],
        "project_links": [{"parent_ref": project_index[e["parent_id"]],
                           "child_ref": project_index[e["child_id"]], "quantity": e["quantity"]}
                          for e in db.execute("SELECT * FROM project_links ORDER BY parent_id, child_id")
                          if e["parent_id"] in project_index and e["child_id"] in project_index],
    }
    files = set()
    for pr in projects:
        parts = db.execute("SELECT * FROM parts WHERE project_id = ? ORDER BY id", (pr["id"],)).fetchall()
        pj = {"name": pr["name"], "description": pr["description"],
              "notes": pr["notes"], "url": pr["url"], "runs": pr["runs"],
              "archived": pr["archived"] if "archived" in pr.keys() else 0,
              "created_at": pr["created_at"], "parts": []}
        for pt in parts:
            d = row_to_dict(pt)
            pj["parts"].append({**{k: d[k] for k in PART_EXPORT_FIELDS},
                                "spool_ref": spool_index.get(d["spool_id"])})
            if d["file_stored"]:
                files.add(d["file_stored"])
        manifest["projects"].append(pj)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for stored in sorted(files):
            p = FILES_DIR / stored
            if p.exists():
                z.write(p, f"files/{stored}")
    buf.seek(0)
    return buf, len(projects), sum(len(p["parts"]) for p in manifest["projects"])


@app.get("/api/export/project/<int:pid>")
def export_project(pid):
    db = get_db()
    if not db.execute("SELECT 1 FROM projects WHERE id = ?", (pid,)).fetchone():
        abort(404)
    buf, n_projects, n_parts = _build_export(db, "project", [pid])
    pr = db.execute("SELECT name FROM projects WHERE id = ?", (pid,)).fetchone()
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    fname = f"projekt_{safe_filename(pr['name'])}_{stamp}.zip"
    return send_file(buf, mimetype="application/zip", as_attachment=True, download_name=fname)


@app.get("/api/export/full")
def export_full():
    db = get_db()
    buf, n_projects, n_parts = _build_export(db, "full", [])
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"printmanager_backup_{stamp}.zip")


@app.post("/api/import")
def import_zip():
    f = request.files.get("file")
    if not f or not f.filename:
        abort(400, terr("no_zip"))
    mode = request.form.get("mode", "merge")
    if mode not in ("merge", "restore"):
        abort(400, terr("invalid_mode"))
    try:
        z = zipfile.ZipFile(io.BytesIO(f.read()))
        manifest = json.loads(z.read("manifest.json"))
    except Exception:
        abort(400, terr("bad_zip"))
    if not isinstance(manifest, dict):
        abort(400, terr("bad_zip"))
    if manifest.get("format") != EXPORT_FORMAT:
        abort(400, terr("unknown_format"))
    version = manifest.get("version", 0)
    if type(version) is not int or version < 1 or not isinstance(manifest.get("projects", []), list) or not isinstance(manifest.get("spools", []), list):
        abort(400, terr("bad_zip"))
    if version > EXPORT_VERSION:
        abort(400, terr("newer_version"))

    db = get_db()
    paths, old_paths = [], []
    try:
        db.execute("BEGIN IMMEDIATE")
        if mode == "restore":
            old_paths = [FILES_DIR / r["file_stored"] for r in db.execute("SELECT file_stored FROM parts WHERE file_stored != ''")]
            db.execute("DELETE FROM project_links")
            db.execute("DELETE FROM parts")
            db.execute("DELETE FROM projects")
            db.execute("DELETE FROM spools")
        spool_map, project_map = {}, {}
        for i, s in enumerate(manifest.get("spools", [])):
            cur = db.execute(
                "INSERT INTO spools (material, color, color_hex, label, total_g, remaining_g, count, created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (s.get("material") or "PLA", s.get("color") or "unbekannt",
                 s.get("color_hex") or "#888888", s.get("label") or "",
                 float(s.get("total_g") or 0), float(s.get("remaining_g") or 0),
                 max(1, int(s.get("count") or 1)), s.get("created_at") or now()))
            spool_map[i] = cur.lastrowid
        for i, pr in enumerate(manifest.get("projects", [])):
            base_name = (pr.get("name") or "Import").strip() or "Import"
            name, suffix = base_name, 1
            while db.execute("SELECT 1 FROM projects WHERE name=? COLLATE NOCASE", (name,)).fetchone():
                name = f"{base_name} (Import {suffix})"
                suffix += 1
            cur = db.execute(
                "INSERT INTO projects (name, description, notes, url, runs, archived, created_at) VALUES (?,?,?,?,?,?,?)",
                (name, pr.get("description") or "", pr.get("notes") or "", pr.get("url") or "",
                 positive_integer(pr.get("runs", 1)),
                 1 if pr.get("archived") in (1, True, "1", "true") else 0, pr.get("created_at") or now()))
            project_map[i] = cur.lastrowid
        links = manifest.get("project_links", []) if version >= 5 else []
        if not isinstance(links, list):
            abort(400, terr("invalid_links"))
        for edge in links:
            if not isinstance(edge, dict):
                abort(400, terr("invalid_links"))
            parent, child = edge.get("parent_ref"), edge.get("child_ref")
            if (type(parent) is not int or type(child) is not int or parent not in project_map
                    or child not in project_map or parent == child):
                abort(400, terr("invalid_links"))
            db.execute("INSERT INTO project_links (parent_id, child_id, quantity) VALUES (?,?,?)",
                       (project_map[parent], project_map[child], positive_integer(edge.get("quantity"))))
        demand = project_graph(db)[3]
        n_parts = 0
        for i, pr in enumerate(manifest.get("projects", [])):
            proj_id = project_map[i]
            for pt in pr.get("parts", []):
                status = pt.get("status") if pt.get("status") in STATUSES else "geplant"
                stored = pt.get("file_stored") or ""
                if stored:
                    if not isinstance(stored, str) or "/" in stored or "\\" in stored or ":" in stored or stored in (".", ".."):
                        abort(400, terr("bad_zip"))
                    try:
                        src = z.read(f"files/{stored}")
                    except KeyError:
                        stored = ""
                    else:
                        stored = f"{uuid.uuid4().hex}{Path(stored).suffix}"
                        dest = FILES_DIR / stored
                        paths.append(dest)
                        dest.write_bytes(src)
                spool_id = spool_map.get(pt.get("spool_ref"))
                copies = positive_integer(pt.get("copies", 1))
                required = required_copies({"copies": copies}, demand[proj_id])
                legacy_required = copies * positive_integer(pr.get("runs", 1))
                default_printed = (required if version >= 5 else legacy_required) if STATUS_IDX[status] >= PRINTED_IDX else 0
                copies_printed = max(0, int(pt.get("copies_printed", default_printed) or 0))
                default_booked = float(pt.get("filament_g") or 0) * copies_printed
                booked_value = pt.get("spool_booked_g")
                booked = max(0, float(booked_value) if booked_value is not None else default_booked) if spool_id else 0.0
                db.execute(
                    """INSERT INTO parts (project_id, name, copies, copies_printed, status, time_min, filament_g,
                       file_path, web_url, file_name, file_stored, file_size, priority, queue_pos,
                       spool_id, spool_booked_g, notes, created_at, done_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (proj_id, pt.get("name") or "Teil", copies, copies_printed, status,
                     float(pt.get("time_min") or 0), float(pt.get("filament_g") or 0),
                     pt.get("file_path") or "", pt.get("web_url") or "",
                     pt.get("file_name") or "", stored, int(pt.get("file_size") or 0),
                     int(pt.get("priority") or 0), pt.get("queue_pos") if status == "queue" else None,
                     spool_id, booked, pt.get("notes") or "", pt.get("created_at") or now(),
                     pt.get("done_at") if copies_printed >= required else None))
                n_parts += 1
        normalize_all_parts(db)
        db.commit()
    except Exception as exc:
        db.rollback()
        for path in paths:
            path.unlink(missing_ok=True)
        if isinstance(exc, (ValueError, TypeError, AttributeError, sqlite3.IntegrityError, OverflowError,
                            zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError, zlib.error)):
            abort(400, terr("bad_zip"))
        raise
    finally:
        z.close()
    for path in old_paths:
        path.unlink(missing_ok=True)
    return jsonify({"ok": True, "mode": mode, "projects": len(project_map),
                    "parts": n_parts, "spools": len(spool_map)})


# ---------------------------------------------------------------- stats

@app.get("/api/stats")
def stats():
    db = get_db()
    projects, children, parents, demand = project_graph(db)
    active_parts = [row_to_dict(p) for p in db.execute("SELECT * FROM parts") if demand[p["project_id"]]]
    totals = part_totals(active_parts, demand)
    unassigned = sum(max(0, required_copies(p, demand[p["project_id"]]) - p["copies_printed"]) * p["filament_g"]
                     for p in active_parts if p["spool_id"] is None)
    g3 = db.execute(
        "SELECT COALESCE(SUM(remaining_g + MAX(count - 1, 0) * total_g),0) remaining, "
        "COALESCE(SUM(total_g * count),0) total FROM spools").fetchone()
    booked = db.execute(
        "SELECT COALESCE(SUM(spool_booked_g),0) s FROM parts WHERE spool_booked_g > 0").fetchone()
    return jsonify({
        "projects": sum(1 for pid, p in projects.items() if not p["archived"] and not parents[pid]),
        "parts": totals["parts_count"],
        "copies": totals["copies_total"],
        "copies_done": totals["copies_done"],
        "time_total_min": totals["time_total"],
        "time_open_min": totals["time_open"],
        "filament_total_g": totals["filament_total"],
        "filament_open_g": totals["filament_open"],
        "filament_unassigned_g": unassigned,
        "spool_remaining_g": g3["remaining"],
        "spool_total_g": g3["total"],
        "filament_booked_g": booked["s"],
    })


init_db()

if __name__ == "__main__":
    print("PrintManager läuft auf http://localhost:" + str(app.config.get("PORT", 5000)))
    app.run(host="0.0.0.0", port=int(os.environ.get("PM_PORT", "5000")), debug=False)
