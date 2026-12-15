import re
from datetime import datetime, date, timedelta, timezone
import pandas as pd
import streamlit as st
import sheet_api

KST = timezone(timedelta(hours=9))

DEFAULT_THRESHOLDS = {
    "low_price": 10,          # 저가·입문 라인 (~1.5만 단품)
    "daily_price": 15,        # 데일리 라인 (1.6~2.5만 단품)
    "mid_price": 12,          # 중상급 라인 (2.6~4.5만 단품)
    "premium_price": 8,       # 프리미엄 라인 (4.6만+ 단품)
    "cigarillo": 10,          # 릴로 라인 (시가릴로·틴)
    "mild": 10,               # 마일드 라인 (Mild / Mild+ 단품)
    "medium": 15,             # 미디엄 라인 (Medium 단품)
    "full": 15,               # 풀바디 라인 (Medium+ / Full 단품)
    # 악성·장기 체류 판정 기준
    "dead_days": 180,         # 🔴 악성 경과일 기준 (일)
    "dead_min_qty": 3,        # 🔴 악성 최소 실물 수량 (개)
    "dead_min_rem_pct": 50,   # 🔴 악성 최소 잔존율 (%)
    "dead_min_value": 150000, # 🔴 악성 최소 체류 금액 (원)
    "long_days": 120,         # 🟠 장기 체류 주의 경과일 (일)
    "slow_days": 60,          # 🟡 초기 부진 감지 경과일 (일)
    "slow_min_rem_pct": 80,   # 🟡 초기 부진 최소 잔존율 (%)
}

LINE_META = [
    ("low_price", "저가·입문 라인 (~1.5만)", "가격대"),
    ("daily_price", "데일리 라인 (1.6~2.5만)", "가격대"),
    ("mid_price", "중상급 라인 (2.6~4.5만)", "가격대"),
    ("premium_price", "프리미엄 라인 (4.6만+)", "가격대"),
    ("cigarillo", "릴로 라인 (시가릴로·틴)", "유형"),
    ("mild", "마일드 라인 (Mild / Mild+)", "바디감"),
    ("medium", "미디엄 라인 (Medium)", "바디감"),
    ("full", "풀바디 라인 (Medium+ / Full)", "바디감"),
]

GRADE_LABELS = {
    "dead": "🔴 악성",
    "long": "🟠 장기 체류",
    "slow": "🟡 초기 부진",
    "unknown": "❓ 날짜 미입력",
    "normal": "🟢 정상",
}

GRADE_RANK = {"dead": 0, "long": 1, "slow": 2, "unknown": 3, "normal": 4}


def _today_kst() -> date:
    return datetime.now(KST).date()


def _today_str() -> str:
    return _today_kst().strftime("%Y-%m-%d")


def _safe_int(val, default: int = 0) -> int:
    try:
        if val is None or pd.isna(val):
            return default
        if isinstance(val, str):
            val = val.replace(",", "").strip()
            if not val:
                return default
        return int(round(float(val)))
    except Exception:
        return default


def _safe_opt_int(val) -> int | None:
    try:
        if val is None or pd.isna(val):
            return None
        if isinstance(val, str):
            val = val.replace(",", "").strip()
            if not val:
                return None
        n = int(round(float(val)))
        return n if n > 0 else None
    except Exception:
        return None


def _norm_key(brand: str, name: str) -> str:
    b = re.sub(r"\s+", " ", str(brand or "").strip().lower()).replace("`", "'").replace("’", "'").replace("‘", "'")
    n = re.sub(r"\s+", " ", str(name or "").strip().lower()).replace("`", "'").replace("’", "'").replace("‘", "'")
    return f"{b}|{n}"


def _parse_purchase_date(raw: str) -> tuple[date | None, str]:
    """입고일 문자열 파싱 -> (date | None, 표시용 정규화 문자열)"""
    s = str(raw or "").strip()
    if not s:
        return None, ""
    if s.upper() == "UNKNOWN":
        return None, "UNKNOWN"
    m = re.match(r"^(\d{4})[-./](\d{1,2})[-./](\d{1,2})$", s)
    if not m:
        return None, s
    try:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return d, d.isoformat()
    except ValueError:
        return None, s


def _norm_strength(raw: str) -> str:
    s = str(raw or "").strip().lower().replace(" ", "")
    if not s:
        return "기타"
    if s in ("mild+", "mild-medium", "mild", "light"):
        return "Mild +"
    if s in ("medium+", "medium-full"):
        return "Medium +"
    if s == "medium":
        return "Medium"
    if s in ("full", "full+"):
        return "Full"
    return "기타"


def _infer_type(name: str, size: str) -> str:
    comb = f"{name} {size}".lower()
    explicit_rillo = ("tin", "틴", "cigarillo", "시가릴로", "릴로")
    # 윈스턴 처칠 일반 시가는 시가릴로로 오분류되지 않도록 보호
    if ("윈스턴" in comb or "winston" in comb) and not any(k in comb for k in explicit_rillo):
        return "단품"
    if any(k in comb for k in explicit_rillo + ("coronets", "primeros", "cubanitos", "senoritas", "puritos")):
        return "틴(시가릴로)"
    if any(k in comb for k in ("sampler", "box", "박스")):
        return "박스·샘플러"
    return "단품"


def _price_tier(price: int, item_type: str) -> str:
    if item_type == "틴(시가릴로)":
        return "릴로"
    if item_type == "박스·샘플러":
        return "박스·샘플러"
    if price <= 15000:
        return "저가·입문"
    if price <= 25000:
        return "데일리"
    if price <= 45000:
        return "중상급"
    return "프리미엄"


def _bump_th_ver():
    st.session_state["cigar_th_ver"] = int(st.session_state.get("cigar_th_ver", 0)) + 1


