"""오늘장 손님용 웹사이트 (Streamlit 없이 동작하는 일반 웹사이트).

실행: uvicorn web.main:app --host 0.0.0.0 --port 8000
필요한 환경변수: SUPABASE_URL, SUPABASE_SECRET_KEY (선택: SESSION_SECRET, SITE_URL)
"""
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets as py_secrets
import threading
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from . import prices as S
from . import pricing as P
from . import admin as A
from . import notify as N
from .db import get_supabase_config, supabase_ready, supabase_request

ROOT = Path(__file__).resolve().parent.parent
WEB = Path(__file__).resolve().parent
KST = dt.timezone(dt.timedelta(hours=9))

SITE_URL = os.environ.get("SITE_URL", "https://www.todayjang.kr").rstrip("/")
KAKAO_CHANNEL_URL = "https://pf.kakao.com/_Uxlgzn/chat"
ADMIN_URL = os.environ.get("ADMIN_URL", "https://agriculture-price-app-gagnahqmpestqsgiyyo9qw.streamlit.app/")
ASSET_VERSION = str(int(time.time()))

# 사업자 정보 (사업자등록증 기준. 생년월일 등 개인정보는 넣지 않습니다)
BUSINESS = {
    "name": "햇살팜",
    "owner": "김주애",
    "reg_no": "552-91-02055",
    "address": "인천광역시 남동구 남촌시장로 6 (남촌 농산물도매시장)",
    "phone": "010-9819-8543",
    "kind": "도매 및 소매업 · 농산물",
}

# 비회원 견적 요청 동의 문구 (기존 app.py와 같은 문구·버전)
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

REGULAR_MAX_FAILS = 5
REGULAR_LOCK_MINUTES = 15
REGULAR_LOGIN_ERROR = "전화번호 또는 비밀번호가 맞지 않습니다."
STATUS_NAMES = {"new": "신규 접수", "reviewing": "담당자 확인 중", "quoted": "견적 회신 완료",
                "completed": "완료", "cancelled": "취소"}


def _kst(ts, fmt="%Y-%m-%d %H:%M"):
    """Supabase 시각(UTC)을 한국시간으로 바꿔 표시합니다."""
    if not ts:
        return ""
    try:
        d = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00").replace(" ", "T", 1))
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone(KST).strftime(fmt)
    except ValueError:
        return str(ts)[:16].replace("T", " ")


def _session_secret():
    s = os.environ.get("SESSION_SECRET", "")
    if s:
        return s
    _, sb = get_supabase_config()
    if sb:
        return hashlib.sha256(("todayjang-session|" + sb).encode()).hexdigest()
    return "local-dev-only-secret"


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=800)
app.add_middleware(SessionMiddleware, secret_key=_session_secret(), session_cookie="tj_s",
                   max_age=60 * 60 * 24 * 30, same_site="lax",
                   https_only=SITE_URL.startswith("https://") and os.environ.get("LOCAL_DEV") != "1")

templates = Jinja2Templates(directory=str(WEB / "templates"))
app.mount("/static", StaticFiles(directory=str(WEB / "static")), name="static")
app.mount("/assets", StaticFiles(directory=str(ROOT / "assets")), name="assets")
# 기존 고객센터(카카오 로그인·1:1 문의) 페이지는 같은 주소 체계로 그대로 제공
app.mount("/app/static", StaticFiles(directory=str(ROOT / "static")), name="legacy_static")


@app.on_event("startup")
def _startup():
    S.init()
    S.start_background_refresh()


# ------------------------------------------------------------
# 공통
# ------------------------------------------------------------
def won(v):
    if v is None:
        return "-"
    try:
        return f"{int(v):,}원"
    except Exception:
        return "-"


templates.env.filters["won"] = won


def _client_ip(request: Request):
    return (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
            or (request.client.host if request.client else ""))


BOT_WORDS = ("bot", "crawler", "spider", "uptime", "health", "monitor", "curl", "python-requests",
             "kakaotalk-scrap", "facebookexternalhit", "preview")


SOURCE_RULES = (  # (주소에 들어 있는 글자, 유입 경로 이름)
    ("daangn", "daangn"), ("karrot", "daangn"), ("naver", "naver"), ("kakao", "kakao"), ("google", "google"),
    ("instagram", "instagram"), ("facebook", "facebook"), ("youtube", "youtube"), ("daum", "daum"), ("band.us", "band"),
)


