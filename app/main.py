import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, status
from fastapi.responses import JSONResponse

from app.models import OrderInput
from app.routing import FleetStore


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
store = FleetStore(DATA_DIR)

app = FastAPI(
    title="Order Routing API",
    description="Assign valid, available drivers and trucks to delivery orders.",
    version="1.0.0",
)


@app.get("/health")
def health():
    return {"status": "ok", "service": "order-routing-api"}


@app.get("/drivers")
def list_drivers(available_only: bool = Query(False, alias="available_only")):
    with store.lock:
        reserved = store.reserved_driver_ids()
        drivers = list(store.drivers.values())
        if available_only:
            drivers = [
                driver for driver in drivers
                if driver["on_duty"] and driver["driver_id"] not in reserved
            ]
        return {"drivers": drivers}


@app.get("/trucks")
def list_trucks(available_only: bool = Query(False, alias="available_only")):
    with store.lock:
        reserved = store.reserved_truck_ids()
        trucks = list(store.trucks.values())
        if available_only:
            trucks = [
                truck for truck in trucks
                if truck["status"] == "available" and truck["truck_id"] not in reserved
            ]
        return {"trucks": trucks}


@app.post("/orders/route", status_code=200)
def route_order(order: OrderInput):
    result = store.route_order(order)
    if result.get("conflict"):
        return JSONResponse(status_code=409, content=result)
    if not result["routed"]:
        return JSONResponse(status_code=422, content=result)
    return result


@app.post("/orders/route-batch", status_code=200)
def route_batch(orders: list[OrderInput]):
    if len(orders) == 0:
        raise HTTPException(status_code=422, detail="orders must contain at least one order")
    results = store.route_batch(orders)
    return {
        "count": len(results),
        "routed_count": sum(1 for item in results if item["routed"]),
        "results": results,
    }


@app.get("/assignments")
def list_assignments(status_filter: Optional[str] = Query(None, alias="status")):
    with store.lock:
        assignments = list(store.assignments.values())
        if status_filter:
            if status_filter not in {"open", "completed", "cancelled"}:
                raise HTTPException(status_code=422, detail="status must be open, completed, or cancelled")
            assignments = [item for item in assignments if item["status"] == status_filter]
        return {"assignments": assignments}


@app.get("/assignments/{order_id}")
def get_assignment(order_id: str):
    with store.lock:
        assignment = store.assignments.get(order_id)
    if not assignment:
        raise HTTPException(status_code=404, detail=f"No assignment exists for order_id {order_id}")
    return assignment


@app.delete("/assignments/{order_id}")
def cancel_assignment(order_id: str):
    assignment = store.cancel_assignment(order_id)
    if not assignment:
        raise HTTPException(status_code=404, detail="No open assignment exists for this order")
    return {"cancelled": True, "assignment": assignment}


@app.post("/assignments/{order_id}/complete")
def complete_assignment(order_id: str):
    assignment = store.complete_assignment(order_id)
    if not assignment:
        raise HTTPException(status_code=404, detail="No open assignment exists for this order")
    return {"completed": True, "assignment": assignment}