def _bump_exc_ver():
    st.session_state["cigar_exc_ver"] = int(st.session_state.get("cigar_exc_ver", 0)) + 1


def _load_thresholds(force: bool = False) -> dict:
    if "cigar_thresholds" in st.session_state and not force:
        return st.session_state["cigar_thresholds"]

    th = dict(DEFAULT_THRESHOLDS)
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("cigar_thresholds")
            if isinstance(remote, dict):
                for k in th:
                    if k in remote and remote[k] is not None:
                        th[k] = max(0, _safe_int(remote[k], th[k]))
        except Exception:
            pass

    st.session_state["cigar_thresholds"] = th
    if force:
        _bump_th_ver()
    return th


def _save_thresholds(th: dict):
    st.session_state["cigar_thresholds"] = th
    _bump_th_ver()
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("cigar_thresholds", th)
            st.toast("☁️ 재고 부족·악성 기준이 구글 시트에 저장되었습니다.")
        except Exception as e:
            st.error(f"기준 저장 실패: {e}")


def _load_excluded_config(force: bool = False) -> dict:
    if "cigar_aging_excluded" in st.session_state and not force:
        return st.session_state["cigar_aging_excluded"]

    cfg = {"enabled": True, "keys": []}
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("cigar_aging_excluded")
            if isinstance(remote, dict):
                cfg["enabled"] = bool(remote.get("enabled", True))
                raw_keys = remote.get("keys", [])
                if isinstance(raw_keys, list):
                    cfg["keys"] = [str(x) for x in raw_keys if str(x).strip()]
        except Exception:
            pass

    st.session_state["cigar_aging_excluded"] = cfg
    if force:
        _bump_exc_ver()
    return cfg


def _save_excluded_config(cfg: dict, quiet: bool = False):
    st.session_state["cigar_aging_excluded"] = cfg
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("cigar_aging_excluded", cfg)
            if not quiet:
                st.toast("☁️ 숙성/소장용 예외 품목 설정이 저장되었습니다.")
        except Exception as e:
            if not quiet:
                st.error(f"예외 설정 저장 실패: {e}")


def _load_items(force: bool = False) -> list[dict]:
    if "cigar_items" in st.session_state and not force:
        return st.session_state["cigar_items"]

    items = []
    has_meta_cols = None
    if sheet_api.is_configured():
        try:
            bundle = sheet_api.get_cigar_inv_bundle()
            raw_list = bundle.get("items", [])
            has_meta_cols = bundle.get("hasMetaCols")
            for idx, r in enumerate(raw_list):
                b = str(r.get("brand", "")).strip()
                n = str(r.get("name", "")).strip()
                sz = str(r.get("size", "")).strip()
                pr = max(0, _safe_int(r.get("price", 0)))
                qty = max(0, _safe_int(r.get("stock", 0)))
                inc = bool(r.get("isIncoming", False))
                itype = _infer_type(n, sz)
                _, norm_date = _parse_purchase_date(r.get("lastPurchaseDate", ""))
                items.append({
                    "id": idx,
                    "brand": b,
                    "name": n,
                    "strength": _norm_strength(r.get("strength", "")),
                    "size": sz,
                    "price": pr,
                    "qty": qty,
                    "type": itype,
                    "tier": _price_tier(pr, itype),
                    "isIncoming": inc,
                    "lastPurchaseDate": norm_date,
                    "lastPurchaseQty": _safe_opt_int(r.get("lastPurchaseQty")),
                    "source": str(r.get("source", "") or "").strip(),
                    "metaFromDefault": bool(r.get("metaFromDefault", False)),
                })
        except Exception as e:
            st.error(f"서산시가하우스 '전체재고' 시트 조회 실패: {e}")

    st.session_state["cigar_items"] = items
    st.session_state["cigar_has_meta_cols"] = has_meta_cols
    return items


def _push_item_update(
    item: dict,
    new_qty: int,
    new_incoming: bool,
    last_purchase_date=sheet_api._UNSET,
    last_purchase_qty=sheet_api._UNSET,
    source=sheet_api._UNSET,
) -> bool:
    """구글 시트 반영이 성공한 경우에만 메모리 상태를 업데이트 (실패 시 화면 불일치 방지)"""
    if not sheet_api.is_configured():
        st.warning("Secrets 미설정 상태라 시트에 반영되지 않았습니다.")
        return False
    try:
        sheet_api.update_cigar_item(
            brand=item["brand"],
            name=item["name"],
            qty=new_qty,
            is_incoming=new_incoming,
            last_purchase_date=last_purchase_date,
            last_purchase_qty=last_purchase_qty,
            source=source,
        )
        item["qty"] = new_qty
        item["isIncoming"] = new_incoming
        extra_msg = ""
        if last_purchase_date is not sheet_api._UNSET:
            _, norm_d = _parse_purchase_date(last_purchase_date)
            item["lastPurchaseDate"] = norm_d
            item["metaFromDefault"] = False
            if norm_d:
                extra_msg += f" · 입고일 {norm_d}"
        if last_purchase_qty is not sheet_api._UNSET:
            item["lastPurchaseQty"] = _safe_opt_int(last_purchase_qty)
            item["metaFromDefault"] = False
            if item["lastPurchaseQty"] is not None:
                extra_msg += f" · 매입수량 {item['lastPurchaseQty']}개"
        if source is not sheet_api._UNSET:
            item["source"] = str(source or "").strip()
            item["metaFromDefault"] = False
        st.toast(
            f"☁️ '{item['name']}' 시트 반영 완료 "
            f"(수량 {new_qty}개 / {'입고예정' if new_incoming else '실물완료'}{extra_msg})"
        )
        return True
    except Exception as e:
        st.error(f"시트 반영 실패 (변경 취소됨): {e}")
        return False


