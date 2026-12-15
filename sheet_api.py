import requests
import streamlit as st


def is_configured() -> bool:
    return bool(st.secrets.get("BRIDGE_URL", "").strip() and st.secrets.get("BRIDGE_TOKEN", "").strip())


def _get_creds():
    url = st.secrets.get("BRIDGE_URL", "").strip()
    token = st.secrets.get("BRIDGE_TOKEN", "").strip()
    return url, token


def bridge_get(action: str, params: dict | None = None) -> dict:
    url, token = _get_creds()
    if not url or not token:
        raise RuntimeError("Streamlit Secrets에 BRIDGE_URL과 BRIDGE_TOKEN이 설정되지 않았습니다.")
    q = {"action": action, "token": token}
    if params:
        q.update(params)
    res = requests.get(url, params=q, timeout=15)
    res.raise_for_status()
    data = res.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("error", "Apps Script GET 오류"))
    return data


def bridge_post(payload: dict) -> dict:
    url, token = _get_creds()
    if not url or not token:
        raise RuntimeError("Streamlit Secrets에 BRIDGE_URL과 BRIDGE_TOKEN이 설정되지 않았습니다.")
    body = dict(payload)
    body["token"] = token
    res = requests.post(
        url,
        json=body,
        headers={"Content-Type": "text/plain;charset=utf-8"},
        timeout=20,
    )
    res.raise_for_status()
    data = res.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("error", "Apps Script POST 오류"))
    return data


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


def update_cigar_item(brand: str, name: str, qty: int | None = None, is_incoming: bool | None = None) -> dict:
    payload = {"action": "update_cigar_item", "brand": brand, "name": name}
    if qty is not None:
        payload["qty"] = int(qty)
    if is_incoming is not None:
        payload["isIncoming"] = bool(is_incoming)
    return bridge_post(payload)


def get_books() -> dict:
    return bridge_get("get_books")


def sync_books(books: list, sales: list | None = None) -> dict:
    payload = {"action": "sync_books", "books": books}
    if sales is not None:
        payload["sales"] = sales
    return bridge_post(payload)
