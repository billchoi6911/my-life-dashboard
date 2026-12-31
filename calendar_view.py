import calendar
import copy
import html
import json
import re
import time
from datetime import datetime, date, timedelta, timezone
import pandas as pd
import streamlit as st
import sheet_api

KST = timezone(timedelta(hours=9))
DAY_KO = ["월", "화", "수", "목", "금", "토", "일"]
PY_TO_JS_DOW = {0: "1", 1: "2", 2: "3", 3: "4", 4: "5", 5: "6", 6: "0"}
JS_DOW_LABELS = {"1": "월요일", "2": "화요일", "3": "수요일", "4": "목요일", "5": "금요일", "6": "토요일", "0": "일요일"}

PERSONAL_CATS = ["학업", "블로그/매장", "차량/생활", "재테크", "병원/일정", "반려동물", "기타"]
FIN_CATS = {
    "seed_prep": "📥 시드 준비(납입)",
    "seed_inflow": "💸 시드 유입(만기·해제)",
    "rebalance": "🔄 리밸런싱",
    "maturity": "💰 만기·수수료·세무",
    "volatility": "⚡ 야간 변동성 경보",
    "holiday": "🏖️ 휴장·조기폐장",
}
FIN_EMOJI = {
    "seed_prep": "📥",
    "seed_inflow": "💸",
    "rebalance": "🔄",
    "maturity": "💰",
    "volatility": "⚡",
    "holiday": "🏖️",
}
FIN_REPEAT_LABELS = {
    "none": "단건 (하루)",
    "monthly": "매월 반복",
    "quarterly_eom": "분기말 반복 (3·6·9·12월)",
    "yearly": "매년 반복",
}
VOUCHER_STATUSES = ["예정", "연락필요", "수량확정대기", "일정확정", "교환완료", "취소"]
ROUTINE_CATS = ["루틴", "업무", "식사", "운동", "휴식", "기타"]
ROUTINE_EMOJI = {
    "루틴": "🌅",
    "업무": "💻",
    "식사": "🍽️",
    "운동": "🏃",
    "휴식": "🛋️",
    "기타": "📌",
}
DEFAULT_DAILY_TIMETABLE = [
    {"id": "dt-1", "start": "08:30", "end": "09:30", "title": "기상 · 모닝 루틴 · 오늘 일정 점검", "cat": "루틴", "memo": ""},
    {"id": "dt-2", "start": "09:30", "end": "11:30", "title": "오전 집중 작업 (AI · 투자 · 매장 관리)", "cat": "업무", "memo": ""},
    {"id": "dt-3", "start": "11:30", "end": "13:00", "title": "첫 식사 · 휴식", "cat": "식사", "memo": ""},
    {"id": "dt-4", "start": "13:00", "end": "15:00", "title": "오후 개인 작업 · 운동 루틴", "cat": "운동", "memo": ""},
    {"id": "dt-5", "start": "22:30", "end": "23:30", "title": "마감 정리 · 건강/소비 기록", "cat": "루틴", "memo": ""},
]

# 원장 전용 앱(admin_app.py)과 양방향 공유하는 5개 학원 필드 (절대 삭제·덮어쓰기 금지)
ACADEMY_SHARED_KEYS = ("academy", "students", "studentChecks", "absences", "academyPrepMin")


def _merge_calendar_preserving_academy(local_state: dict, remote_state) -> dict:
    """개인 대시보드 저장 시 원장 앱(admin_app.py)이 갱신한 최신 학원 5개 필드 및 미지 원격 필드를 보존."""
    merged = copy.deepcopy(local_state)
    if isinstance(remote_state, dict):
        for k in ACADEMY_SHARED_KEYS:
            if k in remote_state and remote_state[k] is not None:
                merged[k] = copy.deepcopy(remote_state[k])
        for k, v in remote_state.items():
            if k not in merged and v is not None:
                merged[k] = copy.deepcopy(v)
    return merged


def _enqueue_calendar_merged_bg_save(local_state: dict):
    """백그라운드 직렬 워커에서 원격 최신 calendar를 다시 읽어 학원 5개 필드를 보존·병합한 뒤 저장."""
    url, token = sheet_api._get_creds()
    bg = sheet_api._get_bg_saver()
    bg_key = "kv:calendar"
    snapshot = copy.deepcopy(local_state)
    sheet_api._cache_set((url, "kv", "calendar"), snapshot)

    with bg["lock"]:
        bg["seq"] += 1
        my_seq = bg["seq"]
        bg["pending"][bg_key] = (snapshot, my_seq)

    def _worker():
        with bg["lock"]:
            item = bg["pending"].get(bg_key)
            if not item or item[1] != my_seq:
                return  # 이미 더 최신 저장이 예약됨 -> 구버전 스킵
            pl_state = bg["pending"].pop(bg_key)[0]
            bg["inflight"] += 1
        try:
            remote = sheet_api._raw_get(url, token, "get_kv", {"key": "calendar"}, timeout=20).get("data")
            merged = _merge_calendar_preserving_academy(pl_state, remote)
            merged["updatedAt"] = int(time.time() * 1000)
            sheet_api._raw_post(url, token, {"action": "set_kv", "key": "calendar", "data": merged}, timeout=25)
            sheet_api._cache_set((url, "kv", "calendar"), merged)
            with bg["lock"]:
                bg["last_error"] = ""
        except Exception as e:
            with bg["lock"]:
                bg["last_error"] = str(e)
        finally:
            with bg["lock"]:
                bg["inflight"] = max(0, bg["inflight"] - 1)

    bg["executor"].submit(_worker)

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
        "vouchers": [],  # 상품권 교환 일정 목록
        "gemini": {"anchorDate": _today_str(), "anchorTime": "09:00"},
        "blocks": {},
        "dailyTimetable": [dict(x) for x in DEFAULT_DAILY_TIMETABLE],
        "routineChecks": {},
        "academyPrepMin": 30,
        "updatedAt": 0,
    }


def _normalize_state(raw: dict | None) -> dict:
    state = _default_state()
    if isinstance(raw, dict):
        for k, v in raw.items():
            if v is not None:
                state[k] = v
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
    if not isinstance(state.get("vouchers"), list):
        state["vouchers"] = []
    if not isinstance(state.get("dailyTimetable"), list):
        state["dailyTimetable"] = [dict(x) for x in DEFAULT_DAILY_TIMETABLE]
    if not isinstance(state.get("routineChecks"), dict):
        state["routineChecks"] = {}
    try:
        prep_m = int(state.get("academyPrepMin", 30))
        state["academyPrepMin"] = max(0, min(180, prep_m))
    except Exception:
        state["academyPrepMin"] = 30
    return state


def _bump_widget_ver():
    st.session_state["cal_widget_ver"] = int(st.session_state.get("cal_widget_ver", 0)) + 1


def _ensure_calendar_loaded(year: int, force: bool = False, extra_years: list[int] | None = None):
    """캘린더 상태 + 당해(및 연말·연초 인접 연도) 학원비 납부내역을 병렬 1회 왕복으로 동시 로드."""
    t_cache = st.session_state.setdefault("cal_tuition_cache", {})
    target_years = list(dict.fromkeys([int(year)] + [int(y) for y in (extra_years or [])]))
    need_cal = force or ("cal_state" not in st.session_state)
    need_years = [y for y in target_years if force or (y not in t_cache)]
    if not need_cal and not need_years:
        return
    if not sheet_api.is_configured():
        st.session_state.setdefault("cal_state", _default_state())
        for y in target_years:
            t_cache.setdefault(y, {
                "year": y, "sheetName": f"납부내역({y})", "exists": False,
                "items": [], "error": "", "needsAppsScriptUpdate": False,
            })
        return

    specs = {}
    if need_cal:
        specs["calendar"] = ("kv", "calendar")
    for y in need_years:
        specs[f"tuition_{y}"] = ("tuition", int(y))

    res_map = sheet_api.fetch_parallel(specs, force=force)
    if need_cal:
        c_res = res_map.get("calendar") or {}
        if c_res.get("ok"):
            st.session_state["cal_state"] = _normalize_state(c_res.get("data"))
        else:
            st.warning(f"구글 시트에서 캘린더 데이터를 불러오지 못했습니다: {c_res.get('error', '')}")
            st.session_state.setdefault("cal_state", _default_state())
        if force:
            _bump_widget_ver()

    for y in need_years:
        t_res = res_map.get(f"tuition_{y}") or {}
        bundle = {
            "year": y,
            "sheetName": f"납부내역({y})",
            "exists": False,
            "items": [],
            "error": "",
            "needsAppsScriptUpdate": False,
        }
        if t_res.get("ok") and isinstance(t_res.get("data"), dict):
            d = t_res["data"]
            bundle["exists"] = bool(d.get("exists", False))
            bundle["sheetName"] = d.get("sheetName", f"납부내역({y})")
            bundle["items"] = d.get("items", []) or []
        elif not t_res.get("ok"):
            err_s = str(t_res.get("error", ""))
            bundle["error"] = err_s
            if "Unknown action" in err_s:
                bundle["needsAppsScriptUpdate"] = True
        t_cache[y] = bundle


def _load_state(force: bool = False) -> dict:
    if "cal_state" in st.session_state and not force:
        return st.session_state["cal_state"]

    remote = None
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("calendar", force=force)
        except Exception as e:
            st.warning(f"구글 시트에서 캘린더 데이터를 불러오지 못했습니다: {e}")

    state = _normalize_state(remote)
    st.session_state["cal_state"] = state
    if force:
        _bump_widget_ver()
    return state


def _save_state(
    state: dict,
    msg: str = "구글 시트에 저장되었습니다.",
    background: bool = False,
    preserve_academy: bool = True,
) -> bool:
    """개인 일정 저장 시 원격 최신 calendar의 학원 5개 필드를 보존·병합해 원장 앱(admin_app.py)과 충돌 방지."""
    state["updatedAt"] = int(time.time() * 1000)
    st.session_state["cal_state"] = state
    if sheet_api.is_configured():
        if background:
            if preserve_academy:
                _enqueue_calendar_merged_bg_save(state)
            else:
                sheet_api.set_kv_async("calendar", state)
            st.toast(f"⚡ {msg}")
            return True
        try:
            payload = state
            if preserve_academy:
                remote = sheet_api.get_kv("calendar", force=True)
                payload = _merge_calendar_preserving_academy(state, remote)
                payload["updatedAt"] = int(time.time() * 1000)
            sheet_api.set_kv("calendar", payload)
            st.session_state["cal_state"] = _normalize_state(payload)
            st.toast(f"☁️ {msg}")
            return True
        except Exception as e:
            st.error(f"시트 저장 실패: {e}")
            return False
    else:
        st.toast("로컬 세션에 저장되었습니다. (Secrets 미설정)")
        return True


# ==================== 학원비 납부내역(YYYY) 시트 연동 ====================
def _load_tuition(year: int, force: bool = False) -> dict:
    cache = st.session_state.setdefault("cal_tuition_cache", {})
    if year in cache and not force:
        return cache[year]

    bundle = {
        "year": year,
        "sheetName": f"납부내역({year})",
        "exists": False,
        "items": [],
        "error": "",
        "needsAppsScriptUpdate": False,
    }
    if sheet_api.is_configured():
        try:
            res = sheet_api.get_tuition(year, force=force)
            bundle["exists"] = bool(res.get("exists", False))
            bundle["sheetName"] = res.get("sheetName", f"납부내역({year})")
            bundle["items"] = res.get("items", []) or []
        except Exception as e:
            err_s = str(e)
            bundle["error"] = err_s
            if "Unknown action" in err_s:
                bundle["needsAppsScriptUpdate"] = True

    cache[year] = bundle
    return bundle


def _push_tuition_update(year: int, item: dict, month: int, status: str, note: str = "") -> bool:
    """구글 시트 '납부내역(YYYY)'의 해당 학생·월 셀에 Y / X / 공란을 직접 입력"""
    if not sheet_api.is_configured():
        st.warning("Secrets 미설정 상태라 시트에 반영되지 않았습니다.")
        return False

    norm_st = str(status or "").strip().upper()
    clean_note = str(note or "").strip()
    try:
        sheet_api.update_tuition(
            year=year,
            row_num=int(item["rowNum"]),
            month=int(month),
            status=norm_st,
            note=clean_note,
            expected_name=str(item.get("rawName", "")),
        )
        item.setdefault("statuses", {})[str(month)] = norm_st
        notes_map = item.setdefault("notes", {})
        if norm_st == "X" and clean_note:
            notes_map[str(month)] = clean_note
        else:
            notes_map.pop(str(month), None)

        if norm_st == "Y":
            st.toast(f"☁️ '{item['name']}' {month}월 → Y (납입완료) 시트 반영 완료")
        elif norm_st == "X":
            suffix = f" ({clean_note})" if clean_note else ""
            st.toast(f"☁️ '{item['name']}' {month}월 → X (미납입/제외){suffix} 시트 반영 완료")
        else:
            st.toast(f"☁️ '{item['name']}' {month}월 납부 상태를 초기화했습니다.")
        return True
    except Exception as e:
        st.error(f"납부내역 시트 반영 실패: {e}")
        return False


def _effective_due_date(year: int, month: int, due_day: int) -> date:
    last_d = calendar.monthrange(year, month)[1]
    return date(year, month, min(max(1, int(due_day)), last_d))


def _tuition_cell_state(item: dict, year: int, month: int, ref_today: date) -> dict:
    """특정 학생·연월의 납부 상태 판정: paid(Y) | excluded(X) | overdue(미납) | due_today | upcoming | no_date"""
    st_val = str((item.get("statuses") or {}).get(str(month), "") or "").strip().upper()
    note = str((item.get("notes") or {}).get(str(month), "") or "").strip()
    due_day = item.get("dueDay")

    due_dt = _effective_due_date(year, month, due_day) if due_day else None
    diff_days = (due_dt - ref_today).days if due_dt else None

    if st_val == "Y":
        code = "paid"
    elif st_val == "X":
        code = "excluded"
    elif due_dt is None:
        code = "no_date"
    elif ref_today > due_dt:
        code = "overdue"
    elif ref_today == due_dt:
        code = "due_today"
    else:
        code = "upcoming"

    return {
        "code": code,
        "status": st_val,
        "note": note,
        "dueDate": due_dt,
        "diffDays": diff_days,  # >0 예정 D-n, 0 당일, <0 경과 D+n
    }


