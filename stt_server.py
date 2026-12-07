#!/usr/bin/env python3
"""
Companion OS - Unified Local Speech Server (Moonshine STT + Phonon 31M TTS)
Endpoints:
- GET  /health                  -> Health status and model readiness
- POST /v1/audio/transcriptions -> Moonshine ONNX STT (returns {"text": "..."})
- GET  /v1/audio/voices         -> List of available Phonon 31M TTS voices
- POST /v1/audio/speech         -> Phonon 31M TTS (returns audio/wav)
"""

import io
import os
import re
import subprocess
import tempfile
from contextlib import asynccontextmanager

import numpy as np
import soundfile as sf
from fastapi import FastAPI, UploadFile, File, Form, Request, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware

DIR = os.path.dirname(os.path.abspath(__file__))

# Global singleton instances loaded once at startup
moonshine_model = None
phonon_tts = None

DEFAULT_VOICE = "Freya"

# Known Phonon 31M English voices used as a static fallback when ptts.catalog_voices()
# is unavailable (e.g. model not yet downloaded). Order: female voices first.
_FALLBACK_VOICES = [
    "Freya", "Harper", "Maeve", "Zoey",   # female
    "Easton", "Liam", "Miles", "Owen",     # male
]


def _get_voices() -> list[str]:
    """Return available Phonon 31M English voices, deduplicated and sorted.

    ptts.catalog_voices() returns a list of plain dicts:
        {"name": "Freya", "language": "en", "voice_id": "...", "description": "..."}
    We extract "name", filter to English, deduplicate, then pin DEFAULT_VOICE first.
    """
    try:
        import ptts
        raw = ptts.catalog_voices()
        seen: set[str] = set()
        voices: list[str] = []
        for v in raw:
            # Each entry is a dict; fall back to attribute access for future-proofing
            if isinstance(v, dict):
                lang = v.get("language", "en")
                name = v.get("name", "")
            else:
                lang = getattr(v, "language", "en")
                name = getattr(v, "name", None) or getattr(v, "id", "") or ""
            name = name.strip()
            if not name or lang != "en":
                continue
            if name not in seen:
                seen.add(name)
                voices.append(name)
        if voices:
            voices = sorted(voices)
            if DEFAULT_VOICE in voices:
                voices.remove(DEFAULT_VOICE)
                voices.insert(0, DEFAULT_VOICE)
            for cv in reversed(_get_custom_voices()):
                if cv in voices:
                    voices.remove(cv)
                voices.insert(1 if DEFAULT_VOICE in voices else 0, cv)
            return voices
    except Exception as e:
        print(f"[!] ptts.catalog_voices() failed, using fallback list: {e}")
    fallback = list(_FALLBACK_VOICES)
    for cv in reversed(_get_custom_voices()):
        if cv not in fallback:
            fallback.insert(1, cv)
    return fallback


VOICES_DIR = os.path.join(DIR, "voices")


def _get_custom_voices() -> list[str]:
    """Return sorted voice names for any .safetensors files in voices/."""
    if not os.path.isdir(VOICES_DIR):
        return []
    names = [
        os.path.splitext(f)[0]
        for f in sorted(os.listdir(VOICES_DIR))
        if f.lower().endswith(".safetensors") and os.path.isfile(os.path.join(VOICES_DIR, f))
    ]
    return names


def _load_moonshine():
    global moonshine_model
    if moonshine_model is None:
        from moonshine_onnx import MoonshineOnnxModel
        print("Loading Moonshine ONNX (moonshine/tiny) on CPU...")
        moonshine_model = MoonshineOnnxModel(model_name="moonshine/tiny")
        print("Moonshine ONNX loaded successfully.")
    return moonshine_model


