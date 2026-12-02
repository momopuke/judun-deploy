import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
import staging_qa_wait as w

C='a'*40; T={'expected_display_version':'v1.2.196','target_artifact_id':'JUDUN-1.2.196-X','target_build_instance_id':'1.2.196-X','expected_source_tree_sha256':'b'*64,'expected_managed_file_count':98}; P='c'*64
N={'native_qa_status':'PASS','native_qa_receipt_sha256':'d'*64,'native_qa_file_count':98}
F={'feature_qa_status':w.READY,'feature_plan_sha256':P,'feature_receipt_sha256':'e'*64}
PN={'native_qa_status':'PENDING','native_qa_receipt_sha256':'','native_qa_file_count':0}; PF={'feature_qa_status':'PENDING','feature_plan_sha256':'','feature_receipt_sha256':''}
I={'version':'v1.2.196','artifact_id':T['target_artifact_id'],'build_instance_id':T['target_build_instance_id'],'source_tree_sha256':T['expected_source_tree_sha256'],'managed_files':98,'payment_mode':'test_unlock'}
B={**I,'status':'ok','manifest_status':'ok',**N,**F}
def receipt(n=PN,f=PF,**kw):
    return {'schema':'judun.staging-request-readback.v1','result':'PASS','candidate_commit':C,'first':I,'second':I,'first_at_epoch':100,'second_at_epoch':165,'observed_seconds':65,'native_qa':n,'native_qa_first':n,'native_qa_second':n,'feature_qa':f,'feature_qa_builds':[B,B] if f==F else [],**kw}
