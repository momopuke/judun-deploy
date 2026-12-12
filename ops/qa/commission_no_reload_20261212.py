"""One-time stage-only commissioning for protected PR209; never changes product or production."""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shlex
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, HTTPRedirectHandler, Request, build_opener

ROOT = Path('/srv/judun-staging')
STATE = Path('/var/lib/judun-staging-pull')
CFG = Path('/etc/judun-staging-pull')
AGENT = ROOT / 'staging_deploy_request.py'
MANAGER = ROOT / 'staging_release.py'
UNIT = Path('/etc/systemd/system/judun-staging-pull.service')
TIMER = Path('/etc/systemd/system/judun-staging-pull.timer')
SERVICE_NAME, TIMER_NAME = UNIT.name, TIMER.name
MERGE = 'af72f17f299e95b9179e406e1b02f42b5c6d808b'
OLD_CANDIDATE = 'a5774e50612f46744c0f4859f1ea5eb516854fbb'
BASE = 'JUDUN-1.2.206-CUSTOMER-WEB-R5-SCORE-RETENTION-ACCESSFIX-20261212-8787d482138ccca45f4355115d15955ff8cfab172801cd055f38dc9a4389aef0'
NEW_AGENT = '1849865f0d5668de0fe7d6545a0b2e736c7242ba'
OLD_AGENTS = {'3af8f42c0fd9e3ef06682c5adad202acae5c1840', '79c600023c92a1c769f26a333ea7b49d2eee96bd'}
NEW_TIMER, OLD_TIMER = '5cf2969bdecc908ff1660ebcece6dcebc14d6600', '57c8751c1d2f4f0babf827df348f9800247cc451'
MANAGER_BLOB = '3cc8edca2246a13b94d70f8bf9237ed558bd6815'
UNIT_BLOB = '8dd15b2f5016b21eeb81bce9444504fff3c913b3'
PIN = '17c8b563d224568447c3af1db57c8bb9ce51dbeac6c21371e909bc3a5635a8db'
CERT = '8af33e638d5ba58efa24c192fb11e46f24ef7b2a5125460c2a63d5b668a2833e'
ORIGIN = 'https://raw.githubusercontent.com/momopuke/judun-deploy/'


def need(ok, code):
    if not ok:
        raise RuntimeError(code)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def blob(data):
    return hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()


def trusted_regular(path, maximum=65536):
    s = path.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022 and s.st_size <= maximum and path.resolve() == path, 'UNTRUSTED_FILE:' + path.name)
    b = path.read_bytes()
    need(len(b) == s.st_size, 'FILE_CHANGED:' + path.name)
    return b


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(rel, maximum):
    url = ORIGIN + rel
    with build_opener(ProxyHandler({}), NoRedirect()).open(Request(url, headers={'Cache-Control': 'no-cache'}), timeout=20) as r:
        need(r.status == 200 and r.geturl() == url, 'DOWNLOAD_ORIGIN')
        data = r.read(maximum + 1)
    need(0 < len(data) <= maximum, 'DOWNLOAD_SIZE')
    return data


def pointer():
    def pairs(items):
        result = {}
        for k, v in items:
            need(k not in result, 'DUPLICATE_POINTER')
            result[k] = v
        return result
    need(json.loads(fetch('main/ops/staging-request.json', 2048), object_pairs_hook=pairs) == {'candidate_commit': OLD_CANDIDATE}, 'STAGE_POINTER_CHANGED_NO_WRITE')


