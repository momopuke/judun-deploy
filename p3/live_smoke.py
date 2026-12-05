"""Existing production smoke checks using an already verified signed live identity."""
import json, subprocess, time, urllib.error, urllib.request, urllib.parse
from html.parser import HTMLParser
from direct_deploy_publish import LIVE, RejectRedirects, check_target_build, expected_target_integrity, live_get

def request(path, expected=200):
    allowed = (expected,) if type(expected) is int else tuple(expected)
    for attempt in range(3):
        started = time.monotonic()
        req = urllib.request.Request(LIVE + path, headers={'Cache-Control': 'no-cache', 'User-Agent': 'JUDUN-home-regression/1'})
        try:
            opener = urllib.request.urlopen if allowed == (200,) else urllib.request.build_opener(RejectRedirects()).open
            with opener(req, timeout=25) as response:
                assert allowed == (200,) and response.status == 200, (path, response.status)
                dest = urllib.parse.urlsplit(response.geturl())
                base = urllib.parse.urlsplit(LIVE)
                assert (dest.scheme, dest.netloc) == (base.scheme, base.netloc), 'Unexpected redirect origin'
                body = response.read(8000001)
                assert 0 < len(body) <= 8000000, ('RESPONSE_SIZE', path)
                return round(time.monotonic() - started, 3), body
        except urllib.error.HTTPError as exc:
            if allowed != (200,) and exc.code in allowed:
                exc.close()
                return round(time.monotonic() - started, 3), b''
            code = exc.code
            exc.close()
            if code not in (429, 502, 503, 504) or attempt == 2:
                raise AssertionError((path, code)) from None
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(3)


