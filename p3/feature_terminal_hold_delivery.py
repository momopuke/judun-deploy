#!/usr/bin/env python3
"""Publish bounded, negative-only native-model or expired preview evidence, using the existing stage delivery timer.
No business POST, receipt modification, model call, production access or release approval.
"""
import base64, hashlib, json, math, os, re, sqlite3, stat, sys, tempfile, time, uuid
from pathlib import Path
from contextlib import ExitStack, closing

FEATURE=Path('/opt/judun-feature-qa')
PINS={
    'feature_delivery_worker.py':'3fa74e7963983934a31ce3daa1c4fe55b5a7fb26a6a0e5497d114f6bacfa05c2',
    'feature_qa_handlers.py':'4ed792c9cca5d913936eb6021f708a6a1b62663e0cff3ea8ed44de0c5d0f6ec3',
    'feature_qa_runner.py':'fc4ca8afe58c454286281f7e81e2613eb1e552f505d05b2e63c5fa4a0ae6e7df',
    'feature_qa_contract.py':'9ed666005f4e7d965a7e6db52ccd5177558b3b816f34dd9f605011e4c5a8a4ef',
    'feature_evidence.py':'ed4f4591c81016096748654db8e739c9d6c419909f12930e7c0955ac590801b3',
    'feature_summary.py':'4dec67ef6bc70245216def2a2e9cc34f636b6f344da740a9ed481acbfd7b2fc2',
}
HEX=re.compile('[a-f0-9]{64}')
COMMIT=re.compile('[a-f0-9]{40}')
THEMES={'g1','g2','g3','g4','g5'}

def need(ok,code):
    if not ok:raise ValueError(code)
def sha(b):return hashlib.sha256(b).hexdigest()
def raw_doc(d):return (json.dumps(d,sort_keys=True,separators=(',',':'))+'\n').encode()

def classify(plan,native,commit):
    if 'native_model_trace' not in plan['checks']:return None
    if plan.get('model_policy')=='functional_core_with_signed_routes':
        from feature_qa_contract import validate_core_trace
        try:
            validate_core_trace(native,plan)
        except ValueError as exc:
            code=str(exc)
            need(code in {'CORE_TRACE','CONFIGURED_MODEL_NOT_PROVEN','CORE_MODEL_NOT_ALLOWED','CORE_FALLBACK_NOT_PROVEN','FRESH_CORE_MODEL_NOT_PROVEN'},'FUNCTIONAL_HOLD_CODE')
        else:
            return None
        tree=plan['identity']['source_tree_sha256']
        need(COMMIT.fullmatch(commit) and all(HEX.fullmatch(plan[k]) for k in ('plan_sha256','native_receipt_sha256')) and HEX.fullmatch(tree),'IDENTITY')
        return {'schema':'judun.feature-terminal-hold.v2','status':'HOLD','code':code,
                'candidate_commit':commit,'tree':tree,
                'plan_sha256':plan['plan_sha256'],'native_receipt_sha256':plan['native_receipt_sha256'],
                'release_approval':False}
    target=plan['target_model']
    paid=native.get('paid_theme_models')
    need(type(paid) is dict and set(paid)<=THEMES and all(type(v) is dict for v in paid.values()),'TRACE_SCHEMA')
    fields={'configured_target':native.get('configured_model')==target,
            'core_target':native.get('core_model')==target,
            'core_no_fallback':native.get('core_fallback') is False,
            'paid_present':len(paid),
            'paid_target':sum(v.get('model')==target for v in paid.values()),
            'paid_no_fallback':sum(v.get('fallback') is False for v in paid.values())}
    if not all(fields[k] for k in ('configured_target','core_target','core_no_fallback')):
        code='MODEL_TARGET_NOT_PROVEN'
    elif any(fields[k]!=5 for k in ('paid_present','paid_target','paid_no_fallback')):
        code='PAID_THEME_TARGET_NOT_PROVEN'
    else:return None
    tree=plan['identity']['source_tree_sha256']
    need(COMMIT.fullmatch(commit) and all(HEX.fullmatch(plan[k]) for k in ('plan_sha256','native_receipt_sha256')) and HEX.fullmatch(tree),'IDENTITY')
    return {'schema':'judun.feature-terminal-hold.v1','status':'HOLD','code':code,
            'candidate_commit':commit,'tree':tree,
            'plan_sha256':plan['plan_sha256'],'native_receipt_sha256':plan['native_receipt_sha256'],
            'trace_counts':fields,'release_approval':False}

