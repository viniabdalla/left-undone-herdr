"""Codex shared background server (daemon): misattributed panes and clear explanations."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from left_undone import runtime


def fake_process(root, pid, comm, env, *, tty='0', argv=('codex',)):
    folder = root/str(pid)
    folder.mkdir()
    (folder/'comm').write_text(comm+'\n')
    rest = ' '.join(['0']*20)
    (folder/'stat').write_text(f'{pid} ({comm}) S 1 {pid} {pid} {tty} {pid} {rest}\n')
    (folder/'environ').write_bytes(b'\0'.join(f'{k}={v}'.encode() for k, v in env.items())+b'\0')
    (folder/'cmdline').write_bytes(b'\0'.join(a.encode() for a in argv)+b'\0')


def herdr_env(pane, **extra):
    return {'HERDR_ENV': '1', 'HERDR_PANE_ID': pane, 'HERDR_SOCKET_PATH': '/run/herdr.sock', **extra}


class CodexDaemonTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.proc = self.root/'proc';self.proc.mkdir()
        self.account = self.root/'codex-home';self.account.mkdir()
        state = patch.dict('os.environ', {'LEFT_UNDONE_STATE_DIR': str(self.root/'state')})
        state.start();self.addCleanup(state.stop)
        table = patch.object(runtime, 'PROC', self.proc)
        table.start();self.addCleanup(table.stop)
        # The daemon inherited the pane that first started it (w1:pG), not each client's pane.
        fake_process(self.proc, 100, 'codex', herdr_env('w1:pG', CODEX_HOME=str(self.account)),
                     argv=('codex', 'app-server', '--listen', 'unix://', '--managed-daemon'))

    def test_only_detached_codex_without_thread_marks_its_pane(self):
        fake_process(self.proc, 200, 'codex', herdr_env('w2:p1'), tty='34816')       # interactive TUI
        fake_process(self.proc, 300, 'codex', herdr_env('w3:p1', CODEX_THREAD_ID='t'))  # hook skips it
        fake_process(self.proc, 400, 'codex', herdr_env('w4:p1', LEFT_UNDONE_ANALYZER='1'))
        fake_process(self.proc, 500, 'claude', herdr_env('w5:p1'))
        fake_process(self.proc, 600, 'codex', {'HERDR_PANE_ID': 'w6:p1'})              # no Herdr hook
        self.assertEqual(runtime.detached_codex_reporters(), {'w1:pG': 100})

    def test_daemon_detection_follows_account_and_no_daemon_flag(self):
        fake_process(self.proc, 200, 'codex', herdr_env('w2:p1'), tty='34816')
        fake_process(self.proc, 201, 'codex', herdr_env('w2:p2'), tty='34817', argv=('codex', '--no-daemon'))
        self.assertTrue(runtime.uses_codex_daemon(200, str(self.account.resolve())))
        self.assertFalse(runtime.uses_codex_daemon(201, str(self.account.resolve())))
        self.assertFalse(runtime.uses_codex_daemon(200, str(self.root/'other-account')))

    def candidates(self, agents, procs):
        def api(*args):
            return {'agents': agents}
        with patch.object(runtime, 'herdr', side_effect=api), \
             patch.object(runtime, 'processes', return_value=procs), \
             patch.object(runtime, 'resolve_history', side_effect=lambda kind, account, sid: self.root/(sid+'.jsonl')):
            return runtime.candidates()

    def test_list_rejects_daemon_pane_and_explains_daemon_clients(self):
        account = str(self.account.resolve())
        fake_process(self.proc, 200, 'codex', herdr_env('w2:pV'), tty='34816')
        fake_process(self.proc, 201, 'codex', herdr_env('w2:pN'), tty='34817', argv=('codex', '--no-daemon'))
        ident = lambda value: {'kind': 'id', 'value': value}
        agents = [
            # Herdr shows the daemon pane with the session of another pane's new conversation.
            {'agent': 'codex', 'pane_id': 'w1:pG', 'terminal_id': 't1', 'workspace_id': 'w1', 'agent_session': ident('new-elsewhere')},
            {'agent': 'codex', 'pane_id': 'w2:pV', 'terminal_id': 't2', 'workspace_id': 'w2', 'agent_session': None},
            {'agent': 'codex', 'pane_id': 'w2:pN', 'terminal_id': 't3', 'workspace_id': 'w2', 'agent_session': None},
            {'agent': 'codex', 'pane_id': 'w2:pR', 'terminal_id': 't4', 'workspace_id': 'w2', 'agent_session': ident('restored')},
        ]
        procs = [{'pid': pid, 'started': '1', 'kind': 'codex', 'pane': pane, 'account': account}
                 for pid, pane in [(150, 'w1:pG'), (200, 'w2:pV'), (201, 'w2:pN'), (202, 'w2:pR')]]
        bindings, errors = self.candidates(agents, procs)
        self.assertEqual([(b.pane, b.session) for b in bindings], [('w2:pR', 'restored')])
        self.assertEqual(len(errors), 3)
        self.assertTrue(errors[0].startswith('w1:pG: ') and 'daemon' in errors[0] and 'other' in errors[0])
        self.assertTrue(errors[1].startswith('w2:pV: ') and 'codex --no-daemon' in errors[1] and 'marker' in errors[1])
        self.assertTrue(errors[2].startswith('w2:pN') and 'not yet identified' in errors[2])

    def test_verify_refuses_send_to_daemon_pane(self):
        binding = runtime.Binding('codex', 's1', str(self.account), 'w1:pG', 't1', 'w1', str(self.root/'s1.jsonl'), 150, '1')
        live = {'agent': 'codex', 'pane_id': 'w1:pG', 'terminal_id': 't1', 'agent_session': {'kind': 'id', 'value': 's1'}, 'agent_status': 'idle'}
        def api(*args):
            if args[0] == 'agent':
                if args[1] == 'prompt':raise AssertionError('must not send')
                return {'agent': live}
            return {'process_info': {'foreground_processes': [{'pid': 150}]}}
        with patch.object(runtime, 'herdr', side_effect=api):
            with self.assertRaises(RuntimeError) as error:runtime.send(binding, 'hello')
        self.assertIn('background server', str(error.exception))


if __name__ == '__main__':
    unittest.main()
