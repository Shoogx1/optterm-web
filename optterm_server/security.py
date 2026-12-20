"""Password hashing (scrypt, standard library), tokens, input rules and a small rate limiter."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import defaultdict, deque

# scrypt N=2^15, r=8, p=1: about 32 MiB and ~50-100 ms per hash.
_N, _R, _P, _DKLEN, _MAXMEM = 2**15, 8, 1, 32, 64 * 1024 * 1024

USER_RE = re.compile(r"^[A-Za-z0-9._-]{3,32}$")
EMAIL_RE = re.compile(r"^[^\s@]{1,64}@[^\s@]+\.[^\s@]+$")
RESERVED = {"admin", "administrator", "owner", "root", "support", "dev", "optterm", "system", "help", "billing", "security"}
MIN_PW, MAX_PW = 10, 1024


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN, maxmem=_MAXMEM)
    b = lambda x: base64.b64encode(x).decode()
    return f"scrypt${_N}${_R}${_P}${b(salt)}${b(dk)}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        want = base64.b64decode(dk)
        got = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=len(want), maxmem=_MAXMEM)
        return hmac.compare_digest(got, want)
    except (ValueError, TypeError):
        return False


# Used when the username doesn't exist, so a wrong username takes as long as a wrong password.
DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def password_problem(pw: object, username: str = "") -> str | None:
    if not isinstance(pw, str) or len(pw) < MIN_PW:
        return f"Use at least {MIN_PW} characters for your password."
    if len(pw) > MAX_PW:
        return "That password is too long."
    if username and username.lower() in pw.lower():
        return "Your password can't contain your username."
    return None


class RateLimiter:
    """At most `limit` hits per key in `window` seconds. In memory, so it resets on restart
    and is per process: run one server process, or put a shared limiter in front."""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str) -> bool:
        t = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= t - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(t)
            if len(self._hits) > 50_000:  # keep memory bounded under abuse
                for k in [k for k, v in self._hits.items() if not v or v[-1] <= t - self.window]:
                    del self._hits[k]
            return True
