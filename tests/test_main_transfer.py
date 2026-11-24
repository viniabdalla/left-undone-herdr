"""LU09 uses real temporary SQLite, method bundles and transcript receipts."""
import hashlib
import json
import re
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from left_undone import dispatch, exchange, organization, methods, notifications, renewal, runtime, work_state as ws
from left_undone.projects import ProjectStore
from test_dispatch import DispatchFixture, SimulatedTransport


class HandoffFixture:
    def setup_handoff(self, folder, source_kind='codex', target_kind='claude', source=None):
        self.root = Path(folder)
        self.target_kind = target_kind
        self.source = source or runtime.Binding(source_kind, 'old', str(self.root/'old-acct'),
                        'p1', 't1', 'w', '', 11, '11')
        self.source = replace(self.source, history=str(self.root/'old.jsonl'))
        self.target = runtime.Binding(target_kind, 'new', str(self.root/'new-acct'), 'p2', 't2',
                                      self.source.workspace, str(self.root/'new.jsonl'), 22, '22')
        for b in (self.source, self.target):
            Path(b.account).mkdir(exist_ok=True)
            Path(b.history).touch()
        self.project = ProjectStore(self.root/'state.db', self.source.key, self.root)
        self.stack.callback(self.project.close)
        self.other = ProjectStore(self.root/'state.db', 'same-project', self.root)
        self.stack.callback(self.other.close)
        self.other.add('task', 'Unrelated')
        self.unavailable = set()
        self.effects = []
        self.after = lambda step: None
        self.crash = None
        self.closed = 0
        self.reply_as = lambda step: step
        self.stack.enter_context(patch.object(renewal, 'session_project', return_value=self.root))
        self.stack.enter_context(patch.object(renewal, 'active_source', side_effect=lambda b,cwd:b))
        self.stack.enter_context(patch.object(renewal, 'identified', side_effect=lambda b,*_: self.verify(b) and b.session))
        self.stack.enter_context(patch.object(runtime, 'verify', side_effect=self.verify))
        profile=replace(self.target,session='profile-evidence',pane='account-pane',terminal='evidence',pid=55)
        self.profile=profile
        self.stack.enter_context(patch.object(runtime,'candidates',return_value=([profile],[])))
        self.stack.enter_context(patch.object(runtime, 'resolve_history', side_effect=lambda k,a,s:
            Path(next(b.history for b in (self.source,self.target) if (k,a,s)==(b.kind,b.account,b.session)))))
        self.stack.enter_context(patch.object(runtime, 'start_successor', create=True, side_effect=self.launch))
        self.stack.enter_context(patch.object(runtime, 'herdr', side_effect=self.herdr))
        methods.install_initial(self.root, methods.DATA)

    def herdr(self, *args):
        if args[:2]==('agent','prompt'):
            actor=next(b for b in (self.source,self.target) if b.pane==args[2])
            return self.send(actor,args[3])
        if args==('pane','close',self.source.pane):
            self.closed+=1
            self.unavailable.add(self.source.key)
            if self.crash=='close':
                raise OSError('lost close reply')
            return {}
        if args[:2] == ('pane','list'):
            return {'panes':[{'pane_id':b.pane,'terminal_id':b.terminal} for b in
                             (self.source,self.target) if b.key not in self.unavailable]}
        self.fail(f'Unexpected transport {args[:2]}')

    def verify(self, b, **kwargs):
        if b.key in self.unavailable:
            raise RuntimeError('pane unavailable')
        self.assertIn(b, (self.source,self.target,self.profile))
        return {'agent_status':'idle','tab_id':'original'}

    def launch(self, b, *, target_kind, target_account, cwd, **kwargs):
        self.assertEqual((target_kind,target_account,cwd), (self.target.kind,self.target.account,self.root))
        return self.target

    def send(self, b, prompt):
        self.verify(b)
        # The protocol line in the prompt names the only expected receipt(s).
        marker, step = re.search(r'(H-[0-9a-f]{24}) (PART|NOTE|SYNTHESIS|RELEASE|ACCEPT|CHECK|FINAL|ANSWER)',prompt).groups()
        self.effects.append((b.key,step))
        text = marker+' '+self.reply_as(step)+' verified '+step
        if step=='PART':
            text=re.search(r'H-[0-9a-f]{24} PART [0-9a-f]{64}:\d+/\d+',prompt)[0]
        if b.kind=='codex':
            row = dict(type='event_msg',payload=dict(type='task_complete', last_agent_message=text))
        else:
            row = dict(type='assistant',sessionId=b.session,message=dict(stop_reason='end_turn',
                        content=[{'type':'text','text':text}]))
        with Path(b.history).open('a') as stream:
            stream.write(json.dumps(row)+'\n')
        self.after(step)
        if self.crash==step:
            self.crash = None
            raise OSError('crash after effect')

    def run_h(self, **kwargs):
        return renewal.run(self.root, self.source, target_kind=self.target.kind,
                           target_account=self.target.account, **kwargs)

    def begin(self, **kwargs):
        with self.assertRaises(renewal.ConfirmationRequired):
            self.run_h(**kwargs)
        return json.loads(renewal.journal(self.root,self.source).read_text())

    def owner(self):
        return self.project.conn.execute('SELECT owner FROM work_scopes WHERE origin=?',
                                         (self.source.key,)).fetchone()[0]


