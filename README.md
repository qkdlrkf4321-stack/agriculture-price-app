# 농산물 시세 앱 운영 안내

## 서비스 운영 방식

- `app.py`를 Streamlit Community Cloud에서 실행합니다.
- 일반 방문자는 로그인 없이 시세 조회와 구매가격 비교를 사용할 수 있도록 공개합니다.
- 우측 상단 관리자 메뉴는 `admin_password` 또는 `ADMIN_PASSWORD`로 보호합니다.
- 구매기록 저장·조회·삭제는 관리자 로그인 세션에서만 허용합니다. 일반 방문자에게는 공용 구매기록을 노출하지 않습니다.
- 시세 데이터는 `prices_15days.json`, 수집 상태는 `price_update_status.json`에서 읽습니다.

## 비밀값 설정

비밀값은 GitHub 파일에 직접 입력하지 말고 실행 환경의 Secrets에만 등록합니다.

### Streamlit Community Cloud의 App Secrets

- `SEOUL_API_KEY`: 수동 시세 새로고침용 서울시 API 키
- `admin_password`: 관리자 메뉴 로그인 비밀번호
- `SUPABASE_URL`: Supabase 프로젝트 URL
- `SUPABASE_SECRET_KEY`: 서버에서만 사용하는 Supabase Secret key
- `NHN_USER_ACCESS_KEY_ID`: NHN Cloud API Security Settings에서 만든 User Access Key ID
- `NHN_SECRET_ACCESS_KEY`: 위 User Access Key의 Secret Access Key
- `NHN_NOTIFICATION_HUB_APP_KEY`: NHN Cloud Notification Hub 프로젝트 AppKey
- `NHN_ALIMTALK_SENDER_KEY`: NHN에 등록·활성화한 햇살팜 카카오톡 채널 발신키
- `NHN_ALIMTALK_TEMPLATE_ID`: 카카오 검수가 승인된 NORMAL 알림톡 견적 회신 템플릿 ID

### GitHub Actions Repository Secret

- `SEOUL_API_KEY`: 자동 가격 수집 스크립트가 사용하는 서울시 API 키

`.gitignore`에서 `.streamlit/secrets.toml`, `.env`, 로컬 구매기록 및 수동 가격 이력 파일을 제외합니다. 이 파일들을 공개 저장소에 커밋하지 마세요.

## 가격 자동 갱신

- 새 워크플로: `.github/workflows/daily-price-update.yml`
- 실행 예정 시각: 매일 한국시간 오전 5:37
- 수집 스크립트: `scripts/refresh_prices.py`
- 수집 결과: `prices_15days.json`, `price_update_status.json`
- `app.py` 또는 수집 스크립트/워크플로 변경 시 문법 검사를 포함한 검증 실행을 수행합니다.
- 수집 일부가 실패하면 기존 가격 데이터를 보존하고 상태 파일에 실패 내역을 기록합니다.

기존 `Refresh Garak market prices` 워크플로(05:15)는 새 워크플로(05:37, 19:07)가 안정적으로 동작하는 것을 확인하고 제거했습니다. 시세가 처음 확인된 시각은 `price_availability_log.json`에 기록됩니다.

## 데이터 기준

가락시장 판매 기준 가격은 해당 판매일에 적용할 직전 저녁 경매가격을 사용합니다. 휴장일이나 데이터 미수신일에는 가장 최근에 실제로 수집된 경매일을 기준으로 삼고, 화면의 경매 기준일과 판매 기준일을 구분해 표시합니다.


## 비회원 장바구니 및 견적 요청

- 방문자는 로그인 없이 품목 카드 또는 상세 화면에서 장바구니에 담을 수 있습니다.
- 장바구니는 브라우저 세션 동안 유지되며, 품목·등급·규격·수량과 참고 경락가격을 견적 요청에 담습니다.
- 상호명과 휴대전화 번호를 입력하고 필수 개인정보 수집·이용에 동의해야 견적을 접수할 수 있습니다.
- 카카오톡 광고성 메시지와 문자 광고성 메시지는 각각 별도 선택 동의이며, 미동의해도 견적 접수에는 영향이 없습니다.
- 견적 요청은 quote_requests 테이블에 저장되고 관리자 로그인 후 홈페이지의 '비회원 견적 요청 내역'에서 확인 및 상태 변경할 수 있습니다.
- 고객정보 테이블은 RLS를 활성화하고 service_role 외 anon 및 authenticated 역할의 접근을 차단합니다. Supabase Secret Key는 Streamlit 서버에서만 사용합니다.
- 최초 설정: Supabase SQL Editor에서 `supabase/quote_requests.sql`을 실행해 견적 테이블을 생성하세요. 이어서 `supabase/quote_pricing.sql`도 실행해야 관리자 견적 단가·메시지 저장 기능이 작동합니다. 이미 앞의 견적 테이블을 만들었다면 두 번째 SQL만 추가로 실행하면 됩니다.
- 화면에 표시되는 시세는 참고 경락가이며 확정 납품 단가가 아닙니다. 실제 견적은 담당자 확인 후 회신합니다.
- 개인정보 보유기간 안내는 견적 처리 완료 후 1년으로 설정되어 있습니다. 실제 운영 전 사업자/운영자 명칭, 개인정보 보호 담당 연락처, 보유기간 및 파기 절차를 사업 운영 기준에 맞게 최종 확인해야 합니다. 현재 코드에는 만료 데이터 자동 파기 스케줄이 포함되어 있지 않습니다.
- 광고 수신 동의는 현재 접수 시점의 동의 여부와 문구 버전을 기록합니다. 카카오톡/SMS 광고 발송 자동화 및 수신 철회 관리 기능은 별도 구현이 필요합니다.


