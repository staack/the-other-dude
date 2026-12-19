"""
Authentication endpoints.

POST /api/auth/login                  — email/password login, returns JWT tokens
POST /api/auth/refresh                — refresh access token using refresh token
POST /api/auth/logout                 — clear httpOnly cookie
GET  /api/auth/me                     — return current user info
POST /api/auth/forgot-password        — send password reset email
POST /api/auth/reset-password         — reset password with token
POST /api/auth/srp/init               — SRP Step 1: return salt and server ephemeral B
POST /api/auth/srp/verify             — SRP Step 2: verify client proof M1, return tokens
GET  /api/auth/emergency-kit-template — generate Emergency Kit PDF (without Secret Key)
POST /api/auth/register-srp           — store SRP verifier and encrypted key set
"""

import base64
import hashlib
import hmac
import io
import json
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Optional

import redis.asyncio as aioredis
from fastapi import APIRouter, BackgroundTasks, Cookie, Depends, HTTPException, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request as StarletteRequest

from app.config import settings
from app.database import AdminAsyncSessionLocal, get_admin_db
from app.services.audit_service import log_action
from app.services.srp_service import srp_init, srp_verify
from app.services.key_service import get_user_key_set, log_key_access, store_user_key_set
from app.middleware.rate_limit import limiter
from app.middleware.rbac import require_human
from app.middleware.tenant_context import CurrentUser
from app.models.user import User
from app.schemas.auth import (
    ChangePasswordRequest,
    DeleteAccountRequest,
    DeleteAccountResponse,
    ForgotPasswordRequest,
    LoginRequest,
    MessageResponse,
    RefreshRequest,
    ResetPasswordRequest,
    SRPInitRequest,
    SRPInitResponse,
    SRPRegisterRequest,
    SRPVerifyRequest,
    SRPVerifyResponse,
    TokenResponse,
    UserMeResponse,
)
from app.services.account_service import delete_user_account, export_user_data
from app.services.auth import (
    create_access_token,
    create_refresh_token,
    hash_password,
    get_redis,
    is_token_revoked,
    revoke_user_tokens,
    verify_password,
    verify_token,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

# Access token cookie settings
ACCESS_TOKEN_COOKIE = settings.COOKIE_PREFIX + "access_token"

# Refresh token cookie settings (httpOnly, longer-lived)
REFRESH_TOKEN_COOKIE = settings.COOKIE_PREFIX + "refresh_token"


def _set_session_cookies(response: Response, access_token: str, refresh_token: str | None) -> None:
    """Keep the long-lived cookie scoped to refresh, including on token rotation."""
    response.headers["Cache-Control"] = "no-store"
    secure = settings.secure_cookies
    response.set_cookie(
        key=ACCESS_TOKEN_COOKIE,
        value=access_token,
        max_age=settings.access_token_seconds,
        httponly=True,
        secure=secure,
        samesite="lax",
    )
    if refresh_token:
        response.set_cookie(
            key=REFRESH_TOKEN_COOKIE,
            value=refresh_token,
            max_age=settings.refresh_token_seconds,
            httponly=True,
            secure=secure,
            samesite="lax",
            path="/api/auth/refresh",
        )


def _json_refresh_token(
    request: StarletteRequest, token: str | None, *, cookie_only: bool
) -> str | None:
    """Keep legacy JSON delivery for non-browser clients using explicit credentials.

    The UI opts out even behind proxies that strip browser headers. Headers only
    restrict delivery further. Cookie-based refresh always opts out at the caller.
    """
    if cookie_only or "origin" in request.headers or "sec-fetch-mode" in request.headers:
        return None
    return token


# ─── Redis for SRP Sessions ──────────────────────────────────────────────────

# ─── SRP Zero-Knowledge Authentication ───────────────────────────────────────


@router.post(
    "/srp/init",
    response_model=SRPInitResponse,
    summary="SRP Step 1: return salt and server ephemeral B",
)
@limiter.limit("5/minute")
async def srp_init_endpoint(
    request: StarletteRequest,
    body: SRPInitRequest,
    db: AsyncSession = Depends(get_admin_db),
) -> SRPInitResponse:
    """SRP Step 1: Return salt and server ephemeral B.

    Anti-enumeration: returns a deterministic fake response if the user
    does not exist or has no SRP credentials. The fake response is
    derived from server-keyed, domain-separated values so it is consistent for repeated
    queries against the same unknown address.
    """
    # Look up user (case-insensitive)
    result = await db.execute(select(User).where(User.email == body.email.lower()))
    user = result.scalar_one_or_none()

    # Anti-enumeration: return fake salt/B if user not found or not SRP-enrolled
    if not user or not user.srp_verifier:

        def fake_value(label: str) -> bytes:
            return hmac.digest(
                settings.JWT_SECRET_KEY.encode(),
                f"srp-{label}:{body.email.lower()}".encode(),
                "sha256",
            )

        server_public, _ = await srp_init(body.email.lower(), fake_value("verifier").hex())
        return SRPInitResponse(
            salt=fake_value("salt").hex(),
            server_public=server_public,
            session_id=secrets.token_urlsafe(16),
            pbkdf2_salt=base64.b64encode(fake_value("pbkdf")).decode(),
            hkdf_salt=base64.b64encode(fake_value("hkdf")).decode(),
        )

    # Fetch key derivation salts from user_key_sets (needed by client BEFORE SRP verify)
    key_set = await get_user_key_set(db, user.id)

    # Generate server ephemeral
    try:
        server_public, server_private = await srp_init(user.email, user.srp_verifier.hex())
    except ValueError as e:
        logger.error("SRP init failed (%s)", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Authentication initialization failed. Please try again.",
        )

    # Store session in Redis with 60s TTL
    session_id = secrets.token_urlsafe(16)
    redis = await get_redis()
    session_data = json.dumps(
        {
            "email": user.email,
            "server_private": server_private,
            "purpose": body.purpose,
            "srp_verifier_hex": user.srp_verifier.hex(),
            "srp_salt_hex": user.srp_salt.hex(),
            "user_id": str(user.id),
        }
    )
    await redis.set(f"srp:session:{session_id}", session_data, ex=60)

    return SRPInitResponse(
        salt=user.srp_salt.hex(),
        server_public=server_public,
        session_id=session_id,
        pbkdf2_salt=base64.b64encode(key_set.pbkdf2_salt).decode() if key_set else "",
        hkdf_salt=base64.b64encode(key_set.hkdf_salt).decode() if key_set else "",
    )


@router.post(
    "/srp/verify",
    response_model=SRPVerifyResponse,
    summary="SRP Step 2: verify client proof and return tokens",
)
@limiter.limit("5/minute")
async def srp_verify_endpoint(
    request: StarletteRequest,
    body: SRPVerifyRequest,
    response: Response,
    db: AsyncSession = Depends(get_admin_db),
    cookie_only: bool = False,
) -> SRPVerifyResponse:
    """SRP Step 2: Verify client proof M1, return server proof M2 + JWT tokens.

    The session is consumed (deleted from Redis) immediately on retrieval
    to enforce single-use. If the proof is invalid, the session cannot
    be retried — the client must restart from /srp/init.
    """
    invalid_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid credentials",
    )

    # Consume atomically so concurrent verifications cannot share one session.
    redis = await get_redis()
    session_raw = await redis.getdel(f"srp:session:{body.session_id}")
    if not session_raw:
        raise invalid_error

    session = json.loads(session_raw)

    # Verify email matches
    if session["email"] != body.email.lower():
        raise invalid_error

    # Run SRP verification
    try:
        is_valid, server_proof = await srp_verify(
            email=session["email"],
            srp_verifier_hex=session["srp_verifier_hex"],
            server_private=session["server_private"],
            client_public=body.client_public,
            client_proof=body.client_proof,
            srp_salt_hex=session["srp_salt_hex"],
        )
    except ValueError as e:
        logger.error("SRP verify failed (%s)", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Authentication verification failed. Please try again.",
        )

    if not is_valid:
        raise invalid_error

    # Fetch user for token creation
    user_id = uuid.UUID(session["user_id"])
    result = await db.execute(select(User).where(User.id == user_id).with_for_update())
    user = result.scalar_one_or_none()

    if (
        not user
        or not user.is_active
        or not user.srp_verifier
        or user.srp_verifier.hex() != session["srp_verifier_hex"]
    ):
        raise invalid_error

    # Create JWT tokens (same as existing login)
    access_token = create_access_token(user.id, user.tenant_id, user.role)
    refresh_token = create_refresh_token(user.id)

    reauth_token = None
    purpose = session.get("purpose", "login")
    if purpose in ("change-password", "delete-account"):
        reauth_token = secrets.token_urlsafe(32)
        binding = hashlib.sha256(user.srp_verifier).hexdigest()
        await redis.set(f"reauth:{user.id}:{purpose}:{reauth_token}", binding, ex=60)

    # Update last_login and clear upgrade flag on successful SRP login
    await db.execute(
        update(User)
        .where(User.id == user.id)
        .values(
            last_login=datetime.now(UTC),
            must_upgrade_auth=False,
        )
    )
    await db.commit()

    _set_session_cookies(response, access_token, refresh_token)

    # Fetch encrypted key set
    key_set = await get_user_key_set(db, user.id)
    encrypted_key_set = None
    if key_set:
        encrypted_key_set = {
            "encrypted_private_key": base64.b64encode(key_set.encrypted_private_key).decode(),
            "private_key_nonce": base64.b64encode(key_set.private_key_nonce).decode(),
            "encrypted_vault_key": base64.b64encode(key_set.encrypted_vault_key).decode(),
            "vault_key_nonce": base64.b64encode(key_set.vault_key_nonce).decode(),
            "public_key": base64.b64encode(key_set.public_key).decode(),
            "pbkdf2_salt": base64.b64encode(key_set.pbkdf2_salt).decode(),
            "hkdf_salt": base64.b64encode(key_set.hkdf_salt).decode(),
            "pbkdf2_iterations": key_set.pbkdf2_iterations,
        }

    # Audit log
    try:
        async with AdminAsyncSessionLocal() as audit_db:
            await log_action(
                audit_db,
                tenant_id=user.tenant_id or uuid.UUID(int=0),
                user_id=user.id,
                action="login_srp",
                resource_type="auth",
                details={"email": user.email, "role": user.role},
                ip_address=request.client.host if request.client else None,
            )
            await audit_db.commit()
    except Exception as exc:
        logger.warning("Audit operation failed (%s)", type(exc).__name__)

    return SRPVerifyResponse(
        access_token=access_token,
        refresh_token=_json_refresh_token(request, refresh_token, cookie_only=cookie_only),
        token_type="bearer",
        server_proof=server_proof or "",
        reauth_token=reauth_token,
        encrypted_key_set=encrypted_key_set,
    )


