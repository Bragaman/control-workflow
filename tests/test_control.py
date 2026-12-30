import json
import hashlib
import os
import shlex
import socket
import sys
from pathlib import Path
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
BINARY = Path(os.environ.get("CONTROL_WORKFLOW_BIN", ROOT / "target/debug/control-workflow")).resolve()
FAKE_HERDR = '''#!/usr/bin/env python3
import json, os, subprocess, sys, time
from pathlib import Path
a = sys.argv[1:]
layout_id = os.environ.get('FAKE_WORKSPACE_ID', 'w7')
layout_suffix = '' if layout_id == 'w7' else '-' + layout_id
closed = Path(os.environ['FAKE_LOG'] + '.closed' + layout_suffix)
workspace_closed = Path(os.environ['FAKE_LOG'] + '.workspace-closed' + layout_suffix)
def layout_ids(value):
    if isinstance(value, dict):
        return {k: layout_ids(v) for k, v in value.items()}
    if isinstance(value, list):
        return [layout_ids(v) for v in value]
    if isinstance(value, str) and (value == 'w7' or value.startswith('w7:')):
        return layout_id + value[2:]
    return value
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(a) + "\\n")
if a[:1] == ["--session"]:
    if a[1] == "unavailable":
        print("server unavailable", file=sys.stderr)
        sys.exit(1)
    a = a[2:]
if a[:3] == ["session", "list", "--json"]:
    print(json.dumps({"sessions": [{"name": "default", "socket_path": os.environ["FAKE_LOG"] + ".sock" + os.environ.get("FAKE_SOCKET_SUFFIX", "")}, {"name": "other", "socket_path": os.environ["FAKE_LOG"] + ".other.sock"}, {"name": "unavailable", "socket_path": os.environ["FAKE_LOG"] + ".unavailable.sock"}]}))
    sys.exit(0)
if os.environ.get("FAKE_UNAVAILABLE"):
    print("server unavailable", file=sys.stderr)
    sys.exit(1)
if a[:2] == ["workspace", "create"]:
    if os.environ.get("FAKE_CREATE_FAIL"):
        Path(os.environ["FAKE_LOG"] + ".created").touch()
        print(json.dumps({"error": {"code": "timeout"}}), file=sys.stderr)
        sys.exit(1)
    Path(os.environ["FAKE_LOG"] + ".repository").write_text(a[a.index("--cwd") + 1])
    r = {"workspace": {"workspace_id": "w7"}, "tab": {"tab_id": "w7:t1"}, "root_pane": {"pane_id": "w7:p1", "terminal_id": "term_original"}}
    if os.environ.get("FAKE_PARENT_WORKSPACE"):
        r['workspace']['workspace_id'] = os.environ['FAKE_PARENT_WORKSPACE']
elif a[:2] == ["workspace", "list"]:
    r = {"workspaces": []}
elif a[:2] == ["worktree", "open"]:
    if os.environ.get("FAKE_WORKTREE_FAIL"):
        Path(os.environ["FAKE_LOG"] + ".worktree").write_text(a[a.index("--path") + 1])
        print(json.dumps({"error": {"code": "timeout"}}), file=sys.stderr)
        sys.exit(1)
    path = a[a.index("--path") + 1]
    r = {"already_open": False, "worktree": {"path": path},
         "workspace": {"workspace_id": "w7", "worktree": {"checkout_path": path}},
         "tab": {"tab_id": "w7:t1"}, "root_pane": {"pane_id": "w7:p1", "terminal_id": "term_original"}}
elif a[:2] == ["worktree", "list"]:
    if "--workspace" in a and a[a.index("--workspace") + 1] == "wJ":
        print(json.dumps({"error": {"code": os.environ.get("FAKE_PARENT_ERROR", "workspace_not_found"), "message": "workspace wJ not found"}, "id": "cli:worktree:list"}), file=sys.stderr)
        sys.exit(1)
    repo = Path(os.environ["FAKE_LOG"] + ".repository").read_text()
    worktrees = []
    if os.environ.get("FAKE_NO_LAYOUT"):
        worktrees.append({"path": Path(os.environ["FAKE_LOG"] + ".worktree").read_text(), "open_workspace_id": None})
    elif not Path(os.environ["FAKE_LOG"] + ".worktree").exists():
        listing = subprocess.check_output(["git", "-C", repo, "worktree", "list", "--porcelain"], text=True)
        worktrees.extend({"path": line[9:], "open_workspace_id": None} for line in listing.splitlines() if line.startswith("worktree "))
    r = {"source": {"repo_root": repo}, "worktrees": worktrees}
elif a[:2] == ["workspace", "get"]:
    if workspace_closed.exists():
        print(json.dumps({"error": {"code": "workspace_not_found"}}), file=sys.stderr)
        sys.exit(1)
    if os.environ.get("FAKE_GET_ERROR"):
        print(json.dumps({"error": {"code": os.environ["FAKE_GET_ERROR"]}}), file=sys.stderr)
        sys.exit(1)
    if os.environ.get("FAKE_BAD_PROTOCOL"):
        print("{bad json")
        sys.exit(0)
    if os.environ.get("FAKE_DISAPPEAR"):
        counter = Path(os.environ["FAKE_LOG"] + ".get-count")
        count = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(count))
    else:
        count = 0
    if a[2] == "stale" or count > 1:
        print(json.dumps({"error": {"code": "workspace_not_found"}}), file=sys.stderr)
        sys.exit(1)
    r = {"workspace": {"workspace_id": a[2]}}
    assignment = Path(os.environ["FAKE_LOG"] + ".assignment")
    if assignment.exists():
        state = json.loads(Path(assignment.read_text()).with_name('state.json').read_text())
        if state.get('repository_workspace'):
            r['workspace']['worktree'] = {'checkout_path': state['repository_workspace']['path']}
    if os.environ.get('FAKE_WORKSPACE_PATH'):
        r['workspace']['worktree'] = {'checkout_path': os.environ['FAKE_WORKSPACE_PATH']}
elif a[:2] == ["tab", "create"]:
    if os.environ.get("FAKE_TAB_FAIL"):
        Path(os.environ["FAKE_LOG"] + ".created").touch()
        print(json.dumps({"error": {"code": "timeout"}}), file=sys.stderr)
        sys.exit(1)
    r = {"tab": {"tab_id": "w7:t2"}, "root_pane": {"pane_id": "w7:p2", "terminal_id": "term_tab"}}
elif a[:2] == ["tab", "get"]:
    if closed.exists():
        print(json.dumps({"error": {"code": "tab_not_found"}}), file=sys.stderr)
        sys.exit(1)
    r = {"tab": {"tab_id": a[2], "workspace_id": "w7"}}
elif a[:2] == ["pane", "list"]:
    r = {"panes": [{"pane_id": "w7:p1", "tab_id": "w7:t1", "terminal_id": "term_original", "agent": os.environ.get("FAKE_KIND", "codex")}]}
    if os.environ.get('FAKE_RECREATED_SHELL'):
        r['panes'][0].update(agent=None, terminal_id='term_recreated_user_shell')
    if os.environ.get("FAKE_OTHER_AGENT"):
        r["panes"].append({"pane_id": "w7:p3", "tab_id": "w7:t1", "agent": os.environ.get("FAKE_KIND", "codex")})
    if os.environ.get("FAKE_OTHER_SHELL"):
        r["panes"].append({"pane_id": "w7:p3", "tab_id": os.environ["FAKE_OTHER_SHELL"], "agent": None})
    if Path(os.environ['FAKE_LOG'] + '.review-created').exists() and not Path(os.environ['FAKE_LOG'] + '.review-closed').exists() and not os.environ.get('FAKE_REVIEW_MOVED'):
        r['panes'].append({'pane_id': 'w7:p4', 'tab_id': 'w7:t1', 'terminal_id': os.environ.get('FAKE_REVIEW_TERMINAL', 'term_review'), 'label': os.environ.get('FAKE_REVIEW_LABEL')})
    if os.environ.get('FAKE_REVIEW_MOVED') and '--workspace' not in a:
        r['panes'].append({'pane_id': 'w9:p4', 'tab_id': 'w9:t1', 'terminal_id': 'term_review'})
    if os.environ.get('FAKE_REVIEW_LAYOUT_CHANGE') and '--workspace' in a:
        counter = Path(os.environ['FAKE_LOG'] + '.review-list-count')
        count = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(count))
        if count > 1:
            change = os.environ['FAKE_REVIEW_LAYOUT_CHANGE']
            if change == 'disappear':
                Path(os.environ['FAKE_LOG'] + '.review-closed').touch()
                r['panes'] = [p for p in r['panes'] if p['pane_id'] != 'w7:p4']
            else:
                for p in r['panes']:
                    if p['pane_id'] == 'w7:p4':
                        p[change] = 'replacement'
elif a[:2] == ["workspace", "close"]:
    if os.environ.get("FAKE_WORKSPACE_CLOSE_FAIL"):
        if os.environ["FAKE_WORKSPACE_CLOSE_FAIL"] == "after":
            workspace_closed.touch()
            closed.touch()
        print("workspace close failed", file=sys.stderr)
        sys.exit(1)
    workspace_closed.touch()
    closed.touch()
    sys.exit(0)
elif a[:2] == ["tab", "close"]:
    time.sleep(float(os.environ.get("FAKE_CLOSE_DELAY", "0")))
    if os.environ.get("FAKE_CLOSE_FAIL"):
        print("close failed", file=sys.stderr)
        sys.exit(1)
    closed.touch()
    r = {}
elif a[:2] == ["pane", "get"]:
    if a[2] == "missing":
        print("pane not found", file=sys.stderr)
        sys.exit(1)
    r = {"pane": {"pane_id": a[2]}}
elif a[:2] == ["pane", "split"]:
    if os.environ.get('FAKE_REVIEW_SPLIT'):
        Path(os.environ['FAKE_LOG'] + '.review-created').touch()
        r = {'pane': {'pane_id': 'w7:p4', 'terminal_id': 'term_review'}}
    else:
        r = {"pane": {"pane_id": "w7:p3"}}
elif a[:2] == ['pane', 'close']:
    if os.environ.get('FAKE_REVIEW_CLOSE_FAIL'):
        if os.environ['FAKE_REVIEW_CLOSE_FAIL'] == 'after':
            Path(os.environ['FAKE_LOG'] + '.review-closed').touch()
        print('close failed', file=sys.stderr)
        sys.exit(1)
    Path(os.environ['FAKE_LOG'] + '.review-closed').touch()
    r = {}
elif a[:2] == ['agent', 'get'] and os.environ.get('FAKE_WORKER_SESSION'):
    r = {'agent': {'name': a[2], 'agent': 'codex', 'pane_id': 'w7:p1', 'tab_id': 'w7:t1',
                   'terminal_id': os.environ.get('FAKE_WORKER_TERMINAL', 'term_original'),
                   'agent_session': {'agent': 'codex', 'kind': 'id', 'source': 'herdr:codex',
                                     'value': os.environ['FAKE_WORKER_SESSION']}}}
elif a[:2] == ['agent', 'get'] and os.environ.get('FAKE_REVIEW_SPLIT'):
    if os.environ.get('FAKE_REVIEW_AGENT_ERROR'):
        print(json.dumps({'error': {'code': os.environ['FAKE_REVIEW_AGENT_ERROR']}}), file=sys.stderr)
        sys.exit(1)
    if os.environ.get('FAKE_REVIEW_AGENT_EMPTY'):
        print('agent_not_found' if os.environ['FAKE_REVIEW_AGENT_EMPTY'] == 'invalid-json' else json.dumps({'result': {'agent': None}}))
        sys.exit(0)
    r = {'agent': {'name': os.environ.get('FAKE_REVIEW_NAME', a[2]), 'pane_id': 'w7:p4', 'tab_id': 'w7:t1', 'terminal_id': os.environ.get('FAKE_REVIEW_TERMINAL', 'term_review'),
                   'agent_session': {'kind': 'id', 'value': os.environ.get('FAKE_REVIEW_SESSION', 'original')}}}
elif a[:2] == ["agent", "start"]:
    count = Path(os.environ["FAKE_LOG"] + ".process-count")
    startup = int(os.environ.get("FAKE_SHELL_STARTUP", "0"))
    if os.environ.get("FAKE_START_BUSY") or (startup and (not count.exists() or int(count.read_text()) <= startup)):
        print(json.dumps({"error": {"code": "agent_pane_busy", "message": "agent target pane w7:p1 is not an available shell"}}), file=sys.stderr)
        sys.exit(1)
    Path(os.environ["FAKE_LOG"] + ".assignment").write_text(a[-1].split("Прочитай задание ")[1].split(" и выполни")[0])
    if os.environ.get("FAKE_START_GATE"):
        gate = Path(os.environ["FAKE_START_GATE"])
        gate.with_suffix(".entered").touch()
        deadline = time.monotonic() + 6
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    time.sleep(float(os.environ.get("FAKE_DELAY", "0")))
    if os.environ.get("FAKE_MIN_TIMEOUT") and ("--timeout" not in a or int(a[a.index("--timeout") + 1]) < int(os.environ["FAKE_MIN_TIMEOUT"])):
        print('{"error":{"code":"timeout","message":"timed out waiting for agent startup"}}', file=sys.stderr)
        sys.exit(1)
    if os.environ.get("FAKE_FAIL"):
        print("agent_not_ready: процесс мог запуститься", file=sys.stderr)
        sys.exit(1)
    if os.environ.get("FAKE_START_BAD_JSON"):
        print("{bad json")
        sys.exit(0)
    r = {}
elif a[:2] == ["pane", "process-info"]:
    if a[a.index('--pane') + 1] == 'w7:p4' and os.environ.get('FAKE_REVIEW_SPLIT'):
        pid = int(os.environ['FAKE_REVIEW_PID'])
        group = 123 if os.environ.get('FAKE_REVIEW_FOREGROUND_CHANGED') else pid
        print(json.dumps({'result': {'process_info': {'pane_id': 'w7:p4', 'shell_pid': pid if os.environ.get('FAKE_REVIEW_SHELL') else 123,
              'foreground_process_group_id': group, 'foreground_processes': [{'pid': group}]}}}))
        sys.exit(0)
    time.sleep(float(os.environ.get("FAKE_PROCESS_DELAY", "0")))
    counter = Path(os.environ["FAKE_LOG"] + ".process-count")
    count = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(count))
    r = {"process_info": {"pane_id": a[a.index("--pane") + 1], "shell_pid": 123,
                          "foreground_process_group_id": 123,
                          "foreground_processes": [{"pid": 123, "name": "zsh"}]}}
    if count <= int(os.environ.get("FAKE_SHELL_STARTUP", "0")) or os.environ.get("FAKE_SHELL_BUSY"):
        r["process_info"]["foreground_process_group_id"] = 456
        r["process_info"]["foreground_processes"] = [{"pid": 456, "name": "sleep"}]
elif a[:2] == ["pane", "current"]:
    if os.environ.get("FAKE_PROBE_ERROR"):
        print('{"error":{"code":"timeout"}}', file=sys.stderr)
        sys.exit(1)
    if os.environ.get("FAKE_PANE_MISSING"):
        print(json.dumps({"error": {"code": "pane_not_found"}}), file=sys.stderr)
        sys.exit(1)
    r = {"pane": {"pane_id": a[a.index("--pane") + 1], "agent": os.environ.get("FAKE_KIND", "codex") if os.environ.get("FAKE_LIVE") else None}}
    if os.environ.get("FAKE_OMIT_AGENT") and not os.environ.get("FAKE_LIVE"):
        del r["pane"]["agent"]
    if os.environ.get("FAKE_CURRENT_BAD"):
        r = {"pane": {} if os.environ["FAKE_CURRENT_BAD"] == "empty" else {"pane_id": "another-pane"}}
elif a[:2] == ["pane", "read"]:
    if os.environ.get("FAKE_LATE_ASSIGNMENT"):
        counter = Path(os.environ["FAKE_LOG"] + ".read-count")
        count = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(count))
        if count == 1:
            print("agent UI is still starting")
            sys.exit(0)
    print(Path(os.environ["FAKE_LOG"] + ".assignment").read_text() if os.environ.get("FAKE_AUTO_ASSIGNMENT") else os.environ.get("FAKE_ASSIGNMENT", "unrelated terminal"))
    sys.exit(0)
else:
    r = {}
if os.environ.get('FAKE_LAYOUT_NO_TERMINAL') and 'root_pane' in r:
    r['root_pane'].pop('terminal_id', None)
print(json.dumps({"result": layout_ids(r)}))
'''


