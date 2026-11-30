from pathlib import Path
import hashlib, sys
assert len(sys.argv)==2
b=Path(sys.argv[1]).read_bytes()
assert hashlib.sha256(b).hexdigest()=='dfe648298379b9a6745034728ac33e871bc747099d21eec978b943c390aad9d1'
src=b.decode('utf-8')
start=src.index('def validate(raw,ident,commit):');end=src.index('def run_crypto(',start)
validation='''def validate(raw,ident,commit):
    d=strict(raw);need(type(d) is dict and set(d)=={'schema','scope','release_approval','candidate_commit','identity','results','completed_at'},'FIELDS')
    need(d['schema']=='judun.independent-intake-transaction.v1' and d['scope']==SCOPE and d['release_approval'] is False,'SCOPE')
    need(type(commit) is str and H40.fullmatch(commit) and d['candidate_commit']==commit and d['identity']==ident,'BINDING')
    need(type(ident) is dict and set(ident)=={'version','artifact_id','build_instance_id','source_tree_sha256','count'} and type(ident['count']) is int and ident['count']>0 and H64.fullmatch(ident['source_tree_sha256']),'IDENTITY')
    need(type(d['completed_at']) is str and re.fullmatch(r'\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d{1,6})?\\+00:00',d['completed_at']),'TIME')
    z=d['results'];need(type(z) is dict and set(z)=={'owner','company'},'ROLES')
    flags={'created','idempotent','conflict_rejected','csrf_rejected','bad_withdraw_rejected','withdrawn'}
    for x in z.values():
        need(type(x) is dict and set(x)==flags|{'rows_remaining','events_remaining','case_sha256'},'RESULT_FIELDS')
        need(all(x[k] is True for k in flags) and all(type(x[k]) is int and x[k]==0 for k in ('rows_remaining','events_remaining')) and type(x['case_sha256']) is str and H64.fullmatch(x['case_sha256']),'TRANSACTION_PROOF')
    need(z['owner']['case_sha256']!=z['company']['case_sha256'],'CASE_REUSE')
    return d
'''
src=src[:start]+validation+src[end:]
src=src.replace('Automatic transport of bounded stage-local browser capability','Automatic transport of bounded synthetic intake results').replace('judun-independent-browser-capability-relay','judun-independent-intake-relay').replace('judun-independent-browser-capability','judun-independent-intake').replace('26b69578a62070de2b44d78015a81618b3d9782a5892a1dce4e340b5219f4c3d','02db72d14c8e0bdb28eb1b2fd25f201ffd3c93861da758ea0fb5c780de89e1cf').replace("('capability-'+CAP_PIN+'.py')","('probe-'+CAP_PIN+'.py')").replace('STAGE_LOCAL_ASSETS_SESSION_FORM_INTERACTION_GET_ONLY','STAGE_LOCAL_SYNTHETIC_INTAKE_API_ONLY').replace('judun.independent-browser-capability-cms.v1','judun.independent-intake-cms.v1').replace('judun-browser-capability-evidence','judun-intake-transaction-evidence').replace("(commit+'.attempt')","(commit+'.attempt.json')").replace('CAPABILITY_','INTAKE_').replace('actual browser attempt','actual intake attempt')
# Verify existing receipt even if a prior attempt journal is present; never perform a second write attempt.
sys.stdout.write(src)
