"""换树/接单并发与中断续跑的持久化台架工作流。

语义落实（对应任务交接说明）：

* ``submit_accept`` 与 ``submit_switch`` 在同一把提交锁内分配全局连续
  序列号 ``seq``，并发请求按“提交生效先后”线性化；回执携带 seq。
* 换树在其 seq 生效后改变当前树；换树之前已接的单不作废，其已实测帧
  全部保留，后续排查直接用新树对“全部实测”重新规划（``plan_action``
  是纯函数，天然支持把旧树时代的读数喂给新树）。
* 每个“一单量一帧”的帧任务按 ``(order_id, frame)`` 唯一持久化；
  续跑时已接单不会重新受理（accept 幂等），已派发帧回读结果、
  未完成帧补读、已出结论直接回读结论。
* 状态全部落在 SQLite，进程中断后用同一 db 文件重建 ``Workshop``
  调用 ``resume_all`` 即可从下一帧或结论继续。
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Protocol

from .model import FaultSample, LiveUnit
from .rounding import round_angle
from .trees import DecisionTree, plan_action


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Bench(Protocol):
    def measure(self, order_id: str, unit_key: str, frame: int) -> int: ...


class ScriptedBench:
    """按确定性 LiveUnit 原始曲线回读整度角度的台架模拟器。"""

    def __init__(self, units: dict[str, LiveUnit]):
        self.units = units
        self.calls: list[tuple[str, str, int]] = []

    def measure(self, order_id: str, unit_key: str, frame: int) -> int:
        if unit_key not in self.units:
            raise KeyError(f"unknown unit {unit_key}")
        self.calls.append((order_id, unit_key, frame))
        return round_angle(self.units[unit_key].raw_angles[frame])


class SimulatedCrash(RuntimeError):
    """测试/演示用：模拟进程在某一步之后被杀死（状态已落盘）。"""


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('accept','switch')),
    order_id TEXT,
    tree_id TEXT,
    receipt TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    rig TEXT NOT NULL,
    unit_key TEXT NOT NULL,
    accepted_seq INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('accepted','measuring','concluded','teardown')),
    tree_at_accept TEXT,
    verdict TEXT,
    reason TEXT,
    fault TEXT,
    steps INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS frame_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    frame INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('dispatched','read')),
    angle INTEGER,
    created_at TEXT NOT NULL,
    read_at TEXT,
    UNIQUE(order_id, frame)
);
"""


