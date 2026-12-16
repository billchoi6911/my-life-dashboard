import re
import time
from datetime import datetime, date, timedelta, timezone
import pandas as pd
import streamlit as st
import sheet_api

KST = timezone(timedelta(hours=9))

ROLE_LABELS = {
    "auto": "🤖 자동 판별 (학원·시가샵)",
    "academy": "🏫 학원비 전용",
    "cigar": "🚬 시가샵 전용",
    "ignore": "🚫 무시 (개인 계좌)",
}
ROLE_KEYS = list(ROLE_LABELS.keys())

STATUS_META = {
    "pending": ("⏳", "확인 대기"),
    "auto_applied": ("🤖", "학원비 자동 Y 완료"),
    "applied_academy": ("🏫", "학원비 Y 반영"),
    "applied_cigar": ("🚬", "시가샵 매출 반영"),
    "ignored": ("🗑️", "무시됨"),
}

CAT_BADGES = {
    "academy": "🏫 학원비",
    "academy_guess": "🏫 학원비 추정",
    "cigar": "🚬 시가샵",
    "unknown": "❓ 미분류",
}


def _now_kst() -> datetime:
    return datetime.now(KST)


def _today_kst() -> date:
    return _now_kst().date()


def _safe_int(val, default: int = 0) -> int:
    try:
        if val is None or pd.isna(val):
            return default
        if isinstance(val, str):
            val = val.replace(",", "").replace("₩", "").strip()
            if not val:
                return default
        return int(round(float(val)))
    except Exception:
        return default


def _norm_str(val) -> str:
    return re.sub(r"\s+", "", str(val or "").strip())


def _default_config() -> dict:
    return {
        "autoApplyTuition": True,
        "accounts": [
            {
                "bank": "신한은행",
                "suffix": "",
                "role": "auto",
                "label": "신한은행 기본 (학원비·시가샵 자동 판별)",
            },
            {
                "bank": "우리은행",
                "suffix": "",
                "role": "academy",
                "label": "우리은행 전체 계좌 (학원비 전용)",
            },
        ],
        "payerMap": {},
        "ignoreSenders": [
            "삼성증권",
            "유안타",
            "미래에셋",
            "교보증권",
            "키움증권",
            "이자",
            "캐시백",
            "카드",
            "국세청",
        ],
    }


def _normalize_config(raw) -> dict:
    cfg = _default_config()
    if isinstance(raw, dict):
        if "autoApplyTuition" in raw:
            cfg["autoApplyTuition"] = bool(raw["autoApplyTuition"])
        if isinstance(raw.get("accounts"), list) and len(raw["accounts"]) > 0:
            clean_accts = []
            for a in raw["accounts"]:
                if not isinstance(a, dict):
                    continue
                bank = str(a.get("bank", "")).strip()
                if not bank:
                    continue
                role = str(a.get("role", "auto")).strip()
                if role not in ROLE_LABELS:
                    role = "auto"
                clean_accts.append({
                    "bank": bank,
                    "suffix": re.sub(r"\D", "", str(a.get("suffix", "") or ""))[-6:],
                    "role": role,
                    "label": str(a.get("label", "") or "").strip(),
                })
            if clean_accts:
                cfg["accounts"] = clean_accts
        if isinstance(raw.get("payerMap"), dict):
            pm = {}
            for k, v in raw["payerMap"].items():
                ks = str(k or "").strip()
                if not ks:
                    continue
                if isinstance(v, dict) and v.get("studentName"):
                    pm[ks] = {
                        "studentName": str(v.get("studentName", "")).strip(),
                        "rawName": str(v.get("rawName", v.get("studentName", ""))).strip(),
                    }
                elif isinstance(v, str) and v.strip():
                    pm[ks] = {"studentName": v.strip(), "rawName": v.strip()}
            cfg["payerMap"] = pm
        if isinstance(raw.get("ignoreSenders"), list):
            cfg["ignoreSenders"] = [str(x).strip() for x in raw["ignoreSenders"] if str(x).strip()]
    return cfg


def _bump_ver():
    st.session_state["dep_widget_ver"] = int(st.session_state.get("dep_widget_ver", 0)) + 1


def _load_config(force: bool = False) -> dict:
    if "deposit_config" in st.session_state and not force:
        return st.session_state["deposit_config"]
    raw = None
    if sheet_api.is_configured():
        try:
            raw = sheet_api.get_kv("deposit_config")
        except Exception as e:
            st.warning(f"입금 자동화 설정 불러오기 실패: {e}")
    cfg = _normalize_config(raw)
    st.session_state["deposit_config"] = cfg
    if force:
        _bump_ver()
    return cfg


def _save_config(cfg: dict, msg: str = "입금 자동화 설정이 저장되었습니다."):
    st.session_state["deposit_config"] = cfg
    _bump_ver()
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("deposit_config", cfg)
            st.toast(f"☁️ {msg}")
        except Exception as e:
            st.error(f"설정 저장 실패: {e}")
    else:
        st.toast("로컬 세션에 저장되었습니다.")


