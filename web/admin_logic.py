"""관리자 화면용 견적·알림톡 로직 (기존 app.py에서 그대로 옮김, 비밀키는 서버 환경변수에서만 읽음)."""
import datetime as dt
import os
import re
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from nhn_notification import (  # noqa: E402
    NHNNotificationError,
    NHNNotificationUncertain,
    issue_access_token,
    send_quote_alimtalk,
)

from .db import supabase_request  # noqa: E402

QUOTE_PRIVACY_NOTICE_VERSION = "quote-privacy-v2-2026-12"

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
        config[key] = str(os.environ.get(key, "") or "").strip()
    return config


def missing_nhn_alimtalk_settings(config=None):
    config = config or get_nhn_alimtalk_config()
    return [key for key, value in config.items() if not value]

def get_nhn_customer_message_template_id():
    """Separate approved template for customer chat notifications; never reuse quote template."""
    return str(os.environ.get("NHN_CUSTOMER_MESSAGE_TEMPLATE_ID", "") or "").strip()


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
        "portal_url": os.environ.get("SITE_URL", "https://www.todayjang.kr").rstrip("/") + "/app/static/customer.html",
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
