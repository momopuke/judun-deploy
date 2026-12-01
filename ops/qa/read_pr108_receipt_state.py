"""Read-only evidence classifier for PR108; no secret values, no replay."""
import collections, hashlib, json, os, re, stat, subprocess
from pathlib import Path

RID='9b7c748c1a9e3a0bbc71ab6820748d98409c843908412c8a7d5c885324a95f0e'
REQ='01b2db448aaf1bc650e5eef2e1e29ea298a07d86fb308268295865e669a13521'
TREE='bf9c9f2baf2bc5a8488678863c4ed37e91ece12eb86ac4637acca2c970403290'
NATIVE='40ff5cdac0d1ca6132fa9a11647819e55e8fdd49c0732001f4d4b49da10985df'
ART='JUDUN-1.2.201-CORE-PREVIEW-RECOVERY-R6-20261130'
COMMIT='7af6a6fb407425d94d297bb146b6f6dea0b6997c'
LEDGER=Path('/var/lib/judun-stage-native-qa-auto/maintenance')
SUMMARY=Path('/srv/judun-stage-health-oidc/maintenance-summary/receipt.json')
EXPECTED=dict(request_id=RID,request_sha256=REQ,tree=TREE,artifact=ART,operation='inspect_feature_extraction',receipt_sha256=NATIVE)
RESULTS=set('FEATURE_API_DB_AGREE_VALID FEATURE_API_DB_DISAGREE FEATURE_API_INVALID_DB_UNAVAILABLE FEATURE_API_VALID_DB_UNAVAILABLE FEATURE_CASE_ABSENT FEATURE_DB_NOT_READY FEATURE_DIAGNOSTIC_INSUFFICIENT FEATURE_DIAGNOSTIC_TIMEOUT FEATURE_PHASE_NOT_UPLOADED FEATURE_STAGE_ENV_UNAVAILABLE FEATURE_STATUS_LITE_MISMATCH FEATURE_STATUS_LITE_ONLY_MISMATCH FEATURE_STATUS_NOT_READY FEATURE_STORED_COUNT_MISMATCH FEATURE_STORED_ROWS_MISMATCH FEATURE_PLAN_BINDING_FAILED FEATURE_READ_SNAPSHOT_CHANGED'.split())

def classify(r):
    if not isinstance(r,dict) or any(r.get(k)!=v for k,v in EXPECTED.items()):return 'IDENTITY_MISMATCH'
    s=r.get('status')
    if s not in ('STARTED','HOLD','PASS'):return 'INVALID_RECORD'
    if set(r)!=set(EXPECTED)|{'status'}|({'result'} if s=='PASS' else set()):return 'INVALID_RECORD'
    if s=='PASS' and r.get('result') not in RESULTS:return 'INVALID_RECORD'
    return s if s!='PASS' else 'PASS:'+r['result']

def read(path, mode):
    for p in path.parents:
        s=p.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid!=0 or s.st_mode&0o022:raise ValueError('UNSAFE_PARENT')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_nlink!=1 or stat.S_IMODE(s.st_mode)!=mode:raise ValueError('UNSAFE_FILE')
        raw=f.read(8193)
    if not 0<len(raw)<=8192:raise ValueError('INVALID_SIZE')
    return raw

def ledger_state():
    st=LEDGER.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=0 or stat.S_IMODE(st.st_mode)!=0o700:raise ValueError('UNSAFE_LEDGER')
    try:raw=read(LEDGER/(RID+'.json'),0o600)
    except FileNotFoundError:return 'ABSENT'
    v=classify(json.loads(raw))
    if read(LEDGER/(RID+'.json'),0o600)!=raw:return 'CHANGED_DURING_READ'
    return v

def summary_state():
    try:r=json.loads(read(SUMMARY,0o644))
    except FileNotFoundError:return 'ABSENT'
    if not isinstance(r,dict):return 'INVALID'
    if r.get('request_id')!=RID:return 'OTHER_REQUEST'
    return 'MATCH' if all(r.get(k)==v for k,v in dict(request_sha256=REQ,tree=TREE,artifact=ART,native_receipt_sha256=NATIVE,transport_request_commit=COMMIT).items()) else 'IDENTITY_MISMATCH'

def journal_codes(raw):
    pattern=r'\bMAINTENANCE_(?:OPTIONAL_HOLD:[A-Za-z][A-Za-z0-9_]{0,60}|DIAGNOSTIC_ADMISSION_DEFERRED|DIAGNOSTIC_DELIVERY_PENDING|GIT_DELIVERY_BOUND_PENDING_OIDC|GENERATION_PIN_HOLD|NO_REQUEST|NO_POINTER)\b'
    return dict(sorted(collections.Counter(re.findall(pattern,raw)).items()))

def main():
    if os.geteuid()!=0:raise SystemExit('HOLD:ROOT_REQUIRED')
    for label,fn in [('LEDGER',ledger_state),('SUMMARY',summary_state)]:
        try:print(label+'='+fn(),flush=True)
        except Exception as e:print(label+'=UNAVAILABLE:'+type(e).__name__,flush=True)
    for u in ('judun-qa-envelope-export.service','judun-qa-envelope-export.timer'):
        r=subprocess.run(['systemctl','show',u,'-p','ActiveState','-p','SubState','-p','Result','-p','ExecMainStatus','-p','LastTriggerUSec','-p','NextElapseUSecRealtime'],capture_output=True,text=True,timeout=8)
        print(u+'='+(' '.join(r.stdout.splitlines()) if r.returncode==0 else 'UNAVAILABLE'))
    for label,period in [('REQUEST_WINDOW',['--since','2026-12-01 19:26:00 UTC','--until','2026-12-01 19:45:00 UTC']),('RECENT',['-n','100'])]:
        r=subprocess.run(['journalctl','-u','judun-qa-envelope-export.service','--no-pager','-o','cat',*period],capture_output=True,text=True,timeout=12)
        print(label+'_CODES='+json.dumps(journal_codes(r.stdout),sort_keys=True) if r.returncode==0 else label+'_CODES=UNAVAILABLE')
    print('READ_ONLY_COMPLETE_NO_REPLAY')
if __name__=='__main__':main()
