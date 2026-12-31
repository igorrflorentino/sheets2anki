"""Tests of the clients for Gemini, Claude and OpenAI.

There are two: ``ai_service`` for computers, and JavaScript in the cards for phones. The
fixture ``ask`` runs a test with both of them, so they have to behave the same way.
"""

import http.client
import io
import json
import urllib.error
import urllib.request
from email.message import Message

import pytest

from src import card_assets
from src.ai_service import AIServiceError
from src.ai_service import build_prompt
from src.ai_service import calculate_cost
from src.ai_service import call_ai_api
from src.ai_service import get_available_models
from src.ai_service import get_pricing
from src.templates_and_definitions import generate_ai_assistance_js

pytestmark = pytest.mark.unit

GEMINI = {
    "candidates": [{"content": {"parts": [{"text": "Hello"}]}, "finishReason": "STOP"}],
    "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 20},
}
CLAUDE = {
    "content": [{"type": "text", "text": "Hello"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 100, "output_tokens": 20},
}
OPENAI = {
    "choices": [
        {"message": {"content": "Hello", "refusal": None}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 100, "completion_tokens": 20},
}
REPLIES = {"gemini": GEMINI, "claude": CLAUDE, "openai": OPENAI}


@pytest.fixture
def reply(web):
    """Queues the JSON reply of a provider."""

    def queue(data):
        web.respond(web.response(json.dumps(data), "application/json"))

    return queue


@pytest.fixture
def fail(web):
    """Queues an HTTP error of a provider."""

    def queue(code, body, reason="Error"):
        data = body if isinstance(body, str) else json.dumps(body)
        web.respond(
            urllib.error.HTTPError(
                "https://x", code, reason, Message(), io.BytesIO(data.encode())
            )
        )

    return queue


class Computer:
    """Asks with ``ai_service``."""

    check_key = "Check the API key in Tools → Sheets2Anki"
    check_model = "Choose another model in Tools → Sheets2Anki"

    def __call__(
        self, service="claude", model="some-model", api_key="key-123", prompt="Why?"
    ):
        return call_ai_api(service, model, api_key, prompt)

    def fill(self, template, content, question=None):
        """Returns the prompt made from a template."""
        return build_prompt(template, content, question)


class Phone:
    """Asks with the script of the cards, whose requests go through the same ``web``."""

    check_key = check_model = "Check the AI settings in Anki on your computer"

    def __init__(self, page):
        self._page = page
        # The same reply can be given in both ways, if the page hands over its requests.
        page.js("""
            var asked = null, reply = null, outcome = null;
            window.fetch = function(url, options) {
              asked = Object.assign({url: url}, options);
              return new Promise(function(resolve, reject) {
                reply = {resolve: resolve, reject: reject};
              });
            }; 1""")

    def __call__(self, service="claude", model="some-model", api_key="key-123", **kw):
        self._show(kw.get("prompt", "Why?"), "{card_content}", service, model, api_key)
        self._page.js("document.querySelector('#ai-help-btn').click()")
        return self._outcome()

    def fill(self, template, content, question=None):
        """Returns the prompt made from a template."""
        self._show(content, template, "claude", "some-model", "key-123")
        if question is None:
            self._page.js("document.querySelector('#ai-help-btn').click()")
        else:
            self._page.js(f"""
                var box = document.querySelector('#ai-ask-textarea');
                box.value = {json.dumps(question)};
                document.querySelector('.ai-ask-submit').click();""")
        body = json.loads(self._page.wait_for("asked").pop("body"))
        return body["messages"][0]["content"]

    def _show(self, content, template, service, model, api_key):
        script = generate_ai_assistance_js(
            mobile_enabled=True,
            service=service,
            model=model,
            api_key=api_key,
            prompt_help=template,
            prompt_ask=template,
        )
        self._page.show_answer(content + card_assets.AI_HELP_BUTTON_HTML + script)
        self._page.js("""
            asked = reply = outcome = null;
            window.sheets2ankiAIResponse = function(text, usage) {
              outcome = Object.assign({text: text}, usage);
            };
            window.sheets2ankiAIError = function(error) { outcome = error; }; 1""")

    def _outcome(self):
        if asked := self._page.js("asked"):
            self._answer(asked)
        outcome = self._page.wait_for("outcome")
        if isinstance(outcome, str):
            raise AIServiceError(outcome)
        return outcome

    def _answer(self, asked):
        request = urllib.request.Request(
            asked["url"], asked["body"].encode(), asked["headers"], method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=1) as response:
                body, status, reason = response.read().decode(), 200, "OK"
        except urllib.error.HTTPError as e:
            body, status, reason = e.read().decode(), e.code, e.reason
        except OSError as e:
            self._page.js(f"reply.reject(new TypeError({json.dumps(str(e.reason))}))")
            return
        options = json.dumps({"status": status, "statusText": reason})
        self._page.js(f"reply.resolve(new Response({json.dumps(body)}, {options}))")


@pytest.fixture(params=["computer", "phone"])
def ask(request):
    """Asks a model: ``ask("claude", model=..., api_key=..., prompt=...)``."""
    if request.param == "computer":
        return Computer()
    return Phone(request.getfixturevalue("card_page")(on_computer=False))


# =============================================================================
# PROMPTS
# =============================================================================


@pytest.mark.parametrize(
    "template, expected",
    [
        ("<card>{card_content}</card>", "<card>CARD</card>"),
        ("<card>{{card_content}}</card>", "<card>CARD</card>"),
        ("{card_content} {card_content}", "CARD CARD"),
        ("Explain this.", "Explain this.\n\nCARD"),
        # Not ours: left as it is
        ("{card_content} {question} {other} {}", "CARD {question} {other} {}"),
    ],
)
def test_prompt_contains_the_card(template, expected, ask):
    assert ask.fill(template, "CARD") == expected


@pytest.mark.parametrize(
    "template, expected",
    [
        ("{card_content}|{question}", "CARD|WHY"),
        ("{{question}}|{{card_content}}", "WHY|CARD"),
        # The user typed a question, so it may never get lost
        ("{card_content}", "CARD\n\nQuestion: WHY"),
        ("Answer {question}", "Answer WHY\n\nCARD"),
        ("Help me.", "Help me.\n\nCARD\n\nQuestion: WHY"),
    ],
)
def test_prompt_contains_the_question(template, expected, ask):
    assert ask.fill(template, "CARD", "WHY") == expected


def test_text_of_the_card_is_not_a_template(ask):
    # "$&" and "\\1" mean something in the replacement functions of the languages.
    prompt = ask.fill(
        "{card_content} / {question}", r"\1 $& $$x$$ {question}", "{card_content} $&?"
    )

    assert prompt == r"\1 $& $$x$$ {question} / {card_content} $&?"


def test_prompt_in_any_language(ask):
    template = "Não </script> <!-- 🤔 {{c1::x}} {{Front}} \\n\n{card_content}"

    assert ask.fill(template, "ação 🎉") == template[:-14] + "ação 🎉"


# =============================================================================
# PRICES
# =============================================================================


@pytest.mark.parametrize(
    "model, price",
    [
        ("claude-opus-5-6", (4.00, 20.00)),
        ("claude-opus-5", (5.00, 25.00)),
        ("claude-haiku-4-5-20251001", (1.00, 5.00)),
        ("gpt-4o", (2.50, 10.00)),
        ("gpt-4o-mini", (0.15, 0.60)),
        ("gpt-4o-mini-2024-07-18", (0.15, 0.60)),
        ("gpt-4o-2024-08-06", (2.50, 10.00)),
        ("gpt-4o-2024-05-13", (5.00, 15.00)),
        ("gemini-3-flash-preview", (0.50, 3.00)),
        ("gemini-2.5-flash-preview-05-20", (0.30, 2.50)),
        ("gemini-2.5-flash-lite-preview-09-2025", (0.10, 0.40)),
        ("Gemini-2.5-Flash-001", (0.30, 2.50)),
    ],
)
def test_price_of_a_model(model, price):
    assert get_pricing(model) == price


@pytest.mark.parametrize(
    "model",
    [
        "claude-opus-5-7",
        "claude-opus-6",
        "gpt-4",
        "gpt-4.2",
        "gpt-4o-audio",
        "ft:gpt-4o-mini:mine",
        "gemini-flash-latest",
        "",
    ],
)
def test_no_price_is_invented(model):
    assert get_pricing(model) is None
    assert calculate_cost(model, 1000, 1000) is None


def test_cost():
    assert calculate_cost("claude-opus-5-6", 1_000_000, 500_000) == pytest.approx(14)


# =============================================================================
# ANSWERS
# =============================================================================


@pytest.mark.parametrize("service", REPLIES)
def test_answer(service, reply, ask):
    reply(REPLIES[service])

    assert ask(service) == {
        "text": "Hello",
        "input_tokens": 100,
        "output_tokens": 20,
        "cost": None,
        "truncated": False,
    }


def test_answer_with_a_cost(reply, ask):
    reply(CLAUDE)

    answer = ask("claude", model="claude-opus-5-6")

    assert answer["cost"] == pytest.approx((100 * 4 + 20 * 20) / 1e6)


def test_request_to_gemini(web, reply, ask):
    reply(GEMINI)

    ask("gemini", model="gemini-x", api_key="secret", prompt="Não?")

    request = web.requests[0]
    assert request.get_method() == "POST"
    assert request.full_url == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-x"
        ":generateContent"
    )
    assert request.get_header("X-goog-api-key") == "secret"
    assert json.loads(request.data) == {"contents": [{"parts": [{"text": "Não?"}]}]}


def test_request_to_claude(web, reply, ask):
    reply(CLAUDE)

    ask("claude", model="claude-x", api_key="secret", prompt="Why?")

    request = web.requests[0]
    assert request.get_method() == "POST"
    assert request.full_url == "https://api.anthropic.com/v1/messages"
    assert request.get_header("X-api-key") == "secret"
    assert request.get_header("Anthropic-version") == "2023-06-01"
    body = json.loads(request.data)
    # Settings such as "temperature" are an error with current models.
    assert body.keys() == {"model", "max_tokens", "messages"}
    assert body["model"] == "claude-x"
    assert body["messages"] == [{"role": "user", "content": "Why?"}]


def test_request_to_openai(web, reply, ask):
    reply(OPENAI)

    ask("openai", model="gpt-x", api_key="secret", prompt="Why?")

    request = web.requests[0]
    assert request.get_method() == "POST"
    assert request.full_url == "https://api.openai.com/v1/chat/completions"
    assert request.get_header("Authorization") == "Bearer secret"
    # Neither "max_tokens" nor "temperature": reasoning models reject them.
    assert json.loads(request.data) == {
        "model": "gpt-x",
        "messages": [{"role": "user", "content": "Why?"}],
    }


@pytest.mark.parametrize("service", REPLIES)
def test_the_key_is_never_part_of_the_address(service, web, reply, ask):
    reply(REPLIES[service])

    ask(service, api_key="secret")

    assert "secret" not in web.requests[0].full_url


def test_gemini_thoughts_are_paid_for_but_not_shown(reply, ask):
    reply(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "Let me think", "thought": True},
                            {"text": "First. "},
                            {"text": "Second."},
                        ]
                    },
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 10,
                "candidatesTokenCount": 20,
                "thoughtsTokenCount": 300,
            },
        }
    )

    answer = ask("gemini")

    assert answer["text"] == "First. Second."
    assert answer["output_tokens"] == 320


