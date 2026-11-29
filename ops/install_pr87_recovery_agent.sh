#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]]
D=$(mktemp -d)
R=/srv/judun-staging
S=/var/lib/judun-staging-pull
T=judun-staging-pull.timer
U=judun-staging-pull.service
REV=cebee4e7057330dd88c4e70797ddea6ca6fd5fc9
paused=0
cleanup() {
  rc=$?
  trap - EXIT
  if (( paused )); then
    systemctl start "$T" || { echo TIMER_RESTORE_FAILED; rc=1; }
  fi
  rm -rf -- "$D"
  exit "$rc"
}
trap cleanup EXIT
fetch() {
  curl -fsSL --proto '=https' --tlsv1.2 --retry 2 --max-time 45 \
    "https://raw.githubusercontent.com/momopuke/judun-deploy/$REV/p3/$1" -o "$D/$1"
  echo "$2  $D/$1" | sha256sum -c -
}
fetch staging_deploy_request.py b4d21afd026a9472f049c5c39c5aa405ab712fe64ad678226c4d81af86d704e8
fetch staging_release.py cb7fedacab4e98a98961e596ec3cf094144f0ea49f56aa707af7d6650ba3c7ce
fetch test_staging_deploy_request.py fcabf06dabf13bd652007f3e547e86bd044c61a791d3feaa8ad29b6e80dc1579
timeout 120s /usr/bin/python3 -I -B -c 'import sys,unittest;sys.path.insert(0,sys.argv[1]);sys.exit(not unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromName("test_staging_deploy_request")).wasSuccessful())' "$D"
systemctl is-active --quiet "$T"
systemctl is-active --quiet judun-staging-isolated.service
systemctl is-active --quiet advisor.service
paused=1
systemctl stop "$T"
/usr/bin/python3 -I -B - "$D" <<'PY'
import fcntl, hashlib, os, stat, subprocess, sys, tempfile
from contextlib import ExitStack
from pathlib import Path
R=Path('/srv/judun-staging'); S=Path('/var/lib/judun-staging-pull'); D=Path(sys.argv[1]); U='judun-staging-pull.service'
OLD='9533f101bc2e74f9462769c85bc9a178834fb36e7b2cf18e7dd30f876ed06db8'
NEW='b4d21afd026a9472f049c5c39c5aa405ab712fe64ad678226c4d81af86d704e8'
LAUNCH='cb7fedacab4e98a98961e596ec3cf094144f0ea49f56aa707af7d6650ba3c7ce'
def require(ok,reason):
    if not ok: raise SystemExit('HOLD '+reason)
def digest(data): return hashlib.sha256(data).hexdigest()
def read_safe(p):
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
        s=os.fstat(f.fileno())
        require(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&0o022,'UNSAFE_FILE')
        b=f.read(256001); require(0<len(b)<=256000,'FILE_SIZE')
        return b,s

def call(*args,timeout=15): return subprocess.check_output(args,timeout=timeout,text=True)
def idle():
    require(call('systemctl','show',U,'-p','ActiveState','--value').strip() in ('inactive','failed'),'PULL_BUSY')
    require(not any(U in line.split() for line in call('systemctl','list-jobs','--no-legend','--plain').splitlines()),'PULL_JOB_PENDING')
def identity(): return call('systemctl','show','advisor.service','judun-staging-isolated.service','-p','MainPID','-p','InvocationID')
def probe(): return call('/usr/bin/python3','-I','-B',str(R/'staging_release.py'),'probe',timeout=100)
def syncdir(p):
    fd=os.open(p,os.O_DIRECTORY|os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)
def put(p,data,mode,gid):
    fd,tmp=tempfile.mkstemp(prefix='.agent-pr87-',dir=p.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchown(f.fileno(),0,gid); os.fchmod(f.fileno(),mode)
            f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,p); syncdir(p.parent)
    finally:
        if os.path.lexists(tmp): os.unlink(tmp)
for path in (R,S):
    s=path.lstat(); require(path.resolve()==path and stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022,'UNSAFE_ROOT')
with ExitStack() as stack:
    for path in (S/'.lock',R/'.lock'):
        fd=os.open(path,os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK); stack.callback(os.close,fd)
        s=os.fstat(fd); require(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&0o077,'UNSAFE_LOCK')
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    idle()
    require(not os.path.lexists(R/'.switch-pending.json'),'LIVE_SWITCH_PENDING')
    require(digest(read_safe(R/'staging_release.py')[0])==LAUNCH,'LAUNCHER_PIN')
    p=R/'staging_deploy_request.py'; old,s=read_safe(p); new=read_safe(D/p.name)[0]
    require(digest(old) in (OLD,NEW) and digest(new)==NEW,'AGENT_PIN')
    before=identity(); stage=probe()
    if digest(old)==OLD:
        backup=S/'agent-pr87-original.py'
        if os.path.lexists(backup): require(digest(read_safe(backup)[0])==OLD,'BACKUP_PIN')
        else: put(backup,old,0o600,0)
        try:
            put(p,new,stat.S_IMODE(s.st_mode),s.st_gid)
            require(digest(read_safe(p)[0])==NEW,'READBACK_PIN')
            require(probe()==stage and identity()==before,'SERVICE_IDENTITY_CHANGED')
        except BaseException:
            put(p,old,stat.S_IMODE(s.st_mode),s.st_gid)
            require(digest(read_safe(p)[0])==OLD,'RESTORE_PIN')
            raise
    else:
        require(probe()==stage and identity()==before,'SERVICE_IDENTITY_CHANGED')
    print('AGENT_PR87_INSTALLED_AND_READBACK_PASS',flush=True)
    print('STAGE_AND_PRODUCTION_PROCESS_UNCHANGED',flush=True)
PY
systemctl start "$T"
paused=0
systemctl is-active --quiet "$T"
echo ORIGINAL_PULL_TIMER_ACTIVE
echo PR87_AGENT_INSTALL_PASS_NOT_RELEASE_APPROVAL
