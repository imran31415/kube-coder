"""Durable Dex provisioning workflow, independent of HTTP and UI.

Every external effect can be observed/repeated after process death. Each worker
iteration, under the shared Kubernetes Lease, advances the oldest setup by one
persisted stage and re-checks the oldest ready workspace.
"""
import logging
import secrets
import statistics
import sys
import threading
import time
import uuid
from observability_logging import event
from observability_http import DEADLINE
from observability_metrics import REGISTRY
from provision_store import Conflict
from signup_access import Access
from signup_allowlist import Blocklist, Waitlist
from signup_errors import SignupError

STAGES = ('identity', 'configuration', 'deployment', 'readiness')
READY_RECHECK_SECONDS = 60
# Per tick (every 3 s, under the Lease): how many setups advance one step and
# how many ready workspaces are re-checked. A launch spike of 50 signups used
# to advance one setup per tick, ~2.5 minutes per step each. New work stops
# starting once the budget is spent; the Lease (600 s) outlasts any step.
SETUPS_PER_TICK = 10
RECHECKS_PER_TICK = 10
TICK_BUDGET_SECONDS = 30
READINESS_LIMIT_SECONDS = 1200
TYPICAL_SAMPLES, TYPICAL_MIN_SAMPLES, TYPICAL_CACHE_SECONDS = 20, 3, 60.0


