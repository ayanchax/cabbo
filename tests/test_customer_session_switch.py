"""Session-switch transaction regressions without app settings or external services.

SQLite checks transaction behavior; MySQL compilation checks lock placement.
Actual concurrent MySQL execution must also be checked before production rollout.
"""
import ast
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, StrictBool, ValidationError
from sqlalchemy import Boolean, Column, DateTime, Integer, String, create_engine, select
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Session, declarative_base

ROOT = Path(__file__).resolve().parents[1]
Base = declarative_base()


def load(path, name, scope):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    node = next(n for n in tree.body if getattr(n, "name", None) == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), path, "exec"), scope)
    return scope[name]


class Customer(Base):
    __tablename__ = "customers"
    id = Column(String, primary_key=True)
    phone_number = Column(String, unique=True)
    is_active = Column(Boolean, default=True)
    is_suspended = Column(Boolean, default=False)


class CustomerSession(Base):
    __tablename__ = "customer_sessions"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    customer_id = Column(String)
    token_hash = Column(String, unique=True)
    last_seen_at = Column(DateTime)
    expires_at = Column(DateTime)
    is_active = Column(Boolean, default=True)
    revoked_at = Column(DateTime)
    user_agent = Column(String)
    ip_address = Column(String)


class OTP(Base):
    __tablename__ = "otp"
    phone_number = Column(String, primary_key=True)
    otp_hash = Column(String)
    expires_at = Column(DateTime)
    attempts = Column(Integer, default=0)


class LoginError(Exception):
    def __init__(self, message, status_code=400, error_code=None, **extra):
        self.status_code = status_code
        self.error_code = error_code
        self.extra = extra


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class SessionSwitchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.statements = []

        def execute(statement):
            self.statements.append(statement)
            return self.session.execute(statement)

        async def delete(row):
            self.session.delete(row)

        self.db = SimpleNamespace(
            execute=AsyncMock(side_effect=execute), delete=delete, add=self.session.add,
            commit=AsyncMock(side_effect=self.session.commit),
            rollback=AsyncMock(side_effect=self.session.rollback),
        )
        self.scope = dict(
            datetime=datetime, timezone=timezone, Request=Request, AsyncSession=object,
            select=select, Customer=Customer, CustomerSession=CustomerSession,
            PreOnboardingCustomer=OTP, generate_simple_hash=digest, hash_session_token=digest,
            generate_session_token=lambda: uuid.uuid4().hex, MAX_ATTEMPTS=3,
            CabboException=LoginError, ALREADY_LOGGED_IN="ALREADY_LOGGED_IN",
            INVALID_OTP="INVALID_OTP", PHONE_NOT_REGISTERED="PHONE_NOT_REGISTERED",
            SESSION_CREATION_FAILED="SESSION_CREATION_FAILED",
            CUSTOMER_SESSION_COOKIE_NAME="session", CUSTOMER_SESSION_LIFETIME=timedelta(days=30),
            get_client_ip=lambda request: "127.0.0.1",
        )
        load("src/services/otp_service.py", "a_verify_otp", self.scope)
        load("src/services/auth/customer_login_service.py", "session_switch_required", self.scope)
        self.login = load("src/services/auth/customer_login_service.py", "complete_customer_login", self.scope)
        self.session.add(Customer(id="customer", phone_number="123"))
        self.old = CustomerSession(customer_id="customer", token_hash=digest("old"),
                                   expires_at=datetime.now(timezone.utc) + timedelta(days=1))
        self.session.add(self.old)
        self.add_otp()
        self.session.commit()

    def add_otp(self):
        self.session.add(OTP(**dict(phone_number="123", otp_hash=digest("1234"),
                                   expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
                                   attempts=0)))

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    async def run_login(self, otp="1234", consent=True, cookie=None):
        request = Request({"type": "http", "headers": [(b"cookie", f"session={cookie}".encode())] if cookie else []})
        return await self.login(request, "123", otp, consent, self.db)

    def active(self):
        return self.session.execute(select(CustomerSession).where(CustomerSession.is_active.is_(True))).scalars().all()

    async def test_switch_revokes_old_session_and_consumes_otp(self):
        token, customer_id = await self.run_login()
        self.assertEqual(customer_id, "customer")
        self.assertFalse(self.old.is_active)
        self.assertIsNotNone(self.old.revoked_at)
        self.assertEqual([s.token_hash for s in self.active()], [digest(token)])
        self.assertIsNone(self.session.get(OTP, "123"))
        self.db.commit.assert_awaited_once()

    async def test_missing_consent_keeps_session_and_otp(self):
        with self.assertRaises(LoginError) as caught:
            await self.run_login(consent=False)
        self.assertEqual(caught.exception.extra, {"consent_required": True})
        self.assertEqual(caught.exception.status_code, 409)
        self.assertTrue(self.old.is_active)
        self.assertIsNotNone(self.session.get(OTP, "123"))

    async def test_wrong_otp_preserves_session_and_records_attempt(self):
        with self.assertRaises(LoginError):
            await self.run_login(otp="wrong")
        self.assertTrue(self.old.is_active)
        self.assertEqual(self.session.get(OTP, "123").attempts, 1)

    async def test_exhausted_attempts_delete_otp_only(self):
        self.session.get(OTP, "123").attempts = 2
        self.session.commit()
        with self.assertRaises(LoginError):
            await self.run_login(otp="wrong")
        self.assertTrue(self.old.is_active)
        self.assertIsNone(self.session.get(OTP, "123"))

    async def test_expired_otp_preserves_session(self):
        self.session.get(OTP, "123").expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.session.commit()
        with self.assertRaises(LoginError):
            await self.run_login()
        self.assertTrue(self.old.is_active)
        self.assertIsNone(self.session.get(OTP, "123"))

    async def test_failed_replacement_rolls_back_revocation_and_otp_consumption(self):
        def fail_commit():
            self.session.flush()
            raise RuntimeError("simulated commit failure")
        self.db.commit.side_effect = fail_commit
        with self.assertRaises(LoginError) as caught:
            await self.run_login()
        self.assertEqual(caught.exception.error_code, "SESSION_CREATION_FAILED")
        self.assertTrue(self.old.is_active)
        self.assertIsNone(self.old.revoked_at)
        self.assertIsNotNone(self.session.get(OTP, "123"))
        self.assertEqual(len(self.active()), 1)

    async def test_replay_cannot_create_another_session(self):
        await self.run_login()
        with self.assertRaises(LoginError) as caught:
            await self.run_login()
        self.assertEqual(caught.exception.error_code, "INVALID_OTP")
        self.assertEqual(len(self.active()), 1)

    async def test_normal_login_without_active_session_requires_no_consent(self):
        self.old.is_active = False
        self.session.commit()
        await self.run_login(consent=False)
        self.assertEqual(len(self.active()), 1)

    async def test_same_browser_can_rotate_session_without_switch_consent(self):
        await self.run_login(consent=False, cookie="old")
        self.assertFalse(self.old.is_active)
        self.assertEqual(len(self.active()), 1)

    async def test_switch_revokes_all_legacy_active_sessions(self):
        self.session.add(CustomerSession(customer_id="customer", token_hash=digest("other"),
                                        expires_at=datetime.now(timezone.utc) + timedelta(days=1)))
        self.session.commit()
        await self.run_login()
        self.assertEqual(len(self.active()), 1)

    async def test_suspended_customer_cannot_switch(self):
        self.session.get(Customer, "customer").is_suspended = True
        self.session.commit()
        with self.assertRaises(LoginError):
            await self.run_login()
        self.assertTrue(self.old.is_active)
        self.assertIsNotNone(self.session.get(OTP, "123"))

    async def test_mysql_locks_customer_before_sessions_and_otp(self):
        await self.run_login()
        sql = [str(s.compile(dialect=mysql.dialect())) for s in self.statements[:3]]
        for statement, table in zip(sql, ("customers", "customer_sessions", "otp")):
            self.assertIn(f"FROM {table}", statement)
            self.assertIn("FOR UPDATE", statement)

    async def test_default_otp_verification_still_commits_for_onboarding(self):
        valid, _ = await self.scope["a_verify_otp"]("123", "1234", self.db)
        self.assertTrue(valid)
        self.db.commit.assert_awaited_once()
        self.assertIsNone(self.session.get(OTP, "123"))


class ConsentContractTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = dict(BaseModel=BaseModel, StrictBool=StrictBool)
        for name in ("CustomerLoginRequest", "CustomerSessionSwitchRequest"):
            load("src/models/customer/customer_schema.py", name, self.scope)
        self.send = AsyncMock(return_value={"message": "OTP sent"})
        self.scope.update(
            router=APIRouter(), Request=Request, AsyncSession=object, Depends=Depends,
            a_yield_mysql_session=lambda: None, CabboException=LoginError,
            validate_customer_login_payload=lambda payload: payload,
            a_get_customer_by_phone_number=AsyncMock(return_value=SimpleNamespace(id="customer")),
            _send_login_otp=self.send,
            CustomerOnboardInitiationRequest=BaseModel,
            get_existing_active_session=AsyncMock(return_value=SimpleNamespace(token_hash=digest("old"))),
            hash_session_token=digest, CUSTOMER_SESSION_COOKIE_NAME="session",
            RoleEnum=SimpleNamespace(customer="customer"),
            session_switch_required=lambda: LoginError("Consent required", error_code="ALREADY_LOGGED_IN", consent_required=True),
        )
        self.initiate = load("src/api/v1/endpoints/auth.py", "initiate_session_switch", self.scope)
        self.normal_initiate = load("src/api/v1/endpoints/auth.py", "initiate_login", self.scope)

    async def test_false_consent_sends_no_otp(self):
        payload = self.scope["CustomerSessionSwitchRequest"](phone_number="123", consent=False)
        with self.assertRaises(LoginError):
            await self.initiate(None, payload, None)
        self.send.assert_not_awaited()

    async def test_true_consent_only_sends_otp(self):
        payload = self.scope["CustomerSessionSwitchRequest"](phone_number="123", consent=True)
        await self.initiate(None, payload, None)
        self.send.assert_awaited_once_with(None, "123", None)

    def test_consent_requires_explicit_boolean(self):
        for model, field in (("CustomerSessionSwitchRequest", "consent"), ("CustomerLoginRequest", "switch_session")):
            with self.assertRaises(ValidationError):
                self.scope[model](phone_number="123", otp="1234", **{field: "true"})

    async def test_same_browser_restores_authentication_without_otp(self):
        request = Request({"type": "http", "headers": [(b"cookie", b"session=old")]})
        result = await self.normal_initiate(request, SimpleNamespace(phone_number="123"), None)
        self.assertTrue(result["authenticated"])
        self.send.assert_not_awaited()

    async def test_other_browser_gets_consent_challenge_without_otp(self):
        request = Request({"type": "http", "headers": [(b"cookie", b"session=wrong")]})
        with self.assertRaises(LoginError) as caught:
            await self.normal_initiate(request, SimpleNamespace(phone_number="123"), None)
        self.assertTrue(caught.exception.extra["consent_required"])
        self.send.assert_not_awaited()

    async def test_normal_initiation_sends_otp_without_active_session(self):
        self.scope["get_existing_active_session"].return_value = None
        request = Request({"type": "http", "headers": []})
        await self.normal_initiate(request, SimpleNamespace(phone_number="123"), None)
        self.send.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
