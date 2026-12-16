# PrintManager

A local web app for managing 3D-printing projects, parts, STL/3MF model files, print queues, and filament inventory. The UI is available in English and German.

This project was created with assistance from AI tools.

## Features

- Manage projects with a description, notes, URL, and number of print runs
- Manage parts across projects: status, priority, copies per set, print time, filament, spool, and model file (STL/3MF)
- Group parts by project and edit fields directly in tables
- Nest subprojects as independent copies (instances) with per-parent quantities; archived projects serve as templates
- Upload models (STL/3MF) by drag and drop or from a part form; preview them interactively and download the original files
- Open a model file in the configured slicer on the computer running PrintManager
- Slice a model with Anycubic Slicer Next and automatically apply estimated print time and filament per copy
- Choose printer, process, and filament profiles globally or override them for one slicing run
- Track partial printing, return defective copies without refunding consumed filament, or undo a mistaken completion with a filament refund
- View planned filament demand and shortages per spool group
- Archive completed projects without deleting their parts and files
- Export individual projects or a complete backup, including model files, as ZIP archives

## Screenshots

The screenshots use synthetic demo data; no personal projects or STL files are included.

<details>
<summary>View screenshots</summary>

### Dashboard
![PrintManager dashboard](docs/screenshots/dashboard.png)

### Project details
![Project details and parts](docs/screenshots/project.png)

### Parts list
![Grouped, editable parts list](docs/screenshots/parts.png)

### Print queue
![Print queue and per-copy progress](docs/screenshots/queue.png)

### Filament inventory
![Filament stock, planned demand, and shortages](docs/screenshots/filament.png)

### Archive
![Archived projects](docs/screenshots/archive.png)

</details>

## Requirements

- Python 3.10 or newer; Python 3.13 is recommended
- Flask 3.1
- A modern WebGL-capable browser for the 3D preview

Node.js is not needed at runtime. Three.js, STLLoader, 3MFLoader, OrbitControls, and fflate are bundled locally under `static/vendor/`; the preview does not require a CDN connection.

## Install and run on Windows

Open PowerShell in the project directory:

```powershell
python -m pip install -r requirements.txt
python app.py
```

Or double-click `start.bat` to start the server and open the local page in a browser.

Open the app at:

- Same computer: `http://localhost:5000`
- Local network: `http://<host-ip>:5000`
- Tailscale: `http://<tailscale-ip>:5000`

The server binds to `0.0.0.0` by default so other devices can connect. There is **no authentication, HTTPS, or access control**. Use only on trusted networks or a properly secured Tailscale network; do not expose port 5000 directly to the public internet.

Stop a foreground server with `Ctrl+C`.

## Data and configuration

Runtime data is stored in the project directory by default:

- `data.db` — SQLite database
- `files/` — uploaded original files
- `settings.json` — local settings, including slicer path and selected default profiles
- `server.log` — optional server log if output is redirected at launch

These files are ignored by Git and should not be committed.

The following environment variables can be set before launch:

| Variable | Default | Purpose |
| --- | --- | --- |
| `PM_DB` | `data.db` in the project directory | SQLite database path |
| `PM_FILES` | `files/` in the project directory | Uploaded files directory |
| `PM_SETTINGS` | `settings.json` in the project directory | Settings file path |
| `PM_PORT` | `5000` | HTTP port |
| `PM_SLICE_TIMEOUT` | `300` | Slicing timeout in seconds |

The parent directory for `PM_DB` must exist. The `PM_FILES` directory is created at startup if its parent exists. Both locations must be writable. Example:

```powershell
$env:PM_PORT = "5001"
python app.py
```

The database is created and additively migrated at startup. Export a full backup via **Dashboard → Backup (all)** before database changes or restores.

## Using the app

### Projects and parts

Open a project from the dashboard to manage its parts. The **Parts** tab groups all parts by project. Name, copies, status, print time per copy, filament per copy, spool, and priority can be edited directly in tables; changes are saved when a field loses focus.

Set a project's **Runs** to multiply its own parts; the **quantity** of an edge multiplies the instance below it (a parent's runs do not cascade into children). A project without a parent project still needs `copies × runs`. Runs can be changed in the project dialog or directly in the project view. Increasing demand can requeue completed parts; shrinking it never discards printed copies or recalculates booked filament.

### Nested subprojects as instances

In a project, choose any project as a template under **Subproject instances**, enter a positive integer **Quantity per parent set**, and add it. This creates a fresh, independent copy (instance) of the template nested under the parent, including deep copies of the template's own subproject instances with the same quantities. Archived projects also serve as templates; the created instance is always active. Choosing the project itself or one of its descendants is allowed because every instance is a brand-new project. Name collisions are resolved with suffixes like " (2)", " (3)".

Each instance has its own parts, progress and bookings; the template and other instances are never affected. STL files on disk are shared: instances reference the template's stored file, so storage is not duplicated, and a file is only deleted when no part references it anymore. Upload, bulk status changes and **Slice all** affect only the opened project's own parts, not descendants.

The instance list shows each child with an editable quantity and its subtree progress (`done/total copies (pct%)`); removing an entry deletes that instance including its parts and its own subprojects — its progress is lost — while the template stays untouched. Deleting a project also deletes its child instances recursively. The dashboard lists only active top-level projects (projects without a parent); child instances are opened from their parent's project view. Archived templates and archived instances appear in the Archive tab.

**Demand math.** Define the multiplier `M(p)` of a project as:

