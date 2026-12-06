import datetime as dt
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError
import staging_qa_resume_request as r

C = 'a'*40
NOW = dt.datetime(2026, 12, 5, 17, 0, tzinfo=dt.timezone.utc)


class ReadRetryTests(unittest.TestCase):
    PATH = '/git/ref/heads/main'

    def error(self, code=503, headers=None, path=None):
        return HTTPError(r.BASE + self.PATH if path is None else path,
                         code, 'fixture', headers or {}, None)

    def test_transient_get_recovers_once_with_bounded_delay(self):
        for code in (429, 502, 503, 504):
            with self.subTest(code=code):
                request=Mock(side_effect=[self.error(code, {'Retry-After':'3'}), {'ok':True}])
                sleep=Mock()
                call=r.bounded_read_retry(request,sleep=sleep)
                self.assertEqual(call(self.PATH),{'ok':True})
                self.assertEqual(request.call_count,2)
                sleep.assert_called_once_with(3)

    def test_shared_retry_budget_across_get_paths(self):
        next_path='/actions/runs?branch=main&status=queued&per_page=100'
        request=Mock(side_effect=[self.error(), {}, self.error(path=r.BASE+next_path)])
        sleep=Mock(); call=r.bounded_read_retry(request,sleep=sleep)
        self.assertEqual(call(self.PATH),{})
        with self.assertRaises(HTTPError): call(next_path)
        self.assertEqual(request.call_count,3)
        sleep.assert_called_once_with(2)

    def test_second_transient_failure_is_not_retried(self):
        request=Mock(side_effect=[self.error(),self.error()])
        sleep=Mock()
        with self.assertRaises(HTTPError):
            r.bounded_read_retry(request,sleep=sleep)(self.PATH)
        self.assertEqual(request.call_count,2)
        sleep.assert_called_once_with(2)

    def test_auth_wrong_origin_or_unbounded_retry_after_not_retried(self):
        for error in (self.error(401), self.error(403), self.error(404),
                      self.error(path='https://example.invalid'),
                      self.error(headers={'Retry-After':'30'}),
                      self.error(headers={'Retry-After':'invalid'})):
            with self.subTest(error=error):
                request=Mock(side_effect=error); sleep=Mock()
                with self.assertRaises(HTTPError):
                    r.bounded_read_retry(request,sleep=sleep)(self.PATH)
                request.assert_called_once_with(self.PATH); sleep.assert_not_called()

    def test_dispatch_post_never_retried_even_on_transient_status(self):
        path=r.WORKFLOW+'/dispatches'
        body={'ref':'main','inputs':{'qa_candidate_commit':C}}
        request=Mock(side_effect=self.error(path=r.BASE+path)); sleep=Mock()
        with self.assertRaises(HTTPError):
            r.bounded_read_retry(request,sleep=sleep)(path,body)
        request.assert_called_once_with(path,body); sleep.assert_not_called()

    def test_normal_get_and_post_no_extra_calls(self):
        request=Mock(side_effect=[{'ok':True},None]); sleep=Mock()
        call=r.bounded_read_retry(request,sleep=sleep)
        self.assertEqual(call(self.PATH),{'ok':True})
        self.assertIsNone(call(r.WORKFLOW+'/dispatches',{}))
        self.assertEqual(request.call_count,2); sleep.assert_not_called()


