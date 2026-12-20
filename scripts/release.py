"""Local release checks, explicit tag publication and read-only GitHub verification."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from check_release import check_version

ROOT = Path(__file__).resolve().parents[1]
REPO = 'Bragaman/control-workflow'


def output(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.PIPE).strip()


def head():
    if output('git', 'status', '--porcelain', '--untracked-files=normal'):
        raise ValueError('Есть незакоммиченные изменения')
    return output('git', 'rev-parse', 'HEAD')


def archives(tag):
    workflow = Path('.github/workflows/rust.yml').read_text()
    platforms = re.findall(r'^\s+platform: ([\w-]+)$', workflow, re.M)
    if not platforms or len(set(platforms)) != len(platforms) or (
            'for platform in ' + ' '.join(platforms) + '; do' not in workflow):
        raise ValueError('Сверьте матрицу платформ и публикацию в rust.yml')
    return sorted(f'control-workflow-{tag}-{p}.tar.gz' for p in platforms)


def check_assets(directory, names):
    if sorted(p.name for p in directory.iterdir()) != sorted([*names, 'SHA256SUMS']):
        raise ValueError('Неверный комплект файлов выпуска')
    expected = [hashlib.sha256((directory / name).read_bytes()).hexdigest() + '  ' + name
                for name in names]
    if sorted((directory / 'SHA256SUMS').read_text().splitlines()) != sorted(expected):
        raise ValueError('SHA256SUMS не совпадает с архивами')


def prepare(tag, sha):
    binary = Path(os.environ.get('CARGO_TARGET_DIR', 'target')) / 'release/control-workflow'
    with tempfile.NamedTemporaryFile(prefix='workflow-release-', suffix='.log', delete=False) as log:
        print(f'{tag} {sha} | scripts/check.sh + package + check_release.py | {log.name}', flush=True)
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / 'package'
            for command in (['sh', 'scripts/check.sh'], [binary, 'package', '--prefix', package],
                            [sys.executable, 'scripts/check_release.py', '--package', package]):
                subprocess.run(command, check=True, stdout=log, stderr=subprocess.STDOUT)
            manifest = json.loads((package / 'distribution-rust.json').read_text())
            if (manifest['version'] != tag[1:] or manifest['build']['commit'] != sha
                    or manifest['build']['dirty'] is not False):
                raise ValueError('Сборка не соответствует версии или чистому HEAD')
    if head() != sha:
        raise ValueError('HEAD изменился во время проверки')


def publish(tag, sha):
    if output('git', 'branch', '--show-current') != 'main':
        raise ValueError('Для публикации нужен main')
    remote = output('git', 'remote', 'get-url', '--push', '--all', 'origin')
    if remote.removesuffix('.git') not in (f'https://github.com/{REPO}', f'git@github.com:{REPO}'):
        raise ValueError('Проверьте адрес отправки origin')
    ref = f'refs/tags/{tag}'
    if output('git', 'tag', '--list', tag):
        raise ValueError('Локальный тег уже есть. Сверьте origin и Actions')
    if output('git', 'ls-remote', '--refs', remote, 'refs/heads/main', ref) != f'{sha}\trefs/heads/main':
        raise ValueError('Удалённый main отличается или тег уже существует')
    existing = output('gh', 'api', '--paginate', f'repos/{REPO}/releases?per_page=100', '--jq', '.[].tag_name')
    if tag in existing.splitlines():
        raise ValueError('Выпуск или черновик уже существует')
    output('git', 'tag', '-a', tag, sha, '-m', f'Release {tag}')
    try:
        output('git', 'push', '--no-follow-tags', 'origin', f'{ref}:{ref}')
    except subprocess.CalledProcessError:
        raise ValueError('Локальный тег создан, push не подтверждён. Сверьте origin, Actions и черновики')
    print('Тег отправлен. Проверьте native-rust, затем выполните verify')


def verify(tag, sha, names):
    api = f'repos/{REPO}'
    if output('gh', 'api', f'{api}/commits/{tag}', '--jq', '.sha') != sha:
        raise ValueError('Удалённый тег не соответствует HEAD')
    release = json.loads(output('gh', 'api', f'{api}/releases/tags/{tag}'))
    rc = '-rc.' in tag
    if release['draft'] or release['tag_name'] != tag or release['prerelease'] != rc:
        raise ValueError('Проверьте состояние выпуска и черновики')
    if (output('gh', 'api', f'{api}/releases/latest', '--jq', '.tag_name') == tag) == rc:
        raise ValueError('Неверная отметка latest')
    with tempfile.TemporaryDirectory() as tmp:
        output('gh', 'release', 'download', tag, '--repo', REPO, '--dir', tmp)
        check_assets(Path(tmp), names)
    print(release['html_url'], 'prerelease' if rc else 'latest', 'SHA256SUMS OK')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    modes.add_parser('check').add_argument('tag', nargs='?')
    for mode in ('publish', 'verify'):
        command = modes.add_parser(mode)
        command.add_argument('tag')
        command.add_argument('sha')
    args = parser.parse_args()
    os.chdir(ROOT)
    sha = head()
    tag = check_version(args.tag)
    if args.mode != 'check' and args.sha != sha:
        raise ValueError('Указанный SHA не совпадает с HEAD')
    names = archives(tag)
    print(tag, sha, *names, 'SHA256SUMS', flush=True)
    if args.mode == 'verify':
        verify(tag, sha, names)
        return
    if output('git', 'tag', '--list', tag):
        raise ValueError(f'Локальный тег {tag} уже есть. Сверьте origin и Actions')
    prepare(tag, sha)
    if args.mode == 'publish':
        publish(tag, sha)
    else:
        print('Локальные проверки пройдены, публикация не запускалась')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f'Отказ: {error}')
