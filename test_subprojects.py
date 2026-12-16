import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


BASE = Path(__file__).resolve().parent
TEMP_ROOT = Path(os.environ["LOCALAPPDATA"]) / "Temp" / "opencode"


class SubprojectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bootstrap = tempfile.TemporaryDirectory(prefix="pm-bootstrap-", dir=TEMP_ROOT)
        root = Path(cls.bootstrap.name)
        with patch.dict(os.environ, {"PM_DB": str(root / "data.db"),
                                     "PM_FILES": str(root / "files"),
                                     "PM_SETTINGS": str(root / "settings.json")}):
            spec = importlib.util.spec_from_file_location("printmanager_test_app", BASE / "app.py")
            cls.module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.module)
        cls.module.app.config["TESTING"] = True

    @classmethod
    def tearDownClass(cls):
        cls.bootstrap.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="pm-subprojects-", dir=TEMP_ROOT)
        self.root = Path(self.temp.name)
        self.m = self.module
        self.m.DB_PATH = self.root / "data.db"
        self.m.FILES_DIR = self.root / "files"
        self.m.FILES_DIR.mkdir()
        self.m.SETTINGS_PATH = self.root / "settings.json"
        self.m.init_db()
        self.client = self.m.app.test_client()

    def tearDown(self):
        self.temp.cleanup()

    def call(self, method, url, data=None, code=200):
        response = self.client.open(url, method=method, json=data, headers={"Accept-Language": "en"})
        self.assertEqual(response.status_code, code, (url, response.get_data(as_text=True)))
        return response.get_json()

    def project(self, name, runs=1, **kw):
        return self.call("POST", "/api/projects", {"name": name, "runs": runs, **kw}, 201)["id"]

    def part(self, project, **kw):
        return self.call("POST", "/api/parts", {"project_id": project, "name": "Part", **kw}, 201)["id"]

    def spool(self):
        return self.call("POST", "/api/spools", {"total_g": 10000}, 201)["id"]

    def sub(self, parent, source, quantity=1, code=201):
        return self.call("POST", f"/api/projects/{parent}/subprojects",
                         {"source_id": source, "quantity": quantity}, code)

    def child_id(self, parent, source, quantity=1):
        return self.sub(parent, source, quantity)["children"][-1]["child_id"]

    def get_part(self, pid):
        return self.call("GET", f"/api/parts/{pid}")

    def get_project(self, pid):
        return self.call("GET", f"/api/projects/{pid}")

    def update(self, pid, **kw):
        return self.call("PUT", f"/api/projects/{pid}", kw)

    def print(self, pid, copies):
        self.call("PUT", f"/api/parts/{pid}", {"status": "queue"})
        return self.call("POST", f"/api/parts/{pid}/print", {"copies": copies})

    def zip_manifest(self, manifest, files=None):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            for name, content in (files or {}).items():
                archive.writestr("files/" + name, content)
        return output.getvalue()

    def import_data(self, data, mode="merge", code=200):
        response = self.client.post("/api/import", data={"file": (io.BytesIO(data), "backup.zip"), "mode": mode})
        self.assertEqual(response.status_code, code, response.get_data(as_text=True))
        return response.get_json()

    def exported(self, route="/api/export/full"):
        response = self.client.get(route)
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        return response.data, manifest

    def upload(self, pid):
        response = self.client.post("/api/parts", data={"project_id": str(pid), "name": "STL",
                                                        "file": (io.BytesIO(b"solid preserved\nendsolid\n"), "source.stl")})
        self.assertEqual(response.status_code, 201, response.data)
        return response.get_json()["id"]

    def test_nested_demand_math_instance_list_and_progress(self):
        a, b, c = self.project("A", 2), self.project("B", 3), self.project("C", 2)
        sid = self.spool()
        pa = self.part(a, copies=2, time_min=3, filament_g=4)
        pb = self.part(b, copies=1, time_min=5, filament_g=6)
        pc = self.part(c, copies=2, time_min=7, filament_g=8, spool_id=sid)
        self.assertEqual(len(self.call("GET", "/api/projects")), 3)
        b_inst = self.child_id(a, b, 4)
        self.assertNotEqual(b_inst, b)
        self.assertEqual(self.get_part(pb)["required_copies"], 3)
        self.assertEqual(self.get_project(a)["children"][0]["quantity"], 4)
        self.assertEqual(self.get_project(a)["children"][0]["copies_total"], 12)
        self.assertEqual(self.get_project(a)["own_totals"]["copies_total"], 4)
        c_inst = self.child_id(b_inst, c, 5)
        self.assertEqual(self.get_part(self.call("GET", f"/api/parts?project_id={c_inst}")[0]["id"])["required_copies"], 80)
        self.assertEqual(self.get_part(pb)["required_copies"], 3)
        self.assertEqual(self.get_part(pc)["required_copies"], 4)
        stats = self.call("GET", "/api/stats")
        self.assertEqual(stats["copies"], 4 + 3 + 4 + 12 + 80)
        self.assertEqual(stats["time_total_min"], 4 * 3 + 3 * 5 + 4 * 7 + 12 * 5 + 80 * 7)
        self.assertEqual(stats["filament_unassigned_g"], 4 * 4 + 3 * 6 + 12 * 6 + 80 * 8)
        self.assertEqual(self.call("GET", "/api/spools")[0]["planned_g"], 4 * 8)
        self.assertEqual(self.get_project(a)["copies_total"], 96)
        self.assertEqual(self.get_project(a)["parts_count"], 3)
        self.assertEqual(len(self.call("GET", "/api/projects")), 3)
        self.assertEqual(len(self.call("GET", "/api/projects?all=1")), 5)
        self.sub(a, c, 7)
        c_inst2 = self.get_project(a)["children"][1]["child_id"]
        self.assertNotEqual(c_inst2, c_inst)
        self.assertEqual(self.call("GET", f"/api/parts?project_id={c_inst2}")[0]["required_copies"], 28)
        self.assertEqual(self.call("GET", "/api/stats")["copies"], 4 + 3 + 4 + 12 + 80 + 28)
        self.assertEqual(self.get_project(a)["parts_count"], 4)
        pc_inst_part = self.call("GET", f"/api/parts?project_id={c_inst}")[0]["id"]
        self.print(pc_inst_part, 10)
        self.assertEqual(self.call("GET", "/api/stats")["copies_done"], 10)
        self.assertEqual(self.call("GET", "/api/stats")["filament_booked_g"], 0)
        self.assertEqual(self.call("GET", "/api/spools")[0]["planned_g"], 4 * 8)
        self.assertEqual(len(self.call("GET", "/api/parts?status=queue")), 1)
        child = self.get_project(a)["children"][0]
        self.assertEqual((child["copies_done"], child["copies_total"]), (10, 92))
        progress_child = self.get_project(b_inst)["children"][0]
        self.assertEqual((progress_child["copies_done"], progress_child["copies_total"]), (10, 80))

    def test_shared_template_two_instances_progress_independently(self):
        t = self.project("T")
        pt = self.part(t, copies=2, filament_g=5)
        a, b = self.project("A"), self.project("B")
        t1 = self.child_id(a, t, 1)
        t2 = self.child_id(b, t, 2)
        self.assertNotEqual(t1, t2)
        self.assertNotIn(t, (t1, t2))
        self.assertEqual(self.get_part(pt)["required_copies"], 2)
        self.assertEqual(self.get_part(pt)["copies_printed"], 0)
        p1 = self.call("GET", f"/api/parts?project_id={t1}")[0]["id"]
        p2 = self.call("GET", f"/api/parts?project_id={t2}")[0]["id"]
        self.print(p1, 2)
        self.assertEqual(self.get_part(p1)["status"], "gedruckt")
        self.assertEqual(self.get_part(p1)["copies_printed"], 2)
        self.assertEqual(self.get_part(p2)["copies_printed"], 0)
        self.assertEqual(self.get_part(p2)["status"], "geplant")
        self.call("PUT", f"/api/parts/{p2}", {"status": "queue"})
        self.assertEqual(self.get_part(p2)["required_copies"], 4)
        self.assertEqual(self.get_project(a)["children"][0]["copies_done"], 2)
        self.assertEqual(self.get_project(b)["children"][0]["copies_done"], 0)
        self.assertEqual(self.call("GET", "/api/stats")["copies"], 2 + 2 + 4)
        self.assertEqual(self.call("GET", "/api/stats")["copies_done"], 2)

    def test_archived_template_creates_active_instance(self):
        t = self.project("T")
        pt = self.part(t, copies=3)
        self.print(pt, 1)
        self.update(t, archived=1)
        self.assertEqual(self.get_part(pt)["status"], "geplant")
        a = self.project("A")
        t_inst = self.child_id(a, t, 1)
        self.assertEqual(self.get_project(t_inst)["archived"], 0)
        self.assertEqual(self.get_project(t_inst)["children"], [])
        instance_part = self.call("GET", f"/api/parts?project_id={t_inst}")[0]
        self.assertEqual(instance_part["required_copies"], 3)
        self.assertEqual(instance_part["copies_printed"], 0)
        self.assertEqual(self.call("GET", "/api/stats")["copies"], 3)
        archived = self.call("GET", "/api/projects?archived=1")
        self.assertEqual([p["name"] for p in archived], ["T"])
        self.assertEqual(len(self.call("GET", "/api/projects")), 1)

    def test_archive_zero_demand_and_normalize(self):
        a, b = self.project("A", 2), self.project("B")
        sid = self.spool()
        b_inst = self.child_id(a, b, 2)
        p = self.part(b_inst, spool_id=sid, filament_g=5, status="queue")
        self.print(p, 1)
        self.update(a, archived=1)
        self.assertEqual(self.get_part(p)["required_copies"], 0)
        self.assertEqual(self.get_part(p)["status"], "geplant")
        self.assertEqual(self.call("GET", "/api/parts?status=queue"), [])
        self.assertEqual(self.call("GET", "/api/spools")[0]["planned_g"], 0)
        self.assertEqual(self.call("GET", "/api/stats")["copies"], 0)
        self.assertEqual(self.call("GET", "/api/stats")["filament_booked_g"], 5)
        self.assertEqual(self.get_project(b_inst)["effective_runs"], 0)
        self.assertEqual(self.get_project(b_inst)["copies_total"], 0)
        self.update(a, archived=0)
        self.assertEqual(self.get_part(p)["required_copies"], 2)
        self.assertEqual(self.get_part(p)["status"], "geplant")
        self.call("PUT", f"/api/parts/{p}", {"status": "queue"})
        self.assertEqual(self.get_part(p)["copies_printed"], 1)
        self.assertEqual(self.call("GET", "/api/spools")[0]["planned_g"], 5)
        self.update(b_inst, archived=1)
        self.assertEqual(self.get_part(p)["required_copies"], 0)
        self.assertEqual(len(self.call("GET", "/api/projects")), 2)
        self.assertEqual(len(self.call("GET", "/api/projects?archived=1")), 1)
        self.assertEqual(len(self.call("GET", "/api/projects?include_archived=1")), 2)

    def test_quantity_edit_cascade_preserves_surplus(self):
        a, b = self.project("A"), self.project("B")
        sid = self.spool()
        b_inst = self.child_id(a, b, 2)
        p = self.part(b_inst, copies=2, filament_g=10, spool_id=sid)
        self.assertEqual(self.get_part(p)["required_copies"], 4)
        self.print(p, 2)
        self.assertEqual(self.get_part(p)["status"], "queue")
        link_id = self.get_project(a)["children"][0]["link_id"]
        self.call("PUT", f"/api/projects/{a}/subprojects/{link_id}", {"quantity": 1})
        self.assertEqual(self.get_part(p)["required_copies"], 2)
        self.assertEqual(self.get_part(p)["status"], "gedruckt")
        self.assertEqual(self.get_part(p)["spool_booked_g"], 20)
        self.call("PUT", f"/api/projects/{a}/subprojects/{link_id}", {"quantity": "2"})
        self.assertEqual(self.get_part(p)["required_copies"], 4)
        self.assertEqual(self.get_part(p)["status"], "queue")
        self.assertEqual(self.get_part(p)["copies_printed"], 2)
        self.assertEqual(self.get_part(p)["spool_booked_g"], 20)
        self.assertEqual(self.call("GET", "/api/spools")[0]["remaining_g"], 9980)
        self.call("PUT", f"/api/parts/{p}", {"notes": "no recount", "copies": 1})
        self.assertEqual(self.get_part(p)["copies_printed"], 2)
        self.assertEqual(self.get_part(p)["required_copies"], 2)
        self.assertEqual(self.get_part(p)["status"], "gedruckt")

    def test_deep_delete_instance_and_top_level_delete(self):
        t = self.project("T")
        pt = self.upload(t)
        stored = self.get_part(pt)["file_stored"]
        a = self.project("A")
        b_inst = self.child_id(a, t, 1)
        c_inst = self.child_id(b_inst, t, 1)
        own_response = self.client.post("/api/parts", data={"project_id": str(a), "name": "Own", "file": (io.BytesIO(b"own"), "own.stl")})
        self.assertEqual(own_response.status_code, 201, own_response.data)
        own_stored = own_response.get_json()["file_stored"]
        self.assertEqual(self.get_part(self.call("GET", f"/api/parts?project_id={b_inst}")[0]["id"])["file_stored"], stored)
        link_id = self.get_project(a)["children"][0]["link_id"]
        self.call("DELETE", f"/api/projects/{a}/subprojects/{link_id}")
        self.call("GET", f"/api/projects/{b_inst}", code=404)
        self.call("GET", f"/api/projects/{c_inst}", code=404)
        self.assertEqual(self.get_part(pt)["file_stored"], stored)
        self.assertTrue((self.m.FILES_DIR / stored).exists())
        self.assertTrue((self.m.FILES_DIR / own_stored).exists())
        self.call("DELETE", f"/api/projects/{a}")
        self.call("GET", f"/api/projects/{a}", code=404)
        self.assertTrue((self.m.FILES_DIR / stored).exists())
        self.assertFalse((self.m.FILES_DIR / own_stored).exists())
        d = self.project("D")
        e_inst = self.child_id(d, t, 1)
        self.call("DELETE", f"/api/projects/{d}")
        self.call("GET", f"/api/projects/{e_inst}", code=404)
        self.assertEqual(self.get_part(pt)["file_stored"], stored)
        self.assertTrue((self.m.FILES_DIR / stored).exists())
        with self.client.get(f"/api/parts/{pt}/file") as response:
            self.assertEqual(response.data, b"solid preserved\nendsolid\n")

    def test_self_and_descendant_sources_create_fresh_copies(self):
        a = self.project("A", 2)
        b_inst = self.child_id(a, a, 1)
        self.assertNotEqual(b_inst, a)
        self.assertEqual(self.get_project(b_inst)["name"], "A (2)")
        self.assertEqual(self.get_project(b_inst)["children"], [])
        c_inst = self.child_id(a, b_inst, 3)
        self.assertNotEqual(c_inst, b_inst)
        self.assertEqual(self.get_project(c_inst)["name"], "A (2) (2)")
        self.assertEqual(self.get_project(a)["children"][1]["quantity"], 3)
        self.sub(a, a, 1, code=201)

    def test_migration_converts_shared_links_to_instances(self):
        legacy = self.root / "migration.db"
        legacy_schema = self.m.SCHEMA.replace(
            "    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    parent_id INTEGER NOT NULL",
            "    parent_id INTEGER NOT NULL").replace(
            "    UNIQUE(parent_id, child_id),\n    CHECK(parent_id != child_id)",
            "    PRIMARY KEY (parent_id, child_id)")
        (self.m.FILES_DIR / "shared.stl").write_bytes(b"legacy file")
        with closing(sqlite3.connect(legacy)) as db, db:
            db.executescript(legacy_schema)
            for name, runs in (("A", 1), ("B", 1), ("C", 1), ("D", 1), ("E", 1)):
                db.execute("INSERT INTO projects (name, runs, created_at) VALUES (?,?,'2026')", (name, runs))
            db.execute("INSERT INTO parts (project_id, name, copies, copies_printed, status, spool_booked_g, file_stored, created_at)"
                       " VALUES (2,'Old',3,3,'gedruckt',45,'shared.stl','2026')")
            db.execute("INSERT INTO parts (project_id, name, copies, copies_printed, status, spool_booked_g, created_at)"
                       " VALUES (4,'Deep',2,2,'gedruckt',10,'2026')")
            db.executemany("INSERT INTO project_links (parent_id, child_id, quantity) VALUES (?,?,?)",
                           [(1, 2, 1), (2, 4, 3), (3, 2, 1), (5, 5, 1)])
        self.m.DB_PATH = legacy
        self.m.init_db()
        with closing(sqlite3.connect(self.m.DB_PATH)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            names = {r[0] for r in db.execute("SELECT name FROM projects")}
            self.assertEqual(names, {"A", "B", "C", "D", "E", "B (2)", "D (2)", "D (3)", "B (3)", "D (3) (2)"})
            link_cols = [r[1] for r in db.execute("PRAGMA table_info(project_links)")]
            self.assertIn("id", link_cols)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM project_links").fetchone()[0], 5)
        self.m.init_db()
        with closing(sqlite3.connect(self.m.DB_PATH)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 10)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
        a = self.call("GET", "/api/projects?all=1")
        by_name = {p["name"]: p for p in a}
        self.assertEqual(by_name["A"]["children"][0]["quantity"], 1)
        b_copy = self.get_project(by_name["A"]["id"])["children"][0]
        self.assertEqual(b_copy["name"], "B (2)")
        b_copy_id = b_copy["child_id"]
        b_copy_parts = self.call("GET", f"/api/parts?project_id={b_copy_id}")
        self.assertEqual((b_copy_parts[0]["copies_printed"], b_copy_parts[0]["status"],
                          b_copy_parts[0]["spool_booked_g"], b_copy_parts[0]["file_stored"]),
                         (0, "geplant", 0, "shared.stl"))
        self.assertEqual(self.get_project(b_copy["child_id"])["children"][0]["quantity"], 3)
        self.assertEqual(self.get_project(b_copy["child_id"])["children"][0]["name"], "D (2)")
        self.assertEqual(by_name["C"]["children"][0]["name"], "B (3)")
        template_b = self.get_project(by_name["B"]["id"])
        self.assertEqual(len(template_b["children"]), 1)
        self.assertEqual(template_b["children"][0]["name"], "D (3)")
        template_parts = self.call("GET", f"/api/parts?project_id={by_name['B']['id']}")
        self.assertEqual((template_parts[0]["copies_printed"], template_parts[0]["status"],
                          template_parts[0]["spool_booked_g"]), (3, "gedruckt", 45))
        deep_parts = self.call("GET", f"/api/parts?project_id={by_name['D']['id']}")
        self.assertEqual((deep_parts[0]["copies_printed"], deep_parts[0]["status"]), (2, "gedruckt"))
        self.assertTrue((self.m.FILES_DIR / "shared.stl").exists())
        self.assertEqual([c["child_id"] for c in by_name["E"]["children"]], [])

    def test_validation_cases(self):
        a, b = self.project("A"), self.project("B")
        self.sub(a, 9999, 1, code=404)
        self.sub(9999, b, 1, code=404)
        for value in (0, -1, 1.5, 1.0, True, False, None, "x", "", "1.5", [], {}, 2**31):
            with self.subTest(value=value):
                self.sub(a, b, value, code=400)
        self.sub(a, b, "2")
        self.assertEqual(self.get_project(a)["children"][0]["quantity"], 2)
        self.sub(a, None, 1, code=400)
        link_id = self.get_project(a)["children"][0]["link_id"]
        for value in (0, -1, 1.5, True, None, "abc"):
            with self.subTest(value=value):
                self.call("PUT", f"/api/projects/{a}/subprojects/{link_id}", {"quantity": value}, 400)
        self.call("PUT", f"/api/projects/{a}/subprojects/{link_id}", {"quantity": 3})
        self.assertEqual(self.get_project(a)["children"][0]["quantity"], 3)
        self.call("PUT", f"/api/projects/{a}/subprojects/9999", {"quantity": 1}, 404)
        c = self.project("C")
        self.call("PUT", f"/api/projects/{c}/subprojects/{link_id}", {"quantity": 1}, 404)
        self.call("DELETE", f"/api/projects/{a}/subprojects/9999", code=404)
        self.call("DELETE", f"/api/projects/{c}/subprojects/{link_id}", code=404)
        self.call("POST", "/api/projects", {"name": "a"}, 409)
        self.sub(a, a, 1)
        self.sub(a, self.get_project(a)["children"][0]["child_id"], 1)

    def test_v5_full_roundtrip_and_merge_remap(self):
        a, b, c, d = self.project("A", 2), self.project("B", 3), self.project("C", 2), self.project("D", 4)
        sid = self.spool()
        self.part(a, copies=2)
        self.part(b, copies=1)
        p = self.upload(c)
        self.call("PUT", f"/api/parts/{p}", {"filament_g": 10, "spool_id": sid})
        self.part(d, copies=1)
        b_inst = self.child_id(a, b, 4)
        c_inst = self.child_id(b_inst, c, 3)
        e_inst = self.child_id(a, d, 1)
        self.update(e_inst, archived=1)
        pc_inst = self.call("GET", f"/api/parts?project_id={c_inst}")[0]["id"]
        self.call("PUT", f"/api/parts/{pc_inst}", {"filament_g": 10, "spool_id": sid})
        self.print(pc_inst, 5)
        self.call("POST", f"/api/parts/{pc_inst}/unprint", {"copies": 2, "refund": False})
        before = self.call("GET", "/api/stats")
        payload, manifest = self.exported()
        self.assertEqual(manifest["version"], 5)
        self.assertEqual(len(manifest["project_links"]), 3)
        self.import_data(payload, "restore")
        self.assertEqual(self.call("GET", "/api/stats"), before)
        self.assertEqual(len(self.call("GET", "/api/projects")), 4)
        self.assertEqual(len(self.call("GET", "/api/projects?archived=1")), 1)
        projects = self.call("GET", "/api/projects?all=1")
        new_c_inst = next(pr for pr in projects if pr["name"] == "C (2)")
        imported_part = self.call("GET", f"/api/parts?project_id={new_c_inst['id']}")[0]
        self.assertEqual(imported_part["spool_booked_g"], 50)
        self.assertEqual(imported_part["copies_printed"], 3)
        self.assertEqual(imported_part["required_copies"], 24)
        with self.client.get(f"/api/parts/{imported_part['id']}/file") as response:
            self.assertEqual(response.data, b"solid preserved\nendsolid\n")
        old_ids = {pr["id"] for pr in projects}
        self.import_data(payload)
        merged = [pr for pr in self.call("GET", "/api/projects?all=1") if pr["id"] not in old_ids]
        merged_ids = {pr["id"] for pr in merged}
        self.assertEqual(len(merged), 7)
        for pr in merged:
            self.assertTrue(all(edge["child_id"] in merged_ids for edge in pr["children"]))
        after = self.call("GET", "/api/stats")
        self.assertEqual(after["filament_booked_g"], 100)
        self.assertEqual(after["copies"], before["copies"] * 2)

    def test_project_export_descendant_closure_archived_and_external_parents(self):
        a, b, c, external = self.project("A", 2), self.project("B", 3), self.project("C"), self.project("External", 7)
        self.upload(c)
        b_inst = self.child_id(a, b, 2)
        self.child_id(b_inst, c, 4)
        other_b = self.child_id(external, b, 5)
        self.assertNotEqual(b_inst, other_b)
        self.update(b_inst, archived=1)
        payload, manifest = self.exported(f"/api/export/project/{a}")
        self.assertEqual({p["name"] for p in manifest["projects"]}, {"A", "B (2)", "C (2)"})
        self.assertEqual(len(manifest["project_links"]), 2)
        self.assertEqual(sum(len(p["parts"]) for p in manifest["projects"]), 1)
        self.import_data(payload, "restore")
        imported_a = self.call("GET", "/api/projects")[0]
        self.assertEqual(imported_a["name"], "A")
        imported_b = self.get_project(imported_a["children"][0]["child_id"])
        self.assertEqual(imported_b["archived"], 1)
        self.assertEqual(imported_b["children"][0]["name"], "C (2)")
        self.assertEqual(len(self.call("GET", "/api/projects?all=1")), 3)
        imported_c = self.get_project(imported_b["children"][0]["child_id"])
        imported_part = self.call("GET", f"/api/parts?project_id={imported_c['id']}")[0]
        self.assertTrue(imported_part["file_stored"])
        with self.client.get(f"/api/parts/{imported_part['id']}/file") as response:
            self.assertEqual(response.data, b"solid preserved\nendsolid\n")

    def test_invalid_v5_restore_rolls_back_database_and_files(self):
        a = self.project("Keep")
        p = self.upload(a)
        payload, manifest = self.exported()
        original_files = {f.name: f.read_bytes() for f in self.m.FILES_DIR.iterdir()}
        manifest["projects"].append({"name": "B", "parts": []})
        malformed_links = [
            [{"parent_ref": 0, "child_ref": 1, "quantity": 1}, {"parent_ref": 1, "child_ref": 0, "quantity": 1}],
            [{"parent_ref": 0, "child_ref": 0, "quantity": 1}],
            [{"parent_ref": 0, "child_ref": 9, "quantity": 1}],
            [{"parent_ref": 0, "child_ref": 1, "quantity": 0}],
            [{"parent_ref": True, "child_ref": 1, "quantity": 1}],
            [{"parent_ref": 0, "child_ref": 1, "quantity": 1}] * 2,
        ]
        for links in malformed_links:
            manifest["project_links"] = links
            self.import_data(self.zip_manifest(manifest), "restore", 400)
            self.assertEqual(self.get_part(p)["project_id"], a)
            self.assertEqual({f.name: f.read_bytes() for f in self.m.FILES_DIR.iterdir()}, original_files)
        manifest["project_links"] = []
        manifest["projects"][0]["parts"].append({"name": "Bad", "copies": 0})
        files = {name: data for name, data in original_files.items()}
        self.import_data(self.zip_manifest(manifest, files), "restore", 400)
        self.assertEqual({f.name: f.read_bytes() for f in self.m.FILES_DIR.iterdir()}, original_files)
        self.assertEqual(self.get_project(a)["name"], "Keep")

    def test_versions_one_through_four_legacy_defaults(self):
        for version in range(1, 5):
            with self.subTest(version=version):
                manifest = {"format": "printmanager-export", "version": version,
                            "spools": [{"remaining_g": 950, "total_g": 1000}],
                            "projects": [{"name": "Legacy", "parts": [
                                {"name": "Printed", "copies": 2, "status": "gedruckt", "filament_g": 10, "spool_ref": 0},
                                {"name": "Open", "copies": 3, "status": "queue"}]}]}
                if version == 4:
                    manifest["projects"][0]["runs"] = 3
                    manifest["projects"][0]["parts"][0].update(copies_printed=7, spool_booked_g=90)
                self.import_data(self.zip_manifest(manifest), "restore")
                project = self.call("GET", "/api/projects")[0]
                self.assertEqual(project["runs"], 3 if version == 4 else 1)
                self.assertEqual(project["archived"], 0)
                self.assertEqual(project["children"], [])
                parts = self.call("GET", "/api/parts")
                printed = next(p for p in parts if p["name"] == "Printed")
                self.assertEqual(printed["copies_printed"], 7 if version == 4 else 2)
                self.assertEqual(printed["required_copies"], 6 if version == 4 else 2)
                self.assertEqual(printed["spool_booked_g"], 90 if version == 4 else 20)
                self.assertEqual(self.call("GET", "/api/spools")[0]["remaining_g"], 950)

    def test_deep_chain_and_self_copy(self):
        with closing(sqlite3.connect(self.m.DB_PATH)) as db, db:
            for i in range(1100):
                db.execute("INSERT INTO projects (name, created_at) VALUES (?,?)", (str(i), "2026"))
            ids = [r[0] for r in db.execute("SELECT id FROM projects ORDER BY id")]
            db.executemany("INSERT INTO project_links (parent_id, child_id, quantity) VALUES (?,?,1)", zip(ids, ids[1:]))
        p = self.part(ids[-1], copies=2)
        self.assertEqual(self.get_part(p)["required_copies"], 2)
        self.sub(ids[-1], ids[-1], 1)
        self.sub(ids[0], ids[0], 1)
        copy_root = self.get_project(ids[0])["children"][0]["child_id"]
        self.assertNotEqual(copy_root, ids[0])
        self.assertEqual(self.get_project(copy_root)["children"][0]["quantity"], 1)
        self.m.init_db()
        self.m.init_db()
        self.assertEqual(self.get_part(p)["required_copies"], 2)
        self.assertEqual(self.call("GET", "/api/stats")["copies"], 8)
        self.call("DELETE", f"/api/projects/{copy_root}")
        self.assertEqual(self.call("GET", "/api/stats")["copies"], 4)

    def test_batch_upload_and_slicing_routes_preserved(self):
        a, b = self.project("A", 2), self.project("B")
        b_inst = self.child_id(a, b, 3)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("nested/PART.STL", b"original zip stl")
            z.writestr("ignored.txt", b"text")
        response = self.client.post("/api/parts/batch", data={"project_id": str(b_inst), "copies": "2", "files": [
            (io.BytesIO(b"original stl"), "direct.stl"), (io.BytesIO(archive.getvalue()), "parts.zip")]})
        self.assertEqual(response.status_code, 201, response.data)
        parts = self.call("GET", f"/api/parts?project_id={b_inst}")
        self.assertEqual(len(parts), 2)
        self.assertTrue(all(p["required_copies"] == 6 for p in parts))
        expected = {b"original stl", b"original zip stl"}
        actual = set()
        for part in parts:
            download = self.client.get(f"/api/parts/{part['id']}/file")
            actual.add(download.data)
            download.close()
            response = self.client.post(f"/api/parts/{part['id']}/slice", json={}, environ_base={"REMOTE_ADDR": "192.0.2.1"})
            self.assertEqual(response.status_code, 403)
        self.assertEqual(actual, expected)
        source = (BASE / "static" / "app.js").read_text(encoding="utf-8-sig")
        self.assertIn('id="btn-slice-all"', source)
        self.assertIn('const targets = parts.filter((p) => p.file_stored)', source)

    def test_spool_transfer_and_zero_demand_booking(self):
        a, b = self.project("A", 3), self.project("B")
        first, second = self.spool(), self.spool()
        b_inst = self.child_id(a, b, 2)
        p = self.part(b_inst, spool_id=first, filament_g=10)
        self.assertEqual(self.get_part(p)["required_copies"], 2)
        self.print(p, 2)
        self.call("POST", f"/api/parts/{p}/unprint", {"copies": 1, "refund": False})
        self.call("PUT", f"/api/parts/{p}", {"spool_id": second, "notes": "transfer waste too"})
        self.assertEqual(self.get_part(p)["spool_booked_g"], 20)
        spools = {s["id"]: s for s in self.call("GET", "/api/spools")}
        self.assertEqual(spools[first]["remaining_g"], 10000)
        self.assertEqual(spools[second]["remaining_g"], 9980)
        self.update(a, archived=1)
        self.call("PUT", f"/api/parts/{p}", {"status": "montiert"})
        self.assertEqual(self.get_part(p)["copies_printed"], 1)
        self.assertEqual(self.get_part(p)["spool_booked_g"], 20)
        empty = self.part(b_inst, spool_id=second, status="gedruckt", filament_g=10)
        self.assertEqual(self.get_part(empty)["copies_printed"], 0)
        self.assertEqual(self.get_part(empty)["spool_booked_g"], 0)
        self.call("POST", f"/api/parts/{p}/unprint", {"copies": 1, "refund": False})
        self.assertEqual(self.get_part(p)["status"], "geplant")
        self.assertEqual(self.get_part(p)["spool_booked_g"], 20)
        self.call("PUT", f"/api/parts/{p}", {"spool_id": None})
        self.assertEqual(self.get_part(p)["spool_booked_g"], 0)
        self.assertEqual(next(s for s in self.call("GET", "/api/spools") if s["id"] == second)["remaining_g"], 10000)

    def test_part_edits_and_manual_completion_do_not_erase_or_rebook(self):
        a = self.project("A", 2)
        sid = self.spool()
        p = self.part(a, spool_id=sid, filament_g=10)
        self.print(p, 2)
        self.call("PUT", f"/api/parts/{p}", {"copies": 3, "status": "gedruckt", "notes": "dialog-style save"})
        self.assertEqual(self.get_part(p)["copies_printed"], 2)
        self.assertEqual(self.get_part(p)["status"], "queue")
        self.assertEqual(self.get_part(p)["spool_booked_g"], 20)
        self.call("PUT", f"/api/parts/{p}", {"status": "gedruckt"})
        self.assertEqual(self.get_part(p)["copies_printed"], 6)
        self.assertEqual(self.get_part(p)["spool_booked_g"], 60)
        self.call("POST", f"/api/parts/{p}/unprint", {"copies": 1, "refund": False})
        self.call("PUT", f"/api/parts/{p}", {"status": "gedruckt"})
        self.assertEqual(self.get_part(p)["spool_booked_g"], 70)
        self.update(a, runs=1)
        self.call("PUT", f"/api/parts/{p}", {"status": "gedruckt", "filament_g": 20})
        self.assertEqual(self.get_part(p)["copies_printed"], 6)
        self.assertEqual(self.get_part(p)["spool_booked_g"], 70)
        self.call("PUT", f"/api/parts/{p}", {"status": "queue"})
        self.assertEqual(self.get_part(p)["copies_printed"], 0)
        self.assertEqual(self.get_part(p)["spool_booked_g"], 0)
        self.assertEqual(self.call("GET", "/api/spools")[0]["remaining_g"], 10000)
        for value in (1.5, True, -1, 0):
            self.call("POST", f"/api/parts/{p}/print", {"copies": value}, 400)
            self.call("POST", f"/api/parts/{p}/unprint", {"copies": value}, 400)
        self.call("POST", f"/api/parts/{p}/print", {"copies": 4}, 400)

    def test_slicing_estimates_preserve_booking_in_isolated_files(self):
        a = self.project("A", 3)
        p = self.upload(a)
        sid = self.spool()
        self.call("PUT", f"/api/parts/{p}", {"spool_id": sid, "filament_g": 10})
        self.print(p, 2)
        exe = self.root / "fixture.exe"
        exe.write_bytes(b"fixture")
        profiles = {}
        for kind in self.m.PROFILE_KINDS:
            path = self.root / f"{kind}.json"
            path.write_text("{}", encoding="utf-8")
            profiles[kind] = str(path)
        self.m.SETTINGS_PATH.write_text(json.dumps({"slicer_path": str(exe), "profiles": profiles}), encoding="utf-8")

        def sliced(args, **kw):
            out = Path(args[args.index("--outputdir") + 1])
            self.assertTrue(out.is_relative_to(self.root))
            (out / "plate_1.gcode").write_text("; estimated printing time (normal mode) = 1h 2m\n; total filament used [g] = 3.5\n", encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch.object(self.m.tempfile, "gettempdir", return_value=str(self.root)), patch.object(self.m.subprocess, "run", side_effect=sliced):
            self.call("POST", f"/api/parts/{p}/slice", {})
        part = self.get_part(p)
        self.assertEqual((part["time_min"], part["filament_g"], part["copies_printed"], part["spool_booked_g"]), (62, 3.5, 2, 20))
        self.assertEqual(self.call("GET", "/api/spools")[0]["planned_g"], 3.5)
        self.assertEqual(list((self.root / "printmanager").iterdir()), [])

    def test_legacy_schema_migrates_without_losing_progress(self):
        legacy = self.root / "legacy.db"
        schema = self.m.SCHEMA.replace("    runs INTEGER NOT NULL DEFAULT 1,\n", "").replace("    archived INTEGER NOT NULL DEFAULT 0,\n", "").replace("    copies_printed INTEGER NOT NULL DEFAULT 0,\n", "").replace("    count INTEGER NOT NULL DEFAULT 1,\n", "")
        with closing(sqlite3.connect(legacy)) as db, db:
            db.executescript(schema)
            db.execute("INSERT INTO projects (name, created_at) VALUES ('Legacy', '2026')")
            db.execute("INSERT INTO parts (project_id, name, copies, status, spool_booked_g, created_at) VALUES (1,'Old',3,'gedruckt',45,'2026')")
        self.m.DB_PATH = legacy
        self.m.init_db()
        self.m.init_db()
        part = self.get_part(1)
        self.assertEqual((part["copies_printed"], part["required_copies"], part["spool_booked_g"]), (3, 3, 45))
        self.assertEqual(self.get_project(1)["children"], [])

    def test_javascript_syntax_translations_and_zero_demand(self):
        for name in ("app", "i18n"):
            source = (BASE / "static" / f"{name}.js").read_text(encoding="utf-8-sig")
            target = self.root / f"{name}.mjs"
            target.write_text(source, encoding="utf-8")
            result = subprocess.run(["node", "--check", str(target)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        source = (BASE / "static" / "app.js").read_text(encoding="utf-8-sig")
        expressions = "\n".join(line for line in source.splitlines() if line.startswith(("const requiredCopies =", "const openCopies =")))
        script = expressions + '\nif (requiredCopies({copies: 3, required_copies: 0}) !== 0 || requiredCopies({copies: 3}) !== 3 || requiredCopies({copies: 3, project_runs: 0}) !== 3 || openCopies({copies: 3, required_copies: 0, copies_printed: 5}) !== 0) process.exit(1);'
        result = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        translations = (BASE / "static" / "i18n.js").read_text(encoding="utf-8-sig")
        import re
        de, en = translations.split("  en: {", 1)
        self.assertEqual(set(re.findall(r'^    "([^"]+)":', de, re.M)),
                         set(re.findall(r'^    "([^"]+)":', en, re.M)))


if __name__ == "__main__":
    unittest.main()