class TransferTests(HandoffFixture, SimulatedTransport, unittest.TestCase):
    def fixture(self, a='codex', b='claude'):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.setup_handoff(self.stack.enter_context(tempfile.TemporaryDirectory()),a,b)
        self.project.add('task','Original')
        self.project.toggle(self.project.items()[0]['id'])

    def test_round1_check_busy_before_transport_can_resume(self):
        self.fixture()
        original=runtime.send
        def busy_on_check(actor,prompt,*args,**kwargs):
            if re.search(r'H-[0-9a-f]{24} CHECK',prompt):
                with patch.object(runtime,'verify',side_effect=runtime.AgentBusy('busy')):
                    return original(actor,prompt,*args,**kwargs)
            return original(actor,prompt,*args,**kwargs)
        with patch.object(runtime,'send',side_effect=busy_on_check), self.assertRaises(runtime.AgentBusy):
            self.run_h(confirm_source=self.begin()['approval'])
        self.assertEqual(self.owner(),self.target.key)
        self.assertFalse(json.loads(renewal.journal(self.root,self.source).read_text()).get('pending'))
        self.run_h()
        self.assertEqual(self.effects.count((self.target.key,'CHECK')),1)

    def test_round1_check_revalidates_after_durable_intent_write(self):
        self.fixture('claude','codex')
        changed=False
        atomic_json=renewal.atomic_json
        def persist(path,data,**kwargs):
            nonlocal changed
            atomic_json(path,data,**kwargs)
            if data.get('stage')=='check' and data.get('pending'):
                changed=True
        def native(actor,project,expected):
            if actor==self.target and changed:
                raise RuntimeError('native session changed during journal write')
            return expected
        with patch.object(renewal,'atomic_json',side_effect=persist), patch.object(renewal,'identified',side_effect=native):
            with self.assertRaisesRegex(RuntimeError,'native session changed'):
                self.run_h(confirm_source=self.begin()['approval'])
        self.assertNotIn((self.target.key,'CHECK'),self.effects)
        self.run_h()
        self.assertEqual(self.effects.count((self.target.key,'CHECK')),1)

    def test_round1_unknown_transport_outcome_never_resubmits_check(self):
        self.fixture()
        attempts=[]
        original=self.send
        def transport(actor,prompt):
            if re.search(r'H-[0-9a-f]{24} CHECK',prompt):
                attempts.append(prompt)
                raise OSError('unknown transport outcome')
            return original(actor,prompt)
        with patch.object(self,'send',side_effect=transport):
            with self.assertRaisesRegex(OSError,'unknown transport'):
                self.run_h(confirm_source=self.begin()['approval'])
            def poll(check,seconds,message):
                self.assertIsNone(check())
                raise RuntimeError(message)
            with patch.object(renewal,'wait',side_effect=poll), self.assertRaisesRegex(RuntimeError,'pending handoff'):
                self.run_h()
        self.assertEqual(len(attempts),1)
        self.assertEqual(self.owner(),self.target.key)
        with self.assertRaises(ws.AssignmentFrozen):
            ws.assignment_generation(self.project.conn,main=self.target.key)

    def test_round1_native_candidate_after_source_wait_and_after_writer_contention(self):
        self.fixture('claude','codex')
        path=renewal.journal(self.root,self.source)
        actual=self.target.session
        def native(actor,project,expected):
            nonlocal actual
            if json.loads(path.read_text())['stage']=='transfer':
                if actor==self.source:
                    actual='another-conversation'
                if actor==self.target and actual!=expected:
                    raise RuntimeError('native session changed')
            return expected
        with patch.object(renewal,'identified',side_effect=native), self.assertRaisesRegex(RuntimeError,'native session changed'):
            self.run_h(confirm_source=self.begin()['approval'])
        self.assertEqual(self.owner(),self.source.key)
        with closing(sqlite3.connect(self.root/'state.db',timeout=0)) as writer:
            def contend(actor,project,expected):
                if actor==self.target:
                    writer.execute('BEGIN IMMEDIATE')
                return expected
            with patch.object(renewal,'identified',side_effect=contend), self.assertRaises(ws.AssignmentFrozen):
                self.run_h()
            writer.rollback()
        self.assertEqual(self.owner(),self.source.key)
        with patch.object(renewal,'identified',side_effect=native), self.assertRaisesRegex(RuntimeError,'native session changed'):
            self.run_h()
        self.run_h()
        self.assertEqual(self.owner(),self.target.key)

    def test_round1_recover_original_cli_exited_to_same_shell(self):
        self.fixture()
        info={'shell_pid':42,'foreground_processes':[{'pid':42}]}
        def herdr(*args):
            if args[:2]==('pane','process-info'):
                self.assertEqual(args[2:],('--pane',self.source.pane))
                return {'process_info':info}
            return self.herdr(*args)
        runtime.herdr.side_effect=herdr
        with patch.object(runtime,'process_stamp',return_value=(42,self.source.started)):
            with self.assertRaises(RuntimeError):
                renewal.require_absent(self.source)
        with patch.object(runtime,'process_stamp',side_effect=FileNotFoundError):
            info['foreground_processes']=[{'pid':41}]
            with self.assertRaises(RuntimeError):
                renewal.require_absent(self.source)
            # Some terminal inventories omit the shell from the list of foreground jobs.
            info['foreground_processes']=[]
            proc=self.root/'proc'
            shell=proc/'42'
            shell.mkdir(parents=True)
            (shell/'environ').write_bytes(b'HERDR_PANE_ID=p1\0')
            with patch.object(runtime,'PROC',proc):
                (shell/'stat').write_text('42 (bash) S 1 42 42 34817 41')
                with self.assertRaises(RuntimeError):
                    renewal.require_absent(self.source)
                (shell/'stat').write_text('42 (bash) S 1 42 42 34817 42')
                renewal.require_absent(self.source)
            info['foreground_processes']=[{'pid':42}]
            job=self.begin(recover_main=True)
            self.assertTrue(job['gaps'])
            self.assertEqual(self.owner(),self.source.key)
            self.run_h(recover_main=True,confirm_source=job['approval'])
        self.assertEqual(self.effects,[(self.target.key,v) for v in ('SYNTHESIS','ACCEPT','CHECK')])
        self.assertEqual(self.owner(),self.target.key)

    def test_round1_normal_cutover_requires_verified_original_note(self):
        self.fixture()
        self.crash='NOTE'
        with self.assertRaises(OSError):
            self.run_h(confirm_source=self.begin()['approval'])
        path=renewal.journal(self.root,self.source)
        job=json.loads(path.read_text())
        path.write_text(json.dumps(dict(job,stage='launch',pending=None)))
        with self.assertRaisesRegex(ws.StaleWork,'NOTE'):
            self.run_h()
        self.assertEqual(self.owner(),self.source.key)

    def test_four_provider_pairs_preserve_scope_and_reports(self):
        for a in ('codex','claude'):
            for b in ('codex','claude'):
                with self.subTest(source=a,target=b):
                    self.fixture(a,b)
                    before = self.other.items()
                    original = self.project.items()
                    self.parent,self.store,self.conn=self.source,self.project,self.project.conn
                    self.simulate_callers()
                    self.stack.enter_context(patch.object(dispatch,'verify',return_value={'workspace_id':self.parent.workspace,
                                             'foreground_cwd':str(self.root)}))
                    with patch.object(dispatch,'send'):
                        dispatch.request(self.project,self.source,self.root)
                    self.job=self.conn.execute('SELECT * FROM dispatches').fetchone()
                    self.start_worker()
                    dispatch.report(self.conn,self.job['receipt'],'done','Evidence from '+a)
                    reports_before=[(r['dispatch_id'],r['summary']) for r in dispatch.records(self.conn,self.source.key)]
                    approval = self.begin()['approval']
                    self.run_h(confirm_source=approval)
                    self.assertEqual(self.owner(),self.target.key)
                    with ExitStack() as stack:
                        dest = ProjectStore(self.root/'state.db',self.target.key,self.root)
                        stack.callback(dest.close)
                        self.assertEqual(dest.items(),original)
                        self.assertEqual([(r['dispatch_id'],r['summary']) for r in dispatch.records(dest.conn,self.target.key)],
                                         reports_before)
                        self.assertEqual(self.other.items(),before)
                        dest.toggle(original[0]['id'])
                        self.assertFalse(dest.items()[0]['selected'])
                        with self.assertRaises(ws.StaleWork):
                            ws.assignment_generation(dest.conn,main=self.source.key)

    def test_successor_edits_and_exports_exact_inherited_snapshot(self):
        self.fixture()
        self.project.add('import','Editable','stable')
        self.run_h(confirm_source=self.begin()['approval'])
        successor=ProjectStore(self.root/'state.db',self.target.key,self.root)
        self.addCleanup(successor.close)
        capture=exchange.capture_export_rows(successor)
        old=next(row for row in successor.items() if row['source']=='stable')
        change=dict(expected=old,text='Edited',project=str(self.root),evidence='operator reviewed')
        self.assertEqual(organization.organize_items(successor,[change],'edit'),1)
        self.assertEqual(organization.organize_items(successor,[change],'edit'),0)
        self.assertIn('Edited',[r['text'] for r in successor.items()])
        with self.assertRaises(ws.StaleWork):
            organization.organize_items(self.project,[change],'old-owner')
        exchange.export_snapshot(successor,rows=capture)
        path=self.root/'.left-undone/tasks.md'
        self.assertIn('Editable',path.read_text())
        self.assertNotIn('Edited',path.read_text())
        with self.assertRaises(ValueError):
            exchange.export_snapshot(successor,rows=exchange.capture_export_rows(self.other))
        self.assertNotIn('Unrelated',path.read_text())

    def test_restart_after_source_close_checks_absence_without_repeating_effect(self):
        self.fixture()
        self.crash='close'
        with self.assertRaisesRegex(OSError,'close'):
            self.run_h(confirm_source=self.begin()['approval'])
        renewal.run(self.root,self.target)
        self.assertEqual(self.closed,1)
        self.assertEqual(self.owner(),self.target.key)

    def test_wrong_pin_or_candidate_binding_stops_resume_before_new_prompt(self):
        self.fixture()
        self.crash='SYNTHESIS'
        with self.assertRaises(OSError):
            self.run_h(confirm_source=self.begin()['approval'])
        path=renewal.journal(self.root,self.source)
        job=json.loads(path.read_text())
        effects=list(self.effects)
        for key,value in [('pin',dict(job['pin'],app_version='unknown')),('binding',dict(job['binding'],account='elsewhere'))]:
            path.write_text(json.dumps(dict(job,**{key:value})))
            with self.assertRaises((ValueError,RuntimeError)):
                self.run_h()
            self.assertEqual(self.effects,effects)
            self.assertEqual(self.owner(),self.source.key)

    def test_second_handoff_keeps_intermediate_sources_and_physical_cursors(self):
        self.fixture()
        first=self.source
        self.run_h(confirm_source=self.begin()['approval'])
        self.source=self.target
        self.target=replace(self.source,session='third-main',pane='p3',terminal='t3',
                            pid=33,started='33',history=str(self.root/'third.jsonl'))
        Path(self.target.history).touch()
        with closing(ProjectStore(self.root/'state.db',self.source.key,self.root)) as second:
            second.add('task','Intermediate native task','task-2')
            second.commit_line({'offset':77},[],{})
            self.run_h(confirm_source=self.begin()['approval'])
            with closing(ProjectStore(self.root/'state.db',self.target.key,self.root)) as third:
                third.commit_line({'offset':12},[dict(kind='snapshot',id='empty',tasks=[])],{})
                self.assertEqual([(r['text'],r['session']) for r in third.items()],
                                 [('Original',first.key),('Intermediate native task',self.source.key)])
                self.assertEqual((second.cursor(),third.cursor()),({'offset':77},{'offset':12}))
                self.assertEqual(renewal.panel_successor(self.root,first,third.conn),self.target)
                with self.assertRaises(ws.StaleWork):
                    ws.assignment_generation(third.conn,main=self.source.key)
                self.assertEqual(ws.assignment_generation(third.conn,main=self.target.key),3)

    def test_new_curator_reviews_inherited_rows_with_only_operation_evidence(self):
        from left_undone import manual_review
        from left_undone.curation import Curator
        from test_curation import decisions
        self.fixture()
        row=dict(type='event_msg',payload=dict(type='task_complete',turn_id='original-proof',
                     last_agent_message='The original file was delivered.'))
        Path(self.source.history).write_text(json.dumps(row)+'\n')
        self.project.add('promise','Separate pending item','pending')
        original,pending=self.project.items()
        self.run_h(confirm_source=self.begin()['approval'])
        with closing(ProjectStore(self.root/'state.db',self.target.key,self.root)) as successor:
            evidence=manual_review.review_evidence(successor,self.target,{str(original['id']):original['text']})
            self.assertTrue(any(p['source']=='turn:original-proof' for p in evidence.values()))
            analyzer=lambda context: decisions(done=[dict(id=pending['id'],evidence='Delivered')])
            Curator(successor,analyzer).review('Delivered','','review-event')
            self.assertEqual([r['id'] for r in successor.history_items()],[pending['id']])
            with self.assertRaises(ws.StaleWork):
                Curator(self.project,lambda context: decisions()).review('Stale edit','','old-turn')
            with patch.object(manual_review,'verify'):
                manual_review.apply_review(successor,self.target,manual_review.targets(successor),
                    [dict(id=original['id'],task=original['text'],state='done',source='turn:original-proof',
                          quote='The original file was delivered.')],generation=2)
            self.assertEqual(successor.items(),[])
            self.assertEqual([r['text'] for r in self.other.items()],['Unrelated'])

    def test_material_delta_renews_acceptance(self):
        self.fixture()
        def change(step):
            if step=='ACCEPT' and [s for _,s in self.effects].count('ACCEPT')==1:
                self.project.add('promise','Late evidence')
        self.after = change
        self.run_h(confirm_source=self.begin()['approval'])
        sequence = [s for _,s in self.effects]
        self.assertEqual(sequence.count('SYNTHESIS'),2)
        self.assertEqual(sequence.count('ACCEPT'),2)

    def test_missing_origin_requires_vini_authorization(self):
        self.fixture()
        self.unavailable.add(self.source.key)
        job = self.begin(recover_main=True)
        self.assertTrue(job['gaps'])
        with self.assertRaises(renewal.ConfirmationRequired):
            self.run_h(recover_main=True,confirm_source='wrong')
        self.assertEqual(self.owner(),self.source.key)
        job = json.loads(renewal.journal(self.root,self.source).read_text())
        self.run_h(recover_main=True,confirm_source=job['approval'])
        self.assertIn((self.target.key,'ACCEPT'),self.effects)
        self.assertEqual(self.owner(),self.target.key)

    def test_protocol_receipts_do_not_close_or_create_tasks(self):
        from left_undone.core import CodexAdapter, ClaudeAdapter
        msg="I finished the whole list.\nH-"+'a'*24+" SYNTHESIS list reviewed"
        for adapter,row in [(CodexAdapter(),dict(type='event_msg',payload=dict(type='task_complete',
                             last_agent_message=msg))), (ClaudeAdapter(),dict(type='assistant',
                             message=dict(stop_reason='end_turn',content=[dict(type='text',text=msg)])))]:
            state={'pending':{},'request':'controller prompt'}
            self.assertEqual(adapter.feed(row,state,'x'),[])
            self.assertNotIn('request',state)

    def test_question_answer_correction_and_last_source_check(self):
        self.fixture()
        requested={'SYNTHESIS':'QUESTION','RELEASE':'CORRECT'}
        self.reply_as=lambda step: requested.pop(step,step)
        self.run_h(confirm_source=self.begin()['approval'])
        self.assertEqual([s for _,s in self.effects],
                         ['NOTE','SYNTHESIS','ANSWER','SYNTHESIS','RELEASE','SYNTHESIS','RELEASE','ACCEPT','FINAL','CHECK'])

    def test_after_cutover_recovery_runs_from_new_panel_and_preserves_generation(self):
        self.fixture()
        self.crash='FINAL'
        with self.assertRaises(OSError):
            self.run_h(confirm_source=self.begin()['approval'])
        self.unavailable.add(self.source.key)
        conn=self.project.conn
        with self.assertRaises(ws.AssignmentFrozen):
            ws.assignment_generation(conn,main=self.target.key)
        with self.assertRaises(renewal.ConfirmationRequired):
            renewal.run(self.root,self.target,recover_main=True)
        with closing(ProjectStore(self.root/'state.db',self.target.key,self.root)) as store:
            job=renewal.pending_confirmation(self.root,self.target,store)
            self.assertTrue(job['gaps'])
            renewal.run(self.root,self.target,job['approval'],recover_main=True)
        self.assertEqual(ws.assignment_generation(conn,main=self.target.key),2)
        self.assertEqual([s for _,s in self.effects][-3:],['SYNTHESIS','ACCEPT','CHECK'])

    def test_final_check_and_acceptance_cannot_be_skipped_by_journal_stage(self):
        self.fixture()
        self.crash='ACCEPT'
        with self.assertRaises(OSError):
            self.run_h(confirm_source=self.begin()['approval'])
        path=renewal.journal(self.root,self.source)
        job=json.loads(path.read_text())
        job.update(stage='transfer',pending=None)
        path.write_text(json.dumps(job))
        with self.assertRaises(ws.StaleWork):
            self.run_h()
        self.assertEqual(self.owner(),self.source.key)
        self.fixture()
        self.crash='CHECK'
        with self.assertRaises(OSError):
            self.run_h(confirm_source=self.begin()['approval'])
        path=renewal.journal(self.root,self.source)
        job=json.loads(path.read_text())
        job.update(stage='retire',pending=None)
        path.write_text(json.dumps(job))
        with self.assertRaises(ws.StaleWork):
            self.run_h()
        with self.assertRaises(ws.AssignmentFrozen):
            ws.assignment_generation(self.project.conn,main=self.target.key)

    def test_restart_at_each_side_effect_keeps_one_owner(self):
        for stage in ('NOTE','SYNTHESIS','RELEASE','ACCEPT','FINAL','CHECK'):
            with self.subTest(stage=stage):
                self.fixture()
                self.crash=stage
                with self.assertRaises(OSError):
                    self.run_h(confirm_source=self.begin()['approval'])
                self.assertEqual(self.owner(), self.target.key if stage in ('CHECK','FINAL') else self.source.key)
                self.run_h()
                self.assertEqual(sum(s==stage for _,s in self.effects),1)
                self.assertEqual(self.owner(),self.target.key)


