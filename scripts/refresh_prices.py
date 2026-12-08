"""GitHub Actions에서 하루 한 번 실행하는 가락시장 가격 수집기."""
import concurrent.futures
import datetime as dt
import json
import os
import sys
import tempfile
from pathlib import Path

import requests

# scripts/refresh_prices.py 기준 저장소 최상위 폴더
ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = ROOT / "prices_15days.json"
STATUS_FILE = ROOT / "price_update_status.json"
SEOUL_TZ = dt.timezone(dt.timedelta(hours=9))
SERVICE = "foodAuctionItemPrice"
API_BASE = "http://openapi.seoul.go.kr:8088"
PAGE_SIZE = 1000
LOOKBACK_DAYS = 15


def atomic_json_write(path: Path, payload):
    """중간 저장 파일을 사용해 JSON을 안전하게 교체합니다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name, suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def fetch_one_date(api_key: str, date_text: str):
    """하루치 데이터를 페이지 단위로 조회합니다."""
    rows = []
    start_index = 1

    while True:
        url = (
            f"{API_BASE}/{api_key}/json/{SERVICE}/"
            f"{start_index}/{start_index + PAGE_SIZE - 1}/%20/{date_text}/"
        )
        last_error = None

        for attempt in range(2):
            try:
                response = requests.get(url, timeout=(5, 20))
                response.raise_for_status()
                payload = response.json()
                block = payload.get(SERVICE)

                if not block:
                    result = payload.get("RESULT", {})
                    code = result.get("CODE", "") if isinstance(result, dict) else ""
                    message = (
                        result.get("MESSAGE", str(result))
                        if isinstance(result, dict)
                        else str(result)
                    )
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

            except Exception as exc:
                last_error = exc
                if attempt == 1:
                    raise RuntimeError(f"{date_text}: {last_error}") from exc

    return rows


def load_old_rows():
    """기존 가격 파일을 읽습니다. 파일이 없거나 손상되면 빈 목록을 반환합니다."""
    if not DATA_FILE.exists():
        return []
    try:
        payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        return payload if isinstance(payload, list) else []
    except Exception:
        return []


def row_date(row):
    try:
        return dt.date.fromisoformat(str(row.get("GET_DATE", ""))[:10]).isoformat()
    except (TypeError, ValueError):
        return None


def dedupe(rows):
    """날짜·품목·등급·단위·가격 기준으로 중복 행을 제거합니다."""
    unique = {}
    for row in rows:
        key = (
            row.get("GET_DATE", ""),
            row.get("P_PS_GUBUN", ""),
            row.get("PUM_CD", ""),
            row.get("PUM_MN_A", ""),
            row.get("G_NAME_A", ""),
            row.get("UNIT_QTY", ""),
            row.get("U_NAME", ""),
            row.get("AV_P_A", ""),
        )
        unique[key] = row
    return list(unique.values())


def main():
    now = dt.datetime.now(SEOUL_TZ)
    api_key = os.environ.get("SEOUL_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "GitHub Actions Secret SEOUL_API_KEY가 설정되지 않았습니다."
        )

    # Manual verification run: re-query today as well as the trailing 14 days.
    dates = [
        (now.date() - dt.timedelta(days=i)).isoformat()
        for i in range(LOOKBACK_DAYS)
    ]
    results_by_date = {}
    errors = []
    deferred_api_dates = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        future_map = {
            pool.submit(fetch_one_date, api_key, day): day for day in dates
        }
        for future in concurrent.futures.as_completed(future_map):
            day = future_map[future]
            try:
                results_by_date[day] = future.result()
            except Exception as exc:
                errors.append(f"{day}: {exc}")

    old_rows = load_old_rows()
    old_by_date = {}
    old_non_garak_rows_removed = 0
    for row in old_rows:
        if str(row.get("P_PS_GUBUN", "")).strip() != "가락시장":
            old_non_garak_rows_removed += 1
            continue
        day = row_date(row)
        if day:
            old_by_date.setdefault(day, []).append(row)

    new_by_date = {}
    invalid_rows = 0
    zero_price_rows = 0
    non_garak_rows_excluded = 0
    validation_errors = []
    response_date_counts = {}
    response_date_samples = {}
    invalid_reason_counts = {}
    invalid_row_samples = {}
    expected_empty_api_days = []

    for day, day_rows in results_by_date.items():
        # 당일 가격은 공식 가락시장 OZ 보고서를 기준으로 반영합니다.
        # 서울시 API의 당일 응답은 게시 시차가 있어 수집 검증 대상에서 제외하고,
        # 기존 당일 데이터는 아래 병합 단계에서 보존합니다.
        if day == now.date().isoformat():
            deferred_api_dates.append(day)
            continue

        valid = []
        returned_dates = {}
        day_invalid_reasons = {}
        day_invalid_samples = []
        day_garak_rows = 0
        day_zero_price_rows = 0

        for source_row in day_rows:
            source_date = str(source_row.get("GET_DATE", "")).strip()[:10]
            returned_dates[source_date] = returned_dates.get(source_date, 0) + 1

        response_date_counts[day] = returned_dates
        response_date_samples[day] = [
            {
                "GET_DATE": str(source_row.get("GET_DATE", "")),
                "P_PS_GUBUN": str(source_row.get("P_PS_GUBUN", "")),
                "PUM_MN_A": str(source_row.get("PUM_MN_A", "")),
            }
            for source_row in day_rows[:3]
        ]

        for row in day_rows:
            # 가락시장 전용 앱이므로 타 시장 데이터는 검증 전에 제외
            if str(row.get("P_PS_GUBUN", "")).strip() != "가락시장":
                non_garak_rows_excluded += 1
                continue

            day_garak_rows += 1
            raw_date = str(row.get("GET_DATE", "")).strip()
            item_name = str(row.get("PUM_MN_A", "")).strip()

            try:
                parsed_date = dt.date.fromisoformat(raw_date[:10])
            except (TypeError, ValueError):
                invalid_rows += 1
                reason = "invalid_GET_DATE"
                day_invalid_reasons[reason] = day_invalid_reasons.get(reason, 0) + 1
                if len(day_invalid_samples) < 5:
                    day_invalid_samples.append(dict(row))
                continue

            try:
                raw_price = row.get("AV_P_A")
                price = float(
                    str(raw_price if raw_price is not None else "").replace(",", "").strip()
                )
            except (TypeError, ValueError):
                invalid_rows += 1
                reason = "non_numeric_AV_P_A"
                day_invalid_reasons[reason] = day_invalid_reasons.get(reason, 0) + 1
                if len(day_invalid_samples) < 5:
                    day_invalid_samples.append(dict(row))
                continue

            reason = None
            if parsed_date.isoformat() != day:
                reason = "date_mismatch"
            elif not item_name:
                reason = "empty_PUM_MN_A"
            elif price == 0:
                zero_price_rows += 1
                day_zero_price_rows += 1
                continue
            elif price < 0:
                reason = "AV_P_A_negative"

            if reason:
                invalid_rows += 1
                day_invalid_reasons[reason] = day_invalid_reasons.get(reason, 0) + 1
                if len(day_invalid_samples) < 5:
                    day_invalid_samples.append(dict(row))
                continue

            row["GET_DATE"] = parsed_date.isoformat()
            valid.append(row)

        invalid_reason_counts[day] = day_invalid_reasons
        invalid_row_samples[day] = day_invalid_samples

        # 해당 날짜의 가락시장 행이 모두 0원이면 무거래일/휴장일로 처리합니다.
        # 0원 건수는 반드시 날짜별·가락시장별로 계산해 타 시장 자료와 다른 날짜의
        # 누적 건수가 판정에 섞이지 않도록 합니다.
        if day_garak_rows > 0 and not valid and day_zero_price_rows == day_garak_rows:
            old_count = len(old_by_date.get(day, []))
            if old_count:
                # 기존 가격 기록이 있는 날짜는 API의 무효 응답으로 삭제하지 않습니다.
                validation_errors.append(
                    f"{day}: 가락시장 응답 {day_garak_rows}건의 가격이 모두 0원 "
                    f"(기존 {old_count}건 보존; 재확인 필요)"
                )
            else:
                # 기존 기록이 없는 날은 거래가 없는 날로 처리
                new_by_date[day] = []
            continue

        # 원천 응답이 있었는데 유효 행이 하나도 없고 전부 0원도 아니면 데이터 이상
        if day_rows and not valid:
            validation_errors.append(
                f"{day}: 응답 {len(day_rows)}건 중 유효 가격 없음; "
                f"API 반환 날짜 분포={returned_dates}; "
                f"무효 사유={day_invalid_reasons}; "
                f"샘플={day_invalid_samples[:3]}"
            )
            continue

        # 오늘 날짜는 서울시 API 경매 데이터가 아직 게시되지 않을 수 있습니다.
        # 공식 가락시장 OZ 보고서가 이미 저장되어 있으면 이를 오늘의 기준 데이터로 유지합니다.
        if not day_rows and old_by_date.get(day):
            previous_day_rows = old_by_date[day]
            has_complete_official_report = (
                day == now.date().isoformat()
                and bool(previous_day_rows)
                and all(
                    str(row.get("PRICE_SOURCE", "")).strip() == "Garak official OZ report"
                    for row in previous_day_rows
                )
            )
            if has_complete_official_report:
                new_by_date[day] = previous_day_rows
                expected_empty_api_days.append(day)
                continue

            validation_errors.append(
                f"{day}: 기존 {len(previous_day_rows)}건이 있으나 API가 빈 결과를 반환"
            )
            continue

        # 기존 데이터가 100건 이상인 날짜의 수집량이 70% 이상 줄면 기존 데이터 보존
        old_count = len(old_by_date.get(day, []))
        if old_count >= 100 and len(valid) < old_count * 0.30:
            validation_errors.append(
                f"{day}: 수집량 급감(기존 {old_count:,}건 / "
                f"신규 {len(valid):,}건), 기존 날짜 데이터 보존"
            )
            continue

        new_by_date[day] = valid

    failed_dates = {
        error.split(":", 1)[0] for error in errors + validation_errors
    }
    successful_dates = set(results_by_date) - failed_dates - set(deferred_api_dates)

    # 성공 날짜는 신규 결과로 교체하고, 실패·검증 이상 날짜는 기존 데이터 유지
    merged_rows = []
    requested_dates = set(dates)

    for day, day_rows in old_by_date.items():
        if day in requested_dates and day not in successful_dates:
            merged_rows.extend(day_rows)

    for day in successful_dates:
        merged_rows.extend(new_by_date.get(day, []))

    # 현재 중복 키가 서로 다른 원천 행을 합치는지 확인하기 위한 진단
    dedupe_groups = {}
    for source_row in merged_rows:
        dedupe_key = (
            source_row.get("GET_DATE", ""),
            source_row.get("P_PS_GUBUN", ""),
            source_row.get("PUM_CD", ""),
            source_row.get("PUM_MN_A", ""),
            source_row.get("G_NAME_A", ""),
            source_row.get("UNIT_QTY", ""),
            source_row.get("U_NAME", ""),
            source_row.get("AV_P_A", ""),
        )
        dedupe_groups.setdefault(dedupe_key, []).append(source_row)

    duplicate_group_count = sum(1 for group in dedupe_groups.values() if len(group) > 1)
    duplicate_rows_removed = sum(
        len(group) - 1 for group in dedupe_groups.values() if len(group) > 1
    )
    duplicate_group_samples = []
    for group in dedupe_groups.values():
        if len(group) > 1 and len(duplicate_group_samples) < 5:
            duplicate_group_samples.append({
                "count": len(group),
                "rows": [dict(item) for item in group[:3]],
            })

    merged_rows = [
        row for row in merged_rows
        if str(row.get("P_PS_GUBUN", "")).strip() == "가락시장"
    ]
    merged_rows = dedupe(merged_rows)
    merged_rows.sort(
        key=lambda row: (
            str(row.get("GET_DATE", "")),
            str(row.get("PUM_MN_A", "")),
        )
    )

    if not merged_rows:
        raise RuntimeError(
            "유효한 신규 데이터와 보존 가능한 기존 데이터가 없습니다. "
            "기존 파일은 변경하지 않았습니다."
        )

    # 날짜별 신규 수집량 및 최종 저장량 집계
    fetched_counts = {
        day: (0 if day in expected_empty_api_days else len(new_by_date.get(day, [])))
        for day in sorted(successful_dates)
    }
    saved_counts = {}
    for row in merged_rows:
        day = row_date(row)
        if day:
            saved_counts[day] = saved_counts.get(day, 0) + 1

    # 가격 데이터 저장
    atomic_json_write(DATA_FILE, merged_rows)

    latest = max(
        dt.date.fromisoformat(row["GET_DATE"])
        for row in merged_rows
        if row.get("GET_DATE")
    )
    unique_items = len(
        {
            str(row.get("PUM_MN_A", "")).strip()
            for row in merged_rows
            if row.get("PUM_MN_A")
        }
    )
    unique_dates = sorted(saved_counts)
    all_errors = errors + validation_errors

    previous_status = {}
    if STATUS_FILE.exists():
        try:
            previous_status = json.loads(
                STATUS_FILE.read_text(encoding="utf-8")
            )
            if not isinstance(previous_status, dict):
                previous_status = {}
        except Exception:
            previous_status = {}

    status = {
        **previous_status,
        "last_attempt": now.isoformat(),
        "row_count": len(merged_rows),
        "latest_auction_date": latest.isoformat(),
        "unique_item_count": unique_items,
        "auction_date_count": len(unique_dates),
        "successful_query_days": len(successful_dates),
        "failed_query_days": len(all_errors),
        "api_pending_dates": sorted(deferred_api_dates),
        "lookback_days": LOOKBACK_DAYS,
        "api_empty_official_preserved_days": expected_empty_api_days,
        "daily_fetched_counts": fetched_counts,
        "api_response_date_counts": response_date_counts,
        "api_response_samples": response_date_samples,
        "invalid_reason_counts": invalid_reason_counts,
        "invalid_row_samples": invalid_row_samples,
        "duplicate_group_count": duplicate_group_count,
        "duplicate_rows_removed": duplicate_rows_removed,
        "duplicate_group_samples": duplicate_group_samples,
        "daily_saved_counts": {
            day: saved_counts[day] for day in sorted(saved_counts)
        },
        "invalid_rows_removed": invalid_rows,
        "zero_price_rows_excluded": zero_price_rows,
        "market_filter": "P_PS_GUBUN == 가락시장",
        "non_garak_rows_excluded": non_garak_rows_excluded,
        "old_non_garak_rows_removed": old_non_garak_rows_removed,
        "validation": (
            f"최종 {len(merged_rows):,}건, 품목 {unique_items}개, "
            f"경매일 {len(unique_dates)}일, "
            f"조회 성공 {len(successful_dates)}/{LOOKBACK_DAYS}일, "
            f"유효성 제외 {invalid_rows}건, 현재가 0원 제외 {zero_price_rows}건"
        ),
        "message": (
            f"부분 수집: 신규 조회 성공 {len(successful_dates)}/{LOOKBACK_DAYS}일, "
            f"오류 {len(all_errors)}건. 실패/이상 날짜의 기존 데이터는 보존했습니다."
            if all_errors
            else (
                f"API 수집 완료: {len(successful_dates)}/{LOOKBACK_DAYS}일. "
                f"{\", \".join(deferred_api_dates)} 날짜는 공식 가락시장 보고서에서 반영합니다."
                if deferred_api_dates
                else f"정상 수집 완료: 최종 {len(merged_rows):,}건 / 최근 {LOOKBACK_DAYS}일 조회"
            )
        ),
        "diagnostic": (
            f"날짜별 조회 {LOOKBACK_DAYS}일, API 완료 {len(successful_dates)}일, "
            f"공식 보고서 대기 {len(deferred_api_dates)}일, 실패/검증 이상 {len(all_errors)}건, "
            f"최신 경매일 {latest}, 유효성 제외 {invalid_rows}건, 현재가 0원 제외 {zero_price_rows}건"
        ),
        "errors": all_errors[:20],
        "source": "GitHub Actions scheduled workflow",
    }

    if not all_errors:
        status["last_success"] = now.isoformat()

    atomic_json_write(STATUS_FILE, status)

    print(status["message"])
    print(
        "날짜별 신규 수집 건수:",
        json.dumps(fetched_counts, ensure_ascii=False),
    )
    print(
        "날짜별 API 실제 반환 날짜:",
        json.dumps(response_date_counts, ensure_ascii=False),
    )
    print(
        "날짜별 API 응답 샘플:",
        json.dumps(response_date_samples, ensure_ascii=False),
    )
    print("시장 필터: 가락시장만 저장")
    print("공식 보고서에서 반영할 당일 날짜:", json.dumps(sorted(deferred_api_dates), ensure_ascii=False))
    print("신규 API 응답 중 타 시장 제외 행 수:", non_garak_rows_excluded)
    print("기존 파일에서 타 시장 제거 행 수:", old_non_garak_rows_removed)
    print("현재가 0원 제외 행 수:", zero_price_rows)
    print(
        "날짜별 무효 행 사유:",
        json.dumps(invalid_reason_counts, ensure_ascii=False),
    )
    print(
        "날짜별 무효 행 실제 샘플:",
        json.dumps(invalid_row_samples, ensure_ascii=False),
    )
    print(
        "중복 제거 진단:",
        json.dumps({
            "duplicate_group_count": duplicate_group_count,
            "duplicate_rows_removed": duplicate_rows_removed,
            "samples": duplicate_group_samples,
        }, ensure_ascii=False),
    )
    print(
        "날짜별 최종 저장 건수:",
        json.dumps(status["daily_saved_counts"], ensure_ascii=False),
    )

    if all_errors:
        print("수집/검증 오류:", *all_errors[:20], sep="\n- ")
        raise RuntimeError(
            f"일부 날짜 수집 또는 검증 실패 {len(all_errors)}건. "
            "기존 데이터는 보존했습니다."
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        now = dt.datetime.now(SEOUL_TZ)
        try:
            previous = (
                json.loads(STATUS_FILE.read_text(encoding="utf-8"))
                if STATUS_FILE.exists()
                else {}
            )
            if not isinstance(previous, dict):
                previous = {}
        except Exception:
            previous = {}

        previous.update(
            {
                "last_attempt": now.isoformat(),
                "message": str(exc),
                "diagnostic": str(exc),
            }
        )
        atomic_json_write(STATUS_FILE, previous)
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
