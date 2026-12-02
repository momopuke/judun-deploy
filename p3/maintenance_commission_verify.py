"""Independent, read-only commissioning evidence. Not a release approval."""
import ast
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.request import Request, ProxyHandler, build_opener
from urllib.error import HTTPError, URLError
sys.path.insert(0,str(Path(__file__).resolve().parent))
import stage_oidc_client as oidc

REPO='momopuke/judun-deploy'
ORIGIN='https://raw.githubusercontent.com/'+REPO+'/'
INSTALLER='4f88ddfc8abeab8f0cc140be600740303fb82cab/ops/qa/install_maintenance_host_20261201.sh'
INSTALLER_SHA='daca468da98a357eb0b7e804259ce0df60dfc6325af62597a7e81f6b4b791e3a'
PIN='17c8b563d224568447c3af1db57c8bb9ce51dbeac6c21371e909bc3a5635a8db'
SHA40=re.compile(r'[0-9a-f]{40}\Z')
MODULES=('maintenance_gate.py','maintenance_transport.py','receipt_git_transport.py','maintenance_oidc_receipt.py')
FEATURE_BUNDLE=Path(__file__).resolve().parent/'maintenance_feature_diagnostic_bundle.b64'
FEATURE_BUNDLE_SHA='df284601ffcc01c64cc3014a299f9d039534d164f264ee8348cc314ea5dd3280'
FEATURE_BUNDLE_GZIP_SHA='9cac4086c7962b5459ed6d0c8f5dbb8ffe9b075aa1fc043188ff7c747729549c'
READONLY_OPS=('attest_r2','inspect_feature_extraction','verify_existing_native_readiness')


def need(ok, code):
    if not ok: raise ValueError(code)


def sha(raw): return hashlib.sha256(raw).hexdigest()


def get(path, limit):
    url=ORIGIN+path
    client=build_opener(ProxyHandler({}),oidc.NoRedirect())
    with client.open(Request(url,headers={'Cache-Control':'no-cache','Accept-Encoding':'identity'}),timeout=10) as r:
        need(r.status==200 and r.geturl()==url,'FETCH_ORIGIN')
        raw=r.read(limit+1)
    need(0<len(raw)<=limit,'FETCH_SIZE')
    return raw


def extract_reviewed(raw,dest):
    # The host installer is DATA ONLY; never execute it. Exact SHA pins all bytes.
    need(sha(raw)==INSTALLER_SHA,'INSTALLER_PIN')
    payload=raw.split(b"<<'PAYLOAD'\n",1)[1].split(b'\nPAYLOAD\n',1)[0]
    blob=base64.b64decode(b''.join(payload.split()),validate=True)
    with tarfile.open(fileobj=io.BytesIO(blob),mode='r:gz') as z:
        for name in MODULES:
            entries=[m for m in z.getmembers() if m.name==name]
            need(len(entries)==1 and entries[0].isfile() and 0<entries[0].size<=32000,'REVIEWED_MODULE')
            body=z.extractfile(entries[0]).read()
            ast.parse(body)
            (dest/name).write_bytes(body)


def extract_feature_reviewed(raw,dest):
    # Read pinned repository data only, never execute the host installer.
    need(sha(raw)==FEATURE_BUNDLE_SHA,'FEATURE_BUNDLE_PIN')
    blob=base64.b64decode(b''.join(raw.split()),validate=True)
    need(len(blob)<=32768 and sha(blob)==FEATURE_BUNDLE_GZIP_SHA,'FEATURE_BUNDLE_PAYLOAD')
    with tarfile.open(fileobj=io.BytesIO(blob),mode='r:gz') as z:
        members=z.getmembers()
        need(len(members)==11 and len({m.name for m in members})==11,'FEATURE_BUNDLE_MEMBERS')
        for name in MODULES:
            entries=[m for m in members if m.name==name]
            need(len(entries)==1 and entries[0].isfile() and 0<entries[0].size<=32000,'REVIEWED_FEATURE_MODULE')
            body=z.extractfile(entries[0]).read()
            ast.parse(body)
            (dest/name).write_bytes(body)


def immutable_delivery_ref(commit,request_hash):
    need(SHA40.fullmatch(commit) and re.fullmatch(r'[0-9a-f]{64}',request_hash),'REF_BINDING')
    ref='refs/heads/judun-maintenance-receipts/'+commit+'-'+request_hash
    out=subprocess.check_output(['git','-c','credential.helper=','ls-remote','--refs','https://github.com/'+REPO+'.git',ref],timeout=12,text=True).strip()
    if not out:return None
    fields=out.split()
    need(len(fields)==2 and fields[1]==ref and SHA40.fullmatch(fields[0]),'DELIVERY_REF')
    return fields[0]


