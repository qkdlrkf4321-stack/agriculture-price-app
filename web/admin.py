"""관리자 화면 (/admin). 비밀번호는 서버 환경변수 ADMIN_PASSWORD로 확인합니다."""
import datetime as dt
import hashlib
import hmac
import os
import re
import secrets as py_secrets
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import quote as urlquote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import admin_catalog as AC
from . import admin_logic as AL
from . import notify as NT
from . import pricing as P
from . import prices as S
from .db import get_supabase_config, supabase_request

router = APIRouter(prefix="/admin")
KST = dt.timezone(dt.timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
QUOTE_KAKAO_CHANNEL_CHAT_URL = "https://center-pf.kakao.com"

STATUS_LABELS = {"new": "신규 접수", "reviewing": "확인 중", "quoted": "견적 회신",
                 "completed": "완료 · 보관", "cancelled": "취소 · 보관"}
CLOSED = {"completed", "cancelled"}
ALIMTALK_LABELS = {"sending": "발송 처리 중", "accepted": "NHN 발송 요청 접수",
                   "failed": "발송 실패 · 설정 확인 후 재시도 가능",
                   "unknown": "전송 결과 불확실 · 중복 방지를 위해 재발송 차단"}
SOURCE_LABELS = {"naver": "네이버 (검색·기타)", "naver_ad": "네이버 검색광고", "naver_place": "네이버 플레이스",
                 "naver_cafe": "네이버 카페", "naver_blog": "네이버 블로그", "daangn": "당근", "kakao": "카카오", "google": "구글",
                 "instagram": "인스타그램", "facebook": "페이스북", "youtube": "유튜브", "daum": "다음", "band": "밴드",
                 "direct": "직접 방문 (주소 입력·즐겨찾기·카톡 공유 등)", "other": "기타 사이트",
                 "unknown": "기록 전 (유입 경로 기능 추가 이전)"}
TABS = [("quotes", "견적 요청"), ("regulars", "단골 식당"), ("chat", "1:1 상담"), ("catalog", "품목 관리"),
        ("photos", "사진 정리"), ("visits", "방문자"), ("data", "데이터 상태"), ("alerts", "알림")]

_render = None  # main.py가 render 함수를 넣어 줍니다.
_login_log = defaultdict(deque)
_excel_pending = {}


def setup(render_fn):
    global _render
    _render = render_fn


# ------------------------------------------------------------
# 공통
# ------------------------------------------------------------
def kst(ts, fmt="%Y-%m-%d %H:%M"):
    if not ts:
        return ""
    try:
        d = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00").replace(" ", "T", 1))
        if d.tzinfo is None:
            d = d.replace(tzinfo=KST)
        return d.astimezone(KST).strftime(fmt)
    except ValueError:
        return str(ts)[:16].replace("T", " ")


def is_admin(request: Request):
    return bool(request.session.get("admin"))


def flash(request, kind, text):
    request.session.setdefault("flash", []).append([kind, str(text)[:600]])


def go(url):
    return RedirectResponse(url, status_code=303)


def csrf_token(request):
    tok = request.session.get("csrf")
    if not tok:
        tok = py_secrets.token_urlsafe(24)
        request.session["csrf"] = tok
    return tok


async def form_of(request):
    form = await request.form()
    if not hmac.compare_digest(str(form.get("csrf", "")), str(request.session.get("csrf", ""))):
        raise PermissionError("csrf")
    return form


def page(request, template, ctx, tab):
    flashes = request.session.pop("flash", [])
    base = {"tabs": TABS, "tab": tab, "flashes": flashes, "csrf": csrf_token(request), "kst": kst}
    base.update(ctx)
    resp = _render(request, template, base, page="admin", title="관리자 | 오늘장")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex"
    return resp


def guard(request):
    return None if is_admin(request) else go("/admin/login?next=" + urlquote(str(request.url.path)))


def now_kst():
    return dt.datetime.now(KST).isoformat()


# ------------------------------------------------------------
# 로그인
# ------------------------------------------------------------
@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/admin"):
    if is_admin(request):
        return go("/admin")
    configured = bool(os.environ.get("ADMIN_PASSWORD"))
    return page(request, "admin/login.html", {"next": next if next.startswith("/admin") else "/admin",
                                              "configured": configured}, "login")


@router.post("/login")
async def login_post(request: Request):
    try:
        form = await form_of(request)
    except PermissionError:
        return go("/admin/login")
    ip = (request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else ""))
    log = _login_log[ip]
    t = time.time()
    while log and t - log[0] > 600:
        log.popleft()
    if len(log) >= 10:
        flash(request, "err", "로그인 시도가 너무 많습니다. 10분 뒤에 다시 시도해 주세요.")
        return go("/admin/login")
    log.append(t)
    configured = os.environ.get("ADMIN_PASSWORD", "")
    entered = str(form.get("password", ""))
    nxt = str(form.get("next", "/admin"))
    if configured and hmac.compare_digest(entered.encode(), configured.encode()):
        request.session["admin"] = True
        log.clear()
        return go(nxt if nxt.startswith("/admin") else "/admin")
    flash(request, "err", "비밀번호가 올바르지 않습니다." if configured else "관리자 비밀번호가 설정되지 않았습니다.")
    return go("/admin/login?next=" + urlquote(nxt))


@router.post("/logout")
async def logout(request: Request):
    request.session.pop("admin", None)
    return go("/")


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
def admin_home(request: Request):
    return guard(request) or go("/admin/quotes")


# ------------------------------------------------------------
# 견적 요청
# ------------------------------------------------------------
QUOTE_SELECT_FULL = ("id,quote_code,company_name,contact_name,phone,delivery_date,delivery_address,request_note,items,status,"
                     "created_at,marketing_kakao_consent,marketing_sms_consent,privacy_notice_version,quote_total,quote_message,"
                     "quote_prepared_at,alimtalk_send_status,alimtalk_message_id,alimtalk_send_requested_at,alimtalk_last_error,alimtalk_template_id")
QUOTE_SELECT_BASIC = ("id,quote_code,company_name,contact_name,phone,delivery_date,delivery_address,request_note,items,status,"
                      "created_at,marketing_kakao_consent,marketing_sms_consent,quote_total,quote_message,quote_prepared_at")


