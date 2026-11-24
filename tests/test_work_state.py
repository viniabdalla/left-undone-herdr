"""Behavior at the dispatch callback and the shared SQLite closure boundary."""
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from left_undone import exchange, manual_review, methods, work_state as ws
from left_undone.curation import Curator
from left_undone.organization import organize_items
from left_undone.projects import ProjectStore

from test_dispatch import DispatchFixture
from left_undone import dispatch


class WorkStateTests(DispatchFixture):
    def test_report_waits_for_main_verdict(self):
        self.start_worker()
        dispatch.report(self.conn, self.job['receipt'], 'done', 'Verified README command')
        item = self.conn.execute('SELECT status FROM items WHERE id=?', (self.job['item'],)).fetchone()
        self.assertEqual(item['status'], 'open')
        self.assertEqual(dispatch.records(self.conn, self.parent.key)[0]['state'], 'awaiting_review')
        self.assertIn('Awaiting Main review', dispatch.display_items(self.conn, self.store.items())[0]['text'])
        token = self.review_token(self.job)
        dispatch.save_verdict(self.conn, token, 'done', 'Reproduced the command from README')
        item = self.conn.execute('SELECT status FROM items WHERE id=?', (self.job['item'],)).fetchone()
        self.assertEqual(item['status'], 'done')

    def test_all_closure_routes_guard_current_objective(self):
        from left_undone.ui import confirm_done, DoneOffer
        item, = self.store.items()
        self.store.add('task', 'Ordinary', 'other')
        ordinary = self.store.items()[1]
        self.assertEqual(confirm_done(self.store, DoneOffer([item])), 0)
        self.store.done([item['id'], ordinary['id']])
        self.store.commit_line({'offset': 2}, [
            {'id':'snapshot', 'kind':'snapshot', 'tasks':[]},
            {'id':'update', 'kind':'upsert', 'tasks':[dict(source=item['source'], status='deleted')]},
            {'id':'audit', 'kind':'audit'}], {'audit': ([item], {'done':[1], 'add':[]})})
        with self.conn:
            self.conn.execute("UPDATE items SET status='done', dismissed=1")
        self.assertEqual([(r['text'], r['selected']) for r in self.store.items()], [('Inspect README', 1)])
        self.assertEqual(self.store.cursor(), {'offset':2})

    def test_late_result_and_verdict_are_stale(self):
        self.start_worker()
        dispatch.report(self.conn, self.job['receipt'], 'blocked', 'Waiting for evidence')
        ref = ws.current_ref(self.conn, self.job['ticket'])
        first = ws.record_result(self.conn, ref, 'README checked', actor=self.worker_binding.key)
        second = ws.record_result(self.conn, first.work, 'Corrected evidence', actor=self.worker_binding.key)
        for stale in (ref, replace(second.work, attempt=2), replace(second.work, contract_revision=7),
                      replace(second.work, owner_generation=2)):
            with self.assertRaises(ws.StaleWork):
                ws.record_result(self.conn, stale, 'Too late', actor=self.worker_binding.key)
        with self.assertRaises(ws.StaleWork):
            ws.verdict(self.conn, first, main=self.parent.key, accepted=(ref.item_id,), reason='Old evidence')
        with self.assertRaises(ValueError):
            ws.verdict(self.conn, second, main='other', accepted=(ref.item_id,), reason='Wrong reviewer')
        self.assertEqual(len(self.store.items()), 1)
        ws.verdict(self.conn, second, main=self.parent.key, accepted=(ref.item_id,), reason='Verified README')
        self.assertEqual(self.store.items(), [])

    def test_proposal_cited_as_delivery_keeps_managed_objective_open(self):
        from left_undone.turn_review import assess

        project = ProjectStore(self.root/'state.db', self.parent.key, self.root)
        self.addCleanup(project.close)
        project.add('task', 'Escrever a proposta de revisão do README', 'proposta')
        managed, ordinary = project.items()
        proposal = 'A proposta prevê revisar o README na próxima etapa.'
        delivered = 'Escrevi a proposta de revisão.'

        def classify(payload, *, output_schema):
            # Reproduce the false positive alongside a genuinely delivered ordinary task.
            return {
                str(managed['id']): [{'requirement': managed['text'], 'passage': 1}],
                str(ordinary['id']): [{'requirement': ordinary['text'], 'passage': 2}],
            }

        curator = Curator(project, lambda context: assess(classify, context))
        curator.review(proposal + '\n' + delivered, '', 'proposal-turn')

        self.assertEqual([row['id'] for row in project.items()], [managed['id']])
        closed, = project.history_items()
        self.assertEqual((closed['id'], closed['closure_evidence']), (ordinary['id'], delivered))
        self.assertEqual([row['item'] for row in curator.changes()], [ordinary['id']])

    def test_curation_review_exchange_and_consolidation_preserve_dispatched_item(self):
        from test_curation import decisions
        project = ProjectStore(self.root/'state.db', self.parent.key, self.root)
        self.addCleanup(project.close)
        project.import_md('- [ ] Inspect second objective')
        item = next(i for i in project.items() if i['origin'] == 'import')
        project.toggle(self.job['item'])
        project.toggle(item['id'])
        with patch.object(dispatch, 'send'):
            dispatch.request(project, self.parent, self.root)
        curator = Curator(project, lambda _: decisions(done=[{'id':item['id'], 'evidence':'Tests passed'}]))
        curator.review('Tests passed', '', 'completed')
        curator.analyze = lambda _: decisions(duplicate=[{'id':item['id'], 'keep':self.job['item']}])
        curator.review('Duplicate', '', 'merge')
        self.assertEqual(curator.changes(), [])

        reviewed = [dict(id=item['id'], state='done', source='turn:1', quote='Tests passed', task=item['text'])]
        with patch.object(manual_review,'verify'), patch.object(manual_review,'send') as send:
            report = manual_review.apply_review(project, self.parent, manual_review.targets(project), reviewed)
            self.assertEqual(report[0]['state'], 'open')
            send.assert_not_called()
        item = next(i for i in project.items() if i['origin'] == 'import')
        change = dict(expected=item, project=str(self.root), evidence='Checked', reason='Consolidated')
        with self.assertRaises(ValueError):
            organize_items(project, [change], 'consolidate')
        self.assertFalse(self.conn.execute('SELECT * FROM item_closures').fetchall())
        path, published = exchange.export_snapshot(project)
        path.write_text(path.read_text().replace('- [ ]', '- [x]'))
        self.assertEqual(exchange.import_selected(project, published), 0)
        self.assertEqual([i['id'] for i in project.items()], [self.job['item'], item['id']])

    def test_callback_requires_the_mapped_worker_even_for_a_duplicate(self):
        self.start_worker()
        receipt = self.job['receipt']
        with patch.object(dispatch, 'caller_lineage', return_value={}):
            with self.assertRaises(ValueError):
                dispatch.report(self.conn, receipt, 'done', 'Token alone')
        with patch.object(dispatch, 'verify', side_effect=ValueError('Wrong account')), self.assertRaises(ValueError):
            dispatch.report(self.conn, receipt, 'done', 'Wrong account')
        self.assertEqual(dispatch.report(self.conn, receipt, 'done', 'Evidence'), 1)
        self.lineage[self.worker_binding.pid] = 'reused-pid'
        with self.assertRaises(ValueError):
            dispatch.report(self.conn, receipt, 'done', 'Evidence')

    def test_result_revision_and_event_roll_back_together(self):
        self.start_worker()
        self.conn.execute("""CREATE TRIGGER fail_event BEFORE INSERT ON work_events
            BEGIN SELECT RAISE(ABORT,'journal failed'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError,'journal failed'):
            dispatch.report(self.conn, self.job['receipt'], 'done', 'README checked')
        self.assertEqual(dispatch.records(self.conn, self.parent.key)[0]['state'], 'running')
        self.assertIsNone(ws.current_ref(self.conn, self.job['ticket']).result_revision)
        self.conn.execute('DROP TRIGGER fail_event')
        for _ in range(2):
            dispatch.report(self.conn, self.job['receipt'], 'done', 'README checked')
        event, = self.conn.execute('SELECT kind,payload FROM work_events')
        self.assertEqual(event['kind'], 'result')
        self.assertEqual(json.loads(event['payload'])['payload']['work']['result_revision'], 1)

    def test_aba_contract_change_rejects_callback_and_allows_fresh_dispatch(self):
        self.start_worker()
        dispatch.report(self.conn, self.job['receipt'], 'done', 'README checked')
        token = self.review_token(self.job)
        with self.conn:
            for task in ('Different', self.job['task']):
                self.conn.execute('UPDATE items SET text=? WHERE id=?', (task,self.job['item']))
        with self.assertRaises(ValueError):
            dispatch.save_verdict(self.conn, token, 'done', 'Old evidence')
        with patch.object(dispatch,'send'):
            dispatch.request(self.store, self.parent, self.root)
        self.assertEqual(len(self.store.items()), 1)

    def test_native_wrapper_must_occupy_the_registered_terminal(self):
        with self.conn:
            self.conn.execute("UPDATE dispatches SET state='launch',plan=1,pane='pane',tab='tab',terminal='term2'")
        pane = dict(tab_id='tab', terminal_id='term2', workspace_id='w1')
        live = {'pane':pane, 'process_info':{'foreground_processes':[{'pid':-1}]}}
        with patch.dict(os.environ, {'HERDR_PANE_ID':'pane'}), patch.object(Path, 'cwd', return_value=self.root), \
                patch.object(dispatch,'herdr', return_value=live), patch.object(dispatch.dispatch_plan,'run') as plan:
            with self.assertRaises(ValueError):
                dispatch.worker(self.conn, self.root, self.job['receipt'])
            plan.assert_not_called()

    def test_corrected_result_invalidates_a_review_token_even_with_identical_summary(self):
        self.start_worker()
        dispatch.report(self.conn, self.job['receipt'], 'done', 'README checked')
        token = self.review_token(self.job)
        dispatch.report(self.conn, self.job['receipt'], 'done', 'README checked', previous_result=1)
        with self.assertRaises(ValueError):
            dispatch.save_verdict(self.conn, token, 'done', 'Old evidence')
        fresh = self.review_token(self.job)
        dispatch.save_verdict(self.conn, fresh, 'done', 'Reproduced README example')
        project = ProjectStore(self.root/'state.db', self.parent.key, self.root)
        self.addCleanup(project.close)
        history, = project.history_items()
        self.assertEqual(history['closure_evidence'], 'Reproduced README example')
        self.assertFalse(history['legacy_done'])

    def test_cli_callbacks_verdict_and_agents_projection(self):
        from left_undone.agents import monitor_lines
        self.start_worker()
        args = ['--state',str(self.root),'--ticket',self.job['receipt'],'--outcome','done']
        with patch('sys.stdin',io.StringIO('Validated expected output')), patch('sys.stdout',new_callable=io.StringIO) as output:
            dispatch.main('dispatch-report', args)
        self.assertEqual(output.getvalue().strip(), '1')
        job = dict(dispatch.records(self.conn, self.parent.key)[0], main=False, label='Worker')
        main = dict(main=True, tab='t',pane='p',label='Main')
        lines = monitor_lines([(main,'Idle',None),(job,'Closed',None)], 45)
        self.assertIn('Awaiting Main review', ' '.join(cell[1] for line in lines for cell in line))
        token = self.review_token(self.job)
        with patch('sys.stdin',io.StringIO('Observed expected output')):
            dispatch.main('dispatch-verdict', ['--state',str(self.root),'--ticket',token,'--outcome','done',
                                                '--accept',str(self.job['item'])])
        self.assertEqual(self.store.items(), [])

    def test_owner_change_invalidates_issued_review_and_new_request_by_outgoing_main(self):
        self.start_worker()
        dispatch.report(self.conn,self.job['receipt'],'done','Verified')
        token = self.review_token(self.job)
        with self.conn:
            self.conn.execute("UPDATE work_scopes SET owner='successor',generation=generation+1")
        with self.assertRaises(ws.StaleWork):
            dispatch.save_verdict(self.conn, token, 'done', 'Old owner')
        with self.assertRaises(ValueError):
            self.review_token(self.job)
        self.assertEqual(len(self.store.items()), 1)

    def test_update_or_replace_cannot_evict_a_guarded_objective(self):
        self.store.add('task', 'Ordinary', 'other')
        with self.conn:
            self.conn.execute("UPDATE OR REPLACE items SET source=(SELECT source FROM items WHERE id=?) "
                              "WHERE source='other'", (self.job['item'],))
        self.assertEqual(len(self.store.items()), 2)

    def test_completed_native_update_with_new_subject_invalidates_old_contract(self):
        self.start_worker()
        dispatch.report(self.conn,self.job['receipt'],'done','Verified old request')
        token = self.review_token(self.job)
        original, = self.store.items()
        change = dict(source=original['source'], text='Check the new command', status='completed')
        self.store.commit_line({'offset':3}, [dict(id='renamed', kind='upsert', tasks=[change])], {})
        updated, = self.store.items()
        self.assertEqual(updated['text'], 'Check the new command')
        with self.assertRaises(ValueError):
            dispatch.save_verdict(self.conn, token, 'done', 'Evidence concerns old request')

    def test_sql_replace_cannot_bypass_the_closure_barrier(self):
        with self.conn:
            self.conn.execute("""INSERT OR REPLACE INTO items(id,session,origin,source,text,status)
                SELECT id,session,origin,source,text,'done' FROM items""")
        self.assertEqual(len(self.store.items()), 1)

def remove_orchestration_layout(conn):
    for action in ('insert','update','delete'):
        conn.execute(f'DROP TRIGGER observe_dispatch_item_{action}')
    for table in ('dispatch_requests','graph_dispatch_members','dispatch_item_versions'):
        conn.execute(f'DROP TABLE {table}')


def activate_disposable_copy(path):
    launcher = path.parent/'fixture-legacy-entrypoint'
    launcher.touch(exist_ok=False)
    with ws.observe_rollout(path,[launcher]) as proof:
        launcher.unlink()
        with closing(sqlite3.connect(path)) as db:
            ws.activate_legacy(db,proof)


class LegacyTests(unittest.TestCase):
    def test_legacy_done_is_not_reopened(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'copy.db'
            conn = sqlite3.connect(path)
            conn.executescript("""
                CREATE TABLE items(id INTEGER PRIMARY KEY,session,origin,source,text,status,selected,dismissed);
                CREATE TABLE item_creation(item INTEGER PRIMARY KEY, created_at REAL);
                INSERT INTO items VALUES(17,'main','task','x','Historical','done',0,1);
                INSERT INTO item_creation VALUES(17,12345);
            """)
            conn.close()
            activate_disposable_copy(path)
            store = ProjectStore(path, 'main', temp)
            self.addCleanup(store.close)
            row, = store.history_items()
            self.assertEqual((row['id'], row['status'], row['created_at']), (17, 'done', 12345))
            self.assertTrue(row['legacy_done'])

    def test_copy_with_open_legacy_dispatch_requires_a_new_verified_attempt(self):
        from left_undone.runtime import Binding
        from left_undone.core import Store
        parent = Binding('codex','main','account','p','t','w','history',1,'start')
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'copy.db'
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.executescript("""
                    CREATE TABLE items(id INTEGER PRIMARY KEY,session,origin,source,text,status,selected,dismissed);
                    CREATE TABLE dispatches(parent,item,task,ticket PRIMARY KEY,receipt UNIQUE,binding,cwd,
                        state,model,effort,brief,tab,pane,terminal,summary,updated);
                    CREATE TABLE cursors(session PRIMARY KEY,value);
                """)
                conn.execute("INSERT INTO items VALUES(21,?,'task','x','Investigate','open',1,0)", (parent.key,))
                conn.execute("INSERT INTO dispatches VALUES(?,21,'Investigate','old','receipt',?,?,'running',"
                             "'m','low','old brief','tab','p','t','original report',123)",
                             (parent.key,json.dumps(asdict(parent)),temp))
                conn.execute('INSERT INTO cursors VALUES(?,?)',(parent.key,'{"offset":125}'))
            activate_disposable_copy(path)
            store = Store(path, parent.key)
            self.addCleanup(store.close)
            with self.assertRaises(ValueError):
                dispatch.report(store.conn, 'receipt', 'done', 'Legacy callback')
            store.done([21])
            methods.install_initial(Path(temp), methods.DATA)
            with patch.object(dispatch,'source_cwd',return_value=temp), patch.object(dispatch,'send'):
                dispatch.request(store, parent, Path(temp))
            self.assertEqual(store.cursor(), {'offset':125})
            self.assertEqual(store.items()[0]['id'], 21)
            self.assertEqual(tuple(store.conn.execute("SELECT state,summary,updated FROM dispatches "
                             "WHERE ticket='old'").fetchone()), ('running','original report',123))

    def test_unversioned_writer_is_fenced_even_when_first_v1_client_is_a_collector(self):
        from left_undone.core import Store
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'state.db'
            with closing(sqlite3.connect(path)) as old:
                store = Store(path, 'main')
                self.addCleanup(store.close)
                store.add('task','Ordinary')
                with self.assertRaisesRegex(sqlite3.OperationalError, 'left_undone_writer_v2'):
                    old.execute("UPDATE items SET status='done'")
                with self.assertRaisesRegex(sqlite3.OperationalError, 'left_undone_writer_v2'):
                    old.execute("""INSERT INTO dispatches(parent,item,task,ticket,receipt,binding,cwd,state)
                                   VALUES('main',1,'Ordinary','t','r','{}','/tmp','review')""")

    def test_live_legacy_renewal_delays_migration_and_future_version_fails_closed(self):
        from left_undone.core import Store
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'state.db'
            script = ("import fcntl,sys; f=open(sys.argv[1],'a'); fcntl.flock(f,fcntl.LOCK_EX); "
                      "print('locked',flush=True); input()")
            with subprocess.Popen([sys.executable, '-c', script, str(Path(temp)/'fake.renewal.lock')],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as renewal:
                try:
                    self.assertEqual(renewal.stdout.readline().strip(), 'locked')
                    with self.assertRaisesRegex(RuntimeError, 'drain'):
                        Store(path, 'main')
                    with closing(sqlite3.connect(path)) as conn:
                        self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 0)
                    self.assertIsNone(renewal.poll())
                finally:
                    renewal.communicate('done')
            store = Store(path, 'main')
            store.close()
            with closing(sqlite3.connect(path)) as conn:
                conn.execute('PRAGMA user_version=99')
            with self.assertRaisesRegex(RuntimeError, 'Unsupported'):
                Store(path, 'main')


class RoundOneTests(DispatchFixture):
    def deliver(self):
        self.start_worker()
        dispatch.report(self.conn, self.job['receipt'], 'done', 'Observed A')

    def test_accepted_native_subject_has_its_own_history(self):
        self.deliver()
        dispatch.save_verdict(self.conn, self.review_token(self.job), 'done', 'Proof for A')
        project = ProjectStore(self.root/'state.db', self.parent.key, self.root)
        self.addCleanup(project.close)
        old, = project.history_items()
        task = dict(source=old['source'], text='Different objective B', status='pending')
        for i in range(2):
            project.commit_line({}, [dict(kind='snapshot', id=str(i), tasks=[task])], {})
        history, = project.history_items()
        self.assertEqual((history['id'], history['text'], history['closure_evidence']),
                         (old['id'], 'Inspect README', 'Proof for A'))
        fresh, = project.items()
        self.assertNotEqual(fresh['id'], old['id'])
        self.assertEqual(fresh['text'], 'Different objective B')

    def test_accepted_review_is_terminal_and_original_callback_idempotent(self):
        self.deliver()
        token = self.review_token(self.job)
        for _ in range(2):
            dispatch.save_verdict(self.conn, token, 'done', 'Checked A')
        self.assertFalse(dispatch.records(self.conn,self.parent.key)[0]['reviewable'])
        with self.assertRaises(ValueError):
            self.review_token(self.job)
        ref = ws.current_ref(self.conn, self.job['ticket'])
        with self.assertRaises(ValueError):
            ws.verdict(self.conn, ws.ResultRef(ref, ref.result_revision), main=self.parent.key,
                       accepted=(), reason='Contradictory review')

    def test_negative_review_allows_explicit_retry_only_after_exit(self):
        self.deliver()
        token = self.review_token(self.job)
        dispatch.save_verdict(self.conn, token, 'not-done', 'Missing verification')
        with patch.object(dispatch, 'send') as send:
            with self.assertRaises(ValueError):
                dispatch.request(self.store, self.parent, self.root)
            send.assert_not_called()
            with patch.object(dispatch,'herdr',return_value={'panes':[]}), patch.object(dispatch,'process_stamp',side_effect=ProcessLookupError):
                dispatch.check_tabs(self.conn,self.parent.key,self.parent.workspace)
            dispatch.request(self.store, self.parent, self.root)
        with self.assertRaises(ValueError):
            dispatch.report(self.conn,self.job['receipt'],'done','late',previous_result=1)
        old = self.conn.execute('SELECT summary,verdict,reason FROM dispatches JOIN dispatch_reviews '
                                'ON dispatch=ticket WHERE ticket=?',(self.job['ticket'],)).fetchone()
        self.assertEqual(tuple(old), ('Observed A','not-done','Missing verification'))

    def test_original_verdict_replayed_while_first_verifier_is_waiting(self):
        self.deliver()
        token = self.review_token(self.job)
        with closing(sqlite3.connect(self.root/'state.db')) as other:
            other.row_factory = sqlite3.Row
            ws.setup(other)
            def simultaneous(*args):
                with patch.object(dispatch,'verify'):
                    dispatch.save_verdict(other,token,'done','Same proof')
            with patch.object(dispatch,'verify',side_effect=simultaneous):
                dispatch.save_verdict(self.conn,token,'done','Same proof')
        self.assertEqual(self.conn.execute("SELECT count(*) FROM work_events WHERE kind='verdict'").fetchone()[0],1)

    def test_effective_objective_identity_including_sqlite_aliases_is_stable(self):
        item = self.job['item']
        self.store.add('task','Other')
        other = self.store.items()[-1]['id']
        for alias in ('rowid','oid','_rowid_','id'):
            with self.subTest(alias=alias):
                with self.assertRaises(sqlite3.IntegrityError), self.conn:
                    self.conn.execute(f'UPDATE items SET {alias}=? WHERE id=?',(other+10,item))
                with self.conn:
                    self.conn.execute(f'UPDATE OR REPLACE items SET {alias}=? WHERE id=?',(item,other))
                self.assertEqual([r['id'] for r in self.store.items()], [item,other])

    def test_public_verdict_allows_retry_after_exit_and_pending_rereview(self):
        self.deliver()
        work = ws.current_ref(self.conn,self.job['ticket'])
        ws.verdict(self.conn,ws.ResultRef(work,1),main=self.parent.key,accepted=(),reason='Missing proof')
        self.review_token(self.job)
        dispatch.worker_exited(self.conn,work.work_id)
        self.assertEqual(dispatch.records(self.conn,self.parent.key)[0]['state'],'retryable')
        with patch.object(dispatch,'send'):
            dispatch.request(self.store,self.parent,self.root)

    def test_worker_session_switch_before_first_report(self):
        from left_undone import runtime
        self.start_worker()
        switched = replace(self.worker_binding,session='switched')
        with patch.object(dispatch,'candidates',return_value=([switched],[])), \
                patch.dict(os.environ,{'CODEX_THREAD_ID':switched.session}):
            with self.assertRaises(ValueError):
                dispatch.report(self.conn,self.job['receipt'],'done','From different session')
        live = dict(pane_id=switched.pane,terminal_id=switched.terminal,agent=switched.kind,
                    agent_session={'kind':'id','value':switched.session})
        with patch.object(dispatch,'verify',runtime.verify), patch.object(runtime,'herdr',return_value={'agent':live}), \
                self.assertRaisesRegex(RuntimeError,'session'):
            dispatch.report(self.conn,self.job['receipt'],'done','Same process, switched conversation')
        self.assertIsNone(ws.current_ref(self.conn,self.job['ticket']).result_revision)

    def test_registration_checks_original_native_transcript_before_releasing_brief(self):
        with self.conn:
            self.conn.execute("UPDATE dispatches SET state='launch',pane='pane',terminal='term2'")
        job = dispatch.selected_job(self.conn,self.job['receipt'],True)
        dispatch.begin_attempt(self.conn,job,job['receipt'])
        with self.conn:
            self.conn.execute('UPDATE work_jobs SET provider_pid=17,provider_start=?', ('worker-start',))
        switched = replace(self.worker_binding,session='switched',history=str(self.root/'switched.jsonl'))
        Path(switched.history).write_text(json.dumps({'type':'event_msg','payload':{'type':'user_message','message':'Other conversation'}})+'\n')
        with patch.object(dispatch,'candidates',return_value=([switched],[])), self.assertRaises(ValueError):
            dispatch.register_worker(self.conn,self.root,job['receipt'])
        original = Path(self.parent.account)/'sessions'/'rollout-original.jsonl'
        original.parent.mkdir(parents=True)
        first = {'type':'event_msg','payload':{'type':'user_message','message':dispatch.startup_prompt(self.root,job['receipt'])}}
        for history in (original,Path(switched.history)):
            history.write_text(json.dumps(first)+'\n')
        with patch.object(dispatch,'candidates',return_value=([switched],[])), self.assertRaises(ValueError):
            dispatch.register_worker(self.conn,self.root,job['receipt'])
        self.assertIsNone(self.conn.execute('SELECT actor FROM work_jobs').fetchone()[0])

    def check_concurrent_verification(self, callback):
        from left_undone.core import Store
        checking, finished = threading.Event(), threading.Event()
        errors = []
        def write_during_verification():
            try:
                if not checking.wait(2):
                    raise AssertionError('External verification never started')
                with closing(Store(self.root/'state.db','unrelated')) as other:
                    other.conn.execute('PRAGMA busy_timeout=200')
                    other.add('task','Unrelated progress')
                    with other.conn:
                        other.conn.execute("UPDATE items SET text='New requirement' WHERE id=?", (self.job['item'],))
            except Exception as error:
                errors.append(error)
            finally:
                finished.set()
        writer = threading.Thread(target=write_during_verification)
        writer.start()
        def during_verification(*args, **kwargs):
            checking.set()
            self.assertTrue(finished.wait(3))
            if errors:
                raise errors[0]
        try:
            with patch.object(dispatch, 'verify', side_effect=during_verification), self.assertRaises(ValueError):
                callback()
        finally:
            writer.join(4)
        self.assertFalse(writer.is_alive())
        self.assertEqual(self.conn.execute("SELECT text FROM items WHERE session='unrelated'").fetchone()[0], 'Unrelated progress')
        self.assertEqual(self.store.items()[0]['text'], 'New requirement')

    def test_report_verification_allows_other_writer_and_rechecks_target(self):
        self.start_worker()
        self.check_concurrent_verification(lambda:dispatch.report(self.conn,self.job['receipt'],'done','Old result'))

    def test_verdict_verification_allows_other_writer_and_rechecks_target(self):
        self.deliver()
        token = self.review_token(self.job)
        self.check_concurrent_verification(lambda:dispatch.save_verdict(self.conn,token,'done','Old proof'))


class RoundTwoTests(DispatchFixture):
    def test_simultaneous_identical_reports_return_the_committed_revision(self):
        self.start_worker()
        receipt = self.job['receipt']
        with closing(sqlite3.connect(self.root/'state.db')) as other:
            other.row_factory = sqlite3.Row
            ws.setup(other)
            for previous, outcome in ((None,'blocked'), (1,'done')):
                responses = []
                def second_callback(binding):
                    self.assertEqual(binding, self.worker_binding)
                    with patch.object(dispatch,'verify') as verify_second:
                        responses.append(dispatch.report(other,receipt,outcome,'Proof',previous_result=previous))
                    verify_second.assert_called_once_with(self.worker_binding)
                with patch.object(dispatch,'verify',side_effect=second_callback):
                    responses.append(dispatch.report(self.conn,receipt,outcome,'Proof',previous_result=previous))
                revision = (previous or 0) + 1
                self.assertEqual(responses,[revision,revision])
                for wrong_outcome, wrong_text in ((outcome,'Different'),('done' if outcome=='blocked' else 'blocked','Proof')):
                    with self.assertRaises(ValueError):
                        dispatch.report(self.conn,receipt,wrong_outcome,wrong_text,previous_result=previous)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM work_events WHERE kind='result'").fetchone()[0],2)
        with self.assertRaises(ValueError):
            dispatch.report(self.conn,receipt,'blocked','Proof')

    def test_public_total_verdict_replay_requires_current_main_and_exact_decision(self):
        self.start_worker()
        dispatch.report(self.conn,self.job['receipt'],'done','Finished')
        ref = ws.ResultRef(ws.current_ref(self.conn,self.job['ticket']),1)
        ids = (self.job['item'],)
        for _ in range(2):
            ws.verdict(self.conn,ref,main=self.parent.key,accepted=ids,reason='Checked')
        for main, accepted, reason in ((self.parent.key,ids,'Changed proof'),
                                       (self.parent.key,(),'Disagree'),('other',ids,'Checked')):
            with self.assertRaises(ValueError):
                ws.verdict(self.conn,ref,main=main,accepted=accepted,reason=reason)
        with self.conn:
            self.conn.execute('UPDATE work_scopes SET generation=generation+1')
        with self.assertRaises(ws.StaleWork):
            ws.verdict(self.conn,ref,main=self.parent.key,accepted=ids,reason='Checked')
        self.assertEqual(self.conn.execute("SELECT count(*) FROM work_events WHERE kind='verdict'").fetchone()[0],1)


class RolloutTests(unittest.TestCase):
    def test_retired_command_link_can_leave_edited_source_in_place(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, command = root/'tracked-script', root/'installed-command'
            source.write_text('# original with a local edit')
            command.symlink_to(source)
            path = root/'state.db'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE cursors(session PRIMARY KEY,value)')
                with ws.observe_rollout(path,[command]) as proof:
                    command.unlink()
                    with closing(sqlite3.connect(root/'other.db')) as other, self.assertRaisesRegex(RuntimeError,'database'):
                        ws.activate_legacy(other,proof)
                    ws.activate_legacy(db,proof)
                with self.assertRaisesRegex(RuntimeError,'database'):
                    ws.activate_legacy(db,proof)
                self.assertEqual(ws.preflight(db),1)
                self.assertEqual(source.read_text(),'# original with a local edit')

    def test_linked_installation_preserves_checkout_and_drains_operational_routes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            checkout = root/'legacy-checkout'
            skill = checkout/'skills'/'left-undone-herdr'
            (skill/'scripts').mkdir(parents=True)
            command_source = skill/'scripts'/'left-undone'
            plugin_source = checkout/'left-undone'
            contents = b"# local checkout edit\nprint('started',flush=True)\ninput()\n"
            for source in (command_source,plugin_source):
                source.write_bytes(contents)
            command, skill_link = root/'bin-entry',root/'skill-link'
            command.symlink_to(command_source)
            skill_link.symlink_to(skill)
            registry = root/'registry.json'
            registry.write_text(json.dumps({'result':{'plugins':[
                {'plugin_id':'left-undone','source':{'kind':'local'},'plugin_root':str(checkout)}]}}))
            herdr = root/'fixture-herdr'
            herdr.write_text('#!/bin/sh\ncat "$FIXTURE_REGISTRY"\n')
            herdr.chmod(0o700)
            path = root/'state.db'
            with patch.dict(os.environ,{'HERDR_BIN_PATH':str(herdr),'FIXTURE_REGISTRY':str(registry)}), \
                    closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE cursors(session PRIMARY KEY,value)')
                with ws.observe_rollout(path,[command,skill_link],plugin_root=checkout) as proof:
                    command.unlink()
                    with self.assertRaises(RuntimeError):
                        ws.activate_legacy(db,proof)
                    skill_link.unlink()
                    with self.assertRaisesRegex(RuntimeError,'plugin'):
                        ws.activate_legacy(db,proof)
                    registry.write_text(json.dumps({'result':{'plugins':[]}}))
                    command.symlink_to(command_source)
                    with self.assertRaisesRegex(RuntimeError,'entrypoint'):
                        ws.activate_legacy(db,proof)
                    command.unlink()
                    with subprocess.Popen([sys.executable,'-u',plugin_source.name],cwd=checkout,
                                          stdout=subprocess.PIPE,stdin=subprocess.PIPE,text=True) as child:
                        try:
                            self.assertEqual(child.stdout.readline().strip(),'started')
                            with self.assertRaisesRegex(RuntimeError,'process must drain'):
                                ws.activate_legacy(db,proof)
                            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],0)
                        finally:
                            child.communicate('finish')
                    other = root/'independent-checkout'
                    other.mkdir()
                    (other/'left-undone').write_bytes(contents)
                    with subprocess.Popen([sys.executable,'-u','left-undone'],cwd=other,
                                          stdout=subprocess.PIPE,stdin=subprocess.PIPE,text=True) as unrelated:
                        try:
                            self.assertEqual(unrelated.stdout.readline().strip(),'started')
                            ws.activate_legacy(db,proof)
                            self.assertIsNone(unrelated.poll())
                        finally:
                            unrelated.communicate('finish')
                self.assertEqual(ws.preflight(db),1)
                for source in (command_source,plugin_source):
                    self.assertEqual(source.read_bytes(),contents)

    def test_activation_requires_retirement_and_excludes_racing_legacy_renewal(self):
        import fcntl
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root/'state.db'
            (root/'binding.renewal.json').write_text('{}')
            launcher = root/'left-undone-legacy'
            launcher.write_text('#!/bin/sh\nexit 0')
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE cursors(session PRIMARY KEY,value)')
                with ws.observe_rollout(path, [launcher]) as proof:
                    with self.assertRaisesRegex(RuntimeError, 'entrypoint'):
                        ws.activate_legacy(db,proof)
                    launcher.unlink()
                    original = ws.migrate_dispatches
                    def legacy_start(conn):
                        with (root/'binding.renewal.lock').open('a') as fd:
                            with self.assertRaises(BlockingIOError):
                                fcntl.flock(fd,fcntl.LOCK_EX | fcntl.LOCK_NB)
                        original(conn)
                    with patch.object(ws,'migrate_dispatches',side_effect=legacy_start):
                        ws.activate_legacy(db,proof)
                self.assertEqual(ws.preflight(db),1)
                self.assertTrue((root/'binding.renewal.json').is_file())

    def test_retired_script_already_running_before_its_first_lock_blocks_rollout(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root/'state.db'
            launcher = root/'fixture-old-renew'
            launcher.write_text("print('started',flush=True)\ninput()")
            with closing(sqlite3.connect(path)) as db, ws.observe_rollout(path,[launcher]) as proof:
                db.execute('CREATE TABLE cursors(session PRIMARY KEY,value)')
                with subprocess.Popen([sys.executable,'-u',str(launcher)],stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE,text=True) as child:
                    try:
                        self.assertEqual(child.stdout.readline().strip(),'started')
                        launcher.unlink()
                        with self.assertRaisesRegex(RuntimeError,'process must drain'):
                            ws.activate_legacy(db,proof)
                        self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],0)
                    finally:
                        child.communicate('finish')
                ws.activate_legacy(db,proof)
                self.assertEqual(ws.preflight(db),1)

    def test_legacy_store_cannot_activate_in_place_even_after_clean_inventory(self):
        from left_undone.core import Store
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'state.db'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE cursors(session TEXT PRIMARY KEY,value TEXT)')
                db.execute("INSERT INTO cursors VALUES('a','{}')")
                db.commit()
            with patch.object(ws,'inventory',return_value=None), self.assertRaisesRegex(RuntimeError,'offline'):
                Store(path,'a')
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],0)
