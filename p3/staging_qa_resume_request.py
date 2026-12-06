"""Owner issue or original encrypted delivery wakeup to existing read-only QA workflow."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import hashlib
import time
from urllib.error import HTTPError
from urllib.request import Request, HTTPRedirectHandler, build_opener

REPO = 'momopuke/judun-deploy'
REPO_ID = 1404145305
OWNER_ID = 126347129
OWNER = 'momopuke'
BASE = 'https://api.github.com/repos/' + REPO
WORKFLOW = '/actions/workflows/verify-v1286-live.yml'
WORKFLOW_ID = 374792541
DELIVERY_ID = 438849515
DELIVERY_NAME = 'Judun encrypted feature QA delivery'
DELIVERY_BRANCH = re.compile(r'judun-feature-qa-evidence/([0-9a-f]{64})-([0-9a-f]{64})\Z')
RECIPIENT_PIN = 'f328e4787ba44d6c8a38cfec942f0b5b8f3d8f22312fbb22cbb6ea4a5597f27d'
SHA256 = re.compile(r'[0-9a-f]{64}\Z')
ACTIVE_STATES = ('queued', 'requested', 'waiting', 'pending', 'in_progress')
COMMAND = re.compile(r'JUDUN_QA_RESUME ([0-9a-f]{40})\Z')


def need(ok, code):
    if not ok:
        raise ValueError(code)


def unique(pairs):
    obj = dict(pairs)
    need(len(obj) == len(pairs), 'QA_RELAY_DUPLICATE_JSON')
    return obj


def candidate(event, env, now):
    repo, issue, comment, sender = (event[k] for k in ('repository', 'issue', 'comment', 'sender'))
    need(env.get('GITHUB_EVENT_NAME') == 'issue_comment' and
         env.get('GITHUB_REF') == 'refs/heads/main' and
         env.get('GITHUB_REPOSITORY') == REPO and
         env.get('GITHUB_ACTOR_ID') == str(OWNER_ID) and
         env.get('GITHUB_RUN_ATTEMPT') == '1', 'QA_RELAY_EVENT_SCOPE')
    need(event.get('action') == 'created' and repo.get('id') == REPO_ID and
         repo.get('full_name') == REPO and repo['owner']['id'] == OWNER_ID and
         issue.get('number') == 22 and 'pull_request' not in issue and
         issue.get('state') == 'open', 'QA_RELAY_ISSUE_SCOPE')
    for identity in (sender, comment['user']):
        need(identity.get('id') == OWNER_ID and identity.get('login') == OWNER,
             'QA_RELAY_OWNER')
    need(comment.get('author_association') == 'OWNER', 'QA_RELAY_ASSOCIATION')
    created = dt.datetime.fromisoformat(comment['created_at'].replace('Z', '+00:00'))
    age = (now - created).total_seconds()
    need(0 <= age <= 300, 'QA_RELAY_EXPIRED')
    match = COMMAND.fullmatch(comment['body'])
    need(match is not None, 'QA_RELAY_COMMAND')
    return match.group(1)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def bounded_read_retry(request, *, sleep=time.sleep):
    """One shared transient GET retry per relay; never retry a dispatch POST."""
    used = False

    def call(path, body=None):
        nonlocal used
        if body is not None:
            return request(path, body)
        try:
            return request(path)
        except HTTPError as error:
            if (used or error.geturl() != BASE + path or
                    error.code not in (429, 502, 503, 504)):
                raise
            delay = error.headers.get("Retry-After") if error.headers else None
            if delay is not None and (not re.fullmatch(r"[0-9]", delay) or int(delay) > 3):
                raise
            used = True
            error.close()
            print("QA_RELAY_TRANSIENT_GET_RETRY", error.code, flush=True)
            sleep(max(2, int(delay or 0)))
            return request(path)

    return call


def relay(event, env, now, *, pointer, active, dispatch):
    commit = candidate(event, env, now)
    need(pointer() == {'candidate_commit': commit}, 'QA_RELAY_SUPERSEDED')
    if active():
        return 'QA_RELAY_ALREADY_IN_FLIGHT'
    need(pointer() == {'candidate_commit': commit}, 'QA_RELAY_SUPERSEDED')
    dispatch(commit)
    return 'QA_RELAY_DISPATCH_ACCEPTED_NOT_QA_APPROVAL'


def active_original_runs(request):
    # The repository-level list has a verified complete-list response contract.
    # Pin the original workflow ID rather than infer identity from display names.
    # Exclude comment-only relay runs, which cannot read the host or deploy.
    for status in ACTIVE_STATES:
        obj = request('/actions/runs?branch=main&status=' + status + '&per_page=100')
        need(type(obj) is dict, 'QA_RELAY_RUN_LIST_' + status)
        runs, total = obj.get('workflow_runs'), obj.get('total_count')
        need(type(runs) is list and type(total) is int and 0 <= total <= 100
             and total == len(runs), 'QA_RELAY_RUN_LIST_' + status)
        for run in runs:
            need(type(run) is dict and type(run.get('workflow_id')) is int
                 and type(run.get('event')) is str and bool(run['event']),
                 'QA_RELAY_RUN_ROW_' + status)
        if any(run['workflow_id'] == WORKFLOW_ID and run['event'] not in ('issue_comment','workflow_run')
               for run in runs):
            return True
    return False


def delivery_event(event, env, now, *, allow_failure=False):
    """Validate a fresh, exact original delivery completion. No source code runs."""
    repo, run = event['repository'], event['workflow_run']
    need(env.get('GITHUB_EVENT_NAME') == 'workflow_run' and
         env.get('GITHUB_REF') == 'refs/heads/main' and
         env.get('GITHUB_REPOSITORY') == REPO and
         env.get('GITHUB_RUN_ATTEMPT') == '1', 'QA_DELIVERY_SCOPE')
    need(event.get('action') == 'completed' and repo.get('id') == REPO_ID and
         repo.get('full_name') == REPO and repo['owner']['id'] == OWNER_ID,
         'QA_DELIVERY_REPOSITORY')
    need(run.get('workflow_id') == DELIVERY_ID and run.get('name') == DELIVERY_NAME and
         run.get('path') == '.github/workflows/feature-envelope.yml' and
         run.get('event') == 'push' and run.get('status') == 'completed' and
         run.get('conclusion') in (('success', 'failure', 'cancelled') if allow_failure else ('success',)) and run.get('run_attempt') == 1 and
         run['head_repository']['id'] == REPO_ID and run['repository']['id'] == REPO_ID,
         'QA_DELIVERY_WORKFLOW')
    for identity in (run['actor'], run['triggering_actor']):
        need(identity.get('id') == OWNER_ID and identity.get('login') == OWNER,
             'QA_DELIVERY_ACTOR')
    head = run['head_sha']
    need(type(head) is str and re.fullmatch('[0-9a-f]{40}', head) and
         type(run['id']) is int and run['id'] > 0, 'QA_DELIVERY_HEAD')
    created = dt.datetime.fromisoformat(run['created_at'].replace('Z', '+00:00'))
    completed = dt.datetime.fromisoformat(run['updated_at'].replace('Z', '+00:00'))
    need(0 <= (now-completed).total_seconds() <= 300 and
         0 <= (completed-created).total_seconds() <= 600, 'QA_DELIVERY_EXPIRED')
    match = DELIVERY_BRANCH.fullmatch(run['head_branch'])
    need(match is not None, 'QA_DELIVERY_BRANCH')
    return head, match.group(1), match.group(2), created


def delivery_metadata(raw, tree, receipt):
    need(type(raw) is bytes and 0 < len(raw) <= 8192, 'QA_DELIVERY_METADATA_SIZE')
    m = json.loads(raw, object_pairs_hook=unique)
    fields = {'schema', 'tree', 'native_receipt_sha256', 'feature_receipt_sha256',
              'plan_sha256', 'ciphertext_sha256', 'ciphertext_bytes', 'recipient_cert_der_sha256'}
    need(type(m) is dict and set(m) == fields and m['schema'] == 'judun.feature-qa-cms.v1' and
         all(type(m[k]) is str and SHA256.fullmatch(m[k]) for k in fields-{'schema','ciphertext_bytes'}) and
         m['tree'] == tree and m['feature_receipt_sha256'] == receipt and
         m['recipient_cert_der_sha256'] == RECIPIENT_PIN and
         type(m['ciphertext_bytes']) is int and 0 < m['ciphertext_bytes'] <= 327680,
         'QA_DELIVERY_METADATA')
    return m


def require_main_snapshot(request, expected):
    """The verified checkout is reusable only while protected main is unchanged."""
    ref = request('/git/ref/heads/main')
    need(type(ref) is dict and ref.get('ref') == 'refs/heads/main' and
         type(ref.get('object')) is dict and ref['object'].get('type') == 'commit' and
         re.fullmatch('[0-9a-f]{40}', expected) and ref['object'].get('sha') == expected,
         'QA_DELIVERY_MAIN_CHANGED')


def auto_relay(event, env, now, *, pointer, metadata, target, published, plan_hash,
               active, evidence_present, dispatch, snapshot, clock=time.monotonic, sleep=time.sleep):
    head, tree, receipt, created = delivery_event(event, env, now, allow_failure=True)
    snapshot()
    commit = pointer().get('candidate_commit')
    if commit is None:
        return 'QA_DELIVERY_NO_CANDIDATE'
    need(type(commit) is str and re.fullmatch('[0-9a-f]{40}', commit), 'QA_DELIVERY_POINTER')
    expected = {'candidate_commit': commit}
    need(pointer() == expected, 'QA_DELIVERY_SUPERSEDED')
    signed = target(commit)
    if signed['expected_source_tree_sha256'] != tree:
        return 'QA_DELIVERY_OTHER_CANDIDATE'
    if published(signed):
        return 'QA_DELIVERY_ALREADY_PUBLISHED'
    if event['workflow_run']['conclusion'] != 'success':
        # Failed delivery is diagnostic only. Bind it to the current signed
        # candidate, then use the existing failure reporter; never dispatch.
        need(pointer() == expected, 'QA_DELIVERY_SUPERSEDED')
        snapshot()
        raise ValueError('QA_DELIVERY_SOURCE_' + event['workflow_run']['conclusion'].upper() + '_HOLD')
    m = delivery_metadata(metadata(head), tree, receipt)
    need(plan_hash(signed) == m['plan_sha256'], 'QA_DELIVERY_PLAN_MISMATCH')
    # If the original observer is still finishing, let it finish instead of
    # dispatching duplicate work. Only GitHub status is checked, never the VPS.
    # A later timeout can still be recovered within the bounded event window.
    deadline = clock() + 120
    while active():
        remaining = deadline-clock()
        if remaining <= 0:
            return 'QA_DELIVERY_ORIGINAL_IN_FLIGHT_HOLD'
        sleep(min(15, remaining))
        need(pointer() == expected, 'QA_DELIVERY_SUPERSEDED')
    if evidence_present(commit, created):
        return 'QA_DELIVERY_ORIGINAL_EVIDENCE_PRESENT'
    need(pointer() == expected, 'QA_DELIVERY_SUPERSEDED')
    snapshot()  # Detect any protected-main drift since the signed reads.
    dispatch(commit)
    return 'QA_DELIVERY_DISPATCH_ACCEPTED_NOT_QA_APPROVAL'


def recent_evidence(request, commit, since):
    """Check recent original runs, not the whole growing artifact archive."""
    from urllib.parse import quote
    # The original observation job has a 100-minute job timeout. A two-hour
    # lookback covers ordinary runs; a truncated recent list must HOLD.
    cutoff = (since-dt.timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%SZ')
    obj = request('/actions/runs?branch=main&status=success&created='+quote('>='+cutoff,safe='')+'&per_page=100')
    rows, total = obj.get('workflow_runs'), obj.get('total_count')
    need(type(rows) is list and type(total) is int and 0 <= total <= 100
         and total == len(rows), 'QA_DELIVERY_RECENT_RUN_LIST')
    for run in rows:
        need(type(run) is dict and type(run.get('workflow_id')) is int
             and type(run.get('event')) is str, 'QA_DELIVERY_RECENT_RUN_ROW')
        if not (run['workflow_id'] == WORKFLOW_ID and run['event'] in ('push','workflow_dispatch')):
            continue
        updated = dt.datetime.fromisoformat(run['updated_at'].replace('Z','+00:00'))
        if updated < since:
            continue
        need(type(run.get('id')) is int and run['id']>0 and
             type(run.get('run_attempt')) is int and run['run_attempt']>0 and
             run.get('head_branch')=='main' and run['head_repository']['id']==REPO_ID
             and run['repository']['id']==REPO_ID, 'QA_DELIVERY_RECENT_RUN_IDENTITY')
        name = 'judun-staging-qa-ready-'+commit+'-'+str(run['run_attempt'])
        art = request('/actions/runs/'+str(run['id'])+'/artifacts?name='+name+'&per_page=100')
        artifacts, count = art.get('artifacts'), art.get('total_count')
        need(type(artifacts) is list and type(count) is int and 0 <= count <= 1
             and count == len(artifacts), 'QA_DELIVERY_ARTIFACT_LIST')
        for row in artifacts:
            if row.get('name') != name or row.get('expired') is not False:
                continue
            created = dt.datetime.fromisoformat(row['created_at'].replace('Z','+00:00'))
            source = row['workflow_run']
            if (created >= since and source.get('id') == run['id'] and
                    source.get('repository_id') == REPO_ID and source.get('head_repository_id') == REPO_ID and
                    source.get('head_branch') == 'main' and source.get('head_sha') == run.get('head_sha')):
                return True
    return False

def main():
    env = os.environ
    event = json.loads(Path(env['GITHUB_EVENT_PATH']).read_bytes(), object_pairs_hook=unique)
    # Before any authenticated network request, validate the actual owner event.
    now = dt.datetime.now(dt.timezone.utc)
    automatic = env.get('GITHUB_EVENT_NAME') == 'workflow_run'
    if automatic:
        delivery_event(event, env, now, allow_failure=True)
    else:
        candidate(event, env, now)
    head = env.get('GITHUB_SHA', '')
    need(re.fullmatch('[0-9a-f]{40}', head) and
         subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True, timeout=10).strip() == head,
         'QA_RELAY_CHECKOUT')
    token = env['GITHUB_TOKEN']
    need(0 < len(token) <= 1024 and all(33 <= ord(c) <= 126 for c in token), 'QA_RELAY_TOKEN')
    opener = build_opener(NoRedirect())

    def request(path, body=None):
        url = BASE + path
        data = None if body is None else json.dumps(body).encode('utf-8')
        req = Request(url, data=data, headers={'Authorization': 'Bearer ' + token,
                      'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
                      'Content-Type': 'application/json'}, method='GET' if data is None else 'POST')
        with opener.open(req, timeout=10) as response:
            need(response.geturl() == url, 'QA_RELAY_REDIRECT')
            if data is not None:
                need(response.status == 204, 'QA_RELAY_DISPATCH_STATUS')
                return None
            raw = response.read(1048577)
            need(response.status == 200 and 0 < len(raw) <= 1048576, 'QA_RELAY_RESPONSE')
            return json.loads(raw, object_pairs_hook=unique)

    request = bounded_read_retry(request)

    def pointer():
        import base64
        obj = request('/contents/ops/staging-request.json?ref=main')
        need(obj.get('encoding') == 'base64' and type(obj.get('size')) is int and
             0 < obj['size'] <= 2048, 'QA_RELAY_POINTER')
        raw = base64.b64decode(''.join(obj['content'].splitlines()), validate=True)
        need(len(raw) == obj['size'], 'QA_RELAY_POINTER_SIZE')
        return json.loads(raw, object_pairs_hook=unique)

    def dispatch(commit):
        # No retry on ambiguous POST: use the original workflow's run history.
        if automatic:
            delivery_event(event, env, dt.datetime.now(dt.timezone.utc))
        else:
            need(candidate(event, env, dt.datetime.now(dt.timezone.utc)) == commit, 'QA_RELAY_EXPIRED_BEFORE_DISPATCH')
        request(WORKFLOW + '/dispatches', {'ref': 'main', 'inputs': {'qa_candidate_commit': commit}})

    if automatic:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import staging_request_readback as rb
        import staging_deploy_request as agent
        import feature_gate_policy as policy
        sys.path.insert(0, str(Path('.github/scripts').resolve()))
        from verify_release import verify_package
        # Use only original protected code and signed manifests/plans.
        def published(signed):
            return rb.same_signed_identity(signed, verify_package())
        def plan_hash(target):
            p, sig, _, _ = policy.paths(target)
            raw = Path(p).read_bytes()
            policy.verify_plan(target, raw, Path(sig).read_bytes(),
                               Path('keys/release_signing_public.pem').read_bytes())
            return hashlib.sha256(raw).hexdigest()
        result = auto_relay(event, env, now, pointer=pointer,
            metadata=lambda head: agent.fetch(head+'/metadata.json',8192),
            target=rb.signed_target, published=published, plan_hash=plan_hash,
            active=lambda: active_original_runs(request),
            evidence_present=lambda commit, since: recent_evidence(request,commit,since),
            dispatch=dispatch, snapshot=lambda: require_main_snapshot(request,head))
    else:
        result = relay(event, env, now, pointer=pointer,
                       active=lambda: active_original_runs(request), dispatch=dispatch)
    print(result, flush=True)
    if result == 'QA_DELIVERY_ORIGINAL_IN_FLIGHT_HOLD':
        raise SystemExit(1)  # Preserve the HOLD and use the original #22 failure reporter.


if __name__ == '__main__':
    main()