@router.get("/quotes", response_class=HTMLResponse)
def quotes(request: Request, closed: int = 0, logs: str = "", open: str = ""):
    if (r := guard(request)):
        return r
    tracking = True
    error = ""
    rows = []
    try:
        try:
            rows = supabase_request("GET", "quote_requests", params={"select": QUOTE_SELECT_FULL, "order": "created_at.desc", "limit": "100"}) or []
        except Exception:
            tracking = False
            rows = supabase_request("GET", "quote_requests", params={"select": QUOTE_SELECT_BASIC, "order": "created_at.desc", "limit": "100"}) or []
    except Exception:
        error = "견적 내역을 불러오지 못했습니다. Supabase에 quote_requests 테이블을 먼저 추가해 주세요."
    closed_count = sum(1 for q in rows if str(q.get("status", "new")) in CLOSED)
    nhn_missing = AL.missing_nhn_alimtalk_settings()
    log_rows = []
    if logs and tracking:
        try:
            log_rows = supabase_request("GET", "quote_message_logs", params={
                "select": "status,provider_message_id,response_code,response_message,error_detail,requested_at,completed_at",
                "quote_request_id": f"eq.{logs}", "order": "requested_at.desc", "limit": "10"}) or []
        except Exception as exc:
            flash(request, "err", "발송 이력을 불러오지 못했습니다: " + str(exc)[:250])
    shown = [q for q in rows if closed or str(q.get("status", "new")) not in CLOSED]
    for q in shown:
        q["_items"] = q.get("items") or []
        q["_notice_current"] = q.get("privacy_notice_version") == AL.QUOTE_PRIVACY_NOTICE_VERSION
        q["_status"] = str(q.get("status") or "new")
    return page(request, "admin/quotes.html", {
        "quotes": shown, "active_count": len(rows) - closed_count, "closed_count": closed_count,
        "show_closed": bool(closed), "tracking": tracking, "error": error, "nhn_missing": nhn_missing,
        "status_labels": STATUS_LABELS, "alimtalk_labels": ALIMTALK_LABELS, "logs_for": logs, "log_rows": log_rows,
        "open_id": open or logs, "channel_url": QUOTE_KAKAO_CHANNEL_CHAT_URL,
    }, "quotes")


def _back_quotes(form, qid):
    return "/admin/quotes?" + ("closed=1&" if form.get("closed") else "") + f"open={qid}#q-{qid}"


@router.post("/quotes/{qid}/price")
async def quote_price(request: Request, qid: str):
    if (r := guard(request)):
        return r
    form = await form_of(request)
    try:
        rows = supabase_request("GET", "quote_requests", params={"select": "*", "id": f"eq.{qid}", "limit": "1"})
        quote = rows[0]
    except Exception:
        flash(request, "err", "견적을 다시 불러오지 못했습니다.")
        return go(_back_quotes(form, qid))
    items, zero = [], []
    for idx, item in enumerate(quote.get("items") or []):
        qty = max(1, int(item.get("quantity", 1) or 1))
        try:
            price = max(0, min(100_000_000, int(str(form.get(f"price_{idx}", "0")).replace(",", "") or 0)))
        except ValueError:
            price = 0
        if price <= 0:
            zero.append(str(item.get("item", "품목")))
        items.append({**item, "quote_price": price, "quote_line_total": price * qty})
    if zero:
        flash(request, "err", "판매단가를 입력해 주세요: " + ", ".join(zero))
        return go(_back_quotes(form, qid))
    total = sum(int(x["quote_line_total"]) for x in items)
    message = AL.build_quote_kakao_message(quote, items, total)
    stamp = now_kst()
    try:
        supabase_request("PATCH", "quote_requests", params={"id": f"eq.{qid}"},
                         payload={"items": items, "quote_total": total, "quote_message": message,
                                  "quote_prepared_at": stamp, "updated_at": stamp}, prefer="return=minimal")
        flash(request, "ok", "견적 단가와 메시지를 저장했습니다.")
    except Exception as exc:
        flash(request, "err", "견적 저장에 실패했습니다. Supabase 견적 확장 SQL을 먼저 적용했는지 확인해 주세요. " + str(exc)[:250])
    return go(_back_quotes(form, qid))


@router.post("/quotes/{qid}/status")
async def quote_status(request: Request, qid: str):
    if (r := guard(request)):
        return r
    form = await form_of(request)
    status = str(form.get("status", ""))
    if status not in STATUS_LABELS:
        return go(_back_quotes(form, qid))
    supabase_request("PATCH", "quote_requests", params={"id": f"eq.{qid}"},
                     payload={"status": status, "updated_at": now_kst()}, prefer="return=minimal")
    archive = form.get("archive")
    flash(request, "ok", "견적을 완료 처리하고 목록에서 숨겼습니다." if archive == "done"
          else "견적을 진행 목록으로 복원했습니다." if archive == "restore"
          else "견적 처리 상태를 저장했습니다.")
    return go(_back_quotes(form, qid))


@router.post("/quotes/{qid}/alimtalk")
async def quote_alimtalk(request: Request, qid: str):
    if (r := guard(request)):
        return r
    form = await form_of(request)
    if not form.get("confirm"):
        flash(request, "err", "발송 전 확인 체크를 해 주세요.")
        return go(_back_quotes(form, qid))
    try:
        result = AL.send_quote_alimtalk_to_customer(qid)
        if result.get("status") == "accepted":
            flash(request, "ok", f"NHN Cloud가 알림톡 발송 요청을 접수했습니다. 메시지 ID: {result.get('message_id')}")
        elif result.get("status") == "unknown":
            flash(request, "warn", result.get("message", "전송 결과를 확인해 주세요."))
        else:
            flash(request, "err", result.get("message", "알림톡 발송에 실패했습니다."))
    except Exception as exc:
        flash(request, "err", f"알림톡 발송을 진행하지 못했습니다: {str(exc)[:400]}")
    return go(_back_quotes(form, qid))


@router.post("/quotes/{qid}/unlock")
async def quote_unlock(request: Request, qid: str):
    if (r := guard(request)):
        return r
    form = await form_of(request)
    if not form.get("verified"):
        flash(request, "err", "NHN Cloud 발송 내역에서 실제 미발송을 확인했다고 체크해 주세요.")
        return go(_back_quotes(form, qid))
    stamp = dt.datetime.now(KST).isoformat(timespec="seconds")
    try:
        supabase_request("PATCH", "quote_message_logs",
                         params={"quote_request_id": f"eq.{qid}", "status": "in.(sending,unknown)"},
                         payload={"status": "unknown", "error_detail": "관리자가 NHN 발송 내역에서 미발송을 확인했습니다. 재발송 허용.",
                                  "completed_at": stamp}, prefer="return=minimal")
        supabase_request("PATCH", "quote_requests", params={"id": f"eq.{qid}"},
                         payload={"alimtalk_send_status": "failed",
                                  "alimtalk_last_error": "관리자가 NHN 발송 내역에서 미발송을 확인하여 재발송을 허용했습니다.",
                                  "updated_at": stamp}, prefer="return=minimal")
        flash(request, "ok", "재발송이 허용되었습니다. 견적 내용과 수신번호를 다시 확인하세요.")
    except Exception as exc:
        flash(request, "err", "재발송 허용 상태를 저장하지 못했습니다: " + str(exc)[:300])
    return go(_back_quotes(form, qid))


