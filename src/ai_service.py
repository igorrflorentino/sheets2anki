"""Client of the AI providers behind the buttons AI Help, AI Ask and AI Checker.

It talks to the HTTP interfaces directly, because the libraries of the providers need
compiled packages that an add-on cannot ship. On phones and in the browser the cards
make the same calls themselves, in JavaScript (``_AI_JS_PROVIDERS`` in ``card_assets``):
what changes here has to change there too, and ``test_ai_service`` tests both.

Nothing here reads settings or touches Anki, so it can run on a worker thread.
"""

import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any
from typing import NamedTuple

_GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"
_CLAUDE_API = "https://api.anthropic.com/v1"
_OPENAI_API = "https://api.openai.com/v1"

_USER_AGENT = "Sheets2Anki (Anki add-on)"

_LIST_TIMEOUT = 30
# Nothing arrives until the whole answer is written, and models may think for minutes.
_ANSWER_TIMEOUT = 300
# Claude requires a limit, and what the model thinks counts towards it. The other
# providers use the limit of the model itself when none is given.
_CLAUDE_MAX_TOKENS = 16000

AI_SETTINGS = "Tools → Sheets2Anki → Configure AI Assistance"
_UNEXPECTED = "The reply is not in the expected format."
_HINTS = {
    401: f"Check the API key in {AI_SETTINGS}.",
    403: f"Check the API key in {AI_SETTINGS}.",
    404: f"Choose another model in {AI_SETTINGS}.",
}


class AIServiceError(Exception):
    """An AI provider did not answer. The message is meant for the user."""


# =============================================================================
# PRICES
# =============================================================================

# US dollars per million tokens (input, output) for short prompts, as published in
# December 2026. A model that is missing here is shown without a cost, not with a wrong
# one.
PRICING: dict[str, tuple[float, float]] = {
    "gemini-3.6-flash": (1.50, 7.50),  # from January 2027 on
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-pro": (2.00, 12.00),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3-flash": (0.50, 3.00),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "claude-fable-5-2": (8.00, 40.00),
    "claude-fable-5-1": (10.00, 50.00),
    "claude-fable-5": (10.00, 50.00),
    "claude-opus-5-6": (4.00, 20.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-sonnet-5-6": (2.00, 10.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.00, 5.00),
    "gpt-5.5": (5.00, 30.00),
    "gpt-5.4": (2.50, 15.00),
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.4-nano": (0.20, 1.25),
    "gpt-5.2": (1.75, 14.00),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-2024-05-13": (5.00, 15.00),
    "gpt-4o-mini": (0.15, 0.60),
}

# What may follow the name of a model without making it another model
_SNAPSHOT = re.compile(
    r"(-latest|-preview|-\d{3}|-\d{8}|-\d{4}-\d{2}-\d{2}|-preview-\d{2}-(\d{2}|\d{4}))$"
)


def get_pricing(model: str) -> tuple[float, float] | None:
    """Returns the price per million tokens (input, output), or None if unknown."""
    name = model.lower()
    return PRICING.get(name) or PRICING.get(_SNAPSHOT.sub("", name))


def calculate_cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """Returns the cost of an answer in US dollars, or None if the price is unknown."""
    price = get_pricing(model)
    if price is None:
        return None
    return (input_tokens * price[0] + output_tokens * price[1]) / 1_000_000


# =============================================================================
# REQUESTS
# =============================================================================


def _at(data: Any, *path: str | int) -> Any:
    """Returns what a JSON document has at a path of keys and positions, or None."""
    for step in path:
        try:
            data = data[step]
        except (KeyError, IndexError, TypeError):
            return None
    return data


def _describe_http_error(error: urllib.error.HTTPError) -> str:
    try:
        body = error.read().decode("utf-8", errors="replace")
    except (OSError, http.client.HTTPException):
        body = ""
    try:
        reply = json.loads(body)
    except ValueError:
        reply = None
    # Gemini wraps some errors in a list.
    reason = (
        _at(reply, "error", "message")
        or _at(reply, 0, "error", "message")
        or error.reason
    )
    message = f"API error ({error.code})" + (f": {reason}" if reason else "")
    return "\n".join(filter(None, [message, _HINTS.get(error.code)]))


def _request_json(
    url: str, headers: dict[str, str], timeout: int, payload: Any = None
) -> Any:
    """
    Sends a request, with a JSON payload if there is one, and returns the JSON reply.

    Raises:
        AIServiceError: No usable reply.
    """
    request = urllib.request.Request(
        url,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "User-Agent": _USER_AGENT,
            **headers,
        },
        method="GET" if payload is None else "POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as e:
        raise AIServiceError(_describe_http_error(e)) from e
    except (OSError, http.client.HTTPException) as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, TimeoutError):
            raise AIServiceError(
                f"The AI service did not answer within {timeout} seconds."
            ) from e
        raise AIServiceError(
            f"Connection error: {str(reason) or type(reason).__name__}"
        ) from e
    except ValueError as e:
        raise AIServiceError(_UNEXPECTED) from e


