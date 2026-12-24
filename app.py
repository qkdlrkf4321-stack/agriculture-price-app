import json
import base64
import re
import os
import io
import uuid
import datetime as dt
from pathlib import Path

import pandas as pd
import streamlit as st
from nhn_notification import (
    NHNNotificationError,
    NHNNotificationUncertain,
    issue_access_token,
    send_quote_alimtalk,
)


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
UPDATE_STATUS_FILE = Path(__file__).parent / "price_update_status.json"


def atomic_write_json(path, payload):
    """JSON 파일을 임시 파일에 쓴 뒤 원자적으로 교체합니다."""
    temp_path = path.with_suffix(path.suffix + ".tmp")
    try:
        temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


# 가격 API 자동/수동 갱신 및 오류 진단
# 서울 OpenAPI는 선택 파라미터를 URL 경로 뒤에 붙입니다. 품목명은 비워두고 거래일을 지정해
# 전체 데이터를 날짜별로 조회하면 과거 전체 데이터 수백만 건을 페이지 조회하는 문제를 피합니다.
def refresh_prices(force=False):
    now_kst = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
    status = {}
    try:
        if UPDATE_STATUS_FILE.exists():
            try:
                status = json.loads(UPDATE_STATUS_FILE.read_text(encoding="utf-8"))
            except Exception:
                status = {}
        if not force:
            last_success = status.get("last_success", "")
            if last_success:
                last_dt = dt.datetime.fromisoformat(last_success)
                if (now_kst - last_dt).total_seconds() < 24 * 3600:
                    return {"ok": True, "skipped": True, "message": "최근 24시간 내 성공한 업데이트가 있어 자동 갱신을 건너뛰었습니다."}
            last_attempt = status.get("last_attempt", "")
            if last_attempt:
                attempt_dt = dt.datetime.fromisoformat(last_attempt)
                if (now_kst - attempt_dt).total_seconds() < 2 * 3600:
                    return {"ok": False, "skipped": True, "message": "최근 실패 후 2시간 재시도 제한 중입니다. 수동 새로고침으로 다시 시도할 수 있습니다."}
        try:
            api_key = (
                st.secrets.get("SEOUL_API_KEY", "")
                or st.secrets.get("seoul_api_key", "")
            )
        except Exception:
            api_key = ""
        api_key = api_key or os.environ.get("SEOUL_API_KEY", "")
        if not api_key:
            raise RuntimeError(
                "서울시 API 인증키가 설정되지 않았습니다. "
                "Streamlit Secrets에 SEOUL_API_KEY를 등록해 주세요."
            )
        import requests
        from concurrent.futures import ThreadPoolExecutor, as_completed

        service = "foodAuctionItemPrice"
        api_base = "http://openapi.seoul.go.kr:8088"
        page_size = 1000
        # 오늘 포함 최근 15일의 날짜별 조회. 데이터가 없는 휴일/미거래일은 정상적으로 빈 결과 처리.
        dates = [(now_kst.date() - dt.timedelta(days=i)).isoformat() for i in range(15)]

        def fetch_one_date(date_text):
            date_rows = []
            start_index = 1
            while True:
                # PUM_MN_A(품목명)를 빈 값으로 두고 GET_DATE(거래일)를 지정
                url = f"{api_base}/{api_key}/json/{service}/{start_index}/{start_index+page_size-1}/%20/{date_text}/"
                response = requests.get(url, timeout=(4, 8))
                if response.status_code != 200:
                    raise RuntimeError(f"HTTP {response.status_code} ({date_text}): {response.text[:200]}")
                try:
                    payload = response.json()
                except Exception:
                    raise RuntimeError(f"JSON 응답 변환 실패 ({date_text}): {response.text[:200]}")
                block = payload.get(service)
                if not block:
                    result = payload.get("RESULT", {})
                    result_code = result.get("CODE", "") if isinstance(result, dict) else ""
                    msg = result.get("MESSAGE", str(result)) if isinstance(result, dict) else str(result)
                    # 서울시 API의 INFO-200은 해당 날짜에 조회할 데이터가 없다는 정상 응답입니다.
                    if result_code == "INFO-200":
                        return date_rows
                    raise RuntimeError(f"API 오류 [{result_code}] ({date_text}): {msg}")
                total = int(block.get("list_total_count", 0) or 0)
                batch = block.get("row", [])
                if isinstance(batch, dict):
                    batch = [batch]
                date_rows.extend(batch or [])
                if not batch or start_index + page_size - 1 >= total:
                    break
                start_index += page_size
            return date_rows

        rows, errors = [], []
        # 동시 3개로 날짜 조회 시간을 줄이되 서버에 과도한 요청을 보내지 않습니다.
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = {pool.submit(fetch_one_date, d): d for d in dates}
            for future in as_completed(futures):
                date_text = futures[future]
                try:
                    rows.extend(future.result())
                except Exception as exc:
                    errors.append(f"{date_text}: {exc}")

        # 일부 날짜 조회가 실패하면 부분 데이터로 기존 정상 파일을 덮어쓰지 않습니다.
        if errors:
            raise RuntimeError(
                f"최근 15일 중 {len(errors)}일 API 조회에 실패했습니다. "
                "기존 가격 데이터는 그대로 보존했습니다. "
                + " | ".join(errors[:3])
            )

        # 날짜 및 시장 필터: 가락시장 데이터만 최근 15일 보관
        cutoff = (now_kst.date() - dt.timedelta(days=14)).isoformat()
        rows = [
            r for r in rows
            if str(r.get("GET_DATE", "")) >= cutoff
            and str(r.get("P_PS_GUBUN", "")).strip() == "가락시장"
        ]

        # 오늘 공식 OZ 보고서는 당일 API보다 먼저 게시될 수 있으므로,
        # 수동 새로고침 시에도 기존의 공식 당일 데이터를 보존합니다.
        official_today_rows_preserved = 0
        today_text = now_kst.date().isoformat()
        # 공식 보고서를 합치기 전에 서울시 API 자체가 당일 행을 반환했는지 기록합니다.
        api_today_rows_received = any(
            str(r.get("GET_DATE", ""))[:10] == today_text for r in rows
        )
        if DATA_FILE.exists():
            try:
                existing_rows = json.loads(DATA_FILE.read_text(encoding="utf-8"))
                if isinstance(existing_rows, list):
                    official_today_rows = [
                        r for r in existing_rows
                        if str(r.get("GET_DATE", ""))[:10] == today_text
                        and str(r.get("P_PS_GUBUN", "")).strip() == "가락시장"
                        and str(r.get("PRICE_SOURCE", "")).strip() == "Garak official OZ report"
                    ]
                    if official_today_rows:
                        rows = [
                            r for r in rows
                            if str(r.get("GET_DATE", ""))[:10] != today_text
                        ]
                        rows.extend(official_today_rows)
                        official_today_rows_preserved = len(official_today_rows)
            except Exception:
                # 손상된 기존 파일을 근거로 신규 수집을 중단하지 않습니다.
                official_today_rows_preserved = 0

        if not rows:
            detail = " | ".join(errors[:3]) if errors else "조회 날짜에 가락시장 데이터가 없습니다."
            raise RuntimeError(f"최근 15일 가락시장 가격 데이터가 0건입니다. 날짜별 API 조회 실패/빈 응답 확인: {detail}")

        # 완전히 동일한 행만 제거
        unique_rows = {}
        for row in rows:
            key = tuple(str(row.get(k, "")) for k in (
                "P_PS_GUBUN", "GET_DATE", "PUM_CD", "PUM_MN_A",
                "G_NAME_A", "UNIT_QTY", "U_NAME", "AV_P_A", "GRADE_CD", "UNIT_CD"
            ))
            unique_rows[key] = row
        rows = list(unique_rows.values())

        # 기존 데이터와 날짜별로 대조해 빈 응답·급감 날짜는 보존합니다.
        existing_rows = []
        if DATA_FILE.exists():
            try:
                existing_payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
                if isinstance(existing_payload, list):
                    existing_rows = existing_payload
            except Exception:
                existing_rows = []

        requested_dates = set(dates)
        api_by_date = {}
        for row in rows:
            day = str(row.get("GET_DATE", ""))[:10]
            if day in requested_dates:
                api_by_date.setdefault(day, []).append(row)

        old_by_date = {}
        for row in existing_rows:
            day = str(row.get("GET_DATE", ""))[:10]
            if (
                day in requested_dates
                and str(row.get("P_PS_GUBUN", "")).strip() == "가락시장"
            ):
                old_by_date.setdefault(day, []).append(row)

        today_text = now_kst.date().isoformat()
        official_today_rows = [
            row for row in old_by_date.get(today_text, [])
            if row.get("PRICE_SOURCE") == "Garak official OZ report"
        ]
        api_pending_dates = [today_text] if not api_today_rows_received else []
        preserved_api_dates = []
        merged_rows = []

        for day in dates:
            day_api = api_by_date.get(day, [])
            day_old = old_by_date.get(day, [])

            # 당일 공식 보고서는 서울시 API 응답보다 우선합니다.
            if day == today_text and official_today_rows:
                merged_rows.extend(official_today_rows)
                continue

            # API가 빈 응답을 주거나 기존 대비 70% 이상 급감하면 기존 날짜를 보존합니다.
            if day_old and (
                not day_api
                or (len(day_old) >= 100 and len(day_api) < len(day_old) * 0.30)
            ):
                merged_rows.extend(day_old)
                preserved_api_dates.append(day)
            else:
                merged_rows.extend(day_api)

        # 날짜별 병합 후 완전히 동일한 행만 다시 제거합니다.
        unique_rows = {}
        for row in merged_rows:
            key = tuple(str(row.get(k, "")) for k in (
                "P_PS_GUBUN", "GET_DATE", "PUM_CD", "PUM_MN_A",
                "G_NAME_A", "UNIT_QTY", "U_NAME", "AV_P_A", "GRADE_CD", "UNIT_CD"
            ))
            unique_rows[key] = row
        rows = list(unique_rows.values())

        if not rows:
            raise RuntimeError(
                "유효한 신규 데이터와 보존 가능한 기존 데이터가 없습니다. "
                "기존 가격 데이터는 변경하지 않았습니다."
            )

        temp_data_file = DATA_FILE.with_suffix(DATA_FILE.suffix + ".tmp")
        try:
            temp_data_file.write_text(
                json.dumps(rows, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(temp_data_file, DATA_FILE)
        finally:
            if temp_data_file.exists():
                temp_data_file.unlink()

        latest_date = max(str(r.get("GET_DATE", ""))[:10] for r in rows)
        unique_items = len({str(r.get("PUM_MN_A", "")).strip() for r in rows if r.get("PUM_MN_A")})
        message = f"정상 수집 완료: 가락시장 {len(rows):,}건 / {len(dates)}일 날짜 조회"
        if api_pending_dates:
            message += f" (오늘 API 미공개 · 기존 공식보고서 {len(official_today_rows):,}건 보존)"
        if preserved_api_dates:
            message += f" (빈 응답/급감 {len(preserved_api_dates)}일 기존 데이터 보존)"
        if errors:
            message += f" (일부 날짜 요청 실패 {len(errors)}건)"
        success_status = {
            **status,
            "last_success": now_kst.isoformat(),
            "last_attempt": now_kst.isoformat(),
            "row_count": len(rows),
            "latest_auction_date": latest_date,
            "unique_item_count": unique_items,
            "auction_date_count": len({str(r.get("GET_DATE", ""))[:10] for r in rows}),
            "successful_query_days": len(dates) - len(errors) - len(api_pending_dates),
            "failed_query_days": len(errors),
            "api_pending_dates": api_pending_dates,
            "api_preserved_dates": sorted(set(preserved_api_dates)),
            "lookback_days": len(dates),
            "official_today_rows_preserved": official_today_rows_preserved,
            "market_filter": "P_PS_GUBUN == 가락시장",
            "message": message,
            "diagnostic": (
                f"가락시장 API 조회 {len(dates)}일, "
                f"성공 {len(dates)-len(errors)-len(api_pending_dates)}일, "
                f"공식 당일 보고서 보존 {official_today_rows_preserved:,}건, "
                f"저장 {len(rows):,}건, 오류 {len(errors)}건"
            ),
            "errors": errors[:10],
        }
        atomic_write_json(UPDATE_STATUS_FILE, success_status)
        st.cache_data.clear()
        return {
            "ok": True,
            "row_count": len(rows),
            "latest_auction_date": latest_date,
            "message": message,
            "errors": errors,
        }
    except Exception as exc:
        error_text = str(exc)
        failure_status = {**status, "last_attempt": now_kst.isoformat(), "message": error_text, "diagnostic": error_text}
        atomic_write_json(UPDATE_STATUS_FILE, failure_status)
        return {"ok": False, "message": error_text}

# 앱 시작 시 API 호출을 하지 않습니다. 화면 렌더링을 먼저 완료하고, 사용자가 새로고침 버튼으로 요청하거나 외부 예약 작업이 수집하도록 합니다.
auto_refresh_result = {"ok": True, "skipped": True, "message": "앱 시작 API 호출 생략 (화면 로딩 안정성)"}

# 관리자 인증: 비밀번호는 .streamlit/secrets.toml의 admin_password 또는 ADMIN_PASSWORD 환경변수
def get_admin_password():
    try:
        configured = st.secrets.get("admin_password", "")
    except Exception:
        configured = ""
    return configured or os.environ.get("ADMIN_PASSWORD", "")

if "admin_authenticated" not in st.session_state:
    st.session_state.admin_authenticated = False

configured_admin_password = get_admin_password()
# 관리자 로그인은 화면 우측 상단에 고정해 스크롤해도 바로 찾을 수 있게 합니다.
with st.container(key="admin_topbar"):
    with st.popover("🔐 관리자 로그인", help="관리자 로그인", use_container_width=False):
        if not configured_admin_password:
            st.warning("관리자 비밀번호가 설정되지 않았습니다. 편집 기능이 잠겨 있습니다.")
        elif st.session_state.admin_authenticated:
            st.success("관리자 로그인 상태")
            if st.button("로그아웃", key="admin_logout", use_container_width=True):
                st.session_state.admin_authenticated = False
                st.rerun()
        else:
            entered_admin_password = st.text_input("비밀번호", type="password", key="admin_password_input")
            if st.button("로그인", key="admin_login", use_container_width=True):
                if entered_admin_password == configured_admin_password:
                    st.session_state.admin_authenticated = True
                    st.rerun()
                else:
                    st.error("비밀번호가 올바르지 않습니다.")

ADMIN_MODE = bool(configured_admin_password and st.session_state.admin_authenticated)







def normalize_grade(value):
    """공식 보고서와 서울시 API의 중간등급 명칭을 통일합니다."""
    grade = str(value or "").strip()
    return "중" if grade == "보통" else grade


def purchase_record_key(record):
    """같은 구매내용인지 판별하는 기준입니다."""
    return (
        record.get("purchase_date", ""),
        record.get("item", ""),
        normalize_grade(record.get("grade", "")),
        record.get("unit", ""),
        price_to_int(record.get("purchase_price", 0)),
        float(record.get("quantity", 0)),
    )


def get_supabase_config():
    """Streamlit Secrets 또는 환경변수에서 서버 전용 Supabase 설정을 읽습니다."""
    try:
        url = st.secrets.get("SUPABASE_URL", "") or st.secrets.get("supabase_url", "")
        secret = st.secrets.get("SUPABASE_SECRET_KEY", "") or st.secrets.get("supabase_secret_key", "")
    except Exception:
        url, secret = "", ""
    url = url or os.environ.get("SUPABASE_URL", "")
    secret = secret or os.environ.get("SUPABASE_SECRET_KEY", "")
    return str(url).rstrip("/"), str(secret)


def supabase_request(method, path="", *, params=None, payload=None, prefer=None):
    """Supabase REST API 호출. Secret Key는 Streamlit 서버에서만 사용합니다."""
    import requests
    url, secret = get_supabase_config()
    if not url or not secret:
        raise RuntimeError("Supabase 설정이 없습니다. SUPABASE_URL과 SUPABASE_SECRET_KEY를 등록하세요.")
    headers = {
        "apikey": secret,
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    response = requests.request(
        method,
        f"{url}/rest/v1/{path}",
        headers=headers,
        params=params,
        json=payload,
        timeout=(5, 20),
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Supabase 요청 오류 ({response.status_code}): {response.text[:500]}")
    if not response.text.strip():
        return []
    try:
        return response.json()
    except ValueError:
        return []


def _record_visit_once():
    """세션당 한 번 방문을 기록합니다. IP 원본은 저장하지 않고 하루 단위로 섞은 해시만 저장합니다."""
    if st.session_state.get("_visit_recorded"):
        return
    st.session_state["_visit_recorded"] = True
    try:
        import hashlib, threading
        headers = st.context.headers
        ua = str(headers.get("user-agent", ""))
        if any(word in ua.lower() for word in ("bot", "crawler", "spider", "uptime", "health", "monitor", "curl", "python-requests")):
            return
        url, secret = get_supabase_config()
        if not url or not secret:
            return
        ip = str(headers.get("x-forwarded-for", "")).split(",")[0].strip()
        kst_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date().isoformat()
        visitor_hash = hashlib.sha256(f"{kst_today}|{ip}|{ua}|{secret[:12]}".encode()).hexdigest()[:20] if (ip or ua) else None
        device = "모바일" if any(w in ua.lower() for w in ("mobile", "android", "iphone")) else "컴퓨터"
        payload = {
            "visit_date": kst_today,
            "session_id": uuid.uuid4().hex,
            "visitor_hash": visitor_hash,
            "host": str(headers.get("host", ""))[:80],
            "device": device,
        }

        def _send():
            try:
                import requests
                requests.post(
                    f"{url}/rest/v1/site_visits",
                    headers={"apikey": secret, "Authorization": f"Bearer {secret}", "Content-Type": "application/json", "Prefer": "return=minimal"},
                    json=payload, timeout=(5, 10),
                )
            except Exception:
                pass

        threading.Thread(target=_send, daemon=True).start()
    except Exception:
        pass


_record_visit_once()



# 비회원 견적 요청 동의 문구 버전: 고객이 동의한 당시 안내 문구를 DB에 함께 보관합니다.
QUOTE_PRIVACY_NOTICE_VERSION = "quote-privacy-v2-2026-12"
QUOTE_MARKETING_NOTICE_VERSION = "quote-marketing-v1-2026-12"
QUOTE_PRIVACY_NOTICE = (
    "목적: 견적 요청 응대, 품목·수량·납품 일정 확인, 상담 및 문의 이력 관리. "
    "항목: 상호명, 담당자명(선택), 전화번호, 희망 납품일(선택), 배송지 및 요청사항(선택), "
    "견적 요청 품목·등급·규격·수량. 보유기간: 견적 문의 처리 완료 후 1년. "
    "견적 회신용 알림톡을 발송하는 경우 수탁자 NHN Cloud가 해당 발송 업무를 처리합니다. "
    "동의를 거부할 수 있으나, 필수 정보 수집·이용에 동의하지 않으면 견적 접수가 어렵습니다."
)
QUOTE_MARKETING_NOTICE = (
    "선택 동의한 채널로 농산물·상품 안내, 할인 및 행사 등 광고성 정보를 받을 수 있습니다. "
    "카카오톡과 문자 수신 동의는 각각 별도로 선택할 수 있으며, 동의하지 않아도 견적 요청에는 영향이 없습니다. "
    "수신 동의 철회는 전화 010-9819-8543으로 요청할 수 있습니다."
)


def add_to_quote_cart(item, grade="", unit="", reference_price=None,
                      reference_date="", reference_type="가락시장 참고 경락가"):
    """비회원 세션 장바구니에 품목을 추가합니다. 판매 확정가격으로 취급하지 않습니다."""
    if "quote_cart" not in st.session_state:
        st.session_state.quote_cart = []
    cart = st.session_state.quote_cart
    match = next(
        (row for row in cart
         if row.get("item") == item
         and row.get("grade", "") == (grade or "")
         and row.get("unit", "") == (unit or "")),
        None,
    )
    if match:
        match["quantity"] = int(match.get("quantity", 1)) + 1
        st.session_state.pop(f"quote_cart_qty_{match.get('line_id', '')}", None)
        if reference_price is not None:
            match["reference_price"] = price_to_int(reference_price)
            match["reference_date"] = reference_date or ""
            match["reference_type"] = reference_type
    else:
        cart.append({
            "line_id": str(uuid.uuid4()),
            "item": str(item),
            "grade": str(grade or ""),
            "unit": str(unit or ""),
            "quantity": 1,
            "reference_price": price_to_int(reference_price),
            "reference_date": str(reference_date or ""),
            "reference_type": str(reference_type or ""),
        })


def save_quote_request_to_supabase(payload):
    """비회원 견적 요청을 서버 전용 Supabase Secret Key로만 저장합니다."""
    url, secret = get_supabase_config()
    if not url or not secret:
        raise RuntimeError("Supabase 서버 설정이 없습니다.")
    rows = supabase_request(
        "POST",
        "quote_requests",
        payload=payload,
        prefer="return=representation",
    )
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("견적 접수 결과를 확인할 수 없습니다.")
    return rows[0]


# ============================================================
# 단골 식당 로그인 (관리자가 등록 → 전화번호 + PIN)
# ============================================================
import hashlib
import hmac
import secrets as _py_secrets

REGULAR_MAX_FAILS = 5
REGULAR_LOCK_MINUTES = 15
REGULAR_LOGIN_ERROR = "전화번호 또는 비밀번호가 맞지 않습니다."


def format_kr_phone(raw):
    digits = re.sub(r"\D", "", str(raw or ""))
    if not re.fullmatch(r"01[016789]\d{7,8}", digits):
        return ""
    if len(digits) == 11:
        return f"{digits[:3]}-{digits[3:7]}-{digits[7:]}"
    return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"


def _hash_pin(pin, salt_hex):
    return hashlib.pbkdf2_hmac(
        "sha256", str(pin).encode("utf-8"), bytes.fromhex(salt_hex), 200_000
    ).hex()


def make_pin_record(pin):
    salt = _py_secrets.token_hex(16)
    return {"pin_salt": salt, "pin_hash": _hash_pin(pin, salt)}


def regular_login(phone_raw, pin):
    """(고객 dict 또는 None, 오류 메시지)를 돌려줍니다. 실패 횟수는 DB에 기록해 잠급니다."""
    phone = format_kr_phone(phone_raw)
    pin = str(pin or "").strip()
    if not phone or not pin:
        return None, REGULAR_LOGIN_ERROR
    rows = supabase_request(
        "GET", "regular_customers",
        params={"select": "*", "phone": f"eq.{phone}", "limit": "1"},
    )
    if not rows:
        _hash_pin(pin, "00" * 16)  # 번호 존재 여부가 응답 시간으로 드러나지 않게 같은 연산을 수행
        return None, REGULAR_LOGIN_ERROR
    row = rows[0]
    now = dt.datetime.now(dt.timezone.utc)
    locked_until = row.get("locked_until")
    if locked_until:
        try:
            if dt.datetime.fromisoformat(str(locked_until).replace("Z", "+00:00")) > now:
                return None, f"로그인 시도가 너무 많아 잠시 잠겼습니다. {REGULAR_LOCK_MINUTES}분 뒤에 다시 시도해 주세요."
        except ValueError:
            pass
    if not row.get("active", True):
        return None, REGULAR_LOGIN_ERROR
    ok = hmac.compare_digest(_hash_pin(pin, row["pin_salt"]), row["pin_hash"])
    if not ok:
        fails = int(row.get("failed_attempts") or 0) + 1
        patch = {"failed_attempts": fails}
        if fails >= REGULAR_MAX_FAILS:
            patch = {
                "failed_attempts": 0,
                "locked_until": (now + dt.timedelta(minutes=REGULAR_LOCK_MINUTES)).isoformat(),
            }
        supabase_request("PATCH", "regular_customers", params={"id": f"eq.{row['id']}"}, payload=patch)
        return None, REGULAR_LOGIN_ERROR
    supabase_request(
        "PATCH", "regular_customers", params={"id": f"eq.{row['id']}"},
        payload={"failed_attempts": 0, "locked_until": None, "last_login_at": now.isoformat()},
    )
    return {
        "id": row["id"],
        "company_name": row.get("company_name", ""),
        "contact_name": row.get("contact_name", ""),
        "phone": row.get("phone", ""),
        "delivery_address": row.get("delivery_address", ""),
    }, ""


def regular_past_orders(phone, limit=5):
    return supabase_request(
        "GET", "quote_requests",
        params={
            "select": "quote_code,created_at,items,status",
            "phone": f"eq.{phone}",
            "order": "created_at.desc",
            "limit": str(limit),
        },
    ) or []


def reorder_into_cart(items):
    """지난 주문 품목을 장바구니에 담습니다. 가격은 지난번 값이 아니라 현재 시세로 다시 조회합니다."""
    added = 0
    for entry in items or []:
        name = str(entry.get("item", "")).strip()
        if not name:
            continue
        grade = str(entry.get("grade", ""))
        unit = str(entry.get("unit", ""))
        qty = max(1, min(99999, int(entry.get("quantity", 1) or 1)))
        price, date_text = None, ""
        try:
            info = get_price_info(name, grade, unit)
            if info:
                price = info.get("current_price")
                date_text = info["date"].strftime("%Y-%m-%d")
        except Exception:
            price, date_text = None, ""
        before = next(
            (int(r.get("quantity", 0)) for r in st.session_state.quote_cart
             if r.get("item") == name and r.get("grade", "") == grade and r.get("unit", "") == unit),
            0,
        )
        add_to_quote_cart(name, grade, unit, price, date_text, "가락시장 참고 경락가")
        row = next(
            r for r in st.session_state.quote_cart
            if r.get("item") == name and r.get("grade", "") == grade and r.get("unit", "") == unit
        )
        row["quantity"] = min(99999, before + qty)
        st.session_state.pop(f"quote_cart_qty_{row.get('line_id', '')}", None)
        added += 1
    return added


def regular_purchase_history(phone, limit=200):
    """완료 처리된 견적(= 구매 완료)을 최근순으로 돌려줍니다."""
    return supabase_request(
        "GET", "quote_requests",
        params={
            "select": "quote_code,created_at,delivery_date,items,quote_total,status",
            "phone": f"eq.{phone}",
            "status": "eq.completed",
            "order": "created_at.desc",
            "limit": str(limit),
        },
    ) or []


def render_regular_history(customer, key):
    """내 구매 현황: 구매가 완료된 주문을 일자별로 보여줍니다."""
    st.markdown("##### 내 구매 현황")
    try:
        rows = regular_purchase_history(customer["phone"])
    except Exception:
        st.warning("구매 현황을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")
        return
    if not rows:
        st.caption("구매가 완료된 주문이 아직 없습니다. 주문이 완료 처리되면 일자별로 쌓여요.")
        return
    by_date = {}
    for row in rows:
        day = str(row.get("delivery_date") or str(row.get("created_at", ""))[:10])
        by_date.setdefault(day, []).append(row)
    this_month = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).strftime("%Y-%m")
    month_rows = [r for d, rs in by_date.items() if d.startswith(this_month) for r in rs]
    month_total = sum(int(r.get("quote_total") or 0) for r in month_rows)
    st.markdown(
        f"이번 달 **{len(month_rows)}건**"
        + (f" · 합계 **{month_total:,}원**" if month_total else "")
    )
    for day in sorted(by_date, reverse=True)[:60]:
        day_rows = by_date[day]
        day_total = sum(int(r.get("quote_total") or 0) for r in day_rows)
        label = day.replace("-", ".") + f" · {len(day_rows)}건" + (f" · {day_total:,}원" if day_total else "")
        with st.expander(label, expanded=False):
            for r in day_rows:
                st.caption(f"접수번호 {r.get('quote_code', '')}")
                for it in r.get("items") or []:
                    spec = " ".join(x for x in [str(it.get("grade", "")).strip(), str(it.get("unit", "")).strip()] if x)
                    st.write(f"- {it.get('item', '')} {spec} × {int(it.get('quantity', 1) or 1):,}")
                if r.get("quote_total"):
                    st.write(f"견적 합계 **{int(r['quote_total']):,}원**")


def render_regular_login(key, with_orders=True, with_history=False, show_status=True):
    """단골 식당 로그인/지난 주문/내 구매 현황 UI. 로그인한 고객 dict(없으면 None)를 돌려줍니다."""
    customer = st.session_state.get("regular_customer")
    if customer:
        if show_status:
            c1, c2 = st.columns([3, 1])
            with c1:
                st.markdown(f"**{customer['company_name']}** 단골 로그인 중")
            with c2:
                if st.button("로그아웃", key=f"{key}_logout", use_container_width=True):
                    st.session_state.regular_customer = None
                    st.rerun()
        if with_history:
            render_regular_history(customer, key)
        if not with_orders:
            return customer
        try:
            orders = regular_past_orders(customer["phone"])
        except Exception:
            orders = []
            st.warning("지난 주문을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")
        if orders:
            st.markdown("##### 지난 주문 (다시 담기)")
            for order in orders:
                items = order.get("items") or []
                first = str(items[0].get("item", "")) if items else ""
                summary = first + (f" 외 {len(items) - 1}건" if len(items) > 1 else "")
                when = str(order.get("created_at", ""))[:10]
                oc1, oc2 = st.columns([3, 1.4])
                with oc1:
                    st.markdown(f"**{summary or '품목 없음'}**")
                    st.caption(f"{when} · 접수번호 {order.get('quote_code', '')}")
                with oc2:
                    if st.button("다시 담기", key=f"{key}_re_{order.get('quote_code', '')}", use_container_width=True):
                        n = reorder_into_cart(items)
                        st.session_state.regular_notice = f"지난 주문 {n}개 품목을 장바구니에 담았습니다. 가격은 오늘 시세 기준 참고값입니다."
                        st.rerun()
        elif orders == []:
            st.caption("아직 지난 주문이 없습니다. 첫 견적을 보내면 여기에 표시됩니다.")
        return customer

    with st.container(key="regular_login_box"):
        with st.popover("🔑 단골 로그인", use_container_width=False):
            st.caption("사장님이 등록해 드린 단골 식당만 로그인할 수 있습니다. 로그인하면 지난 주문을 다시 담고, 구매 현황을 볼 수 있어요. 등록이 필요하면 카카오톡으로 문의해 주세요.")
            with st.form(f"{key}_form"):
                phone = st.text_input("전화번호", placeholder="010-0000-0000", key=f"{key}_phone")
                pin = st.text_input("비밀번호", type="password", max_chars=8, key=f"{key}_pin")
                go = st.form_submit_button("로그인", type="primary", use_container_width=True)
            if go:
                try:
                    customer, err = regular_login(phone, pin)
                except Exception:
                    customer, err = None, "로그인 중 문제가 발생했습니다. 잠시 후 다시 시도해 주세요."
                if customer:
                    st.session_state.regular_customer = customer
                    st.rerun()
                st.error(err)
    return None


def add_quote_cart_from_callback(item, grade, unit, reference_price,
                                 reference_date, reference_type):
    """장바구니 변경은 floating cart fragment만 다시 그립니다."""
    add_to_quote_cart(
        item, grade, unit, reference_price, reference_date, reference_type
    )
    st.session_state.quote_cart_last_added = str(item)
    st.rerun("floating_quote_cart")


@st.fragment(key="floating_quote_cart")
def render_floating_quote_cart():
    """화면 오른쪽에 고정된 간결한 장바구니 팝업."""
    cart = st.session_state.get("quote_cart", [])
    item_count = len(cart)
    total_quantity = sum(
        max(1, int(row.get("quantity", 1) or 1)) for row in cart
    )
    label = (
        f"🛒 장바구니 · {item_count}종"
        if item_count else "🛒 장바구니 담기"
    )

    with st.container(key="floating_quote_dock"):
        with st.popover(
            label,
            help="담은 품목과 수량을 확인하고 견적을 요청하세요.",
            use_container_width=True,
        ):
            last_added = st.session_state.get("quote_cart_last_added", "")
            if last_added:
                st.toast(f"{last_added} 담았습니다.", icon="🛒")
                st.session_state.quote_cart_last_added = ""

            if not cart:
                st.markdown("**장바구니가 비어 있어요.**")
                st.caption("원하는 품목에서 장바구니 담기를 눌러 주세요.")
            else:
                st.markdown(
                    f'<div class="quote-cart-summary">담은 품목 <b>{item_count}종</b>'
                    f'<span>총 수량 {total_quantity:,}개</span></div>',
                    unsafe_allow_html=True,
                )

                for row in list(cart):
                    line_id = str(row.get("line_id", ""))
                    qty_key = f"quote_cart_qty_{line_id}"
                    if qty_key not in st.session_state:
                        st.session_state[qty_key] = int(row.get("quantity", 1) or 1)

                    item_name = (
                        str(row.get("item", ""))
                        .replace("&", "&amp;")
                        .replace("<", "&lt;")
                        .replace(">", "&gt;")
                    )
                    spec_text = " · ".join(
                        str(value).strip()
                        for value in [row.get("grade", ""), row.get("unit", "")]
                        if str(value or "").strip()
                    )
                    spec_text = (
                        spec_text.replace("&", "&amp;")
                        .replace("<", "&lt;")
                        .replace(">", "&gt;")
                    )
                    row_cols = st.columns([2.9, 1.25, 0.42], gap="small")
                    with row_cols[0]:
                        st.markdown(
                            f'<div class="quote-cart-item"><b>{item_name}</b>'
                            + (f'<span> · {spec_text}</span>' if spec_text else "")
                            + '</div>',
                            unsafe_allow_html=True,
                        )
                    with row_cols[1]:
                        quantity = st.number_input(
                            "수량",
                            min_value=1,
                            max_value=99999,
                            step=1,
                            key=qty_key,
                            label_visibility="collapsed",
                        )
                        row["quantity"] = int(quantity)
                    with row_cols[2]:
                        # ASCII X를 사용해 모바일 브라우저/폰트에 관계없이 삭제 표시를 확실히 보여줍니다.
                        _remove_key = re.sub(r"[^0-9A-Za-z_-]", "_", line_id)
                        with st.container(key=f"quote_cart_remove_action_{_remove_key}"):
                            if st.button(
                                "X",
                                key=f"floating_quote_remove_{line_id}",
                                help="이 품목을 장바구니에서 삭제",
                                use_container_width=True,
                            ):
                                st.session_state.quote_cart = [
                                    entry for entry in st.session_state.quote_cart
                                    if str(entry.get("line_id", "")) != line_id
                                ]
                                st.session_state.pop(qty_key, None)
                                st.rerun(scope="fragment")

                    st.markdown('<div class="quote-cart-row-line"></div>', unsafe_allow_html=True)

                st.caption("표시 금액은 참고용입니다 · 실제 공급가격은 담당자 확인 후 확정됩니다.")
                if st.button(
                    "견적 요청서 작성하기",
                    key="floating_quote_checkout",
                    type="primary",
                    use_container_width=True,
                ):
                    st.session_state.show_quote_cart = True
                    st.session_state.quote_submitted_code = ""
                    st.session_state.selected_item = None
                    st.session_state.show_purchase_dashboard = False
                    st.rerun()


QUOTE_KAKAO_CHANNEL_CHAT_URL = "https://center-pf.kakao.com"


def build_quote_kakao_message(quote, items, total_amount):
    """관리자가 확정한 품목별 단가를 고객용 카카오톡 견적 문구로 만듭니다."""
    company = str(quote.get("company_name", "")).strip()
    contact = str(quote.get("contact_name", "")).strip()
    greeting_name = f"{company} {contact}님" if contact else f"{company}님"
    lines = [
        "[햇살팜 견적 안내]",
        "",
        f"{greeting_name}, 안녕하세요. 햇살팜입니다.",
        "요청하신 농산물 견적을 안내드립니다.",
        "",
    ]
    for row in items:
        item_name = str(row.get("item", "")).strip()
        grade = str(row.get("grade", "")).strip()
        unit = str(row.get("unit", "")).strip()
        label = " ".join(part for part in [item_name, grade, unit] if part)
        quantity = int(row.get("quantity", 1) or 1)
        unit_price = int(row.get("quote_price", 0) or 0)
        line_total = int(row.get("quote_line_total", quantity * unit_price) or 0)
        lines.append(
            f"• {label} × {quantity:,} : "
            f"{unit_price:,}원 / 규격 (소계 {line_total:,}원)"
        )

    lines.extend(["", f"총 견적금액: {int(total_amount):,}원"])
    if quote.get("delivery_date"):
        lines.append(f"희망 납품일: {quote.get('delivery_date')}")
    if quote.get("delivery_address"):
        lines.append(f"납품지: {quote.get('delivery_address')}")
    if quote.get("request_note"):
        lines.extend(["", f"요청사항: {quote.get('request_note')}"])
    lines.extend([
        "",
        "※ 실제 납품 단가와 수량은 재고 및 배송 조건 확인 후 최종 확정됩니다.",
        "감사합니다. 햇살팜 드림",
    ])
    return "\n".join(lines)


def get_nhn_alimtalk_config():
    """NHN Cloud credentials are read only from server-side Streamlit Secrets or environment."""
    keys = (
        "NHN_USER_ACCESS_KEY_ID",
        "NHN_SECRET_ACCESS_KEY",
        "NHN_NOTIFICATION_HUB_APP_KEY",
        "NHN_ALIMTALK_SENDER_KEY",
        "NHN_ALIMTALK_TEMPLATE_ID",
    )
    config = {}
    for key in keys:
        try:
            value = st.secrets.get(key, "")
        except Exception:
            value = ""
        config[key] = str(value or os.environ.get(key, "") or "").strip()
    return config


def missing_nhn_alimtalk_settings(config=None):
    config = config or get_nhn_alimtalk_config()
    return [key for key, value in config.items() if not value]

def get_nhn_customer_message_template_id():
    """Separate approved template for customer chat notifications; never reuse quote template."""
    try:
        value = st.secrets.get("NHN_CUSTOMER_MESSAGE_TEMPLATE_ID", "")
    except Exception:
        value = ""
    return str(value or os.environ.get("NHN_CUSTOMER_MESSAGE_TEMPLATE_ID", "") or "").strip()


def send_customer_message_alimtalk(profile, message_id, message_body):
    """Send a transactional reply alert only with explicit customer consent and a dedicated approved template."""
    if not profile.get("notification_kakao_enabled") or not profile.get("phone"):
        return {"status": "not_requested"}
    template_id = get_nhn_customer_message_template_id()
    if not template_id:
        return {"status": "not_configured"}
    config = get_nhn_alimtalk_config()
    required = ("NHN_USER_ACCESS_KEY_ID", "NHN_SECRET_ACCESS_KEY",
                "NHN_NOTIFICATION_HUB_APP_KEY", "NHN_ALIMTALK_SENDER_KEY")
    missing = [key for key in required if not config.get(key)]
    if missing:
        return {"status": "failed", "message": "NHN 설정 누락: " + ", ".join(missing)}
    access_token = issue_access_token(
        config["NHN_USER_ACCESS_KEY_ID"], config["NHN_SECRET_ACCESS_KEY"]
    )
    preview = re.sub(r"\\s+", " ", str(message_body or "")).strip()[:90]
    params = {
        "customer_name": str(profile.get("contact_name") or "고객")[:30],
        "message_preview": preview,
        "portal_url": "https://agriculture-price-app-gagnahqmpestqsgiyyo9qw.streamlit.app/app/static/customer.html",
    }
    result = send_quote_alimtalk(
        app_key=config["NHN_NOTIFICATION_HUB_APP_KEY"],
        access_token=access_token,
        sender_key=config["NHN_ALIMTALK_SENDER_KEY"],
        template_id=template_id,
        phone=profile["phone"],
        quote_code="CUSTOMER-" + str(message_id),
        template_parameters=params,
    )
    return {"status": "accepted", "message_id": result.get("message_id")}


def build_nhn_quote_template_parameters(quote):
    """Build only the customer-requested quote reply; no promotion or unrelated offers."""
    items = quote.get("items") or []
    if not items:
        raise ValueError("견적 품목이 없습니다.")

    detail_lines = []
    total = 0
    for row in items:
        quantity = max(1, int(row.get("quantity", 1) or 1))
        unit_price = int(row.get("quote_price", 0) or 0)
        if unit_price <= 0:
            raise ValueError(f"{row.get('item', '품목')} 판매단가가 입력되지 않았습니다.")
        line_total = quantity * unit_price
        total += line_total
        item_label = " ".join(
            str(value).strip()
            for value in (row.get("item", ""), row.get("grade", ""), row.get("unit", ""))
            if str(value or "").strip()
        )
        detail_lines.append(
            f"• {item_label} × {quantity:,} : {unit_price:,}원 (소계 {line_total:,}원)"
        )

    saved_total = int(quote.get("quote_total") or 0)
    if saved_total and saved_total != total:
        raise ValueError("저장된 견적 총액과 품목별 금액 합계가 일치하지 않습니다. 견적을 다시 저장해 주세요.")

    company_name = re.sub(r"[\r\n]+", " ", str(quote.get("company_name", "")).strip())[:40]
    delivery_date = str(quote.get("delivery_date") or "별도 협의")[:30]
    quote_items_text = "\n".join(detail_lines)
    if len(quote_items_text) > 650:
        raise ValueError("견적 품목 설명이 너무 깁니다. 품목 수를 나누어 발송해 주세요.")

    return {
        "company_name": company_name,
        "quote_items": quote_items_text,
        "total_amount": f"{total:,}",
        "delivery_date": delivery_date,
    }


def send_quote_alimtalk_to_customer(quote_request_id):
    """Claim one request, send one approved NORMAL AlimTalk template, then record the provider result."""
    config = get_nhn_alimtalk_config()
    missing = missing_nhn_alimtalk_settings(config)
    if missing:
        raise RuntimeError("NHN Cloud Secrets 설정이 필요합니다: " + ", ".join(missing))

    # Refresh the request immediately before sending; never trust stale admin-page data.
    rows = supabase_request(
        "GET",
        "quote_requests",
        params={
            "select": "id,quote_code,company_name,phone,delivery_date,items,privacy_consent,privacy_notice_version,quote_total,quote_message,alimtalk_send_status",
            "id": f"eq.{quote_request_id}",
            "limit": "1",
        },
    )
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("견적 요청을 다시 조회하지 못했습니다.")
    quote = rows[0]
    if not quote.get("privacy_consent"):
        raise RuntimeError("견적 회신용 개인정보 처리 동의가 확인되지 않습니다.")
    if quote.get("privacy_notice_version") != QUOTE_PRIVACY_NOTICE_VERSION:
        raise RuntimeError(
            "이 견적은 NHN Cloud 위탁 안내가 추가되기 전 접수되었습니다. "
            "기존 견적을 자동 발송할 수 없습니다. 고객에게 최신 개인정보 안내를 제공하고 새 견적 요청을 받아 주세요."
        )
    if not quote.get("quote_message") or not quote.get("quote_total"):
        raise RuntimeError("먼저 실제 판매단가를 입력하고 견적을 저장해 주세요.")

    current_status = str(quote.get("alimtalk_send_status") or "")
    if current_status in ("sending", "accepted", "unknown"):
        raise RuntimeError(
            "이미 발송 중이거나 NHN 발송 결과 확인이 필요한 견적입니다. "
            "중복 발송을 막기 위해 자동 재발송을 차단했습니다."
        )

    parameters = build_nhn_quote_template_parameters(quote)
    # OAuth token acquisition happens before claiming the request; a token error cannot trigger a send.
    access_token = issue_access_token(
        config["NHN_USER_ACCESS_KEY_ID"],
        config["NHN_SECRET_ACCESS_KEY"],
    )

    requested_at = dt.datetime.now(
        dt.timezone(dt.timedelta(hours=9))
    ).isoformat(timespec="seconds")

    # Atomic claim: only a new or explicitly failed request may transition to sending.
    claimed = supabase_request(
        "PATCH",
        "quote_requests",
        params={
            "id": f"eq.{quote_request_id}",
            "or": "(alimtalk_send_status.is.null,alimtalk_send_status.eq.failed)",
        },
        payload={
            "alimtalk_send_status": "sending",
            "alimtalk_send_requested_at": requested_at,
            "alimtalk_last_error": None,
            "alimtalk_template_id": config["NHN_ALIMTALK_TEMPLATE_ID"],
            "updated_at": requested_at,
        },
        prefer="return=representation",
    )
    if not isinstance(claimed, list) or not claimed:
        raise RuntimeError("다른 관리자 작업이 진행 중이거나 이미 발송된 견적입니다.")

    log_id = str(uuid.uuid4())
    try:
        supabase_request(
            "POST",
            "quote_message_logs",
            payload={
                "id": log_id,
                "quote_request_id": str(quote_request_id),
                "provider": "NHN Cloud Notification Hub",
                "channel": "ALIMTALK",
                "template_id": config["NHN_ALIMTALK_TEMPLATE_ID"],
                "status": "sending",
                "requested_at": requested_at,
            },
            prefer="return=minimal",
        )
    except Exception as exc:
        supabase_request(
            "PATCH",
            "quote_requests",
            params={"id": f"eq.{quote_request_id}"},
            payload={
                "alimtalk_send_status": "failed",
                "alimtalk_last_error": "발송 이력 테이블 저장 실패: " + str(exc)[:300],
                "updated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(),
            },
            prefer="return=minimal",
        )
        raise RuntimeError(
            "발송 이력 저장에 실패하여 실제 메시지는 보내지 않았습니다. "
            "Supabase 견적 알림톡 SQL 적용 여부를 확인해 주세요."
        ) from exc

    def _record_result(status, *, message_id=None, response_code=None,
                       response_message="", error_detail=""):
        finished_at = dt.datetime.now(
            dt.timezone(dt.timedelta(hours=9))
        ).isoformat(timespec="seconds")
        # Record in the attempt log first. A later failure leaves the parent in 'sending',
        # which prevents an accidental duplicate until the NHN console is checked.
        supabase_request(
            "PATCH",
            "quote_message_logs",
            params={"id": f"eq.{log_id}"},
            payload={
                "status": status,
                "provider_message_id": message_id,
                "response_code": str(response_code) if response_code is not None else None,
                "response_message": str(response_message or "")[:300],
                "error_detail": str(error_detail or "")[:500],
                "completed_at": finished_at,
            },
            prefer="return=minimal",
        )
        supabase_request(
            "PATCH",
            "quote_requests",
            params={"id": f"eq.{quote_request_id}"},
            payload={
                "alimtalk_send_status": status,
                "alimtalk_message_id": message_id,
                "alimtalk_last_error": str(error_detail or "")[:500] or None,
                "updated_at": finished_at,
            },
            prefer="return=minimal",
        )

    try:
        result = send_quote_alimtalk(
            app_key=config["NHN_NOTIFICATION_HUB_APP_KEY"],
            access_token=access_token,
            sender_key=config["NHN_ALIMTALK_SENDER_KEY"],
            template_id=config["NHN_ALIMTALK_TEMPLATE_ID"],
            phone=quote.get("phone", ""),
            quote_code=quote.get("quote_code", ""),
            template_parameters=parameters,
        )
    except NHNNotificationUncertain as exc:
        _record_result(
            "unknown",
            response_message="NHN Cloud 응답 불확실",
            error_detail=str(exc),
        )
        return {"status": "unknown", "message": str(exc)}
    except NHNNotificationError as exc:
        _record_result(
            "failed",
            response_message="NHN Cloud 발송 요청 거절",
            error_detail=str(exc),
        )
        return {"status": "failed", "message": str(exc)}

    _record_result(
        "accepted",
        message_id=result.get("message_id"),
        response_code=result.get("result_code"),
        response_message=result.get("result_message", "SUCCESS"),
    )
    return {"status": "accepted", "message_id": result.get("message_id")}


def purchase_record_to_db(record):
    """purchase_records 테이블에 실제 존재하는 컬럼만 전송합니다."""
    fields = (
        "purchase_date", "item", "grade", "unit", "purchase_price",
        "market_price", "market_auction_date", "difference",
        "difference_percent", "saved_at",
    )
    return {key: record.get(key) for key in fields if record.get(key) is not None}


def load_local_purchase_records():
    if not PURCHASE_FILE.exists():
        return []
    try:
        data = json.loads(PURCHASE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def load_purchase_records():
    """관리자 전용 구매기록을 읽습니다. 일반 방문자에게는 빈 목록만 반환합니다."""
    if not ADMIN_MODE:
        return []
    url, secret = get_supabase_config()
    if url and secret:
        try:
            rows = supabase_request(
                "GET", "purchase_records",
                params={"select": "*", "order": "purchase_date.desc,saved_at.desc"},
            )
            # 이전 배포의 로컬 JSON이 남아 있으면 DB에 없는 기록만 보충 이관합니다.
            # 일부 이관 중 통신이 끊겨도 다음 실행에서 중복 없이 이어집니다.
            if not st.session_state.get("purchase_records_migration_checked", False):
                local_rows = load_local_purchase_records()
                existing_keys = {purchase_record_key(row) for row in rows if isinstance(row, dict)}
                migrated_any = False
                for row in local_rows:
                    if not isinstance(row, dict) or purchase_record_key(row) in existing_keys:
                        continue
                    supabase_request("POST", "purchase_records", payload=purchase_record_to_db(row), prefer="return=minimal")
                    existing_keys.add(purchase_record_key(row))
                    migrated_any = True
                st.session_state.purchase_records_migration_checked = True
                if migrated_any:
                    rows = supabase_request(
                        "GET", "purchase_records",
                        params={"select": "*", "order": "purchase_date.desc,saved_at.desc"},
                    )
            unique, seen = [], set()
            for record in rows if isinstance(rows, list) else []:
                if not isinstance(record, dict):
                    continue
                key = purchase_record_key(record)
                if key in seen:
                    continue
                seen.add(key)
                unique.append(record)
            return unique
        except Exception as exc:
            st.error(f"Supabase 구매기록 조회/이관 실패: {exc}")
            return []

    # Supabase 설정을 아직 하지 않은 개발/로컬 실행 환경의 호환 저장소
    data = load_local_purchase_records()
    unique, seen = [], set()
    for record in data:
        if not isinstance(record, dict):
            continue
        key = purchase_record_key(record)
        if key not in seen:
            seen.add(key)
            unique.append(record)
    return unique


def delete_purchase_record(index):
    """관리자만 구매기록을 삭제할 수 있습니다."""
    if not ADMIN_MODE:
        return False
    records = load_purchase_records()
    if not (0 <= index < len(records)):
        return False
    record = records[index]
    url, secret = get_supabase_config()
    if url and secret:
        record_id = record.get("id")
        if record_id is None:
            return False
        try:
            supabase_request("DELETE", "purchase_records", params={"id": f"eq.{record_id}"}, prefer="return=minimal")
            return True
        except Exception as exc:
            st.error(f"Supabase 구매기록 삭제 실패: {exc}")
            return False
    records.pop(index)
    PURCHASE_FILE.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    return True


def save_purchase_record(record):
    """관리자만 구매기록을 저장할 수 있습니다."""
    if not ADMIN_MODE:
        return False
    records = load_purchase_records()
    new_key = purchase_record_key(record)
    if any(purchase_record_key(existing) == new_key for existing in records):
        return False
    url, secret = get_supabase_config()
    if url and secret:
        try:
            supabase_request("POST", "purchase_records", payload=purchase_record_to_db(record), prefer="return=minimal")
            return True
        except Exception as exc:
            st.error(f"Supabase 구매기록 저장 실패: {exc}")
            return False
    records.append(record)
    PURCHASE_FILE.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    return True


def rename_purchase_item(old_name, new_name):
    """관리자만 구매기록의 품목명을 변경할 수 있습니다."""
    if not ADMIN_MODE:
        return
    url, secret = get_supabase_config()
    if url and secret:
        try:
            supabase_request("PATCH", "purchase_records", params={"item": f"eq.{old_name}"}, payload={"item": new_name}, prefer="return=minimal")
        except Exception as exc:
            st.error(f"Supabase 구매기록 품목명 변경 실패: {exc}")
        return
    records = load_local_purchase_records()
    changed = False
    for row in records:
        if row.get("item") == old_name:
            row["item"] = new_name
            changed = True
    if changed:
        PURCHASE_FILE.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")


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
    "청양고추", "풋고추", "꽈리고추", "홍고추", "쪽파", "실파", "마늘", "생강",
    "깐마늘", "마늘쫑", "느타리버섯", "팽이버섯", "새송이버섯", "표고버섯", "양송이버섯",
    "청상추", "적상추", "로메인상추", "치커리", "깻잎순", "미나리", "쑥갓", "근대", "아욱",
    "냉이", "달래", "고사리", "취나물", "참나물", "청경채", "유채나물", "알배기배추", "봄동",
    "고구마", "연근", "콜라비", "비트", "적채", "케일", "셀러리", "가지", "풋호박", "단호박",
    "주키니호박", "아스파라거스", "방울양배추", "목이버섯", "만가닥버섯", "노루궁뎅이버섯",
]

# 과일 카테고리 전용 품목: 시장 요약의 기존 채소 기준 품목에는 섞지 않습니다.
FRUIT_ITEMS = [
    "감귤", "단감", "블루베리", "체리", "키위", "다래",
    "바나나", "곶감", "사과", "포도", "배", "만감",
    "딸기", "토마토", "방울토마토",
]


# 사용자가 보는 이름 → 서울 데이터의 실제 품목명
ITEM_ALIASES = {
    "오이 박스 (특) (50개입)": ["백다다기오이"],
    "케일 (2kg)": ["케일"],
    "오이 박스 (상) (50개입)": ["백다다기오이"],
    "오이": ["백다다기오이"],
    "대파": ["대파(일반)", "대파"],
    "부추": ["부추(일반)", "부추"],
    "얼갈이": ["배추얼갈이", "얼갈이"],
    "피망": ["피망", "청피망"],
    "파프리카": ["파프리카"],
    "토마토": ["토마토"],
    "방울토마토": ["방울토마토(일반)"],
    "딸기": ["딸기"],
    # 공식 가락시장 데이터에서 최근 실제 확인된 고유 명칭만 연결합니다.
    "블루베리": ["블루베리 국산"],
    "키위": ["그린키위 국산"],
    "바나나": ["바나나 수입"],
    "만감": ["만감 한라봉"],
}


# 대표 규격 우선순위
PREFERRED_UNITS = {
    "오이 박스 (특) (50개입)": ["50개"],
    "오이 박스 (상) (50개입)": ["50개"],
    "케일 (2kg)": ["2키로상자"],
    "양파": ["15키로", "12키로", "20키로", "10키로"],
    "대파": ["1키로단", "1단", "2키로", "5키로"],
    "당근": ["20키로상자", "10키로상자", "10키로"],
    "배추": ["8키로상자", "8키로", "10키로", "12키로"],
    "무": ["20키로", "10키로", "5키로"],
    "양배추": ["8키로망", "8키로", "10키로"],
    "오이": ["50개", "100개"],
    "애호박": ["20개"],
    "시금치": ["4키로", "2키로", "1키로"],
    "상추": ["4키로", "2키로", "1키로"],
    "깻잎": ["100속", "50속"],
    "부추": ["500그람단", "500g단"],
    "열무": ["4키로상자", "2키로상자"],
    "얼갈이": ["4키로상자", "8키로상자"],
    "브로콜리": ["8키로상자", "10키로상자"],
    "피망": ["10키로상자"],
    "파프리카": ["5키로상자", "10키로상자"],
    "토마토": ["10키로상자", "5키로상자"],
    # 최근 공식 보고서에 존재하는 실제 규격을 우선 선택합니다.
    "감귤": ["5키로상자", "3키로상자", "10키로상자"],
    "블루베리": ["1키로"],
    "키위": ["10키로상자"],
    "바나나": ["13키로상자", "7키로상자"],
    "사과": ["10키로상자"],
    "만감": ["3키로상자", "9키로상자"],
    "딸기": ["2키로상자"],
    "방울토마토": ["5키로상자"],
}


# 사용자 확인을 마친 실제 판매 품목 → 가락시장 API 품목명 매핑
# API에서 아직 최근 거래가 확인되지 않은 품목은 정확한 표준명으로만 연결해 두며,
# 비슷한 품목으로 임의 대체하지 않습니다.
ITEM_ALIASES.update({
    "감자 (왕왕) (10kg)": ["감자"],
    "감자 (왕왕) (20kg)": ["감자"],
    "감자 (왕특) (10kg)": ["감자"],
    "감자 (왕특) (20kg)": ["감자"],
    "조림 감자 (10kg)": ["감자"],
    "조림 감자 (20kg)": ["감자"],
    "취나물 (4kg)": ["취나물"],
    "참나물 (4kg)": ["참나물"],
    "박스 미나리 (4kg)": ["돌미나리"],
    "로메인 상추 (4kg)": ["청상추"],
    "방풍나물 (2kg)": ["방풍나물"],
    "세발나물 (4kg)": ["세발나물"],
    "비름나물 (4kg)": ["비름"],
    "톳나물 (4kg)": ["톳나물"],
    "돗나물 (4kg)": ["돈나물", "돌나물"],
    "쑥갓 (4kg)": ["쑥갓"],
    "박스 얼무 (4kg)": ["열무"],
    "꽃 쫑상추 (4kg)": ["쫑상추"],
    "청 쫑상추 (4kg)": ["쫑상추"],
    "깻순 / 박스": ["깻잎순"],
    "부추 - 식당용": ["부추(일반)"],
    "부추 - 공장용": ["부추(일반)"],
    "적근대 (2kg)": ["적근대"],
    "적치커리 (2kg)": ["치커리(적)", "레드 치커리"],
    "적겨자 ( 2kg )": ["적겨자"],
    "청겨자 (2kg)": ["청겨자"],
    "쌈추 (1kg)": ["쌈배추"],
    "비타민 ( 2kg )": ["비타민"],
    "당귀 (1kg)": ["당귀잎"],
    "로즈 (1kg)": ["로즈"],
    "쌈샐러리 (2kg)": ["쌈 셀러리"],
    "오크리프 (2kg)": ["오크리프"],
    "적로메인 (2kg)": ["적로메인"],
    "통로메인 (2kg)": ["통로메인"],
    "치콘": ["치콘"],
    "공심채 (1kg)": ["공심채"],
    "바질 (1kg)": ["바실"],
    "알배기, 특 (국산 / 12개입)": ["알배기배추"],
    "알배기, 상 (12개입)": ["알배기배추"],
    "양상추 ( 수입 / 12개입 )": ["양상추 수입"],
    "청경채 (4kg)": ["청경채"],
    "청경채 소분 (1kg)": ["청경채"],
    "시금치 (4kg)": ["시금치"],
    "시금치 소분 (1kg)": ["시금치"],
    "근대 (4kg)": ["근대"],
    "아욱 (4kg)": ["아욱"],
    "치커리 (2kg)": ["치커리(일반)"],
    "치커리 소분 (1kg)": ["치커리(일반)"],
    "박스 얼갈이 (4kg)": ["배추얼갈이"],
    "박스 얼갈이 소분 (1kg)": ["배추얼갈이"],
    "박스 얼무 소분 (1kg)": ["열무"],
    "양상추 ( 국산 / 12개입 )": ["양상추(일반)"],
    "양상추 소분 (1통)": ["양상추(일반)"],
    "인큐 애호박 (특) (20개입)": ["애호박"],
    "인큐 애호박 (상) (20개입)": ["애호박"],
    "인큐 애호박 소분 (1개)": ["애호박"],
    "대파 / 잔단 (1kg)": ["대파(일반)"],
    "흙당근(20kg)": ["당근"],
    "흙쪽파": ["쪽파"],
    "표고버섯(수입) (4kg)": ["생표고 수입"],
    "표고버섯 소분 (1kg)": ["생표고 수입"],
    "느타리 (2kg)": ["느타리버섯"],
    "새송이 (특) (2kg)": ["새송이버섯"],
    "고구마 줄기, A급 (10kg)": ["생고구마순"],
    "고구마 줄기, A급 (1kg)": ["생고구마순"],
    "홍고추 소분 (1kg)": ["홍고추"],
    "청피망 소분 (1kg)": ["청피망"],
    "청양 (특) (10kg)": ["청양고추"],
    "청양 (상) (10kg)": ["청양고추"],
    "청양 소분 (1kg)": ["청양고추"],
    "롱그린 1kg 소분": ["롱그린고추"],
    "아삭이 소분 (1kg)": ["오이맛고추"],
    "꽈리 소분 (1kg)": ["꽈리고추"],
    "고수 (단)": ["고수"],
    "봄동 (10kg)": ["봄동배추"],
    "배추/3개입/망": ["배추"],
    "배추(작업망)/3개입/망": ["배추"],
    "배추 / (1통)": ["배추"],
    "봄동": ["봄동배추"],
    "양배추 (3입) (국산)": ["양배추"],
    "양배추 소분 (1통)": ["양배추"],
    "깐양배추 (3입) (국산)": ["양배추"],
    "적채": ["빨간양배추 국산"],
    "적채 / 박스 (국산)": ["빨간양배추 국산"],
    "적채 소분 (1통)": ["빨간양배추 국산"],
    "브로컬리 (국산)/박스": ["브로콜리 국산"],
    "브로컬리 (수입)(28개입/박스)": ["브로콜리 수입"],
    "브로컬리 소분(1개)": ["브로콜리 수입"],
    "봄동 (15kg)": ["봄동배추"],
    "백오이 소분 (1개)": ["백다다기오이"],
    "청오이 (상)": ["취청오이"],
    "청오이 (특)": ["취청오이"],
    "청오이 소분 (1개)": ["취청오이"],
    "가지 (상)": ["가지"],
    "가지 (특)": ["가지"],
    "누드애호박": ["누드애호박"],
    "쥬키니 호박 (상) (10kg)": ["쥬키니호박"],
    "쥬키니 호박 (특) (10kg)": ["쥬키니호박"],
    "쥬키니 소분 (1kg)": ["쥬키니호박"],
    "단호박 (7~8수)": ["단호박(일반)"],
    "청양(반홍) (10kg)": ["청양고추"],
    "롱그린 (상) (10kg)": ["롱그린고추"],
    "롱그린 (특) (10kg)": ["롱그린고추"],
    "아삭이 (상) (10kg)": ["오이맛고추"],
    "아삭이 (특) (10kg)": ["오이맛고추"],
    "꽈리 (4kg)": ["꽈리고추"],
    "꽈리 (상) (4kg)": ["꽈리고추"],
    "청피망(상) (10kg)": ["청피망"],
    "청피망(특) (10kg)": ["청피망"],
    "홍피망 소분 (1kg)": ["홍피망"],
    "홍파프리카 (상)": ["빨강 파프리카"],
    "홍파프리카 (특)": ["빨강 파프리카"],
    "홍파프리카": ["빨강 파프리카"],
    "노랑 파프리카 (상)": ["노랑 파프리카"],
    "노랑 파프리카 (특)": ["노랑 파프리카"],
    "노랑 파프리카": ["노랑 파프리카"],
    "팽이버섯": ["팽이버섯"],
    "황소팽이(34개입)": ["황소팽이"],
    "새송이 (특2) (2kg)": ["새송이버섯"],
    "봉지 새송이 (10봉) (4kg)": ["새송이버섯"],
    "총알 새송이 (2kg / 중간사이즈)": ["총알새송이"],
    "만가닥(갈색)": ["갈색만가닥버섯"],
    "만가닥(흰색)": ["흰색만가닥버섯"],
    "햇무(큰무)": ["무"],
    "무 소분 (1개)": ["무"],
    "양파/수입(큰다마/15kg)": ["양파 수입"],
    "양파/국산(큰사이즈/15kg)": ["양파"],
    "양파/국산(중간사이즈/15kg)": ["양파"],
    "오이 박스 (상) (50개입)": ["백다다기오이"],
    "오이 박스 (특) (50개입)": ["백다다기오이"],
    "쪽갓4kg": ["쑥갓"],
    "쪽갓 (4kg)": ["쑥갓"],
    "꽃상추 (보통잎 / 4kg / A급)": ["상추 포기찹"],
    "꽃상추 (작은잎 / 4kg / A급)": ["상추 포기찹"],
    "꽃상추 소분 (보통잎 / 1kg / A급)": ["상추 포기찹"],
    "팩느타리 (2kg)": ["맛느타리버섯", "맛느타리", "맛타리"],
    "튀김용 밤 고구마": ["고구마"],
    "튀김용 호박 고구마": ["호박밤 고구마"],
    "세척당근/수입(10kg)": ["당근 수입"],
    "깐쪽파": ["깐쪽파"],
})

# 사용자가 별도 가격관리를 지정한 품목은 가락시장 시세에 자동 연결하지 않습니다.
MANUAL_PRICE_ITEMS = {
    "적로메인 (2kg)",
    "쌈샐러리 (2kg)",
    "누드애호박",
    "황소팽이(34개입)",
    "총알 새송이 (2kg / 중간사이즈)",
    "취나물 (4kg)",
    "쫑취나물",
}

# 판매 품목별 등급을 사용자가 지정한 경우 자동 대표등급 선택에 우선 적용합니다.
ITEM_GRADE_OVERRIDES = {
    "꽃상추 (보통잎 / 4kg / A급)": "하",
    "꽃상추 (작은잎 / 4kg / A급)": "상",
    "꽃상추 소분 (보통잎 / 1kg / A급)": "상",
    "부추 - 공장용": "하",
    "꽈리 (상) (4kg)": "상",
    "양파/수입(큰다마/15kg)": "상",
    "양파/국산(큰사이즈/15kg)": "특",
    "양파/국산(중간사이즈/15kg)": "상",
}

# API 규격이 판매 규격과 다를 때만 명시적으로 환산합니다.
PREFERRED_UNITS.update({
    "취나물 (4kg)": ["4키로상자"],
    "참나물 (4kg)": ["4키로"],
    "박스 미나리 (4kg)": ["4키로상자"],
    "로메인 상추 (4kg)": ["4키로상자"],
    "방풍나물 (2kg)": ["2키로상자"],
    "세발나물 (4kg)": ["4키로상자"],
    "비름나물 (4kg)": ["4키로상자"],
    "톳나물 (4kg)": ["4키로상자"],
    "쑥갓 (4kg)": ["4키로상자"],
    "박스 얼무 (4kg)": ["4키로상자"],
    "꽃 쫑상추 (4kg)": ["4키로상자"],
    "청 쫑상추 (4kg)": ["4키로상자"],
    "꽃상추 소분 (보통잎 / 1kg / A급)": ["4키로상자"],
    "돗나물 (4kg)": ["4키로"],
    "깻순 / 박스": ["4키로상자"],
    "부추 - 식당용": ["500그람단", "500g단"],
    "부추 - 공장용": ["500그람단", "500g단"],
    "적근대 (2kg)": ["2키로상자"],
    "적치커리 (2kg)": ["2키로상자"],
    "적겨자 ( 2kg )": ["2키로상자"],
    "청겨자 (2kg)": ["2키로상자"],
    "쌈추 (1kg)": ["1키로"],
    "비타민 ( 2kg )": ["2키로상자"],
    "당귀 (1kg)": ["1키로"],
    "로즈 (1kg)": ["1키로"],
    "쌈샐러리 (2kg)": ["2키로상자"],
    "오크리프 (2kg)": ["2키로상자"],
    "적로메인 (2kg)": ["2키로상자"],
    "통로메인 (2kg)": ["2키로상자"],
    "와일드루꼴라(1kg)": ["1키로상자"],
    "공심채 (1kg)": ["1키로"],
    "바질 (1kg)": ["1키로상자"],
    "청경채 (4kg)": ["4키로상자"],
    "청경채 소분 (1kg)": ["4키로상자"],
    "시금치 (4kg)": ["4키로상자"],
    "시금치 소분 (1kg)": ["500g단", "500그램단"],
    "근대 (4kg)": ["4키로상자"],
    "아욱 (4kg)": ["4키로상자"],
    "치커리 (2kg)": ["2키로상자"],
    "치커리 소분 (1kg)": ["2키로상자"],
    "박스 얼갈이 (4kg)": ["4키로상자"],
    "박스 얼갈이 소분 (1kg)": ["4키로상자"],
    "박스 얼무 소분 (1kg)": ["4키로상자"],
    "양상추 ( 국산 / 12개입 )": ["12개"],
    "양상추 소분 (1통)": ["12개"],
    "인큐 애호박 (특) (20개입)": ["20개"],
    "인큐 애호박 (상) (20개입)": ["20개"],
    "인큐 애호박 소분 (1개)": ["20개"],
    "대파 / 잔단 (1kg)": ["1키로단"],
    "흙당근(20kg)": ["20키로상자"],
    "흙쪽파": ["10키로상자"],
    "표고버섯(수입) (4kg)": ["4키로상자"],
    "표고버섯 소분 (1kg)": ["4키로상자"],
    "느타리 (2kg)": ["2키로상자"],
    "새송이 (특) (2kg)": ["2키로상자"],
    "고구마 줄기, A급 (10kg)": ["10키로상자"],
    "고구마 줄기, A급 (1kg)": ["10키로상자"],
    "홍고추 소분 (1kg)": ["10키로상자"],
    "청피망 소분 (1kg)": ["10키로상자"],
    "청양 (특) (10kg)": ["10키로상자"],
    "청양 (상) (10kg)": ["10키로상자"],
    "청양 소분 (1kg)": ["10키로상자"],
    "롱그린 1kg 소분": ["10키로상자"],
    "아삭이 소분 (1kg)": ["10키로상자"],
    "꽈리 소분 (1kg)": ["4키로상자"],
    "고수 (단)": ["4키로상자"],
    "봄동 (10kg)": ["15키로상자"],
    "배추/3개입/망": ["10키로그물망"],
    "배추(작업망)/3개입/망": ["10키로그물망"],
    "배추 / (1통)": ["10키로그물망"],
    "봄동": ["15키로상자"],
    "양배추 (3입) (국산)": ["8키로그물망"],
    "양배추 소분 (1통)": ["8키로그물망"],
    "깐양배추 (3입) (국산)": ["8키로그물망"],
    "적채": ["8키로상자"],
    "적채 / 박스 (국산)": ["8키로상자"],
    "적채 소분 (1통)": ["8키로상자"],
    "브로컬리 (국산)/박스": ["8키로상자"],
    "브로컬리 (수입)(28개입/박스)": ["8키로상자"],
    "브로컬리 소분(1개)": ["8키로상자"],
    "봄동 (15kg)": ["15키로상자"],
    "백오이 소분 (1개)": ["50개"],
    "청오이 (상)": ["50개"],
    "청오이 (특)": ["50개"],
    "청오이 소분 (1개)": ["50개"],
    "가지 (상)": ["5키로상자"],
    "가지 (특)": ["5키로상자"],
    "쥬키니 호박 (상) (10kg)": ["10키로상자"],
    "쥬키니 호박 (특) (10kg)": ["10키로상자"],
    "쥬키니 소분 (1kg)": ["10키로상자"],
    "단호박 (7~8수)": ["8키로망대", "8키로그물망"],
    "아삭이 (상) (10kg)": ["10키로상자"],
    "아삭이 (특) (10kg)": ["10키로상자"],
    "꽈리 (4kg)": ["4키로상자"],
    "꽈리 (상) (4kg)": ["4키로상자"],
    "청피망(상) (10kg)": ["10키로상자"],
    "청피망(특) (10kg)": ["10키로상자"],
    "홍피망 소분 (1kg)": ["10키로상자"],
    "홍파프리카 (상)": ["5키로상자"],
    "홍파프리카 (특)": ["5키로상자"],
    "홍파프리카": ["5키로상자"],
    "노랑 파프리카 (상)": ["5키로상자"],
    "노랑 파프리카 (특)": ["5키로상자"],
    "노랑 파프리카": ["5키로상자"],
    "팽이버섯": ["5키로상자"],
    "알배기, 특 (국산 / 12개입)": ["8키로상자"],
    "알배기, 상 (12개입)": ["8키로상자"],
    "양상추 ( 수입 / 12개입 )": ["8키로상자", "7.5키로상자"],
    "새송이 (특2) (2kg)": ["2키로상자"],
    "봉지 새송이 (10봉) (4kg)": ["4키로상자"],
    "햇무(큰무)": ["20키로상자"],
    "무 소분 (1개)": ["20키로상자"],
    "양파/수입(큰다마/15kg)": ["1키로"],
    "양파/국산(큰사이즈/15kg)": ["15키로"],
    "양파/국산(중간사이즈/15kg)": ["15키로"],
    "튀김용 밤 고구마": ["10키로상자"],
    "튀김용 호박 고구마": ["10키로상자"],
    "세척당근/수입(10kg)": ["10키로상자"],
    "깐쪽파": ["10키로상자"],
})

PRICE_MULTIPLIERS = {
    "백오이 소분 (1개)": 1 / 50,
    "가지 (상)": 2,
    "가지 (특)": 2,
    "청오이 소분 (1개)": 1 / 50,

    "홍피망 소분 (1kg)": 1 / 10,
    "양파/수입(큰다마/15kg)": 15,
    "청경채 소분 (1kg)": 1 / 4,
    "시금치 소분 (1kg)": 2,
    "치커리 소분 (1kg)": 1 / 2,
    "박스 얼갈이 소분 (1kg)": 1 / 4,
    "박스 얼무 소분 (1kg)": 1 / 4,
    "양상추 소분 (1통)": 1 / 12,
    "인큐 애호박 소분 (1개)": 1 / 20,
    "표고버섯 소분 (1kg)": 1 / 4,
    "고구마 줄기, A급 (1kg)": 1 / 9,
    "홍고추 소분 (1kg)": 1 / 9,
    "청피망 소분 (1kg)": 1 / 9,
    "청양 소분 (1kg)": 1 / 9,
    "롱그린 1kg 소분": 1 / 9,
    "아삭이 소분 (1kg)": 1 / 9,
    "꽈리 소분 (1kg)": 1 / 4,
    "쥬키니 소분 (1kg)": 1 / 9,
    "꽃상추 소분 (보통잎 / 1kg / A급)": 1 / 3,
}

# 시장 시세에 (곱하기, 더하기)를 적용해 판매가를 만드는 품목: 판매가 = 시세 × 곱 + 더함
PRICE_ADJUSTMENTS = {
    "배추(작업망)/3개입/망": (1.0, 3000),   # 배추 3개입 망 시세 + 3,000원
    "배추 / (1통)": (1 / 3, 1000),          # 배추 3개입 망 시세 ÷ 3 + 1,000원
    "봄동 (10kg)": (2 / 3, 0),              # 봄동 15kg 시세 × 2/3
    "고수 (단)": (1 / 10, 0),               # 고수 4키로 1박스(10단) 시세 ÷ 10
    "무 소분 (1개)": (1 / 8, 0),            # 햇무(큰무) 20kg 시세 ÷ 8
    "양배추 소분 (1통)": (1 / 3, 1000),     # 양배추 3입 시세 ÷ 3 + 1,000원
    "깐양배추 (3입) (국산)": (1.0, 2500),   # 양배추 3입 시세 + 2,500원
    "적채 소분 (1통)": (1 / 4, 0),          # 빨간양배추 1박스(6입) 시세 ÷ 4
    "브로컬리 소분(1개)": (1 / 28, 500),    # 수입 브로콜리 1박스(28입) 시세 ÷ 28 + 500원
}

# 감자 10kg는 동일 품종·등급의 20kg 경매가를 기준으로 환산합니다.
POTATO_10KG_ITEMS = {
    "감자 (왕왕) (10kg)",
    "감자 (왕특) (10kg)",
    "조림 감자 (10kg)",
}
POTATO_20KG_UNIT = "20키로상자"
POTATO_MARKET_ITEMS = POTATO_10KG_ITEMS | {
    "감자 (왕왕) (20kg)",
    "감자 (왕특) (20kg)",
    "조림 감자 (20kg)",
}
PREFERRED_UNITS.update({item: [POTATO_20KG_UNIT] for item in POTATO_MARKET_ITEMS})

# 판매 규격과 API 규격이 다르거나 단위 구분이 중요한 품목은 임의 대체를 금지합니다.
STRICT_UNIT_ITEMS = {"깻바라 (박스)", "가지 (상)", "가지 (특)", "꽃상추 소분 (보통잎 / 1kg / A급)", "쥬키니 소분 (1kg)", "알배기, 특 (국산 / 12개입)", "알배기, 상 (12개입)", "양상추 ( 수입 / 12개입 )", "팽이버섯", "감자 (왕왕) (10kg)", "감자 (왕왕) (20kg)", "감자 (왕특) (10kg)", "감자 (왕특) (20kg)", "조림 감자 (10kg)", "조림 감자 (20kg)"}

# API 규격과 판매 규격이 다른 품목은 시세 참고용으로만 사용하며, 구매가격 비교에는 사용하지 않습니다.
REFERENCE_ONLY_ITEMS = {"알배기, 특 (국산 / 12개입)", "알배기, 상 (12개입)", "양상추 ( 수입 / 12개입 )", "팽이버섯"}

DISPLAY_UNITS = {
    "배추(작업망)/3개입/망": "3개입 1망",
    "배추/3개입/망": "3개입 1망",
    "배추 / (1통)": "1통",
    "고수 (단)": "1단",
    "봄동 (10kg)": "10kg",
    "적채 소분 (1통)": "1통",
    "양배추 (3입) (국산)": "3입 1망",
    "깐양배추 (3입) (국산)": "3입 1망",
    "양배추 소분 (1통)": "1통",
    "무 소분 (1개)": "1개",
    "브로컬리 소분(1개)": "1개",
    "감자 (왕왕) (10kg)": "10kg",
    "감자 (왕특) (10kg)": "10kg",
    "조림 감자 (10kg)": "10kg",
    "백오이 소분 (1개)": "1개",
    "청오이 소분 (1개)": "1개",
    "로메인 상추 (4kg)": "4kg",
    "홍피망 소분 (1kg)": "1kg",
    "가지 (상)": "10kg",
    "가지 (특)": "10kg",
    "양파/수입(큰다마/15kg)": "15kg",
    "양파/국산(큰사이즈/15kg)": "15kg",
    "양파/국산(중간사이즈/15kg)": "15kg",
    "조림 감자 (10kg)": "10kg",
    "청경채 소분 (1kg)": "1kg",
    "시금치 소분 (1kg)": "1kg",
    "치커리 소분 (1kg)": "1kg",
    "박스 얼갈이 소분 (1kg)": "1kg",
    "박스 얼무 소분 (1kg)": "1kg",
    "양상추 소분 (1통)": "1통",
    "인큐 애호박 소분 (1개)": "1개",
    "표고버섯 소분 (1kg)": "1kg",
    "고구마 줄기, A급 (1kg)": "1kg",
    "홍고추 소분 (1kg)": "1kg",
    "청피망 소분 (1kg)": "1kg",
    "청양 소분 (1kg)": "1kg",
    "롱그린 1kg 소분": "1kg",
    "아삭이 소분 (1kg)": "1kg",
    "꽈리 소분 (1kg)": "1kg",
    "쥬키니 소분 (1kg)": "1kg",
    "꽃상추 소분 (보통잎 / 1kg / A급)": "1kg",
}


# ============================================================
# 품목 카탈로그 / 카테고리 / 직접 입력 가격
# ============================================================
# 실제 운영 품목 엑셀의 카테고리 순서와 명칭을 그대로 사용합니다.
CATEGORY_LIST = [
    "야채나물", "상추/깻잎/부추", "알배기/배추/봄동",
    "양상추/브로커리/적채", "특수채소", "오이/호박/가지", "고추",
    "버섯", "양배추/양파/무", "감자/고구마/당근", "대파/쪽파/실파",
    "콩나물/숙주/두부/묵/반찬", "마늘/생강", "나물/해조류", "계란",
]
# 오늘의 세일상품: 카테고리 탭에서는 맨 앞에 보이고, 첫 화면에는 시세판 대신 이 카테고리 품목이 나옵니다.
SALE_CATEGORY = "오늘의 세일상품"
CATEGORY_LIST = CATEGORY_LIST + [SALE_CATEGORY]   # 품목 등록·수정 화면의 카테고리 선택지(기존 기본값 순서는 유지)
CATEGORY_OPTIONS = ["전체", SALE_CATEGORY] + [c for c in CATEGORY_LIST if c != SALE_CATEGORY]
CATEGORY_MAP = {
    "감자":"감자/고구마/당근", "고구마":"감자/고구마/당근", "당근":"감자/고구마/당근",
    "계란":"계란",
    "청양고추":"고추", "풋고추":"고추", "오이맛고추":"고추", "꽈리고추":"고추", "홍고추":"고추", "고추":"고추",
    "대파":"대파/쪽파/실파", "깐대파":"대파/쪽파/실파", "쪽파":"대파/쪽파/실파", "깐쪽파":"대파/쪽파/실파", "깐실파":"대파/쪽파/실파", "실파":"대파/쪽파/실파",
    "마늘":"마늘/생강", "깐마늘":"마늘/생강", "통마늘":"마늘/생강", "생강":"마늘/생강", "깐생강":"마늘/생강",
    "느타리버섯":"버섯", "팽이버섯":"버섯", "새송이버섯":"버섯", "표고버섯":"버섯", "양송이버섯":"버섯", "버섯":"버섯",
    "상추":"상추/깻잎/부추", "청상추":"상추/깻잎/부추", "적상추":"상추/깻잎/부추", "깻잎":"상추/깻잎/부추", "부추":"상추/깻잎/부추",
    "브로컬리":"양상추/브로커리/적채", "브로콜리":"양상추/브로커리/적채", "양상추":"양상추/브로커리/적채", "적채":"양상추/브로커리/적채",
    "케일":"특수채소", "라디치오":"특수채소", "루꼴라":"특수채소", "셀러리":"특수채소",
    "배추":"알배기/배추/봄동", "알배기":"알배기/배추/봄동", "알배기배추":"알배기/배추/봄동", "봄동":"알배기/배추/봄동", "얼갈이":"야채나물",
    "시금치":"야채나물", "근대":"야채나물", "미나리":"야채나물", "쑥갓":"야채나물", "아욱":"야채나물", "열무":"야채나물", "취나물":"야채나물", "참나물":"야채나물",
    "고사리":"나물/해조류", "우엉":"나물/해조류", "도라지":"나물/해조류", "마늘쫑":"나물/해조류", "연근":"나물/해조류", "토란대":"나물/해조류", "궁채":"나물/해조류", "무청시래기":"나물/해조류", "다시마":"나물/해조류", "미역줄기":"나물/해조류",
    "양파":"양배추/양파/무", "무":"양배추/양파/무", "양배추":"양배추/양파/무", "알타리무":"양배추/양파/무",
    "오이":"오이/호박/가지", "애호박":"오이/호박/가지", "호박":"오이/호박/가지", "가지":"오이/호박/가지",
    "콩나물":"콩나물/숙주/두부/묵/반찬", "숙주":"콩나물/숙주/두부/묵/반찬", "두부":"콩나물/숙주/두부/묵/반찬", "순두부":"콩나물/숙주/두부/묵/반찬", "도토리묵":"콩나물/숙주/두부/묵/반찬", "청포묵":"콩나물/숙주/두부/묵/반찬",
}
CATALOG_FILE = Path(__file__).parent / "product_catalog.json"
MANUAL_PRICE_FILE = Path(__file__).parent / "manual_prices.json"

def _load_local_json_list(path):
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_local_json_list(path, rows):
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def _ensure_catalog_ids(items):
    for item in items:
        if not item.get("id"):
            item["id"] = str(uuid.uuid4())
        if "active" not in item:
            item["active"] = True
    return items


def _ensure_manual_price_ids(history):
    # 구버전 이력에도 결정적 UUID를 부여해 재시작/재이관 시 중복 생성을 막습니다.
    for row in history:
        if not row.get("id"):
            identity = "|".join(str(row.get(k, "")) for k in ("item", "price", "unit", "effective_date", "supplier", "saved_at"))
            row["id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, "agri-manual-price:" + identity))
    return history


def _normalize_supabase_rows(table, rows):
    # PostgREST bulk insert requires identical keys in every object of a JSON array.
    if table == "product_catalog":
        columns = ("id", "name", "category", "price_mode", "unit", "supplier",
                   "created_at", "active", "updated_at", "deleted_at")
        defaults = {"id": None, "name": "", "category": "", "price_mode": "market",
                    "unit": "", "supplier": "", "created_at": "", "active": True,
                    "updated_at": None, "deleted_at": None}
    elif table == "manual_prices":
        columns = ("id", "item", "price", "unit", "effective_date", "supplier", "saved_at")
        defaults = {"id": None, "item": "", "price": 0, "unit": "",
                    "effective_date": "", "supplier": "", "saved_at": ""}
    else:
        raise ValueError(f"지원하지 않는 Supabase 테이블: {table}")
    return [{key: row.get(key, defaults[key]) for key in columns} for row in (rows or [])]


def _migrate_missing_rows(table, local_rows):
    """로컬 JSON의 행 중 DB에 없는 ID만 최초/추가 이관합니다. 클라우드 데이터를 덮어쓰지 않습니다."""
    if not local_rows:
        return
    remote = supabase_request("GET", table, params={"select": "id"})
    remote_ids = {str(row.get("id")) for row in remote if row.get("id") is not None}
    missing = [row for row in local_rows if str(row.get("id")) not in remote_ids]
    if missing:
        supabase_request(
            "POST", table,
            params={"on_conflict": "id"},
            payload=_normalize_supabase_rows(table, missing),
            prefer="resolution=ignore-duplicates,return=minimal",
        )


@st.cache_data(ttl=30, show_spinner=False)
def load_catalog():
    local_rows = _ensure_catalog_ids(_load_local_json_list(CATALOG_FILE))
    if not local_rows and CATALOG_FILE.exists():
        _save_local_json_list(CATALOG_FILE, local_rows)
    url, secret = get_supabase_config()
    if url and secret:
        try:
            _migrate_missing_rows("product_catalog", local_rows)
            rows = supabase_request("GET", "product_catalog", params={"select": "*", "order": "created_at.asc"})
            if not isinstance(rows, list):
                raise RuntimeError("상품 카탈로그 응답 형식이 올바르지 않습니다.")
            _save_local_json_list(CATALOG_FILE, rows)
            return rows
        except Exception as exc:
            st.error(f"Supabase 상품 카탈로그 조회/이관 실패: {exc}")
            return local_rows
    return local_rows


def save_catalog(items):
    # 모든 품목에 고유 ID와 활성 상태를 부여합니다. 삭제는 물리 삭제 대신 비활성 처리합니다.
    items = _ensure_catalog_ids(items)
    url, secret = get_supabase_config()
    if url and secret:
        try:
            if items:
                supabase_request(
                    "POST", "product_catalog",
                    params={"on_conflict": "id"},
                    payload=_normalize_supabase_rows("product_catalog", items),
                    prefer="resolution=merge-duplicates,return=minimal",
                )
            _save_local_json_list(CATALOG_FILE, items)
            load_catalog.clear()
            return True
        except Exception as exc:
            st.error(f"Supabase 상품 카탈로그 저장 실패: {exc}")
            return False
    _save_local_json_list(CATALOG_FILE, items)
    load_catalog.clear()
    return True


@st.cache_data(ttl=300, show_spinner=False)
def load_manual_price_history():
    local_rows = _ensure_manual_price_ids(_load_local_json_list(MANUAL_PRICE_FILE))
    if local_rows:
        _save_local_json_list(MANUAL_PRICE_FILE, local_rows)
    url, secret = get_supabase_config()
    if url and secret:
        try:
            _migrate_missing_rows("manual_prices", local_rows)
            rows = supabase_request("GET", "manual_prices", params={"select": "*", "order": "effective_date.asc,saved_at.asc"})
            if not isinstance(rows, list):
                raise RuntimeError("직접 입력 가격 이력 응답 형식이 올바르지 않습니다.")
            _save_local_json_list(MANUAL_PRICE_FILE, rows)
            return rows
        except Exception as exc:
            st.error(f"Supabase 직접 입력 가격 이력 조회/이관 실패: {exc}")
            return local_rows
    return local_rows


def save_manual_price_history(history):
    history = _ensure_manual_price_ids(history)
    url, secret = get_supabase_config()
    if url and secret:
        try:
            if history:
                supabase_request(
                    "POST", "manual_prices",
                    params={"on_conflict": "id"},
                    payload=_normalize_supabase_rows("manual_prices", history),
                    prefer="resolution=merge-duplicates,return=minimal",
                )
            _save_local_json_list(MANUAL_PRICE_FILE, history)
            load_manual_price_history.clear()
            get_manual_current_price.clear()
            return True
        except Exception as exc:
            st.error(f"Supabase 직접 입력 가격 저장 실패: {exc}")
            return False
    _save_local_json_list(MANUAL_PRICE_FILE, history)
    load_manual_price_history.clear()
    get_manual_current_price.clear()
    return True

@st.cache_data(ttl=300, show_spinner=False)
def get_manual_current_price(item_name):
    rows = [r for r in load_manual_price_history() if r.get("item") == item_name and price_to_int(r.get("price")) is not None]
    if not rows:
        return None
    rows.sort(key=lambda r: str(r.get("effective_date", "")))
    return rows[-1]

def add_manual_price(item_name, price, unit, effective_date, supplier=""):
    history = load_manual_price_history()
    history.append({"id": str(uuid.uuid4()), "item": item_name, "price": int(price), "unit": unit, "effective_date": str(effective_date), "supplier": supplier, "saved_at": dt.datetime.now().isoformat(timespec="seconds")})
    save_manual_price_history(history)

# 기본 상품 카탈로그: 기존 19개 시장 연동 품목은 자동시세 방식으로 선등록
CORE_MARKET_CATEGORIES = {
    "양파":"양파/무/양배추", "대파":"대파/쪽파", "감자":"감자/당근", "당근":"감자/당근",
    "배추":"알배기/배추/봄동", "무":"양파/무/양배추", "양배추":"양파/무/양배추",
    "오이":"오이/호박/가지", "애호박":"오이/호박/가지", "시금치":"야채나물",
    "상추":"상추/깻잎/부추", "깻잎":"상추/깻잎/부추", "부추":"상추/깻잎/부추",
    "열무":"야채나물", "얼갈이":"알배기/배추/봄동", "브로콜리":"수입+국산 반찬",
    "피망":"수입+국산 반찬", "파프리카":"수입+국산 반찬",
}

MANUAL_STARTER_ITEMS = {
    "계란":"계란", "콩나물":"콩나물/숙주/두부/묵", "숙주":"콩나물/숙주/두부/묵",
    "두부":"콩나물/숙주/두부/묵", "순두부":"콩나물/숙주/두부/묵", "연두부":"콩나물/숙주/두부/묵",
    "유부":"콩나물/숙주/두부/묵", "도토리묵":"콩나물/숙주/두부/묵", "메밀묵":"콩나물/숙주/두부/묵", "청포묵":"콩나물/숙주/두부/묵",
}

def ensure_starter_catalog():
    """운영 카탈로그는 관리 데이터베이스를 기준으로 유지하며 구형 테스트 품목을 자동 추가하지 않습니다."""
    catalog = load_catalog()
    changed = False
    for item in catalog:
        if not item.get("id"):
            item["id"] = str(uuid.uuid4())
            changed = True
        if "active" not in item:
            item["active"] = True
            changed = True
    if changed:
        save_catalog(catalog)

ensure_starter_catalog()

# 기존 시장 연동 품목은 카탈로그에 등록된 것으로 간주하고, 사용자 추가 품목은 별도 파일에 저장합니다.


# ============================================================
# 스타일
# ============================================================

st.markdown(
    """
<style>
/* 왼쪽 사이드바 제거: 기존 메뉴와 정보는 메인 화면으로 이동 */
section[data-testid="stSidebar"],
[data-testid="collapsedControl"] {
    display: none !important;
}
.stAppViewContainer .main .block-container {
    width: 100% !important;
    max-width: 100% !important;
    padding-left: clamp(12px, 2.2vw, 32px) !important;
    padding-right: clamp(12px, 2.2vw, 32px) !important;
}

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

/* 가격·데이터 경고: Streamlit 테마와 무관하게 밝은 배경/짙은 글씨 유지 */
.price-quality-alert {
    display:block;
    width:100%;
    box-sizing:border-box;
    margin:14px 0 12px;
    padding:16px 18px;
    border:1.5px solid #e2b846;
    border-left:6px solid #d59b16;
    border-radius:14px;
    background:#fff8df !important;
    color:#553b00 !important;
    box-shadow:0 3px 10px rgba(110,78,0,.08);
    font-size:15px;
    font-weight:850;
    line-height:1.65;
    word-break:keep-all;
    overflow-wrap:anywhere;
}
.price-quality-alert * {
    color:#553b00 !important;
    -webkit-text-fill-color:#553b00 !important;
}
.price-quality-alert .alert-title {
    display:block;
    margin-bottom:4px;
    font-size:16px;
    font-weight:950;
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

/* 홈페이지 3개 핵심 영역: 각기 다른 배경과 테두리로 명확히 구분 */
.st-key-purchase_section,
.st-key-market_section,
.st-key-produce_section {
    border-radius: 20px !important;
    padding: 22px 24px 20px !important;
    margin: 22px 0 26px !important;
    box-sizing: border-box !important;
}
.st-key-purchase_section {
    background: linear-gradient(135deg, #eff6ff 0%, #f7fbff 100%) !important;
    border: 1px solid #bfdbfe !important;
    box-shadow: 0 5px 18px rgba(37, 99, 235, .07) !important;
}
.st-key-market_section {
    background: linear-gradient(135deg, #effaf2 0%, #f8fcf8 100%) !important;
    border: 1px solid #bbebc7 !important;
    box-shadow: 0 5px 18px rgba(22, 163, 74, .06) !important;
}
.st-key-produce_section {
    background: #ffffff !important;
    border: 1px solid #e2e8f0 !important;
    box-shadow: 0 5px 18px rgba(15, 23, 42, .055) !important;
}
.st-key-purchase_section .section-title,
.st-key-market_section .section-title,
.st-key-produce_section .section-title {
    margin-top: 2px !important;
    margin-bottom: 8px !important;
}
.st-key-purchase_section [data-testid="stMetric"] {
    background: rgba(255,255,255,.78) !important;
    border: 1px solid #dbeafe !important;
    border-radius: 13px !important;
    padding: 12px 14px !important;
}
.st-key-market_section [data-testid="stHorizontalBlock"] > div {
    min-width: 0;
}

/* 시장 요약 3개 지표를 분리된 카드로 표시 */
.market-summary-card {
    box-sizing: border-box;
    min-height: 142px;
    padding: 15px 16px 14px;
    border: 1px solid #d4e8d8;
    border-top-width: 4px;
    border-radius: 15px;
    background: rgba(255,255,255,.88);
    box-shadow: 0 2px 9px rgba(22,101,52,.055);
}
.market-summary-card.up { border-top-color: #dc5555; }
.market-summary-card.down { border-top-color: #4385d8; }
.market-summary-card.cheap { border-top-color: #249653; }
.market-summary-kicker { color:#52645a; font-size:13px; font-weight:850; line-height:1.35; margin-bottom:9px; }
.market-summary-item { color:#15251b; font-size:22px; font-weight:950; letter-spacing:-.5px; line-height:1.25; word-break:keep-all; }
.market-summary-price { color:#17212b; font-size:19px; font-weight:900; margin-top:7px; }
.market-summary-meta { color:#667384; font-size:10px; font-weight:750; line-height:1.45; margin-top:6px; overflow-wrap:anywhere; }
.market-summary-detail {
    display:inline-block; max-width:100%; box-sizing:border-box; margin-top:8px;
    padding:5px 9px; border-radius:999px; background:#f1f5f9; color:#39485a;
    font-size:11px; font-weight:850; line-height:1.35; white-space:normal; overflow-wrap:anywhere;
}
.market-summary-card.up .market-summary-detail { background:#fff0f0; color:#a52d32; }
.market-summary-card.down .market-summary-detail { background:#edf5ff; color:#245a9a; }
.market-summary-card.cheap .market-summary-detail { background:#eaf8ee; color:#176b35; }

.st-key-search_category_section {
    box-sizing:border-box !important;
    padding:15px 18px 12px !important;
    margin:0 0 18px 0 !important;
    border:1px solid #dbe4ed !important;
    border-radius:16px !important;
    background:#ffffff !important;
    box-shadow:0 3px 12px rgba(15,23,42,.055) !important;
}
.st-key-search_category_section .st-key-category_button_group button,
.st-key-search_category_section .st-key-category_button_group button p,
.st-key-search_category_section .st-key-category_button_group button span,
.st-key-search_category_section .st-key-mobile_category_tabs button,
.st-key-search_category_section .st-key-mobile_category_tabs button p,
.st-key-search_category_section .st-key-mobile_category_tabs button span {
    font-size:16px !important;
    font-weight:900 !important;
    line-height:1.18 !important;
}
@media (max-width:768px) {
  .st-key-search_category_section { padding:11px 10px 9px !important; margin-bottom:14px !important; }
  .st-key-search_category_section .st-key-mobile_category_tabs button,
  .st-key-search_category_section .st-key-mobile_category_tabs button p,
  .st-key-search_category_section .st-key-mobile_category_tabs button span {
    font-size:15px !important; line-height:1.15 !important;
  }
  .st-key-search_category_section div[data-testid="stTextInput"] input { font-size:17px !important; }
}

.price-card {
    color: #17212b;
    border: 1px solid #cbd2d9;
    border-radius: 12px;
    padding: 8px 9px 7px 9px;
    background: white;
    margin-bottom: 6px;
}

/* 홈페이지 검색창을 더 눈에 띄고 크게 */
div[data-testid="stTextInput"] input {
    min-height: 52px !important;
    font-size: 18px !important;
    padding: 10px 14px !important;
}
div[data-testid="stTextInput"] label {
    font-size: 16px !important;
    font-weight: 700 !important;
}
.item-name {
    font-size: 16px;
    font-weight: 750;
}

.item-spec {
    color: #999;
    font-size: 10px;
    margin-top: 2px;
}

.item-price {
    font-size: 18px;
    font-weight: 800;
    margin-top: 2px;
}

.item-change {
    font-size: 10px;
    margin-top: 2px;
}
.item-average {
    font-size: 10px;
    margin-top: 2px;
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

/* 카테고리 바는 페이지 이동 메뉴 아래에서 자연스럽게 고정 */
.stAppViewBlockContainer,
.stMainBlockContainer,
section.main,
section.main > div,
section.main .block-container,
.st-key-produce_section,
.st-key-produce_section > div,
.st-key-produce_section [data-testid="stVerticalBlockBorderWrapper"],
.st-key-produce_section [data-testid="stVerticalBlock"] {
  overflow:visible !important;
}
.st-key-home_category_nav {
  position:sticky !important;
  top:3.25rem !important;
  left:auto !important;
  transform:none !important;
  width:100% !important;
  max-width:100% !important;
  align-self:stretch !important;
  isolation:isolate !important;
  z-index:50 !important;
  box-sizing:border-box !important;
  padding:11px 14px 9px !important;
  margin:0 0 14px !important;
  border:1px solid #b8d9c8 !important;
  border-top:3px solid #238454 !important;
  border-radius:0 0 17px 17px !important;
  background:linear-gradient(115deg,rgba(235,248,240,.98),rgba(247,250,255,.98)) !important;
  box-shadow:0 7px 20px rgba(20,65,45,.14) !important;
  backdrop-filter:blur(12px);
}
.home-category-fixed-spacer { display:none !important; height:0 !important; }
.home-category-nav-head {
  display:flex; align-items:center; justify-content:space-between; gap:10px;
  margin:0 2px 8px; color:#174a32;
}
.home-category-nav-title { font-size:15px; font-weight:950; letter-spacing:-.3px; }
.home-category-nav-hint {
  flex:0 0 auto; padding:3px 8px; border-radius:999px;
  background:#e1f1e8; color:#367252; font-size:10px; font-weight:850;
}
.st-key-home_category_nav .st-key-home_category_filter {
  width:100% !important; max-width:100% !important;
  overflow-x:auto !important; overflow-y:hidden !important;
  white-space:nowrap !important; scrollbar-width:thin;
  scrollbar-color:#82ad96 #e8f1eb;
  padding:2px 1px 5px !important; margin:0 !important;
}
.st-key-home_category_nav .st-key-home_category_filter [role="radiogroup"] {
  display:flex !important; flex-wrap:nowrap !important;
  width:max-content !important; min-width:100%; gap:7px !important;
}
.st-key-home_category_nav .st-key-home_category_filter [role="radio"] {
  flex:0 0 auto !important; white-space:nowrap !important;
  min-height:36px !important; padding:7px 14px !important;
  border:1px solid #c8d8cf !important; border-radius:11px !important;
  background:linear-gradient(180deg,#fff,#f7faf8) !important;
  color:#294638 !important; font-size:14px !important; font-weight:850 !important;
  box-shadow:0 2px 4px rgba(25,70,45,.07) !important;
}
.st-key-home_category_nav .st-key-home_category_filter [role="radio"][aria-checked="true"] {
  border:1.5px solid #176b43 !important;
  background:linear-gradient(135deg,#176b43,#26965f) !important;
  color:#fff !important; font-weight:950 !important;
  box-shadow:0 3px 8px rgba(23,107,67,.24) !important;
}
.st-key-home_category_nav .st-key-home_category_filter [role="radio"][aria-checked="true"] * {
  color:#fff !important; -webkit-text-fill-color:#fff !important;
}
@media (max-width:700px) {
  .st-key-home_category_nav {
    position:sticky !important;
    top:3.1rem !important;
    left:auto !important;
    transform:none !important;
    width:100% !important;
    max-width:100% !important;
    align-self:stretch !important;
    z-index:50 !important;
    padding:8px 9px 7px !important;
    margin-bottom:10px !important;
    border-radius:0 0 13px 13px !important;
  }
  .home-category-nav-title { font-size:14px; }
  .home-category-nav-hint { font-size:9px; padding:3px 6px; }
  .st-key-home_category_nav .st-key-home_category_filter [role="radio"] {
    min-height:34px !important; padding:6px 11px !important; font-size:13px !important;
  }
}
.home-category-heading { display:flex; align-items:center; justify-content:space-between; gap:12px; margin:24px 0 12px; padding:11px 15px; border-left:5px solid #3b9b68; border-radius:9px; background:linear-gradient(90deg,#edf8f0 0%,#f8fbf8 100%); color:#183b2a; font-size:19px; font-weight:950; letter-spacing:-.3px; }
.home-category-heading small { color:#64806e; font-size:13px; font-weight:800; }
.mobile-produce-card { display:flex; align-items:center; gap:4px; width:100%; min-width:0; box-sizing:border-box; overflow:hidden; border:1.5px solid #cbd2d9; border-radius:12px; padding:9px; margin:0 0 5px 0; background:#ffffff; color:#15191f; box-shadow:0 1px 3px rgba(20,30,40,.06); min-height:78px; }
.mobile-produce-photo-wrap { flex:0 0 78px; width:78px; min-width:0; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:3px; }
.mobile-produce-photo { flex:0 0 68px; width:68px; min-width:0; height:68px; display:flex; align-items:center; justify-content:center; overflow:hidden; background:#f7f9f5; border:1px solid #e2e7df; border-radius:10px; box-sizing:border-box; }
.mobile-produce-photo img { width:100%; height:100%; object-fit:cover; display:block; }
.mobile-produce-photo-wrap .market-reference-badge { display:block; max-width:100%; margin:0; padding:1px 3px; overflow:hidden; text-overflow:ellipsis; font-size:8px; line-height:1.2; text-align:center; }
.mobile-produce-photo span { font-size:22px; font-weight:900; color:#263238; }
.mobile-produce-info { flex:1 1 0%; min-width:90px; overflow:hidden; }
.mobile-produce-name { font-size:20px; font-weight:950; line-height:1.2; color:#0b1220; word-break:keep-all; overflow-wrap:anywhere; }
.mobile-produce-category { display:inline-block; width:fit-content; max-width:100%; box-sizing:border-box; white-space:normal; word-break:keep-all; overflow-wrap:anywhere; margin-top:2px; padding:1px 6px; border-radius:999px; background:#eef5ff; color:#28558a; border:1px solid #cfe0f5; font-size:13px; line-height:1.05; font-weight:900; }
.mobile-produce-spec { font-size:14px; line-height:1.05; color:#374151; font-weight:800; margin-top:2px; white-space:normal; word-break:keep-all; overflow-wrap:anywhere; }
.mobile-produce-pricebox { flex:0 0 122px; width:122px; min-width:0; max-width:42%; box-sizing:border-box; text-align:right; overflow-wrap:anywhere; }
.mobile-produce-price { font-size:20px; font-weight:950; color:#0b1220; white-space:nowrap; }
.mobile-produce-change { display:block; max-width:100%; box-sizing:border-box; font-size:12px; line-height:1.25; color:#1f2937; font-weight:850; margin-top:3px; padding:2px 4px; border-radius:8px; white-space:normal; text-align:right; word-break:keep-all; overflow-wrap:anywhere; }
.mobile-produce-date { display:block; margin-top:2px; color:#64748b; font-size:10px; line-height:1.2; font-weight:750; text-align:right; }

/* 상품 정보와 액션 버튼을 한 카드로 묶고 카드 사이 간격을 줄입니다. */
.st-key-produce_section [class*="st-key-product_card_"] > div[data-testid="stVerticalBlock"] {
    gap:0 !important;
}
.st-key-produce_section [class*="st-key-product_card_"] div[data-testid="stMarkdown"] {
    margin-bottom:0 !important;
}
.st-key-produce_section [class*="st-key-product_card_"] {
    position:relative !important;
    border:1.5px solid #b8c5d3;
    border-radius:13px;
    padding:4px !important;
    margin:0 0 5px 0;
    background:#fff;
    box-shadow:0 1px 3px rgba(20,30,40,.07);
}
.st-key-produce_section [class*="st-key-product_card_"] .mobile-produce-card {
    border:0;
    border-radius:0;
    box-shadow:none;
    padding:0;
    margin:0 0 5px 0;
    min-height:90px;
    height:auto;
}
.st-key-produce_section [class*="st-key-product_card_"] [class*="st-key-product_actions_"] {
    position:absolute !important;
    right:126px !important;
    top:50% !important;
    transform:translateY(-50%) !important;
    width:32px !important;
    margin:0 !important;
    padding:0 !important;
    z-index:3 !important;
}
.st-key-produce_section [class*="st-key-product_card_"] [class*="st-key-product_actions_"] div[data-testid="stButton"] button {
    min-height:26px !important;
    height:26px !important;
    width:32px !important;
    min-width:32px !important;
    padding:0 !important;
    font-size:15px !important;
    line-height:1 !important;
    border-radius:8px !important;
}
.st-key-produce_section [class*="st-key-product_card_"] [class*="st-key-product_actions_"] div[data-testid="stHorizontalBlock"] {
    display:grid !important;
    grid-template-columns:32px !important;
    grid-auto-rows:32px !important;
    gap:6px !important;
    width:32px !important;
}
.st-key-produce_section [class*="st-key-product_card_"] [class*="st-key-product_actions_"] [data-testid="column"] {
    width:32px !important;
    min-width:32px !important;
    max-width:32px !important;
    flex:none !important;
}

/* 품목 카드 높이와 내부 정보 줄 수를 통일해 같은 행의 카드·버튼 시작선을 맞춥니다. */
.st-key-produce_section .mobile-produce-card {
    height:auto !important;
    min-height:82px !important;
    max-height:none !important;
    align-items:center !important;
}
.st-key-produce_section .mobile-produce-info {
    height:72px;
    min-height:0;
    display:flex;
    flex-direction:column;
    justify-content:center;
    overflow:hidden;
}
.st-key-produce_section .mobile-produce-name {
    display:-webkit-box;
    -webkit-box-orient:vertical;
    -webkit-line-clamp:2;
    overflow:hidden;
    min-height:2.4em;
}
.st-key-produce_section .mobile-produce-category,
.st-key-produce_section .mobile-produce-spec {
    max-height:2.2em;
    overflow:hidden;
}
.st-key-produce_section .mobile-produce-pricebox {
    height:72px;
    display:flex;
    flex-direction:column;
    justify-content:center;
    align-items:flex-end;
    overflow:hidden;
}
.st-key-produce_section .mobile-produce-change {
    display:-webkit-box;
    -webkit-box-orient:vertical;
    -webkit-line-clamp:2;
    overflow:hidden;
    min-height:2.5em;
}
.st-key-produce_section [class*="st-key-product_actions_"] {
    margin-top:0 !important;
}
.st-key-produce_section [class*="st-key-product_actions_"] div[data-testid="stButton"] button {
    min-height:42px;
}

.mobile-produce-detail { font-size:12px; color:#14532d; font-weight:900; white-space:nowrap; padding-left:3px; }
/* Streamlit 상세 버튼도 낮고 진하게 */
div[data-testid="stButton"] button { min-height:34px; padding-top:3px; padding-bottom:3px; font-size:13px; font-weight:800; }

/* 모바일 전용: 한 줄 카드 + 가독성 강화 */
@media (max-width: 768px) {
  /* 모바일에서는 전체 카테고리 버튼을 처음부터 모두 노출합니다. */

  /* 모바일에서는 카드·요약·분류 버튼을 2열로 배치해 세로 길이를 줄입니다. */
  div[data-testid="stHorizontalBlock"] { flex-wrap:wrap !important; gap:6px !important; }
  div[data-testid="stHorizontalBlock"] > div[data-testid="column"] {
    flex:1 1 calc(50% - 6px) !important;
    width:calc(50% - 6px) !important;
    min-width:calc(50% - 6px) !important;
  }

  /* 카테고리 영역은 전역 2열 모바일 규칙보다 우선해 CSS Grid 3열로 고정합니다. */
  .st-key-mobile_category_tabs div[data-testid="stHorizontalBlock"] {
    display:grid !important;
    grid-template-columns:repeat(3, minmax(0, 1fr)) !important;
    grid-auto-flow:row !important;
    gap:6px !important;
    width:100% !important;
    overflow:visible !important;
  }
  .st-key-mobile_category_tabs div[data-testid="stHorizontalBlock"] > div[data-testid="column"] {
    display:block !important;
    flex:none !important;
    width:auto !important;
    min-width:0 !important;
    max-width:none !important;
    overflow:visible !important;
  }
  .st-key-mobile_category_tabs div[data-testid="stButton"],
  .st-key-mobile_category_tabs div[data-testid="stButton"] button {
    width:100% !important;
    min-width:0 !important;
    max-width:100% !important;
    min-height:54px !important;
    height:auto !important;
    box-sizing:border-box !important;
    padding:8px 5px !important;
    white-space:normal !important;
    overflow:visible !important;
  }
  /* 모바일 상품 카드의 장바구니/상세 버튼은 항상 2열로 나란히 배치 */
  .st-key-produce_section [class*="st-key-product_actions_"] {
    right:100px !important;
    width:32px !important;
  }
  .st-key-produce_section [class*="st-key-product_actions_"] div[data-testid="stHorizontalBlock"] {
    display:grid !important;
    grid-template-columns:32px 32px !important;
    gap:4px !important;
    width:68px !important;
  }
  .st-key-produce_section [class*="st-key-product_actions_"] div[data-testid="stHorizontalBlock"] > div[data-testid="column"] {
    flex:none !important;
    width:auto !important;
    min-width:0 !important;
    max-width:none !important;
  }
  .st-key-produce_section [class*="st-key-product_actions_"] div[data-testid="stButton"] button {
    min-height:26px !important;
    height:26px !important;
    width:32px !important;
    min-width:32px !important;
    padding:0 !important;
    font-size:15px !important;
    white-space:nowrap !important;
  }

  /* Streamlit 버튼 내부 텍스트의 기본 말줄임표(...)를 해제하고 두 줄 이상 표시 */
  .st-key-mobile_category_tabs div[data-testid="stButton"] button p,
  .st-key-mobile_category_tabs div[data-testid="stButton"] button div,
  .st-key-mobile_category_tabs div[data-testid="stButton"] button span {
    display:block !important;
    width:100% !important;
    max-width:100% !important;
    white-space:normal !important;
    overflow:visible !important;
    text-overflow:clip !important;
    -webkit-line-clamp:unset !important;
    -webkit-box-orient:initial !important;
    overflow-wrap:anywhere !important;
    word-break:keep-all !important;
    line-height:1.25 !important;
  }
  .st-key-purchase_section,
  .st-key-market_section,
  .st-key-produce_section {
    padding: 14px 12px 13px !important;
    margin: 14px 0 18px !important;
    border-radius: 15px !important;
  }
  .price-quality-alert { margin:10px 0; padding:13px 12px; border-radius:12px; font-size:13px; line-height:1.55; }
  .price-quality-alert .alert-title { font-size:14px; }
  .market-summary-card { min-height:125px; padding:12px 12px 11px; }
  .market-summary-kicker { font-size:11px; margin-bottom:7px; }
  .market-summary-item { font-size:19px; }
  .market-summary-price { font-size:17px; }
  .st-key-market_section div[data-testid="stHorizontalBlock"]:has(.market-summary-card) > div[data-testid="column"]:last-child {
    flex:1 1 100% !important;
    width:100% !important;
    min-width:100% !important;
  }
  .st-key-purchase_section [data-testid="stMetric"] {
    padding: 9px 10px !important;
  }
  .section-title { font-size: 21px !important; margin-top: 8px !important; }
  .section-sub { font-size: 11px !important; margin-bottom: 8px !important; }
  div[data-testid="stTextInput"] input { min-height: 42px !important; font-size: 15px !important; }
  .mobile-produce-card { gap:3px; padding:4px 6px; min-height:78px; }
  .mobile-produce-photo-wrap { flex:0 0 84px; width:84px; }
  .mobile-produce-photo { flex:0 0 74px; width:74px; min-width:0; height:74px; }
  .mobile-produce-photo-wrap .market-reference-badge { font-size:8px; }
  .mobile-produce-info { min-width:0; }
  .mobile-produce-pricebox { flex-basis:88px; width:88px; min-width:0; max-width:38%; }
  .mobile-produce-change { font-size:11px; }
  .mobile-produce-price { font-size:17px; }
  .mobile-produce-name { font-size:18px; font-weight:950; line-height:1.05; }
  .mobile-produce-spec { font-size:12px; line-height:1.1; margin-top:2px; color:#374151; font-weight:750; }
}

/* 좁은 휴대폰에서는 카드 행만 한 열로 바꿔 품목명·가격 영역이 눌리지 않게 합니다. */
@media (max-width:450px) {
  .st-key-market_section div[data-testid="stHorizontalBlock"]:has(.market-summary-card) > div[data-testid="column"] {
    flex:1 1 100% !important;
    width:100% !important;
    min-width:100% !important;
  }
}

@media (max-width:768px) {
  .st-key-produce_section div[data-testid="stHorizontalBlock"]:has(.mobile-produce-card) {
    flex-wrap:wrap !important;
  }
  .st-key-produce_section div[data-testid="stHorizontalBlock"]:has(.mobile-produce-card) > div[data-testid="column"] {
    flex:1 1 100% !important;
    width:100% !important;
    min-width:100% !important;
  }
  .st-key-produce_section .mobile-produce-pricebox {
    flex-basis:96px;
    width:96px;
    max-width:38%;
  }
}


/* 태블릿 가로폭에서는 주요 품목 카드를 2열로 배치 */
@media (min-width:769px) and (max-width:1100px) {
  .st-key-produce_section div[data-testid="stHorizontalBlock"]:has(.mobile-produce-card) {
    flex-wrap:wrap !important;
  }
  .st-key-produce_section div[data-testid="stHorizontalBlock"]:has(.mobile-produce-card) > div[data-testid="column"] {
    flex:1 1 calc(50% - 8px) !important;
    width:calc(50% - 8px) !important;
    min-width:calc(50% - 8px) !important;
  }
}

/* 검색 폼 제출 버튼: 기존 배경·크기·모양은 유지하고 글씨만 흰색으로 */
.st-key-search_category_section div[data-testid="stFormSubmitButton"] button,
.st-key-produce_section div[data-testid="stFormSubmitButton"] button p,
.st-key-produce_section div[data-testid="stFormSubmitButton"] button span {
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
}

/* 버튼 배경·크기·위치는 유지하고 버튼 안의 글씨만 흰색으로 보정 */
.st-key-purchase_section div[data-testid="stButton"] button,
.st-key-market_section div[data-testid="stButton"] button,
.st-key-produce_section div[data-testid="stButton"] button {
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
}
.st-key-purchase_section div[data-testid="stButton"] button p,
.st-key-market_section div[data-testid="stButton"] button p,
.st-key-produce_section div[data-testid="stButton"] button p,
.st-key-purchase_section div[data-testid="stButton"] button span,
.st-key-market_section div[data-testid="stButton"] button span,
.st-key-produce_section div[data-testid="stButton"] button span {
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
}

/* 장바구니 팝업은 품목을 한 줄씩 정리해 작은 면적에 표시 */
div[data-testid="stPopoverBody"] {
    width:370px !important;
    max-width:calc(100vw - 28px) !important;
    padding:12px 14px !important;
}
div[data-testid="stPopoverBody"] [data-testid="stVerticalBlock"] {
    gap:0.35rem !important;
}
.quote-cart-summary {
    display:flex;
    align-items:center;
    justify-content:space-between;
    gap:10px;
    margin:0 0 7px;
    padding:0 0 8px;
    border-bottom:1px solid #e7e2d9;
    color:#475569;
    font-size:12px;
}
.quote-cart-summary b { color:#17212b; font-weight:900; }
.quote-cart-summary span { white-space:nowrap; }
.quote-cart-item {
    min-height:38px;
    display:flex;
    align-items:center;
    gap:3px;
    overflow:hidden;
    white-space:nowrap;
    text-overflow:ellipsis;
    color:#18212b;
    font-size:13px;
    line-height:1.3;
}
.quote-cart-item b { font-weight:900; flex:0 0 auto; }
.quote-cart-item span {
    color:#7b8490;
    overflow:hidden;
    text-overflow:ellipsis;
    font-size:11px;
}
.quote-cart-row-line {
    height:1px;
    background:#eee9e1;
    margin:2px 0 5px;
}
div[data-testid="stPopoverBody"] div[data-testid="stNumberInput"] {
    margin:0 !important;
}
div[data-testid="stPopoverBody"] div[data-testid="stNumberInput"] input {
    min-height:34px !important;
    padding:2px 5px !important;
    text-align:center !important;
    font-size:13px !important;
}
div[data-testid="stPopoverBody"] div[data-testid="stButton"] button {
    min-height:34px !important;
    padding:2px 4px !important;
    font-size:12px !important;
}
div[data-testid="stPopoverBody"] [data-testid="stCaptionContainer"] {
    margin-top:2px !important;
    margin-bottom:3px !important;
}
@media (max-width:768px) {
    div[data-testid="stPopoverBody"] {
        width:min(350px, calc(100vw - 20px)) !important;
        max-width:calc(100vw - 20px) !important;
        max-height:min(68vh, 520px) !important;
        overflow-y:auto !important;
        overscroll-behavior:contain;
        padding:10px 11px !important;
    }

    /* 모바일 장바구니도 PC처럼 품목·수량·삭제를 한 줄에 정렬 */
    div[data-testid="stPopoverBody"] div[data-testid="stHorizontalBlock"] {
        display:grid !important;
        grid-template-columns:minmax(0, 1fr) 112px 36px !important;
        grid-auto-flow:row !important;
        align-items:center !important;
        flex-wrap:nowrap !important;
        gap:10px !important;
        width:100% !important;
    }
    div[data-testid="stPopoverBody"] div[data-testid="stHorizontalBlock"] > div[data-testid="column"] {
        display:block !important;
        flex:none !important;
        width:auto !important;
        min-width:0 !important;
        max-width:none !important;
        padding:0 !important;
    }
    .quote-cart-item {
        min-height:36px !important;
        font-size:12px !important;
        white-space:nowrap !important;
    }
    .quote-cart-item span { font-size:10px !important; }

    /* 수량 조절은 가운데 작은 영역에, 삭제는 오른쪽 정사각형 버튼으로 */
    div[data-testid="stPopoverBody"] div[data-testid="stNumberInput"] {
        width:100% !important;
        min-width:0 !important;
    }
    div[data-testid="stPopoverBody"] div[data-testid="stNumberInput"] input {
        min-width:0 !important;
        min-height:36px !important;
        padding:2px 3px !important;
        font-size:12px !important;
    }
    div[data-testid="stPopoverBody"] [class*="st-key-quote_cart_remove_action_"] div[data-testid="stButton"] button {
        display:flex !important;
        align-items:center !important;
        justify-content:center !important;
        width:36px !important;
        min-width:36px !important;
        max-width:36px !important;
        height:36px !important;
        min-height:36px !important;
        padding:0 !important;
        border:2px solid #e11d48 !important;
        border-radius:50% !important;
        background:#fff1f2 !important;
        color:#be123c !important;
        -webkit-text-fill-color:#be123c !important;
        box-shadow:none !important;
        font-family:Arial, sans-serif !important;
        font-size:17px !important;
        font-weight:900 !important;
        line-height:1 !important;
    }
    div[data-testid="stPopoverBody"] [class*="st-key-quote_cart_remove_action_"] div[data-testid="stButton"] button p,
    div[data-testid="stPopoverBody"] [class*="st-key-quote_cart_remove_action_"] div[data-testid="stButton"] button span {
        color:#be123c !important;
        -webkit-text-fill-color:#be123c !important;
        font-family:Arial, sans-serif !important;
        font-size:17px !important;
        font-weight:900 !important;
        line-height:1 !important;
    }
    div[data-testid="stPopoverBody"] .quote-cart-row-line {
        margin:1px 0 3px !important;
    }
}

.st-key-floating_quote_dock {
    position:fixed !important;
    right:24px !important;
    top:46vh !important;
    z-index:999999 !important;
    width:184px !important;
    max-width:calc(100vw - 32px) !important;
    margin:0 !important;
    padding:0 !important;
}
.st-key-floating_quote_dock [data-testid="stPopover"] {
    width:100% !important;
}
/* 플로팅 장바구니를 여는 바깥 버튼에만 노란색 디자인을 적용 */
.st-key-floating_quote_dock [data-testid="stPopover"] > button {
    width:100% !important;
    min-height:54px !important;
    border:1.5px solid #d9a900 !important;
    border-radius:16px !important;
    background:linear-gradient(135deg,#ffe36a,#ffc928) !important;
    color:#26200a !important;
    font-size:14px !important;
    font-weight:950 !important;
    box-shadow:0 6px 20px rgba(40,35,10,.22) !important;
}
@media (max-width:768px) {
    .st-key-floating_quote_dock {
        right:9px !important;
        top:auto !important;
        bottom:88px !important;
        width:148px !important;
        max-width:calc(100vw - 22px) !important;
    }
    .st-key-floating_quote_dock [data-testid="stPopover"] > button {
        min-height:48px !important;
        border-radius:14px !important;
        font-size:12px !important;
    }
}

</style>
""",
    unsafe_allow_html=True,)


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
    if display_item in MANUAL_PRICE_ITEMS:
        return []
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

    # 단위 문자열 일부 일치를 허용하되 숫자 경계가 다르면 다른 규격으로 봅니다.
    # 예: "4키로"는 "4키로상자"와 일치하지만 "1키로"는 "10키로상자"와 일치하지 않습니다.
    position = a.find(b)
    if position < 0:
        return False

    before = a[position - 1] if position > 0 else ""
    after_index = position + len(b)
    after = a[after_index] if after_index < len(a) else ""

    # ".4키로" 표기와 "0.4키로" 표기만 예외적으로 같은 규격으로 인정합니다.
    leading_zero_decimal = b.startswith(".") and position == 1 and before == "0"
    if before.isdigit() and not leading_zero_decimal:
        return False
    if after.isdigit():
        return False

    return True


# ============================================================
# 데이터 읽기
# ============================================================

@st.cache_data(ttl=300, show_spinner=False)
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

    applicable_renames = {
        old: new
        for old, new in rename_map.items()
        if old in df.columns and new not in df.columns
    }
    if applicable_renames:
        df = df.rename(columns=applicable_renames)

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
    # 공식 보고서와 서울시 API의 등급명을 통일해 날짜별 가격 이력을 연결합니다.
    df["grade"] = df["grade"].map(normalize_grade)
    df["unit"] = df["unit"].fillna("").astype(str).str.strip()
    # 품목명을 매번 전체 행에 apply하지 않도록 정규화 키를 한 번만 생성합니다.
    df["item_key"] = df["item"].map(clean_text)

    df["date"] = pd.to_datetime(df["date"], errors="coerce")

    df["avg_price"] = pd.to_numeric(
        df["avg_price"], errors="coerce"
    ).fillna(0)

    df["previous_price"] = pd.to_numeric(
        df["previous_price"], errors="coerce"
    ).fillna(0)

    # 가락시장 전용 앱: 데이터 파일에 타 시장 자료가 섞여 있어도 화면에는 표시하지 않습니다.
    df = df[df["market"].astype(str).str.strip() == "가락시장"].copy()
    df = df[df["avg_price"] > 0].copy()
    df = df[df["date"].notna()].copy()

    return df.sort_values(["item", "date"]).reset_index(drop=True)


df = load_data()

# 품목별 행 인덱스: 검색/상세/구매가격 조회 때 전체 시세표를 반복 스캔하지 않습니다.
if not df.empty:
    _df_item_groups = {key: group for key, group in df.groupby("item_key", sort=False)}
else:
    _df_item_groups = {}


@st.cache_data(ttl=300, show_spinner=False)
def get_item_rows(display_item):
    keys = list(dict.fromkeys(clean_text(name) for name in actual_item_names(display_item)))
    frames = [_df_item_groups[key] for key in keys if key in _df_item_groups]
    if not frames:
        return df.iloc[0:0].copy()
    if len(frames) == 1:
        return frames[0]
    return pd.concat(frames, ignore_index=False).drop_duplicates().copy()


if df.empty:
    if ADMIN_MODE:
        st.error("가격 데이터가 아직 준비되지 않았습니다.")
        try:
            diagnostic_status = json.loads(UPDATE_STATUS_FILE.read_text(encoding="utf-8")) if UPDATE_STATUS_FILE.exists() else {}
        except Exception as status_exc:
            diagnostic_status = {"message": f"상태 파일 읽기 오류: {status_exc}"}
        with st.expander("🔎 관리자용 오류 원인 자세히 보기", expanded=True):
            st.write("**최근 시도:**", diagnostic_status.get("last_attempt", "기록 없음"))
            st.write("**최근 성공:**", diagnostic_status.get("last_success", "기록 없음"))
            st.write("**오류/진단 메시지:**", diagnostic_status.get("diagnostic", diagnostic_status.get("message", "아직 진단 기록이 없습니다.")))
            st.write("**최근 수집 건수:**", diagnostic_status.get("row_count", 0))
            if diagnostic_status.get("errors"):
                st.write("**날짜별 일부 요청 오류:**")
                for err in diagnostic_status.get("errors", [])[:10]:
                    st.write("-", err)
            st.write("**데이터 파일:**", str(DATA_FILE))
            st.write("**데이터 파일 존재:**", DATA_FILE.exists())
            st.write("**저장된 행 수:**", len(json.loads(DATA_FILE.read_text(encoding="utf-8"))) if DATA_FILE.exists() else 0)
    else:
        st.info("현재 시세 데이터를 준비하고 있습니다. 잠시 후 다시 방문해 주세요.")
    st.stop()


# ============================================================
# 실제 데이터 날짜
# ============================================================

latest_auction_date = df["date"].max()
latest_auction_text = latest_auction_date.strftime("%Y.%m.%d")

# 자동 업데이트 상태 + 데이터 품질 검증
try:
    update_status = json.loads(UPDATE_STATUS_FILE.read_text(encoding="utf-8")) if UPDATE_STATUS_FILE.exists() else {}
    if not isinstance(update_status, dict):
        update_status = {}
except Exception:
    update_status = {}

now_kst = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))

# Supabase가 없으면 Streamlit 로컬 파일은 재배포/재시작 시 영구 보존을 보장하지 않습니다.
if ADMIN_MODE:
    _supabase_url, _supabase_secret = get_supabase_config()
    if not (_supabase_url and _supabase_secret):
        st.warning(
            "구매기록 영구 저장소(Supabase)가 연결되지 않았습니다. "
            "현재 로컬 JSON 저장은 앱 재배포·재시작 시 보존을 보장하지 않으므로 "
            "정식 운영 전 Supabase 연결을 확인해 주세요."
        )

    last_success_text = update_status.get("last_success", "")
    last_success_dt = None
    if last_success_text:
        try:
            last_success_dt = dt.datetime.fromisoformat(last_success_text)
            if last_success_dt.tzinfo is None:
                last_success_dt = last_success_dt.replace(tzinfo=dt.timezone(dt.timedelta(hours=9)))
        except (TypeError, ValueError):
            last_success_dt = None

    # 현재 화면 데이터 자체를 검사합니다. 가격이 0 이하이거나 날짜가 없는 행은 load_data에서 이미 제외됩니다.
    quality_rows = len(df)
    quality_items = int(df["item_key"].nunique()) if quality_rows else 0
    quality_dates = int(df["date"].dt.date.nunique()) if quality_rows else 0
    quality_duplicate_rows = int(df.duplicated(subset=["item_key", "date", "grade", "unit", "avg_price"]).sum()) if quality_rows else 0
    quality_invalid_prices = int((~pd.to_numeric(df["avg_price"], errors="coerce").gt(0)).sum()) if quality_rows else 0

    if last_success_dt:
        age_hours = max(0, (now_kst - last_success_dt.astimezone(now_kst.tzinfo)).total_seconds() / 3600)
        if age_hours <= 30:
            update_label, update_color = "정상 업데이트", "#16803c"
        elif age_hours <= 48:
            update_label, update_color = "업데이트 확인 필요", "#b7791f"
        else:
            update_label, update_color = "업데이트 지연", "#c53030"
    else:
        age_hours = None
        update_label, update_color = "자동 업데이트 기록 없음", "#b7791f"

    if quality_rows and quality_invalid_prices == 0:
        quality_label, quality_color = "데이터 검증 통과", "#16803c"
    else:
        quality_label, quality_color = "데이터 확인 필요", "#c53030"

    last_update_display = last_success_dt.astimezone(now_kst.tzinfo).strftime("%Y.%m.%d %H:%M") if last_success_dt else "기록 없음"
    latest_auction_status = update_status.get("latest_auction_date", latest_auction_text.replace('.', '-'))
    query_success_days = int(update_status.get("successful_query_days", 0) or 0)
    query_failed_days = int(update_status.get("failed_query_days", 0) or 0)
    query_lookback_days = int(update_status.get("lookback_days", 15) or 15)
    api_pending_dates = [
        str(day) for day in update_status.get("api_pending_dates", [])
    ]
    official_report_date = str(update_status.get("official_report_date", ""))[:10]
    official_report_rows = int(update_status.get("official_report_rows", 0) or 0)
    official_report_complete = (
        bool(api_pending_dates)
        and all(day == official_report_date for day in api_pending_dates)
        and official_report_rows > 0
        and bool(update_status.get("official_report_last_success"))
    )

    if query_failed_days:
        query_status_text = f"조회 오류 {query_failed_days}일"
        query_status_color = "#c53030"
    elif official_report_complete:
        query_status_text = (
            f"API {query_success_days}/{query_lookback_days}일 + "
            f"오늘 공식보고서 {official_report_rows:,}건"
        )
        query_status_color = "#16803c"
    elif api_pending_dates:
        query_status_text = (
            f"API {query_success_days}/{query_lookback_days}일 · 공식보고서 대기"
        )
        query_status_color = "#b7791f"
    elif "successful_query_days" in update_status:
        query_status_text = f"조회 {query_success_days}/{query_lookback_days}일 성공"
        query_status_color = (
            "#16803c" if query_success_days == query_lookback_days else "#b7791f"
        )
    else:
        query_status_text = "조회 날짜 기록 없음"
        query_status_color = "#b7791f"

    _status_bar_html = (
        f'''<div style="display:flex;flex-wrap:wrap;gap:8px 18px;align-items:center;
        background:#f7fafc;border:1px solid #dce5ec;border-radius:11px;padding:10px 14px;
        margin:0 0 14px 0;font-size:13px;font-weight:700;color:#263746">
          <span style="color:{update_color}">● {update_label}</span>
          <span>🕒 마지막 수집: {last_update_display}</span>
          <span>📅 최신 경매일: {latest_auction_status}</span>
          <span>📦 {quality_rows:,}건 · {quality_items:,}개 품목 · {quality_dates:,}일</span>
          <span style="color:{query_status_color}">↻ {query_status_text}</span>
          <span style="color:{quality_color}">● {quality_label}</span>
        </div>'''
    )
    _status_notes = []
    if query_failed_days:
        _status_notes.append(("warning", f"최근 자동 수집에서 {query_failed_days}일의 조회 오류가 기록되어 있습니다."))
    if update_status.get("message"):
        _status_notes.append(("caption", "수집 상태: " + str(update_status["message"])[:220]))
    if update_status.get("last_attempt") and update_status.get("last_success") and update_status.get("last_attempt") != update_status.get("last_success"):
        _status_notes.append(("caption", "최근 업데이트 시도에서 오류가 기록되어 있습니다: " + str(update_status.get("message", "세부 기록 확인 필요"))[:220]))
    # 판매 기준일은 마지막 경매일 다음 날로 고정하지 않고 실제 오늘 날짜로 표시합니다.
    # 휴장일에도 직전 실제 경매가격을 사용하되 판매 기준일은 오늘로 유지합니다.
sales_date = pd.Timestamp(now_kst.date())
sales_date_text = sales_date.strftime("%Y.%m.%d")


# ============================================================
# 대표 규격 찾기
# ============================================================

@st.cache_data(ttl=300, show_spinner=False)
def choose_representative_spec(display_item):
    item_df = get_item_rows(display_item).copy()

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

    # 사용자가 직접 지정한 품목별 등급을 가장 먼저 적용합니다.
    grade_override = ITEM_GRADE_OVERRIDES.get(display_item)
    if grade_override:
        grade_order = [grade_override]
    else:
        # 품목명에 특/상 등급이 명시되어 있으면 해당 등급만 사용해 혼합 표시를 막습니다.
        grade_match = re.search(r"(?:\(|,\s*)(특|상|중|하)(?:\)|\s)", display_item)
        if grade_match:
            grade_order = [grade_match.group(1)]
        else:
            grade_order = ["특", "상", "중", "하"]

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
                    "display_unit": DISPLAY_UNITS.get(display_item, row["unit"]),
                    "date": row["date"],
                }

        # 지정한 규격이 없으면 다른 포장단위로 대체하지 않습니다.
        if display_item in STRICT_UNIT_ITEMS:
            return None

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
                    "display_unit": DISPLAY_UNITS.get(display_item, row["unit"]),
                "date": row["date"],
            }

    return None


# ============================================================
# 선택된 규격의 가격 정보
# ============================================================

@st.cache_data(ttl=300, show_spinner=False)
def get_price_info(display_item, grade, unit):
    """선택한 품목/등급/규격의 최신 가격 정보를 계산합니다.

    같은 날짜에 여러 경락행이 있으면 먼저 '하루 평균'을 만들고,
    그 하루 평균을 기준으로 전 경매 대비와 최근 7회 평균을 계산합니다.
    """
    item_df = get_item_rows(display_item).copy()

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

    # 감자 10kg = 동일 품종·등급 20kg 가격 ÷ 2 + 2,000원
    if display_item in POTATO_10KG_ITEMS:
        result["avg_price"] = result["avg_price"] / 2 + 2000
    if display_item in PRICE_ADJUSTMENTS:
        _mul, _add = PRICE_ADJUSTMENTS[display_item]
        result["avg_price"] = result["avg_price"] * _mul + _add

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

    # 이상 가격 탐지: 직전 경매 대비 ±30% 이상 또는 직전 7회 평균 대비 ±35% 이상
    # 최근 7회 평균은 현재 가격을 제외한 과거 거래일로 계산해 급변을 희석하지 않습니다.
    prior_7 = daily[daily["date"] < latest_date].tail(7)
    prior_7_average = float(prior_7["avg_price"].mean()) if not prior_7.empty else None
    prior_7_change = None
    if prior_7_average and prior_7_average > 0:
        prior_7_change = (current_price - prior_7_average) / prior_7_average * 100

    anomaly_reasons = []
    if previous_change is not None and abs(previous_change) >= 30:
        anomaly_reasons.append(f"직전 경매 대비 {previous_change:+.1f}%")
    if prior_7_change is not None and abs(prior_7_change) >= 35:
        anomaly_reasons.append(f"직전 7회 평균 대비 {prior_7_change:+.1f}%")

    # 판매 규격과 API 규격이 다를 때는 품목별로 검증된 환산계수만 적용합니다.
    price_multiplier = PRICE_MULTIPLIERS.get(display_item, 1.0)
    if price_multiplier != 1.0:
        current_price *= price_multiplier
        if previous_price is not None:
            previous_price *= price_multiplier
        if recent_average is not None:
            recent_average *= price_multiplier
        if prior_7_average is not None:
            prior_7_average *= price_multiplier

    return {
        "current_price": current_price,
        "previous_price": previous_price,
        "previous_change": previous_change,
        "recent_average": recent_average,
        "average_change": average_change,
        "prior_7_average": prior_7_average,
        "prior_7_change": prior_7_change,
        "anomaly": bool(anomaly_reasons),
        "anomaly_reason": " / ".join(anomaly_reasons),
        "date": latest_date,
    }


@st.cache_data(ttl=300, show_spinner=False)
def get_market_price_for_purchase_date(display_item, grade, unit, purchase_date):
    """구매일에 실제 적용할 시장가격을 찾습니다.

    서울시 API의 GET_DATE는 거래일(정산일)입니다.
    해당 거래일 자료에는 전날 저녁부터 진행된 경매 결과가 반영됩니다.
    따라서 구매일과 같은 거래일 자료를 우선 사용하고,
    휴장일 또는 미수신일에는 구매일 이전의 최근 거래일을 사용합니다.
    예: 10/1 구매 → 10/1 거래일 자료(9/30 저녁 경매 반영).
    """
    grade = normalize_grade(grade)
    if display_item in REFERENCE_ONLY_ITEMS:
        return None
    item_df = get_item_rows(display_item).copy()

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

    # GET_DATE는 거래일(정산일)이므로 구매일 당일 자료까지 포함합니다.
    # 휴장일이면 조건을 만족하는 가장 최근 이전 거래일이 자동 선택됩니다.
    purchase_ts = pd.Timestamp(purchase_date).normalize()
    candidates = result[result["date"].dt.normalize() <= purchase_ts].copy()

    if candidates.empty:
        return None

    auction_date = candidates["date"].max()
    daily_rows = candidates[candidates["date"] == auction_date]

    market_price = float(daily_rows["avg_price"].mean())
    if display_item in POTATO_10KG_ITEMS:
        market_price = market_price / 2 + 2000
    elif display_item in PRICE_ADJUSTMENTS:
        _mul, _add = PRICE_ADJUSTMENTS[display_item]
        market_price = market_price * _mul + _add
    else:
        market_price *= PRICE_MULTIPLIERS.get(display_item, 1.0)

    return {
        "market_price": market_price,
        "auction_date": auction_date,
        # 구매일의 판매가격은 구매일 직전 실제 경매가격을 적용합니다.
        "sales_date": purchase_ts,
    }


# ============================================================
# 세션 상태
# ============================================================

if "selected_item" not in st.session_state:
    st.session_state.selected_item = None

if "show_purchase_dashboard" not in st.session_state:
    st.session_state.show_purchase_dashboard = False
if "quote_cart" not in st.session_state:
    st.session_state.quote_cart = []
if "regular_customer" not in st.session_state:
    st.session_state.regular_customer = None
if "show_quote_cart" not in st.session_state:
    st.session_state.show_quote_cart = False
if "quote_submitted_code" not in st.session_state:
    st.session_state.quote_submitted_code = ""
if "quote_cart_last_added" not in st.session_state:
    st.session_state.quote_cart_last_added = ""


# 오늘장 디자인 시스템: 기존 스타일 위에 덮어씁니다. (색·글자·간격을 여기서 한 번에 관리)
def _produce_strip():
    import base64
    cells = ""
    for name, label in (("06_청상추", "청상추"), ("04_홍고추", "홍고추"), ("14_청경채", "청경채"),
                        ("37_노랑파프리카", "노랑 파프리카"), ("33_수입당근", "당근"), ("34_가지", "가지")):
        path = Path(__file__).parent / "assets" / "produce" / f"{name}.webp"
        if path.exists():
            data = base64.b64encode(path.read_bytes()).decode()
            cells += f'<figure><img alt="{label}" src="data:image/webp;base64,{data}"><figcaption>{label}</figcaption></figure>'
    return f'<div class="tj-strip">{cells}</div>'

_TJ_LOGO_B64 = "PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCIgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0Ij48cmVjdCB3aWR0aD0iNjQiIGhlaWdodD0iNjQiIHJ4PSIxNSIgZmlsbD0iIzBGM0YyQSIvPjxwYXRoIGQ9Ik0xNiA0N2ExNiAxNiAwIDAgMSAzMiAweiIgZmlsbD0iI0YyQjIwMCIvPjxwYXRoIGQ9Ik0zMiA0N1YyNiIgc3Ryb2tlPSIjZmZmIiBzdHJva2Utd2lkdGg9IjMuMiIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIi8+PHBhdGggZD0iTTMyIDMzQzIyIDMzIDE3IDI3IDE3IDE5YzggMCAxNSA0IDE1IDE0eiIgZmlsbD0iIzlCRTBCMiIvPjxwYXRoIGQ9Ik0zMiAyNmMwLTggNi0xMyAxNS0xMyAwIDgtNiAxMy0xNSAxM3oiIGZpbGw9IiNmZmYiLz48cmVjdCB4PSIxMSIgeT0iNDciIHdpZHRoPSI0MiIgaGVpZ2h0PSIzLjYiIHJ4PSIxLjgiIGZpbGw9IiNmZmYiLz48L3N2Zz4K"


def _brandbar_html():
    return (
        '<div class="tj-brandbar"><img class="tj-logo" alt="" src="data:image/svg+xml;base64,'
        + _TJ_LOGO_B64
        + '"><b>오늘장</b><span>남촌 농산물도매시장</span></div>'
    )


def _apply_tj_design():
    st.markdown("<style>@import url('https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/static/pretendard.min.css');</style>", unsafe_allow_html=True)
    st.markdown("""<style>
.stApp [class*="st-key-regular_login_box"]{position:absolute !important;top:80px;right:max(14px,calc((100% - 940px) / 2));z-index:50;width:auto !important}
.stApp [class*="st-key-regular_login_box"] [data-testid="stPopover"]{width:auto !important}
.stApp [class*="st-key-regular_login_box"] button{min-height:40px !important;padding:6px 14px !important;border:0 !important;border-radius:999px !important;background:#0f3f2a !important;box-shadow:0 2px 8px rgba(15,63,42,.25) !important}
.stApp [class*="st-key-regular_login_box"] button p,.stApp [class*="st-key-regular_login_box"] button span{color:#fff !important;font-weight:800 !important;font-size:14px !important;white-space:nowrap !important}
.stApp [class*="st-key-regular_login_box"] button svg{fill:#ffd35a !important}
.stMain .block-container,[data-testid="stMainBlockContainer"]{position:relative}
@media (max-width:480px){.stApp [class*="st-key-regular_login_box"] button{padding:4px 9px !important;min-height:36px !important}.stApp [class*="st-key-regular_login_box"] button p,.stApp [class*="st-key-regular_login_box"] button span{font-size:12.5px !important}.stApp [class*="st-key-regular_login_box"]{top:82px}}
:root{--tj-deep:#0f3f2a;--tj-green:#17754a;--tj-soft:#eef5ef;--tj-surface:#f5f7f4;--tj-line:#d9e1db;--tj-ink:#14201a;--tj-mute:#4c5a52;--tj-up:#c42b2b;--tj-down:#1a5cc0;--tj-amber:#fff6dc}
.stApp,.stApp p,.stApp label,.stApp input,.stApp textarea,.stApp button,.stApp h1,.stApp h2,.stApp h3,.stApp h4,.stApp [data-testid="stMarkdownContainer"]{font-family:'Pretendard','Noto Sans KR','Apple SD Gothic Neo','Malgun Gothic',sans-serif !important}
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stMain"]{background:#f3f7e6 !important}
.stApp{color:var(--tj-ink);font-variant-numeric:tabular-nums}
.stApp p,.stApp label{letter-spacing:-.01em}
.tj-point span,.tj-step p,.tj-notice p,.tj-info .v,.todayjang-hero p,.section-sub{word-break:keep-all;overflow-wrap:break-word}
.stApp [data-testid="stElementContainer"]:has([data-testid="stMarkdownContainer"]>style:only-child){display:none !important}
.block-container{padding-top:3.6rem !important;padding-bottom:110px !important;max-width:1100px !important}
@media(max-width:640px){.block-container{padding-left:14px !important;padding-right:14px !important}}
.stApp a:focus-visible,.stApp button:focus-visible,.stApp input:focus-visible,.stApp [role="radio"]:focus-visible{outline:3px solid #f2b200 !important;outline-offset:2px !important}

/* 상단 브랜드 줄과 관리자 버튼 */
.tj-brandbar{display:flex;align-items:center;gap:10px;min-height:44px;padding:4px 0 6px}
.tj-logo{width:38px;height:38px;flex:none;display:block}
.tj-brandbar b{font-size:26px;font-weight:900;letter-spacing:-.04em;color:var(--tj-deep)}
.tj-brandbar span{font-size:14px;font-weight:600;color:var(--tj-mute)}
.stApp .st-key-admin_topbar button{min-height:36px !important;padding:4px 12px !important;border:1px solid var(--tj-line) !important;border-radius:999px !important;background:#fff !important;box-shadow:none !important}
.stApp .st-key-admin_topbar button p,.stApp .st-key-admin_topbar button span{color:var(--tj-mute) !important;font-size:13px !important;font-weight:700 !important}

/* 페이지 이동 탭: 한 줄 유지, 지금 위치는 굵은 밑줄 */
div[data-testid="stHorizontalBlock"]:has(.st-key-todayjang_nav_brand){flex-wrap:nowrap !important;gap:0 !important;border-bottom:2px solid var(--tj-line);margin-bottom:20px}
div[data-testid="stHorizontalBlock"]:has(.st-key-todayjang_nav_brand)>div{min-width:0 !important;flex:1 1 0 !important;width:auto !important}
.stApp [class*="st-key-todayjang_nav_"] button{background:transparent !important;border:0 !important;border-bottom:5px solid transparent !important;border-radius:0 !important;box-shadow:none !important;min-height:54px !important;margin-bottom:-2px}
.stApp [class*="st-key-todayjang_nav_"] button p{color:var(--tj-mute) !important;font-size:18px !important;font-weight:700 !important}
.stApp [class*="st-key-todayjang_nav_"] button[kind="primary"],.stApp [class*="st-key-todayjang_nav_"] [data-testid="stBaseButton-primary"]{border-bottom-color:var(--tj-green) !important}
div[data-testid="stHorizontalBlock"]:has(.st-key-todayjang_nav_admin) [class*="st-key-todayjang_nav_"] button p{font-size:14px !important;white-space:nowrap !important;letter-spacing:-.04em !important}
div[data-testid="stHorizontalBlock"]:has(.st-key-todayjang_nav_admin) [class*="st-key-todayjang_nav_"] button{padding-left:2px !important;padding-right:2px !important}
.stApp [class*="st-key-todayjang_nav_"] [data-testid="stBaseButton-primary"] p{color:var(--tj-deep) !important;font-weight:900 !important}
@media(max-width:640px){.stApp [class*="st-key-todayjang_nav_"] button p{font-size:16px !important}}

/* 버튼·입력 */
.stApp [data-testid="stBaseButton-primary"],.stApp [data-testid="stBaseButton-primaryFormSubmit"]{background:var(--tj-green) !important;border:0 !important;border-radius:10px !important;min-height:54px !important;box-shadow:none !important}
.stApp [data-testid="stBaseButton-primary"] p,.stApp [data-testid="stBaseButton-primaryFormSubmit"] p{color:#fff !important;font-size:18px !important;font-weight:800 !important}
.stApp [data-testid="stBaseButton-primary"]:hover{background:var(--tj-deep) !important}
.stApp [data-testid="stBaseButton-secondary"]{border:1.5px solid #b9c5bc !important;border-radius:10px !important;background:#fff !important;min-height:48px;box-shadow:none !important}
.stApp [data-testid="stBaseButton-secondary"] p{font-size:16px !important;font-weight:700 !important;color:var(--tj-ink) !important}
.stApp div[data-baseweb="input"],.stApp div[data-baseweb="base-input"],.stApp div[data-baseweb="select"]>div{border:1.5px solid #b9c5bc !important;border-radius:10px !important;background:#fff !important}
.stApp div[data-baseweb="input"]:focus-within{border-color:var(--tj-green) !important;box-shadow:0 0 0 3px rgba(23,117,74,.2) !important}
.stApp input,.stApp textarea{font-size:17px !important;min-height:50px;color:var(--tj-ink) !important}
.stApp [data-testid="stWidgetLabel"] p{font-size:15px !important;font-weight:700 !important;color:var(--tj-mute) !important}
.stApp [data-testid="stForm"]{border:1.5px solid var(--tj-line) !important;border-radius:16px !important;padding:20px !important;background:var(--tj-surface) !important}
.stApp [data-testid="stLinkButton"] a[href*="pf.kakao.com"]{background:#fee500 !important;border:0 !important;border-radius:10px !important;min-height:54px !important;color:#191600 !important}
.stApp [data-testid="stLinkButton"] a[href*="pf.kakao.com"] p{color:#191600 !important;font-size:18px !important;font-weight:800 !important}

/* 소개 화면 */
.todayjang-hero{background:var(--tj-deep) !important;border-radius:18px !important;box-shadow:none !important;text-align:left !important;padding:44px 30px 40px !important}
.todayjang-hero h1{color:#fff !important;font-weight:900 !important;font-size:clamp(38px,9vw,68px) !important;line-height:1.16 !important;letter-spacing:-.04em !important;text-align:left !important;margin:0 0 18px !important;padding:0 !important}
.todayjang-hero p{color:#dcebe1 !important;margin:0 !important;font-size:clamp(17px,4.4vw,21px) !important;line-height:1.65 !important;text-align:left !important}
.todayjang-hero p b{color:#fff;font-weight:800}
.todayjang-hero .todayjang-kicker{display:none}
.tj-hero-sm{padding:30px 26px 28px !important}
.tj-banner{display:flex;align-items:center;gap:12px;padding:0 0 18px;margin:0 0 20px;border-bottom:1px solid rgba(255,255,255,.22)}
.tj-slogan-bar{background:var(--tj-deep);border-radius:16px;padding:14px 18px;margin:16px 0 18px}
.tj-slogan-bar .tj-banner{padding:0;margin:0;border:0}
.tj-banner img{width:46px;height:46px;border-radius:12px;flex:0 0 46px;background:#fff;padding:3px;box-sizing:border-box}
.tj-banner>div{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 14px;min-width:0}
.tj-banner b{color:#fff;font-size:24px;font-weight:900;letter-spacing:-.03em;line-height:1.15}
.tj-banner span{color:#ffd35a;font-size:16px;font-weight:800;letter-spacing:-.02em;word-break:keep-all}
.todayjang-hero p.tj-banner-sub{margin-top:14px !important;font-size:15px !important;color:#bcd6c4 !important;line-height:1.55 !important;word-break:keep-all}
.tj-hero-sm h1{font-size:clamp(30px,7vw,46px) !important}
.tj-strip{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:0}
.tj-split{display:flex !important;flex-wrap:wrap;gap:28px;align-items:center}
.tj-split .tj-hero-text{flex:1 1 340px;min-width:0}
.tj-split .tj-strip{flex:1 1 300px;max-width:440px}
.tj-split .tj-strip img{background:#fff}
.tj-split .tj-strip figcaption{color:#fff;font-size:16px;margin-top:8px}
.tj-strip figure{margin:0}
.tj-strip img{width:100%;aspect-ratio:1;object-fit:contain;background:var(--tj-surface);border-radius:14px;display:block}
.tj-strip figcaption{font-weight:800;text-align:center}
.tj-home-h1{margin:16px 0 10px;font-size:clamp(34px,9.5vw,54px);line-height:1.13;font-weight:900;letter-spacing:-.045em;color:var(--tj-deep);word-break:keep-all}
.tj-home-sub{margin:0 0 22px;font-size:18px;line-height:1.6;color:var(--tj-mute);word-break:keep-all}
.tj-home-sub b{color:var(--tj-ink);font-weight:800}
.tj-board{background:#0e2a1d;color:#f3f1e8;border-radius:16px;padding:4px 20px 16px;margin:0 0 18px}
.tj-board-head{display:flex;justify-content:space-between;align-items:baseline;gap:12px;padding:15px 0 12px;border-bottom:2px solid #f2b200}
.tj-board-head b{font-size:18px;font-weight:900;letter-spacing:-.02em;color:#f3f1e8}
.tj-board-head span{font-size:13px;font-weight:600;color:#b9cdbf}
.tj-board-row{display:flex;justify-content:space-between;align-items:center;gap:14px;padding:13px 0;border-bottom:1px dashed rgba(243,241,232,.22)}
.tj-board-row .n{display:block;font-size:19px;font-weight:800;color:#f3f1e8;letter-spacing:-.02em}
.tj-board-row .u{display:block;margin-top:2px;font-size:13px;font-weight:600;color:#a9c0b0}
.tj-board-row .r{display:flex;flex-direction:column;align-items:flex-end;flex:none}
.tj-board-row .p{font-size:23px;font-weight:900;color:#ffd35a;font-variant-numeric:tabular-nums;letter-spacing:-.02em}
.tj-board-row .c{margin-top:2px;font-size:13px;font-weight:800;font-variant-numeric:tabular-nums}
.tj-board-row .c.up{color:#ff9f90}.tj-board-row .c.down{color:#8fc5ff}.tj-board-row .c.flat{color:#a9c0b0}
.tj-board-row:nth-last-child(2){border-bottom:0}
.stApp .st-key-home_search_row [data-testid="stForm"]{border:0 !important;padding:0 !important;background:transparent !important;box-shadow:none !important}
.stApp .st-key-home_search_row [data-testid="InputInstructions"]{display:none !important}
.stApp .st-key-home_search_row [data-testid="stHorizontalBlock"]{flex-wrap:nowrap !important;gap:8px !important;align-items:stretch !important}
.stApp .st-key-home_search_row [data-testid="stColumn"]:first-child{flex:1 1 auto !important;min-width:0 !important}
.stApp .st-key-home_search_row [data-testid="stColumn"]:last-child{flex:0 0 92px !important;min-width:92px !important}
.stApp .st-key-home_search_row button{min-height:50px !important;font-size:18px !important;font-weight:900 !important}
.stApp .st-key-home_search_row input{min-height:50px !important;font-size:17px !important}
.tj-board-foot{margin:16px 0 0;font-size:13px;line-height:1.55;color:#b9cdbf;word-break:keep-all}
.tj-home-strip{margin:26px 0 6px;max-width:none}
@media (min-width:700px){.tj-home-strip .tj-strip{grid-template-columns:repeat(6,1fr)}}
.tj-home-strip .tj-strip figcaption{color:var(--tj-ink);font-size:15px;margin-top:6px}
.tj-points{margin:22px 0 0}
.tj-points .tj-point{border:0;border-left:4px solid var(--tj-green);padding:2px 0 2px 16px;margin:0 0 22px}
.tj-ticket{margin:8px 0 10px;padding:6px 18px 10px;background:#fff;border:1.5px dashed #8fb09b;border-radius:8px}
.tj-ticket-t{padding:12px 0 4px;font-size:15px;font-weight:900;color:var(--tj-deep)}
.tj-ticket .row{display:flex;align-items:baseline;gap:8px;padding:11px 0}
.tj-ticket .k{white-space:nowrap;font-size:16px;font-weight:800;color:var(--tj-deep)}
.tj-ticket .d{flex:1;min-width:12px;border-bottom:2px dotted #b4c8ba;transform:translateY(-4px)}
.tj-ticket .v{text-align:right;font-size:17px;font-weight:700;color:var(--tj-ink);line-height:1.4;word-break:keep-all}
.tj-point{padding:18px 2px;border-bottom:1px solid var(--tj-line)}
.tj-point b{display:block;font-size:21px;font-weight:900;color:var(--tj-deep);margin-bottom:5px;letter-spacing:-.03em}
.tj-point span{font-size:17px;color:var(--tj-mute);line-height:1.6}
.tj-info{margin:20px 0 8px;border:1.5px solid #c5dccb;border-radius:14px;background:var(--tj-soft);padding:4px 20px}
.tj-info>div{display:flex;gap:16px;align-items:baseline;padding:14px 0;border-bottom:1px solid #d3e3d7}
.tj-info>div:last-child{border-bottom:0}
.tj-info .k{flex:0 0 88px;font-size:16px;font-weight:800;color:var(--tj-deep)}
.tj-info .v{font-size:18px;font-weight:700;color:var(--tj-ink);line-height:1.45}
.tj-step{display:flex;gap:16px;align-items:flex-start;padding:18px 0;border-bottom:1px solid var(--tj-line)}
.tj-step .tj-n{flex:0 0 36px;height:36px;border-radius:50%;background:var(--tj-deep);color:#fff;display:flex;align-items:center;justify-content:center;font-size:18px;font-weight:900}
.tj-step b{display:block;font-size:19px;font-weight:900;margin-bottom:4px}
.tj-step p{margin:0;font-size:16px;line-height:1.6;color:var(--tj-mute)}
.tj-notice{margin:20px 0 26px;padding:18px 20px;border:1.5px solid #e6d08a;border-radius:14px;background:var(--tj-amber)}
.tj-notice b{display:block;font-size:19px;font-weight:900;margin-bottom:6px;color:#5c4300}
.tj-notice p{margin:0;font-size:16px;line-height:1.65;color:#4a3a0e}

/* 시세 화면: 카테고리 막대 */
.stApp .st-key-home_category_nav{border:1px solid var(--tj-line) !important;border-top:1px solid var(--tj-line) !important;border-radius:0 0 16px 16px !important;background:rgba(255,255,255,.98) !important;box-shadow:0 8px 18px rgba(20,32,26,.08) !important}
.home-category-nav-title{font-size:17px !important;font-weight:900 !important;color:var(--tj-deep) !important}
.home-category-nav-hint{background:var(--tj-soft) !important;color:var(--tj-green) !important;font-size:12px !important}
.stApp .st-key-home_category_nav .st-key-home_category_filter [role="radio"]{min-height:44px !important;padding:8px 16px !important;border:1.5px solid #b9c5bc !important;border-radius:999px !important;background:#fff !important;box-shadow:none !important;color:var(--tj-ink) !important;font-size:16px !important;font-weight:700 !important}
.stApp .st-key-home_category_nav .st-key-home_category_filter [role="radio"][aria-checked="true"]{border-color:var(--tj-deep) !important;background:var(--tj-deep) !important;font-weight:900 !important}

/* 시장 한눈에 보기: 초록 계열 */
.stApp .st-key-market_section .market-section-heading .section-title{font-size:28px !important;font-weight:900 !important;color:var(--tj-deep) !important;text-shadow:none !important;letter-spacing:-.04em !important}
.market-auction-badge{background:var(--tj-soft) !important;border:1px solid #c5dccb !important;color:var(--tj-deep) !important;font-size:14px !important}
.section-sub{font-size:16px !important;color:var(--tj-mute) !important;line-height:1.6}
.market-rank-panel{border:1.5px solid #c5dccb !important;border-radius:16px !important;background:#fff !important;box-shadow:none !important;padding:18px !important}
.market-rank-title{font-size:19px !important;font-weight:900 !important;color:var(--tj-deep) !important}
.market-rank-row{min-height:76px !important;gap:12px !important;border-top:1px solid #e3ebe5 !important}
.market-rank-number{flex:0 0 38px !important;height:38px !important;border-radius:50% !important;background:var(--tj-soft) !important;color:var(--tj-deep) !important;font-size:18px !important}
.market-rank-name{font-size:19px !important;font-weight:800 !important}
.market-rank-meta{font-size:13px !important;color:var(--tj-mute) !important}
.market-rank-change{font-size:19px !important;font-weight:900 !important;color:var(--tj-up) !important}
.market-rank-panel.down .market-rank-change{color:var(--tj-down) !important}
.market-rank-price{font-size:15px !important;font-weight:700 !important;color:var(--tj-ink) !important}
@media(max-width:700px){
 .stApp .st-key-market_section .market-section-heading .section-title{font-size:23px !important}
 .market-auction-badge{font-size:12px !important;padding:5px 10px !important}
 .market-rank-title{font-size:18px !important}.market-rank-panel{padding:14px !important}
 .market-rank-name{font-size:18px !important}.market-rank-meta{font-size:13px !important}
 .market-rank-change{font-size:18px !important}.market-rank-price{font-size:14px !important}
 .market-rank-row{gap:10px !important;min-height:72px !important}
 .st-key-market_section div[data-testid="stHorizontalBlock"]{flex-wrap:wrap !important}
 .st-key-market_section div[data-testid="stHorizontalBlock"]>div{min-width:100% !important}
}

/* 품목 카드: 흰색, 가격은 크게, 등락은 색+화살표 */
.home-category-heading{border-left:0 !important;border-bottom:2px solid var(--tj-deep);border-radius:0 !important;background:transparent !important;padding:10px 2px !important;font-size:21px !important;color:var(--tj-deep) !important}
.stApp .st-key-produce_section [class*="st-key-product_card_"]{border:1px solid var(--tj-line) !important;border-radius:14px !important;box-shadow:none !important;background:#fff !important}
.stApp .mobile-produce-card{border:0 !important;box-shadow:none !important}
.mobile-produce-photo{border-radius:12px !important;background:var(--tj-surface) !important;border:0 !important}
.mobile-produce-name{font-size:21px !important;font-weight:900 !important;color:var(--tj-ink) !important;letter-spacing:-.03em}
.mobile-produce-category{background:var(--tj-soft) !important;border:1px solid #cfe0d3 !important;color:var(--tj-deep) !important;font-size:13px !important;font-weight:700 !important;padding:2px 8px !important}
.mobile-produce-spec{font-size:15px !important;color:var(--tj-mute) !important;font-weight:700 !important;line-height:1.25 !important}
.mobile-produce-price{font-size:24px !important;font-weight:900 !important;color:var(--tj-ink) !important;letter-spacing:-.03em}
.mobile-produce-date{font-size:12px !important;color:var(--tj-mute) !important}
.mobile-produce-change{display:inline-block !important;margin-top:5px !important;padding:3px 8px !important;border-radius:8px !important;font-size:14px !important;font-weight:800 !important}
.chg-up{background:#fdeceb;color:#a82020 !important}.chg-down{background:#e8f0fc;color:#174fa8 !important}
.chg-flat{background:var(--tj-surface);color:var(--tj-mute) !important}.chg-warn{background:var(--tj-amber);color:#6b4a00 !important}
.mobile-produce-photo-wrap .market-reference-badge{font-size:11px !important;line-height:1.25 !important;white-space:normal !important;color:var(--tj-mute) !important;background:transparent !important;border:0 !important}

/* 장바구니: 아래쪽에 고정된 초록 알약 */
.stApp .st-key-floating_quote_dock{top:auto !important;bottom:18px !important;right:18px !important;width:auto !important;min-width:200px}
.stApp .st-key-floating_quote_dock button{background:var(--tj-deep) !important;border:0 !important;border-radius:999px !important;min-height:56px !important;padding:0 22px !important;box-shadow:0 8px 22px rgba(15,63,42,.38) !important}
.stApp .st-key-floating_quote_dock button *{color:#fff !important;font-size:17px !important;font-weight:800 !important}
@media(max-width:768px){.stApp .st-key-floating_quote_dock{right:12px !important;bottom:14px !important;width:auto !important;min-width:176px}.stApp .st-key-floating_quote_dock button{min-height:54px !important}}

/* 카테고리 펼침 줄, 탭 호버, 패널 정리 */
.stApp .st-key-produce_section [class*="st-key-home_category_toggle_"] button{justify-content:flex-start !important;min-height:56px !important;padding:0 18px !important;border:1.5px solid #b9c5bc !important;border-radius:12px !important;background:#fff !important;box-shadow:none !important}
.stApp .st-key-produce_section [class*="st-key-home_category_toggle_"] button p,.stApp .st-key-produce_section [class*="st-key-home_category_toggle_"] button span{color:var(--tj-ink) !important;-webkit-text-fill-color:var(--tj-ink) !important;font-size:18px !important;font-weight:800 !important;white-space:pre-wrap !important;text-align:left !important}
.stApp .st-key-produce_section [class*="st-key-home_category_toggle_"] [data-testid="stBaseButton-primary"]{background:var(--tj-deep) !important;border-color:var(--tj-deep) !important}
.stApp .st-key-produce_section [class*="st-key-home_category_toggle_"] [data-testid="stBaseButton-primary"] p,.stApp .st-key-produce_section [class*="st-key-home_category_toggle_"] [data-testid="stBaseButton-primary"] span{color:#fff !important;-webkit-text-fill-color:#fff !important}
.stApp [class*="st-key-todayjang_nav_"] button:hover{background:var(--tj-soft) !important}
.stApp [class*="st-key-todayjang_nav_"] [data-testid="stBaseButton-primary"]:hover p{color:var(--tj-deep) !important}
.market-rank-panel{height:auto !important;margin-bottom:12px}
.stApp .st-key-market_section{background:var(--tj-soft) !important;border:1px solid #c5dccb !important;border-radius:18px !important;box-shadow:none !important}
.stApp .st-key-produce_section{border:1px solid var(--tj-line) !important;border-radius:18px !important;box-shadow:none !important;background:#fff !important}

/* 카드 칸 높이를 글자 크기에 맞게 늘림 (버튼 위치 규칙은 그대로) */
.stApp .st-key-produce_section .mobile-produce-card{min-height:112px !important}
.stApp .st-key-produce_section .mobile-produce-info,.stApp .st-key-produce_section .mobile-produce-pricebox{height:auto !important;min-height:88px !important}
.stApp .st-key-produce_section .mobile-produce-name{min-height:0 !important}
.stApp .st-key-produce_section .mobile-produce-category{display:block !important;margin-top:6px !important;max-height:none !important}
.stApp .st-key-produce_section .mobile-produce-spec{margin-top:6px !important;max-height:none !important}
.stApp .st-key-produce_section .mobile-produce-change{min-height:0 !important;display:inline-block !important}
@media(max-width:640px){.stApp .st-key-produce_section .mobile-produce-category{display:none !important}}

/* 카테고리 라벨(알약 모양)과 카드 버튼 크기 */
.stApp .st-key-home_category_filter label[data-testid="stRadioOption"]{min-height:44px;padding:8px 16px !important;border:1.5px solid #b9c5bc;border-radius:999px;background:#fff;margin:0 !important}
.stApp .st-key-home_category_filter label[data-testid="stRadioOption"]>div>div:first-child{display:none !important}
.stApp .st-key-home_category_filter label[data-testid="stRadioOption"] p{font-size:16px !important;font-weight:700 !important;color:var(--tj-ink) !important;white-space:nowrap}
.stApp .st-key-home_category_filter label[data-testid="stRadioOption"][data-selected="true"]{background:var(--tj-deep);border-color:var(--tj-deep)}
.stApp .st-key-home_category_filter label[data-testid="stRadioOption"][data-selected="true"] p{color:#fff !important;font-weight:900 !important}
.stApp .st-key-produce_section [class*="st-key-product_card_"] [class*="st-key-product_actions_"]{width:46px !important}
.stApp .st-key-produce_section [class*="st-key-product_card_"] [class*="st-key-product_actions_"] div[data-testid="stHorizontalBlock"]{grid-template-columns:46px !important;grid-auto-rows:46px !important;width:46px !important;gap:8px !important}
.stApp .st-key-produce_section [class*="st-key-product_card_"] [class*="st-key-product_actions_"] [data-testid="stColumn"],.stApp .st-key-produce_section [class*="st-key-product_card_"] [class*="st-key-product_actions_"] [data-testid="column"]{width:46px !important;min-width:46px !important;max-width:46px !important}
.stApp .st-key-produce_section [class*="st-key-product_card_"] [class*="st-key-product_actions_"] div[data-testid="stButton"] button{width:46px !important;min-width:46px !important;height:46px !important;min-height:46px !important;font-size:20px !important;border-radius:12px !important}
.stApp .st-key-produce_section [class*="st-key-product_actions_"] [class*="st-key-quote_add_"] [data-testid="stBaseButton-secondary"]{background:var(--tj-green) !important;border:0 !important}
.stApp .st-key-produce_section .mobile-produce-info{padding-right:54px !important}
.stApp .st-key-produce_section .mobile-produce-card{min-height:116px !important}
/* 품목 카드 사이 간격 좁히기 */
.stApp .st-key-produce_section [class*="st-key-product_list_"][data-testid="stVerticalBlock"],.stApp .st-key-produce_section [class*="st-key-product_list_"] > div[data-testid="stVerticalBlock"]{gap:8px !important}
.stApp .st-key-produce_section [class*="st-key-product_card_"]{margin:0 !important}
/* 카드 안쪽 아래 여백 제거 */
.stApp .st-key-produce_section [class*="st-key-product_card_"] .mobile-produce-card{margin:0 !important}
/* PC: 장바구니·상세 버튼을 가로로 놓아 카드 높이를 줄임 */
@media(min-width:641px){
 .stApp .st-key-produce_section [class*="st-key-product_card_"] [class*="st-key-product_actions_"]{width:100px !important}
 .stApp .st-key-produce_section [class*="st-key-product_card_"] [class*="st-key-product_actions_"] div[data-testid="stHorizontalBlock"]{grid-template-columns:46px 46px !important;width:100px !important}
 .stApp .st-key-produce_section .mobile-produce-card{min-height:92px !important}
 .stApp .st-key-produce_section .mobile-produce-info,.stApp .st-key-produce_section .mobile-produce-pricebox{min-height:0 !important}
 .stApp .st-key-produce_section .mobile-produce-info{padding-right:112px !important}
}
/* 가격 글씨가 잘리지 않도록: 가격 칸은 내용만큼 넓히고, 좁은 화면에서는 글씨를 줄임 */
.stApp .st-key-produce_section .mobile-produce-pricebox{flex:0 0 auto !important;width:auto !important;min-width:96px !important;max-width:none !important;overflow:visible !important}
.stApp .st-key-produce_section .mobile-produce-price{white-space:nowrap !important}
@media (max-width:640px){
  .stApp .mobile-produce-price{font-size:19px !important;letter-spacing:-.05em !important}
  .stApp .mobile-produce-name{font-size:18px !important}
}
@media (max-width:380px){
  .stApp .mobile-produce-price{font-size:17px !important}
}

/* 제목·안내 글 */
.stApp h2,.stApp h3{font-size:24px !important;font-weight:900 !important;color:var(--tj-deep) !important;letter-spacing:-.03em}
.stApp [data-testid="stCaptionContainer"]{font-size:15px !important;color:var(--tj-mute) !important}
@media(prefers-reduced-motion:reduce){*{transition:none !important;animation:none !important}}
</style>""", unsafe_allow_html=True)

# 플로팅 장바구니는 고객 화면에서만 표시하고, 관리자 로그인 상태에서는 숨깁니다.
if not st.session_state.show_quote_cart and not ADMIN_MODE and st.session_state.get("site_page", "brand") != "brand":
    render_floating_quote_cart()


# ============================================================
# 상단 브랜드바 + 메뉴 (관리자 로그인 시에만 '관리자' 메뉴가 보입니다)
# ============================================================
if "site_page" not in st.session_state:
    st.session_state.site_page = "brand"
if st.session_state.site_page == "admin" and not ADMIN_MODE:
    st.session_state.site_page = "brand"


def _render_site_nav():
    st.markdown(_brandbar_html(), unsafe_allow_html=True)
    _labels = [("brand", "오늘장 소개"), ("market", "농산물 시세"), ("order", "주문 · 견적")]
    if ADMIN_MODE:
        _labels.append(("admin", "관리자"))
    _cols = st.columns(len(_labels), gap="small")
    for _col, (_key, _label) in zip(_cols, _labels):
        with _col:
            if st.button(
                _label,
                key=f"todayjang_nav_{_key}",
                type="primary" if st.session_state.site_page == _key else "secondary",
                use_container_width=True,
            ):
                st.session_state.site_page = _key
                st.session_state.show_purchase_dashboard = False
                st.session_state.selected_item = None
                st.session_state.show_quote_cart = False
                st.rerun()


# 사진 라이브러리 (관리자 사진 정리 탭과 시세 화면이 함께 사용)
@st.cache_data(ttl=60, show_spinner=False)
def _load_photo_overrides():
    try:
        rows = supabase_request(
            "GET", "product_photo_overrides",
            params={"select": "item_name,photo_file", "limit": "1000"},
        ) or []
        return {str(r["item_name"]): str(r["photo_file"]) for r in rows if r.get("photo_file")}
    except Exception:
        return {}

PHOTO_OVERRIDES = _load_photo_overrides()

# 저장소 내부 농산물 사진을 사용해 외부 이미지 요청과 로딩 지연을 방지합니다.
PRODUCE_PHOTOS = {
    "tomato": "tomato.webp",
    "potato": "potato_user.webp",
    "onion": "onion_user.webp",
    "onion_import": "onion_import.webp",
    "carrot": "carrot_user.webp",
    "spinach": "spinach_user.webp",
    "lettuce": "lettuce_green_user.webp",
    "lettuce_green": "lettuce_green_user.webp",
    "lettuce_red": "lettuce_red_user.webp",
    "cucumber": "cucumber_user.webp",
    "eggplant": "eggplant_user.webp",
    "button_mushroom": "button_mushroom.webp",
    "oyster_mushroom": "oyster_mushroom_user.webp",
    "king_oyster_mushroom": "king_oyster_user.webp",
    "enoki_mushroom": "enoki_user.webp",
    "shiitake_mushroom": "shiitake_user.webp",
    "napa_cabbage": "napa_cabbage_user.webp",
    "cabbage": "cabbage_user.webp",
    "radish": "radish_user.webp",
    "daikon": "daikon.webp",
    "zucchini": "zucchini.webp",
    "kabocha": "kabocha.webp",
    "bell_pepper": "bell_pepper_user.webp",
    "paprika": "paprika_user.webp",
    "chives": "chives_user.webp",
    "crown_daisy": "crown_daisy_user.webp",
    "asparagus": "asparagus.webp",
    "broccoli": "broccoli_user.webp",
    "garlic": "garlic.webp",
    "peeled_garlic": "peeled_garlic_user.webp",
    "scallion": "scallion_user.webp",
    "sweet_potato": "sweet_potato_user.webp",
    "wood_ear": "wood_ear.webp",
    "beet": "beet.webp",
    "green_chili": "green_chili_user.webp",
    "long_green_chili": "long_green_chili.webp",
    "red_chili": "red_chili.webp",
    "shishito_pepper": "shishito_user.webp",
    "lotus_root": "lotus_root.webp",
    "young_greens": "young_greens.webp",
    # Wikimedia Commons에서 품목을 확인한 추가 실사 사진
    "dotnamul": "dotnamul.webp",
    "bangpung": "https://upload.wikimedia.org/wikipedia/commons/thumb/e/ee/Peucedanum_japonicum_Leaflets_with_obtuse_tip_and_obtuse_base_planted_on_the_field_in_Ishigaki%2C_Okinawa.jpg/1280px-Peucedanum_japonicum_Leaflets_with_obtuse_tip_and_obtuse_base_planted_on_the_field_in_Ishigaki%2C_Okinawa.jpg",
    "minari": "https://upload.wikimedia.org/wikipedia/commons/thumb/1/18/Oenanthe_javanica.JPG/1280px-Oenanthe_javanica.JPG",
    "aook": "https://upload.wikimedia.org/wikipedia/commons/thumb/b/b1/20140302Malva_verticillata.jpg/1280px-20140302Malva_verticillata.jpg",
    "bokchoy": "bokchoy_user.webp",
    "bireum": "https://upload.wikimedia.org/wikipedia/commons/thumb/4/44/Leaves_of_Amaranthus_tricolor.jpg/1280px-Leaves_of_Amaranthus_tricolor.jpg",
    "chwinamul": "https://upload.wikimedia.org/wikipedia/commons/thumb/0/02/Aster_scaber_01.JPG/682px-Aster_scaber_01.JPG",
    "sebalnamul": "https://commons.wikimedia.org/wiki/Special:FilePath/Sebalnamul_(Spergularia_marina).jpg",
    "tot": "https://upload.wikimedia.org/wikipedia/commons/thumb/f/f0/Hijiki2.JPG/960px-Hijiki2.JPG",
    "swiss_chard": "https://upload.wikimedia.org/wikipedia/commons/thumb/8/87/SwissChard.jpg/1024px-SwissChard.jpg",
    "chamnamul": "https://commons.wikimedia.org/wiki/Special:FilePath/Chamnamul_flower_(Pimpinella_brachycarpa).jpg",
    "water_spinach": "https://upload.wikimedia.org/wikipedia/commons/thumb/0/0e/Water_spinach.jpg/960px-Water_spinach.jpg",
    "oakleaf": "https://upload.wikimedia.org/wikipedia/commons/thumb/5/5f/Oak_Leaf_Lettuce.JPG/1200px-Oak_Leaf_Lettuce.JPG",
    "mustard_greens": "https://upload.wikimedia.org/wikipedia/commons/5/50/Mustard_greens.jpg",
    "kale": "https://upload.wikimedia.org/wikipedia/commons/thumb/5/53/Kale_%28Green_Vegetable%29.jpg/960px-Kale_%28Green_Vegetable%29.jpg",
    "coriander": "coriander_user.webp",
    "radicchio": "https://commons.wikimedia.org/wiki/Special:FilePath/Radicchio.jpg",
    "gosari_1kg": "gosari_1kg.webp",
    "gosari_10kg": "gosari_10kg.webp",
    "gongsimchae": "gongsimchae.webp",
    "chard_box": "chard_box.webp",
    "red_chard": "red_chard.webp",
    "peeled_ginger": "peeled_ginger.webp",
    "soil_ginger": "soil_ginger.webp",
    "kkaetbara": "kkaetbara.webp",
    "kkaetsun": "kkaetsun.webp",
    "flower_jjong": "flower_jjong.webp",
    "green_jjong": "green_jjong.webp",
    "flower_lettuce": "flower_lettuce.webp",
    "minari_bunch": "minari_bunch.webp",
    "minari_box": "minari_box.webp",
    "radicchio_box": "radicchio_box.webp",
    "radicchio_one": "radicchio_one.webp",
    "longgreen_sang": "longgreen_sang.webp",
    "longgreen_teuk": "longgreen_teuk.webp",
    "garlic_scape_bunch": "garlic_scape_bunch.webp",
    "garlic_scape_box": "garlic_scape_box.webp",
    "bangpung_new": "bangpung_new.webp",
    "napa_ugeoji": "napa_ugeoji.webp",
    "napa_net": "napa_net.webp",
    "napa_3net": "napa_3net.webp",
    "bomdong": "bomdong.webp",
    "bireum_new": "bireum_new.webp",
    "sebal_new": "sebal_new.webp",
    "celery_box": "celery_box.webp",
    "ssam_celery": "ssam_celery.webp",
    "cabbage_import": "cabbage_import.webp",
    "silpa": "silpa.webp",
    "ssamchu": "ssamchu.webp",
    "asaki_sang": "asaki_sang.webp",
    "asaki_teuk": "asaki_teuk.webp",
    "aook_new": "aook_new.webp",
    "eolgari": "eolgari.webp",
    "yeolmu": "yeolmu.webp",
    "albaegi_sang": "albaegi_sang.webp",
    "albaegi_teuk": "albaegi_teuk.webp",
    "oakleaf_new": "oakleaf_new.webp",
    "red_mustard": "red_mustard.webp",
    "green_mustard": "green_mustard.webp",
    "chwi_new": "chwi_new.webp",
    "chamnamul_new": "chamnamul_new.webp",
    "perilla_chamchami": "perilla_chamchami.webp",
    "chicory_box": "chicory_box.webp",
    "kale_new": "kale_new.webp",
    "tot_new": "tot_new.webp",
    "romaine_whole": "romaine_whole.webp",
    "gan_garlic": "gan_garlic.webp",
    "gan_ginger": "gan_ginger.webp",
    "manga_brown": "manga_brown.webp",
    "manga_white": "manga_white.webp",
    "egg": "egg.webp",
    "sweet_potato_stem": "sweet_potato_stem.webp",
    "curly_kongnamul": "curly_kongnamul.webp",
    "lettuce_kr": "lettuce_kr.webp",
    "lettuce_import": "lettuce_import.webp",
    "lettuce_one": "lettuce_one.webp",
    "gungchae": "gungchae.webp",
    "peeled_doraji": "peeled_doraji.webp",
    "danggwi": "danggwi.webp",
    "dotori_muk": "dotori_muk.webp",
    "cheongpo_muk": "cheongpo_muk.webp",
    "lemon": "lemon.webp",
    "rose_leaf": "rose_leaf.webp",
    "musun_s": "musun_s.webp",
    "musun_m": "musun_m.webp",
    "siraegi": "siraegi.webp",
    "miyeok_stem": "miyeok_stem.webp",
    "basil_user": "basil_user.webp",
    "baby_greens": "baby_greens.webp",
    "vitamin_green": "vitamin_green.webp",
    "sprouts": "sprouts.webp",
    "sukju": "sukju.webp",
    "soft_tofu": "soft_tofu.webp",
    "pack_tofu": "pack_tofu.webp",
    "salted_kelp": "salted_kelp.webp",
    "salted_lotus_root": "salted_lotus_root.webp",
    "pickling_cucumber": "pickling_cucumber.webp",
    "wild_rocket": "wild_rocket.webp",
    "burdock_strip": "burdock_strip.webp",
    "red_romaine": "red_romaine.webp",
    "red_chicory": "red_chicory.webp",
    "chicon": "chicon.webp",
    "taro_stem": "taro_stem.webp",
}

PHOTO_NAME_RULES = [
    ("깐양파", "user_peeled_onion"),
    ("양파/수입", "onion_import"),
    ("삶은고사리(10kg", "gosari_10kg"), ("삶은고사리", "gosari_1kg"),
    ("양상추소분", "lettuce_one"), ("양상추(수입", "lettuce_import"), ("양상추(국산", "lettuce_kr"),
    ("순두부", "soft_tofu"), ("팩두부", "pack_tofu"), ("곱슬이", "curly_kongnamul"),
    ("간마늘", "gan_garlic"), ("간생강", "gan_ginger"),
    ("만가닥(갈색", "manga_brown"), ("만가닥(흰색", "manga_white"),
    ("고구마줄기", "sweet_potato_stem"), ("궁채", "gungchae"), ("깐도라지", "peeled_doraji"), ("당귀", "danggwi"),
    ("도토리묵", "dotori_muk"), ("청포묵", "cheongpo_muk"), ("레몬", "lemon"), ("로즈", "rose_leaf"),
    ("무순(대", "musun_m"), ("무순(중", "musun_m"), ("무순(소", "musun_s"), ("무청시래기", "siraegi"), ("미역줄기", "miyeok_stem"),
    ("바질", "basil_user"), ("베이비", "baby_greens"), ("비타민", "vitamin_green"), ("새싹", "sprouts"), ("숙주", "sukju"),
    ("염장다시마", "salted_kelp"), ("염장연근", "salted_lotus_root"), ("오이지오이", "pickling_cucumber"),
    ("와일드루꼴라", "wild_rocket"), ("깐우엉채", "burdock_strip"), ("적로메인", "red_romaine"),
    ("적치커리", "red_chicory"), ("치콘", "chicon"), ("토란대", "taro_stem"),
    # 2차 사진(완성본)
    ("공심채", "gongsimchae"),
    ("적근대", "red_chard"),
    ("근대", "chard_box"),
    ("깐생강", "peeled_ginger"),
    ("흙생강", "soil_ginger"),
    ("깻바라", "kkaetbara"),
    ("깻순", "kkaetsun"),
    ("꽃쫑상추", "flower_jjong"),
    ("청쫑상추", "green_jjong"),
    ("꽃상추", "flower_lettuce"),
    ("단미나리", "minari_bunch"),
    ("박스미나리", "minari_box"),
    ("라디치오(박스", "radicchio_box"),
    ("라디치오소분", "radicchio_one"),
    ("롱그린(상", "longgreen_sang"),
    ("롱그린(특", "longgreen_teuk"),
    ("마늘쫑(1단", "garlic_scape_bunch"),
    ("마늘쫑(7kg", "garlic_scape_box"),
    ("방풍나물", "bangpung_new"),
    ("배추우거지", "napa_ugeoji"),
    ("배추(작업망", "napa_net"),
    ("배추/3개입/망", "napa_3net"),
    ("봄동", "bomdong"),
    ("비름나물", "bireum_new"),
    ("세발나물", "sebal_new"),
    ("셀러리/박스", "celery_box"),
    ("쌈샐러리", "ssam_celery"),
    ("수입양배추", "cabbage_import"),
    ("실파", "silpa"),
    ("쌈추", "ssamchu"),
    ("아삭이(상", "asaki_sang"),
    ("아삭이(특", "asaki_teuk"),
    ("아욱", "aook_new"),
    ("박스얼갈이", "eolgari"),
    ("박스얼무", "yeolmu"),
    ("알배기,상", "albaegi_sang"),
    ("알배기,특", "albaegi_teuk"),
    ("오크리프", "oakleaf_new"),
    ("적겨자", "red_mustard"),
    ("청겨자", "green_mustard"),
    ("취나물", "chwi_new"),
    ("참나물", "chamnamul_new"),
    ("참참이깻잎", "perilla_chamchami"),
    ("찹찹이깻잎", "perilla_chamchami"),
    ("치커리", "chicory_box"),
    ("케일", "kale_new"),
    ("톳나물", "tot_new"),
    ("통로메인", "romaine_whole"),
]

def resolve_produce_photo(item_name):
    # 품목 고유명만 연결합니다. 별도관리 품목과 비슷한 이름은 임의 매칭하지 않습니다.
    import re
    name = str(item_name or "").strip()
    # 관리자가 직접 지정한 사진이 있으면 가장 먼저 사용합니다.
    _override = PHOTO_OVERRIDES.get(name)
    if _override:
        return _override

    # 사장님이 직접 보내 주신 품목 사진 (품목명에 들어 있는 글자로 연결)
    _nm = re.sub(r"\s+", "", name)
    if _nm in ("대란", "왕란", "중란", "특란"):
        return PRODUCE_PHOTOS["egg"]
    for _needle, _key in PHOTO_NAME_RULES:
        if _needle in _nm:
            return PRODUCE_PHOTOS[_key]
    compact = re.sub(r"\s+", "", name)
    # 반홍 청양은 일반 청양과 사진 색상이 달라 홍고추 사진을 사용합니다.
    if "청양" in compact and "반홍" in compact:
        return PRODUCE_PHOTOS.get("red_chili", "")
    compact = re.sub(r"\([^)]*\)", "", compact)
    compact = re.sub(r"\[[^]]*\]", "", compact)
    compact = re.sub(r"\d+(?:\.\d+)?(?:kg|g|개입|개|봉지|봉|단)", "", compact, flags=re.I)
    compact = re.sub(r"/망$", "", compact)
    compact = re.sub(r"(?:/|-)?(공장용|식당용|국산|수입|A급|B급|특품|특상|특|상|중|하|박스|소분|잔단)$", "", compact)
    compact = compact.replace("/", "").replace(",", "").replace("+", "")
    compact = re.sub(r"^(국산|수입|박스|봉지|팩|인큐)", "", compact)
    aliases = {
        "토마토": "tomato", "완숙토마토": "tomato", "방울토마토": "tomato",
        "감자": "potato", "수미감자": "potato", "햇감자": "potato",
        "양파": "onion", "깐양파": "onion",
        "당근": "carrot", "세척당근": "carrot",
        "시금치": "spinach", "포항초": "spinach",
        "상추": "lettuce_green", "청상추": "lettuce_green", "적상추": "lettuce_red",
        "로메인": "lettuce", "로메인상추": "lettuce",
        "오이": "cucumber", "백다다기오이": "cucumber",
        "가지": "eggplant",
        "양송이": "button_mushroom", "양송이버섯": "button_mushroom",
        "느타리": "oyster_mushroom", "느타리버섯": "oyster_mushroom",
        "팽이버섯": "enoki_mushroom", "팽이": "enoki_mushroom",
        "새송이": "king_oyster_mushroom", "새송이버섯": "king_oyster_mushroom",
        "표고": "shiitake_mushroom", "표고버섯": "shiitake_mushroom",
        "배추": "napa_cabbage", "알배기배추": "napa_cabbage",
        "양배추": "cabbage", "무": "radish", "무우": "radish",
        "애호박": "zucchini", "주키니": "zucchini", "단호박": "kabocha",
        "파프리카": "paprika", "피망": "bell_pepper", "깻잎": "perilla",
        "셀러리": "celery", "샐러리": "celery", "부추": "chives",
        "쑥갓": "crown_daisy", "브로콜리": "broccoli",
        "마늘": "garlic", "깐마늘": "peeled_garlic", "생강": "ginger",
        "대파": "scallion", "쪽파": "spring_onion",
        "고구마": "sweet_potato", "목이버섯": "wood_ear",
        "비트": "beet", "아스파라거스": "asparagus",
        "연근": "lotus_root", "홍고추": "red_chili",
        "청고추": "green_chili", "풋고추": "green_chili",
        "꽈리고추": "shishito_pepper",
        "얼갈이": "young_greens", "얼갈이배추": "young_greens",
        "열무": "young_radish",
        "돌나물": "dotnamul", "돈나물": "dotnamul", "돗나물": "dotnamul",
        "방풍나물": "bangpung", "방풍": "bangpung",
        "미나리": "minari", "아욱": "aook",
        "청경채": "bokchoy", "비름나물": "bireum", "비름": "bireum",
        "취나물": "chwinamul", "취": "chwinamul",
        "세발나물": "sebalnamul",
        "톳": "tot", "톳나물": "tot",
        "근대": "swiss_chard", "적근대": "swiss_chard",
        "참나물": "chamnamul",
        "단미나리": "minari", "단 미나리": "minari", "박스미나리": "minari",
        "꽃상추": "lettuce", "쫑상추": "lettuce",
        "깻순": "perilla", "깻바라": "perilla",
        "노랑파프리카": "paprika", "홍파프리카": "paprika",
        "봉지파프리카": "paprika", "청피망": "bell_pepper", "홍피망": "bell_pepper",
        "롱그린": "long_green_chili", "아삭이": "long_green_chili",
        "청양": "green_chili", "청양반홍": "red_chili",
        "깐쪽파": "spring_onion", "흙쪽파": "spring_onion",
        "깐대파": "scallion", "실파": "spring_onion",
        "봄동": "napa_cabbage", "배추우거지": "napa_cabbage",
        "공심채": "water_spinach", "오크리프": "oakleaf",
        "적겨자": "mustard_greens", "청겨자": "mustard_greens",
        "케일": "kale",
        "고수": "coriander", "라디치오": "radicchio",
        # Supabase 전품목 카탈로그의 상품명·포장명 표기를 기존 실사 사진에 연결합니다.
        "흙당근": "carrot", "조림감자": "potato",
        "꽈리": "shishito_pepper", "마늘쫑": "garlic_scape",
        "파지마늘": "garlic", "깐생강": "ginger", "흙생강": "ginger",
        "꽃쫑상추": "lettuce", "청쫑상추": "lettuce",
        "참참이깻잎": "perilla", "찹찹이깻잎": "perilla", "깻순": "perilla",
        "알배기": "napa_cabbage", "얼무": "young_radish",
        "브로컬리": "broccoli", "깐양배추": "cabbage",
        "백오이": "cucumber", "청오이": "cucumber",
        "쥬키니": "zucchini", "쥬키니호박": "zucchini", "통로메인": "lettuce",
        "햇무": "radish", "박스얼갈이": "young_greens",
        "박스얼무": "young_radish", "총알새송이": "king_oyster_mushroom",
        "팩느타리": "oyster_mushroom", "쌈추": "napa_cabbage",
        # 같은 품목으로 확실한 표기만 기존 사진에 연결 (애매한 품목은 관리자 화면에서 직접 지정)
        "쌈샐러리": "celery", "황소팽이": "enoki_mushroom", "누드애호박": "zucchini",
        "튀김용밤고구마": "sweet_potato", "튀김용호박고구마": "sweet_potato",
        # 사용자 제공 번호표(01~44) 기준 품목 별칭
        "꽈리": "shishito_pepper", "꽈리고추": "shishito_pepper",
        "오이고추": "long_green_chili", "청양고추": "green_chili",
        "시금치": "spinach", "상추": "lettuce", "청상추": "lettuce",
        "깻잎": "perilla", "부추": "chives", "고수": "coriander",
        "얼갈이": "young_greens", "손질대파": "scallion",
        "흙쪽파": "spring_onion", "깐쪽파": "spring_onion",
        "청경채": "bokchoy", "마늘": "garlic", "생강": "ginger",
        "쑥갓": "crown_daisy", "치커리": "oakleaf",
        "느타리": "oyster_mushroom", "수입표고": "shiitake_mushroom",
        "새송이": "king_oyster_mushroom", "팽이": "enoki_mushroom",
        "양송이": "button_mushroom", "감자": "potato",
        "고구마": "sweet_potato", "애호박": "zucchini",
        "쥬키니": "zucchini", "단호박": "kabocha", "무": "radish",
        "수입브로콜리": "broccoli", "오이": "cucumber",
        "청오이": "cucumber", "수입당근": "carrot", "가지": "eggplant",
        "알배기": "napa_cabbage", "빨간파프리카": "paprika",
        "노랑파프리카": "paprika", "청피망": "bell_pepper",
        "홍피망": "bell_pepper", "통배추": "napa_cabbage",
        "샬롯": "onion", "양파": "onion", "양배추": "cabbage",
        "적채": "cabbage"
    }
    # 사용자 제공 45장 사진: 번호표의 각 사진을 별도 파일로 보존하고 정확한 품목에 우선 연결
    PRODUCE_PHOTOS.update({
        "user_quari": "01_꽈리.webp",
        "user_cheongyang": "02_청양.webp",
        "user_oi_pepper": "03_오이고추.webp",
        "user_red_chili": "04_홍고추.webp",
        "user_spinach": "05_시금치.webp",
        "user_red_leaf": "06_상추.webp",
        "user_green_leaf": "06_청상추.webp",
        "user_perilla": "07_깻잎.webp",
        "user_chives": "08_부추.webp",
        "user_coriander": "09_고수.webp",
            "user_trimmed_scallion": "11_손질대파.webp",
        "user_soil_scallion": "12_흙쪽파.webp",
        "user_peeled_scallion": "13_깐쪽파.webp",
        "user_bokchoy": "14_청경채.webp",
        "user_garlic": "15_마늘.webp",
        "user_ginger": "16_생강.webp",
        "user_crown_daisy": "17_쑥갓.webp",
            "user_oyster": "19_느타리.webp",
        "user_shiitake": "20_수입표고.webp",
        "user_king_oyster": "21_새송이.webp",
        "user_enoki": "22_팽이.webp",
        "user_button_mushroom": "23_양송이.webp",
        "user_potato": "24_감자.webp",
        "user_sweet_potato": "25_고구마.webp",
        "user_aeho": "26_애호박.webp",
        "user_zucchini": "27_쥬키니.webp",
        "user_kabocha": "28_단호박.webp",
        "user_radish": "29_무.webp",
        "user_broccoli": "30_수입브로콜리.webp",
        "user_cucumber": "31_오이.webp",
        "user_dark_cucumber": "32_청오이.webp",
        "user_carrot": "33_수입당근.webp",
        "user_eggplant": "34_가지.webp",
        "user_napa": "35_알배기.webp",
        "user_red_paprika": "36_빨강파프리카.webp",
        "user_yellow_paprika": "37_노랑파프리카.webp",
        "user_green_bell": "38_청피망.webp",
        "user_red_bell": "39_홍피망.webp",
        "user_whole_napa": "40_통배추.webp",
        "user_shallot": "41_샬롯.webp",
        "user_onion": "42_양파.webp",
        "user_peeled_onion": "45_깐양파.webp",
        "user_cabbage": "43_양배추.webp",
        "user_red_cabbage": "44_적채.webp",
    })
    # 사진 번호표에 명시된 품목은 기존 일반 사진보다 사용자 사진을 우선합니다.
    aliases.update({
        "꽈리": "user_quari", "꽈리고추": "user_quari",
        "청양": "user_cheongyang", "청양고추": "user_cheongyang",
        "오이고추": "user_oi_pepper",
        "홍고추": "user_red_chili",
        "시금치": "user_spinach",
        "상추": "user_red_leaf",
        "청상추": "user_green_leaf",
        "깻잎": "user_perilla",
        "부추": "user_chives",
        "고수": "user_coriander",
        "얼갈이": "user_young_greens", "얼갈이배추": "user_young_greens",
        "손질대파": "user_trimmed_scallion", "대파": "user_trimmed_scallion",
        "흙쪽파": "user_soil_scallion", "깐쪽파": "user_peeled_scallion",
        "청경채": "user_bokchoy",
        "마늘": "user_garlic", "생강": "user_ginger",
        "쑥갓": "user_crown_daisy",
        "치커리": "user_chicory",
        "느타리": "user_oyster", "느타리버섯": "user_oyster",
        "수입표고": "user_shiitake", "표고": "user_shiitake", "표고버섯": "user_shiitake",
        "새송이": "user_king_oyster", "새송이버섯": "user_king_oyster",
        "팽이": "user_enoki", "팽이버섯": "user_enoki",
        "양송이": "user_button_mushroom", "양송이버섯": "user_button_mushroom",
        "감자": "user_potato", "고구마": "user_sweet_potato",
        "애호박": "user_aeho", "쥬키니": "user_zucchini", "쥬키니호박": "user_zucchini",
        "단호박": "user_kabocha", "무": "user_radish", "무우": "user_radish",
        "수입브로콜리": "user_broccoli", "브로콜리": "user_broccoli", "브로컬리": "user_broccoli",
        "오이": "user_cucumber", "백다다기오이": "user_cucumber",
        "청오이": "user_dark_cucumber",
        "수입당근": "user_carrot", "당근": "user_carrot",
        "가지": "user_eggplant",
        "알배기": "user_napa", "알배기배추": "user_napa",
        "빨간파프리카": "user_red_paprika", "빨강파프리카": "user_red_paprika",
        "노랑파프리카": "user_yellow_paprika",
        "청피망": "user_green_bell", "홍피망": "user_red_bell",
        "통배추": "user_whole_napa",
        "샬롯": "user_shallot", "양파": "user_onion",
        "양배추": "user_cabbage", "적채": "user_red_cabbage",
    })
    key = aliases.get(compact)
    return PRODUCE_PHOTOS.get(key, "") if key else ""

def produce_photo_data_uri(photo_file):
    # Streamlit의 HTML sanitizer는 data: 이미지 URI를 차단할 수 있으므로
    # 저장소에 포함된 정적 WebP 파일을 HTTPS 원본 주소로 제공합니다.
    if not photo_file:
        return ""
    if str(photo_file).startswith(("https://", "http://")):
        return photo_file
    return (
        "https://raw.githubusercontent.com/"
        "qkdlrkf4321-stack/agriculture-price-app/main/"
        f"assets/produce/{photo_file}"
    )


# ============================================================
# 관리자 전용 페이지: 견적 요청 · 단골 식당 · 1:1 상담 · 품목 관리 · 데이터 상태
# ============================================================
if ADMIN_MODE and st.session_state.site_page == "admin":
    _apply_tj_design()
    _render_site_nav()
    st.markdown("## 관리자")
    st.caption("로그인한 관리자에게만 보이는 화면입니다.")
    _tab_quote, _tab_regular, _tab_chat, _tab_catalog, _tab_photo, _tab_visits, _tab_data = st.tabs(
        ["견적 요청", "단골 식당", "1:1 상담", "품목 관리", "사진 정리", "방문자", "데이터 상태"]
    )
    with _tab_quote:
        with st.expander("📨 비회원 견적 요청 내역", expanded=False):
            try:
                _alimtalk_tracking_ready = True
                try:
                    _admin_quote_rows = supabase_request(
                        "GET",
                        "quote_requests",
                        params={
                            "select": "id,quote_code,company_name,contact_name,phone,delivery_date,delivery_address,request_note,items,status,created_at,marketing_kakao_consent,marketing_sms_consent,privacy_notice_version,quote_total,quote_message,quote_prepared_at,alimtalk_send_status,alimtalk_message_id,alimtalk_send_requested_at,alimtalk_last_error,alimtalk_template_id",
                            "order": "created_at.desc",
                            "limit": "100",
                        },
                    )
                except Exception:
                    # Keep the existing quote inbox usable until the AlimTalk SQL migration is run.
                    _alimtalk_tracking_ready = False
                    _admin_quote_rows = supabase_request(
                        "GET",
                        "quote_requests",
                        params={
                            "select": "id,quote_code,company_name,contact_name,phone,delivery_date,delivery_address,request_note,items,status,created_at,marketing_kakao_consent,marketing_sms_consent,quote_total,quote_message,quote_prepared_at",
                            "order": "created_at.desc",
                            "limit": "100",
                        },
                    )
                    st.warning("알림톡 발송 이력 DB 설정이 아직 적용되지 않았습니다. Supabase에서 quote_alimtalk.sql을 먼저 실행해 주세요.")
                if not _admin_quote_rows:
                    st.info("아직 접수된 견적 요청이 없습니다.")
                else:
                    _status_labels = {
                        "new": "신규 접수",
                        "reviewing": "확인 중",
                        "quoted": "견적 회신",
                        "completed": "완료 · 보관",
                        "cancelled": "취소 · 보관",
                    }
                    _closed_quote_statuses = {"completed", "cancelled"}
                    _closed_quote_count = sum(
                        1 for row in _admin_quote_rows
                        if str(row.get("status", "new")) in _closed_quote_statuses
                    )
                    _active_quote_count = len(_admin_quote_rows) - _closed_quote_count
                    st.caption(
                        f"진행 중 {_active_quote_count}건 · 완료/취소 {_closed_quote_count}건 "
                        "— 완료 처리한 견적은 기본 목록에서 숨겨집니다."
                    )
                    _show_closed_quotes = st.checkbox(
                        "완료·취소된 견적도 함께 보기",
                        value=False,
                        key="admin_show_closed_quotes",
                    )
                    for _quote in _admin_quote_rows:
                        if (
                            str(_quote.get("status", "new")) in _closed_quote_statuses
                            and not _show_closed_quotes
                        ):
                            continue
                        _quote_code_admin = str(_quote.get("quote_code", ""))
                        _created_admin = str(_quote.get("created_at", ""))[:16].replace("T", " ")
                        with st.container(border=True):
                            st.markdown(f"**{_quote.get('company_name', '')} · {_quote_code_admin}**")
                            st.caption(
                                f"{_created_admin} · {_quote.get('phone', '')}"
                                + (f" · 담당자 {_quote.get('contact_name')}" if _quote.get("contact_name") else "")
                            )
                            if _quote.get("delivery_date"):
                                st.caption(f"희망 납품일: {_quote.get('delivery_date')}")
                            if _quote.get("delivery_address"):
                                st.caption(f"배송지: {_quote.get('delivery_address')}")
                            for _quote_item in (_quote.get("items") or []):
                                _q_line = (
                                    f"- {_quote_item.get('item', '')} "
                                    f"{_quote_item.get('grade', '')} "
                                    f"{_quote_item.get('unit', '')} × "
                                    f"{_quote_item.get('quantity', 1)}"
                                )
                                st.write(_q_line)
                            if _quote.get("request_note"):
                                st.caption(f"요청사항: {_quote.get('request_note')}")
                            st.caption(
                                "광고 수신 동의 · 카카오톡: "
                                + ("동의" if _quote.get("marketing_kakao_consent") else "미동의")
                                + " / 문자: "
                                + ("동의" if _quote.get("marketing_sms_consent") else "미동의")
                            )

                            with st.expander("🧾 견적 단가 입력 및 카카오톡 문구 만들기", expanded=bool(_quote.get("quote_message"))):
                                _quote_items_for_price = _quote.get("items") or []
                                if not _quote_items_for_price:
                                    st.info("견적 품목이 없습니다.")
                                else:
                                    st.caption("각 품목의 실제 판매단가를 입력하세요. 품목별 금액과 총액은 자동 계산됩니다.")
                                    _price_inputs = []
                                    with st.form(f"admin_quote_price_form_{_quote.get('id')}"):
                                        for _price_idx, _price_item in enumerate(_quote_items_for_price):
                                            _price_item_name = str(_price_item.get("item", "품목"))
                                            _price_spec = " · ".join(
                                                str(_part).strip()
                                                for _part in [_price_item.get("grade", ""), _price_item.get("unit", "")]
                                                if str(_part or "").strip()
                                            )
                                            _price_qty = max(1, int(_price_item.get("quantity", 1) or 1))
                                            _price_cols = st.columns([2.6, 1.4])
                                            with _price_cols[0]:
                                                st.markdown(f"**{_price_item_name}**")
                                                st.caption(f"{_price_spec or '규격 협의'} · 수량 {_price_qty:,}")
                                            with _price_cols[1]:
                                                _entered_price = st.number_input(
                                                    "판매단가 (원)",
                                                    min_value=0,
                                                    max_value=100000000,
                                                    value=max(0, int(_price_item.get("quote_price", 0) or 0)),
                                                    step=100,
                                                    key=f"admin_quote_unit_price_{_quote.get('id')}_{_price_idx}",
                                                )
                                            _price_inputs.append({
                                                **_price_item,
                                                "quote_price": int(_entered_price),
                                                "quote_line_total": int(_entered_price) * _price_qty,
                                            })
                                        _prepare_quote_message = st.form_submit_button(
                                            "견적 저장 및 카카오톡 문구 만들기",
                                            type="primary",
                                            use_container_width=True,
                                        )

                                    if _prepare_quote_message:
                                        _zero_price_items = [
                                            str(row.get("item", "품목"))
                                            for row in _price_inputs
                                            if int(row.get("quote_price", 0) or 0) <= 0
                                        ]
                                        if _zero_price_items:
                                            st.error("판매단가를 입력해 주세요: " + ", ".join(_zero_price_items))
                                        else:
                                            _quote_total_amount = sum(
                                                int(row.get("quote_line_total", 0) or 0)
                                                for row in _price_inputs
                                            )
                                            _quote_message_text = build_quote_kakao_message(
                                                _quote, _price_inputs, _quote_total_amount
                                            )
                                            _prepared_at = dt.datetime.now(
                                                dt.timezone(dt.timedelta(hours=9))
                                            ).isoformat()
                                            try:
                                                supabase_request(
                                                    "PATCH",
                                                    "quote_requests",
                                                    params={"id": f"eq.{_quote.get('id')}"},
                                                    payload={
                                                        "items": _price_inputs,
                                                        "quote_total": _quote_total_amount,
                                                        "quote_message": _quote_message_text,
                                                        "quote_prepared_at": _prepared_at,
                                                        "updated_at": _prepared_at,
                                                    },
                                                    prefer="return=minimal",
                                                )
                                                st.success("견적 단가와 메시지를 저장했습니다.")
                                                st.rerun()
                                            except Exception as _quote_save_error:
                                                st.error("견적 저장에 실패했습니다. Supabase 견적 확장 SQL을 먼저 적용했는지 확인해 주세요.")
                                                if ADMIN_MODE:
                                                    st.caption(str(_quote_save_error)[:250])

                                _saved_quote_message = str(_quote.get("quote_message") or "").strip()
                                if _saved_quote_message:
                                    st.divider()
                                    st.markdown(
                                        f"**저장된 견적 합계: {int(_quote.get('quote_total') or 0):,}원**"
                                    )
                                    st.caption("아래 문구를 복사해 고객에게 보내세요. 코드 상자 오른쪽 위 복사 아이콘을 누르면 됩니다.")
                                    st.code(_saved_quote_message, language=None)

                                    _nhn_config = get_nhn_alimtalk_config()
                                    _nhn_missing = missing_nhn_alimtalk_settings(_nhn_config)
                                    _alimtalk_status = str(_quote.get("alimtalk_send_status") or "")
                                    _alimtalk_status_labels = {
                                        "sending": "발송 처리 중",
                                        "accepted": "NHN 발송 요청 접수",
                                        "failed": "발송 실패 · 설정 확인 후 재시도 가능",
                                        "unknown": "전송 결과 불확실 · 중복 방지를 위해 재발송 차단",
                                    }
                                    if _alimtalk_status:
                                        st.caption(
                                            "알림톡 상태: "
                                            + _alimtalk_status_labels.get(_alimtalk_status, _alimtalk_status)
                                        )
                                    _quote_notice_is_current = (
                                        _quote.get("privacy_notice_version") == QUOTE_PRIVACY_NOTICE_VERSION
                                    )
                                    if not _quote_notice_is_current:
                                        st.warning(
                                            "이 고객의 견적은 NHN Cloud 위탁 안내가 포함되기 전에 접수되었습니다. "
                                            "새 개인정보 안내를 고지한 뒤 고객이 새 견적을 요청해야 알림톡 회신을 진행할 수 있습니다."
                                        )
                                    if _quote.get("alimtalk_message_id"):
                                        st.caption(f"NHN 메시지 ID: {_quote.get('alimtalk_message_id')}")
                                    if _quote.get("alimtalk_send_requested_at"):
                                        st.caption(f"최근 요청 시각: {str(_quote.get('alimtalk_send_requested_at'))[:19]}")
                                    if _quote.get("alimtalk_last_error"):
                                        st.warning(str(_quote.get("alimtalk_last_error"))[:400])

                                    if not _alimtalk_tracking_ready:
                                        st.info("Supabase 견적 알림톡 SQL을 먼저 실행하면 발송 기능이 활성화됩니다.")
                                    elif not _quote_notice_is_current:
                                        st.info("최신 개인정보 처리 안내에 대한 고객의 새 견적 요청이 확인되기 전에는 발송할 수 없습니다.")
                                    elif _nhn_missing:
                                        st.info(
                                            "NHN Cloud 연동 설정이 아직 완료되지 않았습니다. "
                                            "Streamlit Cloud Secrets에 다음 항목을 등록해 주세요: "
                                            + ", ".join(_nhn_missing)
                                        )
                                    elif _alimtalk_status in ("accepted", "sending", "unknown"):
                                        if _alimtalk_status == "accepted":
                                            st.success(
                                                "NHN Cloud가 발송 요청을 접수했습니다. 실제 고객 단말 전달 완료와는 다르며, "
                                                "NHN 발송 내역에서 최종 결과를 확인해야 합니다."
                                            )
                                        elif _alimtalk_status == "unknown":
                                            st.error(
                                                "요청 결과가 불확실합니다. NHN Cloud 발송 내역에서 실제 접수 여부를 확인하기 전에는 "
                                                "다시 보내지 마세요."
                                            )
                                        else:
                                            st.info("발송 요청을 처리 중입니다. 중복 발송 방지를 위해 추가 발송을 잠시 막았습니다.")
                                        if _alimtalk_status in ("sending", "unknown"):
                                            _verify_not_sent = st.checkbox(
                                                "NHN Cloud 발송 내역에서 실제 미발송을 확인했습니다.",
                                                key=f"verify_not_sent_{_quote.get('id')}",
                                            )
                                            if st.button(
                                                "미발송 확인 · 재발송 허용",
                                                key=f"unlock_alimtalk_{_quote.get('id')}",
                                                disabled=not _verify_not_sent,
                                                use_container_width=True,
                                            ):
                                                _unlock_time = dt.datetime.now(
                                                    dt.timezone(dt.timedelta(hours=9))
                                                ).isoformat(timespec="seconds")
                                                try:
                                                    supabase_request(
                                                        "PATCH",
                                                        "quote_message_logs",
                                                        params={
                                                            "quote_request_id": f"eq.{_quote.get('id')}",
                                                            "status": "in.(sending,unknown)",
                                                        },
                                                        payload={
                                                            "status": "unknown",
                                                            "error_detail": "관리자가 NHN 발송 내역에서 미발송을 확인했습니다. 재발송 허용.",
                                                            "completed_at": _unlock_time,
                                                        },
                                                        prefer="return=minimal",
                                                    )
                                                    supabase_request(
                                                        "PATCH",
                                                        "quote_requests",
                                                        params={"id": f"eq.{_quote.get('id')}"},
                                                        payload={
                                                            "alimtalk_send_status": "failed",
                                                            "alimtalk_last_error": "관리자가 NHN 발송 내역에서 미발송을 확인하여 재발송을 허용했습니다.",
                                                            "updated_at": _unlock_time,
                                                        },
                                                        prefer="return=minimal",
                                                    )
                                                    st.success("재발송이 허용되었습니다. 견적 내용과 수신번호를 다시 확인하세요.")
                                                    st.rerun()
                                                except Exception as _unlock_error:
                                                    st.error("재발송 허용 상태를 저장하지 못했습니다: " + str(_unlock_error)[:300])
                                    else:
                                        st.caption(
                                            "이 메시지는 고객이 직접 요청한 견적 회신 1건에만 사용합니다. "
                                            "광고 문구나 다른 상품 홍보는 포함하지 마세요."
                                        )
                                        _confirm_alimtalk = st.checkbox(
                                            "고객이 요청한 견적 회신이며, 승인된 정보성 템플릿으로 1회 발송하는 것을 확인합니다.",
                                            key=f"confirm_alimtalk_{_quote.get('id')}",
                                        )
                                        if st.button(
                                            "💬 카카오 알림톡 발송",
                                            key=f"send_alimtalk_{_quote.get('id')}",
                                            type="primary",
                                            use_container_width=True,
                                            disabled=not _confirm_alimtalk,
                                        ):
                                            try:
                                                _send_result = send_quote_alimtalk_to_customer(_quote.get("id"))
                                                if _send_result.get("status") == "accepted":
                                                    st.success(
                                                        "NHN Cloud가 알림톡 발송 요청을 접수했습니다. "
                                                        f"메시지 ID: {_send_result.get('message_id')}"
                                                    )
                                                elif _send_result.get("status") == "unknown":
                                                    st.warning(_send_result.get("message", "전송 결과를 확인해 주세요."))
                                                else:
                                                    st.error(_send_result.get("message", "알림톡 발송에 실패했습니다."))
                                                st.rerun()
                                            except Exception as _alimtalk_error:
                                                st.error(f"알림톡 발송을 진행하지 못했습니다: {str(_alimtalk_error)[:400]}")

                                    st.caption(
                                        "고객이 먼저 채널 1:1 채팅을 시작한 경우 관리자센터에서도 답장할 수 있습니다."
                                    )
                                    st.link_button(
                                        "💬 카카오톡 채널 관리자센터 열기",
                                        QUOTE_KAKAO_CHANNEL_CHAT_URL,
                                        use_container_width=True,
                                    )
                                    if _alimtalk_tracking_ready:
                                        _log_button_key = f"load_alimtalk_logs_{_quote.get('id')}"
                                        if st.button("알림톡 발송 이력 보기", key=_log_button_key, use_container_width=True):
                                            try:
                                                st.session_state[f"alimtalk_logs_{_quote.get('id')}"] = supabase_request(
                                                    "GET",
                                                    "quote_message_logs",
                                                    params={
                                                        "select": "status,provider_message_id,response_code,response_message,error_detail,requested_at,completed_at",
                                                        "quote_request_id": f"eq.{_quote.get('id')}",
                                                        "order": "requested_at.desc",
                                                        "limit": "10",
                                                    },
                                                )
                                            except Exception as _log_error:
                                                st.error("발송 이력을 불러오지 못했습니다: " + str(_log_error)[:250])
                                        _quote_logs = st.session_state.get(f"alimtalk_logs_{_quote.get('id')}", [])
                                        if _quote_logs:
                                            with st.expander("📋 알림톡 발송 이력", expanded=True):
                                                for _log in _quote_logs:
                                                    st.caption(
                                                        f"{_log.get('requested_at', '')} · {_log.get('status', '')}"
                                                        + (f" · 메시지 ID {_log.get('provider_message_id')}" if _log.get('provider_message_id') else "")
                                                    )
                                                    if _log.get("response_message"):
                                                        st.write(_log.get("response_message"))
                                                    if _log.get("error_detail"):
                                                        st.warning(_log.get("error_detail"))
                                                    st.divider()
                            _current_status = _quote.get("status", "new")
                            _status_values = list(_status_labels.keys())
                            _status_index = _status_values.index(_current_status) if _current_status in _status_values else 0
                            _status_cols = st.columns([2.5, 1, 1])
                            with _status_cols[0]:
                                _next_status = st.selectbox(
                                    "처리 상태",
                                    _status_values,
                                    index=_status_index,
                                    format_func=lambda value: _status_labels.get(value, value),
                                    key=f"admin_quote_status_{_quote.get('id')}",
                                )
                            with _status_cols[1]:
                                st.markdown("<div style='height:27px'></div>", unsafe_allow_html=True)
                                if st.button("상태 저장", key=f"admin_quote_save_{_quote.get('id')}", use_container_width=True):
                                    supabase_request(
                                        "PATCH",
                                        "quote_requests",
                                        params={"id": f"eq.{_quote.get('id')}"},
                                        payload={
                                            "status": _next_status,
                                            "updated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(),
                                        },
                                        prefer="return=minimal",
                                    )
                                    st.success("견적 처리 상태를 저장했습니다.")
                                    st.rerun()
                            with _status_cols[2]:
                                st.markdown("<div style='height:27px'></div>", unsafe_allow_html=True)
                                _is_closed_quote = _current_status in _closed_quote_statuses
                                _archive_button_label = "진행 목록 복원" if _is_closed_quote else "완료 처리 · 숨기기"
                                _archive_target_status = "reviewing" if _is_closed_quote else "completed"
                                if st.button(
                                    _archive_button_label,
                                    key=f"admin_quote_archive_{_quote.get('id')}",
                                    use_container_width=True,
                                    help=(
                                        "견적과 발송 기록은 보존하고 기본 목록에서 숨깁니다."
                                        if not _is_closed_quote
                                        else "이 견적을 진행 중 목록으로 다시 표시합니다."
                                    ),
                                ):
                                    _archive_time = dt.datetime.now(
                                        dt.timezone(dt.timedelta(hours=9))
                                    ).isoformat()
                                    supabase_request(
                                        "PATCH",
                                        "quote_requests",
                                        params={"id": f"eq.{_quote.get('id')}"},
                                        payload={
                                            "status": _archive_target_status,
                                            "updated_at": _archive_time,
                                        },
                                        prefer="return=minimal",
                                    )
                                    st.success(
                                        "견적을 완료 처리하고 목록에서 숨겼습니다."
                                        if not _is_closed_quote
                                        else "견적을 진행 목록으로 복원했습니다."
                                    )
                                    st.rerun()
            except Exception:
                st.warning("견적 내역을 불러오지 못했습니다. Supabase에 quote_requests 테이블을 먼저 추가해 주세요.")
    with _tab_regular:
        with st.expander("🏪 단골 식당 관리", expanded=False):
            try:
                _regulars = supabase_request(
                    "GET", "regular_customers",
                    params={"select": "id,company_name,contact_name,phone,delivery_address,active,locked_until,last_login_at",
                            "order": "created_at.desc", "limit": "300"},
                ) or []
                _regular_ready = True
            except Exception:
                _regulars, _regular_ready = [], False
                st.warning("단골 식당 테이블이 아직 없습니다. supabase/regular_customers.sql을 Supabase SQL Editor에서 한 번 실행해 주세요.")
            if _regular_ready:
                st.markdown("##### 새 단골 등록")
                with st.form("admin_regular_add_form", clear_on_submit=True):
                    _rc_company = st.text_input("상호명 *", max_chars=100)
                    _rc_contact = st.text_input("담당자명", max_chars=50)
                    _rc_phone = st.text_input("전화번호 * (로그인 아이디)", placeholder="010-0000-0000")
                    _rc_addr = st.text_input("기본 배송지 (선택)", max_chars=300)
                    _rc_pin = st.text_input("비밀번호 * (숫자 4~8자리, 식당에 알려 주세요)", max_chars=8)
                    _rc_go = st.form_submit_button("등록", type="primary", use_container_width=True)
                if _rc_go:
                    _rc_phone_fmt = format_kr_phone(_rc_phone)
                    if not _rc_company.strip():
                        st.error("상호명을 입력해 주세요.")
                    elif not _rc_phone_fmt:
                        st.error("휴대전화 번호를 확인해 주세요.")
                    elif not re.fullmatch(r"\d{4,8}", _rc_pin.strip()):
                        st.error("비밀번호는 숫자 4~8자리로 입력해 주세요.")
                    else:
                        try:
                            supabase_request(
                                "POST", "regular_customers",
                                payload={
                                    "company_name": _rc_company.strip(),
                                    "contact_name": _rc_contact.strip(),
                                    "phone": _rc_phone_fmt,
                                    "delivery_address": _rc_addr.strip(),
                                    **make_pin_record(_rc_pin.strip()),
                                },
                            )
                            st.success(f"{_rc_company.strip()} 등록 완료")
                            st.rerun()
                        except Exception as _rc_err:
                            if "23505" in str(_rc_err) or "duplicate" in str(_rc_err).lower():
                                st.error("이미 등록된 전화번호입니다.")
                            else:
                                st.error("등록에 실패했습니다. 잠시 후 다시 시도해 주세요.")
                st.markdown("##### 등록된 단골")
                if not _regulars:
                    st.caption("아직 등록된 단골 식당이 없습니다.")
                for _rc in _regulars:
                    _rc_id = str(_rc["id"])
                    _c1, _c2, _c3, _c4 = st.columns([3, 1.3, 1.3, 1.3])
                    with _c1:
                        st.markdown(f"**{_rc.get('company_name', '')}** {'' if _rc.get('active', True) else '(사용 중지)'}")
                        st.caption(f"{_rc.get('contact_name', '')} · {_rc.get('phone', '')}")
                    with _c2:
                        _new_pin = st.text_input("새 비밀번호", max_chars=8, key=f"rc_pin_{_rc_id}", label_visibility="collapsed", placeholder="새 비밀번호")
                    with _c3:
                        if st.button("비밀번호 변경", key=f"rc_pinbtn_{_rc_id}", use_container_width=True):
                            if re.fullmatch(r"\d{4,8}", _new_pin.strip()):
                                supabase_request(
                                    "PATCH", "regular_customers", params={"id": f"eq.{_rc_id}"},
                                    payload={**make_pin_record(_new_pin.strip()), "failed_attempts": 0, "locked_until": None},
                                )
                                st.success("비밀번호를 변경했습니다.")
                            else:
                                st.error("숫자 4~8자리로 입력해 주세요.")
                    with _c4:
                        _active = bool(_rc.get("active", True))
                        if st.button("중지" if _active else "다시 사용", key=f"rc_toggle_{_rc_id}", use_container_width=True):
                            supabase_request(
                                "PATCH", "regular_customers", params={"id": f"eq.{_rc_id}"},
                                payload={"active": not _active},
                            )
                            st.rerun()
    with _tab_chat:
        with st.expander("💬 회원 고객 1:1 상담", expanded=False):
            try:
                _customer_conversations = supabase_request(
                    "GET", "customer_conversations",
                    params={"select": "*", "order": "last_message_at.desc", "limit": "100"},
                )
                _customer_profiles = supabase_request(
                    "GET", "customer_profiles",
                    params={"select": "id,company_name,contact_name,phone,notification_kakao_enabled", "limit": "500"},
                )
                _customer_messages_recent = supabase_request(
                    "GET", "customer_messages",
                    params={"select": "conversation_id,sender_type,body,created_at,read_at",
                            "order": "created_at.desc", "limit": "500"},
                )
                _profile_by_user = {str(x.get("id")): x for x in (_customer_profiles or [])}
                _latest_message_by_conversation = {}
                _unread_by_conversation = {}
                for _msg in (_customer_messages_recent or []):
                    _cid = str(_msg.get("conversation_id"))
                    _latest_message_by_conversation.setdefault(_cid, _msg)
                    if _msg.get("sender_type") == "customer" and not _msg.get("read_at"):
                        _unread_by_conversation[_cid] = _unread_by_conversation.get(_cid, 0) + 1
                if not _customer_conversations:
                    st.info("아직 회원 고객의 1:1 문의가 없습니다.")
                else:
                    _conversation_ids = [str(x.get("id")) for x in _customer_conversations]
                    def _conversation_label(_cid):
                        _conv = next((x for x in _customer_conversations if str(x.get("id")) == _cid), {})
                        _profile = _profile_by_user.get(str(_conv.get("customer_id")), {})
                        _latest = _latest_message_by_conversation.get(_cid, {})
                        _company = _profile.get("company_name") or "업체명 미등록"
                        _contact = _profile.get("contact_name") or "담당자 미등록"
                        _unread = _unread_by_conversation.get(_cid, 0)
                        _preview = str(_latest.get("body") or "대화 시작 전").replace("\\n", " ")[:36]
                        return f"{'🔴 ' if _unread else ''}{_company} · {_contact} · {_preview}"
                    _selected_customer_conversation = st.selectbox(
                        "고객 대화 선택",
                        _conversation_ids,
                        format_func=_conversation_label,
                        key="admin_customer_conversation_select",
                    )
                    _selected_conv = next(x for x in _customer_conversations
                                          if str(x.get("id")) == _selected_customer_conversation)
                    _selected_profile = _profile_by_user.get(str(_selected_conv.get("customer_id")), {})
                    st.caption(
                        f"연락처: {_selected_profile.get('phone') or '미등록'} · "
                        f"카카오 알림 동의: {'동의' if _selected_profile.get('notification_kakao_enabled') else '미동의'}"
                    )
                    _thread_messages = supabase_request(
                        "GET", "customer_messages",
                        params={"select": "*", "conversation_id": f"eq.{_selected_customer_conversation}",
                                "order": "created_at.asc", "limit": "300"},
                    )
                    for _thread_msg in (_thread_messages or []):
                        _who = "고객" if _thread_msg.get("sender_type") == "customer" else "햇살팜"
                        _stamp = str(_thread_msg.get("created_at") or "")[:16].replace("T", " ")
                        with st.chat_message("user" if _who == "고객" else "assistant"):
                            st.caption(f"{_who} · {_stamp}")
                            st.write(_thread_msg.get("body") or "")
                    _unread_customer_ids = [
                        str(x.get("id")) for x in (_thread_messages or [])
                        if x.get("sender_type") == "customer" and not x.get("read_at")
                    ]
                    if _unread_customer_ids:
                        supabase_request(
                            "PATCH", "customer_messages",
                            params={"id": "in.(" + ",".join(_unread_customer_ids) + ")"},
                            payload={"read_at": dt.datetime.now(dt.timezone.utc).isoformat()},
                            prefer="return=minimal",
                        )
                    with st.form("admin_customer_reply_form", clear_on_submit=True):
                        _admin_customer_reply = st.text_area(
                            "답변 작성", max_chars=5000,
                            placeholder="고객에게 전달할 답변을 입력하세요.",
                            key="admin_customer_reply_text",
                        )
                        _send_customer_reply = st.form_submit_button("답변 보내기", type="primary", use_container_width=True)
                    if _send_customer_reply:
                        if not _admin_customer_reply.strip():
                            st.warning("답변 내용을 입력해 주세요.")
                        else:
                            _reply_time = dt.datetime.now(dt.timezone.utc).isoformat()
                            _saved_reply = supabase_request(
                                "POST", "customer_messages",
                                payload={"conversation_id": _selected_customer_conversation,
                                         "sender_type": "admin", "body": _admin_customer_reply.strip()},
                                prefer="return=representation",
                            )
                            _saved_message_id = str((_saved_reply or [{}])[0].get("id") or "")
                            supabase_request(
                                "PATCH", "customer_conversations",
                                params={"id": f"eq.{_selected_customer_conversation}"},
                                payload={"status": "waiting_customer", "last_message_at": _reply_time,
                                         "updated_at": _reply_time},
                                prefer="return=minimal",
                            )
                            st.success("답변을 저장했습니다. 고객 홈페이지 대화방에 표시됩니다.")
                            if _selected_profile.get("notification_kakao_enabled") and _selected_profile.get("phone") and _saved_message_id:
                                try:
                                    _alert_result = send_customer_message_alimtalk(
                                        _selected_profile, _saved_message_id, _admin_customer_reply.strip()
                                    )
                                    if _alert_result.get("status") == "accepted":
                                        supabase_request(
                                            "PATCH", "customer_messages",
                                            params={"id": f"eq.{_saved_message_id}"},
                                            payload={"notification_status": "accepted",
                                                     "notification_message_id": _alert_result.get("message_id"),
                                                     "notification_sent_at": dt.datetime.now(dt.timezone.utc).isoformat()},
                                            prefer="return=minimal",
                                        )
                                        st.success("카카오톡 답변 알림톡 발송 요청이 접수됐습니다.")
                                    elif _alert_result.get("status") == "not_configured":
                                        st.info("알림톡은 고객 답변 전용 승인 템플릿 ID 설정 후 연결됩니다.")
                                    else:
                                        raise RuntimeError(_alert_result.get("message", "알림톡 설정을 확인해 주세요."))
                                except NHNNotificationUncertain as _notify_error:
                                    supabase_request(
                                        "PATCH", "customer_messages",
                                        params={"id": f"eq.{_saved_message_id}"},
                                        payload={"notification_status": "unknown",
                                                 "notification_error": str(_notify_error)[:500]},
                                        prefer="return=minimal",
                                    )
                                    st.warning("홈페이지 답변은 저장됐지만 알림톡 발송 결과가 불확실합니다. 중복 발송 방지를 위해 발송 이력을 확인해야 합니다.")
                                except Exception as _notify_error:
                                    supabase_request(
                                        "PATCH", "customer_messages",
                                        params={"id": f"eq.{_saved_message_id}"},
                                        payload={"notification_status": "failed",
                                                 "notification_error": str(_notify_error)[:500]},
                                        prefer="return=minimal",
                                    )
                                    st.warning(f"홈페이지 답변은 저장됐지만 알림톡 발송에 실패했습니다: {_notify_error}")
                            st.rerun()
            except Exception as _customer_inbox_error:
                st.error(f"회원 고객 상담함을 불러오지 못했습니다: {_customer_inbox_error}")
    with _tab_catalog:
        st.divider()
        st.markdown("## 🧺 통합 품목 관리")
        st.caption("기본 자동 품목과 직접 등록 품목을 한 곳에서 관리합니다. 삭제한 기본 품목은 자동으로 다시 생성되지 않습니다.")

        all_catalog = load_catalog()
        active_catalog = [x for x in all_catalog if x.get("active", True)]
        # ------------------------------------------------------------
        # 전 품목 가격 엑셀 일괄 관리
        # ------------------------------------------------------------
        with st.expander("📥 전 품목 가격 엑셀 일괄 관리", expanded=False):
            _manual_history_for_excel = load_manual_price_history()
            _latest_manual_for_excel = {}
            for _row in _manual_history_for_excel:
                _n = str(_row.get("item", "")).strip()
                _p = price_to_int(_row.get("price"))
                if not _n or _p is None:
                    continue
                _k = (str(_row.get("effective_date", "")), str(_row.get("saved_at", "")))
                if _n not in _latest_manual_for_excel or _k >= _latest_manual_for_excel[_n][0]:
                    _latest_manual_for_excel[_n] = (_k, _row)
            _latest_manual_for_excel = {k: v[1] for k, v in _latest_manual_for_excel.items()}

            _mode_labels = {
                "market": "시장시세 자동 연동",
                "manual": "직접 단가 관리",
                "mixed": "시장시세 + 직접단가 혼합",
            }
            _mode_values = {
                "시장시세 자동 연동": "market",
                "직접 단가 관리": "manual",
                "시장시세 + 직접단가 혼합": "mixed",
                "market": "market",
                "manual": "manual",
                "mixed": "mixed",
            }

            _all_export_rows = []
            _market_reference_by_id = {}
            for _entry in active_catalog:
                _name = str(_entry.get("name", "")).strip()
                _item_id = str(_entry.get("id", "")).strip()
                if not _name or not _item_id:
                    continue

                _mode = _entry.get("price_mode", "market")
                _manual_now = _latest_manual_for_excel.get(_name)
                _manual_price = (
                    price_to_int(_manual_now.get("price"))
                    if _manual_now and _mode in ("manual", "mixed")
                    else None
                )
                _manual_date = (
                    str(_manual_now.get("effective_date", ""))
                    if _manual_now and _manual_price
                    else dt.date.today().isoformat()
                )

                # 가락시장 가격은 참고용으로만 내보냅니다. 업로드 단계에서는 절대 수정하지 않습니다.
                _market_now = None
                try:
                    _rep = choose_representative_spec(_name)
                    _market_now = (
                        get_price_info(_name, _rep["grade"], _rep["unit"])
                        if _rep else None
                    )
                except Exception:
                    _market_now = None
                _market_price = (
                    price_to_int(_market_now.get("current_price"))
                    if _market_now else None
                )
                _market_reference_by_id[_item_id] = _market_price

                # 혼합관리의 고객 표시가격은 시장시세이며, 직접 입력값은 내부 사입 원가입니다.
                if _mode in ("market", "mixed"):
                    _display_price = _market_price
                else:
                    _display_price = _manual_price

                _all_export_rows.append({
                    "품목ID": _item_id,
                    "품목명": _name,
                    "카테고리": _entry.get("category") or CATEGORY_MAP.get(_name, CATEGORY_LIST[0]),
                    "가격관리방식": _mode_labels.get(_mode, "시장시세 자동 연동"),
                    "가락시장 시세(참고·수정불가)": _market_price if _market_price is not None else "",
                    "직접 판매가격(원)": _manual_price if _mode == "manual" and _manual_price is not None else "",
                    "사입 원가(내부관리)(원)": _manual_price if _mode == "mixed" and _manual_price is not None else "",
                    "가격적용일(YYYY-MM-DD)": _manual_date,
                    "규격/단위": _entry.get("unit", ""),
                    "공급처": _entry.get("supplier", ""),
                    "현재 표시가격(참고·수정불가)": _display_price if _display_price is not None else "",
                })

            st.caption(
                "활성 품목을 엑셀로 내려받아 수정할 수 있습니다. 혼합관리 품목은 고객 표시가격에 시장시세, "
                "사입 원가 열에는 내부 매입단가를 분리해 기록합니다. 사입 원가는 관리자 내부용입니다."
            )
            _all_market_count = sum(1 for x in active_catalog if x.get("price_mode", "market") == "market")
            _all_direct_count = sum(1 for x in active_catalog if x.get("price_mode") == "manual")
            _all_mixed_count = sum(1 for x in active_catalog if x.get("price_mode") == "mixed")
            _count_cols = st.columns(4)
            with _count_cols[0]:
                st.metric("전체 활성 품목", f"{len(_all_export_rows):,}개")
            with _count_cols[1]:
                st.metric("가락시장 자동", f"{_all_market_count:,}개")
            with _count_cols[2]:
                st.metric("직접관리", f"{_all_direct_count:,}개")
            with _count_cols[3]:
                st.metric("혼합관리", f"{_all_mixed_count:,}개")

            _excel_columns = [
                "품목ID", "품목명", "카테고리", "가격관리방식",
                "가락시장 시세(참고·수정불가)", "직접 판매가격(원)",
                "사입 원가(내부관리)(원)", "가격적용일(YYYY-MM-DD)",
                "규격/단위", "공급처", "현재 표시가격(참고·수정불가)",
            ]
            _export_df = pd.DataFrame(_all_export_rows, columns=_excel_columns)
            _instructions_df = pd.DataFrame([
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
            _new_product_template_rows = [
                {
                    "품목ID": "",
                    "품목명": "",
                    "카테고리": CATEGORY_LIST[0],
                    "가격관리방식": "직접 단가 관리",
                    "가락시장 시세(참고·수정불가)": "",
                    "직접 판매가격(원)": "",
                    "사입 원가(내부관리)(원)": "",
                    "가격적용일(YYYY-MM-DD)": dt.date.today().isoformat(),
                    "규격/단위": "",
                    "공급처": "",
                    "현재 표시가격(참고·수정불가)": "",
                }
                for _ in range(20)
            ]
            _new_products_df = pd.DataFrame(
                _new_product_template_rows,
                columns=_excel_columns,
            )

            _excel_buffer = io.BytesIO()
            with pd.ExcelWriter(_excel_buffer, engine="openpyxl") as _writer:
                _export_df.to_excel(_writer, index=False, sheet_name="전품목가격관리")
                _new_products_df.to_excel(_writer, index=False, sheet_name="신규품목등록")
                _instructions_df.to_excel(_writer, index=False, sheet_name="작성안내")
                _ws = _writer.sheets["전품목가격관리"]
                _new_ws = _writer.sheets["신규품목등록"]
                _ws.freeze_panes = "A2"
                _ws.auto_filter.ref = _ws.dimensions
                from openpyxl.styles import Font, PatternFill, Alignment
                from openpyxl.worksheet.datavalidation import DataValidation
                for _cell in _ws[1]:
                    _cell.font = Font(name="맑은 고딕", bold=True, color="FFFFFF")
                    _cell.fill = PatternFill("solid", fgColor="24476B")
                    _cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                _ws.row_dimensions[1].height = 34
                for _sheet in (_ws, _new_ws):
                    _sheet.freeze_panes = "A2"
                    _sheet.auto_filter.ref = _sheet.dimensions
                    for _cell in _sheet[1]:
                        _cell.font = Font(name="맑은 고딕", bold=True, color="FFFFFF")
                        _cell.fill = PatternFill("solid", fgColor="24476B")
                        _cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                    _sheet.row_dimensions[1].height = 34
                    # 각 워크시트에는 별도의 DataValidation 객체를 생성해야 범위가 서로 섞이지 않습니다.
                    _category_dv = DataValidation(
                        type="list",
                        formula1='"' + ",".join(CATEGORY_LIST) + '"',
                        allow_blank=False,
                    )
                    _category_dv.error = "목록에서 카테고리를 선택해 주세요."
                    _category_dv.errorTitle = "카테고리 입력 오류"
                    _category_dv.showErrorMessage = True
                    _mode_dv = DataValidation(
                        type="list",
                        formula1='"시장시세 자동 연동,직접 단가 관리,시장시세 + 직접단가 혼합"',
                        allow_blank=False,
                    )
                    _mode_dv.error = "목록에서 가격관리방식을 선택해 주세요."
                    _mode_dv.errorTitle = "가격관리방식 입력 오류"
                    _mode_dv.showErrorMessage = True
                    _price_dv = DataValidation(
                        type="decimal",
                        operator="greaterThanOrEqual",
                        formula1="0",
                        allow_blank=True,
                    )
                    _price_dv.error = "0 이상의 숫자를 입력해 주세요."
                    _price_dv.errorTitle = "가격 입력 오류"
                    _price_dv.showErrorMessage = True
                    _sheet.add_data_validation(_category_dv)
                    _sheet.add_data_validation(_mode_dv)
                    _sheet.add_data_validation(_price_dv)
                    _sheet_last_row = max(200, _sheet.max_row)
                    _category_dv.add(f"C2:C{_sheet_last_row}")
                    _mode_dv.add(f"D2:D{_sheet_last_row}")
                    _price_dv.add(f"F2:G{_sheet_last_row}")
                    for _col_cells in _sheet.columns:
                        _letter = _col_cells[0].column_letter
                        _header = str(_col_cells[0].value or "")
                        _max_len = max((len(str(c.value or "")) for c in _col_cells), default=10)
                        _sheet.column_dimensions[_letter].width = min(max(_max_len + 3, 14), 34)
                        if "참고·수정불가" in _header:
                            for _cell in _col_cells[1:]:
                                _cell.fill = PatternFill("solid", fgColor="EEF1F4")
                        elif _header in ("직접 판매가격(원)", "사입 원가(내부관리)(원)", "가격적용일(YYYY-MM-DD)", "카테고리", "가격관리방식", "규격/단위", "공급처"):
                            for _cell in _col_cells[1:]:
                                _cell.fill = PatternFill("solid", fgColor="FFF5D6")
                    for _row_num in range(2, _sheet_last_row + 1):
                        _sheet.cell(_row_num, 5).number_format = '#,##0"원"'
                        _sheet.cell(_row_num, 6).number_format = '#,##0'
                        _sheet.cell(_row_num, 7).number_format = '#,##0'
                        _sheet.cell(_row_num, 11).number_format = '#,##0"원"'
                        _sheet.cell(_row_num, 8).number_format = "yyyy-mm-dd"
                _ws2 = _writer.sheets["작성안내"]
                _ws2.column_dimensions["A"].width = 24
                _ws2.column_dimensions["B"].width = 105
                for _cell in _ws2[1]:
                    _cell.font = Font(name="맑은 고딕", bold=True, color="FFFFFF")
                    _cell.fill = PatternFill("solid", fgColor="24476B")
                for _row in _ws2.iter_rows(min_row=2):
                    _row[1].alignment = Alignment(wrap_text=True, vertical="top")

            st.download_button(
                "📥 전 품목 가격 엑셀 다운로드",
                data=_excel_buffer.getvalue(),
                file_name=f"전품목가격관리_{dt.date.today().strftime('%Y%m%d')}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
                disabled=not _all_export_rows,
                key="all_product_price_excel_download",
            )

            _uploaded_excel = st.file_uploader(
                "가공한 전 품목 엑셀 파일 업로드",
                type=["xlsx"],
                key="all_product_price_excel_upload",
                help="'전품목가격관리' 시트는 기존 품목 수정용, '신규품목등록' 시트는 새 품목 등록용입니다.",
            )
            if _uploaded_excel is not None:
                try:
                    _excel_file = pd.ExcelFile(_uploaded_excel)
                    if "전품목가격관리" not in _excel_file.sheet_names:
                        st.error("엑셀에 '전품목가격관리' 시트가 없습니다.")
                        _upload_df = pd.DataFrame(columns=_excel_columns)
                    else:
                        _upload_frames = []
                        for _sheet_name in ("전품목가격관리", "신규품목등록"):
                            if _sheet_name in _excel_file.sheet_names:
                                _sheet_df = pd.read_excel(
                                    _excel_file,
                                    sheet_name=_sheet_name,
                                    dtype={"품목ID": str, "품목명": str},
                                )
                                _sheet_df["_원본시트"] = _sheet_name
                                _sheet_df["_원본행"] = [int(x) + 2 for x in _sheet_df.index]
                                _upload_frames.append(_sheet_df)
                        _upload_df = (
                            pd.concat(_upload_frames, ignore_index=True, sort=False)
                            if _upload_frames else pd.DataFrame(columns=_excel_columns)
                        )
                    # 구형 엑셀의 '직접관리 가격' 열을 새 '직접 판매가격' 열로 호환합니다.
                    _direct_sale_column = "직접 판매가격(원)"
                    _legacy_direct_column = "직접관리 가격(원)"
                    _legacy_direct_layout = (
                        _direct_sale_column not in _upload_df.columns
                        and _legacy_direct_column in _upload_df.columns
                    )
                    if _direct_sale_column not in _upload_df.columns:
                        _upload_df[_direct_sale_column] = (
                            _upload_df[_legacy_direct_column]
                            if _legacy_direct_column in _upload_df.columns else ""
                        )
                    elif _legacy_direct_column in _upload_df.columns:
                        _new_direct_values = _upload_df[_direct_sale_column]
                        _legacy_direct_values = _upload_df[_legacy_direct_column]
                        _upload_df[_direct_sale_column] = _new_direct_values.where(
                            _new_direct_values.notna()
                            & _new_direct_values.astype(str).str.strip().ne(""),
                            _legacy_direct_values,
                        )

                    # 구형 엑셀에는 내부 사입 원가 열이 없으므로 빈 열을 추가해 호환합니다.
                    _purchase_cost_column = "사입 원가(내부관리)(원)"
                    if _purchase_cost_column not in _upload_df.columns:
                        _upload_df[_purchase_cost_column] = ""
                    _required_cols = set(_excel_columns)
                    _missing_cols = sorted(_required_cols - set(_upload_df.columns))
                    if _missing_cols:
                        st.error("엑셀 필수 열이 없습니다: " + ", ".join(_missing_cols))
                    else:
                        _catalog_by_id = {
                            str(x.get("id", "")).strip(): x
                            for x in all_catalog if x.get("id") and x.get("active", True)
                        }
                        _validated = []
                        _errors = []
                        _seen_ids = set()
                        # 품목명 중복은 전체 내용을 비교한 뒤, 완전히 같은 중복만 안전하게 통합합니다.
                        _seen_names = {}
                        _duplicate_catalog_ids_to_deactivate = []
                        _catalog_by_name_all = {
                            str(x.get("name", "")).strip().casefold(): x
                            for x in all_catalog if x.get("name")
                        }

                        def _excel_text(value):
                            return "" if pd.isna(value) else str(value).strip()

                        for _idx, _excel_row in _upload_df.iterrows():
                            _excel_line = int(_excel_row.get("_원본행", int(_idx) + 2))
                            _sheet_label = _excel_text(_excel_row.get("_원본시트", "전품목가격관리"))
                            _row_label = f"{_sheet_label} {_excel_line}행"
                            _item_id = _excel_text(_excel_row.get("품목ID", ""))
                            _item_name = _excel_text(_excel_row.get("품목명", ""))
                            if not _item_id and not _item_name:
                                continue
                            if not _item_name:
                                _errors.append(f"{_row_label}: 품목명이 비어 있습니다.")
                                continue

                            _is_new = not _item_id or _item_id.lower() == "nan"
                            if _is_new:
                                _existing_name = _catalog_by_name_all.get(_item_name.casefold())
                                if _existing_name is not None:
                                    if _existing_name.get("active", True):
                                        # 신규 시트에 적은 품목명이 이미 활성 카탈로그에 있으면
                                        # 중복 생성하지 않고 해당 기존 품목을 수정 대상으로 자동 전환합니다.
                                        _target_id = str(_existing_name.get("id", "")).strip()
                                        if not _target_id:
                                            _errors.append(
                                                f"{_row_label}: {_item_name}의 기존 품목ID를 확인할 수 없습니다."
                                            )
                                            continue
                                        _is_new = False
                                    else:
                                        _errors.append(
                                            f"{_row_label}: {_item_name}은(는) 삭제된 이력이 있는 품목입니다. "
                                            "신규 등록 대신 삭제 품목 복구 메뉴를 이용하세요."
                                        )
                                        continue
                                else:
                                    _target_id = str(uuid.uuid4())
                            else:
                                _target = _catalog_by_id.get(_item_id)
                                if _target is None:
                                    _errors.append(f"{_row_label}: 등록된 활성 품목ID를 찾을 수 없습니다 ({_item_name}).")
                                    continue
                                if str(_target.get("name", "")).strip() != _item_name:
                                    _errors.append(f"{_row_label}: 품목ID와 품목명이 일치하지 않습니다 ({_item_id}: {_item_name}).")
                                    continue
                                if _item_id in _seen_ids:
                                    _errors.append(f"{_row_label}: 같은 기존 품목이 엑셀에 두 번 이상 들어 있습니다 ({_item_name}).")
                                    continue
                                _target_id = _item_id
                                _seen_ids.add(_item_id)

                            _category = _excel_text(_excel_row.get("카테고리", ""))
                            if _category not in CATEGORY_LIST:
                                _errors.append(f"{_row_label}: 카테고리가 올바르지 않습니다 ({_item_name}: {_category}).")
                                continue

                            _mode_label = _excel_text(_excel_row.get("가격관리방식", ""))
                            _mode = _mode_values.get(_mode_label)
                            if _mode not in ("market", "manual", "mixed"):
                                _errors.append(f"{_row_label}: 가격관리방식이 올바르지 않습니다 ({_item_name}: {_mode_label}).")
                                continue

                            # 직접 판매가격 이력과 혼합관리 사입 원가 이력이 서로 바뀌어 해석되지 않도록 보호합니다.
                            _existing_catalog_row = _catalog_by_id.get(_target_id)
                            _previous_mode = (
                                _existing_catalog_row.get("price_mode", "market")
                                if _existing_catalog_row else "market"
                            )
                            if (
                                _previous_mode != _mode
                                and (_previous_mode in ("manual", "mixed") or _mode in ("manual", "mixed"))
                                and any(
                                    str(_history_row.get("item", "")).strip().casefold() == _item_name.casefold()
                                    for _history_row in _manual_history_for_excel
                                )
                            ):
                                _errors.append(
                                    f"{_row_label}: {_item_name}은 기존 직접가격 또는 사입 원가 이력이 있어 "
                                    "가격관리방식을 변경하면 이력의 의미가 바뀔 수 있습니다. "
                                    "기존 이력을 보존하기 위해 이력이 있는 품목의 가격관리방식 변경은 차단했습니다."
                                )
                                continue

                            _unit = _excel_text(_excel_row.get("규격/단위", ""))
                            _supplier = _excel_text(_excel_row.get("공급처", ""))

                            def _parse_excel_price(_raw_value, _label):
                                if pd.isna(_raw_value) or _excel_text(_raw_value) == "":
                                    return 0
                                _value_text = str(_raw_value).replace(",", "").replace("원", "").strip()
                                _value_number = float(_value_text)
                                if not _value_number.is_integer() or _value_number < 0:
                                    raise ValueError(f"{_label}은 0 이상의 정수여야 합니다.")
                                return int(_value_number)

                            try:
                                _direct_price = _parse_excel_price(
                                    _excel_row.get("직접 판매가격(원)", 0),
                                    "직접 판매가격",
                                )
                                _purchase_cost = _parse_excel_price(
                                    _excel_row.get("사입 원가(내부관리)(원)", 0),
                                    "사입 원가",
                                )

                                if _mode == "manual":
                                    if _purchase_cost > 0:
                                        raise ValueError("직접 단가 관리 품목에는 사입 원가 열을 입력하지 마세요.")
                                    _price = _direct_price
                                elif _mode == "mixed":
                                    if _purchase_cost > 0:
                                        if _direct_price > 0 and _direct_price != _purchase_cost:
                                            raise ValueError(
                                                "혼합관리 품목은 사입 원가 열만 입력해 주세요. "
                                                "직접 판매가격 열과 값이 다릅니다."
                                            )
                                        _price = _purchase_cost
                                    elif _legacy_direct_layout:
                                        # 구형 엑셀의 기존 직접관리 가격 값만 사입 원가로 호환합니다.
                                        _price = _direct_price
                                    else:
                                        if _direct_price > 0:
                                            raise ValueError(
                                                "혼합관리 품목은 직접 판매가격 열이 아니라 "
                                                "사입 원가(내부관리) 열에 입력해 주세요."
                                            )
                                        _price = 0
                                else:
                                    if _direct_price > 0 or _purchase_cost > 0:
                                        raise ValueError("시장시세 자동 연동 품목에는 직접 판매가격이나 사입 원가를 입력하지 마세요.")
                                    _price = 0
                            except Exception as _price_error:
                                _errors.append(f"{_row_label}: {_item_name} 가격 입력 확인: {_price_error}")
                                continue

                            _raw_date = _excel_row.get("가격적용일(YYYY-MM-DD)", "")
                            try:
                                if pd.isna(_raw_date) or _excel_text(_raw_date) == "":
                                    _price_date = dt.date.today()
                                else:
                                    _price_date = pd.to_datetime(_raw_date, errors="raise").date()
                            except Exception:
                                _errors.append(f"{_row_label}: 가격 적용일 형식이 올바르지 않습니다 ({_item_name}).")
                                continue

                            # 동일 품목명의 여러 행이 있으면 편집 가능한 값 전체를 비교합니다.
                            # 완전히 같은 행만 첫 번째 항목으로 통합하고, 값이 다르면 자동 병합하지 않습니다.
                            _name_key = _item_name.casefold()
                            _row_signature = (
                                _category.casefold(),
                                _mode,
                                _price,
                                _price_date.isoformat(),
                                _unit.casefold(),
                                _supplier.casefold(),
                            )
                            _previous_name_row = _seen_names.get(_name_key)
                            if _previous_name_row is not None:
                                if _previous_name_row["signature"] != _row_signature:
                                    _errors.append(
                                        f"{_row_label}: {_item_name}이(가) 중복되어 있지만 "
                                        "카테고리·가격관리방식·판매가격/사입 원가·적용일·규격·공급처 값이 서로 다릅니다. "
                                        "내용이 다른 중복은 자동 통합하지 않았습니다."
                                    )
                                    continue
                                if _previous_name_row["target_id"] != _target_id:
                                    _duplicate_catalog_ids_to_deactivate.append(_target_id)
                                continue

                            _seen_names[_name_key] = {
                                "signature": _row_signature,
                                "target_id": _target_id,
                            }
                            _validated.append({
                                "target_id": _target_id,
                                "is_new": _is_new,
                                "name": _item_name,
                                "category": _category,
                                "unit": _unit,
                                "supplier": _supplier,
                                "mode": _mode,
                                "price": _price,
                                "price_date": _price_date,
                            })

                        if not _validated and not _errors:
                            st.warning("엑셀에 반영할 품목 행이 없습니다.")
                        elif _errors:
                            st.error("업로드 검증에서 오류가 발견됐습니다. 아무 내용도 저장하지 않았습니다.")
                            for _err in _errors[:30]:
                                st.write("• " + _err)
                        else:
                            _duplicate_ids_to_deactivate = sorted(set(_duplicate_catalog_ids_to_deactivate))
                            if _duplicate_ids_to_deactivate:
                                st.info(
                                    f"동일한 정보로 중복 등록된 품목 {len(_duplicate_ids_to_deactivate)}개는 "
                                    "기존 이력을 보존한 채 중복 항목만 비활성화하고 하나로 통합합니다."
                                )
                            _preview_rows = []
                            for _item in _validated:
                                _preview_rows.append({
                                    "작업": "신규 등록" if _item["is_new"] else "기존 수정",
                                    "품목": _item["name"],
                                    "카테고리": _item["category"],
                                    "가격관리방식": _mode_labels[_item["mode"]],
                                    "직접 판매가격": (
                                        format_price(_item["price"])
                                        if _item["mode"] == "manual" and _item["price"] > 0
                                        else ("해당 없음" if _item["mode"] != "manual" else "가격 미입력 / 기존 이력 유지")
                                    ),
                                    "사입 원가(내부관리)": (
                                        format_price(_item["price"])
                                        if _item["mode"] == "mixed" and _item["price"] > 0
                                        else ("해당 없음" if _item["mode"] != "mixed" else "원가 미입력 / 기존 이력 유지")
                                    ),
                                    "적용일": _item["price_date"].isoformat(),
                                    "규격": _item["unit"],
                                    "공급처": _item["supplier"],
                                })
                            st.success(
                                f"검증 완료: 신규 등록 {sum(1 for x in _validated if x['is_new'])}개, "
                                f"기존 수정 {sum(1 for x in _validated if not x['is_new'])}개. "
                                "가락시장 자동 시세 원본은 변경하지 않습니다."
                            )
                            st.caption("엑셀에서 삭제한 행이나 포함하지 않은 품목은 기존 정보 그대로 유지됩니다.")
                            st.dataframe(pd.DataFrame(_preview_rows), use_container_width=True, hide_index=True)

                            if st.button(
                                "검증된 전 품목 정보 일괄 반영",
                                type="primary",
                                key="apply_all_product_price_excel",
                            ):
                                _updated_catalog = [dict(x) for x in all_catalog]
                                # 동일 정보 중복 레코드는 물리 삭제하지 않고 비활성화해 기존 이력을 보존합니다.
                                _duplicate_deactivated_count = 0
                                _duplicate_ids_set = set(_duplicate_ids_to_deactivate)
                                _duplicate_updated_at = dt.datetime.now().isoformat(timespec="seconds")
                                for _duplicate_entry in _updated_catalog:
                                    if (
                                        str(_duplicate_entry.get("id", "")) in _duplicate_ids_set
                                        and _duplicate_entry.get("active", True)
                                    ):
                                        _duplicate_entry["active"] = False
                                        _duplicate_entry["deleted_at"] = _duplicate_updated_at
                                        _duplicate_deactivated_count += 1
                                _updated_by_id = {
                                    str(x.get("id", "")): x for x in _updated_catalog
                                }
                                _new_history = list(_manual_history_for_excel)
                                _history_keys = {
                                    (
                                        str(x.get("item", "")),
                                        str(x.get("effective_date", "")),
                                        price_to_int(x.get("price")),
                                    )
                                    for x in _new_history
                                }
                                _price_added = 0
                                _new_product_count = 0
                                _updated_product_count = 0
                                _now_text = dt.datetime.now().isoformat(timespec="seconds")

                                for _item in _validated:
                                    _target = _updated_by_id.get(_item["target_id"])
                                    if _item["is_new"]:
                                        _target = {
                                            "id": _item["target_id"],
                                            "name": _item["name"],
                                            "created_at": _now_text,
                                            "active": True,
                                        }
                                        _updated_catalog.append(_target)
                                        _updated_by_id[_item["target_id"]] = _target
                                        _new_product_count += 1
                                    elif _target is None:
                                        continue
                                    else:
                                        _updated_product_count += 1
                                    _target.update({
                                        "category": _item["category"],
                                        "unit": _item["unit"],
                                        "supplier": _item["supplier"],
                                        "price_mode": _item["mode"],
                                        "updated_at": _now_text,
                                    })

                                    if _item["price"] > 0:
                                        _key = (
                                            _item["name"],
                                            _item["price_date"].isoformat(),
                                            _item["price"],
                                        )
                                        if _key not in _history_keys:
                                            _new_history.append({
                                                "id": str(uuid.uuid4()),
                                                "item": _item["name"],
                                                "price": _item["price"],
                                                "unit": _item["unit"],
                                                "effective_date": _item["price_date"].isoformat(),
                                                "supplier": _item["supplier"],
                                                "saved_at": _now_text,
                                            })
                                            _history_keys.add(_key)
                                            _price_added += 1

                                _saved_history = (
                                    save_manual_price_history(_new_history)
                                    if _price_added else True
                                )
                                _saved_catalog = (
                                    save_catalog(_updated_catalog)
                                    if _saved_history else False
                                )
                                if _saved_history and _saved_catalog:
                                    st.success(
                                        f"일괄 반영 완료: 신규 품목 {_new_product_count}개 등록, "
                                        f"기존 품목 {_updated_product_count}개 수정, "
                                        f"중복 품목 {_duplicate_deactivated_count}개 통합, "
                                        f"신규 판매가격/사입 원가 이력 {_price_added}건 추가. "
                                        "중복 품목의 기존 이력은 보존했고 가락시장 자동 시세 원본은 변경하지 않았습니다."
                                    )
                                    st.rerun()
                                else:
                                    st.error("저장 중 오류가 발생했습니다. 저장 상태를 관리자 화면에서 확인해 주세요.")
                except Exception as exc:
                    st.error(f"엑셀 파일을 읽는 중 오류가 발생했습니다: {exc}")
        with st.expander("➕ 새 품목 등록", expanded=False):
            with st.form("unified_new_product_form"):
                new_name = st.text_input("품목명", placeholder="예: 대란, 특란, 깐마늘")
                new_category = st.selectbox("카테고리", CATEGORY_LIST, key="unified_new_category")
                new_mode_label = st.selectbox("가격 관리 방식", ["시장시세 자동 연동", "직접 단가 관리", "시장시세 + 직접단가 혼합"], key="unified_new_mode")
                new_mode = {"시장시세 자동 연동":"market", "직접 단가 관리":"manual", "시장시세 + 직접단가 혼합":"mixed"}[new_mode_label]
                new_unit = st.text_input("규격 / 단위", placeholder="예: 5판=1묶음, 10kg, 1박스")
                new_supplier = st.text_input("공급처 (선택)")
                _new_price_label = (
                    "초기 사입 원가 (내부관리, 선택)" if new_mode == "mixed"
                    else "초기 판매 기준가격 (선택)" if new_mode == "manual"
                    else "시장시세 자동 연동 품목은 가격을 입력하지 않습니다."
                )
                new_price = st.number_input(
                    _new_price_label,
                    min_value=0,
                    step=100,
                    key="unified_new_price",
                    disabled=(new_mode == "market"),
                )
                new_price_date = st.date_input("가격 / 원가 적용일", value=dt.date.today(), key="unified_new_price_date")
                create_product = st.form_submit_button("품목 등록", use_container_width=True)
            if create_product:
                clean_name = new_name.strip()
                if not clean_name:
                    st.warning("품목명을 입력해 주세요.")
                elif any(x.get("name", "").casefold() == clean_name.casefold() and x.get("active", True) for x in all_catalog):
                    st.warning("같은 이름의 활성 품목이 이미 있습니다. 기존 품목을 복구하거나 수정해 주세요.")
                else:
                    # 과거에 삭제된 동일 이름 품목이 있으면 해당 레코드를 복구해 ID와 이력을 유지합니다.
                    deleted_match = next((x for x in all_catalog if x.get("name", "").casefold() == clean_name.casefold() and not x.get("active", True)), None)
                    if deleted_match:
                        deleted_match.update({"name": clean_name, "category": new_category, "price_mode": new_mode, "unit": new_unit.strip(), "supplier": new_supplier.strip(), "active": True, "deleted_at": ""})
                    else:
                        all_catalog.append({"id": str(uuid.uuid4()), "name": clean_name, "category": new_category, "price_mode": new_mode, "unit": new_unit.strip(), "supplier": new_supplier.strip(), "created_at": dt.datetime.now().isoformat(timespec="seconds"), "active": True})
                    save_catalog(all_catalog)
                    if new_price > 0 and new_mode in ("manual", "mixed"):
                        # manual은 고객용 판매 기준가격, mixed는 관리자 전용 사입 원가로 같은 이력 저장소에 분리 관리합니다.
                        add_manual_price(clean_name, int(new_price), new_unit.strip(), new_price_date, new_supplier.strip())
                    st.success(f"{clean_name} 품목을 등록했습니다.")
                    st.rerun()

        if active_catalog:
            display_rows = []
            _admin_manual_latest = {}
            if any(x.get("price_mode") in ("manual", "mixed") for x in active_catalog):
                for _row in load_manual_price_history():
                    _name = _row.get("item", "")
                    _price = price_to_int(_row.get("price"))
                    if not _name or _price is None:
                        continue
                    _old = _admin_manual_latest.get(_name)
                    _sort_key = (str(_row.get("effective_date", "")), str(_row.get("saved_at", "")))
                    if _old is None or _sort_key >= _old[0]:
                        _admin_manual_latest[_name] = (_sort_key, _row)
                _admin_manual_latest = {name: pair[1] for name, pair in _admin_manual_latest.items()}
            for entry in active_catalog:
                _entry_mode = entry.get("price_mode", "market")
                current = (
                    _admin_manual_latest.get(entry.get("name", ""))
                    if _entry_mode in ("manual", "mixed") else None
                )
                _customer_price = None
                if _entry_mode in ("market", "mixed"):
                    _entry_rep = choose_representative_spec(entry.get("name", ""))
                    _entry_market_info = (
                        get_price_info(entry.get("name", ""), _entry_rep["grade"], _entry_rep["unit"])
                        if _entry_rep else None
                    )
                    _customer_price = (
                        price_to_int(_entry_market_info.get("current_price"))
                        if _entry_market_info else None
                    )
                elif _entry_mode == "manual" and current:
                    _customer_price = price_to_int(current.get("price"))

                display_rows.append({
                    "품목": entry.get("name", ""),
                    "종류": "기본" if entry.get("created_at") == "기본등록" else "직접등록",
                    "카테고리": entry.get("category", ""),
                    "가격관리": {"market":"자동", "manual":"직접", "mixed":"혼합"}.get(_entry_mode, _entry_mode),
                    "규격": entry.get("unit", ""),
                    "공급처": entry.get("supplier", ""),
                    "고객 표시가격": format_price(_customer_price) if _customer_price else "시세 미확인 / 미등록",
                    "사입 원가(내부관리)": (
                        format_price(current.get("price"))
                        if _entry_mode == "mixed" and current else "—"
                    ),
                })
            st.dataframe(pd.DataFrame(display_rows), use_container_width=True, hide_index=True)

            product_names = [x.get("name", "") for x in active_catalog]
            selected_manage_name = st.selectbox("수정 또는 삭제할 품목", product_names, key="unified_manage_product")
            selected_entry = next((x for x in active_catalog if x.get("name") == selected_manage_name), None)
            if selected_entry:
                # 품목별 고유 위젯 키를 사용해 드롭다운 선택을 바꾸면 해당 품목의 값이 즉시 로드됩니다.
                edit_id = str(selected_entry.get("id") or selected_entry.get("name", "item"))
                edit_key = re.sub(r"[^0-9A-Za-z가-힣_-]", "_", edit_id)
                with st.expander("✏️ 선택 품목 정보 수정", expanded=True):
                    with st.form(f"unified_edit_product_form_{edit_key}"):
                        edited_name = st.text_input("품목명", value=selected_entry.get("name", ""), key=f"edit_product_name_{edit_key}")
                        category_index = CATEGORY_LIST.index(selected_entry.get("category")) if selected_entry.get("category") in CATEGORY_LIST else 0
                        edited_category = st.selectbox("카테고리", CATEGORY_LIST, index=category_index, key=f"edit_product_category_{edit_key}")
                        mode_values = ["market", "manual", "mixed"]
                        mode_labels = ["시장시세 자동 연동", "직접 단가 관리", "시장시세 + 직접단가 혼합"]
                        current_mode_index = mode_values.index(selected_entry.get("price_mode", "market")) if selected_entry.get("price_mode", "market") in mode_values else 0
                        edited_mode_label = st.selectbox("가격 관리 방식", mode_labels, index=current_mode_index, key=f"edit_product_mode_{edit_key}")
                        edited_unit = st.text_input("규격 / 단위", value=selected_entry.get("unit", ""), key=f"edit_product_unit_{edit_key}")
                        edited_supplier = st.text_input("공급처", value=selected_entry.get("supplier", ""), key=f"edit_product_supplier_{edit_key}")
                        save_product_edit = st.form_submit_button("수정 내용 저장", use_container_width=True)
                    if save_product_edit:
                        clean_new_name = edited_name.strip()
                        if not clean_new_name:
                            st.warning("품목명을 비워둘 수 없습니다.")
                        elif any(x.get("id") != selected_entry.get("id") and x.get("active", True) and x.get("name", "").casefold() == clean_new_name.casefold() for x in all_catalog):
                            st.warning("이미 같은 이름의 품목이 있습니다.")
                        else:
                            old_name = selected_entry.get("name", "")
                            _old_edit_mode = selected_entry.get("price_mode", "market")
                            _new_edit_mode = {
                                "시장시세 자동 연동":"market",
                                "직접 단가 관리":"manual",
                                "시장시세 + 직접단가 혼합":"mixed",
                            }[edited_mode_label]
                            _has_existing_price_history = any(
                                str(_history_row.get("item", "")).strip().casefold() == old_name.casefold()
                                for _history_row in load_manual_price_history()
                            )
                            if (
                                _has_existing_price_history
                                and _old_edit_mode != _new_edit_mode
                                and (_old_edit_mode in ("manual", "mixed") or _new_edit_mode in ("manual", "mixed"))
                            ):
                                st.error(
                                    "기존 직접가격 또는 사입 원가 이력이 있어 가격관리방식을 변경하면 "
                                    "이력의 의미가 바뀔 수 있습니다. 기존 이력을 보존하기 위해 변경을 차단했습니다."
                                )
                            else:
                                selected_entry.update({"name": clean_new_name, "category": edited_category, "price_mode": _new_edit_mode, "unit": edited_unit.strip(), "supplier": edited_supplier.strip(), "updated_at": dt.datetime.now().isoformat(timespec="seconds")})
                                if old_name != clean_new_name:
                                    # 이름 변경 시 기존 가격/구매 이력의 품목명도 함께 변경하여 이력을 보존합니다.
                                    history = load_manual_price_history()
                                    for row in history:
                                        if row.get("item") == old_name:
                                            row["item"] = clean_new_name
                                    save_manual_price_history(history)
                                    rename_purchase_item(old_name, clean_new_name)
                                save_catalog(all_catalog)
                                st.success("품목 정보를 수정했습니다. 기존 가격 및 구매 이력도 연결했습니다.")
                                st.rerun()

                st.warning("삭제하면 홈페이지 품목 목록에서 숨겨집니다. 가격 이력과 구매기록은 보존되며, 삭제된 품목은 자동으로 다시 등록되지 않습니다.")
                confirm_delete = st.checkbox(f"'{selected_manage_name}' 품목을 삭제하겠습니다.", key="confirm_unified_delete")
                if st.button("선택 품목 삭제", type="secondary", disabled=not confirm_delete, key="unified_delete_button"):
                    for row in all_catalog:
                        if row.get("id") == selected_entry.get("id"):
                            row["active"] = False
                            row["deleted_at"] = dt.datetime.now().isoformat(timespec="seconds")
                    save_catalog(all_catalog)
                    st.success(f"{selected_manage_name} 품목을 삭제 처리했습니다. 이력은 보존됩니다.")
                    st.rerun()

        deleted_catalog = [x for x in all_catalog if not x.get("active", True)]
        if deleted_catalog:
            with st.expander(f"♻️ 삭제한 품목 복구 ({len(deleted_catalog)}개)", expanded=False):
                restore_name = st.selectbox("복구할 품목", [x.get("name", "") for x in deleted_catalog], key="restore_product_select")
                if st.button("선택 품목 복구", key="restore_product_button"):
                    target = next((x for x in all_catalog if x.get("name") == restore_name and not x.get("active", True)), None)
                    if target:
                        target["active"] = True
                        target.pop("deleted_at", None)
                        save_catalog(all_catalog)
                        st.success(f"{restore_name} 품목을 복구했습니다.")
                        st.rerun()
    with _tab_photo:
        with st.expander("🖼 사진 없는 품목 정리", expanded=False):
            _photo_dir = Path(__file__).parent / "assets" / "produce"
            _photo_files = sorted(f.name for f in _photo_dir.glob("*.webp")) if _photo_dir.exists() else []
            _no_photo = [n for n in dict.fromkeys(x.get("name", "") for x in load_catalog() if x.get("active", True) and x.get("name")) if not resolve_produce_photo(n)]
            if not _no_photo:
                st.success("사진이 없는 품목이 없습니다.")
            else:
                st.caption(f"사진이 없는 품목 {len(_no_photo)}개입니다. 품목을 고르고 어울리는 사진을 직접 지정해 주세요. 맞는 사진이 없으면 그대로 두세요.")
                _pick_item = st.selectbox("품목", _no_photo, key="photo_fix_item")
                _pick_file = st.selectbox(
                    "사진 선택", [""] + _photo_files, key=f"photo_fix_file_{_pick_item}",
                    format_func=lambda f: f.rsplit(".", 1)[0] if f else "— 사진을 골라 주세요 —",
                )
                if _pick_file:
                    st.image(produce_photo_data_uri(_pick_file), width=160)
                if st.button("이 사진으로 지정", key="photo_fix_save", type="primary", use_container_width=True, disabled=not _pick_file):
                    try:
                        supabase_request(
                            "POST", "product_photo_overrides",
                            params={"on_conflict": "item_name"},
                            payload={"item_name": _pick_item, "photo_file": _pick_file},
                            prefer="resolution=merge-duplicates",
                        )
                        _load_photo_overrides.clear()
                        st.success(f"{_pick_item}에 사진을 지정했습니다.")
                        st.rerun()
                    except Exception:
                        st.error("저장하지 못했습니다. 잠시 후 다시 시도해 주세요.")
            if PHOTO_OVERRIDES:
                st.markdown("##### 직접 지정한 사진")
                for _oi, (_oname, _ofile) in enumerate(sorted(PHOTO_OVERRIDES.items())):
                    _oc1, _oc2 = st.columns([4, 1.3])
                    with _oc1:
                        st.caption(f"{_oname} → {str(_ofile).rsplit('.', 1)[0]}")
                    with _oc2:
                        if st.button("해제", key=f"photo_unset_{_oi}", use_container_width=True):
                            supabase_request("DELETE", "product_photo_overrides", params={"item_name": f"eq.{_oname}"})
                            _load_photo_overrides.clear()
                            st.rerun()


    with _tab_visits:
        st.markdown("#### 방문자 현황")
        st.caption("같은 날 같은 기기(같은 접속 환경)는 새로고침이나 재접속을 해도 1명으로 셉니다. 기록은 이 기능을 켠 시점부터 쌓입니다.")
        try:
            _kst_now = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
            _start = (_kst_now - dt.timedelta(days=29)).date().isoformat()
            _visit_rows = supabase_request(
                "GET", "site_visits",
                params={"select": "visit_date,visitor_hash,device,host", "visit_date": f"gte.{_start}", "order": "visit_date.desc", "limit": "20000"},
            )
        except Exception:
            _visit_rows = None
            st.warning("방문 기록을 불러오지 못했습니다. 잠시 뒤 다시 확인해 주세요.")
        if _visit_rows is not None:
            _vdf = pd.DataFrame(_visit_rows, columns=["visit_date", "visitor_hash", "device", "host"])
            if _vdf.empty:
                st.info("아직 기록된 방문이 없습니다. 손님이 접속하면 여기에 쌓입니다.")
            else:
                _vdf["visit_date"] = pd.to_datetime(_vdf["visit_date"]).dt.date
                # 같은 날 같은 기기는 1건만 남깁니다(식별값이 없는 기록은 각각 1건).
                _vdf["_k"] = _vdf["visit_date"].astype(str) + "|" + _vdf["visitor_hash"].fillna("").astype(str)
                _vdf["_k"] = _vdf["_k"].where(_vdf["visitor_hash"].notna(), _vdf["_k"] + "|" + _vdf.index.astype(str))
                _vdf = _vdf.drop_duplicates("_k").reset_index(drop=True)
                _today = _kst_now.date()

                def _stat(days):
                    _from = _today - dt.timedelta(days=days - 1)
                    _sub = _vdf[_vdf["visit_date"] >= _from]
                    return len(_sub), len(_sub)

                _c1, _c2, _c3 = st.columns(3)
                for _col, _label, _days in ((_c1, "오늘", 1), (_c2, "최근 7일", 7), (_c3, "최근 30일", 30)):
                    _visits, _uniques = _stat(_days)
                    _col.metric(_label, f"{_uniques:,}명")
                    _col.caption("하루 1명 기준")

                _daily = _vdf.groupby("visit_date").size()
                _all_days = pd.date_range(_today - dt.timedelta(days=29), _today).date
                _daily = _daily.reindex(_all_days, fill_value=0)
                st.markdown("##### 일별 순방문자 (최근 30일)")
                st.bar_chart(pd.DataFrame({"순방문자": _daily.values}, index=[d.strftime("%m-%d") for d in _all_days]))

                _d1, _d2 = st.columns(2)
                with _d1:
                    st.markdown("##### 접속 기기 (30일)")
                    st.dataframe(_vdf["device"].fillna("알 수 없음").value_counts().rename("방문자 수"), use_container_width=True)
                with _d2:
                    st.markdown("##### 접속 주소 (30일)")
                    st.dataframe(_vdf["host"].fillna("").replace("", "알 수 없음").value_counts().rename("방문자 수"), use_container_width=True)

    with _tab_data:
        st.markdown("##### 시세 수집 상태")
        st.markdown(_status_bar_html, unsafe_allow_html=True)
        for _kind, _text in _status_notes:
            (st.warning if _kind == "warning" else st.caption)(_text)
        _refresh_col, _purchase_col, _status_col = st.columns([1, 1, 4])
        with _refresh_col:
            if st.button("🔄 시세 새로고침", key="manual_price_refresh", use_container_width=True):
                with st.spinner("서울시 시세 API 연결 및 데이터 수집 중..."):
                    manual_result = refresh_prices(force=True)
                if manual_result.get("ok"):
                    _latest_fetched_date = manual_result.get("latest_auction_date", "")
                    _expected_trade_date = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date().isoformat()
                    if _latest_fetched_date:
                        if _latest_fetched_date < _expected_trade_date:
                            st.warning(
                                f"수집은 완료됐지만 최신 거래일이 {_latest_fetched_date}입니다. "
                                f"오늘 판매 참고가격에 필요한 {_expected_trade_date} 거래일 자료가 아직 없습니다. "
                                "공식 보고서 반영 여부를 확인해 주세요. 기존 가격 데이터는 보존했습니다."
                            )
                        else:
                            st.success(
                                f"{manual_result.get('message', '업데이트 완료')} "
                                f"(최신 거래일: {_latest_fetched_date})"
                            )
                    else:
                        st.warning("수집 응답은 성공했지만 최신 경매일을 확인하지 못했습니다.")
                    st.rerun()
                else:
                    st.error("시세 업데이트 실패: " + manual_result.get("message", "알 수 없는 오류"))
        with _purchase_col:
            if st.button("📒 내 구매 현황", key="open_purchase_dashboard", use_container_width=True):
                st.session_state.show_purchase_dashboard = True
                st.session_state.selected_item = None
                st.session_state.site_page = "market"
                st.rerun()
        with _status_col:
            st.caption("시세 새로고침과 내 구매 현황은 관리자만 사용할 수 있습니다.")

        if update_status.get("errors"):
            with st.expander("자동 업데이트 일부 오류 기록 보기"):
                for err in update_status.get("errors", [])[:8]:
                    st.write("- " + str(err))
        with st.expander("데이터 품질 점검 결과"):
            st.write(f"- 유효 가격 행: {quality_rows:,}건")
            st.write(f"- 품목 수: {quality_items:,}개 / 실제 경매일 수: {quality_dates:,}일")
            st.write(f"- 중복 후보 행: {quality_duplicate_rows:,}건")
            st.write(f"- 0원·음수 가격: {quality_invalid_prices:,}건")
            st.write("- 시장 구분: 가락시장 전용 (화면 로딩 시 재검사)")
            st.write(f"- 조회 성공/실패: {query_success_days}/{query_failed_days}일")
            if update_status.get("validation"):
                st.write("- 자동 수집 검증: " + str(update_status["validation"]))
    st.stop()


# ============================================================
# 비회원 장바구니 / 견적 요청
# ============================================================

if st.session_state.show_quote_cart:
    _apply_tj_design()
    st.markdown(_brandbar_html(), unsafe_allow_html=True)
    st.markdown('<div class="detail-name">🛒 장바구니 · 견적 요청</div>', unsafe_allow_html=True)
    st.caption("로그인 없이 이용할 수 있습니다. 담은 품목과 수량을 확인한 뒤 연락처를 남겨 주세요.")
    _regular_now = render_regular_login("cart_login")
    if st.session_state.get("regular_notice"):
        st.success(st.session_state.pop("regular_notice"))

    if st.session_state.quote_submitted_code:
        st.success("견적 요청이 접수되었습니다.")
        st.markdown("### 접수번호")
        st.code(st.session_state.quote_submitted_code, language=None)
        st.write("담당자가 품목과 수량을 확인한 뒤 전화 또는 요청하신 연락 방법으로 안내합니다.")
        st.info("화면에 표시된 가격은 참고값이며, 실제 납품 단가와 주문 확정 금액은 담당자 확인 후 안내됩니다.")
        if st.button("시세 화면으로 돌아가기", type="primary", use_container_width=True):
            st.session_state.show_quote_cart = False
            st.session_state.quote_submitted_code = ""
            st.rerun()
        st.stop()

    if not st.session_state.quote_cart:
        st.info("장바구니가 비어 있습니다. 품목 화면에서 원하는 농산물을 담아 주세요.")
        if st.button("품목 화면으로 돌아가기", type="primary", use_container_width=True):
            st.session_state.show_quote_cart = False
            st.rerun()
        st.stop()

    st.markdown("#### 담은 품목")
    remove_line_id = None
    for _cart_row in list(st.session_state.quote_cart):
        _cart_line_key = str(_cart_row.get("line_id", ""))
        _qty_key = f"quote_cart_qty_{_cart_line_key}"
        if _qty_key not in st.session_state:
            st.session_state[_qty_key] = int(_cart_row.get("quantity", 1) or 1)
        _cart_cols = st.columns([4.2, 1.2, 0.8])
        with _cart_cols[0]:
            st.markdown(f"**{_cart_row.get('item', '')}**")
            _spec_text = " · ".join(x for x in [
                _cart_row.get("grade", ""), _cart_row.get("unit", "")
            ] if x) or "등급·규격 협의"
            st.caption(_spec_text)
            _ref_price = _cart_row.get("reference_price")
            if _ref_price:
                st.caption(
                    f"{_cart_row.get('reference_type', '시장 참고 시세')} "
                    f"{format_price(_ref_price)}"
                    + (f" · 기준일 {_cart_row.get('reference_date')}" if _cart_row.get("reference_date") else "")
                )
            else:
                st.caption("참고가격 없음 · 담당자 확인 필요")
        with _cart_cols[1]:
            _new_qty = st.number_input(
                "수량",
                min_value=1,
                max_value=99999,
                step=1,
                key=_qty_key,
            )
            _cart_row["quantity"] = int(_new_qty)
        with _cart_cols[2]:
            st.markdown("<div style='height:27px'></div>", unsafe_allow_html=True)
            if st.button("삭제", key=f"quote_cart_remove_{_cart_line_key}", use_container_width=True):
                remove_line_id = _cart_line_key
        st.divider()

    if remove_line_id:
        st.session_state.quote_cart = [
            row for row in st.session_state.quote_cart
            if str(row.get("line_id", "")) != remove_line_id
        ]
        st.rerun()

    st.caption("장바구니의 표시 금액은 참고값입니다. 실제 납품 단가·재고·배송 조건은 접수 후 확인합니다.")

    st.markdown("#### 고객 정보")
    with st.form("guest_quote_request_form", clear_on_submit=False):
        _quote_company = st.text_input("상호명 *", max_chars=100, placeholder="예: 행복식자재", value=(_regular_now or {}).get("company_name", ""))
        _quote_contact = st.text_input("담당자명 (선택)", max_chars=50, placeholder="담당자 성함", value=(_regular_now or {}).get("contact_name", ""))
        _quote_phone = st.text_input("연락처 *", max_chars=20, placeholder="010-0000-0000", value=(_regular_now or {}).get("phone", ""))
        _quote_delivery_date = st.date_input(
            "희망 납품일 (선택)",
            value=None,
            key="quote_delivery_date_input",
        )
        _quote_delivery_address = st.text_input(
            "배송지 / 납품지 (선택)",
            max_chars=300,
            placeholder="주소 또는 납품 장소",
            value=(_regular_now or {}).get("delivery_address", ""),
        )
        _quote_note = st.text_area(
            "요청사항 (선택)",
            max_chars=1000,
            placeholder="원하는 규격, 포장, 납품 시간 등 전달할 내용을 적어주세요.",
        )

        st.markdown("**개인정보 수집·이용 동의 (필수)**")
        st.caption(QUOTE_PRIVACY_NOTICE)
        _quote_privacy_ok = st.checkbox(
            "견적 요청을 위한 개인정보 수집·이용에 동의합니다. (필수)",
            key="quote_privacy_consent",
        )

        st.markdown("**광고성 정보 수신 동의 (선택)**")
        st.caption(QUOTE_MARKETING_NOTICE)
        _quote_kakao_ok = st.checkbox(
            "카카오톡으로 상품·시세·행사 안내 받기 (선택)",
            key="quote_marketing_kakao",
        )
        _quote_sms_ok = st.checkbox(
            "문자(SMS)로 상품·시세·행사 안내 받기 (선택)",
            key="quote_marketing_sms",
        )
        _quote_submitted = st.form_submit_button(
            "견적 요청 보내기",
            type="primary",
            use_container_width=True,
        )

    if _quote_submitted:
        _company_clean = _quote_company.strip()
        _phone_digits = re.sub(r"\D", "", _quote_phone or "")
        _now_quote = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
        if not _company_clean:
            st.error("상호명을 입력해 주세요.")
        elif not re.fullmatch(r"01[016789]\d{7,8}", _phone_digits):
            st.error("휴대전화 번호를 확인해 주세요. 예: 010-0000-0000")
        elif not _quote_privacy_ok:
            st.error("견적 요청을 접수하려면 필수 개인정보 수집·이용 동의가 필요합니다.")
        elif not st.session_state.quote_cart:
            st.error("장바구니에 품목을 한 개 이상 담아 주세요.")
        elif st.session_state.get("quote_submission_lock", False):
            st.warning("이미 접수 중입니다. 중복으로 보내지 않도록 잠시 후 확인해 주세요.")
        else:
            _phone_formatted = (
                f"{_phone_digits[:3]}-{_phone_digits[3:7]}-{_phone_digits[7:]}"
                if len(_phone_digits) == 11
                else f"{_phone_digits[:3]}-{_phone_digits[3:6]}-{_phone_digits[6:]}"
            )
            _quote_code = f"Q{_now_quote.strftime('%y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
            _quote_items = []
            for _row in st.session_state.quote_cart:
                _quote_items.append({
                    "item": str(_row.get("item", ""))[:100],
                    "grade": str(_row.get("grade", ""))[:20],
                    "unit": str(_row.get("unit", ""))[:100],
                    "quantity": max(1, min(99999, int(_row.get("quantity", 1) or 1))),
                    "reference_price": price_to_int(_row.get("reference_price")),
                    "reference_date": str(_row.get("reference_date", ""))[:10],
                    "reference_type": str(_row.get("reference_type", ""))[:80],
                })
            _quote_payload = {
                "quote_code": _quote_code,
                "company_name": _company_clean,
                "contact_name": _quote_contact.strip()[:50],
                "phone": _phone_formatted,
                "delivery_date": _quote_delivery_date.isoformat() if _quote_delivery_date else None,
                "delivery_address": _quote_delivery_address.strip()[:300],
                "request_note": _quote_note.strip()[:1000],
                "items": _quote_items,
                "privacy_consent": True,
                "privacy_notice_version": QUOTE_PRIVACY_NOTICE_VERSION,
                "privacy_notice_text": QUOTE_PRIVACY_NOTICE,
                "privacy_consent_at": _now_quote.isoformat(),
                "marketing_kakao_consent": bool(_quote_kakao_ok),
                "marketing_kakao_consent_at": _now_quote.isoformat() if _quote_kakao_ok else None,
                "marketing_sms_consent": bool(_quote_sms_ok),
                "marketing_sms_consent_at": _now_quote.isoformat() if _quote_sms_ok else None,
                "marketing_notice_version": QUOTE_MARKETING_NOTICE_VERSION,
                "marketing_notice_text": QUOTE_MARKETING_NOTICE,
                "status": "new",
            }
            st.session_state.quote_submission_lock = True
            try:
                save_quote_request_to_supabase(_quote_payload)
                st.session_state.quote_submission_lock = False
                st.session_state.quote_submitted_code = _quote_code
                st.session_state.quote_cart = []
                st.rerun()
            except Exception:
                st.session_state.quote_submission_lock = False
                st.error("견적 요청 저장에 실패했습니다. 잠시 후 다시 시도하거나 전화로 문의해 주세요.")
                if ADMIN_MODE:
                    st.caption("관리자 확인: Supabase의 quote_requests 테이블과 schema.sql 적용 여부를 확인해 주세요.")

    if st.button("← 품목 화면으로 돌아가기", key="quote_cart_back"):
        st.session_state.show_quote_cart = False
        st.rerun()
    st.stop()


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
        if not r.get("purchase_date") or not r.get("item") or not pp:
            continue

        record_grade = normalize_grade(r.get("grade", ""))
        refreshed_market = get_market_price_for_purchase_date(
            r.get("item", ""),
            record_grade,
            r.get("unit", ""),
            r.get("purchase_date"),
        )
        mp = (
            price_to_int(refreshed_market.get("market_price"))
            if refreshed_market
            else price_to_int(r.get("market_price", 0))
        )
        if not mp:
            continue

        rr = dict(r)
        rr["grade"] = record_grade
        rr["purchase_price_num"] = pp
        rr["market_price_num"] = mp
        if refreshed_market:
            rr["market_auction_date"] = refreshed_market["auction_date"].strftime("%Y-%m-%d")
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

    avg_purchase = view_df["purchase_price_num"].mean()
    # 전체 요약의 차이율은 각 기록의 차이율을 평균한 참고치입니다.
    # 실제 가격 판단은 아래의 동일 품목·등급·규격별 표를 기준으로 합니다.
    record_gap_pct = (
        (view_df["purchase_price_num"] - view_df["market_price_num"])
        / view_df["market_price_num"].replace(0, pd.NA)
        * 100
    ).dropna()
    avg_difference_percent = record_gap_pct.mean() if not record_gap_pct.empty else 0
    avg_difference = None
    item_count = view_df["item"].nunique()
    purchase_count = len(view_df)
    latest_purchase = view_df["purchase_date_dt"].max().strftime("%Y-%m-%d")

    st.markdown("### 내 구매 요약")
    summary_cols = st.columns(4)
    with summary_cols[0]:
        st.metric("구매 횟수", f"{purchase_count}회")
    with summary_cols[1]:
        st.metric("구매 품목", f"{item_count}종")
    with summary_cols[2]:
        spec_count = view_df[["item", "grade", "unit"]].fillna("-").astype(str).drop_duplicates().shape[0]
        st.metric("분석 규격", f"{spec_count}종")
    with summary_cols[3]:
        st.metric("기록별 평균 차이율", f"{avg_difference_percent:+.1f}%")

    st.caption("평균 차이율은 기록별 차이율의 참고 평균입니다. 정확한 가격 비교는 아래의 동일 규격별 분석을 확인하세요.")

    st.caption(f"최근 구매일: {latest_purchase}")
    st.divider()

    st.markdown("### 품목·규격별 구매 현황")
    st.caption("서로 다른 등급이나 규격은 가격 차이가 크므로, 같은 품목·등급·규격끼리만 비교합니다.")

    # 품목 + 등급 + 규격 조합별로만 집계해 서로 다른 단위가 평균에 섞이지 않도록 합니다.
    group_cols = ["item", "grade", "unit"]
    for col in group_cols:
        if col not in view_df.columns:
            view_df[col] = "-"
        view_df[col] = view_df[col].fillna("-").astype(str).str.strip()

    item_summary = (
        view_df.groupby(group_cols, dropna=False, as_index=False)
        .agg(
            구매횟수=("purchase_price_num", "size"),
            평균구매가격=("purchase_price_num", "mean"),
            평균시장가격=("market_price_num", "mean"),
            최근구매일=("purchase_date_dt", "max"),
        )
    )
    item_summary["가격차이"] = item_summary["평균구매가격"] - item_summary["평균시장가격"]
    item_summary["차이율"] = item_summary.apply(
        lambda row: (row["가격차이"] / row["평균시장가격"] * 100)
        if row["평균시장가격"] else 0,
        axis=1,
    )
    item_summary["평균구매가격"] = item_summary["평균구매가격"].apply(format_price)
    item_summary["평균시장가격"] = item_summary["평균시장가격"].apply(format_price)
    item_summary["가격차이"] = item_summary["가격차이"].apply(lambda x: f"{x:+,.0f}원")
    item_summary["차이율"] = item_summary["차이율"].apply(lambda x: f"{x:+.1f}%")
    item_summary["최근구매일"] = pd.to_datetime(item_summary["최근구매일"], errors="coerce").dt.strftime("%Y-%m-%d")
    item_summary = item_summary.sort_values(["item", "grade", "unit"])

    st.dataframe(
        item_summary.rename(
            columns={
                "item": "품목",
                "grade": "등급",
                "unit": "규격",
                "구매횟수": "구매횟수",
                "평균구매가격": "평균 내 구매가격",
                "평균시장가격": "평균 당시 시장가격",
                "가격차이": "평균 차이금액",
                "차이율": "평균 차이율",
                "최근구매일": "최근 구매일",
            }
        ),
        use_container_width=True,
        hide_index=True,
    )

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

    catalog_items = load_catalog()
    custom_item = next((x for x in catalog_items if x.get("name") == selected_item), None)
    if custom_item and custom_item.get("price_mode") == "manual":
        st.caption(f"{sales_date_text} 판매 기준 · {latest_auction_text} 거래일 시세 참고")
        st.caption(f"{custom_item.get('category', '기타')} · 직접 입력 관리 가격 · 규격 {custom_item.get('unit', '-')} · 공급처 {custom_item.get('supplier', '-') or '-'}")
        current_manual = get_manual_current_price(selected_item)
        if current_manual:
            st.markdown(f'<div class="detail-price">{format_price(current_manual.get("price"))}</div>', unsafe_allow_html=True)
            st.caption(f"기준가격 · {current_manual.get('effective_date', '-')} · {current_manual.get('unit', custom_item.get('unit', '-'))}")
        else:
            st.info("아직 가격이 등록되지 않았습니다. 아래에서 첫 가격을 입력하세요.")
        if ADMIN_MODE:
            with st.form(f"manual_price_update_{selected_item}"):
                new_price = st.number_input("가격 입력 (원)", min_value=0, step=100, value=int(current_manual.get('price', 0)) if current_manual else 0)
                new_date = st.date_input("가격 적용일", value=dt.date.today())
                new_supplier = st.text_input("공급처", value=custom_item.get("supplier", ""))
                save_manual = st.form_submit_button("가격 저장 / 변경 이력 추가")
            if save_manual and new_price > 0:
                add_manual_price(selected_item, new_price, custom_item.get("unit", ""), new_date, new_supplier)
                custom_item["supplier"] = new_supplier
                save_catalog(catalog_items)
                st.success("가격과 이력이 저장되었습니다.")
                st.rerun()
        else:
            st.info("가격 수정은 관리자 로그인 후 가능합니다.")
        history = [r for r in load_manual_price_history() if r.get("item") == selected_item]
        if history:
            st.subheader("가격 변경 이력")
            hist_df = pd.DataFrame(history).sort_values("effective_date", ascending=False)
            hist_df["가격"] = hist_df["price"].apply(format_price)
            st.dataframe(hist_df[["effective_date", "가격", "unit", "supplier"]].rename(columns={"effective_date":"적용일", "unit":"규격", "supplier":"공급처"}), use_container_width=True, hide_index=True)
        st.button(
            "🛒 견적 장바구니에 담기",
            key=f"quote_add_manual_{selected_item}",
            use_container_width=True,
            on_click=add_quote_cart_from_callback,
            args=(
                selected_item,
                "",
                custom_item.get("unit", ""),
                current_manual.get("price") if current_manual else None,
                current_manual.get("effective_date", "") if current_manual else "",
                "직접관리 기준가격",
            ),
        )
        st.divider()
        st.subheader("💰 실제 구매가격 기록")
        manual_purchase = st.number_input("구매가격 (원)", min_value=0, step=100, key=f"manual_purchase_{selected_item}")
        manual_purchase_date = st.date_input("구매일", value=dt.date.today(), key=f"manual_purchase_date_{selected_item}")
        if st.button("구매 기록 저장", key=f"save_manual_purchase_{selected_item}"):
            if manual_purchase > 0 and current_manual:
                saved = save_purchase_record({"purchase_date": str(manual_purchase_date), "item": selected_item, "grade": "직접관리", "unit": custom_item.get("unit", ""), "purchase_price": int(manual_purchase), "market_price": int(current_manual["price"]), "market_date": current_manual.get("effective_date", ""), "price_source": "manual", "quantity": 0})
                st.success("구매 기록을 저장했습니다." if saved else "같은 구매 기록이 이미 있습니다.")
                st.rerun()
            else:
                st.warning("구매가격과 기준가격을 먼저 등록해 주세요.")
        st.stop()

    # 혼합관리의 직접 입력값은 내부 사입 원가입니다. 관리자에게만 표시하고 고객 화면에서는 숨깁니다.
    if custom_item and custom_item.get("price_mode") == "mixed" and ADMIN_MODE:
        st.markdown("### 🔒 내부 사입 원가 관리 (관리자 전용)")
        st.caption("이 금액은 우리 업체의 매입 기준 원가입니다. 고객 화면, 상품 카드, 장바구니 및 견적 요청에는 표시되지 않습니다.")
        current_purchase_cost = get_manual_current_price(selected_item)
        if current_purchase_cost:
            st.metric("최근 사입 원가", format_price(current_purchase_cost.get("price")))
            st.caption(
                f"적용일 {current_purchase_cost.get('effective_date', '-')} · "
                f"공급처 {current_purchase_cost.get('supplier', '-') or '-'}"
            )
        else:
            st.info("아직 사입 원가가 등록되지 않았습니다. 첫 매입 단가를 입력해 주세요.")
        with st.form(f"mixed_price_update_{selected_item}"):
            mixed_price = st.number_input(
                "사입 원가 입력 (원)",
                min_value=0,
                step=100,
                value=int(current_purchase_cost.get("price", 0)) if current_purchase_cost else 0,
            )
            mixed_date = st.date_input(
                "원가 적용일",
                value=dt.date.today(),
                key=f"mixed_price_date_{selected_item}",
            )
            mixed_supplier = st.text_input(
                "매입처 / 공급처",
                value=custom_item.get("supplier", ""),
                key=f"mixed_supplier_{selected_item}",
            )
            mixed_save = st.form_submit_button("사입 원가 저장 / 변경 이력 추가")
        if mixed_save and mixed_price > 0:
            add_manual_price(
                selected_item,
                mixed_price,
                custom_item.get("unit", ""),
                mixed_date,
                mixed_supplier,
            )
            custom_item["supplier"] = mixed_supplier
            save_catalog(catalog_items)
            st.success("내부 사입 원가와 변경 이력을 저장했습니다. 고객 판매가격에는 반영되지 않습니다.")
            st.rerun()
        mixed_history = [
            row for row in load_manual_price_history()
            if row.get("item") == selected_item
        ]
        if mixed_history:
            _cost_history_df = pd.DataFrame(mixed_history).sort_values(
                "effective_date", ascending=False
            )
            _cost_history_df["사입 원가"] = _cost_history_df["price"].apply(format_price)
            st.dataframe(
                _cost_history_df[["effective_date", "사입 원가", "unit", "supplier"]].rename(
                    columns={
                        "effective_date": "적용일",
                        "unit": "규격",
                        "supplier": "매입처 / 공급처",
                    }
                ),
                use_container_width=True,
                hide_index=True,
            )
        st.divider()

    item_df = get_item_rows(selected_item).copy()

    if item_df.empty:
        st.warning("해당 품목의 가격 데이터가 없습니다.")
        st.stop()

    grades = [
        str(x).strip()
        for x in item_df["grade"].dropna().unique()
        if str(x).strip()
    ]

    grade_order = ["특", "상", "중", "하"]

    grades = sorted(
        grades,
        key=lambda x: (
            grade_order.index(x)
            if x in grade_order
            else 99,
            x,
        ),
    )

    # 가장 높은 등급이 있으면 우선 선택하고, 없으면 해당 품목의 최상위 등급을 선택합니다.
    default_grade = next((grade for grade in grade_order if grade in grades), grades[0])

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
        format_func=lambda value: (
            "10kg 환산 (가락시장 5kg 기준)"
            if selected_item in ("가지 (상)", "가지 (특)")
            and unit_matches(value, "5키로상자")
            else value
        ),
    )

    info = get_price_info(
        selected_item,
        selected_grade,
        selected_unit,
    )

    if info is None:
        st.warning("선택한 규격의 가격 데이터가 없습니다.")
        st.stop()

    _item_auction_text = info["date"].strftime("%Y.%m.%d")
    if selected_item in REFERENCE_ONLY_ITEMS:
        st.warning("이 가격은 판매 규격과 가락시장 경매 규격이 달라 참고 시세로만 표시합니다. 실제 판매가격이나 구매가격 비교 기준으로 사용하지 않습니다.")
    st.caption(
        f"시장 참고 시세 · {sales_date_text} 판매 기준 · "
        f"실제 경매일 {_item_auction_text} · 가락시장 경락가격"
    )

    st.markdown(
        f'<div class="detail-price">{format_price(info["current_price"])}</div>',
        unsafe_allow_html=True,
    )
    st.button(
        "🛒 선택한 등급·규격 장바구니에 담기",
        key=f"quote_add_detail_{selected_item}_{selected_grade}_{selected_unit}",
        type="primary",
        use_container_width=True,
        on_click=add_quote_cart_from_callback,
        args=(
            selected_item,
            selected_grade,
            selected_unit,
            info.get("current_price"),
            info["date"].strftime("%Y-%m-%d"),
            "가락시장 참고 경락가",
        ),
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

    if selected_item in REFERENCE_ONLY_ITEMS:
        st.info("규격이 다른 참고 시세이므로 구매가격 비교와 구매기록 저장은 제공하지 않습니다.")
    else:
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
                "선택한 구매일 당일 또는 이전에 해당 규격의 거래일 가격 데이터가 없습니다."
            )
        else:
            market_price = price_to_int(purchase_market["market_price"])
            purchase_price = price_to_int(purchase_price_input)
    
            st.caption(
                f"구매일 {purchase_date.strftime('%Y.%m.%d')} 기준 · "
                f"{purchase_market['auction_date'].strftime('%Y.%m.%d')} 거래일 가격 적용 (전날 저녁 경매 반영)"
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
    
                if ADMIN_MODE:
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
                else:
                    st.caption("구매기록 저장은 관리자 로그인 후 이용할 수 있습니다.")
    
        if ADMIN_MODE:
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
                    refreshed_market = get_market_price_for_purchase_date(
                        selected_item,
                        selected_grade,
                        selected_unit,
                        r.get("purchase_date"),
                    )
                    market_price_row = (
                        price_to_int(refreshed_market.get("market_price"))
                        if refreshed_market
                        else price_to_int(r.get("market_price", 0))
                    ) or 0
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
        
        else:
            st.caption("저장된 개인 구매기록의 조회·삭제는 관리자 로그인 후 이용할 수 있습니다.")
    
    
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

# 상단 브랜드 헤더: 제목과 기준일을 한눈에, 문의 버튼은 강한 브랜드 컬러로
CONTACT_TEL = "tel:+821098198543"
CONTACT_SMS = "sms:+821098198543?body=" + __import__("urllib.parse").parse.quote("안녕하세요. 농산물 시세 문의드립니다.")
KAKAO_CHANNEL_URL = "https://pf.kakao.com/_Uxlgzn/chat"

st.markdown("""<style>
/* 좌측 탐색 패널 + 중앙 시세 집중 레이아웃 */
@media (min-width: 769px) {
  section[data-testid="stSidebar"] { min-width:320px !important; max-width:320px !important; border-right:1px solid #e5e7eb; }
  section[data-testid="stSidebar"] > div { padding-top:1rem; }
  .main .block-container { max-width:1500px; padding-top:1.2rem; }
}

/* PC: Streamlit 기본 좌우 레이아웃을 유지해 사이드바와 본문 겹침 방지 */
@media (min-width: 769px) {
  html, body, #root, [data-testid="stApp"], .stApp,
  [data-testid="stAppViewContainer"] {
    width:100% !important;
    max-width:100% !important;
    overflow-x:hidden !important;
  }
  [data-testid="stAppViewContainer"] {
    display:flex !important;
    align-items:stretch !important;
  }
  section[data-testid="stSidebar"] {
    position:sticky !important;
    top:0 !important;
    align-self:flex-start !important;
    flex:0 0 320px !important;
    width:320px !important;
    min-width:320px !important;
    max-width:320px !important;
    height:100vh !important;
    max-height:100vh !important;
    overflow-x:hidden !important;
    overflow-y:auto !important;
    z-index:10 !important;
  }
  section[data-testid="stMain"] {
    position:relative !important;
    flex:1 1 0% !important;
    width:calc(100% - 320px) !important;
    min-width:0 !important;
    max-width:calc(100% - 320px) !important;
    height:auto !important;
    min-height:100vh !important;
    max-height:none !important;
    overflow-x:hidden !important;
    overflow-y:visible !important;
  }
  section[data-testid="stMain"] [data-testid="stMainBlockContainer"],
  section[data-testid="stMain"] [data-testid="stAppViewBlockContainer"],
  section[data-testid="stMain"] .block-container {
    width:100% !important;
    max-width:1500px !important;
    min-width:0 !important;
    box-sizing:border-box !important;
  }
}
/* 모바일: 고정 패널과 중첩 스크롤을 해제하고 기존 자연 스크롤 유지 */
@media (max-width:768px) {
  html, body, #root, [data-testid="stApp"], .stApp,
  [data-testid="stAppViewContainer"] {
    width:auto !important;
    height:auto !important;
    min-height:100% !important;
    max-height:none !important;
    overflow:visible !important;
  }
  section[data-testid="stSidebar"] {
    position:relative !important;
    top:auto !important;
    left:auto !important;
    bottom:auto !important;
    width:auto !important;
    height:auto !important;
    max-height:100vh !important;
    overflow-y:auto !important;
  }
  section[data-testid="stMain"] {
    position:relative !important;
    top:auto !important;
    left:auto !important;
    right:auto !important;
    bottom:auto !important;
    width:auto !important;
    height:auto !important;
    max-height:none !important;
    overflow:visible !important;
  }
}
/* 관리자 로그인 버튼: Streamlit 상단 툴바 아래 우측에 확실히 노출 */
.st-key-admin_topbar {
  position:fixed !important;
  top:0 !important;
  right:1rem !important;
  z-index:1000000 !important;
  display:block !important;
  width:auto !important;
  min-width:0 !important;
  margin:0 !important;
  padding:0 !important;
  visibility:visible !important;
  opacity:1 !important;
}
.st-key-admin_topbar [data-testid="stPopover"],
.st-key-admin_topbar [data-testid="stPopover"] > div {
  width:auto !important;
}
.st-key-admin_topbar button {
  display:inline-flex !important;
  visibility:visible !important;
  opacity:1 !important;
  min-height:44px !important;
  padding:8px 16px !important;
  border:2px solid #176b3a !important;
  border-radius:11px !important;
  background:#176b3a !important;
  color:#ffffff !important;
  font-size:15px !important;
  font-weight:900 !important;
  box-shadow:0 3px 12px rgba(15,35,23,.22) !important;
}
.st-key-admin_topbar button p,
.st-key-admin_topbar button span {
  color:#ffffff !important;
  font-size:15px !important;
  font-weight:900 !important;
}
@media (max-width:768px) {
  .st-key-admin_topbar { top:0 !important; right:8px !important; }
  .st-key-admin_topbar button {
    min-height:40px !important; padding:6px 10px !important; font-size:13px !important;
  }
}
.sidebar-brand { display:flex; align-items:center; justify-content:space-between; width:100%; box-sizing:border-box; min-height:82px; font-size:52px; line-height:1.05; font-weight:1000; color:#102b20; letter-spacing:.4px; padding:7px 3px 17px; text-shadow:0 0 .8px currentColor; border-bottom:3px solid #d5e5da; margin-bottom:14px; white-space:nowrap; }
.sidebar-section-title { font-size:22px; font-weight:1000; color:#263b30; margin:19px 0 10px; letter-spacing:-.2px; }
.sidebar-note { font-size:16px; font-weight:650; line-height:1.7; color:#263548; background:#f5f8f6; border:1px solid #dce8df; border-radius:12px; padding:13px; margin:10px 0; }
.sidebar-contact a { display:block; text-decoration:none !important; font-size:19px; font-weight:950; padding:13px 12px; margin:9px 0; border-radius:11px; background:#fff3eb; color:#a93608 !important; border:1px solid #fed7aa; }
section[data-testid="stSidebar"] [data-testid="stButton"] button {
  min-height:58px !important; width:100% !important; font-size:20px !important; font-weight:950 !important;
  border-radius:12px !important; padding:13px 12px !important;
}
/* 카테고리: 한눈에 훑고 쉽게 선택하는 균일한 전체폭 리스트 */
section[data-testid="stSidebar"] [data-testid="stRadio"] {
  width:100% !important;
  margin-top:5px !important;
}
section[data-testid="stSidebar"] [data-testid="stRadio"] > label {
  display:none !important;
}
section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] {
  display:flex !important;
  flex-direction:column !important;
  gap:7px !important;
  width:100% !important;
}
section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label {
  width:100% !important; min-width:0 !important; min-height:46px !important;
  box-sizing:border-box !important; display:flex !important; align-items:center !important;
  padding:8px 13px !important; margin:0 !important;
  border:1.5px solid #d6e1d9 !important; border-left:5px solid #b8cbbd !important;
  border-radius:10px !important; background:#f8faf8 !important;
  color:#20352a !important; font-size:18px !important;
  font-weight:850 !important; line-height:1.25 !important;
  opacity:1 !important; transition:background .15s ease,border-color .15s ease !important;
}
section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label p,
section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label span,
section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label div {
  color:inherit !important; font-size:18px !important;
  font-weight:850 !important; opacity:1 !important;
}
section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label:has(input:checked) {
  background:#e5f3e9 !important; border:2px solid #19713c !important;
  border-left:6px solid #126331 !important; color:#104d2a !important;
  box-shadow:0 2px 7px rgba(18,99,49,.10) !important;
}
section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label:has(input:checked) p,
section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label:has(input:checked) span {
  color:#104d2a !important; font-weight:950 !important;
}
section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] input {
  width:19px !important; height:19px !important; margin-right:8px !important;
  accent-color:#176b37 !important; flex:0 0 auto !important;
}
@media (max-width:768px) {
  section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] { gap:6px !important; }
  section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label {
    min-height:44px !important; padding:7px 11px !important; font-size:17px !important;
  }
  section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label p,
  section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label span,
  section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label div {
    font-size:17px !important;
  }
}
section[data-testid="stSidebar"] hr { margin:19px 0 !important; }

@media (max-width:768px) {
  section[data-testid="stSidebar"] { min-width: min(88vw, 320px) !important; }
  .main .block-container { padding-top:1rem; }
}
.sidebar-sales-date {
  width:100%; box-sizing:border-box; margin:0 0 13px 0; padding:10px 13px;
  border:1.5px solid #c7dfcd; border-radius:12px;
  background:linear-gradient(135deg,#f0f8f1,#e5f2e8);
}
.sidebar-sales-date-label { color:#496353; font-size:13px; font-weight:850; }
.sidebar-sales-date-value { margin-top:3px; color:#145b2c; font-size:22px; font-weight:1000; letter-spacing:.2px; }
/* 시장 한눈에 보기: 위쪽 여백을 줄이고 제목을 더 또렷하게 */
.st-key-market_section {
  margin-top:-12px !important;
}
.st-key-market_section .market-section-heading {
  margin-top:0 !important;
  margin-bottom:8px !important;
}
.st-key-market_section .market-section-heading .section-title {
  color:#14251c !important;
  font-size:29px !important;
  font-weight:1000 !important;
  line-height:1.2 !important;
  letter-spacing:-.6px !important;
  text-shadow:0 0 .5px currentColor !important;
}
@media (max-width:700px) {
  .st-key-market_section { margin-top:-8px !important; }
  .st-key-market_section .market-section-heading .section-title {
    font-size:23px !important;
  }
}
.market-section-heading { display:flex; align-items:center; justify-content:space-between; gap:12px; margin:0 0 4px; }
.market-auction-badge { flex:0 0 auto; padding:7px 13px; border-radius:999px; background:#eaf3ff; border:1px solid #c7dcf7; color:#174f86; font-size:13px; font-weight:900; white-space:nowrap; }
.market-rank-panel { height:100%; padding:15px; border:1.5px solid #d8e1e8; border-radius:16px; background:#fff; box-shadow:0 3px 12px rgba(25,45,65,.06); }
.market-rank-title { margin-bottom:10px; font-size:17px; font-weight:950; color:#203040; }
.market-rank-row { display:flex; align-items:center; gap:10px; min-height:70px; padding:10px 4px; border-top:1px solid #edf0f3; }
.market-rank-number { display:flex; align-items:center; justify-content:center; flex:0 0 34px; height:34px; border-radius:10px; background:#edf2f7; color:#34495e; font-size:16px; font-weight:950; }
.market-rank-panel.up .market-rank-row:first-of-type .market-rank-number { background:#ffe7e8; color:#c12738; }
.market-rank-panel.down .market-rank-row:first-of-type .market-rank-number { background:#e5efff; color:#205eb1; }
.market-rank-info { flex:1; min-width:0; }
.market-rank-name { color:#17212b; font-size:16px; font-weight:900; overflow-wrap:anywhere; }
.market-rank-meta { margin-top:3px; color:#657384; font-size:11px; font-weight:650; }
.market-rank-value { flex:0 0 auto; text-align:right; }
.market-rank-change { color:#c12738; font-size:15px; font-weight:950; }
.market-rank-panel.down .market-rank-change { color:#205eb1; }
.market-rank-price { margin-top:3px; color:#34495e; font-size:12px; font-weight:800; }
.market-rank-empty { padding:18px 4px; color:#687789; font-weight:700; }
@media (max-width:700px) {
  .market-section-heading { align-items:flex-start; }
  .market-auction-badge { padding:5px 8px; font-size:10px; }
  .market-rank-title { font-size:14px; }
  .market-rank-panel { padding:10px; }
  .market-rank-row { gap:6px; min-height:64px; }
  .market-rank-name { font-size:13px; }
  .market-rank-meta { font-size:9px; }
  .market-rank-change { font-size:12px; }
  .market-rank-price { font-size:10px; }
}
.market-hero { display:flex; align-items:center; justify-content:space-between; gap:18px; padding:5px 2px 15px 2px; }
.market-brand { display:flex; align-items:center; gap:13px; min-width:0; }
.market-brand-icon { width:58px; height:58px; border-radius:17px; display:flex; align-items:center; justify-content:center; background:linear-gradient(145deg,#e8f8e9,#c8edce); font-size:34px; flex:0 0 58px; }
.market-title { color:#101820; font-size:clamp(27px,3vw,38px); font-weight:950; letter-spacing:-1.3px; line-height:1.15; }
.market-tagline { color:#52616b; font-size:14px; font-weight:650; margin-top:5px; }
.market-date { flex:0 0 auto; text-align:center; background:linear-gradient(135deg,#f5fbf5,#eaf6eb); border:1px solid #c8e4cc; border-radius:15px; padding:10px 18px; box-shadow:0 2px 8px rgba(24,90,38,.06); }
.market-date-main { color:#155d2b; font-size:20px; font-weight:950; white-space:nowrap; }
.market-date-sub { color:#43534a; font-size:12px; font-weight:750; margin-top:2px; }
.contact-bar { display:flex; gap:12px; width:100%; margin:2px 0 16px 0; }
.contact-link { flex:1; display:flex; align-items:center; justify-content:center; gap:9px; min-height:62px; border-radius:15px; border:1px solid transparent; text-decoration:none !important; font-size:17px; font-weight:950; letter-spacing:-.3px; box-shadow:0 3px 8px rgba(20,30,40,.10); transition:transform .15s ease, box-shadow .15s ease; }
.contact-link:hover { transform:translateY(-2px); box-shadow:0 6px 13px rgba(20,30,40,.15); }
.contact-link.phone { background:linear-gradient(135deg,#16a34a,#087b35); border-color:#087b35; color:#fff !important; }
.contact-link.kakao { background:linear-gradient(135deg,#ffe34d,#ffd21a); border-color:#efc400; color:#261e00 !important; }
.contact-link.sms { background:linear-gradient(135deg,#8b35d8,#6421b4); border-color:#6421b4; color:#fff !important; }
.info-box { background:linear-gradient(90deg,#edf6ff,#f4f9ff); border:1px solid #d7e9fb; border-radius:12px; padding:13px 17px; color:#294a68; font-size:14px; font-weight:700; margin:0 0 12px 0; }
.transparency-strip { display:flex; flex-wrap:wrap; align-items:stretch; gap:8px; padding:11px 13px; margin:0 0 18px; border:1px solid #cfe3d4; border-radius:12px; background:linear-gradient(100deg,#f2faf4,#f5f9ff); color:#243746; }
.transparency-item { flex:1 1 145px; min-width:0; display:flex; flex-direction:column; gap:3px; }
.transparency-label { color:#607080; font-size:11px; font-weight:750; }
.transparency-value { color:#183b2a; font-size:14px; font-weight:900; overflow-wrap:anywhere; }
.transparency-status { align-self:center; padding:6px 10px; border-radius:999px; background:#e2f4e7; color:#176536; border:1px solid #b9dfc4; font-size:12px; font-weight:900; white-space:nowrap; }
.transparency-status.warn { background:#fff5df; color:#8a5a0a; border-color:#f0d69a; }
.transparency-status.error { background:#fff0f0; color:#a52a2a; border-color:#efc0c0; }
.price-disclaimer { background:linear-gradient(105deg,#f1f8f3,#f7fbff); border:1px solid #cfe3d4; border-radius:17px; padding:17px 20px 15px; margin:4px 0 14px; color:#18212b; box-shadow:0 3px 10px rgba(24,90,38,.05); }
.price-disclaimer-head { display:flex; align-items:center; gap:11px; font-size:clamp(20px,2.4vw,29px); line-height:1.25; font-weight:950; letter-spacing:-.7px; margin-bottom:8px; }
.price-disclaimer-head .alert-mark { display:inline-flex; align-items:center; justify-content:center; width:38px; height:38px; flex:0 0 38px; border-radius:50%; background:#21834a; color:#fff; font-size:22px; }
.price-disclaimer-head .highlight { color:#176536; }
.price-disclaimer-line { color:#263445; font-size:14px; line-height:1.65; font-weight:700; margin:3px 0; }
.price-disclaimer-action { display:block; width:fit-content; max-width:100%; margin:11px auto 0; padding:9px 18px; border-radius:999px; background:#e2f1e6; color:#174f2b; border:1px solid #c2dfca; font-size:15px; font-weight:900; text-align:center; }
.market-reference-badge { display:inline-block; margin-bottom:4px; padding:3px 8px; border-radius:999px; background:#e8f2ff; border:1px solid #c6ddff; color:#174f91; font-size:10px; font-weight:900; line-height:1.2; white-space:nowrap; }
@media (max-width:700px) {
 .market-hero { align-items:flex-start; gap:8px; padding:0 0 12px 0; }
 .market-brand { gap:8px; } .market-brand-icon { width:43px; height:43px; flex-basis:43px; border-radius:12px; font-size:27px; }
 .market-title { font-size:24px; letter-spacing:-.8px; } .market-tagline { font-size:12px; margin-top:3px; }
 .market-date { padding:7px 9px; border-radius:11px; } .market-date-main { font-size:14px; } .market-date-sub { font-size:10px; }
 .contact-bar { gap:7px; margin-bottom:12px; }
 .contact-link { min-height:62px; border-radius:11px; font-size:13px; gap:4px; flex-direction:column; line-height:1.25; text-align:center; padding:6px 3px; }
 .contact-link span { font-size:.9em !important; }
 .info-box { font-size:12px; padding:10px 12px; margin-bottom:16px; line-height:1.5; }
 .price-disclaimer { padding:13px 12px 12px; border-radius:13px; margin:2px 0 12px; }
 .transparency-strip { gap:7px; padding:9px; margin-bottom:14px; }
 .transparency-item { flex-basis:calc(50% - 7px); }
 .transparency-value { font-size:12px; }
 .transparency-status { font-size:11px; }
 .price-disclaimer-head { font-size:19px; gap:8px; margin-bottom:7px; }
 .price-disclaimer-head .alert-mark { width:31px; height:31px; flex-basis:31px; font-size:18px; }
 .price-disclaimer-line { font-size:12px; line-height:1.55; }
 .price-disclaimer-action { font-size:12px; padding:8px 11px; margin-top:9px; }
 .market-reference-badge { font-size:9px; padding:3px 6px; }
}
@media (max-width:390px) {
  .market-title { font-size:22px; }
  .market-date-main { font-size:13px; }
  .contact-link { font-size:12px; }
  .mobile-produce-name { font-size:17px; }
  .mobile-produce-price { font-size:17px; }
  .mobile-produce-pricebox { min-width:80px; }
}
@media (min-width: 769px) {
}
/* 모바일: 글자가 표시되는 텍스트 요소만 명도 보정. 버튼·입력창·배경·레이아웃은 제외 */
@media (max-width: 768px) {
  .st-key-search_category_section [data-testid="stMarkdownContainer"] p,
  .st-key-purchase_section [data-testid="stMarkdownContainer"] p,
  .st-key-market_section [data-testid="stMarkdownContainer"] p,
  .st-key-produce_section [data-testid="stMarkdownContainer"] p,
  .st-key-purchase_section [data-testid="stMarkdownContainer"] h1,
  .st-key-market_section [data-testid="stMarkdownContainer"] h1,
  .st-key-produce_section [data-testid="stMarkdownContainer"] h1,
  .st-key-purchase_section [data-testid="stMarkdownContainer"] h2,
  .st-key-market_section [data-testid="stMarkdownContainer"] h2,
  .st-key-produce_section [data-testid="stMarkdownContainer"] h2,
  .st-key-purchase_section [data-testid="stMarkdownContainer"] h3,
  .st-key-market_section [data-testid="stMarkdownContainer"] h3,
  .st-key-produce_section [data-testid="stMarkdownContainer"] h3,
  .st-key-purchase_section .section-title,
  .st-key-market_section .section-title,
  .st-key-produce_section .section-title {
    color: #17212b !important;
    -webkit-text-fill-color: #17212b !important;
  }

  .st-key-search_category_section .section-sub,
  .st-key-search_category_section [data-testid="stCaptionContainer"],
  .st-key-purchase_section .section-sub,
  .st-key-market_section .section-sub,
  .st-key-produce_section .section-sub,
  .st-key-purchase_section [data-testid="stCaptionContainer"],
  .st-key-market_section [data-testid="stCaptionContainer"],
  .st-key-produce_section [data-testid="stCaptionContainer"],
  .st-key-purchase_section [data-testid="stMetricLabel"],
  .st-key-market_section [data-testid="stMetricLabel"],
  .st-key-produce_section [data-testid="stMetricLabel"],
  .st-key-purchase_section [data-testid="stMetricValue"],
  .st-key-market_section [data-testid="stMetricValue"],
  .st-key-produce_section [data-testid="stMetricValue"],
  .st-key-purchase_section [data-testid="stMetricDelta"],
  .st-key-market_section [data-testid="stMetricDelta"],
  .st-key-produce_section [data-testid="stMetricDelta"] {
    color: #263445 !important;
    -webkit-text-fill-color: #263445 !important;
  }
}
/* PC 전용 버튼 가독성 보정: 모바일 스타일에는 영향 없음 */
@media (min-width: 769px) {
  /* 카테고리 비선택 버튼은 어두운 글씨, 선택된 강조 버튼은 기존 흰 글씨 유지 */
  .st-key-search_category_section .st-key-category_button_group div[data-testid="stButton"] button:not([kind="primary"]),
  .st-key-search_category_section .st-key-category_button_group div[data-testid="stButton"] button:not([kind="primary"]) p,
  .st-key-search_category_section .st-key-category_button_group div[data-testid="stButton"] button:not([kind="primary"]) span,
  .st-key-produce_section div[data-testid="stButton"] button:not([kind="primary"]),
  .st-key-produce_section div[data-testid="stButton"] button:not([kind="primary"]) p,
  .st-key-produce_section div[data-testid="stButton"] button:not([kind="primary"]) span,
  .st-key-produce_section div[data-testid="stFormSubmitButton"] button,
  .st-key-produce_section div[data-testid="stFormSubmitButton"] button p,
  .st-key-produce_section div[data-testid="stFormSubmitButton"] button span {
    color: #263445 !important;
    -webkit-text-fill-color: #263445 !important;
  }
}

</style>""", unsafe_allow_html=True)

# 라이트 모드 가독성 보정: 카테고리·상품카드·주문 버튼의 경계를 분명하게 표시합니다.
# 다크 모드는 기존 테마 색상과 디자인을 그대로 유지합니다.
_current_theme_type = getattr(getattr(st.context, "theme", None), "type", None)
if _current_theme_type == "light":
    st.markdown(
        """
        <style>
        /* 라이트 모드에서는 주요 품목 영역의 경계를 한 단계 선명하게 */
        .st-key-search_category_section { border:2px solid #d2dae3 !important; box-shadow:0 4px 14px rgba(15,23,42,.07) !important; }
        .st-key-produce_section {
          border: 2px solid #d2dae3 !important;
          box-shadow: 0 5px 18px rgba(15, 23, 42, .07) !important;
        }
        .st-key-produce_section .mobile-produce-card {
          border: 0 !important;
          box-shadow: none !important;
        }

        /* 카테고리 전체를 연한 패널로 묶어 각 버튼의 구분을 쉽게 합니다. */
        .st-key-search_category_section .st-key-mobile_category_tabs,
        .st-key-search_category_section .st-key-category_button_group {
          background: #f7f9fc !important;
          border: 1.5px solid #d1dae4 !important;
          border-radius: 14px !important;
          padding: 10px !important;
          margin: 8px 0 12px !important;
        }

        /* 선택되지 않은 카테고리: 어두운 글씨 + 분명한 테두리 + 밝은 배경 */
        .st-key-search_category_section .st-key-mobile_category_tabs div[data-testid="stButton"] button:not([kind="primary"]),
        .st-key-search_category_section .st-key-category_button_group div[data-testid="stButton"] button:not([kind="primary"]) {
          background: #ffffff !important;
          border: 2px solid #8997a7 !important;
          border-radius: 11px !important;
          color: #263445 !important;
          -webkit-text-fill-color: #263445 !important;
          box-shadow: 0 2px 0 rgba(38, 52, 69, .08) !important;
          font-weight: 850 !important;
        }
        .st-key-search_category_section .st-key-mobile_category_tabs div[data-testid="stButton"] button:not([kind="primary"]) p,
        .st-key-search_category_section .st-key-mobile_category_tabs div[data-testid="stButton"] button:not([kind="primary"]) div,
        .st-key-search_category_section .st-key-mobile_category_tabs div[data-testid="stButton"] button:not([kind="primary"]) span,
        .st-key-search_category_section .st-key-category_button_group div[data-testid="stButton"] button:not([kind="primary"]) p,
        .st-key-search_category_section .st-key-category_button_group div[data-testid="stButton"] button:not([kind="primary"]) div,
        .st-key-search_category_section .st-key-category_button_group div[data-testid="stButton"] button:not([kind="primary"]) span {
          color: #263445 !important;
          -webkit-text-fill-color: #263445 !important;
          font-weight: 850 !important;
        }

        /* 선택된 카테고리: 기존 붉은 강조를 더 선명하게 */
        .st-key-search_category_section .st-key-mobile_category_tabs div[data-testid="stButton"] button[kind="primary"],
        .st-key-search_category_section .st-key-category_button_group div[data-testid="stButton"] button[kind="primary"] {
          background: #c9364e !important;
          border: 2px solid #a9233b !important;
          border-radius: 11px !important;
          color: #ffffff !important;
          -webkit-text-fill-color: #ffffff !important;
          box-shadow: 0 2px 0 rgba(91, 20, 34, .18) !important;
          font-weight: 900 !important;
        }
        .st-key-search_category_section .st-key-mobile_category_tabs div[data-testid="stButton"] button[kind="primary"] p,
        .st-key-search_category_section .st-key-mobile_category_tabs div[data-testid="stButton"] button[kind="primary"] div,
        .st-key-search_category_section .st-key-mobile_category_tabs div[data-testid="stButton"] button[kind="primary"] span,
        .st-key-search_category_section .st-key-category_button_group div[data-testid="stButton"] button[kind="primary"] p,
        .st-key-search_category_section .st-key-category_button_group div[data-testid="stButton"] button[kind="primary"] div,
        .st-key-search_category_section .st-key-category_button_group div[data-testid="stButton"] button[kind="primary"] span {
          color: #ffffff !important;
          -webkit-text-fill-color: #ffffff !important;
          font-weight: 900 !important;
        }

        /* 상품별 장바구니/상세 버튼도 얇은 테두리 대신 확실한 버튼 형태로 */
        .st-key-produce_section [class*="st-key-product_actions_"] div[data-testid="stButton"] button {
          background: #f8fafc !important;
          border: 2px solid #9aa7b5 !important;
          border-radius: 10px !important;
          color: #263445 !important;
          -webkit-text-fill-color: #263445 !important;
          box-shadow: 0 2px 0 rgba(38, 52, 69, .08) !important;
          font-weight: 850 !important;
        }
        .st-key-produce_section [class*="st-key-product_actions_"] div[data-testid="stButton"] button p,
        .st-key-produce_section [class*="st-key-product_actions_"] div[data-testid="stButton"] button span {
          color: #263445 !important;
          -webkit-text-fill-color: #263445 !important;
          font-weight: 850 !important;
        }

        /* 키보드/터치 포커스도 분명하게 표시 */
        .st-key-search_category_section .st-key-mobile_category_tabs button:focus-visible,
        .st-key-search_category_section .st-key-category_button_group button:focus-visible,
        .st-key-produce_section [class*="st-key-product_actions_"] button:focus-visible {
          outline: 3px solid #2563eb !important;
          outline-offset: 2px !important;
        }

        @media (max-width: 768px) {
          .st-key-search_category_section .st-key-mobile_category_tabs div[data-testid="stButton"] button {
            min-height: 58px !important;
            border-width: 2px !important;
            font-size: 15px !important;
          }
          .st-key-search_category_section .st-key-mobile_category_tabs div[data-testid="stButton"] button p,
          .st-key-search_category_section .st-key-mobile_category_tabs div[data-testid="stButton"] button span {
            font-size: 15px !important;
            line-height: 1.15 !important;
          }
          .st-key-produce_section .mobile-produce-card {
            border-width: 2px !important;
            border-radius: 14px !important;
          }
          .st-key-produce_section [class*="st-key-product_actions_"] div[data-testid="stButton"] button {
            min-height: 46px !important;
            border-width: 2px !important;
            font-size: 14px !important;
          }
        }

        @media (min-width: 769px) {
          .st-key-search_category_section .st-key-category_button_group div[data-testid="stButton"] button {
            min-height: 46px !important;
            border-width: 2px !important;
            font-size: 16px !important;
          }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

# ============================================================
# 오늘장 3개 페이지 내비게이션
# ============================================================
if "site_page" not in st.session_state:
    st.session_state.site_page = "brand"

st.markdown("""
<style>
.todayjang-nav {display:flex; gap:10px; margin:8px 0 22px; padding:9px; border:1px solid #dce8df; border-radius:16px; background:#f6faf7;}
.todayjang-hero {padding:clamp(26px,5vw,58px); border-radius:24px; background:linear-gradient(125deg,#123e2b 0%,#176b43 58%,#2b9560 100%); color:#fff; margin:8px 0 22px;}
.todayjang-kicker {font-size:13px; font-weight:900; letter-spacing:2px; color:#c5efd4; margin-bottom:12px;}
.todayjang-hero h1 {font-size:clamp(34px,6vw,58px); line-height:1.12; font-weight:950; color:#fff; margin:0 0 18px;}
.todayjang-hero p {font-size:clamp(16px,2vw,20px); line-height:1.7; color:#effaf2; max-width:820px; margin:0;}
.todayjang-section {padding:22px; border:1px solid #e2e9e4; border-radius:18px; background:#fff; margin:12px 0;}
.todayjang-section h3 {color:#173d2a; font-size:21px; font-weight:900; margin:0 0 10px;}
.todayjang-section p {color:#475569; line-height:1.7; margin:0;}
.todayjang-benefit {padding:18px; border-radius:15px; background:#f0f7f2; border:1px solid #dcebe0; min-height:138px;}
.todayjang-benefit b {display:block; color:#176b43; font-size:18px; margin-bottom:8px;}
.todayjang-step {padding:18px; border:1px solid #dfe8e2; border-radius:16px; background:#fff; margin:10px 0;}
.todayjang-step strong {color:#176b43; font-size:18px;}
@media(max-width:700px){.todayjang-nav{gap:5px;padding:6px}.todayjang-section{padding:17px}.todayjang-benefit{min-height:0}}
</style>
""", unsafe_allow_html=True)

_render_site_nav()

_apply_tj_design()
# 단골 식당 로그인은 모든 손님 화면 맨 위(메뉴 바로 아래)에서 찾을 수 있게 둡니다.
if not ADMIN_MODE:
    render_regular_login("top_login", with_orders=False)

def _home_board_html():
    """첫 화면 시세판: 실제 가락시장 최근 경매 시세로 대표 품목 몇 개만 보여줍니다."""
    prefixes = ["오이", "애호박", "가지", "대파", "양파", "시금치", "깐쪽파"]
    try:
        names = [str(x.get("name", "")) for x in load_catalog()
                 if x.get("active", True) and x.get("price_mode", "market") == "market"]
    except Exception:
        return ""
    rows, latest = "", None
    used = 0
    for prefix in prefixes:
        if used >= 5:
            break
        # 소분·절임용·누드(직접 가격) 품목은 제외하고, 이름에 품목명이 들어 있는 것 중 시세가 있는 첫 품목을 씁니다.
        _cands = [n for n in names if prefix in n and not any(x in n for x in ("지오이", "장아찌", "소분", "누드", "고구마", "깐양", "단호박", "수입"))]
        _cands.sort(key=lambda n: (0 if re.sub(r"\s*[\(/].*$", "", n).strip() == prefix else 1 if n.startswith(prefix) else 2, 0 if ("(특" in n or "큰사이즈" in n) else 1))
        name = rep = info = None
        for _cand in _cands:
            try:
                _rep = choose_representative_spec(_cand)
                _info = get_price_info(_cand, _rep["grade"], _rep["unit"]) if _rep else None
            except Exception:
                _rep = _info = None
            if _info and _info.get("current_price"):
                name, rep, info = _cand, _rep, _info
                break
        if not name:
            continue
        change = info.get("previous_change")
        if change is None or abs(change) < 0.05:
            ctext, cclass = "보합", "flat"
        elif change > 0:
            ctext, cclass = f"▲ {abs(change):.1f}%", "up"
        else:
            ctext, cclass = f"▼ {abs(change):.1f}%", "down"
        title = prefix + (" (수입)" if "수입" in name else "")
        spec = " · ".join(x for x in [str(rep.get("display_unit") or rep.get("unit", "")).strip(), str(rep.get("grade", "")).strip()] if x)
        date = info.get("date")
        latest = date if (latest is None or date > latest) else latest
        rows += (
            f'<div class="tj-board-row"><div><span class="n">{title}</span><span class="u">{spec}</span></div>'
            f'<div class="r"><span class="p">{format_price(info["current_price"])}</span>'
            f'<span class="c {cclass}">{ctext}</span></div></div>'
        )
        used += 1
    if not rows:
        return ""
    when = latest.strftime("%m.%d") if latest is not None else ""
    return (
        '<div class="tj-board"><div class="tj-board-head"><b>오늘의 시세판</b>'
        f'<span>가락시장 {when} 경락 기준</span></div>{rows}'
        '<p class="tj-board-foot">참고 시세입니다. 실제 공급가는 품목·수량·받는 방법에 따라 견적으로 안내해 드려요.</p></div>'
    )


def _home_sale_html():
    """첫 화면 '오늘의 세일상품': 카테고리 '오늘의 세일상품'에 등록된 활성 품목을 보여줍니다."""
    import html as _html
    try:
        items = [x for x in load_catalog() if x.get("active", True) and x.get("category") == SALE_CATEGORY]
    except Exception:
        items = []
    rows = ""
    for it in items:
        name = str(it.get("name", ""))
        price_text, spec = "가격 문의", ""
        try:
            if it.get("price_mode") == "manual":
                _m = get_manual_current_price(name)
                if _m and price_to_int(_m.get("price")) is not None:
                    price_text = format_price(price_to_int(_m.get("price")))
                    spec = str(it.get("unit") or _m.get("unit") or "").strip()
            else:
                _rep = choose_representative_spec(name)
                _info = get_price_info(name, _rep["grade"], _rep["unit"]) if _rep else None
                if _info and _info.get("current_price"):
                    price_text = format_price(_info["current_price"])
                    spec = " · ".join(x for x in [str(_rep.get("display_unit") or _rep.get("unit", "")).strip(), str(_rep.get("grade", "")).strip()] if x)
        except Exception:
            pass
        rows += (
            f'<div class="tj-board-row"><div><span class="n">{_html.escape(name)}</span><span class="u">{_html.escape(spec)}</span></div>'
            f'<div class="r"><span class="p">{_html.escape(price_text)}</span></div></div>'
        )
    if not rows:
        rows = '<div class="tj-board-row"><div><span class="n">오늘의 세일상품을 준비하고 있어요</span><span class="u">곧 특별한 가격의 품목으로 찾아올게요.</span></div></div>'
    return (
        '<div class="tj-board"><div class="tj-board-head"><b>오늘의 세일상품</b><span>햇살팜 특가</span></div>'
        f'{rows}</div>'
    )


if st.session_state.site_page == "brand":
    st.markdown(
        '<h1 class="tj-home-h1">좋은 식재료,<br>더 나은 오늘.</h1>'
        '<p class="tj-home-sub">식당의 장보기를 더 쉽고, 더 똑똑하게.<br><b>남촌 농산물도매시장 직접 픽업 또는 배송</b></p>'
        '<div class="tj-slogan-bar"><div class="tj-banner"><img alt="" src="data:image/svg+xml;base64,' + _TJ_LOGO_B64 + '"><div><b>오늘장</b><span>함께 웃는 거래, 숨김없는 시세.</span></div></div></div>'
        + _home_sale_html(),
        unsafe_allow_html=True,
    )
    if st.button("오늘장 시작하기", key="brand_to_market", type="primary", use_container_width=True):
        st.session_state.site_page = "market"; st.rerun()
    st.link_button("카카오톡으로 주문 문의", KAKAO_CHANNEL_URL, use_container_width=True)
    st.markdown(
        '<div class="tj-home-strip">' + _produce_strip() + '</div>'
        """
    <div class="tj-points">
    <div class="tj-point"><b>시세는 투명하게</b><span>가격은 가락시장 경매 시세를 참고해 견적으로 안내해 드려요.</span></div>
    <div class="tj-point"><b>구매는 간편하게</b><span>필요한 품목을 담고 견적을 요청하세요.</span></div>
    <div class="tj-point"><b>받는 방법은 직접 선택</b><span>남촌 농산물도매시장에서 직접 픽업하거나, 협의 후 배송받을 수 있어요. 배송비는 별도입니다.</span></div>
    </div>
    <div class="tj-ticket"><div class="tj-ticket-t">받는 방법 안내</div>
      <div class="row"><span class="k">픽업 장소</span><span class="d"></span><span class="v">남촌 농산물도매시장</span></div>
      <div class="row"><span class="k">픽업 시간</span><span class="d"></span><span class="v">오전 8시 이후</span></div>
      <div class="row"><span class="k">배송</span><span class="d"></span><span class="v">협의 후 진행 (배송비 별도)</span></div>
    </div>
    """,
        unsafe_allow_html=True,
    )
    st.stop()
if st.session_state.site_page == "order":
    st.markdown('<div class="todayjang-hero tj-hero-sm"><div class="tj-banner"><img alt="" src="data:image/svg+xml;base64,' + _TJ_LOGO_B64 + '"><div><b>오늘장</b><span>함께 웃는 거래, 숨김없는 시세.</span></div></div>' + """
    <h1>필요한 농산물을 담고<br>견적을 확인하세요.</h1>
    <p>품목을 선택해 견적을 요청하면 주문 내용을 확인하고 상담을 이어갈 수 있습니다.</p>
    <p class="tj-banner-sub">식당과 시장이 함께 좋아지는 거래를 만들고, 가락시장 경매 시세를 투명하게 보여드립니다.</p></div>
    <div class="tj-step"><span class="tj-n">1</span><div><b>품목 찾기</b><p>농산물 시세에서 카테고리나 검색으로 필요한 품목을 찾습니다.</p></div></div>
    <div class="tj-step"><span class="tj-n">2</span><div><b>장바구니에 담기</b><p>품목과 규격을 확인해 담습니다. 여러 품목을 한 번에 모아 요청할 수 있어요.</p></div></div>
    <div class="tj-step"><span class="tj-n">3</span><div><b>견적 요청하기</b><p>장바구니에서 주문 정보를 입력해 요청하면, 품목·수량·받는 방법에 따라 최종 공급가격을 안내해 드립니다.</p></div></div>
    <div class="tj-step"><span class="tj-n">4</span><div><b>견적 확인과 상담</b><p>접수 후 안내되는 견적을 확인하고, 궁금한 점은 카카오톡으로 문의해 주세요.</p></div></div>
    <div class="tj-notice"><b>주문 전에 확인해 주세요</b><p>홈페이지의 가락시장 가격은 참고 시세입니다. 실제 공급가격과 주문 가능 여부는 품목, 규격, 품질, 수량, 받는 방법(픽업·배송)을 확인한 뒤 확정됩니다.</p></div>
    """, unsafe_allow_html=True)
    if st.session_state.get("regular_customer"):
        render_regular_login("order_login", with_orders=True, with_history=True, show_status=False)
    if st.session_state.get("regular_notice"):
        st.success(st.session_state.pop("regular_notice"))
    st.markdown("### 이미 요청한 견적 확인")
    st.caption("로그인하지 않았다면 견적을 요청할 때 입력한 휴대전화 번호만 입력하면, 지금까지 요청한 견적과 담당자 회신을 한 번에 볼 수 있습니다." if not st.session_state.get("regular_customer") else "지금까지 요청한 견적과 담당자 회신을 한 번에 볼 수 있습니다.")
    _logged_in_customer = st.session_state.get("regular_customer")
    if _logged_in_customer:
        # 로그인한 단골은 번호를 다시 입력하지 않고 바로 내 견적을 봅니다.
        st.caption(f"{_logged_in_customer.get('company_name', '')} 로그인 번호로 요청한 견적입니다.")
        _lookup_phone = str(_logged_in_customer.get("phone", ""))
        _lookup_submit = True
    else:
        with st.form("customer_quote_lookup_form"):
            _lookup_phone = st.text_input("요청한 휴대전화 번호", placeholder="010-0000-0000").strip()
            _lookup_submit = st.form_submit_button("내 견적 확인하기", type="primary", use_container_width=True)
    if _lookup_submit:
        _lookup_digits = re.sub(r"\D", "", _lookup_phone)
        # 번호를 하나씩 바꿔 가며 남의 견적을 훑어보는 것을 막기 위해 한 접속에서 짧은 시간에 조회할 수 있는 횟수를 제한합니다.
        _now_ts = dt.datetime.now().timestamp()
        _lookup_log = [t for t in st.session_state.get("quote_lookup_log", []) if _now_ts - t < 600]
        if not re.fullmatch(r"01[016789]\d{7,8}", _lookup_digits):
            st.warning("올바른 휴대전화 번호를 입력해 주세요.")
        elif len(_lookup_log) >= 8 and not _logged_in_customer:
            st.warning("조회를 너무 많이 하셨습니다. 10분 뒤에 다시 시도하거나 카카오톡으로 문의해 주세요.")
        else:
            _lookup_log.append(_now_ts)
            st.session_state.quote_lookup_log = _lookup_log
            _lookup_formatted_phone = (
                f"{_lookup_digits[:3]}-{_lookup_digits[3:7]}-{_lookup_digits[7:]}"
                if len(_lookup_digits) == 11
                else f"{_lookup_digits[:3]}-{_lookup_digits[3:6]}-{_lookup_digits[6:]}"
            )
            try:
                _customer_quote_rows = supabase_request(
                    "GET",
                    "quote_requests",
                    params={
                        "select": "quote_code,company_name,delivery_date,items,status,quote_total,quote_message,quote_prepared_at,created_at",
                        "phone": f"eq.{_lookup_formatted_phone}",
                        "order": "created_at.desc",
                        "limit": "20",
                    },
                )
                if not _customer_quote_rows:
                    st.info("이 번호로 요청한 견적을 찾지 못했습니다. 요청할 때 입력한 번호가 맞는지 확인해 주세요.")
                else:
                    _status_names = {
                        "new": "신규 접수",
                        "reviewing": "담당자 확인 중",
                        "quoted": "견적 회신 완료",
                        "completed": "완료",
                        "cancelled": "취소",
                    }
                    st.success(f"요청한 견적 {len(_customer_quote_rows)}건")
                    for _qi, _customer_quote in enumerate(_customer_quote_rows):
                        _q_status = _status_names.get(str(_customer_quote.get("status", "new")), "진행 상태 확인 중")
                        _q_day = str(_customer_quote.get("created_at", ""))[:10].replace("-", ".")
                        _q_items = _customer_quote.get("items") or []
                        _q_first = str(_q_items[0].get("item", "")) if _q_items else "품목 없음"
                        _q_summary = _q_first + (f" 외 {len(_q_items) - 1}건" if len(_q_items) > 1 else "")
                        with st.expander(f"{_q_day} · {_q_summary} · {_q_status}", expanded=(_qi == 0)):
                            st.markdown(f"**상태:** {_q_status}")
                            st.markdown(f"**상호명:** {_customer_quote.get('company_name', '')}")
                            st.caption(f"접수번호 {_customer_quote.get('quote_code', '')}")
                            if _customer_quote.get("delivery_date"):
                                st.markdown(f"**희망 수령일:** {str(_customer_quote.get('delivery_date')).replace('-', '.')}")
                            if _customer_quote.get("quote_total") is not None:
                                st.metric("견적 합계", format_price(_customer_quote.get("quote_total")))
                            if _customer_quote.get("quote_message"):
                                st.markdown("#### 담당자 안내")
                                st.write(_customer_quote.get("quote_message"))
                            if _q_items:
                                st.markdown("#### 요청 품목")
                                _quote_display_rows = []
                                for _requested_item in _q_items:
                                    _quote_display_rows.append({
                                        "품목": _requested_item.get("item", ""),
                                        "등급 / 규격": " · ".join(x for x in [
                                            _requested_item.get("grade", ""),
                                            _requested_item.get("unit", ""),
                                        ] if x),
                                        "수량": _requested_item.get("quantity", ""),
                                    })
                                st.dataframe(pd.DataFrame(_quote_display_rows), use_container_width=True, hide_index=True)
                            if _customer_quote.get("quote_prepared_at"):
                                st.caption(f"견적 작성 시각: {str(_customer_quote.get('quote_prepared_at'))[:16].replace('T', ' ')}")
            except Exception:
                st.error("견적 정보를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")
    if KAKAO_CHANNEL_URL:
        st.markdown(f'<a href="{KAKAO_CHANNEL_URL}" target="_blank" rel="noopener" style="display:block;text-align:center;padding:14px;border-radius:12px;background:#fee500;color:#222;font-weight:900;text-decoration:none;margin:12px 0">💬 카카오톡으로 주문 문의하기</a>', unsafe_allow_html=True)
    if st.button("품목을 선택하고 견적 요청하기 →", key="order_to_market", type="primary", use_container_width=True):
        st.session_state.site_page = "market"
        st.rerun()
    st.stop()

if KAKAO_CHANNEL_URL:
    kakao_html = f'<a class="contact-link kakao" href="{KAKAO_CHANNEL_URL}" target="_blank" rel="noopener">💬 카카오톡 문의</a>'
else:
    kakao_html = '<span class="contact-link kakao">💬 카카오톡 문의</span>'

# 시세 페이지: 카테고리를 최우선으로 배치하고 검색을 바로 연결
if "home_search_query" not in st.session_state: st.session_state.home_search_query = ""
if "home_search_input" not in st.session_state: st.session_state.home_search_input = st.session_state.home_search_query
catalog_items = [x for x in load_catalog() if x.get("active", True)]
catalog_by_name = {x.get("name", ""): x for x in catalog_items if x.get("name")}
manual_names = [x.get("name", "") for x in catalog_items if x.get("name") and x.get("price_mode") == "manual"]
display_items = list(dict.fromkeys([x.get("name", "") for x in catalog_items if x.get("name")]))
if "home_category_filter" not in st.session_state: st.session_state.home_category_filter = "전체"
with st.container(key="home_category_nav"):
    st.markdown('<div class="home-category-nav-head"><span class="home-category-nav-title">🥬 품목 카테고리</span><span class="home-category-nav-hint">원하는 품목군을 선택하세요</span></div>', unsafe_allow_html=True)
    def _clear_home_search():
        # 카테고리를 새로 누르면 입력해 둔 품목명을 지워 해당 카테고리가 모두 보이게 합니다.
        st.session_state.home_search_input = ""
        st.session_state.home_search_query = ""

    category_filter = st.radio("품목 카테고리", CATEGORY_OPTIONS, key="home_category_filter", horizontal=True, label_visibility="collapsed", on_change=_clear_home_search)
    with st.container(key="home_search_row"):
        with st.form("home_search_form", border=False, clear_on_submit=False):
            _sc1, _sc2 = st.columns([3, 1], gap="small", vertical_alignment="bottom")
            with _sc1:
                search_input = st.text_input("품목 검색", key="home_search_input", placeholder="🔎 품목명 입력", label_visibility="collapsed")
            with _sc2:
                st.form_submit_button("검색", type="primary", use_container_width=True)
    st.session_state.home_search_query = (search_input or "").strip()
    search_text = st.session_state.home_search_query
st.markdown('<div class="home-category-fixed-spacer" aria-hidden="true"></div>', unsafe_allow_html=True)
if category_filter != "전체":
    display_items = [item for item in display_items if (catalog_by_name.get(item, {}).get("category") or CATEGORY_MAP.get(item, "기타")) == category_filter]
if search_text:
    keyword = clean_text(search_text)
    filtered_items = []
    for item in display_items:
        searchable_names = [item, *ITEM_ALIASES.get(item, [])]
        if any(keyword in clean_text(name) for name in searchable_names): filtered_items.append(item)
    display_items = filtered_items
st.caption(f"표시 품목 {len(display_items):,}개")
if not display_items: st.info("조건에 맞는 품목이 없습니다. 검색어를 바꾸거나 다른 카테고리를 선택해 주세요.")

# ============================================================
# 시장 한눈에 보기
# ============================================================

with st.container(key="market_section"):
    st.markdown(
        '<div class="market-section-heading"><div class="section-title">📊 오늘 시장 한눈에 보기</div>'
        '<div class="market-auction-badge">가락시장 경매 기준</div></div>',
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
                "spec": f'{representative["grade"]} · {representative.get("display_unit", representative["unit"])}',
                "auction_date": info["date"].strftime("%Y.%m.%d"),
            }
        )

    if summary_rows:
        summary_df = pd.DataFrame(summary_rows)

        def _render_market_ranking(title, ranked_df, direction):
            _rows_html = []
            for _rank, (_, _row) in enumerate(ranked_df.head(3).iterrows(), start=1):
                _item = str(_row["item"]).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                _spec = str(_row["spec"]).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                _date = str(_row["auction_date"]).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                _change = f"{_row['change']:+.1f}%" if pd.notna(_row["change"]) else "변동 정보 없음"
                _price = format_price(_row["price"]) if pd.notna(_row["price"]) else "-"
                _rows_html.append(
                    f'<div class="market-rank-row">'
                    f'<div class="market-rank-number">{_rank}</div>'
                    f'<div class="market-rank-info"><div class="market-rank-name">{_item}</div>'
                    f'<div class="market-rank-meta">{_spec} · 경매일 {_date}</div></div>'
                    f'<div class="market-rank-value"><div class="market-rank-change">{_change}</div>'
                    f'<div class="market-rank-price">{_price}</div></div></div>'
                )
            if not _rows_html:
                _rows_html.append('<div class="market-rank-empty">비교 가능한 품목이 없습니다.</div>')
            _panel_class = "up" if direction == "up" else "down"
            st.markdown(
                f'<div class="market-rank-panel {_panel_class}">'
                f'<div class="market-rank-title">{title}</div>'
                f'{"".join(_rows_html)}</div>',
                unsafe_allow_html=True,
            )

        _up_df = summary_df[summary_df["change"].notna()].sort_values("change", ascending=False).head(3)
        _down_df = summary_df[summary_df["change"].notna()].sort_values("change", ascending=True).head(3)
        _rank_cols = st.columns(2, gap="large")
        with _rank_cols[0]:
            _render_market_ranking("📈 가장 많이 오른 품목 BEST 1·2·3", _up_df, "up")
        with _rank_cols[1]:
            _render_market_ranking("📉 가장 많이 내린 품목 BEST 1·2·3", _down_df, "down")


# ============================================================
# 주요 농산물
# ============================================================

with st.container(key="produce_section"):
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

    # ============================================================
    # 품목별 이상 가격 / 데이터 지연 사전 점검
    # ============================================================

    price_quality_alerts = []
    _home_representative_by_item = {}
    _home_price_info_by_item = {}
    for _check_item in display_items:
        _check_custom = catalog_by_name.get(_check_item)
        # 직접 판매가격만 쓰는 품목은 시장 가격 조회에서 제외합니다.
        if _check_custom and _check_custom.get("price_mode") == "manual":
            _home_representative_by_item[_check_item] = None
            _home_price_info_by_item[_check_item] = None
            continue
        _check_rep = choose_representative_spec(_check_item)
        _home_representative_by_item[_check_item] = _check_rep
        if not _check_rep:
            _home_price_info_by_item[_check_item] = None
            continue
        _check_info = get_price_info(_check_item, _check_rep["grade"], _check_rep["unit"])
        _home_price_info_by_item[_check_item] = _check_info
        if not _check_info:
            continue
        _lag_days = max(0, (latest_auction_date.date() - _check_info["date"].date()).days)
        if _check_info.get("anomaly"):
            price_quality_alerts.append({"item": _check_item, "kind": "anomaly", "message": _check_info.get("anomaly_reason", "가격 변동 확인 필요"), "date": _check_info["date"].strftime("%Y-%m-%d")})
        if _lag_days >= 3:
            price_quality_alerts.append({"item": _check_item, "kind": "stale", "message": f"최신 전체 경매일보다 {_lag_days}일 오래된 데이터", "date": _check_info["date"].strftime("%Y-%m-%d")})

    # 이상 변동·데이터 지연은 품목 카드에서 개별 표시하므로 상단 알림 영역은 생략합니다.

    # 직접관리 가격 이력은 한 번만 읽고 품목별 최신 가격을 재사용합니다.
    _manual_latest_by_item = {}
    if any(x.get("price_mode") in ("manual", "mixed") for x in catalog_items):
        _manual_rows = load_manual_price_history()
        for _row in _manual_rows:
            _name = _row.get("item", "")
            _price = price_to_int(_row.get("price"))
            if not _name or _price is None:
                continue
            _old = _manual_latest_by_item.get(_name)
            _sort_key = (str(_row.get("effective_date", "")), str(_row.get("saved_at", "")))
            if _old is None or _sort_key >= _old[0]:
                _manual_latest_by_item[_name] = (_sort_key, _row)
    _manual_latest_by_item = {name: pair[1] for name, pair in _manual_latest_by_item.items()}

    # ============================================================
    # PC·태블릿은 한 줄 2개 카드로 출력하고, 모바일은 가독성을 위해 1개씩 출력
    # 전체 보기에서는 상품을 등록 카테고리별로 묶어 섹션 제목을 표시합니다.
    def _garlic_ginger_sort_key(_name):
        """마늘/생강 칸: 깐마늘(대·중·소, 작은 규격 → 큰 규격) → 간마늘 → 파지 → 냉동 → 생강 순서로 정렬합니다."""
        _name = str(_name)
        _kg = re.search(r"\((\d+)\s*kg\)", _name)
        _kg = int(_kg.group(1)) if _kg else 0
        if "깐마늘" in _name:
            _grade = next((i for i, g in enumerate(("(대)", "(중)", "(소)")) if g in _name), 3)
            return (0, _grade, _kg, _name)
        if "냉동" in _name:
            return (3, 0, _kg, _name)
        if "간마늘" in _name:
            return (1, 0 if " A " in _name else 1, _kg, _name)
        if "파지" in _name:
            return (2, 0 if "A급" in _name else 1, _kg, _name)
        if "깐생강" in _name:
            return (4, 0, _kg, _name)
        if "간생강" in _name:
            return (4, 1, _kg, _name)
        if "생강" in _name:
            return (4, 2, _kg, _name)
        return (5, 0, _kg, _name)

    _category_groups = []
    if category_filter == "전체":
        _grouped = {}
        for _item in display_items:
            _cat = str(catalog_by_name.get(_item, {}).get("category") or CATEGORY_MAP.get(_item, "기타"))
            _grouped.setdefault(_cat, []).append(_item)
        _ordered_categories = [c for c in CATEGORY_OPTIONS if c != "전체" and c in _grouped]
        _ordered_categories += [c for c in _grouped if c not in _ordered_categories]
        _category_groups = [(_cat, _grouped[_cat]) for _cat in _ordered_categories]
    else:
        _category_groups = [(category_filter, display_items)] if display_items else []
    _category_groups = [
        (_cat, sorted(_items, key=_garlic_ginger_sort_key) if _cat == "마늘/생강" else _items)
        for _cat, _items in _category_groups
    ]

    # 카테고리 아코디언: 한 번에 한 카테고리만 펼쳐 모바일 스크롤을 줄입니다.
    if "open_home_category" not in st.session_state:
        st.session_state.open_home_category = (
            category_filter if category_filter != "전체" else None
        )
    # 카테고리 필터를 새로 선택했을 때만 해당 카테고리를 펼칩니다.
    if "_previous_home_category_filter" not in st.session_state:
        st.session_state._previous_home_category_filter = category_filter
    elif st.session_state._previous_home_category_filter != category_filter:
        st.session_state.open_home_category = (
            category_filter if category_filter != "전체" else None
        )
        st.session_state._previous_home_category_filter = category_filter

    for _group_category, _group_items in _category_groups:
        _is_category_open = st.session_state.open_home_category == _group_category
        _toggle_label = ("−" if _is_category_open else "+") + f"   {_group_category}   ·   {len(_group_items)}개 품목"
        if st.button(
            _toggle_label,
            key="home_category_toggle_" + re.sub(r"[^0-9A-Za-z가-힣_-]", "_", _group_category),
            type="primary" if _is_category_open else "secondary",
            use_container_width=True,
        ):
            st.session_state.open_home_category = (
                None if _is_category_open else _group_category
            )
            st.rerun()
        if _is_category_open:
            # 모든 화면에서 한 줄에 상품 카드 1개씩 표시해 사진·정보·가격을 넉넉하게 배치
            # 카드들을 한 묶음으로 감싸 카드 사이 간격을 CSS로 좁게 조절합니다.
            with st.container(key="product_list_" + re.sub(r"[^0-9A-Za-z가-힣_-]", "_", _group_category)):
                for item in _group_items:
                    cols = st.columns(1)
                    with cols[0]:
                            custom_item = catalog_by_name.get(item)
                            if custom_item and custom_item.get("price_mode") not in ("manual", "mixed"):
                                custom_item = None
                            _price_mode = custom_item.get("price_mode") if custom_item else "market"
                            _manual_only = _price_mode == "manual"
                            # 위에서 계산한 대표 규격·시장가격을 재사용해 카드별 중복 계산을 막습니다.
                            representative = _home_representative_by_item.get(item)
                            info = _home_price_info_by_item.get(item)
                            current_manual = _manual_latest_by_item.get(item) if _manual_only else None
                            photo_uri = produce_photo_data_uri(resolve_produce_photo(item))
                            photo_html = f'<img src="{photo_uri}" alt="{item}" loading="lazy">' if photo_uri else f'<span>{item[:1]}</span>'
                            item_category = (catalog_by_name.get(item, {}).get("category") or CATEGORY_MAP.get(item, "기타"))
                            item_category = str(item_category).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                            if _manual_only:
                                price_value = current_manual.get("price") if current_manual else None
                                change_text = "직접 판매가"
                                spec_label = custom_item.get("unit", "규격 미입력")
                            else:
                                # 시장 자동 및 혼합 품목은 고객 화면에 가락시장 참고 시세를 표시합니다.
                                price_value = info.get("current_price") if info else None
                                change = info.get("previous_change") if info else None
                                if change is None:
                                    change_text = "변동 정보 없음"
                                elif change > 0:
                                    change_text = f"▲ {abs(change):.1f}%"
                                elif change < 0:
                                    change_text = f"▼ {abs(change):.1f}%"
                                else:
                                    change_text = "보합"
                                if info and info.get("anomaly"):
                                    # 상세 페이지에서 원인을 확인할 수 있으므로 카드에서는 짧은 경고만 표시해 레이아웃을 보호합니다.
                                    change_text = "가격 변동 큼"
                                item_lag_days = max(0, (latest_auction_date.date() - info["date"].date()).days) if info else None
                                if item_lag_days is not None and item_lag_days >= 3:
                                    change_text = f"데이터 지연 {item_lag_days}일 · 확인 필요"
                                spec_label = f'{representative["grade"]} · {representative.get("display_unit", representative["unit"])}' if representative else "시장 시세"
        
                            # HTML로 모바일용 가로 카드 구성. Streamlit 상세 버튼은 아래에 작게 둡니다.
                            price_label = format_price(price_value) if price_value else "가격 문의"
                            change_class = "up" if change_text.startswith("▲") else "down" if change_text.startswith("▼") else "warn" if change_text.startswith(("가격 변동", "데이터 지연")) else "flat"
                            reference_badge = (
                                '<div class="market-reference-badge">규격 차이 · 참고 시세</div>'
                                if item in REFERENCE_ONLY_ITEMS else
                                '<div class="market-reference-badge">시장 참고 시세</div>'
                                if not _manual_only else ''
                            )
                            auction_date_label = (
                                f'<div class="mobile-produce-date">경매일 {info["date"].strftime("%Y.%m.%d")}</div>'
                                if (not _manual_only and info) else ''
                            )
                            _action_key = re.sub(r"[^0-9A-Za-z가-힣_-]", "_", item) + "_" + uuid.uuid5(uuid.NAMESPACE_URL, str(item)).hex[:8]
                            with st.container(key=f"product_card_{_action_key}"):
                                st.markdown(
                                    f'<div class="mobile-produce-card"><div class="mobile-produce-photo-wrap"><div class="mobile-produce-photo">{photo_html}</div>{reference_badge}</div>'
                                    f'<div class="mobile-produce-info"><div class="mobile-produce-name">{item}</div>'
                                    f'<div class="mobile-produce-category">{item_category}</div>'
                                    f'<div class="mobile-produce-spec">{spec_label}</div></div>'
                                    f'<div class="mobile-produce-pricebox">'
                                    f'<div class="mobile-produce-price">{price_label}</div>{auction_date_label}'
                                    f'<div class="mobile-produce-change chg-{change_class}">{change_text}</div></div></div>',
                                    unsafe_allow_html=True,
                                )
                                _cart_grade = (
                                    "" if _manual_only else
                                    (representative.get("grade", "") if representative else "")
                                )
                                _cart_unit = (
                                    str(custom_item.get("unit", "") or "") if _manual_only else
                                    (representative.get("unit", "") if representative else "")
                                )
                                _cart_reference_date = (
                                    current_manual.get("effective_date", "")
                                    if _manual_only and current_manual else
                                    (info["date"].strftime("%Y-%m-%d") if info else "")
                                )
                                # 혼합관리 장바구니에는 내부 사입 원가가 아닌 가락시장 참고가격만 전달합니다.
                                _cart_reference_type = "직접 판매 기준가격" if _manual_only else "가락시장 참고 경락가"
                                with st.container(key=f"product_actions_{_action_key}"):
                                    # 카드 높이를 줄이기 위해 텍스트 버튼 대신 아이콘 버튼으로 표시합니다.
                                    _cart_col, _detail_col = st.columns([1, 1], gap="small")
                                    with _cart_col:
                                        st.button(
                                            "🛒",
                                            key=f"quote_add_{_action_key}",
                                            help="장바구니 담기",
                                            use_container_width=True,
                                            on_click=add_quote_cart_from_callback,
                                            args=(
                                                item,
                                                _cart_grade,
                                                _cart_unit,
                                                price_value,
                                                _cart_reference_date,
                                                _cart_reference_type,
                                            ),
                                        )
                                    with _detail_col:
                                        if st.button("🔍", key=f"detail_{item}", help="상세보기", use_container_width=True):
                                            st.session_state.selected_item = item
                                            st.rerun()
        
        