# ------------------------------------------------------------
# 단골 식당
# ------------------------------------------------------------
def _format_phone(raw):
    digits = re.sub(r"\D", "", str(raw or ""))
    if not re.fullmatch(r"01[016789]\d{7,8}", digits):
        return ""
    return f"{digits[:3]}-{digits[3:7]}-{digits[7:]}" if len(digits) == 11 else f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"


def _pin_record(pin):
    salt = py_secrets.token_hex(16)
    return {"pin_salt": salt,
            "pin_hash": hashlib.pbkdf2_hmac("sha256", str(pin).encode(), bytes.fromhex(salt), 200_000).hex()}


@router.get("/regulars", response_class=HTMLResponse)
def regulars(request: Request):
    if (r := guard(request)):
        return r
    ready, rows = True, []
    try:
        rows = supabase_request("GET", "regular_customers", params={
            "select": "id,company_name,contact_name,phone,delivery_address,active,locked_until,last_login_at",
            "order": "created_at.desc", "limit": "300"}) or []
    except Exception:
        ready = False
    return page(request, "admin/regulars.html", {"ready": ready, "rows": rows}, "regulars")


@router.post("/regulars/add")
async def regulars_add(request: Request):
    if (r := guard(request)):
        return r
    f = await form_of(request)
    company, phone, pin = str(f.get("company", "")).strip(), _format_phone(f.get("phone")), str(f.get("pin", "")).strip()
    if not company:
        flash(request, "err", "상호명을 입력해 주세요.")
    elif not phone:
        flash(request, "err", "휴대전화 번호를 확인해 주세요.")
    elif not re.fullmatch(r"\d{4,8}", pin):
        flash(request, "err", "비밀번호는 숫자 4~8자리로 입력해 주세요.")
    else:
        try:
            supabase_request("POST", "regular_customers", payload={
                "company_name": company[:100], "contact_name": str(f.get("contact", "")).strip()[:50], "phone": phone,
                "delivery_address": str(f.get("address", "")).strip()[:300], **_pin_record(pin)})
            flash(request, "ok", f"{company} 등록 완료")
        except Exception as exc:
            flash(request, "err", "이미 등록된 전화번호입니다." if ("23505" in str(exc) or "duplicate" in str(exc).lower())
                  else "등록에 실패했습니다. 잠시 후 다시 시도해 주세요.")
    return go("/admin/regulars")


@router.post("/regulars/{rid}/pin")
async def regulars_pin(request: Request, rid: str):
    if (r := guard(request)):
        return r
    f = await form_of(request)
    pin = str(f.get("pin", "")).strip()
    if re.fullmatch(r"\d{4,8}", pin):
        supabase_request("PATCH", "regular_customers", params={"id": f"eq.{rid}"},
                         payload={**_pin_record(pin), "failed_attempts": 0, "locked_until": None})
        flash(request, "ok", "비밀번호를 변경했습니다.")
    else:
        flash(request, "err", "숫자 4~8자리로 입력해 주세요.")
    return go("/admin/regulars")


@router.post("/regulars/{rid}/toggle")
async def regulars_toggle(request: Request, rid: str):
    if (r := guard(request)):
        return r
    f = await form_of(request)
    supabase_request("PATCH", "regular_customers", params={"id": f"eq.{rid}"},
                     payload={"active": f.get("active") == "1"})
    return go("/admin/regulars")


# ------------------------------------------------------------
# 1:1 상담
# ------------------------------------------------------------
@router.get("/chat", response_class=HTMLResponse)
def chat(request: Request, c: str = ""):
    if (r := guard(request)):
        return r
    ctx = {"error": "", "convs": [], "selected": None, "thread": [], "profile": {}}
    try:
        convs = supabase_request("GET", "customer_conversations", params={"select": "*", "order": "last_message_at.desc", "limit": "100"}) or []
        profiles = supabase_request("GET", "customer_profiles", params={"select": "id,company_name,contact_name,phone,notification_kakao_enabled", "limit": "500"}) or []
        recent = supabase_request("GET", "customer_messages", params={"select": "conversation_id,sender_type,body,created_at,read_at", "order": "created_at.desc", "limit": "500"}) or []
        by_user = {str(x.get("id")): x for x in profiles}
        latest, unread = {}, {}
        for m in recent:
            cid = str(m.get("conversation_id"))
            latest.setdefault(cid, m)
            if m.get("sender_type") == "customer" and not m.get("read_at"):
                unread[cid] = unread.get(cid, 0) + 1
        items = []
        for conv in convs:
            cid = str(conv.get("id"))
            prof = by_user.get(str(conv.get("customer_id")), {})
            items.append({"id": cid, "company": prof.get("company_name") or "업체명 미등록",
                          "contact": prof.get("contact_name") or "담당자 미등록", "unread": unread.get(cid, 0),
                          "preview": str((latest.get(cid) or {}).get("body") or "대화 시작 전").replace("\\n", " ")[:36]})
        ctx["convs"] = items
        if items:
            sel = c if any(x["id"] == c for x in items) else items[0]["id"]
            conv = next(x for x in convs if str(x.get("id")) == sel)
            ctx["selected"] = sel
            ctx["profile"] = by_user.get(str(conv.get("customer_id")), {})
            thread = supabase_request("GET", "customer_messages", params={"select": "*", "conversation_id": f"eq.{sel}", "order": "created_at.asc", "limit": "300"}) or []
            ctx["thread"] = thread
            unread_ids = [str(x.get("id")) for x in thread if x.get("sender_type") == "customer" and not x.get("read_at")]
            if unread_ids:
                supabase_request("PATCH", "customer_messages", params={"id": "in.(" + ",".join(unread_ids) + ")"},
                                 payload={"read_at": dt.datetime.now(dt.timezone.utc).isoformat()}, prefer="return=minimal")
    except Exception as exc:
        ctx["error"] = f"회원 고객 상담함을 불러오지 못했습니다: {exc}"
    return page(request, "admin/chat.html", ctx, "chat")


