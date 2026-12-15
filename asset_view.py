import json
import time
from datetime import datetime, timedelta, timezone
import pandas as pd
import streamlit as st
import sheet_api

KST = timezone(timedelta(hours=9))
GRADE_RATES = {"A": 0.85, "B": 0.75, "C": 0.65}


def _today_str() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


def _calc_assessed(list_price: int, grade: str) -> int:
    rate = GRADE_RATES.get(str(grade).upper(), 0.75)
    return int(round(int(list_price or 0) * rate))


def _default_overview() -> dict:
    return {
        "accounts": [
            {"구분": "유안타 CFD + 수시형RP(USD)", "평가금액": 0, "비고": "SOX 70% + QQQ 30% · 목표 MR 110%"},
            {"구분": "중개형 ISA (버크셔·채권)", "평가금액": 0, "비고": "RISE 버크셔TOP10 · SOL 중단기회사채 · KODEX 미국10년국채(H)"},
            {"구분": "연금저축 · IRP (수혈불가)", "평가금액": 0, "비고": "노후 자산 분리 관리"},
            {"구분": "브라질 국채 · 발행어음 · 예적금", "평가금액": 0, "비고": "노란우산 · 청년미래적금 · 교보/SBI"},
        ],
        "strategyNote": (
            "• 듀얼 엔진: SOX 70% + QQQ 30% (통합 목표 MR 110%)\n"
            "• 유안타 위탁 수시형RP(USD) 평일 15:00 마감 준수\n"
            "• MTS 미사용, 텔레그램 알람 수신 후 HTS 실행"
        ),
        "updatedAt": 0,
    }


def _default_cards() -> list[dict]:
    return [
        {"id": "wowri", "name": "우리 WOWRI", "goal": 600000, "noMin": False, "amount": 0, "route": "통신·건보·연금·가스"},
        {"id": "seosan", "name": "우체국 서산사랑 체크", "goal": 300000, "noMin": False, "amount": 0, "route": "서산 지역 실사용"},
        {"id": "mrlife", "name": "신한 Mr.Life (사업자)", "goal": 500000, "noMin": False, "amount": 0, "route": "학원 전기료·공과금"},
        {"id": "onoff", "name": "BC 바로 On&Off", "goal": 600000, "noMin": False, "amount": 0, "route": "외식·국세"},
        {"id": "mgs", "name": "하나 MG+S", "goal": 1000000, "noMin": False, "amount": 0, "route": "매쓰플랫·기타"},
        {"id": "rpm", "name": "신한 RPM+ Platinum#", "goal": 1000000, "noMin": False, "amount": 0, "route": "주유·상품권"},
        {"id": "hipoint", "name": "신한 Hi-Point (개인)", "goal": 1500000, "noMin": False, "amount": 0, "route": "아파트 관리비·개인생활비"},
        {"id": "lotte", "name": "롯데 LG헬로비전", "goal": 1000000, "noMin": False, "amount": 0, "route": "생활 결제"},
        {"id": "goat", "name": "BC 바로 GOAT", "goal": 1000000, "noMin": True, "amount": 0, "route": "무실적 · 100만원 한도 적립"},
    ]


def _load_books(force: bool = False) -> dict:
    if "asset_books_data" in st.session_state and not force:
        return st.session_state["asset_books_data"]

    data = {"books": [], "monthlyFlow": [], "sales": []}
    if sheet_api.is_configured():
        try:
            res = sheet_api.get_books()
            data["books"] = res.get("books", [])
            data["monthlyFlow"] = res.get("monthlyFlow", [])
            data["sales"] = res.get("sales", [])
        except Exception as e:
            st.warning(f"학원 '책' 탭 불러오기 실패: {e}")

    st.session_state["asset_books_data"] = data
    return data


def _save_books(data: dict, msg: str = "학원 '책' 탭에 양방향 저장되었습니다."):
    st.session_state["asset_books_data"] = data
    if sheet_api.is_configured():
        try:
            sheet_api.sync_books(data.get("books", []), data.get("sales", []))
            st.toast(f"☁️ {msg}")
        except Exception as e:
            st.error(f"학원 '책' 탭 저장 실패: {e}")
    else:
        st.toast("로컬 세션에 저장되었습니다.")


