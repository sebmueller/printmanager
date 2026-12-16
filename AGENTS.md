# PrintManager – KI-Arbeitskontext

## Projektziel

Lokale Flask-Web-App zur Verwaltung von 3D-Druckprojekten, Teilen, STL-/3MF-Modelldateien, Druckwarteschlange und Filamentspulen. Nutzeroberfläche und serverseitige Validierungsfehler sind Deutsch/Englisch.

## Architektur

- Backend: `app.py`, Flask + SQLite (`sqlite3`), keine ORM.
- Frontend: `static/index.html`, Vanilla JavaScript ES-Module in `static/app.js`, Übersetzungen in `static/i18n.js`, CSS in `static/style.css`.
- 3D-Vorschau: lokal eingebundene Three.js-Module inklusive STLLoader und 3MFLoader (plus fflate) unter `static/vendor/`; keine Laufzeit-CDN-Abhängigkeit.
- Daten: `data.db` und hochgeladene Dateien in `files/`; beide sind in `.gitignore` ausgeschlossen.
- Einstellungen: `settings.json` (Slicer-Pfad), konfigurierbar über `PM_SETTINGS`; ebenfalls nicht versioniert.
- Konfiguration: `PM_DB`, `PM_FILES`, `PM_SETTINGS`, `PM_PORT`; Standard-Port 5000. Server bindet auf `0.0.0.0` und hat keine Authentifizierung.

## Wichtige Fachlogik