- Project with no incoming link (root): `M(p) = 1`.
- Instance with incoming link(s): `M(p) = sum(link quantity × M(parent))`.
- Archived project: its effective demand is `0` for its whole subtree path.

Required copies of a part: `copies × runs(own project) × M(project)`; open copies: `max(required − copies_printed, 0)`. Required may be `0`. Runs and link quantities must be integers from 1 through 2147483647; each project's demand and each part's demand are limited to JavaScript's safe integer maximum (9007199254740991).

For example: Anlage (1 run) contains Modul ×10; Modul (1 run) contains Halter ×2 → Halter needs `2 copies × 1 run × 10 = 20` copies.

Changing runs or quantities, archiving, adding/removing instances and imports normalize statuses across the whole affected tree: completed parts with insufficient copies return to the queue; satisfied positive demand marks open parts printed. A queued part with zero demand becomes Planned and leaves the queue. Reactivating such a Planned part does not automatically queue it; explicitly enqueue it when needed. Printed counts, surplus and `spool_booked_g` are never reduced or recalculated by these changes.

**Migration from shared links.** Databases created by older versions with reusable/shared subproject links are converted once on first start (schema version 1): every link's child project is deep-copied into a fresh instance and the link is repointed to that copy, so previously shared children become an independent instance per parent. Originals keep their name, progress and bookings and become ordinary top-level projects afterwards. The conversion is idempotent and runs only once.

Project fields:

- Name
- Description
- Multi-line notes
- URL, displayed as a link in the project view

### STL and 3MF files

Drop one or more STL/3MF files or ZIP archives onto the browser window, or select a single STL/3MF from **+ Part**. During upload, choose an existing project or create one; the current project is preselected. Batch imports create one part per STL/3MF (including nested ZIP entries, case-insensitive) with a shared copies value; other ZIP contents are ignored. Single-file uploads also allow a custom name and filament spool.

Batch limits: 200 candidate files, 2000 ZIP entries, 8 MiB ZIP metadata per archive (no ZIP64), 128 MiB per model, 512 MiB expanded in total, and a maximum compression ratio of 200:1; the HTTP upload limit is 512 MiB including multipart overhead. Corrupt/encrypted entries and empty files are skipped with a result summary. Limit violations or storage/database failures roll back the entire batch and remove its stored files. Original file bytes are preserved; model contents are not validated on the server.

The preview is interactive and generated in the browser from the stored file; no separate preview image is saved. Downloads return the original file. STL and 3MF are supported for upload and preview; 3MF preview shows the colors stored in the file where available.

### Slicer and automatic estimates

