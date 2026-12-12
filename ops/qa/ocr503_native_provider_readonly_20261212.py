# Run only after exact original V3 shell SHA and payload verification.
import ast, hashlib, json, os, re, subprocess, time
from pathlib import Path
T='7d0fb86a64abf809657ded7c47c38efb9d56f9a00d886e54abeeca542a21308a'
C='97123d3c2785edd68884740d8a094c75a8156b72'
A='JUDUN-1.2.207-CUSTOMER-WEB-OCR503-ROUTEFIX-20261212'
D='4a58d3257f71bbba23f90771da5c3a7c6a589f41'
APP_PIN='880f418d53e397432c3ee5e07a557311d42ca1dd87639e659899840d5c5906d5'
START=1797080707 # protected stage request push
END=1797081319 # native observer terminal plus 30 s
V3_PIN='fbf1236095726bd0ca144cc44a9e58eb93ff34a5b84d5a4f51d868e2ad29e2e3'

def prepare(original):
    if hashlib.sha256(original).hexdigest()!=V3_PIN:raise ValueError('ORIGINAL_SHA')
    body=original.decode().split("<<'PY'\n",1)[1].rsplit('\nPY',1)[0]
    node=ast.parse(body)
    last=node.body[-1]
    if not isinstance(last,ast.Expr) or ast.unparse(last)!='checkpoint_main()':raise ValueError('ORIGINAL_ENTRYPOINT')
    node.body.pop() # never execute the old candidate probe
    g={'__name__':'corejson_readonly'}
    exec(compile(node,'original_v3_pinned.py','exec'),g)
    g.update(T=T,C=C,A=A,ID=dict(version='1.2.207',artifact_id=A,build_instance_id=A[6:],source_tree_sha256=T,count=98),SINCE='2026-12-12 13:05:07 UTC',UNTIL='2026-12-12 13:15:19 UTC')
    return g

def fingerprint(g,src,job,ref):
    out=[];n=0
    for x in ast.walk(ast.parse(src)):
        e=x.exc if isinstance(x,ast.Raise) else None
        if not isinstance(e,ast.Call) or not isinstance(e.func,ast.Name) or len(e.args)!=1 or e.keywords:continue
        for a in ast.walk(e.args[0]):
            if not isinstance(a,ast.Constant) or type(a.value) is not str:continue
            n+=1
            r='AN-'+g['sha']((job+'|'+e.func.id+'|'+a.value[:600]).encode('utf-8','replace'))[:10].upper()
            if ref and r==ref:out.append({'line':x.lineno,'exception':e.func.id,'code':a.value if re.fullmatch('[A-Z0-9_]{1,100}',a.value) else 'REDACTED'})
    return {'literal_candidates':n,'matches':out}

def provider_signals(raw, job, ref):
    if not ref:
        return {'matching_records':0,'http_codes':[],'signals':[]}
    codes=set(); signals=set(); count=0
    for line in raw.splitlines():
        try:
            msg=json.loads(line).get('MESSAGE','')
        except (ValueError,AttributeError):
            continue
        if type(msg) is not str or job not in msg:
            continue
        if not (ref in msg or 'Analysis pipeline failed for job '+job in msg or 'Resume pipeline failed for job '+job in msg):
            continue
        count+=1
        for code in re.findall(r'(?i)(?:HTTP(?: status)?[ :]+|(?:http_code|status_code|status|code)[ =:\'"]+)(401|403|408|429|500|502|503|504)\b',msg):
            codes.add(int(code))
        for name,pattern in {'CONNECTION':r'connection|ConnectTimeout|ConnectError','TIMEOUT':r'timeout|timed out|deadline','QUOTA':r'quota|resource_exhausted|rate limit','UNAVAILABLE':r'unavailable','AUTH':r'unauthenticated|permission denied','FORMAT':r'json|parse|decode'}.items():
            if re.search(pattern,msg,re.I):signals.add(name)
    return {'matching_records':count,'http_codes':sorted(codes),'signals':sorted(signals)}

