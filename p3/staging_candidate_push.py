"""Transfer the original signed staging package in one Git push from a release checkout."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlencode
from zipfile import ZipFile

import feature_gate_policy as policy
import staging_deploy_request as stage
from direct_deploy_publish import github, REPO

REMOTE = "https://github.com/momopuke/judun-deploy.git"
MAIN = "refs/heads/main"
SIZES = {"candidate.json": 8192, "candidate.json.sig.b64": 1024, "candidate.cms": stage.MAX_CMS}
CHUNK_BYTES = 768000  # Existing connector fallback; 1,024,000 base64 bytes per chunk.
PLAN_SIZES = {"feature-plan.json": 8192, "feature-plan.json.sig.b64": 1024}


def read_chunks(source, expected_manifest_sha):
    """Assemble the original ciphertext only, without version-specific templates.

    This is not an approval or an installer. prepare() still verifies the
    original Ed25519 signature, signed target, CMS digest and signed plan.
    """
    if not isinstance(expected_manifest_sha, str) or not stage.HEX.fullmatch(expected_manifest_sha):
        raise ValueError("Exact original manifest SHA required for chunk transfer")
    if source.is_symlink() or not source.is_dir():
        raise ValueError("Invalid chunk source directory")
    entries = {p.name for p in source.iterdir()}
    control = {"candidate.json", "candidate.json.sig.b64"}
    plans = entries & PLAN_SIZES.keys()
    if len(plans) not in (0, 2):
        raise ValueError("Incomplete signed plan package")
    names = sorted(entries - control - plans)
    if not (0 < len(names) <= (stage.MAX_CMS + CHUNK_BYTES - 1) // CHUNK_BYTES and
            names == [f"chunk-{i:02d}" for i in range(len(names))] and control <= entries):
        raise ValueError("Invalid or incomplete chunk set")
    files = {name: stage.read_regular(source / name, SIZES[name]) for name in control}
    if hashlib.sha256(files["candidate.json"]).hexdigest() != expected_manifest_sha:
        raise ValueError("Chunk manifest differs from original")
    packaged_plan = {name: stage.read_regular(source / name, PLAN_SIZES[name]) for name in plans}
    payload = bytearray()
    for i, name in enumerate(names):
        data = stage.read_regular(source / name, CHUNK_BYTES)
        if not (0 < len(data) <= CHUNK_BYTES and
                (i == len(names)-1 or len(data) == CHUNK_BYTES) and
                len(payload)+len(data) <= stage.MAX_CMS):
            raise ValueError("Invalid chunk length")
        payload.extend(data)
    files["candidate.cms"] = bytes(payload)
    return files, packaged_plan


def git(*args, data=None, env=None):
    return subprocess.run(["git", "--no-replace-objects", *args], input=data,
                          stdout=subprocess.PIPE, check=True, timeout=180, env=env).stdout


def prepare(package, base, expected_tree, *, include_plan=False, chunks=False, expected_manifest_sha=None):
    if not re.fullmatch(r"[0-9a-f]{40}", base) or not stage.HEX.fullmatch(expected_tree):
        raise ValueError("Expected full base commit and source tree")
    if git("cat-file", "-t", base).strip() != b"commit":
        raise ValueError("Base is not a commit")
    if chunks:
        files, packaged_plan = read_chunks(package, expected_manifest_sha)
    else:
        if expected_manifest_sha is not None:
            raise ValueError("Manifest SHA option is only for chunk transfer")
        with ZipFile(package) as archive:
            files = {}
            packaged_plan = {}
            for name, limit in PLAN_SIZES.items():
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
    if include_plan:
        return tree, branch, dict(zip(names, (plan, sig)))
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


def request_stage(base, candidate, plan_files, token, remote=REMOTE):
    """Open/reuse the original protected pointer PR; never merge or deploy.

    Require the exact prior main for a new request. If it moved, only an
    already-selected identical candidate and plan can be reported as done.
    """
    if not token or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise ValueError("Missing request token or candidate")
    if (len(plan_files) != 2 or
            not all(re.fullmatch(r"ops/feature-qa-plans/[a-f0-9]{64}\.json(?:\.sig\.b64)?", p)
                    for p in plan_files)):
        raise ValueError("Invalid signed plan paths")
    names = [p for p in plan_files if p.endswith(".json")]
    if len(names) != 1 or set(plan_files) != {names[0], names[0]+".sig.b64"}:
        raise ValueError("Incomplete signed plan")
    pointer = "ops/staging-request.json"
    def main_ref():
        raw = git("ls-remote", "--refs", remote, MAIN).decode().splitlines()
        if len(raw) != 1:
            raise ValueError("Main ref unavailable")
        oid, name = raw[0].split("\t")
        if name != MAIN or not re.fullmatch(r"[0-9a-f]{40}", oid):
            raise ValueError("Main ref invalid")
        return oid
    current = main_ref()
    if current != base:
        git("fetch", "--no-tags", "--no-write-fetch-head", "--recurse-submodules=no", remote, MAIN)
        if main_ref() != current:
            raise ValueError("Main moved during request reconciliation")
    def read(path):
        return git("show", current + ":" + path)
    if git("ls-tree", "-z", current, "--", pointer):
        selected = stage.request_commit(lambda _, limit: read(pointer))
        if selected == candidate:
            if all(git("ls-tree", "-z", current, "--", path) and read(path) == data
                   for path, data in plan_files.items()):
                return {"candidate_commit": candidate, "state": "ALREADY_SELECTED_NOT_QA_APPROVAL"}
            raise ValueError("Selected candidate plan mismatch")
    if current != base:
        raise ValueError("Main changed; reconcile current request before creating another")
    entries = {pointer: (json.dumps({"candidate_commit": candidate}, sort_keys=True)+"\n").encode()}
    present = [p for p in plan_files if git("ls-tree", "-z", base, "--", p)]
    if present:
        if len(present) != 2 or any(read(p) != plan_files[p] for p in present):
            raise ValueError("Registered plan differs or is incomplete")
    else:
        entries.update(plan_files)
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        git("read-tree", base, env=env)
        for path, data in entries.items():
            oid = git("hash-object", "-w", "--stdin", data=data).decode().strip()
            git("update-index", "--add", "--cacheinfo", "100644", oid, path, env=env)
        tree = git("write-tree", env=env).decode().strip()
        changed = set(filter(None, git("diff-tree", "-r", "--no-renames", "--name-only", "-z",
                                       base, tree).split(b"\0")))
        if changed != {p.encode() for p in entries}:
            raise ValueError("Unexpected protected request paths")
    branch = "refs/heads/stage/request-" + candidate
    head = publish(base, tree, branch, remote)
    # A main change must never authorize overwriting a different selection.
    if main_ref() != base:
        raise ValueError("Main moved after request branch; reconcile before opening PR")
    ref = branch.removeprefix("refs/heads/")
    params = urlencode({"state":"open", "head": REPO.split("/")[0]+":"+ref, "base":"main"})
    matches = github("GET", "/pulls?"+params, token)
    if not isinstance(matches, list) or len(matches) > 1:
        raise ValueError("Ambiguous staging request PR")
    pr = matches[0] if matches else github("POST", "/pulls", token, {
        "title":"Select signed staging candidate "+candidate[:12],
        "head":ref, "base":"main",
        "body":"Original signed staging plan and immutable candidate pointer. Protected gate required. Not release approval."})
    number = pr.get("number")
    if (type(number) is not int or number < 1 or pr.get("state") != "open"
            or pr.get("head", {}).get("sha") != head or pr.get("head", {}).get("ref") != ref
            or pr.get("head", {}).get("repo", {}).get("full_name") != REPO
            or pr.get("base", {}).get("ref") != "main"
            or pr.get("base", {}).get("sha") != base
            or main_ref() != base):
        raise ValueError("Staging request PR identity mismatch or main changed")
    return {"candidate_commit":candidate, "state":"PR_OPEN_NOT_QA_APPROVAL",
            "pull_request":"https://github.com/"+REPO+"/pull/"+str(number)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path, help="Original signed ZIP or --chunks directory")
    parser.add_argument("--chunks", action="store_true", help="Use the existing bounded ciphertext chunk fallback")
    parser.add_argument("--expected-manifest-sha", help="Original signed manifest SHA-256, mandatory with --chunks")
    parser.add_argument("--base", required=True, help="Current protected main commit; signed plan in ZIP or already registered")
    parser.add_argument("--expected-tree", required=True, help="Independently reviewed source tree SHA-256")
    parser.add_argument("--push", action="store_true", help="Publish only the immutable candidate branch")
    parser.add_argument("--request", action="store_true",
                        help="Also open/reuse the original protected staging request PR (never merge)")
    args = parser.parse_args()
    token = os.environ.get("GITHUB_TOKEN", "")
    if args.chunks != bool(args.expected_manifest_sha):
        parser.error("--chunks and --expected-manifest-sha must be supplied together")
    transfer = dict(chunks=args.chunks, expected_manifest_sha=args.expected_manifest_sha)
    if args.request and (not args.push or not token):
        parser.error("--request requires --push and existing GITHUB_TOKEN")
    if args.request:
        tree, branch, plans = prepare(args.package, args.base, args.expected_tree, include_plan=True, **transfer)
        candidate = publish(args.base, tree, branch)
        print("STAGING_CANDIDATE_COMMIT", candidate, flush=True)
        print("STAGING_REQUEST", json.dumps(request_stage(args.base, candidate, plans, token), sort_keys=True))
    else:
        tree, branch = prepare(args.package, args.base, args.expected_tree, **transfer)
        if args.push:
            print("STAGING_CANDIDATE_COMMIT", publish(args.base, tree, branch))
        else:
            print("STAGING_CANDIDATE_PREFLIGHT", tree)


if __name__ == "__main__":
    main()
