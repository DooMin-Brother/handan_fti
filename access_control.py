from datetime import date, datetime, timedelta
from typing import Any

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


def _parse_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(str(val).strip()))
    except Exception:
        return default


def evaluate_and_sync_access(
    domains_ws: Any,
    users_ws: Any,
    user_email: str,
    user_name: str = "",
    company_name: str = "",
    phone: str = "",
) -> dict[str, Any]:
    clean_email = (user_email or "").strip().lower()
    domain = clean_email.split("@")[-1].strip().lower() if "@" in clean_email else ""
    now_dt = datetime.now()
    today = now_dt.date()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M")

    # 1) Domains 시트에서 기업 연간 계약 도메인 확인
    if domains_ws is not None and domain and domain not in PUBLIC_FREE_DOMAINS:
        try:
            domain_records = domains_ws.get_all_records()
        except Exception:
            domain_records = []

        for d_rec in domain_records:
            d_name = str(d_rec.get("email_domain", "")).strip().lower()
            if d_name == domain and _parse_bool(d_rec.get("plan_active", False)):
                exp_date = _parse_date(d_rec.get("expire_date"))
                if exp_date is None or today <= exp_date:
                    d_company = str(d_rec.get("company_name", "")).strip() or company_name or domain
                    return {
                        "allowed": True,
                        "plan_type": "company_annual",
                        "company_name": d_company,
                        "expire_date": exp_date.isoformat() if exp_date else "",
                        "status_badge": "기업 연간 멤버십",
                    }

    # 2) Users 시트에서 개별 사용자 확인 및 동기화
    try:
        headers = users_ws.row_values(1)
        records = users_ws.get_all_records()
    except Exception:
        return {
            "allowed": True,
            "plan_type": "free",
            "company_name": company_name,
            "expire_date": "",
            "status_badge": "무료사용",
        }

    col_map = {str(h).strip().lower(): i for i, h in enumerate(headers, start=1)}
    matched_row: int | None = None
    matched_rec: dict[str, Any] | None = None

    for idx, rec in enumerate(records, start=2):
        if str(rec.get("user_email", "")).strip().lower() == clean_email:
            matched_row = idx
            matched_rec = rec
            break

    def _update_cell(col_name: str, val: Any) -> None:
        if matched_row is None:
            return
        c_idx = col_map.get(col_name.lower())
        if c_idx is not None:
            try:
                users_ws.update_cell(matched_row, c_idx, val)
            except Exception:
                pass

    # 미등록 사용자인 경우 신규 무료 패스 1회 부여
    if matched_rec is None:
        pass_end = today + timedelta(days=FREE_PASS_DAYS - 1)
        row_vals = []
        for h in headers:
            k = str(h).strip().lower()
            if k == "user_email":
                row_vals.append(clean_email)
            elif k == "company_name":
                row_vals.append(company_name)
            elif k == "user_name":
                row_vals.append(user_name)
            elif k == "phone":
                row_vals.append(phone)
            elif k == "plan_type":
                row_vals.append("free")
            elif k == "pass_count":
                row_vals.append(1)
            elif k == "current_pass_start":
                row_vals.append(today.isoformat())
            elif k == "last_login":
                row_vals.append(now_str)
            elif k == "email_domain":
                row_vals.append(domain)
            else:
                row_vals.append("")
        try:
            users_ws.append_row(row_vals, value_input_option="USER_ENTERED")
        except Exception:
            pass
        return {
            "allowed": True,
            "plan_type": "free",
            "company_name": company_name,
            "expire_date": pass_end.isoformat(),
            "status_badge": f"무료사용 (1/{FREE_PASS_MAX_COUNT}회)",
        }

    # 기존 등록 사용자 처리
    rec_company = str(matched_rec.get("company_name", "")).strip() or company_name
    plan_type = str(matched_rec.get("plan_type", "")).strip().lower() or "free"
    _update_cell("last_login", now_str)

    # 유료(연간/개인/관리자) 사용자
    if plan_type in {"paid", "annual", "company_annual", "personal_annual", "admin", "vip"}:
        exp_date = _parse_date(matched_rec.get("paid_expire_date") or matched_rec.get("expire_date"))
        if exp_date is not None and today > exp_date:
            return {
                "allowed": False,
                "plan_type": plan_type,
                "company_name": rec_company,
                "expire_date": exp_date.isoformat(),
                "status_badge": f"유료 이용 기간 만료 ({exp_date.isoformat()})",
            }
        return {
            "allowed": True,
            "plan_type": plan_type,
            "company_name": rec_company,
            "expire_date": exp_date.isoformat() if exp_date else "",
            "status_badge": "연간 멤버십",
        }

    # 무료 사용자: 5일 패스 / 최대 30회 체크
    pass_count = _parse_int(matched_rec.get("pass_count"), default=0)
    pass_start = _parse_date(matched_rec.get("current_pass_start"))

    if pass_start is None:
        pass_count = max(1, pass_count)
        pass_start = today
        _update_cell("pass_count", pass_count)
        _update_cell("current_pass_start", pass_start.isoformat())

    pass_end = pass_start + timedelta(days=FREE_PASS_DAYS - 1)

    if today > pass_end:
        if pass_count >= FREE_PASS_MAX_COUNT:
            return {
                "allowed": False,
                "plan_type": "free",
                "company_name": rec_company,
                "expire_date": pass_end.isoformat(),
                "status_badge": f"무료 사용 한도({FREE_PASS_MAX_COUNT}회)를 모두 사용했습니다. 연간 멤버십을 등록해 주세요.",
            }
        pass_count += 1
        pass_start = today
        pass_end = today + timedelta(days=FREE_PASS_DAYS - 1)
        _update_cell("pass_count", pass_count)
        _update_cell("current_pass_start", pass_start.isoformat())

    return {
        "allowed": True,
        "plan_type": "free",
        "company_name": rec_company,
        "expire_date": pass_end.isoformat(),
        "status_badge": f"무료사용 ({pass_count}/{FREE_PASS_MAX_COUNT}회 · ~{pass_end.isoformat()})",
    }