Configure the slicer under **Settings**. **Detect** checks known install locations for Anycubic Slicer Next and Anycubic Slicer. Opening a model file with the slicer button creates a temporary copy with the original filename in `%TEMP%\printmanager\` and passes it to the slicer; STL and 3MF are both passed through unchanged (the slicer must support the format).

For Anycubic, Orca, and Bambu slicers, `--single-instance` is passed so subsequent files are sent to the running slicer instance rather than opening another window.

Select default **Printer**, **Process**, and **Filament** profiles in Settings. The clock button on a part opens a slicing dialog where the profiles can be overridden for that run. Anycubic Slicer Next slices headlessly with automatic orientation (`--orient 1`); the resulting G-code is parsed for print time and filament usage, which are saved per copy. In the project view, **Slice estimates for all parts** runs this for every stored model file (STL/3MF) in the project one after another and reports a success/failure summary. Slicing is local-only, requires compatible profiles, and has a 300-second default timeout configurable with `PM_SLICE_TIMEOUT`.

Opening the slicer, selecting profiles, and slicing are restricted to the computer running the server (loopback). From other network devices, these actions return an error. The slicer itself always opens on the server computer.

### Queue and print progress

Part statuses are **Planned**, **In queue**, **Printed**, and **Assembled**. In the queue, enter how many copies were printed and click **Record print**. Partial prints stay in the queue; reaching the global required quantity (`copies × effective sets`, including nested demand) changes the part to **Printed**.

Changing a table status to **Printed** or **Assembled** fills any missing required copies but preserves surplus. Explicitly resetting a completed part to an open status clears its print progress and refunds the corresponding per-copy consumption, capped at the booked amount; existing waste is not recalculated. Editing other fields never rewrites progress.

The **−1** action removes one printed copy. It returns the part to the queue only if positive demand is now unsatisfied; surplus may keep it complete, and zero demand leaves it out of the queue. Choose why:

- **Defective** — the filament remains consumed as waste.
- **Mis-click** — the filament is credited back to the spool.

This action is available in the Parts tab, project view, and for partial parts in the queue.

### Filament inventory

Parts can be assigned to spool groups. Each newly printed copy incrementally books its current filament-per-copy estimate; partial prints book only that amount. `spool_booked_g` records actual cumulative consumption, including waste, and is not recomputed from the current progress, target or estimate. Every instance books its own consumption; templates are not charged for their instances.

The **Filament** tab shows stock, open planned demand, and shortage per spool group. Available stock is calculated as `remaining weight on the current spool + (spool count − 1) × weight per spool`. Open demand accounts for project runs and already printed copies. Demand without a spool assignment is listed separately.

The spool count represents identical spools; total and remaining weights are maintained per spool. Refilling adds a weight in grams. If the amount crosses full-spool boundaries, the count and remainder are adjusted accordingly. Consumption advances through spools one at a time.

### Archive

Use **Archive** on a dashboard card to hide a project without deleting data. The **Archive** tab can restore or open it; parts, files, notes and exports remain. Archived nodes contribute no production demand and stop their outgoing paths. Archived projects remain usable as templates: adding one as a subproject creates a fresh active instance. Archived templates and archived instances are listed in the Archive tab regardless of nesting. Counts and filament already consumed are retained. Reactivation recalculates graph demand using the status rules above.

### Import and export

- **Project view → Export** exports that project, its parts, referenced spools, and files.
- **Dashboard → Backup (all)** exports every project, spool, and model file.
- **Dashboard → Import → Merge** adds imported projects and spools without replacing existing data.
- **Dashboard → Import → Overwrite** deletes all existing projects, parts, and spools before restoring the archive. Make a backup first.

ZIP archives contain a versioned `manifest.json` and referenced files. The current format is **version 5**; versions 1 through 4 remain accepted (missing runs default to 1, archived to 0, and links to none). Missing legacy print progress is derived from status and own runs; missing booked filament is derived from that progress without charging the imported spool again. Newer unsupported versions are rejected.

A project export includes the complete descendant instance closure, including archived instances, each project/part/file once, with referenced spools and all links internal to that closure. The parent of an exported instance is external and omitted; after importing a subset, the imported root becomes a top-level project and global demand can differ from the source. Printed counts and bookings are nevertheless preserved. A full backup preserves all relationships. `project_links` contains zero-based `parent_ref`/`child_ref` indices into the manifest's `projects` array and positive integer `quantity`. Import creates fresh project IDs before remapping links; merge never silently connects to existing same-named projects. Invalid/cyclic imports roll back database changes and newly stored files, including in overwrite mode; old files are removed only after a successful restore.

## API overview

The Flask server provides the JSON API. Mutation routes generally expect JSON unless noted otherwise.

| Method | Route | Purpose |
| --- | --- | --- |
| `GET` | `/api/projects` | Top-level projects with subtree progress/totals; `?archived=1` archived only (any nesting), `?include_archived=1` all top-level, `?all=1` every project |
| `POST` | `/api/projects` | Create a project |
| `GET` | `/api/projects/<id>` | Get one project |
| `PUT` | `/api/projects/<id>` | Update a project |
| `DELETE` | `/api/projects/<id>` | Delete a project including its parts/files and all of its subproject instances recursively (files still referenced elsewhere are kept) |
| `POST` | `/api/projects/<id>/subprojects` | Add a subproject instance: `{"source_id": id, "quantity": n}` deep-copies the source as a fresh active child |
| `PUT`, `DELETE` | `/api/projects/<id>/subprojects/<link_id>` | Set `{"quantity": n}` or delete the link and the child instance recursively |
| `POST` | `/api/projects/<id>/tree-bulk` | Set `{"status": …}` and/or `{"spool_id": …}` for all parts of the project and its subprojects |
| `GET` | `/api/parts?project_id=<id>&status=<status>` | List parts; filters are optional |
| `POST` | `/api/parts` | Create a part; JSON or multipart with `file` |
| `POST` | `/api/parts/batch` | Import STL/3MF/ZIP files; multipart `files` (repeated), `project_id`, `copies`; returns `created`/`skipped` |
| `GET` | `/api/parts/<id>` | Get one part |
| `PUT` | `/api/parts/<id>` | Update part fields or status |
| `POST` | `/api/parts/<id>/print` | Record printed copies (`{"copies": n}`) |
| `POST` | `/api/parts/<id>/unprint` | Return printed copies to the queue; `refund` controls filament refund |
| `DELETE` | `/api/parts/<id>` | Delete a part and refund booked filament |
| `POST` | `/api/parts/<id>/file` | Replace the model file (multipart) |
| `GET` | `/api/parts/<id>/file` | Download the original file |
| `POST` | `/api/parts/<id>/open-explorer` | Show the source file in Windows Explorer |
| `POST` | `/api/parts/<id>/open-slicer` | Open the model file in the configured slicer (local only) |
| `POST` | `/api/parts/<id>/slice` | Slice a model and save time/filament estimates (local only) |
| `GET` | `/api/slicer/profiles` | List printer, process, and filament profiles (local only) |
| `GET`, `PUT` | `/api/settings` | Read/update settings and slicer profiles (local only) |
| `POST` | `/api/queue/reorder` | Reorder the queue (`{"ids": [...]}`) |
| `GET`, `POST` | `/api/spools` | List/create spools |
| `PUT`, `DELETE` | `/api/spools/<id>` | Update/delete a spool |
| `POST` | `/api/spools/<id>/refill` | Add filament (`{"amount_g": n}`) |
| `GET` | `/api/stats` | Dashboard statistics |
| `GET` | `/api/export/project/<id>` | Download a project ZIP |
| `GET` | `/api/export/full` | Download a full backup |
| `POST` | `/api/import` | Import a ZIP; multipart fields `file`, `mode` (`merge`/`restore`) |

API error messages follow the request's `Accept-Language` header (`en`/`de`). Project reads include `children` (with `link_id`, subtree progress and `effective_runs`), `parents`, `effective_runs`, `own_totals` and aggregated total fields. Part reads/mutations include `effective_runs` and `required_copies`; `project_runs` on joined part reads remains the project's local configured runs, not its global multiplier. Queue reads exclude satisfied/zero-demand parts.

## Development and tests

There is no separate build/lint/typecheck system. Run the isolated integration suite (Python standard-library unittest; Node.js required for both JS syntax checks):

```powershell
python -m py_compile app.py test_subprojects.py
python -m unittest -v test_subprojects
git diff --check
```

The suite sets `PM_DB`, `PM_FILES` and `PM_SETTINGS` before importing the application and uses only temporary data. It checks nested instance trees, quantities/runs, the link-to-instance migration, archive and status normalization, instance booking/waste, v5 restore/merge/closure exports, legacy imports, batch upload regression, and both JS modules via temporary `.mjs` copies with `node --check`. It also checks zero-demand frontend calculations and DE/EN translation-key parity. Never run restore-import, delete, or migration tests against a personal `data.db`. Browser interactions and a real slicer still require a manual smoke test.

## Project layout

```text
app.py                         Flask API, SQLite, uploads, migrations, import/export, slicing
static/index.html              HTML structure and dialogs
static/app.js                  UI, events, tables, 3D preview
static/i18n.js                 English/German translations
static/style.css               Styling
static/vendor/                 Locally bundled Three.js modules
files/                         Runtime uploads; not versioned
settings.json                  Local settings; not versioned
data.db                        Runtime database; not versioned
```

---

# Deutsch

Eine lokale Web-App zur Verwaltung von 3D-Druckprojekten, Teilen, STL-/3MF-Modelldateien, Druckwarteschlange und Filamentbestand. Die Oberfläche ist auf Deutsch und Englisch verfügbar.

Dieses Projekt wurde mit Unterstützung von KI-Tools erstellt.

## Funktionen

- Projekte mit Beschreibung, Notiz, URL und Anzahl an Durchläufen verwalten
- Teile projektübergreifend verwalten: Status, Priorität, Kopien pro Satz, Druckzeit, Filament, Spule und Modelldatei (STL/3MF)
- Teilelisten nach Projekt gruppieren; Felder direkt in Tabellen bearbeiten
- Unterprojekte als unabhängige Kopien (Instanzen) mit Menge je Elternsatz verschachteln; archivierte Projekte dienen als Vorlagen
- STL/3MF per Drag-and-drop oder im Teile-Dialog hochladen, interaktiv in 3D ansehen und Original herunterladen
- Modelldateien im konfigurierten Slicer auf dem Rechner öffnen, auf dem der PrintManager läuft
- Modelle mit Anycubic Slicer Next per CLI slicen und geschätzte Druckzeit sowie Filament pro Kopie automatisch übernehmen
- Drucker-, Prozess- und Filamentprofile als Standard wählen oder je Slicing-Lauf überschreiben
- Teilfortschritt erfassen, fehlerhafte Kopien ohne Filamenterstattung zurücknehmen oder eine versehentliche Fertigmeldung samt Filamentbuchung rückgängig machen
- Offenen Filamentbedarf und Fehlmengen je Spulengruppe anzeigen
- Einzelprojekte oder Komplettsicherungen einschließlich Modelldateien als ZIP exportieren und importieren
- Abgeschlossene Projekte archivieren, ohne Teile und Dateien zu löschen

## Screenshots

Die Screenshots verwenden ausschließlich synthetische Demodaten; persönliche Projekte und STL-Dateien sind nicht enthalten. Die englischsprachige Screenshot-Galerie steht oben im englischen Abschnitt.

## Voraussetzungen

- Python 3.10 oder neuer; Python 3.13 wird empfohlen
- Flask 3.1
- Aktueller Browser mit WebGL-Unterstützung für die 3D-Vorschau

Node.js wird zur Laufzeit nicht benötigt. Three.js, STLLoader, 3MFLoader, OrbitControls und fflate sind lokal unter `static/vendor/` eingebunden; für die Vorschau ist keine CDN-Verbindung nötig.

## Installation und Start unter Windows

PowerShell im Projektverzeichnis öffnen:

```powershell
python -m pip install -r requirements.txt
python app.py
```

Alternativ `start.bat` doppelklicken, um den Server zu starten und die lokale Seite im Browser zu öffnen.

Die App ist erreichbar unter:

- Auf demselben Rechner: `http://localhost:5000`
- Im lokalen Netz: `http://<IP-des-Rechners>:5000`
- Über Tailscale: `http://<Tailscale-IP>:5000`

