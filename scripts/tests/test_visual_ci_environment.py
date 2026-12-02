"""Keyless CI-scope controls. Real owned processes, stub product/browser only.

No imports of coworker, model SDKs or production state. The fake source tree
exercises the wrapper's public execute path; all filesystem sentinels are fresh
temporary files. Never point this suite at the user's actual daily store.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "visual_ci_environment", Path(__file__).resolve().parents[1] / "visual_ci_environment.py",
)
ci = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci)


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


SERVER = r'''
import http.server, json, os, signal, socket, subprocess, sys, time
from pathlib import Path
kind, port, auxiliary, config_path = sys.argv[1:]
config = json.loads(Path(config_path).read_text())
root = Path(os.environ['COWORKER_STATE_DIR']).parent
scratch = root / 'scratch'
parent_pid = os.getppid()
started = {'pid':os.getpid(),
           'term_blocked':signal.SIGTERM in signal.pthread_sigmask(signal.SIG_BLOCK, set()),
           'int_blocked':signal.SIGINT in signal.pthread_sigmask(signal.SIG_BLOCK, set())}
def terminated(signum, _frame):
    parent_signal_sent = False
    if config.get('interrupt_parent_on_term') == kind and parent_pid > 1 and os.getppid() == parent_pid:
        os.kill(parent_pid, signal.SIGTERM)
        parent_signal_sent = True
    (root / (kind + '-term.json')).write_text(json.dumps({
        **started, 'signal':signum, 'parent_signal_sent':parent_signal_sent}))
    raise SystemExit(0)
signal.signal(signal.SIGTERM, terminated)
# A child listener catches the old cleanup error: stopping only its parent is
# insufficient. The child deliberately shares its parent's owned process group.
child_source = """import http.server,json,os,signal,sys
from pathlib import Path
port, root, kind = sys.argv[1:]
started = {'pid':os.getpid(),
           'term_blocked':signal.SIGTERM in signal.pthread_sigmask(signal.SIG_BLOCK, set()),
           'int_blocked':signal.SIGINT in signal.pthread_sigmask(signal.SIG_BLOCK, set())}
def terminated(signum, _frame):
    (Path(root) / (kind + '-child-term.json')).write_text(json.dumps({**started, 'signal':signum}))
    raise SystemExit(0)
