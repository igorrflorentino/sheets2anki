"""The AI buttons of the cards, in the web engine and with the reviewer script of Anki."""

import json
import re
import urllib.parse
from itertools import pairwise

import pytest
from aqt.qt import QWebEngineView

from src.card_assets import AI_HELP_BUTTON_HTML
from src.card_assets import AI_HELP_CSS
from src.card_assets import AI_HELP_JS_DESKTOP
from src.card_assets import TIMER_HTML
from src.card_assets import TIMER_JS_BACK
from src.card_assets import TIMER_JS_FRONT
from src.config_manager import set_ai_assistance_config
from src.templates_and_definitions import generate_ai_assistance_js

pytestmark = pytest.mark.integration

MARKED_URL = "https://cdn.jsdelivr.net/npm/marked@9.1.6/marked.min.js"
WINDOW = "#ai-help-modal"
BODY = "#ai-help-modal-body"
QUESTION = "#ai-ask-textarea"


def back(text: str) -> str:
    """The back of a simple card."""
    return f"{AI_HELP_CSS}<div>{text}</div>{AI_HELP_BUTTON_HTML}{AI_HELP_JS_DESKTOP}"


@pytest.fixture
def page(card_page):
    """A computer that shows the back of the card "Mitosis"."""
    page = card_page()
    page.show_answer(back("Mitosis"))
    return page


def click(page, selector: str) -> None:
    page.js(f"document.querySelector({json.dumps(selector)}).click()")


def press_and_release(page, pressed: str, clicked: str | None = None) -> None:
    """
    Clicks with the mouse.

    Args:
        clicked: The element of the click event, if the button was released elsewhere
    """
    selectors = json.dumps([pressed, clicked or pressed])
    page.js(f"""
        ['mousedown', 'click'].forEach(function(type, i) {{
          document.querySelector({selectors}[i]).dispatchEvent(
            new MouseEvent(type, {{bubbles: true}}));
        }}); 1""")


def press_key(page, key: str, **modifiers) -> bool:
    """Presses a key in the question, and returns whether it does what it usually does."""
    options = json.dumps({"key": key, "bubbles": True, "cancelable": True, **modifiers})
    event = f"new KeyboardEvent('keydown', {options})"
    return page.js(f"document.querySelector('{QUESTION}').dispatchEvent({event})")


def is_loading(page, kind: str) -> bool:
    return page.js(f"document.querySelector('#ai-{kind}-btn.loading') !== null")


def open_question(page, text: str) -> None:
    """Opens the window of AI Ask and types a question."""
    click(page, "#ai-ask-btn")
    page.js(f"document.querySelector('{QUESTION}').value = {json.dumps(text)}")


def ask(page, question: str) -> None:
    open_question(page, question)
    click(page, ".ai-ask-submit")


def call(page, function: str, *arguments) -> None:
    """Calls a function of the card like the add-on, and waits until it is done."""
    page.js(
        f"{function}({', '.join(map(json.dumps, arguments))}); window.ready = false;"
        "(window._sheets2ankiMarked || Promise.resolve())"
        ".then(function() { window.ready = true; }); 1"
    )
    page.wait_for("window.ready")


def respond(page, text: str, usage=None, kind="help", content="Mitosis") -> None:
    request = {"kind": kind, "content": content}
    call(page, "sheets2ankiAIResponse", text, usage, request)


def fail(page, error: str, kind="help", content="Mitosis") -> None:
    call(page, "sheets2ankiAIError", error, {"kind": kind, "content": content})


def shown_html(page, text: str) -> str:
    """Returns the HTML an answer becomes, with its formulas as they are."""
    page.js("MathJax.typesetPromise = function() {}; 1")
    respond(page, text)
    html = page.js(f"document.querySelector('{BODY}').firstChild.innerHTML")
    return html.strip()


def sent_text(page, index: int = -1) -> str:
    return urllib.parse.unquote(page.messages[index].partition(":")[2])


