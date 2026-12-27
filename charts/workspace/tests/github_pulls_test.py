"""Tests for the pull request read side (`github_pulls.py`).

Three layers, as in the module: the pure shaping (what label a pull request
gets, whether it can merge), the one GitHub request, and the cache that keeps
the last good answer for when GitHub is down.

The sample node is cut from a real answer for a merged pull request with one
failed check, so the field names are GitHub's and not this file's guess.

Run with:
    cd charts/workspace && python3 -m unittest tests.github_pulls_test
"""

import os
import re
import sys
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import github_pulls as gp  # noqa: E402
from publish_git import PublishError  # noqa: E402
from publish_github import GitHub  # noqa: E402


def run(name, conclusion='SUCCESS', status='COMPLETED', db_id=1):
    return {'__typename': 'CheckRun', 'databaseId': db_id, 'name': name,
            'status': status, 'conclusion': conclusion,
            'detailsUrl': f'https://github.com/o/r/actions/runs/9/job/{db_id}'}


def node(**over):
    """An open, clean pull request with two passed checks."""
    base = {
        'number': 7, 'title': 'Fix login', 'url': 'https://github.com/o/r/pull/7',
        'state': 'OPEN', 'isDraft': False, 'merged': False,
        'mergeable': 'MERGEABLE', 'mergeStateStatus': 'CLEAN',
        'reviewDecision': None, 'headRefOid': 'abc123', 'headRefName': 'kc/fix',
        'baseRefName': 'main', 'updatedAt': '2026-12-22T12:00:00Z',
        'author': {'login': 'someone'},
        'commits': {'nodes': [{'commit': {'statusCheckRollup': {'contexts': {
            'totalCount': 2, 'nodes': [run('lint', db_id=1), run('build', db_id=2)],
        }}}}]},
    }
    base.update(over)
    return base


def with_checks(*nodes, total=None, **over):
    contexts = {'totalCount': len(nodes) if total is None else total,
                'nodes': list(nodes)}
    return node(commits={'nodes': [{'commit': {
        'statusCheckRollup': {'contexts': contexts}}}]}, **over)


class CheckStateTests(unittest.TestCase):

    def test_check_runs_fold_into_four_states(self):
        for status, conclusion, want in (
                ('COMPLETED', 'SUCCESS', 'passed'),
                ('COMPLETED', 'NEUTRAL', 'skipped'),
                ('COMPLETED', 'SKIPPED', 'skipped'),
                ('COMPLETED', 'FAILURE', 'failed'),
                ('COMPLETED', 'TIMED_OUT', 'failed'),
                ('COMPLETED', 'CANCELLED', 'failed'),
                ('COMPLETED', 'ACTION_REQUIRED', 'failed'),
                ('COMPLETED', 'STARTUP_FAILURE', 'failed'),
                ('IN_PROGRESS', None, 'running'),
                ('QUEUED', None, 'running'),
                ('WAITING', None, 'running')):
            self.assertEqual(gp.check_state(run('x', conclusion, status)), want,
                             (status, conclusion))

    def test_an_unknown_conclusion_reads_as_failed_not_passed(self):
        # A value GitHub adds later must never show up green.
        self.assertEqual(gp.check_state(run('x', 'SOMETHING_NEW')), 'failed')

    def test_commit_statuses_fold_the_same_way(self):
        for state, want in (('SUCCESS', 'passed'), ('PENDING', 'running'),
                            ('EXPECTED', 'running'), ('FAILURE', 'failed'),
                            ('ERROR', 'failed')):
            self.assertEqual(gp.check_state(
                {'__typename': 'StatusContext', 'state': state}), want, state)

    def test_counts_put_failed_checks_first(self):
        checks = gp.count_checks([
            gp.normalize_check(run('b-pass')),
            gp.normalize_check(run('a-fail', 'FAILURE')),
            gp.normalize_check(run('c-run', None, 'IN_PROGRESS'))])
        self.assertEqual([c['name'] for c in checks['items']],
                         ['a-fail', 'c-run', 'b-pass'])
        self.assertEqual((checks['passed'], checks['failed'], checks['running'],
                          checks['total'], checks['truncated']), (1, 1, 1, 3, False))

    def test_more_checks_than_one_page_is_said_out_loud(self):
        checks = gp.count_checks([gp.normalize_check(run('a'))], total=140)
        self.assertEqual((checks['total'], checks['truncated']), (140, True))


class MergeViewTests(unittest.TestCase):

    def test_merge_state_decides_not_the_checks(self):
        for merge_state, can, reason in (
                ('CLEAN', True, 'ready'),
                ('HAS_HOOKS', True, 'ready'),
                # A failed check that is not required: GitHub still merges.
                ('UNSTABLE', True, 'unstable'),
                ('BLOCKED', False, 'blocked'),
                ('BEHIND', False, 'behind'),
                ('DIRTY', False, 'conflicts'),
                ('UNKNOWN', None, 'checking')):
            view = gp.merge_view('open', False, 'MERGEABLE', merge_state)
            self.assertEqual((view['can_merge'], view['reason']), (can, reason),
                             merge_state)

    def test_conflicts_win_over_a_lagging_merge_state(self):
        view = gp.merge_view('open', False, 'CONFLICTING', 'UNKNOWN')
        self.assertEqual((view['can_merge'], view['reason']), (False, 'conflicts'))

    def test_a_draft_cannot_merge_whatever_else_is_true(self):
        view = gp.merge_view('open', True, 'MERGEABLE', 'CLEAN')
        self.assertEqual((view['can_merge'], view['reason']), (False, 'draft'))

    def test_a_finished_pull_request_has_nothing_to_do(self):
        for state in ('merged', 'closed'):
            self.assertEqual(gp.merge_view(state, False, 'UNKNOWN', 'UNKNOWN'),
                             {'can_merge': False, 'reason': state, 'text': ''})

    def test_no_text_contains_a_dash(self):
        # The UI shows these lines as they are; the rule is plain sentences.
        texts = [t for _, _, t in gp._MERGE_STATES.values()]
        texts += [m for m, _ in gp.USER_ERRORS.values()]
        texts += list(gp.LABEL_TEXT.values()) + list(gp._REVIEW_NOTE.values())
        for text in texts:
            self.assertNotIn('--', text)
            self.assertNotIn('—', text)


