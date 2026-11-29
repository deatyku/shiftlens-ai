from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from backend.app.oee import display


@dataclass(frozen=True)
class SlowCycleSeries:
    start: datetime
    end: datetime
    first_cycle_no: int
    last_cycle_no: int
    duration_counts: tuple[tuple[int, int], ...]
    ideal_cycle_s: Decimal
    active_cavities: int

    @property
    def cycle_count(self) -> int:
        return sum(count for _, count in self.duration_counts)

    def to_api(self) -> dict:
        ideal = Fraction(self.ideal_cycle_s)
        excess = sum((duration - ideal) * count for duration, count in self.duration_counts)
        return {
            "start_at": self.start.isoformat(timespec="seconds"),
            "end_at": self.end.isoformat(timespec="seconds"),
            "first_cycle_no": self.first_cycle_no,
            "last_cycle_no": self.last_cycle_no,
            "cycle_count": self.cycle_count,
            "ideal_cycle_s": format(self.ideal_cycle_s, "f"),
            "max_duration_s": self.duration_counts[-1][0],
            "duration_counts": {str(duration): count for duration, count in self.duration_counts},
            "excess_seconds": display(excess),
            "equivalent_parts": display(excess * self.active_cavities / ideal),
        }


def find_slow_cycles(
    cycles: Iterable[tuple[int, datetime, int]],
    run_intervals: Iterable[tuple[datetime, datetime]],
    *,
    ideal_cycle_s: Decimal,
    active_cavities: int,
) -> tuple[SlowCycleSeries, ...]:
    """Group consecutive, touching slow cycles contained in the same RUN interval."""
    runs = sorted(run_intervals)
    run_starts = [start for start, _ in runs]
    samples = sorted((end - timedelta(seconds=duration), end, number, duration)
                     for number, end, duration in cycles)
    groups = []
    previous_boundary = None
    for start, end, number, duration in samples:
        run_index = bisect_right(run_starts, start) - 1
        if duration <= ideal_cycle_s or run_index < 0 or end > runs[run_index][1]:
            previous_boundary = None
            continue
        if (run_index, number, start) != previous_boundary:
            groups.append([])
        groups[-1].append((start, end, number, duration))
        previous_boundary = (run_index, number + 1, end)

    return tuple(
        SlowCycleSeries(group[0][0], group[-1][1], group[0][2], group[-1][2],
                        tuple(sorted(Counter(sample[3] for sample in group).items())),
                        ideal_cycle_s, active_cavities)
        for group in groups
    )
