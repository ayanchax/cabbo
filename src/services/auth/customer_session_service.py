from datetime import datetime, timedelta, timezone
import logging

from sqlalchemy import case, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core.exceptions import SESSION_CREATION_FAILED, CabboException
from db.database import AsyncSessionLocal
from models.customer.customer_orm import CustomerSession
from models.customer.customer_schema import CustomerSessionSchema
from services.auth.session_constants import (
    CUSTOMER_SESSION_LIFETIME,
)
from utils.utility import as_utc_datetime

log = logging.getLogger(__name__)


async def create_customer_session(payload: CustomerSessionSchema, db: AsyncSession):
    try:
        if not payload.expires_at:
            now = datetime.now(timezone.utc)
            payload.expires_at = now + CUSTOMER_SESSION_LIFETIME
        db.add(
            CustomerSession(**payload.model_dump(exclude_none=True, exclude_unset=True))
        )  # Use model_dump() to convert Pydantic model to dict
        await db.commit()
        log.info("Session created for customer")
        return True

    except Exception as e:
        await db.rollback()
        log.error(f"Error creating session for customer {payload.customer_id}: {e}")
        raise CabboException(
            message="Failed to create a session for customer",
            error_code=SESSION_CREATION_FAILED,
            status_code=500,
        )


async def revoke_customer_session(
    db: AsyncSession, token_hash: str, now: datetime | None = None
) -> bool:
    now = now or datetime.now(timezone.utc)
    current_customer_session = await get_customer_session(
        db, token_hash=token_hash, now=now
    )
    if not current_customer_session:
        return False
    try:
        current_customer_session.is_active = False
        current_customer_session.revoked_at = now
        await db.commit()
        return True
    except Exception:
        await db.rollback()
        return False


async def get_customer_session(
    db: AsyncSession, token_hash: str, now: datetime | None = None
):
    now = now or datetime.now(timezone.utc)
    result = await db.execute(
        select(CustomerSession).where(
            CustomerSession.token_hash == token_hash,
            CustomerSession.revoked_at.is_(None),  # Not revoked
            CustomerSession.is_active.is_(True),
            CustomerSession.expires_at > now,
        )
    )
    customer_session = result.scalar_one_or_none()
    return customer_session


async def update_customer_session_last_seen(
    db: AsyncSession,
    customer_session: CustomerSession,
    now: datetime | None = None,
    update_threshold_minutes=15,
) -> bool:
    now = as_utc_datetime(now or datetime.now(timezone.utc))
    last_seen_at = as_utc_datetime(customer_session.last_seen_at)
    if last_seen_at > now - timedelta(minutes=update_threshold_minutes):
        return # Do not update if last seen was updated in the last `update_threshold_minutes` minutes.
    try:
        customer_session.last_seen_at = now
        await db.commit()
        return True
    except Exception as e:
        await db.rollback()
        return False


async def get_existing_active_customer_session(
    customer_id: str, db: AsyncSession, now: datetime | None = None
):
    now = now or datetime.now(timezone.utc)
    result = await db.execute(
            select(CustomerSession).where(
                CustomerSession.customer_id == customer_id,
                CustomerSession.revoked_at.is_(None),  # Not revoked
                CustomerSession.is_active.is_(True),
                CustomerSession.expires_at > now,
            ).order_by(CustomerSession.last_seen_at.desc())
            # We order by last_seen_at descending to get the most recently active session first.
        )
    # Legacy/concurrent logins may have left multiple active sessions, pick the latest one
    customer_session = result.scalars().first()
    return customer_session


async def get_existing_expired_customer_sessions(
    customer_id: str, db: AsyncSession, now: datetime | None = None
):
    now = now or datetime.now(timezone.utc)
    result = await db.execute(
        select(CustomerSession).where(
            CustomerSession.customer_id == customer_id,
            CustomerSession.expires_at < now,
            or_(
                CustomerSession.revoked_at.is_(None),
                CustomerSession.is_active.is_(True),
            ),
        )
    )
    return result.scalars().all()


async def revoke_expired_customer_sessions(
    customer_id: str,
    db: AsyncSession,
    now: datetime | None = None,
) -> int:
    now = now or datetime.now(timezone.utc)
    try:
        result = await db.execute(
            update(CustomerSession)
            .where(
                CustomerSession.customer_id == customer_id,
                CustomerSession.expires_at < now,
                or_(
                    CustomerSession.revoked_at.is_(None),
                    CustomerSession.is_active.is_(True),
                ),
            )
            .values(
                is_active=False,
                revoked_at=case(
                    (CustomerSession.revoked_at.is_(None), now),
                    else_=CustomerSession.revoked_at,
                ),
            )
        )
        await db.commit()
        revoked_count = result.rowcount or 0
        log.info(
            "Revoked expired customer sessions",
            extra={"customer_id": customer_id, "revoked_count": revoked_count},
        )
        return revoked_count
    except Exception as e:
        await db.rollback()
        log.error(
            f"Failed to revoke expired customer sessions for customer {customer_id}: {e}"
        )
        return 0


async def revoke_expired_customer_sessions_in_background(customer_id: str) -> None:
    async with AsyncSessionLocal() as db:
        await revoke_expired_customer_sessions(customer_id=customer_id, db=db)
