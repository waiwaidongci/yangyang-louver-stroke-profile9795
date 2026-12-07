"""角度取整：台架读数一律四舍五入到整度（非银行家舍入）。

角度定义域为 0..90 的非负数；实现同时对负数做对称的 half-up，
以便单测覆盖通用语义。
"""
from __future__ import annotations

import math
from typing import Iterable


def round_angle(value: float) -> int:
    """把角度四舍五入到最近的整度；``x.5`` 向远离零的方向进位。"""
    if value is None:
        raise TypeError("angle must not be None")
    if math.isnan(value) or math.isinf(value):
        raise ValueError(f"angle must be finite, got {value!r}")
    if value >= 0:
        return int(math.floor(value + 0.5))
    return -int(math.floor(abs(value) + 0.5))


def round_frames(values: Iterable[float]) -> tuple[int, ...]:
    """对一整段等长行程的逐帧角度统一取整。"""
    return tuple(round_angle(float(v)) for v in values)


def rounded_equal(a: float, b: float) -> bool:
    """两个原始角度在整度口径下是否相等。"""
    return round_angle(a) == round_angle(b)
