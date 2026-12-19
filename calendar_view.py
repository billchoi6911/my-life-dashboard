import calendar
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

DEFAULT_SPEND_CARDS = [
    {"id": "wowri", "name": "우리 WOWRI", "goal": 600000, "noMin": False, "route": "통신·건보·연금·가스"},
    {"id": "seosan", "name": "우체국 서산사랑 체크", "goal": 300000, "noMin": False, "route": "서산 지역 실사용"},
    {"id": "mrlife", "name": "신한 Mr.Life (사업자)", "goal": 500000, "noMin": False, "route": "학원 전기료·공과금"},
    {"id": "onoff", "name": "BC 바로 On&Off", "goal": 600000, "noMin": False, "route": "외식·국세"},
    {"id": "mgs", "name": "하나 MG+S", "goal": 1000000, "noMin": False, "route": "매쓰플랫·기타"},
    {"id": "rpm", "name": "신한 RPM+ Platinum#", "goal": 1000000, "noMin": False, "route": "주유·상품권"},
    {"id": "hipoint", "name": "신한 Hi-Point (개인)", "goal": 1500000, "noMin": False, "route": "아파트 관리비·개인생활비"},
    {"id": "lotte", "name": "롯데 LG헬로비전", "goal": 1000000, "noMin": False, "route": "상품권 100만 기본"},
    {"id": "goat", "name": "BC 바로 GOAT", "goal": 1000000, "noMin": True, "route": "무실적 · 상품권 97.5만 기본"},
]

RPM_VOUCHER_OPTIONS = [0, 700000, 800000, 900000]
RPM_HIPOINT_LINK = {
    0: 0,
    700000: 200000,
    800000: 100000,
    900000: 0,
}


def _default_month_blocks() -> dict:
    """매달 기본 적용되는 고정·선택 블록 상태 (LG헬로비전 100만 · 비씨 GOAT 97.5만 기본 ON)."""
    return {
        "lotteVoucher100": True,
        "goatVoucher975": True,
        "mrlife10": False,
        "rpmVoucher": 0,       # 0 | 700000 | 800000 | 900000
        "wowriIns": False,     # 건강보험·국민연금 442,920원
        "wowriTel": False,     # 통신 70,000원
    }


def _normalize_month_blocks(raw) -> dict:
    b = _default_month_blocks()
    if isinstance(raw, dict):
        if "lotteVoucher100" in raw:
            b["lotteVoucher100"] = bool(raw["lotteVoucher100"])
        if "goatVoucher975" in raw:
            b["goatVoucher975"] = bool(raw["goatVoucher975"])
        if "mrlife10" in raw:
            b["mrlife10"] = bool(raw["mrlife10"])
        if "rpmVoucher" in raw:
            rv = _safe_sp_int(raw["rpmVoucher"], 0)
            b["rpmVoucher"] = rv if rv in RPM_VOUCHER_OPTIONS else 0
        if "wowriIns" in raw:
            b["wowriIns"] = bool(raw["wowriIns"])
        if "wowriTel" in raw:
            b["wowriTel"] = bool(raw["wowriTel"])
    return b


def _resolve_spend_card_ids(cards: list[dict]) -> dict[str, str]:
    """카드 목록의 ID/이름에서 고정·선택 블록 대상 카드 ID를 안전하게 매핑."""
    roles = {"lotte": "", "goat": "", "mrlife": "", "rpm": "", "hipoint": "", "wowri": ""}
    patterns = {
        "lotte": ("lotte", ("헬로비전", "롯데", "lg")),
        "goat": ("goat", ("goat",)),
        "mrlife": ("mrlife", ("mr.life", "mrlife", "미스터라이프")),
        "rpm": ("rpm", ("rpm",)),
        "hipoint": ("hipoint", ("hi-point", "hipoint", "하이포인트")),
        "wowri": ("wowri", ("wowri", "와우리")),
    }
    for role, (exact_id, kws) in patterns.items():
        for c in cards or []:
            cid = str(c.get("id") or "").strip()
            if cid.lower() == exact_id:
                roles[role] = cid
                break
        if not roles[role]:
            for c in cards or []:
                nm = str(c.get("name") or "").lower()
                if any(kw in nm for kw in kws):
                    roles[role] = str(c.get("id") or "").strip()
                    break
    return roles


def _calc_block_breakdown(cards: list[dict], blocks: dict) -> tuple[dict[str, int], dict[str, list[str]]]:
    """현재 선택된 블록으로부터 카드별 (자동 반영 금액, 배지 설명 리스트) 계산."""
    b = _normalize_month_blocks(blocks)
    rmap = _resolve_spend_card_ids(cards)
    amts: dict[str, int] = {}
    labels: dict[str, list[str]] = {}

    def _add(role: str, amount: int, label: str):
        cid = rmap.get(role, "")
        if not cid or amount <= 0:
            return
        amts[cid] = amts.get(cid, 0) + amount
        labels.setdefault(cid, []).append(label)

    if b["lotteVoucher100"]:
        _add("lotte", 1000000, "🎁 상품권 100만")
    if b["goatVoucher975"]:
        _add("goat", 975000, "🎁 상품권 97.5만")
    if b["mrlife10"]:
        _add("mrlife", 100000, "⚡ 10만 블록")
    rv = int(b["rpmVoucher"])
    if rv in (700000, 800000, 900000):
        _add("rpm", rv, f"🎁 상품권 {rv // 10000}만")
        hi_link = RPM_HIPOINT_LINK.get(rv, 0)
        if hi_link > 0:
            _add("hipoint", hi_link, f"🔁 RPM({rv // 10000}만) 연동 상품권 {hi_link // 10000}만")
    if b["wowriIns"]:
        _add("wowri", 442920, "🏥 건보·연금 442,920")
    if b["wowriTel"]:
        _add("wowri", 70000, "📱 통신 7만")

    return amts, labels


def _infer_legacy_blocks(cards: list[dict], entries: dict) -> dict:
    """기존에 blocks 필드 없이 저장된 월(예: 2026-12)의 중복 합산을 막기 위한 초기 블록 추론."""
    b = _default_month_blocks()
    rmap = _resolve_spend_card_ids(cards)
    lotte_id = rmap.get("lotte", "")
    goat_id = rmap.get("goat", "")
    if lotte_id and lotte_id in entries:
        lp = _safe_sp_int((entries.get(lotte_id) or {}).get("plan", 0))
        b["lotteVoucher100"] = (lp == 0 or lp >= 1000000)
    if goat_id and goat_id in entries:
        gp = _safe_sp_int((entries.get(goat_id) or {}).get("plan", 0))
        b["goatVoucher975"] = (gp == 0 or gp >= 975000)
    return b


def _default_spend_state() -> dict:
    return {
        "version": 2,
        "cards": [dict(c) for c in DEFAULT_SPEND_CARDS],
        "months": {},
        "updatedAt": 0,
    }


def _safe_sp_int(val, default: int = 0) -> int:
    try:
        if val is None or pd.isna(val):
            return default
        if isinstance(val, str):
            val = val.replace(",", "").replace("₩", "").strip()
            if not val:
                return default
        return max(0, int(round(float(val))))
    except Exception:
        return default


def _fmt_krw_sp(val: int) -> str:
    n = int(round(float(val or 0)))
    return f"-₩{abs(n):,}" if n < 0 else f"₩{n:,}"


def _shift_ym_str(ym: str, delta: int) -> str:
    try:
        y, m = [int(x) for x in str(ym).split("-")[:2]]
        total = y * 12 + (m - 1) + int(delta)
        ny, nm = divmod(total, 12)
        return f"{ny:04d}-{nm + 1:02d}"
    except Exception:
        return _now_kst().strftime("%Y-%m")


def _normalize_spend_state(raw, fallback_ym: str | None = None) -> dict:
    """기존 단일월 리스트(spending) 및 v2 월별 계획 딕셔너리를 모두 손실 없이 정규화."""
    cur_ym = fallback_ym or _now_kst().strftime("%Y-%m")
    out = _default_spend_state()

    # 케이스 1: 기존 자산 탭의 단일월 9카드 리스트 자동 마이그레이션
    if isinstance(raw, list) and len(raw) > 0:
        cards = []
        entries = {}
        seen_ids = set()
        for idx, c in enumerate(raw):
            if not isinstance(c, dict):
                continue
            cid = str(c.get("id") or f"card_{idx + 1}").strip()
            if cid in seen_ids:
                cid = f"{cid}_{idx + 1}"
            seen_ids.add(cid)
            goal = _safe_sp_int(c.get("goal", 0))
            no_min = bool(c.get("noMin", False))
            actual = _safe_sp_int(c.get("amount", 0))
            est_v = _safe_sp_int(c.get("est", 0))
            plan = est_v if est_v > 0 else (actual if no_min else goal)
            cards.append({
                "id": cid,
                "name": str(c.get("name") or cid).strip(),
                "goal": goal,
                "noMin": no_min,
                "route": str(c.get("route") or "").strip(),
            })
            entries[cid] = {"plan": plan, "actual": actual, "note": ""}
        if cards:
            out["cards"] = cards
            inf_blocks = _infer_legacy_blocks(cards, entries)
            out["months"][cur_ym] = {"memo": "", "blocks": inf_blocks, "entries": entries, "items": []}
        return out

    # 케이스 2: v2 월별 소비 계획 딕셔너리
    if isinstance(raw, dict):
        if isinstance(raw.get("cards"), list) and len(raw["cards"]) > 0:
            cards = []
            seen_ids = set()
            for idx, c in enumerate(raw["cards"]):
                if not isinstance(c, dict):
                    continue
                cid = str(c.get("id") or f"card_{idx + 1}").strip()
                if cid in seen_ids:
                    cid = f"{cid}_{idx + 1}"
                seen_ids.add(cid)
                cards.append({
                    "id": cid,
                    "name": str(c.get("name") or cid).strip(),
                    "goal": _safe_sp_int(c.get("goal", 0)),
                    "noMin": bool(c.get("noMin", False)),
                    "route": str(c.get("route") or "").strip(),
                })
            if cards:
                out["cards"] = cards

        if isinstance(raw.get("months"), dict):
            clean_months = {}
            for ym_k, m_obj in raw["months"].items():
                ym_s = str(ym_k or "").strip()
                if not re.fullmatch(r"\d{4}-\d{2}", ym_s) or not isinstance(m_obj, dict):
                    continue
                entries_in = m_obj.get("entries") if isinstance(m_obj.get("entries"), dict) else {}
                clean_ent = {}
                for cid, ent in entries_in.items():
                    if not isinstance(ent, dict):
                        continue
                    clean_ent[str(cid)] = {
                        "plan": _safe_sp_int(ent.get("plan", 0)),
                        "actual": _safe_sp_int(ent.get("actual", 0)),
                        "note": str(ent.get("note") or "").strip(),
                    }
                items_in = m_obj.get("items") if isinstance(m_obj.get("items"), list) else []
                clean_items = []
                for it_idx, it in enumerate(items_in):
                    if not isinstance(it, dict):
                        continue
                    title = str(it.get("title") or "").strip()
                    if not title:
                        continue
                    clean_items.append({
                        "id": str(it.get("id") or f"spi-{ym_s}-{it_idx}"),
                        "date": str(it.get("date") or "").strip(),
                        "cardId": str(it.get("cardId") or "").strip(),
                        "title": title,
                        "amount": _safe_sp_int(it.get("amount", 0)),
                        "done": bool(it.get("done", False)),
                        "recurring": bool(it.get("recurring", False)),
                        "memo": str(it.get("memo") or "").strip(),
                    })
                if isinstance(m_obj.get("blocks"), dict):
                    norm_blk = _normalize_month_blocks(m_obj["blocks"])
                else:
                    norm_blk = _infer_legacy_blocks(out["cards"], clean_ent)
                clean_months[ym_s] = {
                    "memo": str(m_obj.get("memo") or "").strip(),
                    "blocks": norm_blk,
                    "entries": clean_ent,
                    "items": clean_items,
                }
            out["months"] = clean_months
        elif not raw.get("cards") and raw:
            entries = {}
            for c in out["cards"]:
                cid = c["id"]
                if cid in raw:
                    amt = _safe_sp_int(raw[cid])
                    entries[cid] = {"plan": amt if c["noMin"] else c["goal"], "actual": amt, "note": ""}
            if entries:
                inf_blocks = _infer_legacy_blocks(out["cards"], entries)
                out["months"][cur_ym] = {"memo": "", "blocks": inf_blocks, "entries": entries, "items": []}

        out["updatedAt"] = _safe_sp_int(raw.get("updatedAt", 0))

    return out