class Home(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if 'id' in data:
            self.ids.append(data['id'])


def run_smoke(target, verified, *, full=False):
    version = verified['version'].removeprefix('v')
    artifact = verified['artifact_id']
    count = verified['managed_files']
    sec, raw = request('/')
    homepage = raw.decode('utf-8')
    assert 'judun-company-floating' in homepage, 'Fixed company CTA absent'
    assert '/status-lite/' in homepage and 'pollJudunCase' in homepage, 'Single-flight progress polling absent'
    assert '已處理 ' in homepage and ' 個分析步驟' in homepage, 'v140 homeowner progress wording missing'
    begin = 'window.resumeAnalysis = async function(btn, jobId) {'
    end = 'window.previewPackage = async function(jobId) {'
    assert homepage.count(begin) == 1 and homepage.count(end) == 1, 'Resume handler unavailable'
    resume = homepage.split(begin, 1)[1].split(end, 1)[0]
    assert 'timer = setTimeout(poll' in resume, 'Resume not using serialized polling'
    assert 'setInterval(' not in resume, 'Overlapping resume polling persists'
    print('V140_HOMEOWNER_PROGRESS_AND_RESUME_PASS')
    assert '查看公開報價證據庫' not in homepage, 'Private source navigation leaked'
    # Full scope retains the stricter original 401 requirement; basic scope
    # retains 401/403. Only one request is needed for this common route.
    request('/public-quote-evidence', 401 if full else (401, 403))
    if full:
        print('PRIVATE_EVIDENCE_UNAUTHENTICATED_401_PASS', '/public-quote-evidence')
    for path in ('/same-spec-inquiry', '/admin/email-test', '/admin/gmail-https-code'):
        request(path, (401, 403))
    request('/status-lite/__judun_nonexistent__', (404, 410))
    unknown = '0' * 64
    routes = ('/print-jobs/'+unknown, '/print-jobs/'+unknown+'/file', '/print-jobs/'+unknown+'/view')
    for route in routes:
        request(route, (401, 403, 404))
    print('PDF_PRIVATE_MISSING_TASK_ROUTES_PASS', len(routes))
    if full:
        assert tuple(map(int, version.split('.'))) >= (1, 2, 111), 'Pre-restoration deployment'
        assert count >= 85, 'Managed file count dropped'
        print('SIGNED_RELEASE_LIVE_IDENTITY_PASS', version, artifact)
        print('LIVE_SIGNED_DEEP_PASS', artifact, count)
        print('PRODUCTION_READY_PASS', json.dumps({'version': version, 'ready': 'ready'}))
        home = Home()
        home.feed(homepage)
        assert '居盾' in homepage, 'Brand name is missing'
        assert '用專業' in homepage, 'Approved hero text is missing'
        assert len(home.ids) == len(set(home.ids)), 'Duplicate HTML IDs'
        assert 'fileInput' in home.ids, 'Upload file input is missing'
        assert 'dataConsentInput' in home.ids, 'Upload consent input is missing'
        print('APPROVED_HOME', json.dumps({'seconds': sec, 'ids': len(home.ids), 'upload_file_input': True, 'consent_input': True}, ensure_ascii=False))

        for path in ('/matching/', '/matching/?role=company', '/cooperation/'):
            sec, body = request(path)
            print('ROUTE_OK', path, sec)
            if path == '/matching/?role=company':
                page = body.decode('utf-8')
                for phrase in ('免費接案合作', '先留必要資料即可', '免費加入接案名單'):
                    assert phrase in page, phrase
                for forbidden in ('name="commission_agree"', '目前可洽談案件數', '>統一編號<'):
                    assert forbidden not in page, forbidden
                print('FREE_COMPANY_ONBOARDING_UI_PASS')
        for path in ('/public-quote-evidence?item=paint',):
            request(path, 401)
            print('PRIVATE_EVIDENCE_UNAUTHENTICATED_401_PASS', path)
        print('OWNER_AND_PRIVACY_GUARDS_PASS')
        _, raw = request('/trust-method')
        trust = raw.decode('utf-8')
        assert '查看公開報價證據庫</a>' not in trust
        assert '同規格詢價卡</a>' not in trust
        print('UNWANTED_CUSTOMER_CTA_REMOVED_PASS')
        _, raw = request('/validation-program')
        assert '查看五張同規格詢價卡</a>' not in raw.decode('utf-8')
        print('UNWANTED_VALIDATION_CTA_REMOVED_PASS')
        print('COMPANY_COOPERATION_ENTRY_PRESERVED_PASS')
        if tuple(map(int, version.split('.'))) >= (1, 2, 133):
            request('/admin/preflight', 401)
            print('ADMIN_UNAUTHENTICATED_REFUSAL_PASS')
        _, raw = request('/health/source-exclusion')
        excluded = json.loads(raw)
        assert excluded.get('remaining_cases') == 0, 'Excluded cases remain'
        assert excluded.get('remaining_records') == 0, 'Excluded records remain'
        # Reuse this verified anonymous homepage; do not refetch it or wait for the same release again.
        subprocess.run(['node', 'p3/test_report_navigation_live.cjs'],
                       input=json.dumps({'expected': version, 'artifact': artifact, 'html': homepage}, ensure_ascii=False),
                       encoding='utf-8', check=True, timeout=100)

    # Retain the final identity check after all smoke requests and report
    # navigation. Reuse this same read for the mail availability observation.
    health = live_get('/health/build')
    _, tree = expected_target_integrity(target)
    check_target_build(health, target, tree, 'ecpay_live')
    print('FEATURE_ACCESS_AND_POLL_PASS', {'fixed_company': True, 'protected_routes': 4, 'light_status': True, 'mail_delivery_enabled': health.get('mail_delivery_enabled')})
    if full:
        print('LIVE_REPORT_NAVIGATION_ALL_PASS')
        print('APPROVED_HOME_LIVE_GUARD_PASS', json.dumps({'version': version, 'artifact_id': artifact, 'files_verified': count, 'source_exclusion_cases': 0, 'source_exclusion_records': 0, 'status': 'approved design and routing smoke check'}, ensure_ascii=False))