@router.post("/login", response_model=TokenResponse, summary="Authenticate with email and password")
@limiter.limit("5/minute")
async def login(
    request: StarletteRequest,
    body: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_admin_db),
    cookie_only: bool = False,
) -> TokenResponse:
    """
    Legacy password sign-in for accounts awaiting SRP enrollment.

    For SRP-enrolled users: returns the generic credentials error. The browser defaults).
    For legacy bcrypt users (must_upgrade_auth=True): verifies bcrypt password
    and returns a temporary session with auth_upgrade_required=True so the
    frontend can register SRP credentials before completing login.

    Anti-enumeration: dummy verify_password for unknown users preserves timing.
    Rate limited to 5 requests per minute per IP.
    """
    # Serialize legacy token issuance with account changes, just like SRP verify.
    result = await db.execute(
        select(User).where(User.email == body.email.lower()).with_for_update()
    )
    user = result.scalar_one_or_none()

    # Generic error — do not reveal whether email exists (no user enumeration)
    invalid_credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if not user:
        # Perform dummy verification to prevent timing attacks
        verify_password("dummy", "$2b$12$/MSofyKqE3MkwXyzhigw.OHIefMM.qb5xGt/t9OAwbxgDGnyZjmrG")
        raise invalid_credentials_error

    if not user.is_active:
        # Still run dummy verify for timing consistency
        verify_password("dummy", "$2b$12$/MSofyKqE3MkwXyzhigw.OHIefMM.qb5xGt/t9OAwbxgDGnyZjmrG")
        raise invalid_credentials_error

    # Legacy sign-in has the same response for unknown and SRP-only accounts.
    if user.srp_verifier is not None:
        verify_password("dummy", "$2b$12$/MSofyKqE3MkwXyzhigw.OHIefMM.qb5xGt/t9OAwbxgDGnyZjmrG")
        raise invalid_credentials_error

    # Bcrypt user (auth_version 1) — verify password
    if user.hashed_password:
        if not verify_password(body.password, user.hashed_password):
            raise invalid_credentials_error

        # Correct bcrypt password — issue session
        access_token = create_access_token(
            user_id=user.id,
            tenant_id=user.tenant_id,
            role=user.role,
        )
        refresh = "" if user.must_upgrade_auth else create_refresh_token(user.id)
        _set_session_cookies(response, access_token, refresh)

        # Update last_login
        await db.execute(
            update(User)
            .where(User.id == user.id)
            .values(
                last_login=datetime.now(UTC),
            )
        )
        await db.commit()

        # Audit log (fire-and-forget)
        try:
            async with AdminAsyncSessionLocal() as audit_db:
                await log_action(
                    audit_db,
                    tenant_id=user.tenant_id or uuid.UUID(int=0),
                    user_id=user.id,
                    action="login_upgrade" if user.must_upgrade_auth else "login",
                    resource_type="auth",
                    details={
                        "email": user.email,
                        **({"upgrade": "bcrypt_to_srp"} if user.must_upgrade_auth else {}),
                    },
                    ip_address=request.client.host if request.client else None,
                )
                await audit_db.commit()
        except Exception as exc:
            logger.warning("Audit operation failed (%s)", type(exc).__name__)

        return TokenResponse(
            access_token=access_token,
            refresh_token=_json_refresh_token(request, refresh, cookie_only=cookie_only),
            token_type="bearer",
            auth_upgrade_required=user.must_upgrade_auth,
        )

    # No valid credentials at all
    raise invalid_credentials_error


