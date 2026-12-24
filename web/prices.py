"""시세 데이터·품목 목록을 메모리에 올려 두고 빠르게 꺼내 쓰는 곳.

- 시세 파일(prices_15days.json)은 GitHub에 올라간 최신본을 10분마다 확인해서 바뀌었을 때만 다시 읽습니다.
  그래서 시세가 갱신돼도 사이트를 다시 배포하거나 재시작할 필요가 없습니다.
- 품목 목록·직접 판매가·관리자 지정 사진은 Supabase에서 1분마다 새로 읽습니다.
- 계산 결과는 데이터가 바뀔 때까지 저장해 두고 재사용합니다.
"""
import datetime as dt
import functools
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

import pandas as pd
import requests

from . import pricing as P
from .db import supabase_ready, supabase_request

ROOT = Path(__file__).resolve().parent.parent
LOCAL_DATA_FILE = ROOT / "prices_15days.json"
PRICE_DATA_URL = os.environ.get(
    "PRICE_DATA_URL",
    "https://raw.githubusercontent.com/qkdlrkf4321-stack/agriculture-price-app/main/prices_15days.json",
)
PRICE_REFRESH_SECONDS = int(os.environ.get("PRICE_REFRESH_SECONDS", "600"))
CATALOG_REFRESH_SECONDS = int(os.environ.get("CATALOG_REFRESH_SECONDS", "60"))
FIXTURE_FILE = os.environ.get("TODAYJANG_FIXTURE", "")  # 로컬 테스트용 (Supabase 없이)

KST = dt.timezone(dt.timedelta(hours=9))

_lock = threading.RLock()
_state = {
    "price_etag": None,
    "price_checked": 0.0,
    "price_version": 0,
    "latest_auction_date": None,
    "catalog": [],
    "manual_latest": {},
    "catalog_checked": 0.0,
    "catalog_version": 0,
    "catalog_sig": None,
    "sales": {},
}


# ------------------------------------------------------------
# 시세 데이터
# ------------------------------------------------------------
def _rows_to_df(raw):
    """기존 app.py의 load_data()와 같은 방식으로 표를 만듭니다."""
    if isinstance(raw, dict):
        if isinstance(raw.get("data"), list):
            raw = raw["data"]
        elif isinstance(raw.get("rows"), list):
            raw = raw["rows"]
    if not isinstance(raw, list):
        return pd.DataFrame()
    df = pd.DataFrame(raw)
    rename_map = {
        "PUM_MN_A": "item", "GET_DATE": "date", "G_NAME_A": "grade", "UNIT_QTY": "unit_qty",
        "U_NAME": "unit", "AV_P_A": "avg_price", "PAV_P_A": "previous_price",
        "P_PS_GUBUN": "market", "UNIT_CD": "unit_code", "GRADE_CD": "grade_code",
    }
    applicable = {o: n for o, n in rename_map.items() if o in df.columns and n not in df.columns}
    if applicable:
        df = df.rename(columns=applicable)
    for col, default in {"item": "", "date": "", "grade": "", "unit": "", "avg_price": 0,
                         "previous_price": 0, "market": ""}.items():
        if col not in df.columns:
            df[col] = default
    df["item"] = df["item"].fillna("").astype(str).str.strip()
    df["grade"] = df["grade"].fillna("").astype(str).str.strip()
    df["grade"] = df["grade"].map(P.normalize_grade)
    df["unit"] = df["unit"].fillna("").astype(str).str.strip()
    df["item_key"] = df["item"].map(P.clean_text)
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["avg_price"] = pd.to_numeric(df["avg_price"], errors="coerce").fillna(0)
    df["previous_price"] = pd.to_numeric(df["previous_price"], errors="coerce").fillna(0)
    df = df[df["market"].astype(str).str.strip() == "가락시장"].copy()
    df = df[df["avg_price"] > 0].copy()
    df = df[df["date"].notna()].copy()
    return df.sort_values(["item", "date"]).reset_index(drop=True)


