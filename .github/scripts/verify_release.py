"""Check the signed package or confirm its deployment over HTTPS."""

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "p3"))

from direct_deploy_publish import (
    PAYLOAD_PATH,
    RELEASE_KEY_SHA256,
    deny,
    expected_candidate_receipt,
    expected_target_integrity,
    load,
    parse_signed_manifest,
    verify_dual_site,
    verify_target_live,
)


def verify_package():
    raw = load(ROOT / "channel/stable.json", 8192)
    manifest = json.loads(raw)
    path = manifest.get("payload_path") if isinstance(manifest, dict) else None
    if not isinstance(path, str) or not PAYLOAD_PATH.fullmatch(path):
        deny("SIGNED_PAYLOAD_PATH_INVALID")
    key = ROOT / "keys/release_signing_public.pem"
    if hashlib.sha256(load(key, 4096)).hexdigest() != RELEASE_KEY_SHA256:
        deny("PINNED_RELEASE_KEY_MISMATCH")
    target = parse_signed_manifest(
        raw,
        load(ROOT / "channel/stable.json.sig.b64", 1024),
        load(ROOT / path, 30000000),
        key,
    )
    expected_target_integrity(target)
    expected_candidate_receipt(target, allow_v189=True)
    print("SIGNED_RELEASE_PASS", target["release_id"], flush=True)
    return target


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("package", "live", "dual"))
    smoke = parser.add_mutually_exclusive_group()
    smoke.add_argument("--full-smoke", action="store_true")
    smoke.add_argument("--basic-smoke", action="store_true")
    args = parser.parse_args()
    if (args.full_smoke or args.basic_smoke) and args.mode != "live":
        parser.error("smoke requires live mode")
    try:
        started = time.monotonic()
        target = verify_package()
        if args.mode == "package":
            return 0
        if args.mode == "dual":
            verify_dual_site(target, os.environ.get("JUDUN_STAGE_AUTH_TOKEN"))
        else:
            print("SIGNED_PACKAGE_TIMING", json.dumps({
                "elapsed_ms": round((time.monotonic() - started) * 1000)
            }, sort_keys=True), flush=True)
            verified = verify_target_live(target, timing=lambda item: print(
                "LIVE_VERIFY_TIMING", json.dumps(item, sort_keys=True), flush=True))
            print("LIVE_DEEP_VERIFY_PASS", json.dumps(verified), flush=True)
            # The verifier already checked both build reads, including manifest_status.
            identity = {key: verified[key] for key in
                        ("artifact_id", "build_instance_id", "source_tree_sha256")}
            identity.update(version=verified["version"].removeprefix("v"), manifest_status="ok")
            print("LIVE_SOURCE_IDENTITY", json.dumps(identity, ensure_ascii=False, sort_keys=True), flush=True)
            if args.full_smoke or args.basic_smoke:
                from live_smoke import run_smoke
                run_smoke(target, verified, full=args.full_smoke)
        return 0
    except (ValueError, OSError) as exc:
        message = str(exc)
        print(message if message.startswith("DIRECT_DEPLOY_") else "RELEASE_VERIFICATION_FAILED",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
