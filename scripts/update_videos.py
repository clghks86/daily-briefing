#!/usr/bin/env python3
"""데일리 브리핑 웹/PWA — 유튜브 최신 롱폼(8분 장마감 브리핑)·쇼츠를 videos.json 으로 만든다.

브라우저에서는 youtube.com/feeds/videos.xml 을 CORS 때문에 직접 읽을 수 없으므로,
이 스크립트가 채널 RSS 를 읽어 정적 videos.json 을 만들고 index.html 이 그것을 불러 쓴다.

  https://www.youtube.com/feeds/videos.xml?channel_id=UCFbzRm9Limc3Qz-Ux-EB3lg

실행
  python3 scripts/update_videos.py            # videos.json 갱신 (바뀐 게 없으면 그대로 둔다)
  python3 scripts/update_videos.py --dry-run  # 쓰지 않고 결과만 출력
  python3 scripts/update_videos.py --long 2 --shorts 3

2026-12-16 부터 영상 목록의 원본은 Supabase `briefing_videos` 이고, 맥미니 n8n 워크플로
`10 데일리 브리핑 영상 수집` 이 매일 10:00·19:10 KST 에 RSS 를 읽어 UPSERT 한다.
이 스크립트는 대시보드 폴백용 `videos.json` 을 수동으로 갱신할 때만 쓴다
(.github/workflows/update-videos.yml 의 schedule 은 꺼 두고 workflow_dispatch 만 남김).
YouTube RSS 는 데이터센터 IP 에서 503 을 간헐적으로 돌려주므로 여러 번 재시도한다.
끝내 받지 못하면 기존 videos.json 을 그대로 두고 경고만 남긴다(다음 실행에서 다시 시도).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

CHANNEL_ID = "UCFbzRm9Limc3Qz-Ux-EB3lg"          # @dailybriefingkr
CHANNEL_HANDLE = "@dailybriefingkr"
CHANNEL_NAME = "데일리 브리핑"
CHANNEL_URL = "https://www.youtube.com/@dailybriefingkr"
FEED_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}"
THUMB_URL = "https://i.ytimg.com/vi/{id}/hqdefault.jpg"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(ROOT, "videos.json")
KST = timezone(timedelta(hours=9))

NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 설명문의 "⏱ 길이: 약 8분 11초" / 제목의 "(8분)"
RE_LEN_DESC = re.compile(r"길이\s*[:：]?\s*약?\s*(\d{1,3})\s*분\s*(?:(\d{1,2})\s*초)?")
RE_LEN_TITLE = re.compile(r"\((\d{1,3})\s*분\)")


def log(msg: str) -> None:
    print(msg, flush=True)


def fetch_feed(attempts: int = 6, timeout: int = 20) -> str | None:
    """RSS 를 받아 온다. 503·타임아웃은 잠깐 쉬었다 다시 시도."""
    delay = 2.0
    for i in range(1, attempts + 1):
        req = urllib.request.Request(
            FEED_URL,
            headers={"User-Agent": UA, "Accept": "application/xml,text/xml,*/*"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                body = res.read().decode("utf-8", "replace")
            if body.lstrip().startswith("<?xml") and "<feed" in body:
                return body
            log(f"[warn] {i}/{attempts} RSS 응답이 XML 이 아님 ({len(body)} bytes)")
        except urllib.error.HTTPError as err:
            log(f"[warn] {i}/{attempts} HTTP {err.code}")
        except Exception as err:  # noqa: BLE001 - 네트워크 오류는 재시도로 흡수
            log(f"[warn] {i}/{attempts} {type(err).__name__}: {err}")
        if i < attempts:
            time.sleep(delay)
            delay = min(delay * 1.8, 20.0)
    return None


def minutes_from(desc: str | None, title: str) -> int | None:
    if desc:
        m = RE_LEN_DESC.search(desc)
        if m:
            return int(m.group(1))
    m = RE_LEN_TITLE.search(title or "")
    if m:
        return int(m.group(1))
    return None


def parse_entries(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    out: list[dict] = []
    for entry in root.findall("a:entry", NS):
        vid = (entry.findtext("yt:videoId", default="", namespaces=NS) or "").strip()
        title = (entry.findtext("a:title", default="", namespaces=NS) or "").strip()
        if not vid or not title:
            continue
        published = (entry.findtext("a:published", default="", namespaces=NS) or "").strip()
        link = ""
        for ln in entry.findall("a:link", NS):
            if ln.get("rel") == "alternate" and ln.get("href"):
                link = ln.get("href")
                break
        group = entry.find("media:group", NS)
        desc = ""
        if group is not None:
            desc = (group.findtext("media:description", default="", namespaces=NS) or "").strip()

        is_short = "/shorts/" in link or "#shorts" in title.lower()
        kind = "shorts" if is_short else "longform"
        url = f"https://www.youtube.com/shorts/{vid}" if is_short else f"https://www.youtube.com/watch?v={vid}"

        dt = None
        if published:
            try:  # RSS 는 ISO8601 (2026-12-09T00:42:48+00:00)
                dt = datetime.fromisoformat(published.replace("Z", "+00:00"))
            except ValueError:
                try:  # 혹시 RFC822 형식이면
                    dt = parsedate_to_datetime(published)
                except Exception:  # noqa: BLE001
                    dt = None
        if dt is not None and dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        published_kst = dt.astimezone(KST) if dt else None

        out.append({
            "id": vid,
            "title": title,
            "url": url,
            "thumbnail": THUMB_URL.format(id=vid),
            "kind": kind,
            "published": published_kst.isoformat(timespec="seconds") if published_kst else None,
            "date": published_kst.strftime("%Y-%m-%d") if published_kst else None,
            "duration_min": minutes_from(desc, title),
            "_sort": dt.timestamp() if dt else 0.0,
        })
    out.sort(key=lambda e: e["_sort"], reverse=True)
    return out


def build_payload(entries: list[dict], n_long: int, n_shorts: int) -> dict:
    longs = [e for e in entries if e["kind"] == "longform"][:n_long]
    shorts = [e for e in entries if e["kind"] == "shorts"][:n_shorts]
    for e in longs + shorts:
        e.pop("_sort", None)
    return {
        "channel": {
            "name": CHANNEL_NAME,
            "handle": CHANNEL_HANDLE,
            "id": CHANNEL_ID,
            "url": CHANNEL_URL,
        },
        "updated_at": datetime.now(KST).isoformat(timespec="seconds"),
        "longform": longs,
        "shorts": shorts,
    }


def same_content(a: dict, b: dict) -> bool:
    """updated_at 만 다른 경우는 같은 내용으로 본다(불필요한 커밋 방지)."""
    if not a or not b:
        return False
    ka = {k: v for k, v in a.items() if k != "updated_at"}
    kb = {k: v for k, v in b.items() if k != "updated_at"}
    return ka == kb


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--long", type=int, default=2, help="롱폼 개수 (기본 2)")
    ap.add_argument("--shorts", type=int, default=3, help="쇼츠 개수 (기본 3)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--strict", action="store_true", help="RSS 실패 시 종료코드 1")
    args = ap.parse_args()

    xml_text = fetch_feed()
    if xml_text is None:
        log("[error] YouTube RSS 를 받지 못했습니다. 기존 videos.json 을 유지합니다.")
        return 1 if args.strict else 0

    entries = parse_entries(xml_text)
    if not entries:
        log("[error] RSS 에서 영상을 찾지 못했습니다. 기존 videos.json 을 유지합니다.")
        return 1 if args.strict else 0

    payload = build_payload(entries, args.long, args.shorts)
    if not payload["longform"] and not payload["shorts"]:
        log("[error] 롱폼·쇼츠가 모두 비었습니다. 기존 videos.json 을 유지합니다.")
        return 1 if args.strict else 0

    old = None
    if os.path.exists(OUT_PATH):
        try:
            with open(OUT_PATH, encoding="utf-8") as f:
                old = json.load(f)
        except Exception:  # noqa: BLE001
            old = None

    log(f"[info] RSS {len(entries)}개 · 롱폼 {len(payload['longform'])} · 쇼츠 {len(payload['shorts'])}")
    for e in payload["longform"]:
        log(f"  [long] {e['date']} {e['duration_min'] or '-'}분 {e['id']} {e['title']}")
    for e in payload["shorts"]:
        log(f"  [short] {e['date']} {e['id']} {e['title']}")

    if same_content(old, payload):
        log("[info] 내용 변화 없음 — videos.json 을 쓰지 않습니다.")
        return 0

    if args.dry_run:
        log("[dry-run] " + json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    tmp = OUT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, OUT_PATH)
    log(f"[ok] {OUT_PATH} 갱신 완료")
    return 0


if __name__ == "__main__":
    sys.exit(main())
