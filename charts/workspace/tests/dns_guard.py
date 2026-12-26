"""Run the unit suite with real DNS turned off, and fail if a test tries it (#1147).

    python3 -m tests.dns_guard discover -s tests -p '*_test.py' -v

Takes the same arguments as `python3 -m unittest`. `make python-tests` and
`make python-coverage` run the suite through it.

Why it exists: several board suites saved a board whose `base_url` names a real
vendor, and the save-time SSRF pre-check resolved that name over the network.
When the CI runner's resolver hiccuped, about a dozen unrelated tests failed at
once and blocked PRs that had nothing to do with boards (#1131, #1145). The
tests were fixed one by one. This guard keeps a new one from creeping back in.

What it does:

* `socket.getaddrinfo`, `gethostbyname` and `gethostbyname_ex` are replaced
  for the whole run. Literal IP addresses, `localhost` and an empty host still
  reach the real resolver: they never touch the network, and suites that start
  a server on 127.0.0.1 need them.
* Any other name is refused with `RealDNSLookup`, a `socket.gaierror`. Code
  under test then sees exactly what a DNS outage looks like, so the test fails
  every time instead of only when the network is having a bad day.
* The lookup is also recorded with the test that made it. After the run every
  lookup is listed and the exit status is non-zero, even when the test caught
  the error and passed anyway (a fail-closed check passes on an outage too).

How to fix a test it names: patch the resolver, not the check. Board suites
use `board_fixtures.public_dns_patch()`; elsewhere patch `socket.getaddrinfo`
to return the address the test needs (see safe_http_test). Tests of the SSRF
check itself keep pinning getaddrinfo to exact answers, so they still run the
real classification.

Set KC_TEST_ALLOW_DNS=1 to run with the real resolver, e.g. to see whether a
failure is the guard's doing.
"""

import ipaddress
import os
import socket
import sys
import threading
import traceback
import unittest

ENV_ALLOW = 'KC_TEST_ALLOW_DNS'


class RealDNSLookup(socket.gaierror):
    """A unit test asked the network to resolve a name."""


_lock = threading.Lock()
_hits = []            # (host, test id, where)
_current_test = ['']  # id of the test that is running; '' between tests
_installed = {}


def _offline(host):
    """True when resolving `host` cannot reach the network."""
    if isinstance(host, (bytes, bytearray)):
        host = bytes(host).decode('ascii', 'replace')
    if not host or host == 'localhost':
        return True
    try:
        ipaddress.ip_address(host.split('%', 1)[0])  # allow fe80::1%eth0
    except ValueError:
        return False
    return True


def _where():
    """The innermost frames in the test suite, else the innermost frame in the
    code under test (a background thread has no test frame)."""
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    frames = [f for f in traceback.extract_stack()
              if os.path.abspath(f.filename) != os.path.abspath(__file__)]
    in_tests = [f for f in frames if os.path.abspath(f.filename).startswith(here + os.sep)]
    picked = in_tests[-2:] if in_tests else [
        f for f in frames if os.path.abspath(f.filename).startswith(root + os.sep)][-1:]
    return ' <- '.join(f'{os.path.relpath(f.filename, root)}:{f.lineno} {f.name}'
                       for f in reversed(picked)) or '(unknown)'


def _refuse(host):
    if isinstance(host, (bytes, bytearray)):
        host = bytes(host).decode('ascii', 'replace')
    with _lock:
        _hits.append((host, _current_test[0] or '(between tests)', _where()))
    raise RealDNSLookup(
        socket.EAI_NONAME,
        f'real DNS lookup of {host!r} refused: unit tests run offline (#1147). '
        f'Patch the resolver, e.g. board_fixtures.public_dns_patch().')


def install():
    """Turn real DNS off for this process. Idempotent."""
    if _installed:
        return
    for name in ('getaddrinfo', 'gethostbyname', 'gethostbyname_ex'):
        _installed[name] = getattr(socket, name)

    real_gai = _installed['getaddrinfo']
    real_ghbn = _installed['gethostbyname']
    real_ghbn_ex = _installed['gethostbyname_ex']

    def getaddrinfo(host, port, *args, **kwargs):
        if _offline(host):
            return real_gai(host, port, *args, **kwargs)
        _refuse(host)

    def gethostbyname(host):
        if _offline(host):
            return real_ghbn(host)
        _refuse(host)

    def gethostbyname_ex(host):
        if _offline(host):
            return real_ghbn_ex(host)
        _refuse(host)

    socket.getaddrinfo = getaddrinfo
    socket.gethostbyname = gethostbyname
    socket.gethostbyname_ex = gethostbyname_ex


def uninstall():
    for name, fn in _installed.items():
        setattr(socket, name, fn)
    _installed.clear()


def hits():
    with _lock:
        return list(_hits)


def report(stream=sys.stderr):
    """Print every recorded lookup. Returns how many there were."""
    found = hits()
    if not found:
        return 0
    print('\n' + '=' * 70, file=stream)
    print(f'REAL DNS IN UNIT TESTS: {len(found)} lookup(s) refused (#1147)', file=stream)
    print('=' * 70, file=stream)
    seen = set()
    for host, test, where in found:
        key = (host, test, where)
        if key in seen:
            continue
        seen.add(key)
        print(f'  {host}\n    test:  {test}\n    from:  {where}', file=stream)
    print('Patch the resolver in these tests (board_fixtures.public_dns_patch(),\n'
          'or socket.getaddrinfo). See tests/dns_guard.py.', file=stream)
    return len(found)


class _Result(unittest.TextTestResult):
    def startTest(self, test):
        _current_test[0] = test.id()
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        _current_test[0] = ''


class _Runner(unittest.TextTestRunner):
    resultclass = _Result


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    argv[0] = 'python3 -m tests.dns_guard'
    if os.environ.get(ENV_ALLOW, '').strip().lower() in ('1', 'true', 'yes', 'on'):
        print(f'[dns_guard] {ENV_ALLOW} is set: running with the real resolver.',
              file=sys.stderr)
        return unittest.main(module=None, argv=argv).result  # exits
    install()
    prog = unittest.main(module=None, argv=argv, testRunner=_Runner, exit=False)
    result = prog.result
    if report():
        return 1
    if not result.wasSuccessful():
        return 1
    if result.testsRun == 0 and not result.skipped:
        return 5  # unittest's own "no tests ran" status
    return 0


if __name__ == '__main__':
    # `-m tests.dns_guard` runs this file as __main__. Hand over to the
    # package's copy so a test that imports tests.dns_guard sees the guard
    # that is actually installed, not a second, empty one.
    from tests import dns_guard as _guard
    sys.exit(_guard.main())
