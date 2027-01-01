"""
Cards that have nothing to ask, because the user has only prepared their rows so far. They are
suspended until there is a question.
"""

import json

import pytest
from anki.cards import FSRSMemoryState

from src import backup_system as bs
from src import blank_cards
from src import note_sync
from src import templates_and_definitions as cols
from src.naming import BASIC
from src.naming import CLOZE
from src.naming import REVERSE
from src.sync_report import generate_simplified_view
from src.sync_stats import DeckSyncResult
from src.sync_stats import SyncReport
from tests.conftest import FULL
from tests.conftest import counts
from tests.test_backup_import import NoteType

HEADERS = (*FULL, "CONCEPT", cols.info_1)
CLOZES = "{{c1::a}} {{c2::b}} {{c3::c}}"
SUSPENDED, NEW, REVIEW = -1, 0, 2
MARK = {"s2a": "blank"}


def row(number, question="", answer="", sync="true", student="Ana", **more):
    """A row of the spreadsheet, for the columns in ``HEADERS``."""
    texts = {"ID": str(number), "QUESTION": question, "ANSWER": answer}
    texts |= {"SYNC": sync, "STUDENTS": student, **more}
    return [texts.get(name, "") for name in HEADERS]


def queues(note):
    return [card.queue for card in note.cards()]


def data(note):
    """What is stored next to the review history of the first card, apart from that."""
    return json.loads(note.cards()[0].custom_data or "{}")


def state(note):
    """Returns what Anki knows about the reviews of each card."""
    names = "id, ord, type, queue, due, ivl, factor, reps, lapses, left, odue, odid"
    return note.col.db.all(
        f"select {names}, flags, data from cards where nid = ? order by ord", note.id
    )


@pytest.fixture
def sync(connect, students):
    """Synchronizes a deck with these rows: ``stats = sync(row(1))``."""
    students("Ana")
    deck = connect()

    def run(*rows, **options):
        return deck.sync(*rows, headers=HEADERS, **options)

    run.deck = deck
    return run


@pytest.fixture
def note(sync):
    """Returns a note by its ID, as it is in Anki now."""
    return lambda key="Ana_1": sync.deck.notes()[key]


@pytest.fixture
def as_in_310(col):
    """Brings cards back, as if version 3.1.0 had made them, which did not suspend any."""

    def change(note):
        blank_cards.resume(col, note)

    return change


@pytest.mark.unit
class TestWhatIsBlank:
    @pytest.mark.parametrize(
        ("texts", "expected"),
        [
            ({}, True),
            ({"QUESTION": "Capital of France?"}, False),
            ({"QUESTION": "<img src=map.png>"}, False),
            ({"QUESTION": " \u00a0 ", "ANSWER": "Paris", "IMPORTANCE": "High"}, True),
            # The front shows what a card is about, too. But then it takes an answer.
            ({"CONCEPT": "Mitochondrion"}, True),
            ({"CONCEPT": "Mitochondrion", "ANSWER": " "}, True),
            ({"CONCEPT": "Mitochondrion", "ANSWER": "Makes ATP"}, False),
            ({"SUBTOPIC": "Organelles", "MNEMONIC": "Little organs"}, False),
            ({"TOPIC": "Cells", "ANSWER": "All living things have them"}, False),
            # These look empty, too.
            ({"QUESTION": "<br>", "ANSWER": "Paris"}, True),
            ({"QUESTION": "&nbsp;<DIV><br /></div>\n"}, True),
            ({"CONCEPT": "Mitochondrion", "ANSWER": "<div><br></div>"}, True),
            ({"CONCEPT": "&nbsp;", "ANSWER": "Makes ATP"}, True),
        ],
    )
    def test_texts(self, texts, expected):
        def text_of(name):
            return texts.get(name, "")

        assert blank_cards.is_blank(BASIC, text_of) == expected
        # Anki shows nothing of a concept without the clozes, but only an error.
        has_question = "QUESTION" in texts and not expected
        assert blank_cards.is_blank(CLOZE, text_of) == (not has_question)
        # The front of this one has the text in REVERSE, or else there is no note.
        assert not blank_cards.is_blank(REVERSE, text_of)

    def test_clozes_that_are_only_in_the_answer(self):
        """Version 3.0.3 made cloze notes of such rows, too, and Anki shows no error then."""
        texts = {"ANSWER": "It makes {{c1::ATP}}"}
        assert blank_cards.is_blank(CLOZE, lambda name: texts.get(name, ""))

        texts["CONCEPT"] = "Mitochondrion"

        assert not blank_cards.is_blank(CLOZE, lambda name: texts.get(name, ""))

    @pytest.mark.parametrize("name", [*cols.NOTE_FIELDS, cols.students])
    def test_where_the_answer_to_a_concept_may_be(self, name):
        """
        The user may explain a concept in any column that is on the back. What only sorts the
        cards, or tells what the user thinks of the row, is no explanation.
        """
        no_answers = {
            *(cols.identifier, cols.students, cols.reverse, cols.sanity_check),
            *(cols.hierarchy_1, cols.hierarchy_2, cols.hierarchy_3, cols.hierarchy_4),
            *(cols.tags_1, cols.tags_2, cols.tags_3, cols.tags_4),
        }
        texts = {name: "It makes ATP"}
        about = {"CONCEPT": "Mitochondrion"} if name != "CONCEPT" else {}

        # Without a concept, only the question is on the front.
        assert blank_cards.is_blank(BASIC, lambda n: texts.get(n, "")) == (
            name != "QUESTION"
        )
        texts |= about
        assert blank_cards.is_blank(BASIC, lambda n: texts.get(n, "")) == (
            name in no_answers
        )


