import json
import re
import time
from datetime import datetime, date, timedelta, timezone
import pandas as pd
import streamlit as st
import sheet_api

KST = timezone(timedelta(hours=9))
DAY_KO = ["월", "화", "수", "목", "금", "토", "일"]

QUICK_MEALS = [
    ("🥩 호주산 알목심 + 채소", "호주산 알목심 + 잎채소"),
    ("🍝 데체코 통밀 파스타", "데체코 통밀 파스타 (홈메이드 소스)"),
    ("🥪 서브웨이 위트(속파기)", "서브웨이 위트빵 속파기 + 야채추가 + 레드와인식초·후추"),
    ("🍗 닭가슴살·치킨텐더 샐러드", "치킨텐더 샐러드"),
    ("☕ 아메리카노 (단식유지)", "블랙 아메리카노"),
]

EXERCISE_TYPES = ["팔벌려뛰기(피티)", "맨몸스쿼트", "버피", "걷기·유산소", "근력·기타"]


def _now_kst() -> datetime:
    return datetime.now(KST)


def _today_str() -> str:
    return _now_kst().strftime("%Y-%m-%d")


def _time_to_min(hhmm: str) -> int:
    try:
        h, m = [int(x) for x in str(hhmm).strip().split(":")[:2]]
        return (h % 24) * 60 + (m % 60)
    except Exception:
        return 0


def _calc_sleep_min(start_str: str, end_str: str) -> int:
    s = _time_to_min(start_str)
    e = _time_to_min(end_str)
    diff = e - s
    if diff <= 0:
        diff += 1440
    return max(0, min(960, diff))


def _fmt_hm(minutes: int | None) -> str:
    if minutes is None:
        return "-"
    m = max(0, int(round(minutes)))
    h, r = divmod(m, 60)
    return f"{h}시간 {r}분" if h > 0 else f"{r}분"


def _default_state() -> dict:
    return {
        "dailyLogs": {},
        "weightLogs": [],
        "checkups": [],
        "updatedAt": 0,
    }


def _get_day_log(state: dict, d_str: str) -> dict:
    logs = state.setdefault("dailyLogs", {})
    if d_str not in logs or not isinstance(logs[d_str], dict):
        logs[d_str] = {
            "sleeps": [],
            "meals": [],
            "cigars": 0,
            "exercises": [],
            "memo": "",
        }
    log = logs[d_str]
    log.setdefault("sleeps", [])
    log.setdefault("meals", [])
    log.setdefault("cigars", 0)
    log.setdefault("exercises", [])
    log.setdefault("memo", "")
    return log


def _sleep_stats(state: dict, d_str: str) -> dict:
    log = _get_day_log(state, d_str)
    sleeps = log.get("sleeps", [])
    total = sum(_calc_sleep_min(s.get("start", "00:00"), s.get("end", "00:00")) for s in sleeps)
    has_main = any(s.get("type") == "본수면" for s in sleeps)
    has_nap = any(s.get("type") == "낮잠" for s in sleeps)
    stype = "본수면+낮잠" if (has_main and has_nap) else ("낮잠" if has_nap else "본수면")
    return {"count": len(sleeps), "totalMin": total, "type": stype}


def _fasting_stats(state: dict, d_str: str) -> dict:
    log = _get_day_log(state, d_str)
    caloric = sorted(
        [m for m in log.get("meals", []) if not m.get("isFastingKeep")],
        key=lambda x: _time_to_min(x.get("time", "00:00")),
    )
    if not caloric:
        return {"fastingMin": None, "eatingWindowMin": None, "firstMeal": None, "lastMeal": None, "nextFastEnd": None}

    first_m = caloric[0].get("time", "12:00")
    last_m = caloric[-1].get("time", "19:00")
    window_min = (_time_to_min(last_m) - _time_to_min(first_m)) if len(caloric) >= 2 else 0
    next_min = (_time_to_min(last_m) + 960) % 1440
    next_end = f"{next_min // 60:02d}:{next_min % 60:02d}"

    prev_d = (date.fromisoformat(d_str) - timedelta(days=1)).isoformat()
    prev_log = state.get("dailyLogs", {}).get(prev_d, {})
    prev_cal = sorted(
        [m for m in prev_log.get("meals", []) if not m.get("isFastingKeep")],
        key=lambda x: _time_to_min(x.get("time", "00:00")),
    )
    if not prev_cal:
        return {"fastingMin": None, "eatingWindowMin": window_min, "firstMeal": first_m, "lastMeal": last_m, "nextFastEnd": next_end}

    prev_last = _time_to_min(prev_cal[-1].get("time", "19:00"))
    today_first = _time_to_min(first_m)
    fasting_min = (1440 - prev_last) + today_first
    return {"fastingMin": fasting_min, "eatingWindowMin": window_min, "firstMeal": first_m, "lastMeal": last_m, "nextFastEnd": next_end}


