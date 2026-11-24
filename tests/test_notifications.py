import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from left_undone import dispatch, notifications, runtime, work_state
from left_undone.core import Store
from left_undone.curation import Curator
from left_undone.projects import ProjectStore
from test_dispatch import DispatchFixture


class NotificationTests(DispatchFixture):
    def setUp(self):
        super().setUp()
        self.bind(self.parent)

    def bind(self, binding):
        (self.root / (binding.key + '.binding.json')).write_text(json.dumps(asdict(binding)))

    def report(self, text='Checked README'):
        self.start_worker()
        return dispatch.report(self.conn, self.job['receipt'], 'done', text)

    def plan(self, *, invalidated=False):
        with self.conn:
            self.conn.execute("UPDATE dispatches SET state='stopped'")
        with patch.object(dispatch, 'send'):
            dispatch.request(self.store, self.parent, self.root, plan=True)
        job = self.conn.execute('SELECT * FROM dispatches WHERE plan=1').fetchone()
        job = self.approve_native_plan(job)

        def planner(kind, job, env, status, *, on_child):
            with subprocess.Popen([sys.executable, '-c', 'input(); print("Inspect README in two steps")'],
                                  env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
                on_child(child)
                if invalidated:
                    with self.conn:
                        self.conn.execute("UPDATE items SET text='Revised task'")
                return child.communicate('go')[0].strip()

        pane = dict(workspace_id='w1', tab_id='tab', pane_id='pane', terminal_id='term2')
        live = {'pane': pane, 'process_info': {'foreground_processes': [{'pid': os.getpid()}]}}
        with patch.object(dispatch, 'herdr', return_value=live), patch.object(Path, 'cwd', return_value=self.root), \
                patch.dict(os.environ, HERDR_PANE_ID='pane'), patch.object(dispatch.dispatch_plan, 'run', planner), \
                patch('builtins.print'):
            dispatch.worker(self.conn, self.root, job['receipt'])
        return job

    def row(self, owner=None):
        return dict(dispatch.records(self.conn, owner or self.parent.key, latest=True)[0])

    def assert_pending(self, owner=None):
        notification = self.row(owner)
        self.assertEqual(notification.get('delivery'), 'pending')
        return notification

    def drain(self, **kwargs):
        notifications.drain(self.root, self.conn, **kwargs)

    def transfer(self, successor):
        self.bind(successor)
        with self.conn:
            self.conn.execute('UPDATE work_scopes SET owner=?,generation=generation+1', (successor.key,))

    def test_ready_plan_and_worker_delivery_notify_once(self):
        self.plan()
        self.assert_pending()
        self.assertTrue((self.root / (self.parent.key + '.collect-request')).exists())
        sent = []

        def transport(binding, text):
            with closing(ProjectStore(self.root / 'state.db', binding.key, self.root)) as other:
                self.assertEqual(dict(dispatch.records(other.conn, binding.key, latest=True)[0])['delivery'], 'submitting')
                self.assertEqual(other.items()[0]['status'], 'open')
            sent.append((binding, text))
            return {}

        with patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}), \
                patch.object(runtime, 'send', side_effect=transport):
            self.drain()
            self.drain()
            with patch.object(dispatch, 'send'):
                dispatch.request(self.store, self.parent, self.root)
            job = self.conn.execute("SELECT * FROM dispatches WHERE state='review'").fetchone()
            self.start_worker(job)
            args = ['--state', str(self.root), '--ticket', job['receipt'], '--outcome', 'done']
            request = self.root / (self.parent.key + '.collect-request')
            request.unlink()
            for _ in range(2):
                with patch('sys.stdin', StringIO('Checked README')), patch('builtins.print'):
                    dispatch.main('dispatch-report', args)
            self.assertTrue(request.exists())
            self.assert_pending()
            self.drain()
            self.drain()
        self.assertEqual([binding for binding, _ in sent], [self.parent, self.parent])
        self.assertIn('Inspect README in two steps', sent[0][1])
        self.assertIn('Checked README', sent[1][1])
        self.assertEqual(self.row()['delivery'], 'submitted')

    def test_busy_codex_and_claude_keep_current_turn(self):
        self.report()
        self.assert_pending()
        successor = replace(self.parent, kind='claude', session='claude-main')
        self.transfer(successor)

        with patch.object(runtime, 'verify', return_value={'agent_status': 'working'}), \
                patch.object(notifications, 'queue_supported', return_value=True), \
                patch.object(runtime, 'send') as send, patch.object(runtime, 'queue') as queue:
            self.drain()
            send.assert_not_called()
            queue.assert_not_called()
            self.assert_pending(successor.key)
            self.transfer(self.parent)
            queue.return_value = '00000000-0000-4000-8000-000000000002'
            self.drain()
            self.drain()
            send.assert_not_called()
            queue.assert_called_once()
            self.assertEqual(queue.call_args.args[0], self.parent)
        self.assertEqual(self.row()['delivery'], 'submitted')

    def test_uncertain_submission_is_not_resent_after_restart(self):
        self.report()
        self.assert_pending()
        with patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}), \
                patch.object(runtime, 'send', side_effect=KeyboardInterrupt) as send:
            with self.assertRaises(KeyboardInterrupt):
                self.drain()
            self.assertEqual(self.row()['delivery'], 'submitting')
            successor = replace(self.parent, session='successor')
            self.transfer(successor)
            with closing(ProjectStore(self.root / 'state.db', successor.key, self.root)) as reopened:
                notifications.drain(self.root, reopened.conn)
                notifications.drain(self.root, reopened.conn)
            self.assertEqual(send.call_count, 1)
        self.assertEqual(self.row(successor.key)['delivery'], 'uncertain')

    def test_curator_failure_does_not_hide_result(self):
        self.report()
        self.assert_pending()
        view = ProjectStore(self.root / 'state.db', self.parent.key, self.root)
        self.addCleanup(view.close)
        attempts = []

        def analyze(context):
            self.assertFalse(view.conn.in_transaction)
            attempts.append(context['reply'])
            if len(attempts) == 1:
                raise RuntimeError('fixture model offline')
            return dict(complete=True, add=[], update=[], duplicate=[], conflicts=[],
                        done=[{'id': self.job['item'], 'evidence': 'Checked README'}])

        curator = Curator(view, analyze)
        with patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}), \
                patch.object(runtime, 'send', return_value={}), patch('time.time', return_value=10**10) as clock:
            self.drain(owner=self.parent.key, review_event=curator.review_event)
            row = self.row()
            self.assertEqual(row['summary'], 'Checked README')
            self.assertEqual(row['delivery'], 'submitted')
            self.assertEqual(row['curation'], 'failed')
            clock.return_value += 31
            self.drain(owner=self.parent.key, review_event=curator.review_event)
            self.drain(owner=self.parent.key, review_event=curator.review_event)
        self.assertEqual(attempts, ['Checked README', 'Checked README'])
        self.assertEqual(self.row()['curation'], 'reviewed')
        self.assertEqual(self.store.items()[0]['status'], 'open')

    def test_old_owner_notification_is_retargeted_before_submission(self):
        self.report()
        self.assert_pending()
        successor = replace(self.parent, session='successor', pane='w1:p2', terminal='term2', pid=2)
        ref = work_state.current_ref(self.conn, self.job['ticket'])
        self.transfer(successor)
        notifications.retarget_pending(self.conn, ref.scope_id, owner_generation=2)
        self.assertEqual(self.row()['summary'], 'Checked README')
        self.assertIsNone(self.row()['delivery'])
        with patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}), \
                patch.object(runtime, 'send', return_value={}) as send:
            self.drain(owner=self.parent.key)
            send.assert_not_called()
            self.drain(owner=successor.key)
            self.drain(owner=successor.key)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0], successor)

    def test_invalidated_plan_stays_historical_and_is_not_ready_notice(self):
        plan = self.plan()
        self.assert_pending()
        with self.conn:
            self.conn.execute("UPDATE items SET text='Revised task'")
            self.conn.execute("UPDATE items SET text='Inspect README'")
        with patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}), \
                patch.object(runtime, 'send') as send:
            self.drain()
            send.assert_not_called()
        rows = [dict(row) for row in dispatch.records(self.conn, self.parent.key)]
        historical = next(row for row in rows if row['state'] == 'historical_plan')
        self.assertEqual(historical['summary'], 'Inspect README in two steps')
        self.assertEqual(self.conn.execute('SELECT result FROM work_results WHERE work=?', (plan['ticket'],)).fetchone()[0],
                         'Inspect README in two steps')
        with patch.object(dispatch, 'send') as send:
            dispatch.request(self.store, self.parent, self.root)
            self.assertNotIn('Inspect README in two steps', send.call_args.args[1])

    def test_public_result_atomically_publishes_one_notice(self):
        ref = self.start_worker()
        result = work_state.record_result(self.conn, ref, 'Checked API', actor=self.worker_binding.key)
        self.assert_pending()
        event, = self.conn.execute("SELECT seq FROM work_events WHERE kind='result'").fetchone()
        self.assertEqual(notifications.enqueue(self.conn, event_seq=event, ref=result.work, kind='done'), str(event))
        self.assertEqual(self.conn.execute('SELECT event FROM dispatch_notifications').fetchall()[0][0], event)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM dispatch_notifications').fetchone()[0], 1)

    def test_public_result_rolls_back_when_outbox_insert_fails(self):
        ref = self.start_worker()
        dispatch.setup(self.conn)
        if self.conn.execute("SELECT 1 FROM sqlite_master WHERE name='dispatch_notifications'").fetchone():
            self.conn.execute("""CREATE TRIGGER test_reject_notice BEFORE INSERT ON dispatch_notifications
                BEGIN SELECT RAISE(ABORT, 'fixture outbox unavailable'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'fixture outbox unavailable'):
            work_state.record_result(self.conn, ref, 'Checked API', actor=self.worker_binding.key)
        self.assertEqual(work_state.current_ref(self.conn, ref.work_id), ref)
        self.assertEqual(self.row()['state'], 'running')
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM work_events WHERE kind='result'").fetchone()[0], 0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM work_results').fetchone()[0], 0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM dispatch_notifications').fetchone()[0], 0)

    def test_unsupported_busy_codex_waits_and_unconfirmed_queue_requires_inspection(self):
        self.report()
        with patch.object(runtime, 'verify', return_value={'agent_status': 'working'}), \
                patch.object(notifications, 'queue_supported', return_value=False) as supported, \
                patch.object(runtime, 'send') as send, patch.object(runtime, 'queue', return_value=None) as queue:
            self.drain()
            self.assert_pending()
            queue.assert_not_called()
            supported.return_value = True
            self.drain()
            self.drain()
            queue.assert_called_once()
            send.assert_not_called()
        self.assertEqual(self.row()['delivery'], 'uncertain')

    def test_owner_change_during_verification_discards_old_recipient(self):
        self.report()
        next_main = replace(self.parent, session='next-main')
        self.bind(next_main)
        ref = work_state.current_ref(self.conn, self.job['ticket'])

        def verify(binding):
            if binding == self.parent:
                with closing(ProjectStore(self.root / 'state.db', next_main.key, self.root)) as successor:
                    with work_state.transaction(successor.conn):
                        successor.conn.execute('UPDATE work_scopes SET owner=?,generation=2', (next_main.key,))
                        notifications.retarget_pending(successor.conn, ref.scope_id, owner_generation=2)
            return {'agent_status': 'idle'}

        with patch.object(runtime, 'verify', side_effect=verify), patch.object(runtime, 'send') as send:
            self.drain(owner=self.parent.key)
            send.assert_not_called()
            self.drain(owner=next_main.key)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0], next_main)

    def test_in_flight_submission_freezes_atomic_retarget_until_settled(self):
        self.report()
        successor = replace(self.parent, session='successor')
        ref = work_state.current_ref(self.conn, self.job['ticket'])
        self.bind(successor)

        def submit(binding, _):
            with closing(ProjectStore(self.root / 'state.db', successor.key, self.root)) as other:
                with self.assertRaises(work_state.AssignmentFrozen), work_state.transaction(other.conn):
                    other.conn.execute('UPDATE work_scopes SET owner=?,generation=2', (successor.key,))
                    notifications.retarget_pending(other.conn, ref.scope_id, owner_generation=2)
                self.assertEqual(work_state.current_ref(other.conn, ref.work_id), ref)
            return {}

        with patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}), \
                patch.object(runtime, 'send', side_effect=submit) as send:
            self.drain()
            self.transfer(successor)
            notifications.retarget_pending(self.conn, ref.scope_id, owner_generation=2)
            self.drain()
            send.assert_called_once()
        self.assertEqual(self.row(successor.key)['delivery'], 'submitted')

    def test_wrong_saved_account_stays_pending_until_binding_is_restored(self):
        self.report()
        mismatched = replace(self.parent, account=str(self.root / 'different-account'))
        (self.root / (self.parent.key + '.binding.json')).write_text(json.dumps(asdict(mismatched)))
        with patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}) as verify, \
                patch.object(runtime, 'send', return_value={}) as send:
            self.drain()
            self.assertIn('binding does not match', self.assert_pending()['delivery_error'])
            send.assert_not_called()
            verify.assert_not_called()
            self.bind(self.parent)
            self.drain()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0], self.parent)

    def test_claude_pending_notice_submits_when_same_conversation_becomes_idle(self):
        self.report()
        successor = replace(self.parent, kind='claude', session='claude-main')
        self.transfer(successor)
        with patch.object(runtime, 'verify', return_value={'agent_status': 'working'}) as verify, \
                patch.object(runtime, 'send', return_value={}) as send, patch.object(runtime, 'queue') as queue:
            self.drain()
            self.assert_pending(successor.key)
            send.assert_not_called()
            verify.return_value = {'agent_status': 'idle'}
            self.drain()
            self.drain()
            queue.assert_not_called()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0], successor)
        self.assertEqual(self.row(successor.key)['delivery'], 'submitted')

    def test_unknown_outbox_schema_blocks_transport(self):
        self.report()
        with self.conn:
            if self.conn.execute("SELECT 1 FROM sqlite_master WHERE name='dispatch_notification_schema'").fetchone():
                self.conn.execute('UPDATE dispatch_notification_schema SET version=2')
        with patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}), patch.object(runtime, 'send') as send:
            with self.assertRaisesRegex(RuntimeError, 'Unsupported notification schema'):
                self.drain()
            send.assert_not_called()

    def test_curator_requires_payload_from_the_persisted_event(self):
        self.report()
        view = ProjectStore(self.root / 'state.db', self.parent.key, self.root)
        self.addCleanup(view.close)
        payload = json.loads(self.conn.execute("SELECT payload FROM work_events WHERE kind='result'").fetchone()[0])
        seq, created = self.conn.execute('SELECT event,created FROM dispatch_notifications').fetchone()
        changed = {**payload['payload'], 'seq': seq, 'created': created, 'owner': self.parent.key, 'generation': 1,
                   'result': 'Invented result'}
        analyzed = []

        def analyze(context):
            analyzed.append(context['reply'])
            return dict(complete=True, add=[], update=[], duplicate=[], conflicts=[], done=[])

        curator = Curator(view, analyze)
        with self.assertRaisesRegex(RuntimeError, 'Dispatch result changed'):
            curator.review_event(changed)
        self.assertEqual(analyzed, [])

    def test_committed_curation_is_not_repeated_if_owner_changes_before_return(self):
        self.report()
        next_main = replace(self.parent, session='successor')
        analyzed = []

        def analyze(context):
            analyzed.append(context['reply'])
            return dict(complete=True, add=[], update=[], duplicate=[], conflicts=[], done=[])

        with closing(ProjectStore(self.root / 'state.db', self.parent.key, self.root)) as original, \
                closing(ProjectStore(self.root / 'state.db', next_main.key, self.root)) as successor:
            curator = Curator(original, analyze)
            new_curator = Curator(successor, analyze)

            def review_and_transfer(event):
                curator.review_event(event)
                self.transfer(next_main)

            with patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}), \
                    patch.object(runtime, 'send', return_value={}):
                self.drain(owner=self.parent.key, review_event=review_and_transfer)
                self.drain(owner=next_main.key, review_event=new_curator.review_event)
        self.assertEqual(analyzed, ['Checked README'])
        self.assertEqual(self.row(next_main.key)['curation'], 'reviewed')

    def verdict(self, conn, accepted):
        ref = work_state.current_ref(conn, self.job['ticket'])
        work_state.verdict(conn, work_state.ResultRef(ref, ref.result_revision), main=self.parent.key,
                           accepted=accepted, reason='Checked coverage')

    def test_accepted_revision_retires_pending_notice_but_is_curated(self):
        self.report()
        self.verdict(self.conn, (self.job['item'],))
        reviewed = []

        def analyze(context):
            reviewed.append(context['reply'])
            return dict(complete=True, add=[], update=[], duplicate=[], conflicts=[], done=[])

        with closing(ProjectStore(self.root / 'state.db', self.parent.key, self.root)) as view, \
                patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}), \
                patch.object(runtime, 'send') as send:
            curator = Curator(view, analyze)
            self.drain(owner=self.parent.key, review_event=curator.review_event)
            self.drain(owner=self.parent.key, review_event=curator.review_event)
            send.assert_not_called()
            self.assertEqual(view.history_items()[0]['closure_evidence'], 'Checked coverage')
        row = self.row()
        self.assertEqual((row['state'], row['delivery'], row['curation']), ('accepted', 'obsolete', 'reviewed'))
        self.assertEqual(row['summary'], 'Checked README')
        self.assertEqual(reviewed, ['Checked README'])

    def test_negative_verdict_retires_only_its_revision(self):
        self.report()
        self.verdict(self.conn, ())
        with patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}), \
                patch.object(runtime, 'send') as send:
            self.drain()
            send.assert_not_called()
            self.assertEqual(self.row()['delivery'], 'obsolete')
            self.assertEqual(self.store.items()[0]['status'], 'open')
            dispatch.report(self.conn, self.job['receipt'], 'done', 'Corrected evidence', previous_result=1)
            self.drain()
            self.drain()
            send.assert_called_once()
            self.assertIn('Corrected evidence', send.call_args.args[1])
        self.assertEqual(self.row()['delivery'], 'submitted')

    def test_partial_verdict_during_verification_retires_notice_before_reservation(self):
        with self.conn:
            self.conn.execute("UPDATE dispatches SET state='stopped'")
        self.store.add('task', 'Second objective')
        second = next(item['id'] for item in self.store.items() if item['text'] == 'Second objective')
        self.store.toggle(second)
        with patch.object(dispatch, 'send'):
            dispatch.request(self.store, self.parent, self.root, together=True)
        self.job = self.conn.execute("SELECT * FROM dispatches WHERE state='review'").fetchone()
        self.report()
        pending = self.assert_pending()

        def verify(binding):
            with closing(Store(self.root / 'state.db', self.parent.key)) as other:
                self.verdict(other.conn, (second,))
            return {'agent_status': 'idle'}

        with patch.object(runtime, 'verify', side_effect=verify) as verified, patch.object(runtime, 'send') as send:
            self.drain()
            verified.assert_called_once_with(self.parent)
            send.assert_not_called()
        row = self.row()
        self.assertEqual(row['delivery'], 'obsolete')
        self.assertEqual(row['event'], pending['event'])
        self.assertEqual([item['text'] for item in self.store.items()], ['Inspect README'])

    def test_verdict_after_reservation_does_not_make_notice_claim_decision_is_due(self):
        self.report()
        sent = []

        def send(binding, message):
            self.assertEqual(self.row()['delivery'], 'submitting')
            with closing(Store(self.root / 'state.db', self.parent.key)) as other:
                self.verdict(other.conn, (self.job['item'],))
            sent.append(message)
            return {}

        with patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}), \
                patch.object(runtime, 'send', side_effect=send):
            self.drain()
        self.assertEqual((self.row()['state'], self.row()['delivery']), ('accepted', 'submitted'))
        self.assertEqual(len(sent), 1)
        self.assertIn('Worker delivery', sent[0])
        self.assertIn('If this revision still needs a decision', sent[0])

    def test_absent_curator_is_reported_and_same_event_is_reviewed_when_available(self):
        self.report()
        seq = self.assert_pending()['event']
        reviewed = []
        with patch.object(runtime, 'verify', return_value={'agent_status': 'idle'}), \
                patch.object(runtime, 'send') as send:
            self.drain()
            row = self.row()
            self.assertEqual((row['summary'], row['curation']), ('Checked README', 'unavailable'))
            self.assertIn('Curation unavailable', ' '.join(notifications.labels(row)))
            self.assertEqual(row['curation_error'], 'No curator was provided for this collection')
            self.drain(owner=self.parent.key, review_event=reviewed.append)
            self.drain(owner=self.parent.key, review_event=reviewed.append)
            send.assert_called_once()
        self.assertEqual([(event['seq'], event['result']) for event in reviewed], [(seq, 'Checked README')])
        self.assertEqual((self.row()['curation'], self.row()['curation_error']), ('reviewed', None))

    def collector_history(self):
        history = self.root / 'main.jsonl'
        history.touch()
        self.parent = replace(self.parent, history=str(history))
        self.bind(self.parent)
        return history

    @contextmanager
    def collector_process(self):
        script = """
import json, sys
from pathlib import Path
from left_undone import app, runtime
root, binding_file = map(Path, sys.argv[1:])
binding = runtime.Binding(**json.loads(binding_file.read_text()))
def verify(binding):
    return {'agent_status': 'idle'}
def send(binding, message):
    (root / 'notice').write_text(message)
    return {}
class Analyzer:
    def __init__(self, binding, **kwargs):
        pass
    def request(self, context, *, output_schema):
        if context['reply']:
            (root / 'reviewed').write_text(context['reply'])
        return dict(complete=True, add=[], update=[], duplicate=[], conflicts=[])
app.verify = runtime.verify = verify
runtime.send = send
app.Analyzer = Analyzer
app.collect(binding, root)
"""
        binding_file = self.root / (self.parent.key + '.binding.json')
        status = self.root / (self.parent.key + '.status.json')
        status.unlink(missing_ok=True)
        child = subprocess.Popen([sys.executable, '-c', script, str(self.root), str(binding_file)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def wait_for(predicate):
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and child.poll() is None:
                if predicate():
                    return
                time.sleep(.02)
            self.fail('Collector did not wake for the result')

        try:
            yield status, wait_for
        finally:
            child.terminate()
            _, stderr = child.communicate(timeout=5)
            if stderr:
                self.fail(stderr.decode())

    def test_collector_wakes_for_exact_result_with_no_transcript_activity(self):
        history = self.collector_history()
        with closing(ProjectStore(self.root / 'state.db', self.parent.key, self.root)):
            pass
        self.start_worker()
        args = ['--state', str(self.root), '--ticket', self.job['receipt'], '--outcome', 'done']
        with self.collector_process() as (status, wait_for):
            wait_for(lambda: status.exists() and 'Curation up to date' in status.read_text())
            with patch('sys.stdin', StringIO('Delivery from durable event')), patch('builtins.print'):
                dispatch.main('dispatch-report', args)
            wait_for(lambda: self.row()['curation'] == 'reviewed')
            self.assertEqual((self.root / 'reviewed').read_text(), 'Delivery from durable event')
            self.assertIn('Delivery from durable event', (self.root / 'notice').read_text())
            self.assertEqual(history.read_text(), '')

    def test_collector_without_project_reports_cause_then_reviews_when_reopened_with_project(self):
        history = self.collector_history()
        self.report()
        seq = self.assert_pending()['event']
        self.verdict(self.conn, (self.job['item'],))
        with self.collector_process() as (status, wait_for):
            wait_for(lambda: status.exists() and 'Collection active' in status.read_text())
            row = self.row()
            self.assertEqual(row['curation'], 'unavailable')
            self.assertEqual(row['curation_error'], 'No project is associated with this conversation')
            self.assertIn('No project is associated with this conversation', ' '.join(notifications.labels(row)))
            self.assertEqual(row['summary'], 'Checked README')
            self.assertFalse((self.root / 'reviewed').exists())
        with closing(ProjectStore(self.root / 'state.db', self.parent.key, self.root)) as view:
            with self.collector_process() as (_, wait_for):
                wait_for(lambda: self.row()['curation'] == 'reviewed')
                self.assertEqual((self.root / 'reviewed').read_text(), 'Checked README')
                self.assertEqual(self.row()['event'], seq)
                self.assertEqual(self.row()['delivery'], 'obsolete')
                self.assertTrue(view.seen(f'dispatch-result:{seq}'))
                self.assertEqual(view.items(), [])
                self.assertEqual(view.history_items()[0]['closure_evidence'], 'Checked coverage')
                self.assertEqual(history.read_text(), '')
