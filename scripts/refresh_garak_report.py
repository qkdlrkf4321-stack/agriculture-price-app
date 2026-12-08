"""Collect the current-day Garak grade-price report from the official OZ viewer."""
import asyncio
import datetime as dt
import json
import os
import re
import tempfile
from pathlib import Path

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = ROOT / "prices_15days.json"
STATUS_FILE = ROOT / "price_update_status.json"
PAGE_URL = "https://temp.garak.co.kr/price/OZViewer.do?R010680=10&R010690=30&R010700=10"
SEOUL_TZ = dt.timezone(dt.timedelta(hours=9))
DATE_RE = re.compile(r"^\d{4}\.\d{2}\.\d{2}$")
NUMBER_RE = re.compile(r"^[\d,]+$")


def parse_money(value):
    value = str(value or "").strip().replace(",", "")
    if not value.isdigit():
        return None
    number = int(value)
    return number if number > 0 else None


def normalize_unit(value):
    unit = re.sub(r"\s+", "", str(value or ""))
    unit = re.sub(r"(?i)kg", "키로", unit)
    return unit


def parse_report_page(text, expected_date):
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    rows = []
    for i, line in enumerate(lines):
        if not DATE_RE.fullmatch(line):
            continue
        # OZ report table order: date, item, grade, unit, min, max, average, ...
        if i + 6 >= len(lines):
            continue
        item = lines[i + 1]
        grade = lines[i + 2]
        unit = normalize_unit(lines[i + 3])
        min_price = parse_money(lines[i + 4])
        max_price = parse_money(lines[i + 5])
        avg_price = parse_money(lines[i + 6])
        try:
            report_date = dt.datetime.strptime(line, "%Y.%m.%d").date().isoformat()
        except ValueError:
            continue
        if report_date != expected_date or not item or not grade or not unit:
            continue
        if avg_price is None:
            continue
        unit_qty_match = re.match(r"(\d+)", unit)
        unit_qty = unit_qty_match.group(1) if unit_qty_match else ""
        grade_code = {"특": "0", "상": "1", "중": "2", "하": "3"}.get(grade, "")
        row = {
            "P_PS_GUBUN": "가락시장",
            "PUM_MN_A": item,
            "GET_DATE": report_date,
            "PUM_CD": "",
            "G_NAME_A": grade,
            "UNIT_QTY": unit_qty,
            "U_NAME": unit,
            "AV_P_A": str(avg_price),
            "PAV_P_A": "0",
            "PAV_PY_A": "0",
            "A_B": "0",
            "A_C": "0",
            "E_NAME": grade,
            "F_NAME": "",
            "GRADE_CD": grade_code,
            "UNIT_CD": "",
            "REPORT_MIN_PRICE": str(min_price or 0),
            "REPORT_MAX_PRICE": str(max_price or 0),
            "PRICE_SOURCE": "Garak official OZ report",
        }
        rows.append(row)
    return rows


def page_indicator(text):
    for line in (text or "").splitlines()[:20]:
        match = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", line)
        if match:
            return int(match.group(1)), int(match.group(2))
    return None, None


def report_total_count(text):
    match = re.search(r"총\s*건\s*([\d,]+)", text or "")
    if not match:
        lines = [x.strip() for x in (text or "").splitlines() if x.strip()]
        for i, line in enumerate(lines):
            if line == "총 건" and i + 1 < len(lines):
                return parse_money(lines[i + 1])
        return None
    return int(match.group(1).replace(",", ""))


def atomic_json_write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


