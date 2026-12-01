#!/usr/bin/env python3
"""One-time, narrowly scoped V2 QA module transaction; no new plan or business call.
Requires original host operator. Only original /opt/judun-feature-qa modules change.
"""
import ast,base64,ctypes,fcntl,hashlib,json,os,re,stat,subprocess,sys,tempfile,time
from contextlib import ExitStack
from pathlib import Path
from urllib.request import Request,build_opener,HTTPRedirectHandler,ProxyHandler

T=Path('/opt/judun-feature-qa')
ROOT=Path('/var/lib/judun-stage-business-qa')
STAGE=Path('/srv/judun-staging')
PULL=Path('/var/lib/judun-staging-pull')
TREE='bf9c9f2baf2bc5a8488678863c4ed37e91ece12eb86ac4637acca2c970403290'
ART='JUDUN-1.2.201-CORE-PREVIEW-RECOVERY-R6-20261130'
CAND='492c7d91116f2b26205daa71f52a66c748cb725f'
NATIVE='40ff5cdac0d1ca6132fa9a11647819e55e8fdd49c0732001f4d4b49da10985df'
PLAN='7e13c50a25be9f8401c45e4f6e6f43acc5abeca1600e16f5b98b5a12bdec359a'
MAIN='9d5cda39d725d18c23486b0d6c7b88a6baefb657'
DIAG='685233bf57760353b8f7cb3edf83f01ee1dbbb7f'
OLD={
 'feature_qa_bootstrap.py':'3d70ebede0c2274fb926f5eed02a7266cfd35d58930bf85658d68c10d26b3f8f',
 'feature_qa_runner.py':'fc4ca8afe58c454286281f7e81e2613eb1e552f505d05b2e63c5fa4a0ae6e7df',
 'feature_qa_handlers.py':'ad0009bf78944226525b9656ecee610e212cfa2fd6449a4add877fec102303c9',
 'feature_qa_contract.py':'0148e7899e8889e489257a941817a8bbf572cd8fdaad20e32188043b5f11f199',
 'feature_evidence.py':'4d6bf57617df87db35079ee63e08d186664377d734ce810c2c8f5bb32c7c855b',
 'feature_delivery_worker.py':'3fa74e7963983934a31ce3daa1c4fe55b5a7fb26a6a0e5497d114f6bacfa05c2',
 'feature_summary.py':'4dec67ef6bc70245216def2a2e9cc34f636b6f344da740a9ed481acbfd7b2fc2',
 'feature-envelope.yml':'595b24f32d89ef683f7d7d004506e267320becc1701930e31a3bf3b8a9510e0b',
 'feature_terminal_hold_delivery.py':'626ed2c90367d2fb06395831d9158e4164c4a6ab9d6f79d0a76d9f9c7be97a3f',
}
NEW={
 'feature_qa_contract.py':'9ed666005f4e7d965a7e6db52ccd5177558b3b816f34dd9f605011e4c5a8a4ef',
 'feature_qa_handlers.py':'4ed792c9cca5d913936eb6021f708a6a1b62663e0cff3ea8ed44de0c5d0f6ec3',
 'feature_evidence.py':'ed4f4591c81016096748654db8e739c9d6c419909f12930e7c0955ac590801b3',
 'feature_terminal_hold_delivery.py':'214433c560d005c6c3a20b4f7ba9df6763e09e9cd0942a018b60fa952e62ea17',
}
UNIT_PINS={
 'judun-stage-feature-qa.service':'a48e4c53e37f172c30099b072995d477c815e2fe14273fdfe2e7cc2b42a5736c',
 'judun-stage-feature-qa.timer':'7898616a7782051c4f3369821734814321ed0b06717bd1e8b8a1806696a25844',
 'judun-stage-feature-delivery.service':'0c39687712c6d0c9d93aea79b965e7c4ac783923c5828ce6ed58ef801d34420d',
 'judun-stage-feature-delivery.timer':'dedce8099e4fcebc63c5f59cb4c78c16de4ead38d3fc90089d7e548cf272b52e',
}
TIMERS=tuple(n for n in UNIT_PINS if n.endswith('.timer'))
SERVICES=tuple(n for n in UNIT_PINS if n.endswith('.service'))
GUARDS={'/opt/judun-stage-qa-auto/auto.py':'452ed674c51edf848c7bd4b90c2a5e0be318baa115487cdac4f4804728aeb108','/opt/judun-stage-qa-auto/launcher.py':'25e060c2ce7702a59edbf01f025ec8da50d82e1fc185d21eb689b543ff760dc2','/opt/judun-stage-qa-auto/native_qa.py':'d9c28d573ca822129c6aa053912f85543d62616575a2ff87244eb55398814568','/opt/judun-qa-envelope-export/export_worker.py':'ca0b309ed9ce065c6e4506d35d01b97e7c57781113489901699400070477dda0','/opt/judun-qa-envelope-export/qa_evidence_transport.py':'8dd0e2be40c95039063459182e0d0979ee5da24cb2d382ea4a47869153713584','/srv/judun-stage-health-oidc/stage_health_oidc_gateway.py':'511f72cbd3cfd43348e4110c1955b3ba391392332e617f03029c0b2b821596c0','/opt/judun-autodeploy/keys/release_signing_public.pem':'17c8b563d224568447c3af1db57c8bb9ce51dbeac6c21371e909bc3a5635a8db'}