@pytest.mark.integration
class TestUntilThereIsAQuestion:
    def test_a_prepared_row(self, col, sync, note):
        stats = sync(row(1), row(2, "q", "a"))

        # Regression: this card came up in the reviews, without anything on either side.
        assert (queues(note()), data(note())) == ([SUSPENDED], MARK)
        assert (queues(note("Ana_2")), data(note("Ana_2"))) == ([NEW], {})
        assert (counts(stats), stats.blank_notes) == ({"created": 2}, 1)
        [card] = note().cards()

        stats = sync(row(1, answer="a"), row(2, "q", "a"))
        assert (counts(stats), stats.blank_notes) == ({"updated": 1, "unchanged": 1}, 1)
        assert queues(note()) == [SUSPENDED]

        stats = sync(row(1, "q1", "a"), row(2, "q", "a"))

        assert (counts(stats), stats.blank_notes) == ({"updated": 1, "unchanged": 1}, 0)
        assert stats.update_details[0]["changes"] == [
            "QUESTION: '' → 'q1'",
            "Cards are not suspended any more",
        ]
        [now] = note().cards()
        assert (now.id, now.type, now.queue, now.due) == (card.id, NEW, NEW, card.due)
        assert data(note()) == {}
        assert not stats.warnings

    def test_nothing_changes_while_there_is_none(self, col, sync):
        """Otherwise, AnkiWeb would get all these cards again and again."""

        def now():
            cards = col.db.all("select * from cards")
            return cards, col.mod, col.undo_status().last_step

        sync(row(1), row(2))
        before = now()

        stats = sync(row(1), row(2))

        assert (counts(stats), stats.blank_notes) == ({"unchanged": 2}, 2)
        assert now() == before

    @pytest.mark.parametrize(
        ("card_type", "queue", "due"),
        [
            (0, NEW, 7),
            (1, 1, 1_700_000_600),  # a time
            (3, 3, 5),  # It is learned again, in some days.
            (2, REVIEW, 50),
        ],
    )
    def test_cards_of_earlier_versions(
        self, col, sync, note, as_in_310, card_type, queue, due
    ):
        """The user may even have studied them."""
        sync(row(1), row(2))
        for key in ("Ana_1", "Ana_2"):
            as_in_310(note(key))
        [card] = note().cards()
        card.type, card.queue, card.due, card.ivl, card.reps = (
            card_type,
            queue,
            due,
            9,
            4,
        )
        col.update_card(card)
        before = state(note())

        stats = sync(row(1), row(2))

        assert (queues(note()), data(note())) == ([SUSPENDED], MARK)
        assert (counts(stats), stats.blank_notes) == ({"updated": 2}, 2)
        changes = [detail["changes"] for detail in stats.update_details]
        assert changes == [["Cards suspended until there is a question"]] * 2
        # The user may miss the card that they have studied, but not the other one.
        [warning] = stats.warnings
        assert "1 note(s) have nothing to ask" in warning
        assert "no question: Ana_1. Their cards are suspended" in warning
        sync(row(1, "q"), row(2))
        assert state(note()) == before

    def test_the_question_is_gone(self, col, sync, note, study):
        sync(row(1, "q1", "a"), row(2, "q2", "a"))
        study(note())
        [card] = note().cards()
        # Anki's newer scheduler stores some more.
        card.memory_state = FSRSMemoryState(stability=12.5, difficulty=6.25)
        card.desired_retention, card.decay, card.last_review_time = (
            0.9,
            0.2,
            1_700_000_000,
        )
        card.lapses, card.flags, card.factor = 1, 3, 2300
        col.update_card(card)
        before = state(note())

        stats = sync(row(1, "", "a"), row(2, "q2", "a"))

        assert queues(note()) == [SUSPENDED]
        [warning] = stats.warnings
        assert "1 note(s) have nothing to ask" in warning
        assert "no question: Ana_1. Their cards are suspended" in warning
        # To say it once is enough.
        assert not sync(row(1, "", "a"), row(2, "q2", "a")).warnings
        assert not sync(row(1, "q1", "a"), row(2, "q2", "a")).warnings
        assert state(note()) == before

    @pytest.mark.parametrize(
        "others", [{}, {"CONCEPT": "Mitochondrion", "ANSWER": "It makes ATP"}]
    )
    def test_all_cards_of_a_cloze_question(self, col, sync, note, others):
        """
        Regression: if there was no question for a while, the user lost the reviews of all
        its cards but one. A concept is no question for these cards.
        """
        sync(row(1, CLOZES, **others))
        for number, card in enumerate(note().cards(), 1):
            card.type, card.queue, card.ivl, card.reps = 2, REVIEW, 10 * number, number
            col.update_card(card)
        before, note_type = state(note()), note().mid

        for _ in range(2):
            stats = sync(row(1, **others))

            assert stats.blank_notes == 1
            assert "no question: Ana_1. Their cards are suspended" in stats.warnings[0]
            assert (queues(note()), note().mid) == ([SUSPENDED] * 3, note_type)
            # Nothing changes if the user brings them back: Anki only shows an error.
            col.sched.unsuspend_cards(note().card_ids())

        assert counts(sync(row(1, CLOZES, **others))) == {"updated": 1}
        assert (state(note()), note().mid) == (before, note_type)

    @pytest.mark.parametrize(
        ("question", "going_on"), [(CLOZES, [0, 1, 2]), ("q", [1])]
    )
    def test_a_new_question_with_fewer_clozes(
        self, col, sync, note, question, going_on
    ):
        """Without its cloze, a card has nothing to ask: Anki would only show an error."""
        sync(row(1, CLOZES))
        for card, reviews in zip(note().cards(), [1, 3, 2], strict=True):
            card.type, card.queue, card.reps = 2, REVIEW, reviews
            col.update_card(card)
        cards = [(card.id, card.reps, REVIEW) for card in note().cards()]
        sync(row(1))

        for expected in ({"updated": 1}, {"unchanged": 1}):
            stats = sync(row(1, "{{c1::a}} {{c3::c}} {{c4::d}}"))
            assert (counts(stats), stats.blank_notes) == (expected, 0)
            assert queues(note()) == [REVIEW, SUSPENDED, REVIEW, NEW]

        # The one that still waits may be the one with most reviews.
        sync(row(1, question))

        now = [(card.id, card.reps, card.queue) for card in note().cards()]
        assert now[: len(going_on)] == [cards[i] for i in going_on]
        assert data(note()) == {}

    @pytest.mark.parametrize(
        ("former", "question", "going_on", "others"),
        [
            ("{{c1::a}} {{c2::b}}", "{{c3::a}} {{c4::b}}", 2, [3]),
            ("{{c2::a}} {{c3::b}}", "{{c1::a}}", 0, []),
        ],
    )
    def test_a_new_question_with_other_clozes(
        self, col, sync, note, former, question, going_on, others
    ):
        """Otherwise, all reviews would stay behind in cards that wait for their clozes."""
        sync(row(1, former))
        first, best = note().cards()
        for card, reviews in ((first, 1), (best, 3)):
            card.type, card.queue, card.reps = 2, REVIEW, reviews
            col.update_card(card)
        sync(row(1))

        for _ in range(2):
            sync(row(1, question))

            cards = {
                card.id: (card.ord, card.reps, card.queue) for card in note().cards()
            }
            assert cards.pop(best.id) == (going_on, 3, REVIEW)
            assert cards.pop(first.id) == (first.ord, 1, SUSPENDED)
            assert [*cards.values()] == [(ordinal, 0, NEW) for ordinal in others]
            assert col.get_card(best.id).custom_data == ""

    def test_other_clozes_while_there_is_a_question(self, col, sync, note):
        """As in Anki itself: a card that loses its cloze stays, and tells the user so."""
        sync(row(1, "{{c1::a}}"))
        [card] = note().cards()
        card.type, card.queue, card.reps = 2, REVIEW, 3
        col.update_card(card)

        sync(row(1, "{{c2::a}}"))

        cards = [(card.ord, card.reps, card.queue) for card in note().cards()]
        assert cards == [(0, 3, REVIEW), (1, 0, NEW)]

    def test_clozes_in_a_note_type_that_303_forgot(self, col, sync, note):
        """If the title of a spreadsheet changed, that version made new note types."""
        others = [row(n, f"{CLOZES} {n}") for n in range(2, 6)]
        sync(row(1, CLOZES), *others)
        for card in note().cards():
            card.type, card.queue, card.ivl, card.reps = 2, REVIEW, 10, card.ord + 1
            col.update_card(card)
        before = state(note())
        old = note()
        old["ANSWER"] = "{{c1::x}}"  # That version did not remove the clozes there.
        col.update_note(old)
        note_type = note().note_type()
        note_type["name"] = f"Sheets2Anki - Old title - Ana - {CLOZE}"
        col.models.update_dict(note_type)
        sync.deck.as_in_303(note_types={})

        stats = sync(row(1), *others)

        assert "no question: Ana_1. Their cards are suspended" in stats.warnings[0]
        assert queues(note()) == [SUSPENDED] * 3
        sync(row(1, CLOZES), *others)
        assert state(note()) == before

    @pytest.mark.parametrize(
        ("question", "concept"),
        [("", "Mitochondrion"), ("What does it do?", "Mitochondrion"), ("", "")],
    )
    def test_clozes_that_303_allowed_in_the_answer(
        self, col, sync, note, question, concept
    ):
        """
        Regression: no question with clozes is missing in such a row. So a card about its
        concept must not wait for one, also if there is no question any more.
        """
        sync(row(1, CLOZES), row(2, CLOZES))
        for old in (note(), note("Ana_2")):
            old["QUESTION"], old["CONCEPT"] = question, concept
            old["ANSWER"] = "It makes {{c1::ATP}} {{c2::there}}"
            col.update_note(old)
            for card in old.cards():
                card.type, card.queue, card.reps = 2, REVIEW, [1, 3, 2][card.ord]
                col.update_card(card)
        best = note().cards()[1].id
        sync.deck.as_in_303()
        now = {"answer": old["ANSWER"], "CONCEPT": concept}

        for expected in ({"updated": 1}, {"unchanged": 1}):
            assert counts(sync(row(1, **now), row(2, sync="", **now))) == expected
            [card] = note().cards()
            queue = REVIEW if concept else SUSPENDED
            assert (card.id, card.reps, card.queue) == (best, 3, queue)
            assert note().note_type()["name"].endswith(f" - {BASIC}")
            assert note()["ANSWER"] == "It makes ATP there"
            # Nothing tells the add-on to change this one.
            assert queues(note("Ana_2")) == [queue] * 3
            assert note("Ana_2")["ANSWER"] == now["answer"]

        sync(row(1, "{{c1::It}} makes ATP", **now))

        [card] = note().cards()
        assert (card.id, card.reps, card.queue) == (best, 3, REVIEW)

    def test_another_kind_of_question(self, col, sync, note, study):
        """A note without a question may become one with clozes, and the other way round."""
        sync(row(1))
        [card_id] = note().card_ids()

        sync(row(1, CLOZES))

        assert (queues(note()), note().card_ids()[0]) == ([NEW] * 3, card_id)
        study(note())

        sync(row(1))
        sync(row(1, "q"))

        assert (queues(note()), note().card_ids()) == ([REVIEW], [card_id])
        assert note().note_type()["name"].endswith(f" - {BASIC}")

    def test_a_concept_instead_of_a_question(self, sync, note):
        """Its text on the back is the answer."""
        concept = {"CONCEPT": "Mitochondrion"}
        sync(row(1, **concept), row(2, **concept, **{cols.info_1: "It makes ATP"}))
        assert queues(note()) == [SUSPENDED]
        assert queues(note("Ana_2")) == [NEW]

        stats = sync(row(1, answer="It makes ATP", **concept), row(2, **concept))

        assert queues(note()) == [NEW]
        assert queues(note("Ana_2")) == [SUSPENDED]
        assert "have no question: Ana_2." in stats.warnings[0]

    def test_a_reverse_card(self, sync, note):
        """It asks something, and the add-on tells that the answer is missing."""
        stats = sync(row(1, REVERSE="r"))

        assert queues(note()) == [SUSPENDED]
        assert queues(note("Ana_1_REV")) == [NEW]
        assert stats.blank_notes == 1
        assert "the reverse card has no answer" in stats.warnings[0]


