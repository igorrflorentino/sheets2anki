"""
Templates and column definitions for the Sheets2Anki addon.

This module centralizes:
- Standardized spreadsheet column name definitions
- Placeholders for empty columns and the names of the tag branches
- HTML templates for Anki cards (their CSS and JavaScript live in ``card_assets``)
"""

import base64
import json
from collections.abc import Iterable

from .ai_service import get_pricing

# The other names were moved to card_assets, and can still be imported from here.
from .card_assets import AI_HELP_BUTTON_HTML  # noqa: F401
from .card_assets import AI_HELP_CSS  # noqa: F401
from .card_assets import AI_HELP_JS  # noqa: F401
from .card_assets import AI_HELP_JS_DESKTOP  # noqa: F401
from .card_assets import AI_HELP_JS_MOBILE_TEMPLATE  # noqa: F401
from .card_assets import CARD_SHOW_ALLWAYS_TEMPLATE  # noqa: F401
from .card_assets import CARD_SHOW_HIDE_TEMPLATE  # noqa: F401
from .card_assets import MARKERS_TEMPLATE  # noqa: F401
from .card_assets import REVERSE_INDICATOR_CSS  # noqa: F401
from .card_assets import REVERSE_INDICATOR_HTML  # noqa: F401
from .card_assets import TIMER_CSS  # noqa: F401
from .card_assets import TIMER_CSS_BETWEEN_SECTIONS  # noqa: F401
from .card_assets import TIMER_CSS_TOP_MIDDLE  # noqa: F401
from .card_assets import TIMER_HTML  # noqa: F401
from .card_assets import TIMER_JS_BACK  # noqa: F401
from .card_assets import TIMER_JS_FRONT  # noqa: F401

# =============================================================================
# CONTROL FIELDS
# =============================================================================

# Basic system fields
identifier = "ID"  # Unique question identifier (required)
students = "STUDENTS"  # Indicates which students are interested in studying this note
is_sync = "SYNC"  # Synchronization control field (true/false/1/0)
sanity_check = "[ ✅ / ❌ ] - SANITY CHECK"  # Sanity check/Quality control field

# =============================================================================
# MAIN FIELDS
# =============================================================================

# Main question fields
question = "QUESTION"  # Main question text / front of card
answer = "ANSWER"  # Succinct and atomic answer to the question
reverse = "REVERSE"  # Reverse question (Answer -> Question)

# =============================================================================
# DETAIL FIELDS
# =============================================================================

# Additional information about the question
info_1 = "COMPLEMENTARY INFO"  # Basic complementary information
info_2 = "DETAILED INFO"  # Additional detailed information

# =============================================================================
# EXAMPLE FIELDS
# =============================================================================

# Examples related to the question (up to 3 examples)
example_1 = "EXAMPLE 1"  # First example
example_2 = "EXAMPLE 2"  # Second example
mnemonic = "MNEMONIC"  # Mnemonic for memory aid

# =============================================================================
# MULTIMEDIA FIELDS
# =============================================================================

# Helps make information visually more attractive
multimedia_1 = "HTML IMAGE"  # HTML code for renderable images and illustrations
multimedia_2 = "HTML VIDEO"  # HTML code for embedded videos (YouTube, Vimeo, etc.)

# =============================================================================
# CATEGORIZATION FIELDS
# =============================================================================

# Hierarchical content categorization
hierarchy_1 = "IMPORTANCE"  # Question importance level
hierarchy_2 = "TOPIC"  # Main question topic
hierarchy_3 = "SUBTOPIC"  # Specific subtopic
hierarchy_4 = "CONCEPT"  # Atomic concept being asked (more refined than subtopic)

# =============================================================================
# METADATA FIELDS
# =============================================================================

# Context and source information
tags_1 = "BOARDS"  # Related exam boards
tags_2 = "LAST YEAR IN EXAM"  # Last year appeared in exam
tags_3 = "CAREERS"  # Related careers or professional areas
tags_4 = "OTHER TAGS"  # Additional tags for organization

# =============================================================================
# CUSTOMIZABLE EXTRA FIELDS
# =============================================================================

# Extra fields for user customization
extra_field_1 = "EXTRA FIELD 1"  # Extra field 1 - free use
extra_field_2 = "EXTRA FIELD 2"  # Extra field 2 - free use
extra_field_3 = "EXTRA FIELD 3"  # Extra field 3 - free use

# =============================================================================
# VALIDATION CONFIGURATIONS
# =============================================================================

# Fields required in spreadsheet headers (for parsing to work)
REQUIRED_HEADERS = [identifier, question, answer]