def expired_preview(w, plan, data, commit, now):
    """Describe the existing synthetic job only. Never infer its completion time."""
    if plan.get('model_policy') != 'functional_core_with_signed_routes' or 'preview_110' not in plan['checks']:
        return None
    tree = plan['identity']['source_tree_sha256']
    receipt = w.ROOT / (tree + '.feature110.receipt.json')
    checkpoint = w.ROOT / (tree + '.feature110.json')
    if os.path.lexists(receipt) or not os.path.lexists(checkpoint):
        return None
    state = json.loads(w.read(checkpoint, 131072))
    need(state.get('identity') == plan['identity'] and state.get('plan_sha256') == plan['plan_sha256'], 'PREVIEW_BINDING')
    if state.get('phase') != 'confirmed':
        return None
    started = state.get('confirmed_at')
    need(type(started) in (int, float) and math.isfinite(started) and 0 < started <= now, 'PREVIEW_CLOCK')
    if now - started <= plan['max_preview_seconds']:
        return None
    job, nonce = state.get('job_id'), state.get('nonce')
    need(type(job) is str and str(uuid.UUID(job)) == job and type(nonce) is str and
         re.fullmatch('[0-9a-f]{16}', nonce), 'PREVIEW_CASE_IDENTITY')
    path = data / 'app_data.db'
    need(path.is_file() and not path.is_symlink(), 'PREVIEW_DATABASE')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        row = db.execute('SELECT tier,status FROM jobs WHERE id=? AND contact_email=?',
                         (job, 'judun-feature110-' + nonce + '@example.invalid')).fetchone()
        need(row and row[0] == 'free', 'PREVIEW_CASE_BINDING')
        if row[1] not in ('完成', '錯誤'):
            return None
        need(not db.execute('SELECT 1 FROM payment_orders WHERE job_id=? LIMIT 1', (job,)).fetchone(),
             'PREVIEW_PAYMENT_ORDER')
        if row[1] == '錯誤':
            code = 'PREVIEW_FAILED_WITHOUT_TIMELY_RECEIPT'
        else:
            raw = db.execute("SELECT json_extract(evaluated_data,'$.full_item_analysis') FROM jobs WHERE id=?",
                             (job,)).fetchone()[0]
            counts = json.loads(raw) if isinstance(raw, str) else None
            need(type(counts) is dict and all(type(counts.get(k)) is int for k in
                 ('expected', 'completed', 'pending')) and counts['expected'] == 110 and
                 0 <= counts['completed'] <= 110 and counts['completed'] + counts['pending'] == 110,
                 'PREVIEW_COUNTS')
            code = ('PREVIEW_COMPLETE_WITHOUT_TIMELY_RECEIPT' if counts['pending'] == 0
                    else 'PREVIEW_PARTIAL_WITHOUT_TIMELY_RECEIPT')
    return {'schema': 'judun.feature-terminal-hold.v2', 'status': 'HOLD', 'code': code,
            'candidate_commit': commit, 'tree': tree, 'plan_sha256': plan['plan_sha256'],
            'native_receipt_sha256': plan['native_receipt_sha256'], 'release_approval': False}

def branch_for(d):
    need(d.get('status')=='HOLD' and d.get('release_approval') is False and HEX.fullmatch(d['tree']),'NOT_HOLD')
    return 'refs/heads/judun-feature-hold/'+d['tree']+'-'+sha(raw_doc(d))

