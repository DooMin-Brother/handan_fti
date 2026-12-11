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
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15