def _exercise_min(state: dict, d_str: str) -> int:
    log = _get_day_log(state, d_str)
    return sum(int(x.get("minutes", 0) or 0) for x in log.get("exercises", []))


def _evaluate_day(state: dict, d_str: str) -> dict:
    now = _now_kst()
    today_s = _today_str()
    is_today = (d_str == today_s)
    now_min = now.hour * 60 + now.minute

    log = _get_day_log(state, d_str)
    s_stat = _sleep_stats(state, d_str)
    f_stat = _fasting_stats(state, d_str)
    ex_min = _exercise_min(state, d_str)
    cigars = int(log.get("cigars", 0) or 0)

    caloric = sorted(
        [m for m in log.get("meals", []) if not m.get("isFastingKeep")],
        key=lambda x: _time_to_min(x.get("time", "00:00")),
    )
    within_8h = (f_stat["eatingWindowMin"] is not None and f_stat["eatingWindowMin"] <= 480 and len(caloric) >= 2)

    # 1) 수면 (30점)
    if s_stat["count"] == 0:
        sleep_score = 22 if is_today else 15
        sleep_note = "수면 기록 대기" if is_today else "수면 미기록"
    elif s_stat["totalMin"] >= 420:
        sleep_score = 30
        sleep_note = f"{_fmt_hm(s_stat['totalMin'])} ({s_stat['type']})"
    elif s_stat["totalMin"] >= 360:
        sleep_score = 23
        sleep_note = f"{_fmt_hm(s_stat['totalMin'])} · 보충 권장"
    else:
        sleep_score = 15
        sleep_note = f"{_fmt_hm(s_stat['totalMin'])} 부족"

    # 2) 식단·단식 (35점)
    all_text = " ".join(f"{m.get('menu', '')} {m.get('note', '')}" for m in caloric)
    good_hits = len(re.findall(r"알목심|목심|닭|치킨텐더|샐러드|현미|채소|잎채소|속\s*파기|당면\s*제외|반공기|국물\s*반|배추김치|식초|블루베리|소량|통밀", all_text))
    warn_hits = len(re.findall(r"라면|내장|곱창|막창|맥주|소주|음주|야식|과자", all_text))
    late_meal = any(_time_to_min(m.get("time", "12:00")) >= 22 * 60 for m in caloric)

    if not caloric:
        diet_score = 28 if is_today else 18
        diet_note = "식사 기록 대기"
    else:
        base = 28 + min(5, good_hits * 1.2) - warn_hits * 5 - (5 if late_meal else 0)
        if within_8h:
            base += 3
        if f_stat["fastingMin"] is not None and f_stat["fastingMin"] >= 960:
            base += 2
        diet_score = max(10, min(35, round(base)))
        if within_8h:
            diet_note = f"식사창 {_fmt_hm(f_stat['eatingWindowMin'])} (16:8 달성 ✓)"
        elif f_stat["fastingMin"]:
            diet_note = f"공복 {_fmt_hm(f_stat['fastingMin'])}"
        else:
            diet_note = f"식사 {len(caloric)}건"

    # 3) 운동·활동 (15점)
    if ex_min >= 30:
        ex_score, ex_note = 15, f"{ex_min}분 달성"
    elif ex_min >= 10:
        ex_score, ex_note = 12, f"{ex_min}분 기록"
    elif is_today and now_min < 18 * 60:
        ex_score, ex_note = 13, "오후·식후 예정"
    else:
        ex_score, ex_note = 8, "운동 미기록"

    # 4) 시가 관리 (20점)
    if cigars == 0:
        cigar_score, cigar_note = 20, "0개비 (최적)"
    elif cigars == 1:
        cigar_score, cigar_note = 15, "1개비 (절제)"
    else:
        cigar_score, cigar_note = 8, f"{cigars}개비 (주의)"

    total = max(0, min(100, sleep_score + diet_score + ex_score + cigar_score))
    grade = "S" if total >= 90 else ("A" if total >= 80 else ("B" if total >= 68 else "C"))

    tips = []
    if within_8h and f_stat["nextFastEnd"]:
        tips.append(f"⏱️ 16:8 단식 유지 — 다음 첫 식사 가능 시각은 **{f_stat['nextFastEnd']}**입니다.")
    if s_stat["count"] > 0 and s_stat["totalMin"] < 420:
        tips.append("😴 수면 7시간 미만입니다. 낮잠 20~30분 또는 취침 시각 앞당기기를 권장합니다.")
    if ex_min < 10:
        tips.append("🏃 홈트 루틴(팔벌려뛰기·맨몸스쿼트·버피) 10~20분 기록해 보세요.")
    if cigars >= 2:
        tips.append("🚬 오늘 시가 2개비 이상 기록되었습니다. 수분 섭취를 늘려 주세요.")
    if not tips:
        tips.append("✨ 수면·식단·운동·시가 밸런스가 매우 안정적입니다.")

    return {
        "total": total,
        "grade": grade,
        "sleepScore": sleep_score,
        "sleepNote": sleep_note,
        "dietScore": diet_score,
        "dietNote": diet_note,
        "exScore": ex_score,
        "exNote": ex_note,
        "cigarScore": cigar_score,
        "cigarNote": cigar_note,
        "tips": tips,
    }


