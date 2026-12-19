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
    # sign-in attempts for one roll number from one address in 15 minutes. Counted per address, so a classmate
    # typing wrong passwords on someone's roll number blocks only their own address, never the real student.
    "student_login_user": (10, 900),
    # wrong passwords for one roll number from all addresses in 15 minutes: past this, sign-ins for that roll number
    # are slowed down (SLOW_SECONDS), never blocked
    "student_login_user_fail": (30, 900),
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


# Cloudflare's published address ranges (https://www.cloudflare.com/ips). Only a request that really came from one of
# these may name the visitor in CF-Connecting-IP; from anywhere else that header is just something the client typed.
CLOUDFLARE_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18", "108.162.192.0/18",
    "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32", "2a06:98c0::/29",
    "2c0f:f248::/32"))


def client_ip(peer, forwarded_for, cf_connecting_ip=None):
    """The address to count. Behind the reverse proxy (QRAFTED_TRUST_PROXY=1, request from this machine) it is the
    last address in X-Forwarded-For, the one the proxy added; anything before it could have been sent by the client.
    With Cloudflare in front as well (QRAFTED_CLOUDFLARE=1) that last address is Cloudflare's own, so when it falls in
    Cloudflare's published ranges the visitor is the address Cloudflare put in CF-Connecting-IP."""
    if os.environ.get("QRAFTED_TRUST_PROXY") == "1" and peer in ("127.0.0.1", "::1") and forwarded_for:
        last = forwarded_for.split(",")[-1].strip()
        try:
            seen = ipaddress.ip_address(last)
        except ValueError:
            return peer
        if os.environ.get("QRAFTED_CLOUDFLARE") == "1" and cf_connecting_ip and any(seen in net for net in CLOUDFLARE_NETWORKS):
            try:
                return str(ipaddress.ip_address(cf_connecting_ip.strip()))
            except ValueError:
                pass
        return str(seen)
    return peer
