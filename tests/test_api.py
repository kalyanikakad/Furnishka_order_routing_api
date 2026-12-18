from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.main import app
from app.routing import FleetStore


@pytest.fixture(autouse=True)
def reset_store():
    main_module.store = FleetStore(Path(__file__).resolve().parent.parent / "data")
    yield


client = TestClient(app)


def valid_order(order_id="API-001", **overrides):
    values = {
        "order_id": order_id,
        "customer": "API Customer",
        "pickup_lat": 28.61,
        "pickup_lon": 77.21,
        "drop_lat": 28.70,
        "drop_lon": 77.10,
        "weight_kg": 300,
        "volume_m3": 1.5,
        "temp_controlled": False,
        "hazmat": False,
        "priority": "standard",
    }
    values.update(overrides)
    return values


def test_health_and_fleet_endpoints():
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/drivers").status_code == 200
    assert client.get("/trucks?available_only=true").status_code == 200


def test_route_retry_cancel_complete():
    first = client.post("/orders/route", json=valid_order())
    assert first.status_code == 200
    assert first.json()["routed"] is True

    retry = client.post("/orders/route", json=valid_order())
    assert retry.status_code == 200
    assert retry.json()["idempotent"] is True

    cancelled = client.delete("/assignments/API-001")
    assert cancelled.status_code == 200
    assert cancelled.json()["assignment"]["status"] == "cancelled"

    rerouted = client.post("/orders/route", json=valid_order())
    assert rerouted.status_code == 200
    completed = client.post("/assignments/API-001/complete")
    assert completed.status_code == 200
    assert completed.json()["assignment"]["status"] == "completed"


def test_unrouted_bad_input_and_batch():
    unrouted = client.post("/orders/route", json=valid_order(weight_kg=9000))
    assert unrouted.status_code == 422
    assert unrouted.json()["routed"] is False

    bad = client.post("/orders/route", json=valid_order(weight_kg=0))
    assert bad.status_code == 422

    unknown_priority = client.post(
        "/orders/route",
        json=valid_order(priority="urgent"),
    )
    assert unknown_priority.status_code == 422

    batch = client.post(
        "/orders/route-batch",
        json=[valid_order("BATCH-1"), valid_order("BATCH-2", priority="express")],
    )
    assert batch.status_code == 200
    assert batch.json()["count"] == 2


def test_route_rejects_reused_order_id_with_different_payload():
    first = client.post("/orders/route", json=valid_order("CONFLICT-1", weight_kg=300))
    assert first.status_code == 200

    changed = client.post("/orders/route", json=valid_order("CONFLICT-1", weight_kg=450))
    assert changed.status_code == 409
    assert changed.json()["conflict"] is True


def test_api_rejects_non_finite_and_blank_values():
    blank_id = client.post("/orders/route", json=valid_order("   "))
    assert blank_id.status_code == 422

    infinite_weight = valid_order("INFINITE-1", weight_kg="Infinity")
    response = client.post("/orders/route", json=infinite_weight)
    assert response.status_code == 422
