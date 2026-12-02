set -Eeuo pipefail
umask 077
F=$(mktemp)
trap 'rm -f "$F"' EXIT
curl -fsSL --retry 2 --max-time 40 \
  'https://raw.githubusercontent.com/momopuke/judun-deploy/cdb1ad0ec228735ba213ae705585b58818bf9dc0/ops/qa/stage_business_admission_probe.py' -o "$F"
printf '%s  %s\n' cd80ace603a723889bf701ae04abcda3f462ade54ca0b13d80f1294aae9376aa "$F" | sha256sum -c -
timeout 100s python3 -I -B - "$F" <<'PY'
import hashlib, os, stat, subprocess, sys, types, json
from pathlib import Path
p = Path(sys.argv[1]); raw = p.read_bytes()
if hashlib.sha256(raw).hexdigest() != 'cd80ace603a723889bf701ae04abcda3f462ade54ca0b13d80f1294aae9376aa':
    raise SystemExit('HOLD:PROBE_PIN')
s = raw.decode('utf-8')
for old,new,n in [
 ('JUDUN-1.2.200-PROVIDER-PRICE-RECOVERY-V5-20261130','JUDUN-1.2.201-CORE-PREVIEW-RECOVERY-R6-20261130',1),
 ('ac4e877b7306c146227b0a53477714d201bb09c60d4fb29ddcaedd40c494eff7','bf9c9f2baf2bc5a8488678863c4ed37e91ece12eb86ac4637acca2c970403290',1),
 ("'1.2.200'","'1.2.201'",2),
 ('        with redirect_stdout(io.StringIO()):','        check_live_base()\n        with redirect_stdout(io.StringIO()):',1),
]:
    if s.count(old)!=n: raise SystemExit('HOLD:PROBE_LAYOUT')
    s=s.replace(old,new)
def check_live_base():
    root=Path('/srv/judun-staging'); f=root/'staging_release.py'
    fd=os.open(f,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as h:
        st=os.fstat(h.fileno())
        if not(stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_mode&0o022==0 and 0<st.st_size<=262144):
            raise RuntimeError('UNSAFE_LAUNCHER')
        data=h.read(262145)
    if hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()!='3cc8edca2246a13b94d70f8bf9237ed558bd6815':
        raise RuntimeError('LAUNCHER_PIN')
    mod=types.ModuleType('_judun_preflight_launcher'); mod.__file__=str(f);sys.modules[mod.__name__]=mod
    exec(compile(data,str(f),'exec'),mod.__dict__)
    mod.enforce_service(root)
    current=mod.verify_snapshot(mod.selection(root))
    if (current.version,current.artifact_id,current.build_instance_id,current.source_tree_sha256,current.file_count)!=('1.2.201','JUDUN-1.2.201-CORE-PREVIEW-RECOVERY-R6-20261130','1.2.201-CORE-PREVIEW-RECOVERY-R6-20261130','bf9c9f2baf2bc5a8488678863c4ed37e91ece12eb86ac4637acca2c970403290',98):
        raise RuntimeError('BASE_IDENTITY')
    mod.check_running(current,timeout=15)
    for unit in ('judun-staging-pull.timer','judun-staging-isolated.service','judun-autodeploy.timer'):
        subprocess.run(['systemctl','is-active','--quiet',unit],check=True,timeout=5)
ns={'__name__':'judun_admission_preflight','__file__':str(p),'check_live_base':check_live_base}
exec(compile(s,str(p),'exec'),ns)
try:
    checks=ns['host_probe']()
except Exception as e:
    reason=str(e) if type(e) is ns['Hold'] else type(e).__name__
    print(json.dumps({'status':'V202_PRE_STAGE_HOLD','reason':reason,'release_approval':False}));raise SystemExit(2) from None
print(json.dumps({'status':'V202_PRE_STAGE_HOST_PASS','base':'1.2.201','deep_files':98,'checks':checks,'release_approval':False}))
PY
