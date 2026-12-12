import os
import random
import smtplib
import ssl
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, Optional, Tuple

import streamlit as st

from access_control import (
    clean_domain_input,
    evaluate_and_sync_access,
    get_domain_rule,
    get_user_record,
    is_admin_email,
    normalize_email,
    register_pending_membership,
)

OTP_TTL_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_COOLDOWN_SEC = 30


def _now_kst() -> datetime:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Asia/Seoul"))
    except Exception:
        return datetime.now()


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


def _send_otp_email(
    to_email: str, code: str, purpose: str = "접속 인증"
) -> Tuple[bool, str]:
    smtp_host = _get_secret("SMTP_HOST", "smtp.gmail.com")
    smtp_port_str = _get_secret("SMTP_PORT", "587")
    smtp_user = _get_secret("SMTP_USER", "")
    smtp_pass = _get_secret("SMTP_PASSWORD", "")
    smtp_sender = _get_secret("SMTP_SENDER", smtp_user)

    try:
        smtp_port = int(smtp_port_str)
    except ValueError:
        smtp_port = 587

    if not smtp_user or not smtp_pass or not smtp_sender:
        msg = (
            "SMTP 설정(SMTP_USER / SMTP_PASSWORD / "
            "SMTP_SENDER)이 누락되었습니다."
        )
        return False, msg

    subject = f"[한단제어기술 FTI] {purpose} 인증번호: {code}"
    html_body = f"""
    <div style="font-family: Arial, sans-serif; line-height: 1.6; color: #222;">
      <h3>한단제어기술 FA AI 기술지원 (FTI) 인증번호</h3>
      <p>요청 구분: <strong>{purpose}</strong></p>
      <p>인증번호 6자리: <strong style="font-size: 20px; color: #b91c1c;">{code}</strong></p>
      <p>유효시간: 발송 시점으로부터 <strong>{OTP_TTL_MINUTES}분</strong> 이내</p>
      <p style="color: #666; font-size: 12px;">본인이 요청하지 않은 경우 메일을 무시하시기 바랍니다.</p>
    </div>
    """
    plain_body = f"인증번호: {code} (유효시간 {OTP_TTL_MINUTES}분)"

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_sender
    msg["To"] = to_email
    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        if smtp_port == 465:
            ctx = ssl.create_default_context()
            with smtplib.SMTP_SSL(
                smtp_host, smtp_port, context=ctx, timeout=15
            ) as srv:
                srv.login(smtp_user, smtp_pass)
                srv.sendmail(smtp_sender, [to_email], msg.as_string())
        else:
            ctx = ssl.create_default_context()
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as srv:
                srv.ehlo()
                srv.starttls(context=ctx)
                srv.ehlo()
                srv.login(smtp_user, smtp_pass)
                srv.sendmail(smtp_sender, [to_email], msg.as_string())
        return True, "인증번호를 이메일로 발송했습니다."
    except Exception as exc:
        return False, f"이메일 발송 실패: {exc}"


def _issue_otp(email: str, scope: str, purpose: str) -> Tuple[bool, str]:
    clean_email = normalize_email(email)
    if not clean_email or "@" not in clean_email:
        return False, "올바른 이메일 주소를 입력해 주세요."

    otp_store: Dict[str, Dict[str, Any]] = st.session_state.setdefault(
        "fti_otp_store", {}
    )
    key = f"{scope}::{clean_email}"
    now = _now_kst()

    prev = otp_store.get(key)
    if prev and prev.get("sent_at"):
        elapsed = (now - prev["sent_at"]).total_seconds()
        if elapsed < OTP_RESEND_COOLDOWN_SEC:
            remain = int(OTP_RESEND_COOLDOWN_SEC - elapsed) + 1
            return (
                False,
                f"재발송 대기 중입니다. {remain}초 후에 다시 시도해 주세요.",
            )

    code = f"{random.randint(0, 999999):06d}"
    ok, msg = _send_otp_email(clean_email, code, purpose=purpose)
    if not ok:
        return False, msg

    otp_store[key] = {
        "code": code,
        "expires_at": now + timedelta(minutes=OTP_TTL_MINUTES),
        "sent_at": now,
        "attempts": 0,
        "verified": False,
    }
    return (
        True,
        f"{clean_email} 주소로 인증번호 6자리를 발송했습니다. ({OTP_TTL_MINUTES}분 내 입력)",
    )


