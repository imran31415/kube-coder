"""Who may create a workspace at public signup (#963).

One decision, `Access.decide`, from the stored lists (signup_allowlist.py), the
workspace records and the operator's policy. No HTTP and no Kubernetes types
here: provisioning.py asks `require` before creating, signup.py shows `decide`.

Order of checks (first match wins):
  1. block list                          -> blocked
  2. allowlist                           -> allowed (no seat needed, no cap)
  3. auto-approve on + a live record     -> allowed (already holds a seat)
  4. auto-approve off + waitlist off     -> closed
  5. auto-approve on + account too young -> too_new
  6. auto-approve off (waitlist on)      -> waitlisted / joinable / full
  7. auto-approve on                     -> allowed by seat, waitlisted, joinable or full

Eligibility is computed on read, so no background job promotes the queue: when
a seat frees up, the first person in line is allowed on their next check. The
seat cap is soft: creates landing in the same second can both pass.
"""
import datetime
import logging
import math
import threading
import time
from dataclasses import dataclass

from observability_logging import event
from signup_allowlist import WAITLIST_MAX
from signup_errors import SignupError

DAY = 86400
CACHE_SECONDS = 5.0
CREATED_CACHE_MAX = 10_000
# What `require` raises for each state that isn't `allowed`.
DENIALS = {'blocked': 'signup_blocked', 'too_new': 'account_too_new', 'closed': 'not_eligible',
           'waitlisted': 'signup_waitlisted', 'joinable': 'signup_full', 'full': 'signup_full'}


@dataclass(frozen=True)
class Policy:
    """The operator's signup rules (Helm `signup.autoApprove` / `signup.waitlist`)."""
    auto_approve: bool = False
    min_age_days: int = 0
    seats: int = 0
    waitlist: bool = False
    waitlist_max: int = WAITLIST_MAX

    @classmethod
    def from_env(cls, env):
        """Raises ValueError naming the bad setting; the controller refuses to start."""
        policy = cls(auto_approve=_flag(env, 'SIGNUP_AUTO_APPROVE'),
                     min_age_days=_number(env, 'SIGNUP_MIN_ACCOUNT_AGE_DAYS', 0, 0, 3650),
                     seats=_number(env, 'SIGNUP_SEATS', 0, 0, 100_000),
                     waitlist=_flag(env, 'SIGNUP_WAITLIST'),
                     waitlist_max=_number(env, 'SIGNUP_WAITLIST_MAX_ENTRIES', WAITLIST_MAX, 1, 5000))
        if policy.auto_approve and policy.seats < 1:
            raise ValueError('SIGNUP_SEATS must be at least 1 when SIGNUP_AUTO_APPROVE is on')
        return policy


def _flag(env, name):
    value = (env.get(name) or 'false').strip().lower()
    if value not in ('true', 'false'):
        raise ValueError(f'{name} must be true or false')
    return value == 'true'


def _number(env, name, default, low, high):
    raw = (env.get(name) or str(default)).strip()
    if not raw.isdigit() or not low <= int(raw) <= high:
        raise ValueError(f'{name} must be a whole number from {low} to {high}')
    return int(raw)