def ctl(*args, timeout=30):
    p = subprocess.run(['systemctl', *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)
    if p.returncode != 0:
        msg = p.stderr.lower()
        labels = [('NO_SPACE', ('no space left', 'enospc', 'not enough space')),
                  ('NO_MEMORY', ('cannot allocate memory', 'out of memory')),
                  ('DBUS', ('failed to connect to bus', 'connection refused', 'transport endpoint')),
                  ('TIMEOUT', ('timed out', 'timeout')),
                  ('PERMISSION', ('access denied', 'permission denied', 'not authorized'))]
        reason = next((label for label, terms in labels if any(term in msg for term in terms)), 'UNCLASSIFIED')
        raise RuntimeError('SYSTEMCTL:' + args[0] + ':' + args[-1] + ':' + reason)
    return p.stdout.strip()


def show(unit, prop):
    return ctl('show', unit, '-p', prop, '--value')


def trusted_dir(path):
    s = path.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022 and path.resolve() == path, 'UNTRUSTED_DIRECTORY:' + path.name)


@contextlib.contextmanager
def lock_dir(root):
    fd = os.open(root / '.lock', os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR, 0o600)
    try:
        s = os.fstat(fd)
        need(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, 'UNTRUSTED_LOCK')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def atomic(path, data, mode):
    fd, temp = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
        d = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(d)
        finally:
            os.close(d)
    finally:
        Path(temp).unlink(missing_ok=True)


# Exact four root-owned drop-ins observed by the operator's original read-only probe.
# Their existing contents and callbacks are not changed or newly authorized.
OVERRIDE_PINS = {
    '90-independent-review-relay.conf': ('6bf256b76e37300a7e35abb0e4841f39b81ca0bb09864695c0544f9357af094c', [('Unit', 'OnSuccess')]),
    '90-native-qa-auto.conf': ('6015b7e632a6e93590ac0c1034015e41b72429c026c85fe0f6c1e97d200a5433', [('Unit', 'OnSuccess'), ('Service', 'ExecCondition')]),
    '95-browser-capability-relay.conf': ('e1350a5cb0c48a6483f5b0c2aa606bb3a002cf73cf63502ea2edfc70f6066570', [('Unit', 'OnSuccess')]),
    '96-intake-transaction-relay.conf': ('6e026e1dd9ded6a9140df414eec0a4ea918afffb9057ca5f3f35fe4e7ebf8830', [('Unit', 'OnSuccess')]),
}
EXPECTED_BLOCKED = {'/var/www/advisor', '/srv/judun', '/var/lib/judun', '/var/lib/advisor', '/opt/judun-autodeploy', '/var/lib/judun-autodeploy'}