class WaitTests(unittest.TestCase):
    def setup_call(self,reads,results=(),initial=None,plan=P,pointers=None,limit=20):
        self.t=0; self.read=Mock(side_effect=reads);self.attest=Mock(side_effect=results);self.pointer=Mock(side_effect=pointers) if pointers else Mock(return_value=C)
        def sleep(s): self.t+=s
        return w.wait(C,T,plan,initial or receipt(),pointer=self.pointer,read_build=self.read,attest=self.attest,clock=lambda:self.t,sleep=sleep,max_seconds=limit,interval=2)
    def test_pending_then_ready(self):
        r,reason=self.setup_call([{**B,**PN,**PF},B],[receipt(N,F)])
        self.assertEqual(reason,'FRESH_TWO_PASS_RECEIPT_READY');self.assertEqual(self.read.call_count,2);self.attest.assert_called_once()
    def test_already_ready_no_network(self):
        _,reason=self.setup_call([],initial=receipt(N,F));self.assertEqual(reason,'INITIAL_RECEIPT_ALREADY_READY');self.read.assert_not_called();self.attest.assert_not_called()
    def test_resume_rejects_stale_native_hash(self):
        self.assertFalse(w.same_ready_evidence(receipt(N,F),{**B,'native_qa_receipt_sha256':'f'*64},T,C,P))
    def test_resume_rejects_stale_feature_hash(self):
        self.assertFalse(w.same_ready_evidence(receipt(N,F),{**B,'feature_receipt_sha256':'f'*64},T,C,P))
    def test_resume_accepts_matching_fresh_hashes(self):
        self.assertTrue(w.same_ready_evidence(receipt(N,F),B,T,C,P))
    def test_resume_pending_fresh_observation_cannot_reuse_initial_ready(self):
        t=[0];read=Mock(return_value={**B,**PN,**PF});attest=Mock()
        with self.assertRaisesRegex(TimeoutError,'TIMEOUT_HOLD'):
            w.wait(C,T,P,receipt(N,F),pointer=lambda:C,read_build=read,attest=attest,
                clock=lambda:t[0],sleep=lambda s:t.__setitem__(0,t[0]+s),max_seconds=5,interval=2,reuse_initial=False)
        self.assertEqual(read.call_count,2);attest.assert_not_called()
    def test_timeout_no_attest(self):
        with self.assertRaisesRegex(TimeoutError,'TIMEOUT_HOLD'): self.setup_call([{**B,**PN,**PF}]*10,limit=5)
        self.attest.assert_not_called()
    def test_superseded_no_read(self):
        with self.assertRaisesRegex(ValueError,'SUPERSEDED'): self.setup_call([],pointers=[C,'f'*40])
        self.read.assert_not_called()
    def test_superseded_after_attest(self):
        with self.assertRaisesRegex(ValueError,'SUPERSEDED'): self.setup_call([B],[receipt(N,F)],pointers=[C,C,'f'*40])
    def test_wrong_identity(self):
        with self.assertRaisesRegex(ValueError,'IDENTITY_DRIFT'): self.setup_call([{**B,'source_tree_sha256':'f'*64}])
        self.attest.assert_not_called()
    def test_payment_wrong(self):
        with self.assertRaisesRegex(ValueError,'IDENTITY_DRIFT'): self.setup_call([{**B,'payment_mode':'ecpay_live'}])
    def test_wrong_feature_plan_no_approval(self):
        with self.assertRaises(TimeoutError):self.setup_call([{**B,'feature_plan_sha256':'f'*64}]*10,limit=5)
        self.attest.assert_not_called()
    def test_no_feature_required(self):
        _,reason=self.setup_call([{**B,**PF}],[receipt(N)],plan=None);self.assertEqual(reason,'FRESH_TWO_PASS_RECEIPT_READY')
    def test_native_needed(self):
        with self.assertRaises(TimeoutError):self.setup_call([{**B,**PN}]*10,limit=5)
    def test_receipt_race_repoll(self):
        self.setup_call([B,B],[receipt(N),receipt(N,F)]);self.assertEqual(self.attest.call_count,2)
    def test_short_receipt(self):
        with self.assertRaisesRegex(ValueError,'READBACK_IDENTITY'): self.setup_call([],initial=receipt(N,F,observed_seconds=59))
    def test_unstable_native(self):
        with self.assertRaisesRegex(ValueError,'NATIVE_UNSTABLE'): self.setup_call([],initial=receipt(N,F,native_qa_second=PN))
    def test_unstable_feature(self):
        with self.assertRaisesRegex(ValueError,'FEATURE_UNSTABLE'): self.setup_call([],initial=receipt(N,F,feature_qa_builds=[B,{**B,'feature_receipt_sha256':'f'*64}]))
    def test_wrong_ready_literal(self):
        with self.assertRaises(TimeoutError): self.setup_call([{**B,'feature_qa_status':'PASS'}]*10,limit=5)
    def test_transport_retry(self):
        self.setup_call([URLError("temporary"),B],[receipt(N,F)]);self.attest.assert_called_once()
    def test_transport_retry_bounded(self):
        with self.assertRaises(URLError):self.setup_call([URLError("temporary")]*3)
        self.attest.assert_not_called()
    def test_attestation_transport_failure_retries_complete_readback(self):
        result, reason = self.setup_call([B,B],[URLError("temporary second read"),receipt(N,F)])
        self.assertEqual(result,receipt(N,F))
        self.assertEqual(reason,'FRESH_TWO_PASS_RECEIPT_READY')
        self.assertEqual(self.attest.call_count,2)
    def test_attestation_transport_retries_bounded(self):
        with self.assertRaises(TimeoutError):
            self.setup_call([B]*4,[TimeoutError("temporary second read")]*4)
        self.assertEqual(self.attest.call_count,3)
    def test_mixed_transport_failures_share_budget(self):
        with self.assertRaises(URLError):
            self.setup_call([B,URLError("poll"),B,B],[URLError("first"),URLError("second"),receipt(N,F)])
        self.assertEqual(self.attest.call_count,2)
    def test_attestation_auth_denial_not_retried(self):
        with self.assertRaises(HTTPError):
            self.setup_call([B,B],[HTTPError("https://example.invalid",403,"denied",{},None),receipt(N,F)])
        self.attest.assert_called_once()
    def test_attestation_integrity_failure_not_retried(self):
        with self.assertRaisesRegex(ValueError,'identity mismatch'):
            self.setup_call([B,B],[ValueError("identity mismatch"),receipt(N,F)])
        self.attest.assert_called_once()
    def test_auth_denial_not_retried(self):
        with self.assertRaises(HTTPError):self.setup_call([HTTPError("https://example.invalid",403,"denied",{},None)])
        self.assertEqual(self.read.call_count,1)
    def test_error_fails_closed(self):
        with self.assertRaises(OSError):self.setup_call([OSError('read failure')])
        self.attest.assert_not_called()