## NHN Cloud 알림톡 견적 회신

### NHN Cloud / 카카오 사전 준비

1. NHN Cloud 콘솔에서 프로젝트를 만들고 Notification Hub를 활성화한 뒤 본인 인증을 완료합니다.
2. 카카오톡 채널 관리자센터에서 햇살팜 채널의 비즈니스 인증을 완료합니다. 채널 공개와 검색 허용을 켭니다.
3. NHN Cloud 콘솔 > Notification Hub > 발신 정보 > 발신 프로필 관리에서 채널 ID, 관리자 휴대전화, 카테고리를 입력하고 휴대전화 인증 토큰으로 발신 프로필을 등록합니다.
4. Notification Hub > 템플릿에서 docs/nhn-alimtalk-quote-template.md의 문구와 변수명을 이용해 ALIMTALK / NORMAL 견적 회신 템플릿을 등록하고 카카오 검수 승인을 받습니다. 승인 전에는 발송할 수 없습니다.
5. NHN Cloud 계정 메뉴 > API Security Settings에서 User Access Key ID / Secret Access Key를 발급합니다. Secret Access Key는 생성 직후 안전한 곳에 보관합니다.
6. Notification Hub 프로젝트 AppKey, 등록한 채널 Sender Key, 승인된 견적 템플릿 ID를 확인합니다.

### Streamlit Community Cloud Secrets

아래 키를 Manage app > Settings > Secrets에 등록합니다. 값은 절대로 GitHub에 커밋하지 마세요.

```toml
NHN_USER_ACCESS_KEY_ID = "NHN User Access Key ID"
NHN_SECRET_ACCESS_KEY = "NHN Secret Access Key"
NHN_NOTIFICATION_HUB_APP_KEY = "Notification Hub 프로젝트 AppKey"
NHN_ALIMTALK_SENDER_KEY = "등록된 카카오톡 채널 Sender Key"
NHN_ALIMTALK_TEMPLATE_ID = "카카오 승인 견적 템플릿 ID"
```

### 앱 / 데이터베이스 설정과 운영

- Supabase SQL Editor에서 supabase/quote_alimtalk.sql을 실행합니다. 이 SQL은 quote_requests에 알림톡 상태 컬럼을 추가하고 quote_message_logs 발송 이력 테이블을 생성합니다.
- 관리자 견적 화면에서 실제 판매단가를 입력하고 저장한 다음, '카카오 알림톡 발송' 버튼을 누릅니다. 고객이 요청한 견적 회신 1건만 NORMAL 템플릿으로 요청합니다.
- 알림톡 견적 회신은 고객의 별도 광고 수신 동의와 구분합니다. 견적 요청 시 받은 연락처는 견적 응대 목적에 사용하고, 상품 홍보를 섞지 않습니다. 개인정보 안내에는 수탁자 NHN Cloud 및 견적 회신 메시지 발송 위탁 업무가 표시됩니다.
- 'accepted'는 NHN Cloud가 발송 요청을 접수했다는 뜻이지 고객 단말에 전달되었다는 뜻은 아닙니다. 'unknown'은 요청 결과가 불확실하므로 NHN 콘솔에서 발송 내역을 확인하기 전에는 재발송하지 않습니다.
- 발송 요청 상태, NHN 메시지 ID, 응답/실패 정보는 Supabase quote_message_logs에 기록되며 관리자 화면에서 발송 이력을 확인할 수 있습니다.
- 자동 SMS 대체 발송과 최종 배달 결과 웹훅은 아직 포함하지 않습니다. SMS 대체 발송은 별도 동의·단가·정책을 확인한 뒤 구현합니다.
- NHN Cloud 알림톡 기본 일일 한도는 발신 프로필당 1,000건이며, 증액은 NHN Cloud 고객센터에 별도 문의해야 합니다.
- NHN Cloud 요금은 사용량 및 계약 조건을 확인해야 합니다. 실제 발송 전에 콘솔 또는 NHN Cloud로 견적을 확인하세요.