def _build_default_month_entries(cards: list[dict], blocks: dict) -> dict:
    """신규 월 기본 계획: 매달 고정 블록(LG헬로비전 100만 · 비씨 GOAT 97.5만) 자동 채움."""
    blk_amts, _ = _calc_block_breakdown(cards, blocks)
    entries = {}
    for cid, amt in blk_amts.items():
        if amt > 0:
            entries[cid] = {"plan": amt, "actual": 0, "note": ""}
    return entries


def _peek_spend_month(spend_state: dict, ym: str) -> dict:
    """읽기 전용: 특정 월의 소비 계획 반환 (신규 월도 LG헬로비전 100만·GOAT 97.5만 기본 채움)."""
    cards = spend_state.get("cards") or []
    raw = (spend_state.get("months") or {}).get(ym)
    if isinstance(raw, dict):
        entries = {k: dict(v) for k, v in (raw.get("entries") or {}).items() if isinstance(v, dict)}
        blocks = _normalize_month_blocks(raw["blocks"]) if isinstance(raw.get("blocks"), dict) else _infer_legacy_blocks(cards, entries)
        blk_amts, _ = _calc_block_breakdown(cards, blocks)
        # 기존 월에 고정 블록 카드 엔트리가 아예 비어 있으면 기본 블록 금액 채움
        for cid, b_amt in blk_amts.items():
            if cid not in entries and b_amt > 0:
                entries[cid] = {"plan": b_amt, "actual": 0, "note": ""}
        return {
            "memo": str(raw.get("memo") or ""),
            "blocks": blocks,
            "entries": entries,
            "items": list(raw.get("items") or []),
        }
    def_blk = _default_month_blocks()
    return {
        "memo": "",
        "blocks": def_blk,
        "entries": _build_default_month_entries(cards, def_blk),
        "items": [],
    }


def _ensure_spend_month(spend_state: dict, ym: str) -> dict:
    """쓰기 전용: 특정 월 객체를 months에 생성(고정 블록 자동 채움 포함) 후 반환."""
    cards = spend_state.get("cards") or []
    months = spend_state.setdefault("months", {})
    if ym not in months or not isinstance(months[ym], dict):
        def_blk = _default_month_blocks()
        months[ym] = {
            "memo": "",
            "blocks": def_blk,
            "entries": _build_default_month_entries(cards, def_blk),
            "items": [],
        }
    m_obj = months[ym]
    m_obj.setdefault("memo", "")
    if not isinstance(m_obj.get("entries"), dict):
        m_obj["entries"] = {}
    if not isinstance(m_obj.get("blocks"), dict):
        m_obj["blocks"] = _infer_legacy_blocks(cards, m_obj["entries"])
    else:
        m_obj["blocks"] = _normalize_month_blocks(m_obj["blocks"])
    blk_amts, _ = _calc_block_breakdown(cards, m_obj["blocks"])
    for cid, b_amt in blk_amts.items():
        if cid not in m_obj["entries"] and b_amt > 0:
            m_obj["entries"][cid] = {"plan": b_amt, "actual": 0, "note": ""}
    if not isinstance(m_obj.get("items"), list):
        m_obj["items"] = []
    return m_obj


def _apply_spend_blocks_change(spend_state: dict, ym: str, new_blocks: dict) -> dict:
    """블록 선택 변경 시 이전 블록 대비 차액(delta)만 각 카드 계획에 정확히 증감 반영 (RPM↔하이포인트 자동 연동)."""
    cards = spend_state.get("cards") or []
    m_obj = _ensure_spend_month(spend_state, ym)
    old_blk = _normalize_month_blocks(m_obj.get("blocks"))
    nxt_blk = _normalize_month_blocks(new_blocks)

    old_amts, _ = _calc_block_breakdown(cards, old_blk)
    new_amts, _ = _calc_block_breakdown(cards, nxt_blk)

    deltas: dict[str, int] = {}
    for cid in set(old_amts.keys()) | set(new_amts.keys()):
        delta = new_amts.get(cid, 0) - old_amts.get(cid, 0)
        if delta != 0:
            ent = m_obj["entries"].setdefault(cid, {"plan": 0, "actual": 0, "note": ""})
            ent["plan"] = max(0, _safe_sp_int(ent.get("plan", 0)) + delta)
            deltas[cid] = delta

    m_obj["blocks"] = nxt_blk
    return deltas


def _bump_spend_ver():
    st.session_state["cal_spend_ver"] = int(st.session_state.get("cal_spend_ver", 0)) + 1


def _load_spend_state(force: bool = False) -> dict:
    if "cal_spend_state" in st.session_state and not force:
        return st.session_state["cal_spend_state"]
    remote = None
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("spending", force=force)
        except Exception as e:
            st.warning(f"소비 계획 데이터를 불러오지 못했습니다: {e}")
    sp = _normalize_spend_state(remote, fallback_ym=_now_kst().strftime("%Y-%m"))
    st.session_state["cal_spend_state"] = sp
    if force:
        _bump_spend_ver()
    return sp


def _save_spend_state(
    spend_state: dict,
    msg: str = "월별 소비 계획이 구글 시트에 저장되었습니다.",
    bump_inputs: bool = False,
    background: bool = False,
) -> bool:
    spend_state["version"] = 2
    spend_state["updatedAt"] = int(time.time() * 1000)
    st.session_state["cal_spend_state"] = spend_state
    if bump_inputs:
        _bump_spend_ver()
    if sheet_api.is_configured():
        if background:
            sheet_api.set_kv_async("spending", spend_state)
            st.toast(f"⚡ {msg}")
            return True
        try:
            sheet_api.set_kv("spending", spend_state)
            st.toast(f"☁️ {msg}")
            return True
        except Exception as e:
            st.error(f"소비 계획 저장 실패: {e}")
            return False
    else:
        st.toast("로컬 세션에 저장되었습니다.")
        return True


def _copy_spend_month_plan(spend_state: dict, src_ym: str, dst_ym: str) -> tuple[bool, str]:
    """src_ym의 블록 선택·카드별 계획·메모 및 매월 반복 예정 항목을 dst_ym으로 복사 (기존 실제결제액은 유지)."""
    src = (spend_state.get("months") or {}).get(src_ym)
    if not isinstance(src, dict):
        return False, f"{src_ym}에 복사할 소비 계획이 없습니다."

    cards = spend_state.get("cards") or []
    src_peek = _peek_spend_month(spend_state, src_ym)
    dst = _ensure_spend_month(spend_state, dst_ym)
    if src_peek.get("memo") and not dst.get("memo"):
        dst["memo"] = str(src_peek.get("memo") or "")
    dst["blocks"] = _normalize_month_blocks(src_peek.get("blocks"))

    src_entries = src_peek.get("entries") or {}
    copied_cards = 0
    for c in cards:
        cid = c["id"]
        se = src_entries.get(cid)
        if not isinstance(se, dict):
            continue
        cur_de = dst["entries"].get(cid) or {"plan": 0, "actual": 0, "note": ""}
        dst["entries"][cid] = {
            "plan": _safe_sp_int(se.get("plan", 0)),
            "actual": _safe_sp_int(cur_de.get("actual", 0)),
            "note": str(se.get("note") or ""),
        }
        copied_cards += 1

    existing_keys = {(x.get("cardId", ""), x.get("title", "")) for x in dst["items"]}
    try:
        dy, dm = [int(x) for x in dst_ym.split("-")[:2]]
        last_d = calendar.monthrange(dy, dm)[1]
    except Exception:
        dy, dm, last_d = _now_kst().year, _now_kst().month, 28

    copied_items = 0
    base_ts = int(time.time() * 1000)
    for idx_i, it in enumerate(src_peek.get("items") or []):
        if not it.get("recurring"):
            continue
        k = (it.get("cardId", ""), it.get("title", ""))
        if k in existing_keys:
            continue
        new_d_str = ""
        old_d = str(it.get("date") or "").strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", old_d):
            day_num = min(int(old_d[8:10]), last_d)
            new_d_str = f"{dy:04d}-{dm:02d}-{day_num:02d}"
        dst["items"].append({
            "id": f"spi-{base_ts}-{idx_i}",
            "date": new_d_str,
            "cardId": str(it.get("cardId") or ""),
            "title": str(it.get("title") or ""),
            "amount": _safe_sp_int(it.get("amount", 0)),
            "done": False,
            "recurring": True,
            "memo": str(it.get("memo") or ""),
        })
        copied_items += 1

    extra = f" · 반복 항목 {copied_items}건 포함" if copied_items else ""
    return True, f"{src_ym} 계획(선택 블록 포함)을 {dst_ym}으로 복사했습니다 (카드 {copied_cards}장{extra})."


