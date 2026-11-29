#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]]
D=$(mktemp -d)
trap 'rm -rf -- "$D"' EXIT
REV=d19649a5b15a6f2a8c13ed609bb6347ee83da3d1
curl -fsSL --proto '=https' --tlsv1.2 --retry 2 --max-time 45 \
 "https://raw.githubusercontent.com/momopuke/judun-deploy/$REV/ops/qa/receipt_recovery_condition.py" -o "$D/condition.py"
echo "dd92b38ec387172bae8a7f6bd4fe2a278e17fddb636b8ef8dc6732b21b031638  $D/condition.py" | sha256sum -c -
/usr/bin/python3 -I -B - "$D/condition.py" <<'PY'
import hashlib, json, os, stat, subprocess, sys, tempfile, fcntl
from contextlib import ExitStack
from pathlib import Path
ROOT=Path('/opt/judun-stage-qa-auto')
STAGE=Path('/srv/judun-staging'); PULL=Path('/var/lib/judun-staging-pull'); STATE=Path('/var/lib/judun-stage-native-qa-auto'); RECEIPTS=Path('/var/lib/judun-stage-business-qa')
G=Path('/srv/judun-stage-health-oidc'); EXPORT=G/'qa-summary/receipt.json'
QA='judun-stage-native-qa-auto.service'; TIMER='judun-staging-pull.timer'; SERVICE='judun-staging-pull.service'
DROP=Path('/etc/systemd/system')/(QA+'.d')/'96-receipt-recovery.conf'; TOOL=ROOT/'receipt_recovery_condition.py'
NEW='dd92b38ec387172bae8a7f6bd4fe2a278e17fddb636b8ef8dc6732b21b031638'
TREE='3ce58d45734dd0681903413f3b8639747215d4007573c2c24a50a0f3a50f9172'; RECEIPT_SHA='7c8040abd84f4a2a2a3a119aff32997e4c986f9dd0ad2656dca0d20848fb71fc'
DROP_BYTES=b'[Service]\nExecCondition=\nExecCondition=/usr/bin/python3 -I -B /opt/judun-stage-qa-auto/receipt_recovery_condition.py\n'
def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def run(*args,timeout=30):
    return subprocess.check_output(args,text=True,timeout=timeout,stderr=subprocess.STDOUT)
def prop(unit,p): return run('systemctl','show',unit,'-p',p,'--value').strip()
def active(unit): return prop(unit,'ActiveState')=='active'
def safe_dir(p,private=False):
    s=p.lstat(); need(p.resolve()==p and stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not s.st_mode&(0o077 if private else 0o022),'UNSAFE_DIR')
def read(p,private=True):
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
        s=os.fstat(f.fileno()); need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&(0o077 if private else 0o022),'UNSAFE_FILE'); raw=f.read(1048577)
    need(0<len(raw)<=1048576,'FILE_SIZE'); return raw
def sha(b): return hashlib.sha256(b).hexdigest()
def syncdir(p):
    fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)
def put(p,b,mode):
    fd,tmp=tempfile.mkstemp(prefix='.receipt-recovery-',dir=p.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(),mode); f.write(b); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,p); syncdir(p.parent)
    finally:
        if os.path.lexists(tmp): os.unlink(tmp)
def locks():
    stack=ExitStack()
    try:
        for p in (PULL/'.lock',STAGE/'.lock'):
            fd=os.open(p,os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK); stack.callback(os.close,fd)
            s=os.fstat(fd); need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&0o077,'UNSAFE_LOCK'); fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return stack
    except BaseException: stack.close(); raise
def idle():
    for u in (QA,SERVICE): need(prop(u,'ActiveState') in ('inactive','failed'),'UNIT_BUSY')
    jobs=run('systemctl','list-jobs','--no-legend','--plain'); need(not any(u in line.split() for line in jobs.splitlines() for u in (QA,SERVICE)),'UNIT_JOB_PENDING')
def identity(): return run('systemctl','show','advisor.service','judun-staging-isolated.service','-p','MainPID','-p','InvocationID')
def snapshot():
    need(not os.path.lexists(STAGE/'.switch-pending.json'),'SWITCH_PENDING')
    link=os.readlink(STAGE/'current'); need(link.endswith('-'+TREE),'UNEXPECTED_TEST_SNAPSHOT'); mark=STATE/(sha(link.encode())+'.json'); receipt=RECEIPTS/(TREE+'.receipt.json'); m=read(mark); r=read(receipt)
    d=json.loads(m); need(d==dict(status='PASS',artifact=link.removeprefix('releases/').removesuffix('-'+TREE),tree=TREE,receipt_sha256=RECEIPT_SHA) and sha(r)==RECEIPT_SHA,'NATIVE_RECEIPT_NOT_EXACT_PASS')
    return link,m,r
for p,private in ((ROOT,True),(STAGE,False),(PULL,True),(STATE,True),(RECEIPTS,True),(G,False),(EXPORT.parent,False),(DROP.parent,False)): safe_dir(p,private)
for p,pin,private in ((ROOT/'auto.py','452ed674c51edf848c7bd4b90c2a5e0be318baa115487cdac4f4804728aeb108',True),(G/'qa_receipt_summary.py','b2443e0590b028e0efef9f8494e146bbf6d3f697507fc7c254f57efc22c866e7',False),(ROOT/'native_qa_preflight_service.py','',True)):
    raw=read(p,private)
    if pin: need(sha(raw)==pin,'ORIGINAL_PIN')
    else: need(hashlib.sha1(('blob '+str(len(raw))+'\0').encode()+raw).hexdigest()=='8f83490923e5b7ce5e58b914d299b894eac12ef1','PREFLIGHT_SERVICE_PIN')