@router.post("/refresh", response_model=TokenResponse, summary="Refresh access token")
@limiter.limit("10/minute")
async def refresh_token(
    request: StarletteRequest,
    body: Optional[RefreshRequest] = None,
    response: Response = None,
    db: AsyncSession = Depends(get_admin_db),
    redis: aioredis.Redis = Depends(get_redis),
    refresh_token_cookie: Optional[str] = Cookie(default=None, alias=REFRESH_TOKEN_COOKIE),
) -> TokenResponse:
    """
    Exchange a valid refresh token for a new access token.

    Accepts the refresh token either in the JSON body (legacy) or as an
    httpOnly cookie named 'refresh_token' (preferred — set automatically at login).
    Rate limited to 10 requests per minute per IP.
    """
    # Resolve token: body takes precedence over cookie
    body_token = body.refresh_token if body else None
    raw_token = body_token or refresh_token_cookie
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No refresh token provided",
        )

    # Validate refresh token
    payload = verify_token(raw_token, expected_type="refresh")

    user_id_str = payload.get("sub")
    if not user_id_str:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        )

    try:
        user_id = uuid.UUID(user_id_str)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        )

    result = await db.execute(select(User).where(User.id == user_id).with_for_update(read=True))
    user = result.scalar_one_or_none()

    # Check if token was revoked (issued before logout)
    issued_at = payload.get("iat", 0)
    if await is_token_revoked(redis, user_id_str, float(issued_at)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked",
        )

    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )

    # Issue new tokens
    new_access_token = create_access_token(
        user_id=user.id,
        tenant_id=user.tenant_id,
        role=user.role,
    )
    new_refresh_token = create_refresh_token(user_id=user.id)

    _set_session_cookies(response, new_access_token, new_refresh_token)

    return TokenResponse(
        access_token=new_access_token,
        refresh_token=_json_refresh_token(request, new_refresh_token, cookie_only=not body_token),
        token_type="bearer",
    )