def _load_queue(force: bool = False) -> list[dict]:
    if "deposit_queue" in st.session_state and not force:
        return st.session_state["deposit_queue"]
    queue = []
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("deposit_queue")
            if isinstance(remote, list):
                queue = [x for x in remote if isinstance(x, dict)]
        except Exception as e:
            st.warning(f"입금 대기함 불러오기 실패: {e}")
    st.session_state["deposit_queue"] = queue
    return queue


def _save_queue(queue: list[dict], msg: str | None = None):
    st.session_state["deposit_queue"] = queue
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("deposit_queue", queue[:150])
            if msg:
                st.toast(f"☁️ {msg}")
        except Exception as e:
            st.error(f"대기함 저장 실패: {e}")
    elif msg:
        st.toast(msg)


def _load_tuition_items(year: int, force: bool = False) -> dict:
    cache = st.session_state.setdefault("cal_tuition_cache", {})
    if year in cache and not force:
        return cache[year]
    bundle = {"year": year, "exists": False, "items": [], "sheetName": f"납부내역({year})"}
    if sheet_api.is_configured():
        try:
            res = sheet_api.get_tuition(year)
            bundle["exists"] = bool(res.get("exists", False))
            bundle["sheetName"] = res.get("sheetName", f"납부내역({year})")
            bundle["items"] = res.get("items", []) or []
        except Exception:
            pass
    cache[year] = bundle
    return bundle


def _load_cigar_customers(force: bool = False) -> list[dict]:
    if "cigar_customers" in st.session_state and not force:
        return (st.session_state["cigar_customers"] or {}).get("customers", []) or []
    if sheet_api.is_configured():
        try:
            res = sheet_api.get_cigar_customers()
            if isinstance(res, dict) and res.get("configured") is not False:
                custs = res.get("customers", []) or []
                st.session_state["cigar_customers"] = {"live": True, "customers": custs}
                return custs
        except Exception:
            pass
    return []


def _guess_student_index(dep: dict, tuition_items: list[dict], payer_map: dict, target_month: int) -> int:
    """입금 건에 가장 적합한 학생 드롭다운 기본 인덱스 추론 (0 = 선택 안 함)"""
    if not tuition_items:
        return 0

    # 1) Apps Script가 이미 매칭한 학생명/행번호
    m_name = _norm_str(dep.get("matchedStudent", ""))
    m_row = _safe_int(dep.get("matchedRowNum", 0))
    for i, it in enumerate(tuition_items):
        if m_row and _safe_int(it.get("rowNum", 0)) == m_row:
            return i + 1
        if m_name and _norm_str(it.get("name", "")) == m_name:
            return i + 1

    # 2) payerMap 학습 매핑
    sender = str(dep.get("sender", "")).strip()
    sender_n = _norm_str(sender)
    for k, v in (payer_map or {}).items():
        if _norm_str(k) == sender_n:
            mapped_n = _norm_str(v.get("studentName", ""))
            for i, it in enumerate(tuition_items):
                if _norm_str(it.get("name", "")) == mapped_n or _norm_str(it.get("rawName", "")) == mapped_n:
                    return i + 1

    # 3) 학생명 직접 일치
    if sender_n:
        for i, it in enumerate(tuition_items):
            if _norm_str(it.get("name", "")) == sender_n or _norm_str(it.get("rawName", "")) == sender_n:
                return i + 1

    # 4) 금액 일치하는 미납 학생이 딱 1명일 때만 자동 추천
    amt = _safe_int(dep.get("amount", 0))
    if amt > 0:
        unpaid_same_amt = [
            i + 1 for i, it in enumerate(tuition_items)
            if _safe_int(it.get("amount", 0)) == amt
            and str((it.get("statuses") or {}).get(str(target_month), "")).strip().upper() not in ("Y", "X")
        ]
        if len(unpaid_same_amt) == 1:
            return unpaid_same_amt[0]

    return 0


def _find_matching_customer(sender: str, customers: list[dict]) -> dict | None:
    sn = _norm_str(sender)
    if not sn:
        return None
    hits = [c for c in customers if _norm_str(c.get("name", "")) == sn]
    return hits[0] if len(hits) == 1 else None


def _cb_apply_sim_preset(bank: str, text: str):
    st.session_state["dep_sim_bank_sel"] = bank
    st.session_state["dep_sim_text_in"] = text


