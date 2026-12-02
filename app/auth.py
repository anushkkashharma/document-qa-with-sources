"""Basic login: one configured user, a signed session cookie for the browser,
and HTTP Basic for API clients (curl -u user:pass). Accounts beyond this are
out of scope by design."""
from __future__ import annotations

import base64
import hashlib
import hmac
import time

from fastapi import HTTPException, Request, status

from .config import Settings

COOKIE_NAME = "docqa_session"


def _sign(secret: str, payload: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def issue_token(settings: Settings, username: str) -> str:
    expires = int(time.time() + settings.session_hours * 3600)
    payload = f"{username}|{expires}"
    return base64.urlsafe_b64encode(payload.encode()).decode() + "." + _sign(settings.secret_key, payload)


def read_token(settings: Settings, token: str) -> str | None:
    try:
        encoded, sig = token.rsplit(".", 1)
        payload = base64.urlsafe_b64decode(encoded.encode()).decode()
        username, expires = payload.rsplit("|", 1)
    except (ValueError, UnicodeDecodeError):
        return None
    if not hmac.compare_digest(sig, _sign(settings.secret_key, payload)) or int(expires) < time.time():
        return None
    return username


def check_password(settings: Settings, username: str, password: str) -> bool:
    ok_user = hmac.compare_digest(username.encode(), settings.auth_username.encode())
    ok_pass = hmac.compare_digest(password.encode(), settings.auth_password.encode())
    return ok_user and ok_pass


def current_user(request: Request) -> str:
    settings: Settings = request.app.state.settings
    if not settings.auth_enabled:
        return "anonymous"
    token = request.cookies.get(COOKIE_NAME)
    if token and (user := read_token(settings, token)):
        return user
    header = request.headers.get("authorization", "")
    if header.lower().startswith("basic "):
        try:
            username, password = base64.b64decode(header[6:]).decode().split(":", 1)
        except (ValueError, UnicodeDecodeError):
            username, password = "", ""
        if check_password(settings, username, password):
            return username
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login required",
                        headers={"WWW-Authenticate": 'Basic realm="docqa"'} if header else None)