def traffic_source(request: Request):
    """광고 효과 확인용 유입 경로: 주소의 utm_source가 있으면 그것, 없으면 어디서 링크를 눌러 왔는지로 판단."""
    utm = re.sub(r"[^0-9A-Za-z가-힣_.-]", "", request.query_params.get("utm_source", ""))[:40]
    if utm:
        return utm.lower()
    from urllib.parse import urlparse
    ref_host = urlparse(request.headers.get("referer", "")).netloc.lower()
    own = request.headers.get("host", "").lower()
    if not ref_host or ref_host == own or ref_host.endswith("todayjang.kr"):
        return "direct"
    ref = ref_host
    for needle, name in SOURCE_RULES:
        if needle in ref:
            return name
    return "other"


def _record_visit(request: Request, response: Response):
    """브라우저 세션당 한 번 방문 기록 (IP 원본은 저장하지 않고 하루 단위 해시만)."""
    # 첫 유입 경로는 30일 동안 기억해 견적 요청에 함께 기록합니다 (광고 효과 확인).
    src = request.cookies.get("tj_src")
    if request.query_params.get("utm_source") or not src:
        src = traffic_source(request)
        response.set_cookie("tj_src", src, max_age=60 * 60 * 24 * 30, httponly=True, samesite="lax")
    if request.cookies.get("tj_v"):
        return
    response.set_cookie("tj_v", "1", httponly=True, samesite="lax")
    ua = request.headers.get("user-agent", "")
    if any(w in ua.lower() for w in BOT_WORDS):
        return
    url, secret = get_supabase_config()
    if not url or not secret:
        return
    ip = _client_ip(request)
    today = dt.datetime.now(KST).date().isoformat()
    visitor_hash = hashlib.sha256(f"{today}|{ip}|{ua}|{secret[:12]}".encode()).hexdigest()[:20] if (ip or ua) else None
    payload = {
        "visit_date": today,
        "session_id": uuid.uuid4().hex,
        "visitor_hash": visitor_hash,
        "host": request.headers.get("host", "")[:80],
        "device": "모바일" if any(w in ua.lower() for w in ("mobile", "android", "iphone")) else "컴퓨터",
        "source": traffic_source(request),
        "landing": request.url.path[:80],
    }

    def send():
        try:
            supabase_request("POST", "site_visits", payload=payload, prefer="return=minimal", timeout=(5, 10))
        except Exception:
            try:  # 유입 경로 열이 없는 예전 DB에서도 방문 수는 기록
                supabase_request("POST", "site_visits", payload={k: v for k, v in payload.items() if k not in ("source", "landing")},
                                 prefer="return=minimal", timeout=(5, 10))
            except Exception:
                pass

    threading.Thread(target=send, daemon=True).start()


def _canonical(request: Request):
    """공유·검색용 대표 주소: 광고 꼬리표(utm_...) 같은 추적용 값은 뺍니다."""
    from urllib.parse import urlencode
    keep = [(k, v) for k, v in request.query_params.multi_items() if not k.startswith("utm_") and k in ("name",)]
    return SITE_URL + request.url.path + (("?" + urlencode(keep)) if keep else "")


def render(request: Request, name: str, ctx: dict, *, page: str, title: str = "", description: str = ""):
    base = {
        "request": request,
        "page": page,
        "site_url": SITE_URL,
        "page_url": _canonical(request),
        "title": title or "오늘장 | 햇살팜 · 남촌 농산물도매시장",
        "description": description or "식당 사장님을 위한 오늘의 농산물 시세와 간편 견적. 가락시장 시세 기준, 남촌 농산물도매시장 픽업·배송.",
        "kakao_url": KAKAO_CHANNEL_URL,
        "biz": BUSINESS,
        "naver_verify": _naver_verify_codes(),
        "google_verify": os.environ.get("GOOGLE_SITE_VERIFICATION", "").strip(),
        "admin_url": ADMIN_URL,
        "regular": request.session.get("regular"),
        "is_admin": bool(request.session.get("admin")),
        "v": ASSET_VERSION,
    }
    base.update(ctx)
    response = templates.TemplateResponse(request, name, base)
    response.headers["Cache-Control"] = "no-cache"
    _record_visit(request, response)
    return response


