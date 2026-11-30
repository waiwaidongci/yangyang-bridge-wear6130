"""End-to-end resurvey flow against a real database: plan, receipts, assessment."""
import pytest
from pydantic import ValidationError

from src.database import pool
from src.domain.contract import Parameters
from src.enums import ResurveyState, Rollover, Verdict
from src.errors import Problem
from src.models import resurveys as store
from src.schemas.resurveys import Measurement, ReceiptInput, ResurveyInput
from src.schemas.reviews import ReviewInput
from src.schemas.runs import RunInput
from src.services import compute, resurveys, reviews, runs


def plan_batch(approved_pair, accounts, quota, seed=11, key=None):
    data = ResurveyInput(
        incumbent_run_id=approved_pair["incumbent"], candidate_run_id=approved_pair["candidate"],
        quota=quota, seed=seed,
    )
    return resurveys.plan(data, accounts["analyst"], key)


def batch_points(batch_id):
    with pool.connection() as conn:
        return store.points(conn, batch_id, limit=5000)


def receipt(point, value):
    return Measurement(point_id=point["point_id"], measured_wear_mm=value)


def as_candidate(point):
    return receipt(point, point["candidate_prediction_mm"])


class TestPlanning:
    def test_allocates_flagged_first_and_freezes_predictions(self, approved_pair, accounts):
        batch = plan_batch(approved_pair, accounts, quota=22)
        assert batch["state"] == ResurveyState.OPEN
        assert batch["frame_size"] == 45
        assert batch["seed"] == 11
        assert batch["strata"]["flagged"] == {"points": 19, "selected": 19, "inclusion_probability": 1.0}
        assert batch["strata"]["other"] == {"points": 26, "selected": 3, "inclusion_probability": pytest.approx(3 / 26)}
        points = batch_points(batch["id"])
        flagged = [p for p in points if p["stratum"] == "flagged"]
        others = [p for p in points if p["stratum"] == "other"]
        assert len(flagged) == 19 and len(others) == 26
        assert all(p["selected"] and p["inclusion_probability"] == 1.0 for p in flagged)
        chosen = [p for p in others if p["selected"]]
        assert len(chosen) == 3
        assert all(p["inclusion_probability"] == pytest.approx(3 / 26) for p in chosen)
        assert all(p["inclusion_probability"] is None for p in others if not p["selected"])
        # both prediction sets are frozen before any measurement
        assert all(p["measured_wear_mm"] is None for p in points)
        assert all(p["incumbent_prediction_mm"] != p["candidate_prediction_mm"] for p in points)

    def test_draw_is_reproducible_per_seed(self, approved_pair, accounts):
        first = plan_batch(approved_pair, accounts, quota=22, seed=11)
        second = plan_batch(approved_pair, accounts, quota=22, seed=11)
        picked = lambda bid: sorted(p["point_id"] for p in batch_points(bid) if p["selected"])
        assert picked(first["id"]) == picked(second["id"])

    def test_replay_with_same_request_key_returns_same_batch(self, approved_pair, accounts):
        data = ResurveyInput(
            incumbent_run_id=approved_pair["incumbent"], candidate_run_id=approved_pair["candidate"],
            quota=12, seed=3,
        )
        first = resurveys.plan(data, accounts["analyst"], "key-1")
        second = resurveys.plan(data, accounts["analyst"], "key-1")
        assert first["id"] == second["id"]
        assert len(batch_points(first["id"])) == 45
        changed = data.model_copy(update={"quota": 13})
        with pytest.raises(Problem) as error:
            resurveys.plan(changed, accounts["analyst"], "key-1")
        assert error.value.status == 409 and error.value.code == "request_key_conflict"

    def test_requires_approved_runs(self, approved_pair, accounts):
        run = runs.submit(
            RunInput(dataset_id=approved_pair["dataset_id"], parameters=Parameters(trees=50)),
            accounts["analyst"], None,
        )
        assert compute.process_one()
        data = ResurveyInput(
            incumbent_run_id=approved_pair["incumbent"], candidate_run_id=run["id"], quota=5,
        )
        with pytest.raises(Problem) as error:
            resurveys.plan(data, accounts["analyst"], None)
        assert error.value.status == 409 and error.value.code == "run_not_approved"

    def test_requires_matching_datasets(self, approved_pair, accounts):
        from src.domain.fixture import sample_rows
        from src.schemas.datasets import DatasetInput
        from src.services import datasets

        other = datasets.ingest(
            DatasetInput(name="batch-other", rows=sample_rows()), accounts["analyst"],
        )
        run = runs.submit(
            RunInput(dataset_id=other["id"], parameters=Parameters(trees=44)), accounts["analyst"], None,
        )
        assert compute.process_one()
        reviews.decide(run["id"], accounts["reviewer"], ReviewInput(verdict=Verdict.APPROVE, note="meets the handoff rule"))
        data = ResurveyInput(
            incumbent_run_id=approved_pair["incumbent"], candidate_run_id=run["id"], quota=5,
        )
        with pytest.raises(Problem) as error:
            resurveys.plan(data, accounts["analyst"], None)
        assert error.value.status == 422 and error.value.code == "run_dataset_mismatch"

    def test_rejects_identical_runs(self, approved_pair):
        with pytest.raises(ValidationError):
            ResurveyInput(
                incumbent_run_id=approved_pair["incumbent"],
                candidate_run_id=approved_pair["incumbent"], quota=5,
            )