@router.post(
    "/logout", status_code=status.HTTP_204_NO_CONTENT, summary="Log out and clear session cookie"
)
@limiter.limit("10/minute")
async def logout(
    request: StarletteRequest,
    response: Response,
    current_user: CurrentUser = Depends(require_human),
    redis: aioredis.Redis = Depends(get_redis),
) -> None:
    """Clear the httpOnly access token cookie and revoke all refresh tokens."""
    # Revoke all refresh tokens for this user
    await revoke_user_tokens(redis, str(current_user.user_id))

    # Audit log for logout
    try:
        tenant_id = current_user.tenant_id or uuid.UUID(int=0)
        async with AdminAsyncSessionLocal() as audit_db:
            await log_action(
                audit_db,
                tenant_id,
                current_user.user_id,
                "logout",
                resource_type="auth",
                ip_address=request.client.host if request.client else None,
            )
            await audit_db.commit()
    except Exception as exc:
        logger.warning("Audit operation failed (%s)", type(exc).__name__)

    response.delete_cookie(
        key=ACCESS_TOKEN_COOKIE,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
    )
    response.delete_cookie(
        key=REFRESH_TOKEN_COOKIE,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/api/auth/refresh",
    )


async def _require_account_proof(
    user: User, purpose: str, token: str | None, password: str | None, redis: aioredis.Redis
) -> None:
    if user.srp_verifier:
        if token:
            bound = await redis.getdel(f"reauth:{user.id}:{purpose}:{token}")
            if isinstance(bound, bytes):
                bound = bound.decode()
            if bound == hashlib.sha256(user.srp_verifier).hexdigest():
                return
    elif password and user.hashed_password and verify_password(password, user.hashed_password):
        return
    raise HTTPException(status_code=403, detail="Fresh account authentication is required.")