# =============================================================================
# WHAT THE AI GETS TO SEE
# =============================================================================


def test_every_card_sends_its_own_text(page):
    # Regression: the text of the first card was sent for all cards that followed.
    click(page, "#ai-help-btn")
    page.show_question("What is meiosis?")
    page.show_answer(back("Meiosis"))
    click(page, "#ai-help-btn")

    assert [sent_text(page, i) for i in (0, 1)] == ["Mitosis", "Meiosis"]


def test_an_answer_is_not_sent_back_to_the_ai(page):
    click(page, "#ai-help-btn")
    respond(page, "Cells divide.")
    click(page, "#ai-checker-btn")

    assert sent_text(page) == "Mitosis"


def test_a_real_card(connect, card_page):
    set_ai_assistance_config(enabled=True, model="m", api_key="secret")
    deck = connect()
    headers = ("ID", "QUESTION", "ANSWER", "SYNC", "[ ✅ / ❌ ] - SANITY CHECK")
    deck.sync(("1", "2 + 2", "4 & <b>four</b>", "true", "looks wrong"), headers=headers)
    card = deck.notes()["[MISSING_STUDENT]_1"].cards()[0]
    page = card_page()

    page.show_question(card.question())
    page.show_answer(card.answer())
    click(page, "#ai-checker-btn")

    text = sent_text(page)
    assert "2 + 2" in text
    assert "4 & four" in text
    # Neither the sanity check nor our own parts: buttons, windows and timer
    for hidden in ("looks wrong", "Sanity", "AI Help", "AI Ask", "Send", "00:0"):
        assert hidden not in text
    # They are only hidden for a moment.
    for visible in (".sanity-check-container", "#ai-help-btn", "#sheets2anki-timer"):
        assert page.is_visible(visible)


@pytest.mark.parametrize("kind", ["cloze", "reverse"])
def test_other_kinds_of_cards(kind, connect, card_page):
    set_ai_assistance_config(enabled=True, model="m", api_key="secret")
    deck = connect()
    question = "{{c1::Paris}} is big" if kind == "cloze" else "Capital of France"
    headers = ("ID", "QUESTION", "ANSWER", "SYNC", "REVERSE")
    reverse = "Paris is the capital of?" if kind == "reverse" else ""
    deck.sync(("1", question, "Yes", "true", reverse), headers=headers)
    notes = [deck._col.get_note(i) for i in deck._col.find_notes("")]
    card = next(c for n in notes for c in n.cards() if _is_kind(c, kind))
    page = card_page()

    page.show_answer(card.answer())
    click(page, "#ai-help-btn")

    assert "Paris" in sent_text(page)


def _is_kind(card, kind: str) -> bool:
    return card.note_type()["name"].lower().endswith(kind)


# =============================================================================
# BUTTONS
# =============================================================================


@pytest.mark.parametrize("kind", ["help", "checker"])
def test_button(kind, page):
    click(page, f"#ai-{kind}-btn")
    click(page, f"#ai-{kind}-btn")  # impatient

    assert page.messages == [f"sheets2anki_ai_{kind}:Mitosis"]
    assert is_loading(page, kind)
    assert not page.is_visible(f"#ai-{kind}-btn .btn-text")


def test_question(page):
    assert not page.is_visible(".ai-ask-input-modal")

    ask(page, "  100% sure? ||| 🤔\n")
    click(page, ".ai-ask-submit")  # impatient

    [message] = page.messages
    prefix, _, data = message.partition(":")
    question, content = data.split("|||")
    assert prefix == "sheets2anki_ai_ask"
    assert urllib.parse.unquote(question) == "100% sure? ||| 🤔"
    assert content == "Mitosis"
    assert is_loading(page, "ask")
    assert page.js(f"document.querySelector('{QUESTION}').disabled")
    assert "Sending" in page.text(".ai-ask-submit")


