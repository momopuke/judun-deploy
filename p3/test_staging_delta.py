"""Exercise signed delta through the original encrypted staging request installer."""
import base64
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import warnings
from zipfile import ZipFile, ZipInfo

import staging_deploy_request as channel
import staging_release as stage


def sha(data):
    return hashlib.sha256(data).hexdigest()


class SignedDeltaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.keys = Path(directory.name)
        for args in (("genpkey", "-algorithm", "Ed25519", "-out", "signing.pem"),
                     ("pkey", "-in", "signing.pem", "-pubout", "-out", "release_signing_public.pem"),
                     ("req", "-x509", "-newkey", "rsa:2048", "-noenc", "-days", "1", "-subj", "/CN=Judun delta fixture", "-out", "recipient.pem", "-keyout", "recipient-key.pem")):
            subprocess.run(["openssl", *args], cwd=cls.keys, capture_output=True, check=True)

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.work = Path(d.name)
        self.root, self.state = self.work / "stage", self.work / "requests"
        self.prior_files = {"app.py": b"# old\n", "static/asset.bin": b"unchanged" * 1000, "obsolete.txt": b"old"}
        self.target_files = {"app.py": b"# new\n", "static/asset.bin": self.prior_files["static/asset.bin"], "new.txt": b"new"}
        self.previous, baseline = self.package(206, self.prior_files)
        stage.prepare(self.root, baseline, self.previous)
        stage.initialize(self.root, self.previous.name)
        self.target, self.full = self.package(207, self.target_files)
        self.delta = self.work / "delta.zip"
        self.commit = "2" * 40
        self.prefix = self.commit + "/staging/candidate"
        self.files = {channel.REQUEST: json.dumps({"candidate_commit": self.commit}).encode()}
        self.restarts = []
        p = patch.object(channel, "KEY_SHA256", sha((self.keys / "release_signing_public.pem").read_bytes()))
        p.start()
        self.addCleanup(p.stop)

    def package(self, version, files):
        rows = [{"path": n, "sha256": sha(b), "size": len(b)} for n, b in sorted(files.items())]
        tree = sha("".join(f"{r['path']}\t{r['sha256']}\t{r['size']}\n" for r in rows).encode())
        release = stage.Release(f"1.2.{version}", f"FIXTURE-{version}", f"BUILD-{version}", tree, len(rows))
        m = asdict(release)
        m.update(schema="judun.deploy-manifest.v1", files=rows)
        path = self.work / f"{version}.zip"
        with ZipFile(path, "w") as z:
            z.writestr("payload/" + stage.MANIFEST, json.dumps(m))
            for n, b in files.items():
                z.writestr("payload/" + n, b)
        return release, path

    def write_delta(self, *, meta=None, extra=None, omit=None, tamper=False, symlink=False, duplicate=False):
        with ZipFile(self.full) as full, ZipFile(self.delta, "w") as z:
            z.writestr("stage-delta.json", json.dumps(meta if meta is not None else {"schema": "judun.staging-delta.v1", "base_snapshot": self.previous.name}))
            z.writestr("payload/" + stage.MANIFEST, full.read("payload/" + stage.MANIFEST))
            for n, b in self.target_files.items():
                if self.prior_files.get(n) == b or n == omit:
                    continue
                if symlink and n == "app.py":
                    info = ZipInfo("payload/" + n)
                    info.create_system = 3
                    info.external_attr = (stat.S_IFLNK | 0o777) << 16
                    z.writestr(info, b)
                else:
                    z.writestr("payload/" + n, b + b"!" if tamper and n == "app.py" else b)
            if extra:
                z.writestr(extra, b"extra")
            if duplicate:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    z.writestr("payload/app.py", b"duplicate")

    def sign(self, package=None, baseline=None):
        package = package or self.delta
        cms = self.work / "candidate.cms"
        channel.openssl("cms", "-encrypt", "-binary", "-aes256", "-outform", "DER", "-in", str(package), "-out", str(cms), str(self.keys / "recipient.pem"))
        raw = self.work / "candidate.json"
        sig = self.work / "candidate.sig"
        raw.write_text(json.dumps({"schema": channel.SCHEMA, "base_snapshot": baseline or self.previous.name, "target": asdict(self.target), "cms_sha256": sha(cms.read_bytes()), "zip_sha256": sha(package.read_bytes())}))
        channel.openssl("pkeyutl", "-sign", "-inkey", str(self.keys / "signing.pem"), "-rawin", "-in", str(raw), "-out", str(sig))
        self.files.update({self.prefix + ".json": raw.read_bytes(), self.prefix + ".json.sig.b64": base64.b64encode(sig.read_bytes()), self.prefix + ".cms": cms.read_bytes()})

    def fetch(self, path, limit, destination=None):
        data = self.files[path]
        self.assertLessEqual(len(data), limit)
        if destination is not None:
            destination.write_bytes(data)
        return data

    def install(self, health=None):
        return channel.install_request(self.root, self.state, self.keys, self.fetch, lambda: self.restarts.append(stage.selection(self.root).name), health or (lambda release: None))

    def assert_unchanged(self):
        self.assertEqual(stage.verify_snapshot(stage.selection(self.root)), self.previous)
        self.assertEqual(self.restarts, [])
        self.assertFalse((self.root / "releases" / self.target.name).exists())

    def test_signed_delta_installs_full_target_and_removes_only_manifest_removed_file(self):
        self.write_delta()
        self.sign()
        self.assertEqual(self.install()["status"], "installed")
        active = stage.selection(self.root)
        self.assertEqual(stage.verify_snapshot(active), self.target)
        for n, b in self.target_files.items():
            self.assertEqual((active / n).read_bytes(), b)
        self.assertFalse((active / "obsolete.txt").exists())
        self.assertEqual(stage.verify_snapshot(self.root / "releases" / self.previous.name), self.previous)
        self.assertEqual(self.install()["status"], "already_active")
        self.assertEqual(self.restarts, [self.target.name])

    def test_signed_delta_tampered_changed_file_rejected(self):
        self.write_delta(tamper=True); self.sign()
        with self.assertRaises(ValueError): self.install()
        self.assert_unchanged()

    def test_signed_delta_missing_changed_file_rejected(self):
        self.write_delta(omit="new.txt"); self.sign()
        with self.assertRaises(ValueError): self.install()
        self.assert_unchanged()

    def test_signed_delta_extra_unchanged_file_rejected(self):
        self.write_delta(extra="payload/static/asset.bin"); self.sign()
        with self.assertRaises(ValueError): self.install()
        self.assert_unchanged()

    def test_signed_delta_path_traversal_rejected(self):
        self.write_delta(extra="payload/../escape"); self.sign()
        with self.assertRaises(ValueError): self.install()
        self.assert_unchanged()
        self.assertFalse((self.work / "escape").exists())

    def test_signed_delta_symlink_rejected(self):
        self.write_delta(symlink=True); self.sign()
        with self.assertRaises(ValueError): self.install()
        self.assert_unchanged()

    def test_signed_delta_duplicate_rejected(self):
        self.write_delta(duplicate=True); self.sign()
        with self.assertRaises(ValueError): self.install()
        self.assert_unchanged()

    def test_signed_delta_wrong_marker_base_rejected(self):
        self.write_delta(meta={"schema": "judun.staging-delta.v1", "base_snapshot": self.target.name}); self.sign()
        with self.assertRaises(ValueError): self.install()
        self.assert_unchanged()

    def test_signed_delta_wrong_signed_base_rejected(self):
        self.write_delta(); self.sign(baseline=self.target.name)
        with self.assertRaises(ValueError): self.install()
        self.assert_unchanged()

    def test_signed_delta_invalid_signature_rejected(self):
        self.write_delta(); self.sign()
        self.files[self.prefix + ".json.sig.b64"] = base64.b64encode(b"x" * 64)
        with self.assertRaises(ValueError): self.install()
        self.assert_unchanged()

    def test_signed_delta_corrupt_unchanged_base_rejected(self):
        self.write_delta(); self.sign()
        base = stage.selection(self.root) / "static/asset.bin"
        base.chmod(0o600); base.write_bytes(b"corrupt")
        with self.assertRaises(ValueError): self.install()
        self.assertFalse(self.restarts)
        self.assertEqual(stage.selection(self.root).name, self.previous.name)
        self.assertFalse((self.root / "releases" / self.target.name).exists())

    def test_signed_full_compatibility(self):
        self.sign(self.full)
        self.assertEqual(self.install()["status"], "installed")
        self.assertEqual(stage.verify_snapshot(stage.selection(self.root)), self.target)

    def test_signed_delta_health_failure_restores_base(self):
        self.write_delta(); self.sign()
        def health(release):
            if release == self.target:
                raise RuntimeError("synthetic health failure")
        with self.assertRaises(RuntimeError): self.install(health)
        self.assertEqual(stage.verify_snapshot(stage.selection(self.root)), self.previous)
        self.assertEqual(self.restarts, [self.target.name, self.previous.name])


if __name__ == "__main__":
    unittest.main(verbosity=2)
