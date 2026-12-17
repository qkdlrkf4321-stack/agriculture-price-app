"""관리자: 품목 목록·직접 판매가/사입 원가 이력·구매기록·엑셀 일괄 관리.

기존 app.py의 저장 방식과 검증 규칙을 그대로 옮겼습니다.
"""
import datetime as dt
import io
import uuid

import pandas as pd

from . import pricing as P
from . import prices as S
from .db import supabase_request

MODE_LABELS = {"market": "시장시세 자동 연동", "manual": "직접 단가 관리", "mixed": "시장시세 + 직접단가 혼합"}
MODE_VALUES = {
    "시장시세 자동 연동": "market", "직접 단가 관리": "manual", "시장시세 + 직접단가 혼합": "mixed",
    "market": "market", "manual": "manual", "mixed": "mixed",
}
EXCEL_COLUMNS = [
    "품목ID", "품목명", "카테고리", "가격관리방식",
    "가락시장 시세(참고·수정불가)", "직접 판매가격(원)",
    "사입 원가(내부관리)(원)", "가격적용일(YYYY-MM-DD)",
    "규격/단위", "공급처", "현재 표시가격(참고·수정불가)",
]


def now_text():
    return dt.datetime.now().isoformat(timespec="seconds")


# ------------------------------------------------------------
# 읽기 · 저장
# ------------------------------------------------------------
def load_catalog():
    rows = supabase_request("GET", "product_catalog", params={"select": "*", "order": "created_at.asc"})
    return rows if isinstance(rows, list) else []


def load_manual_history():
    rows = supabase_request("GET", "manual_prices", params={"select": "*", "order": "effective_date.asc,saved_at.asc"})
    return rows if isinstance(rows, list) else []


def _normalize(table, rows):
    if table == "product_catalog":
        columns = ("id", "name", "category", "price_mode", "unit", "supplier",
                   "created_at", "active", "updated_at", "deleted_at")
        defaults = {"id": None, "name": "", "category": "", "price_mode": "market", "unit": "", "supplier": "",
                    "created_at": "", "active": True, "updated_at": None, "deleted_at": None}
    else:
        columns = ("id", "item", "price", "unit", "effective_date", "supplier", "saved_at")
        defaults = {"id": None, "item": "", "price": 0, "unit": "", "effective_date": "", "supplier": "", "saved_at": ""}
    return [{k: r.get(k, defaults[k]) for k in columns} for r in (rows or [])]


def save_catalog(items):
    for item in items:
        if not item.get("id"):
            item["id"] = str(uuid.uuid4())
        if "active" not in item:
            item["active"] = True
    if items:
        supabase_request("POST", "product_catalog", params={"on_conflict": "id"},
                         payload=_normalize("product_catalog", items),
                         prefer="resolution=merge-duplicates,return=minimal")
    S.refresh_catalog_if_needed(force=True)


