"""Headless worker ownership, failure recovery and compatibility with legacy runs."""
import concurrent.futures
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import time
import unittest

import test_control as fixture
from mcp_client import Client


FAKE_FREEHAND = '''#!/usr/bin/env python3
import json, os, shlex, subprocess, sys, time
from pathlib import Path
root = Path(os.environ['CONTROL_PLANE_ROOT'])
a = sys.argv[1:]
assert a[:2] == ['--provider', 'openai-responses'], a
assert a[2:4] == ['--model', 'gpt-test'], a
assert a[4:7] == ['--effort', 'medium', '-p'], a
assert all(k not in os.environ for k in ('HERDR_ENV', 'HERDR_SOCKET_PATH', 'CODEX_THREAD_ID'))
assignment = Path(a[7].split('Прочитай задание ', 1)[1].split(', рабочий план ', 1)[0])
run = json.loads(assignment.with_name('state.json').read_text())
with (root / 'freehand-starts').open('a') as f:
    f.write(json.dumps(dict(argv=a, cwd=os.getcwd(), pid=os.getpid(), run=run['id'])) + '\\n')
mode = os.environ.get('FREEHAND_TEST_MODE', 'wait')
if mode in ('finish', 'block'):
    command = shlex.split(assignment.read_text().split('Команда панели (из любого cwd): ', 1)[1].strip())
    if mode == 'finish':
        report = assignment.with_name('worker-report.md')
        report.write_text('## Состояние результата\\n\\nРезультат headless исполнителя')
        command += ['finish', '--run', run['id'], '--report', str(report)]
    else:
        command += ['block', '--run', run['id'], '--question', 'Продолжать?', '--checkpoint', 'Сохранён контекст']
    subprocess.run(command, check=True)
elif mode == 'wait':
    while not (root / 'release-freehand').exists():
        time.sleep(0.03)
print('FreeHand test output')
sys.exit(2 if mode == 'error' else 0)
'''


