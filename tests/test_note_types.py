"""Note types of connected decks: ownership, creation, renaming and templates."""

import pytest

from src import config_manager as cm
from src import naming
from src import note_types
from src import templates_and_definitions as cols
from src.naming import parse_note_type_name

DECK = "Biology"


@pytest.mark.unit
class TestNames:
    @pytest.mark.parametrize(
        ("student", "kind", "name"),
        [
            ("Ana", "Basic", "Sheets2Anki - Biology - Ana - Basic"),
            ("Ana - Silva", "Cloze", "Sheets2Anki - Biology - Ana - Silva - Cloze"),
            (None, "Reverse", "Sheets2Anki - Biology - Reverse"),
        ],
    )
    def test_names_can_be_read_back(self, student, kind, name):
        assert naming.note_type_name(DECK, student, kind) == name
        assert parse_note_type_name(name, DECK) == (student, kind)

    @pytest.mark.parametrize(
        ("name", "deck", "students", "expected"),
        [
            # The deck name itself contains the separator.
            ("Sheets2Anki - A - B - Ana - Basic", "A - B", (), ("Ana", "Basic")),
            # The deck was renamed, but the note type was not: known students help.
            ("Sheets2Anki - Old - Ana - Basic", "New", ("Ana",), ("Ana", "Basic")),
            (
                "Sheets2Anki - Old - Ana - Silva - Basic",
                "New",
                ("Silva", "Ana - Silva"),
                ("Ana - Silva", "Basic"),
            ),
            ("Sheets2Anki - Old - Ana - Basic", "New", (), None),
            ("Sheets2Anki - Old - Ana - Basic", None, (), None),
            ("Sheets2Anki - Biology - Ana - Basic+", DECK, (), None),
            ("Basic", DECK, (), None),
            ("Other - Biology - Ana - Basic", DECK, (), None),
        ],
    )
    def test_unclear_names(self, name, deck, students, expected):
        assert parse_note_type_name(name, deck, students) == expected


@pytest.mark.integration
class TestDeckNoteTypes:
    def types(self, col, deck):
        return note_types.DeckNoteTypes(col, deck.url)

    def test_types_are_created_once_and_registered(self, col, connect):
        deck = connect()

        created = self.types(col, deck).get("Ana", "Cloze")

        assert created["name"] == "Sheets2Anki - Biology - Ana - Cloze"
        assert created["type"] == 1
        assert [field["name"] for field in created["flds"]] == cols.NOTE_FIELDS
        assert deck.info["note_types"] == {str(created["id"]): created["name"]}
        assert self.types(col, deck).get("Ana", "Cloze")["id"] == created["id"]

    def test_a_deleted_type_is_created_again(self, col, connect):
        deck = connect()
        first = self.types(col, deck).get("Ana", "Basic")
        col.models.remove(first["id"])

        second = self.types(col, deck).get("Ana", "Basic")

        assert second["id"] != first["id"]
        assert col.models.get(second["id"])["name"] == first["name"]

    def test_a_type_renamed_in_anki_is_still_found(self, col, connect):
        deck = connect()
        created = self.types(col, deck).get("Ana", "Basic")
        created["name"] = "My favorite"
        col.models.update_dict(created)

        assert self.types(col, deck).get("Ana", "Basic")["id"] == created["id"]

    def test_types_missing_in_the_configuration_are_adopted(
        self, col, connect, students
    ):
        students("Ana")
        deck = connect()
        name = naming.note_type_name(DECK, "Ana", "Basic")
        existing = note_types.create_model(col, name, "Basic")
        note_types.create_model(col, naming.note_type_name(DECK, "Bia", "Basic"), "x")

        found = self.types(col, deck)
        found.adopt_by_name()

        assert found.registered == {existing["id"]}
        assert found.owners == {existing["id"]: ("Ana", "Basic")}
        assert deck.info["note_types"] == {str(existing["id"]): name}

    def test_types_of_other_decks_are_told_apart(self, col, connect):
        first, second = connect("S1", "One"), connect("S2", "Two")
        mine = self.types(col, first).get("Ana", "Basic")["id"]
        shared = self.types(col, first).get("Bia", "Basic")["id"]
        other = self.types(col, second).get("Ana", "Basic")["id"]
        cm.register_note_types(second.url, {shared: "x"})

        types = self.types(col, first)
        assert types.registered == {mine, shared}
        assert types.exclusive == {mine}
        assert types.foreign == {other}

        cm.disconnect_deck(second.url)
        assert self.types(col, first).foreign == {other}

    def test_every_student_ever_seen_is_known(self, students):
        students("Ana", available_students=["Ana", "Bia"])
        cm.update_student_sync_history({"Caio"})

        assert note_types.known_students() == [
            "Ana",
            "Bia",
            "Caio",
            cols.DEFAULT_STUDENT,
        ]