def _summarize_spend_month(spend_state: dict, ym: str) -> dict:
    cards = spend_state.get("cards") or []
    m_obj = _peek_spend_month(spend_state, ym)
    entries = m_obj["entries"]

    total_actual = 0
    total_plan = 0
    total_goal = 0
    total_rem_goal = 0
    min_card_cnt = 0
    achieved_cnt = 0
    under_plan_cards = []

    for c in cards:
        cid = c["id"]
        goal = _safe_sp_int(c.get("goal", 0))
        no_min = bool(c.get("noMin", False))
        ent = entries.get(cid) or {}
        act = _safe_sp_int(ent.get("actual", 0))
        pln = _safe_sp_int(ent.get("plan", 0))

        total_actual += act
        total_plan += pln
        if not no_min:
            min_card_cnt += 1
            total_goal += goal
            if act >= goal and goal > 0:
                achieved_cnt += 1
            else:
                total_rem_goal += max(0, goal - act)
            if pln < goal:
                under_plan_cards.append(c["name"])

    return {
        "totalActual": total_actual,
        "totalPlan": total_plan,
        "totalGoal": total_goal,
        "totalRemGoal": total_rem_goal,
        "minCardCnt": min_card_cnt,
        "achievedCnt": achieved_cnt,
        "underPlanCards": under_plan_cards,
        "itemCount": len(m_obj["items"]),
        "memo": m_obj["memo"],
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


def _ensure_calendar_loaded(year: int, force: bool = False):
    """캘린더 상태 + 당해 학원비 납부내역 + 월별 소비 계획을 병렬 1회 왕복으로 동시 로드."""
    t_cache = st.session_state.setdefault("cal_tuition_cache", {})
    need_cal = force or ("cal_state" not in st.session_state)
    need_tui = force or (year not in t_cache)
    need_sp = force or ("cal_spend_state" not in st.session_state)
    if not need_cal and not need_tui and not need_sp:
        return
    if not sheet_api.is_configured():
        st.session_state.setdefault("cal_state", _default_state())
        st.session_state.setdefault("cal_spend_state", _default_spend_state())
        t_cache.setdefault(year, {
            "year": year, "sheetName": f"납부내역({year})", "exists": False,
            "items": [], "error": "", "needsAppsScriptUpdate": False,
        })
        return

    specs = {}
    if need_cal:
        specs["calendar"] = ("kv", "calendar")
    if need_tui:
        specs["tuition"] = ("tuition", int(year))
    if need_sp:
        specs["spending"] = ("kv", "spending")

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

    if need_tui:
        t_res = res_map.get("tuition") or {}
        bundle = {
            "year": year,
            "sheetName": f"납부내역({year})",
            "exists": False,
            "items": [],
            "error": "",
            "needsAppsScriptUpdate": False,
        }
        if t_res.get("ok") and isinstance(t_res.get("data"), dict):
            d = t_res["data"]
            bundle["exists"] = bool(d.get("exists", False))
            bundle["sheetName"] = d.get("sheetName", f"납부내역({year})")
            bundle["items"] = d.get("items", []) or []
        elif not t_res.get("ok"):
            err_s = str(t_res.get("error", ""))
            bundle["error"] = err_s
            if "Unknown action" in err_s:
                bundle["needsAppsScriptUpdate"] = True
        t_cache[year] = bundle

    if need_sp:
        sp_res = res_map.get("spending") or {}
        cur_ym_fb = _now_kst().strftime("%Y-%m")
        if sp_res.get("ok"):
            st.session_state["cal_spend_state"] = _normalize_spend_state(sp_res.get("data"), fallback_ym=cur_ym_fb)
        else:
            st.warning(f"소비 계획 데이터를 불러오지 못했습니다: {sp_res.get('error', '')}")
            st.session_state.setdefault("cal_spend_state", _default_spend_state())
        if force:
            _bump_spend_ver()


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


def _save_state(state: dict, msg: str = "구글 시트에 저장되었습니다.", background: bool = False) -> bool:
    state["updatedAt"] = int(time.time() * 1000)
    st.session_state["cal_state"] = state
    if sheet_api.is_configured():
        if background:
            sheet_api.set_kv_async("calendar", state)
            st.toast(f"⚡ {msg}")
            return True
        try:
            sheet_api.set_kv("calendar", state)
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
    spend_state: dict | None = None,
    inc_spend: bool = True,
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
            if ev.get("date") == ds:
                emoji = FIN_EMOJI.get(cat, "📈")
                out.append({
                    "kind": f"fin_{cat}",
                    "label": f"{emoji} {ev.get('title', '')}",
                    "detail": f"{FIN_CATS.get(cat, '금융')} · {ev.get('memo', '')}".strip(" ·"),
                    "done": False,
                    "ev": ev,
                })

    if inc_spend and isinstance(spend_state, dict):
        m_sp = (spend_state.get("months") or {}).get(ym)
        if isinstance(m_sp, dict):
            card_nm_map = {c["id"]: c.get("name", c["id"]) for c in (spend_state.get("cards") or [])}
            for sp_it in m_sp.get("items") or []:
                if str(sp_it.get("date") or "") == ds:
                    c_nm = card_nm_map.get(sp_it.get("cardId", ""), "")
                    amt_v = _safe_sp_int(sp_it.get("amount", 0))
                    is_done_sp = bool(sp_it.get("done", False))
                    c_part = f"[{c_nm}] " if c_nm else ""
                    m_part = f" · {sp_it['memo']}" if sp_it.get("memo") else ""
                    out.append({
                        "kind": "spend_done" if is_done_sp else "spend",
                        "label": f"{'✅' if is_done_sp else '💳'} {sp_it.get('title', '')} ({amt_v:,}원)",
                        "detail": f"{c_part}소비 계획{m_part}",
                        "done": is_done_sp,
                        "spendItem": sp_it,
                        "spendYm": ym,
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
    tuition_bundle: dict | None = None,
    inc_tuition: bool = True,
    inc_voucher: bool = True,
    spend_state: dict | None = None,
    inc_spend: bool = True,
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
    .tag-spend { background: #ecfeff; color: #155e75; border-left: 3px solid #06b6d4; }
    .tag-spend_done { background: #f0fdf4; color: #166534; border-left: 3px solid #22c55e; }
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
            spend_state=spend_state,
            inc_spend=inc_spend,
        )
        if not is_other and evs:
            event_dates_in_month.append(d)

        js_dow = PY_TO_JS_DOW[d.weekday()]
        acad_b = state.get("academy", {}).get(js_dow, [])
        acad_hint = f"{acad_b[0]['start']}~" if acad_b else ""

        tags_html = []
        for item in evs[:4]:
            kind = item["kind"]
            done_cls = " done" if item.get("done") else ""
            safe_lbl = html.escape(item["label"])
            tags_html.append(f'<div class="mcal-tag tag-{kind}{done_cls}" title="{safe_lbl}">{safe_lbl}</div>')
        if len(evs) > 4:
            tags_html.append(f'<div class="mcal-more">+{len(evs) - 4}개 더보기</div>')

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


def _get_academy_window(acad_blocks: list[dict], prep_min: int = 30) -> tuple[int, int] | None:
    """해당 요일의 학원 체류 시간대(첫 수업 시작 - prep_min ~ 마지막 수업 종료) 반환 (분 단위)"""
    starts = []
    ends = []
    for b in acad_blocks or []:
        sm = _hhmm_to_min(b.get("start", ""))
        em = _hhmm_to_min(b.get("end", ""))
        if sm is not None and em is not None and em > sm:
            starts.append(sm)
            ends.append(em)
    if not starts or not ends:
        return None
    win_start = max(0, min(starts) - max(0, int(prep_min)))
    win_end = max(ends)
    return win_start, win_end


def _is_academy_time(acad_blocks: list[dict], now_dt: datetime, prep_min: int = 30) -> tuple[bool, tuple[int, int] | None]:
    """현재 시각(KST)이 학원 체류 시간대(수업 30분 전 ~ 마지막 수업 종료)인지 판정"""
    win = _get_academy_window(acad_blocks, prep_min)
    if win is None:
        return False, None
    now_m = now_dt.hour * 60 + now_dt.minute
    return (win[0] <= now_m <= win[1]), win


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
                "memo": "자동 연동 · 이 시각부터 학원 모드 자동 전환",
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
        top_badge = " · `🏠 평상시 모드`" if is_top else ""
        th1.markdown(
            f"**🗓️ 매일 시간표 ({DAY_KO[sel_d.weekday()]}요일 · 루틴 {done_cnt}/{tot_cnt} 완료)**{top_badge}"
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


def _render_academy_mode_card(
    state: dict,
    sel_d: date,
    sel_str: str,
    js_dow: str,
    today_d: date,
    wver: int,
    is_top: bool = False,
):
    """학원 모드 — 학생 등원 & 프린트 + 결석예정/보강 연동 카드"""
    k_pfx = "top" if is_top else "bot"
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
        status_extra = f" · 결석 {absent_count}명" if absent_count else ""
        mk_extra = f" · 보강 {mk_done}/{mk_total}명" if mk_total else ""
        top_badge = " · `🟢 학원 운영 중`" if is_top else ""
        sh1.markdown(
            f"**🏫 학원 모드 — 학생 등원 & 프린트 현황 ({DAY_KO[sel_d.weekday()]}요일 · {total_done}/{total_target}명 완료{mk_extra}{status_extra})**{top_badge}"
        )
        if (total_target > 0 or absent_count > 0) and sh2.button("체크 초기화", key=f"rst_stu_{k_pfx}_{sel_str}", use_container_width=True):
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
                            key=f"chk_mk_{k_pfx}_{sel_str}_{ab_key}_{wver}",
                        )
                        if nv != cur_v:
                            checks[chk_key] = nv
                            changed_stu = True
                        if c_b.button(
                            "보강취소",
                            key=f"del_mk_{k_pfx}_{sel_str}_{ab_key}",
                            help="보강 일정만 취소하고 원일정의 결석(보강 없음) 기록은 유지합니다.",
                            use_container_width=True,
                        ):
                            absences[ab_key]["makeupDate"] = ""
                            absences[ab_key]["makeupTime"] = ""
                            checks.pop(chk_key, None)
                            _save_state(state, f"{stu_n} 보강 일정만 취소했습니다 (원일정 결석 유지).")
                            st.rerun()
                    st.divider()

                for s in slots:
                    t_str = s.get("time", "")
                    names = s.get("names", [])
                    st.markdown(f"**🕒 {t_str}**")
                    for idx, name in enumerate(names):
                        ab_key = f"{sel_str}|{t_str}|{name}"
                        is_absent = ab_key in absences

                        if is_absent:
                            r1, r2, r3 = st.columns([3.0, 1.0, 1.0])
                            ab_info = absences[ab_key]
                            mk_d_raw = str(ab_info.get("makeupDate") or "").strip()
                            mk_t_str = str(ab_info.get("makeupTime") or "").strip()
                            ab_note = str(ab_info.get("note") or "").strip()
                            note_suffix = f" · {ab_note}" if ab_note else ""
                            if mk_d_raw:
                                ab_badge = f"결석 → {mk_d_raw[5:]} {mk_t_str} 보강{note_suffix}"
                            else:
                                ab_badge = f"결석 (보강 없음){note_suffix}"
                            r1.markdown(f"🚫 ~~{name}~~ &nbsp; `{ab_badge}`")

                            mk_btn_lbl = "✏️ 보강" if mk_d_raw else "🔁 보강"
                            if r2.button(mk_btn_lbl, key=f"ed_mk_{k_pfx}_{ab_key}_{idx}", use_container_width=True):
                                st.session_state["pending_ab_key"] = ab_key
                                st.session_state["pending_ab_meta"] = {
                                    "origDate": sel_str,
                                    "origTime": t_str,
                                    "student": name,
                                }
                                st.rerun()

                            if r3.button("결석해제", key=f"unab_{k_pfx}_{ab_key}_{idx}", use_container_width=True):
                                del absences[ab_key]
                                if st.session_state.get("pending_ab_key") == ab_key:
                                    st.session_state.pop("pending_ab_key", None)
                                    st.session_state.pop("pending_ab_meta", None)
                                _save_state(state, f"{name} 결석을 해제했습니다.", background=True)
                                st.rerun()
                        else:
                            r1, r2 = st.columns([3.2, 1.8])
                            k = f"{t_str}|{name}"
                            cur_v = bool(checks.get(k, False))
                            nv = r1.checkbox(f"{name} (등원·프린트)", value=cur_v, key=f"stu_{k_pfx}_{sel_str}_{t_str}_{name}_{idx}_{wver}")
                            if nv != cur_v:
                                checks[k] = nv
                                changed_stu = True

                            ab_chk = r2.checkbox("결석", value=False, key=f"ab_chk_{k_pfx}_{ab_key}_{idx}_{wver}")
                            if ab_chk:
                                # 체크 즉시 '결석 (보강 없음)' 상태로 저장 → 보강을 안 눌러도 결석이 유지됨
                                absences[ab_key] = {
                                    "origDate": sel_str,
                                    "origTime": t_str,
                                    "student": name,
                                    "makeupDate": "",
                                    "makeupTime": "",
                                    "note": "",
                                }
                                checks.pop(k, None)
                                st.session_state["pending_ab_key"] = ab_key
                                st.session_state["pending_ab_meta"] = {
                                    "origDate": sel_str,
                                    "origTime": t_str,
                                    "student": name,
                                }
                                _save_state(state, f"{name} 결석 처리됨 (보강 필요 시 우측에서 입력)", background=True)
                                st.rerun()

                if changed_stu:
                    _save_state(state, "출석/프린트 체크가 저장되었습니다.", background=True)
                    st.rerun()

            with right_mk:
                pending_key = st.session_state.get("pending_ab_key")
                pending_meta = st.session_state.get("pending_ab_meta") or {}
                if pending_key and pending_meta.get("origDate") == sel_str and pending_key in absences:
                    cur_ab = absences[pending_key]
                    cur_mk_d_str = str(cur_ab.get("makeupDate") or "").strip()
                    try:
                        def_mk_d = date.fromisoformat(cur_mk_d_str) if cur_mk_d_str else (sel_d + timedelta(days=1))
                    except Exception:
                        def_mk_d = sel_d + timedelta(days=1)
                    def_mk_t = str(cur_ab.get("makeupTime") or "").strip() or pending_meta["origTime"]
                    def_mk_note = str(cur_ab.get("note") or "").strip()

                    with st.container(border=True):
                        st.markdown(f"#### 📝 결석 · 보강 설정 — **{pending_meta['student']}**")
                        st.caption(
                            f"결석 수업: {pending_meta['origDate']} ({pending_meta['origTime']}) · "
                            f"{'현재 보강 ' + cur_mk_d_str + ' ' + def_mk_t if cur_mk_d_str else '✅ 결석(보강 없음)으로 저장됨'}"
                        )
                        with st.form(f"makeup_form_{k_pfx}_{pending_key}_{wver}"):
                            mk_date = st.date_input(
                                "보강 날짜 선택 (보강 있을 때만)",
                                value=def_mk_d,
                                key=f"mk_date_{k_pfx}_{pending_key}_{wver}",
                            )
                            mk_time = st.text_input(
                                "보강 시간 (예: 1600)",
                                value=def_mk_t,
                                key=f"mk_time_{k_pfx}_{pending_key}_{wver}",
                            )
                            mk_note = st.text_input(
                                "결석·보강 메모 (선택)",
                                value=def_mk_note,
                                placeholder="예: 가족 행사, 시험 대비 보강",
                                key=f"mk_note_{k_pfx}_{pending_key}_{wver}",
                            )
                            fc1, fc2 = st.columns(2)
                            save_mk = fc1.form_submit_button("🔁 보강 반영", type="primary", use_container_width=True)
                            no_mk = fc2.form_submit_button("🚫 보강 없음(결석만)", use_container_width=True)

                            if save_mk:
                                norm_mk_t = _normalize_time_str(mk_time, allow_24=False) if mk_time.strip() else pending_meta["origTime"]
                                if not norm_mk_t:
                                    st.error("보강 시간 형식을 확인해 주세요. (예: 1600, 16:00)")
                                else:
                                    absences[pending_key] = {
                                        "origDate": pending_meta["origDate"],
                                        "origTime": pending_meta["origTime"],
                                        "student": pending_meta["student"],
                                        "makeupDate": mk_date.isoformat(),
                                        "makeupTime": norm_mk_t,
                                        "note": mk_note.strip(),
                                    }
                                    checks.pop(f"{pending_meta['origTime']}|{pending_meta['student']}", None)
                                    st.session_state.pop("pending_ab_key", None)
                                    st.session_state.pop("pending_ab_meta", None)
                                    _save_state(
                                        state,
                                        f"{pending_meta['student']} 결석 및 {mk_date.isoformat()} {norm_mk_t} 보강이 반영되었습니다.",
                                    )
                                    st.rerun()

                            if no_mk:
                                absences[pending_key] = {
                                    "origDate": pending_meta["origDate"],
                                    "origTime": pending_meta["origTime"],
                                    "student": pending_meta["student"],
                                    "makeupDate": "",
                                    "makeupTime": "",
                                    "note": mk_note.strip(),
                                }
                                checks.pop(f"{pending_meta['origTime']}|{pending_meta['student']}", None)
                                st.session_state.pop("pending_ab_key", None)
                                st.session_state.pop("pending_ab_meta", None)
                                _save_state(
                                    state,
                                    f"{pending_meta['student']} 보강 없이 결석 처리되었습니다.",
                                    background=True,
                                )
                                st.rerun()
                else:
                    with st.container(border=True):
                        st.markdown("**📌 예정된 보강 일정 전체**")
                        upcoming_abs = sorted(
                            [(k, ab) for k, ab in absences.items() if str(ab.get("makeupDate") or "") >= today_d.isoformat()],
                            key=lambda x: (x[1].get("makeupDate", ""), x[1].get("makeupTime", "")),
                        )
                        if not upcoming_abs:
                            st.caption("왼쪽 학생 옆의 [결석]을 체크하면 즉시 결석(보강 없음)으로 저장되며, 필요 시 이곳에서 보강 날짜와 시간을 추가할 수 있습니다.")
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
                                    key=f"jump_mk_{k_pfx}_{ab_key}",
                                    on_click=_cb_set_today,
                                    args=(mk_target_d,),
                                    use_container_width=True,
                                )


def _sort_student_slots(slots: list[dict]) -> list[dict]:
    return sorted(
        slots,
        key=lambda x: (_hhmm_to_min(x.get("time", "")) if _hhmm_to_min(x.get("time", "")) is not None else 9999, str(x.get("time", ""))),
    )


def _update_student_slot(
    state: dict,
    dow: str,
    orig_time: str,
    new_time_raw: str,
    new_names_raw: str,
) -> tuple[bool, str]:
    """특정 요일·시간대 슬롯의 시간 및 학생 명단을 수정 (다른 기존 시간대와 겹치면 자동 병합)."""
    norm_t = _normalize_time_str(new_time_raw, allow_24=False)
    if not norm_t:
        return False, "시간 형식을 확인해 주세요. (예: 1700, 17:00)"

    names = list(dict.fromkeys(x.strip() for x in str(new_names_raw or "").split(",") if x.strip()))
    students_map = state.setdefault("students", {})
    cur_list = [dict(x, names=list(x.get("names", []))) for x in students_map.get(dow, [])]

    # 기존 orig_time 슬롯 제거
    remaining = [x for x in cur_list if x.get("time") != orig_time]

    if not names:
        students_map[dow] = _sort_student_slots(remaining)
        return True, f"{JS_DOW_LABELS.get(dow, dow)} {orig_time} 시간대에 학생이 없어 삭제했습니다."

    existing_target = next((x for x in remaining if x.get("time") == norm_t), None)
    if existing_target is not None:
        existing_target["names"] = list(dict.fromkeys(existing_target["names"] + names))
        msg = f"{JS_DOW_LABELS.get(dow, dow)} {norm_t} 시간대에 병합하여 수정했습니다."
    else:
        remaining.append({"time": norm_t, "names": names})
        msg = f"{JS_DOW_LABELS.get(dow, dow)} {norm_t} 시간대를 수정했습니다."

    students_map[dow] = _sort_student_slots(remaining)
    return True, msg


def _move_student_slot(
    state: dict,
    src_dow: str,
    src_time: str,
    student_name: str,
    dst_dow: str,
    dst_time_raw: str,
) -> tuple[bool, str]:
    """학생 1명만 기존 시간대에서 빼서 원하는 요일·시간대로 이동 (기존 시간대가 비면 자동 삭제, 대상 시간대가 있으면 병합)."""
    norm_dst_t = _normalize_time_str(dst_time_raw, allow_24=False)
    if not norm_dst_t:
        return False, "이동할 시간 형식을 확인해 주세요. (예: 1830, 18:30)"
    if src_dow == dst_dow and src_time == norm_dst_t:
        return False, "현재와 같은 요일·시간입니다. 다른 요일이나 시간을 입력해 주세요."

    students_map = state.setdefault("students", {})

    # 1) 출발 요일·시간대에서 해당 학생만 제거
    src_list = [dict(x, names=list(x.get("names", []))) for x in students_map.get(src_dow, [])]
    removed = False
    new_src_list = []
    for slot in src_list:
        if slot.get("time") == src_time and student_name in slot["names"]:
            slot["names"] = [n for n in slot["names"] if n != student_name]
            removed = True
            if slot["names"]:
                new_src_list.append(slot)
        else:
            new_src_list.append(slot)

    if not removed:
        return False, f"'{student_name}' 학생을 {JS_DOW_LABELS.get(src_dow, src_dow)} {src_time}에서 찾지 못했습니다."

    students_map[src_dow] = _sort_student_slots(new_src_list)

    # 2) 도착 요일·시간대에 해당 학생 추가 (기존 슬롯 있으면 병합)
    dst_list = [dict(x, names=list(x.get("names", []))) for x in students_map.get(dst_dow, [])]
    target_slot = next((x for x in dst_list if x.get("time") == norm_dst_t), None)
    if target_slot is not None:
        if student_name not in target_slot["names"]:
            target_slot["names"].append(student_name)
    else:
        dst_list.append({"time": norm_dst_t, "names": [student_name]})

    students_map[dst_dow] = _sort_student_slots(dst_list)

    src_lbl = f"{JS_DOW_LABELS.get(src_dow, src_dow)} {src_time}"
    dst_lbl = f"{JS_DOW_LABELS.get(dst_dow, dst_dow)} {norm_dst_t}"
    return True, f"'{student_name}' 학생을 {src_lbl} → {dst_lbl}(으)로 이동했습니다."



def _cb_shift_spend_ym(delta: int):
    cur = st.session_state.get("cal_spend_ym", _now_kst().strftime("%Y-%m"))
    st.session_state["cal_spend_ym"] = _shift_ym_str(cur, delta)


def _cb_set_spend_ym(target_ym: str):
    st.session_state["cal_spend_ym"] = target_ym


def _render_spending_tab(spend_state: dict, today_d: date):
    """월별 9카드 소비 계획 · 고정/선택 블록(RPM↔하이포인트 자동연동) · 실적 추적 · 세부 예정 지출 관리"""
    cur_ym = today_d.strftime("%Y-%m")
    if "cal_spend_ym" not in st.session_state:
        st.session_state["cal_spend_ym"] = cur_ym
    if "cal_spend_ver" not in st.session_state:
        st.session_state["cal_spend_ver"] = 0
    sver = st.session_state["cal_spend_ver"]

    # 선택 가능한 월 목록: 현재월 -3개월 ~ +12개월 + 기존 저장된 월 전체
    ym_set = {_shift_ym_str(cur_ym, d) for d in range(-3, 13)}
    for k_m in (spend_state.get("months") or {}).keys():
        ym_set.add(k_m)
    ym_set.add(st.session_state["cal_spend_ym"])
    ym_opts = sorted(ym_set)

    def _fmt_ym_opt(ym_v: str) -> str:
        tags = []
        if ym_v == cur_ym:
            tags.append("이번달")
        m_d = (spend_state.get("months") or {}).get(ym_v)
        if isinstance(m_d, dict):
            has_p = any(_safe_sp_int(e.get("plan", 0)) > 0 for e in (m_d.get("entries") or {}).values())
            has_a = any(_safe_sp_int(e.get("actual", 0)) > 0 for e in (m_d.get("entries") or {}).values())
            if has_a:
                tags.append("기록됨")
            elif has_p or m_d.get("items"):
                tags.append("계획됨")
        return f"{ym_v} ({' · '.join(tags)})" if tags else ym_v

    # 1) 상단 월 이동 & 빠른 계획 도구 바
    n1, n2, n3, n4, n5, n6 = st.columns([0.9, 2.2, 0.9, 0.9, 1.7, 1.7])
    n1.button("◀ 이전달", key="sp_prev_ym", on_click=_cb_shift_spend_ym, args=(-1,), use_container_width=True)
    sel_ym = n2.selectbox(
        "계획 월 선택",
        options=ym_opts,
        format_func=_fmt_ym_opt,
        label_visibility="collapsed",
        key="cal_spend_ym",
    )
    n3.button("다음달 ▶", key="sp_next_ym", on_click=_cb_shift_spend_ym, args=(1,), use_container_width=True)
    n4.button("이번달", key="sp_cur_ym", on_click=_cb_set_spend_ym, args=(cur_ym,), use_container_width=True)

    prev_ym = _shift_ym_str(sel_ym, -1)
    if n5.button(
        f"📋 {prev_ym} 계획 복사",
        key="sp_copy_prev_btn",
        help="직전 달의 선택 블록·카드별 소비 계획·메모와 매월 반복 지출 항목을 이 달로 복사합니다.",
        use_container_width=True,
    ):
        ok_cp, msg_cp = _copy_spend_month_plan(spend_state, prev_ym, sel_ym)
        if ok_cp:
            _save_spend_state(spend_state, msg_cp, bump_inputs=True)
            st.rerun()
        else:
            st.warning(msg_cp)

    with n6.popover("⚡ 빠른 계획 채우기", use_container_width=True):
        st.caption(f"**{sel_ym}** 카드 계획 일괄 도구")
        if st.button("🎯 기본 목표액으로 계획 채우기", key="sp_fill_goals", use_container_width=True):
            m_obj = _ensure_spend_month(spend_state, sel_ym)
            blk_amts_g, _ = _calc_block_breakdown(spend_state.get("cards") or [], m_obj.get("blocks") or {})
            for c in spend_state.get("cards") or []:
                cid = c["id"]
                cur_e = m_obj["entries"].get(cid) or {"plan": 0, "actual": 0, "note": ""}
                base_g = 0 if c.get("noMin") else _safe_sp_int(c.get("goal", 0))
                m_obj["entries"][cid] = {
                    "plan": max(base_g, blk_amts_g.get(cid, 0)),
                    "actual": _safe_sp_int(cur_e.get("actual", 0)),
                    "note": str(cur_e.get("note") or ""),
                }
            _save_spend_state(spend_state, f"{sel_ym} 카드별 기본 실적 목표액(고정 블록 유지)으로 채웠습니다.", bump_inputs=True)
            st.rerun()

        if st.button("✅ 실제 결제액 = 계획액으로 맞추기", key="sp_match_plan_actual", use_container_width=True):
            m_obj = _ensure_spend_month(spend_state, sel_ym)
            for c in spend_state.get("cards") or []:
                cid = c["id"]
                cur_e = m_obj["entries"].get(cid) or {"plan": 0, "actual": 0, "note": ""}
                pln = _safe_sp_int(cur_e.get("plan", 0))
                m_obj["entries"][cid] = {
                    "plan": pln,
                    "actual": pln,
                    "note": str(cur_e.get("note") or ""),
                }
            _save_spend_state(spend_state, f"{sel_ym} 실제 결제액을 계획액과 동일하게 반영했습니다.", bump_inputs=True)
            st.rerun()

        if st.button("🧹 이달 실제 결제액 0으로 초기화", key="sp_reset_actual", use_container_width=True):
            m_obj = _ensure_spend_month(spend_state, sel_ym)
            for cid, ent in m_obj["entries"].items():
                ent["actual"] = 0
            _save_spend_state(spend_state, f"{sel_ym} 실제 결제액을 0원으로 초기화했습니다.", bump_inputs=True)
            st.rerun()

    # 2) 월간 핵심 KPI 4종
    cards = spend_state.get("cards") or []
    m_peek = _peek_spend_month(spend_state, sel_ym)
    cur_blocks = _normalize_month_blocks(m_peek.get("blocks"))
    entries = m_peek["entries"]
    items_m = m_peek["items"]
    blk_amts, blk_labels = _calc_block_breakdown(cards, cur_blocks)
    summ = _summarize_spend_month(spend_state, sel_ym)

    is_future_m = (sel_ym > cur_ym)
    k1, k2, k3, k4 = st.columns(4)
    k1.metric(
        f"💳 {sel_ym} 실제 결제액",
        _fmt_krw_sp(summ["totalActual"]),
        f"실적 달성 {summ['achievedCnt']}/{summ['minCardCnt']}장",
    )
    plan_diff = summ["totalPlan"] - summ["totalGoal"]
    plan_delta = f"목표 대비 {'+' if plan_diff >= 0 else ''}{_fmt_krw_sp(plan_diff)}"
    k2.metric(
        f"🗓️ {sel_ym} 소비 계획 합계",
        _fmt_krw_sp(summ["totalPlan"]),
        plan_delta,
    )
    k3.metric(
        "⏳ 실적 채우기 잔여",
        _fmt_krw_sp(summ["totalRemGoal"]),
        "✅ 전 카드 달성!" if summ["totalRemGoal"] == 0 else f"조건 목표 {_fmt_krw_sp(summ['totalGoal'])}",
    )
    under_cnt = len(summ["underPlanCards"])
    k4.metric(
        "📋 계획 충족 여부",
        "전 카드 충족 ✓" if under_cnt == 0 else f"계획 미달 {under_cnt}장",
        f"세부 예정 {summ['itemCount']}건" if under_cnt == 0 else ", ".join(summ["underPlanCards"][:2]),
        delta_color="normal" if under_cnt == 0 else "inverse",
    )

    # 3) 🧱 이달 고정 · 선택 소비 블록 패널 (클릭 즉시 카드 계획 증감 · RPM ↔ 하이포인트 자동 연동)
    with st.container(border=True):
        blk_tot = sum(blk_amts.values())
        st.markdown(f"**🧱 {sel_ym} 고정 · 선택 소비 블록** &nbsp; `현재 블록 합계 ₩{blk_tot:,}`")
        st.caption("체크·선택 즉시 아래 카드의 **계획 금액**에 자동 증감 반영됩니다. (LG헬로비전 100만 · 비씨 GOAT 97.5만은 매달 기본 채움)")

        bc1, bc2, bc3 = st.columns([1.15, 1.55, 1.30])
        with bc1:
            st.markdown("**🎁 매달 기본 고정 상품권**")
            new_lotte_v = st.checkbox(
                "LG 헬로비전 · 상품권 100만원",
                value=cur_blocks["lotteVoucher100"],
                key=f"sp_blk_lotte_{sel_ym}_{sver}",
            )
            new_goat_v = st.checkbox(
                "BC GOAT · 상품권 975,000원",
                value=cur_blocks["goatVoucher975"],
                key=f"sp_blk_goat_{sel_ym}_{sver}",
            )

        with bc2:
            st.markdown("**🔁 RPM 상품권 선택 → 하이포인트 자동 연동**")
            rpm_fmt = {
                0: "미선택",
                700000: "70만 (하이+20만)",
                800000: "80만 (하이+10만)",
                900000: "90만 (하이+0)",
            }
            cur_rv = cur_blocks["rpmVoucher"] if cur_blocks["rpmVoucher"] in RPM_VOUCHER_OPTIONS else 0
            new_rpm_v = st.radio(
                "RPM 상품권 선택",
                options=RPM_VOUCHER_OPTIONS,
                index=RPM_VOUCHER_OPTIONS.index(cur_rv),
                format_func=lambda v: rpm_fmt[v],
                horizontal=True,
                label_visibility="collapsed",
                key=f"sp_blk_rpm_{sel_ym}_{sver}",
            )
            hi_auto_v = RPM_HIPOINT_LINK.get(new_rpm_v, 0)
            if new_rpm_v > 0:
                st.caption(f"→ 신한 RPM **+{new_rpm_v:,}원** · 신한 Hi-Point **+{hi_auto_v:,}원** 자동 배정")
            else:
                st.caption("70만 선택 시 하이포인트 +20만 / 80만 선택 시 하이포인트 +10만 자동 반영")

        with bc3:
            st.markdown("**📌 와우리 · 미스터라이프 선택 블록**")
            new_wowri_ins = st.checkbox(
                "와우리 · 건강보험·국민연금 (442,920원)",
                value=cur_blocks["wowriIns"],
                key=f"sp_blk_wins_{sel_ym}_{sver}",
            )
            new_wowri_tel = st.checkbox(
                "와우리 · 통신비 (70,000원)",
                value=cur_blocks["wowriTel"],
                key=f"sp_blk_wtel_{sel_ym}_{sver}",
            )
            new_mrlife_10 = st.checkbox(
                "미스터라이프 · 10만원 블록 (100,000원)",
                value=cur_blocks["mrlife10"],
                key=f"sp_blk_mr10_{sel_ym}_{sver}",
            )

        new_blocks_candidate = {
            "lotteVoucher100": bool(new_lotte_v),
            "goatVoucher975": bool(new_goat_v),
            "mrlife10": bool(new_mrlife_10),
            "rpmVoucher": int(new_rpm_v),
            "wowriIns": bool(new_wowri_ins),
            "wowriTel": bool(new_wowri_tel),
        }
        if new_blocks_candidate != cur_blocks:
            _apply_spend_blocks_change(spend_state, sel_ym, new_blocks_candidate)
            if new_blocks_candidate["rpmVoucher"] != cur_blocks["rpmVoucher"]:
                rv_now = new_blocks_candidate["rpmVoucher"]
                hi_now = RPM_HIPOINT_LINK.get(rv_now, 0)
                if rv_now > 0:
                    toast_m = f"{sel_ym} RPM 상품권 {rv_now // 10000}만 반영 (하이포인트 +{hi_now // 10000}만 자동 연동)"
                else:
                    toast_m = f"{sel_ym} RPM 상품권 선택을 해제했습니다."
            else:
                toast_m = f"{sel_ym} 선택 블록을 카드 계획에 즉시 반영했습니다."
            _save_spend_state(spend_state, toast_m, bump_inputs=True, background=True)
            st.rerun()

    # 카드별 세부 예정 항목 합계 맵 (참고 표시용)
    item_sum_by_card: dict[str, int] = {}
    for it in items_m:
        cid_i = str(it.get("cardId") or "")
        if cid_i:
            item_sum_by_card[cid_i] = item_sum_by_card.get(cid_i, 0) + _safe_sp_int(it.get("amount", 0))

    # 4) 카드별 월간 계획 · 실제 결제 입력 폼
    mode_hint = (
        f"**{sel_ym} (미래 월 계획 모드):** 위 블록에 더해 추가 지출이 있으면 각 카드의 **계획 금액**과 메모를 입력한 뒤 저장하세요."
        if is_future_m
        else f"**{sel_ym}:** 카드별 **계획 금액**과 **실제 결제액**을 수정한 뒤 하단 저장 버튼을 누르세요. (GOAT 카드는 무실적 100만원 한도형)"
    )
    st.caption(mode_hint)

    with st.form(f"cal_spend_form_{sel_ym}_{sver}"):
        edited_entries = {}
        for idx, c in enumerate(cards):
            cid = c["id"]
            goal = _safe_sp_int(c.get("goal", 0))
            no_min = bool(c.get("noMin", False))
            cur_e = entries.get(cid) or {}
            cur_plan = _safe_sp_int(cur_e.get("plan", 0))
            cur_actual = _safe_sp_int(cur_e.get("actual", 0))
            cur_note = str(cur_e.get("note") or "")
            item_sum = item_sum_by_card.get(cid, 0)
            c_blk_tags = blk_labels.get(cid, [])

            with st.container(border=True):
                r1, r2, r3, r4 = st.columns([2.7, 1.5, 1.5, 2.3])
                tag = "무실적·한도형" if no_min else f"목표 {goal:,}원"
                r1.markdown(f"**{c['name']}** &nbsp; `{tag}`")
                cap_parts = []
                if c.get("route"):
                    cap_parts.append(c["route"])
                if c_blk_tags:
                    cap_parts.append("🧱 " + " + ".join(c_blk_tags))
                if item_sum > 0:
                    cap_parts.append(f"📌세부합계 ₩{item_sum:,}")
                if cap_parts:
                    r1.caption(" · ".join(cap_parts))

                in_plan = r2.number_input(
                    "계획 금액(원)",
                    min_value=0,
                    max_value=50000000,
                    value=cur_plan,
                    step=10000,
                    key=f"sp_pln_{sel_ym}_{cid}_{idx}_{sver}",
                )
                in_actual = r3.number_input(
                    "실제 결제액(원)",
                    min_value=0,
                    max_value=50000000,
                    value=cur_actual,
                    step=10000,
                    key=f"sp_act_{sel_ym}_{cid}_{idx}_{sver}",
                )

                with r4:
                    if no_min:
                        pct = min(1.0, cur_actual / goal) if goal > 0 else 1.0
                        st.write(f"한도 {pct * 100:.0f}% 사용 · 계획 ₩{cur_plan:,}")
                        st.progress(pct)
                    else:
                        act_pct = min(1.0, cur_actual / goal) if goal > 0 else 1.0
                        pln_pct = min(1.0, cur_plan / goal) if goal > 0 else 1.0
                        rem_act = max(0, goal - cur_actual)
                        rem_pln = max(0, goal - cur_plan)
                        if rem_act == 0 and goal > 0:
                            st.write(f"✅ 실적 달성! (계획 ₩{cur_plan:,})")
                            st.progress(1.0)
                        elif is_future_m and cur_actual == 0:
                            if rem_pln == 0 and goal > 0:
                                st.write(f"🗓️ 계획 충족 (₩{cur_plan:,})")
                            else:
                                st.write(f"⚠️ 계획 부족 (-₩{rem_pln:,})")
                            st.progress(pln_pct)
                        else:
                            pln_tag = "계획✓" if rem_pln == 0 else f"계획-{rem_pln:,}"
                            st.write(f"잔여 ₩{rem_act:,} · `{pln_tag}`")
                            st.progress(act_pct)

                in_note = st.text_input(
                    "이달 계획 메모",
                    value=cur_note,
                    placeholder="예: 상품권 50만 + 주유 50만, 자동차보험, 타이어 교체 등",
                    label_visibility="collapsed",
                    key=f"sp_nt_{sel_ym}_{cid}_{idx}_{sver}",
                )

                edited_entries[cid] = {
                    "plan": int(in_plan),
                    "actual": int(in_actual),
                    "note": in_note.strip(),
                }

        m_memo_in = st.text_input(
            f"📝 {sel_ym} 월간 소비 총괄 메모 (선택)",
            value=m_peek["memo"],
            placeholder="예: 1월 부가세 분납 · 설 선물 지출 · 상품권 교환 배분",
            key=f"sp_mmemo_{sel_ym}_{sver}",
        )

        if st.form_submit_button(f"💾 {sel_ym} 카드 계획 · 실적 시트 저장", type="primary", use_container_width=True):
            m_obj = _ensure_spend_month(spend_state, sel_ym)
            m_obj["entries"] = edited_entries
            m_obj["memo"] = m_memo_in.strip()
            _save_spend_state(spend_state, f"{sel_ym} 카드 계획 및 실적을 저장했습니다.", bump_inputs=True)
            st.rerun()

    st.divider()

    # 5) 이달 세부 예정 소비 항목 (날짜 지정 시 월간 달력 · 오늘 일정에도 자동 표시!)
    with st.container(border=True):
        ih1, ih2 = st.columns([4.2, 2.0])
        ih1.markdown(f"#### 📌 {sel_ym} 세부 예정 지출 목록 ({len(items_m)}건 · 달력 자동 연동)")
        if items_m and ih2.button(
            "🧮 블록+세부 합계 → 계획 반영",
            key=f"sp_apply_items_plan_{sel_ym}",
            help="선택된 고정·선택 블록 금액과 아래 세부 예정 지출의 카드별 합계를 각 카드 '계획 금액'에 자동 반영합니다.",
            use_container_width=True,
        ):
            m_obj = _ensure_spend_month(spend_state, sel_ym)
            for cid_k, tot_v in item_sum_by_card.items():
                cur_e = m_obj["entries"].get(cid_k) or {"plan": 0, "actual": 0, "note": ""}
                m_obj["entries"][cid_k] = {
                    "plan": int(blk_amts.get(cid_k, 0) + tot_v),
                    "actual": _safe_sp_int(cur_e.get("actual", 0)),
                    "note": str(cur_e.get("note") or ""),
                }
            _save_spend_state(spend_state, f"블록+세부 지출 합계를 {sel_ym} 카드 계획에 반영했습니다.", bump_inputs=True)
            st.rerun()

        st.caption("특정 날짜에 결제할 큰 지출(타이어 교체·세금·상품권·보험료 등)을 등록하면 **📆 월간 달력**과 **⏰ 오늘**에도 함께 표시됩니다.")

        card_id_list = [c["id"] for c in cards]
        card_lbl_map = {c["id"]: c["name"] for c in cards}

        try:
            sy, sm = [int(x) for x in sel_ym.split("-")[:2]]
            def_item_date = today_d if sel_ym == cur_ym else date(sy, sm, 1)
        except Exception:
            def_item_date = today_d

        with st.form(f"add_spend_item_{sel_ym}_{sver}", clear_on_submit=True):
            ic1, ic2, ic3, ic4 = st.columns([1.4, 2.0, 2.2, 1.4])
            sp_i_date = ic1.date_input("결제 예정일", value=def_item_date)
            sp_i_card = ic2.selectbox("사용 카드", options=card_id_list, format_func=lambda cid: card_lbl_map.get(cid, cid))
            sp_i_title = ic3.text_input("지출 항목명", placeholder="예: 타이어 교체 / 아파트 관리비 / 부가세")
            sp_i_amt = ic4.number_input("예상 금액(원)", min_value=0, max_value=50000000, value=100000, step=10000)
            ic5, ic6, ic7 = st.columns([3.4, 1.4, 1.4])
            sp_i_memo = ic5.text_input("메모 (선택)", placeholder="예: 할부/일시불, 결제처 등")
            sp_i_rec = ic6.checkbox("매월 반복(복사 시 포함)", value=False)
            with ic7:
                st.write("")
                add_sp_it = st.form_submit_button("➕ 항목 추가", type="primary", use_container_width=True)

            if add_sp_it and sp_i_title.strip() and sp_i_amt > 0:
                target_item_ym = sp_i_date.strftime("%Y-%m")
                m_obj = _ensure_spend_month(spend_state, target_item_ym)
                m_obj["items"].append({
                    "id": f"spi-{int(time.time() * 1000)}",
                    "date": sp_i_date.isoformat(),
                    "cardId": sp_i_card,
                    "title": sp_i_title.strip(),
                    "amount": int(sp_i_amt),
                    "done": False,
                    "recurring": bool(sp_i_rec),
                    "memo": sp_i_memo.strip(),
                })
                _save_spend_state(spend_state, f"'{sp_i_title.strip()}' ({target_item_ym}) 지출 계획을 추가했습니다.", bump_inputs=True)
                st.rerun()

        if not items_m:
            st.caption(f"{sel_ym}에 등록된 세부 예정 지출이 없습니다.")
        else:
            sorted_sp_items = sorted(items_m, key=lambda x: (bool(x.get("done")), x.get("date", ""), x.get("title", "")))
            for it_idx, sp_it in enumerate(sorted_sp_items):
                sp_id = sp_it.get("id", f"row_{it_idx}")
                is_done_sp = bool(sp_it.get("done", False))
                c_nm = card_lbl_map.get(sp_it.get("cardId", ""), sp_it.get("cardId", ""))
                amt_v = _safe_sp_int(sp_it.get("amount", 0))
                rec_tag = " · `🔁 매월반복`" if sp_it.get("recurring") else ""
                strike = "~~" if is_done_sp else ""
                sc1, sc2, sc3 = st.columns([4.4, 1.5, 0.7])
                sc1.markdown(
                    f"• `{sp_it.get('date', sel_ym)}` **{c_nm}** — {strike}**{sp_it.get('title', '')}** (`₩{amt_v:,}`){strike}{rec_tag}"
                )
                if sp_it.get("memo"):
                    sc1.caption(f"  {sp_it['memo']}")

                btn_lbl = "↩️ 취소(-실제)" if is_done_sp else "✅ 결제(+실제)"
                if sc2.button(
                    btn_lbl,
                    key=f"sp_it_tog_{sel_ym}_{sp_id}_{it_idx}",
                    type="secondary" if is_done_sp else "primary",
                    help="클릭 시 완료 상태를 바꾸고 해당 카드의 실제 결제액에도 금액을 자동 가감합니다.",
                    use_container_width=True,
                ):
                    m_obj = _ensure_spend_month(spend_state, sel_ym)
                    tgt = next((x for x in m_obj["items"] if x.get("id") == sp_id), None)
                    if tgt is not None:
                        new_done = not bool(tgt.get("done", False))
                        tgt["done"] = new_done
                        cid_t = str(tgt.get("cardId") or "")
                        if cid_t:
                            ent_t = m_obj["entries"].setdefault(cid_t, {"plan": 0, "actual": 0, "note": ""})
                            cur_a = _safe_sp_int(ent_t.get("actual", 0))
                            ent_t["actual"] = (cur_a + amt_v) if new_done else max(0, cur_a - amt_v)
                        _save_spend_state(
                            spend_state,
                            f"'{tgt['title']}' {'결제 완료(+실제 반영)' if new_done else '완료 취소(-실제 차감)'} 저장!",
                            bump_inputs=True,
                        )
                        st.rerun()

                if sc3.button("🗑️", key=f"sp_it_del_{sel_ym}_{sp_id}_{it_idx}", use_container_width=True):
                    m_obj = _ensure_spend_month(spend_state, sel_ym)
                    m_obj["items"] = [x for x in m_obj["items"] if x.get("id") != sp_id]
                    _save_spend_state(spend_state, "세부 지출 항목을 삭제했습니다.", bump_inputs=True)
                    st.rerun()

    # 6) 월별 소비 계획 · 실적 전체 요약표 (미리 세운 미래 월 한눈에 비교)
    saved_yms = sorted((spend_state.get("months") or {}).keys())
    if saved_yms:
        with st.expander(f"📊 월별 소비 계획 · 실적 비교표 ({len(saved_yms)}개월 기록)", expanded=(len(saved_yms) >= 2)):
            ov_rows = []
            for ym_k in saved_yms:
                s_k = _summarize_spend_month(spend_state, ym_k)
                ov_rows.append({
                    "월": ym_k,
                    "계획 합계": s_k["totalPlan"],
                    "실제 결제액": s_k["totalActual"],
                    "실적 달성": f"{s_k['achievedCnt']}/{s_k['minCardCnt']}장",
                    "실적 잔여": s_k["totalRemGoal"],
                    "계획 미달 카드": "모두 충족 ✓" if not s_k["underPlanCards"] else ", ".join(s_k["underPlanCards"]),
                    "메모": s_k["memo"],
                })
            df_sp_ov = pd.DataFrame(ov_rows)
            if len(ov_rows) >= 2:
                st.bar_chart(df_sp_ov.set_index("월")[["계획 합계", "실제 결제액"]])
            df_disp = df_sp_ov.copy()
            for col_c in ("계획 합계", "실제 결제액", "실적 잔여"):
                df_disp[col_c] = df_disp[col_c].map(_fmt_krw_sp)
            st.dataframe(df_disp, use_container_width=True, hide_index=True)

    # 7) 보유 카드 목록 마스터 편집
    with st.expander("⚙️ 보유 카드 목록 · 실적 목표액 편집 (추가 · 수정 · 삭제)", expanded=False):
        st.caption("카드를 새로 발급하거나 해지·목표 실적이 바뀔 때 여기서 수정하세요. (모든 월에 공통 적용)")
        card_df = pd.DataFrame([
            {
                "ID": c.get("id", ""),
                "카드명": c.get("name", ""),
                "목표실적(원)": _safe_sp_int(c.get("goal", 0)),
                "무실적형": bool(c.get("noMin", False)),
                "주사용처": c.get("route", ""),
            }
            for c in cards
        ])
        ed_cards = st.data_editor(
            card_df,
            num_rows="dynamic",
            use_container_width=True,
            hide_index=True,
            column_config={
                "ID": st.column_config.TextColumn("고유ID (비우면 자동생성)"),
                "카드명": st.column_config.TextColumn("카드명"),
                "목표실적(원)": st.column_config.NumberColumn("목표 실적(원)", min_value=0, step=100000),
                "무실적형": st.column_config.CheckboxColumn("무실적·한도형"),
                "주사용처": st.column_config.TextColumn("주 사용처 메모"),
            },
            key=f"cal_ed_cards_{sver}",
        )
        if st.button("💾 보유 카드 목록 저장", type="primary", key="cal_save_cards_master"):
            new_cards = []
            used_ids = set()
            for idx_c, r in ed_cards.iterrows():
                nm = "" if pd.isna(r.get("카드명")) else str(r.get("카드명", "")).strip()
                if not nm:
                    continue
                cid = "" if pd.isna(r.get("ID")) else str(r.get("ID", "")).strip()
                if not cid or cid in used_ids:
                    cid = f"card_{idx_c + 1}_{int(time.time()) % 1000}"
                used_ids.add(cid)
                new_cards.append({
                    "id": cid,
                    "name": nm,
                    "goal": _safe_sp_int(r.get("목표실적(원)", 0)),
                    "noMin": False if pd.isna(r.get("무실적형")) else bool(r.get("무실적형")),
                    "route": "" if pd.isna(r.get("주사용처")) else str(r.get("주사용처", "")).strip(),
                })
            if new_cards:
                spend_state["cards"] = new_cards
                _save_spend_state(spend_state, f"보유 카드 목록 ({len(new_cards)}장)을 저장했습니다.", bump_inputs=True)
                st.rerun()

def render():
    now = _now_kst()
    today_d = now.date()
    _ensure_calendar_loaded(today_d.year, force=False)
    state = _load_state()
    spend_state = _load_spend_state()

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

    h1, h2 = st.columns([6, 1.5])
    with h1:
        st.subheader("📅 나의 D-Day · 학원 · 금융 · 소비 캘린더")
    with h2:
        if st.button("🔄 시트 새로고침", key="cal_refresh", use_container_width=True):
            st.session_state["cal_tuition_cache"] = {}
            _ensure_calendar_loaded(today_d.year, force=True)
            st.rerun()

    if cur_tuition.get("needsAppsScriptUpdate"):
        st.warning(
            "⚙️ **학원비 납부내역 자동 연동을 위해 Apps Script 업데이트가 필요합니다.** "
            "최신 `apps_script_code.txt`를 구글 Apps Script에 붙여넣고 **[배포 → 배포 관리 → 새 버전으로 배포]**를 완료한 뒤 **[🔄 시트 새로고침]**을 눌러 주세요."
        )

    tuition_tab_lbl = f"💰 원비 납부 (미납 {len(overdue_list)}건)" if overdue_list else "💰 원비 납부"
    v_pending_all = [
        v for v in state.get("vouchers", [])
        if v.get("status") not in ("교환완료", "취소")
    ]
    voucher_tab_lbl = f"🎫 상품권 교환 ({len(v_pending_all)}건)" if v_pending_all else "🎫 상품권 교환"

    cur_sp_summ = _summarize_spend_month(spend_state, today_d.strftime("%Y-%m"))
    spend_tab_lbl = f"💳 소비 계획 ({cur_sp_summ['achievedCnt']}/{cur_sp_summ['minCardCnt']})" if cur_sp_summ["minCardCnt"] > 0 else "💳 소비 계획"

    cal_tab_labels = {
        "today": "⏰ 오늘",
        "month": "📆 월간 달력",
        "spend": spend_tab_lbl,
        "tuition": tuition_tab_lbl,
        "voucher": voucher_tab_lbl,
        "dday": f"⏳ D-Day ({len(state['personal'])})",
        "fin": f"📈 금융 ({len(state['finance'])})",
        "cfg": "⚙️ 시간표·데이터 관리",
    }
    active_cal_tab = st.radio(
        "캘린더 탭",
        list(cal_tab_labels.keys()),
        format_func=lambda k: cal_tab_labels[k],
        horizontal=True,
        label_visibility="collapsed",
        key="cal_active_tab",
    )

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

        # 학원 운영 시간 자동 판정 (출근 준비 N분 전 ~ 마지막 수업 종료)
        acad_blocks = state.get("academy", {}).get(js_dow, [])
        prep_min = int(state.get("academyPrepMin", 30))
        is_acad_now, acad_win = _is_academy_time(acad_blocks, now, prep_min)
        auto_is_acad = bool(sel_d == today_d and is_acad_now)

        # 모드 전환 컨트롤 바 (기본값: 자동 전환)
        mc1, mc2 = st.columns([3.3, 3.7])
        auto_lbl = "🔄 자동 (현재: 🏫 학원 모드)" if auto_is_acad else "🔄 자동 (현재: 🏠 평상시)"
        mode_choice = mc1.radio(
            "상단 표시 모드",
            ["auto", "academy", "daily"],
            format_func=lambda m: {
                "auto": auto_lbl,
                "academy": "🏫 학원 모드 위로",
                "daily": "🗓️ 매일 시간표 위로",
            }[m],
            horizontal=True,
            label_visibility="collapsed",
            key="cal_today_mode_override",
        )
        effective_acad_top = auto_is_acad if mode_choice == "auto" else (mode_choice == "academy")

        with mc2:
            if acad_win is not None:
                win_str = f"{_min_to_hhmm(acad_win[0])}–{_min_to_hhmm(acad_win[1])}"
                if effective_acad_top:
                    st.caption(f"🟢 현재 **{now.strftime('%H:%M')}** · **🏫 학원 모드** 상단 고정 (자동 전환 구간: `{win_str}`)")
                else:
                    st.caption(f"🏠 현재 **{now.strftime('%H:%M')}** · **평상시 매일 시간표** 표시 중 (학원 모드 자동 전환: `{win_str}`)")
            else:
                st.caption(f"🏠 현재 **{now.strftime('%H:%M')}** · {DAY_KO[sel_d.weekday()]}요일 학원 휴강 (평상시 매일 시간표 표시)")

        # ★ 1순위 (맨 위): 학원 시간엔 '학원 모드', 그 외 시간엔 '평상시 매일 시간표'
        if effective_acad_top:
            _render_academy_mode_card(state, sel_d, sel_str, js_dow, today_d, wver, is_top=True)
        else:
            _render_daily_timetable_card(state, sel_d, sel_str, js_dow, today_d, now, wver, is_top=True)

        # 🚨 학원비 미납 즉시 알림 & 원클릭 Y/X 처리 카드
        if overdue_list:
            with st.container(border=True):
                total_ov_amt = sum(int(x["item"].get("amount", 0) or 0) for x in overdue_list)
                amt_summary = f" · 총 {total_ov_amt:,}원" if total_ov_amt > 0 else ""
                st.error(f"🚨 **학원비 미납 알림 ({len(overdue_list)}건{amt_summary})** — 납부일이 지났으나 시트(`{cur_tuition['sheetName']}`)에 `Y`가 입력되지 않았습니다.")
                for ov in overdue_list:
                    it = ov["item"]
                    m_num = ov["month"]
                    ov_days = ov["daysOverdue"]
                    info = ov["info"]
                    oc1, oc2 = st.columns([3.8, 2.2])
                    g_lbl = f"[{it['grade']}] " if it.get("grade") else ""
                    a_lbl = f" · {int(it['amount']):,}원" if it.get("amount") else ""
                    oc1.markdown(
                        f"• **{g_lbl}{it['name']}** ({m_num}월 · 매월 {it['dueDay']}일{a_lbl}) &nbsp; "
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
                    if ev.get("date") == sel_str:
                        day_items.append(("finance", ev))

                vouchers_on_sel = [
                    v for v in state.get("vouchers", [])
                    if v.get("date") == sel_str and v.get("status") != "취소"
                ]

                sel_ym_sp = sel_d.strftime("%Y-%m")
                sp_items_on_sel = [
                    it for it in (_peek_spend_month(spend_state, sel_ym_sp).get("items") or [])
                    if str(it.get("date") or "") == sel_str
                ]

                if not day_items and not makeups_today and not due_on_sel and not vouchers_on_sel and not sp_items_on_sel:
                    st.caption("등록된 일정이 없습니다.")
                else:
                    if sp_items_on_sel:
                        c_nm_map_t = {c["id"]: c.get("name", c["id"]) for c in (spend_state.get("cards") or [])}
                        for sp_i_idx, sp_i in enumerate(sp_items_on_sel):
                            is_sd = bool(sp_i.get("done", False))
                            cn_t = c_nm_map_t.get(sp_i.get("cardId", ""), "")
                            am_t = _safe_sp_int(sp_i.get("amount", 0))
                            c_lbl_t = f"[{cn_t}] " if cn_t else ""
                            nv_sp = st.checkbox(
                                f"💳 {c_lbl_t}{sp_i.get('title', '')} (₩{am_t:,})",
                                value=is_sd,
                                key=f"today_sp_{sel_str}_{sp_i.get('id', sp_i_idx)}_{wver}",
                            )
                            if nv_sp != is_sd:
                                m_obj_t = _ensure_spend_month(spend_state, sel_ym_sp)
                                tgt_t = next((x for x in m_obj_t["items"] if x.get("id") == sp_i.get("id")), None)
                                if tgt_t is not None:
                                    tgt_t["done"] = nv_sp
                                    cid_tt = str(tgt_t.get("cardId") or "")
                                    if cid_tt:
                                        ent_tt = m_obj_t["entries"].setdefault(cid_tt, {"plan": 0, "actual": 0, "note": ""})
                                        cur_aa = _safe_sp_int(ent_tt.get("actual", 0))
                                        ent_tt["actual"] = (cur_aa + am_t) if nv_sp else max(0, cur_aa - am_t)
                                    _save_spend_state(spend_state, f"'{tgt_t['title']}' 소비 상태를 저장했습니다.", bump_inputs=True, background=True)
                                    st.rerun()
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
                            cat_lbl = FIN_CATS.get(ev.get("category", ""), "📈 금융")
                            st.write(f"{cat_lbl} **{ev.get('title', '')}**")

        # ★ 하단 보조 영역: 상단에 안 올라간 나머지 모드 배치
        if effective_acad_top:
            with st.expander("🗓️ 평상시 매일 시간표 보기", expanded=False):
                _render_daily_timetable_card(state, sel_d, sel_str, js_dow, today_d, now, wver, is_top=False)
        else:
            _render_academy_mode_card(state, sel_d, sel_str, js_dow, today_d, wver, is_top=False)

    # ==================== TAB 2: 월간 달력 ====================
    elif active_cal_tab == "month":
        vy, vm = st.session_state["cal_view_ym"]
        month_tuition = _load_tuition(vy)

        m1, m2, m3, m4 = st.columns([1.2, 1.2, 1.2, 4.4])
        m1.button("◀ 이전달", key="mcal_prev", on_click=_cb_shift_month, args=(-1,), use_container_width=True)
        m2.button("이번달", key="mcal_cur", on_click=_cb_set_month_today, args=(today_d,), use_container_width=True)
        m3.button("다음달 ▶", key="mcal_next", on_click=_cb_shift_month, args=(1,), use_container_width=True)
        m4.markdown(f"### {vy}년 {vm}월")

        fc1, fc2, fc3, fc4, fc5, fc6, fc7, fc8 = st.columns(8)
        inc_p = fc1.checkbox("내 일정", value=True, key="mcal_inc_p")
        inc_f = fc2.checkbox("금융", value=True, key="mcal_inc_f")
        inc_mk = fc3.checkbox("보강·결석", value=True, key="mcal_inc_mk")
        inc_tui = fc4.checkbox("💰 원비", value=True, key="mcal_inc_tui")
        inc_vch = fc5.checkbox("🎫 상품권", value=True, key="mcal_inc_vch")
        inc_sp = fc6.checkbox("💳 소비", value=True, key="mcal_inc_sp")
        hide_vol = fc7.checkbox("변동성숨김", value=False, key="mcal_hide_vol")
        last3_only = fc8.checkbox("마감3일만", value=True, key="mcal_last3")

        inspect_d: date = st.session_state["cal_inspect_date"]
        grid_html, ev_dates = _render_month_grid_html(
            state, vy, vm, today_d, inspect_d, inc_p, inc_f, inc_mk, hide_vol, last3_only,
            tuition_bundle=month_tuition,
            inc_tuition=inc_tui,
            inc_voucher=inc_vch,
            spend_state=spend_state,
            inc_spend=inc_sp,
        )
        st.markdown(grid_html, unsafe_allow_html=True)

        st.caption("범례: 🚨 원비 미납 · 💰 원비 예정 · 💳 소비 계획 · 🎫 상품권 · 🟣 내 일정 · 🟢 리밸런싱 · 🟡 만기 · 🔴 변동성 · 🔵 보강 · 🚫 결석")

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
                spend_state=spend_state,
                inc_spend=inc_sp,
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

    # ==================== TAB 2-2: 💳 월별 소비 계획 (9카드) ====================
    elif active_cal_tab == "spend":
        _render_spending_tab(spend_state, today_d)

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

        vf1, vf2, vf3 = st.columns([1.8, 2.7, 1.8])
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

    # ==================== TAB 5: 금융 ====================
    elif active_cal_tab == "fin":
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

    # ==================== TAB 6: 설정 (시간표 · 백업/복원) ====================
    elif active_cal_tab == "cfg":
        st.markdown("#### 🗓️ 평상시 매일 시간표 관리 (학원 이외 시간 상단 표시)")
        st.caption(
            "학원 시간 이외에는 이 매일 시간표가 `[⏰ 오늘]` 탭 맨 위에 자동으로 표시됩니다. "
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
        st.markdown("#### 🏫 요일별 학원 수업 시간 & 자동 전환 기준 수정")
        st.caption("예: `1600-2130` 또는 `16:00-21:30` (여러 타임은 쉼표로 구분: `1600-1830, 2000-2230`)")
        with st.form(f"acad_sched_form_{wver}"):
            inputs = {}
            for js_k in ["1", "2", "3", "4", "5", "6", "0"]:
                cur_str = ", ".join(f"{b['start']}-{b['end']}" for b in state.get("academy", {}).get(js_k, []))
                inputs[js_k] = st.text_input(JS_DOW_LABELS[js_k], value=cur_str, key=f"acad_in_{js_k}_{wver}")
            prep_in = st.number_input(
                "학원 모드 자동 전환 시작 (첫 수업 몇 분 전부터?)",
                min_value=0,
                max_value=120,
                value=int(state.get("academyPrepMin", 30)),
                step=5,
                key=f"acad_prep_in_{wver}",
                help="예: 30분으로 설정하면 16:00 수업인 날은 15:30부터 자동으로 학원 모드가 맨 위로 올라옵니다.",
            )
            if st.form_submit_button("학원 시간표 저장", type="primary"):
                new_acad = {}
                for js_k, raw in inputs.items():
                    arr = []
                    for part in raw.split(","):
                        part = part.strip()
                        if "-" in part:
                            s, e = [x.strip() for x in part.split("-", 1)]
                            ns = _normalize_time_str(s, default=s, allow_24=True)
                            ne = _normalize_time_str(e, default=e, allow_24=True)
                            if ns and ne:
                                arr.append({"start": ns, "end": ne})
                    new_acad[js_k] = arr
                state["academy"] = new_acad
                state["academyPrepMin"] = int(prep_in)
                _bump_widget_ver()
                _save_state(state, "요일별 학원 시간표를 저장했습니다.")
                st.rerun()

        st.divider()
        st.markdown("#### 👥 요일별 학생 시간표 수정 / 이동 / 추가 / 삭제")
        dow_keys = ["1", "2", "3", "4", "5", "6", "0"]
        sel_dow = st.selectbox("요일 선택", dow_keys, format_func=lambda k: JS_DOW_LABELS[k], key="stu_cfg_sel_dow")
        cur_slots = _sort_student_slots(list(state.get("students", {}).get(sel_dow, [])))

        if not cur_slots:
            st.caption(f"{JS_DOW_LABELS[sel_dow]}에 등록된 학생 시간표가 없습니다.")
        else:
            for idx_s, s in enumerate(cur_slots):
                slot_t = s.get("time", "")
                slot_names = list(s.get("names", []))
                sc1, sc2, sc3 = st.columns([5.2, 1.1, 1.0])
                sc1.markdown(f"**{slot_t}** — {', '.join(slot_names)}")

                with sc2.popover("✏️ 수정", use_container_width=True):
                    with st.form(f"edit_slot_form_{sel_dow}_{idx_s}_{wver}"):
                        ed_t = st.text_input("시간 (예: 1700)", value=slot_t, key=f"ed_st_t_{sel_dow}_{idx_s}_{wver}")
                        ed_names = st.text_input(
                            "학생 이름 (쉼표로 구분 · 비우면 삭제)",
                            value=", ".join(slot_names),
                            key=f"ed_st_n_{sel_dow}_{idx_s}_{wver}",
                        )
                        if st.form_submit_button("💾 수정 저장", type="primary", use_container_width=True):
                            ok_ed, msg_ed = _update_student_slot(state, sel_dow, slot_t, ed_t, ed_names)
                            if ok_ed:
                                if _save_state(state, msg_ed):
                                    _bump_widget_ver()
                                    st.rerun()
                            else:
                                st.error(msg_ed)

                if sc3.button("삭제", key=f"del_slot_{sel_dow}_{idx_s}_{wver}", use_container_width=True):
                    state["students"][sel_dow] = [x for x in cur_slots if x.get("time") != slot_t]
                    if _save_state(state, f"{JS_DOW_LABELS[sel_dow]} {slot_t} 시간대를 삭제했습니다."):
                        _bump_widget_ver()
                        st.rerun()

            # 학생 1명 빠른 시간·요일 이동 (학생 선택을 폼 바깥에 두어 첫 클릭부터 정확하게 반영)
            move_entries = []
            for s in cur_slots:
                for nm in s.get("names", []):
                    move_entries.append((s.get("time", ""), nm))

            if move_entries:
                with st.container(border=True):
                    st.markdown("**🔀 학생 1명 빠른 시간·요일 이동**")
                    mv1, mv2, mv3, mv4 = st.columns([2.2, 1.4, 1.4, 1.2])
                    pick_idx = mv1.selectbox(
                        "이동할 학생",
                        options=list(range(len(move_entries))),
                        format_func=lambda i: f"{move_entries[i][1]} (현재 {move_entries[i][0]})",
                        key=f"mv_stu_pick_{sel_dow}_{wver}",
                    )
                    dst_dow = mv2.selectbox(
                        "이동할 요일",
                        options=dow_keys,
                        index=dow_keys.index(sel_dow),
                        format_func=lambda k: JS_DOW_LABELS[k],
                        key=f"mv_stu_dow_{sel_dow}_{wver}",
                    )
                    dst_time_in = mv3.text_input(
                        "이동할 시간 (예: 1830)",
                        value="",
                        placeholder=f"현재 {move_entries[pick_idx][0]}",
                        key=f"mv_stu_time_{sel_dow}_{wver}",
                    )
                    with mv4:
                        st.write("")
                        st.write("")
                        if st.button("🔀 이동 적용", type="primary", key=f"mv_stu_btn_{sel_dow}_{wver}", use_container_width=True):
                            src_t_mv, stu_mv = move_entries[pick_idx]
                            target_t_raw = dst_time_in.strip() or src_t_mv
                            ok_mv, msg_mv = _move_student_slot(state, sel_dow, src_t_mv, stu_mv, dst_dow, target_t_raw)
                            if ok_mv:
                                if _save_state(state, msg_mv):
                                    _bump_widget_ver()
                                    st.rerun()
                            else:
                                st.error(msg_mv)

        with st.form(f"add_stu_slot_{sel_dow}_{wver}", clear_on_submit=True):
            st.markdown("**➕ 학생 시간대 추가**")
            c1, c2 = st.columns([1.5, 4])
            s_time = c1.text_input("시간 (예: 1600)", value="16:00")
            s_names = c2.text_input("학생 이름 (쉼표로 구분)")
            if st.form_submit_button("학생 시간대 추가"):
                norm_st = _normalize_time_str(s_time, allow_24=False)
                names = [x.strip() for x in s_names.split(",") if x.strip()]
                if not norm_st:
                    st.error("시간 형식을 확인해 주세요. (예: 1600, 16:00)")
                elif names:
                    lst = [dict(x, names=list(x.get("names", []))) for x in state.get("students", {}).get(sel_dow, [])]
                    found = next((x for x in lst if x.get("time") == norm_st), None)
                    if found:
                        found["names"] = list(dict.fromkeys(found["names"] + names))
                    else:
                        lst.append({"time": norm_st, "names": names})
                    state["students"][sel_dow] = _sort_student_slots(lst)
                    if _save_state(state, "학생 시간표를 저장했습니다."):
                        _bump_widget_ver()
                        st.rerun()

        st.divider()
        st.markdown("#### 💾 JSON 백업 / 복원")
        b_col1, b_col2 = st.columns(2)
        b_col1.download_button(
            "📥 현재 캘린더 데이터 JSON 다운로드",
            data=json.dumps(state, ensure_ascii=False, indent=2),
            file_name=f"calendar_backup_{_today_str()}.json",
            mime="application/json",
            use_container_width=True,
        )
        b_col2.download_button(
            "📥 월별 소비 계획(카드) JSON 다운로드",
            data=json.dumps(spend_state, ensure_ascii=False, indent=2),
            file_name=f"spending_plan_backup_{_today_str()}.json",
            mime="application/json",
            use_container_width=True,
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