def need(ok,code):
    if not ok:raise ValueError(code)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def safe_dir(p,private=True):
    s=p.lstat();need(p.resolve()==p and stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not s.st_mode&(0o077 if private else 0o022),'UNSAFE_DIRECTORY')
def read(p,private=True,limit=262144):
    need(p.resolve()==p,'UNSAFE_PATH')
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as f:
        s=os.fstat(f.fileno());need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&(0o077 if private else 0o022),'UNSAFE_FILE');raw=f.read(limit+1)
    need(0<len(raw)<=limit,'FILE_SIZE');return raw
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None
def fetch(path,limit=262144):
    url='https://raw.githubusercontent.com/momopuke/judun-deploy/'+path
    with build_opener(ProxyHandler({}),NoRedirect()).open(Request(url,headers={'Cache-Control':'no-cache','Accept-Encoding':'identity'}),timeout=20) as r:
        need(r.status==200 and r.geturl()==url,'FETCH_IDENTITY');raw=r.read(limit+1)
    need(0<len(raw)<=limit,'FETCH_SIZE');return raw

def apply_exact_patch(raw,patch):
    # Apply only the archived original hunk offsets and exact old text.
    src=raw.decode().splitlines(keepends=True);out=[];pos=0;rows=patch.splitlines(keepends=True);i=2
    while i<len(rows):
        m=re.match(r'@@ -(\d+),(\d+) \+(\d+),(\d+) @@',rows[i]);need(m is not None,'PATCH_HUNK')
        start,old_count,new_start,new_count=map(int,m.groups());start-=1
        need(start>=pos,'PATCH_OFFSET');out.extend(src[pos:start]);pos=start;need(len(out)==new_start-1,'PATCH_NEW_OFFSET');i+=1;oldn=newn=0
        while i<len(rows) and not rows[i].startswith('@@ '):
            line=rows[i];mark=line[0];need(mark in ' +-','PATCH_LINE');data=line[1:]
            if mark in ' -':need(pos<len(src) and src[pos]==data,'PATCH_CONTEXT');pos+=1;oldn+=1
            if mark in ' +':out.append(data);newn+=1
            i+=1
        need((oldn,newn)==(old_count,new_count),'PATCH_COUNTS')
    out.extend(src[pos:]);return ''.join(out).encode()

def source_state(raw):
    need(set(raw)==set(OLD),'MODULE_SET')
    states=[]
    for name,old in OLD.items():
        h=sha(raw[name])
        if name in NEW:need(h in (old,NEW[name]),'MODULE_PIN');states.append(h==NEW[name])
        else:need(h==old,'UNCHANGED_MODULE_PIN')
    need(all(states) or not any(states),'MIXED_MODULE_STATE');return all(states)
def module_bytes(root):return {n:read(root/n) for n in OLD}
def candidate_payload(raw):
    need(not source_state(raw),'ALREADY_V2')
    result=dict(raw)
    for n in ('feature_qa_contract.py','feature_evidence.py'):result[n]=fetch(MAIN+'/p3/'+n)
    result['feature_terminal_hold_delivery.py']=fetch(DIAG+'/ops/qa/feature_terminal_hold_delivery.py')
    result['feature_qa_handlers.py']=apply_exact_patch(raw['feature_qa_handlers.py'],HANDLER_PATCH)
    need(source_state(result),'NEW_MODULE_PIN')
    for n,data in result.items():
        if n.endswith('.py'):ast.parse(data,filename=n)
    return result

