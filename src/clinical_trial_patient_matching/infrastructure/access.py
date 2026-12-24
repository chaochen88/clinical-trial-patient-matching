"""Authenticated single-site access with per-account screening history."""

import base64
import os
import secrets
from contextvars import ContextVar

from fastapi.responses import JSONResponse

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

    @app.middleware("http")
    async def authorize(request, call_next):
        path = request.url.path
        if path == "/health":
            return await call_next(request)
        auth = request.headers.get("authorization", "").encode()
        user = next(
            (
                name
                for name, pwd in passwords.items()
                if secrets.compare_digest(
                    auth, b"Basic " + base64.b64encode(f"{name}:{pwd}".encode())
                )
            ),
            None,
        )
        if not user:
            return JSONResponse(
                {"detail": "Login required"},
                401,
                headers={"WWW-Authenticate": 'Basic realm="Screening"'},
            )
        if (
            user != "admin"
            and path not in ("/", "/coordinator")
            and not path.startswith("/api/")
        ):
            return JSONResponse({"detail": "Administrator required"}, 403)
        if (
            request.method not in ("GET", "HEAD")
            and request.headers.get("origin") != origin
        ):
            return JSONResponse({"detail": "Invalid origin"}, 403)
        token = account.set(user)
        try:
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Frame-Options"] = "DENY"
            return response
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
