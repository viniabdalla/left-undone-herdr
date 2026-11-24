import json
import os
import sys
import subprocess
from dataclasses import replace
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import Mock, patch

from left_undone import dispatch, methods
from left_undone.core import Store
from left_undone.runtime import Binding


class SimulatedTransport:
    def simulate_callers(self):
        self.worker_binding = replace(self.parent, session='worker', pane='pane', terminal='term2',
                                      pid=17, started='worker-start', history=str(self.root/'worker.jsonl'))
        self.lineage = {17: 'worker-start', os.getpid(): dispatch.process_stamp(os.getpid())[1],
                        self.parent.pid: self.parent.started}
        for mock in (patch.object(dispatch, 'caller_lineage', return_value=self.lineage),
                     patch.object(dispatch, 'candidates', return_value=([self.worker_binding], [])),
                     patch.dict(os.environ, {'PATH':os.defpath}, clear=True)):
            mock.start()
            self.addCleanup(mock.stop)

    def start_worker(self, job=None):
        job = job or self.job
        conn = self.store.conn
        with conn:
            conn.execute("UPDATE dispatches SET state='launch',pane='pane',terminal='term2',tab='tab' WHERE ticket=?",
                         (job['ticket'],))
        ref = dispatch.begin_attempt(conn, dispatch.selected_job(conn, job['ticket']), job['receipt'])
        with conn:
            conn.execute('UPDATE work_jobs SET provider_pid=?,provider_start=? WHERE work=?',
                         (self.worker_binding.pid,self.worker_binding.started,job['ticket']))
        self.register(job)
        return ref

    def register(self, job):
        greeting = dispatch.startup_prompt(self.root,job['receipt'])
        event = ({'type':'event_msg','payload':{'type':'user_message','message':greeting}} if self.worker_binding.kind=='codex'
                 else {'type':'user','sessionId':'worker','message':{'content':greeting}})
        Path(self.worker_binding.history).write_text(json.dumps(event)+'\n')
        return dispatch.register_worker(self.store.conn,self.root,job['receipt'])

    def approve_native_plan(self, job):
        pane = dict(workspace_id=self.parent.workspace, tab_id='tab', pane_id='pane',
                    terminal_id='term2', cwd=str(self.root))
        args = Namespace(ticket=job['ticket'], question=False, model='fixture-model', effort='high')
        with patch.object(dispatch,'herdr',return_value={'tab':pane,'root_pane':pane}), \
                patch.object(dispatch.subprocess,'run'):
            dispatch.review(self.conn,self.root,args,'Prepare a proposal for the selected task.')
        return dispatch.selected_job(self.conn,job['ticket'])

    def review_base(self):
        if not (self.root / '.git').exists():
            def git(*args):
                return subprocess.check_output(['git', '-c', 'core.hooksPath=/dev/null',
                                                '-C', str(self.root), *args], text=True)

            git('init', '-q')
            (self.root / '.git/info/exclude').write_text('*\n!/README.md\n')
            readme = self.root / 'README.md'
            readme.write_text('Old example\n')
            git('add', 'README.md')
            git('-c', 'user.name=Review fixture', '-c', 'user.email=fixture@example.invalid',
                'commit', '-qm', 'Disposable review base')
            readme.write_text('Verified example\n')
            from left_undone import methods
            methods.install_initial(self.root, Path(methods.__file__).with_name('methods_data'))
        return 'HEAD'

    @staticmethod
    def review_evidence(report):
        return {axis: {key: dict(status='proved', source='diff', quote='+Verified example',
                                 reason='Verified example from the disposable README fixture.')
                       for key in criteria} for axis, criteria in report['axes'].items()}

    def review_token(self, job, binding=None):
        conn = self.store.conn
        binding = binding or self.parent
        row = next(r for r in dispatch.records(conn, binding.key) if r['item'] == job['item'])
        with (patch.object(dispatch, 'send'), patch.object(dispatch.manual_review, 'Analyzer') as analyzer):
            analyzer.return_value.request.side_effect = lambda payload, **_: self.review_evidence(payload)
            report = dispatch.request_verdict(conn, binding, self.root, row['dispatch_id'], row['attempt'],
                                              base=self.review_base())
        token, = conn.execute('SELECT token FROM dispatch_reviews WHERE dispatch=?', (job['ticket'],)).fetchone()
        if report['material']['result']['kind'] == 'done':
            dispatch.save_verdict(conn, token, 'review', self.review_evidence(report))
        return token