Der Server bindet standardmäßig an `0.0.0.0`, damit andere Geräte ihn erreichen können. Es gibt **keine Anmeldung, HTTPS- oder Berechtigungsprüfung**. Nur in vertrauenswürdigen Netzwerken bzw. über ein entsprechend abgesichertes Tailscale-Netz verwenden; Port 5000 nicht ungeschützt ins Internet freigeben.

Einen im Vordergrund laufenden Server mit `Ctrl+C` beenden.

## Daten und Konfiguration

Laufzeitdaten liegen standardmäßig im Projektverzeichnis:

- `data.db` – SQLite-Datenbank
- `files/` – hochgeladene Originaldateien
- `settings.json` – lokale Einstellungen, u. a. Slicer-Pfad und Standardprofile
- `server.log` – optionales Server-Log, falls die Ausgabe beim Start umgeleitet wird

Diese Dateien sind in `.gitignore` ausgeschlossen und gehören nicht ins Git-Repository.

Folgende Umgebungsvariablen können vor dem Start gesetzt werden:

| Variable | Standard | Zweck |
| --- | --- | --- |
| `PM_DB` | `data.db` im Projektordner | Pfad zur SQLite-Datenbank |
| `PM_FILES` | `files/` im Projektordner | Ordner für hochgeladene Dateien |
| `PM_SETTINGS` | `settings.json` im Projektordner | Pfad zur Einstellungsdatei |
| `PM_PORT` | `5000` | HTTP-Port |
| `PM_SLICE_TIMEOUT` | `300` | Zeitlimit für Slicing in Sekunden |

