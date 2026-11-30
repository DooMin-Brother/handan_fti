import requests
import streamlit as st


def call_auth_webhook(payload: dict) -> dict:
    url = st.secrets.get("AUTH_WEBHOOK_URL", "").strip()
    if not url:
        return {"ok": False, "message": "AUTH_WEBHOOK_URL 설정이 누락되었습니다."}
    try:
        resp = requests.post(url, json=payload, timeout=20)
        return resp.json()
    except Exception as e:
        return {"ok": False, "message": f"인증 서버 통신 오류: {e}"}


def render_login_gate() -> bool:
    if st.session_state.get("authenticated", False):
        return True

    st.subheader("한단제어기술 인공지능 기술지원 로그인")
    st.caption("기존 등록 사용자는 이메일 주소만 입력하면 바로 접속됩니다. (최초 신청 시 회사명·사용자 이름 필수, 30일마다 재인증)")

    st.session_state.setdefault("otp_sent", False)
    st.session_state.setdefault("pending_email", "")
    st.session_state.setdefault("is_new_user", False)
    st.session_state.setdefault("is_contract_domain", False)
    st.session_state.setdefault("company_hint", "")
    st.session_state.setdefault("input_company", "")
    st.session_state.setdefault("input_user_name", "")
    st.session_state.setdefault("input_phone", "")

    email = st.text_input(
        "회사 이메일 주소",
        value=st.session_state["pending_email"],
        placeholder="example@company.co.kr",
        disabled=st.session_state["otp_sent"],
        key="auth_email_input",
    ).strip().lower()

    if not st.session_state["otp_sent"]:
        company_input = st.text_input(
            "회사명 (최초 신청 시 필수)",
            value=st.session_state["input_company"],
            placeholder="예: 한단제어기술",
            key="step1_company_input",
        ).strip()
        user_name_input = st.text_input(
            "사용자 이름 (최초 신청 시 필수)",
            value=st.session_state["input_user_name"],
            placeholder="예: 김두민",
            key="step1_username_input",
        ).strip()
        phone_input = st.text_input(
            "전화번호",
            value=st.session_state["input_phone"],
            placeholder="예: 010-1234-5678",
            key="step1_phone_input",
        ).strip()

        st.session_state["input_company"] = company_input
        st.session_state["input_user_name"] = user_name_input
        st.session_state["input_phone"] = phone_input

        if st.button("접속 / 인증번호 받기", type="primary", use_container_width=True, key="btn_request_otp"):
            if not email or "@" not in email:
                st.warning("올바른 이메일 주소를 입력해 주세요.")
                return False

            with st.spinner("계정 확인 및 접속 처리 중..."):
                res = call_auth_webhook({"action": "request_access", "email": email})

            if not res.get("ok"):
                st.error(res.get("message", "접속할 수 없습니다."))
                return False

            if not res.get("need_otp"):
                st.session_state["authenticated"] = True
                st.session_state["user_email"] = res.get("email", email)
                st.session_state["user_company"] = res.get("company", company_input)
                st.session_state["user_name"] = res.get("user_name", user_name_input)
                st.session_state["user_phone"] = res.get("phone", phone_input)
                st.session_state["allowed_products"] = res.get("allowed_products", "HANDAN")
                st.session_state["expire_date"] = res.get("expire_date", "")
                st.rerun()

            server_hint = str(res.get("company_hint") or "").strip()
            st.session_state["company_hint"] = server_hint if server_hint else company_input
            st.session_state["otp_sent"] = True
            st.session_state["pending_email"] = email
            st.session_state["is_new_user"] = res.get("is_new_user", False)
            st.session_state["is_contract_domain"] = res.get("is_contract_domain", False)
            st.rerun()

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