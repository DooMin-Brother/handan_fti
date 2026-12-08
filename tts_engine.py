import re
import json
import base64
import asyncio
import streamlit as st
import streamlit.components.v1 as components
from concurrent.futures import ThreadPoolExecutor

try:
    import edge_tts
    HAS_EDGE_TTS = True
except ImportError:
    HAS_EDGE_TTS = False


def normalize_for_tts(raw_text: str) -> str:
    """화면용 마크다운/기호/메타라인을 제거하고 음성 합성에 맞게 정제"""
    if not raw_text:
        return ""

    body_lines = [
        ln for ln in raw_text.splitlines()
        if ln.strip()
        and ln.strip() != "---"
        and not ln.strip().startswith(("📚", "⚠️", "⏱️", "📌"))
    ]
    txt = "\n".join(body_lines)

    # 코드블록/인라인 코드/볼드/헤딩 정리
    txt = re.sub(r"```[\s\S]*?```", " ", txt)
    txt = txt.replace("**", "").replace("__", "").replace("`", "")
    txt = re.sub(r"^#{1,6}\s*", "", txt, flags=re.MULTILINE)

    # 범위/화살표/표·구분선 기호 자연어 변환
    txt = re.sub(r"([A-Za-z0-9가-힣._+()-]+)\s*[~～∼〜˜⁓∽]\s*([A-Za-z0-9가-힣._+()-]+)", r"\1에서 \2까지", txt)
    txt = re.sub(r"[~～∼〜˜⁓∽]", "에서 ", txt).replace("→", "에서 ")
    txt = re.sub(r"\+[-–—―─━－]+|[-–—―─━－=_*]{2,}|//+", " ", txt)
    txt = re.sub(r"[|│├└┌┐┘┤┬┴┼\[\]]", " ", txt)
    txt = re.sub(r"(?<!\S)\+(?!\S)", " ", txt)
    txt = txt.replace(";", " ").replace(":", " ")

    # 문장 경계 정리
    txt = re.sub(r"\s*\n+\s*", ". ", txt)
    txt = re.sub(r"\.{2,}", ".", txt)
    txt = re.sub(r"[ \t]{2,}", " ", txt).strip()
    return txt[:1200]


def split_sentences_for_tts(clean_text: str, first_min_chars: int = 170, first_max_chars: int = 200, chunk_max_chars: int = 280) -> list[str]:
    """첫 조각을 적당한 길이로 묶어 재생 중 공백을 줄이고, 이후 문장을 조각 분할"""
    if not clean_text:
        return []

    raw_parts = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean_text) if s.strip()]
    if not raw_parts:
        raw_parts = [clean_text]

    chunks: list[str] = []
    buf = ""
    is_first_chunk = True

    for part in raw_parts:
        limit = first_max_chars if is_first_chunk else chunk_max_chars
        if not buf:
            buf = part
        elif len(buf) + 1 + len(part) <= limit:
            buf = f"{buf} {part}"
        else:
            chunks.append(buf)
            is_first_chunk = False
            buf = part

        if is_first_chunk and len(buf) >= first_min_chars:
            chunks.append(buf)
            is_first_chunk = False
            buf = ""

    if buf:
        chunks.append(buf)

    return chunks


@st.cache_data(show_spinner=False, ttl=3600, max_entries=64)
def synthesize_edge_mp3(text: str, voice: str = "ko-KR-SunHiNeural", rate: str = "+15%", volume: str = "+20%") -> bytes | None:
    """단일 문장/청크를 edge-tts로 MP3 바이트로 합성하고 캐싱"""
    if not HAS_EDGE_TTS or not text.strip():
        return None

    async def _run():
        comm = edge_tts.Communicate(text, voice=voice, rate=rate, volume=volume)
        out = bytearray()
        async for item in comm.stream():
            if item["type"] == "audio":
                out.extend(item["data"])
        return bytes(out) if out else None

    try:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(_run())
        finally:
            loop.close()
    except Exception:
        return None


