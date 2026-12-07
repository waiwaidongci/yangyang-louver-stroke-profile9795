import threading

import pytest

from louver_diag.runner import (
    ORDER_PLAN,
    build_demo_runtime,
    run_resume,
    run_scripted_workflow,
    run_threaded_race,
)
from louver_diag.workshop import ScriptedBench, Workshop


@pytest.fixture(scope="module")
def scenario_and_trees():
    sc, tree_map, _metrics, decision, _root, _value = build_demo_runtime()
    return sc, tree_map, decision.selected_tree_id


def test_scripted_crash_resume_matches_uninterrupted(tmp_path, scenario_and_trees):
    sc, tree_map, selected = scenario_and_trees
    crash_trace = []
    crashed = run_scripted_workflow(
        tmp_path / "crash.db", sc, tree_map, selected,
        crash_at=("O-102", 1), trace=crash_trace)
    assert crashed["crashed"] is True
    resume = run_resume(tmp_path / "crash.db", sc, tree_map, selected, crash_trace)

    ref_trace = []
    ref = run_scripted_workflow(
        tmp_path / "ref.db", sc, tree_map, selected,
        crash_at=None, trace=ref_trace)

    crash_state = resume["state"]
    ref_state = ref["state"]

    def dispatch(state):
        return [(t["order_id"], t["frame"]) for t in state["frame_tasks"]]

    assert dispatch(crash_state) == dispatch(ref_state)
    crash_orders = {o["order_id"]: o for o in crash_state["orders"]}
    ref_orders = {o["order_id"]: o for o in ref_state["orders"]}
    assert set(crash_orders) == {oid for oid, _, _ in ORDER_PLAN}
    for oid in crash_orders:
        assert crash_orders[oid]["state"] == ref_orders[oid]["state"]
        assert crash_orders[oid]["verdict"] == ref_orders[oid]["verdict"]
        assert crash_orders[oid]["fault"] == ref_orders[oid]["fault"]
        assert crash_orders[oid]["steps"] == ref_orders[oid]["steps"]

    # 续跑没有重新受理：订单数不变，重试接单返回同一 seq 且 duplicate
    assert resume["accept_retry"]["duplicate"] is True
    assert resume["accept_retry"]["seq"] == crash_orders["O-102"]["accepted_seq"]
    assert len(crash_state["events"]) == len(ref_state["events"]) == 6

    # 帧任务 (order, frame) 唯一
    pairs = [(t["order_id"], t["frame"]) for t in crash_state["frame_tasks"]]
    assert len(pairs) == len(set(pairs))

    # 关键结局：O-103 为陌生读数 -> 拆检无匹配；O-104 同形对 -> 分不开拆检
    assert crash_orders["O-103"]["reason"] == "no_matching_sample"
    assert crash_orders["O-104"]["reason"] == "remaining_frames_inseparable"
    assert crash_orders["O-101"]["fault"] == "F2"  # 旧树首帧 + 新树全部实测


def test_accept_is_idempotent_and_seq_linearizes(tmp_path, scenario_and_trees):
    sc, tree_map, selected = scenario_and_trees
    ws = Workshop(tmp_path / "ws.db", sc.library, tree_map,
                  bench=ScriptedBench(sc.live_units), active_tree_id="T-APPROVED")
    r1 = ws.submit_accept("O-X", "RIG-1", "U-101")
    r2 = ws.submit_accept("O-X", "RIG-1", "U-101")
    assert r1["seq"] == 1 and r2["duplicate"] is True and r2["seq"] == 1
    sw = ws.submit_switch(selected)
    assert sw["seq"] == 2 and ws.active_tree_id == selected
    r3 = ws.submit_accept("O-Y", "RIG-2", "U-102")
    assert r3["seq"] == 3 and r3["tree_at_accept"] == selected
    assert [e["seq"] for e in ws.event_log()] == [1, 2, 3]
    ws.close()


def test_resume_reads_back_conclusion_without_dispatch(tmp_path, scenario_and_trees):
    sc, tree_map, selected = scenario_and_trees
    db = tmp_path / "readback.db"
    ws = Workshop(db, sc.library, tree_map,
                  bench=ScriptedBench(sc.live_units), active_tree_id=selected)
    ws.submit_accept("O-DONE", "RIG-2", "U-105")
    outcomes = ws.run_to_conclusion("O-DONE", tree_map[selected])
    final = outcomes[-1]
    assert final["status"] == "concluded" and final["fault"] == "F5"
    ws.close()

    # 模拟进程重启：新内核打开同一库，推进已终态单应直接回读结论
    ws2 = Workshop(db, sc.library, tree_map,
                   bench=ScriptedBench(sc.live_units), active_tree_id=selected)
    again = ws2.advance_one("O-DONE", tree_map[selected])
    assert again["read_back"] is True and again["fault"] == "F5"
    assert ws2.pending_orders() == []
    ws2.close()


def test_dangling_dispatch_frame_is_reread_not_duplicated(tmp_path, scenario_and_trees):
    sc, tree_map, selected = scenario_and_trees
    db = tmp_path / "dangle.db"
    ws = Workshop(db, sc.library, tree_map,
                  bench=ScriptedBench(sc.live_units), active_tree_id=selected)
    ws.submit_accept("O-D", "RIG-1", "U-102")
    # 手工制造“帧任务已派发但回读前崩溃”的悬挂行
    with ws._lock:
        ws._conn.execute(
            "INSERT INTO frame_tasks(order_id,frame,status,angle,created_at) "
            "VALUES('O-D',10,'dispatched',NULL,'2026-12-07T00:00:00+00:00')")
        ws._conn.commit()
    out = ws.advance_one("O-D", tree_map[selected])
    assert out["status"] == "measured" and out["new_dispatch"] is False
    tasks = ws.frame_tasks("O-D")
    assert len(tasks) == 1 and tasks[0]["angle"] is not None
    ws.close()


def test_threaded_race_linearizes_without_errors(tmp_path, scenario_and_trees):
    sc, tree_map, selected = scenario_and_trees
    race = run_threaded_race(tmp_path / "race.db", sc, tree_map, selected, n_orders=10)
    assert race["errors"] == []
    assert race["seq_contiguous"] is True
    assert race["accept_count"] == 10
    assert race["switch_count"] == 1
    seqs = [(e["seq"], e["kind"]) for e in race["event_linearization"]]
    assert [s for s, _ in seqs] == list(range(1, 12))
    assert sum(1 for _, k in seqs if k == "switch") == 1
