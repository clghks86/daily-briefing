#!/usr/bin/env python3
"""n8n `10 데일리 브리핑 영상 수집` 워크플로 JSON 빌더.

흐름: 매일 10:00·19:10 (Asia/Seoul)
      → @dailybriefingkr YouTube RSS(Atom) 요청
      → Code 노드에서 RSS 파싱·briefing_videos 행 생성
      → Supabase REST `briefing_videos` UPSERT (on_conflict=video_id)
      → 결과 요약

비밀값(SUPABASE_URL·SUPABASE_SECRET_KEY)은 워크플로 JSON 이 아니라 n8n 컨테이너 env 에서
$env 로 읽는다(n8n.env 에 추가, N8N_BLOCK_ENV_ACCESS_IN_NODE=false).
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "10-데일리-브리핑-영상-수집.json"

CODE_PARSE = r"""// @dailybriefingkr YouTube RSS(Atom) 원문을 Supabase briefing_videos 행으로 바꾼다.
// (scripts/update_videos.py 의 분류·날짜 규칙을 JS 로 옮긴 것)
const first = $input.first().json || {};
let xml = first.data;
if (typeof xml !== 'string') xml = first.body;
if (typeof xml !== 'string') xml = first.response;
if (xml && typeof xml === 'object') xml = JSON.stringify(xml);
if (typeof xml !== 'string' || !xml.includes('<entry')) {
  throw new Error('YouTube RSS 응답에서 <entry> 를 찾지 못했습니다 (' +
    (typeof xml === 'string' ? xml.length + ' bytes' : typeof xml) + ')');
}

function decode(s) {
  return String(s || '')
    .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1')
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&apos;/g, "'")
    .replace(/&#x([0-9a-fA-F]+);/g, (_, h) => String.fromCodePoint(parseInt(h, 16)))
    .replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(Number(n)))
    .replace(/&amp;/g, '&')
    .trim();
}