class LabelTests(unittest.TestCase):

    def label(self, n):
        return gp.normalize_pull('o/r', n)['label']

    def test_each_rule(self):
        cases = (
            ('merged', node(merged=True, state='MERGED')),
            ('closed', node(state='CLOSED')),
            ('draft', node(isDraft=True, mergeStateStatus='DRAFT')),
            ('conflicts', node(mergeable='CONFLICTING', mergeStateStatus='DIRTY')),
            ('checks_failing', with_checks(run('a'), run('b', 'FAILURE'),
                                           mergeStateStatus='UNSTABLE')),
            ('running', with_checks(run('a'), run('b', None, 'IN_PROGRESS'),
                                    mergeStateStatus='BLOCKED')),
            ('review_needed', node(reviewDecision='REVIEW_REQUIRED',
                                   mergeStateStatus='BLOCKED')),
            ('review_needed', node(reviewDecision='CHANGES_REQUESTED',
                                   mergeStateStatus='BLOCKED')),
            ('blocked', node(mergeStateStatus='BEHIND')),
            ('ready', node()),
            ('ready', node(reviewDecision='APPROVED')),
            ('no_checks', with_checks()),
        )
        for want, n in cases:
            self.assertEqual(self.label(n), want)

    def test_order_when_several_rules_match(self):
        # Merged beats everything: a merged pull request with a red check is
        # done, not failing.
        self.assertEqual(self.label(with_checks(
            run('a', 'FAILURE'), merged=True, state='MERGED')), 'merged')
        # Conflicts beat failing checks: fixing checks first is wasted work.
        self.assertEqual(self.label(with_checks(
            run('a', 'FAILURE'), mergeable='CONFLICTING')), 'conflicts')
        # A failure beats "still running": the answer is already known.
        self.assertEqual(self.label(with_checks(
            run('a', 'FAILURE'), run('b', None, 'QUEUED'))), 'checks_failing')
        # Ready is never shown while GitHub refuses the merge.
        self.assertEqual(self.label(node(mergeStateStatus='BLOCKED')), 'blocked')

    def test_a_merge_github_has_not_worked_out_is_never_ready(self):
        # GitHub computes mergeability lazily: UNKNOWN (or no answer) is
        # "not known yet", and a client merges `ready` without asking.
        for status in ('UNKNOWN', None, 'SOMETHING_NEW'):
            self.assertEqual(self.label(node(mergeStateStatus=status)), 'checking', status)
            self.assertEqual(self.label(with_checks(mergeStateStatus=status)), 'checking', status)
        # Anything that is known still wins.
        self.assertEqual(self.label(with_checks(run('a', 'FAILURE'), mergeStateStatus='UNKNOWN')),
                         'checks_failing')
        self.assertEqual(self.label(node(reviewDecision='REVIEW_REQUIRED',
                                         mergeStateStatus='UNKNOWN')), 'review_needed')

    def test_every_label_has_text(self):
        for want, n in (('Checks failing', with_checks(run('a', 'FAILURE'))),
                        ('Checking', node(mergeStateStatus='UNKNOWN')),
                        ('Ready', node())):
            self.assertEqual(gp.normalize_pull('o/r', n)['label_text'], want)


class NormalizeTests(unittest.TestCase):

    def test_the_shape_clients_render(self):
        pull = gp.normalize_pull('o/r', with_checks(
            run('lint', db_id=11), run('tests', 'FAILURE', db_id=12),
            {'__typename': 'StatusContext', 'context': 'deploy/preview',
             'state': 'PENDING', 'targetUrl': 'https://example.test/preview'},
            mergeStateStatus='UNSTABLE'))
        self.assertEqual(pull['repo'], 'o/r')
        self.assertEqual(pull['number'], 7)
        self.assertEqual(pull['state'], 'open')
        self.assertEqual(pull['branch'], 'kc/fix')
        self.assertEqual(pull['head_sha'], 'abc123')
        self.assertEqual(pull['summary'], '1 passed, 1 failed, 1 running')
        self.assertEqual(pull['checks']['items'][0],
                         {'id': '12', 'name': 'tests', 'state': 'failed',
                          'url': 'https://github.com/o/r/actions/runs/9/job/12'})
        # A commit status has no job behind it, so no id to fetch a log with.
        status = [c for c in pull['checks']['items'] if c['name'] == 'deploy/preview'][0]
        self.assertEqual((status['id'], status['state']), ('', 'running'))
        self.assertEqual(pull['merge']['can_merge'], True)
        self.assertIs(pull['stale'], False)
        self.assertIsNone(pull['error'])

    def test_the_note_is_the_one_thing_in_the_way(self):
        def note(n):
            return gp.normalize_pull('o/r', n)['note']
        self.assertEqual(note(node()), '')
        self.assertEqual(note(node(mergeStateStatus='BEHIND')),
                         'Update the branch before merging.')
        # A review that is owed says more than GitHub's generic "blocked".
        self.assertEqual(note(node(reviewDecision='REVIEW_REQUIRED',
                                   mergeStateStatus='BLOCKED')),
                         'Waiting for a review.')
        self.assertEqual(note(node(reviewDecision='CHANGES_REQUESTED',
                                   mergeStateStatus='BLOCKED')),
                         'A reviewer asked for changes.')
        # A draft or a conflict is the author's to fix first, so it is what
        # the note says even while a review is also owed.
        self.assertEqual(note(node(isDraft=True, reviewDecision='REVIEW_REQUIRED')),
                         'Mark it ready for review before merging.')
        self.assertEqual(note(node(mergeable='CONFLICTING', mergeStateStatus='DIRTY',
                                   reviewDecision='REVIEW_REQUIRED')),
                         'Fix the conflicts before merging.')
        self.assertEqual(note(node(merged=True, state='MERGED',
                                   reviewDecision='REVIEW_REQUIRED')), '')

    def test_summary_is_empty_when_there_is_nothing_to_count(self):
        self.assertEqual(gp.normalize_pull('o/r', with_checks())['summary'], '')
        self.assertEqual(gp.normalize_pull(
            'o/r', node(merged=True, state='MERGED'))['summary'], '')

    def test_a_pull_request_with_no_rollup_or_author_still_normalizes(self):
        # A commit nobody ran anything on has `statusCheckRollup: null`, and a
        # deleted account leaves `author: null`.
        pull = gp.normalize_pull('o/r', node(
            author=None, commits={'nodes': [{'commit': {'statusCheckRollup': None}}]}))
        self.assertEqual((pull['author'], pull['checks']['total'], pull['label']),
                         ('', 0, 'no_checks'))
        self.assertEqual(gp.normalize_pull('o/r', node(commits=None))['checks']['total'], 0)


