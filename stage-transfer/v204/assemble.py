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
require(m["schema"] == "judun.staging-deploy.v1" and m["base_snapshot"] == "JUDUN-1.2.203-QUOTE-EVIDENCE-CONSISTENCY-20261203-9a6ea9ec57cfeed898ff904fb98e6c4809050517f1ce408e80b6e881d0e7299d", "BASE")
require(m["target"] == {"version":"1.2.204","artifact_id":"JUDUN-1.2.204-CONFIRMED-SOURCE-PAID-READABILITY-20261204","build_instance_id":"1.2.204-CONFIRMED-SOURCE-PAID-READABILITY-20261204","source_tree_sha256":"086894300bd7974ae1504808ca1d0e892ab1e0b27c628e7fe8397db4c2444bfc","file_count":98}, "TARGET")
require(m["zip_sha256"] == "60edbef8071dde1e95dc22b7985d3d394939e2e21d9f4e1423e8fbe3972a75b6", "ZIP")
names = [f"chunk-{i:02d}" for i in range(46)]
require(sorted(p.name for p in src.glob("chunk-*")) == names, "CHUNK_SET")
h=hashlib.sha256()
n=0
with (dst / "candidate.cms").open("xb") as out:
    for i,name in enumerate(names):
        p=src/name
        require(p.is_file() and not p.is_symlink(), "CHUNK")
        b=p.read_bytes()
        require(len(b)==(540740 if i==45 else 768000), "SIZE")
        out.write(b)
        h.update(b)
        n+=len(b)
require(n==35100740 and h.hexdigest()==m["cms_sha256"]=="d96bdf17b74c5ea8c0460052761294c127fa323f6c86a020984f6248b7641adf", "CMS_SHA")
(dst / "candidate.json.sig.b64").write_bytes(sigtext)
print("JUDUN_V204_ASSEMBLY_AND_ORIGINAL_ED25519_PASS")