# ------------------------------------------------------------
# 화면
# ------------------------------------------------------------
STRIP = (("06_청상추", "청상추"), ("04_홍고추", "홍고추"), ("14_청경채", "청경채"),
         ("37_노랑파프리카", "노랑 파프리카"), ("33_수입당근", "당근"), ("34_가지", "가지"))


@app.get("/", response_class=HTMLResponse)
def page_brand(request: Request):
    return render(request, "brand.html", {"board": S.home_board(), "strip": STRIP}, page="brand")


@app.get("/market", response_class=HTMLResponse)
def page_market(request: Request):
    data = S.market_page_data()
    return render(request, "market.html", {"data": data, "category_list": P.CATEGORY_OPTIONS,
                                           "aliases": P.ITEM_ALIASES},
                  page="market", title="농산물 시세 | 오늘장",
                  description="가락시장 경매 기준 오늘의 농산물 참고 시세. 품목을 장바구니에 담아 바로 견적을 요청하세요.")


@app.get("/item", response_class=HTMLResponse)
def page_item(request: Request, name: str = ""):
    detail = S.item_detail(name) if name else None
    if detail is None:
        return render(request, "item_missing.html", {"name": name}, page="market",
                      title=f"{name} | 오늘장" if name else "오늘장")
    latest = S.latest_auction_date()
    admin_ctx = A.item_admin_context(name) if request.session.get("admin") else None
    return render(request, "item.html", {
        "d": detail,
        "admin": admin_ctx,
        "csrf": A.csrf_token(request) if admin_ctx is not None else "",
        "flashes": request.session.pop("flash", []) if admin_ctx is not None else [],
        "d_json": json.dumps(detail, ensure_ascii=False),
        "sales_date": dt.datetime.now(KST).strftime("%Y.%m.%d"),
        "latest_text": latest.strftime("%Y.%m.%d") if latest is not None else "",
        "today": dt.datetime.now(KST).date().isoformat(),
    }, page="market", title=f"{name} 시세 | 오늘장",
        description=f"{name} 가락시장 참고 경락가와 최근 가격 추이를 확인하고 견적을 요청하세요.")


@app.get("/cart", response_class=HTMLResponse)
def page_cart(request: Request):
    return render(request, "cart.html", {
        "privacy_notice": QUOTE_PRIVACY_NOTICE,
        "marketing_notice": QUOTE_MARKETING_NOTICE,
    }, page="cart", title="장바구니 · 견적 요청 | 오늘장")


@app.get("/order", response_class=HTMLResponse)
def page_order(request: Request):
    return render(request, "order.html", {}, page="order", title="주문 · 견적 | 오늘장",
                  description="필요한 농산물을 담고 견적을 확인하세요. 남촌 농산물도매시장 픽업 또는 협의 후 배송.")


@app.get("/privacy", response_class=HTMLResponse)
def page_privacy(request: Request):
    return render(request, "privacy.html", {"privacy_notice": QUOTE_PRIVACY_NOTICE, "marketing_notice": QUOTE_MARKETING_NOTICE},
                  page="privacy", title="개인정보처리방침 | 오늘장 · 햇살팜")


# 네이버 서치어드바이저 사이트 소유확인 (HTML 파일 업로드 방식)
# todayjang.kr(첫 등록)과 www.todayjang.kr(두 번째 등록) 두 사이트 모두 확인할 수 있게 둘 다 둡니다.
NAVER_SITE_VERIFICATION_CODES = [
    "571cf22f45c4607f429e2dd014bec5cfd6ab491a",  # http://todayjang.kr
    "1b56afef81222411170aa742a9795cfe4c979302",  # https://www.todayjang.kr
]
NAVER_VERIFY_FILES = [
    "naver4591dfea9625a461da0c321f50930fdc.html",  # http://todayjang.kr
    "navera9434fe8d192bacd5d47514c2a697bb2.html",  # https://www.todayjang.kr
]


def _naver_verify_codes():
    env = os.environ.get("NAVER_SITE_VERIFICATION", "").strip()
    codes = ([env] if env else []) + NAVER_SITE_VERIFICATION_CODES
    return list(dict.fromkeys(codes))


