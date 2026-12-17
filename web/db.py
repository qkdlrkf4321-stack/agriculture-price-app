"""Supabase 연결. 비밀키는 서버 환경변수에서만 읽고 브라우저로 보내지 않습니다."""
import os

import requests

_session = requests.Session()


def get_supabase_config():
    url = os.environ.get("SUPABASE_URL", "")
    secret = os.environ.get("SUPABASE_SECRET_KEY", "")
    return str(url).rstrip("/"), str(secret)


def supabase_ready():
    url, secret = get_supabase_config()
    return bool(url and secret)


def supabase_request(method, path="", *, params=None, payload=None, prefer=None, timeout=(5, 20)):
    url, secret = get_supabase_config()
    if not url or not secret:
        raise RuntimeError("Supabase 설정이 없습니다. SUPABASE_URL과 SUPABASE_SECRET_KEY를 등록하세요.")
    headers = {
        "apikey": secret,
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    response = _session.request(
        method,
        f"{url}/rest/v1/{path}",
        headers=headers,
        params=params,
        json=payload,
        timeout=timeout,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Supabase 요청 오류 ({response.status_code}): {response.text[:500]}")
    if not response.text.strip():
        return []
    try:
        return response.json()
    except ValueError:
        return []