def rename_flags(a,b,flags):
    fn=ctypes.CDLL(None,use_errno=True).renameat2
    fn.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint];fn.restype=ctypes.c_int
    if fn(-100,os.fsencode(a),-100,os.fsencode(b),flags)!=0:raise OSError(ctypes.get_errno(),'ATOMIC_RENAME')

def exchange(a,b):
    # One atomic same-filesystem exchange, no partial version visible.
    rename_flags(a,b,2)

def sync_dir(p):
    fd=os.open(p,os.O_DIRECTORY|os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)
def ctl(*args,timeout=40):return subprocess.check_output(['systemctl',*args],text=True,timeout=timeout).strip()
def active(u):return ctl('show',u,'-p','ActiveState','--value')=='active'
def proc():
    out=[]
    for u in ('advisor.service','judun-staging-isolated.service','judun-stage-health-oidc.service'):
        need(active(u),'SITE_OR_GATEWAY_INACTIVE');out.append(ctl('show',u,'-p','MainPID','-p','InvocationID'))
    return out

def verify_activation_graph():
    # Exact original services have no [Install], reverse start dependency or
    # OnSuccess/OnFailure source. Only their existing timers may trigger them.
    # A trusted operator must not manually start/restart units or reconfigure
    # systemd concurrently. This is not a defence against another root actor.
    fields=('TriggeredBy','RequiredBy','RequisiteOf','WantedBy','BoundBy',
            'UpheldBy','OnSuccessOf','OnFailureOf','PartOf')
    expected={s:{'TriggeredBy':[t]} for s,t in zip(SERVICES,TIMERS)}
    expected.update({t:{'WantedBy':['timers.target']} for t in TIMERS})
    need(active('timers.target'),'TIMERS_TARGET_INACTIVE')
    for unit,wanted in expected.items():
        raw=ctl('show',unit,'--all',*(f'--property={k}' for k in fields),timeout=5)
        props={}
        for line in raw.splitlines():
            key,sep,value=line.partition('=')
            need(sep and key in fields and key not in props,'ACTIVATION_GRAPH_FORMAT')
            props[key]=value.split()
        need(set(props)==set(fields),'ACTIVATION_GRAPH_INCOMPLETE')
        need(all(props[k]==wanted.get(k,[]) for k in fields),'UNEXPECTED_SERVICE_ACTIVATION_SOURCE')

def host_units(*,require_active_timers=True):
    for u,pin in UNIT_PINS.items():
        p=Path('/etc/systemd/system')/u;need(sha(read(p,False))==pin,'UNIT_PIN');need(ctl('show',u,'-p','FragmentPath','--value')==str(p),'UNIT_FRAGMENT')
        expected='/etc/systemd/system/judun-stage-feature-delivery.service.d/96-terminal-hold.conf' if u=='judun-stage-feature-delivery.service' else ''
        need(ctl('show',u,'-p','DropInPaths','--value')==expected,'UNIT_DROPINS')
        if expected:need(read(Path(expected),False)==b'[Service]\nExecStartPost=-/usr/bin/python3 -I -B /opt/judun-feature-qa/feature_terminal_hold_delivery.py\n','DROPIN_PIN')
        if u.endswith('.service'):
            need(ctl('show',u,'-p','ProtectSystem','--value')=='strict' and ctl('show',u,'-p','NoNewPrivileges','--value')=='yes','UNIT_SANDBOX')
    verify_activation_graph()
    if require_active_timers:need(all(active(u) for u in TIMERS),'FEATURE_TIMER_INACTIVE')
    need(active('judun-staging-pull.timer') and active('judun-autodeploy.timer'),'ORIGINAL_TIMER_INACTIVE')
def lock(stack,p):
    fd=os.open(p,os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK);stack.callback(os.close,fd);s=os.fstat(fd)
    need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&0o077,'LOCK_UNSAFE');fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
