import copy
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import requests
from requests.adapters import HTTPAdapter
import streamlit as st

_UNSET = object()

_RETRYABLE_EXC = (
    requests.exceptions.ConnectionError,
    requests.exceptions.ChunkedEncodingError,
    requests.exceptions.Timeout,
)


def is_configured() -> bool:
    return bool(st.secrets.get("BRIDGE_URL", "").strip() and st.secrets.get("BRIDGE_TOKEN", "").strip())


def _get_creds() -> tuple[str, str]:
    url = st.secrets.get("BRIDGE_URL", "").strip()
    token = st.secrets.get("BRIDGE_TOKEN", "").strip()
    return url, token


@st.cache_resource
def _get_http_session() -> requests.Session:
    """HTTP Keep-Alive 연결 풀 (연속 호출 속도 최적화)."""
    sess = requests.Session()
    adapter = HTTPAdapter(pool_connections=12, pool_maxsize=12)
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    return sess


@st.cache_resource
def _get_cache_store() -> dict:
    """키별 독립 TTL 캐시 저장소 (한 탭 저장 시 다른 탭 캐시가 날아가지 않도록 분리)."""
    return {"lock": threading.Lock(), "entries": {}}


@st.cache_resource
def _get_bg_saver() -> dict:
    """직렬 백그라운드 저장 워커 (체크박스·카운터 연속 클릭 시 최신 상태만 순서대로 안전 저장)."""
    return {
        "executor": ThreadPoolExecutor(max_workers=1, thread_name_prefix="sheet_bg"),
        "lock": threading.Lock(),
        "pending": {},       # key -> (payload, seq)
        "seq": 0,
        "inflight": 0,
        "last_error": "",
    }


def _cache_get(cache_key: tuple, ttl: float):
    store = _get_cache_store()
    now = time.monotonic()
    with store["lock"]:
        entry = store["entries"].get(cache_key)
        if entry is not None and (now - entry["ts"]) <= ttl:
            return True, copy.deepcopy(entry["val"])
    return False, None


def _cache_set(cache_key: tuple, val):
    store = _get_cache_store()
    with store["lock"]:
        store["entries"][cache_key] = {"ts": time.monotonic(), "val": copy.deepcopy(val)}


def _cache_delete(*cache_keys: tuple):
    store = _get_cache_store()
    with store["lock"]:
        for ck in cache_keys:
            store["entries"].pop(ck, None)


def _cache_delete_prefix(prefix: str):
    store = _get_cache_store()
    with store["lock"]:
        to_del = [k for k in store["entries"] if len(k) >= 2 and k[1] == prefix]
        for k in to_del:
            store["entries"].pop(k, None)


def clear_all_caches():
    store = _get_cache_store()
    with store["lock"]:
        store["entries"].clear()


def _parse_json_response(res: requests.Response, label: str) -> dict:
    try:
        res.raise_for_status()
    except requests.HTTPError as e:
        raise RuntimeError(f"구글 시트 서버 응답 오류 ({label} HTTP {res.status_code}): {e}") from e

    try:
        data = res.json()
    except ValueError as e:
        snippet = (res.text or "").strip()[:120].replace("\n", " ")
        if "<html" in snippet.lower() or "<!doctype" in snippet.lower():
            raise RuntimeError(
                f"Apps Script가 JSON 대신 HTML 페이지를 반환했습니다 ({label}). "
                "웹 앱 배포 권한('모든 사용자') 또는 BRIDGE_URL(/exec)을 확인해 주세요."
            ) from e
        raise RuntimeError(f"구글 시트 응답 JSON 파싱 실패 ({label}): {snippet}") from e

    if not isinstance(data, dict) or not data.get("ok"):
        err_msg = data.get("error", f"Apps Script {label} 오류") if isinstance(data, dict) else str(data)
        raise RuntimeError(err_msg)
    return data