Der übergeordnete Ordner für `PM_DB` muss existieren; der Ordner für `PM_FILES` wird beim Start angelegt, sofern sein übergeordneter Ordner existiert. Beide Pfade müssen beschreibbar sein. Beispiel:

```powershell
$env:PM_PORT = "5001"
python app.py
```

Die Datenbank wird beim Programmstart angelegt bzw. mit erforderlichen Spalten erweitert. Vor Datenbankänderungen oder Wiederherstellungen empfiehlt sich ein Export über **Dashboard → Backup (alles)**.

## Bedienung

### Projekte und Teile

Auf dem Dashboard ein Projekt öffnen, um dessen Teile zu verwalten. Im Reiter **Teile** sind alle Teile projektweise gruppiert. Name, Kopien, Status, Druckzeit pro Kopie, Filament pro Kopie, Spule und Priorität lassen sich direkt in Tabellen bearbeiten; Änderungen werden beim Verlassen des Feldes gespeichert.

Mit **Durchläufen** werden die eigenen Teile multipliziert; die **Menge** einer Kante multipliziert die darunter hängende Instanz (Durchläufe eines Elternprojekts kaskadieren nicht in Kinder). Ein Projekt ohne Elternprojekt benötigt weiterhin `Kopien × Durchläufe`. Durchläufe lassen sich im Dialog oder direkt in der Projektansicht ändern. Mehr Bedarf kann fertige Teile zurück in die Queue stellen; sinkender Bedarf verwirft weder gedruckte Kopien noch berechnet er Filamentbuchungen neu.

### Verschachtelte Unterprojekte als Instanzen

In der Projektansicht unter **Unterprojekt-Instanzen** ein beliebiges Projekt als Vorlage wählen, eine positive ganzzahlige **Menge je Elternsatz** angeben und einfügen. Dadurch wird eine frische, eigenständige Kopie (Instanz) der Vorlage unter dem Elternprojekt angelegt, einschließlich tiefer Kopien der eigenen Unterprojekt-Instanzen der Vorlage mit denselben Mengen. Auch archivierte Projekte dienen als Vorlagen; die erzeugte Instanz ist immer aktiv. Das Projekt selbst oder eigene Nachkommen zu wählen ist zulässig, da jede Instanz ein neues Projekt ist. Namenskonflikte werden mit Suffixen wie „ (2)“, „ (3)“ aufgelöst.

Jede Instanz besitzt eigene Teile, eigenen Fortschritt und eigene Buchungen; Vorlage und andere Instanzen bleiben unberührt. STL-Dateien werden auf der Festplatte geteilt: Instanzen referenzieren die gespeicherte Datei der Vorlage, der Speicherplatz wird also nicht dupliziert, und eine Datei wird erst gelöscht, wenn kein Teil mehr darauf verweist. Upload, Sammelstatus und **Alle slicen** betreffen nur die eigenen Teile des geöffneten Projekts, nicht die Nachkommen.

Die Instanzliste zeigt je Kind eine änderbare Menge und den Teilbaumfortschritt (`fertig/gesamt Kopien (pct%)`); das Entfernen löscht diese Instanz einschließlich ihrer Teile und ihrer eigenen Unterprojekte – ihr Fortschritt geht verloren –, während die Vorlage unverändert bleibt. Das Löschen eines Projekts entfernt auch seine Kind-Instanzen rekursiv. Das Dashboard listet nur aktive Top-Level-Projekte (Projekte ohne Elternprojekt); Kind-Instanzen werden über die Projektansicht ihres Elternprojekts geöffnet. Archivierte Vorlagen und archivierte Instanzen erscheinen im Reiter Archiv.

**Bedarfsformel.** Der Multiplikator `M(p)` eines Projekts ist:

- Projekt ohne eingehende Kante (Wurzel): `M(p) = 1`.
- Instanz mit eingehender(n) Kante(n): `M(p) = Summe(Kantenmenge × M(Elternprojekt))`.
- Archiviertes Projekt: sein effektiver Bedarf ist `0` für den gesamten Teilbaumpfad.

Benötigte Kopien eines Teils: `Kopien × Durchläufe(eigenes Projekt) × M(Projekt)`; offene Kopien: `max(Bedarf − copies_printed, 0)`. Der Bedarf darf `0` sein. Durchläufe und Kantenmengen müssen Ganzzahlen von 1 bis 2147483647 sein; der Bedarf je Projekt und je Teil ist auf JavaScripts sichere Ganzzahlgrenze (9007199254740991) begrenzt.

Beispiel: Anlage (1 Durchlauf) enthält Modul ×10; Modul (1 Durchlauf) enthält Halter ×2 → Halter benötigt `2 Kopien × 1 Durchlauf × 10 = 20` Kopien.

Durchlauf-/Mengenänderungen, Archivierung, das Einfügen/Entfernen von Instanzen und Importe normalisieren die Status über den gesamten betroffenen Baum: Fertige Teile mit zu wenig Kopien kommen zurück in die Queue; erfüllter positiver Bedarf markiert offene Teile als gedruckt. Queue-Teile ohne Bedarf wechseln auf Geplant und verlassen die Queue. Ein so geplantes Teil wird bei Reaktivierung nicht automatisch eingereiht; bei Bedarf ausdrücklich in die Queue stellen. Gedruckte Mengen, Überproduktion und `spool_booked_g` werden dabei niemals gekürzt oder neu berechnet.