def test_an_empty_question_is_not_sent(page):
    ask(page, " \n ")

    assert page.messages == []
    assert page.is_visible(".ai-ask-input-modal")


def test_closing_the_question_window(page):
    open_question(page, "Why?")
    press_and_release(page, ".ai-ask-input-content")  # inside
    assert page.is_visible(".ai-ask-input-modal")
    # Selecting text with the mouse may end outside.
    press_and_release(page, QUESTION, ".ai-ask-input-modal")
    assert page.is_visible(".ai-ask-input-modal")

    click(page, ".ai-ask-input-close")
    assert not page.is_visible(".ai-ask-input-modal")

    click(page, "#ai-ask-btn")
    press_and_release(page, ".ai-ask-input-modal")  # around it
    assert not page.is_visible(".ai-ask-input-modal")
    # A slip of the hand does not cost the question.
    assert page.js(f"document.querySelector('{QUESTION}').value") == "Why?"


def test_keys_in_the_question(page):
    open_question(page, "Why?")

    # Regression: "Send Question" got the focus, and the next Space or Enter was for Anki,
    # which took it for the answer to the card.
    assert not press_key(page, "Tab")
    assert press_key(page, "Enter")  # a new line
    assert page.messages == []

    press_key(page, "Enter", ctrlKey=True)
    assert page.messages == ["sheets2anki_ai_ask:Why%3F|||Mitosis"]
    press_key(page, "Enter", metaKey=True)  # impatient, on a Mac
    assert len(page.messages) == 1


def test_without_the_add_on_there_are_no_buttons(card_page):
    page = card_page(on_computer=False)

    page.show_answer(back("Mitosis"))

    assert not page.is_visible("#ai-help-btn")


# =============================================================================
# ANSWERS
# =============================================================================


@pytest.mark.parametrize(
    "kind, title",
    [("help", "🤖 AI Help"), ("ask", "💬 AI Ask"), ("checker", "🔍 AI Checker")],
)
def test_answer(kind, title, page):
    if kind == "ask":
        ask(page, "Why?")
    else:
        click(page, f"#ai-{kind}-btn")

    respond(page, "Because.", kind=kind)

    assert page.is_visible(WINDOW)
    assert page.text(".ai-help-modal-title") == title
    assert page.text(BODY).strip() == "Because."
    assert not is_loading(page, kind)
    assert not page.is_visible(".ai-ask-input-modal")


def test_closing_the_answer(page):
    respond(page, "Because.")
    press_and_release(page, ".ai-help-modal-content")  # inside
    assert page.is_visible(WINDOW)
    # Selecting text with the mouse may end outside.
    press_and_release(page, BODY, WINDOW)
    assert page.is_visible(WINDOW)

    click(page, ".ai-help-modal-close")
    assert not page.is_visible(WINDOW)

    respond(page, "Because.")
    press_and_release(page, WINDOW)  # around it
    assert not page.is_visible(WINDOW)


def test_an_answer_starts_at_its_top(page):
    respond(page, "<p>line</p>" * 500)
    page.js("document.querySelector('.ai-help-modal-content').scrollTop = 900")

    respond(page, "<p>line</p>" * 500)

    assert page.js("document.querySelector('.ai-help-modal-content').scrollTop") == 0


@pytest.mark.parametrize("reply", [respond, fail])
def test_the_user_moved_on_to_another_card(reply, page):
    click(page, "#ai-help-btn")
    page.show_answer(back("Meiosis"))
    click(page, "#ai-help-btn")

    reply(page, "About mitosis")

    assert not page.is_visible(WINDOW)
    # That one is still waiting for its own answer.
    assert is_loading(page, "help")


@pytest.mark.parametrize("reply", [respond, fail])
def test_an_answer_does_not_give_away_the_next_card(reply, page):
    click(page, "#ai-help-btn")
    page.show_question("What is mitosis?")

    reply(page, "Cells divide.")

    assert page.text("#qa") == "What is mitosis?"


