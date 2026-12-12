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


def clean_domain_input(raw_domain: str) -> str:
    s = (raw_domain or "").strip().lower()
    if "@" in s:
        s = s.split("@", 1)[1].strip()
    s = s.replace("https://", "").replace("http://", "").split("/", 1)[0].strip()
    return s


def extract_domain(email: str) -> str:
    clean = normalize_email(email)
    if "@" not in clean:
        return ""
    return clean.split("@", 1)[1].strip().lower()


def is_admin_email(email: str) -> bool:
    clean = normalize_email(email)
    if not clean:
        return False
    default_admins = "dooroodroo@gmail.com,callonus@hanmail.net"
    admin_raw = _get_secret("ADMIN_EMAILS", default_admins)
    admins = [e.strip().lower() for e in admin_raw.split(",") if e.strip()]
    return clean in admins


def _parse_date(val: Any) -> Optional[datetime]:
    if not val:
        return None
    s = str(val).strip()
    if not s:
        return None
    fmts = (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%Y.%m.%d",
    )
    for fmt in fmts:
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
    s = str(val or "").strip().upper()
    return s in ("TRUE", "1", "YES", "Y", "활성", "완료", "확인")

@st.cache_resource(ttl=1800)
def _get_spreadsheet():
    if gspread is None or Credentials is None:
        msg = "gspread 또는 google-auth 패키지가 설치되어 있지 않습니다."
        raise RuntimeError(msg)

    sheet_id = _get_secret("FTI_SHEET_ID", "")
    if not sheet_id:
        raise RuntimeError("FTI_SHEET_ID 설정이 누락되었습니다.")

    sa_json_str = _get_secret("GCP_SERVICE_ACCOUNT_JSON", "")
    sa_file = _get_secret("GCP_SERVICE_ACCOUNT_FILE", "")

    creds = None
    if sa_json_str:
        info = json.loads(sa_json_str)
        creds = Credentials.from_service_account_info(
            info, scopes=SCOPES
        )
    elif "gcp_service_account" in st.secrets:
        info = dict(st.secrets["gcp_service_account"])
        creds = Credentials.from_service_account_info(
            info, scopes=SCOPES
        )
    elif sa_file and os.path.exists(sa_file):
        creds = Credentials.from_service_account_file(
            sa_file, scopes=SCOPES
        )
    else:
        msg = "서비스 계정 인증 정보(GCP_SERVICE_ACCOUNT_JSON)가 없습니다."
        raise RuntimeError(msg)

    gc = gspread.authorize(creds)
    return gc.open_by_key(sheet_id)


@st.cache_resource(ttl=1800)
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
        ws = _get_ws(SHEET_OTP_LOGS)
        row = [
            _now_str(),
            normalize_email(user_email),
            plan_type or "",
            action or "",
            result or "",
            note or "",
        ]
        ws.append_row(row, value_input_option="USER_ENTERED")
    except Exception:
        pass


def get_user_record(email: str) -> Optional[Dict[str, Any]]:
    clean = normalize_email(email)
    if not clean:
        return None
    try:
        ws = _get_ws(SHEET_USERS)
        records = ws.get_all_records()
        for idx, row in enumerate(records, start=2):
            row_email = normalize_email(row.get("user_email", ""))
            if row_email == clean:
                copy_row = dict(row)
                copy_row["_row_index"] = idx
                return copy_row
    except Exception:
        return None
    return None


def get_domain_rule(email: str) -> Optional[Dict[str, Any]]:
    domain = extract_domain(email)
    if not domain:
        return None
    try:
        ws = _get_ws(SHEET_DOMAINS)
        records = ws.get_all_records()
        for row in records:
            row_domain = str(row.get("email_domain", "")).strip().lower()
            active_ok = _is_truthy(row.get("plan_active", ""))
            if row_domain == domain and active_ok:
                exp_dt = _parse_date(row.get("expire_date", ""))
                if exp_dt and _now_kst() > exp_dt:
                    continue
                return dict(row)
    except Exception:
        return None
    return None


