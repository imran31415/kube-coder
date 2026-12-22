"""Evidence for a scan's findings: one entry per finding, one file per scan.

A finding is a claim about somebody's app; its evidence is what backs the
claim up. This module turns the findings a scan recorded into evidence
entries, each with an ID of its own, and packs them into the one compressed
file a person downloads and sends on.

Everything here is a pure function over plain data. Nothing reads a scan
record from disk, starts a thread or knows what produced a finding; the
manager in `scans.py` calls these and does the writing.

## The download

    report.md        the final report: summary first, then each entry
    evidence.json    every entry in one document, secrets removed
    manifest.json    which scan, SHA-256 of the two files above, what was
                     removed, what was cut

## Why an entry has an ID of its own

A report says "see EV-0003", and that has to mean the same finding next week.
So the ID is assigned once, the first time a finding is seen, kept in the scan
record, and never reused or renumbered, even when the finding is later revised
or disappears.

## Why secrets are removed here and not where findings are stored

The stored finding stays exactly what was reported. Removing secrets is a
decision about what leaves the server, so it is made on the way out, by one
function, for the screen and for the download alike. A finding often quotes
what the app answered, and that answer can hold a live session token.

Removal matches known shapes, so it can miss a secret in a shape nobody has
seen. The manifest and the report both say so, and say how many were removed,
never what they were.
"""

import hashlib
import io
import json
import re
import zipfile


# ── evidence IDs ───────────────────────────────────────────────────────────

_EVIDENCE_ID_RE = re.compile(r'^EV-(\d+)$')


def evidence_id(number):
    return f'EV-{number:04d}'


def assign_ids(findings, existing=None):
    """`{finding id: evidence ID}` for every finding, keeping what is assigned.

    New findings are numbered in the order they appear, starting after the
    highest number ever handed out, so an ID is never given to a second
    finding. An entry in `existing` for a finding that is gone stays: its
    number is spent.
    """
    ids = {k: v for k, v in (existing or {}).items()
           if isinstance(k, str) and isinstance(v, str)
           and _EVIDENCE_ID_RE.match(v)}
    highest = max((int(_EVIDENCE_ID_RE.match(v).group(1))
                   for v in ids.values()), default=0)
    for finding in findings or []:
        fid = finding.get('id') if isinstance(finding, dict) else None
        if isinstance(fid, str) and fid and fid not in ids:
            highest += 1
            ids[fid] = evidence_id(highest)
    return ids


# ── removing secrets ───────────────────────────────────────────────────────

REDACTED = '[redacted]'

#: Names whose value is a secret wherever they appear as `name: value` or
#: `name=value`: `password`, `access_token`, `client_secret`, `X-Api-Key`.
_SECRET_NAME = (r'[A-Za-z0-9_-]*(?:password|passwd|secret|token|api[_-]?key'
                r'|session(?:[_-]?id)?)')

