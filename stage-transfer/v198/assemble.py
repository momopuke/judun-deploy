import base64, hashlib, json, os, subprocess
from pathlib import Path
root = Path.cwd()
src = root / "stage-transfer/v198"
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
require(m["schema"] == "judun.staging-deploy.v1" and m["base_snapshot"] == "JUDUN-1.2.197-CORE-PREVIEW-TIMEOUT-RECOVERY-20261128-3ce58d45734dd0681903413f3b8639747215d4007573c2c24a50a0f3a50f9172", "BASE")
require(m["target"] == {"version":"1.2.198","artifact_id":"JUDUN-1.2.198-QUOTA-RECOVERY-20261130","build_instance_id":"1.2.198-QUOTA-RECOVERY-20261130","source_tree_sha256":"cfb294badd93cc0206b7ecb0c5b8beeb9c1ec1242af65e8442074619d1e322ef","file_count":98}, "TARGET")
require(m["zip_sha256"] == "2ff19888a08537d2c99f33b48076005a0e98067898c1f17000c05eab7d5ead3f", "ZIP")
names = [f"chunk-{i:02d}" for i in range(46)]
require(sorted(p.name for p in src.glob("chunk-*")) == names, "CHUNK_SET")
h=hashlib.sha256()
n=0
with (dst / "candidate.cms").open("xb") as out:
    for i,name in enumerate(names):
        p=src/name
        require(p.is_file() and not p.is_symlink(), "CHUNK")
        b=p.read_bytes()
        require(len(b)==(510788 if i==45 else 768000), "SIZE")
        out.write(b)
        h.update(b)
        n+=len(b)
require(n==35070788 and h.hexdigest()==m["cms_sha256"]=="2ecafe4b1fc0237514c2456306862e14d4199ebc21fbe407fc5daba7590f781d", "CMS_SHA")
(dst / "candidate.json.sig.b64").write_bytes(sigtext)
print("JUDUN_V198_ASSEMBLY_AND_ORIGINAL_ED25519_PASS")