def test_claude_thinks_before_it_answers(reply, ask):
    reply(
        {
            "content": [
                {"type": "thinking", "thinking": "", "signature": "x"},
                {"type": "text", "text": "The answer"},
            ],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 2},
        }
    )

    assert ask("claude")["text"] == "The answer"


def _stopped(service, text):
    """A reply that ends at the output limit."""
    if service == "gemini":
        part = {"parts": [{"text": text}]} if text else {"role": "model"}
        return {"candidates": [{"content": part, "finishReason": "MAX_TOKENS"}]}
    if service == "claude":
        content = [{"type": "thinking", "thinking": ""}]
        if text:
            content.append({"type": "text", "text": text})
        return {"content": content, "stop_reason": "max_tokens"}
    message = {"content": text or None}
    return {"choices": [{"message": message, "finish_reason": "length"}]}


@pytest.mark.parametrize("service", REPLIES)
def test_incomplete_answer_is_marked(service, reply, ask):
    reply(_stopped(service, "The begin"))

    answer = ask(service)

    assert answer["text"] == "The begin"
    assert answer["truncated"] is True


@pytest.mark.parametrize("service", REPLIES)
def test_limit_reached_before_the_answer(service, reply, ask):
    reply(_stopped(service, ""))

    with pytest.raises(AIServiceError, match="output limit before it wrote"):
        ask(service)


