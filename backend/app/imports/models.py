from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Mapping, NoReturn


@dataclass(frozen=True)
class ImportIssue:
    file: str
    row: int | None
    field: str | None
    code: str


class ImportValidationError(ValueError):
    def __init__(self, issue: ImportIssue):
        self.issues = (issue,)
        super().__init__(f"{issue.file}: {issue.code}")


@dataclass(frozen=True)
class SourceFile:
    content: bytes
    sha256: str


@dataclass(frozen=True)
class SourceRow:
    file: str
    row: int
    values: Mapping[str, str]

    def reject(self, field: str | None, code: str) -> NoReturn:
        raise ImportValidationError(ImportIssue(self.file, self.row, field, code))


@dataclass(frozen=True)
class Shift:
    machine_id: str
    shift_id: str
    product: str
    start: datetime
    end: datetime
    planned_seconds: int
    ideal_cycle_s: Decimal
    active_cavities: int
    target_good: int
    source: SourceRow


@dataclass(frozen=True)
class Interval:
    start: datetime
    end: datetime
    source: SourceRow


@dataclass(frozen=True)
class State(Interval):
    record_id: str
    kind: str


@dataclass(frozen=True)
class Cycle:
    cycle_no: int
    end: datetime
    duration_s: int
    produced: int
    source: SourceRow


@dataclass(frozen=True)
class Quality:
    scope: str
    produced: int
    rejected: int
    source: SourceRow


@dataclass(frozen=True)
class Evidence:
    record_id: str
    kind: str
    text: str
    message_at: datetime | None
    start: datetime | None
    end: datetime | None
    source: SourceRow


@dataclass(frozen=True)
class MatchedEvidence(Evidence):
    matched_stop_count: int


@dataclass(frozen=True)
class StopMatch:
    state: State
    evidence: tuple[MatchedEvidence, ...]


@dataclass(frozen=True)
class ShiftBundle:
    shift: Shift
    states: tuple[State, ...]
    planned_breaks: tuple[Interval, ...]
    cycles: tuple[Cycle, ...]
    quality: Quality
    messages: tuple[Evidence, ...]
    notes: tuple[Evidence, ...]
    stop_matches: tuple[StopMatch, ...]
    source_files: Mapping[str, SourceFile]
    bundle_sha256: str


@dataclass(frozen=True)
class HistoryBundle:
    shifts: tuple[ShiftBundle, ...]
    original_files: Mapping[str, SourceFile]
    bundle_sha256: str