def _install_df(df):
    with _lock:
        P.df = df
        P._df_item_groups = {k: g for k, g in df.groupby("item_key", sort=False)} if not df.empty else {}
        _state["latest_auction_date"] = df["date"].max() if not df.empty else None
        _state["price_version"] += 1
        _clear_calc_caches()


def _load_local():
    if LOCAL_DATA_FILE.exists():
        raw = json.loads(LOCAL_DATA_FILE.read_text(encoding="utf-8"))
        _install_df(_rows_to_df(raw))


def refresh_prices_if_needed(force=False):
    """GitHub의 최신 시세 파일이 바뀌었으면 다시 읽습니다. 실패하면 기존 데이터를 그대로 씁니다."""
    now = time.time()
    if not force and now - _state["price_checked"] < PRICE_REFRESH_SECONDS:
        return
    _state["price_checked"] = now
    if not PRICE_DATA_URL or PRICE_DATA_URL == "off":
        return
    try:
        headers = {"If-None-Match": _state["price_etag"]} if _state["price_etag"] else {}
        res = requests.get(PRICE_DATA_URL, headers=headers, timeout=(5, 30))
        if res.status_code == 304:
            return
        res.raise_for_status()
        raw = res.json()
        df = _rows_to_df(raw)
        if df.empty:
            return
        _install_df(df)
        _state["price_etag"] = res.headers.get("ETag")
    except Exception as exc:  # 네트워크 오류 시 기존 시세 유지
        print(f"[prices] 최신 시세 확인 실패, 기존 데이터 유지: {exc}", flush=True)


# ------------------------------------------------------------
# 품목 목록 · 직접 판매가 · 관리자 지정 사진 (Supabase)
# ------------------------------------------------------------
def _fetch_catalog_bundle():
    if FIXTURE_FILE:
        d = json.loads(Path(FIXTURE_FILE).read_text(encoding="utf-8"))
        return d.get("catalog") or [], d.get("manual") or [], d.get("photos") or [], d.get("sales") or []
    catalog = supabase_request("GET", "product_catalog", params={"select": "*", "order": "created_at.asc"})
    manual = supabase_request("GET", "manual_prices", params={"select": "*", "order": "effective_date.asc,saved_at.asc"})
    try:
        photos = supabase_request("GET", "product_photo_overrides", params={"select": "item_name,photo_file", "limit": "1000"})
    except Exception:
        photos = []
    try:
        sales = supabase_request("GET", "sale_items", params={"select": "item_name,sale_price", "active": "eq.true", "order": "created_at.asc"})
    except Exception:
        sales = []
    return catalog or [], manual or [], photos or [], sales or []


def refresh_catalog_if_needed(force=False):
    now = time.time()
    if not force and now - _state["catalog_checked"] < CATALOG_REFRESH_SECONDS:
        return
    _state["catalog_checked"] = now
    if not FIXTURE_FILE and not supabase_ready():
        return
    try:
        catalog, manual, photos, sales = _fetch_catalog_bundle()
    except Exception as exc:
        print(f"[prices] 품목 목록 확인 실패, 기존 목록 유지: {exc}", flush=True)
        return
    # 직접 판매가: 품목별 최신 1건 (기존 app.py와 같은 기준)
    latest = {}
    for row in manual:
        name = row.get("item", "")
        price = P.price_to_int(row.get("price"))
        if not name or price is None:
            continue
        key = (str(row.get("effective_date", "")), str(row.get("saved_at", "")))
        old = latest.get(name)
        if old is None or key >= old[0]:
            latest[name] = (key, row)
    manual_latest = {n: pair[1] for n, pair in latest.items()}
    overrides = {str(r["item_name"]): str(r["photo_file"]) for r in photos if r.get("photo_file")}
    sale_map = {}
    for r in sales:
        sp = P.price_to_int(r.get("sale_price"))
        if r.get("item_name") and sp:
            sale_map[str(r["item_name"])] = sp
    sig = json.dumps([catalog, manual_latest, overrides, sale_map], ensure_ascii=False, sort_keys=True, default=str)
    with _lock:
        if sig == _state["catalog_sig"]:
            return
        _state["catalog_sig"] = sig
        _state["catalog"] = catalog
        _state["manual_latest"] = manual_latest
        _state["sales"] = sale_map
        P.PHOTO_OVERRIDES.clear()
        P.PHOTO_OVERRIDES.update(overrides)
        _state["catalog_version"] += 1
        _clear_calc_caches()


