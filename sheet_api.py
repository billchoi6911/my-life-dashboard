import requests
import streamlit as st

_UNSET = object()


def is_configured() -> bool:
    return bool(st.secrets.get("BRIDGE_URL", "").strip() and st.secrets.get("BRIDGE_TOKEN", "").strip())


def _get_creds():
    url = st.secrets.get("BRIDGE_URL", "").strip()
    token = st.secrets.get("BRIDGE_TOKEN", "").strip()
    return url, token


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


def bridge_get(action: str, params: dict | None = None) -> dict:
    url, token = _get_creds()
    if not url or not token:
        raise RuntimeError("Streamlit Secrets에 BRIDGE_URL과 BRIDGE_TOKEN이 설정되지 않았습니다.")
    q = {"action": action, "token": token}
    if params:
        q.update(params)
    try:
        res = requests.get(url, params=q, timeout=15)
    except requests.RequestException as e:
        raise RuntimeError(f"구글 시트 연결 실패 (GET {action}): {e}") from e
    return _parse_json_response(res, f"GET {action}")


def bridge_post(payload: dict) -> dict:
    url, token = _get_creds()
    if not url or not token:
        raise RuntimeError("Streamlit Secrets에 BRIDGE_URL과 BRIDGE_TOKEN이 설정되지 않았습니다.")
    body = dict(payload)
    body["token"] = token
    action = str(body.get("action", "unknown"))
    try:
        res = requests.post(
            url,
            json=body,
            headers={"Content-Type": "text/plain;charset=utf-8"},
            timeout=20,
        )
    except requests.RequestException as e:
        raise RuntimeError(f"구글 시트 저장 통신 실패 (POST {action}): {e}") from e
    return _parse_json_response(res, f"POST {action}")


def get_kv(key: str):
    res = bridge_get("get_kv", {"key": key})
    return res.get("data")


def set_kv(key: str, data) -> dict:
    return bridge_post({"action": "set_kv", "key": key, "data": data})


def set_health(data: dict, daily_rows: list) -> dict:
    return bridge_post({"action": "set_health", "data": data, "dailyRows": daily_rows})


def get_cigar_inv() -> list:
    res = bridge_get("get_cigar_inv")
    return res.get("items", [])


def get_cigar_inv_bundle() -> dict:
    res = bridge_get("get_cigar_inv")
    return {
        "items": res.get("items", []),
        "hasMetaCols": res.get("hasMetaCols"),  # None이면 구버전 Apps Script
    }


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
    return bridge_post(payload)


def get_cigar_cashflow() -> dict:
    return bridge_get("get_cigar_cashflow")


def get_cigar_customers() -> dict:
    return bridge_get("get_cigar_customers")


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
    return bridge_post(payload)


def add_cigar_customer(name: str, phone: str, initial_amount: int = 0, note: str = "") -> dict:
    return bridge_post({
        "action": "add_cigar_customer",
        "name": str(name).strip(),
        "phone": str(phone).strip(),
        "initialAmount": int(initial_amount or 0),
        "note": str(note or "").strip(),
    })


def seed_cigar_meta(overwrite: bool = False) -> dict:
    return bridge_post({"action": "seed_cigar_meta", "overwrite": bool(overwrite)})


def get_books() -> dict:
    return bridge_get("get_books")


def sync_books(books: list, sales: list | None = None) -> dict:
    payload = {"action": "sync_books", "books": books}
    if sales is not None:
        payload["sales"] = sales
    return bridge_post(payload)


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
    return bridge_post({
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


def undo_book_sale(
    sale_date: str,
    amount: int,
    restore_book: dict | None = None,
    request_id: str = "",
) -> dict:
    return bridge_post({
        "action": "undo_book_sale",
        "saleDate": str(sale_date or "").strip(),
        "amount": int(amount or 0),
        "restoreBook": restore_book,
        "requestId": str(request_id or "").strip(),
    })


def get_tuition(year: int) -> dict:
    return bridge_get("get_tuition", {"year": int(year)})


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
    return bridge_post(payload)


def ingest_deposit(bank: str, title: str, text: str, dry_run: bool = False) -> dict:
    return bridge_post({
        "action": "ingest_deposit",
        "bank": str(bank or "").strip(),
        "title": str(title or "").strip(),
        "text": str(text or "").strip(),
        "dryRun": bool(dry_run),
    })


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
    return bridge_post(payload)
