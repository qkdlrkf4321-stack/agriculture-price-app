# 농산물 시세 앱 배포 준비본

## 포함 파일

- `app.py`: 현재 앱과 Supabase 구매기록 저장 연결
- `prices_15days.json`: 배포 시점의 최근 15일 시세
- `requirements.txt`: 앱 의존성
- `supabase/schema.sql`: 구매기록 테이블과 최소 권한 설정
- `migrate_purchase_records.py`: 기존 로컬 구매기록을 한 번 옮기는 스크립트
- `update_market_data.py`: Seoul API key를 환경 변수에서 읽는 서버용 갱신 스크립트
- `.github/workflows/refresh-prices.yml`: 매일 오전 5:15 (한국 시간)에 가격 갱신 후 저장소에 반영
- `.streamlit/secrets.toml.example`: 비밀값 설정 예시

## 배포 전 순서

1. Supabase 프로젝트를 만들고 SQL Editor에서 `supabase/schema.sql`을 실행합니다. 새 프로젝트에서는 `purchase_records` 테이블을 Data API에 노출하도록 설정해야 할 수 있습니다.
2. `.streamlit/secrets.toml.example`을 복사해 `.streamlit/secrets.toml`을 만들고, Supabase Project URL과 서버용 Secret API key를 입력합니다. Secret key는 GitHub에 올리거나 채팅으로 보내지 마세요.
3. 로컬 `purchase_records.json`을 이 폴더에 복사한 뒤, `migrate_purchase_records.py`를 한 번 실행해 기존 기록을 Supabase로 옮깁니다. `.gitignore`가 이 파일과 비밀값 파일을 제외합니다.
4. 이 폴더 내용을 **private GitHub repository**에 올립니다. Streamlit Community Cloud가 그 private repository에 접근하도록 연결합니다.
5. GitHub repository Settings의 Actions secrets에 `SEOUL_API_KEY`를 추가합니다. 키 값은 Seoul API 키입니다. 워크플로가 매일 시세 JSON을 갱신하고 변경 사항을 커밋합니다.
6. Streamlit Community Cloud에서 `app.py`를 배포하고 앱 접근 권한을 private로 둡니다. App settings의 Secrets에 `.streamlit/secrets.toml` 내용을 붙여 넣습니다.

## 데이터 보호

구매기록 JSON과 Supabase secrets는 저장소에 올리지 않습니다. Supabase 키는 앱 서버의 Streamlit secrets에만 저장하고, 앱은 private으로 배포합니다. Cloud에서는 구매기록이 Supabase에 저장되므로 앱 재시작 후에도 유지됩니다.

Windows 작업 스케줄러는 기존 PC용입니다. Cloud의 가격 갱신은 GitHub Actions workflow가 담당합니다.
