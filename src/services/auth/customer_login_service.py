"""OTP login and consent-based session replacement in one transaction."""
from datetime import datetime, timezone

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.constants import APP_NAME
from core.exceptions import (
    ALREADY_LOGGED_IN, INVALID_OTP, OTP_SEND_FAILED, PHONE_NOT_REGISTERED,
    SESSION_CREATION_FAILED, CabboException,
)
from core.security import generate_session_token, hash_session_token
from models.customer.customer_orm import Customer, CustomerSession
from services.auth.session_constants import CUSTOMER_SESSION_COOKIE_NAME, CUSTOMER_SESSION_LIFETIME
from services.message_service import send_otp
from services.otp_rate_limit_service import assert_otp_send_allowed, get_client_ip, record_otp_send
from services.otp_service import OTP_EXPIRY_MINUTES, OTP_RESEND_INTERVAL_SECONDS, OTPFlow, a_delete_otp, a_generate_otp, a_verify_otp


def session_switch_required() -> CabboException:
    return CabboException(
        "You are already signed in elsewhere. Continue here and sign out your previous session?",
        status_code=409,
        error_code=ALREADY_LOGGED_IN,
        consent_required=True,
    )


async def complete_customer_login(
    request: Request, phone_number: str, otp: str, switch_session: bool, db: AsyncSession,
) -> tuple[str, str]:
    try:
        # Serialize all logins for this customer, including when no session exists yet.
        # Locking only session rows would leave the first-login race unprotected.
        result = await db.execute(
            select(Customer).where(
                Customer.phone_number == phone_number,
                Customer.is_active.is_(True),
                Customer.is_suspended.is_(False),
            ).with_for_update()
        )
        customer = result.scalar_one_or_none()
        if customer is None:
            raise CabboException("Phone number not registered.", status_code=404, error_code=PHONE_NOT_REGISTERED)

        now = datetime.now(timezone.utc)
        result = await db.execute(
            select(CustomerSession).where(
                CustomerSession.customer_id == customer.id,
                CustomerSession.is_active.is_(True),
                CustomerSession.revoked_at.is_(None),
                CustomerSession.expires_at > now,
            ).with_for_update()
        )
        active_sessions = result.scalars().all()
        cookie = request.cookies.get(CUSTOMER_SESSION_COOKIE_NAME)
        cookie_hash = hash_session_token(cookie) if cookie else None
        if any(session.token_hash != cookie_hash for session in active_sessions) and not switch_session:
            # If existing session is there but the cookie doesn't match, it means the user is trying to log in from a different device or browser and have not consented yet to session switching. In this case, we require consent to switch sessions.
            raise session_switch_required()

        #At this point, either there are no active sessions or the user has consented to switch sessions. Proceed with OTP verification and session creation.
        valid, message = await a_verify_otp(phone_number, otp, db, commit=False)
        if not valid:
            # Persist failed-attempt accounting/expiry cleanup without changing sessions.
            await db.commit()
            raise CabboException(message, status_code=400, error_code=INVALID_OTP)

        raw_token = generate_session_token()
        for session in active_sessions:
            session.is_active = False
            session.revoked_at = now
        customer_id = customer.id
        db.add(CustomerSession(
            customer_id=customer_id,
            token_hash=hash_session_token(raw_token),
            last_seen_at=now,
            expires_at=now + CUSTOMER_SESSION_LIFETIME,
            user_agent=request.headers.get("user-agent"),
            ip_address=get_client_ip(request),
        ))
        await db.commit()
        return raw_token, customer_id
    except CabboException:
        await db.rollback()
        raise
    except Exception as exc:
        await db.rollback()
        raise CabboException(
            "Failed to create session for customer.", status_code=500,
            error_code=SESSION_CREATION_FAILED,
        ) from exc



async def send_login_otp(request: Request, phone_number: str, db: AsyncSession):

    client_ip = get_client_ip(request)
    assert_otp_send_allowed(phone_number=phone_number, client_ip=client_ip)
    otp, _, _, last_sent_at = await a_generate_otp(phone_number, db)
    message = f"Your {APP_NAME} OTP is {otp}. Please use it to login into your account. This OTP is valid for {str(OTP_EXPIRY_MINUTES)} minutes."
    if send_otp(
        to_number=phone_number,
        message=message,
        otp=otp,
        expires_in=str(OTP_EXPIRY_MINUTES),
        flow=OTPFlow.LOGIN,
    ):
        record_otp_send(phone_number=phone_number, client_ip=client_ip)
        return {
            "message": "OTP sent to phone number.",
            "phone_number": phone_number,
            "last_sent_at": last_sent_at,
            "resend_interval_seconds": OTP_RESEND_INTERVAL_SECONDS,
        }
    else:
        await a_delete_otp(phone_number, db)
        raise CabboException(
            "Failed to send OTP. Please try again later.",
            status_code=500,
            error_code=OTP_SEND_FAILED,
        )