def _raw_get(url: str, token: str, action: str, params: dict | None = None, timeout: int = 20) -> dict:
    """스레드 안전한 저수준 GET 호출 (유휴 Keep-Alive 끊김 시 새 연결로 자동 1회 재시도)."""
    if not url or not token:
        raise RuntimeError("Streamlit Secrets에 BRIDGE_URL과 BRIDGE_TOKEN이 설정되지 않았습니다.")
    q = {"action": action, "token": token}
    if params:
        q.update(params)

    last_err = None
    for attempt in range(2):
        try:
            if attempt == 0:
                res = _get_http_session().get(url, params=q, timeout=timeout)
            else:
                res = requests.get(url, params=q, headers={"Connection": "close"}, timeout=timeout)
            return _parse_json_response(res, f"GET {action}")
        except _RETRYABLE_EXC as e:
            last_err = e
            if attempt == 0:
                time.sleep(0.15)
                continue
        except requests.RequestException as e:
            raise RuntimeError(f"구글 시트 연결 실패 (GET {action}): {e}") from e
    raise RuntimeError(f"구글 시트 연결 실패 (GET {action}): {last_err}") from last_err


def _raw_post(url: str, token: str, payload: dict, timeout: int = 25) -> dict:
    """스레드 안전한 저수준 POST 호출 (유휴 Keep-Alive 끊김 시 새 연결로 자동 1회 재시도)."""
    if not url or not token:
        raise RuntimeError("Streamlit Secrets에 BRIDGE_URL과 BRIDGE_TOKEN이 설정되지 않았습니다.")
    body = dict(payload)
    body["token"] = token
    action = str(body.get("action", "unknown"))

    last_err = None
    for attempt in range(2):
        try:
            if attempt == 0:
                res = _get_http_session().post(
                    url,
                    json=body,
                    headers={"Content-Type": "text/plain;charset=utf-8"},
                    timeout=timeout,
                )
            else:
                res = requests.post(
                    url,
                    json=body,
                    headers={"Content-Type": "text/plain;charset=utf-8", "Connection": "close"},
                    timeout=timeout,
                )
            return _parse_json_response(res, f"POST {action}")
        except _RETRYABLE_EXC as e:
            last_err = e
            if attempt == 0:
                time.sleep(0.15)
                continue
        except requests.RequestException as e:
            raise RuntimeError(f"구글 시트 저장 통신 실패 (POST {action}): {e}") from e
    raise RuntimeError(f"구글 시트 저장 통신 실패 (POST {action}): {last_err}") from last_err


def bridge_get(action: str, params: dict | None = None) -> dict:
    url, token = _get_creds()
    return _raw_get(url, token, action, params=params, timeout=20)


def bridge_post(payload: dict) -> dict:
    url, token = _get_creds()
    return _raw_post(url, token, payload, timeout=25)


# ==============================================================================
# 백그라운드 비동기 저장 (체크박스 · 카운터 즉시 반응용)
# ==============================================================================
def get_bg_save_status() -> dict:
    bg = _get_bg_saver()
    with bg["lock"]:
        return {
            "inflight": int(bg["inflight"]) + len(bg["pending"]),
            "lastError": str(bg["last_error"] or ""),
        }


def clear_bg_save_error():
    bg = _get_bg_saver()
    with bg["lock"]:
        bg["last_error"] = ""


def _enqueue_bg_post(bg_key: str, url: str, token: str, payload: dict):
    """동일 키에 연속 클릭이 들어오면 최신 스냅샷만 직렬 전송해 순서 꼬임 없이 저장."""
    bg = _get_bg_saver()
    with bg["lock"]:
        bg["seq"] += 1
        my_seq = bg["seq"]
        bg["pending"][bg_key] = (copy.deepcopy(payload), my_seq)

    def _worker():
        with bg["lock"]:
            item = bg["pending"].get(bg_key)
            if not item or item[1] != my_seq:
                return  # 이미 더 최신 저장이 예약됨 -> 이 구버전 스킵
            pl = bg["pending"].pop(bg_key)[0]
            bg["inflight"] += 1
        try:
            _raw_post(url, token, pl, timeout=25)
            with bg["lock"]:
                bg["last_error"] = ""
        except Exception as e:
            with bg["lock"]:
                bg["last_error"] = str(e)
        finally:
            with bg["lock"]:
                bg["inflight"] = max(0, bg["inflight"] - 1)

    bg["executor"].submit(_worker)


