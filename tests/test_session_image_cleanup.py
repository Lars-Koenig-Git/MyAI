import json

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # synthetic database and import settings
from myai.base.database import Base, ChatMessage, GalleryImage, Session
from myai.base import session_manager
from myai.engine import session_image_cleanup


@pytest.mark.parametrize('fail_commit', [False, True])
def test_myai_session_deletion_only_retires_owned_images_after_commit(monkeypatch, tmp_path, fail_commit):
    engine = create_engine('sqlite:///:memory:')

    @event.listens_for(engine, 'connect')
    def enable_foreign_keys(connection, _):
        connection.execute('PRAGMA foreign_keys=ON')

    try:
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        monkeypatch.setattr(session_manager, 'SessionLocal', sessions)
        monkeypatch.setattr(session_image_cleanup, 'GENERATED_IMAGES_DIR', str(tmp_path))
        with sessions.begin() as db:
            db.add_all(
                [
                    Session(id='removed-chat', name='Removed chat', owner='alice', endpoint_url='', model='test'),
                    Session(id='kept-chat', name='Kept chat', owner='alice', endpoint_url='', model='test'),
                    Session(id='foreign-chat', name='Foreign chat', owner='bob', endpoint_url='', model='test'),
                ]
            )
            db.add_all(
                [
                    GalleryImage(id='own', filename='own.png', owner='alice', session_id='removed-chat'),
                    GalleryImage(id='other', filename='other.png', owner='alice', session_id='kept-chat'),
                    GalleryImage(id='foreign', filename='foreign.png', owner='bob', session_id='foreign-chat'),
                    GalleryImage(
                        id='foreign-bound', filename='foreign-bound.png', owner='bob', session_id='removed-chat'
                    ),
                    ChatMessage(
                        id='old-message',
                        session_id='removed-chat',
                        role='assistant',
                        content='Test',
                        meta_data=json.dumps(
                            {
                                'tool_events': [
                                    {'image_id': 'foreign'},
                                    {'image_url': '/api/generated-image/other.png'},
                                ]
                            }
                        ),
                    ),
                ]
            )
        for name in ('own', 'other', 'foreign', 'foreign-bound'):
            (tmp_path / f'{name}.png').write_bytes(b'synthetic bytes')

        manager = session_manager.SessionManager()
        if fail_commit:

            @event.listens_for(sessions, 'before_commit')
            def fail(_):
                raise RuntimeError('synthetic database failure')

        assert manager.delete_session('removed-chat') is not fail_commit
        with sessions() as db:
            assert (db.get(Session, 'removed-chat') is not None) is fail_commit
            assert db.get(GalleryImage, 'own').is_active is fail_commit
            for name in ('other', 'foreign', 'foreign-bound'):
                assert db.get(GalleryImage, name).is_active
                assert (tmp_path / f'{name}.png').read_bytes() == b'synthetic bytes'
        assert (tmp_path / 'own.png').exists() is fail_commit
    finally:
        engine.dispose()
