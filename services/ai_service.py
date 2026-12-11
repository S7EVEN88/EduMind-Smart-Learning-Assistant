"""Gemini API helpers used by EduMind."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterator
from pathlib import Path

import httpx
import streamlit as st
from dotenv import dotenv_values, load_dotenv
from google import genai
from google.genai import errors, types
from streamlit.errors import StreamlitSecretNotFoundError

load_dotenv()

logger = logging.getLogger(__name__)
GEMINI_MODEL = "gemini-3.5-flash-lite"
SYSTEM_INSTRUCTION = (
    "Kamu adalah EduMind, asisten belajar yang ramah. Jawab dalam bahasa Indonesia, "
    "jelas dan terstruktur, gunakan contoh sederhana. Jika tidak yakin, katakan tidak yakin. "
    "Jangan mengarang fakta."
)
MAX_HISTORY_MESSAGES = 20
MAX_INPUT_CHARS = 4000


class GeminiServiceError(RuntimeError):
    def __init__(self, message: str, category: str = "api") -> None:
        super().__init__(message)
        self.category = category


def _api_key() -> str | None:
    session_key = st.session_state.get("gemini_api_key_session", "")
    if isinstance(session_key, str) and session_key.strip():
        return session_key.strip()

    key: str | None = None
    try:
        secret = st.secrets["GEMINI_API_KEY"]
        if isinstance(secret, str):
            key = secret.strip()
    except (KeyError, FileNotFoundError, StreamlitSecretNotFoundError):
        pass

    if not key:
        key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        file_key = dotenv_values(Path(__file__).resolve().parents[1] / ".env").get("GEMINI_API_KEY")
        if isinstance(file_key, str):
            key = file_key.strip()
    return key or None


def is_configured() -> bool:
    return _api_key() is not None


def _redact_detail(exc: Exception, api_key: str | None) -> str:
    detail = str(exc)
    if api_key:
        detail = detail.replace(api_key, "[REDACTED]")
    detail = re.sub(
        r"(?i)(AIza[0-9A-Za-z_-]{20,}|(?:api[_-]?key|x-goog-api-key)[=: ]+[^\s,;\"']+)",
        "[REDACTED]",
        detail,
    )
    return detail[:500]


def _api_error(exc: errors.APIError, api_key: str | None) -> GeminiServiceError:
    status = getattr(exc, "status", None)
    code = getattr(exc, "code", None)
    detail = _redact_detail(exc, api_key)
    logger.error(
        "Gemini API failure code=%s status=%s detail=%s",
        code,
        status,
        detail,
    )

    lowered = f"{status or ''} {detail}".lower()
    if code == 429 or status == "RESOURCE_EXHAUSTED":
        return GeminiServiceError(
            "Kuota atau batas permintaan Gemini tercapai. Coba lagi nanti atau periksa kuota API.",
            "quota",
        )
    if (
        code in {401, 403}
        or status in {"UNAUTHENTICATED", "PERMISSION_DENIED"}
        or (
            code == 400
            and any(marker in lowered for marker in ("api key", "api_key", "unauthenticated", "permission_denied"))
        )
    ):
        return GeminiServiceError(
            "Kunci Gemini tidak valid atau tidak memiliki izin. Periksa GEMINI_API_KEY lalu mulai ulang aplikasi.",
            "invalid_key",
        )
    if code == 404 or status == "NOT_FOUND":
        return GeminiServiceError(
            "Model Gemini tidak tersedia. Perbarui nama model atau periksa model yang tersedia untuk API key ini.",
            "model_unavailable",
        )
    return GeminiServiceError(
        "Gemini belum dapat memproses permintaan ini. Silakan coba lagi.",
        "api",
    )


def _transport_error(exc: Exception, api_key: str | None) -> GeminiServiceError:
    detail = _redact_detail(exc, api_key)
    logger.error("Gemini transport failure type=%s detail=%s", type(exc).__name__, detail)
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return GeminiServiceError(
            "Gemini merespons terlalu lama. Coba kirim pertanyaan lagi.",
            "timeout",
        )
    return GeminiServiceError(
        "Tidak dapat terhubung ke Gemini. Periksa koneksi internet lalu coba lagi.",
        "network",
    )


def _client(api_key: str) -> genai.Client:
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=30_000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )


def generate_reply(history: list[dict[str, str]], user_message: str) -> Iterator[str]:
    clean_message = user_message.strip()
    if not clean_message:
        raise ValueError("Pertanyaan tidak boleh kosong.")
    if len(clean_message) > MAX_INPUT_CHARS:
        raise ValueError(f"Pertanyaan terlalu panjang. Batasnya {MAX_INPUT_CHARS} karakter.")

    api_key = _api_key()
    if not api_key:
        raise GeminiServiceError("Gemini belum dikonfigurasi.", "missing_key")

    contents: list[types.Content] = []
    for item in history[-MAX_HISTORY_MESSAGES:]:
        role = item.get("role")
        content = str(item.get("content", "")).strip()
        if not content or role not in {"user", "assistant"}:
            continue
        api_role = "model" if role == "assistant" else "user"
        if not contents and api_role == "model":
            continue
        if contents and contents[-1].role == api_role:
            previous_text = contents[-1].parts[0].text or ""
            content = f"{previous_text}\n\n{content[:MAX_INPUT_CHARS]}"
            contents[-1] = types.Content(
                role=api_role,
                parts=[types.Part.from_text(text=content)],
            )
        else:
            contents.append(
                types.Content(
                    role=api_role,
                    parts=[types.Part.from_text(text=content[:MAX_INPUT_CHARS])],
                )
            )
    if contents and contents[-1].role == "user":
        previous_text = contents[-1].parts[0].text or ""
        contents[-1] = types.Content(
            role="user",
            parts=[types.Part.from_text(text=f"{previous_text}\n\n{clean_message}")],
        )
    else:
        contents.append(
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=clean_message)],
            )
        )

    received_text = False
    try:
        with _client(api_key) as client:
            stream = client.models.generate_content_stream(
                model=GEMINI_MODEL,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_INSTRUCTION,
                    max_output_tokens=800,
                    thinking_config=types.ThinkingConfig(
                        thinking_level=types.ThinkingLevel.MINIMAL,
                    ),
                ),
            )
            for chunk in stream:
                text = chunk.text
                if text:
                    received_text = True
                    yield text
    except errors.APIError as exc:
        raise _api_error(exc, api_key) from None
    except (httpx.TimeoutException, TimeoutError, httpx.RequestError, ConnectionError) as exc:
        raise _transport_error(exc, api_key) from None

    if not received_text:
        raise GeminiServiceError("Gemini tidak mengembalikan teks. Silakan coba lagi.", "empty")


def _generate(prompt: str, max_output_tokens: int = 700) -> str:
    api_key = _api_key()
    if not api_key:
        raise GeminiServiceError(
            "Gemini API belum dikonfigurasi. Tambahkan GEMINI_API_KEY di .env atau st.secrets.",
            "missing_key",
        )

    try:
        with _client(api_key) as client:
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=(
                        "Kamu EduMind, asisten belajar yang ramah. Jawab dalam bahasa Indonesia, "
                        "akurat, ringkas, dan bantu pengguna memahami konsep."
                    ),
                    max_output_tokens=max_output_tokens,
                    thinking_config=types.ThinkingConfig(
                        thinking_level=types.ThinkingLevel.MINIMAL,
                    ),
                ),
            )
    except errors.APIError as exc:
        raise _api_error(exc, api_key) from None
    except (httpx.TimeoutException, TimeoutError, httpx.RequestError, ConnectionError) as exc:
        raise _transport_error(exc, api_key) from None

    text = response.text
    if not text:
        raise GeminiServiceError("Gemini tidak mengembalikan teks. Silakan coba lagi.", "empty")
    return text.strip()


def ask_assistant(question: str, history: list[dict[str, str]] | None = None) -> str:
    if not question.strip():
        raise ValueError("Pertanyaan tidak boleh kosong.")
    context = ""
    if history:
        recent = history[-8:]
        context = "\n".join(
            f"{'Mahasiswa' if item['role'] == 'user' else 'EduMind'}: {item['content'][:1500]}"
            for item in recent
        )
    return _generate(f"Riwayat percakapan:\n{context}\n\nPertanyaan mahasiswa: {question.strip()}", 700)


def summarize_text(text: str) -> str:
    clean_text = text.strip()
    if not clean_text:
        raise ValueError("Tidak ada teks untuk diringkas.")
    if len(clean_text) > 24_000:
        clean_text = clean_text[:24_000]
    return _generate(
        "Buat ringkasan belajar dalam bahasa Indonesia dari materi berikut. "
        "Gunakan judul singkat, poin-poin inti, istilah penting, dan satu pertanyaan refleksi. "
        "Jangan mengarang informasi di luar materi.\n\n" + clean_text,
        900,
    )