def test_an_answer_leaves_other_requests_alone(page):
    click(page, "#ai-help-btn")
    click(page, "#ai-checker-btn")
    open_question(page, "Why?")

    respond(page, "Because.", kind="help")

    assert is_loading(page, "checker")
    # The user is still typing.
    assert page.is_visible(".ai-ask-input-modal")
    assert page.js(f"document.querySelector('{QUESTION}').value") == "Why?"


def test_error(page):
    ask(page, "Why?")

    fail(page, "API error (401): <b>bad</b> key\nCheck it.", kind="ask")

    assert page.is_visible(WINDOW)
    assert page.text(BODY) == "⚠️ API error (401): <b>bad</b> key\nCheck it."
    assert not is_loading(page, "ask")
    # The question is still there, so it can be sent again ...
    click(page, "#ai-ask-btn")
    assert page.js(f"document.querySelector('{QUESTION}').value") == "Why?"
    click(page, ".ai-ask-submit")
    assert len(page.messages) == 2
    # ... and gone once it was answered.
    respond(page, "Because.", kind="ask")
    assert page.js(f"document.querySelector('{QUESTION}').value") == ""


def test_an_older_add_on_does_not_say_what_it_answers(page):
    click(page, "#ai-help-btn")
    ask(page, "Why?")

    call(page, "sheets2ankiAIResponse", "Because.", None)

    assert page.text(".ai-help-modal-title") == "💬 AI Ask"
    assert page.text(BODY).strip() == "Because."
    assert not is_loading(page, "ask")
    assert not is_loading(page, "help")

    call(page, "sheets2ankiAIError", "No key")
    assert page.text(BODY) == "⚠️ No key"


@pytest.mark.parametrize(
    "usage, lines",
    [
        (
            {"input_tokens": 1200, "output_tokens": 34, "cost": 0.0123, "truncated": 0},
            ["📊 Tokens: 1234 (1200 in / 34 out)", "💰 Cost: $0.0123"],
        ),
        (
            {"input_tokens": 1, "output_tokens": 2, "cost": 0.0000012},
            ["📊 Tokens: 3 (1 in / 2 out)", "💰 Cost: $0.000001"],
        ),
        # Unknown price: better no cost than a wrong one
        (
            {"input_tokens": 1, "output_tokens": 2, "cost": None, "truncated": True},
            [
                "⚠️ The answer is incomplete: the model reached its output limit.",
                "📊 Tokens: 3 (1 in / 2 out)",
            ],
        ),
    ],
)
def test_usage(usage, lines, page):
    respond(page, "Because.", usage)

    assert page.text(".ai-help-usage").split("\n") == lines


# =============================================================================
# HOW ANSWERS LOOK
# =============================================================================


@pytest.mark.parametrize(
    "text, html",
    [
        ("**bold** and `code`", "<p><strong>bold</strong> and <code>code</code></p>"),
        ("<h2>Why?</h2>\n<p>So.</p>", "<h2>Why?</h2>\n<p>So.</p>"),
        # Indented HTML would become a block of code.
        ("<ul>\n\n    <li>a</li>\n</ul>", "<ul>\n\n<li>a</li>\n</ul>"),
        ("```html\n<p>So.</p>\n```\n", "<p>So.</p>"),
        (
            "```html\n  <p>\n```\nlike this",
            "<pre><code>  &lt;p&gt;\n</code></pre>\n<p>like this</p>",
        ),
        (
            "|a|b|\n|-|:-:|\n|1|2|",
            '<table>\n<thead>\n<tr>\n<th>a</th>\n<th align="center">b</th>\n</tr>\n'
            '</thead>\n<tbody><tr>\n<td>1</td>\n<td align="center">2</td>\n</tr>\n'
            "</tbody></table>",
        ),
        ("- [x] a\n- [ ] b", "<ul>\n<li>☑ a</li>\n<li>☐ b</li>\n</ul>"),
    ],
)
def test_markdown_and_html(text, html, page):
    assert shown_html(page, text) == html