class DispatchFixture(SimulatedTransport, unittest.TestCase):
    kind = 'codex'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.parent = Binding(self.kind,'parent',str(self.root/'account'),'w1:p1','term1','w1','history',1,'start')
        self.simulate_callers()
        self.store = Store(self.root/'state.db',self.parent.key)
        self.addCleanup(self.store.close)
        self.store.add('task','Inspect README')
        self.store.toggle(self.store.items()[0]['id'])
        self.conn = self.store.conn
        dispatch.setup(self.conn)
        methods.install_initial(self.root, methods.DATA)
        live = {'workspace_id':'w1','foreground_cwd':str(self.root)}
        verify = patch.object(dispatch,'verify',return_value=live)
        project = patch.object(dispatch,'project_root',return_value=self.root)
        project.start()
        self.addCleanup(project.stop)
        verify.start()
        self.addCleanup(verify.stop)
        with patch.object(dispatch,'send') as send:
            dispatch.request(self.store,self.parent,self.root)
        prompt=send.call_args.args[1]
        self.assertIn('Choose model and effort per ticket',prompt)
        self.assertIn('herdr pane read PANE --source visible',prompt)
        self.assertIn('--effort low · medium · high',prompt)
        self.assertIn('WEAKEST model',prompt)
        self.job = self.conn.execute('SELECT * FROM dispatches').fetchone()
        self.args = Namespace(ticket=self.job['ticket'],question=False,model='chosen-model',effort='high')

    def check_worker_launch(self, options, account_var):
        pane = dict(workspace_id='w1',tab_id='tab',pane_id='pane',cwd=str(self.root),terminal_id='term2')
        with patch.object(dispatch,'herdr',return_value={'tab':pane,'root_pane':pane}) as api, patch.object(dispatch.subprocess,'run') as run:
            result=dispatch.review(self.conn,self.root,self.args,'Check README')
            self.assertEqual(result['tab'],'tab')
            self.assertEqual(api.call_args.args[:6],('tab','create','--workspace','w1','--cwd',str(self.root)))
            with self.assertRaises(ValueError):
                dispatch.review(self.conn,self.root,self.args,'Duplicate')
            self.assertEqual(run.call_count,1)
        stamp = dispatch.process_stamp
        def process_start(pid):
            return (os.getpid(),'worker-start') if pid == self.worker_binding.pid else stamp(pid)
        def registration_turn():
            # Provider receives the bootstrap on argv. Its first tool call returns
            # the actual brief to that turn only after the parent recorded the child.
            brief = self.register(self.job)
            self.assertIn('Check README', brief)
            self.assertIn(dispatch.callback(self.root, 'dispatch-report', self.job['receipt']), brief)
            return 0
        with patch.object(dispatch,'herdr',return_value={'pane':pane, 'process_info':{'foreground_processes':[{'pid':os.getpid()}]}}), patch.object(Path,'cwd',return_value=self.root), \
             patch.dict(dispatch.os.environ,{'HERDR_PANE_ID':'pane'}), patch.object(dispatch,'process_stamp',side_effect=process_start), \
             patch.object(dispatch.subprocess,'Popen') as run:
            proc = run.return_value.__enter__.return_value
            proc.pid, proc.wait.side_effect = self.worker_binding.pid, registration_turn
            dispatch.worker(self.conn,self.root,self.job['receipt'])
        argv=run.call_args.args[0]
        self.assertEqual(argv[:-1], [self.kind, '--model', 'chosen-model', *options, '--'])
        self.assertEqual(run.call_args.kwargs['env'][account_var], self.parent.account)
        self.assertIn(dispatch.callback(self.root, 'dispatch-register', self.job['receipt']), argv[-1])
        self.assertNotIn('Check README',argv[-1])
        self.assertNotIn('Inspect README',argv[-1])
        self.assertEqual(run.call_args.kwargs['cwd'],str(self.root))
        self.assertEqual(dispatch.records(self.conn,self.parent.key)[0]['state'],'stopped')
        self.assertEqual(len(self.store.items()),1)


