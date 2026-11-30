"""Pure-domain tests for allocation, inclusion-probability weighting and the rollover rule."""
import pytest

from src.domain import resurvey
from src.enums import Rollover


def make_points(flagged, other):
    return [
        {"point_id": pid, "stratum": resurvey.FLAGGED,
         "incumbent_prediction_mm": 0.0, "candidate_prediction_mm": 0.0}
        for pid in flagged
    ] + [
        {"point_id": pid, "stratum": resurvey.OTHER,
         "incumbent_prediction_mm": 0.0, "candidate_prediction_mm": 0.0}
        for pid in other
    ]


def record(point_id, review, pred):
    return {"id": point_id, "review": review, "predicted_wear_mm": pred}


class TestFrame:
    def test_aligns_predictions_by_point_id(self):
        incumbent = [record("a", True, 10.0), record("b", False, 5.0)]
        candidate = [record("b", False, 4.0), record("a", True, 8.0)]  # order differs
        points = resurvey.frame(incumbent, candidate)
        assert [(p["point_id"], p["stratum"]) for p in points] == [("a", "flagged"), ("b", "other")]
        assert points[0]["incumbent_prediction_mm"] == 10.0
        assert points[0]["candidate_prediction_mm"] == 8.0

    def test_rejects_missing_or_extra_points(self):
        incumbent = [record("a", True, 1.0), record("b", False, 2.0)]
        with pytest.raises(ValueError):
            resurvey.frame(incumbent, [record("a", True, 1.0)])
        with pytest.raises(ValueError):
            resurvey.frame(incumbent, [record("a", True, 1.0), record("c", False, 2.0)])

    def test_rejects_duplicate_candidate_ids(self):
        with pytest.raises(ValueError):
            resurvey.frame([record("a", True, 1.0)], [record("a", True, 1.0), record("a", True, 2.0)])

    def test_rejects_duplicate_incumbent_ids(self):
        with pytest.raises(ValueError):
            resurvey.frame(
                [record("a", True, 1.0), record("a", True, 2.0)],
                [record("a", True, 1.0)],
            )

    def test_rejects_empty_frame(self):
        with pytest.raises(ValueError):
            resurvey.frame([], [])


class TestAllocate:
    def test_flagged_points_take_slots_first(self):
        points = make_points([f"f{i}" for i in range(3)], [f"o{i}" for i in range(5)])
        plan, strata = resurvey.allocate(points, quota=2, seed=1)
        assert strata["flagged"]["selected"] == 2
        assert strata["other"]["selected"] == 0
        selected = {p["point_id"] for p in plan if p["selected"]}
        assert selected <= {f"f{i}" for i in range(3)}
        for point in plan:
            if point["selected"]:
                assert point["inclusion_probability"] == pytest.approx(2 / 3)
            else:
                assert point["inclusion_probability"] is None

    def test_remaining_slots_are_drawn_from_other_points(self):
        points = make_points([f"f{i}" for i in range(3)], [f"o{i}" for i in range(5)])
        plan, strata = resurvey.allocate(points, quota=4, seed=1)
        assert strata["flagged"] == {"points": 3, "selected": 3, "inclusion_probability": 1.0}
        assert strata["other"]["selected"] == 1
        for point in plan:
            if point["stratum"] == "flagged":
                assert point["selected"] and point["inclusion_probability"] == 1.0
            elif point["selected"]:
                assert point["inclusion_probability"] == pytest.approx(1 / 5)

    def test_quota_covering_everyone_is_a_census(self):
        points = make_points(["f1"], ["o1", "o2"])
        plan, strata = resurvey.allocate(points, quota=99, seed=1)
        assert all(p["selected"] and p["inclusion_probability"] == 1.0 for p in plan)
        assert resurvey.evidence_gaps(strata) == []

    def test_draw_is_reproducible_for_a_seed(self):
        points = make_points([f"f{i}" for i in range(4)], [f"o{i}" for i in range(20)])
        first, _ = resurvey.allocate(points, quota=8, seed=42)
        second, _ = resurvey.allocate(points, quota=8, seed=42)
        assert [p["point_id"] for p in first if p["selected"]] == [p["point_id"] for p in second if p["selected"]]

    def test_no_flagged_points_gives_everything_to_the_rest(self):
        points = make_points([], ["o1", "o2", "o3"])
        plan, strata = resurvey.allocate(points, quota=2, seed=1)
        assert strata["flagged"]["points"] == 0
        assert sum(p["selected"] for p in plan) == 2
        assert resurvey.evidence_gaps(strata) == []


