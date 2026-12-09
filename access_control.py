from __future__ import annotations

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
    except (ValueError, TypeError):
        return default


def _parse_max_users(val: Any) -> int:
    """
    Domains 시트의 max_users 값을 해석합니다.
    - 빈칸, 0, 무제한/unlimited/제한없음 -> 0 (인원 제한 없음)
    - 양의 정수(예: 3, 7, 15) -> 해당 인원까지만 허용
    """
    if val is None:
        return 0
    raw = str(val).strip().lower()
    if raw in {"", "0", "unlimited", "무제한", "제한없음"}:
        return 0
    parsed = _parse_int(raw, default=0)
    return parsed if parsed > 0 else 0


def _notice_stage(days_left: int | None) -> str | None:
    """만료까지 남은 일수 기준 안내 단계 반환 (15일 이하 우선, 30일 이하 차순)."""
    if days_left is None or days_left < 0:
        return None
    if days_left <= 15:
        return "15d"
    if days_left <= 30:
        return "30d"
    return None


def _find_header_col(headers: list[str], name: str) -> int | None:
    target = name.strip().lower()
    for idx, h in enumerate(headers, start=1):
        if str(h).strip().lower() == target:
            return idx
    return None


def _set_cell_if_exists(ws: Any, headers: list[str], row_idx: int, col_name: str, value: Any) -> None:
    col_idx = _find_header_col(headers, col_name)
    if col_idx is not None:
        ws.update_cell(row_idx, col_idx, value)


