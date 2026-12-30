"""
MyDH LDPlayer 35-Zone Automated Parking Collector

Drives LDPlayer via ADB to iterate through all parking zones in the MyDH app
("전체 주차장 현황"), captures lossless 1080p PNG screenshots, crops clean map images,
counts empty spots via analyzer.py, and updates data/parking_status.json live.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

import analyzer

KST = timezone(timedelta(hours=9))
BASE_DIR = Path(__file__).resolve().parent
CAPTURES_DIR = BASE_DIR / "assets" / "captures"
DATA_DIR = BASE_DIR / "data"
COLLECTOR_STATUS_FILE = DATA_DIR / "collector_status.json"
RESUME_STATE_FILE = DATA_DIR / "resume_state.json"

DEFAULT_ADB_CANDIDATES = [
    str(Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk" / "platform-tools" / "adb.exe"),
    r"D:\LDPlayer\LDPlayer9\adb.exe",
    r"C:\LDPlayer\LDPlayer9\adb.exe",
    r"C:\LDPlayer\LDPlayer4.0\adb.exe",
    r"D:\LDPlayer\LDPlayer4.0\adb.exe",
]


def find_adb(explicit: Optional[str] = None) -> str:
    if explicit and Path(explicit).exists():
        return explicit
    for p in DEFAULT_ADB_CANDIDATES:
        if p and Path(p).exists():
            return p
    found = shutil.which("adb")
    if found:
        return found
    raise FileNotFoundError("adb.exe를 찾을 수 없습니다. --adb 옵션으로 경로를 지정해 주세요.")


def resolve_device(adb: str, requested: Optional[str] = None) -> str:
    """Resolve ADB target serial. In 'auto' mode, prefers a connected USB smartphone over emulators."""
    if requested and requested != "auto":
        return requested
    res = subprocess.run([adb, "devices"], capture_output=True, timeout=10)
    out = res.stdout.decode("utf-8", errors="replace")
    online: list[str] = []
    for line in out.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1] == "device":
            online.append(parts[0])
    if not online:
        raise RuntimeError("연결된 Android 기기(스마트폰 또는 에뮬레이터)가 없습니다.")
    # Prefer physical USB smartphone over emulator-*
    for serial in online:
        if not serial.startswith("emulator-"):
            return serial
    return online[0]


def adb_run(adb: str, device: str, *args: str, binary: bool = False, timeout: int = 15) -> bytes | str:
    cmd = [adb, "-s", device, *args]
    res = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ADB error ({' '.join(args)}): {err}")
    return res.stdout if binary else res.stdout.decode("utf-8", errors="replace")


def parse_bounds(bounds_str: str) -> tuple[int, int, int, int]:
    m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds_str)
    if not m:
        return (0, 0, 0, 0)
    return tuple(int(g) for g in m.groups())  # type: ignore[return-value]


def dump_ui_xml(adb: str, device: str, retries: int = 4) -> ET.Element:
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            # Single ADB call: dump compressed XML and stream it to stdout
            xml_bytes = adb_run(
                adb,
                device,
                "exec-out",
                "sh -c 'uiautomator dump --compressed /sdcard/mydh_ui.xml >/dev/null 2>&1 && cat /sdcard/mydh_ui.xml'",
                binary=True,
                timeout=15,
            )
            assert isinstance(xml_bytes, bytes)
            start = xml_bytes.find(b"<?xml")
            if start < 0:
                raise RuntimeError("UI XML 덤프 결과가 비어 있습니다.")
            if start > 0:
                xml_bytes = xml_bytes[start:]
            return ET.fromstring(xml_bytes.decode("utf-8", errors="replace"))
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(0.5 * attempt)
    raise RuntimeError(f"UI 덤프 실패 ({retries}회 재시도): {last_err}")


def capture_png(adb: str, device: str, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    png_bytes = adb_run(adb, device, "exec-out", "screencap", "-p", binary=True, timeout=15)
    assert isinstance(png_bytes, bytes)
    if not png_bytes.startswith(b"\x89PNG"):
        raise RuntimeError("캡처된 데이터가 유효한 PNG가 아닙니다.")
    out_path.write_bytes(png_bytes)


def tap(adb: str, device: str, x: int, y: int) -> None:
    adb_run(adb, device, "shell", "input", "tap", str(x), str(y))


def swipe(adb: str, device: str, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 350) -> None:
    adb_run(adb, device, "shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms))


def find_node_by_id(root: ET.Element, suffix: str) -> Optional[ET.Element]:
    for node in root.iter("node"):
        if node.attrib.get("resource-id", "").endswith(suffix):
            return node
    return None


def find_node_by_text(root: ET.Element, target_text: str) -> Optional[ET.Element]:
    """Match either `text` or `content-desc`, ignoring whitespace and letter case."""
    want = re.sub(r"\s+", "", target_text).lower()
    for node in root.iter("node"):
        t = re.sub(r"\s+", "", node.attrib.get("text", "")).lower()
        d = re.sub(r"\s+", "", node.attrib.get("content-desc", "")).lower()
        if t == want or d == want:
            return node
    return None


def is_mydh_foreground(root: ET.Element) -> bool:
    for node in root.iter("node"):
        if node.attrib.get("package", "") == "com.hdechome.mytheh":
            return True
    return False


def launch_mydh_app(adb: str, device: str) -> None:
    print("  [RECOVER] 마이디에이치 앱이 포그라운드에 없어 자동 실행합니다...")
    adb_run(adb, device, "shell", "monkey", "-p", "com.hdechome.mytheh", "-c", "android.intent.category.LAUNCHER", "1")
    time.sleep(5.0)


def get_dropdown_items(root: ET.Element) -> list[tuple[str, tuple[int, int, int, int], bool]]:
    items = []
    for node in root.iter("node"):
        if node.attrib.get("resource-id", "").endswith(":id/tv_item"):
            txt = node.attrib.get("text", "").strip()
            bnd = parse_bounds(node.attrib.get("bounds", ""))
            is_selected = node.attrib.get("selected", "false") == "true"
            # Only include rows with enough visible height to tap safely
            if txt and (bnd[3] - bnd[1]) >= 80:
                items.append((txt, bnd, is_selected))
    return items


def write_collector_status(status: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    status["updated_at"] = datetime.now(KST).isoformat(timespec="seconds")
    COLLECTOR_STATUS_FILE.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")


def update_status_incremental(zone_entries: dict[str, dict], ordered_zone_ids: list[str]) -> dict:
    """Write live parking_status.json incrementally as zones are collected."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now(KST).isoformat(timespec="seconds")

    # Merge discovered zones with any previously known zones
    existing_defs = [z["id"] for z in analyzer.load_zone_definitions()]
    merged_ids = list(ordered_zone_ids)
    for zid in existing_defs:
        if zid not in merged_ids:
            merged_ids.append(zid)

    results = []
    total_empty = 0
    active_zones = 0

    for zid in merged_ids:
        if zid in zone_entries:
            entry = zone_entries[zid]
            total_empty += entry["empty_count"]
            active_zones += 1
            results.append(entry)
        else:
            zmeta = analyzer.parse_zone_meta(zid)
            results.append(
                {
                    **zmeta,
                    "has_capture": False,
                    "map_url": None,
                    "capture_url": None,
                    "empty_count": 0,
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
        "total_capacity": analyzer.OFFICIAL_TOTAL_CAPACITY,
        "total_empty": total_empty,
        "zones": results,
    }
    analyzer.write_json_atomic(analyzer.STATUS_FILE, payload, make_backup=(active_zones >= 30))
    return payload


def open_dropdown(adb: str, device: str, dropdown_xy: tuple[int, int]) -> ET.Element:
    tap(adb, device, dropdown_xy[0], dropdown_xy[1])
    time.sleep(0.55)
    root = dump_ui_xml(adb, device)
    # Retry once if bottom sheet didn't open
    if not get_dropdown_items(root):
        tap(adb, device, dropdown_xy[0], dropdown_xy[1])
        time.sleep(0.7)
        root = dump_ui_xml(adb, device)
    return root


def _dropdown_swipe_coords(
    items: list[tuple[str, tuple[int, int, int, int], bool]],
) -> tuple[int, int, int]:
    """Compute resolution-independent (mid_x, top_y, bottom_y) from visible dropdown rows."""
    if items:
        first_bnd = items[0][1]
        last_bnd = items[-1][1]
        mid_x = (first_bnd[0] + first_bnd[2]) // 2
        top_y = (first_bnd[1] + first_bnd[3]) // 2
        bottom_y = (last_bnd[1] + last_bnd[3]) // 2
        if bottom_y > top_y + 100:
            return mid_x, top_y, bottom_y
    return 540, 1250, 1780


def tap_refresh_button(adb: str, device: str, root: Optional[ET.Element] = None) -> None:
    """Tap the top-right refresh button on '전체 주차장 현황' regardless of screen resolution."""
    if root is not None:
        for rid_suffix in (":id/iv_refresh", ":id/btn_refresh", ":id/iv_reload"):
            node = find_node_by_id(root, rid_suffix)
            if node is not None:
                rx, ry = _node_center(node)
                tap(adb, device, rx, ry)
                return
        # Fallback: find clickable top-right icon in header
        best = None
        for node in root.iter("node"):
            if node.attrib.get("clickable") == "true":
                x0, y0, x1, y1 = parse_bounds(node.attrib.get("bounds", ""))
                if x0 >= 750 and y1 <= 360 and (x1 - x0) <= 260 and (y1 - y0) <= 260:
                    best = ((x0 + x1) // 2, (y0 + y1) // 2)
        if best is not None:
            tap(adb, device, best[0], best[1])
            return
    tap(adb, device, 988, 160)


ZONE_GROUPS: list[tuple[str, tuple[str, ...]]] = [
    ("A_B1~A_B3", ("A_B1_", "A_B2_", "A_B3_")),
    ("A_B4~A_B6", ("A_B4_", "A_B5_", "A_B6_")),
    ("B_B1~B_B2", ("B_B1_", "B_B2_")),
    ("B_B3~B_B4", ("B_B3_", "B_B4_")),
]


def load_resume_group() -> int:
    if RESUME_STATE_FILE.exists():
        try:
            data = json.loads(RESUME_STATE_FILE.read_text(encoding="utf-8"))
            idx = data.get("next_group_idx", 0)
            if isinstance(idx, int) and 0 <= idx < len(ZONE_GROUPS):
                return idx
        except Exception:
            pass
    return 0


def save_resume_group(next_group_idx: int) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "next_group_idx": next_group_idx,
        "updated_at": datetime.now(KST).isoformat(timespec="seconds"),
    }
    analyzer.write_json_atomic(RESUME_STATE_FILE, payload, make_backup=False)


def scroll_dropdown_to_top(adb: str, device: str, dropdown_xy: tuple[int, int]) -> ET.Element:
    """Quickly scroll the bottom sheet RecyclerView to the very first item without dismissing the sheet."""
    root = dump_ui_xml(adb, device)
    items = get_dropdown_items(root)
    if not items:
        return open_dropdown(adb, device, dropdown_xy)
    if items[0][0] == "A_B1_1":
        return root

    # Burst 4 fast upward swipes inside RecyclerView before dumping XML (saves ~15s vs per-swipe dumps)
    mx, top_y, bot_y = _dropdown_swipe_coords(items)
    start_y = min(bot_y, top_y + 80)
    for _ in range(4):
        swipe(adb, device, mx, start_y, mx, bot_y - 20, 200)
        time.sleep(0.15)

    root = dump_ui_xml(adb, device)
    prev_first = None
    for _ in range(6):
        items = get_dropdown_items(root)
        if not items:
            # Sheet was dismissed by overscroll -> reopen and return
            return open_dropdown(adb, device, dropdown_xy)
        first = items[0][0]
        if first == "A_B1_1" or first == prev_first:
            return root
        prev_first = first
        mx, top_y, bot_y = _dropdown_swipe_coords(items)
        swipe(adb, device, mx, min(bot_y, top_y + 80), mx, bot_y - 20, 200)
        time.sleep(0.15)
        root = dump_ui_xml(adb, device)
    return root


def _node_center(node: ET.Element) -> tuple[int, int]:
    x0, y0, x1, y1 = parse_bounds(node.attrib.get("bounds", ""))
    return (x0 + x1) // 2, (y0 + y1) // 2


def recover_to_parking_overview(adb: str, device: str, force_reenter: bool = False) -> Optional[ET.Element]:
    """
    Auto-recover into the '전체 주차장 현황' screen (where `cl_floor` is visible).
    Handles the full MyDH navigation chain automatically:
      우리집 -> 조회 -> 내차 위치 -> PARKING -> 확대 버튼(iv_zoom) -> 전체 주차장 현황
    """
    for attempt in range(1, 8):
        root = dump_ui_xml(adb, device)

        # Case 0: If MyDH app crashed or closed to launcher, relaunch it automatically
        if not is_mydh_foreground(root):
            launch_mydh_app(adb, device)
            force_reenter = False
            continue

        # Dismiss popup dialogs with '확인' button (e.g., transient network error / load failure)
        ok_btn = find_node_by_text(root, "확인")
        if ok_btn is not None and find_node_by_id(root, ":id/cl_floor") is None:
            ox, oy = _node_center(ok_btn)
            print(f"  [RECOVER {attempt}/7] 팝업 '확인' 버튼 탭 ({ox}, {oy})...")
            tap(adb, device, ox, oy)
            time.sleep(1.2)
            force_reenter = False
            continue

        # Dismiss dropdown sheet if open
        if get_dropdown_items(root):
            adb_run(adb, device, "shell", "input", "keyevent", "4")
            time.sleep(0.6)
            root = dump_ui_xml(adb, device)

        if not force_reenter and find_node_by_id(root, ":id/cl_floor") is not None:
            return root

        # Case 1: On 'Parking' screen -> tap iv_zoom (확대 버튼)
        iv_zoom = find_node_by_id(root, ":id/iv_zoom")
        if iv_zoom is not None:
            zx, zy = _node_center(iv_zoom)
            print(f"  [RECOVER {attempt}/7] 확대 버튼(iv_zoom) 탭 ({zx}, {zy}) -> 전체 주차장 현황 진입...")
            tap(adb, device, zx, zy)
            time.sleep(2.5)
            root2 = dump_ui_xml(adb, device)
            if find_node_by_id(root2, ":id/cl_floor") is not None:
                return root2
            force_reenter = False
            continue

        # Case 2: On '조회 > 내차 위치' screen -> tap PARKING button
        parking_btn = find_node_by_text(root, "PARKING")
        if parking_btn is not None:
            px, py = _node_center(parking_btn)
            print(f"  [RECOVER {attempt}/7] PARKING 버튼 탭 ({px}, {py})...")
            tap(adb, device, px, py)
            time.sleep(2.2)
            force_reenter = False
            continue

        # Case 3: On '조회' tab (e.g. 택배 / 차량조회 / 세대현관) -> tap '내차 위치'
        mycar_tab = find_node_by_text(root, "내차 위치")
        if mycar_tab is not None:
            mx, my = _node_center(mycar_tab)
            print(f"  [RECOVER {attempt}/7] '내차 위치' 탭 클릭 ({mx}, {my})...")
            tap(adb, device, mx, my)
            time.sleep(1.5)
            force_reenter = False
            continue

        # Case 4: On '우리집' other sub-tab (스마트홈 / Hi-oT / H 헬퍼) -> tap '조회'
        inquiry_tab = find_node_by_text(root, "조회")
        if inquiry_tab is not None:
            ix, iy = _node_center(inquiry_tab)
            print(f"  [RECOVER {attempt}/7] '조회' 탭 클릭 ({ix}, {iy})...")
            tap(adb, device, ix, iy)
            time.sleep(1.4)
            force_reenter = False
            continue

        # Case 5: On another bottom tab (THE H / 단지생활 / 마이) -> tap '우리집'
        home_tab = find_node_by_text(root, "우리집")
        if home_tab is not None:
            hx, hy = _node_center(home_tab)
            print(f"  [RECOVER {attempt}/7] '우리집' 하단 탭 클릭 ({hx}, {hy})...")
            tap(adb, device, hx, hy)
            time.sleep(1.4)
            force_reenter = False
            continue

        # Case 6: Sub-screen with left back arrow (iv_back)
        iv_back = find_node_by_id(root, ":id/iv_back")
        if iv_back is not None:
            bx, by = _node_center(iv_back)
            print(f"  [RECOVER {attempt}/7] 좌측 화살표(iv_back) 탭 ({bx}, {by})...")
            tap(adb, device, bx, by)
            time.sleep(2.0)
            force_reenter = False
            continue

        # Fallback: log visible texts for diagnostics & press Android Back once
        vis_texts = [n.attrib.get("text", "").strip() for n in root.iter("node") if n.attrib.get("text", "").strip()]
        print(f"  [RECOVER {attempt}/7] 알 수 없는 화면(텍스트: {vis_texts[:8]}) -> 뒤로가기 시도")
        adb_run(adb, device, "shell", "input", "keyevent", "4")
        time.sleep(1.4)
        force_reenter = False

    return None


def reselect_zone_after_reenter(
    adb: str,
    device: str,
    dropdown_xy: tuple[int, int],
    target_zid: str,
    load_wait: float,
) -> bool:
    """
    When a zone shows 0 empty spots, press Back (iv_back) -> Expand (iv_zoom) to re-enter
    '전체 주차장 현황', then scroll the dropdown back to `target_zid` and select it.
    """
    print(f"     [BACK & RE-ENTER] {target_zid} 0자리 감지 -> 뒤로가기 후 재진입하여 다시 검색...")
    rec_root = recover_to_parking_overview(adb, device, force_reenter=True)
    if rec_root is None:
        return False

    r = open_dropdown(adb, device, dropdown_xy)
    for _ in range(15):
        items = get_dropdown_items(r)
        for zid, bnd, is_selected in items:
            if zid == target_zid:
                if is_selected:
                    adb_run(adb, device, "shell", "input", "keyevent", "4")
                    time.sleep(0.35)
                    tap_refresh_button(adb, device, dump_ui_xml(adb, device))
                else:
                    cx, cy = (bnd[0] + bnd[2]) // 2, (bnd[1] + bnd[3]) // 2
                    tap(adb, device, cx, cy)
                time.sleep(load_wait)
                return True
        prev_vis = [z for z, _, _ in items]
        mx, top_y, bot_y = _dropdown_swipe_coords(items)
        swipe(adb, device, mx, bot_y, mx, top_y, 220)
        time.sleep(0.2)
        r = dump_ui_xml(adb, device)
        if [z for z, _, _ in get_dropdown_items(r)] == prev_vis:
            break
    return False


def collect_once(
    adb: str,
    device: str,
    load_wait: float = 1.5,
    max_zones: Optional[int] = None,
    publish_each: bool = False,
) -> list[str]:
    print(f"[{datetime.now(KST).strftime('%H:%M:%S')}] 수집 사이클 시작 (device={device})")
    write_collector_status({"state": "running", "collected": 0, "current_zone": None, "message": "화면 확인 중..."})

    # 1. Inspect current screen; if not on '전체 주차장 현황', auto-recover via iv_back -> iv_zoom
    root = recover_to_parking_overview(adb, device, force_reenter=False)
    cl_floor = find_node_by_id(root, ":id/cl_floor") if root is not None else None
    if cl_floor is None:
        msg = "마이디에이치 앱의 '전체 주차장 현황' 화면 복구에 실패했습니다."
        write_collector_status({"state": "error", "collected": 0, "current_zone": None, "message": msg})
        raise RuntimeError(msg)

    fx0, fy0, fx1, fy1 = parse_bounds(cl_floor.attrib["bounds"])
    dropdown_xy = ((fx0 + fx1) // 2, (fy0 + fy1) // 2)

    # Load any existing analyzed entries (with backup fallback) so interrupts NEVER wipe prior data
    existing_entries: dict[str, dict] = {}
    prev = analyzer.load_status_safe()
    if prev:
        for z in prev.get("zones", []):
            if z.get("has_capture"):
                existing_entries[z["id"]] = z
    # Also backfill from assets/captures/ for any of the 35 zones missing from STATUS_FILE
    for zdef in analyzer.load_zone_definitions():
        zid = zdef["id"]
        if zid not in existing_entries:
            cap_fallback = CAPTURES_DIR / f"{zid}.png"
            if cap_fallback.exists():
                restored = analyzer.analyze_zone_image(zid, cap_fallback, save_map=False)
                if restored is not None:
                    existing_entries[zid] = restored

    all_35_ids = [z["id"] for z in analyzer.load_zone_definitions()]
    all_35_set = set(all_35_ids)
    ordered_ids: list[str] = []
    collected: set[str] = set()

    group_zones: list[list[str]] = [
        [z for z in all_35_ids if z.startswith(prefixes)] for _, prefixes in ZONE_GROUPS
    ]
    zone_to_group: dict[str, int] = {
        z: gi for gi, gz in enumerate(group_zones) for z in gz
    }
    published_groups: set[int] = set()

    # Resume from the start of the interrupted group (skipping already-published groups)
    resume_target_idx = 0
    if not max_zones:
        next_group = load_resume_group()
        if 0 < next_group < len(ZONE_GROUPS):
            for gi in range(next_group):
                collected.update(group_zones[gi])
                published_groups.add(gi)
            first_of_group = group_zones[next_group][0]
            resume_target_idx = all_35_ids.index(first_of_group)
            print(
                f"[RESUME] 중단 지점 그룹 {ZONE_GROUPS[next_group][0]} "
                f"처음({first_of_group})부터 이어서 스캔합니다."
            )

    # 2. Open dropdown; scroll to top only if starting fresh or if current view is past resume target
    root = open_dropdown(adb, device, dropdown_xy)
    if resume_target_idx == 0:
        root = scroll_dropdown_to_top(adb, device, dropdown_xy)
    else:
        cur_items = get_dropdown_items(root)
        if cur_items:
            first_vis = cur_items[0][0]
            if first_vis in all_35_ids and all_35_ids.index(first_vis) > resume_target_idx:
                root = scroll_dropdown_to_top(adb, device, dropdown_xy)
    stale_scrolls = 0
    consecutive_zeros = 0
    last_captured_zid: Optional[str] = None
    last_map_thumb = None

    empty_dropdown_retries = 0

    while True:
        items = get_dropdown_items(root)
        if not items:
            empty_dropdown_retries += 1
            if empty_dropdown_retries <= 3:
                print(f"  [RETRY {empty_dropdown_retries}/3] 드롭다운이 열리지 않아 다시 시도합니다...")
                recover_to_parking_overview(adb, device, force_reenter=False)
                root = open_dropdown(adb, device, dropdown_xy)
                continue
            print("  [WARN] 드롭다운을 열지 못해 이번 사이클을 중단합니다.")
            break
        empty_dropdown_retries = 0

        for zid, _, _ in items:
            if zid not in ordered_ids:
                ordered_ids.append(zid)

        # Pick first visible item not yet collected in this cycle
        next_target = None
        for zid, bnd, is_selected in items:
            if zid not in collected:
                next_target = (zid, bnd, is_selected)
                break

        if next_target is not None:
            stale_scrolls = 0
            zid, bnd, is_selected = next_target
            cx, cy = (bnd[0] + bnd[2]) // 2, (bnd[1] + bnd[3]) // 2
            print(f"  -> [{len(collected) + 1}] {zid} 선택 및 캡처 중...")
            write_collector_status(
                {
                    "state": "running",
                    "collected": len(collected),
                    "current_zone": zid,
                    "message": f"{zid} 캡처 중...",
                }
            )

            if is_selected:
                # Tapping an already-selected item doesn't dismiss the sheet; close it & tap refresh
                adb_run(adb, device, "shell", "input", "keyevent", "4")
                time.sleep(0.55)
                tap_refresh_button(adb, device, dump_ui_xml(adb, device))
                time.sleep(load_wait)
            else:
                tap(adb, device, cx, cy)
                time.sleep(load_wait)

            # Verify that the app actually switched to the intended zone before capturing!
            verify_root = dump_ui_xml(adb, device)
            tv_floor = find_node_by_id(verify_root, ":id/tv_floor")
            actual_zone = tv_floor.attrib.get("text", "").strip() if tv_floor is not None else ""
            if actual_zone != zid:
                print(f"     [WARN] 화면 불일치 (요청={zid}, 실제={actual_zone}) -> 건너뛰고 재시도")
                if get_dropdown_items(verify_root):
                    adb_run(adb, device, "shell", "input", "keyevent", "4")
                    time.sleep(0.4)
                root = open_dropdown(adb, device, dropdown_xy)
                continue

            # Capture with stale-image protection + 0-spot protection
            import cv2
            import numpy as np

            tmp_cap = CAPTURES_DIR / f"_tmp_{zid}.png"
            entry = None
            cur_thumb = None
            is_stale_same_map = False

            for img_try in range(1, 4):
                capture_png(adb, device, tmp_cap)
                cap_bgr = cv2.imread(str(tmp_cap))
                if cap_bgr is not None:
                    map_bgr, _ = analyzer.crop_map_from_capture(cap_bgr)
                    cur_thumb = cv2.resize(cv2.cvtColor(map_bgr, cv2.COLOR_BGR2GRAY), (64, 64))
                    if last_map_thumb is not None and last_captured_zid != zid:
                        diff = float(np.mean(np.abs(cur_thumb.astype(np.float32) - last_map_thumb.astype(np.float32))))
                        if diff < 2.5:
                            is_stale_same_map = True
                            if img_try < 3:
                                print(f"     [WAIT {img_try}/2] {zid} 도면 로딩 지연(이전 구역과 동일) -> 1.2초 대기 후 재캡처...")
                                time.sleep(1.2)
                                continue
                        else:
                            is_stale_same_map = False
                break

            if is_stale_same_map:
                print(f"     [SKIP] {zid} 도면이 직전 구역({last_captured_zid})과 동일하여 덮어쓰지 않고 건너뜁니다.")
                tmp_cap.unlink(missing_ok=True)
                collected.add(zid)
                root = open_dropdown(adb, device, dropdown_xy)
                continue

            entry = analyzer.analyze_zone_image(zid, tmp_cap, save_map=False)

            if entry is not None and entry["empty_count"] == 0:
                if reselect_zone_after_reenter(adb, device, dropdown_xy, zid, load_wait):
                    capture_png(adb, device, tmp_cap)
                    entry = analyzer.analyze_zone_image(zid, tmp_cap, save_map=False)

            if entry is not None and entry["empty_count"] == 0:
                consecutive_zeros += 1
                prev_entry = existing_entries.get(zid)
                if prev_entry and prev_entry.get("empty_count", 0) >= 5:
                    print(
                        f"     [SKIP] {zid} 여전히 0자리 -> 이전 정상 데이터 유지 "
                        f"(기존 {prev_entry['empty_count']}대)"
                    )
                else:
                    target_cap = CAPTURES_DIR / f"{zid}.png"
                    tmp_cap.replace(target_cap)
                    entry = analyzer.analyze_zone_image(zid, target_cap, save_map=True)
                    if entry is not None:
                        existing_entries[zid] = entry
                if consecutive_zeros >= 3:
                    msg = (
                        "마이디에이치 앱에서 3개 구역 연속 빈자리가 0으로 표시되어 "
                        "좌측 화살표 -> 확대 버튼으로 화면 재진입을 시도합니다."
                    )
                    print(f"  [ABORT & RE-ENTER] {msg}")
                    write_collector_status({"state": "error", "collected": len(collected), "message": msg})
                    tmp_cap.unlink(missing_ok=True)
                    recover_to_parking_overview(adb, device, force_reenter=True)
                    raise RuntimeError(msg)
            else:
                consecutive_zeros = 0
                if entry is not None:
                    target_cap = CAPTURES_DIR / f"{zid}.png"
                    tmp_cap.replace(target_cap)
                    saved_entry = analyzer.analyze_zone_image(zid, target_cap, save_map=True)
                    if saved_entry is not None:
                        existing_entries[zid] = saved_entry
                        last_captured_zid = zid
                        last_map_thumb = cur_thumb
                        print(f"     완료: 빈자리 {saved_entry['empty_count']} / {saved_entry['total_spots']}대")

            tmp_cap.unlink(missing_ok=True)
            collected.add(zid)
            update_status_incremental(existing_entries, all_35_ids)

            g_idx = zone_to_group.get(zid)
            if (
                not max_zones
                and g_idx is not None
                and g_idx not in published_groups
                and set(group_zones[g_idx]).issubset(collected)
            ):
                print(f"  [GROUP] {ZONE_GROUPS[g_idx][0]} 그룹 완료 -> 웹사이트 업데이트")
                if publish_each:
                    try:
                        import publisher
                        publisher.publish(sync_main=False)
                    except Exception as pub_exc:
                        print(f"     [WARN] 그룹 배포 중 오류 (수집 계속): {pub_exc}")
                published_groups.add(g_idx)
                save_resume_group(g_idx + 1 if g_idx + 1 < len(ZONE_GROUPS) else 0)

            if max_zones and len(collected) >= max_zones:
                print(f"최대 테스트 구역 수({max_zones}) 도달로 종료합니다.")
                break

            if all_35_set.issubset(collected):
                print("35개 전체 구역 캡처 완료 -> 추가 스크롤 없이 즉시 배포 단계로 이동합니다.")
                break

            # Re-open dropdown and inspect live UI XML for next zone
            root = open_dropdown(adb, device, dropdown_xy)
            continue

        # All visible items are collected -> scroll down ~55% of sheet height (240ms, 1-row overlap)
        prev_visible = [z for z, _, _ in items]
        mx, top_y, bot_y = _dropdown_swipe_coords(items)
        scroll_end_y = bot_y - max(160, int((bot_y - top_y) * 0.55))
        swipe(adb, device, mx, bot_y, mx, scroll_end_y, 240)
        time.sleep(0.05)
        root = dump_ui_xml(adb, device)
        after_visible = [z for z, _, _ in get_dropdown_items(root)]

        if not after_visible:
            # Bottom sheet accidentally closed during swipe -> reopen and retry scroll
            root = open_dropdown(adb, device, dropdown_xy)
            continue

        if after_visible == prev_visible:
            stale_scrolls += 1
            max_stale = 2 if len(collected) >= 34 else 5
            if stale_scrolls >= max_stale:
                # Reached the bottom of the dropdown list
                adb_run(adb, device, "shell", "input", "keyevent", "4")
                time.sleep(0.3)
                break
        else:
            stale_scrolls = 0

    # Final status update always preserves all 35 authoritative zones (with previous data for any missed zone)
    all_35_ids = [z["id"] for z in analyzer.load_zone_definitions()]
    update_status_incremental(existing_entries, all_35_ids)

    write_collector_status(
        {
            "state": "idle",
            "collected": len(collected),
            "total_discovered": len(ordered_ids),
            "current_zone": None,
            "message": f"수집 완료 ({len(collected)}개 구역)",
        }
    )
    print(f"[{datetime.now(KST).strftime('%H:%M:%S')}] 수집 완료: 총 {len(collected)}개 구역")
    if not max_zones:
        missed = [z for z in all_35_ids if z not in collected]
        if missed:
            print(f"  [WARN] 누락된 구역 ({len(missed)}개): {', '.join(missed)}")
    if not max_zones and all_35_set.issubset(collected):
        save_resume_group(0)
    if not max_zones and len(collected) < 30:
        raise RuntimeError(f"부분 수집 감지 ({len(collected)}/35개 구역) -> 배포 생략 후 재시도")

    # If the final group missed 1 zone and wasn't published yet, publish remaining updates once at cycle end
    if publish_each and not max_zones and len(published_groups) < len(ZONE_GROUPS):
        try:
            import publisher
            publisher.publish(sync_main=False)
        except Exception as pub_exc:
            print(f"  [WARN] 마무리 배포 중 오류: {pub_exc}")
        save_resume_group(0)

    return ordered_ids


def main() -> None:
    parser = argparse.ArgumentParser(description="MyDH LDPlayer 35-zone parking collector")
    parser.add_argument("--adb", default=None, help="Path to adb.exe")
    parser.add_argument("--device", default="auto", help="ADB device serial (default: auto, prefers USB phone)")
    parser.add_argument("--interval", type=int, default=0, help="Seconds to wait between full cycles (default: 0 = immediate)")
    parser.add_argument("--wait", type=float, default=1.5, help="Seconds to wait after tapping a zone (default: 1.5)")
    parser.add_argument("--once", action="store_true", help="Run one collection cycle and exit")
    parser.add_argument("--publish", action="store_true", help="Automatically publish to GitHub Pages after each zone")
    parser.add_argument("--max-zones", type=int, default=None, help="Limit number of zones (for quick testing)")
    args = parser.parse_args()

    adb = find_adb(args.adb)
    device = resolve_device(adb, args.device)
    print(f"Using ADB: {adb} (device={device})")

    if args.once:
        collect_once(adb, device, load_wait=args.wait, max_zones=args.max_zones, publish_each=args.publish)
        return

    while True:
        cycle_ok = False
        try:
            if args.publish:
                import publisher
                publisher.sync_latest_web_from_main()
            device = resolve_device(adb, args.device)
            collect_once(adb, device, load_wait=args.wait, max_zones=args.max_zones, publish_each=args.publish)
            cycle_ok = True
        except Exception as exc:
            print(f"[ERROR] 수집/배포 중 오류 발생 (배포 생략): {exc}")
            write_collector_status({"state": "error", "message": str(exc)})
        if args.interval > 0:
            print(f"다음 수집까지 {args.interval}초 대기...")
            time.sleep(args.interval)
        elif cycle_ok:
            print("배포 완료 -> 바로 다음 수집 사이클을 시작합니다.")
            time.sleep(2)
        else:
            print("오류로 이번 배포를 건너뛰었습니다 -> 5초 후 다음 수집 사이클을 재시도합니다.")
            time.sleep(5)


if __name__ == "__main__":
    main()