#: `(kind, pattern)`, applied in this order. Each pattern has a `keep` group,
#: left as it is so the evidence still reads, and a `secret` group, replaced.
#: The order matters: the shapes that are secrets on sight (a header value, a
#: signed token, a key with a known prefix) go first, so the name-based rows
#: below only see what is left.
REDACTIONS = (
    # Authorization: Bearer <token>, in a header, a curl flag or a JSON map.
    ('authorization', re.compile(
        r'(?P<keep>(?:proxy-)?authorization["\']?\s*[:=]\s*["\']?'
        r'(?:(?:bearer|basic|token|digest|negotiate)\s+)?)'
        r'(?P<secret>[^\s"\'\\,;]+)', re.IGNORECASE)),
    # A bearer token quoted on its own, away from its header name.
    ('authorization', re.compile(
        r'(?P<keep>\bbearer\s+)(?P<secret>[A-Za-z0-9._~+/=-]{16,})',
        re.IGNORECASE)),
    # Cookie: and Set-Cookie: carry the session; the whole value goes.
    ('cookie', re.compile(
        r'(?P<keep>(?:set-)?cookie["\']?\s*:\s*["\']?)'
        r'(?P<secret>[^"\'\r\n]+)', re.IGNORECASE)),
    # curl -b 'sid=abc' / --cookie 'sid=abc': the same value as a flag.
    ('cookie', re.compile(
        r'(?P<keep>(?:\s-b|--cookie)\s+["\']?)(?P<secret>[^"\'\s]+=[^"\'\s]*)')),
    # A signed token (JWT): three dot-separated parts, the first two JSON.
    ('token', re.compile(
        r'(?P<keep>)(?P<secret>\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}'
        r'\.[A-Za-z0-9_-]*)')),
    # Keys with a prefix their issuer publishes.
    ('key', re.compile(
        r'(?P<keep>)(?P<secret>\b(?:sk-[A-Za-z0-9_-]{8,}'
        r'|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}'
        r'|xox[abprs]-[A-Za-z0-9-]{10,}))')),
    # "password": "hunter2"  /  token = 'abc'  — a quoted value after a
    # secret-sounding name, in JSON or in a script.
    ('named', re.compile(
        r'(?P<keep>["\']?\b' + _SECRET_NAME + r'["\']?\s*[:=]\s*(?P<q>["\']))'
        r'(?P<secret>(?:(?!(?P=q)).)+)(?=(?P=q))', re.IGNORECASE)),
    # password=hunter2 in a query string or a form body. Only up to the next
    # separator, and never a value that runs on into code (`token=r.json()`).
    ('named', re.compile(
        r'(?P<keep>(?<![\w-])' + _SECRET_NAME + r'=)'
        r'(?P<secret>[^\s&"\'<>;,()\[\]{}]+)(?=$|[\s&"\';,)])',
        re.IGNORECASE | re.MULTILINE)),
    # X-Api-Key: abc, X-Auth-Token: abc — a custom header named for a secret.
    ('named', re.compile(
        r'(?P<keep>\bx-[A-Za-z0-9-]*(?:token|key|secret|auth)[A-Za-z0-9-]*'
        r'\s*:\s*)(?P<secret>[^\s"\']+)', re.IGNORECASE)),
)

#: Kinds whose value must also LOOK like a credential before it is removed.
#: "Broken authorization: users can read other baskets" is a finding's title,
#: not a header, and a word of plain English is not a token.
_SHAPE_CHECKED = ('authorization',)
_CREDENTIAL_CHARS_RE = re.compile(r'[0-9=._~+/-]')


def _looks_like_credential(value):
    return len(value) >= 8 and (len(value) >= 20
                                or bool(_CREDENTIAL_CHARS_RE.search(value)))


#: A value that stands in for a secret rather than being one: `$TOKEN`,
#: `${TOKEN}`, `{token}`, `<token>`, `%s`. Left alone, so a reproduction
#: script keeps the placeholder its reader has to fill in.
_PLACEHOLDER_RE = re.compile(r'^(?:\$|\{|<|%[sd]|\[redacted\])')


def redact_text(text, known=None):
    """`(text without secrets, {kind: how many were removed})`.

    `known` removes a secret by its exact value (the workspace's own model
    key). The caller holds that value; this module never does.
    """
    counts = {}
    if not isinstance(text, str) or not text:
        return text, counts
    if known is not None:
        cleaned = known(text)
        removed = cleaned.count(REDACTED) - text.count(REDACTED)
        if removed > 0:
            counts['saved_key'] = removed
        text = cleaned

    for kind, pattern in REDACTIONS:
        def replace(match, kind=kind):
            secret = match.group('secret')
            if _PLACEHOLDER_RE.match(secret):
                return match.group(0)
            if kind in _SHAPE_CHECKED and not _looks_like_credential(secret):
                return match.group(0)
            counts[kind] = counts.get(kind, 0) + 1
            return match.group('keep') + REDACTED

        text = pattern.sub(replace, text)
    return text, counts


#: Never rewritten: identity, and the two fields everything is ordered by.
_NOT_REDACTED = ('id', 'severity', 'timestamp')


