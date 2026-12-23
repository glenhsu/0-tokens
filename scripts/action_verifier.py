#!/usr/bin/env python3
"""0-tokens W1 Day 2：統一動作驗證契約（IActionVerifier）。

設計原則：
  1. 四大標準驗證介面：verify_target / verify_coordinate / verify_precondition / verify_postcondition
  2. 所有 logical ↔ physical 座標換算強制複用 scripts/coord_convert.py，絕不重複實作 DPI 公式
  3. 三態結果：verified | rejected | uncertain
     - 僅 verified 可視為通過（passed=True）
     - rejected 與 uncertain 一律視為不通過（passed=False, requires_handoff=True），
       強制進入降級鏈或 ai_handoff，嚴禁靜默降級成無驗證點擊。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import sys
from typing import Any, Literal, Protocol, runtime_checkable
import uuid

# 確保可直接 import 同目錄的 coord_convert
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from coord_convert import (  # noqa: E402
    CoordProfile,
    DEFAULT_PROFILE_PATH,
    ProfileInput,
    get_profile_version,
    load_profile,
    to_logical,
    to_physical,
)

VerificationStatus = Literal["verified", "rejected", "uncertain"]
STATUS_VERIFIED: VerificationStatus = "verified"
STATUS_REJECTED: VerificationStatus = "rejected"
STATUS_UNCERTAIN: VerificationStatus = "uncertain"
VALID_STATUSES: frozenset[str] = frozenset({STATUS_VERIFIED, STATUS_REJECTED, STATUS_UNCERTAIN})
VALID_METHODS: frozenset[str] = frozenset({"target", "coordinate", "precondition", "postcondition"})


def _utc_now_iso() -> str:
    """回傳 UTC ISO-8601 時間字串。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_action_id(prefix: str = "act") -> str:
    """產生預設動作唯一識別碼。"""
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _rect_physical_to_logical(
    rect: Mapping[str, Any] | None,
    profile: CoordProfile,
) -> dict[str, int] | None:
    """透過 coord_convert.to_logical 將實體矩形轉為邏輯矩形（不重複手算 DPI）。"""
    if not isinstance(rect, Mapping):
        return None
    keys = ("left", "top", "right", "bottom")
    if not all(isinstance(rect.get(k), (int, float)) for k in keys):
        return None
    lx0, ly0 = to_logical(float(rect["left"]), float(rect["top"]), profile=profile)
    lx1, ly1 = to_logical(float(rect["right"]), float(rect["bottom"]), profile=profile)
    return {"left": lx0, "top": ly0, "right": lx1, "bottom": ly1}


def _enrich_element_with_logical_rect(
    elem: Mapping[str, Any] | None,
    profile: CoordProfile,
) -> dict[str, Any] | None:
    """複製元素字典並補上由 coord_convert 換算之 rect_logical。"""
    if elem is None:
        return None
    out = dict(elem)
    rect_phys = out.get("rect_physical")
    if isinstance(rect_phys, Mapping) and "rect_logical" not in out:
        out["rect_logical"] = _rect_physical_to_logical(rect_phys, profile)
    return out


def _name_matches(expected: str | None, actual: str | None) -> bool:
    """名稱比對（不分大小寫；允許預期字串出現在實際名稱中）。"""
    if not expected:
        return True
    if not actual:
        return False
    return expected.strip().lower() in actual.strip().lower()


def _role_matches(expected: str | None, actual: str | None) -> bool:
    """角色比對（不分大小寫；容許常見 UIA ControlType 後綴如 Button / ButtonControl）。"""
    if not expected:
        return True
    if not actual:
        return False
    exp = expected.strip().lower().removesuffix("control")
    act = actual.strip().lower().removesuffix("control")
    return exp == act


