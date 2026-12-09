"""Dashboard sign-in: a signed session cookie instead of the browser's password popup."""
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from typing import Optional

from fastapi import Request

from . import config

COOKIE = "bagro_session"
SESSION_SECONDS = 14 * 24 * 3600  # stay signed in for two weeks

# Brute-force protection: after this many wrong passwords from one address, wait.
MAX_FAILURES = 5
LOCK_SECONDS = 10 * 60
_failures: "defaultdict[str, deque]" = defaultdict(deque)


class LoginRequired(Exception):
    """Raised by require_login; the app turns it into a redirect to /login."""

    def __init__(self, next_url: str):
        self.next_url = next_url


def _key() -> bytes:
    # Changing the password (or SESSION_SECRET) signs everyone out.
    material = config.SESSION_SECRET or f"{config.DASHBOARD_USER}:{config.DASHBOARD_PASSWORD}:{config.BOT_TOKEN}"
    return hashlib.sha256(("session:" + material).encode()).digest()


def make_token(user: str) -> str:
    expires = int(time.time()) + SESSION_SECONDS
    body = f"{user}|{expires}"
    sig = hmac.new(_key(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}|{sig}"


def read_token(token: Optional[str]) -> Optional[str]:
    if not token or not config.DASHBOARD_PASSWORD:
        return None
    try:
        user, expires, sig = token.rsplit("|", 2)
        expected = hmac.new(_key(), f"{user}|{expires}".encode(), hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig, expected) and int(expires) > time.time() and user == config.DASHBOARD_USER:
            return user
    except ValueError:
        pass
    return None


def check_password(user: str, password: str) -> bool:
    if not config.DASHBOARD_PASSWORD:
        return False
    ok_user = secrets.compare_digest(user.strip().encode(), config.DASHBOARD_USER.encode())
    ok_pass = secrets.compare_digest(password.encode(), config.DASHBOARD_PASSWORD.encode())
    return ok_user and ok_pass


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "?"


def locked_for(ip: str) -> int:
    """Seconds this address must still wait, or 0."""
    q = _failures[ip]
    now = time.time()
    while q and q[0] < now - LOCK_SECONDS:
        q.popleft()
    if len(q) >= MAX_FAILURES:
        return int(q[0] + LOCK_SECONDS - now) + 1
    return 0


def record_failure(ip: str) -> None:
    _failures[ip].append(time.time())


def clear_failures(ip: str) -> None:
    _failures.pop(ip, None)


def is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


def safe_next(url: Optional[str]) -> str:
    """Only allow redirects back into this site."""
    if url and url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return url
    return "/"


def require_login(request: Request) -> str:
    user = read_token(request.cookies.get(COOKIE))
    if not user:
        path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        raise LoginRequired(path)
    return user
