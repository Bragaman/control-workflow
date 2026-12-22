"""Exercise hc disconnects and identity checks at the CLI and stdio MCP boundaries."""
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import test_control as fixture
from mcp_client import Client

# Each connect pins one peer, as the real core does. Faults can drop the
# acknowledgement after spawning, or disconnect before any reply is visible.
FAKE_HC = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
root = Path(os.environ['CONTROL_PLANE_ROOT'])
peer = (root / 'core').read_text()
state = root / (peer + '.json')
document = root / (peer + '-desktop.json')
status = {'core': {'id': peer}}
fault = (root / 'fault').read_text()
if sys.argv[1:] == ['--json', 'server', 'start']:
    if fault == 'core-lock':
        print(json.dumps({'error': {'kind': 'unavailable',
              'message': 'cannot open core lock: Read-only file system (os error 30)'}}), file=sys.stderr)
        sys.exit(5)
    print(json.dumps(status))
    sys.exit()
assert sys.argv[1:] == ['connect', '--session', 'workers']
connection_errors = {'socket-denied': 'Permission denied (os error 13)',
                     'socket-timeout': 'core did not stop or start within 15 s'}
if fault in connection_errors:
    print(json.dumps({'error': {'kind': 'unavailable', 'message': connection_errors[fault]}}), file=sys.stderr)
    sys.exit(5)
for line in sys.stdin:
    req = json.loads(line)
    method, p = req['method'], req['params']
    reply = {'jsonrpc': '2.0', 'id': req['id']}
    fault = (root / 'fault').read_text()
    paths = [state, *root.glob(peer + '-t*.json')]
    terminals = {path: json.loads(path.read_text()) for path in paths if path.exists()}
    selected = next(((path, t) for path, t in terminals.items()
                     if p.get('terminal') in (t['name'], t['address'])), (None, None))
    path, t = selected
    if method == 'server.status':
        result = status
    elif method == 'terminal.run':
        assert len(p['name']) <= 32
        with (root / 'spawns').open('a') as f:
            print(p['name'], file=f)
        if fault == 'before-run':
            sys.exit(1)
        address = f't{len(terminals) + 1}'
        path = state if address == 't1' else root / f'{peer}-{address}.json'
        t = dict(address=address, created_ms=123, state='live', status={'state':'working'}, **p)
        path.write_text(json.dumps(t))
        if fault in ('lost-reply', 'disconnected'):
            sys.exit(1)
        result = {'address':address}
    elif method == 'terminal.get':
        if fault == 'disconnected': sys.exit(1)
        if t is None:
            reply['error'] = {'code': -32000,'data': {'kind':'not_found'}}
        result = t
    elif method == 'terminal.list':
        members = list(terminals.values())
        if fault == 'child':
            members.append({'parent':'t1', 'die_with_parent':True})
        result = {'terminals': members}
    elif method == 'terminal.kill':
        assert t['address'] == p['terminal']
        t['state'] = 'finished'
        path.write_text(json.dumps(t))
        result = t
    elif method == 'doc.get':
        assert p == {'name':'herdr-app'}
        result = json.loads(document.read_text()) if document.exists() else {'value':None, 'version':0}
        if fault == 'doc-unavailable':
            reply['error'] = {'data':{'kind':'unavailable'}}
    elif method == 'doc.set':
        assert p['name'] == 'herdr-app'
        if fault == 'doc-race' and not document.exists():
            # A viewer adopted the terminal after doc.get and before doc.set.
            value = p['value']
            value['spaces'][0]['name'] = 'Viewer space name'
            value['spaces'][0]['tabs'][0]['name'] = ''
            value['spaces'][0]['viewer_extra'] = {'keep': True}
            document.write_text(json.dumps({'value':value, 'version':1}))
            reply['error'] = {'data':{'kind':'conflict'}}
        else:
            version = json.loads(document.read_text())['version'] if document.exists() else 0
            assert p['version'] == version
            result = {'version':version + 1}
            document.write_text(json.dumps({**result, 'value':p['value']}))
    else:
        raise AssertionError(method)
    if 'error' not in reply: reply['result'] = result
    print(json.dumps(reply), flush=True)
