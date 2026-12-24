"""오늘장 시세 계산 로직.

기존 Streamlit app.py의 품목 설정·대표 규격·참고 경락가 계산·사진 연결 코드를
계산 결과가 똑같도록 그대로 옮겼습니다. (Streamlit 화면 코드만 뺐습니다.)
품목 설정을 바꿀 때는 이 파일을 고치면 됩니다.
"""
import re

import pandas as pd

# 시세 데이터(DataFrame)와 품목별 행 묶음은 web/prices.py가 채웁니다.
df = pd.DataFrame()
_df_item_groups = {}


def normalize_grade(value):
    """공식 보고서와 서울시 API의 중간등급 명칭을 통일합니다."""
    grade = str(value or "").strip()
    return "중" if grade == "보통" else grade

# ============================================================
# 화면에 보여줄 품목
# ============================================================

TARGET_ITEMS = [
    "양파",
    "대파",
    "감자",
    "당근",
    "배추",
    "무",
    "양배추",
    "오이",
    "애호박",
    "시금치",
    "상추",
    "깻잎",
    "부추",
    "열무",
    "얼갈이",
    "브로콜리",
    "피망",
    "파프리카",
    "청양고추", "풋고추", "꽈리고추", "홍고추", "쪽파", "실파", "마늘", "생강",
    "깐마늘", "마늘쫑", "느타리버섯", "팽이버섯", "새송이버섯", "표고버섯", "양송이버섯",
    "청상추", "적상추", "로메인상추", "치커리", "깻잎순", "미나리", "쑥갓", "근대", "아욱",
    "냉이", "달래", "고사리", "취나물", "참나물", "청경채", "유채나물", "알배기배추", "봄동",
    "고구마", "연근", "콜라비", "비트", "적채", "케일", "셀러리", "가지", "풋호박", "단호박",
    "주키니호박", "아스파라거스", "방울양배추", "목이버섯", "만가닥버섯", "노루궁뎅이버섯",
]

# 과일 카테고리 전용 품목: 시장 요약의 기존 채소 기준 품목에는 섞지 않습니다.
FRUIT_ITEMS = [
    "감귤", "단감", "블루베리", "체리", "키위", "다래",
    "바나나", "곶감", "사과", "포도", "배", "만감",
    "딸기", "토마토", "방울토마토",
]


# 사용자가 보는 이름 → 서울 데이터의 실제 품목명
ITEM_ALIASES = {
    "오이 박스 (특) (50개입)": ["백다다기오이"],
    "케일 (2kg)": ["케일"],
    "오이 박스 (상) (50개입)": ["백다다기오이"],
    "오이": ["백다다기오이"],
    "대파": ["대파(일반)", "대파"],
    "부추": ["부추(일반)", "부추"],
    "얼갈이": ["배추얼갈이", "얼갈이"],
    "피망": ["피망", "청피망"],
    "파프리카": ["파프리카"],
    "토마토": ["토마토"],
    "방울토마토": ["방울토마토(일반)"],
    "딸기": ["딸기"],
    # 공식 가락시장 데이터에서 최근 실제 확인된 고유 명칭만 연결합니다.
    "블루베리": ["블루베리 국산"],
    "키위": ["그린키위 국산"],
    "바나나": ["바나나 수입"],
    "만감": ["만감 한라봉"],
}


# 대표 규격 우선순위
PREFERRED_UNITS = {
    "오이 박스 (특) (50개입)": ["50개"],
    "오이 박스 (상) (50개입)": ["50개"],
    "케일 (2kg)": ["2키로상자"],
    "양파": ["15키로", "12키로", "20키로", "10키로"],
    "대파": ["1키로단", "1단", "2키로", "5키로"],
    "당근": ["20키로상자", "10키로상자", "10키로"],
    "배추": ["8키로상자", "8키로", "10키로", "12키로"],
    "무": ["20키로", "10키로", "5키로"],
    "양배추": ["8키로망", "8키로", "10키로"],
    "오이": ["50개", "100개"],
    "애호박": ["20개"],
    "시금치": ["4키로", "2키로", "1키로"],
    "상추": ["4키로", "2키로", "1키로"],
    "깻잎": ["100속", "50속"],
    "부추": ["500그람단", "500g단"],
    "열무": ["4키로상자", "2키로상자"],
    "얼갈이": ["4키로상자", "8키로상자"],
    "브로콜리": ["8키로상자", "10키로상자"],
    "피망": ["10키로상자"],
    "파프리카": ["5키로상자", "10키로상자"],
    "토마토": ["10키로상자", "5키로상자"],
    # 최근 공식 보고서에 존재하는 실제 규격을 우선 선택합니다.
    "감귤": ["5키로상자", "3키로상자", "10키로상자"],
    "블루베리": ["1키로"],
    "키위": ["10키로상자"],
    "바나나": ["13키로상자", "7키로상자"],
    "사과": ["10키로상자"],
    "만감": ["3키로상자", "9키로상자"],
    "딸기": ["2키로상자"],
    "방울토마토": ["5키로상자"],
}


