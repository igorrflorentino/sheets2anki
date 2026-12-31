"""The way of a question to the AI: from a card to the add-on, to the AI, and back."""

import json
import threading
import urllib.error
from types import SimpleNamespace

import pytest

from src import ai_requests
from src import background
from src import paths
from src.ai_requests import on_js_message
from src.card_assets import AI_HELP_BUTTON_HTML
from src.card_assets import AI_HELP_CSS
from src.card_assets import AI_HELP_JS_DESKTOP
from src.config_manager import set_ai_assistance_config
from src.config_manager import update_settings

pytestmark = pytest.mark.integration

UNHANDLED = (False, None)


class WebView:
    """Keeps what the add-on wants to run in a window."""

    def __init__(self):
        self.scripts = []

    def eval(self, script):
        self.scripts.append(script)


@pytest.fixture
def settings():
    """AI Assistance is set up."""
    assert set_ai_assistance_config(
        enabled=True,
        service="claude",
        model="claude-opus-5-6",
        api_key="secret",
        prompt="Help: {card_content}",
        prompt_ask="Ask: {card_content} / {question}",
        prompt_checker="Check: {card_content}",
    )


@pytest.fixture
def answer(web):
    """Queues what the AI says."""

    def queue(text, stop_reason="end_turn"):
        reply = {
            "content": [{"type": "text", "text": text}],
            "stop_reason": stop_reason,
            "usage": {"input_tokens": 1000, "output_tokens": 200},
        }
        web.respond(web.response(json.dumps(reply), "application/json"))

    return queue


@pytest.fixture
def page(card_page):
    """The back of the card "Mitosis & more"."""
    page = card_page()
    page.show_answer(
        f"{AI_HELP_CSS}Mitosis &amp; more{AI_HELP_BUTTON_HTML}{AI_HELP_JS_DESKTOP}"
    )
    return page


def deliver(page):
    """Gives the last message of the page to the add-on, like Anki."""
    message = page.messages[-1]
    assert on_js_message(UNHANDLED, message, SimpleNamespace(web=page)) == (True, None)


def prompt_of(request) -> str:
    return json.loads(request.data)["messages"][0]["content"]


@pytest.mark.parametrize("kind, start", [("help", "Help"), ("checker", "Check")])
def test_button(kind, start, settings, page, web, answer):
    answer("**Cells** divide.", "max_tokens")

    page.js(f"document.querySelector('#ai-{kind}-btn').click()")
    deliver(page)
    page.wait_for("document.querySelector('#ai-help-modal.show') !== null")

    assert page.text("#ai-help-modal-body").split("\n") == [
        "Cells divide.",
        "",
        "⚠️ The answer is incomplete: the model reached its output limit.",
        "📊 Tokens: 1200 (1000 in / 200 out)",
        "💰 Cost: $0.008000",
    ]
    [request] = web.requests
    assert prompt_of(request) == f"{start}: Mitosis & more"
    assert request.get_header("X-api-key") == "secret"


def test_question(settings, page, web, answer):
    answer("Because.")

    page.js("""
        document.querySelector('#ai-ask-textarea').value = 'Why 100% | "x"?';
        document.querySelector('.ai-ask-submit').click();""")
    deliver(page)
    page.wait_for("document.querySelector('#ai-help-modal.show') !== null")

    assert page.text(".ai-help-modal-title") == "💬 AI Ask"
    assert prompt_of(web.requests[0]) == 'Ask: Mitosis & more / Why 100% | "x"?'


def test_the_ai_does_not_answer(settings, page, web):
    web.respond(urllib.error.URLError("no route"))

    page.js("document.querySelector('#ai-help-btn').click()")
    deliver(page)
    page.wait_for("document.querySelector('#ai-help-modal.show') !== null")

    assert page.text("#ai-help-modal-body") == "⚠️ Connection error: no route"


def test_cards_of_older_versions(settings, answer, wait_until):
    # They send the same messages, and ignore the last argument.
    answer("Because.")
    view = WebView()

    on_js_message(
        UNHANDLED, "sheets2anki_ai_ask:Why%3F|||Mitosis", SimpleNamespace(web=view)
    )
    wait_until(lambda: view.scripts)

    usage = {
        "input_tokens": 1000,
        "output_tokens": 200,
        "cost": 0.008,
        "truncated": False,
    }
    request = {"kind": "ask", "content": "Mitosis"}
    arguments = ", ".join(map(json.dumps, ("Because.", usage, request)))
    assert view.scripts == [
        "if (typeof sheets2ankiAIResponse === 'function') "
        f"sheets2ankiAIResponse({arguments});"
    ]