@pytest.mark.parametrize(
    "service, data, reason",
    [
        ("gemini", {"promptFeedback": {"blockReason": "SAFETY"}}, ": SAFETY"),
        ("gemini", {"candidates": [{"finishReason": "RECITATION"}]}, ": RECITATION"),
        ("claude", {"content": [], "stop_reason": "refusal"}, "answer."),
        (
            "claude",
            {"stop_reason": "refusal", "stop_details": {"category": "bio"}},
            ": bio",
        ),
        (
            "claude",
            {
                "content": [{"type": "text", "text": "Half an ans"}],
                "stop_reason": "refusal",
                "stop_details": {"category": "bio", "explanation": "Because."},
            },
            ": Because.",
        ),
        (
            "openai",
            {"choices": [{"message": {"content": None, "refusal": "I can't."}}]},
            ": I can't.",
        ),
        (
            "openai",
            {"choices": [{"message": {}, "finish_reason": "content_filter"}]},
            ": content_filter",
        ),
    ],
)
def test_declined(service, data, reason, reply, ask):
    reply(data)

    with pytest.raises(AIServiceError) as error:
        ask(service)

    assert str(error.value).startswith("The model declined to answer")
    assert str(error.value).endswith(reason)


@pytest.mark.parametrize("service", REPLIES)
@pytest.mark.parametrize("data", [{}, [], None, 7, "text"])
def test_reply_without_an_answer(service, data, reply, ask):
    reply(data)

    with pytest.raises(AIServiceError, match="returned an empty answer"):
        ask(service)


