"""端到端演示：选树 -> 并发接单/换树 -> 中断续跑 -> 产物落盘。

运行：``/opt/solo2611/python/bin/python -m louver_diag.cli demo``
"""
from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path
from typing import Any

from .model import FRAME_COUNT
from .scenario import RUSH_PRIORITY, build_demo_scenario, write_data_file
from .selection import SelectionDecision, select_tree
from .trees import DecisionTree, TreeMetrics, build_tree, evaluate_tree
from .workshop import ScriptedBench, Workshop

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts"

INCUMBENT_ID = "T-APPROVED"
ORDER_PLAN = [
    ("O-101", "RIG-2", "U-101"),
    ("O-102", "RIG-1", "U-102"),
    ("O-103", "RIG-3", "U-103"),
    ("O-104", "RIG-3", "U-104"),
    ("O-105", "RIG-2", "U-105"),
]


def build_roster(library) -> tuple[dict[str, DecisionTree], list[TreeMetrics], SelectionDecision]:
    trees = [
        build_tree(
            "T-APPROVED", "现行获批树·顺帧序", library, strategy="fixed_order",
            priority=list(range(FRAME_COUNT)),
            note="获批 SOP：按帧号 0→11 顺序取帧，匹配收敛即定案"),
        build_tree(
            "T-RUSH", "突击树·高频优先全链", library, strategy="full_chain",
            priority=RUSH_PRIORITY,
            note="邻班经验树：高判别帧前置，但未收敛分支仍走完整 12 帧链"),
        build_tree(
            "T-LEARN-AVG", "新学判别树·频数加权最优", library, strategy="optimal_avg",
            note="以样本频数加权的平均测量次数为目标动态规划学习"),
        build_tree(
            "T-LEARN-WORST", "新学判别树·最慢台最优", library, strategy="optimal_worst",
            note="以最坏情形测量次数为目标的极小化树"),
    ]
    tree_map = {t.tree_id: t for t in trees}
    metrics = [evaluate_tree(t, library) for t in trees]
    incumbent = metrics[0]
    decision = select_tree(incumbent, metrics[1:], all_metrics=metrics)
    return tree_map, metrics, decision


def _order_dispatch_sequence(state: dict) -> list[tuple[str, int]]:
    return [(t["order_id"], t["frame"]) for t in state["frame_tasks"]]


def _final_order_table(state: dict) -> dict[str, dict]:
    out = {}
    for o in state["orders"]:
        out[o["order_id"]] = {
            "rig": o["rig"], "unit": o["unit_key"],
            "state": o["state"], "verdict": o["verdict"], "reason": o["reason"],
            "fault": o["fault"], "steps": o["steps"],
            "accepted_seq": o["accepted_seq"], "tree_at_accept": o["tree_at_accept"],
        }
    return out


def run_scripted_workflow(db_path: Path, scenario, tree_map: dict[str, DecisionTree],
                          selected_id: str, crash_at: tuple[str, int] | None = None,
                          trace: list[dict] | None = None) -> dict[str, Any]:
    """按固定先后线性化执行“接单/换树并发”脚本；可选在指定单第 N 步后崩溃。

    crash_at=(order_id, completed_steps)：完成该单前 completed_steps 次推进后
    模拟进程死亡（关闭连接），返回的 ``crashed=True``；由调用方重开续跑。
    """
    if db_path.exists():
        db_path.unlink()
    units = scenario.live_units
    ws = Workshop(db_path, scenario.library, tree_map,
                  bench=ScriptedBench(units), active_tree_id=INCUMBENT_ID)
    log = trace if trace is not None else []

    def rec(kind: str, payload: dict) -> None:
        entry = {"kind": kind, **payload}
        log.append(entry)

    # 1) O-101 先接单（seq=1，旧树生效中）
    r1 = ws.submit_accept(*ORDER_PLAN[0])
    rec("accept", {"receipt": r1})
    # 2) 已接的 O-101 先按旧获批树量第一帧（真实实测落盘）
    step = ws.advance_one("O-101")
    rec("advance_pre_switch", {"order_id": "O-101", "outcome": step})
    # 3) 换树与后续接单并发到达，按提交先后：换树 seq=2 生效并给回执
    sw = ws.submit_switch(selected_id, detail='{"reason":"selection_rule"}')
    rec("switch", {"receipt": sw})
    # 4) 其余订单接单（seq=3..6，均在新树生效之后）
    for order in ORDER_PLAN[1:]:
        r = ws.submit_accept(*order)
        rec("accept", {"receipt": r})

    crash_info = None
    # 崩溃点之前的“中段推进”：先把 O-102 推进一步（与崩溃注入点一致）
    mid_out = ws.advance_one("O-102", tree_map[selected_id])
    rec("advance_mid_phase", {"order_id": "O-102", "outcome": mid_out})

    if crash_at is not None:
        crash_order, crash_steps = crash_at
        assert crash_order == "O-102" and crash_steps == 1
        crash_info = {"order_id": crash_order, "completed_steps": crash_steps,
                      "state_before_resume": ws.order_state(crash_order)}
        rec("simulated_crash", crash_info)
        ws.close()
        return {"crashed": True, "crash": crash_info, "log": log, "db": str(db_path)}

    # 无崩溃孪生执行：不重启进程，直接用同一内核完成与“续跑”相同的收尾
    resumed = ws.resume_all(tree_map[selected_id])
    for order_id, outs in resumed.items():
        rec("run_order", {"order_id": order_id, "outcomes": outs})
    state = ws.full_state()
    ws.close()
    return {"crashed": False, "state": state, "log": log, "db": str(db_path)}


