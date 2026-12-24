"""Safety checks for the archive envelope, not backup/restore acceptance tests."""

import base64
import hashlib
import json
import sys
from pathlib import Path

import pytest

from myai.backup_archive import ArchiveError, validate_envelope


def envelope():
    data = b"synthetic attachment"
    return {
        "format": "myai-user-data",
        "version": 19,
        "source_owner": "alice",
        "manifest": {"omitted_files": [], "included": ["uploads"], "excluded": ["credentials"]},
        "records": {},
        "files": [
            {
                "kind": "upload",
                "logical_id": "abc_123",
                "sha256": hashlib.sha256(data).hexdigest(),
                "content_base64": base64.b64encode(data).decode(),
            }
        ],
    }


def encode(value):
    return json.dumps(value).encode()


def test_valid_envelope_returns_verified_bytes():
    obj, files = validate_envelope(encode(envelope()))
    assert obj["source_owner"] == "alice"
    assert files[("upload", "abc_123")] == b"synthetic attachment"


@pytest.mark.parametrize("change", ["digest", "path", "duplicate", "encoding", "version", "manifest"])
def test_rejects_corruption_ambiguous_ids_and_unsupported_versions(change):
    archive = envelope()
    file = archive["files"][0]
    if change == "digest":
        file["sha256"] = "0" * 64
    elif change == "path":
        file["logical_id"] = "../../outside"
    elif change == "duplicate":
        archive["files"].append(file.copy())
    elif change == "encoding":
        file["content_base64"] = "@@@"
    elif change == "version":
        archive["version"] = 999
    else:
        archive["manifest"]["excluded"].append("uploads")
    with pytest.raises(ArchiveError):
        validate_envelope(encode(archive))


@pytest.mark.parametrize("version", [*range(1, 16), 16.0, True])
def test_only_current_archives_are_accepted(version):
    with pytest.raises(ArchiveError, match="unsupported archive format"):
        validate_envelope(encode({**envelope(), "version": version}))


def test_rejects_duplicate_json_keys_and_nonfinite_numbers():
    for raw in (b'{"format":"x","format":"y"}', b'{"x":NaN}'):
        with pytest.raises(ArchiveError):
            validate_envelope(raw)


@pytest.fixture
def appdb(tmp_path, monkeypatch):
    # Even a first import of myai.base.database may initialize its configured path.
    monkeypatch.setenv("ODYSSEUS_DATA_DIR", str(tmp_path))
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from myai.base.database import Base

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    yield db
    db.close()
    engine.dispose()


class NoFiles:
    @staticmethod
    def collect_files(owner, *, data_dir, records):
        assert not records["gallery_images"]
        return [], {}

    @staticmethod
    def prepare_files(files, owner, *, data_dir, records):
        assert not files and records["file_metadata"] == {}
        return type("FilePlan", (), {"mutable_paths": (), "apply": lambda self: None})()


def test_legacy_contact_without_source_is_included_as_local(appdb, tmp_path):
    from sqlalchemy import null, text
    from sqlalchemy.schema import CreateTable
    from myai.base.database import Contact
    from myai.backup_archive import collect

    definition = str(CreateTable(Contact.__table__).compile(appdb.bind))
    nullable_source = definition.replace("source VARCHAR NOT NULL", "source VARCHAR")
    assert nullable_source != definition
    appdb.execute(text("DROP TABLE contacts"))
    appdb.execute(text(nullable_source))
    appdb.add(Contact(id="legacy-person", owner="alice", name="Legacy contact", source=null()))
    appdb.commit()
    payload = collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    (row,) = payload["records"]["contacts"]
    assert (row["id"], row["source"]) == ("legacy-person", "local")


