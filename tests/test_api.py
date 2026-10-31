from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from paperlane.api import create_app
from paperlane.assistant.rules import RuleInterpreter
from paperlane.assistant.service import Assistant
from paperlane.bootstrap import LiveCatalog
from paperlane.config import Settings
from paperlane.store import CatalogStore


def _client(store: CatalogStore) -> TestClient:
    assistant = Assistant(LiveCatalog(store), RuleInterpreter())
    return TestClient(create_app(Settings(), store=store, assistant=assistant))


def test_quote_endpoint_prices_without_a_model(v1_store: CatalogStore) -> None:
    response = _client(v1_store).post(
        "/quote", json={"items": [{"sku": "PL-PR-A4-MT-100-40", "packs": 19}]}
    )
    body = response.json()
    assert response.status_code == 200
    assert Decimal(body["quote"]["total"]) == Decimal("3917.59")
    assert body["tier_hints"][0]["packs"] == 20


def test_quote_refuses_unavailable_and_unknown_items(v1_store: CatalogStore) -> None:
    client = _client(v1_store)
    out_of_stock = client.post(
        "/quote", json={"items": [{"sku": "PL-PR-A4-GL-170-44", "packs": 5}]}
    )
    unknown = client.post("/quote", json={"items": [{"sku": "NOPE", "packs": 5}]})
    assert (out_of_stock.status_code, unknown.status_code) == (409, 404)


def test_chat_keeps_the_conversation_per_session(v1_store: CatalogStore) -> None:
    client = _client(v1_store)
    first = client.post("/chat", json={"message": "I need A4 flyers, double-sided, full colour"})
    session_id = first.json()["session_id"]
    second = client.post("/chat", json={"message": "20 packs, gloss", "session_id": session_id})
    assert Decimal(second.json()["resolution"]["quote"]["total"]) == Decimal("5630.77")


def test_service_reports_unavailable_until_a_catalog_is_ingested(tmp_path: Path) -> None:
    response = _client(CatalogStore(tmp_path / "empty.db")).get("/health")
    assert response.status_code == 503
