from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
import requests
import streamlit as st
import extra_streamlit_components as stx
from supabase import create_client, Client

TRIAL_DAYS_LIMIT = 5        # 일반회원 무료 체험 기간 (5일)
TRIAL_TOTAL_QUOTA = 30      # 일반회원 무료 체험 총 질문 한도 (30회)
REAUTH_INTERVAL_DAYS = 30   # 기업·유료 회원 유효성 정기 재확인 주기 (30일)

COOKIE_TICKET_NAME = "fti_ticket"  # 고정 서명 티켓 쿠키 키

# 관리자 판별 기준
ADMIN_PLANS = {"관리자무료"}
ADMIN_EMAILS = {
    "callonus@handancity.co.kr",
    "handancity@hanmail.net",
    "callonus@hanmail.net",
    "dooroodroo@gmail.com",
    "ht.kim@handancity.co.kr",
}

PUBLIC_EMAIL_DOMAINS = {
    "naver.com", "hanmail.net", "daum.net", "nate.com",
    "gmail.com", "kakao.com", "hotmail.com", "outlook.com",
    "yahoo.com", "yahoo.co.kr", "icloud.com", "me.com",
}

PAID_PLAN_TYPES = {
    "paid", "enterprise", "company",
    "연간개인",
    "연간기업",
    "연간기업(10인미만)",
    "연간기업(10~30인)",
    "연간기업(31인이상)",
    "관리자무료",
}

CORPORATE_PLAN_TYPES = {
    "company",
    "연간기업",
    "연간기업(10인미만)",
    "연간기업(10~30인)",
    "연간기업(31인이상)",
}

COMPANY_SEAT_LIMITS = {
    "연간기업(10인미만)": 9,
    "연간기업(10~30인)": 30,
    "연간기업(31인이상)": None,
    "연간기업": None,
    "관리자무료": None,
}


@st.cache_resource
def get_supabase() -> Client:
    url = st.secrets["SUPABASE_URL"]
    key = st.secrets["SUPABASE_KEY"]
    return create_client(url, key)


def _get_signing_secret() -> bytes:
    raw_secret = str(st.secrets.get("SUPABASE_KEY", "handan-fti-fallback-secret"))
    return raw_secret.encode("utf-8")


