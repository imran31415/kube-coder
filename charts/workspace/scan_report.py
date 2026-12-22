"""The final report for a scan, as Markdown.

Built from the scan itself rather than written by a model, so two things are
always true of it: every finding is listed, and every finding points at its
evidence entry. It is the `report.md` inside the scan's download and the file
a chat is handed to read.

Pure: `render_markdown` takes the facts about a scan (see
`scans.report_facts`) and its evidence entries (see `scan_evidence.entries`)
and returns text. It reads no record and writes no file.

## Reading order

Summary and what to fix first, counts, what was not covered, one line per
finding, dismissed findings, scan details, then the evidence for each ID, the
scanner's own notes, and a line about checking before sharing.

## Text that came from the scanned app

A finding quotes what the app sent back, so its text can hold anything,
including Markdown written to look like part of this report. So no finding
text is ever placed in the document as it is: a title or an endpoint is
escaped onto one line, prose is quoted line by line with its angle brackets
escaped, and evidence and scripts sit inside a code fence longer than any
fence they contain.
"""

import re
import time

import scan_evidence

SEVERITIES = ('critical', 'high', 'medium', 'low')

#: How a scan ended, in a reader's words, keyed by the scan's end reason.
END_LABELS = {
    'completed': 'Finished',
    'user_stopped': 'Stopped by its owner',
    'budget_reached': 'Reached its spending limit',
    'provider_error': 'The AI model could not be used',
    'scanner_error': 'The scanner ran into a problem',
    'process_vanished': 'The scanner stopped unexpectedly',
    'workspace_restarted': 'The workspace restarted during the scan',
    'lost_track': 'The scan was stopped after an internal error',
}

ENDED_EARLY = ('This scan ended before it finished, so only part of the app '
               'was checked.')
NOT_COMPLETE = ('The scanner says it did not get through the whole app, so '
                'there may be more to find.')
NO_FINDINGS = 'No problems were recorded.'
NO_FINDINGS_EARLY = ('None were confirmed before the scan ended. A problem is '
                     'listed only once the scanner has proven it.')


# ── making text safe to place in the document ──────────────────────────────

_INLINE_SPECIALS_RE = re.compile(r'([\\`*_\[\]<>|~])')
_BACKTICK_RUN_RE = re.compile(r'`+')


def _text(value):
    """Anything a finding holds, as text. A number or a list is still shown."""
    if value is None:
        return ''
    return value if isinstance(value, str) else str(value)


def inline(value):
    """One line of plain text: no line breaks, no live Markdown."""
    flat = ' '.join(_text(value).split())
    return _INLINE_SPECIALS_RE.sub(r'\\\1', flat)


def code(value):
    """A short literal (an id, a model name) as a code span, readable as
    written whether or not the Markdown is rendered."""
    flat = ' '.join(_text(value).split()).replace('|', '\\|')
    longest = max((len(run) for run in _BACKTICK_RUN_RE.findall(flat)),
                  default=0)
    ticks = '`' * (longest + 1)
    return f'{ticks}{flat}{ticks}' if flat else ''


def quote(value):
    """Prose as a block quote. It keeps its own lists and emphasis, but a
    heading or a table inside it stays inside the quote, and no tag is live."""
    lines = _text(value).strip().replace('<', '\\<').splitlines()
    return '\n'.join(f'> {line}'.rstrip() for line in lines)


def fenced(value, language=''):
    """A code block whose fence is longer than any run of backticks inside."""
    body = _text(value).strip('\n')
    longest = max((len(run) for run in _BACKTICK_RUN_RE.findall(body)),
                  default=0)
    fence = '`' * max(3, longest + 1)
    language = language if re.fullmatch(r'[\w+#.-]{0,20}', language or '') \
        else ''
    return f'{fence}{language}\n{body}\n{fence}'


# ── small phrases ──────────────────────────────────────────────────────────

def _money(amount):
    return f'${float(amount or 0):.2f}'


