from bisect import bisect_right
from collections.abc import Callable, Mapping
import csv
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from io import StringIO
from pathlib import Path
import re
from types import MappingProxyType

from .evidence import match_stops
from .models import (
    Cycle, Evidence, HistoryBundle, ImportIssue, ImportValidationError, Interval,
    Quality, Shift, ShiftBundle, SourceFile, SourceRow, State,
)


SCHEMAS = {
    "shifts.csv": "product start end planned_seconds ideal_cycle_s active_cavities target_good",
    "states.csv": "record_id start end state",
    "planned_breaks.csv": "start end",
    "cycles.csv": "cycle_no end duration_s produced",
    "quality.csv": "scope produced rejected",
    "messages.csv": "record_id time message",
    "notes.csv": "record_id start end comment",
}
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")
BIGINT_MAX = (1 << 63) - 1
SECOND = timedelta(seconds=1)


def read_csv(name: str, content: bytes) -> tuple[SourceRow, ...]:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportValidationError(ImportIssue(name, None, None, "INVALID_ENCODING")) from None
    reader = csv.reader(StringIO(text, newline=""), strict=True)
    number = 1
    try:
        header = next(reader, [])
        columns = {"machine_id", "shift_id", *SCHEMAS[name].split()}
        if len(header) != len(columns) or set(header) != columns:
            raise ImportValidationError(ImportIssue(name, number, None, "INVALID_HEADER"))
        rows = []
        number = 2
        for raw in reader:
            if len(raw) != len(header):
                raise ImportValidationError(ImportIssue(name, number, None, "INVALID_ROW"))
            fields = dict(zip(header, raw))
            for field, value in fields.items():
                if not value.strip():
                    raise ImportValidationError(ImportIssue(name, number, field, "REQUIRED_FIELD"))
                if "\x00" in value:
                    raise ImportValidationError(ImportIssue(name, number, field, "INVALID_VALUE"))
            rows.append(SourceRow(name, number, MappingProxyType(fields)))
            number = reader.line_num + 1
        return tuple(rows)
    except csv.Error:
        raise ImportValidationError(ImportIssue(name, number, None, "INVALID_CSV")) from None


def one_row(name: str, rows: tuple[SourceRow, ...]) -> SourceRow:
    if len(rows) != 1:
        raise ImportValidationError(ImportIssue(name, rows[1].row if rows else None, None, "EXPECTED_ONE_ROW"))
    return rows[0]


def integer(row: SourceRow, field: str, minimum: int = 0, maximum: int = BIGINT_MAX) -> int:
    text = row.values[field]
    if not re.fullmatch(r"[0-9]+", text) or len(text.lstrip("0")) > 19:
        row.reject(field, "INVALID_INTEGER")
    value = int(text.lstrip("0") or "0")
    if not minimum <= value <= maximum:
        row.reject(field, "INVALID_INTEGER")
    return value


def ideal_cycle(row: SourceRow) -> Decimal:
    field = "ideal_cycle_s"
    text = row.values[field]
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", text):
        row.reject(field, "INVALID_DECIMAL")
    value = Decimal(text)
    if value <= 0:
        row.reject(field, "INVALID_DECIMAL")
    return value


def timestamp(row: SourceRow, field: str) -> datetime:
    text = row.values[field]
    if TIMESTAMP.fullmatch(text):
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            pass
    row.reject(field, "INVALID_TIMESTAMP")


def interval(row: SourceRow, shift: Shift | None = None) -> Interval:
    start, end = timestamp(row, "start"), timestamp(row, "end")
    if start >= end:
        row.reject("end", "INVALID_INTERVAL")
    if shift is not None:
        if start < shift.start:
            row.reject("start", "TIMESTAMP_OUTSIDE_SHIFT")
        if end > shift.end:
            row.reject("end", "TIMESTAMP_OUTSIDE_SHIFT")
    return Interval(start, end, row)


def require_shift(rows: tuple[SourceRow, ...], shift: Shift) -> None:
    for row in rows:
        if row.values["machine_id"] != shift.machine_id:
            row.reject("machine_id", "SHIFT_MISMATCH")
        if row.values["shift_id"] != shift.shift_id:
            row.reject("shift_id", "SHIFT_MISMATCH")


