#!/usr/bin/env python3
"""Firebase Hosting 배포 (REST API 직접 호출, npm/firebase-tools 불필요).

`main` 푸시 시 GitHub Actions(.github/workflows/deploy-firebase.yml)에서 실행된다.
firebase.json 의 hosting 설정(사이트·public·headers)을 그대로 버전 config 로 넘기고,
public 디렉터리의 파일을 gzip 으로 업로드한 뒤 FINALIZED + release 한다.

환경변수
  FIREBASE_SA_JSON        서비스 계정 JSON 문자열 (GitHub Secrets 에서 주입)
  FIREBASE_SA_JSON_PATH   또는 서비스 계정 JSON 파일 경로
  FIREBASE_PROJECT_ID     기본값 daily-briefing-284d5

사용 예(로컬)
  FIREBASE_SA_JSON_PATH=../key.json python3 scripts/deploy_hosting.py
"""
import base64
import fnmatch
import gzip
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HOSTING = "https://firebasehosting.googleapis.com/v1beta1"
SCOPE = "https://www.googleapis.com/auth/cloud-platform"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ── 인증 ────────────────────────────────────────────────────────────────
def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _token_with_google_auth(info: dict) -> str:
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_info(info, scopes=[SCOPE])
    creds.refresh(Request())
    return creds.token


def _token_with_cryptography(info: dict) -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT", "kid": info.get("private_key_id")}
    claims = {
        "iss": info["client_email"],
        "scope": SCOPE,
        "aud": info["token_uri"],
        "iat": now,
        "exp": now + 3600,
    }
    signing_input = (
        _b64u(json.dumps(header).encode()) + "." + _b64u(json.dumps(claims).encode())
    )
    key = serialization.load_pem_private_key(info["private_key"].encode(), password=None)
    signature = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
    assertion = signing_input + "." + _b64u(signature)

    body = urllib.parse.urlencode(
        {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion}
    ).encode()
    req = urllib.request.Request(
        info["token_uri"],
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)["access_token"]


def access_token(info: dict) -> str:
    try:
        return _token_with_google_auth(info)
    except ImportError:
        return _token_with_cryptography(info)


def service_account() -> dict:
    raw = os.environ.get("FIREBASE_SA_JSON")
    if raw:
        return json.loads(raw)
    path = os.environ.get("FIREBASE_SA_JSON_PATH")
    if path:
        with open(path) as f:
            return json.load(f)
    sys.exit("FIREBASE_SA_JSON 또는 FIREBASE_SA_JSON_PATH 환경변수가 필요합니다.")


# ── REST ────────────────────────────────────────────────────────────────
def call(method: str, url: str, token: str, body=None, raw=None, content_type="application/json"):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    headers = {"Authorization": "Bearer " + token}
    if data is not None:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=180) as resp:
        payload = resp.read()
        if not payload:
            return resp.status, {}
        try:
            return resp.status, json.loads(payload)
        except json.JSONDecodeError:
            return resp.status, {}


# ── 파일 수집 ────────────────────────────────────────────────────────────
def is_ignored(rel: str, patterns) -> bool:
    """firebase.json 의 hosting.ignore 패턴 중 흔히 쓰는 형태만 처리한다."""
    parts = rel.split("/")
    for pattern in patterns:
        if pattern.startswith("**/") and pattern.endswith("/**"):
            needle = pattern[3:-3]
            if any(seg == needle for seg in parts):
                return True
        elif pattern.startswith("**/"):
            if fnmatch.fnmatch(parts[-1], pattern[3:]) or any(
                fnmatch.fnmatch(seg, pattern[3:]) for seg in parts
            ):
                return True
        elif pattern.endswith("/**"):
            if rel == pattern[:-3] or rel.startswith(pattern[:-3] + "/"):
                return True
        elif fnmatch.fnmatch(rel, pattern):
            return True
    return False


def collect_files(public_dir: str, patterns) -> dict:
    out = {}
    for base, dirs, files in os.walk(public_dir):
        rel_base = os.path.relpath(base, public_dir).replace(os.sep, "/")
        rel_base = "" if rel_base == "." else rel_base + "/"
        dirs[:] = sorted(d for d in dirs if not is_ignored(rel_base + d, patterns))
        for name in sorted(files):
            rel = rel_base + name
            if is_ignored(rel, patterns):
                continue
            with open(os.path.join(base, name), "rb") as f:
                out["/" + rel] = f.read()
    return out


# ── 배포 ────────────────────────────────────────────────────────────────
def deploy():
    with open(os.path.join(ROOT, "firebase.json")) as f:
        hosting = json.load(f)["hosting"]
    if isinstance(hosting, list):
        sys.exit("firebase.json 의 hosting 이 배열입니다. 단일 사이트 설정만 지원합니다.")

    site = hosting["site"]
    public = os.path.join(ROOT, hosting.get("public", "."))
    patterns = hosting.get("ignore") or []
    config = {k: v for k, v in hosting.items() if k not in ("site", "public", "ignore")}

    info = service_account()
    token = access_token(info)
    project = os.environ.get("FIREBASE_PROJECT_ID") or info["project_id"]

    files = collect_files(public, patterns)
    payload = {p: gzip.compress(c, 9, mtime=0) for p, c in files.items()}
    hashes = {p: hashlib.sha256(g).hexdigest() for p, g in payload.items()}
    print(
        f"[{site}] 파일 {len(files)}개 · {sum(len(c) for c in files.values()) / 1e6:.2f} MB"
        f" → gzip {sum(len(g) for g in payload.values()) / 1e6:.2f} MB"
    )

    _, version = call("POST", f"{HOSTING}/sites/{site}/versions", token, body={"config": config})
    name = version["name"]
    print(f"[{site}] 버전 생성: {name}")

    _, pop = call("POST", f"{HOSTING}/{name}:populateFiles", token, body={"files": hashes})
    required = set(pop.get("uploadRequiredHashes") or [])
    by_hash = {h: payload[p] for p, h in hashes.items() if h in required}
    print(f"[{site}] 새로 업로드할 파일 {len(by_hash)}개 (나머지는 이미 호스팅에 있음)")
    for h, content in by_hash.items():
        call(
            "POST",
            f"{pop['uploadUrl']}/{h}",
            token,
            raw=content,
            content_type="application/octet-stream",
        )

    call("PATCH", f"{HOSTING}/{name}?update_mask=status", token, body={"status": "FINALIZED"})
    # Hosting release message 는 255자를 넘길 수 없다. 커밋 메시지 전문(여러 줄 가능)을
    # 그대로 보내면 400 이 나므로 첫 줄만, 200자까지만 보낸다.
    raw_msg = os.environ.get("DEPLOY_MESSAGE") or f"GitHub Actions {os.environ.get('GITHUB_SHA', '')[:7]}"
    release_msg = (str(raw_msg).strip().splitlines() or ["deploy"])[0][:200].strip() or "deploy"
    _, release = call(
        "POST",
        f"{HOSTING}/sites/{site}/releases?versionName={urllib.parse.quote(name, safe='')}",
        token,
        body={"message": release_msg},
    )
    print(f"[{site}] 배포 완료: {release.get('name')}")
    print(f"[{site}] 라이브: https://{site}.web.app")


if __name__ == "__main__":
    try:
        deploy()
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code} {e.url}\n{e.read().decode(errors='replace')[:2000]}")
