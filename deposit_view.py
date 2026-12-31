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
    "applied_book": ("📚", "교재 매출·재고 반영"),
    "applied_cigar": ("🚬", "시가샵 매출 반영"),
    "card_logged": ("💳", "카드 정산 확인 대기"),
    "card_applied": ("💳", "카드 원비 Y 반영"),
    "card_extra_checked": ("👩", "외부·엄마 카드 정산 확인"),
    "card_checked": ("✔️", "카드 정산 확인 완료"),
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

GRADE_RATES = {"A": 0.85, "B": 0.75, "C": 0.65}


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


_CARD_ISSUER_PATTERNS = [
    ("국민", r"(?:KB|국민)"),
    ("신한", r"(?:신한|SH\d)"),
    ("현대", r"(?:현대|HD\d)"),
    ("하나", r"(?:하나|외환|HN\d)"),
    ("롯데", r"(?:롯데|LT\d)"),
    ("삼성", r"(?:삼성|SS\d)"),
    ("BC", r"(?:BC|비씨)"),
    ("농협", r"(?:NH|농협)"),
    ("우리", r"(?:우리|WR\d)"),
    ("광주", r"(?:광주)"),
    ("전북", r"(?:전북)"),
    ("수협", r"(?:수협)"),
    ("제주", r"(?:제주)"),
    ("씨티", r"(?:씨티)"),
]


def _normalize_card_issuer(raw: str) -> str:
    """카드사 표기('KB00000000', '000000000BC', 'KB국민', '국민카드' 등)를 표준 카드사명으로 통일."""
    s = _norm_str(raw).upper()
    if not s:
        return ""
    for canon, pat in _CARD_ISSUER_PATTERNS:
        if re.search(pat, s, re.IGNORECASE):
            return canon
    cleaned = re.sub(r"카드$", "", str(raw or "").strip())
    return cleaned.strip()


def _extract_card_issuer(dep: dict) -> str:
    """입금 건의 sender(우선) 또는 rawText에서 카드사명 추출."""
    for field in (dep.get("sender", ""), dep.get("senderCore", ""), dep.get("rawText", "")):
        iss = _normalize_card_issuer(str(field or ""))
        if iss and any(iss == c for c, _ in _CARD_ISSUER_PATTERNS):
            return iss
    return ""


def _book_assessed_price(b: dict) -> int:
    lp = _safe_int(b.get("listPrice", 0))
    grade = str(b.get("grade", "B") or "B").strip().upper()[:1]
    return int(round(lp * GRADE_RATES.get(grade, 0.75)))


