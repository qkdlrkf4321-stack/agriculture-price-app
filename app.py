import json
import re
import datetime as dt
from pathlib import Path

import pandas as pd
import streamlit as st


# ============================================================
# 기본 설정
# ============================================================

st.set_page_config(
    page_title="오늘의 농산물 시세",
    page_icon="🌱",
    layout="wide",
)

DATA_FILE = Path(__file__).parent / "prices_15days.json"
PURCHASE_FILE = Path(__file__).parent / "purchase_records.json"




@st.cache_resource
def get_supabase_client():
    """Use Supabase when configured; keep JSON storage for local runs."""
    try:
        config = st.secrets.get("supabase", {})
        url = config.get("url", "")
        key = config.get("key", "")
    except Exception:
        return None

    if not url or not key:
        return None

    from supabase import create_client
    return create_client(url, key)


def purchase_record_key(record):
    """같은 구매내용인지 판별하는 기준입니다."""
    return (
        record.get("purchase_date", ""),
        record.get("item", ""),
        record.get("grade", ""),
        record.get("unit", ""),
        price_to_int(record.get("purchase_price", 0)),
        float(record.get("quantity", 0)),
    )


def load_purchase_records():
    """저장된 구매기록을 불러오고 완전히 같은 중복 기록은 하나로 정리합니다."""
    client = get_supabase_client()
    if client:
        response = (
            client.table("purchase_records")
            .select("*")
            .order("purchase_date")
            .order("id")
            .execute()
        )
        data = response.data or []
    else:
        if not PURCHASE_FILE.exists():
            return []
        try:
            data = json.loads(PURCHASE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return []

    if not isinstance(data, list):
        return []

    unique = []
    seen = set()
    for record in data:
        if not isinstance(record, dict):
            continue
        key = purchase_record_key(record)
        if key in seen:
            continue
        seen.add(key)
        unique.append(record)
    return unique


def delete_purchase_record(index):
    """구매기록의 지정된 항목을 삭제합니다."""
    records = load_purchase_records()
    if 0 <= index < len(records):
        client = get_supabase_client()
        if client:
            record_id = records[index].get("id")
            if record_id is None:
                return False
            client.table("purchase_records").delete().eq("id", record_id).execute()
            return True

        records.pop(index)
        PURCHASE_FILE.write_text(
            json.dumps(records, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return True
    return False


def save_purchase_record(record):
    """같은 구매내용이 이미 있으면 다시 저장하지 않습니다."""
    records = load_purchase_records()
    new_key = purchase_record_key(record)

    for existing in records:
        if purchase_record_key(existing) == new_key:
            return False

    client = get_supabase_client()
    if client:
        client.table("purchase_records").insert(record).execute()
        return True

    records.append(record)

    PURCHASE_FILE.write_text(
        json.dumps(records, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return True


# ============================================================
# 화면에 보여줄 품목
# ============================================================

TARGET_ITEMS = [
    "양파",
    "대파",
    "감자",
    "당근",
    "배추",
    "무",
    "양배추",
    "오이",
    "애호박",
    "시금치",
    "상추",
    "깻잎",
    "부추",
    "열무",
    "얼갈이",
    "브로콜리",
    "피망",
    "파프리카",
    "토마토",
]


# 사용자가 보는 이름 → 서울 데이터의 실제 품목명
ITEM_ALIASES = {
    "오이": ["백다다기오이"],
    "대파": ["대파(일반)", "대파"],
    "부추": ["부추(일반)", "부추"],
    "얼갈이": ["배추얼갈이", "얼갈이"],
    "피망": ["피망", "청피망"],
    "파프리카": ["파프리카"],
    "토마토": ["토마토", "방울토마토(일반)", "방울토마토"],
}


# 대표 규격 우선순위
PREFERRED_UNITS = {
    "양파": ["15키로", "12키로", "20키로", "10키로"],
    "대파": ["1키로단", "1단", "2키로", "5키로"],
    "감자": ["20키로상자", "20키로", "10키로상자", "10키로"],
    "당근": ["20키로상자", "10키로상자", "10키로"],
    "배추": ["8키로상자", "8키로", "10키로", "12키로"],
    "무": ["20키로", "10키로", "5키로"],
    "양배추": ["8키로망", "8키로", "10키로"],
    "오이": ["10키로상자", "10키로", "5키로"],
    "애호박": ["20키로", "10키로", "5키로"],
    "시금치": ["4키로", "2키로", "1키로"],
    "상추": ["4키로", "2키로", "1키로"],
    "깻잎": ["100속", "50속"],
    "부추": ["500그램단", "500그램"],
    "열무": ["4키로상자", "2키로상자"],
    "얼갈이": ["4키로상자", "8키로상자"],
    "브로콜리": ["8키로상자", "10키로상자"],
    "피망": ["10키로상자"],
    "파프리카": ["5키로상자", "10키로상자"],
    "토마토": ["10키로상자", "5키로상자"],
}


# ============================================================
# 스타일
# ============================================================

st.markdown(
    """
<style>
.main-title {
    font-size: 34px;
    font-weight: 800;
    margin-bottom: 4px;
}

.sub-title {
    color: #777;
    font-size: 14px;
    margin-bottom: 18px;
}

.info-box {
    background: #eef6ff;
    border-radius: 10px;
    padding: 12px 16px;
    color: #35516b;
    font-size: 13px;
    margin-bottom: 26px;
}

.section-title {
    font-size: 25px;
    font-weight: 800;
    margin-top: 12px;
    margin-bottom: 5px;
}

.section-sub {
    color: #888;
    font-size: 13px;
    margin-bottom: 14px;
}

.price-card {
    border: 1px solid #e5e7eb;
    border-radius: 12px;
    padding: 14px 16px 12px 16px;
    background: white;
    margin-bottom: 12px;
}

.item-name {
    font-size: 21px;
    font-weight: 800;
}

.item-spec {
    color: #999;
    font-size: 12px;
    margin-top: 5px;
}

.item-price {
    font-size: 25px;
    font-weight: 800;
    margin-top: 10px;
}

.item-change {
    font-size: 12px;
    margin-top: 5px;
}

.item-average {
    color: #999;
    font-size: 11px;
    margin-top: 5px;
}

.no-data {
    background: #fffde7;
    border-radius: 8px;
    padding: 13px;
    color: #9a7b00;
    font-size: 12px;
}

.detail-name {
    font-size: 32px;
    font-weight: 800;
}

.detail-price {
    font-size: 38px;
    font-weight: 800;
}

.small-gray {
    color: #888;
    font-size: 12px;
}
</style>
""",
    unsafe_allow_html=True,
)


# ============================================================
# 공통 함수
# ============================================================

def clean_text(value):
    if value is None:
        return ""
    if pd.isna(value):
        return ""
    return str(value).strip().lower().replace(" ", "").replace("\u3000", "")


def price_to_int(value):
    """화면/계산/저장에 사용하는 가격을 동일한 원 단위로 맞춥니다."""
    if value is None or pd.isna(value):
        return None
    try:
        return int(float(value) + 0.5)
    except Exception:
        return None


def format_price(value):
    if value is None or pd.isna(value):
        return "-"
    try:
        rounded = price_to_int(value)
        return "-" if rounded is None else f"{rounded:,}원"
    except Exception:
        return "-"


def format_percent(value):
    if value is None or pd.isna(value):
        return "-"
    try:
        return f"{float(value):+.1f}%"
    except Exception:
        return "-"


def normalize_unit(value):
    text = str(value or "").strip()
    text = text.replace(" ", "")
    return text


def actual_item_names(display_item):
    names = [display_item]
    names.extend(ITEM_ALIASES.get(display_item, []))
    return names


def item_matches(value, display_item):
    source = clean_text(value)
    if not source:
        return False

    for name in actual_item_names(display_item):
        target = clean_text(name)
        if source == target:
            return True

    return False


def unit_matches(actual_unit, wanted_unit):
    a = clean_text(actual_unit)
    b = clean_text(wanted_unit)

    if not a or not b:
        return False

    if a == b:
        return True

    # "20키로상자"와 "20키로"처럼 API 표현이 조금 다른 경우
    if b in a:
        return True

    return False


# ============================================================
# 데이터 읽기
# ============================================================

@st.cache_data(ttl=3600)
def load_data():
    if not DATA_FILE.exists():
        return pd.DataFrame()

    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return pd.DataFrame()

    if isinstance(raw, dict):
        if isinstance(raw.get("data"), list):
            raw = raw["data"]
        elif isinstance(raw.get("rows"), list):
            raw = raw["rows"]

    if not isinstance(raw, list):
        return pd.DataFrame()

    df = pd.DataFrame(raw)

    rename_map = {
        "PUM_MN_A": "item",
        "GET_DATE": "date",
        "G_NAME_A": "grade",
        "UNIT_QTY": "unit_qty",
        "U_NAME": "unit",
        "AV_P_A": "avg_price",
        "PAV_P_A": "previous_price",
        "P_PS_GUBUN": "market",
        "UNIT_CD": "unit_code",
        "GRADE_CD": "grade_code",
    }

    for old, new in rename_map.items():
        if old in df.columns and new not in df.columns:
            df.rename(columns={old: new}, inplace=True)

    for col, default in {
        "item": "",
        "date": "",
        "grade": "",
        "unit": "",
        "avg_price": 0,
        "previous_price": 0,
        "market": "",
    }.items():
        if col not in df.columns:
            df[col] = default

    df["item"] = df["item"].fillna("").astype(str).str.strip()
    df["grade"] = df["grade"].fillna("").astype(str).str.strip()
    df["unit"] = df["unit"].fillna("").astype(str).str.strip()

    df["date"] = pd.to_datetime(df["date"], errors="coerce")

    df["avg_price"] = pd.to_numeric(
        df["avg_price"], errors="coerce"
    ).fillna(0)

    df["previous_price"] = pd.to_numeric(
        df["previous_price"], errors="coerce"
    ).fillna(0)

    df = df[df["avg_price"] > 0].copy()
    df = df[df["date"].notna()].copy()

    return df.sort_values(["item", "date"]).reset_index(drop=True)


df = load_data()

if df.empty:
    st.error("prices_15days.json 데이터를 읽을 수 없습니다.")
    st.stop()


# ============================================================
# 실제 데이터 날짜
# ============================================================

latest_auction_date = df["date"].max()
latest_auction_text = latest_auction_date.strftime("%Y.%m.%d")

sales_date = latest_auction_date + pd.Timedelta(days=1)
sales_date_text = sales_date.strftime("%Y.%m.%d")


# ============================================================
# 대표 규격 찾기
# ============================================================

def choose_representative_spec(display_item):
    item_df = df[
        df["item"].apply(lambda x: item_matches(x, display_item))
    ].copy()

    if item_df.empty:
        return None

    latest_date = item_df["date"].max()

    latest_df = item_df[
        item_df["date"] == latest_date
    ].copy()

    latest_df = latest_df[
        latest_df["avg_price"] > 0
    ].copy()

    if latest_df.empty:
        return None

    # 상급 우선
    grade_order = ["상", "중", "하"]

    for grade in grade_order:
        grade_df = latest_df[
            latest_df["grade"].astype(str).str.strip() == grade
        ].copy()

        if grade_df.empty:
            continue

        # 사용자가 정한 대표 규격 우선
        preferred = PREFERRED_UNITS.get(display_item, [])

        for wanted in preferred:
            matched = grade_df[
                grade_df["unit"].apply(
                    lambda x: unit_matches(x, wanted)
                )
            ].copy()

            if not matched.empty:
                matched = matched.sort_values(
                    "avg_price",
                    ascending=False
                )
                row = matched.iloc[0]
                return {
                    "item": display_item,
                    "api_item": row["item"],
                    "grade": row["grade"],
                    "unit": row["unit"],
                    "date": row["date"],
                }

        # 선호 규격이 없으면 해당 등급에서 거래량/행 수가 많은 규격
        counts = (
            grade_df.groupby("unit")
            .size()
            .sort_values(ascending=False)
        )

        if not counts.empty:
            selected_unit = counts.index[0]
            matched = grade_df[
                grade_df["unit"] == selected_unit
            ].copy()

            row = matched.sort_values(
                "avg_price",
                ascending=False
            ).iloc[0]

            return {
                "item": display_item,
                "api_item": row["item"],
                "grade": row["grade"],
                "unit": row["unit"],
                "date": row["date"],
            }

    return None


# ============================================================
# 선택된 규격의 가격 정보
# ============================================================

def get_price_info(display_item, grade, unit):
    """선택한 품목/등급/규격의 최신 가격 정보를 계산합니다.

    같은 날짜에 여러 경락행이 있으면 먼저 '하루 평균'을 만들고,
    그 하루 평균을 기준으로 전 경매 대비와 최근 7회 평균을 계산합니다.
    """
    item_df = df[
        df["item"].apply(lambda x: item_matches(x, display_item))
    ].copy()

    if item_df.empty:
        return None

    result = item_df[
        (item_df["grade"].astype(str).str.strip() == str(grade).strip())
        & item_df["unit"].apply(lambda x: unit_matches(x, unit))
        & (pd.to_numeric(item_df["avg_price"], errors="coerce") > 0)
    ].copy()

    if result.empty:
        return None

    result["avg_price"] = pd.to_numeric(
        result["avg_price"], errors="coerce"
    )
    result = result.dropna(subset=["avg_price"])

    # 같은 날짜의 여러 경락행을 하루 대표가격 1개로 통합
    daily = (
        result.groupby("date", as_index=False)["avg_price"]
        .mean()
        .sort_values("date")
    )

    if daily.empty:
        return None

    latest_date = daily["date"].max()
    current_price = float(
        daily.loc[daily["date"] == latest_date, "avg_price"].iloc[0]
    )

    previous = daily[daily["date"] < latest_date]
    previous_price = (
        float(previous.iloc[-1]["avg_price"])
        if not previous.empty else None
    )

    previous_change = None
    if previous_price and previous_price > 0:
        previous_change = (
            (current_price - previous_price)
            / previous_price
            * 100
        )

    # '최근 7회'는 거래가 있었던 실제 경매일 7회 기준
    recent_7 = daily.tail(7)
    recent_average = (
        float(recent_7["avg_price"].mean())
        if not recent_7.empty else None
    )

    average_change = None
    if recent_average and recent_average > 0:
        average_change = (
            (current_price - recent_average)
            / recent_average
            * 100
        )

    return {
        "current_price": current_price,
        "previous_price": previous_price,
        "previous_change": previous_change,
        "recent_average": recent_average,
        "average_change": average_change,
        "date": latest_date,
    }


def get_market_price_for_purchase_date(display_item, grade, unit, purchase_date):
    """구매일에 실제 적용할 시장가격을 찾습니다.

    가락시장 경매는 전날 저녁에 이루어진다는 앱의 업무 규칙에 따라
    구매일보다 이전(또는 구매일 직전)의 실제 경매일을 사용합니다.
    예: 10/1 구매 → 9/30 저녁 경매가격.
    휴장일이면 그보다 앞선 최근 실제 경매일을 사용합니다.
    """
    item_df = df[
        df["item"].apply(lambda x: item_matches(x, display_item))
    ].copy()

    if item_df.empty:
        return None

    result = item_df[
        (item_df["grade"].astype(str).str.strip() == str(grade).strip())
        & item_df["unit"].apply(lambda x: unit_matches(x, unit))
        & (pd.to_numeric(item_df["avg_price"], errors="coerce") > 0)
    ].copy()

    if result.empty:
        return None

    result["avg_price"] = pd.to_numeric(
        result["avg_price"], errors="coerce"
    )
    result = result.dropna(subset=["avg_price"])

    # 구매일 전날까지의 실제 경매일만 후보로 사용
    purchase_ts = pd.Timestamp(purchase_date)
    candidates = result[result["date"] < purchase_ts].copy()

    if candidates.empty:
        return None

    auction_date = candidates["date"].max()
    daily_rows = candidates[candidates["date"] == auction_date]

    market_price = float(daily_rows["avg_price"].mean())

    return {
        "market_price": market_price,
        "auction_date": auction_date,
        "sales_date": auction_date + pd.Timedelta(days=1),
    }


# ============================================================
# 세션 상태
# ============================================================

if "selected_item" not in st.session_state:
    st.session_state.selected_item = None

if "show_purchase_dashboard" not in st.session_state:
    st.session_state.show_purchase_dashboard = False


# ============================================================
# 내 구매 현황 화면
# ============================================================

if st.session_state.show_purchase_dashboard and not st.session_state.selected_item:
    if st.button("← 오늘 시세로 돌아가기"):
        st.session_state.show_purchase_dashboard = False
        st.rerun()

    st.markdown('<div class="detail-name">📒 내 구매 현황</div>', unsafe_allow_html=True)
    st.caption("저장한 구매기록을 기준으로 내 구매가격과 당시 시장가격을 한눈에 확인합니다.")

    records = load_purchase_records()
    clean_records = []
    for r in records:
        if not isinstance(r, dict):
            continue
        pp = price_to_int(r.get("purchase_price", 0))
        mp = price_to_int(r.get("market_price", 0))
        if not r.get("purchase_date") or not r.get("item") or not pp or not mp:
            continue
        rr = dict(r)
        rr["purchase_price_num"] = pp
        rr["market_price_num"] = mp
        rr["difference"] = pp - mp
        rr["difference_percent"] = (pp - mp) / mp * 100
        clean_records.append(rr)

    if not clean_records:
        st.info("아직 저장된 구매기록이 없습니다. 품목 상세페이지에서 구매가격을 저장해 보세요.")
        st.stop()

    purchase_df = pd.DataFrame(clean_records)
    purchase_df["purchase_date_dt"] = pd.to_datetime(purchase_df["purchase_date"], errors="coerce")
    purchase_df = purchase_df.dropna(subset=["purchase_date_dt"]).sort_values("purchase_date_dt", ascending=False)

    period = st.selectbox(
        "분석 기간",
        ["전체 기간", "최근 30일", "최근 90일"],
        key="purchase_dashboard_period",
    )

    if period == "최근 30일":
        cutoff = pd.Timestamp(dt.date.today()) - pd.Timedelta(days=30)
        view_df = purchase_df[purchase_df["purchase_date_dt"] >= cutoff].copy()
    elif period == "최근 90일":
        cutoff = pd.Timestamp(dt.date.today()) - pd.Timedelta(days=90)
        view_df = purchase_df[purchase_df["purchase_date_dt"] >= cutoff].copy()
    else:
        view_df = purchase_df.copy()

    if view_df.empty:
        st.info("선택한 기간에 저장된 구매기록이 없습니다.")
        st.stop()

    item_count = view_df["item"].nunique()
    purchase_count = len(view_df)
    spec_count = view_df[["item", "grade", "unit"]].fillna("").drop_duplicates().shape[0]
    latest_purchase = view_df["purchase_date_dt"].max().strftime("%Y-%m-%d")

    st.markdown("### 내 구매 요약")
    summary_cols = st.columns(4)
    with summary_cols[0]:
        st.metric("구매 횟수", f"{purchase_count}회")
    with summary_cols[1]:
        st.metric("구매 품목", f"{item_count}종")
    with summary_cols[2]:
        st.metric("품목·등급·규격 조합", f"{spec_count}개")
    with summary_cols[3]:
        st.metric("최근 구매일", latest_purchase)

    st.caption("가격 비교는 품목·등급·규격이 같은 구매기록끼리 묶어 계산합니다.")
    st.divider()

    st.markdown("### 품목·규격별 구매 현황")
    item_summary = (
        view_df.assign(
            grade=view_df["grade"].fillna("미입력"),
            unit=view_df["unit"].fillna("미입력"),
        )
        .groupby(["item", "grade", "unit"], as_index=False, dropna=False)
        .agg(
            구매횟수=("purchase_price_num", "size"),
            평균구매가격=("purchase_price_num", "mean"),
            평균시장가격=("market_price_num", "mean"),
        )
    )
    item_summary["차이"] = item_summary["평균구매가격"] - item_summary["평균시장가격"]
    item_summary["차이율"] = item_summary["차이"] / item_summary["평균시장가격"] * 100

    def purchase_status(row):
        if row["구매횟수"] < 2:
            return f"관찰 중 · {row['구매횟수']}회 기록"
        if row["차이"] > 0:
            return "🔴 시장가격보다 높음"
        if row["차이"] < 0:
            return "🟢 시장가격보다 낮음"
        return "⚪ 시장가격과 같음"

    item_summary["자동 비교"] = item_summary.apply(purchase_status, axis=1)
    item_summary["구매횟수표시"] = item_summary["구매횟수"].apply(lambda n: f"{n}회")
    item_summary["차이율표시"] = item_summary["차이율"].apply(lambda x: f"{x:+.1f}%")

    st.markdown("### 시장가격 대비 자동 확인")
    st.caption("같은 품목·등급·규격의 평균 구매가격과 시장가격을 비교합니다. 구매기록이 1회면 추세 판단 없이 관찰 중으로 표시합니다.")
    status_view = item_summary[
        ["자동 비교", "item", "grade", "unit", "구매횟수표시", "차이율표시"]
    ].rename(
        columns={
            "item": "품목",
            "grade": "등급",
            "unit": "규격",
            "구매횟수표시": "구매횟수",
            "차이율표시": "시장 대비 차이율",
        }
    )
    st.dataframe(status_view, use_container_width=True, hide_index=True)
    item_summary = item_summary.drop(columns=["자동 비교", "구매횟수표시", "차이율표시"])

    item_summary["평균구매가격"] = item_summary["평균구매가격"].apply(format_price)
    item_summary["평균시장가격"] = item_summary["평균시장가격"].apply(format_price)
    item_summary["차이"] = item_summary["차이"].apply(lambda x: f"{x:+,.0f}원")
    item_summary["차이율"] = item_summary["차이율"].apply(lambda x: f"{x:+.1f}%")

    st.dataframe(
        item_summary.rename(
            columns={
                "item": "품목",
                "grade": "등급",
                "unit": "규격",
                "구매횟수": "구매횟수",
                "평균구매가격": "평균 내 구매가격",
                "평균시장가격": "평균 시장가격",
                "차이": "가격 차이",
                "차이율": "차이율",
            }
        ),
        use_container_width=True,
        hide_index=True,
    )

    st.divider()
    st.markdown("### 내 구매가격 추이")
    trend_source = view_df.copy()
    trend_source["grade"] = trend_source["grade"].fillna("미입력")
    trend_source["unit"] = trend_source["unit"].fillna("미입력")
    spec_options = {}
    for item, grade, unit in trend_source[["item", "grade", "unit"]].drop_duplicates().itertuples(index=False, name=None):
        spec_options[f"{item} · {grade} · {unit}"] = (item, grade, unit)

    selected_spec_label = st.selectbox(
        "그래프로 볼 품목·등급·규격",
        list(spec_options.keys()),
        key="purchase_trend_spec",
    )
    selected_spec = spec_options[selected_spec_label]
    selected_trend = trend_source[
        (trend_source["item"] == selected_spec[0])
        & (trend_source["grade"] == selected_spec[1])
        & (trend_source["unit"] == selected_spec[2])
    ]
    trend = (
        selected_trend.groupby("purchase_date_dt", as_index=False)
        .agg(
            내_구매가격=("purchase_price_num", "mean"),
            당시_시장가격=("market_price_num", "mean"),
        )
        .sort_values("purchase_date_dt")
        .set_index("purchase_date_dt")
    )
    trend.index.name = "구매일"
    trend = trend.rename(columns={"내_구매가격": "내 구매가격", "당시_시장가격": "당시 시장가격"})
    st.caption("같은 품목·등급·규격의 기록만 날짜별 평균으로 묶어 비교합니다. 같은 날 여러 번 기록했다면 그날 평균을 표시합니다.")
    st.line_chart(trend, use_container_width=True)
    if len(trend) < 2:
        st.info("추이를 비교하려면 서로 다른 구매일의 기록이 2건 이상 필요합니다.")

    st.divider()
    st.markdown("### 최근 구매기록")

    recent = view_df.head(20).copy()
    recent["구매일"] = recent["purchase_date_dt"].dt.strftime("%Y-%m-%d")
    recent["내 구매가격"] = recent["purchase_price_num"].apply(format_price)
    recent["시장가격"] = recent["market_price_num"].apply(format_price)
    recent["차이"] = recent["difference"].apply(lambda x: f"{x:+,.0f}원")
    recent["차이율"] = recent["difference_percent"].apply(lambda x: f"{x:+.1f}%")

    st.dataframe(
        recent[["구매일", "item", "grade", "unit", "내 구매가격", "시장가격", "차이", "차이율"]].rename(
            columns={"item": "품목", "grade": "등급", "unit": "규격"}
        ),
        use_container_width=True,
        hide_index=True,
    )

    st.stop()


# ============================================================
# 상세 화면
# ============================================================

if st.session_state.selected_item:

    selected_item = st.session_state.selected_item

    if st.button("← 전체 품목으로 돌아가기"):
        st.session_state.selected_item = None
        st.rerun()

    st.markdown(
        f'<div class="detail-name">{selected_item}</div>',
        unsafe_allow_html=True,
    )

    st.caption(
        f"{sales_date_text} 판매 기준 · "
        f"{latest_auction_text} 저녁 경매 기준"
    )

    item_df = df[
        df["item"].apply(
            lambda x: item_matches(x, selected_item)
        )
    ].copy()

    if item_df.empty:
        st.warning("해당 품목의 가격 데이터가 없습니다.")
        st.stop()

    grades = [
        str(x).strip()
        for x in item_df["grade"].dropna().unique()
        if str(x).strip()
    ]

    grade_order = ["상", "중", "하"]

    grades = sorted(
        grades,
        key=lambda x: (
            grade_order.index(x)
            if x in grade_order
            else 99,
            x,
        ),
    )

    default_grade = "상" if "상" in grades else grades[0]

    selected_grade = st.selectbox(
        "등급",
        grades,
        index=grades.index(default_grade),
    )

    grade_df = item_df[
        item_df["grade"].astype(str).str.strip() == selected_grade
    ].copy()

    units = [
        str(x).strip()
        for x in grade_df["unit"].dropna().unique()
        if str(x).strip()
    ]

    preferred = PREFERRED_UNITS.get(selected_item, [])

    ordered_units = []

    for wanted in preferred:
        for actual in units:
            if unit_matches(actual, wanted) and actual not in ordered_units:
                ordered_units.append(actual)

    for actual in units:
        if actual not in ordered_units:
            ordered_units.append(actual)

    # 상세 화면도 홈 카드와 동일한 대표 규격을 기본 선택합니다.
    representative_detail = choose_representative_spec(selected_item)
    default_unit_index = 0

    if representative_detail and representative_detail["grade"] == selected_grade:
        rep_unit = representative_detail["unit"]
        for i, actual in enumerate(ordered_units):
            if unit_matches(actual, rep_unit):
                default_unit_index = i
                break

    selected_unit = st.selectbox(
        "규격",
        ordered_units,
        index=default_unit_index,
    )

    info = get_price_info(
        selected_item,
        selected_grade,
        selected_unit,
    )

    if info is None:
        st.warning("선택한 규격의 가격 데이터가 없습니다.")
        st.stop()

    st.markdown(
        f'<div class="detail-price">{format_price(info["current_price"])}</div>',
        unsafe_allow_html=True,
    )

    if info["previous_change"] is not None:
        change = info["previous_change"]

        if change > 0:
            st.markdown(
                f"🔴 ▲ {change:.1f}% · 전 경매 대비"
            )
        elif change < 0:
            st.markdown(
                f"🔵 ▼ {abs(change):.1f}% · 전 경매 대비"
            )
        else:
            st.markdown("⚪ 변동 없음")

    if info["recent_average"] is not None:
        st.write(
            f"최근 7회 평균 {format_price(info['recent_average'])}"
        )

        if info["average_change"] is not None:
            avg_change = info["average_change"]

            if avg_change > 0:
                st.write(
                    f"현재 가격이 최근 7회 평균보다 "
                    f"{avg_change:.1f}% 높습니다."
                )
            elif avg_change < 0:
                st.write(
                    f"현재 가격이 최근 7회 평균보다 "
                    f"{abs(avg_change):.1f}% 낮습니다."
                )
            else:
                st.write("현재 가격이 최근 7회 평균과 같습니다.")

    st.divider()

    # ========================================================
    # 내 구매가격 비교
    # ========================================================
    st.subheader("💰 내가 산 가격과 비교")
    st.caption("오늘 시장가격과 실제 구매가격을 비교해 볼 수 있습니다.")

    purchase_price_input = st.number_input(
        "내가 실제로 구매한 가격 (원)",
        min_value=0,
        value=0,
        step=100,
        key=f"purchase_price_{selected_item}_{selected_grade}_{selected_unit}",
    )

    purchase_date = st.date_input(
        "구매일",
        value=dt.date.today(),
        key=f"purchase_date_{selected_item}_{selected_grade}_{selected_unit}",
    )

    # 구매일에 실제로 적용되는 시장가격을 별도로 계산합니다.
    purchase_market = get_market_price_for_purchase_date(
        selected_item,
        selected_grade,
        selected_unit,
        purchase_date,
    )

    if purchase_market is None:
        st.warning(
            "선택한 구매일보다 이전에 해당 규격의 실제 경매 데이터가 없습니다."
        )
    else:
        market_price = price_to_int(purchase_market["market_price"])
        purchase_price = price_to_int(purchase_price_input)

        st.caption(
            f"구매일 {purchase_date.strftime('%Y.%m.%d')} 기준 · "
            f"{purchase_market['auction_date'].strftime('%Y.%m.%d')} 저녁 경매가격 적용"
        )

        if purchase_price is not None and purchase_price > 0 and market_price:
            difference = purchase_price - market_price
            difference_percent = difference / market_price * 100

            st.markdown("#### 구매가격 비교")
            compare_cols = st.columns(3)

            with compare_cols[0]:
                st.metric("내 구매가격", format_price(purchase_price))

            with compare_cols[1]:
                st.metric("당시 시장가격", format_price(market_price))

            with compare_cols[2]:
                if difference > 0:
                    st.metric(
                        "시장가격과 차이",
                        format_price(difference),
                        f"+{difference_percent:.1f}%",
                    )
                elif difference < 0:
                    st.metric(
                        "시장가격과 차이",
                        format_price(abs(difference)),
                        f"{difference_percent:.1f}%",
                    )
                else:
                    st.metric("시장가격과 차이", "동일", "0.0%")

            if difference > 0:
                st.warning(
                    f"당시 시장가격보다 {format_price(difference)} "
                    f"({difference_percent:.1f}%) 높은 가격으로 구매했습니다."
                )
            elif difference < 0:
                st.success(
                    f"당시 시장가격보다 {format_price(abs(difference))} "
                    f"({abs(difference_percent):.1f}%) 낮은 가격으로 구매했습니다."
                )
            else:
                st.info("당시 시장가격과 같은 가격으로 구매했습니다.")

            st.markdown("#### 구매기록 저장")

            can_save = purchase_price > 0

            if st.button(
                "💾 이 구매내용 저장",
                type="primary",
                disabled=not can_save,
                key=f"save_purchase_{selected_item}_{selected_grade}_{selected_unit}",
            ):
                record = {
                    "purchase_date": purchase_date.isoformat(),
                    "item": selected_item,
                    "grade": selected_grade,
                    "unit": selected_unit,
                    "purchase_price": float(purchase_price),
                    "market_price": market_price,
                    "market_auction_date": purchase_market["auction_date"].strftime("%Y-%m-%d"),
                    "difference": difference,
                    "difference_percent": difference_percent,
                    "saved_at": dt.datetime.now().isoformat(timespec="seconds"),
                }

                saved = save_purchase_record(record)

                if saved:
                    st.success(
                        f"{purchase_date.strftime('%Y.%m.%d')} 구매기록을 저장했습니다."
                    )
                else:
                    st.info(
                        "같은 구매내용이 이미 저장되어 있습니다. 중복 저장하지 않았습니다."
                    )

    st.divider()

    # ========================================================
    # 내 구매기록
    # ========================================================
    st.subheader("📒 내 구매기록")
    records = load_purchase_records()
    item_records = [
        (idx, r) for idx, r in enumerate(records)
        if r.get("item") == selected_item
        and r.get("grade") == selected_grade
        and unit_matches(r.get("unit", ""), selected_unit)
    ]

    if item_records:
        # 최신 구매일이 위로 오도록 정렬
        item_records = sorted(
            item_records,
            key=lambda x: str(x[1].get("purchase_date", "")),
            reverse=True,
        )

        header = st.columns([1.2, 1.15, 1.15, 1.0, 1.0, 0.55])
        for col, title in zip(
            header,
            ["구매일", "내 구매가격", "시장가격", "차이", "차이율", "관리"],
        ):
            col.caption(title)

        for original_index, r in item_records[-20:]:
            purchase_price = price_to_int(r.get("purchase_price", 0)) or 0
            market_price_row = price_to_int(r.get("market_price", 0)) or 0
            difference = purchase_price - market_price_row
            difference_percent = (
                difference / market_price_row * 100
                if market_price_row
                else 0
            )

            cols = st.columns([1.2, 1.15, 1.15, 1.0, 1.0, 0.55])
            cols[0].write(r.get("purchase_date", "-"))
            cols[1].write(format_price(purchase_price))
            cols[2].write(format_price(market_price_row))
            cols[3].write(f"{difference:+,}원")
            cols[4].write(f"{difference_percent:+.1f}%")

            if cols[5].button(
                "삭제",
                key=f"delete_purchase_{selected_item}_{selected_grade}_{selected_unit}_{original_index}",
            ):
                if delete_purchase_record(original_index):
                    st.rerun()
    else:
        st.info("아직 이 품목의 구매기록이 없습니다. 위에서 구매내용을 저장해 보세요.")


    chart_df = grade_df[
        grade_df["unit"].apply(
            lambda x: unit_matches(x, selected_unit)
        )
    ].copy()

    chart_df = (
        chart_df.groupby("date", as_index=False)["avg_price"]
        .mean()
        .sort_values("date")
    )

    if not chart_df.empty:
        chart_df = chart_df.set_index("date")
        st.subheader("최근 가격 추이")
        st.line_chart(chart_df["avg_price"])

    st.subheader("최근 거래 데이터")

    table_df = grade_df[
        grade_df["unit"].apply(
            lambda x: unit_matches(x, selected_unit)
        )
    ].copy()

    # 같은 날짜에 여러 경락 데이터가 있는 경우 날짜별 평균을 계산해
    # 사용자에게는 하루의 대표 경락가격 1개만 보여준다.
    table_df = (
        table_df.groupby("date", as_index=False)
        .agg(
            avg_price=("avg_price", "mean"),
            grade=("grade", "first"),
            unit=("unit", "first"),
        )
        .sort_values("date", ascending=False)
    )

    table_df["날짜"] = table_df["date"].dt.strftime("%Y-%m-%d")
    table_df["가격"] = table_df["avg_price"].apply(format_price)

    st.dataframe(
        table_df[["날짜", "grade", "unit", "가격"]].rename(
            columns={
                "grade": "등급",
                "unit": "규격",
            }
        ),
        use_container_width=True,
        hide_index=True,
    )

    st.stop()


# ============================================================
# 메인 화면
# ============================================================

st.markdown(
    '<div class="main-title">🌱 오늘의 농산물 시세</div>',
    unsafe_allow_html=True,
)

st.markdown(
    f'<div class="sub-title">'
    f'{sales_date_text} 판매 기준 · '
    f'{latest_auction_text} 저녁 경매 기준'
    f'</div>',
    unsafe_allow_html=True,
)

st.markdown(
    '<div class="info-box">'
    '💡 오늘 판매가격은 가장 최근에 완료된 가락시장 경매가격을 기준으로 표시합니다. '
    '휴장일에는 직전 실제 경매가격을 사용합니다.'
    '</div>',
    unsafe_allow_html=True,
)


# ============================================================
# 내 구매 현황
# ============================================================

purchase_records = load_purchase_records()
valid_purchase_records = []
for r in purchase_records:
    pp = price_to_int(r.get("purchase_price", 0))
    mp = price_to_int(r.get("market_price", 0))
    if r.get("purchase_date") and r.get("item") and pp and mp:
        valid_purchase_records.append((r, pp, mp))

if valid_purchase_records:
    avg_my_price = sum(pp for _, pp, _ in valid_purchase_records) / len(valid_purchase_records)
    avg_market_price = sum(mp for _, _, mp in valid_purchase_records) / len(valid_purchase_records)
    avg_gap_pct = ((avg_my_price - avg_market_price) / avg_market_price * 100) if avg_market_price else 0
    latest_purchase = max(
        valid_purchase_records,
        key=lambda x: str(x[0].get("purchase_date", "")),
    )[0]

    st.markdown("### 📒 내 구매 현황")
    st.caption("저장한 구매기록을 기준으로 최근 내 구매가격을 요약합니다.")
    cols = st.columns(4)
    with cols[0]:
        st.metric("최근 구매", f"{len(valid_purchase_records)}회")
    with cols[1]:
        st.metric("구매 품목", f"{len(set(r.get('item') for r, _, _ in valid_purchase_records))}종")
    with cols[2]:
        st.metric("평균 구매가격", format_price(avg_my_price))
    with cols[3]:
        st.metric("시장가격 대비", f"{avg_gap_pct:+.1f}%")

    if st.button("내 구매 현황 자세히 보기 →", key="open_purchase_dashboard"):
        st.session_state.show_purchase_dashboard = True
        st.rerun()

    st.caption(f"최근 구매일: {latest_purchase.get('purchase_date', '-')} · 최근 구매 품목: {latest_purchase.get('item', '-')}")
    st.divider()


# ============================================================
# 시장 한눈에 보기
# ============================================================

st.markdown(
    '<div class="section-title">📊 오늘 시장 한눈에 보기</div>',
    unsafe_allow_html=True,
)

st.markdown(
    '<div class="section-sub">'
    '오늘 가장 많이 오른 품목, 많이 내린 품목, 최근 평균보다 낮은 품목을 보여드립니다.'
    '</div>',
    unsafe_allow_html=True,
)

summary_rows = []

for item in TARGET_ITEMS:
    representative = choose_representative_spec(item)

    if not representative:
        continue

    info = get_price_info(
        item,
        representative["grade"],
        representative["unit"],
    )

    if not info:
        continue

    summary_rows.append(
        {
            "item": item,
            "change": info["previous_change"],
            "average_change": info["average_change"],
            "price": info["current_price"],
        }
    )

if summary_rows:
    summary_df = pd.DataFrame(summary_rows)

    up_row = summary_df.sort_values(
        "change",
        ascending=False,
        na_position="last",
    ).iloc[0]

    down_row = summary_df.sort_values(
        "change",
        ascending=True,
        na_position="last",
    ).iloc[0]

    cheap_df = summary_df[
        summary_df["average_change"].notna()
    ].sort_values("average_change")

    cheap_row = cheap_df.iloc[0] if not cheap_df.empty else None

    cols = st.columns(3)

    with cols[0]:
        st.markdown("🔴 **오늘 가장 많이 오른 품목**")
        st.markdown(f"### {up_row['item']}")
        st.write(format_price(up_row["price"]))
        st.write(
            f"▲ {up_row['change']:.1f}% · 전 경매 대비"
            if pd.notna(up_row["change"])
            else "변동 데이터 없음"
        )

    with cols[1]:
        st.markdown("🔵 **오늘 가장 많이 내린 품목**")
        st.markdown(f"### {down_row['item']}")
        st.write(format_price(down_row["price"]))
        st.write(
            f"▼ {abs(down_row['change']):.1f}% · 전 경매 대비"
            if pd.notna(down_row["change"])
            else "변동 데이터 없음"
        )

    with cols[2]:
        st.markdown("🟢 **최근 평균보다 저렴한 품목**")

        if cheap_row is not None:
            st.markdown(f"### {cheap_row['item']}")
            st.write(format_price(cheap_row["price"]))
            st.write(
                f"▼ {abs(cheap_row['average_change']):.1f}% · "
                f"최근 7회 평균 대비"
            )
        else:
            st.write("데이터 없음")


# ============================================================
# 주요 농산물
# ============================================================

st.markdown(
    '<div class="section-title">🔥 오늘의 주요 농산물</div>',
    unsafe_allow_html=True,
)

st.markdown(
    '<div class="section-sub">'
    '대표 규격 기준 · 전 경매 대비 변동 · 최근 7회 평균과 비교합니다.'
    '</div>',
    unsafe_allow_html=True,
)

search_text = st.text_input(
    "품목 검색",
    placeholder="양파, 대파, 오이 등을 검색해보세요.",
)

display_items = TARGET_ITEMS.copy()

if search_text.strip():
    keyword = clean_text(search_text)

    display_items = [
        item
        for item in display_items
        if keyword in clean_text(item)
        or any(
            keyword in clean_text(alias)
            for alias in ITEM_ALIASES.get(item, [])
        )
    ]


# ============================================================
# 카드 출력
# ============================================================

for row_start in range(0, len(display_items), 2):

    cols = st.columns(2)

    pair = display_items[row_start:row_start + 2]

    for col, item in zip(cols, pair):

        with col:

            representative = choose_representative_spec(item)

            if not representative:
                continue

            info = get_price_info(
                item,
                representative["grade"],
                representative["unit"],
            )

            if not info:
                continue

            # Streamlit의 실제 컨테이너를 사용해야 카드 테두리가
            # 내용 전체를 정확히 감쌉니다.
            with st.container(border=True):
                st.markdown(
                    f'<div class="item-name">{item}</div>',
                    unsafe_allow_html=True,
                )

                st.markdown(
                    f'<div class="item-spec">'
                    f'{representative["grade"]} · '
                    f'{representative["unit"]}'
                    f'</div>',
                    unsafe_allow_html=True,
                )

                st.markdown(
                    f'<div class="item-price">'
                    f'{format_price(info["current_price"])}'
                    f'</div>',
                    unsafe_allow_html=True,
                )

                change = info["previous_change"]

                if change is None:
                    change_text = "변동 데이터 없음"
                elif change > 0:
                    change_text = f"🔴 ▲ {change:.1f}% · 전 경매 대비"
                elif change < 0:
                    change_text = f"🔵 ▼ {abs(change):.1f}% · 전 경매 대비"
                else:
                    change_text = "⚪ 변동 없음 · 전 경매 대비"

                st.markdown(
                    f'<div class="item-change">{change_text}</div>',
                    unsafe_allow_html=True,
                )

                if info["recent_average"] is not None:
                    avg_change = info["average_change"]

                    if avg_change is None:
                        average_text = "최근 7회 평균 비교 불가"
                    elif avg_change > 0:
                        average_text = (
                            f"최근 7회 평균 대비 {avg_change:.1f}% 높음"
                        )
                    elif avg_change < 0:
                        average_text = (
                            f"최근 7회 평균 대비 {abs(avg_change):.1f}% 낮음"
                        )
                    else:
                        average_text = "최근 7회 평균과 동일"

                    st.markdown(
                        f'<div class="item-average">{average_text}</div>',
                        unsafe_allow_html=True,
                    )

                if st.button(
                    "상세보기 →",
                    key=f"detail_{item}",
                ):
                    st.session_state.selected_item = item
                    st.rerun()
