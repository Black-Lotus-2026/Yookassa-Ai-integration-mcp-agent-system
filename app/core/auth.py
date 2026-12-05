from datetime import timedelta
from hashlib import scrypt, sha256
from hmac import compare_digest
from secrets import token_hex, token_urlsafe

from sqlalchemy import delete, select

from app.core.context import Actor, OperationError, Scope
from app.core.db import utcnow
from app.core.models import Integration, LoginSession, Membership, Organization, User

COOKIE = "operations_session"
LIFETIME = timedelta(hours=12)


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or token_hex(16)
    digest = scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return f"{salt}:{digest.hex()}"


def token_hash(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def active_integration(db, organization, settings):
    if settings.app_mode == "demo":
        shop_key = organization.slug
    elif organization.slug == settings.yookassa_test_organization:
        shop_key = settings.yookassa_test_shop_id
    else:
        return None
    return db.scalar(
        select(Integration).where(
            Integration.organization_id == organization.id,
            Integration.source == settings.app_mode,
            Integration.shop_key == shop_key,
        )
    )


def login(sessions, settings, *, username, password, organization_slug):
    with sessions.begin() as db:
        user = db.scalar(select(User).where(User.login == username))
        stored = user.password_hash if user else ""
        salt = stored.split(":", 1)[0] if user else "0" * 32
        password_matches = compare_digest(hash_password(password, salt), stored)
        organization = db.scalar(select(Organization).where(Organization.slug == organization_slug))
        if not password_matches or organization is None or db.get(Membership, (organization.id, user.id)) is None:
            raise OperationError(401, "Проверьте логин, пароль и организацию.")
        if (
            settings.app_mode == "yookassa_test"
            and compare_digest(hash_password(settings.demo_password.get_secret_value(), salt), stored) is False
        ):
            # Test mode is available only to accounts seeded with the configured password.
            raise OperationError(
                403, "Вход для тестового магазина требует учётной записи, подготовленной для этого режима."
            )
        integration = active_integration(db, organization, settings)
        if integration is None:
            raise OperationError(403, "Для организации нет подключения в выбранном режиме.")
        db.execute(delete(LoginSession).where(LoginSession.expires_at <= utcnow()))
        token = token_urlsafe(32)
        session = LoginSession(
            token_hash=token_hash(token),
            csrf_token=token_urlsafe(32),
            user_id=user.id,
            organization_id=organization.id,
            integration_id=integration.id,
            expires_at=utcnow() + LIFETIME,
        )
        db.add(session)
    return token, session


def get_actor(sessions, settings, token, request_id):
    if not token:
        raise OperationError(401, "Войдите в рабочий кабинет.")
    with sessions() as db:
        login_session = db.get(LoginSession, token_hash(token))
        if login_session is None or login_session.expires_at <= utcnow():
            raise OperationError(401, "Войдите в рабочий кабинет.")
        organization = db.get(Organization, login_session.organization_id)
        member = db.get(Membership, (organization.id, login_session.user_id))
        user = db.get(User, login_session.user_id)
        integration = active_integration(db, organization, settings)
        if integration is None or integration.id != login_session.integration_id:
            raise OperationError(403, "Для организации нет подключения в выбранном режиме.")
        return Actor(
            Scope(organization.id, integration.id, integration.source),
            user.id,
            user.name,
            member.role,
            organization.name,
            login_session.csrf_token,
            request_id,
        )


def logout(sessions, token):
    with sessions.begin() as db:
        db.execute(delete(LoginSession).where(LoginSession.token_hash == token_hash(token)))