@pytest.mark.integration
class TestRenaming:
    def test_types_follow_the_deck(self, col, connect, students):
        students("Ana")
        deck = connect(name="Bio")
        deck.sync(["1", "q", "a", "true", "Ana"])
        cm.register_note_types(deck.url, {77: "not one of ours", 78: "Sheets2Anki - ?"})
        (type_id,) = {note.mid for note in deck.notes().values()}

        assert note_types.rename_deck_in_note_types(col, deck.url, "Bio", "Bio 2") == 1

        assert col.models.get(type_id)["name"] == "Sheets2Anki - Bio 2 - Ana - Basic"
        assert deck.info["note_types"] == {
            str(type_id): "Sheets2Anki - Bio 2 - Ana - Basic",
            "77": "not one of ours",
            "78": "Sheets2Anki - ?",
        }

    def test_a_type_that_is_gone_from_anki(self, col, connect, students):
        students("Ana")
        deck = connect(name="Bio")
        cm.register_note_types(deck.url, {5: "Sheets2Anki - Bio - Ana - Basic"})

        assert note_types.rename_deck_in_note_types(col, deck.url, "Bio", "New") == 0
        assert deck.info["note_types"] == {"5": "Sheets2Anki - New - Ana - Basic"}


@pytest.mark.integration
class TestTemplateUpdate:
    def outdated(self, col, name, kind="Basic"):
        """Creates a note type as an older version would have left it."""
        note_type = note_types.create_model(col, name, kind)
        question = "{{cloze:QUESTION}}" if kind == "Cloze" else "{{QUESTION}}"
        note_type["tmpls"][0].update(qfmt=question, afmt=question + "{{ANSWER}}")
        col.models.update_dict(note_type)
        return note_type["id"]

    def front(self, col, note_type_id):
        return col.models.get(note_type_id)["tmpls"][0]["qfmt"]

    def test_every_type_of_the_add_on_is_updated(self, col, connect):
        deck = connect()
        basic = self.outdated(col, "Sheets2Anki - Gone - Ana - Basic")
        cloze = self.outdated(col, "Sheets2Anki - Gone - Ana - Cloze", "Cloze")
        reverse = self.outdated(col, "Renamed by the user", "Reverse")
        cm.register_note_types(
            deck.url, {reverse: "Sheets2Anki - Biology - Ana - Reverse"}
        )
        copy = self.outdated(col, "Sheets2Anki - Gone - Ana - Basic copy")
        users = col.models.by_name("Basic")["tmpls"]

        assert note_types.update_existing_note_type_templates(col) == (3, [])

        for type_id, kind in ((basic, "Basic"), (cloze, "Cloze"), (reverse, "Reverse")):
            expected = cols.create_card_template(
                is_cloze=kind == "Cloze", is_reverse=kind == "Reverse"
            )
            assert self.front(col, type_id) == expected["qfmt"]
        assert self.front(col, copy) == "{{QUESTION}}"
        assert col.models.by_name("Basic")["tmpls"] == users
        assert note_types.update_existing_note_type_templates(col) == (0, [])

    def test_no_one_way_sync_is_caused(self, col):
        self.outdated(col, "Sheets2Anki - Gone - Ana - Basic")
        col.db.execute("update col set scm = 0, ls = 1")

        note_types.update_existing_note_type_templates(col)

        assert not col.schema_changed()

    def test_missing_fields_are_added(self, col):
        note_type = note_types.create_model(col, "Sheets2Anki - Old - Basic", "Basic")
        field = next(f for f in note_type["flds"] if f["name"] == cols.sanity_check)
        note_type["tmpls"][0].update(qfmt="{{QUESTION}}", afmt="{{ANSWER}}")
        col.models.remove_field(note_type, field)
        col.models.update_dict(note_type)

        assert note_types.update_existing_note_type_templates(col) == (1, [])
        names = [f["name"] for f in col.models.get(note_type["id"])["flds"]]
        assert cols.sanity_check in names

    def test_a_second_card_of_the_user_stays(self, col):
        note_type = note_types.create_model(col, "Sheets2Anki - X - Basic", "Basic")
        extra = col.models.new_template("Mine")
        extra.update(qfmt="{{ANSWER}}?", afmt="{{QUESTION}}")
        col.models.add_template(note_type, extra)
        note_type["tmpls"][0]["qfmt"] = "{{QUESTION}}"
        col.models.update_dict(note_type)

        assert note_types.update_existing_note_type_templates(col) == (1, [])

        first, second = col.models.get(note_type["id"])["tmpls"]
        assert "CONTEXT" in first["qfmt"]
        assert second["qfmt"] == "{{ANSWER}}?"

    def test_one_failure_does_not_stop_the_others(self, col, monkeypatch):
        bad = self.outdated(col, "Sheets2Anki - A - Basic")
        good = self.outdated(col, "Sheets2Anki - B - Basic")
        update = col.models.update_dict

        def fail_for_one(note_type, **options):
            if note_type["id"] == bad:
                raise RuntimeError("boom")
            return update(note_type, **options)

        monkeypatch.setattr(col.models, "update_dict", fail_for_one)

        assert note_types.update_existing_note_type_templates(col) == (
            1,
            ["Sheets2Anki - A - Basic: boom"],
        )
        assert "CONTEXT" in self.front(col, good)
        # The failure is not forgotten: the next sync tries again.
        monkeypatch.undo()
        assert self.front(col, bad) == "{{QUESTION}}"