@dataclass(frozen=True)
class VerificationResult:
    """符合 scripts/action_verification_schema.json 的不可變驗證結果。"""

    action_id: str
    target: dict[str, str | None]
    predicted_point: dict[str, Any] | None
    status: VerificationStatus
    actual_element: dict[str, Any] | None
    matched: bool
    confidence: float
    reason: str
    method: str
    ts: str

    def __post_init__(self) -> None:
        if self.status not in VALID_STATUSES:
            raise ValueError(f"不合法的驗證狀態：{self.status!r}")
        if self.method not in VALID_METHODS:
            raise ValueError(f"不合法的驗證介面：{self.method!r}")
        # 鐵律：只有 verified 才能視為 matched 且 passed
        if self.status != STATUS_VERIFIED and self.matched:
            raise ValueError("非 verified 狀態不可將 matched 設為 True")

    @property
    def passed(self) -> bool:
        """僅 verified 回傳 True；rejected 與 uncertain 一律不通過。"""
        return self.status == STATUS_VERIFIED

    @property
    def requires_handoff(self) -> bool:
        """未通過驗證（含 uncertain）一律須進降級鏈或 ai_handoff。"""
        return self.status != STATUS_VERIFIED

    def to_dict(self) -> dict[str, Any]:
        """序列化為符合 action_verification_schema.json 的字典。"""
        return {
            "action_id": self.action_id,
            "target": {
                "name": self.target.get("name"),
                "role": self.target.get("role"),
            },
            "predicted_point": self.predicted_point,
            "status": self.status,
            "passed": self.passed,
            "requires_handoff": self.requires_handoff,
            "verification": {
                "actual_element": self.actual_element,
                "matched": self.matched,
                "confidence": round(float(self.confidence), 4),
                "reason": self.reason,
                "method": self.method,
            },
            "ts": self.ts,
        }


def validate_verification_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """以純 stdlib 驗證字典符合 scripts/action_verification_schema.json 契約。"""
    required_top = (
        "action_id",
        "target",
        "predicted_point",
        "status",
        "passed",
        "requires_handoff",
        "verification",
        "ts",
    )
    missing = [k for k in required_top if k not in record]
    if missing:
        raise ValueError(f"verification record 缺少必填欄位：{missing}")
    if record["status"] not in VALID_STATUSES:
        raise ValueError(f"不合法的 status：{record['status']!r}")
    if record["status"] != STATUS_VERIFIED and record["passed"] is True:
        raise ValueError("鐵律違反：rejected / uncertain 狀態不得將 passed 設為 True")
    if record["status"] != STATUS_VERIFIED and record["requires_handoff"] is not True:
        raise ValueError("鐵律違反：rejected / uncertain 狀態必須 requires_handoff=True")
    target = record["target"]
    if not isinstance(target, Mapping) or "name" not in target or "role" not in target:
        raise ValueError("target 必須包含 name 與 role 欄位")
    ver = record["verification"]
    for k in ("actual_element", "matched", "confidence", "reason", "method"):
        if k not in ver:
            raise ValueError(f"verification 缺少欄位：{k}")
    if not (0.0 <= float(ver["confidence"]) <= 1.0):
        raise ValueError("verification.confidence 必須介於 0.0–1.0")
    return dict(record)


@runtime_checkable
class UIInspectionProvider(Protocol):
    """可供 DesktopActionVerifier 注入之 UI 探測後端（例如 UIAAdapter 或測試替身）。"""

    def get_foreground_window(self) -> dict[str, Any] | None: ...

    def find_elements(
        self,
        *,
        name: str | None = None,
        role: str | None = None,
    ) -> Sequence[dict[str, Any]]: ...

    def element_from_point(self, phys_x: int, phys_y: int) -> dict[str, Any] | None: ...


class IActionVerifier(ABC):
    """W1 動作驗證器抽象介面（四個標準驗證方法）。"""

    @abstractmethod
    def verify_target(
        self,
        expected_name: str,
        expected_role: str,
        *,
        action_id: str | None = None,
    ) -> VerificationResult:
        """驗證預期目標元素（名稱＋角色）存在且唯一可定位。"""

    @abstractmethod
    def verify_coordinate(
        self,
        x_logical: float,
        y_logical: float,
        *,
        expected_name: str | None = None,
        expected_role: str | None = None,
        action_id: str | None = None,
    ) -> VerificationResult:
        """透過 coord_convert 換算實體座標並驗證落點元素是否吻合。"""

    @abstractmethod
    def verify_precondition(
        self,
        condition: Mapping[str, Any],
        *,
        action_id: str | None = None,
    ) -> VerificationResult:
        """驗證動作執行前的前置條件（前景視窗標題／進程名等）。"""

    @abstractmethod
    def verify_postcondition(
        self,
        expected_state: Mapping[str, Any],
        *,
        action_id: str | None = None,
    ) -> VerificationResult:
        """驗證動作執行後的預期狀態（視窗變化／元素出現或消失／文字值）。"""