class LatencyCadenceTests(unittest.TestCase):
    def run_wait(self, reads, *, limit=120, read_hold=None, hold_interval=None):
        self.t = 0
        self.delays = []
        self.read = Mock(side_effect=reads)
        self.attest = Mock(return_value=receipt(N,F))
        def sleep(seconds):
            self.delays.append(seconds)
            self.t += seconds
        return w.wait(C,T,P,receipt(),pointer=lambda:C,read_build=self.read,
            attest=self.attest,clock=lambda:self.t,sleep=sleep,max_seconds=limit,
            read_hold=read_hold,hold_interval=hold_interval)
    def test_healthy_first_observation_within_15_seconds(self):
        self.run_wait([B]); self.assertEqual(self.delays,[15]); self.attest.assert_called_once()
    def test_transient_backoff_and_reset(self):
        self.run_wait([URLError('temporary'),URLError('temporary'),{**B,**PN,**PF},B],limit=130)
        self.assertEqual(self.delays,[15,30,60,15]); self.attest.assert_called_once()
    def test_server_retry_after_respected(self):
        self.run_wait([HTTPError('https://example.invalid',429,'throttled',{'Retry-After':'45'},None),B])
        self.assertEqual(self.delays,[15,45]); self.attest.assert_called_once()
    def test_retry_after_cannot_extend_wait_budget(self):
        with self.assertRaisesRegex(TimeoutError,'TIMEOUT_HOLD'):
            self.run_wait([HTTPError('https://example.invalid',429,'throttled',{'Retry-After':'90'},None)],limit=40)
        self.assertEqual(self.delays,[15,25]); self.attest.assert_not_called()
    def test_invalid_server_throttle_fails_closed(self):
        with self.assertRaises(HTTPError):
            self.run_wait([HTTPError('https://example.invalid',429,'throttled',{'Retry-After':'bad'},None)])
        self.assertEqual(self.delays,[15]); self.attest.assert_not_called()
    def test_hold_scan_separate_bounded_cadence(self):
        scans=[]
        def hold(live): scans.append(self.t); return None
        pending={**B,**PN,**PF}
        self.run_wait([pending,pending,pending,B],read_hold=hold,hold_interval=30)
        self.assertEqual(scans,[15,45]); self.assertEqual(self.delays,[15,15,15,15]); self.attest.assert_called_once()