@router.post("/chat/{cid}/reply")
async def chat_reply(request: Request, cid: str):
    if (r := guard(request)):
        return r
    f = await form_of(request)
    body = str(f.get("body", "")).strip()[:5000]
    if not body:
        flash(request, "warn", "답변 내용을 입력해 주세요.")
        return go(f"/admin/chat?c={cid}")
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    saved = supabase_request("POST", "customer_messages", payload={"conversation_id": cid, "sender_type": "admin", "body": body},
                             prefer="return=representation")
    mid = str((saved or [{}])[0].get("id") or "")
    supabase_request("PATCH", "customer_conversations", params={"id": f"eq.{cid}"},
                     payload={"status": "waiting_customer", "last_message_at": stamp, "updated_at": stamp}, prefer="return=minimal")
    flash(request, "ok", "답변을 저장했습니다. 고객 홈페이지 대화방에 표시됩니다.")
    try:
        conv = supabase_request("GET", "customer_conversations", params={"select": "customer_id", "id": f"eq.{cid}", "limit": "1"})[0]
        prof = (supabase_request("GET", "customer_profiles", params={"select": "id,company_name,contact_name,phone,notification_kakao_enabled",
                                                                     "id": f"eq.{conv.get('customer_id')}", "limit": "1"}) or [{}])[0]
    except Exception:
        prof = {}
    if prof.get("notification_kakao_enabled") and prof.get("phone") and mid:
        try:
            res = AL.send_customer_message_alimtalk(prof, mid, body)
            if res.get("status") == "accepted":
                supabase_request("PATCH", "customer_messages", params={"id": f"eq.{mid}"},
                                 payload={"notification_status": "accepted", "notification_message_id": res.get("message_id"),
                                          "notification_sent_at": dt.datetime.now(dt.timezone.utc).isoformat()}, prefer="return=minimal")
                flash(request, "ok", "카카오톡 답변 알림톡 발송 요청이 접수됐습니다.")
            elif res.get("status") == "not_configured":
                flash(request, "info", "알림톡은 고객 답변 전용 승인 템플릿 ID 설정 후 연결됩니다.")
            else:
                raise RuntimeError(res.get("message", "알림톡 설정을 확인해 주세요."))
        except AL.NHNNotificationUncertain as exc:
            supabase_request("PATCH", "customer_messages", params={"id": f"eq.{mid}"},
                             payload={"notification_status": "unknown", "notification_error": str(exc)[:500]}, prefer="return=minimal")
            flash(request, "warn", "홈페이지 답변은 저장됐지만 알림톡 발송 결과가 불확실합니다. 중복 발송 방지를 위해 발송 이력을 확인해야 합니다.")
        except Exception as exc:
            supabase_request("PATCH", "customer_messages", params={"id": f"eq.{mid}"},
                             payload={"notification_status": "failed", "notification_error": str(exc)[:500]}, prefer="return=minimal")
            flash(request, "warn", f"홈페이지 답변은 저장됐지만 알림톡 발송에 실패했습니다: {exc}")
    return go(f"/admin/chat?c={cid}")


# ------------------------------------------------------------
# 품목 관리
# ------------------------------------------------------------
@router.get("/catalog", response_class=HTMLResponse)
def catalog(request: Request, item: str = "", token: str = ""):
    if (r := guard(request)):
        return r
    try:
        cat = AC.load_catalog()
        hist = AC.load_manual_history()
    except Exception as exc:
        return page(request, "admin/catalog.html", {"error": f"품목 목록을 불러오지 못했습니다: {exc}"}, "catalog")
    active = [x for x in cat if x.get("active", True)]
    deleted = [x for x in cat if not x.get("active", True)]
    selected = next((x for x in active if str(x.get("id")) == item), None)
    pending = _excel_pending.get(token) if token else None
    counts = {"all": len(active),
              "market": sum(1 for x in active if x.get("price_mode", "market") == "market"),
              "manual": sum(1 for x in active if x.get("price_mode") == "manual"),
              "mixed": sum(1 for x in active if x.get("price_mode") == "mixed")}
    return page(request, "admin/catalog.html", {
        "error": "", "rows": AC.catalog_table(cat, hist), "deleted": deleted, "selected": selected,
        "categories": P.CATEGORY_LIST, "mode_labels": AC.MODE_LABELS, "counts": counts,
        "pending": pending, "token": token, "today": dt.date.today().isoformat(),
        "sales": _load_sales(), "sale_category": P.SALE_CATEGORY,
    }, "catalog")


def _load_sales():
    try:
        rows = supabase_request("GET", "sale_items", params={"select": "id,item_name,sale_price", "active": "eq.true", "order": "created_at.asc"}) or []
    except Exception:
        rows = []
    return {str(r["item_name"]): r for r in rows}


@router.post("/catalog/bulk")
async def catalog_bulk(request: Request):
    """품목 표에서 바뀐 판매가·세일가를 한 번에 저장합니다."""
    if (r := guard(request)):
        return r
    f = await form_of(request)
    cat = {str(x.get("id")): x for x in AC.load_catalog() if x.get("active", True)}
    sales = _load_sales()
    today = dt.date.today().isoformat()
    price_rows, sale_rows, sale_removes, skipped = [], [], [], []
    for key, raw in f.items():
        if "__" not in key:
            continue
        kind, item_id = key.split("__", 1)
        entry = cat.get(item_id)
        if not entry or kind not in ("price", "sale"):
            continue
        name, value = entry.get("name", ""), str(raw or "").replace(",", "").strip()
        if kind == "price":
            p = _int(value)
            if entry.get("price_mode") != "manual" or p <= 0:
                skipped.append(name)
                continue
            price_rows.append({"id": str(uuid.uuid4()), "item": name, "price": p, "unit": entry.get("unit", ""),
                               "effective_date": today, "supplier": entry.get("supplier", "") or "", "saved_at": AC.now_text()})
        else:
            if value == "":
                if name in sales:
                    sale_removes.append(name)
                continue
            p = _int(value)
            if p <= 0:
                skipped.append(name)
                continue
            sale_rows.append({"item_name": name, "sale_price": p, "active": True,
                              "updated_at": dt.datetime.utcnow().isoformat() + "Z"})
    try:
        if price_rows:
            supabase_request("POST", "manual_prices", payload=AC._normalize("manual_prices", price_rows), prefer="return=minimal")
        if sale_rows:
            supabase_request("POST", "sale_items", params={"on_conflict": "item_name"}, payload=sale_rows,
                             prefer="resolution=merge-duplicates,return=minimal")
        for name in sale_removes:
            supabase_request("DELETE", "sale_items", params={"item_name": f"eq.{name}"}, prefer="return=minimal")
    except Exception as exc:
        flash(request, "err", f"저장 중 오류가 났습니다. 일부만 저장됐을 수 있으니 표를 확인해 주세요: {exc}")
        return go("/admin/catalog")
    S.refresh_catalog_if_needed(force=True)
    parts = []
    if price_rows: parts.append(f"판매가 {len(price_rows)}개")
    if sale_rows: parts.append(f"세일가 {len(sale_rows)}개")
    if sale_removes: parts.append(f"세일 내림 {len(sale_removes)}개")
    msg = (" · ".join(parts) + " 저장했습니다.") if parts else "바뀐 내용이 없습니다."
    if skipped:
        msg += f" (숫자가 아니거나 0인 {len(skipped)}개는 건너뜀: {', '.join(skipped[:5])})"
    flash(request, "ok" if parts else "warn", msg)
    return go("/admin/catalog")


