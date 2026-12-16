"""Request ID middleware for structured logging context.

Generates or extracts a request ID for every incoming request and binds it
(along with tenant_id from JWT) to structlog's contextvars so that all log
lines emitted during the request include these correlation fields.
"""

import uuid

import structlog
from fastapi import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.config import settings


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Middleware that binds request_id and tenant_id to structlog context."""

    async def dispatch(self, request: Request, call_next):
        # CRITICAL: Clear stale context from previous request to prevent leaks
        structlog.contextvars.clear_contextvars()

        # Generate or extract request ID
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))

        # Best-effort tenant_id extraction from JWT (does not fail if no token)
        tenant_id = self._extract_tenant_id(request)

        # Bind to structlog context -- all subsequent log calls include these fields
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            tenant_id=tenant_id,
        )

        response: Response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Correlation-Scope"] = "tenant"
        return response

    def _extract_tenant_id(self, request: Request) -> str | None:
        """Best-effort extraction of tenant_id from JWT.

        Use the same Bearer-first precedence and access token validation as
        the authentication dependency. Invalid tokens never block logging.
        """
        scheme, _, credentials = request.headers.get("Authorization", "").partition(" ")
        token = (
            credentials
            if scheme.lower() == "bearer" and credentials
            else request.cookies.get(settings.COOKIE_PREFIX + "access_token")
        )
        if not token or token.startswith("mktp_"):
            return None

        try:
            from app.services.auth import verify_token

            return verify_token(token, expected_type="access").get("tenant_id")
        except HTTPException:
            return None