class RelayTests(unittest.TestCase):
    def setUp(self):
        owner = {'id': r.OWNER_ID, 'login': r.OWNER}
        self.event = {'action': 'created', 'repository': {'id': r.REPO_ID, 'full_name': r.REPO, 'owner': owner},
                      'issue': {'number': 22, 'state': 'open'}, 'sender': dict(owner),
                      'comment': {'user': dict(owner), 'author_association': 'OWNER',
                                  'created_at': '2026-12-05T17:00:00Z', 'body': 'JUDUN_QA_RESUME '+C}}
        self.env = {'GITHUB_EVENT_NAME': 'issue_comment', 'GITHUB_REF': 'refs/heads/main',
                    'GITHUB_REPOSITORY': r.REPO, 'GITHUB_ACTOR_ID': str(r.OWNER_ID), 'GITHUB_RUN_ATTEMPT': '1'}
        self.pointer = Mock(return_value={'candidate_commit': C})
        self.active = Mock(return_value=False)
        self.dispatch = Mock()

    def run_relay(self):
        return r.relay(self.event, self.env, NOW, pointer=self.pointer, active=self.active, dispatch=self.dispatch)

    def reject(self):
        with self.assertRaises(ValueError):
            self.run_relay()
        self.dispatch.assert_not_called()

    def test_exact_owner_dispatch(self):
        self.assertEqual(self.run_relay(), 'QA_RELAY_DISPATCH_ACCEPTED_NOT_QA_APPROVAL')
        self.dispatch.assert_called_once_with(C)
        self.assertEqual(self.pointer.call_count, 2)

    def test_active_observer_no_dispatch(self):
        self.active.return_value = True
        self.assertEqual(self.run_relay(), 'QA_RELAY_ALREADY_IN_FLIGHT')
        self.dispatch.assert_not_called()

    def test_superseded(self):
        self.pointer.return_value = {'candidate_commit': 'b'*40}
        self.reject()

    def test_pointer_race(self):
        self.pointer.side_effect = [{'candidate_commit': C}, {'candidate_commit': 'b'*40}]
        self.reject()

    def test_wrong_actor(self):
        self.event['sender']['id'] = 1
        self.reject()
        self.pointer.assert_not_called()

    def test_wrong_comment_author(self):
        self.event['comment']['user']['id'] = 1
        self.reject()

    def test_wrong_issue(self):
        self.event['issue']['number'] = 23
        self.reject()

    def test_pr_not_issue(self):
        self.event['issue']['pull_request'] = {}
        self.reject()

    def test_wrong_repository(self):
        self.event['repository']['id'] = 1
        self.reject()

    def test_wrong_ref(self):
        self.env['GITHUB_REF'] = 'refs/heads/other'
        self.reject()

    def test_rerun_not_replayed(self):
        self.env['GITHUB_RUN_ATTEMPT'] = '2'
        self.reject()

    def test_expired(self):
        self.event['comment']['created_at'] = '2026-12-05T16:54:59Z'
        self.reject()

    def test_extra_command(self):
        self.event['comment']['body'] += '\nextra'
        self.reject()

    def test_edited_event(self):
        self.event['action'] = 'edited'
        self.reject()

    def test_ambiguous_post_not_retried(self):
        self.dispatch.side_effect = TimeoutError('POST response lost')
        with self.assertRaises(TimeoutError):
            self.run_relay()
        self.dispatch.assert_called_once_with(C)

    def test_repository_level_list_ignores_relay_and_unrelated_workflow(self):
        request = Mock(return_value={'total_count': 3, 'workflow_runs': [
            {'workflow_id': r.WORKFLOW_ID, 'event': 'issue_comment'},
            {'workflow_id': r.WORKFLOW_ID, 'event': 'workflow_run'},
            {'workflow_id': 1, 'event': 'push'}]})
        self.assertFalse(r.active_original_runs(request))
        self.assertEqual(request.call_count, len(r.ACTIVE_STATES))
        self.assertEqual([c.args[0] for c in request.call_args_list], [
            '/actions/runs?branch=main&status='+x+'&per_page=100' for x in r.ACTIVE_STATES])

    def test_repository_level_list_detects_original_push_and_dispatch(self):
        for event in ('push', 'workflow_dispatch'):
            with self.subTest(event=event):
                request = Mock(return_value={'total_count': 1, 'workflow_runs': [
                    {'workflow_id': r.WORKFLOW_ID, 'event': event}]})
                self.assertTrue(r.active_original_runs(request))
                request.assert_called_once()

    def test_repository_level_list_fails_closed_on_truncation_or_bad_rows(self):
        for data in ({'total_count': 101, 'workflow_runs': []},
                     {'total_count': 1, 'workflow_runs': []},
                     {'total_count': 1, 'workflow_runs': [{'event': 'push'}]},
                     {'total_count': True, 'workflow_runs': [{}]}):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, 'QA_RELAY_RUN_'):
                r.active_original_runs(Mock(return_value=data))

