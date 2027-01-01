import asyncio
import hashlib
import html
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Annotated

import mailtrap as mt
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from limits import RateLimitItem
from limits import parse as parse_limit
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session
from starlette import status

from app.config import settings
from app.database import get_db
from app.limiter import limiter
from app.models import PasswordResetToken, Users
from app.security import NewPassword, hash_password

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

TOKEN_EXPIRY_MINUTES = 15
# Caps how many reset emails one inbox can be sent, however many IPs ask.
EMAIL_RATE_LIMIT = parse_limit("3/hour")
# Same idea for "password changed" notices: signup doesn't verify addresses, so
# repeated password changes could otherwise flood someone else's inbox.
CHANGED_EMAIL_RATE_LIMIT = parse_limit("5/hour")

db_dependency = Annotated[Session, Depends(get_db)]


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _send_reset_email(to_email: str, to_name: str, reset_url: str) -> None:
    if not settings.MAILTRAP_API_KEY:
        logger.warning("MAILTRAP_API_KEY not set — skipping email send for %s", to_email)
        return

    client = mt.MailtrapClient(token=settings.MAILTRAP_API_KEY)
    mail = mt.Mail(
        sender=mt.Address(email=settings.FROM_EMAIL, name=settings.FROM_NAME),
        to=[mt.Address(email=to_email, name=to_name)],
        subject="Reset your GolfMapper password",
        text=(
            f"Hi {to_name},\n\n"
            "We received a request to reset your GolfMapper password.\n\n"
            f"Click the link below to set a new password (valid for {TOKEN_EXPIRY_MINUTES} minutes):\n\n"
            f"{reset_url}\n\n"
            "If you didn't request this, you can safely ignore this email.\n\n"
            "— The GolfMapper Team"
        ),
        html=(
            f"<p>Hi {html.escape(to_name)},</p>"
            "<p>We received a request to reset your GolfMapper password.</p>"
            f'<p><a href="{reset_url}">Reset my password</a></p>'
            f"<p>This link is valid for {TOKEN_EXPIRY_MINUTES} minutes. "
            "If you didn't request this, ignore this email.</p>"
            "<p>— The GolfMapper Team</p>"
        ),
        category="Password Reset",
    )
    client.send(mail)
    logger.info("Password reset email sent to %s", to_email)


def _send_password_changed_email(to_email: str, to_name: str) -> None:
    if not settings.MAILTRAP_API_KEY:
        logger.warning("MAILTRAP_API_KEY not set — skipping email send for %s", to_email)
        return

    # APP_BASE_URL may be unset; the notice is still worth sending without a link.
    forgot_url = f"{settings.APP_BASE_URL}/forgot-password" if settings.APP_BASE_URL else ""
    advice = "If this wasn't you, reset your password right away"

    client = mt.MailtrapClient(token=settings.MAILTRAP_API_KEY)
    mail = mt.Mail(
        sender=mt.Address(email=settings.FROM_EMAIL, name=settings.FROM_NAME),
        to=[mt.Address(email=to_email, name=to_name)],
        subject="Your GolfMapper password was changed",
        text=(
            f"Hi {to_name},\n\n"
            "The password for your GolfMapper account was just changed.\n\n"
            f"{advice}{f': {forgot_url}' if forgot_url else '.'}\n\n"
            "— The GolfMapper Team"
        ),
        html=(
            f"<p>Hi {html.escape(to_name)},</p>"
            "<p>The password for your GolfMapper account was just changed.</p>"
            + (f'<p>{advice}: <a href="{forgot_url}">Reset my password</a></p>' if forgot_url else f"<p>{advice}.</p>")
            + "<p>— The GolfMapper Team</p>"
        ),
        category="Password Changed",
    )
    client.send(mail)
    logger.info("Password changed email sent to %s", to_email)


def _send_password_changed_email_background(user_id: int, to_email: str, to_name: str) -> None:
    try:
        _send_password_changed_email(to_email=to_email, to_name=to_name)
    except Exception as e:
        logger.error("Password changed email failed for user_id=%s: %s", user_id, e)


def queue_password_changed_email(background_tasks: BackgroundTasks, user: Users) -> None:
    """Tell the account owner their password changed. Call after the change is committed."""
    if not _within_email_rate_limit(user.email, CHANGED_EMAIL_RATE_LIMIT, "password-changed-email"):
        logger.warning("Password changed email rate limited for user_id=%s", user.id)
        return
    background_tasks.add_task(
        _send_password_changed_email_background,
        user.id,
        user.email,
        user.first_name or user.username,
    )


