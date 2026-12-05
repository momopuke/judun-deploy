"""Exercise the trusted PR gate against real disposable Git objects."""

import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from unittest import TestCase, mock
from urllib.error import HTTPError

import release_pr_gate as gate


class ReleasePullRequestGateTests(TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.directory = Path(sandbox.name)
        self.repo = self.directory / "repo"
        self.repo.mkdir()
        old_cwd = Path.cwd()
        self.addCleanup(os.chdir, old_cwd)
        os.chdir(self.repo)
        gate.git("init", "-q", "-b", "main")
        gate.git("config", "user.email", "gate@example.invalid")
        gate.git("config", "user.name", "Disposable gate test")
        self.key = self.directory / "signing.pem"
        self.public = self.directory / "public.pem"
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "ED25519", "-out", self.key], check=True,
        )
        subprocess.run(
            ["openssl", "pkey", "-in", self.key, "-pubout", "-out", self.public], check=True,
        )
        public = self.public.read_bytes()
        pin = mock.patch.object(gate.release, "RELEASE_KEY_SHA256", hashlib.sha256(public).hexdigest())
        pin.start()
        self.addCleanup(pin.stop)
        stage_pin = mock.patch.object(gate.stage, "KEY_SHA256", hashlib.sha256(public).hexdigest())
        stage_pin.start()
        self.addCleanup(stage_pin.stop)
        self.write(gate.KEY, public)
        self.write(gate.STAGE_REQUEST, b'{"candidate_commit":null}\n')
        self.base_metadata = self.release(190)
        self.base = self.commit("Existing signed release")

    def write(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def commit(self, message):
        gate.git("add", "--all")
        gate.git("commit", "-qm", message)
        return gate.git("rev-parse", "HEAD").decode().strip()

    def release(self, version, **fields):
        cms = f"nonproduction synthetic content {version}".encode()
        metadata = {
            "schema": "judun-autodeploy-v1", "release_id": f"v1.2.{version}-test-fixture",
            "base_artifact_id": f"JUDUN-1.2.{version - 1}-TESTFIXTURE",
            "target_artifact_id": f"JUDUN-1.2.{version}-TESTFIXTURE",
            "target_build_instance_id": f"1.2.{version}-TESTFIXTURE",
            "expected_display_version": f"v1.2.{version}",
            "expected_managed_file_count": 98, "expected_source_tree_sha256": "a" * 64,
            "candidate_acceptance_sha256": "b" * 64,
            "payload_path": f"releases/v1.2.{version}-test.cms.b64",
            "payload_sha256": hashlib.sha256(cms).hexdigest(), "noop": False,
        } | fields
        self.write(gate.MANIFEST, (json.dumps(metadata) + "\n").encode())
        signature = subprocess.check_output([
            "openssl", "pkeyutl", "-sign", "-inkey", self.key, "-rawin", "-in", gate.MANIFEST,
        ])
        self.write(gate.SIGNATURE, base64.b64encode(signature))
        self.write(metadata["payload_path"], base64.b64encode(cms))
        return metadata

    def verify(self, head, *, base=None, same_repository=True):
        return gate.classify_and_verify(base or self.base, head, same_repository, check_live=False)

    def stage_selection(self, *, bad_cms=False, bad_plan=False, missing_signature=False,
                        wrong_plan_identity=False, extra=False, plan_registered=False):
        tree = "f" * 64
        identity = {"version":"1.2.204", "artifact_id":"JUDUN-1.2.204-FIXTURE",
                    "build_instance_id":"1.2.204-FIXTURE", "source_tree_sha256":tree,
                    "file_count":98}
        cms = b"encrypted synthetic fixture"
        manifest = {"schema":gate.stage.SCHEMA, "base_snapshot":"BASE-"+"b"*64,
                    "target":identity, "cms_sha256":hashlib.sha256(cms).hexdigest(),
                    "zip_sha256":"c"*64}
        def sign(path, data):
            self.write(path, data)
            signature = subprocess.check_output(["openssl","pkeyutl","-sign","-inkey",self.key,
                                                "-rawin","-in",path])
            self.write(path+".sig.b64", base64.b64encode(signature))
        gate.git("checkout","-qb","stage-candidate",self.base)
        sign("staging/candidate.json",json.dumps(manifest).encode())
        self.write("staging/candidate.cms",b"corrupt" if bad_cms else cms)
        candidate = self.commit("Immutable candidate")
        gate.git("checkout","main")
        plan_path = "ops/feature-qa-plans/"+tree+".json"
        plan_identity = {**identity}
        plan_identity["count"] = plan_identity.pop("file_count")
        if wrong_plan_identity:
            plan_identity["source_tree_sha256"] = "e"*64
        plan = {"schema":"judun.feature-qa-plan.v2","identity":plan_identity,
                "checks":["vendor_markup","native_model_trace","preview_110"],
                "target_model":"gemini-fixture","max_preview_seconds":110,
                "model_policy":"functional_core_with_signed_routes",
                "allowed_core_models":["gemini-fixture"]}
        sign(plan_path,json.dumps(plan).encode())
        if bad_plan:
            (self.repo / plan_path).write_bytes((self.repo / plan_path).read_bytes()+b" ")
        if missing_signature:
            (self.repo / (plan_path+".sig.b64")).unlink()
        if plan_registered:
            self.base = self.commit("Existing registered plan")
        self.write(gate.STAGE_REQUEST, json.dumps({"candidate_commit":candidate}).encode())
        if extra:
            self.write("README.md",b"unrelated")
        return self.commit("Stage selection")

    def test_atomic_stage_plan_pointer_uses_same_pinned_contract_without_business_qa(self):
        head = self.stage_selection()
        with mock.patch.object(gate.oidc,"verify_candidate") as qa:
            self.assertEqual(self.verify(head),"staging selection PR")
            qa.assert_not_called()
        with self.assertRaisesRegex(ValueError,"STAGING_FORK_FORBIDDEN"):
            self.verify(head,same_repository=False)

    def test_pointer_only_recovery_reuses_registered_plan(self):
        head = self.stage_selection(plan_registered=True)
        self.assertEqual(self.verify(head),"staging selection PR")

    def test_atomic_stage_selection_rejects_corrupt_cms(self):
        with self.assertRaisesRegex(ValueError,"STAGING_CMS_SHA"):
            self.verify(self.stage_selection(bad_cms=True))

    def test_atomic_stage_selection_rejects_wrong_signed_identity(self):
        with self.assertRaisesRegex(ValueError,"FEATURE_PLAN_IDENTITY"):
            self.verify(self.stage_selection(wrong_plan_identity=True))

    def test_atomic_stage_selection_rejects_tampered_plan(self):
        with self.assertRaisesRegex(ValueError,"SIGNATURE_INVALID"):
            self.verify(self.stage_selection(bad_plan=True))

    def test_atomic_stage_selection_rejects_partial_plan(self):
        with self.assertRaisesRegex(ValueError,"STAGING_FILE_SET"):
            self.verify(self.stage_selection(missing_signature=True))

    def test_atomic_stage_selection_rejects_mixed_changes(self):
        with self.assertRaisesRegex(ValueError,"STAGING_FILE_SET"):
            self.verify(self.stage_selection(extra=True))

    def test_signed_release_survives_unrelated_main_changes(self):
        gate.git("checkout", "-qb", "candidate", self.base)
        self.release(191)
        head = self.commit("Candidate")
        gate.git("checkout", "-q", "main")
        self.write("README.md", b"Unrelated documentation")
        newer_base = self.commit("Docs")
        self.assertEqual(self.verify(head, base=newer_base), "signed release PR")

    def test_unrelated_fork_pr_only_passes_non_release_scope(self):
        self.write("README.md", b"Unrelated documentation")
        self.assertEqual(self.verify(self.commit("Docs"), same_repository=False), "non-release PR")

    def test_valid_release_pr_from_fork_rejects(self):
        self.release(191)
        with self.assertRaisesRegex(ValueError, "PR_RELEASE_FORK_FORBIDDEN"):
            self.verify(self.commit("Candidate"), same_repository=False)

    def test_release_cannot_mix_other_changes_or_edit_key_alone(self):
        self.release(191)
        self.write(".github/workflows/foreign.yml", b"Not part of a release")
        with self.assertRaisesRegex(ValueError, "PR_RELEASE_FILE_SET"):
            self.verify(self.commit("Mixed"))
        gate.git("reset", "--hard", self.base)
        self.write(gate.KEY, b"changed")
        with self.assertRaisesRegex(ValueError, "PR_RELEASE_FILE_SET"):
            self.verify(self.commit("Key change"))

    def test_missing_signature_or_tampered_payload_rejects(self):
        metadata = self.release(191)
        self.write(gate.SIGNATURE, (self.directory / "repo" / gate.SIGNATURE).read_bytes()[:-4])
        self.write(metadata["payload_path"], base64.b64encode(b"changed"))
        with self.assertRaisesRegex(ValueError, "CMS_PAYLOAD_SHA"):
            self.verify(self.commit("Tampered"))
        gate.git("reset", "--hard", self.base)
        self.release(191)
        gate.git("checkout", self.base, "--", gate.SIGNATURE)
        with self.assertRaisesRegex(ValueError, "PR_RELEASE_FILE_SET"):
            self.verify(self.commit("Missing signature change"))

    def test_wrong_signer_and_bad_qa_hash_reject(self):
        self.release(191, candidate_acceptance_sha256="bad")
        with self.assertRaisesRegex(ValueError, "SIGNED_CANDIDATE_ACCEPTANCE_REQUIRED"):
            self.verify(self.commit("Unattested"))
        gate.git("reset", "--hard", self.base)
        subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", self.key], check=True)
        self.release(191)
        with self.assertRaisesRegex(ValueError, "ED25519_SIGNATURE_INVALID"):
            self.verify(self.commit("Wrong signer"))

    def test_concurrent_release_base_rejects(self):
        gate.git("checkout", "-qb", "candidate", self.base)
        self.release(192, base_artifact_id=self.base_metadata["target_artifact_id"])
        head = self.commit("Candidate")
        gate.git("checkout", "-q", "main")
        self.release(191)
        with self.assertRaisesRegex(ValueError, "PR_RELEASE_STALE_SIGNED_BASE"):
            self.verify(head, base=self.commit("Competing release"))

    def test_prod_identity_verified_before_release_gate_passes(self):
        self.release(191)
        head = self.commit("Candidate")
        with mock.patch.object(gate.release, "verify_target_live",
                               side_effect=ValueError("Synthetic unavailable live base")) as live:
            with self.assertRaisesRegex(ValueError, "unavailable live base"):
                gate.classify_and_verify(self.base, head, True)
        live.assert_called_once_with(self.base_metadata, attempts=1)

    def test_signed_pr_without_verified_oidc_staging_fails_before_merge(self):
        self.release(191)
        head = self.commit("Signed candidate needing authenticated stage")
        with mock.patch.object(
            gate.oidc, "verify_candidate",
            side_effect=ValueError("JUDUN_STAGE_OIDC_UNVERIFIED"),
        ):
            with self.assertRaisesRegex(ValueError, "OIDC_UNVERIFIED"):
                gate.classify_and_verify(self.base, head, True,
                                         check_live=False, check_stage=True)

    def test_transient_oidc_health_retries_only_once_before_real_validation(self):
        self.release(191)
        head = self.commit("Candidate")
        url = gate.oidc.GATEWAY + gate.oidc.PREFIX + "/health/build"
        response = {"native_qa": {"native_qa_status": "PASS",
                    "native_qa_receipt_sha256": "a"*64, "native_qa_file_count": 98}}
        with (mock.patch.object(gate.oidc, "verify_candidate", side_effect=[
                HTTPError(url, 503, "fixture", {}, None), response]) as stage,
              mock.patch.object(gate, "retry_sleep") as sleep, mock.patch("builtins.print") as log):
            self.assertEqual(gate.classify_and_verify(self.base, head, True,
                             check_live=False, check_stage=True), "signed release PR")
            self.assertEqual(stage.call_count, 2)
            self.assertEqual(stage.call_args_list[0], stage.call_args_list[1])
            sleep.assert_called_once_with(2)
            log.assert_any_call("PR_STAGE_HTTP_FAILURE", "STAGING_HEALTH", 503, "attempt", 1, flush=True)

    def test_oidc_http_failure_diagnostics_and_retry_bounds(self):
        candidate = self.base_metadata
        gateway = gate.oidc.GATEWAY + gate.oidc.PREFIX + "/health/build"
        issuer = "https://pipelines.actions.githubusercontent.com/id?secret=NOT_LOGGED"
        cases = ((gateway, 403, {}, 1, "STAGING_HEALTH"),
                 (gateway, 429, {"Retry-After":"30"}, 1, "STAGING_HEALTH"),
                 (gateway, 503, {}, 2, "STAGING_HEALTH"),
                 (issuer, 502, {}, 2, "OIDC_TOKEN_MINT"),
                 ("https://example.invalid/?secret=NOT_LOGGED", 503, {}, 1, "UNKNOWN"))
        for url, code, headers, calls, phase in cases:
            with (self.subTest(code=code, phase=phase),
                mock.patch.object(gate.oidc, "verify_candidate",
                    side_effect=lambda *a, **kw: (_ for _ in ()).throw(HTTPError(url, code, "fixture", headers, None))) as stage,
                mock.patch.object(gate, "retry_sleep") as sleep, mock.patch("builtins.print") as log
            ):
                with self.assertRaises(HTTPError):
                    gate.verify_stage_with_bounded_retry(candidate)
                self.assertEqual(stage.call_count, calls)
                self.assertEqual(sleep.call_count, calls-1)
                log.assert_any_call("PR_STAGE_HTTP_FAILURE", phase, code, "attempt", 1, flush=True)
                self.assertNotIn("NOT_LOGGED", str(log.call_args_list))

    def test_signed_pr_rejects_wrong_oidc_staging_candidate(self):
        self.release(191)
        head = self.commit("Signed candidate must be on stage")
        with mock.patch.object(
            gate.oidc, "verify_candidate",
            side_effect=ValueError("DIRECT_DEPLOY_LIVE_TARGET_BUILD_MISMATCH"),
        ) as stage:
            with self.assertRaisesRegex(ValueError, "BUILD_MISMATCH"):
                gate.classify_and_verify(self.base, head, True,
                                         check_live=False, check_stage=True)
        stage.assert_called_once()
        self.assertEqual(stage.call_args.args[0]["expected_display_version"], "v1.2.191")

    def test_signed_pr_passes_only_after_oidc_staging_health_and_native_qa(self):
        self.release(191)
        head = self.commit("Real candidate preflight fixture")
        proof = {"native_qa_status": "PASS", "native_qa_receipt_sha256": "a" * 64,
                 "native_qa_file_count": 98}
        with mock.patch.object(gate.oidc, "verify_candidate",
                               return_value={"native_qa": proof}) as stage:
            self.assertEqual(gate.classify_and_verify(
                self.base, head, True, check_live=False, check_stage=True,
            ), "signed release PR")
        self.assertEqual(stage.call_args.args[0]["expected_display_version"], "v1.2.191")
        self.assertEqual(stage.call_args.kwargs, {"include_native_qa": True})

    def test_signed_pr_blocks_pending_missing_and_malformed_native_qa(self):
        self.release(191)
        head = self.commit("Candidate without valid native QA")
        valid = {"native_qa_status": "PASS", "native_qa_receipt_sha256": "a" * 64,
                 "native_qa_file_count": 98}
        for response in ({}, {"native_qa": {}},
                         {"native_qa": gate.oidc.native_qa_summary({}, 98)},
                         {"native_qa": {**valid, "native_qa_file_count": 97}},
                         {"native_qa": {**valid, "native_qa_receipt_sha256": "bad"}},
                         {"native_qa": {**valid, "native_qa_status": "FAIL"}}):
            with self.subTest(response=response):
                with mock.patch.object(gate.oidc, "verify_candidate", return_value=response):
                    with self.assertRaisesRegex(ValueError, "PR_NATIVE_QA_REQUIRED|JUDUN_STAGE_OIDC_UNVERIFIED"):
                        gate.classify_and_verify(self.base, head, True,
                                                 check_live=False, check_stage=True)

    def test_v195_real_pr_missing_feature_review_is_rejected(self):
        self.release(195, base_artifact_id=self.base_metadata["target_artifact_id"])
        head = self.commit("Feature candidate lacking independent evidence")
        proof = {"native_qa_status": "PASS", "native_qa_receipt_sha256": "a" * 64,
                 "native_qa_file_count": 98}
        with mock.patch.object(gate.oidc, "verify_candidate",
                               return_value={"native_qa": proof}) as stage:
            with self.assertRaises(ValueError):
                gate.classify_and_verify(self.base, head, True,
                                         check_live=False, check_stage=True)
        self.assertEqual(stage.call_args.kwargs,
                         {"include_native_qa": True, "include_feature_qa": True})

    def test_nonrelease_pr_not_blocked_by_missing_oidc_gateway(self):
        self.write("README.md", b"Docs-only change requires no staging network")
        head = self.commit("Docs")
        with mock.patch.object(gate.oidc, "verify_candidate") as stage:
            self.assertEqual(gate.classify_and_verify(
                self.base, head, True, check_live=False, check_stage=True,
            ), "non-release PR")
        stage.assert_not_called()

    def test_partial_trusted_checkout_keeps_full_graph_and_signed_object_checks(self):
        workflow = (Path(__file__).resolve().parent.parent / '.github/workflows/release-pr-gate.yml').read_text()
        self.assertIn('fetch-depth: 0\n', workflow)
        self.assertIn('sparse-checkout: p3\n', workflow)
        self.assertIn('persist-credentials: false\n', workflow)
        self.write('p3/trusted.py', b'trusted base')
        fork = self.commit('Trusted base')
        gate.git('checkout', '-qb', 'candidate', fork)
        metadata = self.release(191)
        head = self.commit('Signed candidate')
        gate.git('update-ref', 'refs/pull/24/head', head)
        gate.git('checkout', 'main')
        self.write('README.md', b'Concurrent unrelated main change')
        base = self.commit('Docs')
        # Local disposable remote only: exercise the same Git partial-clone transport.
        gate.git('config', 'uploadpack.allowFilter', 'true')
        gate.git('config', 'uploadpack.allowAnySHA1InWant', 'true')
        clone = self.directory / 'trusted'
        clone.mkdir()
        os.chdir(clone)
        gate.git('init', '-q')
        gate.git('remote', 'add', 'origin', self.repo.as_uri())
        gate.git('fetch', '--filter=blob:none', '--no-tags', 'origin',
                 '+refs/heads/main:refs/remotes/origin/main')
        gate.git('sparse-checkout', 'set', 'p3')
        gate.git('checkout', '--detach', base)
        self.assertEqual(gate.git('rev-parse', '--is-shallow-repository').strip(), b'false')
        self.assertEqual(gate.git('config', '--get', 'remote.origin.partialclonefilter').strip(), b'blob:none')
        self.assertEqual((clone / 'p3/trusted.py').read_bytes(), b'trusted base')
        for path in ('channel', 'keys', 'releases'):
            self.assertFalse((clone / path).exists())
        event = self.directory / 'partial-event.json'

        def verify_event(commit):
            event.write_text(json.dumps({'pull_request': {
                'number': 24,
                'head': {'sha': commit, 'repo': {'full_name': gate.release.REPO}},
                'base': {'ref': 'main'},
            }}))
            proof = {'native_qa_status': 'PASS', 'native_qa_receipt_sha256': 'a' * 64,
                     'native_qa_file_count': 98}
            with (
                mock.patch.dict(os.environ, {'GITHUB_EVENT_PATH': str(event),
                                            'GITHUB_REPOSITORY': gate.release.REPO,
                                            'GITHUB_RUN_ID': '1234',
                                            'GITHUB_TOKEN': 'synthetic-workflow-token'}),
                mock.patch.object(gate.release, 'github') as status,
                mock.patch.object(gate.release, 'verify_target_live'),
                mock.patch.object(gate.oidc, 'verify_candidate', return_value={'native_qa': proof}) as stage,
                mock.patch('builtins.print'),
            ):
                result = gate.run()
            states = [call.args[3]['state'] for call in status.call_args_list]
            self.assertTrue(all(call.args[1] == '/statuses/' + commit for call in status.call_args_list))
            self.assertEqual(gate.git('rev-parse', 'HEAD').decode().strip(), base)
            for path in ('channel', 'keys', 'releases'):
                self.assertFalse((clone / path).exists())
            return result, states, stage.call_count

        self.assertEqual(verify_event(head), (0, ['pending', 'success'], 1))
        self.assertEqual(gate.git('merge-base', base, head).decode().strip(), fork)
        os.chdir(self.repo)
        gate.git('checkout', 'candidate')
        self.write(metadata['payload_path'], base64.b64encode(b'tampered payload'))
        bad = self.commit('Tampered candidate')
        gate.git('update-ref', 'refs/pull/24/head', bad)
        os.chdir(clone)
        self.assertEqual(verify_event(bad), (1, ['pending', 'failure'], 0))

    def test_workflow_reports_on_event_head_and_rejects_newer_push(self):
        gate.git("checkout", "-qb", "candidate", self.base)
        self.write("README.md", b"Unrelated documentation")
        head = self.commit("Docs")
        gate.git("update-ref", "refs/pull/24/head", head)
        gate.git("remote", "add", "origin", self.repo)
        event = self.directory / "event.json"
        event.write_text(json.dumps({"pull_request": {
            "number": 24,
            "head": {"sha": head, "repo": {"full_name": "synthetic/fork"}},
            "base": {"ref": "main"},
        }}))
        with (
            mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": str(event),
                                        "GITHUB_REPOSITORY": gate.release.REPO,
                                        "GITHUB_RUN_ID": "1234",
                                        "GITHUB_TOKEN": "synthetic-workflow-token"}),
            mock.patch.object(gate.release, "github") as status,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(gate.run(), 0)
            gate.git("update-ref", "refs/pull/24/head", self.base)
            self.assertEqual(gate.run(), 1)
        self.assertEqual([call.args[:2] for call in status.call_args_list],
                         [("POST", "/statuses/" + head)] * 4)
        self.assertEqual([call.args[3]["state"] for call in status.call_args_list],
                         ["pending", "success", "pending", "failure"])
        self.assertTrue(all(call.args[3]["context"] == gate.CONTEXT
                            for call in status.call_args_list))
