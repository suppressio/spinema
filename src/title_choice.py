"""title_choice.py — what to offer from a disc: the movie, or the episodes of a series.

Disc-neutral. choose_titles() sees the titles of a disc through a small shape
(Candidate): a number, a duration and segments (Segment), each a piece of
content with a hashable key and a duration. The same content played by two
titles has the same key: a DVD cell is keyed by (VTS, first sector, last
sector) (dvd.py), a Blu-ray play item by (clip, in time, out time) (sources.py).
Pure: no disc access, no I/O.
"""
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from typing import Protocol, Self

EPISODE_MIN = 20 * 60              # seconds: shorter titles are extras
EPISODE_RATIO = 0.5                # titles at least this share of the longest: episodes
CONTAINED = 0.8                    # share of a title inside another: it is part of it
DISJOINT = 0.5                     # sharing less than this of the shorter: different content


@dataclass(frozen=True)
class Segment:
    """A piece of a title's content, as long as it plays there: a cell of a DVD
    title, a play item of a Blu-ray playlist. `key` names the content."""
    key: Hashable
    duration: float        # seconds


class Ordered(Hashable, Protocol):
    """What numbers the titles of a disc and orders them: a DVD title number,
    a playlist id."""

    def __lt__(self, other: Self, /) -> bool: ...


class Candidate[N: Ordered](Protocol):
    """A title as choose_titles() sees it: nothing of the disc it comes from.
    `duration` is the title's own; `segments` its content in play order."""

    @property
    def number(self) -> N: ...

    @property
    def duration(self) -> float: ...

    @property
    def segments(self) -> Sequence[Segment]: ...


type Content = dict[Hashable, float]     # seconds of a title's content, by segment key


def _content(t: Candidate[Ordered]) -> Content | None:
    """What the title plays, or None if it is no candidate: an extra (under
    EPISODE_MIN), or a fake title replaying a segment (a real one plays each once)."""
    segments = list(t.segments)
    if t.duration < EPISODE_MIN or len({s.key for s in segments}) != len(segments):
        return None
    return {s.key: s.duration for s in segments}


def _shared(a: Content, b: Content) -> float:
    """Seconds of content the two titles have in common."""
    return sum(a[k] for k in a.keys() & b.keys())


def choose_titles[T: Candidate[Ordered]](parsed: Sequence[T]) -> list[T]:
    """What to offer from the disc: the movie, or the episodes of a series.

    Judged on the content of the titles (their segments and their time), not on
    their order or on the menus; passes in this order:
    1. short titles (extras) and titles replaying a segment (fake titles of copy
       protections: a real title plays each segment once) are left out;
    2. titles with the same segments are one: the first;
    3. a title with >= 80% of its time inside each of two or more others that
       barely overlap each other is a "play all": left out;
    4. titles sharing half of the shorter one's time are versions (cuts) of one
       thing: the longest;
    5. of the rest, those of similar length (>= half the longest) are the episodes
       in title order, if more than one; else the longest is the movie.
    A disc where nothing passes gets its longest title."""
    content: dict[Ordered, Content] = {}
    for t in parsed:
        c = _content(t)
        if c is not None:
            content[t.number] = c
    seen: set[frozenset[Hashable]] = set()
    for t in parsed:
        if t.number in content:
            key = frozenset(content[t.number])
            if key in seen:
                del content[t.number]
            seen.add(key)
    totals = {n: sum(c.values()) for n, c in content.items()}

    def play_all(n: Ordered) -> bool:
        inside = [m for m in content
                  if m != n and _shared(content[m], content[n]) >= CONTAINED * totals[m]]
        return sum(1 for m in inside if all(
            _shared(content[m], content[o]) < DISJOINT * min(totals[m], totals[o])
            for o in inside if o != m)) >= 2

    units = [n for n in content if not play_all(n)]
    groups: list[Ordered] = []                    # the longest of each group of versions
    for n in sorted(units, key=lambda n: (-totals[n], n)):
        if not any(_shared(content[n], content[g]) >= DISJOINT * min(totals[n], totals[g])
                   for g in groups):
            groups.append(n)
    by_number = {t.number: t for t in parsed}
    kept = [by_number[n] for n in groups]
    if not kept:
        return [max(parsed, key=lambda t: t.duration)]
    longest = max(kept, key=lambda t: t.duration)
    episodes = [t for t in kept if t.duration >= EPISODE_RATIO * longest.duration]
    return sorted(episodes, key=lambda t: t.number) if len(episodes) > 1 else [longest]
