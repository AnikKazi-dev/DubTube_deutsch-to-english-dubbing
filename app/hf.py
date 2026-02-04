from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from huggingface_hub import InferenceClient
from huggingface_hub.errors import BadRequestError, HfHubHTTPError


def _chunk_text(text: str, *, max_chars: int) -> list[str]:
    """Split text into chunks up to max_chars, preferring sentence boundaries."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []

    # Normalize whitespace a bit (keeps sentences readable, reduces token count)
    cleaned = " ".join(cleaned.split())

    # Very simple sentence splitting; good enough for German.
    # Keep punctuation with the sentence.
    parts: list[str] = []
    buf: list[str] = []
    for ch in cleaned:
        buf.append(ch)
        if ch in ".!?" or (ch == "\n"):
            s = "".join(buf).strip()
            if s:
                parts.append(s)
            buf = []
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)

    chunks: list[str] = []
    current = ""
    for sent in parts:
        if not current:
            current = sent
            continue
        if len(current) + 1 + len(sent) <= max_chars:
            current = current + " " + sent
        else:
            chunks.append(current)
            current = sent
    if current:
        chunks.append(current)

    # If any chunk is still too big (no punctuation / very long sentence), hard-split.
    final: list[str] = []
    for c in chunks:
        if len(c) <= max_chars:


            final.append(c)
        else:
            for i in range(0, len(c), max_chars):
                final.append(c[i : i + max_chars].strip())
    return [c for c in final if c]


def _translation_text_from_result(result) -> str:
    if isinstance(result, dict):
        if "translation_text" in result:
            return str(result["translation_text"]).strip()
        if "generated_text" in result:
            return str(result["generated_text"]).strip()
        if "text" in result:
            return str(result["text"]).strip()

    if isinstance(result, list) and result:
        # Some backends return a list of dicts
        first = result[0]
        if isinstance(first, dict) and "translation_text" in first:
            return str(first["translation_text"]).strip()

    return str(result).strip()


def _client(token: str | None) -> InferenceClient:
    # token can be None; but many models rate-limit heavily without one.
    # Newer huggingface_hub releases route requests via "providers"; if provider
    # auto-selection fails it can raise StopIteration (seen with TTS).
    provider = os.environ.get("HF_PROVIDER", "hf-inference")
    try:
        return InferenceClient(token=token, provider=provider)
    except TypeError:
        # Older huggingface_hub didn't accept provider kw.
        return InferenceClient(token=token)


def _windows_sapi_tts_wav_bytes(text: str) -> bytes:
    # Uses built-in Windows .NET speech synthesis. This avoids external providers
    # and keeps the app working when HF TTS models aren't available on the router.
    with tempfile.TemporaryDirectory(prefix="ytdubber_tts_") as td:
        tmpdir = Path(td)
        txt_path = tmpdir / "tts.txt"
        wav_path = tmpdir / "tts.wav"

        txt_path.write_text(text, encoding="utf-8")

        # Read text from file to avoid complex quoting.
        script = (
            "Add-Type -AssemblyName System.Speech; "
            f"$t = Get-Content -Raw -Encoding UTF8 '{str(txt_path).replace("'", "''")}'; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.SetOutputToWaveFile('{str(wav_path).replace("'", "''")}'); "
            "$s.Speak($t); "
            "$s.Dispose();"
        )

        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr or proc.stdout or "Windows TTS failed")

        return wav_path.read_bytes()


def hf_asr_de(
    audio_path: Path,
    *,
    token: str | None,
    model: str,
    log: Callable[[str], None],
) -> str:
    client = _client(token)

    # Prefer passing a path / file handle so the client can set a correct Content-Type
    # (sending raw bytes can lead to "Content type None not supported" on some backends).
    try:
        result = client.automatic_speech_recognition(audio=audio_path, model=model)
    except BadRequestError as e:
        # Retry using an explicit file handle (different hub versions/backends behave differently)
        if "Content type \"None\" not supported" not in str(e):


            raise
        log("ASR request rejected due to missing content-type; retrying with file handle...")
        with audio_path.open("rb") as f:
            try:
                result = client.automatic_speech_recognition(audio=f, model=model)
            except TypeError:
                # older hub versions use `file` kw
                result = client.automatic_speech_recognition(file=f, model=model)
    except TypeError:
        # older hub versions may not accept Path; use a binary handle
        with audio_path.open("rb") as f:
            try:
                result = client.automatic_speech_recognition(audio=f, model=model)
            except TypeError:
                result = client.automatic_speech_recognition(file=f, model=model)

    # result is usually a dict: {"text": "..."}
    if isinstance(result, dict) and "text" in result:
        return str(result["text"]).strip()

    # sometimes it may be a plain string
    return str(result).strip()


def hf_asr_de_words(
    audio_path: Path,
    *,
    token: str | None,
    model: str,
    log: Callable[[str], None],
) -> list[dict]:
    """Return word-level chunks with timestamps when supported by the backend.

    When supported (e.g. Whisper on HF router), response looks like:
      {"text": "...", "chunks": [{"text": "Hallo", "timestamp": [0.1, 0.4]}, ...]}
    We normalize to:
      [{"text": "Hallo", "start": 0.1, "end": 0.4}, ...]
    """

    client = _client(token)
    try:
        result = client.automatic_speech_recognition(
            audio=audio_path,
            model=model,
            extra_body={"return_timestamps": "word"},
        )
    except Exception as e:  # noqa: BLE001
        log(f"ASR timestamps unavailable ({type(e).__name__}); using non-synced mode.")
        return []

    if not (isinstance(result, dict) and isinstance(result.get("chunks"), list)):
        return []

    out: list[dict] = []
    for c in result["chunks"]:
        if not isinstance(c, dict):
            continue
        ts = c.get("timestamp")
        txt = (c.get("text") or "").strip()
        if (
            isinstance(ts, (list, tuple))
            and len(ts) == 2
            and isinstance(ts[0], (int, float))
            and isinstance(ts[1], (int, float))
            and txt
        ):
            out.append({"text": txt, "start": float(ts[0]), "end": float(ts[1])})
    return out


def hf_translate_de_en(
    text: str,
    *,
    token: str | None,
    model: str,
    log: Callable[[str], None],
) -> str:
    client = _client(token)

    cleaned = (text or "").strip()
    if not cleaned:
        return ""

    # Long transcripts often exceed model limits and return cryptic errors like
    # "index out of range in self". Chunk and translate piecewise.
    max_chars = int(os.environ.get("HF_TRANSLATE_MAX_CHARS", "900"))
    chunks = _chunk_text(cleaned, max_chars=max_chars)
    if len(chunks) > 1:
        log(f"Translating in {len(chunks)} chunks…")

    out_parts: list[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        try:
            result = client.translation(text=chunk, model=model)
        except BadRequestError as e:
            # If a chunk still fails, retry with smaller chunks.
            if "index out of range" in str(e).lower() and len(chunk) > 200:
                smaller = max(200, max_chars // 2)
                log(f"Translation chunk {idx} too large; retrying with smaller chunks ({smaller} chars)…")
                sub_chunks = _chunk_text(chunk, max_chars=smaller)
                for sub in sub_chunks:
                    sub_res = client.translation(text=sub, model=model)
                    out_parts.append(_translation_text_from_result(sub_res))
                continue
            raise

        out_parts.append(_translation_text_from_result(result))

    return "\n".join([p for p in out_parts if p]).strip()


def hf_tts_en(
    text: str,
    *,
    token: str | None,
    model: str,
    log: Callable[[str], None],
) -> bytes:
    # In this project we default to Windows TTS because HF router/provider support
    # for TTS models is often unavailable (StopIteration/404). You can force HF TTS
    # by setting DUB_USE_WINDOWS_TTS=0.
    use_windows = (os.environ.get("DUB_USE_WINDOWS_TTS", "1").strip() or "1").lower() not in {
        "0",
        "false",
        "no",
    }
    if use_windows:
        return _windows_sapi_tts_wav_bytes(text.strip())

    client = _client(token)

    clipped = text.strip()
    # HF TTS requests frequently have strict size limits and (in this environment)
    # HF router/provider support for TTS models is unreliable. For long text, go
    # directly to Windows TTS so we don't silently truncate the dub.
    if len(clipped) > 2000:
        log("TTS text is long; using Windows TTS to avoid truncation…")
        return _windows_sapi_tts_wav_bytes(clipped)

    try:
        audio = client.text_to_speech(text=clipped, model=model)
    except Exception as e:  # noqa: BLE001
        # On some environments, HF router/provider selection for TTS fails (StopIteration)
        # or the model isn't available on the provider (404). In that case, fall back
        # to Windows built-in TTS so the app still produces audio.
        if isinstance(e, StopIteration):
            log("HF TTS provider selection failed; using Windows TTS fallback…")
            return _windows_sapi_tts_wav_bytes(clipped)

        if isinstance(e, HfHubHTTPError) and "404" in str(e):
            log("HF TTS model not available on this provider; using Windows TTS fallback…")
            return _windows_sapi_tts_wav_bytes(clipped)

        # Try a secondary HF model, then fall back to Windows TTS.
        try:
            fallback = "espnet/kan-bayashi_ljspeech_vits"
            log(f"Primary TTS failed; trying fallback model: {fallback}")
            audio = client.text_to_speech(text=clipped, model=fallback)
        except Exception:  # noqa: BLE001
            log("HF TTS fallback model failed; using Windows TTS fallback…")
            return _windows_sapi_tts_wav_bytes(clipped)

    # `audio` may be raw bytes or a file-like object depending on hub version
    if isinstance(audio, (bytes, bytearray)):
        return bytes(audio)

    if hasattr(audio, "read"):
        return audio.read()

    # last resort
    if isinstance(audio, str):
        # Some backends may return a URL; fetch not implemented here.
        raise RuntimeError(f"TTS returned a string (unexpected): {audio[:120]}")

    return bytes(audio)
