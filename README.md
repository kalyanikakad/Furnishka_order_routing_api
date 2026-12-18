# Order Routing API

A small FastAPI service that assigns one valid driver and one valid truck to a delivery order.

## Setup

Requires Python 3.9+.

```bash
cd order_routing_api_solution
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` for interactive Swagger documentation.

Run tests:

```bash
python -m pytest
```

## Endpoints

### Health

```bash
curl http://127.0.0.1:8000/health
```

### Fleet

```bash
curl "http://127.0.0.1:8000/drivers"
curl "http://127.0.0.1:8000/drivers?available_only=true"
curl "http://127.0.0.1:8000/trucks"
curl "http://127.0.0.1:8000/trucks?available_only=true"
```

### Route one order

```bash
curl -X POST http://127.0.0.1:8000/orders/route \
  -H "Content-Type: application/json" \
  -d '{
    "order_id":"O1001",
    "customer":"Example Customer",
    "pickup_lat":28.61,
    "pickup_lon":77.21,
    "drop_lat":28.70,
    "drop_lon":77.10,
    "weight_kg":300,
    "volume_m3":1.5,
    "temp_controlled":false,
    "hazmat":false,
    "priority":"standard"
  }'
```

A successful response contains the order assignment, both resources, distances, estimated hours, and the reason. An unrouteable order returns HTTP `422` with a `blocked_rules` array. Reusing an active or completed `order_id` with different order details returns HTTP `409`. Validation errors return HTTP `422`; unknown assignments return HTTP `404`.

### Route a batch

```bash
curl -X POST http://127.0.0.1:8000/orders/route-batch \
  -H "Content-Type: application/json" \
  -d '[{
    "order_id":"O1002",
    "pickup_lat":28.61,
    "pickup_lon":77.21,
    "drop_lat":28.70,
    "drop_lon":77.10,
    "weight_kg":300,
    "volume_m3":1.5,
    "temp_controlled":false,
    "hazmat":false,
    "priority":"express"
  }]'
```

### Assignments

```bash
curl "http://127.0.0.1:8000/assignments"
curl "http://127.0.0.1:8000/assignments/O1001"
curl -X DELETE "http://127.0.0.1:8000/assignments/O1001"
curl -X POST "http://127.0.0.1:8000/assignments/O1001/complete"
```

`GET /assignments` accepts `?status=open`, `?status=completed`, or `?status=cancelled`.

## Routing rules

The service uses an atomic in-process lock and only reserves a pair after every hard rule passes:

1. truck is `available`, driver is `on_duty`, and neither is reserved;
2. truck weight and volume capacities cover the order;
3. temperature-controlled orders require a refrigerated truck;
4. hazardous orders require a hazmat-approved truck and certified driver;
5. GVW above 7,500 kg requires an HMV driver;
6. driver and truck share a depot;
7. the estimated trip `(depot-to-pickup + pickup-to-drop) / 40 + 0.5` keeps the driver at or below 9 hours;
8. pickup is within 100 km of the depot.

Distances use the Haversine formula with a 6,371 km Earth radius. Haversine is repeated as each candidate is evaluated, and the complete formula is shown in the response.

## Scoring and batch order

The implementation computes a lower-is-better score for every pair that passes all hard rules:

```text
score = 2.0 * unused_capacity
      + unnecessary_hazmat_penalty
      + express_rating_term
      + 0.0005 * total_distance_km
      + 0.01 * estimated_hours
```

`unused_capacity` is the sum of unused weight-capacity fraction and unused volume-capacity fraction. `unnecessary_hazmat_penalty` adds `0.15` for a hazmat-approved truck and another `0.15` for a hazmat-certified driver when the order is not hazmat. For express orders only, `express_rating_term` is `-0.5 * driver_rating`, so a higher-rated driver receives a lower (better) score. For standard orders this term is zero.

This favors a suitably sized truck, avoids consuming specialist resources unnecessarily, and gives express orders a stronger preference for a highly rated driver. Total distance and estimated hours provide small tie-break preferences. The selected pair and a plain-language reason are returned.

