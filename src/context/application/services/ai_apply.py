from collections import Counter
from uuid import UUID

from wdl_shared.schemas.engine.models.ai import ErApplyRequest
from wdl_shared.schemas.engine.models.canvas import CanvasPosition

from common.exceptions.exceptions import (
    AiProposalConflictError,
    EntityNotFoundError,
    InvalidAiProposalError,
)
from common.unit_of_work import commit_or_conflict
from context.application.services.sql_export import load_sql_diagram
from context.application.use_case import UseCase
from context.domain.services.ai_preview import build_context, project_proposal
from context.domain.services.sql_export import generate_postgresql_sql
from context.infrastructure.repositories.unit_of_work import SQLAlchemyUnitOfWork
from context.infrastructure.services.authorization import AuthorizationService


class ApplyAiDiagram(UseCase[ErApplyRequest, None]):
    """Persist a validated projection in the request-owned transaction."""

    def __init__(
        self,
        uow: SQLAlchemyUnitOfWork,
        authorization: AuthorizationService,
        database_id: UUID,
        actor_id: UUID,
    ) -> None:
        self._uow = uow
        self._authorization = authorization
        self._database_id = database_id
        self._actor_id = actor_id

    async def execute(self, request: ErApplyRequest) -> None:
        await self._authorization.require_database(self._database_id)
        async with self._uow:
            diagram = await load_sql_diagram(self._uow, self._database_id)
            context = build_context(diagram)
            if context.snapshot != request.snapshot:
                raise AiProposalConflictError("AI_SNAPSHOT_STALE")
            generate_postgresql_sql(diagram)
            try:
                projected = project_proposal(diagram, context, request.proposal, self._actor_id)
            except EntityNotFoundError as error:
                raise InvalidAiProposalError(str(error)) from error
            generate_postgresql_sql(projected)

            table_ids = {table.id for table in diagram.tables}
            column_ids = {column.id for column in diagram.columns}
            index_ids = {index.id for index in diagram.indexes}
            relationship_ids = {relationship.id for relationship in diagram.relationships}
            tables = [table for table in projected.tables if table.id not in table_ids]
            columns = [column for column in projected.columns if column.id not in column_ids]
            indexes = [index for index in projected.indexes if index.id not in index_ids]
            relationships = [
                relation
                for relation in projected.relationships
                if relation.id not in relationship_ids
            ]

            column_counts = Counter(column.table_id for column in projected.columns)
            start_x = max(
                (table.position.x + (table.width or 290) + 80 for table in diagram.tables),
                default=0,
            )
            start_y = min((table.position.y for table in diagram.tables), default=0)
            row_height = max((column_counts[table.id] * 32 + 120 for table in tables), default=120)
            for number, table in enumerate(tables):
                table.position = CanvasPosition(
                    x=start_x + number % 3 * 370,
                    y=start_y + number // 3 * row_height,
                )
                await self._uow.tables.add(table)

            # Flush parents before children without committing the outer transaction.
            session = self._uow.session
            assert session is not None
            await session.flush()
            next_order = {
                table.id: max(
                    (
                        column.sort_order + 1
                        for column in diagram.columns
                        if column.table_id == table.id
                    ),
                    default=0,
                )
                for table in projected.tables
            }
            for column in columns:
                column.sort_order = max(column.sort_order, next_order[column.table_id])
                next_order[column.table_id] = column.sort_order + 1
                await self._uow.columns.add(column)
            await session.flush()
            for index in indexes:
                await self._uow.indexes.add(index)
            for relation in relationships:
                await self._uow.relationships.add(relation)
            await session.flush()
            for index in indexes:
                await self._uow.indexes.add_columns(index)
            for relation in relationships:
                await self._uow.relationships.add_columns(relation)
            await commit_or_conflict(self._uow, "AI_PROPOSAL_CONFLICT")
