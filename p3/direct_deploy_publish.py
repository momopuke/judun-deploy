"""Submit an existing trusted, signed JUDUN release as an atomic pull request.

Requires an already approved CMS release produced by the ORIGINAL private
source builder and Ed25519 signer; never creates or reads signing private keys.
The existing VPS pull-agent performs its own base match, backup, and deep SHA.
Default action is preflight only. --publish opens a PR without merging it.
"""
from __future__ import annotations
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import stat
from zipfile import ZipFile, BadZipFile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPO = "momopuke/judun-deploy"
API = "https://api.github.com/repos/" + REPO
LIVE = "https://judun.142-93-91-214.sslip.io"
STAGING = "https://judun-test.tony870490.chatgpt.site"
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
ARTIFACT = re.compile(r"JUDUN-1\.2\.\d+-[A-Za-z0-9_-]{6,80}\Z")
PAYLOAD_PATH = re.compile(r"releases/[A-Za-z0-9._-]+\.cms\.b64\Z")
RELEASE_KEY_SHA256 = "17c8b563d224568447c3af1db57c8bb9ce51dbeac6c21371e909bc3a5635a8db"
V189_RELEASE = {
    "schema": "judun-autodeploy-v1",
    "release_id": "v1.2.189-startup-fix-20261117",
    "base_artifact_id": "JUDUN-1.2.188-RISKREVIEW20261115",
    "target_artifact_id": "JUDUN-1.2.189-CODEX20261117",
    "target_build_instance_id": "1.2.189-CODEX-20261117-STARTUP-FIX",
    "expected_display_version": "v1.2.189",
    "expected_managed_file_count": 98,
    "payload_path": "releases/v1.2.189-startup-fix-20261117.cms.b64",
    "payload_sha256": "7343b43890b80bb330e5d0a50053301e71c091ea7a791b4a683ba605d8496b42",
    "noop": False,
}
V189_TREE_SHA256 = "ca831e119db0ff9d35a114ef6ee52edc55c1ba4cf6598a9ddc0b986e2029ca4d"
CANDIDATE_CHECKS = frozenset({
    "isolated_startup", "quote_scoring", "basic_to_promax", "report_pdf",
    "rollback_after_migration",
})


def deny(reason):
    raise ValueError("DIRECT_DEPLOY_" + reason)


def load(path, size):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= size:
        deny("FILE_INVALID")
    return path.read_bytes()


def read_signed_bundle(path, expected_sha, pubkey):
    """Read the existing six-file signed private ZIP without extracting or signing."""
    if not isinstance(expected_sha, str) or not HEX64.fullmatch(expected_sha):
        deny("SIGNED_PACKAGE_SHA_REQUIRED")
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 32000000:
        deny("SIGNED_PACKAGE_SIZE")
    # Verify the same open file before reading entries. No archive paths are extracted.
    with path.open("rb") as source:
        h=hashlib.sha256()
        total=0
        for chunk in iter(lambda: source.read(1024*1024), b""):
            total+=len(chunk)
            if total>32000000:
                deny("SIGNED_PACKAGE_SIZE")
            h.update(chunk)
        if h.hexdigest()!=expected_sha:
            deny("SIGNED_PACKAGE_SHA_MISMATCH")
        source.seek(0)
        with ZipFile(source) as archive:
            entries=archive.infolist()
            if len(entries)!=6 or len({i.filename for i in entries})!=6:
                deny("SIGNED_PACKAGE_FILE_SET")
            index={i.filename:i for i in entries}
            def read(name,limit):
                item=index.get(name)
                if (item is None or item.is_dir() or
                    stat.S_IFMT(item.external_attr>>16) not in (0,stat.S_IFREG) or
                    not 0<item.file_size<=limit):
                    deny("SIGNED_PACKAGE_ENTRY")
                with archive.open(item) as entry:
                    data=entry.read(limit+1)
                if len(data)!=item.file_size or len(data)>limit:
                    deny("SIGNED_PACKAGE_ENTRY_SIZE")
                return data
            manifest=read("channel/stable.json",8192)
            metadata=json.loads(manifest)
            payload=metadata.get("payload_path") if isinstance(metadata,dict) else None
            if not isinstance(payload,str) or not PAYLOAD_PATH.fullmatch(payload):
                deny("SIGNED_PACKAGE_PAYLOAD_PATH")
            if set(index)!={"channel/stable.json","channel/stable.json.sig.b64",payload,
                           "candidate_acceptance.json","feature_review.json","feature_review.json.sig.b64"}:
                deny("SIGNED_PACKAGE_FILE_SET")
            signature=read("channel/stable.json.sig.b64",1024)
            cms=read(payload,30000000)
            acceptance=read("candidate_acceptance.json",32768)
            review=read("feature_review.json",8192)
            review_sig=read("feature_review.json.sig.b64",1024)
        source.seek(0)
        # Detect concurrent mutation of the private archive before using any bytes.
        check=hashlib.sha256()
        total=0
        for chunk in iter(lambda: source.read(1024*1024),b""):
            total+=len(chunk)
            if total>32000000:
                deny("SIGNED_PACKAGE_SIZE")
            check.update(chunk)
        if check.hexdigest()!=expected_sha:
            deny("SIGNED_PACKAGE_CHANGED")
    parsed=parse_signed_manifest(manifest,signature,cms,pubkey)
    check_candidate_receipt(parsed,acceptance)
    import feature_evidence
    import feature_gate_policy
    feature_evidence.verify_review_document(
        review,base64.b64decode(b"".join(review_sig.split()),validate=True),
        load(pubkey,4096),feature_gate_policy.target_identity(parsed),
        parsed["candidate_acceptance_sha256"],pin=RELEASE_KEY_SHA256)
    return manifest,signature,cms,parsed,review,review_sig


CONNECTOR_EXPORT_MAX_BYTES = 1024 * 1024
CONNECTOR_EXPORT_CHUNK = 2048


def export_connector_package(path, package_sha, manifest, signature, cms, parsed, review, review_sig):
    """Export only the five already validated Git-bound byte streams; no publication."""
    import feature_gate_policy as policy
    review_paths = policy.paths(parsed)[2:]
    items = list(zip(review_paths, (review, review_sig))) + [
        ("channel/stable.json", manifest),
        ("channel/stable.json.sig.b64", signature),
        (parsed["payload_path"], cms),
    ]
    if sum(len(data) for _, data in items) > CONNECTOR_EXPORT_MAX_BYTES:
        deny("CONNECTOR_EXPORT_TOO_LARGE_USE_ORIGINAL_TRANSPORT")
    rows, chunks = [], []
    for name, data in items:
        encoded = base64.b64encode(data).decode("ascii")
        start = len(chunks)
        chunks.extend(encoded[i:i+CONNECTOR_EXPORT_CHUNK]
                      for i in range(0, len(encoded), CONNECTOR_EXPORT_CHUNK))
        rows.append({"path":name,"bytes":len(data),"sha256":hashlib.sha256(data).hexdigest(),
                     "git_blob":git_blob_oid(data),"start":start,"count":len(chunks)-start})
    header = {"schema":"judun-connector-export-v1","package_sha256":package_sha,
              "files":rows,"chunk_count":len(chunks)}
    # Never include private acceptance, credentials, or unencrypted payload.
    # The text is transport only; receiver must verify exact hashes and original gate.
    data = (json.dumps(header,sort_keys=True,separators=(",",":"))+"\n"+
            "".join(f"JUDUN_CHUNK_{i:05d}:{chunk}\n" for i,chunk in enumerate(chunks))).encode("ascii")
    with path.open("xb") as out:
        out.write(data)