def _make_naver_file_route(fname):
    def _route():
        return Response(f"naver-site-verification: {fname}", media_type="text/html")
    app.add_api_route("/" + fname, _route, methods=["GET"], include_in_schema=False)


for _f in NAVER_VERIFY_FILES:
    _make_naver_file_route(_f)


@app.get("/robots.txt")
def robots():
    body = f"User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /api/\nDisallow: /cart\n\nSitemap: {SITE_URL}/sitemap.xml\n"
    return Response(body, media_type="text/plain")


@app.get("/sitemap.xml")
def sitemap():
    from urllib.parse import quote as q
    from xml.sax.saxutils import escape
    today = dt.datetime.now(KST).date().isoformat()
    urls = [("/", "daily", "1.0"), ("/market", "daily", "0.9"), ("/order", "weekly", "0.7"), ("/privacy", "yearly", "0.2")]
    urls += [("/item?name=" + q(x["name"]), "daily", "0.5") for x in S.active_catalog()]
    items = "".join(f"<url><loc>{escape(SITE_URL + u)}</loc><lastmod>{today}</lastmod><changefreq>{f}</changefreq><priority>{p}</priority></url>"
                    for u, f, p in urls)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{items}</urlset>'
    return Response(xml, media_type="application/xml")


@app.get("/healthz")
def healthz():
    return {"ok": True, "version": S.version(),
            "latest_auction_date": str(S.latest_auction_date())[:10]}


@app.get("/favicon.ico")
def favicon():
    return FileResponse(WEB / "static" / "logo.svg", media_type="image/svg+xml")


# 예전 Streamlit 주소 습관 대응
@app.get("/app/static/", include_in_schema=False)
def legacy_root():
    return RedirectResponse("/app/static/customer.html")


# ------------------------------------------------------------
# API: 시세
# ------------------------------------------------------------
@app.get("/api/price")
def api_price(name: str, grade: str, unit: str, purchase_date: str = ""):
    pdate = None
    if purchase_date:
        try:
            pdate = dt.date.fromisoformat(purchase_date)
        except ValueError:
            pdate = None
    data = S.price_detail(name, grade, unit, pdate)
    if not data:
        return JSONResponse({"ok": False, "message": "선택한 규격의 가격 데이터가 없습니다."}, status_code=404)
    return {"ok": True, **data}


# ------------------------------------------------------------
# API: 견적 요청
# ------------------------------------------------------------
_recent_submissions = {}


def _format_phone(raw):
    digits = re.sub(r"\D", "", str(raw or ""))
    if not re.fullmatch(r"01[016789]\d{7,8}", digits):
        return ""
    if len(digits) == 11:
        return f"{digits[:3]}-{digits[3:7]}-{digits[7:]}"
    return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"


def _clean_items(raw_items):
    """장바구니 품목을 정리하고, 참고가격은 서버에서 다시 계산합니다 (화면 값 조작 방지)."""
    items = []
    for row in (raw_items or [])[:100]:
        name = str(row.get("item", "")).strip()[:100]
        if not name:
            continue
        grade = str(row.get("grade", "") or "")[:20]
        unit = str(row.get("unit", "") or "")[:100]
        try:
            qty = int(row.get("quantity", 1) or 1)
        except (TypeError, ValueError):
            qty = 1
        qty = max(1, min(99999, qty))
        cat = S.find_catalog_item(name)
        if cat and cat.get("price_mode") == "manual":
            cur = S.manual_latest(name)
            ref_price = P.price_to_int(cur.get("price")) if cur else None
            ref_date = str(cur.get("effective_date", "")) if cur else ""
            ref_type = str(row.get("reference_type") or "직접 판매 기준가격")
            if ref_type not in ("직접 판매 기준가격", "직접관리 기준가격"):
                ref_type = "직접 판매 기준가격"
        else:
            ref_price, ref_date = S.current_reference(name, grade, unit) if (grade or unit) else (None, "")
            ref_type = "가락시장 참고 경락가"
        items.append({
            "item": name, "grade": grade, "unit": unit, "quantity": qty,
            "reference_price": ref_price, "reference_date": str(ref_date or "")[:10],
            "reference_type": ref_type[:80],
        })
    return items


