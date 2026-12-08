from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.exc import DBAPIError
from wdl_shared.schemas.engine.models.ai import ErApplyRequest, ErPreviewRequest, ErPreviewResponse

from common.config import settings
from common.exceptions.exceptions import AiProposalConflictError
from common.services.identity import CurrentUser
from context.application.services.ai_apply import ApplyAiDiagram
from context.application.services.ai_preview import (
    DiagramReader,
    PreviewAiDiagram,
    ProposalGenerator,
)
from context.infrastructure.guards.authentication import get_current_user
from context.infrastructure.repositories.unit_of_work import SQLAlchemyUnitOfWork
from context.infrastructure.services.ai_preview import AiDiagramReader, AiServiceClient
from context.infrastructure.services.authorization import AuthorizationService
from context.infrastructure.services.diagram_history import DiagramHistory
from infrastructure.database.dependencies import get_database_session
from infrastructure.database.session import async_session_factory

router = APIRouter(prefix="/databases/{database_id}/ai", tags=["database schema"])


def get_ai_reader() -> DiagramReader:
    return AiDiagramReader(async_session_factory)


def get_ai_generator() -> ProposalGenerator:
    if not settings.AI_ENABLED:
        raise HTTPException(503, "AI_DISABLED")
    return AiServiceClient(settings)


@router.post("/preview", response_model=ErPreviewResponse)
async def preview_ai_diagram(
    database_id: UUID,
    body: ErPreviewRequest,
    response: Response,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    reader: Annotated[DiagramReader, Depends(get_ai_reader)],
    generator: Annotated[ProposalGenerator, Depends(get_ai_generator)],
) -> ErPreviewResponse:
    response.headers["Cache-Control"] = "no-store"
    return await PreviewAiDiagram(reader, generator, database_id, user.account_id).execute(body)


@router.post("/apply", status_code=status.HTTP_204_NO_CONTENT)
async def apply_ai_diagram(
    database_id: UUID,
    body: ErApplyRequest,
    request: Request,
    user: Annotated[CurrentUser, Depends(get_current_user)],
) -> Response:
    if not settings.AI_ENABLED:
        raise HTTPException(503, "AI_DISABLED")
    try:
        # Commit before sending success; serialization conflicts must reach the client.
        async with asynccontextmanager(get_database_session)(request) as session:
            await session.connection(execution_options={"isolation_level": "SERIALIZABLE"})
            authorization = AuthorizationService(session, user.account_id)
            await authorization.require_database(database_id)
            uow = SQLAlchemyUnitOfWork(async_session_factory, managed_session=session)
            async with DiagramHistory(session).record(database_id, user.account_id, "ai.apply"):
                await ApplyAiDiagram(uow, authorization, database_id, user.account_id).execute(body)
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) in {"40001", "40P01", "23505", "23503"}:
            raise AiProposalConflictError("AI_SNAPSHOT_STALE") from error
        raise
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"})
