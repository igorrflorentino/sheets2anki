"""The HTML of the cards: the order of its parts, the timer, and text inside scripts."""

import json

import pytest

from src import templates_and_definitions as cols
from src.card_assets import AI_HELP_JS_DESKTOP
from src.card_assets import TIMER_HTML
from src.card_assets import TIMER_JS_BACK
from src.card_assets import TIMER_JS_FRONT
from src.config_manager import set_ai_assistance_config
from src.config_manager import set_timer_position

ODD_TEXT = "a\"b'c\\d\n{{Front}} {x} </script><!-- é 🎉 \u2028"


# =============================================================================
# TEMPLATES
# =============================================================================


@pytest.mark.unit
class TestTemplates:
    def positions(self, html: str, *texts: str) -> list[int]:
        """Returns where each text is, once it is sure that all are there once."""
        assert [html.count(text) for text in texts] == [1] * len(texts)
        return [html.index(text) for text in texts]

    @pytest.mark.parametrize(
        "position, parts",
        [
            ("top_middle", [TIMER_HTML, "CONTEXT", "CARD"]),
            ("between_sections", ["CONTEXT", TIMER_HTML, "CARD"]),
        ],
    )
    def test_the_place_of_the_timer(self, position, parts):
        card = cols.create_card_template(timer_position=position)

        for side, script in (("qfmt", TIMER_JS_FRONT), ("afmt", TIMER_JS_BACK)):
            places = self.positions(card[side], *parts, script)
            assert places == sorted(places)

    def test_without_a_timer(self):
        card = cols.create_card_template(timer_position="hidden")

        assert "timer" not in (card["qfmt"] + card["afmt"]).lower()

    def test_the_settings_are_used_unless_told_otherwise(self):
        set_timer_position("top_middle")
        set_ai_assistance_config(enabled=True)

        with_ai = cols.create_card_template()["afmt"]
        assert "position: fixed" in with_ai and AI_HELP_JS_DESKTOP in with_ai

        plain = cols.create_card_template(
            timer_position="between_sections", ai_assistance_enabled=False
        )["afmt"]
        assert "position: fixed" not in plain and "ai-help" not in plain

    def test_sections_of_the_back(self):
        back = cols.create_card_template(is_cloze=True)["afmt"]

        places = self.positions(
            back, "CONTEXT", "CARD", "INFORMATION", ">TAGS<", "Sanity Check:"
        )
        assert places == sorted(places)
        # The cloze is the answer of a row without one.
        assert "{{cloze:QUESTION}}" in back
        assert "{{#ANSWER}}<b>❗️ Answer</b>" in back

    def test_reverse_cards_say_so(self):
        reverse = cols.create_card_template(is_reverse=True)
        plain = cols.create_card_template()

        assert "{{REVERSE}}" in reverse["qfmt"] and "{{QUESTION}}" in reverse["afmt"]
        assert "{{QUESTION}}" not in reverse["qfmt"]
        assert "Reverse Card" in reverse["qfmt"]
        assert "Reverse Card" not in plain["qfmt"] + plain["afmt"]


# =============================================================================
# SETTINGS INSIDE THE CARDS
# =============================================================================


@pytest.mark.unit
class TestScript:
    def test_the_key_is_only_embedded_for_phones(self):
        settings = {"service": "claude", "model": "m", "api_key": "sk-1"}

        assert cols.generate_ai_assistance_js(**settings) == AI_HELP_JS_DESKTOP
        assert "sk-1" in cols.generate_ai_assistance_js(True, **settings)
        assert "sk-1" not in AI_HELP_JS_DESKTOP

    @pytest.mark.parametrize("mobile", [False, True])
    def test_nothing_that_means_something_to_anki(self, mobile):
        """Anki would take ``{{`` for a field, and drop an HTML comment."""
        script = cols.generate_ai_assistance_js(
            mobile, "gemini", ODD_TEXT, ODD_TEXT, ODD_TEXT, ODD_TEXT, ODD_TEXT
        )

        for text in ("{{", "<!--", "[$]", "[latex]", "[sound:"):
            assert text not in script
        assert script.count("</script>") == 1

    @pytest.mark.parametrize("text", ["", "simple", ODD_TEXT])
    def test_any_text_can_be_embedded(self, text, card_page):
        page = card_page()

        assert page.js(cols._js_string(text)) == text
        # What the script itself does with the prompts
        decode = "new TextDecoder().decode(Uint8Array.from(atob(code), c => c.charCodeAt(0)))"
        code = json.dumps(cols._js_base64(text))
        assert page.js(f"var code = {code}; {decode}") == text


# =============================================================================
# TIMER
# =============================================================================


@pytest.mark.integration
class TestTimer:
    FRONT = TIMER_HTML + TIMER_JS_FRONT
    BACK = TIMER_HTML + TIMER_JS_BACK
    TIMER = "#sheets2anki-timer"

    @pytest.fixture
    def page(self, card_page):
        """A page whose clock only moves when told to."""
        page = card_page()
        page.js("""
            sessionStorage.clear();
            var now = 1e12, running = {}, count = 0;
            Date.now = () => now;
            setInterval = (f, ms) => { running[++count] = f; return count; };
            clearInterval = (id) => { delete running[id]; };
            var wait = (seconds) => {
              now += seconds * 1000;
              Object.values(running).forEach((f) => f());
              return Object.keys(running).length;
            }; 1
        """)
        return page

    def test_it_runs_on_the_front_and_stops_on_the_back(self, page):
        page.show_question(self.FRONT)
        assert page.text(self.TIMER).endswith("00:00")

        assert page.js("wait(65)") == 1
        assert page.text(self.TIMER).endswith("01:05")

        page.show_answer(self.BACK)
        assert page.text(self.TIMER).endswith("01:05")
        assert page.js("wait(10)") == 0
        assert page.text(self.TIMER).endswith("01:05")

    def test_every_card_starts_at_zero(self, page):
        page.show_question(self.FRONT)
        page.js("wait(600)")
        page.show_question(self.FRONT)

        assert page.text(self.TIMER).endswith("00:00")
        # Regression: the timers of all earlier cards went on forever.
        assert page.js("wait(3)") == 1
        assert page.text(self.TIMER).endswith("00:03")

    def test_the_timer_ends_with_its_card(self, page):
        """The next card may be of another deck."""
        page.show_question(self.FRONT)
        page.show_question("Other deck")

        assert page.js("wait(1)") == 0

    def test_a_back_without_its_front(self, page):
        page.show_answer(self.BACK)

        assert page.text(self.TIMER).endswith("--:--")
