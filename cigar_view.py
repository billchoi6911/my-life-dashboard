import difflib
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
            remote = sheet_api.get_kv("cigar_thresholds", force=force)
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
            remote = sheet_api.get_kv("cigar_aging_excluded", force=force)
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
            bundle = sheet_api.get_cigar_inv_bundle(force=force)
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




# ==============================================================================
# 한글 약칭 -> 영문 재고명 매칭 & 텍스트 매출 파서 (POS)
# ==============================================================================
KO_EN_DICT = [
    # 브랜드
    ("알렉브래들리", "alec bradley"), ("알렉브레들리", "alec bradley"), ("알렉", "alec bradley"),
    ("아투로푸엔테", "arturo fuente"), ("아르투로푸엔테", "arturo fuente"), ("아투로", "arturo fuente"),
    ("푸엔테", "arturo fuente"), ("푸엔떼", "arturo fuente"),
    ("다비도프", "davidoff"), ("다비도브", "davidoff"),
    ("리가프리바다", "liga privada"), ("리가 프리바다", "liga privada"), ("리가", "liga privada"),
    ("올리바", "oliva"), ("올리브", "oliva"),
    ("로키파텔", "rocky patel"), ("로키 파텔", "rocky patel"), ("로키", "rocky patel"),
    ("코히바", "cohiba"), ("코이바", "cohiba"),
    ("몬테크리스토", "montecristo"), ("몬테", "montecristo"),
    ("파드론", "padron"), ("패드론", "padron"),
    ("플라센시아", "plasencia"), ("플라센샤", "plasencia"),
    ("쿠사노", "cusano"),
    ("크라운드헤즈", "crowned heads"), ("크라운드", "crowned heads"),
    ("까리요", "e.p. carrillo"), ("카리요", "e.p. carrillo"), ("카릴로", "e.p. carrillo"), ("epc", "e.p. carrillo"),
    ("파운데이션", "foundation"),
    ("갓오브파이어", "god of fire"), ("갓옵파", "god of fire"),
    ("업만", "h. upmann"), ("어프만", "h. upmann"),
    ("일루지오네", "illusione"), ("일루시오네", "illusione"),
    ("호야", "joya de nicaragua"), ("조야", "joya de nicaragua"),
    ("라오로라", "la aurora"), ("오로라", "la aurora"),
    ("라팔리나", "la palina"), ("팔리나", "la palina"),
    ("트리니다드", "trinidad"),
    ("워프드", "warped"), ("와프드", "warped"),
    ("애쉬튼", "ashton"), ("애슈턴", "ashton"),
    ("에이징룸", "aging room"), ("에이징 룸", "aging room"),
    ("페르난데즈", "aj fernandez"), ("에이제이", "aj fernandez"),
    ("드류에스테이트", "drew estate"), ("드류", "drew estate"),
    ("던바튼", "dunbarton"),
    ("페리오테고", "ferio tego"),
    ("다이아몬드크라운", "diamond crown"),
    ("너브", "nub"), ("넙", "nub"),
    # 라인 & 제품명
    ("프로젝트", "project"),
    ("쿠바니토스", "cubanitos"), ("쿠바니토", "cubanitos"),
    ("프리메로스", "primeros"), ("프리메로", "primeros"),
    ("코로네츠", "coronets"), ("코로넷", "coronets"),
    ("세뇨리타스", "senoritas"), ("세뇨리타", "senoritas"),
    ("헤밍웨이", "hemingway"),
    ("윈스턴처칠", "winston churchill"), ("윈스턴", "winston"), ("처칠", "churchill"),
    ("시글로", "siglo"), ("시글로6", "siglo vi"),
    ("랫질라", "ratzilla"), ("라질라", "ratzilla"),
    ("플라잉피그", "feral flying pig"), ("페럴", "feral flying pig"), ("피그", "flying pig"),
    ("타버나클", "tabernacle"), ("태버내클", "tabernacle"),
    ("멜라니오", "melanio"), ("멜라뇨", "melanio"),
    ("세리에", "serie"), ("시리즈", "serie"),
    ("블랙마켓", "black market"),
    ("시그니처", "signature"), ("시그너처", "signature"),
    ("클래식", "classic"),
    ("아니버사리오", "aniversario"), ("애니버서리", "anniversary"), ("에니버서리", "anniversary"),
    ("에스쿠리오", "escurio"), ("도미니칸", "dominican"),
    ("브로드웨이", "broadway"), ("밀디아스", "mil dias"),
    ("엔코르", "encore"), ("앙코르", "encore"), ("플레지", "pledge"),
    ("디아데글로리아", "dias de gloria"), ("비바라비다", "viva la vida"),
    ("알마푸에르테", "alma fuerte"), ("코세차", "cosecha"),
    ("데케이드", "decade"), ("그랜드리저브", "grand reserve"), ("선그로운", "sun grown"),
    ("넘버6", "number 6"), ("넘버식스", "number 6"), ("넘버9", "no 9"), ("넘버나인", "no 9"),
    ("티52", "t52"), ("골디", "goldie"), ("스네이크", "snake"), ("인텐소", "intenso"),
    ("스페셜", "special"), ("리저브", "reserve"), ("유니코", "unico"), ("카인", "cain"),
    ("칼리토", "carlito"), ("시저", "caeser"), ("율리우스", "julius"), ("소서러", "sorcerer"),
    ("프레페리도스", "preferidos"), ("디아만테", "diamante"), ("임페리얼", "imperial"),
    ("엣지", "edge"), ("에지", "edge"), ("타비쿠사", "tavicusa"),
    # 래퍼 / 비톨라 / 유형
    ("마두로", "maduro"), ("마듀로", "maduro"),
    ("내츄럴", "natural"), ("내추럴", "natural"), ("네추럴", "natural"), ("네츄럴", "natural"),
    ("코네티컷", "connecticut"), ("커네티컷", "connecticut"),
    ("하바노", "habano"), ("아바노", "habano"),
    ("코로호", "corojo"), ("카메룬", "cameroon"), ("에콰도르", "ecuador"),
    ("브로드리프", "broadleaf"),
    ("더블코로나", "double corona"), ("더블토로", "double toro"), ("더블로부스토", "double robusto"),
    ("코로나도블레", "corona doble"),
    ("토로", "toro"), ("로부스토", "robusto"), ("로버스트", "robusto"), ("로부스트", "robusto"),
    ("코로나", "corona"), ("벨리코소", "belicoso"), ("토르페도", "torpedo"), ("토페도", "torpedo"),
    ("퍼펙토", "perfecto"), ("튜보", "tubo"), ("튜브", "tubo"), ("식스티", "sixty"),
    ("디아데마", "diadema"), ("에드문도", "edmundo"), ("서블라임", "sublime"),
    ("에피큐어", "epicure"), ("그란", "gran"),
    ("시가릴로", "tin"), ("릴로", "tin"), ("틴", "tin"),
    ("샘플러", "sampler"), ("박스", "box"), ("블랙", "black"),
    ("180주년", "180th anniversary"), ("120주년", "120th anniversary"),
    ("20주년", "20th"), ("15주년", "15th anniversary"), ("5주년", "5 years"), ("주년", "anniversary"),
    ("니카라과", "nicaragua"), ("쿠바", "cuba"),
]

_BRAND_PREFIX_WORDS = {
    "알렉브래들리", "알렉브레들리", "알렉", "아투로푸엔테", "아르투로푸엔테", "아투로", "푸엔테", "푸엔떼",
    "다비도프", "다비도브", "리가프리바다", "리가", "올리바", "올리브", "로키파텔", "로키",
    "코히바", "코이바", "몬테크리스토", "몬테", "파드론", "패드론", "플라센시아", "플라센샤",
    "쿠사노", "크라운드헤즈", "크라운드", "까리요", "카리요", "카릴로", "epc", "파운데이션",
    "갓오브파이어", "갓옵파", "업만", "어프만", "일루지오네", "일루시오네", "호야", "조야",
    "라오로라", "오로라", "라팔리나", "팔리나", "트리니다드", "워프드", "와프드", "애쉬튼", "애슈턴",
    "에이징룸", "페르난데즈", "에이제이", "드류에스테이트", "드류", "던바튼", "페리오테고",
    "다이아몬드크라운", "너브", "넙", "프로젝트", "cra",
    "alec", "arturo", "fuente", "davidoff", "liga", "oliva", "rocky", "cohiba", "montecristo",
    "padron", "plasencia", "cusano", "crowned", "carrillo", "foundation", "upmann", "illusione",
    "joya", "aurora", "palina", "trinidad", "warped", "ashton", "aging", "fernandez", "drew",
    "dunbarton", "ferio", "diamond", "nub", "project",
}

_SHARED_SUFFIX_WORDS = {
    "토로", "로부스토", "로버스트", "로부스트", "코로나", "벨리코소", "토르페도", "토페도",
    "퍼펙토", "튜보", "튜브", "처칠", "식스티", "디아데마", "에드문도", "서블라임", "에피큐어",
    "틴", "박스", "샘플러", "마두로", "마듀로", "내츄럴", "내추럴", "네추럴", "네츄럴",
    "코네티컷", "커네티컷", "하바노", "아바노", "코로호", "카메룬", "에콰도르", "브로드리프",
    "toro", "robusto", "corona", "belicoso", "torpedo", "perfecto", "tubo", "churchill",
    "sixty", "tin", "box", "sampler", "maduro", "natural", "connecticut", "habano", "corojo",
}

_PHONE_RE = re.compile(r"01[016789][-.\s]?\d{3,4}[-.\s]?\d{4}")
_TOTAL_PREFIX_RE = re.compile(r"^(?:총액|총금액|총계|총|합계|결제|금액|계)\s*[:：]?\s*", re.IGNORECASE)
_QTY_EACH_PREFIX_RE = re.compile(
    r"(?:^|\s)(?:각각|각)\s*(\d{1,3})\s*(개비|개|스틱|stick|틴|통|박스|갑|봉|병|세트|set|tin|box|ea)?\s*(씩)?\s*$",
    re.IGNORECASE,
)
_QTY_UNIT_RE = re.compile(
    r"(?:^|\s)(\d{1,3})\s*(개비|개|스틱|stick|틴|통|박스|갑|봉|병|세트|set|tin|box|ea)\s*(씩)?\s*$",
    re.IGNORECASE,
)
_LOOSE_KEYWORD_RE = re.compile(r"(?:낱개|개별|단발|개비|스틱|\bstick\b)", re.IGNORECASE)
_TIN_EXPLICIT_RE = re.compile(r"(?:^|[\s\d])(?:틴|tin|통)(?:씩|[\s]|$)", re.IGNORECASE)
_QTY_X_RE = re.compile(r"(?:\s*[xX×*]\s*)(\d{1,3})\s*(씩)?\s*$")
_QTY_BARE_EACH_RE = re.compile(r"(?:^|\s)(\d{1,3})\s*씩\s*$")
_KO_CIGAR_HINTS = {ko for ko, _ in KO_EN_DICT}


def _norm_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) == 10 and digits.startswith("10"):
        digits = "0" + digits
    return digits


def _fmt_phone(digits: str) -> str:
    d = _norm_phone(digits)
    if len(d) == 11:
        return f"{d[:3]}-{d[3:7]}-{d[7:]}"
    if len(d) == 10:
        return f"{d[:3]}-{d[3:6]}-{d[6:]}"
    return d