signal.signal(signal.SIGTERM, terminated)
http.server.HTTPServer(('127.0.0.1',int(port)),http.server.BaseHTTPRequestHandler).serve_forever()
"""
grandchild = subprocess.Popen([sys.executable, '-c',
    child_source, auxiliary, str(root), kind],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
deadline = time.monotonic()+5
while True:
    try:
        with socket.create_connection(('127.0.0.1',int(auxiliary)),timeout=0.1): pass
        break
    except OSError:
        if time.monotonic() >= deadline: raise SystemExit(24)
        time.sleep(0.02)
(root / (kind + '-child.json')).write_text(json.dumps({'pid':grandchild.pid,'port':int(auxiliary),'was_listening':True}))
if kind == 'backend':
    state = Path(os.environ['COWORKER_STATE_DIR'])
    vault = Path(os.environ['KDNWORK_WALL_VAULT_FILE'])
    assert os.environ['KDNWORK_WALL_VAULT'] == 'file'
    assert json.loads(vault.read_text()) == {}
    (state / 'owned-write.txt').write_text('isolated')
    vault.write_text('{}')
    (root / 'child-environment-check.json').write_text(json.dumps({
        'state':str(state),'vault':str(vault),'workspace':str(root/'workspace'),
        'ambient_keys_present':any(k in os.environ for k in ('OPENAI_API_KEY','HTTPS_PROXY','NODE_OPTIONS')),
    }))
if config.get('exit_service') == kind:
    raise SystemExit(23)
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args): pass
    def do_GET(self):
        if kind == 'backend':
            authorized = self.headers.get('X-Kdna-Work-Token') == os.environ['COWORKER_API_TOKEN']
            self.send_response(200 if authorized else 401)
            body = {'scratch_base':str(scratch),'model_ready':False}
            if config.get('wrong_state'): body['scratch_base'] = '/not-the-owned-scratch'
            if self.path == '/v1/wall/status':
                body = {'signed_in':bool(config.get('wrong_vault')),'vault_unavailable':False}
        else:
            self.send_response(200)
            body = {'sha':os.environ['CI_EXPECTED_SHA']}
        self.send_header('Content-Type','application/json'); self.end_headers()
        self.wfile.write(json.dumps(body).encode())
http.server.HTTPServer(('127.0.0.1',int(port)),Handler).serve_forever()
'''


GATE = r'''
import json, os, signal, subprocess, sys, time
from pathlib import Path
index = int(Path(__file__).stem.split('-')[-1])
config = json.loads((Path(__file__).parent/'control.json').read_text())
root = Path(os.environ['COWORKER_STATE_DIR']).parent
started = {'pid':os.getpid(),
           'term_blocked':signal.SIGTERM in signal.pthread_sigmask(signal.SIG_BLOCK, set()),
           'int_blocked':signal.SIGINT in signal.pthread_sigmask(signal.SIG_BLOCK, set())}
def terminated(signum, _frame):
    (root / ('gate-' + str(index) + '-term.json')).write_text(json.dumps({**started, 'signal':signum}))
    raise SystemExit(0)
signal.signal(signal.SIGTERM, terminated)
with (root/'gates-ran.jsonl').open('a') as stream: stream.write(json.dumps(index)+'\n')
if config.get('output_control'):
    # Python argv[1] is the same output slot as the real CJS argv[2]. This
    # browser-free stub keeps the real legacy fallback so old launchers go red.
    defaults = ('.visual-check', '.a11y-audit', '.journey-check')
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()/defaults[index-1]
    output.mkdir(parents=True, exist_ok=True)
    (root/f'gate-{index}-output.json').write_text(json.dumps({
        'argv':sys.argv[1:], 'output_path':str(output),
        'initial_entries':sorted(p.name for p in output.iterdir()),
    }))
    if config.get('capture_output'):
        (output/f'fresh-gate-{index}.png').write_bytes(b'SYNTHETIC fresh capture; not an image')
    if index == 1 and config.get('fail_gate') == 1:
        # Mirror only the real visual failure copier's selected-OUT/*.png flow.
        # No CJS, browser, base64, production log or genuine screenshot is used.
        evidence = Path(os.environ['GUI_VISUAL_OUT_EXT'])
        evidence.mkdir(parents=True, exist_ok=True)
        (evidence/'failures.txt').write_text('synthetic gate failure')
        for screenshot in output.glob('*.png'):
            (evidence/screenshot.name).write_bytes(screenshot.read_bytes())
if config.get('interrupt_gate') == index:
    os.kill(os.getppid(), signal.SIGTERM)
    time.sleep(30)
if config.get('orphan_gate') == index:
    child = subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])
    (root/'gate-child.json').write_text(json.dumps({'pid':child.pid}))
if config.get('fail_gate') == index:
    # The job log must carry this reason; the run token must not survive it.
    print('SYNTHETIC gate output ' + os.environ.get('COWORKER_API_TOKEN',''), flush=True)
raise SystemExit(config.get('fail_code',42) if config.get('fail_gate') == index else 0)
'''


class VisualScopeControls(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='kdna-visual-control-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.repo = self.base / 'source'
        self.run = self.base / 'run'
        self.run.mkdir(mode=0o700)
        product = self.repo / 'kdna-work/coworker/server'
        product.mkdir(parents=True)
        (product.parent / '__init__.py').write_text('')
        (product / '__init__.py').write_text('')
        (self.repo / 'kdna-work/surfaces/gui').mkdir(parents=True)
        scripts = self.repo / 'scripts'
        scripts.mkdir()
        self.control = scripts / 'control.json'
        self.control.write_text('{}')
        self.server_script = self.base / 'server.py'
        self.server_script.write_text(SERVER)
        ports = set()
        while len(ports) < 4:
            ports.add(free_port())
        self.backend_port, self.frontend_port, self.back_child_port, self.front_child_port = sorted(ports)
        # The wrapper still invokes python -m coworker.server.run. This fake
        # module execs a local HTTP stub; it cannot accidentally import Work.
        (product / 'run.py').write_text(
            'import os,sys\nos.execv(sys.executable,' + repr([
                sys.executable, str(self.server_script), 'backend',
            ]) + '+[sys.argv[sys.argv.index("--port")+1]]+' + repr([
                str(self.back_child_port), str(self.control),
            ]) + ')\n',
        )
        self.front_script = self.base / 'frontend.py'
        self.front_script.write_text(
            'import os,sys\nfrom urllib.parse import urlsplit\n'
            'port = str(urlsplit(os.environ["GUI_URL"]).port)\n'
            'os.execv(sys.executable,' + repr([
                sys.executable, str(self.server_script), 'frontend',
            ]) + '+[port]+' + repr([
                str(self.front_child_port), str(self.control),
            ]) + ')\n',
        )
        self.gates = []
        for index, (title, _) in enumerate(ci.GATES, 1):
            name = f'scripts/gate-{index}.py'
            (self.repo / name).write_text(GATE)
            self.gates.append((title, name))
        self.daily = self.base / 'synthetic-daily'
        self.daily.mkdir()
        (self.daily / 'prefs.json').write_text('DO NOT MODIFY')
        (self.daily / 'wall.json').write_text('DO NOT MODIFY')

    def execute(self, *, use_main=False, **config):
        self.control.write_text(json.dumps(config))
        saved = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
        def interrupted(_signum, _frame): raise KeyboardInterrupt
        for sig in saved:
            signal.signal(sig, interrupted)
        captured = io.StringIO()
        try:
            with patch.object(ci, 'GATES', self.gates), \
                 patch.object(ci, 'frontend_script', return_value=self.front_script), \
                 patch.dict(os.environ, {
                     'COWORKER_STATE_DIR': str(self.daily),
                     'KDNWORK_WALL_VAULT': 'keyring',
                     'KDNWORK_WALL_VAULT_FILE': str(self.daily/'wall.json'),
                     'OPENAI_API_KEY': 'synthetic-control-only',
                     'HTTPS_PROXY': 'http://127.0.0.1:1',
                     'NODE_OPTIONS': 'synthetic-control-only',
                 }), contextlib.redirect_stdout(captured):
                if use_main:
                    bin_dir = self.base / 'bin'
                    bin_dir.mkdir()
                    (bin_dir / 'node').symlink_to(sys.executable)
                    with patch.object(ci, '__file__', str(self.repo / 'scripts/visual_ci_environment.py')), \
                         patch.object(ci, 'verify_checkout') as checkout, \
                         patch.dict(os.environ, {'PATH': str(bin_dir) + os.pathsep + os.environ['PATH'],
                                                  'RUNNER_TEMP': str(self.run),
                                                  'GITHUB_SHA': 'a'*40, 'GITHUB_ENV': ''}):
                        code = ci.main()
                    checkout.assert_called_once_with(self.repo, 'a'*40)
                    self.run, = self.run.glob('kdna-visual-*')
                else:
                    code = ci.execute(self.repo, self.run, 'a'*40, sys.executable,
                                      (self.backend_port, self.frontend_port))
        finally:
            for sig, handler in saved.items(): signal.signal(sig, handler)
        self.last_output = captured.getvalue()
        report = json.loads((self.run / 'result.json').read_text())
        self.assertEqual(report['exit_code'], code)
        self.assertEqual((self.daily/'prefs.json').read_text(), 'DO NOT MODIFY')
        self.assertEqual((self.daily/'wall.json').read_text(), 'DO NOT MODIFY')
        return code, report

    def assert_closed(self, report):
        self.assertEqual(report['cleanup'], 'CLOSED')
        self.assertTrue(report['processes'])
        self.assertTrue(all(p['residual_count'] == 0 for p in report['processes']))
        self.assertTrue(all(p['forced'] is False for p in report['processes']))
        self.assertTrue(all(count == 0 for count in report['remaining_port_listeners'].values()))
        used_ports = [int(port) for port in report['remaining_port_listeners']]
        for port in (*used_ports, self.back_child_port, self.front_child_port):
            self.assertFalse(ci.listeners(port))
        for name in ('backend-child.json','frontend-child.json','gate-child.json'):
            path = self.run / name
            if path.exists():
                self.assertNotIn(json.loads(path.read_text())['pid'], ci.process_table())

    def test_success_uses_isolated_state_and_closes_service_descendants(self):
        code, report = self.execute()
        self.assertEqual(code, 0)
        self.assertEqual([s['name'] for s in report['stages']], [s[0] for s in ci.GATES])
        self.assert_closed(report)
        for kind in ('backend','frontend'):
            self.assertTrue(json.loads((self.run/(kind+'-child.json')).read_text())['was_listening'])
        child = json.loads((self.run/'child-environment-check.json').read_text())
        self.assertEqual(child['state'], str(self.run/'state'))
        self.assertEqual(child['vault'], str(self.run/'wall-session.json'))
        self.assertFalse(child['ambient_keys_present'])
        self.assertEqual(sorted(p.name for p in self.daily.iterdir()), ['prefs.json','wall.json'])

    def test_each_failed_gate_preserves_exit_and_skips_later_gates(self):
        # Separate invocations keep each failed position independently meaningful.
        for position in (1,2,3):
            with self.subTest(position=position):
                run = self.run / f'case-{position}'
                run.mkdir(mode=0o700)
                previous = self.run
                self.run = run
                try:
                    code, report = self.execute(fail_gate=position, fail_code=42)
                    self.assertEqual(code, 42)
                    self.assertEqual(len(report['stages']), position)
                    self.assertEqual(report['stages'][-1]['exit_code'], 42)
                    self.assertGreaterEqual(report['stages'][-1]['log_tail_lines'], 1)
                    self.assertIn('SYNTHETIC gate output <redacted>', self.last_output)
                    self.assert_closed(report)
                finally:
                    self.run = previous

    def default_output_sentinels(self):
        expected = {}
        for index, name in enumerate(('.visual-check', '.a11y-audit', '.journey-check'), 1):
            folder = self.repo/name
            folder.mkdir()
            sentinel = folder/f'stale-sentinel-{index}.png'
            sentinel.write_bytes(b'SYNTHETIC stale default; not an image')
            expected[str(sentinel.relative_to(self.repo))] = sentinel.read_bytes()
        return expected

    def assert_default_outputs_unchanged(self, expected):
        actual = {str(file.relative_to(self.repo)):file.read_bytes()
                  for name in ('.visual-check', '.a11y-audit', '.journey-check')
                  for file in (self.repo/name).iterdir()}
        self.assertEqual(actual, expected)

    def test_gate_output_arguments_are_fresh_owned_and_receipted_for_all_gates(self):
        expected_defaults = self.default_output_sentinels()
        code, report = self.execute(output_control=True, capture_output=True)
        self.assertEqual(code, 0)
        self.assertEqual([s['name'] for s in report['stages']], [s[0] for s in ci.GATES])
        self.assertEqual([s['exit_code'] for s in report['stages']], [0,0,0])
        self.assert_closed(report)
        for index, stage in enumerate(report['stages'], 1):
            output = self.run/f'gate-{index}-screenshots'
            received = json.loads((self.run/f'gate-{index}-output.json').read_text())
            # Actual child argv is checked before metadata: receipt-only fixes fail.
            self.assertEqual(received['argv'], [str(output)])
            self.assertEqual(received['output_path'], str(output))
            self.assertEqual(received['initial_entries'], [])
            self.assertEqual(stage['output_path'], str(output))
            self.assertEqual(output.stat().st_mode & 0o777, 0o700)
            self.assertEqual(sorted(p.name for p in output.iterdir()), [f'fresh-gate-{index}.png'])
        self.assert_default_outputs_unchanged(expected_defaults)

    def test_visual_failure_evidence_cannot_copy_checkout_default_sentinel(self):
        expected_defaults = self.default_output_sentinels()
        for capture in (False, True):
            with self.subTest(capture=capture):
                previous = self.run
                self.run = previous/('after-capture' if capture else 'before-capture')
                self.run.mkdir(mode=0o700)
                try:
                    code, report = self.execute(output_control=True, capture_output=capture,
                                                fail_gate=1, fail_code=42)
                    self.assertEqual(code, 42)
                    self.assertEqual(len(report['stages']), 1)
                    self.assertEqual(report['stages'][0]['exit_code'], 42)
                    self.assert_closed(report)
                    evidence = self.run/'visual-evidence'
                    files = sorted(p.name for p in evidence.iterdir())
                    # First old-launcher failure is contamination, not missing new metadata.
                    self.assertNotIn('stale-sentinel-1.png', files)
                    self.assertEqual(files, ['failures.txt', 'fresh-gate-1.png'] if capture else ['failures.txt'])
                    if capture:
                        self.assertEqual((evidence/'fresh-gate-1.png').read_bytes(),
                                         b'SYNTHETIC fresh capture; not an image')
                    output = self.run/'gate-1-screenshots'
                    received = json.loads((self.run/'gate-1-output.json').read_text())
                    self.assertEqual(received['argv'], [str(output)])
                    self.assertEqual(received['output_path'], str(output))
                    self.assertEqual(received['initial_entries'], [])
                    self.assertEqual(report['stages'][0]['output_path'], str(output))
                    self.assert_default_outputs_unchanged(expected_defaults)
                finally:
                    self.run = previous

    def test_existing_owned_output_directory_refuses_without_reusing_or_removing_it(self):
        output = self.run/'gate-1-screenshots'
        output.mkdir(mode=0o700)
        sentinel = output/'already-present.txt'
        sentinel.write_text('preserve existing output')
        code, report = self.execute()
        self.assertNotEqual(code, 0)
        self.assertEqual(report['failure_type'], 'FileExistsError')
        self.assertEqual(len(report['stages']), 1)
        self.assertNotIn('exit_code', report['stages'][0])
        self.assertFalse((self.run/'gates-ran.jsonl').exists())
        self.assertEqual(sorted(p.name for p in output.iterdir()), ['already-present.txt'])
        self.assertEqual(sentinel.read_text(), 'preserve existing output')
        self.assert_closed(report)

    def test_early_backend_and_frontend_exit_close_already_spawned_children(self):
        for kind in ('backend','frontend'):
            with self.subTest(kind=kind):
                previous = self.run
                self.run = previous / kind
                self.run.mkdir(mode=0o700)
                try:
                    code, report = self.execute(exit_service=kind)
                    self.assertNotEqual(code, 0)
                    self.assertEqual(report['stages'], [])
                    self.assert_closed(report)
                finally:
                    self.run = previous

    def test_successful_gate_leaving_child_is_cleaned_before_next_gate(self):
        code, report = self.execute(orphan_gate=1)
        self.assertEqual(code, 0)
        self.assert_closed(report)

    def test_wrong_scratch_refuses_before_any_harness(self):
        code, report = self.execute(wrong_state=True)
        self.assertNotEqual(code, 0)
        self.assertEqual(report['stages'], [])
        self.assertEqual(report['refusal'], 'backend isolated no-model settings mismatch')
        self.assert_closed(report)

    def test_term_during_gate_closes_all_owned_groups(self):
        code, report = self.execute(interrupt_gate=1)
        self.assertEqual(code, 130)
        self.assertTrue(report['interrupted'])
        self.assertEqual(len(report['stages']), 1)
        self.assert_closed(report)

    def test_term_is_delivered_to_exec_children_and_descendants_without_force(self):
        # Real execute/Popen/killpg path. A normal TERM produces receipts in the
        # processes themselves; SIGKILL cannot produce these observations.
        code, report = self.execute(interrupt_gate=1)
        self.assertEqual(code, 130)
        self.assertTrue(report['interrupted'])
        self.assertEqual(len(report['stages']), 1)
        self.assert_closed(report)
        leaders = {p['name']:p['pid'] for p in report['processes']}
        expected = {'backend':leaders['backend'], 'frontend':leaders['frontend'],
                    'gate-1':leaders['gate-1']}
        for kind in ('backend','frontend'):
            child = json.loads((self.run/(kind+'-child.json')).read_text())
            self.assertTrue(child['was_listening'])
            expected[kind+'-child'] = child['pid']
        for name, pid in expected.items():
            with self.subTest(process=name):
                receipt = json.loads((self.run/(name+'-term.json')).read_text())
                self.assertEqual(receipt['pid'], pid)
                self.assertEqual(receipt['signal'], signal.SIGTERM)
                self.assertIs(receipt['term_blocked'], False)
                self.assertIs(receipt['int_blocked'], False)

    def test_first_term_during_final_service_cleanup_cannot_report_success(self):
        # All three real gates have exited 0 before final service finish sends
        # TERM. That service's actual signal handler sends the FIRST TERM to
        # the parent while finish is still waiting for the service to exit.
        for kind in ('frontend','backend'):
            with self.subTest(service=kind):
                previous = self.run
                self.run = previous / ('cleanup-' + kind)
                self.run.mkdir(mode=0o700)
                try:
                    code, report = self.execute(interrupt_parent_on_term=kind)
                    self.assertEqual([s['exit_code'] for s in report['stages']], [0,0,0])
                    receipt = json.loads((self.run/(kind+'-term.json')).read_text())
                    leader = next(p for p in report['processes'] if p['name'] == kind)
                    self.assertEqual(receipt['pid'], leader['pid'])
                    self.assertEqual(receipt['signal'], signal.SIGTERM)
                    self.assertIs(receipt['parent_signal_sent'], True)
                    self.assertEqual(code, 130)
                    self.assertTrue(report['interrupted'])
                    self.assert_closed(report)
                finally:
                    self.run = previous

    def receipt_signal(self, phase, **config):
        """Send actual TERM during result serialization or final handler handoff."""
        original_dump, original_signal = ci.json.dump, signal.signal
        observed = {'sent': 0, 'receipt_serialized': False}

        def send_once():
            if not observed['sent']:
                observed['sent'] += 1
                os.kill(os.getpid(), signal.SIGTERM)

        class SignalWriter:
            def __init__(self, stream): self.stream = stream

            def write(self, text):
                result = self.stream.write(text)
                send_once()
                return result

        def write_receipt(value, stream, *args, **kwargs):
            receipt = isinstance(value, dict) and 'stages' in value and 'exit_code' in value
            sink = SignalWriter(stream) if receipt and phase == 'during-write' else stream
            result = original_dump(value, sink, *args, **kwargs)
            if receipt:
                observed['receipt_serialized'] = True
                if phase == 'after-write': send_once()
            return result

        def restore_handler(sig, handler):
            if (phase == 'handler-handoff' and observed['receipt_serialized']
                    and sig == signal.SIGTERM):
                # The final owned nonraising handler is still installed here.
                # Signal delivery is real; only its exact timing is controlled.
                send_once()
            return original_signal(sig, handler)

        with patch.object(ci.json, 'dump', side_effect=write_receipt), \
             patch.object(ci.signal, 'signal', side_effect=restore_handler):
            code, report = self.execute(**config)
        self.assertEqual(observed['sent'], 1)
        self.assertTrue(observed['receipt_serialized'])
        self.assertFalse((self.run/'.result.pending.json').exists())
        self.assertFalse((self.run/'.result.cancelled.json').exists())
        return code, report

    def test_first_term_during_receipt_or_handler_handoff_cannot_seal_success(self):
        for phase in ('during-write', 'after-write', 'handler-handoff'):
            with self.subTest(phase=phase):
                previous = self.run
                self.run = previous / phase
                self.run.mkdir(mode=0o700)
                try:
                    code, report = self.receipt_signal(phase)
                    self.assertEqual([s['exit_code'] for s in report['stages']], [0,0,0])
                    self.assertEqual(code, 130)
                    self.assertIs(report['interrupted'], True)
                    self.assert_closed(report)
                finally:
                    self.run = previous

    def test_receipt_term_keeps_prior_gate_failure_code(self):
        code, report = self.receipt_signal('during-write', fail_gate=1, fail_code=42)
        self.assertEqual([s['exit_code'] for s in report['stages']], [42])
        self.assertEqual(code, 42)
        self.assertIs(report['interrupted'], True)
        self.assert_closed(report)

    def test_nonempty_wall_refuses_before_any_harness(self):
        code, report = self.execute(wrong_vault=True)
        self.assertNotEqual(code,0)
        self.assertEqual(report['stages'],[])
        self.assertEqual(report['refusal'],'isolated empty file vault is not readable and signed out')
        self.assert_closed(report)

    def test_foreign_listener_refused_without_start_or_signal(self):
        # Test process itself owns this listener: killing it would terminate the
        # control runner, so the wrapper must only observe/refuse it.
        for port in (self.backend_port,self.frontend_port):
            with self.subTest(port=port), socket.socket() as foreign:
                previous = self.run
                self.run = previous / str(port)
                self.run.mkdir(mode=0o700)
                try:
                    foreign.bind(('127.0.0.1',port))
                    foreign.listen()
                    code, report = self.execute()
                    self.assertNotEqual(code, 0)
                    self.assertEqual(report['processes'], [])
                    self.assertEqual(report['stages'], [])
                    self.assertEqual(foreign.getsockname()[1], port)
                    with socket.create_connection(foreign.getsockname(),timeout=1): pass
                    self.assertIn(os.getpid(), ci.listeners(port))
                finally:
                    self.run = previous

    def test_main_uses_a_new_loopback_pair_while_an_unrelated_listener_stays_up(self):
        with socket.socket() as foreign:
            foreign.bind(('127.0.0.1', self.backend_port))
            foreign.listen()
            code, report = self.execute(use_main=True)
            self.assertEqual(code, 0, self.last_output)
            self.assertEqual([stage['exit_code'] for stage in report['stages']], [0,0,0])
            assigned_ports = set(report['ports'].values())
            self.assertEqual(len(assigned_ports), 2)
            self.assertEqual(assigned_ports, {int(port) for port in report['remaining_port_listeners']})
            self.assertNotIn(self.backend_port, assigned_ports)
            self.assertIn(os.getpid(), ci.listeners(self.backend_port))
            with socket.create_connection(foreign.getsockname(), timeout=1):
                pass
            self.assert_closed(report)

    def test_late_foreign_listener_is_not_requested_or_signalled(self):
        env = ci.prepare_environment(self.run, self.repo, 'a'*40, (self.backend_port, self.frontend_port))
        child = ci.OwnedProcess([sys.executable,'-c','import time;time.sleep(60)'],
                                self.repo,env,self.run/'logs/owned.log')
        try:
            with socket.socket() as foreign:
                foreign.bind(('127.0.0.1',self.frontend_port))
                foreign.listen()
                with patch.object(ci.os,'killpg') as kill:
                    with self.assertRaisesRegex(ci.Refusal,'foreign process'):
                        child.require_listener(self.frontend_port)
                    kill.assert_not_called()
                self.assertIn(os.getpid(),ci.listeners(self.frontend_port))
        finally:
            child.finish()

    def test_cancellation_between_spawn_and_registration_still_closes_child(self):
        original = ci.OwnedProcess
        def cancel_after_spawn(*args,**kwargs):
            child = original(*args,**kwargs)
            os.kill(os.getpid(),signal.SIGTERM)
            return child
        with patch.object(ci,'OwnedProcess',side_effect=cancel_after_spawn):
            code, report = self.execute()
        self.assertEqual(code,130)
        self.assertEqual(len(report['processes']),1)
        self.assert_closed(report)

    def test_cleanup_failure_cannot_turn_three_green_gates_into_success(self):
        original = ci.OwnedProcess.finish
        def close_then_refuse(child):
            code = original(child)
            if child.name == 'backend':
                raise ci.Refusal('injected cleanup receipt failure')
            return code
        with patch.object(ci.OwnedProcess,'finish',close_then_refuse):
            code, report = self.execute()
        self.assertEqual(code,1)
        self.assertEqual([s['exit_code'] for s in report['stages']],[0,0,0])
        self.assertEqual(report['cleanup'],'FAILED')
        self.assertFalse(any(report['remaining_port_listeners'].values()))



class CheckoutProbeControls(unittest.TestCase):
    """The pre-scope checkout probe: exact judgement, attributable refusals.

    These use throwaway git repositories only. They never read the Work
    checkout, so a green control cannot stand in for a real source SHA.
    """

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="kdna-checkout-probe-")
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name).resolve() / "source"
        self.repo.mkdir()
        self.git("init", "-q")
        self.tracked = self.repo / "tracked.txt"
        self.tracked.write_text("one\n")
        self.git("add", "tracked.txt")
        self.git("commit", "-q", "-m", "initial")
        self.head = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        result = subprocess.run(
            ["git", "-c", "user.name=control", "-c", "user.email=control@example.invalid", *args],
            cwd=self.repo, capture_output=True, text=True, check=True,
            # The synthetic repository must be independent of developer hooks and signing.
            env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
        )
        return result.stdout

    def test_exact_sha_on_a_clean_tree_passes(self):
        self.assertIsNone(ci.verify_checkout(self.repo, self.head))

    def test_a_tracked_change_is_refused(self):
        self.tracked.write_text("two\n")
        with self.assertRaises(ci.Refusal) as raised:
            ci.verify_checkout(self.repo, self.head)
        self.assertEqual(str(raised.exception), "CI checkout differs from the declared source SHA")

    def test_a_different_declared_sha_is_refused(self):
        with self.assertRaises(ci.Refusal) as raised:
            ci.verify_checkout(self.repo, "a" * 40)
        self.assertEqual(str(raised.exception), "CI checkout differs from the declared source SHA")

    def test_untracked_files_do_not_count_as_dirty(self):
        (self.repo / "ignored-artifact.txt").write_text("scratch\n")
        self.assertIsNone(ci.verify_checkout(self.repo, self.head))

    def test_a_hanging_probe_is_an_attributable_refusal(self):
        # timeout=0 makes the real TimeoutExpired path deterministic: the child
        # cannot have exited before the first non-blocking poll.
        with self.assertRaises(ci.Refusal) as raised:
            ci.verify_checkout(self.repo, self.head, timeout=0.0)
        self.assertEqual(str(raised.exception), "checkout probe timed out")

    def test_an_unavailable_git_is_a_fixed_refusal(self):
        def missing(*_args, **_kwargs):
            raise FileNotFoundError("git")
        with self.assertRaises(ci.Refusal) as raised:
            ci.verify_checkout(self.repo, self.head, run=missing)
        self.assertEqual(str(raised.exception), "checkout probe unavailable")

    def test_the_probe_stays_read_only_and_uses_the_declared_bound(self):
        calls = []
        def recording(argv, **kwargs):
            calls.append((argv, kwargs))
            return subprocess.run(argv, **kwargs)
        ci.verify_checkout(self.repo, self.head, run=recording)
        self.assertEqual(len(calls), 2)
        for argv, kwargs in calls:
            self.assertEqual(kwargs["timeout"], ci.CHECKOUT_PROBE_TIMEOUT)
            # A read-only probe never takes the index lock that a busy machine
            # made it wait behind.
            self.assertEqual(kwargs["env"]["GIT_OPTIONAL_LOCKS"], "0")
        self.assertEqual(calls[0][0], ["git", "rev-parse", "HEAD"])
        self.assertEqual(calls[1][0], ["git", "diff", "--quiet", "HEAD"])


class GateLogTailControls(unittest.TestCase):
    """A failed gate's reason must reach the job log, capped and redacted."""

    def test_missing_log_yields_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(ci.gate_log_tail(Path(temp) / "absent.log", "t"), [])

    def test_last_lines_are_kept_and_the_run_token_is_redacted(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "gate-3.log"
            log.write_text("\n".join(f"line-{index}" for index in range(100))
                           + "\nassertion saw SECRET-RUN-TOKEN here\n")
            tail = ci.gate_log_tail(log, "SECRET-RUN-TOKEN")
            self.assertEqual(len(tail), ci.GATE_LOG_TAIL_LINES)
            self.assertEqual(tail[-1], "assertion saw <redacted> here")
            self.assertNotIn("SECRET-RUN-TOKEN", "\n".join(tail))
            self.assertNotIn("line-0", tail)

    def test_the_byte_cap_stops_before_the_line_cap(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "gate-1.log"
            log.write_text("\n".join("x" * 40 for _ in range(40)) + "\n")
            with patch.object(ci, "GATE_LOG_TAIL_BYTES", 100):
                tail = ci.gate_log_tail(log, "")
            self.assertLess(len(tail), ci.GATE_LOG_TAIL_LINES)
            self.assertLessEqual(sum(len(line) for line in tail), 100)

    def test_one_absurd_line_cannot_flood_the_job_log(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "gate-2.log"
            log.write_text("y" * 100_000 + "\n")
            tail = ci.gate_log_tail(log, "")
            self.assertEqual(len(tail), 1)
            self.assertEqual(len(tail[0]), 2000)


class OwnedGroupControls(unittest.TestCase):
    """Real strongly held children; no Work/service/browser/model imports."""

    def make_owned(self, source):
        temp = tempfile.TemporaryDirectory(prefix="kdna-owned-group-control-")
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        owned = ci.OwnedProcess([sys.executable, "-c", source], base, {}, base / "child.log")
        # These controls spawn no descendants. Fallback owns this exact Popen only.
        def reap_exact_child():
            if not owned.reaped:
                owned.child.terminate()
                owned.child.wait(timeout=3)
        self.addCleanup(reap_exact_child)
        return owned

    def await_zombie(self, owned):
        deadline = ci.time.monotonic() + 3
        while not owned.exited():
            if ci.time.monotonic() >= deadline:
                self.fail("owned child did not become zombie within bound")
            ci.time.sleep(0.01)

    def test_zombie_only_owned_group_is_reaped_without_any_signal(self):
        for code in (0, 42):
            with self.subTest(code=code):
                owned = self.make_owned(f"raise SystemExit({code})")
                self.await_zombie(owned)
                with patch.object(ci.os, "killpg", side_effect=AssertionError("zombie-only group must not be signalled")) as sent:
                    self.assertEqual(owned.finish(), code)
                sent.assert_not_called()
                self.assertTrue(owned.reaped)
                self.assertEqual(owned.receipt["exit_code"], code)
                self.assertFalse(owned.receipt["forced"])
                self.assertEqual(owned.receipt["residual_count"], 0)

    def test_signal_permission_race_requires_fresh_empty_live_group(self):
        for signum in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(signal=signum):
                owned = self.make_owned("import time; time.sleep(30)")
                self.assertFalse(owned.exited())
                def exit_before_signal(pgid, requested):
                    self.assertEqual((pgid, requested), (owned.child.pid, signum))
                    # Real transition after the production table check and before
                    # its signal result: exit exact held child without reaping it.
                    owned.child.terminate()
                    self.await_zombie(owned)
                    raise PermissionError(1, "synthetic empty-group EPERM")
                with patch.object(ci.os, "killpg", side_effect=exit_before_signal) as sent:
                    self.assertFalse(owned._signal_if_live(signum))
                sent.assert_called_once_with(owned.child.pid, signum)
                self.assertFalse(owned.reaped)
                self.assertEqual(owned.finish(), -signal.SIGTERM)
                self.assertFalse(owned.receipt["forced"])
                self.assertEqual(owned.receipt["residual_count"], 0)

    def test_permission_error_with_live_owned_group_is_not_suppressed(self):
        for signum in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(signal=signum):
                owned = self.make_owned("import time; time.sleep(30)")
                self.assertFalse(owned.exited())
                try:
                    with patch.object(ci.os, "killpg", side_effect=PermissionError(1, "synthetic live-group EPERM")) as sent:
                        with self.assertRaises(PermissionError):
                            owned._signal_if_live(signum)
                    sent.assert_called_once_with(owned.child.pid, signum)
                    self.assertFalse(owned.reaped)
                    self.assertFalse(owned.exited())
                    self.assertNotIn("exit_code", owned.receipt)
                finally:
                    # Patch is gone; use normal owned cleanup, not a foreign PID.
                    owned.finish()

    def test_process_and_listener_probes_retry_once_with_extended_timeout(self):
        self.assertGreaterEqual(ci.PROCESS_PROBE_TIMEOUT, 15.0)
        self.assertGreaterEqual(ci.PROCESS_PROBE_ATTEMPTS, 2)
        ps_calls = []

        def flaky_ps(argv, **kwargs):
            ps_calls.append((argv, kwargs))
            if len(ps_calls) == 1:
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            return subprocess.CompletedProcess(argv, 0, stdout="123 123 S\n", stderr="")

        with patch.object(ci.subprocess, "run", side_effect=flaky_ps), \
             patch.object(ci.time, "sleep"):
            rows = ci.process_table()
        self.assertEqual(rows, {123: (123, "S")})
        self.assertEqual(len(ps_calls), 2)
        self.assertEqual(ps_calls[0][1]["timeout"], ci.PROCESS_PROBE_TIMEOUT)

        lsof_calls = []

        def flaky_lsof(argv, **kwargs):
            lsof_calls.append((argv, kwargs))
            if len(lsof_calls) == 1:
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            return subprocess.CompletedProcess(argv, 0, stdout="456\n", stderr="")

        with patch.object(ci.subprocess, "run", side_effect=flaky_lsof), \
             patch.object(ci.time, "sleep"):
            pids = ci.listeners(1431)
        self.assertEqual(pids, {456})
        self.assertEqual(len(lsof_calls), 2)
        self.assertEqual(lsof_calls[0][1]["timeout"], ci.PROCESS_PROBE_TIMEOUT)

    def test_signal_if_live_falls_back_to_kernel_pgid_check_on_ps_timeout(self):
        owned = self.make_owned("import time; time.sleep(30)")
        self.assertFalse(owned.exited())
        timeout_err = subprocess.TimeoutExpired(["ps"], ci.PROCESS_PROBE_TIMEOUT)
        try:
            with patch.object(ci, "process_table", side_effect=timeout_err):
                sent = owned._signal_if_live(signal.SIGTERM)
            self.assertTrue(sent)
            self.await_zombie(owned)
        finally:
            owned.finish()
        self.assertTrue(owned.reaped)
        with patch.object(ci, "process_table", side_effect=timeout_err):
            with self.assertRaises(ci.Refusal):
                owned._signal_if_live(signal.SIGTERM)


if __name__ == '__main__':
    unittest.main()
