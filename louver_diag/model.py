"""百叶扇故障判别工作流的核心数据模型。

领域口径（来自任务交接说明）：

* 每次开合是一段获批的等长行程，固定 ``FRAME_COUNT`` 个帧号；
* 台架一单只量一帧，角度按四舍五入到整度记录；
* 已知故障样本库中每条样本带一个样本频数 ``freq``；
* 逐帧匹配已知样本：存活样本只剩一种故障即定案；
  无匹配、或树走完后剩余帧仍分不开，一律转拆检。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .rounding import round_frames

FRAME_COUNT = 12
ANGLE_MIN = 0
ANGLE_MAX = 90

# 结论口径
VERDICT_DIAGNOSED = "diagnosed"
VERDICT_TEARDOWN = "teardown"

REASON_PURE_FAULT = "single_fault_remaining"
REASON_NO_MATCH = "no_matching_sample"
REASON_INSEPARABLE = "remaining_frames_inseparable"


@dataclass(frozen=True)
class FaultSample:
    """一条已知故障样本：一段等长行程的整度帧向量 + 频数 + 所属台架。"""

    id: str
    fault: str
    fault_name: str
    rig: str
    freq: int
    frames: tuple[int, ...]

    def __post_init__(self) -> None:
        if len(self.frames) != FRAME_COUNT:
            raise ValueError(
                f"sample {self.id}: expected {FRAME_COUNT} equal-length frames, got {len(self.frames)}"
            )
        if self.freq <= 0:
            raise ValueError(f"sample {self.id}: frequency must be positive")
        if any(not (ANGLE_MIN <= a <= ANGLE_MAX) for a in self.frames):
            raise ValueError(f"sample {self.id}: rounded angles must lie in [{ANGLE_MIN},{ANGLE_MAX}]")

    @classmethod
    def from_raw(
        cls,
        sample_id: str,
        fault: str,
        fault_name: str,
        rig: str,
        freq: int,
        raw_angles: tuple[float, ...] | list[float],
    ) -> "FaultSample":
        return cls(
            id=sample_id,
            fault=fault,
            fault_name=fault_name,
            rig=rig,
            freq=freq,
            frames=round_frames(raw_angles),
        )


@dataclass(frozen=True)
class LiveUnit:
    """待排查的台架订单对象：一台设备的真实原始角度曲线（台架回读时取整）。"""

    order_unit: str
    rig: str
    raw_angles: tuple[float, ...]
    reference_fault: Optional[str] = None
    note: str = ""

    def __post_init__(self) -> None:
        if len(self.raw_angles) != FRAME_COUNT:
            raise ValueError(
                f"unit {self.order_unit}: expected {FRAME_COUNT} frames, got {len(self.raw_angles)}"
            )


@dataclass
class TraceStep:
    """单帧测量/判定轨迹的一步。"""

    index: int
    frame: Optional[int]
    angle: Optional[int]
    survivors: tuple[str, ...]
    fault_labels: tuple[str, ...]
    note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.index,
            "frame": self.frame,
            "angle_deg": self.angle,
            "surviving_samples": list(self.survivors),
            "fault_labels": list(self.fault_labels),
            "note": self.note,
        }


@dataclass
class DiagnosisResult:
    """一棵树对一个样本/一台设备的完整排查结果。"""

    target_id: str
    verdict: str
    reason: str
    fault: Optional[str]
    steps: int
    readings: dict[int, int] = field(default_factory=dict)
    trace: list[TraceStep] = field(default_factory=list)
    rig: Optional[str] = None

    @property
    def measurements(self) -> int:
        """实际测量次数（每一帧一单）。"""
        return self.steps

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_id": self.target_id,
            "rig": self.rig,
            "verdict": self.verdict,
            "reason": self.reason,
            "fault": self.fault,
            "measurements": self.steps,
            "readings_by_frame": {str(k): v for k, v in sorted(self.readings.items())},
            "trace": [step.to_dict() for step in self.trace],
        }


# 台架测量器：给定帧号，回读该帧的整度角度。
Measurer = Callable[[int], int]


def match_samples(samples: list[FaultSample] | tuple[FaultSample, ...],
                   readings: dict[int, int]) -> list[FaultSample]:
    """按已测帧的整度值精确匹配已知样本（所有已测帧都须一致）。"""
    return [
        s for s in samples
        if all(s.frames[frame] == angle for frame, angle in readings.items())
    ]


def fault_labels(survivors: list[FaultSample]) -> tuple[str, ...]:
    return tuple(sorted({s.fault for s in survivors}))