@pytest.mark.integration
@pytest.mark.parametrize("position", cm.TIMER_POSITIONS)
@pytest.mark.parametrize("kind", naming.KINDS)
@pytest.mark.parametrize("ai", ["off", "desktop", "mobile"])
def test_anki_accepts_every_template(col, position, kind, ai):
    """Anki refuses a template with an unknown field or an unclosed section."""
    cm.set_timer_position(position)
    cm.set_ai_assistance_config(
        enabled=ai != "off", api_key="KEY{{x}}", mobile_enabled=ai == "mobile"
    )
    note_type = note_types.create_model(col, "Sheets2Anki - X - " + kind, kind)
    note = col.new_note(note_type)
    for name in cols.NOTE_FIELDS:
        note[name] = f"<{name}> value"
    note["QUESTION"] = "The {{c1::sun}}"
    col.add_note(note, 1)

    (card,) = note.cards()
    front, back = card.question(), card.answer()

    assert "Invalid" not in front + back
    assert ("timer" in front.lower()) is (position != "hidden")
    shown = "REVERSE" if kind == naming.REVERSE else "QUESTION"
    assert ("The" if shown == "QUESTION" else "<REVERSE> value") in front
    assert "<ANSWER> value" not in front
    assert ("<ANSWER> value" in back) is (kind != naming.REVERSE)
    assert ("requestAIHelp" in back) is (ai != "off")
    assert "requestAIHelp" not in front
    assert ("KEY" in back) is (ai == "mobile")