@pytest.mark.integration
class TestWhatBelongsToTheUser:
    def test_cards_that_they_have_suspended(self, col, sync, note):
        sync(row(1, "q1"), row(2, "q2"))
        col.sched.suspend_cards([*note().card_ids(), *note("Ana_2").card_ids()])

        # Losing and getting a question does not change that.
        stats = sync(row(1), row(2, "q2"))
        assert (data(note()), counts(stats)) == ({}, {"updated": 1, "unchanged": 1})
        assert not stats.warnings
        sync(row(1, "q1"), row(2, "q2"))

        assert queues(note()) == queues(note("Ana_2")) == [SUSPENDED]

    def test_one_of_several_cards_that_they_have_suspended(self, col, sync, note):
        sync(row(1, CLOZES))
        col.sched.suspend_cards([note().card_ids()[1]])

        sync(row(1))
        assert queues(note()) == [SUSPENDED] * 3
        sync(row(1, CLOZES))

        assert queues(note()) == [NEW, SUSPENDED, NEW]

    @pytest.mark.parametrize(
        ("suspended", "going_on", "queue"), [([1], 0, REVIEW), ([0, 1], 1, SUSPENDED)]
    )
    def test_a_new_question_with_other_clozes(
        self, col, sync, note, suspended, going_on, queue
    ):
        """
        Regression: the card with most reviews got the question, also if the user had
        suspended it. So the question never came up, although there was another card.
        """
        sync(row(1, "{{c1::a}} {{c2::b}}"))
        cards = note().cards()
        for card, reviews in zip(cards, [1, 3], strict=True):
            card.type, card.queue, card.reps = 2, REVIEW, reviews
            col.update_card(card)
        col.sched.suspend_cards([cards[i].id for i in suspended])
        sync(row(1))

        for _ in range(2):
            sync(row(1, "{{c3::new}}"))

            now = {card.id: (card.ord, card.queue) for card in note().cards()}
            assert now.pop(cards[going_on].id) == (2, queue)
            [other] = now
            assert now[other] == (1 - going_on, SUSPENDED)
            assert data(note()) == {}

    @pytest.mark.parametrize(
        ("is_suspended", "expected"),
        [(False, [(0, 3, REVIEW)]), (True, [(0, 0, NEW), (1, 3, SUSPENDED)])],
    )
    def test_a_blank_card_that_303_made_because_of_the_answer(
        self, col, sync, note, is_suspended, expected
    ):
        """If they have suspended it, its first question gets a new card, as in 3.1.0."""
        sync(row(1, "{{c2::x}}"))
        old = note()
        old["QUESTION"], old["ANSWER"] = "", "It makes {{c2::ATP}}"
        col.update_note(old)
        [card] = old.cards()
        card.type, card.queue, card.reps = 2, REVIEW, 3
        col.update_card(card)
        if is_suspended:
            col.sched.suspend_cards([card.id])
        sync.deck.as_in_303()

        sync(row(1, "{{c1::new}}", old["ANSWER"]))

        cards = [(card.ord, card.reps, card.queue) for card in note().cards()]
        assert cards == expected

    def test_cards_that_they_have_brought_back(self, col, sync, note):
        sync(row(1), row(2))
        for key in ("Ana_1", "Ana_2"):
            col.sched.unsuspend_cards(note(key).card_ids())

        stats = sync(row(1), row(2, "q2"))

        assert queues(note()) == [SUSPENDED], "There is still nothing to ask."
        assert not stats.warnings
        assert (queues(note("Ana_2")), data(note("Ana_2"))) == ([NEW], {})
        assert stats.update_details[1]["changes"] == ["QUESTION: '' → 'q2'"]
        # From now on, it is the user who decides about that one.
        col.sched.suspend_cards(note("Ana_2").card_ids())
        sync(row(1, "q1"), row(2, "q2"))
        assert queues(note("Ana_2")) == [SUSPENDED]

    def test_where_they_have_put_a_blank_card(self, col, sync, note, as_in_310):
        """That a card gets suspended is no change of its row, which would move it back."""
        sync(row(1))
        as_in_310(note())
        mine = col.decks.id(f"{col.decks.name(sync.deck.deck_id)}::Mine")
        col.set_deck(note().card_ids(), mine)

        for expected in ({"updated": 1}, {"unchanged": 1}):
            assert counts(sync(row(1))) == expected
            [card] = note().cards()
            assert (card.queue, card.did) == (SUSPENDED, mine)

    def test_card_types_that_they_have_added(self, col, sync, note):
        """Only the user knows what these ask."""
        sync(row(1, "q"), row(2))
        NoteType(col, note().mid).add_card_type("Mine", "ID")
        blank, mine = note("Ana_2").cards()
        mine.reps = 3
        col.update_card(mine)
        col.sched.unsuspend_cards([blank.id])

        stats = sync(row(1), row(2))

        assert queues(note()) == queues(note("Ana_2")) == [SUSPENDED, NEW]
        assert stats.blank_notes == 2
        # The user has never seen the other one that is suspended now.
        assert "1 note(s) have nothing to ask" in stats.warnings[0]
        assert "no question: Ana_1." in stats.warnings[0]
        sync(row(1, "q"), row(2, "q"))
        assert queues(note()) == queues(note("Ana_2")) == [NEW, NEW]

    def test_what_other_add_ons_have_stored(self, col, sync, note):
        """Anki has room for 100 bytes, and the mark takes 14, with the comma."""
        theirs = {"x": 1.5, "é": [True, None]}, {"x": 39 * "é"}, {"x": 39 * "é" + "y"}
        keys = "Ana_1", "Ana_2", "Ana_3"
        sync(row(1, "q"), row(2, "q"), row(3, "q"))
        for key, stored in zip(keys, theirs, strict=True):
            [card] = note(key).cards()
            card.custom_data = json.dumps(stored, ensure_ascii=False)
            col.update_card(card)

        stats = sync(row(1), row(2), row(3))

        # Without the mark, nobody would know that the last one has to come back.
        marks = MARK, MARK, {}
        assert [data(note(key)) for key in keys] == [
            stored | mark for stored, mark in zip(theirs, marks, strict=True)
        ]
        assert [queues(note(key)) for key in keys] == [[SUSPENDED], [SUSPENDED], [NEW]]
        assert not stats.errors
        sync(row(1, "q"), row(2, "q"), row(3, "q"))
        assert [data(note(key)) for key in keys] == [*theirs]
        assert [queues(note(key)) for key in keys] == [[NEW]] * 3

    def test_cards_in_a_filtered_deck(self, col, sync, note, study):
        sync(row(1, "q"))
        study(note())
        filtered = col.sched.get_or_create_filtered_deck(0)
        filtered.config.search_terms[0].search = "q"
        filtered_id = col.sched.add_or_update_filtered_deck(filtered).id
        before = state(note())

        sync(row(1))

        [card] = note().cards()
        assert (card.did, card.queue) == (filtered_id, SUSPENDED)
        sync(row(1, "q"))
        assert state(note()) == before
        col.sched.empty_filtered_deck(filtered_id)
        assert (queues(note()), note().cards()[0].due) == ([REVIEW], 50)

    def test_cards_in_a_deck_of_their_own(self, col, sync, note):
        sync(row(1, "q"))
        moved = note()
        col.set_deck(moved.card_ids(), mine := col.decks.id("Mine"))

        sync(row(1), row(2))
        [card] = moved.cards()
        assert (card.queue, card.did) == (SUSPENDED, mine)
        sync(row(1, "q"), row(2))
        [card] = moved.cards()
        assert (card.queue, card.did) == (NEW, mine)

        # If there is no row for it any more, it is only the user's.
        moved.load()
        moved["QUESTION"] = ""
        col.update_note(moved)
        sync(row(2))
        assert queues(moved) == [NEW]


