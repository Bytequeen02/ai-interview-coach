
"""
LLM client wrapper.
 
This is the ONLY file in the project that knows we are using Google
Gemini. Every other module calls `generate(prompt)` and gets plain
text back. If you ever switch providers (OpenAI, Anthropic, etc.),
only this file needs to change.
 
Uses Gemini's REST API directly via httpx, so we don't need to
depend on a provider-specific SDK.
"""
 
import os
import time
 
import httpx
from dotenv import load_dotenv
 
load_dotenv()
 
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.6-flash-lite")
GEMINI_URL = (
    f"https://generativelanguage.googleapis.com/v1beta/models/"
    f"{GEMINI_MODEL}:generateContent"
)
 
TIMEOUT_SECONDS = 60
 
# Temporary problems on Gemini's side: too many requests, or the service is busy. Worth retrying.
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)
MAX_ATTEMPTS = 4
MAX_WAIT_SECONDS = 20
 
 
class LLMError(Exception):
    """Raised when the LLM call fails or returns something unusable."""
 
 
def _wait_seconds(response, attempt: int) -> float:
    """How long to wait before the next try. Uses Gemini's Retry-After header when it is there
    (capped), otherwise 2, 4, 8 ... seconds."""
    header = response.headers.get("Retry-After") if response is not None else None
    try:
        if header is not None:
            return max(1.0, min(float(header), MAX_WAIT_SECONDS))
    except (TypeError, ValueError):
        pass
    return min(2.0 * (2 ** (attempt - 1)), 10.0)
 
 
def is_configured() -> bool:
    """True if an API key is present. Lets routes/services decide
    whether to attempt an AI call or go straight to fallback data."""
    return bool(GEMINI_API_KEY)
 
 
def generate(prompt: str) -> str:
    """
    Send `prompt` to Gemini and return the raw text response.
 
    Raises LLMError on any failure (missing key, network error,
    non-200 response, empty/malformed response body). Callers are
    expected to catch LLMError and fall back to safe demo behavior —
    per project rules, we NEVER fake an AI result as if it were real.
    """
    if not GEMINI_API_KEY:
        raise LLMError("GEMINI_API_KEY is not set in the environment (.env).")
 
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            # Evaluation JSON (scores, strengths, feedback, improved answer, STAR) is long.
            # A low limit can cut it off in the middle and the parse then fails.
            "maxOutputTokens": 4096,
        },
    }
 
    # Gemini occasionally returns 503 (overloaded) or 429 (rate limited) under
    # normal load — these are transient, not real failures, so retry briefly
    # before giving up and falling back to demo data.
    max_attempts = MAX_ATTEMPTS
    last_error: str = ""
 
    for attempt in range(1, max_attempts + 1):
        try:
            response = httpx.post(
                GEMINI_URL,
                params={"key": GEMINI_API_KEY},
                json=payload,
                timeout=TIMEOUT_SECONDS,
            )
        except httpx.RequestError as exc:
            last_error = f"Network error calling Gemini: {exc}"
            if attempt < max_attempts:
                time.sleep(_wait_seconds(None, attempt))
                continue
            raise LLMError(last_error) from exc
 
        if response.status_code in RETRY_STATUS_CODES and attempt < max_attempts:
            last_error = f"Gemini API returned status {response.status_code} (transient), retrying..."
            wait = _wait_seconds(response, attempt)
            print(f"[LLM RETRY {attempt}/{max_attempts}] {last_error} Waiting {wait:g}s.")
            time.sleep(wait)
            continue
 
        if response.status_code != 200:
            raise LLMError(
                f"Gemini API returned status {response.status_code}: {response.text[:300]}"
            )
 
        try:
            data = response.json()
            candidate = data["candidates"][0]
            parts = candidate["content"]["parts"]
            # Join every text part (skipping any "thought" parts) instead of only the first.
            text = "".join(
                part.get("text", "")
                for part in parts
                if isinstance(part, dict) and not part.get("thought")
            )
        except (KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
            raise LLMError(f"Unexpected Gemini response shape: {exc}") from exc
 
        if candidate.get("finishReason") == "MAX_TOKENS":
            print("[LLM WARNING] Gemini stopped because it hit the output token limit; the JSON may be cut off.")
 
        if not text or not text.strip():
            raise LLMError("Gemini returned an empty response.")
 
        return text.strip()
 
    raise LLMError(last_error or "Gemini API failed after retries.")
 