def _parse_korean_amount(text: str) -> int | None:
    """'총 25만원(250000)', '25만 5천원', '25.5만', '250,000원' 등을 정수로 파싱"""
    s = str(text or "").strip()
    if not s:
        return None
    if _PHONE_RE.search(s):
        return None

    paren_m = re.search(r"\(\s*₩?\s*([\d,]{4,})\s*원?\s*\)", s)
    if paren_m:
        val = int(paren_m.group(1).replace(",", ""))
        if val >= 1000:
            return val

    cleaned = re.sub(r"\([^)]*\)", " ", s)
    cleaned = _TOTAL_PREFIX_RE.sub("", cleaned).strip()
    cleaned = cleaned.replace("₩", "").replace(",", "").strip()

    m_man = re.search(r"(\d+(?:\.\d+)?)\s*만(?:\s*(\d+)\s*천)?(?:\s*(\d+))?\s*원?", cleaned)
    if m_man:
        total = int(round(float(m_man.group(1)) * 10000))
        if m_man.group(2):
            total += int(m_man.group(2)) * 1000
        if m_man.group(3):
            total += int(m_man.group(3))
        return total if total > 0 else None

    m_ch = re.search(r"(\d+(?:\.\d+)?)\s*천\s*원?", cleaned)
    if m_ch:
        total = int(round(float(m_ch.group(1)) * 1000))
        return total if total > 0 else None

    m_num = re.fullmatch(r"(\d{4,9})\s*원?", cleaned)
    if m_num:
        return int(m_num.group(1))

    return None


def _is_total_amount_line(line: str) -> int | None:
    s = line.strip()
    if not s or _PHONE_RE.search(s):
        return None
    if _TOTAL_PREFIX_RE.match(s):
        return _parse_korean_amount(s)
    stripped = re.sub(r"\([^)]*\)", "", s).replace(",", "").replace("₩", "").strip()
    if re.fullmatch(r"(?:\d+(?:\.\d+)?\s*만(?:\s*\d+\s*천)?(?:\s*\d+)?\s*원?|\d{4,9}\s*원?)", stripped):
        return _parse_korean_amount(s)
    return None


def _unit_hint_from_str(unit_str: str) -> str:
    u = str(unit_str or "").lower()
    if "틴" in u or "tin" in u or "통" in u:
        return "틴"
    if "박스" in u or "box" in u:
        return "박스"
    return ""


def _classify_sale_unit(raw_text: str, raw_unit_str: str) -> str:
    """판매 단위 판별 -> 'tin' | 'loose' | 'ea' | 'box' | '' (시가릴로 틴 vs 낱개 개비 구분용)."""
    u = str(raw_unit_str or "").strip().lower()
    s = str(raw_text or "").strip()
    if u in ("틴", "tin", "통"):
        return "tin"
    if u in ("개비", "스틱", "stick") or _LOOSE_KEYWORD_RE.search(s):
        return "loose"
    if u in ("박스", "box"):
        return "box"
    if _TIN_EXPLICIT_RE.search(s):
        return "tin"
    if u in ("개", "ea"):
        return "ea"
    return ""


def _clean_loose_words_from_query(text: str) -> str:
    s = re.sub(r"(?:^|\s)(?:낱개로|낱개|개별로|개별|단발)(?=\s|$)", " ", str(text or ""))
    return re.sub(r"\s+", " ", s).strip()


def _extract_sticks_per_tin(item_name: str) -> int | None:
    m = re.search(r"(\d{1,2})\s*개입", str(item_name or ""))
    if m:
        n = int(m.group(1))
        if n > 0:
            return n
    return None


def _extract_qty_suffix(text: str) -> tuple[str, int | None, str, bool, str]:
    """문장 끝 수량 표현('2개씩', '3개비', '2틴', 'x3')을 추출 -> (본문, 수량|None, 단위힌트, 각/씩여부, 원본단위)"""
    s = str(text or "").strip()
    if not s:
        return "", None, "", False, ""

    m = _QTY_EACH_PREFIX_RE.search(s)
    if m:
        ru = str(m.group(2) or "").strip()
        return s[:m.start()].strip(), max(1, int(m.group(1))), _unit_hint_from_str(ru), True, ru

    m = _QTY_UNIT_RE.search(s)
    if m:
        ru = str(m.group(2) or "").strip()
        return s[:m.start()].strip(), max(1, int(m.group(1))), _unit_hint_from_str(ru), bool(m.group(3)), ru

    m = _QTY_X_RE.search(s)
    if m:
        return s[:m.start()].strip(), max(1, int(m.group(1))), "", bool(m.group(2)), ""

    m = _QTY_BARE_EACH_RE.search(s)
    if m:
        return s[:m.start()].strip(), max(1, int(m.group(1))), "", True, ""

    return s, None, "", False, ""


def _split_outside_parens(text: str) -> list[str]:
    """괄호 바깥의 쉼표(,) 또는 슬래시(/, 단 1/2 분수 제외)로 항목 분리"""
    parts = []
    buf = []
    depth = 0
    n = len(text)
    for i, ch in enumerate(text):
        if ch in "([（":
            depth += 1
            buf.append(ch)
        elif ch in ")]）":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif depth == 0 and ch == ",":
            seg = "".join(buf).strip()
            if seg:
                parts.append(seg)
            buf = []
        elif depth == 0 and ch == "/":
            prev_ch = text[i - 1] if i > 0 else ""
            next_ch = text[i + 1] if i + 1 < n else ""
            if prev_ch.isdigit() and next_ch.isdigit():
                buf.append(ch)
            else:
                seg = "".join(buf).strip()
                if seg:
                    parts.append(seg)
                buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _starts_with_brand(text: str) -> bool:
    toks = str(text or "").strip().lower().split()
    if not toks:
        return False
    if toks[0] in _BRAND_PREFIX_WORDS:
        return True
    if len(toks) >= 2 and (toks[0] + toks[1]) in _BRAND_PREFIX_WORDS:
        return True
    return False


def _attach_unit(query: str, unit_hint: str) -> str:
    q = str(query or "").strip()
    if unit_hint and unit_hint not in q:
        return f"{q} {unit_hint}".strip()
    return q


def _expand_item_line(line: str) -> list[dict]:
    """한 줄에 여러 품목이 묶여 있는 표현('쿠사노 M1,P1 2개씩', '쿠사노 M1 2개, P1 3개' 등)을 자동 분리"""
    raw_line = str(line or "").strip()
    if not raw_line:
        return []

    raw_segs = _split_outside_parens(raw_line)

    # Case 1: 각 쉼표 구간에 개별 수량이 적힌 경우 (예: "쿠사노 M1 2개, P1 3개" / "프로젝트 40 토로 3개, 쿠바니토스 내츄럴 3개비")
    if len(raw_segs) >= 2 and any(_extract_qty_suffix(seg)[1] is not None for seg in raw_segs[:-1]):
        parsed_segs = [_extract_qty_suffix(seg) for seg in raw_segs]
        first_toks = _clean_loose_words_from_query(parsed_segs[0][0]).split()
        out = []
        for idx, (seg_body, seg_qty, seg_unit, _, seg_raw_unit) in enumerate(parsed_segs):
            if not seg_body:
                continue
            qty_f = seg_qty if seg_qty is not None else 1
            sale_u = _classify_sale_unit(raw_segs[idx], seg_raw_unit)
            clean_body = _clean_loose_words_from_query(seg_body)
            if idx == 0:
                expanded = clean_body
            else:
                p_toks = clean_body.split()
                if (not _starts_with_brand(clean_body)) and len(p_toks) < len(first_toks):
                    prefix = first_toks[: len(first_toks) - len(p_toks)]
                    expanded = " ".join(prefix + p_toks)
                else:
                    expanded = clean_body
            q_final = _attach_unit(expanded, seg_unit)
            unit_lbl = seg_raw_unit if seg_raw_unit else (seg_unit if seg_unit else "개")
            out.append({
                "rawLine": f"{expanded} {qty_f}{unit_lbl}",
                "query": q_final,
                "qty": qty_f,
                "saleUnit": sale_u,
            })
        return out

    # Case 2: 줄 끝에 공통 수량이 붙은 경우 (예: "쿠사노 M1,P1 2개씩", "푸엔테 쿠바니토스 내츄럴, 마두로 3개비씩")
    body, shared_qty, unit_hint, _, raw_unit = _extract_qty_suffix(raw_line)
    qty_val = shared_qty if shared_qty is not None else 1
    sale_u_shared = _classify_sale_unit(raw_line, raw_unit)
    parts = _split_outside_parens(body)

    if len(parts) <= 1:
        clean_b = _clean_loose_words_from_query(body)
        q_final = _attach_unit(clean_b, unit_hint)
        return [{"rawLine": raw_line, "query": q_final, "qty": qty_val, "saleUnit": sale_u_shared}] if q_final else []

    # 마지막 항목 끝의 공통 비톨라/접미어 감지 (예: "올리바 세리에 O, G 로부스토 1개씩")
    shared_suffix = ""
    first_toks = _clean_loose_words_from_query(parts[0]).split()
    last_toks = _clean_loose_words_from_query(parts[-1]).split()
    if (
        len(first_toks) >= 2
        and len(last_toks) >= 2
        and not _starts_with_brand(parts[-1])
        and last_toks[-1].lower() in _SHARED_SUFFIX_WORDS
        and first_toks[-1].lower() not in _SHARED_SUFFIX_WORDS
        and all(len(mid.split()) == 1 for mid in parts[1:-1])
    ):
        shared_suffix = last_toks[-1]
        parts[-1] = " ".join(last_toks[:-1]).strip()

    first_toks = _clean_loose_words_from_query(parts[0]).split()
    unit_lbl = raw_unit if raw_unit else (unit_hint if unit_hint else "개")
    out = []
    for idx, p in enumerate(parts):
        if not p:
            continue
        sale_u_p = _classify_sale_unit(p, raw_unit) or sale_u_shared
        cp = _clean_loose_words_from_query(p)
        if idx == 0:
            base = cp
        else:
            p_toks = cp.split()
            if (not _starts_with_brand(cp)) and len(p_toks) < len(first_toks):
                prefix = first_toks[: len(first_toks) - len(p_toks)]
                base = " ".join(prefix + p_toks)
            else:
                base = cp
        if shared_suffix and shared_suffix.lower() not in base.lower().split():
            base = f"{base} {shared_suffix}".strip()
        q_final = _attach_unit(base, unit_hint)
        out.append({
            "rawLine": f"{base} {qty_val}{unit_lbl}",
            "query": q_final,
            "qty": qty_val,
            "saleUnit": sale_u_p,
        })
    return out


def _looks_like_cigar_line(text: str) -> bool:
    s = str(text or "").strip().lower()
    if not s:
        return False
    if re.search(r"[a-z0-9]", s):
        return True
    for kw in _KO_CIGAR_HINTS:
        if kw in s:
            return True
    return False


