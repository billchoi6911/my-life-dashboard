import pandas as pd
import streamlit as st
import sheet_api

DEFAULT_THRESHOLDS = {
    "low_price": 10,      # 저가·입문 라인 (~1.5만 단품)
    "daily_price": 15,    # 데일리 라인 (1.6~2.5만 단품)
    "mid_price": 12,      # 중상급 라인 (2.6~4.5만 단품)
    "premium_price": 8,   # 프리미엄 라인 (4.6만+ 단품)
    "cigarillo": 10,      # 릴로 라인 (시가릴로·틴)
    "mild": 10,           # 마일드 라인 (Mild / Mild+ 단품)
    "medium": 15,         # 미디엄 라인 (Medium 단품)
    "full": 15,           # 풀바디 라인 (Medium+ / Full 단품)
}

LINE_META = [
    ("low_price", "저가·입문 라인 (~1.5만)", "가격대"),
    ("daily_price", "데일리 라인 (1.6~2.5만)", "가격대"),
    ("mid_price", "중상급 라인 (2.6~4.5만)", "가격대"),
    ("premium_price", "프리미엄 라인 (4.6만+)", "가격대"),
    ("cigarillo", "릴로 라인 (시가릴로·틴)", "유형"),
    ("mild", "마일드 라인 (Mild / Mild+)", "바디감"),
    ("medium", "미디엄 라인 (Medium)", "바디감"),
    ("full", "풀바디 라인 (Medium+ / Full)", "바디감"),
]


def _safe_int(val, default: int = 0) -> int:
    try:
        if val is None or pd.isna(val):
            return default
        if isinstance(val, str):
            val = val.replace(",", "").strip()
            if not val:
                return default
        return int(round(float(val)))
    except Exception:
        return default


def _norm_strength(raw: str) -> str:
    s = str(raw or "").strip().lower().replace(" ", "")
    if not s:
        return "기타"
    if s in ("mild+", "mild-medium", "mild", "light"):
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
    explicit_rillo = ("tin", "틴", "cigarillo", "시가릴로", "릴로")
    # 윈스턴 처칠 일반 시가는 시가릴로로 오분류되지 않도록 보호
    if ("윈스턴" in comb or "winston" in comb) and not any(k in comb for k in explicit_rillo):
        return "단품"
    if any(k in comb for k in explicit_rillo + ("coronets", "primeros", "cubanitos", "senoritas", "puritos")):
        return "틴(시가릴로)"
    if any(k in comb for k in ("sampler", "box", "박스")):
        return "박스·샘플러"
    return "단품"


def _price_tier(price: int, item_type: str) -> str:
    if item_type == "틴(시가릴로)":
        return "릴로"
    if item_type == "박스·샘플러":
        return "박스·샘플러"
    if price <= 15000:
        return "저가·입문"
    if price <= 25000:
        return "데일리"
    if price <= 45000:
        return "중상급"
    return "프리미엄"


def _bump_th_ver():
    st.session_state["cigar_th_ver"] = int(st.session_state.get("cigar_th_ver", 0)) + 1


def _load_thresholds(force: bool = False) -> dict:
    if "cigar_thresholds" in st.session_state and not force:
        return st.session_state["cigar_thresholds"]

    th = dict(DEFAULT_THRESHOLDS)
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("cigar_thresholds")
            if isinstance(remote, dict):
                for k in th:
                    if k in remote and remote[k] is not None:
                        th[k] = max(1, _safe_int(remote[k], th[k]))
        except Exception:
            pass

    st.session_state["cigar_thresholds"] = th
    if force:
        _bump_th_ver()
    return th