def set_kv_async(key: str, data):
    """캐시를 즉시 최신값으로 갱신하고 시트 저장은 백그라운드에서 직렬 처리."""
    url, token = _get_creds()
    k_str = str(key)
    _cache_set((url, "kv", k_str), data)
    if k_str in ("deposit_config", "deposit_queue", "book_requests", "cigar_orders"):
        _cache_delete_prefix("deposit_bundle")
    _enqueue_bg_post(f"kv:{k_str}", url, token, {"action": "set_kv", "key": k_str, "data": data})


# ==============================================================================
# 병렬 일괄 조회 (시가샵 · 자산 · 캘린더 진입 시 직렬 5~6회 -> 동시 1회 시간)
# ==============================================================================
def fetch_parallel(specs: dict[str, tuple], force: bool = False) -> dict[str, dict]:
    """
    specs: {name: (kind, arg)}
      kind in: 'kv', 'cigar_inv_bundle', 'cigar_cashflow', 'cigar_customers', 'books', 'tuition'
    returns: {name: {'ok': True, 'data': ...} or {'ok': False, 'error': ...}}
    """
    url, token = _get_creds()
    if not url or not token:
        return {name: {"ok": False, "error": "Secrets 미설정"} for name in specs}

    ttl_map = {
        "kv": 120,
        "cigar_inv_bundle": 150,
        "cigar_cashflow": 180,
        "cigar_customers": 180,
        "books": 180,
        "tuition": 180,
    }

    out = {}
    to_fetch = {}

    for name, spec in specs.items():
        kind, arg = spec[0], spec[1]
        ck = (url, kind, str(arg) if arg is not None else "")
        if not force:
            hit, val = _cache_get(ck, ttl_map.get(kind, 120))
            if hit:
                out[name] = {"ok": True, "data": val}
                continue
        to_fetch[name] = (kind, arg, ck)

    if not to_fetch:
        return out

    def _run_one(kind: str, arg):
        if kind == "kv":
            return _raw_get(url, token, "get_kv", {"key": str(arg)}, timeout=20).get("data")
        if kind == "cigar_inv_bundle":
            res = _raw_get(url, token, "get_cigar_inv", timeout=20)
            return {"items": res.get("items", []), "hasMetaCols": res.get("hasMetaCols")}
        if kind == "cigar_cashflow":
            return _raw_get(url, token, "get_cigar_cashflow", timeout=20)
        if kind == "cigar_customers":
            return _raw_get(url, token, "get_cigar_customers", timeout=20)
        if kind == "books":
            return _raw_get(url, token, "get_books", timeout=20)
        if kind == "tuition":
            return _raw_get(url, token, "get_tuition", {"year": int(arg)}, timeout=20)
        raise RuntimeError(f"Unsupported parallel kind: {kind}")

    with ThreadPoolExecutor(max_workers=min(6, len(to_fetch))) as ex:
        futs = {name: ex.submit(_run_one, kind, arg) for name, (kind, arg, _) in to_fetch.items()}
        for name, fut in futs.items():
            _, _, ck = to_fetch[name]
            try:
                val = fut.result()
                _cache_set(ck, val)
                out[name] = {"ok": True, "data": copy.deepcopy(val)}
            except Exception as e:
                out[name] = {"ok": False, "error": str(e)}

    return out


# ==============================================================================
# 공개 API (기존 시그니처 100% 호환 + 키별 캐시 즉시 갱신/무효화)
# ==============================================================================
def get_kv(key: str, force: bool = False):
    url, token = _get_creds()
    k_str = str(key)
    ck = (url, "kv", k_str)
    if not force:
        hit, val = _cache_get(ck, 120)
        if hit:
            return val
    val = _raw_get(url, token, "get_kv", {"key": k_str}, timeout=20).get("data")
    _cache_set(ck, val)
    return copy.deepcopy(val)


