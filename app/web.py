"""What happens around every request: visitor cookie, request id, log line, security headers, size limit."""
import logging
import re
import secrets
import time
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from app import config
from app.logs import request_id

log = logging.getLogger(__name__)

FORM_OVERHEAD = 64 * 1024  # the multipart wrapping around the file

SECURITY_HEADERS = {
    # Only our own files may load, no inline scripts, and no other site may show us in a frame.
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                               "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",  # the browser must believe our Content-Type
    "Referrer-Policy": "same-origin",  # don't tell other sites which document was open
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


class BodyLimit:
    """Counts the bytes as they arrive and stops at the limit. Checking the file size in the endpoint
    is too late: by then the framework has already written the whole upload to disk."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        seen = 0

        async def counted_receive():
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > config.MAX_FILE_BYTES + FORM_OVERHEAD:
                raise HTTPException(413, f"File is larger than {config.MAX_FILE_BYTES // (1024 * 1024)} MB")
            return message

        await self.app(scope, counted_receive, send)


def visitor_from_cookie(request: Request) -> str:
    """There are no accounts. A long random cookie says which documents are yours; it can't be guessed."""
    cookie = request.cookies.get("visitor", "")
    return cookie if re.fullmatch(r"[\w-]{43}", cookie, re.ASCII) else secrets.token_urlsafe(32)


def add_guards(app: FastAPI, error_response) -> None:
    app.add_middleware(BodyLimit)

    @app.middleware("http")
    async def guard(request: Request, call_next) -> Response:
        started = time.perf_counter()
        request_id.set(uuid.uuid4().hex[:12])
        request.state.visitor = visitor_from_cookie(request)

        # Browsers say where a request comes from. A form on another site must not act for our visitor (CSRF).
        cross_site = request.headers.get("sec-fetch-site", "none") not in ("same-origin", "none")
        try:
            if request.method not in ("GET", "HEAD") and cross_site:
                response = error_response(request, 403, "This request came from another site")
            else:
                response = await call_next(request)
        except Exception:  # a bug: details go to the log, the visitor gets a plain message and the id
            log.exception("unhandled error")
            response = error_response(request, 500, "Something went wrong on our side")

        response.headers.update(SECURITY_HEADERS)
        response.headers["X-Request-ID"] = request_id.get()
        if config.HTTPS:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"  # one year of https only
        if not request.url.path.startswith(("/static/", "/healthz")):
            response.headers["Cache-Control"] = "no-store"  # nobody's documents in a shared cache
            # Renewed on every visit, so the cookie always outlives the documents.
            response.set_cookie("visitor", request.state.visitor, max_age=config.RETENTION_HOURS * 3600,
                                httponly=True, samesite="lax", secure=config.HTTPS)

        # The route's pattern, not the real path: a path can contain anything a caller typed.
        no_route = "static file" if request.url.path.startswith("/static/") else "no route"
        route = getattr(request.scope.get("route"), "path", no_route)
        log.info("request", extra={"data": {"method": request.method, "route": route, "status": response.status_code,
                                            "ms": round((time.perf_counter() - started) * 1000)}})
        return response