# 사용자 확인을 마친 실제 판매 품목 → 가락시장 API 품목명 매핑
# API에서 아직 최근 거래가 확인되지 않은 품목은 정확한 표준명으로만 연결해 두며,
# 비슷한 품목으로 임의 대체하지 않습니다.
ITEM_ALIASES.update({
    "감자 (왕왕) (10kg)": ["감자"],
    "감자 (왕왕) (20kg)": ["감자"],
    "감자 (왕특) (10kg)": ["감자"],
    "감자 (왕특) (20kg)": ["감자"],
    "조림 감자 (10kg)": ["감자"],
    "조림 감자 (20kg)": ["감자"],
    "취나물 (4kg)": ["취나물"],
    "참나물 (4kg)": ["참나물"],
    "박스 미나리 (4kg)": ["돌미나리"],
    "로메인 상추 (4kg)": ["청상추"],
    "방풍나물 (2kg)": ["방풍나물"],
    "세발나물 (4kg)": ["세발나물"],
    "비름나물 (4kg)": ["비름"],
    "톳나물 (4kg)": ["톳나물"],
    "돗나물 (4kg)": ["돈나물", "돌나물"],
    "쑥갓 (4kg)": ["쑥갓"],
    "박스 얼무 (4kg)": ["열무"],
    "꽃 쫑상추 (4kg)": ["쫑상추"],
    "청 쫑상추 (4kg)": ["쫑상추"],
    "깻순 / 박스": ["깻잎순"],
    "부추 - 식당용": ["부추(일반)"],
    "부추 - 공장용": ["부추(일반)"],
    "적근대 (2kg)": ["적근대"],
    "적치커리 (2kg)": ["치커리(적)", "레드 치커리"],
    "적겨자 ( 2kg )": ["적겨자"],
    "청겨자 (2kg)": ["청겨자"],
    "쌈추 (1kg)": ["쌈배추"],
    "비타민 ( 2kg )": ["비타민"],
    "당귀 (1kg)": ["당귀잎"],
    "로즈 (1kg)": ["로즈"],
    "쌈샐러리 (2kg)": ["쌈 셀러리"],
    "오크리프 (2kg)": ["오크리프"],
    "적로메인 (2kg)": ["적로메인"],
    "통로메인 (2kg)": ["통로메인"],
    "치콘": ["치콘"],
    "공심채 (1kg)": ["공심채"],
    "바질 (1kg)": ["바실"],
    "알배기, 특 (국산 / 12개입)": ["알배기배추"],
    "알배기, 상 (12개입)": ["알배기배추"],
    "양상추 ( 수입 / 12개입 )": ["양상추 수입"],
    "청경채 (4kg)": ["청경채"],
    "청경채 소분 (1kg)": ["청경채"],
    "시금치 (4kg)": ["시금치"],
    "시금치 소분 (1kg)": ["시금치"],
    "근대 (4kg)": ["근대"],
    "아욱 (4kg)": ["아욱"],
    "치커리 (2kg)": ["치커리(일반)"],
    "치커리 소분 (1kg)": ["치커리(일반)"],
    "박스 얼갈이 (4kg)": ["배추얼갈이"],
    "박스 얼갈이 소분 (1kg)": ["배추얼갈이"],
    "박스 얼무 소분 (1kg)": ["열무"],
    "양상추 ( 국산 / 12개입 )": ["양상추(일반)"],
    "양상추 소분 (1통)": ["양상추(일반)"],
    "인큐 애호박 (특) (20개입)": ["애호박"],
    "인큐 애호박 (상) (20개입)": ["애호박"],
    "인큐 애호박 소분 (1개)": ["애호박"],
    "대파 / 잔단 (1kg)": ["대파(일반)"],
    "흙당근(20kg)": ["당근"],
    "흙쪽파": ["쪽파"],
    "표고버섯(수입) (4kg)": ["생표고 수입"],
    "표고버섯 소분 (1kg)": ["생표고 수입"],
    "느타리 (2kg)": ["느타리버섯"],
    "새송이 (특) (2kg)": ["새송이버섯"],
    "고구마 줄기, A급 (10kg)": ["생고구마순"],
    "고구마 줄기, A급 (1kg)": ["생고구마순"],
    "홍고추 소분 (1kg)": ["홍고추"],
    "청피망 소분 (1kg)": ["청피망"],
    "청양 (특) (10kg)": ["청양고추"],
    "청양 (상) (10kg)": ["청양고추"],
    "청양 소분 (1kg)": ["청양고추"],
    "롱그린 1kg 소분": ["롱그린고추"],
    "아삭이 소분 (1kg)": ["오이맛고추"],
    "꽈리 소분 (1kg)": ["꽈리고추"],
    "고수 (단)": ["고수"],
    "봄동 (10kg)": ["봄동배추"],
    "배추/3개입/망": ["배추"],
    "배추(작업망)/3개입/망": ["배추"],
    "배추 / (1통)": ["배추"],
    "봄동": ["봄동배추"],
    "양배추 (3입) (국산)": ["양배추"],
    "양배추 소분 (1통)": ["양배추"],
    "깐양배추 (3입) (국산)": ["양배추"],
    "적채": ["빨간양배추 국산"],
    "적채 / 박스 (국산)": ["빨간양배추 국산"],
    "적채 소분 (1통)": ["빨간양배추 국산"],
    "브로컬리 (국산)/박스": ["브로콜리 국산"],
    "브로컬리 (수입)(28개입/박스)": ["브로콜리 수입"],
    "브로컬리 소분(1개)": ["브로콜리 수입"],
    "봄동 (15kg)": ["봄동배추"],
    "백오이 소분 (1개)": ["백다다기오이"],
    "청오이 (상)": ["취청오이"],
    "청오이 (특)": ["취청오이"],
    "청오이 소분 (1개)": ["취청오이"],
    "가지 (상)": ["가지"],
    "가지 (특)": ["가지"],
    "누드애호박": ["누드애호박"],
    "쥬키니 호박 (상) (10kg)": ["쥬키니호박"],
    "쥬키니 호박 (특) (10kg)": ["쥬키니호박"],
    "쥬키니 소분 (1kg)": ["쥬키니호박"],
    "단호박 (7~8수)": ["단호박(일반)"],
    "청양(반홍) (10kg)": ["청양고추"],
    "롱그린 (상) (10kg)": ["롱그린고추"],
    "롱그린 (특) (10kg)": ["롱그린고추"],
    "아삭이 (상) (10kg)": ["오이맛고추"],
    "아삭이 (특) (10kg)": ["오이맛고추"],
    "꽈리 (4kg)": ["꽈리고추"],
    "꽈리 (상) (4kg)": ["꽈리고추"],
    "청피망(상) (10kg)": ["청피망"],
    "청피망(특) (10kg)": ["청피망"],
    "홍피망 소분 (1kg)": ["홍피망"],
    "홍파프리카 (상)": ["빨강 파프리카"],
    "홍파프리카 (특)": ["빨강 파프리카"],
    "홍파프리카": ["빨강 파프리카"],
    "노랑 파프리카 (상)": ["노랑 파프리카"],
    "노랑 파프리카 (특)": ["노랑 파프리카"],
    "노랑 파프리카": ["노랑 파프리카"],
    "팽이버섯": ["팽이버섯"],
    "황소팽이(34개입)": ["황소팽이"],
    "새송이 (특2) (2kg)": ["새송이버섯"],
    "봉지 새송이 (10봉) (4kg)": ["새송이버섯"],
    "총알 새송이 (2kg / 중간사이즈)": ["총알새송이"],
    "만가닥(갈색)": ["갈색만가닥버섯"],
    "만가닥(흰색)": ["흰색만가닥버섯"],
    "햇무(큰무)": ["무"],
    "무 소분 (1개)": ["무"],
    "양파/수입(큰다마/15kg)": ["양파 수입"],
    "양파/국산(큰사이즈/15kg)": ["양파"],
    "양파/국산(중간사이즈/15kg)": ["양파"],
    "오이 박스 (상) (50개입)": ["백다다기오이"],
    "오이 박스 (특) (50개입)": ["백다다기오이"],
    "쪽갓4kg": ["쑥갓"],
    "쪽갓 (4kg)": ["쑥갓"],
    "꽃상추 (보통잎 / 4kg / A급)": ["상추 포기찹"],
    "꽃상추 (작은잎 / 4kg / A급)": ["상추 포기찹"],
    "꽃상추 소분 (보통잎 / 1kg / A급)": ["상추 포기찹"],
    "팩느타리 (2kg)": ["맛느타리버섯", "맛느타리", "맛타리"],
    "튀김용 밤 고구마": ["고구마"],
    "튀김용 호박 고구마": ["호박밤 고구마"],
    "세척당근/수입(10kg)": ["당근 수입"],
    "깐쪽파": ["깐쪽파"],
})

# 사용자가 별도 가격관리를 지정한 품목은 가락시장 시세에 자동 연결하지 않습니다.
MANUAL_PRICE_ITEMS = {
    "적로메인 (2kg)",
    "쌈샐러리 (2kg)",
    "누드애호박",
    "황소팽이(34개입)",
    "총알 새송이 (2kg / 중간사이즈)",
    "취나물 (4kg)",
    "쫑취나물",
}

# 판매 품목별 등급을 사용자가 지정한 경우 자동 대표등급 선택에 우선 적용합니다.
ITEM_GRADE_OVERRIDES = {
    "꽃상추 (보통잎 / 4kg / A급)": "하",
    "꽃상추 (작은잎 / 4kg / A급)": "상",
    "꽃상추 소분 (보통잎 / 1kg / A급)": "상",
    "부추 - 공장용": "하",
    "꽈리 (상) (4kg)": "상",
    "양파/수입(큰다마/15kg)": "상",
    "양파/국산(큰사이즈/15kg)": "특",
    "양파/국산(중간사이즈/15kg)": "상",
}