def _load_spend(force: bool = False) -> list[dict]:
    if "asset_spend_cards" in st.session_state and not force:
        return st.session_state["asset_spend_cards"]

    cards = _default_cards()
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("spending")
            if isinstance(remote, list) and len(remote) > 0:
                cards = remote
            elif isinstance(remote, dict):
                # Legacy dict {card_id: amount} compatibility
                for c in cards:
                    if c["id"] in remote:
                        c["amount"] = int(remote[c["id"]] or 0)
        except Exception as e:
            st.warning(f"카드 실적 불러오기 실패: {e}")

    st.session_state["asset_spend_cards"] = cards
    return cards


def _save_spend(cards: list[dict], msg: str = "카드 실적이 구글 시트에 저장되었습니다."):
    st.session_state["asset_spend_cards"] = cards
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("spending", cards)
            st.toast(f"☁️ {msg}")
        except Exception as e:
            st.error(f"카드 실적 저장 실패: {e}")
    else:
        st.toast("로컬 세션에 저장되었습니다.")


def _load_overview(force: bool = False) -> dict:
    if "asset_overview" in st.session_state and not force:
        return st.session_state["asset_overview"]

    ov = _default_overview()
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("asset_overview")
            if isinstance(remote, dict):
                ov.update(remote)
        except Exception as e:
            st.warning(f"총괄 자산 데이터 불러오기 실패: {e}")

    st.session_state["asset_overview"] = ov
    return ov


def _save_overview(ov: dict, msg: str = "총괄 자산 현황이 구글 시트에 저장되었습니다."):
    ov["updatedAt"] = int(time.time() * 1000)
    st.session_state["asset_overview"] = ov
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("asset_overview", ov)
            st.toast(f"☁️ {msg}")
        except Exception as e:
            st.error(f"총괄 자산 저장 실패: {e}")


