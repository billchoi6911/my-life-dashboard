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

QUICK_MEALS = [
    ("🥩 호주산 알목심 + 채소", "호주산 알목심 + 잎채소", "clean"),
    ("🦆 오리·듀록 구이 + 채소", "오리·듀록 살코기 + 채소", "clean"),
    ("🍝 데체코 통밀 파스타", "데체코 통밀 파스타 (홈메이드 소스)", "clean"),
    ("🥪 서브웨이 위트(속파기)", "서브웨이 위트빵 속파기 + 야채추가 + 레드와인식초·후추", "clean"),
    ("🫐 블루베리·샐러드 (항산화)", "냉동 블루베리 + 치킨텐더 샐러드", "clean"),
    ("🍅 포미 토마토주스 (항산화)", "포미 토마토주스 (100% 무가당)", "clean"),
    ("🥚 계란·두부·닭가슴살", "삶은 계란 + 두부·닭가슴살", "clean"),
    ("☕ 아메리카노 (단식유지)", "블랙 아메리카노", "fasting"),
]

GOAL_TAGS = ["체중감량", "항산화", "성기능개선"]

# 100% 집에서 하기 편한 홈트 루틴 5종 (세트별 다중 클릭 체크 지원 · 케겔 제외)
DEFAULT_ROUTINES = [
    {
        "id": "rt_jj",
        "name": "팔벌려뛰기 (피티)",
        "target": "50회 × 2세트",
        "sets": 2,
        "tags": ["체중감량", "항산화"],
        "minutes": 5,
    },
    {
        "id": "rt_sq",
        "name": "맨몸 스쿼트",
        "target": "30회 × 3세트",
        "sets": 3,
        "tags": ["체중감량", "성기능개선"],
        "minutes": 7,
    },
    {
        "id": "rt_bp",
        "name": "버피 테스트",
        "target": "15회 × 2세트",
        "sets": 2,
        "tags": ["체중감량", "항산화"],
        "minutes": 6,
    },
    {
        "id": "rt_cr",
        "name": "바이시클 크런치 (코어 수축·이완)",
        "target": "20회 × 3세트",
        "sets": 3,
        "tags": ["체중감량", "성기능개선"],
        "minutes": 5,
    },
    {
        "id": "rt_br",
        "name": "글루트 브릿지 (힙·코어)",
        "target": "20회 × 2세트",
        "sets": 2,
        "tags": ["성기능개선", "체중감량"],
        "minutes": 5,
    },
]

# 1단계: 건강한 복합 표현 (주스·빵·와인·초콜릿 등의 오탐 방지 + 클린 인정)
CLEAN_COMPOUND_RE = re.compile(
    r"(?:포미\s*)?토마토\s*주스|포미\s*토마토|야채\s*주스|채소\s*주스|해독\s*주스|abc\s*주스|abc주스|"
    r"무가당\s*(?:토마토|야채|채소|레몬|석류|과채)?\s*주스|100%\s*(?:토마토|야채|채소|레몬|석류)?\s*주스|"
    r"착즙\s*(?:토마토|야채|채소|레몬|석류)\s*주스|레몬\s*주스|석류\s*주스|"
    r"(?:레드\s*)?와인\s*식초|사과\s*식초|발사믹\s*식초|애사비|"
    r"통밀\s*빵|호밀\s*빵|위트\s*빵|속\s*판\s*빵|속\s*파기|사워도우|오트밀\s*빵|단백질\s*빵|"
    r"다크\s*초콜릿|카카오\s*닙스",
    re.IGNORECASE,
)

# 1-2단계: 중립 보호 표현 (감점은 막되 단독 가점은 주지 않음)
NEUTRAL_COMPOUND_RE = re.compile(
    r"제로\s*(?:콜라|사이다|탄산|음료|슈거)|무설탕|무가당|저당",
    re.IGNORECASE,
)

# 2단계: 일반 클린·고단백·항산화 식품 키워드
CLEAN_FOOD_RE = re.compile(
    r"알목심|후지|목심|그레스|소고기|한우|듀록|오리|닭가슴살|닭안심|치킨텐더|계란|달걀|두부|연어|고등어|참치|생선|회|오징어|새우|"
    r"샐러드|현미|잡곡|통밀|데체코|오트밀|귀리|채소|잎채소|야채|브로콜리|양배추|토마토|방울토마토|올리브|아보카도|마늘|양파|"
    r"위트|당면\s*제외|반공기|국물\s*반|배추김치|식초|블루베리|라즈베리|베리|견과|아몬드|호두|호박씨|그릭요거트|요거트|포미|소량",
    re.IGNORECASE,
)

# 3단계: 실제 주의 식품 키워드 (보호된 복합 표현 제거 후 검사)
WARN_FOOD_RE = re.compile(
    r"라면|짜파게티|불닭|짜장면|짬뽕|떡볶이|튀김|돈까스|돈가스|피자|햄버거|버거|후라이드|양념치킨|치맥|"
    r"내장|곱창|막창|대창|순대|야식|과자|감자칩|스낵|젤리|사탕|"
    r"식빵|단팥빵|크림빵|소보로|카스테라|페이스트리|크루아상|케이크|도넛|와플|마카롱|쿠키|디저트|아이스크림|밀크\s*초콜릿|"
    r"과일\s*주스|오렌지\s*주스|망고\s*주스|포도\s*주스|가당\s*주스|에이드|스무디|프라푸치노|"
    r"콜라|사이다|탄산음료|밀크티|믹스커피|에너지음료|액상과당|설탕\s*시럽|"
    r"맥주|소주|막걸리|하이볼|위스키|칵테일|와인(?!\s*식초)|음주|술자리",
    re.IGNORECASE,
)

QUALITY_OPTIONS = {
    "auto": "🤖 자동 판정",
    "clean": "🟢 클린·고단백·항산화 (+가점)",
    "normal": "🟡 일반식 (집밥·무난)",
    "warn": "🔴 주의 (고당류·튀김·음주·야식 -감점)",
}


def _now_kst() -> datetime:
    return datetime.now(KST)


def _today_str() -> str:
    return _now_kst().strftime("%Y-%m-%d")