def set_kv(key: str, data) -> dict:
    url, token = _get_creds()
    k_str = str(key)
    res = _raw_post(url, token, {"action": "set_kv", "key": k_str, "data": data}, timeout=25)
    _cache_set((url, "kv", k_str), data)
    if k_str in ("deposit_config", "deposit_queue", "book_requests", "cigar_orders"):
        _cache_delete_prefix("deposit_bundle")
    return res


def get_cigar_inv(force: bool = False) -> list:
    return get_cigar_inv_bundle(force=force).get("items", [])


def get_cigar_inv_bundle(force: bool = False) -> dict:
    url, token = _get_creds()
    ck = (url, "cigar_inv_bundle", "")
    if not force:
        hit, val = _cache_get(ck, 150)
        if hit:
            return val
    res = _raw_get(url, token, "get_cigar_inv", timeout=20)
    val = {"items": res.get("items", []), "hasMetaCols": res.get("hasMetaCols")}
    _cache_set(ck, val)
    return copy.deepcopy(val)


def update_cigar_item(
    brand: str,
    name: str,
    qty: int | None = None,
    is_incoming: bool | None = None,
    last_purchase_date=_UNSET,
    last_purchase_qty=_UNSET,
    source=_UNSET,
) -> dict:
    url, token = _get_creds()
    payload = {"action": "update_cigar_item", "brand": brand, "name": name}
    if qty is not None:
        payload["qty"] = int(qty)
    if is_incoming is not None:
        payload["isIncoming"] = bool(is_incoming)
    if last_purchase_date is not _UNSET:
        payload["lastPurchaseDate"] = str(last_purchase_date or "").strip()
    if last_purchase_qty is not _UNSET:
        payload["lastPurchaseQty"] = None if (last_purchase_qty is None or last_purchase_qty == "") else int(last_purchase_qty)
    if source is not _UNSET:
        payload["source"] = str(source or "").strip()
    res = _raw_post(url, token, payload, timeout=25)
    _cache_delete((url, "cigar_inv_bundle", ""))
    return res


def get_cigar_cashflow(force: bool = False) -> dict:
    url, token = _get_creds()
    ck = (url, "cigar_cashflow", "")
    if not force:
        hit, val = _cache_get(ck, 180)
        if hit:
            return val
    val = _raw_get(url, token, "get_cigar_cashflow", timeout=20)
    _cache_set(ck, val)
    return copy.deepcopy(val)


def get_cigar_customers(force: bool = False) -> dict:
    url, token = _get_creds()
    ck = (url, "cigar_customers", "")
    if not force:
        hit, val = _cache_get(ck, 180)
        if hit:
            return val
    val = _raw_get(url, token, "get_cigar_customers", timeout=20)
    _cache_set(ck, val)
    return copy.deepcopy(val)


def record_cigar_sale(
    sale_date: str,
    total_amount: int,
    items: list[dict],
    customer: dict | None = None,
    summary_note: str = "",
    cigar_order_id: str = "",
) -> dict:
    url, token = _get_creds()
    payload = {
        "action": "record_cigar_sale",
        "saleDate": str(sale_date).strip(),
        "totalAmount": int(total_amount),
        "items": items or [],
        "customer": customer,
        "summaryNote": str(summary_note or "").strip(),
    }
    if cigar_order_id:
        payload["cigarOrderId"] = str(cigar_order_id).strip()
    res = _raw_post(url, token, payload, timeout=25)
    _cache_delete(
        (url, "cigar_inv_bundle", ""),
        (url, "cigar_cashflow", ""),
        (url, "cigar_customers", ""),
        (url, "kv", "cigar_orders"),
    )
    _cache_delete_prefix("deposit_bundle")
    return res


def record_cigar_purchase(
    purchase_date: str,
    amount_krw: int,
    vendor: str,
    note: str = "",
    purchase_id: str = "",
) -> dict:
    """해외 시가 직구 매입 내역을 '시가샵' 시트 '매입' 탭에 1행 추가하고 대기함 항목을 완료 처리."""
    url, token = _get_creds()
    payload = {
        "action": "record_cigar_purchase",
        "purchaseDate": str(purchase_date or "").strip(),
        "amountKrw": int(amount_krw or 0),
        "vendor": str(vendor or "").strip(),
        "note": str(note or "").strip(),
    }
    if purchase_id:
        payload["purchaseId"] = str(purchase_id).strip()
    res = _raw_post(url, token, payload, timeout=25)
    _cache_delete((url, "cigar_cashflow", ""), (url, "kv", "cigar_purchases"))
    return res