def redact_finding(finding, known=None):
    """`(a copy of the finding without secrets, {kind: count})`.

    Walks every string in the finding, however deeply it is nested, because a
    field this module has never heard of can quote a response too.
    """
    counts = {}

    def walk(value):
        if isinstance(value, str):
            cleaned, found = redact_text(value, known)
            for kind, n in found.items():
                counts[kind] = counts.get(kind, 0) + n
            return cleaned
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        return value

    cleaned = {k: (v if k in _NOT_REDACTED else walk(v))
               for k, v in (finding or {}).items()}
    return cleaned, counts


# ── one entry ──────────────────────────────────────────────────────────────

#: `(entry field, finding field)`. What a finding calls its parts, mapped
#: onto the questions a reader asks. Anything a finding carries that is not
#: named here or in `_REPRODUCE_FIELDS` is kept under `more`, never dropped.
ENTRY_FIELDS = (
    ('title', 'title'),
    ('severity', 'severity'),
    ('found_at', 'timestamp'),
    ('endpoint', 'endpoint'),
    ('method', 'method'),
    ('cvss', 'cvss'),
    ('cwe', 'cwe'),
    ('cve', 'cve'),
    ('what_it_is', 'description'),
    ('why_it_matters', 'impact'),
    ('what_happened', 'evidence'),
    ('how_to_fix', 'remediation_steps'),
)
_REPRODUCE_FIELDS = ('poc_description', 'poc_script_code')

_FENCE_RE = re.compile(
    r'^\s*(?P<fence>`{3,}|~{3,})(?P<lang>[\w+#.-]*)[ \t]*\r?\n'
    r'(?P<code>.*?)\r?\n?(?P=fence)\s*$', re.DOTALL)


def unfence(text):
    """`(language, code)` for a script, without the code fence around it.

    A model usually wraps a script in a Markdown fence. Shown or saved as it
    is, the fence becomes part of the script and breaks it when pasted.
    """
    text = text if isinstance(text, str) else ''
    match = _FENCE_RE.match(text)
    if not match:
        return '', text.strip()
    return match.group('lang').lower(), match.group('code')


def entry(finding, ev_id):
    """One evidence entry, from a finding whose secrets are already removed.

    `request` and `response` are there and empty: the raw exchange is not
    recorded yet, and having the place for it means adding it later changes
    nothing for whoever reads this file.
    """
    finding = finding or {}
    out = {'id': ev_id, 'finding_id': finding.get('id')}
    used = {'id', *_REPRODUCE_FIELDS}
    for slot, key in ENTRY_FIELDS:
        used.add(key)
        out[slot] = finding.get(key)
    language, script = unfence(finding.get('poc_script_code'))
    out['reproduce'] = {
        'steps': finding.get('poc_description'),
        'script': script or None,
        'language': language,
    }
    out['request'] = None
    out['response'] = None
    out['more'] = {k: v for k, v in finding.items()
                   if k not in used and v not in (None, '')}
    return out


#: The most one entry may weigh once written as JSON. An entry past this is a
#: runaway, and one runaway must not make the whole download unusable.
MAX_ENTRY_BYTES = 5 * 1024 * 1024
#: Nothing is cut below this, so a cut always leaves something worth reading.
_MIN_KEPT_CHARS = 2000
#: How a cut text ends, so nobody reads half a script as the whole of it.
CUT_MARK = '\n[cut: the rest was too long to keep]'


def _entry_bytes(item):
    return len(json.dumps(item, ensure_ascii=False, default=str)
               .encode('utf-8'))