# API 규격이 판매 규격과 다를 때만 명시적으로 환산합니다.
PREFERRED_UNITS.update({
    "취나물 (4kg)": ["4키로상자"],
    "참나물 (4kg)": ["4키로"],
    "박스 미나리 (4kg)": ["4키로상자"],
    "로메인 상추 (4kg)": ["4키로상자"],
    "방풍나물 (2kg)": ["2키로상자"],
    "세발나물 (4kg)": ["4키로상자"],
    "비름나물 (4kg)": ["4키로상자"],
    "톳나물 (4kg)": ["4키로상자"],
    "쑥갓 (4kg)": ["4키로상자"],
    "박스 얼무 (4kg)": ["4키로상자"],
    "꽃 쫑상추 (4kg)": ["4키로상자"],
    "청 쫑상추 (4kg)": ["4키로상자"],
    "꽃상추 소분 (보통잎 / 1kg / A급)": ["4키로상자"],
    "돗나물 (4kg)": ["4키로"],
    "깻순 / 박스": ["4키로상자"],
    "부추 - 식당용": ["500그람단", "500g단"],
    "부추 - 공장용": ["500그람단", "500g단"],
    "적근대 (2kg)": ["2키로상자"],
    "적치커리 (2kg)": ["2키로상자"],
    "적겨자 ( 2kg )": ["2키로상자"],
    "청겨자 (2kg)": ["2키로상자"],
    "쌈추 (1kg)": ["1키로"],
    "비타민 ( 2kg )": ["2키로상자"],
    "당귀 (1kg)": ["1키로"],
    "로즈 (1kg)": ["1키로"],
    "쌈샐러리 (2kg)": ["2키로상자"],
    "오크리프 (2kg)": ["2키로상자"],
    "적로메인 (2kg)": ["2키로상자"],
    "통로메인 (2kg)": ["2키로상자"],
    "와일드루꼴라(1kg)": ["1키로상자"],
    "공심채 (1kg)": ["1키로"],
    "바질 (1kg)": ["1키로상자"],
    "청경채 (4kg)": ["4키로상자"],
    "청경채 소분 (1kg)": ["4키로상자"],
    "시금치 (4kg)": ["4키로상자"],
    "시금치 소분 (1kg)": ["500g단", "500그램단"],
    "근대 (4kg)": ["4키로상자"],
    "아욱 (4kg)": ["4키로상자"],
    "치커리 (2kg)": ["2키로상자"],
    "치커리 소분 (1kg)": ["2키로상자"],
    "박스 얼갈이 (4kg)": ["4키로상자"],
    "박스 얼갈이 소분 (1kg)": ["4키로상자"],
    "박스 얼무 소분 (1kg)": ["4키로상자"],
    "양상추 ( 국산 / 12개입 )": ["12개"],
    "양상추 소분 (1통)": ["12개"],
    "인큐 애호박 (특) (20개입)": ["20개"],
    "인큐 애호박 (상) (20개입)": ["20개"],
    "인큐 애호박 소분 (1개)": ["20개"],
    "대파 / 잔단 (1kg)": ["1키로단"],
    "흙당근(20kg)": ["20키로상자"],
    "흙쪽파": ["10키로상자"],
    "표고버섯(수입) (4kg)": ["4키로상자"],
    "표고버섯 소분 (1kg)": ["4키로상자"],
    "느타리 (2kg)": ["2키로상자"],
    "새송이 (특) (2kg)": ["2키로상자"],
    "고구마 줄기, A급 (10kg)": ["10키로상자"],
    "고구마 줄기, A급 (1kg)": ["10키로상자"],
    "홍고추 소분 (1kg)": ["10키로상자"],
    "청피망 소분 (1kg)": ["10키로상자"],
    "청양 (특) (10kg)": ["10키로상자"],
    "청양 (상) (10kg)": ["10키로상자"],
    "청양 소분 (1kg)": ["10키로상자"],
    "롱그린 1kg 소분": ["10키로상자"],
    "아삭이 소분 (1kg)": ["10키로상자"],
    "꽈리 소분 (1kg)": ["4키로상자"],
    "고수 (단)": ["4키로상자"],
    "봄동 (10kg)": ["15키로상자"],
    "배추/3개입/망": ["10키로그물망"],
    "배추(작업망)/3개입/망": ["10키로그물망"],
    "배추 / (1통)": ["10키로그물망"],
    "봄동": ["15키로상자"],
    "양배추 (3입) (국산)": ["8키로그물망"],
    "양배추 소분 (1통)": ["8키로그물망"],
    "깐양배추 (3입) (국산)": ["8키로그물망"],
    "적채": ["8키로상자"],
    "적채 / 박스 (국산)": ["8키로상자"],
    "적채 소분 (1통)": ["8키로상자"],
    "브로컬리 (국산)/박스": ["8키로상자"],
    "브로컬리 (수입)(28개입/박스)": ["8키로상자"],
    "브로컬리 소분(1개)": ["8키로상자"],
    "봄동 (15kg)": ["15키로상자"],
    "백오이 소분 (1개)": ["50개"],
    "청오이 (상)": ["50개"],
    "청오이 (특)": ["50개"],
    "청오이 소분 (1개)": ["50개"],
    "가지 (상)": ["5키로상자"],
    "가지 (특)": ["5키로상자"],
    "쥬키니 호박 (상) (10kg)": ["10키로상자"],
    "쥬키니 호박 (특) (10kg)": ["10키로상자"],
    "쥬키니 소분 (1kg)": ["10키로상자"],
    "단호박 (7~8수)": ["8키로망대", "8키로그물망"],
    "아삭이 (상) (10kg)": ["10키로상자"],
    "아삭이 (특) (10kg)": ["10키로상자"],
    "꽈리 (4kg)": ["4키로상자"],
    "꽈리 (상) (4kg)": ["4키로상자"],
    "청피망(상) (10kg)": ["10키로상자"],
    "청피망(특) (10kg)": ["10키로상자"],
    "홍피망 소분 (1kg)": ["10키로상자"],
    "홍파프리카 (상)": ["5키로상자"],
    "홍파프리카 (특)": ["5키로상자"],
    "홍파프리카": ["5키로상자"],
    "노랑 파프리카 (상)": ["5키로상자"],
    "노랑 파프리카 (특)": ["5키로상자"],
    "노랑 파프리카": ["5키로상자"],
    "팽이버섯": ["5키로상자"],
    "알배기, 특 (국산 / 12개입)": ["8키로상자"],
    "알배기, 상 (12개입)": ["8키로상자"],
    "양상추 ( 수입 / 12개입 )": ["8키로상자", "7.5키로상자"],
    "새송이 (특2) (2kg)": ["2키로상자"],
    "봉지 새송이 (10봉) (4kg)": ["4키로상자"],
    "햇무(큰무)": ["20키로상자"],
    "무 소분 (1개)": ["20키로상자"],
    "양파/수입(큰다마/15kg)": ["1키로"],
    "양파/국산(큰사이즈/15kg)": ["15키로"],
    "양파/국산(중간사이즈/15kg)": ["15키로"],
    "튀김용 밤 고구마": ["10키로상자"],
    "튀김용 호박 고구마": ["10키로상자"],
    "세척당근/수입(10kg)": ["10키로상자"],
    "깐쪽파": ["10키로상자"],
})

PRICE_MULTIPLIERS = {
    "백오이 소분 (1개)": 1 / 50,
    "가지 (상)": 2,
    "가지 (특)": 2,
    "청오이 소분 (1개)": 1 / 50,

    "홍피망 소분 (1kg)": 1 / 10,
    "양파/수입(큰다마/15kg)": 15,
    "청경채 소분 (1kg)": 1 / 4,
    "시금치 소분 (1kg)": 2,
    "치커리 소분 (1kg)": 1 / 2,
    "박스 얼갈이 소분 (1kg)": 1 / 4,
    "박스 얼무 소분 (1kg)": 1 / 4,
    "양상추 소분 (1통)": 1 / 12,
    "인큐 애호박 소분 (1개)": 1 / 20,
    "표고버섯 소분 (1kg)": 1 / 4,
    "고구마 줄기, A급 (1kg)": 1 / 9,
    "홍고추 소분 (1kg)": 1 / 9,
    "청피망 소분 (1kg)": 1 / 9,
    "청양 소분 (1kg)": 1 / 9,
    "롱그린 1kg 소분": 1 / 9,
    "아삭이 소분 (1kg)": 1 / 9,
    "꽈리 소분 (1kg)": 1 / 4,
    "쥬키니 소분 (1kg)": 1 / 9,
    "꽃상추 소분 (보통잎 / 1kg / A급)": 1 / 3,
}

# 시장 시세에 (곱하기, 더하기)를 적용해 판매가를 만드는 품목: 판매가 = 시세 × 곱 + 더함
PRICE_ADJUSTMENTS = {
    "배추(작업망)/3개입/망": (1.0, 3000),   # 배추 3개입 망 시세 + 3,000원
    "배추 / (1통)": (1 / 3, 1000),          # 배추 3개입 망 시세 ÷ 3 + 1,000원
    "봄동 (10kg)": (2 / 3, 0),              # 봄동 15kg 시세 × 2/3
    "고수 (단)": (1 / 10, 0),               # 고수 4키로 1박스(10단) 시세 ÷ 10
    "무 소분 (1개)": (1 / 8, 0),            # 햇무(큰무) 20kg 시세 ÷ 8
    "양배추 소분 (1통)": (1 / 3, 1000),     # 양배추 3입 시세 ÷ 3 + 1,000원
    "깐양배추 (3입) (국산)": (1.0, 2500),   # 양배추 3입 시세 + 2,500원
    "적채 소분 (1통)": (1 / 4, 0),          # 빨간양배추 1박스(6입) 시세 ÷ 4
    "브로컬리 소분(1개)": (1 / 28, 500),    # 수입 브로콜리 1박스(28입) 시세 ÷ 28 + 500원
}

# 감자 10kg는 동일 품종·등급의 20kg 경매가를 기준으로 환산합니다.
POTATO_10KG_ITEMS = {
    "감자 (왕왕) (10kg)",
    "감자 (왕특) (10kg)",
    "조림 감자 (10kg)",
}
POTATO_20KG_UNIT = "20키로상자"
POTATO_MARKET_ITEMS = POTATO_10KG_ITEMS | {
    "감자 (왕왕) (20kg)",
    "감자 (왕특) (20kg)",
    "조림 감자 (20kg)",
}
PREFERRED_UNITS.update({item: [POTATO_20KG_UNIT] for item in POTATO_MARKET_ITEMS})

# 판매 규격과 API 규격이 다르거나 단위 구분이 중요한 품목은 임의 대체를 금지합니다.
STRICT_UNIT_ITEMS = {"깻바라 (박스)", "가지 (상)", "가지 (특)", "꽃상추 소분 (보통잎 / 1kg / A급)", "쥬키니 소분 (1kg)", "알배기, 특 (국산 / 12개입)", "알배기, 상 (12개입)", "양상추 ( 수입 / 12개입 )", "팽이버섯", "감자 (왕왕) (10kg)", "감자 (왕왕) (20kg)", "감자 (왕특) (10kg)", "감자 (왕특) (20kg)", "조림 감자 (10kg)", "조림 감자 (20kg)"}

# API 규격과 판매 규격이 다른 품목은 시세 참고용으로만 사용하며, 구매가격 비교에는 사용하지 않습니다.
REFERENCE_ONLY_ITEMS = {"알배기, 특 (국산 / 12개입)", "알배기, 상 (12개입)", "양상추 ( 수입 / 12개입 )", "팽이버섯"}