def state_timeline(rows: tuple[SourceRow, ...], shift: Shift, *, historical=False) -> tuple[State, ...]:
    allowed = {"RUN", "STOP", "BREAK"}
    if historical:
        allowed.add("NO_SIGNAL")
    states = []
    for row in rows:
        bounds = interval(row, shift)
        kind = row.values["state"]
        if kind not in allowed:
            row.reject("state", "INVALID_VALUE")
        states.append(State(bounds.start, bounds.end, row, row.values["record_id"], kind))
    states.sort(key=lambda state: state.start)
    previous_end = shift.start
    for state in states:
        if state.start < previous_end:
            state.source.reject("start", "OVERLAPPING_STATES")
        if state.start > previous_end:
            state.source.reject("start", "STATE_GAP")
        previous_end = state.end
    if previous_end != shift.end:
        if states:
            states[-1].source.reject("end", "STATE_GAP")
        raise ImportValidationError(ImportIssue("states.csv", None, None, "STATE_GAP"))
    return tuple(states)


def planned_breaks(rows: tuple[SourceRow, ...], states: tuple[State, ...], shift: Shift) -> tuple[Interval, ...]:
    breaks = tuple(sorted((interval(row, shift) for row in rows), key=lambda item: item.start))
    expected = {state.start: state.end for state in states if state.kind == "BREAK"}
    matched_starts = set()
    for item in breaks:
        if item.start in matched_starts:
            item.source.reject("start", "DUPLICATE_ID")
        if item.start not in expected:
            item.source.reject("start", "BREAK_MISMATCH")
        if item.end != expected[item.start]:
            item.source.reject("end", "BREAK_MISMATCH")
        matched_starts.add(item.start)
    if matched_starts != expected.keys():
        raise ImportValidationError(ImportIssue("planned_breaks.csv", None, None, "BREAK_MISMATCH"))
    covered = shift.end - shift.start - sum((item.end - item.start for item in breaks), timedelta())
    if covered // SECOND != shift.planned_seconds:
        shift.source.reject("planned_seconds", "PLANNED_SECONDS_MISMATCH")
    return breaks


def cycles_in_run(rows: tuple[SourceRow, ...], states: tuple[State, ...], shift: Shift) -> tuple[Cycle, ...]:
    runs = [state for state in states if state.kind == "RUN"]
    starts = [run.start for run in runs]
    seen = set()
    located = []
    for row in rows:
        cycle = Cycle(integer(row, "cycle_no", 1), timestamp(row, "end"),
                      integer(row, "duration_s", 1), integer(row, "produced"), row)
        if cycle.cycle_no in seen:
            row.reject("cycle_no", "DUPLICATE_ID")
        seen.add(cycle.cycle_no)
        if not shift.start < cycle.end <= shift.end:
            row.reject("end", "CYCLE_OUTSIDE_RUN")
        if cycle.duration_s > (cycle.end - shift.start) // SECOND:
            row.reject("end", "CYCLE_OUTSIDE_RUN")
        start = cycle.end - timedelta(seconds=cycle.duration_s)
        index = bisect_right(starts, start) - 1
        if index < 0 or cycle.end > runs[index].end:
            row.reject("end", "CYCLE_OUTSIDE_RUN")
        located.append((start, cycle))
    located.sort(key=lambda item: item[0])
    previous_end = shift.start
    for start, cycle in located:
        if start < previous_end:
            cycle.source.reject("end", "OVERLAPPING_CYCLES")
        previous_end = cycle.end
    return tuple(cycle for _, cycle in located)


def load_shift(directory: Path) -> ShiftBundle:
    """Load one complete P0 shift, or raise a structured error without returning any data."""
    sources, tables = _read_tables(lambda name: (directory / name).read_bytes())
    return _validate_shift(tables, sources)


def load_shift_files(files: Mapping[str, bytes]) -> ShiftBundle:
    """Validate a complete bundle already read by the HTTP layer."""
    sources, tables = _read_tables(files.__getitem__)
    return _validate_shift(tables, sources)


def _read_tables(read_file: Callable[[str], bytes]):
    sources = {}
    tables = {}
    for name in SCHEMAS:
        try:
            content = read_file(name)
        except (FileNotFoundError, KeyError):
            raise ImportValidationError(ImportIssue(name, None, None, "MISSING_FILE")) from None
        except OSError:
            raise ImportValidationError(ImportIssue(name, None, None, "UNREADABLE_FILE")) from None
        sources[name] = SourceFile(content, sha256(content).hexdigest())
        tables[name] = read_csv(name, content)
    return sources, tables


def _source_digest(sources: Mapping[str, SourceFile]) -> str:
    manifest = "".join(f"{name}:{sources[name].sha256}\n" for name in sorted(sources))
    return sha256(manifest.encode("utf-8")).hexdigest()


