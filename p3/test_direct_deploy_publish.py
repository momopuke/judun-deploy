"""No production network, account credentials or real signing keys in tests."""
import base64
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile
import feature_evidence as evidence
import feature_gate_policy as policy
from unittest import TestCase, mock

import direct_deploy_publish as pub


class SignedChannelPublisherTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519",
                        "-out", str(cls.root / "private.pem")],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["openssl", "pkey", "-in", str(cls.root / "private.pem"),
                        "-pubout", "-out", str(cls.root / "public.pem")],
                       check=True, stdout=subprocess.DEVNULL)
        cls.pubkey = cls.root / "public.pem"

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_stage_mismatch_reports_only_release_identity(self):
        target = {"target_artifact_id": "new", "target_build_instance_id": "build",
                  "expected_display_version": "v1.2.193"}
        build = {"status": "ok", "manifest_status": "ok", "artifact_id": "new",
                 "build_instance_id": "build", "display_version": "v1.2.193",
                 "version": "1.2.192", "source_tree_sha256": "a" * 64,
                 "payment_mode": "test_unlock", "unrelated": "private data"}
        for version, tree, expected_version, expected_tree in (
            ("1.2.192", "a" * 64, "1.2.192", "a" * 64),
            ("private data", {"raw": "private data"}, "unknown", "unknown"),
        ):
            with self.subTest(version=version), self.assertRaises(ValueError) as caught:
                pub.check_target_build({**build, "version": version, "source_tree_sha256": tree},
                                       target, "b" * 64, "test_unlock")
            self.assertEqual(str(caught.exception),
                             "DIRECT_DEPLOY_LIVE_TARGET_BUILD_MISMATCH fields=version,source_tree_sha256 "
                             f"observed_version={expected_version} observed_tree={expected_tree}")

    def sample(self, **change):
        cms = b"\x30\x03synthetic-cms-not-a-live-release"
        data = {
            "schema": "judun-autodeploy-v1",
            "release_id": "v1.2.127-p1-evidence-20261022",
            "base_artifact_id": "JUDUN-1.2.126-5D4BA415AA32",
            "target_artifact_id": "JUDUN-1.2.127-ABCDEF987654",
            "target_build_instance_id": "1.2.127-20261022-P1-ABCDEF987654",
            "expected_display_version": "v1.2.127",
            "expected_managed_file_count": 81,
            "expected_source_tree_sha256": "a" * 64,
            "payload_path": "releases/v1.2.127-p1.cms.b64",
            "payload_sha256": sha256(cms).hexdigest(),
            "noop": False,
        } | change
        manifest = (json.dumps(data, separators=(",", ":")) + "\n").encode()
        plain = self.root / "test_manifest.json"
        signed = self.root / "test_manifest.sig"
        plain.write_bytes(manifest)
        subprocess.run(["openssl", "pkeyutl", "-sign",
                        "-inkey", str(self.root / "private.pem"), "-rawin",
                        "-in", str(plain), "-out", str(signed)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return manifest, base64.b64encode(signed.read_bytes()), base64.b64encode(cms)

    def test_staging_auth_cannot_access_admin_or_payment_routes(self):
        for path in (
            "/", "/admin", "/admin/email-test",
            "/ecpay/callback", "/payment/confirm",
            "/health/artifact?deep=false",
            "/health/artifact?deep=true&anything=1",
            "/health/build?session=x",
            "//external.invalid/health/build",
        ):
            with self.subTest(path=path), self.assertRaisesRegex(
                ValueError, "DIRECT_DEPLOY_(STAGING_AUTH_HEALTH_PATH_ONLY|SITE_OR_PATH_INVALID)"
            ):
                pub.site_get(pub.STAGING, path, token="synthetic-local-only")
        with self.assertRaisesRegex(ValueError, "STAGING_AUTH_ORIGIN_MISMATCH"):
            pub.site_get(pub.LIVE, "/health/build", token="synthetic-local-only")

    def test_staging_auth_rejects_control_characters_and_empty_tokens(self):
        for token in ("", "space not allowed", "line\nfeed", "return\rfeed",
                      "tab\tchar", "x" * 4097, 47, None):
            if token is None:
                continue  # None is public/no-token mode; normal existing live path.
            with self.subTest(token_type=type(token).__name__), self.assertRaisesRegex(
                ValueError, "STAGING_AUTH_TOKEN_MALFORMED"
            ):
                pub.site_get(pub.STAGING, "/health/build", token=token)

    def test_only_attested_staging_gets_sites_auth_header(self):
        class FakeResponse:
            status = 200
            def __init__(self, url):
                self.url = url
            def geturl(self):
                return self.url
            def read(self, n):
                return b'{"status":"ok"}'
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        requests = []
        class FakeOpener:
            def open(self, request, timeout):
                requests.append(request)
                return FakeResponse(request.full_url)

        with mock.patch.object(pub, "build_opener", return_value=FakeOpener()):
            for path in sorted(pub.STAGING_ATTESTED_PATHS):
                self.assertEqual(
                    pub.site_get(pub.STAGING, path, token="synthetic-stage-health"),
                    {"status": "ok"},
                )
        self.assertEqual(len(requests), 3)
        self.assertTrue(all(req.get_method() == "GET" for req in requests))
        self.assertTrue(all(
            req.get_header("Oai-sites-authorization") == "Bearer synthetic-stage-health"
            for req in requests
        ))

    def test_valid_independently_signed_release(self):
        manifest, sig, payload = self.sample()
        info = pub.parse_signed_manifest(manifest, sig, payload, self.pubkey)
        self.assertEqual(info["expected_display_version"], "v1.2.127")

    def test_tamper_and_key_mismatch_fail_closed(self):
        m, sig, payload = self.sample()
        for vals in ((m + b" ", sig, payload),
                     (m, sig[:-3], payload),
                     (m, sig, base64.b64encode(b"modified"))):
            with self.subTest(size=list(map(len, vals))):
                with self.assertRaises(ValueError):
                    pub.parse_signed_manifest(*vals, self.pubkey)

    def test_cannot_publish_same_or_older_version(self):
        for target in ("JUDUN-1.2.126-ABCDEF123456",
                       "JUDUN-1.2.125-ABCDEF123456"):
            m, sig, payload = self.sample(
                target_artifact_id=target, expected_display_version="v1.2.126")
            with self.assertRaises(ValueError):
                pub.parse_signed_manifest(m, sig, payload, self.pubkey)

    def test_duplicate_control_key_denied(self):
        m, sig, payload = self.sample()
        raw = m[:-2] + b',"noop":false}\n'
        with self.assertRaisesRegex(ValueError, "DIRECT_DEPLOY_DUPLICATE_CONTROL_FIELD"):
            pub.parse_signed_manifest(raw, sig, payload, self.pubkey)

    def test_live_requires_exact_base_and_81_managed_files(self):
        base = "JUDUN-1.2.126-5D4BA415AA32"
        digest = "a" * 64
        build = {"artifact_id": base, "version": "1.2.126",
                 "build_instance_id": "1.2.126-20261022-HOME-5D4BA415AA32",
                 "source_tree_sha256": digest}
        deep = {"artifact_id": base, "version": "1.2.126",
                "build_instance_id": build["build_instance_id"],
                "status": "ok", "deep_verified": True,
                "mismatch_count": 0, "files_verified": 81,
                "manifest_file_count": 81, "source_tree_sha256": digest}
        pub.check_live(build, deep, base, digest)
        for override in ({"mismatch_count": 1}, {"files_verified": 79},
                         {"source_tree_sha256": "b" * 64},
                         {"manifest_file_count": 80},
                         {"build_instance_id": "1.2.126-DRIFT"},
                         {"version": "1.2.125"}):
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    pub.check_live(build, deep | override, base, digest)

    def test_live_build_and_deep_split_brain_fails_closed(self):
        base = "JUDUN-1.2.126-5D4BA415AA32"
        digest = "a"*64
        instance = "1.2.126-20261022-HOME-5D4BA415AA32"
        build = {"artifact_id": base, "version": "1.2.126",
                 "build_instance_id": instance, "source_tree_sha256": digest}
        deep = {"artifact_id": base, "version": "1.2.126",
                "build_instance_id": instance, "source_tree_sha256": digest,
                "status": "ok", "deep_verified": True, "mismatch_count": 0,
                "files_verified": 81, "manifest_file_count": 81}
        for drift in ({"source_tree_sha256": "b"*64},
                      {"version": "1.2.125"},
                      {"build_instance_id": "unrelated-instance"}):
            with self.subTest(drift=drift):
                with self.assertRaises(ValueError):
                    pub.check_live(build | drift, deep, base, digest)
        for drift in ({"source_tree_sha256": "b"*64},
                      {"version": "1.2.125"},
                      {"build_instance_id": "unrelated-instance"}):
            with self.subTest(deep_drift=drift):
                with self.assertRaises(ValueError):
                    pub.check_live(build, deep | drift, base, digest)

    def test_publisher_opens_one_exact_release_pr_without_writing_main(self):
        m, sig, cms = self.sample()
        info = json.loads(m)
        pinned = self.pubkey.read_bytes()
        old = json.dumps({"target_artifact_id": info["base_artifact_id"]}).encode()
        branch = "release/" + info["release_id"] + "-" + sha256(m).hexdigest()[:24]
        existing = False
        existing_pr = False
        current_main = "a"*40
        candidate_sha = "e"*40
        calls = []
        def fake_http(method, endpoint, token, body=None, missing_ok=False):
            nonlocal existing, existing_pr
            calls.append((method, endpoint, body))
            if endpoint == "/git/ref/heads/main" and method == "GET":
                return {"object": {"sha": current_main}}
            if endpoint == "/git/ref/heads/" + branch and method == "GET":
                return {"object": {"sha": candidate_sha}} if existing else None
            if endpoint == "/git/refs" and method == "POST":
                self.assertEqual(body, {"ref": "refs/heads/" + branch, "sha": "e"*40})
                existing = True
                return {}
            if endpoint.startswith("/git/commits/"):
                if endpoint.endswith("e"*40):
                    return {"tree": {"sha": "d"*40}, "parents": [{"sha": "a"*40}]}
                if endpoint.endswith("f"*40):
                    return {"tree": {"sha": "d"*40}, "parents": [
                        {"sha": "e"*40}, {"sha": current_main}]}
                return {"tree": {"sha": "b"*40}}
            if endpoint.startswith("/contents/channel/stable.json"):
                return {"content": base64.b64encode(old).decode()}
            if endpoint.startswith("/contents/keys/release_signing_public.pem"):
                return {"content": base64.b64encode(pinned).decode()}
            if endpoint.startswith("/contents/releases/"):
                return None
            if endpoint == "/git/blobs":
                return {"sha": pub.git_blob_oid(base64.b64decode(body["content"]))}
            if endpoint == "/git/trees":
                return {"sha": "d"*40}
            if endpoint == "/git/commits":
                return {"sha": "e"*40}
            request = {"number": 24, "state": "open",
                       "head": {"sha": candidate_sha, "ref": branch}, "base": {"ref": "main"}}
            if endpoint.startswith("/pulls?") and method == "GET":
                return [request] if existing_pr else []
            if endpoint == "/pulls" and method == "POST":
                self.assertEqual(body["head"], branch)
                self.assertEqual(body["base"], "main")
                existing_pr = True
                return request
            raise AssertionError(endpoint)
        verify_called = []
        with mock.patch.object(pub, "github", side_effect=fake_http):
            result = pub.publish_atomic(m, sig, cms, info,
                                        self.pubkey, "test-only", lambda: verify_called.append(True))
        self.assertEqual(result, {"candidate_commit": "e"*40,
                                  "pull_request": f"https://github.com/{pub.REPO}/pull/24"})
        self.assertEqual(verify_called, [True])
        posts = [call for call in calls if call[0] == "POST" and call[1] == "/git/blobs"]
        self.assertEqual(len(posts), 3)
        self.assertEqual([x["path"] for x in next(body for meth, end, body in calls
                          if end == "/git/trees")["tree"]],
                         [info["payload_path"], "channel/stable.json.sig.b64",
                          "channel/stable.json"])
        self.assertFalse(any(method == "PATCH" for method, _, _ in calls))
        with mock.patch.object(pub, "github", side_effect=fake_http):
            self.assertEqual(pub.publish_atomic(
                m, sig, cms, info, self.pubkey, "test-only", None), result)
            current_main = "c"*40
            candidate_sha = "f"*40
            self.assertEqual(pub.publish_atomic(
                m, sig, cms, info, self.pubkey, "test-only", None),
                result | {"candidate_commit": candidate_sha})
        self.assertEqual(sum(method == "POST" and path == "/git/blobs"
                             for method, path, _ in calls), 3)
        for endpoint in ("/git/refs", "/git/commits", "/pulls"):
            self.assertEqual(sum(method == "POST" and path == endpoint
                                 for method, path, _ in calls), 1)

    def test_cli_signed_pr_opened_without_sites_owner_token_but_not_merged(self):
        m, sig, cms = self.sample()
        info = json.loads(m)
        options = ["publisher", "--publish", "--public-key", str(self.pubkey),
                   "--expected-base-artifact", info["base_artifact_id"],
                   "--expected-source-tree-sha256", info["expected_source_tree_sha256"]]
        for name, value in (("manifest", m), ("signature", sig), ("payload", cms),
                            ("candidate-acceptance", b"private synthetic receipt")):
            path = self.root / ("cli-" + name)
            path.write_bytes(value)
            options.extend(["--" + name, str(path)])
        with (
            mock.patch("sys.argv", options),
            mock.patch.dict(pub.os.environ, {"GITHUB_TOKEN": "synthetic-git"}),
            mock.patch.object(pub, "RELEASE_KEY_SHA256",
                              sha256(self.pubkey.read_bytes()).hexdigest()),
            mock.patch.object(pub, "check_candidate_receipt") as qa,
            mock.patch.object(pub, "check_live") as live_check,
            mock.patch.object(pub, "live_get", return_value={"status": "ready", "version": "1.2.126"}) as live_get,
            mock.patch.object(pub, "verify_staging_live",
                              side_effect=ValueError("Sites owner token must not be used")) as stage,
            mock.patch.object(pub, "publish_atomic",
                              side_effect=lambda *args: (args[-1](), {"pull_request": "synthetic"})[1]) as publish,
            mock.patch.object(pub, "verify_dual_site") as post_merge,
            mock.patch("builtins.print") as output,
        ):
            self.assertEqual(pub.run(), 0)
            qa.assert_called_once()
            publish.assert_called_once()
            live_check.assert_called_once()
            self.assertEqual(live_get.call_count, 3)
            stage.assert_not_called()
            post_merge.assert_not_called()
            output.assert_any_call("STAGING_PROOF_REQUIRED_BY_PROTECTED_PR_GATE", flush=True)
            self.assertEqual(output.call_args.args[0], "DIRECT_DEPLOY_RELEASE_PR_OPENED_NOT_DEPLOYED")

    def test_cli_publish_resume_is_not_live_acceptance(self):
        m, sig, cms = self.sample()
        info = json.loads(m)
        options = ["publisher", "--publish", "--public-key", str(self.pubkey),
                   "--expected-base-artifact", info["base_artifact_id"],
                   "--expected-source-tree-sha256", info["expected_source_tree_sha256"]]
        for name, value in (("manifest", m), ("signature", sig), ("payload", cms),
                            ("candidate-acceptance", b"private synthetic receipt")):
            path = self.root / ("resume-" + name)
            path.write_bytes(value)
            options.extend(["--" + name, str(path)])
        with (
            mock.patch("sys.argv", options),
            mock.patch.dict(pub.os.environ, {"GITHUB_TOKEN": "synthetic-git"}),
            mock.patch.object(pub, "RELEASE_KEY_SHA256", sha256(self.pubkey.read_bytes()).hexdigest()),
            mock.patch.object(pub, "check_candidate_receipt") as qa,
            mock.patch.object(pub, "live_get", side_effect=AssertionError("not a new publication")) as live,
            mock.patch.object(pub, "publish_atomic", return_value={
                "published_commit": "a"*40, "state": "SIGNED_CHANNEL_ALREADY_PUBLISHED_NOT_LIVE_VERIFIED"}),
            mock.patch.object(pub, "verify_dual_site_oidc") as dual,
            mock.patch("builtins.print") as output,
        ):
            self.assertEqual(pub.run(), 0)
            qa.assert_called_once()
            live.assert_not_called()
            dual.assert_not_called()
            self.assertEqual(output.call_args.args[0], "DIRECT_DEPLOY_SIGNED_CHANNEL_ALREADY_PUBLISHED_NOT_LIVE_VERIFIED")

    def test_cli_verify_published_uses_oidc_not_sites_bypass(self):
        m, sig, cms = self.sample()
        info = json.loads(m)
        options = ["publisher", "--verify-published", "--public-key", str(self.pubkey),
                   "--expected-base-artifact", info["base_artifact_id"],
                   "--expected-source-tree-sha256", info["expected_source_tree_sha256"]]
        for name, value in (("manifest", m), ("signature", sig), ("payload", cms)):
            path = self.root / ("verify-" + name)
            path.write_bytes(value)
            options.extend(["--" + name, str(path)])
        with (
            mock.patch("sys.argv", options),
            mock.patch.object(pub, "RELEASE_KEY_SHA256",
                              sha256(self.pubkey.read_bytes()).hexdigest()),
            mock.patch.object(pub, "verify_published_channel",
                              return_value="a" * 40) as verify_channel,
            mock.patch.object(pub, "verify_dual_site_oidc") as oidc,
            mock.patch.object(pub, "verify_dual_site",
                              side_effect=AssertionError("Legacy Sites path called")),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(pub.run(), 0)
            verify_channel.assert_called_once()
            oidc.assert_called_once()
            self.assertEqual(oidc.call_args.args[0]["expected_display_version"], info["expected_display_version"])

    def test_existing_payload_and_stale_channel_refused_before_git_writes(self):
        m, sig, cms = self.sample()
        info = json.loads(m)
        old = json.dumps({"target_artifact_id": "JUDUN-1.2.120-BADBADBADBAD"}).encode()
        def stale(method, endpoint, token, body=None, missing_ok=False):
            if endpoint.startswith("/git/ref/"):
                return {"object": {"sha": "a"*40}}
            if endpoint.startswith("/git/commits/"):
                return {"tree": {"sha": "b"*40}}
            if endpoint.startswith("/contents/channel/"):
                return {"content": base64.b64encode(old).decode()}
            if endpoint.startswith("/contents/keys/"):
                return {"content": base64.b64encode(self.pubkey.read_bytes()).decode()}
            raise AssertionError("unreachable")
        with mock.patch.object(pub, "github", side_effect=stale):
            with self.assertRaisesRegex(ValueError, "DIRECT_DEPLOY_CHANNEL_BASE_NOT_LIVE_BASE"):
                pub.publish_atomic(m, sig, cms, info, self.pubkey, "test-only", None)

    def test_post_publish_acceptance_requires_actual_target_and_deep_sha(self):
        m, sig, cms = self.sample()
        info = json.loads(m)
        target = info["target_artifact_id"]
        build = {"artifact_id": target, "build_instance_id": info["target_build_instance_id"],
                 "display_version": info["expected_display_version"],
                 "version": "1.2.127", "source_tree_sha256": "a"*64,
                 "status": "ok", "manifest_status": "ok", "payment_mode": "ecpay_live"}
        deep = {"artifact_id": target, "build_instance_id": info["target_build_instance_id"],
                "version": "1.2.127", "source_tree_sha256": "a"*64,
                "status": "ok", "deep_verified": True, "mismatch_count": 0,
                "files_verified": 81, "manifest_file_count": 81}
        def live_good(path):
            return ({"/health/build": build, "/health/artifact?deep=true": deep,
                     "/health/ready": {"status": "ready", "version": "1.2.127"}})[path]
        with mock.patch.object(pub, "live_get", side_effect=live_good):
            result = pub.verify_target_live(info, attempts=1, interval=0)
        self.assertEqual(result["managed_files"], 81)
        self.assertEqual(result["version"], "v1.2.127")

        for drift in ({"mismatch_count": 1}, {"manifest_file_count": 82},
                      {"manifest_file_count": 82, "files_verified": 82},
                      {"deep_verified": False}, {"deep_verified": None},
                      {"version": "1.2.126"},
                      {"source_tree_sha256": "b"*64},
                      {"artifact_id": "JUDUN-1.2.126-5D4BA415AA32"}):
            def live_bad(path):
                if path == "/health/artifact?deep=true":
                    return deep | drift
                return live_good(path)
            with self.subTest(drift=drift):
                with mock.patch.object(pub, "live_get", side_effect=live_bad):
                    with self.assertRaisesRegex(
                            ValueError, "DIRECT_DEPLOY_PUBLISHED_BUT_VPS_DEPLOYMENT_NOT_VERIFIED"):
                        pub.verify_target_live(info, attempts=1, interval=0)

    def test_live_timing_observes_existing_retry_and_all_four_checks(self):
        manifest, _, _ = self.sample()
        target = json.loads(manifest)
        build = {"artifact_id": target["target_artifact_id"],
                 "build_instance_id": target["target_build_instance_id"],
                 "version": "1.2.127", "display_version": "v1.2.127",
                 "status": "ok", "manifest_status": "ok", "payment_mode": "ecpay_live",
                 "source_tree_sha256": "a"*64}
        deep = build | {"deep_verified": True, "mismatch_count": 0,
                        "files_verified": 81, "manifest_file_count": 81}
        states = {"/health/build": build, "/health/artifact?deep=true": deep,
                  "/health/ready": {"status": "ready", "version": "1.2.127"}}
        calls, events, sleeps = [], [], []
        clock = [100.0]
        def get(path):
            calls.append(path)
            clock[0] += 0.25
            if len(calls) == 1:
                pub.deny("LIVE_HTTP_502")
            if len(calls) == 2:
                return build | {"version":"1.2.126"}
            return states[path]
        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds
        with mock.patch.object(pub.time,"monotonic",side_effect=lambda:clock[0]), mock.patch.object(pub.time,"sleep",side_effect=sleep):
            result=pub.verify_target_live(target,getter=get,attempts=3,timing=events.append)
        self.assertEqual(result["managed_files"],81)
        self.assertEqual(calls,["/health/build","/health/build","/health/build",
                                "/health/artifact?deep=true","/health/ready","/health/build"])
        self.assertEqual(sleeps,[10,10])
        self.assertEqual([e["result"] for e in events],["RETRY","RETRY","PASS"])
        self.assertEqual([e["reason"] for e in events],[
            "DIRECT_DEPLOY_LIVE_HTTP_502","DIRECT_DEPLOY_LIVE_TARGET_BUILD_MISMATCH","NONE"])
        self.assertEqual(events[-1]["phase_ms"],dict.fromkeys(
            ("build","deep","ready","build_reconfirm"),250))
        self.assertEqual(events[-1]["elapsed_ms"],21500)
        self.assertEqual(events[0]["retry_delay_ms"],10000)

    def test_live_timing_hold_is_sanitized_and_auth_failure_never_retries(self):
        manifest, _, _ = self.sample()
        target=json.loads(manifest)
        for message,expected in (("DIRECT_DEPLOY_LIVE_HTTP_403","DIRECT_DEPLOY_LIVE_HTTP_403"),
                                 ("private response body","UNCLASSIFIED")):
            events=[]
            with self.subTest(message=message), mock.patch.object(pub.time,"sleep") as sleep:
                get=mock.Mock(side_effect=ValueError(message))
                with self.assertRaisesRegex(ValueError,"PUBLISHED_BUT_VPS_DEPLOYMENT_NOT_VERIFIED"):
                    pub.verify_target_live(target,getter=get,attempts=1 if expected=="UNCLASSIFIED" else 36,timing=events.append)
                sleep.assert_not_called()
                get.assert_called_once_with("/health/build")
            self.assertEqual(events[0]["result"],"HOLD")
            self.assertEqual(events[0]["reason"],expected)
            self.assertEqual(events[0]["retry_delay_ms"],0)
            self.assertNotIn("private response body",json.dumps(events))

    def test_post_publish_build_identity_drift_or_missing_tree_cannot_pass(self):
        m, _, _ = self.sample()
        info = json.loads(m)
        build = {"artifact_id": info["target_artifact_id"],
                 "build_instance_id": info["target_build_instance_id"],
                 "display_version": "v1.2.127", "version": "1.2.127",
                 "source_tree_sha256": "a"*64,
                 "status": "ok", "manifest_status": "ok", "payment_mode": "ecpay_live"}
        deep = build | {"status": "ok", "deep_verified": True,
                        "mismatch_count": 0, "files_verified": 81,
                        "manifest_file_count": 81}
        for drift in ({"version": "1.2.126"},
                      {"source_tree_sha256": "b"*64},
                      {"source_tree_sha256": None},
                      {"source_tree_sha256": ""},
                      {"source_tree_sha256": "not-a-sha256"}):
            def live(path):
                return {"/health/build": build | drift,
                        "/health/artifact?deep=true": deep,
                        "/health/ready": {"status": "ready", "version": "1.2.127"}}[path]
            with self.subTest(drift=drift):
                with mock.patch.object(pub, "live_get", side_effect=live):
                    with self.assertRaisesRegex(
                            ValueError, "DIRECT_DEPLOY_PUBLISHED_BUT_VPS_DEPLOYMENT_NOT_VERIFIED"):
                        pub.verify_target_live(info, attempts=1, interval=0)

    def test_previous_readiness_and_wrong_payment_mode_cannot_pass(self):
        manifest, _, _ = self.sample()
        target = json.loads(manifest)
        build = {
            "artifact_id": target["target_artifact_id"],
            "build_instance_id": target["target_build_instance_id"],
            "version": "1.2.127", "display_version": "v1.2.127",
            "status": "ok", "manifest_status": "ok", "payment_mode": "test_unlock",
            "source_tree_sha256": "a" * 64,
        }
        deep = build | {"deep_verified": True, "mismatch_count": 0,
                        "files_verified": 81, "manifest_file_count": 81}
        states = {"/health/build": build, "/health/artifact?deep=true": deep,
                  "/health/ready": {"status": "ready", "version": "1.2.126"}}
        with self.assertRaisesRegex(ValueError, "LIVE_READINESS_MISMATCH"):
            pub.verify_target_live(target, getter=states.__getitem__,
                                   attempts=1, payment_mode="test_unlock")
        states["/health/ready"]["version"] = "1.2.127"
        with self.assertRaisesRegex(ValueError, "LIVE_PAYMENT_MODE_MISMATCH"):
            pub.verify_target_live(target, getter=states.__getitem__, attempts=1)
        self.assertEqual(pub.verify_target_live(target, getter=states.__getitem__,
                                               attempts=1, payment_mode="test_unlock")["managed_files"], 81)

    def test_future_signed_releases_require_both_target_pins(self):
        manifest, _, _ = self.sample()
        for field in ("expected_managed_file_count", "expected_source_tree_sha256"):
            target = json.loads(manifest)
            del target[field]
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "SIGNED_TARGET_"):
                pub.verify_target_live(target, attempts=1)

    def test_candidate_acceptance_is_bound_to_the_signed_release(self):
        manifest, _, _ = self.sample()
        target = json.loads(manifest)
        evidence = {
            "schema": "judun-candidate-acceptance-v1",
            **{key: target[key] for key in ("release_id", "base_artifact_id",
                "target_artifact_id", "target_build_instance_id", "payload_sha256")},
            "source_tree_sha256": target["expected_source_tree_sha256"],
            "managed_file_count": target["expected_managed_file_count"],
            "checks": {name: {"status": "pass", "evidence": "fixture evidence"}
                       for name in pub.CANDIDATE_CHECKS},
        }
        receipt = json.dumps(evidence).encode()
        target["candidate_acceptance_sha256"] = sha256(receipt).hexdigest()
        pub.check_candidate_receipt(target, receipt)
        with self.assertRaisesRegex(ValueError, "CANDIDATE_ACCEPTANCE_SHA_MISMATCH"):
            pub.check_candidate_receipt(target, receipt + b" ")
        for invalid, expected_error in (
            (evidence | {"target_build_instance_id": "different-instance"},
             "CANDIDATE_ACCEPTANCE_IDENTITY_MISMATCH"),
            (evidence | {"checks": {}}, "CANDIDATE_ACCEPTANCE_CHECK_MISSING"),
            (evidence | {"checks": evidence["checks"] | {
                "rollback_after_migration": {"status": "fail", "evidence": "old app cannot read DB"}
            }}, "CANDIDATE_ACCEPTANCE_CHECK_NOT_PASSED"),
        ):
            invalid_receipt = json.dumps(invalid).encode()
            with self.subTest(error=expected_error), self.assertRaisesRegex(ValueError, expected_error):
                pub.check_candidate_receipt(
                    target | {"candidate_acceptance_sha256": sha256(invalid_receipt).hexdigest()},
                    invalid_receipt,
                )

    def test_non_v189_cannot_use_unsigned_candidate_receipt(self):
        manifest, _, _ = self.sample()
        with self.assertRaisesRegex(ValueError, "SIGNED_CANDIDATE_ACCEPTANCE_REQUIRED"):
            pub.expected_candidate_receipt(json.loads(manifest), allow_v189=True)

    def test_legacy_exemption_applies_only_to_the_existing_channel(self):
        target = json.loads((Path(__file__).resolve().parents[1] / "channel/stable.json").read_bytes())
        # The fixture is the historical manifest, not the moving stable
        # channel once a newer signed release has been installed.
        if target["release_id"] != pub.V189_RELEASE["release_id"]:
            target = pub.V189_RELEASE.copy()
        self.assertEqual(pub.expected_target_integrity(target), (98, pub.V189_TREE_SHA256))
        self.assertIsNone(pub.expected_candidate_receipt(target, allow_v189=True))
        for changed_fields in (
            {"base_artifact_id": "JUDUN-1.2.187-OTHER"},
            {"target_artifact_id": "JUDUN-1.2.189-OTHER"},
            {"target_build_instance_id": "1.2.189-OTHER"},
            {"expected_managed_file_count": 95},
            {"expected_source_tree_sha256": pub.V189_TREE_SHA256},
        ):
            with self.subTest(changed_fields=changed_fields), self.assertRaisesRegex(
                    ValueError, "SIGNED_CANDIDATE_ACCEPTANCE_REQUIRED"):
                pub.expected_candidate_receipt(target | changed_fields, allow_v189=True)

    def test_post_publish_old_live_version_cannot_claim_success(self):
        m, sig, cms = self.sample()
        info = json.loads(m)
        with mock.patch.object(pub, "live_get", return_value={
                "artifact_id": info["base_artifact_id"]}):
            with self.assertRaisesRegex(
                    ValueError, "DIRECT_DEPLOY_PUBLISHED_BUT_VPS_DEPLOYMENT_NOT_VERIFIED"):
                pub.verify_target_live(info, attempts=2, interval=0)


    def test_git_blob_oid_matches_git_and_is_sensitive_to_byte_changes(self):
        data = b"judun-release-verification\n"
        expected = subprocess.run(["git", "hash-object", "--stdin"],
                                  input=data, stdout=subprocess.PIPE,
                                  check=True).stdout.decode().strip()
        self.assertEqual(pub.git_blob_oid(data), expected)
        self.assertNotEqual(pub.git_blob_oid(data + b"!"), expected)

    def test_interrupted_publication_recovery_requires_exact_signed_tree(self):
        m, signature, cms = self.sample()
        target = json.loads(m)
        expected = {
            target["payload_path"]: cms,
            "channel/stable.json.sig.b64": signature,
            "channel/stable.json": m,
        }
        observed = []
        def read_only(method, endpoint, token, body=None, missing_ok=False):
            observed.append((method, endpoint))
            self.assertEqual(method, "GET")
            if endpoint.startswith("/contents/keys/"):
                return {"content": base64.b64encode(self.pubkey.read_bytes()).decode()}
            if endpoint == "/git/ref/heads/main":
                return {"object": {"sha": "a"*40}}
            if endpoint.startswith("/contents/channel/stable.json"):
                return {"content": base64.b64encode(m).decode()}
            if endpoint == "/git/commits/" + "a"*40:
                return {"tree": {"sha": "b"*40}}
            if endpoint.startswith("/git/trees/"):
                return {"truncated": False, "tree": [
                    {"path": name, "sha": pub.git_blob_oid(raw), "type": "blob",
                     "mode": "100644"} for name, raw in expected.items()]}
            raise AssertionError("unexpected URL: " + endpoint)
        with mock.patch.object(pub, "github", side_effect=read_only):
            self.assertEqual(pub.verify_published_channel(
                m, signature, cms, target, self.pubkey), "a"*40)
        self.assertEqual(len(observed), 6)
        # Any replaced CMS bytes must prevent a false-positive recovery.
        with mock.patch.object(pub, "github", side_effect=read_only):
            with self.assertRaisesRegex(
                    ValueError, "DIRECT_DEPLOY_RECOVERY_SIGNED_BYTES_NOT_IN_SAME_COMMIT"):
                pub.verify_published_channel(
                    m, signature, base64.b64encode(b"wrong cms"), target,
                    self.pubkey)
        # The normal publish command itself recognizes an exact merged
        # channel without any Git write or old-base live check.
        check = mock.Mock(side_effect=AssertionError("old base must not be checked"))
        with mock.patch.object(pub, "github", side_effect=read_only):
            result = pub.publish_atomic(m, signature, cms, target, self.pubkey, "test-only", check)
        self.assertEqual(result, {"published_commit": "a"*40,
                                  "state": "SIGNED_CHANNEL_ALREADY_PUBLISHED_NOT_LIVE_VERIFIED"})
        check.assert_not_called()
        with mock.patch.object(pub, "github", side_effect=read_only):
            with self.assertRaisesRegex(ValueError, "DIRECT_DEPLOY_RECOVERY_SIGNED_BYTES_NOT_IN_SAME_COMMIT"):
                pub.publish_atomic(m, signature, b"wrong cms", target, self.pubkey, "test-only", check)
        check.assert_not_called()

    def test_recovery_requires_a_stable_main_ref(self):
        m, signature, cms = self.sample()
        target = json.loads(m)
        expected = {target["payload_path"]: cms, "channel/stable.json.sig.b64": signature,
                    "channel/stable.json": m}
        refs = iter(("a"*40, "c"*40))
        def changing(method, endpoint, token, body=None, missing_ok=False):
            self.assertEqual(method, "GET")
            if endpoint == "/git/ref/heads/main":
                return {"object": {"sha": next(refs)}}
            if endpoint == "/contents/keys/release_signing_public.pem?ref=" + "a"*40:
                return {"content": base64.b64encode(self.pubkey.read_bytes()).decode()}
            if endpoint == "/contents/channel/stable.json?ref=" + "a"*40:
                return {"content": base64.b64encode(m).decode()}
            if endpoint == "/git/commits/" + "a"*40:
                return {"tree": {"sha": "b"*40}}
            if endpoint == "/git/trees/" + "b"*40 + "?recursive=1":
                return {"truncated": False, "tree": [
                    {"path": name, "sha": pub.git_blob_oid(raw), "type": "blob", "mode": "100644"}
                    for name, raw in expected.items()]}
            raise AssertionError(endpoint)
        with mock.patch.object(pub, "github", side_effect=changing):
            with self.assertRaisesRegex(ValueError, "DIRECT_DEPLOY_RECOVERY_MAIN_CHANGED"):
                pub.verify_published_channel(m, signature, cms, target, self.pubkey)

    def test_interrupted_recovery_rejects_wrong_channel_without_git_writes(self):
        m, signature, cms = self.sample()
        target = json.loads(m)
        def wrong_channel(method, endpoint, token, body=None, missing_ok=False):
            self.assertEqual(method, "GET")
            if endpoint.startswith("/contents/keys/"):
                return {"content": base64.b64encode(self.pubkey.read_bytes()).decode()}
            if endpoint == "/git/ref/heads/main":
                return {"object": {"sha": "a"*40}}
            if endpoint.startswith("/contents/channel/stable.json"):
                return {"content": base64.b64encode(b"not matching").decode()}
            raise AssertionError(endpoint)
        with mock.patch.object(pub, "github", side_effect=wrong_channel):
            with self.assertRaisesRegex(ValueError,
                                       "DIRECT_DEPLOY_RECOVERY_SIGNED_CHANNEL_MISMATCH"):
                pub.verify_published_channel(m, signature, cms, target,
                                             self.pubkey)


    def signed_bundle(self, *, modify=None):
        m,_,cms=self.sample()
        info=json.loads(m)
        acceptance=json.dumps({
            "schema":"judun-candidate-acceptance-v1",
            "release_id":info["release_id"],"base_artifact_id":info["base_artifact_id"],
            "target_artifact_id":info["target_artifact_id"],"target_build_instance_id":info["target_build_instance_id"],
            "payload_sha256":info["payload_sha256"],"source_tree_sha256":info["expected_source_tree_sha256"],
            "managed_file_count":info["expected_managed_file_count"],
            "checks":{k:{"status":"pass","evidence":"fixture"} for k in pub.CANDIDATE_CHECKS}}).encode()
        m,sig,cms=self.sample(candidate_acceptance_sha256=sha256(acceptance).hexdigest())
        info=json.loads(m)
        review=json.dumps({"schema":"judun.feature-release-review.v1","status":"PASS",
            "identity":policy.target_identity(info),"native_receipt_sha256":"b"*64,
            "feature_receipt_sha256":"c"*64,"plan_sha256":"d"*64,
            "candidate_acceptance_sha256":sha256(acceptance).hexdigest(),
            "review_checks":{k:"e"*64 for k in evidence.REVIEW_CHECKS}}).encode()
        msg=self.root/"review_msg"
        msg.write_bytes(review)
        rs=base64.b64encode(subprocess.check_output(["openssl","pkeyutl","-sign","-rawin",
            "-inkey",str(self.root/"private.pem"),"-in",str(msg)]))
        files=[("channel/stable.json",m),("channel/stable.json.sig.b64",sig),
               (info["payload_path"],cms),("candidate_acceptance.json",acceptance),
               ("feature_review.json",review),("feature_review.json.sig.b64",rs)]
        path=self.root/"bundle.zip"
        with ZipFile(path,"w") as z:
            for name,data in (modify(files) if modify else files):
                z.writestr(name,data)
        return path,sha256(path.read_bytes()).hexdigest(),files,info

    def test_signed_bundle_reads_original_six_files_without_extraction(self):
        path,digest,files,info=self.signed_bundle()
        with mock.patch.object(pub,"RELEASE_KEY_SHA256",sha256(self.pubkey.read_bytes()).hexdigest()):
            m,sig,cms,parsed,review,rs=pub.read_signed_bundle(path,digest,self.pubkey)
        self.assertEqual((m,sig,cms,review,rs),tuple(files[i][1] for i in (0,1,2,4,5)))
        self.assertEqual(parsed,info)

    def test_signed_bundle_rejects_duplicate_extra_and_mutated_private_receipt(self):
        for change in (lambda f:f+[f[0]],lambda f:f[:-1]+[("../extra",b"x")],
                       lambda f:[(n,b"changed" if n=="candidate_acceptance.json" else v) for n,v in f],
                       lambda f:[(n,b"changed" if n=="feature_review.json" else v) for n,v in f]):
            with self.subTest(change=change), mock.patch.object(pub,"RELEASE_KEY_SHA256",sha256(self.pubkey.read_bytes()).hexdigest()):
                path,digest,_,_=self.signed_bundle(modify=change)
                with self.assertRaises(ValueError):
                    pub.read_signed_bundle(path,digest,self.pubkey)
        path,digest,_,_=self.signed_bundle()
        with self.assertRaisesRegex(ValueError,"SIGNED_PACKAGE_SHA_MISMATCH"):
            pub.read_signed_bundle(path,"f"*64,self.pubkey)

    def test_signed_bundle_check_cli_never_calls_network(self):
        path,digest,_,info=self.signed_bundle()
        options=["publisher","--signed-package",str(path),"--package-sha",digest,"--check-package",
                 "--public-key",str(self.pubkey),"--expected-base-artifact",info["base_artifact_id"],
                 "--expected-source-tree-sha256","a"*64]
        with mock.patch("sys.argv",options), mock.patch.object(pub,"RELEASE_KEY_SHA256",sha256(self.pubkey.read_bytes()).hexdigest()), mock.patch.object(pub,"github") as git, mock.patch.object(pub,"live_get") as live:
            self.assertEqual(pub.run(),0)
            git.assert_not_called()
            live.assert_not_called()

    def test_connector_export_round_trip_only_five_verified_git_streams(self):
        path,digest,files,info=self.signed_bundle()
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)/"handoff.txt"
            args=["publisher","--signed-package",str(path),"--package-sha",digest,
                  "--check-package","--connector-export",str(output),"--public-key",str(self.pubkey),
                  "--expected-base-artifact",info["base_artifact_id"],
                  "--expected-source-tree-sha256","a"*64]
            with mock.patch("sys.argv",args), mock.patch.object(pub,"RELEASE_KEY_SHA256",sha256(self.pubkey.read_bytes()).hexdigest()), mock.patch.object(pub,"github") as git, mock.patch.object(pub,"live_get") as live:
                self.assertEqual(pub.run(),0)
                git.assert_not_called()
                live.assert_not_called()
                original=output.read_bytes()
                self.assertEqual(pub.run(),2)  # no overwrite on repeat
                self.assertEqual(output.read_bytes(),original)
            lines=original.decode("ascii").splitlines()
            header=json.loads(lines[0])
            self.assertEqual(header["schema"],"judun-connector-export-v1")
            self.assertEqual(header["package_sha256"],digest)
            self.assertEqual(header["chunk_count"],len(lines)-1)
            review_paths=policy.paths(info)[2:]
            expected=dict(zip(review_paths,(files[4][1],files[5][1])))
            expected.update(dict(files[:3]))
            self.assertEqual({row["path"] for row in header["files"]},set(expected))
            for row in header["files"]:
                start,count=row["start"],row["count"]
                pieces=[]
                for i in range(start,start+count):
                    prefix=f"JUDUN_CHUNK_{i:05d}:"
                    self.assertTrue(lines[i+1].startswith(prefix))
                    pieces.append(lines[i+1][len(prefix):])
                    self.assertLessEqual(len(pieces[-1]),pub.CONNECTOR_EXPORT_CHUNK)
                data=base64.b64decode("".join(pieces),validate=True)
                self.assertEqual(data,expected[row["path"]])
                self.assertEqual(row["bytes"],len(data))
                self.assertEqual(row["sha256"],sha256(data).hexdigest())
                self.assertEqual(row["git_blob"],pub.git_blob_oid(data))
            self.assertNotIn("candidate_acceptance.json",original.decode("ascii"))

    def test_connector_export_refuses_oversize_and_bad_signed_package(self):
        path,digest,files,info=self.signed_bundle()
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)/"handoff.txt"
            with mock.patch.object(pub,"CONNECTOR_EXPORT_MAX_BYTES",1):
                with self.assertRaisesRegex(ValueError,"CONNECTOR_EXPORT_TOO_LARGE"):
                    pub.export_connector_package(output,digest,files[0][1],files[1][1],
                        files[2][1],info,files[4][1],files[5][1])
            self.assertFalse(output.exists())
            args=["publisher","--signed-package",str(path),"--package-sha","f"*64,
                  "--check-package","--connector-export",str(output),"--public-key",str(self.pubkey),
                  "--expected-base-artifact",info["base_artifact_id"],
                  "--expected-source-tree-sha256","a"*64]
            with mock.patch("sys.argv",args), mock.patch.object(pub,"RELEASE_KEY_SHA256",sha256(self.pubkey.read_bytes()).hexdigest()),mock.patch.object(pub,"github") as git:
                self.assertEqual(pub.run(),2)
                git.assert_not_called()
            self.assertFalse(output.exists())

    def test_signed_bundle_publish_requires_exact_registered_review_before_writes(self):
        path,digest,files,info=self.signed_bundle()
        manifest,sig,cms=map(lambda i:files[i][1],(0,1,2))
        review,rs=files[4][1],files[5][1]
        def get(method,endpoint,token,body=None,missing_ok=False):
            self.assertEqual(method,"GET")
            if endpoint=="/git/ref/heads/main": return {"object":{"sha":"a"*40}}
            if endpoint.startswith("/contents/keys/"): return {"content":base64.b64encode(self.pubkey.read_bytes()).decode()}
            if endpoint.startswith("/contents/channel/"): return {"content":base64.b64encode(manifest).decode()}
            if endpoint.startswith("/contents/ops/feature-qa-reviews/"): return None
            self.fail(endpoint)
        with mock.patch.object(pub,"github",side_effect=get),mock.patch.object(pub,"RELEASE_KEY_SHA256",sha256(self.pubkey.read_bytes()).hexdigest()):
            with self.assertRaisesRegex(ValueError,"REVIEW_REGISTRATION_REQUIRED"):
                pub.publish_atomic(manifest,sig,cms,info,self.pubkey,"fixture",None,bundle_review=(review,rs))

    def test_registered_bundle_requires_exact_pair_and_plan_binding(self):
        _,_,files,info=self.signed_bundle()
        review,rs=files[4][1],files[5][1]
        p,ps,r,rs_path=policy.paths(info)
        mapping={r:review,rs_path:rs,p:b"plan",ps:b"sig"}
        def get(method,path,token,body=None,missing_ok=False):
            self.assertEqual(method,"GET")
            name=path.removeprefix("/contents/").split("?")[0]
            data=mapping[name]
            return {"content":base64.b64encode(data).decode()}
        with mock.patch.object(pub,"github",side_effect=get),mock.patch.object(policy,"verify_plan",return_value={}):
            with self.assertRaisesRegex(ValueError,"REVIEW_PLAN_MISMATCH"):
                pub.verify_registered_bundle_review(info,review,rs,self.pubkey,"fixture","a"*40)
            mapping[r]=b"other"
            with self.assertRaisesRegex(ValueError,"REGISTERED_REVIEW_MISMATCH"):
                pub.verify_registered_bundle_review(info,review,rs,self.pubkey,"fixture","a"*40)

    def test_deferred_visual_review_registration_requires_functional_plan(self):
        _,_,files,info=self.signed_bundle()
        doc=json.loads(files[4][1])
        doc.update(schema=evidence.DEFERRED_VISUAL_SCHEMA,plan_sha256=sha256(b"plan").hexdigest(),
                   review_checks={k:"e"*64 for k in evidence.FUNCTIONAL_REVIEW_CHECKS})
        doc["review_checks"]["pdf_visual"]=evidence.DEFERRED_VISUAL
        review=json.dumps(doc).encode()
        # This method checks registration/plan binding; signed-document
        # validation is independently exercised by test_feature_gate_policy.
        rs=files[5][1]
        p,ps,r,rs_path=policy.paths(info)
        mapping={r:review,rs_path:rs,p:b"plan",ps:b"sig"}
        def get(method,path,token,body=None,missing_ok=False):
            self.assertEqual(method,"GET")
            return {"content":base64.b64encode(mapping[path.removeprefix("/contents/").split("?")[0]]).decode()}
        with mock.patch.object(pub,"github",side_effect=get), mock.patch.object(policy,"verify_plan",return_value={"model_policy":policy.FUNCTIONAL_POLICY}):
            self.assertTrue(pub.verify_registered_bundle_review(info,review,rs,self.pubkey,"fixture","a"*40))
        with mock.patch.object(pub,"github",side_effect=get), mock.patch.object(policy,"verify_plan",return_value={}):
            with self.assertRaisesRegex(ValueError,"REVIEW_PLAN_MISMATCH"):
                pub.verify_registered_bundle_review(info,review,rs,self.pubkey,"fixture","a"*40)

    def test_submit_missing_review_only_registers_pair_and_never_publishes(self):
        _,_,files,info=self.signed_bundle()
        m,sig,cms=map(lambda i:files[i][1],(0,1,2))
        pair=(files[4][1],files[5][1])
        def read(method,path,token,body=None,missing_ok=False):
            self.assertEqual(method,"GET")
            if path=="/git/ref/heads/main": return {"object":{"sha":"a"*40}}
            if path.startswith("/contents/keys/"): raw=self.pubkey.read_bytes()
            elif path.startswith("/contents/channel/"): raw=json.dumps({"target_artifact_id":info["base_artifact_id"]}).encode()
            else: self.fail(path)
            return {"content":base64.b64encode(raw).decode()}
        check=mock.Mock()
        with mock.patch.object(pub,"github",side_effect=read), mock.patch.object(pub,"verify_registered_bundle_review",return_value=False), mock.patch.object(pub,"register_bundle_review",return_value={"state":"REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL"}) as register:
            result=pub.publish_atomic(m,sig,cms,info,self.pubkey,"fixture",check,bundle_review=pair,submit_review=True)
            self.assertEqual(result["state"],"REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL")
            register.assert_called_once_with(info,*pair,self.pubkey,"fixture","a"*40)
            check.assert_not_called()

    def test_submit_review_pair_partial_or_missing_plan_cannot_register(self):
        _,_,files,info=self.signed_bundle()
        review,rs=files[4][1],files[5][1]
        p,ps,r,rs_path=policy.paths(info)
        mapping={r:review,rs_path:None,p:None,ps:None}
        def get(method,path,token,body=None,missing_ok=False):
            self.assertEqual(method,"GET")
            data=mapping[path.removeprefix("/contents/").split("?")[0]]
            return None if data is None else {"content":base64.b64encode(data).decode()}
        with mock.patch.object(pub,"github",side_effect=get):
            with self.assertRaisesRegex(ValueError,"REGISTERED_REVIEW_MISMATCH"):
                pub.verify_registered_bundle_review(info,review,rs,self.pubkey,"fixture","a"*40,allow_missing=True)
            mapping[r]=None
            with self.assertRaisesRegex(ValueError,"REVIEW_REGISTRATION_REQUIRED"):
                pub.verify_registered_bundle_review(info,review,rs,self.pubkey,"fixture","a"*40,allow_missing=True)

    def test_review_registration_reuses_exact_branch_and_pr_no_private_acceptance(self):
        _,_,files,info=self.signed_bundle()
        review,rs=files[4][1],files[5][1]
        branch="ops/feature-review-"+info["expected_source_tree_sha256"]
        existing=False
        existing_pr=False
        closed=False
        current="a"*40
        calls=[]
        def api(method,path,token,body=None,missing_ok=False):
            nonlocal existing,existing_pr
            calls.append((method,path,body))
            if path=="/git/ref/heads/main":
                return {"object":{"sha":current}}
            if path=="/git/ref/heads/"+branch:
                return {"object":{"sha":"e"*40}} if existing else None
            if path.startswith("/pulls?"):
                return [pr()] if existing_pr else []
            if path=="/git/commits/"+"a"*40:
                return {"tree":{"sha":"b"*40}}
            if path=="/git/commits/"+"e"*40:
                return {"tree":{"sha":"d"*40},"parents":[{"sha":"a"*40}]}
            if path=="/git/blobs":
                return {"sha":pub.git_blob_oid(base64.b64decode(body["content"]))}
            if path=="/git/trees":
                self.assertEqual(body,{"base_tree":"b"*40,"tree":[
                    {"path":path,"mode":"100644","type":"blob","sha":pub.git_blob_oid(data)}
                    for path,data in zip(policy.paths(info)[2:],(review,rs))]})
                return {"sha":"d"*40}
            if path=="/git/commits":
                self.assertEqual(body["parents"],["a"*40])
                return {"sha":"e"*40}
            if path=="/git/refs":
                self.assertEqual(body,{"ref":"refs/heads/"+branch,"sha":"e"*40})
                existing=True
                return {}
            if path=="/pulls":
                existing_pr=True
                return pr()
            self.fail(path)
        def pr():
            return {"number":42,"state":"closed" if closed else "open","head":{"sha":"e"*40,"ref":branch,"repo":{"full_name":pub.REPO}},"base":{"ref":"main","sha":"a"*40}}
        with mock.patch.object(pub,"github",side_effect=api), mock.patch.object(pub,"verify_selected_review_candidate") as verify:
            first=pub.register_bundle_review(info,review,rs,self.pubkey,"fixture","a"*40)
            second=pub.register_bundle_review(info,review,rs,self.pubkey,"fixture","a"*40)
            self.assertEqual(first,second)
            self.assertEqual(first["state"],"REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL")
            self.assertEqual(verify.call_count,2)
            self.assertEqual(sum(x[0]=="POST" and x[1]=="/git/blobs" for x in calls),2)
            self.assertEqual(sum(x[0]=="POST" and x[1]=="/pulls" for x in calls),1)
            self.assertFalse(any(x[0]=="PATCH" for x in calls))
            closed=True
            before=len(calls)
            with self.assertRaisesRegex(ValueError,"PRIOR_PR_HOLD"):
                pub.register_bundle_review(info,review,rs,self.pubkey,"fixture","a"*40)
            self.assertTrue(all(x[0]=="GET" for x in calls[before:]))
            closed=False
            current="c"*40
            before=len(calls)
            with self.assertRaisesRegex(ValueError,"MAIN_CHANGED"):
                pub.register_bundle_review(info,review,rs,self.pubkey,"fixture","a"*40)
            self.assertTrue(all(x[0]=="GET" for x in calls[before:]))

    def test_review_registration_requires_original_selected_signed_identity(self):
        import staging_deploy_request as stage
        _,_,_,info=self.signed_bundle()
        i=policy.target_identity(info)
        target=dict(i)
        target["file_count"]=target.pop("count")
        commit="b"*40
        raw=json.dumps({"schema":stage.SCHEMA,"target":target,"base_snapshot":"BASE-"+"a"*64,
                        "zip_sha256":"c"*64,"cms_sha256":"d"*64}).encode()
        msg=self.root/"stage-msg";msg.write_bytes(raw)
        sig=base64.b64encode(subprocess.check_output(["openssl","pkeyutl","-sign","-rawin","-inkey",str(self.root/"private.pem"),"-in",str(msg)]))
        data={"ops/staging-request.json":json.dumps({"candidate_commit":commit}).encode(),
              "staging/candidate.json":raw,"staging/candidate.json.sig.b64":sig}
        def read(method,path,token,body=None,missing_ok=False):
            self.assertEqual(method,"GET")
            name,ref=path.removeprefix("/contents/").split("?ref=")
            self.assertEqual(ref,"a"*40 if name.startswith("ops/") else commit)
            return {"content":base64.b64encode(data[name]).decode()}
        with mock.patch.object(pub,"github",side_effect=read),mock.patch.object(stage,"KEY_SHA256",sha256(self.pubkey.read_bytes()).hexdigest()):
            pub.verify_selected_review_candidate(info,self.pubkey,"fixture","a"*40)
            with self.assertRaisesRegex(ValueError,"REVIEW_STAGE_CANDIDATE_MISMATCH"):
                pub.verify_selected_review_candidate({**info,"expected_source_tree_sha256":"f"*64},self.pubkey,"fixture","a"*40)
            data["staging/candidate.json.sig.b64"]=b"invalid"
            with self.assertRaises(ValueError):
                pub.verify_selected_review_candidate(info,self.pubkey,"fixture","a"*40)

    def test_submit_cli_preserves_explicit_review_not_release_state(self):
        path,digest,_,info=self.signed_bundle()
        options=["publisher","--signed-package",str(path),"--package-sha",digest,"--submit",
                 "--public-key",str(self.pubkey),"--expected-base-artifact",info["base_artifact_id"],
                 "--expected-source-tree-sha256","a"*64]
        with mock.patch("sys.argv",options), mock.patch.dict(pub.os.environ,{"GITHUB_TOKEN":"fixture"}), mock.patch.object(pub,"RELEASE_KEY_SHA256",sha256(self.pubkey.read_bytes()).hexdigest()), mock.patch.object(pub,"publish_atomic",return_value={"state":"REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL"}) as submit, mock.patch("builtins.print") as output:
            self.assertEqual(pub.run(),0)
            self.assertTrue(submit.call_args.kwargs["submit_review"])
            self.assertEqual(output.call_args.args[0],"DIRECT_DEPLOY_REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL")

    def advance_protection_fixture(self):
        return {"id":pub.ADVANCE_RULESET,"source":pub.REPO,"target":"branch",
            "enforcement":"active","bypass_actors":[],
            "conditions":{"ref_name":{"include":["refs/heads/main"],"exclude":[]}},
            "rules":[{"type":"deletion"},{"type":"non_fast_forward"},
                {"type":"pull_request","parameters":{"allowed_merge_methods":["merge"]}},
                {"type":"required_status_checks","parameters":{"strict_required_status_checks_policy":True,
                    "do_not_enforce_on_create":False,"required_status_checks":[
                    {"context":"judun/release-gate","integration_id":pub.ADVANCE_GATE_APP}]}}]}

    def test_advance_requires_owner_and_original_no_bypass_protection(self):
        rule=self.advance_protection_fixture()
        actor={"id":pub.ADVANCE_OWNER_ID,"login":"momopuke"}
        with mock.patch.dict(pub.os.environ,{"GITHUB_ACTIONS":"","GITHUB_EVENT_PATH":""}):
            with mock.patch.object(pub,"github",side_effect=[actor,rule]):
                pub.require_advance_protection("fixture")
            for bad in ({**rule,"bypass_actors":[{}]},{**rule,"enforcement":"disabled"},
                        {**rule,"conditions":{"ref_name":{"include":["~ALL"],"exclude":[]}}}):
                with mock.patch.object(pub,"github",side_effect=[actor,bad]), self.assertRaisesRegex(ValueError,"ORIGINAL_PROTECTION"):
                    pub.require_advance_protection("fixture")
            rule["rules"][-1]["parameters"]["required_status_checks"][0]["integration_id"]=0
            with mock.patch.object(pub,"github",side_effect=[actor,rule]), self.assertRaisesRegex(ValueError,"ORIGINAL_GATE"):
                pub.require_advance_protection("fixture")
            with mock.patch.object(pub,"github",return_value={"id":0,"login":"other"}), self.assertRaisesRegex(ValueError,"OWNER_REQUIRED"):
                pub.require_advance_protection("fixture")
        with mock.patch.dict(pub.os.environ,{"GITHUB_ACTIONS":"true"}), mock.patch.object(pub,"github") as api:
            with self.assertRaisesRegex(ValueError,"ACTIONS_CONTEXT"):
                pub.require_advance_protection("fixture")
            api.assert_not_called()

    def test_advance_exact_gate_and_files_only_one_merge(self):
        head="e"*40
        base="a"*40
        branch="release/fixture"
        repo={"id":pub.ADVANCE_REPO_ID}
        request={"candidate_commit":head,"pull_request":"https://github.com/"+pub.REPO+"/pull/42"}
        pr={"number":42,"state":"open","draft":False,"user":{"id":pub.ADVANCE_OWNER_ID},
            "head":{"sha":head,"ref":branch,"repo":repo},"base":{"sha":base,"ref":"main","repo":repo},
            "changed_files":1}
        rows=[{"filename":"channel/stable.json","status":"modified","sha":"d"*40}]
        gate={"context":"judun/release-gate","state":"success","description":"Verified signed release PR",
            "target_url":"https://github.com/"+pub.REPO+"/actions/runs/123"}
        run={"id":123,"workflow_id":pub.ADVANCE_GATE_WORKFLOW,"path":".github/workflows/release-pr-gate.yml",
            "event":"pull_request_target","head_sha":head,"head_repository":repo,"repository":repo,
            "status":"completed","conclusion":"success"}
        calls=[]
        now=[0]
        def api(method,path,token,body=None):
            calls.append((method,path,body))
            if path=="/pulls/42":return pr
            if path=="/pulls/42/files?per_page=100":return rows
            if path=="/git/ref/heads/main":return {"object":{"sha":base}}
            if path=="/commits/"+head+"/status":return {"sha":head,"repository":repo,"statuses":[gate]}
            if path=="/actions/runs/123":return run
            if path=="/pulls/42/merge":
                self.assertEqual(method,"PUT")
                self.assertEqual(body,{"sha":head,"merge_method":"merge"})
                return {"merged":True,"sha":"f"*40}
            self.fail(path)
        def invoke():
            with mock.patch.object(pub,"github",side_effect=api),mock.patch.object(pub,"require_advance_protection"):
                return pub.advance_pr(request,{"channel/stable.json":("modified","d"*40)},branch,"fixture",
                    review=False,before_merge=lambda base:self.assertEqual(base,"a"*40),
                    clock=lambda:now[0],sleep=lambda sec:now.__setitem__(0,now[0]+sec))
        self.assertEqual(invoke(),"f"*40)
        self.assertEqual(sum(m=="PUT" for m,_,_ in calls),1)
        for obj,key,bad,reason in (
            (pr,"draft",True,"PR_IDENTITY"),(pr,"changed_files",2,"PR_IDENTITY"),
            (rows[0],"sha","b"*40,"EXACT_PR_FILES"),(gate,"description","Verified non-release PR","GATE_SCOPE"),
            (gate,"state","failure","GATE_FAILED"),(run,"workflow_id",0,"GATE_RUN_IDENTITY"),
            (run,"conclusion","failure","GATE_RUN_FAILED"),(gate,"state","pending","GATE_WAIT_HOLD")):
            old=obj[key];obj[key]=bad;calls.clear();now[0]=0
            try:
                with self.subTest(key=key,bad=bad),self.assertRaisesRegex(ValueError,reason):invoke()
                self.assertFalse(any(m=="PUT" for m,_,_ in calls))
            finally:obj[key]=old

    def test_advance_one_invocation_review_then_formal_and_already_published_noop(self):
        _,_,files,info=self.signed_bundle()
        m,sig,cms=map(lambda i:files[i][1],(0,1,2))
        pair=(files[4][1],files[5][1])
        review={"state":"REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL","review_commit":"b"*40,
                "pull_request":"https://github.com/"+pub.REPO+"/pull/1"}
        formal={"candidate_commit":"c"*40,"pull_request":"https://github.com/"+pub.REPO+"/pull/2"}
        submit=mock.Mock(side_effect=[review,formal])
        with mock.patch.object(pub,"require_advance_protection"),mock.patch.object(pub,"advance_pr",side_effect=["d"*40,"e"*40]) as merge:
            result=pub.advance_signed_package(submit,m,sig,cms,info,pair,self.pubkey,"fixture")
        self.assertEqual(result["state"],"SIGNED_RELEASE_PR_MERGED_NOT_LIVE_VERIFIED")
        self.assertEqual(submit.call_count,2)
        self.assertEqual(merge.call_count,2)
        self.assertTrue(merge.call_args_list[0].kwargs["review"])
        self.assertFalse(merge.call_args_list[1].kwargs["review"])
        self.assertEqual(set(merge.call_args_list[0].args[1]),set(policy.paths(info)[2:]))
        self.assertEqual(set(merge.call_args_list[1].args[1]),{info["payload_path"],"channel/stable.json","channel/stable.json.sig.b64"})
        done={"state":"SIGNED_CHANNEL_ALREADY_PUBLISHED_NOT_LIVE_VERIFIED"}
        with mock.patch.object(pub,"require_advance_protection"),mock.patch.object(pub,"advance_pr") as merge:
            self.assertEqual(pub.advance_signed_package(lambda:done,m,sig,cms,info,pair,self.pubkey,"fixture"),done)
            merge.assert_not_called()

    def test_advance_review_hold_never_submits_formal(self):
        _,_,files,info=self.signed_bundle()
        m,sig,cms=map(lambda i:files[i][1],(0,1,2))
        pair=(files[4][1],files[5][1])
        submit=mock.Mock(return_value={"state":"REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL"})
        with mock.patch.object(pub,"require_advance_protection"),mock.patch.object(pub,"advance_pr",side_effect=ValueError("DIRECT_DEPLOY_ADVANCE_GATE_FAILED_NO_RETRY")):
            with self.assertRaisesRegex(ValueError,"GATE_FAILED"):
                pub.advance_signed_package(submit,m,sig,cms,info,pair,self.pubkey,"fixture")
        submit.assert_called_once()
