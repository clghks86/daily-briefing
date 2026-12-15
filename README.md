# 데일리 브리핑 대시보드

매일 쌓이는 경제·암호화폐·금 브리핑(Supabase `daily_briefings`)을 한 화면에서 보는 정적 대시보드입니다.
빌드 도구 없이 `index.html` 한 파일로 동작하고, GitHub Pages에서 바로 서빙됩니다.

- 라이브: https://clghks86.github.io/daily-briefing/
- 저장소: https://github.com/clghks86/daily-briefing

## 화면 구성

| 영역 | 내용 |
| --- | --- |
| 날짜 선택 | DB에 실제로 있는 `briefing_date`만 버튼으로 나열. 오늘(한국시간) 브리핑이 있으면 오늘, 없으면 최신 날짜를 기본 선택 |
| 오늘의 요약 | `title` · `summary` · `details.as_of_kst` · `details.key_events` · `details.kr_market_note` |
| 핵심 지표 | 미국 증시(나스닥·S&P500·다우), 국내(코스피·코스닥), 금(국제 $/oz · KRX 원/g), 코인(BTC·ETH·XRP·SOL), 환율·금리(원/달러·미 10년물·김치프리미엄·USDT), 공포·탐욕 지수 |
| 추이 | Chart.js. `지수` / `금` / `코인` / `환율·금리` 탭. 가격대가 다른 자산은 첫 표시일=100으로 환산해 비교 |
| 주요 뉴스 | `details.news` 배열(`category`, `title`, `summary`, `source`, `url`)을 카드로 표시. 없는 날짜는 안내 문구 |
| 브리핑 전문 | `raw_markdown`을 marked + DOMPurify로 렌더. 표는 모바일에서 가로 스크롤 |
| 첨부 이미지 | `briefing_images`에 그 날짜 행이 있으면 자동으로 표시(현재 0건) |
| 영상 브리핑 | `@dailybriefingkr` 유튜브 최신 8분 롱포(2개)·숏츠(3개) 카드. 정적 `videos.json` 을 읽어 썸네일·배지·날짜를 표시하고 새 탭으로 연다. **메뉴·본문 모두 맨 마지막** |

등락률 색은 국내 관례를 따릅니다: **상승=빨강, 하락=파랑**.

## 데이터

### 유튜브 영상 (videos.json)

브라우저에서는 `youtube.com/feeds/videos.xml` 을 CORS 때문에 직접 읽을 수 없어, 저장소에 커밋된 `videos.json` 을 화면이 불러 쓴다.

- 수집: `python3 scripts/update_videos.py` — `@dailybriefingkr`(`UCFbzRm9Limc3Qz-Ux-EB3lg`) RSS를 읽어 링크가 `/shorts/` 이거나 제목에 `#Shorts` 가 있으면 숏츠, 아니면 롱폼으로 나누고 최신 롱폼 2개·숏츠 3개를 `videos.json` 에 쓴다. 내용이 그대로면 파일을 건드리지 않는다.
- 자동 갱신: `.github/workflows/update-videos.yml` 이 매일 09:50·19:10 KST(00:50·10:10 UTC)에 실행하고, 바뀐 게 있으면 커밋·푸시한 뒤 Firebase 배포와 Pages 빌드를 요청한다.
- 참고: 이 워크플로 파일은 Pickle GitHub App에 Workflows 권한이 없어 Pickle 쪽에서 바로 푸시할 수 없고, 맥미니 `gh`(사용자 계정)로 올렸다. 이후 수정도 같은 방식이 필요하다.

Supabase REST API를 publishable 키로 직접 조회합니다.

```
GET {SUPABASE_URL}/rest/v1/daily_briefings?select=*&order=briefing_date.desc
GET {SUPABASE_URL}/rest/v1/briefing_images?briefing_date=eq.{date}&order=sort_order.asc
```

`daily_briefings` 컬럼: `briefing_date, title, summary, us_dow, us_dow_chg, us_sp500, us_sp500_chg, us_nasdaq, us_nasdaq_chg, kr_kospi, kr_kospi_chg, kr_kosdaq, kr_kosdaq_chg, usd_krw, us_10y_yield, gold_intl_usd, gold_intl_chg, gold_krx_krw, gold_krx_chg, btc_usd, btc_krw, btc_chg, eth_usd, eth_krw, eth_chg, xrp_usd, xrp_krw, xrp_chg, usdt_usd, usdt_krw, sol_usd, sol_krw, sol_chg, kimchi_premium, fear_greed_index, details, raw_markdown`