class ProducerTests(HandoffFixture, DispatchFixture):
    def setUp(self):
        super().setUp()
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        self.setup_handoff(self.root,source=self.parent)

    def test_round1_bounded_prompts_deliver_all_report_bytes_after_restart(self):
        self.start_worker()
        reports=[str(i)+' á🌱' * 5100 for i in range(9)]
        for i,report in enumerate(reports):
            dispatch.report(self.conn,self.job['receipt'],'done',report,previous_result=i or None)
        chunks={}
        def transport(actor,prompt):
            self.assertLess(len(prompt.encode()),128*1024)
            match=re.search(r'H-[0-9a-f]{24} PART ([0-9a-f]{64}):(\d+)/(\d+)',prompt)
            if match:
                digest,index,total=match.groups()
                delivered=chunks.setdefault((actor.key,digest),[])
                self.assertEqual(int(index),len(delivered)+1)
                delivered.append(prompt.split('\n--- handoff part ---\n',1)[1])
                if int(index)==int(total):
                    full=''.join(delivered)
                    self.assertEqual(hashlib.sha256(full.encode()).hexdigest(),digest)
                    self.assertTrue(all(report in full for report in reports))
            return original(actor,prompt)
        original=self.send
        self.crash='PART'
        with patch.object(self,'send',side_effect=transport):
            with self.assertRaisesRegex(OSError,'crash after effect'):
                self.run_h(confirm_source=self.begin()['approval'])
            self.run_h()
        for actor,digest in chunks:
            self.assertTrue(self.conn.execute("""SELECT 1 FROM handoff_turns WHERE actor=? AND verb<>'PART' AND json_valid(detail)
                AND json_extract(detail,'$.presentation')=?""",(actor,digest)).fetchone())
        self.assertEqual({key for key,_ in chunks},{self.source.key,self.target.key})
        self.assertEqual(self.owner(),self.target.key)

    def test_round1_report_during_post_cutover_accept_requires_new_synthesis_and_accept(self):
        self.start_worker()
        self.crash='FINAL'
        with self.assertRaises(OSError):
            self.run_h(confirm_source=self.begin()['approval'])
        self.unavailable.add(self.source.key)
        job=self.begin(recover_main=True)
        steps=[]
        def late_report(step):
            steps.append(step)
            if steps==['SYNTHESIS','ACCEPT']:
                dispatch.report(self.conn,self.job['receipt'],'done','Late worker evidence')
        self.after=late_report
        self.run_h(recover_main=True,confirm_source=job['approval'])
        self.assertEqual(steps,['SYNTHESIS','ACCEPT','SYNTHESIS','ACCEPT','CHECK'])
        self.assertEqual(ws.assignment_generation(self.conn,main=self.target.key),2)

    def test_round1_post_cutover_check_detects_item_change_at_same_event_cursor(self):
        self.crash='FINAL'
        with self.assertRaises(OSError):
            self.run_h(confirm_source=self.begin()['approval'])
        self.unavailable.add(self.source.key)
        job=self.begin(recover_main=True)
        steps=[]
        def change(step):
            steps.append(step)
            if steps==['SYNTHESIS','ACCEPT','CHECK']:
                before=self.conn.execute('SELECT max(seq) FROM work_events').fetchone()[0]
                task=dict(source='late',text='Collected after candidate checked',status='pending')
                self.project.commit_line({},[dict(id='late',kind='upsert',tasks=[task])],{})
                self.assertEqual(self.conn.execute('SELECT max(seq) FROM work_events').fetchone()[0],before)
        self.after=change
        self.run_h(recover_main=True,confirm_source=job['approval'])
        self.assertEqual(steps,['SYNTHESIS','ACCEPT','CHECK']*2)
        self.assertEqual(ws.assignment_generation(self.conn,main=self.target.key),2)

    def test_pending_notice_moves_with_authority(self):
        self.start_worker()
        original_ids = [r['dispatch_id'] for r in dispatch.records(self.conn,self.parent.key)]
        def deliver(step):
            if step=='RELEASE' and not self.conn.execute('SELECT 1 FROM work_results').fetchone():
                dispatch.report(self.conn,self.job['receipt'],'done','Intermediate report')
        self.after=deliver
        self.run_h(confirm_source=self.begin()['approval'])
        self.assertEqual(tuple(self.conn.execute('SELECT owner,generation,delivery FROM dispatch_notifications').fetchone()),
                         (self.target.key,2,'pending'))
        self.unavailable.update([self.source.key,self.target.key])
        with patch.object(dispatch,'verify',side_effect=lambda b: self.assertEqual(b,self.worker_binding)):
            dispatch.report(self.conn,self.job['receipt'],'done','Verified after H',previous_result=1)
        for b in (self.source,self.target):
            self.assertEqual([r['dispatch_id'] for r in dispatch.records(self.conn,b.key)],original_ids)
        record=dispatch.records(self.conn,self.target.key)[0]
        self.assertTrue(record['reviewable'])
        self.assertEqual([r['result'] for r in dispatch.report_history(self.conn,record['dispatch_id'],self.target.key)],
                         ['Intermediate report','Verified after H'])

    def test_uncertain_receipt_and_history_keep_original_recipient(self):
        self.start_worker()
        dispatch.report(self.conn,self.job['receipt'],'done','Evidence')
        with self.conn:
            self.conn.execute("UPDATE dispatch_notifications SET delivery='submitting'")
        with self.assertRaises(ws.AssignmentFrozen):
            self.run_h(confirm_source=self.begin()['approval'])
        self.assertEqual(self.owner(),self.source.key)
        with self.conn:
            self.conn.execute("UPDATE dispatch_notifications SET delivery='uncertain', receipt='transport-ref'")
        self.run_h()
        record,=dispatch.records(self.conn,self.target.key)
        notice,=notifications.history(self.conn,record['dispatch_id'],self.target.key)
        self.assertEqual((notice['delivery'],notice['recipient'],notice['recipient_generation'],notice['receipt']),
                         ('uncertain',self.source.key,1,'transport-ref'))
        self.assertEqual(notifications.history(self.conn,record['dispatch_id'],self.other.session),[])

    def test_old_verdict_is_stale_but_new_main_can_accept_pretransfer_evidence(self):
        self.start_worker()
        dispatch.report(self.conn,self.job['receipt'],'done','Report with scope proof')
        old_request=self.review_token(self.job)
        self.run_h(confirm_source=self.begin()['approval'])
        with self.assertRaises(ws.StaleWork):
            dispatch.save_verdict(self.conn,old_request,'done','Reviewed')
        record,=dispatch.records(self.conn,self.target.key)
        self.assertTrue(record['reviewable'])
        self.lineage[self.target.pid]=self.target.started
        token=self.review_token(self.job, self.target)
        dispatch.save_verdict(self.conn,token,'done','Inspected report and proof')
        with closing(ProjectStore(self.root/'state.db',self.target.key,self.root)) as store:
            item,=store.history_items()
            self.assertEqual((item['id'],item['session'],item['closure_reason']),
                             (self.job['item'],self.source.key,'Accepted by Main'))
            self.assertEqual(store.items(),[])

    def test_prepared_launch_requires_new_main_approval_and_preserves_profile(self):
        with self.conn:
            self.conn.execute("UPDATE dispatches SET state='launch',brief='Original approved brief',model='original'")
        self.run_h(confirm_source=self.begin()['approval'])
        old=dispatch.selected_job(self.conn,self.job['ticket'])
        self.assertEqual((old['state'],old['brief'],old['model']),('stopped','Original approved brief','original'))
        self.assertEqual(json.loads(old['binding'])['account'],self.parent.account)
        with self.assertRaises(ws.StaleWork):
            dispatch.begin_attempt(self.conn,old,old['receipt'])
        with closing(ProjectStore(self.root/'state.db',self.target.key,self.root)) as dest, patch.object(dispatch,'send'):
            dispatch.request(dest,self.target,self.root)
        new=self.conn.execute("SELECT * FROM dispatches WHERE state='review'").fetchone()
        self.assertNotEqual(new['ticket'],old['ticket'])
        self.assertEqual(json.loads(new['binding']),asdict(self.target))

    def test_report_verification_straddling_cutover_keeps_current_attempt(self):
        self.start_worker()
        with self.conn:
            self.conn.execute('UPDATE dispatches SET updated=1')
        def verified(worker):
            self.assertEqual(worker,self.worker_binding)
            self.run_h(confirm_source=self.begin()['approval'])
        with patch.object(dispatch,'verify',side_effect=verified):
            revision=dispatch.report(self.conn,self.job['receipt'],'done','In flight')
        self.assertEqual(revision,1)
        self.assertEqual(tuple(self.conn.execute('SELECT owner,generation FROM dispatch_notifications').fetchone()),
                         (self.target.key,2))

    def test_planner_completes_after_transfer_with_both_mains_offline(self):
        with self.conn:
            self.conn.execute("UPDATE dispatches SET state='launch',plan=1")
        job=dispatch.selected_job(self.conn,self.job['ticket'])
        ref=dispatch.begin_attempt(self.conn,job,job['receipt'])
        def register(*_):
            with self.conn:
                self.conn.execute("UPDATE work_jobs SET actor='child:verified',identity='private-pipe'")
            return 'child:verified'
        def plan(kind, request, env, question, *, on_child):
            on_child(object())
            self.run_h(confirm_source=self.begin()['approval'])
            self.unavailable.update([self.source.key,self.target.key])
            question('Which output?')
            question('')
            return 'Plan from original pipe'
        with patch.object(dispatch,'register_planner', side_effect=register), \
             patch.object(dispatch.dispatch_plan,'run',side_effect=plan), \
             patch.object(dispatch,'verify',side_effect=self.verify), ExitStack() as launching:
            dispatch.run_provider(self.conn,self.root,job,job['receipt'],self.parent,ref,launching)
        self.assertEqual(tuple(self.conn.execute('SELECT owner,delivery FROM dispatch_notifications').fetchone()),
                         (self.target.key,'pending'))


