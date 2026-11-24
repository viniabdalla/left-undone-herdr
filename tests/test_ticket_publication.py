"""Publication through the P proposal and the shared work state."""
import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from left_undone import actions, dispatch, documents, methods, notifications, ui, work_state as ws
from left_undone.projects import ProjectStore
from left_undone.runtime import Binding
from test_work_state import activate_disposable_copy, remove_orchestration_layout


class TicketPublicationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.project = base / 'project'
        self.project.mkdir()
        self.spec = self.project / 'spec.md'
        self.spec.write_text('# Existing spec\n')
        self.root = base / 'state'
        self.main = Binding('codex', 'main', str(base / 'account'), 'pane', 'term', 'workspace',
                            str(base / 'history'), 123, 'start')
        Path(self.main.history).touch()
        self.store = ProjectStore(self.root / 'state.db', self.main.key, self.project)
        self.addCleanup(self.store.close)
        self.conn = self.store.conn
        methods.install_initial(self.root, methods.DATA)
        verify = patch.object(dispatch, 'verify', return_value=dict(
            workspace_id=self.main.workspace, cwd=str(self.project)))
        verify.start()
        self.addCleanup(verify.stop)

    def prepare(self, parent=None):
        inputs = (dict(kind='document', path=self.spec.name),) if parent is None else (
            dict(kind='parent', draft=parent),)
        return actions.prepare(self.root, self.main, 'to-tickets', inputs)

    def receive(self, draft, tickets):
        return self.receive_text(draft, json.dumps(tickets))

    def receive_text(self, draft, text):
        # Stand in for the authenticated child registered by actions.submit.
        with self.conn:
            self.conn.execute("UPDATE planning_drafts SET state='running',actor='test-child' "
                              "WHERE draft=? AND revision=?", (draft.draft_id, draft.revision))
        actions.receive(self.conn, draft, text, actor='test-child')
        return draft

    def ticket(self, number='T01', blockers=(), **fields):
        return dict(id=number, outcome='Observe ' + number, criteria=['Verify ' + number],
                    spec=self.spec.name, blockers=list(blockers), **fields)

    def publish(self, draft, tickets, revision=None, main=None):
        return ws.publish_tickets(self.conn, draft, tickets, approval_revision=(
            draft.revision if revision is None else revision), main=self.main.key if main is None else main)

    def assert_unpublished(self):
        for table in ('items', 'work_jobs', 'dispatches', 'work_results', 'work_acceptances',
                      'work_contracts', 'ticket_publications', 'published_tickets', 'ticket_blockers'):
            self.assertEqual(self.conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 0, table)

    def test_approved_graph_publishes_stable_ids_once(self):
        tickets = (self.ticket(), self.ticket('T02', ['T01']))
        draft = self.receive(self.prepare(), tickets)
        with patch.object(dispatch, 'send', side_effect=AssertionError('must not dispatch')), \
                patch.object(actions, 'submit', side_effect=AssertionError('must not launch')):
            first = self.publish(draft, tickets)
            repeated = self.publish(draft, tickets)
        first_ids = [(ref.work_id, ref.item_id) for ref in first]
        repeated_ids = [(ref.work_id, ref.item_id) for ref in repeated]
        self.assertEqual(first_ids, repeated_ids)
        self.assertEqual(len(set(first_ids)), 2)
        self.assertEqual(ws.frontier(self.conn, draft.scope_id), first[:1])
        self.assertEqual(len(self.store.items()), 2)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM dispatches').fetchone()[0], 0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM work_results').fetchone()[0], 0)
        for ref in first:
            self.assertIsNone(ref.result_revision)
            actor, assigned = self.conn.execute('SELECT actor,assigned FROM work_jobs WHERE work=?',
                                                (ref.work_id,)).fetchone()
            self.assertEqual((actor, assigned), (None, None))
        self.assertEqual([row[0] for row in self.conn.execute('SELECT method_pin FROM work_contracts')],
                         [None, None])
        self.store.done([first[0].item_id])
        self.assertEqual(ws.frontier(self.conn, draft.scope_id), first[:1])

    def test_cycle_missing_dependency_and_stale_approval_rejected(self):
        for invalid in (
            (self.ticket(blockers=['T02']), self.ticket('T02', ['T01'])),
            (self.ticket(blockers=['absent']),),
            (self.ticket(), self.ticket()),
            (dict(self.ticket(), outcome=' '),),
            (dict(self.ticket(), criteria=[]),),
            (dict(self.ticket(), spec='foreign.md'),),
        ):
            with self.subTest(graph=invalid):
                draft = self.receive(self.prepare(), invalid)
                with self.assertRaises(ws.InvalidGraph):
                    self.publish(draft, invalid)
                self.assert_unpublished()
        tickets = (self.ticket(),)
        draft = self.receive(self.prepare(), tickets)
        with self.assertRaises(ws.StaleWork):
            self.publish(draft, tickets, revision=draft.revision + 1)
        with self.assertRaises(ws.StaleWork):
            self.publish(draft, (dict(tickets[0], outcome='Unseen outcome'),))
        self.prepare(draft)
        with self.assertRaises(ws.StaleWork):
            self.publish(draft, tickets)
        draft = self.receive(self.prepare(), tickets)
        self.spec.write_text('# Concurrent edit\n')
        with self.assertRaises(ws.StaleWork):
            self.publish(draft, tickets)
        self.assert_unpublished()

    def test_existing_spec_can_start_at_ticket_split(self):
        draft = self.prepare()
        self.assertEqual(draft.action, 'to-tickets')
        self.assertEqual(len(actions.proposals(self.conn, self.main)), 1)
        saved = json.loads(actions.row_for(self.conn, draft)['inputs'])
        self.assertEqual(saved['documents'][0]['text'], self.spec.read_text())
        self.assertIsNone(saved['parent'])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM proposal_publications').fetchone()[0], 0)
        packet = methods.packet_for_pin(self.root, draft.pin)
        tickets = (self.ticket(),)

        def planner(kind, job, env, question_status, *, on_child):
            self.assertEqual(kind, self.main.kind)
            self.assertIn(packet.instructions, job['brief'])
            for resource in packet.resources:
                self.assertIn(resource.content, job['brief'])
            self.assertIn('Return a bare JSON array', job['brief'])
            on_child(Mock())
            return json.dumps(tickets)

        with patch.object(actions.dispatch_plan, 'run', side_effect=planner), \
                patch.object(dispatch, 'planner_identity', return_value={'pid': 7}):
            actions.submit(self.root, self.main, draft)
        self.assertEqual(actions.ticket_result(actions.preview(self.conn, self.main, draft)), tickets)
        self.assert_unpublished()

    def test_parent_and_historical_items_remain_open(self):
        self.store.add('task', 'Implement the spec', 'parent')
        self.store.add('task', 'Historical original text', 'historical')
        parent, historical = self.store.items()
        self.store.toggle(parent['id'])
        self.store.toggle(historical['id'])
        tickets = (self.ticket(), self.ticket('T02', ['T01'], item=historical['id']))
        refs = self.publish(self.receive(self.prepare(), tickets), tickets)
        current = {item['id']: item for item in self.store.items()}
        parent_item = current[parent['id']]
        self.assertEqual(parent_item['status'], 'open')
        self.assertEqual(parent_item['selected'], 1)
        self.assertEqual(refs[1].item_id, historical['id'])
        self.assertEqual(current[historical['id']]['status'], 'open')
        for field in ('session', 'text', 'origin', 'source', 'selected'):
            self.assertEqual(current[historical['id']][field], historical[field] if field != 'selected' else 1)
        self.assertEqual(len(current), 3)

    def test_changed_physical_item_identity_invalidates_mapping(self):
        self.store.add('task', 'Historical item', 'original')
        item, = self.store.items()
        self.store.toggle(item['id'])
        tickets = (self.ticket(item=item['id']),)
        draft = self.receive(self.prepare(), tickets)
        with self.conn:
            self.conn.execute("UPDATE items SET source='replacement' WHERE id=?", (item['id'],))
        with self.assertRaises(ws.StaleWork):
            self.publish(draft, tickets)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM work_jobs').fetchone()[0], 0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM ticket_publications').fetchone()[0], 0)

    def test_spec_split_requires_confirmed_publication_and_keeps_bundle(self):
        draft = actions.prepare(self.root, self.main, 'to-spec',
                                (dict(kind='target', path=self.spec.name),))
        self.receive_text(draft, '# Reviewed proposal\n')
        with self.assertRaises(ws.StaleWork):
            self.prepare(draft)
        with patch.object(notifications, 'target', return_value=self.main):
            documents.publish(self.root, draft, approval_revision=draft.revision)
        with patch.object(methods, 'default_bundle', side_effect=AssertionError('changed bundle')):
            split = self.prepare(draft)
            retry = self.prepare(split)
        self.assertEqual(split.pin.bundle_sha256, draft.pin.bundle_sha256)
        self.assertEqual(retry.pin, split.pin)
        material = json.loads(actions.row_for(self.conn, retry)['inputs'])
        self.assertEqual(material['documents'][0]['text'], '# Reviewed proposal\n')

    def test_json_duplicate_keys_rejected_and_panel_approves_separately(self):
        text = '[{"id":"T01","id":"T02"}]'
        bad = self.receive_text(self.prepare(), text)
        with self.assertRaises(ws.InvalidGraph):
            self.publish(bad, (self.ticket(),))
        self.assert_unpublished()
        tickets = (self.ticket(), self.ticket('T02', ['T01']))
        win = Mock()
        win.getmaxyx.return_value = (30, 100)
        win.get_wch.side_effect = ['\x1b', '\x1b']

        def propose(root, binding, draft):
            self.receive(draft, tickets)

        with patch.object(ui, 'choose_row', side_effect=lambda win, rows, title: rows[-1]['id']), \
                patch.object(ui, 'text_prompt', return_value=self.spec.name), \
                patch.object(actions, 'submit', side_effect=propose) as submit:
            ui.planning_panel(win, self.root, self.store, self.main)
            self.assert_unpublished()
        draft, _ = actions.proposals(self.conn, self.main)
        submit.assert_called_once_with(self.root, self.main, draft)
        win.get_wch.side_effect = ['\x1b', 'a']
        with patch.object(ui, 'choose_row', return_value=2), \
                patch.object(dispatch, 'send', side_effect=AssertionError('must not dispatch')):
            ui.planning_panel(win, self.root, self.store, self.main)
        self.assertEqual(len(self.store.items()), 2)

    def test_external_edit_during_publication_rolls_back_all_rows(self):
        tickets = (self.ticket(), self.ticket('T02', ['T01']))
        draft = self.receive(self.prepare(), tickets)
        assign = ws.assign

        def edit_after_first(*args):
            assign(*args)
            self.spec.write_text('# Concurrent edit during insert\n')

        with patch.object(ws, 'assign', side_effect=edit_after_first), self.assertRaises(ws.StaleWork):
            self.publish(draft, tickets)
        self.assert_unpublished()
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM item_creation').fetchone()[0], 0)

    def deliver_blocker(self, blocker):
        # Attach a simulated running dispatch to the published ID as LU07 will do.
        with self.conn:
            self.conn.execute('''INSERT INTO dispatches(parent,item,task,ticket,receipt,binding,cwd,state)
                VALUES(?,?,?,?,?,?,?,'running')''', (self.main.key, blocker.item_id, 'Observe T01',
                blocker.work_id, 'fixture-receipt', json.dumps(asdict(self.main)), str(self.project)))
            self.conn.execute('UPDATE work_jobs SET actor=?,assigned=? WHERE work=?',
                              ('worker', ws.encode(blocker), blocker.work_id))
        return ws.record_result(self.conn, blocker, 'Observed T01', actor='worker')

    def complete_handoff(self, cp, target, *, check_cutover=None):
        ws.register_candidate(self.conn, cp, target)
        seq = ws.presented_seq(self.conn, cp)

        def receipts(seq, turns):
            # Only the H transport and transcript-verification layer is simulated.
            with self.conn:
                self.conn.executemany('INSERT INTO handoff_turns VALUES(?,?,?,?,?,?)',
                    ((f'{cp.transfer_id}:{verb}', cp.transfer_id, actor, seq, verb, '{}') for actor, verb in turns))

        receipts(seq, [(cp.owner, 'NOTE'), (cp.owner, 'RELEASE'),
                       (target.key, 'SYNTHESIS'), (target.key, 'ACCEPT')])
        ws.acknowledge(self.conn, cp, target.key, seq, actor=cp.owner, step='release')
        ws.acknowledge(self.conn, cp, target.key, seq, actor=target.key, step='accept')
        owner = ws.transfer(self.conn, cp, successor=target.key, accepted_seq=seq, recovery_authorization=None)
        if check_cutover is not None:
            check_cutover()
        receipts(owner.event_seq, [(target.key, 'CHECK'), (cp.owner, 'FINAL')])
        ws.finish_handoff(self.conn, cp, target.key, None)

    def test_frontier_requires_current_lu05_acceptance(self):
        tickets = (self.ticket(), self.ticket('T02', ['T01']))
        draft = self.receive(self.prepare(), tickets)
        blocker, child = self.publish(draft, tickets)
        result = self.deliver_blocker(blocker)
        self.assertEqual(ws.frontier(self.conn, draft.scope_id), ())
        with self.conn:
            self.conn.execute('INSERT INTO work_legacy_done VALUES(?)', (blocker.item_id,))
            self.conn.execute('INSERT INTO work_acceptances VALUES(?,?,?,?,?,?,?,?)',
                              (blocker.work_id, blocker.item_id, 1, 1, 1, 0, self.main.key, 'Stale fixture'))
        self.assertEqual(ws.frontier(self.conn, draft.scope_id), ())
        with self.conn:
            self.conn.execute('DELETE FROM work_acceptances WHERE work=?', (blocker.work_id,))
        ws.verdict(self.conn, result, main=self.main.key, accepted=(blocker.item_id,), reason='Verified')
        self.assertEqual(ws.frontier(self.conn, draft.scope_id), (child,))
        with self.conn:
            self.conn.execute('UPDATE work_jobs SET attempt=attempt+1 WHERE work=?', (blocker.work_id,))
        self.assertEqual(ws.frontier(self.conn, draft.scope_id), ())

    def test_frontier_preserves_an_accepted_blocker_across_completed_handoffs(self):
        tickets = (self.ticket(), self.ticket('T02', ['T01']))
        draft = self.receive(self.prepare(), tickets)
        scope = draft.scope_id
        blocker, child = self.publish(draft, tickets)
        result = self.deliver_blocker(blocker)
        ws.verdict(self.conn, result, main=self.main.key, accepted=(blocker.item_id,), reason='Verified')
        query = 'SELECT * FROM work_acceptances WHERE work=?'
        receipt = tuple(self.conn.execute(query, (blocker.work_id,)).fetchone())
        self.assertEqual(ws.frontier(self.conn, scope), (child,))

        middle = replace(self.main, kind='claude', session='middle', pid=124)
        successor = replace(self.main, session='successor', pid=125)
        first = ws.freeze(self.conn, main=self.main.key)
        self.complete_handoff(first, middle, check_cutover=lambda: self.assertEqual(ws.frontier(self.conn, scope), ()))
        self.assertEqual(ws.frontier(self.conn, scope), (replace(child, owner_generation=2),))
        second = ws.freeze(self.conn, main=middle.key)
        self.complete_handoff(second, successor, check_cutover=lambda: self.assertEqual(ws.frontier(self.conn, scope), ()))
        self.assertEqual(ws.frontier(self.conn, scope), (replace(child, owner_generation=3),))
        self.assertEqual(tuple(self.conn.execute(query, (blocker.work_id,)).fetchone()), receipt)

        with self.conn:
            foreign, _ = ws.owner_scope(self.conn, 'another-conversation')
            self.conn.execute("INSERT INTO work_results VALUES(?,2,?,'worker','done',?)",
                              (blocker.work_id, ws.encode(replace(result.work, result_revision=2)),
                               'Revised evidence awaiting a verdict'))
        for statement, args in (
            ('UPDATE work_acceptances SET main=? WHERE work=?', (middle.key, blocker.work_id)),
            ('UPDATE work_acceptances SET generation=0 WHERE work=?', (blocker.work_id,)),
            ('UPDATE main_handoffs SET checked=0 WHERE transfer=?', (first.transfer_id,)),
            ('UPDATE work_transfers SET scope=? WHERE transfer=?', (foreign, first.transfer_id)),
            ('UPDATE work_scopes SET generation=4 WHERE scope=?', (scope,)),
            ('UPDATE work_jobs SET contract=2 WHERE work=?', (blocker.work_id,)),
            ('UPDATE work_jobs SET attempt=2 WHERE work=?', (blocker.work_id,)),
            ('UPDATE work_jobs SET revision=2 WHERE work=?', (blocker.work_id,)),
        ):
            with self.subTest(statement=statement):
                self.conn.execute('SAVEPOINT probe')
                try:
                    self.conn.execute(statement, args)
                    self.assertEqual(ws.frontier(self.conn, scope), ())
                finally:
                    self.conn.execute('ROLLBACK TO probe')
                    self.conn.execute('RELEASE probe')

    def test_handoff_retains_graph_and_requires_current_main_and_scope(self):
        private = ProjectStore(self.root / 'state.db', 'unrelated', self.project)
        self.addCleanup(private.close)
        private.add('task', 'Private item', 'private')
        foreign, = private.items()
        bad = (self.ticket(item=foreign['id']),)
        with self.assertRaises(ws.InvalidGraph):
            self.publish(self.receive(self.prepare(), bad), bad)
        first = (self.ticket(),)
        published = self.receive(self.prepare(), first)
        ref, = self.publish(published, first)
        second = (self.ticket('T02'),)
        pending = self.receive(self.prepare(), second)
        cp = ws.freeze(self.conn, main=self.main.key)
        data = ws.operation_data(self.conn, cp)
        self.assertEqual([i['id'] for i in data['items']], [ref.item_id])
        self.assertEqual(data['published_tickets'][0]['work'], ref.work_id)
        with self.assertRaises(ws.AssignmentFrozen):
            self.publish(pending, second)

        target = replace(self.main, kind='claude', session='successor', pid=124)
        self.complete_handoff(cp, target)
        with self.assertRaises(ws.StaleWork):
            self.publish(pending, second)
        with self.assertRaises(ws.StaleWork):
            self.publish(pending, second, main=target.key)
        fresh, prior, _ = actions.proposals(self.conn, target)
        self.assertEqual(fresh.draft_id, pending.draft_id)
        with self.assertRaises(ws.StaleWork):
            self.publish(prior, first, main=target.key)
        second_ref, = self.publish(fresh, second, main=target.key)
        self.assertEqual(ws.frontier(self.conn, cp.scope_id), (replace(ref, owner_generation=2), second_ref))
        origins = dict(self.conn.execute('SELECT id,session FROM items'))
        self.assertEqual(origins, {ref.item_id: self.main.key, second_ref.item_id: target.key,
                                   foreign['id']: private.session})

    def test_offline_v9_migration_preserves_planning_and_rejects_old_writers(self):
        self.store.add('task', 'Keep selection')
        self.store.toggle(self.store.items()[0]['id'])
        self.store.commit_line({'offset': 17}, [], {})
        spec = actions.prepare(self.root, self.main, 'to-spec', (dict(kind='target', path=self.spec.name),))
        self.receive_text(spec, '# Proposed\n')
        self.conn.execute("INSERT INTO proposal_publications VALUES(?,?,'prepared',?,'nonce')",
                          (spec.draft_id, spec.revision, spec.owner_generation))
        self.conn.commit()
        path = self.root / 'migration' / 'state.db'
        path.parent.mkdir()
        journal = path.parent / 'fixture.renewal.json'
        journal.write_text('{"legacy":"keep"}')
        with closing(sqlite3.connect(path)) as old:
            self.conn.backup(old)
            ws.setup(old)
            with old:
                remove_orchestration_layout(old)
                for table in ('ticket_blockers', 'published_tickets', 'ticket_publications'):
                    old.execute(f'DROP TABLE {table}')
                for action in ('insert', 'update', 'delete'):
                    old.execute(f'DROP TRIGGER writer_v2_items_{action}')
                ws.fence(old, 'items', planning=True)
                old.execute('UPDATE work_schema SET min_reader=9,min_writer=9')
            tables = ('items', 'cursors', 'planning_drafts', 'proposal_publications', 'work_events',
                      'dispatch_notifications', 'project_selections')
            before = {table: old.execute(f'SELECT * FROM {table}').fetchall() for table in tables}
            for check in (ws.preflight, ws.setup):
                with self.assertRaisesRegex(RuntimeError, 'offline rollout'):
                    check(old)
            old.create_function('left_undone_writer_v10', 0, None)
            activate_disposable_copy(path)
            self.assertEqual(old.execute('SELECT * FROM work_schema').fetchone(), (1, 11, 11))
            for table in tables:
                self.assertEqual(old.execute(f'SELECT * FROM {table}').fetchall(), before[table])
            with self.assertRaises(sqlite3.OperationalError), old:
                old.execute('UPDATE items SET status=\'done\'')
            self.assertEqual(journal.read_text(), '{"legacy":"keep"}')


    def test_offline_v10_migration_preserves_receipts_and_unknown_plan_pin(self):
        with self.conn:
            self.conn.execute("INSERT INTO dispatches(parent,item,task,ticket,receipt,binding,cwd,state,plan,work_version)"
                              " VALUES(?,1,'Historical plan','old-plan','old-receipt',?,?,'planned',1,1)",
                              (self.main.key,json.dumps(asdict(self.main)),str(self.project)))
        path = self.root/'migration-v10'/'state.db'
        path.parent.mkdir()
        journal = path.parent/'legacy.renewal.json'
        journal.write_text('{"receipt":"old-receipt"}')
        with closing(sqlite3.connect(path)) as old:
            self.conn.backup(old)
            ws.setup(old)
            with old:
                remove_orchestration_layout(old)
                old.execute('UPDATE work_schema SET min_reader=10,min_writer=10')
            before = old.execute('SELECT * FROM dispatches').fetchall()
            with self.assertRaisesRegex(RuntimeError,'offline rollout'):
                ws.preflight(old)
            old.create_function('left_undone_writer_v11',0,None)
            activate_disposable_copy(path)
            self.assertEqual(old.execute('SELECT * FROM work_schema').fetchone(),(1,11,11))
            self.assertEqual(old.execute('SELECT * FROM dispatches').fetchall(),before)
            self.assertEqual(old.execute('SELECT COUNT(*) FROM dispatch_requests').fetchone()[0],0)
            self.assertEqual(journal.read_text(),'{"receipt":"old-receipt"}')
            with self.assertRaises(sqlite3.OperationalError), old:
                old.execute("UPDATE dispatches SET state='launch' WHERE ticket='old-plan'")
        with closing(sqlite3.connect(path)) as current:
            ws.setup(current)
            self.assertEqual(ws.preflight(current),1)
            self.assertEqual(current.execute("SELECT receipt FROM dispatches WHERE ticket='old-plan'").fetchone()[0],
                             'old-receipt')
