"""Tests for evidence entries and the scan download (`scan_evidence.py`).

The promises this file pins down are the ones a person relies on when they
send the download to someone else: an evidence ID never moves to another
finding, a secret quoted in a finding is not in the file, the same scan
always packs to the same bytes, and nothing a finding said is dropped.

Run with:
    cd charts/workspace && python3 -m unittest tests.scan_evidence_test
"""

import io
import json
import os
import sys
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import scan_evidence as ev  # noqa: E402

#: Made up for this file. Shaped like a real signed token, signed by nothing.
PLANTED_TOKEN = ('eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJwbGFudGVkLXRlc3QifQ'
                 '.cGxhbnRlZC1zaWduYXR1cmU')


def finding(fid, severity='high', **extra):
    out = {'id': fid, 'severity': severity, 'title': f'Problem {fid}'}
    out.update(extra)
    return out


def unzip(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


class EvidenceIdTests(unittest.TestCase):

    def test_findings_are_numbered_in_the_order_they_are_seen(self):
        ids = ev.assign_ids([finding('a'), finding('b')])
        self.assertEqual(ids, {'a': 'EV-0001', 'b': 'EV-0002'})

    def test_a_finding_keeps_its_id_when_more_arrive_or_the_order_changes(self):
        first = ev.assign_ids([finding('a'), finding('b')])
        later = ev.assign_ids([finding('c'), finding('b'), finding('a')],
                              first)
        self.assertEqual(later['a'], 'EV-0001')
        self.assertEqual(later['b'], 'EV-0002')
        self.assertEqual(later['c'], 'EV-0003')

    def test_a_revised_finding_keeps_its_id(self):
        first = ev.assign_ids([finding('a', severity='low')])
        later = ev.assign_ids([finding('a', severity='critical',
                                       evidence='more')], first)
        self.assertEqual(later, first)

    def test_a_number_is_never_reused_after_a_finding_disappears(self):
        first = ev.assign_ids([finding('a'), finding('b')])
        later = ev.assign_ids([finding('a'), finding('c')], first)
        self.assertEqual(later['c'], 'EV-0003')
        self.assertEqual(later['b'], 'EV-0002')

    def test_a_damaged_saved_map_is_ignored_rather_than_trusted(self):
        ids = ev.assign_ids([finding('a')], {'x': 'not-an-id', 'y': 7})
        self.assertEqual(ids, {'a': 'EV-0001'})

    def test_entries_without_an_id_get_none(self):
        self.assertEqual(ev.assign_ids([{'title': 'no id'}, 'junk', None]), {})


class RedactionTests(unittest.TestCase):

    def clean(self, text):
        return ev.redact_text(text)[0]

    def test_a_bearer_token_is_removed_and_its_header_kept(self):
        out, counts = ev.redact_text(f'Authorization: Bearer {PLANTED_TOKEN}')
        self.assertEqual(out, 'Authorization: Bearer [redacted]')
        self.assertEqual(counts, {'authorization': 1})

    def test_basic_credentials_are_removed(self):
        self.assertEqual(self.clean('Authorization: Basic YWRtaW46YWRtaW4='),
                         'Authorization: Basic [redacted]')

    def test_cookies_are_removed_whole(self):
        self.assertEqual(self.clean('Cookie: session=abc123; theme=dark'),
                         'Cookie: [redacted]')
        self.assertEqual(self.clean('Set-Cookie: sid=s%3Aabc; Path=/'),
                         'Set-Cookie: [redacted]')
        self.assertEqual(self.clean("curl -b 'sid=abc123' http://app"),
                         "curl -b '[redacted]' http://app")

    def test_a_signed_token_is_removed_wherever_it_sits(self):
        body = '{"authentication":{"token":"%s","umail":"a@b.c"}}' % PLANTED_TOKEN
        out = self.clean(body)
        self.assertNotIn(PLANTED_TOKEN, out)
        self.assertIn('"umail":"a@b.c"', out)

    def test_provider_style_keys_are_removed(self):
        self.assertEqual(self.clean('leaked sk-abcdef1234567890 in a page'),
                         'leaked [redacted] in a page')

    def test_a_password_is_removed_in_json_in_a_form_and_in_a_script(self):
        self.assertEqual(self.clean('{"email":"a@b.c","password":"hunter2"}'),
                         '{"email":"a@b.c","password":"[redacted]"}')
        self.assertEqual(self.clean('user=a&password=hunter2&next=/'),
                         'user=a&password=[redacted]&next=/')
        self.assertEqual(self.clean("password = 's3cret!'"),
                         "password = '[redacted]'")

    def test_a_secret_named_header_is_removed(self):
        self.assertEqual(self.clean('X-Api-Key: 9f8a7b6c5d4e'),
                         'X-Api-Key: [redacted]')

    def test_the_attack_itself_is_never_removed(self):
        """The payload is the evidence. Removing it would leave a finding
        nobody can check."""
        for text in ('{"email":"\' OR 1=1--","quantity":-100}',
                     'GET /rest/unknown HTTP/1.1',
                     'attempt 200  HTTP/1.1 401',
                     'at /app/build/routes/angular.js:38'):
            self.assertEqual(self.clean(text), text)

    def test_a_placeholder_is_left_for_the_reader_to_fill_in(self):
        for text in ('curl -H "Authorization: Bearer $TOKEN" http://app',
                     "headers = {'Authorization': f'Bearer {token}'}",
                     '-d "email=a@b.c&password=$i"',
                     'Authorization: Bearer <your token>'):
            self.assertEqual(self.clean(text), text)

    def test_plain_english_about_secrets_is_left_alone(self):
        for text in ('Broken Authorization: users can read other baskets',
                     'The session token is not rotated after login.',
                     'token = r.json()["authentication"]["token"]'):
            self.assertEqual(self.clean(text), text)

    def test_the_workspaces_own_key_is_removed_by_exact_value(self):
        known = lambda text: text.replace('zz-own-key-123', '[redacted]')
        out, counts = ev.redact_text('sent zz-own-key-123 twice: '
                                     'zz-own-key-123', known)
        self.assertNotIn('zz-own-key-123', out)
        self.assertEqual(counts, {'saved_key': 2})

    def test_text_already_redacted_is_not_counted_again(self):
        once, _ = ev.redact_text(f'Authorization: Bearer {PLANTED_TOKEN}')
        again, counts = ev.redact_text(once)
        self.assertEqual(again, once)
        self.assertEqual(counts, {})

    def test_non_text_is_returned_as_it_is(self):
        self.assertEqual(ev.redact_text(None), (None, {}))
        self.assertEqual(ev.redact_text(9.8), (9.8, {}))


class RedactFindingTests(unittest.TestCase):

    def test_every_text_field_is_cleaned_however_deeply_nested(self):
        raw = finding('a', evidence=f'token {PLANTED_TOKEN}',
                      code_locations=[{'snippet': 'password = "hunter2"'}],
                      a_field_nobody_knows={'deep': [f'Cookie: s={PLANTED_TOKEN}']})
        cleaned, counts = ev.redact_finding(raw)
        self.assertNotIn(PLANTED_TOKEN, json.dumps(cleaned))
        self.assertNotIn('hunter2', json.dumps(cleaned))
        self.assertEqual(sum(counts.values()), 3)

    def test_the_stored_finding_is_not_changed(self):
        raw = finding('a', evidence=f'token {PLANTED_TOKEN}')
        before = json.dumps(raw)
        ev.redact_finding(raw)
        self.assertEqual(json.dumps(raw), before)

    def test_identity_and_severity_are_never_rewritten(self):
        raw = finding('token=abc', severity='high', cvss=9.8)
        cleaned, _ = ev.redact_finding(raw)
        self.assertEqual(cleaned['id'], 'token=abc')
        self.assertEqual(cleaned['severity'], 'high')
        self.assertEqual(cleaned['cvss'], 9.8)


class EntryTests(unittest.TestCase):

    def test_an_entry_answers_the_questions_a_reader_asks(self):
        item = ev.entry(finding(
            'a', 'critical', title='Login accepts injected SQL',
            endpoint='/rest/user/login', method='POST', cvss=9.8,
            cwe='CWE-89', description='what', impact='why',
            evidence='HTTP/1.1 200 OK', remediation_steps='fix',
            poc_description='send this', poc_script_code='curl http://app'),
            'EV-0001')
        self.assertEqual(item['id'], 'EV-0001')
        self.assertEqual(item['finding_id'], 'a')
        self.assertEqual(item['why_it_matters'], 'why')
        self.assertEqual(item['what_happened'], 'HTTP/1.1 200 OK')
        self.assertEqual(item['how_to_fix'], 'fix')
        self.assertEqual(item['reproduce'], {'steps': 'send this',
                                             'script': 'curl http://app',
                                             'language': ''})

    def test_the_raw_exchange_has_a_place_even_while_it_is_empty(self):
        item = ev.entry(finding('a'), 'EV-0001')
        self.assertIn('request', item)
        self.assertIn('response', item)
        self.assertIsNone(item['request'])

    def test_a_field_this_module_has_never_heard_of_is_kept(self):
        item = ev.entry(finding('a', confidence='high',
                                something_new={'x': 1}), 'EV-0001')
        self.assertEqual(item['more'], {'confidence': 'high',
                                        'something_new': {'x': 1}})

    def test_a_script_loses_the_code_fence_a_model_wrapped_it_in(self):
        self.assertEqual(ev.unfence('```bash\ncurl http://app\n```'),
                         ('bash', 'curl http://app'))
        self.assertEqual(ev.unfence('~~~\nline one\nline two\n~~~'),
                         ('', 'line one\nline two'))

    def test_a_script_with_no_fence_is_left_as_it_is(self):
        self.assertEqual(ev.unfence('curl http://app'),
                         ('', 'curl http://app'))
        self.assertEqual(ev.unfence(None), ('', ''))

    def test_a_fence_inside_a_script_is_not_mistaken_for_its_wrapper(self):
        text = 'echo start\n```\nnot a wrapper\n```\necho end'
        self.assertEqual(ev.unfence(text), ('', text))


class CapTests(unittest.TestCase):

    def test_an_ordinary_entry_is_not_touched(self):
        item = ev.entry(finding('a', evidence='short'), 'EV-0001')
        capped, cut = ev.cap_entry(item)
        self.assertEqual(cut, [])
        self.assertEqual(capped['what_happened'], 'short')

    def test_a_runaway_entry_is_cut_to_fit_and_says_so(self):
        item = ev.entry(finding('a', evidence='x' * 200_000,
                                poc_script_code='y' * 50_000), 'EV-0001')
        capped, cut = ev.cap_entry(item, limit=60_000)
        self.assertLessEqual(
            len(json.dumps(capped).encode()), 60_000)
        self.assertIn('what_happened', cut)
        self.assertTrue(capped['what_happened'].endswith(ev.CUT_MARK))
        self.assertEqual(capped['id'], 'EV-0001')

    def test_cutting_always_ends_even_when_it_cannot_fit(self):
        item = ev.entry(finding('a', evidence='x' * 3000), 'EV-0001')
        capped, cut = ev.cap_entry(item, limit=10)
        self.assertEqual(cut, [])           # nothing left worth cutting
        self.assertEqual(len(capped['what_happened']), 3000)


class EntriesTests(unittest.TestCase):

    def test_what_was_removed_is_counted_per_entry_and_never_quoted(self):
        findings = [finding('a', evidence=f'Authorization: Bearer {PLANTED_TOKEN}'),
                    finding('b', evidence='nothing secret here')]
        items, redactions, cut = ev.entries(findings, ev.assign_ids(findings))
        self.assertEqual([i['id'] for i in items], ['EV-0001', 'EV-0002'])
        self.assertEqual(redactions, {'EV-0001': {'authorization': 1}})
        self.assertEqual(cut, {})
        self.assertNotIn(PLANTED_TOKEN, json.dumps(redactions))

    def test_a_finding_with_no_id_assigned_is_left_out(self):
        items, _, _ = ev.entries([finding('a'), finding('b')],
                                 {'a': 'EV-0001'})
        self.assertEqual([i['finding_id'] for i in items], ['a'])


class BundleTests(unittest.TestCase):

    ABOUT = {'scan_id': 'scn_abc123def456', 'app': 'juice-shop',
             'status': 'done', 'started_at': 1000.0, 'ended_at': 3460.0}

    def build(self, findings, report='# report\n'):
        items, redactions, cut = ev.entries(findings, ev.assign_ids(findings))
        return ev.bundle(dict(self.ABOUT), items, redactions, cut, report)

    def test_the_download_holds_exactly_three_files(self):
        files = unzip(self.build([finding('a')]).data)
        self.assertEqual(list(files), ['report.md', 'evidence.json',
                                       'manifest.json'])

    def test_every_finding_has_an_entry_in_the_evidence_file(self):
        files = unzip(self.build([finding('a'), finding('b')]).data)
        document = json.loads(files['evidence.json'])
        self.assertEqual([e['id'] for e in document['entries']],
                         ['EV-0001', 'EV-0002'])
        self.assertEqual(document['scan_id'], 'scn_abc123def456')

    def test_a_planted_token_is_nowhere_in_the_download(self):
        """The acceptance test: unzip everything and search the bytes."""
        built = self.build([finding(
            'a', evidence=f'HTTP/1.1 200 OK\n{{"token":"{PLANTED_TOKEN}"}}',
            poc_script_code=f'curl -H "Authorization: Bearer {PLANTED_TOKEN}" x',
            impact=f'Cookie: sid={PLANTED_TOKEN}')])
        for name, data in unzip(built.data).items():
            self.assertNotIn(PLANTED_TOKEN.encode(), data, name)
        self.assertNotIn(PLANTED_TOKEN.encode(), built.data)

    def test_the_manifest_hashes_match_the_files_beside_it(self):
        files = unzip(self.build([finding('a')]).data)
        manifest = json.loads(files['manifest.json'])
        for name in ('report.md', 'evidence.json'):
            self.assertEqual(manifest['files'][name]['sha256'],
                             ev.sha256(files[name]))
            self.assertEqual(manifest['files'][name]['bytes'],
                             len(files[name]))

    def test_the_manifest_says_which_scan_and_what_was_removed(self):
        built = self.build([finding(
            'a', evidence=f'Authorization: Bearer {PLANTED_TOKEN}')])
        manifest = built.manifest
        self.assertEqual(manifest['scan_id'], 'scn_abc123def456')
        self.assertEqual(manifest['app'], 'juice-shop')
        self.assertEqual(manifest['entries'], 1)
        self.assertEqual(manifest['redactions'],
                         {'EV-0001': {'authorization': 1}})
        self.assertIn('read this before you share', manifest['note'])

    def test_the_same_scan_always_packs_to_the_same_bytes(self):
        findings = [finding('a', evidence='HTTP/1.1 200 OK'), finding('b')]
        self.assertEqual(self.build(findings).data, self.build(findings).data)

    def test_different_evidence_gives_a_different_hash(self):
        one = self.build([finding('a', evidence='one')]).manifest
        two = self.build([finding('a', evidence='two')]).manifest
        self.assertNotEqual(one['files']['evidence.json']['sha256'],
                            two['files']['evidence.json']['sha256'])

    def test_a_scan_with_no_findings_still_gets_a_report(self):
        files = unzip(self.build([], report='# clean\n').data)
        self.assertEqual(files['report.md'], b'# clean\n')
        self.assertEqual(json.loads(files['evidence.json'])['entries'], [])


class FileNameTests(unittest.TestCase):

    def test_an_app_name_becomes_a_safe_file_name(self):
        self.assertEqual(ev.file_stem('Juice Shop'), 'juice-shop')
        self.assertEqual(ev.file_stem('../../etc/passwd'), 'etc-passwd')
        self.assertEqual(ev.file_stem('a"b\r\nc'), 'a-b-c')

    def test_a_name_with_nothing_usable_still_gives_a_file_name(self):
        self.assertEqual(ev.file_stem(''), 'app')
        self.assertEqual(ev.file_stem(None), 'app')
        self.assertEqual(ev.file_stem('日本語'), 'app')


if __name__ == '__main__':
    unittest.main()
