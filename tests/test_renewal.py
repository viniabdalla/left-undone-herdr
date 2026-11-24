import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from left_undone.runtime import Binding

from left_undone import renewal, methods
from left_undone.core import CodexAdapter, Store
from left_undone.exchange import export_project, export_snapshot, import_selected


class RenewalTests(unittest.TestCase):
    def test_visible_status_requires_one_complete_native_uuid(self):
        sid = '01a1f08a-b9ef-71c2-977e-4d0b0c22aba6'
        status = '/status\n  Directory:  /tmp/project\n  Session:    ' + sid
        self.assertEqual(renewal.status_session(status), sid)
        self.assertIsNone(renewal.status_session('› Session: '+sid))
        self.assertIsNone(renewal.status_session(status+'\n'+status.replace(sid,'abcd'+sid[4:])))
        # A 38-column pane wraps the UUID under the label.
        narrow = '  Session:\n                       01a1f08a-b9ef-7\n                       1c2-977e-4d0b0c\n                       22aba6\n  Context window:      92% left'
        self.assertEqual(renewal.status_session(narrow), sid)
        self.assertIsNone(renewal.status_session('  Session:\n      01a1f08a-b9ef-7\n  Context window: x'))

    def test_only_a_completed_turn_can_release_the_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp)/'history'
            row = dict(type='event_msg',payload=dict(type='task_complete',last_agent_message='Saved\nREADY-abc ref'))
            history.write_text(json.dumps(row)+'\n')
            offset = history.stat().st_size
            with history.open('a') as stream:
                stream.write(json.dumps(dict(type='event_msg',payload=dict(type='user_message',message='READY-abc fake')))+'\n')
            self.assertEqual(renewal.receipt(history,offset,'READY-abc'), '')
            with history.open('a') as stream:
                stream.write(json.dumps(row)+'\n')
            self.assertEqual(renewal.receipt(history,offset,'READY-abc'), 'ref')

    def test_only_exported_source_tasks_cross_the_boundary_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stores = [Store(root/'db', key) for key in ('A','B','C')]
            for db in stores:
                self.addCleanup(db.close)
            a,b,c = stores
            c.add('task','Other'); export_project(c,root)
            a.add('task','Mine')
            _, ids = export_snapshot(a,root)
            self.assertEqual(import_selected(b,ids,root),1)
            self.assertEqual(import_selected(b,ids,root),0)
            self.assertEqual([i['text'] for i in b.items()],['Mine'])

    def test_interrupted_init_does_not_count_as_a_completed_init(self):
        rows = [
            ('event_msg', dict(type='task_started')),
            ('response_item', dict(role='user',content=[dict(text='Generate a file named AGENTS.md for this repo.')])),
            ('event_msg', dict(type='turn_aborted')),
            ('event_msg', dict(type='task_started')),
            ('event_msg', dict(type='task_complete',last_agent_message='Unrelated turn.'))
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'log'
            def write(data):
                path.write_text(''.join(json.dumps(dict(type=t,payload=p))+'\n' for t,p in data))
            write(rows)
            self.assertFalse(renewal.completed_init(path))
            write(rows[:2]+rows[-1:])
            self.assertTrue(renewal.completed_init(path))

    def test_handoff_receipt_is_not_delivery_evidence_for_exported_tasks(self):
        token = '0123456789ab'*2
        for line in ('READY-'+token+' handoff.txt', 'RESTORED-'+token+' OK'):
            row = dict(type='event_msg',payload=dict(type='task_complete',
                       last_agent_message='Verified the unchecked item in TODO.md.\n'+line))
            self.assertEqual(CodexAdapter().feed(row, {}, 'test'), [])

    def test_monitor_never_takes_ownership_from_unversioned_complete(self):
        from dataclasses import asdict, replace
        from left_undone.runtime import Binding
        old = Binding('codex','old','account','pane','term','workspace','hist',42,'123')
        new = replace(old, session='new',history='newhist')
        live = {'agent_session':{'kind':'id','value':'new'}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = renewal.journal(root,old)
            for stage, target, expected in [('restoring',new,old),('complete',replace(new,pid=77),old),
                                             ('complete',new,old)]:
                path.write_text(json.dumps(dict(stage=stage,binding=asdict(target))))
                self.assertEqual(renewal.confirmed_successor(root,old,live),expected)

    def test_source_mismatch_stops_before_export_and_before_a_second_probe(self):
        from unittest.mock import Mock, patch
        current = '01a1f076-c9a9-7483-a438-0b586b496e1b'
        old = '01a1ef8a-9776-7203-b4db-d4c97170b4f7'
        with patch.object(renewal,'same_terminal',return_value={'agent_status':'idle'}), \
             patch.object(renewal.runtime,'herdr') as api, \
             patch.object(renewal,'read_screen',return_value='  Session: '+current), \
             patch.object(renewal.time,'sleep'), \
             patch.object(renewal.time,'monotonic',side_effect=range(100)):
            with self.assertRaisesRegex(RuntimeError,'different conversation'):
                renewal.identified(Mock(pane='w1:p1'),'/tmp',expected=old)
            api.assert_called_once_with('agent','prompt','w1:p1','/status')

    def test_resume_requires_compatible_state_before_any_herdr_effect(self):
        import sqlite3
        from unittest.mock import patch
        from left_undone.runtime import Binding
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            binding = Binding('codex','old','acct','pane','term','ws','hist',42,'0')
            renewal.journal(root,binding).write_text(json.dumps(dict(stage='allocating',project=folder,token='test')))
            for version in (0, 99):
                with sqlite3.connect(root/'state.db') as conn:
                    conn.execute('CREATE TABLE IF NOT EXISTS cursors(session,value)')
                    conn.execute(f'PRAGMA user_version={version}')
                conn.close()
                with patch.object(renewal.runtime,'herdr',side_effect=AssertionError('external effect')) as api:
                    with self.assertRaises(RuntimeError):
                        renewal.run(root,binding)
                    api.assert_not_called()

    def test_switch_after_preview_refuses_preparation_before_prompt(self):
        from contextlib import closing
        from left_undone.projects import project_store
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            history = root/'acct'/'projects'/'repo'/'A.jsonl'
            history.parent.mkdir(parents=True)
            history.write_text(json.dumps({'sessionId':'A','cwd':tmp})+'\n')
            source = Binding('claude','A',str(root/'acct'),'pane','term','ws',str(history),42,'0')
            live = {'agent_status':'idle','agent_session':{'kind':'id','value':'A'}}
            with closing(project_store(root,source,root)) as store, \
                 patch.object(renewal,'same_terminal',return_value=live), \
                 patch.object(renewal.runtime,'verify',return_value=live), \
                 patch.object(renewal.runtime,'send',side_effect=AssertionError('misrouted prompt')):
                store.add('task','Approved task')
                with self.assertRaises(renewal.ConfirmationRequired):
                    renewal.run(root,source)
                job=renewal.pending_confirmation(root,source,store)
                live['agent_session']['value']='B'
                with self.assertRaisesRegex(RuntimeError,'different conversation'):
                    renewal.run(root,source,job['approval'])
                self.assertFalse((root/'.left-undone/tasks.md').exists())
                self.assertIsNone(renewal.pending_confirmation(root,source,store,cancel=job['approval']))
                renewal.work_state.require_assignment(store.conn,main=source.key,generation=1)

    def test_switch_during_export_refuses_preparation_and_keeps_checkpoint_cancelable(self):
        from contextlib import closing
        from left_undone.exchange import import_choices
        from left_undone.projects import project_store

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            account = root/'account'
            history = account/'projects'/'project'/'A.jsonl'
            history.parent.mkdir(parents=True)
            history.write_text(json.dumps({'sessionId':'A', 'cwd':tmp})+'\n')
            source = Binding('claude','A',str(account),'pane','term','ws',str(history),42,'0')
            methods.install_initial(root, methods.DATA)
            live = {'agent_status':'idle', 'agent_session':{'kind':'id','value':'A'}}

            def publish_then_switch(*args, **kwargs):
                published = export_snapshot(*args, **kwargs)
                live['agent_session']['value'] = 'B'
                return published

            def unexpected_transport(*args):
                self.fail(f'Unexpected transport to {live["agent_session"]["value"]}: {args[:3]}')

            with closing(project_store(root,source,root)) as store, \
                 patch.object(renewal.runtime,'verify',return_value=live), \
                 patch.object(renewal,'same_terminal',return_value=live), \
                 patch.object(renewal.runtime,'herdr',side_effect=unexpected_transport):
                store.add('task','Approved task')
                with self.assertRaises(renewal.ConfirmationRequired):
                    renewal.run(root,source)
                path = renewal.journal(root,source)
                original = path.read_bytes()
                job = json.loads(original)
                with patch.object(renewal,'export_snapshot',side_effect=publish_then_switch), \
                     self.assertRaisesRegex(RuntimeError,'different conversation'):
                    renewal.run(root,source,job['approval'])

                self.assertEqual([item['text'] for item in import_choices(store)], ['Approved task'])
                self.assertEqual(path.read_bytes(),original)
                pending = renewal.pending_confirmation(root,source,store)
                self.assertEqual((pending['stage'],pending['checkpoint']), ('confirm',job['checkpoint']))
                self.assertIsNone(renewal.pending_confirmation(root,source,store,cancel=job['approval']))
                renewal.work_state.require_assignment(store.conn,main=source.key,generation=1)

    def test_changed_active_session_requires_consent_for_the_same_tasks(self):
        from dataclasses import replace
        from unittest.mock import patch
        from left_undone.runtime import Binding
        from left_undone.projects import project_store
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = Binding('codex','old','account','pane','term','ws','oldlog',42,'0')
            active = replace(old,session='active',history=str(root/'newlog'))
            Path(active.history).touch()
            db = project_store(root,old,root)
            self.addCleanup(db.close)
            db.add('import','One task')
            other = project_store(root, active, root)
            self.addCleanup(other.close)
            other.add('task', 'Other task')
            with patch.object(renewal,'session_project',return_value=root), \
                 patch.object(renewal,'active_source',return_value=active), \
                 patch.object(renewal.runtime,'herdr') as api:
                with self.assertRaisesRegex(ValueError,'Reopen'):
                    renewal.run(root,old)
                api.assert_not_called()
            self.assertFalse(renewal.journal(root,old).exists())
            self.assertFalse((root/'.left-undone/tasks.md').exists())
            self.assertFalse(db.conn.execute('SELECT 1 FROM work_transfers').fetchone())
            self.assertEqual([i['text'] for i in db.items()], ['One task'])
            self.assertEqual([i['text'] for i in other.items()], ['Other task'])


class CheckpointRenewalTests(unittest.TestCase):
    def setUp(self):
        from left_undone.projects import ProjectStore
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        account = self.root/'acct'
        history = account/'sessions'/'rollout-test-main.jsonl'
        history.parent.mkdir(parents=True)
        history.write_text(json.dumps(dict(type='session_meta',payload={'id':'main'}))+'\n')
        self.source = Binding('codex','main',str(account),'p','t','w',str(history),1,'1')
        verified = patch.object(renewal.runtime,'verify',return_value={})
        verified.start()
        self.addCleanup(verified.stop)
        self.store = ProjectStore(self.root/'state.db', self.source.key, self.root)
        self.addCleanup(self.store.close)
        self.store.add('task','A')
        methods.install_initial(self.root, methods.DATA)

    def begin(self):
        with patch.object(renewal,'active_source',return_value=self.source), \
             patch.object(renewal,'session_project',return_value=self.root):
            with self.assertRaises(renewal.ConfirmationRequired):
                renewal.run(self.root,self.source)
        return renewal.pending_confirmation(self.root,self.source,self.store)

    def test_preview_tracks_new_and_closed_tasks_and_rotates_approval(self):
        job = self.begin()
        self.store.done([self.store.items()[0]['id']])
        self.store.add('task','B')
        updated = renewal.pending_confirmation(self.root,self.source,self.store)
        self.assertEqual(updated['checkpoint'], job['checkpoint'])
        self.assertNotEqual(updated['approval'], job['approval'])
        self.assertEqual([d['text'] for d in updated['changes'] if d['kind'] == 'item'], ['A','B'])
        self.assertEqual([r[1] for r in updated['selection']], ['B'])

    def test_presented_revision_stays_pinned_when_collector_adds_task(self):
        job = self.begin()
        def submit(*args):
            self.store.add('promise','B')
        with patch.object(renewal,'session_project',return_value=self.root), \
             patch.object(renewal,'identified'),patch.object(renewal.runtime,'herdr',side_effect=submit), \
             patch.object(renewal,'wait',side_effect=RuntimeError('stop after submission')):
            with self.assertRaisesRegex(RuntimeError,'stop after submission'):
                renewal.run(self.root,self.source,job['approval'])
        current = renewal.pending_confirmation(self.root,self.source,self.store)
        self.assertEqual([e['text'] for e in current['changes'] if e['kind']=='item'], ['B'])
        self.assertEqual(current['presented'],job['through'])
        self.assertEqual([i['text'] for i in current['material']['items']],['A'])

    def test_publication_uses_approved_snapshot_when_collector_adds_task(self):
        from left_undone.exchange import import_choices
        job = self.begin()
        export = renewal.export_snapshot
        def publish(store, *args, **kwargs):
            self.assertFalse(store.conn.in_transaction)
            self.store.add('promise','B')
            return export(store,*args,**kwargs)
        with patch.object(renewal,'export_snapshot',side_effect=publish), \
             patch.object(renewal,'session_project',return_value=self.root), \
             patch.object(renewal,'active_source',return_value=self.source), \
             patch.object(renewal,'identified'), patch.object(renewal.runtime,'herdr'), \
             patch.object(renewal,'wait',side_effect=RuntimeError('stop after publication')):
            with self.assertRaisesRegex(RuntimeError,'stop after publication'):
                renewal.run(self.root,self.source,job['approval'])
        self.assertEqual([entry['text'] for entry in import_choices(self.store)], ['A'])
        current = renewal.pending_confirmation(self.root,self.source,self.store)
        self.assertEqual([e['text'] for e in current['changes'] if e['kind']=='item'], ['B'])
        self.assertEqual(current['through'],job['through'])
        self.assertEqual(len(current['ids']),1)

    def test_cancel_during_wait_preserves_worker_process_and_closes_checkpoint(self):
        import threading
        job = self.begin()
        waiting, resume = threading.Event(), threading.Event()
        errors = []
        def wait_for_cancel(check, seconds, message):
            waiting.set()
            if not resume.wait(5):
                raise AssertionError('cancel did not finish')
            return check()
        def prepare():
            try:
                renewal.run(self.root,self.source,job['approval'])
            except Exception as error:
                errors.append(error)
        with patch.object(renewal,'session_project',return_value=self.root), \
             patch.object(renewal,'active_source',return_value=self.source), \
             patch.object(renewal,'identified'), patch.object(renewal.runtime,'herdr') as transport, \
             patch.object(renewal,'wait',side_effect=wait_for_cancel):
            runner = threading.Thread(target=prepare)
            runner.start()
            try:
                self.assertTrue(waiting.wait(5))
                self.assertIsNone(renewal.pending_confirmation(self.root,self.source,self.store,cancel=job['approval']))
                self.assertTrue(runner.is_alive())
                renewal.work_state.require_assignment(self.store.conn, main=self.source.key, generation=1)
            finally:
                resume.set()
                runner.join(5)
            self.assertEqual(len(errors),1)
            self.assertIsInstance(errors[0],renewal.work_state.StaleWork)
            self.assertEqual(transport.call_count,1)
        self.assertIsNone(renewal.pending_confirmation(self.root,self.source,self.store))
        self.assertFalse(renewal.journal(self.root,self.source).exists())

    def test_interrupted_preparation_can_cancel_without_touching_panes(self):
        job = self.begin()
        with patch.object(renewal,'session_project',return_value=self.root), \
             patch.object(renewal,'active_source',return_value=self.source), \
             patch.object(renewal,'identified'), patch.object(renewal.runtime,'herdr'), \
             patch.object(renewal,'wait', side_effect=RuntimeError('interrupted')):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):
                renewal.run(self.root,self.source,job['approval'])
        with patch.object(renewal.runtime,'herdr') as api:
            preview = renewal.pending_confirmation(self.root,self.source,self.store)
            self.assertEqual(preview['stage'],'note')
            for _ in range(2):
                self.assertIsNone(renewal.pending_confirmation(self.root,self.source,self.store,cancel=preview['approval']))
            api.assert_not_called()
        renewal.work_state.require_assignment(self.store.conn, main=self.source.key, generation=1)

    def test_legacy_prepared_candidate_cannot_restore_without_verified_pin(self):
        from dataclasses import asdict, replace
        job = self.begin()
        new = replace(self.source,session='candidate',pane='p2',terminal='t2')
        job.update(version=1,stage='prepared',binding=asdict(new),successor=new.session,
                   pane=new.pane,terminal=new.terminal)
        path=renewal.journal(self.root,self.source)
        path.write_text(json.dumps(job))
        before=path.read_bytes()
        with patch.object(renewal.runtime,'herdr') as api, self.assertRaisesRegex(RuntimeError,'pin'):
            renewal.run(self.root,self.source)
        api.assert_not_called()
        self.assertEqual(path.read_bytes(),before)
        self.assertIsNone(renewal.pending_confirmation(self.root,self.source,self.store,cancel=job['approval']))

    def preparing(self):
        job = self.begin()
        with patch.object(renewal,'session_project',return_value=self.root), \
             patch.object(renewal,'active_source',return_value=self.source), patch.object(renewal,'identified'), \
             patch.object(renewal.runtime,'herdr'), patch.object(renewal,'wait',side_effect=RuntimeError('paused')):
            with self.assertRaisesRegex(RuntimeError,'paused'):
                renewal.run(self.root,self.source,job['approval'])
        path = renewal.journal(self.root,self.source)
        return path, json.loads(path.read_text())

    def assert_receipt_refused_and_cancelable(self, path, job, message):
        original = path.read_bytes()
        def poll_once(check, seconds, message):
            value = check()
            if not value:
                raise RuntimeError(message)
            return value
        with patch.object(renewal,'wait',side_effect=poll_once), \
             patch.object(renewal,'ready_terminal',side_effect=AssertionError('accepted foreign receipt')), \
             patch.object(renewal.runtime,'herdr') as transport, self.assertRaisesRegex(RuntimeError,message):
            renewal.run(self.root,self.source)
        transport.assert_not_called()
        self.assertEqual(path.read_bytes(),original)
        self.assertIsNone(renewal.pending_confirmation(self.root,self.source,self.store,cancel=job['approval']))
        renewal.work_state.require_assignment(self.store.conn,main=self.source.key,generation=1)

    def test_receipt_refuses_foreign_history_even_with_matching_marker(self):
        path, job = self.preparing()
        other = self.root/'wrong.jsonl'
        other.write_bytes(Path(self.source.history).read_bytes())
        with other.open('a') as stream:
            stream.write(json.dumps(dict(type='event_msg',payload=dict(type='task_complete',
                last_agent_message=job['pending']['marker']+' NOTE wrong-evidence')))+'\n')
        job['pending']['actor']['history'] = str(other)
        path.write_text(json.dumps(job))
        self.assert_receipt_refused_and_cancelable(path,job,'receipt participant')

    def test_receipt_refuses_invalid_offset(self):
        path, job = self.preparing()
        job['pending']['offset'] += 20
        path.write_text(json.dumps(job))
        self.assert_receipt_refused_and_cancelable(path,job,'offset')

    def test_receipt_refuses_replaced_file_at_same_verified_path(self):
        path, job = self.preparing()
        history = Path(self.source.history)
        history.rename(self.root/'previous')
        history.write_bytes((self.root/'previous').read_bytes())
        self.assert_receipt_refused_and_cancelable(path,job,'transcript.*changed')

    def test_receipt_refuses_truncated_and_regrown_transcript(self):
        path, job = self.preparing()
        history = Path(self.source.history)
        history.write_bytes(history.read_bytes().replace(b'"payload": ',b'"payload":  '))
        self.assert_receipt_refused_and_cancelable(path,job,'transcript or offset changed')

    def test_resume_accepts_receipt_appended_to_verified_transcript(self):
        path, job = self.preparing()
        with Path(self.source.history).open('a') as stream:
            stream.write(json.dumps(dict(type='event_msg', payload=dict(type='task_complete',
                last_agent_message=job['pending']['marker']+' NOTE verified-reference')))+'\n')
        with patch.object(renewal,'identified'),patch.object(renewal,'session_project',return_value=self.root), \
             patch.object(renewal.runtime,'start_successor',side_effect=RuntimeError('stop before allocation')):
            with self.assertRaisesRegex(RuntimeError,'stop before allocation'):
                renewal.run(self.root,self.source)
        saved = json.loads(path.read_text())
        self.assertEqual((saved['stage'],saved['dialog'][-1]['text']),('launch','verified-reference'))

    def test_initializing_journal_requires_the_prepared_candidate_before_probing(self):
        from dataclasses import asdict, replace
        job = self.begin()
        third = replace(self.source,session='third',pane='unrelated-pane')
        job.update(stage='initializing',binding=asdict(third),successor='candidate',project=str(self.root),
                   ref='handoff',token='ticket',source=asdict(self.source),pane='prepared-pane',terminal='prepared-term')
        renewal.journal(self.root,self.source).write_text(json.dumps(job))
        with patch.object(renewal,'same_terminal',side_effect=AssertionError('probed third pane')), \
             self.assertRaises(ValueError):
            renewal.run(self.root,self.source)

    def test_unknown_or_legacy_journal_is_preserved_before_effects(self):
        path = renewal.journal(self.root,self.source)
        for job in ({'stage':'restoring'}, {'version':99,'stage':'complete'}, {}):
            with self.subTest(job=job):
                original = json.dumps(job)
                path.write_text(original)
                with patch.object(renewal.runtime,'herdr') as api, self.assertRaises(RuntimeError):
                    renewal.run(self.root,self.source)
                api.assert_not_called()
                self.assertEqual(path.read_text(), original)

    def test_preview_recovers_freeze_if_initial_journal_write_is_interrupted(self):
        with patch.object(renewal,'session_project',return_value=self.root), \
             patch.object(renewal,'active_source',return_value=self.source), \
             patch.object(renewal,'atomic_json',side_effect=OSError('interrupted write')):
            with self.assertRaisesRegex(OSError,'interrupted write'):
                renewal.run(self.root,self.source)
        job = renewal.pending_confirmation(self.root,self.source,self.store)
        self.assertIsNotNone(job)
        self.assertEqual(job['stage'],'interrupted')
        self.assertEqual(job['selection'],[[self.store.items()[0]['id'],'A']])
        renewal.pending_confirmation(self.root,self.source,self.store,cancel=job['approval'])
        renewal.work_state.require_assignment(self.store.conn,main=self.source.key,generation=1)

    def test_monitor_follows_only_the_successor_recorded_by_owner_change(self):
        from dataclasses import asdict, replace
        job = self.begin()
        target = replace(self.source,session='next',pane='next-pane',terminal='next-term',pid=7)
        cp = renewal.work_state.Checkpoint(**job['checkpoint']['value'])
        path = renewal.journal(self.root,self.source)
        job.update(version=1,stage='complete',binding=asdict(target),pane=target.pane,terminal=target.terminal)
        path.write_text(json.dumps(job))
        live = {target.pane:dict(terminal_id=target.terminal, agent_session={'value':target.session})}
        self.assertEqual(renewal.confirmed_successor(self.root,self.source,{},live),self.source)
        with self.store.conn:
            self.store.conn.execute('UPDATE work_scopes SET owner=?,generation=2 WHERE scope=?',
                                    (target.key,cp.scope_id))
        self.assertEqual(renewal.confirmed_successor(self.root,self.source,{},live),target)

    def test_journal_cannot_substitute_physical_source_before_resume(self):
        from dataclasses import asdict, replace
        job = self.begin()
        job.update(stage='preparing', project=str(self.root), offset=0, token='fixture',
                   source=asdict(replace(self.source,session='other')))
        path = renewal.journal(self.root,self.source)
        path.write_text(json.dumps(job))
        with patch.object(renewal, 'wait', side_effect=AssertionError('touched another source')), \
             self.assertRaises(ValueError):
            renewal.run(self.root,self.source)


class UniversalHandoffTests(unittest.TestCase):
    def test_receipt_reads_claude_final_reply_and_codex_task_complete(self):
        from left_undone.renewal import receipt
        with tempfile.TemporaryDirectory() as folder:
            claude = Path(folder)/'claude.jsonl'
            claude.write_text(json.dumps({'type':'assistant','message':{'stop_reason':'end_turn',
                'content':[{'type':'text','text':'Saved.\nREADY-abc ref-42'}]}})+'\n')
            self.assertEqual(receipt(claude,0,'READY-abc'),'ref-42')
            codex = Path(folder)/'codex.jsonl'
            codex.write_text(json.dumps({'type':'event_msg','payload':{'type':'task_complete',
                'last_agent_message':'RESTORED-x OK'}})+'\n')
            self.assertEqual(receipt(codex,0,'RESTORED-x'),'OK')

    def test_skill_is_found_by_name_only_when_installed(self):
        from left_undone.renewal import find_skill, skill_hint
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            binding = Binding('claude','s',str(root/'account'),'p','t','w','h',1,'1')
            with patch('pathlib.Path.home',return_value=root/'home'):
                self.assertIsNone(find_skill(binding,root/'project'))
                self.assertEqual(skill_hint(binding,root/'project'),'')
                skill = root/'home/.claude/skills/someone-handoff'
                skill.mkdir(parents=True);(skill/'SKILL.md').write_text('x')
                self.assertEqual(find_skill(binding,root/'project'),'someone-handoff')
                self.assertIn('someone-handoff',skill_hint(binding,root/'project'))
                codex = Binding('codex','s',str(root/'account'),'p','t','w','h',1,'1')
                self.assertIsNone(find_skill(codex,root/'project'))

    def test_claude_init_needs_command_then_finished_reply(self):
        from left_undone.renewal import claude_init_done
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'c.jsonl'
            init = {'type':'user','message':{'content':'<command-name>/init</command-name>'}}
            reply = {'type':'assistant','message':{'stop_reason':'end_turn','content':[]}}
            path.write_text(json.dumps(reply)+'\n'+json.dumps(init)+'\n')
            self.assertFalse(claude_init_done(path))
            path.write_text(json.dumps(init)+'\n'+json.dumps(reply)+'\n')
            self.assertTrue(claude_init_done(path))

    def test_default_claude_account_launches_without_config_dir(self):
        # CLAUDE_CONFIG_DIR=~/.claude makes Claude read ~/.claude/.claude.json instead of
        # ~/.claude.json, losing folder trust and user MCP servers.
        from left_undone.renewal import account_env
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            with patch('pathlib.Path.home',return_value=home):
                self.assertEqual(account_env('claude',str(home/'.claude')),([],['-u','CLAUDE_CONFIG_DIR']))
                other = str(home/'work-claude')
                self.assertEqual(account_env('claude',other),(['--env','CLAUDE_CONFIG_DIR='+other],[]))
                self.assertEqual(account_env('codex',str(home/'.codex')),
                                 (['--env','CODEX_HOME='+str(home/'.codex')],[]))

    def test_successor_waits_until_its_transcript_records_the_worktree(self):
        # Herdr announces the Claude session before the transcript file exists.
        from left_undone.renewal import split_binding
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            history = root/'new.jsonl'
            source = Binding('claude','old',str(root/'account'),'p1','t1','w','h',1,'1')
            new = Binding('claude','new',str(root/'account'),'p2','t2','w',str(history),2,'2')
            job = {'pane':'p2','terminal':'t2','token':'tok','project':str(root),'source':{'session':'old'}}
            with patch('left_undone.runtime.candidates',return_value=([new],[])), \
                 patch('left_undone.runtime.process_environment',return_value={'LEFT_UNDONE_HANDOFF':'tok'}), \
                 patch('left_undone.runtime.verify',return_value={'agent_status':'idle'}):
                self.assertIsNone(split_binding(source,job))
                history.write_text(json.dumps({'type':'user','sessionId':'new','cwd':str(root)})+'\n')
                with patch('left_undone.renewal.project_root',side_effect=lambda p:Path(p)), \
                     patch('left_undone.repository.project_root',side_effect=lambda p:Path(p)):
                    self.assertEqual(split_binding(source,job),new)
                    history.write_text(json.dumps({'type':'user','sessionId':'new','cwd':'/elsewhere'})+'\n')
                    with self.assertRaises(RuntimeError):
                        split_binding(source,job)
