import os
import re
import csv
import io
import json
import requests
import base64
import urllib.request
import urllib.error
import fitz  # PyMuPDF
import streamlit as st
import streamlit.components.v1 as components
import extra_streamlit_components as stx
import datetime
from streamlit.components.v1 import html as st_html
from auth_otp import render_login_gate
from tts_engine import speak_answer_fast
from access_control import evaluate_and_sync_access
from supabase_db import (
    render_supabase_login_gate,
    render_chat_history_sidebar,
    check_usage_allowed,
    increment_usage,
    save_turn_to_supabase,
)

def _scroll_to_latest_message():
    components.html(
        """
        <script>
            setTimeout(function() {
                const msgs = window.parent.document.querySelectorAll('[data-testid="stChatMessage"]');
                if (msgs.length >= 2) {
                    // 마지막에서 두 번째(방금 한 사용자 질문)를 화면 최상단으로 이동
                    const lastUserMsg = msgs[msgs.length - 2];
                    lastUserMsg.scrollIntoView({ behavior: "smooth", block: "start" });
                } else if (msgs.length === 1) {
                    msgs[0].scrollIntoView({ behavior: "smooth", block: "start" });
                }
            }, 300);
        </script>
        """,
        height=0,
    )

FTI_SHEET_ID = "16TY9O7ECZ8rMSep3Lz-Fcv0DFM7pXHgSk7XrMP3HrT4"

MANUALS_DIR = os.path.join(os.path.dirname(__file__), "manuals")
os.makedirs(MANUALS_DIR, exist_ok=True)

def sync_access_with_sheets() -> None:
    email = (st.session_state.get("user_email") or st.session_state.get("pending_email") or "").strip().lower()
    if not email:
        return
    try:
        import gspread
        from google.oauth2 import service_account as gsa
        sa_raw = st.secrets.get("GCP_SERVICE_ACCOUNT_JSON")
        if not sa_raw:
            return
        sa_info = json.loads(sa_raw) if isinstance(sa_raw, str) else dict(sa_raw)
        creds = gsa.Credentials.from_service_account_info(
            sa_info,
            scopes=["https://www.googleapis.com/auth/spreadsheets"],
        )
        gc = gspread.authorize(creds)
        sh = gc.open_by_key(FTI_SHEET_ID)
        try:
            pending_ws = sh.worksheet("pending_members")
        except Exception:
            pending_ws = None

        domains_ws = sh.worksheet("Domains")
        users_ws = sh.worksheet("Users")

        if pending_ws is not None:
            sync_approved_pending_members(
                domains_ws=domains_ws,
                users_ws=users_ws,
                pending_ws=pending_ws,
            )

        res = evaluate_and_sync_access(
            domains_ws=domains_ws,
            users_ws=users_ws,
            user_email=email,
            user_name=(st.session_state.get("reg_user_name") or "").strip(),
            company_name=(st.session_state.get("user_company") or st.session_state.get("reg_company_name") or "").strip(),
            phone=(st.session_state.get("reg_phone") or "").strip(),
        )
        st.session_state["access_info"] = res
        st.session_state["access_denied"] = not bool(res.get("allowed", True))
        st.session_state["access_denied_msg"] = res.get("status_badge", "접근이 제한되었습니다.")
        if res.get("company_name"):
            st.session_state["user_company"] = res["company_name"]
        if res.get("expire_date"):
            st.session_state["expire_date"] = res["expire_date"]
        if res.get("status_badge"):
            st.session_state["user_status"] = res["status_badge"]
    except Exception as e:
        st.session_state["access_sync_error"] = str(e)

def safe_html(html_str: str, height: int = 120, scrolling: bool = False):
    if not html_str:
        return
    try:
        components.html(html_str, height=height, scrolling=scrolling)
    except Exception:
        pass

try:
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaIoBaseDownload
    HAS_GDRIVE = True
except ImportError:
    HAS_GDRIVE = False

from pathlib import Path
import base64

BASE_DIR = Path(__file__).parent

_fti_icon_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">
  <rect width="512" height="512" rx="110" fill="#1e3a8a"/>
  <text x="50%" y="54%" dominant-baseline="middle" text-anchor="middle"
        fill="#ffffff" font-family="Arial, sans-serif" font-weight="bold" font-size="185">FTI</text>
  <text x="50%" y="80%" dominant-baseline="middle" text-anchor="middle"
        fill="#93c5fd" font-family="Arial, sans-serif" font-weight="bold" font-size="44">HANDAN</text>
</svg>"""
_fti_icon_b64 = base64.b64encode(_fti_icon_svg.encode("utf-8")).decode("utf-8")

def _svg_to_data_url(svg_text: str) -> str:
    b64 = base64.b64encode(svg_text.strip().encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"

def _img_to_data_url(rel_path: str, mime: str = "image/png") -> str:
    p = BASE_DIR / rel_path
    if not p.exists():
        return ""
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"

pc_icon_path = BASE_DIR / "icon_pc.png"
pc_page_icon = str(pc_icon_path) if pc_icon_path.exists() else _svg_to_data_url(_fti_icon_svg)

st.set_page_config(
    page_title="한단제어기술",
    page_icon=pc_page_icon,
    layout="wide",
)

# 쿠키 매니저 초기화 (여기에 넣으시면 됩니다)
cookie_manager = stx.CookieManager()
st.session_state["_cookie_manager"] = cookie_manager

# 👇 만약 위쪽에서 이미 supabase를 정의했다면 자동 로그인 코드도 여기에 바로 넣으세요.
if "user" not in st.session_state:
    saved_refresh_token = cookie_manager.get("handan_refresh_token")
    if saved_refresh_token:
        try:
            res = supabase.auth.refresh_session(saved_refresh_token)
            if res and res.user:
                st.session_state["user"] = res.user
                cookie_manager.set(
                    "handan_refresh_token",
                    res.session.refresh_token,
                    expires_at=datetime.datetime.now() + datetime.timedelta(days=30),
                )
        except Exception:
            pass

mobile_icon_url = _img_to_data_url("icon_mobile.png", "image/png") or _svg_to_data_url(_fti_icon_svg)
pc_icon_url = _img_to_data_url("icon_pc.png", "image/png") or _svg_to_data_url(_fti_icon_svg)

safe_html(
    f"""
    <script>
    (function() {{
        const appName = "한단제어기술";
        const mobileIcon = "{mobile_icon_url}";
        const pcIcon = "{pc_icon_url}";

        function applyBranding(doc, win) {{
            if (!doc || !doc.head) return;

            try {{ doc.title = appName; }} catch (e) {{}}

            function upsertMeta(name, content) {{
                let m = doc.querySelector(`meta[name="${{name}}"]`);
                if (!m) {{
                    m = doc.createElement("meta");
                    m.setAttribute("name", name);
                    doc.head.appendChild(m);
                }}
                m.setAttribute("content", content);
            }}

            upsertMeta("application-name", appName);
            upsertMeta("apple-mobile-web-app-title", appName);
            upsertMeta("mobile-web-app-capable", "yes");
            upsertMeta("apple-mobile-web-app-capable", "yes");

            function upsertLink(rel, href, sizes) {{
                if (!href) return;
                let el = doc.querySelector(`link[rel="${{rel}}"]`);
                if (!el) {{
                    el = doc.createElement("link");
                    el.setAttribute("rel", rel);
                    doc.head.appendChild(el);
                }}
                el.setAttribute("href", href);
                if (sizes) el.setAttribute("sizes", sizes);
            }}

            upsertLink("icon", pcIcon || mobileIcon, "64x64");
            upsertLink("apple-touch-icon", mobileIcon || pcIcon, "512x512");

            try {{
                const iconSrc = mobileIcon || pcIcon;
                const isSvg = iconSrc && iconSrc.startsWith("data:image/svg+xml");
                const manifest = {{
                    name: appName,
                    short_name: appName,
                    start_url: (win && win.location && win.location.href) ? win.location.href : "/",
                    display: "standalone",
                    icons: iconSrc ? [{{
                        src: iconSrc,
                        sizes: "512x512",
                        type: isSvg ? "image/svg+xml" : "image/png",
                        purpose: "any"
                    }}] : []
                }};
                const manifestDataUrl = "data:application/manifest+json;charset=utf-8," + encodeURIComponent(JSON.stringify(manifest));
                let mLink = doc.querySelector('link[rel="manifest"]');
                if (!mLink) {{
                    mLink = doc.createElement("link");
                    mLink.setAttribute("rel", "manifest");
                    doc.head.appendChild(mLink);
                }}
                mLink.setAttribute("href", manifestDataUrl);
            }} catch (e) {{}}
        }}

        const pWin = window.parent || window;
        applyBranding(document, window);
        try {{
            if (pWin && pWin.document) {{
                applyBranding(pWin.document, pWin);
            }}
        }} catch (e) {{}}
    }})();
    </script>
    """,
    height=4,
)

st.markdown("""
<style>
div:has(> iframe[height="0"]) {
    display: none !important;
    height: 0 !important;
    margin: 0 !important;
    padding: 0 !important;
}
section[data-testid="stSidebar"] hr {
    margin-top: 1.2rem !important;
    margin-bottom: 1.2rem !important;
}
[data-testid="stAppViewContainer"], [data-testid="stMain"] {
    overflow-anchor: none !important;
}
[data-testid="stMainBlockContainer"] {
    padding-bottom: 64px !important;
}
/* 사이드바 섹션·구분선 간격 축소 */
section[data-testid="stSidebar"] [data-testid="stVerticalBlock"] {
    gap: 0.45rem !important;
}
section[data-testid="stSidebar"] h3 {
    margin-top: 0.2rem !important;
    margin-bottom: 0.25rem !important;
    padding-top: 0 !important;
}
[data-testid="stSidebarCollapseButton"] {
    position: fixed !important;
    top: 10px !important;
    left: 10px !important;
    z-index: 999999 !important;
    background: rgba(255, 255, 255, 0.94) !important;
    border-radius: 999px !important;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.15) !important;
}
[data-testid="stSidebarContent"] {
    padding-top: 48px !important;
}
.fti-top-head {
    background-color: #f8fafc;
    padding: 10px 14px;
    border: 1px solid #e2e8f0;
    border-left: 4px solid #2563eb;
    border-radius: 6px;
    margin-bottom: 12px;
    font-size: 0.92rem;
    line-height: 1.55;
}
@media (max-width: 768px) {
    [data-testid="stMainBlockContainer"] {
        padding-top: 2.2rem !important;
        padding-left: 0.8rem !important;
        padding-right: 0.8rem !important;
    }
}
</style>
""", unsafe_allow_html=True)

banner_slot = st.empty()

import time

if not render_supabase_login_gate():
    st.stop()

# Streamlit Secrets에서 API 키 자동 로드 (화면 입력란 제거 및 연락처 표시)
api_key = st.secrets.get("GEMINI_API_KEY", "")
with st.sidebar:
    st.markdown(
        """
        <script>
        (function() {
            const pWin = window.parent || window;
            if (!pWin._ftiHistoryGuarded) {
                pWin._ftiHistoryGuarded = true;
                try {
                    pWin.history.pushState({ ftiGuard: true }, "", pWin.location.href);
                    pWin.addEventListener("popstate", function() {
                        pWin.history.pushState({ ftiGuard: true }, "", pWin.location.href);
                    });
                } catch (e) {}
            }
        })();
        </script>
        """,
        unsafe_allow_html=True,
    )
    render_chat_history_sidebar()
    with st.expander("📞 문의 안내", expanded=False):
        st.markdown(
            """
