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


def _send_otp_email(to_email: str, code: str, purpose: str = "접속 인증") -> Tuple[bool, str]:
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
        return False, "SMTP 설정(SMTP_USER / SMTP_PASSWORD / SMTP_SENDER)이 누락되었습니다."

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

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_sender
    msg["To"] = to_email
    msg.attach(MIMEText(f"인증번호: {code} (유효시간 {OTP_TTL_MINUTES}분)", "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        if smtp_port == 465:
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(smtp_host, smtp_port, context=context, timeout=15) as server:
                server.login(smtp_user, smtp_pass)
                server.sendmail(smtp_sender, [to_email], msg.as_string())
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                server.ehlo()
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
                server.login(smtp_user, smtp_pass)
                server.sendmail(smtp_sender, [to_email], msg.as_string())
        return True, "인증번호를 이메일로 발송했습니다."
    except Exception as exc:
        return False, f"이메일 발송 실패: {exc}"


def _issue_otp(email: str, scope: str, purpose: str) -> Tuple[bool, str]:
    clean_email = normalize_email(email)
    if not clean_email or "@" not in clean_email:
        return False, "올바른 이메일 주소를 입력해 주세요."

    otp_store: Dict[str, Dict[str, Any]] = st.session_state.setdefault("fti_otp_store", {})
    key = f"{scope}::{clean_email}"
    now = _now_kst()

    prev = otp_store.get(key)
    if prev and prev.get("sent_at"):
        elapsed = (now - prev["sent_at"]).total_seconds()
        if elapsed < OTP_RESEND_COOLDOWN_SEC:
            remain = int(OTP_RESEND_COOLDOWN_SEC - elapsed) + 1
            return False, f"재발송 대기 중입니다. {remain}초 후에 다시 시도해 주세요."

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
    return True, f"{clean_email} 주소로 인증번호 6자리를 발송했습니다. ({OTP_TTL_MINUTES}분 내 입력)"


def _verify_otp(email: str, scope: str, input_code: str) -> Tuple[bool, str]:
    clean_email = normalize_email(email)
    code_clean = (input_code or "").strip()

    if not clean_email:
        return False, "이메일 주소를 입력해 주세요."
    if not code_clean or len(code_clean) != 6 or not code_clean.isdigit():
        return False, "이메일로 받은 6자리 숫자 인증번호를 입력해 주세요."

    otp_store: Dict[str, Dict[str, Any]] = st.session_state.setdefault("fti_otp_store", {})
    key = f"{scope}::{clean_email}"
    record = otp_store.get(key)

    if not record:
        return False, "먼저 '인증번호 발송' 버튼을 눌러 인증번호를 받아 주세요."

    now = _now_kst()
    if now > record["expires_at"]:
        return False, "인증번호 유효시간(10분)이 만료되었습니다. 다시 발송해 주세요."

    if record["attempts"] >= OTP_MAX_ATTEMPTS:
        return False, "인증 시도 횟수를 초과했습니다. 인증번호를 새로 발송해 주세요."

    record["attempts"] += 1
    if code_clean != record["code"]:
        rem = OTP_MAX_ATTEMPTS - record["attempts"]
        return False, f"인증번호가 일치하지 않습니다. (남은 시도: {rem}회)"

    record["verified"] = True
    return True, "이메일 인증이 완료되었습니다."


def _complete_login_session(email: str, auth_result: Dict[str, Any]) -> None:
    clean_email = normalize_email(email)
    st.session_state["fti_authenticated"] = True
    st.session_state["fti_user_email"] = clean_email
    st.session_state["fti_user_info"] = auth_result
    st.session_state["fti_login_time"] = _now_kst().strftime("%Y-%m-%d %H:%M:%S")


def logout_fti_user() -> None:
    for k in [
        "fti_authenticated",
        "fti_user_email",
        "fti_user_info",
        "fti_login_time",
    ]:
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
        "연간 멤버십: 개인 등록은 최초 1회 인증으로 1년 이용 / 기업 등록은 30일마다 이메일 인증"
    )

    tab_login, tab_free, tab_member = st.tabs([
        "등록 사용자 접속",
        "무료 사용 등록",
        "연간 멤버십 등록",
    ])

    # ---------------------------------------------------------
    # 1. 등록 사용자 접속
    # ---------------------------------------------------------
    with tab_login:
        login_email = st.text_input("이메일 주소 *", key="login_email_input").strip().lower()

        if st.button("접속하기", key="btn_login_submit", type="primary", use_container_width=True):
            if not login_email or "@" not in login_email:
                st.error("올바른 이메일 주소를 입력해 주세요.")
            else:
                user_row = get_user_record(login_email)
                domain_rule = get_domain_rule(login_email)
                if not user_row and not domain_rule and not is_admin_email(login_email):
                    st.error(
                        "등록되지 않은 이메일입니다. '무료 사용 등록' 또는 '연간 멤버십 등록' 탭을 이용해 주세요."
                    )
                else:
                    res = evaluate_and_sync_access(
                        email=login_email,
                        otp_verified=True,
                        action="LOGIN",
                    )
                    if res.get("allowed"):
                        _complete_login_session(login_email, res)
                        st.success("접속 완료! 기술지원 화면으로 이동합니다.")
                        st.rerun()
                    else:
                        st.error(res.get("message", "접속 권한 확인에 실패했습니다."))

    # ---------------------------------------------------------
    # 2. 무료 사용 등록
    # ---------------------------------------------------------
    with tab_free:
        st.info("신규 무료 사용자는 이메일 인증 후 5일간 최대 30회 이용하실 수 있습니다.")

        free_email = st.text_input("이메일 주소 *", key="free_email_input").strip().lower()
        free_company = st.text_input("회사명 *", key="free_company_input").strip()
        free_name = st.text_input("사용자 이름 *", key="free_name_input").strip()
        free_phone = st.text_input("전화번호", key="free_phone_input").strip()

        send_free_otp = st.button("인증번호 발송", key="btn_free_send_otp", use_container_width=True)
        free_otp_code = st.text_input(
            "이메일로 받은 인증번호 6자리 *",
            max_chars=6,
            key="free_otp_input",
        ).strip()

        if send_free_otp:
            if not free_email or "@" not in free_email:
                st.error("올바른 이메일 주소를 먼저 입력해 주세요.")
            elif not free_company or not free_name:
                st.error("회사명과 사용자 이름을 입력해 주세요.")
            else:
                ok, msg = _issue_otp(free_email, scope="free_reg", purpose="무료 사용 등록")
                if ok:
                    st.success(msg)
                else:
                    st.error(msg)

        if st.button("인증 확인 및 무료 등록", key="btn_free_submit", type="primary", use_container_width=True):
            if not free_email or "@" not in free_email:
                st.error("올바른 이메일 주소를 입력해 주세요.")
            elif not free_company or not free_name:
                st.error("회사명과 사용자 이름을 입력해 주세요.")
            else:
                ok_otp, msg_otp = _verify_otp(free_email, scope="free_reg", input_code=free_otp_code)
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