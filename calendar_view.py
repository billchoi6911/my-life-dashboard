import calendar
import html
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
FIN_EMOJI = {
    "rebalance": "🔄",
    "maturity": "💰",
    "volatility": "⚡",
    "holiday": "🏖️",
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


def _normalize_state(raw: dict | None) -> dict:
    state = _default_state()
    if isinstance(raw, dict):
        for k in state:
            if k in raw and raw[k] is not None:
                state[k] = raw[k]
    if not isinstance(state.get("personal"), list):
        state["personal"] = []
    if not isinstance(state.get("finance"), list):
        state["finance"] = []
    acad = state.get("academy")
    state["academy"] = {str(k): v for k, v in acad.items()} if isinstance(acad, dict) else {str(i): [] for i in range(7)}
    for i in range(7):
        state["academy"].setdefault(str(i), [])
    stus = state.get("students")
    state["students"] = {str(k): v for k, v in stus.items()} if isinstance(stus, dict) else {str(i): [] for i in range(7)}
    for i in range(7):
        state["students"].setdefault(str(i), [])
    if not isinstance(state.get("studentChecks"), dict):
        state["studentChecks"] = {}
    if not isinstance(state.get("absences"), dict):
        state["absences"] = {}
    if not isinstance(state.get("gemini"), dict):
        state["gemini"] = {"anchorDate": _today_str(), "anchorTime": "09:00"}
    if not isinstance(state.get("blocks"), dict):
        state["blocks"] = {}
    return state


def _bump_widget_ver():
    st.session_state["cal_widget_ver"] = int(st.session_state.get("cal_widget_ver", 0)) + 1


def _load_state(force: bool = False) -> dict:
    if "cal_state" in st.session_state and not force:
        return st.session_state["cal_state"]

    remote = None
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("calendar")
        except Exception as e:
            st.warning(f"구글 시트에서 캘린더 데이터를 불러오지 못했습니다: {e}")

    state = _normalize_state(remote)
    st.session_state["cal_state"] = state
    if force:
        _bump_widget_ver()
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
        sday = max(1, min(31, int(ev.get("startDay", 1) or 1)))
        eday = max(sday, min(31, int(ev.get("endDay", sday) or sday)))
        cur_last_day = calendar.monthrange(today_d.year, today_d.month)[1]
        cur_s = min(sday, cur_last_day)
        cur_e = min(eday, cur_last_day)
        if not done_m and cur_s <= today_d.day <= cur_e:
            rem = cur_e - today_d.day
            return f"진행중 · 마감 {_fmt_dday(rem)}", rem, False
        y, m = today_d.year, today_d.month
        if done_m or today_d.day > cur_e:
            m += 1
            if m > 12:
                m = 1
                y += 1
        next_last_day = calendar.monthrange(y, m)[1]
        target = date(y, m, min(sday, next_last_day))
        diff = (target - today_d).days
        label = f"이달 완료 · 다음 {_fmt_dday(diff)}" if done_m else _fmt_dday(diff)
        return label, diff, done_m

    if ev_type == "period":
        try:
            end_d = date.fromisoformat(ev.get("endDate", today_d.isoformat()))
        except Exception:
            end_d = today_d
        diff = (end_d - today_d).days
        return f"마감 {_fmt_dday(diff)}", diff, bool(ev.get("done"))

    try:
        target = date.fromisoformat(ev.get("date", today_d.isoformat()))
    except Exception:
        target = today_d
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


def _get_events_on_date(
    state: dict,
    d: date,
    inc_p: bool = True,
    inc_f: bool = True,
    inc_mk: bool = True,
    hide_vol: bool = False,
    last3_only: bool = True,
) -> list[dict]:
    """특정 날짜 d에 표시될 일정(개인·금융·보강·결석)을 달력 셀/상세보기용으로 수집"""
    ds = d.isoformat()
    ym = d.strftime("%Y-%m")
    out = []

    if inc_mk:
        absences = state.get("absences") or {}
        for ab in sorted(absences.values(), key=lambda x: x.get("makeupTime", "")):
            if ab.get("makeupDate") == ds:
                out.append({
                    "kind": "makeup",
                    "label": f"🔁 보강 {ab.get('student', '')} ({ab.get('makeupTime', '')})",
                    "detail": f"원일정 {ab.get('origDate', '')[5:]} {ab.get('origTime', '')}" + (f" · {ab['note']}" if ab.get("note") else ""),
                    "done": False,
                })
        for ab in sorted(absences.values(), key=lambda x: x.get("origTime", "")):
            if ab.get("origDate") == ds:
                out.append({
                    "kind": "absence",
                    "label": f"🚫 결석 {ab.get('student', '')}",
                    "detail": f"→ {ab.get('makeupDate', '')[5:]} {ab.get('makeupTime', '')} 보강 예정",
                    "done": False,
                })

    if inc_p:
        for ev in state.get("personal", []):
            t = ev.get("type", "single")
            title = ev.get("title", "")
            if t == "single" and ev.get("date") == ds:
                out.append({
                    "kind": "personal",
                    "label": title,
                    "detail": f"[{ev.get('category', '일정')}] {ev.get('memo', '')}".strip(),
                    "done": bool(ev.get("done")),
                    "ev": ev,
                })
            elif t == "period":
                s_str = ev.get("startDate", "")
                e_str = ev.get("endDate", "")
                if s_str and e_str:
                    try:
                        sd = date.fromisoformat(s_str)
                        ed = date.fromisoformat(e_str)
                        span = (ed - sd).days + 1
                        if last3_only and span > 5:
                            de = (ed - d).days
                            if 0 <= de <= 2:
                                prefix = "[마감] " if de == 0 else f"[마감 D-{de}] "
                                out.append({
                                    "kind": "personal",
                                    "label": prefix + title,
                                    "detail": f"[{ev.get('category', '일정')}] {s_str} ~ {e_str}",
                                    "done": bool(ev.get("done")),
                                    "ev": ev,
                                })
                        elif s_str <= ds <= e_str:
                            out.append({
                                "kind": "personal",
                                "label": title,
                                "detail": f"[{ev.get('category', '일정')}] {s_str} ~ {e_str}",
                                "done": bool(ev.get("done")),
                                "ev": ev,
                            })
                    except Exception:
                        pass
            elif t == "monthly":
                sday = int(ev.get("startDay", 1) or 1)
                eday = int(ev.get("endDay", sday) or sday)
                cur_last = calendar.monthrange(d.year, d.month)[1]
                if min(sday, cur_last) <= d.day <= min(eday, cur_last):
                    done_m = ym in (ev.get("completedMonths") or [])
                    out.append({
                        "kind": "personal",
                        "label": title,
                        "detail": f"[{ev.get('category', '매월')}] 매월 {sday}~{eday}일",
                        "done": done_m,
                        "ev": ev,
                    })

    if inc_f:
        for ev in state.get("finance", []):
            cat = ev.get("category", "maturity")
            if hide_vol and cat == "volatility":
                continue
            if ev.get("date") == ds:
                emoji = FIN_EMOJI.get(cat, "📈")
                out.append({
                    "kind": f"fin_{cat}",
                    "label": f"{emoji} {ev.get('title', '')}",
                    "detail": f"{FIN_CATS.get(cat, '금융')} · {ev.get('memo', '')}".strip(" ·"),
                    "done": False,
                    "ev": ev,
                })

    return out


def _render_month_grid_html(
    state: dict,
    year: int,
    month: int,
    today_d: date,
    inspect_d: date,
    inc_p: bool,
    inc_f: bool,
    inc_mk: bool,
    hide_vol: bool,
    last3_only: bool,
) -> tuple[str, list[date]]:
    """일~토 7열 월간 달력 HTML 생성 및 해당 월 일정이 있는 날짜 목록 반환"""
    first_day = date(year, month, 1)
    first_sun_offset = (first_day.weekday() + 1) % 7
    grid_start = first_day - timedelta(days=first_sun_offset)

    days_in_month = calendar.monthrange(year, month)[1]
    total_cells = 35 if (first_sun_offset + days_in_month) <= 35 else 42

    css = """
    <style>
    .mcal-wrap { width: 100%; border: 1px solid #e2e8f0; border-radius: 14px; overflow: hidden; background: #ffffff; box-shadow: 0 2px 10px rgba(15,23,42,0.04); }
    .mcal-head { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); background: #f8fafc; border-bottom: 1px solid #e2e8f0; }
    .mcal-dow { text-align: center; font-size: 12px; font-weight: 700; padding: 9px 4px; color: #475569; }
    .mcal-dow.sun { color: #dc2626; }
    .mcal-dow.sat { color: #0284c7; }
    .mcal-grid { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); }
    .mcal-cell { min-height: 102px; padding: 6px; border-right: 1px solid #f1f5f9; border-bottom: 1px solid #f1f5f9; background: #ffffff; display: flex; flex-direction: column; gap: 3px; }
    .mcal-cell:nth-child(7n) { border-right: none; }
    .mcal-cell.other { background: #f8fafc; opacity: 0.52; }
    .mcal-cell.today { background: #eff6ff; }
    .mcal-cell.selected { box-shadow: inset 0 0 0 2px #4f46e5; }
    .mcal-top { display: flex; align-items: center; justify-content: space-between; margin-bottom: 2px; }
    .mcal-num { font-size: 12px; font-weight: 700; color: #1e293b; width: 22px; height: 22px; display: inline-flex; align-items: center; justify-content: center; border-radius: 999px; }
    .mcal-num.sun { color: #dc2626; }
    .mcal-num.sat { color: #0284c7; }
    .mcal-num.today-badge { background: #4f46e5; color: #ffffff !important; }
    .mcal-acad { font-size: 10px; color: #94a3b8; font-weight: 600; }
    .mcal-tag { font-size: 11px; font-weight: 600; line-height: 1.3; padding: 2px 5px; border-radius: 5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .mcal-tag.done { text-decoration: line-through; opacity: 0.55; }
    .tag-personal { background: #eef2ff; color: #3730a3; border-left: 3px solid #6366f1; }
    .tag-fin_rebalance { background: #ecfdf5; color: #065f46; border-left: 3px solid #10b981; }
    .tag-fin_maturity { background: #fffbeb; color: #92400e; border-left: 3px solid #f59e0b; }
    .tag-fin_volatility { background: #fff1f2; color: #9f1239; border-left: 3px solid #f43f5e; }
    .tag-fin_holiday { background: #f1f5f9; color: #334155; border-left: 3px solid #64748b; }
    .tag-makeup { background: #e0f2fe; color: #0369a1; border-left: 3px solid #0284c7; }
    .tag-absence { background: #fef2f2; color: #b91c1c; border-left: 3px solid #ef4444; }
    .mcal-more { font-size: 10px; font-weight: 700; color: #64748b; padding-left: 2px; }
    </style>
    """

    headers = ["일", "월", "화", "수", "목", "금", "토"]
    head_html = "".join(
        f'<div class="mcal-dow {"sun" if i == 0 else ("sat" if i == 6 else "")}">{h}</div>'
        for i, h in enumerate(headers)
    )

    cells_html = []
    event_dates_in_month = []

    for i in range(total_cells):
        d = grid_start + timedelta(days=i)
        is_other = (d.month != month)
        is_today = (d == today_d)
        is_sel = (d == inspect_d)
        col_idx = i % 7

        cell_cls = ["mcal-cell"]
        if is_other:
            cell_cls.append("other")
        if is_today:
            cell_cls.append("today")
        if is_sel:
            cell_cls.append("selected")

        num_cls = ["mcal-num"]
        if is_today:
            num_cls.append("today-badge")
        elif col_idx == 0:
            num_cls.append("sun")
        elif col_idx == 6:
            num_cls.append("sat")

        evs = _get_events_on_date(state, d, inc_p, inc_f, inc_mk, hide_vol, last3_only)
        if not is_other and evs:
            event_dates_in_month.append(d)

        js_dow = PY_TO_JS_DOW[d.weekday()]
        acad_b = state.get("academy", {}).get(js_dow, [])
        acad_hint = f"{acad_b[0]['start']}~" if acad_b else ""

        tags_html = []
        for item in evs[:3]:
            kind = item["kind"]
            done_cls = " done" if item.get("done") else ""
            safe_lbl = html.escape(item["label"])
            tags_html.append(f'<div class="mcal-tag tag-{kind}{done_cls}" title="{safe_lbl}">{safe_lbl}</div>')
        if len(evs) > 3:
            tags_html.append(f'<div class="mcal-more">+{len(evs) - 3}개 더보기</div>')

        cells_html.append(
            f'<div class="{" ".join(cell_cls)}">'
            f'  <div class="mcal-top">'
            f'    <span class="{" ".join(num_cls)}">{d.day}</span>'
            f'    <span class="mcal-acad">{html.escape(acad_hint)}</span>'
            f'  </div>'
            f'  {"".join(tags_html)}'
            f'</div>'
        )

    full_html = (
        css
        + '<div class="mcal-wrap">'
        + f'<div class="mcal-head">{head_html}</div>'
        + f'<div class="mcal-grid">{"".join(cells_html)}</div>'
        + '</div>'
    )
    return full_html, event_dates_in_month


# -------------------- 날짜 이동 콜백 (위젯 상태 충돌 방지) --------------------
def _cb_shift_today(delta_days: int):
    cur = st.session_state.get("cal_sel_date", _now_kst().date())
    st.session_state["cal_sel_date"] = cur + timedelta(days=delta_days)


def _cb_set_today(target_d: date, toast_msg: str | None = None):
    st.session_state["cal_sel_date"] = target_d
    if toast_msg:
        st.session_state["cal_pending_toast"] = toast_msg


def _cb_shift_month(delta_months: int):
    vy, vm = st.session_state.get("cal_view_ym", (_now_kst().year, _now_kst().month))
    m_idx = (vy * 12 + (vm - 1)) + delta_months
    ny, nm = divmod(m_idx, 12)
    nm += 1
    st.session_state["cal_view_ym"] = (ny, nm)
    st.session_state["cal_inspect_date"] = date(ny, nm, 1)


def _cb_set_month_today(today_d: date):
    st.session_state["cal_view_ym"] = (today_d.year, today_d.month)
    st.session_state["cal_inspect_date"] = today_d


def _cb_on_inspect_date_change():
    d = st.session_state.get("cal_inspect_date")
    if isinstance(d, date):
        st.session_state["cal_view_ym"] = (d.year, d.month)


def _cb_on_quick_day_change(sb_key: str):
    picked = st.session_state.get(sb_key)
    if picked and picked != "선택...":
        try:
            d = date.fromisoformat(picked)
            st.session_state["cal_inspect_date"] = d
            st.session_state["cal_view_ym"] = (d.year, d.month)
        except Exception:
            pass


def render():
    state = _load_state()
    now = _now_kst()
    today_d = now.date()

    if "cal_sel_date" not in st.session_state:
        st.session_state["cal_sel_date"] = today_d
    if "cal_view_ym" not in st.session_state:
        st.session_state["cal_view_ym"] = (today_d.year, today_d.month)
    if "cal_inspect_date" not in st.session_state:
        st.session_state["cal_inspect_date"] = today_d
    if "cal_widget_ver" not in st.session_state:
        st.session_state["cal_widget_ver"] = 0

    pending_toast = st.session_state.pop("cal_pending_toast", None)
    if pending_toast:
        st.toast(pending_toast)

    wver = st.session_state["cal_widget_ver"]

    h1, h2 = st.columns([6, 1.5])
    with h1:
        st.subheader("📅 나의 D-Day & 학원·금융 캘린더")
    with h2:
        if st.button("🔄 시트 새로고침", key="cal_refresh", use_container_width=True):
            _load_state(force=True)
            st.rerun()

    tab_today, tab_month, tab_dday, tab_fin, tab_cfg = st.tabs([
        "⏰ 오늘",
        "📆 월간 달력",
        f"⏳ D-Day ({len(state['personal'])})",
        f"📈 금융 ({len(state['finance'])})",
        "⚙️ 시간표·데이터 관리",
    ])

    # ==================== TAB 1: 오늘 ====================
    with tab_today:
        n1, n2, n3, n4, n5 = st.columns([1, 1, 1, 1.6, 3.4])
        n1.button("◀ 어제", key="cal_prev", on_click=_cb_shift_today, args=(-1,), use_container_width=True)
        n2.button("오늘", key="cal_today_btn", on_click=_cb_set_today, args=(today_d,), use_container_width=True)
        n3.button("내일 ▶", key="cal_next", on_click=_cb_shift_today, args=(1,), use_container_width=True)
        n4.date_input("날짜 이동", label_visibility="collapsed", key="cal_sel_date")

        sel_d: date = st.session_state["cal_sel_date"]
        sel_str = sel_d.isoformat()
        js_dow = PY_TO_JS_DOW[sel_d.weekday()]

        with n5:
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
                    _bump_widget_ver()
                    _save_state(state, "제미나이 기준 시각을 현재로 맞췄습니다.")
                    st.rerun()
                with g2.popover("⚙️ 기준 시각 수정", use_container_width=True):
                    try:
                        saved_gd = date.fromisoformat(state["gemini"].get("anchorDate", _today_str()))
                    except Exception:
                        saved_gd = today_d
                    new_gd = st.date_input("기준 날짜", value=saved_gd, key=f"gem_d_in_{wver}")
                    new_gt = st.text_input("기준 시각 (HH:MM)", value=state["gemini"].get("anchorTime", "09:00"), key=f"gem_t_in_{wver}")
                    if st.button("적용", key="gem_apply"):
                        state["gemini"] = {"anchorDate": new_gd.isoformat(), "anchorTime": new_gt.strip()}
                        _bump_widget_ver()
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
                cur_last = calendar.monthrange(sel_d.year, sel_d.month)[1]
                for ev in state["personal"]:
                    t = ev.get("type", "single")
                    if t == "single" and ev.get("date") == sel_str:
                        day_items.append(("personal", ev))
                    elif t == "period" and ev.get("startDate", "") <= sel_str <= ev.get("endDate", ""):
                        day_items.append(("personal", ev))
                    elif t == "monthly":
                        sd_m = min(int(ev.get("startDay", 1) or 1), cur_last)
                        ed_m = min(int(ev.get("endDay", sd_m) or sd_m), cur_last)
                        if sd_m <= sel_d.day <= ed_m:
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
                                key=f"today_p_{sel_str}_{ev.get('id')}_{wver}",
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

            makeups_for_day = sorted(
                [(k, ab) for k, ab in absences.items() if ab.get("makeupDate") == sel_str],
                key=lambda x: x[1].get("makeupTime", ""),
            )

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
                _bump_widget_ver()
                _save_state(state, "학생 체크를 초기화했습니다.")
                st.rerun()

            if not slots and not makeups_for_day:
                st.caption("등록된 학생 시간표가 없습니다. [⚙️ 시간표·데이터 관리] 탭에서 추가할 수 있습니다.")
            else:
                left_stu, right_mk = st.columns([1.45, 1])

                with left_stu:
                    changed_stu = False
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
                                key=f"chk_mk_{sel_str}_{ab_key}_{wver}",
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
                                nv = r1.checkbox(f"{name} (등원·프린트)", value=cur_v, key=f"stu_{sel_str}_{t_str}_{name}_{idx}_{wver}")
                                if nv != cur_v:
                                    checks[k] = nv
                                    changed_stu = True

                                pending_selected = (st.session_state.get("pending_ab_key") == ab_key)
                                ab_chk = r2.checkbox("결석예정", value=pending_selected, key=f"ab_chk_{ab_key}_{idx}_{wver}")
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

                with right_mk:
                    pending_key = st.session_state.get("pending_ab_key")
                    pending_meta = st.session_state.get("pending_ab_meta") or {}
                    if pending_key and pending_meta.get("origDate") == sel_str:
                        with st.container(border=True):
                            st.markdown(f"#### 📝 보강 일정 입력 — **{pending_meta['student']}**")
                            st.caption(f"결석 수업: {pending_meta['origDate']} ({pending_meta['origTime']})")
                            # 학생/날짜/시간별로 고유 키를 써서 직전 학생 값이 남지 않도록 분리
                            with st.form(f"makeup_form_{pending_key}"):
                                mk_date = st.date_input(
                                    "보강 날짜 선택",
                                    value=sel_d + timedelta(days=1),
                                    key=f"mk_date_{pending_key}",
                                )
                                mk_time = st.text_input(
                                    "보강 시간 (HH:MM)",
                                    value=pending_meta["origTime"],
                                    key=f"mk_time_{pending_key}",
                                )
                                mk_note = st.text_input("메모 (선택)", placeholder="예: 시험 대비 보강", key=f"mk_note_{pending_key}")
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
                                    try:
                                        mk_target_d = date.fromisoformat(ab["makeupDate"])
                                    except Exception:
                                        mk_target_d = today_d
                                    c_i2.button(
                                        "이동",
                                        key=f"jump_mk_{ab_key}",
                                        on_click=_cb_set_today,
                                        args=(mk_target_d,),
                                        use_container_width=True,
                                    )

    # ==================== TAB 2: 월간 달력 ====================
    with tab_month:
        vy, vm = st.session_state["cal_view_ym"]

        # 상단 월 이동 바 (on_click 콜백으로 위젯 충돌 없이 즉시 이동)
        m1, m2, m3, m4 = st.columns([1.2, 1.2, 1.2, 4.4])
        m1.button("◀ 이전달", key="mcal_prev", on_click=_cb_shift_month, args=(-1,), use_container_width=True)
        m2.button("이번달", key="mcal_cur", on_click=_cb_set_month_today, args=(today_d,), use_container_width=True)
        m3.button("다음달 ▶", key="mcal_next", on_click=_cb_shift_month, args=(1,), use_container_width=True)
        m4.markdown(f"### {vy}년 {vm}월")

        # 필터 체크박스 바
        fc1, fc2, fc3, fc4, fc5 = st.columns(5)
        inc_p = fc1.checkbox("내 일정 (D-Day)", value=True, key="mcal_inc_p")
        inc_f = fc2.checkbox("금융 일정", value=True, key="mcal_inc_f")
        inc_mk = fc3.checkbox("보강·결석", value=True, key="mcal_inc_mk")
        hide_vol = fc4.checkbox("야간 변동성 숨김", value=False, key="mcal_hide_vol")
        last3_only = fc5.checkbox("장기일정 마감3일만", value=True, key="mcal_last3")

        inspect_d: date = st.session_state["cal_inspect_date"]
        grid_html, ev_dates = _render_month_grid_html(
            state, vy, vm, today_d, inspect_d, inc_p, inc_f, inc_mk, hide_vol, last3_only
        )
        st.markdown(grid_html, unsafe_allow_html=True)

        st.caption("범례: 🟣 내 일정(D-Day) · 🟢 리밸런싱 · 🟡 만기·수수료 · 🔴 야간 변동성 · ⚪ 휴장 · 🔵 보강 · 🚫 결석예정 (우측 상단 시각 = 학원 출근)")

        # 하단: 선택한 날짜 상세 보기 & 바로 이동
        with st.container(border=True):
            dc1, dc2, dc3 = st.columns([2.2, 3.8, 2.0])
            dc1.date_input(
                "📌 상세 볼 날짜 선택",
                key="cal_inspect_date",
                on_change=_cb_on_inspect_date_change,
            )

            if ev_dates:
                date_opts = [d.isoformat() for d in ev_dates]
                sb_key = f"mcal_quick_day_{vy}_{vm}"
                desired_sb = inspect_d.isoformat() if inspect_d.isoformat() in date_opts else "선택..."
                st.session_state[sb_key] = desired_sb
                dc2.selectbox(
                    f"{vm}월 일정 있는 날짜 빠른 선택 ({len(ev_dates)}일)",
                    options=["선택..."] + date_opts,
                    key=sb_key,
                    on_change=_cb_on_quick_day_change,
                    args=(sb_key,),
                )
            else:
                dc2.caption(f"{vm}월에 표시할 일정이 있는 날짜가 없습니다.")

            with dc3:
                st.write("")
                st.button(
                    "⏰ 이 날짜 [오늘] 탭에 띄우기",
                    key="mcal_jump_today",
                    on_click=_cb_set_today,
                    args=(inspect_d, f"'{inspect_d.isoformat()}' 날짜로 맞췄습니다. 상단 [⏰ 오늘] 탭을 확인하세요!"),
                    use_container_width=True,
                )

            insp_dow = PY_TO_JS_DOW[inspect_d.weekday()]
            insp_acad = state.get("academy", {}).get(insp_dow, [])
            insp_acad_txt = ", ".join(f"{b['start']}~{b['end']}" for b in insp_acad) if insp_acad else "휴강"
            st.markdown(f"**{inspect_d.year}년 {inspect_d.month}월 {inspect_d.day}일 ({DAY_KO[inspect_d.weekday()]})** &nbsp;·&nbsp; 🏫 학원: `{insp_acad_txt}`")

            insp_evs = _get_events_on_date(state, inspect_d, inc_p, inc_f, inc_mk, hide_vol, last3_only=False)
            if not insp_evs:
                st.caption("선택한 날짜에 등록된 일정이 없습니다.")
            else:
                for item in insp_evs:
                    strike = "~~" if item.get("done") else ""
                    det = f" — *{item['detail']}*" if item.get("detail") else ""
                    st.markdown(f"• {strike}**{item['label']}**{strike}{det}")

    # ==================== TAB 3: D-Day ====================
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
                            s_d, e_d = (p_date, p_end) if p_date <= p_end else (p_end, p_date)
                            obj["startDate"] = s_d.isoformat()
                            obj["endDate"] = e_d.isoformat()
                        else:
                            sd_i, ed_i = (int(p_sday), int(p_eday)) if p_sday <= p_eday else (int(p_eday), int(p_sday))
                            obj["startDay"] = sd_i
                            obj["endDay"] = ed_i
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

            for idx_p, (_, ev, lbl, is_done) in enumerate(computed):
                with st.container(border=True):
                    c1, c2, c3 = st.columns([5.5, 1.5, 1])
                    strike = "~~" if is_done else ""
                    c1.markdown(f"**[{ev.get('category', '')}]** {strike}{ev.get('title', '')}{strike} &nbsp; `{lbl}`")
                    if ev.get("memo"):
                        c1.caption(ev["memo"])
                    ev_id = ev.get("id", idx_p)
                    if c2.button("완료 해제" if is_done else "완료 체크", key=f"done_p_{ev_id}_{idx_p}", use_container_width=True):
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
                    if c3.button("삭제", key=f"del_p_{ev_id}_{idx_p}", use_container_width=True):
                        state["personal"] = [x for x in state["personal"] if x is not ev]
                        _save_state(state, "일정을 삭제했습니다.")
                        st.rerun()

    # ==================== TAB 4: 금융 ====================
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
            for idx_f, (diff, ev) in enumerate(fin_rows):
                with st.container(border=True):
                    c1, c2 = st.columns([6.5, 1])
                    cat_lbl = FIN_CATS.get(ev.get("category", ""), "📈 금융")
                    c1.markdown(f"{cat_lbl} **{ev.get('title', '')}** &nbsp; `{ev.get('date', '')}` (`{_fmt_dday(diff)}`)")
                    if ev.get("memo"):
                        c1.caption(ev["memo"])
                    ev_id = ev.get("id", idx_f)
                    if c2.button("삭제", key=f"del_f_{ev_id}_{idx_f}", use_container_width=True):
                        state["finance"] = [x for x in state["finance"] if x is not ev]
                        _save_state(state, "금융 일정을 삭제했습니다.")
                        st.rerun()

    # ==================== TAB 5: 설정 (시간표 · 백업/복원) ====================
    with tab_cfg:
        st.markdown("#### 🏫 요일별 학원 수업 시간 수정")
        st.caption("예: `16:00-21:30` (여러 타임은 쉼표로 구분: `16:00-18:30, 20:00-22:30`)")
        with st.form(f"acad_sched_form_{wver}"):
            inputs = {}
            for js_k in ["1", "2", "3", "4", "5", "6", "0"]:
                cur_str = ", ".join(f"{b['start']}-{b['end']}" for b in state.get("academy", {}).get(js_k, []))
                inputs[js_k] = st.text_input(JS_DOW_LABELS[js_k], value=cur_str, key=f"acad_in_{js_k}_{wver}")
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
                _bump_widget_ver()
                _save_state(state, "요일별 학원 시간표를 저장했습니다.")
                st.rerun()

        st.divider()
        st.markdown("#### 👥 요일별 학생 시간표 추가 / 삭제")
        sel_dow = st.selectbox("요일 선택", ["1", "2", "3", "4", "5", "6", "0"], format_func=lambda k: JS_DOW_LABELS[k])
        cur_slots = sorted(state.get("students", {}).get(sel_dow, []), key=lambda x: x.get("time", ""))
        for idx_s, s in enumerate(cur_slots):
            sc1, sc2 = st.columns([6, 1])
            sc1.write(f"**{s['time']}** — {', '.join(s.get('names', []))}")
            if sc2.button("삭제", key=f"del_slot_{sel_dow}_{s['time']}_{idx_s}"):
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
                try:
                    loaded = json.load(up_cal)
                    if isinstance(loaded, dict):
                        norm = _normalize_state(loaded)
                        _bump_widget_ver()
                        _save_state(norm, "JSON 백업 데이터를 복원하여 시트에 저장했습니다.")
                        st.rerun()
                except Exception as e:
                    st.error(f"JSON 복원 실패: {e}")
