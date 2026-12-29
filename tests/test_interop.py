"""Native multi-process files, locks, recovery and persisted-format compatibility."""
import fcntl
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import random
import resource
import shutil
import stat
import struct
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import unquote, urlsplit
import test_control as fixture
from mcp_client import Client

BINARY = fixture.BINARY
SOURCE = Path(__file__).resolve().parents[1]


class InteropTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='workflow-interop-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / 'state'
        self.bindings = self.root / 'bindings'
        self.config = self.root / 'config.json'
        self.config.write_text('{}')
        self.args = ['--state-root', str(self.state), '--bindings-root', str(self.bindings), '--config', str(self.config)]
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('CONTROL_PLANE_', 'HERDR_'))}
        (self.root / 'bin').mkdir()
        fake = self.root / 'bin/herdr'
        fake.write_text(fixture.FAKE_HERDR)
        fake.chmod(0o755)
        self.log = self.root / 'calls.jsonl'
        self.env.update(HERDR_ENV='1', HERDR_SOCKET_PATH=str(self.log) + '.sock', FAKE_LOG=str(self.log),
                        PATH=str(fake.parent) + os.pathsep + os.environ['PATH'], PYTHONDONTWRITEBYTECODE='1')
        self.cli('project-create', 'demo', '--name', 'Demo')

    def argv(self, *args):
        return [str(BINARY)] + self.args + list(args)

    def cli(self, *args):
        p = subprocess.run(self.argv(*args), env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def run_ready(self, *options):
        self.cli('task-create', 'one', '--project', 'demo', '--title', 'Interop', '--goal', 'Verify',
                 '--acceptance', 'Contracts pass', *options)
        return self.start_one()

    def start_one(self):
        r = self.cli('start', 'one')['run']
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            state = self.cli('run', r)
            if state['status'] == 'running' and not state['launcher_alive']:
                return state
            time.sleep(.02)
        self.fail(state)

    def run_temp(self, run, program, *args, slot='worker'):
        result = subprocess.run(
            self.argv('temp-exec', '--run', run['id'], '--slot', slot, '--',
                      sys.executable, '-c', program, *map(str, args)),
            env=self.env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip()

    @unittest.skipUnless(sys.platform == 'linux', 'Linux temporary storage')
    def test_temporary_cache_is_reused_and_complete_cleans_all_runs(self):
        first = self.run_ready('--agent-review-policy', 'manual')
        paths = self.run_temp(first, '''
import json, os
from pathlib import Path
cache, scratch = Path(os.environ['CARGO_TARGET_DIR']), Path(os.environ['TMPDIR'])
(cache / "cache-entry").write_text("cached")
(scratch / "scratch-entry").write_text("temporary")
print(json.dumps([str(cache), str(scratch)]))
''')
        cache, scratch = map(Path, json.loads(paths))
        self.assertEqual(cache.parts[-5:], ('workflow-temp', first['id'], 'cache', 'worker', 'cargo'))
        self.assertTrue((scratch / 'scratch-entry').exists())
        read_cache = '''
import os
from pathlib import Path
print((Path(os.environ['CARGO_TARGET_DIR']) / 'cache-entry').read_text())
'''
        self.assertEqual(self.run_temp(first, read_cache), 'cached')
        self.cli('interrupt', 'one', '--reason', 'Repeat')
        skipped = self.start_one()
        self.assertFalse((self.state / 'workflow-temp' / skipped['id']).exists())
        self.cli('interrupt', 'one', '--reason', 'Aborted before checks')
        latest = self.start_one()
        previous = self.state / 'runs' / first['id']
        ledger = previous / 'workflow-temp.json'
        original = ledger.read_text()
        other_namespace = json.loads(original)
        other_namespace['pid_namespace'] = 'pid:[0]'
        ledger.write_text(json.dumps(other_namespace))
        with (previous / 'workflow-temp.lock').open('r+') as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            self.run_temp(latest, 'pass')
            self.assertTrue(cache.exists())
        self.assertEqual(self.run_temp(latest, read_cache), 'cached')
        self.assertFalse((cache / 'cache-entry').exists())
        self.assertTrue((scratch / 'scratch-entry').exists())
        ledger.write_text(original)
        report = self.root / 'report.md'
        report.write_text('## Состояние результата\n\nVerified')
        self.cli('finish', '--run', latest['id'], '--report', str(report))
        # The legacy test adapter lists only the initial pane. Model its
        # restart tab as already closed when the review is accepted.
        Path(str(self.log) + '.closed').touch()
        result = self.cli('complete', 'one')
        self.assertEqual(result['temporary_cleanup']['status'], 'completed')
        for run in (first, skipped, latest):
            self.assertFalse((self.state / 'workflow-temp' / run['id']).exists())
            self.assertTrue((self.state / 'runs' / run['id'] / 'assignment.md').is_file())
        self.assertTrue((self.state / 'runs' / latest['id'] / 'result.md').is_file())
        self.assertEqual(self.cli('complete', 'one')['temporary_cleanup'], result['temporary_cleanup'])

    @unittest.skipUnless(sys.platform == 'linux', 'Linux temporary storage')
    def test_temporary_sweep_respects_age_open_file_and_socket(self):
        run = self.run_ready()
        scratch = Path(self.run_temp(run, 'import os; print(os.environ["TMPDIR"])'))
        lease = self.state / 'runs' / run['id'] / 'workflow-temp.lock'
        data = scratch / 'output'
        data.write_text('keep until idle')
        younger = time.time() - 86399
        os.utime(lease, (younger, younger))
        self.assertEqual(self.cli('temp-sweep')['items'], [])
        older = time.time() - 86401
        alias = self.root / 'linked-output'
        alias.hardlink_to(data)
        os.utime(lease, (older, older))
        with alias.open() as stream:
            self.assertEqual(self.cli('temp-sweep')['items'][0]['status'], 'in_use')
            self.assertEqual(stream.read(), 'keep until idle')
        holder = subprocess.Popen(
            [sys.executable, '-c', '''
import ctypes, mmap, sys
with open(sys.argv[1], 'rb') as file:
    mapping = mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ)
import os
os.chdir(sys.argv[2])
assert ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) == 0  # PR_SET_DUMPABLE
print("ready", flush=True)
sys.stdin.read(1)
assert mapping[:4] == b"keep"
assert os.getcwd() == sys.argv[2]
''', str(alias), str(scratch)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True,
        )
        try:
            self.assertEqual(holder.stdout.readline().strip(), 'ready')
            os.utime(lease, (older, older))
            result = subprocess.run(self.argv('temp-sweep'), env=self.env,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn('недоступны', json.loads(result.stdout)['items'][0]['error'])
            self.assertTrue(data.exists())
        finally:
            stdout, stderr = holder.communicate(input='\n', timeout=5)
            self.assertEqual(holder.returncode, 0, stdout + stderr)
        os.utime(lease, (older, older))
        socket_path = scratch / 'listener.sock'
        os.mknod(socket_path, stat.S_IFSOCK | 0o600)
        result = subprocess.run(self.argv('temp-sweep'), env=self.env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertTrue(socket_path.is_socket())
        socket_path.unlink()
        directory = self.state / 'workflow-temp' / run['id']
        quarantine = directory.with_name(f'.{run["id"]}.deleting')
        directory.rename(quarantine)
        directory.symlink_to(self.root, target_is_directory=True)
        result = subprocess.run(self.argv('temp-sweep'), env=self.env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertTrue(directory.is_symlink())
        self.assertTrue(alias.exists())
        directory.unlink()
        (quarantine / '.active' / 'abandoned-activity').touch()
        self.assertEqual(self.cli('temp-sweep')['items'], [])
        self.assertTrue(scratch.exists())
        for i in range(1200):
            (scratch / str(i)).touch()
        os.utime(lease, (older, older))
        def limit_descriptors():
            _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
            resource.setrlimit(resource.RLIMIT_NOFILE, (1024, hard))

        result = subprocess.run(self.argv('temp-sweep'), env=self.env,
                                capture_output=True, text=True, timeout=10,
                                preexec_fn=limit_descriptors)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['items'][0]['status'], 'removed')
        self.assertFalse(scratch.exists())
        self.assertEqual(alias.read_text(), 'keep until idle')
        self.assertTrue((self.state / 'runs' / run['id'] / 'assignment.md').exists())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux temporary storage')
    def test_temporary_cancel_stops_owned_descendant_and_retries_after_failure(self):
        run = self.run_ready()
        scratch = Path(self.run_temp(run, 'import os; print(os.environ["TMPDIR"])'))
        data = scratch / 'open-by-outsider'
        data.touch()
        pid_file = self.root / 'detached-pid'
        process = subprocess.Popen(
            self.argv('temp-exec', '--run', run['id'], '--', sys.executable, '-c', '''
from pathlib import Path
import subprocess, sys
child = subprocess.Popen(
    [sys.executable, "-c", "import ctypes, time; ctypes.CDLL(None).prctl(4, 0, 0, 0, 0); time.sleep(8)"],
    env={}, close_fds=True, start_new_session=True,
)
Path(sys.argv[1]).write_text(str(child.pid))
''', str(pid_file)), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(self.wait_process, process)
        deadline = time.monotonic() + 5
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        pid = int(pid_file.read_text())
        lease = self.state / 'runs' / run['id'] / 'workflow-temp.lock'
        older = time.time() - 86401
        os.utime(lease, (older, older))
        self.assertEqual(self.cli('temp-sweep')['items'][0]['status'], 'in_use')
        self.assertTrue(Path(f'/proc/{pid}').exists())
        with data.open():
            failure = subprocess.run(self.argv('complete', 'one', '--status', 'cancelled'),
                                     env=self.env, capture_output=True, text=True, timeout=10)
            self.assertEqual(failure.returncode, 1, failure.stdout)
            result = json.loads(failure.stdout)
            self.assertEqual(result['temporary_cleanup']['status'], 'failed')
            self.assertEqual(result['cleanup']['status'], 'closed')
            self.assertTrue(data.exists())
            process.communicate(timeout=5)
            self.assertFalse(Path(f'/proc/{pid}').exists())
        result = self.cli('complete', 'one', '--status', 'cancelled')
        self.assertEqual(result['temporary_cleanup']['status'], 'completed')
        self.assertFalse(scratch.exists())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux temporary storage')
    def test_cancel_preserves_unverifiable_socket_and_special_files(self):
        run = self.run_ready()
        scratch = Path(self.run_temp(run, '''
import os, socket
os.chdir(os.environ["TMPDIR"])
for name, kind in (("stream", socket.SOCK_STREAM), ("dgram", socket.SOCK_DGRAM),
                   ("seqpacket", socket.SOCK_SEQPACKET)):
    with socket.socket(socket.AF_UNIX, kind) as endpoint:
        endpoint.bind(name)
print(os.getcwd())
'''))
        data = scratch / 'ordinary'
        data.touch()
        link = scratch / 'link'
        target = self.root / 'outside'
        target.write_text('keep')
        link.symlink_to(target)
        sock = scratch / 'dgram'
        sock.chmod(0)
        def refused(reason):
            result = subprocess.run(self.argv('complete', 'one', '--status', 'cancelled'),
                                    env=self.env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn(reason, json.loads(result.stdout)['temporary_cleanup']['items'][0]['error'])
            self.assertTrue(data.is_file() and link.is_symlink() and sock.is_socket())
        if os.geteuid() != 0:
            refused('Не удалось проверить использование Unix-сокета')
        sock.chmod(0o600)
        fifo = scratch / 'fifo'
        os.mkfifo(fifo)
        refused('чужой файл или специальный объект')
        self.assertTrue(fifo.is_fifo())
        fifo.unlink()
        (scratch / 'read-only-empty-directory').mkdir(mode=0o500)
        result = self.cli('complete', 'one', '--status', 'cancelled')
        self.assertEqual(result['temporary_cleanup']['items'][0]['status'], 'removed')
        self.assertFalse(scratch.exists())
        self.assertEqual(target.read_text(), 'keep')

    @unittest.skipUnless(sys.platform == 'linux' and shutil.which('btrfs'), 'Requires Btrfs')
    def test_cancel_empty_read_only_subvolume_and_retry_nonempty(self):
        run = self.run_ready()
        scratch = Path(self.run_temp(run, 'import os; print(os.environ["TMPDIR"])'))
        if subprocess.check_output(['stat', '-f', '-c', '%T', scratch], text=True).strip() != 'btrfs':
            self.skipTest('Temporary directory is outside Btrfs')
        empty, occupied = scratch / 'empty', scratch / 'occupied'
        for child in (empty, occupied):
            subprocess.run(['btrfs', 'subvolume', 'create', child], check=True, capture_output=True)
        marker = occupied / 'data'
        marker.touch()
        empty.chmod(0o500)
        occupied.chmod(0o500)
        try:
            if os.geteuid() != 0:
                result = subprocess.run(self.argv('complete', 'one', '--status', 'cancelled'),
                                        env=self.env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertTrue(marker.is_file())
            occupied.chmod(0o700)
            done = self.cli('complete', 'one', '--status', 'cancelled')
            self.assertEqual(done['temporary_cleanup']['items'][0]['status'], 'removed')
            self.assertFalse(scratch.exists())
        finally:
            for child in (empty, occupied):
                if child.exists():
                    child.chmod(0o700)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux network namespaces')
    def test_cancel_detects_listener_in_another_network_namespace(self):
        namespace = ['unshare', '--user', '--map-current-user', '--net']
        available = subprocess.run([*namespace, 'true'], capture_output=True, text=True)
        if available.returncode:
            self.skipTest(available.stderr.strip())
        run = self.run_ready()
        scratch = Path(self.run_temp(run, 'import os; print(os.environ["TMPDIR"])'))
        with subprocess.Popen([*namespace, sys.executable, '-c', '''
import os, socket, sys
os.chdir(sys.argv[1])
with socket.socket(socket.AF_UNIX) as service:
    service.bind("peer")
    service.listen()
    os.chdir("/")
    print(os.readlink("/proc/self/ns/net"), flush=True)
    sys.stdin.buffer.read(1)
''', str(scratch)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as peer:
            try:
                netns = peer.stdout.readline().strip()
                self.assertTrue(netns and netns != os.readlink('/proc/self/ns/net'))
                refused = subprocess.run(self.argv('complete', 'one', '--status', 'cancelled'),
                                         env=self.env, capture_output=True, text=True, timeout=10)
                self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
                self.assertIn('Unix-сокет используется', refused.stdout)
                self.assertTrue((scratch / 'peer').is_socket())
            finally:
                peer.communicate(input='x', timeout=5)
        result = self.cli('complete', 'one', '--status', 'cancelled')
        self.assertEqual(result['temporary_cleanup']['items'][0]['status'], 'removed')

    @unittest.skipUnless(sys.platform == 'linux', 'Linux temporary storage')
    def test_temporary_inspector_rejects_untrusted_executable(self):
        run = self.run_ready()
        scratch = Path(self.run_temp(run, 'import os; print(os.environ["TMPDIR"])'))
        data = scratch / 'must-survive'
        data.touch()
        fake = self.root / 'fake-inspector'
        marker = self.root / 'executed'
        fake.write_text(f'#!/bin/sh\ntouch "{marker}"\nprintf \'{{"version":1,"used":false}}\\n\'\n')
        fake.chmod(0o755)
        self.bindings.mkdir(exist_ok=True)
        runtime = self.bindings / 'runtime.json'
        runtime.write_text(json.dumps({'temp_inspector': str(fake)}))
        lease = self.state / 'runs' / run['id'] / 'workflow-temp.lock'
        older = time.time() - 86405
        os.utime(lease, (older, older))
        result = subprocess.run(self.argv('temp-sweep'), env=self.env, capture_output=True,
                                text=True, timeout=10)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('должны принадлежать root', json.loads(result.stdout)['items'][0]['error'])
        self.assertFalse(marker.exists())
        self.assertTrue(data.exists())
        runtime.unlink()
        self.assertEqual(self.cli('temp-sweep')['items'][0]['status'], 'removed')

    @staticmethod
    def wait_process(process):
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)

    def test_schedule_tick_race_cancel_and_restart(self):
        from datetime import datetime, timedelta, timezone
        self.cli('task-create', 'template', '--project', 'demo', '--title', 'Recurring', '--goal', 'Check', '--acceptance', 'Pass')
        now = datetime.now(timezone.utc)
        due = now - timedelta(minutes=2)
        days = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']
        self.cli('schedule-create', 'weekly', '--template', 'template', '--days', days[due.weekday()], '--time', due.strftime('%H:%M'), '--timezone', 'UTC')
        file = self.state / 'schedules/weekly.json'
        data = json.loads(file.read_text())
        data['cursor'] = (due - timedelta(minutes=2)).isoformat()
        file.write_text(json.dumps(data))
        tick = subprocess.Popen(self.argv('schedule-tick'), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        cancel = subprocess.Popen(self.argv('schedule-cancel', 'weekly'), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for proc in (tick, cancel):
            out, err = proc.communicate(timeout=15)
            self.assertEqual(proc.returncode, 0, out + err)
        schedule = self.cli('schedule-show', 'weekly')
        self.assertEqual(schedule['status'], 'cancelled')
        self.assertLessEqual(len(schedule['history']), 1)
        if schedule['history']:
            occurrence = schedule['history'][0]
            task = self.cli('show', 'tasks', occurrence['task'])
            self.assertEqual(task['active_run'], occurrence['run'])
            self.assertNotEqual(task['id'], 'template')
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                state = self.cli('run', occurrence['run'])
                if not state['launcher_alive']:
                    break
                time.sleep(.05)
            self.assertFalse(state['launcher_alive'])
        self.cli('schedule-tick')
        self.assertEqual(self.cli('schedule-show', 'weekly')['history'], schedule['history'])

    def test_schedule_concurrent_ticks_and_recovery(self):
        from datetime import datetime, timedelta, timezone
        self.cli('task-create', 'template', '--project', 'demo', '--title', 'T', '--goal', 'G', '--acceptance', 'A')
        now = datetime.now(timezone.utc)
        due = now - timedelta(minutes=2)
        weekdays = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']
        self.cli('schedule-create', 'daily', '--template', 'template', '--days', weekdays[due.weekday()], '--time', due.strftime('%H:%M'), '--timezone', 'UTC')
        path = self.state / 'schedules/daily.json'
        record = json.loads(path.read_text())
        record['cursor'] = (due - timedelta(minutes=2)).isoformat()
        path.write_text(json.dumps(record))
        processes = [subprocess.Popen(self.argv('schedule-tick'), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        for p in processes:
            out, err = p.communicate(timeout=15)
            self.assertEqual(p.returncode, 0, out + err)
        record = self.cli('schedule-show', 'daily')
        self.assertEqual(len(record['history']), 1)
        item = record['history'][0]
        self.assertEqual(item['state'], 'started')
        self.assertIsNotNone(item['run'])
        self.assertEqual(self.cli('show', 'tasks', item['task'])['active_run'], item['run'])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            worker = self.cli('run', item['run'])
            if not worker['launcher_alive']:
                break
            time.sleep(.05)
        self.assertFalse(worker['launcher_alive'])
        stored = json.loads(path.read_text())
        stored['history'][0]['state'] = 'starting'
        stored['history'][0]['run'] = None
        path.write_text(json.dumps(stored))
        self.cli('schedule-tick')
        recovered = self.cli('schedule-show', 'daily')['history']
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]['run'], item['run'])
        self.assertEqual(recovered[0]['state'], 'started')

    def test_schedule_overlap_uncertain_and_manual_resolution(self):
        from datetime import datetime, timedelta, timezone
        self.cli('task-create', 'template', '--project', 'demo', '--title', 'T', '--goal', 'G', '--acceptance', 'A')
        self.cli('task-create', 'prior', '--project', 'demo', '--title', 'Prior', '--goal', 'G', '--acceptance', 'A')
        now = datetime.now(timezone.utc)
        due = now - timedelta(minutes=2)
        weekdays = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']
        self.cli('schedule-create', 'daily', '--template', 'template', '--days', weekdays[due.weekday()], '--time', due.strftime('%H:%M'), '--timezone', 'UTC')
        path = self.state / 'schedules/daily.json'
        record = json.loads(path.read_text())
        record['cursor'] = (due - timedelta(minutes=2)).isoformat()
        record['history'] = [{'state': 'starting', 'task': 'prior', 'run': None, 'scheduled_at': (due - timedelta(days=1)).isoformat()}]
        path.write_text(json.dumps(record))
        self.cli('schedule-tick')
        history = self.cli('schedule-show', 'daily')['history']
        self.assertEqual([item['state'] for item in history], ['uncertain', 'skipped_overlap'])
        self.cli('task-set', 'prior', '--status', 'cancelled')
        record = json.loads(path.read_text())
        record['cursor'] = (due - timedelta(minutes=2)).isoformat()
        path.write_text(json.dumps(record))
        self.cli('schedule-tick')
        history = self.cli('schedule-show', 'daily')['history']
        self.assertEqual(history[-1]['state'], 'started')
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            worker = self.cli('run', history[-1]['run'])
            if not worker['launcher_alive']:
                break
            time.sleep(.05)
        self.assertFalse(worker['launcher_alive'])

    def test_schedule_pause_resume_and_no_herdr(self):
        self.cli('task-create', 'template', '--project', 'demo', '--title', 'T', '--goal', 'G', '--acceptance', 'A')
        created = self.cli('schedule-create', 'daily', '--template', 'template', '--days', 'mon,tue,wed,thu,fri', '--time', '09:00', '--timezone', 'Europe/Moscow')
        self.assertIsNotNone(created['next_at'])
        self.assertEqual(self.cli('schedule-pause', 'daily')['status'], 'paused')
        self.assertIsNone(self.cli('schedule-show', 'daily')['next_at'])
        self.assertEqual(self.cli('schedule-resume', 'daily')['status'], 'active')
        env = {k: v for k, v in self.env.items() if not k.startswith('HERDR_')}
        proc = subprocess.run(self.argv('schedule-tick'), env=env, capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('herdr-session', proc.stdout)
        self.assertEqual(self.cli('schedule-show', 'daily')['history'], [])

    def test_native_processes_obey_same_flock(self):
        self.state.mkdir(exist_ok=True)
        with (self.state / '.control.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            processes = [subprocess.Popen(self.argv('project-create', name, '--name', name),
                                          env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                         for name in ('first', 'second')]
            try:
                time.sleep(.15)
                self.assertTrue(all(p.poll() is None for p in processes))
                self.assertFalse((self.state / 'projects/second.json').exists())
                self.assertFalse((self.state / 'projects/first.json').exists())
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
            for p in processes:
                out, err = p.communicate(timeout=10)
                self.assertEqual(p.returncode, 0, out + err)
        self.assertEqual(len(self.cli('projects')), 3)

    def test_concurrent_cli_open_claims_exactly_one_run(self):
        self.cli('task-create', 'one', '--project', 'demo', '--title', 'Interop', '--goal', 'Verify', '--acceptance', 'Pass')
        processes = [subprocess.Popen(self.argv('open', 'one'), env=self.env, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True) for _ in range(2)]
        results = []
        for p in processes:
            out, err = p.communicate(timeout=10)
            self.assertEqual(p.returncode, 0, out + err)
            results.append(json.loads(out)[0])
        self.assertEqual(results[0]['run'], results[1]['run'])
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            r = self.cli('run', results[0]['run'])
            if not r['launcher_alive']:
                break
            time.sleep(.02)
        self.assertEqual(r['status'], 'running')
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(sum(c[:2] == ['agent', 'start'] or c[2:4] == ['agent', 'start'] for c in calls), 1)

    def test_concurrent_mcp_servers_claim_one_executor(self):
        self.cli('task-create', 'one', '--project', 'demo', '--title', 'Concurrent MCP',
                 '--goal', 'One run', '--acceptance', 'One executor')
        clients = [Client(Path(BINARY).resolve(), self.args, self.env) for _ in range(2)]
        for client in clients:
            self.addCleanup(client.close)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(client.call, 'open', {'ids': ['one']}) for client in clients]
            results = [f.result(timeout=15) for f in futures]
        self.assertTrue(all(not error for _, error in results), results)
        self.assertEqual(results[0][0][0]['run'], results[1][0][0]['run'])
        run = results[0][0][0]['run']
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            state = self.cli('run', run)
            if state['status'] == 'running' and not state['launcher_alive']:
                break
            time.sleep(.02)
        self.assertEqual(state['status'], 'running')
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(sum(c[:2] == ['agent', 'start'] or c[2:4] == ['agent', 'start'] for c in calls), 1)

    def test_snapshots_unknown_values_and_review_across_processes(self):
        r = self.run_ready()
        project_file = self.state / 'projects/demo.json'
        p = json.loads(project_file.read_text())
        p['future'] = {'ratio': 1e-6, 'count': 123456789012345678901234567890, 'extra': 'Straße Σς'}
        project_file.write_text(json.dumps(p))
        self.cli('project-set', 'demo', '--description', 'kept')
        self.assertEqual(self.cli('show', 'projects', 'demo')['future'], p['future'])
        report = self.root / 'report.md'
        report.write_text('## Состояние результата\n\nПроверено [данные](data.txt).')
        self.cli('finish', '--run', r['id'], '--report', str(report))
        attempt = self.cli('review-request', '--run', r['id'])
        snap = json.loads(Path(attempt['snapshot']).read_text())
        expected = hashlib.sha256(json.dumps(snap['manifest'], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        self.assertEqual(attempt['version'], expected)
        self.cli('review-read', '--run', r['id'], '--id', attempt['id'], '--section', 'manifest')
        self.cli('review-claim', '--run', r['id'], '--id', attempt['id'], '--actor', 'reviewer')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=attempt['version'], status='passed', conclusion='Checked',
                                          findings=[], suggestions=[], evidence=['Interop'], limitations=[])))
        self.cli('review-conclude', '--run', r['id'], '--id', attempt['id'], '--actor', 'reviewer', '--result', str(verdict))
        self.assertEqual(self.cli('review-show', '--run', r['id'])['attempts'][-1]['status'], 'passed')

    def test_feedback_reservation_repairs_interrupted_paired_writes(self):
        r = self.run_ready()
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nChecked')
        self.cli('finish', '--run', r['id'], '--report', str(report))
        a = self.cli('review-request', '--run', r['id'])
        self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', 'tester')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='changes_requested', conclusion='Fix',
                                          findings=['Fix error'], suggestions=[], evidence=['Reproduced'], limitations=[])))
        self.cli('review-conclude', '--run', r['id'], '--id', a['id'], '--actor', 'tester', '--result', str(verdict))
        self.cli('review-feedback', '--run', r['id'], '--id', a['id'])
        task_file = self.state / 'tasks/one.json'
        task = json.loads(task_file.read_text()); task['status'] = 'review'; task_file.write_text(json.dumps(task))
        # Model a crash after the run write but before the task write; retry repairs it.
        self.cli('review-feedback', '--run', r['id'], '--id', a['id'])
        self.assertEqual(self.cli('show', 'tasks', 'one')['status'], 'running')
        self.assertEqual(self.cli('run', r['id'])['status'], 'running')
        self.assertEqual(len(self.cli('review-show', '--run', r['id'])['attempts']), 1)

    def test_warm_mcp_reads_external_updates_and_does_not_invoke_python(self):
        with_client = Client(Path(BINARY).resolve(), self.args, self.env)
        self.addCleanup(with_client.close)
        self.assertEqual(with_client.call('projects', {})[0][0]['name'], 'Demo')
        self.cli('project-set', 'demo', '--name', 'External')
        self.assertEqual(with_client.call('projects', {})[0][0]['name'], 'External')
        env = {**self.env, 'PATH': '/does-not-exist'}
        client = Client(Path(BINARY).resolve(), self.args, env)
        self.addCleanup(client.close)
        self.assertEqual(client.call('memory-add', {'project': 'demo', 'title': 'Native', 'text': 'Straße'})[1], False)
        self.assertEqual(client.call('memory-list', {'project': 'demo', 'query': 'STRASSE', 'limit': 10})[0]['total'], 1)

    def memory_fixture(self, key, title, *, project='demo', kind='decision', text='', run=None, **extra):
        folder = self.state / 'memory' / project
        folder.mkdir(parents=True, exist_ok=True)
        body = folder / (key + '.md')
        body.write_text(text)
        row = dict(id=key, project=project, title=title, file=str(body.relative_to(self.state)),
                   created_at=extra.pop('created_at', '2026-01-10T09:00:00+00:00'), kind=kind, run=run, **extra)
        body.with_suffix('.json').write_text(json.dumps(row))
        return row

    def test_memory_changes_and_scope_via_cli_and_mcp(self):
        client = Client(BINARY, self.args, self.env)
        self.addCleanup(client.close)
        old = self.memory_fixture('mem-a', 'Порядок управляющего')
        self.memory_fixture('mem-b', 'Упоминание', text='mem-a')
        self.memory_fixture('mem-other', 'Чужое', project='other')
        self.memory_fixture('mem-global', 'Общее', project='shared')
        self.memory_fixture('mem-work', 'Отчёт', kind='work')
        def snapshot():
            return {p: p.read_bytes() for p in (self.state / 'memory').glob('*/*')}
        original = snapshot()
        self.assertEqual(self.cli('memory-list', '--project', 'demo', '--query', 'управляющего'), [old])
        add = dict(project='demo', title='Установка', text='Сверять версию', change='Проверять отдельно')
        for bad in [dict(clarifies='mem-a'), dict(clarifies='mem-a', scope=' '),
                    dict(replaces='mem-a', clarifies='mem-b', scope='x'), dict(replaces='mem-a', change=''),
                    dict(replaces='mem-other'), dict(replaces='mem-global'), dict(replaces='mem-work'),
                    dict(replaces='mem-a', project='shared'), dict(replaces='mem-a', kind='work'),
                    dict(replaces='mem-missing'), dict(replaces='../other/mem-other'), dict(scope='x')]:
            self.assertTrue(client.call('memory-add', {**add, **bad})[1], bad)
        self.assertEqual(snapshot(), original)
        result, failed = client.call('memory-add', dict(add, clarifies='mem-a', scope='Выпуск'))
        self.assertFalse(failed, result)
        first = Path(result['file']).stem
        second = self.cli('memory-add', '--project', 'demo', '--kind', 'decision', '--title', 'Факты',
                          '--text', 'Смотреть процесс', '--replaces', first, '--change', 'Сверить процесс')
        page = self.cli('memory-list', '--project', 'demo', '--query', 'управляющего', '--limit', '1')
        self.assertEqual(page['total'], 1)
        row = page['items'][0]
        self.assertEqual(row['id'], old['id'])
        self.assertNotIn('relation_issues', row)
        self.assertEqual([u['id'] for u in row['updates']], [first, Path(second['file']).stem])
        self.assertEqual(row['updates'][0]['relation'], dict(type='clarifies', target='mem-a',
                                                             scope='Выпуск', change=add['change']))
        self.assertEqual(row['updates'][1]['relation']['type'], 'replaces')
        for update in row['updates']:
            self.assertTrue(update['created_at'] and (self.state / update['file']).is_file())
        args = dict(project='demo', query='mem-a', limit=1)
        self.assertEqual(client.call('memory-list', args), (dict(page, total=2, next_offset=1), False))
        self.assertEqual(client.call('memory-list', dict(args, all_versions=True))[0]['items'][0]['id'], 'mem-b')
        self.cli('memory-add', '--project', 'demo', '--title', 'Иное', '--text', 'Вариант',
                 '--replaces', 'mem-a', '--change', 'Другой выбор')
        conflict = client.call('memory-list', args)[0]['items'][0]
        self.assertEqual(conflict['relation_issues'], ['conflict'])
        self.assertEqual(len(conflict['updates']), 3)
        self.assertTrue(original.items() <= snapshot().items())

    def test_memory_cycles_conflicts_and_project_boundaries(self):
        def link(target, scope='a'):
            return dict(type='clarifies', target=target, scope=scope, change='new')
        self.memory_fixture('a', 'one', relation=link('b'))
        self.memory_fixture('b', 'two', relation=link('a'))
        self.memory_fixture('x', 'local')
        self.memory_fixture('y', 'global', project='shared', relation=link('x'))
        self.memory_fixture('z', 'private', project='other', relation=link('x'))
        self.memory_fixture('p', 'first', relation=link('x'))
        self.memory_fixture('q', 'second', relation=link('x', 'b'))
        args = ['memory-list', '--project', 'demo']
        rows = {r['id']: r for r in self.cli(*args)}
        self.assertEqual(rows['a']['relation_issues'], ['cycle'])
        self.assertEqual([v['id'] for v in rows['a']['updates']], ['b'])
        self.assertEqual(rows['y']['relation_issues'], ['missing_target'])
        self.assertEqual(self.cli('memory-list', '--project', 'shared'), [rows['y']])
        self.assertNotIn('z', rows)
        self.assertNotIn('relation_issues', rows['x'])
        self.assertEqual([v['id'] for v in rows['x']['updates']], ['p', 'q'])
        self.memory_fixture('r', 'third', relation=link('x', ' A '))
        self.assertEqual(self.cli(*args, '--query', 'first')[0]['relation_issues'], ['conflict'])

    def test_memory_selection_ranking_and_full_results(self):
        client = Client(BINARY, self.args, self.env)
        self.addCleanup(client.close)
        self.memory_fixture('a', 'Поиск', kind='knowledge')
        self.memory_fixture('b', 'Поиск записи', project='shared')
        for key in ('c', 'd'):
            self.memory_fixture(key, 'Заметка', text='Поиск')
        for key, run in [('e', 'one'), ('f', 'one'), ('g', 'two'), ('h', 'two')]:
            self.memory_fixture(key, 'Поиск: выполненная работа', kind='work', run=run)
        self.memory_fixture('z', 'Поиск', project='other')
        params = dict(project='demo', query='ПОИСК')
        args = ['memory-list', '--project', 'demo', '--query', 'ПОИСК']
        page = self.cli(*args, '--select')
        self.assertEqual(client.call('memory-list', dict(params, select=True)), (page, False))
        self.assertEqual(page['full'], params)
        self.assertEqual(page['matched'], 4)
        self.assertEqual([r['id'] for r in page['items']], ['a', 'b', 'd'])
        self.assertEqual(page['items'][1]['project'], 'shared')
        self.assertTrue(all(r['created_at'] and (self.state / r['file']).is_file() for r in page['items']))
        full = self.cli(*args)
        self.assertEqual(len(full), 8)
        self.assertEqual(client.call('memory-list', page['full']), (full, False))
        self.assertEqual(self.cli('memory-list', '--project', 'demo', '--select', '--query', 'отчёт')['items'], [])
        empty = subprocess.run(self.argv('memory-list', '--project', 'demo', '--select'),
                               capture_output=True, text=True, env=self.env)
        self.assertNotEqual(empty.returncode, 0)
        self.assertIn('--query', empty.stdout + empty.stderr)
        for bad in [dict(query=None), dict(query='  '), dict(all_versions=True), dict(limit=5),
                    dict(submissions='run-1'), dict(offset=1)]:
            self.assertTrue(client.call('memory-list', dict(params, select=True, **bad))[1], bad)

    def test_memory_selection_links_share_budget_and_scope(self):
        def link(target, scope=None):
            return dict(type='clarifies' if scope else 'replaces', target=target, scope=scope, change='new')
        self.memory_fixture('a', 'Правило')
        self.memory_fixture('b', 'Выпуск', relation=link('a', 'Стенд'))
        self.memory_fixture('c', 'Новый выпуск', relation=link('b'))
        self.memory_fixture('d', 'Иное', relation=link('a', 'СТЕНД'))
        self.memory_fixture('e', 'См. a', kind='knowledge')
        self.memory_fixture('a', 'Чужое', project='other')
        self.memory_fixture('f', 'Чужая ссылка', project='other', relation=link('a'))
        self.memory_fixture('g', 'Общее', project='shared', relation=link('a'))
        def pick(query, project='demo'):
            return self.cli('memory-list', '--project', project, '--query', query, '--select')['items']
        rows = pick('a')
        self.assertEqual([r['id'] for r in rows], ['a', 'b', 'c'])
        self.assertEqual(rows[0]['update_count'], 3)
        self.assertTrue(rows[1]['has_replacement'])
        self.assertTrue(all(r['relation_issues'] == ['conflict'] and 'updates' not in r for r in rows))
        self.assertEqual(rows[1]['relation'], link('a', 'Стенд'))
        self.assertEqual(pick('Правило'), rows)
        self.assertEqual(len(self.cli('memory-list', '--project', 'demo', '--query', 'Правило')[0]['updates']), 3)
        self.assertEqual(pick('Правило', 'shared'), [])
        self.assertEqual(pick('Чуж'), [])
        shared, = pick('Общее')
        self.assertEqual(shared['relation_issues'], ['missing_target'])
        self.assertNotIn('target', shared['relation'])
        self.memory_fixture('a', 'Общее правило', project='shared')
        self.assertEqual([(r['project'], r['id']) for r in pick('a')], [('demo', 'a'), ('shared', 'a'), ('demo', 'b')])
        self.assertEqual([r['id'] for r in pick('a', 'shared')], ['a', 'g'])
        self.memory_fixture('x', 'Цикл', relation=link('y'))
        self.memory_fixture('y', 'Возврат', relation=link('x'))
        self.assertEqual([r['relation_issues'] for r in pick('Цикл')], [['cycle'], ['cycle']])

    def test_memory_selection_rejects_foreign_paths(self):
        client = Client(BINARY, self.args, self.env)
        self.addCleanup(client.close)
        other = self.memory_fixture('z', 'Чужое', project='other')
        local = self.memory_fixture('a', 'Правило')
        body = self.state / local['file']
        meta = body.with_suffix('.json')
        params = dict(project='demo', query='Правило', select=True)
        retry = dict(project='demo', kind='decision', title='Правило', text='Новый текст')
        meta.write_text(json.dumps(dict(local, file=other['file'])))
        self.assertTrue(client.call('memory-list', params)[1])
        self.assertTrue(client.call('memory-add', retry)[1])
        meta.write_text(json.dumps(local))
        body.unlink()
        body.symlink_to(self.state / other['file'])
        self.assertTrue(client.call('memory-list', params)[1])
        self.assertTrue(client.call('memory-add', retry)[1])
        body.unlink()
        body.write_text('Правило')
        self.assertEqual(client.call('memory-list', params)[0]['items'][0]['file'], local['file'])

    def test_memory_selection_rejects_malformed_metadata(self):
        client = Client(BINARY, self.args, self.env)
        self.addCleanup(client.close)
        foreign = self.memory_fixture('xx', 'Чужое', project='other')
        self.memory_fixture('base', 'Источник')
        link = dict(type='clarifies', target='base', change='new', scope='test')
        local = self.memory_fixture('root', 'Правило', relation=link, text='root')
        meta = (self.state / local['file']).with_suffix('.json')
        params = dict(project='demo', query='root', select=True)
        args = ['memory-list', '--project', 'demo', '--query', 'root']
        bad = [dict(local, relation={**link, field: foreign}) for field in ('target', 'type', 'change', 'scope')]
        bad.extend([dict(local, relation=[foreign]), dict(local, title=foreign), dict(local, created_at=foreign)])
        for row in bad:
            meta.write_text(json.dumps(row))
            self.assertEqual(self.cli(*args, '--all-versions'), [row])
            result = subprocess.run(self.argv(*args, '--select'), env=self.env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertNotIn(foreign['file'], result.stdout + result.stderr)
            message, failed = client.call('memory-list', params)
            self.assertTrue(failed, message)
            self.assertNotIn(foreign['file'], str(message))
        meta.write_text(json.dumps(dict(local, relation=dict(link, extra=foreign))))
        self.assertEqual(self.cli(*args, '--select')['items'][0]['relation'], link)
        self.assertEqual(client.call('memory-list', params)[0]['items'][0]['relation'], link)

    def test_memory_versions_before_pagination(self):
        title = 'Календарь: выполненная работа'
        def work(key, run='one', **extra):
            return self.memory_fixture(key, title, kind='work', run=run, **extra)
        work('a', text='уникальная деталь')
        work('b')
        work('c', 'two', origin='finish', submission=2)
        work('d', 'two', origin='finish', submission=1)
        work('e', project='shared')
        work('f', None)
        self.memory_fixture('g', 'Заметка', kind='work', run='one')
        self.memory_fixture('h', 'Знание', kind='knowledge', run='one')
        self.memory_fixture('i', 'Решение', run='one')
        args = ['memory-list', '--project', 'demo']
        raw = self.cli(*args)
        self.assertEqual([m['id'] for m in raw], list('eabcdfghi'))
        self.assertEqual(self.cli(*args, '--all-versions', '--limit', '3')['total'], 9)
        pages = [self.cli(*args, '--limit', '3', '--offset', str(offset)) for offset in (0, 3, 6, 9)]
        self.assertEqual([p['total'] for p in pages], [7]*4)
        self.assertEqual([p['next_offset'] for p in pages], [3, 6, None, None])
        rows = [r for p in pages for r in p['items']]
        self.assertEqual([r['id'] for r in rows], list('ihgfecb'))
        self.assertEqual([r.get('version_count') for r in rows], [None]*4 + [1, 2, 2])
        result = self.cli(*args, '--query', 'деталь', '--limit', '1')
        self.assertEqual(result['total'], 1)
        group = result['items'][0]
        self.assertEqual(group['id'], 'b')
        self.assertEqual(group['matched_versions'][0]['id'], 'a')
        client = Client(BINARY, self.args, self.env)
        self.addCleanup(client.close)
        history, failed = client.call('memory-list', group['history'])
        self.assertFalse(failed, history)
        self.assertEqual([r['id'] for r in history], ['b', 'a'])
        second = self.cli(*args, '--submissions', 'two', '--limit', '1')
        self.assertEqual(second['items'][0]['id'], 'c')
        self.assertEqual(second['next_offset'], 1)
        self.assertEqual(self.cli(*args), raw)

    def test_memory_mixed_history_and_exact_hit_on_old_submission(self):
        title = 'Поиск: выполненная работа'
        def work(key, minute, **extra):
            self.memory_fixture(key, title, kind='work', run='one',
                                created_at=f'2026-01-10T09:{minute:02}:00+00:00', **extra)
        work('mem-a', 1, origin='finish', submission=1)
        work('mem-b', 2, text='second')
        args = ['memory-list', '--project', 'demo']
        def history():
            return [r['id'] for r in self.cli(*args, '--submissions', 'one')]
        self.assertEqual(history(), ['mem-b', 'mem-a'])
        latest = self.cli(*args, '--query', 'second', '--limit', '1')['items'][0]
        self.assertEqual(latest['id'], 'mem-b')
        self.assertNotIn('matched_versions', latest)
        work('mem-c', 3, origin='finish', submission=3, text='mem-a')
        self.assertEqual(history(), ['mem-c', 'mem-b', 'mem-a'])
        self.memory_fixture('mem-z', 'Упоминание', text='mem-a', created_at='2026-01-10T09:03:00+00:00')
        search = [*args, '--query', 'mem-a', '--limit', '1']
        page = self.cli(*search)
        self.assertEqual((page['total'], page['next_offset']), (2, 1))
        self.assertEqual(page['items'][0]['id'], 'mem-c')
        self.assertEqual(page['items'][0]['matched_versions'][0]['id'], 'mem-a')
        self.assertEqual(self.cli(*search, '--offset', '1')['items'][0]['id'], 'mem-z')
        work('mem-d', 3)
        self.assertEqual(history(), ['mem-d', 'mem-c', 'mem-b', 'mem-a'])
        client = Client(BINARY, self.args, self.env)
        self.addCleanup(client.close)
        again, failed = client.call('memory-list', dict(project='demo', query='mem-a', limit=1))
        self.assertFalse(failed, again)
        self.assertEqual(again['items'][0]['id'], 'mem-d')
        self.assertIn('mem-a', [v['id'] for v in again['items'][0]['matched_versions']])

    def test_memory_retry_keeps_source_scope_and_project(self):
        run = self.run_ready('--agent-review-policy', 'manual')['id']
        client = Client(BINARY, self.args, self.env)
        self.addCleanup(client.close)
        def add(**args):
            saved, failed = client.call('memory-add', dict(kind='knowledge', title='Экспорт', **args))
            self.assertFalse(failed, saved)
            return Path(saved['file'])
        args = dict(project='demo', run=run)
        source = self.root / 'fact.md'
        text = 'Сборка 2. [Тест](proof.md)'
        source.write_bytes((text + '\r\n').encode())
        first = self.cli('memory-add', '--project', 'demo', '--run', run, '--kind', 'knowledge',
                         '--title', 'Экспорт', '--file', str(source))
        original = Path(first['file'])
        snapshot = original.read_bytes()
        source.write_text(text)
        self.assertEqual(add(**args, file=str(source)), original)
        self.assertEqual(original.read_bytes(), snapshot)
        other = self.root / 'other/fact.md'
        other.parent.mkdir()
        other.write_text(text)
        self.assertNotEqual(add(**args, file=str(other)), original)
        self.assertNotEqual(add(project='shared', run=run, file=str(source)), original)
        self.assertNotEqual(add(project='demo', file=str(source)), original)
        clarification = dict(**args, text='Только x64, протокол 2', clarifies=original.stem, change='Только x64')
        linux = add(**clarification, scope='Linux')
        self.assertEqual(add(**clarification, scope='Linux'), linux)
        self.assertNotEqual(add(**clarification, scope='BSD'), linux)
        replacement = dict(**args, text='Сборка 3, протокол 3', replaces=linux.stem, change='Все архитектуры')
        self.assertEqual(add(**replacement), add(**replacement))
        row = self.cli('memory-list', '--project', 'demo', '--select', '--query', original.stem)['items'][0]
        self.assertEqual(row['update_count'], 3)
        self.assertNotIn('relation_issues', row)

    def test_memory_broken_metadata_does_not_block_ordinary_finish(self):
        run = self.run_ready('--agent-review-policy', 'manual')['id']
        folder = self.state / 'memory/demo'
        folder.mkdir(parents=True, exist_ok=True)
        broken = {folder / 'bad-json.json': b'{"title":', folder / 'bad-utf8.json': b'{"title":"\xd0'}
        for path, data in broken.items():
            path.write_bytes(data)
        report = self.root / 'report.md'
        report.write_text('## Состояние результата\n\nПроверено')
        submit = ['finish', '--run', run, '--report', str(report)]
        self.cli(*submit, '--check-only')
        self.assertEqual(set(folder.iterdir()), set(broken))
        self.assertEqual(self.cli(*submit)['status'], 'review')
        add = ['memory-add', '--project', 'demo', '--run', run, '--kind', 'knowledge',
               '--title', 'Экспорт', '--text', 'Сборка 2, тест P2, только x64']
        self.assertEqual(self.cli(*add), self.cli(*add))
        self.assertEqual({p: p.read_bytes() for p in broken}, broken)
        kinds = [json.loads(p.read_bytes())['kind'] for p in folder.glob('mem-*.json')]
        self.assertCountEqual(kinds, ['work', 'knowledge'])

    def test_memory_decision_retry_after_interrupted_finish(self):
        run = self.run_ready('--agent-review-policy', 'manual')['id']
        report = self.root / 'report.md'
        report.write_text('## Состояние результата\n\nПроверено')
        choice = self.root / 'choice.md'
        choice.write_text('Выбран B, поскольку A теряет поля.')
        submit = ['finish', '--run', run, '--report', str(report), '--decisions', str(choice)]
        state = self.state / 'runs' / run / 'state.json'
        task = self.state / 'tasks/one.json'
        before = {p: p.read_bytes() for p in (state, task)}
        self.cli(*submit, '--check-only')
        self.assertEqual(self.cli('memory-list', '--project', 'demo'), [])
        self.cli(*submit)
        saved = self.cli('memory-list', '--project', 'demo')
        self.assertEqual(len(saved), 2)
        # Simulate interruption after memory writes, before run/task updates.
        for path, data in before.items():
            path.write_bytes(data)
        self.cli(*submit)
        add = ['memory-add', '--project', 'demo', '--run', run, '--kind', 'decision', '--title', 'Формат']
        self.cli(*add, '--text', choice.read_text())
        self.assertEqual(self.cli('memory-list', '--project', 'demo'), saved)
        self.cli(*add, '--text', 'Выбран C по результатам нового теста.')
        self.assertEqual(len(self.cli('memory-list', '--project', 'demo')), 3)

    def test_memory_finish_and_manual_work_with_same_title(self):
        run = self.run_ready('--agent-review-policy', 'manual')['id']
        title = 'Interop: выполненная работа'
        self.cli('memory-add', '--project', 'demo', '--run', run, '--kind', 'work',
                 '--title', title, '--text', 'Самостоятельный отчёт')
        report = self.root / 'report.md'
        report.write_text('## Состояние результата\n\nПроверено')
        self.cli('finish', '--run', run, '--report', str(report))
        rows = self.cli('memory-list', '--project', 'demo', '--limit', '10')['items']
        self.assertEqual(len(rows), 2)
        by_origin = {r['origin']: r for r in rows}
        self.assertNotIn('version_count', by_origin['memory-add'])
        self.assertEqual(by_origin['finish']['submission'], 1)
        self.assertEqual(by_origin['finish']['version_count'], 1)

    def test_mutable_review_request_matches_cli_and_warm_mcp(self):
        run = self.run_ready('--agent-review-policy', 'manual')
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nSaved result')
        self.cli('finish', '--run', run['id'], '--report', str(report))
        directory = self.state / 'runs' / run['id']
        before = (directory / 'state.json').read_bytes()
        client = Client(Path(BINARY).resolve(), self.args, self.env)
        self.addCleanup(client.close)
        bad = str(directory / 'git-completion.json')
        native = subprocess.run(self.argv('review-request', '--run', run['id'], '--artifact', bad),
                                env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(native.returncode, 1)
        response, failed = client.call('review-request', {'run': run['id'], 'artifact': [bad]})
        self.assertTrue(failed, response)
        self.assertEqual(response['error'], json.loads(native.stdout)['error'])
        self.assertEqual((directory / 'state.json').read_bytes(), before)
        self.assertFalse((directory / 'agent-review.json').exists())
        frozen = self.root / 'git-completion.json'; frozen.write_text('Frozen evidence')
        attempt, failed = client.call('review-request', {'run': run['id'], 'artifact': [str(frozen)]})
        self.assertFalse(failed, attempt)
        self.assertEqual(self.cli('review-request', '--run', run['id'])['id'], attempt['id'])
        entry, failed = client.call('review-read', {'run': run['id'], 'id': attempt['id']})
        self.assertFalse(failed, entry)
        self.assertEqual(entry['version'], attempt['version'])

    def test_mutable_auto_finish_via_mcp_preserves_result(self):
        run = self.run_ready('--agent-review-policy', 'auto')
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nSaved result')
        directory = self.state / 'runs' / run['id']
        client = Client(Path(BINARY).resolve(), self.args, self.env)
        self.addCleanup(client.close)
        response, failed = client.call('finish', {'run': run['id'], 'report': str(report),
                                                'artifact': [str(directory)]})
        self.assertTrue(failed, response)
        self.assertIn(str(directory / 'state.json'), response['error'])
        self.assertEqual(self.cli('run', run['id'])['status'], 'running')
        self.assertEqual((directory / 'result.md').read_text(), '## Состояние результата\n\nSaved result')
        self.assertFalse((directory / 'agent-review.json').exists())

    def test_halfway_snapshot_can_cross_cli_and_mcp(self):
        run = self.run_ready()
        project_file = self.state / 'projects/demo.json'
        project = json.loads(project_file.read_text())
        project['future_ratio'] = [1461205785224690.2, -1250201187231379.2, 11949781134863.562]
        project_file.write_text(json.dumps(project))
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nChecked')
        self.cli('finish', '--run', run['id'], '--report', str(report))
        attempt = self.cli('review-request', '--run', run['id'])
        self.cli('review-read', '--run', run['id'], '--id', attempt['id'], '--section', 'manifest')
        client = Client(Path(BINARY).resolve(), self.args, self.env)
        self.addCleanup(client.close)
        frozen, failed = client.call('review-read', {'run': run['id'], 'id': attempt['id'], 'section': 'manifest'})
        self.assertFalse(failed, frozen)
        self.assertEqual(frozen['version'], attempt['version'])
        project['future_ratio'].append(1465010394193143.2)
        project_file.write_text(json.dumps(project))
        native = self.cli('review-request', '--run', run['id'])
        self.assertNotEqual(native['version'], attempt['version'])
        self.cli('review-read', '--run', run['id'], '--id', native['id'], '--section', 'manifest')
        claim, failed = client.call('review-claim', {'run': run['id'], 'id': native['id'], 'actor': 'interop'})
        self.assertFalse(failed, claim)

    def test_relative_colon_links_survive_finish_and_memory(self):
        run = self.run_ready()
        report = self.root / 'reports/report.md'; report.parent.mkdir()
        target = report.parent / 'attachments/result:2026.txt'
        target.parent.mkdir(); target.write_text('evidence')
        report.write_text('## Состояние результата\n\n[данные](attachments/result:2026.txt?download=1#part)\n[reference]: <attachments/result:2026.txt>\n[web](https://example.test/a:b) [mail](mailto:person@example.test)\n`[code](attachments/result:2026.txt)`\n')
        native = self.cli('memory-add', '--project', 'demo', '--title', 'Links', '--file', str(report))
        link = Path(native['file']).read_text().split('](')[1].split(')')[0]
        self.assertEqual((Path(native['file']).parent / unquote(urlsplit(link).path)).resolve(), target)
        client = Client(Path(BINARY).resolve(), self.args, self.env)
        self.addCleanup(client.close)
        saved, failed = client.call('memory-add', {'project': 'demo', 'title': 'Links', 'file': str(report)})
        self.assertFalse(failed, saved)
        self.assertEqual(Path(saved['file']).read_text(), Path(native['file']).read_text())
        self.cli('finish', '--run', run['id'], '--report', str(report))
        result = self.state / 'runs' / run['id'] / 'result.md'
        link = result.read_text().split('](')[1].split(')')[0]
        self.assertEqual((result.parent / unquote(urlsplit(link).path)).resolve(), target)
        self.assertTrue((result.parent / unquote(urlsplit(link).path)).exists())

    def test_canonical_float_corpus_matches_python(self):
        run = self.run_ready()
        rng = random.Random(20261027)
        values = [0.0, -0.0, 1461205785224690.2, -1250201187231379.2, 11949781134863.562]
        for _ in range(10000):
            value = struct.unpack('>d', rng.getrandbits(64).to_bytes(8, 'big'))[0]
            if math.isfinite(value):
                values.append(value)
        for exponent in range(-1074, 1024):
            value = math.ldexp(1.0, exponent)
            for neighbor in (math.nextafter(value, 0.0), value, math.nextafter(value, math.inf)):
                if math.isfinite(neighbor):
                    values.extend((neighbor, -neighbor))
        for exponent in range(-323, 309):
            value = float('1e' + str(exponent))
            for neighbor in (math.nextafter(value, 0.0), value, math.nextafter(value, math.inf)):
                if math.isfinite(neighbor):
                    values.extend((neighbor, -neighbor))
        project_file = self.state / 'projects/demo.json'
        project = json.loads(project_file.read_text()); project['future_floats'] = values
        project_file.write_text(json.dumps(project))
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nChecked')
        self.cli('finish', '--run', run['id'], '--report', str(report))
        attempt = self.cli('review-request', '--run', run['id'])
        snapshot = json.loads(Path(attempt['snapshot']).read_text())
        expected = hashlib.sha256(json.dumps(snapshot['manifest'], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        self.assertEqual(attempt['version'], expected)
        self.cli('review-read', '--run', run['id'], '--id', attempt['id'])

    def test_integer_negative_zero_snapshot_can_cross_cli_and_mcp(self):
        run = self.run_ready()
        project_file = self.state / 'projects/demo.json'
        text = project_file.read_text().rstrip()
        project_file.write_text(text[:-1] + ', "future_integer_zero": -0, "future_float_zero": -0.0}')
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nChecked')
        self.cli('finish', '--run', run['id'], '--report', str(report))
        client = Client(Path(BINARY).resolve(), self.args, self.env)
        self.addCleanup(client.close)
        attempt, failed = client.call('review-request', {'run': run['id']})
        self.assertFalse(failed, attempt)
        frozen = json.loads(Path(attempt['snapshot']).read_text())
        self.assertEqual(frozen['manifest']['project']['future_integer_zero'], 0)
        self.assertEqual(math.copysign(1.0, frozen['manifest']['project']['future_float_zero']), -1.0)
        expected = hashlib.sha256(json.dumps(frozen['manifest'], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        self.assertEqual(attempt['version'], expected)
        self.cli('review-read', '--run', run['id'], '--id', attempt['id'], '--section', 'manifest')
        saved, failed = client.call('review-read', {'run': run['id'], 'id': attempt['id'], 'section': 'manifest'})
        self.assertFalse(failed, saved)
        self.assertEqual(saved['version'], expected)

    def test_python_nonfinite_snapshots_cross_cli_and_strict_mcp(self):
        self.env['CONTROL_WORKFLOW_PROGRAM'] = str(SOURCE)
        run = self.run_ready()
        project_file = self.state / 'projects/demo.json'
        text = project_file.read_text().rstrip()
        project_file.write_text(text[:-1] + ', "future_values": [1e309,-1e309,NaN,Infinity,-Infinity],'
                                ' "future_string": "Infinity", "a/~": {"value": NaN},'
                                ' "future_integer": 123456789012345678901234567890}')
        self.cli('project-set', 'demo', '--description', 'Preserved')
        current = self.cli('show', 'projects', 'demo')
        self.assertTrue(math.isnan(current['future_values'][2]))
        self.assertEqual(current['future_integer'], 123456789012345678901234567890)
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nChecked')
        self.cli('finish', '--run', run['id'], '--report', str(report))
        attempt = self.cli('review-request', '--run', run['id'])
        self.cli('review-read', '--run', run['id'], '--id', attempt['id'], '--section', 'manifest')
        client = Client(Path(BINARY).resolve(), self.args, self.env)
        self.addCleanup(client.close)
        response = client.request('tools/call', {'name': 'review-read', 'arguments':
                                  {'run': run['id'], 'id': attempt['id'], 'section': 'manifest'}})['result']
        self.assertFalse(response.get('isError'), response)
        data = response['structuredContent']['result']
        tags = response['structuredContent']['nonFiniteNumbers']
        labels = ['Infinity', '-Infinity', 'NaN', 'Infinity', '-Infinity']
        self.assertEqual(data['manifest']['project']['future_values'], labels)
        for index, label in enumerate(labels):
            self.assertEqual(tags['/manifest/project/future_values/' + str(index)], label)
        self.assertEqual(tags['/manifest/project/a~1~0/value'], 'NaN')
        self.assertNotIn('/manifest/project/future_string', tags)
        self.assertEqual(data['manifest']['project']['future_integer'], 123456789012345678901234567890)
        raw = json.loads(response['content'][0]['text'])
        self.assertTrue(math.isnan(raw['manifest']['project']['future_values'][2]))
        claim, failed = client.call('review-claim', {'run': run['id'], 'id': attempt['id'], 'actor': 'interop'})
        self.assertFalse(failed, claim)
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=attempt['version'], status='passed', conclusion='Checked',
                                          findings=[], suggestions=[], evidence=['Interop'], limitations=[])))
        self.cli('review-conclude', '--run', run['id'], '--id', attempt['id'], '--actor', 'interop', '--result', str(verdict))
        project = json.loads(project_file.read_text()); project['future_revision'] = 1
        project_file.write_text(json.dumps(project))
        native, failed = client.call('review-request', {'run': run['id']})
        self.assertFalse(failed, native)
        self.cli('review-read', '--run', run['id'], '--id', native['id'])
