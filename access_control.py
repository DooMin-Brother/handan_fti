from datetime import date, datetime, timedelta
from typing import Any

FREE_PASS_DAYS = 5
FREE_PASS_MAX_COUNT = 30
COMPANY_OTP_INTERVAL_DAYS = 30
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


def _add_one_year(d: date) -> date:
    try:
        return d.replace(year=d.year + 1)
    except ValueError:
        return d.replace(month=2, day=28, year=d.year + 1)


def _parse_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val).strip().upper() in {"TRUE", "1", "Y", "YES", "활성"}


def _parse_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(str(val).strip()))
    except Exception:
        return default


def _normalize_plan(val: Any) -> str:
    s = str(val or "").strip().lower()
    if s in {"관리자무료", "admin_free", "admin", "vip"}:
        return "관리자무료"
    if s in {"연간개인", "개인유료", "paid", "annual", "personal_annual"}:
        return "연간개인"
    if s in {"연간기업", "회사유료", "company_annual"}:
        return "연간기업"
    return "무료"


def _ensure_domain_active(
    domains_ws: Any,
    domain: str,
    company_name: str,
    plan_type: str,
    expire_str: str,
) -> None:
    if domains_ws is None or not domain or domain in PUBLIC_FREE_DOMAINS:
        return
    try:
        d_headers = domains_ws.row_values(1)
        d_records = domains_ws.get_all_records()
    except Exception:
        return

    if not d_headers:
        return

    d_col_map = {str(h).strip().lower(): i for i, h in enumerate(d_headers, start=1)}
    matched_row: int | None = None
    for idx, rec in enumerate(d_records, start=2):
        if str(rec.get("email_domain", "")).strip().lower() == domain:
            matched_row = idx
            break

    def _set_d_cell(col_name: str, val: Any) -> None:
        if matched_row is None:
            return
        c_idx = d_col_map.get(col_name.lower())
        if c_idx is not None:
            try:
                domains_ws.update_cell(matched_row, c_idx, val)
            except Exception:
                pass

    if matched_row is not None:
        if company_name:
            _set_d_cell("company_name", company_name)
        _set_d_cell("plan_active", "TRUE")
        if expire_str:
            _set_d_cell("expire_date", expire_str)
        if "plan_type" in d_col_map:
            _set_d_cell("plan_type", plan_type)
    else:
        row_vals = []
        for h in d_headers:
            k = str(h).strip().lower()
            if k == "email_domain":
                row_vals.append(domain)
            elif k == "company_name":
                row_vals.append(company_name or domain)
            elif k == "plan_active":
                row_vals.append("TRUE")
            elif k == "expire_date":
                row_vals.append(expire_str)
            elif k == "plan_type":
                row_vals.append(plan_type)
            else:
                row_vals.append("")
        try:
            domains_ws.append_row(row_vals, value_input_option="USER_ENTERED")
        except Exception:
            pass


