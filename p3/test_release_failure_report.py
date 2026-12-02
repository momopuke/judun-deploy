"""Offline tests for sanitized, duplicate-resistant release failure logging."""
import importlib.util
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('release_failure_report',
                                              HERE / 'release_failure_report.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

SHA = 'a' * 40
RUN = '45000000000'
RESULTS = dict(original_signed_production='success',
               release_change_classification='success',
               offline_guard='success',
               dual_site_minute_recheck='failure',
               maintenance_commission_readonly='skipped')


class FailureReportTest(unittest.TestCase):
    def test_build_sanitized_failure(self):
        marker, body = module.build_failure(RUN, '1', SHA, RESULTS)
        self.assertIn('45000000000', body)
        self.assertIn(marker, body)
        self.assertIn('BLOCKED', body)
        self.assertNotIn('JUDUN_STAGE_AUTH_TOKEN', body)
        self.assertNotIn('GITHUB_TOKEN', body)

    def test_success_or_skip_means_no_failure(self):
        self.assertIsNone(module.build_failure(
            RUN, '1', SHA, dict(RESULTS, dual_site_minute_recheck='skipped')))
        self.assertIsNone(module.build_failure(
            RUN, '1', SHA, dict(RESULTS, dual_site_minute_recheck='success')))

    def test_maintenance_failure_and_cancel_are_reported_without_release_failure(self):
        for status in ('failure', 'cancelled'):
            r = dict(RESULTS, original_signed_production='skipped',
                     offline_guard='skipped', dual_site_minute_recheck='skipped',
                     maintenance_commission_readonly=status)
            with self.subTest(status=status):
                marker, body = module.build_failure(RUN, '1', SHA, r)
                self.assertIn('maintenance_commission_readonly=' + status, body)
                self.assertIn('禁止直接重簽重送', body)
                self.assertNotIn('GITHUB_TOKEN', body)
                self.assertIn('BLOCKED', body)

    def test_successful_maintenance_is_not_an_incident(self):
        r = dict(RESULTS, original_signed_production='skipped',
                 offline_guard='skipped', dual_site_minute_recheck='skipped',
                 maintenance_commission_readonly='success')
        self.assertIsNone(module.build_failure(RUN, '1', SHA, r))

    def test_maintenance_job_status_must_be_explicit(self):
        r = dict(RESULTS)
        del r['maintenance_commission_readonly']
        with self.assertRaisesRegex(module.ReportError, 'INVALID_JOB_LIST'):
            module.build_failure(RUN, '1', SHA, r)

    def test_workflow_wires_maintenance_alert(self):
        workflow = (HERE.parent / '.github/workflows/verify-v1286-live.yml').read_text()
        report = workflow.split('  report-failed-release:', 1)[1]
        self.assertIn('maintenance-commission-readonly]', report)
        for status in ('failure', 'cancelled'):
            self.assertIn("needs.maintenance-commission-readonly.result == '" + status + "'", report)
        self.assertIn('JUDUN_MAINTENANCE_RESULT: ${{ needs.maintenance-commission-readonly.result }}', report)
        self.assertIn('issues: write', report)
        self.assertNotIn('id-token: write', report)

    def test_workflow_reports_every_failed_or_cancelled_dependency(self):
        workflow = (HERE.parent / '.github/workflows/verify-v1286-live.yml').read_text()
        report = workflow.split('  report-failed-release:', 1)[1]
        condition = next(line for line in report.splitlines() if line.startswith('    if:'))
        jobs = ('classify-push', 'verify', 'postrelease-guard-offline',
                'postrelease-dual-site-recheck', 'maintenance-commission-readonly')
        for job in jobs:
            for status in ('failure', 'cancelled'):
                with self.subTest(job=job, status=status):
                    self.assertIn("needs." + job + ".result == '" + status + "'", condition)
        for status in ('success', 'skipped'):
            self.assertNotIn("== '" + status + "'", condition)

    def test_feature_plan_updates_resume_readonly_qa(self):
        workflow = (HERE.parent / '.github/workflows/verify-v1286-live.yml').read_text()
        trigger = workflow.split('  workflow_dispatch:', 1)[0]
        self.assertIn('branches: [main]', trigger)
        self.assertIn('      - "ops/feature-qa-plans/**"\n', trigger)
        classify = workflow.split('  classify-push:', 1)[1].split('  verify:', 1)[0]
        release_paths = classify.split("['git', 'diff', '--name-only', before, head, '--',", 1)[1].split('],', 1)[0]
        self.assertNotIn('feature-qa-plans', release_paths)
        resume = workflow.split('      - name: Resume read-only QA continuation', 1)[1].split('      # A superseding tooling-only run', 1)[0]
        self.assertIn("staging_request_changed == 'false'", resume)
        self.assertIn("signed_release_changed == 'false'", resume)
        self.assertIn('p3/staging_qa_wait.py "$STAGE_COMMIT" --resume', resume)
        postrelease = workflow.split('  postrelease-dual-site-recheck:', 1)[1].split('  report-failed-release:', 1)[0]
        self.assertIn("if: needs.classify-push.outputs.signed_release_changed == 'true'", postrelease)

    def test_status_or_run_injection_fails(self):
        bad = [
            ('badid', '1', SHA, RESULTS),
            (RUN, '1;evil', SHA, RESULTS),
            (RUN, '1', 'a' * 39, RESULTS),
            (RUN, '1', SHA, dict(RESULTS, dual_site_minute_recheck='token-value')),
        ]
        for args in bad:
            with self.subTest(args=args[:3]), self.assertRaises(module.ReportError):
                module.build_failure(*args)

    def test_idempotent_retry_uses_bot_identity(self):
        marker, body = module.build_failure(RUN, '1', SHA, RESULTS)
        calls = []
        def request(method, endpoint, token, data=None):
            calls.append((method, endpoint))
            if endpoint == '/issues/22':
                return {'comments': 183}
            if method == 'GET':
                return [{'body': '<!-- ' + marker + ' -->',
                         'user': {'login': 'github-actions[bot]'}}]
            raise AssertionError('unexpected post')
        self.assertEqual(
            module.submit_failure(RUN, '1', SHA, RESULTS, 'not-a-secret-12345',
                                  request=request),
            'ALREADY_RECORDED')
        self.assertEqual(len(calls), 2)

    def test_spoofed_public_comment_does_not_suppress_receipt(self):
        marker, _ = module.build_failure(RUN, '1', SHA, RESULTS)
        posts = []
        def request(method, endpoint, token, data=None):
            if endpoint == '/issues/22':
                return {'comments': 182}
            if method == 'GET':
                return [{'body': marker, 'user': {'login': 'spoof-account'}}]
            posts.append(data)
            return {'id': 1}
        result = module.submit_failure(RUN, '1', SHA, RESULTS,
                                       'not-a-secret-12345', request=request)
        self.assertEqual(result, 'CREATED')
        self.assertEqual(len(posts), 1)
        self.assertIn('BLOCKED', posts[0]['body'])

    def test_missing_comment_count_fails_closed(self):
        def request(method, endpoint, token, data=None):
            return {'comments': 'not-integer'}
        with self.assertRaisesRegex(module.ReportError, 'COMMENT_COUNT_UNKNOWN'):
            module.submit_failure(RUN, '1', SHA, RESULTS,
                                  'not-a-secret-12345', request=request)

    def test_other_issue_endpoint_disallowed(self):
        with self.assertRaisesRegex(module.ReportError, 'OUT_OF_SCOPE_ENDPOINT'):
            module.api_call('POST', '/issues/32/comments', 'not-a-secret-12345',
                            {'body': 'example'})

    def test_canceled_is_failure_but_skipped_is_not(self):
        r = dict(RESULTS, dual_site_minute_recheck='cancelled')
        self.assertIn('cancelled', module.build_failure(RUN, '2', SHA, r)[1])


if __name__ == '__main__':
    unittest.main()