def refresh_all():
    refresh_prices_if_needed()
    refresh_catalog_if_needed()


def start_background_refresh():
    """첫 화면은 기다리지 않도록, 확인 작업은 뒤에서 돌립니다."""
    def loop():
        while True:
            try:
                refresh_prices_if_needed()
                refresh_catalog_if_needed()
                # 손님이 기다리지 않도록 시세 화면 계산을 미리 해 둡니다.
                market_page_data()
                home_board()
            except Exception as exc:
                print(f"[prices] 백그라운드 갱신 오류: {exc}", flush=True)
            time.sleep(20)

    threading.Thread(target=loop, daemon=True).start()


def init():
    _load_local()
    refresh_catalog_if_needed(force=True)
    refresh_prices_if_needed(force=True)


# ------------------------------------------------------------
# 계산 결과 저장(캐시)
# ------------------------------------------------------------
_orig_rep = P.choose_representative_spec
_orig_info = P.get_price_info
_orig_purchase = P.get_market_price_for_purchase_date


@functools.lru_cache(maxsize=4096)
def _rep_cached(item):
    return _orig_rep(item)


@functools.lru_cache(maxsize=8192)
def _info_cached(item, grade, unit):
    return _orig_info(item, grade, unit)


P.choose_representative_spec = _rep_cached
P.get_price_info = _info_cached

_summary_cache = {}


def _clear_calc_caches():
    _rep_cached.cache_clear()
    _info_cached.cache_clear()
    _summary_cache.clear()


def version():
    return f'{_state["price_version"]}.{_state["catalog_version"]}'


def latest_auction_date():
    return _state["latest_auction_date"]


def active_catalog():
    return [x for x in _state["catalog"] if x.get("active", True) and x.get("name")]


def manual_latest(name):
    return _state["manual_latest"].get(name)


# ------------------------------------------------------------
# 화면용 데이터
# ------------------------------------------------------------
def photo_url(item_name):
    photo = P.resolve_produce_photo(item_name)
    if not photo:
        return ""
    if str(photo).startswith(("https://", "http://")):
        return photo
    return f"/assets/produce/{photo}"


def _change_text(change):
    if change is None:
        return "변동 정보 없음", "flat"
    if change > 0:
        return f"▲ {abs(change):.1f}%", "up"
    if change < 0:
        return f"▼ {abs(change):.1f}%", "down"
    return "보합", "flat"


def item_card(name, cat_item=None):
    """시세 화면 상품 카드 1개 (기존 app.py 카드와 같은 기준)."""
    cat_item = cat_item or {}
    mode = cat_item.get("price_mode") or "market"
    manual_only = mode == "manual"
    category = cat_item.get("category") or P.CATEGORY_MAP.get(name, "기타")
    latest = _state["latest_auction_date"]
    card = {
        "name": name,
        "category": str(category),
        "photo": photo_url(name),
        "manual": manual_only,
        "reference_only": name in P.REFERENCE_ONLY_ITEMS,
        "price": None,
        "date": "",
        "spec": "",
        "change_text": "",
        "change_class": "flat",
        "cart": {"item": name, "grade": "", "unit": "", "reference_price": None,
                 "reference_date": "", "reference_type": ""},
        "has_market": False,
        "line_key": uuid.uuid5(uuid.NAMESPACE_URL, name).hex[:10],
    }
    if manual_only:
        cur = manual_latest(name)
        card["price"] = P.price_to_int(cur.get("price")) if cur else None
        card["change_text"] = "직접 판매가"
        card["spec"] = cat_item.get("unit", "규격 미입력")  # 기존 사이트와 동일: 값이 비어 있으면 빈칸
        card["cart"].update({
            "unit": str(cat_item.get("unit", "") or ""),
            "reference_price": card["price"],
            "reference_date": cur.get("effective_date", "") if cur else "",
            "reference_type": "직접 판매 기준가격",
        })
        return card
    rep = P.choose_representative_spec(name)
    info = P.get_price_info(name, rep["grade"], rep["unit"]) if rep else None
    card["has_market"] = not P.get_item_rows(name).empty
    text, cls = _change_text(info.get("previous_change") if info else None)
    if info and info.get("anomaly"):
        text, cls = "가격 변동 큼", "warn"
    if info and latest is not None:
        lag = max(0, (latest.date() - info["date"].date()).days)
        if lag >= 3:
            text, cls = f"데이터 지연 {lag}일 · 확인 필요", "warn"
    card["change_text"] = text
    card["change_class"] = cls
    card["spec"] = f'{rep["grade"]} · {rep.get("display_unit", rep["unit"])}' if rep else "시장 시세"
    if info:
        card["price"] = P.price_to_int(info["current_price"])
        card["date"] = info["date"].strftime("%Y.%m.%d")
    card["cart"].update({
        "grade": rep.get("grade", "") if rep else "",
        "unit": rep.get("unit", "") if rep else "",
        "reference_price": card["price"],
        "reference_date": info["date"].strftime("%Y-%m-%d") if info else "",
        "reference_type": "가락시장 참고 경락가",
    })
    return card


