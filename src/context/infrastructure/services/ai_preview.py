import asyncio
from uuid import UUID

import httpx
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from wdl_shared.schemas.engine.models.ai import ErGenerationRequest, ErGenerationResponse

from common.config import Settings
from common.exceptions.exceptions import AiServiceError
from context.application.services.sql_export import load_sql_diagram
from context.domain.services.sql_export import SqlDiagram
from context.infrastructure.repositories.unit_of_work import SQLAlchemyUnitOfWork
from context.infrastructure.services.authorization import AuthorizationService


class AiDiagramReader:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def read(self, database_id: UUID, actor_id: UUID) -> SqlDiagram:
        async with self._session_factory() as session:
            # One MVCC snapshot for every repository, released before remote inference.
            await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            await AuthorizationService(session, actor_id).require_database(database_id)
            async with SQLAlchemyUnitOfWork(self._session_factory, managed_session=session) as uow:
                return await load_sql_diagram(uow, database_id)


class AiServiceClient:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def generate(self, request: ErGenerationRequest) -> ErGenerationResponse:
        payload = request.model_dump_json().encode()
        if len(payload) > self._settings.AI_MAX_REQUEST_BYTES:
            raise AiServiceError("AI_CONTEXT_TOO_LARGE", 413)
        try:
            async with asyncio.timeout(self._settings.AI_TIMEOUT_SECONDS):
                return await self._generate(payload)
        except (TimeoutError, httpx.TimeoutException) as error:
            raise AiServiceError("AI_TIMEOUT", 504) from error
        except httpx.HTTPError as error:
            raise AiServiceError("AI_UNAVAILABLE", 503) from error
        except ValidationError as error:
            raise AiServiceError("AI_INVALID_RESPONSE", 502) from error

    async def _generate(self, payload: bytes) -> ErGenerationResponse:
        async with httpx.AsyncClient(
            base_url=str(self._settings.AI_SERVICE_URL).rstrip("/") + "/",
            timeout=httpx.Timeout(self._settings.AI_TIMEOUT_SECONDS, connect=5),
            trust_env=False,
        ) as client:
            async with client.stream(
                "POST",
                "internal/v1/erd/proposals",
                content=payload,
                headers={
                    "Authorization": (
                        "Bearer " + self._settings.AI_INTERNAL_TOKEN.get_secret_value()
                    ),
                    "Content-Type": "application/json",
                },
            ) as response:
                if response.status_code != 200:
                    status_code = {413: 413, 503: 503, 504: 504}.get(response.status_code, 502)
                    raise AiServiceError("AI_GENERATION_FAILED", status_code)
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > self._settings.AI_MAX_RESPONSE_BYTES:
                        raise AiServiceError("AI_RESPONSE_TOO_LARGE", 502)
        return ErGenerationResponse.model_validate_json(data)