def _load_state(force: bool = False) -> dict:
    if "health_state" in st.session_state and not force:
        return st.session_state["health_state"]

    state = _default_state()
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("health")
            if isinstance(remote, dict):
                for k in state:
                    if k in remote and remote[k] is not None:
                        state[k] = remote[k]
        except Exception as e:
            st.warning(f"구글 시트에서 건강 데이터를 불러오지 못했습니다: {e}")

    st.session_state["health_state"] = state
    return state


def _save_state(state: dict, msg: str = "건강 기록이 구글 시트에 저장되었습니다."):
    state["updatedAt"] = int(time.time() * 1000)
    st.session_state["health_state"] = state
    if sheet_api.is_configured():
        try:
            daily_rows = []
            for d_str in sorted(state.get("dailyLogs", {}).keys(), reverse=True):
                l = _get_day_log(state, d_str)
                ev = _evaluate_day(state, d_str)
                s_stat = _sleep_stats(state, d_str)
                ex_m = _exercise_min(state, d_str)
                daily_rows.append([
                    d_str,
                    ev["total"],
                    ev["grade"],
                    s_stat["totalMin"],
                    len(l.get("meals", [])),
                    int(l.get("cigars", 0) or 0),
                    ex_m,
                    l.get("memo", ""),
                ])
            sheet_api.set_health(state, daily_rows)
            st.toast(f"☁️ {msg}")
        except Exception as e:
            st.error(f"시트 저장 실패: {e}")
    else:
        st.toast("로컬 세션에 저장되었습니다.")