## Supabase 데이터 보호

`supabase/schema.sql`은 구매기록 테이블의 Row Level Security를 활성화하고 `service_role`에만 테이블 권한을 부여합니다. Supabase Secret key는 앱 서버의 Secrets에서만 읽고 브라우저나 공개 코드에 노출하지 않습니다.

## 고객 회원 및 1:1 문의 포털

- 고객용 화면: `static/customer.html` (Streamlit 정적 파일 경로 `/app/static/customer.html`)
- `.streamlit/config.toml`에서 `server.enableStaticServing = true`를 사용합니다.
- Supabase Auth의 Kakao Provider를 활성화하고 Redirect URL에 고객 포털 주소를 등록해야 카카오 로그인이 작동합니다.
- 고객 프로필, 대화방, 메시지는 `customer_profiles`, `customer_conversations`, `customer_messages`에 저장됩니다.
- 고객용 Data API는 publishable key와 RLS로 본인 데이터만 접근합니다. Streamlit의 Supabase Secret Key는 서버에만 보관합니다.
- 고객 알림톡은 별도 승인 템플릿 ID와 고객의 선택 동의가 확인된 뒤 연결합니다. 기존 견적 알림톡 템플릿을 임의로 재사용하지 않습니다.

- 카카오 고객 답변 알림톡은 별도 검수 승인된 템플릿을 사용합니다. Streamlit Secrets에 `NHN_CUSTOMER_MESSAGE_TEMPLATE_ID`를 추가로 등록해야 하며, 기존 견적 회신 템플릿과 공유하지 않습니다.
- 고객 답변 알림톡 템플릿 변수: `customer_name`, `message_preview`, `portal_url`. 예시 문구: "#{customer_name}님, 햇살팜에서 새 답변이 도착했습니다. 내용: #{message_preview} 홈페이지에서 확인해 주세요: #{portal_url}"
- Supabase Auth Kakao Provider 설정: Provider Client ID/Secret 입력, Kakao Developers Redirect URI는 `https://rkgkyrmtkklvmqkkghnr.supabase.co/auth/v1/callback`, 추가 허용 Redirect URL은 `https://agriculture-price-app-gagnahqmpestqsgiyyo9qw.streamlit.app/app/static/customer.html`입니다.

<!-- Render 자동 배포 확인용 -->


## 새 손님용 웹사이트 (web/, Streamlit 없이 동작)

Streamlit은 버튼을 누를 때마다 화면 전체를 다시 계산해서 느리고, 카카오톡 링크 미리보기에 "Streamlit"으로 표시됩니다.
그래서 손님이 보는 화면(소개 · 농산물 시세 · 주문/견적 · 장바구니 · 단골 로그인)을 일반 웹사이트로 옮겼습니다.

- 위치: `web/` (FastAPI + HTML). 시세 계산 코드는 `web/pricing.py`에 기존 app.py와 같은 내용으로 옮겼습니다.
  품목 설정(환산 계수·대표 규격 등)을 바꿀 때는 **app.py와 web/pricing.py 둘 다** 고쳐야 합니다 (관리자 화면을 옮길 때까지).
- 실행: `pip install -r web/requirements.txt` → `uvicorn web.main:app --host 0.0.0.0 --port $PORT`
- 환경변수: `SUPABASE_URL`, `SUPABASE_SECRET_KEY` (필수), `SITE_URL`(카톡 미리보기 주소, 기본 https://todayjang.kr), `SESSION_SECRET`(선택)
- 시세: GitHub의 최신 `prices_15days.json`을 10분마다 확인해 바뀌었을 때만 다시 읽습니다. 시세가 갱신돼도 재배포·재시작이 필요 없습니다.
- 품목 목록·직접 판매가·관리자 지정 사진: Supabase에서 1분마다 다시 읽습니다. 관리자 화면에서 바꾸면 1분 안에 반영됩니다.
- 장바구니는 손님 휴대폰 브라우저에 저장됩니다. 견적 요청은 기존과 같은 `quote_requests` 테이블·같은 동의 문구로 저장됩니다.
- 카카오톡 미리보기: 모든 페이지에 제목·설명·대표 이미지(`web/static/og.png`)가 들어 있습니다.
- 관리자 화면은 당분간 기존 Streamlit 주소에서 그대로 사용합니다 (같은 Supabase를 쓰므로 견적이 똑같이 보입니다).
- 기존 고객센터 페이지는 `/app/static/customer.html` 주소 그대로 제공합니다.