async def collect_official_rows(today_text):
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        page = await browser.new_page(
            viewport={"width": 1440, "height": 1100},
            device_scale_factor=1,
        )
        response = await page.goto(PAGE_URL, wait_until="domcontentloaded", timeout=60000)
        if response is None or response.status != 200:
            await browser.close()
            raise RuntimeError(f"공식 가락시장 페이지 접속 실패: HTTP {response.status if response else 'no response'}")

        await page.wait_for_selector("#OZViewer", timeout=30000)
        await page.wait_for_timeout(10000)
        # The official page defaults to all item categories for the current date.
        # Set the explicit date and keep the item filter at '전체', then submit once.
        await page.evaluate(
            """(dateText) => {
                const set = (id, value) => {
                    const element = document.getElementById(id);
                    if (element) element.value = value;
                };
                set("s_date", dateText);
                set("e_date", dateText);
                set("s_deal_cd", "2");
                set("total_search_gubun", "1");
                set("total_search", " ");
                const market = document.querySelector('#aForm input[name="market"]');
                if (market) market.value = "garak";
            }""",
            dt.datetime.strptime(today_text, "%Y-%m-%d").strftime("%Y.%m.%d"),
        )
        await page.evaluate(
            """() => {
                if (typeof fnSearch === "function") fnSearch();
                else document.querySelector("#aForm")?.submit();
            }"""
        )
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=30000)
        except PlaywrightTimeoutError:
            pass
        await page.wait_for_timeout(8000)

        viewer = page.locator("#OZViewer")
        all_rows = []
        current_text = await viewer.inner_text()
        current_page, total_pages = page_indicator(current_text)
        expected_total = report_total_count(current_text)

        if current_page is None or total_pages is None:
            raise RuntimeError("공식 OZ 보고서의 페이지 번호를 읽지 못했습니다.")
        if total_pages < 1 or total_pages > 120:
            raise RuntimeError(f"공식 OZ 보고서 페이지 수가 비정상입니다: {total_pages}")

        visited_pages = set()
        while current_page not in visited_pages:
            visited_pages.add(current_page)
            page_rows = parse_report_page(current_text, today_text)
            all_rows.extend(page_rows)
            print(
                json.dumps(
                    {
                        "report_page": current_page,
                        "total_pages": total_pages,
                        "page_rows": len(page_rows),
                        "collected_rows": len(all_rows),
                    },
                    ensure_ascii=False,
                )
            )

            if current_page >= total_pages:
                break

            old_text = current_text
            advanced = await page.evaluate(
                """() => {
                    if (typeof Report_Next !== "function") return false;
                    Report_Next();
                    return true;
                }"""
            )
            if not advanced:
                raise RuntimeError("공식 OZ 보고서 다음 페이지 기능을 찾지 못했습니다.")

            changed = False
            for _ in range(30):
                await page.wait_for_timeout(400)
                new_text = await viewer.inner_text()
                new_page, _ = page_indicator(new_text)
                if new_text != old_text and new_page == current_page + 1:
                    current_text = new_text
                    current_page = new_page
                    changed = True
                    break
            if not changed:
                raise RuntimeError(f"공식 OZ 보고서 {current_page + 1}페이지 이동에 실패했습니다.")

        await browser.close()

        # Avoid duplicate rows from accidental repeat-render or table overlay.
        unique = {}
        for row in all_rows:
            key = (
                row["GET_DATE"],
                row["PUM_MN_A"],
                row["G_NAME_A"],
                row["U_NAME"],
            )
            unique[key] = row
        rows = list(unique.values())

        if not rows:
            raise RuntimeError("공식 OZ 보고서에서 유효한 오늘 시세 행을 가져오지 못했습니다.")
        if expected_total is not None and len(rows) != expected_total:
            raise RuntimeError(
                f"공식 보고서 총 {expected_total}건 중 {len(rows)}건만 수집했습니다. "
                "가격 파일은 변경하지 않습니다."
            )
        return rows, expected_total, total_pages


def main():
    today = dt.datetime.now(SEOUL_TZ).date().isoformat()
    print(f"공식 가락시장 OZ 보고서 수집 시작: {today}")

    rows, expected_total, total_pages = asyncio.run(collect_official_rows(today))

    # Verify that a well-known item row is present when it exists in the official report.
    target = [
        row for row in rows
        if row["PUM_MN_A"] == "청양고추"
        and row["G_NAME_A"] == "특"
        and row["U_NAME"] == "10키로상자"
    ]
    if target:
        print(
            "청양고추 특 10kg 공식 평균가:",
            target[0]["AV_P_A"],
        )

    existing = []
    if DATA_FILE.exists():
        payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            existing = payload

    # Official OZ report is the current-day source of truth. Replace any API
    # rows for this same date instead of averaging two different data feeds.
    merged = [
        row for row in existing
        if not (
            str(row.get("GET_DATE", ""))[:10] == today
            and str(row.get("P_PS_GUBUN", "")).strip() == "가락시장"
        )
    ]
    merged.extend(rows)

    # Keep the same key logic as the existing collector.
    unique = {}
    for row in merged:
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
    merged = sorted(
        unique.values(),
        key=lambda row: (
            str(row.get("GET_DATE", "")),
            str(row.get("PUM_MN_A", "")),
        ),
    )

    atomic_json_write(DATA_FILE, merged)

    status = {}
    if STATUS_FILE.exists():
        try:
            status = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
            if not isinstance(status, dict):
                status = {}
        except Exception:
            status = {}

    dates = sorted({str(row.get("GET_DATE", ""))[:10] for row in merged if row.get("GET_DATE")})
    status.update(
        {
            "row_count": len(merged),
            "latest_auction_date": max(dates) if dates else today,
            "official_report_date": today,
            "official_report_rows": len(rows),
            "official_report_expected_rows": expected_total,
            "official_report_pages": total_pages,
            "official_report_last_success": dt.datetime.now(SEOUL_TZ).isoformat(),
            "official_report_source": "Garak official OZ report",
            "official_report_message": f"공식 OZ 보고서 {len(rows):,}건 수집 완료",
        }
    )
    atomic_json_write(STATUS_FILE, status)
    print(
        json.dumps(
            {
                "message": "공식 가락시장 시세 반영 완료",
                "date": today,
                "report_rows": len(rows),
                "total_rows": len(merged),
                "latest_auction_date": status["latest_auction_date"],
                "chili_special_10kg": target[0]["AV_P_A"] if target else None,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
