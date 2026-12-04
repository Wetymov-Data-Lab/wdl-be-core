from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from wdl_shared.schemas.engine.models.ai import ErPreviewRequest, ErPreviewResponse

from common.config import settings
from common.services.identity import CurrentUser
from context.application.services.ai_preview import (
    DiagramReader,
    PreviewAiDiagram,
    ProposalGenerator,
)
from context.infrastructure.guards.authentication import get_current_user
from context.infrastructure.services.ai_preview import AiDiagramReader, AiServiceClient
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