def _parse_sale_text(raw_text: str, customers: list[dict] | None = None) -> dict:
    """자유 형식 매출 텍스트에서 고객(성함·연락처 또는 이름만), 품목 리스트(다중 전개 포함), 총액을 추출"""
    lines = [ln.strip() for ln in str(raw_text or "").splitlines() if ln.strip()]
    cust_list = customers or []

    # 기존 고객 성함 인덱스 (공백 제거)
    cust_by_name: dict[str, list[dict]] = {}
    for c in cust_list:
        cn = re.sub(r"\s+", "", str(c.get("name", "")).strip())
        if cn:
            cust_by_name.setdefault(cn, []).append(c)

    customer_name = ""
    customer_phone = ""
    matched_by_name_only = False
    total_amount = None
    parsed_items = []

    for idx, line in enumerate(lines):
        # 1) 전화번호가 있는 줄 -> 고객 정보
        phones = _PHONE_RE.findall(line)
        if phones and not customer_phone:
            customer_phone = _norm_phone(phones[0])
            rem = line
            for ph in phones:
                rem = rem.replace(ph, " ")
            rem = re.sub(r"\(\s*\)", " ", rem)
            rem = re.sub(r"^(?:손님|고객|성함|이름)\s*[:：]?\s*", "", rem).strip()
            rem = re.sub(r"[/\-|,]+", " ", rem).strip()
            rem = re.sub(r"\s+", " ", rem).strip()
            if rem and not customer_name:
                customer_name = rem
            continue

        # 2) 명시적 고객 접두어 줄 (예: "손님: 홍길동")
        m_cust = re.match(r"^(?:손님|고객|성함|이름)\s*[:：]\s*(.+)$", line)
        if m_cust and not customer_name:
            cand_n = re.sub(r"(?:님|씨)$", "", m_cust.group(1).strip()).strip()
            customer_name = cand_n
            hits = cust_by_name.get(re.sub(r"\s+", "", cand_n), [])
            if len(hits) == 1 and not customer_phone:
                customer_phone = _norm_phone(hits[0].get("phone", ""))
                matched_by_name_only = True
            continue

        # 3) 총 금액 줄
        amt = _is_total_amount_line(line)
        if amt is not None:
            total_amount = amt
            continue

        # 4) 연락처 없이 성함만 적은 줄 인식
        if not customer_name and not customer_phone:
            cand_n = re.sub(r"(?:님|씨)$", "", line).strip()
            cand_norm = re.sub(r"\s+", "", cand_n)
            # 4-a) 기존 손님 시트에 동일한 성함이 있으면 즉시 해당 손님으로 인식!
            if cand_norm and cand_norm in cust_by_name:
                hits = cust_by_name[cand_norm]
                customer_name = cand_n
                if len(hits) == 1:
                    customer_phone = _norm_phone(hits[0].get("phone", ""))
                    matched_by_name_only = True
                continue
            # 4-b) 첫 줄이 2~4자 순수 한글 성함이고 시가 키워드가 아니면 신규 고객명으로 인식
            if (
                idx == 0
                and len(lines) >= 2
                and re.fullmatch(r"[가-힣]{2,4}", cand_norm)
                and not _looks_like_cigar_line(cand_n)
            ):
                customer_name = cand_n
                continue

        # 5) 품목 줄 (다중 품목 자동 전개 포함)
        expanded = _expand_item_line(line)
        parsed_items.extend(expanded)

    return {
        "customerName": customer_name,
        "customerPhone": customer_phone,
        "matchedByNameOnly": matched_by_name_only,
        "totalAmount": total_amount,
        "items": parsed_items,
    }


