"""现场量尺复测：名额分配、入选机会折算与换班判定。

量尺前冻结在职与候选两套预测；旧模型报高风险的样点优先复测，
剩余名额从其他样点中按种子可复现地抽取。回执齐了按各样点的
入选机会（Horvitz–Thompson，权重 = 1/入选概率）折算同批平均
绝对误差。有样点却分不到名额的分组记为证据不足。
"""
import random

from src.domain.numeric import number
from src.enums import Rollover

FLAGGED = "flagged"
OTHER = "other"
STRATA = (FLAGGED, OTHER)


def frame(incumbent_records, candidate_records):
    """Align both models' frozen predictions per sample point before measurement."""
    challenger = {}
    for row in candidate_records:
        if row["id"] in challenger:
            raise ValueError("Candidate run lists a sample point twice.")
        challenger[row["id"]] = row
    points = []
    seen = set()
    for row in incumbent_records:
        if row["id"] in seen:
            raise ValueError("Incumbent run lists a sample point twice.")
        seen.add(row["id"])
        peer = challenger.pop(row["id"], None)
        if peer is None:
            raise ValueError("Both runs must predict the same sample points.")
        points.append({
            "point_id": row["id"],
            "stratum": FLAGGED if row["review"] else OTHER,
            "incumbent_prediction_mm": row["predicted_wear_mm"],
            "candidate_prediction_mm": peer["predicted_wear_mm"],
        })
    if challenger:
        raise ValueError("Both runs must predict the same sample points.")
    if not points:
        raise ValueError("The runs produced no sample points.")
    return points


def allocate(points, quota, seed):
    """Flagged points take slots first; the rest are drawn without replacement."""
    rng = random.Random(seed)
    chosen, takes = {}, {}
    remaining = quota
    for stratum in STRATA:
        members = sorted(point["point_id"] for point in points if point["stratum"] == stratum)
        take = min(len(members), remaining)
        remaining -= take
        takes[stratum] = {"points": len(members), "selected": take}
        chosen[stratum] = set(rng.sample(members, take)) if take else set()
    plan = []
    for point in points:
        stratum = point["stratum"]
        selected = point["point_id"] in chosen[stratum]
        plan.append({
            **point,
            "selected": selected,
            "inclusion_probability": takes[stratum]["selected"] / takes[stratum]["points"] if selected else None,
        })
    for stratum, info in takes.items():
        info["inclusion_probability"] = info["selected"] / info["points"] if info["points"] else None
    return plan, takes


def evidence_gaps(strata):
    """Groups that hold sample points yet received no measurement slot."""
    return [stratum for stratum, info in strata.items() if info["points"] > 0 and info["selected"] == 0]


def assess(points, strata, threshold):
    """Fold receipts into the batch MAE via each point's inclusion probability."""
    selected = [point for point in points if point["selected"]]
    outstanding = [point["point_id"] for point in selected if point["measured_wear_mm"] is None]
    if outstanding:
        raise ValueError(f"Receipts are still outstanding for: {', '.join(sorted(outstanding))}.")
    frame_size = len(points)

    def batch_mae(key):
        return number(
            sum(abs(point["measured_wear_mm"] - point[key]) / point["inclusion_probability"] for point in selected)
            / frame_size
        )

    mae_incumbent = batch_mae("incumbent_prediction_mm")
    mae_candidate = batch_mae("candidate_prediction_mm")
    gaps = evidence_gaps(strata)
    passes_threshold = mae_candidate <= threshold
    smaller_error = mae_candidate < mae_incumbent
    if gaps:
        outcome = Rollover.INSUFFICIENT
    elif passes_threshold and smaller_error:
        outcome = Rollover.ADOPT
    else:
        outcome = Rollover.RETAIN
    return {
        "outcome": outcome.value,
        "field_mae_incumbent": mae_incumbent,
        "field_mae_candidate": mae_candidate,
        "threshold": threshold,
        "passes_threshold": passes_threshold,
        "smaller_error": smaller_error,
        "evidence_gap": gaps,
        "measured_points": len(selected),
        "frame_size": frame_size,
    }
