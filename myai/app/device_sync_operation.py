"""Synchronize the local rows and their agreed hashes in one database commit."""

from contextlib import nullcontext, suppress
from dataclasses import replace
from functools import partial
import json
import logging

from myai.base.atomic_io import atomic_write_json
from myai.base.database import GalleryImage, Project, Session
from myai.model_setup import apply_synced, seed as seed_model_setup
from myai.api.prefs_routes import _prefs_lock
from sqlalchemy.exc import SQLAlchemyError

from myai.app import tailnet
from myai.app.direct_note_preview import exchange_message
from myai.away_notices import exchange as exchange_notice_channel
from myai.app.direct_note_session import SYNC_VERSION
from myai.app.backup_gate import gate
from myai.app.device_attachment_refs import every_message, record_attachment_refs
from myai.app.device_attachment_transfer import catalog, synchronize as sync_attachments
from myai.app.device_chat_records import (
    DELETED,
    TRASHED,
    _active_chats as active_chats,
    chat_write_guard,
)
from myai.app.device_project_records import LITERATURE, PACKAGES, TABLES
from myai.app.device_chat_merge import join as join_chat, settings as chat_settings, settings_mark
from myai.app.device_conflict_resolution import apply_reviewed_choices, describe as describe_choice, resolution_action
from myai.app.device_gallery_files import is_device_gallery_filename
from myai.app.device_gallery_records import attachment_refs as gallery_attachment_refs
from myai.app.device_memory_records import apply_batch, linked_identities
from myai.app.device_memory_recovery import (
    MemorySyncRecoveryError,
    finish_memory_sync,
    finish_preference_sync,
    pending_preference_sync,
    read_memory_bytes,
    read_preferences_bytes,
    stage_memory_sync,
    stage_preference_sync,
)
from myai.app.device_key_transfer import exchange as exchange_keys, log_setup_notices
from myai.app.device_preference_records import (
    ABOUT,
    PROMPTS,
    join_persona,
    newer_pause,
    SITES,
    apply_batch as apply_preferences,
    stored_sites,
    stricter_sites,
    too_long_sites,
)
from myai.app.device_records import (
    CHAT_BASES,
    assert_history_supported,
    capture,
    chat_proposal_conflicts,
    confirm_sync_mode,
    exchange_records,
    history_of,
    memory_source_conflicts,
    negotiate_priority,
    priority_inventory,
    related_record_groups,
    same_settled_inventory,
    stage_changes,
)
from myai.app.device_skill_bundle_records import prepare_changes as prepare_bundle_changes
from myai.app.device_skill_bundle_recovery import SkillBundleSyncRecoveryError, finish_bundle_sync, stage_bundle_sync
from myai.app.device_sync_merge import digest, identity, plan, shared_bases
from myai.app.device_sync_quiet import both_inventories, both_unchanged, change_mark
from myai.app.device_sync_store import read_chat_bases, read_peer, remember_away, remember_chat_bases, save_peer

_MAX_CONFLICT_DETAILS = 24
SITES_KEY = ('preference', SITES)


