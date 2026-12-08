"""Map AI aliases to an in-memory diagram for the existing SQL validator."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID

from wdl_shared.schemas.engine.models.ai import (
    AddColumnOperation,
    CreateIndexOperation,
    CreateRelationshipOperation,
    CreateTableOperation,
    ErColumn,
    ErColumnPair,
    ErDiagramSnapshot,
    ErIndex,
    ErIndexColumn,
    ErProposal,
    ErRelationship,
    ErTable,
)
from wdl_shared.schemas.engine.models.canvas import CanvasPosition
from wdl_shared.schemas.engine.models.database import TableCheckModel

from common.exceptions.exceptions import InvalidAiProposalError
from context.domain.entities.column import Column, ColumnAttributes
from context.domain.entities.index import DiagramIndex, IndexAttributes, IndexColumn
from context.domain.entities.relationship import ColumnPair, Relationship, RelationshipAttributes
from context.domain.entities.table import Table, TableAttributes
from context.domain.services.sql_export import SqlDiagram


@dataclass(frozen=True)
class DiagramContext:
    snapshot: ErDiagramSnapshot
    tables: dict[str, Table]
    columns: dict[str, Column]


def build_context(diagram: SqlDiagram) -> DiagramContext:
    tables = {
        f"existing:table_{number}": table
        for number, table in enumerate(sorted(diagram.tables, key=lambda item: str(item.id)))
    }
    columns = {
        f"existing:column_{number}": column
        for number, column in enumerate(sorted(diagram.columns, key=lambda item: str(item.id)))
    }
    table_refs = {table.id: ref for ref, table in tables.items()}
    column_refs = {column.id: ref for ref, column in columns.items()}
    table_columns: dict[UUID, list[ErColumn]] = defaultdict(list)
    for ref, column in columns.items():
        table_columns[column.table_id].append(
            ErColumn(
                ref=ref,
                name=column.name,
                type=column.type,
                custom_type=column.custom_type,
                length=column.length,
                precision=column.precision,
                scale=column.scale,
                array_dimensions=column.array_dimensions,
                nullable=column.nullable,
                primary_key=column.primary_key,
                unique=column.unique,
                auto_increment=column.auto_increment,
                unsigned=column.unsigned,
                default=column.default,
                check=column.check,
                enum_values=column.enum_values,
                sort_order=column.sort_order,
            )
        )
    snapshot = ErDiagramSnapshot(
        default_schema=diagram.database.default_schema,
        tables=[
            ErTable(
                ref=ref,
                name=table.name,
                schema_name=table.schema_name,
                checks=[
                    TableCheckModel(name=check.name, expression=check.expression)
                    for check in table.checks
                ],
                columns=table_columns[table.id],
            )
            for ref, table in tables.items()
        ],
        indexes=[
            ErIndex(
                table_ref=table_refs[index.table_id],
                name=index.name,
                type=index.type,
                columns=[
                    ErIndexColumn(column_ref=column_refs[c.column_id], sort_order=c.sort_order)
                    for c in sorted(index.columns, key=lambda item: item.position)
                ],
                method=index.method,
                where=index.where,
            )
            for index in sorted(diagram.indexes, key=lambda item: str(item.id))
        ],
        relationships=[
            ErRelationship(
                source_table_ref=table_refs[relationship.source_table_id],
                target_table_ref=table_refs[relationship.target_table_id],
                name=relationship.name,
                columns=[
                    ErColumnPair(
                        source_column_ref=column_refs[pair.source_column_id],
                        target_column_ref=column_refs[pair.target_column_id],
                    )
                    for pair in relationship.columns
                ],
                source_cardinality=relationship.source_cardinality,
                target_cardinality=relationship.target_cardinality,
                on_delete=relationship.on_delete,
                on_update=relationship.on_update,
            )
            for relationship in sorted(diagram.relationships, key=lambda item: str(item.id))
        ],
    )
    return DiagramContext(snapshot, tables, columns)


class ProposalProjection:
    def __init__(self, diagram: SqlDiagram, context: DiagramContext, actor_id: UUID) -> None:
        self._diagram = diagram
        self._tables = dict(context.tables)
        self._columns = dict(context.columns)
        self._indexes = list(diagram.indexes)
        self._relationships = list(diagram.relationships)
        self._actor_id = actor_id
        self._created_at = datetime.now(UTC)
        self._refs = set(context.tables) | set(context.columns)

    def project(self, proposal: ErProposal) -> SqlDiagram:
        # Parents precede children even when the model emits operations out of order.
        for operation in proposal.operations:
            if isinstance(operation, CreateTableOperation):
                self._add_table(operation)
        for operation in proposal.operations:
            if isinstance(operation, AddColumnOperation):
                self._add_column(operation)
        for operation in proposal.operations:
            if isinstance(operation, CreateIndexOperation):
                self._add_index(operation)
        for operation in proposal.operations:
            if isinstance(operation, CreateRelationshipOperation):
                self._add_relationship(operation)
        return replace(
            self._diagram,
            tables=tuple(self._tables.values()),
            columns=tuple(self._columns.values()),
            indexes=tuple(self._indexes),
            relationships=tuple(self._relationships),
        )

    def _declare(self, ref: str) -> None:
        if ref in self._refs:
            raise InvalidAiProposalError(f"DUPLICATE_REF: {ref}")
        self._refs.add(ref)

    def _table(self, ref: str) -> Table:
        try:
            return self._tables[ref]
        except KeyError as error:
            raise InvalidAiProposalError(f"UNKNOWN_TABLE_REF: {ref}") from error

    def _column(self, ref: str) -> Column:
        try:
            return self._columns[ref]
        except KeyError as error:
            raise InvalidAiProposalError(f"UNKNOWN_COLUMN_REF: {ref}") from error

    def _add_table(self, operation: CreateTableOperation) -> None:
        self._declare(operation.ref)
        self._tables[operation.ref] = Table.create(
            database_id=self._diagram.database.id,
            attributes=TableAttributes(
                name=operation.name,
                schema_name=operation.schema_name,
                description=None,
                notice=None,
                color=None,
                position=CanvasPosition(x=0, y=0),
                width=None,
                is_collapsed=False,
                sort_order=len(self._tables),
                checks=(),
            ),
            author_id=self._actor_id,
            created_at=self._created_at,
        )

    def _add_column(self, operation: AddColumnOperation) -> None:
        self._declare(operation.ref)
        self._columns[operation.ref] = Column.create(
            table_id=self._table(operation.table_ref).id,
            attributes=ColumnAttributes(**operation.column.model_dump()),
            author_id=self._actor_id,
            created_at=self._created_at,
        )

    def _add_index(self, operation: CreateIndexOperation) -> None:
        index = DiagramIndex.create(
            table_id=self._table(operation.table_ref).id,
            attributes=IndexAttributes(
                name=operation.name,
                type=operation.type,
                columns=tuple(
                    IndexColumn(
                        column_id=self._column(member.column_ref).id,
                        sort_order=member.sort_order,
                        position=position,
                    )
                    for position, member in enumerate(operation.columns)
                ),
                method=None,
                where=None,
            ),
            author_id=self._actor_id,
            created_at=self._created_at,
        )
        for member in operation.columns:
            index.ensure_column_in_table(self._column(member.column_ref))
        self._indexes.append(index)

    def _add_relationship(self, operation: CreateRelationshipOperation) -> None:
        relationship = Relationship.create(
            database_id=self._diagram.database.id,
            source_table_id=self._table(operation.source_table_ref).id,
            target_table_id=self._table(operation.target_table_ref).id,
            attributes=RelationshipAttributes(
                name=operation.name,
                columns=tuple(
                    ColumnPair(
                        source_column_id=self._column(pair.source_column_ref).id,
                        target_column_id=self._column(pair.target_column_ref).id,
                    )
                    for pair in operation.columns
                ),
                source_cardinality=operation.source_cardinality,
                target_cardinality=operation.target_cardinality,
                on_delete=operation.on_delete,
                on_update=operation.on_update,
                waypoints=(),
            ),
            author_id=self._actor_id,
            created_at=self._created_at,
        )
        relationship.ensure_endpoint_tables(
            self._table(operation.source_table_ref), self._table(operation.target_table_ref)
        )
        for pair in operation.columns:
            relationship.ensure_column_pair(
                self._column(pair.source_column_ref), self._column(pair.target_column_ref)
            )
        self._relationships.append(relationship)


def project_proposal(
    diagram: SqlDiagram, context: DiagramContext, proposal: ErProposal, actor_id: UUID
) -> SqlDiagram:
    return ProposalProjection(diagram, context, actor_id).project(proposal)