def _string_leaves(value, path=()):
    """Every string inside an entry, as `(path, text)`."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, inner in value.items():
            yield from _string_leaves(inner, path + (key,))
    elif isinstance(value, list):
        for index, inner in enumerate(value):
            yield from _string_leaves(inner, path + (index,))


def cap_entry(item, limit=MAX_ENTRY_BYTES):
    """`(entry, [field that was cut, ...])`, the entry no heavier than `limit`.

    Halves the longest text until the entry fits, and ends each cut text by
    saying so. The identity fields are short and are never the longest.
    """
    cut = []
    while _entry_bytes(item) > limit:
        path, text = max(_string_leaves(item), key=lambda leaf: len(leaf[1]),
                         default=((), ''))
        if len(text) <= 2 * _MIN_KEPT_CHARS:
            break                       # nothing left that is worth cutting
        holder = item
        for step in path[:-1]:
            holder = holder[step]
        holder[path[-1]] = text[:len(text) // 2] + CUT_MARK
        name = '.'.join(str(step) for step in path)
        if name not in cut:
            cut.append(name)
    return item, cut


def entries(findings, ids, known=None, limit=MAX_ENTRY_BYTES):
    """`(entries, redactions, cut)` for a scan's findings, in the order given.

    `redactions` is `{evidence ID: {kind: count}}` and `cut` is
    `{evidence ID: [field, ...]}`; both list only entries something happened
    to, and neither ever holds a removed value.
    """
    out, redactions, cut = [], {}, {}
    for finding in findings or []:
        ev_id = (ids or {}).get(finding.get('id'))
        if not ev_id:
            continue
        cleaned, removed = redact_finding(finding, known)
        item, fields = cap_entry(entry(cleaned, ev_id), limit)
        out.append(item)
        if removed:
            redactions[ev_id] = removed
        if fields:
            cut[ev_id] = fields
    return out, redactions, cut


# ── the file ───────────────────────────────────────────────────────────────

REPORT_NAME = 'report.md'
EVIDENCE_NAME = 'evidence.json'
MANIFEST_NAME = 'manifest.json'

#: Bumped when the layout of the download changes in a way a reader of
#: `evidence.json` would have to know about.
FORMAT_VERSION = 1

SHARE_NOTE = ('Secrets such as tokens, cookies and passwords were removed '
              'automatically. That can miss one, so read this before you '
              'share it.')

#: The date every file in the download carries. Fixed, so the same evidence
#: always packs to the same bytes.
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)


class BundleError(Exception):
    """The download could not be built. `stage` says how far it got, for the
    server log; the person asking is told only that it failed."""

    def __init__(self, stage):
        super().__init__(f'the scan download could not be built ({stage})')
        self.stage = stage


def _json_bytes(document):
    return (json.dumps(document, ensure_ascii=False, indent=2, default=str)
            + '\n').encode('utf-8')


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def build_zip(files):
    """Pack `[(name, bytes), ...]`, in that order, into one zip.

    Same input, same bytes: a fixed date and fixed permissions on every
    member, so a file built twice from the same evidence is identical.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in files:
            info = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3              # the same on every platform
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
    return buffer.getvalue()


class Bundle:
    """A built download: the zip, and the two things read back out of it."""

    def __init__(self, data, report, manifest):
        self.data = data            # the zip, as bytes
        self.report = report        # report.md, as text
        self.manifest = manifest


def bundle(about, items, redactions, cut, report):
    """Build the download for one scan.

    `about` is what the manifest says about the scan (its id, app, times,
    what ran it): plain values the caller picked, so this module needs no
    knowledge of a scan record. The hashes are of the two content files, the
    part of a download that must not change once recorded.
    """
    report_bytes = report.encode('utf-8')
    evidence_bytes = _json_bytes({
        'format': FORMAT_VERSION,
        'scan_id': about.get('scan_id'),
        'entries': items,
    })
    manifest = dict(about)
    manifest.update({
        'format': FORMAT_VERSION,
        'entries': len(items),
        'files': {
            REPORT_NAME: {'sha256': sha256(report_bytes),
                          'bytes': len(report_bytes)},
            EVIDENCE_NAME: {'sha256': sha256(evidence_bytes),
                            'bytes': len(evidence_bytes)},
        },
        'redactions': redactions,
        'cut': cut,
        'note': SHARE_NOTE,
    })
    data = build_zip([(REPORT_NAME, report_bytes),
                      (EVIDENCE_NAME, evidence_bytes),
                      (MANIFEST_NAME, _json_bytes(manifest))])
    return Bundle(data, report, manifest)


_SLUG_RE = re.compile(r'[^a-z0-9]+')


def file_stem(app_name):
    """A safe file name start from an app's name: "Juice Shop" -> juice-shop."""
    slug = _SLUG_RE.sub('-', (app_name or '').lower()).strip('-')[:40]
    return slug.strip('-') or 'app'