Batches process express orders first, then heavier orders, then larger-volume orders. The batch holds the same re-entrant lock for the complete sequence, so other routing calls cannot interleave with it. Each order is still routed independently; one unrouteable order does not roll back successful assignments for other orders in the batch.

## Retry, concurrency, cancellation, and completion

- Re-routing an open or completed `order_id` with identical order details returns the existing assignment and reserves nothing again. Reusing that ID with different details returns HTTP `409 Conflict`.
- Routing and batch routing use `RLock` around candidate selection and assignment, preventing two threads in this process from reserving the same truck or driver. This protects threads in one application process, not multiple worker processes or multiple machines.
- Cancel frees an open pair and marks the assignment cancelled. Re-routing a cancelled order is allowed.
- Completion frees the truck and adds the full-precision estimated trip hours to the driver's hours, then marks the assignment completed. A completed order cannot be allocated again.

## Input validation and data trust

Pydantic rejects missing fields, blank order IDs, non-finite or non-positive weight/volume, non-finite or out-of-range coordinates, malformed booleans in API objects, and unknown priority values. CSV startup loading skips malformed rows, keeps the first valid row for duplicate IDs, rejects invalid depots, non-finite or out-of-range driver hours/ratings, and non-finite or non-positive truck capacities, and records warnings. Unknown truck statuses are unavailable.

The source CSV duplicates `O0001`. API routing does not load the sample orders file, so no ambiguous order record is silently selected: duplicate order IDs are only relevant for assignments and API-provided orders. If a caller retries/cancels a repeated ID, the assignment store key defines the state.

## Restart behavior

State is in memory and is lost on restart. The CSV fleet is reloaded, all assignments reset, and all resources become available again. This is acceptable for the assignment/demo but not production use. Persisting assignments and resources in a transactional database would be the next step.

## Next improvements

With more time, I would add PostgreSQL persistence and database row locks, durable idempotency by `order_id`, API authentication and request limits, structured logging and metrics, date/shift reset for driver hours, and integration tests against a real ASGI server. I would also add configurable depot coordinates and data reload/reconciliation.: Candidate Instructions

## Welcome

Welcome, and thank you for taking this assignment. You will build a small API that routes delivery orders to a driver and a truck. We would like to see how you think, not only what you type. Please read this page, then `ASSIGNMENT.md`.

## What is in this folder

| Path | What it is |
|---|---|
| `ASSIGNMENT.md` | The full brief: scenario, rules, API, what we look for |
| `docs/DATA_DICTIONARY.md` | What each column in the data means |
| `data/drivers.csv`, `trucks.csv`, `orders.csv` | Sample data |
| `scripts/generate_sample_data.py` | Script that made the data. You do not need to run it |

## Steps

1. Read `ASSIGNMENT.md` and `docs/DATA_DICTIONARY.md`.
2. Look at the three CSV files. Some of the data is awkward on purpose.
3. **Create a private repository in your own GitHub account.** Do not push to this repository.
4. Copy this folder into your repository and build your solution there.
5. Write your own `README` with: how to run it, example calls, your assumptions, your scoring rule, and what you would do next.
6. Add the GitHub account named in your invitation email as a collaborator.
7. Send us the link by the deadline in the email.

## Checklist before you submit

- [ ] The service starts with the commands in your README.
- [ ] Every endpoint in `ASSIGNMENT.md` works.
- [ ] Tests run and pass with one command.
- [ ] Your README explains how you chose between several valid driver and truck pairs.
- [ ] Retries, concurrent calls and bad input are handled, or you say why not.
- [ ] No passwords, tokens or large generated files in the repository.

## Rules

- Use any language or framework. AI tools are allowed, but you must be able to explain your code.
- Work alone.
- Do not share this assignment or your solution outside the hiring process.

Good luck. We look forward to your solution.

---
*Generated by Claude*