def add_cigar_customer(name: str, phone: str, initial_amount: int = 0, note: str = "") -> dict:
    url, token = _get_creds()
    res = _raw_post(url, token, {
        "action": "add_cigar_customer",
        "name": str(name).strip(),
        "phone": str(phone).strip(),
        "initialAmount": int(initial_amount or 0),
        "note": str(note or "").strip(),
    }, timeout=25)
    _cache_delete((url, "cigar_customers", ""))
    _cache_delete_prefix("deposit_bundle")
    return res


def seed_cigar_meta(overwrite: bool = False) -> dict:
    url, token = _get_creds()
    res = _raw_post(url, token, {"action": "seed_cigar_meta", "overwrite": bool(overwrite)}, timeout=25)
    _cache_delete((url, "cigar_inv_bundle", ""))
    return res


def get_books(force: bool = False) -> dict:
    url, token = _get_creds()
    ck = (url, "books", "")
    if not force:
        hit, val = _cache_get(ck, 180)
        if hit:
            return val
    val = _raw_get(url, token, "get_books", timeout=20)
    _cache_set(ck, val)
    return copy.deepcopy(val)


def sync_books(books: list, sales: list | None = None) -> dict:
    url, token = _get_creds()
    payload = {"action": "sync_books", "books": books}
    if sales is not None:
        payload["sales"] = sales
    res = _raw_post(url, token, payload, timeout=25)
    _cache_delete((url, "books", ""), (url, "kv", "book_sales"))
    _cache_delete_prefix("deposit_bundle")
    return res


def record_book_sale(
    sale_date: str,
    amount: int,
    student: str = "",
    book_title: str = "",
    book_grade: str = "",
    book_id: int = 0,
    remove_from_inventory: bool = True,
    request_id: str = "",
    note: str = "",
) -> dict:
    url, token = _get_creds()
    res = _raw_post(url, token, {
        "action": "record_book_sale",
        "saleDate": str(sale_date or "").strip(),
        "amount": int(amount or 0),
        "student": str(student or "").strip(),
        "bookTitle": str(book_title or "").strip(),
        "bookGrade": str(book_grade or "").strip().upper(),
        "bookId": int(book_id or 0),
        "removeFromInventory": bool(remove_from_inventory),
        "requestId": str(request_id or "").strip(),
        "note": str(note or "").strip(),
    }, timeout=25)
    _cache_delete((url, "books", ""), (url, "kv", "book_requests"), (url, "kv", "book_sales"))
    _cache_delete_prefix("deposit_bundle")
    return res


def undo_book_sale(
    sale_date: str,
    amount: int,
    restore_book: dict | None = None,
    request_id: str = "",
) -> dict:
    url, token = _get_creds()
    res = _raw_post(url, token, {
        "action": "undo_book_sale",
        "saleDate": str(sale_date or "").strip(),
        "amount": int(amount or 0),
        "restoreBook": restore_book,
        "requestId": str(request_id or "").strip(),
    }, timeout=25)
    _cache_delete((url, "books", ""), (url, "kv", "book_requests"), (url, "kv", "book_sales"))
    _cache_delete_prefix("deposit_bundle")
    return res


def get_tuition(year: int, force: bool = False) -> dict:
    url, token = _get_creds()
    y = int(year)
    ck = (url, "tuition", str(y))
    if not force:
        hit, val = _cache_get(ck, 180)
        if hit:
            return val
    val = _raw_get(url, token, "get_tuition", {"year": y}, timeout=20)
    _cache_set(ck, val)
    return copy.deepcopy(val)