@pytest.mark.parametrize(
    "service, data",
    [
        ("gemini", {"candidates": [{"content": {"parts": "text"}}]}),
        ("claude", {"content": "text"}),
    ],
)
def test_reply_with_another_structure(service, data, reply, ask):
    reply(data)

    with pytest.raises(AIServiceError, match="not in the expected format"):
        ask(service)


def test_reply_that_is_not_json(web, ask):
    web.respond(web.response("<html>Sign in to the Wi-Fi</html>", "text/html"))

    with pytest.raises(AIServiceError, match="not in the expected format"):
        ask()


# =============================================================================
# ERRORS
# =============================================================================


@pytest.mark.parametrize(
    "body",
    [
        {"type": "error", "error": {"type": "x", "message": "model: claude-1"}},
        [{"error": {"code": 404, "message": "model: claude-1"}}],
    ],
)
def test_unknown_model(body, fail, ask):
    fail(404, body)

    with pytest.raises(AIServiceError) as error:
        ask()

    message = str(error.value)
    assert message.startswith(f"API error (404): model: claude-1\n{ask.check_model}")


@pytest.mark.parametrize("code", [401, 403])
def test_wrong_key(code, fail, ask):
    fail(code, {"error": {"message": "invalid x-api-key"}})

    with pytest.raises(AIServiceError, match=f"invalid x-api-key\n{ask.check_key}"):
        ask()


@pytest.mark.parametrize("body", ["<html>Bad Gateway</html>", '{"error": "x"}', "[]"])
def test_error_without_an_explanation(body, fail, ask):
    fail(502, body, "Bad Gateway")

    with pytest.raises(AIServiceError) as error:
        ask()

    assert str(error.value) == "API error (502): Bad Gateway"


def test_error_without_any_text(fail, ask):
    fail(500, "", "")

    with pytest.raises(AIServiceError) as error:
        ask()

    assert str(error.value) == "API error (500)"


def test_connection_error(web, ask):
    web.respond(urllib.error.URLError("no route"))

    with pytest.raises(AIServiceError) as error:
        ask()

    assert str(error.value) == "Connection error: no route"


def test_error_whose_explanation_does_not_arrive(web):
    class Broken(io.BytesIO):
        def read(self, *_):
            raise http.client.IncompleteRead(b"")

    web.respond(
        urllib.error.HTTPError("https://x", 500, "Oops", Message(), Broken(b"x"))
    )

    with pytest.raises(AIServiceError) as error:
        call_ai_api("claude", "some-model", "key-123", "Why?")

    assert str(error.value) == "API error (500): Oops"


@pytest.mark.parametrize(
    "error, message",
    [
        (urllib.error.URLError(TimeoutError()), "did not answer within 300 seconds"),
        (TimeoutError("timed out"), "did not answer within 300 seconds"),
        (http.client.IncompleteRead(b""), "Connection error: IncompleteRead"),
        (ConnectionResetError(), "Connection error: ConnectionResetError"),
    ],
)
def test_no_connection(error, message, web):
    web.respond(error)

    with pytest.raises(AIServiceError, match=message.replace("(", r"\(")):
        call_ai_api("claude", "some-model", "key-123", "Why?")


