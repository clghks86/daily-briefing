#!/usr/bin/env python3
"""데일리 브리핑 영상 목록을 Supabase `briefing_videos` 에 UPSERT 한다.

2026-12-16 부터 영상 목록의 원본은 Supabase 테이블 `briefing_videos` 이고,
맥미니 n8n 워크플로 `10 데일리 브리핑 영상 수집`(매일 10:00·19:10 KST)이
@dailybriefingkr YouTube RSS 를 읽어 같은 테이블에 UPSERT 한다.

이 스크립트는 그 초기 백필·수동 동기화용이다.
  1) 기존 `videos.json` 에 들어 있던 영상
  2) YouTube RSS(Atom)의 최신 영상 전부 (예: 오늘 공개된 쇼츠 GA6y5Eh73r0)
를 합쳐(같은 video_id 는 RSS 쪽을 우선) Supabase REST 로 upsert 한다.

사용
  python3 scripts/sync_videos_supabase.py --env ../../config/supabase.env --dry-run
  python3 scripts/sync_videos_supabase.py --env ../../config/supabase.env

환경변수 SUPABASE_URL / SUPABASE_SECRET_KEY 가 있으면 --env 없이도 된다.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import update_videos  # noqa: E402  (같은 디렉터리의 RSS 파서를 재사용)

TABLE = "briefing_videos"
KST = timezone(timedelta(hours=9))
RE_TITLE_ISO = re.compile(r"(20\d{2})-(\d{2})-(\d{2})")
RE_TITLE_KO_MD = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일")


def load_env(path: Path | None) -> dict[str, str]:
    env: dict[str, str] = {}
    if path and path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    for k in ("SUPABASE_URL", "SUPABASE_SECRET_KEY"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    if not env.get("SUPABASE_URL") or not env.get("SUPABASE_SECRET_KEY"):
        raise SystemExit("SUPABASE_URL / SUPABASE_SECRET_KEY 가 없습니다 (--env 또는 환경변수)")
    return env


def kst_date(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KST).strftime("%Y-%m-%d")


def briefing_date(title: str, published_iso: str | None) -> str:
    """제목의 날짜(쇼츠 `YYYY-MM-DD` · 롱폼 `M월 D일`) → 없으면 게시일(KST)."""
    m = RE_TITLE_ISO.search(title or "")
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = RE_TITLE_KO_MD.search(title or "")
    kst = kst_date(published_iso)
    if m and kst:
        year = int(kst[:4])
        month = int(m.group(1))
        if kst[5:7] == "01" and month == 12:
            year -= 1
        return f"{year:04d}-{month:02d}-{int(m.group(2)):02d}"
    return kst


def thumbnail_url(video_id: str, thumb: str | None = None) -> str:
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def row_from_entry(e: dict, now_iso: str) -> dict | None:
    vid = str(e.get("id") or e.get("video_id") or "").strip()
    kind = e.get("kind")
    if not vid or kind not in ("shorts", "longform"):
        return None
    title = str(e.get("title") or "").strip()
    published = e.get("published") or e.get("published_at")
    if not title or not published:
        return None
    try:
        dt = datetime.fromisoformat(str(published).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return {
        "video_id": vid,
        "kind": kind,
        "title": title,
        "url": e.get("url") or (
            f"https://www.youtube.com/shorts/{vid}" if kind == "shorts"
            else f"https://www.youtube.com/watch?v={vid}"
        ),
        "thumbnail_url": e.get("thumbnail") or e.get("thumbnail_url") or thumbnail_url(vid),
        "published_at": dt.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "briefing_date": briefing_date(title, str(published)),
        "updated_at": now_iso,
    }


def upsert(base_url: str, secret_key: str, rows: list[dict]) -> tuple[int, str]:
    url = f"{base_url.rstrip('/')}/rest/v1/{TABLE}?on_conflict=video_id"
    req = urllib.request.Request(
        url,
        data=json.dumps(rows, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "apikey": secret_key,
            "Authorization": f"Bearer {secret_key}",
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates,return=representation",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return res.status, res.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", "replace")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default=str(ROOT.parent / "config" / "supabase.env"))
    ap.add_argument("--videos-json", default=str(ROOT / "videos.json"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    env = load_env(Path(args.env))
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    rows: dict[str, dict] = {}
    videos_path = Path(args.videos_json)
    if videos_path.exists():
        old = json.loads(videos_path.read_text(encoding="utf-8"))
        for kind in ("longform", "shorts"):
            for e in old.get(kind) or []:
                r = row_from_entry(e, now_iso)
                if r:
                    rows[r["video_id"]] = r
        print(f"[videos.json] {len(rows)}건")

    xml_text = update_videos.fetch_feed()
    if xml_text is None:
        print("[error] YouTube RSS 를 받지 못했습니다.", file=sys.stderr)
        return 1
    entries = update_videos.parse_entries(xml_text)
    added = 0
    for e in entries:
        r = row_from_entry(e, now_iso)
        if r:
            if r["video_id"] not in rows:
                added += 1
            rows[r["video_id"]] = r
    print(f"[RSS] {len(entries)}건 (새 video_id {added}건) · 합계 {len(rows)}건")

    out = sorted(rows.values(), key=lambda r: r["published_at"], reverse=True)
    for r in out:
        print(f"  {r['published_at'][:10]} {r['kind']:8} {r['video_id']} [{r['briefing_date']}] {r['title']}")

    if args.dry_run:
        print("[dry-run] Supabase 에 쓰지 않았습니다.")
        return 0

    status, body = upsert(env["SUPABASE_URL"], env["SUPABASE_SECRET_KEY"], out)
    print(f"[supabase] HTTP {status}")
    if status not in (200, 201):
        print(body[:1000], file=sys.stderr)
        return 1
    saved = json.loads(body)
    print(f"[supabase] {len(saved)}행 upsert 완료")
    return 0


if __name__ == "__main__":
    sys.exit(main())
