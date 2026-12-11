import json
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import streamlit as st

try:
    import gspread
    from google.oauth2.service_account import Credentials
except Exception:
    gspread = None
    Credentials = None

SHEET_USERS = "Users"
SHEET_PENDING = "pending_members"
SHEET_DOMAINS = "Domains"
SHEET_CONTRACTS = "회사별_계약현황"
SHEET_OTP_LOGS = "OTP_Logs"

FREE_PASS_DAYS = 5
FREE_PASS_LIMIT = 30
PERSONAL_ANNUAL_DAYS = 365
COMPANY_REAUTH_DAYS = 30

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


def _now_kst() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Seoul"))
    except Exception:
        return datetime.now()


def _now_str() -> str:
    return _now_kst().strftime("%Y-%m-%d %H:%M:%S")


def _today_str() -> str:
    return _now_kst().strftime("%Y-%m-%d")


def _get_secret(key: str, default: str = "") -> str:
    try:
        if key in st.secrets:
            val = st.secrets[key]
            if val is not None and str(val).strip() != "":
                return str(val).strip()
    except Exception:
        pass
    env_val = os.getenv(key, "")
    return env_val.strip() if env_val else default


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def extract_domain(email: str) -> str:
    clean = normalize_email(email)
    if "@" not in clean:
        return ""
    return clean.split("@", 1)[1].strip().lower()


def is_admin_email(email: str) -> bool:
    clean = normalize_email(email)
    if not clean:
        return False
    admin_raw = _get_secret("ADMIN_EMAILS", "dooroodroo@gmail.com,callonus@hanmail.net")
    admins = [e.strip().lower() for e in admin_raw.split(",") if e.strip()]
    return clean in admins


def _parse_date(val: Any) -> Optional[datetime]:
    if not val:
        return None
    s = str(val).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            dt = datetime.strptime(s[:19], fmt)
            try:
                from zoneinfo import ZoneInfo
                return dt.replace(tzinfo=ZoneInfo("Asia/Seoul"))
            except Exception:
                return dt
        except ValueError:
            continue
    return None


def _is_truthy(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val or "").strip().upper() in ("TRUE", "1", "YES", "Y", "활성", "완료", "확인")


def _get_spreadsheet():
    if gspread is None or Credentials is None:
        raise RuntimeError("gspread 또는 google-auth 패키지가 설치되어 있지 않습니다.")

    sheet_id = _get_secret("FTI_SHEET_ID", "")
    if not sheet_id:
        raise RuntimeError("FTI_SHEET_ID 설정이 누락되었습니다.")

    sa_json_str = _get_secret("GCP_SERVICE_ACCOUNT_JSON", "")
    sa_file = _get_secret("GCP_SERVICE_ACCOUNT_FILE", "")

    creds = None
    if sa_json_str:
        info = json.loads(sa_json_str)
        creds = Credentials.from_service_account_info(info, scopes=SCOPES)
    elif "gcp_service_account" in st.secrets:
        info = dict(st.secrets["gcp_service_account"])
        creds = Credentials.from_service_account_info(info, scopes=SCOPES)
    elif sa_file and os.path.exists(sa_file):
        creds = Credentials.from_service_account_file(sa_file, scopes=SCOPES)
    else:
        raise RuntimeError("서비스 계정 인증 정보(GCP_SERVICE_ACCOUNT_JSON 또는 gcp_service_account)가 없습니다.")

    gc = gspread.authorize(creds)
    return gc.open_by_key(sheet_id)


def _get_ws(sheet_name: str):
    ss = _get_spreadsheet()
    return ss.worksheet(sheet_name)


def append_otp_log(
    user_email: str,
    plan_type: str = "",
    action: str = "",
    result: str = "",
    note: str = "",
) -> None:
    try:
        ws = _get_ws(SHEET