new=read(Path(sys.argv[1])); need(sha(new)==NEW,'NEW_PIN')
compile(new,'condition.py','exec')
need(active(TIMER) and active('judun-staging-isolated.service') and active('advisor.service'),'BASELINE_NOT_ACTIVE')
need(QA in prop(SERVICE,'OnSuccess').split(),'ORIGINAL_EVENT_MISSING')
need(prop(QA,'ProtectSystem')=='strict' and prop(QA,'NoNewPrivileges')=='yes','SANDBOX_CHANGED')
need('native_qa_preflight_service.py' in prop(QA,'ExecStart') and 'qa_receipt_summary.py' in prop(QA,'ExecStartPost'),'ORIGINAL_QA_ENTRY_CHANGED')
need(str(EXPORT.parent) in prop(QA,'ReadWritePaths').split(),'EXPORT_NOT_WRITABLE_IN_UNIT')
condition=prop(QA,'ExecCondition'); need(condition.count('path=')==1 and ('/opt/judun-stage-qa-auto/auto.py --needs-run' in condition or str(TOOL) in condition),'UNEXPECTED_CONDITION')
if os.path.lexists(TOOL): need(read(TOOL)==new,'TOOL_CONFLICT')
if os.path.lexists(DROP): need(read(DROP,False)==DROP_BYTES,'DROP_CONFLICT')
paused=False; added_tool=False; added_drop=False; injected=False; committed=False; old=None; before=None
try:
    paused=True; run('systemctl','stop',TIMER)
    with locks():
        idle(); before=snapshot(); proc=identity()
        # Preserve and compare the exact original derived summary using its pinned validator.
        summary={ '__name__':'pinned_summary' }; exec(compile(read(G/'qa_receipt_summary.py',False),'summary.py','exec'),summary)
        expected=summary['summarize'](before[0],summary['strict'](before[1]),before[2])
        old=read(EXPORT,False); need(summary['strict'](old)==expected,'CURRENT_SUMMARY_NOT_EXACT_PASS')
        if not os.path.lexists(TOOL): put(TOOL,new,0o700); added_tool=True
        if not os.path.lexists(DROP): put(DROP,DROP_BYTES,0o644); added_drop=True
        run('systemd-analyze','verify',QA,timeout=60); run('systemctl','daemon-reload',timeout=60)
        need(str(TOOL) in prop(QA,'ExecCondition') and prop(QA,'ExecCondition').count('path=')==1,'NEW_CONDITION_NOT_EFFECTIVE')
        need('native_qa_preflight_service.py' in prop(QA,'ExecStart') and 'qa_receipt_summary.py' in prop(QA,'ExecStartPost'),'ORIGINAL_QA_ENTRY_CHANGED')
        need(snapshot()==before and identity()==proc,'BASELINE_CHANGED')
        j=run('journalctl','-u',QA,'-n','1','--show-cursor','--no-pager','-o','cat'); need('-- cursor: ' in j,'JOURNAL_CURSOR'); cursor=j.rsplit('-- cursor: ',1)[1].strip(); need(cursor and '\n' not in cursor,'JOURNAL_CURSOR')
        backup=STATE/('pr88-derived-summary-'+sha(old)+'.json')
        if os.path.lexists(backup): need(read(backup)==old,'BACKUP_CONFLICT')
        else: put(backup,old,0o600)
        # Remove only the reproducible export, never the original QA receipt/state.
        injected=True; EXPORT.unlink(); syncdir(EXPORT.parent)
    # Original service sees the existing PASS mark and runs only ExecCondition.
    run('systemctl','start','--job-mode=fail',QA,timeout=60)
    with locks():
        idle(); need(snapshot()==before and identity()==proc,'ORIGINAL_RECEIPT_OR_PROCESS_CHANGED')
        need(summary['strict'](read(EXPORT,False))==expected,'SUMMARY_NOT_RECOVERED')
        logs=run('journalctl','-u',QA,'--after-cursor='+cursor,'--no-pager','-o','cat')
        need(logs.splitlines().count('NATIVE_QA_SUMMARY_RECOVERED_NO_BUSINESS_REPLAY')==1,'REAL_SERVICE_RECOVERY_MARKER_MISSING')
        need('NATIVE_QA_PENDING' not in logs and 'EXACT_STAGE_IDENTITY' not in logs,'UNEXPECTED_BUSINESS_QA')
        injected=False; committed=True
    print('PR88_REAL_SYSTEMD_RECEIPT_RECOVERY_PASS',flush=True)
    print('ORIGINAL_NATIVE_RECEIPT_STATE_AND_BOTH_SITE_PROCESSES_UNCHANGED',flush=True)
finally:
    try:
        if not committed:
            # Restore only the exact pre-test export; never write against a new snapshot.
            if injected:
                with locks():
                    need(snapshot()==before,'RESTORE_SNAPSHOT_CHANGED_HOLD')
                    if not os.path.lexists(EXPORT): put(EXPORT,old,0o644)
                    else: need(summary['strict'](read(EXPORT,False))==expected,'RESTORE_EXPORT_CONFLICT_HOLD')
            if added_drop: DROP.unlink(); syncdir(DROP.parent); run('systemctl','daemon-reload',timeout=60)
            if added_tool: TOOL.unlink(); syncdir(TOOL.parent)
    finally:
        if paused: run('systemctl','start',TIMER); need(active(TIMER),'ORIGINAL_TIMER_NOT_ACTIVE')
need(committed,'PR88_NOT_COMMITTED')
print('ORIGINAL_PULL_TIMER_ACTIVE',flush=True)
print('PR88_INSTALL_AND_RECOVERY_PASS_NOT_RELEASE_APPROVAL',flush=True)
PY