def inspect(g):
    need=g['need'];P=g['P'];stage=g['STAGE'];root=g['ROOT'];rec=g['REC'];old=g['OLD'];tools=g['TOOLS'];hold=g['Hold']
    need(os.geteuid()==0,'ROOT_REQUIRED');need(g['host_check'](),'HOST_NOT_ATTESTED')
    q=g['load'](tools/'native_qa.py',g['NATIVE_PIN']);a=g['load'](tools/'auto.py',g['AUTO_PIN'])
    with g['ExitStack']() as locks:
        a['existing_lock'](locks,g['PULL']/'.lock');a['existing_lock'](locks,stage/'.lock')
        sel=a['snapshot'](stage);need(sel[:2]==(A,T) and not os.path.lexists(stage/'.switch-pending.json'),'STAGE_IDENTITY')
        need(isinstance(sel[2],str) and re.fullmatch('[A-Za-z0-9_.-]{1,180}',sel[2]) and sel[2] not in ('.','..'),'MARKER_KEY')
        paths=(root/(T+'.json'),rec/(T+'.attempt.json'),old/(sel[2]+'.json'))
        raw,(j,n,cookie),ledger=g['evidence_state'](paths)
        receipt=root/(T+'.receipt.json');need(not os.path.lexists(receipt),'RECEIPT_EXISTS_RECONCILE_ONLY')
        need((ledger.get('marker')=='HOLD' and ledger.get('marker_reason')=='QA_EXIT_2') or (ledger.get('attempt_state')=='HOLD' and ledger.get('attempt_code') in ('ORIGINAL_EXIT_2','TERMINAL_PROVIDER')),'ORIGINAL_HOLD_NOT_PROVEN')
        src=(stage/'current').resolve(strict=True);need(src.parent==stage/'releases' and src.name==A+'-'+T,'SNAPSHOT_PATH')
        app=src/'app.py';need(not app.is_symlink() and app.is_file(),'APP_PATH');source=app.read_bytes();need(g['sha'](source)==APP_PIN,'APP_PIN')
        _,data,token=q['read_env']();db=(data/'app_data.db').resolve();need(str(db) in ('/var/lib/private/judun-staging/app_data.db','/var/lib/judun-staging/app_data.db','/var/lib/judun-staging/state/app_data.db'),'DB_SCOPE')
        row,st=g['inspect_case'](db,j,n);pr=g['inspect_progress'](db.parent,j);need(st['confirmed_rows']==4 and st['payment_orders']==0,'SYNTHETIC_FIXTURE')
        g['guard'](q['Client'],j);client=q['Client'](token,'',g['ID']);client.report=cookie;client.health()
        v=client.j('/status/'+j)[0];need(v.get('job_id')==j and (v.get('tier'),v.get('status'))==row,'STATUS_DRIFT')
        live={'score':g['score'](v.get('risk_score')),'provisional':v.get('risk_provisional') is True,'report_present':bool(v.get('report')),'original_score_ok':q['score_ok'](v)}
        _,_,anon=client.call('/status/'+j,anon=True,expect=(200,401,403,404));contract=g['observe_score_contract'](db,j,n,v,q)
        f=fingerprint(g,source,j,st['error']['reference'])
        logs={'available':False}
        if st['error']['reference'] and pr and type(pr.get('started_at')) in (int,float) and type(pr.get('updated_at')) in (int,float):
            start=max(START,int(pr['started_at'])-5);end=min(END,int(pr['updated_at'])+20)
            if start<=end:
                try:
                    z=subprocess.run(['journalctl','-u','judun-staging-isolated.service','--since','@'+str(start),'--until','@'+str(end),'-o','json','--no-pager','-n','600'],capture_output=True,text=True,timeout=15)
                    logs={**g['journal_summary'](z.stdout,j,st['error']['reference']),'provider_signals':provider_signals(z.stdout,j,st['error']['reference']),'exit':z.returncode,'available':z.returncode==0}
                except (OSError,subprocess.TimeoutExpired) as e:logs={'available':False,'error':type(e).__name__}
        v2=client.j('/status/'+j)[0];client.health()
        need(v2.get('job_id')==j and (v2.get('tier'),v2.get('status'))==row and all(v2.get(k)==v.get(k) for k in ('risk_score','risk_provisional','report')),'LIVE_DRIFT')
        need(a['snapshot'](stage)==sel and not os.path.lexists(stage/'.switch-pending.json') and g['evidence_state'](paths)[0]==raw and g['inspect_case'](db,j,n)==(row,st) and g['inspect_progress'](db.parent,j)==pr and not os.path.lexists(receipt),'STATE_CHANGED')
        return {'case':st,'progress':pr,'live':live,'anonymous_status':anon,'completed_anonymous_401':anon==401 if st['status']=='COMPLETE' else None,'score_contract':contract,'fingerprint':f,'stage_journal':logs,'original_native':ledger,'source_pin':True,'old_hold_preserved':True,'writes_performed':0,'analysis_replayed':False}

def main():
    s=time.monotonic();out={'schema':'judun.ocr503-native-provider-readonly.v1','candidate_commit':C,'tree':T,'diagnostic_commit':D,'release_approval':False,'recovery_authorized':False,'diagnostic_hint':'TERMINAL_PROVIDER'}
    try:
        g=prepare(Path('/root/Judun_V3.sh').read_bytes());out.update(inspect(g));out['result']='OBSERVED_NOT_QA_APPROVAL';out['unit_state']=g['service_summary']();out['unit_journal']=g['unit_journal']()
    except Exception as e:
        msg=str(e);out.update(result='HOLD',reason=msg if re.fullmatch(r'(?:[A-Z0-9_]{3,120}|STOP_HTTP_[0-9]{3}_GET_(?:status|health))',msg) else type(e).__name__)
    out['elapsed_s']=round(time.monotonic()-s,3);print(json.dumps(out,ensure_ascii=True),flush=True)
if __name__=='__main__':main()
