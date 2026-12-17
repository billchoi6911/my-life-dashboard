import json
import time
from datetime import datetime, timedelta, timezone
import pandas as pd
import streamlit as st
import sheet_api

KST = timezone(timedelta(hours=9))
GRADE_RATES = {"A": 0.85, "B": 0.75, "C": 0.65}

TOP_ACCT_LABELS = {
    "samsung_overseas_ria": "삼성 종합해외 + RIA",
    "isa": "중개형 ISA",
    "samsung_domestic": "삼성 종합국내",
    "kiwoom_overseas": "키움 해외 (직투)",
}


def _today_str() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


def _safe_int(val, default: int = 0) -> int:
    """data_editor의 NaN·빈칸·콤마 문자열을 안전하게 정수로 변환"""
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


def _safe_str(val, default: str = "") -> str:
    try:
        if val is None or pd.isna(val):
            return default
        return str(val).strip()
    except Exception:
        return default


def _fmt_krw(val: float | int) -> str:
    n = _safe_int(val, 0)
    return f"-₩{abs(n):,}" if n < 0 else f"₩{n:,}"


def _fmt_sign_krw(val: float | int) -> str:
    n = _safe_int(val, 0)
    if n > 0:
        return f"+₩{n:,}"
    if n < 0:
        return f"-₩{abs(n):,}"
    return "₩0"


def _calc_assessed(list_price: int, grade: str) -> int:
    rate = GRADE_RATES.get(str(grade).upper(), 0.75)
    return int(round(_safe_int(list_price, 0) * rate))


def _default_asset_full() -> dict:
    return {
        "version": 2,
        "academy": {
            "yearly": [],
            "monthly2026": [],
            "utilities": [],
        },
        "cigar": {
            "totalRev": 0,
            "ytdRev": 0,
            "totalPur": 0,
            "ytdPur": 0,
            "invTotalVal": 0,
            "invKinds": 0,
            "invUnits": 0,
            "months": [],
            "revSeries": [],
            "purSeries": [],
            "cumSeries": [],
            "monthly2026": [],
            "brands": [],
            "topInv": [],
        },
        "invest": {
            "accounts": [],
            "annual": [],
            "monthly2026": [],
            "topStocks": {},
            "cfdMonthlyUsd": [],
            "cfdSymbols": [],
            "holdings": [],
            "transfers": [],
            "kiwoomCf": [],
            "strategyNote": "",
        },
        "updatedAt": 0,
    }


def _default_cards() -> list[dict]:
    return [
        {"id": "wowri", "name": "우리 WOWRI", "goal": 600000, "noMin": False, "amount": 0, "cur": 0, "est": 0, "full": 600000, "route": "통신·건보·연금·가스"},
        {"id": "seosan", "name": "우체국 서산사랑 체크", "goal": 300000, "noMin": False, "amount": 0, "cur": 0, "est": 0, "full": 300000, "route": "서산 지역 실사용"},
        {"id": "mrlife", "name": "신한 Mr.Life (사업자)", "goal": 500000, "noMin": False, "amount": 0, "cur": 0, "est": 0, "full": 500000, "route": "학원 전기료·공과금"},
        {"id": "onoff", "name": "BC 바로 On&Off", "goal": 600000, "noMin": False, "amount": 0, "cur": 0, "est": 0, "full": 600000, "route": "외식·국세"},
        {"id": "mgs", "name": "하나 MG+S", "goal": 1000000, "noMin": False, "amount": 0, "cur": 0, "est": 0, "full": 1000000, "route": "매쓰플랫·기타"},
        {"id": "rpm", "name": "신한 RPM+ Platinum#", "goal": 1000000, "noMin": False, "amount": 0, "cur": 0, "est": 0, "full": 1000000, "route": "주유·상품권"},
        {"id": "hipoint", "name": "신한 Hi-Point (개인)", "goal": 1500000, "noMin": False, "amount": 0, "cur": 0, "est": 0, "full": 1500000, "route": "아파트 관리비·개인생활비"},
        {"id": "lotte", "name": "롯데 LG헬로비전", "goal": 1000000, "noMin": False, "amount": 0, "cur": 0, "est": 0, "full": 1000000, "route": "생활 결제"},
        {"id": "goat", "name": "BC 바로 GOAT", "goal": 1000000, "noMin": True, "amount": 0, "cur": 0, "est": 0, "full": 1000000, "route": "무실적 · 100만원 한도 적립"},
    ]


def _bump_spend_ver():
    st.session_state["asset_spend_ver"] = int(st.session_state.get("asset_spend_ver", 0)) + 1


def _bump_reload_ver():
    st.session_state["asset_reload_ver"] = int(st.session_state.get("asset_reload_ver", 0)) + 1


def _recalc_annual_cumulatives(annual: list[dict]) -> list[dict]:
    c_spot = 0
    c_all = 0
    out = []
    for row in annual:
        r = dict(row)
        kw = _safe_int(r.get("kw", 0))
        so = _safe_int(r.get("so", 0))
        sd = _safe_int(r.get("sd", 0))
        isa_v = _safe_int(r.get("isa", 0))
        gold = _safe_int(r.get("gold", 0))
        pen = _safe_int(r.get("pen", 0))
        irp = _safe_int(r.get("irp", 0))
        cfd = _safe_int(r.get("cfd", 0))
        spot = kw + so + sd + isa_v + gold + pen + irp
        all_v = spot + cfd
        c_spot += spot
        c_all += all_v
        r.update({
            "kw": kw, "so": so, "sd": sd, "isa": isa_v,
            "gold": gold, "pen": pen, "irp": irp, "cfd": cfd,
            "spot": spot, "all": all_v, "cSpot": c_spot, "cAll": c_all,
        })
        out.append(r)
    return out


def _sync_annual_2026_from_monthly(inv: dict):
    """2026 월별 손익 수정 시 연도별 표의 '2026' 행과 누적 합계를 자동 동기화"""
    m26 = inv.get("monthly2026") or []
    if not m26:
        return
    sum_kw = sum(_safe_int(m.get("kw", 0)) for m in m26)
    sum_so = sum(_safe_int(m.get("so", 0)) for m in m26)
    sum_sd = sum(_safe_int(m.get("sd", 0)) for m in m26)
    sum_isa = sum(_safe_int(m.get("isa", 0)) for m in m26)
    sum_etc = sum(_safe_int(m.get("etc", 0)) for m in m26)
    sum_cfd = sum(_safe_int(m.get("cfd", 0)) for m in m26)

    annual = list(inv.get("annual") or [])
    row_2026 = next((r for r in annual if str(r.get("y", "")).strip() == "2026"), None)
    if row_2026 is None:
        row_2026 = {"y": "2026", "gold": 0, "pen": 0, "irp": sum_etc}
        annual.append(row_2026)
    else:
        cur_gold = _safe_int(row_2026.get("gold", 0))
        cur_pen = _safe_int(row_2026.get("pen", 0))
        cur_irp = _safe_int(row_2026.get("irp", 0))
        if (cur_gold + cur_pen + cur_irp) != sum_etc:
            row_2026["irp"] = sum_etc - cur_gold - cur_pen

    row_2026["kw"] = sum_kw
    row_2026["so"] = sum_so
    row_2026["sd"] = sum_sd
    row_2026["isa"] = sum_isa
    row_2026["cfd"] = sum_cfd
    inv["annual"] = _recalc_annual_cumulatives(annual)


def _sync_cigar_monthly2026_from_series(cg: dict):
    """시가샵 월별 현금흐름(months/revSeries)에서 26-01~26-12 매출을 총괄 비교용 monthly2026에 반영"""
    months = cg.get("months") or []
    revs = cg.get("revSeries") or []
    m26 = list(cg.get("monthly2026") or [])
    if len(m26) < 12:
        m26.extend([0] * (12 - len(m26)))
    for i, m_lbl in enumerate(months):
        s = str(m_lbl).strip()
        if s.startswith("26-") and len(s) == 5 and s[3:].isdigit():
            m_num = int(s[3:])
            if 1 <= m_num <= 12 and i < len(revs):
                m26[m_num - 1] = _safe_int(revs[i], 0)
    cg["monthly2026"] = m26


