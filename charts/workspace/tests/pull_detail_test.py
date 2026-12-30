"""Tests for what is inside one pull request (`pull_detail.py`).

The rule that picks the telling lines out of a job log is tested on logs
shaped like real ones (GitHub's timestamps, steps and `##[error]` marker).
The three reads are tested against a faked GitHub client.

Run with:
    cd charts/workspace && python3 -m unittest tests.pull_detail_test
"""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import github_pulls  # noqa: E402
import pull_detail as pd  # noqa: E402
from publish_git import PublishError  # noqa: E402


def job_log(*lines):
    """A job log the way GitHub sends it: a timestamp before every line."""
    return '\n'.join(f'2026-12-23T13:52:18.{i:07d}Z {line}' for i, line in enumerate(lines))


UNITTEST_LOG = job_log(
    '##[group]Run actions/checkout@v4',
    'ERROR: this line belongs to another step',
    '##[endgroup]',
    '##[group]Run make python-tests',
    '\x1b[36;1mmake python-tests\x1b[0m',
    '##[endgroup]',
    'test_a (x_test.T.test_a) ... ok',
    'test_b (x_test.T.test_b) ... FAIL',
    '',
    '======================================================================',
    'FAIL: test_b (x_test.T.test_b)',
    '----------------------------------------------------------------------',
    'Traceback (most recent call last):',
    '  File "x_test.py", line 3, in test_b',
    'AssertionError: 1 != 2',
    '',
    'Ran 2 tests in 0.1s',
    '',
    'FAILED (failures=1)',
    'make: *** [Makefile:616: python-tests] Error 1',
    '##[error]Process completed with exit code 2.',
    '##[group]Run actions/upload-artifact@v4',
    'Post job cleanup.',
)


