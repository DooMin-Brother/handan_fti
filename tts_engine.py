import os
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

    txt = re.sub(r"```[\s\S]*?```", " ", txt)
    txt = txt.replace("**", "").replace("__", "").replace("`", "")
    txt = re.sub(r"^#{1,6}\s*", "", txt, flags=re.MULTILINE)

    # FA 전문 용어 한글 발음 치환 (대소문자 구분 없이 확실히 치환)
    fa_pronunciation_map = [
        (r"(?<![A-Za-z0-9_])EtherCAT(?![A-Za-z0-9_])", "이더캣"),
        (r"(?<![A-Za-z0-9_])PLCopen(?![A-Za-z0-9_])", "피엘씨오픈"),
        (r"(?<![A-Za-z0-9_])PROFINET(?![A-Za-z0-9_])", "프로피넷"),
        (r"(?<![A-Za-z0-9_])EtherNet/IP(?![A-Za-z0-9_])", "이더넷아이피"),
        (r"(?<![A-Za-z0-9_])CANopen(?![A-Za-z0-9_])", "캔오픈"),
        (r"(?<![A-Za-z0-9_])CANlink(?![A-Za-z0-9_])", "캔링크"),
        (r"(?<![A-Za-z0-9_])CODESYS(?![A-Za-z0-9_])", "코디시스"),
        (r"(?<![A-Za-z0-9_])Modbus(?![A-Za-z0-9_])", "모드버스"),
        (r"(?<![A-Za-z0-9_])SERVO(?![A-Za-z0-9_])", "서보"),
    ]
    for pattern, kor_pron in fa_pronunciation_map:
        txt = re.sub(pattern, kor_pron, txt, flags=re.IGNORECASE)

    # 괄호 안 긴 영문 대문자/코드성 설명 정리
    txt = re.sub(r"\([A-Za-z0-9_./\-\s]{18,}\)", " ", txt)

    # 괄호 안 긴 영문 대문자/코드성 설명 정리
    txt = re.sub(r"\([A-Za-z0-9_./\-\s]{18,}\)", " ", txt)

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
    return txt


def split_sentences_for_tts(
    clean_text: str,
    first_min_chars: int = 80,
    first_max_chars: int = 140,
    chunk_max_chars: int = 240,
) -> list[str]:
    """첫 조각은 빠르게 시작하고, 이후 조각은 240자 내외로 끊어 과도한 길이와 끊김을 줄임"""
    if not clean_text:
        return []

    raw_parts = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+|\n+", clean_text)
        if s and s.strip()
    ]
    if not raw_parts:
        raw_parts = [clean_text.strip()]

    chunks: list[str] = []
    buf = ""
    is_first_chunk = True

    for part in raw_parts:
        limit = first_max_chars if is_first_chunk else chunk_max_chars

        if len(part) > limit:
            if buf:
                chunks.append(buf)
                is_first_chunk = False
                buf = ""
            words = part.split()
            sub_buf = ""
            for w in words:
                cur_limit = first_max_chars if is_first_chunk else chunk_max_chars
                if not sub_buf:
                    sub_buf = w
                elif len(sub_buf) + 1 + len(w) <= cur_limit:
                    sub_buf = f"{sub_buf} {w}"
                else:
                    chunks.append(sub_buf)
                    is_first_chunk = False
                    sub_buf = w
            if sub_buf:
                if is_first_chunk and len(sub_buf) >= first_min_chars:
                    chunks.append(sub_buf)
                    is_first_chunk = False
                else:
                    buf = sub_buf
            continue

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
    except Exception as e:
        print(f"[TTS synthesize error]: {e}")
        return None


def speak_answer_fast(answer_text: str, voice: str = "ko-KR-SunHiNeural", rate: str = "+15%", volume: str = "+20%"):
    import time

    clean_txt = normalize_for_tts(answer_text)
    chunks = split_sentences_for_tts(clean_txt)
    if not chunks:
        return

    play_token = f"{int(time.time() * 1000)}_{os.getpid()}_{abs(hash(answer_text)) % 100000}"

    # 1. 첫 청크만 먼저 합성해 즉시 재생 시작
    first_mp3 = synthesize_edge_mp3(chunks[0], voice, rate, volume)
    if first_mp3:
        play_queued_mp3_chunks(
            [first_mp3],
            fallback_text=clean_txt,
            append=False,
            token=play_token,
        )
    else:
        play_queued_mp3_chunks(
            [],
            fallback_text=clean_txt,
            append=False,
            token=play_token,
        )
        return

    # 2. 첫 청크가 재생되는 동안 나머지 청크를 순서대로 합성해 큐 뒤에 이어 붙임
    for idx, chunk in enumerate(chunks[1:], start=1):
        try:
            mp3_bytes = synthesize_edge_mp3(chunk, voice, rate, volume)
            if mp3_bytes:
                play_queued_mp3_chunks(
                    [mp3_bytes],
                    fallback_text="",
                    append=True,
                    token=play_token,
                )
            else:
                print(f"[TTS chunk {idx} empty mp3]")
        except Exception as e:
            print(f"[TTS chunk {idx} synth error]: {e}")


