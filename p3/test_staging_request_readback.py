"""Regression tests for issuing a receipt only after a stable live readback."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import staging_request_readback as readback


class StagingReadbackTest(unittest.TestCase):
    commit = "a" * 40
    live = {"version": "v1.2.189", "managed_files": 98, "payment_mode": "test_unlock"}

    qa = {"native_qa_status": "PASS", "native_qa_receipt_sha256": "a" * 64,
          "native_qa_file_count": 98}

    def observe(self, readings, *, latest=None, elapsed=65, retry_checks=0, reuse_verified=False):
        # The real client returns fresh dicts including the summary on every call.
        readings = [{"native_qa": dict(self.qa), **x} if isinstance(x, dict) else x
                    for x in readings]
        with ExitStack() as stack:
            temp = Path(stack.enter_context(TemporaryDirectory()))
            stack.enter_context(patch.dict(os.environ, RUNNER_TEMP=str(temp), GITHUB_RUN_ID="123"))
            target = {"expected_managed_file_count": 98}
            signed = stack.enter_context(patch.object(readback, "signed_target", return_value=target))
            stack.enter_context(patch.object(readback.oidc, "verify_candidate", side_effect=readings))
            stack.enter_context(patch.object(readback.agent, "request_commit", return_value=latest or self.commit))
            stack.enter_context(patch.object(readback.time, "sleep"))
            stack.enter_context(patch.object(readback.time, "monotonic", side_effect=[0] + [0] * retry_checks + [0, elapsed]))
            path = temp / "judun-staging-readback.json"
            try:
                if reuse_verified:
                    readback._attest_verified_target(self.commit, target)
                    signed.assert_not_called()
                else:
                    readback.attest(self.commit)
                    signed.assert_called_once_with(self.commit)
            except (ValueError, OSError):
                self.assertFalse(path.exists())
                raise
            return json.loads(path.read_text())

    def test_preview_marker_requires_current_pointer(self):
        with patch('builtins.print') as log:
            self.observe([self.live, self.live])
            entries = [c.args for c in log.call_args_list if c.args and c.args[0] == 'STAGE_PREVIEW_READY_NOT_RELEASE_APPROVAL']
            self.assertEqual(len(entries), 1)
            self.assertEqual(json.loads(entries[0][1]), {'candidate_commit': self.commit, **self.live})
        with patch('builtins.print') as log, self.assertRaisesRegex(ValueError, 'superseded'):
            self.observe([self.live, self.live], latest='b' * 40)
        self.assertFalse(any(c.args and c.args[0] == 'STAGE_PREVIEW_READY_NOT_RELEASE_APPROVAL' for c in log.call_args_list))

    def test_stable_two_pass_receipt(self):
        result = self.observe([self.live, self.live])
        self.assertEqual(result["candidate_commit"], self.commit)
        self.assertEqual(result["first"], result["second"])
        self.assertEqual(result["observed_seconds"], 65)
        self.assertEqual(result["result"], "PASS")
        self.assertEqual(result["native_qa"], self.qa)
        self.assertEqual(result["native_qa_first"], self.qa)
        self.assertEqual(result["native_qa_second"], self.qa)

    def test_reused_verified_target_preserves_two_pass_and_pointer_guard(self):
        result = self.observe([self.live, self.live], reuse_verified=True)
        self.assertEqual(result['observed_seconds'], 65)
        self.assertEqual(result['native_qa'], self.qa)
        with self.assertRaisesRegex(ValueError, 'superseded'):
            self.observe([self.live, self.live], latest='b'*40, reuse_verified=True)
        with self.assertRaisesRegex(ValueError, 'interval'):
            self.observe([self.live, self.live], elapsed=59, reuse_verified=True)

    def test_changed_native_qa_is_pending_not_health_failure(self):
        other = {**self.qa, "native_qa_receipt_sha256": "b" * 64}
        result = self.observe([self.live, {**self.live, "native_qa": other}])
        self.assertEqual(result["result"], "PASS")
        self.assertEqual(result["native_qa"]["native_qa_status"], "PENDING")
        self.assertEqual(result["native_qa_first"], self.qa)
        self.assertEqual(result["native_qa_second"], other)

    def test_no_receipt_for_drift_or_short_interval(self):
        for readings, elapsed in (([self.live, {}], 65), ([self.live, self.live], 59)):
            with self.subTest(elapsed=elapsed), self.assertRaisesRegex(ValueError, "interval"):
                self.observe(readings, elapsed=elapsed)

    def test_superseded_request_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "superseded"):
            self.observe([self.live, self.live], latest="b" * 40)

    def test_failed_second_read_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "verification failed"):
            self.observe([self.live, ValueError("verification failed")])

    def test_gateway_denial_requires_two_subsequent_verified_readings(self):
        url = readback.oidc.GATEWAY + readback.oidc.PREFIX + "/health/build"
        denied = readback.HTTPError(url, 403, "Forbidden", {}, None)
        result = self.observe([denied, self.live, self.live], retry_checks=1)
        self.assertEqual(result["result"], "PASS")
        with self.assertRaises(readback.HTTPError):
            self.observe([denied, denied, denied], retry_checks=2)

    def test_token_issuer_denial_fails_immediately(self):
        denied = readback.HTTPError("https://pipelines.actions.githubusercontent.com/", 403,
                                    "Forbidden", {}, None)
        with self.assertRaises(readback.HTTPError):
            self.observe([denied])

    def test_invalid_oidc_bootstrap_fails_immediately(self):
        with self.assertRaises(readback.oidc.Denied):
            self.observe([readback.oidc.Denied("OIDC_RUNNER_BOOTSTRAP_MISSING")])

    def test_feature_summary_is_independent_of_health_pass(self):
        r = self.observe([self.live, self.live])
        self.assertEqual(r["feature_qa"]["feature_qa_status"], "PENDING")
        self.assertEqual(r["feature_qa_builds"], [])

    def test_feature_double_readback_and_stale_hash(self):
        target = {"target_artifact_id": "JUDUN-1.2.195-FIXTURE",
                  "target_build_instance_id": "1.2.195-FIXTURE",
                  "expected_display_version": "v1.2.195",
                  "expected_source_tree_sha256": "b"*64,
                  "expected_managed_file_count": 98}
        b = {"status": "ok", "manifest_status": "ok", "payment_mode": "test_unlock",
             "version": "1.2.195", "artifact_id": target["target_artifact_id"],
             "build_instance_id": target["target_build_instance_id"],
             "source_tree_sha256": "b"*64, **self.qa,
             "feature_qa_status": "EVIDENCE_READY_NOT_RELEASE_APPROVAL",
             "feature_receipt_sha256": "c"*64, "feature_plan_sha256": "d"*64}
        a, observed = readback.feature_readback(target, [b,b], [b,b], self.qa)
        self.assertEqual(a["feature_receipt_sha256"], "c"*64)
        self.assertEqual(len(observed), 2)
        bad = {**b, "feature_receipt_sha256": "e"*64}
        a, observed = readback.feature_readback(target, [b,b], [b,bad], self.qa)
        self.assertEqual(a["feature_qa_status"], "PENDING")
        self.assertEqual(observed, [])

    def test_malformed_commit_rejected_before_network(self):
        with patch.object(readback, "signed_target") as fetch, self.assertRaises(ValueError):
            readback.attest("main")
        fetch.assert_not_called()


    def test_published_exact_target_reuses_prior_qa_but_never_claims_new_health(self):
        signed = dict(target_artifact_id="fixture", target_build_instance_id="build",
                      expected_display_version="v1.2.204", expected_source_tree_sha256="a"*64,
                      expected_managed_file_count=98)
        with (patch.object(readback, "signed_target", return_value=signed) as target,
              patch.object(readback.agent, "request_commit", return_value=self.commit),
              patch.object(readback.oidc, "verify_candidate") as live):
            self.assertFalse(readback.requires_readback(self.commit, "false", signed))
            target.assert_called_once_with(self.commit)
            live.assert_not_called()

    def test_unpublished_or_changed_pointer_keeps_original_readback(self):
        signed = dict(target_artifact_id="fixture", target_build_instance_id="build",
                      expected_display_version="v1.2.204", expected_source_tree_sha256="a"*64,
                      expected_managed_file_count=98)
        with patch.object(readback, "signed_target", return_value=signed) as target:
            self.assertTrue(readback.requires_readback(self.commit, "true", signed))
            target.assert_not_called()
            for key, value in signed.items():
                with self.subTest(key=key):
                    self.assertTrue(readback.requires_readback(
                        self.commit, "false", {**signed, key: "different"}))
                    self.assertTrue(readback.requires_readback(
                        self.commit, "false", {k:v for k,v in signed.items() if k != key}))

    def test_published_reuse_rejects_bad_signature_supersession_and_scope(self):
        signed = dict(target_artifact_id="fixture", target_build_instance_id="build",
                      expected_display_version="v1.2.204", expected_source_tree_sha256="a"*64,
                      expected_managed_file_count=98)
        with (patch.object(readback, "signed_target", return_value=signed) as target,
              patch.object(readback.agent, "request_commit", return_value="b"*40)):
            with self.assertRaisesRegex(ValueError, "superseded"):
                readback.requires_readback(self.commit, "false", signed)
            with self.assertRaisesRegex(ValueError, "scope"):
                readback.requires_readback(self.commit, "unknown", signed)
            with self.assertRaisesRegex(ValueError, "commit"):
                readback.requires_readback("main", "false", signed)
            target.side_effect = ValueError("signature invalid")
            with self.assertRaisesRegex(ValueError, "signature invalid"):
                readback.requires_readback(self.commit, "false", signed)

    def test_compare_verified_identity_never_accepts_partial_or_bool_count(self):
        signed = dict(target_artifact_id="fixture",target_build_instance_id="build",
                      expected_display_version="v1.2.204",expected_source_tree_sha256="a"*64,
                      expected_managed_file_count=1)
        self.assertTrue(readback.same_signed_identity(signed,dict(signed)))
        self.assertFalse(readback.same_signed_identity(signed,{**signed,"expected_managed_file_count":True}))
        self.assertFalse(readback.same_signed_identity({},{}))
        for key in signed:
            self.assertFalse(readback.same_signed_identity(signed,{k:v for k,v in signed.items() if k!=key}))