@router.post(
    "/change-password",
    response_model=MessageResponse,
    summary="Change password for authenticated user",
)
@limiter.limit("3/minute")
async def change_password(
    request: StarletteRequest,
    body: ChangePasswordRequest,
    current_user: CurrentUser = Depends(require_human),
    db: AsyncSession = Depends(get_admin_db),
    redis: aioredis.Redis = Depends(get_redis),
) -> MessageResponse:
    """Change the current user's password. Revokes all existing sessions."""
    result = await db.execute(select(User).where(User.id == current_user.user_id).with_for_update())
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    await _require_account_proof(
        user, "change-password", body.reauth_token, body.current_password, redis
    )

    # For SRP users (auth_version 2): client must provide new salt, verifier, and key bundle
    if user.auth_version == 2:
        if not all(
            (
                body.new_srp_salt,
                body.new_srp_verifier,
                body.encrypted_private_key,
                body.private_key_nonce,
                body.encrypted_vault_key,
                body.vault_key_nonce,
                body.public_key,
                body.pbkdf2_salt,
                body.hkdf_salt,
            )
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="SRP users must provide new salt and verifier",
            )
        # Update SRP credentials
        user.srp_salt = bytes.fromhex(body.new_srp_salt)
        user.srp_verifier = bytes.fromhex(body.new_srp_verifier)

        user.hashed_password = None

        # Update re-wrapped key bundle if provided
        if body.encrypted_private_key and body.pbkdf2_salt:
            existing_ks = await get_user_key_set(db, user.id)
            if existing_ks is None:
                raise HTTPException(status_code=409, detail="Account key set is unavailable.")
            existing_ks.encrypted_private_key = base64.b64decode(body.encrypted_private_key)
            existing_ks.private_key_nonce = base64.b64decode(body.private_key_nonce or "")
            existing_ks.encrypted_vault_key = base64.b64decode(body.encrypted_vault_key or "")
            existing_ks.vault_key_nonce = base64.b64decode(body.vault_key_nonce or "")
            existing_ks.public_key = base64.b64decode(body.public_key or "")
            existing_ks.pbkdf2_salt = base64.b64decode(body.pbkdf2_salt)
            existing_ks.hkdf_salt = base64.b64decode(body.hkdf_salt or "")
    else:
        if not body.new_password:
            raise HTTPException(status_code=422, detail="A new password is required.")
        user.hashed_password = hash_password(body.new_password)

    # Revoke all existing sessions
    await revoke_user_tokens(redis, str(user.id))

    await db.commit()

    # Audit log
    try:
        async with AdminAsyncSessionLocal() as audit_db:
            await log_action(
                audit_db,
                tenant_id=user.tenant_id or uuid.UUID(int=0),
                user_id=user.id,
                action="password_change",
                resource_type="user",
                details={"ip": request.client.host if request.client else None},
                ip_address=request.client.host if request.client else None,
            )
            await audit_db.commit()
    except Exception as exc:
        logger.warning("Audit operation failed (%s)", type(exc).__name__)

    return MessageResponse(message="Password changed successfully. Please sign in again.")


@router.get("/me", response_model=UserMeResponse, summary="Get current user profile")
async def get_me(
    current_user: CurrentUser = Depends(require_human),
    db: AsyncSession = Depends(get_admin_db),
) -> UserMeResponse:
    """Return current user info from JWT payload."""
    # Fetch from DB to get latest data
    result = await db.execute(select(User).where(User.id == current_user.user_id))
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    return UserMeResponse(
        id=user.id,
        email=user.email,
        name=user.name,
        role=user.role,
        tenant_id=user.tenant_id,
        auth_version=user.auth_version or 1,
    )


# ─── Account Self-Service (Deletion & Export) ─────────────────────────────────


