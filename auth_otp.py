from datetime import datetime
import random
import smtplib
import time
from email.mime.text import MIMEText
from typing import Any

import streamlit as st

from access_control import check_user_and_otp_status, evaluate_and_sync_access

OTP_EXPIRE_SECONDS = 300  # 5분


def _send_otp_email(to_email: str, otp_code: str) -> tuple[bool, str]:
    host = st.secrets.get("SMTP_HOST", "")
    port = int(st.secrets.get("SMTP_PORT", 465))
    user = st.secrets.get("SMTP_USER", "")
    password = st.secrets.get("SMTP_PASS", "")
    from_addr = st.secrets.get("SMTP_FROM", user)

    if not (host and user and password):
        return False, "SMTP 설정(SMTP_HOST, SMTP_USER, SMTP_PASS)이 secrets.toml에 없습니다."

    subject = "[한단제어기술 FTI] 이메일 인증번호 안내"
    body = (
        f"안녕하세요, 한단제어기술 FA AI 기술지원(FTI)입니다.\n\n"
        f"요청하신 이메일 인증번호 6자리는 다음과 같습니다.\n\n"
        f"  인증번호: {otp_code}\n\n"
        f"5분 이내에 화면에 입력해 주세요.\n"
        f"감사합니다."
    )
    msg = MIMEText(body, _charset="utf-8")
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_email

    try:
        with smtplib.SMTP_SSL(host, port, timeout=15) as server:
            server.login(user, password)
            server.sendmail(from_addr, [to_email], msg.as_string())
        return True, "인증번호가 이메일로 발송되었습니다."
    except Exception as e:
        return False, f"이메일 발송 실패: {e}"


def _issue_otp(email: str) -> tuple[bool, str]:
    code = f"{random.randint(100000, 999999)}"
    ok, msg = _send_otp_email(email, code)
    if ok:
        st.session_state["otp_pending_email"] = email
        st.session_state["otp_code"] = code
        st.session_state["otp_issued_at"] = time.time()
    return ok, msg


def _verify_otp(email: str, input_code: str) -> tuple[bool, str]:
    pending_email = st.session_state.get("otp_pending_email", "")
    saved_code = st.session_state.get("otp_code", "")
    issued_at = float(st.session_state.get("otp_issued_at", 0))

    if pending_email != email or not saved_code:
        return False, "먼저 인증번호 발송 버튼을 눌러주세요."
    if time.time() - issued_at > OTP_EXPIRE_SECONDS:
        return False, "인증번호 유효 시간(5분)이 만료되었습니다. 다시 발송해 주세요."
    if input_code.strip() != saved_code:
        return False, "인증번호가 일치하지 않습니다."
    return True, "인증 완료"


def _append_pending_member(
    pending_ws: Any,
    reg_type: str,
    company_name: str,
    users_count: int,
    user_name: str,
    phone: str,
    user_email: str,
    depositor: str,
) -> tuple[bool, str]:
    if pending_ws is None:
        return False, "pending_members 시트가 연결되지 않았습니다."

    try:
        headers = pending_ws.row_values(1)
    except Exception as e:
        return False, f"pending_members 헤더 조회 실패: {e}"

    if not headers:
        return False, "pending_members 시트 1행에 헤더가 없습니다."

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    row_vals = []
    for h in headers:
        k = str(h).strip().lower()
        if k in {"created_at", "timestamp", "신청일시"}:
            row_vals.append(now_str)
        elif k in {"reg_type", "구분", "등록구분"}:
            row_vals.append(reg_type)
        elif k in {"company_name", "회사명"}:
            row_vals.append(company_name)
        elif k in {"users_count", "인원", "신청인원"}:
            row_vals.append(users_count)
        elif k in {"user_name", "name", "이름", "담당자명"}:
            row_vals.append(user_name)
        elif k in {"phone", "전화번호", "연락처"}:
            row_vals.append(phone)
        elif k in {"user_email", "email", "이메일"}:
            row_vals.append(user_email)
        elif k in {"depositor", "입금자명"}:
            row_vals.append(depositor)
        elif k in {"deposit_status", "입금확인"}:
            row_vals.append("미확인")
        else:
            row_vals.append("")

    try:
        pending_ws.append_row(row_vals, value_input_option="USER_ENTERED")
        return True, ""
    except Exception as e:
        return False, f"pending_members 기록 실패: {e}"