def _duration(facts):
    start, end = facts.get('started_at'), facts.get('ended_at')
    if not start or not end:
        return ''
    minutes = max(0, int(end - start)) // 60
    if minutes < 1:
        return 'under a minute'
    if minutes < 60:
        return f'{minutes} minute{"" if minutes == 1 else "s"}'
    return f'{minutes // 60} h {minutes % 60} min'


def _date(timestamp):
    if not timestamp:
        return ''
    return time.strftime('%d %b %Y', time.gmtime(timestamp)).lstrip('0')


def _severity(item):
    value = _text(item.get('severity')).lower()
    return value.capitalize() if value in SEVERITIES else 'Unrated'


def where(item):
    """"POST /rest/user/login": the method joined to the endpoint, once."""
    endpoint = _text(item.get('endpoint')).strip()
    method = _text(item.get('method')).strip().upper()
    if method and endpoint and not endpoint.upper().startswith(method):
        return f'{method} {endpoint}'
    return endpoint or method


# ── sections ───────────────────────────────────────────────────────────────

def _summary(facts, by_finding):
    lines = ['## Summary', '', inline(facts.get('summary'))]
    if facts.get('reason'):
        lines += ['', inline(facts['reason'])]
    first = [by_finding[fid] for fid in facts.get('fix_first') or []
             if fid in by_finding]
    if first:
        lines.append('')
        for index, item in enumerate(first):
            lead = 'Fix first' if index == 0 else 'Then'
            lines.append(f'- {lead}: {inline(item.get("title"))} '
                         f'({item["id"]})')
    return lines


def _counts(facts):
    counts = facts.get('counts') or {}
    names = [*SEVERITIES, 'other']
    heads = ['Critical', 'High', 'Medium', 'Low', 'Unrated']
    return ['## Counts', '',
            '| ' + ' | '.join(heads) + ' |',
            '| ' + ' | '.join('---' for _ in heads) + ' |',
            '| ' + ' | '.join(str(counts.get(n, 0)) for n in names) + ' |']


def is_partial(facts):
    """Is this report an account of only part of the app?"""
    return (facts.get('status') != 'done'
            or facts.get('complete') is False
            or bool(facts.get('caveats')))


def _coverage(facts):
    if not is_partial(facts):
        return []
    lines = ['## Not fully covered', '']
    lines.append(ENDED_EARLY if facts.get('status') != 'done'
                 else NOT_COMPLETE)
    caveats = facts.get('caveats') or []
    if caveats:
        lines.append('')
        lines += [f'- {inline(c)}' for c in caveats]
    if facts.get('budget_note'):
        lines += ['', inline(facts['budget_note'])]
    return lines


def _finding_table(items):
    lines = ['| Severity | Finding | Where | Evidence |',
             '| --- | --- | --- | --- |']
    for item in items:
        lines.append(f'| {_severity(item)} | {inline(item.get("title"))} | '
                     f'{inline(where(item))} | '
                     f'[{item["id"]}](#{item["id"].lower()}) |')
    return lines


def _findings(facts, open_items):
    lines = ['## Findings', '']
    if open_items:
        return lines + _finding_table(open_items)
    lines.append(NO_FINDINGS if facts.get('status') == 'done'
                 else NO_FINDINGS_EARLY)
    return lines


def _dismissed(dismissed_items):
    if not dismissed_items:
        return []
    return ['## Dismissed findings', '',
            'Marked as not applying by the workspace owner. Their evidence '
            'is still below.', '', *_finding_table(dismissed_items)]


def _details(facts):
    spent = _money(facts.get('cost_usd'))
    if facts.get('budget_usd'):
        spent += f' of {_money(facts["budget_usd"])}'
    rows = [
        ('Depth', inline(_text(facts.get('mode')).capitalize())),
        ('Model', code(facts.get('model'))),
        ('Started', _date(facts.get('started_at'))),
        ('Took', _duration(facts)),
        ('Spent', spent),
        ('How it ended', END_LABELS.get(facts.get('end_reason'), '')),
        ('Scan ID', code(facts.get('scan_id'))),
    ]
    lines = ['## Scan details', '', '| | |', '| --- | --- |']
    lines += [f'| {name} | {value} |' for name, value in rows if value]
    return lines


