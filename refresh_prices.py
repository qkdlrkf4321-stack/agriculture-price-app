"""GitHub Actions에서 하루 한 번 실행하는 가락시장 가격 수집기."""
import concurrent.futures
import datetime as dt
import json
import os
import sys
import tempfile
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "prices_15days.json"
STATUS_FILE = ROOT / "price_update_status.json"
SEOUL_TZ = dt.timezone(dt.timedelta(hours=9))
SERVICE = "foodAuctionItemPrice"
API_BASE = "http://openapi.seoul.go.kr:8088"
PAGE_SIZE = 1000
LOOKBACK_DAYS = 30


def atomic_json_write(path: Path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def fetch_one_date(api_key: str, date_text: str):
    rows = []
    start_index = 1
    while True:
        url = (
            f"{API_BASE}/{api_key}/json/{SERVICE}/"
            f"{start_index}/{start_index + PAGE_SIZE - 1}/%20/{date_text}/"
        )
        last_error = None
        for attempt in range(4):
            try:
                response = requests.get(
                    url, timeout=(8, 25),
                    headers={"Accept": "application/json", "User-Agent": "AgriculturePriceApp/1.0"},
                )
                response.raise_for_status()
                body = (response.text or "").strip()
                if not body:
                    raise ValueError("서울시 API가 빈 응답을 반환했습니다.")
                try:
                    payload = response.json()
                except (ValueError, json.JSONDecodeError) as exc:
                    raise ValueError(f"JSON이 아닌 응답입니다: {body[:160]!r}") from exc
                if not isinstance(payload, dict):
                    raise ValueError("예상하지 못한 API 응답 형식입니다.")
                block = payload.get(SERVICE)
                if not block:
                    result = payload.get("RESULT", {})
                    code = result.get("CODE", "") if isinstance(result, dict) else ""
                    message = result.get("MESSAGE", str(result)) if isinstance(result, dict) else str(result)
                    if code == "INFO-200":
                        return rows
                    raise RuntimeError(f"API 오류 [{code}] {date_text}: {message}")
                total = int(block.get("list_total_count", 0) or 0)
                batch = block.get("row", [])
                if isinstance(batch, dict):
                    batch = [batch]
                rows.extend(batch or [])
                if not batch or start_index + PAGE_SIZE - 1 >= total:
                    return rows
                start_index += PAGE_SIZE
                break
            except (requests.RequestException, ValueError, RuntimeError) as exc:
                last_error = exc
                if attempt < 3:
                    time.sleep((2, 4, 8)[attempt])
                else:
                    raise RuntimeError(f"{date_text} 조회 실패(4회 시도): {last_error}") from last_error
    return rows


def main():
    now = dt.datetime.now(SEOUL_TZ)
    api_key = os.environ.get("SEOUL_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GitHub Actions Secret SEOUL_API_KEY가 설정되지 않았습니다.")

    dates = [(now.date() - dt.timedelta(days=i)).isoformat() for i in range(LOOKBACK_DAYS)]
    rows, errors = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        future_map = {pool.submit(fetch_one_date, api_key, day): day for day in dates}
        for future in concurrent.futures.as_completed(future_map):
            day = future_map[future]
            try:
                rows.extend(future.result())
            except Exception as exc:
                errors.append(f"{day}: {exc}")

    # 조회 실패 날짜는 기존 파일의 같은 날짜 데이터를 유지합니다.
    failed_dates = {entry.split(":", 1)[0].strip() for entry in errors}
    if failed_dates and DATA_FILE.exists():
        try:
            old_rows_for_merge = json.loads(DATA_FILE.read_text(encoding="utf-8"))
            rows.extend(row for row in old_rows_for_merge
                        if str(row.get("GET_DATE", ""))[:10] in failed_dates)
        except Exception:
            pass

    valid_rows = []
    seen = set()
    for row in rows:
        raw_date = str(row.get("GET_DATE", "")).strip()
        try:
            parsed_date = dt.date.fromisoformat(raw_date[:10])
            price = float(str(row.get("AV_P_A", "0")).replace(",", "").strip() or 0)
        except (TypeError, ValueError):
            continue
        if price > 0:
            row["GET_DATE"] = parsed_date.isoformat()
            key = (row["GET_DATE"], str(row.get("PUM_NM", "")),
                   str(row.get("G_NAME_A", "")), str(row.get("U_NAME", "")),
                   str(row.get("UNIT_CD", "")), str(row.get("GRADE_CD", "")), price)
            if key not in seen:
                seen.add(key)
                valid_rows.append(row)

    if not valid_rows:
        raise RuntimeError("최근 30일 동안 유효한 가격 데이터가 없습니다. " + " | ".join(errors[:3]))

    latest = max(dt.date.fromisoformat(row["GET_DATE"]) for row in valid_rows)
    if DATA_FILE.exists():
        try:
            old_rows = json.loads(DATA_FILE.read_text(encoding="utf-8"))
            old_dates = [dt.date.fromisoformat(str(r.get("GET_DATE", ""))[:10]) for r in old_rows if r.get("GET_DATE")]
            old_latest = max(old_dates) if old_dates else None
        except Exception:
            old_latest = None
        if old_latest and latest < old_latest:
            raise RuntimeError(f"API 최신 경매일 {latest}이 기존 데이터 {old_latest}보다 오래되어 기존 파일을 보존했습니다.")

    valid_rows.sort(key=lambda r: (r.get("GET_DATE", ""), r.get("PUM_NM", "")))
    atomic_json_write(DATA_FILE, valid_rows)
    message = f"정상 수집: {len(valid_rows):,}건 / 최근 {LOOKBACK_DAYS}일 / 최신 경매일 {latest}"
    if errors:
        message += f" / 일부 날짜 오류 {len(errors)}건"
    status = {
        "last_success": now.isoformat(),
        "last_attempt": now.isoformat(),
        "row_count": len(valid_rows),
        "latest_auction_date": latest.isoformat(),
        "message": message,
        "diagnostic": f"날짜별 조회 {len(dates)}일, 수집 {len(valid_rows)}건, 최신 경매일 {latest}, 오류 {len(errors)}건",
        "errors": errors[:10],
        "source": "GitHub Actions scheduled workflow",
    }
    atomic_json_write(STATUS_FILE, status)
    print(message)
    if errors:
        print("일부 날짜 요청 오류:", *errors[:10], sep="\n- ")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        now = dt.datetime.now(SEOUL_TZ)
        try:
            previous = json.loads(STATUS_FILE.read_text(encoding="utf-8")) if STATUS_FILE.exists() else {}
        except Exception:
            previous = {}
        previous.update({"last_attempt": now.isoformat(), "message": str(exc), "diagnostic": str(exc)})
        atomic_json_write(STATUS_FILE, previous)
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
