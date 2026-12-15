[33mcommit 9dc252c0ab1288fbf86f669cf849d1617a4634a5[m[33m ([m[1;36mHEAD[m[33m -> [m[1;32mmain[m[33m, [m[1;31morigin/main[m[33m, [m[1;31morigin/HEAD[m[33m)[m
Author: DooMin-Brother <dooroodroo@gmail.com>
Date:   Tue Dec 15 13:41:14 2026 +0900

    membership8

[1mdiff --git a/supabase_db.py b/supabase_db.py[m
[1mindex f464070..d8ca6c2 100644[m
[1m--- a/supabase_db.py[m
[1m+++ b/supabase_db.py[m
[36m@@ -14,6 +14,26 @@[m [mPUBLIC_EMAIL_DOMAINS = {[m
     "yahoo.com", "yahoo.co.kr", "icloud.com", "me.com",[m
 }[m
 [m
[32m+[m[32m# 유료/무제한 질문이 허용되는 등급 목록 (한글 시트 값 + 영문 호환)[m
[32m+[m[32mPAID_PLAN_TYPES = {[m
[32m+[m[32m    "paid", "enterprise", "company",[m
[32m+[m[32m    "연간개인",[m
[32m+[m[32m    "연간기업",[m
[32m+[m[32m    "연간기업(10인미만)",[m
[32m+[m[32m    "연간기업(10~30인)",[m
[32m+[m[32m    "연간기업(31인이상)",[m
[32m+[m[32m    "관리자무료",[m
[32m+[m[32m}[m
[32m+[m
[32m+[m[32m# 기업 요금제별 최대 허용 가입 인원 (None = 무제한)[m
[32m+[m[32mCOMPANY_SEAT_LIMITS = {[m
[32m+[m[32m    "연간기업(10인미만)": 9,[m
[32m+[m[32m    "연간기업(10~30인)": 30,[m
[32m+[m[32m    "연간기업(31인이상)": None,[m
[32m+[m[32m    "연간기업": None,[m
[32m+[m[32m    "관리자무료": None,[m
[32m+[m[32m}[m
[32m+[m
 [m
 @st.cache_resource[m
 def get_supabase() -> Client:[m
[36m@@ -31,6 +51,15 @@[m [mdef _extract_domain(email: str) -> str:[m
     return email.split("@", 1)[1] if "@" in email else ""[m
 [m
 [m
[32m+[m[32mdef _is_paid_plan(plan: str, expire_date: str | None) -> bool:[m
[32m+[m[32m    p = (plan or "무료").strip().lower()[m
[32m+[m[32m    if p not in {x.lower() for x in PAID_PLAN_TYPES}:[m
[32m+[m[32m        return False[m
[32m+[m[32m    if expire_date and str(expire_date) < str(date.today()):[m
[32m+[m[32m        return False[m
[32m+[m[32m    return True[m
[32m+[m
[32m+[m
 def _lookup_company_domain(domain: str) -> dict | None:[m
     """기업/단체 도메인 테이블 조회 (활성 상태이고 만료되지 않은 경우만 반환)"""[m
     if not domain or domain in PUBLIC_EMAIL_DOMAINS:[m
[36m@@ -54,8 +83,14 @@[m [mdef _lookup_company_domain(domain: str) -> dict | None:[m
     return row[m
 [m
 [m
[32m+[m[32mdef _count_domain_members(domain: str) -> int:[m
[32m+[m[32m    """현재 해당 기업 도메인으로 가입된 회원 수 조회"""[m
[32m+[m[32m    sb = get_supabase()[m
[32m+[m[32m    res = sb.table("profiles").select("id", count="exact").eq("email_domain", domain).execute()[m
[32m+[m[32m    return int(res.count or len(res.data or []))[m
[32m+[m
[32m+[m
 def _resolve_company_name(domain_info: dict | None, user_input_company: str) -> str:[m
[31m-    """등록된 도메인은 공식 회사명 우선 적용, 미등록 기업은 사용자 입력 회사명 사용"""[m
     if domain_info and domain_info.get("company_name"):[m
         return str(domain_info["company_name"]).strip()[m
     return (user_input_company or "").strip()[m
[36m@@ -98,7 +133,7 @@[m [mdef _sync_profile_with_domain(user_id: str, email: str, profile: dict | None) ->[m
             "email_domain": domain,[m
             "company_name": domain_info["company_name"] if domain_info else "미입력",[m
             "department": "미입력",[m
[31m-            "plan": (domain_info.get("plan_type") or "paid") if domain_info else "free",[m
[32m+[m[32m            "plan": (domain_info.get("plan_type") or "연간기업(10인미만)") if domain_info else "무료",[m
             "expire_date": domain_info.get("expire_date") if domain_info else None,[m
             "daily_usage": 0,[m
             "last_usage_date": str(date.today()),[m
[36m@@ -107,7 +142,7 @@[m [mdef _sync_profile_with_domain(user_id: str, email: str, profile: dict | None) ->[m
         return base_profile[m
 [m
     if domain_info:[m
[31m-        target_plan = (domain_info.get("plan_type") or "paid").lower()[m
[32m+[m[32m        target_plan = (domain_info.get("plan_type") or "연간기업(10인미만)").strip()[m
         target_company = domain_info.get("company_name") or profile.get("company_name")[m
         target_expire = domain_info.get("expire_date")[m
 [m
[36m@@ -211,13 +246,24 @@[m [mdef render_supabase_login_gate() -> bool:[m
                 st.error("이미 가입된 휴대폰 번호입니다. 기존 계정으로 로그인해 주세요.")[m
                 return False[m
 [m
[31m-            # 등록된 기업/단체 도메인 확인 및 소속명·팀명 결정[m
[32m+[m[32m            # 등록된 기업/단체 도메인 확인 및 인원 구간(Seat) 제한 검사[m
             domain_info = _lookup_company_domain(domain)[m
             assigned_company = _resolve_company_name(domain_info, s_company)[m
             assigned_dept = s_dept[m
[31m-            assigned_plan = (domain_info.get("plan_type") or "paid").lower() if domain_info else "free"[m
[32m+[m[32m            assigned_plan = (domain_info.get("plan_type") or "연간기업(10인미만)").strip() if domain_info else "무료"[m
             assigned_expire = domain_info.get("expire_date") if domain_info else None[m
 [m
[32m+[m[32m            if domain_info:[m
[32m+[m[32m                max_seats = COMPANY_SEAT_LIMITS.get(assigned_plan)[m
[32m+[m[32m                if max_seats is not None:[m
[32m+[m[32m                    current_count = _count_domain_members(domain)[m
[32m+[m[32m                    if current_count >= max_seats:[m
[32m+[m[32m                        st.error([m
[32m+[m[32m                            f"[{assigned_company}]의 현재 계약 구간({assigned_plan}, 최대 {max_seats}명) 등록 인원이 "[m
[32m+[m[32m                            "모두 찼습니다. 인원 구간 상향 문의: 031-478-4970 / handancity@handancity.co.kr"[m
[32m+[m[32m                        )[m
[32m+[m[32m                        return False[m
[32m+[m
             try:[m
                 auth_res = sb.auth.sign_up({"email": s_email, "password": s_pw})[m
                 user = auth_res.user[m
[36m@@ -255,7 +301,7 @@[m [mdef render_supabase_login_gate() -> bool:[m
 [m
                 if domain_info:[m
                     st.success([m
[31m-                        f"[{assigned_company} {assigned_dept}] 등록 기업 도메인으로 확인되었습니다. "[m
[32m+[m[32m                        f"[{assigned_company} {assigned_dept}] {assigned_plan} 등급으로 확인되었습니다. "[m
                         f"{s_email} 메일함에서 인증 링크를 클릭하신 뒤 로그인해 주세요."[m
                     )[m
                 else:[m
[36m@@ -281,10 +327,10 @@[m [mdef check_and_increment_usage() -> tuple[bool, str]:[m
         return True, ""[m
 [m
     today_str = str(date.today())[m
[31m-    plan = (profile.get("plan") or "free").lower()[m
[32m+[m[32m    plan = profile.get("plan") or "무료"[m
     expire_date = profile.get("expire_date")[m
 [m
[31m-    is_paid = (plan in ("paid", "enterprise", "company")) and (not expire_date or str(expire_date) >= today_str)[m
[32m+[m[32m    is_paid = _is_paid_plan(plan, expire_date)[m
 [m
     last_date = str(profile.get("last_usage_date") or "")[m
     usage = int(profile.get("daily_usage") or 0) if last_date == today_str else 0[m
[36m@@ -340,7 +386,8 @@[m [mdef render_chat_history_sidebar() -> None:[m
         return[m
 [m
     profile = st.session_state.get("sb_profile") or {}[m
[31m-    plan = (profile.get("plan") or "free").upper()[m
[32m+[m[32m    plan = profile.get("plan") or "무료"[m
[32m+[m[32m    expire_date = profile.get("expire_date")[m
     usage = int(profile.get("daily_usage") or 0)[m
     company = profile.get("company_name") or ""[m
     dept = profile.get("department") or ""[m
[36m@@ -348,7 +395,7 @@[m [mdef render_chat_history_sidebar() -> None:[m
 [m
     org_label = f"{company} ({dept})" if dept else company[m
     st.markdown("### 👤 회원 정보")[m
[31m-    badge = "🌟 유료/기업(무제한)" if plan in ("PAID", "ENTERPRISE", "COMPANY") else f"🆓 무료 ({usage}/{FREE_DAILY_LIMIT}회)"[m
[32m+[m[32m    badge = f"🌟 {plan} (무제한)" if _is_paid_plan(plan, expire_date) else f"🆓 무료 ({usage}/{FREE_DAILY_LIMIT}회)"[m
     st.caption(f"{org_label} · {user_name} · {badge}")[m
 [m
     col1, col2 = st.columns(2)[m

[33mcommit 3ab56dfc4f0724c13c9712da80852ddac81893cb[m
Author: DooMin-Brother <dooroodroo@gmail.com>
Date:   Tue Dec 15 11:08:14 2026 +0900

    membership7

[1mdiff --git a/supabase_db.py b/supabase_db.py[m
[1mindex a1d87b9..f464070 100644[m
[1m--- a/supabase_db.py[m
[1m+++ b/supabase_db.py[m
[36m@@ -54,14 +54,11 @@[m [mdef _lookup_company_domain(domain: str) -> dict | None:[m
     return row[m
 [m
 [m
[31m-def _resolve_company_name(domain: str, domain_info: dict | None, user_input_company: str) -> str:[m
[31m-    """등록된 도메인은 공식 회사명, 직접 입력 시 입력값, 그 외 개인 회원은 '개인' 반환"""[m
[32m+[m[32mdef _resolve_company_name(domain_info: dict | None, user_input_company: str) -> str:[m
[32m+[m[32m    """등록된 도메인은 공식 회사명 우선 적용, 미등록 기업은 사용자 입력 회사명 사용"""[m
     if domain_info and domain_info.get("company_name"):[m
         return str(domain_info["company_name"]).strip()[m
[31m-    cleaned = (user_input_company or "").strip()[m
[31m-    if cleaned and domain not in PUBLIC_EMAIL_DOMAINS:[m
[31m-        return cleaned[m
[31m-    return cleaned if cleaned else "개인"[m
[32m+[m[32m    return (user_input_company or "").strip()[m
 [m
 [m
 def _sync_signup_to_sheet(payload: dict) -> None:[m
[36m@@ -99,8 +96,8 @@[m [mdef _sync_profile_with_domain(user_id: str, email: str, profile: dict | None) ->[m
             "id": user_id,[m
             "email": email,[m
             "email_domain": domain,[m
[31m-            "company_name": domain_info["company_name"] if domain_info else "개인",[m
[31m-            "department": None,[m
[32m+[m[32m            "company_name": domain_info["company_name"] if domain_info else "미입력",[m
[32m+[m[32m            "department": "미입력",[m
             "plan": (domain_info.get("plan_type") or "paid") if domain_info else "free",[m
             "expire_date": domain_info.get("expire_date") if domain_info else None,[m
             "daily_usage": 0,[m
[36m@@ -111,7 +108,7 @@[m [mdef _sync_profile_with_domain(user_id: str, email: str, profile: dict | None) ->[m
 [m
     if domain_info:[m
         target_plan = (domain_info.get("plan_type") or "paid").lower()[m
[31m-        target_company = domain_info.get("company_name") or profile.get("company_name") or "개인"[m
[32m+[m[32m        target_company = domain_info.get("company_name") or profile.get("company_name")[m
         target_expire = domain_info.get("expire_date")[m
 [m
         if ([m
[36m@@ -127,9 +124,6 @@[m [mdef _sync_profile_with_domain(user_id: str, email: str, profile: dict | None) ->[m
             }[m
             sb.table("profiles").update(updates).eq("id", user_id).execute()[m
             profile.update(updates)[m
[31m-    elif not profile.get("company_name"):[m
[31m-        sb.table("profiles").update({"company_name": "개인"}).eq("id", user_id).execute()[m
[31m-        profile["company_name"] = "개인"[m
 [m
     return profile[m
 [m
[36m@@ -187,21 +181,28 @@[m [mdef render_supabase_login_gate() -> bool:[m
             col_c, col_d = st.columns(2)[m
             with col_c:[m
                 s_company = st.text_input([m
[31m-                    "회사명 (선택)",[m
[31m-                    placeholder="예: 한단제어기술 (미입력 시 '개인'으로 자동 등록)",[m
[32m+[m[32m                    "회사명 *",[m
[32m+[m[32m                    placeholder="예: 한단제어기술 (개인은 '개인' 입력)",[m
                 ).strip()[m
             with col_d:[m
                 s_dept = st.text_input([m
[31m-                    "소속 팀/부서 (선택)",[m
[31m-                    placeholder="예: 제어설계팀, 기술영업팀",[m
[32m+[m[32m                    "소속 팀/부서 *",[m
[32m+[m[32m                    placeholder="예: 제어설계팀, 기술영업팀 (개인은 '없음')",[m
                 ).strip()[m
             s_submit = st.form_submit_button("회원가입", use_container_width=True)[m
 [m
         if s_submit:[m
             phone_digits = _normalize_phone(s_phone)[m
             domain = _extract_domain(s_email)[m
[31m-            if not s_name or not domain or len(s_pw) < 6 or len(phone_digits) < 10:[m
[31m-                st.error("이름, 올바른 이메일, 비밀번호(6자 이상), 휴대폰 번호를 정확히 입력해 주세요.")[m
[32m+[m[32m            if ([m
[32m+[m[32m                not s_name[m
[32m+[m[32m                or not domain[m
[32m+[m[32m                or len(s_pw) < 6[m
[32m+[m[32m                or len(phone_digits) < 10[m
[32m+[m[32m                or not s_company[m
[32m+[m[32m                or not s_dept[m
[32m+[m[32m            ):[m
[32m+[m[32m                st.error("이름, 이메일, 비밀번호(6자 이상), 휴대폰 번호, 회사명, 소속 팀/부서를 모두 입력해 주세요.")[m
                 return False[m
 [m
             # 전화번호 중복 가입 사전 차단[m
[36m@@ -212,8 +213,8 @@[m [mdef render_supabase_login_gate() -> bool:[m
 [m
             # 등록된 기업/단체 도메인 확인 및 소속명·팀명 결정[m
             domain_info = _lookup_company_domain(domain)[m
[31m-            assigned_company = _resolve_company_name(domain, domain_info, s_company)[m
[31m-            assigned_dept = None if assigned_company == "개인" and not s_dept else (s_dept or None)[m
[32m+[m[32m            assigned_company = _resolve_company_name(domain_info, s_company)[m
[32m+[m[32m            assigned_dept = s_dept[m
             assigned_plan = (domain_info.get("plan_type") or "paid").lower() if domain_info else "free"[m
             assigned_expire = domain_info.get("expire_date") if domain_info else None[m
 [m
[36m@@ -247,15 +248,14 @@[m [mdef render_supabase_login_gate() -> bool:[m
                     "user_name": s_name,[m
                     "phone": phone_digits,[m
                     "company_name": assigned_company,[m
[31m-                    "department": assigned_dept or "",[m
[32m+[m[32m                    "department": assigned_dept,[m
                     "plan_type": assigned_plan,[m
                     "paid_expire_date": str(assigned_expire or ""),[m
                 })[m
 [m
                 if domain_info:[m
[31m-                    dept_label = f" {assigned_dept}" if assigned_dept else ""[m
                     st.success([m
[31m-                        f"[{assigned_company}{dept_label}] 등록 기업 도메인으로 확인되었습니다. "[m
[32m+[m[32m                        f"[{assigned_company} {assigned_dept}] 등록 기업 도메인으로 확인되었습니다. "[m
                         f"{s_email} 메일함에서 인증 링크를 클릭하신 뒤 로그인해 주세요."[m
                     )[m
                 else:[m
[36m@@ -342,7 +342,7 @@[m [mdef render_chat_history_sidebar() -> None:[m
     profile = st.session_state.get("sb_profile") or {}[m
     plan = (profile.get("plan") or "free").upper()[m
     usage = int(profile.get("daily_usage") or 0)[m
[31m-    company = profile.get("company_name") or "개인"[m
[32m+[m[32m    company = profile.get("company_name") or ""[m
     dept = profile.get("department") or ""[m
     user_name = profile.get("user_name") or profile.get("email", "")[m
 [m

[33mcommit fb746bb4b3593246e472b06df24b6fbd0c06bcc8[m
Author: DooMin-Brother <dooroodroo@gmail.com>
Date:   Tue Dec 15 11:05:34 2026 +0900

    membership6

[1mdiff --git a/supabase_db.py b/supabase_db.py[m
[1mindex b1060e6..a1d87b9 100644[m
[1m--- a/supabase_db.py[m
[1m+++ b/supabase_db.py[m
[36m@@ -187,8 +187,8 @@[m [mdef render_supabase_login_gate() -> bool:[m
             col_c, col_d = st.columns(2)[m
             with col_c:[m
                 s_company = st.text_input([m
[31m-                    "회사명 (개인은 '개인', 회사는 회사명)",[m
[31m-                    value="개인",[m
[32m+[m[32m                    "회사명 (선택)",[m
[32m+[m[32m                    placeholder="예: 한단제어기술 (미입력 시 '개인'으로 자동 등록)",[m
                 ).strip()[m
             with col_d:[m
                 s_dept = st.text_input([m