def _garlic_ginger_sort_key(name):
    name = str(name)
    kg = re.search(r"\((\d+)\s*kg\)", name)
    kg = int(kg.group(1)) if kg else 0
    if "깐마늘" in name:
        grade = next((i for i, g in enumerate(("(대)", "(중)", "(소)")) if g in name), 3)
        return (0, grade, kg, name)
    if "냉동" in name:
        return (3, 0, kg, name)
    if "간마늘" in name:
        return (1, 0 if " A " in name else 1, kg, name)
    if "파지" in name:
        return (2, 0 if "A급" in name else 1, kg, name)
    if "깐생강" in name:
        return (4, 0, kg, name)
    if "간생강" in name:
        return (4, 1, kg, name)
    if "생강" in name:
        return (4, 2, kg, name)
    return (5, 0, kg, name)


def market_page_data():
    key = ("market", version())
    if key in _summary_cache:
        return _summary_cache[key]
    with _lock:
        catalog = active_catalog()
        by_name = {}
        for x in catalog:
            by_name.setdefault(x["name"], x)
        names = list(dict.fromkeys(x["name"] for x in catalog))
        cards = [item_card(n, by_name.get(n)) for n in names]
        grouped = {}
        for c in cards:
            grouped.setdefault(c["category"], []).append(c)
        order = [c for c in P.CATEGORY_OPTIONS if c != "전체" and c in grouped] + [c for c in grouped if c not in P.CATEGORY_OPTIONS]
        groups = []
        for cat in order:
            items = grouped[cat]
            if cat == "마늘/생강":
                items = sorted(items, key=lambda c: _garlic_ginger_sort_key(c["name"]))
            groups.append({"category": cat, "items": items})
        # 오늘의 세일상품: 원래 카테고리 카드를 복사해 할인가를 붙입니다(원래 칸에도 그대로 남음).
        card_by_name = {c["name"]: c for c in cards}
        sale_cards = []
        for sname, sprice in _state["sales"].items():
            base = card_by_name.get(sname)
            if not base:
                continue
            c = dict(base)
            c["cart"] = dict(base["cart"])
            c["category"] = P.SALE_CATEGORY
            c["orig_price"] = base.get("price")
            c["sale_price"] = sprice
            c["price"] = sprice
            c["discount"] = round((1 - sprice / base["price"]) * 100) if base.get("price") and base["price"] > sprice else None
            c["cart"].update({"reference_price": sprice, "reference_type": "오늘의 세일가"})
            c["change_text"], c["change_class"] = "오늘의 세일가", "sale"
            sale_cards.append(c)
        legacy = [g for g in groups if g["category"] == P.SALE_CATEGORY]
        if legacy:
            sale_cards += legacy[0]["items"]
            groups = [g for g in groups if g["category"] != P.SALE_CATEGORY]
        if sale_cards:
            groups.insert(0, {"category": P.SALE_CATEGORY, "items": sale_cards})

        # 오늘 시장 한눈에 보기 (기존과 같은 기준 품목)
        summary = []
        for item in P.TARGET_ITEMS:
            rep = P.choose_representative_spec(item)
            if not rep:
                continue
            info = P.get_price_info(item, rep["grade"], rep["unit"])
            if not info or info["previous_change"] is None:
                continue
            summary.append({
                "item": item,
                "change": info["previous_change"],
                "price": P.price_to_int(info["current_price"]),
                "spec": f'{rep["grade"]} · {rep.get("display_unit", rep["unit"])}',
                "date": info["date"].strftime("%Y.%m.%d"),
            })
        up = sorted(summary, key=lambda r: r["change"], reverse=True)[:3]
        down = sorted(summary, key=lambda r: r["change"])[:3]
        data = {"groups": groups, "count": len(cards), "up": up, "down": down,
                "categories": [g["category"] for g in groups]}
        _summary_cache[key] = data
        return data


