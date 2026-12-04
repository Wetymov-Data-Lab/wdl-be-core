import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from wdl_shared.schemas.engine.enums.database import DataBaseName
from wdl_shared.schemas.engine.models.ai import (
    ErDiagramSnapshot,
    ErGenerationRequest,
    ErGenerationResponse,
    ErGenerationResult,
    ErPreviewRequest,
    ErProposal,
)

from common.config import Settings
from common.exceptions.exceptions import (
    AiServiceError,
    EntityNotFoundError,
    InvalidAiProposalError,
    SqlExportError,
)
from common.services.identity import CurrentUser
from context.application.services.ai_preview import PreviewAiDiagram
from context.domain.entities.database import Database, DatabaseAttributes
from context.domain.services.ai_preview import build_context, project_proposal
from context.domain.services.sql_export import SqlDiagram, generate_postgresql_sql
from context.infrastructure.guards.authentication import get_current_user
from context.infrastructure.services.ai_preview import AiServiceClient
from context.interface.controllers.ai_preview import get_ai_generator, get_ai_reader
from main import create_app

ACTOR = UUID(int=1)


@pytest.fixture
def diagram() -> SqlDiagram:
    return SqlDiagram(
        database=Database.create(
            project_id=uuid4(),
            attributes=DatabaseAttributes(
                name="test",
                type=DataBaseName.PSQL,
                notice="private database notice",
                default_schema="public",
                charset=None,
                collation=None,
            ),
            author_id=ACTOR,
            created_at=datetime.now(UTC),
        )
    )


def proposal() -> ErProposal:
    # Deliberately put the FK before both tables and the composite key.
    return ErProposal.model_validate(
        {
            "kind": "proposal",
            "operations": [
                {
                    "op": "create_relationship",
                    "source_table_ref": "new:children",
                    "target_table_ref": "new:parents",
                    "columns": [
                        {"source_column_ref": "new:c1", "target_column_ref": "new:p1"},
                        {"source_column_ref": "new:c2", "target_column_ref": "new:p2"},
                    ],
                },
                {"op": "create_table", "ref": "new:parents", "name": "parents"},
                {"op": "create_table", "ref": "new:children", "name": "children"},
                *[
                    {
                        "op": "add_column",
                        "ref": f"new:{ref}",
                        "table_ref": f"new:{table}",
                        "column": {
                            "name": name,
                            "type": "integer",
                            "nullable": False,
                            "sort_order": sort_order,
                        },
                    }
                    for ref, table, name, sort_order in (
                        ("p1", "parents", "tenant_id", 0),
                        ("p2", "parents", "id", 1),
                        ("c1", "children", "tenant_id", 0),
                        ("c2", "children", "parent_id", 1),
                    )
                ],
                {
                    "op": "create_index",
                    "table_ref": "new:parents",
                    "type": "primary",
                    "columns": [{"column_ref": "new:p1"}, {"column_ref": "new:p2"}],
                },
            ],
        }
    )


def test_composite_foreign_key_preview_preserves_input(diagram: SqlDiagram) -> None:
    projected = project_proposal(diagram, build_context(diagram), proposal(), ACTOR)
    sql = generate_postgresql_sql(projected)
    assert 'FOREIGN KEY ("tenant_id", "parent_id")' in sql
    assert 'REFERENCES "public"."parents" ("tenant_id", "id")' in sql
    assert diagram.tables == ()
    assert diagram.columns == ()


def test_context_uses_aliases_and_excludes_notices_and_identity(diagram: SqlDiagram) -> None:
    projected = project_proposal(diagram, build_context(diagram), proposal(), ACTOR)
    projected.tables[0].notice = "private table notice"
    projected.columns[0].notice = "private column notice"
    context = build_context(projected)
    serialized = context.snapshot.model_dump_json()
    assert "private" not in serialized
    assert "author_id" not in serialized
    assert "database_id" not in serialized
    assert str(ACTOR) not in serialized
    assert len(context.snapshot.relationships[0].columns) == 2
    assert all(table.ref.startswith("existing:") for table in context.snapshot.tables)


def test_duplicate_refs_and_unknown_refs_are_rejected(diagram: SqlDiagram) -> None:
    plan = proposal()
    plan.operations.append(plan.operations[1])
    with pytest.raises(InvalidAiProposalError, match="DUPLICATE_REF"):
        project_proposal(diagram, build_context(diagram), plan, ACTOR)
    plan = proposal()
    plan.operations[0].target_table_ref = "existing:unknown"
    with pytest.raises(InvalidAiProposalError, match="UNKNOWN_TABLE_REF"):
        project_proposal(diagram, build_context(diagram), plan, ACTOR)


def test_fk_requires_unique_target_via_existing_exporter(diagram: SqlDiagram) -> None:
    plan = proposal()
    plan.operations.pop()  # Remove the primary index.
    projected = project_proposal(diagram, build_context(diagram), plan, ACTOR)
    with pytest.raises(SqlExportError, match="primary or nonpartial unique key"):
        generate_postgresql_sql(projected)