class FetchTests(unittest.TestCase):

    def setUp(self):
        self.github = mock.Mock()

    def answer(self, pull_node, errors=()):
        self.github.graphql.return_value = (
            {'repository': {'pullRequest': pull_node}}, list(errors))

    def test_one_request_with_the_right_variables(self):
        self.answer(node())
        pull = gp.fetch_pull(self.github, 'o/r', 7)
        self.assertEqual(pull['label'], 'ready')
        (query, variables), _ = self.github.graphql.call_args
        self.assertEqual(variables, {'owner': 'o', 'name': 'r', 'number': 7})
        self.assertIn('statusCheckRollup', query)
        self.assertEqual(self.github.graphql.call_count, 1)

    def test_a_missing_pull_request_is_not_found(self):
        self.answer(None, [{'type': 'NOT_FOUND', 'message': 'Could not resolve'}])
        with self.assertRaises(PublishError) as ctx:
            gp.fetch_pull(self.github, 'o/r', 999)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ('not_found', 404))

    def test_a_repository_that_does_not_resolve_is_not_reported_as_gone(self):
        # GitHub answers a repository the token cannot see exactly like one
        # that does not exist: `repository: null` plus NOT_FOUND. Saying "this
        # pull request no longer exists" would make every client stop polling
        # for good over what is usually a missing permission.
        for errors in ([{'type': 'NOT_FOUND', 'path': ['repository']}], []):
            self.github.graphql.return_value = ({'repository': None}, errors)
            with self.assertRaises(PublishError) as ctx:
                gp.fetch_pull(self.github, 'o/private', 1)
            self.assertEqual((ctx.exception.code, ctx.exception.status),
                             ('permission_denied', 502), errors)
            self.assertEqual(gp.user_error(ctx.exception.code)['action'], 'open')

    def test_a_refused_pull_request_is_permission_denied(self):
        self.answer(None, [{'type': 'FORBIDDEN',
                            'message': 'Resource not accessible by integration'}])
        with self.assertRaises(PublishError) as ctx:
            gp.fetch_pull(self.github, 'o/r', 7)
        self.assertEqual(ctx.exception.code, 'permission_denied')

    def test_refused_checks_still_show_the_pull_request(self):
        # What a token without the Checks permission gets back: the pull
        # request, an empty rollup and an error naming the refused field.
        self.answer(node(commits={'nodes': [{'commit': {'statusCheckRollup': None}}]}),
                    [{'type': 'FORBIDDEN', 'path': ['repository', 'pullRequest',
                                                   'commits', 'nodes', 0]}])
        pull = gp.fetch_pull(self.github, 'o/r', 7)
        self.assertEqual(pull['title'], 'Fix login')
        self.assertEqual(pull['error'], {
            'code': 'checks_denied',
            'message': 'GitHub did not allow reading checks.', 'action': 'open'})

    def test_an_unknown_error_code_reads_as_an_outage(self):
        self.assertEqual(gp.user_error('never_heard_of_it')['code'],
                         'github_unavailable')


class ReaderTests(unittest.TestCase):

    def setUp(self):
        self.calls = []
        self.fail_with = None

        def fetch(github, repo, number):
            self.calls.append((repo, number))
            if self.fail_with:
                raise PublishError(self.fail_with, 'x', 502)
            return {'repo': repo, 'number': number, 'label': 'ready',
                    'stale': False, 'error': None}

        self.now = 1000.0
        self.reader = gp.PullReader(github=object(), fetch=fetch,
                                    clock=lambda: self.now)

    def test_two_reads_inside_the_ttl_cost_one_request(self):
        first = self.reader.get('o/r', 7)
        second = self.reader.get('o/r', 7)
        self.assertEqual(first, second)
        self.assertEqual(len(self.calls), 1)

    def test_the_cache_is_per_pull_request_and_ignores_case(self):
        self.reader.get('o/r', 7)
        self.reader.get('o/r', 8)
        self.reader.get('O/R', 7)
        self.assertEqual(self.calls, [('o/r', 7), ('o/r', 8)])

    def test_fresh_skips_the_cache(self):
        self.reader.get('o/r', 7)
        self.reader.get('o/r', 7, fresh=True)
        self.assertEqual(len(self.calls), 2)

    def test_a_failure_after_a_good_read_answers_stale_with_the_reason(self):
        self.reader.get('o/r', 7)
        self.fail_with = 'github_unavailable'
        with mock.patch.object(gp, 'event') as event:
            pull = self.reader.get('o/r', 7, fresh=True)
        self.assertIs(pull['stale'], True)
        self.assertEqual(pull['label'], 'ready')
        self.assertEqual(pull['error'], {'code': 'github_unavailable',
                                         'message': 'Could not reach GitHub.',
                                         'action': 'retry'})
        # One log line an operator can search for, with what they need.
        (service, name, _level), fields = event.call_args
        self.assertEqual((service, name), ('workspace', 'pulls.read_failed'))
        self.assertEqual(fields, {'repo': 'o/r', 'number': 7,
                                  'code': 'github_unavailable'})

    def test_a_failure_with_nothing_to_fall_back_on_raises(self):
        self.fail_with = 'auth_required'
        with mock.patch.object(gp, 'event'), self.assertRaises(PublishError) as ctx:
            self.reader.get('o/r', 7)
        self.assertEqual(ctx.exception.code, 'auth_required')

    def test_a_deleted_pull_request_is_never_served_stale(self):
        self.reader.get('o/r', 7)
        self.fail_with = 'not_found'
        with mock.patch.object(gp, 'event'), self.assertRaises(PublishError):
            self.reader.get('o/r', 7, fresh=True)

    def test_recovery_clears_the_stale_mark(self):
        self.reader.get('o/r', 7)
        self.fail_with = 'rate_limited'
        with mock.patch.object(gp, 'event'):
            self.assertIs(self.reader.get('o/r', 7, fresh=True)['stale'], True)
        self.fail_with = None
        # GitHub is asked again once the rate-limit backoff has passed.
        self.now += gp.PullReader.RATE_LIMIT_BACKOFF + 1
        pull = self.reader.get('o/r', 7, fresh=True)
        self.assertEqual((pull['stale'], pull['error']), (False, None))

    def test_the_cache_is_bounded(self):
        with mock.patch.object(gp.PullReader, 'MAX_ENTRIES', 3):
            for number in range(1, 6):
                self.reader.get('o/r', number)
        self.assertEqual(sorted(k[1] for k in self.reader._entries), [3, 4, 5])


def counted(runs=(), statuses=(), **over):
    """A pull request node as the LIST query returns it: counts, no checks."""
    contexts = {
        'checkRunCountsByState': [{'state': s, 'count': n} for s, n in runs],
        'statusContextCountsByState': [{'state': s, 'count': n} for s, n in statuses],
    }
    return node(commits={'nodes': [{'commit': {
        'statusCheckRollup': {'contexts': contexts}}}]}, **over)


