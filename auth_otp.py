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
    """인증 통과 시 True 반환, 미인증 시 로그인 UI 표시 후 False 반환"""
    if st.session_state.get("authenticated", False):
        return True

    st.subheader("한단제어기술 FTI 기술지원 로그인")
    st.caption("회사 이메일로 인증 후 이용하실 수 있습니다. (보안 유지를 위해 30일마다 1회 이메일 인증을 진행합니다.)")

    # 상태 초기화
    st.session_state.setdefault("otp_sent", False)
    st.session_state.setdefault("pending_email", "")
    st.session_state.setdefault("is_new_user", False)
    st.session_state.setdefault("is_contract_domain", False)
    st.session_state.setdefault("company_hint", "")

    email = st.text_input(
        "회사 이메일 주소",
        value=st.session_state["pending_email"],
        placeholder="example@company.co.kr",
        disabled=st.session_state["otp_sent"],
    ).strip().lower()

    if not st.session_state["otp_sent"]:
        if st.button("접속 / 인증번호 받기", type="primary", use_container_width=True):
            if not email or "@" not in email:
                st.warning("올바른 이메일 주소를 입력해 주세요.")
                return False

            with st.spinner("계정 확인 및 인증번호 발송 중..."):
                res = call_auth_webhook({"action": "request_access", "email": email})

            if not res.get("ok"):
                st.error(res.get("message", "접속할 수 없습니다."))
                return False

            # 30일 이내 인증된 기존 회원은 즉시 통과
            if not res.get("need_otp"):
                st.session_state["authenticated"] = True
                st.session_state["user_email"] = res.get("email", email)
                st.session_state["user_company"] = res.get("company", "")
                st.session_state["allowed_products"] = res.get("allowed_products", "HANDAN")
                st.session_state["expire_date"] = res.get("expire_date", "")
                st.rerun()

            # 6자리 OTP 입력 단계로 전환
            st.session_state["otp_sent"] = True
            st.session_state["pending_email"] = email
            st.session_state["is_new_user"] = res.get("is_new_user", False)
            st.session_state["is_contract_domain"] = res.get("is_contract_domain", False)
            st.session_state["company_hint"] = res.get("company_hint", "")
            st.rerun()

    else:
        st.info(f"**{st.session_state['pending_email']}** 로 6자리 인증번호를 발송했습니다. (10분 이내 입력)")

        otp_code = st.text_input("이메일로 받은 6자리 인증번호", max_chars=6, placeholder="123456").strip()

        company = st.session_state["company_hint"]
        phone = ""

        # 신규 무료 체험자(미계약 도메인)인 경우 업체명/연락처 추가 입력
        if st.session_state["is_new_user"] and not st.session_state["is_contract_domain"]:
            st.markdown("---")
            st.caption("최초 10일 무료 체험 신청 정보를 입력해 주세요.")
            company = st.text_input("업체명 / 담당자명", value=company, placeholder="예: (주)한단기계 홍길동").strip()
            phone = st.text_input("연락처", placeholder="예: 010-1234-5678").strip()

        col1, col2 = st.columns([3, 1])
        with col1:
            if st.button("인증 완료 및 시작하기", type="primary", use_container_width=True):
                if len(otp_code) != 6 or not otp_code.isdigit():
                    st.warning("6자리 숫자 인증번호를 정확히 입력해 주세요.")
                    return False
                if st.session_state["is_new_user"] and not st.session_state["is_contract_domain"] and not company:
                    st.warning("업체명 / 담당자명을 입력해 주세요.")
                    return False

                with st.spinner("인증번호 확인 중..."):
                    res = call_auth_webhook({
                        "action": "verify_otp",
                        "email": st.session_state["pending_email"],
                        "otp": otp_code,
                        "company": company,
                        "phone": phone,
                    })

                if not res.get("ok"):
                    st.error(res.get("message", "인증에 실패했습니다."))
                    return False

                # 인증 성공 -> 세션 저장 후 진입
                st.session_state["authenticated"] = True
                st.session_state["user_email"] = res.get("email", st.session_state["pending_email"])
                st.session_state["user_company"] = res.get("company", company)
                st.session_state["allowed_products"] = res.get("allowed_products", "HANDAN")
                st.session_state["expire_date"] = res.get("expire_date", "")
                st.session_state["otp_sent"] = False
                st.rerun()

        with col2:
            if st.button("이메일 변경", use_container_width=True):
                st.session_state["otp_sent"] = False
                st.session_state["pending_email"] = ""
                st.rerun()

    return False