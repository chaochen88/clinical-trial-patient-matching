"""Authenticated single-site access with per-account screening history."""

import os
import secrets
from contextvars import ContextVar
from pathlib import Path
from time import monotonic

from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

account = ContextVar("account", default="local")


def protect(app):
    if os.getenv("SCREENING_ENV") != "production":
        return
    passwords = {
        name: os.environ[name.upper() + "_PASSWORD"]
        for name in ("admin", "coordinator")
    }
    if len(set(passwords.values())) < 2 or min(map(len, passwords.values())) < 24:
        raise RuntimeError("Set distinct generated credentials")
    origin = os.environ["SITE_ORIGIN"]

    # One API process per deployment. Restarting it revokes all sessions.
    sessions = {}
    secure = origin.startswith("https://")
    cookie = "__Host-screening" if secure else "screening"
    timeout = 30 * 60

    @app.get("/login", include_in_schema=False)
    async def login_page():
        return FileResponse(Path(__file__).parents[1] / "api/static/login.html")

    @app.post("/login", include_in_schema=False)
    async def login(request: Request):
        try:
            body = await request.json()
            name = body["username"]
            password = body["password"].encode()
            valid = (
                isinstance(name, str)
                and name in passwords
                and secrets.compare_digest(password, passwords[name].encode())
            )
        except (ValueError, AttributeError, TypeError, KeyError):
            valid = False
        if not valid:
            return JSONResponse({"detail": "Invalid credentials"}, 401)
        now = monotonic()
        for key, (_, expiry) in list(sessions.items()):
            if expiry <= now:
                sessions.pop(key, None)
        sessions.pop(request.cookies.get(cookie), None)
        key = secrets.token_urlsafe(32)
        sessions[key] = (name, now + timeout)
        response = JSONResponse({"username": name})
        response.set_cookie(
            cookie, key, secure=secure, httponly=True, samesite="strict"
        )
        return response

    @app.middleware("http")
    async def privacy(request, call_next):
        response = await authorize(request, call_next)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    async def authorize(request, call_next):
        path = request.url.path
        if (
            request.method not in ("GET", "HEAD")
            and request.headers.get("origin") != origin
        ):
            return JSONResponse({"detail": "Invalid origin"}, 403)
        if path in ("/health", "/login"):
            return await call_next(request)
        key = request.cookies.get(cookie)
        now = monotonic()
        user, expiry = sessions.get(key, (None, 0))
        if not user or now >= expiry:
            sessions.pop(key, None)
            if path in ("/", "/coordinator"):
                return RedirectResponse("/login", 303)
            return JSONResponse({"detail": "Login required"}, 401)
        if path == "/logout" and request.method == "POST":
            sessions.pop(key, None)
            response = JSONResponse({"signed_out": True})
            response.delete_cookie(
                cookie, secure=secure, httponly=True, samesite="strict"
            )
            return response
        if path == "/session" and request.method in ("POST", "GET"):
            # Only the browser's user activity handler posts here. Polling never renews.
            if request.method == "POST":
                expiry = now + timeout
                sessions[key] = (user, expiry)
            return JSONResponse(
                {"remaining_ms": int((expiry - now) * 1000), "username": user}
            )
        if (
            user != "admin"
            and path not in ("/", "/coordinator")
            and not path.startswith("/api/")
        ):
            return JSONResponse({"detail": "Administrator required"}, 403)
        token = account.set(user)
        try:
            return await call_next(request)
        finally:
            account.reset(token)


def limit_call(store, user, kind):
    if os.getenv("SCREENING_ENV") != "production":
        return
    limit = int(os.environ.get(kind.upper() + "_LIMIT", "100"))
    if limit <= 0:
        raise RuntimeError("Daily quota exceeded")
    with store.connection() as conn:
        result = conn.execute(
            """
        INSERT INTO screening.daily_usage AS u (username,kind,used)
        VALUES (%s,%s,1) ON CONFLICT (username,kind,day)
        DO UPDATE SET used=u.used+1 WHERE u.used < %s RETURNING used
        """,
            (user, kind, limit),
        ).fetchone()
        if not result:
            raise RuntimeError("Daily quota exceeded")