def render():
    state = _load_state()
    today_d = _now_kst().date()

    if "health_sel_date" not in st.session_state:
        st.session_state["health_sel_date"] = today_d

    h1, h2 = st.columns([6, 1.5])
    with h1:
        st.subheader("🏥 일간 건강 & 16:8 단식·운동 트래커")
    with h2:
        if st.button("🔄 시트 새로고침", key="health_refresh", use_container_width=True):
            _load_state(force=True)
            st.rerun()

    tab_daily, tab_trend, tab_weight, tab_checkup = st.tabs([
        "📋 일간 기록 & 100점 평가",
        "📊 추이 & 월간 기록표",
        "⚖️ 체중 관리",
        "🩺 건강검진 & 백업",
    ])

    # ==================== TAB 1: 일간 기록 ====================
    with tab_daily:
        sel_d: date = st.session_state["health_sel_date"]
        sel_str = sel_d.isoformat()
        log = _get_day_log(state, sel_str)

        n1, n2, n3, n4, n5 = st.columns([1, 1, 1, 1.8, 3.2])
        if n1.button("◀ 어제", key="h_prev", use_container_width=True):
            st.session_state["health_sel_date"] = sel_d - timedelta(days=1)
            st.rerun()
        if n2.button("오늘", key="h_today", use_container_width=True):
            st.session_state["health_sel_date"] = today_d
            st.rerun()
        if n3.button("내일 ▶", key="h_next", use_container_width=True):
            st.session_state["health_sel_date"] = sel_d + timedelta(days=1)
            st.rerun()
        picked = n4.date_input("날짜 이동", value=sel_d, label_visibility="collapsed", key="h_date_pick")
        if picked != sel_d:
            st.session_state["health_sel_date"] = picked
            st.rerun()
        n5.markdown(f"#### {sel_d.year}-{sel_d.month:02d}-{sel_d.day:02d} ({DAY_KO[sel_d.weekday()]})")

        # 100점 평가 카드
        ev = _evaluate_day(state, sel_str)
        with st.container(border=True):
            m1, m2, m3, m4, m5 = st.columns(5)
            m1.metric("종합 건강 점수", f"{ev['total']}점", f"{ev['grade']} 등급")
            m2.metric("😴 수면 (30)", f"{ev['sleepScore']}점", ev["sleepNote"])
            m3.metric("🥗 식단·단식 (35)", f"{ev['dietScore']}점", ev["dietNote"])
            m4.metric("🏃 운동 (15)", f"{ev['exScore']}점", ev["exNote"])
            m5.metric("🚬 시가 (20)", f"{ev['cigarScore']}점", ev["cigarNote"])
            for t in ev["tips"]:
                st.caption(t)

        col_l, col_r = st.columns(2)

        # 좌측: 수면 + 시가 + 운동
        with col_l:
            # 수면
            with st.container(border=True):
                st.markdown("**😴 수면 기록**")
                for idx, s in enumerate(log["sleeps"]):
                    dur = _calc_sleep_min(s.get("start", "00:00"), s.get("end", "00:00"))
                    sc1, sc2 = st.columns([5, 1])
                    sc1.write(f"• **[{s.get('type', '본수면')}]** {s.get('start')} ~ {s.get('end')} (`{_fmt_hm(dur)}`)")
                    if sc2.button("삭제", key=f"del_slp_{sel_str}_{idx}", use_container_width=True):
                        log["sleeps"].pop(idx)
                        _save_state(state, "수면 기록을 삭제했습니다.")
                        st.rerun()

                with st.form(f"add_sleep_{sel_str}", clear_on_submit=True):
                    c1, c2, c3 = st.columns(3)
                    s_type = c1.selectbox("구분", ["본수면", "낮잠"])
                    s_start = c2.text_input("취침 (HH:MM)", value="01:30")
                    s_end = c3.text_input("기상 (HH:MM)", value="08:30")
                    if st.form_submit_button("수면 추가", use_container_width=True):
                        log["sleeps"].append({"type": s_type, "start": s_start.strip(), "end": s_end.strip()})
                        _save_state(state, "수면 기록을 저장했습니다.")
                        st.rerun()

            # 시가 카운터
            with st.container(border=True):
                cigars = int(log.get("cigars", 0) or 0)
                cc1, cc2, cc3 = st.columns([3.5, 1, 1])
                cc1.markdown(f"**🚬 오늘 시가 개비수:** `{cigars}개비`")
                if cc2.button("➖", key=f"cig_m_{sel_str}", use_container_width=True):
                    log["cigars"] = max(0, cigars - 1)
                    _save_state(state, f"시가 {log['cigars']}개비로 저장했습니다.")
                    st.rerun()
                if cc3.button("➕", key=f"cig_p_{sel_str}", use_container_width=True):
                    log["cigars"] = cigars + 1
                    _save_state(state, f"시가 {log['cigars']}개비로 저장했습니다.")
                    st.rerun()

            # 운동 기록 (팔벌려뛰기, 맨몸스쿼트, 버피 등)
            with st.container(border=True):
                st.markdown("**🏃 홈트·운동 기록**")
                for idx, ex in enumerate(log["exercises"]):
                    ec1, ec2 = st.columns([5, 1])
                    note_txt = f" ({ex['note']})" if ex.get("note") else ""
                    ec1.write(f"• **{ex.get('type', '운동')}** — `{ex.get('minutes', 0)}분`{note_txt}")
                    if ec2.button("삭제", key=f"del_ex_{sel_str}_{idx}", use_container_width=True):
                        log["exercises"].pop(idx)
                        _save_state(state, "운동 기록을 삭제했습니다.")
                        st.rerun()

                with st.form(f"add_ex_{sel_str}", clear_on_submit=True):
                    c1, c2, c3 = st.columns([2.2, 1.3, 2.5])
                    ex_t = c1.selectbox("종목", EXERCISE_TYPES)
                    ex_m = c2.number_input("시간(분)", 1, 240, 15)
                    ex_n = c3.text_input("세트/메모", placeholder="예: 피티 50 + 스쿼트 50 + 버피 20")
                    if st.form_submit_button("운동 추가", use_container_width=True):
                        log["exercises"].append({"type": ex_t, "minutes": int(ex_m), "note": ex_n.strip()})
                        _save_state(state, "운동 기록을 저장했습니다.")
                        st.rerun()

        # 우측: 식단 & 16:8 간헐적 단식 + 메모
        with col_r:
            with st.container(border=True):
                st.markdown("**🥗 식단 & 16:8 간헐적 단식**")
                f_stat = _fasting_stats(state, sel_str)
                if f_stat["firstMeal"]:
                    st.caption(
                        f"첫 식사: **{f_stat['firstMeal']}** · 마지막 식사: **{f_stat['lastMeal']}** · "
                        f"식사창: **{_fmt_hm(f_stat['eatingWindowMin'])}** · 다음 식사 가능: **{f_stat['nextFastEnd']}**"
                    )

                # 원클릭 자주 먹는 식단 칩
                q_cols = st.columns(2)
                for q_idx, (q_lbl, q_menu) in enumerate(QUICK_MEALS):
                    if q_cols[q_idx % 2].button(q_lbl, key=f"qm_{sel_str}_{q_idx}", use_container_width=True):
                        now_hhmm = _now_kst().strftime("%H:%M")
                        is_fast = ("아메리카노" in q_menu)
                        log["meals"].append({
                            "time": now_hhmm,
                            "menu": q_menu,
                            "isFastingKeep": is_fast,
                            "note": "",
                        })
                        _save_state(state, f"'{q_menu}' 식단 기록을 저장했습니다.")
                        st.rerun()

                st.divider()
                sorted_meals = sorted(enumerate(log["meals"]), key=lambda x: _time_to_min(x[1].get("time", "00:00")))
                for orig_idx, m in sorted_meals:
                    mc1, mc2 = st.columns([5, 1])
                    tag = " `[단식유지]`" if m.get("isFastingKeep") else ""
                    mc1.write(f"• **{m.get('time')}** — {m.get('menu')}{tag}")
                    if mc2.button("삭제", key=f"del_meal_{sel_str}_{orig_idx}", use_container_width=True):
                        log["meals"].pop(orig_idx)
                        _save_state(state, "식사 기록을 삭제했습니다.")
                        st.rerun()

                with st.form(f"add_meal_{sel_str}", clear_on_submit=True):
                    c1, c2 = st.columns([1.3, 3.7])
                    m_time = c1.text_input("시각", value=_now_kst().strftime("%H:%M"))
                    m_menu = c2.text_input("메뉴 입력", placeholder="예: 호주산 알목심 200g + 채소")
                    m_fast = st.checkbox("단식 유지 음료(블랙커피·물 등 열량 0)", value=False)
                    if st.form_submit_button("식사 추가", type="primary", use_container_width=True):
                        if m_menu.strip():
                            log["meals"].append({
                                "time": m_time.strip(),
                                "menu": m_menu.strip(),
                                "isFastingKeep": bool(m_fast),
                                "note": "",
                            })
                            _save_state(state, "식사 기록을 저장했습니다.")
                            st.rerun()

            # 일간 메모
            with st.container(border=True):
                st.markdown("**📝 오늘 컨디션 메모**")
                memo_in = st.text_area("메모", value=log.get("memo", ""), height=90, label_visibility="collapsed", key=f"memo_{sel_str}")
                if st.button("메모 저장", key=f"save_memo_{sel_str}", use_container_width=True):
                    log["memo"] = memo_in
                    _save_state(state, "컨디션 메모를 저장했습니다.")
                    st.rerun()

    # ==================== TAB 2: 추이 & 기록표 ====================
    with tab_trend:
        dates_14 = [(today_d - timedelta(days=i)).isoformat() for i in range(13, -1, -1)]
        rows = []
        for ds in dates_14:
            ev = _evaluate_day(state, ds)
            ss = _sleep_stats(state, ds)
            l = _get_day_log(state, ds)
            rows.append({
                "날짜": ds[5:],
                "종합점수": ev["total"],
                "등급": ev["grade"],
                "수면(시간)": round(ss["totalMin"] / 60, 1),
                "시가(개비)": int(l.get("cigars", 0) or 0),
                "운동(분)": _exercise_min(state, ds),
            })
        df = pd.DataFrame(rows)
        st.markdown("#### 📈 최근 14일 종합 건강 점수 추이")
        st.line_chart(df.set_index("날짜")[["종합점수", "수면(시간)"]])
        st.dataframe(df.iloc[::-1], use_container_width=True, hide_index=True)

    # ==================== TAB 3: 체중 관리 ====================
    with tab_weight:
        with st.form("add_weight_form", clear_on_submit=True):
            c1, c2, c3, c4 = st.columns(4)
            w_date = c1.date_input("측정일", value=today_d)
            w_kg = c2.number_input("체중 (kg)", 30.0, 200.0, 75.0, 0.1)
            w_fat = c3.number_input("체지방률 (%, 선택)", 0.0, 60.0, 0.0, 0.1)
            w_note = c4.text_input("메모 (선택)")
            if st.form_submit_button("체중 기록 저장", type="primary"):
                w_logs = [x for x in state.get("weightLogs", []) if x.get("date") != w_date.isoformat()]
                w_logs.append({
                    "date": w_date.isoformat(),
                    "weight": round(float(w_kg), 1),
                    "bodyFat": round(float(w_fat), 1) if w_fat > 0 else None,
                    "note": w_note.strip(),
                })
                w_logs.sort(key=lambda x: x["date"])
                state["weightLogs"] = w_logs
                _save_state(state, "체중 기록을 저장했습니다.")
                st.rerun()

        w_logs = state.get("weightLogs", [])
        if not w_logs:
            st.info("기록된 체중 데이터가 없습니다.")
        else:
            w_df = pd.DataFrame(w_logs)
            st.line_chart(w_df.set_index("date")[["weight"]])
            for idx in range(len(w_logs) - 1, -1, -1):
                item = w_logs[idx]
                wc1, wc2 = st.columns([6, 1])
                bf = f" · 체지방 {item['bodyFat']}%" if item.get("bodyFat") else ""
                nt = f" ({item['note']})" if item.get("note") else ""
                wc1.write(f"**{item['date']}** — `{item['weight']} kg`{bf}{nt}")
                if wc2.button("삭제", key=f"del_w_{item['date']}", use_container_width=True):
                    state["weightLogs"].pop(idx)
                    _save_state(state, "체중 기록을 삭제했습니다.")
                    st.rerun()

    # ==================== TAB 4: 검진 & 백업 ====================
    with tab_checkup:
        with st.expander("➕ 새 건강검진 수치 추가", expanded=False):
            with st.form("add_checkup_form", clear_on_submit=True):
                c1, c2, c3, c4 = st.columns(4)
                ck_date = c1.date_input("검진일", value=today_d)
                ck_glu = c2.number_input("공복혈당", 40, 400, 95)
                ck_a1c = c3.number_input("당화혈색소(%)", 3.0, 15.0, 5.5, 0.1)
                ck_ldl = c4.number_input("LDL 콜레스테롤", 20, 300, 110)
                c5, c6, c7, c8 = st.columns(4)
                ck_hdl = c5.number_input("HDL 콜레스테롤", 10, 150, 55)
                ck_tg = c6.number_input("중성지방(TG)", 20, 1000, 120)
                ck_ua = c7.number_input("요산(Uric Acid)", 1.0, 15.0, 6.0, 0.1)
                ck_note = c8.text_input("비고")
                if st.form_submit_button("검진 결과 저장", type="primary"):
                    state.setdefault("checkups", []).append({
                        "date": ck_date.isoformat(),
                        "glucose": ck_glu,
                        "hba1c": ck_a1c,
                        "ldl": ck_ldl,
                        "hdl": ck_hdl,
                        "tg": ck_tg,
                        "uricAcid": ck_ua,
                        "note": ck_note.strip(),
                    })
                    _save_state(state, "건강검진 결과를 저장했습니다.")
                    st.rerun()

        checkups = state.get("checkups", [])
        if checkups:
            st.dataframe(pd.DataFrame(checkups), use_container_width=True, hide_index=True)
        else:
            st.info("등록된 건강검진 기록이 없습니다.")

        st.divider()
        st.download_button(
            "📥 건강 데이터 JSON 백업 다운로드",
            data=json.dumps(state, ensure_ascii=False, indent=2),
            file_name=f"health_backup_{_today_str()}.json",
            mime="application/json",
        )
        up_h = st.file_uploader("📤 기존 건강 JSON 백업 불러오기", type=["json"], key="health_json_up")
        if up_h is not None and st.button("시트에 덮어쓰기 복원", key="health_restore_btn"):
            loaded = json.load(up_h)
            if isinstance(loaded, dict):
                state.update(loaded)
                _save_state(state, "건강 JSON 데이터를 복원하여 시트에 저장했습니다.")
                st.rerun()
