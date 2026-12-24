import streamlit as st
import sheet_api

st.set_page_config(
    page_title="나의 통합 대시보드",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
    .block-container { padding-top: 2.6rem; padding-bottom: 2rem; }
    div[data-testid="stRadio"] > div { gap: 0.65rem; flex-wrap: wrap; }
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

# 2. 상단 가로 메뉴 바 (캘린더 · 시가샵 관리 · 입금 자동화 · 자산)
MENU_ITEMS = [
    "📅 캘린더",
    "🚬 시가샵 관리",
    "📥 입금 자동화",
    "📊 자산 (종합 성과)",
]

pending_nav = st.session_state.pop("pending_nav_target", None)
if pending_nav in MENU_ITEMS:
    st.session_state["main_nav_radio"] = pending_nav
elif st.session_state.get("main_nav_radio") not in MENU_ITEMS:
    st.session_state["main_nav_radio"] = MENU_ITEMS[0]

col_nav, col_status, col_out = st.columns([6.0, 1.5, 1.0])

with col_nav:
    selected = st.radio(
        "대시보드 선택",
        MENU_ITEMS,
        horizontal=True,
        label_visibility="collapsed",
        key="main_nav_radio",
    )

with col_status:
    if sheet_api.is_configured():
        bg_st = sheet_api.get_bg_save_status()
        if bg_st["lastError"]:
            st.caption("⚠️ 동기화 재시도 필요")
        elif bg_st["inflight"] > 0:
            st.caption("☁️ 백그라운드 저장 중...")
        else:
            st.caption("🟢 시트 양방향 ON")
    else:
        st.caption("⚪ Secrets 미설정")

with col_out:
    if st.button("로그아웃", use_container_width=True):
        st.session_state.clear()
        st.session_state["authenticated"] = False
        st.rerun()

if sheet_api.is_configured():
    bg_st = sheet_api.get_bg_save_status()
    if bg_st["lastError"]:
        ec1, ec2 = st.columns([5.5, 1.2])
        ec1.warning(f"백그라운드 시트 저장 중 일시 오류가 발생했습니다: {bg_st['lastError']}")
        if ec2.button("확인", key="clear_bg_err_btn", use_container_width=True):
            sheet_api.clear_bg_save_error()
            st.rerun()

st.divider()

# 3. 선택된 뷰만 지연 import 후 렌더링 (초기 부팅·리부트 시간 단축)
if selected == "📅 캘린더":
    import calendar_view
    calendar_view.render()
elif selected == "🚬 시가샵 관리":
    import cigar_view
    cigar_view.render()
elif selected == "📥 입금 자동화":
    import deposit_view
    deposit_view.render()
elif selected == "📊 자산 (종합 성과)":
    import asset_view
    asset_view.render()
