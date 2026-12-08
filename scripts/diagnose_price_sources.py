"""One-time diagnostic for the OA-2664 GarakGradePrice dataset."""
import json
import os
import requests

BASE = "http://openapi.seoul.go.kr:8088"
KEY = os.environ.get("SEOUL_API_KEY", "").strip()
if not KEY:
    raise SystemExit("SEOUL_API_KEY secret missing")

def fetch(start, end, date):
    url = f"{BASE}/{KEY}/json/GarakGradePrice/{start}/{end}/%20/{date}/"
    response = requests.get(url, timeout=(5, 20))
    response.raise_for_status()
    payload = response.json()
    block = payload.get("GarakGradePrice")
    if not block:
        return payload.get("RESULT", {}), 0, []
    rows = block.get("row", [])
    if isinstance(rows, dict):
        rows = [rows]
    return {"CODE": "OK"}, int(block.get("list_total_count", 0)), rows or []

def main():
    for day in ("2026-12-08", "2026-12-07", "2026-12-06", "2026-12-05"):
        for start in (1, 1001, 2001):
            try:
                result, total, rows = fetch(start, start + 999, day)
                matches = [
                    {
                        "item": row.get("PUMNAME"),
                        "grade": row.get("GRADENAME"),
                        "unit": row.get("UNITNAME"),
                        "date": row.get("INVEST_DT"),
                        "avg": row.get("AVGPRICE"),
                        "min": row.get("MINPRICE"),
                        "max": row.get("MAXPRICE"),
                    }
                    for row in rows
                    if "청양고추" in str(row.get("PUMNAME", ""))
                    and str(row.get("GRADENAME", "")).strip() == "특"
                    and "10" in str(row.get("UNITNAME", ""))
                ]
                print(json.dumps({
                    "service": "GarakGradePrice",
                    "date": day,
                    "range": f"{start}-{start+999}",
                    "result": result,
                    "total_count": total,
                    "row_count": len(rows),
                    "chili_matches": matches,
                }, ensure_ascii=False))
                if start + 999 >= total or not rows:
                    break
            except Exception as exc:
                print(json.dumps({"service": "GarakGradePrice", "date": day, "range": f"{start}-{start+999}", "error": str(exc)[:300]}, ensure_ascii=False))
                break

if __name__ == "__main__":
    main()