class WallBoundaryTests(unittest.TestCase):
    def test_real_extra_os_thread_fails_closed_before_timer_and_spawn(self):
        import signal, threading
        from unittest.mock import patch
        started = threading.Event()
        done = threading.Event()
        def worker():
            started.set()
            done.wait(5)
        t = threading.Thread(target=worker)
        t.start()
        try:
            self.assertTrue(started.wait(2))
            with patch.object(subprocess, 'Popen') as spawn:
                with self.assertRaisesRegex(ValueError, 'SINGLE_OS_THREAD_REQUIRED_HOLD'):
                    w.wall_call(lambda: None, 1)
                with self.assertRaisesRegex(ValueError, 'SINGLE_OS_THREAD_REQUIRED_HOLD'):
                    w.git_hold_refs('refs/heads/fixture/')
                spawn.assert_not_called()
            self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0., 0.))
        finally:
            done.set()
            t.join(2)
        self.assertFalse(t.is_alive())

    def test_preblocked_alarm_fails_closed(self):
        import signal
        from unittest.mock import patch
        old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
        try:
            with patch.object(subprocess, 'Popen') as spawn:
                with self.assertRaisesRegex(ValueError, 'ALARM_STATE_HOLD'):
                    w.wall_call(lambda: None, 1)
                with self.assertRaisesRegex(ValueError, 'ALARM_STATE_HOLD'):
                    w.git_hold_refs('refs/heads/fixture/')
                spawn.assert_not_called()
            self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0., 0.))
            self.assertIn(signal.SIGALRM, signal.pthread_sigmask(signal.SIG_BLOCK, set()))
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, old)

    def test_unverified_os_thread_inventory_fails_closed(self):
        import signal
        from unittest.mock import patch
        with patch.object(w.os, 'listdir', side_effect=PermissionError):
            with patch.object(subprocess, 'Popen') as spawn:
                with self.assertRaisesRegex(ValueError, 'THREAD_STATE_UNVERIFIED_HOLD'):
                    w.wall_call(lambda: None, 1)
                with self.assertRaisesRegex(ValueError, 'THREAD_STATE_UNVERIFIED_HOLD'):
                    w.git_hold_refs('refs/heads/fixture/')
                spawn.assert_not_called()
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0., 0.))

    def test_slow_nested_retry_cannot_swallow_wall_limit(self):
        import signal, time
        def slow():
            while True:
                try:
                    time.sleep(1)
                except Exception:
                    pass
        old = signal.getsignal(signal.SIGALRM)
        with self.assertRaisesRegex(TimeoutError, 'WALL_LIMIT_HOLD'):
            w.wall_call(slow, 0.05)
        self.assertEqual(signal.getsignal(signal.SIGALRM), old)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0,0.0))
    def test_hold_git_timeout_cleans_descendant_group(self):
        import signal, time
        from unittest.mock import patch
        original = subprocess.Popen
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp) / 'helper.pid'
            child_code = ('import subprocess,sys,time; '
                'p=subprocess.Popen([sys.executable,"-S","-c","import time; time.sleep(30)"]); '
                'open(sys.argv[1],"w").write(str(p.pid)); time.sleep(30)')
            def fixture(argv, **kw):
                self.assertTrue(kw['start_new_session'])
                self.assertEqual(argv[:3], ['git','ls-remote','--refs'])
                proc = original([sys.executable,'-S','-c',child_code,str(pidfile)], **kw)
                # Spawn handshake before releasing the blocked outer alarm.
                deadline = time.monotonic()+3
                while not pidfile.exists() and time.monotonic()<deadline:
                    time.sleep(0.01)
                if not pidfile.exists():
                    os.killpg(proc.pid,signal.SIGKILL)
                    proc.wait(timeout=2)
                    proc.stdout.close(); proc.stderr.close()
                    self.fail('local fixture did not start')
                return proc
            def helper_running(pid):
                try:
                    state = Path('/proc',str(pid),'stat').read_text().rsplit(') ',1)[1].split()[0]
                    return state not in ('Z','X')
                except FileNotFoundError:
                    return False
            pid = None
            try:
                with patch.object(subprocess,'Popen',side_effect=fixture):
                    with self.assertRaisesRegex(TimeoutError,'WALL_LIMIT_HOLD'):
                        w.wall_call(lambda:w.git_hold_refs('refs/heads/judun-feature-hold/fixture-'), 1)
                pid = int(pidfile.read_text())
                deadline = time.monotonic()+2
                while helper_running(pid) and time.monotonic()<deadline:
                    time.sleep(0.01)
                self.assertFalse(helper_running(pid))
            finally:
                if pid is None and pidfile.exists():
                    pid = int(pidfile.read_text())
                if pid is not None and helper_running(pid):
                    os.kill(pid,signal.SIGKILL)
    def test_wall_guard_preserves_result_and_original_error(self):
        self.assertEqual(w.wall_call(lambda: 'ok', 1), 'ok')
        def fail():
            raise ValueError('identity')
        with self.assertRaisesRegex(ValueError, 'identity'):
            w.wall_call(fail, 1)
    def test_existing_alarm_not_overridden(self):
        import signal
        signal.setitimer(signal.ITIMER_REAL, 10)
        try:
            with self.assertRaisesRegex(ValueError, 'TIMER_BUSY'):
                w.wall_call(lambda: None, 1)
            self.assertGreater(signal.getitimer(signal.ITIMER_REAL)[0], 0)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
    def test_late_attestation_cannot_yield_ready(self):
        now=[0]
        def attest():
            now[0]+=20
            return receipt(N,F)
        with self.assertRaisesRegex(TimeoutError, 'TIMEOUT_HOLD'):
            w.wait(C,T,P,receipt(),pointer=lambda:C,read_build=lambda:B,attest=attest,
                clock=lambda:now[0],sleep=lambda s:now.__setitem__(0,now[0]+s),max_seconds=20,interval=2)
    def test_late_negative_scan_never_approves(self):
        now=[0]; attest=Mock()
        def hold(live):
            now[0]+=20
            return 'MODEL_TARGET_NOT_PROVEN'
        with self.assertRaisesRegex(TimeoutError, 'TIMEOUT_HOLD'):
            w.wait(C,T,P,receipt(),pointer=lambda:C,read_build=lambda:{**B,**PF},attest=attest,
                clock=lambda:now[0],sleep=lambda s:now.__setitem__(0,now[0]+s),max_seconds=20,interval=2,read_hold=hold)
        attest.assert_not_called()
    def test_http_date_with_server_clock_skew(self):
        from unittest.mock import patch
        error=HTTPError('https://example.invalid',429,'throttled',
            {'Retry-After':'Wed, 02 Dec 2026 09:01:00 GMT','Date':'Wed, 02 Dec 2026 09:00:00 GMT'},None)
        with patch.object(w.time,'time',return_value=9999999999):
            self.assertEqual(w.retry_delay(error,15,1),60)
    def test_duplicate_retry_after_fails_closed(self):
        from email.message import Message
        headers=Message();headers['Retry-After']='1';headers['Retry-After']='60'
        error=HTTPError('https://example.invalid',429,'throttled',headers,None)
        with self.assertRaises(HTTPError):
            w.retry_delay(error,15,1)
    def test_pending_observation_not_heartbeat_and_ready_priority(self):
        now=[0]; observed=[]; hold=Mock(side_effect=[None])
        reads=Mock(side_effect=[{**B,**PF},B])
        result,_=w.wait(C,T,P,receipt(),pointer=lambda:C,read_build=reads,attest=lambda:receipt(N,F),
            clock=lambda:now[0],sleep=lambda s:now.__setitem__(0,now[0]+s),max_seconds=20,interval=2,
            read_hold=hold,observe=lambda state,elapsed:observed.append((state,elapsed)))
        self.assertEqual(result,receipt(N,F))
        self.assertEqual(observed,[('RECEIPT_PENDING_OBSERVED',2),('RECEIPT_READY_OBSERVED',4)])
        hold.assert_called_once()