def _load_asset_full(force: bool = False) -> dict:
    if "asset_full" in st.session_state and not force:
        return st.session_state["asset_full"]

    data = _default_asset_full()
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("asset_full", force=force)
            if isinstance(remote, dict):
                for section in ("academy", "cigar", "invest"):
                    if isinstance(remote.get(section), dict):
                        data[section].update(remote[section])
                if remote.get("updatedAt"):
                    data["updatedAt"] = remote["updatedAt"]
        except Exception as e:
            st.warning(f"구글 시트에서 자산 기록을 불러오지 못했습니다: {e}")

    st.session_state["asset_full"] = data
    if force:
        _bump_reload_ver()
    return data


def _save_asset_full(data: dict, msg: str = "자산 기록이 구글 시트에 저장되었습니다."):
    data["updatedAt"] = int(time.time() * 1000)
    st.session_state["asset_full"] = data
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("asset_full", data)
            st.toast(f"☁️ {msg}")
        except Exception as e:
            st.error(f"시트 저장 실패: {e}")
    else:
        st.toast("로컬 세션에 저장되었습니다.")


def _load_books(force: bool = False) -> dict:
    if "asset_books_data" in st.session_state and not force:
        return st.session_state["asset_books_data"]

    data = {"books": [], "monthlyFlow": [], "sales": []}
    if sheet_api.is_configured():
        try:
            res = sheet_api.get_books(force=force)
            data["books"] = res.get("books", [])
            data["monthlyFlow"] = res.get("monthlyFlow", [])
            data["sales"] = res.get("sales", [])
        except Exception as e:
            st.warning(f"학원 '책' 탭 불러오기 실패: {e}")

    st.session_state["asset_books_data"] = data
    return data


def _save_books(data: dict, msg: str = "학원 '책' 탭에 양방향 저장되었습니다."):
    st.session_state["asset_books_data"] = data
    if sheet_api.is_configured():
        try:
            sheet_api.sync_books(data.get("books", []), data.get("sales", []))
            st.toast(f"☁️ {msg}")
        except Exception as e:
            st.error(f"학원 '책' 탭 저장 실패: {e}")
    else:
        st.toast("로컬 세션에 저장되었습니다.")


def _load_spend(force: bool = False) -> list[dict]:
    if "asset_spend_cards" in st.session_state and not force:
        return st.session_state["asset_spend_cards"]

    cards = _default_cards()
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("spending", force=force)
            if isinstance(remote, list) and len(remote) > 0:
                cards = remote
            elif isinstance(remote, dict):
                for c in cards:
                    if c["id"] in remote:
                        c["amount"] = _safe_int(remote[c["id"]], 0)
        except Exception as e:
            st.warning(f"카드 실적 불러오기 실패: {e}")

    st.session_state["asset_spend_cards"] = cards
    if force:
        _bump_spend_ver()
    return cards


def _save_spend(cards: list[dict], msg: str = "카드 실적이 구글 시트에 저장되었습니다.", bump_inputs: bool = False):
    st.session_state["asset_spend_cards"] = cards
    if bump_inputs:
        _bump_spend_ver()
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("spending", cards)
            st.toast(f"☁️ {msg}")
        except Exception as e:
            st.error(f"카드 실적 저장 실패: {e}")
    else:
        st.toast("로컬 세션에 저장되었습니다.")


def _load_cigar_cashflow(force: bool = False) -> dict:
    """'시가샵' 구글 시트(매출·매입 탭)에서 실시간 현금흐름 데이터를 조회"""
    if "asset_cigar_cf" in st.session_state and not force:
        return st.session_state["asset_cigar_cf"]

    res_obj = {
        "live": False,
        "needsUpdate": False,
        "needsSheetId": False,
        "error": "",
    }
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_cigar_cashflow(force=force)
            if isinstance(remote, dict):
                if remote.get("configured") is False:
                    res_obj["needsSheetId"] = True
                    res_obj["error"] = str(remote.get("error", ""))
                else:
                    res_obj.update(remote)
                    res_obj["live"] = True
        except Exception as e:
            err_s = str(e)
            res_obj["error"] = err_s
            if "Unknown action" in err_s:
                res_obj["needsUpdate"] = True

    st.session_state["asset_cigar_cf"] = res_obj
    return res_obj


def _load_cigar_live_inv(force: bool = False) -> dict | None:
    """'전체재고' 시트에서 실시간 실물 재고 가치·종수·수량·브랜드별 합계를 자동 조회"""
    if not force and st.session_state.get("cigar_items"):
        raw_items = st.session_state["cigar_items"]
        phys = [x for x in raw_items if not x.get("isIncoming") and _safe_int(x.get("qty", 0)) > 0]
        b_map = {}
        for x in phys:
            br = _safe_str(x.get("brand")) or "기타"
            b_map[br] = b_map.get(br, 0) + _safe_int(x.get("qty", 0)) * _safe_int(x.get("price", 0))
        top_b = [{"브랜드": k, "금액": v} for k, v in sorted(b_map.items(), key=lambda kv: -kv[1])[:10]]
        return {
            "invTotalVal": sum(_safe_int(x.get("qty", 0)) * _safe_int(x.get("price", 0)) for x in phys),
            "invKinds": len(phys),
            "invUnits": sum(_safe_int(x.get("qty", 0)) for x in phys),
            "brands": top_b,
        }

    if "asset_cigar_live_inv" in st.session_state and not force:
        return st.session_state["asset_cigar_live_inv"]

    inv_summary = None
    if sheet_api.is_configured():
        try:
            raw_c = sheet_api.get_cigar_inv(force=force)
            phys = [r for r in raw_c if not r.get("isIncoming") and _safe_int(r.get("stock", 0)) > 0]
            b_map = {}
            for r in phys:
                br = _safe_str(r.get("brand")) or "기타"
                b_map[br] = b_map.get(br, 0) + _safe_int(r.get("stock", 0)) * _safe_int(r.get("price", 0))
            top_b = [{"브랜드": k, "금액": v} for k, v in sorted(b_map.items(), key=lambda kv: -kv[1])[:10]]
            inv_summary = {
                "invTotalVal": sum(_safe_int(r.get("stock", 0)) * _safe_int(r.get("price", 0)) for r in phys),
                "invKinds": len(phys),
                "invUnits": sum(_safe_int(r.get("stock", 0)) for r in phys),
                "brands": top_b,
            }
        except Exception:
            inv_summary = None

    st.session_state["asset_cigar_live_inv"] = inv_summary
    return inv_summary


def _resolve_cigar_view_data(saved_cg: dict, live_cf: dict, live_inv: dict | None) -> dict:
    """실시간 시트 데이터가 있으면 우선 적용하고, 없으면 저장된 기준값으로 폴백"""
    is_live_cf = bool(live_cf and live_cf.get("live"))
    src = live_cf if is_live_cf else (saved_cg or {})

    if live_inv is not None:
        inv_val = _safe_int(live_inv.get("invTotalVal", 0))
        inv_kinds = _safe_int(live_inv.get("invKinds", 0))
        inv_units = _safe_int(live_inv.get("invUnits", 0))
        inv_src = "실시간 시트 연동"
        brands = live_inv.get("brands") or (saved_cg.get("brands") or [])
    else:
        inv_val = _safe_int((saved_cg or {}).get("invTotalVal", 0))
        inv_kinds = _safe_int((saved_cg or {}).get("invKinds", 0))
        inv_units = _safe_int((saved_cg or {}).get("invUnits", 0))
        inv_src = "저장된 기준값"
        brands = (saved_cg or {}).get("brands") or []

    return {
        "isLiveCf": is_live_cf,
        "isLiveInv": live_inv is not None,
        "syncedAt": str(live_cf.get("syncedAt", "")) if is_live_cf else "",
        "currentYear": _safe_int(src.get("currentYear", datetime.now(KST).year), datetime.now(KST).year),
        "totalRev": _safe_int(src.get("totalRev", 0)),
        "ytdRev": _safe_int(src.get("ytdRev", 0)),
        "totalPur": _safe_int(src.get("totalPur", 0)),
        "ytdPur": _safe_int(src.get("ytdPur", 0)),
        "months": list(src.get("months") or []),
        "revSeries": list(src.get("revSeries") or []),
        "purSeries": list(src.get("purSeries") or []),
        "cumSeries": list(src.get("cumSeries") or []),
        "monthly2026": list(src.get("monthly2026") or []),
        "yearlySummary": list(src.get("yearlySummary") or []),
        "recentSales": list(src.get("recentSales") or []),
        "recentPurchases": list(src.get("recentPurchases") or []),
        "invTotalVal": inv_val,
        "invKinds": inv_kinds,
        "invUnits": inv_units,
        "invSrc": inv_src,
        "brands": brands,
    }