DISPLAY_UNITS = {
    "배추(작업망)/3개입/망": "3개입 1망",
    "배추/3개입/망": "3개입 1망",
    "배추 / (1통)": "1통",
    "고수 (단)": "1단",
    "봄동 (10kg)": "10kg",
    "적채 소분 (1통)": "1통",
    "양배추 (3입) (국산)": "3입 1망",
    "깐양배추 (3입) (국산)": "3입 1망",
    "양배추 소분 (1통)": "1통",
    "무 소분 (1개)": "1개",
    "브로컬리 소분(1개)": "1개",
    "감자 (왕왕) (10kg)": "10kg",
    "감자 (왕특) (10kg)": "10kg",
    "조림 감자 (10kg)": "10kg",
    "백오이 소분 (1개)": "1개",
    "청오이 소분 (1개)": "1개",
    "로메인 상추 (4kg)": "4kg",
    "홍피망 소분 (1kg)": "1kg",
    "가지 (상)": "10kg",
    "가지 (특)": "10kg",
    "양파/수입(큰다마/15kg)": "15kg",
    "양파/국산(큰사이즈/15kg)": "15kg",
    "양파/국산(중간사이즈/15kg)": "15kg",
    "조림 감자 (10kg)": "10kg",
    "청경채 소분 (1kg)": "1kg",
    "시금치 소분 (1kg)": "1kg",
    "치커리 소분 (1kg)": "1kg",
    "박스 얼갈이 소분 (1kg)": "1kg",
    "박스 얼무 소분 (1kg)": "1kg",
    "양상추 소분 (1통)": "1통",
    "인큐 애호박 소분 (1개)": "1개",
    "표고버섯 소분 (1kg)": "1kg",
    "고구마 줄기, A급 (1kg)": "1kg",
    "홍고추 소분 (1kg)": "1kg",
    "청피망 소분 (1kg)": "1kg",
    "청양 소분 (1kg)": "1kg",
    "롱그린 1kg 소분": "1kg",
    "아삭이 소분 (1kg)": "1kg",
    "꽈리 소분 (1kg)": "1kg",
    "쥬키니 소분 (1kg)": "1kg",
    "꽃상추 소분 (보통잎 / 1kg / A급)": "1kg",
}


# ============================================================
# 품목 카탈로그 / 카테고리 / 직접 입력 가격
# ============================================================
# 실제 운영 품목 엑셀의 카테고리 순서와 명칭을 그대로 사용합니다.
CATEGORY_LIST = [
    "야채나물", "상추/깻잎/부추", "알배기/배추/봄동",
    "양상추/브로커리/적채", "특수채소", "오이/호박/가지", "고추",
    "버섯", "양배추/양파/무", "감자/고구마/당근", "대파/쪽파/실파",
    "콩나물/숙주/두부/묵/반찬", "마늘/생강", "나물/해조류", "계란",
]
# 오늘의 세일상품: 카테고리 탭에서는 맨 앞에 보이고, 첫 화면에는 이 카테고리 품목이 나옵니다.
SALE_CATEGORY = "오늘의 세일상품"
CATEGORY_LIST = CATEGORY_LIST + [SALE_CATEGORY]   # 품목 등록·수정 화면의 선택지(기존 기본값 순서는 유지)
CATEGORY_OPTIONS = ["전체", SALE_CATEGORY] + [c for c in CATEGORY_LIST if c != SALE_CATEGORY]
CATEGORY_MAP = {
    "감자":"감자/고구마/당근", "고구마":"감자/고구마/당근", "당근":"감자/고구마/당근",
    "계란":"계란",
    "청양고추":"고추", "풋고추":"고추", "오이맛고추":"고추", "꽈리고추":"고추", "홍고추":"고추", "고추":"고추",
    "대파":"대파/쪽파/실파", "깐대파":"대파/쪽파/실파", "쪽파":"대파/쪽파/실파", "깐쪽파":"대파/쪽파/실파", "깐실파":"대파/쪽파/실파", "실파":"대파/쪽파/실파",
    "마늘":"마늘/생강", "깐마늘":"마늘/생강", "통마늘":"마늘/생강", "생강":"마늘/생강", "깐생강":"마늘/생강",
    "느타리버섯":"버섯", "팽이버섯":"버섯", "새송이버섯":"버섯", "표고버섯":"버섯", "양송이버섯":"버섯", "버섯":"버섯",
    "상추":"상추/깻잎/부추", "청상추":"상추/깻잎/부추", "적상추":"상추/깻잎/부추", "깻잎":"상추/깻잎/부추", "부추":"상추/깻잎/부추",
    "브로컬리":"양상추/브로커리/적채", "브로콜리":"양상추/브로커리/적채", "양상추":"양상추/브로커리/적채", "적채":"양상추/브로커리/적채",
    "케일":"특수채소", "라디치오":"특수채소", "루꼴라":"특수채소", "셀러리":"특수채소",
    "배추":"알배기/배추/봄동", "알배기":"알배기/배추/봄동", "알배기배추":"알배기/배추/봄동", "봄동":"알배기/배추/봄동", "얼갈이":"야채나물",
    "시금치":"야채나물", "근대":"야채나물", "미나리":"야채나물", "쑥갓":"야채나물", "아욱":"야채나물", "열무":"야채나물", "취나물":"야채나물", "참나물":"야채나물",
    "고사리":"나물/해조류", "우엉":"나물/해조류", "도라지":"나물/해조류", "마늘쫑":"나물/해조류", "연근":"나물/해조류", "토란대":"나물/해조류", "궁채":"나물/해조류", "무청시래기":"나물/해조류", "다시마":"나물/해조류", "미역줄기":"나물/해조류",
    "양파":"양배추/양파/무", "무":"양배추/양파/무", "양배추":"양배추/양파/무", "알타리무":"양배추/양파/무",
    "오이":"오이/호박/가지", "애호박":"오이/호박/가지", "호박":"오이/호박/가지", "가지":"오이/호박/가지",
    "콩나물":"콩나물/숙주/두부/묵/반찬", "숙주":"콩나물/숙주/두부/묵/반찬", "두부":"콩나물/숙주/두부/묵/반찬", "순두부":"콩나물/숙주/두부/묵/반찬", "도토리묵":"콩나물/숙주/두부/묵/반찬", "청포묵":"콩나물/숙주/두부/묵/반찬",
}

def clean_text(value):
    if value is None:
        return ""
    if pd.isna(value):
        return ""
    return str(value).strip().lower().replace(" ", "").replace("\u3000", "")


def price_to_int(value):
    """화면/계산/저장에 사용하는 가격을 동일한 원 단위로 맞춥니다."""
    if value is None or pd.isna(value):
        return None
    try:
        return int(float(value) + 0.5)
    except Exception:
        return None


def format_price(value):
    if value is None or pd.isna(value):
        return "-"
    try:
        rounded = price_to_int(value)
        return "-" if rounded is None else f"{rounded:,}원"
    except Exception:
        return "-"


def format_percent(value):
    if value is None or pd.isna(value):
        return "-"
    try:
        return f"{float(value):+.1f}%"
    except Exception:
        return "-"


def normalize_unit(value):
    text = str(value or "").strip()
    text = text.replace(" ", "")
    return text


def actual_item_names(display_item):
    if display_item in MANUAL_PRICE_ITEMS:
        return []
    names = [display_item]
    names.extend(ITEM_ALIASES.get(display_item, []))
    return names


def item_matches(value, display_item):
    source = clean_text(value)
    if not source:
        return False

    for name in actual_item_names(display_item):
        target = clean_text(name)
        if source == target:
            return True

    return False


def unit_matches(actual_unit, wanted_unit):
    a = clean_text(actual_unit)
    b = clean_text(wanted_unit)

    if not a or not b:
        return False

    if a == b:
        return True

    # 단위 문자열 일부 일치를 허용하되 숫자 경계가 다르면 다른 규격으로 봅니다.
    # 예: "4키로"는 "4키로상자"와 일치하지만 "1키로"는 "10키로상자"와 일치하지 않습니다.
    position = a.find(b)
    if position < 0:
        return False

    before = a[position - 1] if position > 0 else ""
    after_index = position + len(b)
    after = a[after_index] if after_index < len(a) else ""

    # ".4키로" 표기와 "0.4키로" 표기만 예외적으로 같은 규격으로 인정합니다.
    leading_zero_decimal = b.startswith(".") and position == 1 and before == "0"
    if before.isdigit() and not leading_zero_decimal:
        return False
    if after.isdigit():
        return False

    return True


def get_item_rows(display_item):
    keys = list(dict.fromkeys(clean_text(name) for name in actual_item_names(display_item)))
    frames = [_df_item_groups[key] for key in keys if key in _df_item_groups]
    if not frames:
        return df.iloc[0:0].copy()
    if len(frames) == 1:
        return frames[0]
    return pd.concat(frames, ignore_index=False).drop_duplicates().copy()