@pytest.mark.parametrize(
    "text, html",
    [
        # "<f>" stands for an element that is given to MathJax.
        ("so $a_1 * b_1$ is", r"<p>so <f>\(a_1 * b_1\)</f> is</p>"),
        ("$$a_1\n= b_1$$", "<p><f>\\[a_1\n= b_1\\]</f></p>"),
        # Markdown would drop these backslashes.
        (r"so \(a_1\) is", r"<p>so <f>\(a_1\)</f> is</p>"),
        (r"\[a_1\]", r"<p><f>\[a_1\]</f></p>"),
        # In HTML these would start a tag or an entity.
        (r"\(a<b\) and $c&d$", r"<p><f>\(a&lt;b\)</f> and <f>\(c&amp;d\)</f></p>"),
        (r"<p>\(a &lt; b\)</p>", r"<p><f>\(a &lt; b\)</f></p>"),
        (r"\(\$1 + \$&\)", r"<p><f>\(\$1 + \$&amp;\)</f></p>"),
        # Not formulas
        ("$5 and $10, or US$5-$10", "<p>$5 and $10, or US$5-$10</p>"),
        ("`$a$` and <code>$b$</code>", "<p><code>$a$</code> and <code>$b$</code></p>"),
        ("```\n$a$\n```", "<pre><code>$a$\n</code></pre>"),
        (r"\$a and b\$", "<p>$a and b$</p>"),
    ],
)
def test_formulas(text, html, page):
    formula = re.compile(r'<span class="ai-formula">(.*?)</span>', re.DOTALL)

    assert formula.sub(r"<f>\1</f>", shown_html(page, text)) == html


def typeset_formulas(page) -> int:
    """Returns how many formulas MathJax could show."""
    assert page.js(f"document.querySelectorAll('{BODY} mjx-merror').length") == 0
    return page.js(f"document.querySelectorAll('{BODY} mjx-container').length")


def test_formulas_are_typeset(page):
    respond(page, r"\(a<b\) and $$c$$ and \(d")
    assert typeset_formulas(page) == 2

    respond(page, r"\(\require{cancel}\cancel{5}\)")
    assert typeset_formulas(page) == 1
    assert "require" not in page.text(BODY)


# Found by trying out all commands of MathJax
@pytest.mark.parametrize(
    "formula",
    [
        r"\href{javascript:hacked = 1}{x}",
        r"\style{background: url(https://evil.example)}{x}",
        r"\class{ai-help-modal}{x}",
        r"\cssId{qa}{x}",
        r"\mmlToken{mi}[href='javascript:hacked = 1']{x}",
        r"\bbox[background: url(https://evil.example)]{x}",
        r"\unicode[x; background: url(https://evil.example)]{x41}",
        r"\fcolorbox{red; background: url(https://evil.example)}{red}{x}",
        r"\text{\(\href{javascript:hacked = 1}{x}\)}",
        r"\require{html}\href{javascript:hacked = 1}{x}",
    ],
)
def test_formulas_cannot_do_harm(formula, page):
    respond(page, f"Fine: $x$. Not fine: $${formula}$$")

    assert typeset_formulas(page) == 1
    assert "\\" in page.text(BODY)
    assert page.js(f"document.querySelector('{BODY} a')") is None
    assert page.blocked == []


@pytest.mark.parametrize(
    "text",
    [
        r"<code title='>'>\(</code>\href{javascript:hacked = 1}{x}<code>\)</code>",
        r"<!--<code>-->\(\href{javascript:hacked = 1}{x}\)<!--</code>-->",
        r"&#92;(\href{javascript:hacked = 1}{x}&#92;)",
        "<code>\\(</code>\ue0000\ue001<code>\\)</code>",
    ],
)
def test_mathjax_does_not_look_for_formulas(text, page):
    page.js("var marked = {parse: function(text) { return text; }}; 1")

    respond(page, text)

    assert typeset_formulas(page) == 0