@pytest.mark.integration
class TestOtherRows:
    def test_rows_that_are_not_synchronized_any_more(
        self, col, sync, note, study, as_in_310, students
    ):
        """Earlier versions made their cards, and they are still blank."""
        students("Ana", "Bia")
        bia = row(3, student="Bia")
        sync(row(1), row(2), bia, row(4, "q"))
        for key in ("Ana_1", "Ana_2", "Bia_3"):
            as_in_310(note(key))
        study(note())
        students("Ana")

        stats = sync(row(1, sync="false"), row(2), bia, row(4, "q", sync="false"))

        assert stats.blank_notes == 3
        assert [queues(note(key)) for key in ("Ana_1", "Ana_2", "Bia_3")] == [
            [SUSPENDED]
        ] * 3
        # The user may miss the one that they have studied.
        [warning] = stats.warnings
        assert "1 note(s) have nothing to ask" in warning
        assert "no question: Ana_1. Their cards are suspended" in warning
        assert queues(note("Ana_4")) == [NEW]
        # That the row has a question now does not change the card, which is still blank.
        sync(row(1, "q", sync="false"), row(2), bia, row(4, "q", sync="false"))
        assert queues(note()) == [SUSPENDED]
        # But the user may have written it into the note.
        edited = note()
        edited["QUESTION"] = "q"
        col.update_note(edited)
        sync(row(1, "q", sync="false"), row(2), bia, row(4, "q", sync="false"))
        assert queues(note()) == [REVIEW]

    def test_a_damaged_card_without_a_row(self, col, sync, note, as_in_310):
        """It does not keep the others from being synchronized."""
        sync(row(1), row(2), row(3, "q"))
        for key in ("Ana_1", "Ana_2"):
            as_in_310(note(key))
        # Anki refuses to store a card with such a long name.
        col.db.execute(
            "update cards set data = ? where nid = ?",
            json.dumps({"cd": json.dumps({"stability": 1})}),
            note().id,
        )

        stats = sync(row(1, sync="false"), row(2, sync="false"), row(3, "q"))

        assert (counts(stats), stats.blank_notes) == ({"unchanged": 1, "errors": 1}, 2)
        assert "Error processing Ana_1:" in stats.error_details[0]
        assert (queues(note()), queues(note("Ana_2"))) == ([NEW], [SUSPENDED])

    def test_a_note_type_that_tells_nothing(self, col, sync, note):
        """Then nobody knows which card type is the one of the add-on."""
        sync(row(1), row(2, "q"))
        col.sched.unsuspend_cards(note().card_ids())
        # In Anki, a new card type starts as a copy of the one on the screen.
        NoteType(col, note().mid).add_card_type(">CONTEXT</h2>", "ID")
        sync.deck.as_in_303(note_types={str(note().mid): "Mine"})

        stats = sync(row(1, sync="false"), row(2, "q"))

        assert (stats.errors, stats.blank_notes) == (0, 0)
        assert queues(note()) == [NEW, NEW]

    def test_a_reverse_note_that_became_a_cloze_note(
        self, sync, note, study, use_note_type
    ):
        """If the user gives it another note type, it gets its own one back."""
        rows = row(1, REVERSE="r"), row(2, CLOZES)
        sync(*rows)
        card = study(note("Ana_1_REV"))
        use_note_type(note("Ana_2").mid, note("Ana_1_REV"))

        assert counts(sync(*rows)) == {"updated": 1, "unchanged": 2}

        [now] = note("Ana_1_REV").cards()
        assert now.note_type()["name"].endswith(f" - {REVERSE}")
        assert (now.id, now.queue) == (card.id, REVIEW)

    def test_rows_that_are_gone(self, col, sync):
        sync(row(1), row(2, "q"), row(3, "q"), row(4, "q"))

        stats = sync(row(2, "q"), row(3, "q"), row(4, "q"))

        assert counts(stats) == {"deleted": 1, "unchanged": 3}
        assert (stats.blank_notes, col.note_count()) == (0, 3)

    def test_the_user_refuses_the_synchronization(self, sync, note, as_in_310):
        rows = [row(n, f"q{n}", f"a{n}") for n in range(1, 9)]
        sync(*rows, row(9), row(10), row(11))
        as_in_310(note("Ana_11"))
        others = [row(n, f"other {n}", f"b{n}") for n in range(1, 8)]

        stats = sync(*others, row(8), row(9, "q"), row(10))

        assert (stats.refused, stats.blank_notes) == (1, 0)
        assert queues(note("Ana_8")) == queues(note("Ana_11")) == [NEW]
        assert queues(note("Ana_9")) == queues(note("Ana_10")) == [SUSPENDED]