def test_owner_scoped_roundtrip_and_foreign_user_survives(appdb, tmp_path):
    from myai.base.database import Session, ChatMessage, Project, Note, CalendarCal, CalendarEvent, Document
    from myai.backup_archive import collect, prepare_restore
    from myai.legacy_notes import ALIAS, document_id, resolve
    from datetime import datetime

    appdb.add_all(
        [
            Session(
                id="chat-a",
                name="A",
                endpoint_url="secret-url",
                headers={"Authorization": "secret"},
                model="m",
                owner="alice",
            ),
            Session(id="chat-b", name="B", endpoint_url="", model="m", owner="bob"),
            Project(id="project-a", owner="alice", name="project", instructions="private"),
            Note(id="note-a", owner="alice", title="A note", content="Legacy text", session_id="chat-a"),
            Note(id="note-b", owner="bob", title="B note"),
            CalendarCal(id="cal-a", owner="alice", name="A", source="local"),
        ]
    )
    appdb.flush()
    appdb.add_all(
        [
            ChatMessage(id="msg-a", session_id="chat-a", role="user", content="hello"),
            ChatMessage(id="msg-b", session_id="chat-b", role="user", content="bob private"),
            CalendarEvent(
                uid="event-a",
                calendar_id="cal-a",
                summary="test",
                dtstart=datetime(2030, 1, 1),
                dtend=datetime(2030, 1, 1, 1),
            ),
        ]
    )
    appdb.commit()
    (tmp_path / "memory.json").write_text(
        json.dumps(
            [{"id": "mem-a", "owner": "alice", "text": "tea"}, {"id": "mem-b", "owner": "bob", "text": "coffee"}]
        )
    )
    (tmp_path / "user_prefs.json").write_text(
        json.dumps(
            {
                "_users": {
                    "alice": {"memory_enabled": False, "secret_custom": "do not export"},
                    "bob": {"memory_enabled": True},
                }
            }
        )
    )
    payload = collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    encoded = json.dumps(payload)
    assert "bob private" not in encoded and "secret-url" not in encoded and '"Authorization"' not in encoded
    assert "do not export" not in encoded and payload["records"]["memories"][0]["text"] == "tea"

    # Restore into a different synthetic installation with another owner present.
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from myai.base.database import Base

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    target = sessionmaker(bind=engine)()
    target.add(Note(id="foreign", owner="bob", title="unchanged"))
    target.commit()
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    (target_dir / "memory.json").write_text(json.dumps([{"id": "mem-b", "owner": "bob", "text": "coffee"}]))
    (target_dir / "user_prefs.json").write_text(json.dumps({"_users": {"bob": {"memory_enabled": True}}}))
    plan = prepare_restore(payload, "carol", session=target, data_dir=target_dir, files_helper=NoFiles)
    # This unit test exercises apply only, not crash recovery or journal integration.
    plan.apply()
    assert target.get(Session, "chat-a").owner == "carol"
    assert target.get(Session, "chat-a").headers == {}
    assert target.get(ChatMessage, "msg-a").content == "hello"
    assert target.get(CalendarEvent, "event-a").calendar_id == "cal-a"
    assert target.get(Note, "foreign").title == "unchanged"
    migrated = target.get(Document, document_id("note-a"))
    assert (migrated.owner, migrated.session_id, migrated.current_content) == ("carol", "chat-a", "Legacy text")
    assert target.get(Note, "note-a").note_type == ALIAS and target.get(Note, "note-a").content is None
    assert resolve(target, "carol", "note-a") == {"document_id": migrated.id}
    assert resolve(target, "bob", "note-a") is None
    memory = json.loads((target_dir / "memory.json").read_text(encoding='utf-8'))
    assert {(m["owner"], m["text"]) for m in memory} == {("bob", "coffee"), ("carol", "tea")}
    assert json.loads((target_dir / "user_prefs.json").read_text(encoding='utf-8'))["_users"]["bob"] == {
        "memory_enabled": True
    }
    target.close()
    engine.dispose()


def test_collect_rejects_corrupt_memory_and_missing_file_adapter(appdb, tmp_path):
    from myai.backup_archive import collect, UnsupportedData

    (tmp_path / "memory.json").write_text("not json")
    with pytest.raises(ArchiveError):
        collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    (tmp_path / "memory.json").unlink()
    with pytest.raises(UnsupportedData):
        collect("alice", session=appdb, data_dir=tmp_path)


