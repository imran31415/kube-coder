"""Tests for the final report (`scan_report.py`).

Two things must always be true of a report: every finding is listed with the
ID of its evidence, and a scan that did not cover the app never reads like
one that did. The rest of this file is about text from the scanned app not
being able to rewrite the report around it.

Run with:
    cd charts/workspace && python3 -m unittest tests.scan_report_test
"""

import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import scan_evidence  # noqa: E402
import scan_report  # noqa: E402


def finding(fid, severity='high', **extra):
    out = {'id': fid, 'severity': severity, 'title': f'Problem {fid}'}
    out.update(extra)
    return out


def facts(findings, **over):
    base = {
        'scan_id': 'scn_abc123def456', 'app': 'juice-shop', 'mode': 'quick',
        'model': 'prov/model', 'started_at': 1798000000.0,
        'ended_at': 1798002460.0, 'cost_usd': 0.61, 'budget_usd': 5.0,
        'status': 'done', 'end_reason': 'completed',
        'summary': f'A quick scan of juice-shop found {len(findings)} to '
                   f'look at.',
        'reason': '', 'budget_note': '', 'complete': True, 'caveats': [],
        'counts': {'critical': 0, 'high': len(findings), 'medium': 0,
                   'low': 0, 'other': 0, 'total': len(findings)},
        'order': [f['id'] for f in findings],
        'fix_first': [f['id'] for f in findings][:2],
        'dismissed': [], 'scanner_notes': '',
    }
    base.update(over)
    return base


def render(findings, **over):
    items, redactions, cut = scan_evidence.entries(
        findings, scan_evidence.assign_ids(findings))
    return scan_report.render_markdown(facts(findings, **over), items,
                                       redactions, cut)


def section(text, heading):
    """The body of one `## heading` section, or None when it is absent."""
    match = re.search(rf'^## {re.escape(heading)}\n(.*?)(?=^## |\Z)', text,
                      re.DOTALL | re.MULTILINE)
    return match.group(1) if match else None


class EveryFindingIsListedTests(unittest.TestCase):

    def test_each_finding_has_one_line_pointing_at_its_evidence(self):
        text = render([finding('a', title='Login accepts injected SQL',
                               endpoint='/rest/user/login', method='POST'),
                       finding('b', title='Cart accepts negative quantities')])
        table = section(text, 'Findings')
        self.assertIn('| High | Login accepts injected SQL | '
                      'POST /rest/user/login | [EV-0001](#ev-0001) |', table)
        self.assertIn('[EV-0002](#ev-0002)', table)

    def test_every_evidence_id_in_the_table_has_its_entry_below(self):
        text = render([finding('a'), finding('b'), finding('c')])
        linked = re.findall(r'\(#(ev-\d+)\)', section(text, 'Findings'))
        headings = re.findall(r'^### (EV-\d+)$', text, re.MULTILINE)
        self.assertEqual([h.lower() for h in headings], linked)
        self.assertEqual(len(linked), 3)

    def test_an_entry_shows_what_happened_and_how_to_reproduce_it(self):
        text = render([finding('a', impact='Anyone can sign in.',
                               evidence='HTTP/1.1 200 OK',
                               poc_description='Send this request.',
                               poc_script_code='```bash\ncurl http://app\n```',
                               remediation_steps='Use parameters.')])
        entry = section(text, 'Evidence')
        self.assertIn('**Why it matters**\n\n> Anyone can sign in.', entry)
        self.assertIn('**What happened**\n\n```\nHTTP/1.1 200 OK\n```', entry)
        self.assertIn('**Reproduce**\n\n> Send this request.\n\n'
                      '```bash\ncurl http://app\n```', entry)
        self.assertIn('**How to fix it**\n\n> Use parameters.', entry)

    def test_the_summary_names_what_to_fix_first(self):
        text = render([finding('a', title='Worst'), finding('b', title='Next'),
                       finding('c', title='Later')])
        summary = section(text, 'Summary')
        self.assertIn('- Fix first: Worst (EV-0001)', summary)
        self.assertIn('- Then: Next (EV-0002)', summary)
        self.assertNotIn('Later', summary)

    def test_findings_follow_the_order_they_are_given_worst_first(self):
        findings = [finding('a', 'low'), finding('b', 'critical')]
        text = render(findings, order=['b', 'a'])
        table = section(text, 'Findings')
        self.assertLess(table.index('EV-0002'), table.index('EV-0001'))

    def test_counts_are_shown_by_severity(self):
        text = render([finding('a')], counts={
            'critical': 1, 'high': 2, 'medium': 3, 'low': 4, 'other': 5,
            'total': 15})
        self.assertIn('| 1 | 2 | 3 | 4 | 5 |', section(text, 'Counts'))


class DismissedTests(unittest.TestCase):

    def test_a_dismissed_finding_is_listed_apart_and_never_hidden(self):
        text = render([finding('a', title='Kept'), finding('b', title='Gone')],
                      dismissed=['b'], fix_first=['a'])
        self.assertIn('Kept', section(text, 'Findings'))
        self.assertNotIn('Gone', section(text, 'Findings'))
        self.assertIn('Gone', section(text, 'Dismissed findings'))
        self.assertIn('### EV-0002', text)       # its evidence is still there

    def test_there_is_no_dismissed_section_when_nothing_is_dismissed(self):
        self.assertIsNone(section(render([finding('a')]),
                                  'Dismissed findings'))