class LogExcerptTests(unittest.TestCase):

    def test_it_shows_the_failure_the_test_runner_named(self):
        got = pd.log_excerpt(UNITTEST_LOG)
        self.assertEqual(got['step'], 'make python-tests')
        lines = got['excerpt'].split('\n')
        self.assertIn('FAIL: test_b (x_test.T.test_b)', lines)
        self.assertIn('AssertionError: 1 != 2', lines)
        self.assertIn('FAILED (failures=1)', lines)
        self.assertEqual(lines[-1], 'Error: Process completed with exit code 2.')
        # It starts at the failure's heading, not in the passing output above.
        self.assertEqual(lines[0], '=' * 70)
        self.assertNotIn('test_a (x_test.T.test_a) ... ok', lines)

    def test_timestamps_colours_and_other_steps_are_left_out(self):
        excerpt = pd.log_excerpt(UNITTEST_LOG)['excerpt']
        self.assertNotIn('2026-12-23T', excerpt)
        self.assertNotIn('\x1b', excerpt)
        self.assertNotIn('another step', excerpt)
        self.assertNotIn('Post job cleanup', excerpt)

    def test_the_step_that_broke_the_job_wins_over_an_earlier_allowed_failure(self):
        # Step a failed with continue-on-error; step b is what failed the job.
        got = pd.log_excerpt('##[group]Run a\nok\n##[error]boom\n##[group]Run b\nFAIL: x\n##[error]exit 1')
        self.assertEqual(got['step'], 'b')
        self.assertIn('FAIL: x', got['excerpt'])
        self.assertNotIn('boom', got['excerpt'])

    def test_an_error_in_post_job_clean_up_does_not_hide_the_real_one(self):
        got = pd.log_excerpt(job_log(
            '##[group]Run make test', 'FAIL: test_x', '##[error]Process completed with exit code 1.',
            'Post job cleanup.', '##[error]Failed to save cache'))
        self.assertEqual(got['step'], 'make test')
        self.assertIn('FAIL: test_x', got['excerpt'])
        self.assertNotIn('save cache', got['excerpt'])
        # A job that only failed in its clean-up shows that error.
        got = pd.log_excerpt(job_log('##[group]Run make test', 'all ok',
                                     'Post job cleanup.', '##[error]Failed to save cache'))
        self.assertIn('Error: Failed to save cache', got['excerpt'])

    def test_an_earlier_error_line_of_the_same_step_reads_as_an_error(self):
        got = pd.log_excerpt(job_log('##[group]Run make test', 'FAIL: test_x',
                                     '##[error]x_test.py:3 AssertionError',
                                     '##[error]Process completed with exit code 1.'))
        self.assertNotIn('##[error]', got['excerpt'])
        self.assertIn('Error: x_test.py:3 AssertionError', got['excerpt'])

    def test_a_long_run_of_failures_keeps_the_end_where_the_summary_is(self):
        blocks = [line for i in range(40)
                  for line in (f'FAIL: test_{i}', 'Traceback', '  File', 'AssertionError', '')]
        got = pd.log_excerpt(job_log('##[group]Run make test', *blocks,
                                     'FAILED (failures=40)', '##[error]exit 1'))
        lines = got['excerpt'].split('\n')
        self.assertEqual(len(lines), pd.EXCERPT_LINES + 1)      # + the error line
        self.assertIn('FAILED (failures=40)', lines)
        self.assertIn('FAIL: test_39', lines)
        self.assertNotIn('FAIL: test_0', lines)

    def test_without_a_named_failure_it_shows_what_came_just_before_the_error(self):
        got = pd.log_excerpt(job_log('##[group]Run ./deploy.sh',
                                     *[f'step {i}' for i in range(60)],
                                     '##[error]Process completed with exit code 1.'))
        lines = got['excerpt'].split('\n')
        self.assertEqual(len(lines), 41)
        self.assertEqual((lines[0], lines[-2]), ('step 20', 'step 59'))

    def test_a_log_with_no_error_marker_shows_its_end(self):
        got = pd.log_excerpt(job_log(*[f'line {i}' for i in range(50)]))
        lines = got['excerpt'].split('\n')
        self.assertEqual((got['step'], len(lines), lines[-1]), ('', 40, 'line 49'))

    def test_other_runners_failure_lines_are_recognised(self):
        for line in (' FAIL  src/a.test.ts > adds', 'FAILED tests/a.py::test_a - assert 1 == 2',
                     '--- FAIL: TestAdd (0.00s)', 'error[E0308]: mismatched types',
                     'error TS2322: Type is not assignable', 'ERROR: test_a (x.T.test_a)'):
            filler = [f'noise {i}' for i in range(200)]
            excerpt = pd.log_excerpt(job_log('##[group]Run t', line, *filler, '##[error]x'))['excerpt']
            self.assertIn(line.strip(), excerpt, line)
        # Ordinary words that only contain "error" are not failure lines.
        quiet = pd.log_excerpt(job_log('##[group]Run t', 'errors: 0', 'no failures', *filler,
                                       '##[error]x'))['excerpt']
        self.assertNotIn('errors: 0', quiet)

    def test_a_very_long_line_is_cut(self):
        got = pd.log_excerpt(job_log('x' * 5000, '##[error]boom'))
        self.assertEqual(len(got['excerpt'].split('\n')[0]), pd.LINE_LENGTH)

    def test_an_empty_log_is_an_empty_excerpt(self):
        self.assertEqual(pd.log_excerpt(''), {'step': '', 'excerpt': ''})


