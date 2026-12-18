from copy import deepcopy
from pathlib import Path

import pytest

from app.models import OrderInput
from app.routing import FleetStore


@pytest.fixture
def store():
    return FleetStore(Path(__file__).resolve().parent.parent / "data")


def order(order_id="TEST-001", **overrides):
    values = {
        "order_id": order_id,
        "customer": "Test Customer",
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
    return OrderInput(**values)


def pair(store):
    driver = deepcopy(store.drivers["D005"])
    truck = deepcopy(store.trucks["T001"])
    return driver, truck


def rule_names(store, order_value, driver, truck):
    return {
        rule
        for rule, _ in store._hard_rule_blockers(order_value, driver, truck, set(), set())
    }


def test_status_and_assignment_rules(store):
    driver, truck = pair(store)
    driver["on_duty"] = False
    truck["status"] = "maintenance"
    blocked = rule_names(store, order(), driver, truck)
    assert "driver_status" in blocked
    assert "truck_status" in blocked
    blocked = rule_names(store, order(), pair(store)[0], pair(store)[1])
    assert "truck_assignment" not in blocked
    blocked = {
        rule for rule, _ in store._hard_rule_blockers(
            order(), pair(store)[0], pair(store)[1], {"D005"}, {"T001"}
        )
    }
    assert "driver_assignment" in blocked
    assert "truck_assignment" in blocked


def test_truck_capacity_rules(store):
    driver, truck = pair(store)
    blocked = rule_names(store, order(weight_kg=751), driver, truck)
    assert "truck_capacity" in blocked
    blocked = rule_names(store, order(volume_m3=4.1), driver, truck)
    assert "truck_volume" in blocked


def test_temperature_hazmat_and_hmv_rules(store):
    driver, truck = pair(store)
    assert "temperature" in rule_names(store, order(temp_controlled=True), driver, truck)

    driver["hazmat_certified"] = False
    truck["hazmat_approved"] = False
    blocked = rule_names(store, order(hazmat=True), driver, truck)
    assert "hazmat_truck" in blocked
    assert "hazmat_driver" in blocked

    truck["gvw_kg"] = 7501
    driver["licence_class"] = "LMV"
    assert "hmv_license" in rule_names(store, order(), driver, truck)


def test_depot_pickup_distance_and_driving_hours(store):
    driver, truck = pair(store)
    assert "depot_match" in rule_names(
        store,
        order(),
        driver,
        {**truck, "depot": "BOM"},
    )
    assert "pickup_distance" in rule_names(
        store,
        order(pickup_lat=30.0, pickup_lon=77.21),
        driver,
        truck,
    )
    driver["hours_driven_today"] = 8.9
    assert "driving_hours" in rule_names(store, order(), driver, truck)


def test_route_success_retry_cancel_and_complete(store):
    result = store.route_order(order())
    assert result["routed"] is True
    first = result["assignment"]
    retry = store.route_order(order())
    assert retry["routed"] is True
    assert retry["idempotent"] is True
    assert retry["assignment"] == first

    cancelled = store.cancel_assignment("TEST-001")
    assert cancelled["status"] == "cancelled"
    assert store.route_order(order())["routed"] is True

    completed = store.complete_assignment("TEST-001")
    assert completed["status"] == "completed"
    assert store.cancel_assignment("TEST-001") is None


def test_unrouted_order_explains_rule(store):
    result = store.route_order(order(weight_kg=9000, volume_m3=30))
    assert result["routed"] is False
    assert result["blocked_rules"]
    assert any(item["rule"] == "truck_capacity" for item in result["blocked_rules"])


def test_batch_prioritizes_express(store):
    standard = order("STANDARD", weight_kg=6500)
    express = order("EXPRESS", priority="express", weight_kg=200)
    results = store.route_batch([standard, express])
    assert results[0]["assignment"]["order_id"] == "EXPRESS"


def test_same_order_id_with_changed_payload_is_rejected(store):
    first_order = order("IDEMPOTENCY-1", weight_kg=300)
    first = store.route_order(first_order)
    assert first["routed"] is True

    changed = store.route_order(order("IDEMPOTENCY-1", weight_kg=400))
    assert changed["routed"] is False
    assert changed["conflict"] is True


def test_completed_order_cannot_be_allocated_again(store):
    submitted = order("COMPLETED-1")
    first = store.route_order(submitted)
    assert first["routed"] is True

    completed = store.complete_assignment("COMPLETED-1")
    assert completed["status"] == "completed"

    retry = store.route_order(submitted)
    assert retry["routed"] is True
    assert retry["idempotent"] is True
    assert retry["assignment"]["status"] == "completed"

    changed = store.route_order(order("COMPLETED-1", weight_kg=500))
    assert changed["conflict"] is True


def test_completion_adds_unrounded_trip_hours(store):
    submitted = order("HOURS-1")
    result = store.route_order(submitted)
    assignment = result["assignment"]
    driver_id = assignment["driver"]["driver_id"]
    before = store.drivers[driver_id]["hours_driven_today"]
    exact_trip_hours = store._assignment_trip_hours["HOURS-1"]

    completed = store.complete_assignment("HOURS-1")
    assert completed["status"] == "completed"
    assert store.drivers[driver_id]["hours_driven_today"] == before + exact_trip_hours
    assert "_estimated_hours_exact" not in completed


def test_order_rejects_non_finite_values_and_blank_id():
    with pytest.raises(ValueError):
        order("   ")
    with pytest.raises(ValueError):
        order(weight_kg=float("inf"))
    with pytest.raises(ValueError):
        order(pickup_lat=float("nan"))


def test_capacity_exact_boundary_is_valid(store):
    driver, truck = pair(store)
    exact_order = order(weight_kg=truck["capacity_kg"], volume_m3=truck["capacity_m3"])
    assert "truck_capacity" not in rule_names(store, exact_order, driver, truck)
    assert "truck_volume" not in rule_names(store, exact_order, driver, truck)



def test_csv_loader_skips_driver_with_rating_outside_documented_range(tmp_path):
    (tmp_path / "drivers.csv").write_text(
        "driver_id,name,licence_class,hazmat_certified,depot,hours_driven_today,on_duty,rating\n"
        "D-BAD,Invalid,LMV,false,DEL,1,true,6\n",
        encoding="utf-8",
    )
    (tmp_path / "trucks.csv").write_text(
        "truck_id,type,capacity_kg,capacity_m3,gvw_kg,refrigerated,hazmat_approved,depot,status\n",
        encoding="utf-8",
    )
    loaded = FleetStore(tmp_path)
    assert "D-BAD" not in loaded.drivers
    assert any("rating must be finite and between 1 and 5" in warning for warning in loaded.data_warnings)