@pytest.mark.parametrize("key", ["", "sk-ant-…abc", "two words", "line\nbreak"])
def test_unusable_key_is_not_sent(key, web):
    with pytest.raises(AIServiceError, match="API key is missing or contains"):
        call_ai_api("claude", "some-model", key, "Why?")

    assert web.requests == []


def test_unknown_service():
    with pytest.raises(AIServiceError, match="Unknown AI service: skynet"):
        call_ai_api("skynet", "some-model", "key-123", "Why?")


def test_no_model():
    with pytest.raises(AIServiceError, match="No model is selected. Choose one in"):
        call_ai_api("claude", "", "key-123", "Why?")


@pytest.mark.parametrize(
    "setting",
    [{"service": "skynet"}, {"model": ""}, {"api_key": ""}, {"api_key": "sk-ant-…abc"}],
)
def test_phone_without_complete_settings(setting, web, card_page):
    ask = Phone(card_page(on_computer=False))

    with pytest.raises(AIServiceError, match="Set up AI Assistance in Anki on your"):
        ask(**setting)

    assert web.requests == []


# =============================================================================
# MODELS
# =============================================================================


def test_gemini_models(web, reply):
    answers = {"supportedGenerationMethods": ["generateContent", "countTokens"]}
    reply(
        {
            "models": [
                {
                    "name": "models/gemini-3-flash",
                    "displayName": "Gemini 3 Flash",
                    **answers,
                },
                {"name": "models/gemma-3", **answers},
                {"name": "models/gemini-2.5-flash-image", **answers},
                {"name": "models/gemini-2.5-flash-preview-tts", **answers},
                {
                    "name": "models/gemini-embedding-001",
                    "supportedGenerationMethods": ["embedContent"],
                },
                {"name": "models/old"},
            ]
        }
    )

    assert get_available_models("gemini", "secret") == [
        {"id": "gemini-3-flash", "name": "Gemini 3 Flash"},
        {"id": "gemma-3", "name": "gemma-3"},
    ]
    # By default, only the first 50 models are returned.
    assert web.requests[0].full_url.endswith("/v1beta/models?pageSize=1000")
    assert web.requests[0].get_header("X-goog-api-key") == "secret"
    assert web.requests[0].get_method() == "GET"


def test_claude_models_come_from_the_service(web, reply):
    reply(
        {
            "data": [
                {"id": "claude-opus-5-6", "display_name": "Claude Opus 5.6"},
                {"id": "claude-new"},
            ]
        }
    )

    assert get_available_models("claude", "secret") == [
        {"id": "claude-opus-5-6", "name": "Claude Opus 5.6"},
        {"id": "claude-new", "name": "claude-new"},
    ]
    assert web.requests[0].full_url == "https://api.anthropic.com/v1/models?limit=1000"
    assert web.requests[0].get_header("X-api-key") == "secret"


def test_openai_models_newest_first(web, reply):
    text = ["gpt-4o", "o3", "chatgpt-4o-latest", "ft:gpt-4o-mini:me", "gpt-5-chat"]
    other = [
        "gpt-4o-audio-preview",
        "gpt-4o-realtime-preview",
        "gpt-4o-transcribe",
        "gpt-4o-mini-tts",
        "gpt-image-1",
        "gpt-3.5-turbo-instruct",
        "gpt-5-codex",
        "gpt-5-pro-2025-10-06",
        "o4-mini-deep-research",
        "text-embedding-3-small",
        "whisper-1",
        "dall-e-3",
        "omni-moderation-latest",
        "sora-2",
    ]
    models = [{"id": name, "created": i} for i, name in enumerate(text + other)]
    reply({"data": models})

    found = get_available_models("openai", "secret")

    assert [model["id"] for model in found] == text[::-1]
    assert found[0] == {"id": "gpt-5-chat", "name": "gpt-5-chat"}
    assert web.requests[0].full_url == "https://api.openai.com/v1/models"
    assert web.requests[0].get_header("Authorization") == "Bearer secret"


@pytest.mark.parametrize("service", REPLIES)
def test_no_models(service, reply):
    reply({})

    with pytest.raises(AIServiceError, match="no text models"):
        get_available_models(service, "key")


@pytest.mark.parametrize("service", REPLIES)
def test_models_with_a_wrong_key(service, fail):
    fail(401, {"error": {"message": "bad key"}})

    with pytest.raises(AIServiceError, match=r"API error \(401\): bad key"):
        get_available_models(service, "key")
