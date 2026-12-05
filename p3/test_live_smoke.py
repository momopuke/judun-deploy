import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import live_smoke as smoke

HOME = """居盾 用專業 <input id="fileInput"><input id="dataConsentInput"> judun-company-floating /status-lite/ pollJudunCase 已處理  個分析步驟 window.resumeAnalysis = async function(btn, jobId) { timer = setTimeout(poll window.previewPackage = async function(jobId) {"""
TARGET = {}
VERIFIED = {'version':'v1.2.204','artifact_id':'fixture','managed_files':98}


class LiveSmokeTests(unittest.TestCase):
    def fixture(self, path, expected=200):
        if path == '/':
            return 0.01, HOME.encode()
        if path == '/matching/?role=company':
            return 0.01, '免費接案合作 先留必要資料即可 免費加入接案名單'.encode()
        if path == '/health/source-exclusion':
            return 0.01, b'{"remaining_cases":0,"remaining_records":0}'
        return 0.01, b'ok'

    def run_fixture(self, full):
        with (patch.object(smoke, 'request', side_effect=self.fixture) as request,
              patch.object(smoke, 'live_get', return_value={}) as health,
              patch.object(smoke, 'expected_target_integrity', return_value=(98,'tree')),
              patch.object(smoke, 'check_target_build') as check,
              patch.object(smoke.subprocess, 'run') as node):
            smoke.run_smoke(TARGET, VERIFIED, full=full)
            check.assert_called_once_with({}, TARGET, 'tree', 'ecpay_live')
            health.assert_called_once_with('/health/build')
            calls = [c.args for c in request.call_args_list]
            self.assertEqual(len(calls),len({c[0] for c in calls}))
            self.assertEqual(sum(c[0]=='/' for c in calls),1)
            self.assertIn(('/public-quote-evidence',401 if full else (401,403)),calls)
            for path in ('/same-spec-inquiry','/admin/email-test','/admin/gmail-https-code'):
                self.assertIn((path,(401,403)),calls)
            self.assertIn(('/status-lite/__judun_nonexistent__',(404,410)),calls)
            for suffix in ('','/file','/view'):
                self.assertIn(('/print-jobs/'+'0'*64+suffix,(401,403,404)),calls)
            self.assertEqual(node.call_count,int(full))
            if full:
                self.assertEqual(json.loads(node.call_args.kwargs['input'])['html'],HOME)
                for path in ('/matching/','/matching/?role=company','/cooperation/','/trust-method','/validation-program','/health/source-exclusion'):
                    self.assertIn((path,),calls)
                self.assertIn(('/public-quote-evidence?item=paint',401),calls)
                self.assertIn(('/admin/preflight',401),calls)
            else:
                self.assertEqual(len(calls),9)

    def test_basic(self):
        self.run_fixture(False)

    def test_full(self):
        self.run_fixture(True)

    def test_bad_home_stops(self):
        with patch.object(smoke,'request',return_value=(0,b'bad')) as request:
            with self.assertRaises(AssertionError):
                smoke.run_smoke(TARGET,VERIFIED,full=True)
            request.assert_called_once_with('/')

    def test_protected_route_success_fails(self):
        response=MagicMock()
        response.__enter__.return_value=response
        response.status=200
        with patch.object(smoke.urllib.request,'build_opener') as opener:
            opener.return_value.open.return_value=response
            with self.assertRaises(AssertionError):
                smoke.request('/private',(401,403))

    def test_strict_401_and_allowed_denial_sets(self):
        for code,allowed,accepted in ((401,401,True),(403,401,False),
                                      (403,(401,403),True),(404,(401,403,404),True),
                                      (410,(404,410),True),(302,(401,403),False)):
            with self.subTest(code=code,allowed=allowed), patch.object(smoke.urllib.request,'build_opener') as opener:
                opener.return_value.open.side_effect=HTTPError(smoke.LIVE+'/private',code,'fixture',{},None)
                if accepted:
                    self.assertEqual(smoke.request('/private',allowed)[1],b'')
                else:
                    with self.assertRaises(AssertionError):
                        smoke.request('/private',allowed)

    def test_final_signed_identity_drift_stops(self):
        with (patch.object(smoke,'request',side_effect=self.fixture),
              patch.object(smoke,'live_get',return_value={}),
              patch.object(smoke,'expected_target_integrity',return_value=(98,'tree')),
              patch.object(smoke,'check_target_build',side_effect=ValueError('drift'))):
            with self.assertRaisesRegex(ValueError,'drift'):
                smoke.run_smoke(TARGET,VERIFIED,full=False)