class ListTests(unittest.TestCase):

    def setUp(self):
        self.github = mock.Mock()

    def answer(self, nodes, total=None, errors=()):
        page = {'totalCount': len(nodes) if total is None else total, 'nodes': nodes}
        self.github.graphql.return_value = ({'repository': {'pullRequests': page}},
                                            list(errors))

    def test_counts_fold_into_the_same_four_states_as_single_checks(self):
        checks = gp.normalize_pull('o/r', counted(
            runs=[('SUCCESS', 5), ('SKIPPED', 2), ('NEUTRAL', 1), ('FAILURE', 1),
                  ('CANCELLED', 1), ('IN_PROGRESS', 2), ('QUEUED', 1)],
            statuses=[('SUCCESS', 1), ('PENDING', 1), ('ERROR', 1)]))['checks']
        self.assertEqual(
            {k: checks[k] for k in ('passed', 'skipped', 'failed', 'running', 'total')},
            {'passed': 6, 'skipped': 3, 'failed': 3, 'running': 4, 'total': 16})
        self.assertEqual((checks['items'], checks['truncated']), ([], False))

    def test_a_count_state_github_adds_later_reads_as_failed(self):
        checks = gp.normalize_pull('o/r', counted(runs=[('SOMETHING_NEW', 2)]))['checks']
        self.assertEqual((checks['failed'], checks['passed']), (2, 0))

    def test_a_counted_row_gets_the_same_label_and_summary_as_the_strip(self):
        failing = gp.normalize_pull('o/r', counted(
            runs=[('SUCCESS', 14), ('FAILURE', 3)], mergeStateStatus='UNSTABLE'))
        self.assertEqual((failing['label'], failing['summary'], failing['note']),
                         ('checks_failing', '14 passed, 3 failed',
                          'GitHub still allows merging.'))
        self.assertEqual(gp.normalize_pull('o/r', counted(runs=[('SUCCESS', 2)]))['label'],
                         'ready')
        self.assertEqual(gp.normalize_pull('o/r', counted())['label'], 'no_checks')

    def test_one_request_for_one_repository(self):
        self.answer([counted(runs=[('SUCCESS', 1)]), counted(number=8)], total=31)
        got = gp.fetch_open_pulls(self.github, 'o/r')
        self.assertEqual([p['number'] for p in got['pulls']], [7, 8])
        self.assertEqual(got['more'], 29)
        (query, variables), _ = self.github.graphql.call_args
        self.assertEqual(variables, {'owner': 'o', 'name': 'r'})
        self.assertIn('states: OPEN', query)
        self.assertIn(f'first: {gp.LIST_SIZE}', query)

    def test_a_repository_with_no_open_pull_requests_is_an_empty_list(self):
        self.answer([])
        self.assertEqual(gp.fetch_open_pulls(self.github, 'o/r'),
                         {'pulls': [], 'more': 0, 'error': None})

    def test_a_repository_that_does_not_resolve_is_refused_not_gone(self):
        # As for one pull request: GitHub hides a repository this login cannot
        # see behind NOT_FOUND, so that is never read as "gone".
        for kind in ('NOT_FOUND', 'FORBIDDEN'):
            self.github.graphql.return_value = ({'repository': None}, [{'type': kind}])
            for read in (lambda: gp.fetch_open_pulls(self.github, 'o/r'),
                         lambda: gp.fetch_pulls(self.github, 'o/r', [7])):
                with self.assertRaises(PublishError) as ctx:
                    read()
                self.assertEqual((ctx.exception.code, ctx.exception.status),
                                 ('permission_denied', 502))

    def test_an_answer_of_the_wrong_shape_is_an_outage_not_a_crash(self):
        for data in (None, [], {'repository': 'x'}, {'repository': {'pullRequests': 'x'}},
                     {'repository': {'pullRequests': None}}):
            self.github.graphql.return_value = (data, [])
            with self.assertRaises(PublishError) as ctx:
                gp.fetch_open_pulls(self.github, 'o/r')
            self.assertIn(ctx.exception.code, ('github_unavailable', 'permission_denied'))
        self.answer([counted(title=None), 'junk', None,
                     node(number=8, commits={'nodes': 'junk'})], total='many')
        got = gp.fetch_open_pulls(self.github, 'o/r')
        self.assertEqual([p['number'] for p in got['pulls']], [7, 8])
        self.assertEqual(got['more'], 0)
        with mock.patch.object(gp, 'event') as log:
            self.answer([node(commits={'nodes': [{'commit': {'statusCheckRollup': {
                'contexts': {'checkRunCountsByState': [{'state': 'SUCCESS', 'count': 'x'}]},
            }}}]})])
            with self.assertRaises(PublishError) as ctx:
                gp.fetch_open_pulls(self.github, 'o/r')
        self.assertEqual(ctx.exception.code, 'github_unavailable')
        self.assertEqual(log.call_args.args[1], 'pulls.unexpected_shape')

    def test_refused_checks_make_every_row_unknown_and_say_why(self):
        self.answer([counted(), counted(number=8, runs=[('FAILURE', 1)])],
                    errors=[{'type': 'FORBIDDEN'}])
        got = gp.fetch_open_pulls(self.github, 'o/r')
        self.assertEqual([p['label'] for p in got['pulls']],
                         ['checks_unknown', 'checks_failing'])
        self.assertEqual(got['error']['code'], 'checks_denied')

    def test_a_deleted_named_pull_request_does_not_make_the_others_unknown(self):
        self.github.graphql.return_value = ({'repository': {
            'p7': counted(runs=[('SUCCESS', 1)]), 'p3': None,
        }}, [{'type': 'NOT_FOUND', 'path': ['repository', 'p3']}])
        got = gp.fetch_pulls(self.github, 'o/r', [7, 3])
        self.assertEqual([p['label'] for p in got['pulls']], ['ready'])
        self.assertIsNone(got['error'])

    def test_both_queries_read_the_same_pull_request_fields(self):
        for field in ('mergeStateStatus', 'reviewDecision', 'isDraft', 'headRefOid'):
            self.assertIn(field, gp._PULL_QUERY)
            self.assertIn(field, gp._LIST_QUERY)
            self.assertIn(field, gp._named_query([7]))

    def test_named_pull_requests_come_back_in_one_request(self):
        self.github.graphql.return_value = ({'repository': {
            'p9': counted(number=9, runs=[('FAILURE', 1)]),
            'p7': counted(number=7),
            'p3': None,                       # deleted since it was opened
        }}, [{'type': 'NOT_FOUND', 'path': ['repository', 'p3']}])
        got = gp.fetch_pulls(self.github, 'o/r', [7, 9, 3, 7])
        self.assertEqual(sorted(p['number'] for p in got['pulls']), [7, 9])
        self.assertEqual(got['more'], 0)
        (query, variables), _ = self.github.graphql.call_args
        self.assertEqual(variables, {'owner': 'o', 'name': 'r'})
        for alias in ('p9: pullRequest(number: 9)', 'p7: pullRequest(number: 7)',
                      'p3: pullRequest(number: 3)'):
            self.assertIn(alias, query)
        self.assertEqual(query.count('pullRequest(number:'), 3)

    def batches(self, opened):
        """GitHub answering each batch: the numbers in `opened` are open, the
        rest merged. Returns the numbers each request asked for."""
        asked = []

        def graphql(query, variables):
            numbers = [int(n) for n in re.findall(r'pullRequest\(number: (\d+)\)', query)]
            asked.append(numbers)
            return ({'repository': {f'p{n}': counted(
                number=n, state='OPEN' if n in opened else 'MERGED',
                merged=n not in opened) for n in numbers}}, [])
        self.github.graphql.side_effect = graphql
        return asked

    def test_merged_ones_do_not_hide_older_open_ones(self):
        # Old behaviour: the 20 newest numbers were read, merged or not, so
        # once 20 newer pull requests had merged, #1-#5 vanished from the
        # list and were not even counted in `more`.
        newest_merged = range(6, gp.LIST_SIZE + 6)
        asked = self.batches(opened={1, 2, 3, 4, 5})
        got = gp.fetch_pulls(self.github, 'o/r', [*range(1, 6), *newest_merged])
        open_numbers = sorted(p['number'] for p in got['pulls'] if p['state'] == 'open')
        self.assertEqual(open_numbers, [1, 2, 3, 4, 5])
        self.assertEqual(got['more'], 0)
        self.assertEqual([len(batch) for batch in asked], [gp.LIST_SIZE, 5])
        self.assertEqual(asked[0][0], gp.LIST_SIZE + 5)      # newest first

    def test_reading_stops_once_a_page_of_open_ones_is_found(self):
        total = gp.LIST_SIZE * 2 + 5
        asked = self.batches(opened=set(range(1, total + 1)))
        got = gp.fetch_pulls(self.github, 'o/r', range(1, total + 1))
        self.assertEqual(len(asked), 1)
        self.assertEqual(got['more'], gp.LIST_SIZE + 5)

    def test_reading_is_bounded_and_counts_only_what_was_not_read(self):
        total = gp.LIST_SIZE * (gp.MAX_NAMED_BATCHES + 1)
        asked = self.batches(opened={1})
        got = gp.fetch_pulls(self.github, 'o/r', range(1, total + 1))
        self.assertEqual(len(asked), gp.MAX_NAMED_BATCHES)
        # Merged ones read along the way are not counted as maybe open.
        self.assertEqual(got['more'], gp.LIST_SIZE)

    def test_no_numbers_asks_github_nothing(self):
        self.assertEqual(gp.fetch_pulls(self.github, 'o/r', []),
                         {'pulls': [], 'more': 0, 'error': None})
        self.github.graphql.assert_not_called()