@pytest.mark.integration
class TestLater:
    def test_cancelled_half_way(self, sync, note):
        """Each note and its cards fit together at any time."""

        def cancel(done, _total):
            if done == 2:
                raise KeyboardInterrupt

        sync(row(1), row(2, "q"), row(3), row(4, "q"))
        rows = row(1, "q"), row(2), row(3, "q"), row(4)

        with pytest.raises(KeyboardInterrupt):
            sync(*rows, progress=cancel)

        def states():
            notes = [note(f"Ana_{n}") for n in range(1, 5)]
            return [(n["QUESTION"], *queues(n), data(n)) for n in notes]

        now, later = ("q", NEW, {}), ("", SUSPENDED, MARK)
        assert states() == [now, later, later, now]
        sync(*rows)
        assert states() == [now, later, now, later]

    def test_an_earlier_version_on_another_computer(self, col, sync, note):
        """It writes the question into the note, but does not know that it is suspended."""
        sync(row(1))
        there = note()
        there["QUESTION"] = "q"
        col.update_note(there)

        stats = sync(row(1, "q"))

        assert (counts(stats), stats.blank_notes) == ({"updated": 1}, 0)
        assert (queues(note()), data(note()), stats.warnings) == ([NEW], {}, [])
        assert counts(sync(row(1, "q"))) == {"unchanged": 1}

    def test_after_a_restore(self, col, sync, note, study, tmp_path):
        """The backup has the cards as they were then."""
        sync(row(1, "q1"), row(2), row(3, "q3"))
        study(note())
        before = state(note())
        sync(row(1), row(2), row(3, "q3"))
        bs.create_backup(tmp_path / "blank.zip", with_deck=True)
        sync(row(1, "q1"), row(2, "q2"), row(3, "q3"))
        study(note("Ana_2"))

        bs.restore_backup(tmp_path / "blank.zip")

        assert (note()["QUESTION"], queues(note()), data(note())) == (
            "",
            [SUSPENDED],
            MARK,
        )
        sync(row(1, "q1"), row(2, "q2"), row(3, "q3"))
        assert state(note()) == before
        assert (queues(note("Ana_2")), data(note("Ana_2"))) == ([NEW], {})

    def test_an_old_collection(self, col, sync, note):
        """Until the user updates Anki's first scheduler, it refuses to suspend cards."""
        col.set_config("schedVer", 1)
        col._load_scheduler()

        assert counts(sync(row(1))) == {"created": 1}
        assert queues(note()) == [SUSPENDED]
        assert counts(sync(row(1, "q"))) == {"updated": 1}
        assert queues(note()) == [NEW]

    def test_anki_refuses(self, col, sync, note, monkeypatch):
        """Then the next synchronization does it."""

        def fail(*_):
            raise OSError("database is locked")

        sync(row(1, "q"))
        with monkeypatch.context() as patch:
            patch.setattr(type(col), "update_cards", fail)
            assert "database is locked" in sync(row(1)).error_details[0]
        assert (queues(note()), data(note())) == ([NEW], {})

        stats = sync(row(1))

        assert (counts(stats), queues(note())) == ({"updated": 1}, [SUSPENDED])
        with monkeypatch.context() as patch:
            patch.setattr(type(col.sched), "unsuspend_cards", fail)
            assert sync(row(1, "q")).errors == 1
        assert (queues(note()), data(note())) == ([SUSPENDED], MARK)

        sync(row(1, "q"))

        assert (queues(note()), data(note())) == ([NEW], {})


@pytest.mark.integration
def test_the_summary_tells_how_many(sync):
    stats = sync(row(1), row(2), row(3, "q"))
    report = SyncReport(total_decks=1)
    report.add_deck_result(DeckSyncResult("Biology", "x", "url", True, stats))

    html = generate_simplified_view(report)

    label = '<td class="label-col">Blank notes (Suspended, no question yet)</td>'
    assert f'{label}<td class="value-col"><span class="warning-bold">2</span>' in html


@pytest.mark.integration
def test_a_note_is_still_new(col, sync, note):
    """What the add-on has done with its cards is no use by the user."""
    sync(row(1))
    assert note_sync._is_unused(note())

    col.sched.unsuspend_cards(note().card_ids())
    assert note_sync._is_unused(note())
    col.sched.bury_cards(note().card_ids())
    assert not note_sync._is_unused(note())

    sync(row(2, "q"))
    col.sched.suspend_cards(note("Ana_2").card_ids())
    assert not note_sync._is_unused(note("Ana_2"))