class CheckLogTests(unittest.TestCase):

    def setUp(self):
        self.github = mock.Mock()

    def test_it_reads_the_jobs_log_and_returns_the_excerpt(self):
        self.github.request_text.return_value = (UNITTEST_LOG, False)
        got = pd.fetch_check_log(self.github, 'o/r', '158635674844')
        self.assertEqual(got['step'], 'make python-tests')
        self.github.request_text.assert_called_once_with(
            'repos/o/r/actions/jobs/158635674844/logs', pd.LOG_LIMIT)

    def test_a_log_too_long_to_read_whole_is_said_so_not_shown_in_part(self):
        self.github.request_text.return_value = (UNITTEST_LOG, True)
        with self.assertRaises(PublishError) as ctx:
            pd.fetch_check_log(self.github, 'o/r', '1')
        self.assertEqual(ctx.exception.code, 'log_too_long')

    def test_an_empty_log_is_no_log(self):
        self.github.request_text.return_value = ('  \n', False)
        with self.assertRaises(PublishError) as ctx:
            pd.fetch_check_log(self.github, 'o/r', '1')
        self.assertEqual(ctx.exception.code, 'log_unavailable')

    def test_a_job_github_never_started_shows_what_github_wrote_on_it(self):
        self.github.request_text.side_effect = PublishError('log_unavailable', 'no log', 404)
        self.github.request.return_value = [
            {'annotation_level': 'warning', 'message': 'Node 20 is deprecated.'},
            {'annotation_level': 'failure', 'message': ' The job was not started because '
                                                       'your account is locked due to a billing issue. '},
            {'annotation_level': 'failure', 'message': ''},
        ]
        got = pd.fetch_check_log(self.github, 'o/r', '42')
        self.assertEqual(got, {'step': '', 'excerpt': 'The job was not started because '
                                                      'your account is locked due to a billing issue.'})
        self.github.request.assert_called_once_with(
            f'repos/o/r/check-runs/42/annotations?per_page={pd.MAX_NOTES}')

    def test_no_log_and_no_note_is_no_log(self):
        self.github.request_text.side_effect = PublishError('log_unavailable', 'no log', 404)
        self.github.request.return_value = [{'annotation_level': 'warning', 'message': 'x'}]
        with self.assertRaises(PublishError) as ctx:
            pd.fetch_check_log(self.github, 'o/r', '1')
        self.assertEqual(ctx.exception.code, 'log_unavailable')

    def test_notes_github_will_not_give_are_no_log_and_are_logged(self):
        self.github.request_text.side_effect = PublishError('log_unavailable', 'no log', 404)
        self.github.request.side_effect = PublishError('permission_denied', 'refused', 403)
        with self.assertLogs('workspace', level='INFO') as logs, \
                self.assertRaises(PublishError) as ctx:
            pd.fetch_check_log(self.github, 'o/r', '1')
        self.assertEqual(ctx.exception.code, 'log_unavailable')
        self.assertIn('pulls.check_notes_failed', '\n'.join(logs.output))

    def test_a_log_github_refuses_is_not_mistaken_for_no_log(self):
        self.github.request_text.side_effect = PublishError('permission_denied', 'refused', 403)
        self.github.request.return_value = []
        with self.assertRaises(PublishError) as ctx:
            pd.fetch_check_log(self.github, 'o/r', '1')
        self.assertEqual(ctx.exception.code, 'permission_denied')

    def test_a_refused_log_still_shows_what_github_wrote_on_the_check(self):
        # A token without Actions access may still read check annotations.
        self.github.request_text.side_effect = PublishError('permission_denied', 'refused', 403)
        self.github.request.return_value = [
            {'annotation_level': 'failure', 'message': 'Process completed with exit code 2.'}]
        self.assertEqual(pd.fetch_check_log(self.github, 'o/r', '1'),
                         {'step': '', 'excerpt': 'Process completed with exit code 2.'})

    def test_a_job_id_that_is_not_a_number_never_reaches_github(self):
        with self.assertRaises(ValueError):
            pd.fetch_check_log(self.github, 'o/r', '1/../../x')
        self.github.request_text.assert_not_called()


def changed(path, patch='@@ -1 +1 @@\n-a\n+b', **over):
    return {'filename': path, 'status': 'modified', 'additions': 1, 'deletions': 1,
            'patch': patch, **over}


class FilesTests(unittest.TestCase):

    def setUp(self):
        self.github = mock.Mock()

    def files(self, rows):
        self.github.request.return_value = rows
        return pd.fetch_files(self.github, 'o/r', 7)

    def test_each_file_has_its_counts_and_diff(self):
        got = self.files([changed('a.py'), changed('b.py', status='added', additions=9, deletions=0)])
        self.assertEqual(got['files'][0], {
            'path': 'a.py', 'status': 'modified', 'additions': 1, 'deletions': 1,
            'patch': '@@ -1 +1 @@\n-a\n+b', 'patch_cut': False})
        self.assertEqual((got['files'][1]['status'], got['files'][1]['additions']), ('added', 9))
        self.assertFalse(got['truncated'])
        self.github.request.assert_called_once_with('repos/o/r/pulls/7/files?per_page=100')

    def test_a_long_diff_is_cut_and_marked(self):
        long_patch = '\n'.join(f'+line {i}' for i in range(pd.PATCH_LINES + 50))
        got = self.files([changed('big.py', long_patch)])['files'][0]
        self.assertEqual(len(got['patch'].split('\n')), pd.PATCH_LINES)
        self.assertTrue(got['patch_cut'])

    def test_a_binary_file_has_no_diff_and_is_not_marked_cut(self):
        got = self.files([{'filename': 'logo.png', 'status': 'added'}])['files'][0]
        self.assertEqual((got['patch'], got['patch_cut'], got['additions']), ('', False, 0))

    def test_diffs_stop_when_the_answer_would_get_too_big(self):
        patch = '\n'.join('+' + 'x' * 990 for _ in range(200))        # about 200 kB
        got = self.files([changed('a', patch), changed('b', patch), changed('c', patch)])['files']
        self.assertEqual([bool(f['patch']) for f in got], [True, True, False])
        self.assertEqual([f['patch_cut'] for f in got], [False, False, True])

    def test_a_full_page_says_there_may_be_more(self):
        got = self.files([changed(f'f{i}') for i in range(pd.MAX_FILES)])
        self.assertTrue(got['truncated'])

    def test_an_answer_that_is_not_a_list_is_no_files(self):
        self.assertEqual(self.files({'message': 'odd'}), {'files': [], 'truncated': False})

    def test_a_row_of_the_wrong_shape_is_skipped_or_an_outage_never_a_crash(self):
        self.assertEqual([f['path'] for f in self.files(['junk', None, changed('a.py')])['files']],
                         ['a.py'])
        with mock.patch.object(github_pulls, 'event') as log, \
                self.assertRaises(PublishError) as ctx:
            self.files([changed('a.py', additions='many')])
        self.assertEqual(ctx.exception.code, 'github_unavailable')
        self.assertEqual(log.call_args.args[1], 'pulls.unexpected_shape')