class GroupTests(unittest.TestCase):

    def pull(self, number, label, updated='2026-12-22T12:00:00Z'):
        return {'number': number, 'label': label, 'updated_at': updated}

    def test_groups_come_in_the_order_they_are_shown_and_empty_ones_are_left_out(self):
        groups = gp.group_pulls([
            self.pull(1, 'ready'), self.pull(2, 'checks_failing'),
            self.pull(3, 'draft'), self.pull(4, 'review_needed')])
        self.assertEqual([(g['id'], g['title'], [p['number'] for p in g['pulls']])
                          for g in groups],
                         [('needs_you', 'Needs you', [2, 4]),
                          ('ready', 'Ready', [1]),
                          ('draft', 'Drafts', [3])])

    def test_the_most_recently_updated_comes_first_in_a_group(self):
        groups = gp.group_pulls([
            self.pull(1, 'running', '2026-12-20T00:00:00Z'),
            self.pull(2, 'running', '2026-12-22T00:00:00Z')])
        self.assertEqual([p['number'] for p in groups[0]['pulls']], [2, 1])

    def test_every_open_label_has_a_group_and_finished_ones_have_none(self):
        grouped = {label for _, _, labels in gp.GROUPS for label in labels}
        self.assertEqual(grouped, set(gp.LABEL_TEXT) - {'merged', 'closed'})
        self.assertEqual(gp.group_pulls([self.pull(1, 'merged'), self.pull(2, 'closed')]), [])

    def test_checks_nobody_could_read_need_you_and_are_never_ready(self):
        groups = gp.group_pulls([self.pull(1, 'checks_unknown')])
        self.assertEqual([g['id'] for g in groups], ['needs_you'])

    def test_a_merge_still_being_worked_out_is_running_not_ready(self):
        groups = gp.group_pulls([self.pull(1, 'checking')])
        self.assertEqual([g['id'] for g in groups], ['running'])


class ListReaderTests(unittest.TestCase):

    def setUp(self):
        self.calls = []
        self.fail_with = None
        self.now = 1000.0

        def fetch_list(github, repo):
            self.calls.append(repo)
            if self.fail_with:
                raise PublishError(self.fail_with, 'x', 502)
            return {'pulls': [{'number': 7}], 'more': 0}

        self.reader = gp.PullReader(github=object(), fetch_list=fetch_list,
                                    clock=lambda: self.now)

    def test_a_list_is_cached_per_repository(self):
        self.reader.open_pulls('o/r')
        self.reader.open_pulls('O/R')
        self.reader.open_pulls('o/other')
        self.assertEqual(self.calls, ['o/r', 'o/other'])

    def test_a_failure_after_a_good_read_answers_the_old_list_marked_stale(self):
        self.reader.open_pulls('o/r')
        self.fail_with = 'github_unavailable'
        with mock.patch.object(gp, 'event') as event:
            got = self.reader.open_pulls('o/r', fresh=True)
        self.assertEqual(got['pulls'], [{'number': 7}])
        self.assertIs(got['stale'], True)
        self.assertEqual(got['error']['code'], 'github_unavailable')
        self.assertEqual(event.call_args.kwargs, {'code': 'github_unavailable', 'repo': 'o/r'})

    def test_a_failure_with_no_earlier_list_raises(self):
        self.fail_with = 'auth_required'
        with mock.patch.object(gp, 'event'), self.assertRaises(PublishError):
            self.reader.open_pulls('o/r')

    def test_a_failing_repository_is_not_asked_again_on_every_poll(self):
        self.fail_with = 'github_unavailable'
        with mock.patch.object(gp, 'event'):
            for _ in range(3):
                self.now += 5
                with self.assertRaises(PublishError):
                    self.reader.open_pulls('o/r', fresh=True)
        self.assertEqual(self.calls, ['o/r'])
        self.fail_with = None
        self.now += 60
        self.assertEqual(self.reader.open_pulls('o/r')['pulls'], [{'number': 7}])

    def test_a_caller_cannot_change_the_cached_list(self):
        self.reader.open_pulls('o/r')['pulls'].append('junk')
        self.assertEqual(self.reader.open_pulls('o/r')['pulls'], [{'number': 7}])

    def test_a_write_makes_the_next_read_of_that_repository_ask_github(self):
        pulls = []
        reader = gp.PullReader(
            github=object(), clock=lambda: self.now,
            fetch=lambda g, repo, number: pulls.append(repo) or {'number': number},
            fetch_list=lambda g, repo: self.calls.append(repo) or {'pulls': [], 'more': 0})
        for _ in range(2):
            reader.get('o/r', 7), reader.open_pulls('o/r'), reader.open_pulls('o/other')
        self.assertEqual((pulls, self.calls), (['o/r'], ['o/r', 'o/other']))
        reader.expire('O/R')
        reader.get('o/r', 7), reader.open_pulls('o/r'), reader.open_pulls('o/other')
        self.assertEqual((pulls, self.calls), (['o/r', 'o/r'], ['o/r', 'o/other', 'o/r']))

    def test_a_write_also_ends_the_backoff(self):
        # After a failure the reader waits before asking GitHub again. A
        # write changed what GitHub has, so the next read must ask.
        answers = [PublishError('github_unavailable', 'x', 503), {'number': 7}]
        reader = gp.PullReader(github=object(), clock=lambda: self.now,
                               fetch=lambda g, repo, number: (
                                   answers.pop(0) if not isinstance(answers[0], Exception)
                                   else (_ for _ in ()).throw(answers.pop(0))))
        with self.assertRaises(PublishError):
            reader.get('o/r', 7)
        reader.expire('o/r')
        self.assertEqual(reader.get('o/r', 7), {'number': 7})

    def test_named_reads_are_cached_per_set_of_numbers(self):
        calls = []
        reader = gp.PullReader(
            github=object(),
            fetch_named=lambda g, repo, numbers: calls.append((repo, numbers)) or
            {'pulls': [], 'more': 0})
        reader.pulls('o/r', [9, 7])
        reader.pulls('O/R', [7, 9, 7])      # same set, any order or spelling
        reader.pulls('o/r', [7, 9, 11])     # a new pull request joins
        self.assertEqual(calls, [('o/r', (7, 9)), ('o/r', (7, 9, 11))])

    def test_a_merged_pull_request_is_not_asked_about_again(self):
        # Merged is final. Without this every poll would read the same
        # merged ones again before reaching the open ones behind them.
        calls = []
        reader = gp.PullReader(
            github=object(),
            fetch_named=lambda g, repo, numbers: calls.append(numbers) or {'pulls': [
                {'number': 9, 'state': 'merged'}, {'number': 7, 'state': 'closed'}],
                'more': 0})
        reader.pulls('o/r', [9, 7])
        reader.pulls('O/R', [9, 7, 11])
        reader.pulls('o/other', [9])
        self.assertEqual(calls, [(7, 9), (7, 11), (9,)])

    def test_any_other_read_gets_the_same_cache_and_stale_fallback(self):
        answers = [{'files': ['a.py']}, PublishError('github_unavailable', 'x', 503)]

        def fetch(github):
            self.assertEqual(github, 'the-client')
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        reader = gp.PullReader(github='the-client')
        key = ('o/r', 7, 'files')
        self.assertEqual(reader.read(key, fetch, repo='o/r'), {'files': ['a.py']})
        self.assertEqual(reader.read(key, fetch), {'files': ['a.py']})      # cached
        with mock.patch.object(gp, 'event') as event:
            stale = reader.read(key, fetch, True, repo='o/r', number=7)
        self.assertEqual((stale['files'], stale['stale'], stale['error']['code']),
                         (['a.py'], True, 'github_unavailable'))
        self.assertEqual(event.call_args.kwargs['number'], 7)

    def test_a_list_and_a_pull_request_do_not_share_a_cache_entry(self):
        reader = gp.PullReader(
            github=object(),
            fetch=lambda g, repo, number: {'number': number},
            fetch_list=lambda g, repo: {'pulls': [], 'more': 0})
        self.assertEqual(reader.open_pulls('o/r'), {'pulls': [], 'more': 0})
        self.assertEqual(reader.get('o/r', 7), {'number': 7})


