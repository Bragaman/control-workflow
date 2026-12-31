"""Portable worker/review slots and task-scoped cleanup on macOS and Linux."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import test_interop


class TempSlotTests(unittest.TestCase):
    setUp = test_interop.InteropTests.setUp
    argv = test_interop.InteropTests.argv
    cli = test_interop.InteropTests.cli
    run_ready = test_interop.InteropTests.run_ready
    start_one = test_interop.InteropTests.start_one
    run_temp = test_interop.InteropTests.run_temp

    def rejected(self, *args):
        p = subprocess.run(self.argv(*args), env=self.env, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def test_isolated_slots_and_only_owned_run_removed(self):
        run = self.run_ready('--agent-review-policy', 'manual')
        worker = Path(self.run_temp(run, 'import os; print(os.environ["TMPDIR"])'))
        review = Path(self.run_temp(run, 'import os; print(os.environ["TMPDIR"])', slot='review'))
        base = self.state / 'workflow-temp' / run['id']
        self.assertEqual(worker, base / 'scratch/worker')
        self.assertEqual(review, base / 'scratch/review')
        self.assertTrue((base / 'cache/review/cargo').is_dir())
        other = base.parent / 'unrelated'
        other.mkdir()
        (other / 'keep').write_text('external')
        (worker / 'link').symlink_to(other, target_is_directory=True)
        self.rejected('temp-exec', '--run', run['id'], '--slot', '../bad', '--', 'true')
        report = self.root / 'report.md'
        report.write_text('## Состояние результата\n\nVerified')
        self.cli('finish', '--run', run['id'], '--report', str(report))
        result = self.cli('complete', 'one')
        self.assertEqual(result['temporary_cleanup']['status'], 'completed')
        self.assertFalse(base.exists())
        self.assertEqual((other / 'keep').read_text(), 'external')
        self.rejected('temp-exec', '--run', run['id'], '--', 'true')

    def test_substituted_directory_is_preserved(self):
        run = self.run_ready()
        self.run_temp(run, 'pass')
        base = self.state / 'workflow-temp' / run['id']
        base.rename(base.with_name('original'))
        base.mkdir(mode=0o700)
        (base / 'keep').write_text('unowned')
        result = self.rejected('complete', 'one', '--status', 'cancelled')
        self.assertEqual(result['temporary_cleanup']['status'], 'failed')
        problem = self.cli('show', 'tasks', 'one')['completion_problem']
        self.assertEqual(problem['stages']['temporary_cleanup'], 'failed')
        self.assertIn('temporary_cleanup', problem['error'])
        self.assertEqual((base / 'keep').read_text(), 'unowned')

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS refuses active leases instead of killing descendants')
    def test_retry_after_busy_lease_open_file_and_special_file(self):
        run = self.run_ready()
        scratch = Path(self.run_temp(run, 'import os; print(os.environ["TMPDIR"])'))
        lease = self.state / 'runs' / run['id'] / 'workflow-temp.lock'
        complete = ('complete', 'one', '--status', 'cancelled')
        with lease.open('r+') as handle:
            fcntl.flock(handle, fcntl.LOCK_SH)
            self.assertEqual(self.rejected(*complete)['temporary_cleanup']['status'], 'failed')
        data = scratch / 'data'
        with data.open('w') as stream:
            stream.write('in use')
            self.assertEqual(self.rejected(*complete)['temporary_cleanup']['status'], 'failed')
        os.mkfifo(scratch / 'special')
        self.assertEqual(self.rejected(*complete)['temporary_cleanup']['status'], 'failed')
        self.assertEqual(data.read_text(), 'in use')
        (scratch / 'special').unlink()
        self.assertEqual(self.cli(*complete)['temporary_cleanup']['status'], 'completed')
        self.assertFalse(scratch.exists())

    def test_scratch_command_and_archive_survive_interrupted_completion(self):
        run = self.run_ready('--agent-review-policy', 'manual')
        rid = run['id']
        directory = self.state / 'runs' / rid
        self.assertIn(f'temp-exec --run {rid}', (directory / 'assignment.md').read_text())
        cmd = self.argv('temp-exec', '--run', rid, '--slot', 'review', '--scratch', '--',
                        sys.executable, '-c', '''
import os, tempfile
from pathlib import Path
assert Path.cwd() == Path(tempfile.gettempdir())
for name in ("CARGO_TARGET_DIR", "CARGO_BUILD_BUILD_DIR", "PIP_CACHE_DIR", "npm_config_cache", "UV_CACHE_DIR"):
    cache = Path(os.environ[name])
    assert cache.parent.name == "review"
    (cache / "entry").write_text("cached")
Path("checkout").mkdir()
Path("checkout/test").write_text("temporary")
''')
        subprocess.run(cmd, check=True, env=self.env, cwd=directory, timeout=10)
        self.assertFalse((directory / 'checkout').exists())
        base = self.state / 'workflow-temp' / rid
        scratch = base / 'scratch/review'
        report = directory / 'report.md'
        report.write_text('## Состояние результата\n\nVerified')
        submit = ('finish', '--run', rid, '--report', str(report))
        self.rejected(*submit, '--check-only', '--artifact', str(scratch / 'checkout'))
        self.cli(*submit)
        attempt = self.cli('review-request', '--run', rid)
        self.assertIn(f"--slot {attempt['id']} --scratch", Path(attempt['packet']).read_text())
        self.assertTrue((scratch / 'checkout/test').is_file())
        self.env['FAKE_CLOSE_FAIL'] = '1'
        self.rejected('complete', 'one', '--status', 'cancelled')
        self.assertTrue(base.exists())
        del self.env['FAKE_CLOSE_FAIL']
        result = self.cli('complete', 'one', '--status', 'cancelled')
        self.assertEqual(result['temporary_cleanup']['status'], 'completed')
        self.assertFalse(base.exists())
        self.assertTrue(report.is_file())
        self.assertEqual(self.cli('review-read', '--run', rid)['version'], attempt['version'])
