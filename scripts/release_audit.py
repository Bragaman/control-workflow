#!/usr/bin/env python3
"""Положительный список, хеши, локальные ссылки и признаки личных данных."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote, urlsplit

DOCS = ('worker', 'worker-operations', 'worker-result', 'planning', 'control-entry', 'git-policy', 'recovery', 'runtime-layout',
        'agent-review', 'install', 'architecture', 'compatibility', 'questions', 'task-profile',
        'model-policy', 'schedules')
SKILLS = ('list', 'project', 'task', 'start', 'review', 'complete', 'git-publish', 'memory', 'sync', 'update')
ALLOWLIST = ({'README.md', 'README.ru.md', 'CHANGELOG.md', 'AGENTS.md', 'CLAUDE.md', 'LICENSE', '.gitignore',
              'config/defaults.json', 'config/model-policy.json',
              'pyproject.toml', 'requirements-dev.txt', 'scripts/check.sh', 'scripts/check_release.py', 'scripts/install.sh',
              'examples/config-codex.json', 'examples/config-claude.json',
              'examples/project.json', 'examples/task.md', 'scripts/release_audit.py',
              'skills/control-sync/references/checks.md'} |
             {'docs/' + name + '.md' for name in DOCS} |
             {'skills/control-' + name + '/SKILL.md' for name in SKILLS} |
             {'tests/test_' + name + '.py' for name in ('control', 'runtime', 'public')})
NATIVE_FILES = {'build.rs', 'Cargo.toml', 'Cargo.lock', 'rust-toolchain.toml',
                '.github/workflows/rust.yml', 'docs/rust.md', 'tests/native.rs',
                'tests/test_mcp.py', 'tests/test_interop.py',
                'tests/test_model_policy.py', 'tests/test_hc.py', 'tests/test_freehand.py', 'tests/test_build_version.py', 'tests/mcp_client.py'} | {
    'src/' + name for name in ('args.rs', 'casefold.rs', 'commands.json', 'completion_notice.rs', 'config.rs', 'core.rs',
                               'external.rs', 'freehand.rs', 'git.rs', 'hc.rs', 'lib.rs', 'lifecycle.rs',
                               'main.rs', 'mcp.rs', 'memory.rs', 'policy.rs', 'resources.rs', 'review.rs', 'restore.rs',
                               'run_temp.rs', 'run_temp/inspector.rs', 'schedule.rs', 'shipping.rs', 'store.rs')}
PUBLIC_DOCS = {'docs/guide/' + name for name in (
    'installation.md', 'first-task.md', 'workflow.md', 'settings.md', 'reference.md',
    'assets/control.svg', 'assets/roles.svg', 'assets/lifecycle.svg', 'assets/storage.svg', 'assets/style.css')}
ALLOWLIST |= {'scripts/agent-retro.py', 'tests/test_retro.py', 'src/review/changes.rs',
              'src/review/preflight.rs', 'src/review/storage.rs', 'tests/test_review_inputs.py'}
ALLOWLIST |= {'tests/test_task_handoff.py', 'src/run_temp/macos.rs', 'tests/test_temp_slots.py'}
ALLOWLIST |= {'.agents/skills/control-release/SKILL.md', 'scripts/release.py', 'tests/test_release.py'}
# Only reviewed frames may enter the package and Git history, even with --write-manifest.
DEMO_HASHES = {
    'docs/guide/assets/workflow.gif': {
        '328adfd3cf8ad380e86f068ce610fe56beb3747948eaecdaa34fa120362b9a1c',
        'dffced5cdcf7e9e6df71bee121bc76734b898176a209e7ce9db5da348a573ddb',
    },
    'docs/guide/assets/workflow.ru.gif': {
        '19c1c95ced0b61592451c05fd8fb89787dd41f2dcb124b3cdf969922eb291347',
        'deb04f445c196333390f635172e408ce030ac9f193cedf7c1a5b58ad8b72766b',
    },
}
ALLOWLIST |= PUBLIC_DOCS | DEMO_HASHES.keys()
ALLOWLIST |= NATIVE_FILES
ALLOWLIST |= {'mkdocs.yml', 'requirements-docs.txt', 'scripts/prepare_docs.py',
              '.github/workflows/docs.yml'}
# Retired Python runtime and license placeholder are allowed in Git history.
HISTORY_ALLOWLIST = ALLOWLIST | {
    'LICENSE.pending', '.github/workflows/check.yml', 'tests/test_native.py',
    'scripts/control.py', 'scripts/completion_git.py', 'scripts/install_skills.py',
    'scripts/artifact_links.py', 'scripts/herdr_codex.py', 'scripts/runtime_config.py',
    'scripts/platform_support.py', 'scripts/agent_adapters.py', 'scripts/herdr_claude.py',
    'scripts/install.py', 'scripts/doctor.py', 'scripts/agent_review.py',
}
PRIVATE = re.compile(r'/home/(?:dm|[a-z][a-z0-9_-]*)/|run-[a-f0-9]{12}|'
                     r'-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----|'
                     r'\bAKIA[A-Z0-9]{16}\b|\bsk-[A-Za-z0-9_-]{24,}')


def inspect(name, data):
    if name in DEMO_HASHES and hashlib.sha256(data).hexdigest() not in DEMO_HASHES[name]:
        raise ValueError('Непроверенная анимация: ' + name)
    if PRIVATE.search(data.decode('latin-1' if name in DEMO_HASHES else 'utf-8')):
        raise ValueError('Признак личных данных/секрета: ' + name)


def check_links(root, name):
    if not name.endswith('.md'):
        return
    text = (root / name).read_text()
    text = re.sub(r'```[^\n]*\n.*?```', '', text, flags=re.S)
    text = re.sub(r'`[^`\n]*`', '', text)
    for raw in re.findall(r'\]\((<[^>]+>|[^\s)]+)', text):
        target = unquote(urlsplit(raw.strip('<>')).path)
        if not target or urlsplit(raw.strip('<>')).scheme:
            continue
        destination = (root / name).parent / target
        if not destination.resolve().is_relative_to(root.resolve()) or not destination.exists():
            raise ValueError('Неверная локальная ссылка: ' + name + ' -> ' + raw)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--write-manifest', action='store_true')
    a = p.parse_args()
    root = Path(__file__).resolve().parents[1]
    actual = set()
    for directory, folders, names in os.walk(root, followlinks=False):
        relative = Path(directory).relative_to(root)
        folders[:] = [name for name in folders if name != '__pycache__'
                      and not (relative == Path('.') and name in ('.git', 'target'))]
        for name in [*folders, *names]:
            file = Path(directory) / name
            rel = str(file.relative_to(root))
            if file.is_symlink():
                raise ValueError('Symlink: ' + rel)
            if file.is_file() and rel != '.git':
                actual.add(rel)
    missing = ALLOWLIST - actual
    unexpected = actual - ALLOWLIST - {'distribution.json'}
    if missing or unexpected:
        raise ValueError('Отсутствуют: ' + ', '.join(sorted(missing)) + '; лишние: ' + ', '.join(sorted(unexpected)))
    files = {}
    for name in sorted(ALLOWLIST):
        data = (root / name).read_bytes()
        inspect(name, data)
        check_links(root, name)
        files[name] = hashlib.sha256(data).hexdigest()
    manifest = {'schema_version': 1, 'files': files}
    if a.write_manifest:
        (root / 'distribution.json').write_text(json.dumps(manifest, indent=2) + '\n')
    else:
        if json.loads((root / 'distribution.json').read_text()) != manifest:
            raise ValueError('Хеши distribution.json не совпадают')
    # Check every historical tree if Git is available; an installed copy has no Git metadata.
    git = subprocess.run(['git', '-C', str(root), 'rev-parse', '--show-toplevel'],
                         text=True, capture_output=True)
    commits = []
    if git.returncode == 0 and Path(git.stdout.strip()).resolve() == root:
        commits = subprocess.check_output(['git', '-C', str(root), 'rev-list', '--all'], text=True).splitlines()
        for commit in commits:
            names = subprocess.check_output(['git', '-C', str(root), 'ls-tree', '-r', '--name-only', commit], text=True).splitlines()
            if set(names) - HISTORY_ALLOWLIST - {'distribution.json'}:
                raise ValueError('Посторонние пути в истории ' + commit)
            for name in names:
                inspect(name, subprocess.check_output(['git', '-C', str(root), 'show', commit + ':' + name]))
    print(json.dumps({'files': len(files), 'skills': len(SKILLS), 'symlinks': 0,
                      'history_commits_checked': len(commits), 'privacy_pattern_matches': 0,
                      'local_links': 'passed', 'license': 'MIT'}, ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc))