def _create_signed_ticket(user_id: str, email: str, ts_val: int | None = None) -> str:
    """새로고침해도 바뀌지 않는 30일 유효 고정 서명 티켓 생성"""
    ts_str = str(ts_val if ts_val is not None else int(time.time()))
    payload = f"{user_id}|{email}|{ts_str}"
    sig = hmac.new(_get_signing_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    raw_ticket = f"{payload}|{sig}"
    return urllib.parse.quote(raw_ticket, safe="")


def _verify_signed_ticket(raw_cookie: str) -> tuple[str, str, int] | None:
    """쿠키의 고정 티켓 서명을 검증하고 (user_id, email, login_ts) 반환"""
    if not raw_cookie:
        return None
    try:
        decoded = urllib.parse.unquote(str(raw_cookie).strip())
        parts = decoded.split("|")
        if len(parts) != 4:
            return None
        user_id, email, ts_str, sig = parts
        payload = f"{user_id}|{email}|{ts_str}"
        expected_sig = hmac.new(
            _get_signing_secret(), payload.encode("utf-8"), hashlib.sha256
        ).hexdigest()[:24]
        if not hmac.compare_digest(sig, expected_sig):
            return None
        return user_id, email.strip().lower(), int(float(ts_str))
    except Exception:
        return None


def is_admin_user() -> bool:
    if not st.session_state.get("sb_user_id"):
        return False
    profile = st.session_state.get("sb_profile") or {}
    plan = (profile.get("plan") or "").strip()
    email = (profile.get("email") or st.session_state.get("user_email") or "").strip().lower()
    return plan in ADMIN_PLANS or email in ADMIN_EMAILS


def _apply_role_based_ui() -> None:
    if is_admin_user():
        return
    st.markdown(
        """
        <style>
        #MainMenu, [data-testid="stMainMenu"] {display: none !important;}
        [data-testid="stToolbarActions"] {display: none !important;}
        [data-testid="stAppDeployButton"] {display: none !important;}
        [data-testid="manage-app-button"] {display: none !important;}
        div[class*="viewerBadge"] {display: none !important;}
        footer {visibility: hidden;}
        </style>
        """,
        unsafe_allow_html=True,
    )


def _normalize_phone(raw: str) -> str:
    return re.sub(r"[^0-9]", "", raw or "")


def _extract_domain(email: str) -> str:
    email = (email or "").strip().lower()
    return email.split("@", 1)[1] if "@" in email else ""


def _is_paid_plan(plan: str, expire_date: str | None, email: str = "") -> bool:
    if email and email.strip().lower() in ADMIN_EMAILS:
        return True
    p = (plan or "일반회원").strip().lower()
    if p not in {x.lower() for x in PAID_PLAN_TYPES}:
        return False
    if expire_date and str(expire_date) < str(date.today()):
        return False
    return True


def _get_trial_days_elapsed(profile: dict) -> int:
    created_raw = str(profile.get("created_at") or "")[:10]
    if not created_raw:
        return 0
    try:
        signup_date = date.fromisoformat(created_raw)
        return max(0, (date.today() - signup_date).days)
    except ValueError:
        return 0


def _lookup_company_domain(domain: str) -> dict | None:
    if not domain or domain in PUBLIC_EMAIL_DOMAINS:
        return None
    sb = get_supabase()
    res = (
        sb.table("company_domains")
        .select("*")
        .eq("email_domain", domain)
        .eq("plan_active", True)
        .limit(1)
        .execute()
    )
    if not res.data:
        return None

    row = res.data[0]
    expire_date = row.get("expire_date")
    if expire_date and str(expire_date) < str(date.today()):
        return None
    return row


def _count_domain_members(domain: str) -> int:
    sb = get_supabase()
    res = sb.table("profiles").select("id", count="exact").eq("email_domain", domain).execute()
    return int(res.count or len(res.data or []))


def _resolve_company_name(domain_info: dict | None, user_input_company: str) -> str:
    if domain_info and domain_info.get("company_name"):
        return str(domain_info["company_name"]).strip()
    return (user_input_company or "").strip()


def _sync_signup_to_sheet(payload: dict) -> None:
    webhook_url = ""
    try:
        webhook_url = st.secrets.get("AUTH_WEBHOOK_URL", "")
    except Exception:
        pass
    if not webhook_url:
        webhook_url = os.getenv("AUTH_WEBHOOK_URL", "")
    if not webhook_url:
        return

    try:
        requests.post(
            webhook_url,
            json=payload,
            timeout=15,
            allow_redirects=True,
        )
    except Exception as e:
        print(f"[Sheet Sync Error] {e}", flush=True)


def _load_user_profile(user_id: str) -> dict | None:
    sb = get_supabase()
    res = sb.table("profiles").select("*").eq("id", user_id).limit(1).execute()
    return res.data[0] if res.data else None


def _sync_profile_with_domain(user_id: str, email: str, profile: dict | None) -> dict:
    sb = get_supabase()
    domain = _extract_domain(email)
    domain_info = _lookup_company_domain(domain)

    if not profile:
        base_profile = {
            "id": user_id,
            "email": email,
            "email_domain": domain,
            "company_name": domain_info["company_name"] if domain_info else "미입력",
            "department": "미입력",
            "plan": (domain_info.get("plan_type") or "연간기업(10인미만)") if domain_info else "일반회원",
            "expire_date": domain_info.get("expire_date") if domain_info else None,
            "daily_usage": 0,
            "last_usage_date": str(date.today()),
        }
        sb.table("profiles").upsert(base_profile).execute()
        return _load_user_profile(user_id) or base_profile

    current_plan = (profile.get("plan") or "일반회원").strip()

    if domain_info:
        target_plan = (domain_info.get("plan_type") or "연간기업(10인미만)").strip()
        target_company = domain_info.get("company_name") or profile.get("company_name")
        target_expire = domain_info.get("expire_date")

        if (
            current_plan != target_plan
            or profile.get("company_name") != target_company
            or str(profile.get("expire_date") or "") != str(target_expire or "")
        ):
            updates = {
                "email_domain": domain,
                "company_name": target_company,
                "plan": target_plan,
                "expire_date": target_expire,
            }
            sb.table("profiles").update(updates).eq("id", user_id).execute()
            profile.update(updates)
    elif current_plan.lower() in {x.lower() for x in CORPORATE_PLAN_TYPES}:
        updates = {
            "plan": "일반회원",
            "expire_date": None,
        }
        sb.table("profiles").update(updates).eq("id", user_id).execute()
        profile.update(updates)

    return profile


def _set_browser_cookie_js(name: str, value: str, days: int = 90) -> None:
    """stx.CookieManager의 강제 재실행(깜빡임) 없이 쿠키 즉시 저장"""
    import streamlit.components.v1 as components
    max_age = days * 86400
    components.html(
        f"""<script>
        parent.document.cookie = "{name}={value}; path=/; max-age={max_age}; SameSite=Lax";
        </script>""",
        height=0,
        width=0,
    )


def _clear_browser_cookie_js(name: str) -> None:
    """stx.CookieManager의 강제 재실행(깜빡임) 없이 쿠키 즉시 삭제"""
    import streamlit.components.v1 as components
    components.html(
        f"""<script>
        parent.document.cookie = "{name}=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT; SameSite=Lax";
        </script>""",
        height=0,
        width=0,
    )


def _extract_last_otp_ts(user) -> float:
    """Supabase Auth user 객체(user_metadata / confirmed_at / created_at)에서 마지막 이메일 OTP 검증 시각 추출"""
    meta = getattr(user, "user_metadata", None) or {}
    if isinstance(meta, dict) and meta.get("last_otp_ts"):
        try:
            return float(meta["last_otp_ts"])
        except Exception:
            pass

    for attr in ("email_confirmed_at", "confirmed_at", "created_at"):
        val = getattr(user, attr, None)
        if val:
            try:
                if isinstance(val, (int, float)):
                    return float(val)
                s = str(val).strip().replace("Z", "+00:00")
                dt = datetime.fromisoformat(s)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.timestamp()
            except Exception:
                continue
    return 0.0


def _stamp_otp_verified_now(sb) -> None:
    """이메일 OTP 인증 성공 시각을 Supabase Auth user_metadata에 기록 (별도 DB 컬럼 추가 불필요)"""
    try:
        sb.auth.update_user({"data": {"last_otp_ts": time.time()}})
    except Exception:
        pass


def render_supabase_login_gate() -> bool:
    """매 접속 로그인(쿠키 깜빡임 제거) + 최초 가입 OTP + 30일 주기 도메인 생존 확인용 이메일 OTP"""
    if "fti_s" in st.query_params:
        del st.query_params["fti_s"]

    # 1) 현재 탭 세션에서 이미 로그인 완료된 경우 즉시 통과
    if st.session_state.get("sb_user_id"):
        _apply_role_based_ui()
        return True

    # 2) 미로그인 상태 UI 렌더링 (쿠키 대기 없이 단일 렌더링)
    _apply_role_based_ui()
    sb = get_supabase()

    st.markdown("### 🔐 한단제어기술 FA 기술지원 시스템 (FTI)")

    notice = st.session_state.pop("login_gate_notice", None)
    if notice:
        st.warning(notice)

    # [A. 30일 경과 정기 도메인 유효성(퇴사자 감시) 6자리 이메일 OTP 인증 화면]
    pending_reauth = st.session_state.get("_pending_otp_reauth")
    if pending_reauth:
        r_email = pending_reauth["email"]
        st.info(
            f"🛡️ **기업/회원 도메인 정기 유효성 확인 ({REAUTH_INTERVAL_DAYS}일 주기)**\n\n"
            f"**{r_email}** 메일함으로 발송된 **6자리 인증번호**를 입력해 주세요. "
            f"(재직 및 이메일 계정 유효 여부가 확인되면 다음 {REAUTH_INTERVAL_DAYS}일간은 비밀번호만으로 로그인됩니다.)"
        )
        with st.form("sb_otp_reauth_form"):
            r_code = st.text_input(
                "이메일 인증번호 입력 (6자리)",
                placeholder="예: 123456",
                max_chars=10,
            ).strip()
            col_r1, col_r2, col_r3 = st.columns([2, 1, 1])
            with col_r1:
                r_verify_btn = st.form_submit_button("✅ 인증 완료 및 로그인", use_container_width=True)
            with col_r2:
                r_resend_btn = st.form_submit_button("🔄 재발송", use_container_width=True)
            with col_r3:
                r_cancel_btn = st.form_submit_button("취소", use_container_width=True)

        if r_cancel_btn:
            st.session_state.pop("_pending_otp_reauth", None)
            st.rerun()

        if r_resend_btn:
            try:
                sb.auth.sign_in_with_otp({"email": r_email, "options": {"should_create_user": False}})
                st.success(f"{r_email} 주소로 새 인증번호를 다시 발송했습니다.")
            except Exception as e:
                st.error(f"인증번호 재발송 실패 (잠시 후 다시 시도해 주세요): {e}")

        if r_verify_btn:
            clean_r_code = re.sub(r"\s+", "", r_code)
            if not clean_r_code:
                st.error("메일로 받은 6자리 인증번호를 입력해 주세요.")
                return False
            try:
                v_res = None
                last_err = None
                for otp_type in ("email", "magiclink"):
                    try:
                        v_res = sb.auth.verify_otp({
                            "email": r_email,
                            "token": clean_r_code,
                            "type": otp_type,
                        })
                        if v_res and v_res.user:
                            break
                    except Exception as sub_e:
                        last_err = sub_e
                if not v_res or not v_res.user:
                    raise last_err or RuntimeError("OTP 검증 실패")

                _stamp_otp_verified_now(sb)
                uid = v_res.user.id
                raw_profile = _load_user_profile(uid)
                profile = _sync_profile_with_domain(uid, r_email, raw_profile)

                st.session_state.pop("_pending_otp_reauth", None)
                st.session_state["sb_user_id"] = uid
                st.session_state["user_email"] = r_email
                st.session_state["sb_profile"] = profile
                st.rerun()
            except Exception as e:
                st.error(f"인증번호가 일치하지 않거나 만료되었습니다. 메일의 최신 번호를 확인해 주세요. ({e})")
        return False

    # [B. 신규 회원가입 인증번호 대기 중일 때 표시되는 입력창]
    pending = st.session_state.get("_pending_otp_signup")
    if pending:
        p_email = pending["email"]
        st.info(
            f"📩 **{p_email}** 메일함으로 발송된 **6자리 인증번호**를 아래에 입력해 주세요. "
            "인증이 완료되면 별도 로그인 없이 바로 시작됩니다."
        )
        with st.form("sb_otp_verify_form"):
            otp_code = st.text_input(
                "이메일 인증번호 입력",
                placeholder="예: 123456",
                max_chars=10,
            ).strip()
            col_v1, col_v2, col_v3 = st.columns([2, 1, 1])
            with col_v1:
                verify_btn = st.form_submit_button("✅ 인증 완료 및 바로 시작", use_container_width=True)
            with col_v2:
                resend_btn = st.form_submit_button("🔄 재발송", use_container_width=True)
            with col_v3:
                cancel_btn = st.form_submit_button("취소", use_container_width=True)

        if cancel_btn:
            st.session_state.pop("_pending_otp_signup", None)
            st.rerun()

        if resend_btn:
            try:
                sb.auth.resend({"type": "signup", "email": p_email})
                st.success(f"{p_email} 주소로 새 인증번호를 다시 발송했습니다.")
            except Exception as e:
                st.error(f"인증번호 재발송 실패 (잠시 후 다시 시도해 주세요): {e}")

        if verify_btn:
            clean_code = re.sub(r"\s+", "", otp_code)
            if not clean_code:
                st.error("메일로 받은 인증번호 숫자를 입력해 주세요.")
                return False
            try:
                v_res = sb.auth.verify_otp({
                    "email": p_email,
                    "token": clean_code,
                    "type": "signup",
                })
                v_user = v_res.user if v_res else None
                uid = v_user.id if v_user else pending["user_id"]

                _stamp_otp_verified_now(sb)

                profile_row = pending["profile_row"]
                profile_row["id"] = uid
                sb.table("profiles").upsert(profile_row).execute()

                if not pending.get("sheet_synced"):
                    _sync_signup_to_sheet(pending["sheet_payload"])
                    pending["sheet_synced"] = True

                final_profile = _sync_profile_with_domain(uid, p_email, _load_user_profile(uid) or profile_row)

                st.session_state.pop("_pending_otp_signup", None)
                st.session_state["sb_user_id"] = uid
                st.session_state["user_email"] = p_email
                st.session_state["sb_profile"] = final_profile
                st.rerun()
            except Exception as e:
                st.error(f"인증번호가 일치하지 않거나 만료되었습니다. 메일의 최신 번호를 확인해 주세요. ({e})")
        return False

    tab_login, tab_signup = st.tabs(["로그인", "회원가입"])

    with tab_login:
        with st.form("sb_login_form"):
            email = st.text_input("이메일", placeholder="example@company.co.kr").strip().lower()
            password = st.text_input("비밀번호", type="password", autocomplete="current-password")
            submitted = st.form_submit_button("로그인", use_container_width=True)

        if submitted:
            if not email or not password:
                st.error("이메일과 비밀번호를 입력해 주세요.")
                return False
            try:
                auth_res = sb.auth.sign_in_with_password({"email": email, "password": password})
                user = auth_res.user
                if not user:
                    st.error("로그인에 실패했습니다.")
                    return False

                raw_profile = _load_user_profile(user.id)
                profile = _sync_profile_with_domain(user.id, email, raw_profile)

                # 무료(일반) 회원 체험 기한/횟수 만료 시 로그인 단계에서 명확히 안내
                plan = (profile or {}).get("plan") or "일반회원"
                expire_date = (profile or {}).get("expire_date")
                if not _is_paid_plan(plan, expire_date, email):
                    days_elapsed = _get_trial_days_elapsed(profile or {})
                    total_used = int((profile or {}).get("daily_usage") or 0)
                    if days_elapsed >= TRIAL_DAYS_LIMIT:
                        st.error(
                            f"일반회원 무료 체험 기간({TRIAL_DAYS_LIMIT}일)이 만료되었습니다. "
                            "유료회원 전환 문의: 031-478-4970 / handancity@handancity.co.kr"
                        )
                        return False
                    if total_used >= TRIAL_TOTAL_QUOTA:
                        st.error(
                            f"일반회원 무료 체험 한도({TRIAL_TOTAL_QUOTA}회)를 모두 사용하셨습니다. "
                            "유료회원 전환 문의: 031-478-4970 / handancity@handancity.co.kr"
                        )
                        return False

                # 30일(REAUTH_INTERVAL_DAYS) 경과 여부 확인 -> 경과 시 회사 이메일 생존 확인용 6자리 OTP 발송
                last_otp_ts = _extract_last_otp_ts(user)
                elapsed_sec = time.time() - last_otp_ts
                if last_otp_ts <= 0 or elapsed_sec >= REAUTH_INTERVAL_DAYS * 86400:
                    try:
                        sb.auth.sign_in_with_otp({"email": email, "options": {"should_create_user": False}})
                        st.session_state["_pending_otp_reauth"] = {
                            "user_id": user.id,
                            "email": email,
                        }
                        st.rerun()
                    except Exception as otp_err:
                        st.error(f"정기 이메일 인증번호 발송 중 오류가 발생했습니다: {otp_err}")
                        return False

                st.session_state["sb_user_id"] = user.id
                st.session_state["user_email"] = email
                st.session_state["sb_profile"] = profile
                st.rerun()

            except Exception as e:
                err_msg = str(e)
                if "Email not confirmed" in err_msg:
                    try:
                        sb.auth.resend({"type": "signup", "email": email})
                    except Exception:
                        pass
                    existing_prof = (
                        sb.table("profiles").select("*").eq("email", email).limit(1).execute().data or []
                    )
                    base_row = existing_prof[0] if existing_prof else {
                        "email": email,
                        "email_domain": _extract_domain(email),
                        "company_name": "미입력",
                        "department": "미입력",
                        "plan": "일반회원",
                        "daily_usage": 0,
                        "last_usage_date": str(date.today()),
                    }
                    st.session_state["_pending_otp_signup"] = {
                        "user_id": base_row.get("id", ""),
                        "email": email,
                        "profile_row": base_row,
                        "sheet_payload": {},
                        "sheet_synced": True,
                    }
                    st.rerun()
                else:
                    st.error(f"로그인 실패: 이메일 또는 비밀번호를 확인해 주세요. ({e})")

    with tab_signup:
        with st.form("sb_signup_form"):
            s_name = st.text_input("이름 *", placeholder="홍길동").strip()
            s_email = st.text_input("이메일 (회사 도메인 권장) *", placeholder="example@company.co.kr").strip().lower()
            s_pw = st.text_input("비밀번호 (6자 이상) *", type="password")
            s_phone = st.text_input("휴대폰 번호 *", placeholder="010-1234-5678")
            col_c, col_d = st.columns(2)
            with col_c:
                s_company = st.text_input(
                    "회사명 *",
                    placeholder="예: 한단제어기술 (개인은 '개인' 입력)",
                ).strip()
            with col_d:
                s_dept = st.text_input(
                    "소속 팀/부서 *",
                    placeholder="예: 제어설계팀, 기술영업팀 (개인은 '없음')",
                ).strip()
            s_submit = st.form_submit_button("인증번호 받기 (회원가입)", use_container_width=True)

        if s_submit:
            phone_digits = _normalize_phone(s_phone)
            domain = _extract_domain(s_email)
            if (
                not s_name
                or not domain
                or len(s_pw) < 6
                or len(phone_digits) < 10
                or not s_company
                or not s_dept
            ):
                st.error("이름, 이메일, 비밀번호(6자 이상), 휴대폰 번호, 회사명, 소속 팀/부서를 모두 입력해 주세요.")
                return False

            dup = sb.table("profiles").select("id").eq("phone", phone_digits).limit(1).execute()
            if dup.data:
                st.error("이미 가입된 휴대폰 번호입니다. 기존 계정으로 로그인해 주세요.")
                return False

            domain_info = _lookup_company_domain(domain)
            assigned_company = _resolve_company_name(domain_info, s_company)
            assigned_dept = s_dept
            assigned_plan = (domain_info.get("plan_type") or "연간기업(10인미만)").strip() if domain_info else "일반회원"
            assigned_expire = domain_info.get("expire_date") if domain_info else None

            if domain_info:
                max_seats = COMPANY_SEAT_LIMITS.get(assigned_plan)
                if max_seats is not None:
                    current_count = _count_domain_members(domain)
                    if current_count >= max_seats:
                        st.error(
                            f"[{assigned_company}]의 현재 계약 구간({assigned_plan}, 최대 {max_seats}명) 등록 인원이 "
                            "모두 찼습니다. 인원 구간 상향 문의: 031-478-4970 / handancity@handancity.co.kr"
                        )
                        return False

            try:
                auth_res = sb.auth.sign_up({"email": s_email, "password": s_pw})
                user = auth_res.user
                if not user:
                    st.error("회원가입 처리 중 오류가 발생했습니다.")
                    return False

                profile_row = {
                    "id": user.id,
                    "email": s_email,
                    "email_domain": domain,
                    "user_name": s_name,
                    "phone": phone_digits,
                    "company_name": assigned_company,
                    "department": assigned_dept,
                    "plan": assigned_plan,
                    "expire_date": assigned_expire,
                    "daily_usage": 0,
                    "last_usage_date": str(date.today()),
                }

                sheet_payload = {
                    "action": "supabase_signup",
                    "user_email": s_email,
                    "email_domain": domain,
                    "user_name": s_name,
                    "phone": phone_digits,
                    "company_name": assigned_company,
                    "department": assigned_dept,
                    "plan_type": assigned_plan,
                    "paid_expire_date": str(assigned_expire or ""),
                }

                if auth_res.session:
                    _stamp_otp_verified_now(sb)
                    sb.table("profiles").upsert(profile_row).execute()
                    _sync_signup_to_sheet(sheet_payload)
                    st.session_state["sb_user_id"] = user.id
                    st.session_state["user_email"] = s_email
                    st.session_state["sb_profile"] = profile_row
                    st.rerun()
                else:
                    st.session_state["_pending_otp_signup"] = {
                        "user_id": user.id,
                        "email": s_email,
                        "profile_row": profile_row,
                        "sheet_payload": sheet_payload,
                        "sheet_synced": False,
                    }
                    st.rerun()
            except Exception as e:
                st.error(f"회원가입 실패: {e}")

        st.info(
            f"**📋 회원 등급 및 이용 안내**\n"
            f"- **일반회원 (가입 즉시 자동 적용):** 회원가입 후 이메일 인증번호를 입력하시면 **가입일로부터 {TRIAL_DAYS_LIMIT}일간 총 {TRIAL_TOTAL_QUOTA}회** 무료로 FA 기술지원 시스템을 이용하실 수 있습니다. *(※ 이메일 및 휴대폰 번호 기준 {TRIAL_TOTAL_QUOTA}회 제공)*\n"
            f"- **연간 유료회원 가입 및 요금 안내:**\n"
            f"  1. 먼저 위 양식으로 **일반회원 가입**을 완료해 바로 사용하실 수 있습니다. *(사전 계약된 기업 도메인 이메일 가입 시 자동 승인)*\n"
            f"  2. 유료 구독 신청 및 입금 확인 후 관리자 승인(기업은 회사 도메인 등록) 시 즉시 **유료회원**으로 전환됩니다.\n"
            f"  3. **연간 이용요금 (VAT 별도):**\n"
            f"     - 개인: **26만 원 / 년**\n"
            f"     - 기업 (10인 미만): **사용자 수 × 23만 원 / 년**\n"
            f"     - 기업 (10~30인): **사용자 수 × 20만 원 / 년**\n"
            f"     - 기업 (31인 이상): **600만 원 / 년** *(동일 도메인 내 인원 무제한)*\n"
            f"  4. **입금 계좌:** 기업은행 **356-010425-01-010** (예금주: 한단제어기술)\n"
            f"  5. **유료회원 가입 및 세금계산서 문의:** 📞 **031-478-4970** / `handancity@handancity.co.kr`"
        )

    return False


def check_usage_allowed() -> tuple[bool, str]:
    user_id = st.session_state.get("sb_user_id")
    if not user_id:
        return False, "로그인이 필요합니다."

    profile = _load_user_profile(user_id)
    if not profile:
        return True, ""

    email = (profile.get("email") or st.session_state.get("user_email") or "").strip().lower()
    if email:
        profile = _sync_profile_with_domain(user_id, email, profile)

    plan = profile.get("plan") or "일반회원"
    expire_date = profile.get("expire_date")

    if _is_paid_plan(plan, expire_date, email):
        st.session_state["sb_profile"] = profile
        return True, ""

    days_elapsed = _get_trial_days_elapsed(profile)
    if days_elapsed >= TRIAL_DAYS_LIMIT:
        return False, (
            f"일반회원 무료 체험 기간({TRIAL_DAYS_LIMIT}일)이 만료되었습니다. "
            "유료회원 전환 문의: 031-478-4970 / handancity@handancity.co.kr"
        )

    total_used = int(profile.get("daily_usage") or 0)
    if total_used >= TRIAL_TOTAL_QUOTA:
        return False, (
            f"일반회원 무료 체험 한도({TRIAL_TOTAL_QUOTA}회)를 모두 사용하셨습니다. "
            "유료회원 전환 문의: 031-478-4970 / handancity@handancity.co.kr"
        )

    st.session_state["sb_profile"] = profile
    return True, ""


def increment_usage() -> None:
    user_id = st.session_state.get("sb_user_id")
    profile = st.session_state.get("sb_profile")
    if not user_id or not profile:
        return

    email = (profile.get("email") or st.session_state.get("user_email") or "").strip().lower()
    plan = profile.get("plan") or "일반회원"
    expire_date = profile.get("expire_date")
    if _is_paid_plan(plan, expire_date, email):
        return

    sb = get_supabase()
    new_usage = int(profile.get("daily_usage") or 0) + 1
    today_str = str(date.today())
    sb.table("profiles").update({
        "daily_usage": new_usage,
        "last_usage_date": today_str,
    }).eq("id", user_id).execute()

    profile["daily_usage"] = new_usage
    profile["last_usage_date"] = today_str
    st.session_state["sb_profile"] = profile


def save_turn_to_supabase(user_content: str, assistant_content: str) -> None:
    user_id = st.session_state.get("sb_user_id")
    if not user_id:
        return

    sb = get_supabase()
    session_id = st.session_state.get("current_session_id")
    now_iso = datetime.now(timezone.utc).isoformat()

    if not session_id:
        title = (user_content or "새 대화").replace("\n", " ").strip()[:32]
        res = sb.table("chat_sessions").insert({
            "user_id": user_id,
            "title": title,
            "updated_at": now_iso,
        }).execute()
        if res.data:
            session_id = res.data[0]["id"]
            st.session_state["current_session_id"] = session_id
    else:
        sb.table("chat_sessions").update({"updated_at": now_iso}).eq("id", session_id).execute()

    if session_id:
        sb.table("chat_messages").insert([
            {"session_id": session_id, "user_id": user_id, "role": "user", "content": user_content},
            {"session_id": session_id, "user_id": user_id, "role": "assistant", "content": assistant_content},
        ]).execute()


def render_chat_history_sidebar() -> None:
    user_id = st.session_state.get("sb_user_id")
    if not user_id:
        return

    _apply_role_based_ui()

    if not st.session_state.get("messages") and not st.session_state.get("_manual_new_chat"):
        try:
            sb_init = get_supabase()
            latest = (
                sb_init.table("chat_sessions")
                .select("id")
                .eq("user_id", user_id)
                .order("updated_at", desc=True)
                .limit(1)
                .execute()
                .data
                or []
            )
            if latest:
                latest_id = latest[0]["id"]
                msgs = (
                    sb_init.table("chat_messages")
                    .select("role, content")
                    .eq("session_id", latest_id)
                    .order("created_at", desc=False)
                    .execute()
                    .data
                    or []
                )
                if msgs:
                    st.session_state["current_session_id"] = latest_id
                    st.session_state["messages"] = msgs
                    st.session_state["_scroll_top_once"] = True
        except Exception as e:
            st.error(f"자동 복원 오류: {e}")

    profile = st.session_state.get("sb_profile") or {}
    access_info = st.session_state.get("access_info") or {}

    email = (profile.get("email") or st.session_state.get("user_email") or "").strip().lower()
    plan = (
        access_info.get("plan_type")
        or access_info.get("plan")
        or profile.get("plan")
        or "미지정"
    )
    expire_date = access_info.get("expire_date") or profile.get("expire_date")
    total_used = int(profile.get("daily_usage") or 0)
    days_elapsed = _get_trial_days_elapsed(profile)
    days_left = max(0, TRIAL_DAYS_LIMIT - days_elapsed)
    company = access_info.get("company_name") or profile.get("company_name") or ""
    dept = profile.get("department") or ""
    user_name = profile.get("user_name") or profile.get("email", "")

    org_label = f"{company} ({dept})" if dept else company
    plan_clean = str(plan).strip()

    is_unlimited = bool(
        access_info.get("unlimited")
        or access_info.get("quota_mode") == "unlimited"
        or st.session_state.get("is_unlimited_quota", False)
    )
    is_paid = _is_paid_plan(plan_clean, expire_date, email)

    if is_paid and plan_clean not in ("미지정", "일반회원"):
        quota_label = "무제한" if is_unlimited else (f"만료 {expire_date}" if expire_date else "유효")
        badge = f"🌟 {plan_clean} ({quota_label})"
    elif plan_clean and plan_clean not in ("일반회원", "미지정"):
        badge = f"🪪 {plan_clean} (잔여 {days_left}일 · {total_used}/{TRIAL_TOTAL_QUOTA}회)"
    else:
        badge = f"🆓 일반회원 (잔여 {days_left}일 · {total_used}/{TRIAL_TOTAL_QUOTA}회)"

    st.caption(f"👤 {org_label} · {user_name} · {badge}")

    with st.expander("💬 대화 기록 / 로그아웃", expanded=False):
        col1, col2 = st.columns(2)
        with col1:
            if st.button("➕ 새 대화", use_container_width=True, key="btn_new_chat"):
                st.session_state["current_session_id"] = None
                st.session_state["messages"] = []
                st.session_state["_manual_new_chat"] = True
                st.rerun()
        with col2:
            if st.button("🚪 로그아웃", use_container_width=True, key="btn_sb_logout"):
                for k in (
                    "sb_user_id",
                    "sb_profile",
                    "user_email",
                    "current_session_id",
                    "messages",
                    "_manual_new_chat",
                    "_pending_otp_signup",
                    "_pending_otp_reauth",
                ):
                    st.session_state.pop(k, None)
                st.rerun()

        sb = get_supabase()
        try:
            sessions = (
                sb.table("chat_sessions")
                .select("id, title, updated_at")
                .eq("user_id", user_id)
                .order("updated_at", desc=True)
                .limit(15)
                .execute()
                .data
                or []
            )
        except Exception:
            sessions = []

        if not sessions:
            st.caption("저장된 대화가 없습니다.")
        else:
            for s in sessions:
                is_curr = s["id"] == st.session_state.get("current_session_id")
                label = f"▶ {s['title']}" if is_curr else s["title"]
                if st.button(label, key=f"sess_{s['id']}", use_container_width=True):
                    msgs = (
                        sb.table("chat_messages")
                        .select("role, content")
                        .eq("session_id", s["id"])
                        .order("created_at", desc=False)
                        .execute()
                        .data
                        or []
                    )
                    st.session_state["current_session_id"] = s["id"]
                    st.session_state["messages"] = msgs
                    st.session_state["_manual_new_chat"] = False
                    st.rerun()