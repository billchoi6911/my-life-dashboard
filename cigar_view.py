import pandas as pd
import streamlit as st
import sheet_api


def _norm_strength(raw: str) -> str:
    s = str(raw or "").strip().lower().replace(" ", "")
    if not s:
        return "기타"
    if s in ("mild+", "mild-medium", "mild"):
        return "Mild +"
    if s in ("medium+", "medium-full"):
        return "Medium +"
    if s == "medium":
        return "Medium"
    if s in ("full", "full+"):
        return "Full"
    return "기타"


def _infer_type(name: str, size: str) -> str:
    comb = f"{name} {size}".lower()
    if any(k in comb for k in ("tin", "틴", "cigarillo", "coronets", "primeros", "cubanitos", "senoritas")):
        return "틴(시가릴로)"
    if any(k in comb for k in ("sampler", "box", "박스")):
        return "박스·샘플러"
    return "단품"


def _load_items(force: bool = False) -> list[dict]:
    if "cigar_items" in st.session_state and not force:
        return st.session_state["cigar_items"]

    items = []
    if sheet_api.is_configured():
        try:
            raw_list = sheet_api.get_cigar_inv()
            for idx, r in enumerate(raw_list):
                b = str(r.get("brand", "")).strip()
                n = str(r.get("name", "")).strip()
                sz = str(r.get("size", "")).strip()
                pr = int(r.get("price", 0) or 0)
                qty = int(r.get("stock", 0) or 0)
                inc = bool(r.get("isIncoming", False))
                items.append({
                    "id": idx,
                    "brand": b,
                    "name": n,
                    "strength": _norm_strength(r.get("strength", "")),
                    "size": sz,
                    "price": pr,
                    "qty": qty,
                    "type": _infer_type(n, sz),
                    "isIncoming": inc,
                })
        except Exception as e:
            st.error(f"서산시가하우스 '전체재고' 시트 조회 실패: {e}")

    st.session_state["cigar_items"] = items
    return items


def _push_item_update(item: dict):
    if not sheet_api.is_configured():
        st.warning("Secrets 미설정 상태라 시트에 반영되지 않았습니다.")
        return
    try:
        sheet_api.update_cigar_item(
            brand=item["brand"],
            name=item["name"],
            qty=item["qty"],
            is_incoming=item["isIncoming"],
        )
        st.toast(f"☁️ '{item['name']}' 시트 반영 완료 (수량 {item['qty']}개 / {'입고예정' if item['isIncoming'] else '실물완료'})")
    except Exception as e:
        st.error(f"시트 반영 실패: {e}")


