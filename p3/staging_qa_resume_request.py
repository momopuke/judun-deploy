"""Owner-only issue #22 relay to existing read-only QA workflow. No release authority."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.request import Request, HTTPRedirectHandler, build_opener

REPO = 'momopuke/judun-deploy'
REPO_ID = 1404145305
OWNER_ID = 126347129
OWNER = 'momopuke'
BASE = 'https://api.github.com/repos/' + REPO
WORKFLOW = '/actions/workflows/verify-v1286-live.yml'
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


def relay(event, env, now, *, pointer, active, dispatch):
    commit = candidate(event, env, now)
    need(pointer() == {'candidate_commit': commit}, 'QA_RELAY_SUPERSEDED')
    if active():
        return 'QA_RELAY_ALREADY_IN_FLIGHT'
    need(pointer() == {'candidate_commit': commit}, 'QA_RELAY_SUPERSEDED')
    dispatch(commit)
    return 'QA_RELAY_DISPATCH_ACCEPTED_NOT_QA_APPROVAL'


def main():
    env = os.environ
    event = json.loads(Path(env['GITHUB_EVENT_PATH']).read_bytes(), object_pairs_hook=unique)
    # Before any authenticated network request, validate the actual owner event.
    now = dt.datetime.now(dt.timezone.utc)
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

    def pointer():
        import base64
        obj = request('/contents/ops/staging-request.json?ref=main')
        need(obj.get('encoding') == 'base64' and type(obj.get('size')) is int and
             0 < obj['size'] <= 2048, 'QA_RELAY_POINTER')
        raw = base64.b64decode(''.join(obj['content'].splitlines()), validate=True)
        need(len(raw) == obj['size'], 'QA_RELAY_POINTER_SIZE')
        return json.loads(raw, object_pairs_hook=unique)

    def active():
        # Fail closed on a truncated list of active original observers.
        # Exclude this comment event: it has no stage read or OIDC permission.
        for status in ('queued', 'in_progress', 'requested', 'waiting', 'pending'):
            obj = request(WORKFLOW + '/runs?branch=main&status=' + status + '&per_page=100')
            runs = obj['workflow_runs']
            need(type(runs) is list and type(obj['total_count']) is int and
                 obj['total_count'] == len(runs), 'QA_RELAY_RUN_LIST')
            if any(x['event'] != 'issue_comment' for x in runs):
                return True
        return False

    def dispatch(commit):
        # No retry on ambiguous POST: use the original workflow's run history.
        request(WORKFLOW + '/dispatches', {'ref': 'main', 'inputs': {'qa_candidate_commit': commit}})

    print(relay(event, env, now, pointer=pointer, active=active, dispatch=dispatch), flush=True)


if __name__ == '__main__':
    main()