class ClaudeDispatchTests(DispatchFixture):
    kind = 'claude'

    def test_claude_worker_launch(self):
        self.check_worker_launch(['--effort', 'high', '--permission-mode', 'bypassPermissions'],
                                 'CLAUDE_CONFIG_DIR')

    def test_default_claude_account_launches_without_config_dir(self):
        # CLAUDE_CONFIG_DIR=~/.claude would switch Claude to ~/.claude/.claude.json.
        from left_undone import runtime
        home=Path(self.root)/'home';(home/'.claude').mkdir(parents=True)
        with patch.object(runtime.Path,'home',return_value=home):
            self.assertEqual(runtime.account_variable('claude',str(home/'.claude')),('CLAUDE_CONFIG_DIR',None))
            self.assertEqual(runtime.account_variable('claude','/other'),('CLAUDE_CONFIG_DIR','/other'))
            self.assertEqual(runtime.account_variable('codex',str(home/'.codex')),('CODEX_HOME',str(home/'.codex')))
        pane = dict(workspace_id='w1',tab_id='tab',pane_id='pane',cwd=str(self.root),terminal_id='term2')
        with patch.object(dispatch,'herdr',return_value={'tab':pane,'root_pane':pane}), patch.object(dispatch.subprocess,'run'):
            dispatch.review(self.conn,self.root,self.args,'Check README')
        with patch.object(dispatch,'herdr',return_value={'pane':pane, 'process_info':{'foreground_processes':[{'pid':os.getpid()}]}}), patch.object(Path,'cwd',return_value=self.root), \
             patch.dict(dispatch.os.environ,{'HERDR_PANE_ID':'pane','CLAUDE_CONFIG_DIR':'/stale'}), \
             patch.object(dispatch,'account_variable',return_value=('CLAUDE_CONFIG_DIR',None)), \
             patch.object(dispatch.subprocess,'Popen') as run:
            proc = run.return_value.__enter__.return_value
            proc.pid, proc.wait.return_value = os.getpid(), 0
            dispatch.worker(self.conn,self.root,self.job['receipt'])
        self.assertNotIn('CLAUDE_CONFIG_DIR',run.call_args.kwargs['env'])


class DispatchTests(DispatchFixture):
    def test_cancel_after_frozen_wrapper_allows_fresh_dispatch_with_tab_present(self):
        pane = dict(workspace_id='w1',tab_id='tab',pane_id='pane',cwd=str(self.root),terminal_id='term2')
        live = dict(tab=pane, root_pane=pane, pane=pane, panes=[pane],
                    process_info={'foreground_processes':[{'pid':os.getpid()}]})
        with patch.object(dispatch,'herdr',return_value=live), patch.object(dispatch.subprocess,'run'), patch.object(Path,'cwd',return_value=self.root):
            dispatch.review(self.conn,self.root,self.args,'Original approval')
            cp = dispatch.work_state.freeze(self.conn,main=self.parent.key)
            with patch.dict(os.environ,{'HERDR_PANE_ID':'pane'}), self.assertRaises(dispatch.work_state.AssignmentFrozen):
                dispatch.worker(self.conn,self.root,self.job['receipt'])
            dispatch.work_state.cancel_transfer(self.conn,cp,main=self.parent.key)
            dispatch.check_tabs(self.conn,self.parent.key,'w1')
            old = dispatch.selected_job(self.conn,self.job['ticket'])
            self.assertEqual((old['state'],old['pane']),('stopped','pane'))
            self.assertTrue(old['summary'])
            self.assertTrue(self.store.items()[0]['selected'])
            with self.assertRaises(ValueError):
                dispatch.review(self.conn,self.root,self.args,'Stale approval')
            with patch.object(dispatch,'send'):
                dispatch.request(self.store,self.parent,self.root)
            fresh, = self.conn.execute("SELECT ticket FROM dispatches WHERE state='review'").fetchone()
            self.assertNotEqual(fresh,self.args.ticket)
            self.args.ticket = fresh
            self.assertEqual(dispatch.review(self.conn,self.root,self.args,'Fresh approval')['pane'],'pane')

    def test_codex_worker_launch(self):
        self.check_worker_launch(['--no-daemon', '-c', 'model_reasoning_effort="high"',
                                  '--dangerously-bypass-approvals-and-sandbox'], 'CODEX_HOME')

    def test_question_and_missing_effort_do_not_create_tabs(self):
        with patch.object(dispatch,'herdr') as api:
            self.args.question=True
            dispatch.review(self.conn,self.root,self.args,'Which file?')
            self.args.question=False
            self.args.effort=None
            with self.assertRaises(ValueError):
                dispatch.review(self.conn,self.root,self.args,'Read the file')
            api.assert_not_called()
        self.assertEqual(dispatch.records(self.conn,self.parent.key)[0]['summary'],'Which file?')
        self.assertEqual(dispatch.records(self.conn,'another session'),[])

    def test_worker_can_report_blocker_then_completion_only_to_origin(self):
        self.start_worker()
        with self.assertRaises(ValueError):
            dispatch.report(self.conn,self.job['ticket'],'done','Wrong callback')
        dispatch.report(self.conn,self.job['receipt'],'blocked','Need approval')
        self.assertEqual(len(self.store.items()),1)
        dispatch.report(self.conn,self.job['receipt'],'done','Read and checked README',previous_result=1)
        dispatch.report(self.conn,self.job['receipt'],'done','Read and checked README',previous_result=1)
        self.assertEqual(len(self.store.items()),1)
        token = self.review_token(self.job)
        dispatch.save_verdict(self.conn, token, 'done', 'README command verified')
        self.assertEqual(self.store.items(),[])
        self.assertEqual(dispatch.records(self.conn,self.parent.key)[0]['summary'],'Read and checked README')

    def test_changed_task_blocks_launch_and_duplicate_click_creates_no_request(self):
        with patch.object(dispatch,'send') as send:
            with self.assertRaises(ValueError):
                dispatch.request(self.store,self.parent,self.root)
            send.assert_not_called()
        with self.conn:
            self.conn.execute("UPDATE items SET text='Changed requirement'")
        with patch.object(dispatch,'herdr') as api, self.assertRaises(ValueError):
            dispatch.review(self.conn,self.root,self.args,'Brief')
        api.assert_not_called()