@pytest.mark.parametrize(
    "formula",
    [
        r"\def\sin{\cos}",
        r"\let\sin\cos",
        r"\renewcommand{\sin}{\cos}",
        r"\DeclareMathOperator{\sin}{cos}",
        r"\DeclarePairedDelimiter\sin{(}{)}",
        r"\Newextarrow{\sin}{5,5}{65}",
        r"\renewenvironment{matrix}{x}{y}",
        r"\definecolor{red}{rgb}{0,0,1}",
        r"\mathtoolsset{centercolon=true}",
        r"\require{physics}",
        r"\req\require{x}uire{physics}",
    ],
)
def test_formulas_do_not_change_later_cards(formula, page):
    later = r"\sin x := \color{red}{\cross} \begin{matrix}1\end{matrix}"
    page.js("MathJax.tex2mml('x'); 1")
    before = page.js(f"MathJax.tex2mml({json.dumps(later)})")

    respond(page, f"${formula}$ and $x$")

    assert typeset_formulas(page) in (1, 2)
    assert page.js(f"MathJax.tex2mml({json.dumps(later)})") == before


@pytest.mark.parametrize(
    "text, html",
    [
        ("<script>hacked = 1</script>x", "x"),
        ("<style>* {display: none}</style>x", "x"),
        ("<img src=x onerror='hacked = 1'>", ""),
        ("<img src='https://evil.example/?card=Mitosis'>", ""),
        ("<svg onload='hacked = 1'><text>x</text></svg>", "x"),
        ("<b onclick='hacked = 1' id='qa' class='ai-help-modal'>x</b>", "<b>x</b>"),
        ("<iframe srcdoc='<script>top.hacked = 1</script>'></iframe>", ""),
        ("<form action='https://evil.example'><input>x</form>", "x"),
        ("<a href='javascript:hacked = 1'>x</a>", "<a>x</a>"),
        ("<a href='java\nscript:hacked = 1'>x</a>", "<a>x</a>"),
        ("<a href='data:text/html,x'>x</a>", "<a>x</a>"),
        ("<a href='//evil.example'>x</a>", "<a>x</a>"),
        (
            "<a href='https://ok.example/a/graphs' target='_blank'>x</a>",
            '<a href="https://ok.example/a/graphs">x</a>',
        ),
        ("<a href='mailto:a@ok.example'>x</a>", '<a href="mailto:a@ok.example">x</a>'),
        # Anki 25.07 would open these in the window of the card.
        ("<a href='https://evil.example/a/_anki/pages/b'>x</a>", "<a>x</a>"),
        ("<a href='https://evil.example/x/../%67raphs?y'>x</a>", "<a>x</a>"),
        ("<a href='https://evil.example/%ff'>x</a>", "<a>x</a>"),
        ("<a href='https://'>x</a>", "<a>x</a>"),
        (
            "<b style='color: red; position: fixed; background-image: url(//e.x)'>x</b>",
            '<b style="color: red;">x</b>',
        ),
        # Known ways around filters that work on the text
        (
            "<math><mtext><table><mglyph><style><!--</style>"
            "<img title='--&gt;&lt;img src=1 onerror=hacked=1&gt;'>",
            "<table></table>",
        ),
        ("<noscript><p title='</noscript><img src=x onerror=hacked=1>'>", "<p></p>"),
    ],
)
def test_answers_cannot_do_harm(text, html, page):
    page.js("var hacked = 0; MathJax.typesetPromise = function() {}; 1")
    # Not as Markdown, which has its own idea of what is HTML
    page.js("var marked = {parse: function(text) { return text; }}; 1")

    assert shown_html(page, text) == html
    assert page.js("hacked") == 0
    assert page.blocked == []


# =============================================================================
# THE LOOKS OF AN ANSWER
# =============================================================================


