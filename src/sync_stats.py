"""Counters and details collected during a synchronization."""

from dataclasses import dataclass
from dataclasses import field
from dataclasses import fields
from typing import Any


@dataclass
class SyncStats:
    """Statistics of a synchronization."""

    created: int = 0
    updated: int = 0
    deleted: int = 0
    errors: int = 0
    unchanged: int = 0
    skipped: int = 0
    # Notes whose cards are suspended, because they have nothing to ask yet
    blank_notes: int = 0
    # Decks that were not changed, because the user said no to ``ConfirmReplacement``
    refused: int = 0

    # Metrics of the spreadsheet (see RemoteDeck)
    remote_total_table_lines: int = 0
    remote_valid_note_lines: int = 0
    remote_invalid_note_lines: int = 0
    remote_ignored_ghost_rows: int = 0
    remote_sync_marked_lines: int = 0
    remote_total_potential_anki_notes: int = 0
    remote_potential_student_notes: int = 0
    remote_potential_missing_students_notes: int = 0
    remote_unique_students_count: int = 0
    remote_notes_per_student: dict[str, int] = field(default_factory=dict)

    error_details: list[str] = field(default_factory=list)
    update_details: list[dict[str, Any]] = field(default_factory=list)
    creation_details: list[dict[str, Any]] = field(default_factory=list)
    deletion_details: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def add_error(self, error_msg: str) -> None:
        """Adds an error to the statistics."""
        self.errors += 1
        self.error_details.append(error_msg)

    def set_remote_metrics(self, metrics: dict[str, Any]) -> None:
        """Copies the metrics returned by ``RemoteDeck.get_statistics``."""
        for name, value in metrics.items():
            setattr(self, f"remote_{name}", value)

    def merge(self, other: "SyncStats") -> None:
        """Adds the statistics of another deck to these."""
        # The same student usually appears in several decks, so counts of unique
        # students cannot be added up; the per-student totals below give the real one.
        for f in fields(self):
            mine, theirs = getattr(self, f.name), getattr(other, f.name)
            if isinstance(mine, dict):
                for key, count in theirs.items():
                    mine[key] = mine.get(key, 0) + count
            else:
                setattr(self, f.name, mine + theirs)
        from .templates_and_definitions import DEFAULT_STUDENT

        self.remote_unique_students_count = len(
            set(self.remote_notes_per_student) - {DEFAULT_STUDENT}
        )

    def has_changes(self) -> bool:
        """Checks if there were changes."""
        return bool(self.created or self.updated or self.deleted)

    def has_errors(self) -> bool:
        """Checks if there were errors."""
        return self.errors > 0


@dataclass
class DeckSyncResult:
    """Result of the synchronization of one deck."""

    deck_name: str
    deck_key: str
    deck_url: str
    success: bool
    stats: SyncStats = field(default_factory=SyncStats)
    was_new_deck: bool = False
    error_message: str | None = None


@dataclass
class SyncReport:
    """Result of a synchronization, as shown in its summary."""

    total_decks: int = 0
    total_stats: SyncStats = field(default_factory=SyncStats)
    deck_results: list[DeckSyncResult] = field(default_factory=list)
    # Problems that do not belong to a deck, such as a failed backup
    errors: list[str] = field(default_factory=list)
    # What else the user should know, such as removed data
    notices: list[str] = field(default_factory=list)
    was_cancelled: bool = False

    def add_deck_result(self, result: DeckSyncResult) -> None:
        """Adds the result of a deck."""
        self.deck_results.append(result)
        self.total_stats.merge(result.stats)

    @property
    def successful_decks(self) -> int:
        """Number of decks synchronized without errors."""
        return sum(
            result.success and not result.stats.refused for result in self.deck_results
        )

    @property
    def error_count(self) -> int:
        """Number of errors, in decks and elsewhere."""
        return self.total_stats.errors + len(self.errors)

    @property
    def is_complete(self) -> bool:
        """Checks that every deck was synchronized and nothing failed."""
        return self.successful_decks == self.total_decks and not self.errors

    @property
    def has_failed(self) -> bool:
        """Checks that nothing at all could be synchronized."""
        stats = self.total_stats
        has_notes = stats.has_changes() or stats.unchanged
        has_result = self.successful_decks or stats.refused or has_notes
        return not self.is_complete and not has_result
