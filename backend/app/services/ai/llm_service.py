"""Google Gemini integration with retry/backoff and automatic model fallback."""

import asyncio
import json
import logging
import queue as sync_queue
import sys
from typing import AsyncIterator, Callable, Optional

from google import genai
from google.genai import types

from app.core.config import settings
from app.services.ai.exceptions import LLMResponseParsingError, LLMServiceError

logger = logging.getLogger(__name__)

_client: Optional[genai.Client] = None

# Tried in order after settings.LLM_MODEL. A model a project cannot use (404) or
# that is overloaded is skipped. gemini-2.x is closed to new projects, so the
# current-generation models come first.
FALLBACK_MODELS = ["gemini-4-hydrogen", "gemini-3.6-flash", "gemini-3.5-flash-lite"]


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        if not settings.GEMINI_API_KEY:
            raise LLMServiceError(
                "GEMINI_API_KEY is not configured — set it in backend/.env"
            )
        _client = genai.Client(api_key=settings.GEMINI_API_KEY)
    return _client


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        try:
            first_newline = cleaned.index("\n")
            cleaned = cleaned[first_newline + 1:]
        except ValueError:
            cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3].rstrip()
    return cleaned


def _model_chain() -> list[str]:
    chain = [settings.LLM_MODEL]
    for fb in FALLBACK_MODELS:
        if fb != settings.LLM_MODEL:
            chain.append(fb)
    return chain


def _call_gemini_json(
    system_prompt: str,
    user_prompt: str,
    model: str,
    attachments: Optional[list[tuple[str, bytes]]] = None,
) -> str:
    client = _get_client()
    contents: list = []
    for label, pdf_bytes in attachments or []:
        contents.append(types.Part.from_text(text=f"Attached PDF: {label}"))
        contents.append(types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"))
    contents.append(types.Part.from_text(text=user_prompt))
    response = client.models.generate_content(
        model=model,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt,
            # Same claim + same documents must give the same decision on every run.
            temperature=settings.LLM_TEMPERATURE,
            seed=settings.LLM_SEED,
            max_output_tokens=settings.LLM_MAX_TOKENS,
            response_mime_type="application/json",
        ),
    )
    return response.text


def _call_gemini_text(system_prompt: str, user_prompt: str, model: str) -> str:
    client = _get_client()
    response = client.models.generate_content(
        model=model,
        contents=user_prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=0.3,
            max_output_tokens=settings.LLM_MAX_TOKENS,
        ),
    )
    return response.text


def _is_overloaded(error: Exception) -> bool:
    s = str(error).lower()
    return any(k in s for k in ["503", "unavailable", "overloaded", "high demand", "resource_exhausted", "429"])


def _is_transient(error: Exception) -> bool:
    s = str(error).lower()
    return any(k in s for k in ["timeout", "rate", "503", "500", "overloaded", "unavailable", "resource_exhausted", "deadline", "429"])


# Waits between full passes over the model chain when every model was rate-limited
# or overloaded (free-tier quotas reset within a minute).
BUSY_BACKOFF_SECONDS = (20, 40)


async def _retry_when_busy(call):
    for wait in (*BUSY_BACKOFF_SECONDS, None):
        try:
            return await call()
        except LLMServiceError as e:
            if wait is None or not _is_overloaded(e):
                raise
            logger.warning(f"All Gemini models busy or rate-limited; retrying in {wait}s")
            await asyncio.sleep(wait)


async def analyze(
    user_prompt: str,
    system_prompt: str,
    max_retries: int = 3,
    attachments: Optional[list[tuple[str, bytes]]] = None,
) -> dict:
    """Structured JSON analysis. Retries the whole model chain when every model is busy."""
    return await _retry_when_busy(lambda: _analyze_once(user_prompt, system_prompt, max_retries, attachments))


async def generate_text(user_prompt: str, system_prompt: str, max_retries: int = 3) -> str:
    return await _retry_when_busy(lambda: _generate_text_once(user_prompt, system_prompt, max_retries))


async def stream_text(
    user_prompt: str,
    system_prompt: str,
    on_chunk: Optional[Callable[[str], None]] = None,
) -> str:
    """Streamed text. Not retried here: the caller falls back to generate_text, which is."""
    return await _stream_text_once(user_prompt, system_prompt, on_chunk)


