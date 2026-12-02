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
                "사용자 이메일 주소",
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
                "무료 사용 등록을 하면 할 때마다 **5일간** 무료로 이용하실 수 있으며, "
                "무료 등록은 **30회**까지 가능합니다."
            )
            st.caption("최초 이용 신청 시 회사명과 사용자 이름을 입력한 뒤 이메일 인증번호를 받아 주세요.")
            reg_email = st.text_input(
                "사용자 이메일 주소 *",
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
- **개인 사용자:** `100,000원 / 년` (VAT 별도)
- **회사 (법인 · 개인사업자):**
  - **10인 미만:** `사용자 수 × 80,000원 / 년` (VAT 별도)
  - **10인 이상:** 별도 계약
- **입금 계좌:** `기업은행 356-010425-01-010 (예금주: 한단제어기술)`
- **등록 절차:**
  1. 위 계좌로 멤버십 비용을 먼저 입금해 주세요. (**입금자명은 반드시 '회사명' 또는 '신청자 성함'**으로 기재)
  2. 아래 신청 정보를 제출하신 뒤 **사업자등록증 사본**을 보내주시면 확인 즉시 활성화해 드립니다.
- - **접수 및 문의**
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
                    "이메일 아이디 *",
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

                st.markdown("**사용자별 개별 정보 입력 (담당자 이름 · 전화번호 · 이메일 아이디)**")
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
                            "이메일 아이디 *",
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