def _save_thresholds(th: dict):
    st.session_state["cigar_thresholds"] = th
    _bump_th_ver()
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("cigar_thresholds", th)
            st.toast("☁️ 재고 부족 기준이 구글 시트에 저장되었습니다.")
        except Exception as e:
            st.error(f"기준 저장 실패: {e}")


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
                pr = max(0, _safe_int(r.get("price", 0)))
                qty = max(0, _safe_int(r.get("stock", 0)))
                inc = bool(r.get("isIncoming", False))
                itype = _infer_type(n, sz)
                items.append({
                    "id": idx,
                    "brand": b,
                    "name": n,
                    "strength": _norm_strength(r.get("strength", "")),
                    "size": sz,
                    "price": pr,
                    "qty": qty,
                    "type": itype,
                    "tier": _price_tier(pr, itype),
                    "isIncoming": inc,
                })
        except Exception as e:
            st.error(f"서산시가하우스 '전체재고' 시트 조회 실패: {e}")

    st.session_state["cigar_items"] = items
    return items


def _push_item_update(item: dict, new_qty: int, new_incoming: bool) -> bool:
    """구글 시트 반영이 성공한 경우에만 메모리 상태를 업데이트 (실패 시 화면 불일치 방지)"""
    if not sheet_api.is_configured():
        st.warning("Secrets 미설정 상태라 시트에 반영되지 않았습니다.")
        return False
    try:
        sheet_api.update_cigar_item(
            brand=item["brand"],
            name=item["name"],
            qty=new_qty,
            is_incoming=new_incoming,
        )
        item["qty"] = new_qty
        item["isIncoming"] = new_incoming
        st.toast(f"☁️ '{item['name']}' 시트 반영 완료 (수량 {new_qty}개 / {'입고예정' if new_incoming else '실물완료'})")
        return True
    except Exception as e:
        st.error(f"시트 반영 실패 (변경 취소됨): {e}")
        return False


def _diagnose_lines(items: list[dict], th: dict) -> list[dict]:
    """각 핵심 라인(저가/데일리/중상급/프리미엄/릴로/마일드/미디엄/풀바디)별 실물 및 입고예정 진단"""
    phys = [x for x in items if not x["isIncoming"] and x["qty"] > 0]
    inc = [x for x in items if x["isIncoming"]]

    phys_singles = [x for x in phys if x["type"] == "단품"]
    inc_singles = [x for x in inc if x["type"] == "단품"]
    total_single_qty = sum(x["qty"] for x in phys_singles) or 1

    def _pack(key: str, label: str, group: str, p_list: list[dict], i_list: list[dict], show_share: bool = False):
        p_qty = sum(x["qty"] for x in p_list)
        p_sku = len(p_list)
        i_qty = sum(x["qty"] for x in i_list)
        i_sku = len(i_list)
        target = max(1, _safe_int(th.get(key, 10), 10))
        share_pct = round((p_qty / total_single_qty) * 100, 1) if show_share else None

        if p_qty < target:
            level = "danger"   # 부족
        elif p_qty <= int(target * 1.3):
            level = "warn"     # 주의(기준 근접)
        else:
            level = "ok"       # 충분

        return {
            "key": key,
            "label": label,
            "group": group,
            "physQty": p_qty,
            "physSku": p_sku,
            "incQty": i_qty,
            "incSku": i_sku,
            "target": target,
            "gap": max(0, target - p_qty),
            "sharePct": share_pct,
            "level": level,
        }

    return [
        _pack(
            "low_price", "저가·입문 라인 (~1.5만)", "가격대",
            [x for x in phys_singles if x["price"] <= 15000],
            [x for x in inc_singles if x["price"] <= 15000],
        ),
        _pack(
            "daily_price", "데일리 라인 (1.6~2.5만)", "가격대",
            [x for x in phys_singles if 15000 < x["price"] <= 25000],
            [x for x in inc_singles if 15000 < x["price"] <= 25000],
        ),
        _pack(
            "mid_price", "중상급 라인 (2.6~4.5만)", "가격대",
            [x for x in phys_singles if 25000 < x["price"] <= 45000],
            [x for x in inc_singles if 25000 < x["price"] <= 45000],
        ),
        _pack(
            "premium_price", "프리미엄 라인 (4.6만+)", "가격대",
            [x for x in phys_singles if x["price"] > 45000],
            [x for x in inc_singles if x["price"] > 45000],
        ),
        _pack(
            "cigarillo", "릴로 라인 (시가릴로·틴)", "유형",
            [x for x in phys if x["type"] == "틴(시가릴로)"],
            [x for x in inc if x["type"] == "틴(시가릴로)"],
        ),
        _pack(
            "mild", "마일드 라인 (Mild / Mild+)", "바디감",
            [x for x in phys_singles if x["strength"] == "Mild +"],
            [x for x in inc_singles if x["strength"] == "Mild +"],
            show_share=True,
        ),
        _pack(
            "medium", "미디엄 라인 (Medium)", "바디감",
            [x for x in phys_singles if x["strength"] == "Medium"],
            [x for x in inc_singles if x["strength"] == "Medium"],
            show_share=True,
        ),
        _pack(
            "full", "풀바디 라인 (Medium+ / Full)", "바디감",
            [x for x in phys_singles if x["strength"] in ("Medium +", "Full")],
            [x for x in inc_singles if x["strength"] in ("Medium +", "Full")],
            show_share=True,
        ),
    ]


