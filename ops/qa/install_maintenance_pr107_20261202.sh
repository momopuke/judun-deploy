#!/bin/bash
# REVIEW ONLY: execute on original authorized VPS only after exact PR107 independent approval.
# No service restart, no product build, no QA POST, no production release.
set -Eeuo pipefail
umask 077
[ "$(id -u)" = 0 ] || { echo 'HOLD:ROOT_REQUIRED'; exit 1; }
D=$(mktemp -d /root/judun-maintenance-pr107.XXXXXXXX)
trap 'rm -rf -- "$D"' EXIT
REV=d7e2e3316f1c6bf25cf4651614a23bf4e7914036
SHA=93fab9b2c57ce7ff34da63132c10402aba392e5a5d293e816e74c09b69d7b91f
if [ "${1:-}" = '--verify-only' ] && [ "$#" = 2 ]; then
    cp -- "$2" "$D/bundle.b64"
    mode=verify
elif [ "$#" = 0 ]; then
    curl --fail --silent --show-error --proto '=https' --tlsv1.2 --noproxy '*' \
        --connect-timeout 8 --max-time 45 --max-filesize 32768 --retry 2 \
        "https://raw.githubusercontent.com/momopuke/judun-deploy/$REV/p3/maintenance_feature_diagnostic_bundle.b64" \
        -o "$D/bundle.b64"
    mode=install
else
    echo 'HOLD:INVALID_OPERATOR_ARGUMENTS'; exit 1
fi
printf '%s  %s\n' "$SHA" "$D/bundle.b64" | sha256sum -c -
python3 -I -B - "$D" <<'PY'
import os, sys, pathlib, stat, hashlib, base64, io, tarfile
root=pathlib.Path(sys.argv[1])
expected={'maintenance_gate.py','maintenance_transport.py','receipt_git_transport.py','maintenance_oidc_receipt.py','host_adapter.py','maintenance_post.py','feature_extract_diagnostic.py','generation_install.py','test_feature_extract_diagnostic.py','test_scope_delta.py','test_generation_install.py'}

def need(v,c):
    if not v:raise SystemExit('HOLD:'+c)
need(os.geteuid()==0 and root.is_absolute() and root.resolve()==root,'ROOT_PATH')
for p in (root,*root.parents):
    s=p.lstat();need(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022,'ROOT_ANCESTRY')
need(stat.S_IMODE(root.stat().st_mode)==0o700,'ROOT_MODE')
raw=(root/'bundle.b64').read_bytes()
need(0<len(raw)<=32768 and hashlib.sha256(raw).hexdigest()=='93fab9b2c57ce7ff34da63132c10402aba392e5a5d293e816e74c09b69d7b91f','ENCODED_PIN')
blob=base64.b64decode(b''.join(raw.split()),validate=True)
need(0<len(blob)<=32768 and hashlib.sha256(blob).hexdigest()=='5324a4669f66e9709f7010a45dcc21f53ac0fc68de580ec71003353e5dc4810b','GZIP_PIN')
with tarfile.open(fileobj=io.BytesIO(blob),mode='r:gz') as z:
    entries=z.getmembers();need(len(entries)==len(expected) and {m.name for m in entries}==expected,'MEMBERS')
    need(all(m.isfile() and 0<m.size<=32768 and pathlib.Path(m.name).name==m.name for m in entries),'MEMBER_TYPE')
    data={m.name:z.extractfile(m).read() for m in entries}
    need(all(len(data[m.name])==m.size for m in entries),'MEMBER_SIZE')
    for name,b in data.items():compile(b,name,'exec')
    for name,b in data.items():
        if name.startswith('test_'):continue
        fd=os.open(root/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'wb') as f:f.write(b);f.flush();os.fsync(f.fileno())
        need((root/name).read_bytes()==b,'MEMBER_READBACK')
print('PR107_PINNED_BUNDLE_AND_8_RUNTIME_FILES_VERIFIED',flush=True)
PY
if [ "$mode" = verify ]; then
    echo 'VERIFY_ONLY_NO_INSTALL_NO_HOST_CHANGE'
else
    python3 -I -B "$D/generation_install.py"
fi
