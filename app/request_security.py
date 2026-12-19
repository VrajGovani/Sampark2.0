"""Shared browser request protections and bounded upload buffering."""
from urllib.parse import urlsplit

from starlette.datastructures import Headers, URL
from starlette.responses import JSONResponse

MAX_REQUEST_BYTES = 6 * 1024 * 1024


def origin_tuple(value):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or
                parsed.username or parsed.password or parsed.path not in {"", "/"} or
                parsed.query or parsed.fragment):
            return None
        return parsed.scheme, parsed.hostname.lower(), parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None


class RequestSecurityMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def secured_send(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                existing = {name.lower() for name, _ in headers}
                defaults = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"content-security-policy", b"frame-ancestors 'none'; base-uri 'self'; object-src 'none'"),
                ]
                if not scope["path"].startswith("/static/") and scope["path"] not in {"/manifest.webmanifest", "/service-worker.js", "/health"}:
                    defaults.append((b"cache-control", b"no-store"))
                headers.extend((name, value) for name, value in defaults if name not in existing)
                message = {**message, "headers": headers}
            await send(message)

        if scope["method"] in {"POST", "PUT", "PATCH", "DELETE"}:
            headers = Headers(scope=scope)
            supplied_origin = headers.get("origin")
            url = URL(scope=scope)
            expected_origin = origin_tuple(f"{url.scheme}://{url.netloc}")
            if (headers.get("sec-fetch-site") == "cross-site" or
                    (supplied_origin is not None and
                     (origin_tuple(supplied_origin) is None or origin_tuple(supplied_origin) != expected_origin))):
                response = JSONResponse({"detail": "Reload Connectra and try again."}, status_code=403)
                return await response(scope, receive, secured_send)
            try:
                content_length = int(headers.get("content-length", "0"))
            except ValueError:
                content_length = -1
            if content_length < 0 or content_length > MAX_REQUEST_BYTES:
                response = JSONResponse({"detail": "This upload is too large. Choose smaller files."}, status_code=413)
                return await response(scope, receive, secured_send)
            # Bound actual bytes too: Content-Length can be missing or inaccurate.
            chunks, size = [], 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                body = message.get("body", b"")
                size += len(body)
                if size > MAX_REQUEST_BYTES:
                    response = JSONResponse({"detail": "This upload is too large. Choose smaller files."}, status_code=413)
                    return await response(scope, receive, secured_send)
                chunks.append(body)
                if not message.get("more_body", False):
                    break
            buffered = b"".join(chunks)
            delivered = False

            async def replay():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": buffered, "more_body": False}
                return await receive()

            return await self.app(scope, replay, secured_send)
        return await self.app(scope, receive, secured_send)