class Provisioning:
    def __init__(self, store, dex, backend, domain, allowlist, access=None):
        """`access` decides who may create (signup_access.py). Without one,
        only the allowlist can: the behaviour from before automatic approval."""
        self.store, self.dex, self.backend, self.domain = store, dex, backend, domain
        self.access = access or Access(store, allowlist, Blocklist(store), Waitlist(store), backend)
        self._typical_lock = threading.Lock()
        self._typical, self._typical_expires = None, 0.0

    @property
    def allowlist(self):
        return self.access.allowlist

    @allowlist.setter
    def allowlist(self, allowlist):
        self.access.allowlist = allowlist

    def get(self, owner):
        return self.store.get('owner-' + owner)

    def public(self, record):
        if not record:
            return None
        return {key: record.get(key) for key in (
            'operationId', 'slug', 'stage', 'updatedAt', 'startedAt', 'error', 'attempt')} | {
                'url': f'https://{record["slug"]}.{self.domain}/' if record['stage'] == 'ready' else None}

    def create(self, owner, login, admin=False, migrate=False):
        if migrate and not admin:
            raise SignupError('forbidden')
        # Fresh read: a block or a console removal must stop creation at once,
        # whichever replica serves this request.
        decision = {'state': 'allowed', 'via': 'admin'} if admin else self.access.require(owner, login)
        current = self.get(owner)
        if current:
            return current
        info = self.backend.lookup(login)
        if str(info['id']) != owner or info['type'] != 'User':
            raise SignupError('forbidden')
        slug = info['login'].lower()
        if not self.backend.valid_slug(slug):
            raise SignupError('invalid_request')
        # Reserve the slug before checking legacy resources: interrupted attempts
        # can resume, but a different numeric ID can never claim the address.
        reservation = self.store.get('slug-' + slug)
        if reservation and reservation['owner'] != owner:
            raise SignupError('owner_conflict')
        if not reservation:
            if migrate:
                self.backend.validate_migration(slug)
            elif self.backend.occupied(slug):
                raise SignupError('owner_conflict')
            try:
                reservation = self.store.save('slug-' + slug, {'owner': owner, 'migrate': migrate})
            except Conflict:
                reservation = self.store.get('slug-' + slug)
                if reservation['owner'] != owner:
                    raise SignupError('owner_conflict') from None
        # Preserve the authorized mode if a process died after reserving a slug.
        migrate = reservation.get('migrate', False)
        record = {'owner': owner, 'login': info['login'], 'slug': slug,
                  'operationId': uuid.uuid4().hex, 'stage': 'identity', 'attempt': 1,
                  'startedAt': time.time(), 'updatedAt': time.time(), 'error': None, 'migrate': migrate}
        try:
            saved = self.store.save('owner-' + owner, record)
        except Conflict:
            return self.get(owner)
        self._admitted(owner, decision)
        return saved

    def _admitted(self, owner, decision):
        """Log who got in and how, and take them off the waitlist. Runs after
        the record is saved, so nothing here may fail the create: the cleanup
        is best effort, and a leftover entry is skipped by the queue anyway."""
        try:
            # Fresh: also refreshes this replica's cache, so the next visitor's
            # page counts the seat just taken instead of offering it again.
            seats_used = len(self.access.live_owners(fresh=True))
        except SignupError:
            seats_used = None
        event('controller', 'signup_admitted', github_id=owner, via=decision.get('via'),
              seats_used=seats_used, seats_limit=self.access.policy.seats or None)
        try:
            if self.access.waitlist.contains(owner, fresh=True):
                self.access.waitlist.remove(owner, 'self', reason='created')
        except SignupError as exc:
            event('controller', 'signup_waitlist_cleanup_failed', logging.WARNING,
                  github_id=owner, code=exc.code)

    def retry(self, owner, admin=False, login=None):
        record = self.get(owner)
        decision = {'state': 'allowed', 'via': 'admin'}
        if not admin:
            # Same rules as create: someone let in through a seat keeps it while
            # their record lives; a deleted workspace needs a new seat.
            decision = self.access.require(owner, (record or {}).get('login') or login)
        if not record or record['stage'] not in ('failed', 'deleted'):
            return record
        if record['stage'] == 'deleted':
            record.update(stage='identity', attempt=record['attempt'] + 1,
                          startedAt=time.time(), updatedAt=time.time(), error=None)
            try:
                saved = self.store.save('owner-' + owner, record)
            except Conflict:
                return self.get(owner)
            # Recreating takes a seat exactly like creating: logged, and the
            # waitlist entry goes, or a later deletion would put them back in
            # line at their old place, ahead of everyone who joined since.
            self._admitted(owner, decision)
            return saved
        if not record.get('error', {}).get('retryable'):
            raise SignupError('identity_conflict')
        if time.time() - record['updatedAt'] < 15:
            raise SignupError('busy')
        record['stage'] = record['failedStage']
        if record['stage'] in ('deployment', 'readiness'):
            # Do not replace an in-flight Job just because observation failed.
            if self.backend.job_failed(record):
                record['attempt'] += 1
                record['stage'] = 'deployment'
            elif not self.backend.job(record):
                record['stage'] = 'deployment'
        record.update(error=None, startedAt=time.time(), updatedAt=time.time())
        try:
            return self.store.save('owner-' + owner, record)
        except Conflict:
            return self.get(owner)

    def tick(self):
        """One iteration under the Lease: advance up to SETUPS_PER_TICK setups
        one step each, oldest first, then re-check up to RECHECKS_PER_TICK
        ready workspaces, starting nothing new past TICK_BUDGET_SECONDS. The
        oldest setup and one re-check always run, so setups keep moving and
        deletions are still noticed under load. A failing record is logged and the others go on; the first
        failure is re-raised at the end for reconcile_forever to log."""
        with self.store.leader() as acquired:
            if not acquired:
                return
            started, now = time.monotonic(), time.time()
            records = sorted(self.store.operations(), key=lambda item: item[1]['updatedAt'])
            setups = [(n, r) for n, r in records if r['stage'] in STAGES][:SETUPS_PER_TICK]
            stale = [(n, r) for n, r in records if r['stage'] == 'ready'
                     and now - r['updatedAt'] > READY_RECHECK_SECONDS][:RECHECKS_PER_TICK]
            steps = [(self.advance, item) for item in setups] + [(self._recheck, item) for item in stale]
            always = {0, len(setups)}   # the oldest setup and the first re-check
            failure = None
            for index, (step, (name, record)) in enumerate(steps):
                if time.monotonic() - started > TICK_BUDGET_SECONDS and index not in always:
                    continue
                try:
                    step(name, record)
                except Exception as exc:   # one record must not hold up the rest
                    event('controller', 'signup_step_failed', logging.WARNING,
                          operation_id=record.get('operationId'), stage=record.get('stage'),
                          exception_type=type(exc).__name__)
                    failure = failure or exc
            if failure:
                raise failure

    def _recheck(self, name, record):
        # Observe namespace deletion twice. API failures propagate, never
        # becoming a destructive absence signal.
        if self.backend.deleted(record['slug']):
            if record.get('missingSince') and time.time() - record['missingSince'] >= 60:
                self.dex.delete('workspace-' + record['owner'])
                record['stage'] = 'deleted'
            else:
                record['missingSince'] = time.time()
        else:
            record.pop('missingSince', None)
        record['updatedAt'] = time.time()
        self.store.save(name, record)

    def typical_seconds(self):
        """Median setup time of recent workspaces, for the wait screen. None
        until there are enough samples, or when the records can't be read:
        an estimate is never worth failing the page for."""
        with self._typical_lock:
            if time.monotonic() < self._typical_expires:
                return self._typical
        try:
            ready = [r for _, r in self.store.operations() if r.get('readyAt') and not r.get('migrate')]
        except SignupError:
            return None
        ready.sort(key=lambda r: r['readyAt'])
        durations = [r['readyAt'] - r['startedAt'] for r in ready[-TYPICAL_SAMPLES:]]
        value = round(statistics.median(durations)) if len(durations) >= TYPICAL_MIN_SAMPLES else None
        with self._typical_lock:
            self._typical, self._typical_expires = value, time.monotonic() + TYPICAL_CACHE_SECONDS
        return value

    def advance(self, name, record):
        with REGISTRY.operation('signup_' + record['stage']) as result:
            self._advance(name, record)
            if record['stage'] == 'failed':
                result['outcome'] = 'error'

    def _advance(self, name, record):
        stage = record['stage']
        started = time.monotonic()
        deadline = DEADLINE.set(started + 180)
        try:
            credentials = self.store.credentials(record['owner'], lambda: {
                'client-secret': secrets.token_urlsafe(32),
                'cookie-secret': secrets.token_urlsafe(24)})
            client_id = 'workspace-' + record['owner']
            if stage == 'identity':
                self.dex.ensure(client_id, credentials['client-secret'],
                    f'https://{record["slug"]}.{self.domain}/oauth2/callback')
                record['stage'] = 'configuration'
            elif stage == 'configuration':
                record['gitCommit'] = self.backend.publish(record, client_id, credentials)
                record['stage'] = 'deployment'
            elif stage == 'deployment':
                self.backend.deploy(record)
                record['stage'] = 'readiness'
            elif stage == 'readiness':
                waiting = self.backend.pending(record)
                if waiting is None:
                    record.pop('waitingFor', None)
                    record.update(stage='ready', readyAt=time.time())
                else:
                    record['waitingFor'] = waiting
                    if time.time() - record['startedAt'] > READINESS_LIMIT_SECONDS:
                        raise SignupError('readiness_timeout')
            record['error'] = None
        except SignupError as exc:
            # A stuck setup names what it waited for (job / workspace /
            # oauth2-proxy / certificate), so the log alone explains it.
            fields = {'waiting_for': record['waitingFor']} if record.get('waitingFor') else {}
            record.update(stage='failed', failedStage=stage,
                          error=exc.public(operation_id=record['operationId'], stage=stage, **fields))
        except Exception:
            # Unexpected exceptions are logged with stack locations, not values.
            event('controller', 'signup_exception', exc_info=sys.exc_info(),
                  operation_id=record['operationId'], stage=stage)
            record.update(stage='failed', failedStage=stage,
                          error=SignupError('internal_error').public())
        finally:
            DEADLINE.reset(deadline)
        record['updatedAt'] = time.time()
        self.store.save(name, record)
        event('controller', 'signup_stage', operation_id=record['operationId'],
              workspace=record['slug'], stage=stage, result=record['stage'],
              duration_ms=round((time.monotonic() - started) * 1000))

    def cleanup(self, slug):
        with self.store.leader() as acquired:
            if not acquired:
                raise SignupError('busy')
            reservation = self.store.get('slug-' + slug)
            if not reservation:
                raise SignupError('owner_conflict')
            owner = reservation['owner']
            record = self.get(owner)
            if not record or record['stage'] not in ('ready', 'deleted'):
                raise SignupError('owner_conflict')
            if not self.backend.absent(slug):
                raise SignupError('owner_conflict')
            self.dex.delete('workspace-' + owner)
            record.update(stage='deleted', updatedAt=time.time())
            self.store.save('owner-' + owner, record)
            return {'ok': True}