def play_queued_mp3_chunks(
    mp3_list: list[bytes],
    fallback_text: str = "",
    height: int = 0,
    append: bool = False,
    token: str | None = None,
):
    """append=False면 새 재생 큐를 시작하고, append=True면 동일 token의 기존 큐 뒤에 새 조각을 이어 붙임"""
    b64_list = [base64.b64encode(b).decode("utf-8") for b in mp3_list if b]
    fallback_json = json.dumps(fallback_text or "")
    append_js = "true" if append else "false"
    token_json = json.dumps(token or "")

    html = f"""
    <script>
    (function() {{
        const pWin = window.parent || window;
        const chunksB64 = {json.dumps(b64_list)};
        const fallbackText = {fallback_json};
        const isAppend = {append_js};
        const incomingToken = {token_json} || (Date.now() + "_" + Math.random().toString(36).slice(2, 7));

        if (!isAppend) {{
            pWin._ftiActivePlayToken = incomingToken;
        }} else if (pWin._ftiActivePlayToken && incomingToken !== pWin._ftiActivePlayToken) {{
            return;
        }} else if (!pWin._ftiActivePlayToken) {{
            pWin._ftiActivePlayToken = incomingToken;
        }}

        const playToken = pWin._ftiActivePlayToken;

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

        function stopCurrentAudioOnly() {{
            try {{
                if (pWin._ftiCurrentAudio) {{
                    pWin._ftiCurrentAudio.onended = null;
                    pWin._ftiCurrentAudio.onerror = null;
                    pWin._ftiCurrentAudio.oncanplaythrough = null;
                    pWin._ftiCurrentAudio.pause();
                    pWin._ftiCurrentAudio.src = '';
                    pWin._ftiCurrentAudio = null;
                }}
            }} catch (e) {{}}
        }}

        function speakFallback(text) {{
            if (!text || !('speechSynthesis' in pWin)) return;
            try {{
                pWin.speechSynthesis.cancel();
                const parts = text.split(/(?<=[.!?])\\s+/).filter(Boolean);
                parts.forEach((s) => {{
                    const u = new pWin.SpeechSynthesisUtterance(s);
                    u.lang = 'ko-KR';
                    u.rate = 1.15;
                    pWin.speechSynthesis.speak(u);
                }});
            }} catch (e) {{
                console.warn("[TTS] fallback speechSynthesis failed:", e);
            }}
        }}

        if (!chunksB64 || chunksB64.length === 0) {{
            if (!isAppend && fallbackText) {{
                console.warn("[TTS] no mp3 chunks generated, using fallback");
                stopCurrentAudioOnly();
                speakFallback(fallbackText);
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
            if (pWin._ftiActivePlayToken !== playToken) {{
                return;
            }}
            stopCurrentAudioOnly();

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

            const currentIdx = startIdx;
            const nextIdx = startIdx + 1;
            const b64 = pWin._ftiQueuedChunks[currentIdx];
            const audio = new pWin.Audio("data:audio/mp3;base64," + b64);
            audio.preload = "auto";
            pWin._ftiCurrentAudio = audio;

            let advanced = false;
            const goNext = (reason) => {{
                if (advanced || pWin._ftiActivePlayToken !== playToken) return;
                advanced = true;
                if (reason) {{
                    console.warn("[TTS] chunk", currentIdx, "moved next due to:", reason);
                }}
                pWin._ftiQueueIndex = nextIdx;
                pWin._ftiResumeIndex = nextIdx;
                playFrom(nextIdx);
            }};

            audio.onended = function() {{
                goNext("");
            }};

            audio.onerror = function() {{
                goNext("audio.onerror");
            }};

            const playPromise = audio.play();
            if (playPromise && typeof playPromise.catch === 'function') {{
                playPromise.catch((err) => {{
                    console.warn("[TTS] play() rejected at chunk", currentIdx, err);
                    if (currentIdx === 0 && fallbackText) {{
                        pWin._ftiQueuePlaying = false;
                        speakFallback(fallbackText);
                    }} else {{
                        goNext("play_rejected");
                    }}
                }});
            }}
        }}

        pWin._ftiPlayFrom = playFrom;

        pWin._ftiPauseSpeechForVoice = function() {{
            try {{
                if (pWin._ftiCurrentAudio && !pWin._ftiCurrentAudio.paused) {{
                    pWin._ftiCurrentAudio.pause();
                    pWin._ftiResumeIndex = Math.max(0, pWin._ftiQueueIndex || 0);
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
            stopCurrentAudioOnly();
            try {{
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

        if (isAppend) {{
            pWin._ftiQueuedChunks = pWin._ftiQueuedChunks.concat(chunksB64);
            if (!pWin._ftiQueuePlaying && !pWin._ftiHasPausedSpeech) {{
                const safeStart = (typeof pWin._ftiQueueIndex === 'number' && pWin._ftiQueueIndex < pWin._ftiQueuedChunks.length)
                    ? pWin._ftiQueueIndex
                    : 0;
                playFrom(safeStart);
            }}
        }} else {{
            pWin._ftiQueuedChunks = chunksB64.slice();
            pWin._ftiQueueIndex = 0;
            pWin._ftiResumeIndex = 0;
            playFrom(0);
        }}
    }})();
    </script>
    """
    components.html(html, height=height, scrolling=False)