- **전화:** `031-478-4970`
- **이메일:** `handancity@handancity.co.kr`
- **홈페이지:** `www.handancity.co.kr`
            """
        )
    
    stt_html = """
    <div style="display: none;">
        <div id="status-banner" style="display: none;"></div>
        <div id="live-transcript" style="display: none;"></div>
        <button id="voice-toggle-btn" type="button" onclick="toggleVoice()"
            title="단축키: `키 1회 시작 / 2회 전송"
            style="box-sizing: border-box; width: 100%; padding: 10px 12px; border: none; border-radius: 8px; font-size: 14px; font-weight: bold; cursor: pointer; background-color: #2b8a3e; color: #ffffff; touch-action: manipulation;">
            🎙️ 음성 시작
        </button>
    </div>

    <script>
    const statusBanner = document.getElementById('status-banner');
    const liveTranscript = document.getElementById('live-transcript');
    const voiceBtn = document.getElementById('voice-toggle-btn');
    const parentDoc = window.parent.document;

    let recognizing = false;
    let recognition = null;
    let accumulatedText = '';
    let isVoiceActive = false;

    function updateVoiceButtonUI(active) {
        if (!voiceBtn) return;
        if (active) {
            voiceBtn.innerText = '⏹️ 음성 중지·전송';
            voiceBtn.style.backgroundColor = '#c92a2a';
        } else {
            voiceBtn.innerText = '🎙️ 음성 시작';
            voiceBtn.style.backgroundColor = '#2b8a3e';
        }
    }

    function playBeep(type) {
        try {
            const AudioCtx = window.AudioContext || window.webkitAudioContext;
            const ctx = new AudioCtx();
            const now = ctx.currentTime;

            if (type === 'start') {
                const osc1 = ctx.createOscillator();
                const gain1 = ctx.createGain();
                osc1.type = 'sine';
                osc1.frequency.setValueAtTime(880, now);
                osc1.frequency.setValueAtTime(1320, now + 0.08);
                gain1.gain.setValueAtTime(0.2, now);
                gain1.gain.exponentialRampToValueAtTime(0.001, now + 0.22);
                osc1.connect(gain1);
                gain1.connect(ctx.destination);
                osc1.start(now);
                osc1.stop(now + 0.22);
            } else {
                const osc2 = ctx.createOscillator();
                const gain2 = ctx.createGain();
                osc2.type = 'sine';
                osc2.frequency.setValueAtTime(420, now);
                osc2.frequency.setValueAtTime(300, now + 0.08);
                gain2.gain.setValueAtTime(0.2, now);
                gain2.gain.exponentialRampToValueAtTime(0.001, now + 0.20);
                osc2.connect(gain2);
                gain2.connect(ctx.destination);
                osc2.start(now);
                osc2.stop(now + 0.20);
            }
        } catch (e) {}
    }

    if ('webkitSpeechRecognition' in window || 'SpeechRecognition' in window) {
        const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
        recognition = new SpeechRecognition();
        recognition.lang = 'ko-KR';
        recognition.interimResults = true;
        recognition.continuous = true;

        recognition.onstart = function() {
            recognizing = true;
            isVoiceActive = true;
            accumulatedText = '';
            const win = window.parent || window;
            win.document.querySelectorAll('audio').forEach((el) => {
                try { el.pause(); el.currentTime = 0; } catch (e) {}
            });
            liveTranscript.innerText = '말씀해 주세요...';
            statusBanner.style.color = '#51cf66';
            statusBanner.innerText = "🟢 음성모드 시작됨 (`키 또는 버튼으로 전송)";
            updateVoiceButtonUI(true);
        };

        recognition.onresult = function(event) {
            let interimTranscript = '';
            let finalTranscript = '';
            for (let i = 0; i < event.results.length; ++i) {
                if (event.results[i].isFinal) {
                    finalTranscript += event.results[i][0].transcript + ' ';
                } else {
                    interimTranscript += event.results[i][0].transcript;
                }
            }
            accumulatedText = (finalTranscript + interimTranscript).trim();
            liveTranscript.innerText = accumulatedText || '말씀해 주세요...';
        };

        recognition.onresult = function(event) {
            let latestText = '';
            if (event.results && event.results.length > 0) {
                const lastRes = event.results[event.results.length - 1];
                if (lastRes && lastRes[0] && lastRes[0].transcript) {
                    latestText = lastRes[0].transcript.trim();
                }
            }
            if (latestText) {
                accumulatedText = latestText;
                liveTranscript.innerText = accumulatedText;
            }
        };

        recognition.onend = function() {
            const shouldSubmit = !!window._pendingVoiceSubmit;
            window._pendingVoiceSubmit = false;
            recognizing = false;
            isVoiceActive = false;
            updateVoiceButtonUI(false);
            statusBanner.style.color = '#ff6b6b';
            statusBanner.innerText = "🔴 대기 중 (`키 1회: 시작 / 2회: 전송)";

            if (shouldSubmit) {
                const finalQuery = (accumulatedText || liveTranscript.innerText || "").trim();
                accumulatedText = '';
                const isEmptyQuery = !finalQuery || finalQuery === '대기 중...' || finalQuery === '말씀해 주세요...';

                if (isEmptyQuery) {
                    liveTranscript.innerText = "대기 중... (이전 대답 이어듣기)";
                    const pWin = window.parent || window;
                    if (typeof pWin._ftiResumeSpeechIfPaused === 'function') {
                        pWin._ftiResumeSpeechIfPaused();
                    }
                    return;
                }

                liveTranscript.innerText = "전송 중: " + finalQuery;
                submitToStreamlitChat(finalQuery);
            }
        };
    } else {
        statusBanner.innerText = "⚠️ Chrome 또는 Edge 브라우저를 권장합니다.";
    }

    function submitToStreamlitChat(text) {
        if (!text || text === '대기 중...' || text === '말씀해 주세요...') return;

        const chatInput = parentDoc.querySelector('textarea[data-testid="stChatInputTextArea"]');
        if (chatInput) {
            chatInput.focus();
            const nativeInputValueSetter = Object.getOwnPropertyDescriptor(window.parent.HTMLTextAreaElement.prototype, "value").set;
            nativeInputValueSetter.call(chatInput, "[VOICE] " + text);
            chatInput.dispatchEvent(new window.parent.Event('input', { bubbles: true }));

            setTimeout(() => {
                const submitBtn = parentDoc.querySelector('button[data-testid="stChatInputSubmitButton"]');
                if (submitBtn && !submitBtn.disabled) {
                    submitBtn.click();
                } else {
                    chatInput.dispatchEvent(new window.parent.KeyboardEvent('keydown', {
                        key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true
                    }));
                }
            }, 250);
        }
    }

    function toggleVoice() {
        if (!isVoiceActive) {
            isVoiceActive = true;
            updateVoiceButtonUI(true);
            playBeep('start');
            const pWin = window.parent || window;
            if (typeof pWin._ftiPauseSpeechForVoice === 'function') {
                pWin._ftiPauseSpeechForVoice();
            } else {
                if ('speechSynthesis' in pWin) {
                    pWin.speechSynthesis.cancel();
                }
                pWin.document.querySelectorAll('audio').forEach((el) => {
                    try { el.pause(); } catch (e) {}
                });
            }
            if (recognition) {
                try { recognition.start(); } catch(e) {}
            }
        } else {
            isVoiceActive = false;
            updateVoiceButtonUI(false);
            playBeep('end');
            window._pendingVoiceSubmit = true;
            if (recognition) {
                try { recognition.stop(); } catch(e) {}
            }
        }
    }

    function handleBackquote(event) {
        const isBackquote = (event.code === 'Backquote') || (event.key === '`') || (event.keyCode === 192);
        if (!isBackquote) return;

        const activeTag = (parentDoc.activeElement && parentDoc.activeElement.tagName) ? parentDoc.activeElement.tagName.toLowerCase() : '';
        const isChatInput = !!(parentDoc.activeElement && parentDoc.activeElement.closest && parentDoc.activeElement.closest('[data-testid="stChatInput"]'));

        event.preventDefault();
        event.stopPropagation();
        if (typeof event.stopImmediatePropagation === 'function') {
            event.stopImmediatePropagation();
        }
        if (event.repeat) return;

        if (isChatInput && (activeTag === 'textarea' || activeTag === 'input')) {
            const el = parentDoc.activeElement;
            setTimeout(() => {
                if (el && el.value && el.value.endsWith('`')) {
                    const nativeSetter = Object.getOwnPropertyDescriptor(window.parent.HTMLTextAreaElement.prototype, "value")?.set;
                    const cleaned = el.value.slice(0, -1);
                    if (nativeSetter) {
                        nativeSetter.call(el, cleaned);
                    } else {
                        el.value = cleaned;
                    }
                    el.dispatchEvent(new window.parent.Event('input', { bubbles: true }));
                }
            }, 0);
        }

        toggleVoice();
    }

    if (window.parent._ftiBackquoteHandler) {
        parentDoc.removeEventListener('keydown', window.parent._ftiBackquoteHandler, true);
    }
    if (window._ftiLocalBackquoteHandler) {
        document.removeEventListener('keydown', window._ftiLocalBackquoteHandler, true);
    }
    window.parent._ftiBackquoteHandler = handleBackquote;
    window._ftiLocalBackquoteHandler = handleBackquote;

    document.addEventListener('keydown', handleBackquote, true);
    parentDoc.addEventListener('keydown', handleBackquote, true);

    </script>
    """
    safe_html(stt_html, height=0)

# ---------------------------------------------------------
# [0] 구글 드라이브 연동 함수 (Service Account)
# ---------------------------------------------------------
def has_drive_secrets():
    return (
        HAS_GDRIVE
        and "GCP_SERVICE_ACCOUNT_JSON" in st.secrets
        and "DRIVE_FOLDER_ID" in st.secrets
    )

@st.cache_resource
def get_drive_service():
    """서비스 계정 JSON으로 Google Drive API 클라이언트 생성"""
    sa_info = json.loads(st.secrets["GCP_SERVICE_ACCOUNT_JSON"])
    creds = service_account.Credentials.from_service_account_info(
        sa_info,
        scopes=["https://www.googleapis.com/auth/drive.readonly"]
    )
    return build("drive", "v3", credentials=creds, cache_discovery=False)

@st.cache_data(ttl=3600, show_spinner="매뉴얼 목록을 불러오는 중...")
def get_drive_pdfs(root_folder_id):
    """구글 드라이브 폴더 및 하위 폴더의 모든 PDF를 {상대경로: 파일ID} 딕셔너리로 수집"""
    service = get_drive_service()
    pdf_map = {}

    def walk_folder(folder_id, prefix=""):
        page_token = None
        while True:
            resp = service.files().list(
                q=f"'{folder_id}' in parents and trashed = false",
                fields="nextPageToken, files(id, name, mimeType)",
                pageSize=1000,
                pageToken=page_token,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            ).execute()
            for item in resp.get("files", []):
                name = item["name"]
                rel_path = f"{prefix}/{name}" if prefix else name
                if item["mimeType"] == "application/vnd.google-apps.folder":
                    walk_folder(item["id"], rel_path)
                elif name.lower().endswith(".pdf"):
                    pdf_map[rel_path] = item["id"]
            page_token = resp.get("nextPageToken")
            if not page_token:
                break

    walk_folder(root_folder_id)
    return dict(sorted(pdf_map.items()))

@st.cache_data(show_spinner=False, ttl=3600, max_entries=20)
def download_drive_pdf(file_id):
    """구글 드라이브에서 특정 PDF 파일을 20MB 청크 단위로 고속 다운로드 및 캐싱"""
    if not file_id:
        return None
    try:
        service = get_drive_service()
        if service is None:
            return None
        request = service.files().get_media(fileId=file_id)
        fh = io.BytesIO()
        downloader = MediaIoBaseDownload(fh, request, chunksize=20 * 1024 * 1024)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        data = fh.getvalue()
        return data if data else None
    except Exception:
        return None

def apply_fa_corrections(text):
    """음성인식(STT) FA 전문 용어 오인식 보정"""
    if not text:
        return text
    default_dict = {
        "서버 온": "서보온",
        "서버온": "서보온",
        "서버 드라이브": "서보 드라이브",
        "서보드라이버": "서보 드라이브",
        "미쯔비시": "미쓰비시",
        "이노벤스": "이노밴스",
        "렉스로쓰": "렉스로스",
        "스토바": "스토버",
        "피엘씨": "PLC",
        "지엑스 웍스": "GX Works",
    }
    personal_dict = st.session_state.get("personal_stt_corrections", {})
    combined_dict = {**default_dict, **personal_dict}
    for wrong, right in combined_dict.items():
        text = text.replace(wrong, right)
    return text

# ---------------------------------------------------------
# [1] AI 파일 라우터 + 스마트 PDF 슬라이싱 + Gemini REST API 호출 함수
# ---------------------------------------------------------
def get_local_pdfs(base_dir):
    """로컬 Manuals 폴더 폴백용"""
    pdf_map = {}
    if os.path.exists(base_dir):
        for root, _, files in os.walk(base_dir):
            for f in files:
                if f.lower().endswith(".pdf"):
                    rel_path = os.path.relpath(os.path.join(root, f), base_dir)
                    pdf_map[rel_path] = None
    return dict(sorted(pdf_map.items()))

STT_SHEET_ID = "1BL1hBiAauAa_oLnyRNsqMrOQpRGtmlqgzHq7ZiARTmY"

@st.cache_data(ttl=300)
def load_stt_dict(sheet_id):
    """구글 시트에서 음성인식 교정사전을 CSV로 불러옴 (5분마다 자동 갱신)"""
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as res:
            text = res.read().decode("utf-8-sig")
        stt_map = {}
        for row in csv.reader(io.StringIO(text)):
            if len(row) >= 2 and row[0].strip() and row[1].strip():
                if row[0].strip() == "오인식 단어":
                    continue
                stt_map[row[0].strip()] = row[1].strip()
        return stt_map
    except Exception as e:
        st.error(f"교정사전 로드 실패: {e}")
        return {}

def apply_stt_correction(prompt):
    """질문 문장에서 오인식 단어를 교정 단어로 자동 치환"""
    stt_map = load_stt_dict(STT_SHEET_ID)
    for wrong in sorted(stt_map.keys(), key=len, reverse=True):
        if wrong in prompt:
            prompt = prompt.replace(wrong, stt_map[wrong])
    st.caption(f"🔧 교정사전 {len(stt_map)}개 적용 → 변환된 질문: {prompt}")
    return prompt

def pick_pdfs_with_ai(prompt, all_pdfs, key):
    """전체 PDF 파일명 목록에서 질문에 가장 적합한 파일 1~2개만 AI가 0.5초 만에 선택"""
    if not all_pdfs:
        return []
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent?key={key}"
    file_list_str = "\n".join([f"{i+1}. {p}" for i, p in enumerate(all_pdfs)])

    chosen_path = st.session_state.get("chosen_folder_path") or []
    scope_text = " > ".join(str(x).strip() for x in chosen_path if str(x).strip()) or "전체 폴더"
    maker_hint = str(chosen_path[0]).strip() if chosen_path else ""

    router_prompt = (
        f"현재 선택된 기준 경로: {scope_text}\n"
        f"다음은 보유 중인 FA 매뉴얼 PDF 목록입니다.\n{file_list_str}\n\n"
        f"사용자 질문: {prompt}\n\n"
        "위 질문에 답하기 위해 반드시 열어야 할 가장 관련 높은 매뉴얼 번호를 1~2개 골라 쉼표로 구분해 숫자만 출력하세요. (예: 12, 15)\n"
        + (f"※ '{maker_hint}' 기준이 선택된 상태이므로 타 제조사 매뉴얼보다 '{maker_hint}' 관련 매뉴얼을 우선 선택하세요.\n" if maker_hint else "")
        + "※ 모션 제어(SMC_, MC_, 축, 원점, 캠, 모션 등) 관련 질문이면 'Motion Control' 또는 모션 관련 매뉴얼을 우선 포함하세요.\n"
        + "※ 미쓰비시 PLC 질문에서 기종이 명시되지 않은 경우, iQ-R(R 시리즈) → Q 시리즈 → FX 시리즈 우선순위로 매뉴얼을 선택하세요.\n"
        + "※ 특정 PLC 명령어(예: IMASK, EI, DI, MOV, CJ, FROM, TO 등)의 기능·사용법·구조를 묻는 질문이면 반드시 '명령' 또는 '명령어'가 포함된 매뉴얼을 최우선으로 선택하세요. ('응용편'이나 '하드웨어편' 제외)"
    )
    data = {
        "contents": [{"parts": [{"text": router_prompt}]}],
        "generationConfig": {
            "temperature": 0.0,
            "thinkingConfig": {"thinkingBudget": 0}
        }
    }
    req = urllib.request.Request(
        url, data=json.dumps(data).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            txt = json.loads(res.read().decode("utf-8"))["candidates"][0]["content"]["parts"][0]["text"]
            nums = [int(n) for n in re.findall(r'\d+', txt)]
            return [all_pdfs[n-1] for n in nums if 1 <= n <= len(all_pdfs)][:2]
    except Exception:
        return []

@st.cache_data(show_spinner=False, max_entries=30)
def get_pdf_pages_text(rel_path, file_id=None):
    """PDF 페이지별 순수 텍스트만 경량 추출해 메모리에 캐싱 (드라이브/로컬 겸용)"""
    pages = []
    doc = None
    try:
        if file_id:
            pdf_bytes = download_drive_pdf(file_id)
            if not pdf_bytes:
                return []
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        else:
            if not rel_path:
                return []
            filepath = os.path.join(MANUALS_DIR, rel_path)
            if not os.path.isfile(filepath):
                return []
            doc = fitz.open(filepath)

        if doc is None or getattr(doc, "is_closed", False):
            return []

        for pno in range(len(doc)):
            try:
                text = doc[pno].get_text("text", flags=fitz.TEXT_PRESERVE_WHITESPACE)
                pages.append(text or "")
            except Exception:
                pages.append("")
        return pages
    except Exception:
        return []
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass

def extract_commands_from_image(img_bytes, mime_type, key):
    """래더 이미지에서 핵심 PLC 명령어(IMASK, EI 등)만 빠르게 추출"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent?key={key}"
    payload = {
        "contents": [{
            "parts": [
                {"inline_data": {"mime_type": mime_type, "data": base64.b64encode(img_bytes).decode("utf-8")}},
                {"text": "이 PLC 래더 이미지에 사용된 주요 특수 명령어(예: IMASK, SIMASK, EI, DI, CJ, CALL, ZPUSH, FROM, TO 등)만 쉼표로 구분해 영문 대문자로 최대 5개만 출력하세요. 일반 접점(M, D, X, Y)이나 MOV, RST 같은 기초 명령은 제외하세요."}
            ]
        }]
    }
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=15) as res:
            return json.loads(res.read().decode("utf-8"))["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception:
        return ""

def extract_relevant_pdf_slice(prompt, target_pdfs, pdf_id_map, max_pages=6, stop_after_first_hit=True):
    """선별된 PDF 본문에서 목차를 제외하고 질문 키워드가 집중된 본문 페이지만 오려냄"""
    stop_words = {"대해", "대해서", "설명해", "설명해줘", "알려줘", "뭐야", "무엇", "어떻게", "프로그램에서", "설정", "방법", "있어", "해줘"}
    en_tokens = re.findall(r'[A-Za-z][A-Za-z0-9_]{1,}', prompt)
    ko_tokens = [w for w in re.findall(r'[가-힣]{2,}', prompt) if w not in stop_words]

    # 영문 FA 용어를 한글 매뉴얼 표기로 자동 확장
    en_to_ko_map = {
        "INDEX": ["인덱스", "인덱스 레지스터", "Z0"],
        "REGISTER": ["레지스터"],
        "INTERRUPT": ["인터럽트"],
        "TIMER": ["타이머"],
        "COUNTER": ["카운터"],
        "SERVO": ["서보"],
        "ALARM": ["알람"],
        "ERROR": ["에러", "오류"],
        "CAM": ["캠"],
        "ENCODER": ["엔코더"],
    }
    extra_tokens = []
    for tok in en_tokens:
        if tok.upper() in en_to_ko_map:
            extra_tokens.extend(en_to_ko_map[tok.upper()])

    keywords = list(dict.fromkeys(en_tokens + ko_tokens + extra_tokens))
    if not keywords:
        return None, []

    scored_pages = []
    for rel_path in target_pdfs:
        file_id = pdf_id_map.get(rel_path)
        if not file_id and not os.path.exists(os.path.join(MANUALS_DIR, rel_path)):
            continue
        file_scored = []
        try:
            pages_text = get_pdf_pages_text(rel_path, file_id=file_id)
            for pno, text in enumerate(pages_text):
                if not text:
                    continue
                text_upper = text.upper()

                dot_leaders = len(re.findall(r'[\.·…]{5,}', text))
                is_toc = (dot_leaders >= 3) or ("목차" in text[:200]) or ("CONTENTS" in text_upper[:200])

                score = 0
                for kw in keywords:
                    kw_up = kw.upper()
                    if kw.isascii():
                        cnt = len(re.findall(rf'\b{re.escape(kw_up)}\b', text_upper))
                        if cnt > 0:
                            score += min(cnt, 8) * 10
                            if re.search(rf'\b{re.escape(kw_up)}\b', text_upper[:350]):
                                score += 25
                    else:
                        cnt = text_upper.count(kw_up)
                        if cnt > 0:
                            score += min(cnt, 5) * 3

                if score > 0:
                    if any(m in text for m in ("기능", "처리 내용", "프로그램 예", "설정 데이터", "주의사항")):
                        score += 8
                    if is_toc:
                        score -= 40
                    if score > 0:
                        file_scored.append((score, rel_path, pno))
        except Exception:
            continue

        scored_pages.extend(file_scored)
        # 1순위 매뉴얼에서 충분한 본문 일치 페이지를 찾으면 2순위 PDF 다운로드 생략
        if stop_after_first_hit and file_scored and max(x[0] for x in file_scored) >= 20:
            break

    if not scored_pages:
        return None, []

    scored_pages.sort(key=lambda x: x[0], reverse=True)
    selected_map = {}
    total_added = 0

    for score, rel_path, pno in scored_pages:
        if total_added >= max_pages:
            break
        if rel_path not in selected_map:
            selected_map[rel_path] = set()
        for adj in (pno, pno + 1):
            if total_added < max_pages and adj not in selected_map[rel_path]:
                selected_map[rel_path].add(adj)
                total_added += 1

    out_doc = None
    ref_info = []
    try:
        out_doc = fitz.open()
        for rel_path, pnos in selected_map.items():
            src_doc = None
            try:
                file_id = pdf_id_map.get(rel_path)
                if file_id:
                    pdf_bytes = download_drive_pdf(file_id)
                    if not pdf_bytes:
                        continue
                    src_doc = fitz.open(stream=pdf_bytes, filetype="pdf")
                else:
                    if not rel_path:
                        continue
                    filepath = os.path.join(MANUALS_DIR, rel_path)
                    if not os.path.isfile(filepath):
                        continue
                    src_doc = fitz.open(filepath)

                if src_doc is None or getattr(src_doc, "is_closed", False):
                    continue

                valid_pnos = sorted([p for p in pnos if 0 <= p < len(src_doc)])
                for p in valid_pnos:
                    try:
                        out_doc.insert_pdf(src_doc, from_page=p, to_page=p)
                    except Exception:
                        continue

                if valid_pnos:
                    pages_str = ", ".join([f"{p+1}p" for p in valid_pnos])
                    ref_info.append(f"{os.path.basename(rel_path)} ({pages_str})")
            except Exception:
                continue
            finally:
                if src_doc is not None:
                    try:
                        src_doc.close()
                    except Exception:
                        pass

        if out_doc is None or len(out_doc) == 0:
            return None, []

        pdf_bytes = out_doc.tobytes()
        return pdf_bytes, ref_info
    except Exception:
        return None, []
    finally:
        if out_doc is not None:
            try:
                out_doc.close()
            except Exception:
                pass

# 구글 드라이브 우선 로드 (실패 시 로컬 폴더 폴백)
drive_mode = False
drive_error = None
if has_drive_secrets():
    try:
        pdf_id_map = get_drive_pdfs(st.secrets["DRIVE_FOLDER_ID"])
        drive_mode = True
    except Exception as e:
        drive_error = str(e)
        pdf_id_map = get_local_pdfs(MANUALS_DIR)
else:
    pdf_id_map = get_local_pdfs(MANUALS_DIR)

all_pdfs = list(pdf_id_map.keys())

# --- [덮어쓰기] 좌측 사이드바: 폴더 선택 + PDF 선택 + 관리자 새로고침 ---
if "selected_folders" not in st.session_state:
    st.session_state.selected_folders = []

# 실제 Google Drive 폴더명과 일치하는 대표 폴더 4개 (필요에 따라 조정)
quick_folders = ["Mitsubishi", "Inovance", "Bosch Rexroth", "STÖBER"]

# all_pdfs가 "폴더명/파일명.pdf" 또는 "파일명.pdf" 형태일 때 폴더명 분리
if "pdf_records" in locals() and isinstance(pdf_records, list) and pdf_records:
    normalized_records = pdf_records
else:
    normalized_records = [
        {
            "name": p,
            "folder": p.split("/", 1)[0] if "/" in p else "기타"
        }
        for p in all_pdfs
    ]

def _extract_folder_levels(pdf_item, records_map: dict | None = None) -> tuple[str, list[str]]:
    if isinstance(pdf_item, dict):
        name = pdf_item.get("name", "")
        levels = pdf_item.get("levels")
        if levels:
            clean_levels = [str(x).strip() for x in levels if str(x).strip()][:4]
            return name, clean_levels
        raw_path = pdf_item.get("path") or name
    else:
        name = str(pdf_item)
        if records_map and name in records_map and records_map[name].get("levels"):
            clean_levels = [str(x).strip() for x in records_map[name]["levels"] if str(x).strip()][:4]
            return name, clean_levels
        raw_path = records_map[name].get("path") if (records_map and name in records_map) else name

    parts = [p.strip() for p in str(raw_path).split("/") if p.strip()]
    folders = parts[:-1] if parts and parts[-1].lower().endswith(".pdf") else parts
    return name, folders[:4]

_records_map = {}
if "pdf_records" in locals() and isinstance(pdf_records, list):
    for _r in pdf_records:
        if isinstance(_r, dict) and _r.get("name"):
            _records_map[_r["name"]] = _r

parsed_manuals = []
for _p in all_pdfs:
    _fname, _levels = _extract_folder_levels(_p, _records_map)
    parsed_manuals.append({
        "name": _fname,
        "levels": _levels,
    })

with st.sidebar:
    st.markdown("---")
    st.markdown("### 📚 원문 PDF 매뉴얼")

    if drive_error:
        st.warning(f"드라이브 연동 오류: {drive_error}")

    st.markdown("**매뉴얼 폴더 선택**")

    _FTI_STORAGE_KEY = "fti_manual_selection_v1"

    # 1) URL 쿼리에 f1이 없고 아직 localStorage 동기화를 안 했으면 1회 읽어 쿼리에 반영
    if not st.query_params.get("f1") and not st.session_state.get("_fti_ls_bootstrapped"):
        st.session_state["_fti_ls_bootstrapped"] = True
        st_html(
            f"""
            <script>
            (function() {{
                try {{
                    const raw =
                        (window.parent && window.parent.localStorage && window.parent.localStorage.getItem("{_FTI_STORAGE_KEY}")) ||
                        (window.localStorage && window.localStorage.getItem("{_FTI_STORAGE_KEY}")) ||
                        "";
                    if (!raw) return;
                    const data = JSON.parse(raw);
                    if (!data || !data.f1) return;

                    const pWin = window.parent || window;
                    const url = new URL(pWin.location.href);
                    let changed = false;

                    if (data.f1 && url.searchParams.get("f1") !== String(data.f1)) {{
                        url.searchParams.set("f1", String(data.f1));
                        changed = true;
                    }}
                    if (data.f2 && url.searchParams.get("f2") !== String(data.f2)) {{
                        url.searchParams.set("f2", String(data.f2));
                        changed = true;
                    }}
                    if (data.f3 && url.searchParams.get("f3") !== String(data.f3)) {{
                        url.searchParams.set("f3", String(data.f3));
                        changed = true;
                    }}
                    if (Array.isArray(data.docs) && data.docs.length > 0) {{
                        const joinedDocs = data.docs.join("||");
                        if (url.searchParams.get("docs") !== joinedDocs) {{
                            url.searchParams.set("docs", joinedDocs);
                            changed = true;
                        }}
                    }}
                    if (changed) {{
                        pWin.location.replace(url.toString());
                    }}
                }} catch (e) {{}}
            }})();
            </script>
            """,
            height=0,
        )

    # 2) 최초 1회: URL 쿼리(f1, f2, f3, docs)로부터 1~3차 폴더 및 세부 매뉴얼 세션 상태 복원
    if not st.session_state.get("_fti_selection_restored"):
        _q_f1 = str(st.query_params.get("f1", "") or "").strip()
        _q_f2 = str(st.query_params.get("f2", "") or "").strip()
        _q_f3 = str(st.query_params.get("f3", "") or "").strip()
        _q_docs = str(st.query_params.get("docs", "") or "").strip()

        if _q_f1 or _q_f2 or _q_f3 or _q_docs:
            st.session_state["_fti_selection_restored"] = True
            _prefix: list[str] = []
            _pool = parsed_manuals
            for _idx, _target in enumerate([_q_f1, _q_f2, _q_f3], start=1):
                if not _target:
                    break
                _opts = sorted({
                    m["levels"][_idx - 1]
                    for m in _pool
                    if len(m["levels"]) >= _idx and m["levels"][:_idx - 1] == _prefix
                })
                if _target in _opts:
                    _k = f"folder_step_{_idx}_{'_'.join(_prefix) or 'root'}"
                    st.session_state[_k] = _target
                    _prefix.append(_target)
                    _pool = [
                        m for m in _pool
                        if len(m["levels"]) >= _idx and m["levels"][_idx - 1] == _target
                    ]
                else:
                    break

            if _q_docs:
                _pool_names = {m["name"] for m in _pool}
                _restored_docs = [x for x in _q_docs.split("||") if x and x in _pool_names]
                if _restored_docs:
                    st.session_state["fti_selected_pdfs"] = _restored_docs
        elif st.session_state.get("_fti_ls_bootstrapped"):
            st.session_state["_fti_selection_restored"] = True

    current_pool = parsed_manuals
    chosen_folder_path: list[str] = []
    reached_leaf_folder = False

    for depth in range(4):
        step_num = depth + 1
        matched_at_depth = [
            m for m in current_pool
            if len(m["levels"]) > depth and m["levels"][:depth] == chosen_folder_path
        ]
        folder_options = sorted({
            m["levels"][depth] for m in matched_at_depth if m["levels"][depth]
        })

        if not folder_options:
            reached_leaf_folder = True
            break

        step_key = f"folder_step_{step_num}_{'_'.join(chosen_folder_path) or 'root'}"
        selected_step_folder = st.selectbox(
            f"{step_num}차 선택 (폴더)",
            options=["전체"] + folder_options,
            key=step_key,
            help=f"{step_num}차 폴더를 선택합니다. 하위 폴더가 없으면 다음 차수는 표시되지 않습니다."
        )

        if selected_step_folder == "전체":
            current_pool = [
                m for m in current_pool
                if m["levels"][:len(chosen_folder_path)] == chosen_folder_path
            ]
            break

        chosen_folder_path.append(selected_step_folder)
        current_pool = [
            m for m in matched_at_depth if m["levels"][depth] == selected_step_folder
        ]

        next_depth = depth + 1
        has_next_subfolders = False
        if next_depth < 4:
            has_next_subfolders = any(
                len(m["levels"]) > next_depth and m["levels"][:next_depth] == chosen_folder_path
                for m in current_pool
            )
        if not has_next_subfolders:
            reached_leaf_folder = True
            break

    candidate_pdfs = [m["name"] for m in current_pool]

    _f1 = str(chosen_folder_path[0]).strip() if len(chosen_folder_path) > 0 else ""
    _f2 = str(chosen_folder_path[1]).strip() if len(chosen_folder_path) > 1 else ""
    _f3 = str(chosen_folder_path[2]).strip() if len(chosen_folder_path) > 2 else ""

    final_folder_label = " > ".join(chosen_folder_path) if chosen_folder_path else "전체 폴더"
    leaf_badge = " · 마지막 폴더" if reached_leaf_folder else ""
    st.caption(f"선택 폴더: **{final_folder_label}**{leaf_badge} ({len(candidate_pdfs)}개)")

    if "fti_selected_pdfs" in st.session_state and candidate_pdfs:
        _filtered = [x for x in st.session_state["fti_selected_pdfs"] if x in candidate_pdfs]
        if _filtered != st.session_state["fti_selected_pdfs"]:
            st.session_state["fti_selected_pdfs"] = _filtered

    selected_pdfs = st.multiselect(
        "특정 매뉴얼만 검색 (세부 선택 · 비워두면 폴더 내 자동 선택)",
        options=candidate_pdfs,
        key="fti_selected_pdfs",
        help="선택된 폴더 안의 매뉴얼 파일만 표시됩니다.",
    )

    _curr_state = (_f1, _f2, _f3, tuple(selected_pdfs or []))
    if st.session_state.get("_fti_last_browser_state") != _curr_state:
        st.session_state["_fti_last_browser_state"] = _curr_state

        for _k, _v in [("f1", _f1), ("f2", _f2), ("f3", _f3)]:
            if _v:
                st.query_params[_k] = _v
            else:
                st.query_params.pop(_k, None)

        if selected_pdfs:
            st.query_params["docs"] = "||".join(selected_pdfs)
        else:
            st.query_params.pop("docs", None)

        _payload = json.dumps(
            {"f1": _f1, "f2": _f2, "f3": _f3, "docs": list(selected_pdfs or [])},
            ensure_ascii=False,
        )
        st_html(
            f"""
            <script>
            (function() {{
                try {{
                    const raw = JSON.stringify({_payload});
                    if (window.localStorage) window.localStorage.setItem("{_FTI_STORAGE_KEY}", raw);
                    if (window.parent && window.parent.localStorage) {{
                        window.parent.localStorage.setItem("{_FTI_STORAGE_KEY}", raw);
                    }}
                }} catch (e) {{}}
            }})();
            </script>
            """,
            height=0,
        )

    st.session_state["chosen_folder_path"] = list(chosen_folder_path) if chosen_folder_path else []
    st.session_state["current_pool_items"] = list(current_pool) if current_pool else []

    is_admin_user = bool(locals().get("is_admin", False))
    if drive_mode and is_admin_user:
        if st.button("🔄 매뉴얼 목록 새로고침", use_container_width=True, key="btn_refresh_pdfs"):
            with st.spinner("Google Drive 매뉴얼 목록을 다시 불러오는 중..."):
                get_drive_pdfs.clear()
                st.toast("매뉴얼 목록 캐시를 초기화했습니다. 다시 불러옵니다.", icon="🔄")
            st.rerun()

    st.markdown("---")
    st.markdown("### 🖥️ PLC 툴 화면 공유")
    screen_share_html = """
    <div style="display:flex; flex-direction:column; gap:8px; font-family:sans-serif;">
        <button id="btnShare" style="padding:8px; background:#2563eb; color:white; border:none; border-radius:6px; cursor:pointer; font-weight:bold;">
            🖥️ PLC 툴 화면 공유 시작
        </button>
        <button id="btnCapture" disabled style="padding:8px; background:#10b981; color:white; border:none; border-radius:6px; cursor:pointer; font-weight:bold; opacity:0.5;">
            📸 공유 화면 채팅창에 첨부 (F2)
        </button>
        <div id="shareStatus" style="font-size:12px; color:#555;">상태: 공유 꺼짐</div>
    </div>

    <script>
    const pWin = window.parent;
    const pDoc = pWin.document;
    const btnShare = document.getElementById('btnShare');
    const btnCapture = document.getElementById('btnCapture');
    const statusEl = document.getElementById('shareStatus');

    function updateUI() {
        const isSharing = pWin._ftiStream && pWin._ftiStream.active;
        if (isSharing) {
            btnShare.textContent = "⏹️ 화면 공유 중지";
            btnShare.style.background = "#dc2626";
            btnCapture.disabled = false;
            btnCapture.style.opacity = "1";
            statusEl.textContent = "상태: 🟢 PLC 툴 공유 중 (F2로 즉시 첨부)";
        } else {
            btnShare.textContent = "🖥️ PLC 툴 화면 공유 시작";
            btnShare.style.background = "#2563eb";
            btnCapture.disabled = true;
            btnCapture.style.opacity = "0.5";
            statusEl.textContent = "상태: 공유 꺼짐";
        }
    }

    btnShare.onclick = async () => {
        if (pWin._ftiStream && pWin._ftiStream.active) {
            pWin._ftiStream.getTracks().forEach(t => t.stop());
            pWin._ftiStream = null;
            pWin._ftiVideo = null;
            updateUI();
            return;
        }
        try {
            const stream = await pWin.navigator.mediaDevices.getDisplayMedia({
                video: { cursor: "always" },
                audio: false
            });
            const video = pDoc.createElement('video');
            video.srcObject = stream;
            video.muted = true;
            await video.play();

            pWin._ftiStream = stream;
            pWin._ftiVideo = video;

            stream.getVideoTracks()[0].onended = () => {
                pWin._ftiStream = null;
                pWin._ftiVideo = null;
                updateUI();
            };
            updateUI();
        } catch (err) {
            statusEl.textContent = "공유가 취소되었습니다.";
        }
    };

    function captureToChat() {
        if (!pWin._ftiVideo || !pWin._ftiStream || !pWin._ftiStream.active) {
            statusEl.textContent = "⚠️ 먼저 '화면 공유 시작'을 눌러주세요.";
            return;
        }

        const video = pWin._ftiVideo;
        const canvas = pDoc.createElement('canvas');
        canvas.width = video.videoWidth;
        canvas.height = video.videoHeight;
        canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);

        const dataUrl = canvas.toDataURL('image/jpeg', 0.85);
        const bstr = atob(dataUrl.split(',')[1]);
        const u8arr = new Uint8Array(bstr.length);
        for (let i = 0; i < bstr.length; i++) u8arr[i] = bstr.charCodeAt(i);

        const file = new File([u8arr], `plc_screen_${Date.now()}.jpg`, { type: 'image/jpeg' });
        const dropzone =
            pDoc.querySelector('[data-testid="stFileUploaderDropzone"]') ||
            pDoc.querySelector('[data-testid="stChatInput"]');

        let fileInput =
            pDoc.querySelector('[data-testid="stChatInput"] input[type="file"]') ||
            pDoc.querySelector('[data-testid="stFileUploaderDropzoneInput"]');

        if (!fileInput) {
            const allInputs = pDoc.querySelectorAll('input[type="file"]');
            if (allInputs.length > 0) {
                fileInput = allInputs[allInputs.length - 1];
            }
        }

        const timeStr = new Date().toLocaleTimeString('ko-KR');

        if (fileInput) {
            const dt = new DataTransfer();
            dt.items.add(file);
            fileInput.files = dt.files;
            fileInput.dispatchEvent(new Event('change', { bubbles: true }));
            statusEl.textContent = `✅ 누적 첨부 완료 (${timeStr})`;
        } else if (dropzone) {
            const dt = new DataTransfer();
            dt.items.add(file);
            const dropEvent = new DragEvent('drop', {
                bubbles: true,
                cancelable: true,
                dataTransfer: dt
            });
            dropzone.dispatchEvent(dropEvent);
            statusEl.textContent = `✅ 누적 첨부 완료 (${timeStr})`;
        } else {
            statusEl.textContent = "⚠️ 파일 업로더를 찾지 못했습니다.";
        }
    }

    btnCapture.onclick = captureToChat;

    const handleF2 = (e) => {
        if (e.key === 'F2' && pWin._ftiStream && pWin._ftiStream.active) {
            e.preventDefault();
            captureToChat();
        }
    };
    if (pWin._ftiCaptureKeyHandler) {
        pDoc.removeEventListener('keydown', pWin._ftiCaptureKeyHandler, true);
    }
    pWin._ftiCaptureKeyHandler = handleF2;
    pDoc.addEventListener('keydown', handleF2, true);
    document.addEventListener('keydown', handleF2, true);

    updateUI();
    </script>
    """
    safe_html(screen_share_html, height=130)

def ask_gemini_rest(prompt, key, uploaded_file=None, is_voice=False):
    import time

    if not key:
        return "⚠️ Gemini API 키가 설정되지 않았습니다. 좌측 사이드바 또는 Streamlit Secrets에 API 키를 입력해 주세요."
    
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent?key={key}"
    headers = {"Content-Type": "application/json"}
    
    system_instruction = (
        "당신은 한단제어기술의 인공지능 FA 엔지니어(FTI)입니다. "
        "대화의 첫 번째 질문에 답할 때만 '한단제어기술 인공지능 엔지니어입니다.'로 간결하게 인사하고, "
        "이어지는 후속 질문에서는 인사말을 생략하고 바로 본론으로 답변하세요.\n"
        "질문 유형에 따라 답변 방식을 유연하게 선택하세요:\n"
        "1. [프로그램 전체 해석/진단 요청 시]: 코드를 한 줄씩 단순 중계하지 말고 아래 4단계로 핵심만 진단하세요.\n"
        "   - [핵심 포인트]: 이 프로그램의 핵심 동작이나 주의할 점을 1~2문장으로 요약\n"
        "   - [전체 목적 및 용도]: 어떤 설비나 상황에서 쓰는 구조인지 설명\n"
        "   - [진단]: 화면의 첫 스텝부터 마지막 스텝까지 빠짐없이 읽은 뒤 진단하세요. 정상적인 회로라면 억지로 결함을 만들어내지 말고 '정상 동작하는 회로입니다'라고 명확히 밝히세요.\n"
        "   - [제안]: 실제 수정이 필요한 부분이나 더 깔끔한 개선안 제시 (정상이라면 운영 시 참고사항만 간결히 안내)\n"
        "2. [특정 명령어 질문, 개념 설명, 후속 질문, 사실 정정 시]: 위 4단계 양식을 절대 쓰지 마세요. "
        "이미 설명한 내용을 반복하지 말고, 사용자가 물어본 핵심 질문에만 실무 엔지니어답게 직접적이고 명확하게 답변하세요. "
        "특히 PLC 명령어나 파라미터를 설명할 때는 아래 3가지를 반드시 포함하세요:\n"
        "   - 핵심 동작 기준 및 파라미터 정의 (비트 제어면 1/0 의미, 수치·위치결정·통신 명령이면 각 오퍼랜드의 역할·단위·설정 범위를 답변 초반에 명시)\n"
        "   - 구체적인 디바이스 할당 및 현장 래더 적용 예시 (명령어 실행 시 점유하는 워드/비트 수와 실제 래더 구성 예시)\n"
        "   - 선행 조건 및 현장 주의사항 (전원 투입 시 초기값, 함께 써야 하는 선행/짝 명령어, 디바이스 중복 충돌·스캔 타이밍·에러 발생 조건 등 실무 실수 포인트)\n"
        "※ [필수 주의사항]\n"
        "- 첨부된 원문 PDF 발췌 페이지가 있으면 일반 지식보다 PDF 원문(표·비트 매핑·래더 도표)을 최우선 근거로 삼아 정확히 답변하세요.\n"
        "- 화면이나 질문에서 확인된 CPU 기종의 디바이스 및 명령어 규칙만 적용하고, 타 기종의 특수 디바이스 규칙과 혼동하지 마세요.\n"
        "- 미쓰비시 PLC 질문에서 기종이 명시되지 않은 경우, 첨부된 원문 매뉴얼을 기준으로 iQ-R(R 시리즈) → Q 시리즈 → FX 시리즈 순서로 구분하여 설명하세요.\n"
        "- 래더의 병렬 분기선(세로선)으로 연결된 아래쪽 코일(SET/RST 등)을 조건 없는 모선 직결로 오해하지 마세요.\n"
        "- [래더 정밀 진단 원칙] 프로그램 이미지를 진단할 때는 반드시 다음을 먼저 검증하세요:\n"
        "  1) 미정의 접점 확인: 사용된 접점(예: M9000 등)을 구동하는 코일이 프로그램 내에 존재하는지 대조하세요.\n"
        "  2) 점프(CJ) 순서 확인: CJ 명령과 같은 블록의 아래쪽 병렬 출력(예: EI 등)은 CJ 실행 시 건너뛰어 미실행됨을 정확히 지적하세요.\n"
        "  3) 배타적 조건 및 가드 확인: 포인터(P10→P20) 아래로 흘러내리더라도 앞단 접점이 막고 있거나, 메인과 인터럽트 조건이 상호 배타적이면 오류로 오진하지 마세요.\n"
        "  4) 미쓰비시 고유 사양 준수: RST는 워드(D,W,R) 및 인덱스 레지스터(Z) 초기화에 정상 성립하며, iQ-R의 I48/I49는 고속 내부 타이머 인터럽트입니다."
    )

    if is_voice:
        system_instruction += (
            "\n[답변 분량 및 음성 안내 규칙]\n"
            "- 답변은 핵심을 놓치지 않으면서도 음성으로 듣기 편하도록 12~16줄(약 500~700자) 내외의 중간 분량으로 작성하세요.\n"
            "- 서론은 1문장으로 줄이고, 질문 유형에 맞춰 핵심 내용(사용법·명령어·설정 질문이면 동작 원리·파라미터·적용 예시, 알람·고장 질문이면 주요 원인·점검 및 조치 순서)을 항목당 1~2문장으로 명확히 설명하세요.\n"
            "- 예외 상황이나 아주 세부적인 내용은 생략하고, 끝에 '더 상세한 설명이나 추가 예시가 필요하면 말씀해 주세요.'라고 한 줄만 덧붙이세요.\n"
        )

    t0 = time.perf_counter()
    parts = []
    prompt = apply_stt_correction(prompt)

    chosen_path = st.session_state.get("chosen_folder_path") or []
    folder_label = " > ".join(str(x).strip() for x in chosen_path if str(x).strip())

    if folder_label:
        system_instruction += (
            "\n[제조사·폴더 기준 고정 및 교차 오염 방지]\n"
            f"- 현재 선택된 기준 범위: '{folder_label}'.\n"
            "- 선택된 제조사·폴더 기준을 최우선으로 고정하세요(예: 이노밴스 선택 시 미쓰비시 기준 우선 적용 금지).\n"
            "- 매뉴얼 일치 페이지가 없거나 부족하더라도 선택된 제조사·제품군 체계를 먼저 기준으로 설명하고, "
            "최상위 폴더까지 확인해도 해당 매뉴얼에 없는 내용이라 타사 제품·사례나 일반 기준을 참고해야 할 때만 "
            "'선택한 매뉴얼에 없는 내용이며 참고용으로 타사/일반 기준을 덧붙인다'고 명확히 구분해 안내하세요.\n"
        )

    search_prompt = (
        f"[선택된 매뉴얼 폴더: {folder_label} | 해당 폴더/제조사 기준으로만 답변]\n{prompt}"
        if folder_label
        else prompt
    )
    parts.append({"text": search_prompt})

    has_en_keyword = bool(re.search(r'[A-Za-z]{2,}', prompt))
    t_pick = 0.0
    t_slice = 0.0

    if uploaded_file and not has_en_keyword and not selected_pdfs:
        slice_bytes, ref_info = None, []
    else:
        motion_hint = (
            " (Motion Control / AM_AC / SMC_ / MC_ 모션 매뉴얼 우선 확인)"
            if re.search(r"(SMC|MC_|모션|축|원점|연속|캠)", prompt, re.IGNORECASE)
            else ""
        )
        effective_search_prompt = f"{search_prompt}{motion_hint}"
        pool_items = st.session_state.get("current_pool_items") or []

        def _names_for_depth(depth_len):
            if not pool_items or depth_len <= 0:
                return list(candidate_pdfs or [])
            prefix = tuple(chosen_path[:depth_len])
            matched = []
            for m in pool_items:
                lv = m.get("levels")
                if not lv:
                    raw = m.get("path") or m.get("name") or ""
                    parts_p = [p.strip() for p in str(raw).split("/") if p.strip()]
                    lv = parts_p[:-1] if parts_p and parts_p[-1].lower().endswith(".pdf") else parts_p
                if tuple(lv[:depth_len]) == prefix:
                    matched.append(m["name"])
            return matched if matched else list(candidate_pdfs or [])

        prev_msgs = st.session_state.get("messages") or []
        if len(prev_msgs) >= 2:
            last_user = prev_msgs[-2].get("content", "")[:200]
            last_asst = prev_msgs[-1].get("content", "")[:400]
            parts.append({
                "text": (
                    "[직전 대화 참고 - 현재 질문이 이전 답변의 연장선이면 같은 주제와 기준을 이어서 답변하세요]\n"
                    f"- 직전 질문: {last_user}\n"
                    f"- 직전 답변 요약: {last_asst}"
                )
            })

        stage_pools = []
        last_ref_pdfs = st.session_state.get("last_ref_pdfs") or []
        is_followup = bool(
            re.search(
                r"(전부|개요|요약|더\s*알려|자세히|그\s*외|나머지|추가|왜\s*그래|이게|방금|그거|이어서|계속)",
                prompt,
            )
        )

        if is_followup and last_ref_pdfs:
            matched_last = [p for p in last_ref_pdfs if p in pdf_id_map]
            if matched_last:
                stage_pools.append(("직전매뉴얼", matched_last))

        if selected_pdfs:
            stage_pools.append(("세부선택", list(selected_pdfs)))
        stage_pools.append(("선택폴더", list(candidate_pdfs or [])))

        if len(chosen_path) >= 2:
            stage_pools.append(("상위폴더", _names_for_depth(len(chosen_path) - 1)))
        if len(chosen_path) >= 1:
            stage_pools.append(("최상위폴더", _names_for_depth(1)))
        if candidate_pdfs:
            stage_pools.append(("전체폴더", list(candidate_pdfs)))

        seen_signatures = set()
        dedup_stages = []
        for stage_name, pool_list in stage_pools:
            sig = (stage_name, tuple(pool_list))
            if pool_list and sig not in seen_signatures:
                seen_signatures.add(sig)
                dedup_stages.append((stage_name, pool_list))

        slice_bytes, ref_info = None, []
        t1 = time.perf_counter()
        for stage_name, pool_list in dedup_stages:
            search_targets = (
                list(pool_list)
                if stage_name == "세부선택"
                else pick_pdfs_with_ai(effective_search_prompt, pool_list, key)
            )
            if not search_targets:
                continue

            t2 = time.perf_counter()
            slice_bytes, ref_info = extract_relevant_pdf_slice(
                effective_search_prompt,
                search_targets,
                pdf_id_map,
                max_pages=6,
                stop_after_first_hit=(stage_name != "세부선택"),
            )
            t_slice += time.perf_counter() - t2

            if slice_bytes:
                break
        t_pick = time.perf_counter() - t1

    if slice_bytes:
        parts.append({
            "inline_data": {
                "mime_type": "application/pdf",
                "data": base64.b64encode(slice_bytes).decode("utf-8")
            }
        })

    if uploaded_file:
        files_to_send = uploaded_file if isinstance(uploaded_file, list) else [uploaded_file]
        for f in files_to_send:
            file_bytes = f.getvalue()
            fname_lower = f.name.lower()
            if fname_lower.endswith((".csv", ".txt", ".xml", ".st")):
                decoded_text = None
                for enc in ("utf-8-sig", "cp949", "utf-16", "euc-kr"):
                    try:
                        decoded_text = file_bytes.decode(enc)
                        break
                    except UnicodeDecodeError:
                        continue
                if decoded_text is None:
                    decoded_text = file_bytes.decode("utf-8", errors="replace")
                parts.append({"text": f"### 첨부된 PLC 프로그램 파일 ({f.name}):\n```\n{decoded_text}\n```"})
            else:
                b64_data = base64.b64encode(file_bytes).decode("utf-8")
                mime_type = "application/pdf" if fname_lower.endswith(".pdf") else (f.type or "application/octet-stream")
                parts.append({
                    "inline_data": {
                        "mime_type": mime_type,
                        "data": b64_data
                    }
                })

    parts.append({"text": f"{system_instruction}\n\n### 질문:\n{prompt}"})

    data = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.2,
            "thinkingConfig": {
                "thinkingBudget": 1024 if uploaded_file is not None else 0
            }
        }
    }
    
    req = urllib.request.Request(
        url, 
        data=json.dumps(data).encode("utf-8"), 
        headers=headers, 
        method="POST"
    )
    
    try:
        t3 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=120) as response:
            res_body = response.read().decode("utf-8")
            res_json = json.loads(res_body)
            answer = res_json["candidates"][0]["content"]["parts"][0]["text"]
            answer = answer.replace("**", "")
            t_api = time.perf_counter() - t3
            t_total = time.perf_counter() - t0

            header_tag = ""
            if ref_info:
                header_tag += f"📚 **원문 PDF 발췌 참조:** {' / '.join(ref_info)}\n\n"
            else:
                header_tag += "⚠️ **매뉴얼 내 일치 페이지 없음 (일반 지식 답변)**\n\n"

            if ref_info:
                last_names = []
                for item in ref_info:
                    fname = item.split(" (")[0].strip()
                    if fname and fname not in last_names:
                        last_names.append(fname)
                if last_names:
                    st.session_state["last_ref_pdfs"] = last_names

            header_tag += f"⏱️ `파일선택 {t_pick:.1f}초 | 발췌 {t_slice:.1f}초 | AI응답 {t_api:.1f}초 (합계 {t_total:.1f}초)`\n\n---\n\n"
            return header_tag + answer

    except urllib.error.HTTPError as e:
        err_msg = e.read().decode("utf-8")
        return f"❌ API 호출 오류 (HTTP {e.code}): {err_msg}"
    except Exception as e:
        return f"❌ 통신 중 오류가 발생했습니다: {str(e)}"