def render():
    h1, h2 = st.columns([6, 1.5])
    with h1:
        st.subheader("📊 자산 · 학원 교재 · 카드 실적 통합 대시보드")
    with h2:
        if st.button("🔄 전체 새로고침", key="asset_refresh_all", use_container_width=True):
            _load_books(force=True)
            _load_spend(force=True)
            _load_overview(force=True)
            st.rerun()

    tab_ov, tab_books, tab_spend, tab_strat = st.tabs([
        "🌐 총괄 자산 현황",
        "📚 학원 교재 재고 (`책` 탭 양방향)",
        "💳 9카드 실적 관리",
        "📈 투자·CFD 운용 메모",
    ])

    # ==================== TAB 1: 총괄 자산 현황 ====================
    with tab_ov:
        ov = _load_overview()
        books_data = _load_books()
        book_val = sum(_calc_assessed(b.get("listPrice", 0), b.get("grade", "B")) * int(b.get("qty", 0) or 0) for b in books_data.get("books", []))
        cigar_items = st.session_state.get("cigar_items", [])
        cigar_val = sum(x["qty"] * x["price"] for x in cigar_items if not x.get("isIncoming"))

        accts = ov.get("accounts", [])
        fin_sum = sum(int(a.get("평가금액", 0) or 0) for a in accts)

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("금융·투자 계좌 합계", f"{fin_sum:,}원")
        k2.metric("학원 교재 평가가치", f"{book_val:,}원", f"{sum(int(b.get('qty', 0) or 0) for b in books_data.get('books', []))}권")
        k3.metric("시가샵 실물 재고가치", f"{cigar_val:,}원" if cigar_items else "재고 탭 조회 시 반영")
        k4.metric("합산 파악 자산", f"{fin_sum + book_val + cigar_val:,}원")

        st.markdown("#### 💼 계좌군별 평가금액 수정 (수정 후 아래 [저장] 클릭)")
        df_acct = pd.DataFrame(accts)
        edited_df = st.data_editor(
            df_acct,
            num_rows="dynamic",
            use_container_width=True,
            hide_index=True,
            key="ov_acct_editor",
        )
        if st.button("💾 계좌군 현황 구글 시트 저장", type="primary", key="save_ov_accts"):
            ov["accounts"] = edited_df.fillna({"구분": "", "평가금액": 0, "비고": ""}).to_dict(orient="records")
            _save_overview(ov)
            st.rerun()

    # ==================== TAB 2: 학원 교재 재고 ('책' 탭 양방향) ====================
    with tab_books:
        bdata = _load_books()
        books = bdata.get("books", [])
        sales = bdata.get("sales", [])

        total_qty = sum(int(b.get("qty", 0) or 0) for b in books)
        total_list = sum(int(b.get("listPrice", 0) or 0) * int(b.get("qty", 0) or 0) for b in books)
        total_ass = sum(_calc_assessed(b.get("listPrice", 0), b.get("grade", "B")) * int(b.get("qty", 0) or 0) for b in books)

        bk1, bk2, bk3, bk4 = st.columns(4)
        bk1.metric("보유 교재 권수", f"{total_qty:,}권", f"{len(books)}종")
        bk2.metric("정가 총액", f"{total_list:,}원")
        bk3.metric("등급 평가가치 (85/75/65%)", f"{total_ass:,}원")
        bk4.metric("누적 판매 기록", f"{len(sales)}건")

        with st.expander("➕ 새 교재 입고 추가 (`책` 탭에 행 자동 추가)", expanded=False):
            with st.form("add_book_form", clear_on_submit=True):
                c1, c2, c3, c4, c5 = st.columns([1.2, 2.8, 1, 1.3, 1])
                b_lvl = c1.selectbox("과정", ["초등", "중등", "고등", "기타"], index=1)
                b_title = c2.text_input("교재명")
                b_grade = c3.selectbox("등급", ["A", "B", "C"], index=1)
                b_lp = c4.number_input("정가(원)", 1000, 200000, 15000, 500)
                b_qty = c5.number_input("수량", 1, 500, 1)
                b_note = st.text_input("비고 (연구용 등)")
                if st.form_submit_button("교재 추가 및 시트 저장", type="primary"):
                    if b_title.strip():
                        next_id = max([int(x.get("id", 0) or 0) for x in books] + [0]) + 1
                        books.append({
                            "id": next_id,
                            "level": b_lvl,
                            "title": b_title.strip(),
                            "grade": b_grade,
                            "listPrice": int(b_lp),
                            "qty": int(b_qty),
                            "note": b_note.strip(),
                        })
                        bdata["books"] = books
                        _save_books(bdata, f"'{b_title.strip()}' 교재가 '책' 탭에 추가되었습니다.")
                        st.rerun()

        q_book = st.text_input("교재명 검색", placeholder="교재명으로 필터링...", key="book_search").strip().lower()
        for idx, b in enumerate(books):
            if q_book and q_book not in str(b.get("title", "")).lower():
                continue
            ass_unit = _calc_assessed(b.get("listPrice", 0), b.get("grade", "B"))
            qty = int(b.get("qty", 0) or 0)
            with st.container(border=True):
                c1, c2, c3, c4, c5 = st.columns([3.5, 1.5, 1.6, 1.3, 1.0])
                c1.markdown(f"**[{b.get('level', '중등')}]** {b.get('title', '')} &nbsp; `{b.get('grade', 'B')}급`")
                c1.caption(f"정가 {int(b.get('listPrice', 0)):,}원 → 평가단가 {ass_unit:,}원 · {b.get('note', '')}")

                c2.markdown(f"**{ass_unit * qty:,}원**")
                c2.caption("평가합계")

                bm, bq, bp = c3.columns([1, 1.2, 1])
                if bm.button("➖", key=f"bk_m_{idx}", use_container_width=True):
                    b["qty"] = max(0, qty - 1)
                    _save_books(bdata, f"'{b['title']}' 수량 {b['qty']}권으로 수정됨")
                    st.rerun()
                bq.markdown(f"<div style='text-align:center;font-weight:700;padding-top:6px'>{qty}권</div>", unsafe_allow_html=True)
                if bp.button("➕", key=f"bk_p_{idx}", use_container_width=True):
                    b["qty"] = qty + 1
                    _save_books(bdata, f"'{b['title']}' 수량 {b['qty']}권으로 수정됨")
                    st.rerun()

                if c4.button("📦 1권 출고", key=f"bk_sell_{idx}", disabled=(qty <= 0), use_container_width=True):
                    b["qty"] = qty - 1
                    sales.insert(0, {
                        "date": _today_str(),
                        "title": b["title"],
                        "grade": b.get("grade", "B"),
                        "qty": 1,
                        "amount": ass_unit,
                    })
                    bdata["sales"] = sales[:100]
                    _save_books(bdata, f"'{b['title']}' 1권 출고 처리 완료")
                    st.rerun()

                if c5.button("삭제", key=f"bk_del_{idx}", use_container_width=True):
                    books.pop(idx)
                    bdata["books"] = books
                    _save_books(bdata, "교재 행이 '책' 탭에서 삭제되었습니다.")
                    st.rerun()

        if sales:
            with st.expander("🧾 최근 교재 출고(판매) 이력", expanded=False):
                st.dataframe(pd.DataFrame(sales), use_container_width=True, hide_index=True)

    # ==================== TAB 3: 9카드 실적 관리 ====================
    with tab_spend:
        cards = _load_spend()
        total_spend = sum(int(c.get("amount", 0) or 0) for c in cards)
        total_goal = sum(int(c.get("goal", 0) or 0) for c in cards if not c.get("noMin"))

        s1, s2 = st.columns(2)
        s1.metric("카드 총 결제 누적액", f"{total_spend:,}원")
        s2.metric("실적 조건 카드 목표 합계", f"{total_goal:,}원")

        st.caption("각 카드의 이번 달 결제액을 수정한 뒤 **[💳 카드 실적 시트 저장]** 버튼을 누르세요. (GOAT 카드는 무실적 한도형)")
        with st.form("spend_cards_form"):
            updated_cards = []
            for idx, c in enumerate(cards):
                with st.container(border=True):
                    r1, r2, r3 = st.columns([3.2, 2.0, 2.8])
                    goal = int(c.get("goal", 0) or 0)
                    amt = int(c.get("amount", 0) or 0)
                    no_min = bool(c.get("noMin", False))
                    tag = "무실적·한도형" if no_min else f"목표 {goal:,}원"
                    r1.markdown(f"**{c['name']}** &nbsp; `{tag}`")
                    r1.caption(c.get("route", ""))

                    new_amt = r2.number_input(
                        "현재 결제액(원)",
                        min_value=0,
                        max_value=50000000,
                        value=amt,
                        step=10000,
                        key=f"sp_amt_{c['id']}_{idx}",
                    )
                    pct = min(1.0, new_amt / goal) if goal > 0 else 1.0
                    rem = max(0, goal - new_amt)
                    status_txt = f"한도 {pct*100:.0f}% 사용" if no_min else ("✅ 실적 달성!" if rem == 0 else f"잔여 {rem:,}원")
                    r3.write(status_txt)
                    r3.progress(pct)

                    c_copy = dict(c)
                    c_copy["amount"] = int(new_amt)
                    updated_cards.append(c_copy)

            if st.form_submit_button("💳 카드 실적 시트 저장", type="primary", use_container_width=True):
                _save_spend(updated_cards)
                st.rerun()

    # ==================== TAB 4: 투자·CFD 전략 메모 ====================
    with tab_strat:
        ov = _load_overview()
        st.markdown("#### 📌 포트폴리오 · CFD 운용 원칙 메모")
        note_in = st.text_area("운용 메모", value=ov.get("strategyNote", ""), height=220, label_visibility="collapsed")
        if st.button("💾 운용 메모 시트 저장", type="primary", key="save_strat_note"):
            ov["strategyNote"] = note_in
            _save_overview(ov, "운용 원칙 메모가 구글 시트에 저장되었습니다.")
            st.rerun()