def await_delivery(commit,raw,request,gate,summary,*,lookup=immutable_delivery_ref,clock=time.monotonic,sleep=time.sleep,token_factory=oidc.github_id_token,fetch=oidc.fetch_health,read=get):
    need(request.get('operation') in READONLY_OPS,'READONLY_COMMISSIONING_ONLY')
    deadline=clock()+(720 if request['operation'] in ('inspect_feature_extraction','verify_existing_native_readiness') else 420)
    while clock()<deadline:
        delivery=lookup(commit,sha(raw))
        if delivery is not None:
            # An existing Git ref does not prove host authentication. A brief
            # gap before the root writer publishes the summary is expected.
            token=token_factory()
            first=fetch('/health/build',token)
            a=first.get('maintenance_receipt')
            if type(a) is dict and a.get('request_id')==request['request_id']:
                need(a.get('delivery_commit')==delivery,'DELIVERY_COMMIT_CONFLICT')
                rb=read(delivery+'/maintenance-receipt.json',8192)
                second=fetch('/health/build',token_factory())
                result=summary.verify_double_read(first,second,raw,rb,expected_request_commit=commit,expected_delivery_commit=delivery)
                need(result=='OIDC_HOST_LEDGER_GIT_BOUND_NOT_RELEASE_APPROVAL','HOST_PROOF')
                receipt=gate.strict(rb)['receipt']
                gate.need(receipt['operation']==request['operation'],'PROOF_OPERATION')
                gate.validate_result(receipt['operation'],receipt['result'])
                return {'schema':'judun.maintenance-commission-proof.v1','result':result,'operation':receipt['operation'],'operation_result':receipt['result'],'request_commit':commit,'request_sha256':sha(raw),'delivery_commit':delivery,'delivery_sha256':sha(rb),'first':a,'second':second['maintenance_receipt'],'run_id':os.environ.get('GITHUB_RUN_ID','fixture')}
        sleep(15)
    raise ValueError('MAINTENANCE_DELIVERY_TIMEOUT_HOLD')


# Read-only V3 advisory format. This is not host-authenticated evidence.
ADVISORY_PHASES = frozenset(('PRIOR_LOOKUP', 'ADMISSION', 'DELIVERY'))
ADVISORY_REASONS = frozenset('''EXPIRED_NOT_ADMITTED ADMISSION_DEFERRED UNCLASSIFIED
IO_PERMISSION IO_MISSING IO_TIMEOUT IO_OTHER SUBPROCESS_TIMEOUT
ROOT_REQUIRED SIZE DUPLICATE_FIELD NONFINITE_JSON SIGNER_PIN SIG_SIZE SIG_ENCODING SIG_LENGTH SIGNATURE FIELDS FEATURE_PLAN_HASH AUDIENCE OPERATION HASH_FIELDS ARTIFACT EXPIRED_OR_FUTURE STATE_PATH STATE_MODE STATE_PARENT REPLAY_OR_UNKNOWN_RESULT LEDGER_RECORD LEDGER_FIELDS LEDGER_IDENTITY LEDGER_QUOTA LEDGER_ENTRY LEDGER_UNSAFE SEMANTIC_UNKNOWN_RESULT DISABLED SNAPSHOT_MISMATCH LOCAL_OPERATION_REGISTRY EXPIRED_BEFORE_ADMISSION PRE_OPERATION_IDENTITY_DRIFT DISABLED_AFTER_RESERVE EXPIRED_AFTER_RESERVE RESULT_OPERATION_MISMATCH POST_OPERATION_IDENTITY_DRIFT LEDGER_RECEIPT_BINDING PIN_PATH PIN_PARENT PIN_FILE PIN_MISMATCH SWITCH_PENDING ORIGINAL_PASS_REQUIRED SNAPSHOT_DRIFT LOCK_CONTRACT_CHANGED ORIGINAL_CONDITION_REJECTED ORIGINAL_CONDITION_HOLD FEATURE_PRIVATE_FILE FEATURE_FILE_SIZE FEATURE_ROUTE FEATURE_PAYMENT_ORDER_PRESENT FEATURE_SOURCE_IDENTITY FEATURE_PLAN_REDIRECT FEATURE_PLAN_PATH FEATURE_PLAN_LIMIT FEATURE_PLAN_ORIGIN FEATURE_PLAN_SIZE FEATURE_PLAN_CHANGED FEATURE_PLAN_SCOPE FEATURE_TREE FEATURE_NATIVE_PIN FEATURE_NATIVE_IDENTITY FEATURE_CHECKPOINT_IDENTITY FEATURE_CASE_IDENTITY FEATURE_FIXTURE FEATURE_CHECKPOINT_CHANGED FETCH_REDIRECT FETCH_PATH_LIMIT FETCH_ORIGIN FETCH_SIZE POINTER_SIZE POINTER_FIELDS POINTER_COMMIT ENVELOPE_SIZE POINTER_CHANGED RETURN_FIELDS RETURN_BINDING RETURN_STATUS RETURN_COMMIT DELIVERY_HEAD DELIVERY_TREE DELIVERY_REF DELIVERY_CONFLICT DELIVERY_READBACK SUMMARY_PATH SUMMARY_PARENT SUMMARY_FIELDS SUMMARY_SCHEMA SUMMARY_ARTIFACT SUMMARY_HASH SUMMARY_COMMIT DELIVERY_RESULT DELIVERY_BYTES SUMMARY_MODE SUMMARY_READBACK MISSING_LEDGER_RECEIPT STALE_CANDIDATE STALE_NATIVE_RECEIPT COMMISSIONING_READONLY_ONLY NATIVE_READINESS_LOCK NATIVE_READINESS_FILE NATIVE_READINESS_IDENTITY NATIVE_READINESS_TARGET NATIVE_READINESS_PIN NATIVE_READINESS_CASE NATIVE_READINESS_ORIGIN NATIVE_READINESS_ROUTE NATIVE_READINESS_REPORT NATIVE_READINESS_PAYMENT NATIVE_READINESS_DRIFT NATIVE_READINESS_DEADLINE NATIVE_READINESS_TIMEOUT'''.split())