**Migration von gemeinsamen Referenzen.** Datenbanken älterer Versionen mit wiederverwendeten/gemeinsamen Unterprojekt-Referenzen werden beim ersten Start einmalig konvertiert (Schemaversion 1): Das Kindprojekt jeder Kante wird als frische Instanz tiefkopiert und die Kante auf diese Kopie umgebogen; zuvor gemeinsame Kinder werden so zu einer unabhängigen Instanz je Elternprojekt. Originale behalten Name, Fortschritt und Buchungen und sind danach gewöhnliche Top-Level-Projekte. Die Konvertierung ist idempotent und läuft nur einmal.

Projektfelder:

- Name
- Beschreibung
- Mehrzeilige Notiz
- URL, die in der Projektansicht als Link erscheint

### STL- und 3MF-Dateien

Eine oder mehrere STL-/3MF-Dateien oder ZIP-Archive auf das Browserfenster ziehen oder eine einzelne STL/3MF über **+ Teil** auswählen. Beim Upload ein vorhandenes Projekt wählen oder ein neues anlegen; das aktuelle Projekt ist vorausgewählt. Sammelimporte erstellen je STL/3MF ein Teil (auch aus ZIP-Unterordnern, unabhängig von Groß-/Kleinschreibung) mit gemeinsamer Kopienzahl; andere ZIP-Inhalte werden ignoriert. Einzeluploads erlauben zusätzlich einen eigenen Namen und eine Filamentspule.

Sammelimport-Limits: 200 Dateikandidaten, 2000 ZIP-Einträge, 8 MiB ZIP-Metadaten je Archiv (kein ZIP64), 128 MiB pro Modell, insgesamt 512 MiB entpackt und maximal 200:1 Kompressionsverhältnis; das HTTP-Uploadlimit beträgt 512 MiB einschließlich Multipart-Overhead. Beschädigte/verschlüsselte Einträge und leere Dateien werden mit Ergebnisübersicht übersprungen. Limitüberschreitungen oder Speicher-/Datenbankfehler rollen den gesamten Sammelimport zurück und entfernen dessen gespeicherte Dateien. Originalbytes bleiben erhalten; der Modellinhalt wird serverseitig nicht validiert.

Die Vorschau wird interaktiv im Browser aus der gespeicherten Datei erzeugt; ein separates Vorschaubild wird nicht gespeichert. Downloads liefern die Originaldatei zurück. STL und 3MF werden für Upload und Vorschau unterstützt; die 3MF-Vorschau zeigt vorhandene im Datei gespeicherte Farben an.

### Slicer und automatische Schätzwerte

