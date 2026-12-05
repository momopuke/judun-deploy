"""Additional trusted-base guard for v195 and subsequent signed feature plans.
Does not alter the original three-file production release contract.
"""
import base64,re
from feature_evidence import need,sha,identity,hash_ok,verify_review,ORIGINAL_PIN
from feature_qa_contract import decode,verify_signature,ALLOWED,plan_scope,FUNCTIONAL_POLICY
V195_TREE='36c9920d2bab3e66defca3d5da10c600a4188f4b887ae2206bf741e95de3a292'

V196_TREE='e9980a9cf1c0afa3f7ed052f80ff5f65e9d63f429607dd24839093e1790a9305'
V197_TREE='3ce58d45734dd0681903413f3b8639747215d4007573c2c24a50a0f3a50f9172'
V198_TREE='cfb294badd93cc0206b7ecb0c5b8beeb9c1ec1242af65e8442074619d1e322ef'
V199_TREE='8552b7bdbd2defa4240988765a637526102155b14a7ae58d5ece3ac6cfe5c962'
MANDATORY_FEATURE_MIN_PATCH=195
MANDATORY_FEATURE_TREES=frozenset({V195_TREE,V196_TREE,V197_TREE,V198_TREE,V199_TREE})

def mandatory(i):
    return int(i['version'].split('.')[2]) >= MANDATORY_FEATURE_MIN_PATCH or i['source_tree_sha256'] in MANDATORY_FEATURE_TREES

def target_identity(target):
    return identity({'version':target['expected_display_version'].removeprefix('v'),'artifact_id':target['target_artifact_id'],'build_instance_id':target['target_build_instance_id'],'source_tree_sha256':target['expected_source_tree_sha256'],'count':target['expected_managed_file_count']})

def paths(target):
    tree=target_identity(target)['source_tree_sha256'];p='ops/feature-qa-plans/'+tree;r='ops/feature-qa-reviews/'+tree
    return (p+'.json',p+'.json.sig.b64',r+'.json',r+'.json.sig.b64')

def required(target,exists):
    p=paths(target);i=target_identity(target)
    # These three established feature checks are persistent regressions for the
    # supported 1.2 lineage from v195 onward, not one-off version exceptions.
    # Historical exact trees remain mandatory even under a different version.
    # Partial feature-control artifacts also fail closed on older versions.
    return mandatory(i) or any(exists(x) for x in p)

def signed(raw,sig_b64,pub,pin):
    need(type(sig_b64) is bytes and 0<len(sig_b64)<=1024,'FEATURE_SIGNATURE_SIZE')
    sig=base64.b64decode(b''.join(sig_b64.split()),validate=True);verify_signature(raw,sig,pub,pin);return sig

def verify_plan(target,raw,sig_b64,public_key,*,pin=ORIGINAL_PIN):
    i=target_identity(target);signed(raw,sig_b64,public_key,pin);plan=decode(raw)
    scope=plan_scope(plan)
    need(plan['identity']==i,'FEATURE_PLAN_IDENTITY')
    checks=plan['checks'];need(type(checks) is list and 0<len(checks)<=len(ALLOWED) and all(type(x) is str and x in ALLOWED for x in checks) and len(set(checks))==len(checks),'FEATURE_PLAN_CHECKS')
    need(not (mandatory(i) or scope) or set(checks)==set(ALLOWED),'MANDATORY_ALL_CHECKS_REQUIRED')
    need('preview_110' not in checks or 'native_model_trace' in checks,'FEATURE_PLAN_DEPENDENCY')
    need(type(plan['target_model']) is str and re.fullmatch(r'gemini-[a-z0-9.-]{1,100}',plan['target_model']) and type(plan['max_preview_seconds']) is int and 30<=plan['max_preview_seconds']<=900,'FEATURE_PLAN_LIMITS')
    return scope

def verify(target,read_blob,public_key,attested,*,pin=ORIGINAL_PIN):
    i=target_identity(target);p,ps,r,rs=paths(target);raw=read_blob(p,8192)
    scope=verify_plan(target,raw,read_blob(ps,1024),public_key,pin=pin)
    n=attested.get('native_qa') or {};builds=attested.get('feature_qa_builds')
    need(n.get('native_qa_status')=='PASS' and hash_ok(n.get('native_qa_receipt_sha256')) and type(n.get('native_qa_file_count')) is int and n['native_qa_file_count']==i['count'],'FEATURE_NATIVE_REQUIRED')
    need(type(builds) is list and len(builds)==2 and all(type(b) is dict for b in builds),'FEATURE_OIDC_DOUBLE_READ_REQUIRED')
    f=builds[0];need(hash_ok(f.get('feature_receipt_sha256')) and f.get('feature_plan_sha256')==sha(raw),'FEATURE_RECEIPT_REQUIRED')
    proof={'identity':i,'native_receipt_sha256':n['native_qa_receipt_sha256'],'plan_sha256':sha(raw),'feature_receipt_sha256':f['feature_receipt_sha256'],'feature_qa_status':'EVIDENCE_READY_NOT_RELEASE_APPROVAL'}
    approval=read_blob(r,8192);sig=base64.b64decode(b''.join(read_blob(rs,1024).split()),validate=True)
    need(verify_review(approval,sig,public_key,proof,target['candidate_acceptance_sha256'],*builds,pin=pin,functional=scope.get('model_policy')==FUNCTIONAL_POLICY),'FEATURE_REVIEW_REQUIRED')
    return proof['feature_receipt_sha256']