class DesktopActionVerifier(IActionVerifier):
    """結合固定式 coord_convert 與 UIA 探測後端的具體動作驗證器。"""

    def __init__(
        self,
        provider: UIInspectionProvider | None = None,
        *,
        profile: ProfileInput = None,
    ) -> None:
        self._provider = provider
        self._profile_path = (
            Path(profile)
            if isinstance(profile, (str, Path))
            else (DEFAULT_PROFILE_PATH if profile is None else None)
        )
        if isinstance(profile, CoordProfile):
            self._profile = profile
        elif isinstance(profile, Mapping):
            self._profile = CoordProfile.from_dict(profile)
        else:
            self._profile = load_profile(self._profile_path)
        self._profile_version = get_profile_version(self._profile_path, self._profile)

    @property
    def profile(self) -> CoordProfile:
        return self._profile

    def _make_predicted_point(self, x_logical: float, y_logical: float) -> dict[str, Any]:
        """一律呼叫 coord_convert.to_physical 產生實體座標預覽。"""
        px, py = to_physical(x_logical, y_logical, profile=self._profile)
        return {
            "x_logical": float(x_logical),
            "y_logical": float(y_logical),
            "x_physical": px,
            "y_physical": py,
            "profile_version": self._profile_version,
        }

    def verify_target(
        self,
        expected_name: str,
        expected_role: str,
        *,
        action_id: str | None = None,
    ) -> VerificationResult:
        aid = action_id or _new_action_id("target")
        target = {"name": expected_name, "role": expected_role}
        ts = _utc_now_iso()

        if not expected_name and not expected_role:
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=None,
                status=STATUS_UNCERTAIN,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason="未提供預期元素名稱或角色，無法驗證（禁止靜默通過）",
                method="target",
                ts=ts,
            )

        if self._provider is None:
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=None,
                status=STATUS_UNCERTAIN,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason="UI 探測後端不可用，回傳 uncertain 並強制進入 ai_handoff",
                method="target",
                ts=ts,
            )

        try:
            candidates = list(self._provider.find_elements(name=expected_name, role=expected_role))
        except Exception as exc:
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=None,
                status=STATUS_UNCERTAIN,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason=f"UIA 探測失敗（{exc}），回傳 uncertain",
                method="target",
                ts=ts,
            )

        matched_elems = [
            _enrich_element_with_logical_rect(e, self._profile)
            for e in candidates
            if _name_matches(expected_name, e.get("name")) and _role_matches(expected_role, e.get("role"))
        ]

        if not matched_elems:
            sample = _enrich_element_with_logical_rect(candidates[0], self._profile) if candidates else None
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=None,
                status=STATUS_REJECTED,
                actual_element=sample,
                matched=False,
                confidence=0.0,
                reason=f"找不到符合 name={expected_name!r}, role={expected_role!r} 的元素",
                method="target",
                ts=ts,
            )

        if len(matched_elems) > 1:
            # 若存在唯一完全吻合名稱的元素，採信該元素；否則視為歧義 uncertain
            exact = [
                e for e in matched_elems
                if e is not None and (e.get("name") or "").strip().lower() == expected_name.strip().lower()
            ]
            if len(exact) != 1:
                return VerificationResult(
                    action_id=aid,
                    target=target,
                    predicted_point=None,
                    status=STATUS_UNCERTAIN,
                    actual_element=matched_elems[0],
                    matched=False,
                    confidence=0.5,
                    reason=f"找到 {len(matched_elems)} 個同名／同角色候選元素且存在歧義，回傳 uncertain",
                    method="target",
                    ts=ts,
                )
            chosen = exact[0]
        else:
            chosen = matched_elems[0]

        # 計算該元素中心點作為 predicted_point（透過 coord_convert）
        pred_point: dict[str, Any] | None = None
        if chosen and isinstance(chosen.get("rect_logical"), Mapping):
            rl = chosen["rect_logical"]
            cx_l = (rl["left"] + rl["right"]) / 2.0
            cy_l = (rl["top"] + rl["bottom"]) / 2.0
            pred_point = self._make_predicted_point(cx_l, cy_l)

        return VerificationResult(
            action_id=aid,
            target=target,
            predicted_point=pred_point,
            status=STATUS_VERIFIED,
            actual_element=chosen,
            matched=True,
            confidence=1.0,
            reason="目標元素存在且名稱與角色完全符合",
            method="target",
            ts=ts,
        )

    def verify_coordinate(
        self,
        x_logical: float,
        y_logical: float,
        *,
        expected_name: str | None = None,
        expected_role: str | None = None,
        action_id: str | None = None,
    ) -> VerificationResult:
        aid = action_id or _new_action_id("coord")
        target = {"name": expected_name, "role": expected_role}
        pred_point = self._make_predicted_point(x_logical, y_logical)
        phys_x = int(pred_point["x_physical"])
        phys_y = int(pred_point["y_physical"])
        ts = _utc_now_iso()

        # 1. 螢幕邏輯邊界檢查（越界直接拒絕）
        if (
            x_logical < 0
            or y_logical < 0
            or x_logical > self._profile.logical_w
            or y_logical > self._profile.logical_h
        ):
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=pred_point,
                status=STATUS_REJECTED,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason=(
                    f"邏輯座標 ({x_logical}, {y_logical}) 超出固定 profile 範圍 "
                    f"0..{self._profile.logical_w} × 0..{self._profile.logical_h}"
                ),
                method="coordinate",
                ts=ts,
            )

        if self._provider is None:
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=pred_point,
                status=STATUS_UNCERTAIN,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason="UI 探測後端不可用，無法確認落點元素（uncertain 禁止靜默點擊）",
                method="coordinate",
                ts=ts,
            )

        try:
            raw_elem = self._provider.element_from_point(phys_x, phys_y)
        except Exception as exc:
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=pred_point,
                status=STATUS_UNCERTAIN,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason=f"落點探測異常（{exc}），回傳 uncertain",
                method="coordinate",
                ts=ts,
            )

        actual_elem = _enrich_element_with_logical_rect(raw_elem, self._profile)
        if actual_elem is None:
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=pred_point,
                status=STATUS_UNCERTAIN,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason=f"實體落點 ({phys_x}, {phys_y}) 未偵測到可辨識 UI 元素，回傳 uncertain",
                method="coordinate",
                ts=ts,
            )

        # 2. 若元素帶實體矩形，驗證實體落點確實落於矩形內
        rect_phys = actual_elem.get("rect_physical")
        if isinstance(rect_phys, Mapping) and all(
            isinstance(rect_phys.get(k), (int, float)) for k in ("left", "top", "right", "bottom")
        ):
            if not (
                rect_phys["left"] <= phys_x <= rect_phys["right"]
                and rect_phys["top"] <= phys_y <= rect_phys["bottom"]
            ):
                return VerificationResult(
                    action_id=aid,
                    target=target,
                    predicted_point=pred_point,
                    status=STATUS_REJECTED,
                    actual_element=actual_elem,
                    matched=False,
                    confidence=0.0,
                    reason=f"實體落點 ({phys_x}, {phys_y}) 位於元素邊界外 {rect_phys}",
                    method="coordinate",
                    ts=ts,
                )

        # 3. 若指定預期名稱或角色，嚴格比對落點元素
        if expected_name is not None or expected_role is not None:
            act_name = actual_elem.get("name")
            act_role = actual_elem.get("role")
            if expected_name and not act_name and expected_role and not act_role:
                return VerificationResult(
                    action_id=aid,
                    target=target,
                    predicted_point=pred_point,
                    status=STATUS_UNCERTAIN,
                    actual_element=actual_elem,
                    matched=False,
                    confidence=0.2,
                    reason="落點元素缺少名稱與角色屬性，無法確認是否為目標（uncertain）",
                    method="coordinate",
                    ts=ts,
                )
            if not _name_matches(expected_name, act_name) or not _role_matches(expected_role, act_role):
                return VerificationResult(
                    action_id=aid,
                    target=target,
                    predicted_point=pred_point,
                    status=STATUS_REJECTED,
                    actual_element=actual_elem,
                    matched=False,
                    confidence=0.0,
                    reason=(
                        f"落點元素不符：預期 ({expected_name!r}, {expected_role!r})，"
                        f"實際 ({act_name!r}, {act_role!r})"
                    ),
                    method="coordinate",
                    ts=ts,
                )
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=pred_point,
                status=STATUS_VERIFIED,
                actual_element=actual_elem,
                matched=True,
                confidence=1.0,
                reason="實體落點由 coord_convert 換算且與目標元素完全吻合",
                method="coordinate",
                ts=ts,
            )

        return VerificationResult(
            action_id=aid,
            target=target,
            predicted_point=pred_point,
            status=STATUS_VERIFIED,
            actual_element=actual_elem,
            matched=True,
            confidence=0.85,
            reason="實體落點位於有效 UI 元素邊界內",
            method="coordinate",
            ts=ts,
        )

    def verify_precondition(
        self,
        condition: Mapping[str, Any],
        *,
        action_id: str | None = None,
    ) -> VerificationResult:
        aid = action_id or _new_action_id("pre")
        exp_title = condition.get("title_contains") or condition.get("title_exact")
        exp_proc = condition.get("process_name")
        target = {"name": str(exp_title) if exp_title else None, "role": "Window"}
        ts = _utc_now_iso()

        if not condition or not any(
            condition.get(k) for k in ("title_contains", "title_exact", "process_name")
        ):
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=None,
                status=STATUS_UNCERTAIN,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason="前置條件為空，無法驗證（禁止空條件放行）",
                method="precondition",
                ts=ts,
            )

        if self._provider is None:
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=None,
                status=STATUS_UNCERTAIN,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason="UI 探測後端不可用，無法檢查前景視窗（uncertain）",
                method="precondition",
                ts=ts,
            )

        try:
            fg = self._provider.get_foreground_window()
        except Exception as exc:
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=None,
                status=STATUS_UNCERTAIN,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason=f"讀取前景視窗失敗（{exc}），回傳 uncertain",
                method="precondition",
                ts=ts,
            )

        actual_win = _enrich_element_with_logical_rect(fg, self._profile)
        if actual_win is None:
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=None,
                status=STATUS_UNCERTAIN,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason="無法取得目前前景視窗資訊（uncertain）",
                method="precondition",
                ts=ts,
            )

        act_title = str(actual_win.get("title") or actual_win.get("name") or "")
        act_proc = str(actual_win.get("process_name") or "")

        if condition.get("title_exact") and act_title.strip().lower() != str(condition["title_exact"]).strip().lower():
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=None,
                status=STATUS_REJECTED,
                actual_element=actual_win,
                matched=False,
                confidence=0.0,
                reason=f"前景視窗標題不符：預期完全相符 {condition['title_exact']!r}，實際 {act_title!r}",
                method="precondition",
                ts=ts,
            )

        if condition.get("title_contains") and str(condition["title_contains"]).lower() not in act_title.lower():
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=None,
                status=STATUS_REJECTED,
                actual_element=actual_win,
                matched=False,
                confidence=0.0,
                reason=f"前景視窗標題未包含 {condition['title_contains']!r}（實際：{act_title!r}）",
                method="precondition",
                ts=ts,
            )

        if exp_proc:
            exp_p = str(exp_proc).strip().lower().removesuffix(".exe")
            act_p = act_proc.strip().lower().removesuffix(".exe")
            if not act_p:
                return VerificationResult(
                    action_id=aid,
                    target=target,
                    predicted_point=None,
                    status=STATUS_UNCERTAIN,
                    actual_element=actual_win,
                    matched=False,
                    confidence=0.3,
                    reason="前景視窗未回報 process_name，無法確認進程（uncertain）",
                    method="precondition",
                    ts=ts,
                )
            if exp_p != act_p:
                return VerificationResult(
                    action_id=aid,
                    target=target,
                    predicted_point=None,
                    status=STATUS_REJECTED,
                    actual_element=actual_win,
                    matched=False,
                    confidence=0.0,
                    reason=f"前景進程不符：預期 {exp_proc!r}，實際 {act_proc!r}",
                    method="precondition",
                    ts=ts,
                )

        return VerificationResult(
            action_id=aid,
            target=target,
            predicted_point=None,
            status=STATUS_VERIFIED,
            actual_element=actual_win,
            matched=True,
            confidence=1.0,
            reason="前景視窗標題與進程前置條件驗證通過",
            method="precondition",
            ts=ts,
        )

    def verify_postcondition(
        self,
        expected_state: Mapping[str, Any],
        *,
        action_id: str | None = None,
    ) -> VerificationResult:
        aid = action_id or _new_action_id("post")
        ts = _utc_now_iso()
        target = {
            "name": str(expected_state.get("window_title_contains") or expected_state.get("element_name") or "") or None,
            "role": str(expected_state.get("element_role") or "") or None,
        }

        supported_keys = (
            "window_title_contains",
            "process_name",
            "element_exists",
            "element_absent",
            "value_contains",
        )
        if not expected_state or not any(k in expected_state for k in supported_keys):
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=None,
                status=STATUS_UNCERTAIN,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason="未提供可驗證的預期後置狀態（uncertain）",
                method="postcondition",
                ts=ts,
            )

        if self._provider is None:
            return VerificationResult(
                action_id=aid,
                target=target,
                predicted_point=None,
                status=STATUS_UNCERTAIN,
                actual_element=None,
                matched=False,
                confidence=0.0,
                reason="UI 探測後端不可用，無法確認後置狀態（uncertain）",
                method="postcondition",
                ts=ts,
            )

        # 1. 檢查視窗後置條件
        if "window_title_contains" in expected_state or "process_name" in expected_state:
            pre_cond: dict[str, Any] = {}
            if "window_title_contains" in expected_state:
                pre_cond["title_contains"] = expected_state["window_title_contains"]
            if "process_name" in expected_state:
                pre_cond["process_name"] = expected_state["process_name"]
            win_res = self.verify_precondition(pre_cond, action_id=aid)
            if not win_res.passed:
                return VerificationResult(
                    action_id=aid,
                    target=target,
                    predicted_point=None,
                    status=win_res.status,
                    actual_element=win_res.actual_element,
                    matched=False,
                    confidence=win_res.confidence,
                    reason=f"後置視窗狀態未達成：{win_res.reason}",
                    method="postcondition",
                    ts=ts,
                )

        actual_snapshot: dict[str, Any] | None = None

        # 2. 檢查元素必須存在（與選填 value_contains）
        if isinstance(expected_state.get("element_exists"), Mapping):
            spec = expected_state["element_exists"]
            t_res = self.verify_target(
                str(spec.get("name") or ""),
                str(spec.get("role") or ""),
                action_id=aid,
            )
            if not t_res.passed:
                return VerificationResult(
                    action_id=aid,
                    target={"name": spec.get("name"), "role": spec.get("role")},
                    predicted_point=t_res.predicted_point,
                    status=t_res.status,
                    actual_element=t_res.actual_element,
                    matched=False,
                    confidence=t_res.confidence,
                    reason=f"預期後置元素未出現：{t_res.reason}",
                    method="postcondition",
                    ts=ts,
                )
            actual_snapshot = t_res.actual_element
            if "value_contains" in expected_state:
                val = str((actual_snapshot or {}).get("value") or "")
                exp_v = str(expected_state["value_contains"])
                if exp_v.lower() not in val.lower():
                    return VerificationResult(
                        action_id=aid,
                        target={"name": spec.get("name"), "role": spec.get("role")},
                        predicted_point=t_res.predicted_point,
                        status=STATUS_REJECTED,
                        actual_element=actual_snapshot,
                        matched=False,
                        confidence=0.0,
                        reason=f"後置元素值不符：預期包含 {exp_v!r}，實際 {val!r}",
                        method="postcondition",
                        ts=ts,
                    )

        # 3. 檢查元素必須已消失
        if isinstance(expected_state.get("element_absent"), Mapping):
            spec = expected_state["element_absent"]
            try:
                found = list(
                    self._provider.find_elements(
                        name=spec.get("name"),
                        role=spec.get("role"),
                    )
                )
            except Exception as exc:
                return VerificationResult(
                    action_id=aid,
                    target={"name": spec.get("name"), "role": spec.get("role")},
                    predicted_point=None,
                    status=STATUS_UNCERTAIN,
                    actual_element=None,
                    matched=False,
                    confidence=0.0,
                    reason=f"檢查元素消失狀態失敗（{exc}），回傳 uncertain",
                    method="postcondition",
                    ts=ts,
                )
            still_there = [
                e for e in found
                if _name_matches(spec.get("name"), e.get("name"))
                and _role_matches(spec.get("role"), e.get("role"))
            ]
            if still_there:
                return VerificationResult(
                    action_id=aid,
                    target={"name": spec.get("name"), "role": spec.get("role")},
                    predicted_point=None,
                    status=STATUS_REJECTED,
                    actual_element=_enrich_element_with_logical_rect(still_there[0], self._profile),
                    matched=False,
                    confidence=0.0,
                    reason="預期應消失的元素仍存在於畫面中",
                    method="postcondition",
                    ts=ts,
                )

        return VerificationResult(
            action_id=aid,
            target=target,
            predicted_point=None,
            status=STATUS_VERIFIED,
            actual_element=actual_snapshot,
            matched=True,
            confidence=1.0,
            reason="後置狀態驗證全部符合預期",
            method="postcondition",
            ts=ts,
        )
