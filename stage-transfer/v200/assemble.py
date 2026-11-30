import base64, hashlib, json, os, subprocess
from pathlib import Path
root = Path.cwd()
src = root / "stage-transfer/v200"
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
require(m["schema"] == "judun.staging-deploy.v1" and m["base_snapshot"] == "JUDUN-1.2.198-QUOTA-RECOVERY-20261130-cfb294badd93cc0206b7ecb0c5b8beeb9c1ec1242af65e8442074619d1e322ef", "BASE")
require(m["target"] == {"version":"1.2.200","artifact_id":"JUDUN-1.2.200-PROVIDER-PRICE-RECOVERY-V5-20261130","build_instance_id":"1.2.200-PROVIDER-PRICE-RECOVERY-V5-20261130","source_tree_sha256":"ac4e877b7306c146227b0a53477714d201bb09c60d4fb29ddcaedd40c494eff7","file_count":98}, "TARGET")
require(m["zip_sha256"] == "cd8bace62480f138a4fe5abc42a99608b112e690d4de7c01560cae341ab21371", "ZIP")
names = [f"chunk-{i:02d}" for i in range(46)]
require(sorted(p.name for p in src.glob("chunk-*")) == names, "CHUNK_SET")
h=hashlib.sha256()
n=0
with (dst / "candidate.cms").open("xb") as out:
    for i,name in enumerate(names):
        p=src/name
        require(p.is_file() and not p.is_symlink(), "CHUNK")
        b=p.read_bytes()
        require(len(b)==(512644 if i==45 else 768000), "SIZE")
        out.write(b)
        h.update(b)
        n+=len(b)
require(n==35072644 and h.hexdigest()==m["cms_sha256"]=="e733b92fb6cf991c0d9f4c2dce0e5547d2f0fdad37649a38b90cd32452c3f223", "CMS_SHA")
(dst / "candidate.json.sig.b64").write_bytes(sigtext)
print("JUDUN_V200_ASSEMBLY_AND_ORIGINAL_ED25519_PASS")