def save_manual_history(history):
    for row in history:
        if not row.get("id"):
            identity = "|".join(str(row.get(k, "")) for k in ("item", "price", "unit", "effective_date", "supplier", "saved_at"))
            row["id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, "agri-manual-price:" + identity))
    if history:
        supabase_request("POST", "manual_prices", params={"on_conflict": "id"},
                         payload=_normalize("manual_prices", history),
                         prefer="resolution=merge-duplicates,return=minimal")
    S.refresh_catalog_if_needed(force=True)


def add_manual_price(item_name, price, unit, effective_date, supplier=""):
    row = {"id": str(uuid.uuid4()), "item": item_name, "price": int(price), "unit": unit,
           "effective_date": str(effective_date), "supplier": supplier, "saved_at": now_text()}
    supabase_request("POST", "manual_prices", payload=_normalize("manual_prices", [row]), prefer="return=minimal")
    S.refresh_catalog_if_needed(force=True)


def latest_manual_map(history):
    latest = {}
    for row in history:
        name = str(row.get("item", "")).strip()
        price = P.price_to_int(row.get("price"))
        if not name or price is None:
            continue
        key = (str(row.get("effective_date", "")), str(row.get("saved_at", "")))
        if name not in latest or key >= latest[name][0]:
            latest[name] = (key, row)
    return {k: v[1] for k, v in latest.items()}


def market_price_of(name):
    try:
        rep = P.choose_representative_spec(name)
        info = P.get_price_info(name, rep["grade"], rep["unit"]) if rep else None
    except Exception:
        info = None
    return P.price_to_int(info.get("current_price")) if info else None


def rename_purchase_item(old_name, new_name):
    supabase_request("PATCH", "purchase_records", params={"item": f"eq.{old_name}"},
                     payload={"item": new_name}, prefer="return=minimal")


# ------------------------------------------------------------
# 품목 표
# ------------------------------------------------------------
def catalog_table(catalog, history):
    active = [x for x in catalog if x.get("active", True)]
    latest = latest_manual_map(history)
    rows = []
    for entry in active:
        mode = entry.get("price_mode", "market")
        name = entry.get("name", "")
        current = latest.get(name) if mode in ("manual", "mixed") else None
        customer_price = None
        if mode in ("market", "mixed"):
            customer_price = market_price_of(name)
        elif mode == "manual" and current:
            customer_price = P.price_to_int(current.get("price"))
        rows.append({
            "id": entry.get("id"), "name": name,
            "kind": "기본" if entry.get("created_at") == "기본등록" else "직접등록",
            "category": entry.get("category", ""), "mode": mode,
            "mode_short": {"market": "자동", "manual": "직접", "mixed": "혼합"}.get(mode, mode),
            "unit": entry.get("unit", ""), "supplier": entry.get("supplier", ""),
            "customer_price": customer_price,
            "cost": P.price_to_int(current.get("price")) if mode == "mixed" and current else None,
        })
    return rows


# ------------------------------------------------------------
# 엑셀 내려받기
# ------------------------------------------------------------
def build_excel(catalog, history):
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    active = [x for x in catalog if x.get("active", True)]
    latest = latest_manual_map(history)
    rows = []
    for entry in active:
        name = str(entry.get("name", "")).strip()
        item_id = str(entry.get("id", "")).strip()
        if not name or not item_id:
            continue
        mode = entry.get("price_mode", "market")
        manual_now = latest.get(name)
        manual_price = P.price_to_int(manual_now.get("price")) if manual_now and mode in ("manual", "mixed") else None
        manual_date = str(manual_now.get("effective_date", "")) if manual_now and manual_price else dt.date.today().isoformat()
        market_price = market_price_of(name)
        display_price = market_price if mode in ("market", "mixed") else manual_price
        rows.append({
            "품목ID": item_id, "품목명": name,
            "카테고리": entry.get("category") or P.CATEGORY_MAP.get(name, P.CATEGORY_LIST[0]),
            "가격관리방식": MODE_LABELS.get(mode, "시장시세 자동 연동"),
            "가락시장 시세(참고·수정불가)": market_price if market_price is not None else "",
            "직접 판매가격(원)": manual_price if mode == "manual" and manual_price is not None else "",
            "사입 원가(내부관리)(원)": manual_price if mode == "mixed" and manual_price is not None else "",
            "가격적용일(YYYY-MM-DD)": manual_date,
            "규격/단위": entry.get("unit", ""), "공급처": entry.get("supplier", ""),
            "현재 표시가격(참고·수정불가)": display_price if display_price is not None else "",
        })
    export_df = pd.DataFrame(rows, columns=EXCEL_COLUMNS)
    instructions = pd.DataFrame([
        ["전품목가격관리 시트", "현재 등록된 활성 품목을 수정하는 시트입니다. 품목ID와 품목명은 그대로 두고 카테고리·가격관리방식·가격·적용일·규격·공급처를 수정하세요."],
        ["신규품목등록 시트", "새 품목을 등록하는 시트입니다. 비어 있는 행에 품목명과 카테고리를 입력하세요. 품목ID는 비워 둡니다. 기본 가격관리방식은 직접 단가 관리입니다."],
        ["신규 입력 행", "신규품목등록 시트에는 빈 입력 행 20개가 제공됩니다. 더 많은 품목을 등록하려면 마지막 행을 복사해 추가하세요."],
        ["전체 품목", "엑셀에서 일부 기존 품목 행을 삭제하고 올려도 빠진 품목은 앱에서 삭제되거나 변경되지 않습니다."],
        ["수정 금지", "기존 품목을 수정할 때 품목ID와 품목명은 식별용이므로 바꾸지 마세요. 신규 품목은 품목ID를 비워 둡니다."],
        ["가락시장 시세", "가락시장 시세(참고·수정불가) 및 현재 표시가격(참고·수정불가)은 읽기 전용입니다. 입력값을 바꿔도 공식 시장가격은 변경되지 않습니다."],
        ["가격관리방식", "시장시세 자동 연동 / 직접 단가 관리 / 시장시세 + 직접단가 혼합 중 하나를 선택하세요."],
        ["가격 선택 기준", "고객 판매가격을 직접 지정하려면 직접 단가 관리, 가락시장 시세와 우리 업체 사입 원가를 함께 보려면 혼합관리를 선택하세요."],
        ["직접 판매가격(원)", "직접 단가 관리 품목에서 고객에게 보여줄 판매 기준가격입니다. 혼합관리 품목에는 입력하지 마세요."],
        ["사입 원가(내부관리)(원)", "혼합관리 품목의 우리 업체 사입 원가입니다. 관리자 내부용이며 고객 화면·장바구니·견적 요청에는 노출되지 않습니다."],
        ["혼합관리 표시가격", "혼합관리 품목은 고객에게 가락시장 참고 시세를 표시하고, 직접 입력한 사입 원가는 관리자만 확인합니다."],
        ["가격적용일", "직접 판매가격 또는 사입 원가를 새로 입력할 때 적용할 날짜입니다. YYYY-MM-DD 형식으로 입력하세요."],
        ["카테고리 / 규격 / 공급처", "필요에 따라 수정할 수 있습니다. 카테고리는 앱에 등록된 목록 중 하나여야 합니다."],
        ["구형 엑셀 호환", "사입 원가 열이 없는 이전 엑셀도 업로드할 수 있습니다. 혼합관리 행의 기존 직접관리 가격 값은 사입 원가로 읽습니다."],
        ["일괄 반영", "업로드 후 검증 결과와 미리보기를 확인하고 '검증된 전 품목 정보 일괄 반영'을 눌러야 저장됩니다."],
    ], columns=["항목", "작성 안내"])
    new_rows = [{"품목ID": "", "품목명": "", "카테고리": P.CATEGORY_LIST[0], "가격관리방식": "직접 단가 관리",
                 "가락시장 시세(참고·수정불가)": "", "직접 판매가격(원)": "", "사입 원가(내부관리)(원)": "",
                 "가격적용일(YYYY-MM-DD)": dt.date.today().isoformat(), "규격/단위": "", "공급처": "",
                 "현재 표시가격(참고·수정불가)": ""} for _ in range(20)]
    new_df = pd.DataFrame(new_rows, columns=EXCEL_COLUMNS)

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        export_df.to_excel(writer, index=False, sheet_name="전품목가격관리")
        new_df.to_excel(writer, index=False, sheet_name="신규품목등록")
        instructions.to_excel(writer, index=False, sheet_name="작성안내")
        for sheet in (writer.sheets["전품목가격관리"], writer.sheets["신규품목등록"]):
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for cell in sheet[1]:
                cell.font = Font(name="맑은 고딕", bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="24476B")
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            sheet.row_dimensions[1].height = 34
            cat_dv = DataValidation(type="list", formula1='"' + ",".join(P.CATEGORY_LIST) + '"', allow_blank=False)
            cat_dv.error, cat_dv.errorTitle, cat_dv.showErrorMessage = "목록에서 카테고리를 선택해 주세요.", "카테고리 입력 오류", True
            mode_dv = DataValidation(type="list", formula1='"시장시세 자동 연동,직접 단가 관리,시장시세 + 직접단가 혼합"', allow_blank=False)
            mode_dv.error, mode_dv.errorTitle, mode_dv.showErrorMessage = "목록에서 가격관리방식을 선택해 주세요.", "가격관리방식 입력 오류", True
            price_dv = DataValidation(type="decimal", operator="greaterThanOrEqual", formula1="0", allow_blank=True)
            price_dv.error, price_dv.errorTitle, price_dv.showErrorMessage = "0 이상의 숫자를 입력해 주세요.", "가격 입력 오류", True
            sheet.add_data_validation(cat_dv)
            sheet.add_data_validation(mode_dv)
            sheet.add_data_validation(price_dv)
            last = max(200, sheet.max_row)
            cat_dv.add(f"C2:C{last}")
            mode_dv.add(f"D2:D{last}")
            price_dv.add(f"F2:G{last}")
            for col_cells in sheet.columns:
                letter = col_cells[0].column_letter
                header = str(col_cells[0].value or "")
                width = max((len(str(c.value or "")) for c in col_cells), default=10)
                sheet.column_dimensions[letter].width = min(max(width + 3, 14), 34)
                if "참고·수정불가" in header:
                    for cell in col_cells[1:]:
                        cell.fill = PatternFill("solid", fgColor="EEF1F4")
                elif header in ("직접 판매가격(원)", "사입 원가(내부관리)(원)", "가격적용일(YYYY-MM-DD)", "카테고리", "가격관리방식", "규격/단위", "공급처"):
                    for cell in col_cells[1:]:
                        cell.fill = PatternFill("solid", fgColor="FFF5D6")
            for r in range(2, last + 1):
                sheet.cell(r, 5).number_format = '#,##0"원"'
                sheet.cell(r, 6).number_format = '#,##0'
                sheet.cell(r, 7).number_format = '#,##0'
                sheet.cell(r, 11).number_format = '#,##0"원"'
                sheet.cell(r, 8).number_format = "yyyy-mm-dd"
        ws2 = writer.sheets["작성안내"]
        ws2.column_dimensions["A"].width = 24
        ws2.column_dimensions["B"].width = 105
        for cell in ws2[1]:
            cell.font = Font(name="맑은 고딕", bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="24476B")
        for row in ws2.iter_rows(min_row=2):
            row[1].alignment = Alignment(wrap_text=True, vertical="top")
    counts = {
        "all": len(rows),
        "market": sum(1 for x in active if x.get("price_mode", "market") == "market"),
        "manual": sum(1 for x in active if x.get("price_mode") == "manual"),
        "mixed": sum(1 for x in active if x.get("price_mode") == "mixed"),
    }
    return buf.getvalue(), counts


# ------------------------------------------------------------
# 엑셀 올리기: 검증 (저장하지 않음)
# ------------------------------------------------------------
def validate_excel(file_bytes, catalog, history):
    """(validated, errors, duplicate_ids) 를 돌려줍니다. 기존 app.py와 같은 규칙."""
    excel = pd.ExcelFile(io.BytesIO(file_bytes))
    if "전품목가격관리" not in excel.sheet_names:
        return [], ["엑셀에 '전품목가격관리' 시트가 없습니다."], []
    frames = []
    for sheet_name in ("전품목가격관리", "신규품목등록"):
        if sheet_name in excel.sheet_names:
            df = pd.read_excel(excel, sheet_name=sheet_name, dtype={"품목ID": str, "품목명": str})
            df["_원본시트"] = sheet_name
            df["_원본행"] = [int(x) + 2 for x in df.index]
            frames.append(df)
    up = pd.concat(frames, ignore_index=True, sort=False) if frames else pd.DataFrame(columns=EXCEL_COLUMNS)

    direct_col, legacy_col = "직접 판매가격(원)", "직접관리 가격(원)"
    legacy_layout = direct_col not in up.columns and legacy_col in up.columns
    if direct_col not in up.columns:
        up[direct_col] = up[legacy_col] if legacy_col in up.columns else ""
    elif legacy_col in up.columns:
        nv, lv = up[direct_col], up[legacy_col]
        up[direct_col] = nv.where(nv.notna() & nv.astype(str).str.strip().ne(""), lv)
    if "사입 원가(내부관리)(원)" not in up.columns:
        up["사입 원가(내부관리)(원)"] = ""
    missing = sorted(set(EXCEL_COLUMNS) - set(up.columns))
    if missing:
        return [], ["엑셀 필수 열이 없습니다: " + ", ".join(missing)], []

    by_id = {str(x.get("id", "")).strip(): x for x in catalog if x.get("id") and x.get("active", True)}
    by_name_all = {str(x.get("name", "")).strip().casefold(): x for x in catalog if x.get("name")}
    validated, errors, seen_ids, seen_names, dup_ids = [], [], set(), {}, []

    def text(v):
        return "" if pd.isna(v) else str(v).strip()

    def parse_price(raw, label):
        if pd.isna(raw) or text(raw) == "":
            return 0
        num = float(str(raw).replace(",", "").replace("원", "").strip())
        if not num.is_integer() or num < 0:
            raise ValueError(f"{label}은 0 이상의 정수여야 합니다.")
        return int(num)

    for idx, row in up.iterrows():
        line = int(row.get("_원본행", int(idx) + 2))
        label = f"{text(row.get('_원본시트', '전품목가격관리'))} {line}행"
        item_id, name = text(row.get("품목ID", "")), text(row.get("품목명", ""))
        if not item_id and not name:
            continue
        if not name:
            errors.append(f"{label}: 품목명이 비어 있습니다.")
            continue
        is_new = not item_id or item_id.lower() == "nan"
        if is_new:
            existing = by_name_all.get(name.casefold())
            if existing is not None:
                if existing.get("active", True):
                    target_id = str(existing.get("id", "")).strip()
                    if not target_id:
                        errors.append(f"{label}: {name}의 기존 품목ID를 확인할 수 없습니다.")
                        continue
                    is_new = False
                else:
                    errors.append(f"{label}: {name}은(는) 삭제된 이력이 있는 품목입니다. 신규 등록 대신 삭제 품목 복구 메뉴를 이용하세요.")
                    continue
            else:
                target_id = str(uuid.uuid4())
        else:
            target = by_id.get(item_id)
            if target is None:
                errors.append(f"{label}: 등록된 활성 품목ID를 찾을 수 없습니다 ({name}).")
                continue
            if str(target.get("name", "")).strip() != name:
                errors.append(f"{label}: 품목ID와 품목명이 일치하지 않습니다 ({item_id}: {name}).")
                continue
            if item_id in seen_ids:
                errors.append(f"{label}: 같은 기존 품목이 엑셀에 두 번 이상 들어 있습니다 ({name}).")
                continue
            target_id = item_id
            seen_ids.add(item_id)

        category = text(row.get("카테고리", ""))
        if category not in P.CATEGORY_LIST:
            errors.append(f"{label}: 카테고리가 올바르지 않습니다 ({name}: {category}).")
            continue
        mode_label = text(row.get("가격관리방식", ""))
        mode = MODE_VALUES.get(mode_label)
        if mode not in ("market", "manual", "mixed"):
            errors.append(f"{label}: 가격관리방식이 올바르지 않습니다 ({name}: {mode_label}).")
            continue
        prev_row = by_id.get(target_id)
        prev_mode = prev_row.get("price_mode", "market") if prev_row else "market"
        if (prev_mode != mode and (prev_mode in ("manual", "mixed") or mode in ("manual", "mixed"))
                and any(str(h.get("item", "")).strip().casefold() == name.casefold() for h in history)):
            errors.append(f"{label}: {name}은 기존 직접가격 또는 사입 원가 이력이 있어 가격관리방식을 변경하면 이력의 의미가 바뀔 수 있습니다. "
                          "기존 이력을 보존하기 위해 이력이 있는 품목의 가격관리방식 변경은 차단했습니다.")
            continue
        unit, supplier = text(row.get("규격/단위", "")), text(row.get("공급처", ""))
        try:
            direct = parse_price(row.get("직접 판매가격(원)", 0), "직접 판매가격")
            cost = parse_price(row.get("사입 원가(내부관리)(원)", 0), "사입 원가")
            if mode == "manual":
                if cost > 0:
                    raise ValueError("직접 단가 관리 품목에는 사입 원가 열을 입력하지 마세요.")
                price = direct
            elif mode == "mixed":
                if cost > 0:
                    if direct > 0 and direct != cost:
                        raise ValueError("혼합관리 품목은 사입 원가 열만 입력해 주세요. 직접 판매가격 열과 값이 다릅니다.")
                    price = cost
                elif legacy_layout:
                    price = direct
                else:
                    if direct > 0:
                        raise ValueError("혼합관리 품목은 직접 판매가격 열이 아니라 사입 원가(내부관리) 열에 입력해 주세요.")
                    price = 0
            else:
                if direct > 0 or cost > 0:
                    raise ValueError("시장시세 자동 연동 품목에는 직접 판매가격이나 사입 원가를 입력하지 마세요.")
                price = 0
        except Exception as exc:
            errors.append(f"{label}: {name} 가격 입력 확인: {exc}")
            continue
        raw_date = row.get("가격적용일(YYYY-MM-DD)", "")
        try:
            price_date = dt.date.today() if (pd.isna(raw_date) or text(raw_date) == "") else pd.to_datetime(raw_date, errors="raise").date()
        except Exception:
            errors.append(f"{label}: 가격 적용일 형식이 올바르지 않습니다 ({name}).")
            continue
        key = name.casefold()
        signature = (category.casefold(), mode, price, price_date.isoformat(), unit.casefold(), supplier.casefold())
        prev = seen_names.get(key)
        if prev is not None:
            if prev["signature"] != signature:
                errors.append(f"{label}: {name}이(가) 중복되어 있지만 카테고리·가격관리방식·판매가격/사입 원가·적용일·규격·공급처 값이 서로 다릅니다. "
                              "내용이 다른 중복은 자동 통합하지 않았습니다.")
                continue
            if prev["target_id"] != target_id:
                dup_ids.append(target_id)
            continue
        seen_names[key] = {"signature": signature, "target_id": target_id}
        validated.append({"target_id": target_id, "is_new": is_new, "name": name, "category": category,
                          "unit": unit, "supplier": supplier, "mode": mode, "price": price,
                          "price_date": price_date.isoformat()})
    return validated, errors, sorted(set(dup_ids))


def apply_excel(validated, dup_ids, catalog, history):
    updated = [dict(x) for x in catalog]
    stamp = now_text()
    dup_set, dup_count = set(dup_ids), 0
    for entry in updated:
        if str(entry.get("id", "")) in dup_set and entry.get("active", True):
            entry["active"] = False
            entry["deleted_at"] = stamp
            dup_count += 1
    by_id = {str(x.get("id", "")): x for x in updated}
    new_history = list(history)
    keys = {(str(x.get("item", "")), str(x.get("effective_date", "")), P.price_to_int(x.get("price"))) for x in new_history}
    added = new_count = upd_count = 0
    for item in validated:
        target = by_id.get(item["target_id"])
        if item["is_new"]:
            target = {"id": item["target_id"], "name": item["name"], "created_at": stamp, "active": True}
            updated.append(target)
            by_id[item["target_id"]] = target
            new_count += 1
        elif target is None:
            continue
        else:
            upd_count += 1
        target.update({"category": item["category"], "unit": item["unit"], "supplier": item["supplier"],
                       "price_mode": item["mode"], "updated_at": stamp})
        if item["price"] > 0:
            k = (item["name"], item["price_date"], item["price"])
            if k not in keys:
                new_history.append({"id": str(uuid.uuid4()), "item": item["name"], "price": item["price"],
                                    "unit": item["unit"], "effective_date": item["price_date"],
                                    "supplier": item["supplier"], "saved_at": stamp})
                keys.add(k)
                added += 1
    if added:
        save_manual_history(new_history)
    save_catalog(updated)
    return (f"일괄 반영 완료: 신규 품목 {new_count}개 등록, 기존 품목 {upd_count}개 수정, 중복 품목 {dup_count}개 통합, "
            f"신규 판매가격/사입 원가 이력 {added}건 추가. 중복 품목의 기존 이력은 보존했고 가락시장 자동 시세 원본은 변경하지 않았습니다.")


# ------------------------------------------------------------
# 구매기록 (관리자 전용)
# ------------------------------------------------------------
def purchase_key(r):
    return (r.get("purchase_date", ""), r.get("item", ""), P.normalize_grade(r.get("grade", "")),
            r.get("unit", ""), P.price_to_int(r.get("purchase_price", 0)), float(r.get("quantity", 0) or 0))


def load_purchase_records():
    rows = supabase_request("GET", "purchase_records", params={"select": "*", "order": "purchase_date.desc,saved_at.desc"})
    unique, seen = [], set()
    for r in rows if isinstance(rows, list) else []:
        k = purchase_key(r)
        if k in seen:
            continue
        seen.add(k)
        unique.append(r)
    return unique


def save_purchase_record(record):
    if any(purchase_key(x) == purchase_key(record) for x in load_purchase_records()):
        return False
    fields = ("purchase_date", "item", "grade", "unit", "purchase_price", "market_price",
              "market_auction_date", "difference", "difference_percent", "saved_at")
    supabase_request("POST", "purchase_records", payload={k: record.get(k) for k in fields if record.get(k) is not None},
                     prefer="return=minimal")
    return True


def delete_purchase_record(record_id):
    supabase_request("DELETE", "purchase_records", params={"id": f"eq.{record_id}"}, prefer="return=minimal")


def purchase_dashboard(period="all"):
    records = load_purchase_records()
    clean = []
    for r in records:
        pp = P.price_to_int(r.get("purchase_price", 0))
        if not r.get("purchase_date") or not r.get("item") or not pp:
            continue
        grade = P.normalize_grade(r.get("grade", ""))
        ref = S._orig_purchase(r.get("item", ""), grade, r.get("unit", ""), r.get("purchase_date"))
        mp = P.price_to_int(ref.get("market_price")) if ref else P.price_to_int(r.get("market_price", 0))
        if not mp:
            continue
        clean.append({"date": str(r.get("purchase_date"))[:10], "item": str(r.get("item", "")).strip() or "-",
                      "grade": str(grade or "-").strip(), "unit": str(r.get("unit") or "-").strip(),
                      "pp": pp, "mp": mp, "diff": pp - mp, "pct": (pp - mp) / mp * 100})
    clean.sort(key=lambda x: x["date"], reverse=True)
    if period in ("30", "90"):
        cutoff = (dt.date.today() - dt.timedelta(days=int(period))).isoformat()
        clean = [x for x in clean if x["date"] >= cutoff]
    if not clean:
        return None
    groups = {}
    for x in clean:
        groups.setdefault((x["item"], x["grade"], x["unit"]), []).append(x)
    by_spec = []
    for (item, grade, unit), xs in sorted(groups.items()):
        ap = sum(x["pp"] for x in xs) / len(xs)
        am = sum(x["mp"] for x in xs) / len(xs)
        by_spec.append({"item": item, "grade": grade, "unit": unit, "count": len(xs), "avg_pp": ap, "avg_mp": am,
                        "diff": ap - am, "pct": (ap - am) / am * 100 if am else 0, "last": max(x["date"] for x in xs)})
    return {
        "count": len(clean), "items": len({x["item"] for x in clean}), "specs": len(groups),
        "avg_pct": sum(x["pct"] for x in clean) / len(clean), "latest": clean[0]["date"],
        "by_spec": by_spec, "recent": clean[:20],
    }
