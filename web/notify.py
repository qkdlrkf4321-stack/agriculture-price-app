"""새 견적이 들어오면 사장님 휴대폰으로 카카오 알림톡을 바로 보냅니다.

- 지금 쓰는 NHN Cloud 알림톡 설정(NHN_* 환경변수)을 그대로 사용합니다.
- 사장님용 알림 템플릿은 손님용 견적 회신 템플릿과 따로 등록합니다 (카카오 검수 필요).
  환경변수: NHN_OWNER_ALERT_TEMPLATE_ID (승인된 템플릿 ID), OWNER_ALERT_PHONE (받을 번호, 기본 010-9819-8543)
- 알림은 뒤에서 보내서 손님의 견적 접수가 느려지지 않고, 실패해도 견적 접수는 그대로 완료됩니다.
- 템플릿 문구: docs/nhn-alimtalk-owner-alert-template.md
"""
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from nhn_notification import issue_access_token, send_quote_alimtalk  # noqa: E402

from . import admin_logic as AL  # noqa: E402

SITE_URL = os.environ.get("SITE_URL", "https://www.todayjang.kr").rstrip("/")
DEFAULT_OWNER_PHONE = "010-9819-8543"
_last = {"status": "", "message": "", "at": ""}


def owner_phone():
    return (os.environ.get("OWNER_ALERT_PHONE") or DEFAULT_OWNER_PHONE).strip()


def template_id():
    return os.environ.get("NHN_OWNER_ALERT_TEMPLATE_ID", "").strip()


def missing_settings():
    cfg = AL.get_nhn_alimtalk_config()
    need = ["NHN_USER_ACCESS_KEY_ID", "NHN_SECRET_ACCESS_KEY", "NHN_NOTIFICATION_HUB_APP_KEY", "NHN_ALIMTALK_SENDER_KEY"]
    missing = [k for k in need if not cfg.get(k)]
    if not template_id():
        missing.append("NHN_OWNER_ALERT_TEMPLATE_ID")
    return missing


def last_result():
    return dict(_last)


def template_parameters(payload):
    """템플릿 변수: company_name, phone, quote_code, item_count, items_summary, delivery_date, request_note, admin_url"""
    items = payload.get("items") or []
    lines = []
    for it in items[:10]:
        spec = " ".join(x for x in [str(it.get("grade", "")).strip(), str(it.get("unit", "")).strip()] if x)
        lines.append(f"• {it.get('item', '')}" + (f" {spec}" if spec else "") + f" × {it.get('quantity', 1)}")
    if len(items) > 10:
        lines.append(f"…외 {len(items) - 10}개")
    summary = "\n".join(lines)[:500]
    company = str(payload.get("company_name", "")).strip()
    if payload.get("contact_name"):
        company += f" ({payload['contact_name']})"
    return {
        "company_name": company[:60],
        "phone": str(payload.get("phone", ""))[:20],
        "quote_code": str(payload.get("quote_code", ""))[:30],
        "item_count": str(len(items)),
        "items_summary": summary or "-",
        "delivery_date": str(payload.get("delivery_date") or "미정")[:20],
        "request_note": (str(payload.get("request_note") or "").strip() or "없음")[:200],
        "admin_url": f"{SITE_URL}/admin/quotes",
    }


def send_owner_alert(payload):
    missing = missing_settings()
    if missing:
        raise RuntimeError("알림톡 설정이 필요합니다: " + ", ".join(missing))
    cfg = AL.get_nhn_alimtalk_config()
    token = issue_access_token(cfg["NHN_USER_ACCESS_KEY_ID"], cfg["NHN_SECRET_ACCESS_KEY"])
    return send_quote_alimtalk(
        app_key=cfg["NHN_NOTIFICATION_HUB_APP_KEY"], access_token=token,
        sender_key=cfg["NHN_ALIMTALK_SENDER_KEY"], template_id=template_id(),
        phone=owner_phone(), quote_code="OWNER-" + str(payload.get("quote_code", "")),
        template_parameters=template_parameters(payload),
    )


def notify_new_quote(payload):
    """견적 저장 직후 호출. 설정이 아직 없으면 조용히 넘어갑니다."""
    if missing_settings():
        return

    def run():
        try:
            res = send_owner_alert(payload)
            _last.update(status="ok", message=f"메시지 ID {res.get('message_id')}", at=time.strftime("%Y-%m-%d %H:%M"))
        except Exception as exc:  # 중복 발송을 막기 위해 자동 재시도하지 않습니다.
            _last.update(status="fail", message=str(exc)[:300], at=time.strftime("%Y-%m-%d %H:%M"))
            print(f"[notify] 사장님 알림톡 실패: {exc}", flush=True)

    threading.Thread(target=run, daemon=True).start()
