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


def immutable_delivery_ref(commit,request_hash):
    need(SHA40.fullmatch(commit) and re.fullmatch(r'[0-9a-f]{64}',request_hash),'REF_BINDING')
    ref='refs/heads/judun-maintenance-receipts/'+commit+'-'+request_hash
    out=subprocess.check_output(['git','-c','credential.helper=','ls-remote','--refs','https://github.com/'+REPO+'.git',ref],timeout=12,text=True).strip()
    if not out:return None
    fields=out.split()
    need(len(fields)==2 and fields[1]==ref and SHA40.fullmatch(fields[0]),'DELIVERY_REF')
    return fields[0]


def await_delivery(commit,raw,request,gate,summary,*,lookup=immutable_delivery_ref,clock=time.monotonic,sleep=time.sleep,token_factory=oidc.github_id_token,fetch=oidc.fetch_health,read=get):
    deadline=clock()+420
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
                return {'schema':'judun.maintenance-commission-proof.v1','result':result,'request_commit':commit,'request_sha256':sha(raw),'delivery_commit':delivery,'delivery_sha256':sha(rb),'first':a,'second':second['maintenance_receipt'],'run_id':os.environ.get('GITHUB_RUN_ID','fixture')}
        sleep(15)
    raise ValueError('MAINTENANCE_DELIVERY_TIMEOUT_HOLD')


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
        extract_reviewed(get(INSTALLER,65536),dest)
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
        need(request['operation']=='attest_r2','READONLY_COMMISSIONING_ONLY')
        result=await_delivery(commit,raw,request,gate,summary)
        latest=gate.strict(transport.fetch_fixed(transport.POINTER,2048))
        need(latest==p,'POINTER_SUPERSEDED')
        result['signature_sha256']=sha(sig)
        print(json.dumps(result,sort_keys=True),flush=True)
        (Path(os.environ['RUNNER_TEMP'])/'judun-maintenance-commission-proof.json').write_text(json.dumps(result,sort_keys=True)+'\n')

if __name__=='__main__':main()