class GraphqlTransportTests(unittest.TestCase):

    def setUp(self):
        self.github = GitHub()

    def test_data_and_errors_come_back_together(self):
        with mock.patch.object(self.github, 'request', return_value={
                'data': {'a': 1}, 'errors': [{'type': 'FORBIDDEN'}]}) as request:
            data, errors = self.github.graphql('query{a}', {'n': 1})
        self.assertEqual((data, errors), ({'a': 1}, [{'type': 'FORBIDDEN'}]))
        request.assert_called_once_with(
            'graphql', {'query': 'query{a}', 'variables': {'n': 1}})

    def test_null_data_with_errors_is_left_for_the_caller(self):
        with mock.patch.object(self.github, 'request', return_value={
                'data': None, 'errors': [{'type': 'NOT_FOUND'}]}):
            self.assertEqual(self.github.graphql('q', {}),
                             ({}, [{'type': 'NOT_FOUND'}]))

    def test_an_unreadable_answer_is_an_outage(self):
        for answer in ([], 'nope', {'data': None}):
            with mock.patch.object(self.github, 'request', return_value=answer):
                with self.assertRaises(PublishError) as ctx:
                    self.github.graphql('q', {})
            self.assertEqual(ctx.exception.code, 'github_unavailable')


class CheckLinkTests(unittest.TestCase):
    """A check's link is shown as a clickable `href` by every client, and its
    value is set by whoever runs the check (any app or a commit status), not
    by GitHub. Only a web address is passed on."""

    def url(self, value, kind='CheckRun'):
        key = 'targetUrl' if kind == 'StatusContext' else 'detailsUrl'
        return gp.normalize_check({'__typename': kind, 'name': 'x',
                                   'context': 'x', 'state': 'SUCCESS',
                                   'status': 'COMPLETED', 'conclusion': 'SUCCESS',
                                   key: value})['url']

    def test_web_addresses_are_kept(self):
        for value in ('https://github.com/o/r/actions/runs/1',
                      'http://ci.example.test/job/2', 'HTTPS://example.test/x'):
            self.assertEqual(self.url(value), value)
            self.assertEqual(self.url(value, 'StatusContext'), value)

    def test_anything_else_becomes_null(self):
        for value in ('javascript:alert(1)', 'JavaScript:alert(1)',
                      ' javascript:alert(1)', 'data:text/html,<b>x</b>',
                      'vbscript:msgbox', '//evil.test/x', '/relative/path',
                      'https:', 'https://', 'http:/nohost', 'ftp://example.test/x',
                      'https://exa mple.test/', 'https://example.test/\nx',
                      '', None, 42, ['https://x.test']):
            self.assertIsNone(self.url(value), repr(value))
            self.assertIsNone(self.url(value, 'StatusContext'), repr(value))

    def test_the_pull_request_link_is_checked_too(self):
        pull = gp.normalize_pull('o/r', node(url='javascript:alert(1)'))
        self.assertEqual(pull['url'], '')
        self.assertEqual(gp.normalize_pull('o/r', node())['url'],
                         'https://github.com/o/r/pull/7')