def evaluate_and_sync_access(
    domains_ws: Any,
    users_ws: Any,
    user_email: str,
    user_name: str = "",
    company_name: str = "",
    phone: str = "",
    today: date | None = None,
) -> dict[str, Any]:
    """
    로그인 완료 후 호출하여 권한 등급, 5일 무료 패스(30회 한도), 만기 안내,
    기업 계약 인원 한도(max_users)를 판별하고 Users/Domains 시트를 갱신합니다.
    """
    now_dt = datetime.now()
    today = today or now_dt.date()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M")

    email = (user_email or "").strip().lower()
    domain = email.split("@")[-1].strip().lower() if "@" in email else ""

    # 1. Users 및 Domains 시트 데이터 읽기
    user_records = users_ws.get_all_records()
    user_headers = users_ws.row_values(1)

    domain_records = domains_ws.get_all_records()
    domain_headers = domains_ws.row_values(1)

    matched_row_idx: int | None = None
    matched_record: dict[str, Any] = {}
    for idx, rec in enumerate(user_records, start=2):
        rec_email = str(rec.get("user_email", "")).strip().lower()
        if rec_email == email:
            matched_row_idx = idx
            matched_record = rec
            break

    existing_company = str(matched_record.get("company_name", "")).strip()
    existing_name = str(matched_record.get("user_name", "")).strip()
    existing_phone = str(matched_record.get("phone", "")).strip()
    final_company = (company_name or "").strip() or existing_company
    final_name = (user_name or "").strip() or existing_name
    final_phone = (phone or "").strip() or existing_phone

    # 2. 1순위: 기업 도메인 연회비(Domains 탭) 확인 (신규 행 추가 전에 정원 초과 먼저 차단)
    if domain and domain not in PUBLIC_FREE_DOMAINS:
        for d_idx, d_rec in enumerate(domain_records, start=2):
            d_name = str(d_rec.get("email_domain", "")).strip().lower()
            if d_name != domain:
                continue
            is_active = _parse_bool(d_rec.get("plan_active", False))
            exp_date = _parse_date(d_rec.get("expire_date"))
            if is_active and exp_date is not None and today <= exp_date:
                days_left = (exp_date - today).days
                notice_stage = _notice_stage(days_left)
                d_company = str(d_rec.get("company_name", "")).strip() or final_company or domain
                admin_email = str(d_rec.get("admin_email", "")).strip()
                admin_info = str(d_rec.get("admin_info", "")).strip()

                max_users = _parse_max_users(d_rec.get("max_users"))
                if max_users > 0:
                    domain_users = {
                        str(r.get("user_email", "")).strip().lower()
                        for r in user_records
                        if str(r.get("email_domain", "")).strip().lower() == domain
                        and str(r.get("user_email", "")).strip()
                    }
                    if email not in domain_users and len(domain_users) >= max_users:
                        return {
                            "allowed": False,
                            "tier": "domain_seat_full",
                            "company_name": d_company,
                            "email_domain": domain,
                            "max_users": max_users,
                            "current_users": len(domain_users),
                            "admin_email": admin_email,
                            "admin_info": admin_info,
                            "status_badge": f"기업 계약 인원 초과 ({d_company} · 정원 {max_users}명)",
                        }

                # 정원 내이거나 무제한인 경우 사용자 행 생성/동기화 진행
                if matched_row_idx is None:
                    new_row_vals = []
                    for h in user_headers:
                        key = str(h).strip().lower()
                        if key == "user_email":
                            new_row_vals.append(email)
                        elif key == "company_name":
                            new_row_vals.append(d_company)
                        elif key == "user_name":
                            new_row_vals.append(final_name)
                        elif key == "phone":
                            new_row_vals.append(final_phone)
                        elif key == "plan_type":
                            new_row_vals.append("company_annual")
                        elif key == "pass_count":
                            new_row_vals.append(0)
                        elif key == "last_login":
                            new_row_vals.append(now_str)
                        elif key == "email_domain":
                            new_row_vals.append(domain)
                        else:
                            new_row_vals.append("")
                    users_ws.append_row(new_row_vals, value_input_option="USER_ENTERED")
                    matched_row_idx = len(users_ws.get_all_values())
                    matched_record = {str(h).strip(): v for h, v in zip(user_headers, new_row_vals)}

                _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "last_login", now_str)
                _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "email_domain", domain)
                if d_company:
                    _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "company_name", d_company)
                if (user_name or "").strip():
                    _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "user_name", final_name)
                if (phone or "").strip():
                    _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "phone", final_phone)

                notice_sent_now = False
                if notice_stage == "30d" and not str(d_rec.get("notice_30d_sent", "")).strip():
                    _set_cell_if_exists(domains_ws, domain_headers, d_idx, "notice_30d_sent", today.isoformat())
                    notice_sent_now = True
                elif notice_stage == "15d" and not str(d_rec.get("notice_15d_sent", "")).strip():
                    _set_cell_if_exists(domains_ws, domain_headers, d_idx, "notice_15d_sent", today.isoformat())
                    notice_sent_now = True

                return {
                    "allowed": True,
                    "tier": "company_annual",
                    "company_name": d_company,
                    "email_domain": domain,
                    "max_users": max_users,
                    "expire_date": exp_date.isoformat(),
                    "days_left": days_left,
                    "notice_stage": notice_stage,
                    "notice_sent_now": notice_sent_now,
                    "admin_email": admin_email,
                    "admin_info": admin_info,
                    "status_badge": f"기업 연회비 회원 ({d_company} · 만료 {exp_date.isoformat()})",
                }

    # 기업 도메인 계약이 아니거나 만료된 경우 -> 사용자 행이 없으면 생성
    if matched_row_idx is None:
        new_row_vals = []
        for h in user_headers:
            key = str(h).strip().lower()
            if key == "user_email":
                new_row_vals.append(email)
            elif key == "company_name":
                new_row_vals.append(final_company)
            elif key == "user_name":
                new_row_vals.append(final_name)
            elif key == "phone":
                new_row_vals.append(final_phone)
            elif key == "plan_type":
                new_row_vals.append("free")
            elif key == "pass_count":
                new_row_vals.append(0)
            elif key == "last_login":
                new_row_vals.append(now_str)
            elif key == "email_domain":
                new_row_vals.append(domain)
            else:
                new_row_vals.append("")
        users_ws.append_row(new_row_vals, value_input_option="USER_ENTERED")
        matched_row_idx = len(users_ws.get_all_values())
        matched_record = {str(h).strip(): v for h, v in zip(user_headers, new_row_vals)}

    _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "last_login", now_str)
    if domain:
        _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "email_domain", domain)
    if (company_name or "").strip():
        _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "company_name", final_company)
    if (user_name or "").strip():
        _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "user_name", final_name)
    if (phone or "").strip():
        _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "phone", final_phone)

    # 3. 2순위: 개인 1년 유료회원(Users 탭 plan_type == 'paid_1y') 확인
    plan_type = str(matched_record.get("plan_type", "free")).strip().lower()
    paid_exp = _parse_date(matched_record.get("paid_expire_date"))
    if plan_type == "paid_1y" and paid_exp is not None and today <= paid_exp:
        days_left = (paid_exp - today).days
        notice_stage = _notice_stage(days_left)

        notice_sent_now = False
        if notice_stage == "30d" and not str(matched_record.get("paid_notice_30d", "")).strip():
            _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "paid_notice_30d", today.isoformat())
            notice_sent_now = True
        elif notice_stage == "15d" and not str(matched_record.get("paid_notice_15d", "")).strip():
            _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "paid_notice_15d", today.isoformat())
            notice_sent_now = True

        return {
            "allowed": True,
            "tier": "paid_1y",
            "company_name": final_company,
            "email_domain": domain,
            "expire_date": paid_exp.isoformat(),
            "days_left": days_left,
            "notice_stage": notice_stage,
            "notice_sent_now": notice_sent_now,
            "status_badge": f"개인 1년 유료회원 (만료 {paid_exp.isoformat()})",
        }

    # 4. 3순위: 개인 무료회원 (연속 5일 패스 × 총 30회 한도)
    pass_count = _parse_int(matched_record.get("pass_count", 0), default=0)
    pass_start = _parse_date(matched_record.get("current_pass_start"))

    pass_end = (pass_start + timedelta(days=FREE_PASS_DAYS - 1)) if pass_start else None
    is_within_active_pass = pass_start is not None and pass_end is not None and (pass_start <= today <= pass_end)

    if is_within_active_pass:
        remaining_days = (pass_end - today).days + 1
        return {
            "allowed": True,
            "tier": "free_pass",
            "pass_count": pass_count,
            "max_passes": FREE_PASS_MAX_COUNT,
            "pass_start": pass_start.isoformat(),
            "pass_end": pass_end.isoformat(),
            "remaining_days": remaining_days,
            "started_new_pass": False,
            "status_badge": f"무료 5일 패스 이용 중 (남은 {remaining_days}일 · 누적 {pass_count}/{FREE_PASS_MAX_COUNT}회)",
        }

    if pass_count < FREE_PASS_MAX_COUNT:
        new_count = pass_count + 1
        new_start = today
        new_end = new_start + timedelta(days=FREE_PASS_DAYS - 1)

        _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "plan_type", "free")
        _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "pass_count", new_count)
        _set_cell_if_exists(users_ws, user_headers, matched_row_idx, "current_pass_start", new_start.isoformat())

        return {
            "allowed": True,
            "tier": "free_pass",
            "pass_count": new_count,
            "max_passes": FREE_PASS_MAX_COUNT,
            "pass_start": new_start.isoformat(),
            "pass_end": new_end.isoformat(),
            "remaining_days": FREE_PASS_DAYS,
            "started_new_pass": True,
            "status_badge": f"새 무료 5일 패스 시작 (남은 {FREE_PASS_DAYS}일 · 누적 {new_count}/{FREE_PASS_MAX_COUNT}회)",
        }

    return {
        "allowed": False,
        "tier": "free_exhausted",
        "pass_count": pass_count,
        "max_passes": FREE_PASS_MAX_COUNT,
        "status_badge": f"무료 패스 한도 소진 (누적 {pass_count}/{FREE_PASS_MAX_COUNT}회)",
    }