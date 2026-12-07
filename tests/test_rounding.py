from louver_diag.rounding import round_angle, round_frames


def test_half_up_rounding_not_bankers():
    # 任务要求“四舍五入”，0.5 一律进位（区别于 Python 内建 round 的银行家舍入）
    assert round_angle(2.5) == 3
    assert round_angle(0.5) == 1
    assert round_angle(11.5) == 12
    assert round_angle(2.49) == 2
    assert round_angle(2.4) == 2
    assert round_angle(70.0) == 70
    assert round_angle(89.6) == 90


def test_round_frames_length_and_values():
    assert round_frames([2.2, 3.2, 6.0, 11.5]) == (2, 3, 6, 12)
    assert len(round_frames([1.0] * 12)) == 12


def test_invalid_angles_rejected():
    import pytest

    with pytest.raises(ValueError):
        round_angle(float("nan"))
    with pytest.raises(ValueError):
        round_angle(float("inf"))
