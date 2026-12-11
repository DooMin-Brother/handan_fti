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
        phone=