class IsolatedEntryTests(unittest.TestCase):
    def invoke(self, args, initial, build, pointer=C):
        # Exercise the real -I -B command with local-only fixtures. No secrets,
        # network, application requests, or release mutations are possible.
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); shutil.copyfile(w.__file__, root/'staging_qa_wait.py')
            (root/'staging_request_readback.py').write_text('def signed_target(commit): return '+repr(T)+'\ndef attest(commit): raise AssertionError("unexpected attestation")\n')
            (root/'stage_oidc_client.py').write_text('def github_id_token(): return "fixture"\ndef fetch_health(path, token): return '+repr(build)+'\n')
            (root/'staging_deploy_request.py').write_text('fetch=None\ndef request_commit(get): return '+repr(pointer)+'\n')
            (root/'feature_gate_policy.py').write_text('def paths(target): return []\ndef required(target, exists): return False\n')
            (root/'feature_qa_contract.py').write_text('def decode(raw): raise AssertionError("unexpected plan")\n')
            (root/'judun-staging-readback.json').write_text(json.dumps(initial))
            proc=subprocess.run([sys.executable,'-I','-B',str(root/'staging_qa_wait.py'),C,*args],cwd=root,env={**os.environ,'RUNNER_TEMP':str(root)},capture_output=True,text=True,timeout=10)
            ready=root/'judun-staging-qa-ready.json'
            return proc, json.loads(ready.read_text()) if ready.exists() else None
    def test_real_isolated_entry_preflight_pending(self):
        p,artifact=self.invoke(['--check-only'],receipt(),{**B,**PN,**PF})
        self.assertEqual(p.returncode,0,p.stderr);self.assertIn('PENDING',p.stdout);self.assertIsNone(artifact)
    def test_real_isolated_entry_ready(self):
        p,artifact=self.invoke([],receipt(N),B)
        self.assertEqual(p.returncode,0,p.stderr);self.assertEqual(artifact,receipt(N))
    def test_real_resume_entry_emits_matching_evidence(self):
        p,artifact=self.invoke(['--resume'],receipt(N),B)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(artifact,receipt(N))
        self.assertIn('RESUMED_MATCHING_TWO_PASS_RECEIPT',p.stdout)
    def test_check_only_stale_native_hash_is_pending(self):
        p,artifact=self.invoke(['--check-only'],receipt(N),{**B,'native_qa_receipt_sha256':'f'*64})
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertIn('PENDING',p.stdout)
        self.assertIsNone(artifact)
    def test_real_isolated_entry_wrong_identity(self):
        p,artifact=self.invoke(['--check-only'],receipt(),{**B,'payment_mode':'ecpay_live'})
        self.assertNotEqual(p.returncode,0);self.assertIn('QA_WAIT_STAGE_IDENTITY_DRIFT',p.stderr);self.assertIsNone(artifact)
    def test_real_isolated_entry_superseded(self):
        p,artifact=self.invoke(['--check-only'],receipt(),B,'f'*40)
        self.assertNotEqual(p.returncode,0);self.assertIn('QA_WAIT_SUPERSEDED',p.stderr);self.assertIsNone(artifact)
    def test_real_isolated_entry_invalid_flag(self):
        p,artifact=self.invoke(['--anything'],receipt(),B)
        self.assertNotEqual(p.returncode,0);self.assertIn('QA_WAIT_COMMIT',p.stderr);self.assertIsNone(artifact)

