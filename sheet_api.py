import copy
from concurrent.futures import ThreadPoolExecutor
import requests
from requests.adapters import HTTPAdapter
import streamlit as st

_UNSET = object()


def is_configured() -> bool:
    return bool(st.secrets.get("BRIDGE_URL", "").strip() and st.secrets.get("BRIDGE_TOKEN", "").strip())


def _get_creds() -> tuple[str, str]:
    url = st.secrets.get("BRIDGE_URL", "").strip()
    token = st.secrets.get("BRIDGE_TOKEN", "").strip()
    return url, token


@st.cache_resource
def _get_http_session() -> requests.Session:
    """HTTP Keep-Alive 연결 풀 재사용으로 매 요청 TCP/TLS 핸드셰이크 시간 단축."""
    sess = requests.Session()
    adapter = HTTPAdapter(pool_connections=10, pool_maxsize=10)
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    return sess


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
    """스레드 안전한 저수준 GET 호출 (워커 스레드에서도 st.secrets 미참조)."""
    if not url or not token:
        raise RuntimeError("Streamlit Secrets에 BRIDGE_URL과 BRIDGE_TOKEN이 설정되지 않았습니다.")
    q = {"action": action, "token": token}
    if params:
        q.update(params)
    try:
        res = _get_http_session().get(url, params=q, timeout=timeout)
    except requests.RequestException as e:
        raise RuntimeError(f"구글 시트 연결 실패 (GET {action}): {e}") from e
    return _parse_json_response(res, f"GET {action}")


def bridge_get(action: str, params: dict | None = None) -> dict:
    url, token = _get_creds()
    return _raw_get(url, token, action, params=params, timeout=20)


def bridge_post(payload: dict) -> dict:
    url, token = _get_creds()
    if not url or not token:
        raise RuntimeError("Streamlit Secrets에 BRIDGE_URL과 BRIDGE_TOKEN이 설정되지 않았습니다.")
    body = dict(payload)
    body["token"] = token
    action = str(body.get("action", "unknown"))
    try:
        res = _get_http_session().post(
            url,
            json=body,
            headers={"Content-Type": "text/plain;charset=utf-8"},
            timeout=25,
        )
    except requests.RequestException as e:
        raise RuntimeError(f"구글 시트 저장 통신 실패 (POST {action}): {e}") from e
    return _parse_json_response(res, f"POST {action}")


# ==============================================================================
# 서버 캐시 레이어 (브라우저 F5 / 탭 전환 시 즉시 응답, 쓰기·새로고침 시 자동 무효화)
# ==============================================================================
@st.cache_data(ttl=90, show_spinner=False)
def _cached_get_kv(url: str, token: str, key: str):
    return _raw_get(url, token, "get_kv", {"key": key}).get("data")


@st.cache_data(ttl=120, show_spinner=False)
def _cached_get_cigar_inv_bundle(url: str, token: str) -> dict:
    res = _raw_get(url, token, "get_cigar_inv")
    return {"items": res.get("items", []), "hasMetaCols": res.get("hasMetaCols")}


@st.cache_data(ttl=180, show_spinner=False)
def _cached_get_cigar_cashflow(url: str, token: str) -> dict:
    return _raw_get(url, token, "get_cigar_cashflow")


@st.cache_data(ttl=180, show_spinner=False)
def _cached_get_cigar_customers(url: str, token: str) -> dict:
    return _raw_get(url, token, "get_cigar_customers")


@st.cache_data(ttl=180, show_spinner=False)
def _cached_get_books(url: str, token: str) -> dict:
    return _raw_get(url, token, "get_books")


@st.cache_data(ttl=180, show_spinner=False)
def _cached_get_tuition(url: str, token: str, year: int) -> dict:
    return _raw_get(url, token, "get_tuition", {"year": int(year)})


@st.cache_data(ttl=120, show_spinner=False)
def _cached_get_deposit_bundle(url: str, token: str, year: int) -> dict:
    try:
        return _raw_get(url, token, "get_deposit_bundle", {"year": int(year)}, timeout=25)
    except RuntimeError as e:
        # Apps Script가 구버전(get_deposit_bundle 미배포)이면 6개 요청을 병렬 실행해 폴백
        if "Unknown action" not in str(e):
            raise
        return _fetch_deposit_bundle_parallel(url, token, year)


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


def clear_all_caches():
    for fn in (
        _cached_get_kv,
        _cached_get_cigar_inv_bundle,
        _cached_get_cigar_cashflow,
        _cached_get_cigar_customers,
        _cached_get_books,
        _cached_get_tuition,
        _cached_get_deposit_bundle,
    ):
        fn.clear()


# ==============================================================================
# 공개 API (기존 함수 시그니처 100% 호환 + 번들/경량 조회 추가)
# ==============================================================================
def get_kv(key: str, force: bool = False):
    url, token = _get_creds()
    if force:
        _cached_get_kv.clear()
    return copy.deepcopy(_cached_get_kv(url, token, str(key)))


def set_kv(key: str, data) -> dict:
    res = bridge_post({"action": "set_kv", "key": key, "data": data})
    _cached_get_kv.clear()
    _cached_get_deposit_bundle.clear()
    return res


def set_health(data: dict, daily_rows: list) -> dict:
    res = bridge_post({"action": "set_health", "data": data, "dailyRows": daily_rows})
    _cached_get_kv.clear()
    return res


def get_cigar_inv(force: bool = False) -> list:
    return get_cigar_inv_bundle(force=force).get("items", [])