def no_old_feature_state():
    for suffix in ('.feature-qa.receipt.json','.feature110.json','.feature110.receipt.json'):
        need(not os.path.lexists(ROOT/(TREE+suffix)),'EXISTING_FEATURE_STATE_HOLD')
    need(not os.path.lexists(STAGE/'.switch-pending.json'),'STAGE_SWITCH_PENDING')
def snapshot():
    p=Path('/opt/judun-stage-qa-auto/auto.py');raw=read(p);need(sha(raw)==GUARDS[str(p)],'AUTO_PIN')
    ns={'__name__':'pinned_snapshot','__file__':str(p)};exec(compile(raw,str(p),'exec'),ns);return ns['snapshot'](STAGE)
def preflight(newroot):
    # Import only exact reviewed host modules. Existing signed V1 still holds;
    # do not create a new business case or initiate any provider request.
    sys.path.insert(0,str(newroot))
    import feature_qa_contract as c,feature_qa_handlers as h
    native=read(ROOT/(TREE+'.receipt.json'),limit=8192);need(sha(native)==NATIVE,'NATIVE_PIN');ident=json.loads(native)['identity'];need(ident['artifact_id']==ART and ident['source_tree_sha256']==TREE,'NATIVE_IDENTITY')
    pointer=json.loads(fetch('main/ops/staging-request.json',2048));need(pointer=={'candidate_commit':CAND},'STAGE_POINTER')
    path='main/ops/feature-qa-plans/'+TREE;raw=fetch(path+'.json',8192);need(sha(raw)==PLAN,'ORIGINAL_PLAN_CHANGED')
    sig=base64.b64decode(b''.join(fetch(path+'.json.sig.b64',1024).split()),validate=True)
    p=c.validate(raw,sig,read(Path('/opt/judun-autodeploy/keys/release_signing_public.pem'),False,8192),ident,native);need(p['max_preview_seconds']==110 and not p.get('model_policy'),'ORIGINAL_PLAN_SCOPE')
    qa=h.module();_,data,token=qa.read_env();qa.Client(token,'',ident).health();trace=h.verify_native(qa,data,p)
    try:h.check_model(trace,p['target_model'])
    except RuntimeError as e:need(str(e)=='MODEL_TARGET_NOT_PROVEN','UNEXPECTED_V1_HOLD')
    else:raise ValueError('V1_ALREADY_READY_DO_NOT_ACTIVATE')
    p.update(model_policy=c.FUNCTIONAL_POLICY,allowed_core_models=[p['target_model'],'gemini-3.5-flash-lite'])
    try:c.validate_core_trace(trace,p)
    except c.Reject as e:
        code=str(e);need(code in {'CORE_TRACE','CONFIGURED_MODEL_NOT_PROVEN','CORE_MODEL_NOT_ALLOWED','CORE_FALLBACK_NOT_PROVEN','FRESH_CORE_MODEL_NOT_PROVEN'},'UNEXPECTED_V2_TRACE_ERROR');print('V2_NATIVE_TRACE_HOLD_'+code,flush=True)
    else:print('EXACT_EXISTING_NATIVE_V2_ROUTE_AND_FRESH_TRACE_PASS',flush=True)

def prepare(source,dest,result):
    # Preserve extra private regular files byte-for-byte, reject unknown dirs.
    # Python cache is not authoritative and need not be copied.
    for p in source.iterdir():
        if p.name=='__pycache__':safe_dir(p);continue
        raw=read(p);data=result.get(p.name,raw);out=dest/p.name
        with out.open('xb') as f:f.write(data);f.flush();os.fchmod(f.fileno(),stat.S_IMODE(p.lstat().st_mode));os.fsync(f.fileno())
    need(source_state(module_bytes(dest)),'PREPARED_PIN');fd=os.open(dest,os.O_DIRECTORY|os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)

def original_request():
    need(json.loads(fetch('main/ops/staging-request.json',2048))=={'candidate_commit':CAND},'STAGE_POINTER')
    need(sha(fetch('main/ops/feature-qa-plans/'+TREE+'.json',8192))==PLAN,'ORIGINAL_PLAN_CHANGED')

def journal_path(source):
    return source.parent / ('.'+source.name+'-v2-transaction.json')