def _has_history(data: dict) -> bool:
    return bool(
        data["academy"].get("yearly")
        or data["cigar"].get("totalRev")
        or data["invest"].get("annual")
    )


def _ensure_asset_loaded(force: bool = False):
    """자산 대시보드 5종 데이터를 병렬 1회 왕복으로 동시 로드."""
    need_inv = force or (not st.session_state.get("cigar_items") and "asset_cigar_live_inv" not in st.session_state)
    need = {
        "full": force or ("asset_full" not in st.session_state),
        "books": force or ("asset_books_data" not in st.session_state),
        "spend": force or ("asset_spend_cards" not in st.session_state),
        "cf": force or ("asset_cigar_cf" not in st.session_state),
        "inv": need_inv,
    }
    if not any(need.values()) or not sheet_api.is_configured():
        return

    specs = {}
    if need["full"]:
        specs["full"] = ("kv", "asset_full")
    if need["books"]:
        specs["books"] = ("books", None)
    if need["spend"]:
        specs["spend"] = ("kv", "spending")
    if need["cf"]:
        specs["cf"] = ("cigar_cashflow", None)
    if need["inv"]:
        specs["inv"] = ("cigar_inv_bundle", None)

    res_map = sheet_api.fetch_parallel(specs, force=force)

    if need["full"]:
        data = _default_asset_full()
        r = res_map.get("full") or {}
        if r.get("ok") and isinstance(r.get("data"), dict):
            remote = r["data"]
            for section in ("academy", "cigar", "invest"):
                if isinstance(remote.get(section), dict):
                    data[section].update(remote[section])
            if remote.get("updatedAt"):
                data["updatedAt"] = remote["updatedAt"]
        elif not r.get("ok"):
            st.warning(f"구글 시트에서 자산 기록을 불러오지 못했습니다: {r.get('error', '')}")
        st.session_state["asset_full"] = data
        if force:
            _bump_reload_ver()

    if need["books"]:
        b_data = {"books": [], "monthlyFlow": [], "sales": []}
        r = res_map.get("books") or {}
        if r.get("ok") and isinstance(r.get("data"), dict):
            b_data["books"] = r["data"].get("books", [])
            b_data["monthlyFlow"] = r["data"].get("monthlyFlow", [])
            b_data["sales"] = r["data"].get("sales", [])
        elif not r.get("ok"):
            st.warning(f"학원 '책' 탭 불러오기 실패: {r.get('error', '')}")
        st.session_state["asset_books_data"] = b_data

    if need["spend"]:
        cards = _default_cards()
        r = res_map.get("spend") or {}
        if r.get("ok"):
            remote = r.get("data")
            if isinstance(remote, list) and len(remote) > 0:
                cards = remote
            elif isinstance(remote, dict):
                for c in cards:
                    if c["id"] in remote:
                        c["amount"] = _safe_int(remote[c["id"]], 0)
        elif not r.get("ok"):
            st.warning(f"카드 실적 불러오기 실패: {r.get('error', '')}")
        st.session_state["asset_spend_cards"] = cards
        if force:
            _bump_spend_ver()

    if need["cf"]:
        res_obj = {"live": False, "needsUpdate": False, "needsSheetId": False, "error": ""}
        r = res_map.get("cf") or {}
        if r.get("ok") and isinstance(r.get("data"), dict):
            remote = r["data"]
            if remote.get("configured") is False:
                res_obj["needsSheetId"] = True
                res_obj["error"] = str(remote.get("error", ""))
            else:
                res_obj.update(remote)
                res_obj["live"] = True
        elif not r.get("ok"):
            err_s = str(r.get("error", ""))
            res_obj["error"] = err_s
            if "Unknown action" in err_s:
                res_obj["needsUpdate"] = True
        st.session_state["asset_cigar_cf"] = res_obj

    if need["inv"]:
        inv_summary = None
        r = res_map.get("inv") or {}
        if r.get("ok") and isinstance(r.get("data"), dict):
            raw_c = r["data"].get("items", []) or []
            phys = [x for x in raw_c if not x.get("isIncoming") and _safe_int(x.get("stock", 0)) > 0]
            b_map = {}
            for x in phys:
                br = _safe_str(x.get("brand")) or "기타"
                b_map[br] = b_map.get(br, 0) + _safe_int(x.get("stock", 0)) * _safe_int(x.get("price", 0))
            top_b = [{"브랜드": k, "금액": v} for k, v in sorted(b_map.items(), key=lambda kv: -kv[1])[:10]]
            inv_summary = {
                "invTotalVal": sum(_safe_int(x.get("stock", 0)) * _safe_int(x.get("price", 0)) for x in phys),
                "invKinds": len(phys),
                "invUnits": sum(_safe_int(x.get("stock", 0)) for x in phys),
                "brands": top_b,
            }
        st.session_state["asset_cigar_live_inv"] = inv_summary


