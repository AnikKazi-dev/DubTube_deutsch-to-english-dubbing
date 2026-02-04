from __future__ import annotations

import json
import os
import re
import subprocess
import time
import tempfile
import wave
from pathlib import Path
from typing import Callable

import imageio_ffmpeg
from dotenv import load_dotenv
from yt_dlp import YoutubeDL

from app.hf import hf_asr_de, hf_translate_de_en, hf_tts_en


def _safe_name(text: str) -> str:
    text = re.sub(r"[^a-zA-Z0-9._-]+", "_", text).strip("_")
    return text[:120] if text else "video"


def _run(cmd: list[str], log: Callable[[str], None]) -> None:
    log(" ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout or "Command failed")


def _wav_duration_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate()
        return float(frames) / float(rate)


def _atempo_chain(ratio: float) -> str:
    """Build an atempo chain whose product equals ratio.

    atempo only supports [0.5, 2.0] per filter.
    ratio = input_duration / target_duration.
    """

    ratio = max(0.01, float(ratio))
    parts: list[float] = []
    while ratio > 2.0:
        parts.append(2.0)
        ratio /= 2.0
    while ratio < 0.5:
        parts.append(0.5)
        ratio /= 0.5
    parts.append(ratio)
    return ",".join([f"atempo={p:.6f}" for p in parts])


def _stretch_wav_to_duration(
    ffmpeg_exe: str,
    *,
    in_wav: Path,
    target_seconds: float,
    out_wav: Path,
    log: Callable[[str], None],
) -> None:
    target_seconds = max(0.05, float(target_seconds))
    in_seconds = max(0.05, _wav_duration_seconds(in_wav))
    ratio = in_seconds / target_seconds

    chain = _atempo_chain(ratio)
    # Ensure exact duration with apad+atrim
    filt = f"{chain},apad,atrim=0:{target_seconds:.6f}"
    _run(
        [
            ffmpeg_exe,
            "-y",
            "-i",
            str(in_wav),
            "-filter:a",
            filt,
            "-ac",
            "1",
            "-ar",
            "16000",
            str(out_wav),
        ],
        log,
    )


def _merge_ranges(ranges_ms: list[list[int]], *, merge_gap_ms: int) -> list[list[int]]:
    if not ranges_ms:
        return []
    ranges_ms = sorted(ranges_ms, key=lambda r: r[0])
    merged = [ranges_ms[0][:]]
    for s, e in ranges_ms[1:]:
        last = merged[-1]
        if s <= last[1] + merge_gap_ms:
            last[1] = max(last[1], e)
        else:
            merged.append([s, e])
    return merged


def _split_long_range(start_ms: int, end_ms: int, *, max_chunk_ms: int, overlap_ms: int) -> list[list[int]]:
    out: list[list[int]] = []
    cur = start_ms
    while cur < end_ms:
        nxt = min(end_ms, cur + max_chunk_ms)
        out.append([cur, nxt])
        if nxt >= end_ms:
            break
        cur = max(cur + (max_chunk_ms - overlap_ms), cur + 1)
    return out


def dub_youtube_video(
    url: str,
    out_dir: Path,
    hf_token: str | None,
    max_minutes: int,
    use_chrome_cookies: bool,
    cookies_file: Path | None,
    log: Callable[[str], None],
) -> Path:
    # Prefer .env, but allow .env.example as a fallback (some users keep their token there).
    env_path = Path(".env")
    example_env_path = Path(".env.example")
    loaded = load_dotenv(dotenv_path=env_path, override=False)
    if not loaded and example_env_path.exists():
        load_dotenv(dotenv_path=example_env_path, override=False)

    if not hf_token:
        hf_token = (os.environ.get("HF_TOKEN") or "").strip() or None
        if not hf_token:
            log(
                "HF_TOKEN is not set. The app will try unauthenticated inference, "
                "but you may hit strict rate limits. Create .env from .env.example and set HF_TOKEN=..."
            )

    asr_model = os.environ.get("HF_ASR_MODEL", "openai/whisper-large-v3-turbo")
    mt_model = os.environ.get("HF_TRANSLATE_MODEL", "Helsinki-NLP/opus-mt-de-en")
    tts_model = os.environ.get("HF_TTS_MODEL", "facebook/mms-tts-eng")

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()

    session_dir = out_dir / f"session_{int(time.time())}"
    session_dir.mkdir(parents=True, exist_ok=True)

    def _download_with_fallbacks() -> dict:
        base_opts: dict = {
            "format": "bestvideo+bestaudio/best",
            "merge_output_format": "mp4",
            "outtmpl": str(session_dir / "%(title)s.%(ext)s"),
            "ffmpeg_location": ffmpeg_exe,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "no_color": True,
            "retries": 3,
            "http_headers": {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                )
            },
        }

        attempts: list[tuple[str, dict]] = []

        # 0) If user provided a cookies.txt file, try it first (works even if Chrome is open)
        if cookies_file and cookies_file.exists():
            with_cookiefile = dict(base_opts)
            with_cookiefile["cookiefile"] = str(cookies_file)
            attempts.append(("cookiefile", with_cookiefile))

        # 1) Try browser cookies. Chrome can fail on Windows due to DPAPI/app-bound encryption,
        # so also try Edge/Firefox as fallbacks.
        if use_chrome_cookies:
            chrome_cookies = dict(base_opts)
            chrome_cookies["cookiesfrombrowser"] = ("chrome",)
            attempts.append(("chrome_cookies", chrome_cookies))

            edge_cookies = dict(base_opts)
            edge_cookies["cookiesfrombrowser"] = ("edge",)
            attempts.append(("edge_cookies", edge_cookies))

            firefox_cookies = dict(base_opts)
            firefox_cookies["cookiesfrombrowser"] = ("firefox",)
            attempts.append(("firefox_cookies", firefox_cookies))

        # 2) No cookies (works if YouTube allows it)
        no_cookies = dict(base_opts)
        attempts.append(("no_cookies", no_cookies))

        # 3) Alternate player clients (often bypass 403 without cookies)
        android_client = dict(no_cookies)
        android_client["extractor_args"] = {"youtube": ["player_client=android"]}
        attempts.append(("android_client", android_client))

        ios_client = dict(no_cookies)
        ios_client["extractor_args"] = {"youtube": ["player_client=ios"]}
        attempts.append(("ios_client", ios_client))

        tv_client = dict(no_cookies)
        tv_client["extractor_args"] = {"youtube": ["player_client=tv_embedded"]}
        attempts.append(("tv_client", tv_client))

        last_exc: Exception | None = None
        saw_403 = False
        for label, opts in attempts:
            try:
                with YoutubeDL(opts) as ydl:
                    return ydl.extract_info(url, download=True)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                msg = str(exc)
                msg_l = msg.lower()

                if "could not copy chrome cookie database" in msg_l:
                    log(
                        "Chrome cookies could not be read (cookie DB locked). "
                        "Close Chrome to enable cookies, or use a cookies.txt file, otherwise continuing without cookies…"
                    )
                    continue

                if "failed to decrypt with dpapi" in msg_l or "failed to load cookies" in msg_l:
                    log(
                        f"Browser cookies could not be decrypted/loaded using {label} (Windows DPAPI / cookie format). "
                        "Try a cookies.txt file, or sign in to YouTube in Firefox and retry, otherwise continuing without cookies…"
                    )
                    continue

                if "could not find firefox cookies database" in msg_l:
                    log(
                        "Firefox cookies database not found. Install Firefox (non-Store) and sign in to YouTube, "
                        "or use a cookies.txt file; continuing without Firefox cookies…"
                    )
                    continue

                # yt-dlp wraps these as DownloadError; message text varies by version
                if "HTTP Error 403" in msg or "403: Forbidden" in msg or "403 Forbidden" in msg:
                    saw_403 = True
                    log(f"YouTube returned 403 using {label}; trying next fallback…")
                    continue

                # Not a known transient/cookie issue; bubble up immediately.
                raise

        assert last_exc is not None

        if saw_403:
            if cookies_file and cookies_file.exists():
                log(
                    "All download fallbacks ended in HTTP 403, even with cookies. "
                    "Your cookies.txt may be expired or not logged-in for YouTube. Re-export it and retry."
                )
            else:
                log(
                    "All download fallbacks ended in HTTP 403. This video likely requires logged-in cookies. "
                    "Export a cookies.txt from a signed-in YouTube browser session and select it in the app (Cookies file)."
                )
        raise last_exc

    log("Downloading YouTube video…")
    info = _download_with_fallbacks()

    ydl_opts: dict = {
        "format": "bestvideo+bestaudio/best",
        "merge_output_format": "mp4",
        "outtmpl": str(session_dir / "%(title)s.%(ext)s"),
        "ffmpeg_location": ffmpeg_exe,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            )
        },
    }

    # Keep these opts for metadata/path resolution below (even though download is done)
    if use_chrome_cookies:
        ydl_opts["cookiesfrombrowser"] = ("chrome",)

    title = _safe_name(info.get("title") or "video")

    # yt-dlp may choose different ext; use requested_downloads when available
    video_path = None
    if isinstance(info, dict):
        requested = info.get("requested_downloads")
        if requested and isinstance(requested, list) and requested[0].get("filepath"):
            video_path = Path(requested[0]["filepath"]).with_suffix(".mp4")
        elif info.get("_filename"):
            video_path = Path(info["_filename"])

    if not video_path or not video_path.exists():
        # fallback: find newest mp4 in session dir
        mp4s = sorted(session_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not mp4s:
            raise FileNotFoundError("Could not find downloaded mp4")
        video_path = mp4s[0]

    log(f"Downloaded: {video_path.name}")

    audio_wav = session_dir / "audio_16k.wav"
    return _dub_from_video_path(
        video_path=video_path,
        title=title,
        out_dir=out_dir,
        session_dir=session_dir,
        hf_token=hf_token,
        max_minutes=max_minutes,
        asr_model=asr_model,
        mt_model=mt_model,
        tts_model=tts_model,
        ffmpeg_exe=ffmpeg_exe,
        log=log,
    )


def dub_local_video(
    video_path: Path,
    out_dir: Path,
    hf_token: str | None,
    max_minutes: int,
    log: Callable[[str], None],
) -> Path:
    # Prefer .env, but allow .env.example as a fallback (some users keep their token there).
    env_path = Path(".env")
    example_env_path = Path(".env.example")
    loaded = load_dotenv(dotenv_path=env_path, override=False)
    if not loaded and example_env_path.exists():
        load_dotenv(dotenv_path=example_env_path, override=False)

    if not hf_token:
        hf_token = (os.environ.get("HF_TOKEN") or "").strip() or None
        if not hf_token:
            log(
                "HF_TOKEN is not set. The app will try unauthenticated inference, "
                "but you may hit strict rate limits. Create .env from .env.example and set HF_TOKEN=..."
            )

    if not video_path.exists():
        raise FileNotFoundError(f"Local video not found: {video_path}")

    asr_model = os.environ.get("HF_ASR_MODEL", "openai/whisper-large-v3-turbo")
    mt_model = os.environ.get("HF_TRANSLATE_MODEL", "Helsinki-NLP/opus-mt-de-en")
    tts_model = os.environ.get("HF_TTS_MODEL", "facebook/mms-tts-eng")
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()

    session_dir = out_dir / f"session_{int(time.time())}"
    session_dir.mkdir(parents=True, exist_ok=True)

    title = _safe_name(video_path.stem)
    log(f"Using local video: {video_path.name}")

    return _dub_from_video_path(
        video_path=video_path,
        title=title,
        out_dir=out_dir,
        session_dir=session_dir,
        hf_token=hf_token,
        max_minutes=max_minutes,
        asr_model=asr_model,
        mt_model=mt_model,
        tts_model=tts_model,
        ffmpeg_exe=ffmpeg_exe,
        log=log,
    )


def _dub_from_video_path(
    *,
    video_path: Path,
    title: str,
    out_dir: Path,
    session_dir: Path,
    hf_token: str | None,
    max_minutes: int,
    asr_model: str,
    mt_model: str,
    tts_model: str,
    ffmpeg_exe: str,
    log: Callable[[str], None],
) -> Path:
    if not video_path.exists():
        raise FileNotFoundError(f"Video not found: {video_path}")

    log(f"Downloaded: {video_path.name}" if video_path.parent == session_dir else f"Input: {video_path.name}")

    # If max_minutes==0 we treat it as "full video" (no trimming)
    requested_seconds = max_minutes * 60 if max_minutes and max_minutes > 0 else 0

    audio_wav = session_dir / "audio_16k.wav"

    log("Extracting audio (mono 16k)…")
    extract_cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(video_path),
    ]
    if requested_seconds and requested_seconds > 0:
        extract_cmd += ["-t", str(requested_seconds)]
    extract_cmd += [
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        str(audio_wav),
    ]
    _run(extract_cmd, log)

    # Use extracted wav duration as the authoritative timeline for syncing.
    extracted_duration = _wav_duration_seconds(audio_wav)
    max_seconds = requested_seconds or int(extracted_duration)

    log("Transcribing German speech (online open-source ASR)…")
    sync_timing = (os.environ.get("DUB_SYNC_TIMING", "1").strip() or "1").lower() not in {"0", "false", "no"}

    if sync_timing:
        # We can't rely on HF word timestamps here, so align using silence-based segmentation.
        from pydub import AudioSegment, silence  # imported lazily

        AudioSegment.converter = ffmpeg_exe
        audio_full = AudioSegment.from_wav(str(audio_wav))
        duration_seconds = extracted_duration

        silence_thresh = float(os.environ.get("DUB_SILENCE_THRESH_DB", str(max(-45.0, audio_full.dBFS - 16.0))))
        min_silence_len = int(os.environ.get("DUB_MIN_SILENCE_MS", "450"))
        keep_silence = int(os.environ.get("DUB_KEEP_SILENCE_MS", "150"))
        max_chunk_ms = int(os.environ.get("DUB_MAX_CHUNK_MS", "12000"))
        overlap_ms = int(os.environ.get("DUB_CHUNK_OVERLAP_MS", "200"))

        nonsilent = silence.detect_nonsilent(
            audio_full,
            min_silence_len=min_silence_len,
            silence_thresh=silence_thresh,
        )
        nonsilent = _merge_ranges(nonsilent, merge_gap_ms=250)

        chunks_ms: list[list[int]] = []
        for s, e in nonsilent:
            s2 = max(0, s - keep_silence)
            e2 = min(len(audio_full), e + keep_silence)
            if (e2 - s2) > max_chunk_ms:
                chunks_ms.extend(_split_long_range(s2, e2, max_chunk_ms=max_chunk_ms, overlap_ms=overlap_ms))
            else:
                chunks_ms.append([s2, e2])

        if not chunks_ms:
            log("No speech segments detected; falling back to non-synced mode.")
            sync_timing = False
        else:
            log(f"Timing-sync enabled: {len(chunks_ms)} speech chunks")

            tmpdir = Path(tempfile.mkdtemp(prefix="ytdubber_chunks_", dir=str(session_dir)))
            aligned_wavs: list[tuple[Path, float]] = []
            de_parts: list[str] = []
            en_parts: list[str] = []
            seg_meta: list[dict] = []

            for i, (s_ms, e_ms) in enumerate(chunks_ms, start=1):
                seg_audio = audio_full[s_ms:e_ms]
                seg_seconds = max(0.05, (e_ms - s_ms) / 1000.0)

                in_wav = tmpdir / f"chunk_{i:04d}_in.wav"
                seg_audio.export(str(in_wav), format="wav")

                de = hf_asr_de(in_wav, token=hf_token, model=asr_model, log=log)
                de_parts.append(de)

                en = hf_translate_de_en(de, token=hf_token, model=mt_model, log=log)
                en_parts.append(en)

                tts_bytes = hf_tts_en(en, token=hf_token, model=tts_model, log=log)
                raw_wav = tmpdir / f"chunk_{i:04d}_tts.wav"
                raw_wav.write_bytes(tts_bytes)

                stretched = tmpdir / f"chunk_{i:04d}_stretched.wav"
                _stretch_wav_to_duration(ffmpeg_exe, in_wav=raw_wav, target_seconds=seg_seconds, out_wav=stretched, log=log)
                aligned_wavs.append((stretched, s_ms / 1000.0))

                seg_meta.append({"start": s_ms / 1000.0, "end": e_ms / 1000.0, "de": de, "en": en})

            (session_dir / "segments.json").write_text(json.dumps(seg_meta, indent=2), encoding="utf-8")

            log("Mixing aligned chunks into final audio…")
            base = AudioSegment.silent(duration=int(duration_seconds * 1000) + 250, frame_rate=16000)
            for wav_path, start_sec in aligned_wavs:
                seg = AudioSegment.from_wav(str(wav_path))
                base = base.overlay(seg, position=int(start_sec * 1000))

            dubbed_wav = session_dir / "dubbed_aligned.wav"
            base.export(str(dubbed_wav), format="wav")

            (session_dir / "transcript.de.txt").write_text("\n".join(de_parts).strip(), encoding="utf-8")
            (session_dir / "translation.en.txt").write_text("\n".join(en_parts).strip(), encoding="utf-8")

    if not sync_timing:
        german_text = hf_asr_de(audio_wav, token=hf_token, model=asr_model, log=log)
        (session_dir / "transcript.de.txt").write_text(german_text, encoding="utf-8")

        log("Translating German → English (online open-source MT)…")
        english_text = hf_translate_de_en(german_text, token=hf_token, model=mt_model, log=log)
        (session_dir / "translation.en.txt").write_text(english_text, encoding="utf-8")

        log("Generating English speech (TTS)…")
        tts_audio = hf_tts_en(english_text, token=hf_token, model=tts_model, log=log)
        dubbed_wav = session_dir / "dubbed.wav"
        dubbed_wav.write_bytes(tts_audio)

    log("Muxing dubbed audio into video…")
    output_video = session_dir / f"{title}_DUBBED_EN.mp4"
    mux_cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(video_path),
        "-i",
        str(dubbed_wav),
    ]

    # If we know the target duration, pad/trim audio to match and keep video intact.
    if max_seconds and max_seconds > 0:
        mux_cmd += [
            "-filter_complex",
            f"[1:a]apad,atrim=0:{max_seconds}[a]",
            "-map",
            "0:v:0",
            "-map",
            "[a]",
        ]
    else:
        mux_cmd += [
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
        ]

    mux_cmd += [
        "-c:v",
        "copy",
        "-c:a",
        "aac",
    ]

    if requested_seconds and requested_seconds > 0:
        mux_cmd += ["-t", str(requested_seconds)]

    mux_cmd += [str(output_video)]
    _run(mux_cmd, log)

    log("Wrote session metadata…")
    meta = {
        "input": str(video_path),
        "title": title,
        "max_minutes": max_minutes,
        "asr_model": asr_model,
        "translate_model": mt_model,
        "tts_model": tts_model,
        "output_video": str(output_video),
    }
    (session_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    return output_video

    log("Extracting audio (mono 16k)…")
    extract_cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(video_path),
    ]
    if max_seconds and max_seconds > 0:
        extract_cmd += ["-t", str(max_seconds)]
    extract_cmd += [
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        str(audio_wav),
    ]
    _run(extract_cmd, log)

    log("Transcribing German speech (online open-source ASR)…")
    sync_timing = (os.environ.get("DUB_SYNC_TIMING", "1").strip() or "1").lower() not in {"0", "false", "no"}

    if sync_timing:
        # We can't rely on HF word timestamps here (provider limitations), so we align
        # using silence-based segmentation on the original audio. This matches speech
        # timing much better than a single long TTS.
        from pydub import AudioSegment, silence  # imported lazily

        AudioSegment.converter = ffmpeg_exe
        audio_full = AudioSegment.from_wav(str(audio_wav))
        duration_seconds = float(max_seconds or 0) or float(video_duration or 0) or (len(audio_full) / 1000.0)

        silence_thresh = float(os.environ.get("DUB_SILENCE_THRESH_DB", str(max(-45.0, audio_full.dBFS - 16.0))))
        min_silence_len = int(os.environ.get("DUB_MIN_SILENCE_MS", "450"))
        keep_silence = int(os.environ.get("DUB_KEEP_SILENCE_MS", "150"))
        max_chunk_ms = int(os.environ.get("DUB_MAX_CHUNK_MS", "12000"))
        overlap_ms = int(os.environ.get("DUB_CHUNK_OVERLAP_MS", "200"))

        nonsilent = silence.detect_nonsilent(
            audio_full,
            min_silence_len=min_silence_len,
            silence_thresh=silence_thresh,
        )
        nonsilent = _merge_ranges(nonsilent, merge_gap_ms=250)

        # Pad ranges a bit, then split long ranges into smaller chunks for ASR.
        chunks_ms: list[list[int]] = []
        for s, e in nonsilent:
            s2 = max(0, s - keep_silence)
            e2 = min(len(audio_full), e + keep_silence)
            if (e2 - s2) > max_chunk_ms:
                chunks_ms.extend(_split_long_range(s2, e2, max_chunk_ms=max_chunk_ms, overlap_ms=overlap_ms))
            else:
                chunks_ms.append([s2, e2])

        if not chunks_ms:
            log("No speech segments detected; falling back to non-synced mode.")
        else:
            log(f"Timing-sync enabled: {len(chunks_ms)} speech chunks")

            tmpdir = Path(tempfile.mkdtemp(prefix="ytdubber_chunks_", dir=str(session_dir)))
            aligned_wavs: list[tuple[Path, float]] = []
            de_parts: list[str] = []
            en_parts: list[str] = []
            seg_meta: list[dict] = []

            for i, (s_ms, e_ms) in enumerate(chunks_ms, start=1):
                seg_audio = audio_full[s_ms:e_ms]
                seg_seconds = max(0.05, (e_ms - s_ms) / 1000.0)

                in_wav = tmpdir / f"chunk_{i:04d}_in.wav"
                seg_audio.export(str(in_wav), format="wav")

                de = hf_asr_de(in_wav, token=hf_token, model=asr_model, log=log)
                de_parts.append(de)

                en = hf_translate_de_en(de, token=hf_token, model=mt_model, log=log)
                en_parts.append(en)

                tts_bytes = hf_tts_en(en, token=hf_token, model=tts_model, log=log)
                raw_wav = tmpdir / f"chunk_{i:04d}_tts.wav"
                raw_wav.write_bytes(tts_bytes)

                stretched = tmpdir / f"chunk_{i:04d}_stretched.wav"
                _stretch_wav_to_duration(ffmpeg_exe, in_wav=raw_wav, target_seconds=seg_seconds, out_wav=stretched, log=log)
                aligned_wavs.append((stretched, s_ms / 1000.0))

                seg_meta.append({"start": s_ms / 1000.0, "end": e_ms / 1000.0, "de": de, "en": en})

            (session_dir / "segments.json").write_text(json.dumps(seg_meta, indent=2), encoding="utf-8")

            log("Mixing aligned chunks into final audio…")
            base = AudioSegment.silent(duration=int(duration_seconds * 1000) + 250, frame_rate=16000)
            for wav_path, start_sec in aligned_wavs:
                seg = AudioSegment.from_wav(str(wav_path))
                base = base.overlay(seg, position=int(start_sec * 1000))

            dubbed_wav = session_dir / "dubbed_aligned.wav"
            base.export(str(dubbed_wav), format="wav")

            (session_dir / "transcript.de.txt").write_text("\n".join(de_parts).strip(), encoding="utf-8")
            (session_dir / "translation.en.txt").write_text("\n".join(en_parts).strip(), encoding="utf-8")
            sync_timing = True

    if not sync_timing:
        german_text = hf_asr_de(audio_wav, token=hf_token, model=asr_model, log=log)
        (session_dir / "transcript.de.txt").write_text(german_text, encoding="utf-8")

        log("Translating German → English (online open-source MT)…")
        english_text = hf_translate_de_en(german_text, token=hf_token, model=mt_model, log=log)
        (session_dir / "translation.en.txt").write_text(english_text, encoding="utf-8")

        log("Generating English speech (online open-source TTS)…")
        tts_audio = hf_tts_en(english_text, token=hf_token, model=tts_model, log=log)
        dubbed_wav = session_dir / "dubbed.wav"
        dubbed_wav.write_bytes(tts_audio)

    log("Muxing dubbed audio into video…")
    output_video = session_dir / f"{title}_DUBBED_EN.mp4"
    mux_cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(video_path),
        "-i",
        str(dubbed_wav),
    ]

    # If we know the target duration (either user-limited or full video duration),
    # pad the audio with silence and trim to match so playback stays consistent.
    if max_seconds and max_seconds > 0:
        mux_cmd += [
            "-filter_complex",
            f"[1:a]apad,atrim=0:{max_seconds}[a]",
            "-map",
            "0:v:0",
            "-map",
            "[a]",
        ]
    else:
        mux_cmd += [
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
        ]

    mux_cmd += [
        "-c:v",
        "copy",
        "-c:a",
        "aac",
    ]

    # Only apply -t when the user asked for a limit.
    if requested_seconds and requested_seconds > 0:
        mux_cmd += ["-t", str(requested_seconds)]

    mux_cmd += [str(output_video)]
    _run(mux_cmd, log)

    log("Wrote session metadata…")
    meta = {
        "url": url,
        "title": info.get("title"),
        "max_minutes": max_minutes,
        "asr_model": asr_model,
        "translate_model": mt_model,
        "tts_model": tts_model,
        "output_video": str(output_video),
    }
    (session_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    return output_video
