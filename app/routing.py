import csv
import math
import threading
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple


DEPOT_COORDINATES = {
    "DEL": (28.6139, 77.2090),
    "BOM": (19.0760, 72.8777),
    "BLR": (12.9716, 77.5946),
    "HYD": (17.3850, 78.4867),
}
EARTH_RADIUS_KM = 6371.0


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1_rad, lat2_rad = math.radians(lat1), math.radians(lat2)
    dlat = lat2_rad - lat1_rad
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def parse_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized not in {"true", "false"}:
        raise ValueError("boolean must be true or false")
    return normalized == "true"


class FleetStore:
    def __init__(self, data_dir: Path):
        self.lock = threading.RLock()
        self.drivers: Dict[str, dict] = {}
        self.trucks: Dict[str, dict] = {}
        self.assignments: Dict[str, dict] = {}
        self._order_snapshots: Dict[str, dict] = {}
        self._assignment_trip_hours: Dict[str, float] = {}
        self.data_warnings: List[str] = []
        self._load_drivers(data_dir / "drivers.csv")
        self._load_trucks(data_dir / "trucks.csv")

    def _load_drivers(self, path: Path):
        seen = set()
        with path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                driver_id = (row.get("driver_id") or "").strip()
                if not driver_id:
                    continue
                if driver_id in seen:
                    self.data_warnings.append(f"Duplicate driver_id {driver_id}; first row kept")
                    continue
                try:
                    licence = row["licence_class"].strip().upper()
                    depot = row["depot"].strip().upper()
                    hours = float(row["hours_driven_today"])
                    rating = float(row["rating"])
                    if licence not in {"LMV", "HMV"}:
                        raise ValueError("unknown licence class")
                    if depot not in DEPOT_COORDINATES:
                        raise ValueError("unknown depot")
                    if not math.isfinite(hours) or not 0 <= hours <= 9:
                        raise ValueError("hours_driven_today must be finite and between 0 and 9")
                    if not math.isfinite(rating) or not 1 <= rating <= 5:
                        raise ValueError("rating must be finite and between 1 and 5")
                    driver = {
                        "driver_id": driver_id,
                        "name": row["name"].strip(),
                        "licence_class": licence,
                        "hazmat_certified": parse_bool(row["hazmat_certified"]),
                        "depot": depot,
                        "hours_driven_today": hours,
                        "on_duty": parse_bool(row["on_duty"]),
                        "rating": rating,
                    }
                    self.drivers[driver_id] = driver
                    seen.add(driver_id)
                except (KeyError, TypeError, ValueError) as exc:
                    self.data_warnings.append(f"Skipped invalid driver {driver_id}: {exc}")

    def _load_trucks(self, path: Path):
        seen = set()
        with path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                truck_id = (row.get("truck_id") or "").strip()
                if not truck_id:
                    continue
                if truck_id in seen:
                    self.data_warnings.append(f"Duplicate truck_id {truck_id}; first row kept")
                    continue
                try:
                    depot = row["depot"].strip().upper()
                    kg = float(row["capacity_kg"])
                    volume = float(row["capacity_m3"])
                    gvw = float(row["gvw_kg"])
                    if depot not in DEPOT_COORDINATES:
                        raise ValueError("unknown depot")
                    if not all(math.isfinite(value) and value > 0 for value in (kg, volume, gvw)):
                        raise ValueError("truck capacities and GVW must be finite and positive")
                    truck = {
                        "truck_id": truck_id,
                        "type": row["type"].strip(),
                        "capacity_kg": kg,
                        "capacity_m3": volume,
                        "gvw_kg": gvw,
                        "refrigerated": parse_bool(row["refrigerated"]),
                        "hazmat_approved": parse_bool(row["hazmat_approved"]),
                        "depot": depot,
                        "status": row["status"].strip().lower(),
                    }
                    if truck["status"] not in {"available", "maintenance"}:
                        self.data_warnings.append(f"Truck {truck_id} has unknown status; treated as unavailable")
                    self.trucks[truck_id] = truck
                    seen.add(truck_id)
                except (KeyError, TypeError, ValueError) as exc:
                    self.data_warnings.append(f"Skipped invalid truck {truck_id}: {exc}")

    def reserved_driver_ids(self) -> set:
        return {
            assignment["driver"]["driver_id"]
            for assignment in self.assignments.values()
            if assignment["status"] == "open"
        }

    def reserved_truck_ids(self) -> set:
        return {
            assignment["truck"]["truck_id"]
            for assignment in self.assignments.values()
            if assignment["status"] == "open"
        }

    def route_order(self, order) -> dict:
        with self.lock:
            existing = self.assignments.get(order.order_id)
            if existing and existing["status"] in {"open", "completed"}:
                submitted_order = order.model_dump(mode="json")
                original_order = self._order_snapshots.get(order.order_id)
                if original_order != submitted_order:
                    return {
                        "routed": False,
                        "conflict": True,
                        "order_id": order.order_id,
                        "reason": "This order_id has already been used with different order details.",
                    }
                return {"routed": True, "idempotent": True, "assignment": existing}

            valid = []
            blocked_summary: Dict[str, set] = {}
            reserved_drivers = self.reserved_driver_ids()
            reserved_trucks = self.reserved_truck_ids()

            for driver in self.drivers.values():
                for truck in self.trucks.values():
                    pair_blockers = self._hard_rule_blockers(
                        order, driver, truck, reserved_drivers, reserved_trucks
                    )
                    if pair_blockers:
                        for rule, detail in pair_blockers:
                            blocked_summary.setdefault(rule, set()).add(detail)
                    else:
                        depot_distance = haversine(
                            *DEPOT_COORDINATES[truck["depot"]],
                            order.pickup_lat,
                            order.pickup_lon,
                        )
                        pickup_drop = haversine(
                            order.pickup_lat, order.pickup_lon,
                            order.drop_lat, order.drop_lon,
                        )
                        total_distance = depot_distance + pickup_drop
                        estimated_hours = total_distance / 40.0 + 0.5
                        valid.append((driver, truck, depot_distance, pickup_drop, total_distance, estimated_hours))

            if not valid:
                blocked_rules = [
                    {"rule": rule, "why": sorted(details)}
                    for rule, details in sorted(blocked_summary.items())
                ]
                if not blocked_rules:
                    blocked_rules = [{"rule": "no_matching_pair", "why": ["No valid driver and truck pair is available"]}]
                return {
                    "routed": False,
                    "order_id": order.order_id,
                    "reason": "No valid driver + truck pair passed all routing rules.",
                    "blocked_rules": blocked_rules,
                }

            valid.sort(key=lambda candidate: self._candidate_score(order, candidate))
            driver, truck, depot_distance, pickup_drop, total_distance, estimated_hours = valid[0]
            assignment = {
                "order_id": order.order_id,
                "customer": order.customer,
                "status": "open",
                "driver": dict(driver),
                "truck": dict(truck),
                "estimated_hours": round(estimated_hours, 2),
                "distance_to_pickup_km": round(depot_distance, 2),
                "pickup_to_drop_km": round(pickup_drop, 2),
                "total_distance_km": round(total_distance, 2),
                "reason": self._choice_reason(order, driver, truck, estimated_hours),
            }
            self.assignments[order.order_id] = assignment
            self._order_snapshots[order.order_id] = order.model_dump(mode="json")
            # Keep full precision separately; the API exposes a readable rounded estimate.
            self._assignment_trip_hours[order.order_id] = estimated_hours
            return {"routed": True, "idempotent": False, "assignment": assignment}

    def _hard_rule_blockers(self, order, driver, truck, reserved_drivers, reserved_trucks):
        blockers = []
        if truck["status"] != "available":
            blockers.append(("truck_status", f"Truck {truck['truck_id']} is {truck['status']}, not available"))
        if not driver["on_duty"]:
            blockers.append(("driver_status", f"Driver {driver['driver_id']} is not on duty"))
        if truck["truck_id"] in reserved_trucks:
            blockers.append(("truck_assignment", f"Truck {truck['truck_id']} is already assigned to an open order"))
        if driver["driver_id"] in reserved_drivers:
            blockers.append(("driver_assignment", f"Driver {driver['driver_id']} is already assigned to an open order"))
        if truck["capacity_kg"] < order.weight_kg:
            blockers.append(("truck_capacity", f"Truck {truck['truck_id']} capacity {truck['capacity_kg']} kg is below {order.weight_kg} kg"))
        if truck["capacity_m3"] < order.volume_m3:
            blockers.append(("truck_volume", f"Truck {truck['truck_id']} volume {truck['capacity_m3']} m3 is below {order.volume_m3} m3"))
        if order.temp_controlled and not truck["refrigerated"]:
            blockers.append(("temperature", f"Truck {truck['truck_id']} is not refrigerated"))
        if order.hazmat:
            if not truck["hazmat_approved"]:
                blockers.append(("hazmat_truck", f"Truck {truck['truck_id']} is not hazmat approved"))
            if not driver["hazmat_certified"]:
                blockers.append(("hazmat_driver", f"Driver {driver['driver_id']} is not hazmat certified"))
        if truck["gvw_kg"] > 7500 and driver["licence_class"] != "HMV":
            blockers.append(("hmv_license", f"Truck {truck['truck_id']} GVW {truck['gvw_kg']} kg requires an HMV licence"))
        if driver["depot"] != truck["depot"]:
            blockers.append(("depot_match", f"Driver {driver['driver_id']} is at {driver['depot']} but truck {truck['truck_id']} is at {truck['depot']}"))

        if driver["depot"] in DEPOT_COORDINATES:
            depot_pickup = haversine(
                *DEPOT_COORDINATES[driver["depot"]],
                order.pickup_lat,
                order.pickup_lon,
            )
            if depot_pickup > 100:
                blockers.append(("pickup_distance", f"Pickup is {depot_pickup:.1f} km from {driver['depot']} depot (limit 100 km)"))
            pickup_drop = haversine(
                order.pickup_lat, order.pickup_lon,
                order.drop_lat, order.drop_lon,
            )
            estimated_hours = depot_pickup / 40.0 + pickup_drop / 40.0 + 0.5
            if driver["hours_driven_today"] + estimated_hours > 9:
                blockers.append((
                    "driving_hours",
                    f"Driver {driver['driver_id']} would have {driver['hours_driven_today'] + estimated_hours:.2f} hours after the trip (limit 9)",
                ))
        return blockers

    def _candidate_score(self, order, candidate):
        driver, truck, _, _, total_distance, estimated_hours = candidate
        weight_utilization = order.weight_kg / truck["capacity_kg"]
        volume_utilization = order.volume_m3 / truck["capacity_m3"]
        unused_capacity = max(0.0, 1.0 - weight_utilization) + max(0.0, 1.0 - volume_utilization)
        unnecessary_hazmat = 0.0
        if not order.hazmat:
            unnecessary_hazmat += 0.15 if truck["hazmat_approved"] else 0.0
            unnecessary_hazmat += 0.15 if driver["hazmat_certified"] else 0.0
        express_bonus = 1.0 if order.priority == "express" else 0.0
        # Lower score is better; a higher-rated driver reduces the score for express work.
        rating_term = -0.5 * float(driver["rating"]) * express_bonus
        return (
            unused_capacity * 2.0
            + unnecessary_hazmat
            + rating_term
            + total_distance * 0.0005
            + estimated_hours * 0.01
        )

    def _choice_reason(self, order, driver, truck, estimated_hours):
        priority_reason = (
            f"prioritize express service using a highly rated driver (rating {driver['rating']:.1f})"
            if order.priority == "express"
            else f"use a suitable available driver (rating {driver['rating']:.1f})"
        )
        return (
            f"Selected truck {truck['truck_id']} and driver {driver['driver_id']}: both pass all hard rules; "
            f"the truck limits unused capacity for this {order.weight_kg:.0f} kg / "
            f"{order.volume_m3:.1f} m3 order, and the choice {priority_reason}. "
            f"Estimated trip time is {estimated_hours:.2f} hours."
        )

    def cancel_assignment(self, order_id: str) -> Optional[dict]:
        with self.lock:
            assignment = self.assignments.get(order_id)
            if not assignment or assignment["status"] != "open":
                return None
            assignment["status"] = "cancelled"
            return assignment

    def complete_assignment(self, order_id: str) -> Optional[dict]:
        with self.lock:
            assignment = self.assignments.get(order_id)
            if not assignment or assignment["status"] != "open":
                return None
            driver_id = assignment["driver"]["driver_id"]
            driver = self.drivers.get(driver_id)
            if driver:
                exact_hours = self._assignment_trip_hours.pop(
                    order_id, float(assignment["estimated_hours"])
                )
                driver["hours_driven_today"] += exact_hours
                assignment["driver"] = dict(driver)
            assignment["status"] = "completed"
            return assignment

    def route_batch(self, orders: Iterable):
        with self.lock:
            ordered = sorted(
                list(orders),
                key=lambda order: (
                    0 if order.priority == "express" else 1,
                    -order.weight_kg,
                    -order.volume_m3,
                ),
            )
            results = []
            for order in ordered:
                results.append(self.route_order(order))
            return results
