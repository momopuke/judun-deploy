"""Exercise Git object transfer without a production repository or credentials."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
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

    def submit_fixture(self, registered):
        if not registered:
            sender.git("rm", "-r", "ops/feature-qa-plans")
            sender.git("commit", "-qm", "No registered plan")
            self.base = sender.git("rev-parse", "HEAD").decode().strip()
            sender.git("push", "-q", self.remote, "main")
        self.files.update(self.plan)
        self.write_package()
        tree, branch, plans = sender.prepare(self.package, self.base, self.tree, include_plan=True)
        candidate = sender.publish(self.base, tree, branch, self.remote)
        return candidate, plans

    def test_one_request_reuses_candidate_and_pr(self):
        for registered in (True,):
            candidate, plans = self.submit_fixture(registered)
            branch = "refs/heads/stage/request-"+candidate
            created = []
            def api(method, path, token, body=None):
                if method == "GET":
                    return created[:]
                self.assertEqual(method, "POST")
                self.assertEqual(path, "/pulls")
                self.assertEqual(body["base"], "main")
                oid = sender.git("--git-dir", self.remote, "rev-parse", branch).decode().strip()
                pr = {"number":1,"state":"open","head":{"sha":oid,"ref":branch.removeprefix("refs/heads/"),
                      "repo":{"full_name":sender.REPO}},"base":{"ref":"main","sha":self.base}}
                created.append(pr)
                return pr
            with patch.object(sender,"github",side_effect=api):
                first = sender.request_stage(self.base,candidate,plans,"fixture",self.remote)
                second = sender.request_stage(self.base,candidate,plans,"fixture",self.remote)
            self.assertEqual(first,second)
            self.assertEqual(len(created),1)
            self.assertEqual(sender.git("--git-dir",self.remote,"rev-parse","main").decode().strip(),self.base)
            oid = created[0]["head"]["sha"]
            self.assertEqual(sender.git("diff-tree","-r","--no-commit-id","--name-only",self.base,oid).decode().splitlines(),
                             ["ops/staging-request.json"])

    def test_atomic_request_and_already_selected_resume(self):
        candidate,plans = self.submit_fixture(False)
        branch = "refs/heads/stage/request-"+candidate
        def api(method,path,token,body=None):
            if method=="GET":
                return []
            oid=sender.git("--git-dir",self.remote,"rev-parse",branch).decode().strip()
            return {"number":2,"state":"open","head":{"sha":oid,"ref":branch.removeprefix("refs/heads/"),
                    "repo":{"full_name":sender.REPO}},"base":{"ref":"main","sha":self.base}}
        with patch.object(sender,"github",side_effect=api):
            result=sender.request_stage(self.base,candidate,plans,"fixture",self.remote)
        self.assertEqual(result["state"],"PR_OPEN_NOT_QA_APPROVAL")
        oid=sender.git("--git-dir",self.remote,"rev-parse",branch).decode().strip()
        self.assertEqual(sender.git("diff-tree","-r","--no-commit-id","--name-only",self.base,oid).decode().splitlines(),
                         sorted([*plans,"ops/staging-request.json"]))
        # Simulate the independently authorized merge in a disposable local repo.
        sender.git("fetch",self.remote,branch)
        sender.git("merge","--no-ff","-m","fixture approval",oid)
        sender.git("push","-q",self.remote,"main")
        with patch.object(sender,"github",side_effect=AssertionError("No duplicate PR")):
            resumed=sender.request_stage(self.base,candidate,plans,"fixture",self.remote)
        self.assertEqual(resumed["state"],"ALREADY_SELECTED_NOT_QA_APPROVAL")

    def test_changed_main_does_not_supersede_other_candidate(self):
        candidate,plans=self.submit_fixture(True)
        pointer=Path("ops/staging-request.json")
        pointer.write_text(json.dumps({"candidate_commit":"f"*40}))
        sender.git("add",str(pointer))
        sender.git("commit","-qm","other request")
        sender.git("push","-q",self.remote,"main")
        with patch.object(sender,"github",side_effect=AssertionError("No PR after main change")):
            with self.assertRaisesRegex(ValueError,"Main changed"):
                sender.request_stage(self.base,candidate,plans,"fixture",self.remote)
        self.assertEqual(sender.git("ls-remote","--refs",self.remote,"refs/heads/stage/request-"+candidate),b"")

    def test_wrong_open_pr_rejected(self):
        candidate,plans=self.submit_fixture(True)
        with patch.object(sender,"github",return_value=[{"number":1,"state":"open","head":{"sha":"f"*40}}]):
            with self.assertRaisesRegex(ValueError,"identity mismatch"):
                sender.request_stage(self.base,candidate,plans,"fixture",self.remote)

    def test_pr_returning_different_base_is_not_accepted(self):
        candidate,plans=self.submit_fixture(True)
        branch="refs/heads/stage/request-"+candidate
        def api(method,path,token,body=None):
            if method=="GET":
                return []
            oid=sender.git("--git-dir",self.remote,"rev-parse",branch).decode().strip()
            return {"number":3,"state":"open","head":{"sha":oid,"ref":branch.removeprefix("refs/heads/"),
                    "repo":{"full_name":sender.REPO}},"base":{"ref":"main","sha":"f"*40}}
        with patch.object(sender,"github",side_effect=api):
            with self.assertRaisesRegex(ValueError,"identity mismatch"):
                sender.request_stage(self.base,candidate,plans,"fixture",self.remote)

    def chunk_fixture(self):
        folder = self.root / "ciphertext"
        folder.mkdir()
        for name in ("candidate.json", "candidate.json.sig.b64"):
            (folder / name).write_bytes(self.files[name])
        for name, value in self.plan.items():
            (folder / name).write_bytes(value)
        cms = self.files["candidate.cms"]
        for i, offset in enumerate(range(0, len(cms), sender.CHUNK_BYTES)):
            (folder / f"chunk-{i:02d}").write_bytes(cms[offset:offset+sender.CHUNK_BYTES])
        return folder, hashlib.sha256(self.files["candidate.json"]).hexdigest()

    def test_chunk_fallback_same_git_tree_and_branch_as_signed_zip(self):
        with patch.object(sender, "CHUNK_BYTES", 8):
            folder, manifest_sha = self.chunk_fixture()
            regular = self.prepare()
            assembled = sender.prepare(folder,self.base,self.tree,chunks=True,
                                       expected_manifest_sha=manifest_sha)
            self.assertEqual(assembled,regular)
            commit = sender.publish(self.base,*assembled,self.remote)
            self.assertEqual(sender.publish(self.base,*assembled,self.remote),commit)
            self.assertEqual(sender.git("show",commit+":staging/candidate.cms"),self.files["candidate.cms"])
            self.assertEqual(sender.git("diff-tree","-r","--no-commit-id","--name-only",
                                        self.base,commit).decode().splitlines(),
                             sorted("staging/"+name for name in sender.SIZES))

    def test_chunk_fallback_rejects_wrong_manifest_and_wrong_target(self):
        folder, sha = self.chunk_fixture()
        for pin, tree in ((None,self.tree),("b"*64,self.tree),(sha,"b"*64)):
            with self.subTest(pin=pin,tree=tree), self.assertRaises(ValueError):
                sender.prepare(folder,self.base,tree,chunks=True,expected_manifest_sha=pin)

    def test_chunk_fallback_rejects_gap_extra_and_short_interior(self):
        with patch.object(sender,"CHUNK_BYTES",8):
            folder, sha = self.chunk_fixture()
            p = folder/"chunk-01"
            data = p.read_bytes()
            p.unlink()
            with self.assertRaisesRegex(ValueError,"chunk set"):
                sender.read_chunks(folder,sha)
            p.write_bytes(data[:-1])
            with self.assertRaisesRegex(ValueError,"chunk length"):
                sender.read_chunks(folder,sha)
            p.write_bytes(data)
            (folder/"unexpected").write_bytes(b"not allowed")
            with self.assertRaisesRegex(ValueError,"chunk set"):
                sender.read_chunks(folder,sha)

    def test_chunk_fallback_rejects_tampered_ciphertext_signature_and_plan(self):
        folder, sha = self.chunk_fixture()
        for name, bad in (("chunk-00",b"x"*len(self.files["candidate.cms"])),
                          ("candidate.json.sig.b64",b"bad"),
                          ("feature-plan.json",self.plan["feature-plan.json"]+b" ")):
            p=folder/name
            old=p.read_bytes()
            p.write_bytes(bad)
            try:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    sender.prepare(folder,self.base,self.tree,chunks=True,expected_manifest_sha=sha)
            finally:
                p.write_bytes(old)

    def test_chunk_fallback_rejects_symlink_and_oversize(self):
        folder, sha = self.chunk_fixture()
        p=folder/"chunk-00"
        p.unlink()
        p.symlink_to(self.package)
        with self.assertRaises(ValueError):
            sender.read_chunks(folder,sha)
        p.unlink()
        p.write_bytes(b"x"*(sender.CHUNK_BYTES+1))
        with self.assertRaises(ValueError):
            sender.read_chunks(folder,sha)

    def test_fixed_transfer_template_uses_only_protected_source(self):
        template = Path(__file__).resolve().parent.parent/"ops/stage-chunk-assembly.template.yml"
        s = template.read_text()
        self.assertIn("ref: ${{ github.sha }}\n          path: transfer\n          persist-credentials: false",s)
        self.assertIn("ref: ${{ steps.request.outputs.base }}\n          path: trusted",s)
        self.assertIn("working-directory: trusted",s)
        self.assertIn('python3 p3/staging_candidate_push.py ../transfer/stage-transfer/chunks',s)
        self.assertNotIn('--request',s)
        self.assertNotIn('id-token:',s)
        self.assertNotIn('assemble.py',s)
        self.assertNotIn('v204',s)

    def test_fixed_transfer_template_validates_structured_request_and_current_main(self):
        template = Path(__file__).resolve().parent.parent/"ops/stage-chunk-assembly.template.yml"
        script = textwrap.dedent(template.read_text().split("python3 -I -B - <<'PY'\n",1)[1].split("          PY",1)[0])
        root=Path('transfer/stage-transfer')
        (root/'chunks').mkdir(parents=True)
        obj={'base':self.base,'tree':self.tree,'manifest_sha':'c'*64}
        path=root/'request.json'
        output=self.root/'outputs'
        env={'GITHUB_REF':'refs/heads/stage/transfer-'+obj['manifest_sha'],
             'GITHUB_SHA':'d'*40,'GITHUB_OUTPUT':str(output)}
        def run(value, remote):
            path.write_text(value)
            output.unlink(missing_ok=True)
            with patch.dict(os.environ,env), patch.object(subprocess,'check_output',
                  side_effect=[env['GITHUB_SHA']+'\n',remote+'\trefs/heads/main\n']):
                exec(compile(script,'transfer-request-fixture','exec'),{})
        run(json.dumps(obj),self.base)
        self.assertEqual(set(output.read_text().splitlines()),{k+'='+v for k,v in obj.items()})
        for value,remote in ((json.dumps(obj),'e'*40),(json.dumps({**obj,'extra':'x'}),self.base),
                             (json.dumps(obj)[:-1]+',"base":"'+self.base+'"}',self.base),
                             (json.dumps({**obj,'manifest_sha':'f'*64}),self.base)):
            with self.subTest(value=value,remote=remote), self.assertRaises(ValueError):
                run(value,remote)
            self.assertFalse(output.exists())
