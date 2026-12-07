import pytest

from louver_diag.model import FaultSample
from louver_diag.trees import build_tree, diagnose, evaluate_tree


def make_library():
    # 12 帧等长；构造三种故障，前两帧即可区分 A/B/C
    a = (1, 10, 20, 30, 40, 50, 60, 70, 80, 85, 88, 90)
    b = (2, 20, 22, 33, 44, 55, 66, 77, 80, 85, 88, 90)
    c = (3, 30, 22, 33, 44, 55, 66, 77, 80, 85, 88, 90)
    return [
        FaultSample("A1", "FA", "故障A", "RIG-1", 4, a),
        FaultSample("A2", "FA", "故障A", "RIG-2", 2, a),
        FaultSample("B1", "FB", "故障B", "RIG-1", 5, b),
        FaultSample("C1", "FC", "故障C", "RIG-3", 1, c),
    ]


def test_early_decision_when_survivors_single_fault():
    lib = make_library()
    tree = build_tree("T", "t", lib, strategy="optimal_avg")
    result = diagnose(tree, lib, "A1", measurer=lambda f: (1, 10, 20, 30, 40, 50, 60, 70, 80, 85, 88, 90)[f])
    assert result.verdict == "diagnosed"
    assert result.fault == "FA"
    assert result.measurements >= 1
    # 频数加权平均：FA 权重 6，FB 5，FC 1；最优树应在很少帧内定案
    metrics = evaluate_tree(tree, lib)
    assert metrics.avg_measurements > 0
    assert metrics.worst_measurements >= 1


def test_no_match_goes_to_teardown():
    lib = make_library()
    tree = build_tree("T", "t", lib, strategy="fixed_order", priority=list(range(12)))
    # 第 0 帧给出库中不存在的整度角 77
    weird = [77] + [10] * 11
    result = diagnose(tree, lib, "WEIRD", measurer=lambda f: weird[f])
    assert result.verdict == "teardown"
    assert result.reason == "no_matching_sample"


def test_inseparable_cross_label_identical_vector():
    v = (5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5)
    lib = [
        FaultSample("X", "FX", "X", "RIG-1", 1, v),
        FaultSample("Y", "FY", "Y", "RIG-2", 1, v),
        FaultSample("Z", "FZ", "Z", "RIG-3", 1, (9, 9, 9, 9, 9, 9, 9, 9, 9, 9, 9, 9)),
    ]
    tree = build_tree("T", "t", lib, strategy="optimal_avg")
    metrics = evaluate_tree(tree, lib)
    xy = [c for c in metrics.per_case if c["sample_id"] in ("X", "Y")]
    assert all(c["verdict"] == "teardown" and c["reason"] == "remaining_frames_inseparable" for c in xy)
    # 同形组在任何帧都不能分裂，树应很快给出分不开结论而非量满 12 帧
    assert all(c["measurements"] <= 2 for c in xy)


def test_weighted_average_uses_frequencies():
    lib = make_library()
    tree = build_tree("T", "t", lib, strategy="fixed_order", priority=[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
    m = evaluate_tree(tree, lib)
    manual = sum(c["freq"] * c["measurements"] for c in m.per_case) / sum(s.freq for s in lib)
    assert m.avg_measurements == pytest.approx(manual)
    assert m.worst_measurements == max(c["measurements"] for c in m.per_case)
    assert m.total_weight == 12


def test_scenario_roster_selection_and_tradeoff_veto():
    from louver_diag.scenario import build_scenario, RUSH_PRIORITY
    from louver_diag.runner import build_roster
    sc = build_scenario()
    trees, metrics, decision = build_roster(sc.library)
    by_id = {m.tree_id: m for m in metrics}
    appr = by_id["T-APPROVED"]
    rush = by_id["T-RUSH"]
    avg = by_id["T-LEARN-AVG"]
    # 突击树：平均更省，但最慢台要量满 12 帧，超过获批树的 7
    assert rush.avg_measurements < appr.avg_measurements
    assert rush.worst_measurements == 12 > appr.worst_measurements
    # 规则否决 T-RUSH
    rush_comp = next(c for c in decision.comparisons if c.tree_id == "T-RUSH")
    assert rush_comp.eligible is False
    assert "最坏次数增加" in rush_comp.eligibility_reason
    # 学习树两项都改善，被选定；且是唯一 Pareto 前沿
    assert decision.selected_tree_id == "T-LEARN-AVG"
    assert decision.switched is True
    assert avg.avg_measurements < appr.avg_measurements
    assert avg.worst_measurements < appr.worst_measurements
    assert decision.pareto_frontier == ["T-LEARN-AVG"]
    # 场景包含 F6/F7 同形对，指标中它们转拆检
    insep = [c for c in avg.per_case if c["reason"] == "remaining_frames_inseparable"]
    assert {c["sample_id"] for c in insep} == {"S-F6-nominal", "S-F7-counter"}
