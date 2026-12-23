"""W1 Day 2：scripts/action_verifier.py 與 action_verification_schema.json 單元測試。"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import action_verifier as av  # noqa: E402
import coord_convert as cc  # noqa: E402


class FakeUIProvider:
    """供測試注入之假 UIA 探測後端（使用實體像素座標回傳元素）。"""

    def __init__(
        self,
        *,
        foreground: dict[str, Any] | None = None,
        elements: list[dict[str, Any]] | None = None,
        point_map: dict[tuple[int, int], dict[str, Any] | None] | None = None,
        raise_exc: Exception | None = None,
    ) -> None:
        self._fg = foreground
        self._elements = elements or []
        self._point_map = point_map or {}
        self._raise_exc = raise_exc

    def get_foreground_window(self) -> dict[str, Any] | None:
        if self._raise_exc:
            raise self._raise_exc
        return self._fg

    def find_elements(
        self,
        *,
        name: str | None = None,
        role: str | None = None,
    ) -> list[dict[str, Any]]:
        if self._raise_exc:
            raise self._raise_exc
        return list(self._elements)

    def element_from_point(self, phys_x: int, phys_y: int) -> dict[str, Any] | None:
        if self._raise_exc:
            raise self._raise_exc
        if (phys_x, phys_y) in self._point_map:
            return self._point_map[(phys_x, phys_y)]
        # 若無精確對應，依矩形命中回傳
        for el in self._elements:
            r = el.get("rect_physical")
            if r and r["left"] <= phys_x <= r["right"] and r["top"] <= phys_y <= r["bottom"]:
                return el
        return None


@pytest.fixture()
def sample_provider() -> FakeUIProvider:
    """4K / 2x 環境下之測試夾具（邏輯 (929, 576) ↔ 實體 (1858, 1152)）。"""
    return FakeUIProvider(
        foreground={
            "title": "Google Gemini - Google Chrome",
            "process_name": "chrome.exe",
            "pid": 4321,
            "rect_physical": {"left": 0, "top": 0, "right": 3840, "bottom": 2160},
        },
        elements=[
            {
                "name": "Enter a prompt",
                "role": "Edit",
                "value": "Hello 0-tokens",
                "rect_physical": {"left": 1400, "top": 1100, "right": 2400, "bottom": 1220},
            },
            {
                "name": "Copy response",
                "role": "Button",
                "rect_physical": {"left": 1480, "top": 1740, "right": 1560, "bottom": 1820},
            },
        ],
    )


def test_verify_coordinate_uses_coord_convert_and_verifies_target(
    sample_provider: FakeUIProvider,
) -> None:
    """verify_coordinate 應透過 coord_convert 換算實體點位並驗證目標吻合，結果符合 Schema。"""
    prof = cc.load_profile()
    verifier = av.DesktopActionVerifier(sample_provider, profile=prof)

    res = verifier.verify_coordinate(
        929,
        576,
        expected_name="Enter a prompt",
        expected_role="Edit",
        action_id="act_001",
    )
    assert res.status == av.STATUS_VERIFIED
    assert res.passed is True
    assert res.requires_handoff is False
    assert res.predicted_point is not None
    assert (res.predicted_point["x_physical"], res.predicted_point["y_physical"]) == cc.to_physical(
        929, 576, profile=prof
    )
    assert res.actual_element is not None
    assert res.actual_element["rect_logical"] == {
        "left": 700,
        "top": 550,
        "right": 1200,
        "bottom": 610,
    }
    av.validate_verification_record(res.to_dict())


def test_verify_coordinate_rejects_wrong_element_and_out_of_bounds(
    sample_provider: FakeUIProvider,
) -> None:
    """落點命中錯誤元素或超出螢幕邊界時，必須回傳 rejected 且不可通過。"""
    verifier = av.DesktopActionVerifier(sample_provider)

    # (929, 576) 其實是 Edit "Enter a prompt"，但預期是 Button "Submit" → rejected
    wrong = verifier.verify_coordinate(
        929,
        576,
        expected_name="Submit",
        expected_role="Button",
        action_id="act_wrong",
    )
    assert wrong.status == av.STATUS_REJECTED
    assert wrong.passed is False
    assert wrong.requires_handoff is True

    # 超出邏輯螢幕範圍 → rejected
    oob = verifier.verify_coordinate(2500, 1200, action_id="act_oob")
    assert oob.status == av.STATUS_REJECTED
    assert oob.passed is False


def test_uncertain_never_passes_and_forces_handoff() -> None:
    """鐵律：無探測後端、探測異常或歧義時回傳 uncertain，passed 恆為 False 並強制 handoff。"""
    no_backend = av.DesktopActionVerifier(provider=None)
    r1 = no_backend.verify_coordinate(960, 540, expected_name="OK", expected_role="Button")
    assert r1.status == av.STATUS_UNCERTAIN
    assert r1.passed is False
    assert r1.requires_handoff is True
    av.validate_verification_record(r1.to_dict())

    broken = av.DesktopActionVerifier(provider=FakeUIProvider(raise_exc=RuntimeError("COM error")))
    r2 = broken.verify_target("Save", "Button")
    assert r2.status == av.STATUS_UNCERTAIN
    assert r2.passed is False
    assert r2.requires_handoff is True

    # 多個同名候選造成歧義 → uncertain
    ambiguous = av.DesktopActionVerifier(
        provider=FakeUIProvider(
            elements=[
                {"name": "Open File A", "role": "Button"},
                {"name": "Open File B", "role": "Button"},
            ]
        )
    )
    r3 = ambiguous.verify_target("Open", "Button")
    assert r3.status == av.STATUS_UNCERTAIN
    assert r3.passed is False


def test_verify_target_precondition_and_postcondition(sample_provider: FakeUIProvider) -> None:
    """verify_target、verify_precondition 與 verify_postcondition 應正確判定通過與拒絕。"""
    verifier = av.DesktopActionVerifier(sample_provider)

    t_ok = verifier.verify_target("Copy response", "Button")
    assert t_ok.status == av.STATUS_VERIFIED
    assert t_ok.passed is True

    t_miss = verifier.verify_target("Delete All", "Button")
    assert t_miss.status == av.STATUS_REJECTED
    assert t_miss.passed is False

    pre_ok = verifier.verify_precondition({"title_contains": "Gemini", "process_name": "chrome.exe"})
    assert pre_ok.status == av.STATUS_VERIFIED

    pre_bad = verifier.verify_precondition({"title_contains": "Notepad", "process_name": "notepad.exe"})
    assert pre_bad.status == av.STATUS_REJECTED

    post_ok = verifier.verify_postcondition(
        {
            "window_title_contains": "Gemini",
            "element_exists": {"name": "Enter a prompt", "role": "Edit"},
            "value_contains": "0-tokens",
            "element_absent": {"name": "Loading spinner", "role": "Image"},
        }
    )
    assert post_ok.status == av.STATUS_VERIFIED

    post_bad = verifier.verify_postcondition(
        {"element_absent": {"name": "Copy response", "role": "Button"}}
    )
    assert post_bad.status == av.STATUS_REJECTED

    # 驗證 schema 檔案本身可正確解析且範例通過驗證器
    schema = json.loads((SCRIPTS_DIR / "action_verification_schema.json").read_text(encoding="utf-8"))
    assert len(schema["examples"]) >= 1
    av.validate_verification_record(schema["examples"][0])
