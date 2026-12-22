from __future__ import annotations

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

COOKIE_RT_NAME = "fti_rt"   # 브라우저 인증 쿠키 키 (주소창 노출 없음)

# 관리자 판별 기준 (구글 시트 '관리자무료' 등급 또는 관리자 이메일)
ADMIN_PLANS = {"관리자무료"}
ADMIN_EMAILS = {
    "callonus@handancity.co.kr",
    "handancity@hanmail.net",
    "dooroodroo@gmail.com",
    "ht.kim@handancity.co.kr",
}

# 포털·개인 메일 도메인 목록 (기업 도메인 자동 매핑 제외 대상)
PUBLIC_EMAIL_DOMAINS = {
    "naver.com", "hanmail.net", "daum.net", "nate.com",
    "gmail.com", "kakao.com", "hotmail.com", "outlook.com",
    "yahoo.com", "yahoo.co.kr", "icloud.com", "me.com",
}

# 유료/무제한 질문이 허용되는 등급 목록 (한글 시트 값 + 영문 호환)
PAID_PLAN_TYPES = {
    "paid", "enterprise", "company",
    "연간개인",
    "연간기업",
    "연간기업(10인미만)",
    "연간기업(10~30인)",
    "연간기업(31인이상)",
    "관리자무료",
}

# 기업 도메인 기반 등급 목록 (도메인 비활성/만료 시 일반회원 전환 대상)
CORPORATE_PLAN_TYPES = {
    "company",
    "연간기업",
    "연간기업(10인미만)",
    "연간기업(10~30인)",
    "연간기업(31인이상)",
}

# 기업 요금제별 최대 허용 가입 인원 (None = 무제한)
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


def is_admin_user() -> bool:
    """현재 로그인한 사용자가 관리자인지 확인"""
    if not st.session_state.get("sb_user_id"):
        return False
    profile = st.session_state.get("sb_profile") or {}
    plan = (profile.get("plan") or "").strip()
    email = (profile.get("email") or st.session_state.get("user_email") or "").strip().lower()
    return plan in ADMIN_PLANS or email in ADMIN_EMAILS


def _apply_role_based_ui() -> None:
    """비로그인 및 일반 사용자 화면에서는 앱 관리/개발자 툴바를 숨기고, 관리자 로그인 시에만 표시"""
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


def _clean_legacy_url_params() -> None:
    """이전에 주소창에 남아 있을 수 있는 파라미터 제거"""
    if "fti_s" in st.query_params:
        del st.query_params["fti_s"]


def _parse_cookie_val(raw_val: str) -> tuple[str, str]:
    raw = urllib.parse.unquote(str(raw_val or "")).strip()
    if not raw:
        return "", ""
    if "." in raw:
        return raw.rsplit(".", 1)
    if "::" in raw:
        return raw.split("::", 1)
    return raw, ""


def _mount_cookie_manager_once():
    """한 번의 스크립트 실행(run) 동안 CookieManager를 단 1회만 마운트하도록 보장"""
    return stx.CookieManager(key="fti_single_cookie_mgr")


def _sync_pending_cookie(cm) -> None:
    """예약된 쿠키 저장/삭제 작업을 단일 CookieManager 인스턴스를 통해 브라우저에 반영"""
    val_to_write = st.session_state.get("_cookie_to_write")
    should_clear = st.session_state.get("_cookie_to_clear", False)

    if should_clear:
        header_val = str(st.context.cookies.get(COOKIE_RT_NAME, "") or "")
        cm_val = ""
        try:
            all_c = cm.get_all(key="cm_check_clear")
            if isinstance(all_c, dict):
                cm_val = str(all_c.get(COOKIE_RT_NAME, "") or "")
        except Exception:
            pass

        if header_val or cm_val:
            try:
                cm.delete(COOKIE_RT_NAME, key="cm_del_rt")
            except Exception:
                pass
        st.session_state.pop("_cookie_to_clear", None)
        return

    if val_to_write:
        header_val = urllib.parse.unquote(str(st.context.cookies.get(COOKIE_RT_NAME, "") or ""))
        if header_val == val_to_write:
            st.session_state.pop("_cookie_to_write", None)
            return

        expires = datetime.now() + timedelta(days=90)
        cm.set(
            COOKIE_RT_NAME,
            val_to_write,
            expires_at=expires,
            same_site="none",
            secure=True,
            key="cm_set_rt",
        )
        # 다음 사용자 입력 시점에는 이미 저장되어 있으므로 플래그 정리 (단, 첫 마운트 재실행은 유지)
        seen_count = st.session_state.get("_cookie_write_pass", 0) + 1
        if seen_count >= 2:
            st.session_state.pop("_cookie_to_write", None)
            st.session_state.pop("_cookie_write_pass", None)
        else:
            st.session_state["_cookie_write_pass"] = seen_count