@app.post("/api/quote")
async def api_quote(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "message": "요청 형식이 올바르지 않습니다."}, status_code=400)
    company = str(body.get("company_name", "")).strip()[:100]
    phone = _format_phone(body.get("phone"))
    if not company:
        return JSONResponse({"ok": False, "message": "상호명을 입력해 주세요."}, status_code=400)
    if not phone:
        return JSONResponse({"ok": False, "message": "휴대전화 번호를 확인해 주세요. 예: 010-0000-0000"}, status_code=400)
    if not body.get("privacy_consent"):
        return JSONResponse({"ok": False, "message": "견적 요청을 접수하려면 필수 개인정보 수집·이용 동의가 필요합니다."}, status_code=400)
    items = _clean_items(body.get("items"))
    if not items:
        return JSONResponse({"ok": False, "message": "장바구니에 품목을 한 개 이상 담아 주세요."}, status_code=400)
    request_id = str(body.get("request_id", ""))[:64]
    now_t = time.time()
    for k, (t, _) in list(_recent_submissions.items()):
        if now_t - t > 900:
            _recent_submissions.pop(k, None)
    if request_id and request_id in _recent_submissions:
        return {"ok": True, "quote_code": _recent_submissions[request_id][1], "duplicate": True}

    delivery_date = None
    if body.get("delivery_date"):
        try:
            delivery_date = dt.date.fromisoformat(str(body["delivery_date"])[:10]).isoformat()
        except ValueError:
            delivery_date = None
    now = dt.datetime.now(KST)
    kakao_ok = bool(body.get("marketing_kakao_consent"))
    sms_ok = bool(body.get("marketing_sms_consent"))
    code = f"Q{now.strftime('%y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
    payload = {
        "quote_code": code,
        "company_name": company,
        "contact_name": str(body.get("contact_name", "")).strip()[:50],
        "phone": phone,
        "delivery_date": delivery_date,
        "delivery_address": str(body.get("delivery_address", "")).strip()[:300],
        "request_note": str(body.get("request_note", "")).strip()[:1000],
        "items": items,
        "privacy_consent": True,
        "privacy_notice_version": QUOTE_PRIVACY_NOTICE_VERSION,
        "privacy_notice_text": QUOTE_PRIVACY_NOTICE,
        "privacy_consent_at": now.isoformat(),
        "marketing_kakao_consent": kakao_ok,
        "marketing_kakao_consent_at": now.isoformat() if kakao_ok else None,
        "marketing_sms_consent": sms_ok,
        "marketing_sms_consent_at": now.isoformat() if sms_ok else None,
        "marketing_notice_version": QUOTE_MARKETING_NOTICE_VERSION,
        "marketing_notice_text": QUOTE_MARKETING_NOTICE,
        "status": "new",
        "source": re.sub(r"[^0-9A-Za-z가-힣_.-]", "", request.cookies.get("tj_src", ""))[:40] or None,
    }
    try:
        rows = supabase_request("POST", "quote_requests", payload=payload, prefer="return=representation")
        if not isinstance(rows, list) or not rows:
            raise RuntimeError("견적 접수 결과를 확인할 수 없습니다.")
    except Exception as exc:
        print(f"[quote] 저장 실패: {exc}", flush=True)
        return JSONResponse({"ok": False, "message": "견적 요청 저장에 실패했습니다. 잠시 후 다시 시도하거나 전화로 문의해 주세요."}, status_code=500)
    if request_id:
        _recent_submissions[request_id] = (now_t, code)
    N.notify_new_quote(payload)  # 사장님 텔레그램으로 새 견적 알림 (실패해도 접수는 완료)
    return {"ok": True, "quote_code": code}


# ------------------------------------------------------------
# API: 내 견적 확인
# ------------------------------------------------------------
_lookup_log = defaultdict(deque)