@router.post("/catalog/{item_id}/sale")
async def catalog_sale(request: Request, item_id: str):
    """오늘의 세일상품 등록·수정·해제. 품목은 원래 카테고리에 그대로 두고 세일 목록에 '복사'로 올립니다."""
    if (r := guard(request)):
        return r
    f = await form_of(request)
    cat = AC.load_catalog()
    entry = next((x for x in cat if str(x.get("id")) == item_id and x.get("active", True)), None)
    if not entry:
        flash(request, "err", "품목을 찾지 못했습니다.")
        return go("/admin/catalog")
    name = entry.get("name", "")
    if f.get("action") == "remove":
        supabase_request("DELETE", "sale_items", params={"item_name": f"eq.{name}"}, prefer="return=minimal")
        flash(request, "ok", f"{name} 품목을 오늘의 세일상품에서 내렸습니다.")
    else:
        price = P.price_to_int(str(f.get("sale_price", "")).replace(",", "").replace("원", "").strip())
        if not price or price <= 0:
            flash(request, "warn", "세일 가격을 숫자로 입력해 주세요.")
        else:
            supabase_request("POST", "sale_items", params={"on_conflict": "item_name"},
                             payload=[{"item_name": name, "sale_price": price, "active": True, "updated_at": dt.datetime.utcnow().isoformat() + "Z"}],
                             prefer="resolution=merge-duplicates,return=minimal")
            flash(request, "ok", f"{name} 세일가 {price:,}원으로 오늘의 세일상품에 올렸습니다. 원래 카테고리에도 그대로 보입니다.")
    S.refresh_catalog_if_needed(force=True)
    return go(f"/admin/catalog?item={item_id}#sale")


@router.get("/catalog/excel")
def catalog_excel(request: Request):
    if (r := guard(request)):
        return r
    data, _ = AC.build_excel(AC.load_catalog(), AC.load_manual_history())
    name = f"전품목가격관리_{dt.date.today().strftime('%Y%m%d')}.xlsx"
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{urlquote(name)}"})


@router.post("/catalog/excel")
async def catalog_excel_upload(request: Request):
    if (r := guard(request)):
        return r
    form = await form_of(request)
    up = form.get("file")
    if not up or not getattr(up, "filename", ""):
        flash(request, "err", "엑셀 파일을 선택해 주세요.")
        return go("/admin/catalog")
    data = await up.read()
    try:
        validated, errors, dups = AC.validate_excel(data, AC.load_catalog(), AC.load_manual_history())
    except Exception as exc:
        flash(request, "err", f"엑셀 파일을 읽는 중 오류가 발생했습니다: {exc}")
        return go("/admin/catalog")
    for k, v in list(_excel_pending.items()):
        if time.time() - v["at"] > 1800:
            _excel_pending.pop(k, None)
    tok = uuid.uuid4().hex
    _excel_pending[tok] = {"at": time.time(), "validated": validated, "errors": errors, "dups": dups}
    return go(f"/admin/catalog?token={tok}#excel")


@router.post("/catalog/excel/apply")
async def catalog_excel_apply(request: Request):
    if (r := guard(request)):
        return r
    form = await form_of(request)
    pending = _excel_pending.pop(str(form.get("token", "")), None)
    if not pending or pending["errors"] or not pending["validated"]:
        flash(request, "err", "반영할 검증 결과가 없습니다. 엑셀을 다시 올려 주세요.")
        return go("/admin/catalog")
    try:
        msg = AC.apply_excel(pending["validated"], pending["dups"], AC.load_catalog(), AC.load_manual_history())
        flash(request, "ok", msg)
    except Exception as exc:
        flash(request, "err", f"저장 중 오류가 발생했습니다: {str(exc)[:300]}")
    return go("/admin/catalog")


def _int(v):
    try:
        return max(0, int(str(v or "0").replace(",", "")))
    except ValueError:
        return 0


@router.post("/catalog/new")
async def catalog_new(request: Request):
    if (r := guard(request)):
        return r
    f = await form_of(request)
    name = str(f.get("name", "")).strip()
    category = str(f.get("category", ""))
    mode = str(f.get("mode", "market"))
    unit, supplier = str(f.get("unit", "")).strip(), str(f.get("supplier", "")).strip()
    price = _int(f.get("price"))
    pdate = str(f.get("price_date") or dt.date.today().isoformat())[:10]
    cat = AC.load_catalog()
    if not name:
        flash(request, "warn", "품목명을 입력해 주세요.")
    elif category not in P.CATEGORY_LIST or mode not in AC.MODE_LABELS:
        flash(request, "warn", "카테고리와 가격 관리 방식을 확인해 주세요.")
    elif any(x.get("name", "").casefold() == name.casefold() and x.get("active", True) for x in cat):
        flash(request, "warn", "같은 이름의 활성 품목이 이미 있습니다. 기존 품목을 복구하거나 수정해 주세요.")
    else:
        deleted = next((x for x in cat if x.get("name", "").casefold() == name.casefold() and not x.get("active", True)), None)
        if deleted:
            deleted.update({"name": name, "category": category, "price_mode": mode, "unit": unit, "supplier": supplier,
                            "active": True, "deleted_at": None})
        else:
            cat.append({"id": str(uuid.uuid4()), "name": name, "category": category, "price_mode": mode, "unit": unit,
                        "supplier": supplier, "created_at": AC.now_text(), "active": True})
        AC.save_catalog(cat)
        if price > 0 and mode in ("manual", "mixed"):
            AC.add_manual_price(name, price, unit, pdate, supplier)
        flash(request, "ok", f"{name} 품목을 등록했습니다.")
    return go("/admin/catalog")


