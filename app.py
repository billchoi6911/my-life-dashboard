import streamlit as st
import sheet_api
import calendar_view

st.set_page_config(
    page_title="나의 통합 대시보드",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
    .block-container { padding-top: 2.8rem; padding-bottom: 2rem; }
    div[data-testid="stRadio"] > div { gap: 0.75rem; }
    </style>
    """,
    unsafe_allow_html=True,
)

# 1. 비밀번호 로그인 게이트
if "authenticated" not in st.session_state:
    st.session_state["authenticated"] = False

if not st.session_state["authenticated"]:
    st.title("🔒 개인 통합 대시보드")
    with st.form("login_form"):
        pwd = st.text_input("비밀번호를 입력하세요", type="password")
        submitted = st.form_submit_button("접속하기", type="primary")
        if submitted:
            if "APP_PASSWORD" not in st.secrets:
                st.error("Streamlit Secrets에 APP_PASSWORD가 설정되지 않았습니다.")
            elif pwd == st.secrets["APP_PASSWORD"]:
                st.session_state["authenticated"] = True
                st.rerun()
            else:
                st.error("비밀번호가 일치하지 않습니다.")
    st.stop()

# 2. 상단 가로 메뉴 바 (캘린더 · 건강 · 재고 · 자산)
MENU_ITEMS = [
    "📅 캘린더",
    "🏥 건강",
    "🚬 재고 (서산시가하우스)",
    "📊 자산 (종합 성과)",
]

col_nav, col_status, col_out = st.columns([5.8, 1.5, 1.0])

with col_nav:
    selected = st.radio(
        "대시보드 선택",
        MENU_ITEMS,
        horizontal=True,
        label_visibility="collapsed",
    )

with col_status:
    if sheet_api.is_configured():
        st.caption("🟢 시트 양방향 ON")
    else:
        st.caption("⚪ Secrets 미설정")

with col_out:
    if st.button("로그아웃", use_container_width=True):
        st.session_state["authenticated"] = False
        st.rerun()

st.divider()

# 3. 선택된 뷰 렌더링
if selected == "📅 캘린더":
    calendar_view.render()
elif selected == "🏥 건강":
    st.info("🚧 **2단계**에서 순수 Python 버전(`health_view.py`)으로 연결됩니다.")
elif selected == "🚬 재고 (서산시가하우스)":
    st.info("🚧 **3단계**에서 순수 Python 버전(`cigar_view.py`)으로 연결됩니다.")
elif selected == "📊 자산 (종합 성과)":
    st.info("🚧 **4단계**에서 순수 Python 버전(`asset_view.py`)으로 연결됩니다.")