def run_resume(db_path: Path, scenario, tree_map, selected_id: str,
               trace: list[dict]) -> dict[str, Any]:
    """崩溃后重开工作流：不重派已接单，幂等回读回执并从下一帧/结论续跑。"""
    ws = Workshop(db_path, scenario.library, tree_map,
                  bench=ScriptedBench(scenario.live_units), active_tree_id=selected_id)
    # 模拟上层重试 O-102 的接单请求：必须返回同一回执、不产生新 seq/新单
    retry = ws.submit_accept("O-102", "RIG-1", "U-102")
    trace.append({"kind": "accept_retry_after_resume", "receipt": retry})
    resumed = ws.resume_all(tree_map[selected_id])
    for order_id, outs in resumed.items():
        trace.append({"kind": "resume_run_order", "order_id": order_id, "outcomes": outs})
    state = ws.full_state()
    ws.close()
    return {"state": state, "resumed_orders": list(resumed), "accept_retry": retry}


def run_threaded_race(db_path: Path, scenario, tree_map, selected_id: str,
                      n_orders: int = 8) -> dict[str, Any]:
    """真实线程并发：接单与换树同时竞争，验证按提交先后线性化且无重单。"""
    if db_path.exists():
        db_path.unlink()
    ws = Workshop(db_path, scenario.library, tree_map,
                  bench=ScriptedBench(scenario.live_units), active_tree_id=INCUMBENT_ID)
    # 屏障只供工作线程（n_orders 个接单 + 1 个换树）同时释放，制造真实竞争
    barrier = threading.Barrier(n_orders + 1)
    errors: list[Exception] = []
    receipts: list[dict] = []
    lock = threading.Lock()

    def accept_worker(i: int) -> None:
        try:
            barrier.wait()
            oid = f"RACE-{i:02d}"
            r = ws.submit_accept(oid, f"RIG-{i % 3 + 1}", "U-101")
            with lock:
                receipts.append(r)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def switch_worker() -> None:
        try:
            barrier.wait()
            ws.submit_switch(selected_id, detail='{"threaded_race":true}')
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=accept_worker, args=(i,)) for i in range(n_orders)]
    sw = threading.Thread(target=switch_worker)
    for t in threads:
        t.start()
    sw.start()
    for t in threads:
        t.join()
    sw.join()
    state = ws.full_state()
    ws.close()
    seqs = [e["seq"] for e in state["events"]]
    return {
        "db": str(db_path),
        "errors": [repr(e) for e in errors],
        "event_linearization": [
            {"seq": e["seq"], "kind": e["kind"], "order_id": e["order_id"],
             "tree_id": e["tree_id"], "receipt": e["receipt"]}
            for e in state["events"]
        ],
        "seq_contiguous": seqs == list(range(1, len(seqs) + 1)),
        "accept_count": len(state["orders"]),
        "switch_count": sum(1 for e in state["events"] if e["kind"] == "switch"),
        "receipts": receipts,
    }


def build_demo_runtime():
    """构造带“陌生读数注入”的演示场景与完整树名册/选择结论。

    场景由 :func:`louver_diag.scenario.build_demo_scenario` 统一构造，
    保证 data/known_faults.json、CLI 演示、HTTP 服务与测试口径一致。
    """
    scenario, selected_root, novel_value = build_demo_scenario()
    tree_map, metrics, decision = build_roster(scenario.library)
    return scenario, tree_map, metrics, decision, selected_root, novel_value


