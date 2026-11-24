import io
import json
import curses
import errno
import os
import sqlite3
import subprocess
from collections import Counter
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from left_undone import agents, dispatch, manual_review, methods, runtime, ui, work_state

from test_dispatch import DispatchFixture
from test_work_state import activate_disposable_copy, remove_orchestration_layout


class DeliveryReviewTests(DispatchFixture):
    def setUp(self):
        super().setUp()
        history = self.root / "main.jsonl"
        history.touch()
        self.parent = replace(self.parent, history=str(history))
        self.git('init', '-q')
        self.git('config', 'user.name', 'Review fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        (self.root / '.gitignore').write_text('state.db*\n*.jsonl\nmethods/\n')
        (self.root / 'README.md').write_text('Old command\n')
        self.git('add', '.gitignore', 'README.md')
        self.git('commit', '-qm', 'Disposable review base')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.bundle = methods.install_initial(self.root, Path(methods.__file__).with_name('methods_data'))
        with self.conn:
            self.conn.execute("UPDATE dispatches SET brief='Acceptance criteria:\n- [ ] Document the command\n- [ ] Show its output'")
        self.start_worker()
        self.deliver()
        (self.root / 'README.md').write_text('Use tool --check\nExpected output: Ready\n')

    def git(self, *args):
        return subprocess.check_output(['git', '-c', 'core.hooksPath=/dev/null',
                                        '-C', str(self.root), *args], text=True)

    def deliver(self, previous=None):
        self.revision = dispatch.report(self.conn, self.job['receipt'], 'done', 'README command added',
                                        previous_result=previous)
        self.ref = work_state.ResultRef(work_state.current_ref(self.conn, self.job['ticket']), self.revision)

    def prepare(self, *, base=None, independent=False):
        with patch.object(manual_review, 'verify'):
            return manual_review.review_delivery(self.store, self.parent, self.ref,
                                                 base=self.base if base is None else base,
                                                 independent=independent)

    def request_review(self, *, independent=False):
        row, = dispatch.records(self.conn, self.parent.key)
        with patch.object(dispatch, 'send') as send, patch.object(manual_review, 'verify'):
            report = dispatch.request_verdict(self.conn, self.parent, self.root, row['dispatch_id'],
                                              row['attempt'], base=self.base, independent=independent)
        token, = self.conn.execute('SELECT token FROM dispatch_reviews').fetchone()
        return token, report, send

    def assessment(self, report, *, omit=None):
        return {axis: {key: dict(status='proved', source='diff', quote='+Use tool --check',
                                 reason='The diff documents the command and its expected output.')
                       for key in criteria if key != omit}
                for axis, criteria in report['axes'].items()}

    def replace_brief(self, brief):
        with self.conn:
            self.conn.execute('UPDATE work_contracts SET brief=? WHERE work=?', (brief, self.job['ticket']))

    def together(self, objectives, brief, result='Grouped delivery'):
        self.store.toggle(self.job['item'])
        for objective in objectives:
            self.store.add('task', objective)
        for item in self.store.items():
            if item['id'] != self.job['item']:
                self.store.toggle(item['id'])
        with patch.object(dispatch, 'send'):
            dispatch.request(self.store, self.parent, self.root, together=True)
        job = self.conn.execute('SELECT * FROM dispatches WHERE ticket<>?', (self.job['ticket'],)).fetchone()
        with self.conn:
            self.conn.execute('UPDATE dispatches SET brief=? WHERE ticket=?', (brief, job['ticket']))
        self.start_worker(job)
        dispatch.report(self.conn, job['receipt'], 'done', result)
        return next(row for row in dispatch.records(self.conn, self.parent.key) if row['work_id'] == job['ticket'])

    def verdict_cli(self, token, outcome, body='', *args):
        with patch('sys.stdin', io.StringIO(body)), patch('sys.stdout', new_callable=io.StringIO) as output:
            dispatch.main('dispatch-verdict', ['--state', str(self.root), '--ticket', token,
                                                '--outcome', outcome, *args])
        return output.getvalue()

    def test_standards_are_filtered_before_any_read(self):
        (self.root / 'README.md').write_text('Old command\n')
        for folder, content in (('.', 'Root conventions'), ('docs', 'Relevant conventions'),
                                ('private', 'Private rules'), ('elsewhere', 'Unrelated rules')):
            directory = self.root / folder
            directory.mkdir(exist_ok=True)
            (directory / 'AGENTS.md').write_text(content + '\n')
        (self.root / 'docs/README.md').write_text('Old\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'Standards fixtures')
        self.base = self.git('rev-parse', 'HEAD').strip()
        (self.root / 'docs/README.md').write_text('New\n')
        self.replace_brief('Review path: docs/README.md')
        with patch.object(manual_review, 'review_file', wraps=manual_review.review_file) as read:
            report = self.prepare()
        self.assertEqual({call.args[1] for call in read.call_args_list}, {'AGENTS.md', 'docs/AGENTS.md'})
        self.assertEqual({key for key in report['evidence'] if key.startswith('standard:')},
                         {'standard:AGENTS.md', 'standard:docs/AGENTS.md'})

    def test_together_partial_acceptance_requires_shared_brief_and_spec(self):
        (self.root / 'common.md').write_text('## Acceptance criteria\n- Show the output\n')
        (self.root / 'second.md').write_text('## Acceptance criteria\n- Verify the second route\n')
        row = self.together(['Document the command', 'Spec: second.md'],
                            'Spec: common.md\n\n## Acceptance criteria\n- Record the execution\n')
        with patch.object(dispatch, 'send'):
            report = dispatch.request_verdict(self.conn, self.parent, self.root, row['dispatch_id'], 0,
                                              base=self.base)
        token, = self.conn.execute('SELECT token FROM dispatch_reviews').fetchone()
        first, second = report['material']['opened']
        answers = self.assessment(report)
        for key, entry in report['axes']['spec'].items():
            if entry['text'] in ('Show the output', 'Record the execution'):
                del answers['spec'][key]
        self.verdict_cli(token, 'review', json.dumps(answers))
        with self.assertRaisesRegex(ValueError, 'both review axes'):
            self.verdict_cli(token, 'done', 'Shared proof missing', '--accept', str(first))
        criteria = report['axes']['spec'].values()
        for item in (first, second):
            self.assertTrue({'Show the output','Record the execution'} <=
                            {entry['text'] for entry in criteria if entry['item'] == item})
        self.assertNotIn('Verify the second route', {entry['text'] for entry in criteria if entry['item'] == first})
        self.verdict_cli(token, 'review', json.dumps(self.assessment(report)))
        self.verdict_cli(token, 'done', 'The first objective and shared criteria are proved', '--accept', str(first))
        self.assertIn(second, [item['id'] for item in self.store.items()])

    def test_final_native_verification_follows_material_reads(self):
        recheck = manual_review.recheck_delivery
        for problem in (RuntimeError('Conversation replaced'), runtime.AgentBusy('Main started a turn'), None):
            with self.subTest(problem=str(problem)):
                verified_for_transport = False
                state = None

                def read(*args):
                    nonlocal state
                    in_flight = self.conn.execute('SELECT 1 FROM dispatch_reviews').fetchone()
                    if in_flight and (verified_for_transport or rechecks.call_count == 2):
                        # Arrange the change in the final read. The guard below detects
                        # any additional read which could repeat this race.
                        state = problem
                    return recheck(*args)

                def verify(binding, *, ready=False):
                    nonlocal verified_for_transport
                    self.assertTrue(ready)
                    verified_for_transport = True
                    if state:
                        raise state

                def handoff(*args, **kwargs):
                    self.assertFalse(verified_for_transport, 'Heavy read after verifying native transport')
                    return read(*args, **kwargs)

                row = dispatch.records(self.conn, self.parent.key)[0]
                with (patch.object(manual_review, 'recheck_delivery', side_effect=handoff) as rechecks,
                      patch.object(runtime, 'verify', side_effect=verify),
                      patch.object(runtime, 'herdr') as native):
                    def request():
                        dispatch.request_verdict(self.conn, self.parent, self.root, row['dispatch_id'],
                                                 row['attempt'], base=self.base)
                    if problem:
                        with self.assertRaisesRegex(type(problem), str(problem)):
                            request()
                        native.assert_not_called()
                    else:
                        request()
                        native.assert_called_once()
                token, = self.conn.execute('SELECT token FROM dispatch_reviews').fetchone()
                self.assertEqual(dispatch.read_delivery_review(self.conn, token)['request_state'],
                                 'prepared' if problem else 'submitted')

    def test_round_one_requires_a_fresh_review_for_pending_old_proof(self):
        token, report, _ = self.request_review()
        dispatch.save_verdict(self.conn, token, 'review', self.assessment(report))
        with self.conn:
            self.conn.execute("UPDATE delivery_reviews SET report=json_set(report,'$.version',1) WHERE token=?",
                              (token,))
        with self.assertRaises(ValueError):
            self.verdict_cli(token, 'done', 'Review predates the current proof rules')
        self.assertEqual(len(self.store.items()), 1)
        fresh, renewed, _ = self.request_review()
        self.assertNotEqual(fresh, token)
        self.assertEqual(renewed['pin'], report['pin'])
        self.assertEqual(renewed['supersedes'], token)
        self.assertTrue(all(item['status'] == 'missing' for axis in renewed['axes'].values()
                            for item in axis.values()))

    def test_callback_rechecks_physical_caller_after_reading_material(self):
        token, report, _ = self.request_review()
        dispatch.save_verdict(self.conn, token, 'review', self.assessment(report))
        recheck = manual_review.recheck_delivery

        def changed(*args):
            result = recheck(*args)
            self.lineage[self.parent.pid] = 'other-process'
            return result

        with patch.object(manual_review, 'recheck_delivery', side_effect=changed):
            with self.assertRaisesRegex(ValueError, 'verified conversation'):
                self.verdict_cli(token, 'done', 'Proof from the previous process')
        self.assertEqual(len(self.store.items()), 1)

    def test_general_restrictions_and_unchanged_context_do_not_raise_risk(self):
        line = 'Preserve account identity during handoff.'
        (self.root / 'README.md').write_text(f'Old command\n{line}\n')
        self.git('add', 'README.md')
        self.git('commit', '-qm', 'README review base')
        self.base = self.git('rev-parse', 'HEAD').strip()
        (self.root / 'README.md').write_text(f'New command\n{line}\n')
        self.replace_brief(f'Capitalize the command.\n\nGeneral restrictions\n{line}')
        self.assertFalse(self.prepare()['risk']['independent_required'])
        self.replace_brief('Review risk: handoff')
        self.assertEqual(self.prepare()['risk']['kinds'], ['handoff'])

    def account_delivery(self):
        lookup = self.root / 'lookup.py'
        lookup.write_text('def resolve(email, current):\n    return by_email(email)\n')
        self.git('add', 'lookup.py')
        self.git('commit', '-qm', 'Lookup fixture base')
        self.base = self.git('rev-parse', 'HEAD').strip()
        lookup.write_text('def resolve(email, current):\n    return by_email(email, tenant=current.tenant)\n')
        return self.together(['Enforce account isolation when resolving a user record.'],
                             'Review the lookup change.\nReview path: lookup.py')

    def account_assessment(self, report):
        return {axis: {key: dict(status='proved', source='diff', quote='+return by_email(email, tenant=current.tenant)',
                                 reason='The lookup restricts the search to the current tenant.')
                       for key in criteria}
                for axis, criteria in report['axes'].items()}

    def test_account_isolation_objective_requires_independent_review(self):
        row = self.account_delivery()
        with patch.object(dispatch, 'send') as send:
            report = dispatch.request_verdict(self.conn, self.parent, self.root, row['dispatch_id'], 0,
                                              base=self.base, independent=False)
        self.assertEqual(report['risk']['kinds'], ['identity'])
        self.assertTrue(report['risk']['independent_required'])
        send.assert_not_called()

    def test_pending_old_risk_cannot_close_account_isolation_objective(self):
        row = self.account_delivery()
        with patch.object(dispatch, 'send'):
            report = dispatch.request_verdict(self.conn, self.parent, self.root, row['dispatch_id'], 0,
                                              base=self.base, independent=False)
        token, = self.conn.execute('SELECT token FROM dispatch_reviews').fetchone()
        report['risk'] = dict(kinds=[], independent_required=False, independent_status='not_required')
        report['axes'] = manual_review.review_assessment(report, self.account_assessment(report))
        with self.conn:
            self.conn.execute('UPDATE delivery_reviews SET report=? WHERE token=?', (json.dumps(report), token))
        with self.assertRaises(work_state.StaleWork):
            self.verdict_cli(token, 'done', 'The account lookup was reviewed')
        item, = report['material']['opened']
        self.assertIn(item, [task['id'] for task in self.store.items()])

        row = next(job for job in dispatch.records(self.conn, self.parent.key) if job['work_id'] == row['work_id'])
        with (patch.object(dispatch, 'send') as send, patch.object(manual_review, 'Analyzer') as reviewer):
            reviewer.return_value.request.side_effect = lambda payload, **_: self.account_assessment(payload)
            fresh = dispatch.request_verdict(self.conn, self.parent, self.root, row['dispatch_id'],
                                             row['attempt'], base=self.base)
        reviewer.return_value.request.assert_called_once()
        send.assert_called_once()
        self.assertEqual(fresh['pin'], report['pin'])
        self.assertEqual(fresh['supersedes'], token)
        renewed, = self.conn.execute('SELECT token FROM dispatch_reviews').fetchone()
        self.verdict_cli(renewed, 'review', json.dumps(self.account_assessment(fresh)))
        self.verdict_cli(renewed, 'done', 'The lookup was reviewed in both contexts')
        self.assertNotIn(item, [task['id'] for task in self.store.items()])

    def test_large_together_and_long_line_round_trip_through_transport_and_cli(self):
        marker = 'Verified result from the large line'
        (self.root / 'README.md').write_text(marker + ' ' + 'x'*20000 + '\n')
        objectives = [f'Objective {index}: ' + ('"\\' * 100) for index in range(90)]
        brief = 'Review the change.\n' + '"\\' * 7800
        result = 'Verified result.\n' + '"\\' * 7800
        row = self.together(objectives, brief, result)
        argv_sizes = []

        def native(*args):
            self.assertEqual(args[:3], ('agent', 'prompt', self.parent.pane))
            argv_sizes.append(len(args[3].encode('utf-8')) + 1)
            self.assertLess(argv_sizes[-1], 8192)

        with patch.object(runtime, 'verify'), patch.object(runtime, 'herdr', side_effect=native):
            dispatch.request_verdict(self.conn, self.parent, self.root, row['dispatch_id'], 0, base=self.base)
        self.assertEqual(len(argv_sizes), 1)
        token, = self.conn.execute('SELECT token FROM dispatch_reviews').fetchone()
        context = json.loads(self.verdict_cli(token, 'context'))
        self.assertEqual(context['material']['contract']['brief'], brief)
        self.assertEqual(len(context['material']['opened']), 90)
        self.assertEqual(context['material']['result']['result'], result)
        answers = self.assessment(context)
        for axis in answers.values():
            for answer in axis.values():
                answer.update(quote='+' + marker, reason='Proof checked in the worktree for this fixture.')
        body = json.dumps(answers)
        self.assertGreater(len(body), 16000)
        self.verdict_cli(token, 'review', body)
        first = context['material']['opened'][0]
        self.verdict_cli(token, 'done', 'The selected objective is proved', '--accept', str(first))

    def test_capture_stops_at_cumulative_budget_for_new_files(self):
        for index in range(40):
            (self.root / f'{index:02}.txt').write_text('x'*16000 + '\n')
        with patch.object(manual_review, 'git_review', wraps=manual_review.git_review) as git:
            report = self.prepare()
        self.assertEqual(report['base']['status'], 'unavailable')
        self.assertEqual(report['evidence'], {})
        attempted = [call for call in git.call_args_list if '--no-index' in call.args]
        counts = Counter(id(call.kwargs['budget']) for call in attempted)
        self.assertEqual(len(counts), 2)
        self.assertTrue(all(1 < count < 20 for count in counts.values()), counts)

    def test_capture_rejects_large_tracked_diff_and_applicable_standards(self):
        self.replace_brief('Review path: README.md')
        (self.root / 'README.md').write_text('a'*300000 + '\n')
        self.assertEqual(self.prepare()['base']['status'], 'unavailable')
        (self.root / 'README.md').write_text('a'*150000 + '\n')
        (self.root / 'AGENTS.md').write_text('b'*150000 + '\n')
        report = self.prepare()
        self.assertEqual(report['base']['status'], 'unavailable')
        self.assertEqual(report['evidence'], {})

    def test_sparse_untracked_file_is_rejected_before_no_index(self):
        for size, tracked_size in ((8 * 1024 * 1024, 100), (180000, 100000)):
            with self.subTest(size=size):
                (self.root / 'README.md').write_text('a' * tracked_size + '\n')
                with (self.root / 'sparse.bin').open('wb') as sparse:
                    sparse.truncate(size)
                with patch.object(manual_review, 'git_review', wraps=manual_review.git_review) as git:
                    report = self.prepare()
                self.assertFalse(any('--no-index' in call.args for call in git.call_args_list))
                self.assertEqual(report['base']['status'], 'unavailable')
                self.assertEqual(report['evidence'], {})

    def test_capture_stops_on_stderr_and_reaps_its_git_process(self):
        executable = self.root / 'git'
        executable.write_text('#!/usr/bin/python3\nimport os\nfor _ in range(1024):\n    os.write(2, b"x"*1024)\n')
        executable.chmod(0o700)
        children = []
        spawn = subprocess.Popen

        def started(*args, **kwargs):
            proc = spawn(*args, **kwargs)
            children.append(proc)
            return proc

        with (patch.dict(os.environ, {'PATH': str(self.root)}),
              patch.object(manual_review.subprocess, 'Popen', side_effect=started),
              self.assertRaises(ValueError)):
            manual_review.git_review(str(self.root), 'status', budget=manual_review.CaptureBudget())
        self.assertEqual(len(children), 1)
        self.assertLess(children[0].returncode, 0)

    def test_cli_accepts_short_exact_excerpt_of_a_long_changed_line(self):
        marker = 'Relevant evidence'
        (self.root / 'README.md').write_text('x'*8000 + marker + 'y'*12000 + '\n')
        token, report, _ = self.request_review()
        answers = self.assessment(report)
        for axis in answers.values():
            for answer in axis.values():
                answer['quote'] = '+' + marker
        self.verdict_cli(token, 'review', json.dumps(answers))
        with self.assertRaisesRegex(ValueError, 'stdin limit'):
            self.verdict_cli(token, 'review', ' ' * (1024 * 1024 + 1))
        self.verdict_cli(token, 'done', 'The excerpts are present in the changed line')

    def test_exec_refusal_does_not_mark_review_as_uncertain(self):
        row, = dispatch.records(self.conn, self.parent.key)
        with (patch.object(runtime, 'verify'),
              patch.object(runtime, 'herdr', side_effect=OSError(errno.E2BIG, 'Argument too long')),
              self.assertRaises(OSError)):
            dispatch.request_verdict(self.conn, self.parent, self.root, row['dispatch_id'], 0, base=self.base)
        token, reason = self.conn.execute('SELECT token,reason FROM dispatch_reviews').fetchone()
        self.assertEqual(dispatch.read_delivery_review(self.conn, token)['request_state'], 'prepared')
        self.assertIsNone(reason)

    def test_two_axes_keep_missing_evidence_open(self):
        token, report, send = self.request_review()
        self.assertEqual(set(report['axes']), {'spec', 'standards'})
        self.assertEqual(len(report['axes']['spec']), 2)
        self.assertEqual(report['pin']['bundle_sha256'], self.bundle)
        self.assertEqual(report['ref']['result_revision'], self.revision)
        self.assertIn('Two-axis review', send.call_args.args[1])
        with self.assertRaises(ValueError):
            dispatch.save_verdict(self.conn, token, 'done', 'Generic completion')
        missing = next(iter(report['axes']['spec']))
        weak = self.assessment(report)
        weak['spec'][missing]['quote'] = '+'
        with self.assertRaises(ValueError):
            dispatch.save_verdict(self.conn, token, 'review', weak)
        dispatch.save_verdict(self.conn, token, 'review', self.assessment(report, omit=missing))
        with self.assertRaises(ValueError):
            dispatch.save_verdict(self.conn, token, 'done', 'A criterion lacks evidence')
        self.assertEqual(len(self.store.items()), 1)
        dispatch.save_verdict(self.conn, token, 'review', self.assessment(report))
        self.assertEqual(len(self.store.items()), 1)
        dispatch.save_verdict(self.conn, token, 'done', 'Both axes have evidence')
        self.assertEqual(self.store.items(), [])

    def test_high_risk_requests_independent_context(self):
        (self.root / 'migration.sql').write_text('ALTER TABLE records ADD COLUMN origin TEXT;\n')
        report = self.prepare()
        self.assertTrue(report['risk']['independent_required'])
        self.assertEqual(report['risk']['independent_status'], 'required')
        with patch.object(manual_review, 'Analyzer') as analyzer:
            analyzer.return_value.request.return_value = self.assessment(report)
            token, requested, _ = self.request_review(independent=True)
        analyzer.assert_called_once()
        analyzer.return_value.request.assert_called_once()
        self.assertEqual(requested['risk']['independent_status'], 'recorded')
        self.assertEqual(len(self.store.items()), 1)
        dispatch.save_verdict(self.conn, token, 'review', self.assessment(requested))
        dispatch.save_verdict(self.conn, token, 'done', 'Both reviews agree')
        self.assertEqual(self.store.items(), [])

    def test_changed_result_or_owner_invalidates_verdict(self):
        token, report, _ = self.request_review()
        dispatch.save_verdict(self.conn, token, 'review', self.assessment(report))
        self.deliver(self.revision)
        with self.assertRaises(ValueError):
            dispatch.save_verdict(self.conn, token, 'done', 'Old result evidence')
        token, report, _ = self.request_review()
        dispatch.save_verdict(self.conn, token, 'review', self.assessment(report))
        with self.conn:
            self.conn.execute("UPDATE work_scopes SET owner='other-main',generation=generation+1")
        with self.assertRaises(work_state.StaleWork):
            dispatch.save_verdict(self.conn, token, 'done', 'Old owner evidence')
        self.assertEqual(self.conn.execute('SELECT status FROM items').fetchone()[0], 'open')

    def test_invalid_base_is_not_a_pass(self):
        for value in ('absent-branch', '--all'):
            with self.subTest(value=value):
                self.assertEqual(self.prepare(base=value)['base']['status'], 'invalid')
        (self.root / 'README.md').write_text('Old command\n')
        self.assertEqual(self.prepare()['base']['status'], 'empty')
        self.assertEqual(len(self.store.items()), 1)

    def test_contract_can_scope_git_and_declare_evidence_only_delivery(self):
        (self.root / '.env').write_text('FIXTURE_ONLY=example\n')
        self.assertEqual(self.prepare()['base']['status'], 'private')
        with self.conn:
            self.conn.execute("UPDATE work_contracts SET brief='Review path: README.md'")
        scoped = self.prepare()
        self.assertEqual(scoped['base']['paths'], ['README.md'])
        self.assertEqual(scoped['base']['status'], 'ready')
        with self.conn:
            self.conn.execute("UPDATE work_contracts SET brief=brief || '\nReview diff: none'")
        (self.root / 'README.md').write_text('Old command\n')
        path = self.root / 'proof.txt'
        path.write_text('Verified run · exit 0\n')
        self.revision = dispatch.report(self.conn, self.job['receipt'], 'done', 'Evidence: proof.txt',
                                        previous_result=self.revision)
        self.ref = work_state.ResultRef(work_state.current_ref(self.conn, self.job['ticket']), self.revision)
        token, report, _ = self.request_review()
        self.assertTrue(report['base']['expected_empty'])
        for rows in (assessment := self.assessment(report)).values():
            for row in rows.values():
                row.update(source='artifact:proof.txt', quote='Verified run · exit 0', reason='Verified run.')
        dispatch.save_verdict(self.conn, token, 'review', assessment)
        dispatch.save_verdict(self.conn, token, 'done', 'Proof reviewed against the contract')
        self.assertEqual(self.store.items(), [])

    def test_worktree_changes_invalidate_the_saved_assessment(self):
        token, report, _ = self.request_review()
        dispatch.save_verdict(self.conn, token, 'review', self.assessment(report))
        (self.root / 'README.md').write_text('Different command\n')
        with self.assertRaises(work_state.StaleWork):
            dispatch.save_verdict(self.conn, token, 'done', 'Old file evidence')
        self.assertEqual(len(self.store.items()), 1)

    def test_result_changed_during_independent_review_is_never_sent(self):
        (self.root / 'migration.sql').write_text('ALTER TABLE records ADD COLUMN origin TEXT;\n')

        def independent(payload, **kwargs):
            self.assertFalse(self.conn.in_transaction)
            stored, = self.conn.execute('SELECT report FROM delivery_reviews').fetchone()
            self.assertEqual(json.loads(stored)['pin'], payload['pin'])
            self.deliver(self.revision)
            return self.assessment(payload)

        row, = dispatch.records(self.conn, self.parent.key)
        with (patch.object(manual_review, 'Analyzer') as analyzer, patch.object(dispatch, 'send') as send,
              self.assertRaises(work_state.StaleWork)):
            analyzer.return_value.request.side_effect = independent
            dispatch.request_verdict(self.conn, self.parent, self.root, row['dispatch_id'], row['attempt'],
                                     base=self.base, independent=True)
        send.assert_not_called()
        self.assertEqual(len(self.store.items()), 1)

    def test_change_at_native_submission_boundary_leaves_review_unsubmitted(self):
        def send(binding, prompt, *, before_submit):
            self.deliver(self.revision)
            before_submit()
            self.fail('A stale review reached native submission')

        row, = dispatch.records(self.conn, self.parent.key)
        with patch.object(dispatch, 'send', side_effect=send), self.assertRaises(work_state.StaleWork):
            dispatch.request_verdict(self.conn, self.parent, self.root, row['dispatch_id'], row['attempt'],
                                     base=self.base)
        stored, = self.conn.execute('SELECT report FROM delivery_reviews').fetchone()
        self.assertEqual(json.loads(stored)['request_state'], 'prepared')
        self.assertEqual(len(self.store.items()), 1)

    def test_generic_v_does_not_analyze_or_forward_dispatched_objective(self):
        with (patch.object(manual_review, 'verify'), patch.object(manual_review, 'Analyzer') as analyzer,
              patch.object(manual_review, 'send') as send):
            report = manual_review.review_session(self.root, self.store, self.parent)
        analyzer.assert_not_called()
        send.assert_not_called()
        self.assertEqual(report[0]['delivery'], 'awaiting_review')
        self.assertEqual(len(self.store.items()), 1)

    def test_untracked_spec_and_pinned_artifact_are_part_of_review_context(self):
        (self.root / 'ticket.md').write_text('## Acceptance criteria\n- [ ] Document the check\n')
        with self.conn:
            self.conn.execute("UPDATE work_contracts SET brief='Spec: ticket.md'")
        (self.root / 'output.txt').write_text('Exit 0 · Verified output\n')
        self.revision = dispatch.report(self.conn, self.job['receipt'], 'done',
                                        'Evidence: output.txt\nEvidence: ../private.txt',
                                        previous_result=self.revision)
        self.ref = work_state.ResultRef(work_state.current_ref(self.conn, self.job['ticket']), self.revision)
        token, report, send = self.request_review()
        self.assertIn('ticket.md', report['base']['paths'])
        self.assertIn('Document the check', {row['text'] for row in report['axes']['spec'].values()})
        self.assertEqual(report['evidence']['artifact:output.txt'], 'Exit 0 · Verified output\n')
        self.assertNotIn('artifact:../private.txt', report['evidence'])
        self.assertIn('--outcome context', send.call_args.args[1])
        with patch('sys.stdin', io.StringIO()), patch('sys.stdout', new_callable=io.StringIO) as output:
            dispatch.main('dispatch-verdict', ['--state', str(self.root), '--ticket', token,
                                                '--outcome', 'context'])
        self.assertEqual(json.loads(output.getvalue())['pin'], report['pin'])
        self.assertEqual(len(self.store.items()), 1)

    def test_uncertain_retry_keeps_original_pin_and_missing_bundle_blocks(self):
        token, report, _ = self.request_review()
        (self.root / 'methods/active.json').write_text('{"schema_version":1,"bundle_sha256":"' + '0'*64 + '"}')
        new_token, resumed, _ = self.request_review()
        self.assertNotEqual(token, new_token)
        self.assertEqual(resumed['pin'], report['pin'])
        self.assertEqual(resumed['supersedes'], token)
        bundle = self.root / 'methods/bundles' / self.bundle
        (bundle / 'manifest.json').unlink()
        row, = dispatch.records(self.conn, self.parent.key)
        with patch.object(dispatch, 'send') as send, self.assertRaises(ValueError):
            dispatch.request_verdict(self.conn, self.parent, self.root, row['dispatch_id'],
                                     row['attempt'], base=self.base)
        send.assert_not_called()

    def test_current_assessment_is_visible_in_v_and_monitor_before_verdict(self):
        token, report, _ = self.request_review()
        dispatch.save_verdict(self.conn, token, 'review', self.assessment(report))
        with patch.object(manual_review, 'verify'):
            manual_review.review_session(self.root, self.store, self.parent)
        jobs, = dispatch.records(self.conn, self.parent.key)
        main = dict(main=True, label='Main', tab='main-tab', pane=self.parent.pane)
        jobs.update(main=False, label='Worker')
        monitor = agents.monitor_lines([(main, 'Idle', None), (jobs, 'Idle', None)], 110)
        class Completed:
            def poll(self):
                return 0

        views = (ui.review_lines(Completed(), io.StringIO(), self.store),
                 [value for line in monitor for _, value, _ in line])
        for view in views:
            for text in ('Spec', 'Standards', '+Use tool --check'):
                self.assertTrue(any(text in line for line in view))
        self.assertEqual(len(self.store.items()), 1)

    def test_v_can_cancel_or_send_the_same_current_delivery_review(self):
        process = Mock()
        process.poll.return_value = 0
        win = Mock()
        win.getmaxyx.return_value = (20, 100)
        original = self.store.items()

        def send(binding, prompt, *, before_submit):
            self.assertEqual(binding, self.parent)
            before_submit()

        for keys, expected in ((['\n', '\x1b', 'V'], 0),
                               (['\n', *self.base, '\n', 'V'], 1)):
            with self.subTest(expected=expected):
                win.get_wch.side_effect = keys
                with patch.object(dispatch, 'send', side_effect=send) as transport:
                    ui.review_panel(win, self.root, self.store, self.parent, process, io.StringIO())
                self.assertEqual(transport.call_count, expected)
                self.assertEqual(self.store.items(), original)
        token, = self.conn.execute('SELECT token FROM dispatch_reviews').fetchone()
        report = dispatch.read_delivery_review(self.conn, token)
        self.assertEqual(report['ref']['work']['work_id'], self.job['ticket'])

    def test_v_deduplicates_together_and_selects_one_dispatch(self):
        self.store.toggle(self.job['item'])
        for label in ('First grouped objective', 'Second grouped objective'):
            self.store.add('task', label)
        for item in self.store.items():
            if item['id'] != self.job['item']:
                self.store.toggle(item['id'])
        with patch.object(dispatch, 'send'):
            dispatch.request(self.store, self.parent, self.root, together=True)
        grouped = self.conn.execute('SELECT * FROM dispatches WHERE ticket<>?', (self.job['ticket'],)).fetchone()
        self.start_worker(grouped)
        dispatch.report(self.conn, grouped['receipt'], 'done', 'Grouped delivery')
        self.store.toggle(self.job['item'])
        process = Mock()
        process.poll.return_value = 0
        win = Mock()
        win.getmaxyx.return_value = (20, 100)
        options = ui.delivery_review_options(self.store)
        self.assertEqual({job['work_id'] for job in options}, {self.job['ticket'], grouped['ticket']})
        self.assertEqual(len(options), 2)
        win.get_wch.side_effect = ['\n', curses.KEY_DOWN, '\n', *self.base, '\n', 'V']
        before = self.store.items()
        with patch.object(dispatch, 'send') as transport:
            ui.review_panel(win, self.root, self.store, self.parent, process, io.StringIO())
        transport.assert_called_once()
        self.assertEqual(self.conn.execute('SELECT dispatch FROM dispatch_reviews').fetchone()[0],
                         options[1]['work_id'])
        self.assertEqual(self.store.items(), before)

    def test_upgrade_v7_preserves_unpinned_requests_and_completed_verdicts(self):
        for historical in (False, True):
            with self.subTest(historical=historical):
                folder = self.root / str(historical)
                folder.mkdir()
                db = folder / 'state.db'
                with closing(sqlite3.connect(db)) as copy:
                    copy.row_factory = sqlite3.Row
                    self.conn.backup(copy)
                    work_state.setup(copy)
                    with copy:
                        pin = json.dumps(dict(execution_pin='fixture-pin'))
                        copy.execute('UPDATE work_contracts SET method_pin=?', (pin,))
                        if historical:
                            work_state.verdict(copy, self.ref, main=self.parent.key,
                                               accepted=(self.job['item'],), reason='Past proof')
                        copy.execute("""INSERT INTO dispatch_reviews
                            (dispatch,attempt,token,reviewer,verdict,reason,work_ref,accepted)
                            VALUES(?,1,'legacy',?,?,?,?,?)""",
                            (self.job['ticket'], json.dumps(self.parent.__dict__),
                             'done' if historical else None, 'Past proof' if historical else None,
                             work_state.encode(self.ref.work), json.dumps([self.job['item']]) if historical else None))
                        remove_orchestration_layout(copy)
                        copy.execute('DROP TABLE delivery_reviews')
                        copy.execute('DROP TABLE planning_drafts')
                        copy.execute('DROP TABLE proposal_publications')
                        for table in ('ticket_blockers','published_tickets','ticket_publications'):
                            copy.execute(f'DROP TABLE {table}')
                        for table in ('dispatch_notifications','work_events','work_scopes'):
                            for action in ('insert','update','delete'):
                                copy.execute(f'DROP TRIGGER writer_v2_{table}_{action}')
                        for table in ('items', 'cursors', 'processed', 'item_creation', 'dispatches',
                                      'dispatch_reviews', 'work_acceptances'):
                            for action in ('insert', 'update', 'delete'):
                                copy.execute(f'DROP TRIGGER writer_v2_{table}_{action}')
                            if table != 'work_acceptances':
                                work_state.fence(copy, table)
                        copy.execute('UPDATE work_schema SET min_reader=7,min_writer=7')
                    tables = ('dispatch_reviews', 'work_contracts', 'work_results', 'work_acceptances', 'work_events')
                    previous = {table: copy.execute(f'SELECT * FROM {table}').fetchall() for table in tables}
                    with self.assertRaisesRegex(RuntimeError, 'offline rollout'):
                        work_state.setup(copy)
                    activate_disposable_copy(db)
                    self.assertEqual(tuple(copy.execute('SELECT * FROM work_schema').fetchone()), (1, 11, 11))
                    for table in tables:
                        self.assertEqual(copy.execute(f'SELECT * FROM {table}').fetchall(), previous[table])
                    if historical:
                        dispatch.save_verdict(copy, 'legacy', 'done', 'Past proof')
                        self.assertEqual(copy.execute('SELECT status FROM items').fetchone()[0], 'done')
                    else:
                        with self.assertRaisesRegex(ValueError, 'Start a delivery review'):
                            dispatch.save_verdict(copy, 'legacy', 'done', 'No current proof')
                        dispatch.save_verdict(copy, 'legacy', 'not-done', 'Review needs current proof')
                        self.assertEqual(copy.execute('SELECT status FROM items').fetchone()[0], 'open')
