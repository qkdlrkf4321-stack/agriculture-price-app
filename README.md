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
- `NHN_ALIMTALK_SENDER_KEY`: NHN에 등록·활성화한 풍경농산 카카오톡 채널 발신키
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

기존 `Refresh Garak market prices` 워크플로(`.github/workflows/refresh-prices.yml`)는 새 워크플로의 정기 실행이 안정적으로 확인될 때까지 유지합니다. 두 워크플로 중 기존 워크플로를 먼저 비활성화하지 마세요.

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

- 견적 회신은 고객이 직접 요청한 건에 한해 정보성 알림톡(NORMAL)으로 1회 발송합니다. 광고·할인·다른 품목 홍보는 해당 템플릿에 넣지 않습니다.
- NHN Cloud Notification Hub REST API를 사용합니다. User Access Key ID/Secret Access Key로 OAuth Bearer token을 발급하고, Notification Hub AppKey·발신키·승인된 템플릿 ID를 사용합니다.
- NHN Cloud 콘솔에서 Notification Hub를 활성화하고 풍경농산 카카오톡 채널 발신 프로필을 등록·활성화하세요. 이어서 docs/nhn-alimtalk-quote-template.md의 견적 회신 문구를 템플릿으로 등록해 카카오 검수 승인을 받아야 합니다.
- NHN Cloud API Security Settings에서 User Access Key ID/Secret Access Key를 발급하세요. Secret Access Key는 발급 직후만 확인할 수 있으므로 안전하게 보관하세요.
- 위 5개 설정값은 GitHub가 아닌 Streamlit Community Cloud > Manage app > Settings > Secrets에만 등록합니다. 앱은 키 값을 화면에 표시하지 않습니다.
- 최초 1회 Supabase SQL Editor에서 supabase/quote_alimtalk.sql을 실행하세요. 기존 quote_requests 테이블에 알림톡 상태 컬럼을 추가하고 quote_message_logs 발송 이력 테이블을 생성합니다.
- 관리자 견적 화면에서 실제 단가 입력·저장 후 '카카오 알림톡 발송'을 누르면 승인 템플릿으로 1건을 요청합니다. 고객이 요청한 견적 회신이므로 마케팅 수신 동의 여부와는 분리하며, 수탁자 NHN Cloud와 위탁 업무를 개인정보 수집·이용 안내에 표시합니다.
- 상태 'accepted'는 NHN Cloud가 발송 요청을 접수했다는 뜻이며, 고객 단말 최종 도착을 뜻하지 않습니다. 'unknown'은 네트워크 응답이 불확실하므로 NHN 발송 내역을 확인하기 전에는 재발송하지 않습니다.
- 현재 자동 SMS 대체 발송과 실제 배송결과 웹훅은 포함하지 않습니다. API 접수 결과·메시지 ID·실패/불확실 상태를 Supabase에 기록합니다.
- 카카오 검수 승인 여부와 NHN Cloud 요금은 콘솔/계약에서 확인한 뒤 운영을 시작하세요. 실제 메시지 단가는 사용량·계약 조건을 확인해야 하며 저장소에는 고정 가격을 기재하지 않습니다.

## Supabase 데이터 보호

`supabase/schema.sql`은 구매기록 테이블의 Row Level Security를 활성화하고 `service_role`에만 테이블 권한을 부여합니다. Supabase Secret key는 앱 서버의 Secrets에서만 읽고 브라우저나 공개 코드에 노출하지 않습니다.
