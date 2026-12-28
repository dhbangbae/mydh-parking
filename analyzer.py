"""
MyDH Parking Lot Screenshot Cropper & Empty-Spot Analyzer

Crops clean parking floor-plan PNGs from MyDH LDPlayer/ADB screenshots
and detects empty parking spots (blue circular ring-dots) using OpenCV.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, asdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

KST = timezone(timedelta(hours=9))
BASE_DIR = Path(__file__).resolve().parent
CAPTURES_DIR = BASE_DIR / "assets" / "captures"
MAPS_DIR = BASE_DIR / "assets" / "maps"
DATA_DIR = BASE_DIR / "data"
DEBUG_DIR = BASE_DIR / "debug"
ZONES_LIST_FILE = DATA_DIR / "zones_list.json"
STATUS_FILE = DATA_DIR / "parking_status.json"
OFFICIAL_TOTAL_CAPACITY = 5557

# Exact building (동) mapping for all 35 zones (디에이치 방배 101동~129동)
ZONE_BUILDINGS: dict[str, list[str]] = {
    "A_B1_1": ["101동", "102동", "104동"],
    "A_B1_2": ["104동", "105동", "106동"],
    "A_B2_1": ["101동", "102동", "103동", "104동"],
    "A_B2_2": ["104동", "105동", "106동"],
    "A_B3_1": ["101동", "102동", "103동", "104동"],
    "A_B3_2": ["104동", "105동", "106동"],
    "A_B3_3": ["107동", "108동"],
    "A_B3_4": ["107동", "112동", "113동"],
    "A_B4_1": ["105동", "106동", "107동"],
    "A_B4_2": ["108동", "109동", "110동", "111동"],
    "A_B4_3": ["107동", "111동", "112동", "113동"],
    "A_B5_1": ["107동"],
    "A_B5_2": ["108동", "109동", "110동", "111동"],
    "A_B5_3": ["107동", "111동", "112동", "113동"],
    "A_B6_1": ["107동", "108동", "109동"],
    "A_B6_2": ["110동", "111동", "112동"],
    "A_B6_3": ["107동", "112동", "113동"],
    "B_B1_1": ["122동", "128동", "129동"],
    "B_B1_2": ["122동", "123동", "124동"],
    "B_B1_3": ["125동", "126동", "127동"],
    "B_B1_4": ["118동", "119동", "124동"],
    "B_B2_1": ["122동", "128동", "129동"],
    "B_B2_2": ["122동", "123동"],
    "B_B2_3": ["125동", "126동", "127동", "128동"],
    "B_B2_4": ["118동", "119동", "124동"],
    "B_B3_1": ["122동", "128동", "129동"],
    "B_B3_2": ["126동", "127동", "128동"],
    "B_B3_3": ["123동", "124동", "125동"],
    "B_B3_4": ["119동", "120동", "124동"],
    "B_B3_5": ["114동", "115동", "121동"],
    "B_B3_6": ["116동", "117동", "118동"],
    "B_B4_1": ["123동", "124동", "125동"],
    "B_B4_2": ["119동", "120동", "124동"],
    "B_B4_3": ["114동", "115동", "121동"],
    "B_B4_4": ["116동", "117동", "118동"],
}


@dataclass
class DetectedSpot:
    id: int
    x_pct: float
    y_pct: float
    raw_x: float
    raw_y: float
    kind: str  # "regular" (empty spot dot) or "special" (EV/disabled icon)
    area: int
    center_b: int


def _largest_contiguous_run(mask_1d: np.ndarray) -> tuple[int, int]:
    """Return (start, end_exclusive) of the longest True run in a 1D boolean array."""
    indices = np.where(mask_1d)[0]
    if len(indices) == 0:
        return 0, len(mask_1d)
    splits = np.where(np.diff(indices) > 1)[0] + 1
    runs = np.split(indices, splits)
    longest = max(runs, key=len)
    return int(longest[0]), int(longest[-1]) + 1


def crop_map_from_capture(img_bgr: np.ndarray) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    """
    Extract the white+teal parking floor-plan rectangle from a MyDH app screenshot,
    excluding top header/dropdown bars and any right-side emulator toolbar.
    """
    h, w = img_bgr.shape[:2]
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)

    # Ignore top 25% (status bar, header, dropdown box) and optional right toolbar
    inner_w = int(w * 0.90)
    non_dark_row_frac = (gray[:, :inner_w] > 80).mean(axis=1)
    valid_rows = non_dark_row_frac > 0.35
    valid_rows[: int(h * 0.24)] = False
    y0, y1 = _largest_contiguous_run(valid_rows)

    band_gray = gray[y0:y1, :]
    non_dark_col_frac = (band_gray > 80).mean(axis=0)
    x0, x1 = _largest_contiguous_run(non_dark_col_frac > 0.35)

    return img_bgr[y0:y1, x0:x1], (x0, y0, x1 - x0, y1 - y0)


def _build_hatch_mask(map_bgr: np.ndarray, hsv: np.ndarray) -> np.ndarray:
    """
    Detect diagonal checkerboard safety strips that uniquely border disabled parking stalls.
    """
    gray = cv2.cvtColor(map_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    dx1 = np.abs(gray[:, 1:] - gray[:, :-1])
    dy1 = np.abs(gray[1:, :] - gray[:-1, :])
    chk = ((dx1[:-1, :] > 18) & (dx1[:-1, :] < 110) & (dy1[:, :-1] > 18) & (dy1[:, :-1] < 110)).astype(np.float32)
    neutral = (hsv[:-1, :-1, 1] < 35).astype(np.float32)
    chk_sum = cv2.boxFilter(chk * neutral, -1, (11, 11), normalize=False)
    return (chk_sum >= 32).astype(np.uint8)


def _is_disabled_in_stall(
    gray: np.ndarray,
    hatch_mask: np.ndarray,
    hatch_near: np.ndarray,
    rx: int,
    ry: int,
    scale: float,
) -> bool:
    """
    Check if a blue dot belongs to a disabled stall by raycasting in 8 directions
    within the same stall rectangle (stopping at solid gray stall border walls).
    """
    mh, mw = gray.shape
    max_step = max(12, int(round(26 * scale)))
    dot_r = max(5, int(round(7 * scale)))
    dirs = (
        (1.0, 0.0),
        (-1.0, 0.0),
        (0.0, 1.0),
        (0.0, -1.0),
        (0.707, 0.707),
        (-0.707, 0.707),
        (0.707, -0.707),
        (-0.707, -0.707),
    )
    for dx, dy in dirs:
        for step in range(2, max_step + 1):
            px = int(round(rx + dx * step))
            py = int(round(ry + dy * step))
            if px < 0 or px >= mw - 1 or py < 0 or py >= mh - 1:
                break
            if hatch_mask[py, px]:
                return True
            if step > dot_r and not hatch_near[py, px] and gray[py, px] < 208:
                break
    return False


def detect_blue_spots(map_bgr: np.ndarray) -> tuple[list[DetectedSpot], list[DetectedSpot], dict]:
    """
    Detect empty parking spots (blue circular ring-dots) in a cropped map image.
    Classifies disabled stalls (`kind='disabled'`) via same-stall hatched safety strips.
    """
    mh, mw = map_bgr.shape[:2]
    gray = cv2.cvtColor(map_bgr, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(map_bgr, cv2.COLOR_BGR2HSV)
    hatch_mask = _build_hatch_mask(map_bgr, hsv)
    hatch_near = cv2.dilate(hatch_mask, np.ones((5, 5), np.uint8))

    # Blue empty-space dots sit in H=100..135, cleanly separated from teal building blocks (H~94)
    # and gray occupied-stall icons (low saturation S<35).
    blue_mask = cv2.inRange(hsv, (100, 45, 50), (135, 255, 235))
    num_labels, _, stats, centroids = cv2.connectedComponentsWithStats(blue_mask)

    # Scale-adaptive thresholds referenced to 1080px wide PNG map
    scale = mw / 1080.0
    min_dim = max(3, int(round(6.5 * scale)))
    max_dim = max(10, int(round(16.0 * scale)))
    min_area = max(6, int(round(28 * scale * scale)))
    max_area = max(35, int(round(160 * scale * scale)))

    spots: list[DetectedSpot] = []

    for i in range(1, num_labels):
        _, _, bw_c, bh_c, area = stats[i]
        if area < min_area or area > max_area:
            continue
        if bw_c < min_dim or bw_c > max_dim or bh_c < min_dim or bh_c > max_dim:
            continue

        aspect = bw_c / max(bh_c, 1)
        if aspect < 0.60 or aspect > 1.65:
            continue

        rx, ry = float(centroids[i][0]), float(centroids[i][1])
        icx = min(mw - 1, max(0, int(round(rx))))
        icy = min(mh - 1, max(0, int(round(ry))))
        center_b = int(map_bgr[icy, icx, 0])
        kind = "disabled" if _is_disabled_in_stall(gray, hatch_mask, hatch_near, icx, icy, scale) else "regular"

        spots.append(
            DetectedSpot(
                id=0,
                x_pct=round(rx / mw, 5),
                y_pct=round(ry / mh, 5),
                raw_x=round(rx, 1),
                raw_y=round(ry, 1),
                kind=kind,
                area=int(area),
                center_b=center_b,
            )
        )

    spots.sort(key=lambda s: (round(s.y_pct, 2), s.x_pct))
    for idx, s in enumerate(spots, start=1):
        s.id = idx

    meta = {
        "map_size": [mw, mh],
        "mode": "cropped_screenshot",
    }
    return spots, [], meta


def format_buildings_label(buildings: list[str]) -> str:
    if not buildings:
        return ""
    nums = [b.replace("동", "") for b in buildings]
    return f"{'·'.join(nums)}동"


def parse_zone_meta(zone_id: str) -> dict:
    """Parse zone code like 'A_B1_1' or 'B_B4_2' into block, floor, section, buildings, label."""
    buildings = ZONE_BUILDINGS.get(zone_id, [])
    b_label = format_buildings_label(buildings)
    m = re.match(r"^([A-Z])_(B\d+|F\d+|\d+F)(?:_(\d+))?(.*)$", zone_id.strip(), re.IGNORECASE)
    if m:
        block = m.group(1).upper()
        floor = m.group(2).upper()
        sec = int(m.group(3)) if m.group(3) else 1
        suffix = m.group(4) or ""
        label = f"{block}블록 {floor} {sec}구역{suffix}"
        return {
            "id": zone_id,
            "block": block,
            "floor": floor,
            "section": sec,
            "buildings": buildings,
            "buildings_label": b_label,
            "label": label,
        }
    return {
        "id": zone_id,
        "block": zone_id[:1].upper() if zone_id else "?",
        "floor": "ETC",
        "section": 1,
        "buildings": buildings,
        "buildings_label": b_label,
        "label": zone_id,
    }


def load_zone_definitions() -> list[dict]:
    """Always return the authoritative 35-zone configuration so partial scans never drop a zone."""
    return [parse_zone_meta(zid) for zid in ZONE_BUILDINGS.keys()]


def write_json_atomic(path: Path, payload: dict, make_backup: bool = False) -> None:
    """Atomically write JSON via temp file + replace so interrupts never corrupt or wipe data."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    if make_backup:
        bak = path.with_name(path.stem + ".backup" + path.suffix)
        bak_tmp = path.with_name(path.stem + ".backup.tmp")
        bak_tmp.write_text(text, encoding="utf-8")
        bak_tmp.replace(bak)