# ---------------------------------------------------------
# [2] 뒤로가기 가드 + 후입 우위(최신순) 대화 렌더러
# ---------------------------------------------------------
if "messages" not in st.session_state:
    st.session_state.messages = []

def _render_assistant_content(content: str):
    lines = content.splitlines()
    footer_lines = [
        ln for ln in lines
        if any(k in ln for k in ("원문 PDF 발췌 참조", "매뉴얼 내 일치 페이지 없음", "파일선택", "AI응답", "⏱"))
    ]
    body_lines = [
        ln for ln in lines
        if ln not in footer_lines and ln.strip() != "---"
    ]
    clean_body = "\n".join(body_lines).strip()
    header_meta = "<br>".join(
        x.strip().replace("`", "") for x in footer_lines if x.strip()
    )
    if header_meta:
        st.markdown(
            f'<div class="fti-top-head">📌 {header_meta}</div>',
            unsafe_allow_html=True,
        )
    st.markdown(clean_body if clean_body else content)

def render_chat_board(container, skip_latest_pair: bool = False):
    """선입 하위 · 후입 우위: 최신 질문·답변 세트를 맨 위에, 이전 내용은 아래로 배치"""
    msgs = st.session_state.get("messages", [])
    if not msgs:
        return

    pairs = []
    i = 0
    while i < len(msgs):
        u_msg = msgs[i]
        a_msg = msgs[i + 1] if (i + 1 < len(msgs) and msgs[i + 1]["role"] == "assistant") else None
        pairs.append((u_msg, a_msg))
        i += 2 if a_msg else 1

    if skip_latest_pair and pairs:
        pairs = pairs[:-1]

    if not pairs:
        return

    with container:
        for idx, (u_msg, a_msg) in enumerate(reversed(pairs)):
            with st.chat_message("user"):
                st.markdown(u_msg["content"])
            if a_msg:
                with st.chat_message("assistant"):
                    _render_assistant_content(a_msg["content"])
            if idx < len(pairs) - 1:
                st.markdown("---")