def _default_config() -> dict:
    return {
        "autoApplyTuition": True,
        "allowComboAutoY": False,
        "autoApplyBookSale": False,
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
        "tuitionOverrides": {},
        "cardStudents": [],
        "cardStudentIssuers": {},
        "cardExtras": [],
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
        if "autoApplyBookSale" in raw:
            cfg["autoApplyBookSale"] = bool(raw["autoApplyBookSale"])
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
        if isinstance(raw.get("tuitionOverrides"), dict):
            ov = {}
            for k, v in raw["tuitionOverrides"].items():
                ks = str(k or "").strip()
                if not ks:
                    continue
                if isinstance(v, dict):
                    amt = _safe_int(v.get("actualAmount", 0))
                    if amt > 0:
                        ov[ks] = {
                            "actualAmount": amt,
                            "memo": str(v.get("memo", "") or "").strip(),
                        }
                else:
                    amt = _safe_int(v, 0)
                    if amt > 0:
                        ov[ks] = {"actualAmount": amt, "memo": ""}
            cfg["tuitionOverrides"] = ov
        if isinstance(raw.get("cardStudents"), list):
            cfg["cardStudents"] = list(dict.fromkeys(str(x).strip() for x in raw["cardStudents"] if str(x).strip()))
        if isinstance(raw.get("cardStudentIssuers"), dict):
            clean_iss = {}
            for k, v in raw["cardStudentIssuers"].items():
                ks = str(k or "").strip()
                if not ks:
                    continue
                if isinstance(v, str):
                    raw_lst = [x.strip() for x in v.split(",") if x.strip()]
                elif isinstance(v, list):
                    raw_lst = [str(x).strip() for x in v if str(x).strip()]
                else:
                    raw_lst = []
                norm_lst = list(dict.fromkeys(_normalize_card_issuer(x) for x in raw_lst if _normalize_card_issuer(x)))
                clean_iss[ks] = norm_lst
                base_k = re.sub(r"\([^)]*\)", "", ks).strip()
                if base_k and base_k not in cfg["cardStudents"]:
                    cfg["cardStudents"].append(base_k)
            cfg["cardStudentIssuers"] = clean_iss
        if isinstance(raw.get("cardExtras"), list):
            clean_ex = []
            for ex in raw["cardExtras"]:
                if not isinstance(ex, dict):
                    continue
                en = str(ex.get("name", "") or "").strip()
                ea = _safe_int(ex.get("amount", 0))
                if en and ea > 0:
                    clean_ex.append({
                        "name": en,
                        "amount": ea,
                        "note": str(ex.get("note", "") or "").strip(),
                    })
            cfg["cardExtras"] = clean_ex
        if isinstance(raw.get("cigarRegulars"), list):
            cfg["cigarRegulars"] = list(dict.fromkeys(str(x).strip() for x in raw["cigarRegulars"] if str(x).strip()))
        if isinstance(raw.get("ignoreSenders"), list):
            cfg["ignoreSenders"] = [str(x).strip() for x in raw["ignoreSenders"] if str(x).strip()]
    return cfg


def _bump_ver():
    st.session_state["dep_widget_ver"] = int(st.session_state.get("dep_widget_ver", 0)) + 1


def _ensure_bundle_loaded(year: int, force: bool = False):
    """6종 데이터를 Apps Script 통합 번들 API 1회 호출로 일괄 로드."""
    cache_t = st.session_state.setdefault("cal_tuition_cache", {})
    all_loaded = (
        "deposit_config" in st.session_state
        and "deposit_queue" in st.session_state
        and "dep_book_requests" in st.session_state
        and "dep_books_inv" in st.session_state
        and year in cache_t
        and "cigar_customers" in st.session_state
        and "cigar_orders" in st.session_state
    )
    if all_loaded and not force:
        return

    if not sheet_api.is_configured():
        st.session_state.setdefault("deposit_config", _default_config())
        st.session_state.setdefault("deposit_queue", [])
        st.session_state.setdefault("dep_book_requests", [])
        st.session_state.setdefault("dep_books_inv", [])
        cache_t.setdefault(year, {"year": year, "exists": False, "items": [], "sheetName": f"납부내역({year})"})
        st.session_state.setdefault("cigar_customers", {"live": False, "customers": []})
        st.session_state.setdefault("cigar_orders", [])
        return

    try:
        bundle = sheet_api.get_deposit_bundle(year, force=force)
        st.session_state["deposit_config"] = _normalize_config(bundle.get("config"))
        q_raw = bundle.get("queue")
        st.session_state["deposit_queue"] = [x for x in q_raw if isinstance(x, dict)] if isinstance(q_raw, list) else []
        br_raw = bundle.get("bookRequests")
        st.session_state["dep_book_requests"] = [x for x in br_raw if isinstance(x, dict)] if isinstance(br_raw, list) else []
        co_raw = bundle.get("cigarOrders")
        st.session_state["cigar_orders"] = [x for x in co_raw if isinstance(x, dict)] if isinstance(co_raw, list) else []
        st.session_state["dep_books_inv"] = bundle.get("books") or []

        t_res = bundle.get("tuition") or {}
        cache_t[year] = {
            "year": year,
            "exists": bool(t_res.get("exists", False)),
            "sheetName": t_res.get("sheetName", f"납부내역({year})"),
            "items": t_res.get("items", []) or [],
        }

        c_res = bundle.get("cigarCustomers")
        if isinstance(c_res, dict) and c_res.get("configured") is not False:
            st.session_state["cigar_customers"] = {"live": True, "customers": c_res.get("customers", []) or []}
        else:
            st.session_state.setdefault("cigar_customers", {"live": False, "customers": []})

        if force:
            _bump_ver()
    except Exception as e:
        st.warning(f"입금 자동화 통합 불러오기 실패: {e}")
        st.session_state.setdefault("deposit_config", _default_config())
        st.session_state.setdefault("deposit_queue", [])
        st.session_state.setdefault("dep_book_requests", [])
        st.session_state.setdefault("dep_books_inv", [])
        cache_t.setdefault(year, {"year": year, "exists": False, "items": [], "sheetName": f"납부내역({year})"})
        st.session_state.setdefault("cigar_customers", {"live": False, "customers": []})
        st.session_state.setdefault("cigar_orders", [])


def _quick_refresh_deposits():
    """입금 대기함 + 교재 문자 예약만 초고속 1회 조회 (~1초)."""
    if not sheet_api.is_configured():
        return
    try:
        res = sheet_api.get_deposit_quick()
        q_raw = res.get("queue")
        if isinstance(q_raw, list):
            st.session_state["deposit_queue"] = [x for x in q_raw if isinstance(x, dict)]
        br_raw = res.get("bookRequests")
        if isinstance(br_raw, list):
            st.session_state["dep_book_requests"] = [x for x in br_raw if isinstance(x, dict)]
        co_raw = res.get("cigarOrders")
        if isinstance(co_raw, list):
            st.session_state["cigar_orders"] = [x for x in co_raw if isinstance(x, dict)]
        st.toast("⚡ 입금 · 교재 · 시가 예약 최신 상태 확인 완료!")
    except Exception as e:
        st.warning(f"빠른 확인 실패: {e}")


def _apply_local_tuition_status(year: int, row_nums: list[int], month: int, status: str):
    """시트 쓰기 성공 후 불필요한 GET 재호출 없이 로컬 세션 원비 상태만 즉시 갱신."""
    cache_t = st.session_state.get("cal_tuition_cache") or {}
    bundle = cache_t.get(year)
    if not isinstance(bundle, dict):
        return
    rset = {int(r) for r in row_nums if r}
    for it in bundle.get("items") or []:
        if _safe_int(it.get("rowNum", 0)) in rset:
            it.setdefault("statuses", {})[str(int(month))] = str(status or "").strip().upper()


def _apply_local_book_sale(bk_res: dict, request_id: str = ""):
    """책 매출·재고 반영 성공 후 로컬 재고 및 문자 예약 상태를 즉시 갱신 (추가 GET 제거)."""
    inv = st.session_state.get("dep_books_inv")
    removed = bk_res.get("removedBook") if isinstance(bk_res, dict) else None
    inv_act = bk_res.get("inventoryAction", "") if isinstance(bk_res, dict) else ""
    if isinstance(inv, list) and isinstance(removed, dict) and removed.get("title"):
        t_norm = _norm_str(removed["title"]).lower()
        t_grade = str(removed.get("grade", "")).strip().upper()[:1]
        for idx, b in enumerate(inv):
            if _norm_str(b.get("title", "")).lower() == t_norm and (
                not t_grade or str(b.get("grade", "")).strip().upper()[:1] == t_grade
            ):
                if inv_act == "decremented":
                    b["qty"] = max(0, _safe_int(b.get("qty", 1)) - 1)
                elif inv_act == "deleted":
                    inv.pop(idx)
                break
    eff_req_ids = {str(x).strip() for x in (request_id, (bk_res or {}).get("completedRequestId", "")) if str(x or "").strip()}
    if eff_req_ids and isinstance(st.session_state.get("dep_book_requests"), list):
        for req in st.session_state["dep_book_requests"]:
            if str(req.get("id", "")).strip() in eff_req_ids:
                req["status"] = "completed"


def _load_config(force: bool = False) -> dict:
    if "deposit_config" in st.session_state and not force:
        return st.session_state["deposit_config"]
    raw = None
    if sheet_api.is_configured():
        try:
            raw = sheet_api.get_kv("deposit_config", force=force)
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
            remote = sheet_api.get_kv("deposit_queue", force=force)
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


def _load_book_requests(force: bool = False) -> list[dict]:
    if "dep_book_requests" in st.session_state and not force:
        return st.session_state["dep_book_requests"]
    reqs = []
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("book_requests", force=force)
            if isinstance(remote, list):
                reqs = [x for x in remote if isinstance(x, dict)]
        except Exception:
            pass
    st.session_state["dep_book_requests"] = reqs
    return reqs


def _save_book_requests(reqs: list[dict], msg: str | None = None):
    st.session_state["dep_book_requests"] = reqs
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("book_requests", reqs[:100])
            if msg:
                st.toast(f"☁️ {msg}")
        except Exception as e:
            st.error(f"교재 예약 목록 저장 실패: {e}")
    elif msg:
        st.toast(msg)


def _load_books_inventory(force: bool = False) -> list[dict]:
    if "dep_books_inv" in st.session_state and not force:
        return st.session_state["dep_books_inv"]
    books = []
    if sheet_api.is_configured():
        try:
            res = sheet_api.get_books(force=force)
            books = res.get("books", []) or []
        except Exception:
            pass
    st.session_state["dep_books_inv"] = books
    return books


def _load_tuition_items(year: int, force: bool = False) -> dict:
    cache = st.session_state.setdefault("cal_tuition_cache", {})
    if year in cache and not force:
        return cache[year]
    bundle = {"year": year, "exists": False, "items": [], "sheetName": f"납부내역({year})"}
    if sheet_api.is_configured():
        try:
            res = sheet_api.get_tuition(year, force=force)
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
            res = sheet_api.get_cigar_customers(force=force)
            if isinstance(res, dict) and res.get("configured") is not False:
                custs = res.get("customers", []) or []
                st.session_state["cigar_customers"] = {"live": True, "customers": custs}
                return custs
        except Exception:
            pass
    return []


def _find_matching_book_request_local(
    dep: dict,
    waiting_reqs: list[dict],
    student_override: str = "",
    book_title_override: str = "",
) -> dict | None:
    """입금 카드(또는 수동 선택 학생·교재)와 일치하는 대기 중 교재 예약을 실시간 탐색."""
    waiting = [r for r in (waiting_reqs or []) if isinstance(r, dict) and r.get("status", "waiting") == "waiting"]
    if not waiting:
        return None
    linked_id = str(dep.get("linkedBookRequestId") or "").strip()
    if linked_id:
        for r in waiting:
            if str(r.get("id") or "") == linked_id:
                return r

    stu_raw = student_override or str(dep.get("matchedStudent") or "")
    stu_base = _norm_str(re.sub(r"\([^)]*\)", "", stu_raw))
    title_norm = _norm_str(book_title_override or dep.get("suggestedBookTitle") or "").lower()
    amt = _safe_int(dep.get("bookAmount", 0)) or _safe_int(dep.get("amount", 0))

    if stu_base:
        stu_hits = [
            r for r in waiting
            if _norm_str(re.sub(r"\([^)]*\)", "", str(r.get("studentName") or ""))) == stu_base
        ]
        if stu_hits:
            if title_norm:
                for r in stu_hits:
                    if _norm_str(r.get("matchedBookTitle") or "").lower() == title_norm:
                        return r
            if amt > 0:
                for r in stu_hits:
                    if _safe_int(r.get("amount", 0)) == amt:
                        return r
                for r in stu_hits:
                    ra = _safe_int(r.get("amount", 0))
                    if _is_truncated_book_price(ra, amt) or _is_truncated_book_price(amt, ra) or abs(ra - amt) <= 1000:
                        return r
            if len(stu_hits) == 1:
                return stu_hits[0]

    if title_norm and amt > 0:
        t_hits = [
            r for r in waiting
            if _norm_str(r.get("matchedBookTitle") or "").lower() == title_norm
            and (_safe_int(r.get("amount", 0)) == amt or _is_truncated_book_price(_safe_int(r.get("amount", 0)), amt))
        ]
        if len(t_hits) == 1:
            return t_hits[0]

    if amt > 0:
        exact_hits = [r for r in waiting if _safe_int(r.get("amount", 0)) == amt]
        if len(exact_hits) == 1:
            return exact_hits[0]
        trunc_hits = [
            r for r in waiting
            if _is_truncated_book_price(_safe_int(r.get("amount", 0)), amt)
            or _is_truncated_book_price(amt, _safe_int(r.get("amount", 0)))
        ]
        if len(trunc_hits) == 1:
            return trunc_hits[0]

    return None


def _guess_student_index(dep: dict, tuition_items: list[dict], payer_map: dict, target_month: int, matched_bk_req: dict | None = None) -> int:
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

    if isinstance(matched_bk_req, dict):
        req_stu = _norm_str(re.sub(r"\([^)]*\)", "", str(matched_bk_req.get("studentName") or "")))
        if req_stu:
            for i, it in enumerate(tuition_items):
                it_base = _norm_str(re.sub(r"\([^)]*\)", "", str(it.get("name") or it.get("rawName") or "")))
                if it_base == req_stu:
                    return i + 1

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


def _is_truncated_book_price(assessed: int, amount: int) -> bool:
    """산정가의 끝자리 절사/반올림(100원·1,000원 단위)과 입금액 일치 여부 확인."""
    if assessed <= 0 or amount <= 0:
        return False
    return amount in {
        assessed,
        (assessed // 100) * 100,
        int(round(assessed / 100.0)) * 100,
        (assessed // 1000) * 1000,
        int(round(assessed / 1000.0)) * 1000,
    }


def _strip_book_core(title: str) -> str:
    s = str(title or "").lower()
    s = s.replace("라이트쎈", "라이트 쎈").replace("개념유형", "개념+유형").replace("통과", "통합과학")
    s = re.sub(r"\([^)]*\)", "", s)
    s = re.sub(r"(초등|중등|중학|고등|수학|과학|기본|최신개정|상태|a급|b급|c급)", "", s)
    s = re.sub(r"[\s+\-·•,._]+", "", s)
    return s


def _guess_book_index(dep: dict, books_inv: list[dict], matched_bk_req: dict | None = None) -> int:
    """교재비 입금 건에 가장 적합한 재고 책 드롭다운 인덱스 추론 (책 이름 우선 + 끝자리 절사 금액 지원)."""
    if not books_inv:
        return 0
    s_title = _norm_str(dep.get("suggestedBookTitle", "")) or _norm_str((matched_bk_req or {}).get("matchedBookTitle", ""))
    s_grade = (str(dep.get("suggestedBookGrade", "") or "").strip().upper()
               or str((matched_bk_req or {}).get("matchedBookGrade", "") or "").strip().upper())
    s_id = _safe_int(dep.get("suggestedBookId", 0)) or _safe_int((matched_bk_req or {}).get("matchedBookId", 0))

    # 1순위: 문자 예약 또는 입금 파싱으로 제안된 교재명 정확/핵심 일치
    if s_title:
        for i, b in enumerate(books_inv):
            if _norm_str(b.get("title", "")) == s_title and (not s_grade or str(b.get("grade", "")).upper() == s_grade):
                return i + 1
        for i, b in enumerate(books_inv):
            if _norm_str(b.get("title", "")) == s_title:
                return i + 1
        s_core = _strip_book_core(s_title)
        if len(s_core) >= 4:
            core_hits = [i + 1 for i, b in enumerate(books_inv) if _strip_book_core(b.get("title", "")) == s_core]
            if len(core_hits) == 1:
                return core_hits[0]

    # 2순위: 제안된 교재 ID 일치
    if s_id:
        for i, b in enumerate(books_inv):
            if _safe_int(b.get("id", 0)) == s_id:
                return i + 1

    # 3순위: 입금 적요/원문에 재고 책 핵심명이 직접 포함된 경우
    memo_core = _strip_book_core(f"{dep.get('sender', '')} {dep.get('rawText', '')}")
    if memo_core:
        title_hits = []
        for i, b in enumerate(books_inv):
            bc = _strip_book_core(b.get("title", ""))
            if len(bc) >= 4 and bc in memo_core:
                title_hits.append(i + 1)
        if len(title_hits) == 1:
            return title_hits[0]

    # 4순위: 산정가 정확 일치 (단일 품목일 때만)
    b_amt = _safe_int(dep.get("bookAmount", 0)) or _safe_int(dep.get("amount", 0))
    if b_amt > 0:
        exact_hits = [i + 1 for i, b in enumerate(books_inv) if _book_assessed_price(b) == b_amt]
        if len(exact_hits) == 1:
            return exact_hits[0]

        # 5순위: 100원 단위 절사/반올림 일치 (예: 12,025 -> 12,000, 16,575 -> 16,500 · 단일 품목일 때만)
        trunc100_hits = [
            i + 1 for i, b in enumerate(books_inv)
            if b_amt in {(_book_assessed_price(b) // 100) * 100, int(round(_book_assessed_price(b) / 100.0)) * 100}
        ]
        if len(trunc100_hits) == 1:
            return trunc100_hits[0]

        # 6순위: 1,000원 단위 절사/반올림 일치 (단일 품목일 때만)
        trunc1k_hits = [
            i + 1 for i, b in enumerate(books_inv)
            if _is_truncated_book_price(_book_assessed_price(b), b_amt)
        ]
        if len(trunc1k_hits) == 1:
            return trunc1k_hits[0]
    return 0


def _find_matching_customer(sender: str, sender_core: str, customers: list[dict]) -> dict | None:
    cands = [x for x in (_norm_str(sender), _norm_str(sender_core)) if x]
    if not cands:
        return None
    hits = [c for c in customers if _norm_str(c.get("name", "")) in cands]
    return hits[0] if len(hits) == 1 else None


def _load_cigar_orders(force: bool = False) -> list[dict]:
    if "cigar_orders" in st.session_state and not force:
        return st.session_state["cigar_orders"]
    orders = []
    if sheet_api.is_configured():
        try:
            raw = sheet_api.get_kv("cigar_orders", force=force)
            if isinstance(raw, list):
                orders = [x for x in raw if isinstance(x, dict)]
        except Exception:
            pass
    st.session_state["cigar_orders"] = orders
    return orders


def _find_matching_cigar_order_local(dep: dict, cigar_orders: list[dict]) -> dict | None:
    """입금 카드와 연결된(또는 사후 등록된) 대기 중 시가 품목 예약을 탐색."""
    waiting = [o for o in (cigar_orders or []) if isinstance(o, dict) and o.get("status") == "waiting"]
    linked_id = str(dep.get("linkedCigarOrderId") or "").strip()
    if linked_id:
        for o in waiting:
            if str(o.get("id") or "") == linked_id:
                return o
        if str(dep.get("suggestedCigarText") or "").strip():
            return {
                "id": linked_id,
                "customerName": str(dep.get("suggestedCigarCustomer") or dep.get("matchedCustomer") or ""),
                "phone": str(dep.get("suggestedCigarPhone") or ""),
                "itemsText": str(dep.get("suggestedCigarText") or ""),
                "amount": _safe_int(dep.get("amount", 0)),
            }
    if not waiting:
        return None
    cands = {
        _norm_str(dep.get("matchedCustomer")),
        _norm_str(dep.get("senderCore")),
        _norm_str(dep.get("sender")),
    }
    cands.discard("")
    amt = _safe_int(dep.get("amount", 0))
    cust_hits = [
        o for o in waiting
        if (_norm_str(o.get("customerName")) in cands or _norm_str(o.get("contact")) in cands)
    ]
    if cust_hits:
        for o in cust_hits:
            if amt > 0 and _safe_int(o.get("amount", 0)) == amt:
                return o
        return cust_hits[0]
    if amt >= 10000:
        amt_hits = [o for o in waiting if _safe_int(o.get("amount", 0)) == amt]
        if len(amt_hits) == 1:
            return amt_hits[0]
    return None


def _estimate_card_original(settled_amt: int) -> dict:
    """카드 정산 입금액에서 원 결제금액과 수수료율(신용 0.4% · 체크 0.15% · 혼합)을 역산."""
    amt = _safe_int(settled_amt, 0)
    if amt <= 0:
        return {"orig": 0, "feeRate": 0.0, "cardType": "미상", "exact": False}
    # 1) 10,000원 단위 신용(0.40%) / 체크(0.15%)
    for rate, label in ((0.004, "신용 0.4%"), (0.0015, "체크 0.15%")):
        cand = round((amt / (1.0 - rate)) / 10000) * 10000
        if cand > 0 and abs(round(cand * (1.0 - rate)) - amt) <= 20:
            return {"orig": int(cand), "feeRate": rate, "cardType": label, "exact": True}
    # 2) 신용+체크 혼합 정산 (10,000원 단위, 유효 수수료 0.14%~0.42%)
    cand_lo = int((amt / 0.9986) // 10000) * 10000
    cand_hi = int(((amt / 0.9958) // 10000) + 1) * 10000
    mixed = [
        (c, (c - amt) / c)
        for c in range(max(10000, cand_lo), cand_hi + 10000, 10000)
        if 0.0014 <= (c - amt) / c <= 0.0042
    ]
    if len(mixed) == 1:
        c, eff = mixed[0]
        return {"orig": int(c), "feeRate": round(eff, 5), "cardType": f"신용+체크 혼합({eff * 100:.2f}%)", "exact": True}
    # 3) 500원 단위 신용(0.40%) / 체크(0.15%) (교재 합산 결제 등)
    for rate, label in ((0.004, "신용 0.4%"), (0.0015, "체크 0.15%")):
        cand = round((amt / (1.0 - rate)) / 500) * 500
        if cand > 0 and abs(round(cand * (1.0 - rate)) - amt) <= 10:
            return {"orig": int(cand), "feeRate": rate, "cardType": label, "exact": True}
    # 4) 기본 추정 (신용 0.4% · 1,000원 단위)
    fb = round((amt / 0.996) / 1000) * 1000
    return {"orig": int(fb), "feeRate": 0.004, "cardType": "추정(0.4%)", "exact": False}


def _due_day_distance(due_day, dep_date_str: str) -> int:
    """납부일과 카드 결제 추정일(정산일 - 2일) 간 월내 거리(일)."""
    d = _safe_int(due_day, 0)
    if not (1 <= d <= 31):
        return 99
    try:
        swipe_dt = date.fromisoformat(dep_date_str) - timedelta(days=2)
        diff = abs(swipe_dt.day - d)
        return min(diff, 30 - diff)
    except Exception:
        return 50


def _get_student_issuers(it: dict, issuer_map: dict) -> list[str]:
    """행 전체 이름('이름 (과학)') 우선, 없으면 기본 이름('이름') 기준으로 등록된 카드사 목록 반환."""
    if not isinstance(issuer_map, dict) or not issuer_map:
        return []
    full_n = _norm_str(it.get("name", ""))
    base_n = _norm_str(re.sub(r"\([^)]*\)", "", str(it.get("name") or it.get("rawName") or "")))
    norm_map = {_norm_str(k): v for k, v in issuer_map.items()}
    if full_n and full_n in norm_map:
        return list(norm_map[full_n] or [])
    if base_n and base_n in norm_map:
        return list(norm_map[base_n] or [])
    return []


def _suggest_card_matches(
    dep: dict,
    tuition_items: list[dict],
    cfg: dict,
    target_month: int,
    dep_date_str: str,
) -> dict:
    """카드 정산 1건에 대해 원금 역산 + (카드사 + 원금) 우선 매칭 + 외부(엄마 학생) 매칭 계산."""
    settled = _safe_int(dep.get("amount", 0))
    est = _estimate_card_original(settled)
    orig = est["orig"]
    issuer = _extract_card_issuer(dep)

    card_stu_set = {_norm_str(x) for x in (cfg.get("cardStudents") or []) if str(x).strip()}
    issuer_map = cfg.get("cardStudentIssuers") or {}
    for k in issuer_map:
        bk = _norm_str(re.sub(r"\([^)]*\)", "", str(k or "")))
        if bk:
            card_stu_set.add(bk)
    card_extras = cfg.get("cardExtras") or []
    book_max = _safe_int(cfg.get("bookMaxAmount", 60000), 60000)

    def _base_name(it: dict) -> str:
        return _norm_str(re.sub(r"\([^)]*\)", "", str(it.get("name") or it.get("rawName") or "")))

    def _is_card_stu(it: dict) -> bool:
        return (not card_stu_set) or (_base_name(it) in card_stu_set)

    def _matches_issuer(it: dict) -> bool:
        if not issuer:
            return False
        stu_iss = _get_student_issuers(it, issuer_map)
        return issuer in stu_iss

    def _is_unpaid(it: dict) -> bool:
        st_v = str((it.get("statuses") or {}).get(str(target_month), "")).strip().upper()
        return st_v == ""

    # 1) 외부/엄마 학생 고정 카드 결제 매칭 (정확 일치 or +교재비 합산)
    extra_exact = []
    extra_combo = []
    for ex in card_extras:
        ex_amt = _safe_int(ex.get("amount", 0))
        if ex_amt <= 0:
            continue
        if orig == ex_amt:
            extra_exact.append(ex)
        elif 0 < (orig - ex_amt) <= book_max:
            extra_combo.append({"extra": ex, "bookDiff": orig - ex_amt})

    # 2) 카드 결제 학생 단일 행 매칭 (카드사 일치 우선 분리)
    unpaid_issuer_card = []
    unpaid_fallback_card = []
    unpaid_single_other = []
    paid_issuer_card = []
    paid_fallback_card = []

    by_base: dict[str, list[dict]] = {}
    for it in tuition_items:
        by_base.setdefault(_base_name(it), []).append(it)
        it_amt = _safe_int(it.get("amount", 0))
        if it_amt <= 0 or it_amt != orig:
            continue
        if _is_unpaid(it):
            if _is_card_stu(it):
                if _matches_issuer(it):
                    unpaid_issuer_card.append(it)
                else:
                    unpaid_fallback_card.append(it)
            else:
                unpaid_single_other.append(it)
        elif _is_card_stu(it):
            if _matches_issuer(it):
                paid_issuer_card.append(it)
            else:
                paid_fallback_card.append(it)

    unpaid_issuer_card.sort(key=lambda x: _due_day_distance(x.get("dueDay"), dep_date_str))
    unpaid_fallback_card.sort(key=lambda x: _due_day_distance(x.get("dueDay"), dep_date_str))
    unpaid_single_other.sort(key=lambda x: _due_day_distance(x.get("dueDay"), dep_date_str))
    unpaid_single_card = unpaid_issuer_card + unpaid_fallback_card
    paid_single_card = paid_issuer_card + paid_fallback_card

    # 복수 과목 합산 (같은 학생의 2개 이상 미납 행 합 == orig)
    unpaid_multi_issuer = []
    unpaid_multi_fallback = []
    paid_multi_self = []
    for bname, rows in by_base.items():
        if len(rows) < 2:
            continue
        if card_stu_set and bname not in card_stu_set:
            continue
        tot_r = sum(_safe_int(r.get("amount", 0)) for r in rows)
        if tot_r == orig and tot_r > 0:
            if all(_is_unpaid(r) for r in rows):
                if issuer and any(_matches_issuer(r) for r in rows):
                    unpaid_multi_issuer.append(rows)
                else:
                    unpaid_multi_fallback.append(rows)
            elif any(not _is_unpaid(r) for r in rows):
                paid_multi_self.append(rows)
    unpaid_multi_self = unpaid_multi_issuer + unpaid_multi_fallback

    # 3) 2명 합산 정산 추정 (같은 카드사 합산 조합을 최우선 정렬)
    unpaid_card_rows = [it for it in tuition_items if _is_card_stu(it) and _is_unpaid(it) and _safe_int(it.get("amount", 0)) > 0]
    pair_scored = []
    if not unpaid_issuer_card and not unpaid_multi_issuer and not extra_exact:
        for i in range(len(unpaid_card_rows)):
            for j in range(i + 1, len(unpaid_card_rows)):
                r1, r2 = unpaid_card_rows[i], unpaid_card_rows[j]
                if _safe_int(r1.get("amount", 0)) + _safe_int(r2.get("amount", 0)) == orig:
                    iss_score = int(_matches_issuer(r1)) + int(_matches_issuer(r2))
                    pair_scored.append((iss_score, (r1, r2)))
        for ex in card_extras:
            ex_amt = _safe_int(ex.get("amount", 0))
            rem = orig - ex_amt
            if rem > 0:
                for r1 in unpaid_card_rows:
                    if _safe_int(r1.get("amount", 0)) == rem:
                        iss_score = int(_matches_issuer(r1)) + 1
                        pair_scored.append((iss_score, (r1, {"name": f"{ex['name']}(외부)", "amount": ex_amt, "rowNum": 0})))

    pair_scored.sort(key=lambda x: -x[0])
    if pair_scored and pair_scored[0][0] == 2:
        pair_combos = [p for sc, p in pair_scored if sc == 2][:5]
    elif not unpaid_single_card and not unpaid_multi_self:
        pair_combos = [p for _, p in pair_scored][:5]
    else:
        pair_combos = []

    # 4) 기본 프리셀렉트 행 번호 리스트 (카드사+원금 정확 일치 최우선 -> 단일 후보일 때만 자동 선택)
    default_row_nums = []
    if not extra_exact:
        if len(unpaid_issuer_card) == 1 and not unpaid_multi_issuer:
            default_row_nums = [int(unpaid_issuer_card[0]["rowNum"])]
        elif len(unpaid_multi_issuer) == 1 and not unpaid_issuer_card:
            default_row_nums = [int(r["rowNum"]) for r in unpaid_multi_issuer[0]]
        elif not unpaid_issuer_card and not unpaid_multi_issuer:
            if len(unpaid_single_card) == 1 and not unpaid_multi_self:
                default_row_nums = [int(unpaid_single_card[0]["rowNum"])]
            elif len(unpaid_multi_self) == 1 and not unpaid_single_card:
                default_row_nums = [int(r["rowNum"]) for r in unpaid_multi_self[0]]
            elif len(pair_combos) == 1 and all(_safe_int(x.get("rowNum", 0)) > 0 for x in pair_combos[0]):
                default_row_nums = [int(x["rowNum"]) for x in pair_combos[0]]

    return {
        "est": est,
        "issuer": issuer,
        "extra_exact": extra_exact,
        "extra_combo": extra_combo,
        "unpaid_issuer_card": unpaid_issuer_card,
        "unpaid_fallback_card": unpaid_fallback_card,
        "unpaid_single_card": unpaid_single_card,
        "unpaid_single_other": unpaid_single_other,
        "unpaid_multi_issuer": unpaid_multi_issuer,
        "unpaid_multi_self": unpaid_multi_self,
        "paid_issuer_card": paid_issuer_card,
        "paid_single_card": paid_single_card,
        "paid_multi_self": paid_multi_self,
        "pair_combos": pair_combos,
        "default_row_nums": default_row_nums,
    }


def _resolve_default_tuition_ym(dep: dict, dep_year: int, dep_month: int, cur_items: list[dict], payer_map: dict) -> tuple[int, int]:
    """입금 카드의 기본 (연도, 월)을 결정 — 12월 선납(내년 1월) 시 납부내역(YYYY+1) 자동 제안."""
    init_y = _safe_int(dep.get("matchedYear"), dep_year)
    if not (2024 <= init_y <= 2035):
        init_y = dep_year
    init_m = _safe_int(dep.get("matchedMonth"), dep_month)
    if not (1 <= init_m <= 12):
        init_m = dep_month

    # 12월 입금인데 해당 학생의 12월이 이미 Y라면 다음 해(YYYY+1) 1월 시트 존재 여부 확인 후 자동 제안
    if init_y == dep_year and init_m == 12 and cur_items:
        g_idx = _guess_student_index(dep, cur_items, payer_map, 12)
        if g_idx > 0:
            stu_it = cur_items[g_idx - 1]
            st_12 = str((stu_it.get("statuses") or {}).get("12", "")).strip().upper()
            st_11 = str((stu_it.get("statuses") or {}).get("11", "")).strip().upper()
            if st_12 == "Y" and st_11 != "":
                nxt_b = _load_tuition_items(init_y + 1)
                if nxt_b.get("exists"):
                    stu_base = _norm_str(re.sub(r"\([^)]*\)", "", str(stu_it.get("name") or "")))
                    for nit in nxt_b.get("items", []):
                        if _norm_str(re.sub(r"\([^)]*\)", "", str(nit.get("name") or ""))) == stu_base:
                            if str((nit.get("statuses") or {}).get("1", "")).strip().upper() == "":
                                return init_y + 1, 1
                            break
    return init_y, init_m


def _cb_apply_sim_preset(bank: str, text: str):
    st.session_state["dep_sim_bank_sel"] = bank
    st.session_state["dep_sim_text_in"] = text


def _cb_apply_sms_preset(contact: str, text: str):
    st.session_state["dep_sms_sim_contact"] = contact
    st.session_state["dep_sms_sim_text"] = text


def _cb_apply_clip_preset(text: str):
    st.session_state["dep_clip_sim_text"] = text


def render():
    today_d = _today_kst()
    _ensure_bundle_loaded(today_d.year, force=False)
    cfg = _load_config()
    queue = _load_queue()
    book_requests = _load_book_requests()
    books_inv = _load_books_inventory()
    tuition_bundle = _load_tuition_items(today_d.year)
    tuition_items = tuition_bundle.get("items", [])
    cigar_customers = _load_cigar_customers()
    cigar_orders = _load_cigar_orders()

    if "dep_widget_ver" not in st.session_state:
        st.session_state["dep_widget_ver"] = 0
    wver = st.session_state["dep_widget_ver"]

    h1, h2, h3 = st.columns([5.0, 1.4, 1.4])
    with h1:
        st.subheader("📥 입금 · 교재 문자 자동화 (신한 · 우리은행 · 학원 책 시트 연동)")
    with h2:
        if st.button(
            "⚡ 빠른 확인",
            key="dep_quick_refresh",
            type="primary",
            help="방금 도착한 입금 알림과 교재 문자 예약만 1초대로 빠르게 불러옵니다.",
            use_container_width=True,
        ):
            _quick_refresh_deposits()
            st.rerun()
    with h3:
        if st.button(
            "🔄 전체 동기화",
            key="dep_refresh",
            help="원비 명단·교재 재고·시가샵 손님·설정까지 1회 통합 호출로 모두 새로고침합니다.",
            use_container_width=True,
        ):
            st.session_state["cal_tuition_cache"] = {}
            _ensure_bundle_loaded(today_d.year, force=True)
            st.toast("☁️ 전체 데이터 동기화 완료!")
            st.rerun()

    cur_ym = today_d.strftime("%Y-%m")
    pending_list = [x for x in queue if x.get("status", "pending") == "pending"]
    card_pending_list = [x for x in queue if x.get("status") == "card_logged"]
    processed_list = [x for x in queue if x.get("status", "pending") not in ("pending", "card_logged")]
    waiting_book_reqs = [x for x in book_requests if x.get("status", "waiting") == "waiting"]
    auto_this_month = [x for x in queue if x.get("status") == "auto_applied" and str(x.get("date", "")).startswith(cur_ym)]
    sett_this_month = [
        x for x in queue
        if x.get("status") in ("card_logged", "card_applied", "card_extra_checked", "card_checked")
        and str(x.get("date", "")).startswith(cur_ym)
    ]

    pending_sum = sum(_safe_int(x.get("amount", 0)) for x in pending_list)
    card_pending_sum = sum(_safe_int(x.get("amount", 0)) for x in card_pending_list)
    sett_sum_m = sum(_safe_int(x.get("amount", 0)) for x in sett_this_month)

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("⏳ 이체 확인 대기", f"{len(pending_list)}건", f"₩{pending_sum:,}" if pending_sum else "대기 없음")
    k2.metric("💳 미확인 카드 정산", f"{len(card_pending_list)}건", f"₩{card_pending_sum:,}" if card_pending_sum else f"이달 ₩{sett_sum_m:,}")
    k3.metric("📚 교재 문자 입금대기", f"{len(waiting_book_reqs)}건", f"재고 {len(books_inv)}권")
    k4.metric("🤖 이번 달 자동 Y 반영", f"{len(auto_this_month)}건", "자동 반영 ON" if cfg.get("autoApplyTuition") else "자동 반영 OFF")

    dep_tab_labels = {
        "pending": f"⏳ 확인 대기 ({len(pending_list)}건)",
        "cards": f"💳 카드 정산 ({len(card_pending_list)}건)",
        "book_sms": f"📚 교재 문자 예약 ({len(waiting_book_reqs)}건)",
        "log": f"✅ 처리 로그 ({len(processed_list)}건)",
        "cfg": "⚙️ 계좌 · 매핑 · 카드학생",
        "guide": "🧪 테스트 & 📱 MacroDroid 설정",
    }
    active_dep_tab = st.radio(
        "입금 자동화 탭",
        list(dep_tab_labels.keys()),
        format_func=lambda k: dep_tab_labels[k],
        horizontal=True,
        label_visibility="collapsed",
        key="dep_active_tab",
    )

    stu_labels = ["— 학생 선택 —"] + [
        f"[{it.get('grade', '-')}] {it['name']} (매월 {it.get('dueDay') or '-'}일 · ₩{_safe_int(it.get('amount', 0)):,})"
        for it in tuition_items
    ]
    book_labels = ["— 매출만 반영 (재고 차감 안 함) —"] + [
        f"#{b.get('id', i + 1)} [{b.get('grade', 'B')}급] {b.get('title', '')} (산정가 ₩{_book_assessed_price(b):,} · 재고 {b.get('qty', 1)})"
        for i, b in enumerate(books_inv)
    ]

    # ==========================================================================
    # TAB 1: ⏳ 확인 대기함
    # ==========================================================================
    if active_dep_tab == "pending":
        if not pending_list:
            st.success("🎉 현재 확인 대기 중인 입금 알림이 없습니다.")
            st.caption(
                "신한·우리은행 입금 알림이 도착하면 이곳에 자동 분류되어 올라옵니다. "
                "(카드 매출 정산 입금은 **[💳 카드 정산]** 탭에서 원금 역산과 미납 학생 후보를 보고 1클릭으로 처리할 수 있습니다.)"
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
                    linked_req_id = str(dep.get("linkedBookRequestId") or "")

                    try:
                        dep_dt = date.fromisoformat(dep_date)
                        dep_year, dep_month = dep_dt.year, dep_dt.month
                    except Exception:
                        dep_year, dep_month = today_d.year, today_d.month

                    target_year_init, target_month = _resolve_default_tuition_ym(
                        dep, dep_year, dep_month, tuition_items, cfg.get("payerMap", {})
                    )
                    yr_opts_p = sorted({today_d.year - 1, today_d.year, today_d.year + 1, dep_year, target_year_init})
                    sel_y_key = f"dep_yr_{did}_{wver}"
                    cur_sel_y = int(st.session_state.get(sel_y_key, target_year_init))
                    if cur_sel_y not in yr_opts_p:
                        cur_sel_y = target_year_init
                    card_t_bundle = _load_tuition_items(cur_sel_y)
                    card_t_items = card_t_bundle.get("items", []) if card_t_bundle.get("exists") else []
                    card_stu_labels = ["— 학생 선택 —"] + [
                        f"[{it.get('grade', '-')}] {it['name']} (매월 {it.get('dueDay') or '-'}일 · ₩{_safe_int(it.get('amount', 0)):,})"
                        for it in card_t_items
                    ]

                    with st.container(border=True):
                        top1, top2 = st.columns([4.5, 1.8])
                        core_hint = f" → `{sender_core}`" if (sender_core and _norm_str(sender_core) != _norm_str(sender)) else ""
                        top1.markdown(
                            f"{bank_icon} **{bank}**{acct_txt} &nbsp;·&nbsp; **{sender}**{core_hint} &nbsp;·&nbsp; "
                            f"**`₩{amt:,}`** &nbsp; `{cat_badge}`"
                        )
                        top2.caption(f"🕒 {rec_at}")

                        matched_bk_req = (
                            _find_matching_book_request_local(dep, waiting_book_reqs)
                            if (cat in ("book", "academy_book") or amt < _safe_int(cfg.get("bookMaxAmount", 60000), 60000))
                            else None
                        )
                        if matched_bk_req and not linked_req_id:
                            linked_req_id = str(matched_bk_req.get("id") or "")

                        if dep.get("appliedNote"):
                            st.caption(f"💡 {dep['appliedNote']}")
                        if dep.get("suggestedBookTitle"):
                            st.caption(
                                f"📩 문자/재고 추천 교재: **[{dep.get('suggestedBookGrade', '')}급] {dep['suggestedBookTitle']}**"
                            )
                        elif matched_bk_req:
                            st.caption(
                                f"📩 교재 예약 일치 추천: **{matched_bk_req.get('studentName') or '학생미상'}** · "
                                f"**[{matched_bk_req.get('matchedBookGrade', '')}급] {matched_bk_req.get('matchedBookTitle', '')}** "
                                f"(₩{_safe_int(matched_bk_req.get('amount', 0)):,})"
                            )

                        with st.expander("원본 알림 문구 보기", expanded=False):
                            st.code(str(dep.get("rawText") or ""), language=None)

                        # --- 액션 영역: 1) 학원비·교재비 | 2) 시가샵 | 3) 무시 ---
                        a_col1, a_col2, a_col3 = st.columns([3.2, 2.0, 1.2])

                        with a_col1:
                            def_stu_idx = _guess_student_index(dep, card_t_items, cfg.get("payerMap", {}), target_month, matched_bk_req=matched_bk_req)
                            sc1, sc_y, sc2 = st.columns([2.5, 1.05, 0.9])
                            sel_stu_idx = sc1.selectbox(
                                "학생 선택",
                                options=list(range(len(card_stu_labels))),
                                index=min(def_stu_idx, len(card_stu_labels) - 1),
                                format_func=lambda i: card_stu_labels[i],
                                label_visibility="collapsed",
                                key=f"dep_stu_{did}_{cur_sel_y}_{wver}",
                            )
                            sel_y = sc_y.selectbox(
                                "연도",
                                options=yr_opts_p,
                                index=yr_opts_p.index(target_year_init),
                                format_func=lambda y: f"{y}년",
                                label_visibility="collapsed",
                                key=sel_y_key,
                            )
                            sel_m = sc2.selectbox(
                                "월",
                                options=list(range(1, 13)),
                                index=target_month - 1,
                                format_func=lambda m: f"{m}월",
                                label_visibility="collapsed",
                                key=f"dep_mon_{did}_{wver}",
                            )
                            if not card_t_bundle.get("exists"):
                                st.caption(f"⚠️ 학원 시트에 `납부내역({sel_y})` 탭이 아직 없습니다.")

                            # 교재비 또는 합산 입금 시 '책' 탭 재고 선택 드롭다운 표시
                            sel_book_idx = 0
                            combo_also_book = False
                            if cat in ("book", "academy_book") or amt < _safe_int(cfg.get("bookMaxAmount", 60000), 60000):
                                def_bk_idx = _guess_book_index(dep, books_inv, matched_bk_req=matched_bk_req)
                                sel_book_idx = st.selectbox(
                                    "차감할 교재 선택 ('학원' 시트 '책' 탭)",
                                    options=list(range(len(book_labels))),
                                    index=min(def_bk_idx, len(book_labels) - 1),
                                    format_func=lambda i: book_labels[i],
                                    label_visibility="collapsed",
                                    key=f"dep_bk_{did}_{wver}",
                                )
                                if cat == "academy_book" and book_amt > 0:
                                    combo_also_book = st.checkbox(
                                        f"차액 교재비(₩{book_amt:,})도 '책' 탭 매출·재고에 함께 반영",
                                        value=True,
                                        key=f"dep_combo_bk_{did}_{wver}",
                                    )

                            b_ac1, b_ac2, b_ac3 = st.columns([1.4, 1.6, 1.7])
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
                                chosen_it = card_t_items[sel_stu_idx - 1]
                                try:
                                    sheet_api.update_tuition(
                                        year=int(sel_y),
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

                                    extra_bk = ""
                                    if combo_also_book and book_amt > 0:
                                        chosen_bk = books_inv[sel_book_idx - 1] if sel_book_idx > 0 else None
                                        bk_res = sheet_api.record_book_sale(
                                            sale_date=dep_date,
                                            amount=book_amt,
                                            student=chosen_it["name"],
                                            book_title=chosen_bk["title"] if chosen_bk else "",
                                            book_grade=chosen_bk["grade"] if chosen_bk else "",
                                            book_id=int(chosen_bk.get("id", 0)) if chosen_bk else 0,
                                            remove_from_inventory=bool(chosen_bk),
                                            request_id=linked_req_id,
                                            note=f"원비+교재비 합산({sender})",
                                        )
                                        done_combo_req = str(bk_res.get("completedRequestId") or linked_req_id or "")
                                        dep["appliedBookInfo"] = {
                                            "saleDate": dep_date,
                                            "amount": book_amt,
                                            "removedBook": bk_res.get("removedBook"),
                                            "requestId": done_combo_req,
                                        }
                                        extra_bk = (
                                            f" + 📚 책매출 ₩{book_amt:,}"
                                            + (f" ({chosen_bk['title']} 재고삭제)" if chosen_bk else "")
                                        )
                                        _apply_local_book_sale(bk_res, done_combo_req)

                                    dep["status"] = "applied_academy"
                                    dep["matchedStudent"] = chosen_it["name"]
                                    dep["matchedRowNum"] = chosen_it["rowNum"]
                                    dep["matchedRows"] = [int(chosen_it["rowNum"])]
                                    dep["matchedMonth"] = int(sel_m)
                                    dep["matchedYear"] = int(sel_y)
                                    dep["appliedNote"] = f"{sel_y}년 {sel_m}월 '{chosen_it['name']}' Y 반영 완료{extra_bk}"
                                    _apply_local_tuition_status(int(sel_y), [int(chosen_it["rowNum"])], int(sel_m), "Y")
                                    _save_queue(queue, f"'{chosen_it['name']}' {sel_y}년 {sel_m}월 학원비(Y) 시트 반영 완료!")
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"학원비 Y 반영 실패: {e}")

                            if b_ac3.button(
                                "📚 매출+재고 반영",
                                key=f"dep_ok_book_{did}",
                                type="primary" if cat == "book" else "secondary",
                                help="학원 시트 '책' 탭의 해당 월 매출에 합산하고, 선택한 교재를 재고에서 바로 삭제(또는 수량 -1)합니다.",
                                use_container_width=True,
                            ):
                                try:
                                    stu_name = ""
                                    if sel_stu_idx > 0 and sel_stu_idx <= len(card_t_items):
                                        chosen_it = card_t_items[sel_stu_idx - 1]
                                        stu_name = chosen_it["name"]
                                        dep["matchedStudent"] = stu_name
                                        learn_key = sender_core if (sender_core and sender_core != "입금자 미상") else sender
                                        if learn_payer and learn_key and learn_key != "입금자 미상":
                                            cfg.setdefault("payerMap", {})[learn_key] = {
                                                "studentName": stu_name,
                                                "rawName": str(chosen_it.get("rawName", stu_name)),
                                            }
                                            _save_config(cfg, f"'{learn_key}' → '{stu_name}' 매핑을 학습했습니다.")

                                    chosen_bk = books_inv[sel_book_idx - 1] if sel_book_idx > 0 else None
                                    eff_req_obj = _find_matching_book_request_local(
                                        dep,
                                        waiting_book_reqs,
                                        student_override=stu_name,
                                        book_title_override=chosen_bk["title"] if chosen_bk else "",
                                    )
                                    eff_req_id = linked_req_id or (str(eff_req_obj.get("id") or "") if eff_req_obj else "")
                                    bk_res = sheet_api.record_book_sale(
                                        sale_date=dep_date,
                                        amount=amt,
                                        student=stu_name,
                                        book_title=chosen_bk["title"] if chosen_bk else "",
                                        book_grade=chosen_bk["grade"] if chosen_bk else "",
                                        book_id=int(chosen_bk.get("id", 0)) if chosen_bk else 0,
                                        remove_from_inventory=bool(chosen_bk),
                                        request_id=eff_req_id,
                                        note=f"입금자동화({bank} · {sender})",
                                    )
                                    done_req_id = str(bk_res.get("completedRequestId") or eff_req_id or "")
                                    dep["status"] = "applied_book"
                                    dep["category"] = "book"
                                    dep["bookAmount"] = amt
                                    dep["appliedBookInfo"] = {
                                        "saleDate": dep_date,
                                        "amount": amt,
                                        "removedBook": bk_res.get("removedBook"),
                                        "requestId": done_req_id,
                                    }
                                    inv_msg = (
                                        f" · '{chosen_bk['title']}' 재고 삭제"
                                        if bk_res.get("inventoryAction") == "deleted"
                                        else (
                                            f" · '{chosen_bk['title']}' 수량 -1"
                                            if bk_res.get("inventoryAction") == "decremented"
                                            else " · 매출만 반영"
                                        )
                                    )
                                    stu_suffix = f" ({stu_name})" if stu_name else ""
                                    dep["appliedNote"] = (
                                        f"📚 '책' 탭 {bk_res.get('month', cur_ym)} 매출 +₩{amt:,}{inv_msg}{stu_suffix}"
                                    )
                                    _apply_local_book_sale(bk_res, done_req_id)
                                    _save_queue(queue, f"'책' 탭 매출 ₩{amt:,} 반영 완료!")
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"'책' 탭 매출·재고 반영 실패: {e}")

                        with a_col2:
                            matched_cust = _find_matching_customer(sender, sender_core, cigar_customers)
                            matched_cigar_ord = _find_matching_cigar_order_local(dep, cigar_orders)
                            has_cigar_ord = bool(matched_cigar_ord and str(matched_cigar_ord.get("itemsText") or "").strip())
                            if has_cigar_ord:
                                ord_preview = str(matched_cigar_ord.get("itemsText") or "").replace("\n", " / ")[:48]
                                st.caption(f"🚬 품목예약 연결됨: `{ord_preview}`")

                            btn_cigar_lbl = "📦 시가샵 품목 입력 (예약 불러오기)" if has_cigar_ord else "📦 시가샵 품목 입력"
                            if st.button(
                                btn_cigar_lbl,
                                key=f"dep_go_cigar_{did}",
                                type="primary" if (cat == "cigar" or has_cigar_ord) else "secondary",
                                help="시가샵 관리 → 매출관리 탭으로 이동하며 입금자명·예약 품목·금액·날짜를 자동 채워줍니다.",
                                use_container_width=True,
                            ):
                                prefill_sender = (
                                    matched_cust["name"]
                                    if matched_cust
                                    else (
                                        str((matched_cigar_ord or {}).get("customerName") or "").strip()
                                        or (sender_core if sender_core != "입금자 미상" else "")
                                    )
                                )
                                prefill_phone = (
                                    str(matched_cust.get("phone") or "").strip()
                                    if matched_cust
                                    else str((matched_cigar_ord or {}).get("phone") or "").strip()
                                )
                                st.session_state["pos_prefill_deposit"] = {
                                    "depositId": did,
                                    "date": dep_date,
                                    "bank": bank,
                                    "sender": prefill_sender,
                                    "phone": prefill_phone,
                                    "amount": amt,
                                    "cigarOrderId": str((matched_cigar_ord or {}).get("id") or ""),
                                    "itemsText": str((matched_cigar_ord or {}).get("itemsText") or "").strip(),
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
                                            cigar_order_id=str((matched_cigar_ord or {}).get("id") or ""),
                                        )
                                        dep["status"] = "applied_cigar"
                                        dep["appliedNote"] = (
                                            f"시가샵 매출 ₩{amt:,} 즉시 반영"
                                            + (f" (+손님 {matched_cust['name']})" if cust_payload else "")
                                        )
                                        _save_queue(queue, f"시가샵 매출 ₩{amt:,} 반영 완료!")
                                        for k_clr in ("cigar_customers", "cigar_orders", "asset_cigar_cf"):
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
    # TAB 2: 💳 카드 정산 (수수료 역산 원금 + 카드 결제 학생 1클릭 Y / 외부 정산 확인)
    # ==========================================================================
    elif active_dep_tab == "cards":
        if not card_pending_list:
            st.success("🎉 현재 확인 대기 중인 카드 정산 입금이 없습니다.")
            st.caption(
                f"이번 달({cur_ym}) 누적 카드 정산: **{len(sett_this_month)}건 · `₩{sett_sum_m:,}`** "
                "(처리 완료된 내역은 **[✅ 처리 로그 → 💳 카드 정산]**에서 확인 및 취소할 수 있습니다.)"
            )
        else:
            st.caption(
                "카드사 정산 입금액에서 **신용(0.4%) · 체크(0.15%) · 혼합 수수료**를 자동 역산해 원 결제금액과 "
                "**등록된 카드 결제 학생 미납 후보**를 추천합니다. 같은 날 여러 명이 합산 정산된 경우 학생을 여러 명 선택해 일괄 `Y` 반영할 수 있습니다."
            )

            # 카드 학생을 위쪽에 우선 정렬한 연도별 옵션 맵 빌더
            issuer_map_ui = cfg.get("cardStudentIssuers") or {}
            card_stu_set_ui = {_norm_str(x) for x in (cfg.get("cardStudents") or []) if str(x).strip()}
            for k_iss in issuer_map_ui:
                bk_i = _norm_str(re.sub(r"\([^)]*\)", "", str(k_iss or "")))
                if bk_i:
                    card_stu_set_ui.add(bk_i)

            def _build_card_year_ctx(yr_val: int):
                yb = _load_tuition_items(yr_val)
                y_items = yb.get("items", []) if yb.get("exists") else []
                ord_t = sorted(
                    y_items,
                    key=lambda it: (
                        0 if _norm_str(re.sub(r"\([^)]*\)", "", str(it.get("name") or ""))) in card_stu_set_ui else 1,
                        _safe_int(it.get("rowNum", 999)),
                    ),
                )
                return yb, ord_t, {int(it["rowNum"]): it for it in ord_t}, [int(it["rowNum"]) for it in ord_t]

            def _fmt_card_stu_opt(rnum: int, m_num: int, r_map: dict) -> str:
                it = r_map.get(rnum)
                if not it:
                    return str(rnum)
                b_n = _norm_str(re.sub(r"\([^)]*\)", "", str(it.get("name") or "")))
                iss_lst = _get_student_issuers(it, issuer_map_ui)
                if iss_lst:
                    c_tag = f"💳[{'/'.join(iss_lst)}]"
                elif b_n in card_stu_set_ui:
                    c_tag = "💳"
                else:
                    c_tag = "·"
                st_v = str((it.get("statuses") or {}).get(str(m_num), "")).strip().upper()
                st_tag = " [이미Y]" if st_v == "Y" else (" [X]" if st_v == "X" else " [미납]")
                return f"{c_tag} {it['name']} (₩{_safe_int(it.get('amount', 0)):,} · {it.get('dueDay') or '-'}일){st_tag}"

            for idx_c, dep in enumerate(card_pending_list):
                did = str(dep.get("id") or f"card_{idx_c}")
                sender = str(dep.get("sender") or "카드사")
                settled_amt = _safe_int(dep.get("amount", 0))
                dep_date = str(dep.get("date") or today_d.isoformat())
                rec_at = str(dep.get("receivedAt") or dep_date)
                try:
                    dep_dt = date.fromisoformat(dep_date)
                    dep_year, dep_month = dep_dt.year, dep_dt.month
                except Exception:
                    dep_year, dep_month = today_d.year, today_d.month

                target_y_init = _safe_int(dep.get("matchedYear"), dep_year)
                if not (2024 <= target_y_init <= 2035):
                    target_y_init = dep_year
                target_m_init = _safe_int(dep.get("matchedMonth"), dep_month)
                if not (1 <= target_m_init <= 12):
                    target_m_init = dep_month

                yr_opts_c = sorted({today_d.year - 1, today_d.year, today_d.year + 1, dep_year, target_y_init})
                sel_y_c_key = f"card_yr_{did}_{wver}"
                sel_m_key = f"card_mon_{did}_{wver}"
                cur_sel_y = int(st.session_state.get(sel_y_c_key, target_y_init))
                if cur_sel_y not in yr_opts_c:
                    cur_sel_y = target_y_init
                cur_sel_m = int(st.session_state.get(sel_m_key, target_m_init))
                card_y_bundle, ordered_tuition, row_to_item, row_options = _build_card_year_ctx(cur_sel_y)
                sug = _suggest_card_matches(dep, ordered_tuition, cfg, cur_sel_m, dep_date)
                est = sug["est"]
                orig_amt = est["orig"]
                fee_amt = max(0, orig_amt - settled_amt)

                with st.container(border=True):
                    ct1, ct2 = st.columns([4.6, 1.6])
                    ct1.markdown(
                        f"💳 **{sender}** &nbsp;·&nbsp; 정산 **`₩{settled_amt:,}`** &nbsp;→&nbsp; "
                        f"역산 원금 **`₩{orig_amt:,}`** &nbsp;`{est['cardType']}` *(수수료 ₩{fee_amt:,})*"
                    )
                    ct2.caption(f"🕒 {rec_at}")

                    # 추천 배너 표시 (카드사+원금 정확 일치 최우선)
                    card_iss = sug.get("issuer", "")
                    hints = []
                    if sug["extra_exact"]:
                        for ex in sug["extra_exact"]:
                            ex_note = f" ({ex['note']})" if ex.get("note") else ""
                            hints.append(f"👩 **외부/엄마 학생 일치:** `{ex['name']}` ₩{_safe_int(ex['amount']):,}{ex_note}")
                    if sug["extra_combo"]:
                        for ec in sug["extra_combo"]:
                            ex = ec["extra"]
                            hints.append(
                                f"👩 **외부/엄마 학생 + 교재 추정:** `{ex['name']}` ₩{_safe_int(ex['amount']):,} + 책 ₩{ec['bookDiff']:,}"
                            )
                    if sug["unpaid_issuer_card"]:
                        names_iss = ", ".join(
                            f"**{x['name']}**(납부일 {x.get('dueDay') or '-'}일)" for x in sug["unpaid_issuer_card"]
                        )
                        hints.append(f"🎯 **[{card_iss}카드 + 원금] 1순위 추천 ({cur_sel_m}월 미납):** {names_iss}")
                    if sug["unpaid_multi_issuer"]:
                        for grp in sug["unpaid_multi_issuer"]:
                            hints.append(f"🎯 **[{card_iss}카드] 복수 과목 합산 1순위 추천:** " + " + ".join(f"**{r['name']}**" for r in grp))
                    if sug["unpaid_fallback_card"]:
                        names_fb = ", ".join(
                            f"{x['name']}({x.get('dueDay') or '-'}일)" for x in sug["unpaid_fallback_card"]
                        )
                        if sug["unpaid_issuer_card"] or sug["unpaid_multi_issuer"]:
                            hints.append(f"ℹ️ 같은 원비의 다른 카드사 미납 학생: {names_fb}")
                        else:
                            hints.append(f"🏫 **카드 미납 후보 ({cur_sel_m}월 · 타 카드 사용 가능성):** {names_fb}")
                    if sug["unpaid_multi_self"] and not sug["unpaid_multi_issuer"]:
                        for grp in sug["unpaid_multi_self"]:
                            hints.append("🏫 **복수 과목 합산 미납 후보:** " + " + ".join(f"**{r['name']}**" for r in grp))
                    if sug["pair_combos"]:
                        p_txts = [
                            " + ".join(f"{x['name']}(₩{_safe_int(x.get('amount', 0)):,})" for x in pair)
                            for pair in sug["pair_combos"]
                        ]
                        iss_tag = f"[{card_iss}] " if card_iss else ""
                        hints.append(f"🧩 **{iss_tag}합산 정산 추정 (2건):** " + " / ".join(p_txts))
                    if not hints and sug["unpaid_single_other"]:
                        o_names = ", ".join(x["name"] for x in sug["unpaid_single_other"])
                        hints.append(f"ℹ️ 일반 학생 중 동일 원비 미납: {o_names}")

                    if hints:
                        st.info("  \n".join(hints))

                    paid_iss_refs = [f"🎯{x['name']}({card_iss})" for x in sug["paid_issuer_card"]]
                    paid_other_refs = [x["name"] for x in sug["paid_single_card"] if x not in sug["paid_issuer_card"]]
                    paid_multi_refs = [" + ".join(r["name"] for r in grp) for grp in sug["paid_multi_self"]]
                    all_paid_refs = paid_iss_refs + paid_other_refs + paid_multi_refs
                    if all_paid_refs:
                        st.caption(f"참고 — {cur_sel_m}월 이미 `Y` 완료된 동일 원비 카드 학생: {', '.join(all_paid_refs)}")

                    # 액션 행: 학생 멀티셀렉트 + 연도 선택 + 월 선택
                    ac1, ac_y, ac2 = st.columns([3.8, 0.95, 0.85])
                    def_rows = [r for r in sug["default_row_nums"] if r in row_to_item]
                    sel_rows = ac1.multiselect(
                        "Y 반영할 학생 선택 (합산 정산 시 여러 명 선택 가능)",
                        options=row_options,
                        default=def_rows,
                        format_func=lambda r, m=cur_sel_m, rm=row_to_item: _fmt_card_stu_opt(r, m, rm),
                        key=f"card_stus_{did}_{cur_sel_y}_{wver}",
                    )
                    sel_y_card = ac_y.selectbox(
                        "반영 연도",
                        options=yr_opts_c,
                        index=yr_opts_c.index(target_y_init),
                        format_func=lambda y: f"{y}년",
                        key=sel_y_c_key,
                    )
                    sel_m_card = ac2.selectbox(
                        "반영 월",
                        options=list(range(1, 13)),
                        index=target_m_init - 1,
                        format_func=lambda m: f"{m}월",
                        key=sel_m_key,
                    )
                    if not card_y_bundle.get("exists"):
                        st.caption(f"⚠️ 학원 시트에 `납부내역({sel_y_card})` 탭이 아직 없습니다.")

                    sel_sum = sum(_safe_int(row_to_item[r].get("amount", 0)) for r in sel_rows if r in row_to_item)
                    if sel_rows and orig_amt > 0:
                        diff_c = orig_amt - sel_sum
                        if diff_c == 0:
                            st.caption(f"✅ 선택 원비 합계 **`₩{sel_sum:,}`** = 역산 원금 정확 일치")
                        else:
                            st.caption(f"⚠️ 선택 원비 합계 `₩{sel_sum:,}` (역산 원금 대비 차액 `{diff_c:+,}원`)")

                    learn_card_iss = False
                    if card_iss and sel_rows:
                        missing_iss = [
                            row_to_item[r]["name"]
                            for r in sel_rows
                            if r in row_to_item and card_iss not in _get_student_issuers(row_to_item[r], issuer_map_ui)
                        ]
                        if missing_iss:
                            learn_card_iss = st.checkbox(
                                f"🧠 다음부터 [{card_iss}카드]를 {', '.join(missing_iss)} 주력 카드에 추가 기억",
                                value=False,
                                key=f"card_learn_iss_{did}_{wver}",
                            )

                    cb1, cb2, cb3 = st.columns([2.0, 1.8, 1.6])
                    has_extra_hit = bool(sug["extra_exact"] or sug["extra_combo"])
                    if cb1.button(
                        f"✅ 선택 학생 Y 반영 ({len(sel_rows)}명)" if sel_rows else "✅ 선택 학생 Y 반영",
                        key=f"card_ok_y_{did}",
                        type="primary" if (sel_rows and not has_extra_hit) else "secondary",
                        disabled=(len(sel_rows) == 0),
                        use_container_width=True,
                    ):
                        try:
                            applied_names = []
                            for r_num in sel_rows:
                                it_c = row_to_item[r_num]
                                sheet_api.update_tuition(
                                    year=int(sel_y_card),
                                    row_num=int(r_num),
                                    month=int(sel_m_card),
                                    status="Y",
                                    note="",
                                    expected_name=str(it_c.get("rawName", "")),
                                )
                                applied_names.append(it_c["name"])

                            dep["status"] = "card_applied"
                            dep["estimatedOriginal"] = orig_amt
                            dep["cardType"] = est["cardType"]
                            dep["matchedStudent"] = " + ".join(applied_names)
                            dep["matchedRowNum"] = int(sel_rows[0])
                            dep["matchedRows"] = [int(r) for r in sel_rows]
                            dep["matchedMonth"] = int(sel_m_card)
                            dep["matchedYear"] = int(sel_y_card)
                            if card_iss and learn_card_iss:
                                iss_cfg = cfg.setdefault("cardStudentIssuers", {})
                                cfg_changed = False
                                for r_num in sel_rows:
                                    it_l = row_to_item[r_num]
                                    l_key = it_l["name"]
                                    cur_lst = list(iss_cfg.get(l_key) or [])
                                    if card_iss not in cur_lst:
                                        cur_lst.append(card_iss)
                                        iss_cfg[l_key] = cur_lst
                                        b_nm = re.sub(r"\([^)]*\)", "", l_key).strip()
                                        if b_nm and b_nm not in cfg.setdefault("cardStudents", []):
                                            cfg["cardStudents"].append(b_nm)
                                        cfg_changed = True
                                if cfg_changed:
                                    _save_config(cfg, f"'{', '.join(applied_names)}' 주력 카드사에 [{card_iss}]을(를) 추가 학습했습니다.")

                            dep["appliedNote"] = (
                                f"💳 카드 원금 ₩{orig_amt:,}({est['cardType']}) → "
                                f"{sel_y_card}년 {sel_m_card}월 '{' + '.join(applied_names)}' Y 반영 완료"
                            )
                            _apply_local_tuition_status(int(sel_y_card), [int(r) for r in sel_rows], int(sel_m_card), "Y")
                            _save_queue(queue, f"카드 정산 '{' + '.join(applied_names)}' {sel_y_card}년 {sel_m_card}월 Y 반영 완료!")
                            st.rerun()
                        except Exception as e:
                            st.error(f"카드 원비 Y 반영 실패: {e}")

                    extra_btn_lbl = (
                        f"👩 {sug['extra_exact'][0]['name']} 정산 확인"
                        if sug["extra_exact"]
                        else (
                            f"👩 {sug['extra_combo'][0]['extra']['name']}+책 확인"
                            if sug["extra_combo"]
                            else "👩 외부·엄마 정산 확인"
                        )
                    )
                    if cb2.button(
                        extra_btn_lbl,
                        key=f"card_ok_ext_{did}",
                        type="primary" if has_extra_hit else "secondary",
                        help="내 학원 납부내역(Y)은 건드리지 않고 엄마 학생 등 외부 카드 정산 확인 완료로 처리합니다.",
                        use_container_width=True,
                    ):
                        if sug["extra_exact"]:
                            ex0 = sug["extra_exact"][0]
                            ex_msg = f"👩 {ex0['name']} (₩{_safe_int(ex0['amount']):,}) 외부·엄마 카드 정산 확인 완료"
                        elif sug["extra_combo"]:
                            ec0 = sug["extra_combo"][0]
                            ex_msg = (
                                f"👩 {ec0['extra']['name']} (₩{_safe_int(ec0['extra']['amount']):,} + 책 ₩{ec0['bookDiff']:,}) "
                                f"외부·엄마 카드 정산 확인 완료"
                            )
                        else:
                            ex_msg = f"👩 외부·엄마 카드 정산 확인 완료 (역산 원금 ₩{orig_amt:,})"
                        dep["status"] = "card_extra_checked"
                        dep["estimatedOriginal"] = orig_amt
                        dep["cardType"] = est["cardType"]
                        dep["appliedNote"] = ex_msg
                        _save_queue(queue, ex_msg)
                        st.rerun()

                    if cb3.button(
                        "✔️ 이미 Y 반영됨",
                        key=f"card_ok_chk_{did}",
                        help="현장 결제 시 이미 시트에 Y를 체크해 둔 경우, 중복 반영 없이 확인 완료 처리합니다.",
                        use_container_width=True,
                    ):
                        dep["status"] = "card_checked"
                        dep["estimatedOriginal"] = orig_amt
                        dep["cardType"] = est["cardType"]
                        dep["appliedNote"] = f"✔️ 카드 정산 확인 완료 (역산 원금 ₩{orig_amt:,} · {est['cardType']} · 기존 Y 유지)"
                        _save_queue(queue, "카드 정산 확인 완료로 처리했습니다.")
                        st.rerun()

    # ==========================================================================
    # TAB 2: 📚 교재 문자 예약 (발신 문자 자동 수신 + 빠른 출고 예약/문자 생성)
    # ==========================================================================
    elif active_dep_tab == "book_sms":
        st.caption(
            "학부모님께 교재비 이체 문자를 보내면 MacroDroid가 자동 파싱해 아래 리스트에 올려둡니다. "
            "이후 책값이 입금되면 학생·금액이 자동 연결되어 `학원` 시트 **`책` 탭 매출 합산 + 재고 행 삭제**까지 1클릭(또는 자동)으로 처리됩니다."
        )

        # 빠른 예약 2가지 (① 재고 선택 + 문자 생성 / ② 보낸 문자 복붙)
        q_col1, q_col2 = st.columns(2)
        with q_col1:
            with st.container(border=True):
                st.markdown("#### 📤 재고 선택 → 문자 문구 생성 + 입금 예약")
                st.caption("채팅+(RCS)·장문 MMS가 누락될 때 여기서 바로 문구를 복사하고 예약할 수 있습니다.")
                r_stu_idx = st.selectbox(
                    "학생 선택",
                    options=list(range(len(stu_labels))),
                    format_func=lambda i: stu_labels[i],
                    key=f"bk_req_stu_{wver}",
                )
                r_bk_idx = st.selectbox(
                    "출고할 교재 선택 ('책' 탭 실시간 재고)",
                    options=list(range(len(book_labels))),
                    format_func=lambda i: book_labels[i],
                    key=f"bk_req_bk_{wver}",
                )
                sel_bk_obj = books_inv[r_bk_idx - 1] if r_bk_idx > 0 else None
                default_bk_price = _book_assessed_price(sel_bk_obj) if sel_bk_obj else 15000
                r_amt = st.number_input(
                    "안내할 금액 (원)",
                    min_value=1000,
                    max_value=100000,
                    value=int(default_bk_price),
                    step=500,
                    key=f"bk_req_amt_{r_bk_idx}_{wver}",
                )
                if r_stu_idx > 0:
                    s_name = tuition_items[r_stu_idx - 1]["name"]
                    s_short = s_name[1:] if len(s_name) >= 3 and "(" not in s_name else s_name
                    b_title_txt = sel_bk_obj["title"] if sel_bk_obj else "교재"
                    g_note = f" ({sel_bk_obj['grade']}급)" if (sel_bk_obj and sel_bk_obj.get("grade") in ("B", "C")) else ""
                    gen_sms = f"어머니 {s_short} 오늘부터 [{b_title_txt}]{g_note} 시작합니다. 책 {int(r_amt):,}원 이체 부탁드리겠습니다."
                    st.code(gen_sms, language=None)
                else:
                    gen_sms = ""

                if st.button(
                    "📌 입금 대기 예약 등록",
                    type="primary",
                    disabled=(r_stu_idx == 0),
                    key="bk_req_add_manual",
                    use_container_width=True,
                ):
                    try:
                        s_name = tuition_items[r_stu_idx - 1]["name"]
                        res = sheet_api.ingest_book_sms(
                            contact=f"{s_name} 모",
                            text=gen_sms,
                            student=s_name,
                            book_title=sel_bk_obj["title"] if sel_bk_obj else "",
                            book_grade=sel_bk_obj["grade"] if sel_bk_obj else "",
                            book_id=int(sel_bk_obj.get("id", 0)) if sel_bk_obj else 0,
                            amount=int(r_amt),
                            dry_run=False,
                        )
                        if res.get("ignored"):
                            st.info(f"등록 제외: {res.get('reason')}")
                        else:
                            if isinstance(res.get("item"), dict):
                                st.session_state.setdefault("dep_book_requests", []).insert(0, res["item"])
                            st.toast(f"☁️ '{s_name}' 교재 입금 예약 등록 완료!")
                            st.rerun()
                    except Exception as e:
                        st.error(f"예약 등록 실패: {e}")

        with q_col2:
            with st.container(border=True):
                st.markdown("#### 📋 이미 보낸 문자 붙여넣기 → 자동 파싱 예약")
                st.caption("휴대폰에서 보낸 문자를 붙여넣으면 학생·교재·금액을 자동 분석해 등록합니다.")
                p_contact = st.text_input("수신 연락처 이름 (선택)", placeholder="예: 홍길동 모", key=f"bk_paste_c_{wver}")
                p_text = st.text_area(
                    "보낸 문자 본문",
                    height=130,
                    placeholder="예: 어머니 길동이 오늘부터 오투 1-1 시작합니다. 책 16575원 이체 부탁드립니다",
                    key=f"bk_paste_t_{wver}",
                )
                if st.button(
                    "🔍 문자 파싱 후 예약 등록",
                    type="primary",
                    disabled=(not p_text.strip()),
                    key="bk_req_add_paste",
                    use_container_width=True,
                ):
                    try:
                        res = sheet_api.ingest_book_sms(
                            contact=p_contact.strip(),
                            text=p_text.strip(),
                            dry_run=False,
                        )
                        if res.get("ignored"):
                            st.warning(f"교재 문자로 인식되지 않았습니다: `{res.get('reason')}`")
                        else:
                            it = res.get("item") or {}
                            if isinstance(it, dict) and it:
                                st.session_state.setdefault("dep_book_requests", []).insert(0, it)
                            st.toast(
                                f"☁️ 예약 등록 완료: {it.get('studentName') or '학생 미상'} · "
                                f"₩{_safe_int(it.get('amount', 0)):,}"
                            )
                            st.rerun()
                    except Exception as e:
                        st.error(f"파싱 등록 실패: {e}")

        st.markdown("#### ⏳ 입금 대기 중인 교재 예약 목록")
        if not waiting_book_reqs:
            st.info("현재 입금 대기 중인 교재 문자 예약이 없습니다.")
        else:
            for r_idx, req in enumerate(waiting_book_reqs):
                rid = str(req.get("id") or f"breq_{r_idx}")
                r_stu = str(req.get("studentName") or req.get("contact") or "학생 미상")
                r_amt_v = _safe_int(req.get("amount", 0))
                r_bk_t = str(req.get("matchedBookTitle") or "")
                r_bk_g = str(req.get("matchedBookGrade") or "")
                r_bk_id = _safe_int(req.get("matchedBookId", 0))
                with st.container(border=True):
                    rc1, rc2, rc3 = st.columns([4.2, 1.5, 1.0])
                    bk_badge = f"📚 `[{r_bk_g}급] {r_bk_t}`" if r_bk_t else "📚 `재고 미지정 (입금 시 선택)`"
                    rc1.markdown(
                        f"**{r_stu}** &nbsp;·&nbsp; **`₩{r_amt_v:,}`** &nbsp;·&nbsp; {bk_badge}  \n"
                        f"<small>🕒 {req.get('createdAt', '')} · {str(req.get('rawText', ''))[:80]}</small>",
                        unsafe_allow_html=True,
                    )
                    if rc2.button(
                        "✅ 즉시 시트 반영",
                        key=f"breq_done_{rid}",
                        help="현금·지역화폐 등으로 이미 수령한 경우 지금 바로 '책' 탭 매출 합산 및 재고 삭제를 실행합니다.",
                        use_container_width=True,
                    ):
                        try:
                            bk_res = sheet_api.record_book_sale(
                                sale_date=today_d.isoformat(),
                                amount=r_amt_v,
                                student=r_stu,
                                book_title=r_bk_t,
                                book_grade=r_bk_g,
                                book_id=r_bk_id,
                                remove_from_inventory=bool(r_bk_t),
                                request_id=rid,
                                note="교재 문자 예약 수동 완료",
                            )
                            _apply_local_book_sale(bk_res, rid)
                            st.toast(f"☁️ '{r_stu}' 교재 매출 ₩{r_amt_v:,} 반영 완료!")
                            st.rerun()
                        except Exception as e:
                            st.error(f"시트 반영 실패: {e}")
                    if rc3.button("🗑️ 삭제", key=f"breq_del_{rid}", use_container_width=True):
                        new_reqs = [x for x in book_requests if str(x.get("id")) != rid]
                        _save_book_requests(new_reqs, "교재 예약을 삭제했습니다.")
                        st.rerun()

    # ==========================================================================
    # TAB 3: ✅ 처리 로그 (자동 Y · 교재 매출/재고 · 시가샵 · 카드 정산 로그)
    # ==========================================================================
    elif active_dep_tab == "log":
        processed = processed_list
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
                all_cards = [x for x in processed if x.get("status") in ("card_applied", "card_extra_checked", "card_checked")]
                st.info(
                    f"💳 **이번 달({cur_ym}) 전체 카드 정산 입금:** {len(sett_this_month)}건 · `₩{sett_sum_m:,}` "
                    f"(처리 완료 누적 {len(all_cards)}건 · `₩{sum(_safe_int(x.get('amount', 0)) for x in all_cards):,}`)"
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
                if log_filter == "💳 카드 정산" and stt not in ("card_applied", "card_extra_checked", "card_checked"):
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
                    if stt in ("auto_applied", "applied_academy", "card_applied") and undo_rows and dep.get("matchedMonth"):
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
                                bk_info = dep.get("appliedBookInfo")
                                if isinstance(bk_info, dict) and _safe_int(bk_info.get("amount", 0)) > 0:
                                    sheet_api.undo_book_sale(
                                        sale_date=str(bk_info.get("saleDate") or dep.get("date") or today_d.isoformat()),
                                        amount=_safe_int(bk_info.get("amount", 0)),
                                        restore_book=bk_info.get("removedBook"),
                                        request_id=str(bk_info.get("requestId") or ""),
                                    )
                                    dep.pop("appliedBookInfo", None)
                                    st.session_state.pop("dep_books_inv", None)
                                    st.session_state.pop("dep_book_requests", None)
                                dep["status"] = "card_logged" if stt == "card_applied" else "pending"
                                dep["appliedNote"] = (
                                    "Y 취소 후 카드 정산 대기로 복구됨"
                                    if stt == "card_applied"
                                    else "Y 취소 후 확인 대기로 복구됨"
                                )
                                _apply_local_tuition_status(
                                    _safe_int(dep.get("matchedYear"), today_d.year),
                                    undo_rows,
                                    int(dep["matchedMonth"]),
                                    "",
                                )
                                _save_queue(queue, "시트 Y를 취소하고 확인 대기로 복구했습니다.")
                                st.rerun()
                            except Exception as e:
                                st.error(f"Y 취소 실패: {e}")
                    elif stt == "applied_book" and isinstance(dep.get("appliedBookInfo"), dict):
                        if lc2.button("↩️ 책매출 취소", key=f"dep_undo_bk_{did}", use_container_width=True):
                            try:
                                bk_info = dep["appliedBookInfo"]
                                sheet_api.undo_book_sale(
                                    sale_date=str(bk_info.get("saleDate") or dep.get("date") or today_d.isoformat()),
                                    amount=_safe_int(bk_info.get("amount", 0)),
                                    restore_book=bk_info.get("removedBook"),
                                    request_id=str(bk_info.get("requestId") or ""),
                                )
                                dep.pop("appliedBookInfo", None)
                                dep["status"] = "pending"
                                dep["appliedNote"] = "'책' 탭 매출·재고 취소 후 확인 대기로 복구됨"
                                _save_queue(queue, "'책' 탭 매출·재고를 원복하고 대기로 되돌렸습니다.")
                                st.session_state.pop("dep_books_inv", None)
                                st.session_state.pop("dep_book_requests", None)
                                st.rerun()
                            except Exception as e:
                                st.error(f"책매출 취소 실패: {e}")
                    elif stt in ("card_extra_checked", "card_checked"):
                        if lc2.button("↩️ 카드대기 복구", key=f"dep_reopen_c_{did}", use_container_width=True):
                            dep["status"] = "card_logged"
                            dep["appliedNote"] = "카드 정산 확인 대기로 복구됨"
                            _save_queue(queue, "카드 정산 확인 대기로 복구했습니다.")
                            st.rerun()
                    else:
                        if lc2.button("↩️ 대기로 복구", key=f"dep_reopen_{did}", use_container_width=True):
                            dep["status"] = "pending"
                            dep["appliedNote"] = "확인 대기로 복구됨"
                            _save_queue(queue, "확인 대기로 복구했습니다.")
                            st.rerun()

    # ==========================================================================
    # TAB 4: ⚙️ 계좌 · 입금자 매핑 · 규칙
    # ==========================================================================
    elif active_dep_tab == "cfg":
        # 0) 설정 JSON 원클릭 가져오기 / 내보내기 (비공개 시트에 즉시 반영)
        with st.expander("📤 설정 JSON 원클릭 불러오기 · 📥 백업 (계좌 · 학부모 매핑 · 합산예외 · 단골 · 무시 목록 일괄 적용)", expanded=False):
            st.caption("내 PC의 `deposit_config_seed.json`을 업로드하면 모든 규칙이 비공개 구글 시트(`통합_DB`)에 한 번에 적용됩니다.")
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
            st.markdown("#### 🤖 학원비 자동 `Y` · 교재비 자동 반영 기준 설정")
            auto_on = st.toggle(
                "확실한 학원비 입금은 확인 대기 없이 즉시 `납부내역` 시트에 `Y` 자동 입력 (수학+과학 · 합산 예외 포함)",
                value=bool(cfg.get("autoApplyTuition", True)),
                key=f"dep_auto_y_{wver}",
                help="입금자명이 학생 1명과 일치하고 원비(또는 복수 과목 합계·합산 예외 금액)가 정확히 맞을 때 자동 반영합니다.",
            )
            combo_on = st.toggle(
                "원비 + 교재비 합산 입금(차액이 교재비 기준 이내)도 원비 `Y` 자동 입력",
                value=bool(cfg.get("allowComboAutoY", False)),
                key=f"dep_combo_y_{wver}",
                help="OFF 권장: 원비+교재비 합산 입금을 대기함에 띄워 차액과 차감할 교재를 확인한 뒤 1클릭으로 동시 반영합니다.",
            )
            auto_bk_on = st.toggle(
                "📚 교재 문자 예약과 학생·금액이 정확히 일치하는 교재비 입금은 `책` 탭 매출·재고까지 즉시 자동 반영",
                value=bool(cfg.get("autoApplyBookSale", False)),
                key=f"dep_auto_bk_{wver}",
                help="처음 며칠은 OFF로 두고 대기함에서 1클릭으로 확인해 보신 뒤, 정확도가 확인되면 ON으로 켜시는 것을 추천합니다.",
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
                    cfg["autoApplyBookSale"] = auto_bk_on
                    cfg["bookMaxAmount"] = int(book_max_in)
                    _save_config(cfg, "자동 반영 및 교재비 판정 기준을 저장했습니다.")
                    st.rerun()

        # 2) 계좌별 역할 설정
        with st.container(border=True):
            st.markdown("#### 🏦 은행 · 계좌별 분류 규칙 (우리은행 다계좌 · 신한은행)")
            st.caption(
                "• **카드 정산 코드(`KB`, `BC`, `현대`, `신한`, `롯데`, `NH`, `하나`, `삼성`)**는 계좌 역할과 무관하게 자동으로 카드 정산 로그로 분리됩니다."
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

        # 3-2) 학생별 합산 입금 예외 금액 (형제·자매 타학원 합산 등)
        with st.container(border=True):
            st.markdown("#### 👨‍👩‍👧 학생별 실입금액 예외 설정 (형제·자매 합산 입금 등)")
            st.caption(
                "`납부내역` 시트 원비는 그대로 유지하면서, 실제 입금되는 합산 금액(예: 동생 원비 포함)을 등록하면 "
                "해당 금액 입금 시 자동 `Y` 반영 및 정산 메모가 함께 기록됩니다."
            )
            ov_map = cfg.get("tuitionOverrides", {})
            ov_rows = [
                {"학생명": k, "실입금액": _safe_int(v.get("actualAmount", 0)), "정산메모": v.get("memo", "")}
                for k, v in sorted(ov_map.items())
            ]
            ov_df = pd.DataFrame(ov_rows if ov_rows else [{"학생명": "", "실입금액": 0, "정산메모": ""}])
            ed_ov = st.data_editor(
                ov_df,
                num_rows="dynamic",
                use_container_width=True,
                hide_index=True,
                column_config={
                    "학생명": st.column_config.TextColumn("학생명 (시트 등록 이름)"),
                    "실입금액": st.column_config.NumberColumn("실입금액 (원)", min_value=0, step=10000),
                    "정산메모": st.column_config.TextColumn("정산 메모 (로그 표시용)"),
                },
                key=f"dep_ed_ov_{wver}",
            )
            if st.button("💾 합산 예외 저장", key="dep_save_ov"):
                new_ov = {}
                for _, r in ed_ov.iterrows():
                    sn = "" if pd.isna(r.get("학생명")) else str(r.get("학생명", "")).strip()
                    amt = _safe_int(r.get("실입금액", 0))
                    mm = "" if pd.isna(r.get("정산메모")) else str(r.get("정산메모", "")).strip()
                    if sn and amt > 0:
                        new_ov[sn] = {"actualAmount": amt, "memo": mm}
                cfg["tuitionOverrides"] = new_ov
                _save_config(cfg, f"학생별 실입금액 예외 ({len(new_ov)}건)를 저장했습니다.")
                st.rerun()

        # 3-2b) 카드 결제 학생 · 주력 카드사 & 외부(엄마 학생) 카드 규칙 관리
        with st.container(border=True):
            st.markdown("#### 💳 카드 결제 학생 · 주력 카드사 & 외부(엄마 학생) 카드 정산 규칙")
            st.caption(
                "학생별 주력 카드사(`국민 · 신한 · 현대 · 하나 · 롯데 · BC · 농협 · 삼성`)를 지정해 두면, "
                "같은 원비 학생이 여러 명이어도 **`카드사 + 원금` 일치 학생을 1순위로 자동 선택**합니다. "
                "(복수 카드를 쓰면 쉼표로 구분 · 과목별 카드가 다르면 `이름 (과학)`처럼 별도 행 등록 가능)"
            )
            iss_map_cfg = cfg.get("cardStudentIssuers") or {}
            cs_rows = []
            seen_cs = set()
            for k_cs, v_iss in iss_map_cfg.items():
                cs_rows.append({"학생명": k_cs, "주력카드사": ", ".join(v_iss or [])})
                seen_cs.add(_norm_str(re.sub(r"\([^)]*\)", "", str(k_cs))))
            for nm_cs in cfg.get("cardStudents", []):
                if _norm_str(nm_cs) not in seen_cs:
                    cs_rows.append({"학생명": nm_cs, "주력카드사": ""})
            cs_df = pd.DataFrame(cs_rows if cs_rows else [{"학생명": "", "주력카드사": ""}])
            ed_cs = st.data_editor(
                cs_df,
                num_rows="dynamic",
                use_container_width=True,
                hide_index=True,
                column_config={
                    "학생명": st.column_config.TextColumn("학생명 (예: 홍길동 또는 홍길동 (과학))"),
                    "주력카드사": st.column_config.TextColumn("주력 카드사 (쉼표 구분: 국민, 신한, 현대, 하나, 롯데, BC, 농협)"),
                },
                key=f"dep_ed_card_stus_{wver}",
            )

            st.caption("👩 **외부 / 엄마 학생 고정 카드 결제 (내 학원 원비 Y 제외)**")
            ex_list = cfg.get("cardExtras", [])
            ex_rows = [
                {"이름": x.get("name", ""), "결제원금": _safe_int(x.get("amount", 0)), "메모": x.get("note", "")}
                for x in ex_list
            ]
            ex_df = pd.DataFrame(ex_rows if ex_rows else [{"이름": "", "결제원금": 0, "메모": ""}])
            ed_ex = st.data_editor(
                ex_df,
                num_rows="dynamic",
                use_container_width=True,
                hide_index=True,
                column_config={
                    "이름": st.column_config.TextColumn("외부/엄마 학생 이름"),
                    "결제원금": st.column_config.NumberColumn("카드 결제 원금 (원)", min_value=0, step=10000),
                    "메모": st.column_config.TextColumn("메모"),
                },
                key=f"dep_ed_card_ex_{wver}",
            )
            if st.button("💾 카드 학생·카드사·외부 규칙 저장", key="dep_save_card_rules"):
                new_cs_list = []
                new_iss_map = {}
                for _, r in ed_cs.iterrows():
                    sn = "" if pd.isna(r.get("학생명")) else str(r.get("학생명", "")).strip()
                    if not sn:
                        continue
                    raw_i = "" if pd.isna(r.get("주력카드사")) else str(r.get("주력카드사", "")).strip()
                    iss_list = list(dict.fromkeys(
                        _normalize_card_issuer(x) for x in raw_i.split(",") if _normalize_card_issuer(x)
                    ))
                    new_iss_map[sn] = iss_list
                    b_sn = re.sub(r"\([^)]*\)", "", sn).strip()
                    if b_sn and b_sn not in new_cs_list:
                        new_cs_list.append(b_sn)
                new_ex = []
                for _, r in ed_ex.iterrows():
                    en = "" if pd.isna(r.get("이름")) else str(r.get("이름", "")).strip()
                    ea = _safe_int(r.get("결제원금", 0))
                    em = "" if pd.isna(r.get("메모")) else str(r.get("메모", "")).strip()
                    if en and ea > 0:
                        new_ex.append({"name": en, "amount": ea, "note": em})
                cfg["cardStudents"] = new_cs_list
                cfg["cardStudentIssuers"] = new_iss_map
                cfg["cardExtras"] = new_ex
                _save_config(cfg, f"카드 학생 {len(new_cs_list)}명(카드사 {len(new_iss_map)}건) · 외부 카드 {len(new_ex)}건 저장 완료!")
                st.rerun()

        # 3-3) 시가샵 미등록 단골 목록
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
    # TAB 5: 🧪 테스트 시뮬레이터 & 📱 MacroDroid 설정 가이드
    # ==========================================================================
    elif active_dep_tab == "guide":
        with st.container(border=True):
            st.markdown("#### 🧪 1) 은행 입금 알림 테스트 시뮬레이터")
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
                args=("신한은행", "16,575원 길동 입출금(0000) 12.16 14:20 잔액 243,170원"),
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

            sim_bank = st.selectbox("은행 선택", ["신한은행", "우리은행", "기타"], key="dep_sim_bank_sel")
            sim_text = st.text_area("알림 본문", height=80, key="dep_sim_text_in")
            sb1, sb2 = st.columns(2)
            if sb1.button("🔍 입금 파싱 미리보기", key="dep_sim_dry", use_container_width=True):
                try:
                    res = sheet_api.ingest_deposit(sim_bank, sim_bank, sim_text, dry_run=True)
                    st.json(res)
                except Exception as e:
                    st.error(f"테스트 실패: {e}")
            if sb2.button("🚀 실제 대기함에 테스트 전송", type="primary", key="dep_sim_live", use_container_width=True):
                try:
                    res = sheet_api.ingest_deposit(sim_bank, sim_bank, sim_text, dry_run=False)
                    if res.get("ignored"):
                        st.info(f"자동 무시됨: `{res.get('reason')}`")
                    else:
                        st.success(f"✅ 처리 완료! 상태: `{res.get('status')}` · 분류: `{res.get('category')}`")
                        if isinstance(res.get("item"), dict):
                            st.session_state.setdefault("deposit_queue", []).insert(0, res["item"])
                    st.json(res)
                except Exception as e:
                    st.error(f"전송 실패: {e}")

        with st.container(border=True):
            st.markdown("#### 🧪 2) 교재 발신 문자 파싱 테스트 시뮬레이터")
            if "dep_sms_sim_contact" not in st.session_state:
                st.session_state["dep_sms_sim_contact"] = "홍길동 모"
            if "dep_sms_sim_text" not in st.session_state:
                st.session_state["dep_sms_sim_text"] = "어머니 길동이 오늘부터 오투 1-1 시작합니다. 책 16575원 이체 부탁드리겠습니다"

            sp1, sp2, sp3 = st.columns(3)
            sp1.button(
                "📗 '책' 없음 + 절사 샘플",
                key="sms_sim_p1",
                on_click=_cb_apply_sms_preset,
                args=("홍길동 모", "어머니 길동이 개념+해결의법칙 3-1 시작하려 합니다. 12000원만 이체 주시면 감사드리겠습니다"),
                use_container_width=True,
            )
            sp2.button(
                "📙 오투 1-1 절사 샘플",
                key="sms_sim_p2",
                on_click=_cb_apply_sms_preset,
                args=("홍길동 모", "어머니 길동이 오늘부터 오투 1-1 시작합니다. 16500원 이체 부탁드리겠습니다"),
                use_container_width=True,
            )
            sp3.button(
                "📘 개념원리 샘플",
                key="sms_sim_p3",
                on_click=_cb_apply_sms_preset,
                args=("홍길동 모", "어머니 개념원리 공통수학1 시작하려 합니다. 16000원 이체 부탁드립니다"),
                use_container_width=True,
            )
            sms_c = st.text_input("수신 연락처 이름", key="dep_sms_sim_contact")
            sms_t = st.text_area("발신 문자 내용", height=80, key="dep_sms_sim_text")
            if st.button("🔍 문자 파싱 미리보기 (미저장)", key="dep_sms_sim_dry", use_container_width=True):
                try:
                    res = sheet_api.ingest_book_sms(sms_c, sms_t, dry_run=True)
                    st.json(res)
                except Exception as e:
                    st.error(f"테스트 실패 (Apps Script 최신 배포 여부를 확인하세요): {e}")

        with st.container(border=True):
            st.markdown("#### 🧪 3) 만능 클립보드 퀵타일 · 시가 품목 예약 시뮬레이터")
            if "dep_clip_sim_text" not in st.session_state:
                st.session_state["dep_clip_sim_text"] = "홍길동\n쿠사노 M1, P1 2개씩\n푸엔테 쿠바니토스 내츄럴 1틴\n총 85,000원"

            cp1, cp2 = st.columns(2)
            cp1.button(
                "🚬 시가 품목 예약 샘플",
                key="clip_sim_p1",
                on_click=_cb_apply_clip_preset,
                args=("홍길동\n쿠사노 M1, P1 2개씩\n푸엔테 쿠바니토스 내츄럴 1틴\n총 85,000원",),
                use_container_width=True,
            )
            cp2.button(
                "📚 교재비(채팅+) 샘플",
                key="clip_sim_p2",
                on_click=_cb_apply_clip_preset,
                args=("어머니 길동이 개념 유형 2-1 14250원 이체 주시면 감사드리겠습니다",),
                use_container_width=True,
            )
            clip_txt = st.text_area("클립보드 복사 텍스트", height=85, key="dep_clip_sim_text")
            cb1, cb2 = st.columns(2)
            if cb1.button("🔍 자동 라우팅 미리보기 (미저장)", key="dep_clip_sim_dry", use_container_width=True):
                try:
                    res = sheet_api.ingest_clipboard(clip_txt, dry_run=True)
                    st.json(res)
                except Exception as e:
                    st.error(f"테스트 실패 (Apps Script 최신 배포 여부를 확인하세요): {e}")
            if cb2.button("🚀 실제 예약함으로 테스트 전송", type="primary", key="dep_clip_sim_live", use_container_width=True):
                try:
                    res = sheet_api.ingest_clipboard(clip_txt, dry_run=False)
                    if res.get("ignored"):
                        st.info(f"자동 무시됨: `{res.get('reason')}`")
                    else:
                        st.success(f"{res.get('notifyTitle', '✅ 등록 완료')} — {res.get('notifyBody', '')}")
                        for k_c in ("dep_book_requests", "cigar_orders"):
                            st.session_state.pop(k_c, None)
                    st.json(res)
                except Exception as e:
                    st.error(f"전송 실패: {e}")

        with st.container(border=True):
            st.markdown("#### 📱 갤럭시 MacroDroid 매크로 설정 가이드 (인식 → 내 시스템 반영 전용 3개)")
            st.markdown(
                """
> 외부로 문자를 자동 발송하지 않고, **내 폰의 알림·복사 텍스트를 인식해 구글 시트·대시보드에만 반영**하는 3개 매크로 구성입니다.

**매크로 1 (`Tuition Macro` 업그레이드) — 은행 입금 알림 자동 수신 + 실패 재시도 + 결과 알림**
1. **발동 (Triggers):** `Device Events` → `Notification` → `Notification Received`
   * **앱 선택:** `신한 슈퍼SOL`, `우리WON뱅킹`
   * **텍스트 내용:** `Contains` → `입금`
2. **동작 (Actions):**
   1. `Web Interactions` → **`HTTP Request`** (`GET`)
      * **URL:** Apps Script 배포 주소(`/exec`)
      * **쿼리 매개변수 5개:** `action`=`ingest_deposit`, `token`=`API_TOKEN`, `bank`=`{not_app_name}`, `title`=`{not_title}`, `text`=`{not_text}`
      * **`Save HTTP response in string variable`:** 체크 → 지역 변수 `resp` 생성
   2. **`If clause`**: `resp`가 `"ok":true`를 **`Excludes`** (네트워크 일시 오류 시)
      * `Wait Before Next Action` (`10 seconds`) → 위 `HTTP Request (GET)` 1회 재실행 (결과 `resp`에 저장)
   3. **`If clause`** 분기 (내 폰 전용 결과 알림):
      * `resp`가 `"status":"auto_applied"` 또는 `"status":"applied_book"` 포함 → `Display Notification`: `✅ 입금 자동 반영 완료`
      * `Else If` `resp`가 `"status":"pending"` 포함 → `Display Notification`: `🔔 확인 대기 입금 도착 (탭하여 대시보드 열기)`
      * `Else If` `resp`가 `"ok":true` 미포함 → `Display Notification`: `⚠️ 입금 전송 실패 — 대시보드에서 확인 필요`

---

**매크로 2 (`Book Macro` 유지 · 정규식 확인) — 학부모 교재비 발신 문자 자동 예약**
1. **발동 (Triggers):** `Call/SMS` → **`SMS Sent`** (`Any Number`)
   * **텍스트 내용:** `Matches` + **Enable regular expression matching** 체크 → 아래 1줄 입력 (`(?=` 확인, 느낌표 없음):
     `(?s)(?=.*(?<![\d,])(?:[1-5]\d|[1-9]),?\d{3}\s*원)(?=.*(이체|입금|송금)).*`
2. **동작 (Actions):** `HTTP Request` (`GET`)
   * **쿼리 매개변수:** `action`=`ingest_book_sms`, `token`=`API_TOKEN`, `contact`=`{sms_name}`, `phone`=`{sms_number}`, `text`=`{sms_message}`

---

**매크로 3 (신규 `만능 예약 퀵타일`) — 채팅+ 교재 · 카톡 시가 품목 원클릭 예약**
* 파란 말풍선(채팅+)·PC 발신·카톡으로 보낸 **교재비 안내**나 **시가 판매 품목**을 복사한 뒤, 갤럭시 상단바 버튼 1번만 누르면 서버가 자동 판별해 등록합니다.
1. **발동 (Triggers):** `MacroDroid Specific` → **`Quick Setting Tile`** (`Tile 1` 클릭)
2. **동작 (Actions):**
   1. `Web Interactions` → **`HTTP Request`** (`GET`)
      * **URL:** 동일한 Apps Script 배포 주소(`/exec`)
      * **쿼리 매개변수 3개:** `action`=`ingest_clipboard`, `token`=`API_TOKEN`, `text`=`{clipboard}`
      * **`Save HTTP response in string variable`:** `resp`
   2. **`If clause`**:
      * `resp`가 `"ignored":false` 포함 → `Popup Message`: `✅ 예약 등록 완료!`
      * `Else` → `Popup Message`: `⚠️ 인식 실패 (교재비·시가 품목 형식 확인)`
                """
            )