class PlanningDispatchTests(DispatchFixture):
    def setUp(self):
        super().setUp()
        self.conn.execute("UPDATE dispatches SET state='stopped'")
        self.conn.commit()
        with patch.object(dispatch, 'send') as send:
            dispatch.request(self.store, self.parent, self.root, plan=True)
        self.assertIn('plan only', send.call_args.args[1])
        self.assertIn('STRONGEST model', send.call_args.args[1])
        self.job = self.conn.execute('SELECT * FROM dispatches WHERE plan=1').fetchone()

    def test_planner_registration_waits_for_child_exec_environment(self):
        ref = dispatch.work_state.current_ref(self.conn,self.job['ticket'])
        env = {'CODEX_HOME':self.parent.account,'LEFT_UNDONE_PLAN_INSTANCE':'fixture'}
        with subprocess.Popen(['/usr/bin/cat'],env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as child:
            real_read = Path.read_bytes
            reads = []
            def during_exec(path):
                if path == Path('/proc')/str(child.pid)/'environ':
                    reads.append(path)
                    if len(reads) == 1:
                        return b'PATH=/fixture-before-exec\0'
                return real_read(path)
            with patch.object(Path,'read_bytes',during_exec):
                actor = dispatch.register_planner(self.conn,ref,child,self.parent,'fixture')
            self.assertTrue(actor.startswith('child:'))
            self.assertGreaterEqual(len(reads),2)
            with self.assertRaises(ValueError):
                dispatch.register_planner(self.conn,ref,child,replace(self.parent,account='/wrong-account'),'fixture')

    def test_registered_planner_can_finish_and_notify_after_freeze(self):
        pane = dict(workspace_id='w1', tab_id='tab', pane_id='pane', terminal_id='term2')
        self.job = self.approve_native_plan(self.job)
        checkpoints = []
        def plan(kind, job, env, status, *, on_child):
            with subprocess.Popen(['/usr/bin/cat'], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
                on_child(child)
                checkpoints.append(dispatch.work_state.freeze(self.conn, main=self.parent.key))
                status('Which format?')
                status('Need file type')
                status('')
                child.communicate()
            return 'Checked plan'
        with patch.object(dispatch,'herdr',return_value={'pane':pane,'process_info':{'foreground_processes':[{'pid':os.getpid()}]}}), \
             patch.object(Path,'cwd',return_value=self.root), patch.dict(os.environ,{'HERDR_PANE_ID':'pane'}), \
             patch.object(dispatch.dispatch_plan,'run',side_effect=plan), patch('builtins.print'):
            dispatch.worker(self.conn,self.root,self.job['receipt'])
        delta = dispatch.work_state.changes_since(self.conn, checkpoints[0])
        self.assertEqual([(e['job']['state'],e['job']['summary']) for e in delta if e['kind']=='dispatch'],
                         [('blocked','Which format?'), ('blocked','Need file type'), ('running',''), ('planned','Checked plan')])
        self.assertEqual([(e['outcome'],e['result']) for e in delta if e['kind']=='result'], [('planned','Checked plan')])
        self.assertEqual(self.conn.execute('SELECT count(*) FROM dispatch_notifications WHERE work=?',
                                           (self.job['ticket'],)).fetchone()[0],1)
        self.assertEqual(dispatch.records(self.conn,self.parent.key,latest=True)[0]['delivery'],'pending')

    def test_plan_report_keeps_selection_and_next_execution_receives_plan(self):
        pane = dict(workspace_id='w1', tab_id='tab', pane_id='pane', terminal_id='term2')
        self.job = self.approve_native_plan(self.job)
        def native_plan(kind, job, env, status, *, on_child):
            with subprocess.Popen([sys.executable, '-c', 'input(); print("1. Inspect README")'],
                                  env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
                on_child(child)
                return child.communicate('go')[0].strip()

        with patch.object(dispatch, 'herdr', return_value={'pane':pane, 'process_info':{'foreground_processes':[{'pid':os.getpid()}]}}), \
                patch.object(Path, 'cwd', return_value=self.root), \
                patch.dict(dispatch.os.environ, {'HERDR_PANE_ID': 'pane'}), \
                patch.object(dispatch.dispatch_plan, 'run', side_effect=native_plan) as planner, \
                patch('builtins.print'):
            dispatch.worker(self.conn, self.root, self.job['receipt'])
        self.assertEqual(planner.call_args.args[0], 'codex')
        self.assertEqual(dispatch.records(self.conn, self.parent.key)[0]['state'], 'planned')
        self.assertTrue(self.store.items()[0]['selected'])
        with patch.object(dispatch, 'send') as send:
            dispatch.request(self.store, self.parent, self.root)
        self.assertIn('1. Inspect README', send.call_args.args[1])

    def test_completion_callback_cannot_execute_a_planning_ticket(self):
        with self.conn:
            self.conn.execute("UPDATE dispatches SET state='running' WHERE plan=1")
        with self.assertRaises(ValueError):
            dispatch.report(self.conn, self.job['receipt'], 'done', 'Accidental completion')
        self.store.done([self.job['item']])
        with self.assertRaises(ValueError):
            dispatch.report(self.conn, self.job['receipt'], 'planned', 'Late plan')
        self.assertEqual(len(self.store.items()), 1)

    def test_claude_question_without_native_plan_is_reported_as_failure(self):
        response = Mock(returncode=0)
        response.communicate.return_value = (json.dumps({'result': 'Which runner should I use?'}), None)
        with patch.object(dispatch.dispatch_plan.subprocess, 'Popen') as cli, \
                self.assertRaisesRegex(RuntimeError, 'Which runner'):
            cli.return_value.__enter__.return_value = response
            dispatch.dispatch_plan.run('claude', self.job, {}, Mock())
        argv = cli.call_args.args[0]
        self.assertEqual(argv[argv.index('--permission-mode') + 1], 'plan')
        self.assertFalse(list(self.root.glob('.left-undone-plan-*')))

    def test_codex_native_question_is_shown_in_tab_and_panel_before_plan(self):
        from io import StringIO

        events = [
            {'id': 1, 'result': {}}, {'id': 2, 'result': {'thread': {'id': 'thread'}}},
            {'id': 3, 'result': {'turn': {'id': 'turn'}}},
            {'id': 4, 'method': 'item/tool/requestUserInput', 'params': {'turnId': 'turn',
             'questions': [{'id': 'runner', 'question': 'Which runner?', 'options': []}]}},
            {'method': 'item/completed', 'params': {'turnId': 'turn', 'item': {'type': 'plan', 'text': 'Use pytest'}}},
            {'method': 'turn/completed', 'params': {'turn': {'id': 'turn', 'status': 'completed'}}},
        ]
        proc = Mock(stdout=StringIO('\n'.join(map(json.dumps, events))))
        env = {}
        question_status = Mock()
        with patch.object(dispatch.dispatch_plan.subprocess, 'Popen', return_value=proc), \
                patch('builtins.input', return_value='pytest'), patch('builtins.print'):
            plan = dispatch.dispatch_plan.run('codex', self.job, env, question_status)
        self.assertEqual(plan, 'Use pytest')
        self.assertEqual([c.args for c in question_status.call_args_list], [('Which runner?',), ('',)])
        messages = [json.loads(c.args[0]) for c in proc.stdin.write.call_args_list]
        turn = next(m for m in messages if m.get('method') == 'turn/start')
        self.assertEqual(turn['params']['collaborationMode']['mode'], 'plan')
        self.assertEqual(messages[-1]['result']['answers']['runner'], {'answers': ['pytest']})


    def test_proposal_codex_refuses_configured_mcp_before_turn(self):
        from io import StringIO
        events = [{'id':1,'result':{}},{'id':2,'result':{'thread':{'id':'test'}}},
                  {'id':4,'result':{'data':[{'name':'unexpected'}],'nextCursor':None}}]
        proc = Mock(stdout=StringIO('\n'.join(map(json.dumps,events))))
        with patch.object(dispatch.dispatch_plan.subprocess,'Popen',return_value=proc), self.assertRaisesRegex(ValueError,'MCP'):
            dispatch.dispatch_plan.run('codex',dict(self.job,proposal=True),{},Mock(),on_child=Mock())
        sent = [json.loads(call.args[0]) for call in proc.stdin.write.call_args_list]
        self.assertNotIn('turn/start',[msg['method'] for msg in sent])
        thread = next(msg['params'] for msg in sent if msg['method']=='thread/start')
        self.assertTrue(thread['ephemeral']); self.assertEqual(thread['environments'],[])

    def test_proposal_claude_question_is_not_a_publishable_spec(self):
        response = Mock(returncode=0)
        response.poll.return_value = 0
        response.communicate.return_value = (json.dumps({'structured_output':{'kind':'question','text':'Why?'}}),None)
        with patch.object(dispatch.dispatch_plan.subprocess,'Popen') as cli, self.assertRaisesRegex(dispatch.dispatch_plan.Clarification,'Why'):
            cli.return_value.__enter__.return_value = response
            dispatch.dispatch_plan.run('claude',dict(self.job,proposal=True),{},Mock(),on_child=Mock())
        argv = cli.call_args.args[0]
        self.assertIn('--strict-mcp-config',argv); self.assertEqual(argv[argv.index('--tools')+1],'')


class TaskVerdictTests(DispatchFixture):
    def setUp(self):
        super().setUp()
        with self.conn:
            self.conn.execute("UPDATE dispatches SET brief='Check the documented command'")
        self.start_worker()
        dispatch.report(self.conn, self.job['receipt'], 'blocked', 'Command is missing')
        self.row = dispatch.records(self.conn, self.parent.key)[0]

    def test_review_reaches_origin_and_preserves_original_report_and_item(self):
        from dataclasses import replace
        with patch.object(dispatch, 'send') as send:
            with self.assertRaises(ValueError):
                dispatch.request_verdict(self.conn, replace(self.parent, session='other'), self.root,
                                        self.row['dispatch_id'], 0, base=self.review_base())
            send.assert_not_called()
            dispatch.request_verdict(self.conn, self.parent, self.root, self.row['dispatch_id'], 0,
                                     base=self.review_base())
            with self.assertRaises(ValueError):
                dispatch.request_verdict(self.conn, self.parent, self.root, self.row['dispatch_id'], 0,
                                         base=self.review_base())
        send.assert_called_once()
        binding, prompt = send.call_args.args
        self.assertEqual(binding, self.parent)
        for value in ('Two-axis review', f"ticket #{self.row['item']}", '--outcome context', 'dispatch-verdict'):
            self.assertIn(value, prompt)
        token = self.conn.execute('SELECT token FROM dispatch_reviews').fetchone()[0]
        with patch.dict(dispatch.os.environ, {'HERDR_PANE_ID': self.parent.pane, 'CODEX_THREAD_ID': self.parent.session}):
            context = dispatch.save_verdict(self.conn, token, 'context', None)
            self.assertIn('Inspect README', context['material']['contract']['objectives'])
            self.assertEqual(context['material']['contract']['brief'], 'Check the documented command')
            self.assertEqual(context['material']['result']['result'], 'Command is missing')
            dispatch.save_verdict(self.conn, token, 'not-done', 'The command is missing.')
            dispatch.save_verdict(self.conn, token, 'not-done', 'The command is missing.')
        row = dispatch.records(self.conn, self.parent.key)[0]
        self.assertEqual((row['verdict'], row['reason'], row['summary']), ('not-done', 'The command is missing.', 'Command is missing'))
        self.assertEqual(len(self.store.items()), 1)
        self.assertFalse(dispatch.records(self.conn, 'other'))
        dispatch.report(self.conn, self.job['receipt'], 'done', 'Command added', previous_result=1)
        self.assertIsNone(dispatch.records(self.conn, self.parent.key)[0]['verdict'])
        with self.assertRaises(ValueError):
            dispatch.save_verdict(self.conn, token, 'done', 'Obsolete callback')

    def test_busy_source_and_uncertain_retry_never_change_the_worker_report(self):
        from left_undone.runtime import AgentBusy
        args = self.conn, self.parent, self.root, self.row['dispatch_id']
        base = self.review_base()
        with patch.object(dispatch, 'verify', side_effect=AgentBusy('busy')), patch.object(dispatch, 'send') as send:
            with self.assertRaises(AgentBusy):
                dispatch.request_verdict(*args, 0, base=base)
            send.assert_not_called()
        def uncertain(binding, prompt, *, before_submit):
            before_submit()
            raise RuntimeError('unconfirmed')

        with patch.object(dispatch, 'send', side_effect=uncertain):
            with self.assertRaisesRegex(RuntimeError, 'unconfirmed'):
                dispatch.request_verdict(*args, 0, base=base)
        pending = dispatch.records(self.conn,self.parent.key)[0]
        self.assertEqual(pending['reason'],'unconfirmed')
        old = self.conn.execute('SELECT token FROM dispatch_reviews').fetchone()[0]
        with patch.object(dispatch,'send'):
            dispatch.request_verdict(*args, pending['attempt'], base=base)
        new = self.conn.execute('SELECT token FROM dispatch_reviews').fetchone()[0]
        with self.assertRaises(ValueError):
            dispatch.save_verdict(self.conn,old,'done','Late result')
        with patch.dict(dispatch.os.environ,{'HERDR_PANE_ID':'different-pane'}), self.assertRaises(ValueError):
            dispatch.save_verdict(self.conn,new,'done','Wrong caller')
        with patch.dict(dispatch.os.environ,{'HERDR_PANE_ID':self.parent.pane,'CODEX_THREAD_ID':self.parent.session}):
            with self.assertRaises(ValueError):
                dispatch.save_verdict(self.conn,new,'done','The command is in the file.')
            dispatch.save_verdict(self.conn,new,'not-done','The reported blocker still applies.')
        self.assertEqual(dispatch.records(self.conn,self.parent.key)[0]['summary'], 'Command is missing')


class MultipleDispatchTests(SimulatedTransport, unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.parent = Binding('codex','parent',str(self.root/'account'),'w1:p1','term1','w1','history',1,'start')
        self.simulate_callers()
        self.store = Store(self.root/'state.db',self.parent.key)
        self.addCleanup(self.store.close)
        for text in ('Fix paging','Fix close','Fix monitor'):
            self.store.add('task',text)
        for item in self.store.items():
            self.store.toggle(item['id'])
        dispatch.setup(self.store.conn)
        methods.install_initial(self.root, methods.DATA)
        for target,value in ((dispatch,'verify'),(dispatch,'project_root')):
            patcher = patch.object(target,value,return_value={'workspace_id':'w1','foreground_cwd':str(self.root)}
                                   if value=='verify' else self.root)
            patcher.start();self.addCleanup(patcher.stop)

    def jobs(self):
        return self.store.conn.execute('SELECT * FROM dispatches ORDER BY rowid').fetchall()

    def test_separate_creates_one_ticket_per_task_in_a_single_send(self):
        with patch.object(dispatch,'send') as send:
            message = dispatch.request(self.store,self.parent,self.root)
        jobs = self.jobs()
        self.assertEqual(len(jobs),3)
        self.assertEqual(send.call_count,1)
        prompt = send.call_args.args[1]
        for job in jobs:
            self.assertEqual(len(dispatch.members(job)),1)
            self.assertIn(dispatch.callback(self.root,'dispatch',job['ticket']),prompt)
        self.assertIn('3 tickets',prompt);self.assertIn('3 calls',prompt)
        self.assertIn('3',message)
        with patch.object(dispatch,'send'), self.assertRaises(ValueError):
            dispatch.request(self.store,self.parent,self.root,together=True)

    def test_together_accepts_only_proven_members(self):
        with patch.object(dispatch,'send') as send:
            dispatch.request(self.store,self.parent,self.root,together=True)
        job, = self.jobs()
        self.assertEqual([text for _,text in dispatch.members(job)],['Fix paging','Fix close','Fix monitor'])
        self.assertIn('TOGETHER to one worker',send.call_args.args[1])
        self.start_worker(job)
        dispatch.report(self.store.conn,job['receipt'],'done','All three fixed')
        ids = [i['id'] for i in self.store.items()]
        self.assertEqual(len(ids), 3)
        token = self.review_token(job)
        with self.assertRaises(ValueError):
            dispatch.save_verdict(self.store.conn, token, 'done', 'Ambiguous group')
        dispatch.save_verdict(self.store.conn, token, 'done', 'Paging verified', accepted=[ids[0]])
        self.assertEqual([i['id'] for i in self.store.items()], ids[1:])

    def test_partial_acceptance_survives_source_reuse_and_worker_exit_before_rejection(self):
        from left_undone.projects import ProjectStore
        with patch.object(dispatch,'send'):
            dispatch.request(self.store,self.parent,self.root,together=True)
        job, = self.jobs()
        self.start_worker(job)
        conn = self.store.conn
        dispatch.report(conn,job['receipt'],'done','Worker report')
        first, second, third = self.store.items()
        dispatch.save_verdict(conn,self.review_token(job),'done','Paging verified',accepted=[first['id']])
        change = dict(source=first['source'],text='Different requirement',status='pending')
        self.store.commit_line({},[dict(kind='upsert',id='changed-subject',tasks=[change])],{})
        project = ProjectStore(self.root/'state.db',self.parent.key,self.root)
        self.addCleanup(project.close)
        history, = project.history_items()
        self.assertEqual((history['text'],history['closure_evidence']),('Fix paging','Paging verified'))
        remaining = self.store.items()
        self.assertEqual([r['text'] for r in remaining], ['Fix close','Fix monitor','Different requirement'])
        dispatch.worker_exited(conn,job['ticket'])
        dispatch.save_verdict(conn,self.review_token(job),'not-done','Still missing close and monitor')
        with patch.object(dispatch,'send'):
            dispatch.request(self.store,self.parent,self.root,together=True)
        replacement = self.jobs()[-1]
        self.assertEqual([i for i,_ in dispatch.members(replacement)], [second['id'],third['id']])
        self.assertEqual(len(project.history_items()),1)

    def test_public_partial_verdict_replays_canonical_subset(self):
        from left_undone import work_state
        with patch.object(dispatch,'send'):
            dispatch.request(self.store,self.parent,self.root,together=True)
        job, = self.jobs()
        self.start_worker(job)
        conn = self.store.conn
        dispatch.report(conn,job['receipt'],'done','Worker report')
        ref = work_state.ResultRef(work_state.current_ref(conn,job['ticket']),1)
        first, second, third = (item['id'] for item in self.store.items())
        for accepted in ((second,first),(first,second)):
            work_state.verdict(conn,ref,main=self.parent.key,accepted=accepted,reason='Verified pair')
        self.assertEqual([r['id'] for r in self.store.items()],[third])
        self.assertEqual(conn.execute("SELECT count(*) FROM work_events WHERE kind='verdict'").fetchone()[0],1)
        work_state.verdict(conn,ref,main=self.parent.key,accepted=(third,),reason='Verified last')
        work_state.verdict(conn,ref,main=self.parent.key,accepted=(first,second),reason='Verified pair')
        self.assertEqual(conn.execute("SELECT count(*) FROM work_events WHERE kind='verdict'").fetchone()[0],2)

    def test_together_stops_when_any_task_changed(self):
        with patch.object(dispatch,'send'):
            dispatch.request(self.store,self.parent,self.root,together=True)
        job, = self.jobs()
        self.start_worker(job)
        first = self.store.items()[0]['id']
        self.store.conn.execute('UPDATE items SET text=? WHERE id=?',('Changed',first))
        self.store.conn.commit()
        with self.assertRaises(ValueError):
            dispatch.report(self.store.conn,job['receipt'],'done','Done')
        self.assertEqual(dispatch.records(self.store.conn,self.parent.key)[0]['state'],'stopped')
        self.assertEqual(len(self.store.items()),3)