`details`(jsonb)에서 화면이 읽는 키: `as_of_kst`, `key_events[]`, `kr_market_note`, `dxy`, `wti_usd`, `vix`, `gold_etf{ace_krx,ace_chg,tiger_krx,tiger_chg}`, `usd_krw_offshore_weekend`, `news[]`.

`briefing_images` 컬럼: `id, briefing_date, image_url, caption, sort_order`.

## 보안

- 프론트엔드에는 **publishable 키만** 들어 있습니다 (`sb_publishable_...`). 이 키는 공개되어도 되는 키이고, 실제 접근 제어는 Supabase의 RLS가 담당합니다.
- **secret key / service_role 키는 절대 이 저장소나 `index.html`에 넣지 않습니다.** 노출되면 모든 데이터에 접근할 수 있습니다.
- 저장소가 Public이므로 커밋 전에 키가 섞이지 않았는지 확인하세요: `grep -r "sb_secret" .`

## 배포

```bash
bash deploy.sh
```

`deploy.sh`가 하는 일: 계정 확인 → 저장소 존재 확인(없으면 안내 후 종료) → 커밋 → push → Pages 활성화(main / root) → 라이브 URL이 HTTP 200이 될 때까지 대기 → 로컬 파일과 서빙된 파일의 해시가 같은지 확인.

### Firebase Hosting 자동 배포

`main`에 푸시하면 GitHub Actions(`.github/workflows/deploy-firebase.yml`)가
`firebase.json` 설정대로 https://daily-briefing-284d5.web.app 에 자동 배포합니다(수동 실행도 가능).
서비스 계정 키는 저장소 시크릿 `FIREBASE_SERVICE_ACCOUNT` 에만 두고, 이 저장소는 Public이므로
절대 커밋하지 않습니다. `firebase.json`의 `ignore`로 `android/`(0.5.0 소스)와 `.github/` 는 배포 대상에서 제외합니다.

## PWA (홈 화면 앱)

- `manifest.webmanifest` · `sw.js` · `icons/`(apple-touch-icon 180, icon 192/512)로 구성되며, 모두 상대경로(`./...`)라 서브패스 `/daily-briefing/`에서도 그대로 동작합니다.
- iOS Safari에서 열고 **공유 → 홈 화면에 추가**를 하면 주소창 없는 전체 화면 앱으로 뜹니다(`apple-mobile-web-app-capable`, `black-translucent` + `env(safe-area-inset-*)` 여백).
- 서비스 워커는 HTML과 Supabase 응답을 캐시로 가두지 않습니다. 페이지는 네트워크 우선(오프라인일 때만 마지막 사본), 외부 출처 요청은 그대로 통과, 같은 출처 정적 파일만 캐시합니다. 그래서 매일 새 브리핑이 그대로 보입니다.

## 안드로이드 앱 안내 토스트

- 안드로이드 브라우저로 열면 화면 하단에 "데일리 브리핑 안드로이드 앱 출시" 토스트가 하나 뜨고(`#androidToast`), `앱 받기`를 누르면 Play 스토어(`com.clghks86.dailybriefing`)로 넘어갑니다.
- 노출 조건: UA에 `Android` 포함 + 홈 화면 앱(standalone) 아님 + 앱 내 WebView·인앱 브라우저(`; wv)`, `Version/x Chrome`, FBAN/FBAV, Instagram, KAKAOTALK, NAVER(inapp, Line) 아님. iOS·PC에서는 뜨지 않습니다.
- `✕`로 닫으면 `localStorage["db_android_toast_dismissed"]`에 시각을 남겨 **7일간** 다시 띄우지 않습니다. 스토어로 나가는 클릭은 토스트만 내리고 저장하지 않습니다.
- 문구는 `KO | EN` 사전의 `androidToast.*` 키를 그대로 씁니다. 관련 코드는 `index.html`의 `.andtoast` CSS · `#androidToast` 마크업 · 파일 끝 스크립트입니다.

## 로컬 수정

`index.html` 하나만 고치면 됩니다. CSS 변수는 파일 상단 `:root`에 모여 있습니다.
