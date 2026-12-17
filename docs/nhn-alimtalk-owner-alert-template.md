# NHN Cloud 알림톡 템플릿: 사장님용 새 견적 알림

손님이 홈페이지에서 견적을 요청하면 **사장님(햇살팜) 휴대폰**으로 보내는 정보성 알림입니다.
손님용 견적 회신 템플릿(`햇살팜_견적회신`)과 별도로 등록합니다.

**템플릿 이름:** 햇살팜_새견적알림
**메시지 유형:** 기본형 (NORMAL, 정보성)
**채널:** ALIMTALK / 발신 프로필: 햇살팜 채널
**카테고리 예시:** 주문 관리 > 주문 접수 (또는 비슷한 '신규 주문/예약 접수' 항목)

## 본문 (그대로 복사해서 등록)

```text
[햇살팜 새 견적 알림]
#{company_name}에서 견적을 요청했습니다.

연락처: #{phone}
접수번호: #{quote_code}
희망 납품일: #{delivery_date}

요청 품목 (#{item_count}개)
#{items_summary}

요청사항: #{request_note}

관리자 화면에서 확인 후 회신해 주세요.
```

## 버튼 (선택, 넣으면 편함)

| 버튼 종류 | 버튼 이름 | 모바일 링크 | PC 링크 |
|---|---|---|---|
| 웹 링크 | 견적 확인하기 | https://www.todayjang.kr/admin/quotes | https://www.todayjang.kr/admin/quotes |

## 변수 설명

| 변수 | 들어가는 값 |
|---|---|
| `company_name` | 손님 상호 (담당자명) |
| `phone` | 손님 연락처 |
| `quote_code` | 접수번호 |
| `delivery_date` | 희망 납품일 (없으면 "미정") |
| `item_count` | 요청 품목 수 |
| `items_summary` | 품목·등급·규격·수량 (최대 10줄) |
| `request_note` | 요청사항 (없으면 "없음") |

`admin_url` 값도 함께 보내므로, 본문에 `#{admin_url}`을 넣고 싶으면 넣어도 됩니다.

## 등록 후 할 일

1. 카카오 검수 승인 후 템플릿 ID를 확인합니다.
2. Render → todayjang → Environment에 `NHN_OWNER_ALERT_TEMPLATE_ID` = 템플릿 ID 를 넣습니다.
   (알림 받을 번호를 바꾸려면 `OWNER_ALERT_PHONE`도 넣습니다. 기본값 010-9819-8543)
3. NHN 공통 키(`NHN_USER_ACCESS_KEY_ID`, `NHN_SECRET_ACCESS_KEY`, `NHN_NOTIFICATION_HUB_APP_KEY`, `NHN_ALIMTALK_SENDER_KEY`)도 Render에 있어야 합니다.
4. 관리자 화면 → 알림 탭 → **테스트 알림 보내기**로 확인합니다.

## 운영 원칙

- 받는 사람은 사장님(햇살팜) 번호만입니다. 손님에게는 보내지 않습니다.
- 광고·홍보 문구를 넣지 않습니다.
- 응답이 불확실할 때 중복 발송을 막기 위해 자동 재시도하지 않습니다. 알림이 안 오면 관리자 화면 '견적 요청'을 확인합니다.
