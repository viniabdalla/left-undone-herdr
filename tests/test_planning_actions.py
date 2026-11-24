import json
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from left_undone import dispatch, methods, notifications, work_state
from left_undone.projects import ProjectStore
from left_undone.runtime import Binding


class PlanningTests(unittest.TestCase):
    def setUp(self):
        from left_undone import actions, documents
        self.actions, self.documents = actions, documents
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.root, self.project = base/'state', base/'project'
        self.project.mkdir()
        self.file = self.project/'spec.md'
        self.file.write_text('Prior agreement: keep all keyboard shortcuts.\n')
        self.main = Binding('codex','session',str(base/'account'),'pane','terminal','workspace',
                            str(base/'history'),123,'start')
        Path(self.main.history).write_text(json.dumps(dict(type='event_msg', payload=dict(
            type='user_message',message='We agreed: offline only.')))+'\n')
        self.store = ProjectStore(self.root/'state.db',self.main.key,self.project)
        self.addCleanup(self.store.close)
        self.conn = self.store.conn
        self.bundle = methods.install_initial(self.root, methods.DATA)
        self.verify = self.enter(patch.object(dispatch,'verify',return_value=dict(
            workspace_id=self.main.workspace,cwd=str(self.project))))
        self.enter(patch.object(dispatch,'configured_model',return_value='fixture'))
        self.enter(patch.object(notifications,'target',return_value=self.main))
        self.prompts = []
        self.result = '# Proposal\nMaintain all shortcuts.\n'
        self.hook = lambda: None
        self.enter(patch.object(dispatch.dispatch_plan,'run',side_effect=self.planner))

    def enter(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def planner(self, kind, job, env, question_status, *, on_child):
        self.prompts.append(job['brief'])
        with subprocess.Popen([sys.executable,'-c','import sys; sys.stdin.read()'],env=env,
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE) as child:
            try:
                on_child(child)
                self.hook()
            finally:
                child.communicate()
        return self.result

    def prepare(self, action='to-spec', *inputs):
        return self.actions.prepare(self.root,self.main,action,tuple(inputs))

    def submit(self, draft):
        self.actions.submit(self.root,self.main,draft)

    def spec(self):
        draft = self.prepare('to-spec',dict(kind='target',path='spec.md'))
        self.submit(draft)
        return draft

    def publish(self, draft):
        return self.documents.publish(self.root,draft,approval_revision=draft.revision)

    def test_planning_uses_existing_agreements_and_bundled_resources(self):
        draft = self.prepare('grill-with-docs',dict(kind='document',path='spec.md'))
        self.submit(draft)
        self.assertIn('offline only',self.prompts[0])
        self.assertIn('keep all keyboard shortcuts',self.prompts[0])
        packet = methods.packet_for_pin(self.root,draft.pin)
        self.assertIn(packet.instructions,self.prompts[0])
        for resource in packet.resources:
            self.assertIn(resource.content,self.prompts[0])
        with patch.object(methods,'default_bundle',side_effect=AssertionError):
            spec = self.prepare('to-spec',dict(kind='parent',draft=draft))
            self.submit(spec)
        self.assertEqual(spec.pin.bundle_sha256,draft.pin.bundle_sha256)
        self.assertEqual(json.loads(self.prompts[1].split('\nPlanning inputs:\n')[-1])['parent']['text'],self.result)

    def test_exact_approval_publishes_spec_once(self):
        draft = self.spec()
        with self.assertRaises(ValueError):
            self.documents.publish(self.root,draft,approval_revision=draft.revision+1)
        self.assertEqual(self.publish(draft),self.file)
        inode = self.file.stat().st_ino
        self.assertEqual(self.publish(draft),self.file)
        self.assertEqual(inode,self.file.stat().st_ino)
        self.assertEqual(self.file.read_text(),self.result)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM proposal_publications WHERE phase='confirmed'").fetchone()[0],1)

    def test_concurrent_document_edit_preserves_both_versions(self):
        draft = self.spec()
        self.file.write_text('concurrent human edit')
        with self.assertRaises(ValueError): self.publish(draft)
        self.assertEqual(self.file.read_text(),'concurrent human edit')
        self.assertEqual(self.actions.preview(self.conn,self.main,draft),self.result)

    def test_native_plan_ready_notifies_but_does_not_close(self):
        self.store.add('task','Implementation'); item = self.store.items()[0]['id']; self.store.toggle(item)
        draft = self.prepare('to-spec',dict(kind='item',id=item))
        self.submit(draft)
        reviewed = []
        with patch.object(notifications,'target',side_effect=ValueError('offline')):
            notifications.drain(self.root,self.conn,owner=self.main.key,review_event=reviewed.append)
        self.assertEqual(reviewed[0]['result'],self.result)
        self.assertEqual(reviewed[0]['outcome'],'planned')
        self.assertEqual(self.conn.execute('SELECT delivery,curation FROM dispatch_notifications').fetchone()[:],('pending','reviewed'))
        self.assertEqual((self.store.items()[0]['status'],self.store.items()[0]['selected']),('open',1))

    def test_native_child_return_does_not_require_fabricated_herdr_binding(self):
        draft = self.prepare()
        with self.assertRaises(ValueError): self.actions.receive(self.conn,draft,'fake',actor=self.main.key)
        def offline(): self.verify.side_effect = RuntimeError('Main offline')
        self.hook = offline
        self.submit(draft)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM items').fetchone()[0],0)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM work_jobs').fetchone()[0],0)
        self.assertEqual(self.conn.execute('SELECT delivery FROM dispatch_notifications').fetchone()[0],'pending')

    def test_reject_foreign_item_and_private_path_before_launch(self):
        with self.conn:
            foreign = self.conn.execute("INSERT INTO items(session,origin,text,selected) VALUES('foreign','task','not mine',1)").lastrowid
        for value in [dict(kind='item',id=foreign),dict(kind='document',path='../spec.md'),
                      dict(kind='target',path='private/secret.md')]:
            with self.subTest(value=value), self.assertRaises(ValueError): self.prepare('to-spec',value)
        self.assertFalse(self.prompts)

    def test_planning_buttons_without_selection_and_not_history(self):
        from left_undone import ui_layout
        for width in (48,100):
            for build in (ui_layout.panel_layout, ui_layout.readable_panel_layout):
                layout = build([],width,30,0,'project','','')
                self.assertIn(('key','P'),[target.action for target in layout.targets])
            history = ui_layout.readable_panel_layout([],width,30,0,'project','','',history=True)
            self.assertNotIn(('key','P'),[target.action for target in history.targets])
        for width,height in ((18,17),(19,17),(22,16)):
            layout = ui_layout.readable_panel_layout([],width,height,0,'project','','')
            self.assertTrue({('key','P'),('key','5'),('key','H')}.issubset({target.action for target in layout.targets}))
            for target in layout.targets:
                self.assertEqual(layout.hit(target.x,target.y),target.action)

    def test_panel_previews_without_writing_and_separately_approves(self):
        from left_undone import ui
        win = Mock(); win.getmaxyx.return_value = (30,100)
        original = self.file.read_text()
        win.get_wch.side_effect = ['\n','\n',*'spec.md','\n','\x1b','\x1b']
        ui.planning_panel(win,self.root,self.store,self.main)
        self.assertEqual(self.file.read_text(),original)
        self.assertEqual(len(self.prompts),1)
        import curses
        win.get_wch.side_effect = [curses.KEY_DOWN,curses.KEY_DOWN,'\n','\x1b','a']
        ui.planning_panel(win,self.root,self.store,self.main)
        self.assertEqual(self.file.read_text(),self.result)

    def test_conflict_retires_approval_even_if_original_restored(self):
        original = self.file.read_text(); draft = self.spec()
        self.file.write_text('edited')
        with self.assertRaises(ValueError): self.publish(draft)
        self.file.write_text(original)
        with self.assertRaises(ValueError): self.publish(draft)

    def test_restart_after_disk_link_before_commit(self):
        draft = self.spec(); install = self.documents.install_file
        def crash(*args):
            install(*args)
            raise InterruptedError('simulated crash after durable link')
        with patch.object(self.documents,'install_file',side_effect=crash), self.assertRaises(InterruptedError):
            self.publish(draft)
        inode = self.file.stat().st_ino
        self.assertEqual(self.conn.execute('SELECT phase FROM proposal_publications').fetchone()[0],'prepared')
        self.publish(draft)
        self.assertEqual(self.file.stat().st_ino,inode)

    def test_dependency_edit_during_install_cannot_confirm(self):
        requirements = self.project/'requirements.md'
        requirements.write_text('original requirements')
        original = self.file.read_bytes()
        draft = self.prepare('to-spec',dict(kind='document',path=requirements.name),dict(kind='target',path=self.file.name))
        self.submit(draft)
        install = self.documents.install_file
        def edit(*args):
            requirements.write_text('changed during installation')
            install(*args)
        with patch.object(self.documents,'install_file',side_effect=edit), self.assertRaises(ValueError):
            self.publish(draft)
        self.assertEqual(requirements.read_text(),'changed during installation')
        self.assertEqual(next(self.project.glob('.lu-before-*')).read_bytes(),original)
        self.assertEqual(self.actions.preview(self.conn,self.main,draft),self.result)
        self.assertEqual(self.conn.execute('SELECT phase FROM proposal_publications').fetchone()[0],'conflict')
        self.assertFalse(self.conn.execute("SELECT 1 FROM work_events WHERE kind='spec_published'").fetchone())
        requirements.write_text('original requirements')
        with self.assertRaises(ValueError): self.publish(draft)
        self.file.write_text('human edit to keep')
        inode = self.file.stat().st_ino
        self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertEqual(self.file.stat().st_nlink,1)
        self.assertEqual(self.file.stat().st_ino,inode)
        self.assertEqual(self.file.read_text(),'human edit to keep')
        self.assertEqual(next(self.project.glob('.lu-before-*')).read_bytes(),original)
        self.assertEqual(self.actions.preview(self.conn,self.main,draft),self.result)
        with self.assertRaises(ValueError): self.publish(draft)
        self.assertEqual(self.prepare('to-spec',dict(kind='parent',draft=draft)).revision,2)

    def test_keep_preserves_distinct_stage_and_unrelated_private_file(self):
        draft = self.spec()
        install = self.documents.install_file
        def crash(*args):
            install(*args)
            raise InterruptedError()
        with patch.object(self.documents,'install_file',side_effect=crash), self.assertRaises(InterruptedError):
            self.publish(draft)
        stage, = self.project.glob('.lu-proposal-*')
        self.file.unlink()
        self.file.write_text('human replacement')
        unrelated = self.project/'.lu-proposal-other'
        unrelated.write_text('unrelated')
        self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertEqual(self.file.read_text(),'human replacement')
        self.assertEqual(stage.read_text(),self.result)
        self.assertEqual(unrelated.read_text(),'unrelated')
        self.assertEqual(self.prepare('to-spec',dict(kind='parent',draft=draft)).revision,2)

    def interrupted_install(self, target, *inputs):
        draft = self.prepare('to-spec',dict(kind='target',path=target),*inputs)
        self.submit(draft)
        install = self.documents.install_file
        def crash(*args):
            install(*args)
            raise InterruptedError()
        with patch.object(self.documents,'install_file',side_effect=crash), self.assertRaises(InterruptedError):
            self.publish(draft)
        return draft

    def recovery_receipt(self):
        row = self.conn.execute("SELECT payload FROM work_events WHERE kind='publication_recovered'").fetchone()
        return json.loads(row[0])['payload'] if row else None

    def test_keep_after_directory_move_and_unsafe_replacement(self):
        old = self.project/'old'
        old.mkdir()
        draft = self.interrupted_install('old/new.md')
        moved = self.project/'elsewhere'
        old.rename(moved)
        old.symlink_to(moved,target_is_directory=True)
        with self.assertRaises(OSError): self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertIsNone(self.recovery_receipt())
        old.unlink()
        open_file = os.open
        def denied(name,*args,**kwargs):
            if name=='old': raise PermissionError('access denied')
            return open_file(name,*args,**kwargs)
        with patch.object(os,'open',side_effect=denied), self.assertRaises(PermissionError):
            self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertIsNone(self.recovery_receipt())
        with self.assertRaises((OSError,ValueError)): self.documents.recover(self.root,self.main,draft,decision='restore')
        self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertEqual(self.recovery_receipt()['directory'],'absent')
        self.assertEqual((moved/'new.md').read_text(),self.result)
        self.assertEqual((moved/'new.md').stat().st_nlink,2)
        self.assertEqual(self.prepare('to-spec',dict(kind='parent',draft=draft),dict(kind='target',path='next.md')).revision,2)

    def test_keep_missing_directory_does_not_invent_declared_input(self):
        old = self.project/'old'
        old.mkdir()
        (old/'input.md').write_text('required input')
        draft = self.interrupted_install('old/new.md',dict(kind='document',path='old/input.md'))
        old.rename(self.project/'moved')
        self.documents.recover(self.root,self.main,draft,decision='keep')
        with self.assertRaises(ValueError):
            self.prepare('to-spec',dict(kind='parent',draft=draft),dict(kind='target',path='next.md'))
        self.assertEqual((self.project/'moved/input.md').read_text(),'required input')

    def test_keep_retains_independent_edit_across_atomic_save_and_crashes(self):
        draft = self.interrupted_install('spec.md')
        self.file.write_text('first human edit')
        stage, = self.project.glob('.lu-proposal-*')
        inode = stage.stat().st_ino
        replacement = self.project/'new.md'
        replacement.write_text('second human edit')
        unlink = os.unlink
        def save_and_interrupt(name,**kwargs):
            self.assertEqual(name,stage.name)
            replacement.replace(self.file)
            unlink(name,**kwargs)
            raise InterruptedError()
        with patch.object(os,'unlink',side_effect=InterruptedError()), self.assertRaises(InterruptedError):
            self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertTrue(stage.exists())
        with patch.object(os,'unlink',side_effect=save_and_interrupt), self.assertRaises(InterruptedError):
            self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertFalse(stage.exists())
        copies = list(self.root.glob('.lu-retained-*'))
        self.assertEqual(len(copies),1)
        copy, = copies
        self.assertNotEqual(copy.stat().st_ino,inode)
        self.assertEqual(copy.stat().st_nlink,1)
        self.assertEqual(self.file.read_text(),'second human edit')
        self.assertIsNone(self.recovery_receipt())
        emit = work_state.emit
        def interrupt_receipt(conn,scope,kind,*args,**kwargs):
            result = emit(conn,scope,kind,*args,**kwargs)
            if kind=='publication_recovered': raise InterruptedError()
            return result
        with patch.object(work_state,'emit',side_effect=interrupt_receipt), self.assertRaises(InterruptedError):
            self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertIsNone(self.recovery_receipt())
        self.documents.recover(self.root,self.main,draft,decision='keep')
        proof, = self.recovery_receipt()['retained']
        self.assertEqual(self.root/proof['path'],copy)
        self.assertEqual(proof['sha256'],hashlib.sha256(copy.read_bytes()).hexdigest())
        with self.assertRaises(ValueError): self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertEqual(copy.read_text(),'first human edit')
        self.assertEqual(self.file.read_text(),'second human edit')

    def test_retention_before_receipt_reuses_verified_copy_only(self):
        draft = self.interrupted_install('spec.md')
        self.file.write_text('human edit')
        move = self.documents.move_new
        def before_copy(*args):
            raise InterruptedError()
        def after_copy(*args):
            move(*args)
            raise InterruptedError()
        for interrupt in (before_copy,after_copy):
            with patch.object(self.documents,'move_new',side_effect=interrupt), self.assertRaises(InterruptedError):
                self.documents.recover(self.root,self.main,draft,decision='keep')
            self.assertIsNone(self.recovery_receipt())
            self.assertEqual(self.file.stat().st_nlink,2)
        copy, = self.root.glob('.lu-retained-*')
        inode = copy.stat().st_ino
        self.assertEqual(copy.read_text(),'human edit')
        copy.write_text('different')
        with self.assertRaises(ValueError): self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertIsNone(self.recovery_receipt())
        self.assertEqual(copy.read_text(),'different')
        self.assertEqual(self.file.stat().st_nlink,2)
        self.assertEqual(self.file.read_text(),'human edit')
        copy.write_text('human edit')
        self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertEqual(copy.stat().st_ino,inode)
        self.assertEqual(self.file.stat().st_nlink,1)
        cp = work_state.freeze(self.conn,main=self.main.key)
        projected, = work_state.operation_data(self.conn,cp)['publication_recoveries']
        self.assertEqual(projected,self.recovery_receipt())

    def interrupted_retention(self):
        draft = self.interrupted_install('spec.md')
        self.file.write_bytes(b'edit kept by Main')
        with patch.object(os, 'unlink', side_effect=InterruptedError()), self.assertRaises(InterruptedError):
            self.documents.recover(self.root, self.main, draft, decision='keep')
        copy, = self.root.glob('.lu-retained-*')
        self.assertEqual(copy.read_bytes(), b'edit kept by Main')
        self.assertEqual(self.file.stat().st_nlink, 2)
        proof = dict(path=copy.name, sha256=hashlib.sha256(copy.read_bytes()).hexdigest())
        return draft, proof

    def test_checkpoint_between_retention_and_decision_presents_verified_capture(self):
        draft, proof = self.interrupted_retention()
        self.assertIsNone(self.recovery_receipt())
        checkpoint = work_state.freeze(self.conn, main=self.main.key)
        data = work_state.operation_data(self.conn, checkpoint)
        self.assertFalse(data['changes'])
        self.assertEqual(data['publications'][0]['phase'], 'conflict')
        self.assertNotIn('publication_recoveries', data)
        self.assertFalse(self.conn.execute("SELECT 1 FROM work_events WHERE kind='spec_published'").fetchone())
        capture = dict(draft=draft.draft_id, revision=draft.revision, proof=proof,
                       actor=self.main.key, generation=draft.owner_generation)
        self.assertEqual(data['publication_retentions'], [dict(capture, pending_decision=True)])
        raw, = self.conn.execute("SELECT payload FROM work_events WHERE kind='publication_retained'").fetchone()
        self.assertEqual(json.loads(raw)['payload'], capture)

    def cutover_fixture(self, checkpoint):
        successor = replace(self.main, session='next')
        with self.conn:
            self.conn.execute('UPDATE work_transfers SET end_seq=start_seq WHERE transfer=?', (checkpoint.transfer_id,))
            self.conn.execute('UPDATE work_scopes SET owner=?,generation=generation+1 WHERE scope=?',
                              (successor.key, checkpoint.scope_id))
        return successor

    def test_successor_reuses_capture_and_owns_only_the_keep_decision(self):
        draft, proof = self.interrupted_retention()
        checkpoint = work_state.freeze(self.conn, main=self.main.key)
        successor = self.cutover_fixture(checkpoint)
        current, = self.actions.proposals(self.conn, successor)
        self.documents.recover(self.root, successor, current, decision='keep')

        data = work_state.operation_data(self.conn, work_state.freeze(self.conn, main=successor.key))
        self.assertEqual(data['publication_retentions'], [
            dict(draft=draft.draft_id, revision=draft.revision, proof=proof, actor=self.main.key,
                 generation=draft.owner_generation, pending_decision=False)])
        self.assertEqual(data['publication_recoveries'], [
            dict(draft=draft.draft_id, revision=draft.revision, decision='keep', retained=[proof],
                 actor=successor.key, generation=draft.owner_generation + 1)])
        self.assertEqual(data['publications'][0]['phase'], 'conflict')
        self.assertFalse(self.conn.execute("SELECT 1 FROM work_events WHERE kind='spec_published'").fetchone())

    def test_reusing_legacy_retention_preserves_unknown_authority(self):
        emit = work_state.emit
        def legacy_writer(conn, scope, kind, payload, *, event_key):
            if kind == 'publication_retained':
                payload = {field: payload[field] for field in ('draft', 'revision', 'proof')}
            return emit(conn, scope, kind, payload, event_key=event_key)

        with patch.object(work_state, 'emit', side_effect=legacy_writer):
            draft, proof = self.interrupted_retention()
        checkpoint = work_state.freeze(self.conn, main=self.main.key)
        capture = dict(draft=draft.draft_id, revision=draft.revision, proof=proof)
        unknown = dict(capture, actor=None, generation=None)
        self.assertEqual(work_state.operation_data(self.conn, checkpoint)['publication_retentions'],
                         [dict(unknown, pending_decision=True)])
        successor = self.cutover_fixture(checkpoint)
        current, = self.actions.proposals(self.conn, successor)
        self.documents.recover(self.root, successor, current, decision='keep')
        data = work_state.operation_data(self.conn, work_state.freeze(self.conn, main=successor.key))
        self.assertEqual(data['publication_retentions'], [dict(unknown, pending_decision=False)])
        self.assertEqual(self.recovery_receipt()['actor'], successor.key)
        raw, = self.conn.execute("SELECT payload FROM work_events WHERE kind='publication_retained'").fetchone()
        self.assertEqual(json.loads(raw)['payload'], capture)

    def test_checkpoint_rejects_unknown_retention_format_before_its_cursor(self):
        self.interrupted_retention()
        with self.conn:
            self.conn.execute("""UPDATE work_events SET payload=json_set(payload,'$.version',2)
                                 WHERE kind='publication_retained'""")
        checkpoint = work_state.freeze(self.conn, main=self.main.key)
        with self.assertRaisesRegex(ValueError, 'Unsupported work event'):
            work_state.operation_data(self.conn, checkpoint)

    def test_checkpoint_projects_only_own_recoveries_including_legacy(self):
        draft = self.spec()
        self.file.write_text('human replacement')
        with self.assertRaises(ValueError): self.publish(draft)
        self.documents.recover(self.root,self.main,draft,decision='keep')
        with self.conn:
            legacy = dict(draft='historical',revision=2,decision='restore',generation=1)
            work_state.emit(self.conn,draft.scope_id,'publication_recovered',legacy,event_key='recovery:historical:2')
            other,_ = work_state.owner_scope(self.conn,'other-main')
            work_state.emit(self.conn,other,'publication_recovered',dict(legacy,actor='other-main'),event_key='recovery:historical:2')
            work_state.emit(self.conn, other, 'publication_retained',
                            dict(draft=draft.draft_id, revision=draft.revision, proof=dict(path='foreign', sha256='a'*64)),
                            event_key='foreign-retention')
        checkpoint = work_state.freeze(self.conn,main=self.main.key)
        data = work_state.operation_data(self.conn,checkpoint)
        self.assertFalse(data['changes'])
        self.assertEqual(data['publication_recoveries'],[
            dict(draft=draft.draft_id,revision=draft.revision,decision='keep',generation=draft.owner_generation,actor=self.main.key),
            dict(legacy,actor=None)])
        self.assertNotIn('publication_retentions', data)
        empty = work_state.freeze(self.conn,main='other-main')
        self.assertTrue({'proposals', 'publications', 'publication_retentions', 'publication_recoveries'}
                        .isdisjoint(work_state.operation_data(self.conn, empty)))

    def test_replay_after_unlink_preserves_absence(self):
        draft = self.spec()
        install = self.documents.install_file
        def crash(*args):
            install(*args)
            raise InterruptedError()
        with patch.object(self.documents,'install_file',side_effect=crash), self.assertRaises(InterruptedError):
            self.publish(draft)
        self.file.unlink()
        with self.assertRaises(ValueError): self.publish(draft)
        self.assertFalse(self.file.exists())
        self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertFalse(self.file.exists())
        with self.assertRaises(ValueError): self.publish(draft)
        self.prepare('to-spec',dict(kind='parent',draft=draft))

    def test_pending_backup_blocks_successor_until_panel_restores(self):
        import curses
        from left_undone import ui
        original = self.file.read_bytes()
        draft = self.spec()
        move = self.documents.move_new
        def crash(folder,source,target):
            move(folder,source,target)
            if source==self.file.name: raise InterruptedError()
        with patch.object(self.documents,'move_new',side_effect=crash), self.assertRaises(InterruptedError):
            self.publish(draft)
        self.assertFalse(self.file.exists())
        with self.assertRaises(ValueError): self.prepare('grill-with-docs',dict(kind='parent',draft=draft))
        with self.assertRaises(ValueError):
            self.documents.recover(self.root,self.main,replace(draft,owner_generation=9),decision='restore')
        win = Mock(); win.getmaxyx.return_value = (30,100)
        win.get_wch.side_effect = [curses.KEY_DOWN,curses.KEY_DOWN,'\n','\x1b','r']
        ui.planning_panel(win,self.root,self.store,self.main)
        self.assertEqual(self.file.read_bytes(),original)
        with self.assertRaises(ValueError): self.publish(draft)
        self.assertEqual(self.actions.preview(self.conn,self.main,draft),self.result)
        self.assertEqual(self.prepare('grill-with-docs',dict(kind='parent',draft=draft)).revision,2)
        self.assertFalse(self.conn.execute("SELECT 1 FROM work_events WHERE kind='spec_published'").fetchone())

    def test_late_result_during_freeze_is_retained_but_old_approval_fails(self):
        draft = self.prepare(); self.hook = lambda: work_state.freeze(self.conn,main=self.main.key)
        self.submit(draft)
        with self.assertRaises((RuntimeError,ValueError)): self.publish(draft)
        checkpoint = work_state.active_checkpoint(self.conn,self.main.key)
        data = work_state.operation_data(self.conn,checkpoint)
        self.assertEqual(data['proposals'][0]['result'],self.result)
        self.assertEqual(data['notices'][0]['delivery'],'pending')
        self.assertEqual(self.actions.preview(self.conn,self.main,draft),self.result)

    def test_recovery_respects_freeze_owner_and_occupied_destination(self):
        draft = self.spec()
        install = self.documents.install_file
        def crash(*args):
            install(*args)
            raise InterruptedError()
        with patch.object(self.documents,'install_file',side_effect=crash), self.assertRaises(InterruptedError):
            self.publish(draft)
        self.file.write_text('human edit')
        work_state.freeze(self.conn,main=self.main.key)
        with self.assertRaises(work_state.AssignmentFrozen):
            self.documents.recover(self.root,self.main,draft,decision='keep')
        self.assertEqual(self.conn.execute('SELECT phase FROM proposal_publications').fetchone()[0],'prepared')
        checkpoint = work_state.active_checkpoint(self.conn,self.main.key)
        self.assertEqual(work_state.operation_data(self.conn,checkpoint)['publications'][0]['phase'],'prepared')
        successor = self.cutover_fixture(checkpoint)
        with self.assertRaises(ValueError): self.documents.recover(self.root,self.main,draft,decision='restore')
        current, = self.actions.proposals(self.conn,successor)
        with self.assertRaises(ValueError): self.documents.recover(self.root,successor,current,decision='restore')
        self.assertEqual(self.file.read_text(),'human edit')
        self.documents.recover(self.root,successor,current,decision='keep')
        self.assertEqual(self.file.read_text(),'human edit')

    def test_question_is_not_a_ready_proposal(self):
        draft = self.prepare()
        def gap(): raise dispatch.dispatch_plan.Clarification('Which file format?')
        self.hook = gap
        self.submit(draft)
        self.assertEqual(self.actions.preview(self.conn,self.main,draft),'Which file format?')
        self.assertEqual(self.conn.execute('SELECT count(*) FROM dispatch_notifications').fetchone()[0],0)

    def test_selection_change_and_sensitive_document_rejected(self):
        draft = self.spec()
        self.store.add('task','Also implement this'); self.store.toggle(self.store.items()[0]['id'])
        with self.assertRaises(ValueError): self.publish(draft)
        for name in ('api-tokens.md','sessions/history.md'):
            with self.subTest(name=name), self.assertRaises(ValueError): self.actions.doc_name(name)

    def test_retargeted_ready_event_cannot_complete_or_add_work(self):
        from left_undone.curation import Curator
        self.store.add('task','Implementation'); item = self.store.items()[0]['id']; self.store.toggle(item)
        draft = self.prepare('to-spec',dict(kind='target',path='spec.md'))
        successor = replace(self.main,session='next',pane='p2',pid=456)
        def switch():
            with self.conn:
                self.conn.execute('UPDATE work_scopes SET owner=?,generation=generation+1 WHERE scope=?',(successor.key,draft.scope_id))
                notifications.retarget_pending(self.conn,draft.scope_id,owner_generation=2)
        self.hook = switch
        self.submit(draft)
        self.assertEqual(self.conn.execute('SELECT owner,generation FROM dispatch_notifications').fetchone()[:],(successor.key,2))
        with patch.object(notifications,'target',return_value=successor):
            with self.assertRaises(ValueError): self.publish(draft)
            current, = self.actions.proposals(self.conn,successor)
            self.assertEqual(current,replace(draft,owner_generation=2))
            self.publish(current)
        store = ProjectStore(self.root/'state.db',successor.key,self.project); self.addCleanup(store.close)
        analyze = Mock(return_value=dict(complete=True,done=[dict(id=item,evidence='shortcuts')],
                       add=[dict(text='Unapproved step',scope='session',evidence='shortcuts')],
                       duplicate=[],update=[],conflicts=[]))
        curator = Curator(store,analyze)
        with patch.object(notifications,'target',side_effect=ValueError('offline')):
            notifications.drain(self.root,self.conn,owner=successor.key,review_event=curator.review_event)
        analyze.assert_called_once()
        self.assertEqual(self.conn.execute('SELECT delivery,curation FROM dispatch_notifications').fetchone()[:],('pending','reviewed'))
        self.assertEqual([row[:] for row in self.conn.execute('SELECT text,status,selected FROM items')],[('Implementation','open',1)])

    def test_edit_at_backup_rename_is_restored_without_overwrite(self):
        draft = self.spec(); move = self.documents.move_new
        def race(folder,source,target):
            if source=='spec.md': self.file.write_text('human version during rename')
            move(folder,source,target)
        with patch.object(self.documents,'move_new',side_effect=race), self.assertRaises(ValueError): self.publish(draft)
        self.assertEqual(self.file.read_text(),'human version during rename')
        self.assertEqual(self.actions.preview(self.conn,self.main,draft),self.result)

    def test_competing_specs_cannot_overwrite_winner_or_demote_confirmation(self):
        first = self.spec()
        self.result = 'A different direction'
        second = self.spec()
        self.publish(first)
        with self.assertRaises(ValueError): self.publish(second)
        self.assertEqual(self.file.read_text(),self.actions.preview(self.conn,self.main,first))
        self.file.write_text('human edit after successful publication')
        with self.assertRaises(ValueError): self.publish(first)
        self.assertEqual(dict(self.conn.execute('SELECT draft,phase FROM proposal_publications')),
                         {first.draft_id:'confirmed',second.draft_id:'conflict'})

    def test_new_document_and_recover_published_before_confirmation(self):
        draft = self.prepare(); self.submit(draft)
        original = work_state.emit
        def crash(*args,**kwargs):
            if args[2]=='spec_published': raise InterruptedError('before DB confirmation')
            return original(*args,**kwargs)
        with patch.object(work_state,'emit',side_effect=crash), self.assertRaises(InterruptedError): self.publish(draft)
        self.assertEqual(self.conn.execute('SELECT phase FROM proposal_publications').fetchone()[0],'published')
        path = self.project/('spec-'+draft.draft_id+'.md'); inode = path.stat().st_ino
        self.assertEqual(self.publish(draft),path)
        self.assertEqual(path.stat().st_ino,inode)
        self.assertEqual(path.read_text(),self.result)
