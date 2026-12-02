"""Bounded, read-only QA receipt wait after an exact protected staging request.
No business requests, deployment, signing, or release approval. Original two-pass
attestation is retained; a summary is only a signal to collect review evidence.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError

# Isolated Python (-I) omits the script directory from sys.path. Resolve only
# sibling modules from this checked-out, protected repository.
sys.path.insert(0, str(Path(__file__).resolve().parent))

READY = 'EVIDENCE_READY_NOT_RELEASE_APPROVAL'
HEX = re.compile(r'[0-9a-f]{64}\Z')
MAX_SECONDS = 70 * 60
POLL_SECONDS = 90  # maximum ordinary backoff, not the healthy cadence
FAST_POLL_SECONDS = 15
HOLD_SCAN_SECONDS = 30
POINTER_WALL_SECONDS = 15
BUILD_WALL_SECONDS = 20
HOLD_WALL_SECONDS = 25


def need(ok, code):
    if not ok:
        raise ValueError(code)


def hash_ok(s):
    return type(s) is str and HEX.fullmatch(s) is not None


def summaries_ready(native, feature, count, plan_sha):
    if not (native.get('native_qa_status') == 'PASS' and
            hash_ok(native.get('native_qa_receipt_sha256')) and
            type(native.get('native_qa_file_count')) is int and
            native['native_qa_file_count'] == count):
        return False
    if plan_sha is None:
        return True
    return (feature.get('feature_qa_status') == READY and
            feature.get('feature_plan_sha256') == plan_sha and
            hash_ok(feature.get('feature_receipt_sha256')))


def build_ready(b, target, plan_sha):
    need(type(b) is dict and b.get('status') == 'ok' and
         b.get('manifest_status') == 'ok' and b.get('payment_mode') == 'test_unlock' and
         b.get('version') in (target['expected_display_version'], target['expected_display_version'].removeprefix('v')) and
         b.get('artifact_id') == target['target_artifact_id'] and
         b.get('build_instance_id') == target['target_build_instance_id'] and
         b.get('source_tree_sha256') == target['expected_source_tree_sha256'],
         'QA_WAIT_STAGE_IDENTITY_DRIFT')
    return summaries_ready(b, b, target['expected_managed_file_count'], plan_sha)


def receipt_ready(r, target, commit, plan_sha):
    count = target['expected_managed_file_count']
    expected = {'version': target['expected_display_version'],
                'artifact_id': target['target_artifact_id'],
                'build_instance_id': target['target_build_instance_id'],
                'source_tree_sha256': target['expected_source_tree_sha256'],
                'managed_files': count, 'payment_mode': 'test_unlock'}
    need(r.get('schema') == 'judun.staging-request-readback.v1' and
         r.get('result') == 'PASS' and r.get('candidate_commit') == commit and
         r.get('first') == r.get('second') == expected and
         type(r.get('observed_seconds')) in (int, float) and
         math.isfinite(r['observed_seconds']) and r['observed_seconds'] >= 60 and
         math.isfinite(r['first_at_epoch']) and math.isfinite(r['second_at_epoch']) and
         r['second_at_epoch'] - r['first_at_epoch'] >= r['observed_seconds'] - 1,
         'QA_WAIT_READBACK_IDENTITY')
    native = r['native_qa']; feature = r['feature_qa']
    if not summaries_ready(native, feature, count, plan_sha):
        return False
    need(r['native_qa_first'] == r['native_qa_second'] == native,
         'QA_WAIT_NATIVE_UNSTABLE')
    if plan_sha is not None:
        builds = r.get('feature_qa_builds')
        need(type(builds) is list and len(builds) == 2 and
             all(build_ready(b, target, plan_sha) and
                 b['native_qa_receipt_sha256'] == native['native_qa_receipt_sha256'] and
                 b['feature_receipt_sha256'] == feature['feature_receipt_sha256'] for b in builds),
             'QA_WAIT_FEATURE_UNSTABLE')
    return True


def terminal_hold(raw, ref, commit, tree, plan_sha, receipt_sha, *, functional=False):
    # A diagnostic is negative-only: never a substitute for signed plan,
    # authenticated live summary, feature PASS, or independent approval.
    if not (type(raw) is bytes and 0 < len(raw) <= 8192):
        return None
    if ref != 'refs/heads/judun-feature-hold/' + tree + '-' + hashlib.sha256(raw).hexdigest():
        return None
    def pairs(rows):
        d = dict(rows)
        need(len(d) == len(rows), 'QA_HOLD_DUPLICATE_JSON')
        return d
    try:
        d = json.loads(raw, object_pairs_hook=pairs)
    except (ValueError, UnicodeError):
        return None
    common = {'schema','status','code','release_approval','candidate_commit','tree','plan_sha256','native_receipt_sha256'}
    if type(d) is not dict or set(d) != (common if functional else common|{'trace_counts'}):
        return None
    schema = 'judun.feature-terminal-hold.v2' if functional else 'judun.feature-terminal-hold.v1'
    if not (d['schema']==schema and d['status']=='HOLD' and
            d['release_approval'] is False and d['candidate_commit']==commit and d['tree']==tree and
            d['plan_sha256']==plan_sha and d['native_receipt_sha256']==receipt_sha and
            hash_ok(plan_sha) and hash_ok(receipt_sha)):
        return None
    if functional:
        # Negative-only evidence, scoped to the exact signed V2 plan. An
        # allowed fallback or different paid-theme route is not a failure.
        codes = {'CORE_TRACE','CONFIGURED_MODEL_NOT_PROVEN','CORE_MODEL_NOT_ALLOWED',
                 'CORE_FALLBACK_NOT_PROVEN','FRESH_CORE_MODEL_NOT_PROVEN'}
        return d['code'] if type(d['code']) is str and d['code'] in codes else None
    t=d['trace_counts']
    if type(t) is not dict or set(t)!={'configured_target','core_target','core_no_fallback','paid_present','paid_target','paid_no_fallback'}:
        return None
    if any(type(t[k]) is not bool for k in ('configured_target','core_target','core_no_fallback')):
        return None
    if not all(type(t[k]) is int and 0<=t[k]<=5 for k in ('paid_present','paid_target','paid_no_fallback')):
        return None
    if max(t['paid_target'],t['paid_no_fallback'])>t['paid_present']:
        return None
    code = ('MODEL_TARGET_NOT_PROVEN' if not all(t[k] for k in ('configured_target','core_target','core_no_fallback')) else
            'PAID_THEME_TARGET_NOT_PROVEN' if any(t[k]!=5 for k in ('paid_present','paid_target','paid_no_fallback')) else None)
    return code if code and d['code']==code else None


def read_terminal_hold(commit, target, plan_sha, live, *, list_refs, fetch, functional=False):
    if plan_sha is None or live.get('native_qa_status')!='PASS' or not hash_ok(live.get('native_qa_receipt_sha256')):
        return None
    if live.get('native_qa_file_count')!=target['expected_managed_file_count']:
        return None
    if (live.get('feature_qa_status')==READY and
            (not functional or live.get('feature_plan_sha256')==plan_sha)):
        return None
    tree=target['expected_source_tree_sha256']
    prefix='refs/heads/judun-feature-hold/'+tree+'-'
    refs=list_refs(prefix)
    need(type(refs) is str and len(refs)<=32768,'QA_HOLD_REF_LIMIT')
    rows=refs.splitlines()
    need(len(rows)<=16,'QA_HOLD_REF_LIMIT')
    codes = set()
    for line in rows:
        v=line.split()
        if len(v)!=2 or not re.fullmatch('[a-f0-9]{40}',v[0]) or not re.fullmatch(re.escape(prefix)+'[a-f0-9]{64}',v[1]):
            continue
        raw=fetch(v[0]+'/diagnostic.json',8192)
        code=terminal_hold(raw,v[1],commit,tree,plan_sha,live['native_qa_receipt_sha256'],functional=functional)
        if code:
            if not functional:
                return code
            codes.add(code)
    if codes:
        return next(iter(codes)) if len(codes)==1 else 'FUNCTIONAL_DIAGNOSTIC_CONFLICT'
    return None


# Native recovery diagnostics use a separate negative-only transport. They
# are content-addressed but not signed QA receipts: never approve or replay QA
# from them. A current authenticated native PASS always takes precedence.
NATIVE_TERMINAL_CODES = frozenset({
    'TERMINAL_PROVIDER','TERMINAL_QUOTA','TERMINAL_FORMAT','TERMINAL_OTHER',
    'TERMINAL_OUTPUT_LIMIT','TERMINAL_CORE_JSON_UNPARSEABLE',
    *('TERMINAL_GENERIC_'+x for x in (
        'VALUE_ERROR','TYPE_ERROR','KEY_ERROR','ATTRIBUTE_ERROR','NAME_ERROR',
        'UNBOUND_LOCAL_ERROR','RUNTIME_ERROR','JSON_DECODE_ERROR','VALIDATION_ERROR',
        'TIMEOUT_ERROR','DB_OPERATIONAL_ERROR','DB_INTEGRITY_ERROR','SDK_SERVER_ERROR',
        'SDK_CLIENT_ERROR','SDK_API_ERROR','OS_ERROR','UNKNOWN_EXCEPTION',
        'LOG_UNAVAILABLE','NO_REFERENCE')),
})
NATIVE_PHASES = frozenset({'confirmed','free_done','basic_pending','basic_done',
                           'promax_pending','promax_done','UNKNOWN'})


def native_terminal_hold(raw, ref, commit, tree):
    if not (type(raw) is bytes and 0 < len(raw) <= 4096):
        return None
    if ref != 'refs/heads/judun-qa-diagnostics/'+tree+'-'+hashlib.sha256(raw).hexdigest():
        return None
    def pairs(rows):
        obj = dict(rows)
        need(len(obj) == len(rows), 'NATIVE_HOLD_DUPLICATE_JSON')
        return obj
    try:
        d = json.loads(raw, object_pairs_hook=pairs)
    except (ValueError, UnicodeError):
        return None
    base = {'schema','tree','candidate_commit','phase','status','code'}
    if type(d) is not dict:
        return None
    if not (d.get('tree') == tree and d.get('candidate_commit') == commit
            and d.get('status') == 'HOLD' and type(d.get('phase')) is str
            and d['phase'] in NATIVE_PHASES and type(d.get('code')) is str
            and d['code'] in NATIVE_TERMINAL_CODES):
        return None
    if d.get('schema') == 'judun.qa-recovery-diagnostic.v1' and set(d) == base:
        return d['code']
    if d.get('schema') != 'judun.qa-recovery-diagnostic.v2' or set(d) != base|{'detail'}:
        return None
    a = d['detail']
    if not (d['phase'] == 'confirmed' and type(a) is dict
            and set(a) == {'app_line','done','total'}
            and all(type(a[k]) is int for k in a)
            and 0 <= a['app_line'] <= 100000 and 0 <= a['done'] <= a['total'] <= 2000):
        return None
    return d['code']


def read_native_terminal_hold(commit, target, live, *, list_refs, fetch):
    # Caller already verifies authenticated live candidate identity; do not
    # consult historical diagnostics after current native or feature evidence.
    if not (live.get('native_qa_status') == 'PENDING'
            and live.get('native_qa_receipt_sha256') == ''
            and type(live.get('native_qa_file_count')) is int
            and live['native_qa_file_count'] == 0
            and live.get('feature_qa_status') != READY):
        return None
    tree = target['expected_source_tree_sha256']
    prefix = 'refs/heads/judun-qa-diagnostics/'+tree+'-'
    refs = list_refs(prefix)
    need(type(refs) is str and len(refs) <= 32768, 'NATIVE_HOLD_REF_LIMIT')
    rows = refs.splitlines()
    need(len(rows) <= 64, 'NATIVE_HOLD_REF_LIMIT')
    codes = set()
    for line in rows:
        v = line.split()
        if len(v)!=2 or not re.fullmatch('[a-f0-9]{40}',v[0]) or not re.fullmatch(re.escape(prefix)+'[a-f0-9]{64}',v[1]):
            continue
        code = native_terminal_hold(fetch(v[0]+'/diagnostic.json',4096),v[1],commit,tree)
        if code:
            codes.add(code)
    # A diagnostic is a hint, not authenticated proof of the exception.
    # Preserve conflicting indications as a generic HOLD, never pick a cause.
    if codes:
        return 'NATIVE_DIAGNOSTIC_'+(next(iter(codes)) if len(codes)==1 else 'CONFLICT')
    return None


def read_any_hold(commit, target, plan_sha, live, *, list_refs, fetch, functional=False):
    native = read_native_terminal_hold(commit,target,live,list_refs=list_refs,fetch=fetch)
    if native:
        return native
    if plan_sha is not None:
        return read_terminal_hold(commit,target,plan_sha,live,list_refs=list_refs,fetch=fetch,**({'functional':True} if functional else {}))
    return None


def require_single_os_thread():
    """The Linux wall-alarm/spawn protocol is valid only in the sole main thread."""
    import threading
    need(threading.current_thread() is threading.main_thread(), 'QA_WAIT_MAIN_THREAD_REQUIRED_HOLD')
    try:
        tids = os.listdir('/proc/self/task')
    except OSError:
        raise ValueError('QA_WAIT_THREAD_STATE_UNVERIFIED_HOLD') from None
    need(tids == [str(os.getpid())] and threading.get_native_id() == os.getpid(),
         'QA_WAIT_SINGLE_OS_THREAD_REQUIRED_HOLD')


def require_alarm_clear():
    import signal
    require_single_os_thread()
    need(signal.SIGALRM not in signal.pthread_sigmask(signal.SIG_BLOCK, set())
         and signal.SIGALRM not in signal.sigpending(), 'QA_WAIT_ALARM_STATE_HOLD')


def git_hold_refs(prefix):
    import signal
    import subprocess
    argv = ['git','ls-remote','--refs','https://github.com/momopuke/judun-deploy.git',prefix+'*']
    proc = None
    # Do not allow the outer wall alarm to interrupt between spawning the
    # isolated process group and retaining its handle for guaranteed cleanup.
    require_alarm_clear()
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
    try:
        try:
            require_single_os_thread()
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, start_new_session=True, env={**os.environ,'GIT_TERMINAL_PROMPT':'0'})
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        out, err = proc.communicate(timeout=20)
        if proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, argv, out, err)
        return out
    except BaseException as exc:
        if proc is not None:
            # Killing only Git can leave its remote helper running. Kill its
            # own process group, never another job or the runner's group.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                try:
                    proc.wait(timeout=2)
                finally:
                    proc.stdout.close()
                    proc.stderr.close()
        if isinstance(exc, subprocess.TimeoutExpired):
            raise TimeoutError('QA_HOLD_GIT_TIMEOUT') from None
        raise


class _WallLimit(BaseException):
    """Escape nested retry handlers without changing their authentication rules."""


def wall_call(fn, seconds):
    """Linux CI main-thread wall guard, not a socket inactivity timeout."""
    import signal
    need(math.isfinite(seconds) and seconds > 0, 'QA_WAIT_WALL_BOUNDS')
    require_alarm_clear()
    need(signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0), 'QA_WAIT_TIMER_BUSY')
    def expired(signum, frame):
        raise _WallLimit()
    old = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        try:
            result = fn()
            require_single_os_thread()
            return result
        except _WallLimit:
            raise TimeoutError('QA_WAIT_WALL_LIMIT_HOLD') from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def retry_delay(error, interval, transient):
    """Bound ordinary retries; respect an explicit server Retry-After."""
    delay = min(POLL_SECONDS, interval * (2 ** transient))
    if isinstance(error, HTTPError) and error.headers is not None:
        hints = error.headers.get_all('Retry-After') if hasattr(error.headers, 'get_all') else None
        if hints is not None and len(hints) != 1:
            raise error
        hint = error.headers.get('Retry-After')
        if hint is not None:
            hint = hint.strip()
            if re.fullmatch(r'[0-9]{1,9}', hint):
                return max(delay, int(hint))
            from email.utils import parsedate_to_datetime
            try:
                date = parsedate_to_datetime(hint)
                if date.tzinfo is None:
                    raise ValueError('timezone required')
                seconds = date.timestamp() - time.time()
                server_date = error.headers.get('Date')
                if server_date is not None:
                    origin = parsedate_to_datetime(server_date)
                    if origin.tzinfo is None:
                        raise ValueError('timezone required')
                    seconds = max(seconds, date.timestamp() - origin.timestamp())
                return max(delay, math.ceil(seconds))
            except (ValueError, TypeError, OverflowError, OSError):
                # An unparseable server throttle is not permission to retry.
                raise error
    return delay


def wait(commit, target, plan_sha, initial, *, pointer, read_build, attest, clock=time.monotonic, sleep=time.sleep,
         max_seconds=MAX_SECONDS, interval=FAST_POLL_SECONDS, read_hold=None, reuse_initial=True,
         hold_interval=None, call=None, observe=None):
    need(type(max_seconds) is int and 0 < max_seconds <= MAX_SECONDS and
         type(interval) is int and 1 <= interval <= POLL_SECONDS, 'QA_WAIT_BOUNDS')
    if hold_interval is None:
        hold_interval = interval
    need(type(hold_interval) is int and interval <= hold_interval <= POLL_SECONDS, 'QA_WAIT_HOLD_BOUNDS')
    started = clock()
    deadline = started + max_seconds
    def invoke(fn, cap):
        remaining = deadline - clock()
        if remaining <= 0:
            raise TimeoutError('QA_WAIT_RECEIPT_TIMEOUT_HOLD')
        value = call(fn, min(cap, remaining)) if call else fn()
        if clock() >= deadline:
            raise TimeoutError('QA_WAIT_RECEIPT_TIMEOUT_HOLD')
        return value
    def emit(state):
        if observe is not None:
            observe(state, max(0, round(clock() - started, 3)))
    need(invoke(pointer, POINTER_WALL_SECONDS) == commit, 'QA_WAIT_SUPERSEDED')
    initial_ready = receipt_ready(initial, target, commit, plan_sha)
    if initial_ready and reuse_initial:
        return initial, 'INITIAL_RECEIPT_ALREADY_READY'
    transient = 0
    delay = interval
    next_hold = None
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            raise TimeoutError('QA_WAIT_RECEIPT_TIMEOUT_HOLD')
        sleep(min(delay, remaining))
        if clock() >= deadline:
            raise TimeoutError('QA_WAIT_RECEIPT_TIMEOUT_HOLD')
        try:
            need(invoke(pointer, POINTER_WALL_SECONDS) == commit, 'QA_WAIT_SUPERSEDED')
            live = invoke(read_build, BUILD_WALL_SECONDS)
            ready = build_ready(live, target, plan_sha)
            emit('RECEIPT_READY_OBSERVED' if ready else 'RECEIPT_PENDING_OBSERVED')
            if not ready and read_hold is not None and (next_hold is None or clock() >= next_hold):
                next_hold = clock() + hold_interval
                code = invoke(lambda: read_hold(live), HOLD_WALL_SECONDS)
                if code:
                    need(invoke(pointer, POINTER_WALL_SECONDS) == commit, 'QA_WAIT_SUPERSEDED')
                    raise ValueError('QA_WAIT_TERMINAL_HOLD_' + code)
            if ready:
                # The complete read-only two-pass attestation, including its
                # final pointer read, shares the same bounded transport budget.
                # A failed pass can never yield a partial approval artifact.
                r = invoke(attest, max_seconds)
                need(invoke(pointer, POINTER_WALL_SECONDS) == commit, 'QA_WAIT_SUPERSEDED')
                if receipt_ready(r, target, commit, plan_sha):
                    return r, 'FRESH_TWO_PASS_RECEIPT_READY'
                # A changing summary is not approval; wait for the next stable one.
        except (HTTPError, URLError, TimeoutError) as e:
            # Retry only read-only transport failures, not identity/auth failures.
            if isinstance(e, HTTPError) and e.code not in (429, 502, 503, 504):
                raise
            emit('READ_ONLY_TRANSPORT_DELAY')
            transient += 1
            if transient >= 3:
                raise
            delay = retry_delay(e, interval, transient)
            continue
        transient = 0
        delay = interval


def same_ready_evidence(initial, live, target, commit, plan_sha):
    """A fresh live summary must match the already verified two-pass receipt."""
    if not receipt_ready(initial, target, commit, plan_sha) or not build_ready(live, target, plan_sha):
        return False
    if live['native_qa_receipt_sha256'] != initial['native_qa']['native_qa_receipt_sha256']:
        return False
    return plan_sha is None or live['feature_receipt_sha256'] == initial['feature_qa']['feature_receipt_sha256']


def main(commit, *, check_only=False, resume=False):
    import staging_request_readback as rb
    import stage_oidc_client as oidc
    import staging_deploy_request as agent
    import feature_gate_policy as policy
    from feature_qa_contract import decode
    target = rb.signed_target(commit)
    paths = policy.paths(target)
    plan_sha = None
    functional = False
    if policy.required(target, lambda p: Path(p).is_file()):
        raw = Path(paths[0]).read_bytes()
        need(0 < len(raw) <= 8192, 'QA_WAIT_PLAN_SIZE')
        policy.signed(raw, Path(paths[1]).read_bytes(), Path('keys/release_signing_public.pem').read_bytes(), policy.ORIGINAL_PIN)
        plan = decode(raw)
        need(type(plan) is dict and plan.get('schema') in ('judun.feature-qa-plan.v1','judun.feature-qa-plan.v2')
             and plan.get('identity') == policy.target_identity(target), 'QA_WAIT_PLAN_IDENTITY')
        functional = plan['schema']=='judun.feature-qa-plan.v2'
        if functional:
            # Requires the reviewed V2 contract to be installed. No permissive
            # fallback to V1 when the updated validator is unavailable.
            from feature_qa_contract import plan_scope
            need(plan_scope(plan).get('model_policy')=='functional_core_with_signed_routes','QA_WAIT_FUNCTIONAL_SCOPE')
        plan_sha = hashlib.sha256(raw).hexdigest()
    initial_path = Path(os.environ['RUNNER_TEMP']) / 'judun-staging-readback.json'
    ready_path = Path(os.environ['RUNNER_TEMP']) / 'judun-staging-qa-ready.json'
    need(not ready_path.exists(), 'QA_WAIT_OUTPUT_ALREADY_EXISTS')
    initial = json.loads(initial_path.read_bytes())
    if check_only or resume:
        need(wall_call(lambda: agent.request_commit(agent.fetch), POINTER_WALL_SECONDS) == commit, 'QA_WAIT_SUPERSEDED')
        initial_ready = receipt_ready(initial, target, commit, plan_sha)
        live = wall_call(lambda: oidc.fetch_health('/health/build', oidc.github_id_token()), BUILD_WALL_SECONDS)
        live_ready = build_ready(live, target, plan_sha)
        state = 'EVIDENCE_READY' if initial_ready and live_ready and same_ready_evidence(initial, live, target, commit, plan_sha) else 'PENDING'
        if not live_ready:
            code = wall_call(lambda: read_any_hold(commit,target,plan_sha,live,list_refs=git_hold_refs,fetch=agent.fetch,functional=functional), HOLD_WALL_SECONDS)
            if code:
                state = 'TERMINAL_HOLD_' + code
        need(wall_call(lambda: agent.request_commit(agent.fetch), POINTER_WALL_SECONDS) == commit, 'QA_WAIT_SUPERSEDED')
        print('QA_WAIT_PREFLIGHT_PASS_NOT_RELEASE_APPROVAL', state, flush=True)
        if check_only or state.startswith('TERMINAL_HOLD_'):
            return
        if state == 'EVIDENCE_READY':
            with ready_path.open('x', encoding='utf-8') as output:
                output.write(json.dumps(initial, sort_keys=True) + '\n')
            print('QA_WAIT_RECEIPT_READY_NOT_RELEASE_APPROVAL', 'RESUMED_MATCHING_TWO_PASS_RECEIPT', flush=True)
            return
        # The prior readback may be stale; never reuse it after a mismatching
        # fresh observation. Resume only the existing bounded read-only wait.
    def attest():
        rb.attest(commit)
        return json.loads(initial_path.read_bytes())
    result, reason = wait(commit, target, plan_sha, initial,
        pointer=lambda: agent.request_commit(agent.fetch),
        read_build=lambda: oidc.fetch_health('/health/build', oidc.github_id_token()),
        attest=attest,
        read_hold=lambda live: read_any_hold(commit,target,plan_sha,live,list_refs=git_hold_refs,fetch=agent.fetch,functional=functional),
        reuse_initial=not resume, hold_interval=HOLD_SCAN_SECONDS, call=wall_call,
        observe=lambda state, elapsed: print('QA_WAIT_OBSERVATION_NOT_HOST_HEARTBEAT', state, elapsed, flush=True))
    with ready_path.open('x', encoding='utf-8') as output:
        output.write(json.dumps(result, sort_keys=True) + '\n')
    print('QA_WAIT_RECEIPT_READY_NOT_RELEASE_APPROVAL', reason, flush=True)


if __name__ == '__main__':
    need(len(sys.argv) in (2, 3) and re.fullmatch(r'[a-f0-9]{40}', sys.argv[1]) is not None
         and (len(sys.argv) == 2 or sys.argv[2] in ('--check-only', '--resume')), 'QA_WAIT_COMMIT')
    main(sys.argv[1], check_only=sys.argv[2:] == ['--check-only'], resume=sys.argv[2:] == ['--resume'])
