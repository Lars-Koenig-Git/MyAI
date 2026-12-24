"""Was die Seite mit den Tabellendateien eines Projekts tut: eine Datei hochladen, als Tabelle öffnen (als Vorgang mit
Fortschritt und „Abbrechen“, A3, ``myai.tables.jobs``) und eine fertige Datei zum Herunterladen abholen (14c).

Jede Funktion prüft zuerst Person und Projekt (``lauf.pruefen``); die Teile darunter sind ``myai.tables.store`` und
``myai.tables.files``. Fehler der Tabellen kommen als ``UseError`` mit dem passenden Status an.
"""

from . import export, files, jobs, lauf, store
from .use import UseError, tabled


def open_table(owner, project_id, upload, sheet, upload_handler, cancel=None, turn=None):
    """Eine hochgeladene Datei des Projekts als Tabelle öffnen: ``{'table': {'access', 'name', 'sheet', 'revision',
    'version', 'versions', 'opened', …}}`` oder ``{'sheets': [Namen]}``, wenn die Person erst ein Blatt wählen muss. Mit
    ``turn`` (der eines Vorgangs) wartet ein Öffnen auf seinen Platz (``store.Waiting``)."""
    lauf.pruefen(owner, project_id)
    opened = tabled(store.open_table, owner, project_id, upload_handler, upload, sheet, cancel, turn)
    if 'sheets' in opened:
        return {'sheets': opened['sheets']}
    return {'table': store.described(owner, project_id, opened['table'])}


def receive_table_file(owner, project_id, name, declared):
    """Vor dem ersten Byte einer Tabellendatei (A3, ``myai.tables.files``): Person, Projekt, Name, die Größe, wenn sie
    bekannt ist, und Platz auf diesem Gerät. Die Datei kommt dann in das, was das gibt (``files.Receiving``)."""
    lauf.pruefen(owner, project_id)

    def check():
        clean = files.clean_name(name)
        if declared is not None and declared > files.limit():
            raise files.too_big()
        files.check_space(declared or files.LARGE_BYTES)
        return files.Receiving(owner, declared), clean

    return tabled(check)


def accept_table_file(owner, project_id, name, receiving, upload_handler, client_ip, expected=None):
    """Eine ganz angekommene Tabellendatei im Tabellenordner des Projekts behalten (``files.accept``): ``{'upload':
    'file:<revision>', 'revision', 'name', 'size', 'large'}``, das ``start_import`` dann öffnet. ``expected``: „Datei
    zuordnen“, nur genau diese Datei."""
    lauf.pruefen(owner, project_id)

    def accept():
        with lauf._session() as db, db.begin():
            found = files.accept(
                db, owner, project_id, name, receiving, upload_handler=upload_handler, client_ip=client_ip,
                expected=expected,
            )  # fmt: skip
            return {
                'upload': files.ref(found.revision),
                'revision': found.revision,
                'name': found.name,
                'size': found.size,
                'large': found.large,
            }

    return tabled(accept)


def start_import(owner, project_id, upload, sheet, upload_handler):
    """Eine Datei des Projekts als Tabelle in einem Vorgang öffnen (``jobs``): was die Seite verfolgt
    (``import_status``) und abbrechen kann."""
    lauf.pruefen(owner, project_id)
    name = store.file_name(owner, project_id, upload)
    if name is None:
        raise UseError(404, 'Diese Datei liegt nicht in diesem Projekt.')

    def work(job):
        return open_table(owner, project_id, upload, sheet, upload_handler, job.cancelled, job.turn)

    return jobs.start(owner, project_id, 'open', name, work)


def _job(owner, project_id, job_id):
    lauf.pruefen(owner, project_id)
    job = jobs.find(owner, project_id, job_id)
    if job is None:
        raise UseError(404, 'Diesen Vorgang gibt es nicht.')
    return job


def job_status(job):
    """Wie weit ein Vorgang ist; ist ein Öffnen fertig, seine Tabelle mit einem kurzlebigen Zugriffsschlüssel oder die
    Blätter zur Wahl. Jede Antwort zu einem Vorgang hat diese Form: eine kleine Datei ist schon beim Start fertig."""
    shown = job.public()
    if shown['state'] == 'done' and job.kind == 'open':
        shown['result'] = job.result
    return shown


def import_status(owner, project_id, job_id):
    """Wie weit ein Vorgang dieser Person und dieses Projekts ist (``job_status``)."""
    return job_status(_job(owner, project_id, job_id))


def export_file(owner, project_id, job_id):
    """Die fertige Datei eines Herunterladens: ``(Name, Medientyp, Größe, Teile)``."""
    job = _job(owner, project_id, job_id)
    if job.kind != 'export' or job.state != 'done':
        raise UseError(404, 'Diese Datei gibt es nicht. Bitte noch einmal herunterladen.')
    return tabled(export.opened, job)


def cancel_import(owner, project_id, job_id):
    """„Abbrechen“: der Vorgang endet; ein wartender verlässt die Reihe sofort, ein laufender gleich."""
    job = _job(owner, project_id, job_id)
    job.cancel()
    return job_status(job)
