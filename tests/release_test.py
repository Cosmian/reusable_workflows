# -*- coding: utf-8 -*-
"""Exercise the reusable release workflow against local Git repositories."""

import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / '.github/workflows'
WORKFLOW = WORKFLOWS / 'release.yml'
STEP_FILES = ('release.yml', 'release-prepare.yml', 'release-finish.yml')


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

    def run_step(self, name, env, cwd=None):
        contents = next(
            text
            for text in ((WORKFLOWS / file).read_text() for file in STEP_FILES)
            if f'      - name: {name}\n' in text
        )
        step = contents.split(f'      - name: {name}\n', 1)[1]
        step = re.split(
            r'\n      - (?:name|uses):|\n      #|\n  [a-z][a-z-]*:\n', step
        )[0]
        script = textwrap.dedent(step.split('        run: |\n', 1)[1])
        return subprocess.run(
            ['bash', '-c', script],
            cwd=cwd or self.work,
            env=os.environ
            | {
                'ALLOW_UNCHANGED': 'false',
                'VALIDATION_WORKFLOW': '',
                'RUNNER_TEMP': self.temp.name,
                'GITHUB_OUTPUT': str(Path(self.temp.name) / 'output'),
                'GITHUB_STEP_SUMMARY': str(Path(self.temp.name) / 'summary'),
            }
            | env,
            text=True,
            capture_output=True,
        )

    def finish(
        self,
        version='1.2.3',
        source_branch='develop',
        tag_prefix='',
        resume='false',
        expected=None,
        ignored='',
        generated='',
    ):
        """Run the finalization steps in order and return the first failure, else the last result."""
        env = {
            'VERSION': version,
            'SOURCE_BRANCH': source_branch,
            'TAG_PREFIX': tag_prefix,
            'RELEASE_TOKEN': 'test-token',
            'EXPECTED_COMMIT': expected
            or self.git('rev-parse', f'origin/release/{version}'),
            'RESUME': resume,
            'IGNORED_MAIN_COMMITS': ignored,
            'GENERATED_PATHS': generated,
        }
        steps = [
            'Prepare git authentication',
            'Verify the release state',
            'Merge the release into main',
            'Tag the release',
            'Merge the release into develop',
            'Delete the finished release branch',
            'Summary',
        ]
        if source_branch != 'develop':
            steps.remove('Merge the release into develop')
        self.outputs = []
        for step in steps:
            result = self.run_step(step, env)
            self.outputs.append(result.stdout)
            if result.returncode != 0:
                return result
        return result

    def plan(self, version='1.2.3', tag_prefix=''):
        self.git('fetch', 'origin', '--tags', '--prune')
        out = Path(self.temp.name) / 'output'
        out.write_text('')
        result = self.run_step(
            'Detect a release to resume', {'VERSION': version, 'TAG_PREFIX': tag_prefix}
        )
        values = dict(
            line.split('=', 1) for line in out.read_text().splitlines() if '=' in line
        )
        return result, values

    def drop_release(self):
        self.git('switch', 'develop')
        self.git('branch', '-D', 'release/1.2.3')
        self.git('push', 'origin', '--delete', 'release/1.2.3')

    def write_patch(self, content='1.2.3\n'):
        self.git('switch', 'develop')
        (self.work / 'version').write_text(content)
        patch = self.git('diff', '--binary')
        (Path(self.temp.name) / 'release.patch').write_text(patch + '\n')
        self.git('restore', 'version')

    def create_commit(self, allowed_paths, allow_unchanged='false', version='1.2.3'):
        out = Path(self.temp.name) / 'output'
        out.write_text('')
        result = self.run_step(
            'Validate and commit version changes without credentials',
            {
                'VERSION': version,
                'ALLOWED_PATHS': allowed_paths,
                'ALLOW_UNCHANGED': allow_unchanged,
                'BASE_SHA': self.git('rev-parse', 'HEAD'),
            },
        )
        self.commit_outputs = dict(
            line.split('=', 1) for line in out.read_text().splitlines() if '=' in line
        )
        return result

    def push_release(self, old_sha, version='1.2.3'):
        return self.run_step(
            'Push release branch',
            {'VERSION': version, 'RELEASE_TOKEN': 'test-token', 'OLD_SHA': old_sha},
        )

    def remote_refs(self):
        return self.git('ls-remote', 'origin')

    def use_existing_release(self):
        """Mimic a fresh CI checkout: no local release branch, remote one present."""
        self.git('switch', 'develop')
        self.git('branch', '-D', 'release/1.2.3')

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

    # --- finalization ---------------------------------------------------

    def test_finishes_release_with_the_tree_of_the_release(self):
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
            self.git('rev-parse', 'origin/main^{tree}'),
            self.git('rev-parse', f'{self.release_sha}^{{tree}}'),
        )
        self.assertEqual(
            self.git('ls-remote', '--heads', 'origin', 'release/1.2.3'), ''
        )

    def test_main_takes_release_tree_even_when_main_has_other_files(self):
        self.git('switch', 'main')
        (self.work / 'previous-release-only').write_text('x\n')
        self.git('add', 'previous-release-only')
        self.git('commit', '-m', 'build: add SBOM reports for 1.2.2')
        self.git('push', 'origin', 'main')
        # The extra non-merge commit is refused: it would be dropped from main.
        before = self.remote_refs()
        result = self.finish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('main has commits absent from release/1.2.3', result.stderr)
        self.assertEqual(self.remote_refs(), before)

    def test_two_consecutive_releases(self):
        self.assertEqual(self.finish().returncode, 0)
        self.git('fetch', 'origin', '--prune')
        self.git('switch', '-c', 'release/1.2.4', 'origin/develop')
        (self.work / 'version').write_text('1.2.4\n')
        self.git('commit', '-am', 'prepare release')
        self.git('push', 'origin', 'release/1.2.4')
        result = self.finish(version='1.2.4')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git('fetch', 'origin', '--tags')
        self.assertEqual(self.git('show', 'origin/main:version'), '1.2.4')
        self.assertEqual(
            self.git('rev-parse', '1.2.4^{}'), self.git('rev-parse', 'origin/main')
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

    def test_restart_after_failed_develop_update_finishes_the_rest(self):
        hook = self.remote / 'hooks/update'
        hook.write_text('#!/bin/sh\n[ "$1" != "refs/heads/develop" ]\n')
        hook.chmod(0o755)
        result = self.finish()
        self.assertNotEqual(result.returncode, 0)
        self.git('fetch', 'origin', '--tags')
        main = self.git('rev-parse', 'origin/main')
        self.assertEqual(self.git('rev-parse', '1.2.3^{}'), main)
        self.assertEqual(self.git('show', 'origin/develop:version'), '1.2.2')
        self.assertNotEqual(
            self.git('ls-remote', '--heads', 'origin', 'release/1.2.3'), ''
        )
        hook.unlink()
        planned, values = self.plan()
        self.assertEqual(planned.returncode, 0, planned.stderr)
        self.assertEqual(values['resume'], 'true')
        result = self.finish(resume='true')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git('fetch', 'origin', '--prune', '--tags')
        self.assertEqual(self.git('rev-parse', 'origin/main'), main)
        self.assertEqual(self.git('rev-parse', '1.2.3^{}'), main)
        self.assertEqual(self.git('show', 'origin/develop:version'), '1.2.3')
        self.assertEqual(
            self.git('ls-remote', '--heads', 'origin', 'release/1.2.3'), ''
        )

    def test_finalization_steps_are_skipped_when_already_done(self):
        env = {
            'VERSION': '1.2.3',
            'SOURCE_BRANCH': 'develop',
            'TAG_PREFIX': '',
            'RELEASE_TOKEN': 'test-token',
            'EXPECTED_COMMIT': self.release_sha,
            'RESUME': 'false',
        }
        for step in (
            'Prepare git authentication',
            'Verify the release state',
            'Merge the release into main',
            'Tag the release',
            'Merge the release into develop',
        ):
            self.assertEqual(self.run_step(step, env).returncode, 0, step)
        before = self.remote_refs()
        for step, message in (
            ('Merge the release into main', 'already contains'),
            ('Tag the release', 'already exists'),
            ('Merge the release into develop', 'already contains'),
        ):
            result = self.run_step(step, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(message, result.stdout)
        self.assertEqual(self.remote_refs(), before)

    def test_deleting_an_already_deleted_branch_is_skipped(self):
        self.assertEqual(self.finish().returncode, 0)
        result = self.run_step(
            'Delete the finished release branch',
            {'VERSION': '1.2.3', 'RELEASE_TOKEN': 'test-token'},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('already deleted', result.stdout)

    def test_plan_detects_resume_and_refuses_finished_or_unrelated_tags(self):
        result, values = self.plan()
        self.assertEqual((result.returncode, values['resume']), (0, 'false'))
        # Tag on an unrelated commit while the branch still exists.
        self.git('tag', '1.2.3', 'main')
        self.git('push', 'origin', 'refs/tags/1.2.3')
        result, _ = self.plan()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('does not contain release/1.2.3', result.stderr)
        # Tag but no branch: already released.
        self.git('push', 'origin', '--delete', 'release/1.2.3')
        result, _ = self.plan()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('nothing to resume', result.stderr)

    def test_plan_accepts_the_tag_prefix(self):
        self.git('tag', 'cosmian_crypto_base/v1.2.3', self.release_sha)
        self.git('push', 'origin', 'refs/tags/cosmian_crypto_base/v1.2.3')
        result, values = self.plan(tag_prefix='cosmian_crypto_base/v')
        self.assertEqual((result.returncode, values['resume']), (0, 'true'))

    def test_missing_release_or_invalid_version_preserves_remote_refs(self):
        before = self.remote_refs()
        for version in ('1.2.4', '1.2.3;echo injected'):
            with self.subTest(version=version):
                result = self.finish(version, expected=self.release_sha)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.remote_refs(), before)

    def test_invalid_branch_or_tag_prefix_preserves_remote_refs(self):
        before = self.remote_refs()
        for branch, prefix in [('feature', ''), ('main', '../v'), ('main', 'a;id/v')]:
            with self.subTest(branch=branch, prefix=prefix):
                result = self.finish(source_branch=branch, tag_prefix=prefix)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.remote_refs(), before)

    def test_conflicting_develop_is_detected_before_any_ref_changes(self):
        self.git('switch', 'develop')
        (self.work / 'version').write_text('conflicting change\n')
        self.git('commit', '-am', 'conflict')
        self.git('push', 'origin', 'develop')
        before = self.remote_refs()
        result = self.finish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('conflicts with develop', result.stderr)
        self.assertEqual(self.remote_refs(), before)

    def conflicting_generated_release(self, develop_files=None):
        """release/1.2.4 and develop both rewrite hashes/a.sha256; develop may add more files."""
        self.git('switch', 'develop')
        (self.work / 'hashes').mkdir()
        (self.work / 'hashes/a.sha256').write_text('base\n')
        self.git('add', 'hashes')
        self.git('commit', '-m', 'add hashes')
        self.git('push', 'origin', 'develop')
        self.git('switch', '-c', 'release/1.2.4', 'develop')
        (self.work / 'version').write_text('1.2.4\n')
        (self.work / 'hashes/a.sha256').write_text('release\n')
        self.git('commit', '-am', 'prepare release')
        self.git('push', 'origin', 'release/1.2.4')
        self.git('switch', 'develop')
        (self.work / 'hashes/a.sha256').write_text('develop\n')
        for name, content in (develop_files or {}).items():
            (self.work / name).write_text(content)
        self.git('add', '--all')
        self.git('commit', '-m', 'advance develop')
        self.git('push', 'origin', 'develop')

    def test_generated_conflicts_take_the_release_version(self):
        self.conflicting_generated_release()
        result = self.finish(version='1.2.4', generated=r'^hashes/[a-z]+\.sha256$')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git('fetch', 'origin')
        self.assertEqual(self.git('show', 'origin/develop:hashes/a.sha256'), 'release')
        self.assertEqual(self.git('show', 'origin/develop:version'), '1.2.4')

    def test_generated_conflicts_are_refused_when_develop_differs_elsewhere(self):
        self.conflicting_generated_release({'feature': 'only on develop\n'})
        before = self.remote_refs()
        result = self.finish(version='1.2.4', generated=r'^hashes/')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('conflicts with develop', result.stderr)
        self.assertIn('feature', result.stderr)
        self.assertEqual(self.remote_refs(), before)
        # The merge step enforces the same rule on its own.
        merged = self.run_step(
            'Merge the release into develop',
            {
                'VERSION': '1.2.4',
                'RELEASE_TOKEN': 'test-token',
                'GENERATED_PATHS': r'^hashes/',
            },
        )
        self.assertNotEqual(merged.returncode, 0)
        self.assertIn('differ from the release', merged.stderr)

    def test_generated_paths_do_not_hide_other_conflicts(self):
        self.conflicting_generated_release()
        self.git('switch', 'develop')
        (self.work / 'version').write_text('conflicting change\n')
        self.git('commit', '-am', 'conflict')
        self.git('push', 'origin', 'develop')
        for generated in ('', r'^hashes/'):
            with self.subTest(generated=generated):
                before = self.remote_refs()
                result = self.finish(version='1.2.4', generated=generated)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('conflicts with develop', result.stderr)
                self.assertEqual(self.remote_refs(), before)

    def test_ignored_main_commits_do_not_block_the_merge_into_main(self):
        self.git('switch', 'main')
        (self.work / 'previous-release-only').write_text('x\n')
        self.git('add', 'previous-release-only')
        self.git('commit', '-m', 'build: add SBOM reports for 1.2.2')
        self.git('push', 'origin', 'main')
        pattern = r' build: (release |add SBOM reports for )'
        result = self.finish(ignored=pattern)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git('fetch', 'origin')
        self.assertEqual(
            self.git('rev-parse', 'origin/main^{tree}'),
            self.git('rev-parse', f'{self.release_sha}^{{tree}}'),
        )

    def test_ignored_main_commits_still_refuse_other_commits(self):
        self.git('switch', 'main')
        (self.work / 'hotfix').write_text('x\n')
        self.git('add', 'hotfix')
        self.git('commit', '-m', 'fix: hotfix')
        self.git('push', 'origin', 'main')
        before = self.remote_refs()
        result = self.finish(ignored=r' build: add SBOM reports for ')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('fix: hotfix', result.stderr)
        self.assertEqual(self.remote_refs(), before)

    def test_release_branch_changed_after_validation_preserves_remote_refs(self):
        before = self.remote_refs()
        result = self.finish(expected='f' * 40)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('changed after validation', result.stderr)
        self.assertEqual(self.remote_refs(), before)

    def test_develop_moving_on_does_not_block_the_release(self):
        self.git('switch', 'develop')
        (self.work / 'new_file').write_text('new content\n')
        self.git('add', 'new_file')
        self.git('commit', '-m', 'advance develop')
        self.git('push', 'origin', 'develop')
        result = self.finish()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git('fetch', 'origin')
        self.assertEqual(self.git('show', 'origin/develop:new_file'), 'new content')
        self.assertEqual(self.git('show', 'origin/develop:version'), '1.2.3')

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

    # --- release branch creation and restart ----------------------------

    def test_create_commit_allows_explicitly_prepared_version(self):
        self.drop_release()
        (Path(self.temp.name) / 'release.patch').write_text('')
        result = self.create_commit('version', 'true', '1.2.2')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git('show', 'HEAD:version'), '1.2.2')
        self.assertEqual(self.git('diff', '--name-only', 'HEAD^', 'HEAD'), '')

    def test_create_commit_rejects_empty_patch_without_opt_in(self):
        self.drop_release()
        (Path(self.temp.name) / 'release.patch').write_text('')
        self.assertNotEqual(self.create_commit('version').returncode, 0)

    def test_create_commit_accepts_only_allowed_file(self):
        self.drop_release()
        self.write_patch()
        result = self.create_commit('version')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git('show', 'HEAD:version'), '1.2.3')
        self.assertEqual(self.git('rev-parse', '--abbrev-ref', 'HEAD'), 'release/1.2.3')
        self.assertEqual(self.commit_outputs['old-sha'], '0' * 40)

    def test_create_commit_rejects_unlisted_file(self):
        self.drop_release()
        self.write_patch()
        before = self.remote_refs()
        result = self.create_commit('Cargo.toml')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Disallowed release change', result.stderr)
        self.assertEqual(self.remote_refs(), before)

    def test_create_commit_allows_listed_file_deletion(self):
        self.drop_release()
        self.git('switch', 'develop')
        (self.work / 'version').unlink()
        patch = self.git('diff', '--binary')
        (Path(self.temp.name) / 'release.patch').write_text(patch + '\n')
        self.git('restore', 'version')
        result = self.create_commit('version')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.work / 'version').exists())

    def test_create_commit_rejects_symlink(self):
        self.drop_release()
        (self.work / 'link').symlink_to('version')
        self.git('add', 'link')
        patch = self.git('diff', '--cached', '--binary')
        (Path(self.temp.name) / 'release.patch').write_text(patch + '\n')
        self.git('restore', '--staged', 'link')
        (self.work / 'link').unlink()
        result = self.create_commit('link')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('must be a regular file', result.stderr)

    def test_restart_skips_changes_already_on_the_release_branch(self):
        self.use_existing_release()
        self.write_patch()
        result = self.create_commit('version')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('already on release/1.2.3', result.stdout)
        self.assertEqual(self.commit_outputs['sha'], self.release_sha)
        self.assertEqual(self.commit_outputs['old-sha'], self.release_sha)
        pushed = self.push_release(self.release_sha)
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        self.assertIn('already up to date', pushed.stdout)

    def test_restart_keeps_fix_commits_of_the_release_branch(self):
        self.git('commit', '--allow-empty', '-m', 'fix: CI')
        self.git('push', 'origin', 'release/1.2.3')
        fixed = self.git('rev-parse', 'HEAD')
        self.use_existing_release()
        self.write_patch()
        result = self.create_commit('version')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.commit_outputs['sha'], fixed)

    def test_restart_adds_missing_changes_on_top_of_the_release_branch(self):
        # A first run created the branch without the version bump.
        self.git(
            'push',
            'origin',
            f'{self.git("rev-parse", "develop")}:refs/heads/release/1.2.3',
            '-f',
        )
        self.use_existing_release()
        self.git('fetch', 'origin')
        tip = self.git('rev-parse', 'origin/release/1.2.3')
        self.write_patch()
        result = self.create_commit('version')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.commit_outputs['old-sha'], tip)
        self.assertEqual(self.git('rev-parse', 'HEAD^'), tip)
        pushed = self.push_release(tip)
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        self.assertEqual(
            self.git('ls-remote', 'origin', 'refs/heads/release/1.2.3').split()[0],
            self.commit_outputs['sha'],
        )

    def test_restart_stops_on_conflicting_release_branch(self):
        self.git('commit', '--amend', '-qm', 'prepare release')
        (self.work / 'version').write_text('9.9.9\n')
        self.git('commit', '-qam', 'unrelated edit')
        self.git('push', '-q', 'origin', 'release/1.2.3', '-f')
        self.use_existing_release()
        self.git('fetch', 'origin')
        before = self.remote_refs()
        self.write_patch()
        result = self.create_commit('version')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('do not apply onto release/1.2.3', result.stderr)
        self.assertEqual(self.remote_refs(), before)

    def test_push_creates_a_new_branch_and_refuses_a_moved_one(self):
        self.drop_release()
        self.write_patch()
        self.assertEqual(self.create_commit('version').returncode, 0)
        pushed = self.push_release('0' * 40)
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        self.git('fetch', 'origin')
        self.assertEqual(
            self.git('rev-parse', 'origin/release/1.2.3'), self.git('rev-parse', 'HEAD')
        )
        # The branch exists now, so a push that expects it to be absent fails.
        self.git('commit', '--allow-empty', '-m', 'other')
        before = self.remote_refs()
        pushed = self.push_release('0' * 40)
        self.assertNotEqual(pushed.returncode, 0)
        self.assertEqual(self.remote_refs(), before)

    def test_prepares_pushes_and_finishes_release(self):
        self.drop_release()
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
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git('restore', '--staged', 'version')
        self.git('restore', 'version')
        self.assertEqual(self.create_commit('version').returncode, 0)
        self.release_sha = self.commit_outputs['sha']
        pushed = self.push_release('0' * 40)
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        self.git('fetch', 'origin')
        result = self.finish(expected=self.release_sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git('fetch', 'origin', '--prune', '--tags')
        self.assertEqual(self.git('show', 'origin/main:version'), '1.2.3')
        self.assertEqual(self.git('show', 'origin/develop:version'), '1.2.3')
        self.assertEqual(
            self.git('rev-parse', '1.2.3^{}'), self.git('rev-parse', 'origin/main')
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
                )
                self.assertEqual(result.returncode == 0, valid, result.stderr)

    def test_only_the_chaining_workflow_declares_concurrency(self):
        # A half declaring the same group as its caller would wait for its own run.
        for name in ('release-prepare.yml', 'release-finish.yml'):
            self.assertNotIn('\nconcurrency:', (WORKFLOWS / name).read_text(), name)
            self.assertNotIn('\n    concurrency:', (WORKFLOWS / name).read_text(), name)
        self.assertNotIn('\n    concurrency:', WORKFLOW.read_text())

    def test_releases_are_queued_never_cancelled(self):
        contents = WORKFLOW.read_text()
        block = contents.split('\nconcurrency:\n', 1)[1].split('\n\njobs:', 1)[0]
        self.assertIn('queue: max', block)
        self.assertIn('cancel-in-progress: false', block)
        self.assertIn('${{ github.repository }}', block)


if __name__ == '__main__':
    unittest.main()
