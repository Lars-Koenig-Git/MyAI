"""Die Tabellenbefehle laufen lassen: für die Seite und für den Chat, in jedem Projekt der Person (kein Paket nötig).

Ein Befehl (``myai.tables.befehle.liste``) sieht die Tabellen des Projekts nur über ``Tables``
(``myai.tables.use``). Angaben und Antwort werden gegen die Beschreibung des Befehls geprüft, was der Befehl an Lesarten
und Ansichten ändert, wird erst gespeichert, wenn er ganz gelungen ist. Dieselben Teile rufen auch Erweiterungen mit
``tables`` (``myai.app.packages.extensions``). Wer Rechte hat, regeln die normalen von MyAI: das Projekt gehört der
Person, sonst gibt es nichts.
"""

import json
import logging
from contextlib import contextmanager
from threading import Lock, RLock

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from myai.app.packages import data, schema

from . import store
from .befehle import deutung, liste
from .use import VIEW_TILE, Tables, UseError, tabled, view_undo

logger = logging.getLogger(__name__)
_sperre = Lock()
_laufend = {}  # (Person, Projekt) -> [RLock, Zahl der Wartenden und Laufenden]: ein Befehl je Projekt zur Zeit


def _session():
    from myai.base import database

    return database.SessionLocal()


def kennt(owner, project_id):
    """Ob das Projekt der Person gehört (nur dann gibt es Tabellen darin)."""
    with _session() as db:
        return store._owned(db, owner, project_id)


def bereich(owner, project_id):
    """Die Erweiterung, zu der das Projekt gehört (``package_id``), oder ``None`` für ein normales Projekt."""
    from myai.base.database import Project

    with _session() as db:
        row = db.query(Project.package_id).filter_by(id=project_id, owner=owner).one_or_none()
        return row[0] if row else None


def pruefen(owner, project_id):
    """UseError 401/404 unless ``owner`` is signed in and the project is theirs."""
    if not owner:
        raise UseError(401, 'Anmeldung erforderlich')
    if not kennt(owner, project_id):
        raise UseError(404, 'Dieses Projekt gibt es nicht.')


def ansichten_sorten(listings=()):
    """(the kind of a kept view's tile, project -> the kinds of tiles there) for ``myai.tables.views``: MyAI's own
    ``tabelle`` and, in a Vorhaben, the tiles of its add-on (``listings``)."""

    def known(project):
        from myai import project_board

        return project_board.kinds(project, listings)

    return VIEW_TILE, known


@contextmanager
def _schloss(owner, project_id):
    """Die Sperre des Projekts; sie liegt nur im Speicher, solange jemand sie hält oder auf sie wartet."""
    key = owner, project_id
    with _sperre:
        eintrag = _laufend.setdefault(key, [RLock(), 0])
        eintrag[1] += 1
    try:
        with eintrag[0]:
            yield
    finally:
        with _sperre:
            eintrag[1] -= 1
            if not eintrag[1]:
                del _laufend[key]


def befehle():
    """Die Befehle, wie sie jetzt gelten (``liste.alle``)."""
    return liste.alle()


def run(owner, project_id, name, given, *, chat=False, listings=()):
    """Einen Tabellenbefehl im Projekt der Person ausführen: ``{'output', 'changed'}`` und, wo er „Rückgängig“ kann,
    ``undo`` (``{'view': {'id', 'before', 'after'}}``). Fehler als ``UseError`` mit dem passenden Status."""
    pruefen(owner, project_id)
    with deutung.in_bereich(bereich(owner, project_id)):
        command = befehle().get(name)
        if command is None or (chat and not command.chat):
            raise UseError(
                404, 'Diesen Befehl gibt es nicht.' if command is None else 'Diesen Befehl gibt es hier nicht.'
            )
        if not schema.fits(command.input, given):
            raise UseError(400, 'Die Angaben passen nicht zu diesem Befehl: ' + schema.misfit(command.input, given))
        with _schloss(owner, project_id):
            tables = Tables((owner, project_id), command.tables, ansichten_sorten(listings), None, chat)
            try:
                output = command.run(tables, json.loads(json.dumps(given)))
                if not schema.fits(command.output, output):
                    logger.warning(
                        'Tabellenbefehl %s: Antwort passt nicht (%s)', name, schema.misfit(command.output, output)
                    )
                    raise UseError(502, 'Der Befehl ließ sich nicht ausführen.')
            except UseError:
                raise
            except (Exception, SystemExit) as exc:
                logger.warning('Tabellenbefehl %s fehlgeschlagen (%s)', name, type(exc).__name__)
                raise UseError(502, 'Der Befehl ließ sich nicht ausführen.') from exc
            output = json.loads(json.dumps(output))
            tables.tables_still_readable()
            if not tables.table_changes:
                return {'output': output, 'changed': False}
            schreiben(tables.table_changes)
            result = {'output': output, 'changed': True}
            view = view_undo(tables.table_changes)
            if command.undo and view:
                result['undo'] = {'command_name': command.name, 'view': view}
            return result


def schreiben(changes):
    """Was ein Befehl an Lesarten und Ansichten ändert, in einem Zug speichern (``store.write``); der Abgleich der
    Geräte zählt seine Änderungen unter derselben Sperre (``data.GUARD``)."""
    try:
        with data.GUARD:
            with _session() as db, db.begin():
                tabled(store.write, db, changes)
    except IntegrityError:
        raise UseError(404, 'Dieses Projekt gibt es nicht.') from None
    except SQLAlchemyError as exc:
        logger.warning('Tabellen: nicht gespeichert (%s)', type(exc).__name__)
        raise UseError(
            503, 'Deine Daten ließen sich gerade nicht speichern. Sie bleiben unverändert.', art='speichern',
            transient=True,
        ) from None  # fmt: skip


def restore_view(owner, project_id, expected, wanted, listings=()):
    """„Rückgängig“ im Protokoll des Chats: die Ansicht zeigt wieder ``wanted['revision']`` (None: sie geht mit ihrer
    Kachel), nur solange sie noch ``expected['revision']`` zeigt."""
    from . import views

    if (
        not isinstance(expected, dict)
        or not isinstance(wanted, dict)
        or type(expected.get('id')) is not str
        or expected.get('id') != wanted.get('id')
        or type(expected.get('revision')) is not str
        or not (wanted.get('revision') is None or type(wanted.get('revision')) is str)
    ):
        raise UseError(409, 'Seitdem geändert; MyAI überschreibt das nicht. Bitte selbst anpassen.')
    pruefen(owner, project_id)
    back = views.Back(owner, project_id, expected['id'], expected['revision'], wanted['revision'],
                      ansichten_sorten(listings)[1])  # fmt: skip
    with _schloss(owner, project_id):
        schreiben([back])
    return {'restored': True}