def _recommend_action(age_days: int | None, qty: int, rem_pct: float | None, grade: str) -> str:
    if grade == "unknown" or age_days is None:
        return "입고일 확인 및 시트 입력 필요"
    if age_days >= 180 and qty >= 5:
        return "할인/번들 프로모션 강력 추천"
    if age_days >= 180 and qty <= 2:
        return "단품 추천/사은품 소진"
    if age_days >= 120 and rem_pct is not None and rem_pct >= 80:
        return "블로그/매장 추천 노출 필요"
    if age_days >= 180:
        return "묶음 할인·단골 집중 추천"
    if age_days >= 120:
        return "매장 추천 진열·소개 노출"
    if grade == "slow":
        return "초기 회전 점검·블로그/매장 노출"
    return "정상 회전"


def _analyze_aging(items: list[dict], th: dict, today_d: date, excluded_keys: set[str]) -> list[dict]:
    """실물 보유 재고(Stock > 0, 입고예정 제외)의 보유 경과일·잔존율·위험 등급 자동 분석"""
    dead_days = max(1, _safe_int(th.get("dead_days", 180), 180))
    dead_min_qty = max(1, _safe_int(th.get("dead_min_qty", 3), 3))
    dead_min_rem_pct = max(1, _safe_int(th.get("dead_min_rem_pct", 50), 50))
    dead_min_value = max(0, _safe_int(th.get("dead_min_value", 150000), 150000))
    long_days = max(1, _safe_int(th.get("long_days", 120), 120))
    slow_days = max(1, _safe_int(th.get("slow_days", 60), 60))
    slow_min_rem_pct = max(1, _safe_int(th.get("slow_min_rem_pct", 80), 80))

    results = []
    for x in items:
        if x["isIncoming"] or x["qty"] <= 0:
            continue

        key = _norm_key(x["brand"], x["name"])
        is_exempt = key in excluded_keys

        parsed_d, norm_d_str = _parse_purchase_date(x.get("lastPurchaseDate", ""))
        age_days = max(0, (today_d - parsed_d).days) if parsed_d is not None else None
        p_qty = _safe_opt_int(x.get("lastPurchaseQty"))
        rem_pct = round((x["qty"] / p_qty) * 100.0, 1) if (p_qty is not None and p_qty > 0) else None
        tied_val = x["qty"] * x["price"]

        if age_days is None:
            grade = "unknown"
        elif age_days >= dead_days:
            if (
                x["qty"] >= dead_min_qty
                or (rem_pct is not None and rem_pct >= dead_min_rem_pct)
                or tied_val >= dead_min_value
            ):
                grade = "dead"
            else:
                grade = "long"
        elif age_days >= long_days:
            grade = "long"
        elif age_days >= slow_days and (rem_pct is not None and rem_pct >= slow_min_rem_pct):
            grade = "slow"
        else:
            grade = "normal"

        action = _recommend_action(age_days, x["qty"], rem_pct, grade)

        results.append({
            "item": x,
            "key": key,
            "isExempt": is_exempt,
            "grade": grade,
            "gradeLabel": GRADE_LABELS[grade],
            "brand": x["brand"],
            "name": x["name"],
            "purchaseDate": norm_d_str if norm_d_str else "미입력",
            "ageDays": age_days,
            "qty": x["qty"],
            "purchaseQty": p_qty,
            "remPct": rem_pct,
            "tiedValue": tied_val,
            "source": x.get("source", "") or "-",
            "action": action,
        })

    return results


def _diagnose_lines(items: list[dict], th: dict) -> list[dict]:
    """각 핵심 라인(저가/데일리/중상급/프리미엄/릴로/마일드/미디엄/풀바디)별 실물 및 입고예정 진단"""
    phys = [x for x in items if not x["isIncoming"] and x["qty"] > 0]
    inc = [x for x in items if x["isIncoming"]]

    phys_singles = [x for x in phys if x["type"] == "단품"]
    inc_singles = [x for x in inc if x["type"] == "단품"]
    total_single_qty = sum(x["qty"] for x in phys_singles) or 1

    def _pack(key: str, label: str, group: str, p_list: list[dict], i_list: list[dict], show_share: bool = False):
        p_qty = sum(x["qty"] for x in p_list)
        p_sku = len(p_list)
        i_qty = sum(x["qty"] for x in i_list)
        i_sku = len(i_list)
        target = max(1, _safe_int(th.get(key, 10), 10))
        share_pct = round((p_qty / total_single_qty) * 100, 1) if show_share else None

        if p_qty < target:
            level = "danger"   # 부족
        elif p_qty <= int(target * 1.3):
            level = "warn"     # 주의(기준 근접)
        else:
            level = "ok"       # 충분

        return {
            "key": key,
            "label": label,
            "group": group,
            "physQty": p_qty,
            "physSku": p_sku,
            "incQty": i_qty,
            "incSku": i_sku,
            "target": target,
            "gap": max(0, target - p_qty),
            "sharePct": share_pct,
            "level": level,
        }

    return [
        _pack(
            "low_price", "저가·입문 라인 (~1.5만)", "가격대",
            [x for x in phys_singles if x["price"] <= 15000],
            [x for x in inc_singles if x["price"] <= 15000],
        ),
        _pack(
            "daily_price", "데일리 라인 (1.6~2.5만)", "가격대",
            [x for x in phys_singles if 15000 < x["price"] <= 25000],
            [x for x in inc_singles if 15000 < x["price"] <= 25000],
        ),
        _pack(
            "mid_price", "중상급 라인 (2.6~4.5만)", "가격대",
            [x for x in phys_singles if 25000 < x["price"] <= 45000],
            [x for x in inc_singles if 25000 < x["price"] <= 45000],
        ),
        _pack(
            "premium_price", "프리미엄 라인 (4.6만+)", "가격대",
            [x for x in phys_singles if x["price"] > 45000],
            [x for x in inc_singles if x["price"] > 45000],
        ),
        _pack(
            "cigarillo", "릴로 라인 (시가릴로·틴)", "유형",
            [x for x in phys if x["type"] == "틴(시가릴로)"],
            [x for x in inc if x["type"] == "틴(시가릴로)"],
        ),
        _pack(
            "mild", "마일드 라인 (Mild / Mild+)", "바디감",
            [x for x in phys_singles if x["strength"] == "Mild +"],
            [x for x in inc_singles if x["strength"] == "Mild +"],
            show_share=True,
        ),
        _pack(
            "medium", "미디엄 라인 (Medium)", "바디감",
            [x for x in phys_singles if x["strength"] == "Medium"],
            [x for x in inc_singles if x["strength"] == "Medium"],
            show_share=True,
        ),
        _pack(
            "full", "풀바디 라인 (Medium+ / Full)", "바디감",
            [x for x in phys_singles if x["strength"] in ("Medium +", "Full")],
            [x for x in inc_singles if x["strength"] in ("Medium +", "Full")],
            show_share=True,
        ),
    ]


