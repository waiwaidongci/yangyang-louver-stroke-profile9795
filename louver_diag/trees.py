"""已知故障学判别树：树结构、确定性学习、逐帧排查与测量次数核算。

树的每个内部节点问“下一帧量哪个帧号”，分支按该帧的整度读数取值；
叶子给出结论。排查时并不只信叶子分类，而是在每一帧后用全部已测帧
对样本库做精确匹配，落实交接规则：

* 存活样本只剩一种故障 -> ``diagnosed``（定案，提前停测）；
* 没有任何匹配样本 -> ``teardown / no_matching_sample``；
* 树已无可问帧而仍有多种故障 -> ``teardown / remaining_frames_inseparable``。

测量次数 = 实际发出的帧订单数。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence

from .model import (
    FRAME_COUNT,
    REASON_INSEPARABLE,
    REASON_NO_MATCH,
    REASON_PURE_FAULT,
    VERDICT_DIAGNOSED,
    VERDICT_TEARDOWN,
    DiagnosisResult,
    FaultSample,
    Measurer,
    TraceStep,
    fault_labels,
    match_samples,
)


@dataclass
class Leaf:
    kind: str  # "diagnose" | "teardown"
    fault: Optional[str] = None
    reason: Optional[str] = None

    def describe(self) -> str:
        if self.kind == "diagnose":
            return f"定案:{self.fault}"
        return f"拆检:{self.reason}"


@dataclass
class Node:
    frame: int
    branches: dict[int, "Node | Leaf"] = field(default_factory=dict)
    fallback: Leaf = field(default_factory=lambda: Leaf("teardown", reason=REASON_NO_MATCH))

    def child_for(self, angle: int) -> "Node | Leaf":
        return self.branches.get(angle, self.fallback)


TreeBranch = Node | Leaf


@dataclass
class DecisionTree:
    tree_id: str
    name: str
    strategy: str
    root: Node | Leaf
    frame_count: int = FRAME_COUNT
    note: str = ""

    def describe(self) -> str:
        return f"{self.tree_id}({self.name}, strategy={self.strategy})"


def _group_key(sample: FaultSample, frame: int) -> int:
    return sample.frames[frame]


def _splittable_frames(group: Sequence[FaultSample], measured: frozenset[int],
                       frame_count: int) -> list[int]:
    """尚有区分度的未测帧：该帧在组内至少出现两种整度读数。"""
    result = []
    for f in range(frame_count):
        if f in measured:
            continue
        values = {s.frames[f] for s in group}
        if len(values) > 1:
            result.append(f)
    return result


def _build_fixed_priority(group: list[FaultSample], measured: frozenset[int],
                          priority: Sequence[int], frame_count: int) -> Node | Leaf:
    labels = {s.fault for s in group}
    if len(labels) == 1:
        return Leaf("diagnose", fault=next(iter(labels)), reason=REASON_PURE_FAULT)
    if not group:
        return Leaf("teardown", reason=REASON_NO_MATCH)
    chosen: Optional[int] = None
    for f in priority:
        if f not in measured and len({s.frames[f] for s in group}) > 1:
            chosen = f
            break
    if chosen is None:
        return Leaf("teardown", reason=REASON_INSEPARABLE)
    node = Node(frame=chosen)
    groups: dict[int, list[FaultSample]] = {}
    for s in group:
        groups.setdefault(s.frames[chosen], []).append(s)
    for value, sub in groups.items():
        node.branches[value] = _build_fixed_priority(sub, measured | {chosen}, priority, frame_count)
    return node


def _build_optimal(group: list[FaultSample], measured: frozenset[int],
                   frame_count: int, objective: str) -> Node | Leaf:
    """按加权平均（``avg``）或最坏次数（``worst``）做动态规划选帧并重建树。

    状态是“当前匹配组 + 已测帧集合”。每选一个帧，组按读数分裂；
    每条边对组内每个样本计一次测量。纯故障组立即定案（后续 0 次）；
    剩余帧都不能分裂该组时判定余帧分不开。
    """
    labels = {s.fault for s in group}
    if len(labels) == 1:
        return Leaf("diagnose", fault=next(iter(labels)), reason=REASON_PURE_FAULT)
    if not group:
        return Leaf("teardown", reason=REASON_NO_MATCH)

    splittable = _splittable_frames(group, measured, frame_count)
    if not splittable:
        return Leaf("teardown", reason=REASON_INSEPARABLE)

    total_weight = sum(s.freq for s in group)

    def partition(frame: int) -> dict[int, list[FaultSample]]:
        parts: dict[int, list[FaultSample]] = {}
        for s in group:
            parts.setdefault(s.frames[frame], []).append(s)
        return parts

    best_frame: Optional[int] = None
    best_cost: Optional[float] = None
    best_children: Optional[dict[int, Node | Leaf]] = None

    for f in splittable:
        parts = partition(f)
        child_nodes: dict[int, Node | Leaf] = {}
        if objective == "avg":
            # 本帧每个样本都量一次 -> total_weight；之后各分支按频数加权。
            cost = float(total_weight)
            for value, sub in parts.items():
                child = _build_optimal(sub, measured | {f}, frame_count, objective)
                child_nodes[value] = child
                cost += _weighted_remaining_cost(child, sub, frame_count, objective)
        else:  # worst：该帧一次 + 各分支中最坏的后续次数
            worst_after = 0
            for value, sub in parts.items():
                child = _build_optimal(sub, measured | {f}, frame_count, objective)
                child_nodes[value] = child
                worst_after = max(worst_after, _worst_remaining_depth(child, sub, frame_count))
            cost = float(1 + worst_after)
        if best_cost is None or cost < best_cost - 1e-12:
            best_cost, best_frame, best_children = cost, f, child_nodes

    node = Node(frame=best_frame)  # type: ignore[arg-type]
    node.branches = best_children or {}  # type: ignore[assignment]
    return node


def _weighted_remaining_cost(node: Node | Leaf, group: list[FaultSample],
                             frame_count: int, objective: str) -> float:
    """子树中组内样本的加权剩余测量次数（与模拟口径一致，用于 DP 评估）。"""
    if isinstance(node, Leaf):
        return 0.0
    total = 0.0
    for s in group:
        cur: Node | Leaf = node
        depth = 0
        readings: dict[int, int] = {}
        while isinstance(cur, Node):
            f = cur.frame
            a = s.frames[f]
            readings[f] = a
            depth += 1
            survivors = [x for x in group if all(x.frames[ff] == vv for ff, vv in readings.items())]
            labels_here = {x.fault for x in survivors}
            if len(labels_here) == 1 or not survivors:
                break
            cur = cur.child_for(a)
        total += s.freq * depth
    return total


def _worst_remaining_depth(node: Node | Leaf, group: list[FaultSample],
                           frame_count: int) -> int:
    worst = 0
    for s in group:
        cur: Node | Leaf = node
        depth = 0
        readings: dict[int, int] = {}
        while isinstance(cur, Node):
            f = cur.frame
            a = s.frames[f]
            readings[f] = a
            depth += 1
            survivors = [x for x in group if all(x.frames[ff] == vv for ff, vv in readings.items())]
            labels_here = {x.fault for x in survivors}
            if len(labels_here) == 1 or not survivors:
                break
            cur = cur.child_for(a)
        worst = max(worst, depth)
    return worst


def _build_full_chain(group: list[FaultSample], measured: frozenset[int],
                      priority: Sequence[int], frame_count: int) -> Node | Leaf:
    """严格链：按 priority 逐帧建节点（即使该帧在组内只有一种读数也照问）。

    用于模拟“不问自适应省略、每单把行程帧走完”的粗放树；纯故障组仍可由
    排查循环提前定案，但整度同形的异故障组会走完所有帧才转拆检。
    """
    labels = {s.fault for s in group}
    if len(labels) == 1:
        return Leaf("diagnose", fault=next(iter(labels)), reason=REASON_PURE_FAULT)
    if not group:
        return Leaf("teardown", reason=REASON_NO_MATCH)
    remaining = [f for f in priority if f not in measured]
    if not remaining:
        return Leaf("teardown", reason=REASON_INSEPARABLE)
    frame = remaining[0]
    node = Node(frame=frame)
    groups: dict[int, list[FaultSample]] = {}
    for s in group:
        groups.setdefault(s.frames[frame], []).append(s)
    for value, sub in groups.items():
        node.branches[value] = _build_full_chain(sub, measured | {frame}, priority, frame_count)
    return node


def build_tree(
    tree_id: str,
    name: str,
    samples: Sequence[FaultSample],
    strategy: str = "optimal_avg",
    priority: Optional[Sequence[int]] = None,
    frame_count: int = FRAME_COUNT,
    note: str = "",
) -> DecisionTree:
    """学习一棵判别树。

    strategy:
      * ``legacy_reverse``：现行获批 SOP 的固定帧序 11->0（只在能分裂处落节点）；
      * ``optimal_avg``：按样本频数加权的平均测量次数最优自适应树；
      * ``optimal_worst``：最小化最慢样本测量次数的自适应树；
      * ``fixed_order``：按给定 priority 的严格链序（priority 必给）。
    """
    samples = list(samples)
    if strategy in ("optimal_avg", "optimal_worst"):
        root = _build_optimal(samples, frozenset(), frame_count,
                              "avg" if strategy == "optimal_avg" else "worst")
    elif strategy == "legacy_reverse":
        order = list(range(frame_count - 1, -1, -1)) if priority is None else list(priority)
        root = _build_fixed_priority(samples, frozenset(), order, frame_count)
    elif strategy == "fixed_order":
        if priority is None:
            raise ValueError("fixed_order requires an explicit priority")
        root = _build_fixed_priority(samples, frozenset(), list(priority), frame_count)
    elif strategy == "full_chain":
        if priority is None:
            priority = list(range(frame_count))
        root = _build_full_chain(samples, frozenset(), list(priority), frame_count)
    else:
        raise ValueError(f"unknown strategy: {strategy}")
    return DecisionTree(tree_id=tree_id, name=name, strategy=strategy, root=root,
                         frame_count=frame_count, note=note)


def next_tree_frame(tree: DecisionTree, readings: dict[int, int]) -> Optional[int]:
    """沿树按已测读数下行，返回下一个应量的帧号；到叶子则返回 None。"""
    cur: Node | Leaf = tree.root
    while isinstance(cur, Node):
        frame = cur.frame
        if frame not in readings:
            return frame
        cur = cur.child_for(readings[frame])
    return None


def plan_action(
    tree: DecisionTree,
    samples: Sequence[FaultSample],
    readings: dict[int, int],
) -> dict:
    """根据当前全部实测读数决定下一步：定案 / 拆检 / 再量一帧。

    这是排查规则的唯一纯函数口径，内存模拟与持久化台架工作流共用。
    """
    survivors = match_samples(samples, readings)
    labels = fault_labels(survivors)
    survivor_ids = tuple(s.id for s in survivors)
    if not survivors:
        return {"action": VERDICT_TEARDOWN, "reason": REASON_NO_MATCH, "fault": None,
                "survivors": survivor_ids, "labels": labels}
    if len(labels) == 1:
        return {"action": VERDICT_DIAGNOSED, "reason": REASON_PURE_FAULT, "fault": labels[0],
                "survivors": survivor_ids, "labels": labels}
    frame = next_tree_frame(tree, readings)
    if frame is None:
        return {"action": VERDICT_TEARDOWN, "reason": REASON_INSEPARABLE, "fault": None,
                "survivors": survivor_ids, "labels": labels}
    return {"action": "measure", "frame": frame, "reason": None, "fault": None,
            "survivors": survivor_ids, "labels": labels}


def diagnose(
    tree: DecisionTree,
    samples: Sequence[FaultSample],
    target_id: str,
    measurer: Measurer,
    rig: Optional[str] = None,
) -> DiagnosisResult:
    """按交接规则对单个对象执行逐帧排查。``measurer(frame)`` 回读整度角度。"""
    readings: dict[int, int] = {}
    trace: list[TraceStep] = []
    step = 0
    while True:
        plan = plan_action(tree, samples, readings)
        trace.append(TraceStep(
            index=step, frame=None, angle=None,
            survivors=plan["survivors"], fault_labels=plan["labels"],
            note="匹配筛选",
        ))
        if plan["action"] == VERDICT_DIAGNOSED:
            return DiagnosisResult(target_id, VERDICT_DIAGNOSED, plan["reason"],
                                   plan["fault"], step, readings, trace, rig)
        if plan["action"] == VERDICT_TEARDOWN:
            return DiagnosisResult(target_id, VERDICT_TEARDOWN, plan["reason"], None,
                                   step, readings, trace, rig)
        frame = plan["frame"]
        angle = int(measurer(frame))
        readings[frame] = angle
        step += 1
        after = match_samples(samples, readings)
        trace.append(TraceStep(
            index=step, frame=frame, angle=angle,
            survivors=tuple(s.id for s in after),
            fault_labels=fault_labels(after),
            note=f"量第 {frame} 帧并回读 {angle}°",
        ))


@dataclass
class TreeMetrics:
    tree_id: str
    name: str
    strategy: str
    cases: int
    total_weight: int
    avg_measurements: float
    worst_measurements: int
    slowest_rig: Optional[str]
    slowest_rig_measurements: int
    rig_max: dict[str, int] = field(default_factory=dict)
    diagnosed: int = 0
    teardown_no_match: int = 0
    teardown_inseparable: int = 0
    per_case: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "tree_id": self.tree_id,
            "name": self.name,
            "strategy": self.strategy,
            "cases": self.cases,
            "total_frequency_weight": self.total_weight,
            "avg_measurements_by_frequency": round(self.avg_measurements, 6),
            "worst_measurements": self.worst_measurements,
            "slowest_rig": self.slowest_rig,
            "slowest_rig_measurements": self.slowest_rig_measurements,
            "rig_max_measurements": self.rig_max,
            "diagnosed": self.diagnosed,
            "teardown_no_match": self.teardown_no_match,
            "teardown_inseparable": self.teardown_inseparable,
            "per_case": self.per_case,
        }


def evaluate_tree(tree: DecisionTree, samples: Sequence[FaultSample]) -> TreeMetrics:
    """用全部已知样本（按频数加权）核算一棵树的两项测量指标与结局分布。"""
    weighted_sum = 0
    total_weight = 0
    worst = 0
    rig_max: dict[str, int] = {}
    diagnosed = no_match = inseparable = 0
    per_case: list[dict] = []
    for sample in samples:
        result = diagnose(
            tree, samples, sample.id,
            measurer=lambda f, s=sample: s.frames[f],
            rig=sample.rig,
        )
        count = result.steps
        weighted_sum += sample.freq * count
        total_weight += sample.freq
        worst = max(worst, count)
        rig_max[sample.rig] = max(rig_max.get(sample.rig, 0), count)
        if result.verdict == VERDICT_DIAGNOSED:
            diagnosed += 1
        elif result.reason == REASON_NO_MATCH:
            no_match += 1
        else:
            inseparable += 1
        per_case.append({
            "sample_id": sample.id,
            "fault": sample.fault,
            "fault_name": sample.fault_name,
            "rig": sample.rig,
            "freq": sample.freq,
            "measurements": count,
            "verdict": result.verdict,
            "reason": result.reason,
            "concluded_fault": result.fault,
            "readings_by_frame": {str(k): v for k, v in sorted(result.readings.items())},
        })
    slowest_rig = max(rig_max, key=lambda r: (rig_max[r], r)) if rig_max else None
    return TreeMetrics(
        tree_id=tree.tree_id, name=tree.name, strategy=tree.strategy,
        cases=len(samples), total_weight=total_weight,
        avg_measurements=weighted_sum / total_weight if total_weight else 0.0,
        worst_measurements=worst,
        slowest_rig=slowest_rig,
        slowest_rig_measurements=rig_max.get(slowest_rig, 0) if slowest_rig else 0,
        rig_max=dict(sorted(rig_max.items())),
        diagnosed=diagnosed, teardown_no_match=no_match,
        teardown_inseparable=inseparable, per_case=per_case,
    )
