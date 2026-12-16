import json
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
    "card_settlement": "💳 카드 매출 정산 전용",
    "ignore": "🚫 무시 (개인 계좌)",
}
ROLE_KEYS = list(ROLE_LABELS.keys())

STATUS_META = {
    "pending": ("⏳", "확인 대기"),
    "auto_applied": ("🤖", "학원비 자동 Y 완료"),
    "applied_academy": ("🏫", "학원비 Y 반영"),
    "applied_book": ("📚", "교재비 확인 완료"),
    "applied_cigar": ("🚬", "시가샵 매출 반영"),
    "card_logged": ("💳", "카드 정산 자동 기록"),
    "ignored": ("🗑️", "무시됨"),
}

CAT_BADGES = {
    "academy": "🏫 학원비",
    "academy_guess": "🏫 학원비 추정",
    "academy_book": "🏫 학원비 + 📚 교재비",
    "book": "📚 교재비",
    "cigar": "🚬 시가샵",
    "card_settlement": "💳 카드 정산",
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
        "allowComboAutoY": False,
        "bookMaxAmount": 60000,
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
                "label": "우리은행 전체 계좌 (학원비·교재비 · 카드정산 자동분리)",
            },
        ],
        "payerMap": {},
        "cigarRegulars": [],
        "ignoreSenders": [
            "예금결산이자",
            "마이신한포인트",
            "WON꿀머니",
            "우리카드포인트",
            "우리오픈뱅킹반환",
            "네이버페이충전",
            "삼성증권",
            "유안타",
            "미래에셋",
            "교보증권",
            "키움증권",
            "이자",
            "캐시백",
            "국세청",
        ],
    }


def _normalize_config(raw) -> dict:
    cfg = _default_config()
    if isinstance(raw, dict):
        if "autoApplyTuition" in raw:
            cfg["autoApplyTuition"] = bool(raw["autoApplyTuition"])
        if "allowComboAutoY" in raw:
            cfg["allowComboAutoY"] = bool(raw["allowComboAutoY"])
        if "bookMaxAmount" in raw:
            bmax = _safe_int(raw["bookMaxAmount"], 60000)
            if bmax >= 10000:
                cfg["bookMaxAmount"] = bmax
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
        if isinstance(raw.get("cigarRegulars"), list):
            cfg["cigarRegulars"] = list(dict.fromkeys(str(x).strip() for x in raw["cigarRegulars"] if str(x).strip()))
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
            sheet_api.set_kv("deposit_queue", queue[:200])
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

    m_name = _norm_str(dep.get("matchedStudent", ""))
    m_row = _safe_int(dep.get("matchedRowNum", 0))
    for i, it in enumerate(tuition_items):
        if m_row and _safe_int(it.get("rowNum", 0)) == m_row:
            return i + 1
        if m_name and _norm_str(it.get("name", "")) == m_name:
            return i + 1

    sender_candidates = [
        _norm_str(dep.get("sender", "")),
        _norm_str(dep.get("senderCore", "")),
    ]
    sender_candidates = [x for x in sender_candidates if x]

    for k, v in (payer_map or {}).items():
        if _norm_str(k) in sender_candidates:
            mapped_n = _norm_str(v.get("studentName", ""))
            for i, it in enumerate(tuition_items):
                if _norm_str(it.get("name", "")) == mapped_n or _norm_str(it.get("rawName", "")) == mapped_n:
                    return i + 1

    for sc in sender_candidates:
        for i, it in enumerate(tuition_items):
            if _norm_str(it.get("name", "")) == sc or _norm_str(it.get("rawName", "")) == sc:
                return i + 1

    for sc in sender_candidates:
        if re.fullmatch(r"[가-힣]{2,3}", sc):
            hits = []
            for i, it in enumerate(tuition_items):
                base_n = _norm_str(re.sub(r"\([^)]*\)", "", str(it.get("rawName") or it.get("name") or "")))
                if len(base_n) >= 3 and base_n[1:] == sc:
                    hits.append(i + 1)
            if len(hits) == 1:
                return hits[0]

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