class TerminalHoldTests(unittest.TestCase):
    def fixture(self,**changes):
        import hashlib
        d={'schema':'judun.feature-terminal-hold.v1','status':'HOLD','release_approval':False,'candidate_commit':C,
           'tree':T['expected_source_tree_sha256'],'plan_sha256':P,'native_receipt_sha256':N['native_qa_receipt_sha256'],
           'code':'MODEL_TARGET_NOT_PROVEN','trace_counts':{'configured_target':True,'core_target':False,'core_no_fallback':False,'paid_present':5,'paid_target':4,'paid_no_fallback':4}}
        d.update(changes)
        raw=(json.dumps(d,sort_keys=True,separators=(',',':'))+'\n').encode()
        return raw,'refs/heads/judun-feature-hold/'+d['tree']+'-'+hashlib.sha256(raw).hexdigest()
    def check(self,raw,ref):
        return w.terminal_hold(raw,ref,C,T['expected_source_tree_sha256'],P,N['native_qa_receipt_sha256'])
    def test_exact_hold(self):
        self.assertEqual(self.check(*self.fixture()),'MODEL_TARGET_NOT_PROVEN')
    def test_wrong_hash(self):
        raw,ref=self.fixture();self.assertIsNone(self.check(raw+b' ',ref))
    def test_stale_candidate_plan_receipt(self):
        for field,value in [('candidate_commit','f'*40),('plan_sha256','f'*64),('native_receipt_sha256','f'*64)]:
            self.assertIsNone(self.check(*self.fixture(**{field:value})))
    def test_not_pass_or_approval(self):
        for changes in ({'status':'PASS'},{'release_approval':True},{'code':'UNKNOWN'}):
            self.assertIsNone(self.check(*self.fixture(**changes)))
    def test_wrong_count(self):
        raw,ref=self.fixture(trace_counts={'configured_target':True,'core_target':False,'core_no_fallback':False,'paid_present':1,'paid_target':4,'paid_no_fallback':4})
        self.assertIsNone(self.check(raw,ref))
    def test_live_match_and_no_ready_override(self):
        raw,ref=self.fixture();refs=Mock(return_value='1'*40+'\t'+ref+'\n');fetch=Mock(return_value=raw)
        self.assertEqual(w.read_terminal_hold(C,T,P,{**B,**PF},list_refs=refs,fetch=fetch),'MODEL_TARGET_NOT_PROVEN')
        fetch.assert_called_once_with('1'*40+'/diagnostic.json',8192)
        for live in (B,{**B,**PN,**PF},{**B,**PF,'native_qa_file_count':97}):
            self.assertIsNone(w.read_terminal_hold(C,T,P,live,list_refs=refs,fetch=fetch))
        refs.assert_called_once()
    def test_stale_evidence_ignored(self):
        raw,ref=self.fixture(native_receipt_sha256='f'*64)
        self.assertIsNone(w.read_terminal_hold(C,T,P,{**B,**PF},list_refs=lambda p:'1'*40+'\t'+ref,fetch=lambda *a:raw))
    def test_wait_early_hold_never_attests(self):
        t=[0];attest=Mock();read=Mock(return_value={**B,**PF})
        with self.assertRaisesRegex(ValueError,'QA_WAIT_TERMINAL_HOLD_MODEL_TARGET_NOT_PROVEN'):
            w.wait(C,T,P,receipt(),pointer=lambda:C,read_build=read,attest=attest,
                read_hold=lambda b:'MODEL_TARGET_NOT_PROVEN',clock=lambda:t[0],sleep=lambda s:t.__setitem__(0,t[0]+s),max_seconds=10,interval=2)
        self.assertEqual(t[0],2);attest.assert_not_called();read.assert_called_once()
    def test_ready_never_reads_hold(self):
        h=Mock(side_effect=AssertionError('negative lookup on ready'))
        t=[0]
        result,_=w.wait(C,T,P,receipt(),pointer=lambda:C,read_build=lambda:B,attest=lambda:receipt(N,F),
            read_hold=h,clock=lambda:t[0],sleep=lambda s:t.__setitem__(0,t[0]+s),max_seconds=10,interval=2)
        self.assertEqual(result,receipt(N,F));h.assert_not_called()


class CheckOnlyHoldTests(unittest.TestCase):
    def test_check_only_reports_hold_without_approval_artifact(self):
        import contextlib, hashlib, io
        from types import SimpleNamespace
        from unittest.mock import patch
        raw=b'{"fixture":true}'
        plan_sha=hashlib.sha256(raw).hexdigest()
        signed=Mock()
        for code,expected,resume in [('MODEL_TARGET_NOT_PROVEN','TERMINAL_HOLD_MODEL_TARGET_NOT_PROVEN',False),(None,'PENDING',False),('MODEL_TARGET_NOT_PROVEN','TERMINAL_HOLD_MODEL_TARGET_NOT_PROVEN',True)]:
            with self.subTest(code=code), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                (root/'judun-staging-readback.json').write_text(json.dumps(receipt(N)))
                (root/'plan.json').write_bytes(raw)
                (root/'plan.sig').write_bytes(b'fixture')
                (root/'keys').mkdir()
                (root/'keys/release_signing_public.pem').write_bytes(b'fixture')
                mods={
                    'staging_request_readback':SimpleNamespace(signed_target=lambda c:T,attest=Mock(side_effect=AssertionError('unexpected attest'))),
                    'stage_oidc_client':SimpleNamespace(fetch_health=lambda *a:{**B,**PF},github_id_token=lambda:'fixture'),
                    'staging_deploy_request':SimpleNamespace(fetch=Mock(),request_commit=lambda f:C),
                    'feature_gate_policy':SimpleNamespace(paths=lambda t:[root/'plan.json',root/'plan.sig'],required=lambda *a:True,signed=signed,ORIGINAL_PIN='fixture',target_identity=lambda t:I),
                    'feature_qa_contract':SimpleNamespace(decode=lambda r:{'schema':'judun.feature-qa-plan.v1','identity':I})
                }
                old=os.getcwd()
                try:
                    os.chdir(root)
                    out=io.StringIO()
                    with patch.dict(sys.modules,mods),patch.dict(os.environ,{'RUNNER_TEMP':tmp}),patch.object(w,'read_terminal_hold',return_value=code) as hold,contextlib.redirect_stdout(out):
                        w.main(C,check_only=not resume,resume=resume)
                    self.assertEqual(out.getvalue().strip(),'QA_WAIT_PREFLIGHT_PASS_NOT_RELEASE_APPROVAL '+expected)
                    hold.assert_called_once_with(C,T,plan_sha,{**B,**PF},list_refs=w.git_hold_refs,fetch=mods['staging_deploy_request'].fetch)
                    self.assertFalse((root/'judun-staging-qa-ready.json').exists())
                    mods['staging_request_readback'].attest.assert_not_called()
                finally:os.chdir(old)


