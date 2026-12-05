from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.ai.neuraldeep import NeuralDeep
from app.core.config import Settings
from app.core.context import OperationError
from app.core.db import make_sessions
from app.integrations.yookassa.readers import Readers
from app.web import api, routes
from app.web.presentation import WEB_DIR


def create_app(settings=None, *, sessions=None, readers=None, llm=None):
    settings = settings or Settings()
    app = FastAPI(title="Платёжный кабинет", version="0.1.0", redoc_url=None)
    app.state.settings = settings
    app.state.sessions = sessions or make_sessions(settings.database_url)
    app.state.readers = readers or Readers(app.state.sessions, settings)
    app.state.llm = llm or NeuralDeep(settings)

    @app.middleware("http")
    async def response_metadata(request, call_next):
        request.state.request_id = uuid4().hex
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = (
            "no-referrer" if request.url.path.startswith("/demo/pay/") else "same-origin"
        )
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        if request.url.path != "/docs":
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; style-src 'self'; script-src 'self'; "
                "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
            )
        return response

    @app.exception_handler(OperationError)
    def operation_error(request: Request, error: OperationError):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": error.message}, status_code=error.status_code)
        if error.status_code == 401:
            return RedirectResponse("/login", status_code=303)
        return routes.render(
            request, "error", "Не удалось выполнить действие", status_code=error.status_code, error=error.message
        )

    @app.exception_handler(RequestValidationError)
    def validation_error(request: Request, error: RequestValidationError):
        if request.url.path.startswith("/api/"):
            return JSONResponse(
                {"detail": "Проверьте параметры запроса.", "fields": [item["loc"] for item in error.errors()]},
                status_code=422,
            )
        return routes.render(
            request,
            "error",
            "Не удалось открыть страницу",
            status_code=422,
            error="Проверьте адрес страницы и параметры запроса.",
        )

    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    app.include_router(api.router)
    app.include_router(routes.router)
    return app


app = create_app()