def update_tuition(
    year: int,
    row_num: int,
    month: int,
    status: str,
    note: str = "",
    expected_name: str = "",
) -> dict:
    url, token = _get_creds()
    y = int(year)
    payload = {
        "action": "update_tuition",
        "year": y,
        "rowNum": int(row_num),
        "month": int(month),
        "status": str(status or "").strip().upper(),
        "note": str(note or "").strip(),
    }
    if expected_name:
        payload["expectedName"] = str(expected_name).strip()
    res = _raw_post(url, token, payload, timeout=25)
    _cache_delete((url, "tuition", str(y)), (url, "deposit_bundle", str(y)))
    return res


def _fetch_deposit_bundle_parallel(url: str, token: str, year: int) -> dict:
    """Apps Script 구버전 폴백: 6개 GET 요청을 병렬 실행해 직렬 대비 약 3배 단축."""
    tasks = {
        "config": ("get_kv", {"key": "deposit_config"}),
        "queue": ("get_kv", {"key": "deposit_queue"}),
        "bookRequests": ("get_kv", {"key": "book_requests"}),
        "booksRes": ("get_books", None),
        "tuition": ("get_tuition", {"year": int(year)}),
        "cigarCustomers": ("get_cigar_customers", None),
    }
    results = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        fut_map = {
            name: ex.submit(_raw_get, url, token, act, prm, 20)
            for name, (act, prm) in tasks.items()
        }
        for name, fut in fut_map.items():
            try:
                results[name] = fut.result()
            except Exception:
                results[name] = {}

    books_res = results.get("booksRes") or {}
    return {
        "ok": True,
        "fallback": True,
        "config": (results.get("config") or {}).get("data"),
        "queue": (results.get("queue") or {}).get("data") or [],
        "bookRequests": (results.get("bookRequests") or {}).get("data") or [],
        "books": books_res.get("books") or [],
        "monthlyFlow": books_res.get("monthlyFlow") or [],
        "tuition": results.get("tuition") or {"year": int(year), "exists": False, "items": []},
        "cigarCustomers": results.get("cigarCustomers") or {"configured": False, "customers": []},
    }


def get_deposit_bundle(year: int, force: bool = False) -> dict:
    """입금 자동화 화면 전체 데이터(6종)를 1회 호출로 일괄 로드하고 개별 캐시도 함께 채움."""
    url, token = _get_creds()
    y = int(year)
    ck = (url, "deposit_bundle", str(y))
    if not force:
        hit, val = _cache_get(ck, 120)
        if hit:
            return val
    try:
        val = _raw_get(url, token, "get_deposit_bundle", {"year": y}, timeout=25)
    except RuntimeError as e:
        if "Unknown action" not in str(e):
            raise
        val = _fetch_deposit_bundle_parallel(url, token, y)
    _cache_set(ck, val)
    # 타 탭에서도 재사용 가능하도록 개별 캐시에도 함께 워밍
    if isinstance(val, dict):
        if val.get("tuition") is not None:
            _cache_set((url, "tuition", str(y)), val["tuition"])
        if isinstance(val.get("cigarCustomers"), dict) and val["cigarCustomers"].get("configured") is not False:
            _cache_set((url, "cigar_customers", ""), val["cigarCustomers"])
    return copy.deepcopy(val)


def get_deposit_quick() -> dict:
    """입금 대기함 + 교재 문자 예약만 초고속 1회 조회 (캐시 미사용, 실시간)."""
    url, token = _get_creds()
    try:
        res = _raw_get(url, token, "get_deposit_quick", timeout=15)
        _cache_delete_prefix("deposit_bundle")
        if isinstance(res.get("queue"), list):
            _cache_set((url, "kv", "deposit_queue"), res["queue"])
        if isinstance(res.get("bookRequests"), list):
            _cache_set((url, "kv", "book_requests"), res["bookRequests"])
        if isinstance(res.get("cigarOrders"), list):
            _cache_set((url, "kv", "cigar_orders"), res["cigarOrders"])
        return res
    except RuntimeError as e:
        if "Unknown action" not in str(e):
            raise
        with ThreadPoolExecutor(max_workers=2) as ex:
            f_q = ex.submit(_raw_get, url, token, "get_kv", {"key": "deposit_queue"}, 15)
            f_b = ex.submit(_raw_get, url, token, "get_kv", {"key": "book_requests"}, 15)
            return {
                "ok": True,
                "fallback": True,
                "queue": (f_q.result() or {}).get("data") or [],
                "bookRequests": (f_b.result() or {}).get("data") or [],
            }