class NarrowPage:
    """
    A page as wide as a phone, with the AI buttons.

    Attributes:
        box: The element that shows the answers.
    """

    WIDTH = 400

    # Returns where the first letter of each line in an element is.
    _LINES = r"""
        (function(element) {
          var walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
          var range = document.createRange(), lines = [];
          for (var node; (node = walker.nextNode());) {
            for (var match, line = /^\s*\S/gm; (match = line.exec(node.nodeValue));) {
              range.setStart(node, line.lastIndex - 1);
              range.setEnd(node, line.lastIndex);
              lines.push(range.getBoundingClientRect().toJSON());
            }
          }
          return lines;
        })"""

    def __init__(self, page, box: str) -> None:
        self._page = page
        self.box = box
        self._view = QWebEngineView()  # Without a window, a page has no size.
        self._view.setPage(page)
        self._view.resize(self.WIDTH, 600)
        self._view.show()
        page.wait_for(f"window.innerWidth === {self.WIDTH}")
        script = generate_ai_assistance_js(True, "claude", "some-model", "key-123")
        page.show_answer(f"{AI_HELP_CSS}Mitosis{AI_HELP_BUTTON_HTML}{script}")

    def close(self) -> None:
        self._view.setPage(None)
        self._view.hide()

    def show(self, answer: str) -> list[dict]:
        """Shows an answer, and returns where its lines begin."""
        respond(self._page, answer)
        return self.js(
            f"{self._LINES}(box.firstElementChild.tagName === 'H3' ?"
            " box.children[1] : box.firstElementChild)"
        )

    def js(self, code: str):
        """Runs code that uses ``box``."""
        return self._page.js(
            f"var box = document.querySelector({json.dumps(self.box)}); {code}"
        )


class TestLooks:
    """What an answer looks like in the window on a computer and below it on a phone."""

    @pytest.fixture(params=["computer", "phone"])
    def narrow(self, request, card_page):
        on_computer = request.param == "computer"
        page = NarrowPage(
            card_page(on_computer=on_computer),
            BODY if on_computer else "#ai-help-inline",
        )
        yield page
        page.close()

    def test_lists(self, narrow):
        # Regression: their entries were on top of each other.
        lines = narrow.show(
            "Causes:\n\n- Politics\n  - alliances\n    1. military\n- Economy\n\n"
            "1. First\n2. Second\n\n<ul><li>HTML</li></ul>"
        )

        causes, politics, alliances, military, economy, first, second, _html = lines
        for above, below in pairwise(lines):
            assert below["top"] >= above["bottom"]
        assert politics["left"] == economy["left"]
        assert politics["left"] < alliances["left"] < military["left"]
        assert first["left"] == second["left"]
        # The list as a whole is in the middle, like other text.
        assert causes["left"] - 30 < politics["left"] < narrow.WIDTH / 2

    def test_bullets(self, narrow):
        [line] = narrow.show("- " + "a long entry " * 20)

        # There is room for them, although the list is as wide as the answer.
        assert line["left"] >= narrow.js("box.getBoundingClientRect().left") + 15

    def test_code(self, narrow):
        lines = narrow.show("```\nif x:\n    y()\nz(" + "1, " * 200 + ")\n```")

        condition, action, long = lines
        # Python without its indentation is another program.
        assert condition["left"] == long["left"] < action["left"]
        assert narrow.js("""
            var code = box.querySelector('pre');
            [getComputedStyle(code).overflowX, code.scrollWidth > 1000]
        """) == ["auto", True]
        assert narrow.js("document.documentElement.scrollWidth") == narrow.WIDTH

    def test_a_wide_table(self, narrow):
        narrow.show("|" + "a long word|" * 20 + "\n|" + "---|" * 20 + "\n|1|2|")

        # The answer can be scrolled sideways, not the whole card.
        assert narrow.js("document.documentElement.scrollWidth") == narrow.WIDTH
        assert narrow.js("box.offsetWidth <= box.parentElement.clientWidth")
        right_edge = narrow.js("""
            var cell = box.querySelector('th:last-child');
            cell.scrollIntoView();
            cell.getBoundingClientRect().right""")
        assert right_edge < narrow.WIDTH

    @pytest.mark.parametrize("name", ["nightMode", "night_mode"])
    def test_night_mode(self, narrow, name):
        """Anki tells cards about it with a class. Not every device has both."""
        narrow.show("Answer")

        narrow.js(f"document.body.classList.add('{name}'); 1")

        assert narrow.js("getComputedStyle(box).color") == "rgb(224, 224, 224)"


