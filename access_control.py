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
    if s in {"연간개인", "paid", "annual", "personal_annual"}:
        return "연간개인"
    if s in {"연간기업", "company_annual"}:
        return "연간기업"
    return "무료"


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
                            "reason": f"{reason_label}은 30일마다 이메일 인증이 필요합니다." if need_otp else "",
                            "profile": {
                                **profile,
                                "company_name": profile["company_name"]
                                or str(d_rec.get("company_name", "")).strip()
                                or domain,
                            },
                        }
        except Exception:
            pass

    # 3) 미가입자 -> 신규 무료 가입 (OTP 필수)
    if matched_rec is None:
        return {
            "exists": False,
            "plan_type": "무료",
            "need_otp": True,
            "reason": "신규 무료 사용 등록 시 이메일 인증이 필요합니다.",
            "profile": profile,
        }

    plan_type = _normalize_plan(matched_rec.get("plan_type"))

    # 4) 연간개인 (최초 1회 OTP 후 1년 사용)
    if plan_type == "연간개인":
        need_otp = last_otp is None
        return {
            "exists": True,
            "plan_type": "연간개인",
            "need_otp": need_otp,
            "reason": "개인 연간 멤버십 최초 1회 이메일 인증이 필요합니다." if need_otp else "",
            "profile": profile,
        }

    # 5) 연간기업 또는 관리자무료가 Users 시트에 직접 기재된 경우 (30일마다 OTP)
    if plan_type in {"연간기업", "관리자무료"}:
        need_otp = (last_otp is None) or ((today - last_otp).days >= COMPANY_OTP_INTERVAL_DAYS)
        reason_label = "관리자 무료 허용" if plan_type == "관리자무료" else "회사 연간 멤버십"
        return {
            "exists": True,
            "plan_type": plan_type,
            "need_otp": need_otp,
            "reason": f"{reason_label}은 30일마다 이메일 인증이 필요합니다." if need_otp else "",
            "profile": profile,
        }

    # 6) 무료 사용자: 5일 패스 유효 기간 내에는 통과, 만료 후 재등록 시 OTP 필수
    pass_start = _parse_date(matched_rec.get("current_pass_start"))
    if pass_start is None:
        need_otp = True
    else:
        pass_end = pass_start + timedelta(days=FREE_PASS_DAYS - 1)
        need_otp = (today > pass_end) or (last_otp is None)

    return {
        "exists": True,
        "plan_type": "무료",
        "need_otp": need_otp,
        "reason": "무료 사용 기간(5일) 갱신 시 이메일 인증이 필요합니다." if need_otp else "",
        "profile": profile,
    }


def evaluate_and_sync_access(
    domains_ws: Any,
    users_ws: Any,
    user_email: str,
    user_name: str = "",
    company_name: str = "",
    phone: str = "",
    otp_verified_now: bool = False,
) -> dict[str, Any]:
    clean_email = (user_email or "").strip().lower()
    domain = clean_email.split("@")[-1].strip().lower() if "@" in clean_email else ""
    now_dt = datetime.now()
    today = now_dt.date()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M")

    # Users 시트 로드
    headers: list[str] = []
    records: list[dict[str, Any]] = []
    try:
        headers = users_ws.row_values(1)
        records = users_ws.get_all_records()
    except Exception:
        return {
            "allowed": True,
            "plan_type": "무료",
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

    def _append_user(plan_val: str, pass_cnt: int | str, pass_start_val: str, comp_val: str) -> None:
        row_vals = []
        for h in headers:
            k = str(h).strip().lower()
            if k == "user_email":
                row_vals.append(clean_email)
            elif k == "company_name":
                row_vals.append(comp_val)
            elif k == "user_name":
                row_vals.append(user_name)
            elif k == "phone":
                row_vals.append(phone)
            elif k == "plan_type":
                row_vals.append(plan_val)
            elif k == "pass_count":
                row_vals.append(pass_cnt)
            elif k == "current_pass_start":
                row_vals.append(pass_start_val)
            elif k == "last_login":
                row_vals.append(now_str)
            elif k == "email_domain":
                row_vals.append(domain)
            elif k == "last_otp_verified":
                row_vals.append(today.isoformat() if otp_verified_now else "")
            else:
                row_vals.append("")
        try:
            users_ws.append_row(row_vals, value_input_option="USER_ENTERED")
        except Exception:
            pass

    # 1) Domains 시트에서 기업 연간 계약 또는 관리자무료 도메인 확인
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
                    raw_d_plan = d_rec.get("plan_type")
                    d_plan = "관리자무료" if _normalize_plan(raw_d_plan) == "관리자무료" else "연간기업"
                    d_company = str(d_rec.get("company_name", "")).strip() or company_name or domain
                    if matched_rec is None:
                        _append_user(d_plan, "", "", d_company)
                    else:
                        if _normalize_plan(matched_rec.get("plan_type")) == "무료":
                            _update_cell("plan_type", d_plan)
                        _update_cell("last_login", now_str)
                        if otp_verified_now:
                            _update_cell("last_otp_verified", today.isoformat())
                    badge = "관리자 무료 허용" if d_plan == "관리자무료" else "기업 연간 멤버십"
                    return {
                        "allowed": True,
                        "plan_type": d_plan,
                        "company_name": d_company,
                        "expire_date": exp_date.isoformat() if exp_date else "",
                        "status_badge": badge,
                    }

    # 2) 미등록 사용자 -> 신규 무료 패스 1회 부여
    if matched_rec is None:
        pass_end = today + timedelta(days=FREE_PASS_DAYS - 1)
        _append_user("무료", 1, today.isoformat(), company_name)
        return {
            "allowed": True,
            "plan_type": "무료",
            "company_name": company_name,
            "expire_date": pass_end.isoformat(),
            "status_badge": f"무료사용 (1/{FREE_PASS_MAX_COUNT}회 · ~{pass_end.isoformat()})",
        }

    # 3) 기존 등록 사용자 업데이트
    rec_company = str(matched_rec.get("company_name", "")).strip() or company_name
    plan_type = _normalize_plan(matched_rec.get("plan_type"))
    _update_cell("last_login", now_str)
    if otp_verified_now:
        _update_cell("last_otp_verified", today.isoformat())

    # 관리자무료 / 연간개인 / 연간기업 사용자
    if plan_type in {"관리자무료", "연간개인", "연간기업"}:
        exp_date = _parse_date(matched_rec.get("paid_expire_date") or matched_rec.get("expire_date"))
        if exp_date is not None and today > exp_date:
            return {
                "allowed": False,
                "plan_type": plan_type,
                "company_name": rec_company,
                "expire_date": exp_date.isoformat(),
                "status_badge": f"이용 기간 만료 ({exp_date.isoformat()})",
            }
        badge_map = {
            "관리자무료": "관리자 무료 허용",
            "연간개인": "개인 연간 멤버십",
            "연간기업": "기업 연간 멤버십",
        }
        return {
            "allowed": True,
            "plan_type": plan_type,
            "company_name": rec_company,
            "expire_date": exp_date.isoformat() if exp_date else "",
            "status_badge": badge_map[plan_type],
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
                "plan_type": "무료",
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
        "plan_type": "무료",
        "company_name": rec_company,
        "expire_date": pass_end.isoformat(),
        "status_badge": f"무료사용 ({pass_count}/{FREE_PASS_MAX_COUNT}회 · ~{pass_end.isoformat()})",
    }