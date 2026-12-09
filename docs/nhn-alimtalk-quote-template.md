# NHN Cloud AlimTalk template for customer-requested quotes

Use this as the proposed **NORMAL / information-only** template in NHN Cloud Notification Hub. Submit it for Kakao review and use it only after approval.

**Template name:** 풍경농산_견적회신  
**Message purpose:** NORMAL  
**Channel:** ALIMTALK  
**Sender profile type:** NORMAL

## Message body

```text
[풍경농산 견적 안내]
#{company_name}님, 요청하신 견적 신청에 대한 회신입니다.

#{quote_items}

총 견적금액: #{total_amount}원
납품 희망일: #{delivery_date}

※ 본 메시지는 고객님이 신청하신 견적에 대한 회신입니다.
문의: 010-9819-8543
```

## Template variables

| Variable | Description |
|---|---|
| `company_name` | Customer's business name |
| `quote_items` | Requested item, grade/specification, quantity, unit price, and line subtotal |
| `total_amount` | Sum of line subtotals (comma-separated digits) |
| `delivery_date` | Requested delivery date, or “별도 협의” |

## Important review and operating rules

- Do not add discounts, event announcements, new product promotions, or other advertising to this template.
- The message is intended as a one-time response to a specific quote request made by the recipient. The generated body states that basis explicitly.
- Do not repeatedly resend the same quote request. A revised quote should be sent only when the customer asks for a revision or otherwise requests it.
- The template must be approved by Kakao before the app can send it.
- Review the approved template text and variable names. The NHN_ALIMTALK_TEMPLATE_ID configured in Streamlit Secrets must be the ID for this approved template.
- An API acceptance response and message ID mean NHN accepted the send request; they do not, by themselves, prove final delivery to the customer's device.