def _upsert_user_row(
    ws,
    user_email: str,
    plan_type: str,
    company_name: str = "",
    user_name: str = "",
    phone: str = "",
    email_domain: str = "",
    paid_expire_date: str = "",
    pass_count: int = 0,
    current_pass_start: str = "",
    last_otp_verified: str = "",
    last_login: str = "",
) -> None:
    clean_email = normalize_email(user_email)
    domain = email_domain or extract_domain(clean_email)
    records = ws.get_all_records()

    row_values = [
        clean_email,
        plan_type,
        company_name,
        user_name,
        phone,
        domain,
        paid_expire_date,
        int(pass_count),
        current_pass_start,
        last_otp_verified,
        last_login,
    ]

    for idx, r in enumerate(records, start=2):
        r_email = normalize_email(r.get("user_email", ""))
        if r_email == clean_email:
            ex_company = company_name or str(
                r.get("company_name", "")
            ).strip()
            ex_name = user_name or str(r.get("user_name", "")).strip()
            ex_phone = phone or str(r.get("phone", "")).strip()
            ex_expire = paid_expire_date or str(
                r.get("paid_expire_date", "")
            ).strip()
            ex_pstart = current_pass_start or str(
                r.get("current_pass_start", "")
            ).strip()
            ex_otp = last_otp_verified or str(
                r.get("last_otp_verified", "")
            ).strip()
            ex_plan = plan_type or str(r.get("plan_type", "")).strip()
            ex_dom = domain or str(r.get("email_domain", "")).strip()

            merged = [
                clean_email,
                ex_plan,
                ex_company,
                ex_name,
                ex_phone,
                ex_dom,
                ex_expire,
                int(pass_count),
                ex_pstart,
                ex_otp,
                last_login or _now_str(),
            ]
            ws.update(
                f"A{idx}:K{idx}",
                [merged],
                value_input_option="USER_ENTERED",
            )
            return

    ws.append_row(row_values, value_input_option="USER_ENTERED")


def _upsert_domain_row(
    email_domain: str,
    company_name: str,
    plan_type: str = "연간기업",
    plan_active: str = "TRUE",
    expire_date: str = "",
) -> None:
    clean_domain = clean_domain_input(email_domain)
    if not clean_domain:
        return
    try:
        ws = _get_ws(SHEET_DOMAINS)
        records = ws.get_all_records()
        values = [
            clean_domain,
            company_name,
            plan_type,
            plan_active,
            expire_date,
        ]
        for idx, r in enumerate(records, start=2):
            r_dom = str(r.get("email_domain", "")).strip().lower()
            if r_dom == clean_domain:
                ws.update(
                    f"A{idx}:E{idx}",
                    [values],
                    value_input_option="USER_ENTERED",
                )
                return
        ws.append_row(values, value_input_option="USER_ENTERED")
    except Exception:
        pass


def _upsert_contract_row(
    company_name: str,
    email_domain: str,
    contract_users: int,
    contract_start: str,
    expire_date: str,
    contact_name: str,
    contact_phone: str,
    depositor: str,
) -> None:
    clean_domain = clean_domain_input(email_domain)
    if not clean_domain and not company_name:
        return
    try:
        ws = _get_ws(SHEET_CONTRACTS)
        records = ws.get_all_records()
        cnt_int = max(1, int(contract_users or 1))
        unit_price = 80000 if cnt_int < 10 else 0
        memo_txt = (
            "별도 계약"
            if cnt_int >= 10
            else f"연간 {cnt_int * unit_price:,}원(VAT별도) / 입금자:{depositor}"
        )
        values = [
            company_name,
            clean_domain,
            "연간기업",
            cnt_int,
            unit_price,
            contract_start,
            expire_date,
            contact_name,
            contact_phone,
            "미발행",
            memo_txt,
        ]

        for idx, r in enumerate(records, start=2):
            r_dom = str(r.get("email_domain", "")).strip().lower()
            r_comp = str(r.get("company_name", "")).strip()
            same_key = (clean_domain and r_dom == clean_domain) or (
                not clean_domain and company_name and r_comp == company_name
            )
            if same_key:
                ex_tax = str(r.get("tax_invoice_status", "")).strip()
                if ex_tax:
                    values[9] = ex_tax
                ws.update(
                    f"A{idx}:K{idx}",
                    [values],
                    value_input_option="USER_ENTERED",
                )
                return

        ws.append_row(values, value_input_option="USER_ENTERED")
    except Exception:
        pass


