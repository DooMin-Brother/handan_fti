import os
import re
from datetime import date
import requests
import streamlit as st
from supabase import create_client, Client

FREE_DAILY_LIMIT = 10  # 무료 회원 일일 질문 제한 횟수

# 개인용 무료 이메일 도메인 목록 (단체 자동 매핑 제외 대상)
PUBLIC_EMAIL_DOMAINS = {
    "naver.com", "hanmail.net", "daum.net", "nate.com",
    "gmail.com", "kakao.com", "hotmail.com", "outlook.com",
    "yahoo.com", "yahoo.co.kr", "icloud.com", "me.com",
}


@st.cache_resource
def get_supabase() -> Client:
    url = st.secrets["SUPABASE_URL"]
    key = st.secrets["SUPABASE_KEY"]
    return create_client(url, key)


def _normalize_phone(raw: str) -> str:
    return re.sub(r"[^0-9]", "", raw or "")


def _extract_domain(email: str) -> str:
    email = (email or "").strip().lower()
    return email.split("@", 1)[1] if "@" in email else ""


def _lookup_company_domain(domain: str) -> dict | None:
    """기업/단체 도메인 테이블 조회 (활성 상태이고 만료되지 않은 경우만 반환)"""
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


def _resolve_company_name(domain: str, domain_info: dict | None, user_input_company: str) -> str:
    """등록된 도메인은 공식 회사명, 직접 입력 시 입력값, 그 외 개인 회원은 '개인' 반환"""
    if domain_info and domain_info.get("company_name"):
        return str(domain_info["company_name"]).strip()
    cleaned = (user_input_company or "").strip()
    if cleaned and domain not in PUBLIC_EMAIL_DOMAINS:
        return cleaned
    return cleaned if cleaned else "개인"


def _sync_signup_to_sheet(payload: dict) -> None:
    """기존 한단제어기술_FTI_고객권한관리 Apps Script 웹훅이 설정된 경우 시트에도 신규 회원 기록"""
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
        requests.post(webhook_url, json=payload, timeout=5)
    except Exception:
        pass


def _load_user_profile(user_id: str) -> dict | None:
    sb = get_supabase()
    res = sb.table("profiles").select("*").eq("id", user_id).limit(1).execute()
    return res.data[0] if res.data else None


def _sync_profile_with_domain(user_id: str, email: str, profile: dict | None) -> dict:
    """로그인 시점의 company_domains 기준과 프로필 권한을 최신 상태로 동기화"""
    sb = get_supabase()
    domain = _extract_domain(email)
    domain_info = _lookup_company_domain(domain)

    if not profile:
        base_profile = {
            "id": user_id,
            "email": email,
            "email_domain": domain,
            "company_name": domain_info["company_name"] if domain_info else "개인",
            "department": None,
            "plan": (domain_info.get("plan_type") or "paid") if domain_info else "free",
            "expire_date": domain_info.get("expire_date") if domain_info else None,
            "daily_usage": 0,
            "last_usage_date": str(date.today()),
        }
        sb.table("profiles").upsert(base_profile).execute()
        return base_profile

    if domain_info:
        target_plan = (domain_info.get("plan_type") or "paid").lower()
        target_company = domain_info.get("company_name") or profile.get("company_name") or "개인"
        target_expire = domain_info.get("expire_date")

        if (
            profile.get("plan") != target_plan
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
    elif not profile.get("company_name"):
        sb.table("profiles").update({"company_name": "개인"}).eq("id", user_id).execute()
        profile["company_name"] = "개인"

    return profile


def render_supabase_login_gate() -> bool:
    """로그인 완료 시 True, 미로그인 시 로그인/회원가입 화면 표시 후 False 반환"""
    if st.session_state.get("sb_user_id"):
        return True

    st.markdown("### 🔐 한단제어기술 FTI 로그인")
    tab_login, tab_signup = st.tabs(["로그인", "회원가입"])

    sb = get_supabase()

    with tab_login:
        with st.form("sb_login_form"):
            email = st.text_input("이메일", placeholder="example@company.co.kr").strip().lower()
            password = st.text_input("비밀번호", type="password")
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

                st.session_state["sb_user_id"] = user.id
                st.session_state["user_email"] = email
                st.session_state["sb_profile"] = profile
                st.rerun()
            except Exception as e:
                err_msg = str(e)
                if "Email not confirmed" in err_msg:
                    st.error(
                        "이메일 인증이 아직 완료되지 않았습니다. "
                        "가입하신 메일함에서 인증 링크를 먼저 클릭해 주세요."
                    )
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
                    "회사명 (선택)",
                    placeholder="예: 한단제어기술 (미입력 시 '개인'으로 자동 등록)",
                ).strip()
            with col_d:
                s_dept = st.text_input(
                    "소속 팀/부서 (선택)",
                    placeholder="예: 제어설계팀, 기술영업팀",
                ).strip()
            s_submit = st.form_submit_button("회원가입", use_container_width=True)

        if s_submit:
            phone_digits = _normalize_phone(s_phone)
            domain = _extract_domain(s_email)
            if not s_name or not domain or len(s_pw) < 6 or len(phone_digits) < 10:
                st.error("이름, 올바른 이메일, 비밀번호(6자 이상), 휴대폰 번호를 정확히 입력해 주세요.")
                return False

            # 전화번호 중복 가입 사전 차단
            dup = sb.table("profiles").select("id").eq("phone", phone_digits).limit(1).execute()
            if dup.data:
                st.error("이미 가입된 휴대폰 번호입니다. 기존 계정으로 로그인해 주세요.")
                return False

            # 등록된 기업/단체 도메인 확인 및 소속명·팀명 결정
            domain_info = _lookup_company_domain(domain)
            assigned_company = _resolve_company_name(domain, domain_info, s_company)
            assigned_dept = None if assigned_company == "개인" and not s_dept else (s_dept or None)
            assigned_plan = (domain_info.get("plan_type") or "paid").lower() if domain_info else "free"
            assigned_expire = domain_info.get("expire_date") if domain_info else None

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
                sb.table("profiles").insert(profile_row).execute()

                # 구글 시트 'Users' 탭 동기화 호출
                _sync_signup_to_sheet({
                    "action": "supabase_signup",
                    "user_email": s_email,
                    "email_domain": domain,
                    "user_name": s_name,
                    "phone": phone_digits,
                    "company_name": assigned_company,
                    "department": assigned_dept or "",
                    "plan_type": assigned_plan,
                    "paid_expire_date": str(assigned_expire or ""),
                })

                if domain_info:
                    dept_label = f" {assigned_dept}" if assigned_dept else ""
                    st.success(
                        f"[{assigned_company}{dept_label}] 등록 기업 도메인으로 확인되었습니다. "
                        f"{s_email} 메일함에서 인증 링크를 클릭하신 뒤 로그인해 주세요."
                    )
                else:
                    st.success(
                        f"인증 메일을 {s_email} 주소로 발송했습니다. "
                        "메일함에서 인증 링크를 클릭하신 뒤 '로그인' 탭에서 로그인해 주세요."
                    )
            except Exception as e:
                st.error(f"회원가입 실패: {e}")

    return False