def load_status_safe() -> Optional[dict]:
    """Load parking_status.json, falling back to parking_status.backup.json if corrupted."""
    for candidate in (STATUS_FILE, STATUS_FILE.with_name(STATUS_FILE.stem + ".backup" + STATUS_FILE.suffix)):
        if candidate.exists():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("zones"):
                    return data
            except Exception:
                continue
    return None


def _find_image(directory: Path, stem: str) -> Optional[Path]:
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        candidate = directory / f"{stem}{ext}"
        if candidate.exists():
            return candidate
    return None


def count_total_stalls(map_bgr: np.ndarray) -> int:
    """
    Automatically count total parking stalls (empty + occupied) on a cropped floor plan
    by detecting enclosed rectangular stall interiors bordered by gray stall lines.
    Uses adaptive background white percentile so it works even on slightly dimmed frames.
    """
    gray = cv2.cvtColor(map_bgr, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(map_bgr, cv2.COLOR_BGR2HSV)

    teal = cv2.inRange(hsv, (80, 60, 80), (105, 255, 255))
    blue = cv2.inRange(hsv, (100, 45, 50), (135, 255, 235))

    non_teal = gray[teal == 0]
    if non_teal.size == 0:
        return 0
    bg_white = float(np.percentile(non_teal, 90))
    thresh = max(120.0, bg_white - 25.0)

    interior = ((gray >= thresh) | (blue > 0)) & (teal == 0)
    interior_u8 = interior.astype(np.uint8) * 255

    num, _, stats, _ = cv2.connectedComponentsWithStats(interior_u8, connectivity=4)
    cands = []
    for i in range(1, num):
        _, _, bw, bh, area = stats[i]
        if bw < 10 or bh < 10 or bw > 140 or bh > 140:
            continue
        if area < 120 or area > 6000:
            continue
        long_s, short_s = max(bw, bh), min(bw, bh)
        ratio = long_s / max(short_s, 1)
        if not (1.15 <= ratio <= 3.2):
            continue
        if area / (bw * bh) < 0.45:
            continue
        cands.append((long_s, short_s))

    if not cands:
        return 0

    med_short = float(np.median([c[1] for c in cands]))
    med_long = float(np.median([c[0] for c in cands]))
    stalls = [
        c
        for c in cands
        if (0.55 * med_short <= c[1] <= 1.75 * med_short)
        and (0.55 * med_long <= c[0] <= 1.65 * med_long)
    ]
    return len(stalls)


def analyze_zone_image(
    zone_id: str,
    cap_path: Path,
    save_map: bool = True,
    stage_map: bool = False,
) -> Optional[dict]:
    """Crop a single zone's screenshot into assets/maps/{zone_id}.png and analyze empty & total spots."""
    MAPS_DIR.mkdir(parents=True, exist_ok=True)
    cap_bgr = cv2.imread(str(cap_path))
    if cap_bgr is None:
        return None

    map_bgr, crop_box = crop_map_from_capture(cap_bgr)
    map_out = MAPS_DIR / f"{zone_id}.png"
    if stage_map:
        map_staged = MAPS_DIR / f"._staged_{zone_id}.png"
        cv2.imwrite(str(map_staged), map_bgr)
    elif save_map:
        map_tmp = MAPS_DIR / f"._tmp_{zone_id}.png"
        cv2.imwrite(str(map_tmp), map_bgr)
        map_tmp.replace(map_out)

    regular_spots, special_spots, meta = detect_blue_spots(map_bgr)
    empty_count = len(regular_spots)
    total_spots = max(count_total_stalls(map_bgr), empty_count)
    now_iso = datetime.now(KST).isoformat(timespec="seconds")

    zmeta = parse_zone_meta(zone_id)
    return {
        **zmeta,
        "has_capture": True,
        "map_url": f"/assets/maps/{map_out.name}",
        "capture_url": f"/assets/captures/{zone_id}.png",
        "total_spots": total_spots,
        "empty_count": empty_count,
        "occupied_count": max(0, total_spots - empty_count),
        "special_icon_count": len(special_spots),
        "spots": [asdict(s) for s in regular_spots],
        "special_spots": [asdict(s) for s in special_spots],
        "updated_at": now_iso,
        "meta": {**meta, "crop_box": list(crop_box)},
    }


def analyze_all_zones() -> dict:
    """Analyze all zones in zones_list.json (or captures dir) and write parking_status.json."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MAPS_DIR.mkdir(parents=True, exist_ok=True)

    zones_meta = load_zone_definitions()
    now_iso = datetime.now(KST).isoformat(timespec="seconds")

    results = []
    total_empty = 0
    total_capacity = 0
    active_zones = 0

    for z in zones_meta:
        zid = z["id"]
        cap_path = _find_image(CAPTURES_DIR, zid)
        if cap_path is not None:
            entry = analyze_zone_image(zid, cap_path)
            if entry is not None:
                total_empty += entry["empty_count"]
                total_capacity += entry["total_spots"]
                active_zones += 1
                results.append(entry)
                continue

        results.append(
            {
                **z,
                "has_capture": False,
                "map_url": None,
                "capture_url": None,
                "total_spots": 0,
                "empty_count": 0,
                "occupied_count": 0,
                "special_icon_count": 0,
                "spots": [],
                "special_spots": [],
                "updated_at": None,
                "meta": {},
            }
        )

    payload = {
        "updated_at": now_iso,
        "total_zones": len(results),
        "active_zones": active_zones,
        "total_capacity": OFFICIAL_TOTAL_CAPACITY,
        "total_empty": total_empty,
        "zones": results,
    }
    write_json_atomic(STATUS_FILE, payload, make_backup=True)
    return payload


if __name__ == "__main__":
    data = analyze_all_zones()
    print(
        f"Analyzed {data['active_zones']}/{data['total_zones']} active zones "
        f"(empty: {data['total_empty']} / total: {data['total_capacity']})."
    )
    for z in data["zones"]:
        if z["has_capture"]:
            print(f"  {z['id']}: {z['empty_count']} / {z['total_spots']} empty")