def _complete_login(
    domains_ws: Any,
    users_ws: Any,
    email: str,
    company_name: str,
    user_name: str,
    phone: str,
    otp_verified_now: bool,
) -> bool:
    access = evaluate_and_sync_access(
        domains_ws=domains_ws,
        users_ws=users_ws,
        user_email=email,
        user_name=user_name,
        company_name=company_name,
        phone=phone,
        otp_verified_now=otp_verified_now,
    )
    if not access.get("allowed", False):
        st.error(access.get("status_badge", "이용 권한이 없습니다."))
        return False

    user_info = {
        "email": email,
        "company_name": company_name or access.get("company_name", ""),
        "user_name": user_name,
        "phone": phone,
        **access,
    }
    st.session_state["authenticated_user"] = user_info
    st.rerun()
    return True


def _render_registration_tab(
    tab_prefix: str,
    button_label: str,
    info_text: str,
    domains_ws: Any,
    users_ws: Any,
) -> None:
    st.info(info_text)

    email = st.text_input(
        "이메일 주소 *",
        placeholder="name@company.co.kr",
        autocomplete="email",
        key=f"{tab_prefix}_email",
    ).strip().lower()
    company_name = st.text_input(
        "회사명 *",
        placeholder="예: 한단제어기술",
        autocomplete="new-password",
        key=f"{tab_prefix}_company",
    ).strip()
    user_name = st.text_input(
        "사용자 이름 *",
        placeholder="예: 김두민",
        autocomplete="new-password",
        key=f"{tab_prefix}_name",
    ).strip()
    phone = st.text_input(
        "전화번호",
        placeholder="예: 010-1234-5678",
        autocomplete="new-password",
        key=f"{tab_prefix}_phone",
    ).strip()

    col1, col2 = st.columns([1, 1])
    with col1:
        if st.button("인증번호 발송", use_container_width=True, key=f"{tab_prefix}_send_btn"):
            if not email or "@" not in email:
                st.error("올바른 이메일 주소를 입력해 주세요.")
            else:
                ok, msg = _issue_otp(email)
                if ok:
                    st.success(msg)
                else:
                    st.error(msg)

    otp_input = st.text_input(
        "이메일로 받은 인증번호 6자리 *",
        max_chars=6,
        placeholder="6자리 숫자 입력",
        autocomplete="one-time-code",
        key=f"{tab_prefix}_otp",
    )

    with col2:
        if st.button(button_label, type="primary", use_container_width=True, key=f"{tab_prefix}_verify_btn"):
            if not email or "@" not in email:
                st.error("올바른 이메일 주소를 입력해 주세요.")
                return
            if not company_name or not user_name:
                st.error("회사명과 사용자 이름을 입력해 주세요.")
                return
            ok, msg = _verify_otp(email, otp_input)
            if not ok:
                st.error(msg)
                return
            _complete_login(
                domains_ws=domains_ws,
                users_ws=users_ws,
                email=email,
                company_name=company_name,
                user_name=user_name,
                phone=phone,
                otp_verified_now=True,
            )