def _normalize_time_str(raw: str, default: str = "") -> str:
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
        hh, mm = 0, 0
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return default
    return f"{hh:02d}:{mm:02d}"


def _time_to_min(hhmm: str) -> int:
    norm = _normalize_time_str(hhmm, default="")
    if not norm:
        return 0
    h, m = map(int, norm.split(":"))
    return h * 60 + m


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


def _infer_routine_sets(r: dict) -> int:
    """루틴의 목표 세트 수 반환 (명시적 sets 필드 우선, 없으면 target 문자열의 'N세트' 파싱, 기본 1)"""
    raw_sets = r.get("sets")
    if raw_sets is not None and not isinstance(raw_sets, bool):
        try:
            n = int(raw_sets)
            if n >= 1:
                return min(20, n)
        except Exception:
            pass
    m = re.search(r"(\d+)\s*세트", str(r.get("target") or ""))
    if m:
        return max(1, min(20, int(m.group(1))))
    return 1


def _get_done_sets(checks: dict, routine: dict) -> int:
    """특정 루틴의 완료 세트 수 반환 (기존 True/False 불리언 기록과 완벽 호환)"""
    target_sets = _infer_routine_sets(routine)
    val = (checks or {}).get(routine["id"])
    if val is True:
        return target_sets
    if val is False or val is None:
        return 0
    try:
        return max(0, min(target_sets, int(val)))
    except Exception:
        return 0


def _clone_default_routines() -> list[dict]:
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "target": r["target"],
            "sets": int(r["sets"]),
            "tags": list(r["tags"]),
            "minutes": r["minutes"],
        }
        for r in DEFAULT_ROUTINES
    ]


def _empty_day_log() -> dict:
    return {
        "sleeps": [],
        "meals": [],
        "cigars": 0,
        "cigarillos": 0,
        "cigarMemo": "",
        "exerciseChecks": {},
        "exercises": [],
        "memo": "",
    }


def _has_any_log_data(log: dict | None) -> bool:
    if not isinstance(log, dict):
        return False
    if log.get("sleeps") or log.get("meals") or log.get("exercises"):
        return True
    if int(log.get("cigars", 0) or 0) > 0 or int(log.get("cigarillos", 0) or 0) > 0:
        return True
    if (log.get("cigarMemo") or "").strip() or (log.get("memo") or "").strip():
        return True
    ex_chk = log.get("exerciseChecks") or {}
    if isinstance(ex_chk, dict):
        for v in ex_chk.values():
            if v is True or (isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0):
                return True
    return False


def _default_state() -> dict:
    return {
        "dailyLogs": {},
        "weightLogs": [],
        "checkups": [],
        "exerciseRoutines": _clone_default_routines(),
        "updatedAt": 0,
    }


def _normalize_routines(routines) -> tuple[list[dict], bool]:
    """레거시 유산소/플랭크 교체, 기본 케겔(rt_kg) 자동 제거, sets 필드 보강 및 ID 유일성 보장"""
    if not isinstance(routines, list) or len(routines) == 0:
        return _clone_default_routines(), False

    changed = False
    out = []
    seen_ids = set()
    for r in routines:
        if not isinstance(r, dict):
            changed = True
            continue
        rid = str(r.get("id") or "")
        # 기본 케겔 항목 자동 제외
        if rid == "rt_kg":
            changed = True
            continue
        if rid in ("rt_wk", "rt_plk"):
            changed = True
            if "rt_cr" in seen_ids:
                continue
            r = {
                "id": "rt_cr",
                "name": "바이시클 크런치 (코어 수축·이완)",
                "target": "20회 × 3세트",
                "sets": 3,
                "tags": ["체중감량", "성기능개선"],
                "minutes": 5,
            }
            rid = "rt_cr"
        r = dict(r)
        inferred_sets = _infer_routine_sets(r)
        if r.get("sets") != inferred_sets:
            r["sets"] = inferred_sets
            changed = True
        if not rid or rid in seen_ids:
            rid = f"rt_{len(out)}_{int(time.time()*1000) % 10000}"
            r["id"] = rid
            changed = True
        seen_ids.add(rid)
        out.append(r)

    if not out:
        return _clone_default_routines(), True
    return out, changed


def _get_routines(state: dict) -> list[dict]:
    routines, changed = _normalize_routines(state.get("exerciseRoutines"))
    state["exerciseRoutines"] = routines
    return routines


def _peek_day_log(state: dict, d_str: str) -> dict:
    """읽기 전용: state['dailyLogs']에 빈 날짜를 억지로 생성하지 않음"""
    raw = (state.get("dailyLogs") or {}).get(d_str)
    if not isinstance(raw, dict):
        return _empty_day_log()
    log = _empty_day_log()
    log.update(raw)
    if not isinstance(log.get("exerciseChecks"), dict):
        log["exerciseChecks"] = {}
    return log


def _ensure_day_log(state: dict, d_str: str) -> dict:
    """쓰기 전용: 실제 기록이 발생할 때만 dailyLogs[d_str]에 등록"""
    logs = state.setdefault("dailyLogs", {})
    if d_str not in logs or not isinstance(logs[d_str], dict):
        logs[d_str] = _empty_day_log()
    log = logs[d_str]
    for k, v in _empty_day_log().items():
        log.setdefault(k, v)
    if not isinstance(log.get("exerciseChecks"), dict):
        log["exerciseChecks"] = {}
    return log


def _classify_meal(meal: dict) -> tuple[str, str]:
    """식사 1건의 품질 등급('fasting' | 'clean' | 'normal' | 'warn')과 판정 근거 반환"""
    if meal.get("isFastingKeep"):
        return "fasting", "단식유지"

    q = meal.get("quality", "auto")
    if q in ("clean", "normal", "warn"):
        lbl_map = {"clean": "수동·클린", "normal": "수동·일반", "warn": "수동·주의"}
        return q, lbl_map[q]

    text = f"{meal.get('menu', '')} {meal.get('note', '')}"

    compound_hits = CLEAN_COMPOUND_RE.findall(text)
    masked_text = CLEAN_COMPOUND_RE.sub(" ", text)
    masked_text = NEUTRAL_COMPOUND_RE.sub(" ", masked_text)

    warn_hits = WARN_FOOD_RE.findall(masked_text)
    if warn_hits:
        return "warn", f"주의감지({warn_hits[0]})"

    if compound_hits:
        return "clean", f"클린감지({compound_hits[0]})"

    clean_hits = CLEAN_FOOD_RE.findall(masked_text)
    if clean_hits:
        return "clean", f"클린감지({clean_hits[0]})"

    return "normal", "일반식"


