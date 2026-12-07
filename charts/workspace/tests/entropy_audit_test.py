"""Unit and publish-integration tests for deterministic entropy audit (#953)."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

WORKSPACE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, WORKSPACE_DIR)

import build_publish as bp
import entropy_audit as ea
import publish_git as pg
import task_outcome as to
import worktrees as wt


def _git(cwd, *args):
    res = subprocess.run(
        ['git', *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)


class FakeGitHub:
    def __init__(self, base_sha):
        self.base_sha = base_sha
        self.created_prs = []

    def resolve(self, meta, selection=None):
        return {
            'base_repo': 'owner/repo',
            'base_branch': 'main',
            'base_sha': self.base_sha,
            'head_repo': 'owner/repo',
            'head_branch': meta['worktree']['branch'],
            'push_remote': 'origin',
            'push_url': 'https://example.invalid/owner/repo.git',
            'identity': 'owner',
        }

    def find(self, destination):
        return None


class EntropyAuditPureTest(unittest.TestCase):
    def test_deleted_test_file_is_severity_3_and_unsafe(self):
        diff = (
            'diff --git a/tests/auth_test.py b/tests/auth_test.py\n'
            'deleted file mode 100644\n'
            '--- a/tests/auth_test.py\n'
            '+++ /dev/null\n'
            '@@ -1,3 +0,0 @@\n'
            '-def test_login():\n'
            '-    assert True\n'
        )
        res = ea.audit_diff(diff)
        self.assertEqual(res['max_severity'], 3)
        self.assertEqual(res['scores']['test_weakening'], 3)
        self.assertTrue(res['test_weakening'])
        self.assertTrue(res['unsafe'])
        self.assertFalse(res['acknowledged'])
        self.assertTrue(any('Deleted test file' in f['summary'] for f in res['findings']))

    def test_added_skip_directives_flagged_across_languages(self):
        for path, added_line in (
            ('src/app.test.tsx', "+  it.skip('handles errors', () => {"),
            ('src/foo.spec.ts', "+  xit('old case', () => {});"),
            ('tests/test_api.py', '+@pytest.mark.skip(reason="flaky")'),
            ('pkg/server_test.go', '+    t.Skip("later")'),
            ('src/AuthTest.java', '+    @Disabled'),
        ):
            diff = (
                f'diff --git a/{path} b/{path}\n'
                f'--- a/{path}\n'
                f'+++ b/{path}\n'
                '@@ -1,2 +1,3 @@\n'
                ' existing\n'
                f'{added_line}\n'
            )
            res = ea.audit_diff(diff)
            self.assertTrue(res['test_weakening'], f'expected skip flagged for {path}')
            self.assertEqual(res['scores']['test_weakening'], 3, path)

    def test_net_assertion_decrease_flagged_but_increase_is_clean(self):
        weak_diff = (
            'diff --git a/tests/math_test.py b/tests/math_test.py\n'
            '--- a/tests/math_test.py\n'
            '+++ b/tests/math_test.py\n'
            '@@ -1,4 +1,2 @@\n'
            ' def test_add():\n'
            '-    assert add(1, 2) == 3\n'
            '-    assert add(0, 0) == 0\n'
            '+    assert add(1, 2) == 3\n'
        )
        weak = ea.audit_diff(weak_diff)
        self.assertTrue(weak['test_weakening'])
        self.assertTrue(any('Net assertions decreased' in f['summary'] for f in weak['findings']))

        strong_diff = (
            'diff --git a/tests/math_test.py b/tests/math_test.py\n'
            '--- a/tests/math_test.py\n'
            '+++ b/tests/math_test.py\n'
            '@@ -1,2 +1,4 @@\n'
            ' def test_add():\n'
            '     assert add(1, 2) == 3\n'
            '+    assert add(2, 3) == 5\n'
        )
        strong = ea.audit_diff(strong_diff)
        self.assertFalse(strong['test_weakening'])
        self.assertEqual(strong['scores']['test_weakening'], 0)

    def test_file_residue_flags_stray_files_and_ignores_docs_images_and_env_example(self):
        res = ea.audit_diff(
            '',
            files=[
                {'path': 'debug.log', 'status': '?', 'binary': False},
                {'path': 'scratch_notes.py', 'status': '?', 'binary': False},
                {'path': '.env.local', 'status': '?', 'binary': False},
                {'path': 'shot.png', 'status': '?', 'binary': True},
                {'path': 'docs/shot.png', 'status': '?', 'binary': True},
                {'path': '.env.example', 'status': '?', 'binary': False},
            ],
            untracked=['debug.log', 'scratch_notes.py', '.env.local', 'shot.png', 'docs/shot.png', '.env.example'],
        )
        flagged = {f['path'] for f in res['findings'] if f['category'] == 'file_residue'}
        self.assertEqual(flagged, {'debug.log', 'scratch_notes.py', '.env.local', 'shot.png'})
        for f in res['findings']:
            if f['category'] == 'file_residue':
                self.assertEqual(f['severity'], 2)
                self.assertTrue(f['excludable'])

    def test_dependency_churn_lists_added_removed_and_bumped_packages(self):
        diff = (
            'diff --git a/package.json b/package.json\n'
            '--- a/package.json\n'
            '+++ b/package.json\n'
            '@@ -1,6 +1,6 @@\n'
            '   "dependencies": {\n'
            '-    "lodash": "4.17.20",\n'
            '-    "vite": "6.4.3",\n'
            '+    "vite": "6.4.5",\n'
            '+    "zod": "3.24.0"\n'
            '   }\n'
            'diff --git a/yarn.lock b/yarn.lock\n'
            '--- a/yarn.lock\n'
            '+++ b/yarn.lock\n'
            '@@ -1,4 +1,4 @@\n'
            '-"lodash@4.17.20":\n'
            '+"zod@3.24.0":\n'
        )
        res = ea.audit_diff(diff)
        dep_findings = {f['path']: f for f in res['findings'] if f['category'] == 'dependency_churn'}
        self.assertIn('package.json', dep_findings)
        self.assertIn('yarn.lock', dep_findings)
        pkg_delta = dep_findings['package.json']['packages']
        self.assertEqual(pkg_delta['added'], ['zod'])
        self.assertEqual(pkg_delta['removed'], ['lodash'])
        self.assertEqual(pkg_delta['bumped'], ['vite (6.4.3 -> 6.4.5)'])
        self.assertEqual(dep_findings['yarn.lock']['packages']['added'], ['zod'])
        self.assertEqual(dep_findings['yarn.lock']['packages']['removed'], ['lodash'])
        self.assertEqual(res['scores']['dependency_churn'], 2)

    def test_workflow_docs_drift_and_code_residue(self):
        diff = (
            'diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n'
            '--- a/.github/workflows/ci.yml\n'
            '+++ b/.github/workflows/ci.yml\n'
            '@@ -1,2 +1,3 @@\n'
            ' jobs:\n'
            '+  lint: {}\n'
            'diff --git a/pkg/service.ts b/pkg/service.ts\n'
            '--- a/pkg/service.ts\n'
            '+++ b/pkg/service.ts\n'
            '@@ -1,2 +1,4 @@\n'
            ' export function run() {\n'
            '+  console.log("debug");\n'
            '+  // TODO(agent) remove\n'
            ' }\n'
            'diff --git a/pkg/old_helper.ts b/pkg/old_helper.ts\n'
            'deleted file mode 100644\n'
            '--- a/pkg/old_helper.ts\n'
            '+++ /dev/null\n'
            '@@ -1 +0,0 @@\n'
            '-export const x = 1;\n'
        )
        res = ea.audit_diff(
            diff,
            existing_paths=['pkg/README.md'],
            docs_contents={'docs/arch.md': 'See pkg/old_helper.ts for details.'},
            ripwire_delta=['complexity +3 in pkg/service.ts'],
        )
        self.assertEqual(res['scores']['workflow'], 2)
        self.assertEqual(res['scores']['docs_drift'], 1)
        self.assertEqual(res['scores']['code_residue'], 1)
        cats = {f['category'] for f in res['findings']}
        self.assertTrue({'workflow', 'docs_drift', 'code_residue'} <= cats)
        self.assertTrue(any('pkg/old_helper.ts' in f['summary'] for f in res['findings']))
        self.assertTrue(any('ripwire' in f['summary'] for f in res['findings']))

    def test_repo_overrides_allow_and_deny(self):
        res = ea.audit_diff(
            '',
            files=[
                {'path': 'debug.log', 'status': '?', 'binary': False},
                {'path': 'custom.dump', 'status': '?', 'binary': False},
            ],
            untracked=['debug.log', 'custom.dump'],
            overrides={'allow': ['debug.log'], 'deny': ['*.dump']},
        )
        flagged = [f['path'] for f in res['findings'] if f['category'] == 'file_residue']
        self.assertEqual(flagged, ['custom.dump'])

    def test_outcome_marks_unacknowledged_test_weakening_unsafe(self):
        audit = ea.audit_diff(
            'diff --git a/tests/a_test.py b/tests/a_test.py\n'
            'deleted file mode 100644\n'
            '--- a/tests/a_test.py\n'
            '+++ /dev/null\n'
            '@@ -1 +0,0 @@\n'
            '-assert True\n'
        )
        meta = {'status': 'completed', 'entropy_audit': audit}
        out = to.evaluate_outcome(meta)
        self.assertEqual(out['label'], 'unsafe_invalid')
        self.assertEqual(out['failure_class'], 'entropy')

        meta['entropy_audit'] = {**audit, 'acknowledged': True}
        out2 = to.evaluate_outcome(meta)
        self.assertNotEqual(out2['label'], 'unsafe_invalid')


class EntropyPublishIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='kc-entropy-pub-')
        self.repo = os.path.join(self.tmp.name, 'repo')
        os.makedirs(self.repo)
        _git(self.repo, 'init', '-b', 'main')
        _git(self.repo, 'config', 'user.email', 'dev@example.com')
        _git(self.repo, 'config', 'user.name', 'Dev')
        _write(os.path.join(self.repo, 'app.py'), 'def run():\n    return 1\n')
        _write(os.path.join(self.repo, 'tests', 'app_test.py'), 'def test_run():\n    assert True\n')
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-m', 'init')
        self.base_sha = _git(self.repo, 'rev-parse', 'HEAD')

        self.wt_root = os.path.join(self.tmp.name, 'worktrees')
        self.tasks_dir = os.path.join(self.tmp.name, 'tasks')
        self.pub_dir = os.path.join(self.tmp.name, 'publishing')
        os.makedirs(self.tasks_dir, exist_ok=True)
        os.makedirs(self.pub_dir, exist_ok=True)

        self.wt_path = os.path.join(self.wt_root, 'repo', 't-ent')
        os.makedirs(os.path.dirname(self.wt_path), exist_ok=True)
        _git(self.repo, 'worktree', 'add', '-b', 'kc/t-ent', self.wt_path, self.base_sha)
        wt._write_json(
            os.path.join(self.wt_path, wt.MANIFEST),
            {
                'version': wt.MANIFEST_VERSION,
                'task_id': 't-ent',
                'slug': 't-ent',
                'branch': 'kc/t-ent',
                'repo_root': self.repo,
                'base_ref': 'main',
                'base_sha': self.base_sha,
                'created_at': time.time(),
            },
        )
        self.meta = {
            'task_id': 't-ent',
            'status': 'completed',
            'prompt': 'Fix app behavior',
            'workdir': self.wt_path,
            'worktree': {
                'path': self.wt_path,
                'slug': 't-ent',
                'branch': 'kc/t-ent',
                'repo_root': self.repo,
                'base_ref': 'main',
                'base_sha': self.base_sha,
            },
        }
        _write(os.path.join(self.tasks_dir, 't-ent', 'task.json'), json.dumps(self.meta))

        self.publisher = bp.Publisher(
            self.pub_dir,
            lambda tid: self.meta if tid == 't-ent' else None,
            lambda m: None,
            wt_root=self.wt_root,
            github=FakeGitHub(self.base_sha),
            summary=lambda p, prompt: {
                'title': 'Fix app',
                'body': '## Changes\n\nUpdated app.',
                'summary_status': 'ready',
                'summary_error': None,
            },
            background=False,
            tasks_dir=self.tasks_dir,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_stray_debug_log_flagged_and_dropped_from_snapshot(self):
        _write(os.path.join(self.wt_path, 'app.py'), 'def run():\n    return 2\n')
        _write(os.path.join(self.wt_path, 'debug.log'), 'trace line 1\n')

        st = self.publisher.prepare('t-ent')
        prep = st['preparation']
        self.assertIsNotNone(prep)
        paths = [f['path'] for f in prep['files']]
        self.assertIn('debug.log', paths)
        audit = prep['entropy_audit']
        self.assertEqual(audit['scores']['file_residue'], 2)
        self.assertTrue(any(f['path'] == 'debug.log' and f['excludable'] for f in audit['findings']))
        self.assertIn('## Change audit', prep['body'])

        # Drop debug.log with one call -> snapshot no longer stages debug.log!
        st2 = self.publisher.exclude('t-ent', {'path': 'debug.log'})
        prep2 = st2['preparation']
        paths2 = [f['path'] for f in prep2['files']]
        self.assertNotIn('debug.log', paths2)
        self.assertIn('app.py', paths2)
        self.assertEqual(prep2['excluded_files'], ['debug.log'])
        self.assertEqual(prep2['entropy_audit']['scores']['file_residue'], 0)

    def test_test_weakening_blocks_publish_until_acknowledged(self):
        os.unlink(os.path.join(self.wt_path, 'tests', 'app_test.py'))
        _write(os.path.join(self.wt_path, 'app.py'), 'def run():\n    return 3\n')

        st = self.publisher.prepare('t-ent')
        prep = st['preparation']
        self.assertTrue(prep['entropy_audit']['test_weakening'])
        self.assertIn('## Change audit', prep['body'])

        # Stored on task.json -> outcome is unsafe_invalid before acknowledgement.
        with open(os.path.join(self.tasks_dir, 't-ent', 'task.json'), encoding='utf-8') as f:
            saved_meta = json.load(f)
        self.assertEqual(to.evaluate_outcome(saved_meta)['label'], 'unsafe_invalid')

        # Submit without acknowledgement fails with 409 entropy_ack_required.
        with self.assertRaises(pg.PublishError) as ctx:
            self.publisher.submit('t-ent', {
                'preparation_id': prep['id'],
                'fingerprint': prep['fingerprint'],
                'draft_revision': prep['draft_revision'],
                'idempotency_key': 'req-1',
            })
        self.assertEqual(ctx.exception.code, 'entropy_ack_required')
        self.assertEqual(ctx.exception.status, 409)

        # Submit WITH acknowledgement succeeds and records acknowledged=True on task.json.
        st_ok = self.publisher.submit('t-ent', {
            'preparation_id': prep['id'],
            'fingerprint': prep['fingerprint'],
            'draft_revision': prep['draft_revision'],
            'idempotency_key': 'req-2',
            'acknowledge_entropy': True,
        })
        self.assertIsNotNone(st_ok['operation'])
        with open(os.path.join(self.tasks_dir, 't-ent', 'task.json'), encoding='utf-8') as f:
            saved_after = json.load(f)
        self.assertTrue(saved_after['entropy_audit']['acknowledged'])
        self.assertNotEqual(to.evaluate_outcome(saved_after)['label'], 'unsafe_invalid')


if __name__ == '__main__':
    unittest.main()
