"""Associate source evidence with STOP using the import half-open intervals."""

from bisect import bisect_right
from collections import Counter

from .models import Evidence, MatchedEvidence, State, StopMatch


def match_stops(states: tuple[State, ...], messages: tuple[Evidence, ...],
                notes: tuple[Evidence, ...]) -> tuple[StopMatch, ...]:
    stops = tuple(state for state in states if state.kind == "STOP")
    starts = [stop.start for stop in stops]
    ends = [stop.end for stop in stops]
    matched: list[list[Evidence]] = [[] for _ in stops]
    for item in messages:
        index = bisect_right(starts, item.message_at) - 1
        if index >= 0 and item.message_at < stops[index].end:
            matched[index].append(item)
    for item in notes:
        first = bisect_right(ends, item.start)
        for index in range(first, len(stops)):
            if stops[index].start >= item.end:
                break
            matched[index].append(item)
    counts = Counter(item.record_id for links in matched for item in links)
    return tuple(StopMatch(stop, tuple(
        MatchedEvidence(item.record_id, item.kind, item.text, item.message_at,
                        item.start, item.end, item.source, counts[item.record_id])
        for item in links
    )) for stop, links in zip(stops, matched))