back_guard_html = """
<script>
(function() {
    const win = window.parent;
    if (!win) return;

    const EXIT_WINDOW_MS = 3000;
    const VOICE_GRACE_MS = 3500;
    if (typeof win._ftiLastBackTime !== 'number') {
        win._ftiLastBackTime = 0;
    }
    if (typeof win._ftiLastVoiceActionTime !== 'number') {
        win._ftiLastVoiceActionTime = 0;
    }

    function pushGuardState() {
        try {
            win.history.pushState({ ftiGuard: true, ts: Date.now() }, '', win.location.href);
        } catch (e) {}
    }

    function showExitToast(msg) {
        try {
            const doc = win.document;
            let toast = doc.getElementById('fti-back-toast');
            if (!toast) {
                toast = doc.createElement('div');
                toast.id = 'fti-back-toast';
                toast.style.cssText = [
                    'position:fixed',
                    'bottom:88px',
                    'left:50%',
                    'transform:translateX(-50%)',
                    'background:rgba(30,30,30,0.94)',
                    'color:#fff',
                    'padding:10px 14px',
                    'border-radius:8px',
                    'font-size:13px',
                    'font-weight:bold',
                    'z-index:99999',
                    'box-shadow:0 4px 12px rgba(0,0,0,0.35)',
                    'pointer-events:none',
                    'text-align:center',
                    'max-width:85vw'
                ].join(';');
                doc.body.appendChild(toast);
            }
            toast.innerText = msg;
            toast.style.display = 'block';
            clearTimeout(win._ftiBackToastTimer);
            win._ftiBackToastTimer = setTimeout(() => {
                toast.style.display = 'none';
            }, EXIT_WINDOW_MS);
        } catch (e) {}
    }

    function closeSidebarIfOpen() {
        try {
            const doc = win.document;
            const sidebar = doc.querySelector('section[data-testid="stSidebar"]');
            if (!sidebar) return false;
            const rect = sidebar.getBoundingClientRect();
            const isOpen = rect.width > 50 && rect.right > 50;
            if (!isOpen) return false;

            const collapseBtn =
                doc.querySelector('button[data-testid="stSidebarCollapseButton"]') ||
                doc.querySelector('[data-testid="stSidebar"] button[aria-label*="Close"]') ||
                doc.querySelector('[data-testid="stSidebar"] button[aria-label*="닫기"]') ||
                doc.querySelector('[data-testid="stSidebar"] button');

            if (collapseBtn) {
                collapseBtn.click();
                return true;
            }
        } catch (e) {}
        return false;
    }

    if (!win._ftiBackGuardInstalled) {
        win._ftiBackGuardInstalled = true;

        win.addEventListener('popstate', function() {
            const now = Date.now();

            if (now - win._ftiLastVoiceActionTime <= VOICE_GRACE_MS) {
                pushGuardState();
                return;
            }

            const closedSidebar = closeSidebarIfOpen();
            if (closedSidebar) {
                pushGuardState();
                return;
            }

            if (now - win._ftiLastBackTime <= EXIT_WINDOW_MS) {
                win._ftiLastBackTime = 0;
                win.history.back();
                return;
            }

            win._ftiLastBackTime = now;
            pushGuardState();
            showExitToast('뒤로가기를 한 번 더 누르면 FTI를 나갑니다.');
        });

        let lastLtPressTime = 0;
        const DOUBLE_LT_WINDOW_MS = 450;

        win.document.addEventListener('keydown', function(e) {
            if (e.key === '<') {
                const now = Date.now();
                if (now - lastLtPressTime <= DOUBLE_LT_WINDOW_MS) {
                    lastLtPressTime = 0;
                    e.preventDefault();
                    e.stopPropagation();
                    win._ftiLastBackTime = 0;
                    win.history.back();
                } else {
                    lastLtPressTime = now;
                }
            }
        }, true);
    }

    setTimeout(pushGuardState, 100);
    setTimeout(pushGuardState, 400);
})();
</script>
"""
safe_html(back_guard_html, height=0)