def test_restore_rejects_foreign_id_and_nonempty_target(appdb, tmp_path):
    from myai.base.database import Note
    from myai.backup_archive import collect, prepare_restore, RestoreConflict

    appdb.add(Note(id="same-id", owner="alice", title="source"))
    appdb.commit()
    payload = collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    # Foreign source row is an ID collision even when destination has no content.
    with pytest.raises(RestoreConflict):
        prepare_restore(payload, "carol", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    with pytest.raises(RestoreConflict):
        prepare_restore(payload, "alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)


def test_restore_rejects_tampered_owner_and_dangling_references(appdb, tmp_path):
    from myai.base.database import Note
    from myai.backup_archive import collect, prepare_restore

    appdb.add(Note(id="note-a", owner="alice", title="original"))
    appdb.commit()
    payload = collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    payload["records"]["notes"][0]["owner"] = "bob"
    with pytest.raises(ArchiveError, match="owner mismatch"):
        prepare_restore(payload, "carol", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    payload["records"]["notes"][0]["owner"] = "alice"
    payload["records"]["notes"][0]["session_id"] = "foreign-session"
    with pytest.raises(ArchiveError, match="reference"):
        prepare_restore(payload, "carol", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert appdb.get(Note, "note-a").title == "original"


def test_empty_default_calendar_can_remain(appdb, tmp_path):
    from myai.base.database import CalendarCal, CalendarEvent
    from myai.backup_archive import collect, prepare_restore, RestoreConflict
    from datetime import datetime

    payload = collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    appdb.add(CalendarCal(id="default", owner="carol", name="Personal", color="#5b8abf", source="local"))
    appdb.commit()
    plan = prepare_restore(payload, "carol", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    plan.apply()
    assert appdb.get(CalendarCal, "default").name == "Personal"
    appdb.add(
        CalendarEvent(
            uid="occupied",
            calendar_id="default",
            summary="occupied",
            dtstart=datetime(2030, 1, 1),
            dtend=datetime(2030, 1, 1, 1),
        )
    )
    appdb.commit()
    with pytest.raises(RestoreConflict):
        prepare_restore(payload, "carol", session=appdb, data_dir=tmp_path, files_helper=NoFiles)


@pytest.mark.parametrize('restored_id', ['restored-calendar', 'default'])
def test_restored_calendars_replace_only_pristine_placeholder(appdb, tmp_path, restored_id):
    from myai.base.database import CalendarCal
    from myai.backup_archive import collect, prepare_restore

    appdb.add(CalendarCal(id=restored_id, owner='alice', name='My calendar', color='#abcdef', source='local'))
    appdb.commit()
    payload = collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    appdb.query(CalendarCal).delete()
    appdb.add(CalendarCal(id='default', owner='carol', name='Personal', color='#5b8abf', source='local'))
    appdb.add(CalendarCal(id='bob-calendar', owner='bob', name='Preserve Bob', source='local'))
    appdb.commit()
    plan = prepare_restore(payload, 'carol', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    plan.apply()
    calendars = appdb.query(CalendarCal).filter_by(owner='carol').all()
    assert [(c.id, c.name) for c in calendars] == [(restored_id, 'My calendar')]
    assert appdb.get(CalendarCal, 'bob-calendar').name == 'Preserve Bob'


def test_documents_and_versions_stay_with_owner(appdb, tmp_path):
    from myai.base.database import Document, DocumentVersion
    from myai.backup_archive import collect

    appdb.add_all(
        [
            Document(id="doc-a", owner="alice", title="Mine", current_content="a"),
            Document(id="doc-b", owner="bob", title="Theirs", current_content="b"),
        ]
    )
    appdb.flush()
    appdb.add_all(
        [
            DocumentVersion(id="v-a", document_id="doc-a", version_number=1, content="a"),
            DocumentVersion(id="v-b", document_id="doc-b", version_number=1, content="b"),
        ]
    )
    appdb.commit()
    payload = collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert [d["id"] for d in payload["records"]["documents"]] == ["doc-a"]
    assert [v["id"] for v in payload["records"]["document_versions"]] == ["v-a"]


def test_ownerless_memory_is_not_silently_dropped(appdb, tmp_path):
    from myai.backup_archive import collect, UnsupportedData

    (tmp_path / "memory.json").write_text(json.dumps([{"id": "old", "text": "unclaimed"}]))
    with pytest.raises(UnsupportedData, match="ownerless"):
        collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)


@pytest.mark.parametrize('owner', ['', ' \t\n', '\u2003'])
def test_blank_preference_owner_is_not_silently_dropped(appdb, tmp_path, owner):
    from myai.backup_archive import collect, ArchiveError

    (tmp_path / 'user_prefs.json').write_text(json.dumps({'_users': {owner: {'memory_enabled': True}}}))
    with pytest.raises(ArchiveError, match='preferences'):
        collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)


@pytest.mark.parametrize('model_name', ['Project', 'CalendarCal'])
@pytest.mark.parametrize('owner', ['', ' \t\r\n', '\u2003'])
def test_blank_legacy_database_owner_is_not_silently_dropped(appdb, tmp_path, model_name, owner):
    from myai.base import database
    from myai.backup_archive import collect, UnsupportedData

    appdb.add(getattr(database, model_name)(id='unassigned', name='Legacy', owner=owner))
    appdb.commit()
    with pytest.raises(UnsupportedData, match='ownerless'):
        collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)


def test_duplicate_project_names_fail_before_restore_writes(appdb, tmp_path):
    import copy
    from myai.base.database import Project
    from myai.backup_archive import collect, prepare_restore, ArchiveError

    appdb.add(Project(id='project-one', owner='alice', name='Same name', instructions='Private instructions'))
    appdb.commit()
    payload = collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    other = copy.deepcopy(payload['records']['projects'][0])
    other['id'] = 'project-two'
    payload['records']['projects'].append(other)
    with pytest.raises(ArchiveError, match='project name'):
        prepare_restore(payload, 'carol', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert appdb.query(Project).filter_by(owner='carol').count() == 0


def test_the_archive_holds_versions_filings_and_deletions(appdb, tmp_path):
    import copy
    from datetime import datetime
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from myai import backup_archive
    from myai.base.database import (
        Base,
        CalendarCal,
        CalendarEvent,
        ChatDeletedMessage,
        ChatMessage,
        ChatMessageVersion,
        Project,
        ProjectEvent,
        Session,
    )

    earlier = [{'id': 'answer-1', 'role': 'assistant', 'content': 'Erste Antwort', 'metadata': None}]
    earlier[0]['timestamp'] = '2026-12-01T09:01:00'
    appdb.add_all(
        [
            Session(id='chat', name='Umzug', endpoint_url='', model='m', owner='alice'),
            Project(id='umzug', owner='alice', name='Umzug'),
            CalendarCal(id='privat', owner='alice', name='Privat', source='local'),
        ]
    )
    appdb.flush()
    appdb.add_all(
        [
            ChatMessage(id='question', session_id='chat', role='user', content='Frage'),
            ChatMessage(id='answer-2', session_id='chat', role='assistant', content='Neue Antwort'),
            ChatMessageVersion(
                id='version', session_id='chat', parent_id='question', position=1, messages=json.dumps(earlier)
            ),
            CalendarEvent(
                uid='besichtigung',
                calendar_id='privat',
                summary='Besichtigung',
                dtstart=datetime(2026, 12, 9, 9),
                dtend=datetime(2026, 12, 9, 10),
            ),
            ProjectEvent(event_uid='besichtigung', owner='alice', project_id='umzug'),
            ChatDeletedMessage(message_id='deleted-question', session_id='chat'),
        ]
    )
    appdb.commit()
    (tmp_path / 'memory.json').write_text('[]')
    (tmp_path / 'user_prefs.json').write_text(json.dumps({'_users': {}}))
    newest = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert newest["version"] == backup_archive.VERSION == 19
    assert {'chat_message_versions', 'project_events', 'chat_deleted_messages'} <= set(newest['manifest']['included'])
    # Only the identifier of what was deleted is kept, never its text.
    assert [(row['message_id'], row['session_id']) for row in newest['records']['chat_deleted_messages']] == [
        ('deleted-question', 'chat')
    ]
    assert set(newest['records']['chat_deleted_messages'][0]) == {'message_id', 'session_id', 'deleted_at'}
    assert [row['id'] for row in newest['records']['chat_message_versions']] == ['version']
    assert [row['event_uid'] for row in newest['records']['project_events']] == ['besichtigung']

    def restored(payload, name):
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        target = sessionmaker(bind=engine)()
        target_dir = tmp_path / name
        target_dir.mkdir()
        (target_dir / 'memory.json').write_text('[]')
        (target_dir / 'user_prefs.json').write_text(json.dumps({'_users': {}}))
        backup_archive.prepare_restore(
            payload, 'carol', session=target, data_dir=target_dir, files_helper=NoFiles
        ).apply()
        version, filing = target.get(ChatMessageVersion, 'version'), target.get(ProjectEvent, 'besichtigung')
        found = (
            [message.id for message in target.query(ChatMessage).order_by(ChatMessage.id)],
            version and (version.session_id, version.parent_id, json.loads(version.messages)[0]['content']),
            target.get(CalendarEvent, 'besichtigung').summary,
            filing and (filing.owner, filing.project_id),
            [(row.message_id, row.session_id) for row in target.query(ChatDeletedMessage)],
        )
        target.close()
        engine.dispose()
        return found

    shown = (['answer-2', 'question'], ('chat', 'question', 'Erste Antwort'), 'Besichtigung')
    assert restored(newest, 'target') == (*shown, ('carol', 'umzug'), [('deleted-question', 'chat')])
    # A deleted identifier that is still a message of the archive, shown or kept as a version, is refused.
    for taken in ('question', 'answer-1'):
        broken = copy.deepcopy(newest)
        broken['records']['chat_deleted_messages'][0]['message_id'] = taken
        with pytest.raises(backup_archive.ArchiveError, match='deleted chat message'):
            backup_archive.validate(broken)
    foreign = copy.deepcopy(newest)
    foreign['records']['chat_deleted_messages'][0]['session_id'] = 'other-chat'
    with pytest.raises(backup_archive.ArchiveError):
        backup_archive.validate(foreign)


def test_web_access_and_search_choice_survive_a_restore(appdb, tmp_path):
    """Web access switched off stays off; the chosen search service and SearXNG address come back."""
    from myai.backup_archive import collect, prepare_restore
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from myai.base.database import Base

    chosen = {
        "myai_web_enabled": False,
        "myai_search_provider": "searxng",
        "myai_searxng_url": "https://suche.example.org",
    }
    (tmp_path / "memory.json").write_text("[]")
    (tmp_path / "user_prefs.json").write_text(json.dumps({"_users": {"alice": chosen}}))
    payload = collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert payload["records"]["preferences"] == chosen
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    target = sessionmaker(bind=engine)()
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    (target_dir / "memory.json").write_text("[]")
    (target_dir / "user_prefs.json").write_text(json.dumps({"_users": {}}))
    prepare_restore(payload, "carol", session=target, data_dir=target_dir, files_helper=NoFiles).apply()
    assert json.loads((target_dir / "user_prefs.json").read_text(encoding='utf-8'))["_users"]["carol"] == chosen
    target.close()
    engine.dispose()


def test_personality_rights_survive_restore(appdb, tmp_path):
    from myai import backup_archive
    from myai.backup_archive import collect, prepare_restore
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from myai.base.database import Base

    plain = {"id": "user-helfer", "name": "Helfer", "system_prompt": "", "inject_prefix": "", "inject_suffix": ""}
    restricted = {**plain, "id": "user-pruefer", "name": "Prüfer", "rights": {"calendar": "read", "mail": False}}
    (tmp_path / "memory.json").write_text("[]")
    (tmp_path / "user_prefs.json").write_text(json.dumps({"_users": {"alice": {"persona_templates": [plain]}}}))
    assert collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)["version"] == 19
    chosen = {"persona_templates": [plain, restricted]}
    (tmp_path / "user_prefs.json").write_text(json.dumps({"_users": {"alice": chosen}}))
    payload = collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert payload["version"] == 19
    for rights in ({"mail": True}, {}, {"mail": "false"}):
        broken = json.loads(json.dumps(payload))
        broken["records"]["preferences"]["persona_templates"][1]["rights"] = rights
        with pytest.raises(ArchiveError):
            backup_archive.validate(broken)
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    target = sessionmaker(bind=engine)()
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    (target_dir / "memory.json").write_text("[]")
    (target_dir / "user_prefs.json").write_text(json.dumps({"_users": {}}))
    prepare_restore(payload, "carol", session=target, data_dir=target_dir, files_helper=NoFiles).apply()
    assert json.loads((target_dir / "user_prefs.json").read_text(encoding='utf-8'))["_users"]["carol"] == chosen
    target.close()
    engine.dispose()


def test_photo_labels_survive_a_restore_per_owner(appdb, tmp_path):
    """The person's own words for photos go along, only theirs, and no photo file is written for them."""
    from datetime import datetime

    from myai.backup_archive import RestoreConflict, collect, prepare_restore
    from myai.base.database import Base, PhotoLabel
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    one, two = "a" * 64, "b" * 64
    stamp = datetime(2026, 12, 21, 10, 0)
    appdb.add_all(
        [
            PhotoLabel(owner="alice", sha256=one, label="hund am strand", created_at=stamp),
            PhotoLabel(owner="alice", sha256=one, label="urlaub", created_at=stamp),
            PhotoLabel(owner="alice", sha256=two, label="oma", created_at=stamp),
            PhotoLabel(owner="bob", sha256=one, label="geheim", created_at=stamp),
        ]
    )
    appdb.commit()
    payload = collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert "photo_labels" in payload["manifest"]["included"]
    assert sorted((row["sha256"], row["label"]) for row in payload["records"]["photo_labels"]) == [
        (one, "hund am strand"),
        (one, "urlaub"),
        (two, "oma"),
    ]
    assert {row["owner"] for row in payload["records"]["photo_labels"]} == {"alice"}
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    target = sessionmaker(bind=engine)()
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    (target_dir / "memory.json").write_text("[]")
    (target_dir / "user_prefs.json").write_text(json.dumps({"_users": {}}))
    target.add(PhotoLabel(owner="dave", sha256=one, label="bleibt", created_at=stamp))
    target.commit()
    prepare_restore(payload, "carol", session=target, data_dir=target_dir, files_helper=NoFiles).apply()
    rows = target.query(PhotoLabel.owner, PhotoLabel.sha256, PhotoLabel.label).order_by(
        PhotoLabel.owner, PhotoLabel.sha256, PhotoLabel.label
    )
    assert rows.all() == [
        ("carol", one, "hund am strand"),
        ("carol", one, "urlaub"),
        ("carol", two, "oma"),
        ("dave", one, "bleibt"),
    ]
    with pytest.raises(RestoreConflict):
        prepare_restore(payload, "carol", session=target, data_dir=target_dir, files_helper=NoFiles)
    target.close()
    engine.dispose()


@pytest.mark.parametrize(
    "change",
    [
        lambda rows: rows[0].update(label="x" * 41),
        lambda rows: rows[0].update(label="Hund"),
        lambda rows: rows[0].update(label="a,b"),
        lambda rows: rows[0].update(label=""),
        lambda rows: rows[0].update(label=5),
        lambda rows: rows[0].update(sha256="nicht-ein-hash"),
        lambda rows: rows[0].update(owner="bob"),
        lambda rows: rows.append(dict(rows[0])),
        lambda rows: rows.extend({**rows[0], "label": f"wort{n}"} for n in range(30)),
        lambda rows: rows[0].pop("created_at"),
    ],
    ids=["too-long", "not-lower-case", "comma", "empty", "not-text", "bad-hash", "foreign-owner", "duplicate",
         "too-many-per-photo", "missing-field"],
)  # fmt: skip
def test_photo_labels_that_break_the_rules_are_refused(appdb, tmp_path, change):
    from datetime import datetime

    from myai import backup_archive
    from myai.base.database import PhotoLabel

    appdb.add(PhotoLabel(owner="alice", sha256="c" * 64, label="oma", created_at=datetime(2026, 12, 21)))
    appdb.commit()
    payload = collect_alice(appdb, tmp_path)
    change(payload["records"]["photo_labels"])
    with pytest.raises(ArchiveError):
        backup_archive.validate(payload)


def collect_alice(appdb, tmp_path):
    from myai.backup_archive import collect

    return collect("alice", session=appdb, data_dir=tmp_path, files_helper=NoFiles)