async def _analyze_once(
    user_prompt: str,
    system_prompt: str,
    max_retries: int = 3,
    attachments: Optional[list[tuple[str, bytes]]] = None,
) -> dict:
    """Send a prompt to Gemini and return the parsed JSON response.

    `attachments` are (label, pdf_bytes) pairs sent as PDF parts, used for scanned
    documents that have no extractable text.
    """
    errors: dict[str, str] = {}

    for model in _model_chain():
        for attempt in range(1, max_retries + 1):
            try:
                logger.info(f"Gemini JSON call attempt {attempt}/{max_retries} (model: {model})")
                print(f"[AI] Starting JSON analysis with model={model} (attempt {attempt}/{max_retries})", file=sys.stderr)
                content = await asyncio.to_thread(_call_gemini_json, system_prompt, user_prompt, model, attachments)
                if not content:
                    raise LLMResponseParsingError("Gemini returned empty response")
                cleaned = _strip_code_fences(content)
                try:
                    parsed = json.loads(cleaned)
                    if not isinstance(parsed, dict):
                        raise json.JSONDecodeError("expected a JSON object", cleaned[:50], 0)
                except json.JSONDecodeError as e:
                    raise LLMResponseParsingError(
                        f"Gemini response is not valid JSON: {e}\nRaw response: {content[:500]}"
                    )
                logger.info(f"Gemini call successful (model: {model})")
                print(f"[AI] JSON analysis succeeded with model={model}", file=sys.stderr)
                return parsed
            except LLMResponseParsingError:
                raise
            except Exception as e:
                errors[model] = str(e)[:160]
                if _is_overloaded(e):
                    logger.warning(f"Model {model} overloaded — trying next fallback")
                    break
                if _is_transient(e) and attempt < max_retries:
                    wait = 2 ** attempt
                    logger.warning(f"Transient error attempt {attempt}/{max_retries}: {e}. Retrying in {wait}s")
                    await asyncio.sleep(wait)
                else:
                    logger.error(f"Gemini error on model {model}: {e}")
                    break

    raise LLMServiceError(f"Gemini call failed on every model: {errors}")


async def _generate_text_once(user_prompt: str, system_prompt: str, max_retries: int = 3) -> str:
    """Send a prompt to Gemini and return raw text (used for draft responses)."""
    errors: dict[str, str] = {}

    for model in _model_chain():
        for attempt in range(1, max_retries + 1):
            try:
                logger.info(f"Gemini text call attempt {attempt}/{max_retries} (model: {model})")
                print(f"[AI] Starting text draft with model={model} (attempt {attempt}/{max_retries})", file=sys.stderr)
                content = await asyncio.to_thread(_call_gemini_text, system_prompt, user_prompt, model)
                if not content:
                    raise LLMServiceError("Gemini returned empty text response")
                logger.info(f"Gemini text call successful (model: {model})")
                print(f"[AI] Text draft succeeded with model={model}", file=sys.stderr)
                return content.strip()
            except Exception as e:
                errors[model] = str(e)[:160]
                if _is_overloaded(e):
                    logger.warning(f"Model {model} overloaded — trying next fallback")
                    break
                if _is_transient(e) and attempt < max_retries:
                    wait = 2 ** attempt
                    logger.warning(f"Transient error attempt {attempt}/{max_retries}: {e}. Retrying in {wait}s")
                    await asyncio.sleep(wait)
                else:
                    logger.error(f"Gemini error on model {model}: {e}")
                    break

    raise LLMServiceError(f"Gemini text call failed on every model: {errors}")


async def _stream_text_once(
    user_prompt: str,
    system_prompt: str,
    on_chunk: Optional[Callable[[str], None]] = None,
) -> str:
    """
    Stream text from Gemini, calling `on_chunk(text)` for each token batch.
    Returns the full concatenated text. Tries the model chain on overload errors.
    """
    errors: dict[str, str] = {}

    for model in _model_chain():
        try:
            print(f"[AI] Starting streamed draft with model={model}", file=sys.stderr)
            full = await _stream_one_model(model, system_prompt, user_prompt, on_chunk)
            print(f"[AI] Streamed draft succeeded with model={model}", file=sys.stderr)
            return full
        except Exception as e:
            errors[model] = str(e)[:160]
            if _is_overloaded(e) or _is_transient(e):
                logger.warning(f"Stream on {model} failed ({e}); trying next fallback")
                continue
            logger.error(f"Stream on {model} failed: {e}")
            break

    raise LLMServiceError(f"Gemini streaming failed on every model: {errors}")


async def _stream_one_model(
    model: str,
    system_prompt: str,
    user_prompt: str,
    on_chunk: Optional[Callable[[str], None]],
) -> str:
    """Run one streaming attempt for a specific model and return the full text."""
    q: sync_queue.Queue = sync_queue.Queue()
    SENTINEL = object()

    def producer() -> None:
        try:
            client = _get_client()
            stream = client.models.generate_content_stream(
                model=model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.3,
                    max_output_tokens=settings.LLM_MAX_TOKENS,
                ),
            )
            for chunk in stream:
                text = getattr(chunk, "text", None)
                if text:
                    q.put(text)
        except Exception as exc:
            q.put(exc)
        finally:
            q.put(SENTINEL)

    producer_task = asyncio.create_task(asyncio.to_thread(producer))

    full_parts: list[str] = []
    try:
        while True:
            item = await asyncio.to_thread(q.get)
            if item is SENTINEL:
                break
            if isinstance(item, Exception):
                raise item
            full_parts.append(item)
            if on_chunk is not None:
                try:
                    on_chunk(item)
                except Exception as cb_err:
                    logger.warning(f"on_chunk callback raised (non-fatal): {cb_err}")
    finally:
        await producer_task

    text = "".join(full_parts).strip()
    if not text:
        raise LLMServiceError("Gemini stream returned empty text")
    return text
