"""Dispatch via the existing controller, with verified transport simulated."""
from argparse import Namespace
from dataclasses import asdict, replace
import json
import os
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from left_undone import actions, dispatch, manual_review, methods, work_state as ws
from left_undone.projects import ProjectStore
from left_undone.runtime import Binding


class OrchestrationDispatchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.project = self.root / 'project'
        self.root = self.root / 'state'
        self.project.mkdir()
        self.root.mkdir()
        (self.project / 'spec.md').write_text('# Approved spec\n')
        self.main = Binding('codex', 'main', str(self.root / 'account'), 'pane', 'term',
                            'workspace', str(self.root / 'history'), 123, 'start')
        Path(self.main.history).touch()
        self.store = ProjectStore(self.root / 'state.db', self.main.key, self.project)
        self.addCleanup(self.store.close)
        self.conn = self.store.conn
        self.bundle = methods.install_initial(self.root, methods.DATA)
        self.start_patch(dispatch, 'verify', return_value={
            'workspace_id': self.main.workspace, 'cwd': str(self.project)})
        self.start_patch(dispatch, 'project_root', return_value=self.project)
        self.start_patch(dispatch, 'verify_caller')
        self.prompts = []
        self.start_patch(dispatch, 'send', side_effect=self.capture_prompt)
        self.pane = dict(workspace_id=self.main.workspace, tab_id='tab', pane_id='worker-pane',
                         terminal_id='worker-term', cwd=str(self.project))
        self.tabs = self.start_patch(dispatch, 'herdr', return_value={'tab': self.pane, 'root_pane': self.pane})
        self.pane_run = self.start_patch(dispatch.subprocess, 'run')

    def capture_prompt(self, binding, prompt, *, before_submit):
        before_submit()
        self.prompts.append(prompt)

    def start_patch(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def publish(self, *tickets):
        draft = actions.prepare(self.root, self.main, 'to-tickets',
                                ({'kind': 'document', 'path': 'spec.md'},))
        with self.conn:
            self.conn.execute("UPDATE planning_drafts SET state='running',actor='fixture' WHERE draft=?",
                              (draft.draft_id,))
        actions.receive(self.conn, draft, json.dumps(tickets), actor='fixture')
        return ws.publish_tickets(self.conn, draft, tickets, approval_revision=draft.revision, main=self.main.key)

    def ticket(self, name, blockers=()):
        return dict(id=name, outcome=f'Observe {name}', criteria=[f'Verify {name}'],
                    spec='spec.md', blockers=list(blockers))

    def test_mature_task_enters_dispatch_without_mandatory_p(self):
        (ref,) = self.publish(self.ticket('T01'))
        self.store.toggle(ref.item_id)

        try:
            dispatch.request(self.store, self.main, self.root)
        except ws.StaleWork as error:
            self.fail(f'Approved frontier work must be dispatchable directly: {error}')
        job = self.conn.execute('SELECT * FROM dispatches').fetchone()
        self.assertEqual(job['ticket'], ref.work_id)
        self.assertFalse(job['plan'])
        self.assertIn('Verify T01', self.prompts[-1])
        self.assertEqual(self.tabs.call_count, 0)
        cmd = Namespace(ticket=job['ticket'], question=False, model='fixture-model', effort='high')
        dispatch.review(self.conn, self.root, cmd, 'Run approved checks and report their output.')
        self.assertEqual(self.tabs.call_count, 1)


    def request(self, **options):
        dispatch.request(self.store, self.main, self.root, **options)
        return self.conn.execute('SELECT * FROM dispatches ORDER BY rowid DESC LIMIT 1').fetchone()

    def review(self, job):
        args = Namespace(ticket=job['ticket'], question=False, model='fixture-model', effort='high')
        dispatch.review(self.conn, self.root, args, 'Check the approved objectives.')
        return dispatch.selected_job(self.conn, job['ticket'])

    def delivery(self, job):
        ref = dispatch.begin_attempt(self.conn, job, job['receipt'])
        with self.conn:
            self.conn.execute("UPDATE work_jobs SET actor='fixture-worker' WHERE work=?", (ref.work_id,))
        return ws.record_result(self.conn, ref, 'Observed the approved outcome.', actor='fixture-worker')

    def test_prepared_launch_rechecks_dependency_owner_and_contract(self):
        blocker, child = self.publish(self.ticket('T01'), self.ticket('T02', ('T01',)))
        self.store.toggle(blocker.item_id)
        result = self.delivery(self.review(self.request()))
        ws.verdict(self.conn, result, main=self.main.key, accepted=(blocker.item_id,), reason='Evidence checked.')
        self.store.toggle(child.item_id)
        prepared = self.request()

        # Change after preparation, at the last verified source lookup.
        def invalidate_dependency(_):
            with self.conn:
                self.conn.execute('UPDATE work_jobs SET attempt=attempt+1 WHERE work=?', (blocker.work_id,))
            return str(self.project)

        baseline = self.pane_run.call_count
        with patch.object(dispatch, 'source_cwd', side_effect=invalidate_dependency), self.assertRaises(ws.StaleWork):
            self.review(prepared)
        launches_when_dependency_changes = self.pane_run.call_count - baseline
        self.assertEqual(launches_when_dependency_changes, 0)

    def test_native_plan_preserves_pin_and_emits_ready_event(self):
        self.store.add('manual', 'Inspect README')
        item = self.store.items()[0]
        self.store.toggle(item['id'])
        planner = self.review(self.request(plan=True))
        approved_plan_pin = methods.packet(self.root, 'implement-spec', bundle_sha256=self.bundle).pin

        def native_plan(kind, job, env, question_status, *, on_child):
            with subprocess.Popen(['/usr/bin/cat'], env=env, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE) as child:
                on_child(child)
                question_status('Which format?')
                question_status('')
                child.communicate()
            return '1. Inspect README using the approved format.'

        with patch.object(dispatch, 'herdr', return_value={
                'pane': self.pane, 'process_info': {'foreground_processes': [{'pid': os.getpid()}]}}),                 patch.object(Path, 'cwd', return_value=self.project),                 patch.dict(os.environ, {'HERDR_PANE_ID': self.pane['pane_id']}),                 patch.object(dispatch.dispatch_plan, 'run', side_effect=native_plan), patch('builtins.print'):
            dispatch.worker(self.conn, self.root, planner['receipt'])
        notice = self.conn.execute('SELECT * FROM dispatch_notifications WHERE work=?',
                                   (planner['ticket'],)).fetchone()
        event = dispatch.notifications.read_event(self.conn, notice, self.main.key, 1)
        self.assertEqual(event['outcome'], 'planned')
        self.assertIn('approved format', event['result'])
        self.assertEqual(event['questions'], ['Which format?'])
        self.assertEqual(event['pin'], vars(approved_plan_pin))
        self.assertTrue(self.store.items()[0]['selected'])

        (self.root / 'methods/active.json').write_text(
            json.dumps(dict(schema_version=1, bundle_sha256='0' * 64)))
        with patch.object(methods,'packet',side_effect=AssertionError('The approved packet must be reused')):
            execution = self.review(self.request())
        ref = dispatch.begin_attempt(self.conn, execution, execution['receipt'])
        pin, brief = self.conn.execute('SELECT method_pin,brief FROM work_contracts WHERE work=? AND revision=?',
                                       (ref.work_id, ref.contract_revision)).fetchone()
        worker = replace(self.main, session='fresh-worker', pane=self.pane['pane_id'])
        with patch.object(dispatch, 'registration_candidate', return_value=worker), \
                patch.object(dispatch, 'check_startup_history'):
            sent = dispatch.register_worker(self.conn, self.root, execution['receipt'])
        sent_worker_brief = Namespace(pin=methods.MethodPin(**json.loads(pin)), text=sent)
        self.assertIn(brief, sent)
        self.assertIn(approved_plan_pin.bundle_sha256, sent)
        packet = methods.packet_for_pin(self.root, approved_plan_pin)
        self.assertIn(packet.instructions, sent)
        for resource in packet.resources:
            self.assertIn(resource.content, sent)
        self.assertEqual(sent_worker_brief.pin.bundle_sha256, approved_plan_pin.bundle_sha256)
        self.assertEqual(sent_worker_brief.pin, approved_plan_pin)
        self.assertIn('Inspect README using the approved format.', sent_worker_brief.text)

    def test_together_keeps_each_objective_reviewable(self):
        first, second, dependent = self.publish(self.ticket('T01'), self.ticket('T02'),
                                                self.ticket('T03', ('T01',)))
        self.store.toggle(first.item_id)
        self.store.toggle(second.item_id)
        prepared = self.request(together=True)
        self.assertIn('Verify T01', self.prompts[-1])
        self.assertIn('Verify T02', self.prompts[-1])
        result = self.delivery(self.review(prepared))
        self.assertEqual(self.tabs.call_count, 1)
        material = ws.delivery_material(self.conn, result, main=self.main.key)
        self.assertEqual(set(material['opened']), {first.item_id, second.item_id})
        axes = manual_review.review_axes(material,{})
        self.assertTrue(any(row['item']==first.item_id and row['text']=='Verify T01'
                            for row in axes['spec'].values()))
        self.assertTrue(any(row['item']==second.item_id and row['text']=='Verify T02'
                            for row in axes['spec'].values()))
        self.assertEqual(ws.frontier(self.conn, first.scope_id), ())
        ws.verdict(self.conn, result, main=self.main.key, accepted=(first.item_id,), reason='T01 evidence checked.')
        self.assertEqual(ws.frontier(self.conn, first.scope_id), (dependent,))
        self.assertEqual(ws.delivery_material(self.conn, result, main=self.main.key)['opened'], [second.item_id])
        self.assertEqual(ws.current_ref(self.conn, first.work_id).item_id, first.item_id)
        self.assertEqual(ws.current_ref(self.conn, second.work_id).item_id, second.item_id)

        updated = ws.record_result(self.conn, result.work, 'Updated evidence for T02.', actor='fixture-worker')
        self.assertEqual(ws.frontier(self.conn, first.scope_id), (dependent,))
        ws.verdict(self.conn, updated, main=self.main.key, accepted=(), reason='T02 still needs work.')
        dispatch.worker_exited(self.conn, updated.work.work_id)
        retry = self.review(self.request())
        self.assertEqual(retry['ticket'], second.work_id)
        self.assertIn(dependent, ws.frontier(self.conn, first.scope_id))
        proof = self.conn.execute('SELECT revision,attempt,main FROM work_acceptances WHERE item=?',
                                  (first.item_id,)).fetchone()
        self.assertEqual(tuple(proof), (result.result_revision, result.work.attempt, self.main.key))
        with self.conn:
            self.conn.execute('UPDATE work_jobs SET contract=contract+1 WHERE work=?', (first.work_id,))
        self.assertNotIn(dependent, ws.frontier(self.conn, first.scope_id))

    def test_late_contract_edit_during_tab_creation_refuses_pane_run(self):
        (ref,) = self.publish(self.ticket('D01'))
        self.store.toggle(ref.item_id)
        prepared = self.request()

        def replace_contract(*_):
            with self.conn:
                self.conn.execute("UPDATE work_contracts SET brief='Unapproved scope' WHERE work=?",
                                  (ref.work_id,))
            return {'tab': self.pane, 'root_pane': self.pane}

        self.tabs.side_effect = replace_contract
        with self.assertRaises(ws.StaleWork):
            self.review(prepared)
        self.pane_run.assert_not_called()

    def test_suspended_or_changed_owner_rejects_an_already_prepared_request(self):
        (ref,) = self.publish(self.ticket('D01'))
        self.store.toggle(ref.item_id)
        prepared = self.request()
        cp = ws.freeze(self.conn, main=self.main.key)
        with self.assertRaises(ws.AssignmentFrozen):
            self.review(prepared)
        ws.cancel_transfer(self.conn, cp, main=self.main.key)
        with self.conn:
            self.conn.execute('UPDATE work_scopes SET generation=generation+1 WHERE scope=?',(ref.scope_id,))
        with self.assertRaises(ws.StaleWork):
            self.review(prepared)
        self.pane_run.assert_not_called()

    def test_definite_prelaunch_refusal_releases_graph_but_uncertain_submission_does_not(self):
        (ref,) = self.publish(self.ticket('D01'))
        self.store.toggle(ref.item_id)
        prepared = self.request()
        self.tabs.side_effect = ValueError('Transport refused allocation')
        with self.assertRaisesRegex(ValueError, 'refused allocation'):
            self.review(prepared)
        self.assertEqual(ws.frontier(self.conn, ref.scope_id)[0].work_id, ref.work_id)
        self.tabs.side_effect = None
        prepared = self.request()
        self.pane_run.side_effect = TimeoutError('No receipt from pane run')
        with self.assertRaises(TimeoutError):
            self.review(prepared)
        with self.assertRaises(ValueError):
            self.request()
        self.assertEqual(self.pane_run.call_count, 1)
        self.assertEqual(ws.frontier(self.conn, ref.scope_id), ())

    def test_main_handoff_preserves_group_links_and_the_original_partial_proof(self):
        from test_ticket_publication import TicketPublicationTests

        first, second, dependent = self.publish(self.ticket('D01'),self.ticket('D02'),
                                                self.ticket('D03',('D01',)))
        self.store.toggle(first.item_id)
        self.store.toggle(second.item_id)
        delivered = self.delivery(self.review(self.request(together=True)))
        ws.verdict(self.conn,delivered,main=self.main.key,accepted=(first.item_id,),reason='Checked D01.')
        cp = ws.freeze(self.conn,main=self.main.key)
        before = ws.operation_data(self.conn,cp)['dispatch_requests']
        material, = before
        self.assertEqual({link['work'] for link in material['links']},{first.work_id,second.work_id})
        self.assertEqual(material['snapshot']['pin']['bundle_sha256'],self.bundle)
        self.assertEqual([a['main'] for a in material['acceptances']],[self.main.key])
        successor = replace(self.main,session='successor',pane='other',pid=321)
        TicketPublicationTests.complete_handoff(self,cp,successor)
        frontier = ws.frontier(self.conn,first.scope_id)
        self.assertEqual([ref.work_id for ref in frontier],[dependent.work_id])
        self.assertEqual(frontier[0].owner_generation,2)
        self.assertEqual(ws.dispatch_lineage(self.conn,delivered.work.work_id),material)
        with self.assertRaises(ws.StaleWork):
            ws.verdict(self.conn,delivered,main=self.main.key,accepted=(second.item_id,),reason='Old Main.')

    def test_missing_planned_bundle_blocks_before_pane_launch(self):
        (ref,) = self.publish(self.ticket('D01'))
        self.store.toggle(ref.item_id)
        prepared = self.request()
        (self.root / 'methods/bundles' / self.bundle / 'manifest.json').unlink()
        with self.assertRaisesRegex(ValueError,'Cannot resolve method bundle'):
            self.review(prepared)
        self.tabs.assert_not_called()
        self.pane_run.assert_not_called()


    def test_project_spec_change_at_final_source_verification_prevents_launch(self):
        (ref,) = self.publish(self.ticket('D01'))
        self.store.toggle(ref.item_id)
        prepared = self.request()

        def edit_spec(_):
            (self.project/'spec.md').write_text('Edited since approval.')
            return str(self.project)

        with patch.object(dispatch,'source_cwd',side_effect=edit_spec), self.assertRaises(ws.StaleWork):
            self.review(prepared)
        self.tabs.assert_not_called()

    def test_stale_canonical_mapping_rejects_current_producer(self):
        first, second = self.publish(self.ticket('D01'),self.ticket('D02'))
        self.store.toggle(first.item_id)
        self.store.toggle(second.item_id)
        result = self.delivery(self.review(self.request(together=True)))
        with self.conn:
            self.conn.execute('UPDATE graph_dispatch_members SET work=? WHERE dispatch=? AND item=?',
                              (first.work_id,result.work.work_id,second.item_id))
        with self.assertRaises(ws.StaleWork):
            ws.record_result(self.conn,result.work,'Stale group callback.',actor='fixture-worker')
        revision, = self.conn.execute('SELECT revision FROM work_jobs WHERE work=?',
                                      (result.work.work_id,)).fetchone()
        self.assertEqual(revision,result.result_revision)


    def test_new_separate_intent_keeps_same_canonical_ticket_and_old_callback_is_history(self):
        (canonical,) = self.publish(self.ticket('D01'))
        self.store.toggle(canonical.item_id)
        old = self.review(self.request())
        ref = dispatch.begin_attempt(self.conn,old,old['receipt'])
        worker = replace(self.main,session='retired',pane=self.pane['pane_id'],started='worker-start',pid=456)
        with self.conn:
            self.conn.execute('UPDATE work_jobs SET actor=?,identity=?,provider_pid=?,provider_start=? WHERE work=?',
                              (worker.key,json.dumps(asdict(worker)),worker.pid,worker.started,ref.work_id))
        result = ws.record_result(self.conn,ref,'Original evidence.',actor=worker.key)
        ws.verdict(self.conn,result,main=self.main.key,accepted=(),reason='Need more proof.')
        dispatch.worker_exited(self.conn,ref.work_id)
        new = self.review(self.request())
        self.assertEqual(old['ticket'],canonical.work_id)
        self.assertNotEqual(new['ticket'],old['ticket'])
        (link,) = ws.dispatch_lineage(self.conn,new['ticket'])['links']
        self.assertEqual(link['work'],canonical.work_id)
        self.assertNotEqual(new['receipt'],old['receipt'])
        self.assertEqual(dispatch.selected_job(self.conn,old['receipt'],worker=True)['ticket'],old['ticket'])

        wrapper = dispatch.assignment_snapshot(self.conn,ref.work_id)
        lineage = {worker.pid:worker.started, wrapper['wrapper_pid']:wrapper['wrapper_start']}
        with patch.object(dispatch,'caller_lineage',return_value=lineage), self.assertRaisesRegex(ws.StaleWork,'retired'):
            dispatch.report(self.conn,old['receipt'],'done','Late old evidence.',previous_result=result.result_revision)
        old_row = next(row for row in dispatch.records(self.conn,self.main.key) if row['work_id']==old['ticket'])
        history = dispatch.report_history(self.conn,old_row['dispatch_id'],self.main.key)
        self.assertEqual([row['result'] for row in history],['Original evidence.','Late old evidence.'])
        self.assertEqual(self.store.items()[0]['status'],'open')
        self.assertIsNone(ws.current_ref(self.conn,new['ticket']).result_revision)

    def test_wrapper_rechecks_frontier_before_starting_native_provider(self):
        blocker, child = self.publish(self.ticket('A'),self.ticket('B',('A',)))
        self.store.toggle(blocker.item_id)
        result = self.delivery(self.review(self.request()))
        ws.verdict(self.conn,result,main=self.main.key,accepted=(blocker.item_id,),reason='Verified A.')
        self.store.toggle(child.item_id)
        job = self.review(self.request())
        account_variable = dispatch.account_variable

        def changed_after_attempt(*args):
            with self.conn:
                self.conn.execute('UPDATE work_jobs SET attempt=attempt+1 WHERE work=?',(blocker.work_id,))
            return account_variable(*args)

        with patch.object(dispatch,'herdr',return_value={
                'pane':self.pane,'process_info':{'foreground_processes':[{'pid':os.getpid()}]}}), \
                patch.object(Path,'cwd',return_value=self.project), \
                patch.dict(os.environ,HERDR_PANE_ID=self.pane['pane_id']), \
                patch.object(dispatch,'account_variable',side_effect=changed_after_attempt), \
                patch.object(dispatch.subprocess,'Popen') as provider, self.assertRaises(ws.StaleWork):
            dispatch.worker(self.conn,self.root,job['receipt'])
        provider.assert_not_called()


    def test_standalone_spec_declared_in_approved_brief_must_match_before_pane_run(self):
        self.store.add('manual','Inspect the existing README.')
        self.store.toggle(self.store.items()[0]['id'])
        prepared = self.request()

        def change_approved_doc(*_):
            (self.project/'spec.md').write_text('Edited while allocating the tab.')
            return {'tab':self.pane,'root_pane':self.pane}

        self.tabs.side_effect = change_approved_doc
        args = Namespace(ticket=prepared['ticket'],question=False,model='fixture-model',effort='high')
        with self.assertRaises(ws.StaleWork):
            dispatch.review(self.conn,self.root,args,'Spec: spec.md\nVerify the README.')
        self.pane_run.assert_not_called()