def capture(w,h,a,l):
    with ExitStack() as s:
        a['existing_lock'](s,w.PULL/'.lock');a['existing_lock'](s,w.STAGE/'.lock');a['existing_lock'](s,w.ROOT/'qa.lock')
        selected=a['snapshot'](w.STAGE)
        commit=l['commit_of'](l['fetch'](l['POINTER'],2048));prefix=commit+'/staging/candidate'
        pub=w.read(w.PUB,8192,False)
        with tempfile.TemporaryDirectory() as d:
            ident=l['verified'](l['fetch'](prefix+'.json',8192),l['fetch'](prefix+'.json.sig.b64',1024),pub,w.ORIGINAL_PUB_SHA,Path(d))
        tree=ident['source_tree_sha256'];need(selected[:2]==(ident['artifact_id'],tree),'STAGE_SELECTION')
        if os.path.lexists(w.ROOT/(tree+'.feature-qa.receipt.json')):return None
        r=w.ROOT/(tree+'.receipt.json')
        if not r.exists():return None
        path='main/ops/feature-qa-plans/'+tree
        native=w.read(r,8192)
        plan=w.validate(l['fetch'](path+'.json',8192),base64.b64decode(b''.join(l['fetch'](path+'.json.sig.b64',1024).split()),validate=True),pub,ident,native)
        if 'native_model_trace' not in plan['checks']:return None
        qa=h.module();_,data,token=qa.read_env();qa.Client(token,'',ident).health()
        doc=classify(plan,h.verify_native(qa,data,plan),commit)
        if doc is None:
            doc = expired_preview(w, plan, data, commit, time.time())
            if doc is not None:
                need(sha(l['fetch'](path+'.json',8192)) == plan['plan_sha256'], 'PREVIEW_PLAN_CHANGED')
        need(a['snapshot'](w.STAGE)==selected and l['commit_of'](l['fetch'](l['POINTER'],2048))==commit and sha(w.read(r,8192))==plan['native_receipt_sha256'],'STAGE_CHANGED')
        return doc

def deliver(x,doc,state,env,remote):
    raw=raw_doc(doc);ref=branch_for(doc);work=state/('hold-'+sha(raw));work.mkdir(mode=0o700,exist_ok=True);x.secure_dir(work)
    repo=work/'repo'
    if not repo.exists():
        with tempfile.TemporaryDirectory(dir=work) as d:
            p=Path(d)/'repo';p.mkdir(mode=0o700)
            x.git(['init','-q'],p,env);x.t.save_new(p/'diagnostic.json',raw)
            x.git(['add','--','diagnostic.json'],p,env)
            x.git(['-c','user.name=Judun QA HOLD Export','-c','user.email=judun-qa@users.noreply.github.com','commit','-qm','Stage model QA terminal HOLD; not release approval'],p,env)
            os.rename(p,repo)
    x.secure_dir(repo)
    need(x.git(['ls-tree','-r','--name-only','HEAD'],repo,env).splitlines()==['diagnostic.json'],'TREE_CONTENT')
    need((repo/'diagnostic.json').read_bytes()==raw and x.git(['hash-object',str(repo/'diagnostic.json')],repo,env)==x.git(['rev-parse','HEAD:diagnostic.json'],repo,env),'CACHE_MISMATCH')
    head=x.git(['rev-parse','HEAD'],repo,env)
    def remote_head():
        z=x.git(['ls-remote','--refs',remote,ref],repo,env)
        if not z:return ''
        f=z.split();need(len(f)==2 and f[1]==ref,'REMOTE_REF');return f[0]
    prior=remote_head();need(not prior or prior==head,'REMOTE_CONFLICT')
    if not prior:x.git(['push',remote,head+':'+ref],repo,env,180)
    need(remote_head()==head,'REMOTE_READBACK')
    return head

def main():
    need(os.geteuid()==0,'ROOT_REQUIRED');os.umask(0o077)
    s=FEATURE.lstat();need(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not(s.st_mode&0o077),'UNSAFE_DIR')
    for name,pin in PINS.items():
        p=FEATURE/name;s=p.lstat()
        need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not(s.st_mode&0o077) and sha(p.read_bytes())==pin,'TOOL_PIN')
    sys.path.insert(0,str(FEATURE))
    import feature_delivery_worker as w
    import feature_qa_handlers as h
    x=w.original_exporter();x.secure_dir(w.STATE)
    a=w.load('auto.py',w.AUTO_SHA);l=w.load('launcher.py',w.LAUNCHER_SHA)
    with ExitStack() as s:
        lock=w.STATE/'worker.lock';fd=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600);os.close(fd);x.lock(s,lock)
        doc=capture(w,h,a,l)
        if doc is None:print('FEATURE_TERMINAL_HOLD_NOT_PRESENT',flush=True);return
        head=deliver(x,doc,w.STATE,x.env_for(w.STATE),w.REMOTE)
        print('FEATURE_TERMINAL_HOLD_EXPORTED',doc['code'],head,flush=True)
if __name__=='__main__':
    try:main()
    except BlockingIOError:print('FEATURE_TERMINAL_HOLD_BUSY')
    except Exception as e:
        m=str(e);print('FEATURE_TERMINAL_HOLD_EXPORT_ERROR',m if re.fullmatch('[A-Z0-9_]{3,100}',m) else type(e).__name__)
        sys.exit(2)
