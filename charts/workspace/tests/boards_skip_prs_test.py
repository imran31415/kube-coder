"""Tests for #1068: GitHub Issues boards skip pull requests returned by
`GET /repos/{owner}/{repo}/issues`.

Run: python3 -m unittest tests.boards_skip_prs_test
"""

import copy
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from boards import engine, runs, schema, templates  # noqa: E402
from tests import board_fixtures as fx  # noqa: E402


def _gh_issue(number, *, is_pr=False):
    row = {
        'id': 5000 + number,
        'number': number,
        'title': f'{"PR" if is_pr else "Issue"} #{number}',
        'body': 'details',
        'state': 'open',
        'state_reason': None,
        'labels': [{'id': 1, 'name': 'bug'}],
        'assignee': None,
        'user': {'id': 9, 'login': 'imran'},
        'repository_url': 'https://api.github.com/repos/acme/calc',
        'html_url': f'https://github.com/acme/calc/{"pull" if is_pr else "issues"}/{number}',
        'created_at': '2026-12-01T00:00:00Z',
        'updated_at': '2026-12-01T00:00:00Z',
    }
    if is_pr:
        row['pull_request'] = {'url': f'https://api.github.com/repos/acme/calc/pulls/{number}'}
    return row


def _github_connector_from_template():
    cfg = copy.deepcopy(templates.GITHUB_ISSUES)
    cfg['list']['request']['url'] = '${base_url}/repos/acme/calc/issues'
    cfg['map']['ref']['owner'] = {'template': 'acme'}
    cfg['map']['ref']['repo'] = {'template': 'calc'}
    cleaned, errs = schema.validate_connector(cfg)
    assert not errs, errs
    return cleaned


class SkipPullRequestsTests(unittest.TestCase):
    def test_issue_and_pr_returns_only_issue(self):
        cfg = _github_connector_from_template()
        payload = [_gh_issue(17, is_pr=False), _gh_issue(5, is_pr=True)]

        def fake_http(url, **_kw):
            return 200, {}, json.dumps(payload).encode('utf-8')

        res = engine.fetch_items(cfg, fake_http)
        self.assertTrue(res['complete'])
        self.assertEqual([item['key'] for item in res['items']], ['17'])
        self.assertEqual(res['raw_count'], 1)

    def test_page_of_only_prs_does_not_terminate_pagination_early(self):
        cfg = _github_connector_from_template()
        cfg['list']['page_size'] = 2
        pages = [
            (
                200,
                {'Link': '<https://api.github.com/repos/acme/calc/issues?page=2>; rel="next"'},
                json.dumps([_gh_issue(1, is_pr=True), _gh_issue(2, is_pr=True)]).encode('utf-8'),
            ),
            (
                200,
                {'Link': '<https://api.github.com/repos/acme/calc/issues?page=1>; rel="prev"'},
                json.dumps([_gh_issue(17, is_pr=False)]).encode('utf-8'),
            ),
        ]
        seen_urls = []

        def fake_http(url, **_kw):
            seen_urls.append(url)
            return pages[len(seen_urls) - 1]

        res = engine.fetch_items(cfg, fake_http)
        self.assertEqual(len(seen_urls), 2)
        self.assertEqual(res['pages_fetched'], 2)
        self.assertTrue(res['complete'])
        self.assertEqual([item['key'] for item in res['items']], ['17'])

    def test_run_selection_picks_only_issue_not_pr(self):
        cfg = _github_connector_from_template()
        payload = [_gh_issue(17, is_pr=False), _gh_issue(5, is_pr=True)]

        def fake_http(url, **_kw):
            return 200, {}, json.dumps(payload).encode('utf-8')

        listing = engine.fetch_items(cfg, fake_http)
        selected, skipped = runs.select_items(listing['items'], {'limit': 10})
        self.assertEqual([i['key'] for i in selected], ['17'])
        self.assertEqual(skipped, [])

    def test_preexisting_saved_github_connector_without_skip_field_still_skips_prs(self):
        # Saved boards created before #1068 lack `list.skip_if_present`.
        legacy = copy.deepcopy(fx.GITHUB)
        self.assertNotIn('skip_if_present', legacy['list'])
        payload = [_gh_issue(17, is_pr=False), _gh_issue(5, is_pr=True)]

        def fake_http(url, **_kw):
            return 200, {}, json.dumps(payload).encode('utf-8')

        res = engine.fetch_items(legacy, fake_http)
        self.assertEqual([item['key'] for item in res['items']], ['17'])

    def test_schema_validates_skip_if_present(self):
        cfg = copy.deepcopy(fx.GITHUB)
        cfg['list']['skip_if_present'] = ['pull_request', 'draft_marker']
        cleaned, errs = schema.validate_connector(cfg)
        self.assertEqual(errs, [])
        self.assertEqual(cleaned['list']['skip_if_present'], ['pull_request', 'draft_marker'])

        # Explicit empty list opts out even on GitHub /issues.
        cfg_opt_out = copy.deepcopy(fx.GITHUB)
        cfg_opt_out['list']['skip_if_present'] = []
        cleaned_out, errs_out = schema.validate_connector(cfg_opt_out)
        self.assertEqual(errs_out, [])
        res = engine.fetch_items(
            cleaned_out,
            lambda url, **_kw: (200, {}, json.dumps([_gh_issue(5, is_pr=True)]).encode('utf-8')),
        )
        self.assertEqual([item['key'] for item in res['items']], ['5'])

        # Invalid type rejected.
        cfg_bad = copy.deepcopy(fx.GITHUB)
        cfg_bad['list']['skip_if_present'] = 123
        _, errs_bad = schema.validate_connector(cfg_bad)
        self.assertTrue(any('skip_if_present' in e for e in errs_bad))


if __name__ == '__main__':
    unittest.main()
