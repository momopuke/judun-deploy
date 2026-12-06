"""Offline tests for sanitized, duplicate-resistant release failure logging."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('release_failure_report',
                                              HERE / 'release_failure_report.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

SHA = 'a' * 40
RUN = '45000000000'
RESULTS = dict(original_signed_production='success',
               release_change_classification='success',
               offline_guard='success',
               dual_site_minute_recheck='failure',
               maintenance_commission_readonly='skipped',
               qa_readonly_relay='skipped')


class FailureReportTest(unittest.TestCase):
    def test_build_sanitized_failure(self):
        marker, body = module.build_failure(RUN, '1', SHA, RESULTS)
        self.assertIn('45000000000', body)
        self.assertIn(marker, body)
        self.assertIn('BLOCKED', body)
        self.assertNotIn('JUDUN_STAGE_AUTH_TOKEN', body)
        self.assertNotIn('GITHUB_TOKEN', body)

    def test_success_or_skip_means_no_failure(self):
        self.assertIsNone(module.build_failure(
            RUN, '1', SHA, dict(RESULTS, dual_site_minute_recheck='skipped')))
        self.assertIsNone(module.build_failure(
            RUN, '1', SHA, dict(RESULTS, dual_site_minute_recheck='success')))

    def test_maintenance_failure_and_cancel_are_reported_without_release_failure(self):
        for status in ('failure', 'cancelled'):
            r = dict(RESULTS, original_signed_production='skipped',
                     offline_guard='skipped', dual_site_minute_recheck='skipped',
                     maintenance_commission_readonly=status)
            with self.subTest(status=status):
                marker, body = module.build_failure(RUN, '1', SHA, r)
                self.assertIn('maintenance_commission_readonly=' + status, body)
                self.assertIn('禁止直接重簽重送', body)
                self.assertNotIn('GITHUB_TOKEN', body)
                self.assertIn('BLOCKED', body)

    def test_successful_maintenance_is_not_an_incident(self):
        r = dict(RESULTS, original_signed_production='skipped',
                 offline_guard='skipped', dual_site_minute_recheck='skipped',
                 maintenance_commission_readonly='success')
        self.assertIsNone(module.build_failure(RUN, '1', SHA, r))

    def test_maintenance_job_status_must_be_explicit(self):
        r = dict(RESULTS)
        del r['maintenance_commission_readonly']
        with self.assertRaisesRegex(module.ReportError, 'INVALID_JOB_LIST'):
            module.build_failure(RUN, '1', SHA, r)

    def test_qa_relay_failure_and_cancel_are_reported_without_release_failure(self):
        for status in ('failure','cancelled'):
            r = {name: 'skipped' for name,_ in module.JOBS}
            r['qa_readonly_relay'] = status
            with self.subTest(status=status):
                marker, body = module.build_failure(RUN,'1',SHA,r)
                self.assertIn('qa_readonly_relay='+status,body)
                self.assertIn('POST 結果不明不得盲重送',body)
                self.assertIn('不得重播業務 QA',body)
                self.assertNotIn('GITHUB_TOKEN',body)
    def test_qa_relay_success_and_skip_do_not_raise_incident(self):
        for status in ('success','skipped'):
            r = {name:'skipped' for name,_ in module.JOBS}
            r['qa_readonly_relay']=status
            self.assertIsNone(module.build_failure(RUN,'1',SHA,r))
    def test_workflow_wires_qa_relay_alert(self):
        workflow = (HERE.parent / '.github/workflows/verify-v1286-live.yml').read_text()
        report = workflow.split('  report-failed-release:',1)[1]
        self.assertIn('needs: [qa-comment-relay,',report)
        self.assertIn('JUDUN_QA_RELAY_RESULT: ${{ needs.qa-comment-relay.result }}',report)
        self.assertNotIn('actions: write',report)
        self.assertNotIn('id-token: write',report)

    def test_workflow_wires_maintenance_alert(self):
        workflow = (HERE.parent / '.github/workflows/verify-v1286-live.yml').read_text()
        report = workflow.split('  report-failed-release:', 1)[1]
        self.assertIn('maintenance-commission-readonly]', report)
        for status in ('failure', 'cancelled'):
            self.assertIn("needs.maintenance-commission-readonly.result == '" + status + "'", report)
        self.assertIn('JUDUN_MAINTENANCE_RESULT: ${{ needs.maintenance-commission-readonly.result }}', report)
        self.assertIn('issues: write', report)
        self.assertNotIn('id-token: write', report)

    def test_workflow_reports_every_failed_or_cancelled_dependency(self):
        workflow = (HERE.parent / '.github/workflows/verify-v1286-live.yml').read_text()
        report = workflow.split('  report-failed-release:', 1)[1]
        condition = next(line for line in report.splitlines() if line.startswith('    if:'))
        jobs = ('classify-push', 'verify', 'postrelease-guard-offline',
                'postrelease-dual-site-recheck', 'maintenance-commission-readonly', 'qa-comment-relay')
        for job in jobs:
            for status in ('failure', 'cancelled'):
                with self.subTest(job=job, status=status):
                    self.assertIn("needs." + job + ".result == '" + status + "'", condition)
        for status in ('success', 'skipped'):
            self.assertNotIn("== '" + status + "'", condition)

    def test_feature_plan_updates_resume_readonly_qa(self):
        workflow = (HERE.parent / '.github/workflows/verify-v1286-live.yml').read_text()
        trigger = workflow.split('  workflow_dispatch:', 1)[0]
        self.assertIn('branches: [main]', trigger)
        self.assertIn('      - "ops/feature-qa-plans/**"\n', trigger)
        classify = workflow.split('  classify-push:', 1)[1].split('  verify:', 1)[0]
        release_paths = classify.split('release_paths = {', 1)[1].split('}', 1)[0]
        self.assertNotIn('feature-qa-plans', release_paths)
        self.assertEqual(classify.count("'git', 'diff'"), 1)
        continuation = workflow.split('      - name: Continue to stable QA evidence', 1)[1].split('      - name: Preserve stable QA evidence', 1)[0]
        self.assertIn("steps.stage_request.outputs.commit != ''", continuation)
        self.assertIn("steps.stage_request.outputs.readback == 'true'", continuation)
        self.assertIn("required = requires_readback(commit, os.environ['STAGING_REQUEST_CHANGED'], verify_package())", workflow)
        self.assertEqual(workflow.count("steps.stage_request.outputs.readback == 'true'"), 3)
        self.assertIn("signed_release_changed == 'false'", continuation)
        self.assertIn('STAGING_REQUEST_CHANGED: ${{ needs.classify-push.outputs.staging_request_changed }}', continuation)
        self.assertIn('false) args+=(--resume)', continuation)
        self.assertIn('p3/staging_qa_wait.py "${args[@]}"', continuation)
        self.assertIn('test -s "$proof"', continuation)
        self.assertIn("if: steps.qa_continue.outputs.ready == 'true'", workflow)
        postrelease = workflow.split('  postrelease-dual-site-recheck:', 1)[1].split('  report-failed-release:', 1)[0]
        self.assertIn("if: needs.classify-push.outputs.signed_release_changed == 'true'", postrelease)

    def test_unit_test_edits_use_offline_ci_without_live_readback(self):
        root = HERE.parent / '.github/workflows'
        live = (root / 'verify-v1286-live.yml').read_text()
        unified = (root / 'judun-p0-unified-acceptance.yml').read_text()
        live_paths = live.split('  workflow_dispatch:', 1)[0]
        unified_paths = unified.split('  workflow_dispatch:', 1)[0]
        self.assertEqual(unified_paths.count('      - "p3/**"\n'), 1)
        self.assertIn('  push:\n    branches: [main]\n    paths: &acceptance_paths\n', unified_paths)
        self.assertIn('  pull_request:\n    paths: *acceptance_paths\n', unified_paths)
        publisher = unified.split('  main-signed-publisher:', 1)[1]
        for name in ('test_direct_deploy_publish.py', 'test_release_postcheck.py',
                     'test_stage_oidc_client.py', 'test_staging_qa_wait.py',
                     'test_release_failure_report.py'):
            with self.subTest(name=name):
                self.assertNotIn('      - "p3/' + name + '"\n', live_paths)
                pattern = 'test_staging*.py' if name == 'test_staging_qa_wait.py' else name
                self.assertIn("unittest discover -s p3 -p '" + pattern + "'", publisher)
        for path in ('.github/workflows/verify-v1286-live.yml',
                     '.github/scripts/verify_release.py', 'p3/direct_deploy_publish.py',
                     'p3/release_postcheck.py', 'p3/stage_oidc_client.py',
                     'p3/staging_qa_wait.py', 'p3/release_failure_report.py',
                     'channel/stable.json', 'channel/stable.json.sig.b64', 'releases/**',
                     'ops/oidc-verify-request.json', 'ops/staging-request.json',
                     'ops/feature-qa-plans/**', 'ops/maintenance-request.json'):
            self.assertIn('      - "' + path + '"\n', live_paths)
        self.assertIn('  workflow_dispatch:', live)
        self.assertIn('test_staging_qa_wait.py', live.split('jobs:', 1)[1])

    def test_unified_scope_uses_protected_push_event(self):
        workflow = (HERE.parent / '.github/workflows/judun-p0-unified-acceptance.yml').read_text()
        section = workflow.split('  release-boundary:', 1)[1].split('  quality:', 1)[0]
        script = textwrap.dedent(section.split("          python3 - <<'PY'\n", 1)[1].split('          PY', 1)[0])
        scenarios = (
            ({'README.md': 'new'}, 'push', 'valid', (False, False, False, False)),
            ({'ops/staging-request.json': 'new'}, 'push', 'valid', (False, False, False, True)),
            ({'ops/maintenance-request.json': 'new'}, 'push', 'valid', (False, False, False, True)),
            ({'ops/staging-request.json': 'new', 'ops/feature-qa-plans/'+'a'*64+'.json':'plan',
              'ops/feature-qa-plans/'+'a'*64+'.json.sig.b64':'sig'}, 'push', 'valid', (False, False, False, False)),
            ({'ops/maintenance-request.json': 'new', 'README.md': 'new'}, 'push', 'valid', (False, False, False, False)),
            ({'.github/workflows/verify-v1286-live.yml': 'new'}, 'push', 'valid', (False, False, True, False)),
            ({'p3/test_maintenance_commission_verify.py': 'new'}, 'push', 'valid', (False, False, True, False)),
            ({'p0/README.md': 'new'}, 'push', 'valid', (True, False, False, False)),
            ({'p3/attest_encrypted_source.py': 'new'}, 'push', 'valid', (False, True, False, False)),
            ({'channel/stable.json': 'new', 'README.md': 'new'}, 'push', 'valid', (False, False, False, False)),
            ({'ops/staging-request.json': 'new'}, 'push', 'zero', (False, False, True, False)),
            ({'ops/staging-request.json': 'new'}, 'push', 'wrong_head', (False, False, True, False)),
            ({'ops/staging-request.json': 'new'}, 'push', 'nonancestor', (False, False, True, False)),
            ({'ops/staging-request.json': 'new'}, 'push', 'missing', (False, False, True, False)),
            ({'ops/staging-request.json': 'new'}, 'workflow_dispatch', 'valid', (False, False, True, False)),
        )
        for changes, kind, baseline, expected in scenarios:
            with self.subTest(changes=changes, kind=kind, baseline=baseline), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                repo = root / 'repo'
                repo.mkdir()
                def git(*args):
                    return subprocess.check_output(['git', '-C', str(repo), *args],
                                                   text=True, stderr=subprocess.PIPE, timeout=10).strip()
                def write(path, value):
                    p = repo / path
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(value)
                git('init', '-q')
                git('config', 'user.name', 'Fixture')
                git('config', 'user.email', 'fixture@example.invalid')
                write('README.md', 'base')
                git('add', '.')
                git('commit', '-qm', 'base')
                before = git('rev-parse', 'HEAD')
                for name, value in changes.items():
                    write(name, value)
                git('add', '-A')
                git('commit', '-qm', 'next')
                head = git('rev-parse', 'HEAD')
                git('update-ref', 'refs/remotes/origin/main', head)
                event = {'before': before, 'after': head}
                if baseline == 'zero':
                    event['before'] = '0' * 40
                elif baseline == 'wrong_head':
                    event['after'] = before
                elif baseline == 'nonancestor':
                    git('checkout', '--detach', before)
                    git('commit', '--allow-empty', '-qm', 'different branch')
                    event['before'] = git('rev-parse', 'HEAD')
                    git('checkout', '--detach', head)
                elif baseline == 'missing':
                    event = {}
                event_path = root / 'event.json'
                event_path.write_text(__import__('json').dumps(event))
                output = root / 'output'
                env = dict(os.environ, GITHUB_EVENT_NAME=kind, GITHUB_REF='refs/heads/main',
                           GITHUB_SHA=head, GITHUB_EVENT_PATH=str(event_path), GITHUB_OUTPUT=str(output))
                proc = subprocess.run(['python3', '-c', script], cwd=repo, env=env,
                                      capture_output=True, text=True, timeout=10)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                flags = dict(line.split('=') for line in output.read_text().splitlines())
                self.assertEqual(tuple(flags[k] == 'true' for k in
                    ('historical_home_changed', 'historical_cms_changed', 'maintenance_verifier_changed',
                     'pointer_only_push')), expected)
                stage_only = (kind == 'push' and baseline == 'valid' and
                              (set(changes) == {'ops/staging-request.json'} or
                               set(changes) == {'ops/staging-request.json',
                                 'ops/feature-qa-plans/'+'a'*64+'.json',
                                 'ops/feature-qa-plans/'+'a'*64+'.json.sig.b64'}))
                self.assertEqual(flags['stage_control_only_push'], str(stage_only).lower())
                if kind == 'push' and baseline == 'valid':
                    self.assertIn('APPROVED_DIFF_FILES ' + str(len(changes)), proc.stdout)
                    self.assertIn('SIGNED_CHANNEL_UNCHANGED ' + str('channel/stable.json' not in changes), proc.stdout)
                else:
                    self.assertIn('RELEASE_BOUNDARY_SCOPE_UNKNOWN_FULL_REGRESSION', proc.stdout)
                    self.assertNotIn('SIGNED_CHANNEL_UNCHANGED', proc.stdout)

    def test_unified_main_shallow_scope_preserves_ancestry(self):
        workflow = (HERE.parent / '.github/workflows/judun-p0-unified-acceptance.yml').read_text()
        section = workflow.split('  release-boundary:', 1)[1].split('  quality:', 1)[0]
        self.assertIn("github.ref == 'refs/heads/main') && 2 || 0", section)
        script = textwrap.dedent(section.split("          python3 - <<'PY'\n", 1)[1].split('          PY', 1)[0])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / 'repo'
            repo.mkdir()
            def git(cwd, *args):
                return subprocess.check_output(['git', '-C', str(cwd), *args],
                                               stderr=subprocess.PIPE, text=True, timeout=10).strip()
            git(repo, 'init', '-q', '-b', 'main')
            git(repo, 'config', 'user.name', 'Fixture')
            git(repo, 'config', 'user.email', 'fixture@example.invalid')
            (repo / 'ops').mkdir()
            pointer = repo / 'ops/staging-request.json'
            pointer.write_text('old')
            git(repo, 'add', '.')
            git(repo, 'commit', '-qm', 'base')
            base = git(repo, 'rev-parse', 'HEAD')
            git(repo, 'checkout', '-qb', 'other')
            git(repo, 'commit', '--allow-empty', '-qm', 'nonancestor')
            nonancestor = git(repo, 'rev-parse', 'HEAD')
            git(repo, 'checkout', 'main')
            (repo / 'README.md').write_text('docs')
            git(repo, 'add', '.')
            git(repo, 'commit', '-qm', 'docs')
            parent = git(repo, 'rev-parse', 'HEAD')
            pointer.write_text('new')
            git(repo, 'commit', '-qam', 'pointer')
            head = git(repo, 'rev-parse', 'HEAD')
            cases = (
                (parent, head, False, True, False, False),
                (base, head, True, False, False, False),
                (nonancestor, head, True, False, True, False),
                ('0'*40, head, False, False, True, False),
                (base, parent, False, False, True, False),
                (base, head, True, False, True, True),
            )
            for i, (before, after, fetch, pointer_only, unknown, broken_remote) in enumerate(cases):
                with self.subTest(i=i):
                    clone = root / ('clone-' + str(i))
                    git(root, 'clone', '-q', '--depth=2', repo.as_uri(), str(clone))
                    self.assertEqual(git(clone, 'rev-parse', '--is-shallow-repository'), 'true')
                    if broken_remote:
                        git(clone, 'remote', 'set-url', 'origin', (root / 'missing').as_uri())
                    event = root / ('event-' + str(i))
                    event.write_text(__import__('json').dumps({'before': before, 'after': after}))
                    output = root / ('output-' + str(i))
                    env = dict(os.environ, GITHUB_EVENT_NAME='push', GITHUB_REF='refs/heads/main',
                               GITHUB_SHA=head, GITHUB_EVENT_PATH=str(event), GITHUB_OUTPUT=str(output))
                    run = subprocess.run(['python3', '-c', script], cwd=clone, env=env,
                                         capture_output=True, text=True, timeout=75)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertEqual('RELEASE_BOUNDARY_HISTORY_FETCH_REQUIRED' in run.stdout, fetch)
                    self.assertEqual('RELEASE_BOUNDARY_SCOPE_UNKNOWN_FULL_REGRESSION' in run.stdout, unknown)
                    flags = dict(line.split('=') for line in output.read_text().splitlines())
                    self.assertEqual(flags['pointer_only_push'], str(pointer_only).lower())
                    self.assertEqual(flags['maintenance_verifier_changed'], str(unknown).lower())
                    self.assertEqual(git(clone, 'rev-parse', 'HEAD'), head)

    def test_unified_premerge_boundary_still_fails_closed(self):
        workflow = (HERE.parent / '.github/workflows/judun-p0-unified-acceptance.yml').read_text()
        section = workflow.split('  release-boundary:', 1)[1].split('  quality:', 1)[0]
        script = textwrap.dedent(section.split("          python3 - <<'PY'\n", 1)[1].split('          PY', 1)[0])
        scenarios = (
            ({'p3/fixture.py': 'ok'}, 'valid', None),
            ({'ops/maintenance-request.json': 'new'}, 'valid', None),
            ({'ops/staging-request.json':'new','ops/feature-qa-plans/'+'a'*64+'.json':'plan',
              'ops/feature-qa-plans/'+'a'*64+'.json.sig.b64':'sig'}, 'valid', None),
            ({'ops/staging-request.json':'new','ops/feature-qa-plans/'+'a'*64+'.json':'plan'},
              'valid','STAGING_PLAN_POINTER_MUST_BE_ATOMIC'),
            ({'ops/staging-request.json':'new','ops/feature-qa-plans/'+'a'*64+'.json':'plan',
              'ops/feature-qa-plans/'+'b'*64+'.json.sig.b64':'sig'}, 'valid','STAGING_PLAN_POINTER_MUST_BE_ATOMIC'),
            ({'ops/maintenance-request.json': 'new', 'README.md': 'new'}, 'valid', 'MAINTENANCE_POINTER_MUST_BE_ONLY_CHANGE'),
            ({'channel/stable.json': 'new', 'README.md': 'new'}, 'valid', 'RELEASE_BOUNDARY_FAILURE'),
            ({'keys/new.pem': 'bad'}, 'valid', 'RELEASE_BOUNDARY_FAILURE'),
            ({'releases/fixture.cms.b64': 'bad'}, 'valid', 'RELEASE_BOUNDARY_FAILURE'),
            ({'.github/workflows/judun-report-entry-live.yml': 'retired'}, 'valid', 'RELEASE_BOUNDARY_FAILURE'),
            ({'README.md': 'new'}, 'wrong_head', 'RELEASE_BOUNDARY_PR_MERGE_IDENTITY_MISMATCH'),
            ({'README.md': 'new'}, 'wrong_merge', 'RELEASE_BOUNDARY_PR_MERGE_IDENTITY_MISMATCH'),
            ({'README.md': 'new'}, 'wrong_base_ref', 'RELEASE_BOUNDARY_UNEXPECTED_PR_BASE_OR_SHA'),
        )
        for changes, case, error in scenarios:
            with self.subTest(changes=changes, case=case), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                repo = root / 'repo'
                repo.mkdir()
                def git(*args):
                    return subprocess.check_output(['git', '-C', str(repo), *args],
                                                   text=True, stderr=subprocess.PIPE, timeout=10).strip()
                git('init', '-q', '-b', 'main')
                git('config', 'user.name', 'Fixture')
                git('config', 'user.email', 'fixture@example.invalid')
                (repo / 'README.md').write_text('old')
                git('add', '.')
                git('commit', '-qm', 'base')
                base = git('rev-parse', 'HEAD')
                git('checkout', '-qb', 'change')
                for name, value in changes.items():
                    path = repo / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(value)
                git('add', '.')
                git('commit', '-qm', 'change')
                head = git('rev-parse', 'HEAD')
                git('checkout', 'main')
                git('merge', '--no-ff', '-m', 'synthetic merge', 'change')
                merge = git('rev-parse', 'HEAD')
                event = {'pull_request': {
                    'base': {'sha': base, 'ref': 'other' if case == 'wrong_base_ref' else 'main'},
                    'head': {'sha': base if case == 'wrong_head' else head},
                }}
                event_path = root / 'event.json'
                event_path.write_text(__import__('json').dumps(event))
                output = root / 'output'
                env = dict(os.environ, GITHUB_EVENT_NAME='pull_request', GITHUB_REF='refs/pull/1/merge',
                           GITHUB_SHA=head if case == 'wrong_merge' else merge,
                           GITHUB_EVENT_PATH=str(event_path), GITHUB_OUTPUT=str(output))
                result = subprocess.run(['python3', '-c', script], cwd=repo, env=env,
                                        capture_output=True, text=True, timeout=10)
                if error is not None:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stderr)
                    self.assertFalse(output.exists())
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('pointer_only_push=false', output.read_text())
                    self.assertIn('stage_control_only_push=false', output.read_text())
                    self.assertIn('SIGNED_CHANNEL_UNCHANGED True', result.stdout)
                    self.assertIn('APPROVED_DIFF_FILES ' + str(len(changes)), result.stdout)

    def test_control_only_merge_reuses_static_tests_without_skipping_live_checks(self):
        workflow = (HERE.parent / '.github/workflows/verify-v1286-live.yml').read_text()
        block = workflow.split('  classify-push:', 1)[1].split('  verify:', 1)[0]
        script = textwrap.dedent(block.split("          python3 - <<'PY'\n", 1)[1].split('          PY', 1)[0])
        plan = 'ops/feature-qa-plans/'+'a'*64+'.json'
        stage = {'ops/staging-request.json':'new', plan:'p', plan+'.sig.b64':'s'}
        formal = {'channel/stable.json':'new','channel/stable.json.sig.b64':'s',
                  'releases/v1.2.205-fixture.cms.b64':'cms'}
        for changes, expected, merge in (
            (stage, True, True), (formal, True, True),
            ({'ops/staging-request.json':'new'}, True, True),
            ({**stage, 'p3/live_smoke.py':'changed'}, False, True),
            ({**formal, 'README.md':'mixed'}, False, True),
            ({'ops/staging-request.json':'new', plan:'p'}, False, True),
            (stage, False, False), (formal, False, False),
        ):
            with self.subTest(changes=changes, merge=merge), tempfile.TemporaryDirectory() as directory:
                root=Path(directory)
                repo=root/'repo'; repo.mkdir()
                def git(*args):
                    return subprocess.check_output(['git','-C',str(repo),*args],
                        stderr=subprocess.PIPE,text=True,timeout=10).strip()
                git('init','-q','-b','main')
                git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
                (repo/'README.md').write_text('base')
                git('add','.');git('commit','-qm','base')
                before=git('rev-parse','HEAD')
                if merge:
                    git('checkout','-qb','candidate')
                for name, value in changes.items():
                    f=repo/name;f.parent.mkdir(parents=True,exist_ok=True);f.write_text(value)
                git('add','.');git('commit','-qm','control')
                if merge:
                    git('checkout','main');git('merge','--no-ff','-m','merge','candidate')
                head=git('rev-parse','HEAD')
                out=root/'output'
                env=dict(os.environ,EVENT_KIND='push',BEFORE_SHA=before,HEAD_SHA=head,GITHUB_OUTPUT=str(out))
                result=subprocess.run(['python3','-c',script],cwd=repo,env=env,capture_output=True,text=True,timeout=10)
                self.assertEqual(result.returncode,0,result.stderr)
                flags=dict(line.split('=') for line in out.read_text().splitlines())
                self.assertEqual(flags['control_only'],str(expected).lower())
        self.assertEqual(workflow.count("if: needs.classify-push.outputs.control_only != 'true'"),2)
        self.assertIn("python3 .github/scripts/verify_release.py live --full-smoke",workflow)
        self.assertIn("if: needs.classify-push.outputs.signed_release_changed == 'true'",workflow)
        self.assertIn("run: sleep 65",workflow)

    def test_exact_qa_continuation_is_readonly_and_does_not_cancel_production(self):
        workflow = (HERE.parent / '.github/workflows/verify-v1286-live.yml').read_text()
        block = workflow.split('  classify-push:', 1)[1].split('  verify:', 1)[0]
        script = textwrap.dedent(block.split("          python3 - <<'PY'\n", 1)[1].split('          PY', 1)[0])
        for candidate, ref, pointer, expected in (
            ('', 'refs/heads/main', SHA, 'full'),
            (SHA, 'refs/heads/main', SHA, 'qa'),
            ('b'*40, 'refs/heads/main', SHA, None),
            (SHA, 'refs/heads/other', SHA, None),
            ('bad', 'refs/heads/main', SHA, None),
            (SHA, 'refs/heads/main', None, None),
        ):
            with self.subTest(candidate=candidate, ref=ref, pointer=pointer), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); repo=root/'repo'; repo.mkdir()
                def git(*args):
                    return subprocess.check_output(['git','-C',str(repo),*args],
                        stderr=subprocess.PIPE,text=True,timeout=10).strip()
                git('init','-q','-b','main')
                git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
                (repo/'ops').mkdir()
                (repo/'ops/staging-request.json').write_text(__import__('json').dumps({'candidate_commit':pointer}))
                git('add','.');git('commit','-qm','base')
                head=git('rev-parse','HEAD');out=root/'output'
                env=dict(os.environ,EVENT_KIND='workflow_dispatch',HEAD_SHA=head,GITHUB_REF=ref,
                         QA_CANDIDATE_INPUT=candidate,GITHUB_OUTPUT=str(out))
                result=subprocess.run(['python3','-c',script],cwd=repo,env=env,capture_output=True,text=True,timeout=10)
                if expected is None:
                    self.assertNotEqual(result.returncode,0)
                    self.assertFalse(out.exists())
                    continue
                self.assertEqual(result.returncode,0,result.stderr)
                flags=dict(line.split('=') for line in out.read_text().splitlines())
                self.assertEqual(flags['qa_candidate'],SHA if expected=='qa' else '')
                self.assertEqual(flags['signed_release_changed'],str(expected=='full').lower())
                self.assertEqual(flags['full_smoke'],str(expected=='full').lower())
                self.assertEqual(flags['staging_request_changed'],'false')
                self.assertEqual(flags['maintenance_only'],'false')
        self.assertIn("'judun-qa-readback' || format('judun-production-verification-{0}'", workflow)
        self.assertIn("cancel-in-progress: ${{ github.event_name != 'issue_comment' && github.event_name != 'workflow_run' && (github.event_name != 'workflow_dispatch' || inputs.qa_candidate_commit == '') }}", workflow)
        self.assertIn("'judun-qa-comment-relay' || format('judun-ignored-comment-{0}', github.run_id)", workflow)
        self.assertIn("if: github.event_name == 'push' || github.event_name == 'workflow_dispatch'", block)
        self.assertIn("workflows: ['Judun encrypted feature QA delivery']",workflow)
        self.assertIn("github.event.workflow_run.workflow_id == 438849515",workflow)
        self.assertIn("ref: ${{ github.sha }}",workflow.split('  qa-comment-relay:',1)[1].split('  classify-push:',1)[0])
        relay=workflow.split('  qa-comment-relay:',1)[1].split('  classify-push:',1)[0]
        self.assertIn("github.actor_id == '126347129'",relay)
        self.assertIn("github.event.issue.number == 22",relay)
        for conclusion in ('success','failure','cancelled'):
            self.assertIn("github.event.workflow_run.conclusion == '"+conclusion+"'",relay)
        self.assertIn("github.event.workflow_run.run_attempt == 1",relay)
        self.assertIn("actions: write",relay)
        self.assertNotIn("id-token:",relay)
        self.assertNotIn("contents: write",relay)
        self.assertIn("persist-credentials: false",relay)
        verify=workflow.split('  verify:',1)[1].split('  postrelease-guard-offline:',1)[0]
        self.assertIn("&& needs.classify-push.outputs.qa_candidate == ''",verify)
        stage=workflow.split('      - name: Read the protected staging request',1)[1].split('      - name: Attest live staging',1)[0]
        self.assertIn("commit != exact or request_commit(fetch) != exact",stage)
        self.assertIn("requires_readback(commit",stage)
        self.assertIn("run: sleep 65",workflow)

    def test_release_scope_from_one_real_git_diff(self):
        workflow = (HERE.parent / '.github/workflows/verify-v1286-live.yml').read_text()
        block = workflow.split('  classify-push:', 1)[1].split('  verify:', 1)[0]
        script = textwrap.dedent(block.split("          python3 - <<'PY'\n", 1)[1].split('          PY', 1)[0])
        request = '{"schema":"judun.oidc-stage-health-request.v1","release_id":"fixture","nonce":"aaaaaaaaaaaaaaaa"}'
        initial = {'README.md': 'old', 'channel/stable.json': '{"release_id":"fixture"}',
                   'channel/stable.json.sig.b64': 'old', 'releases/old.cms.b64': 'old',
                   'ops/staging-request.json': 'old', 'ops/maintenance-request.json': 'old',
                   'ops/oidc-verify-request.json': request}
        scenarios = (
            ({'README.md': 'new'}, (False, False, False)),
            ({'ops/staging-request.json': 'new'}, (False, True, False)),
            ({'ops/maintenance-request.json': 'new'}, (False, False, True)),
            ({'ops/maintenance-request.json': 'new', 'README.md': 'new'}, (False, False, False)),
            ({'channel/stable.json.sig.b64': 'new'}, (True, False, False)),
            ({'releases/odd\nfilename': 'new'}, (True, False, False)),
            ({'releases/old.cms.b64': None, 'old.cms.b64': 'old'}, (True, False, False)),
            ({'ops/feature-qa-plans/plan.json': 'new'}, (False, False, False)),
            ({'ops/oidc-verify-request.json': request.replace('aaaaaaaaaaaaaaaa', 'bbbbbbbbbbbbbbbb')}, (True, False, False)),
            ({'ops/oidc-verify-request.json': '{}'}, None),
            ({'ops/oidc-verify-request.json': None}, None),
        )
        for changes, expected in scenarios:
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                repo = root / 'repo'
                repo.mkdir()
                def git(*args):
                    return subprocess.check_output(['git', '-C', str(repo), *args],
                                                   stderr=subprocess.PIPE, text=True, timeout=10).strip()
                def write(path, value):
                    file = repo / path
                    file.parent.mkdir(parents=True, exist_ok=True)
                    if value is None:
                        file.unlink()
                    else:
                        file.write_text(value)
                git('init', '-q')
                git('config', 'user.name', 'Fixture')
                git('config', 'user.email', 'fixture@example.invalid')
                for path, value in initial.items():
                    write(path, value)
                git('add', '.')
                git('commit', '-qm', 'base')
                before = git('rev-parse', 'HEAD')
                for path, value in changes.items():
                    write(path, value)
                git('add', '-A')
                git('commit', '-qm', 'change')
                head = git('rev-parse', 'HEAD')
                output = root / 'output'
                env = dict(os.environ, EVENT_KIND='push', BEFORE_SHA=before,
                           HEAD_SHA=head, GITHUB_OUTPUT=str(output))
                run = subprocess.run(['python3', '-c', script], cwd=repo, env=env,
                                     capture_output=True, timeout=10, check=False)
                if expected is None:
                    self.assertNotEqual(run.returncode, 0)
                    self.assertFalse(output.exists())
                else:
                    self.assertEqual(run.returncode, 0, run.stderr)
                    values = dict(line.split('=') for line in output.read_text().splitlines())
                    actual = tuple(values[k] == 'true' for k in
                                   ('signed_release_changed', 'staging_request_changed', 'maintenance_only'))
                    self.assertEqual(actual, expected)

    def test_release_scope_shallow_checkout_fetches_only_exact_missing_base(self):
        workflow = (HERE.parent / '.github/workflows/verify-v1286-live.yml').read_text()
        block = workflow.split('  classify-push:', 1)[1].split('  verify:', 1)[0]
        self.assertIn('fetch-depth: 2', block)
        script = textwrap.dedent(block.split("          python3 - <<'PY'\n", 1)[1].split('          PY', 1)[0])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / 'repo'
            repo.mkdir()

            def git(cwd, *args):
                return subprocess.check_output(['git', '-C', str(cwd), *args],
                                               stderr=subprocess.PIPE, text=True, timeout=10).strip()

            git(repo, 'init', '-q')
            git(repo, 'config', 'user.name', 'Fixture')
            git(repo, 'config', 'user.email', 'fixture@example.invalid')
            (repo / 'channel').mkdir()
            (repo / 'channel/stable.json').write_text('base')
            git(repo, 'add', '.')
            git(repo, 'commit', '-qm', 'base')
            base = git(repo, 'rev-parse', 'HEAD')
            (repo / 'channel/stable.json').write_text('signed change')
            git(repo, 'commit', '-qam', 'signed change')
            parent = git(repo, 'rev-parse', 'HEAD')
            (repo / 'README.md').write_text('docs')
            git(repo, 'add', '.')
            git(repo, 'commit', '-qm', 'tip')
            head = git(repo, 'rev-parse', 'HEAD')
            scenarios = (
                (parent, head, False, False),
                (base, head, True, True),
                ('0' * 40, head, False, True),
                ('f' * 40, head, True, None),
                (parent, base, False, None),
            )
            for index, (before, event_head, fetch, expected) in enumerate(scenarios):
                with self.subTest(index=index):
                    clone = root / ('clone-' + str(index))
                    subprocess.run(['git', 'clone', '-q', '--depth=2', repo.as_uri(), str(clone)],
                                   check=True, capture_output=True, timeout=10)
                    self.assertEqual(git(clone, 'rev-parse', '--is-shallow-repository'), 'true')
                    self.assertNotEqual(subprocess.run(
                        ['git', '-C', str(clone), 'cat-file', '-e', base + '^{commit}'],
                        capture_output=True, timeout=10).returncode, 0)
                    output = root / ('output-' + str(index))
                    env = dict(os.environ, EVENT_KIND='push', BEFORE_SHA=before,
                               HEAD_SHA=event_head, GITHUB_OUTPUT=str(output))
                    run = subprocess.run(['python3', '-c', script], cwd=clone, env=env,
                                         capture_output=True, timeout=50, check=False)
                    self.assertEqual(b'POST_RELEASE_BASE_FETCH_REQUIRED' in run.stdout, fetch)
                    self.assertEqual(git(clone, 'rev-parse', 'HEAD'), head)
                    if expected is None:
                        self.assertNotEqual(run.returncode, 0)
                        self.assertFalse(output.exists())
                    else:
                        self.assertEqual(run.returncode, 0, run.stderr)
                        values = dict(line.split('=') for line in output.read_text().splitlines())
                        self.assertEqual(values['signed_release_changed'], str(expected).lower())
                        self.assertEqual(values['staging_request_changed'], 'false')
                        self.assertEqual(values['maintenance_only'], 'false')

    def test_qa_continuation_receipt_scope_behavior(self):
        workflow = (HERE.parent / '.github/workflows/verify-v1286-live.yml').read_text()
        step = workflow.split('      - name: Continue to stable QA evidence', 1)[1].split('      - name: Preserve stable QA evidence', 1)[0]
        script = textwrap.dedent(step.split('        run: |\n', 1)[1])
        stub = '''#!/bin/bash
set -eu
printf '%s\\n' "$@" > "$CALLS"
case "$MOCK_STATE" in
  ready) echo '{}' > "$RUNNER_TEMP/judun-staging-qa-ready.json" ;;
  empty) touch "$RUNNER_TEMP/judun-staging-qa-ready.json" ;;
  hold) ;;
  fail) exit 13 ;;
  fail_with_file) echo '{}' > "$RUNNER_TEMP/judun-staging-qa-ready.json"; exit 13 ;;
  *) exit 88 ;;
esac
'''
        scenarios = (
            ('true', 'ready', True, True),
            ('false', 'ready', True, True),
            ('false', 'hold', True, False),
            ('true', 'hold', False, False),
            ('true', 'empty', False, False),
            ('false', 'empty', False, False),
            ('true', 'fail', False, False),
            ('false', 'fail', False, False),
            ('true', 'fail_with_file', False, False),
            ('false', 'fail_with_file', False, False),
            ('invalid', 'ready', False, False),
        )
        for changed, state, success, ready in scenarios:
            with self.subTest(changed=changed, state=state), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                binary = root / 'python3'
                binary.write_text(stub)
                binary.chmod(0o700)
                calls, output = root / 'calls', root / 'output'
                env = dict(os.environ, PATH=str(root) + ':' + os.environ['PATH'],
                           STAGE_COMMIT=SHA, STAGING_REQUEST_CHANGED=changed,
                           MOCK_STATE=state, RUNNER_TEMP=str(root),
                           GITHUB_OUTPUT=str(output), CALLS=str(calls))
                result = subprocess.run(['bash', '-c', script], env=env,
                                        capture_output=True, timeout=5, check=False)
                self.assertEqual(result.returncode == 0, success, result.stderr)
                self.assertEqual(output.read_text() if output.exists() else '',
                                 'ready=true\n' if ready else '')
                if changed == 'invalid':
                    self.assertFalse(calls.exists())
                else:
                    expected = ['-I', '-B', 'p3/staging_qa_wait.py', SHA]
                    if changed == 'false':
                        expected.append('--resume')
                    self.assertEqual(calls.read_text().splitlines(), expected)

    def test_status_or_run_injection_fails(self):
        bad = [
            ('badid', '1', SHA, RESULTS),
            (RUN, '1;evil', SHA, RESULTS),
            (RUN, '1', 'a' * 39, RESULTS),
            (RUN, '1', SHA, dict(RESULTS, dual_site_minute_recheck='token-value')),
        ]
        for args in bad:
            with self.subTest(args=args[:3]), self.assertRaises(module.ReportError):
                module.build_failure(*args)

    def test_idempotent_retry_uses_bot_identity(self):
        marker, body = module.build_failure(RUN, '1', SHA, RESULTS)
        calls = []
        def request(method, endpoint, token, data=None):
            calls.append((method, endpoint))
            if endpoint == '/issues/22':
                return {'comments': 183}
            if method == 'GET':
                return [{'body': '<!-- ' + marker + ' -->',
                         'user': {'login': 'github-actions[bot]'}}]
            raise AssertionError('unexpected post')
        self.assertEqual(
            module.submit_failure(RUN, '1', SHA, RESULTS, 'not-a-secret-12345',
                                  request=request),
            'ALREADY_RECORDED')
        self.assertEqual(len(calls), 2)

    def test_spoofed_public_comment_does_not_suppress_receipt(self):
        marker, _ = module.build_failure(RUN, '1', SHA, RESULTS)
        posts = []
        def request(method, endpoint, token, data=None):
            if endpoint == '/issues/22':
                return {'comments': 182}
            if method == 'GET':
                return [{'body': marker, 'user': {'login': 'spoof-account'}}]
            posts.append(data)
            return {'id': 1}
        result = module.submit_failure(RUN, '1', SHA, RESULTS,
                                       'not-a-secret-12345', request=request)
        self.assertEqual(result, 'CREATED')
        self.assertEqual(len(posts), 1)
        self.assertIn('BLOCKED', posts[0]['body'])

    def test_missing_comment_count_fails_closed(self):
        def request(method, endpoint, token, data=None):
            return {'comments': 'not-integer'}
        with self.assertRaisesRegex(module.ReportError, 'COMMENT_COUNT_UNKNOWN'):
            module.submit_failure(RUN, '1', SHA, RESULTS,
                                  'not-a-secret-12345', request=request)

    def test_other_issue_endpoint_disallowed(self):
        with self.assertRaisesRegex(module.ReportError, 'OUT_OF_SCOPE_ENDPOINT'):
            module.api_call('POST', '/issues/32/comments', 'not-a-secret-12345',
                            {'body': 'example'})

    def test_canceled_is_failure_but_skipped_is_not(self):
        r = dict(RESULTS, dual_site_minute_recheck='cancelled')
        self.assertIn('cancelled', module.build_failure(RUN, '2', SHA, r)[1])


if __name__ == '__main__':
    unittest.main()
