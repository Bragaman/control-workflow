"""Release safety checks with local fixtures only. No real tags or network."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

if sys.version_info < (3, 11):
    raise unittest.SkipTest('Release tools require Python 3.11+ with tomllib')

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import release
from check_release import check_version


class ReleaseTests(unittest.TestCase):
    def test_asset_set_and_checksums(self):
        names = release.archives('v1.2.3')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lines = []
            for name in names:
                file = root / name
                file.write_bytes(name.encode())
                lines.append(hashlib.sha256(file.read_bytes()).hexdigest() + '  ' + name)
            sums = root / 'SHA256SUMS'
            sums.write_text('\n'.join(lines))
            release.check_assets(root, names)
            for bad in (lines[1:], lines + lines[:1], lines[:-1] + ['bad']):
                sums.write_text('\n'.join(bad))
                with self.assertRaises(ValueError):
                    release.check_assets(root, names)
            sums.write_text('\n'.join(lines))
            file.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                release.check_assets(root, names)
            file.unlink()
            with self.assertRaises(ValueError):
                release.check_assets(root, names)

    def test_dirty_and_version_mismatch(self):
        with patch.object(release, 'output', return_value='?? new'):
            with self.assertRaises(ValueError):
                release.head()
        with self.assertRaises(ValueError):
            check_version('v999.0.0')
        with self.assertRaises(ValueError):
            check_version('latest')

    def test_publish_refuses_conflicts_and_stops_after_push_failure(self):
        sha, tag = 'a' * 40, 'v1.2.3'
        remote = 'https://github.com/' + release.REPO
        main = sha + '\trefs/heads/main'
        for replies in ([tag], ['', main + '\nremote-tag'], ['', main, tag]):
            with patch.object(release, 'output', side_effect=['main', remote, *replies]) as run:
                with self.assertRaises(ValueError):
                    release.publish(tag, sha)
                self.assertFalse(any(c.args[:3] == ('git', 'tag', '-a') for c in run.call_args_list))
        failure = subprocess.CalledProcessError(1, ['git', 'push'])
        with patch.object(release, 'output', side_effect=['main', remote, '', main, '', '', failure]) as run:
            with self.assertRaisesRegex(ValueError, 'push'):
                release.publish(tag, sha)
            self.assertEqual(run.call_args_list[-2].args[:4], ('git', 'tag', '-a', tag))
            self.assertEqual(run.call_args_list[-1].args[:2], ('git', 'push'))

    def test_check_does_not_publish(self):
        with patch.object(release, 'head', return_value='sha'), patch.object(release, 'prepare') as prepare, \
                patch.object(release, 'output', return_value='') as git, \
                patch.object(release, 'publish') as publish, patch.object(sys, 'argv', ['release.py', 'check']):
            release.main()
            prepare.assert_called_once_with(check_version(), 'sha')
            git.return_value = check_version()
            with self.assertRaisesRegex(ValueError, 'Локальный тег'):
                release.main()
            prepare.assert_called_once()
            publish.assert_not_called()