def sync_approved_pending_members() -> int:
    moved_count = 0
    try:
        pending_ws = _get_ws(SHEET_PENDING)
        users_ws = _get_ws(SHEET_USERS)
        headers = pending_ws.row_values(1)
        rows = pending_ws.get_all_records()

        status_col = (
            headers.index("deposit_status") + 1
            if "deposit_status" in headers
            else 11
        )
        expire_col = (
            headers.index("paid_expire_date") + 1
            if "paid_expire_date" in headers
            else 10
        )
        synced_col = (
            headers.index("synced_at") + 1
            if "synced_at" in headers
            else 12
        )

        now_dt = _now_kst()
        now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        approve_date_str = now_dt.strftime("%Y-%m-%d")
        calc_expire_str = (
            now_dt + timedelta(days=PERSONAL_ANNUAL_DAYS)
        ).strftime("%Y-%m-%d")

        company_batches: Dict[str, List[Dict[str, Any]]] = {}

        for idx, row in enumerate(rows, start=2):
            status_val = str(row.get("deposit_status", "")).strip()
            synced_val = str(row.get("synced_at", "")).strip()
            if status_val != "확인" or synced_val:
                continue

            email = normalize_email(row.get("user_email", ""))
            if not email:
                continue

            reg_type = str(row.get("reg_type", "")).strip()
            company_name = str(row.get("company_name", "")).strip()
            raw_dom = str(row.get("email_domain", "")).strip()
            domain = clean_domain_input(raw_dom) or extract_domain(email)
            user_name = str(row.get("user_name", "")).strip()
            phone = str(row.get("phone", "")).strip()
            depositor = str(row.get("depositor", "")).strip()
            try:
                u_cnt = int(row.get("users_count", 1) or 1)
            except (ValueError, TypeError):
                u_cnt = 1

            is_company = "기업" in reg_type or "회사" in reg_type
            plan_type = "연간기업" if is_company else "연간개인"

            _upsert_user_row(
                ws=users_ws,
                user_email=email,
                plan_type=plan_type,
                company_name=company_name,
                user_name=user_name,
                phone=phone,
                email_domain=domain,
                paid_expire_date=calc_expire_str,
                pass_count=0,
                current_pass_start="",
                last_otp_verified=now_str,
                last_login=now_str,
            )

            if is_company and domain:
                _upsert_domain_row(
                    email_domain=domain,
                    company_name=company_name,
                    plan_type="연간기업",
                    plan_active="TRUE",
                    expire_date=calc_expire_str,
                )
                batch_key = domain
                company_batches.setdefault(batch_key, []).append(
                    {
                        "company_name": company_name,
                        "email_domain": domain,
                        "users_count": u_cnt,
                        "user_name": user_name,
                        "phone": phone,
                        "depositor": depositor or company_name,
                    }
                )

            pending_ws.update_cell(idx, expire_col, calc_expire_str)
            pending_ws.update_cell(idx, synced_col, now_str)
            pending_ws.update_cell(idx, status_col, "확인")
            moved_count += 1

        for dom_key, items in company_batches.items():
            first_item = items[0]
            max_cnt = max(
                [int(it.get("users_count", 1) or 1) for it in items]
                + [len(items)]
            )
            _upsert_contract_row(
                company_name=first_item["company_name"],
                email_domain=dom_key,
                contract_users=max_cnt,
                contract_start=approve_date_str,
                expire_date=calc_expire_str,
                contact_name=first_item["user_name"],
                contact_phone=first_item["phone"],
                depositor=first_item["depositor"],
            )
    except Exception:
        pass
    return moved_count