class DeliveryTests(unittest.TestCase):
    def setUp(self):
        owner = {'id': r.OWNER_ID, 'login': r.OWNER}
        repo = {'id': r.REPO_ID, 'full_name': r.REPO, 'owner': owner}
        self.tree, self.receipt, self.plan = 'b'*64, 'c'*64, 'd'*64
        self.event = {'action':'completed','repository':repo,'workflow_run':{
            'id':47518221525,'workflow_id':r.DELIVERY_ID,'name':r.DELIVERY_NAME,
            'path':'.github/workflows/feature-envelope.yml','event':'push','status':'completed',
            'conclusion':'success','run_attempt':1,'head_repository':repo,'repository':repo,
            'actor':owner,'triggering_actor':owner,'head_sha':'e'*40,
            'head_branch':'judun-feature-qa-evidence/'+self.tree+'-'+self.receipt,
            'created_at':'2026-12-05T16:59:40Z','updated_at':'2026-12-05T16:59:55Z'}}
        self.env = {'GITHUB_EVENT_NAME':'workflow_run','GITHUB_REF':'refs/heads/main',
                    'GITHUB_REPOSITORY':r.REPO,'GITHUB_RUN_ATTEMPT':'1'}
        self.meta = {'schema':'judun.feature-qa-cms.v1','tree':self.tree,
            'native_receipt_sha256':'a'*64,'feature_receipt_sha256':self.receipt,
            'plan_sha256':self.plan,'ciphertext_sha256':'f'*64,'ciphertext_bytes':3878,
            'recipient_cert_der_sha256':r.RECIPIENT_PIN}
        import json
        self.pointer = Mock(return_value={'candidate_commit':C})
        self.metadata = Mock(side_effect=lambda _: json.dumps(self.meta).encode())
        self.target = Mock(return_value={'expected_source_tree_sha256':self.tree})
        self.published = Mock(return_value=False)
        self.plan_hash = Mock(return_value=self.plan)
        self.active = Mock(return_value=False)
        self.evidence = Mock(return_value=False)
        self.snapshot = Mock()
        self.dispatch = Mock()
        self.t = 0
    def run_auto(self):
        return r.auto_relay(self.event,self.env,NOW,pointer=self.pointer,metadata=self.metadata,
            target=self.target,published=self.published,plan_hash=self.plan_hash,active=self.active,
            evidence_present=self.evidence,dispatch=self.dispatch,snapshot=self.snapshot,clock=lambda:self.t,
            sleep=lambda n:setattr(self,'t',self.t+n))
    def reject(self):
        with self.assertRaises(ValueError):
            self.run_auto()
        self.dispatch.assert_not_called()
    def test_ready_no_active_dispatch_immediately(self):
        self.assertEqual(self.run_auto(),'QA_DELIVERY_DISPATCH_ACCEPTED_NOT_QA_APPROVAL')
        self.dispatch.assert_called_once_with(C)
        self.assertEqual(self.t,0)
        self.target.assert_called_once_with(C)
        self.published.assert_called_once_with(self.target.return_value)
        self.plan_hash.assert_called_once_with(self.target.return_value)
        self.assertEqual(self.snapshot.call_count,2)
    def test_main_drift_before_dispatch_stops_without_reverification(self):
        self.snapshot.side_effect=[None, ValueError('QA_DELIVERY_MAIN_CHANGED')]
        self.reject()
        self.target.assert_called_once_with(C)
        self.published.assert_called_once()
    def test_main_drift_at_entry_never_reads_candidate(self):
        self.snapshot.side_effect=ValueError('QA_DELIVERY_MAIN_CHANGED')
        self.reject()
        self.target.assert_not_called()
        self.published.assert_not_called()
    def test_main_snapshot_exact_ref_and_commit(self):
        obj={'ref':'refs/heads/main','object':{'type':'commit','sha':C}}
        read=Mock(return_value=obj)
        r.require_main_snapshot(read,C)
        read.assert_called_once_with('/git/ref/heads/main')
        for bad in ({'ref':'refs/heads/other','object':obj['object']},
                    {'ref':'refs/heads/main','object':{'type':'tag','sha':C}},
                    {'ref':'refs/heads/main','object':{'type':'commit','sha':'b'*40}}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError,'QA_DELIVERY_MAIN_CHANGED'):
                r.require_main_snapshot(Mock(return_value=bad),C)
    def test_race_active_then_expired_recovers(self):
        self.active.side_effect=[True,False]
        self.assertEqual(self.run_auto(),'QA_DELIVERY_DISPATCH_ACCEPTED_NOT_QA_APPROVAL')
        self.dispatch.assert_called_once_with(C)
        self.assertEqual(self.t,15)
    def test_race_active_then_evidence_no_duplicate(self):
        self.active.side_effect=[True,False]
        self.evidence.return_value=True
        self.assertEqual(self.run_auto(),'QA_DELIVERY_ORIGINAL_EVIDENCE_PRESENT')
        self.dispatch.assert_not_called()
    def test_active_bound(self):
        self.active.return_value=True
        self.assertEqual(self.run_auto(),'QA_DELIVERY_ORIGINAL_IN_FLIGHT_HOLD')
        self.assertEqual(self.t,120)
        self.dispatch.assert_not_called()
    def test_already_published_no_dispatch(self):
        self.published.return_value=True
        self.assertEqual(self.run_auto(),'QA_DELIVERY_ALREADY_PUBLISHED')
        self.metadata.assert_not_called()
        self.dispatch.assert_not_called()
    def test_other_tree_no_dispatch(self):
        self.target.return_value={'expected_source_tree_sha256':'f'*64}
        self.assertEqual(self.run_auto(),'QA_DELIVERY_OTHER_CANDIDATE')
        self.dispatch.assert_not_called()
    def test_wrong_plan(self):
        self.plan_hash.return_value='f'*64
        self.reject()
    def test_bad_metadata(self):
        self.meta['feature_receipt_sha256']='f'*64
        self.reject()
    def test_pointer_change(self):
        self.pointer.side_effect=[{'candidate_commit':C},{'candidate_commit':C},{'candidate_commit':'b'*40}]
        self.reject()
    def test_source_wrong_workflow(self):
        self.event['workflow_run']['workflow_id']=1
        self.reject()
    def test_source_wrong_actor(self):
        self.event['workflow_run']['actor']={'id':1,'login':'other'}
        self.reject()
    def test_source_wrong_branch(self):
        self.event['workflow_run']['head_branch']='main'
        self.reject()
    def test_source_failure(self):
        for conclusion in ('failure','cancelled'):
            with self.subTest(conclusion=conclusion):
                self.event['workflow_run']['conclusion']=conclusion
                with self.assertRaisesRegex(ValueError,'QA_DELIVERY_SOURCE_'+conclusion.upper()+'_HOLD'):
                    self.run_auto()
        self.metadata.assert_not_called(); self.active.assert_not_called()
        self.evidence.assert_not_called(); self.dispatch.assert_not_called()

    def test_failed_delivery_of_other_or_published_candidate_is_ignored(self):
        self.event['workflow_run']['conclusion']='failure'
        self.target.return_value={'expected_source_tree_sha256':'f'*64}
        self.assertEqual(self.run_auto(),'QA_DELIVERY_OTHER_CANDIDATE')
        self.target.return_value={'expected_source_tree_sha256':self.tree}
        self.published.return_value=True
        self.assertEqual(self.run_auto(),'QA_DELIVERY_ALREADY_PUBLISHED')
        self.dispatch.assert_not_called(); self.metadata.assert_not_called()

    def test_failed_delivery_cannot_authorize_dispatch(self):
        self.event['workflow_run']['conclusion']='failure'
        with self.assertRaisesRegex(ValueError,'QA_DELIVERY_WORKFLOW'):
            r.delivery_event(self.event,self.env,NOW)
        self.event['workflow_run']['actor']={'id':1,'login':'other'}
        self.reject(); self.pointer.assert_not_called()

    def test_failed_delivery_superseded_or_main_drift_does_not_dispatch(self):
        self.event['workflow_run']['conclusion']='failure'
        self.pointer.side_effect=[{'candidate_commit':C},{'candidate_commit':C},{'candidate_commit':'f'*40}]
        with self.assertRaisesRegex(ValueError,'QA_DELIVERY_SUPERSEDED'): self.run_auto()
        self.pointer.side_effect=None
        self.snapshot.side_effect=[None,ValueError('QA_DELIVERY_MAIN_CHANGED')]
        with self.assertRaisesRegex(ValueError,'QA_DELIVERY_MAIN_CHANGED'): self.run_auto()
        self.dispatch.assert_not_called(); self.metadata.assert_not_called()
    def test_source_rerun(self):
        self.event['workflow_run']['run_attempt']=2
        self.reject()
    def test_source_expired(self):
        self.event['workflow_run']['created_at']='2026-12-05T16:50:00Z'
        self.event['workflow_run']['updated_at']='2026-12-05T16:54:59Z'
        self.reject()
    def test_source_fork(self):
        self.event['workflow_run']['head_repository']={'id':1}
        self.reject()
    def test_source_post_ambiguous_no_retry(self):
        self.dispatch.side_effect=TimeoutError('POST uncertain')
        with self.assertRaises(TimeoutError): self.run_auto()
        self.dispatch.assert_called_once_with(C)
    def test_existing_evidence_only_original_success(self):
        row={'name':'judun-staging-qa-ready-'+C+'-2','expired':False,
            'created_at':'2026-12-05T16:59:50Z','workflow_run':{
                'id':123,'repository_id':r.REPO_ID,'head_repository_id':r.REPO_ID,
                'head_branch':'main','head_sha':'a'*40}}
        full={'id':123,'workflow_id':r.WORKFLOW_ID,'head_sha':'a'*40,
            'event':'push','run_attempt':2,'head_branch':'main',
            'updated_at':'2026-12-05T17:00:00Z',
            'repository':{'id':r.REPO_ID},'head_repository':{'id':r.REPO_ID}}
        request=Mock(side_effect=[{'total_count':1,'workflow_runs':[full]},
                                  {'total_count':1,'artifacts':[row]}])
        self.assertTrue(r.recent_evidence(request,C,NOW-dt.timedelta(seconds=20)))
        self.assertIn('/artifacts?name=judun-staging-qa-ready-'+C+'-2',request.call_args.args[0])
        full['workflow_id']=1
        self.assertFalse(r.recent_evidence(Mock(return_value={'total_count':1,'workflow_runs':[full]}),C,NOW-dt.timedelta(seconds=20)))
    def test_existing_evidence_truncated_blocks(self):
        with self.assertRaisesRegex(ValueError,'QA_DELIVERY_RECENT_RUN_LIST'):
            r.recent_evidence(Mock(return_value={'total_count':101,'workflow_runs':[]}),C,NOW)
