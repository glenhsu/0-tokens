#!/usr/bin/env python3
"""0-tokens M1' 層 A：ai_handoff 救護包組裝器（零引擎改動、原工作流 JSON 零污染）。

於引擎重播失敗時，在 `handoff_bundle/<UTC時間戳>/` 建立供外部 Agent 與人工審核的
精簡救護包：
  - `bundle.json`：工作流名稱、失敗步驟索引與動作、匹配分數、時效性欄位
    （failure_time / screenshot_time / staleness_warning）、risk_level 與日誌尾 20 行
  - `target_crop.png`：從 last_error.png 裁剪目標區域（ROI 或預期座標 ±150px），
    嚴格遵守 PII 保護原則，絕不內嵌全螢幕截圖
  - `expected_template.png`：失敗步驟所引用之預期模板圖（若存在）

依賴限制：純 Python 3.10+ 標準函式庫（內建純 stdlib PNG 編解碼與裁剪）。
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import zlib
from typing import Any

# 確保可由任意目錄 import 同目錄的 coord_convert
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from coord_convert import (  # noqa: E402
    CoordProfile,
    DEFAULT_PROFILE_PATH,
    ProfileInput,
    get_profile_version,
    load_profile,
    logical_to_px,
)

# 預設常數
DEFAULT_BUNDLE_BASE = Path("handoff_bundle")
DEFAULT_CROP_HALF_SIZE = 150
STALENESS_THRESHOLD_SEC = 120.0
LOG_TAIL_LINES = 20

# 破壞性語意關鍵字（中英文），用於推斷 destructive 風險等級
DESTRUCTIVE_KEYWORDS: tuple[str, ...] = (
    "delete",
    "remove",
    "destroy",
    "drop",
    "purge",
    "wipe",
    "format",
    "submit",
    "confirm",
    "pay",
    "purchase",
    "checkout",
    "transfer",
    "publish",
    "deploy",
    "uninstall",
    "reset",
    "erase",
    "刪除",
    "移除",
    "清空",
    "送出",
    "提交",
    "確認送出",
    "付款",
    "結帳",
    "轉帳",
    "發佈",
    "部署",
    "重設",
    "銷毀",
    "永久",
)

# 屬於寫入狀態之動作類型
WRITE_ACTION_TYPES: frozenset[str] = frozenset(
    {"type_text", "key_combo", "drag_drop", "set_var"}
)

# 可能涉及點擊／送出語意之動作類型
CLICK_ACTION_TYPES: frozenset[str] = frozenset(
    {"click", "smart_find_click", "if_image", "drag_drop"}
)


# ---------------------------------------------------------------------------
# 純標準函式庫 PNG 讀取、裁剪與寫出（無需 Pillow / OpenCV）
# ---------------------------------------------------------------------------

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_COLOR_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def _paeth_predictor(a: int, b: int, c: int) -> int:
    """PNG Filter Type 4（Paeth）預測器。"""
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _make_png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    """組裝單一 PNG chunk（length + type + data + CRC32）。"""
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def get_png_dimensions(path: str | Path) -> tuple[int, int]:
    """僅讀取 PNG IHDR 標頭取得 (width, height)。"""
    raw = Path(path).read_bytes()
    if len(raw) < 24 or raw[:8] != _PNG_SIG or raw[12:16] != b"IHDR":
        raise ValueError(f"無效的 PNG 檔案標頭：{path}")
    width, height = struct.unpack(">II", raw[16:24])
    return int(width), int(height)


def _decode_png_8bit(path: str | Path) -> tuple[int, int, int, bytes | None, list[bytearray]]:
    """以純 stdlib 解碼 8-bit 非交錯 PNG，回傳 (width, height, color_type, plte, rows)。"""
    raw = Path(path).read_bytes()
    if len(raw) < 33 or raw[:8] != _PNG_SIG:
        raise ValueError(f"非標準 PNG 檔案：{path}")

    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat_parts: list[bytes] = []
    plte: bytes | None = None

    while pos + 8 <= len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
        pos += 8
        chunk_data = raw[pos : pos + length]
        pos += length + 4  # 跳過 4 bytes CRC
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(
                ">IIBBBBB", chunk_data
            )
        elif ctype == b"PLTE":
            plte = chunk_data
        elif ctype == b"IDAT":
            idat_parts.append(chunk_data)
        elif ctype == b"IEND":
            break

    if bit_depth != 8 or interlace != 0 or color_type not in _COLOR_CHANNELS:
        raise ValueError(
            f"僅支援 8-bit 非交錯標準 PNG（目前 bit_depth={bit_depth}, "
            f"color_type={color_type}, interlace={interlace}）"
        )

    bpp = _COLOR_CHANNELS[color_type]
    stride = width * bpp
    decompressed = zlib.decompress(b"".join(idat_parts))
    expected_len = height * (stride + 1)
    if len(decompressed) < expected_len:
        raise ValueError(f"PNG 像素資料長度不足：{len(decompressed)} < {expected_len}")

    rows: list[bytearray] = []
    prev_row = bytearray(stride)
    offset = 0
    for _ in range(height):
        ftype = decompressed[offset]
        offset += 1
        scan = decompressed[offset : offset + stride]
        offset += stride
        cur = bytearray(stride)

        if ftype == 0:  # None
            cur[:] = scan
        elif ftype == 1:  # Sub
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (scan[i] + left) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                cur[i] = (scan[i] + prev_row[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (scan[i] + ((left + prev_row[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                up = prev_row[i]
                up_left = prev_row[i - bpp] if i >= bpp else 0
                cur[i] = (scan[i] + _paeth_predictor(left, up, up_left)) & 0xFF
        else:
            raise ValueError(f"不支援的 PNG scanline filter type：{ftype}")

        rows.append(cur)
        prev_row = cur

    return width, height, color_type, plte, rows


def write_png_from_rows(
    dst_path: str | Path,
    width: int,
    height: int,
    color_type: int,
    rows: Sequence[bytes | bytearray],
    *,
    plte: bytes | None = None,
) -> Path:
    """以純 stdlib 將 8-bit scanline rows 寫出為標準 PNG 檔。"""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    raw_scanlines = bytearray()
    for row in rows:
        raw_scanlines.append(0)  # Filter type 0 (None)
        raw_scanlines.extend(row)
    compressed = zlib.compress(bytes(raw_scanlines), level=6)

    chunks = [_PNG_SIG, _make_png_chunk(b"IHDR", ihdr)]
    if color_type == 3 and plte is not None:
        chunks.append(_make_png_chunk(b"PLTE", plte))
    chunks.append(_make_png_chunk(b"IDAT", compressed))
    chunks.append(_make_png_chunk(b"IEND", b""))

    out = Path(dst_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"".join(chunks))
    return out


def crop_png(
    src_path: str | Path,
    box: tuple[int, int, int, int],
    dst_path: str | Path,
) -> tuple[int, int]:
    """從 PNG 裁剪指定矩形 (x0, y0, x1, y1) 並輸出至 dst_path，回傳 (crop_w, crop_h)。"""
    width, height, color_type, plte, rows = _decode_png_8bit(src_path)
    bpp = _COLOR_CHANNELS[color_type]

    x0 = max(0, min(width - 1, int(box[0])))
    y0 = max(0, min(height - 1, int(box[1])))
    x1 = max(x0 + 1, min(width, int(box[2])))
    y1 = max(y0 + 1, min(height, int(box[3])))

    cropped_rows = [
        rows[y][x0 * bpp : x1 * bpp] for y in range(y0, y1)
    ]
    crop_w, crop_h = x1 - x0, y1 - y0
    write_png_from_rows(dst_path, crop_w, crop_h, color_type, cropped_rows, plte=plte)
    return crop_w, crop_h


# ---------------------------------------------------------------------------
# 風險等級推斷、裁剪區計算與時效性判定
# ---------------------------------------------------------------------------


def infer_risk_level(action: Mapping[str, Any] | None) -> str:
    """由失敗動作類型與語意關鍵字推斷 risk_level（read | write | destructive）。

    規則：
      - 若動作已顯式宣告合法 risk_level 則直接採用
      - 含 delete / submit / 刪除 / 送出 / 提交 / 付款 等破壞性語意的點擊或刪除快捷鍵 → destructive
      - type_text / key_combo / drag_drop / set_var → write（若帶破壞性語意則升為 destructive）
      - 其他唯讀、等待、條件檢查或一般導航點擊 → read
    """
    if not action:
        return "read"

    explicit = action.get("risk_level")
    if isinstance(explicit, str) and explicit in ("read", "write", "destructive"):
        return explicit

    act_type = str(action.get("type") or "").strip().lower()
    # 收集可用於語意判讀的文字欄位
    semantic_parts = [
        str(action.get(k) or "")
        for k in ("label", "description", "thumb", "target", "window")
    ]
    semantic_text = " ".join(semantic_parts).lower()
    has_destructive_word = any(kw in semantic_text for kw in DESTRUCTIVE_KEYWORDS)

    # 快捷鍵刪除／關閉視窗（Delete、Alt+F4、Cmd+Q）視為破壞性操作
    if act_type == "key_combo":
        key = str(action.get("key") or "").strip().lower()
        mods = {str(m).strip().lower() for m in (action.get("modifiers") or [])}
        if key in ("delete", "del") or (key == "f4" and "alt" in mods) or (key == "q" and "cmd" in mods):
            return "destructive"
        return "destructive" if has_destructive_word else "write"

    if act_type in CLICK_ACTION_TYPES and has_destructive_word:
        return "destructive"

    if act_type in WRITE_ACTION_TYPES:
        return "destructive" if has_destructive_word else "write"

    return "read"


def compute_crop_box(
    action: Mapping[str, Any] | None,
    img_w: int,
    img_h: int,
    profile: CoordProfile | None = None,
    *,
    half_size: int = DEFAULT_CROP_HALF_SIZE,
) -> dict[str, int]:
    """依失敗步驟之 ROI 或預期座標 (±half_size) 計算截圖裁剪框，絕不回傳整張全螢幕。"""
    def _to_img_xy(lx: float, ly: float) -> tuple[int, int]:
        if profile is not None:
            return logical_to_px(lx, ly, profile=profile, image_size=(img_w, img_h))
        return int(round(lx)), int(round(ly))

    x0 = y0 = x1 = y1 = 0
    has_box = False

    if action:
        # 1. 優先採用顯式 ROI（min_x..max_y）
        if all(isinstance(action.get(k), (int, float)) for k in ("min_x", "min_y", "max_x", "max_y")):
            ax0, ay0 = _to_img_xy(float(action["min_x"]), float(action["min_y"]))
            ax1, ay1 = _to_img_xy(float(action["max_x"]), float(action["max_y"]))
            x0, y0, x1, y1 = min(ax0, ax1), min(ay0, ay1), max(ax0, ax1), max(ay0, ay1)
            has_box = True
        # 2. 次優先採用 region {x, y, width, height}
        elif isinstance(action.get("region"), Mapping):
            reg = action["region"]
            if all(isinstance(reg.get(k), (int, float)) for k in ("x", "y", "width", "height")):
                rx, ry = _to_img_xy(float(reg["x"]), float(reg["y"]))
                rx2, ry2 = _to_img_xy(
                    float(reg["x"]) + float(reg["width"]),
                    float(reg["y"]) + float(reg["height"]),
                )
                x0, y0, x1, y1 = rx, ry, rx2, ry2
                has_box = True
        # 3. 採用預期點座標 ±half_size（預設 ±150px）
        else:
            for kx, ky in (("x", "y"), ("focus_x", "focus_y"), ("scroll_x", "scroll_y"), ("to_x", "to_y")):
                vx, vy = action.get(kx), action.get(ky)
                if isinstance(vx, (int, float)) and isinstance(vy, (int, float)):
                    cx, cy = _to_img_xy(float(vx), float(vy))
                    x0, y0, x1, y1 = cx - half_size, cy - half_size, cx + half_size, cy + half_size
                    has_box = True
                    break

    # 4. 若步驟無座標（例如純鍵盤或視窗聚焦失敗），仍只裁畫面中央 ±half_size 以保護 PII
    if not has_box:
        cx, cy = img_w // 2, img_h // 2
        x0, y0, x1, y1 = cx - half_size, cy - half_size, cx + half_size, cy + half_size

    x0 = max(0, min(img_w - 1, int(x0)))
    y0 = max(0, min(img_h - 1, int(y0)))
    x1 = max(x0 + 1, min(img_w, int(x1)))
    y1 = max(y0 + 1, min(img_h, int(y1)))

    # 安全防線：即使 ROI 填了全螢幕尺寸，也要確保不會直接輸出整張全螢幕
    if (x1 - x0) >= img_w and (y1 - y0) >= img_h and img_w > half_size * 2 and img_h > half_size * 2:
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        x0 = max(0, cx - half_size)
        y0 = max(0, cy - half_size)
        x1 = min(img_w, cx + half_size)
        y1 = min(img_h, cy + half_size)

    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "w": x1 - x0, "h": y1 - y0}


def evaluate_staleness(
    failure_dt: datetime,
    screenshot_dt: datetime | None,
    *,
    threshold_sec: float = STALENESS_THRESHOLD_SEC,
) -> tuple[float | None, bool]:
    """評估截圖時效性：截圖距失敗／當下時間超過 threshold_sec（預設 120 秒）時警告。"""
    if screenshot_dt is None:
        return None, False
    age = max(0.0, (failure_dt - screenshot_dt).total_seconds())
    return round(age, 2), age > threshold_sec


def _utc_iso(dt: datetime) -> str:
    """轉為標準 UTC ISO-8601 字串（結尾 Z）。"""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _discover_engine_dirs() -> list[Path]:
    """探索可能的本機 0-tokens 引擎目錄（唯讀查詢）。"""
    cands: list[Path] = []
    env_dir = os.environ.get("ZERO_TOKENS_DIR")
    if env_dir:
        cands.append(Path(env_dir))
    env_exe = os.environ.get("ZERO_TOKENS_EXE")
    if env_exe:
        cands.append(Path(env_exe).parent)
    cands.extend(
        [
            Path.home() / "Desktop" / "0-Tokens-Portable",
            Path.home() / "0-Tokens-Mac-Hermes",
            Path.cwd(),
        ]
    )
    out: list[Path] = []
    seen: set[Path] = set()
    for p in cands:
        try:
            rp = p.resolve()
        except OSError:
            continue
        if rp.is_dir() and rp not in seen:
            seen.add(rp)
            out.append(rp)
    return out


def resolve_workflow_file(
    workflow: str,
    *,
    workflow_file: str | Path | None = None,
    workflow_dirs: Sequence[str | Path] = (),
) -> Path | None:
    """依名稱或路徑唯讀定位工作流 JSON 檔。"""
    if workflow_file is not None:
        p = Path(workflow_file)
        return p.resolve() if p.is_file() else None

    direct = Path(workflow)
    if direct.is_file():
        return direct.resolve()

    search_dirs: list[Path] = [Path(d) for d in workflow_dirs if Path(d).is_dir()]
    for eng in _discover_engine_dirs():
        sw = eng / "saved_workflows"
        if sw.is_dir():
            search_dirs.append(sw)

    stem_underscore = workflow.replace(" ", "_")
    for d in search_dirs:
        for cand_name in (workflow, f"{workflow}.json", f"{stem_underscore}.json"):
            cand = d / cand_name
            if cand.is_file():
                return cand.resolve()
        for f in sorted(d.glob("*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(data, Mapping) and (
                    data.get("name") == workflow or f.stem == workflow
                ):
                    return f.resolve()
            except Exception:
                continue
    return None


def resolve_template_file(
    thumb_name: str | None,
    *,
    templates_dirs: Sequence[str | Path] = (),
    source_session: str | None = None,
    last_error_path: Path | None = None,
) -> Path | None:
    """從 recordings/templates/、session 模板目錄或指定目錄尋找預期模板 PNG。"""
    if not thumb_name:
        return None
    direct = Path(thumb_name)
    if direct.is_file():
        return direct.resolve()

    cand_dirs: list[Path] = [Path(d) for d in templates_dirs if Path(d).is_dir()]
    if last_error_path is not None:
        rec_dir = last_error_path.resolve().parent
        if source_session:
            cand_dirs.append(rec_dir / source_session / "templates")
        cand_dirs.append(rec_dir / "templates")
        cand_dirs.extend(sorted(rec_dir.glob("*/templates")))

    for eng in _discover_engine_dirs():
        rec_dir = eng / "recordings"
        if source_session:
            cand_dirs.append(rec_dir / source_session / "templates")
        cand_dirs.append(rec_dir / "templates")
        if rec_dir.is_dir():
            cand_dirs.extend(sorted(rec_dir.glob("*/templates")))
        cand_dirs.append(eng / "templates")

    for d in cand_dirs:
        cand = d / thumb_name
        if cand.is_file():
            return cand.resolve()
    return None


def resolve_last_error_screenshot(last_error: str | Path | None = None) -> Path | None:
    """定位引擎失敗截圖 recordings/last_error.png。"""
    if last_error is not None:
        p = Path(last_error)
        return p.resolve() if p.is_file() else None
    for eng in _discover_engine_dirs():
        cand = eng / "recordings" / "last_error.png"
        if cand.is_file():
            return cand.resolve()
    return None


def build_handoff_bundle(
    workflow: str,
    *,
    last_error_png: str | Path | None = None,
    out_base_dir: str | Path = DEFAULT_BUNDLE_BASE,
    workflow_file: str | Path | None = None,
    workflow_dirs: Sequence[str | Path] = (),
    templates_dirs: Sequence[str | Path] = (),
    step_idx: int | None = None,
    action: Mapping[str, Any] | None = None,
    match_score: float | None = None,
    last_error_msg: str | None = None,
    logs: Sequence[str] = (),
    failure_time: datetime | None = None,
    screenshot_time: datetime | None = None,
    profile: ProfileInput = None,
    staleness_threshold_sec: float = STALENESS_THRESHOLD_SEC,
    crop_half_size: int = DEFAULT_CROP_HALF_SIZE,
) -> tuple[Path, dict[str, Any]]:
    """組裝完整救護包並寫入 `<out_base_dir>/<UTC時間戳>/`。

    絕不修改任何原工作流 JSON，且絕不將全螢幕 last_error.png 拷貝或內嵌進救護包。
    回傳 (bundle_dir, bundle_dict)。
    """
    now_utc = (failure_time or datetime.now(timezone.utc)).astimezone(timezone.utc)
    bundle_id = now_utc.strftime("%Y%m%dT%H%M%SZ")
    base_dir = Path(out_base_dir)
    bundle_dir = base_dir / bundle_id
    # 避免同秒連續組包覆寫既有救護包
    suffix = 1
    while bundle_dir.exists():
        bundle_dir = base_dir / f"{bundle_id}_{suffix:02d}"
        suffix += 1
    bundle_dir.mkdir(parents=True, exist_ok=True)

    # 1. 唯讀載入工作流 JSON（若有）並取得失敗動作
    wf_path = resolve_workflow_file(
        workflow, workflow_file=workflow_file, workflow_dirs=workflow_dirs
    )
    wf_data: Mapping[str, Any] = {}
    wf_name = workflow
    if wf_path is not None:
        try:
            loaded = json.loads(wf_path.read_text(encoding="utf-8"))
            if isinstance(loaded, Mapping):
                wf_data = loaded
                wf_name = str(loaded.get("name") or workflow)
        except Exception:
            wf_data = {}

    failed_action: dict[str, Any] = dict(action) if action else {}
    if not failed_action and isinstance(wf_data.get("actions"), list):
        actions_list = wf_data["actions"]
        if step_idx is not None and 0 <= step_idx < len(actions_list):
            if isinstance(actions_list[step_idx], Mapping):
                failed_action = dict(actions_list[step_idx])

    # 2. 載入固定式座標 profile（若有）
    prof: CoordProfile | None = None
    prof_path: Path | None = None
    try:
        if isinstance(profile, CoordProfile):
            prof = profile
        elif isinstance(profile, (str, Path)):
            prof_path = Path(profile)
            prof = load_profile(prof_path)
        elif profile is None and DEFAULT_PROFILE_PATH.is_file():
            prof_path = DEFAULT_PROFILE_PATH
            prof = load_profile(prof_path)
        elif isinstance(profile, Mapping):
            prof = CoordProfile.from_dict(profile)
    except Exception:
        prof = None
    profile_ver = get_profile_version(prof_path, prof) if prof is not None else "unknown"

    # 3. 處理 last_error.png：計算時效性並僅裁剪 target_crop.png（嚴格保護 PII）
    src_shot = resolve_last_error_screenshot(last_error_png)
    shot_dt = screenshot_time
    crop_box: dict[str, int] | None = None
    source_size: dict[str, int] | None = None
    crop_rel: str | None = None

    if src_shot is not None and src_shot.is_file():
        if shot_dt is None:
            shot_dt = datetime.fromtimestamp(src_shot.stat().st_mtime, tz=timezone.utc)
        else:
            shot_dt = shot_dt.astimezone(timezone.utc)
        img_w, img_h = get_png_dimensions(src_shot)
        source_size = {"w": img_w, "h": img_h}
        crop_box = compute_crop_box(
            failed_action, img_w, img_h, profile=prof, half_size=crop_half_size
        )
        crop_dst = bundle_dir / "target_crop.png"
        crop_png(
            src_shot,
            (crop_box["x0"], crop_box["y0"], crop_box["x1"], crop_box["y1"]),
            crop_dst,
        )
        crop_rel = crop_dst.name

    age_sec, staleness_warning = evaluate_staleness(
        now_utc, shot_dt, threshold_sec=staleness_threshold_sec
    )

    # 4. 複製失敗步驟引用之預期模板圖（expected_template.png）
    thumb_name = failed_action.get("thumb") if isinstance(failed_action.get("thumb"), str) else None
    source_session = (
        str(wf_data.get("source_session"))
        if isinstance(wf_data.get("source_session"), str)
        else None
    )
    tpl_src = resolve_template_file(
        thumb_name,
        templates_dirs=templates_dirs,
        source_session=source_session,
        last_error_path=src_shot,
    )
    tpl_rel: str | None = None
    if tpl_src is not None and tpl_src.is_file():
        tpl_dst = bundle_dir / "expected_template.png"
        shutil.copy2(tpl_src, tpl_dst)
        tpl_rel = tpl_dst.name

    # 5. 推斷風險等級並輸出 bundle.json
    risk_level = infer_risk_level(failed_action)
    logs_tail = [str(line) for line in list(logs)[-LOG_TAIL_LINES:]]

    bundle: dict[str, Any] = {
        "schema_version": "1.0",
        "bundle_id": bundle_dir.name,
        "workflow": wf_name,
        "workflow_path": str(wf_path) if wf_path is not None else None,
        "step_idx": step_idx,
        "action": failed_action,
        "match_score": float(match_score) if match_score is not None else None,
        "last_error": last_error_msg,
        "risk_level": risk_level,
        "failure_time": _utc_iso(now_utc),
        "screenshot_time": _utc_iso(shot_dt) if shot_dt is not None else None,
        "screenshot_age_sec": age_sec,
        "staleness_warning": staleness_warning,
        "logs_tail": logs_tail,
        "source_image_size": source_size,
        "crop_box": crop_box,
        "profile_version": profile_ver,
        "artifacts": {
            "target_crop": crop_rel,
            "expected_template": tpl_rel,
            "expected_template_name": thumb_name,
            "full_screen_embedded": False,
        },
    }

    (bundle_dir / "bundle.json").write_text(
        json.dumps(bundle, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return bundle_dir, bundle


def _build_parser() -> argparse.ArgumentParser:
    """建立 handoff_bundle.py CLI 解析器。"""
    ap = argparse.ArgumentParser(
        prog="handoff_bundle.py",
        description="組裝 0-tokens 失敗救護包（PII 保護裁剪，不改寫原工作流 JSON）",
    )
    ap.add_argument("--workflow", required=True, help="工作流名稱或 JSON 路徑")
    ap.add_argument("--workflow-file", default=None, help="選填：明確指定工作流 JSON 路徑")
    ap.add_argument("--last-error", default=None, help="選填：last_error.png 截圖路徑")
    ap.add_argument("--out", default=str(DEFAULT_BUNDLE_BASE), help="救護包輸出根目錄（預設 handoff_bundle）")
    ap.add_argument("--step-idx", type=int, default=None, help="選填：失敗步驟索引（0-based）")
    ap.add_argument("--match-score", type=float, default=None, help="選填：模板匹配分數（0.0–1.0）")
    ap.add_argument("--error-msg", default=None, help="選填：引擎失敗錯誤訊息")
    ap.add_argument("--logs-file", default=None, help="選填：引擎日誌文字檔路徑（取尾 20 行）")
    ap.add_argument(
        "--templates-dir",
        action="append",
        default=[],
        help="選填：模板搜尋目錄（可重複指定）",
    )
    ap.add_argument("--profile", default=None, help="選填：coord_profile.json 路徑")
    ap.add_argument("--json", dest="as_json", action="store_true", help="輸出 JSON 格式摘要")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 主入口。"""
    args = _build_parser().parse_args(argv)
    logs: list[str] = []
    if args.logs_file:
        p = Path(args.logs_file)
        if p.is_file():
            logs = p.read_text(encoding="utf-8", errors="replace").splitlines()

    try:
        bundle_dir, bundle = build_handoff_bundle(
            workflow=args.workflow,
            last_error_png=args.last_error,
            out_base_dir=args.out,
            workflow_file=args.workflow_file,
            templates_dirs=args.templates_dir,
            step_idx=args.step_idx,
            match_score=args.match_score,
            last_error_msg=args.error_msg,
            logs=logs,
            profile=args.profile,
        )
        payload = {"ok": True, "bundle_dir": str(bundle_dir.resolve()), "bundle": bundle}
        if args.as_json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"已建立救護包：{bundle_dir.resolve()}")
            print(
                f"  workflow={bundle['workflow']} step_idx={bundle['step_idx']} "
                f"risk_level={bundle['risk_level']} staleness_warning={bundle['staleness_warning']}"
            )
        return 0
    except Exception as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"錯誤：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