class IncompleteChecksTests(unittest.TestCase):
    """When not every check could be read, the label must not say the pull
    request is safe: both clients merge `ready` and `no_checks` without
    asking."""

    def setUp(self):
        self.github = mock.Mock()

    def test_refused_checks_are_unknown_not_none(self):
        self.github.graphql.return_value = (
            {'repository': {'pullRequest': node(
                commits={'nodes': [{'commit': {'statusCheckRollup': None}}]})}},
            [{'type': 'FORBIDDEN', 'path': ['repository', 'pullRequest',
                                           'commits', 'nodes', 0]}])
        pull = gp.fetch_pull(self.github, 'o/r', 7)
        self.assertEqual((pull['label'], pull['label_text']),
                         ('checks_unknown', 'Checks unknown'))
        self.assertEqual(pull['error']['code'], 'checks_denied')

    def test_any_partial_error_makes_the_checks_unknown(self):
        self.github.graphql.return_value = (
            {'repository': {'pullRequest': node()}},
            [{'type': 'SOMETHING_ELSE', 'path': ['repository']}])
        self.assertEqual(gp.fetch_pull(self.github, 'o/r', 7)['label'],
                         'checks_unknown')

    def test_more_checks_than_one_page_is_unknown_not_ready(self):
        # 100 green checks came back; 40 more did not, and any of them could
        # have failed.
        passed = [run(f'c{i}', db_id=i) for i in range(gp.MAX_CHECKS)]
        pull = gp.normalize_pull('o/r', with_checks(*passed, total=140))
        self.assertIs(pull['checks']['truncated'], True)
        self.assertEqual(pull['label'], 'checks_unknown')

    def test_a_failure_that_did_come_back_still_says_failing(self):
        pull = gp.normalize_pull('o/r', with_checks(
            run('a', 'FAILURE'), total=140))
        self.assertEqual(pull['label'], 'checks_failing')

    def test_unknown_is_never_ready_or_no_checks(self):
        for n in (node(), with_checks(), node(reviewDecision='APPROVED')):
            self.assertEqual(gp.normalize_pull('o/r', n, partial=True)['label'],
                             'checks_unknown')

    def test_a_finished_pull_request_keeps_its_state(self):
        self.assertEqual(gp.normalize_pull(
            'o/r', node(merged=True, state='MERGED'), partial=True)['label'],
            'merged')
        self.assertEqual(gp.normalize_pull(
            'o/r', node(isDraft=True), partial=True)['label'], 'draft')


class OddShapeTests(unittest.TestCase):
    """GraphQL can hand back partial data with nulls in odd places. None of it
    may escape as a crash: it is an outage, with the stale fallback."""

    def setUp(self):
        self.github = mock.Mock()

    def test_a_null_commit_node_normalizes_as_no_rollup(self):
        for commits in ({'nodes': [None]}, {'nodes': None}, {'nodes': 'x'},
                        {'nodes': [{'commit': None}]},
                        {'nodes': [{'commit': {'statusCheckRollup': 'x'}}]},
                        {'nodes': [{'commit': {'statusCheckRollup': {
                            'contexts': {'nodes': [None, 'x', 5]}}}}]},
                        'x'):
            pull = gp.normalize_pull('o/r', node(commits=commits))
            self.assertEqual(pull['checks']['total'], 0, commits)

    def test_an_unexpected_shape_is_an_outage_not_a_crash(self):
        for answer in (({'repository': {'pullRequest': 'nope'}}, []),
                       ({'repository': 'nope'}, []),
                       ({'repository': {'pullRequest': node(
                           commits={'nodes': [{'commit': {'statusCheckRollup': {
                               'contexts': {'totalCount': 'many',
                                            'nodes': []}}}}]})}}, [])):
            self.github.graphql.return_value = answer
            with self.assertRaises(PublishError) as ctx:
                gp.fetch_pull(self.github, 'o/r', 7)
            self.assertEqual(ctx.exception.code, 'github_unavailable', answer)

    def test_a_crash_while_shaping_falls_back_to_the_last_good_read(self):
        reader = gp.PullReader(self.github, clock=lambda: 0.0)
        self.github.graphql.return_value = ({'repository': {'pullRequest': node()}}, [])
        reader.get('o/r', 7)
        self.github.graphql.return_value = ({'repository': {'pullRequest': node(
            commits={'nodes': [{'commit': {'statusCheckRollup': {
                'contexts': {'totalCount': 'many', 'nodes': []}}}}]})}}, [])
        with mock.patch.object(gp, 'event'):
            pull = reader.get('o/r', 7, fresh=True)
        self.assertEqual((pull['stale'], pull['error']['code']),
                         (True, 'github_unavailable'))


class BackoffTests(unittest.TestCase):
    """While GitHub refuses or is down, polling clients must not keep asking
    it: the token is shared with Build publishing and GitHub Issues boards."""

    def setUp(self):
        self.calls = 0
        self.fail = None
        self.now = 1000.0

        def fetch(github, repo, number):
            self.calls += 1
            if self.fail:
                raise self.fail
            return {'repo': repo, 'number': number, 'label': 'ready',
                    'stale': False, 'error': None}

        self.reader = gp.PullReader(github=object(), fetch=fetch,
                                    clock=lambda: self.now)
        patcher = mock.patch.object(gp, 'event')
        patcher.start()
        self.addCleanup(patcher.stop)

    def poll(self, times, every=15, fresh=False):
        """`times` polls `every` seconds apart; the answers."""
        out = []
        for _ in range(times):
            self.now += every
            try:
                out.append(self.reader.get('o/r', 7, fresh=fresh))
            except PublishError as e:
                out.append(e)
        return out

    def test_a_stale_answer_does_not_ask_github_on_every_poll(self):
        self.reader.get('o/r', 7)
        self.fail = PublishError('github_unavailable', 'x', 503)
        answers = self.poll(4)     # one minute of a tab polling every 15 s
        self.assertTrue(all(a['stale'] for a in answers))
        self.assertEqual(self.calls, 3)   # the good read, a failure, one retry
        answers = self.poll(36)    # ten minutes: 41 requests before the fix
        self.assertTrue(all(a['stale'] for a in answers))
        self.assertLessEqual(self.calls, 7)

    def test_a_failure_with_nothing_cached_is_remembered_too(self):
        self.fail = PublishError('rate_limited', 'x', 403)
        answers = self.poll(4)
        self.assertTrue(all(isinstance(a, PublishError) and a.code == 'rate_limited'
                            for a in answers))
        self.assertEqual(self.calls, 1)

    def test_an_outage_backs_off_more_each_time_up_to_a_cap(self):
        self.reader.get('o/r', 7)
        self.fail = PublishError('github_unavailable', 'x', 503)
        self.poll(1)
        windows = []
        for _ in range(8):
            before = self.calls
            seconds = 0
            while self.calls == before:
                self.poll(1, every=1)
                seconds += 1
            windows.append(seconds)
        self.assertEqual(windows, sorted(windows))
        self.assertGreater(windows[-1], windows[0])
        self.assertLessEqual(windows[-1], gp.PullReader.MAX_BACKOFF + 1)

    def test_retry_after_from_github_is_honoured(self):
        err = PublishError('rate_limited', 'x', 403)
        err.retry_after = 600
        self.fail = err
        self.poll(1, every=0)
        self.poll(39)                     # 585 s later, still waiting
        self.assertEqual(self.calls, 1)
        self.poll(2)                      # past 600 s: GitHub is asked again
        self.assertEqual(self.calls, 2)

    def test_a_silly_retry_after_is_capped(self):
        err = PublishError('rate_limited', 'x', 403)
        err.retry_after = 10 ** 9
        self.fail = err
        self.poll(1, every=0)
        self.now += gp.PullReader.MAX_RATE_LIMIT_WAIT + 1
        self.poll(1, every=0)
        self.assertEqual(self.calls, 2)

    def test_fresh_does_not_jump_the_backoff(self):
        self.reader.get('o/r', 7)
        self.fail = PublishError('rate_limited', 'x', 403)
        self.poll(1, every=0, fresh=True)
        self.poll(5, every=1, fresh=True)
        self.assertEqual(self.calls, 2)

    def test_fresh_is_throttled_per_pull_request(self):
        self.reader.get('o/r', 7)
        self.assertEqual(self.calls, 1)
        self.poll(10, every=0.5, fresh=True)   # a user hammering Retry
        self.assertEqual(self.calls, 2)
        self.now += gp.PullReader.FRESH_MIN_INTERVAL
        self.reader.get('o/r', 7, fresh=True)
        self.assertEqual(self.calls, 3)
        # Another pull request has its own allowance.
        self.reader.get('o/r', 8, fresh=True)
        self.assertEqual(self.calls, 4)

    def test_a_good_read_ends_the_backoff(self):
        self.reader.get('o/r', 7)
        self.fail = PublishError('github_unavailable', 'x', 503)
        self.poll(1)
        self.fail = None
        self.now += gp.PullReader.MAX_BACKOFF + 1
        pull = self.reader.get('o/r', 7)
        self.assertIs(pull['stale'], False)
        # And the next outage starts from the shortest wait again.
        self.fail = PublishError('github_unavailable', 'x', 503)
        self.now += 60
        before = self.calls
        self.reader.get('o/r', 7)
        self.assertEqual(self.calls, before + 1)

    def test_permission_denied_is_remembered_and_not_final(self):
        self.fail = PublishError('permission_denied', 'x', 502)
        answers = self.poll(3)
        self.assertEqual(self.calls, 1)
        self.assertTrue(all(a.code == 'permission_denied' for a in answers))

    def test_a_deleted_pull_request_is_still_never_stale(self):
        self.reader.get('o/r', 7)
        self.fail = PublishError('not_found', 'x', 404)
        answers = self.poll(1, every=gp.PullReader.FRESH_MIN_INTERVAL, fresh=True)
        self.assertEqual(answers[0].code, 'not_found')