@router.post("/catalog/{item_id}/edit")
async def catalog_edit(request: Request, item_id: str):
    if (r := guard(request)):
        return r
    f = await form_of(request)
    cat = AC.load_catalog()
    entry = next((x for x in cat if str(x.get("id")) == item_id and x.get("active", True)), None)
    if not entry:
        flash(request, "err", "품목을 찾지 못했습니다.")
        return go("/admin/catalog")
    new_name = str(f.get("name", "")).strip()
    new_mode = str(f.get("mode", "market"))
    category = str(f.get("category", ""))
    if new_name != entry.get("name", "") and f.get("rename_confirm") != "1":
        flash(request, "warn", "품목명 변경은 '이름 바꾸기'를 누르고 확인해야 저장됩니다. 이름은 바꾸지 않았습니다.")
        return go(f"/admin/catalog?item={item_id}#edit")
    if not new_name:
        flash(request, "warn", "품목명을 비워둘 수 없습니다.")
    elif any(x.get("id") != entry.get("id") and x.get("active", True) and x.get("name", "").casefold() == new_name.casefold() for x in cat):
        flash(request, "warn", "이미 같은 이름의 품목이 있습니다.")
    elif category not in P.CATEGORY_LIST or new_mode not in AC.MODE_LABELS:
        flash(request, "warn", "카테고리와 가격 관리 방식을 확인해 주세요.")
    else:
        old_name, old_mode = entry.get("name", ""), entry.get("price_mode", "market")
        hist = AC.load_manual_history()
        has_hist = any(str(h.get("item", "")).strip().casefold() == old_name.casefold() for h in hist)
        if has_hist and old_mode != new_mode and (old_mode in ("manual", "mixed") or new_mode in ("manual", "mixed")):
            flash(request, "err", "기존 직접가격 또는 사입 원가 이력이 있어 가격관리방식을 변경하면 이력의 의미가 바뀔 수 있습니다. "
                                  "기존 이력을 보존하기 위해 변경을 차단했습니다.")
        else:
            entry.update({"name": new_name, "category": category, "price_mode": new_mode,
                          "unit": str(f.get("unit", "")).strip(), "supplier": str(f.get("supplier", "")).strip(),
                          "updated_at": AC.now_text()})
            if old_name != new_name:
                for h in hist:
                    if h.get("item") == old_name:
                        h["item"] = new_name
                AC.save_manual_history(hist)
                AC.rename_purchase_item(old_name, new_name)
                try:
                    supabase_request("PATCH", "sale_items", params={"item_name": f"eq.{old_name}"},
                                     payload={"item_name": new_name}, prefer="return=minimal")
                except Exception:
                    pass
            AC.save_catalog(cat)
            flash(request, "ok", "품목 정보를 수정했습니다. 기존 가격 및 구매 이력도 연결했습니다.")
    return go(f"/admin/catalog?item={item_id}#edit")


@router.post("/catalog/{item_id}/delete")
async def catalog_delete(request: Request, item_id: str):
    if (r := guard(request)):
        return r
    f = await form_of(request)
    if not f.get("confirm"):
        flash(request, "warn", "삭제 확인 체크를 해 주세요.")
        return go(f"/admin/catalog?item={item_id}#edit")
    cat = AC.load_catalog()
    name = ""
    for row in cat:
        if str(row.get("id")) == item_id:
            row["active"] = False
            row["deleted_at"] = AC.now_text()
            name = row.get("name", "")
    AC.save_catalog(cat)
    flash(request, "ok", f"{name} 품목을 삭제 처리했습니다. 이력은 보존됩니다.")
    return go("/admin/catalog")


@router.post("/catalog/{item_id}/restore")
async def catalog_restore(request: Request, item_id: str):
    if (r := guard(request)):
        return r
    await form_of(request)
    cat = AC.load_catalog()
    target = next((x for x in cat if str(x.get("id")) == item_id and not x.get("active", True)), None)
    if target:
        if any(x.get("active", True) and x.get("name", "").casefold() == target.get("name", "").casefold() for x in cat):
            flash(request, "warn", "같은 이름의 활성 품목이 이미 있어 복구하지 않았습니다.")
        else:
            target["active"] = True
            target["deleted_at"] = None
            AC.save_catalog(cat)
            flash(request, "ok", f"{target.get('name', '')} 품목을 복구했습니다.")
    return go("/admin/catalog")


# ------------------------------------------------------------
# 품목 상세의 관리자 기능 (직접 판매가 · 사입 원가 · 구매기록)
# ------------------------------------------------------------
def item_admin_context(name):
    """item.html에서 관리자에게만 보여줄 데이터."""
    try:
        cat = AC.load_catalog()
        entry = next((x for x in cat if x.get("name") == name and x.get("active", True)), None)
        hist = [r for r in AC.load_manual_history() if r.get("item") == name]
        hist.sort(key=lambda r: str(r.get("effective_date", "")), reverse=True)
        records = [r for r in AC.load_purchase_records() if r.get("item") == name]
        return {"entry": entry, "history": hist, "records": records, "today": dt.date.today().isoformat()}
    except Exception as exc:
        return {"error": str(exc)}


@router.post("/item/manual-price")
async def item_manual_price(request: Request):
    if (r := guard(request)):
        return r
    f = await form_of(request)
    name = str(f.get("name", ""))
    price = _int(f.get("price"))
    cat = AC.load_catalog()
    entry = next((x for x in cat if x.get("name") == name and x.get("active", True)), None)
    if entry and price > 0:
        supplier = str(f.get("supplier", "")).strip()
        AC.add_manual_price(name, price, entry.get("unit", ""), str(f.get("date") or dt.date.today())[:10], supplier)
        entry["supplier"] = supplier
        AC.save_catalog(cat)
        flash(request, "ok", "내부 사입 원가와 변경 이력을 저장했습니다. 고객 판매가격에는 반영되지 않습니다."
              if entry.get("price_mode") == "mixed" else "가격과 이력이 저장되었습니다.")
        S.refresh_catalog_if_needed(force=True)
    else:
        flash(request, "warn", "가격을 입력해 주세요.")
    if f.get("back") == "catalog" and entry:
        return go(f"/admin/catalog?item={entry.get('id')}#price")
    return go("/item?name=" + urlquote(name))


@router.post("/item/purchase")
async def item_purchase(request: Request):
    if (r := guard(request)):
        return r
    f = await form_of(request)
    name, grade, unit = str(f.get("name", "")), str(f.get("grade", "")), str(f.get("unit", ""))
    price = _int(f.get("price"))
    pdate = str(f.get("date") or dt.date.today().isoformat())[:10]
    cat_entry = S.find_catalog_item(name)
    if cat_entry and cat_entry.get("price_mode") == "manual":
        cur = S.manual_latest(name)
        if price <= 0 or not cur:
            flash(request, "warn", "구매가격과 기준가격을 먼저 등록해 주세요.")
            return go("/item?name=" + urlquote(name))
        mp = P.price_to_int(cur.get("price"))
        record = {"purchase_date": pdate, "item": name, "grade": "직접관리", "unit": cat_entry.get("unit", ""),
                  "purchase_price": float(price), "market_price": mp, "market_auction_date": cur.get("effective_date", ""),
                  "difference": price - mp, "difference_percent": (price - mp) / mp * 100 if mp else 0,
                  "saved_at": AC.now_text()}
    else:
        pm = S._orig_purchase(name, grade, unit, pdate)
        if price <= 0 or not pm:
            flash(request, "warn", "구매가격과 구매일 시장가격을 확인해 주세요.")
            return go("/item?name=" + urlquote(name))
        mp = P.price_to_int(pm["market_price"])
        record = {"purchase_date": pdate, "item": name, "grade": grade, "unit": unit, "purchase_price": float(price),
                  "market_price": mp, "market_auction_date": pm["auction_date"].strftime("%Y-%m-%d"),
                  "difference": price - mp, "difference_percent": (price - mp) / mp * 100, "saved_at": AC.now_text()}
    try:
        saved = AC.save_purchase_record(record)
        flash(request, "ok" if saved else "info",
              f"{pdate.replace('-', '.')} 구매기록을 저장했습니다." if saved else "같은 구매내용이 이미 저장되어 있습니다. 중복 저장하지 않았습니다.")
    except Exception as exc:
        flash(request, "err", f"구매기록 저장 실패: {str(exc)[:250]}")
    return go("/item?name=" + urlquote(name))


