from louver_diag.selection import select_tree
from louver_diag.trees import TreeMetrics


def metrics(tid: str, avg: float, worst: int) -> TreeMetrics:
    return TreeMetrics(
        tree_id=tid, name=tid, strategy="test", cases=1, total_weight=10,
        avg_measurements=avg, worst_measurements=worst,
        slowest_rig="RIG-1", slowest_rig_measurements=worst, rig_max={"RIG-1": worst},
    )


def test_avg_better_but_worst_worse_is_rejected_and_incumbent_kept():
    inc = metrics("T0", 4.0, 6)
    rush = metrics("T1", 2.5, 9)  # 平均省了，最慢台变差
    decision = select_tree(inc, [rush])
    assert decision.switched is False
    assert decision.selected_tree_id == "T0"
    comp = decision.comparisons[0]
    assert comp.eligible is False
    assert comp.vs_incumbent["saves_avg"] is True
    assert comp.vs_incumbent["worst_not_increased"] is False


def test_worst_better_with_avg_unchanged_is_eligible():
    inc = metrics("T0", 3.0, 8)
    safe = metrics("T2", 3.0, 5)
    decision = select_tree(inc, [safe])
    assert decision.switched is True
    assert decision.selected_tree_id == "T2"
    assert decision.comparisons[0].eligible is True


def test_both_improved_wins_and_tie_break_by_avg():
    inc = metrics("T0", 5.0, 10)
    a = metrics("TA", 2.0, 4)
    b = metrics("TB", 1.5, 5)  # 平均更低但最坏略高（相对 TA），相对 T0 仍不增
    decision = select_tree(inc, [a, b], all_metrics=[inc, a, b])
    assert decision.selected_tree_id == "TB"  # 合规候选中按 (平均, 最坏) 字典序
    assert decision.switched is True
    # TA 与 TB 各占一个指标优势，互为 Pareto 前沿
    assert set(decision.pareto_frontier) == {"TA", "TB"}


def test_no_improvement_keeps_incumbent():
    inc = metrics("T0", 3.0, 4)
    same = metrics("T1", 3.0, 4)
    worse = metrics("T2", 3.5, 5)
    decision = select_tree(inc, [same, worse])
    assert decision.switched is False
    assert decision.selected_tree_id == "T0"
