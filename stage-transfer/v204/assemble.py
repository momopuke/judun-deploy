import base64, hashlib, json, os, subprocess
from pathlib import Path
root = Path.cwd()
src = root / "stage-transfer/v204"
dst = Path(os.environ["RUNNER_TEMP"])
def require(ok, code):
    if not ok:
        raise RuntimeError(code)
pub = root / "keys/release_signing_public.pem"
require(hashlib.sha256(pub.read_bytes()).hexdigest() == "17c8b563d224568447c3af1db57c8bb9ce51dbeac6c21371e909bc3a5635a8db", "KEY_PIN")
manifest = (src / "candidate.json").read_bytes()
sigtext = (src / "candidate.json.sig.b64").read_bytes()
sig = base64.b64decode(sigtext.strip(), validate=True)
require(len(sig) == 64, "SIG_SIZE")
(dst / "candidate.json").write_bytes(manifest)
(dst / "signature.bin").write_bytes(sig)
subprocess.run(["openssl","pkeyutl","-verify","-pubin","-inkey",str(pub),"-rawin","-in",str(dst / "candidate.json"),"-sigfile",str(dst / "signature.bin")],check=True,timeout=20)
m = json.loads(manifest)
require(m["schema"] == "judun.staging-deploy.v1" and m["base_snapshot"] == "JUDUN-1.2.204-SCORE-NOTICE-R1-20261205-a26206cfe529fc73a133db972a409efd236d3bc8d3165a94005c1033d0959529", "BASE")
require(m["target"] == {"version":"1.2.204","artifact_id":"JUDUN-1.2.204-PREVIEW-PERFORMANCE-R3-20261205","build_instance_id":"1.2.204-PREVIEW-PERFORMANCE-R3-20261205","source_tree_sha256":"34962f3fdf40cdfca8379e2f34ac6e7f2dc0dfe4d94393c4d42961bfaf981625","file_count":98}, "TARGET")
require(m["zip_sha256"] == "6e24233008da39d67828fcc6fdd6e0e9a5efdc116d5dcd52fc7df7a7e8b2c90f", "ZIP")
names = [f"chunk-{i:02d}" for i in range(46)]
require(sorted(p.name for p in src.glob("chunk-*")) == names, "CHUNK_SET")
h=hashlib.sha256()
n=0
with (dst / "candidate.cms").open("xb") as out:
    for i,name in enumerate(names):
        p=src/name
        require(p.is_file() and not p.is_symlink(), "CHUNK")
        b=p.read_bytes()
        require(len(b)==(541284 if i==45 else 768000), "SIZE")
        out.write(b)
        h.update(b)
        n+=len(b)
require(n==35101284 and h.hexdigest()==m["cms_sha256"]=="03eaf01c7e7f6eb3a2813b309bce4117ff49ed20a2a62dc46be38eaacfe9017d", "CMS_SHA")
(dst / "candidate.json.sig.b64").write_bytes(sigtext)
print("JUDUN_V204_ASSEMBLY_AND_ORIGINAL_ED25519_PASS")