# Fields that should be included in Anki notes
NOTE_FIELDS = [
    identifier,  # Unique identifier
    hierarchy_1,  # Importance level
    hierarchy_2,  # Main topic
    hierarchy_3,  # Subtopic
    hierarchy_4,  # Atomic concept
    question,  # Question text
    reverse,  # Reverse question
    answer,  # Succinct answer (core of response)
    info_1,  # Complementary info
    info_2,  # Detailed info
    example_1,  # First example
    example_2,  # Second example
    mnemonic,  # Mnemonic for memory aid
    multimedia_1,  # HTML code for images and illustrations
    multimedia_2,  # HTML code for embedded videos
    extra_field_1,  # Extra field 1
    extra_field_2,  # Extra field 2
    extra_field_3,  # Extra field 3
    tags_1,  # Related exam boards
    tags_2,  # Exam year
    tags_3,  # Careers or professional areas
    tags_4,  # Additional tags
    sanity_check,  # Quality control field
]

# What a card is about, the most specific first. That is on its front, next to the question.
SUBJECTS = (hierarchy_4, hierarchy_3, hierarchy_2)

# What is on the back next to the answer, without what only sorts the cards
DETAILS = (
    info_1,
    info_2,
    example_1,
    example_2,
    mnemonic,
    multimedia_1,
    multimedia_2,
    extra_field_1,
    extra_field_2,
    extra_field_3,
)

# Every column the add-on understands
ALL_AVAILABLE_COLUMNS = [*NOTE_FIELDS, students, is_sync]

# =============================================================================
# CONSTANTS AND TEMPLATES
# =============================================================================

# Constant to identify if we are in development mode
# This constant will be changed to False during the build process
IS_DEVELOPMENT_MODE = True

# Hardcoded URLs for testing and simulations
TEST_SHEETS_URLS = [
    (
        "Sheets2Anki Template (Edit Link)",
        "https://docs.google.com/spreadsheets/d/1N-Va4ZzLUJBsD6wBaOkoeFTE6EnbZdaPBB88FYl2hrs/edit?usp=sharing",
    )
]


def _js_string(value: str) -> str:
    """
    Writes a string as a JavaScript literal that is safe inside a card template.

    There, ``{{`` would start a field and ``</script>`` would end the script.
    """
    return json.dumps(value).replace("{", "\\u007b").replace("<", "\\u003c")


def _js_base64(text: str) -> str:
    """
    Encodes a prompt for ``decodeBase64()`` in the card's JavaScript.

    Prompts are full of XML tags, line breaks and ``{placeholders}`` that neither the
    HTML parser nor Anki's template engine may see.
    """
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def generate_ai_assistance_js(
    mobile_enabled: bool = False,
    service: str = "gemini",
    model: str = "",
    api_key: str = "",
    prompt_help: str = "",
    prompt_ask: str = "",
    prompt_checker: str = "",
) -> str:
    """
    Generates the AI Assistance JavaScript of the cards.

    Args:
        mobile_enabled: Whether to embed the settings below, so that cards also work
            where the add-on does not run (AnkiMobile, AnkiDroid, AnkiWeb).
        service: "gemini", "claude" or "openai".
        model: Model id.
        api_key: API key of the service.
        prompt_help: Prompt template for AI Help.
        prompt_ask: Prompt template for AI Ask.
        prompt_checker: Prompt template for AI Checker.
    """
    if not mobile_enabled:
        return AI_HELP_JS_DESKTOP
    script = AI_HELP_JS_MOBILE_TEMPLATE
    for placeholder, value in {
        "{service_json}": _js_string(service),
        "{model_json}": _js_string(model),
        "{api_key_json}": _js_string(api_key),
        "{price_json}": json.dumps(get_pricing(model)),
        "{prompt_help_b64}": _js_base64(prompt_help),
        "{prompt_ask_b64}": _js_base64(prompt_ask),
        "{prompt_checker_b64}": _js_base64(prompt_checker),
    }.items():
        script = script.replace(placeholder, value)
    return script


# Default values for empty fields (will be converted to lowercase by clean_tag_text)
DEFAULT_IMPORTANCE = "[MISSING_IMPORTANCE]"
DEFAULT_TOPIC = "[MISSING_TOPIC]"
DEFAULT_SUBTOPIC = "[MISSING_SUBTOPIC]"
DEFAULT_CONCEPT = "[MISSING_CONCEPT]"
DEFAULT_STUDENT = "[MISSING_STUDENT]"

# Root deck name - non-modifiable constant by user
DEFAULT_PARENT_DECK_NAME = "Sheets2Anki"

# Tag prefixes (all lowercase for consistency - Anki tags are case-insensitive)
TAG_ROOT = "sheets2anki"
TAG_TOPICS = "topics"
TAG_SUBTOPICS = "subtopics"
TAG_CONCEPTS = "concepts"
TAG_EXAM_BOARDS = "boards"
TAG_YEARS = "years"
TAG_CAREERS = "careers"
TAG_IMPORTANCE = "importance"
TAG_ADDITIONAL = "other_tags"

# Notes that the user refused to delete after their rows were gone. The tag is in the
# collection, so it also tells the other computers of the user.
KEPT_TAG = f"{TAG_ROOT}::kept"

# =============================================================================
# CARD TEMPLATES
# =============================================================================


def _show(field: str, cloze: bool = False) -> str:
    """Returns the Anki replacement for a field."""
    return f"{{{{cloze:{field}}}}}" if cloze else f"{{{{{field}}}}}"