class FunctionalV2HoldTests(unittest.TestCase):
    fixture = TerminalHoldTests.fixture
    check = TerminalHoldTests.check
    def v2(self, **changes):
        import hashlib
        d=json.loads(self.fixture()[0])
        del d['trace_counts']
        d.update(schema='judun.feature-terminal-hold.v2', code='CORE_MODEL_NOT_ALLOWED')
        d.update(changes)
        raw=json.dumps(d,sort_keys=True).encode()
        return raw,'refs/heads/judun-feature-hold/'+d['tree']+'-'+hashlib.sha256(raw).hexdigest()
    def test_functional_diagnostic_is_negative_only(self):
        raw,ref=self.v2()
        self.assertEqual(w.terminal_hold(raw,ref,C,T['expected_source_tree_sha256'],P,N['native_qa_receipt_sha256'],functional=True),'CORE_MODEL_NOT_ALLOWED')
        self.assertIsNone(self.check(raw,ref))
        self.assertIsNone(w.terminal_hold(*self.fixture(),C,T['expected_source_tree_sha256'],P,N['native_qa_receipt_sha256'],functional=True))
    def test_functional_diagnostic_rejects_stale_or_approval(self):
        for changes in ({'status':'PASS'},{'release_approval':True},{'code':'PAID_THEME_TARGET_NOT_PROVEN'},{'plan_sha256':'0'*64},{'candidate_commit':'0'*40}):
            raw,ref=self.v2(**changes)
            self.assertIsNone(w.terminal_hold(raw,ref,C,T['expected_source_tree_sha256'],P,N['native_qa_receipt_sha256'],functional=True))
    def test_functional_diagnostic_stale_ready_summary_is_not_current(self):
        raw,ref=self.v2()
        fetch=Mock(return_value=raw)
        refs=Mock(return_value='1'*40+'\t'+ref+'\n')
        self.assertEqual(w.read_terminal_hold(C,T,P,{**B,'feature_plan_sha256':'0'*64},list_refs=refs,fetch=fetch,functional=True),'CORE_MODEL_NOT_ALLOWED')
        self.assertIsNone(w.read_terminal_hold(C,T,P,B,list_refs=refs,fetch=fetch,functional=True))
        fetch.assert_called_once()
    def test_functional_diagnostic_conflict_is_hold(self):
        a,ar=self.v2()
        b,br=self.v2(code='CORE_FALLBACK_NOT_PROVEN')
        refs=lambda p:'1'*40+'\t'+ar+'\n'+'2'*40+'\t'+br+'\n'
        fetch=lambda path,limit:a if path.startswith('1') else b
        self.assertEqual(w.read_terminal_hold(C,T,P,{**B,**PF},list_refs=refs,fetch=fetch,functional=True),'FUNCTIONAL_DIAGNOSTIC_CONFLICT')