def _find_matching_customer(sender: str, sender_core: str, customers: list[dict]) -> dict | None:
    cands = [x for x in (_norm_str(sender), _norm_str(sender_core)) if x]
    if not cands:
        return None
    hits = [c for c in customers if _norm_str(c.get("name", "")) in cands]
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

    cur_ym = today_d.strftime("%Y-%m")
    pending_list = [x for x in queue if x.get("status", "pending") == "pending"]
    auto_this_month = [x for x in queue if x.get("status") == "auto_applied" and str(x.get("date", "")).startswith(cur_ym)]
    sett_this_month = [
        x for x in queue
        if x.get("status") == "card_logged" and str(x.get("date", "")).startswith(cur_ym)
    ]

    pending_sum = sum(_safe_int(x.get("amount", 0)) for x in pending_list)
    sett_sum_m = sum(_safe_int(x.get("amount", 0)) for x in sett_this_month)

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("⏳ 확인 대기", f"{len(pending_list)}건", f"₩{pending_sum:,}" if pending_sum else "대기 없음")
    k2.metric("🤖 이번 달 자동 Y 반영", f"{len(auto_this_month)}건", "자동 반영 ON" if cfg.get("autoApplyTuition") else "자동 반영 OFF")
    k3.metric("💳 이번 달 카드 정산", f"{len(sett_this_month)}건", f"₩{sett_sum_m:,}" if sett_sum_m else "내역 없음")
    k4.metric("🧠 학습된 입금자 매핑", f"{len(cfg.get('payerMap', {}))}명", f"교재비 기준 ₩{_safe_int(cfg.get('bookMaxAmount', 60000)):,} 미만")

    tab_pending, tab_log, tab_cfg, tab_guide = st.tabs([
        f"⏳ 확인 대기 ({len(pending_list)}건)",
        f"✅ 처리 로그 ({len(queue) - len(pending_list)}건)",
        "⚙️ 계좌 · 입금자 매핑 · 규칙",
        "🧪 테스트 & 📱 MacroDroid 설정",
    ])

    # ==========================================================================
    # TAB 1: ⏳ 확인 대기함
    # ==========================================================================
    with tab_pending:
        if not pending_list:
            st.success("🎉 현재 확인 대기 중인 입금 알림이 없습니다.")
            st.caption(
                "신한·우리은행 입금 알림이 도착하면 이곳에 자동 분류되어 올라옵니다. "
                "(카드 매출 정산 입금은 대기함을 어지럽히지 않고 **[✅ 처리 로그 → 💳 카드 정산]**에만 자동 기록됩니다.)"
            )
        else:
            pf1, pf2 = st.columns([3.8, 2.2])
            cat_filter = pf1.radio(
                "분류 필터",
                ["전체", "🏫 학원비 후보", "📚 교재비", "🚬 시가샵 후보", "❓ 미분류"],
                horizontal=True,
                key="dep_cat_filter",
            )
            bank_filter = pf2.selectbox("은행 필터", ["전체 은행", "신한은행", "우리은행", "기타"], key="dep_bank_filter")

            shown_pending = []
            for dep in pending_list:
                cat = dep.get("category", "unknown")
                bnk = dep.get("bank", "기타")
                if cat_filter == "🏫 학원비 후보" and cat not in ("academy", "academy_guess", "academy_book"):
                    continue
                if cat_filter == "📚 교재비" and cat not in ("book", "academy_book"):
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
                    sender_core = str(dep.get("senderCore") or sender)
                    amt = _safe_int(dep.get("amount", 0))
                    dep_date = str(dep.get("date") or today_d.isoformat())
                    rec_at = str(dep.get("receivedAt") or dep_date)
                    cat = dep.get("category", "unknown")
                    cat_badge = CAT_BADGES.get(cat, "❓ 미분류")
                    book_amt = _safe_int(dep.get("bookAmount", 0))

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
                        core_hint = f" → `{sender_core}`" if (sender_core and _norm_str(sender_core) != _norm_str(sender)) else ""
                        top1.markdown(
                            f"{bank_icon} **{bank}**{acct_txt} &nbsp;·&nbsp; **{sender}**{core_hint} &nbsp;·&nbsp; "
                            f"**`₩{amt:,}`** &nbsp; `{cat_badge}`"
                        )
                        top2.caption(f"🕒 {rec_at}")

                        if dep.get("appliedNote"):
                            st.caption(f"💡 {dep['appliedNote']}")

                        with st.expander("원본 알림 문구 보기", expanded=False):
                            st.code(str(dep.get("rawText") or ""), language=None)

                        # --- 액션 영역: 1) 학원비/교재비 | 2) 시가샵 반영 | 3) 무시 ---
                        a_col1, a_col2, a_col3 = st.columns([3.0, 2.2, 1.3])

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
                            b_ac1, b_ac2, b_ac3 = st.columns([1.6, 1.5, 1.5])
                            learn_payer = b_ac1.checkbox(
                                "입금자 기억",
                                value=True,
                                key=f"dep_learn_{did}_{wver}",
                                help="다음부터 이 입금자명(정제 이름)이 들어오면 해당 학생으로 자동 매칭합니다.",
                            )
                            if b_ac2.button(
                                "✅ 학원비(Y)",
                                key=f"dep_ok_acad_{did}",
                                type="primary" if cat in ("academy", "academy_guess", "academy_book") else "secondary",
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
                                    learn_key = sender_core if (sender_core and sender_core != "입금자 미상") else sender
                                    if learn_payer and learn_key and learn_key != "입금자 미상":
                                        cfg.setdefault("payerMap", {})[learn_key] = {
                                            "studentName": chosen_it["name"],
                                            "rawName": str(chosen_it.get("rawName", chosen_it["name"])),
                                        }
                                        _save_config(cfg, f"'{learn_key}' → '{chosen_it['name']}' 매핑을 학습했습니다.")

                                    dep["status"] = "applied_academy"
                                    dep["matchedStudent"] = chosen_it["name"]
                                    dep["matchedRowNum"] = chosen_it["rowNum"]
                                    dep["matchedRows"] = [int(chosen_it["rowNum"])]
                                    dep["matchedMonth"] = int(sel_m)
                                    dep["matchedYear"] = int(dep_year)
                                    extra_bk = f" (+교재비 ₩{book_amt:,})" if (cat == "academy_book" and book_amt > 0) else ""
                                    dep["appliedNote"] = f"{dep_year}년 {sel_m}월 '{chosen_it['name']}' Y 반영 완료{extra_bk}"
                                    _save_queue(queue, f"'{chosen_it['name']}' {sel_m}월 학원비(Y) 시트 반영 완료!")
                                    st.session_state.pop("cal_tuition_cache", None)
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"학원비 Y 반영 실패: {e}")

                            if b_ac3.button(
                                "📚 교재비 확인",
                                key=f"dep_ok_book_{did}",
                                type="primary" if cat == "book" else "secondary",
                                help="원비(Y)를 건드리지 않고 교재비 입금 확인 완료로 처리합니다.",
                                use_container_width=True,
                            ):
                                stu_txt = ""
                                if sel_stu_idx > 0:
                                    chosen_it = tuition_items[sel_stu_idx - 1]
                                    stu_txt = f" ({chosen_it['name']})"
                                    dep["matchedStudent"] = chosen_it["name"]
                                    learn_key = sender_core if (sender_core and sender_core != "입금자 미상") else sender
                                    if learn_payer and learn_key and learn_key != "입금자 미상":
                                        cfg.setdefault("payerMap", {})[learn_key] = {
                                            "studentName": chosen_it["name"],
                                            "rawName": str(chosen_it.get("rawName", chosen_it["name"])),
                                        }
                                        _save_config(cfg, f"'{learn_key}' → '{chosen_it['name']}' 매핑을 학습했습니다.")
                                dep["status"] = "applied_book"
                                dep["category"] = "book"
                                dep["bookAmount"] = amt
                                dep["appliedNote"] = f"📚 교재비 ₩{amt:,} 입금 확인 완료{stu_txt}"
                                _save_queue(queue, f"교재비 ₩{amt:,} 확인 처리 완료!")
                                st.rerun()

                        with a_col2:
                            matched_cust = _find_matching_customer(sender, sender_core, cigar_customers)
                            if st.button(
                                "📦 시가샵 품목 입력",
                                key=f"dep_go_cigar_{did}",
                                type="primary" if cat == "cigar" else "secondary",
                                help="시가샵 관리 → 매출관리 탭으로 이동하며 입금자명·금액·날짜를 자동 채워줍니다.",
                                use_container_width=True,
                            ):
                                prefill_sender = (
                                    matched_cust["name"]
                                    if matched_cust
                                    else (sender_core if sender_core != "입금자 미상" else "")
                                )
                                st.session_state["pos_prefill_deposit"] = {
                                    "depositId": did,
                                    "date": dep_date,
                                    "bank": bank,
                                    "sender": prefill_sender,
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
                                ign_kw = sender_core if (sender_core and sender_core != "입금자 미상") else sender
                                if ign_kw and ign_kw != "입금자 미상" and ign_kw not in cfg["ignoreSenders"]:
                                    cfg["ignoreSenders"].append(ign_kw)
                                    _save_config(cfg, f"'{ign_kw}'을(를) 자동 무시 목록에 추가했습니다.")
                                dep["status"] = "ignored"
                                dep["appliedNote"] = f"'{ign_kw}' 자동 무시 등록"
                                _save_queue(queue)
                                st.rerun()

    # ==========================================================================
    # TAB 2: ✅ 처리 로그 (자동 Y · 교재비 · 시가샵 · 카드/지역화폐 정산 로그)
    # ==========================================================================
    with tab_log:
        processed = [x for x in queue if x.get("status", "pending") != "pending"]
        if not processed:
            st.info("처리 완료된 입금 로그가 아직 없습니다.")
        else:
            lf1, lf2 = st.columns([4.6, 1.4])
            log_filter = lf1.radio(
                "상태 보기",
                ["전체", "🤖 자동 Y", "🏫 학원비", "📚 교재비", "🚬 시가샵", "💳 카드 정산", "🗑️ 무시됨"],
                horizontal=True,
                key="dep_log_filter",
            )
            if lf2.button("🧹 무시 항목 정리", key="dep_purge_ignored", use_container_width=True):
                new_q = [x for x in queue if x.get("status") != "ignored"]
                _save_queue(new_q, "무시된 항목을 정리했습니다.")
                st.rerun()

            if log_filter == "💳 카드 정산":
                all_cards = [x for x in processed if x.get("status") == "card_logged"]
                st.info(
                    f"💳 **이번 달({cur_ym}) 카드 정산 입금:** {len(sett_this_month)}건 · `₩{sett_sum_m:,}` "
                    f"(누적 {len(all_cards)}건 · `₩{sum(_safe_int(x.get('amount', 0)) for x in all_cards):,}`)"
                )

            for idx, dep in enumerate(processed):
                stt = dep.get("status", "")
                if log_filter == "🤖 자동 Y" and stt != "auto_applied":
                    continue
                if log_filter == "🏫 학원비" and stt not in ("auto_applied", "applied_academy"):
                    continue
                if log_filter == "📚 교재비" and stt != "applied_book":
                    continue
                if log_filter == "🚬 시가샵" and stt != "applied_cigar":
                    continue
                if log_filter == "💳 카드 정산" and stt != "card_logged":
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

                    undo_rows = dep.get("matchedRows") if isinstance(dep.get("matchedRows"), list) and dep.get("matchedRows") else (
                        [int(dep["matchedRowNum"])] if dep.get("matchedRowNum") else []
                    )
                    if stt in ("auto_applied", "applied_academy") and undo_rows and dep.get("matchedMonth"):
                        if lc2.button("↩️ Y취소·복구", key=f"dep_undo_y_{did}", use_container_width=True):
                            try:
                                for r_num in undo_rows:
                                    sheet_api.update_tuition(
                                        year=_safe_int(dep.get("matchedYear"), today_d.year),
                                        row_num=int(r_num),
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
        # 0) 설정 JSON 원클릭 가져오기 / 내보내기 (비공개 시트에 즉시 반영)
        with st.expander("📤 설정 JSON 원클릭 불러오기 · 📥 백업 (계좌 · 학부모 매핑 · 무시 목록 일괄 적용)", expanded=False):
            st.caption("내 PC의 `deposit_config_seed.json`을 업로드하면 계좌 규칙·학부모 매핑·시가샵 단골·무시 키워드가 비공개 구글 시트(`통합_DB`)에 한 번에 적용됩니다.")
            up_cfg = st.file_uploader("설정 JSON 파일 선택", type=["json"], key=f"dep_cfg_up_{wver}")
            if up_cfg is not None:
                if st.button("☁️ 설정 JSON 일괄 적용", type="primary", key="dep_cfg_import_btn"):
                    try:
                        loaded = json.load(up_cfg)
                        norm_cfg = _normalize_config(loaded)
                        _save_config(norm_cfg, "입금 자동화 설정 JSON이 구글 시트에 일괄 적용되었습니다!")
                        st.rerun()
                    except Exception as e:
                        st.error(f"JSON 불러오기 실패: {e}")
            st.download_button(
                "📥 현재 입금 자동화 설정 JSON 백업",
                data=json.dumps(cfg, ensure_ascii=False, indent=2),
                file_name=f"deposit_config_backup_{today_d.isoformat()}.json",
                mime="application/json",
            )

        # 1) 자동 반영 & 교재비 기준 설정
        with st.container(border=True):
            st.markdown("#### 🤖 학원비 자동 `Y` · 교재비 판정 기준 설정")
            auto_on = st.toggle(
                "확실한 학원비 입금은 확인 대기 없이 즉시 `납부내역` 시트에 `Y` 자동 입력 (수학+과학 합산 포함)",
                value=bool(cfg.get("autoApplyTuition", True)),
                key=f"dep_auto_y_{wver}",
                help="입금자명이 학생 1명과 일치하고 원비(또는 복수 과목 합계) 금액이 정확히 맞을 때 자동 반영합니다.",
            )
            combo_on = st.toggle(
                "원비 + 교재비 합산 입금(차액이 교재비 기준 이내)도 원비 `Y` 자동 입력",
                value=bool(cfg.get("allowComboAutoY", False)),
                key=f"dep_combo_y_{wver}",
                help="OFF 권장: 원비+교재비 합산 입금을 대기함에 띄워 차액을 확인한 뒤 1클릭으로 Y 반영합니다.",
            )
            b_col1, b_col2 = st.columns([2.5, 1.5])
            book_max_in = b_col1.number_input(
                "교재비(책값) 자동 인식 상한 금액 (원 미만)",
                min_value=10000,
                max_value=300000,
                value=_safe_int(cfg.get("bookMaxAmount", 60000), 60000),
                step=10000,
                key=f"dep_book_max_{wver}",
                help="학원 계좌 입금이 이 금액 미만이면 원비가 아닌 교재비(📚)로 자동 분류합니다. (기본 60,000원)",
            )
            with b_col2:
                st.write("")
                st.write("")
                if st.button("💾 기준 저장", type="primary", key="dep_save_rules", use_container_width=True):
                    cfg["autoApplyTuition"] = auto_on
                    cfg["allowComboAutoY"] = combo_on
                    cfg["bookMaxAmount"] = int(book_max_in)
                    _save_config(cfg, "자동 반영 및 교재비 판정 기준을 저장했습니다.")
                    st.rerun()

        # 2) 계좌별 역할 설정
        with st.container(border=True):
            st.markdown("#### 🏦 은행 · 계좌별 분류 규칙 (우리은행 다계좌 · 신한은행)")
            st.caption(
                "• **카드 정산 코드(`KB`, `BC`, `현대`, `신한`, `롯데`, `NH`, `하나`, `삼성`)**는 계좌 역할과 무관하게 자동으로 카드 정산 로그로 분리됩니다.  \n"
                "• 따라서 카드 정산과 학부모 이체가 같이 들어오는 우리은행 계좌도 `academy`로 두면 학부모 이체는 놓치지 않고 정산 건만 깔끔하게 분리됩니다."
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
                        help="auto=자동판별, academy=학원비전용, cigar=시가샵전용, card_settlement=정산전용, ignore=무시",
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
            st.caption("금융사명(`새마·농협·토스·카카오` 등), 괄호 표기, 과목/교재명, 월 표시가 붙어 와도 자동으로 떼고 매칭합니다.")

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

        # 3-2) 시가샵 미등록 단골 목록 (손님 탭 미등록 시에도 신한은행 입금 시 자동 시가샵 분류)
        with st.container(border=True):
            st.markdown("#### 🚬 시가샵 단골 이름 목록 (`손님` 탭 외 추가 자동 분류)")
            st.caption(
                "연락처가 없어 `손님` 탭에 아직 등록되지 않은 단골 이름을 쉼표로 적어두면, "
                "신한은행 입금 시 자동으로 `🚬 시가샵` 후보로 분류됩니다."
            )
            cur_reg_str = ", ".join(cfg.get("cigarRegulars", []))
            new_reg_str = st.text_input("시가샵 단골 목록 (쉼표 구분)", value=cur_reg_str, key=f"dep_cigar_reg_{wver}")
            if st.button("💾 시가샵 단골 목록 저장", key="dep_save_cigar_reg"):
                cfg["cigarRegulars"] = list(dict.fromkeys(x.strip() for x in new_reg_str.split(",") if x.strip()))
                _save_config(cfg, f"시가샵 단골 목록 ({len(cfg['cigarRegulars'])}명)을 저장했습니다.")
                st.rerun()

        # 4) 자동 무시 키워드
        with st.container(border=True):
            st.markdown("#### 🚫 자동 무시할 입금자명 키워드 (내 계좌 이체 · 증권 · 포인트 · 보험 환급 등)")
            st.caption("여기에 본인 성함을 넣어두면 본인 명의 타행/증권 이체가 모두 자동 제외됩니다. (10원 이하 1원 인증은 별도 등록 없이 자동 차단)")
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
            st.caption("실제 은행 알림 패턴(금융사 접미어·교재비·카드 정산·시가샵)으로 Apps Script 분류 결과를 즉시 검증해 볼 수 있습니다.")

            if "dep_sim_bank_sel" not in st.session_state:
                st.session_state["dep_sim_bank_sel"] = "우리은행"
            if "dep_sim_text_in" not in st.session_state:
                st.session_state["dep_sim_text_in"] = "[입금] 홍길동   새마 500,000원 1002-***-0000계좌 잔액 2,350,000원"

            pr1, pr2, pr3, pr4 = st.columns(4)
            pr1.button(
                "💙 은행접미어 샘플",
                key="sim_p1",
                on_click=_cb_apply_sim_preset,
                args=("우리은행", "[입금] 홍길동   새마 500,000원 1002-***-0000계좌 잔액 2,350,000원"),
                use_container_width=True,
            )
            pr2.button(
                "📚 교재비 샘플",
                key="sim_p2",
                on_click=_cb_apply_sim_preset,
                args=("신한은행", "14,900원 길동 5-2 입출금(0000) 12.16 14:20 잔액 243,170원"),
                use_container_width=True,
            )
            pr3.button(
                "💳 카드 정산 샘플",
                key="sim_p3",
                on_click=_cb_apply_sim_preset,
                args=("우리은행", "[입금] 123456789BC 498,000원 1005-***-0000계좌 잔액 868,000원"),
                use_container_width=True,
            )
            pr4.button(
                "🚬 신한 시가샵 샘플",
                key="sim_p4",
                on_click=_cb_apply_sim_preset,
                args=("신한은행", "85,000원 홍길동 입출금(0000) 12.16 14:20 잔액 1,885,000원"),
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
            st.markdown("#### 📱 갤럭시 MacroDroid 연동 가이드")
            st.markdown(
                """
1. **발동 (Triggers):** `기기 이벤트` → `알림` → `알림 수신됨`
   * **앱 선택:** `신한 슈퍼SOL`, `우리WON뱅킹`
   * **텍스트 내용:** **`포함`** → `입금`
2. **동작 (Actions):** `웹 상호작용` → **`HTTP 요청`** (`GET`)
   * **URL:** Apps Script 배포 주소(`/exec`)
   * **쿼리 매개변수 5개:** `action`=`ingest_deposit`, `token`=`API_TOKEN`, `bank`=`알림 앱 이름`, `title`=`알림 제목`, `text`=`알림 텍스트`
3. 갤럭시 **설정 → 애플리케이션 → MacroDroid → 배터리 → 제한 없음**으로 설정하면 화면이 꺼져 있어도 안정적으로 동작합니다.
                """
            )