def ingest_deposit(bank: str, title: str, text: str, dry_run: bool = False) -> dict:
    url, token = _get_creds()
    res = _raw_post(url, token, {
        "action": "ingest_deposit",
        "bank": str(bank or "").strip(),
        "title": str(title or "").strip(),
        "text": str(text or "").strip(),
        "dryRun": bool(dry_run),
    }, timeout=25)
    if not dry_run:
        _cache_delete((url, "kv", "deposit_queue"), (url, "kv", "book_requests"), (url, "books", ""))
        _cache_delete_prefix("tuition")
        _cache_delete_prefix("deposit_bundle")
    return res


def ingest_book_sms(
    contact: str,
    text: str,
    phone: str = "",
    student: str = "",
    book_title: str = "",
    book_grade: str = "",
    book_id: int = 0,
    amount: int = 0,
    dry_run: bool = False,
) -> dict:
    url, token = _get_creds()
    payload = {
        "action": "ingest_book_sms",
        "contact": str(contact or "").strip(),
        "phone": str(phone or "").strip(),
        "text": str(text or "").strip(),
        "dryRun": bool(dry_run),
    }
    if student:
        payload["student"] = str(student).strip()
    if book_title:
        payload["bookTitle"] = str(book_title).strip()
    if book_grade:
        payload["bookGrade"] = str(book_grade).strip().upper()
    if book_id:
        payload["bookId"] = int(book_id)
    if amount:
        payload["amount"] = int(amount)
    res = _raw_post(url, token, payload, timeout=25)
    if not dry_run:
        _cache_delete((url, "kv", "book_requests"))
        _cache_delete_prefix("deposit_bundle")
    return res


def ingest_cigar_order(
    contact: str = "",
    text: str = "",
    phone: str = "",
    customer_name: str = "",
    amount: int = 0,
    dry_run: bool = False,
) -> dict:
    url, token = _get_creds()
    payload = {
        "action": "ingest_cigar_order",
        "contact": str(contact or "").strip(),
        "phone": str(phone or "").strip(),
        "text": str(text or "").strip(),
        "dryRun": bool(dry_run),
    }
    if customer_name:
        payload["customerName"] = str(customer_name).strip()
    if amount:
        payload["amount"] = int(amount)
    res = _raw_post(url, token, payload, timeout=25)
    if not dry_run:
        _cache_delete((url, "kv", "cigar_orders"))
        _cache_delete_prefix("deposit_bundle")
    return res


def ingest_cigar_purchase(
    app: str = "",
    title: str = "",
    text: str = "",
    dry_run: bool = False,
) -> dict:
    url, token = _get_creds()
    res = _raw_post(url, token, {
        "action": "ingest_cigar_purchase",
        "app": str(app or "").strip(),
        "title": str(title or "").strip(),
        "text": str(text or "").strip(),
        "dryRun": bool(dry_run),
    }, timeout=25)
    if not dry_run:
        _cache_delete((url, "kv", "cigar_purchases"))
    return res


def ingest_clipboard(
    text: str,
    contact: str = "",
    phone: str = "",
    dry_run: bool = False,
) -> dict:
    """만능 클립보드 원클릭 예약 (교재비 · 시가 품목 · 해외 직구 결제 자동 라우팅)."""
    url, token = _get_creds()
    res = _raw_post(url, token, {
        "action": "ingest_clipboard",
        "text": str(text or "").strip(),
        "contact": str(contact or "").strip(),
        "phone": str(phone or "").strip(),
        "dryRun": bool(dry_run),
    }, timeout=25)
    if not dry_run:
        _cache_delete(
            (url, "kv", "book_requests"),
            (url, "kv", "cigar_orders"),
            (url, "kv", "cigar_purchases"),
        )
        _cache_delete_prefix("deposit_bundle")
    return res