def _render_item_row(item: dict, key_prefix: str, today_d: date, show_meta_edit: bool = False):
    with st.container(border=True):
        cols = st.columns([3.4, 1.2, 1.5, 1.5, 1.2]) if show_meta_edit else st.columns([3.5, 1.3, 1.6, 1.5, 1.3])
        c1, c2, c3, c4, c5 = cols

        badge = "🔴 입고예정" if item["isIncoming"] else ("⚠️ 품절임박" if item["qty"] == 1 else ("⚫ 품절" if item["qty"] == 0 else "🟢 실물보유"))
        c1.markdown(f"**[{item['brand']}]** {item['name']} &nbsp; `{badge}`")

        parsed_d, norm_d = _parse_purchase_date(item.get("lastPurchaseDate", ""))
        meta_bits = []
        if parsed_d is not None:
            age_d = max(0, (today_d - parsed_d).days)
            meta_bits.append(f"입고 {norm_d}({age_d}일)")
        elif norm_d == "UNKNOWN":
            meta_bits.append("입고일 미입력(과거)")
        if item.get("lastPurchaseQty"):
            meta_bits.append(f"매입 {item['lastPurchaseQty']}개")
        if item.get("source"):
            meta_bits.append(item["source"])
        meta_str = f" · {' · '.join(meta_bits)}" if meta_bits else ""
        c1.caption(f"{item['tier']} · {item['strength']} · {item['size'] or '-'} · 단가 {item['price']:,}원{meta_str}")

        c2.markdown(f"**{item['qty'] * item['price']:,}원**")
        c2.caption("재고가치")

        b_m, b_q, b_p = c3.columns([1, 1.3, 1])
        if b_m.button("➖", key=f"{key_prefix}_m_{item['id']}", use_container_width=True):
            if _push_item_update(item, max(0, item["qty"] - 1), item["isIncoming"]):
                st.rerun()
        b_q.markdown(f"<div style='text-align:center;font-weight:700;padding-top:6px'>{item['qty']}개</div>", unsafe_allow_html=True)
        if b_p.button("➕", key=f"{key_prefix}_p_{item['id']}", use_container_width=True):
            if _push_item_update(item, item["qty"] + 1, item["isIncoming"]):
                st.rerun()

        toggle_lbl = "✅ 실물입고 완료" if item["isIncoming"] else "🔴 입고예정 표시"
        if c4.button(toggle_lbl, key=f"{key_prefix}_inc_{item['id']}", use_container_width=True):
            if item["isIncoming"]:
                # 입고예정 -> 실물입고 완료 시 최근입고일=오늘, 최근매입수량=입고수량 자동 기록
                ok = _push_item_update(
                    item,
                    item["qty"],
                    False,
                    last_purchase_date=today_d.isoformat(),
                    last_purchase_qty=item["qty"] if item["qty"] > 0 else None,
                )
            else:
                ok = _push_item_update(item, item["qty"], True)
            if ok:
                st.rerun()

        if show_meta_edit:
            with c5.popover("📝 매입정보", use_container_width=True):
                st.caption(f"**[{item['brand']}] {item['name']}**")
                with st.form(f"{key_prefix}_meta_form_{item['id']}"):
                    cur_d = item.get("lastPurchaseDate", "")
                    in_date = st.text_input(
                        "최근입고일 (YYYY-MM-DD 또는 UNKNOWN)",
                        value=cur_d,
                        placeholder="예: 2026-12-15",
                        key=f"{key_prefix}_md_{item['id']}",
                    )
                    cur_q = "" if item.get("lastPurchaseQty") is None else str(item["lastPurchaseQty"])
                    in_qty = st.text_input(
                        "최근매입수량 (미기재 시 빈칸)",
                        value=cur_q,
                        placeholder="예: 10",
                        key=f"{key_prefix}_mq_{item['id']}",
                    )
                    in_src = st.text_input(
                        "매입처",
                        value=item.get("source", ""),
                        placeholder="예: Cigar Page",
                        key=f"{key_prefix}_ms_{item['id']}",
                    )
                    if st.form_submit_button("💾 시트 저장", type="primary", use_container_width=True):
                        d_clean = in_date.strip()
                        parsed_chk, norm_chk = _parse_purchase_date(d_clean)
                        if d_clean and d_clean.upper() != "UNKNOWN" and parsed_chk is None:
                            st.error("날짜 형식이 올바르지 않습니다. YYYY-MM-DD 또는 UNKNOWN으로 입력해 주세요.")
                        else:
                            q_val = _safe_opt_int(in_qty)
                            if _push_item_update(
                                item,
                                item["qty"],
                                item["isIncoming"],
                                last_purchase_date=norm_chk,
                                last_purchase_qty=q_val,
                                source=in_src.strip(),
                            ):
                                st.rerun()
        else:
            c5.write(f"단가: {item['price']:,}원")