def test_ai_assistance_is_turned_off(web):
    view = WebView()

    on_js_message(UNHANDLED, "sheets2anki_ai_help:x", SimpleNamespace(web=view))

    [script] = view.scripts
    assert "sheets2ankiAIError(" in script
    assert "AI Assistance is turned off. You can turn it on in Tools" in script
    assert web.requests == []


def test_damaged_settings(web):
    with open(paths.meta_path(), "w") as f:
        f.write("{")
    view = WebView()

    on_js_message(UNHANDLED, "sheets2anki_ai_help:x", SimpleNamespace(web=view))

    [script] = view.scripts
    assert "sheets2ankiAIError(" in script
    assert "meta.json" in script
    assert web.requests == []


@pytest.mark.parametrize(
    "message", ["", "play:q:0", "sheets2anki_ai_help", "sheets2anki_ai_other:x"]
)
def test_messages_of_others(message):
    # Regression: this used to forget that another add-on had handled the message.
    handled = (True, "result of another add-on")

    assert on_js_message(handled, message, None) is handled


@pytest.mark.parametrize("name", ["web", "_web", "preview_web"])
def test_window_that_shows_the_card(name):
    # The reviewer, a preview, and the editor of card templates
    view = WebView()
    on_js_message(UNHANDLED, "sheets2anki_ai_help:x", SimpleNamespace(**{name: view}))
    assert len(view.scripts) == 1


def test_window_that_was_closed(mw):
    # A preview has no web view any more once it is closed.
    context = SimpleNamespace(_web=None)

    on_js_message(UNHANDLED, "sheets2anki_ai_help:x", context)

    mw.reviewer.web.eval.assert_called_once()


def test_nothing_private_gets_into_the_log(settings, answer, wait_until):
    update_settings(debug=True)
    answer("Because of this.")
    view = WebView()

    on_js_message(
        UNHANDLED, "sheets2anki_ai_ask:Why|||Mitosis", SimpleNamespace(web=view)
    )
    wait_until(lambda: view.scripts)

    with open(paths.debug_log_path(), encoding="utf-8") as f:
        log = f.read()
    assert "AI ask: 18 characters to claude-opus-5-6" in log
    for private in ("secret", "Mitosis", "Why", "Because"):
        assert private not in log


# =============================================================================
# WORKER THREAD
# =============================================================================


def test_run_in_background(wait_until):
    threads, results = [], []

    def work(a, b):
        threads.append(threading.current_thread())
        return a / b

    def on_done(result, error):
        threads.append(threading.current_thread())
        results.append((result, type(error)))

    background.run_in_background(work, 6, 3, on_done=on_done)
    wait_until(lambda: len(results) == 1)
    background.run_in_background(work, 6, 0, on_done=on_done)
    wait_until(lambda: len(results) == 2)

    assert results == [(2, type(None)), (None, ZeroDivisionError)]
    assert threads[1] is threads[3] is threading.main_thread()
    assert threading.main_thread() not in (threads[0], threads[2])
    # Anki can be closed while the AI is still thinking.
    assert threads[0].daemon


def test_anki_was_closed_in_the_meantime(mw, monkeypatch):
    done, tried = [], threading.Event()

    def run_on_main(_closure):
        tried.set()
        raise RuntimeError("wrapped C/C++ object of type TaskManager has been deleted")

    monkeypatch.setattr(mw.taskman, "run_on_main", run_on_main)
    failed = []
    monkeypatch.setattr(threading, "excepthook", failed.append)
    before = set(threading.enumerate())

    background.run_in_background(int, on_done=lambda *_: done.append(1))
    assert tried.wait(5)
    for thread in set(threading.enumerate()) - before:
        thread.join(5)

    assert done == failed == []


def test_functions_of_the_cards_have_the_same_names():
    # They are called by name.
    source = ai_requests.__loader__.get_data(ai_requests.__file__).decode()
    for name in ("sheets2ankiAIResponse", "sheets2ankiAIError"):
        assert f'"{name}"' in source
        assert f"window.{name} = {name};" in AI_HELP_JS_DESKTOP