def play_queued_mp3_chunks(mp3_list: list[bytes], fallback_text: str = "", height: int = 0):
    """이미 재생 중인 조각은 유지하고, 새로 추가된 뒤쪽 MP3 조각만 이어서 큐 재생"""
    b64_list = [base64.b64encode(b).decode("utf-8") for b in mp3_list if b]
    fallback_json = json.dumps(fallback_text or "")

    html = f"""
    <script>
    (function() {{
        const pWin = window.parent || window;
        const chunksB64 = {json.dumps(b64_list)};
        const fallbackText = {fallback_json};

        document.addEventListener('keydown', function(e) {{
            if ((e.code === 'Backquote' || e.key === '`' || e.keyCode === 192) && window.parent && typeof window.parent._ftiBackquoteHandler === 'function') {{
                e.preventDefault();
                e.stopPropagation();
                if (typeof e.stopImmediatePropagation === 'function') {{
                    e.stopImmediatePropagation();
                }}
                if (e.repeat) return;
                window.parent._ftiBackquoteHandler(e);
            }}
        }}, true);

        if (!chunksB64 || chunksB64.length === 0) {{
            if (fallbackText && 'speechSynthesis' in pWin) {{
                pWin.speechSynthesis.cancel();
                const parts = fallbackText.split(/(?<=[.!?])\\s+/).filter(Boolean);
                parts.forEach((s) => {{
                    const u = new pWin.SpeechSynthesisUtterance(s);
                    u.lang = 'ko-KR';
                    u.rate = 1.2;
                    pWin.speechSynthesis.speak(u);
                }});
            }}
            return;
        }}

        if (!Array.isArray(pWin._ftiQueuedChunks)) {{
            pWin._ftiQueuedChunks = [];
            pWin._ftiQueueIndex = 0;
            pWin._ftiResumeIndex = 0;
            pWin._ftiQueuePlaying = false;
        }}

        function playFrom(startIdx) {{
            if (!Array.isArray(pWin._ftiQueuedChunks) || startIdx >= pWin._ftiQueuedChunks.length) {{
                pWin._ftiQueuePlaying = false;
                pWin._ftiCurrentAudio = null;
                pWin._ftiHasPausedSpeech = false;
                return;
            }}
            pWin._ftiQueueIndex = startIdx;
            pWin._ftiResumeIndex = startIdx;
            pWin._ftiQueuePlaying = true;
            pWin._ftiHasPausedSpeech = false;

            const currentIdx = pWin._ftiQueueIndex++;
            const b64 = pWin._ftiQueuedChunks[currentIdx];
            const audio = new pWin.Audio("data:audio/mp3;base64," + b64);
            audio.preload = "auto";
            pWin._ftiCurrentAudio = audio;

            audio.onended = function() {{
                pWin._ftiResumeIndex = pWin._ftiQueueIndex;
                playFrom(pWin._ftiQueueIndex);
            }};
            audio.onerror = function() {{
                pWin._ftiResumeIndex = pWin._ftiQueueIndex;
                playFrom(pWin._ftiQueueIndex);
            }};

            const playPromise = audio.play();
            if (playPromise && typeof playPromise.catch === 'function') {{
                playPromise.catch(() => {{}});
            }}
        }}

        pWin._ftiPlayFrom = playFrom;

        pWin._ftiPauseSpeechForVoice = function() {{
            try {{
                if (pWin._ftiCurrentAudio && !pWin._ftiCurrentAudio.paused) {{
                    pWin._ftiCurrentAudio.pause();
                    // 현재 재생 중이던 조각 인덱스부터 다시 이어 들을 수 있도록 보존
                    pWin._ftiResumeIndex = Math.max(0, (pWin._ftiQueueIndex || 1) - 1);
                    pWin._ftiHasPausedSpeech = true;
                }} else if (Array.isArray(pWin._ftiQueuedChunks) && pWin._ftiResumeIndex < pWin._ftiQueuedChunks.length) {{
                    pWin._ftiHasPausedSpeech = true;
                }}
                if (pWin.speechSynthesis && pWin.speechSynthesis.speaking) {{
                    pWin.speechSynthesis.cancel();
                    pWin._ftiHasPausedSpeech = true;
                }}
            }} catch (e) {{}}
            pWin._ftiQueuePlaying = false;
        }};

        pWin._ftiResumeSpeechIfPaused = function() {{
            try {{
                if (pWin._ftiHasPausedSpeech && Array.isArray(pWin._ftiQueuedChunks) && pWin._ftiQueuedChunks.length > 0) {{
                    const targetIdx = Math.min(
                        Math.max(0, pWin._ftiResumeIndex || 0),
                        pWin._ftiQueuedChunks.length - 1
                    );
                    playFrom(targetIdx);
                    return true;
                }}
            }} catch (e) {{}}
            return false;
        }};

        pWin._ftiClearSpeechQueue = function() {{
            try {{
                if (pWin._ftiCurrentAudio) {{
                    pWin._ftiCurrentAudio.pause();
                    pWin._ftiCurrentAudio.src = '';
                    pWin._ftiCurrentAudio = null;
                }}
                if (pWin.speechSynthesis) {{
                    pWin.speechSynthesis.cancel();
                }}
            }} catch (e) {{}}
            pWin._ftiQueuedChunks = [];
            pWin._ftiQueueIndex = 0;
            pWin._ftiResumeIndex = 0;
            pWin._ftiQueuePlaying = false;
            pWin._ftiHasPausedSpeech = false;
        }};

        if (chunksB64.length > pWin._ftiQueuedChunks.length) {{
            const prevLen = pWin._ftiQueuedChunks.length;
            const newParts = chunksB64.slice(prevLen);
            pWin._ftiQueuedChunks = pWin._ftiQueuedChunks.concat(newParts);
            if (!pWin._ftiQueuePlaying && !pWin._ftiHasPausedSpeech) {{
                const safeStart = (typeof pWin._ftiQueueIndex === 'number' && pWin._ftiQueueIndex < pWin._ftiQueuedChunks.length)
                    ? pWin._ftiQueueIndex
                    : prevLen;
                playFrom(safeStart);
            }}
        }}
    }})();
    </script>
    """
    components.html(html, height=height, scrolling=False)