def _validate_shift(tables, sources, *, historical=False) -> ShiftBundle:
    row = one_row("shifts.csv", tables["shifts.csv"])
    bounds = interval(row)
    shift = Shift(
        row.values["machine_id"], row.values["shift_id"], row.values["product"], bounds.start, bounds.end,
        integer(row, "planned_seconds", 1), ideal_cycle(row),
        integer(row, "active_cavities", 1, (1 << 31) - 1), integer(row, "target_good"), row,
    )
    for rows in tables.values():
        require_shift(rows, shift)
    ids = set()
    for name in ("states.csv", "messages.csv", "notes.csv"):
        for item in tables[name]:
            record_id = item.values["record_id"]
            if record_id in ids:
                item.reject("record_id", "DUPLICATE_ID")
            ids.add(record_id)

    states = state_timeline(tables["states.csv"], shift, historical=historical)
    breaks = planned_breaks(tables["planned_breaks.csv"], states, shift)
    cycles = cycles_in_run(tables["cycles.csv"], states, shift)
    row = one_row("quality.csv", tables["quality.csv"])
    quality = Quality(row.values["scope"], integer(row, "produced"), integer(row, "rejected"), row)
    expected_scope = "observed_cycles_only" if any(state.kind == "NO_SIGNAL" for state in states) else "whole_shift"
    if quality.scope != expected_scope:
        row.reject("scope", "QUALITY_SCOPE_MISMATCH" if historical else "INVALID_VALUE")
    if quality.rejected > quality.produced:
        row.reject("rejected", "INVALID_QUALITY_COUNTS")
    if quality.produced != sum(cycle.produced for cycle in cycles):
        row.reject("produced", "PRODUCTION_MISMATCH")

    messages = []
    for row in tables["messages.csv"]:
        time = timestamp(row, "time")
        if not shift.start <= time < shift.end:
            row.reject("time", "TIMESTAMP_OUTSIDE_SHIFT")
        messages.append(Evidence(row.values["record_id"], "CONTROLLER_MESSAGE", row.values["message"],
                                 time, None, None, row))
    notes = []
    for row in tables["notes.csv"]:
        bounds = interval(row, shift)
        notes.append(Evidence(row.values["record_id"], "SUPERVISOR_NOTE", row.values["comment"],
                              None, bounds.start, bounds.end, row))
    messages, notes = tuple(messages), tuple(notes)
    return ShiftBundle(shift, states, breaks, cycles, quality, messages, notes,
                       match_stops(states, messages, notes), MappingProxyType(sources),
                       _source_digest(sources))


def _projection(name, rows):
    columns = ("machine_id", "shift_id", *SCHEMAS[name].split())
    stream = StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(columns)
    writer.writerows(sorted(tuple(row.values[column] for column in columns) for row in rows))
    content = stream.getvalue().encode("utf-8")
    return SourceFile(content, sha256(content).hexdigest())


def _load_history(read_file: Callable[[str], bytes]) -> HistoryBundle:
    originals, tables = _read_tables(read_file)
    groups = {}
    for row in tables["shifts.csv"]:
        key = (row.values["machine_id"], row.values["shift_id"])
        if key in groups:
            row.reject("shift_id", "DUPLICATE_ID")
        groups[key] = {name: [] for name in SCHEMAS}
    if not groups:
        raise ImportValidationError(ImportIssue("shifts.csv", None, None, "EMPTY_BATCH"))

    machines = {machine for machine, _ in groups}
    source_ids = set()
    for name, rows in tables.items():
        for row in rows:
            key = (row.values["machine_id"], row.values["shift_id"])
            if key not in groups:
                row.reject("shift_id" if key[0] in machines else "machine_id", "SHIFT_MISMATCH")
            for field in ("start", "end", "time"):
                value = row.values.get(field, "")
                if TIMESTAMP.fullmatch(value) and not value.endswith("+05:00"):
                    row.reject(field, "INVALID_UTC_OFFSET")
            if (record_id := row.values.get("record_id")) is not None:
                if record_id in source_ids:
                    row.reject("record_id", "DUPLICATE_ID")
                source_ids.add(record_id)
            groups[key][name].append(row)

    shifts = []
    for group in groups.values():
        projections = {name: _projection(name, rows) for name, rows in group.items()}
        shifts.append(_validate_shift(group, projections, historical=True))
    return HistoryBundle(tuple(shifts), MappingProxyType(originals), _source_digest(originals))


def load_history(directory: Path) -> HistoryBundle:
    """Validate a participant historical package before opening a database transaction."""
    return _load_history(lambda name: (directory / name).read_bytes())


def load_history_files(files: Mapping[str, bytes]) -> HistoryBundle:
    """Validate historical CSVs already loaded as original bytes."""
    return _load_history(files.__getitem__)