def choose_representative_spec(display_item):
    item_df = get_item_rows(display_item).copy()

    if item_df.empty:
        return None

    latest_date = item_df["date"].max()

    latest_df = item_df[
        item_df["date"] == latest_date
    ].copy()

    latest_df = latest_df[
        latest_df["avg_price"] > 0
    ].copy()

    if latest_df.empty:
        return None

    # 사용자가 직접 지정한 품목별 등급을 가장 먼저 적용합니다.
    grade_override = ITEM_GRADE_OVERRIDES.get(display_item)
    if grade_override:
        grade_order = [grade_override]
    else:
        # 품목명에 특/상 등급이 명시되어 있으면 해당 등급만 사용해 혼합 표시를 막습니다.
        grade_match = re.search(r"(?:\(|,\s*)(특|상|중|하)(?:\)|\s)", display_item)
        if grade_match:
            grade_order = [grade_match.group(1)]
        else:
            grade_order = ["특", "상", "중", "하"]

    for grade in grade_order:
        grade_df = latest_df[
            latest_df["grade"].astype(str).str.strip() == grade
        ].copy()

        if grade_df.empty:
            continue

        # 사용자가 정한 대표 규격 우선
        preferred = PREFERRED_UNITS.get(display_item, [])

        for wanted in preferred:
            matched = grade_df[
                grade_df["unit"].apply(
                    lambda x: unit_matches(x, wanted)
                )
            ].copy()

            if not matched.empty:
                matched = matched.sort_values(
                    "avg_price",
                    ascending=False
                )
                row = matched.iloc[0]
                return {
                    "item": display_item,
                    "api_item": row["item"],
                    "grade": row["grade"],
                    "unit": row["unit"],
                    "display_unit": DISPLAY_UNITS.get(display_item, row["unit"]),
                    "date": row["date"],
                }

        # 지정한 규격이 없으면 다른 포장단위로 대체하지 않습니다.
        if display_item in STRICT_UNIT_ITEMS:
            return None

        # 선호 규격이 없으면 해당 등급에서 거래량/행 수가 많은 규격
        counts = (
            grade_df.groupby("unit")
            .size()
            .sort_values(ascending=False)
        )

        if not counts.empty:
            selected_unit = counts.index[0]
            matched = grade_df[
                grade_df["unit"] == selected_unit
            ].copy()

            row = matched.sort_values(
                "avg_price",
                ascending=False
            ).iloc[0]

            return {
                "item": display_item,
                "api_item": row["item"],
                "grade": row["grade"],
                "unit": row["unit"],
                    "display_unit": DISPLAY_UNITS.get(display_item, row["unit"]),
                "date": row["date"],
            }

    return None

def get_price_info(display_item, grade, unit):
    """선택한 품목/등급/규격의 최신 가격 정보를 계산합니다.

    같은 날짜에 여러 경락행이 있으면 먼저 '하루 평균'을 만들고,
    그 하루 평균을 기준으로 전 경매 대비와 최근 7회 평균을 계산합니다.
    """
    item_df = get_item_rows(display_item).copy()

    if item_df.empty:
        return None

    result = item_df[
        (item_df["grade"].astype(str).str.strip() == str(grade).strip())
        & item_df["unit"].apply(lambda x: unit_matches(x, unit))
        & (pd.to_numeric(item_df["avg_price"], errors="coerce") > 0)
    ].copy()

    if result.empty:
        return None

    result["avg_price"] = pd.to_numeric(
        result["avg_price"], errors="coerce"
    )
    result = result.dropna(subset=["avg_price"])

    # 감자 10kg = 동일 품종·등급 20kg 가격 ÷ 2 + 2,000원
    if display_item in POTATO_10KG_ITEMS:
        result["avg_price"] = result["avg_price"] / 2 + 2000
    if display_item in PRICE_ADJUSTMENTS:
        _mul, _add = PRICE_ADJUSTMENTS[display_item]
        result["avg_price"] = result["avg_price"] * _mul + _add

    # 같은 날짜의 여러 경락행을 하루 대표가격 1개로 통합
    daily = (
        result.groupby("date", as_index=False)["avg_price"]
        .mean()
        .sort_values("date")
    )

    if daily.empty:
        return None

    latest_date = daily["date"].max()
    current_price = float(
        daily.loc[daily["date"] == latest_date, "avg_price"].iloc[0]
    )

    previous = daily[daily["date"] < latest_date]
    previous_price = (
        float(previous.iloc[-1]["avg_price"])
        if not previous.empty else None
    )

    previous_change = None
    if previous_price and previous_price > 0:
        previous_change = (
            (current_price - previous_price)
            / previous_price
            * 100
        )

    # '최근 7회'는 거래가 있었던 실제 경매일 7회 기준
    recent_7 = daily.tail(7)
    recent_average = (
        float(recent_7["avg_price"].mean())
        if not recent_7.empty else None
    )

    average_change = None
    if recent_average and recent_average > 0:
        average_change = (
            (current_price - recent_average)
            / recent_average
            * 100
        )

    # 이상 가격 탐지: 직전 경매 대비 ±30% 이상 또는 직전 7회 평균 대비 ±35% 이상
    # 최근 7회 평균은 현재 가격을 제외한 과거 거래일로 계산해 급변을 희석하지 않습니다.
    prior_7 = daily[daily["date"] < latest_date].tail(7)
    prior_7_average = float(prior_7["avg_price"].mean()) if not prior_7.empty else None
    prior_7_change = None
    if prior_7_average and prior_7_average > 0:
        prior_7_change = (current_price - prior_7_average) / prior_7_average * 100

    anomaly_reasons = []
    if previous_change is not None and abs(previous_change) >= 30:
        anomaly_reasons.append(f"직전 경매 대비 {previous_change:+.1f}%")
    if prior_7_change is not None and abs(prior_7_change) >= 35:
        anomaly_reasons.append(f"직전 7회 평균 대비 {prior_7_change:+.1f}%")

    # 판매 규격과 API 규격이 다를 때는 품목별로 검증된 환산계수만 적용합니다.
    price_multiplier = PRICE_MULTIPLIERS.get(display_item, 1.0)
    if price_multiplier != 1.0:
        current_price *= price_multiplier
        if previous_price is not None:
            previous_price *= price_multiplier
        if recent_average is not None:
            recent_average *= price_multiplier
        if prior_7_average is not None:
            prior_7_average *= price_multiplier

    return {
        "current_price": current_price,
        "previous_price": previous_price,
        "previous_change": previous_change,
        "recent_average": recent_average,
        "average_change": average_change,
        "prior_7_average": prior_7_average,
        "prior_7_change": prior_7_change,
        "anomaly": bool(anomaly_reasons),
        "anomaly_reason": " / ".join(anomaly_reasons),
        "date": latest_date,
    }


def get_market_price_for_purchase_date(display_item, grade, unit, purchase_date):
    """구매일에 실제 적용할 시장가격을 찾습니다.

    서울시 API의 GET_DATE는 거래일(정산일)입니다.
    해당 거래일 자료에는 전날 저녁부터 진행된 경매 결과가 반영됩니다.
    따라서 구매일과 같은 거래일 자료를 우선 사용하고,
    휴장일 또는 미수신일에는 구매일 이전의 최근 거래일을 사용합니다.
    예: 10/1 구매 → 10/1 거래일 자료(9/30 저녁 경매 반영).
    """
    grade = normalize_grade(grade)
    if display_item in REFERENCE_ONLY_ITEMS:
        return None
    item_df = get_item_rows(display_item).copy()

    if item_df.empty:
        return None

    result = item_df[
        (item_df["grade"].astype(str).str.strip() == str(grade).strip())
        & item_df["unit"].apply(lambda x: unit_matches(x, unit))
        & (pd.to_numeric(item_df["avg_price"], errors="coerce") > 0)
    ].copy()

    if result.empty:
        return None

    result["avg_price"] = pd.to_numeric(
        result["avg_price"], errors="coerce"
    )
    result = result.dropna(subset=["avg_price"])

    # GET_DATE는 거래일(정산일)이므로 구매일 당일 자료까지 포함합니다.
    # 휴장일이면 조건을 만족하는 가장 최근 이전 거래일이 자동 선택됩니다.
    purchase_ts = pd.Timestamp(purchase_date).normalize()
    candidates = result[result["date"].dt.normalize() <= purchase_ts].copy()

    if candidates.empty:
        return None

    auction_date = candidates["date"].max()
    daily_rows = candidates[candidates["date"] == auction_date]

    market_price = float(daily_rows["avg_price"].mean())
    if display_item in POTATO_10KG_ITEMS:
        market_price = market_price / 2 + 2000
    elif display_item in PRICE_ADJUSTMENTS:
        _mul, _add = PRICE_ADJUSTMENTS[display_item]
        market_price = market_price * _mul + _add
    else:
        market_price *= PRICE_MULTIPLIERS.get(display_item, 1.0)

    return {
        "market_price": market_price,
        "auction_date": auction_date,
        # 구매일의 판매가격은 구매일 직전 실제 경매가격을 적용합니다.
        "sales_date": purchase_ts,
    }