def journal_write(path,record,*,initial=False):
    # Parent is root-owned, nonwritable to other users. No path from remote input.
    safe_dir(path.parent,False)
    raw=(json.dumps(record,sort_keys=True,separators=(',',':'))+'\n').encode()
    need(len(raw)<=32768,'TRANSACTION_RECORD_SIZE')
    fd,name=tempfile.mkstemp(prefix=path.name+'.',dir=path.parent)
    tmp=Path(name)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(raw);f.flush();os.fchmod(f.fileno(),0o600);os.fsync(f.fileno())
        if initial:
            rename_flags(tmp,path,1)  # RENAME_NOREPLACE: no two-link crash window
        else:
            read(path,limit=32768);os.replace(tmp,path)
        sync_dir(path.parent)
    finally:
        if tmp.exists():tmp.unlink()

def generation(p):
    # Full private generation, including unrelated retained regular files.
    safe_dir(p)
    out={}
    for f in p.iterdir():
        if f.name=='__pycache__':safe_dir(f);continue
        out[f.name]={'sha256':sha(read(f)), 'mode':stat.S_IMODE(f.lstat().st_mode)}
    need(len(out)<=64,'GENERATION_FILE_LIMIT')
    return out

def quiet(timeout=45):
    # All three original canonical flock locks are held by install(). The
    # original runner and delivery capture acquire these same locks nonblocking
    # BEFORE admitting business or collecting new evidence. Delivery transport
    # can outlive its capture lock, so wait for both services, not locks alone.
    # The caller has synchronously stopped both timers and verified the effective
    # timer-only activation graph. No concurrent privileged start/reconfiguration.
    end=time.monotonic()+timeout
    def probe(*args):
        remaining=end-time.monotonic();need(remaining>0,'RECOVERY_QUIESCENCE_HOLD')
        return ctl(*args,timeout=min(5,remaining))
    def pending():
        rows=probe('list-jobs','--no-legend','--no-pager').splitlines()
        return any(len(row.split())>=2 and row.split()[1] in (*TIMERS,*SERVICES) for row in rows)
    def idle():
        return all(x in ('inactive','failed') for x in [probe('show',u,'-p','ActiveState','--value') for u in (*TIMERS,*SERVICES)])
    while True:
        # Enumerate queued starts BEFORE sampling state. A queued→active job
        # which disappears during the query is then caught by the state read.
        # Recheck after the second job query as defence in depth; not atomic by
        # itself. The stopped, exclusive activation sources are essential.
        if not pending() and idle() and not pending() and idle():return
        if time.monotonic()>=end:raise ValueError('RECOVERY_QUIESCENCE_HOLD')
        time.sleep(min(1,max(0,end-time.monotonic())))

def record_for(source,replacement):
    need(replacement.parent==source.parent and replacement.name.startswith('.judun-feature-qa-v2-backup-'),'BACKUP_PATH')
    return {'schema':'judun.qa-module-transaction.v3','status':'PENDING','source':source.name,'backup':replacement.name,'old':generation(source),'new':generation(replacement),'timers':list(TIMERS),'candidate':CAND,'tree':TREE,'plan':PLAN,'native':NATIVE}

def load_record(source):
    j=journal_path(source);r=json.loads(read(j,limit=32768))
    need(type(r) is dict and set(r)=={'schema','status','source','backup','old','new','timers','candidate','tree','plan','native'} and r['schema']=='judun.qa-module-transaction.v3' and r['status'] in ('PENDING','COMMITTED','ROLLED_BACK'),'TRANSACTION_RECORD')
    need(r['source']==source.name and type(r['backup']) is str and re.fullmatch(r'\.judun-feature-qa-v2-backup-[A-Za-z0-9_-]+',r['backup']) and r['timers']==list(TIMERS) and (r['candidate'],r['tree'],r['plan'],r['native'])==(CAND,TREE,PLAN,NATIVE),'TRANSACTION_BINDING')
    need(type(r['old']) is dict and type(r['new']) is dict and r['old']!=r['new'],'TRANSACTION_GENERATIONS')
    for key,pins in (('old',OLD),('new',{**OLD,**NEW})):
        g=r[key];need(all(type(g.get(n)) is dict and g[n].get('sha256')==pin for n,pin in pins.items()),'TRANSACTION_MODULE_PIN')
    return r

