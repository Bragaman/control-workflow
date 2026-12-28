"""Review input checks through the public CLI with isolated, synthetic data."""
import json
from pathlib import Path
import unittest

import test_control as fixture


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

    def test_changes_compare_frozen_inputs_and_survive_missing_history(self):
        self.begin()
        folder = self.directory / 'checks'
        folder.mkdir()
        old = folder / 'old'
        mode = folder / 'mode'
        for path in (old, mode):
            path.write_text('original')
        a = self.finish_review('--artifact', str(folder))
        findings = [f'check {i}' for i in range(5)]
        self.conclude(a, 'changes_requested', findings)
        self.review_call('review-feedback', '--id', a['id'])
        self.review_call('review-feedback', '--id', a['id'], '--delivered')
        old.unlink()
        mode.chmod(0o700)
        for i in range(15):
            (folder / str(i)).write_text('added')
        self.report.write_text('## Состояние результата\n\nИсправлено')
        b = self.finish_review('--artifact', str(folder))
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