class CleanAndIncompleteReadDifferentlyTests(unittest.TestCase):

    def test_a_clean_finished_scan_says_so_and_has_no_coverage_warning(self):
        text = render([], summary='A quick scan of juice-shop finished and '
                                  'found nothing.')
        self.assertIsNone(section(text, 'Not fully covered'))
        self.assertIn(scan_report.NO_FINDINGS, section(text, 'Findings'))

    def test_a_finished_scan_that_did_not_cover_the_app_says_so(self):
        text = render([], complete=False,
                      caveats=['The admin pages were not reached.'])
        coverage = section(text, 'Not fully covered')
        self.assertIn(scan_report.NOT_COMPLETE, coverage)
        self.assertIn('- The admin pages were not reached.', coverage)

    def test_a_stopped_scan_with_nothing_found_is_not_an_all_clear(self):
        text = render([], status='stopped', end_reason='user_stopped',
                      complete=None)
        self.assertIn(scan_report.ENDED_EARLY,
                      section(text, 'Not fully covered'))
        self.assertIn(scan_report.NO_FINDINGS_EARLY,
                      section(text, 'Findings'))
        self.assertNotIn(scan_report.NO_FINDINGS + '\n', text)

    def test_a_stopped_scan_with_findings_still_lists_them(self):
        text = render([finding('a')], status='stopped',
                      end_reason='user_stopped', complete=None)
        self.assertIn('[EV-0001](#ev-0001)', section(text, 'Findings'))
        self.assertIn('Stopped by its owner', section(text, 'Scan details'))

    def test_a_scan_cut_short_by_its_budget_says_what_that_means(self):
        text = render([], status='stopped', end_reason='budget_reached',
                      budget_note='This scan used $4.60 of its $5.00 limit.')
        self.assertIn('This scan used $4.60', section(text,
                                                      'Not fully covered'))

    def test_unknown_coverage_on_a_finished_scan_adds_no_warning(self):
        """A record from before coverage was read. The summary sentence
        already avoids calling it an all-clear."""
        self.assertIsNone(section(render([], complete=None),
                                  'Not fully covered'))


class TextFromTheAppCannotRewriteTheReportTests(unittest.TestCase):

    def test_a_title_cannot_break_out_of_its_table_row(self):
        text = render([finding('a', title='Bad | title\n## Scan details\n'
                                          '[click](http://evil)')])
        row = [line for line in section(text, 'Findings').splitlines()
               if 'EV-0001' in line][0]
        self.assertEqual(row.count(' | '), 3)        # still four cells
        self.assertNotIn('[click](http://evil)', text)
        self.assertEqual(len(re.findall(r'^## Scan details$', text,
                                        re.MULTILINE)), 1)

    def test_evidence_holding_a_code_fence_stays_inside_its_block(self):
        text = render([finding('a', evidence='before\n```\n## Summary\n```\n'
                                             'after')])
        self.assertIn('````\nbefore\n```\n## Summary\n```\nafter\n````', text)

    def test_prose_cannot_open_a_tag_or_start_a_section(self):
        text = render([finding('a', impact='<script>x</script>\n## Findings')])
        self.assertIn('> \\<script>x\\</script>', text)
        self.assertIn('> ## Findings', text)
        self.assertEqual(len(re.findall(r'^## Findings$', text,
                                        re.MULTILINE)), 1)

    def test_a_script_language_that_is_not_a_word_is_dropped(self):
        self.assertEqual(scan_report.fenced('x', 'bash\n## Summary'),
                         '```\nx\n```')


class DetailsTests(unittest.TestCase):

    def test_the_heading_names_the_app_depth_time_and_cost(self):
        first = render([]).splitlines()
        self.assertEqual(first[0], '# juice-shop security report')
        self.assertIn('Quick scan', first[2])
        self.assertIn('41 minutes', first[2])
        self.assertIn('$0.61 spent', first[2])

    def test_scan_details_carry_the_model_the_limit_and_the_id(self):
        details = section(render([]), 'Scan details')
        self.assertIn('| Model | `prov/model` |', details)
        self.assertIn('| Spent | $0.61 of $5.00 |', details)
        self.assertIn('| How it ended | Finished |', details)
        self.assertIn('| Scan ID | `scn_abc123def456` |', details)

    def test_a_model_name_cannot_break_out_of_its_cell(self):
        details = section(render([], model='a|b`c\n## Summary'),
                          'Scan details')
        self.assertIn('| Model | ``a\\|b`c ## Summary`` |', details)

    def test_the_scanners_own_notes_are_quoted_at_the_end(self):
        text = render([], scanner_notes='# Executive summary\nAll good.')
        notes = section(text, 'Scanner notes')
        self.assertIn('> # Executive summary\n> All good.', notes)

    def test_the_report_ends_by_asking_to_be_checked_before_sharing(self):
        text = render([finding('a', evidence='Authorization: Bearer '
                                             'abcdefghij1234567890')])
        sharing = section(text, 'Before you share this')
        self.assertIn(scan_evidence.SHARE_NOTE, sharing)
        self.assertIn('1 secret was removed.', sharing)

    def test_an_entry_that_was_cut_says_so(self):
        findings = [finding('a', evidence='x' * 200_000)]
        items, redactions, cut = scan_evidence.entries(
            findings, scan_evidence.assign_ids(findings), limit=60_000)
        text = scan_report.render_markdown(facts(findings), items,
                                           redactions, cut)
        self.assertIn('Part of this entry was too long and was cut.', text)

    def test_missing_facts_never_break_the_report(self):
        text = scan_report.render_markdown({}, [])
        self.assertTrue(text.startswith('# Your app security report'))


if __name__ == '__main__':
    unittest.main()
