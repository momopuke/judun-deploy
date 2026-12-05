"""Transfer the original signed staging package in one Git push from a release checkout."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
from zipfile import ZipFile

import feature_gate_policy as policy
import staging_deploy_request as stage

REMOTE = "https://github.com/momopuke/judun-deploy.git"
MAIN = "refs/heads/main"
SIZES = {"candidate.json": 8192, "candidate.json.sig.b64": 1024, "candidate.cms": stage.MAX_CMS}


def git(*args, data=None, env=None):
    return subprocess.run(["git", "--no-replace-objects", *args], input=data,
                          stdout=subprocess.PIPE, check=True, timeout=180, env=env).stdout


def prepare(package, base, expected_tree):
    if not re.fullmatch(r"[0-9a-f]{40}", base) or not stage.HEX.fullmatch(expected_tree):
        raise ValueError("Expected full base commit and source tree")
    if git("cat-file", "-t", base).strip() != b"commit":
        raise ValueError("Base is not a commit")
    with ZipFile(package) as archive:
        files = {}
        packaged_plan = {}
        for name, limit in {"feature-plan.json": 8192, "feature-plan.json.sig.b64": 1024}.items():
            matches = [f for f in archive.infolist() if f.filename == name]
            if matches:
                if len(matches) != 1 or not 0 < matches[0].file_size <= limit:
                    raise ValueError("Ambiguous or oversized signed plan")
                packaged_plan[name] = archive.read(matches[0])
        if len(packaged_plan) not in (0, 2):
            raise ValueError("Incomplete signed plan package")
        for name, limit in SIZES.items():
            matches = [f for f in archive.infolist() if f.filename in (name, "staging/" + name)]
            if len(matches) != 1 or not 0 < matches[0].file_size <= limit:
                raise ValueError("Missing, ambiguous or oversized " + name)
            files[name] = archive.read(matches[0])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        key = root / "pub.pem"
        key.write_bytes(git("show", base + ":keys/release_signing_public.pem"))
        manifest, target, _ = stage.signed_candidate(files["candidate.json"], files["candidate.json.sig.b64"], root, key)
        if (target.source_tree_sha256 != expected_tree or
                hashlib.sha256(files["candidate.cms"]).hexdigest() != manifest["cms_sha256"]):
            raise ValueError("Staging source tree or CMS mismatch")
        signed_target = {"target_artifact_id": target.artifact_id,
                         "target_build_instance_id": target.build_instance_id,
                         "expected_display_version": "v" + target.version,
                         "expected_source_tree_sha256": target.source_tree_sha256,
                         "expected_managed_file_count": target.file_count}
        plan_path, sig_path = policy.paths(signed_target)[:2]
        names = (plan_path, sig_path)
        exists = tuple(bool(git("ls-tree", "-z", base, "--", name)) for name in names)
        if exists == (True, True):
            plan, sig = (git("show", base + ":" + name) for name in names)
            if packaged_plan and (plan, sig) != (packaged_plan["feature-plan.json"],
                                                  packaged_plan["feature-plan.json.sig.b64"]):
                raise ValueError("Registered plan differs from the signed package")
        elif exists == (False, False) and packaged_plan:
            plan, sig = packaged_plan["feature-plan.json"], packaged_plan["feature-plan.json.sig.b64"]
        else:
            raise ValueError("Missing or incomplete signed plan")
        # The plan can travel with the later protected pointer PR. Candidate
        # branch still contains only three signed/encrypted staging files.
        policy.verify_plan(signed_target, plan, sig, key.read_bytes(), pin=stage.KEY_SHA256)
        # Use a private index. Only the three verified byte strings enter Git.
        env = dict(os.environ, GIT_INDEX_FILE=str(root / "index"))
        git("read-tree", base, env=env)
        for name, content in files.items():
            blob = git("hash-object", "-w", "--stdin", data=content).decode().strip()
            git("update-index", "--add", "--cacheinfo", "100644", blob, "staging/" + name, env=env)
        tree = git("write-tree", env=env).decode().strip()
        changed = git("diff-tree", "-r", "--no-renames", "--name-only", "-z", base, tree).split(b"\0")
        if set(filter(None, changed)) - {("staging/" + name).encode() for name in files}:
            raise ValueError("Unexpected candidate paths")
    branch = "refs/heads/stage/candidate-" + hashlib.sha256(files["candidate.json"]).hexdigest()
    return tree, branch


def publish(base, tree, branch, remote=REMOTE):
    def refs():
        lines = git("ls-remote", "--refs", remote, MAIN, branch).decode().splitlines()
        return {name: oid for oid, name in (line.split("\t") for line in lines)}

    def verify(oid):
        if not re.fullmatch(r"[0-9a-f]{40}", oid):
            raise ValueError("Missing candidate ref")
        present = subprocess.run(["git", "--no-replace-objects", "cat-file", "-e", oid + "^{commit}"],
                                 stderr=subprocess.DEVNULL, timeout=30)
        if present.returncode:
            git("fetch", "--no-tags", "--no-write-fetch-head", "--recurse-submodules=no", remote, branch)
            if refs().get(branch) != oid:
                raise ValueError("Candidate ref changed during readback")
        if git("show", "-s", "--format=%T %P", oid).decode().strip() != tree + " " + base:
            raise ValueError("Existing candidate has another tree or parent")
        return oid

    found = refs()
    if branch in found:
        return verify(found[branch])
    if found.get(MAIN) != base:
        raise ValueError("Main changed before transfer")
    commit = git("commit-tree", tree, "-p", base, "-m", "Prepare signed encrypted staging candidate").decode().strip()
    try:
        # Empty lease permits initial creation only, including competing publishers.
        git("push", "--no-follow-tags", "--force-with-lease=" + branch + ":", remote, commit + ":" + branch)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        found = refs()
        if branch not in found:
            raise
        return verify(found[branch])
    return verify(refs().get(branch, ""))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--base", required=True, help="Current protected main commit; signed plan in ZIP or already registered")
    parser.add_argument("--expected-tree", required=True, help="Independently reviewed source tree SHA-256")
    parser.add_argument("--push", action="store_true", help="Publish only the immutable candidate branch")
    args = parser.parse_args()
    tree, branch = prepare(args.package, args.base, args.expected_tree)
    if args.push:
        print("STAGING_CANDIDATE_COMMIT", publish(args.base, tree, branch))
    else:
        print("STAGING_CANDIDATE_PREFLIGHT", tree)


if __name__ == "__main__":
    main()