class NativeTerminalHoldTests(unittest.TestCase):
    def fixture(self, **changes):
        import hashlib
        d = {'schema':'judun.qa-recovery-diagnostic.v2','tree':T['expected_source_tree_sha256'],
             'candidate_commit':C,'phase':'confirmed','status':'HOLD','code':'TERMINAL_GENERIC_VALUE_ERROR',
             'detail':{'app_line':4322,'done':6,'total':10}}
        d.update(changes)
        raw=(json.dumps(d,sort_keys=True,separators=(',',':'))+'\n').encode()
        return raw,'refs/heads/judun-qa-diagnostics/'+T['expected_source_tree_sha256']+'-'+hashlib.sha256(raw).hexdigest()
    def check(self,raw,ref):
        return w.native_terminal_hold(raw,ref,C,T['expected_source_tree_sha256'])
    def test_exact_v200_shape(self):
        self.assertEqual(self.check(*self.fixture()),'TERMINAL_GENERIC_VALUE_ERROR')
    def test_v1_compatibility(self):
        import hashlib
        d=json.loads(self.fixture()[0]);del d['detail'];d['schema']='judun.qa-recovery-diagnostic.v1';d['code']='TERMINAL_PROVIDER'
        raw=json.dumps(d).encode();ref='refs/heads/judun-qa-diagnostics/'+d['tree']+'-'+hashlib.sha256(raw).hexdigest()
        self.assertEqual(self.check(raw,ref),'TERMINAL_PROVIDER')
    def test_reject_nonterminal_and_unbound(self):
        for changes in ({'status':'WAIT'},{'status':'READY'},{'code':'SAME_CASE_READY'},{'code':'LOCK_BUSY'},
                        {'code':'ORIGINAL_NOT_ATTEMPTED'},{'candidate_commit':'f'*40},{'tree':'f'*64},
                        {'code':[]},{'phase':[]},{'release_approval':True},{'schema':'unknown'}):
            with self.subTest(changes=changes):self.assertIsNone(self.check(*self.fixture(**changes)))
    def test_reject_hash_and_invalid_detail(self):
        raw,ref=self.fixture();self.assertIsNone(self.check(raw+b' ',ref))
        for detail in ({'app_line':True,'done':6,'total':10},{'app_line':4322,'done':11,'total':10},
                       {'app_line':100001,'done':6,'total':10},{'app_line':4322,'done':6,'total':2001}):
            self.assertIsNone(self.check(*self.fixture(detail=detail)))
        self.assertIsNone(self.check(*self.fixture(phase='free_done')))
    def test_duplicate_json(self):
        import hashlib
        raw=self.fixture()[0].replace(b'"status":"HOLD"',b'"status":"WAIT","status":"HOLD"')
        ref='refs/heads/judun-qa-diagnostics/'+T['expected_source_tree_sha256']+'-'+hashlib.sha256(raw).hexdigest()
        self.assertIsNone(self.check(raw,ref))
    def test_live_pending_and_pass_precedence(self):
        raw,ref=self.fixture();refs=Mock(return_value='1'*40+'\t'+ref);fetch=Mock(return_value=raw)
        live={**B,**PN,**PF}
        self.assertEqual(w.read_any_hold(C,T,P,live,list_refs=refs,fetch=fetch),'NATIVE_DIAGNOSTIC_TERMINAL_GENERIC_VALUE_ERROR')
        refs.assert_called_once();fetch.assert_called_once_with('1'*40+'/diagnostic.json',4096)
        for live in (B,{**B,**PN,**F},{**B,**PN,**PF,'native_qa_file_count':False}):
            self.assertIsNone(w.read_native_terminal_hold(C,T,live,list_refs=refs,fetch=fetch))
        refs.assert_called_once()
    def test_conflict_not_cause_selection(self):
        a,ra=self.fixture();b,rb=self.fixture(code='TERMINAL_GENERIC_TIMEOUT_ERROR')
        self.assertEqual(w.read_native_terminal_hold(C,T,{**B,**PN,**PF},list_refs=lambda p:'1'*40+' '+ra+'\n'+'2'*40+' '+rb,
            fetch=lambda path,lim:a if path.startswith('1') else b),'NATIVE_DIAGNOSTIC_CONFLICT')
    def test_wait_stops_without_replay_or_attestation(self):
        t=[0];a,ref=self.fixture();attest=Mock();pointer=Mock(return_value=C)
        with self.assertRaisesRegex(ValueError,'QA_WAIT_TERMINAL_HOLD_NATIVE_DIAGNOSTIC_TERMINAL_GENERIC_VALUE_ERROR'):
            w.wait(C,T,P,receipt(),pointer=pointer,read_build=lambda:{**B,**PN,**PF},attest=attest,
                   read_hold=lambda live:w.read_any_hold(C,T,P,live,list_refs=lambda p:'1'*40+' '+ref,fetch=lambda *args:a),
                   clock=lambda:t[0],sleep=lambda s:t.__setitem__(0,t[0]+s),max_seconds=10,interval=2)
        self.assertEqual(t[0],2);attest.assert_not_called();self.assertEqual(pointer.call_count,3)
    def test_superseded_after_diagnostic(self):
        t=[0];a,ref=self.fixture();attest=Mock();pointer=Mock(side_effect=[C,C,'f'*40])
        with self.assertRaisesRegex(ValueError,'SUPERSEDED'):
            w.wait(C,T,P,receipt(),pointer=pointer,read_build=lambda:{**B,**PN,**PF},attest=attest,
                read_hold=lambda live:w.read_any_hold(C,T,P,live,list_refs=lambda p:'1'*40+' '+ref,fetch=lambda *args:a),
                clock=lambda:t[0],sleep=lambda s:t.__setitem__(0,t[0]+s),max_seconds=10,interval=2)
        attest.assert_not_called()


if __name__=='__main__':unittest.main()
