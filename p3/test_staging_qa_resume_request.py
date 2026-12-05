import datetime as dt
import unittest
from unittest.mock import Mock
import staging_qa_resume_request as r

C = 'a'*40
NOW = dt.datetime(2026, 12, 5, 17, 0, tzinfo=dt.timezone.utc)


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
        request = Mock(return_value={'total_count': 2, 'workflow_runs': [
            {'workflow_id': r.WORKFLOW_ID, 'event': 'issue_comment'},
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
