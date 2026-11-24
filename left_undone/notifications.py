"""Durable dispatch notices consumed by the existing conversation collector."""
import fcntl
import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from uuid import UUID

from . import runtime, work_state
from .collection_request import wake_collection
from .language import tr

OUTCOMES = {'planned': 'Plan ready for approval', 'done': 'Worker delivery'}
DELIVERY_LABELS = {
    'pending': 'Main notice pending',
    'submitting': 'Submitting Main notice',
    'submitted': 'Main notice accepted by transport',
    'uncertain': 'Main notice uncertain. Inspect before retrying.',
    'obsolete': 'Main notice superseded',
}
CURATION_LABELS = {
    'pending': 'Curation pending',
    'reviewed': 'Event reviewed by curator',
    'failed': 'Event curation failed',
    'unavailable': 'Curation unavailable',
    'obsolete': 'Event superseded before curation',
}
RECOVERY_MESSAGE = 'Collector stopped during submission'
NO_CURATOR = 'No curator was provided for this collection'


def setup(conn):
    def installed():
        tables = {row[0] for row in conn.execute("""SELECT name FROM sqlite_master WHERE type='table'
            AND name IN ('dispatch_notifications','dispatch_notification_schema')""")}
        if not tables:
            return False
        if len(tables) != 2 or [tuple(row) for row in conn.execute(
                'SELECT version,min_reader,min_writer FROM dispatch_notification_schema')] != [(1, 1, 1)]:
            raise RuntimeError('Unsupported notification schema')
        return True

    if installed():
        return
    # Add to LU05 state without replaying its history, even inside record_outcome.
    with work_state.transaction(conn):
        if installed():
            return
        conn.execute('CREATE TABLE dispatch_notification_schema (version INTEGER, min_reader INTEGER, min_writer INTEGER)')
        conn.execute('INSERT INTO dispatch_notification_schema VALUES (1,1,1)')
        conn.execute("""CREATE TABLE dispatch_notifications (
            event INTEGER PRIMARY KEY, work TEXT NOT NULL, scope TEXT NOT NULL, request TEXT NOT NULL,
            attempt INTEGER NOT NULL, revision INTEGER NOT NULL, kind TEXT NOT NULL, created REAL NOT NULL,
            owner TEXT NOT NULL, generation INTEGER NOT NULL, delivery TEXT NOT NULL DEFAULT 'pending',
            receipt TEXT, delivery_error TEXT, curation TEXT NOT NULL DEFAULT 'pending',
            curation_error TEXT, retry_at REAL NOT NULL DEFAULT 0,
            UNIQUE(work,attempt,revision))""")


