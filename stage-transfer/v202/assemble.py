import base64, hashlib, json, os, subprocess
from pathlib import Path
root = Path.cwd()
src = root / "stage-transfer/v202"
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
require(m["schema"] == "judun.staging-deploy.v1" and m["base_snapshot"] == "JUDUN-1.2.201-CORE-PREVIEW-RECOVERY-R6-20261130-bf9c9f2baf2bc5a8488678863c4ed37e91ece12eb86ac4637acca2c970403290", "BASE")
require(m["target"] == {"version":"1.2.202","artifact_id":"JUDUN-1.2.202-STRUCTURED-CSV-CONSERVATIVE-20261202","build_instance_id":"1.2.202-STRUCTURED-CSV-CONSERVATIVE-20261202","source_tree_sha256":"6a80a58f57095be549442c4452229004170774ac961ec57cb8fb15113ad0f801","file_count":98}, "TARGET")
require(m["zip_sha256"] == "bf1d455fff9ab1081aecc4e1a4f54bef09a6cf6117589afe351900d707354a5b", "ZIP")
names = [f"chunk-{i:02d}" for i in range(46)]
require(sorted(p.name for p in src.glob("chunk-*")) == names, "CHUNK_SET")
h=hashlib.sha256()
n=0
with (dst / "candidate.cms").open("xb") as out:
    for i,name in enumerate(names):
        p=src/name
        require(p.is_file() and not p.is_symlink(), "CHUNK")
        b=p.read_bytes()
        require(len(b)==(518740 if i==45 else 768000), "SIZE")
        out.write(b)
        h.update(b)
        n+=len(b)
require(n==35078740 and h.hexdigest()==m["cms_sha256"]=="681ec784354f9ea9c2fcc2d05ff39ac03ac7d505a8b042f7a3f4e2d4804b284a", "CMS_SHA")
(dst / "candidate.json.sig.b64").write_bytes(sigtext)
print("JUDUN_V202_ASSEMBLY_AND_ORIGINAL_ED25519_PASS")