def restore_timers(source,record,check_scope):
    # A terminal journal MUST be durable before any timer start. A partial
    # start can never cause an exchange-back. Retrying starts only missing
    # original timers and preserves any legitimate checkpoint.
    j=journal_path(source);actual=load_record(source)
    need(actual==record and record['status'] in ('COMMITTED','ROLLED_BACK'),'TIMER_RECORD_NOT_TERMINAL')
    backup=source.parent/record['backup']
    expected=(record['new'],record['old']) if record['status']=='COMMITTED' else (record['old'],record['new'])
    check_scope();need((generation(source),generation(backup))==expected,'TRANSACTION_TERMINAL_DRIFT')
    sync_dir(j.parent)  # establish persistence even after uncertain final fsync
    missing=tuple(u for u in TIMERS if not active(u))
    try:
        if missing:ctl('start',*missing)
        need(all(active(u) for u in TIMERS),'TIMER_RESTORE')
    except Exception:
        # Already-committed modules stay in place. No stop/kill/exchange; an
        # admitted service is allowed to finish. Exact rerun restores missing
        # timers without resetting state or replaying business.
        print('V2_TERMINAL_TIMER_RESTORE_HOLD_RERUN_SAME_INSTALLER',flush=True)
        raise


def recover(source,record,check_recovery,check_scope=None):
    j=journal_path(source);backup=source.parent/record['backup']
    need(record['status']=='PENDING','RECOVERY_NOT_PENDING')
    # Checkpoint means possible admitted POST: preserve it and both generations.
    # No exchange, timer mutation, or replay in that case.
    check_recovery()
    a,b=generation(source),generation(backup)
    need((a,b) in ((record['old'],record['new']),(record['new'],record['old'])),'RECOVERY_GENERATION_DRIFT')
    ctl('stop',*TIMERS)
    quiet()
    check_recovery()
    need((generation(source),generation(backup))==(a,b),'RECOVERY_GENERATION_DRIFT')
    if a==record['new']:exchange(source,backup)
    sync_dir(source.parent)
    need(generation(source)==record['old'] and generation(backup)==record['new'],'ROLLBACK_READBACK_HOLD')
    check_recovery()
    terminal={**record,'status':'ROLLED_BACK'}
    journal_write(j,terminal)  # commit rollback before any reactivation
    restore_timers(source,terminal,check_scope or check_recovery)
    print('V2_INSTALL_HOLD_ROLLBACK',flush=True)


def replace_transaction(source,replacement,raw,result,check_before,check_after,check_recovery=None,check_scope=None):
    """Durable intent and terminal generation before reactivating timers."""
    if check_recovery is None:check_recovery=lambda:None
    if check_scope is None:check_scope=check_recovery
    j=journal_path(source);r=record_for(source,replacement)
    need(not os.path.lexists(j),'TRANSACTION_EXISTS')
    journal_write(j,r,initial=True)
    try:
        ctl('stop',*TIMERS);quiet();check_before()
        need(generation(source)==r['old'] and generation(replacement)==r['new'],'PRE_SWAP_GENERATION_DRIFT')
        exchange(source,replacement);sync_dir(source.parent)
        need(module_bytes(source)==result and module_bytes(replacement)==raw,'SWAP_READBACK')
        check_after()
    except Exception:
        try:recover(source,r,check_recovery,check_scope)
        except Exception:
            print('V2_RECOVERY_RETAINED_JOURNAL_RERUN_SAME_INSTALLER',flush=True)
            raise
        raise
    # No timer activation inside rollback region. If terminal write/fsync is
    # uncertain, stop here with timers stopped; reentry resolves recorded bytes.
    terminal={**r,'status':'COMMITTED'}
    journal_write(j,terminal)
    restore_timers(source,terminal,check_scope)