def _translate_ko_query(query: str) -> str:
    s = str(query or "").strip().lower()
    for ko, en in KO_EN_DICT:
        if ko in s:
            s = s.replace(ko, f" {en} ")
    # 로마자/숫자 매핑 보강 (시글로 6 -> vi 등)
    s = re.sub(r"\bsiglo\s*6\b", "siglo vi", s)
    s = re.sub(r"\bno\.?\s*9\b", "no 9", s)
    s = re.sub(r"[^a-z0-9가-힣\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _tokenize_cigar_text(text: str) -> list[str]:
    s = re.sub(r"[^a-z0-9가-힣\s]", " ", str(text or "").lower())
    # 영문/숫자 경계 분리 (예: "no9" -> "no", "9")
    s = re.sub(r"([a-z])(\d)", r"\1 \2", s)
    s = re.sub(r"(\d)([a-z])", r"\1 \2", s)
    toks = [t for t in s.split() if t and t not in ("the", "de", "la", "of", "and", "in", "개입")]
    return toks


def _rank_inventory_matches(query: str, items: list[dict], aliases: dict[str, str]) -> list[dict]:
    """한글/영문 입력 품목명을 전체재고 목록과 매칭해 유사도 상위 후보군 반환"""
    q_norm = re.sub(r"\s+", " ", str(query or "").strip().lower())
    if not q_norm or not items:
        return []

    # 1) 사용자가 이전에 학습시켜 둔 별칭(alias)이 정확히 일치하면 100% 최우선
    learned_key = aliases.get(q_norm)
    q_en = _translate_ko_query(q_norm)
    q_tokens = _tokenize_cigar_text(q_en)
    q_set = set(q_tokens)

    scored = []
    for it in items:
        it_key = _norm_key(it["brand"], it["name"])
        if learned_key and it_key == learned_key:
            scored.append({"item": it, "key": it_key, "score": 1.0, "fromAlias": True})
            continue

        cand_text = f"{it['brand']} {it['name']} {it.get('size', '')}"
        c_tokens = _tokenize_cigar_text(cand_text)
        c_set = set(c_tokens)
        c_joined = " ".join(c_tokens)

        if not q_tokens or not c_tokens:
            score = 0.0
        else:
            # 토큰 매칭 점수 (정확 일치 1.0, 부분 문자열 0.75, 철자 유사 0.65)
            tok_hits = 0.0
            for qt in q_tokens:
                if qt in c_set:
                    tok_hits += 1.0
                elif any((len(qt) >= 3 and (qt in ct or ct in qt)) for ct in c_set):
                    tok_hits += 0.75
                else:
                    best_r = max((difflib.SequenceMatcher(None, qt, ct).ratio() for ct in c_set), default=0.0)
                    if best_r >= 0.72:
                        tok_hits += best_r * 0.85

            recall = tok_hits / len(q_tokens)
            # 후보 쪽 불필요 토큰이 너무 많지 않도록 정밀도도 소폭 반영
            overlap_c = sum(1 for ct in c_set if ct in q_set or any(len(qt) >= 3 and qt in ct for qt in q_set))
            precision = overlap_c / max(1, len(c_set))
            seq_r = difflib.SequenceMatcher(None, " ".join(q_tokens), c_joined).ratio()

            score = min(0.99, recall * 0.72 + precision * 0.14 + seq_r * 0.14)
            # 실물 재고가 있는 품목에 동점 시 소폭 우선권 (+0.02)
            if not it["isIncoming"] and it["qty"] > 0 and score >= 0.35:
                score = min(0.99, score + 0.02)

        scored.append({"item": it, "key": it_key, "score": round(score, 3), "fromAlias": False})

    scored.sort(key=lambda x: (-x["score"], x["item"]["isIncoming"], -x["item"]["qty"]))
    return scored


def _load_aliases(force: bool = False) -> dict[str, str]:
    if "cigar_aliases" in st.session_state and not force:
        return st.session_state["cigar_aliases"]
    aliases = {}
    if sheet_api.is_configured():
        try:
            remote = sheet_api.get_kv("cigar_aliases", force=force)
            if isinstance(remote, dict):
                aliases = {str(k).strip().lower(): str(v).strip() for k, v in remote.items() if k and v}
        except Exception:
            pass
    st.session_state["cigar_aliases"] = aliases
    return aliases


def _save_aliases(aliases: dict[str, str]):
    st.session_state["cigar_aliases"] = aliases
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("cigar_aliases", aliases)
        except Exception:
            pass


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


def _save_cigar_orders(orders: list[dict], msg: str | None = None):
    st.session_state["cigar_orders"] = orders
    if sheet_api.is_configured():
        try:
            sheet_api.set_kv("cigar_orders", orders)
            if msg:
                st.toast(f"☁️ {msg}")
        except Exception as e:
            st.error(f"시가 품목 예약 저장 실패: {e}")
    elif msg:
        st.toast(msg)


def _load_customers(force: bool = False) -> dict:
    if "cigar_customers" in st.session_state and not force:
        return st.session_state["cigar_customers"]

    bundle = {
        "live": False,
        "needsUpdate": False,
        "needsSheetId": False,
        "error": "",
        "customers": [],
    }
    if sheet_api.is_configured():
        try:
            res = sheet_api.get_cigar_customers(force=force)
            if isinstance(res, dict):
                if res.get("configured") is False:
                    bundle["needsSheetId"] = True
                    bundle["error"] = str(res.get("error", ""))
                else:
                    bundle["live"] = True
                    bundle["customers"] = res.get("customers", []) or []
        except Exception as e:
            err_s = str(e)
            bundle["error"] = err_s
            if "Unknown action" in err_s:
                bundle["needsUpdate"] = True

    st.session_state["cigar_customers"] = bundle
    return bundle


def _match_customer(name: str, phone: str, customers: list[dict]) -> dict:
    """성함·연락처(또는 성함 단독)로 기존 손님 목록 조회 -> exact / exact_name / partial / new"""
    n_clean = re.sub(r"\s+", "", str(name or "").strip())
    p_clean = _norm_phone(phone)

    # 연락처 없이 성함만 입력한 경우: 동일 성함이 1명이면 즉시 그 사람으로 인식, 2명 이상이면 선택 유도
    if n_clean and not p_clean:
        name_hits = [
            c for c in customers
            if re.sub(r"\s+", "", str(c.get("name", "")).strip()) == n_clean
        ]
        if len(name_hits) == 1:
            return {"matchType": "exact_name", "customer": name_hits[0], "candidates": name_hits}
        if len(name_hits) >= 2:
            return {"matchType": "partial", "customer": None, "candidates": name_hits}
        return {"matchType": "new", "customer": None, "candidates": []}

    exact = []
    partial = []
    for c in customers:
        cn = re.sub(r"\s+", "", str(c.get("name", "")).strip())
        cp = _norm_phone(c.get("phone", ""))
        same_n = bool(n_clean and cn and n_clean == cn)
        same_p = bool(p_clean and cp and p_clean == cp)
        if same_n and same_p:
            exact.append(c)
        elif same_p or same_n:
            partial.append(c)

    if exact:
        return {"matchType": "exact", "customer": exact[0], "candidates": exact}
    if partial:
        return {"matchType": "partial", "customer": None, "candidates": partial}
    return {"matchType": "new", "customer": None, "candidates": []}


def _invalidate_after_sale():
    """매출 반영 후 재고·고객·자산 현금흐름 캐시를 모두 초기화"""
    for k in ("cigar_items", "cigar_customers", "asset_cigar_cf", "asset_cigar_live_inv"):
        st.session_state.pop(k, None)


def _render_inventory_tab(items: list[dict], th: dict, exc_cfg: dict, today_d: date, has_meta_cols):
    exc_ver = int(st.session_state.get("cigar_exc_ver", 0))

    if not items:
        st.info("표시할 재고 데이터가 없습니다. 상단 [🔄 새로고침]을 누르거나 구글 시트 연결을 확인해 주세요.")
        return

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

    # 2. 핵심 체크 메시지 보드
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

    # 3. 악성·장기 체류 재고 분석 Expander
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

        if unknown_rows:
            st.divider()
            st.markdown(f"**❓ 날짜 미입력(과거 매입) 별도 확인 ({len(unknown_rows)}종)**")
            for r in unknown_rows:
                _render_item_row(r["item"], "unk", today_d, show_meta_edit=True)

    if incoming:
        with st.expander(f"🔴 입고 예정 도착 대기 ({len(incoming)}종 · 총 {sum(x['qty'] for x in incoming)}개) — 도착 시 원클릭 완료", expanded=False):
            st.caption("✅ [실물입고 완료] 클릭 시 해당 품목의 `최근입고일`이 오늘 날짜로, `최근매입수량`이 입고 수량으로 구글 시트에 자동 기록됩니다.")
            for item in incoming:
                _render_item_row(item, "inc", today_d, show_meta_edit=False)

    if urgent_one:
        with st.expander(f"🔥 1개비 품절 임박 품목만 보기 ({len(urgent_one)}종)", expanded=False):
            for item in sorted(urgent_one, key=lambda x: (x["brand"], x["name"])):
                _render_item_row(item, "urg", today_d, show_meta_edit=False)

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

    if st.toggle(
        f"📦 전체 재고 목록 열기 · 검색 및 수량·매입정보 수정 (총 {len(items)}종 / 실물 {total_phys_qty:,}개)",
        value=False,
        key="cigar_show_full_inv",
    ):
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

    with st.expander("📊 브랜드별 실물 재고 가치 요약", expanded=False):
        if in_stock:
            df_b = pd.DataFrame([
                {"브랜드": x["brand"], "수량": x["qty"], "재고가치": x["qty"] * x["price"]}
                for x in in_stock
            ]).groupby("브랜드", as_index=False).sum().sort_values("재고가치", ascending=False)
            st.bar_chart(df_b.set_index("브랜드")["재고가치"])
            st.dataframe(df_b, use_container_width=True, hide_index=True)


# ==============================================================================
# TAB 2: 💵 매출관리 (텍스트 간편 입력 -> 재고·매출·손님 3곳 일괄 자동 반영)
# ==============================================================================
def _render_sales_tab(items: list[dict], cust_bundle: dict, aliases: dict[str, str], today_d: date):
    if cust_bundle.get("needsUpdate"):
        st.warning(
            "⚙️ **매출·손님 자동 연동을 위해 Google Apps Script 업데이트가 필요합니다.** "
            "새 `readCigarCustomers` · `recordCigarSale` 코드를 Apps Script에 붙여넣고 **[배포 → 배포 관리 → 새 버전 배포]** 후 **[🔄 새로고침]**을 눌러 주세요."
        )
    elif cust_bundle.get("needsSheetId"):
        st.warning("⚙️ **Apps Script 상단의 `CIGAR_SALES_SHEET_ID`를 설정해 주세요.**")

    last_ok = st.session_state.pop("pos_last_success", None)
    if last_ok:
        st.success(last_ok)

    if "pos_draft_ver" not in st.session_state:
        st.session_state["pos_draft_ver"] = 0
    dver = st.session_state["pos_draft_ver"]

    prefill = st.session_state.get("pos_prefill_deposit")
    default_sale_d = today_d
    default_raw_txt = ""
    if isinstance(prefill, dict):
        try:
            default_sale_d = date.fromisoformat(str(prefill.get("date", today_d.isoformat())))
        except Exception:
            default_sale_d = today_d
        pf_lines = []
        sender_s = str(prefill.get("sender") or "").strip()
        phone_s = str(prefill.get("phone") or "").strip()
        if sender_s:
            pf_lines.append(f"{sender_s} {phone_s}".strip() if phone_s else sender_s)
        reserved_items_txt = str(prefill.get("itemsText") or "").strip()
        if reserved_items_txt:
            pf_lines.append(reserved_items_txt)
        else:
            pf_lines.append("")
        if _safe_int(prefill.get("amount", 0)) > 0:
            pf_lines.append(f"총 {_safe_int(prefill['amount']):,}원")
        default_raw_txt = "\n".join(pf_lines)

    # 1. 텍스트 입력 영역
    with st.container(border=True):
        if isinstance(prefill, dict):
            pf_c1, pf_c2 = st.columns([5.2, 1.3])
            has_items_pf = bool(str(prefill.get("itemsText") or "").strip())
            pf_amt_v = _safe_int(prefill.get("amount", 0))
            if prefill.get("depositId") and has_items_pf:
                pf_c1.success(
                    f"📥 **입금 자동화 + 🚬 품목 예약 자동 채움 완료!** — {prefill.get('bank', '')} · **{prefill.get('sender', '미상')}** · "
                    f"`₩{pf_amt_v:,}` ({prefill.get('date', '')}) · 바로 아래 **[🔍 인식 결과 확인]**을 눌러 주세요."
                )
            elif prefill.get("depositId"):
                pf_c1.success(
                    f"📥 **입금 자동화 연동 중:** {prefill.get('bank', '')} · **{prefill.get('sender', '미상')}** · "
                    f"`₩{pf_amt_v:,}` ({prefill.get('date', '')}) — 가운데 빈 줄에 팔린 품목만 적어 주세요."
                )
            else:
                amt_note_pf = f"₩{pf_amt_v:,}" if pf_amt_v > 0 else "금액 자동 합산"
                pf_c1.info(
                    f"🚬 **시가 품목 예약 불러옴:** **{prefill.get('sender', '손님 미상')}** "
                    f"({amt_note_pf}) — 바로 **[🔍 인식 결과 확인]**을 눌러 주세요."
                )
            if pf_c2.button("연동 해제", key="pos_clear_prefill", use_container_width=True):
                st.session_state.pop("pos_prefill_deposit", None)
                st.session_state["pos_draft_ver"] = dver + 1
                st.rerun()

        all_orders_sales = _load_cigar_orders()
        waiting_orders_sales = [o for o in all_orders_sales if o.get("status") == "waiting"]
        if not isinstance(prefill, dict):
            with st.expander(f"📋 시가 품목 예약함 (대기 {len(waiting_orders_sales)}건 · 퀵타일 연동)", expanded=bool(waiting_orders_sales)):
                st.caption(
                    "카톡·문자 판매 내역을 복사해 갤럭시 **상단바 퀵타일**을 누르면 이곳에 자동 예약되며, "
                    "신한은행 입금 알림이 오면 손님·금액으로 자동 연결되어 매출창에 품목까지 미리 채워집니다."
                )
                if not waiting_orders_sales:
                    st.info("입금 대기 중인 시가 품목 예약이 없습니다.")
                else:
                    for idx_wo, wo in enumerate(waiting_orders_sales[:15]):
                        oid_w = str(wo.get("id") or f"wo_{idx_wo}")
                        woc1, woc2, woc3 = st.columns([4.4, 1.3, 0.8])
                        wo_amt = _safe_int(wo.get("amount", 0))
                        wo_amt_s = f" · `₩{wo_amt:,}`" if wo_amt > 0 else ""
                        wo_ph_s = f" ({_fmt_phone(wo.get('phone', ''))})" if wo.get("phone") else ""
                        wo_prev = str(wo.get("itemsText") or wo.get("rawText") or "").replace("\n", " / ")[:65]
                        woc1.markdown(
                            f"🚬 **{wo.get('customerName') or wo.get('contact') or '손님 미지정'}**{wo_ph_s}{wo_amt_s}  \n"
                            f"<small>🕒 {wo.get('createdAt', '')} · {wo_prev}</small>",
                            unsafe_allow_html=True,
                        )
                        if woc2.button("📥 불러오기", type="primary", key=f"pos_load_ord_{oid_w}", use_container_width=True):
                            st.session_state["pos_prefill_deposit"] = {
                                "depositId": "",
                                "date": today_d.isoformat(),
                                "bank": "",
                                "sender": str(wo.get("customerName") or wo.get("contact") or "").strip(),
                                "phone": str(wo.get("phone") or "").strip(),
                                "amount": wo_amt,
                                "cigarOrderId": oid_w,
                                "itemsText": str(wo.get("itemsText") or wo.get("rawText") or "").strip(),
                            }
                            st.session_state["pos_draft_ver"] = dver + 1
                            st.session_state.pop("pos_draft", None)
                            st.rerun()
                        if woc3.button("🗑️", key=f"pos_del_ord_{oid_w}", help="예약 삭제", use_container_width=True):
                            new_ords = [x for x in all_orders_sales if x is not wo]
                            _save_cigar_orders(new_ords, "시가 품목 예약을 삭제했습니다.")
                            st.rerun()

                with st.popover("➕ 품목 예약 수동 붙여넣기", use_container_width=False):
                    with st.form(f"pos_manual_ord_form_{dver}", clear_on_submit=True):
                        mo_c = st.text_input("손님 성함 (생략 시 본문 자동 탐색)", placeholder="예: 홍길동")
                        mo_a = st.number_input("예정 금액 (0이면 본문 자동 추출)", min_value=0, max_value=50000000, value=0, step=5000)
                        mo_t = st.text_area("품목·대화 원문", height=80, placeholder="홍길동\n쿠사노 M1, P1 2개씩\n총 85,000원")
                        if st.form_submit_button("📌 예약 등록", type="primary", use_container_width=True):
                            if not mo_t.strip():
                                st.error("품목 내용을 입력해 주세요.")
                            else:
                                try:
                                    res_o = sheet_api.ingest_cigar_order(
                                        contact=mo_c.strip(),
                                        text=mo_t.strip(),
                                        customer_name=mo_c.strip(),
                                        amount=int(mo_a),
                                        dry_run=False,
                                    )
                                    if res_o.get("ignored"):
                                        st.warning(f"등록되지 않음: {res_o.get('reason')}")
                                    else:
                                        st.session_state.pop("cigar_orders", None)
                                        st.toast(f"☁️ {res_o.get('notifyTitle', '예약 완료')}: {res_o.get('notifyBody', '')}")
                                        st.rerun()
                                except Exception as e:
                                    st.error(f"예약 등록 실패: {e}")

        st.markdown("#### ✍️ 텍스트 간편 매출 입력")
        st.caption(
            "성함·연락처(생략 가능), 구매 품목·수량, 총 결제금액(생략 시 단가 자동 합산)을 자유롭게 입력한 뒤 **[🔍 인식 결과 확인]**을 누르세요."
        )
        c_dt, c_hint = st.columns([1.6, 4.4])
        sale_date = c_dt.date_input("판매일", value=default_sale_d, key=f"pos_sale_date_{dver}")
        c_hint.caption(
            "입력 예시 (기존 손님은 이름만 가능 · 시가릴로는 `2틴`=재고차감, `3개비`/`낱개 3개`=재고 유지 자동 인식):\n"
            "`홍길동` / `쿠사노 M1,P1 2개씩` / `푸엔테 쿠바니토스 내츄럴 3개비` (재고유지) / `총 25만원`"
        )

        raw_txt = st.text_area(
            "매출 텍스트 입력",
            value=default_raw_txt,
            height=145,
            placeholder=(
                "홍길동 (기존 손님은 이름만 입력 가능)\n"
                "쿠사노 M1,P1 2개씩\n"
                "푸엔테 쿠바니토스 내츄럴 2틴\n"
                "총 25만원"
            ),
            label_visibility="collapsed",
            key=f"pos_raw_text_{dver}",
        )

        b1, b2, _ = st.columns([1.8, 1.1, 3.1])
        if b1.button("🔍 인식 결과 확인", type="primary", key="pos_parse_btn", use_container_width=True):
            if not raw_txt.strip():
                st.warning("매출 내용을 입력해 주세요.")
            else:
                parsed = _parse_sale_text(raw_txt, customers=cust_bundle.get("customers", []))
                # 각 품목별 유사도 후보군 계산
                enriched_items = []
                for pi in parsed["items"]:
                    ranked = _rank_inventory_matches(pi["query"], items, aliases)
                    top_score = ranked[0]["score"] if ranked else 0.0
                    enriched_items.append({
                        "rawLine": pi["rawLine"],
                        "query": pi["query"],
                        "qty": pi["qty"],
                        "saleUnit": pi.get("saleUnit", ""),
                        "topScore": top_score,
                        "candidates": ranked[:10],
                    })
                st.session_state["pos_draft"] = {
                    "saleDate": sale_date.isoformat(),
                    "customerName": parsed["customerName"],
                    "customerPhone": parsed["customerPhone"],
                    "matchedByNameOnly": bool(parsed.get("matchedByNameOnly", False)),
                    "explicitTotal": parsed["totalAmount"],
                    "items": enriched_items,
                    "seq": int(st.session_state.get("pos_draft_seq", 0)) + 1,
                }
                st.session_state["pos_draft_seq"] = st.session_state["pos_draft"]["seq"]
                st.rerun()

        if b2.button("🗑️ 입력 비우기", key="pos_clear_btn", use_container_width=True):
            st.session_state.pop("pos_draft", None)
            st.session_state["pos_draft_ver"] = dver + 1
            st.rerun()

    # 2. 인식 결과 미리보기 · 후보 선택/재입력 · 고객 확인 · 일괄 반영
    draft = st.session_state.get("pos_draft")
    if draft:
        seq = draft["seq"]
        item_by_key = {_norm_key(it["brand"], it["name"]): it for it in items}
        all_item_keys = sorted(item_by_key.keys(), key=lambda k: (item_by_key[k]["brand"].lower(), item_by_key[k]["name"].lower()))

        with st.container(border=True):
            st.markdown(f"#### 🔎 인식 결과 확인 및 수정 (`판매일: {draft['saleDate']}`)")

            # --- (A) 품목별 재고 매칭 확인 ---
            st.markdown("**1. 품목 및 재고 차감 확인**")
            resolved_items = []
            has_unresolved_item = False
            auto_sum = 0
            aliases_to_learn = {}

            if not draft["items"]:
                st.info("인식된 품목 줄이 없습니다. (품목 없이 매출·손님 금액만 기록할 수도 있습니다.)")
            else:
                for idx, pi in enumerate(draft["items"]):
                    q_txt = pi["query"]
                    top_score = pi["topScore"]
                    cands = pi["candidates"]

                    with st.container(border=True):
                        if top_score >= 0.68:
                            conf_badge = f"🟢 자동 매칭 ({int(top_score * 100)}%)"
                        elif top_score >= 0.38:
                            conf_badge = f"🟡 후보 확인 필요 ({int(top_score * 100)}%)"
                        else:
                            conf_badge = "🔴 매칭 불가 — 아래에서 후보 선택 또는 재검색/다시 입력해 주세요"

                        st.markdown(f"**입력 #{idx + 1}:** `{pi['rawLine']}` &nbsp; {conf_badge}")

                        r1, r2, r3 = st.columns([3.6, 1.0, 1.4])
                        cand_keys = [c["key"] for c in cands]
                        cand_score_map = {c["key"]: c["score"] for c in cands}

                        UNMATCHED_OPT = "__UNMATCHED__"
                        RESEARCH_OPT = "__RESEARCH__"
                        SKIP_OPT = "__SKIP__"

                        if top_score >= 0.38:
                            sel_options = cand_keys + [RESEARCH_OPT, SKIP_OPT]
                            default_idx = 0
                        else:
                            sel_options = [UNMATCHED_OPT, RESEARCH_OPT] + cand_keys + [SKIP_OPT]
                            default_idx = 0

                        def _fmt_opt(k, _sc=cand_score_map, _map=item_by_key):
                            if k == UNMATCHED_OPT:
                                return "❓ 재고명 확인 불가 — 후보 선택 또는 재검색 필요"
                            if k == RESEARCH_OPT:
                                return "🔎 전체 재고에서 직접 재검색 / 다시 입력"
                            if k == SKIP_OPT:
                                return "⏭️ 이 품목은 재고 차감 안 함 (매출만 반영)"
                            it = _map.get(k)
                            if not it:
                                return k
                            sc_pct = int(_sc.get(k, 0) * 100)
                            sc_str = f" · 유사도 {sc_pct}%" if k in _sc else ""
                            inc_str = " [입고예정]" if it["isIncoming"] else ""
                            return f"[{it['brand']}] {it['name']} (현재 {it['qty']}개 · ₩{it['price']:,}{inc_str}{sc_str})"

                        picked_key = r1.selectbox(
                            "매칭 재고 선택",
                            options=sel_options,
                            index=default_idx,
                            format_func=_fmt_opt,
                            label_visibility="collapsed",
                            key=f"pos_item_sel_{seq}_{idx}",
                        )
                        qty_val = r2.number_input(
                            "수량",
                            min_value=1,
                            max_value=500,
                            value=int(pi["qty"]),
                            step=1,
                            key=f"pos_item_qty_{seq}_{idx}",
                        )

                        # 매칭 불가이거나 직접 재검색을 선택한 경우: 다시 입력/검색창 표시
                        final_key = picked_key
                        if picked_key in (UNMATCHED_OPT, RESEARCH_OPT):
                            st.caption("👇 정확한 품목명(한글/영문 일부)을 다시 입력하면 전체 재고에서 후보를 찾아줍니다.")
                            rc1, rc2 = st.columns([2.2, 3.8])
                            re_kw = rc1.text_input(
                                "품목명 재입력/검색",
                                value="",
                                placeholder="예: 프로젝트 40, 다비도프, Ratzilla...",
                                key=f"pos_item_rekw_{seq}_{idx}",
                            ).strip()
                            if re_kw:
                                re_ranked = _rank_inventory_matches(re_kw, items, aliases)
                                re_keys = [x["key"] for x in re_ranked if x["score"] >= 0.20][:15]
                                if not re_keys:
                                    re_keys = [
                                        k for k in all_item_keys
                                        if re_kw.lower() in f"{item_by_key[k]['brand']} {item_by_key[k]['name']}".lower()
                                    ][:15]
                            else:
                                re_keys = all_item_keys

                            if re_keys:
                                sub_pick = rc2.selectbox(
                                    "재검색 결과에서 선택",
                                    options=[UNMATCHED_OPT] + re_keys,
                                    format_func=lambda k: "— 후보 선택 —" if k == UNMATCHED_OPT else (
                                        f"[{item_by_key[k]['brand']}] {item_by_key[k]['name']} (현재 {item_by_key[k]['qty']}개 · ₩{item_by_key[k]['price']:,})"
                                    ),
                                    key=f"pos_item_repick_{seq}_{idx}",
                                )
                                final_key = sub_pick
                            else:
                                rc2.warning("일치하는 재고가 없습니다. 다른 키워드로 다시 입력해 보세요.")
                                final_key = UNMATCHED_OPT

                        if final_key == SKIP_OPT:
                            r3.caption("⏭️ 재고 차감 제외")
                        elif final_key == UNMATCHED_OPT or final_key not in item_by_key:
                            has_unresolved_item = True
                            r3.error("선택 필요")
                        else:
                            matched_it = item_by_key[final_key]
                            is_cigarillo_tin = (matched_it.get("type") == "틴(시가릴로)")
                            sale_unit_hint = str(pi.get("saleUnit") or "")
                            auto_loose = bool(is_cigarillo_tin and sale_unit_hint in ("loose", "ea"))

                            no_deduct = False
                            if is_cigarillo_tin:
                                loose_help = (
                                    "체크 시 틴 재고는 차감하지 않고 매출 금액과 손님 구매 메모에만 '개비'로 기록합니다. "
                                    "(틴 통째로 판매한 경우 체크를 해제하세요.)"
                                )
                                no_deduct = st.checkbox(
                                    "🚬 시가릴로 낱개(개비) 구매 — 재고 변화 없음 (매출·메모만 기록)",
                                    value=auto_loose,
                                    key=f"pos_loose_{seq}_{idx}_{final_key}",
                                    help=loose_help,
                                )

                            if no_deduct:
                                sticks_cnt = _extract_sticks_per_tin(matched_it["name"])
                                if sticks_cnt and matched_it["price"] > 0:
                                    stick_price = int(round((matched_it["price"] / sticks_cnt) / 100.0)) * 100
                                    line_amt = stick_price * int(qty_val)
                                    r3.info(f"🚬 개비 판매 · 재고 유지 ({matched_it['qty']}틴) · 추정 ₩{line_amt:,}")
                                else:
                                    line_amt = 0
                                    r3.info(f"🚬 개비 판매 · 재고 유지 ({matched_it['qty']}틴)")
                                auto_sum += line_amt
                                unit_label = "개비"
                            else:
                                after_qty = matched_it["qty"] - int(qty_val)
                                line_amt = matched_it["price"] * int(qty_val)
                                auto_sum += line_amt
                                unit_label = "틴" if is_cigarillo_tin else "개"
                                if after_qty < 0:
                                    r3.warning(f"⚠️ 재고 부족 ({matched_it['qty']}→0)")
                                else:
                                    r3.success(f"재고 {matched_it['qty']}→{after_qty}{unit_label}")

                            resolved_items.append({
                                "brand": matched_it["brand"],
                                "name": matched_it["name"],
                                "qty": int(qty_val),
                                "price": matched_it["price"],
                                "lineAmt": line_amt,
                                "curQty": matched_it["qty"],
                                "noDeduct": no_deduct,
                                "unitLabel": unit_label,
                            })

                            # 자동 매칭이 아니었거나 다른 후보를 선택했다면 별칭 자동 학습 옵션 제공
                            q_alias_key = re.sub(r"\s+", " ", q_txt.strip().lower())
                            already_learned = (aliases.get(q_alias_key) == final_key)
                            if not already_learned and (top_score < 0.85 or (cands and final_key != cands[0]["key"])):
                                learn_it = st.checkbox(
                                    f"💡 다음부터 '{q_txt}' → `[{matched_it['brand']}] {matched_it['name']}` 자동 기억",
                                    value=True,
                                    key=f"pos_learn_{seq}_{idx}",
                                )
                                if learn_it:
                                    aliases_to_learn[q_alias_key] = final_key

            st.divider()

            # --- (B) 결제 금액 확인 (직접 입력 우선, 생략 시 단가 × 수량 자동 합산) ---
            st.markdown("**2. 최종 결제 금액 확인**")
            explicit_amt = draft.get("explicitTotal")
            if explicit_amt is not None and explicit_amt > 0:
                default_total = int(explicit_amt)
                diff_vs_list = default_total - auto_sum
                if auto_sum > 0 and diff_vs_list != 0:
                    diff_lbl = f"정가 합계 ₩{auto_sum:,} 대비 {'+' if diff_vs_list > 0 else '-'}₩{abs(diff_vs_list):,} (할인/조정 반영)"
                elif auto_sum > 0:
                    diff_lbl = f"정가 합계 ₩{auto_sum:,}과 일치"
                else:
                    diff_lbl = "직접 입력한 총액 적용"
                amt_mode_note = f"직접 입력 금액 우선 적용 · {diff_lbl}"
                amt_widget_key = f"pos_final_amt_{seq}_exp"
            else:
                default_total = int(auto_sum)
                amt_mode_note = f"금액 미입력 → 단가 × 수량 자동 합산 (₩{auto_sum:,})"
                amt_widget_key = f"pos_final_amt_{seq}_auto_{auto_sum}"

            am1, am2 = st.columns([2.2, 3.8])
            final_amount = am1.number_input(
                "최종 매출 금액 (원)",
                min_value=0,
                max_value=50000000,
                value=default_total,
                step=1000,
                key=amt_widget_key,
            )
            am2.info(f"💰 {amt_mode_note}")

            st.divider()

            # --- (C) 고객 정보 ('손님' 탭 연동) 확인 ---
            st.markdown("**3. 고객 정보 (`손님` 탭 연동) 확인**")
            customers = cust_bundle.get("customers", [])
            parsed_cname = draft.get("customerName", "")
            parsed_cphone = draft.get("customerPhone", "")
            matched_name_only = bool(draft.get("matchedByNameOnly", False))

            customer_payload = None
            customer_ready = True
            customer_block_reason = ""

            if not parsed_cname and not parsed_cphone:
                st.warning("❓ **고객 정보(성함·연락처)가 입력되지 않았습니다. 손님 탭을 작성 안 하실 건가요?**")
                no_cust_choice = st.radio(
                    "손님 탭 작성 여부",
                    [
                        "— 선택해 주세요 —",
                        "예, 손님 탭 작성 안 함 (재고 차감 + 매출만 기록)",
                        "아니요, 지금 성함·연락처를 입력해서 손님 탭에도 기록할게요",
                    ],
                    index=0,
                    key=f"pos_nocust_choice_{seq}",
                    label_visibility="collapsed",
                )
                if no_cust_choice == "— 선택해 주세요 —":
                    customer_ready = False
                    customer_block_reason = "손님 탭 작성 여부를 선택해 주세요."
                elif no_cust_choice.startswith("예,"):
                    customer_payload = None
                    customer_ready = True
                else:
                    in_c1, in_c2 = st.columns(2)
                    manual_name = in_c1.text_input("성함 (기존 손님은 이름만 입력 가능)", value="", placeholder="예: 홍길동", key=f"pos_man_cname_{seq}").strip()
                    manual_phone = _norm_phone(in_c2.text_input("연락처 (신규 손님 필수)", value="", placeholder="010-4444-4685", key=f"pos_man_cphone_{seq}"))
                    if not manual_name:
                        customer_ready = False
                        customer_block_reason = "손님 탭에 기록할 성함을 입력해 주세요."
                    else:
                        m_res = _match_customer(manual_name, manual_phone, customers)
                        if m_res["matchType"] in ("exact", "exact_name"):
                            ec = m_res["customer"]
                            how_lbl = "성함 일치 자동 인식" if m_res["matchType"] == "exact_name" else "성함·연락처 일치"
                            st.success(
                                f"🟢 **기존 손님 확인 ({how_lbl}):** **{ec['name']}** ({_fmt_phone(ec['phone'])}) · "
                                f"기존 누적 ₩{ec['total']:,} ({ec['visitCount']}회) → 기존 행에 이어서 기록됩니다."
                            )
                            customer_payload = {
                                "mode": "existing",
                                "rowNum": ec["rowNum"],
                                "name": ec["name"],
                                "phone": ec["phone"],
                            }
                        elif m_res["matchType"] == "partial":
                            cands_c = m_res["candidates"]
                            st.warning("⚠️ **동명이인 또는 유사한 기존 손님이 있습니다. 대상자를 선택해 주세요.**")
                            c_opts = [f"existing|{c['rowNum']}" for c in cands_c] + (["new"] if manual_phone else [])
                            c_map = {f"existing|{c['rowNum']}": c for c in cands_c}
                            pick_c = st.radio(
                                "손님 선택",
                                options=c_opts,
                                format_func=lambda k: (
                                    f"🆕 신규 손님 등록 ({manual_name} · {_fmt_phone(manual_phone)})"
                                    if k == "new"
                                    else f"🟢 기존 손님: {c_map[k]['name']} ({_fmt_phone(c_map[k]['phone'])}) · 누적 ₩{c_map[k]['total']:,}"
                                ),
                                key=f"pos_man_partial_{seq}",
                            )
                            if pick_c == "new":
                                confirm_new = st.checkbox(
                                    "✅ 신규 손님 성함·연락처를 확인했습니다 (손님 탭에 새로 작성)",
                                    value=False,
                                    key=f"pos_man_pnew_ok_{seq}",
                                )
                                if confirm_new:
                                    customer_payload = {"mode": "new", "name": manual_name, "phone": manual_phone}
                                else:
                                    customer_ready = False
                                    customer_block_reason = "신규 손님 성함·연락처 확인 체크박스를 선택해 주세요."
                            else:
                                chosen_c = c_map[pick_c]
                                customer_payload = {
                                    "mode": "existing",
                                    "rowNum": chosen_c["rowNum"],
                                    "name": chosen_c["name"],
                                    "phone": chosen_c["phone"],
                                }
                        else:
                            if not manual_phone:
                                customer_ready = False
                                customer_block_reason = f"'{manual_name}' 님은 기존 손님에 없습니다. 신규 등록을 위해 연락처를 입력해 주세요."
                            else:
                                st.info(f"🆕 **신규 손님 등록 예정:** {manual_name} · {_fmt_phone(manual_phone)}")
                                confirm_new = st.checkbox(
                                    "✅ 신규 손님 성함·연락처를 확인했습니다 (손님 탭에 새로 작성)",
                                    value=False,
                                    key=f"pos_man_new_ok_{seq}",
                                )
                                if confirm_new:
                                    customer_payload = {"mode": "new", "name": manual_name, "phone": manual_phone}
                                else:
                                    customer_ready = False
                                    customer_block_reason = "신규 손님 성함·연락처 확인 체크박스를 선택해 주세요."
            else:
                ec1, ec2 = st.columns(2)
                edit_cname = ec1.text_input("인식된 성함", value=parsed_cname, key=f"pos_cname_{seq}").strip()
                edit_cphone_raw = ec2.text_input("인식된 연락처 (기존 손님은 자동 채움)", value=_fmt_phone(parsed_cphone), key=f"pos_cphone_{seq}")
                edit_cphone = _norm_phone(edit_cphone_raw)

                skip_cust_override = st.checkbox(
                    "이 건은 손님 탭 작성 안 함 (재고 + 매출만 기록)",
                    value=False,
                    key=f"pos_skip_cust_{seq}",
                )
                if skip_cust_override:
                    customer_payload = None
                    customer_ready = True
                elif not edit_cname:
                    customer_ready = False
                    customer_block_reason = "손님 탭 기록을 위해 성함을 확인해 주세요."
                else:
                    m_res = _match_customer(edit_cname, edit_cphone, customers)
                    if m_res["matchType"] in ("exact", "exact_name"):
                        ec = m_res["customer"]
                        how_lbl = "성함 일치 자동 인식" if (m_res["matchType"] == "exact_name" or matched_name_only) else "성함·연락처 일치"
                        st.success(
                            f"🟢 **기존 손님 자동 매칭 ({how_lbl}):** **{ec['name']}** ({_fmt_phone(ec['phone'])}) · "
                            f"기존 누적 ₩{ec['total']:,} ({ec['visitCount']}회 방문) → 기존 행의 다음 빈 칸에 이어서 추가됩니다."
                        )
                        customer_payload = {
                            "mode": "existing",
                            "rowNum": ec["rowNum"],
                            "name": ec["name"],
                            "phone": ec["phone"],
                        }
                    elif m_res["matchType"] == "partial":
                        cands_c = m_res["candidates"]
                        if not edit_cphone and len(cands_c) >= 2:
                            st.warning("⚠️ **동일한 이름의 기존 손님이 여러 명입니다. 연락처로 대상자를 선택해 주세요.**")
                        else:
                            st.warning("⚠️ **성함 또는 연락처 중 하나만 일치하는 기존 손님이 있습니다.**")
                        c_opts = [f"existing|{c['rowNum']}" for c in cands_c] + (["new"] if edit_cphone else [])
                        c_map = {f"existing|{c['rowNum']}": c for c in cands_c}
                        pick_c = st.radio(
                            "손님 처리 방식 선택",
                            options=c_opts,
                            format_func=lambda k: (
                                f"🆕 신규 손님으로 새로 등록 ({edit_cname} · {_fmt_phone(edit_cphone)})"
                                if k == "new"
                                else f"🟢 기존 손님에 이어서 기록: {c_map[k]['name']} ({_fmt_phone(c_map[k]['phone'])}) · 누적 ₩{c_map[k]['total']:,}"
                            ),
                            key=f"pos_partial_pick_{seq}",
                        )
                        if pick_c == "new":
                            confirm_new = st.checkbox(
                                "✅ 신규 손님 성함·연락처를 확인했습니다 (손님 탭에 새로 작성)",
                                value=False,
                                key=f"pos_partial_new_ok_{seq}",
                            )
                            if confirm_new:
                                customer_payload = {"mode": "new", "name": edit_cname, "phone": edit_cphone}
                            else:
                                customer_ready = False
                                customer_block_reason = "신규 손님 성함·연락처 확인을 체크해 주세요."
                        else:
                            chosen_c = c_map[pick_c]
                            customer_payload = {
                                "mode": "existing",
                                "rowNum": chosen_c["rowNum"],
                                "name": chosen_c["name"],
                                "phone": chosen_c["phone"],
                            }
                    else:
                        if not edit_cphone:
                            customer_ready = False
                            customer_block_reason = f"'{edit_cname}' 님은 기존 손님 목록에 없습니다. 신규 손님으로 등록하려면 위 연락처 칸을 입력해 주세요."
                        else:
                            st.info(
                                f"🆕 **신규 손님입니다:** **{edit_cname}** · `{_fmt_phone(edit_cphone)}`  \n"
                                "성함과 연락처에 오타가 없는지 확인 후 아래 체크박스를 선택하면 `손님` 탭에 새로 추가됩니다."
                            )
                            confirm_new = st.checkbox(
                                "✅ 신규 손님 성함·연락처를 확인했습니다 (손님 탭에 새로 작성)",
                                value=False,
                                key=f"pos_new_ok_{seq}",
                            )
                            if confirm_new:
                                customer_payload = {"mode": "new", "name": edit_cname, "phone": edit_cphone}
                            else:
                                customer_ready = False
                                customer_block_reason = "신규 손님 성함·연락처 확인을 체크해 주세요."

            st.divider()

            # --- (D) 최종 일괄 반영 버튼 ---
            can_submit = (not has_unresolved_item) and customer_ready and (final_amount > 0)
            if has_unresolved_item:
                st.error("⚠️ 매칭되지 않은 품목이 있습니다. 위에서 후보를 선택하거나 재검색(또는 재고 차감 제외)해 주세요.")
            elif not customer_ready and customer_block_reason:
                st.warning(f"⚠️ {customer_block_reason}")
            elif final_amount <= 0:
                st.warning("⚠️ 최종 매출 금액이 0원입니다. 금액을 입력해 주세요.")

            # 반영될 내용 요약
            if resolved_items:
                items_summary = ", ".join(
                    f"{x['name']} {x['qty']}{x.get('unitLabel', '개')}" + ("(재고유지)" if x.get("noDeduct") else "")
                    for x in resolved_items
                )
            else:
                items_summary = "품목 차감 없음"
            cust_summary = (
                f"{customer_payload['name']} ({'기존 이어쓰기' if customer_payload['mode'] == 'existing' else '신규 등록'})"
                if customer_payload
                else "손님 탭 미작성"
            )
            st.caption(f"반영 요약: 📅 {draft['saleDate']} · 💰 ₩{final_amount:,} · 📦 {items_summary} · 👤 {cust_summary}")

            if st.button(
                "✅ 재고 · 매출 · 손님 시트 일괄 반영",
                type="primary",
                disabled=(not can_submit),
                key=f"pos_submit_{seq}",
                use_container_width=True,
            ):
                if not sheet_api.is_configured():
                    st.error("Streamlit Secrets가 설정되지 않았습니다.")
                else:
                    summary_note = f"{draft['saleDate']} | {items_summary}"
                    try:
                        linked_order_id = str((prefill or {}).get("cigarOrderId") or "").strip()
                        deduct_items = [
                            {"brand": x["brand"], "name": x["name"], "qty": x["qty"]}
                            for x in resolved_items
                            if not x.get("noDeduct")
                        ]
                        loose_cnt = sum(1 for x in resolved_items if x.get("noDeduct"))
                        res = sheet_api.record_cigar_sale(
                            sale_date=draft["saleDate"],
                            total_amount=int(final_amount),
                            items=deduct_items,
                            customer=customer_payload,
                            summary_note=summary_note,
                            cigar_order_id=linked_order_id,
                        )
                        if linked_order_id:
                            st.session_state.pop("cigar_orders", None)
                        # 학습할 별칭 저장
                        if aliases_to_learn:
                            new_aliases = dict(aliases)
                            new_aliases.update(aliases_to_learn)
                            _save_aliases(new_aliases)

                        ded_cnt = len(res.get("deductedItems") or [])
                        cust_res = res.get("customerResult") or {}
                        if cust_res.get("updated"):
                            c_msg = f"손님 '{cust_res.get('name')}' {'기존 행 이어쓰기' if cust_res.get('mode') == 'existing' else '신규 등록'} 완료"
                        else:
                            c_msg = "손님 탭 미작성"

                        # 입금 자동화에서 넘어온 건이면 대기함 상태도 완료로 자동 업데이트
                        linked_dep = st.session_state.pop("pos_prefill_deposit", None)
                        if isinstance(linked_dep, dict) and linked_dep.get("depositId"):
                            try:
                                dq = sheet_api.get_kv("deposit_queue")
                                if isinstance(dq, list):
                                    for d_it in dq:
                                        if d_it.get("id") == linked_dep["depositId"]:
                                            d_it["status"] = "applied_cigar"
                                            d_it["appliedNote"] = f"시가샵 매출관리 반영 ({items_summary})"
                                            break
                                    sheet_api.set_kv("deposit_queue", dq)
                                    st.session_state.pop("deposit_queue", None)
                            except Exception:
                                pass

                        sync_info = res.get("summarySync") if isinstance(res.get("summarySync"), dict) else {}
                        sync_bits = []
                        if sync_info.get("isNewMonth") and sync_info.get("addedMonths"):
                            sync_bits.append(f"새 월 열 추가({', '.join(sync_info['addedMonths'])})")
                        elif sync_info.get("monthHeader"):
                            sync_bits.append(f"{sync_info['monthHeader']} 월합계 자동 갱신")
                        if sync_info.get("collapsedPrevYear"):
                            sync_bits.append(f"{sync_info['collapsedPrevYear']}년 월별 열 자동 접기")
                        sync_txt = f" · 📊 {' · '.join(sync_bits)}" if sync_bits else ""
                        loose_txt = f" (개비 {loose_cnt}종 재고유지)" if loose_cnt > 0 else ""

                        st.session_state["pos_last_success"] = (
                            f"✅ **시트 일괄 반영 완료!** — "
                            f"재고 {ded_cnt}종 차감{loose_txt} · `매출` 탭 ₩{int(final_amount):,} 기록({draft['saleDate']}) · {c_msg}{sync_txt}"
                        )
                        st.session_state.pop("pos_draft", None)
                        st.session_state["pos_draft_ver"] = dver + 1
                        _invalidate_after_sale()
                        st.rerun()
                    except Exception as e:
                        st.error(f"매출 일괄 반영 실패: {e}")

    # 3. 최근 매출 내역 (실시간 '시가샵' 시트 '매출' 탭 연동 — 켤 때만 조회)
    if st.toggle("🧾 최근 매출 내역 보기 (`시가샵` 시트 실시간)", value=False, key="cigar_show_recent_sales"):
        try:
            cf = st.session_state.get("asset_cigar_cf")
            if not cf or not cf.get("live"):
                if sheet_api.is_configured():
                    cf = sheet_api.get_cigar_cashflow()
                    if isinstance(cf, dict) and cf.get("configured") is not False:
                        cf["live"] = True
                        st.session_state["asset_cigar_cf"] = cf
            if cf and cf.get("live"):
                c1, c2, c3 = st.columns(3)
                c1.metric("누적 총 매출", f"₩{_safe_int(cf.get('totalRev', 0)):,}")
                c2.metric(f"{cf.get('currentYear', today_d.year)}년 매출", f"₩{_safe_int(cf.get('ytdRev', 0)):,}")
                c3.metric("누적 순현금흐름", f"₩{_safe_int(cf.get('totalRev', 0)) - _safe_int(cf.get('totalPur', 0)):,}")
                rs = cf.get("recentSales") or []
                if rs:
                    df_rs = pd.DataFrame([
                        {"날짜": r.get("date", ""), "매출액": f"₩{_safe_int(r.get('amount', 0)):,}"}
                        for r in rs
                    ])
                    st.dataframe(df_rs, use_container_width=True, hide_index=True)
                sc_b1, sc_b2 = st.columns([2.4, 2.6])
                if sc_b1.button(
                    f"📊 {today_d.year}년 월별 SUMIFS 수식 지금 정리",
                    key="cigar_sync_sales_sheet_btn",
                    help="매출 시트의 올해 월별 매출 수식을 동적 SUMIFS로 일괄 정비하고, 연도 합계·누적매출을 동기화합니다.",
                    use_container_width=True,
                ):
                    try:
                        s_res = sheet_api.sync_cigar_sales_sheet(
                            target_date=today_d.isoformat(),
                            refresh_year_months=True,
                            collapse_prev_year=False,
                        )
                        st.session_state.pop("asset_cigar_cf", None)
                        st.toast(f"☁️ 매출 시트 수식 정리 완료! ({(s_res.get('summarySync') or {}).get('monthHeader', '')})")
                        st.rerun()
                    except Exception as e:
                        st.error(f"시트 수식 정리 실패 (Apps Script 최신 배포 여부를 확인하세요): {e}")
                if sc_b2.button(
                    f"📁 {today_d.year - 1}년 월별 열 접기 + {today_d.year}년 시작 정리",
                    key="cigar_collapse_prev_yr_btn",
                    help=f"직전 연도({today_d.year - 1}년) 월별 매출 열을 그룹화해 접고 {today_d.year}년 매출·누적매출 수식을 맞춥니다.",
                    use_container_width=True,
                ):
                    try:
                        s_res = sheet_api.sync_cigar_sales_sheet(
                            target_date=today_d.isoformat(),
                            refresh_year_months=True,
                            collapse_prev_year=True,
                        )
                        st.session_state.pop("asset_cigar_cf", None)
                        st.toast(f"☁️ {today_d.year - 1}년 열 접기 및 {today_d.year}년 매출 동기화 완료!")
                        st.rerun()
                    except Exception as e:
                        st.error(f"연도 전환 정리 실패: {e}")
            else:
                st.caption("실시간 매출 내역을 불러오려면 Apps Script에 `CIGAR_SALES_SHEET_ID`와 `readCigarCashflow`가 배포되어 있어야 합니다.")
        except Exception as e:
            st.caption(f"매출 내역 조회 대기 중: {e}")

    # 4. 학습된 한글 별칭 관리 (선택)
    if aliases:
        with st.expander(f"🧠 학습된 한글 약칭 별칭 관리 ({len(aliases)}개)", expanded=False):
            for idx_a, (al_k, al_v) in enumerate(sorted(aliases.items())):
                ac1, ac2 = st.columns([5, 1])
                ac1.write(f"• `{al_k}` → **{al_v}**")
                if ac2.button("삭제", key=f"del_alias_{idx_a}", use_container_width=True):
                    new_al = dict(aliases)
                    new_al.pop(al_k, None)
                    _save_aliases(new_al)
                    st.toast(f"별칭 '{al_k}' 삭제 완료")
                    st.rerun()



# ==============================================================================
# TAB 3: 👥 고객관리 ('시가샵' 시트 '손님' 탭 실시간 연동)
# ==============================================================================
def _render_customers_tab(cust_bundle: dict):
    if cust_bundle.get("needsUpdate"):
        st.warning(
            "⚙️ **고객관리 탭 연동을 위해 Apps Script 업데이트가 필요합니다.** "
            "새 코드를 붙여넣고 **[배포 → 배포 관리 → 새 버전 배포]** 후 **[🔄 새로고침]**을 눌러 주세요."
        )
        return
    if cust_bundle.get("needsSheetId"):
        st.warning("⚙️ **Apps Script 상단의 `CIGAR_SALES_SHEET_ID`를 설정해 주세요.**")
        return
    if cust_bundle.get("error"):
        st.error(f"손님 시트 조회 오류: {cust_bundle['error']}")
        return

    customers = cust_bundle.get("customers", [])
    total_cust = len(customers)
    total_rev = sum(_safe_int(c.get("total", 0)) for c in customers)
    repeat_cnt = sum(1 for c in customers if _safe_int(c.get("visitCount", 0)) >= 2)
    total_visits = sum(_safe_int(c.get("visitCount", 0)) for c in customers)
    avg_ticket = int(round(total_rev / total_visits)) if total_visits > 0 else 0

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("등록 고객 수", f"{total_cust}명")
    k2.metric("고객 누적 구매액", f"₩{total_rev:,}")
    k3.metric("단골 고객 (2회 이상)", f"{repeat_cnt}명", f"재방문율 {(repeat_cnt / total_cust * 100):.0f}%" if total_cust else "0%")
    k4.metric("1회 평균 객단가", f"₩{avg_ticket:,}", f"총 {total_visits}회 구매")

    # 신규 손님 단독 등록
    with st.expander("➕ 신규 손님 직접 등록 (`손님` 탭에 추가)", expanded=False):
        with st.form("add_customer_manual_form", clear_on_submit=True):
            c1, c2, c3 = st.columns([2, 2, 1.8])
            nc_name = c1.text_input("성함")
            nc_phone = c2.text_input("연락처", placeholder="010-1234-5678")
            nc_amt = c3.number_input("초기 구매액 (선택, 원)", min_value=0, max_value=50000000, value=0, step=10000)
            nc_note = st.text_input("메모 (선택)", placeholder="예: 선호 바디감, 추천 이력 등")
            if st.form_submit_button("💾 손님 등록", type="primary"):
                p_norm = _norm_phone(nc_phone)
                if not nc_name.strip() or not p_norm:
                    st.error("성함과 연락처를 모두 입력해 주세요.")
                else:
                    dup = _match_customer(nc_name.strip(), p_norm, customers)
                    if dup["matchType"] == "exact":
                        st.warning(f"이미 동일한 손님({nc_name.strip()} · {_fmt_phone(p_norm)})이 등록되어 있습니다.")
                    else:
                        try:
                            sheet_api.add_cigar_customer(nc_name.strip(), p_norm, int(nc_amt), nc_note.strip())
                            st.toast(f"☁️ '{nc_name.strip()}' 손님이 시트에 등록되었습니다.")
                            _load_customers(force=True)
                            st.rerun()
                        except Exception as e:
                            st.error(f"손님 등록 실패: {e}")

    # 검색 & 정렬
    s1, s2 = st.columns([3.2, 2.0])
    q_cust = s1.text_input("고객 검색 (성함 또는 연락처)", placeholder="예: 홍길동 또는 4685...", key="cust_search").strip().lower()
    sort_c = s2.selectbox("정렬 기준", ["누적 구매액 높은 순", "방문 횟수 많은 순", "이름순"], key="cust_sort")

    shown = []
    for c in customers:
        if q_cust:
            if q_cust not in str(c.get("name", "")).lower() and q_cust not in _norm_phone(c.get("phone", "")):
                continue
        shown.append(c)

    if sort_c == "누적 구매액 높은 순":
        shown.sort(key=lambda c: (-_safe_int(c.get("total", 0)), -_safe_int(c.get("visitCount", 0))))
    elif sort_c == "방문 횟수 많은 순":
        shown.sort(key=lambda c: (-_safe_int(c.get("visitCount", 0)), -_safe_int(c.get("total", 0))))
    else:
        shown.sort(key=lambda c: str(c.get("name", "")))

    if not shown:
        st.info("표시할 고객 내역이 없습니다.")
    else:
        for c in shown:
            tot = _safe_int(c.get("total", 0))
            vc = _safe_int(c.get("visitCount", 0))
            purchases = c.get("purchases", [])
            vip_badge = "⭐ 단골" if vc >= 2 or tot >= 300000 else "👤 일반"
            with st.container(border=True):
                rc1, rc2, rc3 = st.columns([3.2, 1.8, 1.5])
                rc1.markdown(f"**{c.get('name', '')}** &nbsp; `{_fmt_phone(c.get('phone', ''))}` &nbsp; `{vip_badge}`")
                p_preview = " · ".join(f"₩{_safe_int(p.get('amount', 0)):,}" for p in purchases[-5:])
                rc1.caption(f"구매 이력 ({vc}회): {p_preview}" if p_preview else "구매 이력 없음")
                rc2.markdown(f"**₩{tot:,}**")
                rc2.caption("누적 구매액")
                rc3.caption(f"시트 {c.get('rowNum', '-')}행")

                noted_purchases = [p for p in purchases if str(p.get("note", "")).strip()]
                if noted_purchases:
                    with st.expander(f"📝 상세 구매 메모 ({len(noted_purchases)}건)", expanded=False):
                        for p in reversed(noted_purchases):
                            st.write(f"• **₩{_safe_int(p.get('amount', 0)):,}** — {p.get('note')}")


def _parse_cigar_items_from_bundle(bundle: dict) -> tuple[list[dict], object]:
    items = []
    raw_list = (bundle or {}).get("items", [])
    has_meta_cols = (bundle or {}).get("hasMetaCols")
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
    return items, has_meta_cols


def _ensure_cigar_loaded(force: bool = False):
    """시가샵 5종 데이터를 병렬 1회 왕복으로 동시 로드."""
    need = {
        "inv": force or ("cigar_items" not in st.session_state),
        "th": force or ("cigar_thresholds" not in st.session_state),
        "exc": force or ("cigar_aging_excluded" not in st.session_state),
        "cust": force or ("cigar_customers" not in st.session_state),
        "al": force or ("cigar_aliases" not in st.session_state),
        "ord": force or ("cigar_orders" not in st.session_state),
    }
    if not any(need.values()) or not sheet_api.is_configured():
        return

    specs = {}
    if need["inv"]:
        specs["inv"] = ("cigar_inv_bundle", None)
    if need["th"]:
        specs["th"] = ("kv", "cigar_thresholds")
    if need["exc"]:
        specs["exc"] = ("kv", "cigar_aging_excluded")
    if need["cust"]:
        specs["cust"] = ("cigar_customers", None)
    if need["al"]:
        specs["al"] = ("kv", "cigar_aliases")
    if need["ord"]:
        specs["ord"] = ("kv", "cigar_orders")

    res_map = sheet_api.fetch_parallel(specs, force=force)

    if need["inv"]:
        r_inv = res_map.get("inv") or {}
        if r_inv.get("ok"):
            items, has_meta_cols = _parse_cigar_items_from_bundle(r_inv.get("data") or {})
            st.session_state["cigar_items"] = items
            st.session_state["cigar_has_meta_cols"] = has_meta_cols
        else:
            st.error(f"서산시가하우스 '전체재고' 시트 조회 실패: {r_inv.get('error', '')}")
            st.session_state.setdefault("cigar_items", [])
            st.session_state.setdefault("cigar_has_meta_cols", None)

    if need["th"]:
        th = dict(DEFAULT_THRESHOLDS)
        r_th = res_map.get("th") or {}
        if r_th.get("ok") and isinstance(r_th.get("data"), dict):
            for k in th:
                if k in r_th["data"] and r_th["data"][k] is not None:
                    th[k] = max(0, _safe_int(r_th["data"][k], th[k]))
        st.session_state["cigar_thresholds"] = th
        if force:
            _bump_th_ver()

    if need["exc"]:
        cfg = {"enabled": True, "keys": []}
        r_exc = res_map.get("exc") or {}
        if r_exc.get("ok") and isinstance(r_exc.get("data"), dict):
            cfg["enabled"] = bool(r_exc["data"].get("enabled", True))
            rk = r_exc["data"].get("keys", [])
            if isinstance(rk, list):
                cfg["keys"] = [str(x) for x in rk if str(x).strip()]
        st.session_state["cigar_aging_excluded"] = cfg
        if force:
            _bump_exc_ver()

    if need["cust"]:
        bundle = {"live": False, "needsUpdate": False, "needsSheetId": False, "error": "", "customers": []}
        r_c = res_map.get("cust") or {}
        if r_c.get("ok") and isinstance(r_c.get("data"), dict):
            d = r_c["data"]
            if d.get("configured") is False:
                bundle["needsSheetId"] = True
                bundle["error"] = str(d.get("error", ""))
            else:
                bundle["live"] = True
                bundle["customers"] = d.get("customers", []) or []
        elif not r_c.get("ok"):
            err_s = str(r_c.get("error", ""))
            bundle["error"] = err_s
            if "Unknown action" in err_s:
                bundle["needsUpdate"] = True
        st.session_state["cigar_customers"] = bundle

    if need["al"]:
        aliases = {}
        r_al = res_map.get("al") or {}
        if r_al.get("ok") and isinstance(r_al.get("data"), dict):
            aliases = {str(k).strip().lower(): str(v).strip() for k, v in r_al["data"].items() if k and v}
        st.session_state["cigar_aliases"] = aliases

    if need["ord"]:
        r_ord = res_map.get("ord") or {}
        d_ord = r_ord.get("data") if r_ord.get("ok") else []
        st.session_state["cigar_orders"] = [x for x in d_ord if isinstance(x, dict)] if isinstance(d_ord, list) else []


def render():
    today_d = _today_kst()
    _ensure_cigar_loaded(force=False)
    items = _load_items()
    th = _load_thresholds()
    exc_cfg = _load_excluded_config()
    cust_bundle = _load_customers()
    aliases = _load_aliases()
    th_ver = int(st.session_state.get("cigar_th_ver", 0))
    has_meta_cols = st.session_state.get("cigar_has_meta_cols")

    h1, h2, h3 = st.columns([5.2, 1.4, 1.4])
    with h1:
        st.subheader("🚬 서산시가하우스 시가샵 관리")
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
            _ensure_cigar_loaded(force=True)
            st.session_state.pop("asset_cigar_cf", None)
            st.session_state.pop("asset_cigar_live_inv", None)
            st.rerun()

    cust_cnt = len(cust_bundle.get("customers", []))
    wait_ord_cnt = sum(1 for o in _load_cigar_orders() if o.get("status") == "waiting")

    active_prefill = st.session_state.get("pos_prefill_deposit")
    if isinstance(active_prefill, dict):
        has_pf_items = bool(str(active_prefill.get("itemsText") or "").strip())
        if active_prefill.get("depositId"):
            st.info(
                f"📥 **입금 자동화에서 불러온 건 대기 중:** "
                f"**{active_prefill.get('sender', '미상')}** · `₩{_safe_int(active_prefill.get('amount', 0)):,}` "
                f"({active_prefill.get('date', '')}) — "
                + ("예약 품목까지 자동 입력되었습니다! 아래 **[💵 매출관리]**에서 인식 확인만 눌러주세요." if has_pf_items else "아래 **[💵 매출관리]** 탭에서 팔린 품목만 추가해 반영하세요!")
            )
        st.session_state["cigar_active_tab"] = "sales"

    # ★ 고정 라벨 사용 (건수 변동 시 탭 튕김 방지)
    cg_tab_labels = {
        "inv": "📦 재고관리",
        "sales": "💵 매출관리",
        "cust": "👥 고객관리",
    }
    if st.session_state.get("cigar_active_tab") not in cg_tab_labels:
        st.session_state["cigar_active_tab"] = "inv"

    active_cg_tab = st.radio(
        "시가샵 탭",
        list(cg_tab_labels.keys()),
        format_func=lambda k: cg_tab_labels[k],
        horizontal=True,
        label_visibility="collapsed",
        key="cigar_active_tab",
    )

    phys_kinds = sum(1 for x in items if not x.get("isIncoming") and _safe_int(x.get("qty", 0)) > 0)
    cg_status_bits = [
        f"📦 실물 재고 **{phys_kinds}종**",
        f"📋 시가 품목예약 **{wait_ord_cnt}건**",
        f"👥 등록 손님 **{cust_cnt}명**" if cust_bundle.get("live") else "👥 고객관리",
    ]
    st.caption(" &nbsp;·&nbsp; ".join(cg_status_bits))

    if active_cg_tab == "inv":
        _render_inventory_tab(items, th, exc_cfg, today_d, has_meta_cols)
    elif active_cg_tab == "sales":
        _render_sales_tab(items, cust_bundle, aliases, today_d)
    elif active_cg_tab == "cust":
        _render_customers_tab(cust_bundle)