async def test_existing_entities_can_be_referenced(diagram: SqlDiagram) -> None:
    original = project_proposal(diagram, build_context(diagram), proposal(), ACTOR)
    context = build_context(original)
    parent_ref = next(ref for ref, item in context.tables.items() if item.name == "parents")
    response = ErGenerationResponse(
        model="qwen-test",
        result=ErGenerationResult.model_validate(
            {
                "kind": "proposal",
                "operations": [
                    {
                        "op": "add_column",
                        "ref": "new:label",
                        "table_ref": parent_ref,
                        "column": {"name": "label", "type": "text"},
                    }
                ],
            }
        ),
    )
    generator = AsyncMock()
    generator.generate.return_value = response
    reader = AsyncMock()
    reader.read.return_value = original
    preview = await PreviewAiDiagram(reader, generator, original.database.id, ACTOR).execute(
        ErPreviewRequest(instruction="Добавь label")
    )
    assert '"label" TEXT' in preview.sql
    assert len(original.columns) == 4
    reader.read.assert_awaited_once_with(original.database.id, ACTOR)


async def test_authorization_and_invalid_base_prevent_inference(diagram: SqlDiagram) -> None:
    reader = AsyncMock()
    generator = AsyncMock()
    reader.read.side_effect = EntityNotFoundError("Not found")
    use_case = PreviewAiDiagram(reader, generator, diagram.database.id, ACTOR)
    with pytest.raises(EntityNotFoundError):
        await use_case.execute(ErPreviewRequest(instruction="Create a table"))
    generator.generate.assert_not_awaited()

    reader.read.side_effect = None
    reader.read.return_value = diagram
    diagram.database.type = DataBaseName.MYSQL
    with pytest.raises(InvalidAiProposalError, match="BASE_SCHEMA_INVALID"):
        await use_case.execute(ErPreviewRequest(instruction="Create a table"))
    generator.generate.assert_not_awaited()


@pytest.mark.parametrize(
    "result", [{"kind": "no_change"}, {"kind": "clarification", "questions": ["Какой PK?"]}]
)
def test_core_route_returns_non_proposal_results(
    diagram: SqlDiagram, result: dict[str, object]
) -> None:
    app = create_app()
    reader = AsyncMock()
    reader.read.return_value = diagram
    generator = AsyncMock()
    generator.generate.return_value = ErGenerationResponse(
        result=ErGenerationResult.model_validate(result), model="qwen-test"
    )
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(ACTOR, uuid4())
    app.dependency_overrides[get_ai_reader] = lambda: reader
    app.dependency_overrides[get_ai_generator] = lambda: generator
    response = TestClient(app).post(
        f"/databases/{diagram.database.id}/ai/preview", json={"instruction": "Создай схему"}
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["result"]["kind"] == result["kind"]
    assert response.json()["sql"] is None


def test_core_route_requires_access_token(diagram: SqlDiagram) -> None:
    response = TestClient(create_app()).post(
        f"/databases/{diagram.database.id}/ai/preview", json={"instruction": "Создай схему"}
    )
    assert response.status_code == 401


def test_core_route_validates_proposals(diagram: SqlDiagram) -> None:
    app = create_app()
    reader = AsyncMock()
    reader.read.return_value = diagram
    generator = AsyncMock()
    plan = proposal()
    generator.generate.return_value = ErGenerationResponse(
        result=ErGenerationResult(plan), model="qwen-test"
    )
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(ACTOR, uuid4())
    app.dependency_overrides[get_ai_reader] = lambda: reader
    app.dependency_overrides[get_ai_generator] = lambda: generator
    client = TestClient(app)
    endpoint = f"/databases/{diagram.database.id}/ai/preview"

    response = client.post(endpoint, json={"instruction": "Добавь parents и children"})
    assert response.status_code == 200
    assert 'CREATE TABLE "public"."parents"' in response.json()["sql"]
    assert diagram.tables == ()

    plan.operations[0].target_table_ref = "existing:another_database_table"
    response = client.post(endpoint, json={"instruction": "Добавь ссылку"})
    assert response.status_code == 422
    assert response.json()["detail"].startswith("UNKNOWN_TABLE_REF")
    assert diagram.tables == ()


async def test_core_client_sends_only_internal_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://ai-neighbor:8000/internal/v1/erd/proposals"
        assert request.headers["Authorization"] == "Bearer " + "x" * 32
        assert json.loads(request.content)["snapshot"]["dialect"] == "psql"
        return httpx.Response(200, json={"model": "qwen", "result": {"kind": "no_change"}})

    original_client = httpx.AsyncClient

    def client_factory(**options: object) -> httpx.AsyncClient:
        return original_client(**options, transport=httpx.MockTransport(handle))

    monkeypatch.setattr(httpx, "AsyncClient", client_factory)
    settings = Settings(
        AI_SERVICE_URL="http://ai-neighbor:8000", AI_INTERNAL_TOKEN=SecretStr("x" * 32)
    )
    response = await AiServiceClient(settings).generate(
        ErGenerationRequest(instruction="Создай схему", snapshot=ErDiagramSnapshot())
    )
    assert response.result.root.kind == "no_change"


async def test_core_client_rejects_oversized_context() -> None:
    settings = Settings(AI_MAX_REQUEST_BYTES=1_024)
    with pytest.raises(AiServiceError, match="AI_CONTEXT_TOO_LARGE"):
        await AiServiceClient(settings).generate(
            ErGenerationRequest(instruction="x" * 2_000, snapshot=ErDiagramSnapshot())
        )
