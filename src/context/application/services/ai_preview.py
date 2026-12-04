from typing import Protocol
from uuid import UUID

from wdl_shared.schemas.engine.models.ai import (
    ErGenerationRequest,
    ErGenerationResponse,
    ErPreviewRequest,
    ErPreviewResponse,
    ErProposal,
)

from common.exceptions.exceptions import EntityNotFoundError, InvalidAiProposalError, SqlExportError
from context.application.use_case import UseCase
from context.domain.services.ai_preview import build_context, project_proposal
from context.domain.services.sql_export import SqlDiagram, generate_postgresql_sql


class DiagramReader(Protocol):
    async def read(self, database_id: UUID, actor_id: UUID) -> SqlDiagram: ...


class ProposalGenerator(Protocol):
    async def generate(self, request: ErGenerationRequest) -> ErGenerationResponse: ...


class PreviewAiDiagram(UseCase[ErPreviewRequest, ErPreviewResponse]):
    def __init__(
        self,
        reader: DiagramReader,
        generator: ProposalGenerator,
        database_id: UUID,
        actor_id: UUID,
    ) -> None:
        self._reader = reader
        self._generator = generator
        self._database_id = database_id
        self._actor_id = actor_id

    async def execute(self, request: ErPreviewRequest) -> ErPreviewResponse:
        diagram = await self._reader.read(self._database_id, self._actor_id)
        try:
            generate_postgresql_sql(diagram)
        except SqlExportError as error:
            raise InvalidAiProposalError(f"BASE_SCHEMA_INVALID: {error}") from error

        context = build_context(diagram)
        response = await self._generator.generate(
            ErGenerationRequest(instruction=request.instruction, snapshot=context.snapshot)
        )
        sql = None
        if isinstance(response.result.root, ErProposal):
            try:
                projected = project_proposal(diagram, context, response.result.root, self._actor_id)
            except EntityNotFoundError as error:
                raise InvalidAiProposalError(str(error)) from error
            sql = generate_postgresql_sql(projected)
        return ErPreviewResponse(
            result=response.result,
            model=response.model,
            prompt_version=response.prompt_version,
            snapshot=context.snapshot,
            sql=sql,
        )