def _sleep_stats(state: dict, d_str: str) -> dict:
    log = _peek_day_log(state, d_str)
    sleeps = log.get("sleeps", [])
    total = sum(_calc_sleep_min(s.get("start", "00:00"), s.get("end", "00:00")) for s in sleeps)
    has_main = any(s.get("type") == "본수면" for s in sleeps)
    has_nap = any(s.get("type") == "낮잠" for s in sleeps)
    stype = "본수면+낮잠" if (has_main and has_nap) else ("낮잠" if has_nap else "본수면")
    return {"count": len(sleeps), "totalMin": total, "type": stype}


def _fasting_stats(state: dict, d_str: str) -> dict:
    log = _peek_day_log(state, d_str)
    caloric = sorted(
        [m for m in log.get("meals", []) if not m.get("isFastingKeep")],
        key=lambda x: _time_to_min(x.get("time", "00:00")),
    )
    if not caloric:
        return {"fastingMin": None, "eatingWindowMin": None, "firstMeal": None, "lastMeal": None, "nextFastEnd": None}

    first_m = _normalize_time_str(caloric[0].get("time", "12:00"), default=str(caloric[0].get("time", "12:00")))
    last_m = _normalize_time_str(caloric[-1].get("time", "19:00"), default=str(caloric[-1].get("time", "19:00")))
    window_min = (_time_to_min(last_m) - _time_to_min(first_m)) if len(caloric) >= 2 else 0
    next_min = (_time_to_min(last_m) + 960) % 1440
    next_end = f"{next_min // 60:02d}:{next_min % 60:02d}"

    prev_d = (date.fromisoformat(d_str) - timedelta(days=1)).isoformat()
    prev_log = _peek_day_log(state, prev_d)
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


def _exercise_stats(state: dict, d_str: str) -> dict:
    log = _peek_day_log(state, d_str)
    routines = _get_routines(state)
    checks = log.get("exerciseChecks", {})

    done_items = []
    done_sets_total = 0
    target_sets_total = 0
    routine_min_f = 0.0

    for r in routines:
        t_sets = _infer_routine_sets(r)
        d_sets = _get_done_sets(checks, r)
        target_sets_total += t_sets
        done_sets_total += d_sets
        if d_sets >= t_sets:
            done_items.append(r)
        if d_sets > 0:
            routine_min_f += (int(r.get("minutes", 5) or 5)) * (d_sets / t_sets)

    done_cnt = len(done_items)
    total_cnt = len(routines)
    routine_min = int(round(routine_min_f))
    legacy_min = sum(int(x.get("minutes", 0) or 0) for x in log.get("exercises", []))
    total_min = routine_min + legacy_min

    goal_hits = {}
    for g in GOAL_TAGS:
        g_all = [r for r in routines if g in (r.get("tags") or [])]
        g_done = [r for r in done_items if g in (r.get("tags") or [])]
        goal_hits[g] = (len(g_done), len(g_all))

    return {
        "done": done_cnt,
        "total": total_cnt,
        "doneSets": done_sets_total,
        "totalSets": target_sets_total,
        "minutes": total_min,
        "goalHits": goal_hits,
    }