def speak_answer_fast(answer_text: str, voice: str = "ko-KR-SunHiNeural", rate: str = "+15%", volume: str = "+20%"):
    """새 답변 시작 시 이전 큐를 초기화하고 첫 조각 즉시 재생 뒤 나머지 조각을 이어 붙임"""
    clean_txt = normalize_for_tts(answer_text)
    chunks = split_sentences_for_tts(clean_txt)
    if not chunks:
        return

    reset_html = """
    <script>
    (function() {
        const pWin = window.parent || window;
        if (typeof pWin._ftiClearSpeechQueue === 'function') {
            pWin._ftiClearSpeechQueue();
        } else {
            try {
                if (pWin._ftiCurrentAudio) {
                    pWin._ftiCurrentAudio.pause();
                    pWin._ftiCurrentAudio.src = '';
                    pWin._ftiCurrentAudio = null;
                }
                if (pWin.speechSynthesis) {
                    pWin.speechSynthesis.cancel();
                }
            } catch (e) {}
            pWin._ftiQueuedChunks = [];
            pWin._ftiQueueIndex = 0;
            pWin._ftiResumeIndex = 0;
            pWin._ftiQueuePlaying = false;
            pWin._ftiHasPausedSpeech = false;
        }
    })();
    </script>
    """
    components.html(reset_html, height=0, scrolling=False)

    first_mp3 = synthesize_edge_mp3(chunks[0], voice=voice, rate=rate, volume=volume)
    if not first_mp3:
        play_queued_mp3_chunks([], fallback_text=clean_txt)
        return

    play_queued_mp3_chunks([first_mp3], fallback_text=clean_txt)

    if len(chunks) > 1:
        rest_results: list[bytes | None] = [None] * (len(chunks) - 1)
        with ThreadPoolExecutor(max_workers=min(2, len(chunks) - 1)) as executor:
            futures = {
                executor.submit(synthesize_edge_mp3, c, voice, rate, volume): idx
                for idx, c in enumerate(chunks[1:])
            }
            for fut, idx in futures.items():
                try:
                    b = fut.result(timeout=20)
                    rest_results[idx] = b if b else None
                except Exception as e:
                    print(f"[TTS chunk {idx + 1} error]: {e}")
                    rest_results[idx] = None

        all_mp3 = [first_mp3] + [b for b in rest_results if b]
        if len(all_mp3) > 1:
            play_queued_mp3_chunks(all_mp3, fallback_text=clean_txt)