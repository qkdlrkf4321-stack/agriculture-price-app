"""Compare the two Seoul Garak price APIs without printing credentials."""
import json
import os
import requests

BASE = "http://openapi.seoul.go.kr:8088"
KEY = os.environ.get("SEOUL_API_KEY", "").strip()
if not KEY:
    raise SystemExit("SEOUL_API_KEY secret missing")

def request_rows(service, start, end, params):
    encoded = "/".join(params)
    url = f"{BASE}/{KEY}/json/{service}/{start}/{end}/"
    if encoded:
        url += encoded + "/"
    response = requests.get(url, timeout=(5, 25))
    response.raise_for_status()
    payload = response.json()
    block = payload.get(service)
    if not block:
        return payload.get("RESULT", {}), 0, []
    rows = block.get("row", [])
    if isinstance(rows, dict):
        rows = [rows]
    return {"CODE": "OK"}, int(block.get("list_total_count", 0)), rows or []

def main():
    print("=== OA-2664 GarakGradePrice (official page matching API) ===")
    for label, params in [
        ("date_only", ["%20", "2026-12-08"]),
        ("item_and_date", ["청양고추", "2026-12-08"]),
        ("item_only", ["청양고추"]),
        ("previous_day_item_and_date", ["청양고추", "2026-12-07"]),
    ]:
        try:
            result, total, rows = request_rows("GarakGradePrice", 1, 1000, params)
            matches = []
            for row in rows:
                item = str(row.get("PUMNAME", "")).strip()
                grade = str(row.get("GRADENAME", "")).strip()
                unit = str(row.get("UNITNAME", "")).strip()
                if "청양고추" in item and grade == "특" and "10" in unit:
                    matches.append({
                        "item": item,
                        "grade": grade,
                        "unit": unit,
                        "date": row.get("INVEST_DT"),
                        "avg": row.get("AVGPRICE"),
                        "min": row.get("MINPRICE"),
                        "max": row.get("MAXPRICE"),
                    })
            print(json.dumps({
                "service": "GarakGradePrice",
                "test": label,
                "result": result,
                "total_count": total,
                "first_page_count": len(rows),
                "field_names": list(rows[0].keys()) if rows else [],
                "matches": matches[:15],
            }, ensure_ascii=False))
        except Exception as exc:
            print(json.dumps({"service": "GarakGradePrice", "test": label, "error": str(exc)[:400]}, ensure_ascii=False))

    for day_iso, day_compact in [("2026-12-08", "20261208"), ("2026-12-07", "20261207")]:
        print(f"=== {day_iso} ===")
        for service, date_param, blank_param in [
            ("foodAuctionItemPrice", day_iso, True),
            ("foodGradeWholeSalePrice", day_compact, True),
        ]:
            params = ["%20", date_param] if service == "foodAuctionItemPrice" else [date_param, "%20"]
            try:
                result, total, rows = request_rows(service, 1, 1000, params)
                if result.get("CODE") != "OK":
                    print(json.dumps({"service": service, "result": result}, ensure_ascii=False))
                    continue
                matches = []
                for row in rows:
                    item = str(row.get("PUM_MN_A", row.get("PUM_NM", "")))
                    unit = str(row.get("U_NAME", row.get("UNIT_NM", "")))
                    grade = str(row.get("G_NAME_A", row.get("G_NAME", "")))
                    market = str(row.get("P_PS_GUBUN", row.get("S_POS_GUBUN", "")))
                    if "청양고추" in item and grade == "특" and "10" in unit:
                        matches.append({
                            "item": item,
                            "grade": grade,
                            "unit": unit,
                            "market": market,
                            "avg": row.get("AV_P_A", row.get("AV_P")),
                            "previous": row.get("PAV_P_A", row.get("PAV_P")),
                            "date": row.get("GET_DATE", row.get("GETDATE")),
                        })
                print(json.dumps({
                    "service": service,
                    "result": "OK",
                    "total_count": total,
                    "first_page_count": len(rows),
                    "field_names": list(rows[0].keys()) if rows else [],
                    "garak_chili_matches_first_page": matches[:10],
                }, ensure_ascii=False))
            except Exception as exc:
                print(json.dumps({"service": service, "error": str(exc)[:400]}, ensure_ascii=False))
        # Detailed auction settlement feed: may be available before the daily summary feed.
        try:
            result, total, rows = request_rows("foodAuctionPayResult", 1, 1000, [day_iso])
            matches = []
            if result.get("CODE") == "OK":
                for row in rows:
                    item = str(row.get("ITM_NM", ""))
                    grade = str(row.get("GRD_NM", ""))
                    unit = str(row.get("UNIT_NM", ""))
                    if "청양고추" in item and grade == "특" and "10" in unit:
                        matches.append({
                            "item": item,
                            "grade": grade,
                            "unit": unit,
                            "price": row.get("SALE_UNIT_PRICE"),
                            "origin": row.get("ZIP_NO_NM"),
                        })
                print(json.dumps({
                    "service": "foodAuctionPayResult",
                    "result": "OK",
                    "total_count": total,
                    "first_page_count": len(rows),
                    "matching_chili_rows_first_page": matches[:10],
                }, ensure_ascii=False))
            else:
                print(json.dumps({"service": "foodAuctionPayResult", "result": result}, ensure_ascii=False))
        except Exception as exc:
            print(json.dumps({"service": "foodAuctionPayResult", "error": str(exc)[:400]}, ensure_ascii=False))

    # Some API mirrors may expose the latest date only when the date argument is omitted.
    print("=== latest default query (no date filter) ===")
    for service in ("foodAuctionItemPrice", "foodGradeWholeSalePrice", "foodAuctionPayResult"):
        total_found = None
        matches = []
        latest_date = None
        try:
            for start in (1, 1001, 2001, 3001, 4001):
                result, total, rows = request_rows(service, start, start + 999, [])
                total_found = total
                if result.get("CODE") != "OK":
                    print(json.dumps({"service": service, "result": result}, ensure_ascii=False))
                    break
                for row in rows:
                    if service == "foodAuctionPayResult":
                        item = str(row.get("ITM_NM", ""))
                        grade = str(row.get("GRD_NM", ""))
                        unit = str(row.get("UNIT_NM", ""))
                        day = str(row.get("TODATE", ""))
                        price = row.get("SALE_UNIT_PRICE")
                        market = "가락시장"
                    else:
                        item = str(row.get("PUM_MN_A", row.get("PUM_NM", "")))
                        grade = str(row.get("G_NAME_A", row.get("G_NAME", "")))
                        unit = str(row.get("U_NAME", row.get("UNIT_NM", "")))
                        day = str(row.get("GET_DATE", row.get("GETDATE", "")))
                        price = row.get("AV_P_A", row.get("AV_P"))
                        market = str(row.get("P_PS_GUBUN", row.get("S_POS_GUBUN", "")))
                    if "청양고추" in item and grade == "특" and "10" in unit:
                        matches.append({"date": day, "item": item, "grade": grade, "unit": unit, "market": market, "price": price})
                        if day and (latest_date is None or day > latest_date):
                            latest_date = day
                if start + 999 >= total or not rows:
                    break
            print(json.dumps({"service": service, "total_count": total_found, "max_date_match": latest_date, "chili_matches": matches[:15]}, ensure_ascii=False))
        except Exception as exc:
            print(json.dumps({"service": service, "error": str(exc)[:400]}, ensure_ascii=False))

if __name__ == "__main__":
    main()
