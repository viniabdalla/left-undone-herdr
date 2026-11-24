"""Public checkpoint, list writers, and prepared dispatch boundaries."""
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from left_undone import dispatch, exchange, manual_review, work_state as ws
from left_undone.curation import Curator
from left_undone.projects import ProjectStore
from test_curation import decisions
from test_dispatch import DispatchFixture


class CheckpointTests(DispatchFixture):
    def freeze(self):
        return ws.freeze(self.conn, main=self.parent.key)

    def test_prepared_launch_is_blocked_after_freeze(self):
        self.freeze()
        with patch.object(dispatch, 'herdr') as herdr, patch.object(dispatch, 'send') as send:
            for plan in (False, True):
                with self.assertRaises(ws.AssignmentFrozen):
                    dispatch.request(self.store, self.parent, self.root, plan=plan)
            with self.assertRaises(ws.AssignmentFrozen):
                dispatch.review(self.conn, self.root, self.args, 'Approved before H')
            herdr.assert_not_called()
            send.assert_not_called()
        with self.conn:
            self.conn.execute("UPDATE dispatches SET state='launch'")
        with self.assertRaises(ws.AssignmentFrozen):
            dispatch.begin_attempt(self.conn, self.job, self.job['receipt'])

    def test_active_report_and_curator_change_are_in_delta(self):
        self.start_worker()
        with closing(ProjectStore(self.root/'state.db', self.parent.key, self.root)) as project:
            project.add('promise', 'A', 'promise-a')
            a = project.items()[-1]['id']
            curator = Curator(project, lambda _: decisions(done=[dict(id=a, evidence='A delivered')]))
            cp = self.freeze()
            curator.review('A delivered', '', 'curated')
            project.commit_line({'offset': 73}, [dict(kind='upsert', id='native-b', tasks=[
                dict(source='b', text='B', status='pending')])], {})
            b = next(row['id'] for row in project.items() if row['text'] == 'B')
            dispatch.report(self.conn, self.job['receipt'], 'done', 'Worker evidence')
            delta = ws.changes_since(project.conn, cp)
            self.assertEqual({d['item'] for d in delta if 'item' in d}, {a, b})
            self.assertTrue(any(d.get('item') == a and d.get('status') == 'done' for d in delta))
            self.assertTrue(any(d.get('item') == b and d.get('text') == 'B' for d in delta))
            self.assertEqual([d['result'] for d in delta if d['kind'] == 'result'], ['Worker evidence'])
            self.assertEqual(project.cursor(), {'offset': 73})

    def test_cancel_resumes_original_owner_once(self):
        cp = self.freeze()
        self.assertEqual(self.freeze(), cp)
        for _ in range(2):
            ws.cancel_transfer(self.conn, cp, main=self.parent.key)
        ws.require_assignment(self.conn, main=self.parent.key, generation=cp.owner_generation)
        self.assertEqual([d['kind'] for d in ws.changes_since(self.conn, cp)], ['cancel'])
        new = self.freeze()
        self.assertNotEqual(new.transfer_id, cp.transfer_id)
        ws.cancel_transfer(self.conn, cp, main=self.parent.key)
        with self.assertRaises(ws.AssignmentFrozen):
            ws.require_assignment(self.conn, main=self.parent.key, generation=new.owner_generation)

    def test_no_other_conversation_is_in_checkpoint(self):
        with closing(ProjectStore(self.root/'state.db', 'other', self.root)) as other:
            cp = self.freeze()
            second = ws.freeze(other.conn, main=other.session)
            other.import_md('- [ ] Only in other')
            self.assertEqual(ws.changes_since(self.conn, cp), ())
            with self.assertRaises(ws.StaleWork):
                ws.changes_since(other.conn, replace(cp, scope_id=second.scope_id))
            with self.assertRaises(ws.StaleWork):
                ws.cancel_transfer(other.conn, cp, main=other.session)

    def test_owner_transition_preserves_history_and_revokes_old_authority(self):
        cp = self.freeze()
        # Simulate the cutover owned by LU09. Physical list/cursor still belong to this session.
        with self.conn:
            self.conn.execute("UPDATE work_scopes SET owner='successor',generation=2 WHERE scope=?",
                              (cp.scope_id,))
        with self.assertRaises(ws.StaleWork):
            ws.cancel_transfer(self.conn, cp, main=cp.owner)
        with self.assertRaises(ws.StaleWork):
            ws.require_assignment(self.conn, main=cp.owner, generation=1)
        ws.require_assignment(self.conn, main='successor', generation=2)
        owner, = ws.changes_since(self.conn, cp)
        self.assertEqual((owner['kind'], owner['owner'], owner['generation']), ('owner', 'successor', 2))

    def test_exchange_and_manual_review_appear_in_order(self):
        with closing(ProjectStore(self.root/'state.db', self.parent.key, self.root)) as project, \
             closing(ProjectStore(self.root/'state.db', 'publisher', self.root)) as publisher:
            publisher.add('task', 'Published task')
            _, ids = exchange.export_snapshot(publisher)
            cp = self.freeze()
            self.assertEqual(exchange.import_selected(project, ids), 1)
            item = next(i for i in project.items() if i['text'] == 'Published task')
            with patch.object(manual_review, 'verify'):
                manual_review.apply_review(project, self.parent, manual_review.targets(project),
                    [dict(id=item['id'], state='done', source='turn', quote='Published', task=item['text'])])
            self.assertEqual([(d['item'], d['status']) for d in ws.changes_since(self.conn, cp)
                              if d['kind'] == 'item'], [(item['id'], 'open'), (item['id'], 'done')])

    def test_bootstrap_started_before_freeze_cannot_claim_new_brief(self):
        with self.conn:
            self.conn.execute("UPDATE dispatches SET state='launch',pane='pane',tab='tab',terminal='term2'")
        dispatch.begin_attempt(self.conn, dispatch.selected_job(self.conn, self.job['ticket']), self.job['receipt'])
        with self.conn:
            self.conn.execute('UPDATE work_jobs SET provider_pid=?,provider_start=?',
                              (self.worker_binding.pid, self.worker_binding.started))
        self.freeze()
        with self.assertRaises(ws.AssignmentFrozen):
            self.register(self.job)

    def test_prepared_request_keeps_original_owner_generation(self):
        with self.conn:
            self.conn.execute('UPDATE work_scopes SET generation=generation+1')
        with patch.object(dispatch, 'herdr') as herdr, self.assertRaises(ws.StaleWork):
            dispatch.review(self.conn, self.root, self.args, 'Stale approval')
        herdr.assert_not_called()

    def test_frozen_direct_send_queue_offer_and_review_preserve_work(self):
        from left_undone import runtime
        with self.assertRaises(runtime.QueueOffer) as busy:
            runtime.send_selected(self.store, lambda _: self.busy())
        self.freeze()
        with patch.object(runtime, 'send') as send:
            with self.assertRaises(ws.AssignmentFrozen):
                runtime.send_selected(self.store, send)
            with self.assertRaises(ws.AssignmentFrozen):
                runtime.queue_selected(self.store, busy.exception, send)
            send.assert_not_called()
        self.assertTrue(self.store.items()[0]['selected'])
        with patch.object(manual_review, 'verify'), patch.object(manual_review, 'send') as forward:
            report = manual_review.apply_review(self.store, self.parent, manual_review.targets(self.store),
                [dict(id=self.job['item'], state='open', task='Inspect README', reason='Pending')])
            self.assertEqual(report[0]['delivery'], 'suspended')
            forward.assert_not_called()

    @staticmethod
    def busy():
        from left_undone.runtime import AgentBusy
        raise AgentBusy('busy')

    def test_panel_preview_exposes_checkpoint_changes_and_worker_evidence(self):
        from left_undone import renewal, ui
        from test_readable_ui import Window, Worker
        self.start_worker()
        with closing(ProjectStore(self.root/'state.db', self.parent.key, self.root)):
            pass
        with patch.object(renewal,'session_project',return_value=self.root), \
             patch.object(renewal,'active_source',return_value=self.parent), \
             self.assertRaises(renewal.ConfirmationRequired):
            renewal.run(self.root,self.parent)
        dispatch.report(self.conn,self.job['receipt'],'done','Captured proof')
        self.store.add('promise','Second task')
        win = Window(['R','R','2','\x1b','2'])
        with patch.object(ui.subprocess,'Popen',return_value=Worker()), \
             patch.object(dispatch,'check_tabs'):
            ui.panel(win,self.parent,self.root,self.root/'binding.json')
        self.assertTrue(any('Handoff preview' in frame and 'Captured proof' in frame and 'Second task' in frame for frame in win.frames))

    def test_metadata_only_organization_is_in_delta(self):
        from left_undone.organization import organize_items
        with closing(ProjectStore(self.root/'state.db', self.parent.key, self.root)) as project:
            project.import_md('- [ ] Undated')
            item = next(i for i in project.items() if i['text'] == 'Undated')
            with self.conn:
                self.conn.execute('UPDATE item_creation SET created_at=NULL WHERE item=?',(item['id'],))
            item = next(i for i in project.items() if i['id'] == item['id'])
            cp = self.freeze()
            organize_items(project, [dict(expected=item, project=project.project, created_at=12345,
                                          evidence='Original date')], 'date')
            self.assertEqual([(d['item'],d['created_at']) for d in ws.changes_since(self.conn,cp)],
                             [(item['id'],12345)])

    def test_freeze_during_external_assignment_orders_effect_without_reserving_sqlite(self):
        import threading
        from left_undone.core import Store
        from left_undone import runtime
        ready, trying, frozen = (threading.Event() for _ in range(3))
        errors = []
        path = self.root/'state.db'
        def freeze_after_start():
            try:
                with closing(Store(path,self.parent.key)) as other:
                    ready.set()
                    if trying.wait(3):
                        other.add('promise','Concurrent capture')
                        ws.freeze(other.conn, main=self.parent.key)
                        frozen.set()
            except Exception as error:
                errors.append(error)
        thread = threading.Thread(target=freeze_after_start)
        thread.start()
        def submit(text):
            trying.set()
            self.assertFalse(self.conn.in_transaction)
            self.assertFalse(frozen.wait(.1))
        try:
            self.assertTrue(ready.wait(3))
            runtime.send_selected(self.store,submit)
        finally:
            thread.join(5)
        self.assertEqual(errors,[])
        self.assertTrue(frozen.is_set())
        self.store.toggle(self.job['item'])
        with self.assertRaises(ws.AssignmentFrozen):
            runtime.send_selected(self.store,lambda _: self.fail('submitted after freeze'))

    def test_group_choice_cannot_submit_after_generation_change(self):
        self.store.toggle(self.job['item'])
        self.store.add('promise','Another task')
        self.store.toggle(self.store.items()[-1]['id'])
        with self.conn:
            self.conn.execute('UPDATE work_scopes SET generation=2')
        with patch.object(dispatch,'send') as send, self.assertRaises(ws.StaleWork):
            dispatch.request(self.store,self.parent,self.root,together=True,generation=1)
        send.assert_not_called()

    def test_dispatch_delta_and_preview_follow_worker_exit_without_report(self):
        from left_undone import ui
        import json
        self.start_worker()
        cp = self.freeze()
        dispatch.worker_exited(self.conn,self.job['ticket'])
        changes = ws.changes_since(self.conn,cp)
        jobs = [e['job'] for e in changes if e['kind']=='dispatch']
        self.assertEqual([(j['work'],j['state']) for j in jobs], [(self.job['ticket'],'stopped')])
        lines = list(ui.handoff_preview({'checkpoint':json.loads(ws.encode(cp)), 'changes':changes},self.store))
        self.assertTrue(any('Inspect README' in line and 'Stopped' in line for line in lines))
        self.assertFalse(any('Inspect README' in line and 'Running' in line for line in lines))
        self.assertFalse(any(e['kind']=='result' for e in changes))

    def test_dispatch_delta_preserves_revision_and_scoped_state_order(self):
        self.start_worker()
        cp = self.freeze()
        other = ws.freeze(self.conn,main='other')
        with self.conn:
            self.conn.execute("UPDATE dispatches SET state='blocked',summary='First blocker' WHERE ticket=?", (self.job['ticket'],))
            self.conn.execute("UPDATE dispatches SET summary='Second blocker' WHERE ticket=?", (self.job['ticket'],))
            self.conn.execute("UPDATE work_jobs SET contract=contract+1 WHERE work=?", (self.job['ticket'],))
        with self.assertRaises(RuntimeError), ws.transaction(self.conn):
            self.conn.execute("UPDATE dispatches SET state='stopped'")
            raise RuntimeError('rollback')
        with self.conn:
            self.conn.execute("UPDATE dispatches SET state='failed',summary='Plan failed' WHERE ticket=?", (self.job['ticket'],))
        events = ws.changes_since(self.conn,cp)
        jobs = [e['job'] for e in events if e['kind']=='dispatch']
        self.assertEqual([(j['state'],j['summary'],j['contract']) for j in jobs],
                         [('blocked','First blocker',1), ('blocked','Second blocker',1),
                          ('blocked','Second blocker',2), ('failed','Plan failed',2)])
        self.assertEqual(ws.changes_since(self.conn,other), ())