def render():
    items = _load_items()

    h1, h2 = st.columns([6, 1.5])
    with h1:
        st.subheader("🚬 서산시가하우스 실시간 재고 관리 (`전체재고` 양방향)")
    with h2:
        if st.button("🔄 시트 새로고침", key="cigar_refresh", use_container_width=True):
            _load_items(force=True)
            st.rerun()

    if not items:
        st.info("표시할 재고 데이터가 없습니다. 상단 [🔄 시트 새로고침]을 누르거나 구글 시트 연결을 확인해 주세요.")
        return

    # KPI 요약
    in_stock = [x for x in items if not x["isIncoming"] and x["qty"] > 0]
    incoming = [x for x in items if x["isIncoming"]]
    low_stock = [x for x in items if not x["isIncoming"] and x["qty"] <= 1]

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("실물 보유 수량", f"{sum(x['qty'] for x in in_stock):,}개", f"{len(in_stock)}종 보유 중")
    k2.metric("실물 재고 가치", f"{sum(x['qty'] * x['price'] for x in in_stock):,}원")
    k3.metric("입고 예정 (빨간 셀)", f"{sum(x['qty'] for x in incoming):,}개", f"{len(incoming)}종 대기")
    k4.metric("품절·임박 (1개 이하)", f"{len(low_stock)}종")

    # 필터 바
    f1, f2, f3, f4 = st.columns([2, 1.5, 1.5, 2])
    mode = f1.selectbox(
        "재고 보기 모드",
        ["실물 재고만 (입고예정 제외)", "입고 예정 포함 전체", "입고 예정 품목만", "품절·임박 (1개 이하)"],
        key="cigar_mode",
    )
    brands = ["전체 브랜드"] + sorted(list({x["brand"] for x in items if x["brand"]}))
    sel_brand = f2.selectbox("브랜드", brands, key="cigar_brand")
    sel_type = f3.selectbox("구분", ["전체", "단품", "틴(시가릴로)", "박스·샘플러"], key="cigar_type")
    search_q = f4.text_input("품목명 검색", placeholder="예: 다비도프, 처칠...", key="cigar_search").strip().lower()

    filtered = []
    for x in items:
        if mode == "실물 재고만 (입고예정 제외)" and (x["isIncoming"] or x["qty"] <= 0):
            continue
        if mode == "입고 예정 품목만" and not x["isIncoming"]:
            continue
        if mode == "품절·임박 (1개 이하)" and (x["isIncoming"] or x["qty"] > 1):
            continue
        if sel_brand != "전체 브랜드" and x["brand"] != sel_brand:
            continue
        if sel_type != "전체" and x["type"] != sel_type:
            continue
        if search_q and (search_q not in x["brand"].lower() and search_q not in x["name"].lower()):
            continue
        filtered.append(x)

    st.caption(f"검색 결과: **{len(filtered)}종** · 수량 `-`/`+` 또는 상태 버튼을 누르면 구글 시트 `전체재고` 탭에 즉시 반영됩니다.")

    # 품목별 양방향 카드 리스트
    for item in filtered:
        with st.container(border=True):
            c1, c2, c3, c4, c5 = st.columns([3.5, 1.3, 1.6, 1.5, 1.3])
            badge = "🔴 입고예정" if item["isIncoming"] else ("⚠️ 재고부족" if item["qty"] <= 1 else "🟢 실물보유")
            c1.markdown(f"**[{item['brand']}]** {item['name']} &nbsp; `{badge}`")
            c1.caption(f"{item['type']} · {item['strength']} · {item['size'] or '-'} · 단가 {item['price']:,}원")

            c2.markdown(f"**{item['qty'] * item['price']:,}원**")
            c2.caption("재고가치")

            # - / 수량 / + 버튼
            b_m, b_q, b_p = c3.columns([1, 1.3, 1])
            if b_m.button("➖", key=f"cg_m_{item['id']}", use_container_width=True):
                item["qty"] = max(0, item["qty"] - 1)
                _push_item_update(item)
                st.rerun()
            b_q.markdown(f"<div style='text-align:center;font-weight:700;padding-top:6px'>{item['qty']}개</div>", unsafe_allow_html=True)
            if b_p.button("➕", key=f"cg_p_{item['id']}", use_container_width=True):
                item["qty"] += 1
                _push_item_update(item)
                st.rerun()

            # 입고예정 <-> 실물완료 전환 버튼
            toggle_lbl = "✅ 실물입고 완료" if item["isIncoming"] else "🔴 입고예정 표시"
            if c4.button(toggle_lbl, key=f"cg_inc_{item['id']}", use_container_width=True):
                item["isIncoming"] = not item["isIncoming"]
                _push_item_update(item)
                st.rerun()

            c5.write(f"단가: {item['price']:,}원")

    # 브랜드별 실물 재고 요약 차트
    with st.expander("📊 브랜드별 실물 재고 가치 요약", expanded=False):
        if in_stock:
            df_b = pd.DataFrame([
                {"브랜드": x["brand"], "수량": x["qty"], "재고가치": x["qty"] * x["price"]}
                for x in in_stock
            ]).groupby("브랜드", as_index=False).sum().sort_values("재고가치", ascending=False)
            st.bar_chart(df_b.set_index("브랜드")["재고가치"])
            st.dataframe(df_b, use_container_width=True, hide_index=True)