# =============================================================================
# PROVIDERS
# =============================================================================


class _Answer(NamedTuple):
    """What a model wrote."""

    text: str
    input_tokens: int
    output_tokens: int
    # The answer is incomplete, because the model reached its output limit
    truncated: bool = False
    # Why the model, or a filter of the provider, declined to answer; None if it did not
    declined: str | None = None


# Variants of the text models that speak or draw instead
_MEDIA_MODEL = re.compile(r"-(audio|image|live|realtime|transcribe|tts)\b")


def _gemini_headers(api_key: str) -> dict[str, str]:
    # Not in the address, which ends up in logs and error messages.
    return {"x-goog-api-key": api_key}


def _gemini_models(api_key: str) -> list[dict[str, str]]:
    url = f"{_GEMINI_API}/models?pageSize=1000"
    reply = _request_json(url, _gemini_headers(api_key), _LIST_TIMEOUT)
    models = []
    for model in _at(reply, "models") or []:
        model_id = model["name"].removeprefix("models/")
        methods = model.get("supportedGenerationMethods") or []
        if "generateContent" in methods and not _MEDIA_MODEL.search(model_id):
            name = model.get("displayName") or model_id
            models.append({"id": model_id, "name": name})
    return models


def _ask_gemini(model: str, api_key: str, prompt: str) -> _Answer:
    url = f"{_GEMINI_API}/models/{urllib.parse.quote(model, safe='')}:generateContent"
    payload = {"contents": [{"parts": [{"text": prompt}]}]}
    reply = _request_json(url, _gemini_headers(api_key), _ANSWER_TIMEOUT, payload)

    parts = _at(reply, "candidates", 0, "content", "parts") or []
    stop = _at(reply, "candidates", 0, "finishReason") or "STOP"
    declined = _at(reply, "promptFeedback", "blockReason")
    if not declined and stop not in ("STOP", "MAX_TOKENS"):
        declined = stop
    return _Answer(
        text="".join(p.get("text") or "" for p in parts if not p.get("thought")),
        input_tokens=_at(reply, "usageMetadata", "promptTokenCount") or 0,
        output_tokens=(_at(reply, "usageMetadata", "candidatesTokenCount") or 0)
        + (_at(reply, "usageMetadata", "thoughtsTokenCount") or 0),
        truncated=stop == "MAX_TOKENS",
        declined=declined,
    )


def _claude_headers(api_key: str) -> dict[str, str]:
    return {"x-api-key": api_key, "anthropic-version": "2023-06-01"}


def _claude_models(api_key: str) -> list[dict[str, str]]:
    url = f"{_CLAUDE_API}/models?limit=1000"
    reply = _request_json(url, _claude_headers(api_key), _LIST_TIMEOUT)
    return [
        {"id": model["id"], "name": model.get("display_name") or model["id"]}
        for model in _at(reply, "data") or []
    ]


def _ask_claude(model: str, api_key: str, prompt: str) -> _Answer:
    payload = {
        "model": model,
        "max_tokens": _CLAUDE_MAX_TOKENS,
        "messages": [{"role": "user", "content": prompt}],
    }
    url = f"{_CLAUDE_API}/messages"
    reply = _request_json(url, _claude_headers(api_key), _ANSWER_TIMEOUT, payload)

    blocks = _at(reply, "content") or []
    stop = _at(reply, "stop_reason")
    declined = None
    if stop == "refusal":
        declined = (
            _at(reply, "stop_details", "explanation")
            or _at(reply, "stop_details", "category")
            or ""
        )
    return _Answer(
        # Thinking blocks come before the text.
        text="".join(b.get("text") or "" for b in blocks if b.get("type") == "text"),
        input_tokens=_at(reply, "usage", "input_tokens") or 0,
        output_tokens=_at(reply, "usage", "output_tokens") or 0,
        truncated=stop in ("max_tokens", "model_context_window_exceeded"),
        declined=declined,
    )


# Text models of OpenAI, among everything else the key gives access to
_OPENAI_TEXT = re.compile(r"(ft:)?(gpt-|chatgpt-|o\d)")
# These only answer through another interface.
_OPENAI_OTHER = re.compile(r"-(codex|deep-research|instruct|pro)\b")


def _openai_headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _openai_models(api_key: str) -> list[dict[str, str]]:
    url = f"{_OPENAI_API}/models"
    reply = _request_json(url, _openai_headers(api_key), _LIST_TIMEOUT)
    models = [
        model
        for model in _at(reply, "data") or []
        if _OPENAI_TEXT.match(model["id"])
        and not _OPENAI_OTHER.search(model["id"])
        and not _MEDIA_MODEL.search(model["id"])
    ]
    models.sort(key=lambda model: model.get("created") or 0, reverse=True)
    return [{"id": model["id"], "name": model["id"]} for model in models]


