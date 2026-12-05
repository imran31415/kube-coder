"""Who may create a workspace (#963): the decision table, its boundaries and
its failure modes. No cluster or GitHub: signup_test.MemoryStore and a fake
directory behind the backend's lookup."""
import datetime
import os
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import signup_access
from signup_access import DAY, Access, Policy
from signup_allowlist import BLOCKLIST_RECORD, WAITLIST_RECORD, Allowlist, Blocklist, Waitlist
from signup_errors import SignupError
from signup_allowlist_test import Clock, FailingStore
from signup_test import MemoryStore

NOW = datetime.datetime(2027, 1, 10, 12, 0, tzinfo=datetime.timezone.utc).timestamp()
OLD = '2015-01-01T00:00:00Z'
AUTO = Policy(auto_approve=True, min_age_days=0, seats=2, waitlist=True)


class AccessTest(unittest.TestCase):
    def setUp(self):
        self.store, self.clock = MemoryStore(), Clock()
        self.created = {}   # GitHub id -> created_at; missing means OLD
        self.backend = Mock()
        self.backend.lookup.side_effect = self.lookup

    def lookup(self, login):
        github_id = login[1:]   # logins are 'u<id>'
        return {'id': int(github_id), 'login': login, 'type': 'User',
                'created_at': self.created.get(github_id, OLD)}

    def access(self, policy=Policy(), seed=(), store=None):
        store = store or self.store
        return Access(store, Allowlist(store, seed, clock=self.clock), Blocklist(store, clock=self.clock),
                      Waitlist(store, max_entries=policy.waitlist_max, clock=self.clock),
                      self.backend, policy, clock=self.clock, now=lambda: NOW)

    def record(self, owner, stage='ready'):
        self.store.save('owner-' + owner, {'owner': owner, 'stage': stage, 'login': 'u' + owner})

    def stored_list(self, record, ids):
        """Write a list directly; `ids` is [(id, addedAt)] so join order is exact."""
        current = self.store.get(record) or {}
        self.store.save(record, {'_version': current.get('_version'),
                                 'entries': {gid: {'login': 'u' + gid, 'addedBy': 'self', 'addedAt': at, 'note': ''}
                                             for gid, at in ids}})

    def decide(self, access, owner, fresh=True):
        return access.decide(owner, 'u' + owner, fresh=fresh)

    # ----- order of checks -----

    def test_blocked_beats_the_allowlist_and_free_seats(self):
        access = self.access(AUTO, seed={'7'})
        self.stored_list(BLOCKLIST_RECORD, [('7', 1)])
        self.assertEqual(self.decide(access, '7'), {'state': 'blocked'})
        self.backend.lookup.assert_not_called()

    def test_allowlisted_needs_no_seat_even_when_every_seat_is_taken(self):
        access = self.access(AUTO, seed={'7'})
        self.record('1'), self.record('2')
        self.assertEqual(self.decide(access, '7'), {'state': 'allowed', 'via': 'allowlist'})

    def test_everything_off_is_closed_without_asking_github_or_listing_records(self):
        store = Mock(wraps=self.store)
        access = self.access(Policy(), store=store)
        self.stored_list(WAITLIST_RECORD, [('5', 1)])
        self.assertEqual(self.decide(access, '5'), {'state': 'closed'})
        self.backend.lookup.assert_not_called()
        store.operations.assert_not_called()

    def test_a_live_record_keeps_its_seat_but_a_deleted_one_needs_a_new_one(self):
        access = self.access(Policy(auto_approve=True, seats=1, waitlist=False))
        self.record('5')
        self.assertEqual(self.decide(access, '5'), {'state': 'allowed', 'via': 'record'})
        self.record('9')   # over the cap now: still nobody loses a live workspace
        self.assertEqual(self.decide(access, '9')['state'], 'allowed')
        record = self.store.get('owner-5')
        record['stage'] = 'deleted'
        self.store.save('owner-5', record)
        self.assertEqual(self.decide(access, '5'), {'state': 'full'})

    def test_a_live_record_does_not_override_a_console_removal_when_auto_is_off(self):
        access = self.access(Policy(waitlist=True))
        self.record('5')
        self.assertEqual(self.decide(access, '5'), {'state': 'joinable'})

    # ----- account age -----

    def test_account_age_boundary_and_the_date_shown(self):
        access = self.access(Policy(auto_approve=True, min_age_days=30, seats=5))
        self.created['5'] = datetime.datetime.fromtimestamp(NOW - 30 * DAY, datetime.timezone.utc).isoformat()
        self.assertEqual(self.decide(access, '5')['state'], 'allowed')
        self.created['6'] = datetime.datetime.fromtimestamp(NOW - 30 * DAY + 1, datetime.timezone.utc).isoformat()
        # 1 s too young at noon on 10 Jan: they can sign up from the next whole day.
        self.assertEqual(self.decide(access, '6'), {'state': 'too_new', 'availableOn': '2027-01-11'})

    def test_no_age_rule_means_no_github_call(self):
        access = self.access(Policy(auto_approve=True, min_age_days=0, seats=5))
        self.assertEqual(self.decide(access, '5')['state'], 'allowed')
        self.backend.lookup.assert_not_called()

    def test_account_age_is_asked_once_per_account(self):
        access = self.access(Policy(auto_approve=True, min_age_days=30, seats=5))
        for _ in range(3):
            self.decide(access, '5')
        self.assertEqual(self.backend.lookup.call_count, 1)

    def test_lookup_failures_fail_closed_and_are_not_cached(self):
        access = self.access(Policy(auto_approve=True, min_age_days=30, seats=5))
        cases = ((SignupError('github_unavailable'), 'github_unavailable'),
                 ({'id': 999, 'login': 'u5', 'created_at': OLD}, 'forbidden'),
                 ({'id': 5, 'login': 'u5'}, 'github_unavailable'),
                 ({'id': 5, 'login': 'u5', 'created_at': 'yesterday'}, 'github_unavailable'))
        for answer, code in cases:
            with self.subTest(code=code, answer=answer):
                self.backend.lookup.side_effect = [answer] if isinstance(answer, Exception) else None
                self.backend.lookup.return_value = answer
                with self.assertRaises(SignupError) as raised:
                    self.decide(access, '5')
                self.assertEqual(raised.exception.code, code)
        self.backend.lookup.side_effect = self.lookup
        self.assertEqual(self.decide(access, '5')['state'], 'allowed')   # nothing bad was cached

    def test_the_account_age_cache_is_bounded(self):
        access = self.access(Policy(auto_approve=True, min_age_days=30, seats=500))
        with patch.object(signup_access, 'CREATED_CACHE_MAX', 3):
            for owner in ('1', '2', '3', '4'):
                self.decide(access, owner)
            self.assertLessEqual(len(access._created), 3)

    # ----- seats and the queue -----

    def test_free_seats_against_the_queue_length(self):
        access = self.access(Policy(auto_approve=True, seats=3, waitlist=True))
        self.record('1')                              # 2 free
        self.stored_list(WAITLIST_RECORD, [('8', 1)])  # 1 in line
        self.assertEqual(self.decide(access, '5'), {'state': 'allowed', 'via': 'seat'})
        self.stored_list(WAITLIST_RECORD, [('8', 1), ('9', 2)])   # free == queue length
        self.assertEqual(self.decide(access, '5'), {'state': 'joinable'})

    def test_queue_position_against_free_seats(self):
        access = self.access(Policy(auto_approve=True, seats=2, waitlist=True))
        self.stored_list(WAITLIST_RECORD, [('8', 1), ('9', 2), ('5', 3)])
        self.assertEqual(self.decide(access, '9'), {'state': 'allowed', 'via': 'seat', 'position': 2})
        self.assertEqual(self.decide(access, '5'), {'state': 'waitlisted', 'position': 3})

    def test_a_cap_below_the_seats_used_admits_only_the_allowlist(self):
        access = self.access(Policy(auto_approve=True, seats=1, waitlist=True), seed={'7'})
        self.record('1'), self.record('2')
        self.stored_list(WAITLIST_RECORD, [('8', 1)])
        self.assertEqual(self.decide(access, '8'), {'state': 'waitlisted', 'position': 1})
        self.assertEqual(self.decide(access, '5'), {'state': 'joinable'})
        self.assertEqual(self.decide(access, '7')['state'], 'allowed')

    def test_waitlist_off_means_full_not_joinable(self):
        access = self.access(Policy(auto_approve=True, seats=1, waitlist=False))
        self.record('1')
        self.assertEqual(self.decide(access, '5'), {'state': 'full'})

    def test_the_queue_skips_seat_holders_blocked_and_allowlisted_but_not_deleted(self):
        access = self.access(AUTO, seed={'7'})
        self.record('1'), self.record('2', 'deleted')
        self.stored_list(BLOCKLIST_RECORD, [('3', 1)])
        self.stored_list(WAITLIST_RECORD, [('1', 1), ('2', 2), ('3', 3), ('7', 4), ('11', 9), ('10', 9)])
        # Ties on addedAt are broken by the numeric id.
        self.assertEqual(access.queue(access.live_owners(fresh=True), fresh=True), ['2', '10', '11'])

    def test_manual_mode_shows_the_place_in_line_and_room_to_join(self):
        access = self.access(Policy(waitlist=True, waitlist_max=2))
        self.stored_list(WAITLIST_RECORD, [('8', 1)])
        self.assertEqual(self.decide(access, '8'), {'state': 'waitlisted', 'position': 1})
        self.assertEqual(self.decide(access, '5'), {'state': 'joinable'})
        self.stored_list(WAITLIST_RECORD, [('8', 1), ('9', 2)])
        self.assertEqual(self.decide(access, '5'), {'state': 'full'})
        self.backend.lookup.assert_not_called()   # no age rule without automatic approval

    def test_seat_holders_are_cached_but_fresh_reads_see_the_other_replica(self):
        access = self.access(Policy(auto_approve=True, seats=1, waitlist=True))
        self.assertEqual(self.decide(access, '5', fresh=False)['state'], 'allowed')
        self.record('1')   # the other replica just took the last seat
        self.assertEqual(self.decide(access, '5', fresh=False)['state'], 'allowed')   # page may lag
        self.assertEqual(self.decide(access, '5', fresh=True)['state'], 'joinable')   # creation never does

    # ----- require / join -----

    def test_require_maps_each_denial_to_its_error(self):
        policy = Policy(auto_approve=True, min_age_days=30, seats=1, waitlist=True, waitlist_max=1)
        access = self.access(policy)
        self.record('1')
        self.stored_list(BLOCKLIST_RECORD, [('2', 1)])
        self.created['3'] = datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc).isoformat()
        self.stored_list(WAITLIST_RECORD, [('4', 1)])
        for owner, code in (('2', 'signup_blocked'), ('3', 'account_too_new'),
                            ('4', 'signup_waitlisted'), ('5', 'signup_full')):
            with self.subTest(owner=owner), self.assertRaises(SignupError) as raised:
                access.require(owner, 'u' + owner)
            self.assertEqual(raised.exception.code, code)
        with self.assertRaises(SignupError) as raised:
            self.access(Policy()).require('5', 'u5')
        self.assertEqual(raised.exception.code, 'not_eligible')

    def test_join_puts_you_in_line_once(self):
        access = self.access(Policy(auto_approve=True, seats=1, waitlist=True))
        self.record('1')
        self.assertEqual(access.join('5', 'u5'), {'state': 'waitlisted', 'position': 1})
        self.assertEqual(access.join('5', 'u5'), {'state': 'waitlisted', 'position': 1})
        self.assertEqual(access.join('6', 'u6'), {'state': 'waitlisted', 'position': 2})
        entries = self.store.get(WAITLIST_RECORD)['entries']
        self.assertEqual((set(entries), entries['5']['addedBy']), ({'5', '6'}, 'self'))

    def test_join_when_already_allowed_writes_nothing(self):
        access = self.access(Policy(auto_approve=True, seats=5, waitlist=True))
        self.assertEqual(access.join('5', 'u5'), {'state': 'allowed', 'via': 'seat'})
        self.assertIsNone(self.store.get(WAITLIST_RECORD))

    def test_join_refusals(self):
        self.record('1')
        self.stored_list(BLOCKLIST_RECORD, [('2', 1)])
        self.created['3'] = datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc).isoformat()
        cases = ((Policy(auto_approve=True, min_age_days=1, seats=1, waitlist=True), '2', 'signup_blocked'),
                 (Policy(auto_approve=True, min_age_days=1, seats=1, waitlist=True), '3', 'account_too_new'),
                 (Policy(), '5', 'not_eligible'),
                 (Policy(auto_approve=True, seats=1, waitlist=False), '5', 'not_eligible'))
        for policy, owner, code in cases:
            with self.subTest(owner=owner, policy=policy), self.assertRaises(SignupError) as raised:
                self.access(policy).join(owner, 'u' + owner)
            self.assertEqual(raised.exception.code, code)

    def test_join_a_full_waitlist(self):
        access = self.access(Policy(waitlist=True, waitlist_max=1))
        access.join('5', 'u5')
        with self.assertRaises(SignupError) as raised:
            access.join('6', 'u6')
        self.assertEqual(raised.exception.code, 'waitlist_full')

    # ----- failures fail closed -----

    def test_store_outage_fails_closed(self):
        store = FailingStore()
        access = self.access(AUTO, store=store)
        store.down = True
        with self.assertRaises(SignupError) as raised:
            access.decide('5', 'u5', fresh=True)
        self.assertEqual(raised.exception.code, 'state_unavailable')

    def test_a_hand_broken_list_fails_closed(self):
        access = self.access(AUTO)
        for record in (WAITLIST_RECORD, BLOCKLIST_RECORD):
            with self.subTest(record=record):
                self.store.records.pop(record, None)
                self.store.save(record, {'entries': ['not', 'a', 'dict']})
                with self.assertRaises(SignupError) as raised:
                    self.decide(access, '5')
                self.assertEqual(raised.exception.code, 'state_unavailable')
                self.store.records.pop(record)

    # ----- the admin page's summary -----

    def test_summary_shows_rules_seats_queue_and_blocks(self):
        access = self.access(Policy(auto_approve=True, min_age_days=30, seats=2, waitlist=True, waitlist_max=50))
        self.record('1')
        self.stored_list(WAITLIST_RECORD, [('8', 1), ('9', 2)])
        self.stored_list(BLOCKLIST_RECORD, [('3', 5), ('4', 6)])
        summary = access.summary()
        self.assertEqual(summary['policy'], {'autoApprove': True, 'minAccountAgeDays': 30,
                                             'seats': {'used': 1, 'limit': 2}, 'waitlist': True,
                                             'waitlistLimit': 50})
        self.assertEqual([(w['githubId'], w['position'], w['seatHeld']) for w in summary['waitlist']],
                         [('8', 1, True), ('9', 2, False)])
        self.assertEqual([b['githubId'] for b in summary['blocked']], ['4', '3'])   # newest first

    def test_summary_with_automatic_approval_off_has_no_seat_limit(self):
        summary = self.access(Policy(waitlist=True)).summary()
        self.assertEqual(summary['policy']['seats'], {'used': 0, 'limit': None})


