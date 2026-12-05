"""Exercise Git object transfer without a production repository or credentials."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import staging_candidate_push as sender


class StageTransferTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        repo = self.root / "checkout"
        repo.mkdir()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(repo)
        sender.git("init", "-q", "-b", "main")
        sender.git("config", "user.name", "Test")
        sender.git("config", "user.email", "test@example.invalid")
        key = Path("keys/release_signing_public.pem")
        key.parent.mkdir()
        private = self.root / "fixture.pem"
        subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", private], check=True)
        subprocess.run(["openssl", "pkey", "-in", private, "-pubout", "-out", key], check=True)
        pin = hashlib.sha256(key.read_bytes()).hexdigest()
        key_patch = patch.object(sender.stage, "KEY_SHA256", pin)
        key_patch.start()
        self.addCleanup(key_patch.stop)
        self.tree = "a" * 64
        identity = dict(version="1.2.204", artifact_id="JUDUN-1.2.204-TEST", build_instance_id="1.2.204-TEST",
                        source_tree_sha256=self.tree, file_count=98)

        def signature(raw):
            message = self.root / "message"
            message.write_bytes(raw)
            result = subprocess.check_output(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", private, "-in", message])
            return base64.b64encode(result) + b"\n"

        cms = b"synthetic binary fixture\x00\xff"
        manifest = json.dumps(dict(schema=sender.stage.SCHEMA, target=identity, base_snapshot="BASE-" + "b" * 64,
                                   zip_sha256="c" * 64, cms_sha256=hashlib.sha256(cms).hexdigest())).encode()
        identity["count"] = identity.pop("file_count")
        plan = json.dumps({"schema":"judun.feature-qa-plan.v2", "identity": identity,
                           "checks":["vendor_markup","native_model_trace","preview_110"],
                           "target_model":"gemini-fixture", "max_preview_seconds":110,
                           "model_policy":"functional_core_with_signed_routes",
                           "allowed_core_models":["gemini-fixture"]}).encode()
        self.plan = {"feature-plan.json": plan, "feature-plan.json.sig.b64": signature(plan)}
        path = Path("ops/feature-qa-plans") / (self.tree + ".json")
        path.parent.mkdir(parents=True)
        path.write_bytes(plan)
        path.with_suffix(".json.sig.b64").write_bytes(signature(plan))
        self.files = {"candidate.json": manifest, "candidate.cms": cms, "candidate.json.sig.b64": signature(manifest)}
        self.package = self.root / "signed.zip"
        self.write_package()
        sender.git("add", "ops", "keys")
        sender.git("commit", "-qm", "Register fixture plan")
        self.base = sender.git("rev-parse", "HEAD").decode().strip()
        self.remote = str(self.root / "bare.git")
        sender.git("init", "-q", "--bare", self.remote)
        sender.git("push", "-q", self.remote, "main")

    def write_package(self):
        with ZipFile(self.package, "w") as archive:
            for name, data in self.files.items():
                archive.writestr(name, data)

    def prepare(self):
        return sender.prepare(self.package, self.base, self.tree)

    def test_only_three_files_and_idempotent_conflict_checked(self):
        Path("unrelated").write_text("local staged file")
        sender.git("add", "unrelated")
        old_index = sender.git("write-tree")
        self.files["private-extra"] = b"must stay outside Git"
        self.write_package()
        tree, branch = self.prepare()
        commit = sender.publish(self.base, tree, branch, self.remote)
        self.assertEqual(sender.publish(self.base, tree, branch, self.remote), commit)
        self.assertEqual(sender.git("write-tree"), old_index)
        self.assertEqual(sender.git("--git-dir", self.remote, "rev-parse", "main").decode().strip(), self.base)
        changes = sender.git("diff-tree", "-r", "--no-commit-id", "--name-only", self.base, commit).decode().splitlines()
        self.assertEqual(changes, sorted("staging/" + name for name in sender.SIZES))
        with self.assertRaisesRegex(ValueError, "another tree or parent"):
            sender.publish(self.base, "0" * 40, branch, self.remote)

    def test_moving_base_does_not_create_ref(self):
        tree, branch = self.prepare()
        sender.git("commit", "--allow-empty", "-qm", "Advance main")
        sender.git("push", "-q", self.remote, "main")
        with self.assertRaisesRegex(ValueError, "Main changed"):
            sender.publish(self.base, tree, branch, self.remote)
        self.assertEqual(sender.git("ls-remote", "--refs", self.remote, branch), b"")

    def test_rejects_unsigned_corrupt_or_ambiguous_package(self):
        with self.assertRaisesRegex(ValueError, "source tree"):
            sender.prepare(self.package, self.base, "d" * 64)
        for name, value in (("candidate.cms", b"other"), ("candidate.json.sig.b64", b"bad"),
                            ("staging/candidate.cms", self.files["candidate.cms"])):
            with self.subTest(name=name), patch.dict(self.files, {name: value}):
                self.write_package()
                with self.assertRaises(ValueError):
                    self.prepare()


    def test_transfer_before_plan_registration_uses_original_packaged_plan(self):
        sender.git("rm", "-r", "ops/feature-qa-plans")
        sender.git("commit", "-qm", "No registered plan")
        self.base = sender.git("rev-parse", "HEAD").decode().strip()
        sender.git("push", "-q", self.remote, "main")
        with self.assertRaisesRegex(ValueError, "signed plan"):
            self.prepare()
        self.files.update(self.plan)
        self.write_package()
        tree, branch = self.prepare()
        commit = sender.publish(self.base, tree, branch, self.remote)
        self.assertEqual(sender.publish(self.base, tree, branch, self.remote), commit)
        changes = sender.git("diff-tree", "-r", "--no-commit-id", "--name-only",
                             self.base, commit).decode().splitlines()
        self.assertEqual(changes, sorted("staging/" + name for name in sender.SIZES))
        self.files["feature-plan.json"] += b" "
        self.write_package()
        with self.assertRaisesRegex(ValueError, "SIGNATURE_INVALID"):
            self.prepare()

    def test_registered_plan_and_package_must_match_exactly(self):
        self.files.update(self.plan)
        self.write_package()
        self.prepare()
        self.files["feature-plan.json"] += b" "
        self.write_package()
        with self.assertRaisesRegex(ValueError, "differs"):
            self.prepare()
        del self.files["feature-plan.json.sig.b64"]
        self.write_package()
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            self.prepare()
