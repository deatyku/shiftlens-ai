from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.app.imports import ShiftBundle


def ratio(numerator: int | Fraction, denominator: int) -> Fraction | None:
    return Fraction(numerator, denominator) if denominator else None


def display(value: int | Fraction | None, scale: int = 1) -> str | None:
    return None if value is None else f"{Fraction(value) * scale:.2f}"


def state_seconds(intervals: Iterable[tuple[str, datetime, datetime]]) -> dict[str, int]:
    totals = dict.fromkeys(("RUN", "STOP", "BREAK", "NO_SIGNAL"), 0)
    second = timedelta(seconds=1)
    for kind, start, end in intervals:
        totals[kind] += (end - start) // second
    return totals


@dataclass(frozen=True)
class OeeResult:
    shift_seconds: int
    planned_seconds: int
    run_seconds: int
    stop_seconds: int
    break_seconds: int
    ideal_cycle_s: Decimal
    active_cavities: int
    target_good: int
    produced: int
    rejected: int
    quality_scope: str
    unknown_seconds: int = 0

    @property
    def ideal_seconds_per_part(self) -> Fraction:
        return Fraction(self.ideal_cycle_s) / self.active_cavities

    @property
    def good(self) -> int:
        return self.produced - self.rejected

    @property
    def observed_seconds(self) -> int:
        return self.planned_seconds - self.unknown_seconds

    @property
    def availability(self) -> Fraction | None:
        return ratio(self.run_seconds, self.observed_seconds)

    @property
    def performance(self) -> Fraction | None:
        return ratio(self.produced * self.ideal_seconds_per_part, self.run_seconds)

    @property
    def quality(self) -> Fraction | None:
        return ratio(self.good, self.produced)

    @property
    def direct_oee(self) -> Fraction | None:
        return ratio(self.good * self.ideal_seconds_per_part, self.observed_seconds)

    @property
    def oee(self) -> Fraction | None:
        availability, performance, quality = self.availability, self.performance, self.quality
        if availability is None or performance is None or quality is None:
            return self.direct_oee
        return availability * performance * quality

    def to_api(self, *, historical: bool = False) -> dict:
        """Serialize the shared numerical view, adding history-only fields when requested."""
        per_part = self.ideal_seconds_per_part
        theoretical = self.planned_seconds / per_part
        availability, performance, quality, oee = self.availability, self.performance, self.quality, self.oee
        warnings = []
        if self.unknown_seconds:
            warnings.append("INCOMPLETE_TELEMETRY")
        if availability is None:
            warnings.append("NO_OBSERVED_TIME" if self.unknown_seconds else "NO_PLANNED_TIME")
        if performance is None:
            warnings.append("NO_RUN_TIME")
        elif performance > 1:
            warnings.append("PERFORMANCE_OVER_100")
        if quality is None:
            warnings.append("NO_PRODUCTION")
        plan_delta = self.good - self.target_good if not self.unknown_seconds else None
        speed_seconds = self.run_seconds - self.produced * per_part
        data = {
            "coverage_percent": display(ratio(self.observed_seconds, self.planned_seconds), 100),
            "time": {
                "shift_seconds": self.shift_seconds,
                "planned_seconds": self.planned_seconds,
                "run_seconds": self.run_seconds,
                "stop_seconds": self.stop_seconds,
                "break_seconds": self.break_seconds,
                "unknown_seconds": self.unknown_seconds,
                "observed_seconds": self.observed_seconds,
            },
            "standard": {
                "ideal_cycle_s": format(self.ideal_cycle_s, "f"),
                "active_cavities": self.active_cavities,
            },
            "production": {
                "target_good": self.target_good,
                "produced": self.produced,
                "good": self.good,
                "rejected": self.rejected,
                "shortfall": None if plan_delta is None else max(-plan_delta, 0),
                "plan_completion_percent": (None if plan_delta is None
                                            else display(ratio(self.good, self.target_good), 100)),
                "plan_delta": plan_delta,
                "quality_scope": self.quality_scope,
            },
            "metrics": {
                "scope": "OBSERVED_WINDOW" if self.unknown_seconds else "WHOLE_SHIFT",
                "availability_percent": display(availability, 100),
                "performance_percent": display(performance, 100),
                "quality_percent": display(quality, 100),
                "oee_percent": display(oee, 100),
                "full_shift_oee_percent": None if self.unknown_seconds else display(oee, 100),
            },
            "losses": {
                "theoretical_parts": display(theoretical),
                "availability_parts": display(self.stop_seconds / per_part),
                "performance_parts": display(speed_seconds / per_part),
                "quality_parts": display(self.rejected),
                "unknown_capacity_parts": display(self.unknown_seconds / per_part),
                "total_gap_from_theoretical_parts": display(theoretical - self.good),
            },
            "warnings": warnings,
        }
        if historical:
            data["production"]["reject_rate_percent"] = display(ratio(self.rejected, self.produced), 100)
            data["losses"]["performance_seconds"] = display(speed_seconds)
        return data


def calculate_oee(bundle: ShiftBundle) -> OeeResult:
    """Calculate exact OEE for the observation window of a validated shift."""
    totals = state_seconds((state.kind, state.start, state.end) for state in bundle.states)
    shift, quality = bundle.shift, bundle.quality
    return OeeResult(
        shift_seconds=(shift.end - shift.start) // timedelta(seconds=1),
        planned_seconds=shift.planned_seconds,
        run_seconds=totals["RUN"],
        stop_seconds=totals["STOP"],
        break_seconds=totals["BREAK"],
        ideal_cycle_s=shift.ideal_cycle_s,
        active_cavities=shift.active_cavities,
        target_good=shift.target_good,
        produced=quality.produced,
        rejected=quality.rejected,
        quality_scope=quality.scope,
        unknown_seconds=totals["NO_SIGNAL"],
    )
