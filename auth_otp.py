import gspread
import requests
import streamlit as st
from google.oauth2.service_account import Credentials

from access_control import evaluate_and_sync_access

def call_auth_webhook(payload: dict) -> dict:
    url = st.secrets.get("AUTH_WEBHOOK_URL", "").strip()
    if not url:
        return {"ok": False, "message": "AUTH_WEBHOOK_URL 설정이 누락되었습니다."}
    try:
        resp = requests.post(url, json=payload, timeout=20)
        return resp.json()
    except Exception as e:
        return {"ok": False, "message": f"인증 서버 통신 오류: {e}"}


def _get_access_worksheets():
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds_info = dict(st.secrets["gcp_service_account"])
    creds = Credentials.from_service_account_info(creds_info, scopes=scopes)
    client = gspread.authorize(creds)

    spreadsheet = client.open("한단제어기술_FTI_고객권한관리")
    return spreadsheet.worksheet("Domains"), spreadsheet.worksheet("Users")


def _sync_after_login() -> None:
    if not st.session_state.get("authenticated", False):
        return
    if st.session_state.get("access_synced", False):
        return

    email = (
        st.session_state.get("pending_email")
        or st.session_state.get("user_email")
        or ""
    ).strip()
    if not email:
        return

    domains_ws, users_ws = _get_access_worksheets()
    access_info = evaluate_and_sync_access(
        domains_ws=domains_ws,
        users_ws=users_ws,
        user_email=email,
        user_name=st.session_state.get("input_user_name", ""),
        company_name=st.session_state.get("input_company", ""),
        phone=st.session_state.get("input_phone", ""),
    )
    st.session_state["access_info"] = access_info
    st.session_state["access_synced"] = True


