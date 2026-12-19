"""Phase 8: basic request rate limiting, kept in memory (one server process).

Each rule allows `limit` requests per `window` seconds for one key (an IP address, or an institute and username).
Counting uses a sliding window of timestamps, so a burst cannot reset at a fixed minute boundary.
The limits can be changed with QRAFTED_RATE_<RULE>=<limit>/<seconds>, for example QRAFTED_RATE_LOGIN_IP=20/300.
QRAFTED_RATE_LIMITS=0 turns limiting off (for load tests).
"""
import ipaddress
import os
import threading
import time
from collections import deque

DEFAULTS = {
    "login_ip": (20, 300),       # sign-in attempts from one address in 5 minutes
    # sign-in attempts for one institute and username from one address in 15 minutes. Counted per address, so
    # someone typing wrong passwords on purpose blocks only their own address, not the real person's sign-in.
    "login_user": (10, 900),
    # wrong passwords for one institute and username from all addresses in 15 minutes: past this, every sign-in for
    # that username is slowed down (SLOW_SECONDS) instead of blocked, so guessing from many addresses stays slow
    "login_user_fail": (30, 900),
    "owner_login_ip": (10, 900),  # the owner panel's sign-in
    "upload_ip": (60, 60),       # uploads and AI calls
    "api_ip": (600, 60),         # every API request
    # online tests: a whole school can sit a test behind one address, so students are limited one by one
    "student_ip": (30000, 60),          # every student request from one address
    "student_login_ip": (3000, 300),    # student sign-ins from one address in 5 minutes (1000 students and retries)
    "student_login_user": (10, 900),    # sign-in attempts for one roll number in 15 minutes
    "student": (300, 60),               # requests from one signed-in student
    "cbt_fig_ip": (60000, 60),          # test pictures from one address
}
MAX_KEYS = 50_000  # memory bound: the oldest keys go first
SLOW_SECONDS = 3  # the wait added to each sign-in for a username that has had too many wrong passwords


class Limited(Exception):
    def __init__(self, retry_after):
        super().__init__("Too many requests")
        self.retry_after = max(1, int(retry_after + 0.999))


def _rule(name):
    raw = os.environ.get("QRAFTED_RATE_" + name.upper())
    if raw:
        try:
            limit, window = raw.split("/")
            return int(limit), float(window)
        except ValueError:
            pass
    return DEFAULTS[name]


class Limiter:
    def __init__(self):
        self._hits = {}
        self._lock = threading.Lock()

    def enabled(self):
        return os.environ.get("QRAFTED_RATE_LIMITS", "1") != "0"

    def hit(self, rule, key, now=None):
        """Count one request; raise Limited when the rule's limit is already used up."""
        if not self.enabled():
            return
        limit, window = _rule(rule)
        now = time.monotonic() if now is None else now
        with self._lock:
            q = self._hits.get((rule, key))
            if q is None:
                if len(self._hits) >= MAX_KEYS:
                    self._prune(now)
                q = self._hits[(rule, key)] = deque()
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= limit:
                raise Limited(q[0] + window - now)
            q.append(now)

    def over(self, rule, key, now=None):
        """True when the rule's limit is used up for this key. Counts nothing."""
        if not self.enabled():
            return False
        limit, window = _rule(rule)
        now = time.monotonic() if now is None else now
        with self._lock:
            q = self._hits.get((rule, key))
            return bool(q) and sum(1 for t in q if t > now - window) >= limit

    def note(self, rule, key, now=None):
        """Count one event for this key without ever refusing it."""
        if not self.enabled():
            return
        limit, window = _rule(rule)
        now = time.monotonic() if now is None else now
        with self._lock:
            q = self._hits.get((rule, key))
            if q is None:
                if len(self._hits) >= MAX_KEYS:
                    self._prune(now)
                q = self._hits[(rule, key)] = deque()
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) < limit * 4:  # enough to know it is over the limit; bounded memory
                q.append(now)

    def _prune(self, now):
        longest = max(w for _l, w in (_rule(r) for r in DEFAULTS))
        for k in [k for k, q in self._hits.items() if not q or q[-1] <= now - longest]:
            del self._hits[k]
        while len(self._hits) >= MAX_KEYS:  # still full: drop the oldest keys
            del self._hits[next(iter(self._hits))]

    def reset(self):
        with self._lock:
            self._hits.clear()


LIMITER = Limiter()


def client_ip(peer, forwarded_for):
    """The address to count. Behind the reverse proxy (QRAFTED_TRUST_PROXY=1, request from this machine) it is the
    last address in X-Forwarded-For, the one the proxy added; anything before it could have been sent by the client."""
    if os.environ.get("QRAFTED_TRUST_PROXY") == "1" and peer in ("127.0.0.1", "::1") and forwarded_for:
        last = forwarded_for.split(",")[-1].strip()
        try:
            return str(ipaddress.ip_address(last))
        except ValueError:
            return peer
    return peer
