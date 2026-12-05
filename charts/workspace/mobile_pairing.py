"""One-time codes that connect the phone app to this workspace (#963).

The dashboard, signed in through the browser, mints a code and opens
`kubecoder://connect?host=…&code=…`; the app trades the code for the API
token, once. Only a SHA-256 of the pending code is kept, in memory, so a
restart simply expires it. One code at a time: a new one replaces the old.

There is no attempt counter on purpose. A 32-character random code can't be
guessed, and a counter would let a stranger burn the owner's code. The code
and the token are never logged.
"""
import hashlib
import hmac
import logging
import re
import secrets
import threading
import time

from observability_logging import event

TTL_SECONDS = 300
CODE_RE = re.compile(r'[A-Za-z0-9_-]{32}')


def _digest(code):
    return hashlib.sha256(code.encode('utf-8')).hexdigest()


class Pairing:
    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._pending = None   # (digest, expires_at)
        self._used = None      # digest of the last claimed code, to name a replay

    def create(self):
        """A new code, valid for TTL_SECONDS. Replaces any pending one."""
        code = secrets.token_urlsafe(24)
        with self._lock:
            self._pending = (_digest(code), self._clock() + TTL_SECONDS)
        event('workspace', 'mobile_pair_created', expires_in=TTL_SECONDS)
        return code

    def claim(self, code):
        """True exactly once for the pending code, before it expires."""
        reason = self._check(code)
        if reason:
            event('workspace', 'mobile_pair_rejected', logging.WARNING, reason=reason)
            return False
        event('workspace', 'mobile_pair_claimed')
        return True

    def clear(self):
        """Drops a pending code (the API token was rotated)."""
        with self._lock:
            self._pending = None

    def _check(self, code):
        """None when the code is good (and is then used up), else the reason."""
        if not isinstance(code, str) or not CODE_RE.fullmatch(code):
            return 'malformed'
        digest = _digest(code)
        with self._lock:
            pending = self._pending
            if pending is None or not hmac.compare_digest(pending[0], digest):
                if self._used is not None and hmac.compare_digest(self._used, digest):
                    return 'used'
                return 'none' if pending is None else 'mismatch'
            self._pending = None
            if self._clock() > pending[1]:
                return 'expired'
            self._used = digest
            return None


PAIRING = Pairing()
