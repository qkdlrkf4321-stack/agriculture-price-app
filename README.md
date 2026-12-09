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

## Supabase 데이터 보호

`supabase/schema.sql`은 구매기록 테이블의 Row Level Security를 활성화하고 `service_role`에만 테이블 권한을 부여합니다. Supabase Secret key는 앱 서버의 Secrets에서만 읽고 브라우저나 공개 코드에 노출하지 않습니다.
