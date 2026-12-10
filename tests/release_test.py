# -*- coding: utf-8 -*-
"""Exercise the reusable release workflow against local Git repositories."""

import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / '.github/workflows/release.yml'


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.remote = root / 'remote.git'
        self.work = root / 'work'
        subprocess.run(
            ['git', 'init', '--bare', str(self.remote)], check=True, capture_output=True
        )
        subprocess.run(
            ['git', 'init', '-b', 'main', str(self.work)],
            check=True,
            capture_output=True,
        )
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.com')
        self.git('config', 'commit.gpgsign', 'false')
        self.git('remote', 'add', 'origin', str(self.remote))
        (self.work / 'version').write_text('1.2.2\n')
        self.git('add', 'version')
        self.git('commit', '-m', 'initial')
        self.git('branch', 'develop')
        self.git('push', 'origin', 'main', 'develop')
        self.git('switch', '-c', 'release/1.2.3', 'develop')
        (self.work / 'version').write_text('1.2.3\n')
        self.git('commit', '-am', 'prepare release')
        self.git('push', 'origin', 'release/1.2.3')
        self.release_sha = self.git('rev-parse', 'HEAD')

    def git(self, *args, check=True):
        return subprocess.run(
            ['git', *args], cwd=self.work, text=True, capture_output=True, check=check
        ).stdout.strip()

    def run_step(self, name, env, next_name=None):
        contents = WORKFLOW.read_text()
        step = contents.split(f'      - name: {name}\n', 1)[1]
        step = step.split('\n  validate-branch:\n', 1)[0]
        step = step.split('\n  finish:\n', 1)[0]
        if next_name:
            step = step.split(f'      - name: {next_name}\n', 1)[0]
        script = textwrap.dedent(step.split('        run: |\n', 1)[1])
        return subprocess.run(
            ['bash', '-c', script],
            cwd=self.work,
            env=os.environ
            | {'ALLOW_UNCHANGED': 'false', 'VALIDATION_WORKFLOW': ''}
            | env,
            text=True,
            capture_output=True,
        )

    def finish(
        self,
        version='1.2.3',
        source_branch='develop',
        tag_prefix='',
        base_sha=None,
        validation_workflow='',
    ):
        env = {
            'VERSION': version,
            'SOURCE_BRANCH': source_branch,
            'TAG_PREFIX': tag_prefix,
            'RELEASE_TOKEN': 'test-token',
            'EXPECTED_COMMIT': self.release_sha,
            'BASE_SHA': base_sha or self.git('rev-parse', 'origin/main'),
            'MAIN_SHA': self.git('rev-parse', 'origin/main'),
            'VALIDATION_WORKFLOW': validation_workflow,
            'RUNNER_TEMP': self.temp.name,
            'GITHUB_STEP_SUMMARY': str(Path(self.temp.name) / 'summary'),
        }
        return self.run_step('Finish release', env)

    def prepare_patch(self):
        self.git('switch', 'develop')
        (self.work / 'version').write_text('1.2.3\n')
        patch = self.git('diff', '--binary')
        (Path(self.temp.name) / 'release.patch').write_text(patch + '\n')
        self.git('restore', 'version')
        self.git('branch', '-D', 'release/1.2.3')

    def create_commit(self, allowed_paths, allow_unchanged='false', version='1.2.3'):
        return self.run_step(
            'Validate and commit version changes without credentials',
            {
                'VERSION': version,
                'ALLOWED_PATHS': allowed_paths,
                'ALLOW_UNCHANGED': allow_unchanged,
                'BASE_SHA': self.git('rev-parse', 'HEAD'),
                'RUNNER_TEMP': self.temp.name,
                'GITHUB_OUTPUT': str(Path(self.temp.name) / 'output'),
            },
            'Push new release branch',
        )

    def test_create_commit_allows_explicitly_prepared_version(self):
        self.git('switch', 'develop')
        self.git('branch', '-D', 'release/1.2.3')
        (Path(self.temp.name) / 'release.patch').write_text('')
        result = self.create_commit('version', 'true', '1.2.2')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git('show', 'HEAD:version'), '1.2.2')
        self.assertEqual(self.git('diff', '--name-only', 'HEAD^', 'HEAD'), '')

    def test_candidate_ci_requires_matching_successful_run(self):
        root = Path(self.temp.name)
        gh = root / 'gh'
        gh.write_text(
            '#!/usr/bin/env bash\n'
            'case "$*" in\n'
            '  *"/workflows/"*) printf "%s\\n" "$MOCK_RUNS";;\n'
            '  *"/jobs"*) printf "%s\\n" "$MOCK_JOBS";;\n'
            '  *"/actions/runs/"*) printf "%s\\n" "$MOCK_RESULT";;\n'
            'esac\n'
        )
        gh.chmod(0o755)
        sleeper = root / 'sleep'
        sleeper.write_text('#!/usr/bin/env bash\nexit 0\n')
        sleeper.chmod(0o755)
        env = {
            'PATH': f'{root}:{os.environ["PATH"]}',
            'VERSION': '1.2.3',
            'WORKFLOW': 'ci.yml',
            'GH_REPO': 'owner/repo',
            'EXPECTED_COMMIT': 'abc123',
            'MOCK_RUNS': '{"workflow_runs":[{"id":3,"head_sha":"abc123"}]}',
            'MOCK_RESULT': '{"head_sha":"abc123","status":"completed","conclusion":"success"}',
            'MOCK_JOBS': '[{"jobs":[{"conclusion":"success"}]}]',
        }
        cases = (
            ({}, True),
            (
                {
                    'MOCK_RESULT': '{"head_sha":"wrong","status":"completed","conclusion":"success"}'
                },
                False,
            ),
            (
                {
                    'MOCK_RESULT': '{"head_sha":"abc123","status":"completed","conclusion":"failure"}'
                },
                False,
            ),
            ({'MOCK_JOBS': '[{"jobs":[{"conclusion":"skipped"}]}]'}, False),
            ({'MOCK_RUNS': '{"workflow_runs":[{"id":3,"head_sha":"wrong"}]}'}, False),
        )
        for overrides, valid in cases:
            with self.subTest(overrides=overrides):
                result = self.run_step('Wait for candidate CI', env | overrides)
                self.assertEqual(result.returncode == 0, valid, result.stderr)

    def test_candidate_ci_rejects_different_merged_tree(self):
        self.git('switch', 'main')
        (self.work / 'main-only').write_text('unvalidated\n')
        self.git('add', 'main-only')
        self.git('commit', '-m', 'change main')
        self.git('push', 'origin', 'main')
        before = self.git('ls-remote', 'origin')
        result = self.finish(
            base_sha=self.git('rev-parse', 'origin/develop'),
            validation_workflow='ci.yml',
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Merged tree differs', result.stderr)
        self.assertEqual(self.git('ls-remote', 'origin'), before)

    def test_create_commit_rejects_empty_patch_without_opt_in(self):
        self.git('switch', 'develop')
        self.git('branch', '-D', 'release/1.2.3')
        (Path(self.temp.name) / 'release.patch').write_text('')
        result = self.create_commit('version')
        self.assertNotEqual(result.returncode, 0)

    def test_create_commit_accepts_only_allowed_file(self):
        self.prepare_patch()
        result = self.create_commit('version')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git('show', 'HEAD:version'), '1.2.3')
        self.assertEqual(self.git('rev-parse', '--abbrev-ref', 'HEAD'), 'release/1.2.3')

    def test_create_commit_rejects_unlisted_file(self):
        self.prepare_patch()
        before = self.git('ls-remote', 'origin')
        result = self.create_commit('Cargo.toml')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Disallowed release change', result.stderr)
        self.assertEqual(self.git('ls-remote', 'origin'), before)

    def test_create_commit_allows_listed_file_deletion(self):
        self.git('switch', 'develop')
        (self.work / 'version').unlink()
        patch = self.git('diff', '--binary')
        (Path(self.temp.name) / 'release.patch').write_text(patch + '\n')
        self.git('restore', 'version')
        self.git('branch', '-D', 'release/1.2.3')
        result = self.create_commit('version')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.work / 'version').exists())

    def test_create_commit_rejects_symlink(self):
        self.git('switch', 'develop')
        (self.work / 'link').symlink_to('version')
        self.git('add', 'link')
        patch = self.git('diff', '--cached', '--binary')
        (Path(self.temp.name) / 'release.patch').write_text(patch + '\n')
        self.git('restore', '--staged', 'link')
        (self.work / 'link').unlink()
        self.git('branch', '-D', 'release/1.2.3')
        before = self.git('ls-remote', 'origin')
        result = self.create_commit('link')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('must be a regular file', result.stderr)
        self.assertEqual(self.git('ls-remote', 'origin'), before)

    def test_prepares_pushes_and_finishes_release(self):
        self.git('push', 'origin', '--delete', 'release/1.2.3')
        self.git('switch', 'develop')
        self.git('branch', '-D', 'release/1.2.3')
        scripts = self.work / '.github/scripts/release'
        scripts.mkdir(parents=True)
        (scripts / 'prepare.sh').write_text(
            'set -eu\n[ "$(cat version)" = "$OLD_VERSION" ]\n'
            'printf "%s\\n" "$NEW_VERSION" > version\n'
        )
        (scripts / 'verify.sh').write_text(
            'set -eu\n[ "$(cat version)" = "$NEW_VERSION" ]\n'
        )
        self.git('add', '.github')
        self.git('commit', '-m', 'add release adapters')
        self.git('push', 'origin', 'develop')
        base = self.git('rev-parse', 'HEAD')
        result = self.run_step(
            'Prepare and verify version changes',
            {
                'OLD_VERSION': '1.2.2',
                'NEW_VERSION': '1.2.3',
                'RELEASE_PACKAGE': '',
                'BASE_SHA': base,
                'RUNNER_TEMP': self.temp.name,
            },
            'Upload version changes',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git('restore', '--staged', 'version')
        self.git('restore', 'version')
        result = self.create_commit('version')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.release_sha = self.git('rev-parse', 'HEAD')
        result = self.run_step(
            'Push new release branch',
            {
                'VERSION': '1.2.3',
                'RELEASE_TOKEN': 'test-token',
                'RUNNER_TEMP': self.temp.name,
            },
            None,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.finish(base_sha=base)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git('fetch', 'origin', '--prune', '--tags')
        self.assertEqual(self.git('show', 'origin/main:version'), '1.2.3')
        self.assertEqual(self.git('show', 'origin/develop:version'), '1.2.3')
        self.assertEqual(
            self.git('rev-parse', '1.2.3^{}'), self.git('rev-parse', 'origin/main')
        )
        self.assertEqual(
            self.git('ls-remote', '--heads', 'origin', 'release/1.2.3'), ''
        )

    def test_finishes_an_already_prepared_release(self):
        self.git('push', 'origin', '--delete', 'release/1.2.3')
        self.git('switch', 'develop')
        self.git('branch', '-D', 'release/1.2.3')
        scripts = self.work / '.github/scripts/release'
        scripts.mkdir(parents=True)
        (scripts / 'prepare.sh').write_text('set -eu\n')
        (scripts / 'verify.sh').write_text(
            'set -eu\n[ "$(cat version)" = "$NEW_VERSION" ]\n'
        )
        self.git('add', '.github')
        self.git('commit', '-m', 'add release adapters')
        self.git('push', 'origin', 'develop')
        base = self.git('rev-parse', 'HEAD')
        result = self.run_step(
            'Prepare and verify version changes',
            {
                'OLD_VERSION': '1.2.2',
                'NEW_VERSION': '1.2.2',
                'RELEASE_PACKAGE': '',
                'BASE_SHA': base,
                'RUNNER_TEMP': self.temp.name,
                'ALLOW_UNCHANGED': 'true',
            },
            'Upload version changes',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.create_commit('version', 'true', '1.2.2')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.release_sha = self.git('rev-parse', 'HEAD')
        result = self.run_step(
            'Push new release branch',
            {
                'VERSION': '1.2.2',
                'RELEASE_TOKEN': 'test-token',
                'RUNNER_TEMP': self.temp.name,
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.finish(version='1.2.2', base_sha=base)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git('fetch', 'origin', '--prune', '--tags')
        self.assertEqual(self.git('show', 'origin/main:version'), '1.2.2')
        self.assertEqual(self.git('show', 'origin/develop:version'), '1.2.2')
        self.assertEqual(
            self.git('rev-parse', '1.2.2^{}'), self.git('rev-parse', 'origin/main')
        )

    def test_release_input_validation(self):
        for old, new, branch, package, prefix, unchanged, valid in (
            ('1.2.2', '1.2.3', 'develop', '', '', 'false', True),
            ('1.2.2', '1.2.3', 'main', 'base', 'base/v', 'false', True),
            ('1.2.2', '1.2.2', 'develop', '', '', 'false', False),
            ('1.2.2', '1.2.2', 'develop', '', '', 'true', True),
            ('1.2.2', '1.2.3', 'develop', '', '', 'true', False),
            ('1.2.2', '1.2.3;id', 'develop', '', '', 'false', False),
            ('1.2.2', '1.2.3', 'other', '', '', 'false', False),
            ('1.2.2', '1.2.3', 'develop', 'base', 'other/v', 'false', False),
        ):
            with self.subTest(
                old=old, new=new, branch=branch, package=package, prefix=prefix
            ):
                result = self.run_step(
                    'Validate release inputs',
                    {
                        'OLD_VERSION': old,
                        'NEW_VERSION': new,
                        'SOURCE_BRANCH': branch,
                        'RELEASE_PACKAGE': package,
                        'TAG_PREFIX': prefix,
                        'ALLOW_UNCHANGED': unchanged,
                    },
                    'Check out source branch without credentials',
                )
                self.assertEqual(result.returncode == 0, valid, result.stderr)

    def test_finishes_release_atomically(self):
        result = self.finish()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git('fetch', 'origin', '--prune', '--tags')
        main = self.git('rev-parse', 'origin/main')
        self.assertEqual(self.git('rev-parse', '1.2.3^{}'), main)
        self.assertEqual(self.git('cat-file', '-t', '1.2.3'), 'tag')
        self.assertEqual(self.git('show', 'origin/main:version'), '1.2.3')
        self.assertEqual(self.git('show', 'origin/develop:version'), '1.2.3')
        self.assertEqual(self.git('rev-parse', 'origin/main^2'), self.release_sha)
        self.assertEqual(self.git('rev-parse', 'origin/develop^2'), self.release_sha)
        self.assertEqual(
            self.git('ls-remote', '--heads', 'origin', 'release/1.2.3'), ''
        )

    def test_main_only_release_with_package_tag(self):
        self.git('push', 'origin', '--delete', 'develop')
        result = self.finish(source_branch='main', tag_prefix='cosmian_crypto_base/v')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git('fetch', 'origin', '--tags')
        self.assertEqual(
            self.git('rev-parse', 'cosmian_crypto_base/v1.2.3^{}'),
            self.git('rev-parse', 'origin/main'),
        )

    def test_existing_tag_preserves_all_remote_refs(self):
        self.git('tag', '1.2.3')
        self.git('push', 'origin', 'refs/tags/1.2.3')
        before = self.git('ls-remote', 'origin')
        result = self.finish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('already exists', result.stderr)
        self.assertEqual(self.git('ls-remote', 'origin'), before)

    def test_missing_release_or_invalid_version_preserves_remote_refs(self):
        before = self.git('ls-remote', 'origin')
        for version in ('1.2.4', '1.2.3;echo injected'):
            with self.subTest(version=version):
                result = self.finish(version)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.git('ls-remote', 'origin'), before)

    def test_invalid_branch_or_tag_prefix_preserves_remote_refs(self):
        before = self.git('ls-remote', 'origin')
        for branch, prefix in [('feature', ''), ('main', '../v'), ('main', 'a;id/v')]:
            with self.subTest(branch=branch, prefix=prefix):
                result = self.finish(source_branch=branch, tag_prefix=prefix)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.git('ls-remote', 'origin'), before)

    def test_conflicting_develop_preserves_all_remote_refs(self):
        self.git('switch', 'develop')
        (self.work / 'version').write_text('conflicting change\n')
        self.git('commit', '-am', 'conflict')
        self.git('push', 'origin', 'develop')
        before = self.git('ls-remote', 'origin')
        result = self.finish(base_sha=self.git('rev-parse', 'origin/develop'))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('CONFLICT', result.stdout)
        self.assertEqual(self.git('ls-remote', 'origin'), before)

    def test_changed_source_preserves_all_remote_refs(self):
        self.git('switch', 'develop')
        (self.work / 'new_file').write_text('new content\n')
        self.git('add', 'new_file')
        self.git('commit', '-m', 'advance develop')
        self.git('push', 'origin', 'develop')
        before = self.git('ls-remote', 'origin')
        result = self.finish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('changed since preparation', result.stderr)
        self.assertEqual(self.git('ls-remote', 'origin'), before)

    def test_rejected_develop_update_preserves_all_remote_refs(self):
        hook = self.remote / 'hooks/update'
        hook.write_text('#!/bin/sh\n[ "$1" != "refs/heads/develop" ]\n')
        hook.chmod(0o755)
        before = self.git('ls-remote', 'origin')
        result = self.finish()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git('ls-remote', 'origin'), before)

    def test_deletion_hook_rejects_moved_release_branch(self):
        result = self.finish()
        self.assertEqual(result.returncode, 0, result.stderr)
        hook = Path(self.temp.name) / 'release-hooks/pre-push'
        env = os.environ | {
            'EXPECTED_RELEASE_REF': 'refs/heads/release/1.2.3',
            'EXPECTED_RELEASE_SHA': self.release_sha,
        }
        result = subprocess.run(
            [str(hook), 'origin', str(self.remote)],
            input=f'(delete) {"0" * 40} refs/heads/release/1.2.3 {"f" * 40}\n',
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('changed during finalization', result.stderr)


if __name__ == '__main__':
    unittest.main()