def render_login_gate() -> bool:
    if st.session_state.get("authenticated", False):
        _sync_after_login()
        return True

    st.subheader("한단제어기술 인공지능 기술지원")

    st.session_state.setdefault("otp_sent", False)
    st.session_state.setdefault("pending_email", "")
    st.session_state.setdefault("is_new_user", False)
    st.session_state.setdefault("is_contract_domain", False)
    st.session_state.setdefault("company_hint", "")
    st.session_state.setdefault("input_company", "")
    st.session_state.setdefault("input_user_name", "")
    st.session_state.setdefault("input_phone", "")

    if not st.session_state["otp_sent"]:
        tab_login, tab_free, tab_membership = st.tabs([
            "등록 사용자 접속",
            "무료 사용 등록",
            "연간 멤버십 등록",
        ])

        with tab_login:
            st.caption("기존 등록 사용자는 이메일 주소만 입력하면 바로 접속됩니다. (30일 경과 시 재인증)")
            login_email = st.text_input(
                "회사 이메일 주소",
                value=st.session_state["pending_email"],
                placeholder="example@company.co.kr",
                key="login_email_input",
            ).strip().lower()

            if st.button("접속하기", type="primary", use_container_width=True, key="btn_login_access"):
                if not login_email or "@" not in login_email:
                    st.warning("올바른 이메일 주소를 입력해 주세요.")
                    return False

                with st.spinner("계정 확인 및 접속 처리 중..."):
                    res = call_auth_webhook({"action": "request_access", "email": login_email})

                if not res.get("ok"):
                    st.error(res.get("message", "접속할 수 없습니다."))
                    return False

                if not res.get("need_otp"):
                    st.session_state["authenticated"] = True
                    st.session_state["user_email"] = res.get("email", login_email)
                    st.session_state["user_company"] = res.get("company", "")
                    st.session_state["user_name"] = res.get("user_name", "")
                    st.session_state["user_phone"] = res.get("phone", "")
                    st.session_state["allowed_products"] = res.get("allowed_products", "HANDAN")
                    st.session_state["expire_date"] = res.get("expire_date", "")
                    st.rerun()

                server_hint = str(res.get("company_hint") or "").strip()
                st.session_state["company_hint"] = server_hint
                st.session_state["otp_sent"] = True
                st.session_state["pending_email"] = login_email
                st.session_state["is_new_user"] = res.get("is_new_user", False)
                st.session_state["is_contract_domain"] = res.get("is_contract_domain", False)
                st.rerun()

        with tab_free:
            st.info(
                "무료 사용 등록 시 **1회 등록당 5일간** 이용하실 수 있으며, "
                "**최대 30회**까지 등록하여 사용하실 수 있습니다."
            )
            st.caption("최초 이용 신청 시 회사명과 사용자 이름을 입력한 뒤 이메일 인증번호를 받아 주세요.")
            reg_email = st.text_input(
                "회사 이메일 주소 *",
                value=st.session_state["pending_email"],
                placeholder="example@company.co.kr",
                key="reg_email_input",
            ).strip().lower()
            company_input = st.text_input(
                "회사명 *",
                value=st.session_state["input_company"],
                placeholder="예: 한단제어기술",
                key="reg_company_input",
            ).strip()
            user_name_input = st.text_input(
                "사용자 이름 *",
                value=st.session_state["input_user_name"],
                placeholder="예: 김두민",
                key="reg_username_input",
            ).strip()
            phone_input = st.text_input(
                "전화번호",
                value=st.session_state["input_phone"],
                placeholder="예: 010-1234-5678",
                key="reg_phone_input",
            ).strip()

            st.session_state["input_company"] = company_input
            st.session_state["input_user_name"] = user_name_input
            st.session_state["input_phone"] = phone_input

            if st.button("인증번호 발송", type="primary", use_container_width=True, key="btn_reg_send_otp"):
                if not reg_email or "@" not in reg_email:
                    st.warning("올바른 이메일 주소를 입력해 주세요.")
                    return False
                if not company_input:
                    st.warning("회사명을 입력해 주세요.")
                    return False
                if not user_name_input:
                    st.warning("사용자 이름을 입력해 주세요.")
                    return False

                with st.spinner("계정 확인 및 인증번호 발송 중..."):
                    res = call_auth_webhook({"action": "request_access", "email": reg_email})

                if not res.get("ok"):
                    st.error(res.get("message", "등록을 진행할 수 없습니다."))
                    return False

                if not res.get("need_otp"):
                    st.session_state["authenticated"] = True
                    st.session_state["user_email"] = res.get("email", reg_email)
                    st.session_state["user_company"] = res.get("company", company_input)
                    st.session_state["user_name"] = res.get("user_name", user_name_input)
                    st.session_state["user_phone"] = res.get("phone", phone_input)
                    st.session_state["allowed_products"] = res.get("allowed_products", "HANDAN")
                    st.session_state["expire_date"] = res.get("expire_date", "")
                    st.rerun()

                server_hint = str(res.get("company_hint") or "").strip()
                st.session_state["company_hint"] = server_hint if server_hint else company_input
                st.session_state["otp_sent"] = True
                st.session_state["pending_email"] = reg_email
                st.session_state["is_new_user"] = res.get("is_new_user", False)
                st.session_state["is_contract_domain"] = res.get("is_contract_domain", False)
                st.rerun()

        with tab_membership:
            st.markdown("### 연간 멤버십 안내")
            st.info(
                "연간 멤버십은 **입금 확인 즉시** 이용 권한이 활성화되며, "
                "**세금계산서는 매월 말일에 일괄 발행**됩니다."
            )
            st.markdown(
                """
                * **개인 사용자:** `100,000원 / 년` (VAT 별도)
                * **회사 (법인 · 개인사업자):**
                  * **10인 미만:** `사용자 수 × 80,000원 / 년` (VAT 별도)
                  * **10인 이상:** 별도 계약
                * **입금 계좌:** `OO은행 000-000000-00-000 (예금주: 한단제어기술)`
                * **등록 절차:**
                  1. 위 계좌로 멤버십 비용을 먼저 입금해 주세요. (**입금자명은 반드시 '회사명' 또는 '신청자 성함'**으로 기재)
                  2. 아래 접수처로 **등록할 이메일(또는 회사 도메인)**과 **사업자등록증 사본**을 보내주시면 확인 즉시 활성화해 드립니다.
                * **접수 및 문의:** [한단제어기술 홈페이지](https://www.handancity.co.kr) · 카카오톡 채널 · 대표 메일 (`callonus@hanmail.net`)
                """
            )

    else:
        st.info(f"**{st.session_state['pending_email']}** 로 6자리 인증번호를 발송했습니다. (10분 이내 입력)")

        otp_code = st.text_input(
            "이메일로 받은 6자리 인증번호",
            max_chars=6,
            placeholder="123456",
            key="step2_otp_input",
        ).strip()

        default_company = st.session_state["company_hint"] or st.session_state["input_company"]
        default_user_name = st.session_state["input_user_name"]
        default_phone = st.session_state["input_phone"]

        company = default_company
        user_name = default_user_name
        phone = default_phone

        if st.session_state["is_new_user"] and not st.session_state["is_contract_domain"]:
            st.markdown("---")
            st.caption("최초 10일 무료 체험 신청 정보를 확인해 주세요. (회사명과 사용자 이름은 필수입니다.)")
            company = st.text_input(
                "회사명 *",
                value=default_company,
                placeholder="예: 한단제어기술",
                key="step2_company_input",
            ).strip()
            user_name = st.text_input(
                "사용자 이름 *",
                value=default_user_name,
                placeholder="예: 김두민",
                key="step2_username_input",
            ).strip()
            phone = st.text_input(
                "전화번호",
                value=default_phone,
                placeholder="예: 010-1234-5678",
                key="step2_phone_input",
            ).strip()

        col1, col2 = st.columns([3, 1])
        with col1:
            if st.button("인증 완료 및 시작하기", type="primary", use_container_width=True, key="btn_verify_otp"):
                if len(otp_code) != 6 or not otp_code.isdigit():
                    st.warning("6자리 숫자 인증번호를 정확히 입력해 주세요.")
                    return False
                if st.session_state["is_new_user"] and not st.session_state["is_contract_domain"]:
                    if not company:
                        st.warning("회사명을 입력해 주세요.")
                        return False
                    if not user_name:
                        st.warning("사용자 이름을 입력해 주세요.")
                        return False

                combined_company = f"{company} {user_name}".strip() if user_name else company

                with st.spinner("인증번호 확인 중..."):
                    res = call_auth_webhook({
                        "action": "verify_otp",
                        "email": st.session_state["pending_email"],
                        "otp": otp_code,
                        "company": combined_company,
                        "company_name": company,
                        "user_name": user_name,
                        "phone": phone,
                    })

                if not res.get("ok"):
                    st.error(res.get("message", "인증에 실패했습니다."))
                    return False

                st.session_state["authenticated"] = True
                st.session_state["user_email"] = res.get("email", st.session_state["pending_email"])
                st.session_state["user_company"] = res.get("company", combined_company)
                st.session_state["user_name"] = res.get("user_name", user_name)
                st.session_state["user_phone"] = res.get("phone", phone)
                st.session_state["allowed_products"] = res.get("allowed_products", "HANDAN")
                st.session_state["expire_date"] = res.get("expire_date", "")
                st.session_state["otp_sent"] = False
                st.rerun()

        with col2:
            if st.button("이메일 변경", use_container_width=True, key="btn_change_email"):
                st.session_state["otp_sent"] = False
                st.session_state["pending_email"] = ""
                st.rerun()

    return False