def _labeled(icon: str, label: str, content: str) -> str:
    return f"<b>{icon} {label.capitalize()}</b><br>{content}<br><br>"


def _sections(template: str, fields: Iterable[str]) -> str:
    return "".join(
        template.format(field_name=field.capitalize(), field_value=field)
        for field in fields
    )


def _timer_parts(position: str) -> dict[str, str]:
    """Returns the timer pieces for each place in the card (empty when hidden)."""
    parts = dict.fromkeys(("css", "top", "middle", "js_front", "js_back"), "")
    if position == "hidden":
        return parts
    parts["js_front"] = TIMER_JS_FRONT
    parts["js_back"] = TIMER_JS_BACK
    if position == "top_middle":
        parts["css"] = TIMER_CSS_TOP_MIDDLE
        parts["top"] = TIMER_HTML
    else:
        parts["css"] = TIMER_CSS_BETWEEN_SECTIONS
        parts["middle"] = TIMER_HTML
    return parts


def _question_and_answer(is_cloze: bool, is_reverse: bool) -> tuple[str, str]:
    """Returns the question and answer blocks for a kind of card."""
    if is_reverse:
        return (
            _labeled("❓", question, _show(reverse)),
            _labeled("❗️", answer, _show(question)),
        )
    answer_block = _labeled("❗️", answer, _show(answer))
    if is_cloze:
        # Many cloze rows have no separate answer: the cloze is the answer.
        answer_block = f"{{{{#{answer}}}}}{answer_block}{{{{/{answer}}}}}"
    return _labeled("❓", question, _show(question, cloze=is_cloze)), answer_block


def _sanity_check_footer() -> str:
    return f"""
    {{{{#{sanity_check}}}}}
    <hr style="border: 0; height: 1px; background: #ccc; margin-top: 20px; margin-bottom: 10px;">
    <div class="sanity-check-container" style="text-align: center; padding: 10px; background: rgba(128, 128, 128, 0.1); border-radius: 8px;">
      <span style="font-weight: bold; color: #555;">Sanity Check:</span> {{{{{sanity_check}}}}}
    </div>
    {{{{/{sanity_check}}}}}
    """


def _ai_components(enabled: bool | None) -> str:
    """Returns the AI Assistance part of the back of the card."""
    from .config_manager import get_ai_assistance_config

    config = get_ai_assistance_config()
    if not (config["enabled"] if enabled is None else enabled):
        return ""
    # The API key is only ever written into the cards when mobile support is on, since
    # card templates are uploaded to AnkiWeb and included in shared decks.
    script = generate_ai_assistance_js(
        mobile_enabled=enabled is None and config["mobile_enabled"],
        service=config["service"],
        model=config["model"],
        api_key=config["api_key"],
        prompt_help=config["prompt"],
        prompt_ask=config["prompt_ask"],
        prompt_checker=config["prompt_checker"],
    )
    return AI_HELP_CSS + AI_HELP_BUTTON_HTML + script


def create_card_template(
    is_cloze: bool = False,
    timer_position: str | None = None,
    ai_assistance_enabled: bool | None = None,
    is_reverse: bool = False,
) -> dict[str, str]:
    """
    Creates the HTML of both sides of a card.

    Args:
        is_cloze: Whether the note type is a cloze.
        timer_position: "top_middle", "between_sections" or "hidden". None reads the
            setting.
        ai_assistance_enabled: Whether the back has the AI buttons. None reads the
            setting.
        is_reverse: Whether REVERSE is asked and QUESTION is the answer.

    Returns:
        ``{"qfmt": front, "afmt": back}``
    """
    from .config_manager import get_timer_position

    timer = _timer_parts(timer_position or get_timer_position())
    question_block, answer_block = _question_and_answer(is_cloze, is_reverse)
    context = MARKERS_TEMPLATE.format(text="CONTEXT", observation="")
    context += _sections(
        CARD_SHOW_ALLWAYS_TEMPLATE,
        [hierarchy_1, hierarchy_2, hierarchy_3, hierarchy_4],
    )
    card = MARKERS_TEMPLATE.format(text="CARD", observation="")
    if is_reverse:
        card += REVERSE_INDICATOR_HTML
    card += question_block

    styles = (REVERSE_INDICATOR_CSS if is_reverse else "") + timer["css"]
    start = styles + timer["top"] + context + timer["middle"] + card
    details = _sections(CARD_SHOW_HIDE_TEMPLATE, DETAILS)
    back = (
        start
        + answer_block
        + MARKERS_TEMPLATE.format(text="INFORMATION", observation="May be empty")
        + details
        + MARKERS_TEMPLATE.format(text="TAGS", observation="May be empty")
        + _sections(CARD_SHOW_HIDE_TEMPLATE, [tags_1, tags_2, tags_3, tags_4])
        + _sanity_check_footer()
        + _ai_components(ai_assistance_enabled)
        + timer["js_back"]
    )
    return {"qfmt": start + timer["js_front"], "afmt": back}