def get_cigar_inv_bundle(force: bool = False) -> dict:
    url, token = _get_creds()
    if force:
        _cached_get_cigar_inv_bundle.clear()
    return copy.deepcopy(_cached_get_cigar_inv_bundle(url, token))


def update_cigar_item(
    brand: str,
    name: str,
    qty: int | None = None,
    is_incoming: bool | None = None,
    last_purchase_date=_UNSET,
    last_purchase_qty=_UNSET,
    source=_UNSET,
) -> dict:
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
    res = bridge_post(payload)
    _cached_get_cigar_inv_bundle.clear()
    return res


def get_cigar_cashflow(force: bool = False) -> dict:
    url, token = _get_creds()
    if force:
        _cached_get_cigar_cashflow.clear()
    return copy.deepcopy(_cached_get_cigar_cashflow(url, token))


def get_cigar_customers(force: bool = False) -> dict:
    url, token = _get_creds()
    if force:
        _cached_get_cigar_customers.clear()
    return copy.deepcopy(_cached_get_cigar_customers(url, token))


def record_cigar_sale(
    sale_date: str,
    total_amount: int,
    items: list[dict],
    customer: dict | None = None,
    summary_note: str = "",
) -> dict:
    payload = {
        "action": "record_cigar_sale",
        "saleDate": str(sale_date).strip(),
        "totalAmount": int(total_amount),
        "items": items or [],
        "customer": customer,
        "summaryNote": str(summary_note or "").strip(),
    }
    res = bridge_post(payload)
    _cached_get_cigar_inv_bundle.clear()
    _cached_get_cigar_cashflow.clear()
    _cached_get_cigar_customers.clear()
    _cached_get_deposit_bundle.clear()
    return res


def add_cigar_customer(name: str, phone: str, initial_amount: int = 0, note: str = "") -> dict:
    res = bridge_post({
        "action": "add_cigar_customer",
        "name": str(name).strip(),
        "phone": str(phone).strip(),
        "initialAmount": int(initial_amount or 0),
        "note": str(note or "").strip(),
    })
    _cached_get_cigar_customers.clear()
    _cached_get_deposit_bundle.clear()
    return res


def seed_cigar_meta(overwrite: bool = False) -> dict:
    res = bridge_post({"action": "seed_cigar_meta", "overwrite": bool(overwrite)})
    _cached_get_cigar_inv_bundle.clear()
    return res


def get_books(force: bool = False) -> dict:
    url, token = _get_creds()
    if force:
        _cached_get_books.clear()
    return copy.deepcopy(_cached_get_books(url, token))


def sync_books(books: list, sales: list | None = None) -> dict:
    payload = {"action": "sync_books", "books": books}
    if sales is not None:
        payload["sales"] = sales
    res = bridge_post(payload)
    _cached_get_books.clear()
    _cached_get_kv.clear()
    _cached_get_deposit_bundle.clear()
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
    res = bridge_post({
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
    })
    _cached_get_books.clear()
    _cached_get_kv.clear()
    _cached_get_deposit_bundle.clear()
    return res


def undo_book_sale(
    sale_date: str,
    amount: int,
    restore_book: dict | None = None,
    request_id: str = "",
) -> dict:
    res = bridge_post({
        "action": "undo_book_sale",
        "saleDate": str(sale_date or "").strip(),
        "amount": int(amount or 0),
        "restoreBook": restore_book,
        "requestId": str(request_id or "").strip(),
    })
    _cached_get_books.clear()
    _cached_get_kv.clear()
    _cached_get_deposit_bundle.clear()
    return res


def get_tuition(year: int, force: bool = False) -> dict:
    url, token = _get_creds()
    if force:
        _cached_get_tuition.clear()
    return copy.deepcopy(_cached_get_tuition(url, token, int(year)))


def update_tuition(
    year: int,
    row_num: int,
    month: int,
    status: str,
    note: str = "",
    expected_name: str = "",
) -> dict:
    payload = {
        "action": "update_tuition",
        "year": int(year),
        "rowNum": int(row_num),
        "month": int(month),
        "status": str(status or "").strip().upper(),
        "note": str(note or "").strip(),
    }
    if expected_name:
        payload["expectedName"] = str(expected_name).strip()
    res = bridge_post(payload)
    _cached_get_tuition.clear()
    _cached_get_deposit_bundle.clear()
    return res


def get_deposit_bundle(year: int, force: bool = False) -> dict:
    """입금 자동화 화면 전체 데이터(6종)를 1회 호출로 일괄 로드."""
    url, token = _get_creds()
    if force:
        _cached_get_deposit_bundle.clear()
    return copy.deepcopy(_cached_get_deposit_bundle(url, token, int(year)))


def get_deposit_quick() -> dict:
    """입금 대기함 + 교재 문자 예약만 초고속 1회 조회 (캐시 미사용, 실시간)."""
    url, token = _get_creds()
    try:
        res = _raw_get(url, token, "get_deposit_quick", timeout=15)
        _cached_get_deposit_bundle.clear()
        return res
    except RuntimeError as e:
        if "Unknown action" not in str(e):
            raise
        # Apps Script 구버전 폴백: 2개 KV만 병렬 조회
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
    res = bridge_post({
        "action": "ingest_deposit",
        "bank": str(bank or "").strip(),
        "title": str(title or "").strip(),
        "text": str(text or "").strip(),
        "dryRun": bool(dry_run),
    })
    if not dry_run:
        _cached_get_kv.clear()
        _cached_get_tuition.clear()
        _cached_get_books.clear()
        _cached_get_deposit_bundle.clear()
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
    res = bridge_post(payload)
    if not dry_run:
        _cached_get_kv.clear()
        _cached_get_deposit_bundle.clear()
    return res
