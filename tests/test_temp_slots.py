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