def register_pending_membership(
    reg_type: str,
    company_name: str,
    email_domain: str,
    users_count: int,
    user_name: str,
    phone: str,
    user_email: str,
    depositor: str,
) -> Tuple[bool, str]:
    clean_email = normalize_email(user_email)
    if not clean_email or "@" not in clean_email:
        return False, "올바른 이메일 주소를 입력해 주세요."

    try:
        ws = _get_ws(SHEET_PENDING)
        now_str = _now_str()
        dom_clean = clean_domain_input(email_domain)

        row = [
            now_str,
            reg_type,
            company_name.strip(),
            dom_clean,
            int(users_count),
            user_name.strip(),
            phone.strip(),
            clean_email,
            depositor.strip(),
            "",
            "미확인",
            "",
        ]
        ws.append_row(row, value_input_option="USER_ENTERED")

        is_company = "기업" in reg_type or "회사" in reg_type
        plan_label = "연간기업" if is_company else "연간개인"
        note_txt = (
            f"{reg_type} / {company_name.strip()} / "
            f"도메인:{dom_clean} / 입금자:{depositor.strip()}"
        )
        append_otp_log(
            user_email=clean_email,
            plan_type=plan_label,
            action="PENDING_REGISTER",
            result="SUCCESS",
            note=note_txt,
        )
        msg = (
            "연간 멤버십 신청이 'pending_members' 시트에 가등록되었습니다. "
            "(입금 확인 및 승인 시점 기준으로 1년 권한이 부여됩니다.)"
        )
        return True, msg
    except Exception as exc:
        return False, f"가등록 중 오류가 발생했습니다: {exc}"