def _evaluate_day(state: dict, d_str: str) -> dict:
    now = _now_kst()
    today_s = _today_str()
    is_today = (d_str == today_s)
    now_min = now.hour * 60 + now.minute

    log = _peek_day_log(state, d_str)
    s_stat = _sleep_stats(state, d_str)
    f_stat = _fasting_stats(state, d_str)
    ex_stat = _exercise_stats(state, d_str)
    cigars = int(log.get("cigars", 0) or 0)
    cigarillos = int(log.get("cigarillos", 0) or 0)

    caloric = sorted(
        [m for m in log.get("meals", []) if not m.get("isFastingKeep")],
        key=lambda x: _time_to_min(x.get("time", "00:00")),
    )
    # 1일 1식(len==1, window==0)도 8시간 식사창 이내로 정상 인정
    within_8h = (f_stat["eatingWindowMin"] is not None and f_stat["eatingWindowMin"] <= 480 and len(caloric) >= 1)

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

    # 2) 식단·단식 (35점 = 단식/시간창 15점 + 음식 품질 20점)
    clean_cnt = 0
    normal_cnt = 0
    warn_cnt = 0
    for m in caloric:
        grade_m, _ = _classify_meal(m)
        if grade_m == "clean":
            clean_cnt += 1
        elif grade_m == "warn":
            warn_cnt += 1
        else:
            normal_cnt += 1

    late_meal = any(_time_to_min(m.get("time", "12:00")) >= 22 * 60 for m in caloric)

    if not caloric:
        diet_score = 25 if is_today else 16
        diet_note = "식사 기록 대기"
        diet_breakdown = "아직 기록된 식사가 없습니다."
    else:
        fast_pts = 10
        if within_8h:
            fast_pts += 3
        elif f_stat["eatingWindowMin"] is not None and f_stat["eatingWindowMin"] > 600:
            fast_pts -= 3
        if f_stat["fastingMin"] is not None and f_stat["fastingMin"] >= 960:
            fast_pts += 2
        if late_meal:
            fast_pts -= 4
        fast_pts = max(2, min(15, fast_pts))

        food_pts = 14 + min(6, clean_cnt * 3) - (warn_cnt * 5)
        food_pts = max(2, min(20, food_pts))

        diet_score = max(6, min(35, fast_pts + food_pts))
        diet_note = f"단식 {fast_pts}/15 · 음식 {food_pts}/20"
        if late_meal:
            rhythm_lbl = "22시 이후 야식 감점"
        elif within_8h and len(caloric) == 1:
            rhythm_lbl = "1일 1식 (단식창 유지)"
        elif within_8h:
            rhythm_lbl = "16:8 달성"
        else:
            rhythm_lbl = "일반 리듬"

        diet_breakdown = (
            f"단식·시간창 **{fast_pts}/15점** ({rhythm_lbl}) + "
            f"음식 품질 **{food_pts}/20점** "
            f"(🟢클린 {clean_cnt} · 🟡일반 {normal_cnt} · 🔴주의 {warn_cnt})"
        )

    # 3) 홈트 체크 (15점 · 세트 클릭 진행도 반영)
    done_c = ex_stat["done"]
    tot_c = max(1, ex_stat["total"])
    done_s = ex_stat.get("doneSets", 0)
    tot_s = max(1, ex_stat.get("totalSets", 1))
    ratio = done_s / tot_s
    if done_c >= 4 or ratio >= 0.75 or ex_stat["minutes"] >= 22:
        ex_score = 15
        ex_note = f"{done_c}/{tot_c} 완료 ✓ ({done_s}/{tot_s}세트)"
    elif done_c >= 2 or ratio >= 0.4 or ex_stat["minutes"] >= 10:
        ex_score = 12
        ex_note = f"{done_c}/{tot_c} 완료 ({done_s}/{tot_s}세트)"
    elif done_c >= 1 or done_s >= 1 or ex_stat["minutes"] >= 4:
        ex_score = 9
        ex_note = f"{done_s}/{tot_s}세트 진행중"
    elif is_today and now_min < 18 * 60:
        ex_score = 11
        ex_note = "오후·식후 예정"
    else:
        ex_score = 6
        ex_note = "운동 미완료"

    # 4) 시가 & 시가릴로 관리 (20점) — 시가 1.0 / 시가릴로 0.4 환산
    cigar_load = cigars * 1.0 + cigarillos * 0.4
    if cigar_load == 0:
        cigar_score = 20
        cigar_note = "휴연 (0개비 · 최적)"
    elif cigar_load <= 0.8:
        cigar_score = 17
        cigar_note = f"시가릴로 {cigarillos}개비 (양호)"
    elif cigar_load <= 1.2:
        cigar_score = 14
        cigar_note = f"시가 {cigars} · 릴로 {cigarillos} (절제)"
    elif cigar_load <= 2.0:
        cigar_score = 10
        cigar_note = f"시가 {cigars} · 릴로 {cigarillos} (주의)"
    else:
        cigar_score = 6
        cigar_note = f"시가 {cigars} · 릴로 {cigarillos} (과다)"

    total = max(0, min(100, sleep_score + diet_score + ex_score + cigar_score))
    grade = "S" if total >= 90 else ("A" if total >= 80 else ("B" if total >= 68 else "C"))

    tips = []
    if within_8h and f_stat["nextFastEnd"]:
        tips.append(f"⏱️ 16:8 단식 유지 — 다음 첫 식사 가능 시각은 **{f_stat['nextFastEnd']}**입니다.")
    if warn_cnt > 0:
        tips.append(f"🥗 주의 식사({warn_cnt}건)가 반영되었습니다. 다음 끼니는 단백질·채소 위주로 밸런스를 맞춰 보세요.")
    if s_stat["count"] > 0 and s_stat["totalMin"] < 420:
        tips.append("😴 수면 7시간 미만입니다. 낮잠 20~30분 또는 취침 시각 앞당기기를 권장합니다.")
    if done_c < 3:
        tips.append("🏃 집에서 하는 홈트(피티·스쿼트·버피·바이시클 크런치·브릿지) 중 최소 3가지 이상 완료해 보세요.")
    if cigar_load > 1.2:
        tips.append("🚬 오늘 흡연량이 기준을 넘겼습니다. 수분 섭취와 항산화 식단(토마토주스·블루베리·잎채소)을 챙겨 주세요.")
    if not tips:
        tips.append("✨ 수면·식단·운동·시가 밸런스가 매우 안정적입니다.")

    return {
        "total": total,
        "grade": grade,
        "sleepScore": sleep_score,
        "sleepNote": sleep_note,
        "dietScore": diet_score,
        "dietNote": diet_note,
        "dietBreakdown": diet_breakdown,
        "exScore": ex_score,
        "exNote": ex_note,
        "cigarScore": cigar_score,
        "cigarNote": cigar_note,
        "tips": tips,
    }


def _bump_reload_ver():
    st.session_state["health_reload_ver"] = int(st.session_state.get("health_reload_ver", 0)) + 1


def _normalize_state(raw: dict | None) -> tuple[dict, bool]:
    state = _default_state()
    if isinstance(raw, dict):
        for k in state:
            if k in raw and raw[k] is not None:
                state[k] = raw[k]
    if not isinstance(state.get("dailyLogs"), dict):
        state["dailyLogs"] = {}
    if not isinstance(state.get("weightLogs"), list):
        state["weightLogs"] = []
    if not isinstance(state.get("checkups"), list):
        state["checkups"] = []
    routines, changed = _normalize_routines(state.get("exerciseRoutines"))
    state["exerciseRoutines"] = routines
    return state, changed


def _load_state(force: bool = False) -> dict:
    if "health_state" in st.session_state and not force:
        return st.session_state["health_state"]

    remote = None
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("health", force=force)
        except Exception as e:
            st.warning(f"구글 시트에서 건강 데이터를 불러오지 못했습니다: {e}")

    state, routines_migrated = _normalize_state(remote)
    st.session_state["health_state"] = state
    if force:
        _bump_reload_ver()
    if routines_migrated and remote is not None and sheet_api.is_configured():
        # 레거시 루틴 교체 시 시트에도 조용히 동기화
        try:
            _save_state(state, "홈트 루틴이 최신 구성으로 자동 업데이트되었습니다.", quiet=True)
        except Exception:
            pass
    return state


