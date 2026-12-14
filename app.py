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

# 3. 양방향 연동 설정 읽기 (Secrets에 설정된 경우 자동 주입)
bridge_url = st.secrets.get("BRIDGE_URL", "").strip()
bridge_token = st.secrets.get("BRIDGE_TOKEN", "").strip()
bridge_ready = bool(bridge_url and bridge_token)

# 4. 상단 가로 메뉴 바 (캘린더 · 건강 · 재고 · 자산)
col_nav, col_status, col_opt, col_out = st.columns([5.2, 1.3, 1.2, 1])

with col_nav:
    selected = st.radio(
        "대시보드 선택",
        list(dashboards.keys()),
        horizontal=True,
        label_visibility="collapsed",
    )

with col_status:
    if bridge_ready:
        st.caption("🟢 시트 양방향 ON")
    else:
        st.caption("⚪ 로컬 모드")

with col_opt:
    with st.popover("⚙️ 높이", use_container_width=True):
        frame_height = st.slider("화면 높이 (px)", 700, 1600, 950, 50)

with col_out:
    if st.button("로그아웃", use_container_width=True):
        st.session_state["authenticated"] = False
        st.rerun()

# 5. 선택된 HTML에 양방향 브릿지 정보 주입 후 렌더링
html_content = dashboards[selected]
if bridge_ready:
    inject_script = (
        f"<script>"
        f"window.__BRIDGE_URL__ = {json.dumps(bridge_url)};"
        f"window.__BRIDGE_TOKEN__ = {json.dumps(bridge_token)};"
        f"</script>"
    )
    if "<head>" in html_content:
        html_content = html_content.replace("<head>", "<head>" + inject_script, 1)
    else:
        html_content = inject_script + html_content

components.html(html_content, height=frame_height, scrolling=True)
