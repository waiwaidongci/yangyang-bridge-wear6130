import secrets
from uuid import uuid4

from src.database import pool
from src.domain import decision
from src.domain import resurvey as domain
from src.enums import ResurveyState, RunState, Verdict
from src.errors import Problem
from src.models import audit, resurveys, reviews, runs


def _approved_run(conn, run_id):
    run = runs.retrieve(conn, run_id)
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    if run["state"] != RunState.SUCCEEDED:
        raise Problem(409, "run_not_complete", "Resurvey requires successful runs.")
    review = reviews.retrieve(conn, run["id"])
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "run_not_approved", "Resurvey requires reviewer-approved runs.")
    return run


def plan(data, actor_id, key):
    with pool.connection() as conn:
        incumbent = _approved_run(conn, data.incumbent_run_id)
        candidate = _approved_run(conn, data.candidate_run_id)
        if incumbent["dataset_id"] != candidate["dataset_id"]:
            raise Problem(422, "run_dataset_mismatch", "Both runs must target the same observation batch.")
        try:
            points = domain.frame(
                incumbent["report"]["artifact"]["records"], candidate["report"]["artifact"]["records"],
            )
        except ValueError as error:
            raise Problem(422, "frame_mismatch", str(error)) from None
        seed = data.seed if data.seed is not None else secrets.randbelow(2**63)
        allocation, strata = domain.allocate(points, data.quota, seed)
        batch, created = resurveys.create(
            conn, uuid4(), data, incumbent["dataset_id"], seed, len(points), strata, actor_id, key,
        )
        if not created:
            same = (
                batch["incumbent_run_id"] == data.incumbent_run_id
                and batch["candidate_run_id"] == data.candidate_run_id
                and batch["survey_date"] == data.survey_date
                and batch["quota"] == data.quota
                and batch["seed"] == seed
            )
            if not same:
                raise Problem(409, "request_key_conflict", "Use a different idempotency key for this resurvey.")
        else:
            resurveys.insert_points(conn, batch["id"], allocation)
            audit.record(conn, actor_id, "resurvey.planned", batch["id"], {
                "dataset_id": str(incumbent["dataset_id"]),
                "quota": data.quota, "seed": seed, "strata": strata,
            })
        return resurveys.retrieve(conn, batch["id"])


def detail(batch_id):
    with pool.connection() as conn:
        batch = resurveys.retrieve(conn, batch_id)
    if batch is None:
        raise Problem(404, "batch_missing", "Resurvey batch was not found.")
    return batch


def list_batches(limit, offset):
    with pool.connection() as conn:
        return resurveys.latest(conn, limit, offset)


def point_page(batch_id, limit, offset):
    batch = detail(batch_id)
    with pool.connection() as conn:
        items = resurveys.points(conn, batch_id, limit, offset)
    return {
        "batch_id": batch["id"], "state": batch["state"], "total": batch["frame_size"],
        "offset": offset, "items": items,
    }


def record_receipts(batch_id, data, actor_id):
    with pool.connection() as conn:
        batch = resurveys.retrieve(conn, batch_id, lock=True)
        if batch is None:
            raise Problem(404, "batch_missing", "Resurvey batch was not found.")
        if batch["state"] != ResurveyState.OPEN:
            raise Problem(409, "batch_assessed", "This resurvey batch is already assessed.")
        known = {row["point_id"]: row for row in resurveys.points(conn, batch_id)}
        seen = set()
        fresh = []
        replayed = 0
        for measurement in data.measurements:
            point_id = measurement.point_id
            if point_id in seen:
                raise Problem(422, "duplicate_point", f"{point_id} appears twice in this submission.")
            seen.add(point_id)
            point = known.get(point_id)
            if point is None:
                raise Problem(422, "point_unknown", f"{point_id} is not part of this resurvey batch.")
            if not point["selected"]:
                raise Problem(422, "point_not_scheduled", f"{point_id} received no measurement slot.")
            if point["measured_wear_mm"] is not None:
                if point["measured_wear_mm"] == measurement.measured_wear_mm:
                    replayed += 1
                    continue
                raise Problem(409, "receipt_conflict", f"{point_id} already has a different measurement.")
            fresh.append(measurement)
        for measurement in fresh:
            resurveys.record_measurement(conn, batch_id, measurement.point_id, measurement.measured_wear_mm)
        pending = resurveys.pending_count(conn, batch_id)
        result = None
        if pending == 0:
            measured = resurveys.points(conn, batch_id)
            result = domain.assess(measured, batch["strata"], decision.RULE["threshold"])
            resurveys.complete(conn, batch_id, result)
            audit.record(conn, actor_id, "resurvey.assessed", batch_id, {
                "outcome": result["outcome"],
                "field_mae_incumbent": result["field_mae_incumbent"],
                "field_mae_candidate": result["field_mae_candidate"],
            })
        if fresh:
            audit.record(conn, actor_id, "resurvey.receipt", batch_id, {"accepted": len(fresh), "pending": pending})
        return {
            "batch_id": batch["id"],
            "state": ResurveyState.ASSESSED if result is not None else ResurveyState.OPEN,
            "accepted": len(fresh), "replayed": replayed, "pending": pending, "result": result,
        }
