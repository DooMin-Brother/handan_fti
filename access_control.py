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
        rec_email = str(rec.get("user_email", "")).strip().lower()
        if rec_email == clean_email:
            company = str(rec.get("company_name", "")).strip()
            plan_type = str(rec.get("plan_type", "")).strip().lower()
            exp_val = str(rec.get("paid_expire_date", "") or rec.get("expire_date", "")).strip()
            return {
                "registered": True,
                "email": clean_email,
                "company": company,
                "expire_date": exp_val,
                "status": plan_type or "등록사용자",
            }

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
                    d_company = str(d_rec.get("company_name", "")).strip() or domain
                    return {
                        "registered": True,
                        "email": clean_email,
                        "company": d_company,
                        "expire_date": exp_date.isoformat() if exp_date else "",
                        "status": "company_annual",
                    }

    return {"registered": False, "email": clean_email}


def _register_free_in_sheets(
    email: str,
    company_name: str,
    user_name: str,
    phone: str = "",
) -> dict[str, Any]:
    opened = _open_sheets()
    if opened is None:
        return {"ok": True, "email": email, "company": company_name, "status": "무료사용"}

    _, users_ws = opened
    now_dt = datetime.now()
    today = now_dt.date()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M")
    clean_email = (email or "").strip().lower()
    domain = clean_email.split("@")[-1].strip().lower() if "@" in clean_email else ""
    pass_end = today + timedelta(days=FREE_PASS_DAYS - 1)

    try:
        headers = users_ws.row_values(1)
        records = users_ws.get_all_records()

        matched_row: int | None = None
        for idx, rec in enumerate(records, start=2):
            if str(rec.get("user_email", "")).strip().lower() == clean_email:
                matched_row = idx
                break

        col_map = {str(h).strip().lower(): i for i, h in enumerate(headers, start=1)}

        def set_col(col_name: str, val: Any) -> None:
            if matched_row is not None:
                c_idx = col_map.get(col_name.lower())
                if c_idx is not None:
                    users_ws.update_cell(matched_row, c_idx, val)

        if matched_row is None:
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
            users_ws.append_row(row_vals, value_input_option="USER_ENTERED")
        else:
            set_col("company_name", company_name)
            set_col("user_name", user_name)
            if phone:
                set_col("phone", phone)
            set_col("plan_type", "free")
            set_col("last_login", now_str)
            if domain:
                set_col("email_domain", domain)

        return {
            "ok": True,
            "email": clean_email,
            "company": company_name,
            "expire_date": pass_end.isoformat(),
            "status": "무료사용",
        }
    except Exception as e:
        return {"ok": False, "message": f"무료 사용 등록 저장 중 오류: {e}"}


def call_auth_webhook(payload: dict, timeout: int = 30) -> dict:
    webhook_url = _get_webhook_url()
    if not webhook_url:
        return {
            "ok": False,
            "no_webhook": True,
            "message": "인증 웹훅 URL(AUTH_WEBHOOK_URL)이 설정되지 않았습니다.",
        }

    req = urllib.request.Request(
        webhook_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_text = resp.read().decode("utf-8", errors="replace").strip()
            if not raw_text:
                return {"ok": False, "message": "서버로부터 빈 응답을 받았습니다."}
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict):
                return parsed
            return {"ok": False, "message": "서버 응답 형식이 올바르지 않습니다."}
    except urllib.error.HTTPError as e:
        return {"ok": False, "message": f"HTTP 오류 ({e.code}): {e.reason}"}
    except urllib.error.URLError as e:
        return {"ok": False, "message": f"네트워크 연결 오류: {e.reason}"}
    except json.JSONDecodeError:
        return {"ok": False, "message": "서버 응답(JSON) 파싱에 실패했습니다."}
    except Exception as e:
        return {"ok": False, "message": f"인증 서버 통신 오류: {e}"}