def verify_registered_bundle_review(parsed, review, review_sig, pubkey, token, head, *, allow_missing=False):
    """Preflight the exact signed pair and plan on protected main.
    This never substitutes for the live OIDC proof in the original release gate.
    """
    import feature_gate_policy as policy
    import feature_evidence as evidence
    p,ps,r,rs=policy.paths(parsed)
    def read(path, limit, *, optional=False):
        raw=github("GET","/contents/"+path+"?ref="+head,token,missing_ok=True)
        if raw is None:
            if optional:
                return None
            deny("SIGNED_PACKAGE_REVIEW_REGISTRATION_REQUIRED")
        data=_github_contents(raw)
        if not 0<len(data)<=limit:
            deny("SIGNED_PACKAGE_CONTROL_SIZE")
        return data
    registered,registered_sig=read(r,8192,optional=True),read(rs,1024,optional=True)
    missing=(registered,registered_sig)==(None,None)
    if missing and not allow_missing:
        deny("SIGNED_PACKAGE_REVIEW_REGISTRATION_REQUIRED")
    if not missing and (registered,registered_sig)!=(review,review_sig):
        deny("SIGNED_PACKAGE_REGISTERED_REVIEW_MISMATCH")
    plan=read(p,8192)
    scope=policy.verify_plan(parsed,plan,read(ps,1024),load(pubkey,4096),pin=RELEASE_KEY_SHA256)
    doc=evidence.json_strict(review)
    if (doc["plan_sha256"]!=hashlib.sha256(plan).hexdigest() or
        (doc["schema"]=="judun.feature-release-review.v2") !=
        (scope.get("model_policy")==policy.FUNCTIONAL_POLICY)):
        deny("SIGNED_PACKAGE_REVIEW_PLAN_MISMATCH")
    return not missing


def verify_selected_review_candidate(parsed, pubkey, token, head):
    """The signed review may register only for the current immutable stage selection."""
    import staging_deploy_request as stage
    import feature_gate_policy as policy
    def read(path,ref,limit):
        raw=_github_contents(github("GET","/contents/"+path+"?ref="+ref,token))
        if not 0<len(raw)<=limit:
            deny("REVIEW_STAGE_CONTROL_SIZE")
        return raw
    pointer=stage.request_commit(lambda _,limit:read("ops/staging-request.json",head,limit))
    if pointer is None:
        deny("REVIEW_STAGE_CANDIDATE_MISSING")
    with tempfile.TemporaryDirectory(prefix="judun-review-candidate-") as directory:
        _,target,_=stage.signed_candidate(
            read("staging/candidate.json",pointer,8192),
            read("staging/candidate.json.sig.b64",pointer,1024),Path(directory),pubkey)
    if policy.target_identity(parsed)!={"version":target.version,"artifact_id":target.artifact_id,
           "build_instance_id":target.build_instance_id,"source_tree_sha256":target.source_tree_sha256,
           "count":target.file_count}:
        deny("REVIEW_STAGE_CANDIDATE_MISMATCH")


def register_bundle_review(parsed, review, review_sig, pubkey, token, head):
    """Open/reuse exactly two independent-review files; never merge or publish.
    Caller has validated the original signed ZIP, plan and absence of both files.
    """
    import feature_gate_policy as policy
    verify_selected_review_candidate(parsed,pubkey,token,head)
    def unchanged():
        if github("GET","/git/ref/heads/main",token).get("object",{}).get("sha")!=head:
            deny("REVIEW_REGISTRATION_MAIN_CHANGED")
    unchanged()
    paths=policy.paths(parsed)[2:]
    items=list(zip(paths,(review,review_sig)))
    branch="ops/feature-review-"+parsed["expected_source_tree_sha256"]
    ref_path="/git/ref/heads/"+branch
    candidate=github("GET",ref_path,token,missing_ok=True)
    params=urlencode({"state":"all","head":REPO.split("/")[0]+":"+branch,"base":"main"})
    matches=github("GET","/pulls?"+params,token)
    if not isinstance(matches,list) or len(matches)>1:
        deny("REVIEW_REGISTRATION_PR_AMBIGUOUS")
    if matches and (candidate is None or matches[0].get("state")!="open"):
        deny("REVIEW_REGISTRATION_PRIOR_PR_HOLD")
    parents=[head]
    if candidate is not None:
        sha=candidate.get("object",{}).get("sha")
        if not isinstance(sha,str) or not re.fullmatch(r"[0-9a-f]{40}",sha):
            deny("REVIEW_REGISTRATION_REF")
        actual=github("GET","/git/commits/"+sha,token)
        parents=[x.get("sha") for x in actual.get("parents",[])]
        # An independently updated branch is reusable only if its last parent
        # is exact current main and the entire tree matches the two-file change.
        if len(parents) not in (1,2) or parents[-1]!=head or not all(
                isinstance(x,str) and re.fullmatch(r"[0-9a-f]{40}",x) for x in parents):
            deny("REVIEW_REGISTRATION_STALE_BRANCH")
    base=github("GET","/git/commits/"+head,token)
    rows=[]
    for path,content in items:
        oid=git_blob_oid(content)
        if candidate is None:
            result=github("POST","/git/blobs",token,
                          {"content":base64.b64encode(content).decode(),"encoding":"base64"})
            if result.get("sha")!=oid:
                deny("REVIEW_REGISTRATION_BLOB_MISMATCH")
        rows.append({"path":path,"mode":"100644","type":"blob","sha":oid})
    tree=github("POST","/git/trees",token,{"base_tree":base["tree"]["sha"],"tree":rows})
    expected_tree=tree.get("sha")
    if not isinstance(expected_tree,str) or not re.fullmatch(r"[0-9a-f]{40}",expected_tree):
        deny("REVIEW_REGISTRATION_TREE_INVALID")
    unchanged()
    if candidate is None:
        created=github("POST","/git/commits",token,{"message":"Register original independent QA review",
                       "tree":expected_tree,"parents":[head]})
        sha=created.get("sha")
        if not isinstance(sha,str) or not re.fullmatch(r"[0-9a-f]{40}",sha):
            deny("REVIEW_REGISTRATION_COMMIT_INVALID")
        github("POST","/git/refs",token,{"ref":"refs/heads/"+branch,"sha":sha})
        if github("GET",ref_path,token).get("object",{}).get("sha")!=sha:
            deny("REVIEW_REGISTRATION_REF")
        actual=github("GET","/git/commits/"+sha,token)
    if (actual.get("tree",{}).get("sha")!=expected_tree or
            [x.get("sha") for x in actual.get("parents",[])]!=parents):
        deny("REVIEW_REGISTRATION_TREE_MISMATCH")
    unchanged()
    pr=matches[0] if matches else github("POST","/pulls",token,{
        "title":"Register independent QA review "+parsed["expected_display_version"],
        "head":branch,"base":"main",
        "body":"Original signed independent review pair only. Not a release PR or live QA approval."})
    number=pr.get("number")
    if (type(number) is not int or number<1 or pr.get("state")!="open" or
            pr.get("head",{}).get("sha")!=sha or pr.get("head",{}).get("ref")!=branch or
            pr.get("head",{}).get("repo",{}).get("full_name")!=REPO or
            pr.get("base",{}).get("ref")!="main" or pr.get("base",{}).get("sha")!=head):
        deny("REVIEW_REGISTRATION_PR_IDENTITY")
    unchanged()
    return {"review_commit":sha,"pull_request":f"https://github.com/{REPO}/pull/{number}",
            "state":"REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL"}


