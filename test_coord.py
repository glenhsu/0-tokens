from coord import crop_box, from_logical, to_logical


def test_crop_example() -> None:
    assert crop_box(0, 1300, 300, 1912) == (0.0, 1300.0, 300.0, 1912.0)
    assert to_logical(40, 348, "crop", (0, 1300, 300, 1912))[:2] == (20, 824)


def test_px2x_example() -> None:
    assert to_logical(2412, 1628, "px2x")[:2] == (1206, 814)


def test_auto_px2x_and_hallucination() -> None:
    assert to_logical(2412, 1628, "auto")[:2] == (1206, 814)
    _, _, warn = to_logical(5000, 6000, "auto")
    assert warn == "座標超出所有已知座標系（模型幻覺座標？）"


def test_from_logical_px2x() -> None:
    assert from_logical(1206, 814, "px2x")[:2] == (2412, 1628)


def test_model_width_scale_is_restorable() -> None:
    x, y = 400.0, 300.0
    source_size = (1568.0, 1024.0)
    target_size = (2048.0, 1024.0)
    restored_x, restored_y, _ = from_logical(
        x,
        y,
        "logical",
        source_size=source_size,
        target_size=target_size,
    )
    expected_ratio = target_size[0] / source_size[0]
    assert restored_x == x * expected_ratio
    assert restored_y == y
    assert abs(expected_ratio - 1.0) > 0.20


def test_crop_box_rejects_invalid_box() -> None:
    try:
        crop_box(0, 1300, 301, 1912)
    except ValueError:
        pass
    else:
        raise AssertionError("奇數寬度 crop 框應該被拒絕")


if __name__ == "__main__":
    for test in (
        test_crop_example,
        test_px2x_example,
        test_auto_px2x_and_hallucination,
        test_from_logical_px2x,
        test_model_width_scale_is_restorable,
        test_crop_box_rejects_invalid_box,
    ):
        test()
    print("PASS")