class RetryAfterTransportTests(unittest.TestCase):
    """`GitHub.request` tells the reader how long GitHub asked it to wait."""

    def refuse(self, code, headers):
        import email.message
        import io
        import urllib.error
        msg = email.message.Message()
        for k, v in headers.items():
            msg[k] = v
        err = urllib.error.HTTPError('https://api.github.com/graphql', code,
                                     'x', msg, io.BytesIO(b'{}'))
        github = GitHub()
        with mock.patch.object(github, 'credentials', return_value=('app', 't')), \
                mock.patch('urllib.request.urlopen', side_effect=err), \
                mock.patch('time.time', return_value=1_000_000):
            with self.assertRaises(PublishError) as ctx:
                github.request('graphql', {})
        return ctx.exception

    def test_retry_after_seconds(self):
        e = self.refuse(429, {'Retry-After': '120'})
        self.assertEqual((e.code, e.retry_after), ('rate_limited', 120))

    def test_the_rate_limit_reset(self):
        e = self.refuse(403, {'X-RateLimit-Remaining': '0',
                              'X-RateLimit-Reset': str(1_000_000 + 900)})
        self.assertEqual((e.code, e.retry_after), ('rate_limited', 900))

    def test_no_hint_leaves_it_to_the_reader(self):
        e = self.refuse(429, {})
        self.assertEqual((e.code, getattr(e, 'retry_after', None)),
                         ('rate_limited', None))
        e = self.refuse(429, {'Retry-After': 'Wed, 21 Oct 2015 07:28:00 GMT'})
        self.assertIsNone(getattr(e, 'retry_after', None))


class SlowGitHubTests(unittest.TestCase):
    """Time spent waiting on GitHub must not be counted against the backoff
    or the TTL. A read that hangs for the 30 s timeout used to come back with
    its 30 s backoff window already over, so every caller queued behind it
    made its own 30 s request in turn."""

    FETCH_SECONDS = 30

    def setUp(self):
        self.now = 1000.0
        self.calls = 0
        self.fail = None
        self.clock_lock = threading.Lock()

        def fetch(github, repo, number):
            self.calls += 1
            with self.clock_lock:
                self.now += self.FETCH_SECONDS      # GitHub took this long
            if self.fail:
                raise self.fail
            return {'repo': repo, 'number': number, 'label': 'ready',
                    'stale': False, 'error': None}

        self.reader = gp.PullReader(github=object(), fetch=fetch,
                                    clock=lambda: self.now)
        patcher = mock.patch.object(gp, 'event')
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_backoff_starts_when_the_failure_arrives(self):
        self.reader.get('o/r', 7)
        self.now += 60
        self.fail = PublishError('github_unavailable', 'x', 503)
        self.assertIs(self.reader.get('o/r', 7)['stale'], True)
        self.assertEqual(self.calls, 2)
        # A caller that was queued behind the slow read runs the moment it
        # returns: GitHub must not be asked again.
        self.assertIs(self.reader.get('o/r', 7)['stale'], True)
        self.assertEqual(self.calls, 2)
        # The full first window (30 s) counts from the failure.
        self.now += gp.PullReader.BACKOFF['github_unavailable'] - 1
        self.reader.get('o/r', 7)
        self.assertEqual(self.calls, 2)

    def test_the_ttl_starts_when_the_answer_arrives(self):
        self.FETCH_SECONDS = 20                     # slower than the 15 s TTL
        self.reader.get('o/r', 7)
        self.assertEqual(self.calls, 1)
        self.reader.get('o/r', 7)                   # queued behind it
        self.assertEqual(self.calls, 1)

    def test_callers_queued_behind_a_hanging_read_share_its_answer(self):
        self.reader.get('o/r', 7)
        self.now += 60
        self.fail = PublishError('github_unavailable', 'x', 503)
        release = threading.Event()
        started = threading.Event()
        real_fetch = self.reader._fetch

        def hanging_fetch(github, repo, number):
            started.set()
            release.wait(5)
            return real_fetch(github, repo, number)

        self.reader._fetch = hanging_fetch
        answers = []

        def poll():
            try:
                answers.append(self.reader.get('o/r', 7))
            except PublishError as e:  # pragma: no cover - would be a bug
                answers.append(e)

        first = threading.Thread(target=poll)
        first.start()
        self.assertTrue(started.wait(5))
        queued = [threading.Thread(target=poll) for _ in range(4)]
        for t in queued:
            t.start()
        release.set()
        for t in [first, *queued]:
            t.join(5)
        self.assertEqual(len(answers), 5)
        self.assertTrue(all(a['stale'] for a in answers))
        self.assertEqual(self.calls, 2)   # the good read and ONE hung read


if __name__ == '__main__':
    unittest.main()