def _collect_overdue_tuition(bundle: dict, ref_today: date) -> list[dict]:
    """현재월 미납 전체 + 기존 재원생(이전 Y 이력 존재)의 직전·과거월 누락 미납 수집"""
    if not bundle or not bundle.get("exists"):
        return []
    year = int(bundle["year"])
    max_month = ref_today.month if year == ref_today.year else (12 if year < ref_today.year else 0)
    if max_month <= 0:
        return []

    overdue = []
    for item in bundle.get("items", []):
        if not item.get("dueDay"):
            continue
        statuses = item.get("statuses") or {}
        first_y_month = None
        for m_i in range(1, 13):
            if str(statuses.get(str(m_i), "") or "").strip().upper() == "Y":
                first_y_month = m_i
                break

        for m in range(1, max_month + 1):
            # 중도 등록 학생의 등록 전 공란 오탐 방지: 현재월은 항상 검사, 과거월은 최초 Y 이후부터 검사
            is_cur_month = (year == ref_today.year and m == ref_today.month)
            if not is_cur_month and (first_y_month is None or m < first_y_month):
                continue
            info = _tuition_cell_state(item, year, m, ref_today)
            if info["code"] == "overdue":
                overdue.append({
                    "year": year,
                    "month": m,
                    "item": item,
                    "info": info,
                    "daysOverdue": abs(info["diffDays"]),
                })
    overdue.sort(key=lambda x: (-x["month"], -x["daysOverdue"], x["item"].get("name", "")))
    return overdue


def _render_tuition_action_buttons(year: int, item: dict, month: int, cur_status: str, cur_note: str, key_prefix: str, show_reset: bool = True):
    """✅ 납입완료(Y) / ⛔ 미납입(X + 사유) / ↩️ 초기화 버튼 묶음"""
    cols = st.columns([1.2, 1.2, 0.8]) if (show_reset and cur_status in ("Y", "X")) else st.columns([1.2, 1.2])

    with cols[0]:
        if st.button(
            "✅ 납입(Y)",
            key=f"{key_prefix}_y_{year}_{month}_{item['rowNum']}",
            disabled=(cur_status == "Y"),
            type="primary" if cur_status != "Y" else "secondary",
            use_container_width=True,
        ):
            if _push_tuition_update(year, item, month, "Y", ""):
                st.rerun()

    with cols[1]:
        with st.popover("⛔ 미납입(X)", use_container_width=True):
            st.caption(f"**{item['name']}** · {month}월 납입 제외(X) 입력")
            with st.form(f"{key_prefix}_xform_{year}_{month}_{item['rowNum']}"):
                reason = st.text_input(
                    "미납입 사유 (선택 · 시트 셀 메모 저장)",
                    value=cur_note if cur_status == "X" else "",
                    placeholder="예: 휴원, 퇴원, 다음달 이월, 선납 등",
                    key=f"{key_prefix}_xnote_{year}_{month}_{item['rowNum']}",
                )
                if st.form_submit_button("⛔ X 시트 자동 입력", type="primary", use_container_width=True):
                    if _push_tuition_update(year, item, month, "X", reason):
                        st.rerun()

    if show_reset and cur_status in ("Y", "X"):
        with cols[2]:
            if st.button("↩️", key=f"{key_prefix}_clr_{year}_{month}_{item['rowNum']}", help="시트 셀 공란으로 되돌리기", use_container_width=True):
                if _push_tuition_update(year, item, month, "", ""):
                    st.rerun()



# ==================== 상품권 교환 일정 헬퍼 ====================
def _safe_v_int(val) -> int:
    try:
        return max(0, int(round(float(val or 0))))
    except Exception:
        return 0


def _fmt_voucher_amt(v: dict) -> str:
    """상품권 교환 건의 신세계/롯데 금액을 읽기 좋은 문자열로 포맷"""
    ssg_min = _safe_v_int(v.get("ssgAmt", 0))
    ssg_max = max(ssg_min, _safe_v_int(v.get("ssgMax", ssg_min)))
    lotte = _safe_v_int(v.get("lotteAmt", 0))

    parts = []
    if ssg_min > 0 or ssg_max > 0:
        if ssg_max > ssg_min:
            parts.append(f"신세계 {ssg_min}–{ssg_max}만")
        else:
            parts.append(f"신세계 {ssg_min}만")
    if lotte > 0:
        parts.append(f"롯데 {lotte}만")
    return " + ".join(parts) if parts else "금액 미정"


def _fmt_range_man(lo: int, hi: int) -> str:
    if hi > lo:
        return f"{lo:,}–{hi:,}만원"
    return f"{lo:,}만원"


def _calc_voucher_totals(v_list: list[dict]) -> dict:
    """상품권 목록의 전체/미완료/완료 기준 신세계·롯데 합계 계산"""
    active = [v for v in v_list if v.get("status") != "취소"]
    done = [v for v in active if v.get("status") == "교환완료"]
    pending = [v for v in active if v.get("status") != "교환완료"]

    def _sum_group(grp):
        s_min = sum(_safe_v_int(x.get("ssgAmt", 0)) for x in grp)
        s_max = sum(max(_safe_v_int(x.get("ssgAmt", 0)), _safe_v_int(x.get("ssgMax", 0))) for x in grp)
        l_tot = sum(_safe_v_int(x.get("lotteAmt", 0)) for x in grp)
        return {
            "count": len(grp),
            "ssgMin": s_min,
            "ssgMax": s_max,
            "lotte": l_tot,
            "totalMin": s_min + l_tot,
            "totalMax": s_max + l_tot,
        }

    return {
        "all": _sum_group(active),
        "pending": _sum_group(pending),
        "done": _sum_group(done),
    }


def _voucher_default_month(vouchers: list[dict], today_d: date) -> str:
    """현재월에 상품권 건이 있으면 현재월, 없으면 미완료 건이 있는 가장 가까운 다가오는 월 반환"""
    cur_ym = today_d.strftime("%Y-%m")
    months_with_pending = sorted({
        str(v.get("month") or str(v.get("date", ""))[:7])
        for v in vouchers
        if v.get("status") not in ("교환완료", "취소") and (v.get("month") or v.get("date"))
    })
    if cur_ym in months_with_pending:
        return cur_ym
    upcoming = [m for m in months_with_pending if m >= cur_ym]
    if upcoming:
        return upcoming[0]
    if months_with_pending:
        return months_with_pending[-1]
    return cur_ym


def _next_ym_str(ym: str) -> str:
    try:
        y, m = [int(x) for x in ym.split("-")[:2]]
        if m == 12:
            return f"{y + 1:04d}-01"
        return f"{y:04d}-{m + 1:02d}"
    except Exception:
        return _now_kst().strftime("%Y-%m")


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


def _normalize_time_str(raw: str, default: str = "", allow_24: bool = False) -> str:
    """'0430', '430', '1030', '9', '4:30', '04.30', '4시30분' 등을 'HH:MM'으로 자동 변환."""
    s = str(raw or "").strip()
    if not s:
        return default
    m = re.fullmatch(r"(\d{1,2})\s*(?:[:.\-시\s]+)\s*(\d{1,2})?\s*분?", s)
    if m:
        hh = int(m.group(1))
        mm = int(m.group(2)) if m.group(2) is not None else 0
    else:
        if not re.fullmatch(r"\d{1,4}", s):
            return default
        if len(s) <= 2:
            hh, mm = int(s), 0
        elif len(s) == 3:
            hh, mm = int(s[0]), int(s[1:])
        else:
            hh, mm = int(s[:2]), int(s[2:])
    if hh == 24 and mm == 0:
        return "24:00" if allow_24 else "00:00"
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return default
    return f"{hh:02d}:{mm:02d}"


def _calc_gemini_status(gemini_cfg: dict):
    now = _now_kst()
    try:
        ad = gemini_cfg.get("anchorDate", _today_str())
        at = _normalize_time_str(gemini_cfg.get("anchorTime", "09:00"), default="09:00", allow_24=False)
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



# ==================== 시드·금융 반복 일정 · 요약 · 중복방지 병합 헬퍼 ====================
def _fmt_man_krw(val: int | float) -> str:
    """원 단위 금액을 한국어 만원 표기로 깔끔하게 포맷."""
    n = int(round(float(val or 0)))
    if n <= 0:
        return ""
    if n % 10000 == 0:
        man = n // 10000
        return f"{man:,}만 원"
    if n >= 10000:
        man_f = n / 10000.0
        return f"{man_f:,.1f}만 원"
    return f"{n:,}원"