# 품목 사진 (관리자 지정 사진은 web/prices.py가 채웁니다)
PHOTO_OVERRIDES = {}

PRODUCE_PHOTOS = {
    "tomato": "tomato.webp",
    "potato": "potato_user.webp",
    "onion": "onion_user.webp",
    "onion_import": "onion_import.webp",
    "carrot": "carrot_user.webp",
    "spinach": "spinach_user.webp",
    "lettuce": "lettuce_green_user.webp",
    "lettuce_green": "lettuce_green_user.webp",
    "lettuce_red": "lettuce_red_user.webp",
    "cucumber": "cucumber_user.webp",
    "eggplant": "eggplant_user.webp",
    "button_mushroom": "button_mushroom.webp",
    "oyster_mushroom": "oyster_mushroom_user.webp",
    "king_oyster_mushroom": "king_oyster_user.webp",
    "enoki_mushroom": "enoki_user.webp",
    "shiitake_mushroom": "shiitake_user.webp",
    "napa_cabbage": "napa_cabbage_user.webp",
    "cabbage": "cabbage_user.webp",
    "radish": "radish_user.webp",
    "daikon": "daikon.webp",
    "zucchini": "zucchini.webp",
    "kabocha": "kabocha.webp",
    "bell_pepper": "bell_pepper_user.webp",
    "paprika": "paprika_user.webp",
    "chives": "chives_user.webp",
    "crown_daisy": "crown_daisy_user.webp",
    "asparagus": "asparagus.webp",
    "broccoli": "broccoli_user.webp",
    "garlic": "garlic.webp",
    "peeled_garlic": "peeled_garlic_user.webp",
    "scallion": "scallion_user.webp",
    "sweet_potato": "sweet_potato_user.webp",
    "wood_ear": "wood_ear.webp",
    "beet": "beet.webp",
    "green_chili": "green_chili_user.webp",
    "long_green_chili": "long_green_chili.webp",
    "red_chili": "red_chili.webp",
    "shishito_pepper": "shishito_user.webp",
    "lotus_root": "lotus_root.webp",
    "young_greens": "young_greens.webp",
    # Wikimedia Commons에서 품목을 확인한 추가 실사 사진
    "dotnamul": "dotnamul.webp",
    "bangpung": "https://upload.wikimedia.org/wikipedia/commons/thumb/e/ee/Peucedanum_japonicum_Leaflets_with_obtuse_tip_and_obtuse_base_planted_on_the_field_in_Ishigaki%2C_Okinawa.jpg/1280px-Peucedanum_japonicum_Leaflets_with_obtuse_tip_and_obtuse_base_planted_on_the_field_in_Ishigaki%2C_Okinawa.jpg",
    "minari": "https://upload.wikimedia.org/wikipedia/commons/thumb/1/18/Oenanthe_javanica.JPG/1280px-Oenanthe_javanica.JPG",
    "aook": "https://upload.wikimedia.org/wikipedia/commons/thumb/b/b1/20140302Malva_verticillata.jpg/1280px-20140302Malva_verticillata.jpg",
    "bokchoy": "bokchoy_user.webp",
    "bireum": "https://upload.wikimedia.org/wikipedia/commons/thumb/4/44/Leaves_of_Amaranthus_tricolor.jpg/1280px-Leaves_of_Amaranthus_tricolor.jpg",
    "chwinamul": "https://upload.wikimedia.org/wikipedia/commons/thumb/0/02/Aster_scaber_01.JPG/682px-Aster_scaber_01.JPG",
    "sebalnamul": "https://commons.wikimedia.org/wiki/Special:FilePath/Sebalnamul_(Spergularia_marina).jpg",
    "tot": "https://upload.wikimedia.org/wikipedia/commons/thumb/f/f0/Hijiki2.JPG/960px-Hijiki2.JPG",
    "swiss_chard": "https://upload.wikimedia.org/wikipedia/commons/thumb/8/87/SwissChard.jpg/1024px-SwissChard.jpg",
    "chamnamul": "https://commons.wikimedia.org/wiki/Special:FilePath/Chamnamul_flower_(Pimpinella_brachycarpa).jpg",
    "water_spinach": "https://upload.wikimedia.org/wikipedia/commons/thumb/0/0e/Water_spinach.jpg/960px-Water_spinach.jpg",
    "oakleaf": "https://upload.wikimedia.org/wikipedia/commons/thumb/5/5f/Oak_Leaf_Lettuce.JPG/1200px-Oak_Leaf_Lettuce.JPG",
    "mustard_greens": "https://upload.wikimedia.org/wikipedia/commons/5/50/Mustard_greens.jpg",
    "kale": "https://upload.wikimedia.org/wikipedia/commons/thumb/5/53/Kale_%28Green_Vegetable%29.jpg/960px-Kale_%28Green_Vegetable%29.jpg",
    "coriander": "coriander_user.webp",
    "radicchio": "https://commons.wikimedia.org/wiki/Special:FilePath/Radicchio.jpg",
    "gosari_1kg": "gosari_1kg.webp",
    "gosari_10kg": "gosari_10kg.webp",
    "gongsimchae": "gongsimchae.webp",
    "chard_box": "chard_box.webp",
    "red_chard": "red_chard.webp",
    "peeled_ginger": "peeled_ginger.webp",
    "soil_ginger": "soil_ginger.webp",
    "kkaetbara": "kkaetbara.webp",
    "kkaetsun": "kkaetsun.webp",
    "flower_jjong": "flower_jjong.webp",
    "green_jjong": "green_jjong.webp",
    "flower_lettuce": "flower_lettuce.webp",
    "minari_bunch": "minari_bunch.webp",
    "minari_box": "minari_box.webp",
    "radicchio_box": "radicchio_box.webp",
    "radicchio_one": "radicchio_one.webp",
    "longgreen_sang": "longgreen_sang.webp",
    "longgreen_teuk": "longgreen_teuk.webp",
    "garlic_scape_bunch": "garlic_scape_bunch.webp",
    "garlic_scape_box": "garlic_scape_box.webp",
    "bangpung_new": "bangpung_new.webp",
    "napa_ugeoji": "napa_ugeoji.webp",
    "napa_net": "napa_net.webp",
    "napa_3net": "napa_3net.webp",
    "bomdong": "bomdong.webp",
    "bireum_new": "bireum_new.webp",
    "sebal_new": "sebal_new.webp",
    "celery_box": "celery_box.webp",
    "ssam_celery": "ssam_celery.webp",
    "cabbage_import": "cabbage_import.webp",
    "silpa": "silpa.webp",
    "ssamchu": "ssamchu.webp",
    "asaki_sang": "asaki_sang.webp",
    "asaki_teuk": "asaki_teuk.webp",
    "aook_new": "aook_new.webp",
    "eolgari": "eolgari.webp",
    "yeolmu": "yeolmu.webp",
    "albaegi_sang": "albaegi_sang.webp",
    "albaegi_teuk": "albaegi_teuk.webp",
    "oakleaf_new": "oakleaf_new.webp",
    "red_mustard": "red_mustard.webp",
    "green_mustard": "green_mustard.webp",
    "chwi_new": "chwi_new.webp",
    "chamnamul_new": "chamnamul_new.webp",
    "perilla_chamchami": "perilla_chamchami.webp",
    "chicory_box": "chicory_box.webp",
    "kale_new": "kale_new.webp",
    "tot_new": "tot_new.webp",
    "romaine_whole": "romaine_whole.webp",
    "gan_garlic": "gan_garlic.webp",
    "gan_ginger": "gan_ginger.webp",
    "manga_brown": "manga_brown.webp",
    "manga_white": "manga_white.webp",
    "egg": "egg.webp",
    "sweet_potato_stem": "sweet_potato_stem.webp",
    "curly_kongnamul": "curly_kongnamul.webp",
    "lettuce_kr": "lettuce_kr.webp",
    "lettuce_import": "lettuce_import.webp",
    "lettuce_one": "lettuce_one.webp",
    "gungchae": "gungchae.webp",
    "peeled_doraji": "peeled_doraji.webp",
    "danggwi": "danggwi.webp",
    "dotori_muk": "dotori_muk.webp",
    "cheongpo_muk": "cheongpo_muk.webp",
    "lemon": "lemon.webp",
    "rose_leaf": "rose_leaf.webp",
    "musun_s": "musun_s.webp",
    "musun_m": "musun_m.webp",
    "siraegi": "siraegi.webp",
    "miyeok_stem": "miyeok_stem.webp",
    "basil_user": "basil_user.webp",
    "baby_greens": "baby_greens.webp",
    "vitamin_green": "vitamin_green.webp",
    "sprouts": "sprouts.webp",
    "sukju": "sukju.webp",
    "soft_tofu": "soft_tofu.webp",
    "pack_tofu": "pack_tofu.webp",
    "salted_kelp": "salted_kelp.webp",
    "salted_lotus_root": "salted_lotus_root.webp",
    "pickling_cucumber": "pickling_cucumber.webp",
    "wild_rocket": "wild_rocket.webp",
    "burdock_strip": "burdock_strip.webp",
    "red_romaine": "red_romaine.webp",
    "red_chicory": "red_chicory.webp",
    "chicon": "chicon.webp",
    "taro_stem": "taro_stem.webp",
}