def run_demo(artifacts_dir: Path = ARTIFACTS) -> dict[str, Any]:
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    # 先按默认场景落一份数据文件
    write_data_file()

    scenario, tree_map, metrics, decision, selected_root, novel_value = build_demo_runtime()
    selected_id = decision.selected_tree_id

    metrics_payload = [m.to_dict() for m in metrics]
    selection_payload = decision.to_dict()

    # 脚本化并发 + 崩溃/续跑
    crash_trace: list[dict] = []
    crash_run = run_scripted_workflow(
        artifacts_dir / "workshop_crash.db", scenario, tree_map, selected_id,
        crash_at=("O-102", 1), trace=crash_trace)
    resume = run_resume(artifacts_dir / "workshop_crash.db", scenario, tree_map,
                        selected_id, crash_trace)

    # 无崩溃参考执行
    ref_trace: list[dict] = []
    ref_run = run_scripted_workflow(
        artifacts_dir / "workshop_reference.db", scenario, tree_map, selected_id,
        crash_at=None, trace=ref_trace)

    crash_state = resume["state"]
    ref_state = ref_run["state"]
    crash_dispatch = _order_dispatch_sequence(crash_state)
    ref_dispatch = _order_dispatch_sequence(ref_state)
    crash_orders = _final_order_table(crash_state)
    ref_orders = _final_order_table(ref_state)
    resume_check = {
        "dispatch_sequence_identical": crash_dispatch == ref_dispatch,
        "crash_dispatch_sequence": crash_dispatch,
        "reference_dispatch_sequence": ref_dispatch,
        "final_orders_identical": crash_orders == ref_orders,
        "crash_final_orders": crash_orders,
        "reference_final_orders": ref_orders,
        "accept_retry_duplicate": resume["accept_retry"]["duplicate"],
        "resumed_orders": resume["resumed_orders"],
        "no_duplicate_orders": len(crash_state["orders"]) == len(ORDER_PLAN),
        "frame_task_unique": len(crash_state["frame_tasks"]) == len(set(
            (t["order_id"], t["frame"]) for t in crash_state["frame_tasks"])),
    }

    # 真实线程并发竞赛
    race = run_threaded_race(artifacts_dir / "workshop_race.db", scenario, tree_map, selected_id)

    report = {
        "rounding": "half_up_to_nearest_degree",
        "frame_count": FRAME_COUNT,
        "library_size": len(scenario.library),
        "frequency_total": sum(s.freq for s in scenario.library),
        "selected_novel_root_frame": selected_root,
        "selected_novel_value": novel_value,
        "tree_metrics": metrics_payload,
        "selection": selection_payload,
        "scripted_concurrency_trace": crash_trace,
        "crash_resume_check": resume_check,
        "threaded_race": race,
        "live_order_results": crash_orders,
    }
    (artifacts_dir / "tree_metrics.json").write_text(
        json.dumps(metrics_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (artifacts_dir / "selection.json").write_text(
        json.dumps(selection_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (artifacts_dir / "concurrency_trace.json").write_text(
        json.dumps(crash_trace, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (artifacts_dir / "resume_check.json").write_text(
        json.dumps(resume_check, ensure_ascii=False, indent=2), encoding="utf-8")
    (artifacts_dir / "threaded_race.json").write_text(
        json.dumps(race, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (artifacts_dir / "demo_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return report


def format_summary(report: dict[str, Any]) -> str:
    lines = []
    lines.append("=" * 78)
    lines.append("百叶扇故障判别树 · 选树与并发续跑演示")
    lines.append("=" * 78)
    lines.append(f"样本库 {report['library_size']} 条已知样本，频数合计 {report['frequency_total']}；"
                 f"行程 {report['frame_count']} 帧，角度四舍五入到整度")
    lines.append("")
    lines.append(f"{'树':<16}{'策略':<22}{'平均次数(频数加权)':>18}{'最慢台次数':>12}{'最慢台':>10}")
    for m in report["tree_metrics"]:
        lines.append(f"{m['tree_id']:<16}{m['strategy']:<22}{m['avg_measurements_by_frequency']:>18.4f}"
                     f"{m['worst_measurements']:>12d}{str(m['slowest_rig']):>10}")
    sel = report["selection"]
    lines.append("")
    lines.append(f"现行获批树: {sel['incumbent_tree_id']}")
    for c in sel["comparisons"]:
        lines.append(f"  候选 {c['tree_id']:<14} eligible={c['eligible']!s:<5} {c['eligibility_reason']}")
    lines.append(f"=> 选定启用: {sel['selected_tree_id']}（switched={sel['switched']}）")
    lines.append(f"   规则: {sel['rule']}")
    lines.append(f"   Pareto 前沿: {', '.join(sel['pareto_frontier'])}")
    lines.append("")
    check = report["crash_resume_check"]
    lines.append("中断续跑核对:")
    lines.append(f"  派发序列与无崩溃参考完全一致: {check['dispatch_sequence_identical']}")
    lines.append(f"  最终结论完全一致: {check['final_orders_identical']}")
    lines.append(f"  续跑未重派已接单(订单数={len(check['crash_final_orders'])}): {check['no_duplicate_orders']}")
    lines.append(f"  O-102 重试接单返回同一回执(duplicate): {check['accept_retry_duplicate']}")
    lines.append(f"  帧任务 (order,frame) 唯一: {check['frame_task_unique']}")
    lines.append("")
    lines.append("当班订单最终结论:")
    for oid, o in report["live_order_results"].items():
        lines.append(f"  {oid} {o['rig']} {o['unit']} -> {o['state']:<9} "
                     f"{o['fault'] or o['reason']:<28} 实测 {o['steps']} 帧 "
                     f"(受理seq={o['accepted_seq']}, 受理时树={o['tree_at_accept']})")
    race = report["threaded_race"]
    lines.append("")
    lines.append(f"线程并发竞赛: 事件 seq 连续={race['seq_contiguous']}, "
                 f"接单={race['accept_count']}, 换树={race['switch_count']}, 错误={race['errors']}")
    lines.append("  线性化顺序: " + " ".join(
        f"#{e['seq']}:{e['kind']}{('/'+e['tree_id']) if e['tree_id'] else ('/'+e['order_id'])}"
        for e in race["event_linearization"]))
    lines.append("=" * 78)
    return "\n".join(lines)