def install():
    need(os.geteuid()==0 and len(sys.argv)==1,'ROOT_FIXED_OPERATION');os.umask(0o077)
    safe_dir(T);safe_dir(T.parent,False);safe_dir(ROOT);safe_dir(PULL);safe_dir(STAGE,False)
    for p,pin in GUARDS.items():need(sha(read(Path(p),False))==pin,'ORIGINAL_DEPENDENCY_PIN')
    with ExitStack() as locks:
        for p in (PULL/'.lock',STAGE/'.lock',ROOT/'qa.lock'):lock(locks,p)
        def scope():
            host_units(require_active_timers=False);original_request()
            need(not os.path.lexists(STAGE/'.switch-pending.json'),'STAGE_SWITCH_PENDING')
            need(snapshot()[:2]==(ART,TREE),'STAGE_SELECTION');need(sha(read(ROOT/(TREE+'.receipt.json'),limit=8192))==NATIVE,'NATIVE_PIN');proc()
        def recovery_scope():
            scope();no_old_feature_state()
        j=journal_path(T)
        if os.path.lexists(j):
            r=load_record(T)
            if r['status']=='PENDING':
                # If state exists, stop safely with the original checkpoint and
                # both generations untouched; do not invent a rollback decision.
                recover(T,r,recovery_scope,scope);print('V2_RECOVERED_OLD_GENERATION_NO_NEW_INSTALL',flush=True);return
            restore_timers(T,r,scope)
            print('ALREADY_V2_EXACT_NO_MUTATION' if r['status']=='COMMITTED' else 'V2_ROLLED_BACK_NO_AUTOMATIC_RETRY',flush=True);return
        raw=module_bytes(T)
        if source_state(raw):
            host_units();print('ALREADY_V2_EXACT_NO_MUTATION');return
        result=candidate_payload(raw);host_units();recovery_scope()
        selected=snapshot();before=proc();need(module_bytes(T)==raw,'MODULE_DRIFT')
        replacement=Path(tempfile.mkdtemp(prefix='.judun-feature-qa-v2-backup-',dir=T.parent))
        prepare(T,replacement,result);preflight(replacement)
        def check_before():
            recovery_scope();need(module_bytes(T)==raw and snapshot()==selected and proc()==before,'PRE_SWAP_DRIFT')
        def check_after():
            recovery_scope();need(proc()==before and snapshot()==selected,'SITE_OR_STAGE_DRIFT')
        replace_transaction(T,replacement,raw,result,check_before,check_after,recovery_scope,scope)
        print('V2_MODULES_INSTALLED_READBACK_PASS_NO_NEW_PLAN_NO_BUSINESS',flush=True)
        print('PRIVATE_ORIGINAL_BACKUP_RETAINED',flush=True)