class ControlTests(unittest.TestCase):
    def assert_completion_target(self, run, expected):
        task = run['task']
        views = [next(t for t in self.cli('tasks', '--all') if t['id'] == task),
                 self.cli('show', 'tasks', task), self.cli('run', run['id']),
                 self.cli('run', run['id'], '--compact')]
        for surface, view in enumerate(views):
            with self.subTest(surface=surface, expected=expected):
                problem = view['completion_problem']
                self.assertEqual(problem['target_status'], expected)
                if expected:
                    self.assertIn('--status ' + expected, problem['next'])
                else:
                    self.assertIn('неизвестна', problem['next'])
                    self.assertNotIn('--status done', problem['next'])
                    self.assertNotIn('по сохранённому поручению', problem['next'])

    def test_completion_next_keeps_command_target_before_status_change(self):
        for phase in ('running', 'review'):
            key = 'before-' + phase
            self.create(key, '--agent-review-policy', 'manual')
            run = self.start(key)
            if phase == 'review':
                report = self.root / 'intent-report.md'
                report.write_text('## Состояние результата\nVerified')
                self.cli('finish', '--run', run['id'], '--report', str(report))
            # An older failed acceptance must not override this new cancellation.
            path = self.root / 'runs' / run['id'] / 'completion-request.json'
            path.write_text(json.dumps(dict(status='failed', token='old', target_status='done', error='Old failure')))
            self.env['FAKE_SOCKET_SUFFIX'] = '.changed'
            self.cli('complete', key, '--status', 'cancelled', ok=False)
            self.env.pop('FAKE_SOCKET_SUFFIX')
            self.assertEqual(self.cli('show', 'tasks', key)['status'], phase)
            self.assert_completion_target(run, 'cancelled')

    def test_completion_next_legacy_unknown_and_changed_intent(self):
        run = self.review()
        path = self.root / 'runs' / run['id'] / 'completion-request.json'
        # A changed request supersedes a previous notice, also for tokenless legacy data.
        for goal in ('cancelled', 'done', None, 'cancelled', None):
            request = dict(status='failed', error='Legacy failure')
            if goal is not None:
                request['target_status'] = goal
            path.write_text(json.dumps(request))
            self.assert_completion_target(run, goal)
        # Once cancellation is saved, the terminal status is sufficient for retry.
        self.env['FAKE_CLOSE_FAIL'] = '1'
        self.cli('complete', 'task1', '--status', 'cancelled', ok=False)
        self.assert_completion_target(run, 'cancelled')
        self.env.pop('FAKE_CLOSE_FAIL')
        self.cli('complete', 'task1', '--status', 'cancelled')
        self.assertEqual(self.cli('tasks'), [])

    def test_background_completion_keeps_cancellation_before_status_change(self):
        self.create('task1', '--agent-review-policy', 'manual')
        run = self.start()
        path = self.root / 'runs' / run['id'] / 'completion-request.json'
        request = dict(run=run['id'], task='task1', status='pending', token='background-intent',
                       target_status='cancelled', by='user', note='Cancel', commit_message=None)
        path.write_text(json.dumps(request))
        self.env['FAKE_SOCKET_SUFFIX'] = '.changed'
        self.cli('_complete-request', run['id'], request['token'], ok=False)
        self.env.pop('FAKE_SOCKET_SUFFIX')
        self.assertEqual(json.loads(path.read_text())['status'], 'failed')
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'running')
        self.assert_completion_target(run, 'cancelled')
        self.cli('complete', 'task1', '--status', 'cancelled')
        self.assertEqual(self.cli('tasks'), [])

    def test_finish_requires_state_section_before_any_submission_write(self):
        import fcntl
        self.create('task1', '--agent-review-policy', 'auto')
        run = self.start()
        # start() sees running before the launcher finishes saving the task timestamp.
        with (self.root / '.control.lock').open() as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
        directory = self.root / 'runs' / run['id']
        report = self.root / 'submission.md'
        def saved():
            paths = [directory / 'result.md', directory / 'state.json', directory / 'agent-review.json',
                     self.root / 'tasks/task1.json']
            paths += list((self.root / 'memory').rglob('*.md')) + list((self.root / 'memory').rglob('*.json'))
            return {str(p): p.read_bytes() if p.exists() else None for p in paths}
        invalid = ['', 'Result', '# Состояние результата\nDone',
                   'Intro\n## Состояние результата\nDone', '## Состояние результата',
                   '## Состояние результата\n \n', '## Состояние результата\n\n## Details\nDone',
                   '## Состояние результата\n\n### Details\nDone',
                   '## Состояние результата\n  \n # Details\nDone']
        for repeated in (False, True):
            if repeated:
                # Legacy saved report/snapshot remain readable. Invalid resubmission preserves them.
                (directory / 'result.md').write_text('Legacy result without the new section')
                self.assertNotIn('reported_at_submission', self.cli('run', run['id'])['result_summary'])
                for path in (directory / 'state.json', self.root / 'tasks/task1.json'):
                    state = json.loads(path.read_text())
                    state['status'] = 'running'
                    path.write_text(json.dumps(state))
            for text in invalid:
                with self.subTest(repeated=repeated, text=text):
                    before = saved()
                    report.write_text(text)
                    error = self.cli('finish', '--run', run['id'], '--report', str(report), ok=False)['error']
                    self.assertIn('## Состояние результата', error)
                    self.assertEqual(saved(), before)
            if not repeated:
                report.write_text(' \n## Состояние результата\r\n\r\nChecked\r\n\r\n## Details\r\nDone')
                out = self.cli('finish', '--run', run['id'], '--report', str(report))
                self.assertEqual(out['agent_review']['status'], 'pending')
                self.assertEqual(self.cli('run', run['id'])['result_summary']['reported_at_submission'], 'Checked')
                self.assertEqual(self.cli('run', run['id'])['result_revision'], 1)
        report.write_text('## Состояние результата\nCorrected')
        self.cli('finish', '--run', run['id'], '--report', str(report))
        self.assertEqual(self.cli('run', run['id'])['result_revision'], 2)

    def test_completion_problem_visible_after_done_and_resolves_without_duplicates(self):
        run = self.review()
        self.env['FAKE_CLOSE_FAIL'] = '1'
        out = self.cli('complete', 'task1', ok=False)
        self.assertEqual(out['status'], 'done')
        self.assertEqual(out['cleanup']['status'], 'failed')
        before_calls = self.calls()
        for _ in range(2):
            row = self.cli('tasks')[0]
            self.assertEqual(row['id'], 'task1')
            self.assertEqual(row['completion_problem']['stages']['cleanup'], 'failed')
            self.assertIn('complete task1', row['completion_problem']['next'])
            self.assertIn('completion_problem', self.cli('show', 'tasks', 'task1'))
            self.assertIn('completion_problem', self.cli('run', run['id'], '--compact'))
        self.assertEqual(self.calls(), before_calls)
        notices = [n for n in self.cli('notifications') if n.get('kind') == 'completion_failure']
        self.assertEqual(len(notices), 1)
        self.cli('notice-ack', notices[0]['id'])
        self.assertIn('completion_problem', self.cli('tasks')[0])
        self.env.pop('FAKE_CLOSE_FAIL')
        self.cli('complete', 'task1')
        self.assertEqual(self.cli('tasks'), [])
        self.assertNotIn('completion_problem', self.cli('show', 'tasks', 'task1'))
        self.assertFalse(any(n.get('kind') == 'completion_failure' for n in self.cli('notifications')))
        archived = json.loads((self.root / 'notifications' / (notices[0]['id'] + '.json')).read_text())
        self.assertFalse(archived['active'])
        self.assertTrue(archived['resolved_at'])

    def test_completion_notices_reconcile_legacy_failures_and_limit_scope(self):
        run = self.review()
        self.cli('complete', 'task1')
        directory = self.root / 'runs' / run['id']
        path = directory / 'state.json'
        original = json.loads(path.read_text())
        self.cli('project-create', 'other', '--name', 'Other')
        self.cli('task-create', 'foreign', '--project', 'other', '--title', 'Other', '--goal', 'Other',
                 '--acceptance', 'Other')
        foreign = self.root / 'tasks/foreign.json'
        before = foreign.read_bytes()
        archive = self.root / 'notifications/unrelated.json'
        archive.write_text(json.dumps({'title': 'Other type', 'run': 'unrelated'}))
        archive_before = archive.read_bytes()
        calls = self.calls()
        for stage in ('git_completion', 'worktree_cleanup', 'cleanup', 'temporary_cleanup'):
            state = {**original, stage: {'status': 'failed', 'error': 'synthetic ' + stage}}
            path.write_text(json.dumps(state))
            row = self.cli('tasks', '--project', 'lab')[0]
            self.assertIn(stage, row['completion_problem']['error'])
            self.assertEqual(row['status'], 'done')
            self.assertIn('completion_problem', self.cli('run', run['id']) )
            path.write_text(json.dumps({**state, 'adapter': 'freehand'}))
            self.assertIn('completion_problem', self.cli('run', run['id']))
            self.assertIn('completion_problem', self.cli('run', run['id'], '--compact'))
            self.cli('tasks', '--project', 'lab')
            self.assertEqual(len(list((self.root / 'notifications').glob('notice-completion-*.json'))), 1)
        self.assertEqual(self.calls(), calls)
        self.assertEqual(foreign.read_bytes(), before)
        self.assertEqual(archive.read_bytes(), archive_before)
        path.write_text(json.dumps(original))
        self.assertEqual(self.cli('tasks', '--project', 'lab'), [])
        self.assertTrue(any(n['title'] == 'Other type' for n in self.cli('notifications')))

    @unittest.skipUnless(sys.platform == 'linux', 'Linux process identity fixture')
    def test_completion_request_reconciliation_requires_confirmed_process_absence(self):
        run = self.review()
        directory = self.root / 'runs' / run['id']
        path = directory / 'completion-request.json'
        stat = Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()
        identity = dict(boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                        start_ticks=stat[19], pid_namespace=os.readlink('/proc/self/ns/pid'))
        original = dict(run=run['id'], task='task1', status='running', pid=os.getpid(),
                        identity=identity, target_status='done', by='user')
        for req in (original, {**original, 'pid': 2147483647, 'identity': None},
                    {**original, 'pid': 2147483647, 'identity': {**identity, 'pid_namespace': 'foreign'}},
                    {**original, 'pid': 2147483647, 'identity': {k: v for k, v in identity.items() if k != 'pid_namespace'}}):
            path.write_text(json.dumps(req))
            self.assertNotIn('completion_problem', self.cli('show', 'tasks', 'task1'))
            self.assertEqual(json.loads(path.read_text())['status'], 'running')
            self.assertEqual(self.cli('complete', 'task1')['status'], 'completion_requested')
        dead = {**original, 'pid': 2147483647}
        path.write_text(json.dumps(dead))
        self.assertIn('completion_problem', self.cli('tasks')[0])
        self.assertEqual(json.loads(path.read_text())['status'], 'interrupted')
        self.cli('tasks')
        self.assertEqual(len([n for n in self.cli('notifications') if n.get('kind') == 'completion_failure']), 1)
        self.cli('complete', 'task1')
        self.assertEqual(self.cli('tasks'), [])

    def test_completion_legacy_request_problem_and_explicit_foreign_request(self):
        run = self.review()
        path = self.root / 'runs' / run['id'] / 'completion-request.json'
        foreign = dict(run='another-run', task='another-task', status='failed', error='Foreign failure')
        path.write_text(json.dumps(foreign))
        self.assertNotIn('completion_problem', self.cli('show', 'tasks', 'task1'))
        self.assertEqual(json.loads(path.read_text()), foreign)
        path.write_text(json.dumps(dict(status='failed', error='Legacy failure')))
        self.assertIn('Legacy failure', self.cli('show', 'tasks', 'task1')['completion_problem']['error'])
        self.cli('complete', 'task1')
        self.assertEqual(self.cli('tasks'), [])

    def test_completion_inspection_during_locked_operation_does_not_wait_or_interrupt(self):
        import fcntl
        run = self.review()
        path = self.root / 'runs' / run['id'] / 'completion-request.json'
        request = dict(run=run['id'], task='task1', status='running', pid=99999999,
                       identity=run['worker_identity'], target_status='done', by='user')
        path.write_text(json.dumps(request))
        with (self.root / '.control.lock').open('r+') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.assertNotIn('completion_problem', self.cli('tasks')[0])
            self.assertNotIn('completion_problem', self.cli('show', 'tasks', 'task1'))
            self.assertNotIn('completion_problem', self.cli('run', run['id'], '--compact'))
            self.assertEqual(json.loads(path.read_text()), request)
        self.assertIn('completion_problem', self.cli('tasks')[0])

    def test_reconcile_historical_close_and_absent_temporary_failure(self):
        run = self.review()
        self.cli('complete', 'task1')
        directory = self.root / 'runs' / run['id']
        path = directory / 'state.json'
        original = json.loads(path.read_text())
        request = directory / 'completion-request.json'
        req = dict(status='failed', error='Historical close failure',
                   finished_at='2026-01-01T10:00:00+00:00')
        request.write_text(json.dumps(req))
        calls = self.calls()
        for temporary in (None, dict(status='failed', items=[
                dict(run=run['id'], status='failed', error='Special object')])):
            with self.subTest(temporary=temporary):
                state = {**original, 'temporary_cleanup': temporary,
                         'cleanup': dict(status='closed', at='2026-01-01T13:00:23+03:00')}
                path.write_text(json.dumps(state))
                before = path.read_bytes()
                for _ in range(2):
                    self.assertNotIn('completion_problem', self.cli('show', 'tasks', 'task1'))
                    compact = self.cli('run', run['id'], '--compact')
                    self.assertTrue(compact['result_summary']['cleanup']['reconciled'])
                    self.assertFalse(any(b['source'] in ('temporary_cleanup', 'completion-request.json')
                                         for b in compact['result_summary']['blockers']))
                    self.assertEqual(path.read_bytes(), before)
                    self.assertEqual(json.loads(request.read_text()), req)
                self.assertEqual(self.calls(), calls)

    def test_reconcile_keeps_partial_temporary_failure_and_reports_item(self):
        run = self.review()
        self.cli('complete', 'task1')
        directory = self.root / 'runs' / run['id']
        path = directory / 'state.json'
        state = json.loads(path.read_text())
        state['temporary_cleanup'] = dict(status='failed', items=[
            dict(run=run['id'], status='failed', error='Special object remains')])
        path.write_text(json.dumps(state))
        base = self.root / 'workflow-temp'
        base.mkdir(mode=0o700, exist_ok=True)
        payload = base / run['id']
        payload.mkdir(mode=0o700)
        for _ in range(2):
            problem = self.cli('show', 'tasks', 'task1')['completion_problem']
            self.assertIn('Special object remains', problem['error'])
            self.assertNotIn('temporary_cleanup: null', problem['error'])
            compact = self.cli('run', run['id'], '--compact')['result_summary']
            detail = next(b['detail'] for b in compact['blockers'] if b['source'] == 'temporary_cleanup')
            self.assertIn('Special object remains', detail)
            self.assertTrue(payload.is_dir())

    def test_reconciliation_requires_later_close_all_runs_and_no_live_request(self):
        run = self.review()
        self.cli('complete', 'task1')
        directory = self.root / 'runs' / run['id']
        path = directory / 'state.json'
        original = json.loads(path.read_text())
        state = {**original, 'temporary_cleanup': None,
                 'cleanup': dict(status='closed', at='2026-01-01T10:00:00Z')}
        path.write_text(json.dumps(state))
        request = directory / 'completion-request.json'
        for date in ('2026-01-01T10:00:00Z', '2026-01-01T10:00:01Z', 'invalid'):
            request.write_text(json.dumps(dict(status='failed', error='Still unverified', finished_at=date)))
            self.assertIn('completion_problem', self.cli('show', 'tasks', 'task1'))
        state['temporary_cleanup'] = dict(status='failed', items=[
            dict(run=run['id'], status='failed', error='Special file')])
        path.write_text(json.dumps(state))
        request.write_text(json.dumps(dict(status='running', pid=os.getpid())))
        self.assertIn('completion_problem', self.cli('show', 'tasks', 'task1'))
        request.unlink()
        # A previous run's remaining directory blocks reconciliation too.
        previous = directory.with_name('run-previous')
        previous.mkdir()
        (previous / 'state.json').write_text(json.dumps({**original, 'id': 'run-previous'}))
        base = self.root / 'workflow-temp'
        base.mkdir(mode=0o700, exist_ok=True)
        payload = base / 'run-previous'
        payload.mkdir(mode=0o700)
        self.assertIn('completion_problem', self.cli('show', 'tasks', 'task1'))
        payload.rmdir()
        self.assertNotIn('completion_problem', self.cli('show', 'tasks', 'task1'))
        # Invalid ownership/access to the base must not be reported as absence.
        base.chmod(0o000)
        try:
            problem = self.cli('show', 'tasks', 'task1')['completion_problem']
            self.assertIn('не подтверждено', problem['error'])
        finally:
            base.chmod(0o700)
        self.assertNotIn('completion_problem', self.cli('show', 'tasks', 'task1'))

    def test_completion_notice_write_failure_keeps_original_operation_result(self):
        run = self.review()
        notice_path = self.root / 'notifications' / ('notice-completion-' + run['id'] + '.json')
        notice_path.mkdir()
        error = self.cli('complete', 'task1', '--by', 'someone', ok=False)['error']
        self.assertIn('Принимает назначенный reviewer', error)
        self.env['FAKE_CLOSE_FAIL'] = '1'
        result = self.cli('complete', 'task1', ok=False)
        self.assertEqual(result['cleanup']['status'], 'failed')
        self.assertEqual(result['status'], 'done')
        notice_path.rmdir()
        self.assertIn('completion_problem', self.cli('tasks')[0])
        self.env.pop('FAKE_CLOSE_FAIL')
        self.cli('complete', 'task1')
        self.assertEqual(self.cli('tasks'), [])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "herdr"
        fake.write_text(FAKE_HERDR)
        fake.chmod(0o755)
        self.log = self.root / "herdr-calls.jsonl"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('CONTROL_PLANE_', 'HERDR_', 'HC_'))}
        test_config = self.root / 'test-config.json'
        test_profiles = {kind: {complexity: {'model': 'fixture-implementation' if kind == 'implementation' else 'fixture-analysis',
                        'reasoning_effort': 'high' if complexity == 'complex' and kind != 'implementation' else 'medium'}
                        for complexity in ('normal', 'complex')} for kind in ('implementation', 'research', 'reasoning', 'planning')}
        test_config.write_text(json.dumps({'schema_version': 1, 'profiles': test_profiles}))
        self.env = {**self.env, 'CONTROL_PLANE_CONFIG': str(test_config), "CONTROL_PLANE_ROOT": str(self.root), "HERDR_ENV": "1", "HERDR_SOCKET_PATH": str(self.log) + ".sock",
                    "FAKE_LOG": str(self.log), "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]}
        self.cli("project-create", "lab", "--name", "Лаборатория")
        self.addCleanup(ControlTests.wait_workers, self, self.root)

    def wait_workers(self, root):
        # A final status may be saved before the detached worker finishes writing.
        if getattr(self, 'client', None):
            self.close_client()
        pids = set()
        for name, field in [('state.json', 'worker_pid'), ('completion-request.json', 'pid')]:
            for path in root.rglob(name):
                try:
                    record = json.loads(path.read_text())
                except (FileNotFoundError, json.JSONDecodeError):
                    continue
                if isinstance(record, dict) and isinstance(record.get(field), int):
                    if record[field] > 0 and record[field] != os.getpid():
                        pids.add(record[field])
        deadline = time.monotonic() + 10
        while pids:
            for pid in list(pids):
                result = subprocess.run(['ps', '-p', str(pid), '-o', 'stat='],
                                        capture_output=True, text=True, check=False)
                if not result.stdout.strip() or result.stdout.strip().startswith('Z'):
                    pids.remove(pid)
            if pids:
                self.assertLess(time.monotonic(), deadline, f'Workers still running: {pids}')
                time.sleep(0.03)

    def cli(self, *args, ok=True, env=None):
        result = subprocess.run([str(BINARY), *args], env=env or self.env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0 if ok else 1, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def create(self, key="task1", *extra):
        return self.cli("task-create", key, "--project", "lab", "--title", "Проверка",
                        "--goal", "Проверить", "--acceptance", "Проверки проходят", *extra)

    def wait_run(self, key, state="running"):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            r = json.loads((self.root / "runs" / key / "state.json").read_text())
            if r["status"] == state:
                return r
            time.sleep(0.03)
        self.fail("Не дождались состояния: " + str(r))

    def start(self, key="task1"):
        result = self.cli("start", key)
        return self.wait_run(result["run"])

    def calls(self, raw=False):
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        return calls if raw else [c[2:] if c[:1] == ["--session"] else c for c in calls]

    def bind_stale(self):
        self.cli("project-set", "lab", "--workspace", "w7")
        file = self.root / "bindings/projects/lab.json"
        project = json.loads(file.read_text())
        project["workspace"] = "stale"
        file.write_text(json.dumps(project))

    def agent_review_changes(self, status="changes_requested"):
        r = self.review()
        a = self.cli("review-request", "--run", r["id"])
        self.cli("review-claim", "--run", r["id"], "--id", a["id"], "--actor", "tester")
        verdict = self.root / "verdict.json"
        verdict.write_text(json.dumps(dict(version=a["version"], status=status, conclusion="Нужны исправления",
            findings=["Исправить ошибку"], suggestions=[], evidence=["Воспроизведено"], limitations=[])))
        self.cli("review-conclude", "--run", r["id"], "--id", a["id"], "--actor", "tester", "--result", str(verdict))
        return r, a

    def test_replace_dependency_preserves_legacy_task(self):
        for key in ('old', 'keep', 'new'):
            self.create(key)
        self.cli('task-set', 'old', '--status', 'cancelled')
        task = self.create('task1', '--depends', 'old', '--depends', 'keep')
        for key in ('profile', 'profile_source'):
            task.pop(key, None)
        task['model'] = 'legacy'
        path = self.root / 'tasks/task1.json'
        path.write_text(json.dumps({k: v for k, v in task.items() if k != 'repositories'}))
        args = ('task-set', 'task1', '--replace-dependency', 'old=new')
        changed = self.cli(*args)
        self.assertEqual(changed, dict(task, depends=['new', 'keep'], updated_at=changed['updated_at']))
        self.assertEqual(json.loads(path.read_text()), {k: v for k, v in changed.items() if k != 'repositories'})
        self.assertEqual(self.cli('show', 'tasks', 'task1')['depends'], ['new', 'keep'])
        before = path.read_bytes()
        self.cli(*args, ok=False)
        self.assertEqual(path.read_bytes(), before)

    def test_replace_dependency_rejects_invalid_changes_without_writing(self):
        self.create('old')
        self.create('task1', '--depends', 'old')
        self.create('child', '--depends', 'task1')
        self.create('leaf', '--depends', 'child')
        self.create('new')
        path = self.root / 'tasks/task1.json'
        before = path.read_bytes()
        for pair in ('old=task1', 'old=leaf', 'old=missing', 'old=../bad', 'old=old', 'old', 'wrong=new'):
            self.cli('task-set', 'task1', '--replace-dependency', pair, ok=False)
        self.cli('task-set', 'task1', '--replace-dependency', 'old=new', '--status', 'ready', ok=False)
        self.assertEqual(path.read_bytes(), before)
        for status in ('running', 'blocked', 'review', 'backlog'):
            path.write_text(json.dumps(dict(json.loads(before), status=status, active_run='run-active')))
            active = path.read_bytes()
            self.cli('task-set', 'task1', '--replace-dependency', 'old=new', ok=False)
            self.assertEqual(path.read_bytes(), active)

    def test_compact_output_preserves_full_records(self):
        short = self.create('task1', '--compact')
        full = self.cli('show', 'tasks', 'task1')
        self.assertNotIn('acceptance', short)
        self.assertIn('acceptance', full)
        self.assertEqual(short['details'], 'show tasks task1')
        changed = self.cli('task-set', 'task1', '--goal', 'Новая цель', '--compact')
        self.assertNotIn('goal', changed)
        self.assertEqual(self.cli('show', 'tasks', 'task1')['goal'], 'Новая цель')
        r = self.start()
        self.cli('progress', '--run', r['id'], '--text', 'Проверяется')
        short = self.cli('run', r['id'], '--compact')
        self.assertEqual(short['status'], 'running')
        self.assertIn('progress.md', short['files'])
        self.assertEqual(short['last_action'], 'Проверяется')
        self.assertEqual(short['stage'], 'running')
        self.assertEqual(short['cwd'], r['cwd'])
        self.assertIsNotNone(short['machine'])
        self.assertEqual(short['herdr_session'], 'default')
        self.assertNotIn('launch_argv', short)
        self.assertIn('launch_argv', self.cli('run', r['id']))

    def test_sync_documented_commands_accept_fixture_values(self):
        self.cli('project-set', 'lab', '--description', 'Проверенное описание')
        self.create()
        self.cli('task-set', 'task1', '--goal', 'Уточнённая цель')
        run = self.start()
        self.cli('progress', '--run', run['id'], '--text', 'Сделано; следующий шаг')
        fact = self.root / 'fact.md'
        fact.write_text('Проверенный факт')
        self.cli('memory-add', '--project', 'lab', '--kind', 'knowledge',
                 '--title', 'Факт', '--file', str(fact))
        self.assertEqual(self.cli('show', 'tasks', 'task1')['goal'], 'Уточнённая цель')
        self.assertEqual(self.cli('run', run['id'], '--compact')['last_action'], 'Сделано; следующий шаг')

    def test_list_project_and_memory_documented_commands(self):
        self.cli('project-create', 'demo', '--name', 'Demo', '--description', 'Description')
        self.cli('project-set', 'demo', '--description', 'Updated')
        self.create()
        self.cli('tasks', '--project', 'lab')
        self.cli('tasks', '--status', 'blocked')
        self.cli('tasks', '--status', 'review')
        self.cli('tasks', '--all')
        self.cli('projects')
        fact = self.root / 'fact.md'
        fact.write_text('Проверенный факт')
        self.cli('memory-add', '--project', 'lab', '--kind', 'knowledge',
                 '--title', 'Тема', '--file', str(fact))
        found = self.cli('memory-list', '--project', 'lab', '--query', 'Тема', '--limit', '10')
        self.assertEqual(found['total'], 1)

    def test_compact_legacy_run_has_explicit_unknown_context(self):
        self.create()
        run = self.start()
        file = self.root / "runs" / run["id"] / "state.json"
        record = json.loads(file.read_text())
        for field in ("herdr_namespace", "herdr_session", "cwd", "progress", "startup_error"):
            record.pop(field, None)
        file.write_text(json.dumps(record))
        compact = self.cli("run", run["id"], "--compact")
        for field in ("machine", "herdr_session", "cwd", "last_action", "historical_startup_error"):
            self.assertIsNone(compact[field])
        self.assertEqual(compact["stage"], "running")

    def test_compact_stages_and_current_failures(self):
        r = self.review()
        directory = self.root / 'runs' / r['id']
        path = directory / 'state.json'
        original = json.loads(path.read_text())
        (directory / 'questions.json').write_text(json.dumps({'question': 'Какой вариант выбрать?'}))
        for stage in ('launching', 'running', 'blocked', 'review', 'done', 'cancelled'):
            state = dict(original, status=stage)
            path.write_text(json.dumps(state))
            summary = self.cli('run', r['id'], '--compact')['result_summary']
            self.assertEqual(summary['development']['status'], stage)
            self.assertTrue(summary['next_step'])
            self.assertEqual(summary['installation']['status'], 'unknown')
            self.assertEqual(summary['running_process']['status'], 'unknown')
            if stage == 'blocked':
                self.assertTrue(any(b['status'] == 'blocked' for b in summary['blockers']))
                self.assertTrue(any(b['detail'] == 'Какой вариант выбрать?' for b in summary['blockers']))
        state = dict(original, git_completion={'status': 'failed', 'error': 'push failed',
                     'attempts': [{'status': 'failed'}]},
                     worktree_cleanup={'status': 'running'})
        path.write_text(json.dumps(state))
        summary = self.cli('run', r['id'], '--compact')['result_summary']
        self.assertEqual(summary['publication']['status'], 'failed')
        self.assertIn('push failed', json.dumps(summary))
        self.assertEqual(summary['cleanup']['status'], 'running')
        state['git_completion'] = {'status': 'completed', 'repositories': [],
                                   'first_error': 'old error', 'attempts': [{'error': 'old error'}]}
        state['worktree_cleanup'] = {'status': 'completed', 'first_error': 'old error'}
        path.write_text(json.dumps(state))
        summary = self.cli('run', r['id'], '--compact')['result_summary']
        self.assertEqual(summary['publication']['status'], 'completed')
        self.assertNotIn('old error', json.dumps(summary))
        self.assertEqual(summary['publication']['current'], 'unknown')

    def test_compact_does_not_grow_with_report_or_history(self):
        r = self.review()
        directory = self.root / 'runs' / r['id']
        path = directory / 'state.json'
        state = json.loads(path.read_text())
        lengths = []
        for count in (1, 100):
            state['git_completion'] = {'status': 'failed', 'error': 'failure',
                                       'attempts': [{'error': 'x' * 2000}] * count}
            path.write_text(json.dumps(state))
            (directory / 'report.md').write_text('x' * (count * 3000))
            compact = self.cli('run', r['id'], '--compact')
            lengths.append(len(json.dumps(compact, ensure_ascii=False).encode()))
            self.assertIn('failure', json.dumps(compact))
        self.assertEqual(lengths[0], lengths[1])
        self.assertEqual(len(self.cli('run', r['id'])['git_completion']['attempts']), 100)

    def test_compact_review_changes_are_a_current_blocker(self):
        r, _ = self.agent_review_changes()
        summary = self.cli('run', r['id'], '--compact')['result_summary']
        self.assertEqual(summary['review']['status'], 'changes_requested')
        self.assertIn('Нужны исправления', summary['review']['error'])
        self.assertEqual(summary['review']['findings'], ['Исправить ошибку'])
        self.assertTrue(any(b['status'] == 'changes_requested' for b in summary['blockers']))

    def test_compact_review_freshness_for_unfinished_and_changes_requested(self):
        run = self.review()
        attempt = self.cli('review-request', '--run', run['id'])
        result_file = self.root / 'runs' / run['id'] / 'result.md'
        original = result_file.read_text()

        def check(expected_status):
            result_file.write_text(original)
            review = self.cli('run', run['id'], '--compact')['result_summary']['review']
            self.assertEqual(review['status'], expected_status)
            self.assertIs(review['stale'], False)
            result_file.write_text('changed after review request')
            compact = self.cli('run', run['id'], '--compact')['result_summary']
            view = self.cli('review-show', '--run', run['id'], '--latest')['attempts'][-1]
            self.assertEqual(compact['review']['status'], expected_status)
            self.assertIs(view['stale'], True)
            self.assertIs(compact['review']['stale'], True)
            self.assertTrue(any(b['source'] == 'agent-review.json' and b['stale'] is True
                                for b in compact['blockers']))
            if expected_status == 'changes_requested':
                self.assertIn('--user-requested', compact['next_step'])
                self.cli('review-feedback', '--run', run['id'], '--id', attempt['id'], ok=False)
            result_file.write_text(original)

        check('pending')
        backup = result_file.with_suffix('.saved')
        result_file.rename(backup)
        unavailable = self.cli('run', run['id'], '--compact')['result_summary']
        self.assertEqual(unavailable['review']['status'], 'pending')
        self.assertIsNone(unavailable['review']['stale'])
        self.assertTrue(unavailable['review']['freshness_error'])
        self.assertTrue(any(b['status'] == 'unknown' for b in unavailable['blockers']))
        backup.rename(result_file)
        self.cli('review-claim', '--run', run['id'], '--id', attempt['id'], '--actor', 'agent')
        check('running')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=attempt['version'], status='changes_requested',
            conclusion='Fix it', findings=['Required change'], suggestions=[], evidence=['Checked'], limitations=[])))
        self.cli('review-conclude', '--run', run['id'], '--id', attempt['id'], '--actor', 'agent', '--result', str(verdict))
        check('changes_requested')
        self.assertEqual(self.cli('run', run['id'], '--compact')['result_summary']['review']['findings'], ['Required change'])

    def test_compact_does_not_probe_remote_publication(self):
        repo, wt, r = self.code_review()
        path = self.root / 'runs' / r['id'] / 'state.json'
        state = json.loads(path.read_text())
        state['git_completion'] = {'status': 'completed', 'repositories': [{
            'path': str(wt), 'repository': str(repo), 'origin': True,
            'branch': 'feature', 'main_branch': 'main', 'commit': 'fake', 'main_commit': 'fake'}]}
        path.write_text(json.dumps(state))
        git_dir = self.root / 'git-wrapper'
        git_dir.mkdir()
        git_log = git_dir / 'calls'
        real_git = subprocess.run(['which', 'git'], capture_output=True, text=True, check=True).stdout.strip()
        wrapper = git_dir / 'git'
        wrapper.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> ' + shlex.quote(str(git_log)) +
                           '\nexec ' + shlex.quote(real_git) + ' "$@"\n')
        wrapper.chmod(0o755)
        env = dict(self.env, PATH=str(git_dir) + os.pathsep + self.env['PATH'])
        summary = self.cli('run', r['id'], '--compact', env=env)['result_summary']
        self.assertEqual(summary['publication']['current'], 'unknown')
        self.assertFalse(git_log.exists() and 'ls-remote' in git_log.read_text())

    def test_compact_cancel_after_failed_push_keeps_partial_publication_limit(self):
        _, _, run = self.code_review(remote=True)
        hook = self.root / 'origin.git/hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        self.cli('complete', 'task1', '--commit-message', 'Test publication', ok=False)
        self.cli('complete', 'task1', '--status', 'cancelled')
        summary = self.cli('run', run['id'], '--compact')['result_summary']
        self.assertEqual(summary['publication']['status'], 'cancelled')
        self.assertIn('частичную публикацию', summary['publication']['limitation'])
        self.assertFalse(any(b['source'] == 'git_completion' for b in summary['blockers']))
        self.assertNotIn('завершить публикацию', summary['next_step'])
        self.assertEqual(self.cli('run', run['id'])['git_completion']['status'], 'failed')

    def test_compact_cancel_after_interrupted_push_requires_reconciliation(self):
        import signal
        _, _, run = self.code_review(remote=True)
        marker = self.root / 'push-entered'
        hook = self.root / 'origin.git/hooks/pre-receive'
        hook.write_text('#!/bin/sh\ntouch ' + shlex.quote(str(marker)) + '\nwhile :; do sleep 1; done\n')
        hook.chmod(0o755)
        proc = subprocess.Popen([str(BINARY), 'complete', 'task1', '--commit-message', 'Test interrupted push'],
                                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
        try:
            deadline = time.monotonic() + 10
            while not marker.exists():
                self.assertIsNone(proc.poll(), 'complete stopped before entering push')
                self.assertLess(time.monotonic(), deadline, 'push did not reach hook')
                time.sleep(.03)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate(timeout=10)
        self.cli('complete', 'task1', '--status', 'cancelled')
        path = self.root / 'runs' / run['id'] / 'state.json'
        state = json.loads(path.read_text())
        self.assertEqual(state['git_completion']['status'], 'pending')
        for status in ('pending', 'running'):
            state['git_completion']['status'] = status
            path.write_text(json.dumps(state))
            summary = self.cli('run', run['id'], '--compact')['result_summary']
            self.assertEqual(summary['publication']['status'], status)
            self.assertEqual(summary['publication']['current'], 'unknown')
            self.assertIn('частичную публикацию', summary['publication']['limitation'])
            self.assertTrue(any(b['source'] == 'git_completion' for b in summary['blockers']))
            self.assertIn('Сверить исход прерванной публикации', summary['next_step'])

    def test_compact_cancel_retry_clears_only_resolved_request(self):
        run = self.review()
        self.env.update(HERDR_PANE_ID='w7:p1', FAKE_CLOSE_FAIL='1')
        self.cli('complete', 'task1', '--status', 'cancelled')
        self.wait_completion(run, 'failed')
        failed = self.cli('run', run['id'], '--compact')['result_summary']
        self.assertTrue(any(b['source'] == 'completion-request.json' for b in failed['blockers']))
        del self.env['FAKE_CLOSE_FAIL']
        del self.env['HERDR_PANE_ID']
        self.cli('complete', 'task1', '--status', 'cancelled')
        summary = self.cli('run', run['id'], '--compact')['result_summary']
        self.assertFalse(any(b['source'] == 'completion-request.json' for b in summary['blockers']))
        self.assertEqual(summary['cleanup']['terminal_status'], 'closed')

    def test_compact_reopened_task_does_not_inherit_old_acceptance(self):
        old = self.review()
        self.cli('accept', 'task1', '--by', 'user')
        accepted = self.cli('run', old['id'], '--compact')['result_summary']['acceptance']
        self.assertEqual(accepted['status'], 'accepted')
        self.assertIsNotNone(accepted['at'])
        self.cli('task-set', 'task1', '--status', 'ready')
        reopened = self.cli('run', old['id'], '--compact')['result_summary']['acceptance']
        self.assertEqual(reopened, {'status': 'not_accepted', 'at': None})
        new = self.start()
        self.assertNotEqual(new['id'], old['id'])
        summary = self.cli('run', new['id'], '--compact')['result_summary']
        self.assertEqual(summary['development']['status'], 'running')
        self.assertEqual(summary['acceptance'], {'status': 'not_accepted', 'at': None})

    def test_memory_pages_include_shared_and_keep_legacy_list(self):
        for project, title in [('lab', 'Тема один'), ('shared', 'Тема два'), ('lab', 'Другое')]:
            self.cli('memory-add', '--project', project, '--title', title, '--text', 'Факт')
        all_rows = self.cli('memory-list', '--project', 'lab', '--query', 'Тема')
        self.assertIsInstance(all_rows, list)
        first = self.cli('memory-list', '--project', 'lab', '--query', 'Тема', '--limit', '1')
        second = self.cli('memory-list', '--project', 'lab', '--query', 'Тема', '--limit', '1', '--offset', str(first['next_offset']))
        self.assertEqual(first['total'], 2)
        self.assertIsNone(second['next_offset'])
        self.assertEqual({m['id'] for m in all_rows}, {m['id'] for m in first['items'] + second['items']})
        self.cli('memory-list', '--project', 'lab', '--offset', '1', ok=False)

    def test_review_selective_reads_are_frozen_and_verify_hashes(self):
        r = self.review()
        a = self.cli('review-request', '--run', r['id'])
        args = ('--run', r['id'], '--id', a['id'])
        frozen = json.loads(Path(a['snapshot']).read_text())
        entry = self.cli('review-read', *args)
        self.assertEqual(entry['task'], frozen['manifest']['task'])
        self.assertEqual(self.cli('review-read', *args, '--section', 'manifest'), frozen)
        files = self.cli('review-read', *args, '--section', 'files')
        source = str(self.root / 'runs' / r['id'] / 'result.md')
        expected = (Path(a['snapshot']).parent / files[source]['blob']).read_text()
        Path(source).write_text('Изменённый живой отчёт')
        blob = self.cli('review-read', *args, '--section', 'blob', '--path', source)
        self.assertEqual(blob['content'], expected)
        self.cli('review-read', *args, '--section', 'blob', '--path', '/outside', ok=False)
        self.cli('review-read', '--run', r['id'], '--id', 'missing', ok=False)
        b = self.cli('review-request', '--run', r['id'])
        latest = self.cli('review-show', '--run', r['id'], '--latest')['attempts']
        self.assertEqual([x['id'] for x in latest], [b['id']])
        self.assertEqual(len(self.cli('review-show', '--run', r['id'])['attempts']), 2)
        (Path(a['snapshot']).parent / files[source]['blob']).write_text('Повреждение')
        self.cli('review-read', *args, ok=False)

    def test_review_selective_code_diff_binary_and_history_freshness_once(self):
        repo, wt, r = self.code_review()
        binary = wt / 'binary'; binary.write_bytes(b'\xff\x00')
        a = self.cli('review-request', '--run', r['id'])
        args = ('--run', r['id'], '--id', a['id'])
        frozen = json.loads(Path(a['snapshot']).read_text())
        self.assertEqual(self.cli('review-read', *args, '--section', 'diff'), frozen['manifest']['repositories'][0])
        self.assertIsNone(self.cli('review-read', *args, '--section', 'blob', '--path', str(binary))['content'])
        self.cli('review-read', *args, '--section', 'diff', '--repository', '-1', ok=False)
        history = self.cli('review-show', '--run', r['id'])['attempts']
        self.assertFalse(history[-1]['stale'])
        binary.write_bytes(b'changed')
        self.assertTrue(self.cli('review-show', '--run', r['id'])['attempts'][-1]['stale'])

    def test_agent_review_fast_finish_before_delivery_ack(self):
        r, a = self.agent_review_changes()
        self.cli("task-set", "task1", "--agent-review-policy", "auto")
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"])
        report = self.root / "fixed.md"; report.write_text('## Состояние результата\n\nИсправлено')
        out = self.cli("finish", "--run", r["id"], "--report", str(report))
        self.assertEqual(out["agent_review"]["status"], "pending")
        self.assertNotEqual(out["agent_review"]["id"], a["id"])
        for _ in range(2):
            self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--delivered")
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")
        self.assertEqual(self.cli("review-show", "--run", r["id"])["attempts"][-1]["status"], "pending")

    def test_agent_review_identical_resubmission_is_new_version(self):
        r, a = self.agent_review_changes()
        report = self.root / "identical.md"
        report.write_bytes((self.root / "runs" / r["id"] / "result.md").read_bytes())
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"])
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--delivered")
        self.cli("finish", "--run", r["id"], "--report", str(report))
        # A duplicate preparation after finish must not reopen the same cycle.
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"])
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")
        b = self.cli("review-request", "--run", r["id"])
        self.assertNotEqual(a["id"], b["id"])
        self.assertNotEqual(a["version"], b["version"])
        self.assertEqual(b["id"], self.cli("review-request", "--run", r["id"])["id"])
        self.cli("review-claim", "--run", r["id"], "--id", b["id"], "--actor", "tester")

    def test_agent_review_failed_requires_user_request(self):
        r, a = self.agent_review_changes(status="failed")
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], ok=False)
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--user-requested")
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "running")
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--delivered")
        report = self.root / "fixed.md"; report.write_text('## Состояние результата\n\nИсправлено по поручению')
        self.cli("finish", "--run", r["id"], "--report", str(report))
        # Duplicate preparation/ACK cannot reopen a completed submission.
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--user-requested")
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--delivered")
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")

    def test_technical_review_failure_can_resume_and_replace_artifacts(self):
        r = self.review()
        self.cli("task-set", "task1", "--agent-review-policy", "auto")
        changing = self.root / "changing.json"
        changing.write_text("before")
        a = self.cli("review-request", "--run", r["id"], "--artifact", str(changing))
        changing.write_text("after")
        self.cli("review-claim", "--run", r["id"], "--id", a["id"], "--actor", "tester", ok=False)
        failed = self.cli("review-show", "--run", r["id"], "--latest")["attempts"][0]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["conclusion"], "Снимок устарел до запуска")
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], ok=False)
        resumed = self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--user-requested")
        self.assertTrue(resumed["feedback_user_requested"])
        self.assertIn(failed["conclusion"], resumed["feedback_message"])
        self.assertEqual(self.cli("run", r["id"])["status"], "running")
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--delivered")
        stable = self.root / "stable.txt"
        stable.write_text("fixed evidence")
        report = self.root / "fixed.md"
        report.write_text('## Состояние результата\n\nИсправлен состав артефактов')
        out = self.cli("finish", "--run", r["id"], "--report", str(report), "--artifact", str(stable))
        b = out["agent_review"]
        self.assertEqual(b["status"], "pending")
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(out["handoff"]["automatic_returns_remaining"], 5)
        changing.write_text("changed again")
        files = self.cli("review-read", "--run", r["id"], "--id", b["id"], "--section", "files")
        self.assertIn(str(stable), files)
        self.assertNotIn(str(changing), files)
        self.cli("review-claim", "--run", r["id"], "--id", b["id"], "--actor", "new-tester")
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--delivered")
        self.assertEqual(self.cli("run", r["id"])["status"], "review")

    def test_agent_review_reservations_limit_without_delivery_ack(self):
        r, a = self.agent_review_changes()
        for cycle in range(5):
            self.cli("review-feedback", "--run", r["id"], "--id", a["id"])
            self.cli("review-feedback", "--run", r["id"], "--id", a["id"])
            report = self.root / "same.md"
            report.write_bytes((self.root / "runs" / r["id"] / "result.md").read_bytes())
            self.cli("finish", "--run", r["id"], "--report", str(report))
            a = self.cli("review-request", "--run", r["id"])
            self.cli("review-claim", "--run", r["id"], "--id", a["id"], "--actor", "tester")
            verdict = self.root / "verdict.json"
            verdict.write_text(json.dumps(dict(version=a["version"], status="changes_requested",
                conclusion="Ошибка осталась", findings=["Исправить ошибку"], suggestions=[], evidence=["Повторено"], limitations=[])))
            self.cli("review-conclude", "--run", r["id"], "--id", a["id"], "--actor", "tester", "--result", str(verdict))
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], ok=False)
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--user-requested")
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "running")

    def test_changes_requested_cannot_be_bypassed_by_changing_snapshot(self):
        r, a = self.agent_review_changes()
        (self.root / "runs" / r["id"] / "result.md").write_text("Changed without feedback")
        self.cli("review-request", "--run", r["id"], ok=False)
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], ok=False)
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--user-requested")
        self.assertEqual(self.cli("run", r["id"])["status"], "running")

    def test_new_run_requires_explicit_permission_for_prior_verdict(self):
        old, attempt = self.agent_review_changes()
        self.cli("task-set", "task1", "--status", "ready")
        before = sum(c[:2] == ['agent', 'start'] for c in self.calls())
        self.cli('start', 'task1', ok=False)
        self.cli('open', 'task1', ok=False)
        self.cli('recover-start', '--run', old['id'], ok=False)
        self.env['FAKE_LIVE'] = '1'; self.env['FAKE_AUTO_ASSIGNMENT'] = '1'
        self.cli('open', 'task1', ok=False)
        self.env.pop('FAKE_LIVE'); self.env.pop('FAKE_AUTO_ASSIGNMENT')
        self.assertEqual(sum(c[:2] == ['agent', 'start'] for c in self.calls()), before)
        self.cli('review-feedback', '--run', old['id'], '--id', attempt['id'], ok=False)
        permission = self.cli("review-feedback", "--run", old["id"], "--id", attempt["id"], "--user-requested")
        self.assertTrue(permission["feedback_user_requested"])
        current = self.start()
        self.assertIn(str(self.root / 'runs' / old['id'] / 'agent-review.json'), (self.root / 'runs' / current['id'] / 'assignment.md').read_text())
        report = self.root / "new-run.md"; report.write_text('## Состояние результата\n\nContinued')
        self.cli("finish", "--run", current["id"], "--report", str(report))

    def test_automatic_return_limit_survives_new_run(self):
        self.create('task1', '--agent-review-policy', 'auto')
        old = self.start()
        initial = self.root / 'initial-review.md'; initial.write_text('## Состояние результата\n\nInitial submission')
        for cycle in range(3):
            first = self.cli('finish', '--run', old['id'], '--report', str(initial))['agent_review']
            self.cli('review-claim', '--run', old['id'], '--id', first['id'], '--actor', f'old-{cycle}')
            first_verdict = self.root / 'first-verdict.json'
            first_verdict.write_text(json.dumps(dict(version=first['version'], status='changes_requested', conclusion='Fix',
                                                     findings=['Fix once'], suggestions=[], evidence=['Reproduced'], limitations=[])))
            self.cli('review-conclude', '--run', old['id'], '--id', first['id'], '--actor', f'old-{cycle}', '--result', str(first_verdict))
            self.cli('review-feedback', '--run', old['id'], '--id', first['id'])
        self.cli('interrupt', 'task1', '--reason', 'executor disappeared')
        current = self.start()
        report = self.root / 'continued.md'; report.write_text('## Состояние результата\n\nFixed')
        self.cli('finish', '--run', current['id'], '--report', str(report))
        second = self.cli('review-request', '--run', current['id'])
        self.cli('review-claim', '--run', current['id'], '--id', second['id'], '--actor', 'reviewer2')
        verdict = self.root / 'second-verdict.json'
        verdict.write_text(json.dumps(dict(version=second['version'], status='changes_requested', conclusion='Still broken',
                                           findings=['Fix again'], suggestions=[], evidence=['Reproduced'], limitations=[])))
        result = self.cli('review-conclude', '--run', current['id'], '--id', second['id'], '--actor', 'reviewer2', '--result', str(verdict))
        self.assertEqual(result['handoff']['action'], 'fix_findings')
        self.assertEqual(result['handoff']['automatic_returns_remaining'], 2)
        self.cli('review-feedback', '--run', current['id'], '--id', second['id'])

    def test_complete_does_not_guess_legacy_reviewer_ownership(self):
        r, attempt = self.agent_review_changes()
        file = self.root / 'runs' / r['id'] / 'agent-review.json'
        data = json.loads(file.read_text()); data['attempts'][-1].pop('owner'); file.write_text(json.dumps(data))
        result = self.cli('complete', 'task1', ok=False)
        self.assertIn('неизвестна', result['reviewers'][0]['reason'])
        self.assertFalse(any(c[:2] in (['pane', 'close'], ['tab', 'close']) for c in self.calls()))

    def test_complete_requires_subagent_release_and_preserves_verdict(self):
        r, attempt = self.agent_review_changes()
        result = self.cli('complete', 'task1', ok=False)
        self.assertEqual(result['action'], 'close_reviewers')
        self.assertEqual(result['reviewers'][0]['actor'], 'tester')
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'review')
        self.cli('review-release', '--run', r['id'], '--id', attempt['id'], '--actor', 'other', '--evidence', 'checked', ok=False)
        self.cli('review-release', '--run', r['id'], '--id', attempt['id'], '--actor', 'tester', '--evidence', 'subagent stopped')
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')
        history = json.loads((self.root / 'runs' / r['id'] / 'agent-review.json').read_text())
        self.assertEqual(history['attempts'][-1]['status'], 'changes_requested')
        self.assertEqual(history['attempts'][-1]['reviewer_cleanup']['status'], 'closed')

    def test_complete_closes_owned_reviewer_terminal_and_retries_after_failure(self):
        r = self.review()
        attempt = self.cli('review-request', '--run', r['id'])
        self.env['FAKE_REVIEW_SPLIT'] = '1'
        self.env['FAKE_REVIEW_PID'] = str(os.getpid())
        created = self.cli('review-terminal-create', '--run', r['id'], '--id', attempt['id'])
        self.assertEqual(created['owner']['terminal_id'], 'term_review')
        self.cli('review-claim', '--run', r['id'], '--id', attempt['id'], '--actor', 'tester', '--pane', 'w7:p4')
        self.env['FAKE_REVIEW_TERMINAL'] = 'foreign'
        self.cli('complete', 'task1', ok=False)
        self.assertFalse(Path(str(self.log) + '.review-closed').exists())
        self.env.pop('FAKE_REVIEW_TERMINAL')
        self.env['FAKE_REVIEW_SESSION'] = 'another-agent'
        self.cli('complete', 'task1', ok=False)
        self.assertFalse(Path(str(self.log) + '.review-closed').exists())
        self.env.pop('FAKE_REVIEW_SESSION')
        self.env['FAKE_REVIEW_FOREGROUND_CHANGED'] = '1'
        self.cli('complete', 'task1', ok=False)
        self.assertFalse(Path(str(self.log) + '.review-closed').exists())
        self.env.pop('FAKE_REVIEW_FOREGROUND_CHANGED')
        self.env['FAKE_REVIEW_MOVED'] = '1'
        self.cli('complete', 'task1', ok=False)
        self.assertFalse(Path(str(self.log) + '.review-closed').exists())
        self.env.pop('FAKE_REVIEW_MOVED')
        self.env['FAKE_REVIEW_CLOSE_FAIL'] = 'after'
        self.cli('complete', 'task1', ok=False)
        self.assertTrue(Path(str(self.log) + '.review-closed').exists())
        self.env.pop('FAKE_REVIEW_CLOSE_FAIL')
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')
        count = sum(c[:2] == ['pane', 'close'] for c in self.calls())
        self.cli('complete', 'task1')
        self.assertEqual(sum(c[:2] == ['pane', 'close'] for c in self.calls()), count)

    def test_complete_unregistered_reviewer_before_git_and_retry(self):
        for mode, status, name in [('main', 'done', 'reviewr'), ('branch', 'done', 'reviewer'), ('branch', 'cancelled', 'reviewr')]:
            with self.subTest(mode=mode, status=status, name=name):
                if mode != 'main':
                    self.tearDown(); self.setUp()
                repo, wt, r = self.code_review(remote=mode == 'branch', git_mode=mode)
                self.env.update(FAKE_REVIEW_SPLIT='1', FAKE_REVIEW_PID=str(os.getpid()), FAKE_REVIEW_AGENT_ERROR='agent_not_found', FAKE_REVIEW_LABEL=name, FAKE_REVIEW_CLOSE_FAIL='after')
                Path(str(self.log) + '.review-created').touch()
                args = ['complete', 'task1', '--status', status, '--commit-message', 'Update task content']
                self.cli(*args, ok=False)
                self.assertTrue(Path(str(self.log) + '.review-closed').exists())
                self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'review')
                self.assertNotIn('git_completion', self.cli('run', r['id']))
                self.env.pop('FAKE_REVIEW_CLOSE_FAIL')
                self.assertEqual(self.cli(*args)['status'], status)
                run = self.cli('run', r['id'])
                if status == 'done':
                    self.assertEqual(run['git_completion']['status'], 'completed')
                    if mode == 'main':
                        self.assertEqual((repo / 'example.txt').read_text(), 'task change')
                    else:
                        self.assertFalse(wt.exists())
                        self.assertEqual(self.git(self.root / 'origin.git', 'show', r['worktrees'][0]['branch'] + ':example.txt'), 'task change')
                else:
                    self.assertNotIn('git_completion', run)
                    self.assertEqual((wt / 'example.txt').read_text(), 'task change')
                self.assertEqual(run['cleanup']['workspace_status'], 'closed')
                self.assertEqual(sum(c[:2] == ['pane', 'close'] for c in self.calls()), 1)
                self.cli(*args)
                self.assertEqual(sum(c[:2] == ['pane', 'close'] for c in self.calls()), 1)

    def unregistered_reviewer(self, **extra):
        self.env.update(FAKE_REVIEW_SPLIT='1', FAKE_REVIEW_PID=str(os.getpid()),
                        FAKE_REVIEW_AGENT_ERROR='agent_not_found', FAKE_REVIEW_LABEL='reviewr')
        self.env.update(extra)
        Path(str(self.log) + '.review-created').touch()

    def test_complete_unregistered_reviewer_shell_after_agent_exit(self):
        self.review()
        self.unregistered_reviewer(FAKE_REVIEW_SHELL='1')
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')
        self.assertTrue(Path(str(self.log) + '.review-closed').exists())

    def test_complete_unregistered_reviewer_errors_are_not_absence(self):
        r = self.review()
        self.unregistered_reviewer()
        for code in ['timeout', 'permission_denied', 'pane_not_found', 'workspace_not_found']:
            with self.subTest(code=code):
                self.env['FAKE_REVIEW_AGENT_ERROR'] = code
                result = self.cli('complete', 'task1', ok=False)
                self.assertEqual(result['error_code'], code)
                self.assertFalse(Path(str(self.log) + '.review-closed').exists())
                self.assertNotIn('git_completion', self.cli('run', r['id']))
        self.env.pop('FAKE_REVIEW_AGENT_ERROR')
        for value in ['1', 'invalid-json']:
            self.env['FAKE_REVIEW_AGENT_EMPTY'] = value
            self.cli('complete', 'task1', ok=False)
            self.assertFalse(Path(str(self.log) + '.review-closed').exists())

    def test_complete_unregistered_reviewer_missing_agent_requires_exact_label(self):
        self.review()
        self.unregistered_reviewer()
        for label in ['', 'other', 'reviewr task1']:
            self.env['FAKE_REVIEW_LABEL'] = label
            self.cli('complete', 'task1', ok=False)
            self.assertFalse(Path(str(self.log) + '.review-closed').exists())
        self.env['FAKE_REVIEW_LABEL'] = 'reviewer'
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')

    def test_complete_unregistered_reviewer_revalidates_layout_before_close(self):
        self.review()
        self.unregistered_reviewer()
        for field in ['terminal_id', 'tab_id', 'label', 'disappear']:
            with self.subTest(field=field):
                Path(str(self.log) + '.review-list-count').unlink(missing_ok=True)
                self.env['FAKE_REVIEW_LAYOUT_CHANGE'] = field
                self.cli('complete', 'task1', ok=False)
                self.assertFalse(any(c[:2] == ['pane', 'close'] for c in self.calls()))
        self.env.pop('FAKE_REVIEW_LAYOUT_CHANGE')
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')

    def test_complete_unregistered_reviewer_missing_agent_retry_preserves_replacement(self):
        self.review()
        self.unregistered_reviewer(FAKE_REVIEW_CLOSE_FAIL='before')
        self.cli('complete', 'task1', ok=False)
        self.env.pop('FAKE_REVIEW_CLOSE_FAIL')
        self.env['FAKE_REVIEW_TERMINAL'] = 'replacement'
        self.cli('complete', 'task1', ok=False)
        self.assertFalse(Path(str(self.log) + '.review-closed').exists())
        self.env.pop('FAKE_REVIEW_TERMINAL')
        self.env['FAKE_REVIEW_MOVED'] = '1'
        self.cli('complete', 'task1', ok=False)
        self.assertFalse(Path(str(self.log) + '.review-closed').exists())

    def test_complete_unregistered_reviewer_protects_controller_and_other_run(self):
        r = self.review()
        self.unregistered_reviewer()
        self.env['HERDR_PANE_ID'] = 'w7:p4'
        self.cli('complete', 'task1', ok=False)
        self.env.pop('HERDR_PANE_ID')
        # A different active run owns the purported reviewer in another saved tab.
        other = {**r, 'id': 'run-foreign', 'pane': 'w7:p4', 'tab': 'w7:t9'}
        directory = self.root / 'runs' / other['id']; directory.mkdir()
        (directory / 'state.json').write_text(json.dumps(other))
        self.cli('complete', 'task1', ok=False)
        self.assertFalse(any(c[:2] == ['pane', 'close'] for c in self.calls()))

    def test_complete_unregistered_reviewer_missing_agent_git_failures_and_retry(self):
        for stage in ['commit', 'merge', 'push']:
            with self.subTest(stage=stage):
                if stage != 'commit':
                    self.tearDown(); self.setUp()
                repo, wt, r = self.code_review(remote=stage == 'push')
                self.unregistered_reviewer()
                hook = None
                if stage == 'commit':
                    hook = repo / '.git/hooks/pre-commit'
                elif stage == 'push':
                    hook = self.root / 'origin.git/hooks/pre-receive'
                else:
                    (repo / 'example.txt').write_text('parallel conflicting edit')
                    self.git(repo, 'add', '.')
                    self.git(repo, 'commit', '-m', 'Parallel conflicting change')
                if hook:
                    hook.write_text('#!/bin/sh\nexit 1\n'); hook.chmod(0o755)
                before = self.git(repo, 'rev-parse', 'HEAD')
                result = self.cli('complete', 'task1', '--commit-message', 'Update task content', ok=False)
                self.assertEqual(result['git_completion']['status'], 'failed')
                self.assertEqual(result['status'], 'review')
                self.assertTrue(wt.exists())
                self.assertEqual(self.git(repo, 'rev-parse', 'HEAD'), before)
                self.assertTrue(Path(str(self.log) + '.review-closed').exists())
                self.assertFalse(Path(str(self.log) + '.closed').exists())
                if hook:
                    hook.unlink()
                else:
                    self.assertEqual(self.git(repo, 'status', '--porcelain'), '')
                    self.git(repo, 'revert', '--no-edit', 'HEAD')
                self.assertEqual(self.cli('complete', 'task1', '--commit-message', 'Update task content')['status'], 'done')
                self.assertEqual(sum(c[:2] == ['pane', 'close'] for c in self.calls()), 1)

    def test_complete_unregistered_reviewer_does_not_close_foreign_or_replacement(self):
        self.review()
        self.env.update(FAKE_REVIEW_SPLIT='1', FAKE_REVIEW_PID=str(os.getpid()), FAKE_REVIEW_NAME='other')
        Path(str(self.log) + '.review-created').touch()
        self.cli('complete', 'task1', ok=False)
        self.assertFalse(Path(str(self.log) + '.review-closed').exists())
        self.env['FAKE_REVIEW_NAME'] = 'reviewr'
        self.env['FAKE_REVIEW_CLOSE_FAIL'] = 'before'
        self.cli('complete', 'task1', ok=False)
        self.env.pop('FAKE_REVIEW_CLOSE_FAIL')
        self.env['FAKE_REVIEW_TERMINAL'] = 'replacement'
        self.cli('complete', 'task1', ok=False)
        self.assertFalse(Path(str(self.log) + '.review-closed').exists())
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'review')
        self.env.pop('FAKE_REVIEW_TERMINAL')
        self.env['FAKE_REVIEW_MOVED'] = '1'
        self.cli('complete', 'task1', ok=False)
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'review')

    def test_agent_review_legacy_prepared_delivery(self):
        r, a = self.agent_review_changes()
        directory = self.root / "runs" / r["id"]
        state = json.loads((directory / "state.json").read_text())
        state.pop("result_revision")
        (directory / "state.json").write_text(json.dumps(state))
        history = json.loads((directory / "agent-review.json").read_text())
        old = history["attempts"][-1]
        frozen = json.loads(Path(a["snapshot"]).read_text())
        frozen["manifest"].pop("submission")
        old["version"] = frozen["version"] = hashlib.sha256(json.dumps(frozen["manifest"], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        old["result"]["version"] = old["version"]
        old.pop("submission")
        old["feedback_message"] = "task1: Старые подготовленные замечания"
        Path(a["snapshot"]).write_text(json.dumps(frozen))
        (directory / "agent-review.json").write_text(json.dumps(history))
        reply = self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--delivered", "--user-requested")
        self.assertNotEqual(reply.get("feedback_user_requested"), True)
        self.assertTrue(reply["feedback_migrated"])
        self.assertEqual(reply["feedback_message"], old["feedback_message"])
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "running")

    def test_user_authorization_preserves_legacy_automatic_return(self):
        r, a = self.agent_review_changes()
        history_file = self.root / 'runs' / r['id'] / 'agent-review.json'
        history = json.loads(history_file.read_text())
        history['attempts'][-1]['feedback_message'] = 'task1: Старые подготовленные замечания'
        history_file.write_text(json.dumps(history))
        self.cli('task-set', 'task1', '--status', 'ready', '--agent-review-policy', 'auto')
        resumed = self.cli('review-feedback', '--run', r['id'], '--id', a['id'], '--user-requested')
        self.assertNotEqual(resumed.get('feedback_user_requested'), True)
        self.assertTrue(resumed['continuation_user_requested_at'])
        self.assertEqual(resumed['feedback_message'], 'task1: Старые подготовленные замечания')
        current = self.start()
        report = self.root / 'legacy-continued.md'; report.write_text('## Состояние результата\n\nContinued')
        attempt = self.cli('finish', '--run', current['id'], '--report', str(report))['agent_review']
        self.cli('review-claim', '--run', current['id'], '--id', attempt['id'], '--actor', 'reviewer2')
        verdict = self.root / 'legacy-verdict.json'
        verdict.write_text(json.dumps(dict(version=attempt['version'], status='changes_requested', conclusion='Still broken',
                                           findings=['Fix again'], suggestions=[], evidence=['Reproduced'], limitations=[])))
        result = self.cli('review-conclude', '--run', current['id'], '--id', attempt['id'], '--actor', 'reviewer2', '--result', str(verdict))
        self.assertEqual(result['handoff']['action'], 'fix_findings')
        self.assertEqual(result['handoff']['automatic_returns_remaining'], 4)

    def test_agent_review_repairs_partial_run_task_write(self):
        r, a = self.agent_review_changes()
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"])
        task_file = self.root / "tasks/task1.json"
        task = json.loads(task_file.read_text())
        task['status'] = 'review'
        task_file.write_text(json.dumps(task))
        self.assertEqual(self.cli("run", r["id"])["status"], "running")
        self.cli("review-feedback", "--run", r["id"], "--id", a["id"])
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "running")

    def test_agent_review_no_code_lifecycle_and_feedback(self):
        r = self.review()
        before = len(self.calls())
        a = self.cli("review-request", "--run", r["id"])
        self.assertEqual(a["status"], "pending")
        self.assertEqual(self.cli("review-request", "--run", r["id"])["id"], a["id"])
        result = self.root / "verdict.json"
        def conclude(status, findings):
            result.write_text(json.dumps(dict(version=a["version"], status=status,
                conclusion="Проверено", findings=findings, suggestions=[], evidence=["Самостоятельная проверка"], limitations=[])))
            return self.cli("review-conclude", "--run", r["id"], "--id", a["id"], "--actor", "agent1", "--result", str(result))
        for cycle in range(6):
            self.cli("review-claim", "--run", r["id"], "--id", a["id"], "--actor", "agent1")
            self.cli("review-claim", "--run", r["id"], "--id", a["id"], "--actor", "other", ok=False)
            conclude("changes_requested", ["Исправить критерий"])
            if cycle == 5:
                self.cli("review-feedback", "--run", r["id"], "--id", a["id"], ok=False)
                break
            msg = self.cli("review-feedback", "--run", r["id"], "--id", a["id"])
            self.assertTrue(msg["feedback_message"].startswith("task1: "))
            (self.root / "runs" / r["id"] / "result.md").write_text("Изменено исполнителем до подтверждения")
            self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--delivered")
            self.cli("review-feedback", "--run", r["id"], "--id", a["id"], "--delivered")
            report = self.root / "new.md"
            report.write_text('## Состояние результата\n\n' + ("Исправление " + str(cycle)))
            self.cli("finish", "--run", r["id"], "--report", str(report))
            a = self.cli("review-request", "--run", r["id"])
        # Review itself never creates herdr tabs or changes the acceptance reviewer.
        self.assertFalse(any(x[:2] == ["tab", "create"] for x in self.calls()[before:]))
        self.assertEqual(self.cli("show", "tasks", "task1")["reviewer"], "user")

    def test_agent_review_expiry_staleness_and_policy(self):
        r = self.review()
        self.cli("task-set", "task1", "--agent-review-policy", "off")
        self.cli("review-request", "--run", r["id"], ok=False)
        self.cli("task-set", "task1", "--agent-review-policy", "manual")
        a = self.cli("review-request", "--run", r["id"])
        self.cli("review-claim", "--run", r["id"], "--id", a["id"], "--actor", "lost")
        f = self.root / "runs" / r["id"] / "agent-review.json"
        state = json.loads(f.read_text()); state["attempts"][-1]["deadline"] = "2000-01-01T00:00:00+00:00"
        f.write_text(json.dumps(state))
        before = f.read_bytes()
        compact = self.cli('run', r['id'], '--compact')['result_summary']
        self.assertEqual(compact['review']['status'], 'failed')
        self.assertIn('Истёк срок', compact['review']['error'])
        self.assertEqual(f.read_bytes(), before)
        self.assertEqual(self.cli("review-show", "--run", r["id"])["attempts"][-1]["status"], "failed")
        self.cli("review-request", "--run", r["id"], ok=False)
        b = self.cli("review-request", "--run", r["id"], "--user-requested")
        self.assertNotEqual(a["id"], b["id"])
        self.cli("review-claim", "--run", r["id"], "--id", a["id"], "--actor", "lost", ok=False)
        self.cli("review-claim", "--run", r["id"], "--id", b["id"], "--actor", "new")
        result = self.root / "verdict.json"
        result.write_text(json.dumps(dict(version=b["version"], status="passed", conclusion="OK",
            findings=[], suggestions=[], evidence=["Проверено"], limitations=[])))
        (self.root / "runs" / r["id"] / "result.md").write_text("changed")
        verdict = self.cli("review-conclude", "--run", r["id"], "--id", b["id"], "--actor", "new", "--result", str(result))
        self.assertEqual(verdict["status"], "failed")
        self.assertTrue(self.cli("review-show", "--run", r["id"])["attempts"][-1]["stale"])
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")

    def test_agent_review_code_dirty_untracked_and_passed(self):
        repo, wt, r = self.code_review()
        a = self.cli("review-request", "--run", r["id"])
        self.cli("review-claim", "--run", r["id"], "--id", a["id"], "--actor", "agent")
        result = self.root / "verdict.json"
        result.write_text(json.dumps(dict(version=a["version"], status="passed", conclusion="OK",
            findings=[], suggestions=[], evidence=["Тесты"], limitations=[])))
        self.assertEqual(self.cli("review-conclude", "--run", r["id"], "--id", a["id"], "--actor", "agent", "--result", str(result))["status"], "passed")
        self.assertFalse(self.cli("review-show", "--run", r["id"])["attempts"][-1]["stale"])
        self.assertEqual(self.cli('run', r['id'], '--compact')['result_summary']['review']['status'], 'passed')
        (wt / "new-file").write_text("untracked")
        self.assertTrue(self.cli("review-show", "--run", r["id"])["attempts"][-1]["stale"])
        self.assertEqual(self.cli('run', r['id'], '--compact')['result_summary']['review']['status'], 'stale')
        b = self.cli("review-request", "--run", r["id"])
        self.assertNotEqual(a["version"], b["version"])
        (wt / "new-file").write_text("dirty")
        self.cli("review-claim", "--run", r["id"], "--id", b["id"], "--actor", "agent", ok=False)

    def test_completed_review_remains_fresh_after_worktree_cleanup(self):
        repo, wt, r = self.code_review()
        self.cli('task-set', 'task1', '--agent-review-policy', 'auto')
        a = self.cli('review-request', '--run', r['id'])
        self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', 'agent')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='passed', conclusion='OK',
            findings=[], suggestions=[], evidence=['Checked'], limitations=[])))
        self.cli('review-conclude', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--result', str(verdict))
        self.cli('review-release', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--evidence', 'Finished')
        frozen = json.loads(Path(a['snapshot']).read_text())
        item = next(iter(frozen['manifest']['files'].values()))
        blob = Path(a['snapshot']).parent / item['blob']
        original = blob.read_bytes()
        blob.write_text('corrupt')
        self.cli('complete', 'task1', '--commit-message', 'Save task changes', ok=False)
        self.assertEqual(self.git(wt, 'rev-parse', 'HEAD'), self.git(repo, 'rev-parse', 'HEAD'))
        blob.write_bytes(original)
        self.cli('complete', 'task1', '--commit-message', 'Save task changes')
        self.assertFalse(wt.exists())
        view = self.cli('review-show', '--run', r['id'])
        self.assertFalse(view['attempts'][-1]['stale'])
        self.assertEqual(self.cli('run', r['id'], '--compact')['result_summary']['review']['status'], 'passed')
        self.assertEqual(view['handoff']['action'], 'present_result')
        self.cli('complete', 'task1')
        blob.write_text('corrupt')
        self.cli('review-show', '--run', r['id'], ok=False)
        summary = self.cli('run', r['id'], '--compact')['result_summary']
        self.assertEqual(summary['review']['status'], 'unknown')
        self.assertTrue(any(b['source'] == 'agent-review.json' for b in summary['blockers']))

    def test_review_show_reports_missing_active_worktree(self):
        repo, wt, r = self.code_review()
        self.cli('review-request', '--run', r['id'])
        self.git(repo, 'worktree', 'remove', '--force', str(wt))
        self.cli('review-show', '--run', r['id'], ok=False)

    def test_completed_no_code_review_and_legacy_limit(self):
        r = self.review()
        self.cli('task-set', 'task1', '--agent-review-policy', 'auto')
        a = self.cli('review-request', '--run', r['id'])
        self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', 'agent')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='passed', conclusion='OK',
            findings=[], suggestions=[], evidence=['Checked'], limitations=[])))
        self.cli('review-conclude', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--result', str(verdict))
        self.cli('review-release', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--evidence', 'Finished')
        self.cli('complete', 'task1')
        self.assertFalse(self.cli('review-show', '--run', r['id'])['attempts'][-1]['stale'])
        state_file = self.root / 'runs' / r['id'] / 'state.json'
        state = json.loads(state_file.read_text()); state.pop('accepted_review')
        state_file.write_text(json.dumps(state))
        error = self.cli('review-show', '--run', r['id'], ok=False)
        self.assertIn('legacy', error['error'])
        summary = self.cli('run', r['id'], '--compact')['result_summary']
        self.assertEqual(summary['review']['status'], 'unknown')
        self.assertIn('legacy', summary['review']['error'])

    def test_completed_manual_review_remains_available(self):
        repo, wt, r = self.code_review()
        a = self.cli('review-request', '--run', r['id'])
        self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', 'agent')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='passed', conclusion='OK',
            findings=[], suggestions=[], evidence=['Checked'], limitations=[])))
        self.cli('review-conclude', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--result', str(verdict))
        self.cli('review-release', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--evidence', 'Finished')
        self.cli('complete', 'task1', '--commit-message', 'Save task changes')
        self.assertFalse(self.cli('review-show', '--run', r['id'])['attempts'][-1]['stale'])

    def test_manual_publish_reports_corrupt_review(self):
        repo, wt, r = self.code_review()
        a = self.cli('review-request', '--run', r['id'])
        self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', 'agent')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='passed', conclusion='OK',
            findings=[], suggestions=[], evidence=['Checked'], limitations=[])))
        self.cli('review-conclude', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--result', str(verdict))
        frozen = json.loads(Path(a['snapshot']).read_text())
        item = next(iter(frozen['manifest']['files'].values()))
        (Path(a['snapshot']).parent / item['blob']).write_text('corrupt')
        error = self.cli('git-publish', 'task1', '--commit-message', 'Save task changes', ok=False)
        self.assertIn('blob', error['error'])
        self.assertEqual(self.git(wt, 'rev-parse', 'HEAD'), self.git(repo, 'rev-parse', 'HEAD'))

    def test_published_review_remains_fresh_until_content_changes(self):
        repo, wt, r = self.code_review()
        self.cli('task-set', 'task1', '--agent-review-policy', 'auto')
        a = self.cli('review-request', '--run', r['id'])
        self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', 'agent')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='passed', conclusion='OK',
            findings=[], suggestions=[], evidence=['Checked'], limitations=[])))
        self.cli('review-conclude', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--result', str(verdict))
        self.cli('git-publish', 'task1', '--commit-message', 'Save task changes')
        self.assertFalse(self.cli('review-show', '--run', r['id'])['attempts'][-1]['stale'])
        (wt / 'added.txt').write_text('changed')
        self.assertTrue(self.cli('review-show', '--run', r['id'])['attempts'][-1]['stale'])
        self.cli('complete', 'task1', '--commit-message', 'Save further changes', ok=False)

    def test_auto_complete_retries_failed_push(self):
        repo, wt, r = self.code_review(remote=True)
        self.cli('task-set', 'task1', '--agent-review-policy', 'auto')
        a = self.cli('review-request', '--run', r['id'])
        self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', 'agent')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='passed', conclusion='OK',
            findings=[], suggestions=[], evidence=['Checked'], limitations=[])))
        self.cli('review-conclude', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--result', str(verdict))
        self.cli('review-release', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--evidence', 'Finished')
        hook = self.root / 'origin.git/hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n'); hook.chmod(0o755)
        self.cli('complete', 'task1', '--commit-message', 'Save task changes', ok=False)
        hook.unlink()
        self.cli('complete', 'task1')
        self.assertFalse(self.cli('review-show', '--run', r['id'])['attempts'][-1]['stale'])

    def test_corrupt_passed_review_blocks_show_and_cleanup_retry(self):
        repo, wt, r = self.code_review()
        self.cli('task-set', 'task1', '--agent-review-policy', 'auto')
        a = self.cli('review-request', '--run', r['id'])
        self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', 'agent')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='passed', conclusion='OK',
            findings=[], suggestions=[], evidence=['Checked'], limitations=[])))
        self.cli('review-conclude', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--result', str(verdict))
        self.cli('review-release', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--evidence', 'Finished')
        failure = self.fail_worktree_remove(wt)
        self.cli('complete', 'task1', '--commit-message', 'Save task changes', ok=False)
        frozen = json.loads(Path(a['snapshot']).read_text())
        item = next(iter(frozen['manifest']['files'].values()))
        (Path(a['snapshot']).parent / item['blob']).write_text('corrupt')
        self.cli('review-show', '--run', r['id'], ok=False)
        failure.unlink()
        self.cli('complete', 'task1', ok=False)
        self.assertTrue(wt.exists())
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'review')

    def test_manual_changed_after_publish_has_no_old_review_binding(self):
        repo, wt, r = self.code_review()
        a = self.cli('review-request', '--run', r['id'])
        self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', 'agent')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='passed', conclusion='OK',
            findings=[], suggestions=[], evidence=['Checked'], limitations=[])))
        self.cli('review-conclude', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--result', str(verdict))
        self.cli('review-release', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--evidence', 'Finished')
        self.cli('git-publish', 'task1', '--commit-message', 'Save task changes')
        (wt / 'added.txt').write_text('new version')
        self.assertTrue(self.cli('review-show', '--run', r['id'])['attempts'][-1]['stale'])
        self.cli('git-publish', 'task1', '--commit-message', 'Save new content')
        self.assertTrue(self.cli('review-show', '--run', r['id'])['attempts'][-1]['stale'])
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')
        self.assertIn('legacy', self.cli('review-show', '--run', r['id'], ok=False)['error'])

    def test_review_mutable_inputs_rejected_before_pending(self):
        r = self.review()
        directory = self.root / 'runs' / r['id']
        names = ('state.json', 'agent-review.json', 'launcher.log', 'completion-request.json',
                 'completion-request.log', 'git-completion.json', 'worktree-cleanup.json', 'git-completion.md',
                 'reviewer-pane-cleanup.json', 'workflow-temp.json', 'agent-review-error.json')
        alias = self.root / 'run-alias'; alias.symlink_to(directory, target_is_directory=True)
        for name in names:
            for path in (directory / name, alias / name,
                         directory / '..' / r['id'] / name,
                         Path(os.path.relpath(directory / name))):
                with self.subTest(path=path):
                    error = self.cli('review-request', '--run', r['id'],
                                     '--artifact', str(path), ok=False)['error']
                    self.assertIn(str(directory / name), error)
                    self.assertIn('неизменяемую копию', error)
                    self.assertFalse((directory / 'agent-review.json').exists())
                    self.assertFalse((directory / 'reviews').exists())
        for path in (directory, directory.parent):
            error = self.cli('review-request', '--run', r['id'],
                             '--artifact', str(path), ok=False)['error']
            self.assertIn(str(directory / 'state.json'), error)
        self.create('auto', '--agent-review-policy', 'auto')
        auto = self.start('auto')
        auto_dir = self.root / 'runs' / auto['id']
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nSaved result')
        error = self.cli('finish', '--run', auto['id'], '--report', str(report),
                         '--artifact', str(auto_dir), ok=False)['error']
        self.assertIn(str(auto_dir / 'state.json'), error)
        self.assertEqual(self.cli('run', auto['id'])['status'], 'running')
        self.assertEqual((auto_dir / 'result.md').read_text(), '## Состояние результата\n\nSaved result')
        self.assertFalse((auto_dir / 'agent-review.json').exists())
        self.assertFalse((auto_dir / 'reviews').exists())
        fixed = self.root / 'git-completion.json'; fixed.write_text('Frozen evidence')
        out = self.cli('finish', '--run', auto['id'], '--report', str(report), '--artifact', str(fixed))
        self.assertEqual(out['agent_review']['status'], 'pending')
        self.assertEqual(out['agent_review']['id'], self.cli('review-request', '--run', auto['id'])['id'])

    def test_review_mutable_request_preserves_candidate_and_partial_failure(self):
        r = self.review()
        directory = self.root / 'runs' / r['id']
        before = (directory / 'state.json').read_bytes()
        bad = directory / 'git-completion.json'
        for _ in range(2):
            error = self.cli('review-request', '--run', r['id'], '--artifact', str(bad), ok=False)
            self.assertIn(str(bad), error['error'])
            self.assertEqual((directory / 'state.json').read_bytes(), before)
            self.assertFalse((directory / 'agent-review.json').exists())
        missing = directory / 'missing' / '..'
        self.cli('review-request', '--run', r['id'], '--artifact', str(missing), ok=False)
        # The existing generic missing-file behavior persists its input; restore the fixture.
        state = json.loads((directory / 'state.json').read_text()); state['review_artifacts'] = []
        (directory / 'state.json').write_text(json.dumps(state))
        frozen = self.root / 'evidence' / 'git-completion.json'
        frozen.parent.mkdir(); frozen.write_text('Historical publication')
        history = directory / 'agent-review.json'
        blocker = directory / 'reviews'; blocker.write_text('Block snapshot writes')
        self.cli('review-request', '--run', r['id'], '--artifact', str(frozen.parent), ok=False)
        self.assertEqual((directory / 'result.md').read_text(), '## Состояние результата\n\nПроверенный результат')
        self.assertFalse(history.exists())
        blocker.unlink()
        a = self.cli('review-request', '--run', r['id'])
        self.assertEqual(a['id'], self.cli('review-request', '--run', r['id'])['id'])
        self.assertEqual(len(json.loads(history.read_text())['attempts']), 1)
        error = self.cli('review-request', '--run', r['id'], '--artifact', str(bad), ok=False)
        self.assertIn(str(bad), error['error'])
        self.assertEqual(a['id'], self.cli('review-request', '--run', r['id'])['id'])
        self.cli('review-read', '--run', r['id'], '--id', a['id'])
        frozen.write_text('Real change')
        self.assertTrue(self.cli('review-show', '--run', r['id'])['attempts'][-1]['stale'])

    def test_review_mutable_symlinks_frozen_copy_and_complete(self):
        repo, wt, r = self.code_review()
        self.cli('task-set', 'task1', '--agent-review-policy', 'auto')
        directory = self.root / 'runs' / r['id']
        frozen = self.root / 'evidence' / 'git-completion.json'
        frozen.parent.mkdir(); frozen.write_text('Historical publication')
        file_link = self.root / 'service-link'; file_link.symlink_to(directory / 'state.json')
        dir_link = self.root / 'run-link'; dir_link.symlink_to(directory, target_is_directory=True)
        a = self.cli('review-request', '--run', r['id'], '--artifact', str(frozen.parent),
                     '--artifact', str(file_link), '--artifact', str(dir_link))
        files = self.cli('review-read', '--run', r['id'], '--id', a['id'], '--section', 'files')
        self.assertEqual(files[str(file_link)]['kind'], 'symlink')
        self.assertEqual(files[str(dir_link)]['kind'], 'symlink')
        self.assertNotIn(str(directory / 'state.json'), files)
        self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', 'agent')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='passed', conclusion='OK',
            findings=[], suggestions=[], evidence=['Checked'], limitations=[])))
        self.cli('review-conclude', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--result', str(verdict))
        self.cli('review-release', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--evidence', 'Finished')
        self.assertFalse(self.cli('review-show', '--run', r['id'])['attempts'][-1]['stale'])
        frozen.write_text('Real change')
        self.cli('complete', 'task1', '--commit-message', 'Save task changes', ok=False)
        self.assertTrue(wt.exists())
        frozen.write_text('Historical publication')
        self.cli('complete', 'task1', '--commit-message', 'Save task changes')
        self.assertFalse(self.cli('review-show', '--run', r['id'])['attempts'][-1]['stale'])
        self.assertTrue((directory / 'git-completion.json').exists())
        self.assertTrue((directory / 'worktree-cleanup.json').exists())
        self.assertEqual((repo / 'added.txt').read_text(), 'task artifact')

    def test_review_mutable_completion_log_and_background_retry(self):
        repo, wt, r = self.code_review(remote=True)
        self.cli('task-set', 'task1', '--agent-review-policy', 'auto')
        directory = self.root / 'runs' / r['id']
        service = directory / 'completion-request.log'; service.write_text('Prior output')
        error = self.cli('review-request', '--run', r['id'], '--artifact', str(service), ok=False)['error']
        self.assertIn(str(service), error)
        self.assertFalse((directory / 'agent-review.json').exists())
        frozen = self.root / 'completion-request.log'; frozen.write_text(service.read_text())
        a = self.cli('review-request', '--run', r['id'], '--artifact', str(frozen))
        self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', 'agent')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='passed', conclusion='OK',
            findings=[], suggestions=[], evidence=['Checked'], limitations=[])))
        self.cli('review-conclude', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--result', str(verdict))
        self.cli('review-release', '--run', r['id'], '--id', a['id'], '--actor', 'agent', '--evidence', 'Finished')
        hook = self.root / 'origin.git/hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n'); hook.chmod(0o755)
        self.env['HERDR_PANE_ID'] = 'w7:p1'
        self.assertEqual(self.cli('complete', 'task1', '--commit-message', 'Save task changes')['status'],
                         'completion_requested')
        self.wait_completion(r, 'failed')
        deadline = time.monotonic() + 3
        while service.read_text() == 'Prior output' and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertNotEqual(service.read_text(), 'Prior output')
        self.assertEqual(frozen.read_text(), 'Prior output')
        self.assertTrue(wt.exists())
        hook.unlink(); del self.env['HERDR_PANE_ID']
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')
        self.assertFalse(wt.exists())
        self.assertFalse(self.cli('review-show', '--run', r['id'])['attempts'][-1]['stale'])

    def test_review_mutable_launcher_log_during_finish(self):
        self.create('task1', '--agent-review-policy', 'auto')
        gate = self.root / 'start-gate'
        self.addCleanup(gate.touch)
        self.env['FAKE_START_GATE'] = str(gate)
        run = self.cli('start', 'task1')['run']
        deadline = time.monotonic() + 3
        while not gate.with_suffix('.entered').exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        directory = self.root / 'runs' / run
        service = directory / 'launcher.log'
        original = service.read_bytes()
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nQuick worker finished')
        error = self.cli('finish', '--run', run, '--report', str(report),
                         '--artifact', str(service), ok=False)['error']
        self.assertIn(str(service), error)
        self.assertEqual(self.cli('run', run)['status'], 'launching')
        self.assertEqual((directory / 'result.md').read_text(), '## Состояние результата\n\nQuick worker finished')
        self.assertFalse((directory / 'agent-review.json').exists())
        frozen = self.root / 'launcher.log'; frozen.write_bytes(original)
        a = self.cli('finish', '--run', run, '--report', str(report),
                     '--artifact', str(frozen))['agent_review']
        self.assertEqual(a['id'], self.cli('review-request', '--run', run)['id'])
        self.cli('review-claim', '--run', run, '--id', a['id'], '--actor', 'agent')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='passed', conclusion='OK',
            findings=[], suggestions=[], evidence=['Checked'], limitations=[])))
        self.cli('review-conclude', '--run', run, '--id', a['id'], '--actor', 'agent', '--result', str(verdict))
        self.cli('review-release', '--run', run, '--id', a['id'], '--actor', 'agent', '--evidence', 'Finished')
        gate.touch(); self.wait_launcher(run)
        self.assertNotEqual(service.read_bytes(), original)
        self.assertEqual(frozen.read_bytes(), original)
        self.assertFalse(self.cli('review-show', '--run', run)['attempts'][-1]['stale'])
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')
        self.assertFalse(self.cli('review-show', '--run', run)['attempts'][-1]['stale'])

    def test_review_mutable_manual_finish_and_saved_legacy_inputs(self):
        self.create('task1', '--agent-review-policy', 'manual')
        r = self.start()
        directory = self.root / 'runs' / r['id']
        # Even a final symlink at the service location will be replaced by CLI writes.
        service = directory / 'git-completion.json'
        target = self.root / 'target.json'; target.write_text('{}')
        service.symlink_to(target)
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nSaved result')
        error = self.cli('finish', '--run', r['id'], '--report', str(report),
                         '--artifact', str(service), ok=False)['error']
        self.assertIn(str(service), error)
        self.assertEqual((directory / 'result.md').read_text(), '## Состояние результата\n\nSaved result')
        self.assertEqual(self.cli('run', r['id'])['status'], 'running')
        self.assertFalse((directory / 'agent-review.json').exists())
        self.cli('finish', '--run', r['id'], '--report', str(report))
        # Legacy persisted inputs still pass through the same validation on request.
        state_file = directory / 'state.json'
        state = json.loads(state_file.read_text()); state['review_artifacts'] = [str(service)]
        state_file.write_text(json.dumps(state))
        self.assertIn(str(service), self.cli('review-request', '--run', r['id'], ok=False)['error'])
        self.assertFalse((directory / 'agent-review.json').exists())

    def test_agent_review_stale_pending_and_symlink(self):
        self.create()
        r = self.start()
        target = self.root / "target.txt"; target.write_text("outside")
        link = self.root / "artifact-link"; link.symlink_to(target)
        report = self.root / "report.md"; report.write_text('## Состояние результата\n\nОтчёт')
        self.cli("finish", "--run", r["id"], "--report", str(report), "--artifact", str(link))
        a = self.cli("review-request", "--run", r["id"])
        snapshot = json.loads(Path(a["snapshot"]).read_text())
        self.assertEqual(snapshot["manifest"]["files"][str(link)]["kind"], "symlink")
        self.assertNotIn(str(target), snapshot["manifest"]["files"])
        link.unlink(); link.symlink_to(self.root / "different")
        b = self.cli("review-request", "--run", r["id"])
        self.assertNotEqual(a["id"], b["id"])
        self.assertNotEqual(a["version"], b["version"])
        attempts = self.cli("review-show", "--run", r["id"])["attempts"]
        self.assertEqual(attempts[0]["status"], "failed")
        self.assertTrue(attempts[0]["stale"])

    def test_agent_review_corruption_and_late_artifacts(self):
        r = self.review()
        artifact = self.root / "late.txt"; artifact.write_text("result")
        a = self.cli("review-request", "--run", r["id"], "--artifact", str(artifact))
        frozen = json.loads(Path(a["snapshot"]).read_text())
        item = frozen["manifest"]["files"][str(artifact)]
        (Path(a["snapshot"]).parent / item["blob"]).write_text("tampered")
        self.cli("review-claim", "--run", r["id"], "--id", a["id"], "--actor", "agent", ok=False)
        self.assertEqual(self.cli("review-show", "--run", r["id"])["attempts"][-1]["status"], "failed")
        b = self.cli("review-request", "--run", r["id"], "--user-requested")
        self.assertNotEqual(a["id"], b["id"])

    def test_task_create_review_defaults_and_explicit_exceptions(self):
        for key, extra, expected in [('default', (), 'auto'),
                                     ('manual', ('--agent-review-policy', 'manual'), 'manual'),
                                     ('off', ('--agent-review-policy', 'off'), 'off')]:
            task = self.create(key, *extra)
            self.assertEqual(task['agent_review_policy'], expected)
            self.assertEqual(task['reviewer'], 'user')

    def test_legacy_missing_review_policy_stays_manual(self):
        self.create('task1')
        path = self.root / 'tasks/task1.json'
        task = json.loads(path.read_text()); task.pop('agent_review_policy'); path.write_text(json.dumps(task))
        r = self.start()
        self.assertIn('manual', (self.root / 'runs' / r['id'] / 'assignment.md').read_text())
        report = self.root / 'legacy-report.md'; report.write_text('## Состояние результата\n\nLegacy result')
        out = self.cli('finish', '--run', r['id'], '--report', str(report))
        self.assertIsNone(out['agent_review'])
        self.assertNotIn('agent_review_policy', json.loads(path.read_text()))
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'review')

    def test_agent_review_auto_finish_artifacts(self):
        self.create("task1", "--agent-review-policy", "auto")
        r = self.start()
        artifact = self.root / "artifact.txt"; artifact.write_text("actual result")
        report = self.root / "report.md"; report.write_text('## Состояние результата\n\nОтчёт')
        out = self.cli("finish", "--run", r["id"], "--report", str(report), "--artifact", str(artifact))
        self.assertEqual(out["agent_review"]["status"], "pending")
        snap = json.loads(Path(out["agent_review"]["snapshot"]).read_text())
        self.assertIn(str(artifact), snap["manifest"]["files"])
        artifact.write_text("changed")
        self.assertTrue(self.cli("review-show", "--run", r["id"])["attempts"][-1]["stale"])

    def test_auto_review_late_artifact_replaces_finish_attempt(self):
        self.create('task1', '--agent-review-policy', 'auto')
        run = self.start()
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nОтчёт')
        first = self.cli('finish', '--run', run['id'], '--report', str(report))['agent_review']
        artifact = self.root / 'artifact.txt'; artifact.write_text('Результат')
        current = self.cli('review-request', '--run', run['id'], '--artifact', str(artifact))
        self.assertNotEqual(first['id'], current['id'])
        self.cli('review-claim', '--run', run['id'], '--id', current['id'], '--actor', 'reviewer')
        entry = self.cli('review-read', '--run', run['id'], '--id', current['id'], '--section', 'files')
        self.assertIn(str(artifact), entry)

    def test_auto_review_handoff_waits_for_independent_verdict(self):
        self.create('task1')
        r = self.start()
        assignment = (self.root / 'runs' / r['id'] / 'assignment.md').read_text()
        for value in ('Проверить', 'Проверки проходят', 'Проект: lab (', r['id'],
                      'docs/worker.md', '--state-root', '--bindings-root'):
            self.assertIn(value, assignment)
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nReady for review')
        out = self.cli('finish', '--run', r['id'], '--report', str(report))
        self.assertEqual(out['handoff']['action'], 'run_independent_review')
        self.assertFalse(out['handoff']['ready_for_user'])
        notices = self.cli('notifications')
        self.assertFalse(any(n['title'].startswith('Готово к приёмке') for n in notices))
        a = out['agent_review']
        packet = Path(a['packet']).read_text()
        for required in ('review-read', r['id'], a['id'], 'task.goal', 'task.acceptance',
                         'version', 'evidence', 'failed', 'complete'):
            self.assertIn(required, packet)
        self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', 'fresh-reviewer')
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status='passed', conclusion='Checked',
                                          findings=[], suggestions=[], evidence=['Independent check'], limitations=[])))
        out = self.cli('review-conclude', '--run', r['id'], '--id', a['id'],
                       '--actor', 'fresh-reviewer', '--result', str(verdict))
        self.assertTrue(out['handoff']['ready_for_user'])
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'review')
        self.assertEqual(self.cli('show', 'tasks', 'task1')['reviewer'], 'user')
        self.assertEqual(sum(n['title'].startswith('Готово к приёмке') for n in self.cli('notifications')), 1)

    def test_auto_review_failed_and_exhausted_cycles_never_report_ready(self):
        self.create('task1', '--agent-review-policy', 'auto')
        r = self.start()
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nReview this')
        for cycle in range(7):
            a = self.cli('finish', '--run', r['id'], '--report', str(report))['agent_review']
            self.cli('review-claim', '--run', r['id'], '--id', a['id'], '--actor', f'reviewer-{cycle}')
            verdict = self.root / 'verdict.json'
            verdict.write_text(json.dumps(dict(version=a['version'], status='changes_requested', conclusion='Fix',
                                              findings=['Fix actual defect'], suggestions=[], evidence=['Reproduced'], limitations=[])))
            out = self.cli('review-conclude', '--run', r['id'], '--id', a['id'],
                           '--actor', f'reviewer-{cycle}', '--result', str(verdict))
            self.assertFalse(out['handoff']['ready_for_user'])
            self.assertEqual(out['handoff']['action'], 'fix_findings' if cycle < 5 else 'ask_user')
            self.assertEqual(out['handoff']['automatic_returns_remaining'], max(0, 5 - cycle))
            if cycle < 5:
                self.cli('review-feedback', '--run', r['id'], '--id', a['id'])
                self.cli('review-feedback', '--run', r['id'], '--id', a['id'], '--delivered')
                self.cli('review-feedback', '--run', r['id'], '--id', a['id'], '--delivered')
            else:
                self.assertIn('один цикл', out['handoff']['next'])
                self.cli('review-feedback', '--run', r['id'], '--id', a['id'], ok=False)
                self.assertEqual(self.cli('run', r['id'])['status'], 'review')
                if cycle == 5:
                    allowed = self.cli('review-feedback', '--run', r['id'], '--id', a['id'], '--user-requested')
                    self.assertTrue(allowed['feedback_user_requested'])
        self.assertFalse(any(n['title'].startswith('Готово к приёмке') for n in self.cli('notifications')))

    def test_auto_review_snapshot_failure_is_visible_without_ready_notice(self):
        self.create('task1', '--agent-review-policy', 'auto')
        r = self.start()
        report = self.root / 'report.md'; report.write_text('## Состояние результата\n\nReview this')
        out = self.cli('finish', '--run', r['id'], '--report', str(report),
                       '--artifact', str(self.root / 'missing'))
        self.assertEqual(out['agent_review']['status'], 'failed')
        self.assertEqual(out['handoff']['action'], 'report_review_failure')
        self.assertFalse(out['handoff']['ready_for_user'])
        self.assertTrue((self.root / 'runs' / r['id'] / 'agent-review-error.json').exists())
        compact = self.cli('run', r['id'], '--compact')['result_summary']
        self.assertEqual(compact['review']['status'], 'unknown')
        self.assertIn('Не удалось запросить ревью', compact['review']['error'])
        notices = self.cli('notifications')
        self.assertTrue(any(n['title'].startswith('Сбой агентского ревью') for n in notices))
        self.assertFalse(any(n['title'].startswith('Готово к приёмке') for n in notices))

    def test_compact_review_snapshot_failure_uses_current_submission(self):
        r, previous = self.agent_review_changes()
        self.cli('task-set', 'task1', '--agent-review-policy', 'auto')
        self.cli('review-feedback', '--run', r['id'], '--id', previous['id'])
        self.cli('review-feedback', '--run', r['id'], '--id', previous['id'], '--delivered')
        report = self.root / 'fixed.md'
        report.write_text('## Состояние результата\n\nFixed result')
        artifact = self.root / 'missing-artifact'
        finished = self.cli('finish', '--run', r['id'], '--report', str(report), '--artifact', str(artifact))
        self.assertEqual(finished['handoff']['action'], 'report_review_failure')
        error_file = self.root / 'runs' / r['id'] / 'agent-review-error.json'
        error = json.loads(error_file.read_text())
        self.assertEqual(error['submission'], previous['submission'] + 1)
        summary = self.cli('run', r['id'], '--compact')['result_summary']
        self.assertEqual(summary['review']['status'], 'unknown')
        self.assertIn('Не удалось запросить ревью текущей сдачи', summary['review']['error'])
        self.assertNotIn('Исправить ошибку', json.dumps(summary, ensure_ascii=False))
        legacy = dict(error)
        legacy.pop('submission')
        error_file.write_text(json.dumps(legacy))
        summary = self.cli('run', r['id'], '--compact')['result_summary']
        self.assertEqual(summary['review']['status'], 'unknown')
        self.assertIn('legacy', summary['review']['error'])
        old_error = dict(error, submission=previous['submission'])
        error_file.write_text(json.dumps(old_error))
        summary = self.cli('run', r['id'], '--compact')['result_summary']
        self.assertEqual(summary['review']['status'], 'unknown')
        self.assertIn('Нет подтверждённой попытки', summary['review']['error'])
        error_file.write_text(json.dumps(error))
        artifact.write_text('Now available')
        current = self.cli('review-request', '--run', r['id'])
        self.assertEqual(current['submission'], error['submission'])
        summary = self.cli('run', r['id'], '--compact')['result_summary']
        self.assertEqual(summary['review']['status'], 'pending')
        self.assertIsNone(summary['review']['error'])

    def test_execution_profiles_reach_codex_and_run(self):
        cases = (("research", "normal", "fixture-analysis", "medium"),
                 ("research", "complex", "fixture-analysis", "high"),
                 ("planning", "complex", "fixture-analysis", "high"),
                 ("reasoning", "normal", "fixture-analysis", "medium"),
                 ("implementation", "complex", "fixture-implementation", "medium"))
        for index, (kind, complexity, model, effort) in enumerate(cases):
            with self.subTest(kind=kind, complexity=complexity):
                key = "profile" + str(index)
                task = self.create(key, "--task-kind", kind, "--complexity", complexity)
                self.assertEqual((task["model"], task["reasoning_effort"]), (model, effort))
                run = self.start(key)
                self.assertEqual((run["model"], run["reasoning_effort"]), (model, effort))
                agent = [c for c in self.calls() if c[:2] == ["agent", "start"]][-1]
                codex_args = agent[agent.index("--") + 1:]
                self.assertEqual(codex_args[codex_args.index("--model") + 1], model)
                self.assertIn("model_reasoning_effort=" + effort, codex_args)

    def test_profile_change_and_legacy_research_with_code(self):
        self.create()
        updated = self.cli("task-set", "task1", "--task-kind", "research", "--complexity", "complex")
        self.assertEqual((updated["model"], updated["reasoning_effort"]), ("fixture-analysis", "high"))
        updated = self.cli("task-set", "task1", "--task-kind", "implementation")
        self.assertEqual((updated["model"], updated["reasoning_effort"]), ("fixture-implementation", "medium"))
        file = self.root / "tasks/task1.json"
        legacy = json.loads(file.read_text())
        for field in ("task_kind", "complexity", "model", "reasoning_effort"):
            legacy.pop(field)
        legacy.update(title="Исследовать модели и обвязки", code=True)
        file.write_text(json.dumps(legacy))
        # Editing a legacy record resolves its purpose even when it requires code.
        updated = self.cli("task-set", "task1", "--complexity", "complex")
        self.assertEqual((updated["model"], updated["reasoning_effort"]), ("fixture-analysis", "high"))

    def test_legacy_profile_is_selected_at_launch(self):
        self.create()
        file = self.root / "tasks/task1.json"
        legacy = json.loads(file.read_text())
        for field in ("task_kind", "complexity", "model", "reasoning_effort"):
            legacy.pop(field)
        legacy["title"] = "Исследовать распределение ресурсов"
        file.write_text(json.dumps(legacy))
        run = self.start()
        self.assertEqual((run["model"], run["reasoning_effort"]), ("fixture-analysis", "medium"))
        task = self.cli("show", "tasks", "task1")
        self.assertEqual(task["model"], "fixture-analysis")

    def test_open_multiple_tasks_returns_summary_and_copies_plan(self):
        self.create("task1")
        self.create("task2")
        plan = self.root / "tasks/task1/plan.md"
        plan.parent.mkdir(parents=True)
        plan.write_text("Сохранённый план")
        results = self.cli("open", "task1", "task2", "task1")
        self.assertEqual([r["task"] for r in results], ["task1", "task2"])
        for result in results:
            self.assertEqual(result["action"], "preparing")
            self.assertEqual(result["run_status"], "launching")
            self.assertEqual(result["goal"], "Проверить")
            self.wait_run(result["run"])
        self.assertEqual(Path(results[0]["plan"]).read_text(), "Сохранённый план")
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 2)

    def test_doctor_distinguishes_missing_and_nonexecutable_transport(self):
        config = Path(self.env['CONTROL_PLANE_CONFIG'])
        original = json.loads(config.read_text())
        bindings = self.root / 'bindings'
        bindings.mkdir(exist_ok=True)
        for adapter, name in [('herdr-codex', 'herdr'), ('hc-codex', 'hc')]:
            path = bindings / name
            (bindings / 'runtime.json').write_text(json.dumps({name + '_executable': str(path)}))
            config.write_text(json.dumps(dict(original, adapter=adapter)))
            self.assertFalse(self.cli('doctor')[str(path)]['found'])
            path.touch(mode=0o644)
            error = self.cli('doctor', ok=False)
            self.assertEqual(error['error_code'], 'panel_error')
            self.assertIn(str(path), error['error'])

    def test_missing_transport_preserves_task_and_allows_retry(self):
        self.create()
        config = Path(self.env['CONTROL_PLANE_CONFIG'])
        original = json.loads(config.read_text())
        empty = dict(self.env, PATH=str(self.root / 'empty'))
        for adapter, transport in [('herdr-codex', 'herdr'), ('hc-codex', 'hc')]:
            config.write_text(json.dumps(dict(original, adapter=adapter)))
            doctor = self.cli('doctor', env=empty)
            for name in (transport, 'codex'):
                self.assertFalse(doctor[name]['found'])
                self.assertIn(name, doctor[name]['next_action'])
            error, = self.cli('open', 'task1', env=empty, ok=False)
            self.assertEqual(error['error_code'], 'panel_error')
            self.assertEqual(error['adapter'], adapter)
            self.assertIn(transport, error['error'])
            self.assertIn('doctor', error['next_action'])
            self.assertIsNone(error['active_run'])
            task, = self.cli('tasks')
            self.assertEqual(task['status'], 'backlog')
            self.assertIsNone(task['active_run'])

        config.write_text(json.dumps(original))
        # The server can start its own agent even if the manager cannot see it.
        (self.root / 'bin/python3').symlink_to(sys.executable)
        self.env['PATH'] = str(self.root / 'bin')
        result, = self.cli('open', 'task1')
        self.assertIn(self.env.get('FAKE_KIND', 'codex'), result['warning'])
        run = result['run']
        self.wait_run(run)
        self.wait_launcher(run)
        error, = self.cli('open', 'task1', env=empty, ok=False)
        self.assertEqual(error['run'], run)
        self.assertEqual(error['active_run'], run)
        self.assertEqual(error['run_status'], 'running')
        self.assertNotIn('повторите open', error['next_action'])
        self.env.update(FAKE_LIVE='1', FAKE_AUTO_ASSIGNMENT='1')
        self.assertEqual(self.cli('open', 'task1')[0]['run'], run)
        self.assertEqual(len([c for c in self.calls() if c[:2] == ['agent', 'start']]), 1)

    def test_open_live_executor_is_idempotent(self):
        self.create()
        run = self.start()
        self.env.update(FAKE_LIVE="1", FAKE_AUTO_ASSIGNMENT="1")
        for _ in range(2):
            result = self.cli("open", "task1")[0]
            self.assertEqual(result["action"], "existing")
            self.assertEqual(result["run"], run["id"])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)
        self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in self.calls()))

    def test_open_reuses_active_preparer(self):
        self.create()
        self.env["FAKE_DELAY"] = "0.4"
        first = self.cli("open", "task1")[0]
        second = self.cli("open", "task1")[0]
        self.assertEqual(second["action"], "preparing")
        self.assertEqual(first["run"], second["run"])
        self.wait_run(first["run"])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

    def test_open_recovers_failed_live_executor(self):
        self.create()
        self.env["FAKE_FAIL"] = "1"
        first = self.cli("open", "task1")[0]
        self.wait_run(first["run"], "launch_failed")
        failed = self.cli("run", first["run"], "--compact")
        self.assertTrue(failed["error"])
        self.assertIsNone(failed["historical_startup_error"])
        self.env.update(FAKE_LIVE="1", FAKE_AUTO_ASSIGNMENT="1")
        result = self.cli("open", "task1")[0]
        self.assertEqual(result["action"], "recovered")
        compact = self.cli("run", first["run"], "--compact")
        self.assertNotIn("error", compact)
        self.assertIn("agent_not_ready", compact["historical_startup_error"])
        for key in ("machine", "herdr_session", "cwd", "stage", "last_action", "historical_startup_error"):
            self.assertEqual(result[key], compact[key])
        self.assertEqual(result["run"], first["run"])
        self.assertEqual(result["status"], "running")
        self.assertIn("agent_not_ready", self.cli("run", first["run"])["startup_error"])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

    def test_open_missing_executor_preserves_previous_context(self):
        self.create()
        self.env["FAKE_FAIL"] = "1"
        first = self.cli("open", "task1")[0]
        self.wait_run(first["run"], "launch_failed")
        directory = self.root / "runs" / first["run"]
        (directory / "plan.md").write_text("Восстановительный план")
        (directory / "checkpoint.md").write_text("Уже выполнено")
        self.env.pop("FAKE_FAIL")
        self.env["FAKE_PANE_MISSING"] = "1"
        result = self.cli("open", "task1")[0]
        run = self.wait_run(result["run"])
        self.assertEqual(result["action"], "preparing")
        self.assertEqual(run["previous_run"], first["run"])
        self.assertEqual(result["previous_checkpoint"], str(directory / "checkpoint.md"))
        self.assertEqual(Path(result["plan"]).read_text(), "Восстановительный план")
        self.assertEqual((directory / "checkpoint.md").read_text(), "Уже выполнено")
        self.assertEqual(self.cli("run", first["run"])["status"], "interrupted")
        self.assertIn("checkpoint.md", (self.root / "runs" / result["run"] / "assignment.md").read_text())

    def test_open_uncertain_start_does_not_restart_or_change_state(self):
        self.create()
        self.env["FAKE_FAIL"] = "1"
        first = self.cli("open", "task1")[0]
        run = self.wait_run(first["run"], "launch_failed")
        result = self.cli("open", "task1", ok=False)[0]
        self.assertEqual(result["action"], "error")
        self.assertEqual(result["run"], first["run"])
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["state"], str(self.root / "runs" / first["run"] / "state.json"))
        self.assertEqual(self.cli("run", first["run"])["status"], run["status"])
        self.assertEqual(self.cli("show", "tasks", "task1")["active_run"], first["run"])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

    def test_open_blocked_and_review_do_not_launch(self):
        self.create()
        run = self.start()
        self.cli("block", "--run", run["id"], "--question", "Как продолжить?", "--checkpoint", "Сохранено")
        result = self.cli("open", "task1")[0]
        self.assertEqual(result["action"], "awaiting_answer")
        self.assertEqual(result["question"], "Как продолжить?")
        self.assertEqual(result["checkpoint"], "Сохранено")
        self.cli("answer", "task1", "--text", "Продолжай")
        report = self.root / "report.md"
        report.write_text('## Состояние результата\n\nГотово')
        self.cli("finish", "--run", run["id"], "--report", str(report))
        result = self.cli("open", "task1")[0]
        self.assertEqual(result["action"], "result")
        self.assertEqual(result["status"], "review")
        self.assertEqual(Path(result["result"]).read_text(), "## Состояние результата\n\nГотово")
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

    def test_open_legacy_absent_workspace_recovers_but_existing_refuses(self):
        self.cli("project-set", "lab", "--workspace", "w7")
        project_file = self.root / "projects/lab.json"
        project = self.cli("show", "projects", "lab")
        (self.root / "bindings/projects/lab.json").unlink()
        project.pop("workspace_namespace")
        project_file.write_text(json.dumps(project))
        self.create()
        self.cli("open", "task1", ok=False)
        self.assertFalse((self.root / "runs").exists())
        project["workspace"] = "stale"
        project_file.write_text(json.dumps(project))
        result = self.cli("open", "task1")[0]
        self.wait_run(result["run"])
        self.assertEqual(self.cli("show", "projects", "lab")["workspace"], "w7")

    def test_open_error_does_not_prevent_other_selected_tasks(self):
        self.create("good")
        result = self.cli("open", "missing", "good", ok=False)
        self.assertEqual(result[0]["action"], "error")
        self.assertEqual(result[1]["action"], "preparing")
        self.wait_run(result[1]["run"])

    def test_open_rejects_wrong_namespace_and_unrelated_executor(self):
        self.create()
        run = self.start()
        self.cli("--herdr-session", "other", "open", "task1", ok=False)
        self.env["FAKE_SOCKET_SUFFIX"] = ".changed"
        self.cli("open", "task1", ok=False)
        self.env.pop("FAKE_SOCKET_SUFFIX")
        self.env["FAKE_LIVE"] = "1"
        self.cli("open", "task1", ok=False)
        self.assertEqual(self.cli("show", "tasks", "task1")["active_run"], run["id"])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

    def test_open_concurrent_calls_start_only_one_executor(self):
        self.create()
        self.env["FAKE_DELAY"] = "0.6"
        argv = [str(BINARY), "open", "task1"]
        processes = [subprocess.Popen(argv, env=self.env, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True) for _ in range(2)]
        results = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, stdout + stderr)
            results.append(json.loads(stdout)[0])
        self.assertEqual({r["action"] for r in results}, {"preparing"})
        self.assertEqual(results[0]["run"], results[1]["run"])
        self.wait_run(results[0]["run"])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

    def test_stale_workspace_recovers_both_contexts(self):
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                self.bind_stale()
                key = "explicit" if explicit else "inherited"
                self.create(key)
                args = ["--herdr-session", "default"] if explicit else []
                result = self.cli(*args, "start", key)
                run = self.wait_run(result["run"])
                self.assertEqual(run["workspace"], "w7")
                project = self.cli("show", "projects", "lab")
                self.assertEqual(project["workspace_namespace"]["session"], "default")
                self.assertEqual(project["workspace"], "w7")

    def test_live_previous_executor_blocks_restart(self):
        self.create()
        run = self.start()
        self.cli("interrupt", "task1", "--reason", "save progress")
        self.env["FAKE_LIVE"] = "1"
        self.cli("start", "task1", ok=False)
        self.assertEqual(self.cli("show", "tasks", "task1")["active_run"], run["id"])

    def test_inherited_unavailable_does_not_claim_or_clear(self):
        self.bind_stale()
        self.create()
        self.env["FAKE_UNAVAILABLE"] = "1"
        self.cli("start", "task1", ok=False)
        self.assertEqual(self.cli("show", "projects", "lab")["workspace"], "stale")
        self.assertFalse((self.root / "runs").exists())

    def test_wrong_namespace_refuses_before_workspace_get(self):
        self.cli("project-set", "lab", "--workspace", "w7")
        self.create()
        before = len(self.log.read_text().splitlines())
        self.cli("--herdr-session", "other", "start", "task1", ok=False)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()[before:]]
        self.assertFalse(any("workspace" in c for c in calls))

    def test_workspace_disappears_after_preflight(self):
        self.cli("project-set", "lab", "--workspace", "w7")
        self.create()
        self.env["FAKE_DISAPPEAR"] = "1"
        run = self.start()
        self.assertEqual(run["workspace_recovery"]["reason"], "workspace_not_found")
        self.assertEqual(sum(c[:2] == ["workspace", "create"] for c in self.calls()), 1)

    def test_get_timeout_and_protocol_error_preserve_binding(self):
        self.bind_stale()
        self.create()
        for extra in ({"FAKE_GET_ERROR": "timeout"}, {"FAKE_GET_ERROR": "permission_denied"},
                      {"FAKE_BAD_PROTOCOL": "1"}):
            with self.subTest(extra=extra):
                self.cli("start", "task1", env={**self.env, **extra}, ok=False)
                self.assertEqual(self.cli("show", "projects", "lab")["workspace"], "stale")
                self.assertFalse((self.root / "runs").exists())
        self.assertFalse(any(c[:2] == ["workspace", "create"] for c in self.calls()))

    def test_legacy_binding_requires_explicit_evidence(self):
        self.cli("project-set", "lab", "--workspace", "w7")
        project_file = self.root / "projects/lab.json"
        project = self.cli("show", "projects", "lab")
        (self.root / "bindings/projects/lab.json").unlink()
        project.pop("workspace_namespace")
        project_file.write_text(json.dumps(project))
        self.create()
        self.cli("start", "task1", ok=False)
        self.assertFalse((self.root / "runs").exists())
        # A previous explicitly selected server is valid migration evidence.
        previous = self.root / "runs/old/state.json"
        previous.parent.mkdir(parents=True)
        previous.write_text(json.dumps({"id": "old", "project": "lab", "workspace": "w7", "herdr_session": "default"}))
        run = self.start()
        self.assertEqual(run["herdr_namespace"]["session"], "default")

    def test_partial_create_blocks_same_and_other_task(self):
        for kind in ("workspace", "tab"):
            with self.subTest(kind=kind):
                # Recreate the isolated store for each layout operation.
                if kind == "tab":
                    self.temp.cleanup()
                    self.setUp()
                    self.cli("project-set", "lab", "--workspace", "w7")
                self.create()
                self.create("task2")
                self.env["FAKE_CREATE_FAIL" if kind == "workspace" else "FAKE_TAB_FAIL"] = "1"
                result = self.cli("start", "task1")
                run = self.wait_run(result["run"], "launch_failed")
                self.assertTrue(Path(str(self.log) + ".created").exists())
                self.cli("interrupt", "task1", "--reason", "inspect failed request")
                self.cli("start", "task1", ok=False)
                self.cli("start", "task2", ok=False)
                self.assertEqual(self.cli("show", "projects", "lab")["layout_pending"], run["id"])
                self.assertEqual(sum(c[:2] == [kind, "create"] for c in self.calls()), 1)

    def test_two_tasks_recover_one_workspace(self):
        self.bind_stale()
        self.create("task1")
        self.create("task2")
        processes = [subprocess.Popen([str(BINARY), "start", key],
                     env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for key in ("task1", "task2")]
        for process in processes:
            out, err = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, out + err)
            self.wait_run(json.loads(out)["run"])
        calls = self.calls()
        self.assertEqual(sum(c[:2] == ["workspace", "create"] for c in calls), 1)
        self.assertEqual(sum(c[:2] == ["tab", "create"] for c in calls), 1)
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in calls), 2)

    def test_recover_interrupted_live_executor_without_resubmission(self):
        self.create()
        run = self.start()
        self.cli("interrupt", "task1", "--reason", "save context")
        self.env.update(FAKE_LIVE="1", FAKE_AUTO_ASSIGNMENT="1")
        self.cli("start", "task1", ok=False)
        recovered = self.cli("recover-start", "--run", run["id"])
        self.assertEqual(recovered["status"], "running")
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

    def test_changed_session_socket_refuses_binding(self):
        self.cli("project-set", "lab", "--workspace", "w7")
        before = self.cli("show", "projects", "lab")
        self.create()
        self.env["FAKE_SOCKET_SUFFIX"] = ".replacement"
        self.cli("--herdr-session", "default", "start", "task1", ok=False)
        self.assertEqual(self.cli("show", "projects", "lab"), before)
        self.assertFalse((self.root / "runs").exists())

    def test_killed_launcher_without_layout_is_diagnosed_and_retry_is_safe(self):
        import signal
        self.create()
        gate = self.root / 'launcher-entered'
        fake = self.root / 'bin/herdr'
        script = fake.read_text().replace(
            'if a[:3] == ["session", "list", "--json"]:\n',
            'if a[:3] == ["session", "list", "--json"]:\n'
            '    if os.environ.get("LAUNCH_GATE") and list(Path(os.environ["CONTROL_PLANE_ROOT"]).glob("runs/*/state.json")):\n'
            '        Path(os.environ["LAUNCH_GATE"]).touch()\n'
            '        time.sleep(5)\n')
        fake.write_text(script)
        self.env['LAUNCH_GATE'] = str(gate)
        opened = self.cli('open', 'task1')[0]
        deadline = time.monotonic() + 3
        while not gate.exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        path = self.root / 'runs' / opened['run'] / 'state.json'
        run = json.loads(path.read_text())
        self.assertIsNone(run['pane'])
        self.assertNotIn('layout_intent', run)
        os.kill(run['worker_pid'], signal.SIGKILL)
        self.env.pop('LAUNCH_GATE')
        # The still-running herdr child must not inherit the launcher's lease.
        try:
            diagnosed = self.wait_launcher(opened['run'])
        finally:
            os.killpg(run['worker_pid'], signal.SIGKILL)
        # run must expose and persist the failure, rather than silently launching forever.
        self.assertEqual(diagnosed['status'], 'launch_failed')
        self.assertIn('launcher', diagnosed['error'])
        self.assertEqual(json.loads(path.read_text())['status'], 'launch_failed')
        retry = self.cli('open', 'task1')[0]
        self.assertEqual(retry['action'], 'preparing')
        self.wait_launcher(retry['run'])
        self.assertEqual(sum(c[:2] == ['workspace', 'create'] for c in self.calls()), 1)
        self.assertEqual(sum(c[:2] == ['agent', 'start'] for c in self.calls()), 1)
        self.assertFalse(any(c[:2] == ['agent', 'prompt'] for c in self.calls()))

    def test_killed_after_git_worktree_add_reuses_checkout_on_retry(self):
        import signal
        import shutil
        repo = self.recovery_repo()
        self.create('task1', '--code', '--repo', str(repo))
        git = shutil.which('git')
        gate = self.root / 'git-entered'
        wrapper = self.root / 'bin/git'
        wrapper.write_text('#!/usr/bin/env python3\nimport os,subprocess,sys,time\nfrom pathlib import Path\n'
            + f'code = subprocess.call([{git!r}, *sys.argv[1:]])\n'
            + 'if code == 0 and "worktree" in sys.argv and "add" in sys.argv and os.environ.get("GIT_GATE"):\n'
            + '    Path(os.environ["GIT_GATE"]).touch()\n    time.sleep(5)\n'
            + 'sys.exit(code)\n')
        wrapper.chmod(0o755)
        self.env['GIT_GATE'] = str(gate)
        first = self.cli('open', 'task1')[0]
        deadline = time.monotonic() + 3
        while not gate.exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        original = self.cli('run', first['run'])
        intent = original['worktree_intent']
        os.killpg(original['worker_pid'], signal.SIGKILL)
        self.env.pop('GIT_GATE')
        self.assertEqual(self.wait_launcher(first['run'])['status'], 'launch_failed')
        retry = self.cli('open', 'task1')[0]
        run = self.wait_launcher(retry['run'])
        self.assertEqual(run['status'], 'running')
        self.assertEqual(run['worktrees'][0]['path'], intent['path'])
        listing = subprocess.check_output([git, '-C', str(repo), 'worktree', 'list', '--porcelain'], text=True)
        self.assertEqual(listing.count('worktree '), 2)
        self.assertEqual(sum(c[:2] == ['worktree', 'open'] for c in self.calls()), 1)
        self.assertEqual(sum(c[:2] == ['agent', 'start'] for c in self.calls()), 1)

    def test_finished_git_failure_without_checkout_allows_safe_retry(self):
        self.git_failure_recovery(False)

    def test_signaled_git_without_checkout_keeps_unknown_outcome(self):
        self.git_failure_recovery(True)

    def git_failure_recovery(self, signaled):
        import shutil
        repo = self.recovery_repo()
        self.create('task1', '--code', '--repo', str(repo))
        git = shutil.which('git')
        wrapper = self.root / 'bin/git'
        wrapper.write_text('#!/usr/bin/env python3\nimport os,sys\n'
            + 'if "worktree" in sys.argv and "add" in sys.argv and os.environ.get("GIT_SIGNAL"): os.kill(os.getpid(), 15)\n'
            + 'if "worktree" in sys.argv and "add" in sys.argv and os.environ.get("GIT_FAIL"): print("fatal: fixture disk full", file=sys.stderr); sys.exit(1)\n'
            + f'os.execv({git!r}, [{git!r}, *sys.argv[1:]])\n')
        wrapper.chmod(0o755)
        self.env['GIT_FAIL'] = '1'
        if signaled: self.env['GIT_SIGNAL'] = '1'
        first = self.cli('open', 'task1')[0]
        failed = self.wait_launcher(first['run'])
        self.assertEqual(failed['status'], 'launch_failed')
        if signaled:
            self.assertNotIn('command_finished', failed['worktree_intent'])
            self.cli('open', 'task1', ok=False)
            self.assertEqual(len(self.cli('show', 'tasks', 'task1')['runs']), 1)
            return
        self.assertTrue(failed['worktree_intent']['command_finished'])
        self.assertIn('fatal: fixture disk full', failed['error'])
        self.env.pop('GIT_FAIL')
        retry = self.cli('open', 'task1')[0]
        self.assertEqual(self.wait_launcher(retry['run'])['status'], 'running')
        listing = subprocess.check_output([git, '-C', str(repo), 'worktree', 'list', '--porcelain'], text=True)
        self.assertEqual(listing.count('worktree '), 2)
        self.assertEqual(sum(c[:2] == ['agent', 'start'] for c in self.calls()), 1)

    def test_orphan_git_blocks_retry_until_mutation_finishes(self):
        self.orphan_git_recovery(False)

    def test_orphan_git_without_checkout_preserves_unknown_outcome(self):
        self.orphan_git_recovery(True)

    def orphan_git_recovery(self, fail):
        import signal
        import shutil
        repo = self.recovery_repo()
        self.create('task1', '--code', '--repo', str(repo))
        git = shutil.which('git')
        gate = self.root / 'git-gate'
        wrapper = self.root / 'bin/git'
        wrapper.write_text('#!/usr/bin/env python3\nimport os,subprocess,sys,time\nfrom pathlib import Path\n'
            + 'gate = None\n'
            + 'if "worktree" in sys.argv and "add" in sys.argv and os.environ.get("GIT_GATE"):\n'
            + '    gate = Path(os.environ["GIT_GATE"])\n    gate.with_suffix(".entered").touch()\n'
            + '    deadline = time.monotonic() + 8\n'
            + '    while not gate.exists() and time.monotonic() < deadline: time.sleep(.01)\n'
            + f'code = 1 if gate and os.environ.get("GIT_FAIL") else subprocess.call([{git!r}, *sys.argv[1:]])\n'
            + 'if gate:\n'
            + '    pending = gate.with_suffix(".completed.tmp")\n'
            + '    pending.write_text(str(code))\n'
            + '    pending.replace(gate.with_suffix(".completed"))\n'
            + 'sys.exit(code)\n')
        wrapper.chmod(0o755)
        self.env['GIT_GATE'] = str(gate)
        if fail: self.env['GIT_FAIL'] = '1'
        first = self.cli('open', 'task1')[0]
        path = self.root / 'runs' / first['run'] / 'state.json'
        deadline = time.monotonic() + 3
        while not gate.with_suffix('.entered').exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        original = self.cli('run', first['run'])
        intent = original['worktree_intent']
        os.kill(original['worker_pid'], signal.SIGKILL)
        self.env.pop('GIT_GATE')
        try:
            diagnosed = self.wait_launcher(first['run'])
            self.assertEqual(diagnosed['status'], 'launch_failed')
            for _ in range(2):
                refused = self.cli('open', 'task1', ok=False)[0]
                self.assertIn('Git', refused['error'])
            self.assertEqual(json.loads(path.read_text())['worktree_intent'], intent)
            # Missing or legacy lease evidence is unknown, not permission to retry.
            saved = json.loads(path.read_text())
            for missing in [None, str(self.root / 'missing.lock')]:
                changed = json.loads(json.dumps(saved))
                changed['worktree_intent']['lease'] = missing
                path.write_text(json.dumps(changed))
                self.assertEqual(self.cli('run', first['run'])['worktree_mutation_status'], 'unknown')
                self.cli('open', 'task1', ok=False)
            path.write_text(json.dumps(saved))
            self.assertEqual(len(self.cli('show', 'tasks', 'task1')['runs']), 1)
            self.assertFalse(Path(intent['path']).exists())
            self.assertFalse(any(c[:2] in (['worktree', 'open'], ['agent', 'start']) for c in self.calls()))
            gate.touch()
            deadline = time.monotonic() + 3
            while not gate.with_suffix('.completed').exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.01)
            self.assertEqual(gate.with_suffix('.completed').read_text(), '1' if fail else '0')
            # A process may write its completion marker just before closing descriptors.
            deadline = time.monotonic() + 3
            while self.cli('run', first['run'])['worktree_mutation_status'] != 'absent':
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.01)
            if fail:
                refused = self.cli('open', 'task1', ok=False)[0]
                self.assertIn('исход мутации неизвестен', refused['error'])
                self.assertEqual(json.loads(path.read_text())['worktree_intent'], intent)
                self.assertEqual(len(self.cli('show', 'tasks', 'task1')['runs']), 1)
                return
            retry = self.cli('open', 'task1')[0]
            run = self.wait_launcher(retry['run'])
            self.assertEqual(run['worktrees'][0]['path'], intent['path'])
            listing = subprocess.check_output([git, '-C', str(repo), 'worktree', 'list', '--porcelain'], text=True)
            self.assertEqual(listing.count('worktree '), 2)
            self.assertEqual(sum(c[:2] == ['worktree', 'open'] for c in self.calls()), 1)
            self.assertEqual(sum(c[:2] == ['agent', 'start'] for c in self.calls()), 1)
        finally:
            gate.touch()
            try: os.killpg(original['worker_pid'], signal.SIGKILL)
            except ProcessLookupError: pass

    def test_socket_denied_fails_before_claiming_or_spawning(self):
        self.create()
        fake = self.root / 'bin/herdr'
        fake.write_text(fake.read_text().replace(
            'if os.environ.get("FAKE_UNAVAILABLE"):',
            'if a[:2] == ["workspace", "list"]:\n'
            '    print("socket: Operation not permitted", file=sys.stderr)\n'
            '    sys.exit(1)\n'
            'if os.environ.get("FAKE_UNAVAILABLE"):'))
        for _ in range(2):
            result = self.cli('open', 'task1', ok=False)[0]
            self.assertIn('Operation not permitted', result['error'])
        self.assertIsNone(self.cli('show', 'tasks', 'task1')['active_run'])
        self.assertFalse((self.root / 'runs').exists())
        self.assertFalse(any(c[:2] in (['workspace', 'create'], ['agent', 'start']) for c in self.calls()))

    @unittest.skipUnless(os.uname().sysname == 'Linux', 'Linux PID namespaces')
    def test_launcher_lease_overrides_pid_visibility_and_unknown_blocks_retry(self):
        self.create()
        gate = self.root / 'start-gate'
        self.env['FAKE_START_GATE'] = str(gate)
        opened = self.cli('open', 'task1')[0]
        deadline = time.monotonic() + 3
        while not gate.with_suffix('.entered').exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        path = self.root / 'runs' / opened['run'] / 'state.json'
        original = json.loads(path.read_text())
        try:
            changed = dict(original, worker_pid=2147483647)
            changed['worker_identity'] = dict(original['worker_identity'], pid_namespace='pid:[foreign]')
            path.write_text(json.dumps(changed))
            self.assertIs(self.cli('run', opened['run'])['launcher_alive'], True)
            self.assertEqual(self.cli('open', 'task1')[0]['action'], 'preparing')
            del changed['launcher_lease']
            path.write_text(json.dumps(changed))
            self.cli('progress', '--run', opened['run'], '--text', 'Работа начата')
            unknown = self.cli('run', opened['run'], '--compact')
            self.assertIsNone(unknown['launcher_alive'])
            self.assertEqual(unknown['launcher_status'], 'unknown')
            self.assertEqual(unknown['status'], 'launching')
            for _ in range(2):
                refused = self.cli('open', 'task1', ok=False)[0]
                self.assertIn('неизвестна', refused['error'])
            self.cli('interrupt', 'task1', '--reason', 'not proven absent', ok=False)
            self.assertEqual(len(self.cli('show', 'tasks', 'task1')['runs']), 1)
            self.assertEqual(sum(c[:2] == ['agent', 'start'] for c in self.calls()), 1)
        finally:
            path.write_text(json.dumps(original))
            gate.touch()
        self.wait_launcher(opened['run'])

    def test_second_launcher_cannot_change_owned_launch(self):
        self.create()
        self.env["FAKE_DELAY"] = "1"
        result = self.cli("start", "task1")
        other = subprocess.run([str(BINARY), "_launch", result["run"]],
                               env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(other.returncode, 1)
        self.wait_run(result["run"])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

    def test_minimal_project_and_duplicate(self):
        p = self.cli("show", "projects", "lab")
        self.assertEqual(p["repositories"], [])
        self.assertIsNone(p["workspace"])
        self.cli("project-create", "other", "--name", "лаборатория", ok=False)
        self.cli("project-create", "../bad", "--name", "Bad", ok=False)

    def test_no_herdr_does_not_change_task(self):
        self.create()
        self.cli("start", "task1", env={**self.env, "HERDR_ENV": ""}, ok=False)
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "backlog")
        self.assertFalse((self.root / "runs").exists())

    def test_explicit_session_launch_outside_herdr(self):
        self.create()
        env = {**self.env, "HERDR_ENV": ""}
        result = self.cli("--herdr-session", "default", "start", "task1", env=env)
        r = self.wait_run(result["run"])
        self.assertEqual(r["herdr_session"], "default")
        calls = self.calls(raw=True)
        self.assertTrue(calls)
        self.assertTrue(all(c[:2] == ["--session", "default"] for c in calls))
        self.assertTrue(any(c[2:4] == ["agent", "start"] for c in calls))
        # A later worker command must retain the run's session for notifications.
        self.cli("block", "--run", r["id"], "--question", "План согласован?",
                 "--checkpoint", "План сохранён", env=env)
        calls = self.calls(raw=True)
        self.assertEqual(calls[-1][:4], ["--session", "default", "notification", "show"])

    def test_unavailable_explicit_session_does_not_claim_task(self):
        self.create()
        result = self.cli("--herdr-session", "unavailable", "start", "task1",
                          env={**self.env, "HERDR_ENV": ""}, ok=False)
        self.assertIn("server unavailable", result["error"])
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "backlog")
        self.assertFalse((self.root / "runs").exists())

    def test_recover_start_requires_live_agent_and_matching_assignment(self):
        self.create()
        self.env["FAKE_FAIL"] = "1"
        result = self.cli("start", "task1")
        r = self.wait_run(result["run"], "launch_failed")
        deadline = time.monotonic() + 3
        while self.cli("run", r["id"])["launcher_alive"]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.03)
        self.cli("recover-start", "--run", r["id"], ok=False)
        self.env["FAKE_LIVE"] = "1"
        self.cli("recover-start", "--run", r["id"], ok=False)
        self.assertEqual(self.cli("run", r["id"])["status"], "launch_failed")
        self.env["FAKE_ASSIGNMENT"] = str(self.root / "runs" / r["id"] / "assignment.md")
        recovered = self.cli("recover-start", "--run", r["id"])
        self.assertEqual(recovered["status"], "running")
        self.assertIn("agent_not_ready", self.cli("run", r["id"])["startup_error"])
        self.assertEqual(len(self.cli("show", "tasks", "task1")["runs"]), 1)

    def test_background_launch_and_duplicate_claim(self):
        self.create()
        self.env["FAKE_DELAY"] = "1.3"
        before = time.monotonic()
        result = self.cli("start", "task1")
        self.assertLess(time.monotonic() - before, 1.0)
        self.cli("start", "task1", ok=False)
        self.cli("interrupt", "task1", "--reason", "still launching", ok=False)
        r = self.wait_run(result["run"])
        self.assertEqual(r["workspace"], "w7")
        calls = self.calls()
        self.assertTrue(any("--no-focus" in c for c in calls))
        agent = next(c for c in calls if c[:2] == ["agent", "start"])
        self.assertIn("assignment.md", agent[-1])
        if self.env.get("FAKE_KIND") == "claude":
            self.assertEqual(agent[agent.index("--permission-mode") + 1], "default")
        else:
            self.assertEqual(agent[agent.index("--sandbox") + 1], "workspace-write")
        self.assertNotIn("--add-dir", agent)
        self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in calls))

    def test_slow_start_has_longer_readiness_timeout(self):
        self.create()
        self.env["FAKE_MIN_TIMEOUT"] = "120000"
        result = self.cli("start", "task1")
        r = self.wait_run(result["run"])
        self.assertEqual(r["status"], "running")

    def test_start_error_with_matching_live_agent_does_not_notify_failure(self):
        self.create()
        self.env.update(FAKE_FAIL="1", FAKE_LIVE="1", FAKE_AUTO_ASSIGNMENT="1")
        result = self.cli("start", "task1")
        r = self.wait_run(result["run"])
        self.assertIn("agent_not_ready", r["startup_error"])
        self.assertEqual(self.cli("notifications"), [])
        calls = self.calls()
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in calls), 1)

    def test_start_error_before_assignment_becomes_visible(self):
        self.create()
        self.env.update(FAKE_FAIL="1", FAKE_LIVE="1", FAKE_AUTO_ASSIGNMENT="1",
                        FAKE_LATE_ASSIGNMENT="1")
        result = self.cli("open", "task1")[0]
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            run = self.cli("run", result["run"])
            if not run["launcher_alive"]:
                break
            time.sleep(0.03)
        self.assertEqual(run["status"], "running")
        self.assertIn("agent_not_ready", run["startup_error"])
        for _ in range(2):
            reopened = self.cli("open", "task1")[0]
            self.assertEqual(reopened["run"], result["run"])
            self.assertEqual(reopened["action"], "existing")
        self.assertEqual(self.cli("notifications"), [])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)
        self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in self.calls()))

    def wait_launcher(self, key):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            run = self.cli("run", key)
            if not run["launcher_alive"]:
                return run
            time.sleep(0.03)
        self.fail("Подготовитель не завершился: " + str(run))

    def test_busy_shell_with_omitted_agent_is_failed_not_pending(self):
        self.create()
        # Herdr 0.9.5 omits agent for an ordinary shell (it does not emit null).
        self.env.update(FAKE_START_BUSY="1", FAKE_OMIT_AGENT="1")
        opened = self.cli("open", "task1")[0]
        run = self.wait_launcher(opened["run"])
        self.assertEqual(run["status"], "launch_failed")
        self.assertNotIn("startup_confirmation_pending", run)
        self.assertIn("agent_pane_busy", run["error"])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)
        self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in self.calls()))

    def test_shell_startup_waits_before_sending_assignment_once(self):
        self.create()
        self.env.update(FAKE_SHELL_STARTUP="3", FAKE_OMIT_AGENT="1")
        opened = self.cli("open", "task1")[0]
        run = self.wait_launcher(opened["run"])
        self.assertEqual(run["status"], "running")
        calls = self.calls()
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in calls), 1)
        self.assertGreaterEqual(sum(c[:2] == ["pane", "process-info"] for c in calls), 4)
        self.assertFalse(any(c[:2] in (["agent", "prompt"], ["pane", "run"], ["pane", "send-keys"]) for c in calls))

    def test_busy_foreground_never_receives_assignment(self):
        self.create()
        config = Path(self.env["CONTROL_PLANE_CONFIG"])
        settings = json.loads(config.read_text())
        settings["agent_start_timeout_ms"] = 300
        config.write_text(json.dumps(settings))
        self.env.update(FAKE_SHELL_BUSY="1", FAKE_OMIT_AGENT="1")
        opened = self.cli("open", "task1")[0]
        run = self.wait_launcher(opened["run"])
        self.assertEqual(run["status"], "launch_failed")
        self.assertNotIn("agent_start_intent", run)
        self.assertIn("agent start не отправлен", run["error"])
        self.assertFalse(any(c[:2] == ["agent", "start"] for c in self.calls()))

    def test_shell_probe_timeout_preserves_unsent_assignment_evidence(self):
        self.create()
        config = Path(self.env['CONTROL_PLANE_CONFIG'])
        settings = json.loads(config.read_text())
        settings['agent_start_timeout_ms'] = 200
        config.write_text(json.dumps(settings))
        self.env.update(FAKE_SHELL_BUSY='1', FAKE_PROCESS_DELAY='1')
        opened = self.cli('open', 'task1')[0]
        run = self.wait_launcher(opened['run'])
        self.assertEqual(run['status'], 'launch_failed')
        self.assertNotIn('agent_start_intent', run)
        self.assertFalse(any(c[:2] == ['agent', 'start'] for c in self.calls()))
        self.assertIn('agent start не отправлен', run['error'])
        self.assertIn('Превышено время ожидания внешней команды', run['error'])

    def test_busy_with_unrelated_live_agent_never_resubmits(self):
        self.create()
        self.env.update(FAKE_START_BUSY="1", FAKE_LIVE="1")
        opened = self.cli("open", "task1")[0]
        run = self.wait_launcher(opened["run"])
        self.assertEqual(run["status"], "launching")
        self.assertTrue(run["startup_confirmation_pending"])
        self.cli("open", "task1", ok=False)
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)
        self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in self.calls()))

    def test_busy_rejection_recovers_absent_shell_including_legacy_pending(self):
        self.create()
        self.env.update(FAKE_START_BUSY="1", FAKE_OMIT_AGENT="1")
        opened = self.cli("open", "task1")[0]
        run = self.wait_launcher(opened["run"])
        # Reproduce the state left by the old launcher, not only the new failure.
        state_file = self.root / "runs" / run["id"] / "state.json"
        run.update(status="launching", startup_confirmation_pending=True)
        state_file.write_text(json.dumps(run))
        del self.env["FAKE_START_BUSY"]
        recovered = self.cli("open", "task1")[0]
        self.assertNotEqual(recovered["run"], run["id"])
        fresh = self.wait_launcher(recovered["run"])
        self.assertEqual(fresh["status"], "running")
        self.assertEqual(fresh["previous_run"], run["id"])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 2)
        self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in self.calls()))

    def test_busy_rejection_with_late_manual_agent_reuses_run(self):
        self.create()
        self.env.update(FAKE_START_BUSY="1", FAKE_OMIT_AGENT="1")
        opened = self.cli("open", "task1")[0]
        run = self.wait_launcher(opened["run"])
        self.env.update(FAKE_LIVE="1", FAKE_ASSIGNMENT=str(self.root / "runs" / run["id"] / "assignment.md"))
        recovered = self.cli("open", "task1")[0]
        self.assertEqual(recovered["run"], run["id"])
        self.assertEqual(recovered["action"], "recovered")
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)
        self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in self.calls()))

    def test_missing_agent_does_not_make_malformed_pane_safe_to_retry(self):
        self.create()
        self.env.update(FAKE_START_BUSY="1", FAKE_CURRENT_BAD="empty")
        opened = self.cli("open", "task1")[0]
        run = self.wait_launcher(opened["run"])
        self.assertTrue(run["startup_confirmation_pending"])
        for response in ("empty", "wrong-id"):
            self.env["FAKE_CURRENT_BAD"] = response
            self.cli("open", "task1", ok=False)
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

    def test_unknown_start_with_absent_shell_cannot_resubmit(self):
        self.create()
        self.env.update(FAKE_START_BAD_JSON="1", FAKE_OMIT_AGENT="1")
        opened = self.cli("open", "task1")[0]
        run = self.wait_launcher(opened["run"])
        self.assertEqual(run["status"], "launch_failed")
        self.cli("open", "task1", ok=False)
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

    def test_uncertain_start_is_reconciled_without_duplicate_or_failure(self):
        for reason in ("unrelated-output", "transport-error", "malformed-start-response"):
            with self.subTest(reason=reason):
                key = reason
                self.create(key)
                self.env.update(FAKE_FAIL="1", FAKE_LIVE="1")
                if reason == "transport-error":
                    self.env["FAKE_PROBE_ERROR"] = "1"
                elif reason == "malformed-start-response":
                    self.env.pop("FAKE_FAIL")
                    self.env["FAKE_START_BAD_JSON"] = "1"
                opened = self.cli("open", key)[0]
                run = self.wait_launcher(opened["run"])
                self.assertEqual(run["status"], "launching")
                self.assertTrue(run["startup_confirmation_pending"])
                self.assertTrue(run["startup_error"])
                self.assertEqual(self.cli("notifications"), [])
                self.cli("open", key, ok=False)
                self.env.pop("FAKE_PROBE_ERROR", None)
                self.env["FAKE_AUTO_ASSIGNMENT"] = "1"
                recovered = self.cli("open", key)[0]
                self.assertEqual(recovered["run"], run["id"])
                self.assertEqual(recovered["action"], "recovered")
                fresh = self.cli("run", run["id"])
                self.assertTrue(fresh["agent_start_completed"])
                self.assertNotIn("startup_confirmation_pending", fresh)
                self.env.pop("FAKE_AUTO_ASSIGNMENT")
                self.env.pop("FAKE_START_BAD_JSON", None)
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 3)
        self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in self.calls()))

    def test_late_worker_signals_confirm_uncertain_start(self):
        for action, expected in (("progress", "running"), ("block", "blocked"), ("finish", "review")):
            with self.subTest(action=action):
                self.create(action, "--agent-review-policy", "manual")
                self.env.update(FAKE_FAIL="1", FAKE_LIVE="1")
                key = self.cli("open", action)[0]["run"]
                before = self.wait_launcher(key)
                self.assertEqual(before["status"], "launching")
                self.assertTrue(before["startup_confirmation_pending"])
                compact = self.cli("run", key, "--compact")
                self.assertEqual(compact["current_startup_error"], before["startup_error"])
                self.cli("open", action, ok=False)
                calls_before = self.calls()
                env = {**self.env, "FAKE_WORKER_SESSION": "unrelated-session",
                       "FAKE_WORKER_TERMINAL": "unrelated-terminal"}
                if action == "progress":
                    args = ("--text", "Работа начата")
                    env["FAKE_UNAVAILABLE"] = "1"
                elif action == "block":
                    args = ("--question", "Как продолжать?", "--checkpoint", "Контекст сохранён")
                    env.pop("FAKE_LIVE")
                    env["FAKE_OMIT_AGENT"] = "1"
                else:
                    report = self.root / "report.md"
                    report.write_text('## Состояние результата\n\nПроверенный результат')
                    args = ("--report", str(report))
                self.cli(action, "--run", key, *args, env=env)
                run = self.cli("run", key)
                compact = self.cli("run", key, "--compact")
                self.assertEqual(run["status"], expected)
                self.assertEqual(self.cli("show", "tasks", action)["status"], expected)
                self.assertIsNone(run.get("startup_confirmation_pending"))
                self.assertEqual(compact["startup_error_kind"], "historical")
                self.assertEqual(compact["historical_startup_error"], before["startup_error"])
                self.assertIsNone(compact["current_startup_error"])
                for field in ("workspace", "tab", "pane", "terminal_id", "herdr_session", "agent_session"):
                    self.assertEqual(run.get(field), before.get(field), field)
                self.assertFalse(any(c[:2] in (["agent", "get"], ["agent", "start"], ["agent", "prompt"])
                                     for c in self.calls()[len(calls_before):]))
                if action == "progress":
                    self.cli(action, "--run", key, *args, env=env)
                    shell = {**self.env, "FAKE_OMIT_AGENT": "1"}
                    shell.pop("FAKE_LIVE")
                    self.cli("open", action, ok=False, env=shell)
                    self.cli("interrupt", action, "--reason", "Работа приостановлена")
                    compact = self.cli("run", key, "--compact")
                    self.assertEqual(compact["historical_startup_error"], before["startup_error"])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 3)
        self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in self.calls()))

    def test_launcher_preserves_worker_transitions_on_success_and_failure(self):
        for failed in (False, True):
            for action, expected in (("progress", "running"), ("block", "blocked"), ("finish", "review")):
                with self.subTest(failed=failed, action=action):
                    key = action + str(int(failed))
                    self.create(key)
                    gate = self.root / (key + ".release")
                    self.env["FAKE_START_GATE"] = str(gate)
                    if failed:
                        self.env["FAKE_FAIL"] = "1"
                    opened = self.cli("open", key)[0]
                    deadline = time.monotonic() + 4
                    while not gate.with_suffix(".entered").exists():
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.01)
                    if action == "progress":
                        self.cli(action, "--run", opened["run"], "--text", "Работа начата")
                        try:
                            during = self.cli("run", opened["run"])
                            self.assertEqual(during["launcher_status"], "alive")
                            self.assertEqual(during["status"], "launching")
                            refused = self.cli("complete", key, "--status", "cancelled", ok=False)
                            self.assertIn("Подготовитель ещё работает", refused["error"])
                            refused = self.cli("interrupt", key, "--reason", "Отложить", ok=False)
                            self.assertIn("Подготовитель ещё работает", refused["error"])
                            self.assertFalse(any(c[:2] == ["tab", "close"] for c in self.calls()))
                        finally:
                            gate.touch()
                    elif action == "block":
                        self.cli(action, "--run", opened["run"], "--question", "Как продолжать?",
                                 "--checkpoint", "Контекст сохранён")
                    else:
                        report = self.root / "report.md"
                        report.write_text('## Состояние результата\n\nПроверенный результат')
                        self.cli(action, "--run", opened["run"], "--report", str(report))
                    gate.touch()
                    run = self.wait_launcher(opened["run"])
                    self.assertEqual(run["status"], expected)
                    self.assertEqual(self.cli("show", "tasks", key)["status"], expected)
                    self.assertEqual(run.get("agent_start_completed") is True, not failed)
                    self.assertNotIn("startup_confirmation_pending", run)
                    if failed:
                        compact = self.cli("run", opened["run"], "--compact")
                        self.assertIn("agent_not_ready", compact["historical_startup_error"])
                    if action == "progress":
                        self.assertEqual(run["progress"], "Работа начата")
                    elif action == "block":
                        question = json.loads((self.root / "runs" / run["id"] / "questions.json").read_text())
                        self.assertEqual(question["question"], "Как продолжать?")
                    else:
                        self.assertEqual((self.root / "runs" / run["id"] / "result.md").read_text(), "## Состояние результата\n\nПроверенный результат")
        self.assertFalse(any("Не удалось запустить" in n["title"] for n in self.cli("notifications")))

    def test_open_records_herdr_confirmation_after_late_progress(self):
        self.create()
        self.env.update(FAKE_FAIL="1", FAKE_LIVE="1")
        key = self.cli("open", "task1")[0]["run"]
        before = self.wait_launcher(key)
        self.assertTrue(before["startup_confirmation_pending"])
        self.cli("progress", "--run", key, "--text", "Работа начата")

        shell_env = {**self.env, "FAKE_OMIT_AGENT": "1"}
        shell_env.pop("FAKE_FAIL")
        shell_env.pop("FAKE_LIVE")
        refused = self.cli("open", "task1", ok=False, env=shell_env)[0]
        self.assertIn("Результат agent start неизвестен", refused["error"])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

        verified_env = {**self.env, "FAKE_AUTO_ASSIGNMENT": "1"}
        verified = self.cli("open", "task1", env=verified_env)[0]
        self.assertEqual(verified["run"], key)
        self.assertEqual(verified["action"], "existing")
        run = self.cli("run", key)
        self.assertEqual(run["progress"], "Работа начата")
        self.assertEqual(run["historical_startup_error"], before["startup_error"])
        for field in ("terminal_id", "herdr_session", "agent_session"):
            self.assertEqual(run.get(field), before.get(field), field)

        reopened = self.cli("open", "task1", env=shell_env)[0]
        self.assertNotEqual(reopened["run"], key)
        fresh = self.wait_launcher(reopened["run"])
        self.assertEqual(fresh["previous_run"], key)
        self.assertEqual(fresh["status"], "running")
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 2)
        self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in self.calls()))

    def test_progress_confirms_start_after_result_or_launcher_exit(self):
        import fcntl

        for kind in ("pending", "exited"):
            with self.subTest(kind=kind):
                self.create(kind)
                self.env.update(FAKE_FAIL="1", FAKE_LIVE="1")
                key = self.cli("open", kind)[0]["run"]
                before = self.wait_launcher(key)
                self.assertTrue(before["startup_confirmation_pending"])
                with Path(before["launcher_lease"]).open("r+") as lease:
                    if kind == "pending":
                        # The RPC result is on disk; the launcher still holds its lease.
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        self.assertTrue(self.cli("run", key)["launcher_alive"])
                    else:
                        # Intent and error were saved, but the launcher left no pending flag.
                        state_file = self.root / "runs" / key / "state.json"
                        state = json.loads(state_file.read_text())
                        del state["startup_confirmation_pending"]
                        state_file.write_text(json.dumps(state))
                    self.cli("progress", "--run", key, "--text", "Работа начата")
                after = self.cli("run", key)
                self.assertEqual(after["status"], "running")
                self.assertEqual(self.cli("show", "tasks", kind)["status"], "running")
                self.assertIsNone(after.get("startup_confirmation_pending"))
                self.assertEqual(after["historical_startup_error"], before["startup_error"])
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 2)
        self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in self.calls()))

    def test_existing_startup_errors_are_classified_without_rewriting_state(self):
        self.create("task1", "--agent-review-policy", "manual")
        self.env.update(FAKE_FAIL="1", FAKE_LIVE="1")
        key = self.cli("open", "task1")[0]["run"]
        self.wait_launcher(key)
        state_file = self.root / "runs" / key / "state.json"
        state = json.loads(state_file.read_text())
        startup_error = state["startup_error"]
        state["agent_session"] = {"kind": "id", "value": "existing-session"}
        for status, kind in (("launching", "current"), ("launch_failed", "current"),
                             ("blocked", "historical"), ("review", "historical")):
            with self.subTest(status=status):
                state["status"] = status
                saved = json.dumps(state)
                state_file.write_text(saved)
                compact = self.cli("run", key, "--compact")
                self.assertEqual(compact["startup_error_kind"], kind)
                self.assertEqual(compact[kind + "_startup_error"], startup_error)
                self.assertEqual(state_file.read_text(), saved)
        state.update(status="launch_failed", error="Legacy failure summary")
        state_file.write_text(json.dumps(state))
        report = self.root / "report.md"
        report.write_text('## Состояние результата\n\nПроверенный результат')
        self.cli("finish", "--run", key, "--report", str(report))
        run = self.cli("run", key)
        self.assertEqual(run["historical_startup_error"], startup_error)
        self.assertEqual(run["agent_session"], state["agent_session"])
        self.assertIsNone(run.get("startup_confirmation_pending"))

    def test_plan_opens_beside_explicit_pane_without_starting_agent(self):
        self.create()
        file = self.root / "plan with spaces $(touch unwanted).md"
        file.write_text("# План\n\nПроверить настройки")
        view = self.cli("--herdr-session", "default", "plan", "task1", "--pane", "w7:p2",
                        "--file", str(file), env={**self.env, "HERDR_ENV": "", "HERDR_PANE_ID": ""})
        self.assertEqual(view["pane"], "w7:p3")
        calls = [json.loads(line)[2:] for line in self.log.read_text().splitlines()]
        split = next(c for c in calls if c[:2] == ["pane", "split"])
        self.assertEqual(split[split.index("--pane") + 1], "w7:p2")
        self.assertEqual(split[split.index("--direction") + 1], "right")
        self.assertIn("--no-focus", split)
        run = next(c for c in calls if c[:2] == ["pane", "run"])
        self.assertEqual(shlex.split(run[3])[-1], str(file))
        self.assertFalse(any(c[:2] in (["tab", "create"], ["agent", "start"]) for c in calls))
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "backlog")

    def test_plan_uses_caller_and_labels_task_fallback(self):
        self.create()
        view = self.cli("plan", "task1", env={**self.env, "HERDR_PANE_ID": "w7:p2"})
        self.assertEqual(view["parent_pane"], "w7:p2")
        self.assertIn("Отдельный plan.md пока не сохранён", Path(view["file"]).read_text())

    def test_plan_requires_target_and_existing_file_before_split(self):
        self.create()
        env = {**self.env, "HERDR_PANE_ID": ""}
        self.cli("plan", "task1", env=env, ok=False)
        self.cli("plan", "task1", "--pane", "missing", env=env, ok=False)
        self.cli("plan", "task1", "--pane", "w7:p2", "--file", str(self.root / "absent.md"), ok=False)
        calls = self.calls()
        self.assertFalse(any(c[:2] == ["pane", "split"] for c in calls))

    def test_simultaneous_start_only_one_wins(self):
        self.create()
        argv = [str(BINARY), "start", "task1"]
        processes = [subprocess.Popen(argv, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        outputs = [p.communicate(timeout=10) for p in processes]
        self.assertEqual(sorted(p.returncode for p in processes), [0, 1])
        winner = next(json.loads(out) for p, (out, _) in zip(processes, outputs) if p.returncode == 0)
        self.wait_run(winner["run"])
        self.assertEqual(len(self.cli("show", "tasks", "task1")["runs"]), 1)

    def test_question_saved_without_notification_and_resume(self):
        self.create()
        r = self.start()
        output = self.cli("block", "--run", r["id"], "--question", "Какой сервер?",
                          "--checkpoint", "Проверки завершены", env={**self.env, "HERDR_ENV": ""})
        self.assertTrue(output["notification"]["delivered"])
        self.assertEqual(self.cli("tasks", "--status", "blocked")[0]["id"], "task1")
        calls_before = self.log.read_text()
        output = self.cli("answer", "task1", "--text", "Существующий VPS")
        self.assertEqual(output["run"], r["id"])
        self.assertEqual(output["status"], "running")
        self.assertEqual(output["pane"], r["pane"])
        self.assertEqual(self.log.read_text(), calls_before)
        q = json.loads((self.root / "runs" / r["id"] / "questions.json").read_text())
        self.assertEqual(q["answer"], "Существующий VPS")
        self.assertEqual(len(self.cli("show", "tasks", "task1")["runs"]), 1)
        t = self.cli("show", "tasks", "task1")
        self.assertEqual(t["active_run"], r["id"])
        self.assertEqual(t["status"], "running")
        resumed = self.cli("run", r["id"])
        self.assertEqual(resumed["status"], "running")
        self.assertEqual(resumed["tab"], r["tab"])
        self.cli("start", "task1", ok=False)
        self.cli("progress", "--run", r["id"], "--text", "Продолжение")
        self.cli("block", "--run", r["id"], "--question", "Ещё вопрос?", "--checkpoint", "Продолжили")
        self.cli("answer", "task1", "--text", "Да")
        report = self.root / "report.md"
        report.write_text('## Состояние результата\n\nРабота после ответа завершена и проверена.')
        self.cli("finish", "--run", r["id"], "--report", str(report))
        self.assertEqual(self.cli("run", r["id"])["status"], "review")
        self.assertEqual(self.cli("show", "tasks", "task1")["runs"], [r["id"]])

    def test_git_worktree_isolated_and_preserved_on_resume(self):
        repo = self.root / "repository"
        repo.mkdir()
        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
        git("init")
        (repo / "example.txt").write_text("original")
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "initial")
        self.cli("project-set", "lab", "--repo", str(repo))
        self.create("task1", "--code")
        r = self.start()
        wt = Path(r["worktrees"][0]["path"])
        calls = self.calls()
        agent = next(c for c in calls if c[:2] == ["agent", "start"])
        if self.env.get("FAKE_KIND") == "claude":
            self.assertEqual(agent[agent.index("--permission-mode") + 1], "default")
        else:
            self.assertEqual(agent[agent.index("--sandbox") + 1], "workspace-write")
        if self.env.get("FAKE_KIND") != "claude":
            self.assertEqual(agent[agent.index("--cd") + 1], str(wt))
        parent = next(c for c in calls if c[:2] == ["workspace", "create"])
        self.assertEqual(parent[parent.index("--cwd") + 1], str(repo))
        layout = next(c for c in calls if c[:2] == ["worktree", "open"])
        self.assertEqual(layout[layout.index("--path") + 1], str(wt))
        shared_project = json.loads((self.root / "projects/lab.json").read_text())
        local_binding = json.loads((self.root / "bindings/projects/lab.json").read_text())
        self.assertNotIn("repository_workspaces", shared_project)
        self.assertEqual(local_binding["repository_workspaces"][0]["repository"], str(repo))
        self.assertEqual(r["cwd"], str(wt))
        self.assertEqual(agent[agent.index("--add-dir") + 1], str(self.root))
        (wt / "example.txt").write_text("changed")
        self.assertEqual((repo / "example.txt").read_text(), "original")
        self.cli("block", "--run", r["id"], "--question", "Продолжать?", "--checkpoint", "Изменён example.txt")
        self.cli("answer", "task1", "--text", "Да")
        resumed = self.cli("run", r["id"])
        self.assertEqual(resumed["id"], r["id"])
        self.assertEqual(resumed["worktrees"], r["worktrees"])
        self.assertEqual((wt / "example.txt").read_text(), "changed")

    def recovery_repo(self):
        repo = self.root / "repo"
        repo.mkdir()
        self.git(repo, "init", "-b", "main")
        self.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-m", "init")
        return repo

    def stale_repository_binding(self):
        repo = self.recovery_repo()
        self.create("seed", "--code", "--repo", str(repo))
        self.start("seed")
        file = self.root / "bindings/projects/lab.json"
        binding = json.loads(file.read_text())
        binding["repository_workspaces"][0]["workspace"] = "wJ"
        file.write_text(json.dumps(binding))
        self.create("task1", "--code", "--repo", str(repo))
        return repo

    def test_open_retries_original_stale_parent_failure_preserving_checkout(self):
        self.stale_repository_binding()
        self.env["FAKE_PARENT_ERROR"] = "permission_denied"
        result = self.cli("open", "task1")[0]
        run = self.wait_run(result["run"], "launch_failed")
        self.wait_launcher(run["id"])
        directory = self.root / "runs" / run["id"]
        # Replay the legacy journal and the exact parent-list failure.
        run["error"] = json.dumps({"error": {"code": "workspace_not_found"}, "id": "cli:worktree:list"})
        run["layout_intent"] = dict(kind="repository_workspace", repository=run["repositories"][0], path=run["worktrees"][0]["path"])
        (directory / "state.json").write_text(json.dumps(run))
        binding_file = self.root / "bindings/projects/lab.json"
        binding = json.loads(binding_file.read_text())
        binding["layout_pending"] = run["id"]
        binding_file.write_text(json.dumps(binding))
        (directory / "plan.md").write_text("Проверить восстановление")
        (directory / "checkpoint.md").write_text("Сохранённый результат")
        checkout = Path(run["worktrees"][0]["path"])
        (checkout / "unsaved.txt").write_text("Работа пользователя")
        self.env.pop("FAKE_PARENT_ERROR")
        retry = self.cli("open", "task1")[0]
        restored = self.wait_run(retry["run"])
        self.assertEqual(restored["worktrees"], run["worktrees"])
        self.assertEqual(restored["previous_run"], run["id"])
        self.assertEqual((checkout / "unsaved.txt").read_text(), "Работа пользователя")
        self.assertEqual(Path(retry["plan"]).read_text(), "Проверить восстановление")
        self.assertEqual((directory / "checkpoint.md").read_text(), "Сохранённый результат")
        self.assertIn("layout_probe_recovery", self.cli("run", run["id"]))
        self.assertEqual(sum(c[:2] == ["workspace", "create"] for c in self.calls()), 2)
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 2)

    def test_repository_parent_read_errors_preserve_binding_and_allow_safe_retry(self):
        self.stale_repository_binding()
        binding_file = self.root / "bindings/projects/lab.json"
        before = json.loads(binding_file.read_text())
        for error in ("permission_denied", "timeout", "server_error"):
            with self.subTest(error=error):
                self.env["FAKE_PARENT_ERROR"] = error
                result = self.cli("open", "task1")[0]
                self.assertEqual(result["action"], "preparing")
                self.assertEqual(result["run_status"], "launching")
                run = self.wait_run(result["run"], "launch_failed")
                self.wait_launcher(run["id"])
                self.assertIn(error, self.cli("run", run["id"], "--compact")["error"])
                self.assertNotIn("layout_intent", run)
                self.assertEqual(json.loads(binding_file.read_text()), before)
                self.assertEqual(sum(c[:2] == ["workspace", "create"] for c in self.calls()), 1)
        self.env.pop("FAKE_PARENT_ERROR")
        restored = self.wait_run(self.cli("open", "task1")[0]["run"])
        self.assertEqual(restored["worktrees"], run["worktrees"])

    def test_ambiguous_repository_bindings_do_not_create_another_workspace(self):
        self.stale_repository_binding()
        file = self.root / "bindings/projects/lab.json"
        binding = json.loads(file.read_text())
        binding["repository_workspaces"].append(dict(binding["repository_workspaces"][0], workspace="another"))
        file.write_text(json.dumps(binding))
        opened = self.cli("open", "task1")[0]
        run = self.wait_run(opened["run"], "launch_failed")
        self.wait_launcher(run["id"])
        self.assertIn("Неоднозначные", run["error"])
        self.assertNotIn("layout_intent", run)
        self.assertEqual(sum(c[:2] == ["workspace", "create"] for c in self.calls()), 1)
        self.assertEqual(json.loads(file.read_text()), binding)

    def test_missing_repository_parent_create_timeout_is_not_repeated(self):
        self.stale_repository_binding()
        self.env["FAKE_CREATE_FAIL"] = "1"
        opened = self.cli("open", "task1")[0]
        run = self.wait_run(opened["run"], "launch_failed")
        self.wait_launcher(run["id"])
        self.assertEqual(run["layout_intent"]["kind"], "repository_workspace")
        before = self.calls()
        self.cli("open", "task1", ok=False)
        self.assertEqual(sum(c[:2] == ["workspace", "create"] for c in self.calls()),
                         sum(c[:2] == ["workspace", "create"] for c in before))
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)
        binding = json.loads((self.root / "bindings/projects/lab.json").read_text())
        self.assertEqual(binding["repository_workspaces"][0]["workspace"], "wJ")
        self.assertEqual(binding["layout_pending"], run["id"])

    def test_pending_worktree_open_with_deleted_parent_checks_child_by_repository(self):
        repo = self.recovery_repo()
        self.create("task1", "--code", "--repo", str(repo))
        self.env["FAKE_WORKTREE_FAIL"] = "1"
        opened = self.cli("open", "task1")[0]
        run = self.wait_run(opened["run"], "launch_failed")
        self.wait_launcher(run["id"])
        directory = self.root / "runs" / run["id"]
        run["layout_intent"]["parent_workspace"] = "wJ"
        (directory / "state.json").write_text(json.dumps(run))
        binding_file = self.root / "bindings/projects/lab.json"
        binding = json.loads(binding_file.read_text())
        binding["repository_workspaces"][0]["workspace"] = "wJ"
        binding_file.write_text(json.dumps(binding))
        self.env.pop("FAKE_WORKTREE_FAIL")
        self.env["FAKE_NO_LAYOUT"] = "1"
        # A child still open elsewhere must not receive a duplicate executor.
        fake = self.root / "bin/herdr"
        original = fake.read_text()
        fake.write_text(original.replace('"open_workspace_id": None}', '"open_workspace_id": "foreign"}'))
        self.cli("open", "task1", ok=False)
        self.assertEqual(sum(c[:2] == ["worktree", "open"] for c in self.calls()), 1)
        fake.write_text(original)
        restored = self.wait_run(self.cli("open", "task1")[0]["run"])
        self.assertEqual(restored["worktrees"], run["worktrees"])
        self.assertTrue(any(c[:2] == ["worktree", "list"] and "--cwd" in c for c in self.calls()))
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

    def test_repository_parent_in_changed_namespace_is_not_replaced(self):
        self.stale_repository_binding()
        self.env["FAKE_PARENT_ERROR"] = "permission_denied"
        result = self.cli("open", "task1")[0]
        self.wait_run(result["run"], "launch_failed")
        self.wait_launcher(result["run"])
        binding = (self.root / "bindings/projects/lab.json").read_bytes()
        self.env.pop("FAKE_PARENT_ERROR")
        self.env["FAKE_SOCKET_SUFFIX"] = ".another-server"
        self.assertEqual(self.cli("open", "task1", ok=False)[0]["action"], "error")
        self.assertEqual((self.root / "bindings/projects/lab.json").read_bytes(), binding)
        self.assertEqual(sum(c[:2] == ["workspace", "create"] for c in self.calls()), 1)

    def test_no_code_stale_workspace_ignores_only_finished_cleanup(self):
        self.create("old")
        old = self.start("old")
        self.wait_launcher(old["id"])
        file = self.root / "runs" / old["id"] / "state.json"
        old.update(workspace="stale", worker_pid=None)
        old.pop("launcher_lease")
        old.pop("worker_identity")
        self.bind_stale()
        self.create("task1")
        for status, cleanup in (("running", "closed"), ("done", "failed")):
            old.update(status=status, cleanup={"status": cleanup})
            file.write_text(json.dumps(old))
            self.cli("open", "task1", ok=False)
        old.update(status="done", cleanup={"status": "closed"})
        file.write_text(json.dumps(old))
        self.assertEqual(self.cli("run", old["id"])["launcher_status"], "unknown")
        restored = self.wait_run(self.cli("open", "task1")[0]["run"])
        self.assertEqual(restored["workspace_recovery"]["old"], "stale")
        self.assertEqual(sum(c[:2] == ["workspace", "create"] for c in self.calls()), 2)

    def test_open_repairs_deleted_repository_parent(self):
        self.stale_repository_binding()
        result = self.cli("open", "task1")[0]
        run = self.wait_run(result["run"])
        self.assertEqual(run["repository_workspace"]["parent"], "w7")
        binding = json.loads((self.root / "bindings/projects/lab.json").read_text())
        self.assertEqual(len(binding["repository_workspaces"]), 1)
        self.assertEqual(binding["repository_workspaces"][0]["workspace"], "w7")
        self.env.update(FAKE_LIVE="1", FAKE_AUTO_ASSIGNMENT="1")
        self.assertEqual(self.cli("open", "task1")[0]["run"], run["id"])
        self.assertEqual(sum(c[:2] == ["workspace", "create"] for c in self.calls()), 2)
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 2)

    def test_recover_layout_after_pending_cleanup_write_failure(self):
        repo = self.recovery_repo()
        self.create("task1", "--code", "--repo", str(repo))
        fake = self.root / "bin/herdr"
        fake.write_text(fake.read_text().replace('elif a[:2] == ["worktree", "open"]:\n', 'elif a[:2] == ["worktree", "open"]:\n    os.chmod(os.environ["FAULT_PROJECT_DIR"], 0o500)\n'))
        directory = self.root / "bindings/projects"
        self.env["FAULT_PROJECT_DIR"] = str(directory)
        try:
            opened = self.cli("open", "task1")[0]
            run = self.wait_run(opened["run"], "launch_failed")
            while self.cli("run", run["id"])["launcher_alive"]:
                time.sleep(0.01)
        finally:
            directory.chmod(0o700)
        self.assertIsNotNone(run["pane"])
        self.assertEqual(run['terminal_id'], 'term_original')
        # Legacy layout recovery explicitly confirms the selected physical pane.
        state_file = self.root / 'runs' / run['id'] / 'state.json'
        state = json.loads(state_file.read_text()); state.pop('terminal_id')
        state_file.write_text(json.dumps(state))
        # Confirm the same checkout and free pane, without creating anything.
        fake.write_text(fake.read_text().replace('elif a[:2] == ["worktree", "list"]:\n', 'elif a[:2] == ["worktree", "list"]:\n    print(json.dumps({"result":{"source":{"repo_root":os.environ["RECOVER_REPO"]},"worktrees":[{"path":os.environ["RECOVER_PATH"],"open_workspace_id":"w7"}]}}));sys.exit(0)\n'))
        self.env.update(RECOVER_REPO=str(repo), RECOVER_PATH=run["worktrees"][0]["path"])
        # The fake normally reports a running codex on pane list.
        self.env["FAKE_KIND"] = ""
        args = ("recover-layout", "--run", run["id"], "--workspace", run["workspace"], "--pane", run["pane"])
        # Convert the fixture's empty agent label into Herdr's null agent.
        fake.write_text(fake.read_text().replace('"agent": os.environ.get("FAKE_KIND", "codex")}', '"agent": os.environ.get("FAKE_KIND", "codex") or None}'))
        self.cli(*args)
        self.cli(*args)
        self.assertEqual(self.cli('run', run['id'])['terminal_id'], 'term_original')
        self.env['FAKE_RECREATED_SHELL'] = '1'
        self.cli(*args, ok=False)
        self.assertEqual(self.cli('run', run['id'])['terminal_id'], 'term_original')
        project = self.cli("show", "projects", "lab")
        self.assertNotIn("layout_pending", project)
        self.assertEqual(sum(c[:2] == ["worktree", "open"] for c in self.calls()), 1)
        self.assertFalse(any(c[:2] == ["agent", "start"] for c in self.calls()))

    def test_recover_layout_replaces_only_missing_parent(self):
        repo = self.recovery_repo()
        self.create("task1", "--code", "--repo", str(repo))
        first = self.start()
        while self.cli("run", first["id"])["launcher_alive"]:
            time.sleep(0.01)
        self.create("task2", "--code", "--repo", str(repo))
        fake = self.root / "bin/herdr"
        prefix = 'elif a[:2] == ["worktree", "list"]:\n'
        replacement = prefix + '    if a[a.index("--workspace")+1] == "w7":\n        print(json.dumps({"error":{"code":"workspace_not_found"}}),file=sys.stderr);sys.exit(1)\n    print(json.dumps({"result":{"source":{"repo_root":os.environ["RECOVER_REPO"]},"worktrees":[{"path":os.environ["RECOVER_REPO"],"open_workspace_id":"w8"}]}}));sys.exit(0)\n'
        fake.write_text(fake.read_text().replace(prefix, replacement))
        self.env["RECOVER_REPO"] = str(repo)
        self.env["FAKE_CREATE_FAIL"] = "1"  # Unknown parent creation still requires explicit recovery.
        opened = self.cli("open", "task2")[0]
        run = self.wait_run(opened["run"], "launch_failed")
        while self.cli("run", run["id"])["launcher_alive"]:
            time.sleep(0.01)
        args = ("recover-layout", "--run", run["id"], "--workspace", "w8")
        self.cli(*args, ok=False)  # Existing parent must not be overwritten.
        self.env["FAKE_GET_ERROR"] = "timeout"
        self.cli(*args, ok=False)
        self.env["FAKE_GET_ERROR"] = "workspace_not_found"
        self.cli(*args)
        project = self.cli("show", "projects", "lab")
        self.assertEqual(project["repository_workspaces"][0]["workspace"], "w8")
        self.assertNotIn("layout_pending", project)

    def test_worktree_layout_failure_is_not_retried_blindly(self):
        repo = self.root / "repo"
        repo.mkdir()
        self.git(repo, "init", "-b", "main")
        self.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-m", "init")
        self.create("task1", "--code", "--repo", str(repo))
        self.env["FAKE_WORKTREE_FAIL"] = "1"
        opened = self.cli("open", "task1")[0]
        run = self.wait_run(opened["run"], "launch_failed")
        self.assertEqual(run["layout_intent"]["kind"], "worktree_open")
        self.assertTrue(Path(run["worktrees"][0]["path"]).exists())
        self.env.pop("FAKE_WORKTREE_FAIL")
        result = self.cli("open", "task1", ok=False)[0]
        self.assertEqual(result["action"], "error")
        self.assertEqual(sum(c[:2] == ["worktree", "open"] for c in self.calls()), 1)

    def test_multiple_repositories_use_first_as_workspace_and_add_second(self):
        repos = [self.root / "repo1", self.root / "repo2"]
        for repo in repos:
            repo.mkdir()
            self.git(repo, "init", "-b", "main")
            self.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-m", "init")
        self.create("task1", "--code", "--repo", str(repos[0]), "--repo", str(repos[1]))
        run = self.start()
        self.assertEqual(run["repository_workspace"]["repository"], str(repos[0]))
        self.assertEqual(run["cwd"], run["worktrees"][0]["path"])
        agent = next(c for c in self.calls() if c[:2] == ["agent", "start"])
        self.assertIn(run["worktrees"][1]["path"], agent)
        self.assertEqual(sum(c[:2] == ["worktree", "open"] for c in self.calls()), 1)

    def test_worktree_timeout_recovers_only_when_layout_absence_is_proven(self):
        repo = self.root / "repo"
        repo.mkdir()
        self.git(repo, "init", "-b", "main")
        self.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-m", "init")
        self.create("task1", "--code", "--repo", str(repo))
        self.env["FAKE_WORKTREE_FAIL"] = "1"
        first = self.cli("open", "task1")[0]
        old = self.wait_run(first["run"], "launch_failed")
        self.env.pop("FAKE_WORKTREE_FAIL")
        self.env["FAKE_NO_LAYOUT"] = "1"
        second = self.cli("open", "task1")[0]
        run = self.wait_run(second["run"])
        self.assertEqual(run["worktrees"], old["worktrees"])
        self.assertEqual(sum(c[:2] == ["worktree", "open"] for c in self.calls()), 2)

    def test_finish_after_launch_failed_saves_result_for_review(self):
        self.create()
        self.env["FAKE_FAIL"] = "1"
        started = self.cli("start", "task1")
        run = self.wait_run(started["run"], "launch_failed")
        report = self.root / "report.md"
        report.write_text('## Состояние результата\n\nИсполнитель выполнил работу после ошибки готовности')
        self.cli("finish", "--run", run["id"], "--report", str(report))
        finished = self.cli("run", run["id"])
        self.assertEqual(finished["status"], "review")
        self.assertEqual(finished["startup_error"], run["error"])
        self.assertNotIn("error", finished)
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")
        self.assertEqual((self.root / "runs" / run["id"] / "result.md").read_text(), report.read_text())
        self.assertEqual(len(self.cli("memory-list", "--project", "lab")), 1)
        self.assertFalse(any(n["title"].startswith("Готово к приёмке:") for n in self.cli("notifications")))
        self.assertEqual(self.cli("review-show", "--run", run["id"])["attempts"][-1]["status"], "pending")
        self.assertEqual(sum(c[:2] == ["agent", "start"] for c in self.calls()), 1)

    def test_finish_rejects_inactive_and_closed_runs(self):
        self.create()
        first = self.start()
        report = self.root / "report.md"
        report.write_text('## Состояние результата\n\nРезультат')
        self.cli("interrupt", "task1", "--reason", "Остановлен")
        self.cli("finish", "--run", first["id"], "--report", str(report), ok=False)
        second = self.start()
        self.cli("finish", "--run", first["id"], "--report", str(report), ok=False)
        self.cli("interrupt", "task1", "--reason", "Отмена")
        self.cli("task-set", "task1", "--status", "cancelled")
        self.cli("finish", "--run", second["id"], "--report", str(report), ok=False)
        for run in (first, second):
            self.assertFalse((self.root / "runs" / run["id"] / "result.md").exists())
        self.assertEqual(self.cli("memory-list", "--project", "lab"), [])
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "cancelled")

    def test_finish_memory_and_delegated_acceptance(self):
        self.create("task1", "--agent-review-policy", "manual")
        r = self.start()
        report = self.root / "report.md"
        report.write_text('## Состояние результата\n\nИзменения проверены. Ограничения описаны.')
        decisions = self.root / "decisions.md"
        decisions.write_text("Решение и причина выбора.")
        self.cli("finish", "--run", r["id"], "--report", str(report), "--decisions", str(decisions))
        self.assertEqual(len(self.cli("memory-list", "--project", "lab")), 2)
        self.cli("accept", "task1", "--by", "someone", ok=False)
        self.cli("task-set", "task1", "--reviewer", "review-agent")
        self.cli("accept", "task1", "--by", "review-agent")
        self.assertEqual(self.cli("tasks"), [])
        self.assertEqual(self.cli("tasks", "--all")[0]["status"], "done")
        notice = self.cli("notifications")[0]
        self.cli("notice-ack", notice["id"])
        self.assertEqual(self.cli("notifications"), [])

    def review(self):
        # Manual lifecycle tests request review explicitly.
        self.create("task1", "--agent-review-policy", "manual")
        r = self.start()
        report = self.root / "report.md"
        report.write_text('## Состояние результата\n\nПроверенный результат')
        self.cli("finish", "--run", r["id"], "--report", str(report))
        return r

    def test_compact_result_keeps_reports_in_full_output_and_historical_timeout(self):
        r = self.review()
        directory = self.root / 'runs' / r['id']
        (directory / 'report.md').write_text('Проверенный результат\n\n## Выпуск\nОпубликовано и проверено.\n')
        state_file = directory / 'state.json'
        state = json.loads(state_file.read_text())
        state['startup_error'] = 'timeout'
        state_file.write_text(json.dumps(state))
        compact = self.cli('run', r['id'], '--compact')
        self.assertNotIn('startup_error', compact)
        self.assertEqual(compact['historical_startup_error'], 'timeout')
        self.assertNotIn('Опубликовано и проверено.', json.dumps(compact, ensure_ascii=False))
        self.assertEqual(compact['result_summary']['publication']['status'], 'not_started')
        full = self.cli('run', r['id'])['result_summary']
        self.assertIn('Опубликовано и проверено.', full['latest_report_section'])
        self.assertEqual(full['report'], str(directory / 'report.md'))

    def test_cancelled_unconfirmed_start_error_is_not_historical(self):
        self.create()
        self.env['FAKE_FAIL'] = '1'
        first = self.cli('open', 'task1')[0]
        self.wait_run(first['run'], 'launch_failed')
        state_file = self.root / 'runs' / first['run'] / 'state.json'
        state = json.loads(state_file.read_text())
        state['startup_error'] = 'timeout'
        state_file.write_text(json.dumps(state))
        self.cli('complete', 'task1', '--status', 'cancelled')
        compact = self.cli('run', first['run'], '--compact')
        self.assertIsNone(compact['historical_startup_error'])
        self.assertEqual(compact['current_startup_error'], 'timeout')

    def test_session_capture_requires_matching_terminal(self):
        if self.env.get('FAKE_KIND') == 'claude':
            self.skipTest('Codex-specific capture')
        self.create()
        self.env['FAKE_WORKER_SESSION'] = 'confirmed-thread'
        r = self.start()
        self.assertEqual(r['agent_session']['value'], 'confirmed-thread')
        self.assertFalse(r['capabilities']['resume_by_id'])

    def test_compact_result_after_repeat_complete_keeps_evidence(self):
        r = self.review()
        directory = self.root / 'runs' / r['id']
        (directory / 'current-result.md').write_text('Установлено; проверка: evidence.json; работает старый процесс')
        self.cli('complete', 'task1', '--note', 'Принято')
        self.cli('complete', 'task1')
        summary = self.cli('run', r['id'], '--compact')['result_summary']
        self.assertEqual(summary['acceptance']['status'], 'accepted')
        self.assertEqual(summary['installation']['status'], 'unknown')
        self.assertEqual(summary['running_process']['status'], 'unknown')
        full = self.cli('run', r['id'])['result_summary']
        self.assertEqual(full['acceptance']['note'], 'Принято')
        self.assertIn('evidence.json', full['current_result_text'])
        self.assertEqual(Path(full['development_result']).read_text(), '## Состояние результата\n\nПроверенный результат')
        self.assertEqual(self.cli('open', 'task1')[0]['result_summary']['acceptance'], summary['acceptance'])

    def test_session_capture_does_not_adopt_replaced_terminal(self):
        if self.env.get('FAKE_KIND') == 'claude':
            self.skipTest('Codex-specific capture')
        self.create()
        self.env.update(FAKE_WORKER_SESSION='foreign-thread', FAKE_WORKER_TERMINAL='different')
        r = self.start()
        self.assertNotIn('agent_session', r)

    def test_session_capture_can_be_confirmed_on_reopen(self):
        if self.env.get('FAKE_KIND') == 'claude':
            self.skipTest('Codex-specific capture')
        self.create()
        r = self.start()
        self.assertNotIn('agent_session', r)
        self.env.update(FAKE_LIVE='1', FAKE_AUTO_ASSIGNMENT='1', FAKE_WORKER_SESSION='late-thread')
        self.cli('open', 'task1')
        self.assertEqual(self.cli('run', r['id'])['agent_session']['value'], 'late-thread')

    def legacy_ready_review(self, with_review=False):
        # Existing installations can contain this state after task-set --status ready.
        r = self.review()
        if with_review:
            self.cli("review-request", "--run", r["id"])
        file = self.root / "tasks/task1.json"
        task = json.loads(file.read_text())
        task["status"] = "ready"
        file.write_text(json.dumps(task))
        return r

    def test_recover_review_preserves_result_and_completes_legacy_state(self):
        r = self.legacy_ready_review(with_review=True)
        directory = self.root / "runs" / r["id"]
        before = {p: p.read_bytes() for p in directory.rglob("*") if p.is_file()}
        memory = self.cli("memory-list", "--project", "lab")
        err = self.cli("complete", "task1", ok=False)
        self.assertIn("Сначала нужен результат в review", err["error"])
        err = self.cli("finish", "--run", r["id"], "--report", str(self.root / "report.md"), ok=False)
        self.assertIn("Запуск не выполняется", err["error"])
        result = self.cli("recover-review", "--run", r["id"])
        self.assertEqual(result["status"], "review")
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")
        for p, data in before.items():
            self.assertEqual(p.read_bytes(), data, str(p))
        self.assertEqual(self.cli("memory-list", "--project", "lab"), memory)
        recovery = directory / "review-recovery.json"
        saved = recovery.read_bytes()
        self.assertEqual(json.loads(saved)["previous_task_status"], "ready")
        self.cli("recover-review", "--run", r["id"])
        self.assertEqual(recovery.read_bytes(), saved)
        self.cli("complete", "task1", "--by", "someone", ok=False)
        self.assertEqual(self.cli("complete", "task1")["status"], "done")
        self.cli("recover-review", "--run", r["id"], ok=False)

    def test_task_set_leaves_review_without_leaving_reviewable_run(self):
        for status in ("ready", "backlog", "cancelled"):
            self.create(status)
            run = self.start(status)
            report = self.root / "report.md"
            report.write_text('## Состояние результата\n\nПроверенный результат')
            self.cli("finish", "--run", run["id"], "--report", str(report))
            directory = self.root / "runs" / run["id"]
            state = (directory / "state.json").read_bytes()
            self.cli("task-set", status, "--goal", "Новая цель")
            self.assertEqual((directory / "state.json").read_bytes(), state)
            self.cli("task-set", status, "--status", status)
            expected = "cancelled" if status == "cancelled" else "interrupted"
            self.assertEqual(self.cli("run", run["id"])["status"], expected)
            self.assertEqual((directory / "result.md").read_text(), report.read_text())
            self.cli("recover-review", "--run", run["id"], ok=False)
            self.cli("complete", status, ok=False)

    def test_recover_review_rejects_unsafe_states_without_writing(self):
        r = self.legacy_ready_review()
        directory = self.root / "runs" / r["id"]
        task_file = self.root / "tasks/task1.json"
        run_file = directory / "state.json"
        task = json.loads(task_file.read_text())
        run = json.loads(run_file.read_text())
        cases = [(dict(task, status=status), run) for status in ("backlog", "running", "blocked", "done", "cancelled")]
        cases += [(task, dict(run, status=status)) for status in
                  ("launching", "running", "blocked", "launch_failed", "interrupted", "done", "cancelled")]
        cases += [(dict(task, active_run="another-run"), run),
                  (task, dict(run, id="another-run")), (task, dict(run, task="missing-task")),
                  (task, dict(run, worker_pid=os.getpid(), worker_identity=None))]
        cases[-1][1].pop('launcher_lease', None)
        for changed_task, changed_run in cases:
            with self.subTest(task=changed_task, run=changed_run):
                task_file.write_text(json.dumps(changed_task))
                run_file.write_text(json.dumps(changed_run))
                before = {p: p.read_bytes() for p in self.root.rglob("*.json")}
                self.cli("recover-review", "--run", r["id"], ok=False)
                self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*.json")}, before)
                self.assertFalse((directory / "review-recovery.json").exists())
        task_file.write_text(json.dumps(task))
        run_file.write_text(json.dumps(run))
        report = directory / "result.md"
        for text in (None, " \n"):
            if text is None:
                report.unlink()
            else:
                report.write_text(text)
            self.cli("recover-review", "--run", r["id"], ok=False)
            self.assertEqual(json.loads(task_file.read_text())["status"], "ready")
            self.assertFalse((directory / "review-recovery.json").exists())

    def test_complete_accepts_and_closes_saved_tab_idempotently(self):
        r = self.review()
        notices = self.cli('notifications')
        result = self.cli("complete", "task1")
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["cleanup"]["status"], "closed")
        self.assertEqual(self.cli("run", r["id"])["status"], "done")
        self.assertTrue((self.root / "runs" / r["id"] / "result.md").exists())
        self.cli("complete", "task1")
        self.assertEqual(self.cli('notifications'), notices)
        calls = self.calls()
        self.assertEqual([c for c in calls if c[:2] == ["tab", "close"]],
                         [["tab", "close", r["tab"]]])

    def git(self, repo, *args):
        result = subprocess.run(["git", "-C", str(repo), *args], check=True,
                                capture_output=True, text=True)
        return result.stdout.strip()

    def fail_worktree_remove(self, wt):
        import shutil
        directory = self.root / 'failing-git-bin'
        directory.mkdir(exist_ok=True)
        marker = self.root / 'fail-worktree-removal'
        marker.write_text(str(wt))
        real_git = shutil.which('git', path=self.env['PATH'])
        wrapper = directory / 'git'
        wrapper.write_text('#!/usr/bin/env python3\nimport os,sys\nfrom pathlib import Path\n'
                           + 'marker=Path(' + repr(str(marker)) + ')\n'
                           + 'args=sys.argv[1:]\n'
                           + 'if marker.exists() and args[2:4]==["worktree","remove"] and args[-1]==marker.read_text():sys.exit(17)\n'
                           + 'os.execv(' + repr(real_git) + ', [' + repr(real_git) + ', *args])\n')
        wrapper.chmod(0o755)
        self.env['PATH'] = str(directory) + os.pathsep + self.env['PATH']
        return marker

    def code_review(self, remote=False, git_mode=None):
        self.env['FAKE_PARENT_WORKSPACE'] = 'parent'
        repo = self.root / "repository"
        repo.mkdir()
        self.git(repo, "init", "-b", "main")
        self.git(repo, "config", "user.name", "Test")
        self.git(repo, "config", "user.email", "test@example.com")
        (repo / "example.txt").write_text("original")
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-m", "initial")
        if remote:
            origin = self.root / "origin.git"
            origin.mkdir()
            self.git(origin, "init", "--bare", "-b", "main")
            self.git(repo, "remote", "add", "origin", str(origin))
            self.git(repo, "push", "-u", "origin", "main")
        self.create("task1", "--code", "--repo", str(repo), "--git-mode", git_mode or ("branch" if remote else "main"), "--agent-review-policy", "manual")
        r = self.start()
        wt = Path(r["worktrees"][0]["path"])
        (wt / "example.txt").write_text("task change")
        (wt / "added.txt").write_text("task artifact")
        report = self.root / "report.md"
        report.write_text('## Состояние результата\n\nКод проверен и готов к приёмке')
        self.cli("finish", "--run", r["id"], "--report", str(report))
        return repo, wt, r

    def test_complete_closes_only_owned_temporary_workspace(self):
        repo, wt, r = self.code_review()
        result = self.cli('complete', 'task1', '--commit-message', 'Update task content')
        self.assertEqual(result['cleanup']['workspace_status'], 'closed')
        self.assertEqual([c for c in self.calls() if c[:2] == ['workspace', 'close']],
                         [['workspace', 'close', r['workspace']]])
        self.assertFalse(wt.exists())
        self.assertFalse(wt.parent.exists())
        self.assertTrue(wt.parent.parent.is_dir())
        self.assertTrue(repo.exists())
        wt.parent.mkdir()
        self.cli('complete', 'task1')
        self.assertTrue(wt.parent.is_dir())
        self.assertEqual(sum(c[:2] == ['workspace', 'close'] for c in self.calls()), 1)

    def test_complete_workspace_close_unknown_outcome_is_retryable(self):
        repo, wt, r = self.code_review(remote=True)
        self.env['FAKE_WORKSPACE_CLOSE_FAIL'] = 'after'
        result = self.cli('complete', 'task1', '--commit-message', 'Update task content', ok=False)
        self.assertEqual(result['status'], 'done')
        self.assertEqual(result['cleanup']['status'], 'failed')
        self.assertFalse(wt.exists())
        del self.env['FAKE_WORKSPACE_CLOSE_FAIL']
        self.assertEqual(self.cli('complete', 'task1')['cleanup']['workspace_status'], 'closed')

    def test_complete_preserves_foreign_shells_and_project_workspace(self):
        repo, wt, r = self.code_review()
        self.env['FAKE_OTHER_SHELL'] = r['tab']
        self.cli('complete', 'task1', '--commit-message', 'Update task content', ok=False)
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'review')
        self.env['FAKE_OTHER_SHELL'] = 'another-tab'
        out = self.cli('complete', 'task1', '--commit-message', 'Update task content')
        self.assertEqual(out['cleanup']['workspace_status'], 'preserved_foreign_panes')
        self.assertFalse(any(c[:2] == ['workspace', 'close'] for c in self.calls()))

    def test_complete_never_closes_project_binding_even_if_run_claims_it(self):
        repo, wt, r = self.code_review()
        self.cli('project-set', 'lab', '--workspace', r['workspace'])
        out = self.cli('complete', 'task1', '--commit-message', 'Update task content')
        self.assertEqual(out['cleanup']['workspace_status'], 'preserved_project')
        self.assertFalse(any(c[:2] == ['workspace', 'close'] for c in self.calls()))

    def test_complete_preserves_workspace_of_other_interrupted_run(self):
        repo, wt, r = self.code_review()
        other = self.root / 'runs/foreign/state.json'
        other.parent.mkdir()
        other.write_text(json.dumps(dict(id='foreign', task='another-task', status='interrupted',
                                         workspace=r['workspace'], herdr_namespace=r['herdr_namespace'])))
        result = self.cli('complete', 'task1', '--commit-message', 'Update task content')
        self.assertEqual(result['cleanup']['workspace_status'], 'preserved_other_run')
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'done')
        self.assertFalse(any(c[:2] == ['workspace', 'close'] for c in self.calls()))

    def test_repeat_complete_cannot_close_tab_reused_by_another_run(self):
        r = self.review()
        self.cli('complete', 'task1')
        Path(str(self.log) + '.closed').unlink()
        other = self.root / 'runs/foreign/state.json'
        other.parent.mkdir()
        other.write_text(json.dumps({**r, 'id': 'foreign', 'task': 'another-task', 'status': 'running'}))
        before = sum(c[:2] == ['tab', 'close'] for c in self.calls())
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')
        self.assertEqual(sum(c[:2] == ['tab', 'close'] for c in self.calls()), before)

    def test_completed_cleanup_never_closes_recreated_user_workspace(self):
        repo, wt, r = self.code_review()
        self.cli('complete', 'task1', '--commit-message', 'Update task content')
        Path(str(self.log) + '.closed').unlink()
        Path(str(self.log) + '.workspace-closed').unlink()
        self.env['FAKE_RECREATED_SHELL'] = '1'
        # The main checkout survives; Herdr can reuse IDs after a restart.
        before = self.calls(raw=True)
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')
        self.assertEqual(sum(c[:2] == ['workspace', 'close'] for c in self.calls()), 1)
        self.assertEqual(self.calls(raw=True), before)
        wt.mkdir(parents=True)
        (wt / 'new-user-work.txt').write_text('unrelated user work')
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')
        self.assertEqual(self.calls(raw=True), before)
        self.assertEqual((wt / 'new-user-work.txt').read_text(), 'unrelated user work')

    def test_pending_cleanup_recovers_after_close_before_checkpoint(self):
        r = self.review()
        self.cli('complete', 'task1')
        state_file = self.root / 'runs' / r['id'] / 'state.json'
        state = json.loads(state_file.read_text())
        state['cleanup']['status'] = 'pending'
        state_file.write_text(json.dumps(state))
        out = self.cli('complete', 'task1')
        self.assertEqual(out['cleanup']['status'], 'closed')
        self.assertEqual(self.cli('run', r['id'])['cleanup']['status'], 'closed')
        self.assertEqual(sum(c[:2] == ['tab', 'close'] for c in self.calls()), 1)

    def test_failed_cleanup_preserves_recreated_user_terminal(self):
        repo, wt, r = self.code_review()
        self.env['FAKE_WORKSPACE_CLOSE_FAIL'] = 'before'
        self.cli('complete', 'task1', '--commit-message', 'Update task content', ok=False)
        self.env.pop('FAKE_WORKSPACE_CLOSE_FAIL')
        self.env['FAKE_RECREATED_SHELL'] = '1'
        before = sum(c[:2] == ['workspace', 'close'] for c in self.calls())
        self.cli('complete', 'task1', ok=False)
        self.assertEqual(sum(c[:2] == ['workspace', 'close'] for c in self.calls()), before)

    def test_first_complete_preserves_recreated_user_terminal(self):
        repo, wt, r = self.code_review(remote=True)
        before = self.git(wt, 'status', '--porcelain')
        self.env['FAKE_RECREATED_SHELL'] = '1'
        self.cli('complete', 'task1', '--commit-message', 'Update task content', ok=False)
        self.assertEqual(self.git(wt, 'status', '--porcelain'), before)
        self.assertFalse(any(c[:2] in (['workspace', 'close'], ['tab', 'close']) for c in self.calls()))
        self.assertNotIn('git_completion', self.cli('run', r['id']))

    def test_legacy_first_complete_preserves_unknown_user_terminal(self):
        repo, wt, r = self.code_review()
        path = self.root / 'runs' / r['id'] / 'state.json'
        state = json.loads(path.read_text()); state.pop('terminal_id', None)
        path.write_text(json.dumps(state))
        self.cli('complete', 'task1', '--commit-message', 'Update task content', ok=False)
        self.assertFalse(any(c[:2] in (['workspace', 'close'], ['tab', 'close']) for c in self.calls()))
        self.assertNotIn('git_completion', self.cli('run', r['id']))

    def test_layout_terminal_identity_is_saved_before_agent_start(self):
        self.create()
        gate = self.root / 'start-gate'
        self.env['FAKE_START_GATE'] = str(gate)
        opened = self.cli('start', 'task1')
        try:
            deadline = time.monotonic() + 3
            while not gate.with_suffix('.entered').exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.01)
            state = json.loads((self.root / 'runs' / opened['run'] / 'state.json').read_text())
            self.assertEqual(state['terminal_id'], 'term_original')
            self.assertNotIn('agent_start_completed', state)
        finally:
            gate.touch()
        self.wait_run(opened['run'])
        self.env.pop('FAKE_START_GATE')
        self.create('second')
        second = self.start('second')
        self.assertEqual(second['terminal_id'], 'term_tab')

    def test_layout_without_terminal_identity_does_not_start_agent(self):
        self.create()
        self.env['FAKE_LAYOUT_NO_TERMINAL'] = '1'
        opened = self.cli('open', 'task1')[0]
        run = self.wait_launcher(opened['run'])
        self.assertEqual(run['status'], 'launch_failed')
        self.assertNotIn('agent_start_intent', run)
        self.assertFalse(any(c[:2] == ['agent', 'start'] for c in self.calls()))

    def test_complete_workspace_close_failure_before_mutation_can_retry(self):
        repo, wt, r = self.code_review()
        self.env['FAKE_WORKSPACE_CLOSE_FAIL'] = 'before'
        out = self.cli('complete', 'task1', '--commit-message', 'Update task content', ok=False)
        self.assertEqual(out['cleanup']['status'], 'failed')
        self.assertFalse(any(c[:2] == ['tab', 'close'] for c in self.calls()))
        del self.env['FAKE_WORKSPACE_CLOSE_FAIL']
        self.assertEqual(self.cli('complete', 'task1')['cleanup']['workspace_status'], 'closed')

    def assert_complete_preserves_foreign_workspace(self, repo, wt):
        result = self.cli('complete', 'task1', '--commit-message', 'Update task content')
        self.assertEqual(result['status'], 'done')
        self.assertFalse(wt.exists())
        self.assertEqual(result['cleanup']['workspace_status'], 'preserved_foreign_panes')
        self.assertFalse(any(c[:2] == ['workspace', 'close'] for c in self.calls()))
        branch = result['git_completion']['repositories'][0]['branch']
        self.assertTrue(self.git(repo, 'ls-remote', 'origin', 'refs/heads/' + branch))

    def test_branch_git_cleanup_protects_foreign_pane_when_tab_missing(self):
        repo, wt, r = self.code_review(remote=True)
        Path(str(self.log) + '.closed').touch()
        self.env['FAKE_OTHER_SHELL'] = 'another-tab'
        self.assert_complete_preserves_foreign_workspace(repo, wt)

    def test_branch_git_cleanup_protects_foreign_pane_after_mode_change(self):
        repo, wt, r = self.code_review(remote=True, git_mode='main')
        self.cli('task-set', 'task1', '--git-mode', 'branch')
        self.env['FAKE_OTHER_SHELL'] = 'another-tab'
        self.assert_complete_preserves_foreign_workspace(repo, wt)

    def test_branch_git_cleanup_protects_foreign_pane_with_frozen_mode(self):
        repo, wt, r = self.code_review(remote=True, git_mode='main')
        self.cli('task-set', 'task1', '--git-mode', 'branch')
        hook = self.root / 'origin.git/hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n'); hook.chmod(0o755)
        self.cli('complete', 'task1', '--commit-message', 'Update task content', ok=False)
        hook.unlink()
        self.cli('task-set', 'task1', '--git-mode', 'main')
        self.env['FAKE_OTHER_SHELL'] = 'another-tab'
        result = self.cli('complete', 'task1', '--commit-message', 'Update task content', ok=False)
        self.assertIn('Git-режим', result['git_completion']['error'])
        self.assertTrue(wt.exists())
        self.assertFalse(any(c[:2] == ['workspace', 'close'] for c in self.calls()))

    def test_publish_cycles_and_complete(self):
        repo, wt, r = self.code_review()
        out = self.cli('git-publish', 'task1', '--commit-message', 'Update task content')
        self.assertEqual(out['status'], 'review')
        head = self.git(wt, 'rev-parse', 'HEAD')
        self.assertTrue(wt.exists())
        self.cli('git-publish', 'task1')
        self.assertEqual(self.git(wt, 'rev-parse', 'HEAD'), head)
        (wt / 'added.txt').write_text('second cycle')
        self.cli('git-publish', 'task1', '--commit-message', 'Update saved artifact')
        self.assertNotEqual(self.git(wt, 'rev-parse', 'HEAD'), head)
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')

    def test_publish_main_origin_and_new_commit(self):
        repo, wt, r = self.code_review(remote=True, git_mode='main')
        self.cli('git-publish', 'task1', '--commit-message', 'Update task content')
        (wt / 'added.txt').write_text('next commit')
        self.git(wt, 'add', '.')
        self.git(wt, 'commit', '-m', 'Change artifact')
        self.cli('git-publish', 'task1')
        self.assertEqual(self.git(self.root / 'origin.git', 'rev-parse', 'main'),
                         self.git(repo, 'rev-parse', 'HEAD'))
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')

    def test_publish_requires_message_and_preserves_identity(self):
        repo, wt, r = self.code_review()
        self.cli('git-publish', 'task1', ok=False)
        self.assertTrue(wt.exists())
        self.env['FAKE_RECREATED_SHELL'] = '1'
        self.cli('git-publish', 'task1', '--commit-message', 'Update task content', ok=False)
        self.assertEqual(self.git(wt, 'rev-parse', 'HEAD'), self.git(repo, 'rev-parse', 'HEAD'))

    def test_publish_multi_repository_partial_retry(self):
        repo, wt, r = self.code_review()
        second = self.root / 'second'
        self.git(self.root, 'clone', str(repo), str(second))
        self.git(second, 'remote', 'remove', 'origin')
        self.git(second, 'config', 'user.name', 'Test')
        self.git(second, 'config', 'user.email', 'test@example.com')
        second_wt = self.root / 'second-wt'
        self.git(second, 'worktree', 'add', '-b', 'feature', str(second_wt))
        (second_wt / 'new.txt').write_text('second')
        state_file = self.root / 'runs' / r['id'] / 'state.json'
        state = json.loads(state_file.read_text())
        state['worktrees'].append(dict(repository=str(second), path=str(second_wt),
                                       branch='feature', main_branch='main'))
        state_file.write_text(json.dumps(state))
        hook = second / '.git/hooks/pre-commit'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        self.cli('git-publish', 'task1', '--commit-message', 'Update repositories', ok=False)
        head = self.git(wt, 'rev-parse', 'HEAD')
        hook.unlink()
        self.cli('git-publish', 'task1', '--commit-message', 'Update repositories')
        self.assertEqual(head, self.git(wt, 'rev-parse', 'HEAD'))
        self.assertTrue(second_wt.exists())
        self.assertEqual((second / 'new.txt').read_text(), 'second')

    def test_publish_auto_requires_passed_review(self):
        repo, wt, r = self.code_review()
        self.cli('task-set', 'task1', '--agent-review-policy', 'auto')
        out = self.cli('git-publish', 'task1', '--commit-message', 'Update task content', ok=False)
        self.assertIn('passed', out['error'])
        self.assertEqual(self.git(wt, 'rev-parse', 'HEAD'), self.git(repo, 'rev-parse', 'HEAD'))

    def concurrent_publish(self):
        return self.cli('git-publish', 'task1', '--commit-message', 'Update task content')

    def test_publish_concurrent_requests_are_serialized(self):
        from concurrent.futures import ThreadPoolExecutor
        repo, wt, r = self.code_review()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.concurrent_publish(), range(2)))
        self.assertTrue(all(v['status'] == 'review' for v in results))
        self.assertEqual(self.git(wt, 'rev-list', '--count', 'HEAD'), '2')

    def test_publish_commit_failure_preserves_review(self):
        repo, wt, r = self.code_review()
        hook = repo / '.git/hooks/pre-commit'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        self.cli('git-publish', 'task1', '--commit-message', 'Update task content', ok=False)
        self.assertTrue(wt.exists())
        hook.unlink()
        self.cli('git-publish', 'task1', '--commit-message', 'Update task content')

    def test_publish_push_failure_recovery(self):
        repo, wt, r = self.code_review(remote=True)
        hook = self.root / 'origin.git/hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        self.cli('git-publish', 'task1', '--commit-message', 'Update task content', ok=False)
        head = self.git(wt, 'rev-parse', 'HEAD')
        hook.unlink()
        self.cli('git-publish', 'task1')
        self.assertTrue(wt.exists())
        self.assertEqual(head, self.git(wt, 'rev-parse', 'HEAD'))

    def test_publish_branch_retains_tree_until_complete(self):
        repo, wt, r = self.code_review(remote=True)
        self.cli('git-publish', 'task1', '--commit-message', 'Update task content')
        self.assertTrue(wt.exists())
        self.assertFalse(Path(str(self.log) + '.closed').exists())
        head = self.git(wt, 'rev-parse', 'HEAD')
        self.cli('git-publish', 'task1')
        self.assertEqual(self.git(wt, 'rev-parse', 'HEAD'), head)
        self.cli('complete', 'task1')
        self.assertFalse(wt.exists())

    def test_complete_requires_message_before_staging_and_can_retry(self):
        repo, wt, r = self.code_review()
        before = self.git(wt, "rev-parse", "HEAD")
        status = self.git(wt, "status", "--porcelain")
        for args in ((), ("--commit-message", "   ")):
            result = self.cli("complete", "task1", *args, ok=False)
            self.assertEqual(result["status"], "review")
            self.assertIn("--commit-message", result["git_completion"]["error"])
            self.assertEqual(self.git(wt, "rev-parse", "HEAD"), before)
            self.assertEqual(self.git(repo, "rev-parse", "HEAD"), before)
            self.assertEqual(self.git(wt, "status", "--porcelain"), status)
            self.assertFalse(any(c[:2] == ["tab", "close"] for c in self.calls()))
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        self.assertEqual(self.git(repo, "log", "-1", "--format=%s"),
                         "Update example content and add task artifact")

    def test_complete_keeps_existing_commit_without_message(self):
        repo, wt, r = self.code_review()
        self.git(wt, "add", "--all")
        self.git(wt, "commit", "-m", "Update example content and add task artifact")
        before = self.git(wt, "rev-parse", "HEAD")
        self.cli("complete", "task1")
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), before)
        self.assertFalse(wt.exists())

    def test_complete_without_origin_commits_and_merges_main(self):
        repo, wt, r = self.code_review()
        result = self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        self.assertEqual(result["status"], "done")
        self.assertEqual((repo / "example.txt").read_text(), "task change")
        self.assertEqual((repo / "added.txt").read_text(), "task artifact")
        self.assertEqual(self.git(repo, "status", "--porcelain"), "")
        self.assertFalse(wt.exists())
        head = self.git(repo, "rev-parse", "HEAD")
        self.assertEqual(self.git(repo, "log", "-1", "--format=%s"),
                         "Update example content and add task artifact")
        self.cli("complete", "task1")
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), head)
        self.assertTrue((self.root / "runs" / r["id"] / "git-completion.md").exists())

    def test_complete_origin_pushes_feature_without_local_merge_removes_worktree(self):
        repo, wt, r = self.code_review(remote=True)
        before = self.git(repo, "rev-parse", "HEAD")
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        branch = r["worktrees"][0]["branch"]
        origin = self.root / "origin.git"
        feature = self.git(origin, "rev-parse", "refs/heads/" + branch)
        self.assertEqual(feature, self.git(repo, "rev-parse", branch))
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), before)
        self.assertEqual(self.git(origin, "rev-parse", "main"), before)
        self.assertEqual(self.git(origin, "show", branch + ":example.txt"), "task change")
        self.assertFalse(wt.exists())
        self.assertTrue((self.root / "runs" / r["id"] / "result.md").exists())
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")

    def test_branch_completion_removes_all_ignored_data(self):
        repo, wt, r = self.code_review(remote=True)
        (wt / ".gitignore").write_text("backend/.venv/\ntarget/\nprivate/\n")
        for name in ('backend/.venv/.gitignore', 'target/debug/program', 'private/local.txt'):
            file = wt / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text('unclassified local data')
        external = self.root / 'external-data'
        external.write_text('must survive')
        (wt / 'private' / 'outside').symlink_to(external)
        builds = self.root / 'runs' / r['id'] / 'builds'
        builds.mkdir(exist_ok=True)
        (builds / 'legacy.json').write_text(json.dumps(dict(status='completed', outputs=['target'])))
        self.git(repo, 'worktree', 'lock', str(wt))
        result = self.cli('complete', 'task1', '--commit-message', 'Update task content')
        self.assertEqual(result['status'], 'done')
        self.assertEqual(external.read_text(), 'must survive')
        self.assertFalse(wt.exists())
        self.assertTrue(result['git_completion']['repositories'][0]['removed'])

    def test_complete_cleanup_matrix_and_keep_exception(self):
        # Other matrix combinations are covered by the existing main/branch tests.
        repo, wt, r = self.code_review(remote=False, git_mode="branch")
        self.cli("complete", "task1", "--commit-message", "Save local branch")
        self.assertFalse(wt.exists())
        self.assertEqual((repo / "added.txt").read_text(), "task artifact")
        self.assertTrue(self.cli("run", r["id"])["git_completion"]["repositories"][0]["removed"])

    def test_complete_preserves_tree_used_by_another_task(self):
        repo, wt, r = self.code_review()
        self.create('task2', '--agent-review-policy', 'manual')
        self.env['FAKE_WORKSPACE_ID'] = 'w9'
        second = self.start('task2')
        state_file = self.root / 'runs' / second['id'] / 'state.json'
        state = json.loads(state_file.read_text())
        state['cwd'] = str(wt / 'nested')
        state_file.write_text(json.dumps(state))
        self.env.pop('FAKE_WORKSPACE_ID')
        self.env['FAKE_WORKSPACE_PATH'] = str(wt)
        result = self.cli('complete', 'task1', '--commit-message', 'Save task changes')
        self.assertEqual(result['status'], 'done')
        item = result['git_completion']['repositories'][0]
        self.assertEqual(item['used_by'], [dict(task='task2', run=second['id'])])
        self.assertTrue(item['kept'])
        self.assertTrue(wt.exists())
        self.cli('complete', 'task1')
        self.assertTrue(wt.exists())

    def test_complete_preserves_worktree_referenced_through_alias(self):
        repo, wt, r = self.code_review()
        self.create('task2', '--agent-review-policy', 'manual')
        self.env['FAKE_WORKSPACE_ID'] = 'w9'
        second = self.start('task2')
        alias = self.root / 'shared-tree-alias'
        alias.symlink_to(wt, target_is_directory=True)
        state_file = self.root / 'runs' / second['id'] / 'state.json'
        state = json.loads(state_file.read_text())
        state['worktrees'] = [dict(path=str(alias))]
        state_file.write_text(json.dumps(state))
        self.env.pop('FAKE_WORKSPACE_ID')
        self.env['FAKE_WORKSPACE_PATH'] = str(wt)
        result = self.cli('complete', 'task1', '--commit-message', 'Save task changes')
        self.assertEqual(result['status'], 'done')
        self.assertEqual(result['git_completion']['repositories'][0]['used_by'],
                         [dict(task='task2', run=second['id'])])
        self.assertTrue(wt.exists())

    def test_complete_ignores_unregistered_process_cwd(self):
        repo, wt, r = self.code_review()
        proc = subprocess.Popen(['sleep', '60'], cwd=wt)
        try:
            result = self.cli('complete', 'task1', '--commit-message', 'Save task changes')
            self.assertEqual(result['status'], 'done')
            self.assertFalse(wt.exists())
            self.assertIsNone(proc.poll())
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_complete_remove_failure_retries_only_removal(self):
        repo, wt, r = self.code_review()
        failure = self.fail_worktree_remove(wt)
        result = self.cli("complete", "task1", "--commit-message", "Save task changes", ok=False)
        self.assertEqual(result["worktree_cleanup"]["status"], "failed")
        problem = self.cli('show', 'tasks', 'task1')['completion_problem']
        self.assertIn('worktree_cleanup', problem['error'])
        state = self.cli("run", r["id"])
        self.assertTrue(state["git_completion"]["repositories"][0]["removal_pending"])
        self.assertTrue(wt.is_dir())
        self.assertFalse(Path(str(self.log) + ".workspace-closed").exists())
        commit = self.git(wt, "rev-parse", "HEAD")
        failure.unlink()
        self.cli("complete", "task1")
        self.assertFalse(wt.exists())
        self.assertFalse(wt.parent.exists())
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), commit)

    def configure_worktrees_root(self, root):
        runtime = self.root / 'bindings/runtime.json'
        runtime.parent.mkdir(exist_ok=True)
        runtime.write_text(json.dumps(dict(worktrees_root=str(root))))

    def test_complete_removes_only_empty_parent_under_configured_root(self):
        root = self.root / 'custom'
        subdir = self.root / 'subdir'
        subdir.mkdir()
        self.configure_worktrees_root(subdir / '..' / 'custom')
        repo, wt, run = self.code_review()
        self.assertEqual(wt.parent, root / 'task1')
        sibling = root / 'task2'
        sibling.mkdir()
        self.cli('complete', 'task1', '--commit-message', 'Save task changes')
        self.assertFalse(wt.parent.exists())
        self.assertTrue(sibling.is_dir())
        self.assertTrue(subdir.is_dir())

    def test_complete_checks_links_before_parent_components(self):
        subdir = self.root / 'subdir'
        subdir.mkdir()
        self.configure_worktrees_root(subdir / '..' / 'custom')
        repo, wt, run = self.code_review()
        target = self.root / 'other'
        subdir.rename(target)
        subdir.symlink_to(target, target_is_directory=True)
        self.cli('complete', 'task1', '--commit-message', 'Save task changes')
        self.assertFalse(wt.exists())
        self.assertTrue(wt.parent.is_dir())
        self.assertTrue(subdir.is_symlink())
        self.assertTrue(target.is_dir())

    def test_complete_preserves_unrelated_parent_contents(self):
        repo, wt, run = self.code_review()
        note = wt.parent / '.note'
        note.write_text('other data')
        self.cli('complete', 'task1', '--commit-message', 'Save task changes')
        self.assertFalse(wt.exists())
        self.assertEqual(note.read_text(), 'other data')

    def test_complete_leaves_parent_of_relocated_worktree(self):
        repo, wt, run = self.code_review()
        moved = self.root / 'other' / 'task1' / wt.name
        moved.parent.mkdir(parents=True)
        self.git(repo, 'worktree', 'move', str(wt), str(moved))
        path = self.root / 'runs' / run['id'] / 'state.json'
        state = json.loads(path.read_text())
        state['worktrees'][0]['path'] = state['cwd'] = str(moved)
        state['repository_workspace']['path'] = str(moved)
        path.write_text(json.dumps(state))
        self.cli('complete', 'task1', '--commit-message', 'Save task changes')
        self.assertFalse(moved.exists())
        self.assertTrue(moved.parent.is_dir())
        self.assertTrue(wt.parent.is_dir())

    def interrupted_removal(self):
        repo, wt, run = self.code_review()
        failure = self.fail_worktree_remove(wt)
        self.cli('complete', 'task1', '--commit-message', 'Save task changes', ok=False)
        failure.unlink()
        # Git finished but the process did not checkpoint the removal.
        self.git(repo, 'worktree', 'remove', str(wt))
        return wt

    def test_complete_recovers_after_git_removal(self):
        wt = self.interrupted_removal()
        result = self.cli('complete', 'task1')
        self.assertTrue(result['git_completion']['repositories'][0]['removed'])
        self.assertFalse(wt.parent.exists())

    def test_complete_preserves_replaced_worktrees_root(self):
        wt = self.interrupted_removal()
        root = wt.parent.parent
        target = self.root / 'outside'
        root.rename(target)
        root.symlink_to(target, target_is_directory=True)
        self.cli('complete', 'task1')
        self.assertTrue(root.is_symlink())
        self.assertTrue((target / 'task1').is_dir())

    def test_complete_does_not_follow_new_root_alias_to_saved_path(self):
        wt = self.interrupted_removal()
        alias = self.root / 'alias'
        alias.symlink_to(wt.parent.parent, target_is_directory=True)
        runtime = self.root / 'bindings/runtime.json'
        runtime.write_text(json.dumps(dict(worktrees_root=str(alias))))
        # Select the updated bindings explicitly so MCP starts a new session.
        self.env['CONTROL_PLANE_BINDINGS'] = str(runtime.parent)
        self.cli('complete', 'task1')
        self.assertTrue(wt.parent.is_dir())

    def test_complete_preserves_replaced_task_directory(self):
        wt = self.interrupted_removal()
        target = self.root / 'outside'
        wt.parent.rename(target)
        wt.parent.symlink_to(target, target_is_directory=True)
        self.cli('complete', 'task1')
        self.assertTrue(wt.parent.is_symlink())
        self.assertTrue(target.is_dir())

    def test_completed_publication_cleanup_after_main_advances(self):
        repo, wt, run = self.code_review(remote=True, git_mode='main')
        failure = self.fail_worktree_remove(wt)
        result = self.cli('complete', 'task1', '--commit-message', 'Save changes', ok=False)
        publication = result['git_completion']
        (repo / 'later.txt').write_text('Later work')
        self.git(repo, 'add', '.')
        self.git(repo, 'commit', '-m', 'Advance main')
        self.git(repo, 'push', 'origin', 'main')
        head = self.git(repo, 'rev-parse', 'HEAD')
        failure.unlink()
        # A retry must not push, even if a hook now refuses publication.
        hook = self.root / 'origin.git/hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        result = self.cli('complete', 'task1')
        observed = result['git_completion']
        observed['repositories'][0].pop('removed')
        self.assertEqual(observed, publication)
        self.assertEqual(self.git(repo, 'rev-parse', 'HEAD'), head)
        self.assertFalse(wt.exists())
        self.cli('complete', 'task1')

    def test_completed_publication_without_cleanup_does_not_push_again(self):
        repo, wt, run = self.code_review(remote=True, git_mode='main')
        self.fail_worktree_remove(wt)
        publication = self.cli('complete', 'task1', '--commit-message', 'Save changes', ok=False)['git_completion']
        path = self.root / 'runs' / run['id'] / 'state.json'
        state = json.loads(path.read_text())
        state.pop('worktree_cleanup')
        path.write_text(json.dumps(state))
        (repo / 'later.txt').write_text('Later')
        self.git(repo, 'add', '.')
        self.git(repo, 'commit', '-m', 'Advance main')
        self.git(repo, 'push', 'origin', 'main')
        hook = self.root / 'origin.git/hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        result = self.cli('complete', 'task1', ok=False)
        self.assertEqual(result['git_completion'], publication)
        self.assertEqual(result['worktree_cleanup']['status'], 'failed')
        self.assertTrue(wt.exists())

    def test_historical_keep_worktree_blocks_retry(self):
        repo, wt, run = self.code_review()
        failure = self.fail_worktree_remove(wt)
        self.cli('complete', 'task1', '--commit-message', 'Save changes', ok=False)
        failure.unlink()
        directory = self.root / 'runs' / run['id']
        (directory / 'completion-request.json').write_text(json.dumps(dict(
            task='task1', run=run['id'], status='failed', keep_worktree=True)))
        result = self.cli('complete', 'task1', ok=False)
        self.assertIn('keep_worktree', result['error'])
        self.assertTrue(wt.exists())

    def test_historical_keep_is_checked_before_detaching_own_pane(self):
        repo, wt, run = self.code_review()
        failure = self.fail_worktree_remove(wt)
        self.cli('complete', 'task1', '--commit-message', 'Save changes', ok=False)
        failure.unlink()
        directory = self.root / 'runs' / run['id']
        request = directory / 'completion-request.json'
        self.env['HERDR_PANE_ID'] = run['pane']
        for source in ('request', 'cleanup'):
            with self.subTest(source=source):
                state_path = directory / 'state.json'
                state = json.loads(state_path.read_text())
                state['worktree_cleanup']['keep'] = source == 'cleanup'
                state_path.write_text(json.dumps(state))
                request.write_text(json.dumps(dict(task='task1', run=run['id'], status='failed',
                                                   keep_worktree=source == 'request')))
                original = request.read_bytes()
                state_before = state_path.read_bytes()
                for _ in range(2):
                    result = self.cli('complete', 'task1', ok=False)
                    self.assertIn('keep_worktree', result['error'])
                    self.assertEqual(request.read_bytes(), original)
                    self.assertEqual(state_path.read_bytes(), state_before)
                    self.assertTrue(wt.exists())

    def test_complete_secret_settings_are_never_staged(self):
        repo, wt, r = self.code_review()
        (wt / ".env").write_text("LOCAL_SETTING=value")
        head = self.git(wt, "rev-parse", "HEAD")
        result = self.cli("complete", "task1", "--commit-message", "Save task changes", ok=False)
        self.assertIn(".env", result["git_completion"]["error"])
        self.assertEqual(self.git(wt, "rev-parse", "HEAD"), head)
        self.assertEqual(self.git(wt, "diff", "--cached", "--name-only"), "")
        self.assertTrue(wt.exists())

    def test_complete_changed_tree_after_cleanup_failure_is_not_committed(self):
        repo, wt, r = self.code_review()
        failure = self.fail_worktree_remove(wt)
        self.cli("complete", "task1", "--commit-message", "Save task changes", ok=False)
        head = self.git(wt, "rev-parse", "HEAD")
        failure.unlink()
        (wt / "added.txt").write_text("new unreviewed changes")
        result = self.cli("complete", "task1", "--commit-message", "Must not create a commit", ok=False)
        self.assertIn("Git", result["worktree_cleanup"]["error"])
        self.assertEqual(self.git(wt, "rev-parse", "HEAD"), head)
        self.assertEqual((wt / "added.txt").read_text(), "new unreviewed changes")

    def test_complete_multi_repository_partial_removal_retry(self):
        repo, wt, r = self.code_review()
        second = self.root / 'second'
        self.git(self.root, 'clone', str(repo), str(second))
        self.git(second, 'remote', 'remove', 'origin')
        self.git(second, 'config', 'user.name', 'Test')
        self.git(second, 'config', 'user.email', 'test@example.com')
        second_wt = wt.parent / ('1-' + r['id'])
        self.git(second, 'worktree', 'add', '-b', 'feature', str(second_wt))
        (second_wt / '.gitignore').write_text('local.txt\n')
        (second_wt / 'local.txt').write_text('local data')
        state_file = self.root / 'runs' / r['id'] / 'state.json'
        state = json.loads(state_file.read_text())
        state['worktrees'].append(dict(repository=str(second), path=str(second_wt),
                                      branch='feature', main_branch='main'))
        state_file.write_text(json.dumps(state))
        failure = self.fail_worktree_remove(second_wt)
        result = self.cli('complete', 'task1', '--commit-message', 'Save both repositories', ok=False)
        self.assertFalse(wt.exists())
        self.assertTrue(second_wt.exists())
        first_error = result['worktree_cleanup']['first_error']
        failure.unlink()
        result = self.cli('complete', 'task1')
        self.assertFalse(second_wt.exists())
        self.assertFalse(wt.parent.exists())
        self.assertEqual(result['worktree_cleanup']['first_error'], first_error)
        self.assertEqual(len(result['worktree_cleanup']['attempts']), 2)

    def test_complete_removes_verified_python_bytecode(self):
        import py_compile
        repo, wt, r = self.code_review()
        (wt / ".gitignore").write_text("__pycache__/\n")
        module = wt / "module.py"
        module.write_text("VALUE = 1\n")
        py_compile.compile(str(module), doraise=True)
        self.cli("complete", "task1", "--commit-message", "Add Python module")
        self.assertFalse(wt.exists())
        self.assertEqual((repo / "module.py").read_text(), "VALUE = 1\n")

    def test_complete_removes_tree_with_open_file_and_mapping(self):
        import mmap
        repo, wt, r = self.code_review()
        with (wt / 'example.txt').open('rb') as source:
            with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as mapping:
                result = self.cli('complete', 'task1', '--commit-message', 'Save task changes')
                self.assertEqual(result['status'], 'done')
                self.assertFalse(wt.exists())
                self.assertTrue(mapping[:])

    def test_complete_removes_hidden_local_changes(self):
        repo, wt, r = self.code_review()
        self.git(wt, 'update-index', '--skip-worktree', 'example.txt')
        (wt / 'example.txt').write_text('hidden local data')
        self.cli('complete', 'task1', '--commit-message', 'Save task changes')
        self.assertFalse(wt.exists())

    def test_complete_own_tab_removes_tree_from_detached_request(self):
        repo, wt, r = self.code_review()
        self.env['HERDR_PANE_ID'] = 'w7:p1'
        self.cli('complete', 'task1', '--commit-message', 'Save task changes')
        request = self.wait_completion(r)
        self.assertNotIn('keep_worktree', request)
        self.assertFalse(wt.exists())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux temporary storage')
    def test_complete_retries_only_temporary_cleanup_after_socket_closes(self):
        repo, wt, run = self.code_review()
        result = subprocess.run(
            [str(BINARY), 'temp-exec', '--run', run['id'], '--', 'printenv', 'TMPDIR'],
            env=self.env, check=True, capture_output=True, text=True, timeout=10,
        )
        scratch = Path(result.stdout.strip())
        path = scratch / 'service.sock'
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as service:
            # Use a short bind path and close the directory fd before cleanup
            # so that only the bound endpoint keeps the directory busy.
            fd = os.open(scratch, os.O_DIRECTORY)
            try:
                service.bind(f'/proc/self/fd/{fd}/{path.name}')
            finally:
                os.close(fd)
            # A stream socket is already live before listen().
            first = self.cli('complete', 'task1', '--commit-message', 'Save task changes', ok=False)
            self.assertEqual(first['status'], 'done')
            self.assertEqual(first['cleanup']['status'], 'closed')
            self.assertEqual(first['temporary_cleanup']['status'], 'failed')
            self.assertTrue(path.is_socket())
            row = self.cli('tasks')[0]
            self.assertEqual(row['status'], 'done')
            self.assertEqual(row['completion_problem']['stages']['cleanup'], 'closed')
            self.assertEqual(row['completion_problem']['stages']['temporary_cleanup'], 'failed')
        head = self.git(repo, 'rev-parse', 'HEAD')
        self.assertFalse(wt.exists())
        calls = self.calls()
        # Prevent any new Git command from succeeding on retry.
        blocker = self.root / 'bin' / 'git'
        blocker.write_text('#!/bin/sh\nexit 99\n')
        blocker.chmod(0o755)
        second = self.cli('complete', 'task1')
        self.assertEqual(second['temporary_cleanup']['items'][0]['status'], 'removed')
        self.assertFalse(scratch.exists())
        self.assertEqual(second['cleanup'], first['cleanup'])
        self.assertEqual(second['git_completion'], first['git_completion'])
        self.assertEqual(self.calls(), calls)
        self.assertEqual(self.git(repo, 'rev-parse', 'HEAD'), head)


    def test_complete_main_removed_tree_close_retry_never_calls_git(self):
        repo, wt, r = self.code_review()
        self.env["FAKE_WORKSPACE_CLOSE_FAIL"] = "before"
        out = self.cli("complete", "task1", "--commit-message", "Save task changes", ok=False)
        self.assertEqual(out["cleanup"]["status"], "failed")
        self.assertFalse(wt.exists())
        blocker = self.root / "git"
        blocker.write_text("#!/bin/sh\nexit 99\n")
        blocker.chmod(0o755)
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        self.env.pop("FAKE_WORKSPACE_CLOSE_FAIL")
        self.assertEqual(self.cli("complete", "task1")["cleanup"]["status"], "closed")

    def test_complete_new_report_after_cleanup_failure_requires_decision(self):
        repo, wt, r = self.code_review()
        failure = self.fail_worktree_remove(wt)
        self.cli("complete", "task1", "--commit-message", "Save task changes", ok=False)
        failure.unlink()
        # Model a revised submission restored from persisted review state.
        state_file = self.root / "runs" / r["id"] / "state.json"
        state = json.loads(state_file.read_text())
        state["result_revision"] += 1
        state_file.write_text(json.dumps(state))
        result = self.cli("complete", "task1", ok=False)
        self.assertIn("Отчёт изменился", result["worktree_cleanup"]["error"])
        self.assertTrue(wt.exists())

    def test_complete_cancel_after_cleanup_failure_preserves_tree(self):
        repo, wt, r = self.code_review()
        self.fail_worktree_remove(wt)
        self.cli("complete", "task1", "--commit-message", "Save task changes", ok=False)
        result = self.cli("complete", "task1", "--status", "cancelled")
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["worktree_cleanup"]["status"], "cancelled")
        self.assertTrue(wt.exists())
        self.assertEqual((wt / "added.txt").read_text(), "task artifact")

    def test_complete_cancel_after_failed_push_preserves_work(self):
        repo, wt, r = self.code_review(remote=True)
        hook = self.root / "origin.git/hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.cli("complete", "task1", "--commit-message", "Save task changes", ok=False)
        result = self.cli("complete", "task1", "--status", "cancelled")
        self.assertEqual(result["status"], "cancelled")
        self.assertTrue(wt.exists())
        self.assertEqual((wt / "added.txt").read_text(), "task artifact")
        self.assertEqual(self.cli('tasks'), [])
        self.assertFalse(any(n.get('kind') == 'completion_failure' for n in self.cli('notifications')))

    def test_complete_removes_worktree_local_git_config(self):
        repo, wt, r = self.code_review()
        self.git(repo, 'config', 'extensions.worktreeConfig', 'true')
        self.git(wt, 'config', '--worktree', 'demo.local', 'local setting')
        self.cli('complete', 'task1', '--commit-message', 'Save task changes')
        self.assertFalse(wt.exists())

    def test_complete_recovers_legacy_branch_removal_without_new_phase(self):
        repo, wt, r = self.code_review(remote=True)
        self.cli("git-publish", "task1", "--commit-message", "Save task changes")
        self.git(repo, "worktree", "remove", str(wt))
        state_file = self.root / "runs" / r["id"] / "state.json"
        state = json.loads(state_file.read_text())
        self.assertNotIn("worktree_cleanup", state)
        state["git_completion"]["status"] = "failed"
        state["git_completion"]["error"] = "Legacy removal interrupted"
        state_file.write_text(json.dumps(state))
        self.cli("complete", "task1")
        self.assertTrue(self.cli("run", r["id"])["git_completion"]["repositories"][0]["removed"])
        self.assertFalse(wt.exists())

    def test_complete_push_rejection_retains_worktree_and_review_then_retries(self):
        repo, wt, r = self.code_review(remote=True)
        hook = self.root / "origin.git" / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        result = self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact", ok=False)
        self.assertEqual(result["status"], "review")
        self.assertEqual(result["git_completion"]["status"], "failed")
        self.assertTrue(wt.exists())
        self.assertFalse(Path(str(self.log) + ".closed").exists())
        commit = self.git(wt, "rev-parse", "HEAD")
        hook.unlink()
        self.cli("complete", "task1")
        self.assertEqual(self.git(repo, "rev-parse", r["worktrees"][0]["branch"]), commit)
        self.assertFalse(wt.exists())

    def test_complete_dirty_main_preserves_both_trees(self):
        repo, wt, r = self.code_review()
        (repo / "example.txt").write_text("user edit")
        before = self.git(wt, "rev-parse", "HEAD")
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact", ok=False)
        self.assertEqual(self.git(wt, "rev-parse", "HEAD"), before)
        self.assertEqual((repo / "example.txt").read_text(), "user edit")
        self.assertEqual((wt / "example.txt").read_text(), "task change")
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")

    def test_complete_diverged_local_main_merges_and_conflict_aborts(self):
        repo, wt, r = self.code_review()
        (repo / "other.txt").write_text("parallel change")
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-m", "parallel")
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        self.assertEqual(self.git(repo, "log", "-1", "--format=%s"),
                         "Merge: Update example content and add task artifact")
        self.assertEqual((repo / "other.txt").read_text(), "parallel change")
        self.assertEqual((repo / "example.txt").read_text(), "task change")

    def test_complete_merge_conflict_leaves_review_and_clean_main(self):
        repo, wt, r = self.code_review()
        (repo / "example.txt").write_text("conflicting change")
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-m", "parallel conflicting")
        before = self.git(repo, "rev-parse", "HEAD")
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact", ok=False)
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), before)
        self.assertEqual(self.git(repo, "status", "--porcelain"), "")
        self.assertTrue(wt.exists())
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")

    def test_recover_publication_after_rebase(self):
        repo, wt, r = self.code_review(remote=True, git_mode="main")
        (repo / "example.txt").write_text("conflict")
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-m", "Parallel change")
        first = self.cli("complete", "task1", "--commit-message", "Save task changes", ok=False)
        old = first["git_completion"]["repositories"][0]["commit"]
        result = subprocess.run(["git", "-C", str(wt), "rebase", "main"], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.git(wt, "checkout", "--theirs", "example.txt")
        self.git(wt, "add", "example.txt")
        subprocess.run(["git", "-C", str(wt), "rebase", "--continue"], check=True,
                       env={**self.env, "GIT_EDITOR": "true"}, capture_output=True)
        new = self.git(wt, "rev-parse", "HEAD")
        self.cli("complete", "task1", ok=False)
        review = self.cli("review-request", "--run", r["id"])
        self.cli("review-claim", "--run", r["id"], "--id", review["id"], "--actor", "tester")
        verdict = self.root / "verdict.json"
        verdict.write_text(json.dumps(dict(version=review["version"], status="passed", conclusion="OK",
                                           findings=[], suggestions=[], evidence=["fixture"], limitations=[])))
        self.cli("review-conclude", "--run", r["id"], "--id", review["id"], "--actor", "tester", "--result", str(verdict))
        self.cli("review-release", "--run", r["id"], "--id", review["id"], "--actor", "tester", "--evidence", "finished")
        args = ("recover-publication", "task1", "--repository", str(repo), "--commit", new, "--review", review["id"])
        self.cli(*args, "--by", "other", ok=False)
        self.cli("recover-publication", "task1", "--repository", str(repo), "--commit", old, "--review", review["id"], ok=False)
        (wt / "unreviewed.txt").write_text("changed")
        self.cli(*args, ok=False)
        (wt / "unreviewed.txt").unlink()
        snapshot = Path(review["snapshot"])
        original_snapshot = snapshot.read_bytes()
        snapshot.write_text("{}")
        self.cli(*args, ok=False)
        snapshot.write_bytes(original_snapshot)
        self.cli(*args, ok=False)  # Origin still has the pre-conflict main.
        self.git(repo, "push", "origin", "main")
        for flag in ("--skip-worktree", "--assume-unchanged"):
            self.git(wt, "update-index", flag, "example.txt")
            self.cli(*args, ok=False)
            self.git(wt, "update-index", flag.replace("--", "--no-"), "example.txt")
        state_file = self.root / "runs" / r["id"] / "state.json"
        state = json.loads(state_file.read_text())
        state["git_completion"]["attempts"][-1]["status"] = "pending"
        state_file.write_text(json.dumps(state))
        self.cli(*args, ok=False)
        state["git_completion"]["attempts"][-1]["status"] = "failed"
        state_file.write_text(json.dumps(state))
        recovered = self.cli(*args)
        self.assertEqual(recovered["git_completion"]["recoveries"][0]["previous"]["commit"], old)
        self.assertEqual(recovered["git_completion"]["repositories"][0]["commit"], new)
        self.assertEqual(len(self.cli(*args)["git_completion"]["recoveries"]), 1)
        self.git(wt, "update-index", "--skip-worktree", "example.txt")
        self.cli("complete", "task1", ok=False)
        self.git(wt, "update-index", "--no-skip-worktree", "example.txt")
        (wt / "unreviewed.txt").write_text("changed")
        self.cli("complete", "task1", ok=False)
        self.assertTrue(wt.exists())
        (wt / "unreviewed.txt").unlink()
        self.cli("task-set", "task1", "--goal", "Уточнённая цель")
        self.cli("complete", "task1", ok=False)
        newer = self.cli("review-request", "--run", r["id"])
        self.cli("review-claim", "--run", r["id"], "--id", newer["id"], "--actor", "tester2")
        verdict.write_text(json.dumps(dict(version=newer["version"], status="passed", conclusion="OK",
                                           findings=[], suggestions=[], evidence=["fixture"], limitations=[])))
        self.cli("review-conclude", "--run", r["id"], "--id", newer["id"], "--actor", "tester2", "--result", str(verdict))
        self.cli("review-release", "--run", r["id"], "--id", newer["id"], "--actor", "tester2", "--evidence", "finished")
        rebound = self.cli("recover-publication", "task1", "--repository", str(repo), "--commit", new, "--review", newer["id"])
        self.assertEqual(len(rebound["git_completion"]["recoveries"]), 2)
        hook = self.root / "origin.git" / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.cli("complete", "task1", ok=False)
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), new)
        hook.unlink()
        self.cli("complete", "task1")
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), new)
        self.assertEqual(self.git(self.root / "origin.git", "rev-parse", "main"), new)
        self.assertFalse(wt.exists())

    def test_recover_publication_after_partial_multi_repository_merge(self):
        repo, wt, r = self.code_review()
        second = self.root / "second"
        self.git(self.root, "clone", str(repo), str(second))
        self.git(second, "remote", "remove", "origin")
        self.git(second, "config", "user.name", "Test")
        self.git(second, "config", "user.email", "test@example.com")
        second_wt = self.root / "second-wt"
        self.git(second, "worktree", "add", "-b", "feature", str(second_wt))
        (second_wt / "example.txt").write_text("second task")
        self.git(second_wt, "add", ".")
        self.git(second_wt, "commit", "-m", "Second task")
        (second / "example.txt").write_text("second conflict")
        self.git(second, "add", ".")
        self.git(second, "commit", "-m", "Second parallel change")
        state_file = self.root / "runs" / r["id"] / "state.json"
        state = json.loads(state_file.read_text())
        state["worktrees"].append(dict(repository=str(second), path=str(second_wt), branch="feature", main_branch="main"))
        state_file.write_text(json.dumps(state))
        failed = self.cli("complete", "task1", "--commit-message", "Save task changes", ok=False)
        self.assertTrue(failed["git_completion"]["repositories"][0]["published"])
        first_head = self.git(repo, "rev-parse", "HEAD")
        self.assertNotEqual(subprocess.run(["git", "-C", str(second_wt), "rebase", "main"], capture_output=True).returncode, 0)
        self.git(second_wt, "checkout", "--theirs", "example.txt")
        self.git(second_wt, "add", "example.txt")
        subprocess.run(["git", "-C", str(second_wt), "rebase", "--continue"], check=True,
                       env={**self.env, "GIT_EDITOR": "true"}, capture_output=True)
        candidate = self.git(second_wt, "rev-parse", "HEAD")
        review = self.cli("review-request", "--run", r["id"])
        self.cli("review-claim", "--run", r["id"], "--id", review["id"], "--actor", "tester")
        verdict = self.root / "verdict.json"
        verdict.write_text(json.dumps(dict(version=review["version"], status="passed", conclusion="OK",
                                           findings=[], suggestions=[], evidence=["fixture"], limitations=[])))
        self.cli("review-conclude", "--run", r["id"], "--id", review["id"], "--actor", "tester", "--result", str(verdict))
        self.cli("review-release", "--run", r["id"], "--id", review["id"], "--actor", "tester", "--evidence", "finished")
        self.cli("recover-publication", "task1", "--repository", str(repo), "--commit", first_head, "--review", review["id"], ok=False)
        self.cli("recover-publication", "task1", "--repository", str(second), "--commit", candidate, "--review", review["id"])
        self.cli("complete", "task1")
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), first_head)
        self.assertEqual(self.git(second, "rev-parse", "HEAD"), candidate)
        self.assertFalse(wt.exists())
        self.assertFalse(second_wt.exists())

    def test_recover_retry_after_multiple_fast_forwards_and_failed_push(self):
        repo, wt, r = self.code_review(remote=True, git_mode="main")
        second = self.root / "second"
        self.git(self.root, "clone", str(repo), str(second))
        self.git(second, "remote", "remove", "origin")
        self.git(second, "config", "user.name", "Test")
        self.git(second, "config", "user.email", "test@example.com")
        remote = self.root / "second.git"
        remote.mkdir()
        self.git(remote, "init", "--bare", "-b", "main")
        self.git(second, "remote", "add", "origin", str(remote))
        self.git(second, "push", "origin", "main")
        second_wt = self.root / "second-wt"
        self.git(second, "worktree", "add", "-b", "feature", str(second_wt))
        (second_wt / "example.txt").write_text("second task")
        self.git(second_wt, "add", ".")
        self.git(second_wt, "commit", "-m", "Second task")
        state_file = self.root / "runs" / r["id"] / "state.json"
        state = json.loads(state_file.read_text())
        state["worktrees"].append(dict(repository=str(second), path=str(second_wt), branch="feature", main_branch="main"))
        state_file.write_text(json.dumps(state))
        for repository in (repo, second):
            (repository / "example.txt").write_text("conflict")
            self.git(repository, "add", ".")
            self.git(repository, "commit", "-m", "Parallel change")
            self.git(repository, "push", "origin", "main")
        self.cli("complete", "task1", "--commit-message", "Save task changes", ok=False)
        for tree in (wt, second_wt):
            self.assertNotEqual(subprocess.run(["git", "-C", str(tree), "rebase", "main"], capture_output=True).returncode, 0)
            self.git(tree, "checkout", "--theirs", "example.txt")
            self.git(tree, "add", "example.txt")
            subprocess.run(["git", "-C", str(tree), "rebase", "--continue"], check=True,
                           env={**self.env, "GIT_EDITOR": "true"}, capture_output=True)
        first_head = self.git(wt, "rev-parse", "HEAD")
        second_head = self.git(second_wt, "rev-parse", "HEAD")
        review = self.cli("review-request", "--run", r["id"])
        self.cli("review-claim", "--run", r["id"], "--id", review["id"], "--actor", "tester")
        verdict = self.root / "verdict.json"
        verdict.write_text(json.dumps(dict(version=review["version"], status="passed", conclusion="OK",
                                           findings=[], suggestions=[], evidence=["fixture"], limitations=[])))
        self.cli("review-conclude", "--run", r["id"], "--id", review["id"], "--actor", "tester", "--result", str(verdict))
        self.cli("review-release", "--run", r["id"], "--id", review["id"], "--actor", "tester", "--evidence", "finished")
        self.cli("recover-publication", "task1", "--repository", str(repo), "--commit", first_head, "--review", review["id"])
        hook = remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        failed = self.cli("complete", "task1", ok=False)
        self.assertTrue(failed["git_completion"]["repositories"][0]["published"])
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), first_head)
        self.assertEqual(self.git(second, "rev-parse", "HEAD"), second_head)
        hook.unlink()
        (second / "foreign.txt").write_text("unreviewed")
        self.git(second, "add", "foreign.txt")
        self.git(second, "commit", "-m", "Unreviewed parallel change")
        self.cli("complete", "task1", ok=False)
        self.git(second, "reset", "--hard", second_head)
        self.cli("complete", "task1")
        self.assertEqual(self.git(remote, "rev-parse", "main"), second_head)
        self.assertEqual(self.git(self.root / "origin.git", "rev-parse", "main"), first_head)
        self.assertFalse(wt.exists())
        self.assertFalse(second_wt.exists())

    def test_complete_worktree_on_main_pushes_main_and_removes_tree(self):
        repo, wt, r = self.code_review(remote=True)
        # Git permits main in a linked tree when the primary tree is detached.
        self.git(repo, "checkout", "--detach")
        self.git(repo, "branch", "-d", "main")
        self.git(wt, "branch", "-m", "main")
        state_file = self.root / "runs" / r["id"] / "state.json"
        state = json.loads(state_file.read_text())
        state["worktrees"][0]["branch"] = "main"
        state_file.write_text(json.dumps(state))
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        self.assertEqual(self.git(self.root / "origin.git", "show", "main:example.txt"), "task change")
        self.assertFalse(wt.exists())
        self.assertEqual(self.cli("run", r["id"])["git_completion"]["status"], "completed")

    def test_complete_temporary_branch_merges_main_and_pushes_origin(self):
        repo, wt, r = self.code_review(remote=True, git_mode="main")
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        self.assertEqual((repo / "example.txt").read_text(), "task change")
        self.assertEqual(self.git(self.root / "origin.git", "rev-parse", "main"), self.git(repo, "rev-parse", "HEAD"))
        refs = self.git(self.root / "origin.git", "for-each-ref", "--format=%(refname)")
        self.assertNotIn(r["worktrees"][0]["branch"], refs)
        self.assertFalse(wt.exists())

    def test_git_mode_can_be_selected_at_review(self):
        repo, wt, r = self.code_review(remote=True)
        self.cli("task-set", "task1", "--git-mode", "main")
        self.assertEqual(self.cli("show", "tasks", "task1")["git_mode"], "main")
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        self.assertEqual((repo / "example.txt").read_text(), "task change")

    def test_two_main_tasks_from_same_base_merge_and_push_both(self):
        repo, wt, r = self.code_review(remote=True, git_mode="main")
        self.create("task2", "--code", "--repo", str(repo), "--git-mode", "main", "--agent-review-policy", "manual")
        self.env['FAKE_WORKSPACE_ID'] = 'w9'
        second = self.start("task2")
        self.assertNotEqual(r['workspace'], second['workspace'])
        second_tree = Path(second["worktrees"][0]["path"])
        (second_tree / "second.txt").write_text("second task")
        self.cli("finish", "--run", second["id"], "--report", str(self.root / "report.md"))
        self.env.pop('FAKE_WORKSPACE_ID')
        self.env['FAKE_WORKSPACE_PATH'] = str(wt)
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        self.env['FAKE_WORKSPACE_ID'] = 'w9'
        self.env['FAKE_WORKSPACE_PATH'] = str(second_tree)
        self.cli("complete", "task2", "--commit-message", "Add second task file")
        self.assertEqual((repo / "example.txt").read_text(), "task change")
        self.assertEqual((repo / "second.txt").read_text(), "second task")
        self.assertEqual(self.git(self.root / "origin.git", "rev-parse", "main"), self.git(repo, "rev-parse", "HEAD"))

    def test_complete_cancel_keeps_unpublished_code_and_tree(self):
        repo, wt, r = self.code_review(remote=True)
        before = self.git(repo, "rev-parse", "HEAD")
        self.cli("complete", "task1", "--status", "cancelled")
        self.assertTrue(wt.exists())
        self.assertEqual(self.git(wt, "rev-parse", "HEAD"), before)
        self.assertEqual((wt / "example.txt").read_text(), "task change")
        self.assertNotIn("git_completion", self.cli("run", r["id"]))

    def test_complete_recovers_removed_tree_before_checkpoint(self):
        repo, wt, r = self.code_review(remote=True)
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        state_file = self.root / "runs" / r["id"] / "state.json"
        state = json.loads(state_file.read_text())
        state["worktree_cleanup"]["status"] = "pending"
        state["git_completion"]["repositories"][0]["removed"] = False
        # Model the actual boundary before Git checkpoint/acceptance/cleanup.
        state['status'] = 'review'
        state.pop('cleanup')
        state_file.write_text(json.dumps(state))
        task_file = self.root / 'tasks/task1.json'
        task = json.loads(task_file.read_text())
        task['status'] = 'review'
        task.pop('accepted')
        task_file.write_text(json.dumps(task))
        Path(str(self.log) + '.closed').unlink()
        Path(str(self.log) + '.workspace-closed').unlink()
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        self.assertTrue(self.cli("run", r["id"])["git_completion"]["repositories"][0]["removed"])

    def test_complete_rejects_edited_tree_after_failed_push(self):
        repo, wt, r = self.code_review(remote=True)
        hook = self.root / "origin.git" / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact", ok=False)
        hook.unlink()
        (wt / "example.txt").write_text("edit after checkpoint")
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact", ok=False)
        self.assertTrue(wt.exists())
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")

    def test_complete_freezes_delivery_mode_after_first_attempt(self):
        repo, wt, r = self.code_review(remote=True)
        hook = self.root / "origin.git" / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact", ok=False)
        self.cli("task-set", "task1", "--git-mode", "main")
        hook.unlink()
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact", ok=False)
        self.assertTrue(wt.exists())
        self.assertEqual((repo / "example.txt").read_text(), "original")
        self.cli("task-set", "task1", "--git-mode", "branch")
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        self.assertFalse(wt.exists())

    def test_complete_preserves_users_unfinished_merge_in_main(self):
        repo, wt, r = self.code_review()
        self.git(repo, "checkout", "-b", "user-branch")
        (repo / "other.txt").write_text("user merge")
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-m", "user branch")
        self.git(repo, "checkout", "main")
        self.git(repo, "merge", "--no-ff", "--no-commit", "user-branch")
        # Empty index still has MERGE_HEAD; complete must not abort this merge.
        self.git(repo, "reset", "HEAD", "--", "other.txt")
        (repo / "other.txt").unlink()
        merge_head = self.git(repo, "rev-parse", "MERGE_HEAD")
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact", ok=False)
        self.assertEqual(self.git(repo, "rev-parse", "MERGE_HEAD"), merge_head)

    def test_complete_failure_retains_status_and_can_retry(self):
        r = self.review()
        self.env["FAKE_CLOSE_FAIL"] = "1"
        result = self.cli("complete", "task1", ok=False)
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["cleanup"]["status"], "failed")
        self.assertEqual(self.cli("run", r["id"])["cleanup"]["status"], "failed")
        del self.env["FAKE_CLOSE_FAIL"]
        self.assertEqual(self.cli("complete", "task1")["cleanup"]["status"], "closed")

    def test_complete_rejects_wrong_reviewer_and_foreign_agents(self):
        self.review()
        self.cli("complete", "task1", "--by", "someone", ok=False)
        self.env["FAKE_OTHER_AGENT"] = "1"
        self.cli("complete", "task1", ok=False)
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")
        calls = self.calls()
        self.assertFalse(any(c[:2] == ["tab", "close"] for c in calls))

    def wait_completion(self, r, status="completed"):
        file = self.root / "runs" / r["id"] / "completion-request.json"
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            request = json.loads(file.read_text())
            if request["status"] == status:
                return request
            time.sleep(0.03)
        self.fail("Не дождались завершения: " + str(request))

    def test_complete_own_tab_detaches_and_closes_without_controller(self):
        r = self.review()
        notices = self.cli('notifications')
        self.env["HERDR_PANE_ID"] = "w7:p1"
        result = self.cli("complete", "task1", "--note", "Поручение пользователя")
        self.assertEqual(result["status"], "completion_requested")
        request = self.wait_completion(r)
        self.assertEqual(request["note"], "Поручение пользователя")
        self.assertEqual(self.cli("run", r["id"])["cleanup"]["status"], "closed")
        self.cli("complete", "task1")
        self.assertEqual(len([c for c in self.calls() if c[:2] == ["tab", "close"]]), 1)
        self.assertEqual(self.cli('notifications'), notices)

    def test_complete_own_tab_parallel_requests_do_not_duplicate(self):
        r = self.review()
        self.env.update(HERDR_PANE_ID="w7:p1", FAKE_CLOSE_DELAY="0.4")
        argv = [str(BINARY), "complete", "task1"]
        children = [subprocess.Popen(argv, env=self.env, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True) for _ in range(4)]
        for child in children:
            stdout, stderr = child.communicate(timeout=10)
            self.assertEqual(child.returncode, 0, stdout + stderr)
        self.wait_completion(r)
        self.assertEqual(len([c for c in self.calls() if c[:2] == ["tab", "close"]]), 1)

    def test_complete_own_tab_push_failure_retains_code_and_can_retry(self):
        repo, wt, r = self.code_review(remote=True)
        hook = self.root / "origin.git/hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.env["HERDR_PANE_ID"] = "w7:p1"
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        self.wait_completion(r, "failed")
        self.assertTrue(wt.exists())
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")
        self.assertFalse(any(c[:2] == ["tab", "close"] for c in self.calls()))
        hook.unlink()
        self.cli("complete", "task1")
        self.wait_completion(r)
        self.assertFalse(wt.exists())

    def test_complete_own_tab_main_merges_and_pushes(self):
        repo, wt, r = self.code_review(remote=True, git_mode="main")
        self.env["HERDR_PANE_ID"] = "w7:p1"
        self.cli("complete", "task1", "--commit-message", "Update example content and add task artifact")
        self.wait_completion(r)
        self.assertEqual((repo / "example.txt").read_text(), "task change")
        self.assertEqual(self.git(self.root / "origin.git", "rev-parse", "main"),
                         self.git(repo, "rev-parse", "HEAD"))
        self.assertEqual(self.cli("run", r["id"])["completion_request"]["status"], "completed")
        self.assertEqual(self.git(repo, "log", "-1", "--format=%s"),
                         "Update example content and add task artifact")

    def test_complete_own_tab_changed_namespace_refused(self):
        r = self.review()
        self.env.update(HERDR_PANE_ID="w7:p1", FAKE_SOCKET_SUFFIX=".changed")
        self.cli("complete", "task1", ok=False)
        self.wait_completion(r, "failed")
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")
        self.assertFalse(any(c[:2] == ["tab", "close"] for c in self.calls()))

    def test_complete_own_tab_herdr_failure_keeps_request_and_retries(self):
        r = self.review()
        self.env.update(HERDR_PANE_ID="w7:p1", FAKE_CLOSE_FAIL="1")
        self.cli("complete", "task1")
        self.wait_completion(r, "failed")
        self.assertEqual(self.cli("run", r["id"])["cleanup"]["status"], "failed")
        self.assertIn('completion_problem', self.cli('tasks')[0])
        notices = [n for n in self.cli('notifications') if n.get('kind') == 'completion_failure']
        self.assertEqual(len(notices), 1)
        del self.env["FAKE_CLOSE_FAIL"]
        self.cli("complete", "task1")
        self.wait_completion(r)
        self.assertEqual(self.cli('tasks'), [])
        self.assertFalse(any(n.get('kind') == 'completion_failure' for n in self.cli('notifications')))

    def test_complete_own_tab_cancel_keeps_worktree(self):
        repo, wt, r = self.code_review()
        self.env["HERDR_PANE_ID"] = "w7:p1"
        self.cli("complete", "task1", "--status", "cancelled")
        self.wait_completion(r)
        self.assertTrue(wt.exists())
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "cancelled")

    def test_complete_foreign_pane_in_own_tab_still_refused(self):
        r = self.review()
        self.env.update(HERDR_PANE_ID="w7:p3", FAKE_OTHER_AGENT="1")
        self.cli("complete", "task1", ok=False)
        self.assertFalse((self.root / "runs" / r["id"] / "completion-request.json").exists())
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "review")

    def test_complete_own_tab_unavailable_herdr_preserves_request(self):
        r = self.review()
        self.env.update(HERDR_PANE_ID="w7:p1", FAKE_UNAVAILABLE="1")
        self.cli("complete", "task1", ok=False)
        request = self.wait_completion(r, "failed")
        self.assertIn("unavailable", request["error"])
        del self.env["FAKE_UNAVAILABLE"]
        self.cli("complete", "task1")
        self.wait_completion(r)

    def test_complete_recovers_dead_request(self):
        r = self.review()
        file = self.root / "runs" / r["id"] / "completion-request.json"
        file.write_text(json.dumps(dict(status="running", pid=99999999, identity=r['worker_identity'],
                                        run=r['id'], task='task1',
                                        target_status="done", by="user")))
        self.env["HERDR_PANE_ID"] = "w7:p1"
        self.cli("complete", "task1")
        self.wait_completion(r)

    def test_complete_request_refuses_stale_run(self):
        r = self.review()
        file = self.root / "runs" / r["id"] / "completion-request.json"
        file.write_text(json.dumps(dict(token="test", status="pending", target_status="done",
                                        by="user", note="")))
        task_file = self.root / "tasks/task1.json"
        task = json.loads(task_file.read_text())
        task["active_run"] = "run-other"
        task_file.write_text(json.dumps(task))
        self.cli("_complete-request", r["id"], "test", ok=False)
        self.assertEqual(json.loads(file.read_text())["status"], "failed")
        self.assertFalse(any(c[:2] == ["tab", "close"] for c in self.calls()))

    def test_complete_cancels_running_task_and_backlog(self):
        self.create()
        self.start()
        self.cli("complete", "task1", ok=False)
        result = self.cli("complete", "task1", "--status", "cancelled", "--note", "Отменено пользователем")
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["cleanup"]["status"], "closed")
        self.create("task2")
        self.assertEqual(self.cli("complete", "task2", "--status", "cancelled")["cleanup"], "no_run")

    def test_launch_failure_preserves_layout_and_requires_recovery(self):
        self.create()
        self.env["FAKE_FAIL"] = "1"
        result = self.cli("start", "task1")
        r = self.wait_run(result["run"], "launch_failed")
        self.assertEqual(r["pane"], "w7:p1")
        self.assertIn("agent_not_ready", r["error"])
        self.cli("start", "task1", ok=False)
        self.cli("answer", "task1", "--text", "retry", ok=False)
        self.cli("interrupt", "task1", "--reason", "Проверено: старый процесс остановлен")
        self.env.pop("FAKE_FAIL")
        self.cli("start", "task1", ok=False)
        # Only a confirmed vanished pane makes the uncertain old start harmless.
        self.env["FAKE_PANE_MISSING"] = "1"
        self.start()

    def test_dependencies_prevent_start(self):
        self.create("base")
        self.create("task1", "--depends", "base")
        self.cli("start", "task1", ok=False)
        self.assertEqual(self.cli("show", "tasks", "task1")["status"], "backlog")

    def test_shared_memory_is_searchable_from_project(self):
        self.cli("memory-add", "--project", "shared", "--kind", "decision", "--title", "Обмен через файлы",
                 "--text", "Агенты сохраняют checkpoint сразу")
        rows = self.cli("memory-list", "--project", "lab", "--query", "checkpoint")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["project"], "shared")
        self.cli("project-create", "shared", "--name", "Shared", ok=False)


if __name__ == "__main__":
    unittest.main()