def _verify_otp(
    email: str, scope: str, input_code: str
) -> Tuple[bool, str]:
    clean_email = normalize_email(email)
    code_clean = (input_code or "").strip()

    if not clean_email:
        return False, "이메일 주소를 입력해 주세요."
    if (
        not code_clean
        or len(code_clean) != 6
        or not code_clean.isdigit()
    ):
        return (
            False,
            "이메일로 받은 6자리 숫자 인증번호를 입력해 주세요.",
        )

    otp_store: Dict[str, Dict[str, Any]] = st.session_state.setdefault(
        "fti_otp_store", {}
    )
    key = f"{scope}::{clean_email}"
    record = otp_store.get(key)

    if not record:
        return (
            False,
            "먼저 '인증번호 발송' 버튼을 눌러 인증번호를 받아 주세요.",
        )

    now = _now_kst()
    if now > record["expires_at"]:
        return (
            False,
            "인증번호 유효시간(10분)이 만료되었습니다. 다시 발송해 주세요.",
        )

    if record["attempts"] >= OTP_MAX_ATTEMPTS:
        return (
            False,
            "인증 시도 횟수를 초과했습니다. 인증번호를 새로 발송해 주세요.",
        )

    record["attempts"] += 1
    if code_clean != record["code"]:
        rem = OTP_MAX_ATTEMPTS - record["attempts"]
        return False, f"인증번호가 일치하지 않습니다. (남은 시도: {rem}회)"

    record["verified"] = True
    return True, "이메일 인증이 완료되었습니다."


def _complete_login_session(
    email: str, auth_result: Dict[str, Any]
) -> None:
    clean_email = normalize_email(email)
    st.session_state["fti_authenticated"] = True
    st.session_state["fti_user_email"] = clean_email
    st.session_state["fti_user_info"] = auth_result
    st.session_state["fti_login_time"] = _now_kst().strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def logout_fti_user() -> None:
    keys = [
        "fti_authenticated",
        "fti_user_email",
        "fti_user_info",
        "fti_login_time",
    ]
    for k in keys:
        st.session_state.pop(k, None)


def get_authenticated_user() -> Optional[Dict[str, Any]]:
    if not st.session_state.get("fti_authenticated"):
        return None
    email = normalize_email(st.session_state.get("fti_user_email", ""))
    if not email:
        return None
    info = st.session_state.get("fti_user_info") or {}
    info.setdefault("user_email", email)
    return info