@router.post("/item/purchase/{rid}/delete")
async def item_purchase_delete(request: Request, rid: str):
    if (r := guard(request)):
        return r
    f = await form_of(request)
    try:
        AC.delete_purchase_record(rid)
        flash(request, "ok", "구매기록을 삭제했습니다.")
    except Exception as exc:
        flash(request, "err", f"구매기록 삭제 실패: {str(exc)[:250]}")
    return go("/item?name=" + urlquote(str(f.get("name", ""))))


@router.get("/purchases", response_class=HTMLResponse)
def purchases(request: Request, period: str = "all"):
    if (r := guard(request)):
        return r
    try:
        data = AC.purchase_dashboard(period)
        err = ""
    except Exception as exc:
        data, err = None, f"구매기록을 불러오지 못했습니다: {exc}"
    return page(request, "admin/purchases.html", {"d": data, "period": period, "error": err}, "data")


# ------------------------------------------------------------
# 사진 정리
# ------------------------------------------------------------
@router.get("/photos", response_class=HTMLResponse)
def photos(request: Request, item: str = ""):
    if (r := guard(request)):
        return r
    files = sorted(f.name for f in (ROOT / "assets" / "produce").glob("*.webp"))
    names = list(dict.fromkeys(x.get("name", "") for x in S.active_catalog()))
    no_photo = [n for n in names if not P.resolve_produce_photo(n)]
    return page(request, "admin/photos.html", {"files": files, "no_photo": no_photo, "item": item if item in no_photo else (no_photo[0] if no_photo else ""),
                                              "overrides": sorted(P.PHOTO_OVERRIDES.items())}, "photos")


@router.post("/photos/set")
async def photos_set(request: Request):
    if (r := guard(request)):
        return r
    f = await form_of(request)
    item, file = str(f.get("item", "")), str(f.get("file", ""))
    if item and file:
        try:
            supabase_request("POST", "product_photo_overrides", params={"on_conflict": "item_name"},
                             payload={"item_name": item, "photo_file": file}, prefer="resolution=merge-duplicates")
            S.refresh_catalog_if_needed(force=True)
            flash(request, "ok", f"{item}에 사진을 지정했습니다.")
        except Exception:
            flash(request, "err", "저장하지 못했습니다. 잠시 후 다시 시도해 주세요.")
    return go("/admin/photos")


@router.post("/photos/unset")
async def photos_unset(request: Request):
    if (r := guard(request)):
        return r
    f = await form_of(request)
    supabase_request("DELETE", "product_photo_overrides", params={"item_name": f"eq.{f.get('item', '')}"})
    S.refresh_catalog_if_needed(force=True)
    return go("/admin/photos")


# ------------------------------------------------------------
# 방문자
# ------------------------------------------------------------
@router.get("/visits", response_class=HTMLResponse)
def visits(request: Request):
    if (r := guard(request)):
        return r
    today = dt.datetime.now(KST).date()
    try:
        rows = supabase_request("GET", "site_visits", params={
            "select": "visit_date,visitor_hash,device,host,source", "visit_date": f"gte.{(today - dt.timedelta(days=29)).isoformat()}",
            "order": "visit_date.desc", "limit": "20000"}) or []
    except Exception:
        return page(request, "admin/visits.html", {"error": "방문 기록을 불러오지 못했습니다. 잠시 뒤 다시 확인해 주세요."}, "visits")
    uniq, seen = [], set()
    for i, r in enumerate(rows):
        key = f"{r.get('visit_date')}|{r.get('visitor_hash')}" if r.get("visitor_hash") else f"{r.get('visit_date')}|none|{i}"
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)

    def count(days, only=None):
        start = (today - dt.timedelta(days=days - 1)).isoformat()
        return sum(1 for r in uniq if str(r.get("visit_date")) >= start and (only is None or only(r)))

    def is_naver(r):
        return str(r.get("source") or "").startswith("naver")

    days = [(today - dt.timedelta(days=29 - i)) for i in range(30)]
    daily = {d.isoformat(): 0 for d in days}
    naver_daily = {d.isoformat(): 0 for d in days}
    for r in uniq:
        k = str(r.get("visit_date"))[:10]
        if k in daily:
            daily[k] += 1
            if is_naver(r):
                naver_daily[k] += 1
    dev, host = {}, {}
    for r in uniq:
        d = r.get("device") or "알 수 없음"
        h = r.get("host") or "알 수 없음"
        dev[d] = dev.get(d, 0) + 1
        host[h] = host.get(h, 0) + 1
    # 유입 경로별 방문자·견적 (광고 효과)
    try:
        start30 = dt.datetime.combine(today - dt.timedelta(days=29), dt.time(), KST).astimezone(dt.timezone.utc).isoformat()
        qrows = supabase_request("GET", "quote_requests", params={"select": "source,created_at", "created_at": f"gte.{start30}", "limit": "5000"}) or []
    except Exception:
        qrows = []
    by_src = {}
    for r in uniq:
        k = r.get("source") or "unknown"
        by_src.setdefault(k, [0, 0])[0] += 1
    for q in qrows:
        k = q.get("source") or "unknown"
        by_src.setdefault(k, [0, 0])[1] += 1
    sources = sorted(((SOURCE_LABELS.get(k, k), v[0], v[1], (v[1] / v[0] * 100) if v[0] else None) for k, v in by_src.items()),
                     key=lambda x: (-x[1], -x[2]))
    return page(request, "admin/visits.html", {
        "sources": sources, "site_url": os.environ.get("SITE_URL", "https://www.todayjang.kr").rstrip("/"),
        "error": "", "today": count(1), "week": count(7), "month": count(30), "empty": not uniq,
        "daily": [(d.strftime("%m-%d"), daily[d.isoformat()]) for d in days],
        "naver": {"today": count(1, is_naver), "week": count(7, is_naver), "month": count(30, is_naver),
                  "quotes": sum(1 for q in qrows if str(q.get("source") or "").startswith("naver")),
                  "daily": [(d.strftime("%m-%d"), naver_daily[d.isoformat()]) for d in days]},
        "devices": sorted(dev.items(), key=lambda x: -x[1]), "hosts": sorted(host.items(), key=lambda x: -x[1]),
    }, "visits")


