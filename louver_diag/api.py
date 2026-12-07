"""可选的 HTTP 工作台：把接单/换树/逐帧回读/续跑暴露为 JSON 接口。

与命令行演示共用同一个 ``Workshop`` 持久化内核；测试用 FastAPI TestClient。
启动：``python -m louver_diag.cli serve --port 18341``
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .runner import INCUMBENT_ID, build_demo_runtime
from .workshop import ScriptedBench, Workshop

DEFAULT_API_DB = Path(__file__).resolve().parent.parent / "artifacts" / "workshop_api.db"


class AcceptIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=48)
    rig: str = Field(min_length=1, max_length=32)
    unit_key: str = Field(min_length=1, max_length=48)


class SwitchIn(BaseModel):
    tree_id: str = Field(min_length=1, max_length=64)
    detail: str = ""


class Runtime:
    def __init__(self, db_path: str | Path):
        (self.scenario, self.tree_map, self.metrics, self.decision,
         _root, _novel_value) = build_demo_runtime()
        self.selected_id = self.decision.selected_tree_id
        self.ws = Workshop(
            db_path, self.scenario.library, self.tree_map,
            bench=ScriptedBench(self.scenario.live_units),
            active_tree_id=INCUMBENT_ID,
        )


def create_app(db_path: str | Path = DEFAULT_API_DB) -> FastAPI:
    app = FastAPI(title="百叶扇故障判别树工作台", version="1.0.0")
    runtime = Runtime(db_path)
    app.state.runtime = runtime

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "healthy", "active_tree": runtime.ws.active_tree_id}

    @app.get("/api/trees")
    def trees() -> dict:
        return {
            "trees": [m.to_dict() for m in runtime.metrics],
            "selection": runtime.decision.to_dict(),
            "selected_tree_id": runtime.selected_id,
        }

    @app.get("/api/scenario")
    def scenario() -> dict:
        return {
            "fault_catalog": runtime.scenario.fault_catalog,
            "live_units": [
                {"unit": u.order_unit, "rig": u.rig,
                "raw_angles": list(u.raw_angles), "reference_fault": u.reference_fault,
                "note": u.note}
                for u in runtime.scenario.live_units.values()
            ],
        }

    @app.post("/api/control/accept")
    def accept(body: AcceptIn) -> dict:
        try:
            return runtime.ws.submit_accept(body.order_id, body.rig, body.unit_key)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/control/switch")
    def switch(body: SwitchIn) -> dict:
        if body.tree_id not in runtime.tree_map:
            raise HTTPException(status_code=404, detail=f"unknown tree {body.tree_id}")
        return runtime.ws.submit_switch(body.tree_id, body.detail)

    @app.post("/api/orders/{order_id}/advance")
    def advance(order_id: str) -> dict:
        try:
            return runtime.ws.advance_one(order_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/orders/{order_id}/run")
    def run_order(order_id: str) -> dict:
        try:
            return {"outcomes": runtime.ws.run_to_conclusion(order_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/orders/{order_id}")
    def get_order(order_id: str) -> dict:
        order = runtime.ws.order_state(order_id)
        if order is None:
            raise HTTPException(status_code=404, detail="unknown order")
        return {"order": order, "readings": runtime.ws.readings(order_id),
                "frame_tasks": runtime.ws.frame_tasks(order_id)}

    @app.get("/api/state")
    def state() -> dict:
        return runtime.ws.full_state()

    @app.post("/api/resume")
    def resume() -> dict:
        return {"resumed": runtime.ws.resume_all()}

    return app
