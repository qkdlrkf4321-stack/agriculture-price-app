import json
import os
import time
from pathlib import Path
from datetime import datetime, timedelta

import requests


# =========================================================
# 서울시 농산물 시세 API
# =========================================================

API_KEY = os.environ.get("SEOUL_API_KEY", "").strip()
BASE_URL = "http://openapi.seoul.go.kr:8088"

TARGET_ITEMS = [
    "양파", "대파", "마늘", "감자", "당근",
    "배추", "무", "양배추", "오이",
    "애호박", "시금치", "상추", "깻잎",
    "부추", "열무", "얼갈이", "브로콜리",
    "피망", "파프리카", "토마토",
]

DATA_FILE = Path(__file__).with_name("prices_15days.json")
ALERT_FILE = Path(__file__).with_name("price_alerts.json")
TRIGGERED_FILE = Path(__file__).with_name("triggered_alerts.json")


def load_json(path, default):
    if not path.exists():
        return default

    try:
        return json.loads(
            path.read_text(encoding="utf-8")
        )
    except Exception:
        return default


def save_json(path, data):
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )
    temp_path.replace(path)


def request_price(item, auction_date):
    """특정 품목/경매일 조회. 빈 응답과 일시 오류는 재시도합니다."""
    from urllib.parse import quote

    encoded_item = quote(item, safe="")
    url = (
        f"{BASE_URL}/{API_KEY}/json/"
        f"foodAuctionItemPrice/1/1000/{encoded_item}/{auction_date}"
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
                raise ValueError(f"예상하지 못한 API 응답 형식: {type(payload).__name__}")

            service = payload.get("foodAuctionItemPrice")
            if service is None:
                api_result = payload.get("RESULT", {})
                code = str(api_result.get("CODE", "")) if isinstance(api_result, dict) else ""
                if code == "INFO-200":
                    return []
                raise RuntimeError(f"서울시 API 응답 오류: {api_result or payload}")

            rows = service.get("row", [])
            if isinstance(rows, dict):
                rows = [rows]
            result = []
            for row in rows or []:
                try:
                    price = float(row.get("AV_P_A", 0) or 0)
                except (TypeError, ValueError):
                    price = 0
                if price <= 0:
                    continue
                result.append({
                    "date": auction_date,
                    "auction_date": auction_date,
                    "item": str(row.get("PUM_MN_A", item)).strip(),
                    "grade": str(row.get("G_NAME_A", "")).strip(),
                    "quantity": row.get("UNIT_QTY", ""),
                    "unit": str(row.get("U_NAME", "")).strip(),
                    "avg_price": price,
                    "previous_price": row.get("PAV_P_A", ""),
                    "market": row.get("P_PS_GUBUN", ""),
                    "unit_code": row.get("UNIT_CD", ""),
                    "grade_code": row.get("GRADE_CD", ""),
                })
            return result
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            last_error = exc
            if attempt < 3:
                wait = (2, 4, 8)[attempt]
                print(f"⚠️ {item} {auction_date} 재시도 {attempt + 1}/3: {exc}")
                time.sleep(wait)
    raise RuntimeError(f"{item} {auction_date} 조회 실패(4회 시도): {last_error}") from last_error


def get_latest_completed_auction_date():
    """
    현재 날짜 기준 직전 날짜부터 시작합니다.
    휴장일이면 더 과거 날짜를 자동으로 찾습니다.
    """

    candidate = datetime.now().date() - timedelta(days=1)

    for _ in range(10):

        date_text = candidate.strftime("%Y-%m-%d")

        print(
            f"🔎 최신 경매일 확인: {date_text}"
        )

        # 첫 품목으로 실제 데이터 존재 여부 확인
        rows = request_price(
            TARGET_ITEMS[0],
            date_text
        )

        if rows:
            print(
                f"✅ 최신 실제 경매일: {date_text}"
            )
            return date_text

        candidate -= timedelta(days=1)

    raise RuntimeError(
        "최근 10일 안에서 실제 경매 데이터를 찾지 못했습니다."
    )


def collect_15days(latest_date):
    latest = datetime.strptime(latest_date, "%Y-%m-%d").date()
    dates = [(latest - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(15)]
    all_rows, failed_pairs = [], []
    total, current = len(TARGET_ITEMS) * len(dates), 0

    for item in TARGET_ITEMS:
        print(f"\n🌱 {item}")
        for auction_date in dates:
            current += 1
            print(f"[{current}/{total}] {auction_date} → ", end="", flush=True)
            try:
                rows = request_price(item, auction_date)
                print(f"{len(rows)}건")
                all_rows.extend(rows)
            except Exception as exc:
                failed_pairs.append((item, auction_date, str(exc)))
                print(f"실패(다음 품목 계속): {exc}")
            time.sleep(0.2)

    # API 실패 조합에 한해서 기존 파일의 동일 품목/날짜 기록을 보존합니다.
    if failed_pairs and DATA_FILE.exists():
        old_rows = load_json(DATA_FILE, [])
        failed_keys = {(item, day) for item, day, _ in failed_pairs}
        for old in old_rows:
            old_item = str(old.get("item", "")).strip()
            old_date = str(old.get("date") or old.get("auction_date") or "")[:10]
            if (old_item, old_date) in failed_keys:
                all_rows.append(old)

    unique = {}
    for row in all_rows:
        key = (
            row.get("date") or row.get("auction_date"), row.get("item"),
            row.get("grade"), row.get("unit"), str(row.get("unit_code", "")),
            str(row.get("grade_code", "")), row.get("avg_price"),
        )
        unique[key] = row
    result = list(unique.values())
    if not result:
        raise RuntimeError("시세 데이터가 한 건도 수집되지 않아 기존 파일을 유지합니다.")
    result.sort(key=lambda x: (
        x.get("date") or x.get("auction_date", ""), x.get("item", ""),
        x.get("grade", ""), x.get("unit", ""),
    ))
    if failed_pairs:
        print(f"⚠️ 일부 요청 실패 {len(failed_pairs)}건. 기존 데이터로 보완 가능한 항목은 보완했습니다.")
        for item, day, error in failed_pairs[:15]:
            print(f"  - {item} {day}: {error}")
    return result


def check_alerts(rows):
    alerts = load_json(
        ALERT_FILE,
        []
    )

    if not alerts:
        return []

    triggered = []

    # 각 알림의 가장 최근 가격을 찾습니다.
    for alert in alerts:

        candidates = [
            row for row in rows
            if row["item"] == alert.get("item")
            and row["grade"] == alert.get("grade")
            and row["unit"] == alert.get("unit")
        ]

        if not candidates:
            continue

        latest_date = max(
            row["date"]
            for row in candidates
        )

        latest_rows = [
            row for row in candidates
            if row["date"] == latest_date
        ]

        if not latest_rows:
            continue

        # 같은 날짜/규격에 여러 거래가 있으면 평균
        current_price = sum(
            float(row["avg_price"])
            for row in latest_rows
        ) / len(latest_rows)

        target = float(
            alert.get("target_price", 0)
        )

        direction = alert.get(
            "direction",
            "below"
        )

        if direction == "below":
            matched = current_price <= target
        else:
            matched = current_price >= target

        if matched:

            triggered.append({
                "item": alert.get("item"),
                "grade": alert.get("grade"),
                "unit": alert.get("unit"),
                "current_price": round(
                    current_price
                ),
                "target_price": round(
                    target
                ),
                "direction": direction,
                "auction_date": latest_date,
                "triggered_at": datetime.now().isoformat(
                    timespec="seconds"
                ),
            })

    save_json(
        TRIGGERED_FILE,
        triggered
    )

    return triggered


def main():

    if not API_KEY:
        raise RuntimeError('Missing SEOUL_API_KEY environment secret.')

    print("=" * 70)
    print("🌱 농산물 시세 자동 업데이트")
    print("=" * 70)

    latest_date = get_latest_completed_auction_date()

    print()
    print(
        f"📌 기준 판매일: "
        f"{datetime.now().date()}"
    )
    print(
        f"📌 기준 경매일: "
        f"{latest_date}"
    )

    print()
    print("📥 최근 15일 시세 수집 시작")

    rows = collect_15days(latest_date)
    previous_rows = load_json(DATA_FILE, [])
    if previous_rows and len(rows) < max(1, int(len(previous_rows) * 0.5)):
        raise RuntimeError(
            f"수집 데이터가 기존의 절반 미만입니다({len(rows):,}건 / {len(previous_rows):,}건). "
            "기존 가격 파일을 보존했습니다."
        )
    save_json(DATA_FILE, rows)

    print()
    print(
        f"💾 {DATA_FILE.name} 저장 완료"
    )
    print(
        f"📊 전체 데이터: {len(rows):,}건"
    )

    print()
    print("🔔 가격 알림 검사")

    triggered = check_alerts(
        rows
    )

    if triggered:

        print()
        print(
            f"🚨 조건 충족 알림: "
            f"{len(triggered)}건"
        )

        for alert in triggered:

            direction_text = (
                "이하"
                if alert["direction"] == "below"
                else "이상"
            )

            print(
                f'  • {alert["item"]} '
                f'{alert["unit"]}: '
                f'{alert["current_price"]:,}원 '
                f'({alert["target_price"]:,}원 {direction_text})'
            )

    else:

        print(
            "현재 조건을 충족한 가격 알림이 없습니다."
        )

    print()
    print("=" * 70)
    print("✅ 자동 업데이트 완료")
    print("=" * 70)


if __name__ == "__main__":
    main()