PHOTO_NAME_RULES = [
    ("깐양파", "user_peeled_onion"),
    ("양파/수입", "onion_import"),
    ("삶은고사리(10kg", "gosari_10kg"), ("삶은고사리", "gosari_1kg"),
    ("양상추소분", "lettuce_one"), ("양상추(수입", "lettuce_import"), ("양상추(국산", "lettuce_kr"),
    ("순두부", "soft_tofu"), ("팩두부", "pack_tofu"), ("곱슬이", "curly_kongnamul"),
    ("간마늘", "gan_garlic"), ("간생강", "gan_ginger"),
    ("만가닥(갈색", "manga_brown"), ("만가닥(흰색", "manga_white"),
    ("고구마줄기", "sweet_potato_stem"), ("궁채", "gungchae"), ("깐도라지", "peeled_doraji"), ("당귀", "danggwi"),
    ("도토리묵", "dotori_muk"), ("청포묵", "cheongpo_muk"), ("레몬", "lemon"), ("로즈", "rose_leaf"),
    ("무순(대", "musun_m"), ("무순(중", "musun_m"), ("무순(소", "musun_s"), ("무청시래기", "siraegi"), ("미역줄기", "miyeok_stem"),
    ("바질", "basil_user"), ("베이비", "baby_greens"), ("비타민", "vitamin_green"), ("새싹", "sprouts"), ("숙주", "sukju"),
    ("염장다시마", "salted_kelp"), ("염장연근", "salted_lotus_root"), ("오이지오이", "pickling_cucumber"),
    ("와일드루꼴라", "wild_rocket"), ("깐우엉채", "burdock_strip"), ("적로메인", "red_romaine"),
    ("적치커리", "red_chicory"), ("치콘", "chicon"), ("토란대", "taro_stem"),
    # 2차 사진(완성본)
    ("공심채", "gongsimchae"),
    ("적근대", "red_chard"),
    ("근대", "chard_box"),
    ("깐생강", "peeled_ginger"),
    ("흙생강", "soil_ginger"),
    ("깻바라", "kkaetbara"),
    ("깻순", "kkaetsun"),
    ("꽃쫑상추", "flower_jjong"),
    ("청쫑상추", "green_jjong"),
    ("꽃상추", "flower_lettuce"),
    ("단미나리", "minari_bunch"),
    ("박스미나리", "minari_box"),
    ("라디치오(박스", "radicchio_box"),
    ("라디치오소분", "radicchio_one"),
    ("롱그린(상", "longgreen_sang"),
    ("롱그린(특", "longgreen_teuk"),
    ("마늘쫑(1단", "garlic_scape_bunch"),
    ("마늘쫑(7kg", "garlic_scape_box"),
    ("방풍나물", "bangpung_new"),
    ("배추우거지", "napa_ugeoji"),
    ("배추(작업망", "napa_net"),
    ("배추/3개입/망", "napa_3net"),
    ("봄동", "bomdong"),
    ("비름나물", "bireum_new"),
    ("세발나물", "sebal_new"),
    ("셀러리/박스", "celery_box"),
    ("쌈샐러리", "ssam_celery"),
    ("수입양배추", "cabbage_import"),
    ("실파", "silpa"),
    ("쌈추", "ssamchu"),
    ("아삭이(상", "asaki_sang"),
    ("아삭이(특", "asaki_teuk"),
    ("아욱", "aook_new"),
    ("박스얼갈이", "eolgari"),
    ("박스얼무", "yeolmu"),
    ("알배기,상", "albaegi_sang"),
    ("알배기,특", "albaegi_teuk"),
    ("오크리프", "oakleaf_new"),
    ("적겨자", "red_mustard"),
    ("청겨자", "green_mustard"),
    ("취나물", "chwi_new"),
    ("참나물", "chamnamul_new"),
    ("참참이깻잎", "perilla_chamchami"),
    ("찹찹이깻잎", "perilla_chamchami"),
    ("치커리", "chicory_box"),
    ("케일", "kale_new"),
    ("톳나물", "tot_new"),
    ("통로메인", "romaine_whole"),
]