def ensure_auth_state() -> None:
    defaults = {
        "authenticated": False,
        "otp_sent": False,
        "show_free_register": False,
        "pending_email": "",
        "company_hint": "",
        "is_new_user": False,
        "is_contract_domain": False,
        "reg_company_name": "",
        "reg_user_name": "",
        "reg_phone": "",
        "user_email": "",
        "user_company": "",
        "allowed_products": "HANDAN",
        "expire_date": "",
        "user_status": "",
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


def _activate_session_from_response(res: dict, email: str, company_fallback: str = "") -> None:
    st.session_state["authenticated"] = True
    st.session_state["otp_sent"] = False
    st.session_state["show_free_register"] = False
    st.session_state["pending_email"] = email
    st.session_state["user_email"] = res.get("email") or email
    st.session_state["user_company"] = (
        res.get("company")
        or res.get("company_name")
        or company_fallback
        or st.session_state.get("reg_company_name", "")
    )
    st.session_state["allowed_products"] = res.get("allowed_products", "HANDAN")
    st.session_state["expire_date"] = res.get("expire_date", "")
    st.session_state["user_status"] = res.get("status", "무료사용")


def _render_free_register_form(
    email_default: str = "",
    company_default: str = "",
    key_prefix: str = "free",
) -> bool:
    st.info(
        "무료 사용 등록을 하면 할 때마다 **5일간** 무료로 이용하실 수 있으며, "
        "무료 등록은 **30회**까지 가능합니다."
    )
    st.caption("회사명과 사용자 이름을 입력하면 바로 이용하실 수 있습니다.")

    reg_email = st.text_input(
        "사용자 이메일 주소 *",
        value=email_default,
        placeholder="example@company.co.kr",
        key=f"{key_prefix}_email_input",
    ).strip().lower()
    company_input = st.text_input(
        "회사명 *",
        value=company_default,
        placeholder="예: 한단제어기술",
        key=f"{key_prefix}_company_input",
    ).strip()
    username_input = st.text_input(
        "사용자 이름 *",
        placeholder="예: 김두민",
        key=f"{key_prefix}_username_input",
    ).strip()
    phone_input = st.text_input(
        "전화번호",
        placeholder="예: 010-1234-5678",
        key=f"{key_prefix}_phone_input",
    ).strip()

    if st.button(
        "무료 사용 등록 및 바로 시작",
        type="primary",
        use_container_width=True,
        key=f"btn_{key_prefix}_submit",
    ):
        if not reg_email or "@" not in reg_email:
            st.warning("올바른 이메일 주소를 입력해 주세요.")
            return False
        if not company_input:
            st.warning("회사명을 입력해 주세요.")
            return False
        if not username_input:
            st.warning("사용자 이름을 입력해 주세요.")
            return False

        st.session_state["pending_email"] = reg_email
        st.session_state["reg_company_name"] = company_input
        st.session_state["reg_user_name"] = username_input
        st.session_state["reg_phone"] = phone_input

        with st.spinner("무료 사용 등록 처리 중..."):
            res = _register_free_in_sheets(
                email=reg_email,
                company_name=company_input,
                user_name=username_input,
                phone=phone_input,
            )

            webhook_url = _get_webhook_url()
            if webhook_url:
                wh_res = call_auth_webhook({
                    "action": "register_free",
                    "email": reg_email,
                    "company_name": company_input,
                    "user_name": username_input,
                    "phone": phone_input,
                })
                if isinstance(wh_res, dict) and wh_res.get("ok"):
                    res.update({k: v for k, v in wh_res.items() if v})

        if not res.get("ok"):
            st.error(res.get("message", "무료 사용 등록에 실패했습니다."))
            return False

        _activate_session_from_response(res, reg_email, company_fallback=company_input)
        st.rerun()

    return False


def render_auth_gate() -> bool:
    ensure_auth_state()

    if st.session_state.get("authenticated"):
        return True

    if not st.session_state["otp_sent"]:
        tab_login, tab_free, tab_membership = st.tabs(
            ["등록 사용자 접속", "무료 사용 등록", "연간 멤버십 등록"]
        )

        with tab_login:
            st.caption(
                "기존 등록 사용자는 이메일 주소만 입력하면 접속됩니다. "
                "미가입자는 무료 사용 등록 화면에서 등록 후 바로 이용하실 수 있습니다."
            )
            login_email = st.text_input(
                "사용자 이메일 주소",
                value=st.session_state["pending_email"],
                placeholder="example@company.co.kr",
                key="login_email_input",
            ).strip().lower()

            if st.button("접속하기", type="primary", use_container_width=True, key="btn_login_access"):
                if not login_email or "@" not in login_email:
                    st.warning("올바른 이메일 주소를 입력해 주세요.")
                    return False

                st.session_state["pending_email"] = login_email

                with st.spinner("등록 상태 확인 중..."):
                    sheet_check = _check_registered_in_sheets(login_email)

                if sheet_check.get("registered") is True:
                    _activate_session_from_response(sheet_check, login_email)
                    st.rerun()

                if sheet_check.get("registered") is False:
                    st.session_state["show_free_register"] = True
                    st.session_state["is_new_user"] = True
                    st.rerun()

                if _get_webhook_url():
                    with st.spinner("등록 상태 확인 중..."):
                        res = call_auth_webhook({
                            "action": "request_access",
                            "email": login_email,
                        })
                    if res.get("ok") and not res.get("is_new_user", False):
                        _activate_session_from_response(res, login_email)
                        st.rerun()

                st.session_state["show_free_register"] = True
                st.session_state["is_new_user"] = True
                st.rerun()

            if st.session_state.get("show_free_register"):
                st.divider()
                st.markdown("#### 미가입자 확인됨 — 무료 사용 등록")
                _render_free_register_form(
                    email_default=st.session_state.get("pending_email", login_email),
                    company_default=st.session_state.get("company_hint", ""),
                    key_prefix="login_inline_free",
                )
                if st.button("접속 화면으로 돌아가기", key="btn_reset_free_inline"):
                    st.session_state["show_free_register"] = False
                    st.rerun()

        with tab_free:
            _render_free_register_form(
                email_default=st.session_state.get("pending_email", ""),
                company_default=st.session_state.get("company_hint", ""),
                key_prefix="tab_free",
            )

        with tab_membership:
            st.markdown("### 연간 멤버십 안내")
            st.info(
                "연간 멤버십은 **입금 확인 즉시** 이용 권한이 활성화되며, "
                "**세금계산서는 매월 말일에 일괄 발행**됩니다."
            )
            st.markdown(
                """
- **개인 사용자:** `100,000원 / 년` (VAT 별도)
- **회사 (법인 · 개인사업자):**
  - **10인 미만:** `사용자 수 × 80,000원 / 년` (VAT 별도)
  - **10인 이상:** 별도 계약
- **입금 계좌:** `기업은행 356-010425-01-010 (예금주: 한단제어기술)`
- **등록 절차:**
  1. 위 계좌로 멤버십 비용을 먼저 입금해 주세요. (**입금자명은 반드시 '회사명' 또는 '신청자 성함'**으로 기재)
  2. 아래 신청 정보를 제출하신 뒤 **사업자등록증 사본**을 보내주시면 확인 즉시 활성화해 드립니다.
- **접수 및 문의**
  - 전화 : `031-478-4970`
  - 이메일 : `handancity@handancity.co.kr`
                """
            )

            st.divider()
            st.markdown("#### 연간 멤버십 신청 접수")

            reg_type = st.radio(
                "등록 구분",
                ["개인 등록", "회사 등록"],
                horizontal=True,
                key="mem_reg_type_radio",
            )

            mem_users = []
            mem_company = ""
            mem_depositor = ""
            plan_label = "개인 사용자 (100,000원/년)"
            user_count_val = 1

            if reg_type == "개인 등록":
                st.caption("개인 사용자 등록은 1인 기준 `100,000원 / 년` (VAT 별도)입니다.")
                p_name = st.text_input(
                    "담당자(사용자) 이름 *",
                    placeholder="예: 김두민",
                    key="mem_solo_name",
                ).strip()
                p_phone = st.text_input(
                    "전화번호 *",
                    placeholder="예: 010-1234-5678",
                    key="mem_solo_phone",
                ).strip()
                p_email = st.text_input(
                    "사용자 이메일 주소 *",
                    placeholder="example@email.com",
                    key="mem_solo_email",
                ).strip().lower()
                p_depositor = st.text_input(
                    "입금자명",
                    placeholder="예: 김두민",
                    key="mem_solo_depositor",
                ).strip()

                mem_company = "개인"
                mem_depositor = p_depositor or p_name
                plan_label = "개인 사용자 (100,000원/년)"
                user_count_val = 1
                mem_users = [{
                    "user_name": p_name,
                    "phone": p_phone,
                    "email": p_email,
                }]

            else:
                mem_company = st.text_input(
                    "회사명 *",
                    placeholder="예: 한단제어기술",
                    key="mem_biz_company",
                ).strip()
                mem_depositor = st.text_input(
                    "입금자명",
                    placeholder="예: 한단제어기술",
                    key="mem_biz_depositor",
                ).strip()

                biz_tier = st.selectbox(
                    "회사 규모 구분",
                    [
                        "10인 미만 (사용자 수 × 80,000원/년)",
                        "10인 이상 (별도 계약)",
                    ],
                    key="mem_biz_tier_select",
                )

                if "10인 미만" in biz_tier:
                    user_count_val = int(
                        st.number_input(
                            "등록할 사용자 수 (1~9인)",
                            min_value=1,
                            max_value=9,
                            value=1,
                            step=1,
                            key="mem_biz_count_under10",
                        )
                    )
                    plan_label = f"회사 10인 미만 ({user_count_val}인 × 80,000원/년)"
                    st.caption(f"예상 연간 금액: **{(user_count_val * 80000):,}원 / 년** (VAT 별도)")
                else:
                    user_count_val = int(
                        st.number_input(
                            "등록할 사용자 수 (10인 이상)",
                            min_value=10,
                            max_value=100,
                            value=10,
                            step=1,
                            key="mem_biz_count_over10",
                        )
                    )
                    plan_label = f"회사 10인 이상 별도 계약 ({user_count_val}인)"
                    st.caption("10인 이상 기업은 별도 계약으로 진행됩니다.")

                st.markdown("**사용자별 개별 정보 입력 (담당자 이름 · 전화번호 · 사용자 이메일 주소)**")
                for idx in range(user_count_val):
                    st.markdown(f"**사용자 {idx + 1}**")
                    c1, c2, c3 = st.columns(3)
                    with c1:
                        u_name = st.text_input(
                            "담당자 이름 *",
                            placeholder="예: 홍길동",
                            key=f"mem_u_name_{idx}",
                        ).strip()
                    with c2:
                        u_phone = st.text_input(
                            "전화번호 *",
                            placeholder="예: 010-1234-5678",
                            key=f"mem_u_phone_{idx}",
                        ).strip()
                    with c3:
                        u_email = st.text_input(
                            "사용자 이메일 주소 *",
                            placeholder="user@company.co.kr",
                            key=f"mem_u_email_{idx}",
                        ).strip().lower()
                    mem_users.append({
                        "user_name": u_name,
                        "phone": u_phone,
                        "email": u_email,
                    })

            if st.button("연간 멤버십 신청", type="primary", use_container_width=True, key="btn_mem_submit"):
                if reg_type == "회사 등록" and not mem_company:
                    st.warning("회사명을 입력해 주세요.")
                    return False

                for idx, u in enumerate(mem_users, start=1):
                    if not u["user_name"]:
                        st.warning(f"사용자 {idx}의 담당자 이름을 입력해 주세요.")
                        return False
                    if not u["phone"]:
                        st.warning(f"사용자 {idx}의 전화번호를 입력해 주세요.")
                        return False
                    if not u["email"] or "@" not in u["email"]:
                        st.warning(f"사용자 {idx}의 올바른 이메일 주소를 입력해 주세요.")
                        return False

                primary_user = mem_users[0]
                with st.spinner("멤버십 신청 접수 중..."):
                    res = call_auth_webhook({
                        "action": "request_membership",
                        "email": primary_user["email"],
                        "company_name": mem_company,
                        "user_name": primary_user["user_name"],
                        "phone": primary_user["phone"],
                        "depositor": mem_depositor or mem_company or primary_user["user_name"],
                        "plan_type": plan_label,
                        "user_count": user_count_val,
                        "users": mem_users,
                    })

                if res.get("ok"):
                    st.success(res.get("message", "신청이 접수되었습니다."))
                else:
                    st.error(res.get("message", "신청 처리 중 오류가 발생했습니다."))

    else:
        st.info(f"**{st.session_state['pending_email']}** 로 6자리 인증번호를 발송했습니다. (10분 이내 입력)")

        otp_input = st.text_input(
            "6자리 인증번호",
            max_chars=6,
            placeholder="123456",
            key="otp_code_input",
        ).strip()

        need_extra_info = (
            st.session_state.get("is_new_user", False)
            and not st.session_state.get("is_contract_domain", False)
            and not st.session_state.get("reg_company_name")
        )

        extra_company = st.session_state.get("reg_company_name", "")
        extra_username = st.session_state.get("reg_user_name", "")
        extra_phone = st.session_state.get("reg_phone", "")

        if need_extra_info:
            extra_company = st.text_input(
                "회사명 *",
                value=st.session_state.get("company_hint", ""),
                placeholder="예: 한단제어기술",
                key="otp_extra_company",
            ).strip()
            extra_username = st.text_input(
                "사용자 이름 *",
                placeholder="예: 김두민",
                key="otp_extra_username",
            ).strip()
            extra_phone = st.text_input(
                "전화번호",
                placeholder="예: 010-1234-5678",
                key="otp_extra_phone",
            ).strip()

        col_ok, col_back = st.columns([2, 1])
        with col_ok:
            if st.button("인증 완료", type="primary", use_container_width=True, key="btn_verify_otp"):
                if not otp_input:
                    st.warning("6자리 인증번호를 입력해 주세요.")
                    return False

                with st.spinner("인증번호 확인 중..."):
                    res = call_auth_webhook({
                        "action": "verify_otp",
                        "email": st.session_state["pending_email"],
                        "otp": otp_input,
                        "company_name": extra_company,
                        "user_name": extra_username,
                        "company": st.session_state.get("company_hint", ""),
                        "phone": extra_phone,
                    })

                if not res.get("ok"):
                    st.error(res.get("message", "인증번호 확인에 실패했습니다."))
                    return False

                _activate_session_from_response(
                    res,
                    st.session_state["pending_email"],
                    company_fallback=extra_company,
                )
                st.rerun()

        with col_back:
            if st.button("이메일 다시 입력", use_container_width=True, key="btn_otp_back"):
                st.session_state["otp_sent"] = False
                st.rerun()

    return False


render_login_gate = render_auth_gate