# =============================================================================
# THE TIMER
# =============================================================================


def test_timer(card_page):
    page = card_page()
    page.js("var now = Date.now(); Date.now = function() { return now; }; 1")

    def wait(seconds: int) -> None:
        page.js(f"now += {seconds} * 1000")

    def shown() -> str:
        return page.text("#sheets2anki-timer")

    page.show_question(TIMER_HTML + TIMER_JS_FRONT)
    assert shown() == "00:00"
    wait(65)
    page.show_answer(TIMER_HTML + TIMER_JS_BACK)
    assert shown() == "01:05"
    # Regression: it went on when Anki showed the answer again, as after an edit.
    wait(10)
    page.show_answer(TIMER_HTML + TIMER_JS_BACK)
    assert shown() == "01:05"

    page.show_question(TIMER_HTML + TIMER_JS_FRONT)
    wait(3)
    page.show_answer(TIMER_HTML + TIMER_JS_BACK)
    assert shown() == "00:03"


def test_timer_of_an_answer_without_its_question(card_page):
    page = card_page()

    page.show_answer(TIMER_HTML + TIMER_JS_BACK)

    assert page.text("#sheets2anki-timer") == "--:--"


# =============================================================================
# THE MARKDOWN LIBRARY
# =============================================================================


def test_cards_do_not_wait_for_the_network(page):
    # Regression: the answer of a card stayed invisible until marked.js was there.
    assert page.js("loads") == []

    click(page, "#ai-help-btn")
    click(page, "#ai-checker-btn")
    respond(page, "**x**")

    assert page.js("loads") == [MARKED_URL]
    assert page.js(f"document.querySelector('{BODY} strong').innerText") == "x"


def test_without_a_connection(card_page):
    page = card_page(online=False)
    page.show_answer(back("Mitosis"))

    assert shown_html(page, "**x**\n\ny <i>z</i>") == "**x**\n\ny <i>z</i>"
    # Markdown has only line breaks, HTML has paragraphs.
    space = f"getComputedStyle(document.querySelector('{BODY}').firstChild).whiteSpace"
    assert page.js(space) == "pre-line"
    assert shown_html(page, "<p>x</p>\n\n<p>y</p>") == "<p>x</p>\n\n<p>y</p>"
    assert page.js(space) == "normal"
    # It tried again, and will find it once there is a connection.
    assert page.js("loads") == [MARKED_URL] * 2
    page.js("online = true")
    respond(page, "**x**")
    assert shown_html(page, "**x**") == "<p><strong>x</strong></p>"


def test_slow_connection(page):
    page.js("""
        document.head.appendChild = function() {};
        var timeout = setTimeout, limit;
        setTimeout = function(f, ms) { limit = ms; return timeout(f, 10); };
        1""")

    assert shown_html(page, "**x**") == "**x**"
    assert page.js("limit") == 5000


def test_broken_library(page):
    page.js("var marked = {parse: function() { throw new Error('Oops'); }}; 1")
    click(page, "#ai-help-btn")

    respond(page, "**x**")
    page.wait_for(f"document.querySelector('{WINDOW}.show') !== null")

    assert page.text(BODY) == "⚠️ Oops"
    assert not is_loading(page, "help")