class TestReceipts:
    def test_out_of_order_idempotent_and_assessed_on_completion(self, approved_pair, accounts):
        batch = plan_batch(approved_pair, accounts, quota=22)
        selected = [p for p in batch_points(batch["id"]) if p["selected"]]
        assert len(selected) == 22
        first, second = selected[:10], selected[10:]
        # receipts are accepted in any order
        payload = ReceiptInput(measurements=[as_candidate(p) for p in reversed(first)])
        outcome = resurveys.record_receipts(batch["id"], payload, accounts["analyst"])
        assert outcome["state"] == ResurveyState.OPEN
        assert (outcome["accepted"], outcome["replayed"], outcome["pending"]) == (10, 0, 12)
        assert outcome["result"] is None
        # a retry neither consumes slots nor counts twice
        replay = resurveys.record_receipts(batch["id"], payload, accounts["analyst"])
        assert (replay["accepted"], replay["replayed"], replay["pending"]) == (0, 10, 12)
        # a different value for a recorded point conflicts
        with pytest.raises(Problem) as error:
            resurveys.record_receipts(batch["id"], ReceiptInput(measurements=[receipt(first[0], 0.0)]), accounts["analyst"])
        assert error.value.status == 409 and error.value.code == "receipt_conflict"
        # finishing the batch assesses it in the same call
        done = resurveys.record_receipts(
            batch["id"], ReceiptInput(measurements=[as_candidate(p) for p in second]), accounts["analyst"],
        )
        assert done["state"] == ResurveyState.ASSESSED
        result = done["result"]
        assert result["outcome"] == Rollover.ADOPT
        assert result["field_mae_candidate"] == 0.0
        assert result["field_mae_incumbent"] > 0
        assert result["passes_threshold"] and result["smaller_error"]
        assert result["measured_points"] == 22 and result["frame_size"] == 45
        # independently recompute the inclusion-probability-weighted batch MAE
        stored = batch_points(batch["id"])
        expected = (
            sum(abs(p["measured_wear_mm"] - p["incumbent_prediction_mm"]) / p["inclusion_probability"]
                for p in stored if p["selected"]) / len(stored)
        )
        assert result["field_mae_incumbent"] == pytest.approx(round(expected, 6))
        # the batch is closed once assessed
        with pytest.raises(Problem) as error:
            resurveys.record_receipts(batch["id"], payload, accounts["analyst"])
        assert error.value.status == 409 and error.value.code == "batch_assessed"
        detail = resurveys.detail(batch["id"])
        assert detail["state"] == ResurveyState.ASSESSED
        assert detail["result"]["outcome"] == Rollover.ADOPT

    def test_rejects_unknown_unscheduled_and_duplicate_points(self, approved_pair, accounts):
        batch = plan_batch(approved_pair, accounts, quota=5)
        points = batch_points(batch["id"])
        selected = next(p for p in points if p["selected"])
        unselected = next(p for p in points if not p["selected"])
        with pytest.raises(Problem) as error:
            resurveys.record_receipts(
                batch["id"], ReceiptInput(measurements=[Measurement(point_id="ghost", measured_wear_mm=3.0)]),
                accounts["analyst"],
            )
        assert error.value.status == 422 and error.value.code == "point_unknown"
        with pytest.raises(Problem) as error:
            resurveys.record_receipts(
                batch["id"], ReceiptInput(measurements=[receipt(unselected, 3.0)]), accounts["analyst"],
            )
        assert error.value.status == 422 and error.value.code == "point_not_scheduled"
        with pytest.raises(Problem) as error:
            resurveys.record_receipts(
                batch["id"], ReceiptInput(measurements=[receipt(selected, 3.0), receipt(selected, 3.0)]),
                accounts["analyst"],
            )
        assert error.value.status == 422 and error.value.code == "duplicate_point"
        # failed submissions record nothing
        assert resurveys.detail(batch["id"])["state"] == ResurveyState.OPEN
        with pool.connection() as conn:
            assert store.pending_count(conn, batch["id"]) == 5

    def test_group_without_slots_is_insufficient_evidence(self, approved_pair, accounts):
        batch = plan_batch(approved_pair, accounts, quota=10, seed=5)
        assert batch["strata"]["flagged"]["selected"] == 10
        assert batch["strata"]["other"]["selected"] == 0
        selected = [p for p in batch_points(batch["id"]) if p["selected"]]
        assert len(selected) == 10
        # measurement still proceeds as usual
        done = resurveys.record_receipts(
            batch["id"], ReceiptInput(measurements=[as_candidate(p) for p in selected]), accounts["analyst"],
        )
        result = done["result"]
        assert result["outcome"] == Rollover.INSUFFICIENT
        assert result["evidence_gap"] == ["other"]
        assert result["field_mae_candidate"] == 0.0