'''


class InheritedEnvironmentTests(unittest.TestCase):
    def test_terminal_t1_from_parent_does_not_affect_cleanup(self):
        inherited = {'HC_TERMINAL_ID': 't1', 'HC_SESSION': 'real-session',
                     'HC_SOCKET': '/nonexistent/real.sock',
                     'HC_TERMINAL_SOCKET': '/nonexistent/terminal.sock',
                     'HC_SCOPE': 'real-scope', 'HERDR_ENV': '1',
                     'HERDR_PANE_ID': 'real-pane'}
        with patch.dict(os.environ, inherited):
            case = CoreTransportTests('test_freehand_desktop_and_lost_reply')
            result = unittest.TestResult()
            case.run(result)
            self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
            self.assertFalse(any(key.startswith('HC_') for key in case.env))
            self.assertEqual(case.env['HERDR_ENV'], '')
            self.assertEqual(os.environ['HC_TERMINAL_ID'], 't1')


class CoreTransportTests(unittest.TestCase):
    cli = fixture.ControlTests.cli
    create = fixture.ControlTests.create

    def wait_run(self, key, state='running'):
        run = fixture.ControlTests.wait_run(self, key, state)
        # The launcher writes its outcome before releasing its lease.
        fixture.ControlTests.wait_launcher(self, key)
        return run

    def setUp(self):
        fixture.ControlTests.setUp(self)
        self.config = Path(self.env['CONTROL_PLANE_CONFIG'])
        self.settings = json.loads(self.config.read_text())
        self.adapter('hc-codex')
        hc = self.root / 'bin/hc'
        hc.write_text(FAKE_HC)
        hc.chmod(0o755)
        (self.root / 'core').write_text('original')
        self.fault = self.root / 'fault'
        self.fault.write_text('')
        bindings = self.root / 'bindings'
        bindings.mkdir(exist_ok=True)
        (bindings / 'runtime.json').write_text(json.dumps({'hc_session':'workers'}))
        self.env['HERDR_ENV'] = ''
        self.create()

    def adapter(self, name):
        self.settings['adapter'] = name
        self.config.write_text(json.dumps(self.settings))

    def desktop(self):
        return json.loads((self.root / 'original-desktop.json').read_text())

    def freehand_settings(self):
        self.config.write_text(json.dumps({'adapter': 'hc-codex', 'model_policy': 'builtin'}))
        exe = self.root / 'bin/freehand test'
        (self.root / 'bindings/runtime.json').write_text(json.dumps(
            {'hc_session': 'workers', 'freehand_executable': str(exe)}))
        return exe

    def test_historical_keep_is_checked_before_detaching_hc_terminal(self):
        self.cli('task-set', 'task1', '--agent-review-policy', 'manual')
        run = self.wait_run(self.cli('start', 'task1')['run'])
        report = self.root / 'report.md'
        report.write_text('## Состояние результата\n\nReady for review')
        self.cli('finish', '--run', run['id'], '--report', str(report))
        directory = self.root / 'runs' / run['id']
        request = directory / 'completion-request.json'
        request.write_text(json.dumps(dict(task='task1', run=run['id'], status='failed', keep_worktree=True)))
        before = request.read_bytes()
        state_before = (directory / 'state.json').read_bytes()
        terminal_before = (self.root / 'original.json').read_bytes()
        self.env['HC_TERMINAL_ID'] = run['pane']
        for _ in range(2):
            result = self.cli('complete', 'task1', ok=False)
            self.assertIn('keep_worktree', result['error'])
            self.assertEqual(request.read_bytes(), before)
            self.assertEqual((directory / 'state.json').read_bytes(), state_before)
            self.assertEqual((self.root / 'original.json').read_bytes(), terminal_before)

    def test_freehand_desktop_and_lost_reply(self):
        exe = self.freehand_settings()
        exe.touch(mode=0o755)
        self.fault.write_text('lost-reply')
        opened = self.cli('open', 'task1', '--executor', 'freehand', '--profile', 'sol-high')[0]
        run = self.wait_run(opened['run'])
        self.assertEqual(run['adapter'], 'hc-freehand')
        self.assertEqual(run['access_policy'], 'host-permissions')
        self.assertFalse(run['capabilities']['turn_events'])
        terminal = json.loads((self.root / 'original.json').read_text())
        argv = terminal['argv']
        self.assertEqual(argv[-8:-1], [str(exe), '--provider', 'openai-responses',
                                       '--model', run['model'], '--effort', 'high'])
        self.assertNotIn('-p', argv)
        self.assertIn(str(Path(opened['state']).with_name('assignment.md')), argv[-1])
        self.assertEqual(terminal['cwd'], run['cwd'])
        space, = self.desktop()['value']['spaces']
        self.assertEqual(space['tabs'][0]['id'], run['tab'])
        for flags in ([], ['--executor', 'freehand']):
            again = self.cli('open', 'task1', *flags)[0]
            self.assertEqual(again['run'], run['id'])
            self.assertEqual(again['hc']['attach']['argv'][-1], 'original/t1')
        self.cli('open', 'task1', '--executor', 'freehand-headless', ok=False)
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 1)
        self.cli('complete', 'task1', '--status', 'cancelled')
        self.assertEqual(self.desktop()['value']['spaces'], [])

    def test_freehand_hc_retry_preserves_choice_and_missing_cli(self):
        self.freehand_settings()
        self.fault.write_text('socket-denied')
        err = self.cli('open', 'task1', '--executor', 'freehand', '--profile', 'sol', ok=False)[0]
        self.assertIn('--executor freehand', err['next_action'])
        self.assertIn('--profile sol', err['next_action'])
        self.fault.write_text('')
        run = self.cli('start', 'task1', '--executor', 'freehand')['run']
        self.assertIn('freehand-ai', self.wait_run(run, 'launch_failed')['error'])
        self.assertFalse((self.root / 'spawns').exists())

    def test_freehand_hc_unknown_start_never_resubmits(self):
        self.freehand_settings().touch(mode=0o755)
        self.fault.write_text('disconnected')
        run = self.cli('start', 'task1', '--executor', 'freehand')['run']
        self.wait_run(run, 'launch_failed')
        self.cli('open', 'task1', '--executor', 'freehand', ok=False)
        self.fault.write_text('')
        recovered = self.cli('open', 'task1')[0]
        self.assertEqual((recovered['run'], recovered['action']), (run, 'recovered'))
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 1)

    def test_layout_groups_by_first_repository_and_keeps_tabs_separate(self):
        repos = [self.root / parent / 'repo' for parent in ('first', 'second')]
        for repo in repos:
            repo.mkdir(parents=True)
            fixture.ControlTests.git(self, repo, 'init', '-b', 'main')
            fixture.ControlTests.git(self, repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.com',
                                     'commit', '--allow-empty', '-m', 'init')
        alias = self.root / 'alias'
        alias.symlink_to(repos[0], target_is_directory=True)
        self.create('first', '--code', '--repo', str(repos[0]), '--repo', str(repos[1]))
        self.create('same', '--code', '--repo', str(alias))
        self.create('second', '--code', '--repo', str(repos[1]))
        self.cli('task-set', 'second', '--title', '  Другой репозиторий  ')
        self.cli('task-set', 'task1', '--title', '   ')
        ids = ['first', 'same', 'second', 'task1']
        titles = ['Проверка', 'Проверка', 'Другой репозиторий', 'task1']
        opened = self.cli('open', *ids)
        runs = [self.wait_run(item['run']) for item in opened]
        first, same, second, no_code = runs
        self.assertEqual(first['cwd'], first['worktrees'][0]['path'])
        self.assertEqual(first['workspace'], same['workspace'])
        self.assertNotEqual(first['workspace'], second['workspace'])
        self.assertTrue(first['workspace'].startswith('repo-repo-'))
        self.assertTrue(second['workspace'].startswith('repo-repo-'))
        self.assertEqual(no_code['workspace'], 'workflow-lab')
        self.assertEqual(len({run['pane'] for run in runs}), 4)
        self.assertEqual(len({run['tab'] for run in runs}), 4)
        spaces = {space['id']: space for space in self.desktop()['value']['spaces']}
        self.assertEqual(len(spaces), 3)
        self.assertEqual(spaces[first['workspace']]['folder'], str(repos[0]))
        self.assertEqual(spaces[second['workspace']]['folder'], str(repos[1]))
        self.assertNotEqual(spaces[first['workspace']]['name'], spaces[second['workspace']]['name'])
        self.assertEqual(spaces[no_code['workspace']]['name'], 'lab')
        for task, title, run in zip(ids, titles, runs):
            with self.subTest(task=task):
                suffix = '' if run['pane'] == 't1' else f"-{run['pane']}"
                terminal = json.loads((self.root / f'original{suffix}.json').read_text())
                labels = terminal['labels']
                compact = self.cli('run', run['id'], '--compact')['hc']
                self.assertEqual(compact, self.cli('open', task)[0]['hc'])
                self.assertEqual(labels['herdr.space'], compact['space'])
                self.assertEqual(labels['herdr.tab'], compact['tab'])
                self.assertEqual(labels['workflow.run'], run['id'])
                self.assertEqual(compact['attach']['argv'][-1], f"original/{run['pane']}")
                tab = next(t for t in spaces[compact['space']]['tabs'] if t['id'] == compact['tab'])
                self.assertEqual(tab['name'], title)
                self.assertEqual(tab['root']['children'][0]['content']['terminal'], run['pane'])
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 4)
        self.assertEqual(self.cli('complete', 'first', '--status', 'cancelled')['cleanup']['status'], 'closed')
        remaining = {space['id']: space for space in self.desktop()['value']['spaces']}
        self.assertEqual([t['id'] for t in remaining[first['workspace']]['tabs']], [same['tab']])
        self.assertEqual(remaining[second['workspace']], spaces[second['workspace']])
        for task in ids[1:]:
            self.assertEqual(self.cli('complete', task, '--status', 'cancelled')['cleanup']['status'], 'closed')
        self.assertEqual(self.desktop()['value']['spaces'], [])

    def test_desktop_concurrent_adoption_preserves_viewer_changes(self):
        self.fault.write_text('doc-race')
        run = self.wait_run(self.cli('start', 'task1')['run'])
        document = self.desktop()
        self.assertEqual(document['version'], 2)
        space, = document['value']['spaces']
        self.assertEqual(space['name'], 'Viewer space name')
        self.assertEqual(space['viewer_extra'], {'keep': True})
        tab, = space['tabs']
        self.assertEqual((tab['id'], tab['name']), (run['tab'], 'Проверка'))
        self.cli('open', 'task1')
        self.assertEqual(self.desktop(), document)

    def test_desktop_failure_preserves_running_terminal_and_recovers_on_open(self):
        self.fault.write_text('doc-unavailable')
        run = self.wait_run(self.cli('start', 'task1')['run'])
        info = self.cli('open', 'task1')[0]['hc']
        self.assertEqual(info, self.cli('run', run['id'], '--compact')['hc'])
        self.assertIn('doc.get', info['desktop_layout_error'])
        self.assertEqual(info['attach']['argv'][-1], 'original/t1')
        self.fault.write_text('')
        reopened = self.cli('open', 'task1')[0]
        self.assertEqual((reopened['action'], reopened['run']), ('existing', run['id']))
        self.assertNotIn('desktop_layout_error', reopened['hc'])
        self.assertEqual(reopened['hc']['attach'], info['attach'])
        tab, = self.desktop()['value']['spaces'][0]['tabs']
        self.assertEqual((tab['id'], tab['name']), (run['tab'], 'Проверка'))
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 1)

    def test_desktop_repair_uses_launch_title_after_task_rename(self):
        self.cli('task-set', 'task1', '--agent-review-policy', 'off')
        self.fault.write_text('doc-unavailable')
        run = self.wait_run(self.cli('start', 'task1')['run'])
        report = self.root / 'report.md'
        report.write_text('## Состояние результата\n\nРезультат')
        self.cli('finish', '--run', run['id'], '--report', str(report))
        self.cli('task-set', 'task1', '--title', 'Новое название')
        self.fault.write_text('')
        result = self.cli('open', 'task1')[0]
        self.assertEqual(result['action'], 'result')
        self.assertNotIn('desktop_layout_error', result['hc'])
        tab, = self.desktop()['value']['spaces'][0]['tabs']
        self.assertEqual((tab['id'], tab['name']), (run['tab'], 'Проверка'))

    def test_desktop_repair_accepts_run_without_saved_tab_name(self):
        self.fault.write_text('doc-unavailable')
        run = self.wait_run(self.cli('start', 'task1')['run'])
        run['hc_desktop'].pop('tab_name')
        (self.root / 'runs' / run['id'] / 'state.json').write_text(json.dumps(run))
        self.fault.write_text('')
        result = self.cli('open', 'task1')[0]
        self.assertEqual((result['action'], result['run']), ('existing', run['id']))
        tab, = self.desktop()['value']['spaces'][0]['tabs']
        self.assertEqual((tab['id'], tab['name']), (run['tab'], 'task1'))

    def test_desktop_repair_and_cleanup_keep_moved_user_tab(self):
        self.fault.write_text('doc-unavailable')
        run = self.wait_run(self.cli('start', 'task1')['run'])
        document = {'version':1, 'value':{'spaces':[{
            'id':'user-space', 'name':'User space', 'tabs':[{
                'id':'user-tab', 'name':'User tab', 'root':{'type':'block', 'content':{'terminal':run['pane']}}
            }]
        }]}}
        (self.root / 'original-desktop.json').write_text(json.dumps(document))
        self.fault.write_text('')
        self.assertNotIn('desktop_layout_error', self.cli('open', 'task1')[0]['hc'])
        self.assertEqual(self.desktop(), document)
        self.assertEqual(self.cli('complete', 'task1', '--status', 'cancelled')['cleanup']['status'], 'closed')
        self.assertEqual(self.desktop(), document)

    def test_desktop_cleanup_retries_without_closing_a_reused_terminal(self):
        self.wait_run(self.cli('start', 'task1')['run'])
        self.fault.write_text('doc-unavailable')
        client = Client(fixture.BINARY, env=self.env)
        self.addCleanup(client.close)
        result, failed = client.call('complete', {'id':'task1', 'status':'cancelled'})
        self.assertTrue(failed, result)
        closed = result['cleanup']
        self.assertEqual(closed['status'], 'closed')
        self.assertIn('doc.get', closed['desktop_layout_error'])
        problem = self.cli('tasks')[0]['completion_problem']
        self.assertIn('desktop_layout', problem['error'])
        self.assertEqual(problem['stages']['cleanup'], 'closed')
        self.assertEqual(len(self.desktop()['value']['spaces']), 1)
        path = self.root / 'original.json'
        replacement = {**json.loads(path.read_text()), 'name':'foreign', 'state':'live', 'labels':{}}
        path.write_text(json.dumps(replacement))
        self.fault.write_text('')
        closed = self.cli('complete', 'task1', '--status', 'cancelled')['cleanup']
        self.assertTrue(closed['desktop_layout_done'])
        self.assertIsNone(closed['desktop_layout_error'])
        self.assertEqual(self.desktop()['value']['spaces'], [])
        self.assertEqual(json.loads(path.read_text()), replacement)
        self.assertEqual(self.cli('tasks'), [])
        self.assertFalse(any(n.get('kind') == 'completion_failure' for n in self.cli('notifications')))

    def test_existing_hc_record_keeps_its_old_labels(self):
        run = self.wait_run(self.cli('start', 'task1')['run'])
        run.pop('hc_desktop')
        run['tab'] = 'workflow-' + run['id']
        record = self.root / 'runs' / run['id'] / 'state.json'
        record.write_text(json.dumps(run))
        path = self.root / 'original.json'
        terminal = json.loads(path.read_text())
        terminal['labels']['herdr.tab'] = run['tab']
        path.write_text(json.dumps(terminal))
        old = self.cli('run', run['id'], '--compact')['hc']
        self.assertEqual((old['space'], old['tab']), ('workflow-lab', run['tab']))
        self.assertEqual(old['attach']['argv'][-1], 'original/t1')
        self.assertEqual(self.cli('open', 'task1')[0]['hc'], old)
        self.assertEqual(json.loads(path.read_text()), terminal)
        self.assertEqual(self.cli('complete', 'task1', '--status', 'cancelled')['cleanup']['status'], 'closed')
        self.assertEqual(json.loads(path.read_text())['labels'], terminal['labels'])

    def test_open_denied_access_has_retry_without_recording_a_run(self):
        faults = [('core-lock', 'hc_access_denied', 'cannot open core lock'),
                  ('socket-denied', 'hc_access_denied', 'Permission denied'),
                  ('socket-timeout', 'hc_unavailable', 'core did not stop or start')]
        for fault, code, reason in faults:
            with self.subTest(fault=fault):
                self.fault.write_text(fault)
                err = self.cli('open', 'task1', ok=False)[0]
                self.assertEqual((err['action'], err['error_code']), ('error', code))
                self.assertIn(reason, err['error'])
                self.assertIn('open task1', err['next_action'])
                self.assertIn('--state-root', err['next_action'])
                self.assertNotIn('run', err)
                self.assertIsNone(self.cli('show', 'tasks', 'task1')['active_run'])
                self.assertFalse((self.root / 'runs').exists())
                self.assertFalse((self.root / 'spawns').exists())

    def test_denied_probe_preserves_running_terminal_and_saved_state(self):
        opened = self.cli('open', 'task1')[0]
        self.assertEqual(opened['action'], 'preparing')
        run = opened['run']
        self.wait_run(run)
        saved = self.root / 'runs' / run / 'state.json'
        original = saved.read_bytes()
        for fault, code in [('socket-denied', 'hc_access_denied'), ('socket-timeout', 'hc_unavailable')]:
            with self.subTest(fault=fault):
                self.fault.write_text(fault)
                err = self.cli('open', 'task1', ok=False)[0]
                view = self.cli('run', run, '--compact')
                self.assertEqual((err['error_code'], err['run_status']), (code, 'running'))
                self.assertEqual((view['status'], view['hc']['terminal_state']), ('running', 'unknown'))
                self.assertIsNone(view['startup_error_kind'])
                self.assertNotIn('attach', view['hc'])
                self.assertIn('open task1', err['next_action'])
                self.assertEqual(err['hc']['terminal_state'], 'unknown')
                self.assertEqual(view['hc']['error_code'], code)
                self.assertIn(f'run {run} --compact', view['hc']['next_action'])
                self.assertEqual(saved.read_bytes(), original)
        self.fault.write_text('')
        reopened = self.cli('open', 'task1')[0]
        self.assertEqual((reopened['run'], reopened['action']), (run, 'existing'))
        self.assertEqual(reopened['hc']['attach']['argv'][-1], 'original/t1')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 1)

    def test_live_terminal_is_available_without_tmpdir(self):
        run = self.cli('open', 'task1')[0]['run']
        self.wait_run(run)
        env = {**self.env, 'TMPDIR': str(self.root / 'missing-tmpdir')}
        opened = self.cli('open', 'task1', env=env)[0]
        self.assertEqual((opened['run'], opened['action']), (run, 'existing'))
        compact = self.cli('run', run, '--compact', env=env)
        self.assertEqual(compact['hc'], opened['hc'])
        self.assertEqual(compact['hc']['terminal_state'], 'live')
        self.fault.write_text('socket-denied')
        denied = self.cli('open', 'task1', env=env, ok=False)[0]
        self.assertEqual(denied['error_code'], 'hc_access_denied')
        self.assertIn('open task1', denied['next_action'])
        compact = self.cli('run', run, '--compact', env=env)
        self.assertEqual(compact['hc']['error_code'], 'hc_access_denied')
        self.assertIn(f'run {run} --compact', compact['hc']['next_action'])

    def test_open_result_keeps_status_and_shows_denied_probe_retry(self):
        self.cli('task-set', 'task1', '--agent-review-policy', 'off')
        run = self.cli('open', 'task1')[0]['run']
        self.wait_run(run)
        report = self.root / 'report.md'
        report.write_text('## Состояние результата\n\nПроверка доступа')
        self.cli('finish', '--run', run, '--report', str(report))
        self.fault.write_text('socket-denied')
        result = self.cli('open', 'task1')[0]
        self.assertEqual((result['action'], result['status']), ('result', 'review'))
        self.assertEqual(result['hc']['error_code'], 'hc_access_denied')
        self.assertEqual(result['hc']['terminal_state'], 'unknown')
        self.assertIsNone(result['startup_error_kind'])
        self.assertIn(f'run {run} --compact', result['next_action'])

    def test_lost_ack_rollback_and_foreign_terminal(self):
        self.fault.write_text('lost-reply')
        run = self.cli('start', 'task1')['run']
        self.wait_run(run)
        client = Client(fixture.BINARY, env=self.env)
        self.addCleanup(client.close)
        current, failed = client.call('run', {'id':run,'compact':True})
        self.assertFalse(failed)
        self.assertEqual(current['hc']['core_id'], 'original')
        self.assertEqual(current['hc']['address'], 't1')
        self.assertEqual(current['hc']['attach']['argv'][-2:], ['attach', 'original/t1'])
        self.assertEqual(current['hc']['agent_status']['state'], 'working')
        self.assertEqual(self.cli('open', 'task1')[0]['run'], run)
        self.adapter('herdr-codex')
        self.assertEqual(self.cli('open', 'task1')[0]['action'], 'existing')
        other = self.root / 'other.json'
        state = self.root / 'original.json'
        other.write_bytes(state.read_bytes())
        (self.root / 'core').write_text('other')
        self.assertEqual(self.cli('open', 'task1', ok=False)[0]['action'], 'error')
        self.cli('complete', 'task1', '--status', 'cancelled', ok=False)
        self.assertEqual(json.loads(other.read_text())['state'], 'live')
        (self.root / 'core').write_text('original')
        v = json.loads(state.read_text())
        for field, value in [('created_ms', 456), ('argv', ['/bin/sh']), ('labels', {})]:
            with self.subTest(field=field):
                state.write_text(json.dumps({**v, field:value}))
                self.cli('complete', 'task1', '--status', 'cancelled', ok=False)
                self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'running')
        state.write_text(json.dumps(v))
        self.fault.write_text('child')
        self.cli('complete', 'task1', '--status', 'cancelled', ok=False)
        self.fault.write_text('')
        self.assertEqual(self.cli('complete', 'task1', '--status', 'cancelled')['cleanup']['status'], 'closed')
        self.assertEqual(json.loads(other.read_text())['state'], 'live')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 1)

    def test_disconnected_launcher_recovered_from_journal(self):
        self.fault.write_text('disconnected')
        run = self.cli('start', 'task1')['run']
        self.wait_run(run, 'launch_failed')
        self.cli('open', 'task1', ok=False)
        self.fault.write_text('')
        reopened = self.cli('open', 'task1')[0]
        self.assertEqual((reopened['run'], reopened['action']), (run, 'recovered'))
        prior = self.cli('run', run)
        self.assertEqual(prior['pane'], 't1')
        self.assertEqual((reopened['hc']['space'], reopened['hc']['tab']), (prior['workspace'], prior['tab']))
        tab, = self.desktop()['value']['spaces'][0]['tabs']
        self.assertEqual((tab['id'], tab['name']), (prior['tab'], 'Проверка'))
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 1)

    def test_absence_after_unacknowledged_request_never_replays(self):
        self.fault.write_text('before-run')
        run = self.cli('start', 'task1')['run']
        self.wait_run(run, 'launch_failed')
        self.cli('open', 'task1', ok=False)
        self.cli('complete', 'task1', '--status', 'cancelled', ok=False)
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 1)

    def test_mixed_runs_after_switch_and_concurrent_open(self):
        self.adapter('herdr-codex')
        self.env['HERDR_ENV'] = '1'
        self.create('legacy')
        old = self.cli('start', 'legacy')['run']
        self.wait_run(old)
        self.adapter('hc-codex')
        self.env['FAKE_LIVE'] = '1'
        self.env['FAKE_ASSIGNMENT'] = str(self.root / 'runs' / old / 'assignment.md')
        # A saved legacy run must still probe its original transport.
        self.assertEqual(self.cli('open', 'legacy')[0]['run'], old)
        procs = [subprocess.Popen([str(fixture.BINARY),'open','task1'],env=self.env,
                                  stdout=subprocess.PIPE, text=True) for _ in range(2)]
        runs = [json.loads(p.communicate(timeout=10)[0])[0]['run'] for p in procs]
        self.assertEqual(runs[0], runs[1])
        self.wait_run(runs[0])
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 1)

    def test_proven_exit_reopens_on_selected_transport_and_preserves_history(self):
        run = self.cli('start', 'task1')['run']
        self.wait_run(run)
        state = self.root / 'original.json'
        v = json.loads(state.read_text())
        state.write_text(json.dumps({**v, 'state':'finished'}))
        self.adapter('herdr-codex')
        self.env['HERDR_ENV'] = '1'
        replacement = self.cli('open', 'task1')[0]['run']
        self.assertNotEqual(replacement, run)
        saved = self.wait_run(replacement)
        self.assertEqual(saved['previous_run'], run)
        self.assertEqual(saved['adapter'], 'herdr-codex')
        self.assertEqual(self.cli('run', run)['status'], 'interrupted')

    def restore_record(self, **changes):
        run = self.wait_run(self.cli('open', 'task1')[0]['run'])
        run.update(changes)
        self.save_record(run)
        return run

    def save_record(self, run):
        (self.root / 'runs' / run['id'] / 'state.json').write_text(json.dumps(run))

    def reboot(self, run, core='rebooted'):
        run['worker_identity']['boot_id'] = 'previous-boot'
        for field in ('identity', 'launch_identity'):
            if isinstance(run.get('hc_worker', {}).get(field), dict):
                run['hc_worker'][field]['boot_id'] = 'previous-boot'
        self.save_record(run)
        (self.root / 'core').write_text(core)

    def test_restore_list_forget_and_reopen(self):
        run = self.restore_record()
        original = (self.root / 'runs' / run['id'] / 'state.json').read_bytes()
        listed, = self.cli('restore', '--list')
        self.assertEqual((listed['task'], listed['run'], listed['action']), ('task1', run['id'], 'saved'))
        self.assertEqual((self.root / 'runs' / run['id'] / 'state.json').read_bytes(), original)
        self.assertEqual(self.cli('restore')[0]['action'], 'existing')
        self.cli('restore', '--forget', 'task1')
        self.assertEqual(self.cli('restore', '--list'), [])
        self.assertEqual(self.cli('restore'), [])
        self.cli('open', 'task1')
        self.assertEqual(len(self.cli('restore', '--list')), 1)
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 1)

    def test_restore_old_open_failure_then_resume_and_repeat(self):
        run = self.restore_record(agent_session={'agent':'codex', 'kind':'id',
            'source':'workflow:codex-worker', 'value':'12345678-1234-1234-1234-123456789abc'})
        self.reboot(run)
        self.assertEqual(self.cli('open', 'task1', ok=False)[0]['action'], 'error')
        restored, = self.cli('restore')
        self.assertEqual((restored['action'], restored['mode'], restored['run']), ('restored', 'resume', run['id']))
        saved = self.cli('run', run['id'])
        args = saved['hc_worker_argv']
        self.assertEqual(args[args.index('codex')+1:args.index('codex')+3], ['--no-daemon', 'resume'])
        self.assertIn(run['agent_session']['value'], args)
        self.assertIn('checkpoint.md', args[-1])
        self.assertEqual((saved['cwd'], saved['worktrees'], saved['status']), (run['cwd'], run['worktrees'], 'running'))
        self.assertEqual(self.cli('restore')[0]['action'], 'existing')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 2)
        self.assertEqual(json.loads((self.root / 'original.json').read_text())['state'], 'live')

    def test_restore_legacy_missing_session_requires_explicit_checkpoint(self):
        run = self.restore_record()
        run.pop('restore_open')
        run.pop('hc_worker')
        self.reboot(run)
        restored, = self.cli('restore')
        self.assertEqual((restored['mode'], restored['legacy']), ('idle', True))
        self.assertIn('checkpoint', restored['diagnostic'])
        self.assertEqual(self.cli('restore', 'task1', '--fresh', ok=False)[0]['action'], 'error')
        terminal_path = self.root / 'rebooted.json'
        terminal = json.loads(terminal_path.read_text())
        terminal['state'] = 'finished'
        terminal_path.write_text(json.dumps(terminal))
        Path(self.cli('run', run['id'])['hc_worker']['lease']).touch()
        # The context generation has finished, as its unlocked lease confirms.
        fresh, = self.cli('restore', 'task1', '--fresh')
        self.assertEqual(fresh['mode'], 'checkpoint')
        self.assertNotIn('resume', self.cli('run', run['id'])['hc_worker_argv'])
        self.assertEqual(self.cli('restore')[0]['action'], 'existing')
        self.cli('restore', '--fresh', ok=False)

    def test_restore_inactive_statuses_never_start_agents(self):
        for status in ('blocked', 'review', 'done', 'cancelled'):
            with self.subTest(status=status):
                task = 'task-' + status
                self.create(task)
                run = self.wait_run(self.cli('open', task)[0]['run'])
                task_path = self.root / 'tasks' / (task + '.json')
                t = json.loads(task_path.read_text())
                t['status'] = status
                task_path.write_text(json.dumps(t))
                run['status'] = status
                run['agent_session'] = {'agent':'codex','kind':'id','source':'workflow:codex-worker',
                                        'value':'12345678-1234-1234-1234-123456789abc'}
                self.reboot(run, core=status)
                result, = self.cli('restore', task, '--fresh')
                self.assertEqual((result['mode'], result['status']), ('idle', status))
                saved = self.cli('run', run['id'])
                self.assertEqual(saved['status'], status)
                self.assertEqual(saved['hc_worker_argv'][0], '/bin/sh')
                self.assertNotIn('codex', saved['hc_worker_argv'])
                self.assertEqual(self.cli('show', 'tasks', task)['status'], status)
                self.assertEqual(self.cli('restore', task)[0]['action'], 'existing')

    def test_restore_unavailable_and_reused_terminal_are_not_absence(self):
        run = self.restore_record()
        record = self.root / 'runs' / run['id'] / 'state.json'
        original = record.read_bytes()
        for fault in ('socket-denied', 'socket-timeout'):
            self.fault.write_text(fault)
            result, = self.cli('restore', ok=False)
            self.assertEqual(result['action'], 'error')
            self.assertIn('hc_', result['error_code'])
            self.assertEqual(record.read_bytes(), original)
        self.fault.write_text('')
        path = self.root / 'original.json'
        terminal = json.loads(path.read_text())
        for changes in ({'labels':{}}, {'created_ms':987}, {'argv':['/bin/sh']}):
            path.write_text(json.dumps({**terminal, **changes}))
            self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 1)

    def test_restore_core_loss_requires_worker_absence_not_pid(self):
        import fcntl
        import os
        run = self.restore_record()
        (self.root / 'core').write_text('replacement')
        # No worker lease file exists: neither a new core nor a live reused PID proves anything.
        run['worker_pid'] = os.getpid()
        self.save_record(run)
        self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
        lease = Path(run['hc_worker']['lease'])
        with lease.open('w') as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
        restored, = self.cli('restore')
        self.assertEqual((restored['action'], restored['mode']), ('restored', 'idle'))

    def test_restore_lost_reply_and_unknown_outcome_do_not_duplicate(self):
        run = self.restore_record()
        self.reboot(run)
        self.fault.write_text('lost-reply')
        self.assertEqual(self.cli('restore')[0]['action'], 'restored')
        self.fault.write_text('')
        self.assertEqual(self.cli('restore')[0]['action'], 'existing')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 2)
        # A request without an acknowledgement must remain pending, including after safe repeat.
        run = self.cli('run', run['id'])
        self.reboot(run, core='third')
        self.fault.write_text('before-run')
        self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
        self.fault.write_text('')
        self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 3)

    def test_restore_partial_data_and_transport_failure_retry(self):
        run = self.restore_record()
        self.create('broken')
        task_path = self.root / 'tasks/broken.json'
        t = json.loads(task_path.read_text())
        t['active_run'] = 'run-missing'
        task_path.write_text(json.dumps(t))
        (self.root / 'tasks/corrupt.json').write_text('{')
        self.reboot(run)
        results = {r['task']:r for r in self.cli('restore', ok=False)}
        self.assertEqual(results['task1']['action'], 'restored')
        self.assertEqual(results['broken']['action'], 'error')
        self.assertEqual(results['corrupt']['action'], 'error')
        self.assertEqual(self.cli('restore', 'task1')[0]['action'], 'existing')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 2)

    def test_worker_exec_captures_session_and_holds_lease(self):
        import fcntl
        run = self.restore_record()
        codex = self.root / 'bin/codex'
        # Exercise the actual wrapper and worker signal without any model request.
        codex.write_text('#!/bin/sh\nexport CODEX_THREAD_ID=12345678-1234-1234-1234-123456789abc\n'
                         'exec "$WORKFLOW_TEST_BIN" progress --run "$CONTROL_WORKFLOW_RUN_ID" --text checkpoint\n')
        codex.chmod(0o755)
        env = {**self.env, 'WORKFLOW_TEST_BIN':str(fixture.BINARY)}
        result = subprocess.run(run['launch_argv'], env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        saved = self.cli('run', run['id'])
        self.assertEqual(saved['agent_session']['source'], 'workflow:codex-worker')
        self.assertEqual(saved['agent_session']['value'], '12345678-1234-1234-1234-123456789abc')
        self.assertIsInstance(saved['hc_worker']['identity'], dict)
        with Path(saved['hc_worker']['lease']).open('r+') as lease:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # A foreign controller's thread ID must not replace the saved worker thread.
        env['CODEX_THREAD_ID'] = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
        self.cli('progress', '--run', run['id'], '--text', 'controller', env=env)
        self.assertEqual(self.cli('run', run['id'])['agent_session'], saved['agent_session'])
        # The one-shot wrapper cannot start the same generation twice.
        result = subprocess.run(run['launch_argv'], env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1)

    def test_restore_resume_failure_has_explicit_fallback(self):
        run = self.restore_record(agent_session={'agent':'codex','kind':'id',
            'source':'workflow:codex-worker','value':'12345678-1234-1234-1234-123456789abc'})
        self.reboot(run)
        self.cli('restore')
        path = self.root / 'rebooted.json'
        terminal = json.loads(path.read_text())
        terminal.update(state='finished', exit_code=1)
        path.write_text(json.dumps(terminal))
        result, = self.cli('restore', ok=False)
        self.assertIn('--fresh', result['error'])
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 2)
        Path(self.cli('run', run['id'])['hc_worker']['lease']).touch()
        self.assertEqual(self.cli('restore', 'task1', '--fresh')[0]['mode'], 'checkpoint')

    def test_restore_concurrent_and_desktop_failure_retry(self):
        run = self.restore_record()
        self.reboot(run)
        self.fault.write_text('doc-unavailable')
        procs = [subprocess.Popen([str(fixture.BINARY),'restore'],env=self.env,
                                 stdout=subprocess.PIPE,text=True) for _ in range(2)]
        results = [json.loads(p.communicate(timeout=10)[0])[0] for p in procs]
        self.assertEqual({r['action'] for r in results}, {'existing','restored'})
        self.assertTrue(all('desktop_layout_error' in r['hc'] for r in results))
        self.fault.write_text('')
        self.assertNotIn('desktop_layout_error', self.cli('restore')[0]['hc'])
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 2)

    def test_restore_repairs_only_its_original_desktop_root(self):
        run = self.restore_record()
        document = self.desktop()
        foreign = {'id':'foreign-tab','name':'Foreign','root':{'type':'block','content':{'terminal':'foreign'}}}
        document['value']['spaces'][0]['tabs'].append(foreign)
        # Persisted layout is copied independently of terminal process lifetime.
        self.reboot(run)
        (self.root / 'rebooted-desktop.json').write_text(json.dumps(document))
        (self.root / 'rebooted.json').write_text(json.dumps({'address':'t1','name':'foreign',
            'state':'live','created_ms':1,'argv':['sleep','600'],'labels':{}}))
        restored, = self.cli('restore')
        self.assertEqual(restored['hc']['address'], 't2')
        doc = json.loads((self.root / 'rebooted-desktop.json').read_text())
        own, other = doc['value']['spaces'][0]['tabs']
        self.assertEqual(other, foreign)
        self.assertEqual(own['root']['children'][0]['content']['terminal'], 't2')
        self.assertEqual(json.loads((self.root / 'rebooted.json').read_text())['name'], 'foreign')
        self.assertEqual(self.cli('restore')[0]['action'], 'existing')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 2)

    def test_restore_mcp_reports_partial_failure(self):
        run = self.restore_record()
        client = Client(fixture.BINARY, env=self.env)
        self.addCleanup(client.close)
        listed, failed = client.call('restore', {'list':True})
        self.assertFalse(failed)
        self.assertEqual(listed[0]['run'], run['id'])
        self.fault.write_text('socket-timeout')
        result, failed = client.call('restore', {})
        self.assertTrue(failed)
        self.assertEqual(result[0]['error_code'], 'hc_unavailable')

    def test_actual_worker_lease_prevents_second_worker_after_core_loss(self):
        import fcntl
        import time
        run = self.restore_record()
        ready = self.root / 'worker-ready'
        codex = self.root / 'bin/codex'
        codex.write_text('#!/usr/bin/env python3\nimport os,signal\nfrom pathlib import Path\n'
                         'Path(os.environ["WORKFLOW_TEST_READY"]).touch()\nsignal.pause()\n')
        codex.chmod(0o755)
        proc = subprocess.Popen(run['launch_argv'], env={**self.env,'WORKFLOW_TEST_READY':str(ready)},
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 5
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(ready.exists())
            with Path(run['hc_worker']['lease']).open('r+') as lease:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            (self.root / 'core').write_text('lost-core')
            self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
            self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 1)
        finally:
            proc.terminate()
            proc.communicate(timeout=10)
        self.assertEqual(self.cli('restore')[0]['mode'], 'idle')

    def test_fresh_drops_previous_session_until_new_worker_confirms(self):
        old = '12345678-1234-1234-1234-123456789abc'
        new = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
        run = self.restore_record(agent_session={'agent':'codex','kind':'id',
            'source':'workflow:codex-worker','value':old})
        self.reboot(run)
        self.assertEqual(self.cli('restore', 'task1', '--fresh')[0]['mode'], 'checkpoint')
        saved = self.cli('run', run['id'])
        self.assertIsNone(saved['agent_session'])
        # A real new process which exits before its first signal cannot restore the old ID.
        codex = self.root / 'bin/codex'
        codex.write_text('#!/bin/sh\nexit 0\n')
        codex.chmod(0o755)
        result = subprocess.run(saved['launch_argv'],env=self.env,capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (self.root / 'core').write_text('after-fresh')
        self.assertEqual(self.cli('restore')[0]['mode'], 'idle')
        self.assertIsNone(self.cli('run', run['id'])['agent_session'])
        # Confirm a second fresh conversation and resume only its new captured ID.
        path = self.root / 'after-fresh.json'
        terminal = json.loads(path.read_text());terminal['state'] = 'finished'
        path.write_text(json.dumps(terminal))
        Path(self.cli('run', run['id'])['hc_worker']['lease']).touch()
        self.cli('restore', 'task1', '--fresh')
        saved = self.cli('run', run['id'])
        codex.write_text('#!/bin/sh\nexport CODEX_THREAD_ID=' + new + '\n'
                         'exec "$WORKFLOW_TEST_BIN" progress --run "$CONTROL_WORKFLOW_RUN_ID" --text checkpoint\n')
        result = subprocess.run(saved['launch_argv'],env={**self.env,'WORKFLOW_TEST_BIN':str(fixture.BINARY)},
                                capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (self.root / 'core').write_text('new-session-core')
        self.assertEqual(self.cli('restore')[0]['mode'], 'resume')
        saved = self.cli('run', run['id'])
        self.assertEqual(saved['agent_session']['value'], new)
        self.assertIn(new, saved['hc_worker_argv'])
        self.assertNotIn(old, saved['hc_worker_argv'])

    def test_new_generation_without_identity_never_uses_old_launcher_boot(self):
        run = self.restore_record(agent_session={'agent':'codex','kind':'id',
            'source':'workflow:codex-worker','value':'12345678-1234-1234-1234-123456789abc'})
        self.reboot(run)
        self.fault.write_text('before-run')
        self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
        saved = self.cli('run', run['id'])
        self.assertTrue(saved['restore_pending'])
        self.assertIsNone(saved['hc_worker']['identity'])
        self.assertNotEqual(saved['hc_worker']['launch_identity']['boot_id'], saved['worker_identity']['boot_id'])
        (self.root / 'core').write_text('lost-during-restore')
        self.fault.write_text('')
        # New core plus an old original launcher boot cannot prove the latest request absent.
        result, = self.cli('restore', ok=False)
        self.assertIn('не доказано', result['error'])
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 2)
        # Legacy/incomplete generation with no launch identity remains unknown too.
        saved['hc_worker'].pop('launch_identity')
        self.save_record(saved)
        self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 2)

    def test_idle_unknown_start_has_its_own_generation_and_safe_repeat(self):
        run = self.restore_record()
        Path(run['hc_worker']['lease']).touch()
        old_lease = run['hc_worker']['lease']
        self.reboot(run)
        self.fault.write_text('disconnected')
        self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
        pending = self.cli('run', run['id'])
        self.assertEqual(pending['restore_mode'], 'idle')
        self.assertTrue(pending['restore_pending'])
        self.assertNotEqual(pending['hc_worker']['lease'], old_lease)
        self.assertNotEqual(pending['hc_worker']['launch_identity']['boot_id'], pending['worker_identity']['boot_id'])
        (self.root / 'core').write_text('another-core')
        self.fault.write_text('')
        self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 2)
        # Recovering access to the first peer reconciles the one original context terminal.
        (self.root / 'core').write_text('rebooted')
        self.assertEqual(self.cli('restore')[0]['action'], 'existing')
        self.assertEqual(self.cli('restore')[0]['action'], 'existing')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 2)

    def test_idle_wrapper_preserves_blocked_status_and_tracks_live_shell(self):
        import fcntl
        import time
        run = self.restore_record(status='blocked')
        task_path = self.root / 'tasks/task1.json'
        task = json.loads(task_path.read_text());task['status'] = 'blocked'
        task_path.write_text(json.dumps(task))
        self.reboot(run)
        self.assertEqual(self.cli('restore')[0]['mode'], 'idle')
        saved = self.cli('run', run['id'])
        old_thread = '12345678-1234-1234-1234-123456789abc'
        proc = subprocess.Popen(saved['launch_argv'],env={**self.env,'CODEX_THREAD_ID':old_thread,'HERDR_ENV':'1','HERDR_PANE_ID':'foreign-pane'},
                                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            lease_path = Path(saved['hc_worker']['lease'])
            deadline = time.monotonic() + 5
            while not lease_path.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(lease_path.exists())
            with lease_path.open('r+') as lease:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            (self.root / 'core').write_text('context-core-lost')
            self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
            self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 2)
        finally:
            out, err = proc.communicate('printf "%s\\n" "${CODEX_THREAD_ID-unset}" "${HERDR_ENV-unset}" "${HERDR_PANE_ID-unset}"\nexit\n',timeout=10)
        self.assertEqual(proc.returncode, 0, out + err)
        self.assertGreaterEqual(out.count('unset'), 3)
        self.assertNotIn('foreign-pane', out)
        self.assertNotIn(old_thread, out)
        self.assertEqual(self.cli('restore')[0]['mode'], 'idle')
        self.assertEqual(self.cli('run', run['id'])['status'], 'blocked')
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'blocked')
        # A context wrapper selected before cleanup cannot start after cleanup closes it.
        closed = self.cli('run', run['id'])
        closed['status'] = 'cancelled'
        closed['cleanup'] = {'status':'closed'}
        self.save_record(closed)
        task['status'] = 'cancelled'
        task_path.write_text(json.dumps(task))
        result = subprocess.run(closed['launch_argv'],env=self.env,input='',capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(Path(closed['hc_worker']['lease']).exists())

    def test_confirmed_reboot_retries_unacknowledged_intent_on_same_core(self):
        self.fault.write_text('before-run')
        run = self.wait_run(self.cli('start', 'task1')['run'], 'launch_failed')
        self.fault.write_text('')
        self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
        self.reboot(run, core='original')
        restored, = self.cli('restore')
        self.assertEqual((restored['action'], restored['mode']), ('restored', 'idle'))
        self.assertEqual(self.cli('restore')[0]['action'], 'existing')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 2)

    def test_confirmed_reboot_retries_pending_restore_on_same_core(self):
        run = self.restore_record()
        self.reboot(run)
        self.fault.write_text('before-run')
        self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
        pending = self.cli('run', run['id'])
        self.assertTrue(pending['restore_pending'])
        self.assertIsNone(pending['hc_created_ms'])
        self.fault.write_text('')
        self.assertEqual(self.cli('restore', ok=False)[0]['action'], 'error')
        self.reboot(pending, core='rebooted')
        self.assertEqual(self.cli('restore')[0]['action'], 'restored')
        self.assertEqual(self.cli('restore')[0]['action'], 'existing')
        self.assertEqual(len((self.root / 'spawns').read_text().splitlines()), 3)
