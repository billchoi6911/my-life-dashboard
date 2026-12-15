import json
import time
from datetime import datetime, date, timedelta, timezone
import streamlit as st
import sheet_api

KST = timezone(timedelta(hours=9))
DAY_KO = ["월", "화", "수", "목", "금", "토", "일"]
PY_TO_JS_DOW = {0: "1", 1: "2", 2: "3", 3: "4", 4: "5", 5: "6", 6: "0"}
JS_DOW_LABELS = {"1": "월요일", "2": "화요일", "3": "수요일", "4": "목요일", "5": "금요일", "6": "토요일", "0": "일요일"}

PERSONAL_CATS = ["학업", "블로그/매장", "차량/생활", "재테크", "병원/일정", "반려동물", "기타"]
FIN_CATS = {
    "rebalance": "🔄 리밸런싱",
    "maturity": "💰 만기·수수료·세무",
    "volatility": "⚡ 야간 변동성 경보",
    "holiday": "🏖️ 휴장·조기폐장",
}


def _now_kst() -> datetime:
    return datetime.now(KST)


def _today_str() -> str:
    return _now_kst().strftime("%Y-%m-%d")


def _default_state() -> dict:
    return {
        "personal": [],
        "finance": [],
        "academy": {str(i): [] for i in range(7)},
        "students": {str(i): [] for i in range(7)},
        "studentChecks": {},
        "absences": {},  # key: "origDate|origTime|student" -> {origDate, origTime, student, makeupDate, makeupTime, note}
        "gemini": {"anchorDate": _today_str(), "anchorTime": "09:00"},
        "blocks": {},
        "updatedAt": 0,
    }


def _load_state(force: bool = False) -> dict:
    if "cal_state" in st.session_state and not force:
        return st.session_state["cal_state"]

    state = _default_state()
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("calendar")
            if isinstance(remote, dict):
                for k, v in state.items():
                    if k in remote and remote[k] is not None:
                        state[k] = remote[k]
                state["academy"] = {str(k): v for k, v in state.get("academy", {}).items()}
                state["students"] = {str(k): v for k, v in state.get("students", {}).items()}
                if not isinstance(state.get("absences"), dict):
                    state["absences"] = {}
        except Exception as e:
            st.warning(f"구글 시트에서 캘린더 데이터를 불러오지 못했습니다: {e}")

    st.session_state["cal_state"] = state
    return state


def _save_state(state: dict, msg: str = "구글 시트에 저장되었습니다."):
    state["updatedAt"] = int(time.time() * 1000)
    st.session_state["cal_state"] = state
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("calendar", state)
            st.toast(f"☁️ {msg}")
        except Exception as e:
            st.error(f"시트 저장 실패: {e}")
    else:
        st.toast("로컬 세션에 저장되었습니다. (Secrets 미설정)")


def _fmt_dday(days: int) -> str:
    if days == 0:
        return "D-Day"
    return f"D-{days}" if days > 0 else f"D+{abs(days)}"


def _calc_personal_dday(ev: dict, today_d: date) -> tuple[str, int, bool]:
    ev_type = ev.get("type", "single")
    if ev_type == "monthly":
        ym = today_d.strftime("%Y-%m")
        done_m = ym in (ev.get("completedMonths") or [])
        sday = int(ev.get("startDay", 1))
        eday = int(ev.get("endDay", sday))
        if not done_m and sday <= today_d.day <= eday:
            rem = eday - today_d.day
            return f"진행중 · 마감 {_fmt_dday(rem)}", rem, False
        y, m = today_d.year, today_d.month
        if done_m or today_d.day > eday:
            m += 1
            if m > 12:
                m = 1
                y += 1
        target = date(y, m, min(sday, 28))
        diff = (target - today_d).days
        label = f"이달 완료 · 다음 {_fmt_dday(diff)}" if done_m else _fmt_dday(diff)
        return label, diff, done_m

    if ev_type == "period":
        end_d = date.fromisoformat(ev.get("endDate", today_d.isoformat()))
        diff = (end_d - today_d).days
        return f"마감 {_fmt_dday(diff)}", diff, bool(ev.get("done"))

    target = date.fromisoformat(ev.get("date", today_d.isoformat()))
    diff = (target - today_d).days
    return _fmt_dday(diff), diff, bool(ev.get("done"))