def _entry(item, cut_fields):
    """The evidence for one ID. The heading is the bare ID, so the link from
    the findings table lands on it in any Markdown viewer."""
    facts = [_severity(item)]
    if where(item):
        facts.append(inline(where(item)))
    if item.get('cvss') not in (None, ''):
        facts.append(f'CVSS {inline(item["cvss"])}')
    if item.get('cwe'):
        facts.append(inline(item['cwe']))
    lines = [f'### {item["id"]}', '',
             f'**{inline(item.get("title")) or "Untitled finding"}**', '',
             ' · '.join(facts)]

    for label, key in (('What it is', 'what_it_is'),
                       ('Why it matters', 'why_it_matters')):
        if item.get(key):
            lines += ['', f'**{label}**', '', quote(item[key])]
    if item.get('what_happened'):
        lines += ['', '**What happened**', '', fenced(item['what_happened'])]
    reproduce = item.get('reproduce') or {}
    if reproduce.get('steps') or reproduce.get('script'):
        lines += ['', '**Reproduce**']
        if reproduce.get('steps'):
            lines += ['', quote(reproduce['steps'])]
        if reproduce.get('script'):
            lines += ['', fenced(reproduce['script'],
                                 reproduce.get('language') or '')]
    if item.get('how_to_fix'):
        lines += ['', '**How to fix it**', '', quote(item['how_to_fix'])]
    if cut_fields:
        lines += ['', 'Part of this entry was too long and was cut.']
    return lines


def _evidence(items, cut):
    if not items:
        return []
    lines = ['## Evidence']
    for item in items:
        lines += ['', *_entry(item, cut.get(item['id']))]
    return lines


def _scanner_notes(facts):
    notes = _text(facts.get('scanner_notes')).strip()
    if not notes:
        return []
    return ['## Scanner notes', '',
            'The scanner wrote this itself at the end of its run.', '',
            quote(notes)]


def _sharing(redactions):
    removed = sum(n for kinds in (redactions or {}).values()
                  for n in kinds.values())
    lines = ['## Before you share this', '', scan_evidence.SHARE_NOTE]
    if removed:
        lines += ['', f'{removed} secret{"" if removed == 1 else "s"} '
                      f'{"was" if removed == 1 else "were"} removed.']
    return lines


# ── the document ───────────────────────────────────────────────────────────

def render_markdown(facts, items, redactions=None, cut=None):
    """The whole report. `items` are evidence entries in any order; the
    report orders them by `facts['order']`, worst first."""
    facts = facts or {}
    by_finding = {item.get('finding_id'): item for item in items or []}
    ordered = [by_finding[fid] for fid in facts.get('order') or []
               if fid in by_finding]
    dismissed = set(facts.get('dismissed') or [])
    open_items = [i for i in ordered if i['finding_id'] not in dismissed]
    dismissed_items = [i for i in ordered if i['finding_id'] in dismissed]

    heading = [p for p in (
        f'{_text(facts.get("mode")).capitalize()} scan'
        if facts.get('mode') else '',
        _date(facts.get('started_at')),
        _duration(facts),
        f'{_money(facts.get("cost_usd"))} spent',
    ) if p]
    sections = [
        [f'# {inline(facts.get("app")) or "Your app"} security report', '',
         ' · '.join(heading)],
        _summary(facts, by_finding),
        _counts(facts),
        _coverage(facts),
        _findings(facts, open_items),
        _dismissed(dismissed_items),
        _details(facts),
        _evidence(ordered, cut or {}),
        _scanner_notes(facts),
        _sharing(redactions),
    ]
    return '\n\n'.join('\n'.join(s) for s in sections if s) + '\n'
