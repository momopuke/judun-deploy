"""Bounded historical admission preflight; never invokes gate.execute or a handler."""
import os, sys, stat, hashlib, time, ast, json
from pathlib import Path
from contextlib import ExitStack
ROOT=Path('/opt/judun-qa-envelope-export')
GEN=ROOT/'maintenance-feature-960db4ff150bcbdd7d6c27dd'
PINS={'feature_extract_diagnostic.py': '5b420759042520a9e58ef26ad8c918f38dddc2038a021513d911e166e6a31800', 'host_adapter.py': '8dcbb699146a080a3f4de021e4386e4ab6b6665ff0031fe5aa3fc78be751b471', 'maintenance_gate.py': 'c87908bff823b7162609f72a636344a546c5c5d69f8937e99385926dadddd645', 'maintenance_oidc_receipt.py': 'add461e23e3bf1a385c112045c19ad75beb81986584ce80f089c62510186db6c', 'maintenance_post.py': 'd7824e7773e24700dcab6e9cc1f2eca7b02e1c40d1518a1d2a06175d5da05b94', 'maintenance_transport.py': '1aabf60b613a123f9fed106d6792270179ccb0e1705f14b2a502cbaa676a4a85', 'receipt_git_transport.py': '44e93c9ed3318dfeeecca0a262c171f10003c5ca520150cf8e57b6c611f0766b'}
ENTRY_SHA='e8191b317c57ae0e763e28e44a32414f09a757a165a85d5d9237a97b2cbd6350'
REQUEST_COMMIT='7af6a6fb407425d94d297bb146b6f6dea0b6997c'
REQUEST_SHA='01b2db448aaf1bc650e5eef2e1e29ea298a07d86fb308268295865e669a13521'
REASONS=frozenset('ROOT_REQUIRED STATE_PATH STATE_MODE STATE_PARENT PIN_PATH PIN_PARENT PIN_FILE PIN_MISMATCH SIZE DUPLICATE_FIELD NONFINITE_JSON SIGNER_PIN SIG_SIZE SIG_ENCODING SIG_LENGTH SIGNATURE FIELDS FEATURE_PLAN_HASH AUDIENCE OPERATION HASH_FIELDS ARTIFACT EXPIRED_OR_FUTURE LEDGER_QUOTA LEDGER_ENTRY LEDGER_UNSAFE LEDGER_RECORD LEDGER_FIELDS LEDGER_IDENTITY REPLAY_OR_UNKNOWN_RESULT SEMANTIC_UNKNOWN_RESULT LEDGER_RECEIPT_BINDING SWITCH_PENDING ORIGINAL_PASS_REQUIRED SNAPSHOT_DRIFT SNAPSHOT_MISMATCH DISABLED FETCH_REDIRECT FETCH_PATH_LIMIT FETCH_ORIGIN FETCH_SIZE'.split())
class Hold(ValueError): pass
def need(ok,code):
    if not ok:raise Hold(code)
def sha(b):return hashlib.sha256(b).hexdigest()
def checked(p,pin,private=False):
    need(p.resolve()==p,'UNSAFE_PATH')
    for parent in p.parents:
        s=parent.lstat();need(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022,'UNSAFE_PARENT')
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as f:
        s=os.fstat(f.fileno());need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&(0o077 if private else 0o022),'UNSAFE_FILE');b=f.read(256001)
    need(len(b)<=256000 and sha(b)==pin,'GENERATION_PIN_MISMATCH');return b