- Teilstatus: `geplant`, `queue`, `gedruckt`, `montiert`.
- `copies` ist die geplante Menge pro Satz; `copies_printed` ist der tatsächlich gedruckte Teilfortschritt.
- Projekte bilden über `project_links(id, parent_id, child_id, quantity)` Instanzbäume: Jede Kante zeigt auf eine durch tiefes Kopieren neu erzeugte, eigenständige Kind-Instanz (`archived=0`, `runs` übernommen; Teile mit kopierten Namen/Kopien/Werten/Dateireferenzen, aber `copies_printed=0`, Status `geplant`, `spool_id=NULL`, `spool_booked_g=0`, `queue_pos=NULL`, `priority=0`). `file_stored` wird auf der Festplatte geteilt (nicht dupliziert) und erst gelöscht, wenn kein Teil mehr darauf verweist. Als Quelle sind alle Projekte zulässig: aktiv, archiviert, das Projekt selbst und eigene Nachkommen (Zyklen unmöglich, da neue Knoten). Mengen und `runs` sind positive Ganzzahlen (maximal 2147483647). Namenskonflikte werden über einen Helfer mit Suffix „ (2)“, „ (3)“ … aufgelöst. `DELETE /api/projects/<id>` und `DELETE .../subprojects/<link_id>` löschen den Teilbaum rekursiv und erstatten keine Buchungen (Ausschuss bleibt auf der Spule);`normalize_all_parts()` läuft danach über alle Projekte.
- `runs` multipliziert die eigenen Teile; die Kantenmenge multipliziert die jeweilige Kind-Instanz (Durchläufe eines Elternprojekts kaskadieren NICHT in Kinder). `M(Wurzel)=1` (keine eingehende Kante), sonst `M(p)=Summe(Kantenmenge × M(Eltern))`; archivierte Projekte haben `M=0` und damit effektiven Bedarf 0 für den gesamten Teilbaumpfad. Teilbedarf = `copies × runs(eigenes Projekt) × M(p)`; Bedarf 0 ist zulässig und darf nicht auf 1 aufgerundet werden. `project_graph()` berechnet M iterativ in topologischer Reihenfolge ohne Rekursion; Knoten-/Teilbedarf höchstens 9007199254740991. Alle Bedarfspfade (Teile, Druckstatus, Queue, Spulen, Stats, Frontend) müssen `effective_runs`/`required_copies` verwenden, nicht nur lokale `project_runs`. Das Frontend nutzt serverseitiges `required_copies`; Fallback nur `copies × (project_runs || 1)`, Null nie mit `|| 1` überschreiben.
- Instanzen besitzen jeweils eigene Teile, Fortschritt und Buchungen; es gibt keine geteilten Pools mehr, Doppelzählung ist ausgeschlossen. Projektdetails/-listen liefern `own_totals` und rekursive Teilbaumsummen (Kopien, `copies_done=min(copies_printed, required)`, Zeit, Filament, Teilezahl). `GET /api/projects` liefert standardmäßig nur aktive Top-Level-Projekte (ohne eingehende Kante); `?archived=1` archivierte Projekte (jede Verschachtelungstiefe), `?include_archived=1` alle Top-Level inklusive archivierter, `?all=1` alle Projekte (z. B. Vorlagenauswahl). `children` enthalten `link_id`, Menge und Teilbaumfortschritt; `parents` die Elternkanten. `POST /api/projects/<id>/subprojects` `{source_id, quantity}` erzeugt die Instanz; `PUT`/`DELETE .../subprojects/<link_id>` ändern die Menge bzw. löschen Kante samt Kind-Instanz rekursiv. Mengen-/Kanten-/Durchlauf-/Archivänderungen und Importe rufen `normalize_all_parts()` auf; Normalisierung kaskadiert über alle betroffenen Nachkommen.
- Mengen-/Kanten-/Durchlauf-/Archivänderungen und Importe rufen `normalize_all_parts()` auf. Positiver erfüllter Bedarf markiert offene Teile gedruckt; unzureichende fertige Teile kommen in die Queue. Nullbedarf setzt Queue-Teile auf Geplant, fertige Status bleiben bestehen; Reaktivierung stellt geplante Teile nicht automatisch in die Queue. Gedruckte Mengen/Überproduktion/`spool_booked_g` werden dabei NIE gekürzt oder neu berechnet. Änderungen anderer Teilfelder dürfen Fortschritt nicht implizit auf den Zielwert setzen.
- Projekte haben `archived` (0/1). Archivierte Knoten stoppen ausgehende Produktionspfade (Bedarf 0 im ganzen Unterbaum). Archivierte Projekte bleiben als Vorlagen nutzbar; erzeugte Instanzen sind immer aktiv. Archivieren/Reaktivieren über `PUT /api/projects/<id>`; alter Fortschritt und Verbrauch bleiben erhalten. Archivierte Vorlagen und Instanzen erscheinen im Reiter Archiv (`?archived=1`).
- `POST /api/parts/<id>/print` erhöht `copies_printed`; unvollständige Teile bleiben in `queue`, vollständige wechseln zu `gedruckt`.
- `spool_booked_g` ist die tatsächlich von diesem Teil verbrauchte Filamentmenge (inklusive Ausschuss). Buchungen sind inkrementell: Drucken addiert `filament_g × Kopien`, Zurücknehmen mit `refund=false` lässt den Verbrauch stehen, mit `refund=true` wird `filament_g × Kopien` erstattet (maximal bis zur bisherigen Buchung). Beim Spulenwechsel wird die gebuchte Menge auf die neue Spule übertragen; ohne Spule wird sie auf 0 gesetzt. Nicht wieder auf `filament_g × copies_printed` zurückrechnen, sonst geht Ausschuss verloren.
- Projekt-/Dashboardfortschritt, offene Druckzeit und offenes Filament müssen `copies_printed` berücksichtigen.
- Spulengruppe: `count` Spulen, `total_g` und `remaining_g` pro Spule. Verbrauch läuft spulenweise.
- `GET /api/spools` liefert zusätzlich `planned_g` (offene Nachfrage nach Abzug von `copies_printed`), `available_g = remaining_g + max(count - 1, 0) * total_g` (nur die aktuelle Spule ist angebrochen) und `missing_g = max(planned_g - available_g, 0)`. Dashboard-Stats liefern `filament_unassigned_g` für Teile ohne Spule. Die Filamentansicht addiert offene Fehlmengen je Spule und weist unzugewiesenen Bedarf separat aus.
- Manuelles Setzen auf `gedruckt`/`montiert` ergänzt fehlenden Bedarf, erhält aber Überproduktion. Nur ausdrückliches Zurücksetzen eines fertigen Teils auf einen anderen offenen Status löscht den Fortschritt und erstattet Pro-Kopie-Verbrauch (begrenzt auf Buchung), ohne Ausschuss neu zu berechnen. `unprint` lässt bei weiterhin erfülltem Ziel den fertigen Status bestehen; Nullbedarf erzeugt keinen Queue-Eintrag.
- Sammelupload (`POST /api/parts/batch`) und sequenzielles „Alle slicen“ in der Projektansicht beibehalten; Upload/Sammelstatus/Slice-all betreffen ausschließlich eigene Teile, nicht Nachkommen. Batch-Limits und transaktionales Aufräumen nicht abschwächen. Akzeptierte Modellformate: `.stl` und `.3mf` (einzeln und in ZIP-Einträgen); Skip-Reasons `zip_no_models`/`empty`/`bad_entry`/`unsupported`.
- Import/Export: `EXPORT_VERSION = 5`; ZIP enthält `manifest.json` und `files/`. `project_links` referenziert nullbasiert `parent_ref`/`child_ref` in `projects` mit positiver `quantity`. Projektexport enthält die vollständige Nachkommen-Instanzmenge (auch archiviert), eindeutige Projekte/Teile/Dateien und alle internen Kanten; externe Eltern entfallen, die importierte Wurzel wird zum Top-Level-Projekt und der globale Bedarf kann von der Quelle abweichen. Import erzeugt neue IDs, remappt Kanten und validiert DAG/Bedarf; Merge verbindet nie mit vorhandenen gleichnamigen Projekten. Fehler rollen DB und neue Dateien zurück; Restore entfernt alte Dateien erst nach Commit. Versionen 1–4 bleiben kompatibel (fehlende `runs`=1, `archived`=0, keine Kanten). `copies_printed` und `spool_booked_g` einschließlich Überproduktion/Ausschuss bleiben erhalten; fehlende Altbuchungen werden aus Fortschritt rekonstruiert, ohne gespeicherten Spulenrest erneut zu belasten.
- Slicer-Start (`POST /api/parts/<id>/open-slicer`) kopiert die gespeicherte Modelldatei (STL/3MF) unter dem Originalnamen nach `%TEMP%\printmanager\` und startet das konfigurierte Programm mit Dateipfad als Argument, ohne Shell. Bei Anycubic/Orca/Bambu wird zusätzlich `--single-instance` übergeben, damit die Datei an die laufende Instanz geht. Slicer-Pfad kommt aus `settings.json`, sonst automatische Erkennung bekannter Anycubic-Pfade. Fehlt Programm oder Datei, klare 400/404-Fehler.
- Schätzwerte (`POST /api/parts/<id>/slice`) rufen dieselbe EXE headless auf: `--load-settings "<machine>;<process>" --load-filaments "<filament>" --orient 1 --slice 0 --outputdir <tmp> <datei>`. `--orient 1` ist wichtig, weil die Originaldateien oft beliebig positioniert sind. Danach wird `plate_1.gcode` im Temp-Ausgabeordner geparst (`estimated printing time (normal mode)`, `total filament used [g]`, Fallbacks) und `time_min`/`filament_g` des Teils (pro Kopie) aktualisiert. Profile kommen aus `settings.json.profiles` oder der Anfrage; Profilliste kommt aus `<slicer>/resources/profiles/*/{machine,process,filament}` und `%APPDATA%\AnycubicSlicerNext\user\*\{...}` (Backup-Ordner ausgeschlossen), siehe `GET /api/slicer/profiles`. Timeout `PM_SLICE_TIMEOUT` (Standard 300 s), Temp-Ordner werden aufgeräumt. Ob der Slicer-CLI auch 3MF-Eingaben headless akzeptiert, ist slicerabhängig und muss manuell geprüft werden.
- Slicer-Start sowie Lesen/Schreiben der Slicer-Einstellungen und Slicing sind über `require_local()` auf Loopback-Adressen beschränkt. Diese Einschränkung nicht ohne ausdrückliche Anforderung lockern.

## Datenbankänderungen

Schema und additive Migrationen sind in `init_db()` in `app.py`. Migrationen müssen idempotent und rückwärtsverträglich sein. Neue Spalten hier ergänzen und alte Daten sinnvoll initialisieren. Bei Status-/Mengenmigrationen besonders `copies_printed` und `spool_booked_g` konsistent halten. `PRAGMA user_version` steuert Datenmigrationen: Vor Version 1 vorhandene `project_links`-Kinder werden beim ersten Start als unabhängige Instanzen tiefkopiert und jede Kante auf die Kopie umgebogen (Selbstkanten entfallen, Vorlagen behalten Fortschritt und werden danach selbstständige Top-Level-Projekte); danach wird `user_version=1` gesetzt.

## Übersetzungen

- Jede neue sichtbare UI-Zeichenkette in `static/i18n.js` in beiden Blöcken (`de`, `en`) eintragen.
- Dynamische UI-Texte in `app.js` über `t(key, params)` erzeugen.
- Neue API-Validierungsfehler in der `ERRORS`-Map in `app.py` für Deutsch und Englisch ergänzen; der Client sendet `Accept-Language`.
- Sprache wird im Browser via `localStorage` gespeichert.

## Arbeitsweise und Verifikation

- Änderungen klein halten und bestehende Muster verwenden.
- Keine Kommentare in Code ergänzen, sofern der Nutzer nicht ausdrücklich darum bittet.
- Keine persönlichen Laufzeitdaten committen: `data.db`, `files/`, `server.log`, `__pycache__/` bleiben ausgeschlossen.
- Niemals Restore-, Lösch- oder Migrationstests gegen die echte `data.db` ausführen. Für Tests temporäre Pfade über `PM_DB`, `PM_FILES` und `PM_SETTINGS` setzen, bevor `app` importiert wird.
- Keine Commits oder Pushes ohne ausdrücklichen Nutzerauftrag.
- Es gibt kein separates Build-/Lint-/Typecheck-System. Verbindliche Prüfungen:
  - `python -m py_compile app.py test_subprojects.py`
  - `python -m unittest -v test_subprojects`
  - `git diff --check`
- `test_subprojects.py` setzt alle drei `PM_*`-Datenpfade vor dem App-Import temporär und prüft Instanzbäume (auch 1100 Ebenen), Mengen/Durchläufe, die Referenz-zu-Instanz-Migration (inkl. Idempotenz), Archiv/Status, Buchung/Ausschuss, v5-Restore/Merge/Closure, Altimporte und Batch-Regression. Enthält `node --check` auf temporären `.mjs`-Kopien beider JS-Dateien, Nullbedarfsprüfung und DE-/EN-Schlüsselvergleich. Node.js ist dafür erforderlich. Keine echte Datenbank/App für Tests importieren. Browser und echter Slicer separat manuell prüfen.
- Server läuft als Flask-Entwicklungsserver auf `0.0.0.0`; keine Authentifizierung. Nicht ohne explizite Anforderung öffentlich exponieren.

## Nützliche Routen

Siehe `README.md` für die API-Tabelle. Kernrouten: `/api/projects`, `/api/parts`, `/api/parts/<id>/print`, `/api/parts/<id>/unprint`, `/api/parts/<id>/open-slicer`, `/api/parts/<id>/slice`, `/api/slicer/profiles`, `/api/spools`, `/api/settings`, `/api/stats`, `/api/export/full`, `/api/import`.