class FreehandTests(unittest.TestCase):
    cli = fixture.ControlTests.cli
    create = fixture.ControlTests.create
    wait_run = fixture.ControlTests.wait_run
    wait_launcher = fixture.ControlTests.wait_launcher

    def setUp(self):
        fixture.ControlTests.setUp(self)
        self.addCleanup(self.release_freehand)
        self.config = Path(self.env['CONTROL_PLANE_CONFIG'])
        settings = json.loads(self.config.read_text())
        for profiles in settings['profiles'].values():
            for profile in profiles.values():
                profile['model'] = 'gpt-test'
        self.config.write_text(json.dumps(settings))
        self.fake = self.root / 'bin/freehand'
        self.fake.write_text(FAKE_FREEHAND)
        self.fake.chmod(0o755)
        self.env['CODEX_THREAD_ID'] = 'unrelated-thread'

    def release_freehand(self):
        # A killed supervisor cannot reap its worker. Keep the fixture directory
        # until the inherited lease is released so the child sees this signal.
        (self.root / 'release-freehand').touch()
        deadline = time.monotonic() + 5
        paths = list(self.root.glob('runs/*/freehand.lock')) + list(self.root.glob('runs/*/freehand.hidden'))
        for path in paths:
            with path.open('r+') as lease:
                while True:
                    try:
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        self.assertLess(time.monotonic(), deadline, f'FreeHand still holds {path}')
                        time.sleep(0.03)

    def start_freehand(self, *extra):
        self.create('task1', *extra)
        opened = self.cli('open', 'task1', '--executor', 'freehand')[0]
        self.assertEqual(opened['action'], 'preparing', opened)
        return self.wait_run(opened['run'])

    def wait_exit(self, run):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            r = self.cli('run', run['id'])
            if r.get('freehand_exit'):
                self.wait_launcher(run['id'])
                return r
            time.sleep(0.03)
        self.fail(str(r))

    def starts(self):
        path = self.root / 'freehand-starts'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_explicit_launch_plan_cwd_concurrent_open_and_no_duplicate(self):
        self.create()
        cwd = self.root / 'working directory'
        cwd.mkdir()
        self.cli('project-set', 'lab', '--cwd', str(cwd))
        plan = self.root / 'tasks/task1/plan.md'
        plan.parent.mkdir(exist_ok=True)
        plan.write_text('Рабочий план')
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.cli('open', 'task1', '--executor', 'freehand')[0], range(2)))
        self.assertEqual(results[0]['run'], results[1]['run'])
        r = self.wait_run(results[0]['run'])
        for _ in range(3):
            opened = self.cli('open', 'task1')[0]
            self.assertEqual(opened['run'], r['id'])
            self.assertEqual(opened['action'], 'existing')
        short = self.cli('run', r['id'], '--compact')
        self.assertEqual(short['adapter'], 'freehand')
        self.assertEqual(short['freehand']['process_status'], 'alive')
        self.assertEqual(r['access_policy'], 'host-permissions')
        self.assertEqual(Path(r['cwd']), cwd)
        self.assertEqual(plan.read_text(), Path(results[0]['state']).with_name('plan.md').read_text())
        (self.root / 'release-freehand').touch()
        r = self.wait_exit(r)
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(self.starts()[0]['cwd'], str(cwd))
        prompt = self.starts()[0]['argv'][-1]
        self.assertIn('plan.md', prompt)
        self.assertIn('docs/worker.md', prompt)
        self.assertIn('AGENTS.md', prompt)
        self.assertFalse(self.log.exists(), 'FreeHand must not contact herdr')
        self.assertEqual(r['status'], 'interrupted')  # process exit is not task acceptance

    def test_headless_override_and_legacy_freehand_on_hc(self):
        settings = json.loads(self.config.read_text())
        settings['adapter'] = 'hc-codex'
        self.config.write_text(json.dumps(settings))
        self.create()
        run = self.wait_run(self.cli('open', 'task1', '--executor', 'freehand-headless')[0]['run'])
        self.assertEqual(run['adapter'], 'freehand')
        for flags in ([], ['--executor', 'freehand']):
            self.assertEqual(self.cli('open', 'task1', *flags)[0]['run'], run['id'])

    def test_start_flag_and_nonzero_exit_are_recorded(self):
        self.env['FREEHAND_TEST_MODE'] = 'error'
        self.create()
        result = self.cli('start', 'task1', '--executor', 'freehand')
        r = self.wait_run(result['run'], 'launch_failed')
        self.wait_launcher(r['id'])
        self.assertEqual(r['freehand_exit']['code'], 2)
        self.assertIn('freehand.log', r['error'])
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'blocked')

    def test_missing_executable_and_retry_after_confirmed_failure(self):
        self.fake.unlink()
        bindings = self.root / 'bindings'
        bindings.mkdir(exist_ok=True)
        (bindings / 'runtime.json').write_text(json.dumps({'freehand_executable': str(self.fake)}))
        self.create()
        first = self.cli('open', 'task1', '--executor', 'freehand')[0]
        r = self.wait_run(first['run'], 'launch_failed')
        self.wait_launcher(r['id'])
        self.assertTrue(r['freehand_spawn_rejected'])
        self.assertIn('freehand-ai', r['error'])
        self.assertIn('freehand login', r['error'])
        self.fake.write_text(FAKE_FREEHAND)
        self.fake.chmod(0o755)
        retry = self.cli('open', 'task1', '--executor', 'freehand')[0]
        self.assertNotEqual(first['run'], retry['run'])
        new = self.wait_run(retry['run'])
        self.assertEqual(new['previous_run'], first['run'])

    def test_killed_supervisor_keeps_child_owned_and_unknown_lease_blocks(self):
        r = self.start_freehand()
        os.kill(r['worker_pid'], signal.SIGKILL)
        self.wait_launcher(r['id'])
        opened = self.cli('open', 'task1', '--executor', 'freehand')[0]
        self.assertEqual(opened['run'], r['id'])
        self.assertEqual(opened['action'], 'existing')
        lease = Path(r['freehand_lease'])
        lease.rename(lease.with_suffix('.hidden'))
        unknown = self.cli('run', r['id'], '--compact')
        self.assertEqual(unknown['freehand']['process_status'], 'unknown')
        failed = self.cli('open', 'task1', '--executor', 'freehand', ok=False)[0]
        self.assertEqual(failed['action'], 'error')
        self.assertIn('неизвестна', failed['error'])
        self.assertEqual(len(self.cli('show', 'tasks', 'task1')['runs']), 1)
        lease.with_suffix('.hidden').rename(lease)
        (self.root / 'release-freehand').touch()

    def test_lost_supervisor_and_exited_child_reconcile_without_fake_success(self):
        r = self.start_freehand()
        os.kill(r['worker_pid'], signal.SIGKILL)
        self.wait_launcher(r['id'])
        os.kill(r['freehand_pid'], signal.SIGKILL)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            r = self.cli('run', r['id'])
            if r['freehand']['process_status'] == 'absent':
                break
            time.sleep(0.03)
        self.assertEqual(r['status'], 'interrupted')
        self.assertIn('итог выполнения не записан', r['error'])

    def test_lost_spawn_ack_recovers_live_child_without_saved_pid(self):
        r = self.start_freehand()
        os.kill(r['worker_pid'], signal.SIGKILL)
        self.wait_launcher(r['id'])
        path = self.root / 'runs' / r['id'] / 'state.json'
        for status in ('launching', 'launch_failed', 'interrupted'):
            state = json.loads(path.read_text())
            state['status'] = status
            state['error'] = 'Потеряно подтверждение spawn'
            for key in ('freehand_pid', 'freehand_identity', 'agent_start_completed'):
                state.pop(key, None)
            path.write_text(json.dumps(state))
            opened = self.cli('open', 'task1')[0]
            self.assertEqual(opened['action'], 'recovered')
            self.assertEqual(opened['run_status'], 'running')
            self.assertEqual(opened['run'], r['id'])
            self.assertIsNone(opened.get('error'))
            self.assertEqual(self.cli('show', 'tasks', 'task1')['runs'], [r['id']])

    def test_incompatible_profile_rejected_before_run_allocation(self):
        self.create()
        settings = json.loads(self.config.read_text())
        for model, effort in [('default', 'medium'), ('claude-test', 'medium'), ('gpt-test', 'ultra')]:
            settings['profiles']['implementation']['normal'].update(model=model, reasoning_effort=effort)
            self.config.write_text(json.dumps(settings))
            result = self.cli('open', 'task1', '--executor', 'freehand', ok=False)[0]
            self.assertEqual(result['action'], 'error', result)
            self.assertIn('FreeHand', result['error'])
            self.assertEqual(self.cli('show', 'tasks', 'task1')['runs'], [])

    def test_legacy_run_is_reused_and_executor_cannot_change(self):
        self.create()
        self.env['FAKE_AUTO_ASSIGNMENT'] = '1'
        first = self.cli('open', 'task1')[0]
        r = self.wait_run(first['run'])
        self.wait_launcher(r['id'])
        self.assertEqual(r['adapter'], 'herdr-codex')
        self.assertNotIn('freehand_lease', r)
        self.env['FAKE_LIVE'] = '1'
        self.assertEqual(self.cli('open', 'task1')[0]['run'], r['id'])
        rejected = self.cli('open', 'task1', '--executor', 'freehand', ok=False)[0]
        self.assertEqual(rejected['action'], 'error')
        self.assertIn('нового запуска', rejected['error'])
        self.assertEqual(self.cli('show', 'tasks', 'task1')['runs'], [r['id']])
        self.assertEqual(self.starts(), [])

    def test_finish_is_preserved_when_process_exits(self):
        self.env['FREEHAND_TEST_MODE'] = 'finish'
        self.create()
        first = self.cli('open', 'task1', '--executor', 'freehand')[0]
        r = self.wait_run(first['run'], 'review')
        r = self.wait_exit(r)
        self.assertEqual(r['status'], 'review')
        result = self.cli('open', 'task1')[0]
        self.assertEqual(result['action'], 'result')
        self.assertEqual(result['run'], r['id'])
        self.assertFalse(self.log.exists())

    def test_block_is_preserved_and_no_new_process_is_opened(self):
        self.env['FREEHAND_TEST_MODE'] = 'block'
        self.create()
        first = self.cli('open', 'task1', '--executor', 'freehand')[0]
        r = self.wait_run(first['run'], 'blocked')
        self.wait_exit(r)
        self.assertEqual(self.cli('open', 'task1')[0]['action'], 'awaiting_answer')
        self.assertEqual(len(self.starts()), 1)

    def test_code_launch_uses_git_worktree(self):
        repo = self.root / 'repository'
        repo.mkdir()
        for args in [('init', '-b', 'main'), ('config', 'user.name', 'Test'),
                     ('config', 'user.email', 'test@example.invalid')]:
            subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True)
        (repo / 'AGENTS.md').write_text('Правила проекта')
        subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(repo), 'commit', '-m', 'Initial'], check=True, capture_output=True)
        self.cli('project-set', 'lab', '--repo', str(repo))
        r = self.start_freehand('--code')
        self.assertNotEqual(Path(r['cwd']), repo)
        self.assertEqual(r['cwd'], r['worktrees'][0]['path'])
        self.assertTrue((Path(r['cwd']) / 'AGENTS.md').is_file())
        self.assertFalse(self.log.exists())

    def test_mcp_exposes_and_uses_executor(self):
        self.create()
        client = Client(fixture.BINARY, env=self.env)
        self.addCleanup(client.close)
        schema = next(tool for tool in client.request('tools/list', {})['result']['tools'] if tool['name'] == 'open')
        self.assertEqual(schema['inputSchema']['properties']['executor']['enum'], ['freehand', 'freehand-headless'])
        response = client.request('tools/call', {'name': 'open', 'arguments': {'ids': ['task1'], 'executor': 'freehand'}})['result']
        self.assertFalse(response['isError'])
        result = json.loads(response['content'][0]['text'])[0]
        self.assertEqual(self.wait_run(result['run'])['adapter'], 'freehand')
