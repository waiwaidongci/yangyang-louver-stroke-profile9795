from fastapi.testclient import TestClient

from louver_diag.api import create_app


def test_api_full_protocol(tmp_path):
    app = create_app(tmp_path / "api.db")
    client = TestClient(app)

    health = client.get("/healthz")
    assert health.status_code == 200 and health.json()["status"] == "healthy"

    trees = client.get("/api/trees").json()
    assert trees["selection"]["selected_tree_id"] == "T-LEARN-AVG"
    assert {t["tree_id"] for t in trees["trees"]} == {
        "T-APPROVED", "T-RUSH", "T-LEARN-AVG", "T-LEARN-WORST"}

    # 并发控制入口：先接 O-API-1（旧树生效），再换树
    ack = client.post("/api/control/accept",
                     json={"order_id": "O-API-1", "rig": "RIG-2", "unit_key": "U-101"})
    assert ack.status_code == 200 and ack.json()["seq"] == 1
    sw = client.post("/api/control/switch", json={"tree_id": "T-LEARN-AVG"})
    assert sw.status_code == 200 and sw.json()["seq"] == 2

    # 幂等重试接单
    ack2 = client.post("/api/control/accept",
                      json={"order_id": "O-API-1", "rig": "RIG-2", "unit_key": "U-101"})
    assert ack2.json()["duplicate"] is True

    # 逐帧推进直到结论
    final = client.post("/api/orders/O-API-1/run").json()["outcomes"][-1]
    assert final["status"] == "concluded" and final["fault"] == "F2"

    detail = client.get("/api/orders/O-API-1").json()
    assert detail["order"]["state"] == "concluded"
    assert detail["readings"]

    # 续跑接口对剩余单生效且不报错
    client.post("/api/control/accept",
                json={"order_id": "O-API-2", "rig": "RIG-3", "unit_key": "U-104"})
    resumed = client.post("/api/resume").json()["resumed"]
    assert "O-API-2" in resumed
    o2 = client.get("/api/orders/O-API-2").json()["order"]
    assert o2["state"] == "teardown" and o2["reason"] == "remaining_frames_inseparable"

    # 未知树 404
    assert client.post("/api/control/switch", json={"tree_id": "NOPE"}).status_code == 404
    # 未知单 404
    assert client.post("/api/orders/GHOST/advance").status_code == 404
