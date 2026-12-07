"""换树决策：按两项测量指标的 Pareto 改进规则选树。

两项指标（交接说明）：

1. ``avg_measurements_by_frequency``：按样本频数加权的平均测量次数；
2. ``worst_measurements``：最慢那台（样本/台架最坏情形）的测量次数。

优先规则原文：“两项中能省一项又不增加另一项的树优先”。
即候选树相对现行获批树必须满足：

* 平均次数严格下降 且 最坏次数不增加；或
* 最坏次数严格下降 且 平均次数不增加。

只在一个指标上变好、另一个指标变差的树不允许替换现行树。
若有多棵合规候选，按题面列举顺序以 (平均, 最坏, 树ID) 字典序定唯一胜者；
没有合规候选时保留现行获批树。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence

from .trees import TreeMetrics


EPS = 1e-9


@dataclass
class TreeComparison:
    tree_id: str
    name: str
    avg: float
    worst: int
    vs_incumbent: dict = field(default_factory=dict)
    eligible: bool = False
    eligibility_reason: str = ""


@dataclass
class SelectionDecision:
    incumbent_id: str
    selected_tree_id: str
    switched: bool
    rule: str
    comparisons: list[TreeComparison]
    pareto_frontier: list[str]

    def to_dict(self) -> dict:
        return {
            "incumbent_tree_id": self.incumbent_id,
            "selected_tree_id": self.selected_tree_id,
            "switched": self.switched,
            "rule": self.rule,
            "comparisons": [c.__dict__ for c in self.comparisons],
            "pareto_frontier": self.pareto_frontier,
        }


def _pareto_dominates(a_avg: float, a_worst: int, b_avg: float, b_worst: int) -> bool:
    """a 是否在两指标上均不劣于 b 且至少一项严格更优（越小越好）。"""
    return (a_avg <= b_avg + EPS and a_worst <= b_worst
            and (a_avg < b_avg - EPS or a_worst < b_worst))


def select_tree(incumbent: TreeMetrics,
                challengers: Sequence[TreeMetrics],
                all_metrics: Optional[Sequence[TreeMetrics]] = None) -> SelectionDecision:
    """按交接规则从候选树中选出应启用的树。"""
    pool = list(all_metrics or ([incumbent] + list(challengers)))
    by_id = {m.tree_id: m for m in pool}
    if incumbent.tree_id not in by_id:
        by_id[incumbent.tree_id] = incumbent

    comparisons: list[TreeComparison] = []
    eligible: list[TreeMetrics] = []
    for m in challengers:
        saves_avg = m.avg_measurements < incumbent.avg_measurements - EPS
        saves_worst = m.worst_measurements < incumbent.worst_measurements
        avg_not_worse = m.avg_measurements <= incumbent.avg_measurements + EPS
        worst_not_worse = m.worst_measurements <= incumbent.worst_measurements
        cond_avg = saves_avg and worst_not_worse
        cond_worst = saves_worst and avg_not_worse
        comp = TreeComparison(
            tree_id=m.tree_id, name=m.name,
            avg=round(m.avg_measurements, 6), worst=m.worst_measurements,
            vs_incumbent={
                "avg_delta": round(m.avg_measurements - incumbent.avg_measurements, 6),
                "worst_delta": m.worst_measurements - incumbent.worst_measurements,
                "saves_avg": saves_avg,
                "saves_worst": saves_worst,
                "avg_not_increased": avg_not_worse,
                "worst_not_increased": worst_not_worse,
            },
            eligible=bool(cond_avg or cond_worst),
        )
        if cond_avg and cond_worst:
            comp.eligibility_reason = "两项均严格改善"
        elif cond_avg:
            comp.eligibility_reason = "平均测量次数下降且最坏次数不增加"
        elif cond_worst:
            comp.eligibility_reason = "最坏测量次数下降且平均次数不增加"
        else:
            reasons = []
            if not saves_avg and not saves_worst:
                reasons.append("两项均未节省")
            if saves_avg and not worst_not_worse:
                reasons.append("平均下降但最坏次数增加")
            if saves_worst and not avg_not_worse:
                reasons.append("最坏下降但平均次数增加")
            comp.eligibility_reason = "；".join(reasons) or "不满足优先规则"
        comparisons.append(comp)
        if comp.eligible:
            eligible.append(m)

    # Pareto 前沿（在全部树之间，两指标越小越优）。
    frontier = []
    for m in pool:
        dominated = any(
            other.tree_id != m.tree_id
            and _pareto_dominates(other.avg_measurements, other.worst_measurements,
                                  m.avg_measurements, m.worst_measurements)
            for other in pool
        )
        if not dominated:
            frontier.append(m.tree_id)

    if eligible:
        # 题面先列平均次数、后列最慢台次数：同合规时按 (平均, 最坏, ID) 定序。
        winner = min(eligible, key=lambda m: (m.avg_measurements, m.worst_measurements, m.tree_id))
        return SelectionDecision(
            incumbent_id=incumbent.tree_id, selected_tree_id=winner.tree_id, switched=True,
            rule="Pareto 改进：省一项且不增加另一项；多棵合规时按(平均次数,最慢次数,树ID)",
            comparisons=comparisons, pareto_frontier=sorted(frontier),
        )
    return SelectionDecision(
        incumbent_id=incumbent.tree_id, selected_tree_id=incumbent.tree_id, switched=False,
        rule="没有候选满足“省一项且不增加另一项”，保留现行获批树",
        comparisons=comparisons, pareto_frontier=sorted(frontier),
    )