def _load_phonon():
    global phonon_tts
    if phonon_tts is None:
        import ptts
        print("Loading Phonon 31M (hf://gradium/phonon-31m-en, quant=q8) on CPU...")
        phonon_tts = ptts.TTS("hf://gradium/phonon-31m-en", lang="en", quant="q8")
        print("Phonon 31M loaded successfully.")
        for name in _get_custom_voices():
            path = os.path.join(VOICES_DIR, f"{name}.safetensors")
            try:
                phonon_tts.add_voice(name, path)
                print(f"[+] Loaded custom Phonon voice: {name} ({path})")
            except Exception as e:
                print(f"[!] Failed to load custom voice {name}: {e}")
    return phonon_tts


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Load STT and TTS singletons once at startup to minimize RAM churn."""
    try:
        _load_moonshine()
    except Exception as e:
        print(f"[!] Warning: Moonshine preload failed: {e}")
    try:
        _load_phonon()
    except Exception as e:
        print(f"[!] Warning: Phonon 31M preload failed: {e}")
    yield


app = FastAPI(title="Companion STT & TTS Server", version="3.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health_check():
    """Health check endpoint to verify server status and model readiness."""
    return {
        "status": "ok",
        "stt": moonshine_model is not None,
        "tts": phonon_tts is not None,
        "stt_engine": "moonshine-onnx",
        "tts_engine": "phonon-31m",
    }


def _to_16k_mono_wav(src_path: str) -> str:
    """Convert any incoming audio file (e.g. .webm) to 16kHz mono WAV for Moonshine."""
    wav_fd, wav_path = tempfile.mkstemp(suffix=".wav")
    os.close(wav_fd)
    cmd = [
        "ffmpeg", "-y", "-i", src_path,
        "-ar", "16000", "-ac", "1", "-f", "wav", wav_path,
    ]
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=15)
    if res.returncode != 0:
        if os.path.exists(wav_path):
            os.remove(wav_path)
        raise RuntimeError(f"ffmpeg conversion failed: {res.stderr.decode(errors='ignore')[:200]}")
    return wav_path


@app.post("/v1/audio/transcriptions")
async def transcribe_audio(
    file: UploadFile = File(...),
    model: str = Form("moonshine-1"),
):
    """
    OpenAI-compatible transcription endpoint.
    Receives an audio file (e.g., audio/webm) and returns {"text": "..."}.
    """
    if not file:
        raise HTTPException(status_code=400, detail="No file provided")

    m_model = _load_moonshine()
    print(f"[STT] Transcribing audio via engine=moonshine-onnx (model={model})")
    ext = os.path.splitext(file.filename or "")[1] or ".webm"

    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
        tmp_path = tmp.name
        tmp.write(await file.read())

    wav_path = None
    try:
        wav_path = _to_16k_mono_wav(tmp_path)
        audio, sr = sf.read(wav_path, dtype="float32")
        if audio.ndim > 1:
            audio = np.mean(audio, axis=1)
        if audio.size == 0:
            return {"text": ""}

        from moonshine_onnx import load_tokenizer
        tokens = m_model.generate(audio[None, :])
        tokenizer = load_tokenizer()
        text = tokenizer.decode_batch(tokens)[0].strip()
        return {"text": text}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Transcription failed: {str(e)}")
    finally:
        for p in (tmp_path, wav_path):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass


@app.get("/v1/audio/voices")
def list_voices():
    """List available Phonon 31M voices, built dynamically from ptts.catalog_voices()."""
    return {"voices": _get_voices(), "default": DEFAULT_VOICE}


# ── TTS text sanitizer ──────────────────────────────────────────────
_EMOJI_RE = re.compile(
    "["
    "\U0001F600-\U0001F64F"
    "\U0001F300-\U0001F5FF"
    "\U0001F680-\U0001F6FF"
    "\U0001F1E0-\U0001F1FF"
    "\U00002702-\U000027B0"
    "\U0000FE00-\U0000FE0F"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FA6F"
    "\U0001FA70-\U0001FAFF"
    "\U00002600-\U000026FF"
    "\U0000200D"
    "\U00002B50"
    "]+",
    flags=re.UNICODE,
)


def sanitize_tts_text(raw: str) -> str:
    """Strip stage-directions, markdown, URLs, emojis, and code blocks."""
    t = raw
    t = re.sub(r"```[\s\S]*?```", " ", t)
    t = re.sub(r"\*[^*]+\*", " ", t)
    t = re.sub(r"https?://\S+", " ", t)
    t = re.sub(r"[*#_~`|>\[\](){}\\\/]", " ", t)
    t = _EMOJI_RE.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


def _silent_wav(sample_rate: int = 24000, duration_s: float = 0.5) -> bytes:
    """Return a short silent WAV buffer."""
    silence = np.zeros(int(sample_rate * duration_s), dtype=np.float32)
    buf = io.BytesIO()
    sf.write(buf, silence, sample_rate, format="WAV")
    buf.seek(0)
    return buf.read()


@app.post("/v1/audio/speech")
async def generate_speech(request: Request):
    """
    OpenAI-compatible speech synthesis endpoint.
    Accepts JSON body: {"input": "text", "voice": "Freya", "speed": 1.0}
    Returns WAV audio binary (media_type: audio/wav).
    """
    try:
        body = await request.json()
    except Exception:
        body = {}

    raw_text = body.get("input") or body.get("text") or ""
    if not raw_text.strip():
        raise HTTPException(status_code=400, detail="Field 'input' or 'text' is required")

    text = sanitize_tts_text(raw_text)
    if not text:
        return Response(content=_silent_wav(), media_type="audio/wav")

    voice = body.get("voice") or DEFAULT_VOICE
    # Map legacy Kokoro voice IDs (af_*, am_*, bf_*, bm_*) to the default Phonon voice
    if voice.startswith(("af_", "am_", "bf_", "bm_")):
        voice = DEFAULT_VOICE

    try:
        speed = float(body.get("speed") or 1.0)
    except (TypeError, ValueError):
        speed = 1.0
    speed = max(0.5, min(2.0, speed))

    tts = _load_phonon()
    print(f"[TTS] Synthesizing speech via engine=phonon-31m (voice={voice}, speed={speed}, chars={len(text)})")

    try:
        chunks = []
        sample_rate = 24000
        with tts.stream(text, voice=voice) as audio_stream:
            sample_rate = getattr(audio_stream, "sample_rate", 24000)
            for pcm in audio_stream:
                chunks.append(np.asarray(pcm, dtype=np.float32))

        if not chunks:
            return Response(content=_silent_wav(sample_rate), media_type="audio/wav")

        samples = np.concatenate(chunks)
        if abs(speed - 1.0) > 0.01:
            new_len = max(1, int(len(samples) / speed))
            samples = np.interp(
                np.linspace(0, len(samples) - 1, new_len),
                np.arange(len(samples)),
                samples,
            ).astype(np.float32)
        # Pad with silence so Bluetooth earbuds don't clip the first word
        pre_silence = np.zeros(int(sample_rate * 0.35), dtype=np.float32)
        post_silence = np.zeros(int(sample_rate * 0.15), dtype=np.float32)
        samples = np.concatenate([pre_silence, samples, post_silence])

        wav_buf = io.BytesIO()
        sf.write(wav_buf, samples, sample_rate, format="WAV")
        wav_buf.seek(0)
        return Response(content=wav_buf.read(), media_type="audio/wav")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Speech synthesis failed: {str(e)}")