def sync_approved_pending_members(
    domains_ws: Any,
    users_ws: Any,
    pending_ws: Any,
) -> int:
    """pending_members에서 deposit_status가 '확인'인 미반영 건을 Users 시트로 이관합니다."""
    if pending_ws is None or users_ws is None:
        return 0

    try:
        p_headers = pending_ws.row_values(1)
        p_records = pending_ws.get_all_records()
        u_headers = users_ws.row_values(1)
        u_records = users_ws.get_all_records()
    except Exception:
        return 0

    if not p_headers or not u_headers:
        return 0

    p_col_map = {str(h).strip().lower(): i for i, h in enumerate(p_headers, start=1)}
    u_col_map = {str(h).strip().lower(): i for i, h in enumerate(u_headers, start=1)}

    # 이메일 -> (행번호, 레코드) 매핑
    user_index: dict[str, tuple[int, dict[str, Any]]] = {}
    for idx, rec in enumerate(u_records, start=2):
        em = str(rec.get("user_email", "")).strip().lower()
        if em:
            user_index[em] = (idx, rec)

    today = datetime.now().date()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    synced_count = 0

    for row_idx, p_rec in enumerate(p_records, start=2):
        status_val = str(p_rec.get("deposit_status", "")).strip()
        synced_val = str(p_rec.get("synced_at", "")).strip()

        if status_val != "확인" or synced_val:
            continue

        email = str(p_rec.get("user_email", "")).strip().lower()
        if not email:
            continue

        domain = email.split("@")[-1].strip().lower() if "@" in email else ""
        reg_type = str(p_rec.get("reg_type", "")).strip()
        is_company = ("회사" in reg_type) or ("기업" in reg_type)
        target_plan = "연간기업" if is_company else "연간개인"

        comp_name = str(p_rec.get("company_name", "")).strip() or (domain if is_company else "")
        user_name = str(p_rec.get("user_name", "")).strip()
        phone = str(p_rec.get("phone", "")).strip()

        parsed_exp = _parse_date(p_rec.get("paid_expire_date"))
        exp_date = parsed_exp if parsed_exp is not None else _add_one_year(today)
        exp_str = exp_date.isoformat()

        if email in user_index:
            u_row, _ = user_index[email]
            updates = {
                "plan_type": target_plan,
                "paid_expire_date": exp_str,
                "email_domain": domain,
            }
            if comp_name:
                updates["company_name"] = comp_name
            if user_name:
                updates["user_name"] = user_name
            if phone:
                updates["phone"] = phone

            for col_key, val in updates.items():
                c_idx = u_col_map.get(col_key.lower())
                if c_idx is not None:
                    try:
                        users_ws.update_cell(u_row, c_idx, val)
                    except Exception:
                        pass
        else:
            new_row = []
            for h in u_headers:
                k = str(h).strip().lower()
                if k == "user_email":
                    new_row.append(email)
                elif k == "company_name":
                    new_row.append(comp_name)
                elif k == "user_name":
                    new_row.append(user_name)
                elif k == "phone":
                    new_row.append(phone)
                elif k == "plan_type":
                    new_row.append(target_plan)
                elif k == "paid_expire_date":
                    new_row.append(exp_str)
                elif k == "email_domain":
                    new_row.append(domain)
                else:
                    new_row.append("")
            try:
                users_ws.append_row(new_row, value_input_option="USER_ENTERED")
                user_index[email] = (len(u_records) + 2 + synced_count, {"user_email": email})
            except Exception:
                continue

        if is_company and domain:
            _ensure_domain_active(
                domains_ws=domains_ws,
                domain=domain,
                company_name=comp_name,
                plan_type=target_plan,
                expire_str=exp_str,
            )

        sync_col_idx = p_col_map.get("synced_at")
        if sync_col_idx is not None:
            try:
                pending_ws.update_cell(row_idx, sync_col_idx, now_str)
            except Exception:
                pass

        synced_count += 1

    return synced_count


def check_user_and_otp_status(
    domains_ws: Any,
    users_ws: Any,
    user_email: str,
) -> dict[str, Any]:
    """이메일의 회원 유형, 기존 프로필, OTP 인증 필요 여부를 사전 조회합니다."""
    clean_email = (user_email or "").strip().lower()
    domain = clean_email.split("@")[-1].strip().lower() if "@" in clean_email else ""
    today = datetime.now().date()

    # 1) Users 시트에서 기존 사용자 조회
    matched_rec: dict[str, Any] | None = None
    if users_ws is not None:
        try:
            for rec in users_ws.get_all_records():
                if str(rec.get("user_email", "")).strip().lower() == clean_email:
                    matched_rec = rec
                    break
        except Exception:
            pass

    profile = {
        "company_name": str(matched_rec.get("company_name", "")).strip() if matched_rec else "",
        "user_name": str(matched_rec.get("user_name", "")).strip() if matched_rec else "",
        "phone": str(matched_rec.get("phone", "")).strip() if matched_rec else "",
    }
    last_otp = _parse_date(matched_rec.get("last_otp_verified")) if matched_rec else None

    # 2) Domains 시트에서 기업 연간 멤버십 / 관리자무료 도메인 확인 (30일마다 OTP)
    if domains_ws is not None and domain and domain not in PUBLIC_FREE_DOMAINS:
        try:
            for d_rec in domains_ws.get_all_records():
                d_name = str(d_rec.get("email_domain", "")).strip().lower()
                if d_name == domain and _parse_bool(d_rec.get("plan_active", False)):
                    exp_date = _parse_date(d_rec.get("expire_date"))
                    if exp_date is None or today <= exp_date:
                        raw_d_plan = d_rec.get("plan_type")
                        d_plan = "관리자무료" if _normalize_plan(raw_d_plan) == "관리자무료" else "연간기업"
                        need_otp = (last_otp is None) or ((today - last_otp).days >= COMPANY_OTP_INTERVAL_DAYS)
                        reason_label = "관리자 무료 허용" if d_plan == "관리자무료" else "회사 연간 멤버십"
                        return {
                            "exists": True,
                            "plan_type": d_plan,
                            "need_otp": need_otp,
                            "reason": f"{reason_label}은 30일마다 이메일 인증이 필요합니다." if need_otp else