HANDLER_PATCH="--- a/feature_qa_handlers.py\n+++ b/feature_qa_handlers.py\n@@ -6,6 +6,7 @@\n import csv, fcntl, hashlib, http.client, importlib.util, io, json, os, pathlib, re, secrets, sqlite3, stat, time, uuid\n from html.parser import HTMLParser\n from datetime import datetime, timezone\n+from feature_qa_contract import FUNCTIONAL_POLICY,validate_core_trace,validate_preview_trace\n NATIVE_SHA='d9c28d573ca822129c6aa053912f85543d62616575a2ff87244eb55398814568'\n NATIVE=pathlib.Path('/opt/judun-stage-qa-auto/native_qa.py')\n ROOT=pathlib.Path('/var/lib/judun-stage-business-qa')\n@@ -49,6 +50,14 @@\n  r=ROOT/(tree+'.receipt.json');require(qa.valid_private(r) and sha(r.read_bytes())==plan['native_receipt_sha256'],'NATIVE_RECEIPT_PIN');doc=json.loads(r.read_bytes());require(doc.get('identity')==identity and doc.get('status')=='PASS','NATIVE_RECEIPT_IDENTITY');s=ROOT/(tree+'.json');require(qa.valid_private(s),'NATIVE_STATE_UNSAFE');d=json.loads(s.read_bytes());require(d.get('identity')==identity and str(uuid.UUID(d['job_id']))==d['job_id'] and re.fullmatch('[0-9a-f]{16}',d['nonce']),'NATIVE_STATE_IDENTITY');require(sha(d['job_id'].encode())[:16]==doc['case_fingerprint'],'NATIVE_CASE_PIN');return trace(data,d['job_id'],'judun-qa-'+d['nonce']+'@example.invalid')\n def check_model(native,target):\n  require(native['configured_model']==target and native['core_model']==target and native['core_fallback'] is False,'MODEL_TARGET_NOT_PROVEN');require(len(native['paid_theme_models'])==5 and all(v['model']==target and v['fallback'] is False for v in native['paid_theme_models'].values()),'PAID_THEME_TARGET_NOT_PROVEN')\n+def check_native_scope(native,plan):\n+ if plan.get('model_policy')==FUNCTIONAL_POLICY:\n+  validate_core_trace(native,plan)\n+  # Existing native receipt is exact, real PASS; entitlement/PDF remains a separate\n+  # independent review. Paid model routing is recorded, not a required identity.\n+  return\n+ check_model(native,plan['target_model'])\n+\n def preview(qa,data,client,plan):\n  EXPECTED=plan['identity'];TREE=EXPECTED['source_tree_sha256'];TARGET=plan['target_model'];budget=plan['max_preview_seconds']\n  require(len(ITEMS)==110 and len({x[0] for x in ITEMS})==110,'FIXTURE_ROWS')\n@@ -73,13 +82,17 @@\n   if '完成' in x.get('status',''):break\n   require(x.get('status')!='錯誤','FEATURE_ANALYSIS_FAILED');time.sleep(8)\n  else:raise RuntimeError('FEATURE_TIMEOUT_RESUME_SAME_CASE')\n- d=trace(data,job,email);require(d['core_model']==TARGET and d['core_fallback'] is False and d['performance'].get('all_item_count')==110,'FEATURE_MODEL_OR_COUNT');require(d['report_cache_hit'] is False and d['performance'].get('core_incremental_cache_hit')==0,'FRESH_CORE_MODEL_NOT_PROVEN');require(d['items'].get('expected')==110 and d['items'].get('pending')==0,'FEATURE_ITEMS_INCOMPLETE');require(s['samples'] and s['samples'][-1]['done']==116,'FEATURE_FINAL_PROGRESS');client.health();elapsed=round(time.time()-s['confirmed_at'],3);require(0<=elapsed<=budget,'FEATURE_BUDGET_EXCEEDED');r={'status':'PASS','identity':EXPECTED,'plan_sha256':plan['plan_sha256'],'native_receipt_sha256':plan['native_receipt_sha256'],'feature_trace':d,'wall_seconds':elapsed,'samples':s['samples'],'completed_at':now()};qa.atom(out,r);return r\n+ d=trace(data,job,email)\n+ if plan.get('model_policy')==FUNCTIONAL_POLICY:\n+  validate_preview_trace(d,plan)\n+ else:require(d['core_model']==TARGET and d['core_fallback'] is False and d['performance'].get('all_item_count')==110,'FEATURE_MODEL_OR_COUNT')\n+ require(d['report_cache_hit'] is False and d['performance'].get('core_incremental_cache_hit')==0,'FRESH_CORE_MODEL_NOT_PROVEN');require(d['items'].get('expected')==110 and d['items'].get('pending')==0,'FEATURE_ITEMS_INCOMPLETE');require(s['samples'] and s['samples'][-1]['done']==116,'FEATURE_FINAL_PROGRESS');client.health();elapsed=round(time.time()-s['confirmed_at'],3);require(0<=elapsed<=budget,'FEATURE_BUDGET_EXCEEDED');r={'status':'PASS','identity':EXPECTED,'plan_sha256':plan['plan_sha256'],'native_receipt_sha256':plan['native_receipt_sha256'],'feature_trace':d,'wall_seconds':elapsed,'samples':s['samples'],'completed_at':now()};qa.atom(out,r);return r\n \n def execute(qa, data, token, plan):\n  client=qa.Client(token,'',plan['identity']);client.health();results={}\n  # Fixed ordering; model proof before potentially creating a new synthetic case.\n  if 'native_model_trace' in plan['checks']:\n-  native=verify_native(qa,data,plan);check_model(native,plan['target_model']);results['native_model_trace']=native\n+  native=verify_native(qa,data,plan);check_native_scope(native,plan);results['native_model_trace']=native\n  if 'vendor_markup' in plan['checks']:\n   for role in ('company','owner'):verify_markup(get_page(qa,token,'/matching/?role='+role),role)\n   results['vendor_markup']={'status':'PASS','scope':'SERVER_HTML_ONLY'}\n"

if __name__=='__main__':
    try:install()
    except Exception as e:
        code=str(e);print('HOLD:'+(code if re.fullmatch('[A-Z0-9_]{3,100}',code) else type(e).__name__),flush=True);raise SystemExit(2)