def _queue_cookie_write(refresh_token: str, ts_val: str | int | None = None) -> None:
    if not refresh_token:
        return
    ts_str = str(ts_val) if ts_val else str(int(time.time()))
    st.session_state["_cookie_to_write"] = f"{refresh_token}.{ts_str}"
    st.session_state["_cookie_write_pass"] = 0
    st.session_state.pop("_cookie_to_clear", None)


def _queue_cookie_clear() -> None:
    st.session_state.pop("_cookie_to_write", None)
    st.session_state.pop("_cookie_write_pass", None)
    st.session_state["_cookie_to_clear"] = True


def _normalize_phone(raw: str) -> str:
    return re.sub(r"[^0-9]", "", raw or "")


def _extract_domain(email: str) -> str:
    email = (email or "").strip().lower()
    return email.split("@", 1)[1] if "@" in email else ""


def _is_paid_plan(plan: str, expire_date: str | None) -> bool:
    p = (plan or "일반회원").strip().lower()
    if p not in {x.lower() for x in PAID_PLAN_TYPES}:
        return False
    if expire_date and str(expire_date) < str(date.today()):
        return False
    return True


def _get_trial_days_elapsed(profile: dict) -> int:
    """가입일(created_at) 기준 경과 일수 계산 (당일=0일차)"""
    created_raw = str(profile.get("created_at") or "")[:10]
    if not created_raw:
        return 0
    try:
        signup_date = date.fromisoformat(created_raw)
        return max(0, (date.today() - signup_date).days)
    except ValueError:
        return 0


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


def _count_domain_members(domain: str) -> int:
    """현재 해당 기업 도메인으로 가입된 회원 수 조회"""
    sb = get_supabase()
    res = sb.table("profiles").select("id", count="exact").eq("email_domain", domain).execute()
    return int(res.count or len(res.data or []))


def _resolve_company_name(domain_info: dict | None, user_input_company: str) -> str:
    if domain_info and domain_info.get("company_name"):
        return str(domain_info["company_name"]).strip()
    return (user_input_company or "").strip()


def _sync_signup_to_sheet(payload: dict) -> None:
    """한단제어기술_FTI_고객권한관리 Apps Script 웹훅 호출하여 구글 시트 Users 탭에 기록"""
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
    """로그인·재접속 시점의 company_domains 기준과 프로필 권한을 최신 상태로 동기화"""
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