def render():
    today_d = _today_kst()
    items = _load_items()
    th = _load_thresholds()
    exc_cfg = _load_excluded_config()
    th_ver = int(st.session_state.get("cigar_th_ver", 0))
    exc_ver = int(st.session_state.get("cigar_exc_ver", 0))
    has_meta_cols = st.session_state.get("cigar_has_meta_cols")

    h1, h2, h3 = st.columns([5.2, 1.4, 1.4])
    with h1:
        st.subheader("🚬 서산시가하우스 재고 경보 & 관리")
    with h2:
        with st.popover("⚙️ 부족 기준", use_container_width=True):
            with st.form(f"cigar_th_form_{th_ver}"):
                st.markdown("**📦 라인별 최소 보유 기준**")
                new_th = {}
                for k, lbl, _ in LINE_META:
                    new_th[k] = st.number_input(
                        lbl,
                        min_value=1,
                        max_value=200,
                        value=int(th.get(k, DEFAULT_THRESHOLDS[k])),
                        key=f"th_{k}_{th_ver}",
                    )
                st.divider()
                st.markdown("**🐢 악성·장기 체류 판정 기준**")
                new_th["dead_days"] = st.number_input("🔴 악성 기준 경과일 (일 이상)", 30, 1000, int(th.get("dead_days", 180)), 10, key=f"th_dead_days_{th_ver}")
                new_th["dead_min_qty"] = st.number_input("🔴 악성 최소 수량 (개 이상)", 1, 100, int(th.get("dead_min_qty", 3)), 1, key=f"th_dead_min_qty_{th_ver}")
                new_th["dead_min_rem_pct"] = st.number_input("🔴 악성 최소 잔존율 (% 이상)", 10, 100, int(th.get("dead_min_rem_pct", 50)), 5, key=f"th_dead_min_rem_pct_{th_ver}")
                new_th["dead_min_value"] = st.number_input("🔴 악성 최소 체류 금액 (원 이상)", 0, 5000000, int(th.get("dead_min_value", 150000)), 10000, key=f"th_dead_min_value_{th_ver}")
                new_th["long_days"] = st.number_input("🟠 장기 체류 주의 경과일 (일 이상)", 30, 1000, int(th.get("long_days", 120)), 10, key=f"th_long_days_{th_ver}")
                new_th["slow_days"] = st.number_input("🟡 초기 부진 감지 경과일 (일 이상)", 14, 365, int(th.get("slow_days", 60)), 5, key=f"th_slow_days_{th_ver}")
                new_th["slow_min_rem_pct"] = st.number_input("🟡 초기 부진 최소 잔존율 (% 이상)", 10, 100, int(th.get("slow_min_rem_pct", 80)), 5, key=f"th_slow_min_rem_pct_{th_ver}")
                if st.form_submit_button("기준 저장", type="primary", use_container_width=True):
                    _save_thresholds(new_th)
                    st.rerun()
    with h3:
        if st.button("🔄 새로고침", key="cigar_refresh", use_container_width=True):
            _load_items(force=True)
            _load_thresholds(force=True)
            _load_excluded_config(force=True)
            st.rerun()

    if not items:
        st.info("표시할 재고 데이터가 없습니다. 상단 [🔄 새로고침]을 누르거나 구글 시트 연결을 확인해 주세요.")
        return

    # Apps Script 구버전 감지 또는 초기 매입 메타 시트 일괄 반영 안내
    default_meta_cnt = sum(1 for x in items if x.get("metaFromDefault"))
    if has_meta_cols is None and sheet_api.is_configured():
        st.warning(
            "⚙️ **악성·장기 체류 재고 분석을 위해 Google Apps Script 업데이트가 필요합니다.** "
            "최신 코드를 Apps Script에 붙여넣고 **[배포 → 배포 관리 → 새 버전 배포]** 후 **[🔄 새로고침]**을 눌러 주세요."
        )
    elif (has_meta_cols is False or default_meta_cnt > 0) and sheet_api.is_configured():
        with st.container(border=True):
            sc1, sc2 = st.columns([4.5, 2.0])
            sc1.markdown(
                f"📥 **초기 매입일·매입수량·매입처 기본값 적용 중** "
                f"(`전체재고` 시트 미반영 {default_meta_cnt}종) — 원클릭으로 시트에 3개 컬럼(`최근입고일`·`최근매입수량`·`매입처`)을 생성하고 일괄 반영할 수 있습니다."
            )
            if sc2.button("☁️ 시트에 일괄 반영 (원클릭)", type="primary", key="seed_cigar_meta_btn", use_container_width=True):
                try:
                    res = sheet_api.seed_cigar_meta(overwrite=False)
                    st.toast(f"☁️ 시트 일괄 반영 완료! (매칭 {res.get('matchedCount', 0)}종 · 업데이트 {res.get('updatedCount', 0)}종)")
                    _load_items(force=True)
                    st.rerun()
                except Exception as e:
                    st.error(f"시트 일괄 반영 실패: {e}")

    in_stock = [x for x in items if not x["isIncoming"] and x["qty"] > 0]
    incoming = [x for x in items if x["isIncoming"]]
    urgent_one = [x for x in items if not x["isIncoming"] and x["qty"] == 1]

    # 악성/장기 체류 분석 실행
    active_excluded_keys = set(exc_cfg["keys"]) if exc_cfg.get("enabled", True) else set()
    aging_all = _analyze_aging(items, th, today_d, active_excluded_keys)
    aging_active = [r for r in aging_all if not r["isExempt"]]

    dead_rows = [r for r in aging_active if r["grade"] == "dead"]
    long_rows = [r for r in aging_active if r["grade"] == "long"]
    slow_rows = [r for r in aging_active if r["grade"] == "slow"]
    unknown_rows = [r for r in aging_active if r["grade"] == "unknown"]
    dead_and_long = dead_rows + long_rows

    dead_val = sum(r["tiedValue"] for r in dead_rows)
    long_val = sum(r["tiedValue"] for r in long_rows)
    slow_val = sum(r["tiedValue"] for r in slow_rows)
    dead_long_val = dead_val + long_val

    # 1. 상단 5개 핵심 KPI 카드
    total_phys_qty = sum(x["qty"] for x in in_stock)
    total_phys_val = sum(x["qty"] * x["price"] for x in in_stock)
    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("실물 보유", f"{total_phys_qty:,}개", f"{len(in_stock)}종")
    k2.metric("실물 재고 가치", f"₩{total_phys_val:,}")
    k3.metric("입고 예정 (빨간 셀)", f"{sum(x['qty'] for x in incoming):,}개", f"{len(incoming)}종 대기")
    k4.metric("1개비 품절 임박", f"{len(urgent_one)}종")
    k5.metric(
        "🐢 악성·장기 체류",
        f"{len(dead_and_long)}종",
        f"₩{dead_long_val:,} 묶임" if dead_and_long else "양호",
        delta_color="inverse" if dead_and_long else "normal",
    )

    # ==================== 2. 핵심 체크 메시지 보드 (메인) ====================
    diag = _diagnose_lines(items, th)
    danger_lines = [d for d in diag if d["level"] == "danger"]
    warn_lines = [d for d in diag if d["level"] == "warn"]
    ok_lines = [d for d in diag if d["level"] == "ok"]

    with st.container(border=True):
        st.markdown("#### 🚨 지금 체크할 재고 메시지")

        if not danger_lines and not warn_lines:
            st.success("✅ **모든 라인(저가·데일리·중상급·프리미엄·릴로·마일드·미디엄·풀바디)의 실물 재고가 기준 이상 확보되어 있습니다.**")
        else:
            for d in danger_lines:
                inc_txt = f" · 🔵 입고예정 +{d['incQty']}개 대기" if d["incQty"] > 0 else " · 입고예정 없음"
                share_txt = f" (단품 비중 {d['sharePct']}%)" if d["sharePct"] is not None else ""
                st.error(
                    f"🚨 **{d['label']} 부족** — 현재 실물 **{d['physQty']}개** ({d['physSku']}종){share_txt} "
                    f"/ 기준 {d['target']}개 대비 **{d['gap']}개 부족**{inc_txt}"
                )

            for d in warn_lines:
                inc_txt = f" · 🔵 입고예정 +{d['incQty']}개" if d["incQty"] > 0 else ""
                share_txt = f" (단품 비중 {d['sharePct']}%)" if d["sharePct"] is not None else ""
                st.warning(
                    f"⚠️ **{d['label']} 여유 부족** — 현재 실물 **{d['physQty']}개** ({d['physSku']}종){share_txt} "
                    f"/ 기준({d['target']}개) 근접{inc_txt}"
                )

        if urgent_one:
            brand_cnt = {}
            for x in urgent_one:
                brand_cnt[x["brand"]] = brand_cnt.get(x["brand"], 0) + 1
            top_b = ", ".join(f"{b}({c}종)" for b, c in sorted(brand_cnt.items(), key=lambda kv: -kv[1])[:4])
            st.info(f"🔥 **1개비 품절 임박 {len(urgent_one)}종** — 주요 브랜드: {top_b}")

        # 🐢 악성·장기 체류 경고 배너 (초록/파란 배너 아래 배치)
        if dead_rows:
            dead_qty_tot = sum(r["qty"] for r in dead_rows)
            top_promo = sorted(dead_rows, key=lambda r: (-(r["tiedValue"]), -(r["ageDays"] or 0)))[:3]
            top_parts = []
            for r in top_promo:
                q_str = f"{r['qty']}개/{r['purchaseQty']}개" if r["purchaseQty"] else f"{r['qty']}개"
                top_parts.append(f"{r['brand']} {r['name']}({r['ageDays']}일·{q_str})")
            st.error(
                f"🐢 **악성 재고 {len(dead_rows)}종(총 {dead_qty_tot}개 · ₩{dead_val:,}원 묶임)** — "
                f"최우선 프로모션 추천: {', '.join(top_parts)}"
            )

        if long_rows or slow_rows:
            sub_msgs = []
            if long_rows:
                long_qty_tot = sum(r["qty"] for r in long_rows)
                sub_msgs.append(f"🟠 장기 체류 주의 **{len(long_rows)}종**({long_qty_tot}개 · ₩{long_val:,}원)")
            if slow_rows:
                sub_msgs.append(f"🟡 초기 부진 감지 **{len(slow_rows)}종**(₩{slow_val:,}원)")
            st.warning("🐢 " + " · ".join(sub_msgs) + " — 아래 **[🐢 악성·장기 체류 재고 분석]**에서 추천 액션을 확인하세요.")

        if unknown_rows:
            unk_names = ", ".join(f"{r['brand']} {r['name']}" for r in unknown_rows[:3])
            st.caption(f"❓ 입고일 미입력(과거 매입) {len(unknown_rows)}종: {unk_names}")

        if ok_lines:
            ok_summary = " · ".join(f"{d['label'].split(' ')[0]}({d['physQty']}개)" for d in ok_lines)
            st.caption(f"🟢 기준 충족(정상): {ok_summary}")

    # ==================== 3. 🐢 악성·장기 체류 재고 분석 Expander ====================
    alert_total_cnt = len(dead_and_long)
    with st.expander(
        f"🐢 악성·장기 체류 재고 분석 ({alert_total_cnt}종 · 묶인 금액 ₩{dead_long_val:,}원)",
        expanded=False,
    ):
        tied_share_pct = (dead_long_val / total_phys_val * 100.0) if total_phys_val > 0 else 0.0
        st.markdown(
            f"💰 **장기 체류 재고로 묶인 자금 비중:** 전체 실물 재고 `₩{total_phys_val:,}원` 중 "
            f"**`₩{dead_long_val:,}원 ({tied_share_pct:.1f}%)`** "
            f"(🔴 악성 {len(dead_rows)}종 `₩{dead_val:,}원` · 🟠 장기 {len(long_rows)}종 `₩{long_val:,}원` · "
            f"🟡 초기 부진 {len(slow_rows)}종 `₩{slow_val:,}원` · ❓ 날짜 미입력 {len(unknown_rows)}종)"
        )

        # 숙성/소장용 예외 품목 제외 컨트롤
        all_phys_options = sorted(
            [(r["key"], f"{r['brand']} | {r['name']}") for r in aging_all],
            key=lambda kv: kv[1].lower(),
        )
        opt_keys = [k for k, _ in all_phys_options]
        opt_lbl_map = dict(all_phys_options)
        valid_default_keys = [k for k in exc_cfg.get("keys", []) if k in opt_lbl_map]

        ec1, ec2 = st.columns([1.8, 4.2])
        new_exc_on = ec1.checkbox(
            "숙성/소장용 예외 품목 제외",
            value=bool(exc_cfg.get("enabled", True)),
            key=f"aging_exc_on_{exc_ver}",
            help="체크 시 선택한 고가 숙성/컬렉션 품목을 악성·장기 체류 경보 및 묶인 금액 집계에서 제외합니다.",
        )
        new_exc_keys = ec2.multiselect(
            "예외 품목 선택 (예: Cohiba Siglo VI 등 숙성/소장용)",
            options=opt_keys,
            default=valid_default_keys,
            format_func=lambda k: opt_lbl_map.get(k, k),
            placeholder="숙성/소장용으로 악성 경보에서 제외할 품목 선택...",
            label_visibility="collapsed",
            key=f"aging_exc_sel_{exc_ver}",
        )
        if (new_exc_on != bool(exc_cfg.get("enabled", True))) or (set(new_exc_keys) != set(valid_default_keys)):
            _save_excluded_config({"enabled": new_exc_on, "keys": new_exc_keys})
            st.rerun()

        # 등급 필터 & 정렬 기준
        af1, af2 = st.columns([3.5, 2.0])
        grade_filter = af1.radio(
            "등급 필터",
            ["전체 (악성·장기·부진)", "🔴 악성", "🟠 장기 체류", "🟡 초기 부진", "❓ 날짜 미입력", "🟢 정상 포함 전체"],
            horizontal=True,
            key="aging_grade_filter",
        )
        sort_by = af2.selectbox(
            "정렬 기준",
            ["경과일 오래된 순", "묶인 금액 큰 순", "잔존율 높은 순"],
            key="aging_sort_by",
        )

        if grade_filter == "전체 (악성·장기·부진)":
            shown_rows = [r for r in aging_active if r["grade"] in ("dead", "long", "slow")]
        elif grade_filter == "🔴 악성":
            shown_rows = [r for r in aging_active if r["grade"] == "dead"]
        elif grade_filter == "🟠 장기 체류":
            shown_rows = [r for r in aging_active if r["grade"] == "long"]
        elif grade_filter == "🟡 초기 부진":
            shown_rows = [r for r in aging_active if r["grade"] == "slow"]
        elif grade_filter == "❓ 날짜 미입력":
            shown_rows = [r for r in aging_active if r["grade"] == "unknown"]
        else:
            shown_rows = list(aging_active)

        if sort_by == "경과일 오래된 순":
            shown_rows.sort(key=lambda r: (r["ageDays"] is None, -(r["ageDays"] or -1), -(r["tiedValue"])))
        elif sort_by == "묶인 금액 큰 순":
            shown_rows.sort(key=lambda r: (-(r["tiedValue"]), -(r["ageDays"] or -1)))
        else:
            shown_rows.sort(key=lambda r: (r["remPct"] is None, -(r["remPct"] or -1), -(r["ageDays"] or -1)))

        if not shown_rows:
            st.success("해당 조건에 해당하는 체류 재고가 없습니다.")
        else:
            tbl_rows = []
            for r in shown_rows:
                if r["remPct"] is not None:
                    qty_disp = f"{r['qty']}개/{r['purchaseQty']}개 ({r['remPct']:.0f}%)"
                else:
                    qty_disp = f"{r['qty']}개 (-)"
                age_disp = f"{r['ageDays']}일" if r["ageDays"] is not None else "날짜 미입력"
                date_disp = "날짜 미입력(과거)" if r["purchaseDate"] in ("UNKNOWN", "미입력") else r["purchaseDate"]
                tbl_rows.append({
                    "등급": r["gradeLabel"],
                    "브랜드": r["brand"],
                    "품목명": r["name"],
                    "최근입고일": date_disp,
                    "경과일": age_disp,
                    "현재재고(잔존율)": qty_disp,
                    "묶인 금액": f"₩{r['tiedValue']:,}",
                    "매입처": r["source"],
                    "추천 액션": r["action"],
                })
            st.dataframe(pd.DataFrame(tbl_rows), use_container_width=True, hide_index=True)

        # 날짜 미입력(과거 매입) 품목 별도 확인 및 즉시 수정 영역
        if unknown_rows:
            st.divider()
            st.markdown(f"**❓ 날짜 미입력(과거 매입) 별도 확인 ({len(unknown_rows)}종)**")
            for r in unknown_rows:
                _render_item_row(r["item"], "unk", today_d, show_meta_edit=True)

    # 빠른 액션 접힘 1: 입고 예정 도착 처리 (도착 시 최근입고일=오늘 & 최근매입수량 자동 기록)
    if incoming:
        with st.expander(f"🔴 입고 예정 도착 대기 ({len(incoming)}종 · 총 {sum(x['qty'] for x in incoming)}개) — 도착 시 원클릭 완료", expanded=False):
            st.caption("✅ [실물입고 완료] 클릭 시 해당 품목의 `최근입고일`이 오늘 날짜로, `최근매입수량`이 입고 수량으로 구글 시트에 자동 기록됩니다.")
            for item in incoming:
                _render_item_row(item, "inc", today_d, show_meta_edit=False)

    # 빠른 액션 접힘 2: 1개비 품절 임박 품목만 보기
    if urgent_one:
        with st.expander(f"🔥 1개비 품절 임박 품목만 보기 ({len(urgent_one)}종)", expanded=False):
            for item in sorted(urgent_one, key=lambda x: (x["brand"], x["name"])):
                _render_item_row(item, "urg", today_d, show_meta_edit=False)

    # 라인별 상세 현황 표 (접힘)
    with st.expander("📋 라인별 실물·입고예정 수치 표 보기", expanded=False):
        status_map = {"danger": "🚨 부족", "warn": "⚠️ 주의", "ok": "🟢 정상"}
        df_line = pd.DataFrame([
            {
                "상태": status_map[d["level"]],
                "구분": d["group"],
                "라인": d["label"],
                "실물 수량": d["physQty"],
                "실물 종수": d["physSku"],
                "최소 기준": d["target"],
                "입고 예정": d["incQty"],
            }
            for d in diag
        ])
        st.dataframe(df_line, use_container_width=True, hide_index=True)

    # ==================== 4. 전체 재고 목록 (기본 접힘 + 매입일/매입처 직접 수정) ====================
    with st.expander(f"📦 전체 재고 목록 열기 · 검색 및 수량·매입정보 수정 (총 {len(items)}종 / 실물 {total_phys_qty:,}개)", expanded=False):
        f1, f2, f3, f4 = st.columns([2, 1.5, 1.5, 2])
        mode = f1.selectbox(
            "재고 보기 모드",
            ["실물 재고만 (입고예정 제외)", "입고 예정 포함 전체", "입고 예정 품목만", "품절·임박 (1개 이하)"],
            key="cigar_mode",
        )
        brands = ["전체 브랜드"] + sorted(list({x["brand"] for x in items if x["brand"]}))
        sel_brand = f2.selectbox("브랜드", brands, key="cigar_brand")
        sel_line = f3.selectbox(
            "라인 필터",
            ["전체 라인", "저가·입문", "데일리", "중상급", "프리미엄", "릴로", "마일드(Mild+)", "미디엄(Medium)", "풀바디(Medium+/Full)"],
            key="cigar_line_filter",
        )
        search_q = f4.text_input("품목명 검색", placeholder="예: 다비도프, 처칠...", key="cigar_search").strip().lower()

        filtered = []
        for x in items:
            if mode == "실물 재고만 (입고예정 제외)" and (x["isIncoming"] or x["qty"] <= 0):
                continue
            if mode == "입고 예정 품목만" and not x["isIncoming"]:
                continue
            if mode == "품절·임박 (1개 이하)" and (x["isIncoming"] or x["qty"] > 1):
                continue
            if sel_brand != "전체 브랜드" and x["brand"] != sel_brand:
                continue
            if sel_line in ("저가·입문", "데일리", "중상급", "프리미엄", "릴로") and x["tier"] != sel_line:
                continue
            if sel_line == "마일드(Mild+)" and not (x["type"] == "단품" and x["strength"] == "Mild +"):
                continue
            if sel_line == "미디엄(Medium)" and not (x["type"] == "단품" and x["strength"] == "Medium"):
                continue
            if sel_line == "풀바디(Medium+/Full)" and not (x["type"] == "단품" and x["strength"] in ("Medium +", "Full")):
                continue
            if search_q and (search_q not in x["brand"].lower() and search_q not in x["name"].lower()):
                continue
            filtered.append(x)

        st.caption(f"검색 결과: **{len(filtered)}종** · 수량 `-`/`+`, 입고 상태, `📝 매입정보`(최근입고일·매입수량·매입처) 수정 시 구글 시트 `전체재고` 탭에 즉시 반영됩니다.")
        for item in filtered:
            _render_item_row(item, "all", today_d, show_meta_edit=True)

    # ==================== 5. 브랜드별 요약 차트 (접힘) ====================
    with st.expander("📊 브랜드별 실물 재고 가치 요약", expanded=False):
        if in_stock:
            df_b = pd.DataFrame([
                {"브랜드": x["brand"], "수량": x["qty"], "재고가치": x["qty"] * x["price"]}
                for x in in_stock
            ]).groupby("브랜드", as_index=False).sum().sort_values("재고가치", ascending=False)
            st.bar_chart(df_b.set_index("브랜드")["재고가치"])
            st.dataframe(df_b, use_container_width=True, hide_index=True)