const entries = [];
const blocks = xml.split(/<entry(?:\s[^>]*)?>/).slice(1);
for (const body of blocks) {
  const vid = (body.match(/<yt:videoId>([^<]+)<\/yt:videoId>/) || [])[1];
  const title = decode((body.match(/<title[^>]*>([\s\S]*?)<\/title>/) || [])[1]);
  const published = (body.match(/<published>([^<]+)<\/published>/) || [])[1];
  const linkTag = (body.match(/<link[^>]*rel=["']alternate["'][^>]*>/) || [])[0] || '';
  const link = (linkTag.match(/href=["']([^"']+)["']/) || [])[1] || '';
  if (!vid || !title || !published) continue;
  if (isNaN(new Date(published).getTime())) continue;
  entries.push({ vid: vid.trim(), title, published: published.trim(), link });
}
if (!entries.length) throw new Error('RSS 에서 영상을 찾지 못했습니다');

function kstParts(iso) {
  const fmt = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Seoul', year: 'numeric', month: '2-digit', day: '2-digit'
  });
  const parts = {};
  for (const p of fmt.formatToParts(new Date(iso))) parts[p.type] = p.value;
  return parts;
}

// briefing_date: 쇼츠 제목의 YYYY-MM-DD → 롱폼 제목의 "M월 D일"(연도는 게시일 KST 기준) → 게시일 KST
function briefingDate(title, parts) {
  let m = title.match(/(20\d{2})-(\d{2})-(\d{2})/);
  if (m) return `${m[1]}-${m[2]}-${m[3]}`;
  m = title.match(/(\d{1,2})\s*월\s*(\d{1,2})\s*일/);
  if (m) {
    let year = Number(parts.year);
    const mm = String(m[1]).padStart(2, '0');
    if (parts.month === '01' && mm === '12') year -= 1;
    return `${year}-${mm}-${String(m[2]).padStart(2, '0')}`;
  }
  return `${parts.year}-${parts.month}-${parts.day}`;
}

const nowIso = new Date().toISOString();
const rows = entries.map((e) => {
  const isShort = e.link.includes('/shorts/') || /#shorts/i.test(e.title);
  const parts = kstParts(e.published);
  return {
    video_id: e.vid,
    kind: isShort ? 'shorts' : 'longform',
    title: e.title,
    url: isShort ? `https://www.youtube.com/shorts/${e.vid}` : `https://www.youtube.com/watch?v=${e.vid}`,
    thumbnail_url: `https://i.ytimg.com/vi/${e.vid}/hqdefault.jpg`,
    published_at: new Date(e.published).toISOString(),
    briefing_date: briefingDate(e.title, parts),
    updated_at: nowIso,
  };
});

return [{ json: { count: rows.length, rows } }];
"""

CODE_SUMMARY = r"""// Supabase UPSERT 응답(저장된 행들, return=representation)을 요약한다.
const rows = $input.all().map((i) => i.json).filter((r) => r && r.video_id);
const byKind = rows.reduce((a, r) => { a[r.kind] = (a[r.kind] || 0) + 1; return a; }, {});
const latest = rows.slice().sort((a, b) => String(b.published_at).localeCompare(String(a.published_at)))[0];
return [{
  json: {
    ok: true,
    upserted: rows.length,
    shorts: byKind.shorts || 0,
    longform: byKind.longform || 0,
    latest_video_id: latest ? latest.video_id : null,
    latest_title: latest ? latest.title : null,
    latest_briefing_date: latest ? latest.briefing_date : null,
  },
}];
"""

WORKFLOW = {
    "name": "10 데일리 브리핑 영상 수집",
    "active": True,
    "pinData": {},
    "settings": {
        "executionOrder": "v1",
        "executionTimeout": 300,
        "timezone": "Asia/Seoul",
    },
    "meta": {
        "description": (
            "매일 10:00·19:10 KST(쇼츠 09:55 / 롱폼 18:55 직후)에 @dailybriefingkr YouTube RSS 를 읽어 "
            "Supabase briefing_videos 에 video_id 기준 UPSERT 한다. 2026-12-16 GitHub Actions "
            "update-videos.yml 의 schedule 을 대신해 n8n 한 곳에서 관리한다. "
            "비밀값은 워크플로우 JSON 이 아니라 n8n 컨테이너 env($env.SUPABASE_URL, $env.SUPABASE_SECRET_KEY)에서 읽는다."
        )
    },
    "nodes": [
        {
            "parameters": {
                "rule": {
                    "interval": [
                        {"field": "cronExpression", "expression": "0 10 * * *"},
                        {"field": "cronExpression", "expression": "10 19 * * *"},
                    ]
                }
            },
            "id": "b1000000-0000-4000-8000-000000000001",
            "name": "매일 10:00·19:10 (KST)",
            "type": "n8n-nodes-base.scheduleTrigger",
            "typeVersion": 1.2,
            "position": [-460, 220],
        },
        {
            "parameters": {
                "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCFbzRm9Limc3Qz-Ux-EB3lg",
                "sendHeaders": True,
                "headerParameters": {
                    "parameters": [
                        {
                            "name": "User-Agent",
                            "value": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                        },
                        {"name": "Accept", "value": "application/xml,text/xml,*/*"},
                    ]
                },
                "options": {
                    "response": {"response": {"responseFormat": "text"}},
                    "timeout": 20000,
                },
            },
            "id": "b1000000-0000-4000-8000-000000000002",
            "name": "유튜브 RSS 요청",
            "type": "n8n-nodes-base.httpRequest",
            "typeVersion": 4.2,
            "position": [-240, 220],
        },
        {
            "parameters": {"jsCode": CODE_PARSE},
            "id": "b1000000-0000-4000-8000-000000000003",
            "name": "RSS 파싱 → briefing_videos 행",
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [-20, 220],
        },
        {
            "parameters": {
                "method": "POST",
                "url": "={{ $env.SUPABASE_URL }}/rest/v1/briefing_videos?on_conflict=video_id",
                "sendHeaders": True,
                "headerParameters": {
                    "parameters": [
                        {"name": "apikey", "value": "={{ $env.SUPABASE_SECRET_KEY }}"},
                        {"name": "Authorization", "value": "=Bearer {{ $env.SUPABASE_SECRET_KEY }}"},
                        {"name": "Prefer", "value": "resolution=merge-duplicates,return=representation"},
                    ]
                },
                "sendBody": True,
                "specifyBody": "json",
                "jsonBody": "={{ JSON.stringify($json.rows) }}",
                "options": {},
            },
            "id": "b1000000-0000-4000-8000-000000000004",
            "name": "Supabase UPSERT (briefing_videos)",
            "type": "n8n-nodes-base.httpRequest",
            "typeVersion": 4.2,
            "position": [200, 220],
        },
        {
            "parameters": {"jsCode": CODE_SUMMARY},
            "id": "b1000000-0000-4000-8000-000000000005",
            "name": "결과 요약",
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [420, 220],
        },
    ],
    "connections": {
        "매일 10:00·19:10 (KST)": {
            "main": [[{"node": "유튜브 RSS 요청", "type": "main", "index": 0}]]
        },
        "유튜브 RSS 요청": {
            "main": [[{"node": "RSS 파싱 → briefing_videos 행", "type": "main", "index": 0}]]
        },
        "RSS 파싱 → briefing_videos 행": {
            "main": [[{"node": "Supabase UPSERT (briefing_videos)", "type": "main", "index": 0}]]
        },
        "Supabase UPSERT (briefing_videos)": {
            "main": [[{"node": "결과 요약", "type": "main", "index": 0}]]
        },
    },
}


def main() -> None:
    OUT.write_text(json.dumps(WORKFLOW, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