def home_board():
    key = ("board", version())
    if key in _summary_cache:
        return _summary_cache[key]
    prefixes = ["오이", "애호박", "가지", "대파", "양파", "시금치", "깐쪽파"]
    names = [x["name"] for x in active_catalog() if x.get("price_mode", "market") == "market"]
    rows, latest = [], None
    for prefix in prefixes:
        if len(rows) >= 5:
            break
        cands = [n for n in names if prefix in n and not any(x in n for x in ("지오이", "장아찌", "소분", "누드", "고구마", "깐양", "단호박", "수입"))]
        cands.sort(key=lambda n: (0 if re.sub(r"\s*[\(/].*$", "", n).strip() == prefix else 1 if n.startswith(prefix) else 2,
                                  0 if ("(특" in n or "큰사이즈" in n) else 1))
        found = None
        for cand in cands:
            try:
                rep = P.choose_representative_spec(cand)
                info = P.get_price_info(cand, rep["grade"], rep["unit"]) if rep else None
            except Exception:
                rep = info = None
            if info and info.get("current_price"):
                found = (cand, rep, info)
                break
        if not found:
            continue
        name, rep, info = found
        change = info.get("previous_change")
        if change is None or abs(change) < 0.05:
            ctext, cclass = "보합", "flat"
        elif change > 0:
            ctext, cclass = f"▲ {abs(change):.1f}%", "up"
        else:
            ctext, cclass = f"▼ {abs(change):.1f}%", "down"
        spec = " · ".join(x for x in [str(rep.get("display_unit") or rep.get("unit", "")).strip(), str(rep.get("grade", "")).strip()] if x)
        latest = info["date"] if (latest is None or info["date"] > latest) else latest
        rows.append({"title": prefix + (" (수입)" if "수입" in name else ""), "spec": spec,
                     "price": P.price_to_int(info["current_price"]), "ctext": ctext, "cclass": cclass})
    data = {"rows": rows, "when": latest.strftime("%m.%d") if latest is not None else ""}
    _summary_cache[key] = data
    return data


def home_sale():
    """첫 화면 '오늘의 세일상품': 시세 화면과 같은 품목 카드(사진·장바구니·상세보기)."""
    for g in market_page_data()["groups"]:
        if g["category"] == P.SALE_CATEGORY:
            return {"items": g["items"]}
    return {"items": []}


def find_catalog_item(name):
    return next((x for x in _state["catalog"] if x.get("name") == name), None)


