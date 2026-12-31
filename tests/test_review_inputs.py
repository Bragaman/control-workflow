"""Review input checks through the public CLI with isolated, synthetic data."""
import json
from pathlib import Path
import unittest

import test_control as fixture
from mcp_client import Client


class ReviewInputs(unittest.TestCase):
    setUp = fixture.ControlTests.setUp
    cli = fixture.ControlTests.cli
    create = fixture.ControlTests.create
    wait_run = fixture.ControlTests.wait_run
    start = fixture.ControlTests.start
    git = fixture.ControlTests.git
    code_review = fixture.ControlTests.code_review
    fail_worktree_remove = fixture.ControlTests.fail_worktree_remove

    def begin(self, *extra):
        self.create('task1', '--no-code', '--task-kind', 'research', *extra)
        run = self.start()
        self.run_id = run['id']
        self.directory = self.root / 'runs' / self.run_id
        self.report = self.directory / 'report.md'
        self.report.write_text('## Состояние результата\n\nРезультат')
        self.rules = self.root / 'AGENTS.md'
        self.rules.write_text('Правила\n\n## Приёмка\n\nСверить критерии.\n')

    def review_call(self, cmd, *args, **kwargs):
        return self.cli(cmd, '--run', self.run_id, *args, **kwargs)

    def finish_review(self, *extra):
        return self.review_call('finish', '--report', str(self.report), *extra)['agent_review']

    def conclude(self, a, status='passed', findings=()):
        args = ['--id', a['id'], '--actor', 'independent']
        self.review_call('review-claim', *args)
        verdict = self.root / 'verdict.json'
        verdict.write_text(json.dumps(dict(version=a['version'], status=status, conclusion='Checked',
                                            findings=findings, suggestions=[], evidence=['Checked'], limitations=[])))
        result = self.review_call('review-conclude', *args, '--result', str(verdict))
        self.review_call('review-release', *args, '--evidence', 'Closed')
        return result

    def latest(self):
        return self.review_call('review-show', '--latest')['attempts'][-1]

    def test_resubmission_reuses_linked_decision_but_reviews_each_submission(self):
        self.begin()
        choice = self.directory / 'choice.md'
        choice.write_text('Для версии 2 выбран B, так как A теряет поля.')
        add = ['memory-add', '--project', 'lab', '--kind', 'decision', '--title', 'Формат']
        old = self.review_call(*add, '--text', 'Для версии 1 выбран A.')
        saved = self.review_call(*add, '--file', str(choice), '--replaces', Path(old['file']).stem,
                                 '--change', 'Сменить формат')
        a = self.finish_review('--decisions', str(choice))
        self.conclude(a, 'changes_requested', ['Указать версию в отчёте'])
        self.review_call('review-feedback', '--id', a['id'])
        self.review_call('review-feedback', '--id', a['id'], '--delivered')
        self.report.write_text('## Состояние результата\n\nВерсия 2')
        b = self.finish_review('--decisions', str(choice))
        self.assertNotEqual(a['id'], b['id'])
        rows = self.cli('memory-list', '--project', 'lab', '--limit', '10')['items']
        self.assertEqual(len(rows), 3)
        self.assertEqual(next(r for r in rows if r['kind'] == 'work')['version_count'], 2)
        prior = next(r for r in rows if r['id'] == Path(old['file']).stem)
        self.assertEqual([u['id'] for u in prior['updates']], [Path(saved['file']).stem])

    def test_changes_compare_frozen_inputs_and_survive_missing_history(self):
        self.begin()
        folder = self.directory / 'checks'
        folder.mkdir()
        old = folder / 'old'
        mode = folder / 'mode'
        for path in (old, mode):
            path.write_text('original')
        a = self.finish_review('--artifact', str(folder))
        self.assertNotIn('--section changes', Path(a['packet']).read_text())
        findings = [f'check {i}' for i in range(5)]
        self.conclude(a, 'changes_requested', findings)
        self.review_call('review-feedback', '--id', a['id'])
        self.assertEqual(self.review_call('review-show')['handoff']['action'], 'deliver_feedback')
        self.review_call('review-feedback', '--id', a['id'], '--delivered')
        self.assertEqual(self.review_call('review-show')['handoff']['action'], 'continue_revision')
        old.unlink()
        mode.chmod(0o700)
        for i in range(15):
            (folder / str(i)).write_text('added')
        self.report.write_text('## Состояние результата\n\nИсправлено')
        b = self.finish_review('--artifact', str(folder))
        self.assertIn('--section changes', Path(b['packet']).read_text())
        self.assertIn('changes', self.review_call('review-read')['sections'])

        def changes(attempt, **kwargs):
            return self.review_call('review-read', '--id', attempt['id'], '--section', 'changes', **kwargs)

        self.assertEqual(changes(a)['reason'], 'no_prior_findings')
        guide = changes(b)
        self.assertTrue(guide['available'])
        self.assertEqual(guide['version'], b['version'])
        self.assertEqual(guide['previous_id'], a['id'])
        self.assertEqual(guide['previous_version'], a['version'])
        self.assertEqual(guide['findings'], findings)
        self.assertEqual(guide['evidence'], ['Checked'])
        self.assertEqual(guide['changed_sections'], ['submission'])
        expected = {str(folder / str(i)): 'added' for i in range(15)}
        expected.update({str(old): 'removed', str(mode): 'modified',
                         str(self.directory / 'result.md'): 'modified'})
        self.assertEqual(guide['files'], expected)
        mode.write_text('live edit')
        self.assertEqual(changes(b), guide)
        Path(a['snapshot']).rename(self.directory / 'missing')
        fallback = changes(b)
        self.assertFalse(fallback['available'])
        self.assertEqual(fallback['reason'], 'previous_snapshot_unavailable')
        self.assertNotIn('files', fallback)
        self.assertEqual(fallback['findings'], findings)
        Path(b['snapshot']).write_text('{}')
        changes(b, ok=False)

    def test_changes_follow_authorized_failed_findings_only(self):
        self.begin()
        evidence = self.directory / 'evidence.md'

        def submit(text):
            evidence.write_text(text)
            return self.finish_review('--artifact', str(evidence))

        def guide():
            return self.review_call('review-read', '--section', 'changes')

        a = submit('original')
        self.conclude(a, 'changes_requested', ['first'])
        self.review_call('review-feedback', '--id', a['id'])
        self.review_call('review-feedback', '--id', a['id'], '--delivered')
        b = submit('regression')
        self.conclude(b, 'failed', ['second'])
        self.review_call('review-feedback', '--id', b['id'], ok=False)
        returned = self.review_call('review-feedback', '--id', b['id'], '--user-requested')
        self.assertIn('second', returned['feedback_message'])
        # Resubmission can precede the delivery receipt.
        c = submit('original')
        self.assertEqual(guide()['previous_id'], b['id'])
        self.assertEqual(guide()['findings'], ['second'])
        self.assertEqual(guide()['files'][str(evidence)], 'modified')
        self.review_call('review-feedback', '--id', b['id'], '--delivered')
        self.conclude(c, 'failed')
        self.review_call('review-feedback', '--id', c['id'], '--user-requested')
        self.review_call('review-feedback', '--id', c['id'], '--delivered')
        d = submit('original')
        self.assertEqual(guide()['previous_id'], b['id'])
        self.assertEqual(guide()['files'][str(evidence)], 'modified')
        # A new request alone does not return the findings to the worker.
        self.conclude(d, 'failed', ['not returned'])
        self.review_call('review-request', '--user-requested')
        self.assertEqual(guide()['previous_id'], b['id'])

    def test_changes_include_unrelated_code_and_repository(self):
        _, wt, r = self.code_review()
        self.run_id = r['id']
        a = self.review_call('review-request')
        self.conclude(a, 'changes_requested', ['fix example.txt'])
        self.review_call('review-feedback', '--id', a['id'])
        self.review_call('review-feedback', '--id', a['id'], '--delivered')
        (wt / 'example.txt').write_text('fixed')
        (wt / 'added.txt').write_text('unrelated regression')
        self.review_call('finish', '--report', str(self.root / 'report.md'))
        self.review_call('review-request')
        guide = self.review_call('review-read', '--section', 'changes')
        self.assertIn('repositories', guide['changed_sections'])
        self.assertEqual(guide['files'], {str(wt / name): 'modified'
                                         for name in ['example.txt', 'added.txt']})

    def test_only_exact_irrelevant_transport_change_keeps_passed(self):
        self.begin()
        a = self.finish_review()
        self.conclude(a)
        before = self.rules.read_text()
        added = '## Браузер\n\nСначала используй Playwright MCP.\n\n'
        self.rules.write_text(added + before)
        view = self.latest()
        self.assertFalse(view['stale'])
        self.assertTrue(view['changes']['transport_only'])
        self.assertEqual(view['changes']['reasons'], ['instructions'])
        self.assertNotEqual(view['version'], view['changes']['to'])
        reused = self.review_call('review-request')
        self.assertEqual(reused['id'], a['id'])
        self.assertEqual(reused['instruction_audit'], [view['changes']])
        again = self.review_call('review-request')
        self.assertEqual(again['instruction_audit'], reused['instruction_audit'])
        self.assertEqual(self.review_call('review-read', '--id', a['id'], '--section', 'blob',
                                          '--path', str(self.rules))['content'], before)
        for changed in [added.replace('Сначала используй', 'Используй сначала'),
                        added + 'Дополнительная проверка.\n', added + 'Нужно согласование.\n']:
            self.rules.write_text(changed + before)
            self.assertTrue(self.latest()['stale'])
        self.rules.write_text(added + before)
        self.assertEqual(self.cli('complete', 'task1', '--by', 'user')['status'], 'done')
        self.assertFalse(self.latest()['stale'])

    def test_transport_named_in_task_and_changed_criteria_require_review(self):
        self.begin('--expected-result', 'Проверка браузера')
        a = self.finish_review()
        self.conclude(a)
        self.rules.write_text('## Браузер\n\nСначала используй Playwright MCP.\n\n' + self.rules.read_text())
        self.assertTrue(self.latest()['stale'])
        self.cli('task-set', 'task1', '--acceptance', 'Проверить ещё раз')
        repeat = self.review_call('review-request')
        self.assertEqual(repeat['retry']['reasons'], ['criteria', 'instructions'])
        self.assertEqual(repeat['retry']['review'], a['id'])

    def test_absent_approval_and_unfrozen_link_never_create_pending(self):
        self.begin()
        proof = self.directory / 'check log.txt'
        proof.write_text('Verified')
        self.report.write_text('## Состояние результата\n\n[Проверка](check%20log.txt#ok)\nRequired approval: user-decisions.md\n[web](https://example.test/)\n`[sample](example.txt)`\n')
        error = self.finish_review()
        self.assertEqual(error['status'], 'failed')
        self.assertIn(str(proof), error['error'])
        self.assertIn('user-decisions.md', error['error'])
        self.assertNotIn('example.txt', error['error'])
        self.assertFalse((self.directory / 'agent-review.json').exists())
        decisions = self.directory / 'user-decisions.md'
        decisions.write_text('Approved')
        self.review_call('review-request', '--artifact', str(proof), ok=False)
        self.assertFalse((self.directory / 'reviews').exists())
        a = self.review_call('review-request', '--artifact', str(proof), '--artifact', str(decisions))
        self.assertEqual(a['status'], 'pending')
        self.conclude(a)
        decisions.write_text('Updated')
        self.assertEqual(self.latest()['changes']['reasons'], ['evidence'])

    def test_present_decisions_must_be_frozen_even_without_a_link(self):
        self.begin()
        decisions = self.directory / 'user-decisions.md'
        decisions.write_text('Approved')
        self.assertIn('user-decisions.md', self.finish_review()['error'])
        a = self.review_call('review-request', '--artifact', str(decisions))
        self.assertEqual(a['status'], 'pending')

    def test_plan_and_criteria_declarations_must_have_frozen_regular_files(self):
        self.create()
        plan = self.root / 'tasks/task1/plan.md'
        plan.parent.mkdir()
        plan.write_text('Required approval: signed.txt')
        self.cli('task-set', 'task1', '--acceptance', 'Required artifact: proof.txt')
        self.run_id = self.start()['id']
        self.directory = self.root / 'runs' / self.run_id
        self.report = self.directory / 'report.md'
        self.report.write_text('## Состояние результата\n\nResult')
        error = self.finish_review()['error']
        self.assertIn('proof.txt', error)
        self.assertIn('signed.txt', error)
        proof = self.directory / 'proof.txt'
        proof.write_text('Checked')
        signed = self.directory / 'signed.txt'
        signed.symlink_to(proof)
        self.review_call('review-request', '--artifact', str(proof), '--artifact', str(signed), ok=False)
        self.assertFalse((self.directory / 'agent-review.json').exists())
        signed.unlink()
        signed.write_text('Approved')
        attempt = self.review_call('review-request', '--artifact', str(proof), '--artifact', str(signed))
        self.assertEqual(attempt['status'], 'pending')

    def test_deployment_and_technical_retry_reasons(self):
        self.begin()
        decisions = self.directory / 'decisions.md'
        decisions.write_text('Choice')
        a = self.finish_review('--decisions', str(decisions))
        self.assertIn(str(decisions), json.loads(Path(a['snapshot']).read_text())['manifest']['files'])
        self.conclude(a, 'failed')
        b = self.review_call('review-request', '--user-requested')
        self.assertEqual(b['retry']['reasons'], ['technical_failure'])
        (self.directory / 'result.md').write_text('Результат\n- Production проверен')
        self.assertEqual(self.latest()['changes']['reasons'], ['deployment', 'result'])
        summary = self.cli('run', self.run_id, '--compact')['result_summary']['review']
        self.assertEqual(summary['changes'], self.latest()['changes'])

    def test_new_approval_invalidates_passed_until_frozen_and_reviewed(self):
        self.begin()
        a = self.finish_review()
        self.conclude(a)
        self.review_call('review-release', '--id', a['id'], '--actor', 'independent', '--evidence', 'Closed')
        approval = self.directory / 'user-decisions.md'
        approval.write_text('Pause')
        summary = self.review_call('review-show', '--latest')
        self.assertTrue(summary['attempts'][-1]['stale'])
        self.assertIn('user-decisions.md', summary['attempts'][-1]['changes']['evidence_error'])
        self.assertFalse(summary['handoff']['ready_for_user'])
        self.assertEqual(self.cli('run', self.run_id, '--compact')['result_summary']['review']['status'], 'stale')
        self.cli('git-publish', 'task1', ok=False)
        self.cli('accept', 'task1', '--by', 'user', ok=False)
        self.cli('complete', 'task1', ok=False)
        approval.write_text('Approved')
        b = self.review_call('review-request', '--artifact', str(approval))
        self.conclude(b)
        self.review_call('review-release', '--id', b['id'], '--actor', 'independent', '--evidence', 'Closed')
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')
        approval.unlink()
        self.assertFalse(self.latest()['stale'])

    def test_transport_in_plan_alone_requires_review(self):
        plan = self.root / 'tasks/task1/plan.md'
        plan.parent.mkdir(parents=True, exist_ok=True)
        plan.write_text('Проверить браузер и Playwright')
        self.begin()
        self.assertEqual((self.directory / 'plan.initial.md').read_bytes(), plan.read_bytes())
        a = self.finish_review()
        self.conclude(a)
        self.rules.write_text('## Браузер\n\nСначала используй Playwright MCP.\n\n' + self.rules.read_text())
        self.assertTrue(self.latest()['stale'])
        self.assertNotEqual(self.review_call('review-request')['id'], a['id'])

    def test_local_file_uri_and_balanced_destinations_after_relocation(self):
        self.begin()
        sub = self.directory / 'source'
        sub.mkdir()
        self.report = sub / 'report.md'
        proof = sub / 'file(2(a)).txt'
        uri = self.directory / 'approval 1.txt'
        self.report.write_text('## Состояние результата\n\n' + ('[Proof](file(2(a)).txt#fragment) [URI](' + uri.as_uri() + '?v=1)'))
        error = self.finish_review()['error']
        self.assertIn(str(proof), error)
        self.assertIn(str(uri), error)
        self.assertIn('source/file%282%28a%29%29.txt#fragment', (self.directory / 'result.md').read_text())
        proof.write_text('Checked')
        uri.write_text('Approved')
        a = self.review_call('review-request', '--artifact', str(proof), '--artifact', str(uri))
        self.assertEqual(a['status'], 'pending')

    def test_literal_parentheses_do_not_bypass_preflight(self):
        self.begin()
        self.report.write_text('## Состояние результата\n\n[Proof](missing(2).txt)')
        self.assertIn('missing(2).txt', self.finish_review()['error'])

    def passed_code(self, approval=False, artifact=None):
        repo, wt, run = self.code_review()
        self.run_id = run['id']
        directory = self.root / 'runs' / self.run_id
        report = directory / 'result.md'
        report.write_text('## Состояние результата\n\n' + (f'Required artifact: {wt / "added.txt"}'))
        decisions = directory / 'user-decisions.md'
        args = []
        if approval:
            decisions.write_text('Approved')
            args = ['--artifact', str(decisions)]
        if artifact:
            args.extend(['--artifact', str(artifact)])
        self.cli('task-set', 'task1', '--agent-review-policy', 'auto')
        a = self.review_call('review-request', *args)
        self.conclude(a)
        self.review_call('review-release', '--id', a['id'], '--actor', 'independent', '--evidence', 'Closed')
        return wt, decisions

    def interrupt_cleanup(self, wt):
        failure = self.fail_worktree_remove(wt)
        self.cli('complete', 'task1', '--commit-message', 'Publish verified changes', ok=False)
        failure.unlink()
        self.assertTrue(wt.exists())

    def test_retry_rechecks_live_criteria_and_instructions(self):
        wt, _ = self.passed_code(approval=True)
        self.interrupt_cleanup(wt)
        original = self.cli('show', 'tasks', 'task1')['acceptance']
        self.cli('task-set', 'task1', '--acceptance', 'Required approval: extra-approval.md')
        self.assertIn('extra-approval.md', self.cli('complete', 'task1', ok=False)['error'])
        self.cli('task-set', 'task1', '--acceptance', 'Changed scope')
        self.cli('complete', 'task1', ok=False)
        self.assertTrue(wt.exists())
        self.cli('task-set', 'task1', '--acceptance', original)
        rules = wt.parent / 'AGENTS.md'
        rules.write_text('New requirement')
        self.cli('complete', 'task1', ok=False)
        self.assertTrue(wt.exists())
        rules.unlink()
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')

    def test_retry_rechecks_artifact_directory_membership(self):
        proofs = self.root / 'proofs'
        proofs.mkdir()
        (proofs / 'one.txt').write_text('Reviewed')
        wt, _ = self.passed_code(artifact=proofs)
        self.interrupt_cleanup(wt)
        extra = proofs / 'two.txt'
        extra.write_text('New evidence')
        self.cli('complete', 'task1', ok=False)
        self.cli('accept', 'task1', '--by', 'user', ok=False)
        self.assertTrue(wt.exists())
        extra.unlink()
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')

    def test_required_worktree_input_survives_removal_as_verified_blob(self):
        wt, _ = self.passed_code()
        done = self.cli('complete', 'task1', '--commit-message', 'Save changes and evidence')
        self.assertEqual(done['status'], 'done')
        self.assertFalse(wt.exists())
        self.assertFalse(self.latest()['stale'])
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')

    def test_retry_rechecks_live_decision_before_removing_worktree(self):
        wt, decisions = self.passed_code(approval=True)
        self.interrupt_cleanup(wt)
        decisions.write_text('Do NOT proceed')
        self.assertTrue(self.latest()['stale'])
        self.cli('complete', 'task1', ok=False)
        self.cli('accept', 'task1', '--by', 'user', ok=False)
        self.assertTrue(wt.exists())
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'review')
        decisions.unlink()
        self.cli('complete', 'task1', ok=False)
        self.assertTrue(wt.exists())
        decisions.write_text('Approved')
        self.assertEqual(self.cli('complete', 'task1')['status'], 'done')
        self.assertFalse(wt.exists())
        decisions.write_text('Later edit')
        self.assertFalse(self.latest()['stale'])

    def test_check_only_validates_same_inputs_without_submission(self):
        self.begin()
        client = Client(fixture.BINARY, env=self.env)
        self.addCleanup(client.close)
        proof = self.directory / 'proof.txt'
        proof.write_text('OK')
        decisions = self.directory / 'user-decisions.md'
        decisions.write_text('Decision')
        self.report.write_text('## Состояние результата\n[Proof](proof.txt)')
        args = dict(run=self.run_id, report=str(self.report), decisions=str(decisions), check_only=True)
        flags = ['--report', str(self.report), '--decisions', str(decisions)]
        before = (self.directory / 'state.json').read_bytes()
        self.assertTrue(client.call('finish', args)[1])
        self.review_call('finish', *flags, '--check-only', ok=False)
        flags.extend(['--artifact', str(proof)])
        check = self.review_call('finish', *flags, '--check-only')
        self.assertTrue(check['review_inputs_checked'])
        self.assertFalse(check['submitted'])
        self.assertEqual(client.call('finish', dict(args, artifact=[str(proof)])), (check, False))
        self.assertEqual((self.directory / 'state.json').read_bytes(), before)
        self.assertFalse((self.directory / 'result.md').exists())
        self.assertFalse((self.directory / 'agent-review.json').exists())
        self.assertEqual(self.cli('memory-list', '--project', 'lab'), [])
        proof.write_text('')
        self.assertEqual(self.review_call('finish', *flags)['agent_review']['status'], 'failed')

    def test_next_step_uses_fresh_verdict_and_never_grants_acceptance(self):
        self.begin()
        assignment = (self.directory / 'assignment.md').read_text()
        self.assertIn('memory-list --project lab', assignment)
        self.assertIn('запроси worktree', assignment)
        pending = self.finish_review()

        def summary():
            return self.cli('run', self.run_id, '--compact')['result_summary']

        self.assertIn('pending', summary()['next_step'])
        original = self.rules.read_text()
        self.rules.write_text('Changed')
        self.assertEqual(self.review_call('review-show')['handoff']['action'], 'refresh_review')
        self.assertNotIn('pending', summary()['next_step'])
        self.rules.write_text(original)
        verdict = self.conclude(pending)
        self.assertEqual(summary()['next_step'], verdict['handoff']['next'])
        self.assertEqual(summary()['acceptance']['status'], 'not_accepted')
        self.rules.write_text('Changed again')
        self.assertFalse(self.review_call('review-show')['handoff']['ready_for_user'])
        self.assertNotEqual(summary()['next_step'], verdict['handoff']['next'])

    def assert_handoff(self, action, status=None):
        shown = self.review_call('review-show', '--latest')
        client = Client(fixture.BINARY, env=self.env)
        self.addCleanup(client.close)
        self.assertEqual(client.call('review-show', dict(run=self.run_id, latest=True)), (shown, False))
        step = shown['handoff']
        self.assertEqual(step['action'], action)
        self.assertFalse(step['ready_for_user'])
        self.assertEqual('--delivered' in step['next'], action == 'deliver_feedback')
        if status:
            for view in (self.cli('run', self.run_id, '--compact'),
                         client.call('run', dict(id=self.run_id, compact=True))[0]):
                summary = view['result_summary']
                self.assertEqual(summary['review']['status'], status)
                self.assertEqual(summary['next_step'], step['next'])
        return step['next']

    def test_review_step_after_manual_to_auto_without_request(self):
        self.begin('--agent-review-policy', 'manual')
        self.finish_review()
        self.cli('task-set', 'task1', '--agent-review-policy', 'auto')
        step = self.assert_handoff('request_review', 'not_requested')
        self.assertIn('review-request', step)
        self.assertFalse((self.directory / 'agent-review.json').exists())
        self.assertEqual(self.review_call('review-request')['status'], 'pending')
        self.assert_handoff('run_independent_review', 'pending')

    def test_review_step_stale_failure_still_requires_user_request(self):
        self.begin()
        self.conclude(self.finish_review(), 'failed')
        step = self.assert_handoff('report_review_failure', 'failed')
        self.rules.write_text('Changed')
        self.assertTrue(self.latest()['stale'])
        self.assertEqual(self.assert_handoff('report_review_failure', 'failed'), step)
        self.assertIn('пользователя', step)
        self.assertIn('--user-requested', self.review_call('review-request', ok=False)['error'])
        self.assertEqual(self.review_call('review-request', '--user-requested')['status'], 'pending')

    def test_review_step_snapshot_error_is_not_an_unrequested_review(self):
        self.begin()
        missing = self.root / 'missing'
        self.assertEqual(self.finish_review('--artifact', str(missing))['status'], 'failed')
        missing.write_text('Restored')
        self.assert_handoff('report_review_failure')
        summary = self.cli('run', self.run_id, '--compact')['result_summary']
        self.assertEqual(summary['review']['status'], 'unknown')
        self.assertIn('Не удалось запросить ревью', summary['review']['error'])

    def test_interrupted_feedback_does_not_target_old_worker(self):
        self.begin()
        a = self.finish_review()
        self.conclude(a, 'changes_requested', ['Fix'])
        self.cli('task-set', 'task1', '--status', 'ready')
        saved = self.review_call('review-feedback', '--id', a['id'], '--user-requested')
        self.assertIsNone(saved['feedback_target_run'])
        self.assert_handoff('check_continuation')
        self.assertEqual(self.cli('show', 'tasks', 'task1')['status'], 'ready')
        self.env.update(FAKE_LIVE='1', FAKE_AUTO_ASSIGNMENT='1')
        opened = self.cli('open', 'task1')[0]
        self.assertEqual((opened['action'], opened['run']), ('recovered', self.run_id))
        self.assert_handoff('check_continuation')
        self.assertEqual(self.review_call('review-feedback', '--id', a['id'])['feedback_message'],
                         saved['feedback_message'])

    def test_feedback_handoff_waits_for_answer(self):
        self.begin()
        a = self.finish_review()
        self.conclude(a, 'changes_requested', ['Fix'])
        self.review_call('review-feedback', '--id', a['id'])
        self.review_call('block', '--question', 'Как продолжить?', '--checkpoint', 'Сохранено')
        self.assert_handoff('answer_question')
        self.cli('answer', 'task1', '--text', 'Продолжай')
        self.assert_handoff('deliver_feedback')
        self.review_call('review-feedback', '--id', a['id'], '--delivered')
        self.assert_handoff('continue_revision')

    def test_feedback_handoff_repairs_partial_transition_before_delivery(self):
        self.begin()
        a = self.finish_review()
        self.conclude(a, 'changes_requested', ['Fix'])
        task = self.root / 'tasks/task1.json'
        before = task.read_bytes()
        self.review_call('review-feedback', '--id', a['id'])
        task.write_bytes(before)
        self.assert_handoff('resume_feedback')
        self.review_call('review-feedback', '--id', a['id'])
        self.assert_handoff('deliver_feedback')

    def cancelled_handoff(self, verdict):
        self.begin()
        a = self.finish_review()
        if verdict != 'pending':
            self.conclude(a, verdict, ['Fix'] if verdict == 'changes_requested' else [])
        self.cli('task-set', 'task1', '--status', 'cancelled')
        self.assert_handoff('cancelled')

    def test_cancelled_handoff_pending(self):
        self.cancelled_handoff('pending')

    def test_cancelled_handoff_changes(self):
        self.cancelled_handoff('changes_requested')

    def test_cancelled_handoff_passed(self):
        self.cancelled_handoff('passed')

    def test_legacy_revision_zero_handoff_is_consistent(self):
        self.begin('--agent-review-policy', 'manual')
        self.finish_review()
        state = self.directory / 'state.json'
        record = json.loads(state.read_text())
        record.pop('result_revision')
        state.write_text(json.dumps(record))
        self.cli('task-set', 'task1', '--agent-review-policy', 'auto')
        a = self.review_call('review-request')
        self.assertEqual(a['submission'], 0)
        client = Client(fixture.BINARY, env=self.env)
        self.addCleanup(client.close)
        for status, action in [('pending', 'run_independent_review'), ('running', 'wait_for_reviewer')]:
            if status == 'running':
                self.review_call('review-claim', '--id', a['id'], '--actor', 'independent')
            shown = self.review_call('review-show')
            self.assertEqual(shown['handoff']['action'], action)
            self.assertEqual(client.call('review-show', dict(run=self.run_id)), (shown, False))
            for view in (self.cli('run', self.run_id, '--compact'),
                         client.call('run', dict(id=self.run_id, compact=True))[0]):
                self.assertEqual(view['result_summary']['review']['status'], status)
        self.conclude(a)
        self.assertTrue(self.review_call('review-show')['handoff']['ready_for_user'])
        record['result_revision'] = 1
        state.write_text(json.dumps(record))
        self.assertFalse(self.review_call('review-show')['handoff']['ready_for_user'])
        summary = self.cli('run', self.run_id, '--compact')['result_summary']
        self.assertEqual(summary['review']['status'], 'unknown')

    def test_preview_includes_future_result_once(self):
        self.begin()
        result = self.directory / 'result.md'
        args = ['--report', str(self.report), '--artifact', str(result)]
        self.assertTrue(self.review_call('finish', *args, '--check-only')['review_inputs_checked'])
        self.assertFalse(result.exists())
        self.assertEqual(self.review_call('finish', *args)['agent_review']['status'], 'pending')

    def test_review_storage_preserves_bytes_modes_and_independent_reads(self):
        from concurrent.futures import ThreadPoolExecutor
        import os
        import subprocess
        import sys

        self.begin()
        inputs = self.directory / 'proof'
        inputs.mkdir()
        a, b = inputs / 'a', inputs / 'b'
        data = b'\x00\xff' * 8192
        a.write_bytes(data)
        b.write_bytes(data)
        b.chmod(0o700)
        (inputs / 'link').symlink_to('b')
        small = [inputs / str(n) for n in (6, 4095, 4096, 4097)]
        for path in small:
            path.write_bytes(b'x' * int(path.name))
        first = self.finish_review('--artifact', str(inputs))
        a.write_bytes(b'changed')
        with ThreadPoolExecutor(2) as pool:
            second, retry = pool.map(lambda _: self.review_call('review-request'), range(2))
        self.assertEqual(second['id'], retry['id'])
        self.assertNotEqual(first['version'], second['version'])

        def stored(attempt, path):
            snapshot = Path(attempt['snapshot'])
            item = json.loads(snapshot.read_bytes())['manifest']['files'][str(path)]
            return snapshot.parent / item['blob']

        copies = [stored(first, a), stored(first, b), stored(second, b)]
        self.assertEqual(len({p.stat().st_ino for p in [a, b, *copies]}), 5)
        self.assertEqual(stored(second, a).read_bytes(), b'changed')
        self.assertEqual(stored(first, inputs / 'link').read_bytes(), b'b')
        before = self.cli('review-storage')
        self.assertEqual(before['snapshots'], 2)
        self.assertGreaterEqual(before['duplicate_bytes'], 2 * len(data))
        if sys.platform == 'linux' and subprocess.check_output(
                ['stat', '-f', '-c', '%T', inputs], text=True).strip() == 'btrfs':
            import fcntl
            import struct

            def first_block(path):
                # FS_IOC_FIEMAP with FIEMAP_FLAG_SYNC and space for one extent.
                buf = bytearray(struct.pack('QQ4I', 0, 2**64 - 1, 1, 0, 1, 0) + bytes(56))
                with path.open('rb') as f:
                    fcntl.ioctl(f, 0xc020660b, buf)
                address = struct.unpack_from('Q', buf, 40)[0]
                self.assertGreater(address, 0)
                return address

            for path in [b, *small]:
                self.assertEqual(first_block(stored(first, path)), first_block(stored(second, path)))
            index = self.root / '.review-blobs.json'
            hint = json.loads(index.read_bytes())
            self.assertTrue(any(ready for _, ready in hint.values()))
            index.unlink()
            index.symlink_to(b)
            self.cli('review-storage', '--apply', ok=False)
            self.assertTrue(index.is_symlink())
            index.unlink()
            for _ in range(2):
                self.assertEqual(self.cli('review-storage', '--apply'), dict(before, applied=True))
        for p in copies:
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            self.assertEqual(p.read_bytes(), data)
        copies[0].write_bytes(b'broken')
        self.cli('review-storage', '--apply', ok=False)
        self.review_call('review-read', '--id', first['id'], ok=False)
        self.assertEqual(self.review_call('review-read', '--id', second['id'])['version'], second['version'])
        self.assertEqual(copies[1].read_bytes(), data)
        copies[0].unlink()
        copies[0].symlink_to(b)
        self.cli('review-storage', ok=False)
        copies[0].unlink()
        os.link(b, copies[0])
        self.cli('review-storage', ok=False)
        self.assertEqual(b.read_bytes(), data)

    def test_explicit_historical_read_leaves_previous_run_unchanged(self):
        self.begin()
        a = self.finish_review()
        task = self.root / 'tasks/task1.json'
        record = json.loads(task.read_text())
        record['active_run'] = 'another-run'
        task.write_text(json.dumps(record))
        ledger = self.directory / 'agent-review.json'
        original = ledger.read_bytes()
        self.assertEqual(self.review_call('review-read', '--id', a['id'])['version'], a['version'])
        self.review_call('review-read', ok=False)
        self.review_call('review-request', ok=False)
        self.assertEqual(ledger.read_bytes(), original)

    def test_incomplete_review_scan_never_replaces_index(self):
        import os
        import sys

        self.begin()
        a = self.finish_review()
        index = self.root / '.review-blobs.json'
        original = index.read_bytes() if sys.platform == 'linux' else None
        state = self.directory / 'state.json'
        ledger = self.directory / 'agent-review.json'
        before = self.cli('review-storage')
        self.assertEqual(before['snapshots'], 1)

        def refused(reason):
            for flag in ([], ['--apply']):
                with self.subTest(reason=reason, flag=flag):
                    self.cli('review-storage', *flag, ok=False)
                    if original is not None:
                        self.assertEqual(index.read_bytes(), original)

        if os.geteuid() != 0:
            mode = self.directory.stat().st_mode
            try:
                self.directory.chmod(0o600)
                refused('inaccessible run')
            finally:
                self.directory.chmod(mode)
        saved = state.read_bytes()
        state.unlink()
        refused('missing state')
        state.write_text(json.dumps(dict(json.loads(saved), id='another-run')))
        refused('wrong run id')
        state.write_bytes(saved)
        moved = ledger.rename(ledger.with_suffix('.saved'))
        ledger.symlink_to(moved)
        refused('redirected ledger')
        ledger.unlink()
        moved.rename(ledger)
        self.assertEqual(self.cli('review-storage'), before)
        if original is not None:
            self.review_call('review-request', '--artifact', str(index), ok=False)
            self.assertEqual(self.review_call('review-read')['version'], a['version'])
            if before['files'] == before['unique'] or any(ready for _, ready in json.loads(original).values()):
                self.assertEqual(self.cli('review-storage', '--apply'), dict(before, applied=True))