def _save_state(
    state: dict,
    msg: str = "건강 기록이 구글 시트에 저장되었습니다.",
    quiet: bool = False,
    background: bool = False,
) -> bool:
    # 아무 기록도 없는 빈 날짜는 정리해서 시트/일간요약 오염 방지
    clean_logs = {
        d_str: l for d_str, l in (state.get("dailyLogs") or {}).items()
        if _has_any_log_data(l)
    }
    state["dailyLogs"] = clean_logs
    state["updatedAt"] = int(time.time() * 1000)
    st.session_state["health_state"] = state
    if sheet_api.is_configured():
        daily_rows = []
        for d_str in sorted(clean_logs.keys(), reverse=True):
            l = _peek_day_log(state, d_str)
            ev = _evaluate_day(state, d_str)
            s_stat = _sleep_stats(state, d_str)
            ex_s = _exercise_stats(state, d_str)
            c_cnt = int(l.get("cigars", 0) or 0)
            r_cnt = int(l.get("cigarillos", 0) or 0)
            smoke_lbl = "0" if (c_cnt == 0 and r_cnt == 0) else f"시가 {c_cnt} / 릴로 {r_cnt}"
            ex_lbl = f"{ex_s['done']}/{ex_s['total']} ({ex_s['minutes']}분)"
            daily_rows.append([
                d_str,
                ev["total"],
                ev["grade"],
                s_stat["totalMin"],
                len(l.get("meals", [])),
                smoke_lbl,
                ex_lbl,
                l.get("memo", ""),
            ])
        if background:
            sheet_api.set_health_async(state, daily_rows)
            if not quiet:
                st.toast(f"⚡ {msg}")
            return True
        try:
            sheet_api.set_health(state, daily_rows)
            if not quiet:
                st.toast(f"☁️ {msg}")
            return True
        except Exception as e:
            if not quiet:
                st.error(f"시트 저장 실패: {e}")
            return False
    else:
        if not quiet:
            st.toast("로컬 세션에 저장되었습니다.")
        return True


# -------------------- 날짜 이동 콜백 --------------------
def _cb_shift_health_date(delta_days: int):
    cur = st.session_state.get("health_sel_date", _now_kst().date())
    st.session_state["health_sel_date"] = cur + timedelta(days=delta_days)


def _cb_set_health_date(target_d: date):
    st.session_state["health_sel_date"] = target_d


