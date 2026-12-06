        valid = []
        for row in day_rows:
            raw_date = str(row.get("GET_DATE", "")).strip()
            item_name = str(row.get("PUM_MN_A", "")).strip()
            try:
                parsed_date = dt.date.fromisoformat(raw_date[:10])
                price = float(str(row.get("AV_P_A", "0")).replace(",", "").strip() or 0)
            except (TypeError, ValueError):
                invalid_rows += 1
                continue
            if parsed_date.isoformat() != day or not item_name or price <= 0:
                invalid_rows += 1
                continue
            row["GET_DATE"] = parsed_date.isoformat()
            valid.append(row)

        # 원천 응답이 있었는데 유효 행이 하나도 없으면 해당 날짜의 기존 데이터 보존
        if day_rows and not valid:
            validation_errors.append(f"{day}: 응답 {len(day_rows)}건 모두 유효성 검사 실패")
            continue

        # 기존에 데이터가 있는데 API가 빈 결과를 주면 누락 가능성으로 보고 기존 날짜 보존
        if not day_rows and old_by_date.get(day):
            validation_errors.append(f"{day}: 기존 {len(old_by_date[day])}건이 있으나 API가 빈 결과를 반환")
            continue

        # 해당 날짜의 신규 결과가 기존보다 70% 이상 줄면 부분 누락 가능성으로 보존
        old_count = len(old_by_date.get(day, []))
        if old_count >= 100 and len(valid) < old_count * 0.30:
            validation_errors.append(
                f"{day}: 수집량 급감(기존 {old_count:,}건 / 신규 {len(valid):,}건), 기존 날짜 데이터 보존"
            )
            continue
        new_by_date[day] = valid

    failed_dates = {e.split(":", 1)[0] for e in errors + validation_errors}
    successful_dates = set(results_by_date) - failed_dates

    # 성공적으로 조회된 날짜만 신규 결과로 교체하고, 실패/이상 날짜는 기존 데이터를 유지
    merged_rows = []
    requested_dates = set(dates)
    for day, day_rows in old_by_date.items():
        if day in requested_dates and day not in successful_dates:
            merged_rows.extend(day_rows)
    for day in successful_dates:
        merged_rows.extend(new_by_date.get(day, []))

    merged_rows = dedupe(merged_rows)
    merged_rows.sort(key=lambda r: (str(r.get("GET_DATE", "")), str(r.get("PUM_NM", ""))))

    if not merged_rows:
        raise RuntimeError("유효한 신규 데이터와 보존 가능한 기존 데이터가 없습니다. 기존 파일은 변경하지 않았습니다.")

    # 날짜별 신규 수집량 및 최종 저장량 집계
    fetched_counts = {day: len(new_by_date.get(day, [])) for day in sorted(successful_dates)}
    saved_counts = {}
    for row in merged_rows:
        day = row_date(row)
        if day:
            saved_counts[day] = saved_counts.get(day, 0) + 1

    atomic_json_write(DATA_FILE, merged_rows)
    latest = max(dt.date.fromisoformat(row["GET_DATE"]) for row in merged_rows if row.get("GET_DATE"))
    unique_items = len({str(r.get("PUM_MN_A", "")).strip() for r in merged_rows if r.get("PUM_MN_A")})
    unique_dates = sorted(saved_counts)
    all_errors = errors + validation_errors
    previous_status = {}
    if STATUS_FILE.exists():
        try:
            previous_status = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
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
        "lookback_days": LOOKBACK_DAYS,
        "daily_fetched_counts": fetched_counts,
        "daily_saved_counts": {day: saved_counts[day] for day in sorted(saved_counts)},
        "invalid_rows_removed": invalid_rows,
        "validation": (
            f"최종 {len(merged_rows):,}건, 품목 {unique_items}개, 경매일 {len(unique_dates)}일, "
            f"조회 성공 {len(successful_dates)}/{LOOKBACK_DAYS}일, 유효성 제외 {invalid_rows}건"
        ),
        "message": (
            f"부분 수집: 신규 조회 성공 {len(successful_dates)}/{LOOKBACK_DAYS}일, "
            f"오류 {len(all_errors)}건. 실패/이상 날짜의 기존 데이터는 보존했습니다."
            if all_errors else
            f"정상 수집 완료: 최종 {len(merged_rows):,}건 / 최근 {LOOKBACK_DAYS}일 조회"
        ),
        "diagnostic": (
            f"날짜별 조회 {LOOKBACK_DAYS}일, 성공 {len(successful_dates)}일, "
            f"실패/검증 이상 {len(all_errors)}건, 최신 경매일 {latest}, 유효성 제외 {invalid_rows}건"
        ),
        "errors": all_errors[:20],
        "source": "GitHub Actions scheduled workflow",
    }
    if not all_errors:
        status["last_success"] = now.isoformat()
    atomic_json_write(STATUS_FILE, status)

    print(status["message"])
    print("날짜별 신규 수집 건수:", json.dumps(fetched_counts, ensure_ascii=False))
    print("날짜별 최종 저장 건수:", json.dumps(status["daily_saved_counts"], ensure_ascii=False))
    if all_errors:
        print("수집/검증 오류:", *all_errors[:20], sep="\n- ")
        raise RuntimeError(f"일부 날짜 수집 또는 검증 실패 {len(all_errors)}건. 기존 데이터는 보존했습니다.")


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
