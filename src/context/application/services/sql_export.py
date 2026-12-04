from uuid import UUID

from context.application.services.database import get_database
from context.application.use_case import UseCase
from context.domain.services.sql_export import SqlDiagram, generate_postgresql_sql
from context.infrastructure.repositories.sql_export_contract import SqlExportUnitOfWork
from context.infrastructure.services.authorization import AuthorizationService


class ExportDatabaseSql(UseCase[UUID, str]):
    def __init__(self, uow: SqlExportUnitOfWork, authorization: AuthorizationService) -> None:
        self._uow = uow
        self._authorization = authorization

    async def execute(self, request: UUID) -> str:
        # Children are read only after the database itself is authorized.
        await self._authorization.require_database(request)
        async with self._uow:
            diagram = await load_sql_diagram(self._uow, request)
        return generate_postgresql_sql(diagram)


async def load_sql_diagram(uow: SqlExportUnitOfWork, database_id: UUID) -> SqlDiagram:
    """Read an authorized diagram using the caller's transaction."""
    return SqlDiagram(
        database=await get_database(uow, database_id),
        tables=tuple(await uow.tables.list(database_id)),
        columns=tuple(await uow.columns.list_by_database(database_id)),
        indexes=tuple(await uow.indexes.list_by_database(database_id)),
        relationships=tuple(await uow.relationships.list(database_id)),
    )