def main():
    need(os.geteuid()==0,'ROOT_REQUIRED')
    checked(ROOT/'maintenance_post.py',ENTRY_SHA,True)
    need(set(p.name for p in GEN.iterdir())==set(PINS),'GENERATION_CONTENTS')
    for n,pin in PINS.items():checked(GEN/n,pin,True)
    sys.dont_write_bytecode=True;sys.path.insert(0,str(GEN))
    import maintenance_gate as g,host_adapter as h,maintenance_transport as t
    def step(label,fn):
        try:v=fn();print(label+'=PASS',flush=True);return v
        except Exception as e:
            reason=str(e) if type(e) is g.Rejected and str(e) in REASONS else type(e).__name__
            print(label+'=HOLD:'+reason,flush=True);raise SystemExit(2) from None
    raw=step('HISTORICAL_REQUEST',lambda:t.fetch_fixed(REQUEST_COMMIT+'/maintenance/request.json',8192))
    need(sha(raw)==REQUEST_SHA,'REQUEST_PIN')
    sig=step('HISTORICAL_SIGNATURE_FETCH',lambda:t.fetch_fixed(REQUEST_COMMIT+'/maintenance/request.json.sig.b64',1024))
    pub=step('ORIGINAL_PUBLIC_PIN',lambda:h.read_pinned(h.PUB,g.ORIGINAL_PIN,4096))
    obj=step('HISTORICAL_SIGNATURE',lambda:g.decode(raw,sig,pub,time.time(),historical=True))
    print('REQUEST_EXPIRED='+str(time.time()>=obj['expires_at']).upper())
    prior=step('ORIGINAL_READ_COMPLETED',lambda:h.read_completed_local(raw,sig))
    need(prior is None,'RECEIPT_NOW_EXISTS')
    step('LEDGER_DIRECTORY',lambda:g.private_directory(h.LEDGER,0))
    for p,pin in h.PINS.items():step('PIN_'+p.name,lambda p=p,pin=pin:h.read_pinned(p,pin))
    a=step('ORIGINAL_AUTO_LOAD',lambda:h.load_exact(h.ROOT/'auto.py'))
    c=step('ORIGINAL_CONDITION_LOAD',lambda:h.load_exact(h.COND))
    s=step('ORIGINAL_SUMMARY_LOAD',lambda:h.load_exact(Path('/srv/judun-stage-health-oidc/qa_receipt_summary.py')))
    stage,pull,marks,receipts=(a[k] for k in ('STAGE','PULL','STATE','RECEIPTS'))
    for label,p,private in [('STAGE',stage,False),('PULL',pull,True),('MARKS',marks,True),('RECEIPTS',receipts,True),('SUMMARY',s['EXPORT'].parent,False)]:step('DIR_'+label,lambda p=p,private=private:c['safe_dir'](p,private))
    with ExitStack() as locks:
        step('PULL_LOCK',lambda:a['existing_lock'](locks,pull/'.lock'))
        step('STAGE_LOCK',lambda:a['existing_lock'](locks,stage/'.lock'))
        step('NO_SWITCH',lambda:g.need(not os.path.lexists(stage/'.switch-pending.json'),'SWITCH_PENDING'))
        art,tree,key=step('SNAPSHOT',lambda:a['snapshot'](stage))
        mark=step('NATIVE_MARKER_READ',lambda:s['strict'](s['read'](marks/(key+'.json'),True)))
        rb=step('NATIVE_RECEIPT_READ',lambda:s['read'](receipts/(tree+'.receipt.json'),True))
        step('ORIGINAL_PASS_REQUIRED',lambda:g.need(type(mark) is dict and set(mark)=={'status','artifact','tree','receipt_sha256'} and mark['status']=='PASS' and mark['artifact']==art and mark['tree']==tree and mark['receipt_sha256']==g.sha(rb),'ORIGINAL_PASS_REQUIRED'))
        link=os.readlink(stage/'current')
        step('ORIGINAL_SUMMARIZE',lambda:s['summarize'](link,mark,rb))
        step('SNAPSHOT_DRIFT',lambda:g.need(a['snapshot'](stage)==(art,tree,key) and os.readlink(stage/'current')==link,'SNAPSHOT_DRIFT'))
        step('REQUEST_IDENTITY',lambda:g.need((art,tree,g.sha(rb))==(obj['artifact'],obj['tree'],obj['receipt_sha256']),'SNAPSHOT_MISMATCH'))
        step('ENABLE_PIN',lambda:h.read_pinned(h.ENABLE,g.sha(b'ENABLED\n'),64))
        step('LEDGER_GUARD',lambda:g.ledger_guard(h.LEDGER,obj,0))
    print('CURRENT_NONEXPIRY_ADMISSION_CHECKS_PASS_NO_EXECUTION',flush=True)
    print('HISTORICAL_CAUSE_NOT_PROVEN',flush=True)
if __name__=='__main__':
    try:main()
    except Hold as e:print('HOLD:'+str(e),flush=True);raise SystemExit(2) from None
    except Exception as e:print('HOLD:'+type(e).__name__,flush=True);raise SystemExit(2) from None