@app.post("/api/quote-lookup")
async def api_quote_lookup(request: Request):
    regular = request.session.get("regular")
    try:
        body = await request.json()
    except Exception:
        body = {}
    phone = regular["phone"] if regular else _format_phone(body.get("phone"))
    if not phone:
        return JSONResponse({"ok": False, "message": "올바른 휴대전화 번호를 입력해 주세요."}, status_code=400)
    if not regular:
        # 번호를 바꿔 가며 남의 견적을 훑어보지 못하도록 10분에 8번까지만
        log = _lookup_log[_client_ip(request)]
        now_t = time.time()
        while log and now_t - log[0] > 600:
            log.popleft()
        if len(log) >= 8:
            return JSONResponse({"ok": False, "message": "조회를 너무 많이 하셨습니다. 10분 뒤에 다시 시도하거나 카카오톡으로 문의해 주세요."}, status_code=429)
        log.append(now_t)
    try:
        rows = supabase_request("GET", "quote_requests", params={
            "select": "quote_code,company_name,delivery_date,items,status,quote_total,quote_message,quote_prepared_at,created_at",
            "phone": f"eq.{phone}", "order": "created_at.desc", "limit": "20",
        }) or []
    except Exception:
        return JSONResponse({"ok": False, "message": "견적 정보를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요."}, status_code=500)
    out = []
    for r in rows:
        items = r.get("items") or []
        out.append({
            "quote_code": r.get("quote_code", ""),
            "company_name": r.get("company_name", ""),
            "day": _kst(r.get("created_at"), "%Y.%m.%d"),
            "status": STATUS_NAMES.get(str(r.get("status", "new")), "진행 상태 확인 중"),
            "status_key": str(r.get("status", "new")),
            "delivery_date": str(r.get("delivery_date") or "").replace("-", "."),
            "quote_total": r.get("quote_total"),
            "quote_message": r.get("quote_message") or "",
            "prepared_at": _kst(r.get("quote_prepared_at")),
            "items": [{"item": i.get("item", ""), "spec": " · ".join(x for x in [i.get("grade", ""), i.get("unit", "")] if x),
                       "quantity": i.get("quantity", ""),
                       "line_total": i.get("quote_line_total")} for i in items],
        })
    return {"ok": True, "quotes": out}


# ------------------------------------------------------------
# API: 단골 식당 로그인 (기존과 같은 방식: 전화번호 + 비밀번호, 5번 틀리면 15분 잠금)
# ------------------------------------------------------------
def _hash_pin(pin, salt_hex):
    return hashlib.pbkdf2_hmac("sha256", str(pin).encode("utf-8"), bytes.fromhex(salt_hex), 200_000).hex()