@router.delete(
    "/delete-my-account",
    response_model=DeleteAccountResponse,
    summary="Delete your own account and erase all PII",
)
@limiter.limit("1/minute")
async def delete_my_account(
    request: StarletteRequest,
    body: DeleteAccountRequest,
    response: Response,
    current_user: CurrentUser = Depends(require_human),
    db: AsyncSession = Depends(get_admin_db),
) -> DeleteAccountResponse:
    """Permanently delete the authenticated user's account.

    Performs full PII erasure: anonymizes audit logs, scrubs encrypted
    details, and hard-deletes the user row (CASCADE handles related
    tables). Requires typing 'DELETE' as confirmation.
    """
    from sqlalchemy import text as sa_text

    # Validate confirmation
    if body.confirmation != "DELETE":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="You must type 'DELETE' to confirm account deletion.",
        )

    # Serialize administrative membership changes before checking the target role.
    await db.execute(sa_text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
    user = (
        await db.execute(select(User).where(User.id == current_user.user_id))
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")
    await _require_account_proof(
        user, "delete-account", body.reauth_token, body.current_password, await get_redis()
    )
    if user.role == "super_admin":
        others = await db.execute(
            sa_text(
                "SELECT 1 FROM users WHERE role = 'super_admin' AND is_active AND id <> :uid LIMIT 1"
            ),
            {"uid": user.id},
        )
        if others.first() is None:
            raise HTTPException(
                status_code=403, detail="Cannot delete the last super admin account."
            )
    user_email = user.email

    # Perform account deletion
    await delete_user_account(
        db=db,
        user_id=current_user.user_id,
        tenant_id=current_user.tenant_id,
        user_email=user_email,
    )

    # Clear access token cookie (same pattern as logout)
    response.delete_cookie(
        key=ACCESS_TOKEN_COOKIE,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
    )

    return DeleteAccountResponse(
        message="Account deleted successfully. All personal data has been erased.",
        deleted=True,
    )


@router.get(
    "/export-my-data",
    summary="Export all your personal data (GDPR Art. 20)",
)
@limiter.limit("3/minute")
async def export_my_data(
    request: StarletteRequest,
    current_user: CurrentUser = Depends(require_human),
    db: AsyncSession = Depends(get_admin_db),
) -> JSONResponse:
    """Export all personal data for the authenticated user.

    Returns a JSON file containing user profile, API keys, audit logs,
    and key access log entries. Complies with GDPR Article 20
    (Right to Data Portability).
    """
    data = await export_user_data(
        db=db,
        user_id=current_user.user_id,
        tenant_id=current_user.tenant_id,
    )

    # Audit log the export action
    try:
        async with AdminAsyncSessionLocal() as audit_db:
            await log_action(
                audit_db,
                tenant_id=current_user.tenant_id or uuid.UUID(int=0),
                user_id=current_user.user_id,
                action="data_export",
                resource_type="user",
                details={"type": "gdpr_art20"},
                ip_address=request.client.host if request.client else None,
            )
            await audit_db.commit()
    except Exception as exc:
        logger.warning("Audit operation failed (%s)", type(exc).__name__)

    return JSONResponse(
        content=data,
        headers={
            "Content-Disposition": 'attachment; filename="my-data-export.json"',
        },
    )


# ─── Emergency Kit & SRP Registration ─────────────────────────────────────────


@router.get("/emergency-kit-template", summary="Generate Emergency Kit PDF template")
@limiter.limit("3/minute")
async def get_emergency_kit_template(
    request: StarletteRequest,
    current_user: CurrentUser = Depends(require_human),
    db: AsyncSession = Depends(get_admin_db),
) -> StreamingResponse:
    """Generate Emergency Kit PDF template (without Secret Key).

    The Secret Key is injected client-side. This endpoint returns
    a PDF with a placeholder that the browser fills in before
    the user downloads it.
    """
    from app.services.emergency_kit_service import generate_emergency_kit_template

    result = await db.execute(select(User).where(User.id == current_user.user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    pdf_bytes = await generate_emergency_kit_template(email=user.email)

    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'attachment; filename="The-Other-Dude-Emergency-Kit.pdf"',
        },
    )


@router.post(
    "/register-srp", response_model=MessageResponse, summary="Register SRP credentials for a user"
)
@limiter.limit("3/minute")
async def register_srp(
    request: StarletteRequest,
    body: SRPRegisterRequest,
    current_user: CurrentUser = Depends(require_human),
    db: AsyncSession = Depends(get_admin_db),
) -> MessageResponse:
    """Store SRP verifier and encrypted key set for the current user.

    Called after client-side key generation during initial setup
    or when upgrading from bcrypt to SRP.
    """
    result = await db.execute(select(User).where(User.id == current_user.user_id).with_for_update())
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if user.srp_verifier is not None:
        raise HTTPException(status_code=409, detail="SRP already registered")

    if not user.hashed_password or not verify_password(body.current_password, user.hashed_password):
        raise HTTPException(status_code=403, detail="Fresh account authentication is required.")

    # Update user with SRP credentials and clear upgrade flag
    await db.execute(
        update(User)
        .where(User.id == user.id)
        .values(
            srp_salt=bytes.fromhex(body.srp_salt),
            srp_verifier=bytes.fromhex(body.srp_verifier),
            hashed_password=None,
            auth_version=2,
            must_upgrade_auth=False,
        )
    )

    # Store encrypted key set
    await store_user_key_set(
        db=db,
        user_id=user.id,
        tenant_id=user.tenant_id,
        encrypted_private_key=base64.b64decode(body.encrypted_private_key),
        private_key_nonce=base64.b64decode(body.private_key_nonce),
        encrypted_vault_key=base64.b64decode(body.encrypted_vault_key),
        vault_key_nonce=base64.b64decode(body.vault_key_nonce),
        public_key=base64.b64decode(body.public_key),
        pbkdf2_salt=base64.b64decode(body.pbkdf2_salt),
        hkdf_salt=base64.b64decode(body.hkdf_salt),
    )

    await db.commit()

    # Audit log
    try:
        async with AdminAsyncSessionLocal() as audit_db:
            await log_key_access(
                audit_db,
                user.tenant_id or uuid.UUID(int=0),
                user.id,
                "create_key_set",
                resource_type="user_key_set",
                ip_address=request.client.host if request.client else None,
            )
            await audit_db.commit()
    except Exception as exc:
        logger.warning("Key access audit failed (%s)", type(exc).__name__)

    return MessageResponse(message="SRP credentials registered successfully")


# ─── SSE Exchange Tokens ─────────────────────────────────────────────────────


@router.post("/sse-token", summary="Issue a short-lived SSE exchange token")
async def create_sse_token(
    current_user: CurrentUser = Depends(require_human),
    redis: aioredis.Redis = Depends(get_redis),
) -> dict:
    """Issue a 30-second, single-use token for SSE connections.

    Replaces sending the full JWT in the SSE URL query parameter.
    The returned token is stored in Redis with user context and a 30s TTL.
    The SSE endpoint retrieves and deletes it on first use (single-use).
    """
    token = secrets.token_urlsafe(32)
    key = f"sse_token:{token}"
    # Store user context for the SSE endpoint to retrieve
    await redis.set(
        key,
        json.dumps(
            {
                "user_id": str(current_user.user_id),
                "tenant_id": str(current_user.tenant_id) if current_user.tenant_id else None,
                "role": current_user.role,
                "iat": current_user.issued_at,
                "exp": current_user.expires_at,
            }
        ),
        ex=30,
    )  # 30 second TTL
    return {"token": token}


# ─── Password Reset ──────────────────────────────────────────────────────────


def _hash_token(token: str) -> str:
    """SHA-256 hash a reset token so plaintext is never stored."""
    return hashlib.sha256(token.encode()).hexdigest()


async def _send_reset_email(email: str, token: str) -> None:
    """Send password reset email via unified email service."""
    from app.routers.settings import get_smtp_config
    from app.services.email_service import send_email

    reset_url = f"{settings.APP_BASE_URL}/reset-password?token={token}"
    expire_mins = settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES

    plain = (
        f"You requested a password reset for The Other Dude.\n\n"
        f"Click the link below to reset your password (valid for {expire_mins} minutes):\n\n"
        f"{reset_url}\n\n"
        f"If you did not request this, you can safely ignore this email."
    )

    from app.services.email_templates import render_email

    html = render_email(
        "Reset your password",
        "If you did not request a password reset, you can ignore this email.",
        intro=f"Use the link below to reset your password. It expires in {expire_mins} minutes.",
        reset_url=reset_url,
    )

    smtp_config = await get_smtp_config()
    await send_email(email, "TOD — Password Reset", html, plain, smtp_config)


async def _deliver_reset_email(email: str, token: str) -> None:
    """Best-effort delivery after the response, so latency does not reveal an account."""
    try:
        await _send_reset_email(email, token)
    except Exception as e:
        logger.warning("Password reset delivery failed (%s)", type(e).__name__)


@router.post(
    "/forgot-password",
    response_model=MessageResponse,
    summary="Request password reset email",
)
@limiter.limit("3/minute")
async def forgot_password(
    request: StarletteRequest,
    body: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_admin_db),
) -> MessageResponse:
    """Send a password reset link if the email exists.

    Always returns success to prevent user enumeration.
    Rate limited to 3 requests per minute per IP.
    """
    generic_msg = "If an account with that email exists, a reset link has been sent."

    result = await db.execute(
        select(User).where(User.email == body.email.lower()).with_for_update()
    )
    user = result.scalar_one_or_none()

    if not user or not user.is_active:
        return MessageResponse(message=generic_msg)

    # Generate a secure token
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token)
    expires_at = datetime.now(UTC) + timedelta(minutes=settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES)

    # Insert token record (using raw SQL to avoid importing the model globally)
    from sqlalchemy import text

    # Only the newest link stays usable. The account row is locked above.
    await db.execute(
        text(
            "UPDATE password_reset_tokens SET used_at = now() "
            "WHERE user_id = :user_id AND used_at IS NULL"
        ),
        {"user_id": user.id},
    )
    await db.execute(
        text(
            "INSERT INTO password_reset_tokens (user_id, token_hash, expires_at) "
            "VALUES (:user_id, :token_hash, :expires_at)"
        ),
        {"user_id": user.id, "token_hash": token_hash, "expires_at": expires_at},
    )
    await db.commit()

    background_tasks.add_task(_deliver_reset_email, user.email, raw_token)

    return MessageResponse(message=generic_msg)


