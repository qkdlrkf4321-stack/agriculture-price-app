import json
import re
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
KAKAO_CHAT_URL = "https://pf.kakao.com/_Uxlgzn/chat"
CONTACT_PHONE = "01098198543"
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


# ============================================================
# 세션 상태
# ============================================================

if "selected_item" not in st.session_state:
    st.session_state.selected_item = None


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
    st.subheader("❓ 어디서 사면 저렴할까요?")
    st.caption("품목명과 계신 지역을 카톡으로 알려주시면 구매처를 함께 찾아드릴게요.")
    contact_cols = st.columns(3)
    with contact_cols[0]:
        st.link_button("💬 카카오톡 문의", KAKAO_CHAT_URL, use_container_width=True)
    with contact_cols[1]:
        st.link_button("📞 전화 문의", f"tel:{CONTACT_PHONE}", use_container_width=True)
    with contact_cols[2]:
        st.link_button("✉️ 문자 보내기", f"sms:{CONTACT_PHONE}", use_container_width=True)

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
st.info(
    "📞 전화 문의 010-9819-8543 · 상담 시간: 월요일부터 토요일까지, 오전 8시부터 오후 1시까지.\n\n"
    "통화가 어려우시면 문자 메시지를 남겨주세요. 확인 후 연락드리겠습니다."
)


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

                st.markdown("❓ **어디서 사면 저렴할까요?**")
                contact_cols = st.columns(3)
                with contact_cols[0]:
                    st.link_button("💬 카톡", KAKAO_CHAT_URL, use_container_width=True)
                with contact_cols[1]:
                    st.link_button("📞 전화", f"tel:{CONTACT_PHONE}", use_container_width=True)
                with contact_cols[2]:
                    st.link_button("✉️ 문자", f"sms:{CONTACT_PHONE}", use_container_width=True)