def evaluate_and_sync_access(
    email: str,
    company_name: str = "",
    user_name: str = "",
    phone: str = "",
    otp_verified: bool = False,
    action: str = "LOGIN",
    consume_one: bool = False,
) -> Dict[str, Any]:
    clean_email = normalize_email(email)
    if not clean_email or "@" not in clean_email:
        return {
            "allowed": False,
            "message": "올바른 이메일 주소를 입력해 주세요.",
        }

    # 1) 관리자 무료 계정 (시트 조회 생략 후 즉시 통과)
    if is_admin_email(clean_email):
        return {
            "allowed": True,
            "user_email": clean_email,
            "plan_type": "관리자무료",
            "company_name": company_name or "한단제어기술",
            "user_name": user_name or "관리자",
            "remaining_count": 9999,
            "message": "관리자 무료 권한으로 접속되었습니다.",
        }

    sync_approved_pending_members()

    now = _now_kst()
    now_str = _now_str()
    domain = extract_domain(clean_email)

    try:
        users_ws = _get_ws(SHEET_USERS)
    except Exception as exc:
        return {
            "allowed": False,
            "message": f"구글 시트 연결 실패: {exc}",
        }

    existing = get_user_record(clean_email)
    domain_rule = get_domain_rule(clean_email)

    # 1) 관리자 무료 계정
    if is_admin_email(clean_email):
        ex_comp = existing.get("company_name", "") if existing else ""
        ex_name = existing.get("user_name", "") if existing else ""
        ex_phone = existing.get("phone", "") if existing else ""
        ex_otp = existing.get("last_otp_verified", "") if existing else ""

        _upsert_user_row(
            ws=users_ws,
            user_email=clean_email,
            plan_type="관리자무료",
            company_name=company_name or ex_comp or "한단제어기술",
            user_name=user_name or ex_name or "관리자",
            phone=phone or ex_phone,
            email_domain=domain,
            paid_expire_date="2099-12-31",
            pass_count=0,
            current_pass_start="",
            last_otp_verified=now_str if otp_verified else ex_otp,
            last_login=now_str,
        )
        append_otp_log(
            clean_email, "관리자무료", action, "ALLOWED", "관리자 계정 접속"
        )
        return {
            "allowed": True,
            "user_email": clean_email,
            "plan_type": "관리자무료",
            "company_name": company_name or ex_comp or "한단제어기술",
            "user_name": user_name or ex_name or "관리자",
            "remaining_count": 9999,
            "message": "관리자 무료 권한으로 접속되었습니다.",
        }

    # 2) 기업 도메인(연간기업) 활성 규칙 (30일 주기 OTP 재인증)
    if domain_rule:
        d_comp = company_name or str(
            domain_rule.get("company_name", "")
        ).strip()
        d_exp = str(domain_rule.get("expire_date", "")).strip()
        last_ver_str = (
            existing.get("last_otp_verified", "") if existing else ""
        )
        last_ver_dt = _parse_date(last_ver_str)

        need_reauth = True
        if last_ver_dt:
            elapsed = (now - last_ver_dt).total_seconds()
            need_reauth = elapsed >= COMPANY_REAUTH_DAYS * 86400

        if need_reauth and not otp_verified:
            return {
                "allowed": False,
                "require_otp": True,
                "plan_type": "연간기업",
                "message": (
                    "기업 등록 계정은 최초 접속 또는 30일마다 "
                    "이메일 인증번호 확인이 필요합니다."
                ),
            }

        new_ver = now_str if otp_verified else last_ver_str
        ex_name = existing.get("user_name", "") if existing else ""
        ex_phone = existing.get("phone", "") if existing else ""

        _upsert_user_row(
            ws=users_ws,
            user_email=clean_email,
            plan_type="연간기업",
            company_name=d_comp,
            user_name=user_name or ex_name,
            phone=phone or ex_phone,
            email_domain=domain,
            paid_expire_date=d_exp,
            pass_count=0,
            current_pass_start="",
            last_otp_verified=new_ver,
            last_login=now_str,
        )
        append_otp_log(
            clean_email,
            "연간기업",
            action,
            "ALLOWED",
            f"기업도메인:{domain}",
        )
        return {
            "allowed": True,
            "user_email": clean_email,
            "plan_type": "연간기업",
            "company_name": d_comp,
            "user_name": user_name or ex_name,
            "remaining_count": 9999,
            "message": f"연간기업({d_comp}) 권한으로 접속되었습니다.",
        }

    # 3) 기존 Users 행 확인
    if existing:
        plan_type = str(existing.get("plan_type", "무료")).strip() or "무료"
        ex_comp = company_name or str(
            existing.get("company_name", "")
        ).strip()
        ex_name = user_name or str(existing.get("user_name", "")).strip()
        ex_phone = phone or str(existing.get("phone", "")).strip()
        ex_exp_str = str(existing.get("paid_expire_date", "")).strip()
        ex_otp_str = str(existing.get("last_otp_verified", "")).strip()

        if plan_type in ("연간개인", "연간기업"):
            exp_dt = _parse_date(ex_exp_str)
            if exp_dt and now > exp_dt:
                return {
                    "allowed": False,
                    "plan_type": plan_type,
                    "message": "연간 멤버십 이용 기간이 만료되었습니다.",
                }
            _upsert_user_row(
                ws=users_ws,
                user_email=clean_email,
                plan_type=plan_type,
                company_name=ex_comp,
                user_name=ex_name,
                phone=ex_phone,
                email_domain=domain,
                paid_expire_date=ex_exp_str,
                pass_count=0,
                current_pass_start="",
                last_otp_verified=now_str if otp_verified else ex_otp_str,
                last_login=now_str,
            )
            append_otp_log(
                clean_email, plan_type, action, "ALLOWED", "연간멤버십 접속"
            )
            return {
                "allowed": True,
                "user_email": clean_email,
                "plan_type": plan_type,
                "company_name": ex_comp,
                "user_name": ex_name,
                "remaining_count": 9999,
                "message": f"{plan_type} 권한으로 접속되었습니다.",
            }

        pstart_str = str(existing.get("current_pass_start", "")).strip()
        pass_start_dt = _parse_date(pstart_str)
        try:
            pass_cnt = int(existing.get("pass_count", 0) or 0)
        except (ValueError, TypeError):
            pass_cnt = 0

        expired_window = (not pass_start_dt) or (
            (now - pass_start_dt).total_seconds() >= FREE_PASS_DAYS * 86400
        )

        if expired_window:
            if not otp_verified and action == "FREE_REGISTER":
                return {
                    "allowed": False,
                    "require_otp": True,
                    "plan_type": "무료",
                    "message": "무료 이용(5일 30회) 시작/갱신을 위해 이메일 인증이 필요합니다.",
                }
            new_cnt = 1 if consume_one else 0
            _upsert_user_row(
                ws=users_ws,
                user_email=clean_email,
                plan_type="무료",
                company_name=ex_comp,
                user_name=ex_name,
                phone=ex_phone,
                email_domain=domain,
                paid_expire_date="",
                pass_count=new_cnt,
                current_pass_start=now_str,
                last_otp_verified=now_str if otp_verified else ex_otp_str,
                last_login=now_str,
            )
            note_msg = f"5일패스 시작 ({new_cnt}/{FREE_PASS_LIMIT})"
            append_otp_log(
                clean_email, "무료", action, "ALLOWED", note_msg
            )
            rem = FREE_PASS_LIMIT - new_cnt
            return {
                "allowed": True,
                "user_email": clean_email,
                "plan_type": "무료",
                "company_name": ex_comp,
                "user_name": ex_name,
                "remaining_count": rem,
                "message": f"무료 패스 활성화 완료 (남은 횟수: {rem}/{FREE_PASS_LIMIT}회, 5일간 유효)",
            }

        if pass_cnt >= FREE_PASS_LIMIT:
            append_otp_log(
                clean_email, "무료", action, "DENIED", "5일 30회 한도 초과"
            )
            return {
                "allowed": False,
                "plan_type": "무료",
                "remaining_count": 0,
                "message": f"5일 이용 한도({FREE_PASS_LIMIT}회)를 모두 사용하셨습니다.",
            }

        if consume_one:
            pass_cnt += 1

        _upsert_user_row(
            ws=users_ws,
            user_email=clean_email,
            plan_type="무료",
            company_name=ex_comp,
            user_name=ex_name,
            phone=ex_phone,
            email_domain=domain,
            paid_expire_date="",
            pass_count=pass_cnt,
            current_pass_start=pstart_str,
            last_otp_verified=now_str if otp_verified else ex_otp_str,
            last_login=now_str,
        )
        rem = max(0, FREE_PASS_LIMIT - pass_cnt)
        return {
            "allowed": True,
            "user_email": clean_email,
            "plan_type": "무료",
            "company_name": ex_comp,
            "user_name": ex_name,
            "remaining_count": rem,
            "message": f"무료 이용 가능 (남은 횟수: {rem}/{FREE_PASS_LIMIT}회)",
        }

    # 4) 신규 무료 등록 처리
    if action == "FREE_REGISTER":
        if not otp_verified:
            return {
                "allowed": False,
                "message": "이메일 인증을 먼저 완료해 주세요.",
            }
        if not company_name or not user_name:
            return {
                "allowed": False,
                "message": "회사명과 사용자 이름을 입력해 주세요.",
            }

        init_cnt = 1 if consume_one else 0
        _upsert_user_row(
            ws=users_ws,
            user_email=clean_email,
            plan_type="무료",
            company_name=company_name,
            user_name=user_name,
            phone=phone,
            email_domain=domain,
            paid_expire_date="",
            pass_count=init_cnt,
            current_pass_start=now_str,
            last_otp_verified=now_str,
            last_login=now_str,
        )
        reg_note = f"신규등록 ({company_name}/{user_name})"
        append_otp_log(
            clean_email, "무료", "FREE_REGISTER", "ALLOWED", reg_note
        )
        rem = FREE_PASS_LIMIT - init_cnt
        return {
            "allowed": True,
            "user_email": clean_email,
            "plan_type": "무료",
            "company_name": company_name,
            "user_name": user_name,
            "remaining_count": rem,
            "message": f"무료 등록 완료! 5일간 최대 {FREE_PASS_LIMIT}회 이용 가능합니다.",
        }

    return {
        "allowed": False,
        "message": "등록된 사용자 정보가 없습니다. '무료 사용 등록' 또는 '연간 멤버십 등록'을 이용해 주세요.",
    }