@app.post("/api/login")
async def api_login(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    phone = _format_phone(body.get("phone"))
    pin = str(body.get("pin") or "").strip()
    if not phone or not pin:
        return JSONResponse({"ok": False, "message": REGULAR_LOGIN_ERROR}, status_code=400)
    try:
        rows = supabase_request("GET", "regular_customers", params={"select": "*", "phone": f"eq.{phone}", "limit": "1"})
        if not rows:
            _hash_pin(pin, "00" * 16)
            return JSONResponse({"ok": False, "message": REGULAR_LOGIN_ERROR}, status_code=401)
        row = rows[0]
        now = dt.datetime.now(dt.timezone.utc)
        locked = row.get("locked_until")
        if locked:
            try:
                if dt.datetime.fromisoformat(str(locked).replace("Z", "+00:00")) > now:
                    return JSONResponse({"ok": False, "message": f"로그인 시도가 너무 많아 잠시 잠겼습니다. {REGULAR_LOCK_MINUTES}분 뒤에 다시 시도해 주세요."}, status_code=429)
            except ValueError:
                pass
        if not row.get("active", True):
            return JSONResponse({"ok": False, "message": REGULAR_LOGIN_ERROR}, status_code=401)
        if not hmac.compare_digest(_hash_pin(pin, row["pin_salt"]), row["pin_hash"]):
            fails = int(row.get("failed_attempts") or 0) + 1
            patch = {"failed_attempts": fails}
            if fails >= REGULAR_MAX_FAILS:
                patch = {"failed_attempts": 0,
                         "locked_until": (now + dt.timedelta(minutes=REGULAR_LOCK_MINUTES)).isoformat()}
            supabase_request("PATCH", "regular_customers", params={"id": f"eq.{row['id']}"}, payload=patch)
            return JSONResponse({"ok": False, "message": REGULAR_LOGIN_ERROR}, status_code=401)
        supabase_request("PATCH", "regular_customers", params={"id": f"eq.{row['id']}"},
                         payload={"failed_attempts": 0, "locked_until": None, "last_login_at": now.isoformat()})
    except Exception as exc:
        print(f"[login] 오류: {exc}", flush=True)
        return JSONResponse({"ok": False, "message": "로그인 중 문제가 발생했습니다. 잠시 후 다시 시도해 주세요."}, status_code=500)
    request.session["regular"] = {
        "id": row["id"], "company_name": row.get("company_name", ""), "contact_name": row.get("contact_name", ""),
        "phone": row.get("phone", ""), "delivery_address": row.get("delivery_address", ""),
    }
    return {"ok": True, "customer": request.session["regular"]}


@app.post("/api/logout")
def api_logout(request: Request):
    request.session.pop("regular", None)
    return {"ok": True}


@app.get("/api/me")
def api_me(request: Request, history: int = 0):
    regular = request.session.get("regular")
    if not regular:
        return {"ok": True, "customer": None}
    out = {"ok": True, "customer": regular, "orders": [], "history": None}
    try:
        orders = supabase_request("GET", "quote_requests", params={
            "select": "quote_code,created_at,items,status", "phone": f"eq.{regular['phone']}",
            "order": "created_at.desc", "limit": "5"}) or []
        out["orders"] = [{
            "quote_code": o.get("quote_code", ""), "day": _kst(o.get("created_at"), "%Y-%m-%d"),
            "items": [{"item": i.get("item", ""), "grade": i.get("grade", ""), "unit": i.get("unit", ""),
                       "quantity": i.get("quantity", 1)} for i in (o.get("items") or [])],
        } for o in orders]
    except Exception:
        out["orders_error"] = True
    if history:
        try:
            rows = supabase_request("GET", "quote_requests", params={
                "select": "quote_code,created_at,delivery_date,items,quote_total,status",
                "phone": f"eq.{regular['phone']}", "status": "eq.completed",
                "order": "created_at.desc", "limit": "200"}) or []
            by_date = {}
            for r in rows:
                day = str(r.get("delivery_date") or _kst(r.get("created_at"), "%Y-%m-%d"))
                by_date.setdefault(day, []).append(r)
            this_month = dt.datetime.now(KST).strftime("%Y-%m")
            month_rows = [r for d, rs in by_date.items() if d.startswith(this_month) for r in rs]
            days = []
            for day in sorted(by_date, reverse=True)[:60]:
                drs = by_date[day]
                days.append({
                    "day": day.replace("-", "."), "count": len(drs),
                    "total": sum(int(r.get("quote_total") or 0) for r in drs),
                    "orders": [{"quote_code": r.get("quote_code", ""), "quote_total": r.get("quote_total"),
                                "items": [{"item": i.get("item", ""),
                                           "spec": " ".join(x for x in [str(i.get("grade", "")).strip(), str(i.get("unit", "")).strip()] if x),
                                           "quantity": int(i.get("quantity", 1) or 1)} for i in (r.get("items") or [])]}
                               for r in drs],
                })
            out["history"] = {"month_count": len(month_rows),
                              "month_total": sum(int(r.get("quote_total") or 0) for r in month_rows),
                              "days": days}
        except Exception:
            out["history_error"] = True
    return out


@app.post("/api/reorder")
async def api_reorder(request: Request):
    """지난 주문 다시 담기: 가격은 지난번 값이 아니라 오늘 시세로 다시 조회합니다."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    items = []
    for e in (body.get("items") or [])[:100]:
        name = str(e.get("item", "")).strip()
        if not name:
            continue
        grade, unit = str(e.get("grade", "")), str(e.get("unit", ""))
        cat = S.find_catalog_item(name)
        if cat and cat.get("price_mode") == "manual":
            cur = S.manual_latest(name)
            price, date = (P.price_to_int(cur.get("price")), cur.get("effective_date", "")) if cur else (None, "")
            rtype = "직접 판매 기준가격"
        else:
            price, date = S.current_reference(name, grade, unit)
            rtype = "가락시장 참고 경락가"
        items.append({"item": name, "grade": grade, "unit": unit,
                      "quantity": max(1, min(99999, int(e.get("quantity", 1) or 1))),
                      "reference_price": price, "reference_date": date, "reference_type": rtype})
    return {"ok": True, "items": items}


# ------------------------------------------------------------
# 관리자 화면
# ------------------------------------------------------------
A.setup(render)
app.include_router(A.router)