def check_overrides():
    directory = UNIT.with_name(UNIT.name + '.d')
    expected = {str(directory / name) for name in OVERRIDE_PINS}
    paths = shlex.split(show(SERVICE_NAME, 'DropInPaths'))
    need(len(paths) == len(expected) and set(paths) == expected, 'PULL_OVERRIDE_SET_CHANGED')
    need(not show(TIMER_NAME, 'DropInPaths'), 'UNREVIEWED_TIMER_OVERRIDE')
    trusted_dir(directory)
    # Check every on-disk conf too, not only the loaded paths.
    need({str(p) for p in directory.glob('*.conf')} == expected, 'PULL_OVERRIDE_DISK_SET_CHANGED')
    for name, (digest, directives) in OVERRIDE_PINS.items():
        p = directory / name
        b = trusted_regular(p)
        need(sha(b) == digest and stat.S_IMODE(p.stat().st_mode) == 0o644, 'PULL_OVERRIDE_PIN_CHANGED:' + name)
        found, section = [], ''
        for line in b.decode('utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith(('#', ';')): continue
            m = re.fullmatch(r'\[([A-Za-z0-9]+)\]', line)
            if m:
                section = m.group(1)
                continue
            m = re.fullmatch(r'([A-Za-z][A-Za-z0-9]*)\s*=(.*)', line)
            need(bool(m) and bool(m.group(2).strip()), 'PULL_OVERRIDE_DIRECTIVE:' + name)
            found.append((section, m.group(1)))
        need(found == directives, 'PULL_OVERRIDE_DIRECTIVES_CHANGED:' + name)
    need(show(SERVICE_NAME, 'NeedDaemonReload') == 'no', 'UNLOADED_PULL_SERVICE_CONFIGURATION')
    # Timer disk bytes and loaded accuracy are checked independently. A failed
    # reload after restoring the same bytes may leave a timestamp-only warning.
    need(show(TIMER_NAME, 'NeedDaemonReload') in ('yes', 'no'), 'TIMER_RELOAD_STATE_UNKNOWN')
    expected = {'Type': 'oneshot', 'ProtectSystem': 'strict', 'ProtectHome': 'yes',
                'PrivateTmp': 'yes', 'NoNewPrivileges': 'yes', 'User': '', 'Group': '',
                'StateDirectory': STATE.name, 'WorkingDirectory': str(STATE),
                'ReadWritePaths': str(ROOT), 'ReadOnlyPaths': ''}
    for prop, value in expected.items():
        need(show(SERVICE_NAME, prop) == value, 'PULL_EFFECTIVE_PROPERTY_CHANGED:' + prop)
    blocked = {x.lstrip('-') for x in shlex.split(show(SERVICE_NAME, 'InaccessiblePaths'))}
    need(blocked == EXPECTED_BLOCKED, 'PULL_EFFECTIVE_ISOLATION_CHANGED')
    for prop in ('ExecStartPre', 'ExecStartPost', 'ExecStop', 'ExecStopPost'):
        need(not show(SERVICE_NAME, prop), 'UNEXPECTED_EXEC_HOOK:' + prop)
    need(bool(show(SERVICE_NAME, 'ExecCondition')), 'ORIGINAL_QA_CONDITION_MISSING')
    argv = show(SERVICE_NAME, 'ExecStart')
    need([x.strip() for x in re.findall(r'argv\[\]=([^;]*);', argv)] == ['/usr/bin/python3 -I -B ' + str(AGENT)], 'PULL_AGENT_ARGV_CHANGED')


def pair_state(agent, timer):
    a, t = blob(agent), blob(timer)
    if a in OLD_AGENTS and t == OLD_TIMER:
        return 'old'
    if a == NEW_AGENT and t == NEW_TIMER:
        return 'new'
    raise RuntimeError('UNRECOGNIZED_OR_MIXED_AGENT_PAIR:' + a + ':' + t)


def backup(path, data):
    if path.exists() or path.is_symlink():
        need(trusted_regular(path) == data, 'BACKUP_CONFLICT:' + path.name)
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())


def idle():
    end = time.monotonic() + 35
    while True:
        state = show(SERVICE_NAME, 'ActiveState')
        if state in ('inactive', 'failed') and show(SERVICE_NAME, 'MainPID') == '0' and show(SERVICE_NAME, 'ControlPID') == '0':
            return
        need(time.monotonic() < end, 'STAGE_PULL_BUSY_NO_KILL')
        time.sleep(1)


def diagnostics():
    out = {'result': 'RELOAD_FAILURE_RECOVERY_PREFLIGHT', 'filesystems': {}}
    for path in ('/', '/run/systemd', str(ROOT), str(STATE)):
        st = os.statvfs(path)
        out['filesystems'][path] = {'available_bytes': st.f_bavail * st.f_frsize, 'available_inodes': st.f_favail}
    for p in (AGENT, TIMER, UNIT):
        try: out[p.name + '_blob'] = blob(trusted_regular(p))
        except (OSError, RuntimeError): out[p.name + '_blob'] = 'UNVERIFIED'
    for prop in ('ActiveState','NeedDaemonReload','AccuracyUSec','TimersMonotonic','RandomizedDelayUSec','Result'):
        try: out['timer_' + prop] = show(TIMER_NAME, prop)
        except (OSError, RuntimeError, subprocess.SubprocessError): out['timer_' + prop] = 'UNKNOWN'
    # Output only classified PID 1 journal signals, never raw logs or environment values.
    try:
        j = subprocess.run(['journalctl','-b','_PID=1','--since','2 hours ago','-n','500','--no-pager','-o','cat'],capture_output=True,text=True,timeout=15)
        patterns = {'NO_SPACE': r'no space left|not enough space|ENOSPC', 'OOM': r'out of memory|cannot allocate memory|oom-kill', 'RELOAD_FAILED': r'(?:fail|refus|error).{0,100}reload|reload.{0,100}(?:fail|refus|error)', 'GENERATOR_FAILED': r'generator.{0,100}(?:fail|error)', 'DBUS_ERROR': r'(?:dbus|d-bus).{0,100}(?:fail|error|timeout)'}
        out['pid1_recent_signals'] = {k:len(re.findall(v,j.stdout,re.I)) for k,v in patterns.items()} if j.returncode==0 else 'UNAVAILABLE'
    except (OSError,subprocess.SubprocessError): out['pid1_recent_signals'] = 'UNAVAILABLE'
    print(json.dumps(out,sort_keys=True),flush=True)
    return out


