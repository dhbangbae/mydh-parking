"""
GitHub Pages Static Site Builder & Single-Commit Publisher

Builds a self-contained static bundle in `dist/` (HTML/CSS/JS + JSON + cropped map PNGs)
and force-pushes it as a single orphan commit to the `gh-pages` branch so repository
size never bloats even when updating every 10 minutes 24/7.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

import analyzer

KST = timezone(timedelta(hours=9))
BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
MAPS_DIR = BASE_DIR / "assets" / "maps"
WEBP_CACHE_DIR = BASE_DIR / "assets" / "maps_webp"
DIST_DIR = BASE_DIR / "dist"
CONFIG_FILE = BASE_DIR / "publish_config.json"


def load_publish_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"repo_url": "", "branch": "gh-pages"}


def save_publish_config(repo_url: str, branch: str = "gh-pages") -> None:
    cfg = {"repo_url": repo_url.strip(), "branch": branch.strip() or "gh-pages"}
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def _remove_readonly(func, path, _excinfo) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _safe_rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=_remove_readonly)


def build_static_site() -> Path:
    """Build static GitHub Pages bundle into `dist/`."""
    if not analyzer.STATUS_FILE.exists():
        analyzer.analyze_all_zones()

    _safe_rmtree(DIST_DIR)
    (DIST_DIR / "data").mkdir(parents=True, exist_ok=True)
    (DIST_DIR / "maps").mkdir(parents=True, exist_ok=True)

    # 1. Copy web UI assets (HTML, CSS, JS, logos/images) with automatic cache-busting query strings
    version_tag = datetime.now(KST).strftime("%Y%m%d%H%M%S")
    for src in WEB_DIR.iterdir():
        if src.is_file():
            if src.suffix == ".html":
                html = src.read_text(encoding="utf-8")
                html = html.replace('href="./styles.css"', f'href="./styles.css?v={version_tag}"')
                html = html.replace('src="./stats-config.js"', f'src="./stats-config.js?v={version_tag}"')
                html = html.replace('src="./app.js"', f'src="./app.js?v={version_tag}"')
                (DIST_DIR / src.name).write_text(html, encoding="utf-8")
            else:
                shutil.copy2(src, DIST_DIR / src.name)

    # Disable Jekyll processing on GitHub Pages for faster, cleaner deploys
    (DIST_DIR / ".nojekyll").write_text("", encoding="utf-8")

    # 2. Export cropped maps as crisp WebP (much smaller & faster for mobile visitors)
    #    and strip verbose debug fields from public parking_status.json
    from PIL import Image

    WEBP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    status = analyzer.load_status_safe() or analyzer.analyze_all_zones()
    copied_maps = 0
    for z in status.get("zones", []):
        z.pop("capture_url", None)
        z.pop("special_spots", None)
        z["spots"] = [
            {"id": s["id"], "x_pct": s["x_pct"], "y_pct": s["y_pct"], "kind": s.get("kind", "regular")}
            for s in z.get("spots", [])
        ]
        if z.get("has_capture"):
            map_src = MAPS_DIR / f"{z['id']}.png"
            if map_src.exists():
                webp_name = f"{z['id']}.webp"
                webp_cached = WEBP_CACHE_DIR / webp_name
                if (not webp_cached.exists()) or (map_src.stat().st_mtime > webp_cached.stat().st_mtime):
                    with Image.open(map_src) as im:
                        im.save(webp_cached, format="WEBP", quality=88, method=4)
                shutil.copy2(webp_cached, DIST_DIR / "maps" / webp_name)
                z["map_url"] = f"./maps/{webp_name}"
                copied_maps += 1
            else:
                z["map_url"] = None

    (DIST_DIR / "data" / "parking_status.json").write_text(
        json.dumps(status, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(
        f"[PUBLISH] 정적 번들 생성 완료: {DIST_DIR} "
        f"(도면 {copied_maps}개, 총 빈칸 {status.get('total_empty', 0)}대)"
    )
    return DIST_DIR


def _run_git(cwd: Path, *args: str) -> None:
    res = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 실패:\n{res.stderr.strip() or res.stdout.strip()}")


def sync_latest_web_from_main() -> None:
    """Pull latest UI/code from origin/main if clean, so another PC never overwrites new UI."""
    try:
        res = subprocess.run(
            ["git", "pull", "--ff-only", "origin", "main"],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode == 0 and res.stdout and "Already up to date" not in res.stdout:
            print(f"[SYNC] 최신 코드 자동 반영 완료:\n{res.stdout.strip()}")
    except Exception:
        pass


def publish(
    repo_url: Optional[str] = None,
    branch: Optional[str] = None,
    build_only: bool = False,
    sync_main: bool = True,
) -> None:
    if not build_only and sync_main:
        sync_latest_web_from_main()
    build_static_site()
    if build_only:
        return

    cfg = load_publish_config()
    target_repo = (repo_url or cfg.get("repo_url") or "").strip()
    target_branch = (branch or cfg.get("branch") or "gh-pages").strip()

    if not target_repo:
        raise RuntimeError(
            "GitHub 저장소 주소가 설정되지 않았습니다.\n"
            "먼저 아래 명령으로 저장소 주소를 등록해 주세요:\n"
            "  python publisher.py --setup https://github.com/<아이디>/<저장소>.git"
        )

    now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    print(f"[PUBLISH] GitHub Pages 배포 중... ({target_repo} -> {target_branch})")

    # Fresh single-commit repo inside dist/ so history never bloats
    _run_git(DIST_DIR, "init")
    _run_git(DIST_DIR, "checkout", "-B", target_branch)
    _run_git(DIST_DIR, "add", "-A")
    _run_git(DIST_DIR, "commit", "-m", f"Update parking status ({now_str})")
    _run_git(DIST_DIR, "remote", "add", "origin", target_repo)
    _run_git(DIST_DIR, "push", "-f", "origin", target_branch)

    # Clean up temporary .git inside dist/
    _safe_rmtree(DIST_DIR / ".git")

    print(f"[PUBLISH] 배포 완료! ({now_str})")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and publish MyDH parking dashboard to GitHub Pages")
    parser.add_argument("--setup", metavar="REPO_URL", help="Save GitHub repository URL and publish immediately")
    parser.add_argument("--branch", default="gh-pages", help="Target GitHub Pages branch (default: gh-pages)")
    parser.add_argument("--build-only", action="store_true", help="Build static bundle in dist/ without pushing")
    args = parser.parse_args()

    if args.setup:
        save_publish_config(args.setup, args.branch)
        print(f"[SETUP] 저장소 등록 완료: {args.setup} (branch={args.branch})")
        publish(repo_url=args.setup, branch=args.branch, build_only=args.build_only)
        return

    publish(branch=args.branch, build_only=args.build_only)


if __name__ == "__main__":
    main()