def render():
    state = _load_state()
    today_d = _now_kst().date()

    if "health_sel_date" not in st.session_state:
        st.session_state["health_sel_date"] = today_d
    if "health_reload_ver" not in st.session_state:
        st.session_state["health_reload_ver"] = 0

    rver = st.session_state["health_reload_ver"]

    h1, h2 = st.columns([6, 1.5])
    with h1:
        st.subheader("🏥 일간 건강 & 16:8 단식·홈트 트래커")
    with h2:
        if st.button("🔄 시트 새로고침", key="health_refresh", use_container_width=True):
            _load_state(force=True)
            st.rerun()

    hv_tab_labels = {
        "daily": "📋 일간 기록 & 100점 평가",
        "trend": "📊 추이 & 월간 기록표",
        "weight": "⚖️ 체중 관리",
        "checkup": "🩺 건강검진 & 백업",
    }
    active_hv_tab = st.radio(
        "건강 탭",
        list(hv_tab_labels.keys()),
        format_func=lambda k: hv_tab_labels[k],
        horizontal=True,
        label_visibility="collapsed",
        key="health_active_tab",
    )

    # ==================== TAB 1: 일간 기록 ====================
    if active_hv_tab == "daily":
        n1, n2, n3, n4, n5 = st.columns([1, 1, 1, 1.8, 3.2])
        n1.button("◀ 어제", key="h_prev", on_click=_cb_shift_health_date, args=(-1,), use_container_width=True)
        n2.button("오늘", key="h_today", on_click=_cb_set_health_date, args=(today_d,), use_container_width=True)
        n3.button("내일 ▶", key="h_next", on_click=_cb_shift_health_date, args=(1,), use_container_width=True)
        n4.date_input("날짜 이동", label_visibility="collapsed", key="health_sel_date")

        sel_d: date = st.session_state["health_sel_date"]
        sel_str = sel_d.isoformat()
        log = _peek_day_log(state, sel_str)
        routines = _get_routines(state)

        n5.markdown(f"#### {sel_d.year}-{sel_d.month:02d}-{sel_d.day:02d} ({DAY_KO[sel_d.weekday()]})")

        # 100점 평가 카드
        ev = _evaluate_day(state, sel_str)
        with st.container(border=True):
            m1, m2, m3, m4, m5 = st.columns(5)
            m1.metric("종합 건강 점수", f"{ev['total']}점", f"{ev['grade']} 등급")
            m2.metric("😴 수면 (30)", f"{ev['sleepScore']}점", ev["sleepNote"])
            m3.metric("🥗 식단·단식 (35)", f"{ev['dietScore']}점", ev["dietNote"])
            m4.metric("🏃 홈트 루틴 (15)", f"{ev['exScore']}점", ev["exNote"])
            m5.metric("🚬 시가·릴로 (20)", f"{ev['cigarScore']}점", ev["cigarNote"])
            st.caption(f"🔎 식단 점수 내역: {ev['dietBreakdown']}")
            for t in ev["tips"]:
                st.caption(t)

        col_l, col_r = st.columns(2)

        # 좌측: 수면 + 시가/시가릴로 구분 + 홈트 체크리스트
        with col_l:
            # 1) 수면
            with st.container(border=True):
                st.markdown("**😴 수면 기록**")
                for idx, s in enumerate(log["sleeps"]):
                    s_disp_start = _normalize_time_str(s.get("start", "00:00"), default=str(s.get("start", "")))
                    s_disp_end = _normalize_time_str(s.get("end", "00:00"), default=str(s.get("end", "")))
                    dur = _calc_sleep_min(s_disp_start, s_disp_end)
                    sc1, sc2 = st.columns([5, 1])
                    sc1.write(f"• **[{s.get('type', '본수면')}]** {s_disp_start} ~ {s_disp_end} (`{_fmt_hm(dur)}`)")
                    if sc2.button("삭제", key=f"del_slp_{sel_str}_{idx}", use_container_width=True):
                        wlog = _ensure_day_log(state, sel_str)
                        wlog["sleeps"].pop(idx)
                        _save_state(state, "수면 기록을 삭제했습니다.")
                        st.rerun()

                with st.form(f"add_sleep_{sel_str}", clear_on_submit=True):
                    c1, c2, c3 = st.columns(3)
                    s_type = c1.selectbox("구분", ["본수면", "낮잠"])
                    s_start = c2.text_input("취침 (예: 0130)", value="01:30")
                    s_end = c3.text_input("기상 (예: 0830)", value="08:30")
                    if st.form_submit_button("수면 추가", use_container_width=True):
                        norm_start = _normalize_time_str(s_start)
                        norm_end = _normalize_time_str(s_end)
                        if not norm_start or not norm_end:
                            st.error("시간 형식을 확인해 주세요. (예: 0430, 430, 04:30)")
                        else:
                            wlog = _ensure_day_log(state, sel_str)
                            wlog["sleeps"].append({"type": s_type, "start": norm_start, "end": norm_end})
                            _save_state(state, "수면 기록을 저장했습니다.")
                            st.rerun()

            # 2) 시가 vs 시가릴로 2종 구분 카운터
            with st.container(border=True):
                cigars = int(log.get("cigars", 0) or 0)
                cigarillos = int(log.get("cigarillos", 0) or 0)
                load_val = cigars * 1.0 + cigarillos * 0.4
                status_badge = "✨ 휴연 중" if load_val == 0 else f"환산부담 {load_val:.1f} (시가×1 · 릴로×0.4)"
                st.markdown(f"**🚬 시가 · 시가릴로 기록** &nbsp; `{status_badge}`")

                sc_a, sc_b = st.columns(2)
                with sc_a:
                    st.caption("🚬 시가 (Cigar)")
                    ca1, ca2, ca3 = st.columns([1, 1.3, 1])
                    if ca1.button("➖", key=f"cig_m_{sel_str}", use_container_width=True):
                        wlog = _ensure_day_log(state, sel_str)
                        wlog["cigars"] = max(0, cigars - 1)
                        _save_state(state, f"시가 {wlog['cigars']}개비로 저장했습니다.", background=True)
                        st.rerun()
                    ca2.markdown(f"<div style='text-align:center;font-weight:700;padding-top:6px'>{cigars}개비</div>", unsafe_allow_html=True)
                    if ca3.button("➕", key=f"cig_p_{sel_str}", use_container_width=True):
                        wlog = _ensure_day_log(state, sel_str)
                        wlog["cigars"] = cigars + 1
                        _save_state(state, f"시가 {wlog['cigars']}개비로 저장했습니다.", background=True)
                        st.rerun()

                with sc_b:
                    st.caption("🍂 시가릴로 (Cigarillo)")
                    cb1, cb2, cb3 = st.columns([1, 1.3, 1])
                    if cb1.button("➖", key=f"cgr_m_{sel_str}", use_container_width=True):
                        wlog = _ensure_day_log(state, sel_str)
                        wlog["cigarillos"] = max(0, cigarillos - 1)
                        _save_state(state, f"시가릴로 {wlog['cigarillos']}개비로 저장했습니다.", background=True)
                        st.rerun()
                    cb2.markdown(f"<div style='text-align:center;font-weight:700;padding-top:6px'>{cigarillos}개비</div>", unsafe_allow_html=True)
                    if cb3.button("➕", key=f"cgr_p_{sel_str}", use_container_width=True):
                        wlog = _ensure_day_log(state, sel_str)
                        wlog["cigarillos"] = cigarillos + 1
                        _save_state(state, f"시가릴로 {wlog['cigarillos']}개비로 저장했습니다.", background=True)
                        st.rerun()

                cm1, cm2 = st.columns([4.2, 1.2])
                cm_in = cm1.text_input(
                    "시가 메모",
                    value=log.get("cigarMemo", ""),
                    placeholder="예: 다비도프 처칠 1 / 시가릴로 틴 1",
                    label_visibility="collapsed",
                    key=f"cigmemo_{sel_str}_{rver}",
                )
                if cm2.button("메모저장", key=f"save_cm_{sel_str}", use_container_width=True):
                    wlog = _ensure_day_log(state, sel_str)
                    wlog["cigarMemo"] = cm_in.strip()
                    _save_state(state, "시가 메모를 저장했습니다.")
                    st.rerun()

            # 3) 홈트 전용 체크리스트 (단일 클릭 블록 · 세트 수만큼 반복 클릭)
            with st.container(border=True):
                ex_s = _exercise_stats(state, sel_str)
                checks = log["exerciseChecks"]

                eh1, eh2 = st.columns([3.8, 1.8])
                eh1.markdown(
                    f"**🏠 홈트 운동 체크리스트 ({ex_s['done']}/{ex_s['total']} 완료 · {ex_s['doneSets']}/{ex_s['totalSets']}세트)**"
                )
                hide_done = eh2.checkbox("완료 숨기기", value=True, key=f"hide_ex_{sel_str}")

                gh = ex_s["goalHits"]
                st.caption(
                    f"🔥 체중감량 `{gh['체중감량'][0]}/{gh['체중감량'][1]}` · "
                    f"🛡️ 항산화 `{gh['항산화'][0]}/{gh['항산화'][1]}` · "
                    f"⚡ 성기능개선 `{gh['성기능개선'][0]}/{gh['성기능개선'][1]}`"
                )
                st.progress(min(1.0, ex_s["doneSets"] / max(1, ex_s["totalSets"])))

                todo_list = [r for r in routines if _get_done_sets(checks, r) < _infer_routine_sets(r)]
                done_list = [r for r in routines if _get_done_sets(checks, r) >= _infer_routine_sets(r)]

                if not todo_list:
                    st.success("🎉 오늘 홈트 루틴을 모두 완료했습니다!")
                else:
                    for r in todo_list:
                        t_sets = _infer_routine_sets(r)
                        d_sets = _get_done_sets(checks, r)
                        tag_str = " · ".join(r.get("tags") or [])
                        dots = ("●" * d_sets) + ("○" * (t_sets - d_sets))

                        bc, ic = st.columns([1.15, 4.85])
                        btn_lbl = f"{d_sets}/{t_sets}"
                        btn_type = "primary" if d_sets > 0 else "secondary"
                        if bc.button(
                            btn_lbl,
                            key=f"exbtn_{sel_str}_{r['id']}_{rver}",
                            type=btn_type,
                            help=f"클릭할 때마다 +1세트 ({t_sets}회 클릭 시 완료)",
                            use_container_width=True,
                        ):
                            wlog = _ensure_day_log(state, sel_str)
                            next_val = min(t_sets, d_sets + 1)
                            wlog["exerciseChecks"][r["id"]] = next_val
                            toast_msg = (
                                f"🎉 '{r['name']}' {t_sets}/{t_sets}세트 완료!"
                                if next_val >= t_sets
                                else f"💪 '{r['name']}' {next_val}/{t_sets}세트 기록됨"
                            )
                            _save_state(state, toast_msg, background=True)
                            st.rerun()

                        prog_hint = f" &nbsp; <span style='letter-spacing:2px;color:#4f46e5;font-weight:700'>{dots}</span>" if (t_sets > 1 and d_sets > 0) else ""
                        ic.markdown(
                            f"<div style='padding-top:6px'><b>{html.escape(str(r['name']))}</b> — {html.escape(str(r.get('target', '')))}{prog_hint} &nbsp; <code>{html.escape(tag_str)}</code></div>",
                            unsafe_allow_html=True,
                        )

                if done_list:
                    if hide_done:
                        with st.expander(f"✅ 완료하여 지운 운동 ({len(done_list)}개 · 취소하려면 클릭)", expanded=False):
                            for r in done_list:
                                t_sets = _infer_routine_sets(r)
                                tag_str = " · ".join(r.get("tags") or [])
                                bc, ic = st.columns([1.25, 4.75])
                                if bc.button(
                                    f"✅ {t_sets}/{t_sets}",
                                    key=f"exdone_{sel_str}_{r['id']}_{rver}",
                                    help="클릭하면 0세트로 되돌립니다",
                                    use_container_width=True,
                                ):
                                    wlog = _ensure_day_log(state, sel_str)
                                    wlog["exerciseChecks"][r["id"]] = 0
                                    _save_state(state, f"'{r['name']}' 완료를 0세트로 되돌렸습니다.", background=True)
                                    st.rerun()
                                ic.markdown(
                                    f"<div style='padding-top:6px'><s>{html.escape(str(r['name']))} ({html.escape(str(r.get('target', '')))})</s> &nbsp; <code>{html.escape(tag_str)}</code></div>",
                                    unsafe_allow_html=True,
                                )
                    else:
                        st.divider()
                        for r in done_list:
                            t_sets = _infer_routine_sets(r)
                            tag_str = " · ".join(r.get("tags") or [])
                            bc, ic = st.columns([1.25, 4.75])
                            if bc.button(
                                f"✅ {t_sets}/{t_sets}",
                                key=f"exdone_v_{sel_str}_{r['id']}_{rver}",
                                help="클릭하면 0세트로 되돌립니다",
                                use_container_width=True,
                            ):
                                wlog = _ensure_day_log(state, sel_str)
                                wlog["exerciseChecks"][r["id"]] = 0
                                _save_state(state, f"'{r['name']}' 완료를 0세트로 되돌렸습니다.", background=True)
                                st.rerun()
                            ic.markdown(
                                f"<div style='padding-top:6px'><s>{html.escape(str(r['name']))} ({html.escape(str(r.get('target', '')))})</s> &nbsp; <code>{html.escape(tag_str)}</code></div>",
                                unsafe_allow_html=True,
                            )

                with st.expander("⚙️ 홈트 루틴 편집 (추가 · 삭제 · 기본값 복원)", expanded=False):
                    for idx, r in enumerate(routines):
                        rc1, rc2 = st.columns([5, 1])
                        rc1.write(
                            f"• **{r['name']}** ({r.get('target', '')} · {_infer_routine_sets(r)}세트) — {', '.join(r.get('tags', []))}"
                        )
                        if rc2.button("삭제", key=f"del_rt_{r['id']}_{idx}", use_container_width=True):
                            state["exerciseRoutines"].pop(idx)
                            _save_state(state, "운동 루틴 항목을 삭제했습니다.")
                            st.rerun()

                    with st.form("add_routine_item_form", clear_on_submit=True):
                        rn = st.text_input("운동명", placeholder="예: 레그레이즈 / 데드버그 / 팔굽혀펴기")
                        c1, c2, c3 = st.columns([2.2, 1.0, 1.0])
                        rt = c1.text_input("목표 횟수·시간", placeholder="예: 15회 × 3세트")
                        rs = c2.number_input("세트 수", 1, 10, 2)
                        rm = c3.number_input("예상(분)", 1, 120, 5)
                        rtags = st.multiselect("목적 태그", GOAL_TAGS, default=["체중감량"])
                        if st.form_submit_button("루틴 항목 추가", use_container_width=True):
                            if rn.strip():
                                target_str = rt.strip() or f"{int(rs)}세트"
                                state["exerciseRoutines"].append({
                                    "id": f"rt_{int(time.time()*1000)}",
                                    "name": rn.strip(),
                                    "target": target_str,
                                    "sets": int(rs),
                                    "tags": rtags or ["체중감량"],
                                    "minutes": int(rm),
                                })
                                _save_state(state, "새 운동 루틴 항목을 추가했습니다.")
                                st.rerun()

                    if st.button("🔄 기본 홈트 5종으로 초기화", key="reset_default_routines", use_container_width=True):
                        state["exerciseRoutines"] = _clone_default_routines()
                        _save_state(state, "기본 홈트 5종으로 초기화했습니다.")
                        st.rerun()

        # 우측: 식단(음식 품질 정밀 자동판정 + 원클릭 등급 전환) & 16:8 단식 + 메모
        with col_r:
            with st.container(border=True):
                st.markdown("**🥗 식단 (음식 품질 자동반영) & 16:8 단식**")
                f_stat = _fasting_stats(state, sel_str)
                if f_stat["firstMeal"]:
                    st.caption(
                        f"첫 식사: **{f_stat['firstMeal']}** · 마지막 식사: **{f_stat['lastMeal']}** · "
                        f"식사창: **{_fmt_hm(f_stat['eatingWindowMin'])}** · 다음 식사 가능: **{f_stat['nextFastEnd']}**"
                    )

                q_cols = st.columns(2)
                for q_idx, (q_lbl, q_menu, q_qual) in enumerate(QUICK_MEALS):
                    if q_cols[q_idx % 2].button(q_lbl, key=f"qm_{sel_str}_{q_idx}", use_container_width=True):
                        now_hhmm = _now_kst().strftime("%H:%M")
                        is_fast = (q_qual == "fasting")
                        wlog = _ensure_day_log(state, sel_str)
                        wlog["meals"].append({
                            "time": now_hhmm,
                            "menu": q_menu,
                            "isFastingKeep": is_fast,
                            "quality": "auto" if is_fast else q_qual,
                            "note": "",
                        })
                        _save_state(state, f"'{q_menu}' 식단 기록을 저장했습니다.", background=True)
                        st.rerun()

                st.divider()
                sorted_meals = sorted(enumerate(log["meals"]), key=lambda x: _time_to_min(x[1].get("time", "00:00")))
                badge_icon = {"fasting": "☕", "clean": "🟢", "normal": "🟡", "warn": "🔴"}
                cycle_next = {"clean": "normal", "normal": "warn", "warn": "clean"}
                for orig_idx, m in sorted_meals:
                    g_code, g_reason = _classify_meal(m)
                    mc1, mc2, mc3 = st.columns([4.4, 0.9, 0.9])
                    m_disp_time = _normalize_time_str(m.get("time", ""), default=str(m.get("time", "")))
                    mc1.write(f"• **{m_disp_time}** {badge_icon.get(g_code, '🟡')} {m.get('menu')}  `{g_reason}`")
                    if not m.get("isFastingKeep"):
                        if mc2.button("🔄", key=f"tog_meal_{sel_str}_{orig_idx}", help="클린(🟢)→일반(🟡)→주의(🔴) 등급 수동 전환", use_container_width=True):
                            wlog = _ensure_day_log(state, sel_str)
                            wlog["meals"][orig_idx]["quality"] = cycle_next.get(g_code, "clean")
                            _save_state(state, "식사 등급을 변경했습니다.", background=True)
                            st.rerun()
                    if mc3.button("삭제", key=f"del_meal_{sel_str}_{orig_idx}", use_container_width=True):
                        wlog = _ensure_day_log(state, sel_str)
                        wlog["meals"].pop(orig_idx)
                        _save_state(state, "식사 기록을 삭제했습니다.")
                        st.rerun()

                with st.form(f"add_meal_{sel_str}", clear_on_submit=True):
                    c1, c2 = st.columns([1.3, 3.7])
                    m_time = c1.text_input("시각 (예: 1230)", value=_now_kst().strftime("%H:%M"))
                    m_menu = c2.text_input("메뉴 입력", placeholder="예: 포미토마토주스 / 호주산 알목심 / 라면")
                    c3, c4 = st.columns([2.6, 2.4])
                    m_qual = c3.selectbox(
                        "음식 품질 판정",
                        list(QUALITY_OPTIONS.keys()),
                        format_func=lambda k: QUALITY_OPTIONS[k],
                    )
                    m_fast = c4.checkbox("단식 유지 (블랙커피·물 등 0kcal)", value=False)
                    if st.form_submit_button("식사 추가", type="primary", use_container_width=True):
                        norm_mt = _normalize_time_str(m_time)
                        if not norm_mt:
                            st.error("시각 형식을 확인해 주세요. (예: 1230, 930, 12:30)")
                        elif m_menu.strip():
                            wlog = _ensure_day_log(state, sel_str)
                            wlog["meals"].append({
                                "time": norm_mt,
                                "menu": m_menu.strip(),
                                "isFastingKeep": bool(m_fast),
                                "quality": m_qual,
                                "note": "",
                            })
                            _save_state(state, "식사 기록을 저장했습니다.")
                            st.rerun()

            # 일간 메모
            with st.container(border=True):
                st.markdown("**📝 오늘 컨디션 메모**")
                memo_in = st.text_area(
                    "메모",
                    value=log.get("memo", ""),
                    height=90,
                    label_visibility="collapsed",
                    key=f"memo_{sel_str}_{rver}",
                )
                if st.button("메모 저장", key=f"save_memo_{sel_str}", use_container_width=True):
                    wlog = _ensure_day_log(state, sel_str)
                    wlog["memo"] = memo_in
                    _save_state(state, "컨디션 메모를 저장했습니다.")
                    st.rerun()

    # ==================== TAB 2: 추이 & 기록표 ====================
    elif active_hv_tab == "trend":
        dates_14 = [(today_d - timedelta(days=i)).isoformat() for i in range(13, -1, -1)]
        rows = []
        for ds in dates_14:
            ev = _evaluate_day(state, ds)
            ss = _sleep_stats(state, ds)
            ex_s = _exercise_stats(state, ds)
            l = _peek_day_log(state, ds)
            rows.append({
                "날짜": ds[5:],
                "종합점수": ev["total"],
                "등급": ev["grade"],
                "수면(시간)": round(ss["totalMin"] / 60, 1),
                "시가": int(l.get("cigars", 0) or 0),
                "시가릴로": int(l.get("cigarillos", 0) or 0),
                "홈트완료": f"{ex_s['done']}/{ex_s['total']}",
            })
        df = pd.DataFrame(rows)
        st.markdown("#### 📈 최근 14일 종합 건강 점수 추이")
        st.line_chart(df.set_index("날짜")[["종합점수", "수면(시간)"]])
        st.dataframe(df.iloc[::-1], use_container_width=True, hide_index=True)

    # ==================== TAB 3: 체중 관리 ====================
    elif active_hv_tab == "weight":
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
                if wc2.button("삭제", key=f"del_w_{item['date']}_{idx}", use_container_width=True):
                    state["weightLogs"].pop(idx)
                    _save_state(state, "체중 기록을 삭제했습니다.")
                    st.rerun()

    # ==================== TAB 4: 검진 & 백업 ====================
    elif active_hv_tab == "checkup":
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
            try:
                loaded = json.load(up_h)
                if isinstance(loaded, dict):
                    norm, _ = _normalize_state(loaded)
                    _bump_reload_ver()
                    _save_state(norm, "건강 JSON 데이터를 복원하여 시트에 저장했습니다.")
                    st.rerun()
            except Exception as e:
                st.error(f"JSON 복원 실패: {e}")