def resolve_produce_photo(item_name):
    # 품목 고유명만 연결합니다. 별도관리 품목과 비슷한 이름은 임의 매칭하지 않습니다.
    import re
    name = str(item_name or "").strip()
    # 관리자가 직접 지정한 사진이 있으면 가장 먼저 사용합니다.
    _override = PHOTO_OVERRIDES.get(name)
    if _override:
        return _override

    # 사장님이 직접 보내 주신 품목 사진 (품목명에 들어 있는 글자로 연결)
    _nm = re.sub(r"\s+", "", name)
    if _nm in ("대란", "왕란", "중란", "특란"):
        return PRODUCE_PHOTOS["egg"]
    for _needle, _key in PHOTO_NAME_RULES:
        if _needle in _nm:
            return PRODUCE_PHOTOS[_key]
    compact = re.sub(r"\s+", "", name)
    # 반홍 청양은 일반 청양과 사진 색상이 달라 홍고추 사진을 사용합니다.
    if "청양" in compact and "반홍" in compact:
        return PRODUCE_PHOTOS.get("red_chili", "")
    compact = re.sub(r"\([^)]*\)", "", compact)
    compact = re.sub(r"\[[^]]*\]", "", compact)
    compact = re.sub(r"\d+(?:\.\d+)?(?:kg|g|개입|개|봉지|봉|단)", "", compact, flags=re.I)
    compact = re.sub(r"/망$", "", compact)
    compact = re.sub(r"(?:/|-)?(공장용|식당용|국산|수입|A급|B급|특품|특상|특|상|중|하|박스|소분|잔단)$", "", compact)
    compact = compact.replace("/", "").replace(",", "").replace("+", "")
    compact = re.sub(r"^(국산|수입|박스|봉지|팩|인큐)", "", compact)
    aliases = {
        "토마토": "tomato", "완숙토마토": "tomato", "방울토마토": "tomato",
        "감자": "potato", "수미감자": "potato", "햇감자": "potato",
        "양파": "onion", "깐양파": "onion",
        "당근": "carrot", "세척당근": "carrot",
        "시금치": "spinach", "포항초": "spinach",
        "상추": "lettuce_green", "청상추": "lettuce_green", "적상추": "lettuce_red",
        "로메인": "lettuce", "로메인상추": "lettuce",
        "오이": "cucumber", "백다다기오이": "cucumber",
        "가지": "eggplant",
        "양송이": "button_mushroom", "양송이버섯": "button_mushroom",
        "느타리": "oyster_mushroom", "느타리버섯": "oyster_mushroom",
        "팽이버섯": "enoki_mushroom", "팽이": "enoki_mushroom",
        "새송이": "king_oyster_mushroom", "새송이버섯": "king_oyster_mushroom",
        "표고": "shiitake_mushroom", "표고버섯": "shiitake_mushroom",
        "배추": "napa_cabbage", "알배기배추": "napa_cabbage",
        "양배추": "cabbage", "무": "radish", "무우": "radish",
        "애호박": "zucchini", "주키니": "zucchini", "단호박": "kabocha",
        "파프리카": "paprika", "피망": "bell_pepper", "깻잎": "perilla",
        "셀러리": "celery", "샐러리": "celery", "부추": "chives",
        "쑥갓": "crown_daisy", "브로콜리": "broccoli",
        "마늘": "garlic", "깐마늘": "peeled_garlic", "생강": "ginger",
        "대파": "scallion", "쪽파": "spring_onion",
        "고구마": "sweet_potato", "목이버섯": "wood_ear",
        "비트": "beet", "아스파라거스": "asparagus",
        "연근": "lotus_root", "홍고추": "red_chili",
        "청고추": "green_chili", "풋고추": "green_chili",
        "꽈리고추": "shishito_pepper",
        "얼갈이": "young_greens", "얼갈이배추": "young_greens",
        "열무": "young_radish",
        "돌나물": "dotnamul", "돈나물": "dotnamul", "돗나물": "dotnamul",
        "방풍나물": "bangpung", "방풍": "bangpung",
        "미나리": "minari", "아욱": "aook",
        "청경채": "bokchoy", "비름나물": "bireum", "비름": "bireum",
        "취나물": "chwinamul", "취": "chwinamul",
        "세발나물": "sebalnamul",
        "톳": "tot", "톳나물": "tot",
        "근대": "swiss_chard", "적근대": "swiss_chard",
        "참나물": "chamnamul",
        "단미나리": "minari", "단 미나리": "minari", "박스미나리": "minari",
        "꽃상추": "lettuce", "쫑상추": "lettuce",
        "깻순": "perilla", "깻바라": "perilla",
        "노랑파프리카": "paprika", "홍파프리카": "paprika",
        "봉지파프리카": "paprika", "청피망": "bell_pepper", "홍피망": "bell_pepper",
        "롱그린": "long_green_chili", "아삭이": "long_green_chili",
        "청양": "green_chili", "청양반홍": "red_chili",
        "깐쪽파": "spring_onion", "흙쪽파": "spring_onion",
        "깐대파": "scallion", "실파": "spring_onion",
        "봄동": "napa_cabbage", "배추우거지": "napa_cabbage",
        "공심채": "water_spinach", "오크리프": "oakleaf",
        "적겨자": "mustard_greens", "청겨자": "mustard_greens",
        "케일": "kale",
        "고수": "coriander", "라디치오": "radicchio",
        # Supabase 전품목 카탈로그의 상품명·포장명 표기를 기존 실사 사진에 연결합니다.
        "흙당근": "carrot", "조림감자": "potato",
        "꽈리": "shishito_pepper", "마늘쫑": "garlic_scape",
        "파지마늘": "garlic", "깐생강": "ginger", "흙생강": "ginger",
        "꽃쫑상추": "lettuce", "청쫑상추": "lettuce",
        "참참이깻잎": "perilla", "찹찹이깻잎": "perilla", "깻순": "perilla",
        "알배기": "napa_cabbage", "얼무": "young_radish",
        "브로컬리": "broccoli", "깐양배추": "cabbage",
        "백오이": "cucumber", "청오이": "cucumber",
        "쥬키니": "zucchini", "쥬키니호박": "zucchini", "통로메인": "lettuce",
        "햇무": "radish", "박스얼갈이": "young_greens",
        "박스얼무": "young_radish", "총알새송이": "king_oyster_mushroom",
        "팩느타리": "oyster_mushroom", "쌈추": "napa_cabbage",
        # 같은 품목으로 확실한 표기만 기존 사진에 연결 (애매한 품목은 관리자 화면에서 직접 지정)
        "쌈샐러리": "celery", "황소팽이": "enoki_mushroom", "누드애호박": "zucchini",
        "튀김용밤고구마": "sweet_potato", "튀김용호박고구마": "sweet_potato",
        # 사용자 제공 번호표(01~44) 기준 품목 별칭
        "꽈리": "shishito_pepper", "꽈리고추": "shishito_pepper",
        "오이고추": "long_green_chili", "청양고추": "green_chili",
        "시금치": "spinach", "상추": "lettuce", "청상추": "lettuce",
        "깻잎": "perilla", "부추": "chives", "고수": "coriander",
        "얼갈이": "young_greens", "손질대파": "scallion",
        "흙쪽파": "spring_onion", "깐쪽파": "spring_onion",
        "청경채": "bokchoy", "마늘": "garlic", "생강": "ginger",
        "쑥갓": "crown_daisy", "치커리": "oakleaf",
        "느타리": "oyster_mushroom", "수입표고": "shiitake_mushroom",
        "새송이": "king_oyster_mushroom", "팽이": "enoki_mushroom",
        "양송이": "button_mushroom", "감자": "potato",
        "고구마": "sweet_potato", "애호박": "zucchini",
        "쥬키니": "zucchini", "단호박": "kabocha", "무": "radish",
        "수입브로콜리": "broccoli", "오이": "cucumber",
        "청오이": "cucumber", "수입당근": "carrot", "가지": "eggplant",
        "알배기": "napa_cabbage", "빨간파프리카": "paprika",
        "노랑파프리카": "paprika", "청피망": "bell_pepper",
        "홍피망": "bell_pepper", "통배추": "napa_cabbage",
        "샬롯": "onion", "양파": "onion", "양배추": "cabbage",
        "적채": "cabbage"
    }
    # 사용자 제공 45장 사진: 번호표의 각 사진을 별도 파일로 보존하고 정확한 품목에 우선 연결
    PRODUCE_PHOTOS.update({
        "user_quari": "01_꽈리.webp",
        "user_cheongyang": "02_청양.webp",
        "user_oi_pepper": "03_오이고추.webp",
        "user_red_chili": "04_홍고추.webp",
        "user_spinach": "05_시금치.webp",
        "user_red_leaf": "06_상추.webp",
        "user_green_leaf": "06_청상추.webp",
        "user_perilla": "07_깻잎.webp",
        "user_chives": "08_부추.webp",
        "user_coriander": "09_고수.webp",
            "user_trimmed_scallion": "11_손질대파.webp",
        "user_soil_scallion": "12_흙쪽파.webp",
        "user_peeled_scallion": "13_깐쪽파.webp",
        "user_bokchoy": "14_청경채.webp",
        "user_garlic": "15_마늘.webp",
        "user_ginger": "16_생강.webp",
        "user_crown_daisy": "17_쑥갓.webp",
            "user_oyster": "19_느타리.webp",
        "user_shiitake": "20_수입표고.webp",
        "user_king_oyster": "21_새송이.webp",
        "user_enoki": "22_팽이.webp",
        "user_button_mushroom": "23_양송이.webp",
        "user_potato": "24_감자.webp",
        "user_sweet_potato": "25_고구마.webp",
        "user_aeho": "26_애호박.webp",
        "user_zucchini": "27_쥬키니.webp",
        "user_kabocha": "28_단호박.webp",
        "user_radish": "29_무.webp",
        "user_broccoli": "30_수입브로콜리.webp",
        "user_cucumber": "31_오이.webp",
        "user_dark_cucumber": "32_청오이.webp",
        "user_carrot": "33_수입당근.webp",
        "user_eggplant": "34_가지.webp",
        "user_napa": "35_알배기.webp",
        "user_red_paprika": "36_빨강파프리카.webp",
        "user_yellow_paprika": "37_노랑파프리카.webp",
        "user_green_bell": "38_청피망.webp",
        "user_red_bell": "39_홍피망.webp",
        "user_whole_napa": "40_통배추.webp",
        "user_shallot": "41_샬롯.webp",
        "user_onion": "42_양파.webp",
        "user_peeled_onion": "45_깐양파.webp",
        "user_cabbage": "43_양배추.webp",
        "user_red_cabbage": "44_적채.webp",
    })
    # 사진 번호표에 명시된 품목은 기존 일반 사진보다 사용자 사진을 우선합니다.
    aliases.update({
        "꽈리": "user_quari", "꽈리고추": "user_quari",
        "청양": "user_cheongyang", "청양고추": "user_cheongyang",
        "오이고추": "user_oi_pepper",
        "홍고추": "user_red_chili",
        "시금치": "user_spinach",
        "상추": "user_red_leaf",
        "청상추": "user_green_leaf",
        "깻잎": "user_perilla",
        "부추": "user_chives",
        "고수": "user_coriander",
        "얼갈이": "user_young_greens", "얼갈이배추": "user_young_greens",
        "손질대파": "user_trimmed_scallion", "대파": "user_trimmed_scallion",
        "흙쪽파": "user_soil_scallion", "깐쪽파": "user_peeled_scallion",
        "청경채": "user_bokchoy",
        "마늘": "user_garlic", "생강": "user_ginger",
        "쑥갓": "user_crown_daisy",
        "치커리": "user_chicory",
        "느타리": "user_oyster", "느타리버섯": "user_oyster",
        "수입표고": "user_shiitake", "표고": "user_shiitake", "표고버섯": "user_shiitake",
        "새송이": "user_king_oyster", "새송이버섯": "user_king_oyster",
        "팽이": "user_enoki", "팽이버섯": "user_enoki",
        "양송이": "user_button_mushroom", "양송이버섯": "user_button_mushroom",
        "감자": "user_potato", "고구마": "user_sweet_potato",
        "애호박": "user_aeho", "쥬키니": "user_zucchini", "쥬키니호박": "user_zucchini",
        "단호박": "user_kabocha", "무": "user_radish", "무우": "user_radish",
        "수입브로콜리": "user_broccoli", "브로콜리": "user_broccoli", "브로컬리": "user_broccoli",
        "오이": "user_cucumber", "백다다기오이": "user_cucumber",
        "청오이": "user_dark_cucumber",
        "수입당근": "user_carrot", "당근": "user_carrot",
        "가지": "user_eggplant",
        "알배기": "user_napa", "알배기배추": "user_napa",
        "빨간파프리카": "user_red_paprika", "빨강파프리카": "user_red_paprika",
        "노랑파프리카": "user_yellow_paprika",
        "청피망": "user_green_bell", "홍피망": "user_red_bell",
        "통배추": "user_whole_napa",
        "샬롯": "user_shallot", "양파": "user_onion",
        "양배추": "user_cabbage", "적채": "user_red_cabbage",
    })
    key = aliases.get(compact)
    return PRODUCE_PHOTOS.get(key, "") if key else ""