def _render_item_row(item: dict, key_prefix: str):
    with st.container(border=True):
        c1, c2, c3, c4, c5 = st.columns([3.5, 1.3, 1.6, 1.5, 1.3])
        badge = "🔴 입고예정" if item["isIncoming"] else ("⚠️ 품절임박" if item["qty"] == 1 else ("⚫ 품절" if item["qty"] == 0 else "🟢 실물보유"))
        c1.markdown(f"**[{item['brand']}]** {item['name']} &nbsp; `{badge}`")
        c1.caption(f"{item['tier']} · {item['strength']} · {item['size'] or '-'} · 단가 {item['price']:,}원")

        c2.markdown(f"**{item['qty'] * item['price']:,}원**")
        c2.caption("재고가치")

        b_m, b_q, b_p = c3.columns([1, 1.3, 1])
        if b_m.button("➖", key=f"{key_prefix}_m_{item['id']}", use_container_width=True):
            if _push_item_update(item, max(0, item["qty"] - 1), item["isIncoming"]):
                st.rerun()
        b_q.markdown(f"<div style='text-align:center;font-weight:700;padding-top:6px'>{item['qty']}개</div>", unsafe_allow_html=True)
        if b_p.button("➕", key=f"{key_prefix}_p_{item['id']}", use_container_width=True):
            if _push_item_update(item, item["qty"] + 1, item["isIncoming"]):
                st.rerun()

        toggle_lbl = "✅ 실물입고 완료" if item["isIncoming"] else "🔴 입고예정 표시"
        if c4.button(toggle_lbl, key=f"{key_prefix}_inc_{item['id']}", use_container_width=True):
            if _push_item_update(item, item["qty"], not item["isIncoming"]):
                st.rerun()

        c5.write(f"단가: {item['price']:,}원")


