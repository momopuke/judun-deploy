"""Declarative supplemental QA contract. Does not install or execute any service."""
import json, re, hashlib, subprocess, tempfile
from pathlib import Path
SCHEMA='judun.feature-qa-plan.v1'
FUNCTIONAL_SCHEMA='judun.feature-qa-plan.v2'
FUNCTIONAL_POLICY='functional_core_with_signed_routes'
MODEL_ID=re.compile(r'gemini-[a-z0-9.-]{1,100}\Z')
ORIGINAL_PUB_SHA='17c8b563d224568447c3af1db57c8bb9ce51dbeac6c21371e909bc3a5635a8db'
ALLOWED=('vendor_markup','native_model_trace','preview_110')
class Reject(ValueError): pass
def require(ok, reason):
    if not ok: raise Reject(reason)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def decode(raw):
    require(0<len(raw)<=8192,'PLAN_SIZE')
    def pairs(items):
        obj=dict(items);require(len(items)==len(obj),'DUPLICATE_KEY');return obj
    try: return json.loads(raw,object_pairs_hook=pairs)
    except (UnicodeError,json.JSONDecodeError): raise Reject('PLAN_JSON') from None
def verify_signature(raw,sig,pub,pin=ORIGINAL_PUB_SHA):
    require(sha(pub)==pin,'SIGNER_PIN');require(len(sig)==64,'SIGNATURE_SIZE')
    with tempfile.TemporaryDirectory() as d:
        root=Path(d)
        for name,b in [('plan',raw),('sig',sig),('pub',pub)]: (root/name).write_bytes(b)
        p=subprocess.run(['openssl','pkeyutl','-verify','-pubin','-inkey',str(root/'pub'),'-rawin','-in',str(root/'plan'),'-sigfile',str(root/'sig')],capture_output=True,timeout=10)
        require(p.returncode==0,'SIGNATURE_INVALID')
def plan_scope(d):
    # A new signed schema is required. Legacy plans never gain a fallback waiver.
    fields={'schema','identity','checks','target_model','max_preview_seconds'}
    require(type(d) is dict and d.get('schema') in (SCHEMA,FUNCTIONAL_SCHEMA),'PLAN_SCHEMA')
    functional=d['schema']==FUNCTIONAL_SCHEMA
    require(set(d)==fields | ({'model_policy','allowed_core_models'} if functional else set()),'PLAN_FIELDS')
    model=d['target_model'];require(type(model) is str and MODEL_ID.fullmatch(model),'MODEL_ID')
    if not functional:return {}
    require(d['model_policy']==FUNCTIONAL_POLICY,'MODEL_POLICY')
    models=d['allowed_core_models']
    require(type(models) is list and 1<=len(models)<=4 and all(type(m) is str and MODEL_ID.fullmatch(m) for m in models) and len(set(models))==len(models),'MODEL_ALLOWLIST')
    require(model in models,'CONFIGURED_MODEL_NOT_ALLOWED')
    return {'model_policy':FUNCTIONAL_POLICY,'allowed_core_models':models}

def validate_core_trace(trace,plan):
    """V2 only: exact configured route, explicit fallback, fresh result."""
    require(type(trace) is dict,'CORE_TRACE')
    target=plan['target_model'];observed=trace.get('core_model');fallback=trace.get('core_fallback')
    require(trace.get('configured_model')==target,'CONFIGURED_MODEL_NOT_PROVEN')
    require(type(observed) is str and observed in plan['allowed_core_models'],'CORE_MODEL_NOT_ALLOWED')
    require(type(fallback) is bool and fallback==(observed!=target),'CORE_FALLBACK_NOT_PROVEN')
    performance=trace.get('performance')
    require(type(performance) is dict and trace.get('report_cache_hit') is False and type(performance.get('core_incremental_cache_hit')) is int and performance['core_incremental_cache_hit']==0,'FRESH_CORE_MODEL_NOT_PROVEN')


def validate_preview_trace(trace,plan):
    validate_core_trace(trace,plan)
    require(type(trace['performance'].get('all_item_count')) is int and trace['performance']['all_item_count']==110,'FEATURE_MODEL_OR_COUNT')
    items=trace.get('items')
    require(type(items) is dict and all(type(items.get(k)) is int and items[k]==v for k,v in [('expected',110),('completed',110),('pending',0)]),'FEATURE_ITEMS_INCOMPLETE')


def validate(raw,sig,pub,identity,native_receipt,*,pin=ORIGINAL_PUB_SHA):
    verify_signature(raw,sig,pub,pin)
    d=decode(raw)
    scope=plan_scope(d)
    i=d['identity'];require(type(i) is dict and set(i)=={'version','artifact_id','build_instance_id','source_tree_sha256','count'},'IDENTITY_FIELDS')
    require(i==identity,'IDENTITY_MISMATCH')
    require(type(i['version']) is str and re.fullmatch(r'1\.2\.[0-9]+',i['version']),'VERSION')
    for k in ('artifact_id','build_instance_id'):
        require(type(i[k]) is str and re.fullmatch(r'[A-Za-z0-9._-]{1,160}',i[k]),'ID_FORMAT')
    require(type(i['source_tree_sha256']) is str and re.fullmatch('[0-9a-f]{64}',i['source_tree_sha256']),'TREE')
    require(type(i['count']) is int and 1<=i['count']<=2000,'FILE_COUNT')
    r=decode(native_receipt);require(type(r) is dict and r.get('status')=='PASS' and r.get('identity')==identity,'NATIVE_RECEIPT')
    c=d['checks'];require(type(c) is list and 0<len(c)<=len(ALLOWED) and all(type(x) is str and x in ALLOWED for x in c) and len(set(c))==len(c),'CHECK_ALLOWLIST')
    require(not scope or set(c)==set(ALLOWED),'FUNCTIONAL_ALL_CHECKS_REQUIRED')
    require('preview_110' not in c or 'native_model_trace' in c,'CHECK_DEPENDENCY')
    model=d['target_model'];require(type(model) is str and re.fullmatch(r'gemini-[a-z0-9.-]{1,100}',model),'MODEL_ID')
    limit=d['max_preview_seconds'];require(type(limit) is int and 30<=limit<=900,'TIME_BUDGET')
    return {'identity':i,'checks':c,'target_model':model,'max_preview_seconds':limit,'plan_sha256':sha(raw),'native_receipt_sha256':sha(native_receipt),**scope}