def render_supabase_login_gate() -> bool:
    """1) 확인 먼저 완료 -> 2) 통과 시 즉시 메인 진입 / 미로그인 확정 시에만 로그인 화면 표시"""
    _clean_legacy_url_params()

    # CookieManager는 이 함수 시작부에서 딱 1회만 생성하여 충돌 원천 차단
    cm = _mount_cookie_manager_once()

    # 이미 로그인된 세션이면 예약된 쿠키 동기화만 마치고 즉시 통과
    if st.session_state.get("sb_user_id"):
        _sync_pending_cookie(cm)
        _apply_role_based_ui()
        return True

    # 로그아웃 직후 쿠키 삭제가 예약된 경우 먼저 삭제 반영
    if st.session_state.get("_cookie_to_clear"):
        _sync_pending_cookie(cm)

    sb = get_supabase()

    # 새로고침/재접속 시 쿠키 읽기 (1순위: HTTP 헤더 즉시 조회 / 2순위: CookieManager 비동기 조회)
    raw_cookie_str = ""
    if not st.session_state.get("_skip_auto_login_once"):
        try:
            raw_cookie_str = str(st.context.cookies.get(COOKIE_RT_NAME, "") or "")
        except Exception:
            raw_cookie_str = ""

        if not raw_cookie_str:
            all_cookies = cm.get_all(key="cm_init_read")
            # 아직 브라우저에서 쿠키 목록을 받아오는 중(None)이면 로그인 창을 그리지 않고 대기
            if all_cookies is None:
                _apply_role_based_ui()
                st.stop()
            if isinstance(all_cookies, dict):
                raw_cookie_str = str(all_cookies.get(COOKIE_RT_NAME, "") or "")

    raw_rt, raw_ts = _parse_cookie_val(raw_cookie_str)
    if raw_rt:
        is_reauth_due = True
        if raw_ts:
            try:
                elapsed_sec = time.time() - float(raw_ts)
                if 0 <= elapsed_sec < REAUTH_INTERVAL_DAYS * 86400:
                    is_reauth_due = False
            except ValueError:
                is_reauth_due = True
        else:
            is_reauth_due = False

        if is_reauth_due:
            _queue_cookie_clear()
            _sync_pending_cookie(cm)
            st.session_state["_skip_auto_login_once"] = True
            st.session_state["login_gate_notice"] = (
                f"회원 자격 및 기업 가입자 정기 유효 여부 확인({REAUTH_INTERVAL_DAYS}일 주기)을 위해 "
                "다시 로그인해 주세요."
            )
        else:
            try:
                auth_res = sb.auth.refresh_session(raw_rt)
                user = auth_res.user if auth_res else None
                session = auth_res.session if auth_res else None
                if user and session:
                    email = (user.email or "").strip().lower()
                    raw_profile = _load_user_profile(user.id)
                    profile = _sync_profile_with_domain(user.id, email, raw_profile)

                    plan = profile.get("plan") or "일반회원"
                    expire_date = profile.get("expire_date")

                    if (
                        not _is_paid_plan(plan, expire_date)
                        and _get_trial_days_elapsed(profile) >= TRIAL_DAYS_LIMIT
                    ):
                        _queue_cookie_clear()
                        _sync_pending_cookie(cm)
                        st.session_state["_skip_auto_login_once"] = True
                        st.session_state["login_gate_notice"] = (
                            f"일반회원 무료 체험 기간({TRIAL_DAYS_LIMIT}일)이 경과했습니다. "
                            "유료회원 전환 신청 또는 아래 안내를 확인하신 뒤 로그인해 주세요."
                        )
                    else:
                        st.session_state["sb_user_id"] = user.id
                        st.session_state["user_email"] = email
                        st.session_state["sb_profile"] = profile
                        if session.refresh_token:
                            _queue_cookie_write(session.refresh_token, raw_ts or int(time.time()))
                            _sync_pending_cookie(cm)
                        _apply_role_based_ui()
                        return True
            except Exception:
                _queue_cookie_clear()
                _sync_pending_cookie(cm)
                st.session_state["_skip_auto_login_once"] = True

    # 쿠키 확인까지 모두 끝났는데도 유효한 세션이 없을 때만 로그인 화면 표시
    _apply_role_based_ui()

    gate_slot = st.empty()
    with gate_slot.container():
        st.markdown("### 🔐 한단제어기술 FTI 로그인")

        notice = st.session_state.pop("login_gate_notice", None)
        if notice:
            st.warning(notice)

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

                    st.session_state["sb_user_id"] = user.id
                    st.session_state["user_email"] = email
                    st.session_state["sb_profile"] = profile
                    st.session_state.pop("_skip_auto_login_once", None)

                    if auth_res.session and auth_res.session.refresh_token:
                        _queue_cookie_write(auth_res.session.refresh_token, int(time.time()))
                        _sync_pending_cookie(cm)

                    # st.rerun()을 호출하면 방금 명령한 cm.set 쿠키 굽기가 취소되므로,
                    # 로그인 창만 비우고 즉시 True를 반환해 메인 화면으로 이어지게 처리
                    gate_slot.empty()
                    _apply_role_based_ui()
                    return True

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
                        "회사명 *",
                        placeholder="예: 한단제어기술 (개인은 '개인' 입력)",
                    ).strip()
                with col_d:
                    s_dept = st.text_input(
                        "소속 팀/부서 *",
                        placeholder="예: 제어설계팀, 기술영업팀 (개인은 '없음')",
                    ).strip()
                s_submit = st.form_submit_button("회원가입", use_container_width=True)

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
                    sb.table("profiles").insert(profile_row).execute()

                    _sync_signup_to_sheet({
                        "action": "supabase_signup",
                        "user_email": s_email,
                        "email_domain": domain,
                        "user_name": s_name,
                        "phone": phone_digits,
                        "company_name": assigned_company,
                        "department": assigned_dept,
                        "plan_type": assigned_plan,
                        "paid_expire_date": str(assigned_expire or ""),
                    })

                    if domain_info:
                        st.success(
                            f"[{assigned_company} {assigned_dept}] {assigned_plan} 등급으로 확인되었습니다. "
                            f"{s_email} 메일함에서 인증 링크를 클릭하신 뒤 로그인해 주세요."
                        )
                    else:
                        st.success(
                            f"인증 메일을 {s_email} 주소로 발송했습니다. "
                            "메일함에서 인증 링크를 클릭하신 뒤 '로그인' 탭에서 로그인해 주세요."
                        )
                except Exception as e:
                    st.error(f"회원가입 실패: {e}")

            st.info(
                f"""
                **📋 회원 등급 및 이용 안내**
                * **일반회원 (가입 즉시 자동 적용):** 회원가입 후 이메일 인증을 완료하시면 **가입일로부터 {TRIAL_DAYS_LIMIT}일간 총 {TRIAL_TOTAL_QUOTA}회** 무료로 기술지원 AI를 이용하실 수 있습니다. *(※ 이메일 및 휴대폰 번호 기준 {TRIAL_TOTAL_QUOTA}회 제공)*
                * **연간 유료회원 가입 및 요금 안내:**
                  1. 먼저 위 양식으로 **일반회원 가입**을 완료해 바로 사용하실 수 있습니다. *(사전 계약된 기업 도메인 이메일 가입 시 자동 승인)*
                  2. 유료 구독 신청 및 입금 확인 후 관리자 승인(기업은 회사 도메인 등록) 시 즉시 **유료회원**으로 전환됩니다.
                  3. **연간 이용요금 (VAT 별도):**
                     * 개인: **12만 원 / 년**
                     * 기업 (10인 미만): **사용자 수 × 10만 원 / 년**
                     * 기업 (10~30인): **사용자 수 × 8만 원 / 년**
                     * 기업 (31인 이상): **500만 원 / 년** *(동일 도메인 내 인원 무제한)*
                  4. **입금 계좌:** 기업은행 **356-010425-01-010** (예금주: 한단제어기술)
                  5. **유료회원 가입 및 세금계산서 문의:** 📞 **031-478-4970** / `handancity@handancity.co.kr`
                """
            )

    return False


