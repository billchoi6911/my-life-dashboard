import json
import streamlit as st
import streamlit.components.v1 as components
from cryptography.fernet import Fernet

st.set_page_config(
    page_title="나의 통합 대시보드",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# 상단 Share 바 여백 및 깔끔한 상단 메뉴 스타일
st.markdown(
    """
    <style>
    .block-container { padding-top: 3.0rem; padding-bottom: 0rem; padding-left: 1rem; padding-right: 1rem; }
    iframe { border-radius: 12px; }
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

# 2. 암호화된 대시보드 복호화
@st.cache_data
def load_dashboards(enc_key: str):
    with open("dashboards.txt", "rb") as f:
        encrypted = f.read().strip()
    decrypted = Fernet(enc_key.encode()).decrypt(encrypted)
    return json.loads(decrypted.decode("utf-8"))

try:
    dashboards = load_dashboards(st.secrets["ENC_KEY"])
except Exception as e:
    st.error(f"대시보드 복호화 실패: Streamlit Secrets의 ENC_KEY를 확인해 주세요. ({e})")
    st.stop()

# 3. 상단 가로 메뉴 바 (캘린더 · 건강 · 재고 · 자산)
col_nav, col_opt, col_out = st.columns([6, 1.5, 1])

with col_nav:
    selected = st.radio(
        "대시보드 선택",
        list(dashboards.keys()),
        horizontal=True,
        label_visibility="collapsed",
    )

with col_opt:
    with st.popover("⚙️ 높이", use_container_width=True):
        frame_height = st.slider("화면 높이 (px)", 700, 1600, 950, 50)

with col_out:
    if st.button("로그아웃", use_container_width=True):
        st.session_state["authenticated"] = False
        st.rerun()

# 4. 선택된 HTML 대시보드 렌더링
components.html(dashboards[selected], height=frame_height, scrolling=True)
