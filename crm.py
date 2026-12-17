"""Thin client for the CRM sandbox API."""
import time

import requests

import config


class CRMError(Exception):
    pass


class CRM:
    def __init__(self, api_url: str = config.API_URL, token: str | None = None):
        self.api_url = api_url
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token or config.api_token()}"

    def _request(self, method: str, path: str, **kwargs) -> dict:
        url = f"{self.api_url}{path}"
        for attempt in range(4):
            resp = self.session.request(method, url, timeout=30, **kwargs)
            # Retry only transient errors; never retry a 4xx (it would fail the same way).
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(2 ** attempt)
                continue
            if not resp.ok:
                raise CRMError(f"{method} {path} -> {resp.status_code}: {resp.text[:300]}")
            return resp.json()
        raise CRMError(f"{method} {path} failed after retries")

    def _list_all(self, path: str, **params) -> list[dict]:
        rows, page = [], 1
        while True:
            data = self._request("GET", path, params={**params, "page": page, "page_size": 100})
            rows.extend(data["data"])
            if not data["data"] or len(rows) >= data.get("total", 0):
                return rows
            page += 1

    def list_accounts(self, **filters) -> list[dict]:
        return self._list_all("/accounts", **filters)

    def list_contacts(self, **filters) -> list[dict]:
        return self._list_all("/contacts", **filters)

    def get_account(self, account_id: str) -> dict:
        data = self._request("GET", f"/accounts/{account_id}")
        return data.get("data", data)

    def update_account(self, account_id: str, fields: dict) -> dict:
        return self._request("PATCH", f"/accounts/{account_id}", json=fields)

    def create_account(self, fields: dict) -> str:
        data = self._request("POST", "/accounts", json=fields)
        account_id = data.get("account_id") or (data.get("data") or {}).get("account_id")
        if not account_id:
            raise CRMError(f"Create returned no account_id: {data}")
        return account_id
