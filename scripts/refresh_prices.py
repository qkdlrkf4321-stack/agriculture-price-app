#!/usr/bin/env python3
"""매일 서울시 농수산물 경매가격 최근 15일 데이터를 수집·검증합니다."""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = ROOT / "prices_15days.json"
STATUS_FILE = ROOT / "price_update_status.json"
KST = dt.timezone(dt.timedelta(hours=9))
SERVICE = "foodAuctionItemPrice"
API_BASE = "http://openapi.seoul.go.kr:8088"
PAGE_SIZE = 1000
LOOKBACK_DAYS = 15
MAX_WORKERS = 3


def atomic_json_write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default
    except Exception:
        return default


def fetch_date(api_key: str, date_text: str) -> list[dict]:
    rows: list[dict] = []
    start = 1
    while True:
        url = (
            f"{API_BASE}/{api_key}/json/{SERVICE}/"
            f"{start}/{start + PAGE_SIZE - 1}/%20/{date_text}/"
        )
        response = requests.get(url, timeout=(8, 30))
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(f"{date_text}: JSON 응답 변환 실패") from exc

        block = payload.get(SERVICE)
        if not isinstance(block, dict):
            result = payload.get("RESULT", {})
            code = result.get("CODE", "") if isinstance(result, dict) else ""
            message = result.get("MESSAGE", str(result)) if isinstance(result, dict) else str(result)
            if code == "INFO-200":
                return rows
            raise RuntimeError(f"{date_text}: API 오류 [{code}] {message}")

        total = int(block.get("list_total_count", 0) or 0)
        batch = block.get("row", [])
        if isinstance(batch, dict):
            batch = [batch]
        rows.extend(batch or [])
        if not batch or start + PAGE_SIZE - 1 >= total:
            break
        start += PAGE_SIZE
    return rows


def row_key(row: dict) -> tuple:
    return (
        str(row.get("GET_DATE", "")).strip(),
        str(row.get("PUM_MN_A", "")).strip(),
        str(row.get("G_NAME_A", "")).strip(),
        str(row.get("UNIT_QTY", "")).strip(),
        str(row.get("U_NAME", "")).strip(),
        str(row.get("AV_P_A", "")).strip(),
        str(row.get("P_PS_GUBUN", "")).strip(),
    )


def main() -> int:
    now = dt.datetime.now(KST)
    api_key = os.environ.get("SEOUL_API_KEY", "").strip()