class SuccessorLaunchTests(unittest.TestCase):
    def test_crashes_at_allocation_and_process_start_reconcile_exact_launch(self):
        import shlex
        for failed in ('allocate','start'):
            for kind in ('codex','claude'):
                with self.subTest(failed=failed,kind=kind), tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
                    root=Path(folder)
                    old=runtime.Binding('codex','old',folder,'old-pane','old-term','w',folder,1,'start')
                    new=runtime.Binding(kind,'new',folder,'new-pane','new-term','w',folder,2,'new-start')
                    with closing(ProjectStore(root/'state.db',old.key,root)):
                        pass
                    effects=[]
                    token=None
                    pane=dict(pane_id=new.pane,terminal_id=new.terminal,tab_id='tab',workspace_id='w',cwd=folder)
                    def transport(*args):
                        nonlocal token
                        if args[:2]==('tab','create'):
                            effects.append('allocate')
                            token=next(value.split('=',1)[1] for value in args if value.startswith('LEFT_UNDONE_HANDOFF='))
                            if failed=='allocate' and effects.count('allocate')==1:
                                raise OSError('lost allocation reply')
                            return {'root_pane':pane}
                        if args[:2]==('pane','list'):
                            return {'panes':[pane]}
                        if args[:2]==('pane','process-info'):
                            return {'process_info':{'shell_pid':42}}
                        self.fail(args[:2])
                    def process(argv,**options):
                        effects.append('start')
                        command=shlex.split(argv[-1])
                        self.assertIn(kind,command)
                        self.assertIn(('--no-daemon' if kind=='codex' else 'CLAUDE_CONFIG_DIR='+folder),command)
                        if failed=='start':
                            raise OSError('lost process reply')
                    stack.enter_context(patch.object(runtime,'herdr',side_effect=transport))
                    stack.enter_context(patch.object(runtime.subprocess,'run',side_effect=process))
                    stack.enter_context(patch.object(runtime,'process_environment',side_effect=lambda _: {'LEFT_UNDONE_HANDOFF':token}))
                    stack.enter_context(patch.object(runtime,'candidates',return_value=([new],[])))
                    stack.enter_context(patch.object(runtime,'verify',return_value={'agent_status':'idle'}))
                    stack.enter_context(patch.object(renewal,'identified',return_value='new'))
                    stack.enter_context(patch.object(renewal,'session_project',return_value=root))
                    args=dict(target_kind=kind,target_account=folder,cwd=root,root=root,launch_id='a'*32)
                    with self.assertRaises(OSError):
                        runtime.start_successor(old,**args)
                    self.assertEqual(runtime.start_successor(old,**args),new)
                    self.assertEqual(runtime.start_successor(old,**args),new)
                    self.assertEqual(effects,['allocate','start'])

    def test_busy_ambiguous_or_switched_candidate_cannot_receive_a_prompt(self):
        with tempfile.TemporaryDirectory() as folder:
            old=runtime.Binding('claude','old',folder,'p','t','w','old',1,'start')
            new=replace(old,session='new',pane='p2',terminal='t2',pid=2,started='new-start')
            job=dict(pane=new.pane,terminal=new.terminal,project=folder,token='id')
            with patch.object(runtime,'candidates',return_value=([new,new],[])), self.assertRaises(RuntimeError):
                renewal.split_binding(old,job)
            with patch.object(runtime,'candidates',return_value=([replace(new,account='/another')],[])), self.assertRaises(RuntimeError):
                renewal.split_binding(old,job)
            with patch.object(runtime,'candidates',return_value=([new],[])), \
                 patch.object(runtime,'process_environment',return_value={'LEFT_UNDONE_HANDOFF':'id'}), \
                 patch.object(renewal,'session_project',return_value=Path(folder)), \
                 patch.object(runtime,'verify',return_value={'agent_status':'working'}):
                self.assertIsNone(renewal.split_binding(old,job))