def render():
    _ensure_asset_loaded(force=False)
    data = _load_asset_full()
    books_data = _load_books()
    cards = _load_spend()
    cigar_cf = _load_cigar_cashflow()
    cigar_live_inv = _load_cigar_live_inv()
    cg_view = _resolve_cigar_view_data(data.get("cigar", {}), cigar_cf, cigar_live_inv)

    spend_ver = int(st.session_state.get("asset_spend_ver", 0))
    reload_ver = int(st.session_state.get("asset_reload_ver", 0))

    h1, h2 = st.columns([6, 1.5])
    with h1:
        st.subheader("📊 자산 · 학원 · 시가샵 · 투자 · 소비 통합 대시보드")
    with h2:
        if st.button("🔄 전체 새로고침", key="asset_refresh_all", use_container_width=True):
            st.session_state.pop("cigar_items", None)
            _ensure_asset_loaded(force=True)
            st.rerun()

    if not _has_history(data):
        st.info(
            "📥 **아직 구글 시트(`통합_DB`)에 학원·시가샵·투자 과거 기록이 올라가 있지 않습니다.** "
            "아래 **`🌐 총괄`** 탭의 **[📤 기존 자산 기록 JSON 복원]**에서 `asset_history_seed.json` 파일을 한 번만 업로드하면 모든 과거 기록이 비공개 구글 시트에 즉시 저장됩니다."
        )

    av_tab_labels = {
        "ov": "🌐 총괄",
        "acad": "🏫 학원 (매출·교재)",
        "cigar": "🚬 시가샵 (현금흐름)",
        "inv": "📈 투자 (계좌·CFD)",
        "spend": "💳 소비 (9카드)",
    }
    active_av_tab = st.radio(
        "자산 탭",
        list(av_tab_labels.keys()),
        format_func=lambda k: av_tab_labels[k],
        horizontal=True,
        label_visibility="collapsed",
        key="asset_active_tab",
    )

    # ==========================================================================
    # TAB 1: 🌐 총괄 (Overview + JSON 복원/백업)
    # ==========================================================================
    if active_av_tab == "ov":
        acad_y = data["academy"].get("yearly", [])
        acad_total = sum(_safe_int(r.get("t", 0)) + _safe_int(r.get("s", 0)) + _safe_int(r.get("c", 0)) for r in acad_y)
        acad_2026_m = data["academy"].get("monthly2026", [])
        acad_ytd = sum(_safe_int(r.get("매출", 0)) for r in acad_2026_m)

        cg_rev = cg_view["totalRev"]
        cg_pur = cg_view["totalPur"]
        cg_net = cg_rev - cg_pur
        cg_inv_val = cg_view["invTotalVal"]
        cg_inv_src = cg_view["invSrc"]

        book_val = sum(
            _calc_assessed(b.get("listPrice", 0), b.get("grade", "B")) * _safe_int(b.get("qty", 0))
            for b in books_data.get("books", [])
        )

        inv_annual = data["invest"].get("annual", [])
        inv_cum_all = _safe_int(inv_annual[-1].get("cAll", 0)) if inv_annual else 0
        inv_cum_spot = _safe_int(inv_annual[-1].get("cSpot", 0)) if inv_annual else 0

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("🏫 학원 누적 매출", _fmt_krw(acad_total), f"2026년 {_fmt_krw(acad_ytd)}")
        cg_badge = " · 실시간" if cg_view["isLiveCf"] else ""
        k2.metric(f"🚬 시가샵 누적 매출{cg_badge}", _fmt_krw(cg_rev), f"현금순익 {_fmt_sign_krw(cg_net)}")
        k3.metric("📈 투자 누적 실현손익", _fmt_sign_krw(inv_cum_all), f"현물만 {_fmt_sign_krw(inv_cum_spot)}")
        k4.metric("📦 실물 재고 (교재+시가)", _fmt_krw(book_val + cg_inv_val), f"교재 {_fmt_krw(book_val)} · 시가 {cg_inv_src}")

        col_o1, col_o2 = st.columns(2)
        with col_o1:
            with st.container(border=True):
                st.markdown("**📊 2026년 월별 사업 매출 비교 (학원 vs 시가샵)**")
                cg_m26 = cg_view["monthly2026"]
                cg_series_map = {
                    str(m).strip(): _safe_int(cg_view["revSeries"][idx], 0)
                    for idx, m in enumerate(cg_view["months"])
                    if idx < len(cg_view["revSeries"])
                }
                if acad_2026_m:
                    rows_cmp = []
                    for i, row in enumerate(acad_2026_m):
                        m_lbl = _safe_str(row.get("월"), f"26-{i+1:02d}")
                        cg_val = _safe_int(cg_m26[i], 0) if i < len(cg_m26) else cg_series_map.get(m_lbl, 0)
                        rows_cmp.append({
                            "월": m_lbl,
                            "학원 매출": _safe_int(row.get("매출", 0)),
                            "시가샵 매출": cg_val,
                        })
                    df_cmp = pd.DataFrame(rows_cmp).set_index("월")
                    st.bar_chart(df_cmp)
                else:
                    st.caption("월별 매출 데이터가 없습니다.")

        with col_o2:
            with st.container(border=True):
                st.markdown("**💼 계좌별 투자 누적 손익 현황**")
                inv_accts = data["invest"].get("accounts", [])
                if inv_accts:
                    df_acc = pd.DataFrame(inv_accts)
                    st.bar_chart(df_acc.set_index("계좌")["누적손익"])
                else:
                    st.caption("계좌별 손익 데이터가 없습니다.")

        with st.expander("📤 기존 자산 기록 JSON 복원 & 📥 백업 (구글 시트 `통합_DB` 양방향)", expanded=(not _has_history(data))):
            st.caption("내 PC에 저장된 `asset_history_seed.json` 또는 백업 JSON 파일을 업로드하면 구글 시트에 영구 저장됩니다. (GitHub에는 절대 올리지 마세요.)")
            up_file = st.file_uploader("JSON 파일 선택", type=["json"], key="asset_full_upload")
            if up_file is not None:
                if st.button("☁️ 구글 시트에 일괄 복원 저장", type="primary", key="asset_full_restore_btn"):
                    try:
                        loaded = json.load(up_file)
                        if isinstance(loaded, dict):
                            for sec in ("academy", "cigar", "invest"):
                                if isinstance(loaded.get(sec), dict):
                                    data[sec].update(loaded[sec])
                            _bump_reload_ver()
                            _save_asset_full(data, "학원·시가샵·투자 과거 기록이 구글 시트에 모두 복원되었습니다!")
                            if isinstance(loaded.get("spending"), list) and len(loaded["spending"]) > 0:
                                _save_spend(loaded["spending"], "9카드 실적도 함께 복원되었습니다!", bump_inputs=True)
                            st.rerun()
                    except Exception as e:
                        st.error(f"JSON 복원 실패: {e}")

            backup_bundle = {
                "version": 2,
                "academy": data["academy"],
                "cigar": data["cigar"],
                "invest": data["invest"],
                "spending": cards,
            }
            st.download_button(
                "📥 현재 자산 전체 기록 JSON 백업 다운로드",
                data=json.dumps(backup_bundle, ensure_ascii=False, indent=2),
                file_name=f"asset_full_backup_{_today_str()}.json",
                mime="application/json",
            )

    # ==========================================================================
    # TAB 2: 🏫 학원 (매출·공과금·시뮬레이터 + 교재 재고 '책' 탭 양방향)
    # ==========================================================================
    elif active_av_tab == "acad":
        acad_sub = st.radio(
            "학원 서브탭",
            ["rev", "books"],
            format_func=lambda k: {"rev": "📈 학원 매출·공과금 & 시뮬레이터", "books": "📚 교재 재고 (`책` 탭 양방향)"}[k],
            horizontal=True,
            label_visibility="collapsed",
            key="asset_acad_subtab",
        )

        if acad_sub == "rev":
            acad_y = data["academy"].get("yearly", [])
            acad_m = data["academy"].get("monthly2026", [])
            acad_u = data["academy"].get("utilities", [])

            if acad_y:
                df_ay = pd.DataFrame(acad_y)
                for col_k in ("t", "s", "c"):
                    if col_k not in df_ay.columns:
                        df_ay[col_k] = 0
                df_ay["합계"] = df_ay["t"] + df_ay["s"] + df_ay["c"]

                best_row = df_ay.loc[df_ay["합계"].idxmax()]
                latest_row = df_ay.iloc[-1]
                ak1, ak2, ak3 = st.columns(3)
                ak1.metric("누적 총 매출", _fmt_krw(df_ay["합계"].sum()), f"{len(df_ay)}개 연도 합산")
                ak2.metric(f"최근 연도 ({latest_row['y']}년)", _fmt_krw(latest_row["합계"]))
                ak3.metric(f"최고 매출 연도 ({best_row['y']}년)", _fmt_krw(best_row["합계"]))

                st.markdown("#### 📊 연도별 학원 매출 추이 (이체 · 특강/기타 · 현금/카드)")
                df_chart_y = df_ay.rename(columns={"y": "연도", "t": "이체(수업료)", "s": "특강·기타", "c": "현금·카드"}).set_index("연도")
                st.bar_chart(df_chart_y[["이체(수업료)", "특강·기타", "현금·카드"]])

            with st.expander("✏️ 연도별 학원 매출 수정 (구글 시트 저장)", expanded=False):
                base_ay = (
                    pd.DataFrame(acad_y)[["y", "t", "s", "c"]].rename(columns={"y": "연도", "t": "이체", "s": "특강기타", "c": "현금카드"})
                    if acad_y
                    else pd.DataFrame(columns=["연도", "이체", "특강기타", "현금카드"])
                )
                ed_ay = st.data_editor(
                    base_ay,
                    num_rows="dynamic",
                    use_container_width=True,
                    hide_index=True,
                    key=f"ed_acad_yearly_{reload_ver}",
                )
                if st.button("💾 연도별 매출 저장", type="primary", key="save_acad_yearly"):
                    out_y = []
                    for _, r in ed_ay.iterrows():
                        yr = _safe_str(r.get("연도"))
                        if not yr:
                            continue
                        out_y.append({
                            "y": yr,
                            "t": _safe_int(r.get("이체", 0)),
                            "s": _safe_int(r.get("특강기타", 0)),
                            "c": _safe_int(r.get("현금카드", 0)),
                        })
                    data["academy"]["yearly"] = out_y
                    _save_asset_full(data, "학원 연도별 매출을 저장했습니다.")
                    st.rerun()

            c_am1, c_am2 = st.columns(2)
            with c_am1:
                with st.container(border=True):
                    st.markdown("**📅 2026년 월별 학원 매출**")
                    df_am = pd.DataFrame(acad_m) if acad_m else pd.DataFrame(columns=["월", "매출"])
                    if acad_m:
                        st.bar_chart(df_am.set_index("월")["매출"])
                    else:
                        st.caption("월별 매출 기록이 없습니다.")
                    with st.expander("✏️ 2026 월별 매출 수정", expanded=False):
                        ed_am = st.data_editor(df_am, num_rows="dynamic", use_container_width=True, hide_index=True, key=f"ed_acad_m26_{reload_ver}")
                        if st.button("💾 월별 매출 저장", key="save_acad_m26"):
                            new_am = []
                            for _, r in ed_am.iterrows():
                                ml = _safe_str(r.get("월"))
                                if ml:
                                    new_am.append({"월": ml, "매출": _safe_int(r.get("매출", 0))})
                            data["academy"]["monthly2026"] = new_am
                            _save_asset_full(data, "2026 학원 월별 매출을 저장했습니다.")
                            st.rerun()

            with c_am2:
                with st.container(border=True):
                    st.markdown("**⚡ 학원 관리비 · 전기료 공과금 추이**")
                    df_au = (
                        pd.DataFrame(acad_u).rename(columns={"m": "월", "mgmt": "관리비", "hi": "전기(하이포인트)", "mr": "전기(미스터라이프)"})
                        if acad_u
                        else pd.DataFrame(columns=["월", "관리비", "전기(하이포인트)", "전기(미스터라이프)"])
                    )
                    if acad_u:
                        st.bar_chart(df_au.set_index("월")[["관리비", "전기(하이포인트)", "전기(미스터라이프)"]])
                    else:
                        st.caption("공과금 기록이 없습니다.")
                    with st.expander("✏️ 공과금 내역 수정", expanded=False):
                        ed_au = st.data_editor(df_au, num_rows="dynamic", use_container_width=True, hide_index=True, key=f"ed_acad_util_{reload_ver}")
                        if st.button("💾 공과금 저장", key="save_acad_util"):
                            new_au = []
                            for _, r in ed_au.iterrows():
                                ml = _safe_str(r.get("월"))
                                if ml:
                                    new_au.append({
                                        "m": ml,
                                        "mgmt": _safe_int(r.get("관리비", 0)),
                                        "hi": _safe_int(r.get("전기(하이포인트)", 0)),
                                        "mr": _safe_int(r.get("전기(미스터라이프)", 0)),
                                    })
                            data["academy"]["utilities"] = new_au
                            _save_asset_full(data, "학원 공과금 내역을 저장했습니다.")
                            st.rerun()

            with st.container(border=True):
                st.markdown("**🧮 학원 월 순수익 & 손익분기(BEP) 시뮬레이터**")
                s1, s2 = st.columns([3, 1.5])
                sim_rev = s1.slider("예상 월 매출 (원)", 3000000, 25000000, 12000000, 500000, format="%d원", key="acad_sim_rev")
                sim_labor = s2.checkbox("보조강사 인건비 (+200만)", value=False, key="acad_sim_labor")
                fixed_cost = 1162380 + (2000000 if sim_labor else 0)
                net_profit = sim_rev - fixed_cost
                margin = (net_profit / sim_rev * 100) if sim_rev > 0 else 0
                bep_stu = fixed_cost / 467500
                sm1, sm2, sm3, sm4 = st.columns(4)
                sm1.metric("고정비 합계", _fmt_krw(fixed_cost))
                sm2.metric("예상 월 순수익", _fmt_sign_krw(net_profit))
                sm3.metric("순이익률", f"{margin:.1f}%")
                sm4.metric("손익분기 원생 수", f"{bep_stu:.1f}명")

        elif acad_sub == "books":
            books = books_data.get("books", [])
            sales = books_data.get("sales", [])

            total_qty = sum(_safe_int(b.get("qty", 0)) for b in books)
            total_list = sum(_safe_int(b.get("listPrice", 0)) * _safe_int(b.get("qty", 0)) for b in books)
            total_ass = sum(_calc_assessed(b.get("listPrice", 0), b.get("grade", "B")) * _safe_int(b.get("qty", 0)) for b in books)

            bk1, bk2, bk3, bk4 = st.columns(4)
            bk1.metric("보유 교재 권수", f"{total_qty:,}권", f"{len(books)}종")
            bk2.metric("정가 총액", _fmt_krw(total_list))
            bk3.metric("등급 평가가치 (85/75/65%)", _fmt_krw(total_ass))
            bk4.metric("누적 판매 기록", f"{len(sales)}건")

            with st.expander("➕ 새 교재 입고 추가 (`책` 탭에 행 자동 추가)", expanded=False):
                with st.form("add_book_form", clear_on_submit=True):
                    c1, c2, c3, c4, c5 = st.columns([1.2, 2.8, 1, 1.3, 1])
                    b_lvl = c1.selectbox("과정", ["초등", "중등", "고등", "기타"], index=1)
                    b_title = c2.text_input("교재명")
                    b_grade = c3.selectbox("등급", ["A", "B", "C"], index=1)
                    b_lp = c4.number_input("정가(원)", 1000, 200000, 15000, 500)
                    b_qty = c5.number_input("수량", 1, 500, 1)
                    b_note = st.text_input("비고 (연구용 등)")
                    if st.form_submit_button("교재 추가 및 시트 저장", type="primary"):
                        if b_title.strip():
                            next_id = max([_safe_int(x.get("id", 0)) for x in books] + [0]) + 1
                            books.append({
                                "id": next_id,
                                "level": b_lvl,
                                "title": b_title.strip(),
                                "grade": b_grade,
                                "listPrice": int(b_lp),
                                "qty": int(b_qty),
                                "note": b_note.strip(),
                            })
                            books_data["books"] = books
                            _save_books(books_data, f"'{b_title.strip()}' 교재가 '책' 탭에 추가되었습니다.")
                            st.rerun()

            q_book = st.text_input("교재명 검색", placeholder="교재명으로 필터링...", key="book_search").strip().lower()
            for idx, b in enumerate(books):
                if q_book and q_book not in str(b.get("title", "")).lower():
                    continue
                ass_unit = _calc_assessed(b.get("listPrice", 0), b.get("grade", "B"))
                qty = _safe_int(b.get("qty", 0))
                b_uid = f"{b.get('id', idx)}_{idx}"
                with st.container(border=True):
                    c1, c2, c3, c4, c5 = st.columns([3.5, 1.5, 1.6, 1.3, 1.0])
                    c1.markdown(f"**[{b.get('level', '중등')}]** {b.get('title', '')} &nbsp; `{b.get('grade', 'B')}급`")
                    c1.caption(f"정가 {_safe_int(b.get('listPrice', 0)):,}원 → 평가단가 {ass_unit:,}원 · {b.get('note', '')}")

                    c2.markdown(f"**{ass_unit * qty:,}원**")
                    c2.caption("평가합계")

                    bm, bq, bp = c3.columns([1, 1.2, 1])
                    if bm.button("➖", key=f"bk_m_{b_uid}", use_container_width=True):
                        b["qty"] = max(0, qty - 1)
                        _save_books(books_data, f"'{b['title']}' 수량 {b['qty']}권으로 수정됨")
                        st.rerun()
                    bq.markdown(f"<div style='text-align:center;font-weight:700;padding-top:6px'>{qty}권</div>", unsafe_allow_html=True)
                    if bp.button("➕", key=f"bk_p_{b_uid}", use_container_width=True):
                        b["qty"] = qty + 1
                        _save_books(books_data, f"'{b['title']}' 수량 {b['qty']}권으로 수정됨")
                        st.rerun()

                    if c4.button("📦 1권 출고", key=f"bk_sell_{b_uid}", disabled=(qty <= 0), use_container_width=True):
                        b["qty"] = qty - 1
                        sales.insert(0, {
                            "date": _today_str(),
                            "title": b["title"],
                            "grade": b.get("grade", "B"),
                            "qty": 1,
                            "amount": ass_unit,
                        })
                        books_data["sales"] = sales[:100]
                        _save_books(books_data, f"'{b['title']}' 1권 출고 처리 완료")
                        st.rerun()

                    if c5.button("삭제", key=f"bk_del_{b_uid}", use_container_width=True):
                        books.pop(idx)
                        books_data["books"] = books
                        _save_books(books_data, "교재 행이 '책' 탭에서 삭제되었습니다.")
                        st.rerun()

            if sales:
                with st.expander("🧾 최근 교재 출고(판매) 이력", expanded=False):
                    st.dataframe(pd.DataFrame(sales), use_container_width=True, hide_index=True)

    # ==========================================================================
    # TAB 3: 🚬 시가샵 (실시간 매출·매입·현금흐름·브랜드·시뮬레이터)
    # ==========================================================================
    elif active_av_tab == "cigar":
        cg = data["cigar"]

        # 실시간 연동 상태 배너
        if cg_view["isLiveCf"]:
            sync_t = f" · 동기화 {cg_view['syncedAt']}" if cg_view["syncedAt"] else ""
            inv_t = " + `전체재고`" if cg_view["isLiveInv"] else ""
            st.success(f"🟢 **`시가샵` 구글 시트(`매출`·`매입` 탭){inv_t} 실시간 자동 연동 중**{sync_t}")
        elif cigar_cf.get("needsUpdate"):
            st.warning(
                "⚙️ **시가샵 매출·매입 실시간 연동을 위해 Apps Script 업데이트가 필요합니다.** "
                "새 `readCigarCashflow()` 코드를 붙여넣고 **[배포 → 배포 관리 → 새 버전 배포]** 후 **[🔄 전체 새로고침]**을 눌러 주세요."
            )
        elif cigar_cf.get("needsSheetId"):
            st.warning(
                "⚙️ **Apps Script 상단의 `CIGAR_SALES_SHEET_ID`에 구글 드라이브 `시가샵` 시트 ID를 입력해 주세요.** "
                "(입력 후 새 버전 배포하면 실시간 연동됩니다. 현재는 저장된 기준값을 표시 중입니다.)"
            )
        elif cigar_cf.get("error"):
            st.warning(f"시가샵 시트 실시간 조회 오류 (저장된 기준값 표시 중): {cigar_cf['error']}")

        tot_rev = cg_view["totalRev"]
        ytd_rev = cg_view["ytdRev"]
        tot_pur = cg_view["totalPur"]
        ytd_pur = cg_view["ytdPur"]
        cash_net = tot_rev - tot_pur
        cur_inv_val = cg_view["invTotalVal"]
        cur_inv_kinds = cg_view["invKinds"]
        cur_inv_units = cg_view["invUnits"]
        cur_yr = cg_view["currentYear"]

        ck1, ck2, ck3, ck4 = st.columns(4)
        ck1.metric("누적 총 매출", _fmt_krw(tot_rev), f"{cur_yr}년 {_fmt_krw(ytd_rev)}")
        ck2.metric("누적 총 매입", _fmt_krw(tot_pur), f"{cur_yr}년 {_fmt_krw(ytd_pur)}")
        ck3.metric("누적 순현금흐름", _fmt_sign_krw(cash_net), "매출 - 매입")
        ck4.metric("실물 재고 가치", _fmt_krw(cur_inv_val), f"{cur_inv_kinds}종 · {cur_inv_units}개 ({cg_view['invSrc']})")

        cc1, cc2 = st.columns(2)
        with cc1:
            with st.container(border=True):
                st.markdown("**📈 월별 매출 vs 매입 추이**")
                months = cg_view["months"]
                revs = cg_view["revSeries"]
                purs = cg_view["purSeries"]
                cums = cg_view["cumSeries"]
                if months:
                    df_cg = pd.DataFrame({
                        "월": months,
                        "매출": [_safe_int(revs[i]) if i < len(revs) else 0 for i in range(len(months))],
                        "매입": [_safe_int(purs[i]) if i < len(purs) else 0 for i in range(len(months))],
                        "누적현금흐름": [_safe_int(cums[i]) if i < len(cums) else 0 for i in range(len(months))],
                    })
                    st.bar_chart(df_cg.set_index("월")[["매출", "매입"]])
                    st.markdown("**💹 누적 현금흐름 추이 (BEP 돌파 확인)**")
                    st.line_chart(df_cg.set_index("월")[["누적현금흐름"]])
                else:
                    st.caption("시가샵 월별 현금흐름 기록이 없습니다.")

            if cg_view["yearlySummary"]:
                with st.container(border=True):
                    st.markdown("**📅 연도별 매출 · 매입 · 순현금흐름 요약**")
                    df_ys = pd.DataFrame([
                        {
                            "연도": f"{r.get('year')}년",
                            "매출": _fmt_krw(r.get("rev", 0)),
                            "매입": _fmt_krw(r.get("pur", 0)),
                            "순현금흐름": _fmt_sign_krw(_safe_int(r.get("rev", 0)) - _safe_int(r.get("pur", 0))),
                        }
                        for r in cg_view["yearlySummary"]
                    ])
                    st.dataframe(df_ys, use_container_width=True, hide_index=True)

        with cc2:
            with st.container(border=True):
                br_title = "**🏷️ 브랜드별 실물 재고 가치 TOP 10 (실시간)**" if cg_view["isLiveInv"] else "**🏷️ 브랜드별 보유·매출 비중 TOP**"
                st.markdown(br_title)
                brands = cg_view["brands"]
                if brands:
                    df_br = pd.DataFrame(brands)
                    st.bar_chart(df_br.set_index("브랜드")["금액"])
                else:
                    st.caption("브랜드 요약 데이터가 없습니다.")

            with st.container(border=True):
                st.markdown("**🧮 청산가치 & 최종 ROI 시뮬레이터**")
                sc_a, sc_b = st.columns([2.5, 1.5])
                rec_rate = sc_a.slider("재고 판매·회수율 (%)", 50, 100, 85, 5, key="cg_sim_rate") / 100.0
                box_disc = sc_b.checkbox("박스 할인 (-13만)", value=False, key="cg_sim_disc")
                sim_inv = int(round(max(0, cur_inv_val - (130000 if box_disc else 0)) * rec_rate))
                sim_net = cash_net + sim_inv
                sim_roi = (sim_net / tot_pur * 100) if tot_pur > 0 else 0
                sm1, sm2, sm3 = st.columns(3)
                sm1.metric("예상 재고 회수", _fmt_krw(sim_inv))
                sm2.metric("최종 순이익", _fmt_sign_krw(sim_net))
                sm3.metric("누적 ROI", f"{sim_roi:.1f}%")

        # 실시간 최근 매출·매입 상세 내역 (시가샵 시트 연동 시 표시)
        if cg_view["recentSales"] or cg_view["recentPurchases"]:
            with st.expander("🧾 최근 매출 · 매입 실시간 내역 (`시가샵` 시트 기준)", expanded=False):
                rc1, rc2 = st.columns(2)
                with rc1:
                    st.markdown("**💵 최근 매출 내역 (최신 20건)**")
                    if cg_view["recentSales"]:
                        df_rs = pd.DataFrame([
                            {"날짜": r.get("date", ""), "매출액": _fmt_krw(r.get("amount", 0))}
                            for r in cg_view["recentSales"]
                        ])
                        st.dataframe(df_rs, use_container_width=True, hide_index=True)
                    else:
                        st.caption("매출 내역 없음")
                with rc2:
                    st.markdown("**📦 최근 매입 내역 (최신 20건)**")
                    if cg_view["recentPurchases"]:
                        df_rp = pd.DataFrame([
                            {
                                "날짜": r.get("date", ""),
                                "금액": _fmt_krw(r.get("amount", 0)),
                                "매입처": r.get("vendor", ""),
                                "내역": r.get("note", ""),
                            }
                            for r in cg_view["recentPurchases"]
                        ])
                        st.dataframe(df_rp, use_container_width=True, hide_index=True)
                    else:
                        st.caption("매입 내역 없음")

        # 오프라인/폴백 수동 수정 (실시간 연동이 꺼져 있을 때만 수동 편집 제공)
        if not cg_view["isLiveCf"]:
            with st.expander("✏️ 시가샵 누적 매출·매입 & 월별 현금흐름 수동 수정 (폴백용)", expanded=False):
                with st.form(f"edit_cigar_totals_{reload_ver}"):
                    e1, e2, e3, e4 = st.columns(4)
                    n_trev = e1.number_input("누적 총 매출", value=tot_rev, step=10000)
                    n_yrev = e2.number_input("올해 매출(YTD)", value=ytd_rev, step=10000)
                    n_tpur = e3.number_input("누적 총 매입", value=tot_pur, step=10000)
                    n_ypur = e4.number_input("올해 매입(YTD)", value=ytd_pur, step=10000)
                    if st.form_submit_button("💾 시가샵 총괄 수치 저장", type="primary"):
                        cg["totalRev"] = int(n_trev)
                        cg["ytdRev"] = int(n_yrev)
                        cg["totalPur"] = int(n_tpur)
                        cg["ytdPur"] = int(n_ypur)
                        _save_asset_full(data, "시가샵 누적 매출·매입 수치를 저장했습니다.")
                        st.rerun()

                if cg.get("months"):
                    df_cg_ed = pd.DataFrame({
                        "월": cg["months"],
                        "매출": [_safe_int(cg["revSeries"][i]) if i < len(cg.get("revSeries", [])) else 0 for i in range(len(cg["months"]))],
                        "매입": [_safe_int(cg["purSeries"][i]) if i < len(cg.get("purSeries", [])) else 0 for i in range(len(cg["months"]))],
                        "누적현금흐름": [_safe_int(cg["cumSeries"][i]) if i < len(cg.get("cumSeries", [])) else 0 for i in range(len(cg["months"]))],
                    })
                else:
                    df_cg_ed = pd.DataFrame(columns=["월", "매출", "매입", "누적현금흐름"])

                edited_cg = st.data_editor(df_cg_ed, num_rows="dynamic", use_container_width=True, hide_index=True, key=f"ed_cg_cf_{reload_ver}")
                if st.button("💾 월별 현금흐름 저장", key="save_cg_cf"):
                    new_months, new_revs, new_purs, new_cums = [], [], [], []
                    for _, r in edited_cg.iterrows():
                        ml = _safe_str(r.get("월"))
                        if not ml:
                            continue
                        new_months.append(ml)
                        new_revs.append(_safe_int(r.get("매출", 0)))
                        new_purs.append(_safe_int(r.get("매입", 0)))
                        new_cums.append(_safe_int(r.get("누적현금흐름", 0)))
                    cg["months"] = new_months
                    cg["revSeries"] = new_revs
                    cg["purSeries"] = new_purs
                    cg["cumSeries"] = new_cums
                    _sync_cigar_monthly2026_from_series(cg)
                    _save_asset_full(data, "시가샵 월별 현금흐름을 저장했습니다.")
                    st.rerun()

    # ==========================================================================
    # TAB 4: 📈 투자 (연도별·월별 · 계좌별 TOP · CFD · 보유종목 · 입출금)
    # ==========================================================================
    elif active_av_tab == "inv":
        inv = data["invest"]
        inc_cfd = st.radio(
            "손익 집계 기준",
            ["CFD 포함 (전체)", "현물·ETF만 (CFD 제외)"],
            horizontal=True,
            key="inv_cfd_mode",
        ) == "CFD 포함 (전체)"

        annual = inv.get("annual", [])
        monthly = inv.get("monthly2026", [])
        accts = inv.get("accounts", [])

        if annual:
            last_a = annual[-1]
            tot_pnl = _safe_int(last_a.get("cAll" if inc_cfd else "cSpot", 0))
            y26_pnl = _safe_int(last_a.get("all" if inc_cfd else "spot", 0))
            cfd_26 = _safe_int(last_a.get("cfd", 0))
        else:
            tot_pnl = y26_pnl = cfd_26 = 0

        holdings = inv.get("holdings", [])
        hold_val = sum(_safe_int(h.get("매입금액", 0)) for h in holdings)

        ik1, ik2, ik3, ik4 = st.columns(4)
        ik1.metric("누적 실현손익", _fmt_sign_krw(tot_pnl), "2020~2026 누적")
        ik2.metric("2026년 실현손익", _fmt_sign_krw(y26_pnl))
        ik3.metric("2026 CFD 손익", _fmt_sign_krw(cfd_26))
        ik4.metric("등록 보유종목 매입액", _fmt_krw(hold_val), f"{len(holdings)}종목")

        inv_sub_labels = {
            "pnl": "📅 연도별·월별 손익",
            "top": "🏆 계좌별 TOP 승자·패자",
            "cfd": "⚡ CFD (월별 USD·종목별)",
            "hold": "💼 보유종목·입출금·메모",
        }
        inv_sub = st.radio(
            "투자 서브탭",
            list(inv_sub_labels.keys()),
            format_func=lambda k: inv_sub_labels[k],
            horizontal=True,
            label_visibility="collapsed",
            key="asset_inv_subtab",
        )

        # --- 투자 서브탭 1: 연도별·월별 손익 ---
        if inv_sub == "pnl":
            if annual:
                df_ann = pd.DataFrame(annual)
                col_pnl = "all" if inc_cfd else "spot"
                col_cum = "cAll" if inc_cfd else "cSpot"

                ca1, ca2 = st.columns(2)
                with ca1:
                    st.markdown("**📊 연도별 실현손익 (2020~2026)**")
                    st.bar_chart(df_ann.set_index("y")[[col_pnl]].rename(columns={col_pnl: "연간 손익"}))
                with ca2:
                    st.markdown("**📈 연도별 누적 손익 곡선**")
                    st.line_chart(df_ann.set_index("y")[[col_cum]].rename(columns={col_cum: "누적 손익"}))

                with st.expander("📋 연도별 계좌 상세표 & 수정", expanded=False):
                    ed_ann_df = df_ann[["y", "kw", "so", "sd", "isa", "gold", "pen", "irp", "cfd"]].rename(columns={
                        "y": "연도", "kw": "키움해외", "so": "삼성해외", "sd": "삼성국내",
                        "isa": "ISA", "gold": "금현물", "pen": "연금저축", "irp": "IRP", "cfd": "CFD",
                    })
                    ed_ann = st.data_editor(ed_ann_df, num_rows="dynamic", use_container_width=True, hide_index=True, key=f"ed_inv_ann_{reload_ver}")
                    if st.button("💾 연도별 손익 저장 (누적 자동 재계산)", type="primary", key="save_inv_ann"):
                        new_ann = []
                        for _, r in ed_ann.iterrows():
                            yr = _safe_str(r.get("연도"))
                            if not yr:
                                continue
                            new_ann.append({
                                "y": yr,
                                "kw": _safe_int(r.get("키움해외", 0)),
                                "so": _safe_int(r.get("삼성해외", 0)),
                                "sd": _safe_int(r.get("삼성국내", 0)),
                                "isa": _safe_int(r.get("ISA", 0)),
                                "gold": _safe_int(r.get("금현물", 0)),
                                "pen": _safe_int(r.get("연금저축", 0)),
                                "irp": _safe_int(r.get("IRP", 0)),
                                "cfd": _safe_int(r.get("CFD", 0)),
                            })
                        inv["annual"] = _recalc_annual_cumulatives(new_ann)
                        _save_asset_full(data, "연도별 투자 손익을 저장했습니다.")
                        st.rerun()
            else:
                st.info("연도별 투자 손익 기록이 없습니다. [🌐 총괄] 탭에서 기존 JSON을 복원해 주세요.")

            st.divider()
            if monthly:
                df_m = pd.DataFrame(monthly)
                col_mp = "all" if inc_cfd else "spot"
                col_mc = "cAll" if inc_cfd else "cSpot"

                cm1, cm2 = st.columns(2)
                with cm1:
                    st.markdown("**📊 2026년 월별 실현손익**")
                    st.bar_chart(df_m.set_index("m")[[col_mp]].rename(columns={col_mp: "월간 손익"}))
                with cm2:
                    st.markdown("**📈 2026년 월별 누적 손익**")
                    st.line_chart(df_m.set_index("m")[[col_mc]].rename(columns={col_mc: "2026 누적"}))

                with st.expander("✏️ 2026 월별 실현손익 상세표 수정", expanded=False):
                    ed_m = st.data_editor(
                        df_m[["m", "kw", "so", "sd", "isa", "etc", "cfd"]].rename(columns={
                            "m": "월", "kw": "키움해외", "so": "삼성해외", "sd": "삼성국내",
                            "isa": "ISA", "etc": "연금·IRP·금", "cfd": "CFD"
                        }),
                        num_rows="dynamic",
                        use_container_width=True,
                        hide_index=True,
                        key=f"ed_inv_m26_{reload_ver}",
                    )
                    if st.button("💾 2026 월별 손익 저장 (연간·누적 자동 동기화)", type="primary", key="save_inv_m26"):
                        new_m = []
                        c_s = 0
                        c_a = 0
                        for _, r in ed_m.iterrows():
                            ml = _safe_str(r.get("월"))
                            if not ml:
                                continue
                            kw = _safe_int(r.get("키움해외", 0))
                            so = _safe_int(r.get("삼성해외", 0))
                            sd = _safe_int(r.get("삼성국내", 0))
                            isa_v = _safe_int(r.get("ISA", 0))
                            etc = _safe_int(r.get("연금·IRP·금", 0))
                            cfd_v = _safe_int(r.get("CFD", 0))
                            sp = kw + so + sd + isa_v + etc
                            al = sp + cfd_v
                            c_s += sp
                            c_a += al
                            new_m.append({
                                "m": ml, "kw": kw, "so": so, "sd": sd, "isa": isa_v,
                                "etc": etc, "cfd": cfd_v, "spot": sp, "all": al, "cSpot": c_s, "cAll": c_a,
                            })
                        inv["monthly2026"] = new_m
                        _sync_annual_2026_from_monthly(inv)
                        _save_asset_full(data, "2026 월별 투자 손익 및 연간 누적을 동기화 저장했습니다.")
                        st.rerun()

        # --- 투자 서브탭 2: 계좌별 TOP 승자·패자 ---
        elif inv_sub == "top":
            top_map = inv.get("topStocks", {})
            if not top_map:
                st.info("계좌별 TOP 종목 데이터가 없습니다.")
            else:
                sel_acc = st.selectbox(
                    "계좌 선택",
                    list(top_map.keys()),
                    format_func=lambda k: TOP_ACCT_LABELS.get(k, k),
                    key="inv_top_sel",
                )
                acc_obj = top_map.get(sel_acc, {})
                tw1, tw2 = st.columns(2)
                with tw1:
                    st.markdown("**🟢 수익 TOP 종목**")
                    w_rows = acc_obj.get("w", [])
                    if w_rows:
                        df_w = pd.DataFrame(w_rows, columns=["종목명", "거래수", "매도금액", "실현손익", "수익률(%)"])
                        st.dataframe(df_w, use_container_width=True, hide_index=True)
                with tw2:
                    st.markdown("**🔴 손실 TOP 종목**")
                    l_rows = acc_obj.get("l", [])
                    if l_rows:
                        df_l = pd.DataFrame(l_rows, columns=["종목명", "거래수", "매도금액", "실현손익", "수익률(%)"])
                        st.dataframe(df_l, use_container_width=True, hide_index=True)

            if accts:
                st.divider()
                st.markdown("**💼 계좌별 누적 손익 요약**")
                st.dataframe(pd.DataFrame(accts), use_container_width=True, hide_index=True)

        # --- 투자 서브탭 3: CFD 월별 USD & 종목별 ---
        elif inv_sub == "cfd":
            cfd_m = inv.get("cfdMonthlyUsd", [])
            cfd_s = inv.get("cfdSymbols", [])

            if cfd_m:
                st.markdown("**💵 2026년 CFD 월별 순손익 (USD)**")
                df_cm = pd.DataFrame(cfd_m)
                st.bar_chart(df_cm.set_index("월")["손익USD"])

            if cfd_s:
                sort_opt = st.selectbox(
                    "종목 정렬 기준",
                    ["순손익 높은순", "순손익 낮은순", "거래횟수 많은순"],
                    key="cfd_sort_opt",
                )
                df_cs = pd.DataFrame(cfd_s)
                if sort_opt == "순손익 높은순":
                    df_cs = df_cs.sort_values("순손익USD", ascending=False)
                elif sort_opt == "순손익 낮은순":
                    df_cs = df_cs.sort_values("순손익USD", ascending=True)
                else:
                    df_cs = df_cs.sort_values("거래횟수", ascending=False)
                st.dataframe(df_cs, use_container_width=True, hide_index=True)
            else:
                st.info("CFD 종목별 손익 기록이 없습니다.")

        # --- 투자 서브탭 4: 보유종목 · 타사대체 · 키움 입출금 · 운용메모 ---
        elif inv_sub == "hold":
            st.markdown("#### 💼 현재 보유 종목 현황 (직접 수정·추가 가능)")
            df_h = pd.DataFrame(holdings) if holdings else pd.DataFrame(columns=["계좌", "종목명", "수량", "매입금액", "기준일"])
            ed_h = st.data_editor(df_h, num_rows="dynamic", use_container_width=True, hide_index=True, key=f"ed_inv_holdings_{reload_ver}")
            if st.button("💾 보유종목 구글 시트 저장", type="primary", key="save_inv_holdings"):
                new_h = []
                for _, r in ed_h.iterrows():
                    nm = _safe_str(r.get("종목명"))
                    if not nm:
                        continue
                    new_h.append({
                        "계좌": _safe_str(r.get("계좌")),
                        "종목명": nm,
                        "수량": _safe_int(r.get("수량", 0)),
                        "매입금액": _safe_int(r.get("매입금액", 0)),
                        "기준일": _safe_str(r.get("기준일"), _today_str()),
                    })
                inv["holdings"] = new_h
                _save_asset_full(data, "보유 종목 현황을 저장했습니다.")
                st.rerun()

            t_col1, t_col2 = st.columns(2)
            with t_col1:
                with st.expander("🔄 타사대체출고 이력 보기", expanded=False):
                    tr = inv.get("transfers", [])
                    if tr:
                        st.dataframe(pd.DataFrame(tr), use_container_width=True, hide_index=True)
                    else:
                        st.caption("기록 없음")

            with t_col2:
                with st.expander("🏦 키움 해외 연도별 입출금(현금흐름) 보기", expanded=False):
                    kwcf = inv.get("kiwoomCf", [])
                    if kwcf:
                        st.dataframe(pd.DataFrame(kwcf), use_container_width=True, hide_index=True)
                    else:
                        st.caption("기록 없음")

            st.divider()
            st.markdown("#### 📌 포트폴리오 · CFD 운용 원칙 메모")
            note_in = st.text_area(
                "운용 메모",
                value=inv.get("strategyNote", ""),
                height=160,
                label_visibility="collapsed",
                key=f"inv_strat_note_{reload_ver}",
            )
            if st.button("💾 운용 메모 시트 저장", type="primary", key="save_strat_note"):
                inv["strategyNote"] = note_in
                _save_asset_full(data, "운용 원칙 메모가 구글 시트에 저장되었습니다.")
                st.rerun()

    # ==========================================================================
    # TAB 5: 💳 소비 (9카드 실적 관리)
    # ==========================================================================
    elif active_av_tab == "spend":
        total_spend = sum(_safe_int(c.get("amount", 0)) for c in cards)
        total_goal = sum(_safe_int(c.get("goal", 0)) for c in cards if not c.get("noMin"))

        s1, s2 = st.columns(2)
        s1.metric("카드 총 결제 누적액", _fmt_krw(total_spend))
        s2.metric("실적 조건 카드 목표 합계", _fmt_krw(total_goal))

        # 프리셋 버튼 (현재 / 월말예상 / 전액달성) — spend_ver 증가로 입력칸 즉시 반영
        p1, p2, p3, _ = st.columns([1.2, 1.2, 1.2, 3.4])
        if p1.button("현재 실적 기준", key="sp_pre_cur", use_container_width=True):
            for c in cards:
                if "cur" in c:
                    c["amount"] = _safe_int(c["cur"], 0)
            _save_spend(cards, "현재 실적 프리셋을 적용했습니다.", bump_inputs=True)
            st.rerun()
        if p2.button("월말 예상 기준", key="sp_pre_est", use_container_width=True):
            for c in cards:
                if "est" in c:
                    c["amount"] = _safe_int(c["est"], 0)
            _save_spend(cards, "월말 예상 프리셋을 적용했습니다.", bump_inputs=True)
            st.rerun()
        if p3.button("전액 달성 기준", key="sp_pre_full", use_container_width=True):
            for c in cards:
                if "full" in c:
                    c["amount"] = _safe_int(c["full"], 0)
            _save_spend(cards, "전액 달성 프리셋을 적용했습니다.", bump_inputs=True)
            st.rerun()

        st.caption("각 카드의 이번 달 결제액을 수정한 뒤 **[💳 카드 실적 시트 저장]** 버튼을 누르세요. (GOAT 카드는 무실적 100만원 한도형)")
        with st.form(f"spend_cards_form_{spend_ver}"):
            updated_cards = []
            for idx, c in enumerate(cards):
                with st.container(border=True):
                    r1, r2, r3 = st.columns([3.2, 2.0, 2.8])
                    goal = _safe_int(c.get("goal", 0))
                    amt = _safe_int(c.get("amount", 0))
                    no_min = bool(c.get("noMin", False))
                    tag = "무실적·한도형" if no_min else f"목표 {goal:,}원"
                    r1.markdown(f"**{c['name']}** &nbsp; `{tag}`")
                    r1.caption(c.get("route", ""))

                    new_amt = r2.number_input(
                        "현재 결제액(원)",
                        min_value=0,
                        max_value=50000000,
                        value=amt,
                        step=10000,
                        key=f"sp_amt_{c['id']}_{idx}_{spend_ver}",
                    )
                    pct = min(1.0, new_amt / goal) if goal > 0 else 1.0
                    rem = max(0, goal - new_amt)
                    status_txt = f"한도 {pct*100:.0f}% 사용" if no_min else ("✅ 실적 달성!" if rem == 0 else f"잔여 {rem:,}원")
                    r3.write(status_txt)
                    r3.progress(pct)

                    c_copy = dict(c)
                    c_copy["amount"] = int(new_amt)
                    updated_cards.append(c_copy)

            if st.form_submit_button("💳 카드 실적 시트 저장", type="primary", use_container_width=True):
                _save_spend(updated_cards)
                st.rerun()