class DeviceSync:
    def __init__(
        self,
        owner,
        sessions,
        *,
        paired_only=False,
        chat_turn=0,
        memory_manager=None,
        upload_store=None,
        preferences_path=None,
        gallery_store=None,
        skills_manager=None,
        rebind_from=None,
        away=None,
        quiet=None,
    ):
        self.owner = owner
        self.sessions = sessions
        self.paired_only = paired_only
        self.chat_turn = chat_turn
        self.memory_manager = memory_manager
        self.upload_store = upload_store
        self.preferences_path = preferences_path
        self.gallery_store = gallery_store
        self.skills_manager = skills_manager
        self.rebind_from = rebind_from
        self.away = away  # (address, port) of the paired device in Tailscale, when this connection may use it
        self.quiet = quiet  # device_sync_quiet.Quiet: what the runner keeps from one sync to the next

    def __call__(self, conn, *, peer_fingerprint, certificate, endpoint, initiator, check_access, protocol_version):
        self._notices = []
        outcome = self._records(
            conn,
            peer_fingerprint=peer_fingerprint,
            certificate=certificate,
            endpoint=endpoint,
            initiator=initiator,
            check_access=check_access,
            protocol_version=protocol_version,
        )
        # U6: a key the person chose to send goes once, after the records.
        try:
            outcome.update(
                exchange_keys(
                    conn,
                    owner=self.owner,
                    sessions=self.sessions,
                    peer_fingerprint=peer_fingerprint,
                    initiator=initiator,
                    check_access=check_access,
                )
            )
            # Paket 6: where each device signals that something is there.
            exchange_notice_channel(
                conn,
                owner=self.owner,
                sessions=self.sessions,
                peer_fingerprint=peer_fingerprint,
                initiator=initiator,
                check_access=check_access,
            )
        finally:
            if self._notices:
                log_setup_notices(self.sessions, self.owner, peer_fingerprint.hex(), self._notices)
        return outcome

    def _exchange_away(self, conn, pin, connection):
        """Both say their own Tailscale address (none while Tailscale is off); what the other sent last is kept."""
        theirs = exchange_message(
            conn,
            message={'version': SYNC_VERSION, 'away': tailnet.own_address()},
            parse=_away_message,
            **connection,
        )
        if theirs is not None:
            connection['check_access']()
            with gate.request(), self.sessions.begin() as db:
                remember_away(db, self.owner, pin, theirs)

    def _records(self, conn, *, peer_fingerprint, certificate, endpoint, initiator, check_access, protocol_version):
        if type(protocol_version) is not int or protocol_version != SYNC_VERSION:
            raise ValueError('Unsupported negotiated sync protocol')
        manager = self.memory_manager
        uploads = self.upload_store
        gallery = self.gallery_store
        skills = self.skills_manager
        preferences_path = self.preferences_path
        preferences_lock = _prefs_lock
        if manager is None:
            raise ValueError('Memory storage unavailable')
        if uploads is None:
            raise ValueError('Attachment storage unavailable')
        if preferences_path is None:
            raise ValueError('Preference storage unavailable')
        if gallery is None:
            raise ValueError('Gallery storage unavailable')
        if skills is None:
            raise ValueError('Skill storage unavailable')
        memory_lock = manager.transaction
        skills_lock = skills.transaction
        transfers = [
            (uploads, record_attachment_refs, ('chat', 'document', 'note', 'task', 'project')),
            (gallery, gallery_attachment_refs, ('gallery',)),
        ]
        pin = peer_fingerprint.hex()
        role = 'connect' if initiator else 'listen'
        host, port = endpoint
        connection = {'peer_fingerprint': peer_fingerprint, 'initiator': initiator, 'check_access': check_access}
        confirm_sync_mode(conn, **connection)
        with gate.request(), self.sessions.begin() as db:
            peer = read_peer(db, self.owner, pin)
            assert_history_supported(peer)
            known_address = (peer['role'], peer['host'], peer['port']) if peer else None
            if initiator and peer is not None and endpoint == self.away:
                host, port = peer['host'], peer['port']  # reached through Tailscale: the home address stays
                role = peer['role']
            if known_address != (role, host, port):
                # This point follows the TLS and application pin check. A LAN
                # discovery response alone never changes a saved pairing.
                rediscovered = initiator and peer is not None and self.rebind_from == known_address
                if self.paired_only and not rediscovered:
                    raise PermissionError('Pairing is unavailable')
                check_access()
                peer = save_peer(
                    db,
                    self.owner,
                    certificate,
                    pin,
                    peer['baseline'] if peer else {},
                    expected=peer,
                    pending=peer['pending'] if peer else None,
                    role=role,
                    host=host,
                    port=port,
                )

        # Both peers must remember this authenticated pairing before either can
        # commit record data. A later interrupted commit can then be retried.
        confirm_sync_mode(conn, **connection)
        self._exchange_away(conn, pin, connection)
        marked = partial(change_mark, self.sessions, manager.memory_file, preferences_path, skills.skills_root)
        offer = self.quiet.offer(marked()) if self.quiet is not None else ''
        if both_unchanged(conn, offer, **connection):
            self._notices = []
            return self.quiet.outcome()
        baseline, pending = peer['baseline'], peer['pending']
        with gate.request(), preferences_lock, self.sessions() as db:
            _seed_model_setup(db, preferences_path, self.owner, self.sessions)
        with gate.request(), memory_lock, preferences_lock, skills_lock, self.sessions() as db:
            entries = json.loads(read_memory_bytes(manager))
            owner_prefs = _read_owner_prefs(preferences_path, self.owner)
            identifiers = priority_inventory(
                db,
                self.owner,
                baseline,
                pending,
                memory_entries=entries,
                owner_prefs=owner_prefs,
                skills_manager=skills,
            )
        priority = negotiate_priority(conn, local=identifiers, turn=self.chat_turn, **connection)
        mark, busy = marked(), active_chats(self.owner)
        with gate.request(), memory_lock, preferences_lock, skills_lock, self.sessions() as db:
            entries = json.loads(read_memory_bytes(manager))
            owner_prefs = _read_owner_prefs(preferences_path, self.owner)
            too_large, packages_waiting, tables_waiting = set(), set(), set()
            local = capture(
                db,
                self.owner,
                baseline,
                pending,
                priority=priority,
                memory_entries=entries,
                owner_prefs=owner_prefs,
                upload_store=uploads,
                gallery_store=gallery,
                skills_manager=skills,
                too_large=too_large,
                packages_waiting=packages_waiting,
                tables_waiting=tables_waiting,
            )
            too_large = _chat_names(db, self.owner, too_large)
            packages_waiting = _shortened(packages_waiting)
            tables_waiting = _shortened(tables_waiting)
            # N1 a: which agreed chat settings this device holds; used only where the peer holds the same.
            stored_bases = read_chat_bases(db, self.owner, pin)
            local[CHAT_BASES] = [
                [chat_id, value, settings_mark(kept)] for (chat_id, value), kept in sorted(stored_bases.items())
            ]

        inventory = same_settled_inventory(conn, local=local, **connection)
        if inventory:
            choices = peer['choices']
            if choices:
                excluded_keys = {tuple(key) for key in local['blocked']}
                remaining = {key: token for key, token in choices.items() if (key in excluded_keys)}
                if remaining != choices:
                    with gate.request(), self.sessions.begin() as db:
                        check_access()
                        save_peer(
                            db,
                            self.owner,
                            certificate,
                            pin,
                            baseline,
                            expected=peer,
                            role=role,
                            host=host,
                            port=port,
                            pending=pending,
                            choices=remaining,
                        )
            # N1 a: also a sync with nothing to do keeps the agreed chat settings (after an update, at once).
            with gate.request(), self.sessions.begin() as db:
                _remember_chats(db, self.owner, pin, baseline, {**baseline, **(pending or {})}, local['records'], ())
            excluded = local['excluded']
            progressed = False
            for store, refs, _ in transfers:
                if store is gallery:
                    # An equal gallery inventory already proves both sides
                    # have the registered bytes. Upload refs alone cannot.
                    continue
                files = catalog(local['records'], references=refs)
                if files:
                    progressed |= sync_attachments(
                        conn, owner=self.owner, store=store, offered=files, wanted=files, **connection
                    )
                    with gate.request():
                        excluded += len(
                            _records_waiting_for_files(store.available, self.owner, local['records'], references=refs)
                        )
            _pause_after_sync(preferences_path, self.owner, self.sessions, pin)
            _stop_trashed_jobs(self.owner)
            outcome = {'added': 0, 'updated': 0, 'removed': 0, 'conflicts': 0, 'excluded': excluded}
            if too_large:
                outcome['too_large'] = too_large
            if packages_waiting:
                outcome['packages_waiting'] = packages_waiting
            if tables_waiting:
                outcome['tables_waiting'] = tables_waiting
            self._notices = []
            if progressed:
                outcome['attachments_progress'] = True
            if self.quiet is not None:
                self.quiet.keep(inventory, mark, outcome)
            return outcome
        remote = exchange_records(conn, local=local, **connection)
        blocked = {tuple(key) for key in local['blocked'] + remote['blocked']}
        records = (*local['records'], *remote['records'])
        changing_calendars = set()
        local_calendars = {row['id'] for row in local['records'] if row['kind'] == 'calendar_catalog'}
        remote_calendars = {row['id'] for row in remote['records'] if row['kind'] == 'calendar_catalog'}
        changing_calendars = local_calendars ^ remote_calendars
        # Creating or removing a calendar moves its affected events in the
        # same transaction. A rename can merge independently of event edits.
        related_groups = related_record_groups(records, blocked=blocked, changing_calendars=changing_calendars)
        blocked = _with_related_group_members(blocked, related_groups)
        observations = {}
        observations = {
            f'{side}_current': {
                identity(record): digest(record) for record in packet['records'] if identity(record) not in blocked
            }
            for side, packet in (('local', local), ('remote', remote))
        }
        agreed, remote_base = shared_bases(
            baseline, history_of(remote, 'baseline'), pending, history_of(remote, 'pending'), **observations
        )
        result = plan(local['records'], remote['records'], local_base=agreed, remote_base=remote_base, blocked=blocked)
        unresolved = set(result.conflicts)
        result, next_choices = apply_reviewed_choices(
            result,
            pin=pin,
            local=local['records'],
            peer=remote['records'],
            choices=peer['choices'],
            blocked=blocked,
        )
        reviewed = unresolved.difference(result.conflicts)
        if related_groups and result.conflicts:
            conflicts = _with_related_group_members(set(result.conflicts), related_groups)
            next_choices.update((key, peer['choices'][key]) for key in reviewed & conflicts)
            result = replace(
                result,
                conflicts=tuple(sorted(conflicts)),
                changes=tuple(
                    (before, after) for before, after in result.changes if identity(after or before) not in conflicts
                ),
            )
        if result.conflicts:
            theirs = {(chat_id, value): mark for chat_id, value, mark in remote[CHAT_BASES]}
            settled = {key: kept for key, kept in stored_bases.items() if theirs.get(key) == settings_mark(kept)}
            result = _join_chats(
                result, local['records'], remote['records'], related_groups, agreed, remote_base, settled
            )
        if result.conflicts:
            result = _join_personas(result, local['records'], remote['records'], related_groups, agreed, remote_base)
        incoming = [after for _, after in result.changes if after is not None]
        incoming_chats = [record for record in incoming if record['kind'] == 'chat']
        progressed = False
        for store, refs, families in transfers:
            offered = catalog(local['records'], references=refs)
            advertised = catalog(remote['records'], references=refs)
            accepted = [record for record in incoming if record['kind'] in families]
            if store is uploads:
                local_hashes = {
                    identity(record): digest(record) for record in local['records'] if record['kind'] in families
                }
                accepted.extend(
                    record
                    for record in remote['records']
                    if identity(record) in local_hashes
                    and local_hashes[identity(record)] == digest(record)
                    and identity(record) not in blocked
                )
            wanted = {key: advertised[key] for key in catalog(accepted, references=refs) if key in advertised}
            progressed |= sync_attachments(
                conn, owner=self.owner, store=store, offered=offered, wanted=wanted, **connection
            )
        check_access()
        guard = (
            chat_write_guard()
            if any((after or before)['kind'] in ('chat', 'project', 'work') for before, after in result.changes)
            else nullcontext()
        )
        changes_sql, changes_memory, changes_prefs, changes_skills = [], [], [], []
        file_changes = {'memory': changes_memory, 'preference': changes_prefs, 'skill': changes_skills}
        for before, after in result.changes:
            changes = file_changes.get((after or before)['kind'], changes_sql)
            changes.append((before, after))
        with gate.request(), guard, memory_lock, preferences_lock, skills_lock:
            before_raw = read_memory_bytes(manager)
            entries = json.loads(before_raw) if before_raw is not None else None
            prefs_raw, prefs = _preference_snapshot(preferences_path)
            owner_prefs = _owner_prefs(prefs, self.owner)
            journaled = False
            prefs_journaled = False
            skills_journaled = False
            setup_notices = []
            with self.sessions.begin() as db:
                sql = db.connection()
                if sql.dialect.name == 'sqlite' and not sql.connection.driver_connection.in_transaction:
                    # Changes that do not fit into SQLite's cache would lock the file for everyone until the end: MyAI
                    # could not read meanwhile, nor this sync see (``check_access``) that the pairing still stands.
                    # SQLite takes this setting only before the transaction begins.
                    sql.exec_driver_sql('PRAGMA cache_spill = OFF')
                    sql.exec_driver_sql('BEGIN IMMEDIATE')
                # A stale pairing or snapshot must never advance the base. From here on nobody else can commit; with the
                # mark of before the snapshot it still holds, else everything is read again to compare.
                unchanged = mark is not None and marked() == mark and active_chats(self.owner) == busy
                if read_peer(db, self.owner, pin) != peer or (
                    not unchanged
                    and {
                        **capture(
                            db,
                            self.owner,
                            baseline,
                            pending,
                            priority=priority,
                            memory_entries=entries,
                            owner_prefs=owner_prefs,
                            upload_store=uploads,
                            gallery_store=gallery,
                            skills_manager=skills,
                        ),
                        # The held chat settings are no data of the snapshot (read once with it).
                        **({CHAT_BASES: local[CHAT_BASES]}),
                    }
                    != local
                ):
                    raise ValueError('Local data changed while synchronizing')
                waiting = set()
                for store, refs, families in transfers:
                    matching = (record for record in incoming if record['kind'] in families)
                    reserve = partial(store.reserve, db=db) if store is gallery else store.reserve
                    waiting.update(_records_waiting_for_files(reserve, self.owner, matching, references=refs))
                waiting = _with_related_group_members(waiting, related_groups)
                # A reviewed image may take several passes. Keep its choice
                # until the selected version can actually be committed.
                next_choices.update((key, peer['choices'][key]) for key in reviewed & waiting)
                blocked.update(waiting)
                blocked_chats = set()
                if manager:
                    blocked_chats = chat_proposal_conflicts(db, self.owner, incoming_chats, entries)
                unavailable_sql = waiting | _with_related_group_members(
                    {('chat', identifier) for identifier in blocked_chats}, related_groups
                )
                allowed_sql = [
                    (before, after) for before, after in changes_sql if identity(after or before) not in unavailable_sql
                ]
                retain_links = set()
                link_targets = None
                remote_chats = {record['id'] for record in remote['records'] if record['kind'] == 'chat'}
                remote_unavailable = {identifier for kind, identifier in remote['blocked'] if kind == 'chat'}
                uncertain = blocked_chats | {
                    identifier for kind, identifier in set(result.conflicts) | blocked if kind == 'chat'
                }
                link_targets = remote_chats - uncertain
                retain_links = uncertain - remote_chats - remote_unavailable
                gallery_before = _current_gallery_files(db, self.owner, allowed_sql) if gallery else {}
                totals, rejected = stage_changes(
                    db,
                    self.owner,
                    allowed_sql,
                    retain_links=retain_links,
                    link_targets=link_targets,
                    upload_store=uploads,
                    gallery_store=gallery,
                    work_groups=related_groups,
                    reviewed_documents={key[1] for key in reviewed if key[0] == 'document'},
                )
                if any(after is not None and after['kind'] == 'note' for _, after in allowed_sql):
                    from myai.legacy_notes import migrate

                    migrate(db, self.owner)
                rejected.update(('chat', identifier) for identifier in blocked_chats)
                rejected = _with_related_group_members(rejected, related_groups)
                next_choices.update((key, peer['choices'][key]) for key in reviewed & rejected)
                if changes_memory:
                    updated, rejected_memories = _stage_memories(db, self.owner, entries, changes_memory, totals)
                    rejected.update(('memory', identifier) for identifier in rejected_memories)
                    if updated != entries:
                        after_raw = json.dumps(updated, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')
                        stage_memory_sync(db, manager, before_raw, after_raw)
                        journaled = True
                if changes_prefs:
                    updated, rejected_prefs = _stage_preferences(owner_prefs, changes_prefs)
                    if updated is not None:
                        # U6: endpoints follow a synced setup, never touching a key.
                        updated, held, setup_notices = apply_synced(db, self.owner, owner_prefs, updated)
                        rejected_prefs = set(rejected_prefs) | held
                    rejected.update(('preference', identifier) for identifier in rejected_prefs)
                    for before, after in changes_prefs:
                        if (after or before)['id'] not in rejected_prefs:
                            totals['added' if before is None else 'removed' if after is None else 'updated'] += 1
                    if updated != owner_prefs:
                        prefs.setdefault('_users', {})[self.owner] = updated
                        after_raw = json.dumps(prefs, indent=2, allow_nan=False).encode('utf-8')
                        stage_preference_sync(db, preferences_path, prefs_raw, after_raw)
                        prefs_journaled = True
                if changes_skills:
                    prepared, rejected_skills = prepare_bundle_changes(skills, self.owner, changes_skills)
                    rejected.update(('skill', identifier) for identifier in rejected_skills)
                    if prepared:
                        stage_bundle_sync(db, skills, self.owner, prepared)
                        skills_journaled = True
                    for before, after in changes_skills:
                        if (after or before)['id'] not in rejected_skills:
                            action = 'added' if before is None else 'removed' if after is None else 'updated'
                            totals[action] += 1
                check_access()
                projected = result.baseline
                conflicts = set(result.conflicts) | rejected
                for key in conflicts | blocked:
                    if pending is not None and key in pending:
                        projected[key] = pending[key]
                    elif key in agreed:
                        projected[key] = agreed[key]
                    else:
                        projected.pop(key, None)
                next_pending = None if projected == agreed else projected
                if agreed != baseline or next_pending != pending or next_choices != peer['choices']:
                    save_peer(
                        db,
                        self.owner,
                        certificate,
                        pin,
                        agreed,
                        pending=next_pending,
                        expected=peer,
                        role=role,
                        host=host,
                        port=port,
                        choices=next_choices,
                    )
                _remember_chats(db, self.owner, pin, agreed, projected, records, result.changes)
            if gallery_before:
                # This is space reclamation after a committed metadata change.
                with suppress(SQLAlchemyError):
                    _discard_retired_gallery(gallery, self.sessions, self.owner, gallery_before, rejected)
            if journaled:
                _complete_memory_write(self.sessions, manager)
            if prefs_journaled:
                try:
                    if not finish_preference_sync(self.sessions, preferences_path):
                        raise MemorySyncRecoveryError('Committed preference intent is missing')
                except MemorySyncRecoveryError:
                    gate.require_restart()
                    raise
            if skills_journaled:
                try:
                    if not finish_bundle_sync(self.sessions, skills):
                        raise SkillBundleSyncRecoveryError('Committed skill intent is missing')
                except SkillBundleSyncRecoveryError:
                    gate.require_restart()
                    raise
        _take_deletions(self.sessions, self.owner, local, remote, uploads)
        _take_literature(self.sessions, self.owner, remote)
        _take_workspace(self.sessions, self.owner, remote)
        _take_sheet(self.sessions, self.owner, remote)
        from myai import about_me

        _take_joined(preferences_path, self.owner, remote, ABOUT, about_me)
        from myai import prompts

        _take_joined(preferences_path, self.owner, remote, PROMPTS, prompts)
        packages_crowded = []
        packages_crowded = _take_packages(self.sessions, self.owner, remote)
        tables_dropped = tables_refused = []
        tables_dropped, tables_refused = _take_tables(self.sessions, self.owner, remote, self.upload_store)
        sites_too_long = []
        if SITES_KEY in conflicts:
            sites_too_long = _sites_too_long(local, remote)
            if not sites_too_long and _take_stricter_sites(preferences_path, self.owner, local, remote):
                # Both devices hold the same stricter lists now; the next sync agrees on them.
                conflicts.discard(SITES_KEY)
                result = replace(result, conflicts=tuple(key for key in result.conflicts if key != SITES_KEY))
                rejected.discard(SITES_KEY)
        _pause_after_sync(preferences_path, self.owner, self.sessions, pin)
        _stop_trashed_jobs(self.owner)
        _tidy_purged(self.sessions, self.owner, local, uploads)
        _tidy_dropped(self.sessions, self.owner, local, remote, uploads)
        from myai.chat_delete import tidy_later

        # CA2b: a file that outlived its deleted message for a day is looked at again, beside the sync.
        tidy_later(getattr(uploads, 'handler', None), self.owner, sessions=self.sessions)
        outcome = {**totals, 'conflicts': len(conflicts), 'excluded': len(blocked)}
        if too_large:
            outcome['too_large'] = too_large
        if packages_waiting:
            outcome['packages_waiting'] = packages_waiting
        if packages_crowded:
            # Both devices keep their own values; the device view asks to remove some on one device.
            outcome['packages_crowded'] = packages_crowded
        if tables_waiting:
            outcome['tables_waiting'] = tables_waiting
        if tables_dropped:
            # Together there were more tables than a project keeps: the device view names once what went.
            outcome['tables_dropped'] = tables_dropped
        if tables_refused:
            # What the other device sent did not pass the check; nothing of it was stored.
            outcome['tables_refused'] = tables_refused
        if sites_too_long:
            # The device view asks to shorten them on one device; everything else synced.
            outcome['sites_too_long'] = sites_too_long
        if conflicts:
            outcome['conflict_details'] = _conflict_details(
                local,
                remote,
                result.conflicts,
                rejected,
                unresolved=unresolved,
                queued=next_choices,
                pin=pin if self.paired_only else None,
            )
        if progressed:
            outcome['attachments_progress'] = True
        self._notices = setup_notices  # Committed: say so after the device is known.
        if self.quiet is not None:
            # An open question (two versions of one entry) stays until the person decides. When this sync changed
            # nothing, the next needs no new comparison either; with a change the mark is no longer the same.
            self.quiet.keep(both_inventories(local['records'], remote['records']), mark, outcome)
        return outcome


def _away_message(value):
    if (
        not isinstance(value, dict)
        or set(value) != {'version', 'away'}
        or type(value['version']) is not int
        or value['version'] != SYNC_VERSION
        or not (
            value['away'] is None
            or (isinstance(value['away'], str) and tailnet.address(value['away']) == value['away'])
        )
    ):
        raise ValueError('Invalid sync message')
    return value['away']


def _take_deletions(sessions, owner, local, remote, uploads):
    """CA2b: what the other device deleted in a chat goes here too, also where the two chats did not merge.

    Runs after the sync is saved. A chat that the merge took is clean already; its files are tidied here.
    """
    from myai.chat_delete import sweep

    deleted = {
        record['id']: record['values'][DELETED]
        for record in remote['records']
        if record['kind'] == 'chat' and DELETED in record['values']
    }
    if not deleted:
        return
    files = {}
    for record in local['records']:
        gone = set(deleted.get(record['id'], ())) if record['kind'] == 'chat' else None
        if gone:
            files[record['id']] = {
                ref['attachment_id']
                for message in every_message(record)
                if message['id'] in gone
                for ref in message['metadata'].get('attachment_refs', ())
            }
    try:
        with gate.request():
            sweep(owner, deleted, sessions=sessions, upload_handler=uploads.handler if uploads else None, files=files)
    except SQLAlchemyError:
        # The next sync brings the same list again.
        logging.getLogger(__name__).warning(
            'Gelöschte Chatnachrichten des anderen Geräts blieben stehen.', exc_info=True
        )


def _tidy_dropped(sessions, owner, local, remote, uploads):
    """Bereich leeren → Anhänge: a file a record here named and the other device's record no longer names.

    Runs after the sync is saved. The file goes only if nothing names it any more (``remove_files``):
    where this device kept its own record (a conflict), that record still names it and it stays.
    """
    from myai.chat_delete import remove_files

    if uploads is None:
        return
    theirs = {identity(record): record for record in remote['records']}
    files = set()
    for record in local['records']:
        other = theirs.get(identity(record))
        mine = record_attachment_refs(record) if other is not None else None
        if mine:
            files |= set(mine) - set(record_attachment_refs(other))
    if not files:
        return
    try:
        with gate.request():
            remove_files(owner, files, uploads.handler, sessions)
    except SQLAlchemyError:
        logging.getLogger(__name__).warning(
            'Dateien, die das andere Gerät gelöscht hat, blieben liegen.', exc_info=True
        )


def _tidy_purged(sessions, owner, local, uploads):
    """Papierkorb: what this sync deleted for good (it lay in the trash here) leaves no files behind.

    Runs after the sync is saved, like „Endgültig löschen“ here: a file goes only if nothing names it.
    """
    from myai.base.database import Document, Session
    from myai.chat_delete import _uploads, remove_files

    trashed = {
        (record['kind'], record['id']): record
        for record in local['records']
        if (record['kind'] == 'document' and record['values']['is_active'] is False)
        or (record['kind'] == 'chat' and record['values'].get(TRASHED))
    }
    if not trashed or uploads is None:
        return
    try:
        with gate.request(), sessions() as db:
            kept = {
                ('document', key)
                for (key,) in db.query(Document.id).filter(
                    Document.id.in_([key for kind, key in trashed if kind == 'document'] or [''])
                )
            }
            kept |= {
                ('chat', key)
                for (key,) in db.query(Session.id).filter(
                    Session.id.in_([key for kind, key in trashed if kind == 'chat'] or [''])
                )
            }
        files = set()
        for key, record in trashed.items():
            if key in kept:
                continue
            for message in every_message(record) if key[0] == 'chat' else ():
                files |= _uploads(message['content'], json.dumps(message['metadata']))
            if key[0] == 'document':
                from myai.engine.upload_handler import extract_internal_upload_ids

                values = record['values']
                files |= extract_internal_upload_ids(
                    [values['current_content'], *(v['content'] for v in values['versions'])]
                )
        if files:
            with gate.request():
                remove_files(owner, files, uploads.handler, sessions)
    except SQLAlchemyError:
        logging.getLogger(__name__).warning('Dateien von endgültig Gelöschtem blieben liegen.', exc_info=True)


def _take_literature(sessions, owner, remote):
    """Literatur 3: join the other device's literature collections into the ones stored here.

    Runs after the sync is saved, one short write per project whose collection really changes; the other
    device does the same with what it got from here, so both end with the same collection. A project that
    is not here (deleted here, or its record was not taken) is skipped: nothing is created for it.
    """
    from myai import literature_collection

    collections = {
        record['id']: record['values'][LITERATURE]
        for record in remote['records']
        if record['kind'] == 'project' and LITERATURE in record['values']
    }
    for project_id, incoming in sorted(collections.items()):
        try:
            with gate.request(), sessions.begin() as db:
                connection = db.connection()
                if connection.dialect.name == 'sqlite':
                    connection.exec_driver_sql('BEGIN IMMEDIATE')
                literature_collection.merge_into(db, owner, project_id, incoming)
        except (SQLAlchemyError, ValueError):
            # The next sync brings the same collection again.
            logging.getLogger(__name__).warning(
                'Die Literatursammlung des anderen Geräts wurde nicht übernommen.', exc_info=True
            )


def _take_workspace(sessions, owner, remote):
    """O1: join the other device's folders and pinned chats of each project into the ones stored here.

    Like the literature collection: after the sync is saved, one short write per project whose arrangement
    really changes; the other device does the same, so both end alike. A project that is not here is skipped.
    """
    from myai import project_workspace
    from myai.app.device_project_records import WORKSPACE

    arranged = {
        record['id']: record['values'][WORKSPACE]
        for record in remote['records']
        if record['kind'] == 'project' and WORKSPACE in record['values']
    }
    for project_id, incoming in sorted(arranged.items()):
        try:
            with gate.request(), sessions.begin() as db:
                connection = db.connection()
                if connection.dialect.name == 'sqlite':
                    connection.exec_driver_sql('BEGIN IMMEDIATE')
                project_workspace.merge_into(db, owner, project_id, incoming)
        except (SQLAlchemyError, ValueError):
            # The next sync brings the same arrangement again.
            logging.getLogger(__name__).warning(
                'Die Projektordner des anderen Geräts wurden nicht übernommen.', exc_info=True
            )


def _take_sheet(sessions, owner, remote):
    """O1 Paket 2: join the other device's sheet of each project into the one stored here, line by line.

    Like the arrangement: after the sync is saved, one short write per project whose sheet really changes.
    """
    from myai import project_sheet
    from myai.app.device_project_records import SHEET

    sheets = {
        record['id']: record['values'][SHEET]
        for record in remote['records']
        if record['kind'] == 'project' and SHEET in record['values']
    }
    for project_id, incoming in sorted(sheets.items()):
        try:
            with gate.request(), sessions.begin() as db:
                connection = db.connection()
                if connection.dialect.name == 'sqlite':
                    connection.exec_driver_sql('BEGIN IMMEDIATE')
                project_sheet.merge_into(db, owner, project_id, incoming)
        except (SQLAlchemyError, ValueError):
            # The next sync brings the same sheet again.
            logging.getLogger(__name__).warning(
                'Das Projektblatt des anderen Geräts wurde nicht übernommen.', exc_info=True
            )


def _take_packages(sessions, owner, remote):
    """Umbaupaket 12: join the other device's add-on values and deletion marks of each project into the ones here.

    Like the sheet: after the sync is saved, one short write per project whose values really change. The add-on
    need not be installed and none of its code runs. A command that read the values before (``extensions``)
    cannot store its result afterwards: the write and the count of what changed happen under ``data.GUARD``,
    which a command also holds while it checks that count and stores.

    Returns the names of the projects whose values of both devices together are too many for one add-on: nothing
    is joined there, each device keeps its own (for the device view, like ``_chat_names``).
    """
    from myai.app.packages import data, data_sync

    stored = {
        record['id']: record['values'][PACKAGES]
        for record in remote['records']
        if record['kind'] == 'project' and PACKAGES in record['values']
    }
    crowded = set()
    for project_id, incoming in sorted(stored.items()):
        try:
            with data.GUARD, gate.request():
                with sessions.begin() as db:
                    connection = db.connection()
                    if connection.dialect.name == 'sqlite':
                        connection.exec_driver_sql('BEGIN IMMEDIATE')
                    full = set()
                    changed = data_sync.merge_into(db, owner, project_id, incoming, full)
                    if full:
                        crowded.add(db.get(Project, project_id).name)
                for package_id in changed:
                    data.note_moved(owner, package_id)
        except (SQLAlchemyError, ValueError):
            # The next sync brings the same values again.
            logging.getLogger(__name__).warning(
                'Die Paketdaten des anderen Geräts wurden nicht übernommen.', exc_info=True
            )
    return _shortened(crowded)


def _take_tables(sessions, owner, remote, uploads=None):
    """14a (A2, A3): join the other device's part ``tables`` of each project (how its tables are read, the table
    directory, which file replaced which) into what is stored here.

    Like the add-on values: after the sync is saved, one short write per project that really changes, under
    ``data.GUARD`` like a command's write of a reading (``tables.store.write``), so that a page that read the old
    choice gets 409 when it writes. Normal table files whose bytes came with this or an earlier sync (``uploads``)
    get their place here. Returns the names of the tables and files held here that the project's limits pushed out
    (those chosen or changed last stay) and of the projects whose part did not pass the check on arrival
    (``REFUSED``: nothing of it is stored).
    """
    from myai.app.packages import data
    from myai.tables import sync as table_sync

    stored = {
        record['id']: record['values'][TABLES]
        for record in remote['records']
        if record['kind'] == 'project' and TABLES in record['values']
    }
    dropped, refused = set(), set()
    names = {record['id']: record['values']['name'] for record in remote['records'] if record['kind'] == 'project'}
    for project_id, incoming in sorted(stored.items()):
        if incoming == table_sync.REFUSED:
            refused.add(names[project_id])
            continue
        try:
            with data.GUARD, gate.request():
                with sessions.begin() as db:
                    connection = db.connection()
                    if connection.dialect.name == 'sqlite':
                        connection.exec_driver_sql('BEGIN IMMEDIATE')
                    table_sync.merge_into(db, owner, project_id, incoming, dropped,
                                          uploads.available if uploads is not None else None)  # fmt: skip
        except (SQLAlchemyError, ValueError):
            # The next sync brings the same readings again.
            logging.getLogger(__name__).warning(
                'Wie das andere Gerät die Tabellen liest, wurde nicht übernommen.', exc_info=True
            )
    return _shortened(dropped), _shortened(refused)


def _take_joined(path, owner, remote, identifier, pages):
    """The other device's page „Über dich“ (O1 Paket 2) or prompts joined into this one's (their hash never differs,
    see digest); ``pages`` is the module they belong to.

    Like the project sheet: after the sync is saved, one short write of this device's preferences when something
    really changes.
    """
    from myai.app.device_preference_records import joined

    incoming = [
        record['values']['value']
        for record in remote['records']
        if record['kind'] == 'preference' and record['id'] == identifier
    ]
    if not incoming or path is None:
        return
    try:
        with gate.request(), _prefs_lock:
            raw, prefs = _preference_snapshot(path)
            users = prefs.get('_users') if isinstance(prefs, dict) else None
            if raw is None or not isinstance(users, dict) or not isinstance(users.get(owner, {}), dict):
                return  # a legacy or unreadable store takes no owner page (the preferences are blocked as well)
            mine = users.get(owner, {})
            current = mine.get(pages.PREF)
            both = joined(pages, current, incoming[0])
            if both == current:
                return
            users[owner] = {**mine, pages.PREF: both}
            atomic_write_json(path, prefs, indent=2)
    except (OSError, ValueError):
        # The next sync brings the same again.
        logging.getLogger(__name__).warning(
            '„%s“ des anderen Geräts wurde nicht übernommen.', identifier, exc_info=True
        )


def _shortened(names):
    """Project names for the device view: at most 20, shortened, sorted."""
    return sorted({(name or 'Ohne Titel').strip()[:80] or 'Ohne Titel' for name in names})[:20]


def _chat_names(db, owner, identifiers):
    """N1 a: the names of the chats too large for the sync, for the device view (at most 20, shortened)."""
    if not identifiers:
        return []
    rows = db.query(Session.name).filter(Session.owner == owner, Session.id.in_(sorted(identifiers)[:200]))
    names = sorted((name or 'Ohne Titel').strip()[:80] or 'Ohne Titel' for (name,) in rows)
    return names[:20]


def _remember_chats(db, owner, pin, agreed, projected, records, changes):
    """N1 a: the settings of each chat under its agreed and its staged hash (device_sync_store.DeviceChatBase)."""
    chats = {key for key in agreed.keys() | projected.keys() if key[0] == 'chat'}
    kept = {(key[1], value) for key in chats for value in (agreed.get(key), projected.get(key)) if value}
    stored = set(read_chat_bases(db, owner, pin))
    candidates = {}
    for record in (*records, *(after for _, after in changes if after is not None)):
        if record['kind'] == 'chat' and (record['id'], projected.get(('chat', record['id']))) not in stored:
            candidates.setdefault(record['id'], []).append(record)
    new = {}
    for chat_id, found in candidates.items():
        wanted = projected.get(('chat', chat_id))
        for record in found:
            if wanted and digest(record) == wanted:
                new[(chat_id, wanted)] = chat_settings(record)
                break
    remember_chat_bases(db, owner, pin, kept, new)


def _join_chats(result, local, remote, groups, local_base, remote_base, settled=None):
    """N1 a: a chat both devices changed is joined the same way on both (device_chat_merge) instead of staying a
    conflict for good, from the state both last agreed on when they agree on one. Chats tied to other records
    (work, documents) keep the conflict."""
    mine = {identity(record): record for record in local if record['kind'] == 'chat'}
    theirs = {identity(record): record for record in remote if record['kind'] == 'chat'}
    tied = set().union(*groups) if groups else set()
    changes, baseline, left = list(result.changes), dict(result.baseline), []
    for key in result.conflicts:
        joined = None
        if key in mine and key in theirs and key not in tied:
            base = local_base.get(key)
            base = base if base == remote_base.get(key) else None
            settings = (settled or {}).get((key[1], base)) if base else None
            joined = join_chat(mine[key], theirs[key], base, settings)
        if joined is None:
            left.append(key)
            continue
        if digest(joined) != digest(mine[key]):
            changes.append((mine[key], joined))
        baseline[key] = digest(joined)
    return replace(result, changes=tuple(changes), conflicts=tuple(left), baseline=baseline)


def _join_personas(result, local, remote, groups, local_base, remote_base):
    """P1: a personality both devices changed is joined the same way on both (``join_persona``): the stricter
    rights of both, never a conflict that stays for good. Paket P: „Alle anhalten“ switched on both devices at once
    takes the newer switch on both (``newer_pause``)."""
    mine = {identity(record): record for record in local if record['kind'] == 'preference'}
    theirs = {identity(record): record for record in remote if record['kind'] == 'preference'}
    tied = set().union(*groups) if groups else set()
    changes, baseline, left = list(result.changes), dict(result.baseline), []
    for key in result.conflicts:
        base = local_base.get(key)
        base = base if base == remote_base.get(key) else None
        joined = (
            (newer_pause(mine.get(key), theirs.get(key)) or join_persona(mine.get(key), theirs.get(key), base))
            if key not in tied
            else None
        )
        if joined is None:
            left.append(key)
            continue
        if digest(joined) != digest(mine[key]):
            changes.append((mine[key], joined))
        baseline[key] = digest(joined)
    return replace(result, changes=tuple(changes), conflicts=tuple(left), baseline=baseline)


def _stop_trashed_jobs(owner):
    """A job whose chat the other device put into the Papierkorb stops here too."""
    from myai.agent_work_routes import set_aside_trashed

    try:
        with gate.request():
            set_aside_trashed(owner)
    except SQLAlchemyError:
        logging.getLogger(__name__).warning('Aufträge im Papierkorb ließen sich nicht anhalten.', exc_info=True)


def _pause_after_sync(path, owner, sessions, pin):
    """Paket P: this device follows „Alle anhalten“ of the account as it stands after the sync (also when it came
    earlier and the device stopped before following it). Only its arrival here ends what runs here. It also notes
    that the other device follows the pause, for the note under Automationen."""
    from myai import automation_pause

    try:
        with gate.request():
            automation_pause.remember_peer(owner, pin, sessions)
    except Exception:  # noqa: BLE001 - only the note's wording depends on it; the next sync notes it again
        logging.getLogger(__name__).warning('Ob das andere Gerät „Alle anhalten“ kennt, blieb offen.', exc_info=True)
    try:
        with gate.request():
            changed = automation_pause.follow(
                owner, lambda who: automation_pause.wish_of(_read_owner_prefs(path, who)), sessions
            )
        if changed == 'paused':
            automation_pause.stop_soon(owner)
    except Exception:  # noqa: BLE001 - the sync is saved; the next sync (or the start) follows the wish again
        logging.getLogger(__name__).warning('„Alle anhalten“ des anderen Geräts wurde nicht übernommen.', exc_info=True)


def _sites_value(packet):
    return next(
        (
            record['values']['value']
            for record in packet['records']
            if record['kind'] == 'preference' and record['id'] == SITES
        ),
        None,
    )


def _sites_too_long(local, remote):
    """The site lists whose join would be too long: they stay a conflict, named in the device view."""
    mine, theirs = _sites_value(local), _sites_value(remote)
    if mine is None or theirs is None:
        return []
    try:
        return too_long_sites(mine, theirs)
    except ValueError:
        return []


def _take_stricter_sites(path, owner, local, remote):
    """N1 a: both devices changed the site lists under Websuche. Each takes the stricter join of both (the same on
    both devices), so that neither visits a page the other has blocked. True when this device holds it now."""
    from myai import web_sites

    mine, theirs = _sites_value(local), _sites_value(remote)
    if mine is None or theirs is None or path is None:
        return False
    try:
        joined = stricter_sites(mine, theirs)
        with gate.request(), _prefs_lock:
            _raw, prefs = _preference_snapshot(path)
            users = prefs.get('_users') if isinstance(prefs, dict) else None
            current = users.get(owner) if isinstance(users, dict) else None
            if not isinstance(current, dict) or stored_sites(current) != mine:
                return False  # changed here meanwhile: the next sync looks again
            users[owner] = {
                **current,
                web_sites.NEVER: joined['never'],
                web_sites.ONLY: joined['only'],
                web_sites.ALLOWED: joined['allowed'],
            }
            atomic_write_json(path, prefs, indent=2)
        return True
    except (OSError, ValueError):
        logging.getLogger(__name__).warning(
            'Die Seitenlisten der beiden Geräte wurden nicht zusammengeführt.', exc_info=True
        )
        return False


def _conflict_details(local, remote, divergent, rejected, *, unresolved, queued, pin=None):
    """Summarize the observed conflict without keeping a second copy of either record."""
    candidates = set(divergent) | rejected
    local_records = {identity(record): record for record in local['records'] if identity(record) in candidates}
    peer_records = {identity(record): record for record in remote['records'] if identity(record) in candidates}
    # This device's names win; a project only the peer knows still has its name.
    project_names = {
        record['id']: record['values']['name']
        for record in [*remote['records'], *local['records']]
        if record['kind'] == 'project'
    }
    reviewable = {}
    for key in unresolved - rejected:
        action = resolution_action(key, local_records.get(key), peer_records.get(key))
        if action is not None:
            reviewable[key] = action
    keys = sorted(candidates, key=lambda key: (key not in reviewable, key in queued, key))[:_MAX_CONFLICT_DETAILS]
    details = []
    for key in keys:
        record = local_records.get(key) or peer_records.get(key)
        kind = record['kind'] if record else key[0]
        values = record['values'] if record else {}
        title = None
        if kind in ('note', 'task', 'document', 'work'):
            title = values.get('title')
        elif kind in ('project', 'chat', 'gallery_album', 'contact', 'calendar_catalog'):
            title = values.get('name')
        elif kind == 'gallery':
            title = values.get('caption') or values.get('prompt')
        elif kind == 'skill':
            title = key[1].rsplit('/', 1)[-1]
        elif kind == 'calendar':
            title = values.get('event', {}).get('summary')
        elif kind == 'preference':
            value = values.get('value')
            title = value.get('name') if isinstance(value, dict) else None
        detail = {
            'kind': kind,
            'title': title[:160] if title else None,
            'reference': key[1],
            'local_present': key in local_records,
            'peer_present': key in peer_records,
            'reason': 'rejected' if key in rejected else 'divergent',
        }
        if pin is not None and key in reviewable:
            detail['resolution'] = describe_choice(
                pin,
                key,
                local_records.get(key),
                peer_records.get(key),
                action=reviewable[key],
                project_names=project_names,
            )
        details.append(detail)
    return details


def _with_related_group_members(keys, groups):
    return keys.union(*(group for group in groups if group & keys))


def _records_waiting_for_files(check, owner, records, *, references=record_attachment_refs):
    available = {}
    waiting = set()
    for record in records:
        for identifier, ref in references(record).items():
            signature = (identifier, ref['checksum_sha256'], ref['size'], ref['mime'], ref['name'])
            if signature not in available:
                available[signature] = check(owner, ref)
            if not available[signature]:
                waiting.add(identity(record))
                break
    return waiting


def _current_gallery_files(db, owner, changes):
    files = {}
    for before, _ in changes:
        if before is None or before['kind'] != 'gallery' or not before['values']['is_active']:
            continue
        row = db.get(GalleryImage, before['id'])
        if row is not None and row.owner == owner and is_device_gallery_filename(row.filename):
            files[identity(before)] = row.filename
    return files


def _discard_retired_gallery(store, sessions, owner, files, rejected):
    with sessions.begin() as db:
        connection = db.connection()
        if connection.dialect.name != 'sqlite':
            return
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql('BEGIN IMMEDIATE')
        for key, filename in files.items():
            if key not in rejected:
                store.discard_retired(db, owner, filename)


def _owner_prefs(prefs, owner):
    # Old flat values have no provable owner; keep them on disk and local.
    if prefs is None or (prefs and '_users' not in prefs):
        return None
    return prefs.get('_users', {}).get(owner, {})


def _read_owner_prefs(path, owner):
    _, prefs = _preference_snapshot(path)
    return _owner_prefs(prefs, owner)


def _preference_snapshot(path):
    if path is not None:
        try:
            raw = read_preferences_bytes(path)
            return raw, json.loads(raw)
        except MemorySyncRecoveryError:
            pass  # Unreadable preferences should not prevent organizer sync.
    return None, None


def _stage_preferences(owner_prefs, changes):
    if owner_prefs is None:
        return None, {(after or before)['id'] for before, after in changes}
    return apply_preferences(owner_prefs, changes)


def _seed_model_setup(db, path, owner, sessions):
    """Copy endpoints set up before U6 into the synced, key-free setup once."""
    if pending_preference_sync(sessions):
        return  # Recovery replays the committed preferences first.
    raw, prefs = _preference_snapshot(path)
    owner_prefs = _owner_prefs(prefs, owner)
    if owner_prefs is None or raw is None:
        return
    if seed_model_setup(db, owner, owner_prefs):
        prefs.setdefault('_users', {})[owner] = owner_prefs
        atomic_write_json(path, prefs, indent=2)


def _stage_memories(db, owner, entries, changes, totals):
    incoming = [after for _, after in changes if after]
    rejected = memory_source_conflicts(db, owner, incoming)
    if rejected:
        involved = [record for change in changes for record in change if record is not None]
        rejected = linked_identities(involved, rejected)
    allowed = [(before, after) for before, after in changes if (after or before)['id'] not in rejected]
    updated, conflicts = apply_batch(entries, owner, allowed)
    rejected.update(conflicts)
    for before, after in allowed:
        if (after or before)['id'] not in rejected:
            outcome = 'added' if before is None else 'removed' if after is None else 'updated'
            totals[outcome] += 1
    return updated, rejected


def _complete_memory_write(sessions, manager):
    try:
        if not finish_memory_sync(sessions, manager):
            raise MemorySyncRecoveryError('Committed memory intent is missing')
    except MemorySyncRecoveryError:
        manager.suspend_writes()
        gate.require_restart()
        raise