# ---------------------------------------------------------
# [3] 질문 입력, 최신 응답 최상단 표시 및 이전 내용 하단 배치
# ---------------------------------------------------------
raw_prompt = st.chat_input(
    "파일 드래그, 캡처 붙여넣기, 음성 및 문자 질문 가능",
    accept_file="multiple",
    file_type=["png", "jpg", "jpeg", "webp", "mp4", "mov", "webm", "mp3", "wav", "m4a", "pdf", "csv", "txt", "xml", "st"]
)

if not st.session_state.get("messages") and not raw_prompt:
    banner_slot.markdown(
        """
        <div style="
            background: #f4f7f6;
            border-left: 5px solid #1e6b43;
            border-radius: 8px;
            padding: 16px 20px;
            margin-bottom: 16px;
        ">
            <div style="font-size: 1.15rem; font-weight: 800; color: #1e6b43; letter-spacing: -0.02em; margin-bottom: 2px;">
                한단제어기술
            </div>
            <div style="font-size: 2.0rem; font-weight: 900; color: #1d4e89; letter-spacing: -0.03em; line-height: 1.2;">
                FA 인공지능 도우미
            </div>
            <div style="font-size: 0.92rem; font-weight: 500; color: #5b6b7c; margin-top: 6px;">
                현장 제어·PLC·모션·서보 FA 도우미 (FTI)
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

def render_file_badge(file_obj):
    """첨부 파일 미리보기(이미지 썸네일 / 문서 카드)"""
    if not file_obj:
        return
    fname = file_obj.name
    fsize_kb = len(file_obj.getvalue()) / 1024
    is_img = fname.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))

    if is_img:
        st.image(file_obj.getvalue(), width=220, caption=f"🖼️ {fname} ({fsize_kb:.1f}KB)")
    else:
        st.markdown(
            f"""
            <div style="display:inline-flex; align-items:center; gap:8px; background:#f0f4f9; border:1px solid #d2e3fc; border-radius:10px; padding:8px 12px; margin-bottom:8px; font-size:13px; color:#1f1f1f;">
                <span style="font-size:18px;">📄</span>
                <div>
                    <div style="font-weight:bold;">{fname}</div>
                    <div style="font-size:11px; color:#5f6368;">첨부됨 · {fsize_kb:.1f}KB</div>
                </div>
            </div>
            """,
            unsafe_allow_html=True
        )

latest_turn_area = st.container()
older_history_area = st.container()

if raw_prompt:
    allowed, limit_msg = check_usage_allowed()
    if not allowed:
        st.warning(limit_msg)
        st.stop()

    user_input = raw_prompt.text or ""
    active_file = list(raw_prompt.files) if raw_prompt.files else []

    if not user_input and active_file:
        user_input = "이 첨부 파일을 분석하고 문제점이나 핵심 내용을 설명해 줘."

    is_voice_query = False
    if user_input.startswith("[VOICE]"):
        is_voice_query = True
        user_input = user_input.replace("[VOICE]", "", 1).strip()

    corrected_input = apply_fa_corrections(user_input)

    file_names = ", ".join(f"`{f.name}`" for f in active_file)
    file_label = f"📎 **첨부 파일 ({len(active_file)}개):** {file_names}\n\n" if active_file else ""
    st.session_state.messages.append({"role": "user", "content": file_label + corrected_input})

    with latest_turn_area:
        st.markdown('<div id="fti-top-anchor" style="scroll-margin-top: 20px;"></div>', unsafe_allow_html=True)
        with st.chat_message("user"):
            if active_file:
                for f in active_file:
                    render_file_badge(f)
            st.markdown(corrected_input)

        spinner_msg = f"📎 첨부 파일 {len(active_file)}개를 함께 분석하고 있습니다..." if active_file else "FTI가 대답을 찾고 있습니다..."
        with st.chat_message("assistant"):
            with st.spinner(spinner_msg):
                answer_text = ask_gemini_rest(corrected_input, api_key, uploaded_file=active_file, is_voice=is_voice_query)

            _render_assistant_content(answer_text)

            # 답변 출력 직후부터 음성 생성 완료 시점까지 상단 고정 (사용자 터치 시 즉시 해제)
            safe_html(f"""
            <!-- force_top_lock_{time.time()} -->
            <script>
            (function() {{
                const pWin = window.parent || window;
                const doc = pWin.document;
                if (!doc) return;

                if (pWin._ftiTopLockTimer) {{
                    clearInterval(pWin._ftiTopLockTimer);
                }}

                let userTouched = false;
                const releaseLock = () => {{
                    userTouched = true;
                    if (pWin._ftiTopLockTimer) {{
                        clearInterval(pWin._ftiTopLockTimer);
                        pWin._ftiTopLockTimer = null;
                    }}
                }};

                pWin.addEventListener('touchstart', releaseLock, {{ passive: true, once: true }});
                pWin.addEventListener('wheel', releaseLock, {{ passive: true, once: true }});

                function goTop() {{
                    if (userTouched) return;
                    try {{
                        const ta = doc.querySelector('textarea[data-testid="stChatInputTextArea"]');
                        if (ta && doc.activeElement === ta) ta.blur();
                        doc.querySelectorAll('*').forEach((el) => {{
                            if (el.scrollTop > 0) el.scrollTop = 0;
                        }});
                        if (doc.scrollingElement) doc.scrollingElement.scrollTop = 0;
                        doc.documentElement.scrollTop = 0;
                        doc.body.scrollTop = 0;
                        pWin.scrollTo(0, 0);
                    }} catch (e) {{}}
                }}

                goTop();
                const start = Date.now();
                pWin._ftiTopLockTimer = setInterval(() => {{
                    if (userTouched || Date.now() - start > 6000) {{
                        clearInterval(pWin._ftiTopLockTimer);
                        pWin._ftiTopLockTimer = null;
                        return;
                    }}
                    goTop();
                }}, 150);
            }})();
            </script>
            """, height=4)

            _render_assistant_content(answer_text)  # ← 위에서 잘라낸 1줄을 여기로 이동

            st.session_state.messages.append({"role": "assistant", "content": answer_text})
            save_turn_to_supabase(file_label + corrected_input, answer_text)
            if answer_text and not answer_text.startswith("⚠️"):
                increment_usage()

            if is_voice_query:
                next_turn = int(st.session_state.get("voice_turn_id", 0)) + 1
                st.session_state["voice_turn_id"] = next_turn
                voice_signature = f"{next_turn}::{hash(answer_text)}"
                if st.session_state.get("last_spoken_signature") != voice_signature:
                    st.session_state["last_spoken_signature"] = voice_signature
                    speak_answer_fast(answer_text)

    if len(st.session_state.messages) >= 4:
        st.markdown("---")

    render_chat_board(older_history_area, skip_latest_pair=True)
else:
    render_chat_board(older_history_area, skip_latest_pair=False)
    if st.session_state.pop("_scroll_top_once", False):
        safe_html(f"""
        <!-- restore_top_{time.time()} -->
        <script>
        (function() {{
            const pWin = window.parent || window;
            const doc = pWin.document;
            if (!doc) return;

            if (pWin._ftiRestoreTimer) clearInterval(pWin._ftiRestoreTimer);

            let touched = false;
            const release = () => {{
                touched = true;
                if (pWin._ftiRestoreTimer) {{
                    clearInterval(pWin._ftiRestoreTimer);
                    pWin._ftiRestoreTimer = null;
                }}
            }};
            pWin.addEventListener('touchstart', release, {{ passive: true, once: true }});
            pWin.addEventListener('wheel', release, {{ passive: true, once: true }});

            const goTop = () => {{
                if (touched) return;
                try {{
                    const ta = doc.querySelector('textarea[data-testid="stChatInputTextArea"]');
                    if (ta && doc.activeElement === ta) ta.blur();
                    doc.querySelectorAll('*').forEach((el) => {{
                        if (el.scrollTop > 0) el.scrollTop = 0;
                    }});
                    if (doc.scrollingElement) doc.scrollingElement.scrollTop = 0;
                    doc.documentElement.scrollTop = 0;
                    doc.body.scrollTop = 0;
                    pWin.scrollTo(0, 0);
                }} catch (e) {{}}
            }};

            goTop();
            const start = Date.now();
            pWin._ftiRestoreTimer = setInterval(() => {{
                if (touched || Date.now() - start > 3000) {{
                    clearInterval(pWin._ftiRestoreTimer);
                    pWin._ftiRestoreTimer = null;
                    return;
                }}
                goTop();
            }}, 150);
        }})();
        </script>
        """, height=4)

# 하단 채팅 입력창 전송 버튼 왼쪽에 마이크 아이콘 배치 (기존 ` 단축키 연동)
# 하단 채팅 입력창 전송 버튼 왼쪽에 마이크 아이콘 배치 (기존 voice-toggle-btn 직접 호출)
# 하단 채팅 입력창 전송 버튼 왼쪽에 마이크 아이콘 배치 (_ftiBackquoteHandler 직접 호출)
# 하단 채팅 입력창 전송 버튼 왼쪽에 마이크 아이콘 배치 (v4: 리런 시 자동 복구)
safe_html("""
<script>
(function() {
    const pWin = window.parent || window;
    const doc = pWin.document;
    if (!doc) return;

    function fireVoiceToggle() {
        if (typeof pWin._ftiBackquoteHandler === 'function') {
            pWin._ftiBackquoteHandler({
                key: '`',
                code: 'Backquote',
                keyCode: 192,
                which: 192,
                target: doc.body,
                preventDefault: function() {},
                stopPropagation: function() {}
            });
            return true;
        }
        return false;
    }

    function injectMicButton() {
        const submitBtn = doc.querySelector('button[data-testid="stChatInputSubmitButton"]');
        if (!submitBtn || !submitBtn.parentNode) return;

        const oldBtn = doc.getElementById('fti-inline-mic-btn');
        if (oldBtn && oldBtn.dataset.ver === 'v4') return;
        if (oldBtn) oldBtn.remove();

        const parent = submitBtn.parentNode;
        parent.style.display = 'flex';
        parent.style.alignItems = 'center';
        parent.style.gap = '6px';

        const micBtn = doc.createElement('button');
        micBtn.id = 'fti-inline-mic-btn';
        micBtn.dataset.ver = 'v4';
        micBtn.type = 'button';
        micBtn.title = '음성 입력 (1회: 시작 / 2회: 전송)';
        micBtn.style.cssText = `
            background: transparent;
            border: none;
            cursor: pointer;
            padding: 6px;
            border-radius: 50%;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            color: #222;
            transition: background 0.15s, color 0.15s;
        `;
        micBtn.innerHTML = `
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none"
                 stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <rect x="9" y="2" width="6" height="11" rx="3"></rect>
                <path d="M5 10v1a7 7 0 0 0 14 0v-1"></path>
                <line x1="12" y1="18" x2="12" y2="22"></line>
                <line x1="9" y1="22" x2="15" y2="22"></line>
            </svg>
        `;

        micBtn.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            if (fireVoiceToggle()) {
                pWin._ftiMicActive = !pWin._ftiMicActive;
                micBtn.style.color = pWin._ftiMicActive ? '#e53935' : '#222';
                micBtn.style.background = pWin._ftiMicActive ? 'rgba(229, 57, 53, 0.14)' : 'transparent';
            }
        });

        parent.insertBefore(micBtn, submitBtn);
    }

    // 기존 감시자 정리 후 새로 등록
    if (pWin._ftiMicObserverV4) {
        try { pWin._ftiMicObserverV4.disconnect(); } catch (e) {}
    }
    if (pWin._ftiMicTimerV4) {
        clearInterval(pWin._ftiMicTimerV4);
    }

    injectMicButton();
    pWin._ftiMicObserverV4 = new MutationObserver(injectMicButton);
    pWin._ftiMicObserverV4.observe(doc.body, { childList: true, subtree: true });
    pWin._ftiMicTimerV4 = setInterval(injectMicButton, 500);
})();
</script>
""", height=0)