class Access:
    def __init__(self, store, allowlist, blocklist, waitlist, backend, policy=Policy(),
                 ttl=CACHE_SECONDS, clock=time.monotonic, now=time.time):
        self.store, self.allowlist, self.blocklist, self.waitlist = store, allowlist, blocklist, waitlist
        self.backend, self.policy = backend, policy
        self._ttl, self._clock, self._now = ttl, clock, now
        self._lock = threading.Lock()
        self._live, self._live_expires = None, 0.0
        self._created = {}   # GitHub id -> account creation time (never changes)

    # ----- the decision -----

    def decide(self, owner, login, fresh=False):
        """Returns {'state', 'via'?, 'position'?, 'availableOn'?}. `fresh`
        skips every cache: creation uses it so a change on the other replica
        (a block, a removal, a seat taken) counts at once."""
        if self.blocklist.contains(owner, fresh):
            return {'state': 'blocked'}
        if self.allowlist.allows(owner, fresh):
            return {'state': 'allowed', 'via': 'allowlist'}
        policy = self.policy
        if not policy.auto_approve and not policy.waitlist:
            return {'state': 'closed'}
        live = self.live_owners(fresh)
        if policy.auto_approve and owner in live:
            return {'state': 'allowed', 'via': 'record'}
        if policy.auto_approve and policy.min_age_days:
            available = self._created_at(owner, login) + policy.min_age_days * DAY
            if self._now() < available:
                return {'state': 'too_new', 'availableOn': _date(math.ceil(available / DAY) * DAY)}
        queue = self.queue(live, fresh)
        position = queue.index(owner) + 1 if owner in queue else None
        if not policy.auto_approve:
            if position:
                return {'state': 'waitlisted', 'position': position}
            return {'state': 'joinable' if self._waitlist_has_room(fresh) else 'full'}
        free = max(policy.seats - len(live), 0)
        if position:
            if position <= free:
                return {'state': 'allowed', 'via': 'seat', 'position': position}
            return {'state': 'waitlisted', 'position': position}
        if free > len(queue):
            return {'state': 'allowed', 'via': 'seat'}
        if policy.waitlist and self._waitlist_has_room(fresh):
            return {'state': 'joinable'}
        return {'state': 'full'}

    def require(self, owner, login):
        """The decision for a create or retry: fresh, and anything but
        `allowed` raises the matching SignupError (logged by `public()`)."""
        decision = self.decide(owner, login, fresh=True)
        if decision['state'] != 'allowed':
            raise SignupError(DENIALS[decision['state']])
        return decision

    def join(self, owner, login):
        """Puts the person on the waitlist if that is their next step; joining
        twice, or when already allowed or in line, changes nothing."""
        decision = self.decide(owner, login, fresh=True)
        state = decision['state']
        if state in ('allowed', 'waitlisted'):
            return decision
        if state == 'joinable':
            self.waitlist.add(owner, login, 'self')
            return self.decide(owner, login, fresh=True)
        if state == 'full':
            raise SignupError('waitlist_full' if self.policy.waitlist else 'not_eligible')
        raise SignupError(DENIALS[state])   # blocked, too_new, closed

    # ----- what the decision reads -----

    def live_owners(self, fresh=False):
        """GitHub ids holding a seat: every workspace record that isn't
        deleted, failed and admin-created ones included."""
        with self._lock:
            if not fresh and self._live is not None and self._clock() < self._live_expires:
                return self._live
        live = frozenset(record['owner'] for _, record in self.store.operations()
                         if record.get('stage') != 'deleted')
        with self._lock:
            self._live, self._live_expires = live, self._clock() + self._ttl
        return live

    def queue(self, live, fresh=False):
        """Waiting GitHub ids in join order. Skips anyone blocked, allowlisted
        or already holding a seat; someone whose workspace was deleted can
        queue again."""
        # One read per list, however long the queue.
        skip = set(live) | set(self.blocklist.items(fresh)) | set(self.allowlist.items(fresh)) | self.allowlist.seed
        waiting = [(meta.get('addedAt') or 0, int(gid), gid)
                   for gid, meta in self.waitlist.items(fresh).items() if gid not in skip]
        return [gid for _, _, gid in sorted(waiting)]

    def summary(self):
        """The admin page's view of the rules, the seats and the queue."""
        live = self.live_owners(fresh=True)
        queue = self.queue(live, fresh=True)
        entries = self.waitlist.items(fresh=True)
        free = max(self.policy.seats - len(live), 0) if self.policy.auto_approve else 0
        waitlist = [{'githubId': gid, 'login': entries[gid].get('login'), 'position': index,
                     'joinedAt': entries[gid].get('addedAt'), 'seatHeld': index <= free}
                    for index, gid in enumerate(queue, start=1)]
        blocked = [dict(meta, githubId=gid) for gid, meta in self.blocklist.items(fresh=True).items()]
        blocked.sort(key=lambda entry: entry.get('addedAt') or 0, reverse=True)
        policy = {'autoApprove': self.policy.auto_approve, 'minAccountAgeDays': self.policy.min_age_days,
                  'seats': {'used': len(live), 'limit': self.policy.seats if self.policy.auto_approve else None},
                  'waitlist': self.policy.waitlist, 'waitlistLimit': self.waitlist.max_entries}
        return {'policy': policy, 'waitlist': waitlist, 'blocked': blocked}

    def _waitlist_has_room(self, fresh):
        return len(self.waitlist.items(fresh)) < self.waitlist.max_entries

    def _created_at(self, owner, login):
        """When the GitHub account was created, as a Unix time. Asked once per
        account and replica (it never changes); failures are not cached."""
        with self._lock:
            if owner in self._created:
                return self._created[owner]
        info = self.backend.lookup(login)   # raises github_user_not_found / github_unavailable
        if str(info.get('id')) != owner:
            raise SignupError('forbidden')
        try:
            created = datetime.datetime.fromisoformat(
                str(info['created_at']).replace('Z', '+00:00')).timestamp()
        except (KeyError, ValueError):
            event('controller', 'signup_account_age_invalid', logging.WARNING, github_id=owner)
            raise SignupError('github_unavailable') from None
        with self._lock:
            if len(self._created) >= CREATED_CACHE_MAX:
                self._created.clear()
            self._created[owner] = created
        return created


def _date(timestamp):
    return datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).date().isoformat()