def parse_signed_manifest(raw, sig_b64, cms_b64, pubkey):
    if not 0 < len(raw) <= 8192 or len(sig_b64) > 1024 or len(cms_b64) > 30000000:
        deny("SIGNED_INPUT_SIZE")
    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                deny("DUPLICATE_CONTROL_FIELD")
            result[k] = v
        return result
    try:
        m = json.loads(raw, object_pairs_hook=unique)
        sig = base64.b64decode(b"".join(sig_b64.split()), validate=True)
        cms = base64.b64decode(b"".join(cms_b64.split()), validate=True)
    except (UnicodeError, ValueError, TypeError) as err:
        if str(err).startswith("DIRECT_DEPLOY_"):
            raise
        deny("SIGNED_INPUT_PARSE")
    if not isinstance(m, dict) or m.get("schema") != "judun-autodeploy-v1":
        deny("MANIFEST_SCHEMA")
    base, target = m.get("base_artifact_id"), m.get("target_artifact_id")
    if (not isinstance(base, str) or not ARTIFACT.fullmatch(base)
            or not isinstance(target, str) or not ARTIFACT.fullmatch(target)
            or base == target):
        deny("ARTIFACT_IDENTITY")
    bver = tuple(map(int, base.split("-")[1].split(".")))
    tver = tuple(map(int, target.split("-")[1].split(".")))
    if (tver <= bver or m.get("expected_display_version") != "v" + ".".join(map(str, tver))
            or not isinstance(m.get("release_id"), str)
            or not re.fullmatch(r"v1\.2\.\d+-[A-Za-z0-9_-]{3,100}", m["release_id"])
            or not isinstance(m.get("target_build_instance_id"), str)
            or not m["target_build_instance_id"].startswith(".".join(map(str, tver)) + "-")
            or m.get("noop") is not False):
        deny("VERSION_OR_RELEASE")
    if (not isinstance(m.get("payload_path"), str)
            or not PAYLOAD_PATH.fullmatch(m["payload_path"])
            or not isinstance(m.get("payload_sha256"), str)
            or not HEX64.fullmatch(m["payload_sha256"])
            or hashlib.sha256(cms).hexdigest() != m["payload_sha256"]):
        deny("CMS_PAYLOAD_SHA")
    if len(sig) != 64 or not 0 < len(cms) <= 20000000:
        deny("CMS_OR_SIGNATURE_SIZE")
    if pubkey.is_symlink() or not pubkey.is_file():
        deny("PUBLIC_KEY_UNREADABLE")
    with tempfile.TemporaryDirectory(prefix="judun-direct-signature-") as td:
        original = Path(td) / "manifest"
        signature = Path(td) / "signature"
        original.write_bytes(raw)
        signature.write_bytes(sig)
        try:
            verified = subprocess.run([
                "openssl", "pkeyutl", "-verify", "-pubin",
                "-inkey", str(pubkey.resolve()), "-rawin",
                "-in", str(original), "-sigfile", str(signature)
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=8, check=False).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            deny("SIGNATURE_TOOL_UNAVAILABLE")
    if not verified:
        deny("ED25519_SIGNATURE_INVALID")
    return m


def check_live(build, deep, base, expected_tree):
    if (not isinstance(build, dict) or not isinstance(deep, dict)
            or build.get("artifact_id") != base or deep.get("artifact_id") != base):
        deny("LIVE_BASE_ARTIFACT_MISMATCH")
    expected_version = base.split("-")[1]
    # Compare all published release identities, not merely the artifact ID.
    # This refuses a build/deep split-brain during an overlapping rollout.
    for item in (build, deep):
        if (not isinstance(item.get("version"), str)
                or item["version"].removeprefix("v") != expected_version
                or item.get("source_tree_sha256") != expected_tree):
            deny("LIVE_BUILD_DEEP_RELEASE_DRIFT")
    instance = build.get("build_instance_id")
    if (not isinstance(instance, str) or not instance
            or deep.get("build_instance_id") != instance):
        deny("LIVE_BUILD_INSTANCE_DRIFT")
    count, total = deep.get("files_verified"), deep.get("manifest_file_count")
    if (deep.get("status") != "ok" or deep.get("deep_verified") is not True
            or type(deep.get("mismatch_count")) is not int
            or deep["mismatch_count"] != 0
            or type(count) is not int or type(total) is not int
            or count < 80 or count != total or
            deep.get("source_tree_sha256") != expected_tree):
        deny("LIVE_DEEP_SHA_NOT_VERIFIED")


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# This restricts what the *verification client* can do with a credential.
# A Sites SIWC bypass token is still site-wide at the platform boundary, NOT a
# read-only credential. Never make or store one in CI as though it were scoped.
STAGING_ATTESTED_PATHS = frozenset({
    "/health/build", "/health/artifact?deep=true", "/health/ready",
})


def site_get(origin, path, *, token=None):
    if origin not in (LIVE, STAGING) or not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        deny("SITE_OR_PATH_INVALID")
    if token is not None:
        if origin != STAGING:
            deny("STAGING_AUTH_ORIGIN_MISMATCH")
        if path not in STAGING_ATTESTED_PATHS:
            deny("STAGING_AUTH_HEALTH_PATH_ONLY")
        if (not isinstance(token, str) or not 0 < len(token) <= 4096
                or any(not 33 <= ord(char) <= 126 for char in token)):
            deny("STAGING_AUTH_TOKEN_MALFORMED")
    url = origin + path
    headers = {"Cache-Control": "no-cache", "User-Agent": "JudunSignedPublish/1"}
    if token is not None:
        headers["OAI-Sites-Authorization"] = "Bearer " + token
    req = Request(url, headers=headers)
    try:
        with build_opener(RejectRedirects()).open(req, timeout=10) as res:
            raw = res.read(1000001)
            if res.status != 200 or res.geturl() != url or len(raw) > 1000000:
                deny("LIVE_UNEXPECTED_RESPONSE")
        obj = json.loads(raw)
    except HTTPError as exc:
        deny(f"LIVE_HTTP_{exc.code}")
    except (URLError, OSError, json.JSONDecodeError, UnicodeError):
        deny("LIVE_RESPONSE_UNAVAILABLE")
    if not isinstance(obj, dict):
        deny("LIVE_RESPONSE_SHAPE")
    return obj


def live_get(path):
    return site_get(LIVE, path)


def github(method, path, token, body=None, missing_ok=False):
    data = None if body is None else json.dumps(body, separators=(",", ":")).encode()
    headers = {"Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28",
               "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    url = "https://api.github.com/user" if method == "GET" and path == "/user" else API + path
    req = Request(url, data=data, method=method, headers=headers)
    try:
        with build_opener(RejectRedirects()).open(req, timeout=30) as res:
            raw = res.read(3000001)
    except HTTPError as error:
        if missing_ok and error.code == 404:
            return None
        deny("GITHUB_REQUEST_REJECTED")
    except (OSError, URLError):
        deny("GITHUB_UNAVAILABLE")
    try:
        if len(raw) > 3000000:
            deny("GITHUB_RESPONSE_SIZE")
        return json.loads(raw)
    except (UnicodeError, ValueError):
        deny("GITHUB_RESPONSE_JSON")


def _github_contents(raw):
    try:
        return base64.b64decode("".join(raw["content"].split()), validate=True)
    except (KeyError, TypeError, ValueError):
        deny("GITHUB_CONTENT_UNREADABLE")


def publish_atomic(manifest, signature_b64, cms_b64, parsed, pubkey, token,
                   check_current_live, *, bundle_review=None, submit_review=False):
    """Submit one candidate commit for review; never write the main ref."""
    ref = github("GET", "/git/ref/heads/main", token)
    head = ref["object"]["sha"]
    if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
        deny("PUBLISH_MAIN_REF_UNVERIFIED")
    channel = github("GET", "/contents/channel/stable.json?ref=" + head, token)
    key_file = github("GET", "/contents/keys/release_signing_public.pem?ref=" + head, token)
    if _github_contents(key_file) != load(pubkey, 4096):
        deny("PUBLISH_KEY_NOT_PINNED_TO_MAIN")
    registered=True
    if bundle_review is not None:
        registered=verify_registered_bundle_review(parsed,*bundle_review,pubkey,token,head,
                                                     allow_missing=submit_review)
    # The exact signed release may already have been merged while the
    # caller lost its response. Reconcile before checking the old live base
    # or writing Git objects; a channel match alone is not enough.
    channel_bytes = _github_contents(channel)
    if channel_bytes == manifest:
        if not registered:
            deny("SIGNED_PACKAGE_PUBLISHED_REVIEW_MISSING")
        published = verify_published_channel(manifest, signature_b64, cms_b64, parsed, pubkey, token)
        return {"published_commit": published,
                "state": "SIGNED_CHANNEL_ALREADY_PUBLISHED_NOT_LIVE_VERIFIED"}
    try:
        installed = json.loads(channel_bytes)
    except (UnicodeError, ValueError):
        deny("INSTALLED_CHANNEL_UNVERIFIED")
    if installed.get("target_artifact_id") != parsed["base_artifact_id"]:
        deny("CHANNEL_BASE_NOT_LIVE_BASE")
    if not registered:
        # Only the explicit signed-package submission mode reaches this path.
        # The independent review is registered, never manufactured or merged.
        return register_bundle_review(parsed,*bundle_review,pubkey,token,head)
    if github("GET", "/contents/" + parsed["payload_path"] + "?ref=" + head,
              token, missing_ok=True) is not None:
        deny("RELEASE_PAYLOAD_PATH_EXISTS")
    nonce = hashlib.sha256(manifest).hexdigest()[:24]
    branch = "release/" + parsed["release_id"] + "-" + nonce
    ref_path = "/git/ref/heads/" + branch
    ref_name = "refs/heads/" + branch
    candidate = github("GET", ref_path, token, missing_ok=True)
    parent = head
    if candidate is not None:
        sha = candidate.get("object", {}).get("sha")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            deny("PUBLISH_REF_RESPONSE_UNVERIFIED")
        actual = github("GET", "/git/commits/" + sha, token)
        parents = [entry.get("sha") for entry in actual.get("parents", [])]
        if len(parents) not in (1, 2) or not all(
            isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) for sha in parents
        ):
            deny("PUBLISH_CANDIDATE_COMMIT_IDENTITY_MISMATCH")
        # GitHub's Update branch operation can merge main into the candidate.
        # In that case the resulting tree must equal main plus the three files.
        parent = parents[-1]
    else:
        parents = [head]
    commit = github("GET", "/git/commits/" + parent, token)
    if check_current_live is not None:
        check_current_live()  # one live-base check immediately before Git writes
    items = [
        (parsed["payload_path"], cms_b64),
        ("channel/stable.json.sig.b64", signature_b64),
        ("channel/stable.json", manifest),
    ]
    tree_rows = []
    for name, content in items:
        oid = git_blob_oid(content)
        if candidate is None:
            blob = github("POST", "/git/blobs", token, {
                "content": base64.b64encode(content).decode(), "encoding": "base64"})
            if blob.get("sha") != oid:
                deny("PUBLISH_BLOB_IDENTITY_MISMATCH")
        tree_rows.append({"path": name, "mode": "100644", "type": "blob", "sha": oid})
    tree = github("POST", "/git/trees", token, {
        "base_tree": commit["tree"]["sha"], "tree": tree_rows})
    latest = github("GET", "/git/ref/heads/main", token)["object"]["sha"]
    if not isinstance(latest, str) or not re.fullmatch(r"[0-9a-f]{40}", latest):
        deny("PUBLISH_MAIN_REF_UNVERIFIED")
    if latest != head:
        def read_file(path):
            return _github_contents(github("GET", f"/contents/{path}?ref={latest}", token))
        if bundle_review is not None:
            verify_registered_bundle_review(parsed,*bundle_review,pubkey,token,latest)
        if (read_file("channel/stable.json") != _github_contents(channel)
                or read_file("keys/release_signing_public.pem") != load(pubkey, 4096)
                or github("GET", "/contents/" + parsed["payload_path"] + "?ref=" + latest,
                          token, missing_ok=True) is not None):
            deny("PUBLISH_SIGNED_BASE_CHANGED")
    if candidate is None:
        release = github("POST", "/git/commits", token, {
            "message": "JUDUN signed release " + parsed["release_id"],
            "tree": tree["sha"], "parents": [head]})
        github("POST", "/git/refs", token, {"ref": ref_name, "sha": release["sha"]})
        candidate = github("GET", ref_path, token)
        if candidate.get("object", {}).get("sha") != release["sha"]:
            deny("PUBLISH_REF_RESPONSE_UNVERIFIED")
    sha = candidate.get("object", {}).get("sha")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        deny("PUBLISH_REF_RESPONSE_UNVERIFIED")
    actual = github("GET", "/git/commits/" + sha, token)
    if (actual.get("tree", {}).get("sha") != tree["sha"]
            or [entry.get("sha") for entry in actual.get("parents", [])] != parents):
        deny("PUBLISH_CANDIDATE_COMMIT_IDENTITY_MISMATCH")
    params = urlencode({"state": "open", "head": REPO.split("/")[0] + ":" + branch, "base": "main"})
    matches = github("GET", "/pulls?" + params, token)
    if not isinstance(matches, list) or len(matches) > 1:
        deny("PUBLISH_PULL_REQUEST_AMBIGUOUS")
    request = matches[0] if matches else github("POST", "/pulls", token, {
        "title": "Release " + parsed["expected_display_version"],
        "head": branch, "base": "main",
        "body": (
            "Signed channel manifest and encrypted release payload. "
            "Merge after the release gate passes to start deployment. "
            "Verify both sites after merge."
        ),
    })
    num = request.get("number")
    if (type(num) is not int or num < 1 or request.get("state") != "open"
            or request.get("head", {}).get("sha") != sha
            or request.get("head", {}).get("ref") != branch
            or request.get("base", {}).get("ref") != "main"):
        deny("PUBLISH_PULL_REQUEST_UNVERIFIED")
    return {"candidate_commit": sha, "pull_request": f"https://github.com/{REPO}/pull/{num}"}


def git_blob_oid(content):
    """Compute SHA-1 Git blob object ID without uploading or exposing bytes."""
    return hashlib.sha1(
        ("blob " + str(len(content)) + "\0").encode("ascii") + content
    ).hexdigest()


def verify_published_channel(manifest, signature_b64, cms_b64, target, pubkey, token=""):
    """Read-only recovery after a lost API response or interrupted publishing.

    Never retries a Git write. Exact original signed bytes must already exist
    on main as one commit. This does NOT assert that VPS deployment succeeded.
    """
    ref = github("GET", "/git/ref/heads/main", token)
    head = ref.get("object", {}).get("sha")
    if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
        deny("RECOVERY_MAIN_REF_UNVERIFIED")
    key_file = github("GET", "/contents/keys/release_signing_public.pem?ref=" + head, token)
    if _github_contents(key_file) != load(pubkey, 4096):
        deny("RECOVERY_PINNED_KEY_CHANGED")
    latest = github("GET", "/contents/channel/stable.json?ref=" + head, token)
    if _github_contents(latest) != manifest:
        deny("RECOVERY_SIGNED_CHANNEL_MISMATCH")
    commit = github("GET", "/git/commits/" + head, token)
    tree_sha = commit.get("tree", {}).get("sha")
    if not isinstance(tree_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", tree_sha):
        deny("RECOVERY_COMMIT_TREE_MISSING")
    tree = github("GET", "/git/trees/" + tree_sha + "?recursive=1", token)
    if tree.get("truncated") is not False:
        deny("RECOVERY_TREE_UNVERIFIABLE")
    index = {item.get("path"): item for item in tree.get("tree", [])
             if isinstance(item, dict)}
    for path, content in (
        (target["payload_path"], cms_b64),
        ("channel/stable.json.sig.b64", signature_b64),
        ("channel/stable.json", manifest),
    ):
        item = index.get(path, {})
        if (item.get("sha") != git_blob_oid(content)
                or item.get("type") != "blob" or item.get("mode") != "100644"):
            deny("RECOVERY_SIGNED_BYTES_NOT_IN_SAME_COMMIT")
    if github("GET", "/git/ref/heads/main", token).get("object", {}).get("sha") != head:
        deny("RECOVERY_MAIN_CHANGED")
    return head


def expected_target_integrity(target):
    count = target.get("expected_managed_file_count")
    if type(count) is not int or count <= 0:
        deny("SIGNED_TARGET_FILE_COUNT_REQUIRED")
    tree = target.get("expected_source_tree_sha256")
    # v189 already shipped. Its exact signed CMS digest selects the recorded
    # tree from its release bundle. New packages must sign the tree themselves.
    if target == V189_RELEASE:
        tree = V189_TREE_SHA256
    if not isinstance(tree, str) or not HEX64.fullmatch(tree):
        deny("SIGNED_TARGET_SOURCE_TREE_REQUIRED")
    return count, tree


def expected_candidate_receipt(target, *, allow_v189=False):
    digest = target.get("candidate_acceptance_sha256")
    if isinstance(digest, str) and HEX64.fullmatch(digest):
        return digest
    if allow_v189 and target == V189_RELEASE:
        return None
    deny("SIGNED_CANDIDATE_ACCEPTANCE_REQUIRED")


def check_candidate_receipt(target, receipt):
    digest = expected_candidate_receipt(target)
    if hashlib.sha256(receipt).hexdigest() != digest:
        deny("CANDIDATE_ACCEPTANCE_SHA_MISMATCH")
    from feature_evidence import json_strict
    data = json_strict(receipt)
    count, tree = expected_target_integrity(target)
    expected = {
        "schema": "judun-candidate-acceptance-v1",
        "release_id": target["release_id"],
        "base_artifact_id": target["base_artifact_id"],
        "target_artifact_id": target["target_artifact_id"],
        "target_build_instance_id": target["target_build_instance_id"],
        "payload_sha256": target["payload_sha256"],
        "source_tree_sha256": tree,
        "managed_file_count": count,
    }
    if (not isinstance(data, dict)
            or any(type(data.get(key)) is not type(value) or data.get(key) != value
                   for key, value in expected.items())):
        deny("CANDIDATE_ACCEPTANCE_IDENTITY_MISMATCH")
    checks = data.get("checks")
    if not isinstance(checks, dict) or not CANDIDATE_CHECKS <= checks.keys():
        deny("CANDIDATE_ACCEPTANCE_CHECK_MISSING")
    for name in sorted(CANDIDATE_CHECKS):
        result = checks[name]
        if (not isinstance(result, dict) or result.get("status") != "pass"
                or not isinstance(result.get("evidence"), str)
                or not result["evidence"].strip()):
            deny("CANDIDATE_ACCEPTANCE_CHECK_NOT_PASSED: " + name)


def check_target_build(build, target, tree, payment_mode):
    expected = {
        "status": "ok",
        "manifest_status": "ok",
        "artifact_id": target["target_artifact_id"],
        "build_instance_id": target["target_build_instance_id"],
        "display_version": target["expected_display_version"],
        "version": target["expected_display_version"].removeprefix("v"),
        "source_tree_sha256": tree,
    }
    mismatch = [field for field, value in expected.items() if build.get(field) != value]
    if mismatch:
        if payment_mode == "test_unlock":
            # Only bounded release metadata may appear in public workflow logs.
            version, observed_tree = build.get("version"), build.get("source_tree_sha256")
            if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{1,4}){2}", version):
                version = "unknown"
            if not isinstance(observed_tree, str) or not re.fullmatch(r"[0-9a-f]{64}", observed_tree):
                observed_tree = "unknown"
            deny(f"LIVE_TARGET_BUILD_MISMATCH fields={','.join(mismatch)} "
                 f"observed_version={version} observed_tree={observed_tree}")
        deny("LIVE_TARGET_BUILD_MISMATCH")
    if build.get("payment_mode") != payment_mode:
        deny("LIVE_PAYMENT_MODE_MISMATCH")


def live_timing_reason(reason):
    """Never emit arbitrary response bodies, exception details or credentials."""
    if re.fullmatch(r"DIRECT_DEPLOY_LIVE_HTTP_[1-5][0-9]{2}", reason):
        return reason
    allowed = {
        "DIRECT_DEPLOY_LIVE_TARGET_BUILD_MISMATCH", "DIRECT_DEPLOY_LIVE_PAYMENT_MODE_MISMATCH",
        "DIRECT_DEPLOY_LIVE_BASE_ARTIFACT_MISMATCH", "DIRECT_DEPLOY_LIVE_BUILD_DEEP_RELEASE_DRIFT",
        "DIRECT_DEPLOY_LIVE_BUILD_INSTANCE_DRIFT", "DIRECT_DEPLOY_LIVE_DEEP_SHA_NOT_VERIFIED",
        "DIRECT_DEPLOY_LIVE_SIGNED_FILE_COUNT_MISMATCH", "DIRECT_DEPLOY_LIVE_READINESS_MISMATCH",
        "DIRECT_DEPLOY_LIVE_UNEXPECTED_RESPONSE", "DIRECT_DEPLOY_LIVE_RESPONSE_UNAVAILABLE",
        "DIRECT_DEPLOY_LIVE_RESPONSE_SHAPE",
    }
    return reason if reason in allowed else "UNCLASSIFIED"


def verify_target_live(target, *, getter=None, payment_mode="ecpay_live",
                       attempts=36, interval=10, timeout=420, timing=None):
    """Verify the expected release; optional timing observes the same existing GETs."""
    count, tree = expected_target_integrity(target)
    get = live_get if getter is None else getter
    started = time.monotonic()
    deadline = started + timeout
    reason = "NOT_CHECKED"
    for attempt in range(attempts):
        begin = time.monotonic() if timing is not None else None
        phases = {}
        phase = "build"
        def observe(name, path, validate):
            nonlocal phase
            phase = name
            before = time.monotonic() if timing is not None else None
            try:
                value = get(path)
                validate(value)
                return value
            finally:
                if timing is not None:
                    phases[name] = round((time.monotonic() - before) * 1000)
        def emit(result, retry_seconds=0):
            if timing is not None:
                now = time.monotonic()
                timing({"attempt":attempt+1,"result":result,"last_phase":phase,
                        "phase_ms":phases.copy(),"attempt_ms":round((now-begin)*1000),
                        "elapsed_ms":round((now-started)*1000),
                        "retry_delay_ms":round(retry_seconds*1000),
                        "reason":live_timing_reason(reason) if result!="PASS" else "NONE"})
        try:
            build = observe("build", "/health/build",
                            lambda value: check_target_build(value, target, tree, payment_mode))
            def validate_deep(value):
                check_live(build, value, target["target_artifact_id"], tree)
                if value["files_verified"] != count:
                    deny("LIVE_SIGNED_FILE_COUNT_MISMATCH")
            observe("deep", "/health/artifact?deep=true", validate_deep)
            def validate_ready(value):
                if value.get("status") != "ready" or value.get("version") != build["version"]:
                    deny("LIVE_READINESS_MISMATCH")
            observe("ready", "/health/ready", validate_ready)
            observe("build_reconfirm", "/health/build",
                    lambda value: check_target_build(value, target, tree, payment_mode))
        except ValueError as exc:
            reason = str(exc)
            if reason in {"DIRECT_DEPLOY_LIVE_HTTP_401", "DIRECT_DEPLOY_LIVE_HTTP_403"}:
                emit("HOLD")
                break
        else:
            emit("PASS")
            return {"artifact_id": target["target_artifact_id"],
                    "build_instance_id": target["target_build_instance_id"],
                    "version": target["expected_display_version"],
                    "source_tree_sha256": tree, "managed_files": count,
                    "payment_mode": payment_mode}
        remaining = deadline - time.monotonic()
        if attempt + 1 == attempts or remaining <= 0:
            emit("HOLD")
            break
        delay = min(interval, remaining)
        emit("RETRY", delay)
        time.sleep(delay)
    deny("PUBLISHED_BUT_VPS_DEPLOYMENT_NOT_VERIFIED: " + reason)


def verify_staging_live(target, token, *, attempts=36):
    if not token:
        deny("STAGING_AUTH_REQUIRED")
    try:
        return verify_target_live(
            target, getter=lambda path: site_get(STAGING, path, token=token),
            payment_mode="test_unlock", attempts=attempts,
        )
    except ValueError as exc:
        deny("STAGING_NOT_VERIFIED: " + str(exc))


def verify_dual_site(target, token):
    if not token:
        deny("STAGING_AUTH_REQUIRED")
    production = verify_target_live(target)
    print("LIVE_DEEP_VERIFY_PASS", json.dumps(production), flush=True)
    staging = verify_staging_live(target, token)
    # The second site may take longer to start. Reconfirm production before
    # reporting a successful check of both sites.
    verify_target_live(target, attempts=1)
    print("DUAL_SITE_HEALTH_PASS",
          json.dumps({"production": production, "staging": staging}), flush=True)


def verify_dual_site_oidc(target):
    """Post-publication verification using short-lived Actions OIDC identity."""
    import stage_oidc_client
    production = verify_target_live(target)
    print("LIVE_DEEP_VERIFY_PASS", json.dumps(production), flush=True)
    staging = stage_oidc_client.verify_candidate(target)
    verify_target_live(target, attempts=1)
    print("DUAL_SITE_HEALTH_OIDC_PASS",
          json.dumps({"production": production, "staging": staging}), flush=True)


ADVANCE_REPO_ID = 1404145305
ADVANCE_OWNER_ID = 126347129
ADVANCE_RULESET = 27509866
ADVANCE_GATE_WORKFLOW = 421999342
ADVANCE_GATE_APP = 15368
ADVANCE_GATE_SECONDS = 120


def require_advance_protection(token):
    """No new authority: only the original owner outside Actions and original main rules."""
    if os.environ.get("GITHUB_ACTIONS") or os.environ.get("GITHUB_EVENT_PATH"):
        deny("ADVANCE_ACTIONS_CONTEXT_FORBIDDEN")
    actor = github("GET","/user",token)
    if actor.get("id") != ADVANCE_OWNER_ID or actor.get("login") != "momopuke":
        deny("ADVANCE_OWNER_REQUIRED")
    rule = github("GET",f"/rulesets/{ADVANCE_RULESET}",token)
    if (rule.get("id") != ADVANCE_RULESET or rule.get("source") != REPO or
            rule.get("target") != "branch" or rule.get("enforcement") != "active" or
            rule.get("bypass_actors") != [] or
            rule.get("conditions",{}).get("ref_name") != {"include":["refs/heads/main"],"exclude":[]}):
        deny("ADVANCE_ORIGINAL_PROTECTION_REQUIRED")
    rules = {x["type"]: x.get("parameters",{}) for x in rule.get("rules",[])}
    checks = rules.get("required_status_checks",{})
    if (not {"deletion","non_fast_forward","pull_request"} <= rules.keys() or
            "merge" not in rules["pull_request"].get("allowed_merge_methods",[]) or
            checks.get("strict_required_status_checks_policy") is not True or
            checks.get("do_not_enforce_on_create") is not False or
            {"context":"judun/release-gate","integration_id":ADVANCE_GATE_APP}
            not in checks.get("required_status_checks",[])):
        deny("ADVANCE_ORIGINAL_GATE_REQUIRED")


def advance_pr(request, expected, branch, token, *, review, before_merge,
               clock=time.monotonic, sleep=time.sleep):
    """Wait only for the original exact protected gate. Never rerun failed work."""
    url = request.get("pull_request","")
    match = re.fullmatch(r"https://github\.com/"+re.escape(REPO)+r"/pull/([1-9][0-9]*)",url)
    head = request.get("review_commit" if review else "candidate_commit")
    if not match or not isinstance(head,str) or not re.fullmatch("[a-f0-9]{40}",head):
        deny("ADVANCE_PR_REFERENCE")
    number = match.group(1)
    route = "/pulls/"+number
    pr = github("GET",route,token)
    base = pr.get("base",{}).get("sha")
    if (pr.get("number") != int(number) or pr.get("state") != "open" or
            pr.get("draft") is not False or pr.get("user",{}).get("id") != ADVANCE_OWNER_ID or
            pr.get("head",{}).get("repo",{}).get("id") != ADVANCE_REPO_ID or
            pr.get("base",{}).get("repo",{}).get("id") != ADVANCE_REPO_ID or
            pr.get("head",{}).get("sha") != head or pr.get("head",{}).get("ref") != branch or
            pr.get("base",{}).get("ref") != "main" or
            not isinstance(base,str) or not re.fullmatch("[a-f0-9]{40}",base) or
            pr.get("changed_files") != len(expected)):
        deny("ADVANCE_PR_IDENTITY")
    def unchanged():
        if github("GET","/git/ref/heads/main",token).get("object",{}).get("sha") != base:
            deny("ADVANCE_MAIN_CHANGED")
    unchanged()
    rows = github("GET",route+"/files?per_page=100",token)
    if (not isinstance(rows,list) or len(rows)!=len(expected) or
            {x.get("filename"):(x.get("status"),x.get("sha")) for x in rows} != expected):
        deny("ADVANCE_EXACT_PR_FILES_REQUIRED")
    deadline = clock()+ADVANCE_GATE_SECONDS
    while True:
        status = github("GET","/commits/"+head+"/status",token)
        if status.get("sha")!=head or status.get("repository",{}).get("id")!=ADVANCE_REPO_ID:
            deny("ADVANCE_GATE_STATUS_IDENTITY")
        gates = [x for x in status.get("statuses",[]) if x.get("context")=="judun/release-gate"]
        if len(gates)>1:
            deny("ADVANCE_GATE_STATUS_AMBIGUOUS")
        gate = gates[0] if gates else {}
        state = gate.get("state")
        if state in ("failure","error"):
            deny("ADVANCE_GATE_FAILED_NO_RETRY")
        if state=="success":
            expected_description = "Verified non-release PR" if review else "Verified signed release PR"
            link = re.fullmatch(r"https://github\.com/"+re.escape(REPO)+r"/actions/runs/([1-9][0-9]*)",
                                gate.get("target_url",""))
            if gate.get("description") != expected_description or not link:
                deny("ADVANCE_GATE_SCOPE")
            run = github("GET","/actions/runs/"+link.group(1),token)
            if (run.get("id")!=int(link.group(1)) or run.get("workflow_id")!=ADVANCE_GATE_WORKFLOW or
                    run.get("path")!=".github/workflows/release-pr-gate.yml" or
                    run.get("event")!="pull_request_target" or run.get("head_sha")!=head or
                    run.get("head_repository",{}).get("id")!=ADVANCE_REPO_ID or
                    run.get("repository",{}).get("id")!=ADVANCE_REPO_ID):
                deny("ADVANCE_GATE_RUN_IDENTITY")
            if run.get("status")=="completed":
                if run.get("conclusion")!="success":
                    deny("ADVANCE_GATE_RUN_FAILED")
                break
        elif state not in (None,"pending"):
            deny("ADVANCE_GATE_STATUS_UNKNOWN")
        remaining=deadline-clock()
        if remaining<=0:
            deny("ADVANCE_GATE_WAIT_HOLD")
        sleep(min(5,remaining))
    require_advance_protection(token)
    unchanged()
    before_merge(base)
    unchanged()
    # GitHub itself enforces the active no-bypass rules and exact head SHA.
    # A lost response is never a reason to repeat a write.
    try:
        merged=github("PUT",route+"/merge",token,{"sha":head,"merge_method":"merge"})
    except (ValueError,OSError,RuntimeError):
        deny("ADVANCE_MERGE_RESPONSE_UNKNOWN_RECONCILE")
    commit=merged.get("sha")
    if merged.get("merged") is not True or not isinstance(commit,str) or not re.fullmatch("[a-f0-9]{40}",commit):
        deny("ADVANCE_MERGE_NOT_VERIFIED_RECONCILE")
    return commit


def advance_signed_package(submit, manifest, signature, cms, parsed, review_pair, pubkey, token):
    """One owner invocation; keep the two protected PRs, remove the manual handoff."""
    import feature_gate_policy as policy
    require_advance_protection(token)
    request=submit()
    if request.get("state")=="SIGNED_CHANNEL_ALREADY_PUBLISHED_NOT_LIVE_VERIFIED":
        return request
    def verify_stage(base):
        verify_selected_review_candidate(parsed,pubkey,token,base)
    if request.get("state")=="REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL":
        review_paths=policy.paths(parsed)[2:]
        expected={p:("added",git_blob_oid(data)) for p,data in zip(review_paths,review_pair)}
        merged=advance_pr(request,expected,"ops/feature-review-"+parsed["expected_source_tree_sha256"],
                          token,review=True,before_merge=verify_stage)
        print("DIRECT_DEPLOY_REVIEW_PR_MERGED_NOT_RELEASE_APPROVAL",merged,flush=True)
        request=submit()  # Reconcile the same immutable signed package; never repeat the old PR.
        if request.get("state")=="SIGNED_CHANNEL_ALREADY_PUBLISHED_NOT_LIVE_VERIFIED":
            return request
        if request.get("state")=="REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL":
            deny("ADVANCE_REVIEW_NOT_REGISTERED_RECONCILE")
    expected={parsed["payload_path"]:("added",git_blob_oid(cms)),
              "channel/stable.json":("modified",git_blob_oid(manifest)),
              "channel/stable.json.sig.b64":("modified",git_blob_oid(signature))}
    branch="release/"+parsed["release_id"]+"-"+hashlib.sha256(manifest).hexdigest()[:24]
    def verify_formal(base):
        verify_stage(base)
        verify_registered_bundle_review(parsed,*review_pair,pubkey,token,base)
    merged=advance_pr(request,expected,branch,token,review=False,before_merge=verify_formal)
    return {"state":"SIGNED_RELEASE_PR_MERGED_NOT_LIVE_VERIFIED","merged_commit":merged,
            "pull_request":request["pull_request"]}


def run():
    ap = argparse.ArgumentParser(description="JUDUN one-command signed channel publisher")
    for name in ("manifest", "signature", "payload"):
        ap.add_argument("--" + name, type=Path)
    ap.add_argument("--public-key",required=True,type=Path)
    ap.add_argument("--signed-package",type=Path,help="Existing private six-file signed ZIP")
    ap.add_argument("--package-sha",help="Exact original ZIP SHA-256")
    ap.add_argument("--connector-export",type=Path,help="With --check-package: export only five verified Git-bound byte streams, no network")
    ap.add_argument("--expected-base-artifact", required=True)
    ap.add_argument("--expected-source-tree-sha256", required=True)
    ap.add_argument("--candidate-acceptance", type=Path,
                    help="Private candidate QA receipt required for a new publication")
    operation = ap.add_mutually_exclusive_group()
    operation.add_argument("--publish", action="store_true",
                           help="Open a signed release PR without merging or deploying")
    operation.add_argument("--submit",action="store_true",
                           help="Signed ZIP only: open/reuse independent review PR first, then formal PR after merge")
    operation.add_argument("--verify-published", action="store_true",
                           help="Read back a previously published signed channel and check the VPS")
    operation.add_argument("--check-package",action="store_true",
                           help="Offline original signed ZIP check only; not live QA or publication")
    ap.add_argument("--advance",action="store_true",
                    help="With --submit only: original owner waits for and merges exact protected PRs; not live acceptance")
    a = ap.parse_args()
    if a.connector_export and not (a.check_package and a.signed_package):
        ap.error("--connector-export requires --check-package with original signed ZIP")
    if a.advance and not (a.submit and a.signed_package):
        ap.error("--advance requires --submit with original signed ZIP")
    if a.signed_package:
        if any((a.manifest,a.signature,a.payload,a.candidate_acceptance)) or not a.package_sha:
            ap.error("Signed ZIP requires --package-sha and cannot mix separate input files")
        if a.verify_published:
            ap.error("Use --check-package or --publish with signed ZIP; explicit live readback uses original mode")
    elif a.package_sha or a.check_package or a.submit or not all((a.manifest,a.signature,a.payload)):
        ap.error("Supply either all original separate files or the signed ZIP")
    try:
        if not HEX64.fullmatch(a.expected_source_tree_sha256):
            deny("EXPECTED_TREE_SHA_REQUIRED")
        if hashlib.sha256(load(a.public_key, 4096)).hexdigest() != RELEASE_KEY_SHA256:
            deny("PINNED_RELEASE_KEY_MISMATCH")
        bundle_review = None
        if a.signed_package:
            manifest,sig,cms,parsed,review,review_sig=read_signed_bundle(a.signed_package,a.package_sha,a.public_key)
            bundle_review=(review,review_sig)
            print("SIGNED_PACKAGE_DOCUMENTS_VERIFIED_NOT_LIVE_QA",flush=True)
        else:
            manifest = load(a.manifest, 8192)
            sig = load(a.signature, 1024)
            cms = load(a.payload, 30000000)
            parsed = parse_signed_manifest(manifest, sig, cms, a.public_key)
        if parsed["base_artifact_id"] != a.expected_base_artifact:
            deny("EXPECTED_BASE_ARTIFACT")
        expected_target_integrity(parsed)
        if a.check_package:
            if a.connector_export:
                export_connector_package(a.connector_export,a.package_sha,manifest,sig,cms,parsed,*bundle_review)
                print("CONNECTOR_EXPORT_CREATED_NOT_PUBLICATION",flush=True)
            return 0
        if a.publish and not a.candidate_acceptance and bundle_review is None:
            deny("CANDIDATE_ACCEPTANCE_FILE_REQUIRED")
        if bundle_review is not None:
            pass  # Already checked exact private receipt and original review signature above.
        elif a.candidate_acceptance:
            check_candidate_receipt(parsed, load(a.candidate_acceptance, 32768))
            print("CANDIDATE_ACCEPTANCE_IDENTITY_PASS", flush=True)
        elif not a.verify_published and expected_candidate_receipt(parsed, allow_v189=True):
            # Historical v189 is the only allowed no-receipt case. For a
            # new *publication* the full private acceptance bytes are mandatory.
            # Verifying an already signed, protected public channel must not
            # require the private receipt to be redistributed to the CI runner.
            deny("CANDIDATE_ACCEPTANCE_FILE_REQUIRED")
        if a.verify_published:
            verified_commit = verify_published_channel(
                manifest, sig, cms, parsed, a.public_key,
                os.environ.get("GITHUB_TOKEN", ""))
            print("DIRECT_DEPLOY_SIGNED_CHANNEL_RECOVERED", verified_commit, flush=True)
            verify_dual_site_oidc(parsed)
            print("PAYMENT_AND_REPORT_PDF_E2E_STILL_REQUIRED")
            return 0
        def check():
            check_live(live_get("/health/build"),
                       live_get("/health/artifact?deep=true"),
                       parsed["base_artifact_id"], a.expected_source_tree_sha256)
            ready = live_get("/health/ready")
            if (ready.get("status") != "ready"
                    or ready.get("version") != parsed["base_artifact_id"].split("-")[1]):
                deny("LIVE_BASE_READINESS_MISMATCH")
        if not (a.publish or a.submit):
            check()
            print("DIRECT_DEPLOY_SIGNED_PREFLIGHT_PASS; NO_PUBLICATION")
            return 0
        token = os.environ.get("GITHUB_TOKEN", "")
        if not token:
            deny("GITHUB_TOKEN_ENV_REQUIRED")
        # Publishing a reviewable PR is NOT a deployment authorization.
        # The protected trusted-base judun/release-gate MUST verify exact
        # candidate staging using GitHub OIDC before any merge is possible.
        # A Sites-wide SIWC bypass token is not needed in the private builder.
        print("STAGING_PROOF_REQUIRED_BY_PROTECTED_PR_GATE", flush=True)
        opts = {"bundle_review":bundle_review} if bundle_review is not None else {}
        if a.submit:
            opts["submit_review"]=True
        def submit():
            return publish_atomic(manifest,sig,cms,parsed,a.public_key,token,check,**opts)
        if a.advance:
            request=advance_signed_package(submit,manifest,sig,cms,parsed,bundle_review,a.public_key,token)
        else:
            request=submit()
        if request.get("state") == "SIGNED_RELEASE_PR_MERGED_NOT_LIVE_VERIFIED":
            print("DIRECT_DEPLOY_SIGNED_RELEASE_PR_MERGED_NOT_LIVE_VERIFIED",json.dumps(request),flush=True)
        elif request.get("state") == "SIGNED_CHANNEL_ALREADY_PUBLISHED_NOT_LIVE_VERIFIED":
            print("DIRECT_DEPLOY_SIGNED_CHANNEL_ALREADY_PUBLISHED_NOT_LIVE_VERIFIED", json.dumps(request), flush=True)
        elif request.get("state")=="REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL":
            print("DIRECT_DEPLOY_REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL",json.dumps(request),flush=True)
        else:
            print("DIRECT_DEPLOY_RELEASE_PR_OPENED_NOT_DEPLOYED", json.dumps(request), flush=True)
        return 0
    except (ValueError, KeyError, TypeError, OSError, BadZipFile, RuntimeError) as exc:
        msg = str(exc)
        print(msg if msg.startswith("DIRECT_DEPLOY_") else "DIRECT_DEPLOY_BLOCKED")
        return 2


if __name__ == "__main__":
    raise SystemExit(run())