def conversation(**over):
    return {'repository': {'pullRequest': {
        'bodyHTML': '<p>What this does.</p>', 'bodyText': 'What this does.',
        'comments': {'totalCount': 1, 'nodes': [
            {'author': {'login': 'ann'}, 'bodyHTML': '<p>Looks good</p>', 'bodyText': 'Looks good',
             'createdAt': '2026-12-03T10:00:00Z',
             'url': 'https://github.com/o/r/pull/7#issuecomment-1'}]},
        'reviews': {'totalCount': 3, 'nodes': [
            {'author': {'login': 'bob'}, 'state': 'CHANGES_REQUESTED', 'bodyHTML': '<p>Please test it</p>',
             'bodyText': 'Please test it',
             'submittedAt': '2026-12-02T10:00:00Z', 'url': 'https://github.com/o/r/pull/7#pullrequestreview-1'},
            {'author': {'login': 'bob'}, 'state': 'COMMENTED', 'bodyHTML': '', 'bodyText': '',
             'submittedAt': '2026-12-02T11:00:00Z', 'url': 'u'},
            {'author': None, 'state': 'APPROVED', 'bodyHTML': '', 'bodyText': '',
             'submittedAt': '2026-12-04T10:00:00Z', 'url': 'u'}]},
        **over}}}