# ------------------------------------------------------------
# 데이터 상태
# ------------------------------------------------------------
def _status_info():
    import json
    import requests as rq
    status = {}
    try:
        res = rq.get(S.PRICE_DATA_URL.replace("prices_15days.json", "price_update_status.json"), timeout=(5, 15))
        if res.ok:
            status = res.json()
    except Exception:
        pass
    if not status:
        try:
            status = json.loads((ROOT / "price_update_status.json").read_text(encoding="utf-8"))
        except Exception:
            status = {}
    df = P.df
    now = dt.datetime.now(KST)
    last = status.get("last_success", "")
    age = None
    try:
        ld = dt.datetime.fromisoformat(last)
        if ld.tzinfo is None:
            ld = ld.replace(tzinfo=KST)
        age = max(0, (now - ld.astimezone(KST)).total_seconds() / 3600)
        last_display = ld.astimezone(KST).strftime("%Y.%m.%d %H:%M")
    except Exception:
        last_display = "기록 없음"
    if age is None:
        update_label, update_cls = "자동 업데이트 기록 없음", "warn"
    elif age <= 30:
        update_label, update_cls = "정상 업데이트", "ok"
    elif age <= 48:
        update_label, update_cls = "업데이트 확인 필요", "warn"
    else:
        update_label, update_cls = "업데이트 지연", "bad"
    rows = len(df)
    q = {
        "rows": rows,
        "item_count": int(df["item_key"].nunique()) if rows else 0,
        "dates": int(df["date"].dt.date.nunique()) if rows else 0,
        "dups": int(df.duplicated(subset=["item_key", "date", "grade", "unit", "avg_price"]).sum()) if rows else 0,
        "invalid": int((~df["avg_price"].gt(0)).sum()) if rows else 0,
    }
    ok_days = int(status.get("successful_query_days", 0) or 0)
    fail_days = int(status.get("failed_query_days", 0) or 0)
    lookback = int(status.get("lookback_days", 15) or 15)
    pending = [str(d) for d in status.get("api_pending_dates", [])]
    rep_date = str(status.get("official_report_date", ""))[:10]
    rep_rows = int(status.get("official_report_rows", 0) or 0)
    rep_ok = bool(pending) and all(d == rep_date for d in pending) and rep_rows > 0 and bool(status.get("official_report_last_success"))
    if fail_days:
        qtext, qcls = f"조회 오류 {fail_days}일", "bad"
    elif rep_ok:
        qtext, qcls = f"API {ok_days}/{lookback}일 + 오늘 공식보고서 {rep_rows:,}건", "ok"
    elif pending:
        qtext, qcls = f"API {ok_days}/{lookback}일 · 공식보고서 대기", "warn"
    elif "successful_query_days" in status:
        qtext, qcls = f"조회 {ok_days}/{lookback}일 성공", "ok" if ok_days == lookback else "warn"
    else:
        qtext, qcls = "조회 날짜 기록 없음", "warn"
    latest = S.latest_auction_date()
    return {"status": status, "last_display": last_display, "update_label": update_label, "update_cls": update_cls,
            "latest": status.get("latest_auction_date") or (latest.strftime("%Y-%m-%d") if latest is not None else "-"),
            "q": q, "qtext": qtext, "qcls": qcls, "quality_ok": rows > 0 and q["invalid"] == 0,
            "ok_days": ok_days, "fail_days": fail_days, "site_latest": latest.strftime("%Y-%m-%d") if latest is not None else "-"}


@router.get("/data", response_class=HTMLResponse)
def data(request: Request):
    if (r := guard(request)):
        return r
    return page(request, "admin/data.html", _status_info(), "data")


@router.post("/data/refresh")
async def data_refresh(request: Request):
    if (r := guard(request)):
        return r
    await form_of(request)
    before = S.latest_auction_date()
    S.refresh_prices_if_needed(force=True)
    S.refresh_catalog_if_needed(force=True)
    after = S.latest_auction_date()
    expected = dt.datetime.now(KST).date().isoformat()
    after_text = after.strftime("%Y-%m-%d") if after is not None else ""
    if after_text and after_text < expected:
        flash(request, "warn", f"최신 시세를 다시 불러왔지만 최신 거래일이 {after_text}입니다. 오늘({expected}) 거래일 자료는 아직 수집되지 않았습니다. "
                               "자동 수집은 매일 오전 5:37, 오후 7:07에 진행됩니다.")
    else:
        flash(request, "ok", f"최신 시세를 다시 불러왔습니다. (최신 거래일: {after_text or '-'}"
                             + (", 변경 없음" if before == after else "") + ")")
    return go("/admin/data")


# ------------------------------------------------------------
# 새 견적 알림 (사장님 카카오 알림톡)
# ------------------------------------------------------------
@router.get("/alerts", response_class=HTMLResponse)
def alerts(request: Request):
    if (r := guard(request)):
        return r
    return page(request, "admin/alerts.html", {
        "missing": NT.missing_settings(), "phone": NT.owner_phone(), "last": NT.last_result(),
        "sample": NT.template_parameters({"company_name": "테스트식당", "contact_name": "홍길동", "phone": "010-0000-0000",
                                          "quote_code": "Q000000-TEST", "delivery_date": "2026-12-18", "request_note": "알림 테스트",
                                          "items": [{"item": "청경채 (4kg)", "grade": "상", "unit": "4키로상자", "quantity": 2},
                                                    {"item": "국산 깐마늘 (대) (1kg)", "quantity": 1}]}),
    }, "alerts")


@router.post("/alerts/test")
async def alerts_test(request: Request):
    if (r := guard(request)):
        return r
    await form_of(request)
    sample = {"company_name": "[테스트] 오늘장 알림 확인", "phone": "010-0000-0000", "quote_code": "TEST-" + dt.datetime.now(KST).strftime("%H%M%S"),
              "items": [{"item": "청경채 (4kg)", "grade": "상", "unit": "4키로상자", "quantity": 1}],
              "request_note": "알림이 잘 오는지 확인하는 테스트입니다. 실제 견적이 아닙니다."}
    try:
        res = NT.send_owner_alert(sample)
        flash(request, "ok", f"테스트 알림톡 발송 요청이 접수됐습니다. 휴대폰 카카오톡을 확인해 주세요. (메시지 ID {res.get('message_id')})")
    except Exception as exc:
        flash(request, "err", f"테스트 알림톡을 보내지 못했습니다: {str(exc)[:300]}")
    return go("/admin/alerts")