Unter **⚙ Einstellungen** den Slicer konfigurieren. **Automatisch suchen** prüft bekannte Installationspfade für Anycubic Slicer Next und Anycubic Slicer. Beim Öffnen per 🧩 wird eine temporäre Kopie mit Originalnamen in `%TEMP%\printmanager\` erstellt und an den Slicer übergeben; STL und 3MF werden unverändert durchgereicht (der Slicer muss das Format unterstützen).

Für Anycubic, Orca und Bambu wird `--single-instance` verwendet, damit weitere Dateien in die laufende Slicer-Instanz geladen werden.

In den Einstellungen Standardprofile für **Drucker**, **Prozess** und **Filament** wählen. Der ⏱-Button öffnet für jedes Teil einen Slicing-Dialog, in dem Profile für diesen Lauf überschrieben werden können. In der Projektansicht slict **Schätzwerte für alle slicen** nacheinander alle gespeicherten Modelldateien (STL/3MF) des Projekts und fasst Erfolg/Fehler zusammen. Anycubic Slicer Next slict headless mit automatischer Ausrichtung (`--orient 1`); aus dem G-Code werden Druckzeit und Filament ermittelt und pro Kopie im Teil gespeichert. Slicing ist nur lokal möglich, benötigt kompatible Profile und hat standardmäßig ein Zeitlimit von 300 Sekunden (`PM_SLICE_TIMEOUT`).

Slicer öffnen, Profile lesen/speichern und Slicing sind auf den Rechner beschränkt, auf dem der Server läuft (Loopback). Der Slicer öffnet sich immer auf dem Server-Rechner.

### Queue und Druckfortschritt

Statuswerte: **Geplant**, **In Queue**, **Gedruckt**, **Montiert**. In der Queue die fertig gedruckten Kopien eintragen und **Druck erfassen** klicken. Teilweise gedruckte Teile bleiben in der Queue. Bei erreichtem globalem Bedarf (`Kopien × effektive Sätze`, einschließlich Verschachtelung) wechselt das Teil auf **Gedruckt**.

Ein manuelles Setzen auf **Gedruckt** oder **Montiert** ergänzt fehlende benötigte Kopien und erhält Überproduktion. Ausdrückliches Zurücksetzen eines fertigen Teils auf einen offenen Status löscht den Druckfortschritt und erstattet den zugehörigen Pro-Kopie-Verbrauch, begrenzt auf die gebuchte Menge; vorhandener Ausschuss wird nicht neu berechnet. Andere Feldänderungen schreiben den Fortschritt niemals um.

Die Aktion **−1** nimmt eine gedruckte Kopie zurück. Nur wenn dadurch positiver Bedarf offen ist, kommt das Teil zurück in die Queue; Überproduktion kann es fertig halten, Nullbedarf bleibt außerhalb der Queue. Dabei wird nach dem Grund gefragt:

- **Fehlerhaft** – Filament bleibt als Ausschuss verbraucht.
- **Verklickt** – Filament wird der Spule gutgeschrieben.

Die Aktion ist in der Teileliste, Projektansicht und bei teilweise gedruckten Teilen in der Queue verfügbar.

### Filamentbestand

Teile können Spulengruppen zugewiesen werden. Jede neu gedruckte Kopie bucht inkrementell ihren aktuellen Pro-Kopie-Filamentwert; Teildrucke buchen nur diesen Anteil. `spool_booked_g` erfasst den tatsächlichen kumulierten Verbrauch einschließlich Ausschuss und wird nicht aus aktuellem Fortschritt, Ziel oder Schätzwert neu berechnet. Jede Instanz bucht ihren eigenen Verbrauch; Vorlagen werden für ihre Instanzen nicht belastet.

Der Reiter **Filament** zeigt Bestand, offenen Bedarf und Fehlmenge je Spulengruppe. Verfügbarer Bestand ist `Restgewicht der angebrochenen Spule + (Anzahl − 1) × Gewicht pro Spule`. Offener Bedarf berücksichtigt Projektdurchläufe und bereits gedruckte Kopien. Bedarf ohne Spulenzuweisung wird separat angezeigt.

Die Anzahl bezeichnet gleichartige Spulen; Gesamt- und Restgewicht werden pro Spule geführt. Nachfüllen addiert Gramm. Werden volle Spulengewichte überschritten, erhöhen sich Spulenanzahl und Rest der letzten Spule. Verbrauch läuft Spule für Spule.

### Archiv

**Archivieren** blendet ein Projekt ohne Datenverlust aus. Im Reiter **Archiv** lässt es sich reaktivieren oder öffnen; Teile, Dateien, Notizen und Export bleiben erhalten. Archivierte Knoten erzeugen keinen Produktionsbedarf und stoppen ausgehende Pfade. Archivierte Projekte bleiben als Vorlagen nutzbar: Beim Einfügen als Unterprojekt entsteht eine frische aktive Instanz. Archivierte Vorlagen und archivierte Instanzen erscheinen unabhängig von der Verschachtelungstiefe im Reiter Archiv. Gedruckte Mengen und bereits verbrauchtes Filament bleiben erhalten. Reaktivierung berechnet den Graphbedarf gemäß den obigen Statusregeln neu.

### Import und Export

- **Projektansicht → Export** exportiert das Projekt, seine Teile, zugewiesene Spulen und Dateien.
- **Dashboard → Backup (alles)** exportiert alle Projekte, Spulen und Modelldateien.
- **Dashboard → Import → Anhängen** fügt zusätzliche Projekte und Spulen hinzu; bestehende Daten bleiben.
- **Dashboard → Import → Überschreiben** löscht alle vorhandenen Projekte, Teile und Spulen und stellt dann das Archiv wieder her. Vorher ein Backup anlegen.

ZIP-Dateien enthalten ein versioniertes `manifest.json` und referenzierte Dateien. Aktuelles Format ist **Version 5**; Versionen 1 bis 4 bleiben kompatibel (fehlende Durchläufe werden 1, Archivstatus 0, Verknüpfungen leer). Fehlender älterer Fortschritt wird aus Status und eigenen Durchläufen abgeleitet; fehlende Filamentbuchungen aus diesem Fortschritt, ohne die importierte Spule erneut zu belasten. Neuere nicht unterstützte Versionen werden abgewiesen.

Ein Projektexport enthält die vollständige Nachkommen-Instanzmenge einschließlich archivierter Instanzen, jedes Projekt/Teil/jede Datei einmal, mit referenzierten Spulen und allen internen Kanten. Der Elternprojekt-Verweis einer exportierten Instanz ist extern und entfällt; nach Teilimport wird die importierte Wurzel zum Top-Level-Projekt und der globale Bedarf kann von der Quelle abweichen. Gedruckte Mengen und Buchungen bleiben trotzdem erhalten. Ein Komplettbackup bewahrt alle Beziehungen. `project_links` enthält nullbasierte `parent_ref`-/`child_ref`-Indizes in das `projects`-Array des Manifests und die positive ganzzahlige `quantity`. Der Import erzeugt zuerst neue Projekt-IDs und ordnet dann Kanten zu; Anhängen verbindet niemals stillschweigend mit vorhandenen gleichnamigen Projekten. Ungültige/zyklische Importe rollen Datenbankänderungen und neu gespeicherte Dateien zurück, auch beim Überschreiben; alte Dateien werden erst nach erfolgreichem Restore entfernt.

## API-Übersicht

Die Flask-API liefert JSON. Änderungsrouten erwarten JSON, außer bei Datei-Uploads.

| Methode | Route | Zweck |
| --- | --- | --- |
| `GET` | `/api/projects` | Top-Level-Projekte mit Teilbaum-Fortschritt/Summen; `?archived=1` nur archivierte (jede Tiefe), `?include_archived=1` alle Top-Level, `?all=1` jedes Projekt |
| `POST` | `/api/projects` | Projekt erstellen |
| `GET` | `/api/projects/<id>` | Projekt abrufen |
| `PUT` | `/api/projects/<id>` | Projekt aktualisieren |
| `DELETE` | `/api/projects/<id>` | Projekt samt eigenen Teilen/Dateien und allen Unterprojekt-Instanzen rekursiv löschen (anderweitig referenzierte Dateien bleiben) |
| `POST` | `/api/projects/<id>/subprojects` | Unterprojekt-Instanz einfügen: `{"source_id": id, "quantity": n}` kopiert die Quelle tief als neue aktive Instanz |
| `PUT`, `DELETE` | `/api/projects/<id>/subprojects/<link_id>` | `{"quantity": n}` setzen oder Kante samt Kind-Instanz rekursiv löschen |
| `POST` | `/api/projects/<id>/tree-bulk` | `{"status": …}` und/oder `{"spool_id": …}` für alle Teile des Projekts samt Unterprojekten setzen |
| `GET` | `/api/parts?project_id=<id>&status=<status>` | Teile auflisten; Filter optional |
| `POST` | `/api/parts` | Teil erstellen; JSON oder Multipart mit `file` |
| `POST` | `/api/parts/batch` | STL/3MF/ZIP-Sammelimport; Multipart `files` (mehrfach), `project_id`, `copies`; liefert `created`/`skipped` |
| `GET` | `/api/parts/<id>` | Teil abrufen |
| `PUT` | `/api/parts/<id>` | Teilfelder oder Status aktualisieren |
| `POST` | `/api/parts/<id>/print` | Gedruckte Kopien erfassen (`{"copies": n}`) |
| `POST` | `/api/parts/<id>/unprint` | Kopien zurück in Queue; `refund` steuert Filamenterstattung |
| `DELETE` | `/api/parts/<id>` | Teil löschen und gebuchtes Filament zurückgeben |
| `POST` | `/api/parts/<id>/file` | Modelldatei ersetzen (Multipart) |
| `GET` | `/api/parts/<id>/file` | Originaldatei herunterladen |
| `POST` | `/api/parts/<id>/open-explorer` | Quelldatei im Windows-Explorer anzeigen |
| `POST` | `/api/parts/<id>/open-slicer` | Modelldatei im konfigurierten Slicer öffnen (nur lokal) |
| `POST` | `/api/parts/<id>/slice` | Modell slicen und Zeit/Filament übernehmen (nur lokal) |
| `GET` | `/api/slicer/profiles` | Drucker-, Prozess- und Filamentprofile auflisten (nur lokal) |
| `GET`, `PUT` | `/api/settings` | Einstellungen und Slicerprofile lesen/speichern (nur lokal) |
| `POST` | `/api/queue/reorder` | Queue-Reihenfolge setzen (`{"ids": [...]}`) |
| `GET`, `POST` | `/api/spools` | Spulen auflisten/erstellen |
| `PUT`, `DELETE` | `/api/spools/<id>` | Spule aktualisieren/löschen |
| `POST` | `/api/spools/<id>/refill` | Filament nachfüllen (`{"amount_g": n}`) |
| `GET` | `/api/stats` | Dashboard-Statistiken |
| `GET` | `/api/export/project/<id>` | Projekt-ZIP herunterladen |
| `GET` | `/api/export/full` | Vollständiges Backup herunterladen |
| `POST` | `/api/import` | ZIP importieren; Multipart `file`, `mode` (`merge`/`restore`) |

API-Fehler folgen dem `Accept-Language`-Header (`de`/`en`). Projektabfragen enthalten `children` (mit `link_id`, Teilbaumfortschritt und `effective_runs`), `parents`, `effective_runs`, `own_totals` und aggregierte Summenfelder. Teilabfragen/-änderungen enthalten `effective_runs` und `required_copies`; `project_runs` in verknüpften Teilabfragen bleibt die lokale Projekteinstellung, nicht der globale Multiplikator. Queue-Abfragen schließen erfüllten/Nullbedarf aus.

## Entwicklung und Tests

Es gibt kein separates Build-/Lint-/Typecheck-System. Isolierte Integrationstests ausführen (unittest aus der Python-Standardbibliothek; Node.js für beide JS-Syntaxprüfungen erforderlich):

```powershell
python -m py_compile app.py test_subprojects.py
python -m unittest -v test_subprojects
git diff --check
```

Die Tests setzen `PM_DB`, `PM_FILES` und `PM_SETTINGS` vor dem App-Import und verwenden ausschließlich temporäre Daten. Geprüft werden verschachtelte Instanzbäume, Mengen/Durchläufe, die Referenz-zu-Instanz-Migration, Archiv-/Statusnormalisierung, Instanz-Buchungen/Ausschuss, v5-Restore/Merge/Nachkommenexport, Altimporte, Sammelupload-Regression und beide JS-Module über temporäre `.mjs`-Kopien mit `node --check`. Dazu kommen Nullbedarfsberechnungen im Frontend und gleiche DE-/EN-Übersetzungsschlüssel. Restore-, Lösch- und Migrationstests niemals gegen die persönliche `data.db` ausführen. Browserinteraktionen und ein echter Slicer benötigen weiterhin einen manuellen Smoke-Test.

## Projektstruktur

```text
app.py                         Flask API, SQLite, Upload, Migration, Import/Export, Slicing
static/index.html              HTML-Struktur und Dialoge
static/app.js                  UI, Ereignisse, Tabellen, 3D-Vorschau
static/i18n.js                 Englisch-/Deutsch-Übersetzungen
static/style.css               Darstellung
static/vendor/                 Lokal eingebundene Three.js-Module
files/                         Laufzeitdateien; nicht versioniert
settings.json                  Lokale Einstellungen; nicht versioniert
data.db                        Laufzeitdatenbank; nicht versioniert
```