class PolicyFromEnvTest(unittest.TestCase):
    def test_defaults_are_everything_off(self):
        self.assertEqual(Policy.from_env({}), Policy())

    def test_reads_every_setting(self):
        env = {'SIGNUP_AUTO_APPROVE': 'true', 'SIGNUP_MIN_ACCOUNT_AGE_DAYS': '30', 'SIGNUP_SEATS': '50',
               'SIGNUP_WAITLIST': 'True', 'SIGNUP_WAITLIST_MAX_ENTRIES': '300'}
        self.assertEqual(Policy.from_env(env), Policy(True, 30, 50, True, 300))

    def test_bad_settings_stop_the_controller(self):
        for env in ({'SIGNUP_AUTO_APPROVE': 'yes'}, {'SIGNUP_SEATS': '-1'}, {'SIGNUP_SEATS': '100001'},
                    {'SIGNUP_MIN_ACCOUNT_AGE_DAYS': '3651'}, {'SIGNUP_WAITLIST_MAX_ENTRIES': '0'},
                    {'SIGNUP_WAITLIST_MAX_ENTRIES': '5001'}, {'SIGNUP_AUTO_APPROVE': 'true', 'SIGNUP_SEATS': '0'}):
            with self.subTest(env=env), self.assertRaises(ValueError):
                Policy.from_env(env)


if __name__ == '__main__':
    unittest.main()