def advisory_head(commit, request_hash):
    need(SHA40.fullmatch(commit) and re.fullmatch(r'[0-9a-f]{64}', request_hash), 'ADVISORY_REF_BINDING')
    ref = 'refs/heads/judun-maintenance-holds/' + commit + '-' + request_hash
    out = subprocess.check_output(['git', '-c', 'credential.helper=', 'ls-remote', '--refs',
                                   'https://github.com/' + REPO + '.git', ref],
                                  timeout=8, text=True).strip()
    if not out:
        return None
    fields = out.split()
    need(len(fields) == 2 and fields[1] == ref and SHA40.fullmatch(fields[0]), 'ADVISORY_REF')
    return fields[0]


def git_object_sha(kind, raw):
    return hashlib.sha1(kind.encode() + b' ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()



# The existing urllib timeout is a socket inactivity timeout. A separate
# process gives the advisory-only HTTP read a total execution deadline even
# if DNS, TLS or a trickling response stalls. Keep the positive path untouched.
ADVISORY_HTTP_SECONDS = 10
ADVISORY_READER_CODE = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "import maintenance_commission_verify as q; "
    "sys.stdout.buffer.write(q.get(sys.argv[2], int(sys.argv[3])))"
)


def advisory_read(path, limit):
    need(type(path) is str and re.fullmatch(r'[0-9a-f]{40}/maintenance-hold\.json', path)
         and limit == 8192, 'ADVISORY_READ_SCOPE')
    result = subprocess.run(
        [sys.executable, '-I', '-B', '-c', ADVISORY_READER_CODE,
         str(Path(__file__).resolve().parent), path, str(limit)],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=ADVISORY_HTTP_SECONDS, check=True)
    need(0 < len(result.stdout) <= limit, 'ADVISORY_READ_SIZE')
    return result.stdout