def _within_email_rate_limit(email: str, limit: RateLimitItem, namespace: str) -> bool:
    if not limiter.enabled:
        return True
    return limiter.limiter.hit(limit, namespace, _hash_token(email.lower()))


def discard_reset_tokens(db: Session, user_id: int) -> None:
    """Cancel the user's unused reset links. The caller commits."""
    db.query(PasswordResetToken).filter(
        PasswordResetToken.user_id == user_id,
        PasswordResetToken.used == False,  # noqa: E712
    ).delete()


def _send_reset_email_background(user_id: int, to_email: str, to_name: str, reset_url: str) -> None:
    # Runs after the response is already sent (see forgot_password) so its
    # variable duration — dominated by the outbound Mailtrap call — can't
    # leak whether the email was registered through response timing.
    try:
        _send_reset_email(to_email=to_email, to_name=to_name, reset_url=reset_url)
    except Exception as e:
        # Catch everything, network errors included: the failure should be logged
        # with the user's ID, not surface as an unhandled background-task error.
        logger.error("Password reset email failed for user_id=%s: %s", user_id, e)


class ForgotPasswordRequest(BaseModel):
    email: str


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: NewPassword


MIN_RESPONSE_SECONDS = 0.2


@router.post("/forgot-password", status_code=status.HTTP_200_OK)
@limiter.limit("5/minute")
async def forgot_password(
    request: Request,
    body: ForgotPasswordRequest,
    db: db_dependency,
    background_tasks: BackgroundTasks,
):
    if not settings.APP_BASE_URL:
        # Refuse rather than falling back to a hardcoded URL, which would
        # send links pointing at the wrong environment.
        logger.warning("APP_BASE_URL not set — password reset emails are disabled")
        return {"message": "If that email is registered, a reset link has been sent."}

    # Both branches below only do bounded, roughly-constant-time work (a
    # couple of indexed queries plus a write); the actual email send — the
    # slow, network-latency-dependent part that would otherwise leak account
    # existence through response timing — is deferred to a background task
    # that runs after the response has already gone out. The elapsed-time
    # padding at the bottom absorbs whatever small variance is left.
    start = time.monotonic()

    # Always return success to avoid user enumeration. Over the per-email limit
    # we do nothing, which leaves any link already sent still usable.
    # The limit counts every address, registered or not, so hitting it says
    # nothing about whether an account exists.
    user = None
    if _within_email_rate_limit(body.email, EMAIL_RATE_LIMIT, "forgot-password-email"):
        user = db.query(Users).filter(func.lower(Users.email) == body.email.lower()).first()
    if user:
        # Invalidate any existing unused tokens for this user
        discard_reset_tokens(db, user.id)

        raw_token = secrets.token_urlsafe(32)
        token_hash = _hash_token(raw_token)
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=TOKEN_EXPIRY_MINUTES)

        db.add(PasswordResetToken(user_id=user.id, token_hash=token_hash, expires_at=expires_at))
        db.commit()
        logger.info("Password reset requested for user_id=%s", user.id)

        # In the fragment, not the query string, so it never reaches server logs.
        reset_url = f"{settings.APP_BASE_URL}/reset-password#token={raw_token}"
        background_tasks.add_task(
            _send_reset_email_background,
            user.id,
            user.email,
            user.first_name or user.username,
            reset_url,
        )

    elapsed = time.monotonic() - start
    if elapsed < MIN_RESPONSE_SECONDS:
        await asyncio.sleep(MIN_RESPONSE_SECONDS - elapsed)

    return {"message": "If that email is registered, a reset link has been sent."}


@router.post("/reset-password", status_code=status.HTTP_200_OK)
@limiter.limit("10/minute")
async def reset_password(
    request: Request,
    body: ResetPasswordRequest,
    db: db_dependency,
    background_tasks: BackgroundTasks,
):
    token_hash = _hash_token(body.token)
    now = datetime.now(timezone.utc)

    reset_token = (
        db.query(PasswordResetToken)
        .filter(
            PasswordResetToken.token_hash == token_hash,
            PasswordResetToken.used == False,  # noqa: E712
            PasswordResetToken.expires_at > now,
        )
        .first()
    )

    if not reset_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset link.",
        )

    user = db.query(Users).filter(Users.id == reset_token.user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset link.",
        )

    user.hashed_password = hash_password(body.new_password)
    user.token_version += 1
    reset_token.used = True
    db.commit()
    queue_password_changed_email(background_tasks, user)

    logger.info("Password reset completed for user_id=%s", user.id)
    return {"message": "Password updated successfully."}
