# DubTube

DubTube is a Windows desktop app that dubs **German → English** for:

- YouTube links (downloads with `yt-dlp`)
- Local video files (MP4/MKV/WEBM/etc.)

It:

- extracts the original audio
- transcribes German speech (online open-source ASR)
- translates German → English (online open-source MT)
- generates English speech (TTS)
- aligns the dubbed speech timing to the original video
- muxes the new audio back into the video and plays it in-app

## Screenshot

![DubTube screenshot](assets/screenshot.png)

## Requirements

- Windows 10/11
- Python 3.11+ (tested with Python 3.12)

## Quick start (run from source)

```powershell
python -m venv .venv
\.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Create your env file:

```powershell
Copy-Item .env.example .env
```

Set your Hugging Face token in `.env` (see the next section), then run:

```powershell
python -m app.main
```

## Hugging Face API token (step-by-step)

DubTube uses the Hugging Face Inference API via `huggingface_hub`.

1. Go to https://huggingface.co/settings/tokens
2. Click **New token**
3. Choose **Read** permissions
4. Create the token and copy it
5. Open `.env` and set:

```env
HF_TOKEN=hf_your_token_here
```

Important:

- Never commit your token. This repo ignores `.env` via `.gitignore`.
- Without a token, the app may still work but you’ll hit stricter rate limits.

## Using YouTube links (403 troubleshooting)

Some videos fail with **HTTP 403** unless you provide logged-in cookies.

Recommended approach (most reliable):

1. Sign in to YouTube in your browser.
2. Export a `cookies.txt` file (commonly via a browser extension like “Get cookies.txt”).
3. In DubTube, set **Cookies file** to your exported `cookies.txt`.

Notes:

- The “Use browser cookies” checkbox tries reading cookies from Chrome/Edge/Firefox automatically, but some Windows browser versions use encryption that `yt-dlp` can’t decrypt. In that case, `cookies.txt` is the fix.

## Configuration

Environment variables (in `.env`):

- `HF_PROVIDER` (default: `hf-inference`)
- `HF_ASR_MODEL` (default: `openai/whisper-large-v3-turbo`)
- `HF_TRANSLATE_MODEL` (default: `Helsinki-NLP/opus-mt-de-en`)
- `HF_TTS_MODEL` (default: `facebook/mms-tts-eng`)
- `DUB_USE_WINDOWS_TTS=1` to force Windows built-in TTS (recommended on Windows)

UI settings:

- **Max minutes**: set `0` for full video.

## Build an EXE (optional)

There’s a `build.ps1` script for packaging, but development runs directly from source:

```powershell
python -m app.main
```

## Legal / disclaimer

- Respect YouTube’s Terms of Service and copyright laws.
- Only download and dub content you have rights to use.

## License

MIT — see [LICENSE](LICENSE).