def _ask_openai(model: str, api_key: str, prompt: str) -> _Answer:
    payload = {"model": model, "messages": [{"role": "user", "content": prompt}]}
    url = f"{_OPENAI_API}/chat/completions"
    reply = _request_json(url, _openai_headers(api_key), _ANSWER_TIMEOUT, payload)

    stop = _at(reply, "choices", 0, "finish_reason")
    declined = _at(reply, "choices", 0, "message", "refusal")
    if not declined and stop == "content_filter":
        declined = stop
    return _Answer(
        text=_at(reply, "choices", 0, "message", "content") or "",
        input_tokens=_at(reply, "usage", "prompt_tokens") or 0,
        output_tokens=_at(reply, "usage", "completion_tokens") or 0,
        truncated=stop == "length",
        declined=declined or None,
    )


class _Provider(NamedTuple):
    get_models: Callable[[str], list[dict[str, str]]]
    ask: Callable[[str, str, str], _Answer]


_PROVIDERS = {
    "gemini": _Provider(_gemini_models, _ask_gemini),
    "claude": _Provider(_claude_models, _ask_claude),
    "openai": _Provider(_openai_models, _ask_openai),
}


def _provider(service: str, api_key: str) -> _Provider:
    if service not in _PROVIDERS:
        raise AIServiceError(f"Unknown AI service: {service}")
    # Anything else cannot be sent, for example the "…" of a key that was shortened.
    if not re.fullmatch(r"[\x21-\x7e]+", api_key):
        raise AIServiceError(
            "The API key is missing or contains characters no key has. "
            f"Enter it again in {AI_SETTINGS}."
        )
    return _PROVIDERS[service]


def _read(func: Callable[..., Any], *args: str) -> Any:
    """Calls a function of a provider, whose reply may have any form."""
    try:
        return func(*args)
    except (AttributeError, KeyError, TypeError) as e:
        raise AIServiceError(_UNEXPECTED) from e


# =============================================================================
# PUBLIC API
# =============================================================================

_PLACEHOLDER = re.compile(
    r"\{\{(card_content|question)\}\}|\{(card_content|question)\}"
)


def build_prompt(template: str, card_content: str, question: str | None = None) -> str:
    """
    Fills in a prompt template.

    ``{card_content}`` and ``{question}`` may also be written with double braces. What
    the template does not mention is added at its end, so nothing gets lost.

    Args:
        question: What the user wants to know, for AI Ask.
    """
    values = {"card_content": card_content}
    if question is not None:
        values["question"] = question
    used = set()

    def fill(match: re.Match[str]) -> str:
        name = match[1] or match[2]
        if name not in values:
            return match[0]
        used.add(name)
        return values[name]

    # In one pass: braces in the card or the question are text, not placeholders.
    prompt = _PLACEHOLDER.sub(fill, template)
    if "card_content" not in used:
        prompt += f"\n\n{card_content}"
    if question is not None and "question" not in used:
        prompt += f"\n\nQuestion: {question}"
    return prompt


def get_available_models(service: str, api_key: str) -> list[dict[str, str]]:
    """
    Asks a provider which models can answer.

    Returns:
        Dicts with ``id`` and ``name``.

    Raises:
        AIServiceError: The provider gave no usable answer.
    """
    provider = _provider(service, api_key)
    models: list[dict[str, str]] = _read(provider.get_models, api_key)
    if not models:
        raise AIServiceError("The service offers no text models for this API key.")
    return models


def call_ai_api(service: str, model: str, api_key: str, prompt: str) -> dict[str, Any]:
    """
    Asks a model.

    Returns:
        A dict with ``text``, ``input_tokens``, ``output_tokens``, ``cost`` (None if the
        price is unknown) and ``truncated`` (whether the answer is incomplete).

    Raises:
        AIServiceError: There is no answer.
    """
    provider = _provider(service, api_key)
    if not model:
        raise AIServiceError(f"No model is selected. Choose one in {AI_SETTINGS}.")
    answer = _read(provider.ask, model, api_key, prompt)
    if answer.declined is not None:
        reason = f": {answer.declined}" if answer.declined else "."
        raise AIServiceError(f"The model declined to answer{reason}")
    if not answer.text.strip():
        raise AIServiceError(
            "The model used up its output limit before it wrote an answer. "
            "Try again, or choose another model."
            if answer.truncated
            else "The model returned an empty answer."
        )
    return {
        "text": answer.text,
        "input_tokens": answer.input_tokens,
        "output_tokens": answer.output_tokens,
        "cost": calculate_cost(model, answer.input_tokens, answer.output_tokens),
        "truncated": answer.truncated,
    }