def item_detail(name):
    """상세 화면: 등급·규격 목록과 기본 선택값."""
    cat_item = find_catalog_item(name)
    if cat_item and cat_item.get("price_mode") == "manual":
        cur = manual_latest(name)
        return {"name": name, "manual": True, "category": cat_item.get("category", "기타"),
                "unit": cat_item.get("unit", "") or "", "photo": photo_url(name),
                "price": P.price_to_int(cur.get("price")) if cur else None,
                "effective_date": cur.get("effective_date", "") if cur else ""}
    item_df = P.get_item_rows(name)
    if item_df.empty:
        return None
    grade_order = ["특", "상", "중", "하"]
    grades = sorted({str(x).strip() for x in item_df["grade"].dropna().unique() if str(x).strip()},
                    key=lambda x: (grade_order.index(x) if x in grade_order else 99, x))
    rep = P.choose_representative_spec(name)
    default_grade = next((g for g in grade_order if g in grades), grades[0])
    units_by_grade = {}
    for g in grades:
        gdf = item_df[item_df["grade"].astype(str).str.strip() == g]
        units = [str(x).strip() for x in gdf["unit"].dropna().unique() if str(x).strip()]
        ordered = []
        for wanted in P.PREFERRED_UNITS.get(name, []):
            for actual in units:
                if P.unit_matches(actual, wanted) and actual not in ordered:
                    ordered.append(actual)
        ordered += [u for u in units if u not in ordered]
        units_by_grade[g] = ordered
    default_unit = units_by_grade[default_grade][0] if units_by_grade[default_grade] else ""
    if rep and rep["grade"] == default_grade:
        for u in units_by_grade[default_grade]:
            if P.unit_matches(u, rep["unit"]):
                default_unit = u
                break
    unit_labels = {}
    if name in ("가지 (상)", "가지 (특)"):
        for g, units in units_by_grade.items():
            for u in units:
                if P.unit_matches(u, "5키로상자"):
                    unit_labels[u] = "10kg 환산 (가락시장 5kg 기준)"
    return {"name": name, "manual": False,
            "category": (cat_item or {}).get("category") or P.CATEGORY_MAP.get(name, "기타"),
            "photo": photo_url(name), "grades": grades, "units_by_grade": units_by_grade,
            "default_grade": default_grade, "default_unit": default_unit, "unit_labels": unit_labels,
            "reference_only": name in P.REFERENCE_ONLY_ITEMS}


def price_detail(name, grade, unit, purchase_date=None):
    info = P.get_price_info(name, grade, unit)
    if not info:
        return None
    item_df = P.get_item_rows(name)
    gdf = item_df[(item_df["grade"].astype(str).str.strip() == grade) & item_df["unit"].apply(lambda x: P.unit_matches(x, unit))]
    daily = (gdf.groupby("date", as_index=False)["avg_price"].mean().sort_values("date"))

    def convert(v):
        # 위에 크게 보이는 가격과 같은 판매 규격 기준으로 환산합니다 (예: 가지 5kg → 10kg).
        if name in P.POTATO_10KG_ITEMS:
            v = v / 2 + 2000
        if name in P.PRICE_ADJUSTMENTS:
            mul, add = P.PRICE_ADJUSTMENTS[name]
            v = v * mul + add
        return v * P.PRICE_MULTIPLIERS.get(name, 1.0)

    history = [{"date": d.strftime("%Y-%m-%d"), "price": P.price_to_int(convert(p))} for d, p in zip(daily["date"], daily["avg_price"])]
    out = {
        "price": P.price_to_int(info["current_price"]),
        "date": info["date"].strftime("%Y-%m-%d"),
        "previous_change": info["previous_change"],
        "recent_average": P.price_to_int(info["recent_average"]) if info["recent_average"] is not None else None,
        "average_change": info["average_change"],
        "history": history,
        "unit_display": unit,
    }
    if purchase_date and name not in P.REFERENCE_ONLY_ITEMS:
        pm = _orig_purchase(name, grade, unit, purchase_date)
        out["purchase_market"] = ({"price": P.price_to_int(pm["market_price"]),
                                   "auction_date": pm["auction_date"].strftime("%Y-%m-%d")} if pm else None)
    return out


def current_reference(name, grade, unit):
    """지난 주문 다시 담기: 현재 시세로 다시 조회."""
    try:
        info = P.get_price_info(name, grade, unit)
        if info:
            return P.price_to_int(info.get("current_price")), info["date"].strftime("%Y-%m-%d")
    except Exception:
        pass
    return None, ""