class Workshop:
    def __init__(self, db_path: str | Path, library: list[FaultSample],
                 trees: dict[str, DecisionTree], bench: Optional[Bench] = None,
                 active_tree_id: Optional[str] = None):
        self.db_path = str(db_path)
        self.library = list(library)
        self.trees = dict(trees)
        self.bench = bench
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA)
        self._conn.commit()
        if active_tree_id is not None and self.get_meta("active_tree") is None:
            if active_tree_id not in self.trees:
                raise KeyError(active_tree_id)
            self.set_meta("active_tree", active_tree_id)
        if self.get_meta("active_tree") is None:
            raise ValueError("active tree must be initialized (pass active_tree_id or seed meta)")

    # ---------- 基础存储 ----------
    def close(self) -> None:
        with self._lock:
            self._conn.commit()
            self._conn.close()

    def get_meta(self, key: str) -> Optional[str]:
        row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self._conn.commit()

    @property
    def active_tree_id(self) -> str:
        return self.get_meta("active_tree")  # type: ignore[return-value]

    def active_tree(self) -> DecisionTree:
        return self.trees[self.active_tree_id]

    def event_log(self) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
        return [dict(r) for r in rows]

    # ---------- 并发控制入口 ----------
    def submit_accept(self, order_id: str, rig: str, unit_key: str) -> dict:
        """接单（幂等）。并发调用按提交顺序分配 seq 并返回接单回执。"""
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
            if existing is not None:
                return {
                    "receipt": f"ACK-{order_id}", "order_id": order_id,
                    "seq": existing["accepted_seq"], "tree_at_accept": existing["tree_at_accept"],
                    "duplicate": True, "state": existing["state"],
                }
            seq = self._conn.execute("SELECT COALESCE(MAX(seq),0)+1 AS s FROM events").fetchone()["s"]
            ts = _now()
            receipt = f"ACK-{order_id}@{seq}"
            self._conn.execute(
                "INSERT INTO events(seq,kind,order_id,tree_id,receipt,detail,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (seq, "accept", order_id, self.active_tree_id, receipt,
                 f'{{"rig":"{rig}","unit":"{unit_key}"}}', ts),
            )
            self._conn.execute(
                "INSERT INTO orders(order_id,rig,unit_key,accepted_seq,state,tree_at_accept,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (order_id, rig, unit_key, seq, "accepted", self.active_tree_id, ts, ts),
            )
            self._conn.commit()
            return {"receipt": receipt, "order_id": order_id, "seq": seq,
                    "tree_at_accept": self.active_tree_id, "duplicate": False, "state": "accepted"}

    def submit_switch(self, tree_id: str, detail: str = "") -> dict:
        """换树：按提交顺序分配 seq，生效后当前树切换为 tree_id，返回换树回执。"""
        if tree_id not in self.trees:
            raise KeyError(f"unknown tree {tree_id}")
        with self._lock:
            seq = self._conn.execute("SELECT COALESCE(MAX(seq),0)+1 AS s FROM events").fetchone()["s"]
            ts = _now()
            receipt = f"SW-{tree_id}@{seq}"
            self._conn.execute(
                "INSERT INTO events(seq,kind,order_id,tree_id,receipt,detail,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (seq, "switch", None, tree_id, receipt, detail, ts),
            )
            self.set_meta("active_tree", tree_id)
            return {"receipt": receipt, "seq": seq, "tree_id": tree_id,
                    "effective": True, "at": ts}

    # ---------- 帧读取与排查推进 ----------
    def readings(self, order_id: str) -> dict[int, int]:
        rows = self._conn.execute(
            "SELECT frame,angle FROM frame_tasks WHERE order_id=? AND angle IS NOT NULL ORDER BY frame",
            (order_id,)).fetchall()
        return {r["frame"]: int(r["angle"]) for r in rows}

    def order_state(self, order_id: str) -> Optional[dict]:
        row = self._conn.execute("SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
        return dict(row) if row else None

    def frame_tasks(self, order_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM frame_tasks WHERE order_id=? ORDER BY frame", (order_id,)).fetchall()
        return [dict(r) for r in rows]

    def advance_one(self, order_id: str, tree: Optional[DecisionTree] = None) -> dict:
        """推进一步：要么量下一帧（持久化帧任务并回读），要么落定结论。

        已终态的单直接回读结论（中断续跑时走这条）。
        """
        with self._lock:
            order = self.order_state(order_id)
            if order is None:
                raise KeyError(f"unknown order {order_id}")
            if order["state"] in ("concluded", "teardown"):
                return {"status": order["state"], "order_id": order_id,
                        "verdict": order["state"], "reason": order["reason"],
                        "fault": order["fault"], "steps": order["steps"],
                        "read_back": True}
            tree = tree or self.active_tree()
            readings = self.readings(order_id)
            plan = plan_action(tree, self.library, readings)
            ts = _now()
            if plan["action"] in ("diagnosed", "teardown"):
                state = "concluded" if plan["action"] == "diagnosed" else "teardown"
                self._conn.execute(
                    "UPDATE orders SET state=?, verdict=?, reason=?, fault=?, steps=?, updated_at=? "
                    "WHERE order_id=?",
                    (state, plan["action"], plan["reason"], plan["fault"], len(readings), ts, order_id),
                )
                self._conn.commit()
                return {"status": state, "order_id": order_id, "verdict": plan["action"],
                        "reason": plan["reason"], "fault": plan["fault"],
                        "steps": len(readings), "readings": readings,
                        "survivors": plan["survivors"], "labels": plan["labels"]}
            frame = int(plan["frame"])
            task = self._conn.execute(
                "SELECT * FROM frame_tasks WHERE order_id=? AND frame=?",
                (order_id, frame)).fetchone()
            if task is not None and task["angle"] is not None:
                angle = int(task["angle"])  # 回读已完成帧，不重复派单
                dispatched = False
            else:
                if task is None:
                    self._conn.execute(
                        "INSERT INTO frame_tasks(order_id,frame,status,angle,created_at) "
                        "VALUES(?,?, 'dispatched', NULL, ?)",
                        (order_id, frame, ts))
                    self._conn.commit()
                # 台架测量（确定性模拟器或真实客户端）；同一帧幂等补读。
                if self.bench is None:
                    raise RuntimeError("no bench configured to measure frame")
                angle = int(self.bench.measure(order_id, order["unit_key"], frame))
                self._conn.execute(
                    "UPDATE frame_tasks SET status='read', angle=?, read_at=? "
                    "WHERE order_id=? AND frame=?",
                    (angle, _now(), order_id, frame))
                self._conn.execute(
                    "UPDATE orders SET state='measuring', updated_at=? WHERE order_id=?",
                    (_now(), order_id))
                self._conn.commit()
                dispatched = task is None
            return {"status": "measured", "order_id": order_id, "frame": frame,
                    "angle_deg": angle, "steps": len(self.readings(order_id)),
                    "new_dispatch": dispatched, "read_back": not dispatched,
                    "survivors": plan["survivors"], "labels": plan["labels"],
                    "tree_id": tree.tree_id}

    def run_to_conclusion(self, order_id: str, tree: Optional[DecisionTree] = None,
                          max_steps: int = 64) -> list[dict]:
        outcomes = []
        for _ in range(max_steps):
            out = self.advance_one(order_id, tree)
            outcomes.append(out)
            if out["status"] in ("concluded", "teardown"):
                return outcomes
        raise RuntimeError(f"order {order_id} did not finish within {max_steps} steps")

    def pending_orders(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT order_id FROM orders WHERE state IN ('accepted','measuring') ORDER BY accepted_seq, rowid"
        ).fetchall()
        return [r["order_id"] for r in rows]

    def resume_all(self, tree: Optional[DecisionTree] = None) -> dict:
        """中断后续跑：不重新受理任何已接单，只把未终态单推进到下一帧/结论。"""
        resumed = {}
        for order_id in self.pending_orders():
            resumed[order_id] = self.run_to_conclusion(order_id, tree)
        return resumed

    def full_state(self) -> dict:
        return {
            "active_tree": self.active_tree_id,
            "events": self.event_log(),
            "orders": [dict(r) for r in self._conn.execute(
                "SELECT * FROM orders ORDER BY accepted_seq").fetchall()],
            "frame_tasks": [dict(r) for r in self._conn.execute(
                "SELECT * FROM frame_tasks ORDER BY id").fetchall()],
        }