def check_usage_allowed() -> tuple[bool, str]:
    """질문 전 등급/만료일/체험 한도(가입일 기준 5일, 누적 30회) 검사만 수행"""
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

    if _is_paid_plan(plan, expire_date):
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
    """정상 답변 완료 후 일반회원 사용 횟수 +1 증가"""
    user_id = st.session_state.get("sb_user_id")
    profile = st.session_state.get("sb_profile")
    if not user_id or not profile:
        return

    plan = profile.get("plan") or "일반회원"
    expire_date = profile.get("expire_date")
    if _is_paid_plan(plan, expire_date):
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
    """현재 질문과 답변을 Supabase(chat_sessions, chat_messages)에 영구 저장"""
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
    """사이드바 상단에 회원 정보(1줄) 및 접이식 대화 관리/로그아웃 표시 (CookieManager 중복 마운트 없음)"""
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
    plan = profile.get("plan") or "일반회원"
    expire_date = profile.get("expire_date")
    total_used = int(profile.get("daily_usage") or 0)
    days_elapsed = _get_trial_days_elapsed(profile)
    days_left = max(0, TRIAL_DAYS_LIMIT - days_elapsed)
    company = profile.get("company_name") or ""
    dept = profile.get("department") or ""
    user_name = profile.get("user_name") or profile.get("email", "")

    org_label = f"{company} ({dept})" if dept else company
    badge = (
        f"🌟 {plan} (무제한)"
        if _is_paid_plan(plan, expire_date)
        else f"🆓 일반회원 (잔여 {days_left}일 · {total_used}/{TRIAL_TOTAL_QUOTA}회)"
    )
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
                for k in ("sb_user_id", "sb_profile", "user_email", "current_session_id", "messages", "_manual_new_chat"):
                    st.session_state.pop(k, None)
                _queue_cookie_clear()
                st.session_state["_skip_auto_login_once"] = True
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