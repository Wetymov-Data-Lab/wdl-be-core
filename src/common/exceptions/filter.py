from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from common.exceptions.exceptions import (
    AiProposalConflictError,
    AiServiceError,
    AuthenticationError,
    AuthorizationError,
    DomainError,
    EntityAlreadyExistsError,
    EntityNotFoundError,
    HistoryConflictError,
    InvalidAiProposalError,
    InvalidRealmNameError,
    RealmAlreadyExistsError,
    SqlExportError,
)


def setup_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AiServiceError)
    async def ai_service_error(_: Request, error: AiServiceError) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content={"detail": error.code})

    @app.exception_handler(AuthenticationError)
    async def unauthenticated(_: Request, error: AuthenticationError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": str(error)},
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.exception_handler(AuthorizationError)
    async def forbidden(_: Request, error: AuthorizationError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": str(error)})

    @app.exception_handler(EntityNotFoundError)
    async def not_found(_: Request, error: EntityNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(error)})

    @app.exception_handler(RealmAlreadyExistsError)
    @app.exception_handler(EntityAlreadyExistsError)
    @app.exception_handler(HistoryConflictError)
    @app.exception_handler(AiProposalConflictError)
    async def conflict(_: Request, error: DomainError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(error)})

    @app.exception_handler(SqlExportError)
    @app.exception_handler(InvalidAiProposalError)
    @app.exception_handler(InvalidRealmNameError)
    async def invalid_name(_: Request, error: InvalidRealmNameError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"detail": str(error)},
        )

    @app.exception_handler(DomainError)
    async def domain_error(_: Request, error: DomainError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(error)})