def render_auth_gate() -> Optional[Dict[str, Any]]:
    current = get_authenticated_user()
    if current:
        return current

    st.subheader("한단제어기술 FA AI 기술지원 (FTI) 접속")
    st.caption(
        "• 무료 사용자: 5일 단위 최대 30회 이용 (신규·갱신 시 이메일 인증) · "
        "연간 멤버십: 개인 등록은 최초 1회 인증으로 1년 이용 / "
        "기업 등록은 30일마다 이메일 인증"
    )

    tab_login, tab_free, tab_member = st.tabs(
        [
            "등록 사용자 접속",
            "무료 사용 등록",
            "연간 멤버십 등록",
        ]
    )

    # ---------------------------------------------------------
    # 1. 등록 사용자 접속 (기업 등록 30일 주기 OTP 재인증 지원)
    # ---------------------------------------------------------
    with tab_login:
        login_email = (
            st.text_input("이메일 주소 *", key="login_email_input")
            .strip()
            .lower()
        )
        need_corp_otp = bool(
            st.session_state.get("fti_login_require_otp", False)
            and st.session_state.get("fti_login_otp_email", "")
            == login_email
        )

        if need_corp_otp:
            st.warning(
                "기업 등록 계정은 최초 접속 또는 30일마다 "
                "이메일 인증번호 확인이 필요합니다."
            )
            send_corp_otp = st.button(
                "인증번호 발송",
                key="btn_login_send_otp",
                use_container_width=True,
            )
            corp_otp_code = st.text_input(
                "이메일로 받은 인증번호 6자리 *",
                max_chars=6,
                key="login_otp_input",
            ).strip()

            if send_corp_otp:
                if not login_email or "@" not in login_email:
                    st.error("올바른 이메일 주소를 먼저 입력해 주세요.")
                else:
                    ok, msg = _issue_otp(
                        login_email,
                        scope="corp_reauth",
                        purpose="기업 멤버십 30일 주기 인증",
                    )
                    if ok:
                        st.success(msg)
                    else:
                        st.error(msg)

        btn_login = st.button(
            "접속하기",
            key="btn_login_submit",
            type="primary",
            use_container_width=True,
        )
        if btn_login:
            if not login_email or "@" not in login_email:
                st.error("올바른 이메일 주소를 입력해 주세요.")
            else:
                admin_ok = is_admin_email(login_email)
                user_row = None if admin_ok else get_user_record(login_email)
                dom_rule = None if (admin_ok or user_row) else get_domain_rule(login_email)
                if not admin_ok and not user_row and not dom_rule:
                    err_msg = (
                        "등록되지 않은 이메일입니다. '무료 사용 등록' 또는 "
                        "'연간 멤버십 등록' 탭을 이용해 주세요."
                    )
                    st.error(err_msg)
                else:
                    otp_ok_flag = False
                    if need_corp_otp:
                        ok_v, msg_v = _verify_otp(
                            login_email,
                            scope="corp_reauth",
                            input_code=corp_otp_code,
                        )
                        if not ok_v:
                            st.error(msg_v)
                            st.stop()
                        otp_ok_flag = True

                    res = evaluate_and_sync_access(
                        email=login_email,
                        otp_verified=otp_ok_flag,
                        action="LOGIN",
                    )
                    if res.get("allowed"):
                        st.session_state.pop("fti_login_require_otp", None)
                        st.session_state.pop("fti_login_otp_email", None)
                        _complete_login_session(login_email, res)
                        st.success("접속 완료! 기술지원 화면으로 이동합니다.")
                        st.rerun()
                    elif res.get("require_otp"):
                        st.session_state["fti_login_require_otp"] = True
                        st.session_state["fti_login_otp_email"] = login_email
                        st.warning(
                            res.get(
                                "message",
                                "이메일 인증번호를 발송해 확인해 주세요.",
                            )
                        )
                        st.rerun()
                    else:
                        fail_msg = res.get(
                            "message", "접속 권한 확인에 실패했습니다."
                        )
                        st.error(fail_msg)

    # ---------------------------------------------------------
    # 2. 무료 사용 등록 (st.form 기반 자동완성 값 일괄 반영)
    # ---------------------------------------------------------
    with tab_free:
        st.info(
            "신규 무료 사용자는 이메일 인증 후 5일간 최대 30회 이용하실 수 있습니다."
        )

        with st.form("free_reg_form"):
            free_email = (
                st.text_input("이메일 주소 *", key="free_email_input")
                .strip()
                .lower()
            )
            free_company = st.text_input(
                "회사명 *", key="free_company_input"
            ).strip()
            free_name = st.text_input(
                "사용자 이름 *", key="free_name_input"
            ).strip()
            free_phone = st.text_input(
                "전화번호", key="free_phone_input"
            ).strip()
            free_otp_code = st.text_input(
                "이메일로 받은 인증번호 6자리 *",
                max_chars=6,
                key="free_otp_input",
            ).strip()

            col_otp, col_reg = st.columns(2)
            with col_otp:
                send_free_otp = st.form_submit_button(
                    "인증번호 발송",
                    key="btn_free_send_otp",
                    use_container_width=True,
                )
            with col_reg:
                btn_free = st.form_submit_button(
                    "인증 확인 및 무료 등록",
                    key="btn_free_submit",
                    type="primary",
                    use_container_width=True,
                )

            if send_free_otp:
                if not free_email or "@" not in free_email:
                    st.error("올바른 이메일 주소를 먼저 입력해 주세요.")
                elif not free_company or not free_name:
                    st.error("회사명과 사용자 이름을 입력해 주세요.")
                else:
                    ok, msg = _issue_otp(
                        free_email,
                        scope="free_reg",
                        purpose="무료 사용 등록",
                    )
                    if ok:
                        st.success(msg)
                    else:
                        st.error(msg)

            if btn_free:
                if not free_email or "@" not in free_email:
                    st.error("올바른 이메일 주소를 입력해 주세요.")
                elif not free_company or not free_name:
                    st.error("회사명과 사용자 이름을 입력해 주세요.")
                else:
                    ok_otp, msg_otp = _verify_otp(
                        free_email,
                        scope="free_reg",
                        input_code=free_otp_code,
                    )
                    if not ok_otp:
                        st.error(msg_otp)
                    else:
                        res = evaluate_and_sync_access(
                            email=free_email,
                            company_name=free_company,
                            user_name=free_name,
                            phone=free_phone,
                            otp_verified=True,
                            action="FREE_REGISTER",
                        )
                        if res.get("allowed"):
                            _complete_login_session(free_email, res)
                            st.success(
                                "무료 사용 등록 및 인증이 완료되었습니다!"
                            )
                            st.rerun()
                        else:
                            err_free = res.get(
                                "message",
                                "무료 등록 처리 중 오류가 발생했습니다.",
                            )
                            st.error(err_free)

    # ---------------------------------------------------------
    # 3. 연간 멤버십 등록 (pending_members 가등록)
    # ---------------------------------------------------------
    with tab_member:
        st.markdown("### 연간 멤버십 안내")
        st.info(
            "연간 멤버십은 **입금 확인 즉시** 이용 권한이 활성화되며, "
            "**세금계산서는 매월 말일에 일괄 발행**됩니다."
        )
        guide_md = (
            "- **개인 사용자:** `100,000원 / 년` (VAT 별도)\n"
            "- **기업 (법인 · 개인사업자):**\n"
            "  - **10인 미만:** `사용자 수 × 80,000원 / 년` (VAT 별도)\n"
            "  - **10인 이상:** 별도 계약\n"
            "- **입금 계좌:** `기업은행 356-010425-01-010 (예금주: 한단제어기술)`\n"
            "- **등록 절차:**\n"
            "  1. 위 계좌로 멤버십 비용을 먼저 입금해 주세요. "
            "(**입금자명은 반드시 '회사명' 또는 '신청자 성함'으로 기재**)\n"
            "  2. 아래 신청 정보를 제출하신 뒤 **사업자등록증 사본**을 "
            "보내주시면 확인 즉시 활성화해 드립니다.\n"
            "- **접수 및 문의**\n"
            "  - 전화 : `031-478-4970`\n"
            "  - 이메일 : `handancity@handancity.co.kr`"
        )
        st.markdown(guide_md)

        st.divider()
        st.markdown("### 연간 멤버십 신청 접수")

        reg_type = st.radio(
            "등록 구분",
            options=["개인 등록", "기업 등록"],
            horizontal=True,
            key="member_reg_type_input",
        )

        if reg_type == "개인 등록":
            p_cap = (
                "개인 사용자 등록은 1인 기준 `100,000원 / 년` "
                "(VAT 별도)입니다."
            )
            st.caption(p_cap)
            m_email = (
                st.text_input(
                    "이메일 주소 *",
                    placeholder="example@email.com",
                    key="member_p_email_input",
                )
                .strip()
                .lower()
            )
            m_company = st.text_input(
                "회사명",
                placeholder="예: (주)한단제어기술 (소속이 있는 경우 입력)",
                key="member_p_company_input",
            ).strip()
            m_name = st.text_input(
                "사용자 이름 *",
                placeholder="예: 김두민",
                key="member_p_name_input",
            ).strip()
            m_phone = st.text_input(
                "전화번호 *",
                placeholder="예: 010-1234-5678",
                key="member_p_phone_input",
            ).strip()
            m_depositor = st.text_input(
                "입금자 이름",
                placeholder="예: 김두민",
                key="member_p_depositor_input",
            ).strip()

            btn_p = st.button(
                "연간 멤버십 신청 제출",
                key="btn_member_p_submit",
                type="primary",
                use_container_width=True,
            )
            if btn_p:
                if not m_email or not m_name or not m_phone:
                    st.error(
                        "이메일 주소, 사용자 이름, 전화번호를 모두 입력해 주세요."
                    )
                elif "@" not in m_email:
                    st.error("올바른 이메일 주소를 입력해 주세요.")
                else:
                    final_dep = m_depositor or m_name
                    ok_p, msg_p = register_pending_membership(
                        reg_type="개인 등록",
                        company_name=m_company,
                        email_domain="",
                        users_count=1,
                        user_name=m_name,
                        phone=m_phone,
                        user_email=m_email,
                        depositor=final_dep,
                    )
                    if ok_p:
                        st.success(msg_p)
                    else:
                        st.error(msg_p)

        else:
            c_cap = (
                "기업 등록은 10인 미만 기준 `사용자 수 × 80,000원 / 년` "
                "(VAT 별도)입니다. (10인 이상 별도 계약)"
            )
            st.caption(c_cap)
            m_company = st.text_input(
                "회사명 *",
                placeholder="예: (주)한단제어기술",
                key="member_c_company_input",
            ).strip()
            m_domain_raw = (
                st.text_input(
                    "회사 도메인 *",
                    placeholder="예: company.co.kr",
                    key="member_c_domain_input",
                )
                .strip()
                .lower()
            )
            m_users_count = st.number_input(
                "이용 인원(명) *",
                min_value=1,
                max_value=50,
                value=5,
                step=1,
                key="member_c_users_count_input",
            )
            count_int = int(m_users_count)
            if count_int < 10:
                est_amt = count_int * 80000
                st.caption(
                    f"예상 연간 금액(10인 미만 기준): **{est_amt:,}원** "
                    "/ 년 (VAT 별도)"
                )
            else:
                st.caption("10인 이상 기업은 별도 계약 기준으로 안내됩니다.")

            m_depositor = st.text_input(
                "입금자명",
                placeholder="예: (주)한단제어기술",
                key="member_c_depositor_input",
            ).strip()

            st.markdown("#### 등록 사용자 정보")
            corp_users = []
            for idx in range(1, count_int + 1):
                role_txt = " (대표 담당자)" if idx == 1 else ""
                st.markdown(f"**사용자 {idx}{role_txt}**")
                u_email = (
                    st.text_input(
                        f"사용자 {idx} 이메일 주소 *",
                        placeholder="example@company.co.kr",
                        key=f"member_c_u_{idx}_email",
                    )
                    .strip()
                    .lower()
                )
                u_name = st.text_input(
                    f"사용자 {idx} 이름 *",
                    placeholder="예: 김두민",
                    key=f"member_c_u_{idx}_name",
                ).strip()
                u_phone = st.text_input(
                    f"사용자 {idx} 전화번호 *",
                    placeholder="예: 010-1234-5678",
                    key=f"member_c_u_{idx}_phone",
                ).strip()
                corp_users.append(
                    {
                        "index": idx,
                        "email": u_email,
                        "name": u_name,
                        "phone": u_phone,
                    }
                )

            btn_c = st.button(
                "연간 멤버십 신청 제출",
                key="btn_member_c_submit",
                type="primary",
                use_container_width=True,
            )
            if btn_c:
                dom_clean = clean_domain_input(m_domain_raw)
                if not m_company or not dom_clean:
                    st.error("회사명과 회사 도메인을 입력해 주세요.")
                elif "." not in dom_clean:
                    st.error(
                        "올바른 회사 도메인(예: company.co.kr)을 입력해 주세요."
                    )
                else:
                    missing_idx = []
                    invalid_idx = []
                    seen_emails = set()
                    dup_emails = []

                    for u in corp_users:
                        if not u["email"] or not u["name"] or not u["phone"]:
                            missing_idx.append(u["index"])
                        elif "@" not in u["email"]:
                            invalid_idx.append(u["index"])
                        else:
                            if u["email"] in seen_emails:
                                dup_emails.append(u["email"])
                            seen_emails.add(u["email"])

                    if missing_idx:
                        miss_str = ", ".join(map(str, missing_idx))
                        st.error(
                            f"사용자 {miss_str}번의 이메일 주소, 이름, "
                            "전화번호를 모두 입력해 주세요."
                        )
                    elif invalid_idx:
                        inv_str = ", ".join(map(str, invalid_idx))
                        st.error(
                            f"사용자 {inv_str}번의 이메일 주소 형식을 "
                            "확인해 주세요."
                        )
                    elif dup_emails:
                        dup_str = ", ".join(dup_emails)
                        st.error(f"중복된 이메일 주소가 있습니다: {dup_str}")
                    else:
                        final_dep = m_depositor or m_company
                        fail_msgs = []
                        ok_count = 0
                        for u in corp_users:
                            ok_p, msg_p = register_pending_membership(
                                reg_type="기업 등록",
                                company_name=m_company,
                                email_domain=dom_clean,
                                users_count=count_int,
                                user_name=u["name"],
                                phone=u["phone"],
                                user_email=u["email"],
                                depositor=final_dep,
                            )
                            if ok_p:
                                ok_count += 1
                            else:
                                fail_msgs.append(
                                    f"사용자 {u['index']}번: {msg_p}"
                                )

                        if not fail_msgs:
                            ok_summary = (
                                f"총 {ok_count}명의 기업 멤버십 신청이 "
                                "'pending_members' 시트에 가등록되었습니다. "
                                "(입금 확인 후 승인 처리됩니다.)"
                            )
                            st.success(ok_summary)
                        else:
                            st.error("\n".join(fail_msgs))

    return None


# app.py 하위 호환용 별칭
render_login_gate = render_auth_gate