def _parse_iso_safe(s: str | None) -> date | None:
    raw = str(s or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except Exception:
        return None


def _fin_repeat_type(ev: dict) -> str:
    rep = str(ev.get("repeat") or "none").strip()
    return rep if rep in FIN_REPEAT_LABELS else "none"


def _fin_period_key(ev: dict, occ_d: date) -> str:
    rep = _fin_repeat_type(ev)
    if rep == "yearly":
        return f"{occ_d.year:04d}"
    if rep in ("monthly", "quarterly_eom"):
        return occ_d.strftime("%Y-%m")
    return occ_d.isoformat()


def _fin_is_done_for_period(ev: dict, period_key: str) -> bool:
    if _fin_repeat_type(ev) == "none":
        return bool(ev.get("done", False))
    return period_key in (ev.get("completedPeriods") or [])


def _fin_amount_text_for_date(ev: dict, occ_d: date | None = None) -> str:
    rep = _fin_repeat_type(ev)
    if rep == "quarterly_eom" and occ_d is not None:
        q_map = ev.get("quarterlyAmounts")
        if isinstance(q_map, dict):
            q_amt = q_map.get(str(occ_d.month)) or q_map.get(occ_d.month)
            if q_amt:
                return _fmt_man_krw(q_amt)
    txt = str(ev.get("amountText") or "").strip()
    if txt:
        return txt
    krw = int(round(float(ev.get("amountKrw") or 0)))
    if krw > 0:
        return _fmt_man_krw(krw)
    usd = float(ev.get("amountUsd") or 0)
    if usd > 0:
        return f"${usd:,.2f}".rstrip("0").rstrip(".")
    return ""


def _fin_matches_date(ev: dict, d: date) -> tuple[bool, str, str]:
    """특정 날짜 d에 금융 일정 ev가 해당하는지 판정 -> (일치여부, period_key, 금액표시)."""
    rep = _fin_repeat_type(ev)
    ds = d.isoformat()
    if rep == "none":
        if str(ev.get("date") or "") == ds:
            return True, ds, _fin_amount_text_for_date(ev, d)
        return False, "", ""

    start_d = _parse_iso_safe(ev.get("startDate") or ev.get("date"))
    end_d = _parse_iso_safe(ev.get("endDate"))
    if start_d and d < start_d:
        return False, "", ""
    if end_d and d > end_d:
        return False, "", ""

    last_day = calendar.monthrange(d.year, d.month)[1]
    if rep == "yearly":
        r_m = int(ev.get("repeatMonth") or (start_d.month if start_d else 1))
        r_d = int(ev.get("repeatDay") or (start_d.day if start_d else 1))
        if d.month == r_m and d.day == min(max(1, r_d), last_day):
            return True, _fin_period_key(ev, d), _fin_amount_text_for_date(ev, d)
        return False, "", ""

    if rep == "monthly":
        r_d = int(ev.get("repeatDay") or (start_d.day if start_d else 1))
        if d.day == min(max(1, r_d), last_day):
            return True, _fin_period_key(ev, d), _fin_amount_text_for_date(ev, d)
        return False, "", ""

    if rep == "quarterly_eom":
        r_ms = ev.get("repeatMonths") or [3, 6, 9, 12]
        r_ms_int = [int(x) for x in r_ms]
        if d.month in r_ms_int and d.day == last_day:
            return True, _fin_period_key(ev, d), _fin_amount_text_for_date(ev, d)
        return False, "", ""

    return False, "", ""


def _calc_finance_occurrence(ev: dict, today_d: date) -> dict:
    """금융 일정(단건·반복 모두)의 현재/다음 예정일, D-Day, 완료 여부, 주기 키 반환."""
    rep = _fin_repeat_type(ev)
    if rep == "none":
        occ_d = _parse_iso_safe(ev.get("date")) or today_d
        diff = (occ_d - today_d).days
        pkey = occ_d.isoformat()
        is_done = bool(ev.get("done", False))
        return {
            "date": occ_d,
            "dateStr": occ_d.isoformat(),
            "diff": diff,
            "ddayLabel": _fmt_dday(diff),
            "isDone": is_done,
            "periodKey": pkey,
            "repeatBadge": "",
            "amountText": _fin_amount_text_for_date(ev, occ_d),
            "isExpired": False,
        }

    start_d = _parse_iso_safe(ev.get("startDate") or ev.get("date")) or today_d
    end_d = _parse_iso_safe(ev.get("endDate"))
    done_periods = set(ev.get("completedPeriods") or [])

    def _make_occ(y: int, m: int, day_val: int) -> date:
        ld = calendar.monthrange(y, m)[1]
        return date(y, m, min(max(1, day_val), ld))

    candidates: list[date] = []
    if rep == "yearly":
        r_m = int(ev.get("repeatMonth") or start_d.month)
        r_d = int(ev.get("repeatDay") or start_d.day)
        y_from = max(start_d.year, today_d.year - 1)
        y_to = min(end_d.year, today_d.year + 3) if end_d else (today_d.year + 3)
        for yy in range(y_from, y_to + 1):
            cd = _make_occ(yy, r_m, r_d)
            if cd >= start_d and (end_d is None or cd <= end_d):
                candidates.append(cd)
        rep_badge = f"🔁 매년 {r_m}/{r_d}"
    elif rep == "monthly":
        r_d = int(ev.get("repeatDay") or start_d.day)
        ym_start = max(start_d.year * 12 + (start_d.month - 1), today_d.year * 12 + (today_d.month - 1))
        ym_end = (end_d.year * 12 + (end_d.month - 1)) if end_d else (ym_start + 12)
        for ym_i in range(ym_start, min(ym_end, ym_start + 18) + 1):
            yy, mm0 = divmod(ym_i, 12)
            cd = _make_occ(yy, mm0 + 1, r_d)
            if cd >= start_d and (end_d is None or cd <= end_d):
                candidates.append(cd)
        span_txt = f" ({start_d.strftime('%Y-%m')}~{end_d.strftime('%Y-%m')})" if end_d else ""
        rep_badge = f"🔁 매월 {r_d}일{span_txt}"
    else:  # quarterly_eom
        r_ms = sorted({int(x) for x in (ev.get("repeatMonths") or [3, 6, 9, 12]) if 1 <= int(x) <= 12})
        y_from = max(start_d.year, today_d.year)
        y_to = min(end_d.year, today_d.year + 2) if end_d else (today_d.year + 2)
        for yy in range(y_from, y_to + 1):
            for mm in r_ms:
                cd = _make_occ(yy, mm, 31)
                if cd >= start_d and (end_d is None or cd <= end_d):
                    candidates.append(cd)
        rep_badge = f"🔁 분기말 ({'·'.join(str(x) for x in r_ms)}월)"

    upcoming = [c for c in candidates if c >= today_d]
    if not upcoming:
        occ_d = end_d or start_d
        diff = (occ_d - today_d).days
        pkey = _fin_period_key(ev, occ_d)
        return {
            "date": occ_d,
            "dateStr": occ_d.isoformat(),
            "diff": diff,
            "ddayLabel": f"종료 ({_fmt_dday(diff)})",
            "isDone": True,
            "periodKey": pkey,
            "repeatBadge": rep_badge,
            "amountText": _fin_amount_text_for_date(ev, occ_d),
            "isExpired": True,
        }

    first_occ = upcoming[0]
    first_pk = _fin_period_key(ev, first_occ)
    if first_pk in done_periods:
        if len(upcoming) >= 2:
            nxt_occ = upcoming[1]
            nxt_diff = (nxt_occ - today_d).days
            return {
                "date": first_occ,
                "dateStr": first_occ.isoformat(),
                "diff": (first_occ - today_d).days,
                "ddayLabel": f"이번 회차 완료 · 다음 {nxt_occ.strftime('%m/%d')} ({_fmt_dday(nxt_diff)})",
                "isDone": True,
                "periodKey": first_pk,
                "repeatBadge": rep_badge,
                "amountText": _fin_amount_text_for_date(ev, first_occ),
                "isExpired": False,
            }
        return {
            "date": first_occ,
            "dateStr": first_occ.isoformat(),
            "diff": (first_occ - today_d).days,
            "ddayLabel": "이번 회차 완료",
            "isDone": True,
            "periodKey": first_pk,
            "repeatBadge": rep_badge,
            "amountText": _fin_amount_text_for_date(ev, first_occ),
            "isExpired": False,
        }

    diff = (first_occ - today_d).days
    return {
        "date": first_occ,
        "dateStr": first_occ.isoformat(),
        "diff": diff,
        "ddayLabel": _fmt_dday(diff),
        "isDone": False,
        "periodKey": first_pk,
        "repeatBadge": rep_badge,
        "amountText": _fin_amount_text_for_date(ev, first_occ),
        "isExpired": False,
    }


def _toggle_finance_done(ev: dict, period_key: str) -> bool:
    """단건/반복 금융 일정의 완료 상태 토글 후 새 상태 반환."""
    if _fin_repeat_type(ev) == "none":
        ev["done"] = not bool(ev.get("done", False))
        return bool(ev["done"])
    cp = list(ev.get("completedPeriods") or [])
    if period_key in cp:
        cp.remove(period_key)
        ev["completedPeriods"] = cp
        return False
    cp.append(period_key)
    ev["completedPeriods"] = cp
    return True


def _summarize_seed_flow(state: dict, today_d: date) -> dict:
    """state['finance']의 시드 일정으로부터 상반기 유입·준비 납입·장기 유입·단기/외화 요약을 동적 계산."""
    fin_list = state.get("finance") or []
    h1_year = 2027 if today_d <= date(2027, 6, 30) else today_d.year
    h1_start = f"{h1_year}-01-01"
    h1_end = f"{h1_year}-06-30"

    h1_by_date: dict[str, list[dict]] = {}
    h1_total_krw = 0
    long_inflow_krw = 0
    long_inflow_items: list[dict] = []
    short_usd_total = 0.0
    short_notes: list[str] = []

    prep_items: list[dict] = []
    seed_count = 0

    for ev in fin_list:
        cat = str(ev.get("category") or "")
        if cat not in ("seed_prep", "seed_inflow"):
            continue
        seed_count += 1
        d_s = str(ev.get("date") or "")
        krw = int(round(float(ev.get("amountKrw") or 0)))
        usd = float(ev.get("amountUsd") or 0)

        if cat == "seed_inflow":
            if h1_start <= d_s <= h1_end and krw > 0:
                h1_total_krw += krw
                h1_by_date.setdefault(d_s, []).append(ev)
            elif d_s > h1_end and krw > 0:
                long_inflow_krw += krw
                long_inflow_items.append(ev)
            elif d_s and d_s < h1_start and krw > 0:
                lbl = ev.get("shortLabel") or ev.get("title", "")
                short_notes.append(f"{d_s[5:]} {lbl} {_fmt_man_krw(krw)}")
            if usd > 0:
                short_usd_total += usd
        elif cat == "seed_prep":
            prep_items.append(ev)

    h1_parts = []
    for ds in sorted(h1_by_date.keys()):
        grp = h1_by_date[ds]
        m_d = f"{int(ds[5:7])}/{int(ds[8:10])}"
        sub_s = " & ".join(
            f"{(x.get('shortLabel') or x.get('title', ''))} 약 {_fmt_man_krw(x.get('amountKrw', 0)).replace(' 원', '')}"
            for x in grp
        )
        if len(grp) >= 2:
            day_sum = sum(int(round(float(x.get("amountKrw") or 0))) for x in grp)
            h1_parts.append(f"{m_d} {sub_s} = 당일 약 {_fmt_man_krw(day_sum).replace(' 원', '')}")
        else:
            h1_parts.append(f"{m_d} {sub_s}")

    has_isa_dep = any(ev.get("summaryGroup") == "isa_deposit" for ev in prep_items)
    prep_summaries = []
    for ev in prep_items:
        sg = str(ev.get("summaryGroup") or "")
        if has_isa_dep and sg in ("isa_standby", "isa_reset"):
            continue
        base_lbl = str(ev.get("summaryLabel") or "").strip()
        if not base_lbl:
            amt_s = _fin_amount_text_for_date(ev)
            base_lbl = f"{ev.get('title', '')} {amt_s}".strip()
        if _fin_repeat_type(ev) == "none" and bool(ev.get("done", False)):
            base_lbl = f"✅ {base_lbl} (완료)"
        prep_summaries.append(base_lbl)

    return {
        "hasSeedData": seed_count > 0,
        "h1Year": h1_year,
        "h1TotalKrw": h1_total_krw,
        "h1Breakdown": " + ".join(h1_parts),
        "prepSummaries": prep_summaries,
        "longInflowKrw": long_inflow_krw,
        "longInflowCount": len(long_inflow_items),
        "shortUsdTotal": short_usd_total,
        "shortNotes": short_notes,
    }


def _apply_seed_patch(state: dict, patch: dict) -> dict:
    """시드 일정 JSON 패치를 기존 D-Day·금융 일정에 중복 없이 안전하게 병합."""
    if not isinstance(patch, dict):
        raise ValueError("올바른 JSON 객체 형식이 아닙니다.")

    removed_personal = 0
    rm_rules = patch.get("removePersonalRules") or []
    if rm_rules and isinstance(state.get("personal"), list):
        kept_p = []
        for ev in state["personal"]:
            ev_id = str(ev.get("id") or "")
            ev_title = str(ev.get("title") or "").lower()
            matched_rm = False
            for r in rm_rules:
                if not isinstance(r, dict):
                    continue
                if r.get("id") and ev_id == str(r["id"]):
                    matched_rm = True
                    break
                all_kws = r.get("titleContainsAll") or []
                if all_kws and all(str(kw).lower() in ev_title for kw in all_kws):
                    matched_rm = True
                    break
            if matched_rm:
                removed_personal += 1
            else:
                kept_p.append(ev)
        state["personal"] = kept_p

    fin_list = list(state.get("finance") or [])
    added_cnt = 0
    updated_cnt = 0

    def _matches_fin_rule(existing: dict, rule: dict) -> bool:
        r_date = str(rule.get("date") or "").strip()
        if r_date and str(existing.get("date") or "") != r_date:
            return False
        ex_title = str(existing.get("title") or "").lower()
        all_kws = rule.get("titleContainsAll") or []
        if all_kws and not all(str(kw).lower() in ex_title for kw in all_kws):
            return False
        any_kws = rule.get("titleContainsAny") or []
        if any_kws and not any(str(kw).lower() in ex_title for kw in any_kws):
            return False
        return bool(r_date or all_kws or any_kws)

    for raw_item in patch.get("financeUpserts") or []:
        if not isinstance(raw_item, dict) or not str(raw_item.get("title") or "").strip():
            continue
        item_clean = {k: copy.deepcopy(v) for k, v in raw_item.items() if k != "matchRules"}
        target_id = str(item_clean.get("id") or "")
        match_rules = raw_item.get("matchRules") or []

        hit_idx = -1
        for idx, ex in enumerate(fin_list):
            if target_id and str(ex.get("id") or "") == target_id:
                hit_idx = idx
                break
        if hit_idx == -1 and match_rules:
            for idx, ex in enumerate(fin_list):
                if any(_matches_fin_rule(ex, r) for r in match_rules if isinstance(r, dict)):
                    hit_idx = idx
                    break

        if hit_idx != -1:
            ex = fin_list[hit_idx]
            preserved_done = bool(ex.get("done", False))
            preserved_cp = list(ex.get("completedPeriods") or [])
            merged_ev = copy.deepcopy(ex)
            merged_ev.update(item_clean)
            merged_ev["done"] = preserved_done
            if preserved_cp:
                merged_ev["completedPeriods"] = preserved_cp
            fin_list[hit_idx] = merged_ev
            updated_cnt += 1
        else:
            item_clean.setdefault("done", False)
            fin_list.append(item_clean)
            added_cnt += 1

    state["finance"] = fin_list
    return {
        "removedPersonal": removed_personal,
        "addedFinance": added_cnt,
        "updatedFinance": updated_cnt,
    }


# ==================== 완료 항목 일괄 삭제 헬퍼 ====================
def _purge_completed_dday(state: dict) -> int:
    """완료된 일회성·기간 D-Day만 삭제 (매월 반복 일정은 자동 보호)."""
    orig = state.get("personal") or []
    kept = [
        ev for ev in orig
        if ev.get("type", "single") == "monthly" or not bool(ev.get("done", False))
    ]
    removed = len(orig) - len(kept)
    state["personal"] = kept
    return removed


def _purge_completed_vouchers(state: dict, target_ym: str | None = None) -> int:
    """교환완료·취소 상태의 상품권 일정을 일괄 삭제 (target_ym 지정 시 해당 월만)."""
    orig = state.get("vouchers") or []
    kept = []
    for v in orig:
        is_done = v.get("status") in ("교환완료", "취소")
        v_ym = str(v.get("month") or str(v.get("date", ""))[:7]).strip()
        if is_done and (target_ym is None or v_ym == target_ym):
            continue
        kept.append(v)
    removed = len(orig) - len(kept)
    state["vouchers"] = kept
    return removed


def _purge_completed_finance(state: dict, today_d: date, mode: str = "both") -> int:
    """금융 일정 일괄 삭제 (반복 시드 일정은 자동 보호): mode='done' | 'past' | 'both'."""
    orig = state.get("finance") or []
    today_s = today_d.isoformat()
    kept = []
    for ev in orig:
        if _fin_repeat_type(ev) != "none":
            kept.append(ev)
            continue
        is_done = bool(ev.get("done", False))
        d_s = str(ev.get("date") or "")
        is_past = bool(d_s and d_s < today_s)
        drop = (
            (mode == "done" and is_done)
            or (mode == "past" and is_past)
            or (mode == "both" and (is_done or is_past))
        )
        if not drop:
            kept.append(ev)
    removed = len(orig) - len(kept)
    state["finance"] = kept
    return removed


def _get_events_on_date(
    state: dict,
    d: date,
    inc_p: bool = True,
    inc_f: bool = True,
    inc_mk: bool = True,
    hide_vol: bool = False,
    last3_only: bool = True,
    tuition_bundle: dict | None = None,
    inc_tuition: bool = False,
    ref_today: date | None = None,
    include_excluded_tuition: bool = False,
    inc_voucher: bool = True,
) -> list[dict]:
    """특정 날짜 d에 표시될 일정(개인·금융·보강·결석·원비납부)을 수집"""
    ds = d.isoformat()
    ym = d.strftime("%Y-%m")
    today_ref = ref_today or _now_kst().date()
    out = []

    if inc_tuition and tuition_bundle and tuition_bundle.get("exists") and int(tuition_bundle.get("year", 0)) == d.year:
        for item in tuition_bundle.get("items", []):
            dd = item.get("dueDay")
            if not dd:
                continue
            eff_d = _effective_due_date(d.year, d.month, dd)
            if eff_d != d:
                continue
            info = _tuition_cell_state(item, d.year, d.month, today_ref)
            code = info["code"]
            if code == "excluded" and not include_excluded_tuition:
                continue
            amt_txt = f" {int(item.get('amount', 0)):,}원" if item.get("amount") else ""
            grade_txt = f"[{item.get('grade')}] " if item.get("grade") else ""
            if code == "overdue":
                out.append({
                    "kind": "tuition_overdue",
                    "label": f"🚨 미납 {item['name']}",
                    "detail": f"{grade_txt}원비{amt_txt} · {d.month}월 {dd}일 ({abs(info['diffDays'])}일 경과)",
                    "done": False,
                    "tuitionItem": item,
                    "tuitionInfo": info,
                })
            elif code == "paid":
                out.append({
                    "kind": "tuition_paid",
                    "label": f"✅ 원비 {item['name']}",
                    "detail": f"{grade_txt}원비{amt_txt} · 납입완료(Y)",
                    "done": True,
                    "tuitionItem": item,
                    "tuitionInfo": info,
                })
            elif code == "excluded":
                note_s = f" ({info['note']})" if info["note"] else ""
                out.append({
                    "kind": "tuition_excluded",
                    "label": f"⛔ 제외 {item['name']}",
                    "detail": f"{grade_txt}원비 납입제외(X){note_s}",
                    "done": True,
                    "tuitionItem": item,
                    "tuitionInfo": info,
                })
            else:
                tag_lbl = "💰 오늘원비" if code == "due_today" else "💰 원비"
                out.append({
                    "kind": "tuition_due",
                    "label": f"{tag_lbl} {item['name']}",
                    "detail": f"{grade_txt}원비{amt_txt} · 매월 {dd}일 납부 예정",
                    "done": False,
                    "tuitionItem": item,
                    "tuitionInfo": info,
                })

    if inc_voucher:
        for v in state.get("vouchers", []):
            if v.get("status") == "취소":
                continue
            v_date = str(v.get("date") or "")
            if v_date == ds:
                is_done = (v.get("status") == "교환완료")
                amt_s = _fmt_voucher_amt(v)
                t_s = f" {v['time']}" if v.get("time") else ""
                st_s = v.get("status", "예정")
                memo_s = f" · {v['memo']}" if v.get("memo") else ""
                ch_s = f"[{v['channel']}] " if v.get("channel") else ""
                out.append({
                    "kind": "voucher_done" if is_done else "voucher",
                    "label": f"{'✅' if is_done else '🎫'} {v.get('partner', '')} {amt_s}",
                    "detail": f"{ch_s}{st_s}{t_s}{memo_s}",
                    "done": is_done,
                    "voucher": v,
                })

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
                mk_d = str(ab.get("makeupDate") or "").strip()
                mk_t = str(ab.get("makeupTime") or "").strip()
                note_s = f" · {ab['note']}" if str(ab.get("note") or "").strip() else ""
                if mk_d:
                    ab_det = f"→ {mk_d[5:]} {mk_t} 보강 예정{note_s}".strip()
                else:
                    ab_det = f"보강 없음{note_s}"
                out.append({
                    "kind": "absence",
                    "label": f"🚫 결석 {ab.get('student', '')}",
                    "detail": ab_det,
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
            matched, pkey, amt_txt = _fin_matches_date(ev, d)
            if matched:
                emoji = FIN_EMOJI.get(cat, "📈")
                amt_suffix = f" ({amt_txt})" if amt_txt else ""
                is_f_done = _fin_is_done_for_period(ev, pkey)
                out.append({
                    "kind": f"fin_{cat}",
                    "label": f"{emoji} {ev.get('title', '')}{amt_suffix}",
                    "detail": f"{FIN_CATS.get(cat, '금융')} · {ev.get('memo', '')}".strip(" ·"),
                    "done": is_f_done,
                    "ev": ev,
                    "finPeriodKey": pkey,
                })

    # 월간 달력 우선순위 정렬: 미납 · 시드 유입/준비 일정이 1/1 상품권 다건 등에서도 최상단에 표시
    kind_prio = {
        "tuition_overdue": 0,
        "fin_seed_inflow": 1,
        "fin_seed_prep": 2,
        "fin_maturity": 3,
        "fin_rebalance": 4,
        "fin_holiday": 5,
        "tuition_due": 6,
        "makeup": 7,
        "absence": 8,
        "personal": 9,
        "voucher": 10,
        "fin_volatility": 11,
        "tuition_paid": 12,
        "voucher_done": 13,
        "tuition_excluded": 14,
    }
    out.sort(key=lambda item: (1 if item.get("done") else 0, kind_prio.get(item.get("kind", ""), 20)))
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
    tuition_bundle: dict | None = None,
    inc_tuition: bool = True,
    inc_voucher: bool = True,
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
    .mcal-cell { min-height: 106px; padding: 6px; border-right: 1px solid #f1f5f9; border-bottom: 1px solid #f1f5f9; background: #ffffff; display: flex; flex-direction: column; gap: 3px; }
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
    .tag-fin_seed_inflow { background: #ccfbf1; color: #115e59; border-left: 3px solid #0d9488; font-weight: 700; }
    .tag-fin_seed_prep { background: #dbeafe; color: #1e40af; border-left: 3px solid #2563eb; font-weight: 700; }
    .tag-fin_rebalance { background: #ecfdf5; color: #065f46; border-left: 3px solid #10b981; }
    .tag-fin_maturity { background: #fffbeb; color: #92400e; border-left: 3px solid #f59e0b; }
    .tag-fin_volatility { background: #fff1f2; color: #9f1239; border-left: 3px solid #f43f5e; }
    .tag-fin_holiday { background: #f1f5f9; color: #334155; border-left: 3px solid #64748b; }
    .tag-makeup { background: #e0f2fe; color: #0369a1; border-left: 3px solid #0284c7; }
    .tag-absence { background: #fef2f2; color: #b91c1c; border-left: 3px solid #ef4444; }
    .tag-tuition_overdue { background: #fee2e2; color: #991b1b; border-left: 3px solid #dc2626; font-weight: 700; }
    .tag-tuition_due { background: #fef3c7; color: #92400e; border-left: 3px solid #d97706; }
    .tag-tuition_paid { background: #dcfce7; color: #166534; border-left: 3px solid #16a34a; }
    .tag-tuition_excluded { background: #f1f5f9; color: #64748b; border-left: 3px solid #94a3b8; }
    .tag-voucher { background: #f3e8ff; color: #6b21a8; border-left: 3px solid #9333ea; }
    .tag-voucher_done { background: #f0fdf4; color: #166534; border-left: 3px solid #22c55e; }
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

        evs = _get_events_on_date(
            state, d, inc_p, inc_f, inc_mk, hide_vol, last3_only,
            tuition_bundle=tuition_bundle,
            inc_tuition=inc_tuition,
            ref_today=today_d,
            include_excluded_tuition=False,
            inc_voucher=inc_voucher,
        )
        if not is_other and evs:
            event_dates_in_month.append(d)

        js_dow = PY_TO_JS_DOW[d.weekday()]
        acad_b = state.get("academy", {}).get(js_dow, [])
        acad_hint = f"{acad_b[0]['start']}~" if acad_b else ""

        tags_html = []
        for item in evs[:5]:
            kind = item["kind"]
            done_cls = " done" if item.get("done") else ""
            safe_lbl = html.escape(item["label"])
            tags_html.append(f'<div class="mcal-tag tag-{kind}{done_cls}" title="{safe_lbl}">{safe_lbl}</div>')
        if len(evs) > 5:
            tags_html.append(f'<div class="mcal-more">+{len(evs) - 5}개 더보기</div>')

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


def _cb_set_today(target_d: date, toast_msg: str | None = None, switch_today: bool = False):
    st.session_state["cal_sel_date"] = target_d
    if switch_today:
        st.session_state["cal_active_tab"] = "today"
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



# ==================== 학원 시간 자동 감지 & 매일 시간표 헬퍼 ====================
def _hhmm_to_min(hhmm: str) -> int | None:
    norm = _normalize_time_str(hhmm, default="", allow_24=True)
    if not norm:
        return None
    h, m = map(int, norm.split(":"))
    return h * 60 + m


def _min_to_hhmm(total_min: int) -> str:
    m_clamped = max(0, min(24 * 60, int(total_min)))
    h, m = divmod(m_clamped, 60)
    return f"{h:02d}:{m:02d}"


def _build_merged_daily_timeline(
    state: dict,
    sel_d: date,
    sel_str: str,
    js_dow: str,
    today_d: date,
) -> list[dict]:
    """평상시 매일 시간표 + 해당 요일 학원 출근/수업 + 당일 보강 + 제미나이 초기화 시각을 시간순으로 통합"""
    entries = []
    prep_min = int(state.get("academyPrepMin", 30))

    # 1) 사용자 매일 시간표 블록
    for idx, b in enumerate(state.get("dailyTimetable") or []):
        s_str = str(b.get("start", "")).strip()
        e_str = str(b.get("end", "")).strip()
        sm = _hhmm_to_min(s_str)
        em = _hhmm_to_min(e_str)
        if sm is None:
            continue
        if em is None or em < sm:
            em = sm + 30
            e_str = _min_to_hhmm(em)
        entries.append({
            "kind": "routine",
            "id": str(b.get("id") or f"dt-{idx}"),
            "start": _min_to_hhmm(sm),
            "end": _min_to_hhmm(em),
            "startMin": sm,
            "endMin": em,
            "title": str(b.get("title", "")).strip(),
            "cat": str(b.get("cat", "루틴")).strip() or "루틴",
            "memo": str(b.get("memo", "")).strip(),
        })

    # 2) 해당 요일 학원 출근 준비(30분 전) & 수업 블록 자동 연동
    acad_blocks = sorted(
        state.get("academy", {}).get(js_dow, []),
        key=lambda x: _hhmm_to_min(x.get("start", "")) or 9999,
    )
    if acad_blocks:
        first_sm = _hhmm_to_min(acad_blocks[0].get("start", ""))
        if first_sm is not None and prep_min > 0:
            prep_sm = max(0, first_sm - prep_min)
            entries.append({
                "kind": "academy_prep",
                "id": f"acad-prep-{js_dow}",
                "start": _min_to_hhmm(prep_sm),
                "end": _min_to_hhmm(first_sm),
                "startMin": prep_sm,
                "endMin": first_sm,
                "title": f"학원 출근 · 프린트 준비 ({prep_min}분 전)",
                "cat": "학원",
                "memo": "자동 연동 (원장 앱 시간표 기준)",
            })
        for a_idx, ab in enumerate(acad_blocks):
            sm = _hhmm_to_min(ab.get("start", ""))
            em = _hhmm_to_min(ab.get("end", ""))
            if sm is not None and em is not None:
                entries.append({
                    "kind": "academy",
                    "id": f"acad-{js_dow}-{a_idx}",
                    "start": _min_to_hhmm(sm),
                    "end": _min_to_hhmm(em),
                    "startMin": sm,
                    "endMin": em,
                    "title": "학원 수업",
                    "cat": "학원",
                    "memo": f"{DAY_KO[sel_d.weekday()]}요일 정규 수업 (자동 연동)",
                })

    # 3) 당일 보강 일정
    absences = state.get("absences") or {}
    for ab_k, ab in absences.items():
        if ab.get("makeupDate") == sel_str:
            sm = _hhmm_to_min(ab.get("makeupTime", ""))
            if sm is not None:
                em = min(24 * 60, sm + 60)
                entries.append({
                    "kind": "makeup",
                    "id": f"mk-{ab_k}",
                    "start": _min_to_hhmm(sm),
                    "end": _min_to_hhmm(em),
                    "startMin": sm,
                    "endMin": em,
                    "title": f"보강: {ab.get('student', '')}",
                    "cat": "보강",
                    "memo": f"원일정 {ab.get('origDate', '')[5:]} {ab.get('origTime', '')}",
                })

    # 4) 오늘인 경우 다음 제미나이 5시간 초기화 시각 마커
    if sel_d == today_d:
        _, cur_e, _, _ = _calc_gemini_status(state.get("gemini", {}))
        if cur_e.date() == today_d:
            gm = cur_e.hour * 60 + cur_e.minute
            entries.append({
                "kind": "gemini",
                "id": "gem-next",
                "start": cur_e.strftime("%H:%M"),
                "end": cur_e.strftime("%H:%M"),
                "startMin": gm,
                "endMin": gm,
                "title": "제미나이 5시간 한도 초기화",
                "cat": "AI",
                "memo": "토큰 초기화 시각 (자동 연동)",
            })

    kind_order = {"gemini": 0, "academy_prep": 1, "academy": 2, "makeup": 3, "routine": 4}
    entries.sort(key=lambda x: (x["startMin"], kind_order.get(x["kind"], 9)))
    return entries


def _render_daily_timetable_card(
    state: dict,
    sel_d: date,
    sel_str: str,
    js_dow: str,
    today_d: date,
    now_dt: datetime,
    wver: int,
    is_top: bool = True,
):
    """평상시 매일 시간표 (자동 학원·보강·제미나이 통합 타임라인 + 일일 체크 + 빠른 편집)"""
    timeline = _build_merged_daily_timeline(state, sel_d, sel_str, js_dow, today_d)
    r_checks = state.setdefault("routineChecks", {}).setdefault(sel_str, {})
    routine_entries = [e for e in timeline if e["kind"] == "routine"]
    done_cnt = sum(1 for e in routine_entries if r_checks.get(e["id"]))
    tot_cnt = len(routine_entries)
    now_m = now_dt.hour * 60 + now_dt.minute
    is_today = (sel_d == today_d)

    # 현재 진행 중 또는 다음 예정 블록 찾기
    active_entry = None
    next_entry = None
    if is_today:
        for e in timeline:
            if e["kind"] == "gemini":
                continue
            if e["startMin"] <= now_m < e["endMin"]:
                active_entry = e
                break
        if active_entry is None:
            for e in timeline:
                if e["startMin"] > now_m:
                    next_entry = e
                    break

    with st.container(border=True):
        th1, th2, th3 = st.columns([4.6, 1.3, 1.3])
        th1.markdown(
            f"**🗓️ 매일 시간표 ({DAY_KO[sel_d.weekday()]}요일 · 루틴 {done_cnt}/{tot_cnt} 완료)**"
        )

        # 빠른 추가 팝오버
        with th2.popover("➕ 블록 추가", use_container_width=True):
            with st.form(f"quick_add_dt_{sel_str}_{wver}", clear_on_submit=True):
                qa1, qa2 = st.columns(2)
                n_start = qa1.text_input("시작 (예: 1000)", value="10:00")
                n_end = qa2.text_input("종료 (예: 1130)", value="11:30")
                n_title = st.text_input("할 일 / 일정명", placeholder="예: 블로그 글 작성, 운동 루틴")
                n_cat = st.selectbox("분류", ROUTINE_CATS, index=0)
                n_memo = st.text_input("메모 (선택)")
                if st.form_submit_button("💾 시간표에 추가", type="primary", use_container_width=True):
                    if _hhmm_to_min(n_start) is None or _hhmm_to_min(n_end) is None:
                        st.error("시간 형식을 확인해 주세요. (예: 0930, 930, 09:30)")
                    elif not n_title.strip():
                        st.error("일정명을 입력해 주세요.")
                    else:
                        state.setdefault("dailyTimetable", []).append({
                            "id": f"dt-{int(time.time()*1000)}",
                            "start": _min_to_hhmm(_hhmm_to_min(n_start)),
                            "end": _min_to_hhmm(_hhmm_to_min(n_end)),
                            "title": n_title.strip(),
                            "cat": n_cat,
                            "memo": n_memo.strip(),
                        })
                        _bump_widget_ver()
                        _save_state(state, f"매일 시간표에 '{n_title.strip()}'을(를) 추가했습니다.")
                        st.rerun()

        if tot_cnt > 0 and th3.button("체크 초기화", key=f"rst_dt_{sel_str}_{int(is_top)}", use_container_width=True):
            state["routineChecks"][sel_str] = {}
            _bump_widget_ver()
            _save_state(state, "오늘 매일 시간표 체크를 초기화했습니다.")
            st.rerun()

        if is_today:
            if active_entry:
                st.info(
                    f"▶ **지금 시간대 ({active_entry['start']}–{active_entry['end']}):** "
                    f"**{active_entry['title']}**"
                )
            elif next_entry:
                wait_m = next_entry["startMin"] - now_m
                wh, wm = divmod(wait_m, 60)
                wait_txt = f"{wh}시간 {wm}분 후" if wh > 0 else f"{wm}분 후"
                st.caption(
                    f"⏭️ 다음 예정 ({wait_txt} · {next_entry['start']}): **{next_entry['title']}**"
                )

        if not timeline:
            st.caption("등록된 매일 시간표가 없습니다. 우측 상단 [➕ 블록 추가] 또는 [⚙️ 시간표·데이터 관리]에서 설정해 주세요.")
            return

        changed_rt = False
        for idx_e, e in enumerate(timeline):
            kind = e["kind"]
            is_active = bool(is_today and kind != "gemini" and e["startMin"] <= now_m < e["endMin"])
            is_past = bool(is_today and e["endMin"] <= now_m)
            now_tag = " &nbsp; `▶ 진행중`" if is_active else ""

            if kind == "routine":
                cur_v = bool(r_checks.get(e["id"], False))
                emoji = ROUTINE_EMOJI.get(e["cat"], "📌")
                c_chk, c_meta = st.columns([4.4, 1.6])
                lbl_txt = f"{e['start']}–{e['end']}  {emoji} [{e['cat']}] {e['title']}"
                nv = c_chk.checkbox(
                    lbl_txt,
                    value=cur_v,
                    key=f"dt_chk_{sel_str}_{e['id']}_{int(is_top)}_{wver}",
                )
                if nv != cur_v:
                    r_checks[e["id"]] = nv
                    changed_rt = True
                meta_parts = []
                if is_active:
                    meta_parts.append("▶ 진행중")
                elif cur_v:
                    meta_parts.append("✅ 완료")
                elif is_past:
                    meta_parts.append("경과")
                if e["memo"]:
                    meta_parts.append(e["memo"])
                c_meta.caption(" · ".join(meta_parts) if meta_parts else "")
            elif kind == "academy_prep":
                st.markdown(
                    f"&nbsp;&nbsp;🏫 **`{e['start']}–{e['end']}`** &nbsp; **{e['title']}**{now_tag} &nbsp; "
                    f"<span style='color:#64748b;font-size:12px'>{html.escape(e['memo'])}</span>",
                    unsafe_allow_html=True,
                )
            elif kind == "academy":
                st.markdown(
                    f"&nbsp;&nbsp;🏫 **`{e['start']}–{e['end']}`** &nbsp; **{e['title']}**{now_tag} &nbsp; "
                    f"<span style='color:#64748b;font-size:12px'>{html.escape(e['memo'])}</span>",
                    unsafe_allow_html=True,
                )
            elif kind == "makeup":
                st.markdown(
                    f"&nbsp;&nbsp;🔁 **`{e['start']}`** &nbsp; **{e['title']}**{now_tag} &nbsp; "
                    f"<span style='color:#0369a1;font-size:12px'>{html.escape(e['memo'])}</span>",
                    unsafe_allow_html=True,
                )
            elif kind == "gemini":
                st.markdown(
                    f"&nbsp;&nbsp;⚡ **`{e['start']}`** &nbsp; {e['title']} &nbsp; "
                    f"<span style='color:#64748b;font-size:12px'>{html.escape(e['memo'])}</span>",
                    unsafe_allow_html=True,
                )

        if changed_rt:
            _save_state(state, "매일 시간표 완료 체크가 저장되었습니다.", background=True)
            st.rerun()

        st.caption("💡 매일 시간표 전체 수정·삭제는 **[⚙️ 시간표·데이터 관리]** 탭에서 표로 한 번에 편집할 수 있습니다.")



def render():
    now = _now_kst()
    today_d = now.date()
    adj_years = [today_d.year + 1] if today_d.month == 12 else ([today_d.year - 1] if today_d.month == 1 else [])
    _ensure_calendar_loaded(today_d.year, force=False, extra_years=adj_years)
    state = _load_state()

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

    cur_tuition = _load_tuition(today_d.year)
    overdue_list = _collect_overdue_tuition(cur_tuition, today_d)
    if today_d.month == 1:
        prev_tuition = _load_tuition(today_d.year - 1)
        prev_dec_ov = [x for x in _collect_overdue_tuition(prev_tuition, today_d) if x["month"] == 12]
        overdue_list = overdue_list + prev_dec_ov

    h1, h2 = st.columns([6, 1.5])
    with h1:
        st.subheader("📅 나의 D-Day & 학원·금융 캘린더")
    with h2:
        if st.button("🔄 시트 새로고침", key="cal_refresh", use_container_width=True):
            st.session_state["cal_tuition_cache"] = {}
            _ensure_calendar_loaded(today_d.year, force=True, extra_years=adj_years)
            st.rerun()

    if cur_tuition.get("needsAppsScriptUpdate"):
        st.warning(
            "⚙️ **학원비 납부내역 자동 연동을 위해 Apps Script 업데이트가 필요합니다.** "
            "최신 `apps_script_code.txt`를 구글 Apps Script에 붙여넣고 **[배포 → 배포 관리 → 새 버전으로 배포]**를 완료한 뒤 **[🔄 시트 새로고침]**을 눌러 주세요."
        )

    v_pending_all = [
        v for v in state.get("vouchers", [])
        if v.get("status") not in ("교환완료", "취소")
    ]

    # ★ 고정 라벨 사용: 항목 삭제/완료로 건수가 바뀌어도 st.radio 위젯이 '⏰ 오늘'로 튕기지 않음
    cal_tab_labels = {
        "today": "⏰ 오늘",
        "month": "📆 월간 달력",
        "tuition": "💰 원비 납부",
        "voucher": "🎫 상품권 교환",
        "dday": "⏳ D-Day",
        "fin": "📈 금융",
        "cfg": "⚙️ 시간표·데이터 관리",
    }
    if st.session_state.get("cal_active_tab") not in cal_tab_labels:
        st.session_state["cal_active_tab"] = "today"
    active_cal_tab = st.radio(
        "캘린더 탭",
        list(cal_tab_labels.keys()),
        format_func=lambda k: cal_tab_labels[k],
        horizontal=True,
        label_visibility="collapsed",
        key="cal_active_tab",
    )

    fin_upcoming_cnt = sum(
        1 for ev in state.get("finance", [])
        if not _calc_finance_occurrence(ev, today_d)["isDone"] and _calc_finance_occurrence(ev, today_d)["diff"] >= 0
    )
    status_bits = [
        f"🚨 원비 미납 **{len(overdue_list)}건**" if overdue_list else "💰 원비 미납 0건",
        f"🎫 상품권 예정 **{len(v_pending_all)}건**",
        f"⏳ D-Day **{len(state.get('personal', []))}건**",
        f"📈 금융 예정 **{fin_upcoming_cnt}건**",
    ]
    st.caption(" &nbsp;·&nbsp; ".join(status_bits))

    # ==================== TAB 1: 오늘 ====================
    if active_cal_tab == "today":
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

        acad_blocks = state.get("academy", {}).get(js_dow, [])

        # ★ 1순위 (맨 위): 매일 시간표 (학원 수업·보강은 읽기 전용으로 자동 연동)
        _render_daily_timetable_card(state, sel_d, sel_str, js_dow, today_d, now, wver, is_top=True)

        # 🚨 학원비 미납 즉시 알림 & 원클릭 Y/X 처리 카드
        if overdue_list:
            with st.container(border=True):
                total_ov_amt = sum(int(x["item"].get("amount", 0) or 0) for x in overdue_list)
                amt_summary = f" · 총 {total_ov_amt:,}원" if total_ov_amt > 0 else ""
                ov_sheet_names = ", ".join(dict.fromkeys(f"납부내역({x['year']})" for x in overdue_list))
                st.error(f"🚨 **학원비 미납 알림 ({len(overdue_list)}건{amt_summary})** — 납부일이 지났으나 시트(`{ov_sheet_names}`)에 `Y`가 입력되지 않았습니다.")
                for ov in overdue_list:
                    it = ov["item"]
                    m_num = ov["month"]
                    ov_days = ov["daysOverdue"]
                    info = ov["info"]
                    oc1, oc2 = st.columns([3.8, 2.2])
                    g_lbl = f"[{it['grade']}] " if it.get("grade") else ""
                    a_lbl = f" · {int(it['amount']):,}원" if it.get("amount") else ""
                    ym_lbl = f"{ov['year']}년 {m_num}월" if ov["year"] != today_d.year else f"{m_num}월"
                    oc1.markdown(
                        f"• **{g_lbl}{it['name']}** ({ym_lbl} · 매월 {it['dueDay']}일{a_lbl}) &nbsp; "
                        f"`🚨 미납 {ov_days}일 경과`"
                    )
                    with oc2:
                        _render_tuition_action_buttons(
                            ov["year"], it, m_num, info["status"], info["note"],
                            key_prefix="ov_today", show_reset=False,
                        )

        # 🎫 다가오는 상품권 교환 요약 알림 (미완료 건이 있을 때)
        if v_pending_all:
            focus_ym = _voucher_default_month(state.get("vouchers", []), today_d)
            focus_v = [
                v for v in state.get("vouchers", [])
                if (v.get("month") or str(v.get("date", ""))[:7]) == focus_ym and v.get("status") not in ("교환완료", "취소")
            ]
            if focus_v:
                vt = _calc_voucher_totals(focus_v)["pending"]
                ssg_s = _fmt_range_man(vt["ssgMin"], vt["ssgMax"])
                lot_s = f"{vt['lotte']:,}만원"
                tot_s = _fmt_range_man(vt["totalMin"], vt["totalMax"])
                p_names = ", ".join(f"{v.get('partner', '')}({_fmt_voucher_amt(v)})" for v in focus_v[:5])
                st.info(
                    f"🎫 **{focus_ym} 상품권 교환 예정 {vt['count']}건 (총 {tot_s})** — "
                    f"준비 필요: **신세계 {ssg_s}** · **롯데 {lot_s}**  \n"
                    f"대상: {p_names} *(상세·완료 체크는 [🎫 상품권 교환] 탭에서 관리)*"
                )

        col_l, col_r = st.columns(2)

        # 좌측: 제미나이 5시간 초기화 + 학원 시간
        with col_l:
            with st.container(border=True):
                st.markdown("**🤖 제미나이 한도 초기화 (5시간 주기)**")
                cur_s, cur_e, rem_m, pct = _calc_gemini_status(state.get("gemini", {}))
                acad_txt = ", ".join(f"{b['start']}–{b['end']}" for b in acad_blocks) if acad_blocks else "휴강"
                st.info(f"🏫 **{DAY_KO[sel_d.weekday()]}요일 학원:** {acad_txt}")

                rh, rm = divmod(rem_m, 60)
                st.metric(
                    label=f"다음 초기화 시각 ({cur_s.strftime('%H:%M')}–{cur_e.strftime('%H:%M')})",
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
                    new_gt = st.text_input("기준 시각 (예: 0900)", value=state["gemini"].get("anchorTime", "09:00"), key=f"gem_t_in_{wver}")
                    if st.button("적용", key="gem_apply"):
                        norm_gt = _normalize_time_str(new_gt, allow_24=False)
                        if not norm_gt:
                            st.error("기준 시각 형식을 확인해 주세요. (예: 0900, 930, 09:00)")
                        else:
                            state["gemini"] = {"anchorDate": new_gd.isoformat(), "anchorTime": norm_gt}
                            _bump_widget_ver()
                            _save_state(state, "제미나이 기준 시각을 변경했습니다.")
                            st.rerun()

        # 우측: 이날의 주요 일정 (보강 예정 + 이날 원비 납부일 + 상품권 포함)
        with col_r:
            with st.container(border=True):
                st.markdown("**📌 이날의 주요 일정**")
                absences = state.setdefault("absences", {})
                makeups_today = [
                    (k, ab) for k, ab in absences.items()
                    if ab.get("makeupDate") == sel_str
                ]

                sel_tuition = _load_tuition(sel_d.year)
                due_on_sel = []
                if sel_tuition.get("exists"):
                    for it in sel_tuition.get("items", []):
                        dd = it.get("dueDay")
                        if dd and _effective_due_date(sel_d.year, sel_d.month, dd) == sel_d:
                            due_on_sel.append((it, _tuition_cell_state(it, sel_d.year, sel_d.month, today_d)))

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
                    f_ok, f_pk, f_amt = _fin_matches_date(ev, sel_d)
                    if f_ok:
                        day_items.append(("finance", (ev, f_pk, f_amt)))

                vouchers_on_sel = [
                    v for v in state.get("vouchers", [])
                    if v.get("date") == sel_str and v.get("status") != "취소"
                ]

                if not day_items and not makeups_today and not due_on_sel and not vouchers_on_sel:
                    st.caption("등록된 일정이 없습니다.")
                else:
                    if vouchers_on_sel:
                        for v_idx, v in enumerate(vouchers_on_sel):
                            is_vd = (v.get("status") == "교환완료")
                            t_s = f" {v['time']}" if v.get("time") else ""
                            amt_s = _fmt_voucher_amt(v)
                            nv_v = st.checkbox(
                                f"🎫 [상품권] {v.get('partner', '')} · {amt_s}{t_s} ({v.get('status', '예정')})",
                                value=is_vd,
                                key=f"today_v_{sel_str}_{v.get('id', v_idx)}_{wver}",
                            )
                            if nv_v != is_vd:
                                v["status"] = "교환완료" if nv_v else "예정"
                                _save_state(state, f"'{v.get('partner', '')}' 상품권 상태를 '{v['status']}'(으)로 저장했습니다.")
                                st.rerun()
                    for _, ab in sorted(makeups_today, key=lambda x: x[1].get("makeupTime", "")):
                        od = ab.get("origDate", "")[5:]
                        st.success(f"🔁 **[보강]** {ab.get('makeupTime', '')} **{ab.get('student', '')}** (원일정 {od} {ab.get('origTime', '')})")

                    if due_on_sel:
                        for it, info in due_on_sel:
                            amt_s = f" ({int(it['amount']):,}원)" if it.get("amount") else ""
                            code = info["code"]
                            if code == "paid":
                                st.write(f"💰 ~~**{it['name']}**{amt_s}~~ `✅ 납입완료(Y)`")
                            elif code == "excluded":
                                ns = f" · {info['note']}" if info["note"] else ""
                                st.write(f"💰 ~~**{it['name']}**~~ `⛔ 제외(X){ns}`")
                            else:
                                badge_t = "🚨 미납" if code == "overdue" else ("💰 오늘 납부일" if code == "due_today" else "⏳ 납부 예정")
                                st.markdown(f"💰 **[원비]** **{it['name']}**{amt_s} &nbsp; `{badge_t}`")
                                _render_tuition_action_buttons(
                                    sel_d.year, it, sel_d.month, info["status"], info["note"],
                                    key_prefix=f"day_tui_{sel_str}", show_reset=False,
                                )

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
                                _save_state(state, "일정 완료 상태를 저장했습니다.", background=True)
                                st.rerun()
                        else:
                            f_ev, f_pk, f_amt = ev
                            cat_lbl = FIN_CATS.get(f_ev.get("category", ""), "📈 금융")
                            amt_part = f" ({f_amt})" if f_amt else ""
                            f_checked = _fin_is_done_for_period(f_ev, f_pk)
                            f_nv = st.checkbox(
                                f"{cat_lbl} {f_ev.get('title', '')}{amt_part}",
                                value=f_checked,
                                key=f"today_f_{sel_str}_{f_ev.get('id')}_{f_pk}_{wver}",
                            )
                            if f_nv != f_checked:
                                _toggle_finance_done(f_ev, f_pk)
                                _save_state(state, "금융 일정 완료 상태를 저장했습니다.", background=True)
                                st.rerun()


    # ==================== TAB 2: 월간 달력 ====================
    elif active_cal_tab == "month":
        vy, vm = st.session_state["cal_view_ym"]
        month_tuition = _load_tuition(vy)

        m1, m2, m3, m4 = st.columns([1.2, 1.2, 1.2, 4.4])
        m1.button("◀ 이전달", key="mcal_prev", on_click=_cb_shift_month, args=(-1,), use_container_width=True)
        m2.button("이번달", key="mcal_cur", on_click=_cb_set_month_today, args=(today_d,), use_container_width=True)
        m3.button("다음달 ▶", key="mcal_next", on_click=_cb_shift_month, args=(1,), use_container_width=True)
        m4.markdown(f"### {vy}년 {vm}월")

        fc1, fc2, fc3, fc4, fc5, fc6, fc7 = st.columns(7)
        inc_p = fc1.checkbox("내 일정", value=True, key="mcal_inc_p")
        inc_f = fc2.checkbox("금융 일정", value=True, key="mcal_inc_f")
        inc_mk = fc3.checkbox("보강·결석", value=True, key="mcal_inc_mk")
        inc_tui = fc4.checkbox("💰 원비", value=True, key="mcal_inc_tui")
        inc_vch = fc5.checkbox("🎫 상품권", value=True, key="mcal_inc_vch")
        hide_vol = fc6.checkbox("변동성 숨김", value=False, key="mcal_hide_vol")
        last3_only = fc7.checkbox("마감3일만", value=True, key="mcal_last3")

        inspect_d: date = st.session_state["cal_inspect_date"]
        grid_html, ev_dates = _render_month_grid_html(
            state, vy, vm, today_d, inspect_d, inc_p, inc_f, inc_mk, hide_vol, last3_only,
            tuition_bundle=month_tuition,
            inc_tuition=inc_tui,
            inc_voucher=inc_vch,
        )
        st.markdown(grid_html, unsafe_allow_html=True)

        st.caption("범례: 💸 시드 유입 · 📥 시드 준비 · 🚨 원비 미납 · 💰 원비 예정 · 🎫 상품권 · 🟣 내 일정 · 🟢 리밸런싱 · 🟡 만기 · 🔴 변동성 · 🔵 보강 · 🚫 결석")

        # 하단: 선택한 날짜 상세 보기 & 바로 Y/X 처리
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
                    args=(inspect_d, f"'{inspect_d.isoformat()}' 날짜로 이동했습니다.", True),
                    use_container_width=True,
                )

            insp_dow = PY_TO_JS_DOW[inspect_d.weekday()]
            insp_acad = state.get("academy", {}).get(insp_dow, [])
            insp_acad_txt = ", ".join(f"{b['start']}–{b['end']}" for b in insp_acad) if insp_acad else "휴강"
            st.markdown(f"**{inspect_d.year}년 {inspect_d.month}월 {inspect_d.day}일 ({DAY_KO[inspect_d.weekday()]})** &nbsp;·&nbsp; 🏫 학원: `{insp_acad_txt}`")

            insp_tuition = _load_tuition(inspect_d.year)
            insp_evs = _get_events_on_date(
                state, inspect_d, inc_p, inc_f, inc_mk, hide_vol, last3_only=False,
                tuition_bundle=insp_tuition,
                inc_tuition=inc_tui,
                ref_today=today_d,
                include_excluded_tuition=True,
                inc_voucher=inc_vch,
            )
            if not insp_evs:
                st.caption("선택한 날짜에 등록된 일정이 없습니다.")
            else:
                for ev_i, item in enumerate(insp_evs):
                    if item.get("tuitionItem"):
                        t_it = item["tuitionItem"]
                        t_info = item["tuitionInfo"]
                        ic1, ic2 = st.columns([3.8, 2.2])
                        strike = "~~" if item.get("done") else ""
                        ic1.markdown(f"• {strike}**{item['label']}**{strike} — *{item['detail']}*")
                        with ic2:
                            _render_tuition_action_buttons(
                                inspect_d.year, t_it, inspect_d.month, t_info["status"], t_info["note"],
                                key_prefix=f"mcal_det_{inspect_d.isoformat()}", show_reset=True,
                            )
                    elif item.get("voucher"):
                        v_obj = item["voucher"]
                        is_vd = (v_obj.get("status") == "교환완료")
                        vc1, vc2 = st.columns([4.5, 1.5])
                        strike = "~~" if is_vd else ""
                        vc1.markdown(f"• {strike}**{item['label']}**{strike} — *{item['detail']}*")
                        if vc2.button(
                            "↩️ 미완료" if is_vd else "✅ 교환완료",
                            key=f"mcal_v_{inspect_d.isoformat()}_{v_obj.get('id', ev_i)}",
                            use_container_width=True,
                        ):
                            v_obj["status"] = "예정" if is_vd else "교환완료"
                            _save_state(state, f"'{v_obj.get('partner', '')}' 상품권 상태를 저장했습니다.")
                            st.rerun()
                    else:
                        strike = "~~" if item.get("done") else ""
                        det = f" — *{item['detail']}*" if item.get("detail") else ""
                        st.markdown(f"• {strike}**{item['label']}**{strike}{det}")

    # ==================== TAB 3: 💰 원비 납부 (시트 양방향 Y/X) ====================
    elif active_cal_tab == "tuition":
        tc1, tc2, tc3 = st.columns([1.4, 1.4, 3.2])
        t_year = tc1.number_input("연도", min_value=2024, max_value=2035, value=today_d.year, step=1, key="tui_year")
        t_month = tc2.selectbox("월 선택", list(range(1, 13)), index=today_d.month - 1, format_func=lambda m: f"{m}월", key="tui_month")
        t_filter = tc3.radio(
            "보기 필터",
            ["🚨 미납만", "미납 + 납부예정", "전체 학생", "⛔ 제외(X)만"],
            horizontal=True,
            index=1,
            key="tui_filter",
        )

        t_bundle = _load_tuition(int(t_year))
        if t_bundle.get("needsAppsScriptUpdate"):
            st.warning("상단 안내대로 Apps Script를 최신 버전으로 배포한 뒤 새로고침해 주세요.")
        elif t_bundle.get("error"):
            st.error(f"납부내역 조회 오류: {t_bundle['error']}")
        elif not t_bundle.get("exists"):
            st.info(f"구글 시트(`학원`)에 `{t_bundle['sheetName']}` 탭이 아직 없습니다.")
        else:
            t_items = t_bundle.get("items", [])
            evaluated = []
            for it in t_items:
                info = _tuition_cell_state(it, int(t_year), int(t_month), today_d)
                evaluated.append((it, info))

            ov_items = [(it, inf) for it, inf in evaluated if inf["code"] == "overdue"]
            paid_items = [(it, inf) for it, inf in evaluated if inf["code"] == "paid"]
            up_items = [(it, inf) for it, inf in evaluated if inf["code"] in ("due_today", "upcoming", "no_date")]
            ex_items = [(it, inf) for it, inf in evaluated if inf["code"] == "excluded"]

            ov_amt = sum(int(it.get("amount", 0) or 0) for it, _ in ov_items)
            paid_amt = sum(int(it.get("amount", 0) or 0) for it, _ in paid_items)
            up_amt = sum(int(it.get("amount", 0) or 0) for it, _ in up_items)

            tk1, tk2, tk3, tk4 = st.columns(4)
            tk1.metric("🚨 미납", f"{len(ov_items)}명", f"{ov_amt:,}원")
            tk2.metric("✅ 납입완료 (Y)", f"{len(paid_items)}명", f"{paid_amt:,}원")
            tk3.metric("⏳ 납부예정·미지정", f"{len(up_items)}명", f"{up_amt:,}원")
            tk4.metric("⛔ 미납입 제외 (X)", f"{len(ex_items)}명")

            st.caption(f"연동 시트: `학원` → **`{t_bundle['sheetName']}`** ({t_month}월 열) · 버튼 클릭 시 구글 시트에 `Y` 또는 `X`(사유 메모 포함)가 자동 입력됩니다.")

            if t_filter == "🚨 미납만":
                shown = ov_items
            elif t_filter == "미납 + 납부예정":
                shown = ov_items + up_items
            elif t_filter == "⛔ 제외(X)만":
                shown = ex_items
            else:
                # 미납 → 오늘/예정 → 완료 → 제외 순 정렬
                order_rank = {"overdue": 0, "due_today": 1, "upcoming": 2, "no_date": 3, "paid": 4, "excluded": 5}
                shown = sorted(evaluated, key=lambda x: (order_rank.get(x[1]["code"], 9), x[0].get("dueDay") or 99, x[0].get("rowNum", 0)))

            if not shown:
                st.success("해당 조건에 맞는 학생이 없습니다.")
            else:
                for it, info in shown:
                    code = info["code"]
                    with st.container(border=True):
                        r1, r2 = st.columns([3.8, 2.2])
                        g_lbl = f"[{it['grade']}] " if it.get("grade") else ""
                        d_lbl = f"매월 {it['dueDay']}일" if it.get("dueDay") else "납부일 미입력"
                        a_lbl = f"{int(it['amount']):,}원" if it.get("amount") else "금액 미입력"

                        if code == "overdue":
                            badge = f"🚨 미납 ({abs(info['diffDays'])}일 경과)"
                        elif code == "due_today":
                            badge = "💰 오늘 납부일"
                        elif code == "upcoming":
                            badge = f"⏳ D-{info['diffDays']}"
                        elif code == "paid":
                            badge = "✅ 납입완료 (Y)"
                        elif code == "excluded":
                            badge = f"⛔ 제외 (X)" + (f" · {info['note']}" if info["note"] else "")
                        else:
                            badge = "📝 납부일 미입력"

                        strike = "~~" if code in ("paid", "excluded") else ""
                        r1.markdown(f"**{g_lbl}{strike}{it['name']}{strike}** &nbsp; `{badge}`")
                        r1.caption(f"{d_lbl} · {a_lbl} · 시트 {it['rowNum']}행")

                        with r2:
                            _render_tuition_action_buttons(
                                int(t_year), it, int(t_month), info["status"], info["note"],
                                key_prefix="tab_tui", show_reset=True,
                            )

    # ==================== TAB 4: 🎫 상품권 교환 ====================
    elif active_cal_tab == "voucher":
        vouchers = state.setdefault("vouchers", [])
        def_ym = _voucher_default_month(vouchers, today_d)

        # 선택 가능한 연월 목록 구성 (기존 등록 월 + 현재월 + 다음달 + 다다음달)
        ym_set = {
            today_d.strftime("%Y-%m"),
            _next_ym_str(today_d.strftime("%Y-%m")),
            _next_ym_str(_next_ym_str(today_d.strftime("%Y-%m"))),
            def_ym,
        }
        for v in vouchers:
            m_s = str(v.get("month") or str(v.get("date", ""))[:7]).strip()
            if len(m_s) == 7 and "-" in m_s:
                ym_set.add(m_s)
        ym_opts = sorted(ym_set)
        def_idx = ym_opts.index(def_ym) if def_ym in ym_opts else 0

        vf1, vf2, vf3, vf4 = st.columns([1.6, 2.2, 1.5, 1.6])
        sel_v_ym = vf1.selectbox("교환 월 선택", ym_opts, index=def_idx, key="vch_sel_ym")
        v_filter = vf2.radio("상태 필터", ["미완료만", "전체", "교환완료"], horizontal=True, index=0, key="vch_filter")
        with vf3:
            st.write("")
            next_m_str = _next_ym_str(sel_v_ym)
            if st.button(f"🔁 {next_m_str}로 복사", key="vch_copy_next", use_container_width=True, help="현재 월의 거래처 목록을 다음 달 1일 예정으로 일괄 복사합니다."):
                cur_m_items = [
                    v for v in vouchers
                    if (v.get("month") or str(v.get("date", ""))[:7]) == sel_v_ym and v.get("status") != "취소"
                ]
                existing_next_partners = {
                    str(v.get("partner", "")).strip()
                    for v in vouchers
                    if (v.get("month") or str(v.get("date", ""))[:7]) == next_m_str
                }
                added = 0
                base_ts = int(time.time() * 1000)
                for idx_c, v in enumerate(cur_m_items):
                    p_name = str(v.get("partner", "")).strip()
                    if p_name and p_name not in existing_next_partners:
                        vouchers.append({
                            "id": f"v-{base_ts}-{idx_c}",
                            "month": next_m_str,
                            "date": f"{next_m_str}-01",
                            "time": v.get("time", ""),
                            "partner": p_name,
                            "channel": v.get("channel", ""),
                            "ssgAmt": _safe_v_int(v.get("ssgAmt", 0)),
                            "ssgMax": _safe_v_int(v.get("ssgMax", 0)),
                            "lotteAmt": _safe_v_int(v.get("lotteAmt", 0)),
                            "status": "연락필요",
                            "memo": v.get("memo", ""),
                        })
                        added += 1
                if added > 0:
                    _save_state(state, f"{next_m_str} 상품권 교환 {added}건을 생성했습니다.")
                    st.rerun()
                else:
                    st.toast(f"{next_m_str}에 이미 모두 등록되어 있거나 복사할 내역이 없습니다.")

        v_done_month_cnt = sum(
            1 for v in vouchers
            if (v.get("month") or str(v.get("date", ""))[:7]) == sel_v_ym and v.get("status") in ("교환완료", "취소")
        )
        v_done_all_cnt = sum(1 for v in vouchers if v.get("status") in ("교환완료", "취소"))
        with vf4:
            st.write("")
            with st.popover(f"🧹 완료 삭제 ({v_done_all_cnt}건)", disabled=(v_done_all_cnt == 0), use_container_width=True):
                st.caption("교환완료·취소 상태의 상품권 내역을 한 번에 정리합니다.")
                if v_done_month_cnt > 0 and st.button(
                    f"🗑️ {sel_v_ym} 완료만 삭제 ({v_done_month_cnt}건)",
                    key="vch_purge_month_btn",
                    use_container_width=True,
                ):
                    cnt_rm = _purge_completed_vouchers(state, target_ym=sel_v_ym)
                    _save_state(state, f"{sel_v_ym} 완료·취소 상품권 {cnt_rm}건을 삭제했습니다.")
                    st.rerun()
                if st.button(
                    f"🗑️ 전체 월 완료 삭제 ({v_done_all_cnt}건)",
                    key="vch_purge_all_btn",
                    type="primary",
                    use_container_width=True,
                ):
                    cnt_rm = _purge_completed_vouchers(state, target_ym=None)
                    _save_state(state, f"전체 완료·취소 상품권 {cnt_rm}건을 삭제했습니다.")
                    st.rerun()

        month_v = [
            v for v in vouchers
            if (v.get("month") or str(v.get("date", ""))[:7]) == sel_v_ym
        ]
        vtots = _calc_voucher_totals(month_v)

        vk1, vk2, vk3, vk4 = st.columns(4)
        vk1.metric(
            f"🎫 {sel_v_ym} 총 예정",
            f"{vtots['all']['count']}건",
            _fmt_range_man(vtots["all"]["totalMin"], vtots["all"]["totalMax"]),
        )
        vk2.metric(
            "🟡 신세계 준비 (미완료)",
            _fmt_range_man(vtots["pending"]["ssgMin"], vtots["pending"]["ssgMax"]),
            f"전체 {_fmt_range_man(vtots['all']['ssgMin'], vtots['all']['ssgMax'])}",
        )
        vk3.metric(
            "🔴 롯데 준비 (미완료)",
            f"{vtots['pending']['lotte']:,}만원",
            f"전체 {vtots['all']['lotte']:,}만원",
        )
        vk4.metric(
            "✅ 교환 완료",
            f"{vtots['done']['count']}/{vtots['all']['count']}건",
            _fmt_range_man(vtots["done"]["totalMin"], vtots["done"]["totalMax"]),
        )

        # 새 상품권 교환 추가 폼
        with st.expander("➕ 새 상품권 교환 내역 추가", expanded=False):
            try:
                y_s, m_s = [int(x) for x in sel_v_ym.split("-")]
                def_v_date = date(y_s, m_s, 1)
            except Exception:
                def_v_date = today_d

            with st.form(f"add_voucher_form_{sel_v_ym}", clear_on_submit=True):
                c1, c2, c3, c4 = st.columns([2, 1.8, 1.5, 1.2])
                v_partner = c1.text_input("상대방 (닉네임·이름)")
                v_channel = c2.text_input("채널", value="서산 엄마들의 모임")
                v_date = c3.date_input("교환 예정일", value=def_v_date)
                v_time = c4.text_input("시간 (선택)", placeholder="1500 또는 15:00")

                a1, a2, a3, a4 = st.columns(4)
                v_ssg_min = a1.number_input("신세계 (만원)", 0, 500, 0, 5)
                v_ssg_max = a2.number_input("신세계 최대 (범위 시)", 0, 500, 0, 5)
                v_lotte = a3.number_input("롯데 (만원)", 0, 500, 0, 5)
                v_status = a4.selectbox("상태", VOUCHER_STATUSES, index=0)

                v_memo = st.text_input("메모 (장소·방식·옵션 등)", placeholder="예: 모바일 30만 / 지류 준비 / 신세계 60+롯데 20 가능")
                if st.form_submit_button("💾 상품권 교환 저장", type="primary"):
                    if v_partner.strip():
                        s_min_i = int(v_ssg_min)
                        s_max_i = max(s_min_i, int(v_ssg_max)) if int(v_ssg_max) > 0 else s_min_i
                        vouchers.append({
                            "id": f"v-{int(time.time()*1000)}",
                            "month": v_date.strftime("%Y-%m"),
                            "date": v_date.isoformat(),
                            "time": _normalize_time_str(v_time, default=v_time.strip(), allow_24=False),
                            "partner": v_partner.strip(),
                            "channel": v_channel.strip(),
                            "ssgAmt": s_min_i,
                            "ssgMax": s_max_i,
                            "lotteAmt": int(v_lotte),
                            "status": v_status,
                            "memo": v_memo.strip(),
                        })
                        _save_state(state, f"'{v_partner.strip()}' 상품권 교환 일정을 추가했습니다.")
                        st.rerun()

        if v_filter == "미완료만":
            shown_v = [v for v in month_v if v.get("status") not in ("교환완료", "취소")]
        elif v_filter == "교환완료":
            shown_v = [v for v in month_v if v.get("status") == "교환완료"]
        else:
            shown_v = list(month_v)

        status_rank = {"일정확정": 0, "연락필요": 1, "수량확정대기": 2, "예정": 3, "교환완료": 4, "취소": 5}
        shown_v.sort(key=lambda x: (status_rank.get(x.get("status", "예정"), 9), x.get("date", ""), x.get("time", ""), x.get("partner", "")))

        if not shown_v:
            st.info(f"{sel_v_ym}에 표시할 상품권 교환 내역이 없습니다.")
        else:
            for idx_v, v in enumerate(shown_v):
                vid = v.get("id", f"row_{idx_v}")
                is_done = (v.get("status") == "교환완료")
                amt_s = _fmt_voucher_amt(v)
                date_s = v.get("date", "")
                time_s = f" {v['time']}" if v.get("time") else ""
                ch_s = f"[{v['channel']}] " if v.get("channel") else ""
                st_s = v.get("status", "예정")
                badge_emoji = {"일정확정": "📌", "연락필요": "📞", "수량확정대기": "⏳", "예정": "🎫", "교환완료": "✅", "취소": "❌"}.get(st_s, "🎫")

                with st.container(border=True):
                    vc1, vc2, vc3, vc4 = st.columns([4.2, 1.1, 1.0, 0.8])
                    strike = "~~" if is_done else ""
                    vc1.markdown(f"**{ch_s}{strike}{v.get('partner', '')}{strike}** &nbsp; `{amt_s}` &nbsp; `{badge_emoji} {st_s}`")
                    vc1.caption(f"📅 {date_s}{time_s}" + (f" · {v['memo']}" if v.get("memo") else ""))

                    if vc2.button(
                        "↩️ 미완료" if is_done else "✅ 완료",
                        key=f"vch_done_{vid}_{idx_v}",
                        type="secondary" if is_done else "primary",
                        use_container_width=True,
                    ):
                        v["status"] = "예정" if is_done else "교환완료"
                        _save_state(state, f"'{v.get('partner', '')}' → {v['status']} 저장 완료")
                        st.rerun()

                    with vc3.popover("✏️ 수정", use_container_width=True):
                        try:
                            cur_vd = date.fromisoformat(v.get("date", today_d.isoformat()))
                        except Exception:
                            cur_vd = today_d
                        cur_st_idx = VOUCHER_STATUSES.index(st_s) if st_s in VOUCHER_STATUSES else 0
                        with st.form(f"vch_edit_form_{vid}_{idx_v}_{wver}"):
                            ep = st.text_input("상대방", value=v.get("partner", ""))
                            ec = st.text_input("채널", value=v.get("channel", ""))
                            ed1, ed2 = st.columns(2)
                            ed = ed1.date_input("교환 날짜", value=cur_vd)
                            et = ed2.text_input("시간", value=v.get("time", ""))
                            ea1, ea2, ea3 = st.columns(3)
                            es_min = ea1.number_input("신세계(만)", 0, 500, _safe_v_int(v.get("ssgAmt", 0)), 5)
                            es_max = ea2.number_input("신세계최대", 0, 500, _safe_v_int(v.get("ssgMax", 0)), 5)
                            el_amt = ea3.number_input("롯데(만)", 0, 500, _safe_v_int(v.get("lotteAmt", 0)), 5)
                            est = st.selectbox("상태", VOUCHER_STATUSES, index=cur_st_idx)
                            em = st.text_input("메모", value=v.get("memo", ""))
                            if st.form_submit_button("💾 수정 저장", type="primary", use_container_width=True):
                                v["partner"] = ep.strip() or v.get("partner", "")
                                v["channel"] = ec.strip()
                                v["date"] = ed.isoformat()
                                v["month"] = ed.strftime("%Y-%m")
                                v["time"] = _normalize_time_str(et, default=et.strip(), allow_24=False)
                                v["ssgAmt"] = int(es_min)
                                v["ssgMax"] = max(int(es_min), int(es_max)) if int(es_max) > 0 else int(es_min)
                                v["lotteAmt"] = int(el_amt)
                                v["status"] = est
                                v["memo"] = em.strip()
                                _bump_widget_ver()
                                _save_state(state, f"'{v['partner']}' 상품권 정보를 수정했습니다.")
                                st.rerun()

                    if vc4.button("🗑️", key=f"vch_del_{vid}_{idx_v}", help="삭제", use_container_width=True):
                        state["vouchers"] = [x for x in state["vouchers"] if x is not v]
                        _save_state(state, f"'{v.get('partner', '')}' 상품권 일정을 삭제했습니다.")
                        st.rerun()

    # ==================== TAB 5: D-Day ====================
    elif active_cal_tab == "dday":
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

        done_once_dday_cnt = sum(
            1 for ev in state.get("personal", [])
            if ev.get("type", "single") != "monthly" and bool(ev.get("done", False))
        )
        monthly_dday_cnt = sum(1 for ev in state.get("personal", []) if ev.get("type") == "monthly")

        dp1, dp2 = st.columns([4.6, 1.8])
        dp1.caption(
            f"전체 **{len(state.get('personal', []))}건** · 완료(삭제 가능) **{done_once_dday_cnt}건** · "
            f"매월 반복 **{monthly_dday_cnt}건** *(일괄 삭제 시 매월 반복 일정은 자동 보호됩니다)*"
        )
        with dp2:
            with st.popover(
                f"🧹 완료 전체 삭제 ({done_once_dday_cnt}건)",
                disabled=(done_once_dday_cnt == 0),
                use_container_width=True,
            ):
                st.caption("완료 체크된 일회성·기간 D-Day 일정만 일괄 삭제합니다. (매월 반복 일정은 유지)")
                if st.button(
                    f"🗑️ 완료 일정 {done_once_dday_cnt}건 삭제",
                    key="dday_purge_done_btn",
                    type="primary",
                    use_container_width=True,
                ):
                    cnt_rm = _purge_completed_dday(state)
                    _save_state(state, f"완료된 D-Day 일정 {cnt_rm}건을 삭제했습니다.")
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

    # ==================== TAB 5: 금융 & 시드 흐름 ====================
    elif active_cal_tab == "fin":
        # 1) 시드 흐름 요약 카드 (state['finance'] 기반 실시간 동적 계산)
        seed_sum = _summarize_seed_flow(state, today_d)
        with st.container(border=True):
            st.markdown("#### 💰 시드 흐름 요약")
            if not seed_sum["hasSeedData"]:
                st.caption(
                    "등록된 시드 준비(`📥`) · 시드 유입(`💸`) 일정이 아직 없습니다. "
                    "아래 **[📥 시드 일정 JSON 병합 반영]**에서 패치 파일을 1회 업로드하거나, 직접 추가해 주세요."
                )
            else:
                sm1, sm2 = st.columns([1.35, 1.15])
                with sm1:
                    h1_amt_lbl = f"약 {_fmt_man_krw(seed_sum['h1TotalKrw'])}" if seed_sum["h1TotalKrw"] > 0 else "0원"
                    st.metric(f"💸 {seed_sum['h1Year']}년 상반기 유입 예정 (원화 기준)", h1_amt_lbl)
                    if seed_sum["h1Breakdown"]:
                        st.caption(f"• 세부: {seed_sum['h1Breakdown']}")
                    extra_bits = []
                    if seed_sum["shortNotes"]:
                        extra_bits.append("단기: " + " · ".join(seed_sum["shortNotes"]))
                    if seed_sum["shortUsdTotal"] > 0:
                        extra_bits.append(f"외화RP(USD) 만기: 총 ${seed_sum['shortUsdTotal']:,.0f}")
                    if seed_sum["longInflowKrw"] > 0:
                        extra_bits.append(
                            f"장기(2028~2030) 유입 예정: 약 {_fmt_man_krw(seed_sum['longInflowKrw'])} ({seed_sum['longInflowCount']}건)"
                        )
                    if extra_bits:
                        st.caption(" · ".join(extra_bits))

                with sm2:
                    st.markdown("**📥 준비 완료 · 예정 납입 시드**")
                    if seed_sum["prepSummaries"]:
                        for ps in seed_sum["prepSummaries"]:
                            st.markdown(f"• {ps}")
                    else:
                        st.caption("등록된 납입 시드 일정이 없습니다.")

        # 2) 새 금융·시드 일정 추가 & 1클릭 시드 JSON 병합 반영
        ac1, ac2 = st.columns(2)
        with ac1:
            with st.expander("➕ 새 금융 · 시드 일정 추가", expanded=False):
                with st.form("add_fin_form", clear_on_submit=True):
                    f_title = st.text_input("일정 제목", placeholder="예: 채권 만기 / 계좌 납입")
                    c1, c2 = st.columns(2)
                    f_cat = c1.selectbox("카테고리", list(FIN_CATS.keys()), format_func=lambda k: FIN_CATS[k])
                    f_rep = c2.selectbox("반복 주기", list(FIN_REPEAT_LABELS.keys()), format_func=lambda k: FIN_REPEAT_LABELS[k])
                    c3, c4 = st.columns(2)
                    f_date = c3.date_input("날짜 / 시작일", value=today_d)
                    f_amt_krw = c4.number_input("금액 (원화, 선택)", min_value=0, max_value=1000000000, value=0, step=100000)
                    c5, c6 = st.columns(2)
                    f_amt_txt = c5.text_input("금액 표시 문구 (선택)", placeholder="예: 약 1,000만 원 / $5,000")
                    f_end_str = c6.text_input("반복 종료일 (선택 · YYYY-MM-DD)", placeholder="예: 2029-10-31")
                    f_memo = st.text_input("메모 (선택)")
                    if st.form_submit_button("저장", type="primary", use_container_width=True):
                        if f_title.strip():
                            ev_obj = {
                                "id": f"f-{int(time.time()*1000)}",
                                "category": f_cat,
                                "date": f_date.isoformat(),
                                "title": f_title.strip(),
                                "memo": f_memo.strip(),
                                "repeat": f_rep,
                                "done": False,
                            }
                            if f_amt_krw > 0:
                                ev_obj["amountKrw"] = int(f_amt_krw)
                            if f_amt_txt.strip():
                                ev_obj["amountText"] = f_amt_txt.strip()
                            if f_rep != "none":
                                ev_obj["startDate"] = f_date.isoformat()
                                ev_obj["repeatDay"] = f_date.day
                                if f_rep == "yearly":
                                    ev_obj["repeatMonth"] = f_date.month
                                elif f_rep == "quarterly_eom":
                                    ev_obj["repeatMonths"] = [3, 6, 9, 12]
                                if _parse_iso_safe(f_end_str):
                                    ev_obj["endDate"] = _parse_iso_safe(f_end_str).isoformat()
                                ev_obj["completedPeriods"] = []
                            state["finance"].append(ev_obj)
                            _save_state(state, "새 금융 일정을 추가했습니다.")
                            st.rerun()

        with ac2:
            with st.expander("📥 시드 일정 JSON 병합 반영 (중복 자동 정리)", expanded=(not seed_sum["hasSeedData"])):
                st.caption(
                    "기존 금융 일정(휴장·리밸런싱·특판 등)과 학원 데이터는 그대로 유지한 채, "
                    "새 시드 일정을 중복 없이 병합하고 D-Day 중복 항목을 자동 정리합니다."
                )
                up_seed = st.file_uploader("시드 패치 JSON 파일 선택", type=["json"], key=f"fin_seed_patch_up_{wver}")
                if up_seed is not None and st.button("☁️ 시드 일정 병합 저장", type="primary", key="fin_seed_patch_apply", use_container_width=True):
                    try:
                        patch_obj = json.load(up_seed)
                        res_m = _apply_seed_patch(state, patch_obj)
                        _bump_widget_ver()
                        msg_m = (
                            f"시드 일정 반영 완료! (신규 {res_m['addedFinance']}건 · 갱신 {res_m['updatedFinance']}건"
                            + (f" · D-Day 중복 {res_m['removedPersonal']}건 정리" if res_m["removedPersonal"] else "")
                            + ")"
                        )
                        _save_state(state, msg_m, preserve_academy=True)
                        st.rerun()
                    except Exception as e:
                        st.error(f"시드 패치 병합 실패: {e}")

        # 3) 빠른 카테고리 필터 + 기간 필터 + 지난 일정/완료 일괄 삭제 바
        fin_eval_all = [(ev, _calc_finance_occurrence(ev, today_d)) for ev in state.get("finance", [])]

        cat_counts = {
            "all": len(fin_eval_all),
            "seed_prep": sum(1 for ev, _ in fin_eval_all if ev.get("category") == "seed_prep"),
            "seed_inflow": sum(1 for ev, _ in fin_eval_all if ev.get("category") == "seed_inflow"),
            "other": sum(1 for ev, _ in fin_eval_all if ev.get("category") not in ("seed_prep", "seed_inflow")),
        }
        fin_filter_labels = {
            "all": f"전체 ({cat_counts['all']})",
            "seed_prep": f"📥 시드 준비 ({cat_counts['seed_prep']})",
            "seed_inflow": f"💸 시드 유입 ({cat_counts['seed_inflow']})",
            "other": f"🔄 리밸런싱·휴장·기타 ({cat_counts['other']})",
        }
        fc_l, fc_r = st.columns([4.2, 1.8])
        fin_cat_filter = fc_l.radio(
            "금융 분류 필터",
            list(fin_filter_labels.keys()),
            format_func=lambda k: fin_filter_labels[k],
            horizontal=True,
            label_visibility="collapsed",
            key="fin_quick_cat_filter",
        )
        fin_horizon = fc_r.selectbox(
            "기간 보기",
            ["전체 기간", "6개월 이내", "1년 이내", "2028년 이후 장기만"],
            label_visibility="collapsed",
            key="fin_horizon_filter",
        )

        today_iso_f = today_d.isoformat()
        done_fin_cnt = sum(
            1 for ev in state.get("finance", [])
            if _fin_repeat_type(ev) == "none" and bool(ev.get("done", False))
        )
        past_fin_cnt = sum(
            1 for ev in state.get("finance", [])
            if _fin_repeat_type(ev) == "none" and str(ev.get("date") or "") and str(ev.get("date")) < today_iso_f
        )
        cleanable_fin_cnt = sum(
            1 for ev in state.get("finance", [])
            if _fin_repeat_type(ev) == "none" and (
                bool(ev.get("done", False)) or (str(ev.get("date") or "") and str(ev.get("date")) < today_iso_f)
            )
        )

        ff1, ff2 = st.columns([4.4, 2.0])
        show_past = ff1.checkbox(
            f"지난 금융 일정 포함 (전체 {len(state.get('finance', []))}건 · 완료 {done_fin_cnt}건 · 지난 일정 {past_fin_cnt}건)",
            value=False,
            key="fin_show_past",
        )
        with ff2:
            with st.popover(
                f"🧹 완료·지난 일정 삭제 ({cleanable_fin_cnt}건)",
                disabled=(cleanable_fin_cnt == 0),
                use_container_width=True,
            ):
                st.caption("단건 금융 일정 중 완료되었거나 지난 항목을 일괄 삭제합니다. (반복 시드 일정은 자동 보호)")
                if done_fin_cnt > 0 and st.button(
                    f"🗑️ 완료 체크된 일정만 삭제 ({done_fin_cnt}건)",
                    key="fin_purge_done_btn",
                    use_container_width=True,
                ):
                    cnt_rm = _purge_completed_finance(state, today_d, mode="done")
                    _save_state(state, f"완료된 금융 일정 {cnt_rm}건을 삭제했습니다.")
                    st.rerun()
                if past_fin_cnt > 0 and st.button(
                    f"🗑️ 지난 일정 전체 삭제 ({past_fin_cnt}건)",
                    key="fin_purge_past_btn",
                    use_container_width=True,
                ):
                    cnt_rm = _purge_completed_finance(state, today_d, mode="past")
                    _save_state(state, f"지난 금융 일정 {cnt_rm}건을 삭제했습니다.")
                    st.rerun()
                if st.button(
                    f"🗑️ 완료 + 지난 일정 모두 삭제 ({cleanable_fin_cnt}건)",
                    key="fin_purge_both_btn",
                    type="primary",
                    use_container_width=True,
                ):
                    cnt_rm = _purge_completed_finance(state, today_d, mode="both")
                    _save_state(state, f"완료·지난 금융 일정 {cnt_rm}건을 삭제했습니다.")
                    st.rerun()

        # 4) 필터링 및 정렬 후 목록 출력
        fin_rows = []
        for ev, occ in fin_eval_all:
            cat = str(ev.get("category") or "maturity")
            if fin_cat_filter == "seed_prep" and cat != "seed_prep":
                continue
            if fin_cat_filter == "seed_inflow" and cat != "seed_inflow":
                continue
            if fin_cat_filter == "other" and cat in ("seed_prep", "seed_inflow"):
                continue

            diff = occ["diff"]
            occ_d = occ["date"]
            if not show_past and diff < 0 and not occ["isDone"]:
                continue
            if not show_past and diff < 0 and _fin_repeat_type(ev) == "none":
                continue

            if fin_horizon == "6개월 이내" and diff > 185:
                continue
            if fin_horizon == "1년 이내" and diff > 370:
                continue
            if fin_horizon == "2028년 이후 장기만" and occ_d.year < 2028:
                continue

            fin_rows.append((occ, ev))

        fin_rows.sort(key=lambda x: (bool(x[0]["isDone"]), x[0]["diff"], str(x[1].get("title", ""))))

        if not fin_rows:
            st.info("선택한 필터 조건에 표시할 금융 일정이 없습니다.")
        else:
            for idx_f, (occ, ev) in enumerate(fin_rows):
                is_fin_done = bool(occ["isDone"])
                with st.container(border=True):
                    c1, c2, c3 = st.columns([5.3, 1.4, 1.0])
                    cat_lbl = FIN_CATS.get(ev.get("category", ""), "📈 금융")
                    strike = "~~" if is_fin_done else ""
                    amt_badge = f" &nbsp; **`{occ['amountText']}`**" if occ["amountText"] else ""
                    rep_badge = f" &nbsp; `{occ['repeatBadge']}`" if occ["repeatBadge"] else ""
                    c1.markdown(
                        f"{cat_lbl} {strike}**{ev.get('title', '')}**{strike}{amt_badge} &nbsp; "
                        f"`{occ['dateStr']}` (`{occ['ddayLabel']}`){rep_badge}"
                    )
                    if ev.get("memo"):
                        c1.caption(ev["memo"])
                    ev_id = ev.get("id", idx_f)
                    btn_done_lbl = "완료 해제" if is_fin_done else "완료 체크"
                    if c2.button(btn_done_lbl, key=f"done_f_{ev_id}_{occ['periodKey']}_{idx_f}", use_container_width=True):
                        _toggle_finance_done(ev, occ["periodKey"])
                        _save_state(state, "금융 일정 완료 상태를 변경했습니다.")
                        st.rerun()
                    if c3.button("삭제", key=f"del_f_{ev_id}_{idx_f}", use_container_width=True):
                        state["finance"] = [x for x in state["finance"] if x is not ev]
                        _save_state(state, "금융 일정을 삭제했습니다.")
                        st.rerun()

    # ==================== TAB 6: 설정 (시간표 · 백업/복원) ====================
    elif active_cal_tab == "cfg":
        st.markdown("#### 🗓️ 매일 시간표 관리")
        st.caption(
            "이 매일 시간표가 `[⏰ 오늘]` 탭 맨 위에 표시됩니다. "
            "(학원 출근 준비·수업 시간·보강 일정·제미나이 초기화 시각은 자동으로 합쳐져 보입니다.)"
        )

        dt_rows = state.get("dailyTimetable") or []
        df_dt = pd.DataFrame([
            {
                "시작": str(x.get("start", "")),
                "종료": str(x.get("end", "")),
                "분류": str(x.get("cat", "루틴")) if str(x.get("cat", "루틴")) in ROUTINE_CATS else "루틴",
                "일정명": str(x.get("title", "")),
                "메모": str(x.get("memo", "")),
            }
            for x in dt_rows
        ]) if dt_rows else pd.DataFrame(columns=["시작", "종료", "분류", "일정명", "메모"])

        ed_dt = st.data_editor(
            df_dt,
            num_rows="dynamic",
            use_container_width=True,
            hide_index=True,
            column_config={
                "시작": st.column_config.TextColumn("시작", help="예: 0900 또는 09:00"),
                "종료": st.column_config.TextColumn("종료", help="예: 1130 또는 11:30"),
                "분류": st.column_config.SelectboxColumn("분류", options=ROUTINE_CATS),
                "일정명": st.column_config.TextColumn("일정명"),
                "메모": st.column_config.TextColumn("메모 (선택)"),
            },
            key=f"ed_daily_tt_{wver}",
        )

        dt_b1, dt_b2, _ = st.columns([1.8, 1.8, 3.4])
        if dt_b1.button("💾 매일 시간표 저장", type="primary", key="save_daily_tt_btn", use_container_width=True):
            new_dt = []
            for idx_r, row in ed_dt.iterrows():
                s_raw = "" if pd.isna(row.get("시작")) else str(row.get("시작", "")).strip()
                e_raw = "" if pd.isna(row.get("종료")) else str(row.get("종료", "")).strip()
                t_raw = "" if pd.isna(row.get("일정명")) else str(row.get("일정명", "")).strip()
                c_raw = "루틴" if pd.isna(row.get("분류")) else str(row.get("분류", "루틴")).strip()
                m_raw = "" if pd.isna(row.get("메모")) else str(row.get("메모", "")).strip()
                sm = _hhmm_to_min(s_raw)
                if sm is None or not t_raw:
                    continue
                em = _hhmm_to_min(e_raw)
                if em is None or em < sm:
                    em = sm + 30
                new_dt.append({
                    "id": f"dt-{idx_r + 1}-{sm}",
                    "start": _min_to_hhmm(sm),
                    "end": _min_to_hhmm(em),
                    "cat": c_raw if c_raw in ROUTINE_CATS else "루틴",
                    "title": t_raw,
                    "memo": m_raw,
                })
            new_dt.sort(key=lambda x: _hhmm_to_min(x["start"]) or 0)
            state["dailyTimetable"] = new_dt
            _bump_widget_ver()
            _save_state(state, f"매일 시간표 ({len(new_dt)}개 블록)를 구글 시트에 저장했습니다.")
            st.rerun()

        if dt_b2.button("↩️ 기본 시간표 불러오기", key="reset_daily_tt_btn", use_container_width=True):
            state["dailyTimetable"] = [dict(x) for x in DEFAULT_DAILY_TIMETABLE]
            _bump_widget_ver()
            _save_state(state, "기본 매일 시간표를 복원했습니다.")
            st.rerun()

        st.divider()
        st.info(
            "🏫 **학원 출석 · 결석/보강 · 학생 시간표 · 학원 수업 시간**은 별도 원장 전용 앱(`admin_app.py`)으로 이관되었습니다. "
            "이 대시보드에서는 학원 일정을 **읽기 전용**으로 자동 연동하며, 개인 일정 저장 시 원장 앱의 최신 학원 데이터를 안전하게 보존합니다."
        )

        st.divider()
        st.markdown("#### 💾 JSON 백업 / 복원")
        st.download_button(
            "📥 현재 캘린더 데이터 JSON 다운로드",
            data=json.dumps(state, ensure_ascii=False, indent=2),
            file_name=f"calendar_backup_{_today_str()}.json",
            mime="application/json",
        )
        st.caption("※ 복원 시 원장 앱과 공유하는 학원 5개 필드(`academy`, `students`, `studentChecks`, `absences`, `academyPrepMin`)는 시트의 최신 원격 데이터를 자동 보존합니다.")
        up_cal = st.file_uploader("📤 기존 캘린더 JSON 파일 불러오기", type=["json"], key="cal_json_up")
        if up_cal is not None:
            if st.button("시트에 덮어쓰기 복원", key="cal_restore_btn"):
                try:
                    loaded = json.load(up_cal)
                    if isinstance(loaded, dict):
                        norm = _normalize_state(loaded)
                        _bump_widget_ver()
                        _save_state(norm, "JSON 백업 데이터를 복원하여 시트에 저장했습니다. (원장 앱 학원 데이터 보존)")
                        st.rerun()
                except Exception as e:
                    st.error(f"JSON 복원 실패: {e}")