class ConversationTests(unittest.TestCase):

    def setUp(self):
        self.github = mock.Mock()

    def read(self, data, errors=()):
        self.github.graphql.return_value = (data, list(errors))
        return pd.fetch_conversation(self.github, 'o/r', 7)

    def test_description_then_comments_and_reviews_oldest_first(self):
        got = self.read(conversation())
        self.assertEqual(got['description_html'], '<p>What this does.</p>')
        self.assertEqual([(c['author'], c['note'], c['html']) for c in got['comments']], [
            ('bob', 'Asked for changes', '<p>Please test it</p>'),
            ('ann', '', '<p>Looks good</p>'),
            ('', 'Approved', '')])
        self.assertEqual(got['more'], 0)
        (_, variables), _ = self.github.graphql.call_args
        self.assertEqual(variables, {'owner': 'o', 'name': 'r', 'number': 7})

    def test_plain_text_is_sent_beside_the_html(self):
        # `description` and `text` are part of the documented API
        # (docs/claude-task-api.md): scripts read them, not the HTML.
        got = self.read(conversation())
        self.assertEqual(got['description'], 'What this does.')
        self.assertEqual([c['text'] for c in got['comments']],
                         ['Please test it', 'Looks good', ''])
        query, _ = self.github.graphql.call_args.args
        self.assertEqual(query.count('bodyText'), 3)
        self.assertEqual(query.count('bodyHTML'), 3)

    def test_long_gaps_in_the_plain_text_are_closed(self):
        data = conversation(bodyText='\n\nSummary\n\n\n \n\nFile\nDescription\n\n\n\n')
        data['repository']['pullRequest']['comments']['nodes'][0]['bodyText'] = 'One\n\n\n\nTwo'
        got = self.read(data)
        self.assertEqual(got['description'], 'Summary\n\nFile\nDescription')
        self.assertIn('One\n\nTwo', [c['text'] for c in got['comments']])

    def test_a_review_with_nothing_said_and_no_verdict_is_left_out(self):
        got = self.read(conversation())
        self.assertEqual(len(got['comments']), 3)        # of four entries read

    def test_older_entries_that_were_not_read_are_counted(self):
        data = conversation()
        data['repository']['pullRequest']['comments']['totalCount'] = 45
        self.assertEqual(self.read(data)['more'], 44)

    def test_githubs_layout_is_kept_as_it_is(self):
        table = '\n<h2>Summary</h2>\n<table><tr><td>a</td></tr></table>\n\n\n<pre>x\n\n\ny</pre>\n'
        got = self.read(conversation(bodyHTML=table))
        self.assertEqual(got['description_html'], table.strip())

    def test_long_text_is_cut(self):
        got = self.read(conversation(bodyHTML='d' * 100_000))
        self.assertEqual(len(got['description_html']), pd.DESCRIPTION_LENGTH)

    def test_a_body_that_was_cut_says_so(self):
        data = conversation(bodyHTML='d' * 100_000, bodyText='d' * 100_000)
        data['repository']['pullRequest']['comments']['nodes'][0]['bodyHTML'] = 'c' * 30_000
        got = self.read(data)
        self.assertTrue(got['description_truncated'])
        self.assertEqual([(c['author'], c['truncated']) for c in got['comments']],
                         [('bob', False), ('ann', True), ('', False)])

    def test_a_body_that_fits_is_not_marked_cut(self):
        # Exactly at the limit, with the spaces around it GitHub adds.
        got = self.read(conversation(bodyHTML='\n' + 'd' * pd.DESCRIPTION_LENGTH + '\n'))
        self.assertFalse(got['description_truncated'])
        self.assertEqual({c['truncated'] for c in got['comments']}, {False})

    def test_plain_text_that_was_cut_also_says_so(self):
        got = self.read(conversation(bodyText='t' * (pd.DESCRIPTION_LENGTH + 1)))
        self.assertTrue(got['description_truncated'])
        self.assertEqual(len(got['description']), pd.DESCRIPTION_LENGTH)

    def test_a_pull_request_with_no_conversation_is_empty_not_an_error(self):
        got = self.read({'repository': {'pullRequest': {'bodyHTML': ''}}})
        self.assertEqual(got, {'description': '', 'description_html': '', 'description_truncated': False,
                               'comments': [], 'more': 0})

    def test_a_missing_pull_request_is_not_found(self):
        with self.assertRaises(PublishError) as ctx:
            self.read({'repository': {'pullRequest': None}}, [{'type': 'NOT_FOUND'}])
        self.assertEqual((ctx.exception.code, ctx.exception.status), ('not_found', 404))

    def test_a_refused_read_is_permission_denied(self):
        with self.assertRaises(PublishError) as ctx:
            self.read({'repository': None}, [{'type': 'FORBIDDEN'}])
        self.assertEqual((ctx.exception.code, ctx.exception.status), ('permission_denied', 502))

    def test_a_repository_that_does_not_resolve_is_refused_not_gone(self):
        with self.assertRaises(PublishError) as ctx:
            self.read({'repository': None}, [{'type': 'NOT_FOUND'}])
        self.assertEqual(ctx.exception.code, 'permission_denied')

    def test_a_link_that_is_not_a_web_address_is_dropped(self):
        got = self.read(conversation(comments={'totalCount': 2, 'nodes': [
            {'author': {'login': 'ann'}, 'bodyHTML': 'a', 'createdAt': '1',
             'url': 'javascript:alert(1)'},
            {'author': {'login': 'ann'}, 'bodyHTML': 'b', 'createdAt': '2',
             'url': 'https://github.com/o/r/pull/7#issuecomment-2'}]}, reviews=None))
        self.assertEqual([c['url'] for c in got['comments']],
                         ['', 'https://github.com/o/r/pull/7#issuecomment-2'])

    def test_an_answer_of_the_wrong_shape_is_an_outage_not_a_crash(self):
        for data in (None, {'repository': 'x'}, {'repository': {'pullRequest': 'x'}},
                     conversation(comments='x'), conversation(reviews={'nodes': ['x']})):
            with mock.patch.object(github_pulls, 'event'), \
                    self.assertRaises(PublishError) as ctx:
                self.read(data)
            self.assertIn(ctx.exception.code, ('github_unavailable', 'permission_denied'))


if __name__ == '__main__':
    unittest.main()