def check_and_increment_usage() -> tuple[bool, str]:
    """질문 전 등급/만료일/일일 사용량 검사 및 +1 증가"""
    user_id = st.session_state.get("sb_user_id")
    if not user_id:
        return False, "로그인이 필요합니다."

    sb = get_supabase()
    profile = _load_user_profile(user_id)
    if not profile:
        return True, ""

    today_str = str(date.today())
    plan = (profile.get("plan") or "free").lower()
    expire_date = profile.get("expire_date")

    is_paid = (plan in ("paid", "enterprise", "company")) and (not expire_date or str(expire_date) >= today_str)

    last_date = str(profile.get("last_usage_date") or "")
    usage = int(profile.get("daily_usage") or 0) if last_date == today_str else 0

    if not is_paid and usage >= FREE_DAILY_LIMIT:
        return False, (
            f"무료 회원은 하루 {FREE_DAILY_LIMIT}회까지 질문할 수 있습니다. "
            "유료 전환 문의: 031-478-4970 / handancity@handancity.co.kr"
        )

    new_usage = usage + 1
    sb.table("profiles").update({
        "daily_usage": new_usage,
        "last_usage_date": today_str,
    }).eq("id", user_id).execute()

    profile["daily_usage"] = new_usage
    profile["last_usage_date"] = today_str
    st.session_state["sb_profile"] = profile
    return True, ""


def save_turn_to_supabase(user_content: str, assistant_content: str) -> None:
    """현재 질문과 답변을 Supabase(chat_sessions, chat_messages)에 영구 저장"""
    user_id = st.session_state.get("sb_user_id")
    if not user_id:
        return

    sb = get_supabase()
    session_id = st.session_state.get("current_session_id")

    if not session_id:
        title = (user_content or "새 대화").replace("\n", " ").strip()[:32]
        res = sb.table("chat_sessions").insert({
            "user_id": user_id,
            "title": title,
        }).execute()
        if res.data:
            session_id = res.data[0]["id"]
            st.session_state["current_session_id"] = session_id

    if session_id:
        sb.table("chat_messages").insert([
            {"session_id": session_id, "user_id": user_id, "role": "user", "content": user_content},
            {"session_id": session_id, "user_id": user_id, "role": "assistant", "content": assistant_content},
        ]).execute()


def render_chat_history_sidebar() -> None:
    """사이드바 상단에 회원 정보, 새 대화 버튼, 이전 대화 목록 표시"""
    user_id = st.session_state.get("sb_user_id")
    if not user_id:
        return

    profile = st.session_state.get("sb_profile") or {}
    plan = (profile.get("plan") or "free").upper()
    usage = int(profile.get("daily_usage") or 0)
    company = profile.get("company_name") or "개인"
    dept = profile.get("department") or ""
    user_name = profile.get("user_name") or profile.get("email", "")

    org_label = f"{company} ({dept})" if dept else company
    st.markdown("### 👤 회원 정보")
    badge = "🌟 유료/기업(무제한)" if plan in ("PAID", "ENTERPRISE", "COMPANY") else f"🆓 무료 ({usage}/{FREE_DAILY_LIMIT}회)"
    st.caption(f"{org_label} · {user_name} · {badge}")

    col1, col2 = st.columns(2)
    with col1:
        if st.button("➕ 새 대화", use_container_width=True, key="btn_new_chat"):
            st.session_state["current_session_id"] = None
            st.session_state["messages"] = []
            st.rerun()
    with col2:
        if st.button("🚪 로그아웃", use_container_width=True, key="btn_sb_logout"):
            for k in ("sb_user_id", "sb_profile", "user_email", "current_session_id", "messages"):
                st.session_state.pop(k, None)
            st.rerun()

    st.markdown("#### 💬 이전 대화 기록")
    sb = get_supabase()
    try:
        sessions = (
            sb.table("chat_sessions")
            .select("id, title, created_at")
            .eq("user_id", user_id)
            .order("created_at", desc=True)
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
                st.rerun()

    st.markdown("---")