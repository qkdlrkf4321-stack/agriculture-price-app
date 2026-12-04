#!/usr/bin/env python3
"""매일 서울시 농수산물 경매가격 최근 15일 데이터를 수집합니다."""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import os
import sys
import tempfile
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = ROOT / "prices_15days.json"
STATUS_FILE = ROOT / "price_update_status.json"
KST = dt.timezone(dt.timedelta(hours=9))
SERVICE = "foodAuctionItemPrice"
API_BASE = "http://openapi.seoul.go.kr:8088"
PAGE_SIZE = 1000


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
            # 해당 날짜 거래 자료가 없는 경우는 API 오류 코드로 반환될 수 있어 구분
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


def main() -> int:
    now = dt.datetime.now(KST)
    api_key = os.environ.get("SEOUL_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GitHub Actions Secret SEOUL_API_KEY가 설정되지 않았습니다.")

    dates = [(now.date() - dt.timedelta(days=i)).isoformat() for i in range(15)]
    results: dict[str, list[dict]] = {}
    errors: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {pool.submit(fetch_date, api_key, day): day for day in dates}
        for job in concurrent.futures.as_completed(jobs):
            day = jobs[job]
            try:
                results[day] = job.result()
            except Exception as exc:  # noqa: BLE001 - 날짜별 오류를 기록
                errors.append(f"{day}: {exc}")

    if errors:
        status = {
            "last_attempt": now.isoformat(),
            "message": f"수집 실패: {len(errors)}개 날짜 조회 오류",
            "diagnostic": "일부 날짜 조회에 실패하여 기존 가격 파일을 보존했습니다.",
            "errors": errors[:15],
        }
        atomic_json_write(STATUS_FILE, status)
        raise RuntimeError("\n".join(errors))

    rows = [row for day in dates for row in results.get(day, [])]
    cutoff = (now.date() - dt.timedelta(days=14)).isoformat()
    rows = [row for row in rows if str(row.get("GET_DATE", "")) >= cutoff]
    if not rows:
        raise RuntimeError("최근 15일 수집 결과가 0건입니다. 기존 가격 파일을 보존합니다.")

    # 원본 앱이 읽는 JSON 배열 형식을 그대로 유지합니다.
    atomic_json_write(DATA_FILE, rows)
    status = {
        "last_success": now.isoformat(),
        "last_attempt": now.isoformat(),
        "row_count": len(rows),
        "message": f"정상 수집 완료: {len(rows):,}건 / 15일 날짜 조회",
        "diagnostic": f"날짜별 조회 15일, 수집 {len(rows)}건, 오류 0건",
        "errors": [],
    }
    atomic_json_write(STATUS_FILE, status)
    print(status["message"])
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