def check_timer_original():
    need(blob(trusted_regular(TIMER)) == OLD_TIMER, 'TIMER_DISK_NOT_ORIGINAL')
    need(show(TIMER_NAME, 'AccuracyUSec') == '15s', 'TIMER_LOADED_ACCURACY_NOT_ORIGINAL')
    need(show(TIMER_NAME, 'RandomizedDelayUSec') == '0', 'TIMER_RANDOM_DELAY_CHANGED')
    need(ctl('is-enabled', TIMER_NAME) == 'enabled', 'ORIGINAL_TIMER_NOT_ENABLED')


def timer_state():
    s = show(TIMER_NAME, 'ActiveState')
    need(s in ('active','inactive','failed'), 'TIMER_TRANSITION_BUSY')
    return s


def main():
    need(os.geteuid()==0,'ROOT_REQUIRED')
    for d in (ROOT, STATE, CFG): trusted_dir(d)
    diag=diagnostics()
    for p, fs in diag['filesystems'].items():
        # This path does not reload PID1 or write systemd configuration.
        # Allow the observed 6 MiB runtime headroom with a conservative 4 MiB
        # local policy floor; retain the persistent disk and inode guards.
        floor=4*1024*1024 if p=='/run/systemd' else 2*1024**3
        need(fs['available_bytes']>=floor and fs['available_inodes']>=1024,'LOW_SPACE_OR_INODES:'+p)
    need(blob(trusted_regular(MANAGER)) == MANAGER_BLOB, 'STAGE_MANAGER_PIN')
    need(blob(trusted_regular(UNIT)) == UNIT_BLOB, 'PULL_UNIT_PIN')
    need(sha(trusted_regular(CFG/'release_signing_public.pem')) == PIN, 'SIGNER_PIN')
    need(sha(trusted_regular(CFG/'recipient.pem')) == CERT, 'RECIPIENT_PIN')
    trusted_regular(ROOT/'isolated.enabled',4096)
    need(show(SERVICE_NAME,'FragmentPath')==str(UNIT) and show(TIMER_NAME,'FragmentPath')==str(TIMER),'UNIT_PATH')
    check_overrides()
    check_timer_original()
    old_a=trusted_regular(AGENT); old_t=trusted_regular(TIMER)
    need(blob(old_a) in OLD_AGENTS|{NEW_AGENT},'UNKNOWN_AGENT_NO_WRITE')
    mode_a=stat.S_IMODE(AGENT.stat().st_mode)
    new_a=fetch(MERGE+'/p3/staging_deploy_request.py',65536)
    need(blob(new_a)==NEW_AGENT,'PROTECTED_AGENT_PIN')
    compile(new_a,str(AGENT),'exec')
    sys.path.insert(0,str(ROOT))
    import staging_release as stage
    stage.enforce_service(ROOT)
    pointer()
    changed=False; paused=False
    try:
        paused=True
        if timer_state()=='active': ctl('stop',TIMER_NAME)
        idle()
        with lock_dir(STATE),lock_dir(ROOT):
            pointer();check_overrides();check_timer_original()
            need(not os.path.lexists(ROOT/'.switch-pending.json'),'PENDING_STAGE_SWITCH')
            before=stage.verify_snapshot(stage.selection(ROOT))
            need(before.name==BASE and before.file_count==98 and stage.expected_stage_payment_mode(before)=='test_unlock','STAGE_BASE_CHANGED')
            stage.check_running(before,timeout=20)
            need(trusted_regular(AGENT)==old_a and trusted_regular(TIMER)==old_t,'PAIR_CHANGED_DURING_PREFLIGHT')
            if old_a!=new_a:
                bdir=ROOT/'.pull-agent-backup'; bdir.mkdir(mode=0o700,exist_ok=True); trusted_dir(bdir)
                bdir=bdir/('fast-preview-'+blob(old_a)); bdir.mkdir(mode=0o700,exist_ok=True); trusted_dir(bdir)
                backup(bdir/AGENT.name,old_a); backup(bdir/TIMER.name,old_t)
                changed=True; atomic(AGENT,new_a,mode_a)
            need(blob(trusted_regular(AGENT))==NEW_AGENT and trusted_regular(TIMER)==old_t,'POST_INSTALL_PIN')
            compile(trusted_regular(AGENT),str(AGENT),'exec')
            after=stage.verify_snapshot(stage.selection(ROOT)); need(after==before,'BASE_CHANGED_DURING_COMMISSION')
            stage.check_running(after,timeout=20)
        pointer();check_overrides();check_timer_original()
        ctl('start',TIMER_NAME)
        need(timer_state()=='active','ORIGINAL_TIMER_START_FAILED')
        check_overrides();check_timer_original()
        need(blob(trusted_regular(AGENT))==NEW_AGENT and trusted_regular(TIMER)==old_t,'ACTIVE_PAIR_CHANGED')
        paused=False
        print(json.dumps({'result':'FAST_PREVIEW_AGENT_COMMISSIONED_READY_FOR_PR210','agent_blob':NEW_AGENT,'timer_blob':OLD_TIMER,'configured_interval_seconds':180,'effective_interval_observed':'OnUnitInactiveUSec=3min' in show(TIMER_NAME,'TimersMonotonic'),'stage_base':BASE,'stage_payment_mode':'test_unlock','file_count':98,'stage_pointer':OLD_CANDIDATE,'agent_run':'FIRST_NEW_CANDIDATE_PENDING','qa_overrides_preserved':4,'daemon_reload_attempted':False,'product_changed':False,'production_changed':False},sort_keys=True),flush=True)
    except BaseException:
        if paused:
            try:
                if timer_state()=='active': ctl('stop',TIMER_NAME)
                idle()
                with lock_dir(STATE),lock_dir(ROOT):
                    pointer();check_overrides();check_timer_original()
                    need(not os.path.lexists(ROOT/'.switch-pending.json'),'PENDING_STAGE_SWITCH')
                    need(trusted_regular(AGENT) in (old_a,new_a) and trusted_regular(TIMER)==old_t,'UNKNOWN_PAIR_NO_OVERWRITE')
                    before=stage.verify_snapshot(stage.selection(ROOT));need(before.name==BASE,'BASE_CHANGED_NO_RESTORE')
                    if changed: atomic(AGENT,old_a,mode_a)
                    stage.check_running(before,timeout=20)
                ctl('start',TIMER_NAME)
                need(timer_state()=='active','ORIGINAL_TIMER_START_FAILED')
                print('ORIGINAL_TIMER_RESTORED_NO_RELOAD',flush=True)
            except BaseException as cleanup:
                print('COMMISSION_ROLLBACK_HOLD:'+type(cleanup).__name__,flush=True)
        raise


if __name__=='__main__':
    try: main()
    except Exception as exc:
        print('COMMISSION_HOLD:'+(str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__),flush=True)
        raise SystemExit(2) from None