def render():
    today_d = _today_kst()
    cfg = _load_config()
    queue = _load_queue()
    tuition_bundle = _load_tuition_items(today_d.year)
    tuition_items = tuition_bundle.get("items", [])
    cigar_customers = _load_cigar_customers()

    if "dep_widget_ver" not in st.session_state:
        st.session_state["dep_widget_ver"] = 0
    wver = st.session_state["dep_widget_ver"]

    h1, h2 = st.columns([6, 1.5])
    with h1:
        st.subheader("📥 입금 알림 자동화 (신한 · 우리은행 실시간 연동)")
    with h2:
        if st.button("🔄 새로고침", key="dep_refresh", use_container_width=True):
            _load_config(force=True)
            _load_queue(force=True)
            _load_tuition_items(today_d.year, force=True)
            _load_cigar_customers(force=True)
            st.rerun()

    pending_list = [x for x in queue if x.get("status", "pending") == "pending"]
    auto_list = [x for x in queue if x.get("status") == "auto_applied"]
    done_list = [x for x in queue if x.get("status") in ("auto_applied", "applied_academy", "applied_cigar")]
    cur_ym = today_d.strftime("%Y-%m")
    auto_this_month = [x for x in auto_list if str(x.get("date", "")).startswith(cur_ym)]

    pending_sum = sum(_safe_int(x.get("amount", 0)) for x in pending_list)
    done_sum = sum(_safe_int(x.get("amount", 0)) for x in done_list)

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("⏳ 확인 대기", f"{len(pending_list)}건", f"₩{pending_sum:,}" if pending_sum else "대기 없음")
    k2.metric("🤖 이번 달 자동 Y 반영", f"{len(auto_this_month)}건", "자동 반영 ON" if cfg.get("autoApplyTuition") else "자동 반영 OFF")
    k3.metric("✅ 누적 처리 완료", f"{len(done_list)}건", f"₩{done_sum:,}")
    k4.metric("🧠 학습된 입금자 매핑", f"{len(cfg.get('payerMap', {}))}명", f"무시 규칙 {len(cfg.get('ignoreSenders', []))}개")

    tab_pending, tab_log, tab_cfg, tab_guide = st.tabs([
        f"⏳ 확인 대기 ({len(pending_list)}건)",
        f"✅ 처리 로그 ({len(queue) - len(pending_list)}건)",
        "⚙️ 계좌 · 입금자 매핑 · 규칙",
        "🧪 테스트 & 📱 MacroDroid 설정",
    ])

    # ==========================================================================
    # TAB 1: ⏳ 확인 대기함 (원클릭 학원비 Y / 시가샵 매출 / 무시)
    # ==========================================================================
    with tab_pending:
        if not pending_list:
            st.success("🎉 현재 확인 대기 중인 입금 알림이 없습니다.")
            st.caption(
                "갤럭시 MacroDroid를 연결하면 신한은행·우리은행 입금 알림이 이곳에 실시간 도착합니다. "
                "먼저 **[🧪 테스트 & 📱 MacroDroid 설정]** 탭에서 모의 알림을 보내 동작을 확인해 볼 수 있습니다."
            )
        else:
            pf1, pf2 = st.columns([3.5, 2.5])
            cat_filter = pf1.radio(
                "분류 필터",
                ["전체", "🏫 학원비 후보", "🚬 시가샵 후보", "❓ 미분류"],
                horizontal=True,
                key="dep_cat_filter",
            )
            bank_filter = pf2.selectbox("은행 필터", ["전체 은행", "신한은행", "우리은행", "기타"], key="dep_bank_filter")

            shown_pending = []
            for dep in pending_list:
                cat = dep.get("category", "unknown")
                bnk = dep.get("bank", "기타")
                if cat_filter == "🏫 학원비 후보" and cat not in ("academy", "academy_guess"):
                    continue
                if cat_filter == "🚬 시가샵 후보" and cat != "cigar":
                    continue
                if cat_filter == "❓ 미분류" and cat != "unknown":
                    continue
                if bank_filter != "전체 은행" and bnk != bank_filter:
                    continue
                shown_pending.append(dep)

            if not shown_pending:
                st.info("선택한 필터 조건에 해당하는 대기 건이 없습니다.")
            else:
                stu_labels = ["— 학생 선택 —"] + [
                    f"[{it.get('grade', '-')}] {it['name']} (매월 {it.get('dueDay') or '-'}일 · ₩{_safe_int(it.get('amount', 0)):,})"
                    for it in tuition_items
                ]

                for idx, dep in enumerate(shown_pending):
                    did = str(dep.get("id") or f"dep_{idx}")
                    bank = str(dep.get("bank") or "기타")
                    bank_icon = "🟦" if bank == "신한은행" else ("💙" if bank == "우리은행" else "🏦")
                    acct_sfx = str(dep.get("accountSuffix") or "").strip()
                    acct_txt = f" (`*{acct_sfx}`)" if acct_sfx else ""
                    sender = str(dep.get("sender") or "입금자 미상")
                    amt = _safe_int(dep.get("amount", 0))
                    dep_date = str(dep.get("date") or today_d.isoformat())
                    rec_at = str(dep.get("receivedAt") or dep_date)
                    cat = dep.get("category", "unknown")
                    cat_badge = CAT_BADGES.get(cat, "❓ 미분류")

                    try:
                        dep_dt = date.fromisoformat(dep_date)
                        dep_year, dep_month = dep_dt.year, dep_dt.month
                    except Exception:
                        dep_year, dep_month = today_d.year, today_d.month

                    target_month = _safe_int(dep.get("matchedMonth"), dep_month)
                    if not (1 <= target_month <= 12):
                        target_month = dep_month

                    with st.container(border=True):
                        top1, top2 = st.columns([4.5, 1.8])
                        top1.markdown(
                            f"{bank_icon} **{bank}**{acct_txt} &nbsp;·&nbsp; **{sender}** &nbsp;·&nbsp; "
                            f"**`₩{amt:,}`** &nbsp; `{cat_badge}`"
                        )
                        top2.caption(f"🕒 {rec_at}")

                        if dep.get("appliedNote"):
                            st.caption(f"💡 {dep['appliedNote']}")

                        with st.expander("원본 알림 문구 보기", expanded=False):
                            st.code(str(dep.get("rawText") or ""), language=None)

                        # --- 액션 영역: 1) 학원비 Y 반영 | 2) 시가샵 반영 | 3) 무시 ---
                        a_col1, a_col2, a_col3 = st.columns([3.0, 2.2, 1.3])

                        # 1) 학원비 납입(Y) 반영
                        with a_col1:
                            def_stu_idx = _guess_student_index(dep, tuition_items, cfg.get("payerMap", {}), target_month)
                            sc1, sc2 = st.columns([3.0, 1.2])
                            sel_stu_idx = sc1.selectbox(
                                "학생 선택",
                                options=list(range(len(stu_labels))),
                                index=min(def_stu_idx, len(stu_labels) - 1),
                                format_func=lambda i: stu_labels[i],
                                label_visibility="collapsed",
                                key=f"dep_stu_{did}_{wver}",
                            )
                            sel_m = sc2.selectbox(
                                "월",
                                options=list(range(1, 13)),
                                index=target_month - 1,
                                format_func=lambda m: f"{m}월",
                                label_visibility="collapsed",
                                key=f"dep_mon_{did}_{wver}",
                            )
                            b_ac1, b_ac2 = st.columns([2.2, 2.0])
                            learn_payer = b_ac1.checkbox(
                                "입금자명 기억",
                                value=True,
                                key=f"dep_learn_{did}_{wver}",
                                help="다음 달부터 이 입금자명이 들어오면 해당 학생으로 자동 인식합니다.",
                            )
                            if b_ac2.button(
                                "✅ 학원비(Y)",
                                key=f"dep_ok_acad_{did}",
                                type="primary" if cat in ("academy", "academy_guess") else "secondary",
                                disabled=(sel_stu_idx == 0),
                                use_container_width=True,
                            ):
                                chosen_it = tuition_items[sel_stu_idx - 1]
                                try:
                                    sheet_api.update_tuition(
                                        year=dep_year,
                                        row_num=int(chosen_it["rowNum"]),
                                        month=int(sel_m),
                                        status="Y",
                                        note="",
                                        expected_name=str(chosen_it.get("rawName", "")),
                                    )
                                    # 학습 매핑 저장
                                    if learn_payer and sender and sender != "입금자 미상":
                                        cfg.setdefault("payerMap", {})[sender] = {
                                            "studentName": chosen_it["name"],
                                            "rawName": str(chosen_it.get("rawName", chosen_it["name"])),
                                        }
                                        _save_config(cfg, f"'{sender}' → '{chosen_it['name']}' 매핑을 학습했습니다.")

                                    dep["status"] = "applied_academy"
                                    dep["matchedStudent"] = chosen_it["name"]
                                    dep["matchedRowNum"] = chosen_it["rowNum"]
                                    dep["matchedMonth"] = int(sel_m)
                                    dep["matchedYear"] = int(dep_year)
                                    dep["appliedNote"] = f"{dep_year}년 {sel_m}월 '{chosen_it['name']}' Y 반영 완료"
                                    _save_queue(queue, f"'{chosen_it['name']}' {sel_m}월 학원비(Y) 시트 반영 완료!")
                                    st.session_state.pop("cal_tuition_cache", None)
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"학원비 Y 반영 실패: {e}")

                        # 2) 시가샵 매출 반영 (신한은행 기본 노출, 우리은행도 필요 시 사용 가능)
                        with a_col2:
                            matched_cust = _find_matching_customer(sender, cigar_customers)
                            if st.button(
                                "📦 시가샵 품목 입력",
                                key=f"dep_go_cigar_{did}",
                                type="primary" if cat == "cigar" else "secondary",
                                help="시가샵 관리 → 매출관리 탭으로 이동하며 입금자명·금액·날짜를 자동 채워줍니다.",
                                use_container_width=True,
                            ):
                                st.session_state["pos_prefill_deposit"] = {
                                    "depositId": did,
                                    "date": dep_date,
                                    "bank": bank,
                                    "sender": sender if sender != "입금자 미상" else "",
                                    "amount": amt,
                                }
                                st.session_state["pos_draft_ver"] = int(st.session_state.get("pos_draft_ver", 0)) + 1
                                st.session_state.pop("pos_draft", None)
                                st.session_state["pending_nav_target"] = "🚬 시가샵 관리"
                                st.rerun()

                            with st.popover("💵 매출만 즉시 기록", use_container_width=True):
                                st.caption(f"**{dep_date}** · `₩{amt:,}` · 입금자 **{sender}**")
                                if matched_cust:
                                    st.success(
                                        f"🟢 기존 손님 일치: **{matched_cust['name']}** (누적 ₩{_safe_int(matched_cust.get('total', 0)):,})"
                                    )
                                    inc_cust = st.checkbox(
                                        "손님 탭 기존 행에도 이어서 기록",
                                        value=True,
                                        key=f"dep_cg_cust_{did}",
                                    )
                                else:
                                    st.info("기존 `손님` 탭에 동일 이름 없음 → `매출` 탭만 기록됩니다.")
                                    inc_cust = False

                                cg_memo = st.text_input(
                                    "메모 (선택)",
                                    value=f"입금자동화({bank} · {sender})",
                                    key=f"dep_cg_memo_{did}",
                                )
                                if st.button("💾 시가샵 매출 즉시 반영", type="primary", key=f"dep_cg_now_{did}", use_container_width=True):
                                    try:
                                        cust_payload = None
                                        if inc_cust and matched_cust:
                                            cust_payload = {
                                                "mode": "existing",
                                                "rowNum": matched_cust["rowNum"],
                                                "name": matched_cust["name"],
                                                "phone": matched_cust["phone"],
                                            }
                                        sheet_api.record_cigar_sale(
                                            sale_date=dep_date,
                                            total_amount=amt,
                                            items=[],
                                            customer=cust_payload,
                                            summary_note=cg_memo.strip(),
                                        )
                                        dep["status"] = "applied_cigar"
                                        dep["appliedNote"] = (
                                            f"시가샵 매출 ₩{amt:,} 즉시 반영"
                                            + (f" (+손님 {matched_cust['name']})" if cust_payload else "")
                                        )
                                        _save_queue(queue, f"시가샵 매출 ₩{amt:,} 반영 완료!")
                                        for k_clr in ("cigar_customers", "asset_cigar_cf"):
                                            st.session_state.pop(k_clr, None)
                                        st.rerun()
                                    except Exception as e:
                                        st.error(f"시가샵 매출 반영 실패: {e}")

                        # 3) 무시 / 자동무시 등록
                        with a_col3:
                            if st.button("🗑️ 무시", key=f"dep_ign_{did}", use_container_width=True):
                                dep["status"] = "ignored"
                                dep["appliedNote"] = "개인 입금 무시 처리"
                                _save_queue(queue, "해당 입금 건을 무시 처리했습니다.")
                                st.rerun()
                            if st.button(
                                "🚫 자동무시",
                                key=f"dep_autoign_{did}",
                                help="앞으로 이 입금자명 알림은 대기함에 올라오지 않도록 자동 제외합니다.",
                                use_container_width=True,
                            ):
                                if sender and sender != "입금자 미상" and sender not in cfg["ignoreSenders"]:
                                    cfg["ignoreSenders"].append(sender)
                                    _save_config(cfg, f"'{sender}'을(를) 자동 무시 목록에 추가했습니다.")
                                dep["status"] = "ignored"
                                dep["appliedNote"] = f"'{sender}' 자동 무시 등록"
                                _save_queue(queue)
                                st.rerun()

    # ==========================================================================
    # TAB 2: ✅ 처리 로그 (자동 Y 반영 내역 + 되돌리기)
    # ==========================================================================
    with tab_log:
        processed = [x for x in queue if x.get("status", "pending") != "pending"]
        if not processed:
            st.info("처리 완료된 입금 로그가 아직 없습니다.")
        else:
            lf1, lf2 = st.columns([4, 2])
            log_filter = lf1.radio(
                "상태 보기",
                ["전체", "🤖 자동 Y 반영", "🏫 학원비 완료", "🚬 시가샵 완료", "🗑️ 무시됨"],
                horizontal=True,
                key="dep_log_filter",
            )
            if lf2.button("🧹 무시된 항목 일괄 정리", key="dep_purge_ignored", use_container_width=True):
                new_q = [x for x in queue if x.get("status") != "ignored"]
                _save_queue(new_q, "무시된 항목을 정리했습니다.")
                st.rerun()

            for idx, dep in enumerate(processed):
                stt = dep.get("status", "")
                if log_filter == "🤖 자동 Y 반영" and stt != "auto_applied":
                    continue
                if log_filter == "🏫 학원비 완료" and stt not in ("auto_applied", "applied_academy"):
                    continue
                if log_filter == "🚬 시가샵 완료" and stt != "applied_cigar":
                    continue
                if log_filter == "🗑️ 무시됨" and stt != "ignored":
                    continue

                did = str(dep.get("id") or f"log_{idx}")
                icon, st_lbl = STATUS_META.get(stt, ("✅", stt))
                with st.container(border=True):
                    lc1, lc2 = st.columns([4.8, 1.6])
                    lc1.markdown(
                        f"{icon} **[{st_lbl}]** {dep.get('bank', '')} · **{dep.get('sender', '')}** · "
                        f"`₩{_safe_int(dep.get('amount', 0)):,}` ({dep.get('receivedAt', dep.get('date', ''))})"
                    )
                    if dep.get("appliedNote"):
                        lc1.caption(dep["appliedNote"])

                    if stt in ("auto_applied", "applied_academy") and dep.get("matchedRowNum") and dep.get("matchedMonth"):
                        if lc2.button("↩️ Y취소·복구", key=f"dep_undo_y_{did}", use_container_width=True):
                            try:
                                sheet_api.update_tuition(
                                    year=_safe_int(dep.get("matchedYear"), today_d.year),
                                    row_num=int(dep["matchedRowNum"]),
                                    month=int(dep["matchedMonth"]),
                                    status="",
                                    note="",
                                )
                                dep["status"] = "pending"
                                dep["appliedNote"] = "Y 취소 후 확인 대기로 복구됨"
                                _save_queue(queue, "시트 Y를 취소하고 확인 대기로 복구했습니다.")
                                st.session_state.pop("cal_tuition_cache", None)
                                st.rerun()
                            except Exception as e:
                                st.error(f"Y 취소 실패: {e}")
                    else:
                        if lc2.button("↩️ 대기로 복구", key=f"dep_reopen_{did}", use_container_width=True):
                            dep["status"] = "pending"
                            dep["appliedNote"] = "확인 대기로 복구됨"
                            _save_queue(queue, "확인 대기로 복구했습니다.")
                            st.rerun()

    # ==========================================================================
    # TAB 3: ⚙️ 계좌 · 입금자 매핑 · 자동 무시 규칙
    # ==========================================================================
    with tab_cfg:
        # 1) 자동 반영 옵션
        with st.container(border=True):
            st.markdown("#### 🤖 학원비 완전 자동 `Y` 반영 설정")
            auto_on = st.toggle(
                "확실한 학원비 입금은 확인 대기 없이 즉시 `납부내역` 시트에 `Y` 자동 입력",
                value=bool(cfg.get("autoApplyTuition", True)),
                key=f"dep_auto_y_{wver}",
                help="입금자명이 학습 매핑(또는 학생명)과 1:1 일치하고, 해당 월 미납 상태이며, 원비 금액까지 정확히 일치할 때만 자동 반영합니다. 그 외(금액 차이·신규 입금자)는 안전하게 확인 대기함에 올라갑니다.",
            )
            if auto_on != bool(cfg.get("autoApplyTuition", True)):
                cfg["autoApplyTuition"] = auto_on
                _save_config(cfg, f"학원비 자동 Y 반영을 {'ON' if auto_on else 'OFF'}으로 저장했습니다.")
                st.rerun()

        # 2) 계좌별 역할 설정 (신한은행 · 우리은행 다계좌 지원)
        with st.container(border=True):
            st.markdown("#### 🏦 은행 · 계좌별 분류 규칙 (우리은행 다계좌 · 신한은행 분리)")
            st.caption(
                "• **우리은행**은 기본 규칙(`끝자리 공란` → `🏫 학원비 전용`)만으로 여러 개 계좌의 학원비 입금을 전부 잡습니다. "
                "우리은행 중 **개인 용돈 계좌**만 제외하고 싶으면 해당 계좌 끝 4자리를 행으로 추가해 `🚫 무시 (개인 계좌)`로 지정하세요.  \n"
                "• **신한은행**은 학원 계좌와 시가샵 계좌가 다르면 끝 4자리씩 등록해 `🏫 학원비 전용` / `🚬 시가샵 전용`으로 100% 분리할 수 있고, 같은 계좌라면 기본 `🤖 자동 판별`을 두면 됩니다."
            )
            acct_df = pd.DataFrame([
                {
                    "은행": a.get("bank", "신한은행"),
                    "계좌끝자리(선택)": a.get("suffix", ""),
                    "역할": a.get("role", "auto"),
                    "메모": a.get("label", ""),
                }
                for a in cfg.get("accounts", [])
            ])
            ed_accts = st.data_editor(
                acct_df,
                num_rows="dynamic",
                use_container_width=True,
                hide_index=True,
                column_config={
                    "은행": st.column_config.SelectboxColumn("은행", options=["신한은행", "우리은행", "기타"]),
                    "계좌끝자리(선택)": st.column_config.TextColumn("계좌끝자리 (비우면 해당 은행 전체)", help="예: 1234"),
                    "역할": st.column_config.SelectboxColumn(
                        "역할",
                        options=ROLE_KEYS,
                        help="auto=자동판별, academy=학원비전용, cigar=시가샵전용, ignore=무시",
                    ),
                    "메모": st.column_config.TextColumn("메모"),
                },
                key=f"dep_ed_accts_{wver}",
            )
            if st.button("💾 계좌 규칙 저장", type="primary", key="dep_save_accts"):
                new_accts = []
                for _, r in ed_accts.iterrows():
                    bnk = "" if pd.isna(r.get("은행")) else str(r.get("은행", "")).strip()
                    if not bnk:
                        continue
                    sfx = "" if pd.isna(r.get("계좌끝자리(선택)")) else re.sub(r"\D", "", str(r.get("계좌끝자리(선택)", "")))[-6:]
                    rl = "auto" if pd.isna(r.get("역할")) else str(r.get("역할", "auto")).strip()
                    if rl not in ROLE_LABELS:
                        rl = "auto"
                    lbl = "" if pd.isna(r.get("메모")) else str(r.get("메모", "")).strip()
                    new_accts.append({"bank": bnk, "suffix": sfx, "role": rl, "label": lbl})
                cfg["accounts"] = new_accts
                _save_config(cfg, "은행·계좌 분류 규칙을 저장했습니다.")
                st.rerun()

        # 3) 입금자명 -> 학생명 학습 매핑
        with st.container(border=True):
            st.markdown("#### 🧠 입금자명(학부모) → 학생명 매핑 관리")
            st.caption("학부모 성함으로 원비가 입금되는 경우 미리 등록해 두면 첫 달부터 자동 `Y`가 적용됩니다. (대기함에서 1번 승인할 때도 자동 추가됩니다.)")

            with st.form(f"dep_add_payer_{wver}", clear_on_submit=True):
                pm1, pm2, pm3 = st.columns([2.2, 2.8, 1.2])
                p_sender = pm1.text_input("입금자명 (학부모 성함)", placeholder="예: 김OO")
                stu_opts = [it["name"] for it in tuition_items]
                if stu_opts:
                    p_stu = pm2.selectbox("연결할 학생", options=stu_opts)
                else:
                    p_stu = pm2.text_input("연결할 학생명")
                with pm3:
                    st.write("")
                    add_pm = st.form_submit_button("➕ 매핑 추가", type="primary", use_container_width=True)
                if add_pm and p_sender.strip() and p_stu.strip():
                    matched_it = next((x for x in tuition_items if x["name"] == p_stu.strip()), None)
                    cfg.setdefault("payerMap", {})[p_sender.strip()] = {
                        "studentName": p_stu.strip(),
                        "rawName": matched_it["rawName"] if matched_it else p_stu.strip(),
                    }
                    _save_config(cfg, f"'{p_sender.strip()}' → '{p_stu.strip()}' 매핑을 저장했습니다.")
                    st.rerun()

            payer_map = cfg.get("payerMap", {})
            if not payer_map:
                st.caption("등록된 입금자 매핑이 아직 없습니다.")
            else:
                for idx_p, (pk, pv) in enumerate(sorted(payer_map.items())):
                    pc1, pc2 = st.columns([5, 1])
                    pc1.write(f"• **{pk}** → `{pv.get('studentName', '')}`")
                    if pc2.button("삭제", key=f"dep_del_pm_{idx_p}", use_container_width=True):
                        cfg["payerMap"].pop(pk, None)
                        _save_config(cfg, f"'{pk}' 매핑을 삭제했습니다.")
                        st.rerun()

        # 4) 자동 무시 키워드
        with st.container(border=True):
            st.markdown("#### 🚫 자동 무시할 입금자명 키워드 (내 계좌 이체 · 증권 · 이자 등)")
            st.caption("여기에 **본인 성함**을 추가해 두면 내 계좌 간 이체 알림은 자동으로 걸러집니다. (쉼표로 구분)")
            cur_ign_str = ", ".join(cfg.get("ignoreSenders", []))
            new_ign_str = st.text_input("무시 키워드 목록", value=cur_ign_str, key=f"dep_ign_in_{wver}")
            if st.button("💾 무시 키워드 저장", key="dep_save_ign"):
                cfg["ignoreSenders"] = [x.strip() for x in new_ign_str.split(",") if x.strip()]
                _save_config(cfg, "자동 무시 키워드를 저장했습니다.")
                st.rerun()

    # ==========================================================================
    # TAB 4: 🧪 테스트 시뮬레이터 & 📱 MacroDroid 설정 가이드
    # ==========================================================================
    with tab_guide:
        with st.container(border=True):
            st.markdown("#### 🧪 입금 알림 실시간 테스트 시뮬레이터")
            st.caption("실제 갤럭시 MacroDroid를 연결하기 전에, 은행 푸시/문자 문구를 넣어 Apps Script 파싱과 대기함/자동 `Y` 동작을 바로 검증할 수 있습니다.")

            if "dep_sim_bank_sel" not in st.session_state:
                st.session_state["dep_sim_bank_sel"] = "우리은행"
            if "dep_sim_text_in" not in st.session_state:
                st.session_state["dep_sim_text_in"] = "[우리은행] 입금 450,000원 김학부모 1002-***-1234 잔액 2,350,000원"

            pr1, pr2, pr3, pr4 = st.columns(4)
            pr1.button(
                "💙 우리 학원비 샘플",
                key="sim_p1",
                on_click=_cb_apply_sim_preset,
                args=("우리은행", "[우리은행] 입금 450,000원 김학부모 1002-***-1234 잔액 2,350,000원"),
                use_container_width=True,
            )
            pr2.button(
                "🟦 신한 학원비 샘플",
                key="sim_p2",
                on_click=_cb_apply_sim_preset,
                args=("신한은행", "[신한은행] 12/16 14:20 110-***-5678 입금 400,000원 이학부모 잔액 1,800,000원"),
                use_container_width=True,
            )
            pr3.button(
                "🚬 신한 시가샵 샘플",
                key="sim_p3",
                on_click=_cb_apply_sim_preset,
                args=("신한은행", "[신한은행] 입금 85,000원 홍길동 110-***-9999 잔액 1,885,000원"),
                use_container_width=True,
            )
            pr4.button(
                "🚫 출금 무시 샘플",
                key="sim_p4",
                on_click=_cb_apply_sim_preset,
                args=("신한은행", "[신한은행] 출금 50,000원 카드결제 110-***-9999 잔액 1,835,000원"),
                use_container_width=True,
            )

            sim_bank = st.selectbox(
                "은행 선택",
                ["신한은행", "우리은행", "기타"],
                key="dep_sim_bank_sel",
            )
            sim_text = st.text_area(
                "알림 본문 (실제 은행 푸시나 문자를 그대로 붙여넣어 테스트 가능)",
                height=90,
                key="dep_sim_text_in",
            )
            sb1, sb2 = st.columns(2)
            if sb1.button("🔍 파싱만 미리보기 (시트 미저장)", key="dep_sim_dry", use_container_width=True):
                try:
                    res = sheet_api.ingest_deposit(sim_bank, sim_bank, sim_text, dry_run=True)
                    st.json(res)
                except Exception as e:
                    st.error(f"테스트 실패 (Apps Script 최신 배포 여부를 확인하세요): {e}")
            if sb2.button("🚀 실제 대기함에 테스트 전송", type="primary", key="dep_sim_live", use_container_width=True):
                try:
                    res = sheet_api.ingest_deposit(sim_bank, sim_bank, sim_text, dry_run=False)
                    if res.get("ignored"):
                        st.info(f"자동 무시됨: `{res.get('reason')}`")
                    else:
                        st.success(f"✅ 처리 완료! 상태: `{res.get('status')}` · 분류: `{res.get('category')}`")
                        _load_queue(force=True)
                        st.session_state.pop("cal_tuition_cache", None)
                    st.json(res)
                except Exception as e:
                    st.error(f"전송 실패: {e}")

        with st.container(border=True):
            st.markdown("#### 📱 갤럭시 MacroDroid 연동 가이드 (무료 · 2분 설정)")
            st.markdown(
                """
1. 플레이스토어에서 **MacroDroid** 설치 → 알림 접근 권한 허용
2. **매크로 추가** 2개 (또는 1개에 트리거 2개 묶기):
   * **트리거 (Triggers):** `기기 이벤트` → `알림` → `알림 수신됨`
     * **앱 선택:** `신한 SOL뱅크`, `우리WON뱅킹` *(문자로 받으시면 `메시지` 앱 추가)*
     * **텍스트 내용 포함:** `입금`
   * **동작 (Actions):** `웹 상호작용` → **`HTTP 요청`**
     * **요청 방식:** `GET` *(Google Apps Script 302 리다이렉트에 가장 안정적)*
     * **URL:** Streamlit Secrets의 `BRIDGE_URL` (`https://script.google.com/macros/s/.../exec`)
     * **쿼리 매개변수 (Query Parameters) 5개 추가:**
       * `action` = `ingest_deposit`
       * `token` = *(Apps Script의 `API_TOKEN` 값)*
       * `bank` = `[not_app_name]` *(알림 보낸 앱 이름 자동 전달)*
       * `title` = `[not_title]`
       * `text` = `[notification]`
   * **제약조건 (선택):** 없음 (화면 꺼져 있어도 백그라운드 자동 전송)
3. 같은 입금에 대해 **앱 푸시 + 문자**가 동시에 와도 Apps Script가 **최근 10분 내 동일 은행·금액·입금자 중복을 자동 차단**합니다.
                """
            )
