"""Worker succession through Agents' controller, with disposable native transcript fixtures."""
import hashlib
import json
import os
import re
import sqlite3
import subprocess
from contextlib import ExitStack
from dataclasses import replace
from tempfile import TemporaryDirectory
from unittest import TestCase
from pathlib import Path
from unittest.mock import patch

from left_undone import actions, agents, dispatch, methods, renewal, runtime, work_state as ws
from test_dispatch import DispatchFixture


NATIVE_SEND = runtime.send
VERIFY_PARTICIPANT = renewal.verified_participant


class WorkerHandoffTests(DispatchFixture):
    def setUp(self):
        super().setUp()
        from left_undone import worker_handoff
        self.h = worker_handoff
        self.parent = replace(self.parent, history=str(self.root/'main.jsonl'))
        Path(self.parent.history).touch()
        self.ref = self.start_worker()
        self.candidate = replace(self.worker_binding, session='successor', kind='claude',
                                 pid=33, started='new', pane='other', terminal='next',
                                 history=str(self.root/'candidate.jsonl'))
        Path(self.candidate.history).touch()
        methods.install_initial(self.root, methods.DATA)
        self.prompts = []
        self.replies = {}
        self.after = lambda actor, verb: None
        self.launches = []
        self.absent = False
        self.proofs = []
        self.prior_mains = []
        for obj, name, fn in (
            (renewal, 'verified_participant', self.verified),
            (renewal, 'require_absent', self.require_absent),
            (renewal, 'configured_target', lambda root, src, kind, account: (kind, account)),
            (runtime, 'resolve_history', self.history),
            (runtime, 'start_successor', self.launch),
            (runtime, 'herdr', lambda *args: {'pane':dict(tab_id='new-tab',pane_id=self.candidate.pane,
                                            workspace_id=self.candidate.workspace,terminal_id=self.candidate.terminal)}),
            (runtime, 'verify', lambda *args, **kw: {'tab_id':'new-tab'}),
            (runtime, 'send', self.send),
        ):
            mock = patch.object(obj, name, side_effect=fn)
            mock.start()
            self.addCleanup(mock.stop)

    def verified(self, binding, cwd):
        self.assertIn(binding, (self.parent, self.worker_binding, self.candidate))
        self.assertEqual(Path(cwd), self.root)
        if self.absent and binding == self.worker_binding:
            raise RuntimeError('absent')

    def require_absent(self, binding):
        self.assertEqual(binding, self.worker_binding)
        if not self.absent:
            raise RuntimeError('source still present')

    def history(self, kind, account, session):
        return Path(next(b.history for b in (self.parent,self.worker_binding,self.candidate,*self.prior_mains)
                         if (b.kind,b.account,b.session) == (kind,account,session)))

    def launch(self, source, *, target_kind, target_account, cwd, launch_id, origin_absent, **kw):
        self.assertEqual(source, self.worker_binding)
        self.assertEqual((target_kind,target_account,cwd,origin_absent),
                         (self.candidate.kind,self.candidate.account,self.root,self.absent))
        self.assertRegex(launch_id, r'^[0-9a-f]{16,64}$')
        self.launches.append(launch_id)
        return self.candidate

    def send(self, actor, prompt, *, before_submit):
        before_submit()
        self.prompts.append((actor, prompt))
        match = re.search(r'(W-[0-9a-f]+) (PART|NOTE|RECOVER|SYNTHESIS|ANSWER|VALIDATE|ACCEPT)\b', prompt)
        if not match:
            self.assertIn('dispatch-report', prompt)
            return
        marker, verb = match.groups()
        content = 'Checked the contract and the pending README change.'
        if verb in ('NOTE','RECOVER'):
            content = json.dumps(dict(files='README modified',tests='pending: fixture missing',
                                      risks='unverified output',next_step='run fixture',gaps='source unavailable',evidence_files=self.proofs))
        if verb == 'PART':
            content = re.search(r'PART ([0-9a-f]{64}:\d+/\d+)', prompt)[1]
        actual = self.replies.get(verb, [])
        text = marker+' '+(actual.pop(0) if actual else verb+' '+content)
        row = (dict(type='event_msg',payload=dict(type='task_complete',last_agent_message=text))
               if actor.kind=='codex' else dict(type='assistant',sessionId=actor.session,
                    message=dict(stop_reason='end_turn',content=[dict(type='text',text=text)])))
        with Path(actor.history).open('a') as stream:
            stream.write(json.dumps(row)+'\n')
        self.after(actor, verb)

    def drive(self, recover=False):
        return self.h.run(self.conn,self.root,self.ref,main=self.parent,
                          target_kind=self.candidate.kind,target_account=self.candidate.account,
                          recover_worker=recover)

    def accept(self, revision):
        return self.h.accept(self.conn,self.ref,main=self.parent.key,successor=self.candidate.key,
                             synthesis_revision=revision)

    def test_candidate_cannot_execute_before_validated_acceptance(self):
        self.replies['SYNTHESIS'] = ['QUESTION Which fixture?', 'SYNTHESIS first answer']
        self.replies['VALIDATE'] = ['CORRECT Use the local fixture']
        checks = []
        def early(actor, verb):
            if verb in ('SYNTHESIS','VALIDATE','ACCEPT'):
                with self.assertRaises((ValueError,RuntimeError)):
                    self.accept(1)
                with self.assertRaises((ValueError,RuntimeError)):
                    ws.record_result(self.conn,self.ref,'premature',actor=self.candidate.key)
                with self.assertRaises(ws.AssignmentFrozen):
                    dispatch.report(self.conn,self.job['receipt'],'done','past checkpoint')
                checks.append(verb)
        self.after = early
        self.assertEqual(self.drive().attempt,2)
        self.assertEqual(checks,['SYNTHESIS','SYNTHESIS','VALIDATE','SYNTHESIS','VALIDATE','ACCEPT'])
        with self.assertRaises(ws.StaleWork):
            self.accept(1)

    def test_same_ticket_new_attempt_all_provider_pairs(self):
        # Four consecutive transfers also exercise fresh launch IDs after an activation.
        ids = []
        for kind in ('codex','claude','claude','codex'):
            with self.subTest(source=self.worker_binding.kind, target=kind):
                self.candidate = replace(self.candidate,kind=kind,session='next'+str(self.ref.attempt),
                                         pane='p'+str(self.ref.attempt),terminal='t'+str(self.ref.attempt),
                                         pid=100+self.ref.attempt)
                new_ref = self.drive()
                self.assertEqual(new_ref.work_id,self.ref.work_id)
                self.assertEqual(new_ref.attempt,self.ref.attempt+1)
                self.assertIsNone(new_ref.result_revision)
                ids.append(self.launches[-1])
                self.worker_binding, self.ref = self.candidate, new_ref
        self.assertEqual(len(set(ids)),4)

    def test_old_callback_cannot_close_new_attempt(self):
        old = self.job['receipt']
        dispatch.report(self.conn,old,'blocked','Original evidence')
        self.ref = ws.current_ref(self.conn,self.ref.work_id)
        new_ref = self.drive()
        with self.assertRaises(ws.StaleWork):
            dispatch.report(self.conn,old,'done','Late evidence',previous_result=1)
        history = dispatch.report_history(self.conn,dispatch.records(self.conn,self.parent.key)[0]['dispatch_id'],
                                          self.parent.key)
        self.assertEqual([r['result'] for r in history],['Original evidence','Late evidence'])
        self.assertEqual(ws.current_ref(self.conn,self.ref.work_id),new_ref)
        with self.assertRaises(ws.StaleWork):
            ws.record_result(self.conn,self.ref,'Old actor',actor=self.worker_binding.key)
        dispatch.worker_exited(self.conn,self.ref.work_id,attempt=self.ref.attempt)
        self.lineage[self.candidate.pid] = self.candidate.started
        receipt = dispatch.selected_job(self.conn,self.ref.work_id)['receipt']
        self.assertEqual(dispatch.report(self.conn,receipt,'done','New evidence'),2)
        self.assertEqual(dispatch.report(self.conn,receipt,'done','New evidence'),2)
        self.assertEqual(len(self.store.items()),1)

    def test_together_successor_keeps_canonical_links_and_partial_acceptance(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        project = Path(temporary.name)
        (project/'spec.md').write_text('Approved delivery criteria for three objectives.')
        self.store.toggle(self.job['item'])
        tickets = tuple(dict(id=name,outcome=f'Check {name}',criteria=[f'Observe {name}'],
                             spec='spec.md',blockers=blockers)
                        for name,blockers in [('A',[]),('B',[]),('C',['A'])])
        live = {'workspace_id':self.parent.workspace,'cwd':str(project)}
        pane = dict(workspace_id=self.parent.workspace,tab_id='tab',pane_id='pane',
                    terminal_id='term2',cwd=str(project))
        from argparse import Namespace
        with patch.object(dispatch,'project_root',return_value=project), \
                patch.object(dispatch,'verify',return_value=live), patch.object(dispatch,'send'), \
                patch.object(dispatch,'herdr',return_value={'tab':pane,'root_pane':pane}), \
                patch.object(dispatch.subprocess,'run'):
            proposal = actions.prepare(self.root,self.parent,'to-tickets',
                                       (dict(kind='document',path='spec.md'),))
            with self.conn:
                self.conn.execute("UPDATE planning_drafts SET state='running',actor='fixture' WHERE draft=?",
                                  (proposal.draft_id,))
            actions.receive(self.conn,proposal,json.dumps(tickets),actor='fixture')
            first, second, dependent = ws.publish_tickets(self.conn,proposal,tickets,
                                               approval_revision=proposal.revision,main=self.parent.key)
            self.store.toggle(first.item_id)
            self.store.toggle(second.item_id)
            dispatch.request(self.store,self.parent,self.root,together=True)
            self.job = self.conn.execute('SELECT * FROM dispatches ORDER BY rowid DESC LIMIT 1').fetchone()
            cmd = Namespace(ticket=self.job['ticket'],question=False,model='fixture-model',effort='high')
            dispatch.review(self.conn,self.root,cmd,'Verify both objectives and report each separately.')
            self.ref = self.start_worker()

        revision = dispatch.report(self.conn,self.job['receipt'],'done','A verified. B needs more evidence.')
        self.ref = ws.current_ref(self.conn,self.ref.work_id)
        ws.verdict(self.conn,ws.ResultRef(self.ref,revision),main=self.parent.key,
                   accepted=(first.item_id,),reason='A evidence proved and reviewed.')
        material = self.h.prepare(self.conn,self.ref,main=self.parent.key)['dispatch_lineage']
        self.assertEqual({link['work'] for link in material['links']},{first.work_id,second.work_id})
        self.assertEqual(material['acceptances'][0]['attempt'],self.ref.attempt)

        def verify_project(actor, cwd):
            self.assertIn(actor,(self.parent,self.worker_binding,self.candidate))
            self.assertEqual(Path(cwd),project)

        def launch_project(source, *, cwd, **kwargs):
            self.assertEqual(source,self.worker_binding)
            self.assertEqual(cwd,project)
            return self.candidate

        with patch.object(renewal,'verified_participant',side_effect=verify_project), \
                patch.object(runtime,'start_successor',side_effect=launch_project):
            new_ref = self.drive()
        self.assertEqual(new_ref.attempt,self.ref.attempt+1)
        after = self.h.prepare(self.conn,new_ref,main=self.parent.key)
        self.assertEqual(after['dispatch_lineage'],material)
        self.assertEqual(after['dispatch_lineage']['snapshot']['pin'],json.loads(after['contract']['method_pin']))
        self.assertEqual(ws.frontier(self.conn,first.scope_id),(dependent,))

        self.lineage[self.candidate.pid] = self.candidate.started
        receipt = dispatch.selected_job(self.conn,new_ref.work_id)['receipt']
        dispatch.report(self.conn,receipt,'done','Additional evidence for B.')
        self.assertEqual(ws.frontier(self.conn,first.scope_id),(dependent,))
        self.assertEqual([item['id'] for item in self.store.items() if item['id'] in (first.item_id,second.item_id)],
                         [second.item_id])

    def test_agents_selects_profile_and_routes_only_the_displayed_ticket(self):
        from unittest.mock import Mock
        row, = dispatch.records(self.conn,self.parent.key)
        agents.worker_controls(self.conn,row)
        self.assertEqual(row['handoff_ref'],self.ref)
        with patch.object(agents,'choose_profile',return_value=(self.candidate.kind,self.candidate.account)) as choose:
            message = agents.pass_ticket(Mock(),self.conn,self.root,self.parent,('pass-ticket',row['handoff_ref']))
        self.assertEqual(choose.call_args.args[1],self.worker_binding)
        self.assertIn('attempt 2',message)

    def test_candidate_cannot_start_an_assignment_during_preview(self):
        def preview(actor, verb):
            if verb=='SYNTHESIS':
                with self.assertRaises(ws.AssignmentFrozen):
                    ws.assignment_generation(self.conn,main=actor.key)
        self.after = preview
        self.drive()

    def test_material_changed_after_validation_requires_a_new_synthesis(self):
        revision = ['first']
        def edit(actor,verb):
            if verb=='VALIDATE':
                revision[0] = 'second'
        self.after = edit
        with patch.object(self.h,'tree_stamp',side_effect=lambda cwd:revision[0]):
            self.drive()
        self.assertEqual(sum(' SYNTHESIS ' in p and 'W-' in p for _,p in self.prompts),2)
        self.assertEqual(self.accept(2).attempt,2)

    def test_multipart_receipt_survives_lost_reply_without_resubmitting(self):
        dispatch.report(self.conn,self.job['receipt'],'blocked','長'*20000+' final evidence')
        self.ref = ws.current_ref(self.conn,self.ref.work_id)
        def lost(actor,verb):
            if verb=='PART':
                raise OSError('lost part')
        self.after = lost
        with self.assertRaisesRegex(OSError,'lost part'):
            self.drive()
        self.after = lambda *args: None
        self.drive()
        first_label = re.search(r'PART ([0-9a-f]{64}:1/\d+)',self.prompts[0][1])[1]
        self.assertEqual(sum(first_label in p for _,p in self.prompts),1)
        self.assertTrue(all(len(p.encode())<64*1024 for _,p in self.prompts))
        for actor in (self.worker_binding,self.candidate,self.parent):
            self.assertIn('final evidence',''.join(p for b,p in self.prompts if b==actor))

    def test_refusal_before_submit_can_resume_without_an_uncertain_prompt(self):
        def refuse_once(*args,**kw):
            raise runtime.AgentBusy('not submitted')
        with patch.object(runtime,'send',side_effect=refuse_once), self.assertRaises(runtime.AgentBusy):
            self.drive()
        self.assertEqual(self.prompts,[])
        self.assertEqual(self.drive().attempt,2)

    def test_recovery_rechecks_an_uncertain_note_after_worker_disappears(self):
        def lost(actor,verb):
            if verb=='NOTE':
                raise OSError('lost source receipt')
        self.after = lost
        with self.assertRaises(OSError):
            self.drive()
        self.absent = True
        self.after = lambda *args: None
        self.assertEqual(self.drive(recover=True).attempt,2)
        self.assertTrue(any(' RECOVER ' in p for _,p in self.prompts))

    def test_repeated_acceptance_is_idempotent(self):
        new_ref = self.drive()
        self.assertEqual(self.accept(1),new_ref)
        self.assertEqual(ws.current_ref(self.conn,self.ref.work_id),new_ref)

    def test_recovery_requires_main_evidence_and_gaps(self):
        self.absent = True
        self.replies['RECOVER'] = ['RECOVER {"files":"README"}']
        with self.assertRaises(ValueError):
            self.drive(recover=True)
        self.assertEqual(self.launches,[])
        self.assertEqual(self.drive(recover=True).attempt,2)
        self.assertTrue(any(b==self.parent and 'RECOVER' in p for b,p in self.prompts))

    def test_changed_evidence_does_not_resend_uncertain_validation(self):
        revision = ['one']
        def lose_reply(actor,verb):
            if verb=='VALIDATE':
                revision[0]='two'
                raise OSError('uncertain')
        self.after = lose_reply
        with patch.object(self.h,'tree_stamp',side_effect=lambda cwd:revision[0]):
            with self.assertRaises(OSError):
                self.drive()
            # The outstanding Main receipt must be reconciled before more submissions.
            self.after = lambda *args: None
            with patch.object(renewal,'participant_reply',return_value=None), patch.object(
                    renewal,'wait',side_effect=lambda check,*_:check() or self.fail_wait()):
                size = len(self.prompts)
                with self.assertRaisesRegex(RuntimeError,'still waiting'):
                    self.drive()
                self.assertEqual(len(self.prompts),size)
            self.assertEqual(self.drive().attempt,2)
            self.assertEqual(self.accept(2).attempt,2)

    @staticmethod
    def fail_wait():
        raise RuntimeError('still waiting')

    def test_cutover_rolls_back_and_revalidates_without_new_acceptance(self):
        self.conn.execute("""CREATE TRIGGER refuse_switch BEFORE INSERT ON work_events
            WHEN NEW.kind='worker_handoff' BEGIN SELECT RAISE(ABORT,'no disk'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError,'no disk'):
            self.drive()
        self.assertEqual(ws.current_ref(self.conn,self.ref.work_id),self.ref)
        self.assertEqual(dispatch.selected_job(self.conn,self.ref.work_id)['receipt'],self.job['receipt'])
        self.conn.execute('DROP TRIGGER refuse_switch')
        self.assertEqual(self.drive().attempt,2)
        self.assertEqual(sum(' ACCEPT ' in p and 'W-' in p for _,p in self.prompts),1)

    def test_changed_candidate_identity_after_receipt_blocks_cutover(self):
        verified = self.verified
        def changed(actor,verb):
            if verb=='ACCEPT':
                def verify(binding,cwd):
                    if binding == self.candidate:
                        raise RuntimeError('native session changed')
                    return verified(binding,cwd)
                renewal.verified_participant.side_effect = verify
        self.after = changed
        with self.assertRaisesRegex(RuntimeError,'native session changed'):
            self.drive()
        self.assertEqual(ws.current_ref(self.conn,self.ref.work_id),self.ref)

    def test_exit_without_new_result_releases_only_the_current_attempt(self):
        dispatch.report(self.conn,self.job['receipt'],'blocked','Old evidence')
        self.ref = ws.current_ref(self.conn,self.ref.work_id)
        current = self.drive()
        dispatch.worker_exited(self.conn,current.work_id,attempt=current.attempt)
        self.assertEqual(dispatch.selected_job(self.conn,current.work_id)['state'],'stopped')

    def test_new_worker_can_recover_prior_checkpoint_and_exact_pins(self):
        new = self.drive()
        preview = self.h.prepare(self.conn,new,main=self.parent.key)
        prior, = preview.get('previous_attempts',[])
        self.assertEqual(prior['attempt'],self.ref.attempt)
        self.assertEqual([(turn['verb'],turn['revision']) for turn in prior['dialogue']
                          if turn['verb'] in ('SYNTHESIS','VALIDATE','ACCEPT')],
                         [('SYNTHESIS',1),('VALIDATE',1),('ACCEPT',1)])
        self.assertEqual(prior['handoff_pin']['action'],'handoff')
        self.assertEqual(json.loads(preview['contract']['method_pin'])['action'],'implement-spec')
        self.assertIn('README modified',next(turn['detail'] for turn in prior['dialogue'] if turn['verb']=='NOTE'))

    def test_resume_uses_saved_handoff_pin_after_active_pointer_changes(self):
        def interrupt(actor,verb):
            if verb=='NOTE':
                raise OSError('interrupted')
        self.after=interrupt
        with self.assertRaises(OSError):
            self.drive()
        (self.root/'methods'/'active.json').write_text('{}')
        self.after=lambda *args:None
        self.assertEqual(self.drive().attempt,2)

    def test_foreign_owner_and_worktree_changes_are_detected(self):
        with self.assertRaises(ws.StaleWork):
            self.h.prepare(self.conn,self.ref,main='other-owner')
        repo = self.root/'repo'
        subprocess.run(['git','init','-q',str(repo)],check=True)
        file = repo/'evidence'
        file.write_text('first')
        before = self.h.tree_stamp(repo)
        file.write_text('other')
        self.assertNotEqual(self.h.tree_stamp(repo),before)
        subprocess.run(['git','-C',str(repo),'add','evidence'],check=True)
        staged = self.h.tree_stamp(repo)
        file.write_text('third')
        self.assertNotEqual(self.h.tree_stamp(repo),staged)

    def test_uncertain_submission_waits_for_original_receipt(self):
        def lost(actor, verb):
            if verb=='SYNTHESIS':
                raise OSError('reply lost')
        self.after = lost
        with self.assertRaisesRegex(OSError,'reply lost'):
            self.drive()
        first = self.launches[0]
        self.after = lambda *args: None
        self.drive()
        self.assertEqual(set(self.launches),{first})
        self.assertEqual(sum(' SYNTHESIS ' in p and 'W-' in p for _,p in self.prompts),1)

    def interrupt_turn(self, step):
        def stop(actor,verb):
            if verb==step:
                raise OSError('lost transport response')
        self.after = stop
        with self.assertRaisesRegex(OSError,'lost transport'):
            self.drive()
        self.after = lambda *args: None

    def switch_main(self):
        # Use LU09's native transcript simulator and its full normal protocol.
        from test_main_transfer import HandoffFixture
        class MainFixture(HandoffFixture, TestCase):
            pass
        fixture = MainFixture()
        with ExitStack() as stack:
            fixture.stack = stack
            fixture.setup_handoff(self.root,source=self.parent)
            fixture.source = self.parent
            stack.enter_context(patch.object(runtime,'send',NATIVE_SEND))
            stack.enter_context(patch.object(renewal,'verified_participant',VERIFY_PARTICIPANT))
            approval = fixture.begin()['approval']
            self.assertEqual(fixture.run_h(confirm_source=approval),fixture.target)
            cp = ws.Checkpoint(**json.loads(renewal.journal(self.root,self.parent).read_text())['checkpoint']['value'])
            material = ws.operation_data(self.conn,cp)
        self.prior_mains.append(self.parent)
        self.parent = fixture.target
        self.ref = ws.current_ref(self.conn,self.ref.work_id)
        return material

    def resume_from_agents(self, verb='pass-ticket'):
        row, = dispatch.records(self.conn,self.parent.key)
        agents.worker_controls(self.conn,row)
        self.assertTrue(row['handoff_started'])
        self.assertEqual(row['handoff_ref'],self.ref)
        with patch.object(agents,'choose_profile',side_effect=AssertionError('hidden new launch')):
            return agents.pass_ticket(None,self.conn,self.root,self.parent,(verb,self.ref,row['passage_id']))

    def adoption_case(self, step):
        self.interrupt_turn(step)
        material = self.switch_main()
        self.assertIn('worker_passages',material)
        item, = material['worker_passages']
        journal = json.loads(item['journal'])
        self.assertEqual(journal['pin']['action'],'handoff')
        self.assertIn('pending',journal)
        with self.assertRaises(ws.AssignmentFrozen):
            dispatch.report(self.conn,self.job['receipt'],'blocked','must stay frozen')
        prompt_count = len(self.prompts)
        self.assertIn('attempt 2',self.resume_from_agents())
        fresh = self.prompts[prompt_count:]
        self.assertTrue(any(actor==self.parent and ' VALIDATE ' in p for actor,p in fresh))
        self.assertTrue(any(actor==self.candidate and ' SYNTHESIS ' in p for actor,p in fresh))
        self.assertTrue(all(actor not in self.prior_mains for actor,_ in fresh))
        self.assertEqual(len(self.launches),1)

    def test_round1_transfer_before_validation(self):
        self.adoption_case('SYNTHESIS')

    def test_round1_transfer_after_validation(self):
        self.adoption_case('ACCEPT')

    def test_round1_result_before_note_reuses_pending_receipt(self):
        self.interrupt_turn('NOTE')
        dispatch.report(self.conn,self.job['receipt'],'blocked','report before safe stop')
        self.ref = ws.current_ref(self.conn,self.ref.work_id)
        self.assertIn('attempt 2',self.resume_from_agents())
        self.assertEqual(sum(' NOTE ' in p for _,p in self.prompts),1)

    def test_round1_lost_candidate_cancel_through_monitor(self):
        self.interrupt_turn('SYNTHESIS')
        lost = self.candidate
        def participant(binding,cwd):
            if binding==lost:
                raise RuntimeError('candidate exited permanently')
            self.verified(binding,cwd)
        renewal.verified_participant.side_effect=participant
        with self.assertRaisesRegex(RuntimeError,'exited permanently'):
            self.drive()
        seen = len(self.prompts)
        self.resume_from_agents('cancel-worker')
        self.assertEqual(len(self.prompts),seen)
        self.assertEqual(ws.current_ref(self.conn,self.ref.work_id),self.ref)
        self.assertEqual(dispatch.report(self.conn,self.job['receipt'],'blocked','origin can continue'),1)
        self.ref = ws.current_ref(self.conn,self.ref.work_id)
        self.candidate=replace(self.candidate,session='replacement',pane='fresh-pane',pid=109)
        self.assertEqual(self.drive().attempt,2)
        self.assertEqual(len(set(self.launches)),2)

    def proof_case(self, git):
        repo = self.root/'proof-project'
        repo.mkdir()
        with self.conn:
            self.conn.execute('UPDATE dispatches SET cwd=? WHERE ticket=?',(str(repo),self.ref.work_id))
        if git:
            subprocess.run(['git','init','-q',str(repo)],check=True)
            (repo/'.gitignore').write_text('docs/evidence/\n')
        proof = repo/'docs/evidence/frame.png'
        proof.parent.mkdir(parents=True)
        proof.write_bytes(b'first')
        self.proofs = ['docs/evidence/frame.png']
        def change(actor,verb):
            if verb=='ACCEPT':
                proof.write_bytes(b'other')
        self.after=change
        with patch.object(renewal,'verified_participant'), patch.object(runtime,'start_successor',return_value=self.candidate):
            self.assertEqual(self.drive().attempt,2)
        self.assertEqual(sum(' VALIDATE ' in p and 'W-' in p for _,p in self.prompts),2)
        for content in (b'first',b'other'):
            self.assertTrue(any(hashlib.sha256(content).hexdigest() in p and actor==self.parent for actor,p in self.prompts))

    def test_round1_ignored_proof_changes_after_accept_reply(self):
        self.proof_case(True)

    def test_round1_non_git_proof_changes_after_accept_reply(self):
        self.proof_case(False)

    def test_round1_retired_main_validation_receipt_is_historical_only(self):
        self.adoption_case('VALIDATE')

    def test_round1_new_main_cancels_unknown_original_delivery_and_preserves_pin(self):
        self.interrupt_turn('VALIDATE')
        original=self.parent
        Path(original.history).write_text('')  # No receipt available to the new owner.
        material=self.switch_main()
        record,=material['worker_passages']
        count=len(self.prompts)
        with self.assertRaises((ValueError,RuntimeError)):
            self.resume_from_agents()
        self.assertEqual(len(self.prompts),count)
        self.resume_from_agents('cancel-worker')
        self.assertEqual(len(self.prompts),count)
        cp=ws.freeze(self.conn,main=self.parent.key)
        state=ws.operation_data(self.conn,cp)
        self.assertEqual(state['worker_passages'],[])
        archived,=state['worker_cancellations']
        self.assertEqual(archived['journal'],record['journal'])
        self.assertEqual(archived['main'],self.parent.key)
        ws.cancel_transfer(self.conn,cp,main=self.parent.key)
        material = self.h.prepare(self.conn,self.ref,main=self.parent.key)
        self.assertEqual(material.get('cancelled_passages',[{}])[0].get('launch_id'),record['launch_id'])
        sibling = ws.freeze(self.conn,main='sibling-scope')
        sibling_material = ws.operation_data(self.conn,sibling)
        for name in ('worker_passages','worker_cancellations','worker_late_reports'):
            self.assertEqual(sibling_material[name],[])
        ws.cancel_transfer(self.conn,sibling,main=sibling.owner)
        (self.root/'methods'/'active.json').write_text('{}')
        self.candidate=replace(self.candidate,session='backup',pid=125,pane='another-pane')
        self.assertEqual(self.drive().attempt,2)
        self.assertNotEqual(record['launch_id'],self.launches[-1])

    def test_round1_proof_changes_during_final_native_check(self):
        proof=self.root/'proof.txt'
        proof.write_bytes(b'original')
        self.proofs=['proof.txt']
        def switch(binding,cwd):
            self.verified(binding,cwd)
            if binding==self.candidate:
                row=self.conn.execute('SELECT journal FROM worker_passages').fetchone()
                if row and json.loads(row[0])['stage']=='cutover':
                    proof.write_bytes(b'changed')
        renewal.verified_participant.side_effect=switch
        with self.assertRaises(ws.RecoveryMaterialChanged):
            self.drive()
        self.assertEqual(ws.current_ref(self.conn,self.ref.work_id),self.ref)
        renewal.verified_participant.side_effect=self.verified
        self.assertEqual(self.drive().attempt,2)
        self.assertEqual(self.accept(2).attempt,2)

    def test_round1_recovery_gaps_are_presented_and_validated(self):
        self.absent=True
        evidence=self.root/'docs/evidence'
        evidence.mkdir(parents=True)
        private=self.root/'account'/'secret.txt'
        private.parent.mkdir(exist_ok=True)
        private.write_text('private bytes')
        (evidence/'link').symlink_to(private)
        (evidence/'folder').symlink_to(private.parent,target_is_directory=True)
        self.proofs=['docs/evidence/missing','docs/evidence/link','docs/evidence/folder/secret.txt',
                     '../outside','account/secret.txt']
        self.assertEqual(self.drive(recover=True).attempt,2)
        main_validation=next(p for actor,p in self.prompts if actor==self.parent and ' VALIDATE ' in p)
        for path in self.proofs:
            self.assertIn(path,main_validation)
        self.assertNotIn(hashlib.sha256(b'private bytes').hexdigest(),main_validation)
        self.assertIn('Unreadable project evidence',main_validation)
        self.assertIn('Path outside approved project evidence',main_validation)

    def test_round1_cancel_after_contract_edit_does_not_approve_new_contract(self):
        self.interrupt_turn('SYNTHESIS')
        with self.conn:
            self.conn.execute("UPDATE items SET text='Changed after checkpoint' WHERE id=?",(self.ref.item_id,))
        self.ref=ws.current_ref(self.conn,self.ref.work_id)
        with self.assertRaises(ws.StaleWork):
            self.drive()
        self.resume_from_agents('cancel-worker')
        self.assertEqual(self.ref.attempt,1)
        self.assertEqual(len(self.launches),1)


    def test_round1_legacy_checkpoint_requests_new_proofs_without_backfilling(self):
        self.interrupt_turn('ACCEPT')
        # Simulate the exact v6 absence of file references and authority_ref on an old frozen journal.
        row=self.conn.execute('SELECT journal FROM worker_passages').fetchone()
        journal=json.loads(row[0])
        journal.pop('proofs')
        journal.pop('authority_ref')
        with self.conn:
            self.conn.execute('UPDATE worker_passages SET journal=?',(json.dumps(journal),))
        self.interrupt_turn('NOTE')
        before=len(self.prompts)
        self.assertEqual(self.drive().attempt,2)
        self.assertFalse(any(' NOTE ' in p for _,p in self.prompts[before:]))
        self.assertEqual(len(self.launches),1)

    def test_round1_cancel_button_names_exact_displayed_passage(self):
        self.interrupt_turn('SYNTHESIS')
        job,=dispatch.records(self.conn,self.parent.key)
        agents.worker_controls(self.conn,job)
        job.update(main=False,label='Worker')
        main=dict(main=True,tab='main-tab',pane=self.parent.pane,label='Main')
        targets={}
        agents.monitor_lines([(main,'Idle',None),(job,'Idle',None)],64,targets)
        displayed=('cancel-worker',self.ref,job['passage_id'])
        self.assertIn(displayed,targets.values())
        agents.pass_ticket(None,self.conn,self.root,self.parent,displayed)
        self.candidate=replace(self.candidate,session='new-preview',pid=126,pane='fresh')
        self.interrupt_turn('NOTE')
        with self.assertRaises(ws.StaleWork):
            agents.pass_ticket(None,self.conn,self.root,self.parent,displayed)
        self.assertIn('attempt 2',self.resume_from_agents())

    def test_round1_current_main_can_cancel_obsolete_note_after_verdict(self):
        self.interrupt_turn('NOTE')
        dispatch.report(self.conn,self.job['receipt'],'done','result before stop')
        dispatch.save_verdict(self.conn,self.review_token(self.job),'done','Main verified the result')
        self.ref=ws.current_ref(self.conn,self.ref.work_id)
        row,=dispatch.records(self.conn,self.parent.key)
        self.assertEqual(row['state'],'accepted')
        self.resume_from_agents('cancel-worker')
        self.assertEqual(self.launches,[])
        self.assertEqual(dispatch.records(self.conn,self.parent.key)[0]['state'],'accepted')

    def test_round2_replace_first_proof_while_hashing_second(self):
        first,second = self.root/'first.txt',self.root/'second.txt'
        first.write_bytes(b'original A')
        second.write_bytes(b'original B')
        self.proofs = [first.name,second.name]
        # Stop only the final cutover so the same accepted revision can be exercised directly.
        with patch.object(self.h,'accept',side_effect=RuntimeError('cutover pending')):
            with self.assertRaisesRegex(RuntimeError,'cutover pending'):
                self.drive()
        actor = dispatch.assignment_snapshot(self.conn,self.ref.work_id)['actor']
        receipt = dispatch.selected_job(self.conn,self.ref.work_id)['receipt']
        read = os.read
        writers = []
        def replace_during_read(fd, size):
            block = read(fd,size)
            if os.path.samestat(os.fstat(fd),second.stat()) and not writers:
                writers.append(self.conn.in_transaction)
                replacement = self.root/'replacement'
                replacement.write_bytes(b'updated A!')
                replacement.replace(first)
            return block
        with patch.object(os,'read',side_effect=replace_during_read):
            with self.assertRaises(ws.RecoveryMaterialChanged):
                self.accept(1)
        self.assertEqual(writers,[False])
        self.assertEqual(ws.current_ref(self.conn,self.ref.work_id),self.ref)
        self.assertEqual(dispatch.assignment_snapshot(self.conn,self.ref.work_id)['actor'],actor)
        self.assertEqual(dispatch.selected_job(self.conn,self.ref.work_id)['receipt'],receipt)
        with self.assertRaises(ws.AssignmentFrozen):
            dispatch.report(self.conn,receipt,'done','Still frozen')
        with self.assertRaises(ws.StaleWork):
            self.accept(1)
        start = len(self.prompts)
        self.assertEqual(self.drive().attempt,2)
        fresh = self.prompts[start:]
        digest = hashlib.sha256(b'updated A!').hexdigest()
        self.assertTrue(any(actor==self.candidate and ' SYNTHESIS ' in p and digest in p for actor,p in fresh))
        self.assertTrue(any(actor==self.parent and ' VALIDATE ' in p and digest in p for actor,p in fresh))
        self.assertEqual(self.accept(2).attempt,2)

    def test_round2_gap_path_replaced_during_last_native_check(self):
        missing = self.root/'unavailable'
        missing.symlink_to('old-missing')
        self.proofs = [missing.name]
        def change(binding,cwd):
            self.verified(binding,cwd)
            if binding==self.candidate:
                journal, = self.conn.execute('SELECT journal FROM worker_passages').fetchone()
                if json.loads(journal)['stage']=='cutover':
                    replacement = self.root/'other-link'
                    replacement.symlink_to('new-missing')
                    replacement.replace(missing)
        renewal.verified_participant.side_effect=change
        with self.assertRaises(ws.RecoveryMaterialChanged):
            self.drive()
        self.assertEqual(ws.current_ref(self.conn,self.ref.work_id),self.ref)
        with self.assertRaises(ws.StaleWork):
            self.accept(1)
        renewal.verified_participant.side_effect=self.verified
        self.assertEqual(self.drive().attempt,2)
        self.assertEqual(self.accept(2).attempt,2)

    def test_round2_missing_file_appears_at_last_native_check(self):
        missing,other = self.root/'missing.txt',self.root/'other.txt'
        other.write_bytes(b'evidence B')
        self.proofs = [missing.name,other.name]
        with patch.object(self.h,'accept',side_effect=RuntimeError('cutover pending')):
            with self.assertRaisesRegex(RuntimeError,'cutover pending'):
                self.drive()
        read = os.read
        order = []
        fds = []
        def read_evidence(fd,size):
            if os.path.samestat(os.fstat(fd),other.stat()):
                order.append('hash')
                fds.append(fd)
                self.assertFalse(self.conn.in_transaction)
            return read(fd,size)
        def appear(binding,cwd):
            self.verified(binding,cwd)
            if binding==self.candidate:
                order.append('identity')
                missing.write_bytes(b'now available')
        renewal.verified_participant.side_effect=appear
        with patch.object(os,'read',side_effect=read_evidence), self.assertRaises(ws.RecoveryMaterialChanged):
            self.accept(1)
        self.assertEqual(order,['hash','identity'])
        for fd in fds:
            with self.assertRaises(OSError):
                os.fstat(fd)
        renewal.verified_participant.side_effect=self.verified
        start = len(self.prompts)
        self.assertEqual(self.drive().attempt,2)
        digest = hashlib.sha256(b'now available').hexdigest()
        self.assertTrue(any(actor==self.parent and ' VALIDATE ' in p and digest in p
                            for actor,p in self.prompts[start:]))
        self.assertEqual(self.accept(2).attempt,2)
