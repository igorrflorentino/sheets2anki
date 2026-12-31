"""Answers the buttons AI Help, AI Ask and AI Checker on the cards.

The JavaScript of a card (``card_assets``) sends a message with the text of the card. The
answer of the AI goes back to the window that shows the card, which may be the reviewer, a
preview, or the editor of card templates.
"""

import json
import re
import urllib.parse
from typing import Any

from .ai_service import AI_SETTINGS
from .ai_service import build_prompt
from .ai_service import call_ai_api
from .background import run_in_background
from .compat import mw
from .config_manager import get_ai_assistance_config
from .debug import add_debug_message
from .meta_store import MetaStoreError

# Older versions of the cards send the same messages, and they are around until the next
# synchronization: the format must not change.
_MESSAGE = re.compile(r"sheets2anki_ai_(help|ask|checker):")
_PROMPTS = {"help": "prompt", "ask": "prompt_ask", "checker": "prompt_checker"}


def on_js_message(handled: tuple[bool, Any], message: str, context: Any) -> Any:
    """
    Answers a message of a card (hook ``webview_did_receive_js_message``).

    Args:
        handled: What other add-ons said about the message. It is returned as it is, unless
            the message comes from one of our buttons.
        context: The part of Anki that shows the card.
    """
    match = _MESSAGE.match(message)
    if match is None:
        return handled
    # Both parts are URL-encoded, so the separator is not in them.
    *question, content = message[match.end() :].split("|||", 1)
    _answer(
        _web_view(context),
        match[1],
        urllib.parse.unquote(content),
        urllib.parse.unquote(question[0]) if question else None,
    )
    return True, None


def _web_view(context: Any) -> Any:
    """Returns the web view of the reviewer, a preview, or the card template editor."""
    for name in ("web", "_web", "preview_web"):
        web_view = getattr(context, name, None)
        if web_view is not None:
            return web_view
    return mw.reviewer.web


def _answer(web_view: Any, kind: str, content: str, question: str | None) -> None:
    # The card compares this with its own text, since the user may move on to another card
    # while the AI is still writing.
    request = {"kind": kind, "content": content}

    def show_error(message: str) -> None:
        add_debug_message(f"AI {kind} failed: {message}", "AI")
        _call_card(web_view, "sheets2ankiAIError", message, request)

    def on_done(answer: dict[str, Any], error: Exception | None) -> None:
        if error is not None:
            show_error(str(error))
            return
        text = answer.pop("text")
        _call_card(web_view, "sheets2ankiAIResponse", text, answer, request)

    try:
        config = get_ai_assistance_config()
    except MetaStoreError as e:
        show_error(str(e))
        return
    if not config["enabled"]:
        show_error(f"AI Assistance is turned off. You can turn it on in {AI_SETTINGS}.")
        return
    prompt = build_prompt(config[_PROMPTS[kind]], content, question)
    model = config["model"]
    add_debug_message(f"AI {kind}: {len(prompt)} characters to {model}", "AI")
    run_in_background(
        call_ai_api,
        config["service"],
        model,
        config["api_key"],
        prompt,
        on_done=on_done,
    )


def _call_card(web_view: Any, function: str, *args: Any) -> None:
    """Calls a JavaScript function of the card, if a card of ours is still there."""
    arguments = ", ".join(map(json.dumps, args))
    web_view.eval(f"if (typeof {function} === 'function') {function}({arguments});")