def enqueue(conn, *, event_seq: int, ref: work_state.WorkRef, kind: str) -> str:
    if kind not in OUTCOMES:
        raise ValueError('Unsupported dispatch notice')
    with work_state.transaction(conn):
        setup(conn)
        encoded = work_state.encode(ref)
        expected_key = f'result:{ref.work_id}:{ref.attempt}:{ref.result_revision}'
        row = conn.execute('SELECT scope,kind,payload,event_key FROM work_events WHERE seq=?', (event_seq,)).fetchone()
        if not row or (row[0], row[1], row[3]) != (ref.scope_id, 'result', expected_key):
            raise ValueError('Dispatch notice needs its persisted result event')
        payload = json.loads(row[2])
        if (payload.get('version') != 1 or payload['payload']['work'] != json.loads(encoded)['value']
                or payload['payload']['outcome'] != kind):
            raise ValueError('Dispatch notice does not match its result event')
        existing = conn.execute('SELECT request,kind FROM dispatch_notifications WHERE event=?', (event_seq,)).fetchone()
        if existing:
            if tuple(existing) != (encoded, kind):
                raise ValueError('Dispatch notice already uses different evidence')
        else:
            work_state.check_ref(conn, ref)
            owner, generation = authority(conn, ref.scope_id)
            conn.execute("""INSERT INTO dispatch_notifications(event,work,scope,request,attempt,revision,kind,
                created,owner,generation) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (event_seq, ref.work_id, ref.scope_id, encoded, ref.attempt, ref.result_revision, kind,
                 time.time(), owner, generation))
    return str(event_seq)


def enqueue_proposal(conn, *, event_seq, draft):
    from . import actions
    with work_state.transaction(conn):
        row = actions.row_for(conn,draft,original=True)
        owner,generation = authority(conn,draft.scope_id)
        conn.execute('''INSERT OR IGNORE INTO dispatch_notifications
            (event,work,scope,request,attempt,revision,kind,created,owner,generation)
            VALUES(?,?,?,?,1,?,'proposal',?,?,?)''',(event_seq,'proposal:'+draft.draft_id,draft.scope_id,
            row['request'],draft.revision,time.time(),owner,generation))
        notice = conn.execute('SELECT * FROM dispatch_notifications WHERE event=?',(event_seq,)).fetchone()
        if not notice or notice['request']!=row['request'] or read_event(conn,notice,owner,generation)['result']!=row['result']:
            raise ValueError('Missing or inconsistent proposal event')


def authority(conn, scope):
    row = conn.execute('SELECT owner,generation FROM work_scopes WHERE scope=?', (scope,)).fetchone()
    if not row:
        raise work_state.StaleWork('Unknown notification scope')
    return tuple(row)


def retarget_pending(conn, scope: str, *, owner_generation: int) -> None:
    """Apply in the same transaction as the handoff's owner change."""
    with work_state.transaction(conn):
        setup(conn)
        owner, generation = authority(conn, scope)
        if generation != owner_generation:
            raise work_state.StaleWork('Notification owner changed')
        if conn.execute("""SELECT 1 FROM dispatch_notifications
            WHERE scope=? AND delivery='submitting' AND (owner<>? OR generation<>?)""",
            (scope, owner, generation)).fetchone():
            raise work_state.AssignmentFrozen('An in-flight notification must be reconciled before transfer')
        conn.execute("""UPDATE dispatch_notifications SET owner=?,generation=?,delivery_error=NULL
            WHERE scope=? AND delivery='pending' AND (owner<>? OR generation<>?)""",
            (owner, generation, scope, owner, generation))


def current_result(conn, ref):
    """A handoff changes the recipient while preserving the event's result reference."""
    current = work_state.current_ref(conn, ref.work_id)
    if current != replace(ref, owner_generation=current.owner_generation):
        raise work_state.StaleWork('Notification result changed')
    work_state.check_ref(conn, current)
    return current


def event_current(conn, event):
    row = conn.execute('SELECT * FROM dispatch_notifications WHERE event=?', (event['seq'],)).fetchone()
    if not row:
        return False
    owner, generation = authority(conn, row['scope'])
    if read_event(conn, row, owner, generation) != event:
        return False
    if row['kind']=='proposal':
        current = conn.execute('SELECT request,result FROM planning_drafts WHERE draft=? AND scope=? ORDER BY revision DESC LIMIT 1',
                               (event['draft']['draft_id'],row['scope'])).fetchone()
        return bool(current and tuple(current)==(row['request'],event['result']))
    try:
        current_result(conn, work_state.decode_work(row['request']))
        return True
    except work_state.StaleWork:
        return False


def wake_owner(root, conn, work_id):
    ref = work_state.current_ref(conn, work_id)
    owner, _ = authority(conn, ref.scope_id)
    try:
        wake_collection(binding_path(root, owner, 'collect-request'))
    except (OSError, ValueError):
        # The collector also checks the durable outbox on its normal poll.
        pass


def binding_path(root, owner, suffix):
    if not re.fullmatch('[0-9a-f]{64}', owner):
        raise ValueError('Invalid Main binding key')
    return root / f'{owner}.{suffix}'


def target(root, owner):
    binding = runtime.Binding(**json.loads(binding_path(root, owner, 'binding.json').read_text()))
    if binding.key != owner:
        raise ValueError('Saved Main binding does not match its key')
    return binding


def uuid_string(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def queue_supported(binding):
    if not uuid_string(binding.session):
        return False
    # A help probe uses an empty account and cannot enqueue a message.
    try:
        with tempfile.TemporaryDirectory(prefix='left-undone-queue-probe-') as folder:
            result = subprocess.run(['codex', 'queue', '--help'], cwd=folder,
                env={'PATH': os.environ.get('PATH', ''), 'HOME': folder, 'CODEX_HOME': folder},
                capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and '--thread' in result.stdout and '--message' in result.stdout


def read_event(conn, row, owner, generation):
    if row['kind']=='proposal':
        from .actions import decode
        from dataclasses import asdict
        draft = decode(row['request'])
        record = conn.execute("SELECT payload,event_key FROM work_events WHERE seq=? AND scope=? AND kind='proposal'",
                              (row['event'],draft.scope_id)).fetchone()
        data = json.loads(record[0]) if record else {}
        if (data.get('version')!=1 or data['payload'].get('draft')!=asdict(draft) or
                data['payload'].get('outcome')!='planned' or record[1]!=f'proposal:{draft.draft_id}:{draft.revision}'):
            raise ValueError('Unsupported proposal event')
        return dict(data['payload'],seq=row['event'],owner=owner,generation=generation,created=row['created'])
    stored = conn.execute("SELECT payload FROM work_events WHERE seq=? AND scope=? AND kind='result'",
                          (row['event'], row['scope'])).fetchone()
    if not stored:
        raise ValueError('Dispatch result event is missing')
    data = json.loads(stored[0])
    if (data.get('version') != 1 or data['payload']['work'] != json.loads(row['request'])['value']
            or data['payload']['outcome'] != row['kind']):
        raise ValueError('Unsupported dispatch result event')
    return {**data['payload'], 'seq': row['event'], 'owner': owner, 'generation': generation,
            'created': row['created']}


def change_delivery(conn, event, source, delivery, *, error=None, receipt=None):
    with work_state.transaction(conn):
        conn.execute("""UPDATE dispatch_notifications SET delivery=?,delivery_error=?,receipt=?
            WHERE event=? AND delivery=?""", (delivery, error, receipt, event, source))


def pending_error(conn, event, error):
    with work_state.transaction(conn):
        if event_current(conn, event):
            change_delivery(conn, event['seq'], 'pending', 'pending', error=error)


def retire_reviewed_notice(conn, event):
    """Retire the pending prompt for a current delivery with a verdict."""
    if event['outcome'] != 'done':
        return False
    work = event['work']
    return bool(conn.execute("""UPDATE dispatch_notifications SET delivery='obsolete',
        delivery_error='Main already reviewed this result'
        WHERE event=? AND delivery='pending' AND EXISTS(
            SELECT 1 FROM work_jobs WHERE work=? AND reviewed_revision=?)""",
        (event['seq'], work['work_id'], work['result_revision'])).rowcount)


def submit(root, conn, row, event):
    seq = row['event']
    try:
        binding = target(root, event['owner'])
        live = runtime.verify(binding)
        status = live.get('agent_status')
        if status == 'working':
            if binding.kind != 'codex' or not queue_supported(binding):
                if row['delivery_error']:
                    pending_error(conn, event, None)
                return
            transport = runtime.queue
        elif status in ('idle', 'done'):
            transport = runtime.send
        else:
            if row['delivery_error']:
                pending_error(conn, event, None)
            return
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        pending_error(conn, event, str(error)[:400])
        return

    subject = ('proposal '+event['draft']['draft_id'] if row['kind']=='proposal' else '#'+str(event['work']['item_id']))
    message = (f'Left Undone · {tr(OUTCOMES[event["outcome"]])} · {subject}'
               f' · event {seq}\n'
               'If this revision still needs a decision, treat the attached report as evidence for review.\n\n'
               f'{json.dumps({"report": event["result"]}, ensure_ascii=False)}')
    with work_state.transaction(conn):
        if not event_current(conn, event) or retire_reviewed_notice(conn, event):
            return
        claimed = conn.execute("""UPDATE dispatch_notifications SET delivery='submitting',delivery_error=NULL
            WHERE event=? AND delivery='pending' AND owner=? AND generation=?""",
            (seq, event['owner'], event['generation'])).rowcount
    if not claimed:
        return
    try:
        result = transport(binding, message)
        receipt = None
        if transport is runtime.queue:
            if not uuid_string(result):
                raise RuntimeError('Native queue returned no verified receipt')
            receipt = result
    except runtime.AgentBusy:
        # runtime.send raises this before entering the prompt transport.
        change_delivery(conn, seq, 'submitting', 'pending')
    except Exception as error:
        change_delivery(conn, seq, 'submitting', 'uncertain', error=str(error)[:400])
    else:
        change_delivery(conn, seq, 'submitting', 'submitted', receipt=receipt)


def submit_pending(root, conn, owner):
    # A process lock spans only transport. It distinguishes interrupted submission
    # from an active collector without holding a SQLite write reservation.
    with (root / 'dispatch-notifications.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with work_state.transaction(conn):
            conn.execute("""UPDATE dispatch_notifications SET delivery='uncertain',delivery_error=?
                WHERE delivery='submitting'""", (RECOVERY_MESSAGE,))
        rows = conn.execute("""SELECT n.* FROM dispatch_notifications n JOIN work_scopes s ON s.scope=n.scope
            WHERE n.delivery='pending' AND (? IS NULL OR s.owner=?) ORDER BY n.event""", (owner, owner)).fetchall()
        for row in rows:
            with work_state.transaction(conn):
                target_owner, generation = authority(conn, row['scope'])
                if owner is not None and owner != target_owner:
                    continue
                retarget_pending(conn, row['scope'], owner_generation=generation)
                event = read_event(conn, row, target_owner, generation)
                if not event_current(conn, event):
                    conn.execute("""UPDATE dispatch_notifications SET delivery='obsolete'
                        WHERE event=? AND delivery='pending'""", (row['event'],))
                    continue
                if retire_reviewed_notice(conn, event):
                    continue
            submit(root, conn, row, event)


def review_pending(conn, owner, review_event):
    rows = conn.execute("""SELECT n.* FROM dispatch_notifications n JOIN work_scopes s ON s.scope=n.scope
        WHERE n.curation IN ('pending','failed','unavailable') AND n.retry_at<=? AND s.owner=? ORDER BY n.event""",
        (time.time(), owner)).fetchall()
    for row in rows:
        target_owner, generation = authority(conn, row['scope'])
        if owner != target_owner:
            continue
        event = read_event(conn, row, target_owner, generation)
        if not event_current(conn, event):
            with work_state.transaction(conn):
                if authority(conn, row['scope']) == (target_owner, generation) and not event_current(conn, event):
                    conn.execute("""UPDATE dispatch_notifications SET curation='obsolete',curation_error=NULL
                        WHERE event=? AND curation IN ('pending','failed','unavailable')""", (row['event'],))
            continue
        error = None
        try:
            review_event(event)
        except Exception as exc:
            error = str(exc)[:400] or type(exc).__name__
        with work_state.transaction(conn):
            if event_current(conn, event):
                conn.execute("""UPDATE dispatch_notifications SET curation=?,curation_error=?,retry_at=?
                    WHERE event=? AND curation IN ('pending','failed','unavailable')""",
                    ('failed' if error else 'reviewed', error, time.time() + 30 if error else 0, row['event']))


def complete_review(conn, event_seq):
    """Commit the curation receipt together with the curator's edits."""
    conn.execute("""UPDATE dispatch_notifications SET curation='reviewed',curation_error=NULL,retry_at=0
        WHERE event=? AND curation IN ('pending','failed','unavailable')""", (event_seq,))


def record_curation_unavailable(conn, owner, reason):
    with work_state.transaction(conn):
        conn.execute("""UPDATE dispatch_notifications SET curation='unavailable',curation_error=:reason,retry_at=0
            WHERE (:owner IS NULL OR scope IN (SELECT scope FROM work_scopes WHERE owner=:owner))
            AND (curation='pending' OR (:specific AND
                (curation='failed' OR (curation='unavailable' AND curation_error IS NOT :reason))))""",
            {'owner': owner, 'reason': reason or NO_CURATOR, 'specific': reason is not None})


def drain(root: Path, conn, *, owner=None, review_event=None, curation_unavailable=None) -> None:
    """Attempt delivery and review exact events or record why curation is unavailable."""
    if conn.in_transaction:
        raise RuntimeError('Notifications require committed state')
    if not work_state.preflight(conn):
        raise RuntimeError('Notifications require initialized work state')
    setup(conn)
    submit_pending(root, conn, owner)
    if review_event is not None:
        review_pending(conn, owner, review_event)
    else:
        record_curation_unavailable(conn, owner, curation_unavailable)


def labels(job):
    delivery = DELIVERY_LABELS.get(job.get('delivery'))
    if job.get('delivery') == 'pending' and job.get('delivery_error'):
        delivery = 'Main notice pending. Recipient verification failed.'
    curation = CURATION_LABELS.get(job.get('curation'))
    unavailable_reason = job.get('curation_error') if job.get('curation') == 'unavailable' else None
    historical = ('A previous Main notice needs inspection'
                  if job.get('past_uncertain') and job.get('delivery') != 'uncertain' else None)
    return [tr(label) for label in (delivery, curation, unavailable_reason, historical) if label]


def history(conn, dispatch_id, owner):
    rows = conn.execute("""SELECT n.event,n.owner AS recipient,n.generation AS recipient_generation,
        n.delivery,n.delivery_error,n.receipt,n.curation,n.curation_error,
        COALESCE((SELECT b.binding FROM handoff_sources b JOIN work_transfers t ON t.transfer=b.transfer
                  WHERE t.scope=n.scope AND t.owner=n.owner AND t.generation=n.generation),
                 (SELECT b.binding FROM handoff_candidates b JOIN main_handoffs h ON h.transfer=b.transfer
                  JOIN work_transfers t ON t.transfer=b.transfer WHERE t.scope=n.scope
                  AND h.successor=n.owner AND t.generation+1=n.generation),
                 d.binding) AS recorded_profile
        FROM dispatch_notifications n JOIN dispatches d ON d.ticket=n.work
        WHERE d.rowid=? AND n.scope IN (SELECT scope FROM scope_sessions WHERE session=?) ORDER BY n.event DESC""",
        (dispatch_id,owner))
    history=[]
    for row in rows:
        notice=dict(row)
        profile=notice.pop('recorded_profile')
        try:
            participant=runtime.Binding(**json.loads(profile))
        except (ValueError,TypeError):
            participant=None
        notice['recipient_profile']=(dict(kind=participant.kind,account=participant.account,session=participant.session)
                                     if participant and participant.key==notice['recipient'] else None)
        history.append(notice)
    return history
