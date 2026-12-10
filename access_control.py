import json
import os
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from typing import Any

import streamlit as st

DEFAULT_SPREADSHEET_ID = "16TY9O7ECZ8rMSep3Lz-Fcv0DFM7pXHgSk7XrMP3HrT4"
FREE_PASS_DAYS = 5
FREE_PASS_MAX_COUNT = 30
PUBLIC_FREE_DOMAINS = {
    "gmail.com",
    "naver.com",
    "hanmail.net",
    "daum.net",
    "kakao.com",
    "nate.com",
    "hotmail.com",
    "outlook.com",
    "icloud.com",
}


def _get_webhook_url() -> str:
    try:
        if "AUTH_WEBHOOK_URL" in st.secrets:
            return str(st.secrets["AUTH_WEBHOOK_URL"]).strip()
    except Exception:
        pass
    return str(os.environ.get("AUTH_WEBHOOK_URL") or "").strip()


def _get_spreadsheet_id() -> str:
    for key in ("SPREADSHEET_ID", "ACCESS_SPREADSHEET_ID", "AUTH_SPREADSHEET_ID"):
        try:
            if key in st.secrets and str(st.secrets[key]).strip():
                return str(st.secrets[key]).strip()
        except Exception:
            pass
    return str(os.environ.get("SPREADSHEET_ID") or DEFAULT_SPREADSHEET_ID).strip()


def _load_service_account_info() -> dict[str, Any] | None:
    try:
        raw = st.secrets.get("GCP_SERVICE_ACCOUNT_JSON")
    except Exception:
        raw = None

    if not raw:
        raw = os.environ.get("GCP_SERVICE_ACCOUNT_JSON")

    if not raw:
        return None

    if isinstance(raw, dict):
        return dict(raw)

    try:
        return json.loads(str(raw))
    except Exception:
        return None


def _open_sheets() -> tuple[Any, Any] | None:
    sa_info = _load_service_account_info()
    if not sa_info:
        return None

    try:
        import gspread
        from google.oauth2.service_account import Credentials

        scopes = [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive",
        ]
        creds = Credentials.from_service_account_info(sa_info, scopes=scopes)
        client = gspread.authorize(creds)
        sh = client.open_by_key(_get_spreadsheet_id())

        users_ws = None
        domains_ws = None
        for ws in sh.worksheets():
            title_low = ws.title.strip().lower()
            if title_low == "users":
                users_ws = ws
            elif title_low == "domains":
                domains_ws = ws

        if users_ws is None:
            users_ws = sh.worksheet("Users")
        return domains_ws, users_ws
    except Exception:
        return None


def _parse_date(val: Any) -> date | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def _parse_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val).strip().upper() in {"TRUE", "1", "Y", "YES", "활성"}


def _check_registered_in_sheets(email: str) -> dict[str, Any]:
    """
    Google Sheets(Users, Domains)에서 기존 등록 여부만 먼저 확인합니다.
    - 등록된 사용자 또는 유효한 기업 도메인 계약이 있으면 registered=True
    - 시트 연결이 불가하면 registered=None (호출부에서 폴백 처리)
    """
    opened = _open_sheets()
    if opened is None:
        return {"registered": None}

    domains_ws, users_ws = opened
    clean_email = (email or "").strip().lower()
    domain = clean_email.split("@")[-1].strip().lower() if "@" in clean_email else ""
    today = datetime.now().date()

    try:
        user_records = users_ws.get_all_records()
    except Exception:
        user_records = []

    for rec in user_records: