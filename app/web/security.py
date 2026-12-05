import re
from hmac import compare_digest
from urllib.parse import urlsplit

from fastapi import Request

from app.core import auth
from app.core.context import OperationError


def session_cookie_name(request):
    return auth.COOKIE if request.app.state.settings.app_mode == "demo" else f"{auth.COOKIE}_yookassa"


def actor(request: Request):
    user = auth.get_actor(
        request.app.state.sessions,
        request.app.state.settings,
        request.cookies.get(session_cookie_name(request)),
        request.state.request_id,
    )
    request.state.actor = user
    return user


def protect_origin(request):
    origin = request.headers.get("origin")
    if origin is not None:
        parsed = urlsplit(origin)
        if (parsed.scheme, parsed.netloc) != (request.url.scheme, request.url.netloc):
            raise OperationError(403, "Источник запроса не совпадает с адресом кабинета.")


def verify_csrf(request, expected, actual):
    protect_origin(request)
    if not isinstance(actual, str) or not actual.isascii() or not compare_digest(actual, expected):
        raise OperationError(403, "Срок формы истёк. Обновите страницу и повторите действие.")


def request_key(raw):
    if raw is not None and (raw.startswith("seed-") or re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", raw) is None):
        raise OperationError(422, "Некорректный ключ запроса.")
    return raw


def set_session_cookie(response, request, token):
    response.set_cookie(
        session_cookie_name(request),
        token,
        max_age=int(auth.LIFETIME.total_seconds()),
        httponly=True,
        secure=request.app.state.settings.cookie_secure,
        samesite="strict",
    )
    return response