def timeout_advisory(commit, raw, request, gate, *, lookup=advisory_head, read=advisory_read):
    # Caller is main(), after original signature and readonly scope validation.
    # No request mutation, host operation, OIDC request, replay or release authority.
    need(request.get('operation') in READONLY_OPS and gate.strict(raw) == request, 'ADVISORY_REQUEST_BINDING')
    need(SHA40.fullmatch(commit), 'ADVISORY_REQUEST_COMMIT')
    digest = sha(raw)
    head = lookup(commit, digest)
    if head is None:
        return None
    need(type(head) is str and SHA40.fullmatch(head), 'ADVISORY_HEAD')
    body = read(head + '/maintenance-hold.json', 8192)
    data = gate.strict(body)
    need(type(data) is dict, 'ADVISORY_BODY')
    phase, reason = data.get('phase'), data.get('reason')
    need(type(phase) is str and type(reason) is str and phase in ADVISORY_PHASES
         and reason in ADVISORY_REASONS, 'ADVISORY_ENUM')
    expected = {'schema': 'judun.maintenance-negative-observation.v1',
                'status': 'GIT_ADVISORY_ONLY_NOT_HOST_PROOF', 'request_commit': commit,
                'request_sha256': digest, 'request_id': request['request_id'],
                'operation': request['operation'], 'artifact': request['artifact'],
                'tree': request['tree'], 'native_receipt_sha256': request['receipt_sha256'],
                'phase': phase, 'reason': reason}
    need(data == expected and body == json.dumps(expected, sort_keys=True, separators=(',', ':'),
                                                 ensure_ascii=True).encode() + b'\n', 'ADVISORY_BODY_BINDING')
    # Reconstruct the exact deterministic V3 single-file tree and root commit.
    blob = git_object_sha('blob', body)
    tree = git_object_sha('tree', b'100644 maintenance-hold.json\0' + bytes.fromhex(blob))
    commit_body = (f'tree {tree}\n'
                   'author Judun Maintenance Advisory <judun-qa@users.noreply.github.com> 946684800 +0000\n'
                   'committer Judun Maintenance Advisory <judun-qa@users.noreply.github.com> 946684800 +0000\n'
                   '\nFixed maintenance negative observation\n').encode()
    need(git_object_sha('commit', commit_body) == head, 'ADVISORY_OBJECT_BINDING')
    need(lookup(commit, digest) == head, 'ADVISORY_REF_DRIFT')
    return {'status': 'ADVISORY_OBSERVED_NOT_HOST_PROOF', 'request_commit': commit,
            'request_sha256': digest, 'delivery_commit': head, 'body_sha256': sha(body),
            'phase': phase, 'reason': reason, 'oidc_pass': False, 'release_authorized': False}


def await_or_report_advisory(commit, raw, request, gate, summary, *,
                             await_positive=await_delivery, inspect=timeout_advisory):
    # Positive proof retains its existing precedence and checks. Advisory is only
    # read once after a specific positive timeout; it cannot return success.
    try:
        return await_positive(commit, raw, request, gate, summary)
    except ValueError as exc:
        if str(exc) != 'MAINTENANCE_DELIVERY_TIMEOUT_HOLD':
            raise
    try:
        advisory = inspect(commit, raw, request, gate)
    except Exception:
        raise ValueError('MAINTENANCE_ADVISORY_UNVERIFIED_HOLD') from None
    if advisory is None:
        raise ValueError('MAINTENANCE_DELIVERY_TIMEOUT_HOLD')
    print(json.dumps(advisory, sort_keys=True), flush=True)
    raise ValueError('MAINTENANCE_ADVISORY_OBSERVED_NOT_HOST_PROOF_HOLD')


def commissioning_commit(p):
    need(type(p) is dict and set(p)=={'maintenance_commit'},'POINTER')
    commit=p['maintenance_commit']
    need(commit is not None,'NO_MAINTENANCE_REQUEST_HOLD')
    need(type(commit) is str and SHA40.fullmatch(commit),'COMMIT')
    return commit


def main():
    # Only the trusted main workflow may call this program. The host independently
    # enforces the original signature and refuses all mutation in commissioning.
    need(os.environ.get('GITHUB_REPOSITORY')==REPO and os.environ.get('GITHUB_REF')=='refs/heads/main','RUNNER_SCOPE')
    with tempfile.TemporaryDirectory(prefix='judun-reviewed-maintenance-') as d:
        dest=Path(d)
        extract_feature_reviewed(FEATURE_BUNDLE.read_bytes(),dest)
        sys.path.insert(0,str(dest))
        import maintenance_gate as gate
        import maintenance_transport as transport
        import maintenance_oidc_receipt as summary
        p=gate.strict(Path('ops/maintenance-request.json').read_bytes())
        commit=commissioning_commit(p)
        observed=transport.load_request(transport.fetch_fixed)
        need(observed is not None and observed[0]==commit,'POINTER_SUPERSEDED')
        _,raw,sig=observed
        public=Path('keys/release_signing_public.pem').read_bytes()
        request=gate.decode(raw,sig,public,time.time(),PIN,historical=True)
        need(request['operation'] in READONLY_OPS,'READONLY_COMMISSIONING_ONLY')
        result=await_or_report_advisory(commit,raw,request,gate,summary)
        latest=gate.strict(transport.fetch_fixed(transport.POINTER,2048))
        need(latest==p,'POINTER_SUPERSEDED')
        result['signature_sha256']=sha(sig)
        print(json.dumps(result,sort_keys=True),flush=True)
        (Path(os.environ['RUNNER_TEMP'])/'judun-maintenance-commission-proof.json').write_text(json.dumps(result,sort_keys=True)+'\n')

if __name__=='__main__':main()