def _calc_gemini_status(gemini_cfg: dict):
    now = _now_kst()
    try:
        ad = gemini_cfg.get("anchorDate", _today_str())
        at = gemini_cfg.get("anchorTime", "09:00")
        anchor = datetime.strptime(f"{ad} {at}", "%Y-%m-%d %H:%M").replace(tzinfo=KST)
    except Exception:
        anchor = now.replace(minute=0, second=0, microsecond=0)

    step_sec = 5 * 3600
    diff_sec = (now - anchor).total_seconds()
    k = int(diff_sec // step_sec)
    cur_start = anchor + timedelta(seconds=k * step_sec)
    cur_end = cur_start + timedelta(seconds=step_sec)
    rem_min = max(0, int((cur_end - now).total_seconds() // 60))
    pct = min(1.0, max(0.0, (now - cur_start).total_seconds() / step_sec))
    return cur_start, cur_end, rem_min, pct


def render():
    state = _load_state()
    now = _now_kst()
    today_d = now.date()

    if "cal_sel_date" not in st.session_state:
        st.session_state["cal_sel_date"] = today_d

    h1, h2 = st.columns([6, 1.5])
    with h1:
        st.subheader("📅 나의 D-Day & 학원·금융 캘린더")
    with h2:
        if st.button("🔄 시트 새로고침", key="cal_refresh", use_container_width=True):
            _load_state(force=True)
            st.rerun()

    tab_today, tab_dday, tab_fin, tab_cfg = st.tabs([
        "⏰ 오늘",
        f"⏳ D-Day ({len(state['personal'])})",
        f"📈 금융 ({len(state['finance'])})",
        "⚙️ 시간표·데이터 관리",
    ])

    # ==================== TAB 1: 오늘 ====================
    with tab_today:
        sel_d: date = st.session_state["cal_sel_date"]
        sel_str = sel_d.isoformat()
        js_dow = PY_TO_JS_DOW[sel_d.weekday()]

        n1, n2, n3, n4 = st.columns([1, 1, 1, 4])
        if n1.button("◀ 어제", key="cal_prev", use_container_width=True):
            st.session_state["cal_sel_date"] = sel_d - timedelta(days=1)
            st.rerun()
        if n2.button("오늘", key="cal_today_btn", use_container_width=True):
            st.session_state["cal_sel_date"] = today_d
            st.rerun()
        if n3.button("내일 ▶", key="cal_next", use_container_width=True):
            st.session_state["cal_sel_date"] = sel_d + timedelta(days=1)
            st.rerun()
        with n4:
            rel = " · 오늘" if sel_d == today_d else ""
            st.markdown(f"#### {sel_d.year}년 {sel_d.month}월 {sel_d.day}일 ({DAY_KO[sel_d.weekday()]}){rel}")

        col_l, col_r = st.columns(2)

        # 좌측: 제미나이 5시간 초기화 + 학원 시간
        with col_l:
            with st.container(border=True):
                st.markdown("**🤖 제미나이 한도 초기화 (5시간 주기)**")
                cur_s, cur_e, rem_m, pct = _calc_gemini_status(state.get("gemini", {}))
                acad_blocks = state.get("academy", {}).get(js_dow, [])
                acad_txt = ", ".join(f"{b['start']}~{b['end']}" for b in acad_blocks) if acad_blocks else "휴강"
                st.info(f"🏫 **{DAY_KO[sel_d.weekday()]}요일 학원:** {acad_txt}")

                rh, rm = divmod(rem_m, 60)
                st.metric(
                    label=f"다음 초기화 시각 ({cur_s.strftime('%H:%M')} ~ {cur_e.strftime('%H:%M')})",
                    value=cur_e.strftime("%H:%M"),
                    delta=f"{rh}시간 {rm}분 남음",
                )
                st.progress(pct)

                g1, g2 = st.columns(2)
                if g1.button("⚡ 지금 초기화됨", key="gem_reset_now", use_container_width=True):
                    state["gemini"] = {
                        "anchorDate": now.strftime("%Y-%m-%d"),
                        "anchorTime": now.strftime("%H:%M"),
                    }
                    _save_state(state, "제미나이 기준 시각을 현재로 맞췄습니다.")
                    st.rerun()
                with g2.popover("⚙️ 기준 시각 수정", use_container_width=True):
                    new_gd = st.date_input("기준 날짜", value=today_d, key="gem_d_in")
                    new_gt = st.text_input("기준 시각 (HH:MM)", value=state["gemini"].get("anchorTime", "09:00"), key="gem_t_in")
                    if st.button("적용", key="gem_apply"):
                        state["gemini"] = {"anchorDate": new_gd.isoformat(), "anchorTime": new_gt.strip()}
                        _save_state(state, "제미나이 기준 시각을 변경했습니다.")
                        st.rerun()

        # 우측: 이날의 주요 일정 (보강 예정 포함)
        with col_r:
            with st.container(border=True):
                st.markdown("**📌 이날의 주요 일정**")
                absences = state.setdefault("absences", {})
                makeups_today = [
                    (k, ab) for k, ab in absences.items()
                    if ab.get("makeupDate") == sel_str
                ]

                day_items = []
                for ev in state["personal"]:
                    t = ev.get("type", "single")
                    if t == "single" and ev.get("date") == sel_str:
                        day_items.append(("personal", ev))
                    elif t == "period" and ev.get("startDate", "") <= sel_str <= ev.get("endDate", ""):
                        day_items.append(("personal", ev))
                    elif t == "monthly" and int(ev.get("startDay", 1)) <= sel_d.day <= int(ev.get("endDay", 1)):
                        day_items.append(("personal", ev))
                for ev in state["finance"]:
                    if ev.get("date") == sel_str:
                        day_items.append(("finance", ev))

                if not day_items and not makeups_today:
                    st.caption("등록된 일정이 없습니다.")
                else:
                    for _, ab in sorted(makeups_today, key=lambda x: x[1].get("makeupTime", "")):
                        od = ab.get("origDate", "")[5:]
                        st.success(f"🔁 **[보강]** {ab.get('makeupTime', '')} **{ab.get('student', '')}** (원일정 {od} {ab.get('origTime', '')})")

                    for grp, ev in day_items:
                        if grp == "personal":
                            is_m = ev.get("type") == "monthly"
                            ym = sel_d.strftime("%Y-%m")
                            checked = (ym in (ev.get("completedMonths") or [])) if is_m else bool(ev.get("done"))
                            new_val = st.checkbox(
                                f"[{ev.get('category', '일정')}] {ev.get('title', '')}",
                                value=checked,
                                key=f"today_p_{sel_str}_{ev.get('id')}",
                            )
                            if new_val != checked:
                                if is_m:
                                    cm = list(ev.get("completedMonths") or [])
                                    if new_val and ym not in cm:
                                        cm.append(ym)
                                    elif not new_val and ym in cm:
                                        cm.remove(ym)
                                    ev["completedMonths"] = cm
                                else:
                                    ev["done"] = new_val
                                _save_state(state, "일정 완료 상태를 저장했습니다.")
                                st.rerun()
                        else:
                            cat_lbl = FIN_CATS.get(ev.get("category", ""), "📈 금융")
                            st.write(f"{cat_lbl} **{ev.get('title', '')}**")

        # 하단: 학원 모드 — 학생 등원 & 프린트 + 결석예정/보강 연동
        with st.container(border=True):
            slots = sorted(state.get("students", {}).get(js_dow, []), key=lambda x: x.get("time", ""))
            absences = state.setdefault("absences", {})
            checks = state.setdefault("studentChecks", {}).setdefault(sel_str, {})

            # 오늘 잡힌 보강 수업 목록
            makeups_for_day = sorted(
                [(k, ab) for k, ab in absences.items() if ab.get("makeupDate") == sel_str],
                key=lambda x: x[1].get("makeupTime", ""),
            )

            # 정규 수업에서 결석예정 제외하고 등원 대상 계산
            regular_active = 0
            regular_done = 0
            absent_count = 0
            for s in slots:
                t_str = s.get("time", "")
                for n in s.get("names", []):
                    ab_key = f"{sel_str}|{t_str}|{n}"
                    if ab_key in absences:
                        absent_count += 1
                    else:
                        regular_active += 1
                        if checks.get(f"{t_str}|{n}"):
                            regular_done += 1

            mk_total = len(makeups_for_day)
            mk_done = sum(1 for k, _ in makeups_for_day if checks.get(f"mk|{k}"))

            total_target = regular_active + mk_total
            total_done = regular_done + mk_done

            sh1, sh2 = st.columns([5, 1.5])
            status_extra = f" · 결석예정 {absent_count}명" if absent_count else ""
            mk_extra = f" · 보강 {mk_done}/{mk_total}명" if mk_total else ""
            sh1.markdown(
                f"**🏫 학원 모드 — 학생 등원 & 프린트 현황 ({DAY_KO[sel_d.weekday()]}요일 · {total_done}/{total_target}명 완료{mk_extra}{status_extra})**"
            )
            if (total_target > 0 or absent_count > 0) and sh2.button("체크 초기화", key=f"rst_stu_{sel_str}", use_container_width=True):
                state["studentChecks"][sel_str] = {}
                _save_state(state, "학생 체크를 초기화했습니다.")
                st.rerun()

            if not slots and not makeups_for_day:
                st.caption("등록된 학생 시간표가 없습니다. [⚙️ 시간표·데이터 관리] 탭에서 추가할 수 있습니다.")
            else:
                left_stu, right_mk = st.columns([1.45, 1])

                with left_stu:
                    changed_stu = False
                    # 1) 보강 수업 먼저 표시 (있는 경우)
                    if makeups_for_day:
                        st.markdown("**🔁 오늘 보강 예정 학생**")
                        for ab_key, ab in makeups_for_day:
                            mk_t = ab.get("makeupTime", "")
                            stu_n = ab.get("student", "")
                            orig_d = ab.get("origDate", "")[5:]
                            chk_key = f"mk|{ab_key}"
                            cur_v = bool(checks.get(chk_key, False))
                            c_a, c_b = st.columns([4, 1.2])
                            nv = c_a.checkbox(
                                f"[{mk_t}] {stu_n} (원일정 {orig_d} 보강)",
                                value=cur_v,
                                key=f"chk_mk_{sel_str}_{ab_key}",
                            )
                            if nv != cur_v:
                                checks[chk_key] = nv
                                changed_stu = True
                            if c_b.button("보강취소", key=f"del_mk_{sel_str}_{ab_key}", use_container_width=True):
                                del absences[ab_key]
                                checks.pop(chk_key, None)
                                _save_state(state, f"{stu_n} 보강 일정을 취소했습니다.")
                                st.rerun()
                        st.divider()

                    # 2) 정규 시간대별 학생 목록 (등원/프린트 + 결석예정 체크)
                    for s in slots:
                        t_str = s.get("time", "")
                        names = s.get("names", [])
                        st.markdown(f"**🕒 {t_str}**")
                        for idx, name in enumerate(names):
                            ab_key = f"{sel_str}|{t_str}|{name}"
                            is_absent = ab_key in absences
                            r1, r2 = st.columns([3.2, 1.8])

                            if is_absent:
                                ab_info = absences[ab_key]
                                mk_d_short = ab_info.get("makeupDate", "")[5:]
                                mk_t_str = ab_info.get("makeupTime", "")
                                r1.markdown(f"🚫 ~~{name}~~ &nbsp; `결석예정 → {mk_d_short} {mk_t_str} 보강`")
                                if r2.button("결석해제", key=f"unab_{ab_key}_{idx}", use_container_width=True):
                                    del absences[ab_key]
                                    if st.session_state.get("pending_ab_key") == ab_key:
                                        st.session_state.pop("pending_ab_key", None)
                                    _save_state(state, f"{name} 결석예정을 해제했습니다.")
                                    st.rerun()
                            else:
                                k = f"{t_str}|{name}"
                                cur_v = bool(checks.get(k, False))
                                nv = r1.checkbox(f"{name} (등원·프린트)", value=cur_v, key=f"stu_{sel_str}_{t_str}_{name}_{idx}")
                                if nv != cur_v:
                                    checks[k] = nv
                                    changed_stu = True

                                pending_selected = (st.session_state.get("pending_ab_key") == ab_key)
                                ab_chk = r2.checkbox("결석예정", value=pending_selected, key=f"ab_chk_{ab_key}_{idx}")
                                if ab_chk and not pending_selected:
                                    st.session_state["pending_ab_key"] = ab_key
                                    st.session_state["pending_ab_meta"] = {
                                        "origDate": sel_str,
                                        "origTime": t_str,
                                        "student": name,
                                    }
                                    st.rerun()
                                elif not ab_chk and pending_selected:
                                    st.session_state.pop("pending_ab_key", None)
                                    st.session_state.pop("pending_ab_meta", None)
                                    st.rerun()

                    if changed_stu:
                        _save_state(state, "출석/프린트 체크가 저장되었습니다.")
                        st.rerun()

                # 우측: 결석예정 체크 시 보강 날짜/시간 입력 패널 + 다가오는 보강 목록
                with right_mk:
                    pending_key = st.session_state.get("pending_ab_key")
                    pending_meta = st.session_state.get("pending_ab_meta") or {}
                    if pending_key and pending_meta.get("origDate") == sel_str:
                        with st.container(border=True):
                            st.markdown(f"#### 📝 보강 일정 입력 — **{pending_meta['student']}**")
                            st.caption(f"결석 수업: {pending_meta['origDate']} ({pending_meta['origTime']})")
                            with st.form("makeup_schedule_form"):
                                mk_date = st.date_input(
                                    "보강 날짜 선택",
                                    value=sel_d + timedelta(days=1),
                                    key="mk_date_input",
                                )
                                mk_time = st.text_input(
                                    "보강 시간 (HH:MM)",
                                    value=pending_meta["origTime"],
                                    key="mk_time_input",
                                )
                                mk_note = st.text_input("메모 (선택)", placeholder="예: 시험 대비 보강", key="mk_note_input")
                                fc1, fc2 = st.columns(2)
                                save_mk = fc1.form_submit_button("✅ 보강 반영", type="primary", use_container_width=True)
                                cancel_mk = fc2.form_submit_button("취소", use_container_width=True)
                                if save_mk:
                                    absences[pending_key] = {
                                        "origDate": pending_meta["origDate"],
                                        "origTime": pending_meta["origTime"],
                                        "student": pending_meta["student"],
                                        "makeupDate": mk_date.isoformat(),
                                        "makeupTime": mk_time.strip() or pending_meta["origTime"],
                                        "note": mk_note.strip(),
                                    }
                                    # 원일정 등원 체크가 되어 있었다면 해제
                                    checks.pop(f"{pending_meta['origTime']}|{pending_meta['student']}", None)
                                    st.session_state.pop("pending_ab_key", None)
                                    st.session_state.pop("pending_ab_meta", None)
                                    _save_state(
                                        state,
                                        f"{pending_meta['student']} 결석예정 및 {mk_date.isoformat()} 보강이 반영되었습니다.",
                                    )
                                    st.rerun()
                                if cancel_mk:
                                    st.session_state.pop("pending_ab_key", None)
                                    st.session_state.pop("pending_ab_meta", None)
                                    st.rerun()
                    else:
                        with st.container(border=True):
                            st.markdown("**📌 예정된 보강 일정 전체**")
                            upcoming_abs = sorted(
                                [(k, ab) for k, ab in absences.items() if ab.get("makeupDate", "") >= today_d.isoformat()],
                                key=lambda x: (x[1].get("makeupDate", ""), x[1].get("makeupTime", "")),
                            )
                            if not upcoming_abs:
                                st.caption("왼쪽 학생 옆의 [결석예정]을 체크하면 이곳에서 보강 날짜와 시간을 바로 지정할 수 있습니다.")
                            else:
                                for ab_key, ab in upcoming_abs:
                                    c_i1, c_i2 = st.columns([4, 1.2])
                                    c_i1.write(
                                        f"🔁 **{ab.get('makeupDate')} {ab.get('makeupTime')}** · **{ab.get('student')}** (원일정 {ab.get('origDate', '')[5:]})"
                                    )
                                    if c_i2.button("이동", key=f"jump_mk_{ab_key}", use_container_width=True):
                                        st.session_state["cal_sel_date"] = date.fromisoformat(ab["makeupDate"])
                                        st.rerun()

    # ==================== TAB 2: D-Day ====================
    with tab_dday:
        with st.expander("➕ 새 내 일정 (D-Day) 추가", expanded=False):
            with st.form("add_personal_form", clear_on_submit=True):
                p_title = st.text_input("일정 제목")
                c1, c2 = st.columns(2)
                p_cat = c1.selectbox("카테고리", PERSONAL_CATS)
                p_type = c2.selectbox("유형", ["single", "period", "monthly"], format_func=lambda x: {"single": "하루 일정", "period": "기간 일정", "monthly": "매월 반복"}[x])
                d1, d2 = st.columns(2)
                p_date = d1.date_input("날짜 / 시작일", value=today_d)
                p_end = d2.date_input("마감일 (기간 일정용)", value=today_d + timedelta(days=3))
                m1, m2 = st.columns(2)
                p_sday = m1.number_input("매월 시작일 (반복용)", 1, 31, 14)
                p_eday = m2.number_input("매월 종료일 (반복용)", 1, 31, 18)
                p_memo = st.text_input("메모 (선택)")
                if st.form_submit_button("저장", type="primary"):
                    if p_title.strip():
                        obj = {
                            "id": f"p-{int(time.time()*1000)}",
                            "type": p_type,
                            "title": p_title.strip(),
                            "category": p_cat,
                            "memo": p_memo.strip(),
                            "done": False,
                        }
                        if p_type == "single":
                            obj["date"] = p_date.isoformat()
                        elif p_type == "period":
                            obj["startDate"] = p_date.isoformat()
                            obj["endDate"] = p_end.isoformat()
                        else:
                            obj["startDay"] = int(p_sday)
                            obj["endDay"] = int(p_eday)
                            obj["completedMonths"] = []
                        state["personal"].append(obj)
                        _save_state(state, "새 D-Day 일정을 추가했습니다.")
                        st.rerun()

        if not state["personal"]:
            st.info("등록된 D-Day 일정이 없습니다.")
        else:
            computed = []
            for ev in state["personal"]:
                lbl, sort_v, is_done = _calc_personal_dday(ev, today_d)
                computed.append((sort_v, ev, lbl, is_done))
            computed.sort(key=lambda x: x[0])

            for _, ev, lbl, is_done in computed:
                with st.container(border=True):
                    c1, c2, c3 = st.columns([5.5, 1.5, 1])
                    strike = "~~" if is_done else ""
                    c1.markdown(f"**[{ev.get('category', '')}]** {strike}{ev.get('title', '')}{strike} &nbsp; `{lbl}`")
                    if ev.get("memo"):
                        c1.caption(ev["memo"])
                    if c2.button("완료 해제" if is_done else "완료 체크", key=f"done_p_{ev['id']}", use_container_width=True):
                        if ev.get("type") == "monthly":
                            ym = today_d.strftime("%Y-%m")
                            cm = list(ev.get("completedMonths") or [])
                            if ym in cm:
                                cm.remove(ym)
                            else:
                                cm.append(ym)
                            ev["completedMonths"] = cm
                        else:
                            ev["done"] = not is_done
                        _save_state(state, "완료 상태를 변경했습니다.")
                        st.rerun()
                    if c3.button("삭제", key=f"del_p_{ev['id']}", use_container_width=True):
                        state["personal"] = [x for x in state["personal"] if x["id"] != ev["id"]]
                        _save_state(state, "일정을 삭제했습니다.")
                        st.rerun()

    # ==================== TAB 3: 금융 ====================
    with tab_fin:
        with st.expander("➕ 새 금융 일정 추가", expanded=False):
            with st.form("add_fin_form", clear_on_submit=True):
                f_title = st.text_input("금융 일정 제목")
                c1, c2 = st.columns(2)
                f_cat = c1.selectbox("카테고리", list(FIN_CATS.keys()), format_func=lambda k: FIN_CATS[k])
                f_date = c2.date_input("날짜", value=today_d)
                f_memo = st.text_input("메모 (선택)")
                if st.form_submit_button("저장", type="primary"):
                    if f_title.strip():
                        state["finance"].append({
                            "id": f"f-{int(time.time()*1000)}",
                            "category": f_cat,
                            "date": f_date.isoformat(),
                            "title": f_title.strip(),
                            "memo": f_memo.strip(),
                        })
                        _save_state(state, "새 금융 일정을 추가했습니다.")
                        st.rerun()

        show_past = st.checkbox("지난 금융 일정 포함", value=False, key="fin_show_past")
        fin_rows = []
        for ev in state["finance"]:
            try:
                diff = (date.fromisoformat(ev.get("date", today_d.isoformat())) - today_d).days
            except Exception:
                diff = 0
            if show_past or diff >= 0:
                fin_rows.append((diff, ev))
        fin_rows.sort(key=lambda x: x[0])

        if not fin_rows:
            st.info("표시할 금융 일정이 없습니다.")
        else:
            for diff, ev in fin_rows:
                with st.container(border=True):
                    c1, c2 = st.columns([6.5, 1])
                    cat_lbl = FIN_CATS.get(ev.get("category", ""), "📈 금융")
                    c1.markdown(f"{cat_lbl} **{ev.get('title', '')}** &nbsp; `{ev.get('date', '')}` (`{_fmt_dday(diff)}`)")
                    if ev.get("memo"):
                        c1.caption(ev["memo"])
                    if c2.button("삭제", key=f"del_f_{ev['id']}", use_container_width=True):
                        state["finance"] = [x for x in state["finance"] if x["id"] != ev["id"]]
                        _save_state(state, "금융 일정을 삭제했습니다.")
                        st.rerun()

    # ==================== TAB 4: 설정 (시간표 · 백업/복원) ====================
    with tab_cfg:
        st.markdown("#### 🏫 요일별 학원 수업 시간 수정")
        st.caption("예: `16:00-21:30` (여러 타임은 쉼표로 구분: `16:00-18:30, 20:00-22:30`)")
        with st.form("acad_sched_form"):
            inputs = {}
            for js_k in ["1", "2", "3", "4", "5", "6", "0"]:
                cur_str = ", ".join(f"{b['start']}-{b['end']}" for b in state.get("academy", {}).get(js_k, []))
                inputs[js_k] = st.text_input(JS_DOW_LABELS[js_k], value=cur_str, key=f"acad_in_{js_k}")
            if st.form_submit_button("학원 시간표 저장", type="primary"):
                new_acad = {}
                for js_k, raw in inputs.items():
                    arr = []
                    for part in raw.split(","):
                        part = part.strip()
                        if "-" in part:
                            s, e = [x.strip() for x in part.split("-", 1)]
                            if s and e:
                                arr.append({"start": s, "end": e})
                    new_acad[js_k] = arr
                state["academy"] = new_acad
                _save_state(state, "요일별 학원 시간표를 저장했습니다.")
                st.rerun()

        st.divider()
        st.markdown("#### 👥 요일별 학생 시간표 추가 / 삭제")
        sel_dow = st.selectbox("요일 선택", ["1", "2", "3", "4", "5", "6", "0"], format_func=lambda k: JS_DOW_LABELS[k])
        cur_slots = sorted(state.get("students", {}).get(sel_dow, []), key=lambda x: x.get("time", ""))
        for s in cur_slots:
            sc1, sc2 = st.columns([6, 1])
            sc1.write(f"**{s['time']}** — {', '.join(s.get('names', []))}")
            if sc2.button("삭제", key=f"del_slot_{sel_dow}_{s['time']}"):
                state["students"][sel_dow] = [x for x in cur_slots if x["time"] != s["time"]]
                _save_state(state, "학생 시간대를 삭제했습니다.")
                st.rerun()

        with st.form("add_stu_slot", clear_on_submit=True):
            c1, c2 = st.columns([1.5, 4])
            s_time = c1.text_input("시간 (HH:MM)", value="16:00")
            s_names = c2.text_input("학생 이름 (쉼표로 구분)")
            if st.form_submit_button("학생 시간대 추가"):
                names = [x.strip() for x in s_names.split(",") if x.strip()]
                if s_time.strip() and names:
                    lst = list(state.get("students", {}).get(sel_dow, []))
                    found = next((x for x in lst if x["time"] == s_time.strip()), None)
                    if found:
                        found["names"] = list(dict.fromkeys(found["names"] + names))
                    else:
                        lst.append({"time": s_time.strip(), "names": names})
                    state["students"][sel_dow] = lst
                    _save_state(state, "학생 시간표를 저장했습니다.")
                    st.rerun()

        st.divider()
        st.markdown("#### 💾 JSON 백업 / 복원")
        st.download_button(
            "📥 현재 캘린더 데이터 JSON 다운로드",
            data=json.dumps(state, ensure_ascii=False, indent=2),
            file_name=f"calendar_backup_{_today_str()}.json",
            mime="application/json",
        )
        up_cal = st.file_uploader("📤 기존 캘린더 JSON 파일 불러오기", type=["json"], key="cal_json_up")
        if up_cal is not None:
            if st.button("시트에 덮어쓰기 복원", key="cal_restore_btn"):
                loaded = json.load(up_cal)
                if isinstance(loaded, dict):
                    state.update(loaded)
                    _save_state(state, "JSON 백업 데이터를 복원하여 시트에 저장했습니다.")
                    st.rerun()