@router.post(
    "/reset-password",
    response_model=MessageResponse,
    summary="Reset password with token",
)
@limiter.limit("5/minute")
async def reset_password(
    request: StarletteRequest,
    body: ResetPasswordRequest,
    db: AsyncSession = Depends(get_admin_db),
) -> MessageResponse:
    """Validate the reset token and update the user's password.

    Rate limited to 5 requests per minute per IP.
    """
    from sqlalchemy import text

    token_hash = _hash_token(body.token)

    # Lock the account first so distinct outstanding links serialize in the same order.
    account = await db.execute(
        text(
            "SELECT u.id FROM users u JOIN password_reset_tokens t ON t.user_id = u.id "
            "WHERE t.token_hash = :token_hash AND u.is_active FOR UPDATE OF u"
        ),
        {"token_hash": token_hash},
    )
    uid = account.scalar_one_or_none()
    consumed = await db.execute(
        text(
            "UPDATE password_reset_tokens SET used_at = now() WHERE user_id = :uid "
            "AND token_hash = :token_hash AND used_at IS NULL AND expires_at > clock_timestamp() RETURNING id"
        ),
        {"uid": uid, "token_hash": token_hash},
    )
    if consumed.scalar_one_or_none() is None:
        raise HTTPException(status_code=400, detail="Invalid or expired reset token.")

    # Validate password strength (minimum 8 characters)
    if len(body.new_password) < 8:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Password must be at least 8 characters.",
        )

    # Update the user's password and clear SRP credentials for re-registration.
    # The bcrypt hash is kept as a temporary credential for the upgrade flow:
    # user logs in with bcrypt -> gets temp session -> registers SRP -> done.
    new_hash = hash_password(body.new_password)
    await db.execute(
        text(
            "UPDATE users SET hashed_password = :pw, auth_version = 1, "
            "must_upgrade_auth = true, srp_salt = NULL, srp_verifier = NULL, "
            "updated_at = now() WHERE id = :uid"
        ),
        {"pw": new_hash, "uid": uid},
    )

    # Mark token as used
    await db.execute(
        text(
            "UPDATE password_reset_tokens SET used_at = now() WHERE user_id = :uid AND used_at IS NULL"
        ),
        {"uid": uid},
    )

    await revoke_user_tokens(await get_redis(), str(uid))
    await db.commit()

    # Audit log
    try:
        async with AdminAsyncSessionLocal() as audit_db:
            await log_action(
                audit_db,
                tenant_id=uuid.UUID(int=0),
                user_id=uid,
                action="password_reset",
                resource_type="auth",
                ip_address=request.client.host if request.client else None,
            )
            await audit_db.commit()
    except Exception as exc:
        logger.warning("Audit operation failed (%s)", type(exc).__name__)

    return MessageResponse(message="Password has been reset successfully.")