def render_auth_gate(
    domains_ws: Any = None,
    users_ws: Any = None,
    pending_ws: Any = None,
) -> dict[str, Any] | None:
    if st.session_state.get("authenticated_user"):
        return st.session_state["authenticated_user"]

    st.markdown("## 한단제어기술 FA AI 기술지원 (FTI) 접속")
    st.caption(
        "• 무료 사용자: 5일 단위 최대 30회 이용 (신규·갱신 시 이메일 인증)\n"
        "• 연간 멤버십: 개인 등록은 최초 1회 인증으로 1년 이용 / 회사 등록은 30일마다 이메일 인증"
    )

    tab1, tab2, tab3 = st.tabs(["등록 사용자 접속", "무료 사용 등록", "연간 멤버십 등록"])

    # 1. 등록 사용자 접속 탭
    with tab1:
        default_email = st.session_state.get("last_input_email", "")
        email = st.text_input(
            "등록된 이메일 주소 *",
            value=default_email,
            placeholder="name@company.co.kr",
            autocomplete="email",
            key="tab1_email",
        ).strip().lower()

        if st.button("접속하기", type="primary", use_container_width=True, key="tab1_login_btn"):
            if not email or "@" not in email:
                st.error("올바른 이메일 주소를 입력해 주세요.")
            else:
                st.session_state["last_input_email"] = email
                status = check_user_and_otp_status(domains_ws, users_ws, email)
                st.session_state["auth_check_status"] = status
                st.session_state["auth_check_email"] = email

                if not status["need_otp"]:
                    prof = status["profile"]
                    _complete_login(
                        domains_ws=domains_ws,
                        users_ws=users_ws,
                        email=email,
                        company_name=prof.get("company_name", ""),
                        user_name=prof.get("user_name", ""),
                        phone=prof.get("phone", ""),
                        otp_verified_now=False,
                    )

        status = st.session_state.get("auth_check_status")
        checked_email = st.session_state.get("auth_check_email", "")

        if status and checked_email == email and status.get("need_otp"):
            if not status.get("exists"):
                st.warning("등록되지 않은 이메일입니다. 상단의 '무료 사용 등록' 또는 '연간 멤버십 등록' 탭에서 먼저 등록해 주세요.")
            else:
                st.divider()
                st.info(status.get("reason", "이용 기간 갱신을 위해 이메일 인증이 필요합니다."))
                prof = status.get("profile", {})

                col1, col2 = st.columns([1, 1])
                with col1:
                    if st.button("인증번호 발송", use_container_width=True, key="tab1_send_otp"):
                        ok, msg = _issue_otp(email)
                        if ok:
                            st.success(msg)
                        else:
                            st.error(msg)

                otp_input = st.text_input(
                    "이메일로 받은 인증번호 6자리 *",
                    max_chars=6,
                    placeholder="6자리 숫자 입력",
                    autocomplete="one-time-code",
                    key="tab1_otp_input",
                )

                with col2:
                    if st.button("인증 확인 및 접속", type="primary", use_container_width=True, key="tab1_verify_otp"):
                        ok, msg = _verify_otp(email, otp_input)
                        if not ok:
                            st.error(msg)
                        else:
                            _complete_login(
                                domains_ws=domains_ws,
                                users_ws=users_ws,
                                email=email,
                                company_name=prof.get("company_name", ""),
                                user_name=prof.get("user_name", ""),
                                phone=prof.get("phone", ""),
                                otp_verified_now=True,
                            )

    # 2. 무료 사용 등록 탭
    with tab2:
        _render_registration_tab(
            tab_prefix="free",
            button_label="인증 확인 및 무료 등록",
            info_text="신규 무료 사용자는 이메일 인증 후 5일간 최대 30회 이용하실 수 있습니다.",
            domains_ws=domains_ws,
            users_ws=users_ws,
        )

    # 3. 연간 멤버십 등록 탭
    with tab3:
        st.markdown("### 연간 멤버십 안내")
        st.info("연간 멤버십은 **입금 확인 즉시** 이용 권한이 활성화되며, **세금계산서는 매월 말일에 일괄 발행**됩니다.")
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
  - 전화: `031-478-4970`
  - 이메일: `handancity@handancity.co.kr`
            """
        )

        st.divider()
        st.markdown("### 연간 멤버십 신청 접수")

        reg_type = st.radio(
            "등록 구분",
            ["개인 등록", "회사 등록"],
            horizontal=True,
            key="member_reg_type",
        )

        if reg_type == "개인 등록":
            st.caption("개인 사용자 등록은 1인 기준 `100,000원 / 년` (VAT 별도)입니다.")
            m_company = ""
            m_users = 1
        else:
            st.caption("회사 등록은 10인 미만 기준 `사용자 수 × 80,000원 / 년` (VAT 별도)입니다.")
            m_company = st.text_input("회사명 *", placeholder="예: 한단제어기술", autocomplete="new-password", key="m_company").strip()
            m_users = st.number_input("신청 사용자 수 (명) *", min_value=1, max_value=100, value=2, step=1, key="m_users")

        m_name = st.text_input("담당자(사용자) 이름 *", placeholder="예: 김두민", autocomplete="new-password", key="m_name").strip()
        m_phone = st.text_input("전화번호 *", placeholder="예: 010-1234-5678", autocomplete="new-password", key="m_phone").strip()
        m_email = st.text_input("사용자 이메일 주소 *", placeholder="example@email.com", autocomplete="email", key="m_email").strip().lower()
        m_depositor = st.text_input("입금자명", placeholder="입금하신 분 성함 또는 회사명", autocomplete="new-password", key="m_depositor").strip()

        if st.button("연간 멤버십 신청 제출", type="primary", use_container_width=True, key="m_submit_btn"):
            if not (m_name and m_phone and m_email and "@" in m_email):
                st.error("필수 항목(이름, 전화번호, 이메일 주소)을 올바르게 입력해 주세요.")
            elif reg_type == "회사 등록" and not m_company:
                st.error("회사명을 입력해 주세요.")
            else:
                host = st.secrets.get("SMTP_HOST", "")
                port = int(st.secrets.get("SMTP_PORT", 465))
                user = st.secrets.get("SMTP_USER", "")
                password = st.secrets.get("SMTP_PASS", "")
                from_addr = st.secrets.get("SMTP_FROM", user)

                body = (
                    f"[연간 멤버십 신청 접수]\n\n"
                    f"- 등록 구분: {reg_type}\n"
                    f"- 회사명: {m_company or '-'}\n"
                    f"- 신청 인원: {m_users}명\n"
                    f"- 담당자(사용자) 이름: {m_name}\n"
                    f"- 전화번호: {m_phone}\n"
                    f"- 이메일: {m_email}\n"
                    f"- 입금자명: {m_depositor or '-'}\n"
                )
                msg = MIMEText(body, _charset="utf-8")
                msg["Subject"] = f"[FTI 멤버십 신청] {m_company or m_name} ({reg_type})"
                msg["From"] = from_addr
                msg["To"] = "handancity@handancity.co.kr"

                try:
                    with smtplib.SMTP_SSL(host, port, timeout=15) as server:
                        server.login(user, password)
                        server.sendmail(from_addr, ["handancity@handancity.co.kr"], msg.as_string())

                    p_ok, p_err = _append_pending_member(
                        pending_ws=pending_ws,
                        reg_type=reg_type,
                        company_name=m_company,
                        users_count=int(m_users),
                        user_name=m_name,
                        phone=m_phone,
                        user_email=m_email,
                        depositor=m_depositor,
                    )
                    if p_ok:
                        st.success("신청이 정상 접수되었으며 가등록 명단에 기록되었습니다. 입금 확인 후 즉시 이용 권한을 활성화해 드리겠습니다.")
                    else:
                        st.success("신청 메일은 정상 발송되었습니다. 입금 확인 후 즉시 이용 권한을 활성화해 드리겠습니다.")
                        if p_err:
                            st.caption(f"가등록 시트 안내: {p_err}")
                except Exception as e:
                    st.error(f"신청 접수 메일 발송 실패: {e}")

    return None


render_login_gate = render_auth_gate