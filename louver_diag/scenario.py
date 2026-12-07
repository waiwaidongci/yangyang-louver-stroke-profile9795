"""确定性演示场景：白檐展厅百叶扇维修班的已知故障样本库与当班订单。

数据口径与 README 中 P15 批次一致：每次开合 12 帧等长行程、角度 0..90、
分属三个台架；台架回读时角度四舍五入到整度。

样本库故意包含一组“整度口径下完全同形、却分属两种故障”的样本
（F6 复位弹簧疲劳 / F7 曲柄配重松动），用来落实“余帧分不开就拆检”。
所有频数为历史样本计数，用于加权平均测量次数。
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from .model import FRAME_COUNT, FaultSample, LiveUnit

DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "known_faults.json"

# 五种可由整度帧形区分的故障 + 一对同形异故障。
FAULT_CATALOG: dict[str, dict[str, str]] = {
    "F1": {"name": "曲柄销磨损", "symptom": "后段行程整体滞后、终点角度偏低"},
    "F2": {"name": "连杆卡滞", "symptom": "中段第 5-7 帧出现平台与爬升停顿"},
    "F3": {"name": "叶片回摆", "symptom": "第 7-9 帧角度反向回落"},
    "F4": {"name": "轴套松动", "symptom": "前段第 1-4 帧系统性偏大"},
    "F5": {"name": "限位偏移", "symptom": "末段第 10-11 帧超程"},
    "F6": {"name": "复位弹簧疲劳", "symptom": "整度曲线看似正常（亚度抖动丢失）"},
    "F7": {"name": "曲柄配重松动", "symptom": "整度曲线与 F6 完全同形，需拆检确认"},
}

# 每条：id, fault, rig, freq, 12 个整度帧角。
# 帧号 0..11 对应一次完整开合的固定节拍。
# 设计上让不同故障在若干帧上共享整度读数（单帧只能缩到故障组），
# 同一故障的多个样本在“锚点帧”上保持一致、只在非锚点帧有小幅差异，
# 这样平均/最坏测量次数对树的帧序选择敏感。
SAMPLE_ROWS: list[tuple[str, str, str, int, tuple[int, ...]]] = [
    # F1 曲柄销磨损：后段（8-11 帧）整体滞后，锚点 (f8..f11)=(56,59,61,62)
    ("S-F1-a", "F1", "RIG-1", 8, (2, 3, 6, 12, 20, 31, 43, 53, 56, 59, 61, 62)),
    ("S-F1-b", "F1", "RIG-2", 5, (2, 4, 6, 11, 20, 30, 43, 53, 56, 59, 61, 62)),
    ("S-F1-c", "F1", "RIG-3", 3, (3, 3, 7, 12, 21, 31, 44, 54, 56, 59, 61, 62)),
    # F2 连杆卡滞：第 4-7 帧平台/停顿，锚点 (f4..f7)=(21,22,22,23)
    ("S-F2-a", "F2", "RIG-2", 12, (2, 3, 6, 12, 21, 22, 22, 23, 52, 61, 68, 70)),
    ("S-F2-b", "F2", "RIG-1", 7, (2, 3, 6, 12, 21, 22, 22, 23, 53, 62, 68, 69)),
    ("S-F2-c", "F2", "RIG-3", 4, (3, 4, 7, 13, 21, 22, 22, 23, 51, 60, 67, 68)),
    # F3 叶片回摆：7-10 帧反向回落，锚点 (f7..f10)=(47,44,40,55)
    ("S-F3-a", "F3", "RIG-3", 6, (2, 3, 6, 12, 20, 31, 43, 47, 44, 40, 55, 68)),
    ("S-F3-b", "F3", "RIG-1", 4, (2, 3, 6, 11, 20, 30, 42, 47, 44, 40, 55, 67)),
    # F4 轴套松动：前段 1-3 帧系统性偏大，锚点 (f1,f2,f3)=(5,9,15)
    ("S-F4-a", "F4", "RIG-1", 9, (3, 5, 9, 15, 22, 32, 44, 54, 62, 67, 69, 71)),
    ("S-F4-b", "F4", "RIG-2", 6, (4, 5, 9, 15, 23, 33, 45, 55, 63, 68, 70, 72)),
    ("S-F4-c", "F4", "RIG-3", 3, (3, 5, 9, 15, 21, 32, 43, 53, 61, 66, 69, 70)),
    # F5 限位偏移：末段超程，锚点 (f10,f11)=(74,82)
    ("S-F5-a", "F5", "RIG-2", 7, (2, 3, 6, 12, 20, 31, 43, 53, 61, 66, 74, 82)),
    ("S-F5-b", "F5", "RIG-1", 4, (2, 3, 6, 12, 20, 31, 43, 53, 61, 66, 74, 82)),
    # F6/F7 整度同形异故障（名义曲线），任何帧都无法在整度口径下分开
    ("S-F6-nominal", "F6", "RIG-3", 5, (2, 3, 6, 12, 20, 31, 43, 53, 61, 66, 69, 70)),
    ("S-F7-counter", "F7", "RIG-1", 2, (2, 3, 6, 12, 20, 31, 43, 53, 61, 66, 69, 70)),
]

# 突击树（粗放全链）的帧序：把对高频故障最有判别力的帧排在前面，
# 但对整度同形的 F6/F7 分支仍按链把 12 帧全部走完——
# 于是平均次数大降、最慢那台却要量满 12 次，构成规则要否决的权衡树。
RUSH_PRIORITY = (10, 6, 7, 1, 2, 3, 4, 5, 8, 9, 0, 11)

# 当班实测订单（原始读数为带亚度扰动的浮点；台架回读时四舍五入）。
# U-103 的“陌生值”帧在 build_live_units 中按所选新树根帧补成库中不存在的读数。
LIVE_UNIT_ROWS: list[dict] = [
    {"unit": "U-101", "rig": "RIG-2", "base": "S-F2-a", "jitter": 0.22,
     "reference_fault": "F2", "note": "高频率连杆卡滞单，换树前已按旧树量过首帧"},
    {"unit": "U-102", "rig": "RIG-1", "base": "S-F4-a", "jitter": 0.18,
     "reference_fault": "F4", "note": "轴套松动单，中断续跑演示单"},
    {"unit": "U-104", "rig": "RIG-3", "base": "S-F6-nominal", "jitter": 0.12,
     "reference_fault": "F6", "note": "F6/F7 同形单，预期余帧分不开转拆检"},
    {"unit": "U-105", "rig": "RIG-2", "base": "S-F5-a", "jitter": 0.2,
     "reference_fault": "F5", "note": "限位偏移单"},
]

NOVEL_UNIT = {
    "unit": "U-103", "rig": "RIG-3",
    # 除根帧外接近名义行程；根帧被改写为样本库中从未出现的整度角（执行时注入）。
    "frames": [2.1, 3.0, 6.2, 12.1, 20.0, 31.2, 43.0, 53.1, 61.0, 66.2, 69.0, 70.1],
    "novel_frame": "root",
    "reference_fault": None,
    "note": "库中没有的新故障/异常读数，预期无匹配转拆检",
}


@dataclass
class Scenario:
    library: list[FaultSample]
    live_units: dict[str, LiveUnit]
    fault_catalog: dict[str, dict[str, str]]
    novel_unit_spec: dict

    def sample_by_id(self, sample_id: str) -> FaultSample:
        for s in self.library:
            if s.id == sample_id:
                return s
        raise KeyError(sample_id)


def _noisy_raw(frames: tuple[int, ...], jitter: float, seed: int) -> tuple[float, ...]:
    """用确定性伪随机在整度值附近加亚度扰动，保证四舍五入后回到原整度帧。"""
    # 线性同余，避免依赖 numpy 也能复现；seed 由调用方给固定整数，
    # 不使用受 PYTHONHASHSEED 影响的内建 hash。
    state = seed & 0xFFFFFFFF
    out = []
    for i, value in enumerate(frames):
        state = (1103515245 * state + 12345 + i * 1013) & 0xFFFFFFFF
        u = (state / 0xFFFFFFFF) * 2 - 1  # -1..1
        out.append(round(value + u * jitter, 4))
    return tuple(out)


def build_library() -> list[FaultSample]:
    library = []
    for sid, fault, rig, freq, frames in SAMPLE_ROWS:
        meta = FAULT_CATALOG[fault]
        library.append(FaultSample(
            id=sid, fault=fault, fault_name=meta["name"], rig=rig,
            freq=freq, frames=tuple(frames),
        ))
    return library


def build_live_units(library: list[FaultSample], novel_root_frame: int | None = None,
                     novel_value: int | None = None) -> dict[str, LiveUnit]:
    by_id = {s.id: s for s in library}
    units: dict[str, LiveUnit] = {}
    for row in LIVE_UNIT_ROWS:
        base = by_id[row["base"]]
        stable_seed = sum(ord(ch) * (i + 1) for i, ch in enumerate(row["unit"])) * 7919
        raw = _noisy_raw(base.frames, row["jitter"], seed=stable_seed)
        units[row["unit"]] = LiveUnit(
            order_unit=row["unit"], rig=row["rig"], raw_angles=raw,
            reference_fault=row["reference_fault"], note=row["note"],
        )
    novel_frames = list(NOVEL_UNIT["frames"])
    if novel_root_frame is not None and novel_value is not None:
        novel_frames[novel_root_frame] = float(novel_value)
    units[NOVEL_UNIT["unit"]] = LiveUnit(
        order_unit=NOVEL_UNIT["unit"], rig=NOVEL_UNIT["rig"],
        raw_angles=tuple(novel_frames), reference_fault=None, note=NOVEL_UNIT["note"],
    )
    return units


def choose_novel_root(library: list[FaultSample], root_frame: int) -> int:
    """挑一个该帧上样本库从未出现的整度角（0..90），作为陌生读数。"""
    used = {s.frames[root_frame] for s in library}
    for value in range(0, 91):
        if value not in used:
            return value
    raise RuntimeError("no unused angle available")


def build_scenario(novel_root_frame: int | None = None,
                   novel_value: int | None = None) -> Scenario:
    library = build_library()
    if novel_root_frame is not None and novel_value is None:
        novel_value = choose_novel_root(library, novel_root_frame)
    units = build_live_units(library, novel_root_frame, novel_value)
    return Scenario(library=library, live_units=units,
                    fault_catalog=FAULT_CATALOG, novel_unit_spec=NOVEL_UNIT)


def build_demo_scenario() -> tuple["Scenario", int, int]:
    """构造与端到端演示完全一致的场景：按频数最优树的根帧注入陌生读数。

    返回 (场景, 注入帧号, 注入的整度角)。样本库不受注入影响，因此
    选树指标与注入前完全一致。
    """
    from .trees import build_tree

    library = build_library()
    probe = build_tree("T-LEARN-AVG", "probe", library, strategy="optimal_avg")
    root_frame = probe.root.frame  # type: ignore[union-attr]
    novel_value = choose_novel_root(library, root_frame)
    scenario = build_scenario(novel_root_frame=root_frame, novel_value=novel_value)
    return scenario, root_frame, novel_value


def write_data_file(path: Path = DATA_PATH) -> Path:
    scenario, _root, _value = build_demo_scenario()
    payload = {
        "frame_count": FRAME_COUNT,
        "rounding": "half_up_to_nearest_degree",
        "fault_catalog": scenario.fault_catalog,
        "known_samples": [
            {"id": s.id, "fault": s.fault, "fault_name": s.fault_name, "rig": s.rig,
             "frequency": s.freq, "frames_deg": list(s.frames)}
            for s in scenario.library
        ],
        "live_units": [
            {"unit": u.order_unit, "rig": u.rig, "raw_angles": list(u.raw_angles),
             "reference_fault": u.reference_fault, "note": u.note}
            for u in scenario.live_units.values()
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


if __name__ == "__main__":
    print(write_data_file())