class TestEvidenceGaps:
    def test_group_with_points_but_no_slots_is_a_gap(self):
        strata = {"flagged": {"points": 3, "selected": 3}, "other": {"points": 5, "selected": 0}}
        assert resurvey.evidence_gaps(strata) == ["other"]

    def test_empty_group_is_not_a_gap(self):
        strata = {"flagged": {"points": 0, "selected": 0}, "other": {"points": 5, "selected": 2}}
        assert resurvey.evidence_gaps(strata) == []


def measured(point_id, selected, probability, incumbent, candidate, actual):
    return {
        "point_id": point_id, "selected": selected, "inclusion_probability": probability,
        "incumbent_prediction_mm": incumbent, "candidate_prediction_mm": candidate,
        "measured_wear_mm": actual,
    }


class TestAssess:
    strata = {"flagged": {"points": 2, "selected": 2}, "other": {"points": 4, "selected": 2}}

    def points(self, candidate_shift=0.0):
        return [
            measured("f1", True, 1.0, 10.0, 8.0 + candidate_shift, 9.0),
            measured("f2", True, 1.0, 5.0, 4.0 + candidate_shift, 4.5),
            measured("o1", True, 0.5, 6.0, 5.0 + candidate_shift, 5.0),
            measured("o2", True, 0.5, 3.0, 3.0 + candidate_shift, 4.0),
            measured("o3", False, None, 1.0, 1.0, None),
            measured("o4", False, None, 1.0, 1.0, None),
        ]

    def test_horvitz_thompson_weights_by_inclusion_probability(self):
        result = resurvey.assess(self.points(), self.strata, threshold=2.5)
        # (1/6) * (|9-10|/1 + |4.5-5|/1 + |5-6|/0.5 + |4-3|/0.5) = 5.5/6
        assert result["field_mae_incumbent"] == round(5.5 / 6, 6)
        # (1/6) * (|9-8|/1 + |4.5-4|/1 + |5-5|/0.5 + |4-3|/0.5) = 3.5/6
        assert result["field_mae_candidate"] == round(3.5 / 6, 6)
        assert result["measured_points"] == 4
        assert result["frame_size"] == 6

    def test_adopt_requires_threshold_and_smaller_error(self):
        result = resurvey.assess(self.points(), self.strata, threshold=2.5)
        assert result["outcome"] == Rollover.ADOPT
        assert result["passes_threshold"] and result["smaller_error"]

    def test_retain_when_candidate_misses_the_threshold(self):
        result = resurvey.assess(self.points(candidate_shift=10.0), self.strata, threshold=2.5)
        assert result["outcome"] == Rollover.RETAIN
        assert not result["passes_threshold"]

    def test_retain_when_candidate_error_is_not_smaller(self):
        points = self.points()
        for point in points:
            if point["selected"]:
                point["candidate_prediction_mm"] = point["incumbent_prediction_mm"]
        result = resurvey.assess(points, self.strata, threshold=2.5)
        assert result["outcome"] == Rollover.RETAIN
        assert not result["smaller_error"]

    def test_threshold_is_inclusive(self):
        points = self.points()
        result = resurvey.assess(points, self.strata, threshold=round(3.5 / 6, 6))
        assert result["passes_threshold"]
        assert result["outcome"] == Rollover.ADOPT

    def test_group_without_slots_means_insufficient_evidence(self):
        strata = {"flagged": {"points": 2, "selected": 2}, "other": {"points": 4, "selected": 0}}
        result = resurvey.assess(self.points(), strata, threshold=2.5)
        assert result["outcome"] == Rollover.INSUFFICIENT
        assert result["evidence_gap"] == ["other"]

    def test_outstanding_receipts_block_assessment(self):
        points = self.points()
        points[0]["measured_wear_mm"] = None
        with pytest.raises(ValueError, match="outstanding"):
            resurvey.assess(points, self.strata, threshold=2.5)

    def test_census_matches_plain_mean_absolute_error(self):
        points = make_points(["f1", "f2"], ["o1", "o2"])
        plan, strata = resurvey.allocate(points, quota=4, seed=3)
        actuals = {"f1": 2.0, "f2": 5.0, "o1": 1.0, "o2": 4.0}
        for point in plan:
            point["incumbent_prediction_mm"] = 1.5
            point["candidate_prediction_mm"] = 3.0
            point["measured_wear_mm"] = actuals[point["point_id"]]
        result = resurvey.assess(plan, strata, threshold=2.5)
        assert result["field_mae_incumbent"] == round(sum(abs(v - 1.5) for v in actuals.values()) / 4, 6)
        assert result["field_mae_candidate"] == round(sum(abs(v - 3.0) for v in actuals.values()) / 4, 6)
