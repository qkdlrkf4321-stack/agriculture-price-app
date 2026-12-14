"""시세가 처음 확인된 시각을 기록합니다 (갱신 최적 시각 파악용).

price_update_status.json을 읽어 경매일별 '처음 확인한 시각(한국시간)'을
price_availability_log.json에 남깁니다. 이미 기록된 날짜는 덮어쓰지 않습니다.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATUS = ROOT / "price_update_status.json"
LOG = ROOT / "price_availability_log.json"
KST = timezone(timedelta(hours=9))


def main():
    if not STATUS.exists():
        return
    status = json.loads(STATUS.read_text(encoding="utf-8"))
    log = json.loads(LOG.read_text(encoding="utf-8")) if LOG.exists() else {}
    now = datetime.now(KST).isoformat(timespec="minutes")
    changed = False

    official_date = status.get("official_report_date")
    rows = status.get("official_report_rows") or 0
    expected = status.get("official_report_expected_rows") or 0
    if official_date and rows and rows == expected and official_date not in log:
        log[official_date] = {"first_seen_kst": now, "source": "공식 보고서", "rows": rows}
        changed = True

    latest = status.get("latest_auction_date")
    count = (status.get("daily_saved_counts") or {}).get(latest, 0)
    if latest and count and latest not in log:
        log[latest] = {"first_seen_kst": now, "source": "저장본(최신 경매일)", "rows": count}
        changed = True

    if changed:
        LOG.write_text(json.dumps(dict(sorted(log.items())), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("가용 시각 기록 갱신:", len(log), "일")


if __name__ == "__main__":
    main()