def render():
    items = _load_items()
    th = _load_thresholds()
    th_ver = int(st.session_state.get("cigar_th_ver", 0))

    h1, h2, h3 = st.columns([5.2, 1.4, 1.4])
    with h1:
        st.subheader("🚬 서산시가하우스 재고 경보 & 관리")
    with h2:
        with st.popover("⚙️ 부족 기준", use_container_width=True):
            st.caption("라인별 최소 보유 기준 (미만 시 부족 경보)")
            with st.form(f"cigar_th_form_{th_ver}"):
                new_th = {}
                for k, lbl, _ in LINE_META:
                    new_th[k] = st.number_input(
                        lbl,
                        min_value=1,
                        max_value=200,
                        value=int(th.get(k, 10)),
                        key=f"th_{k}_{th_ver}",
                    )
                if st.form_submit_button("기준 저장", type="primary", use_container_width=True):
                    _save_thresholds(new_th)
                    st.rerun()
    with h3:
        if st.button("🔄 새로고침", key="cigar_refresh", use_container_width=True):
            _load_items(force=True)
            _load_thresholds(force=True)
            st.rerun()

    if not items:
        st.info("표시할 재고 데이터가 없습니다. 상단 [🔄 새로고침]을 누르거나 구글 시트 연결을 확인해 주세요.")
        return

    in_stock = [x for x in items if not x["isIncoming"] and x["qty"] > 0]
    incoming = [x for x in items if x["isIncoming"]]
    urgent_one = [x for x in items if not x["isIncoming"] and x["qty"] == 1]

    # 1. 상단 4개 핵심 숫자 요약
    total_phys_qty = sum(x["qty"] for x in in_stock)
    total_phys_val = sum(x["qty"] * x["price"] for x in in_stock)
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("실물 보유", f"{total_phys_qty:,}개", f"{len(in_stock)}종")
    k2.metric("실물 재고 가치", f"{total_phys_val:,}원")
    k3.metric("입고 예정 (빨간 셀)", f"{sum(x['qty'] for x in incoming):,}개", f"{len(incoming)}종 대기")
    k4.metric("1개비 품절 임박", f"{len(urgent_one)}종")

    # ==================== 2. 핵심 체크 메시지 보드 (메인) ====================
    diag = _diagnose_lines(items, th)
    danger_lines = [d for d in diag if d["level"] == "danger"]
    warn_lines = [d for d in diag if d["level"] == "warn"]
    ok_lines = [d for d in diag if d["level"] == "ok"]

    with st.container(border=True):
        st.markdown("#### 🚨 지금 체크할 재고 메시지")

        if not danger_lines and not warn_lines:
            st.success("✅ **모든 라인(저가·데일리·중상급·프리미엄·릴로·마일드·미디엄·풀바디)의 실물 재고가 기준 이상 확보되어 있습니다.**")
        else:
            for d in danger_lines:
                inc_txt = f" · 🔵 입고예정 +{d['incQty']}개 대기" if d["incQty"] > 0 else " · 입고예정 없음"
                share_txt = f" (단품 비중 {d['sharePct']}%)" if d["sharePct"] is not None else ""
                st.error(
                    f"🚨 **{d['label']} 부족** — 현재 실물 **{d['physQty']}개** ({d['physSku']}종){share_txt} "
                    f"/ 기준 {d['target']}개 대비 **{d['gap']}개 부족**{inc_txt}"
                )

            for d in warn_lines:
                inc_txt = f" · 🔵 입고예정 +{d['incQty']}개" if d["incQty"] > 0 else ""
                share_txt = f" (단품 비중 {d['sharePct']}%)" if d["sharePct"] is not None else ""
                st.warning(
                    f"⚠️ **{d['label']} 여유 부족** — 현재 실물 **{d['physQty']}개** ({d['physSku']}종){share_txt} "
                    f"/ 기준({d['target']}개) 근접{inc_txt}"
                )

        if urgent_one:
            brand_cnt = {}
            for x in urgent_one:
                brand_cnt[x["brand"]] = brand_cnt.get(x["brand"], 0) + 1
            top_b = ", ".join(f"{b}({c}종)" for b, c in sorted(brand_cnt.items(), key=lambda kv: -kv[1])[:4])
            st.info(f"🔥 **1개비 품절 임박 {len(urgent_one)}종** — 주요 브랜드: {top_b}")

        if ok_lines:
            ok_summary = " · ".join(f"{d['label'].split(' ')[0]}({d['physQty']}개)" for d in ok_lines)
            st.caption(f"🟢 기준 충족(정상): {ok_summary}")

    # 빠른 액션 접힘 1: 입고 예정 도착 처리 (수량 0 포함 빨간 셀 전체 일관 표시)
    if incoming:
        with st.expander(f"🔴 입고 예정 도착 대기 ({len(incoming)}종 · 총 {sum(x['qty'] for x in incoming)}개) — 도착 시 원클릭 완료", expanded=False):
            for item in incoming:
                _render_item_row(item, "inc")

    # 빠른 액션 접힘 2: 1개비 품절 임박 품목만 보기
    if urgent_one:
        with st.expander(f"🔥 1개비 품절 임박 품목만 보기 ({len(urgent_one)}종)", expanded=False):
            for item in sorted(urgent_one, key=lambda x: (x["brand"], x["name"])):
                _render_item_row(item, "urg")

    # 라인별 상세 현황 표 (접힘)
    with st.expander("📋 라인별 실물·입고예정 수치 표 보기", expanded=False):
        status_map = {"danger": "🚨 부족", "warn": "⚠️ 주의", "ok": "🟢 정상"}
        df_line = pd.DataFrame([
            {
                "상태": status_map[d["level"]],
                "구분": d["group"],
                "라인": d["label"],
                "실물 수량": d["physQty"],
                "실물 종수": d["physSku"],
                "최소 기준": d["target"],
                "입고 예정": d["incQty"],
            }
            for d in diag
        ])
        st.dataframe(df_line, use_container_width=True, hide_index=True)

    # ==================== 3. 전체 재고 목록 (기본 접힘) ====================
    with st.expander(f"📦 전체 재고 목록 열기 · 검색 및 수량 수정 (총 {len(items)}종 / 실물 {total_phys_qty:,}개)", expanded=False):
        f1, f2, f3, f4 = st.columns([2, 1.5, 1.5, 2])
        mode = f1.selectbox(
            "재고 보기 모드",
            ["실물 재고만 (입고예정 제외)", "입고 예정 포함 전체", "입고 예정 품목만", "품절·임박 (1개 이하)"],
            key="cigar_mode",
        )
        brands = ["전체 브랜드"] + sorted(list({x["brand"] for x in items if x["brand"]}))
        sel_brand = f2.selectbox("브랜드", brands, key="cigar_brand")
        sel_line = f3.selectbox(
            "라인 필터",
            ["전체 라인", "저가·입문", "데일리", "중상급", "프리미엄", "릴로", "마일드(Mild+)", "미디엄(Medium)", "풀바디(Medium+/Full)"],
            key="cigar_line_filter",
        )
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
            if sel_line in ("저가·입문", "데일리", "중상급", "프리미엄", "릴로") and x["tier"] != sel_line:
                continue
            if sel_line == "마일드(Mild+)" and not (x["type"] == "단품" and x["strength"] == "Mild +"):
                continue
            if sel_line == "미디엄(Medium)" and not (x["type"] == "단품" and x["strength"] == "Medium"):
                continue
            if sel_line == "풀바디(Medium+/Full)" and not (x["type"] == "단품" and x["strength"] in ("Medium +", "Full")):
                continue
            if search_q and (search_q not in x["brand"].lower() and search_q not in x["name"].lower()):
                continue
            filtered.append(x)

        st.caption(f"검색 결과: **{len(filtered)}종** · 수량 `-`/`+` 또는 상태 버튼을 누르면 구글 시트 `전체재고` 탭에 즉시 반영됩니다.")
        for item in filtered:
            _render_item_row(item, "all")

    # ==================== 4. 브랜드별 요약 차트 (접힘) ====================
    with st.expander("📊 브랜드별 실물 재고 가치 요약", expanded=False):
        if in_stock:
            df_b = pd.DataFrame([
                {"브랜드": x["brand"], "수량": x["qty"], "재고가치": x["qty"] * x["price"]}
                for x in in_stock
            ]).groupby("브랜드", as_index=False).sum().sort_values("재고가치", ascending=False)
            st.bar_chart(df_b.set_index("브랜드")["재고가치"])
            st.dataframe(df_b, use_container_width=True, hide_index=True)
