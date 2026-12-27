"""title_choice.py — what to offer from a disc: the movie, or the episodes of a series.

Disc-neutral. TitleChoice.choose() sees the titles of a disc through a small shape
(Candidate): a number, a duration and segments (Segment), each a piece of
content with a hashable key and a duration. The same content played by two
titles has the same key: a DVD cell is keyed by (VTS, first sector, last
sector) (dvd.py), a Blu-ray play item by (clip, in time, out time) (sources.py).
Pure: no disc access, no I/O.

TitleChoice is a template method (#181, #349): the passes are shared, and a
disc type subclasses it to name its titles in the log and, where it needs to,
to override the hooks (which titles are candidates, which version of one thing
is kept, what a series is offered as) with what only it knows (Blu-ray: 3D, the
audio languages, the play-all's order, #350).
"""
import logging
from abc import ABC, abstractmethod
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from typing import Protocol, Self

log = logging.getLogger("bd3d_fs")

EPISODE_MIN = 20 * 60              # seconds: shorter titles are extras
EPISODE_RATIO = 0.5                # titles at least this share of the longest: episodes
CONTAINED = 0.8                    # share of a title inside another: it is part of it
DISJOINT = 0.5                     # sharing less than this of the shorter: different content
VARIANT_EXTRA = 30                 # seconds: a title's content plus at most this is a variant of it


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
    """A title as TitleChoice sees it: nothing of the disc it comes from.
    `duration` is the title's own; `segments` its content in play order."""

    @property
    def number(self) -> N: ...

    @property
    def duration(self) -> float: ...

    @property
    def segments(self) -> Sequence[Segment]: ...


type Content = dict[Hashable, float]     # seconds of a title's content, by segment key


def shared(a: Content, b: Content) -> float:
    """Seconds of content the two titles have in common."""
    return sum(a[k] for k in a.keys() & b.keys())


class TitleChoice[T: Candidate[Ordered]](ABC):
    """The choice of what to offer, shared by every disc type. A subclass says
    how its titles are named in the log, and may override the hooks candidates(),
    version() and series(); their defaults are the disc-neutral choice."""

    @abstractmethod
    def name(self, title: T) -> str:
        """The title as the log names it: "title 3", "playlist 00800"."""

    def candidates(self, parsed: Sequence[T]) -> Sequence[T]:
        """Hook: the titles the passes look at, at least one; default: all. An
        override logs those it leaves out."""
        return parsed

    def version(self, group: list[T]) -> T:
        """Hook: which of the versions (cuts) of one thing, or of two titles with
        the same content, is offered. `group` is longest first (the same content:
        in the disc's order); must return one of its members. Default: the first.
        A shorter one may then fall under half of the longest title (short)."""
        return group[0]

    def series(self, episodes: list[T], parsed: Sequence[T]) -> list[T]:  # noqa: ARG002 — for overrides
        """Hook: what a series is offered as, given its episodes (two or more) and
        every title of the disc, play-alls included; default: the episodes in
        title order."""
        return sorted(episodes, key=lambda t: t.number)

    def _content(self, t: T) -> Content | None:
        """What the title plays, or None if it is no candidate: an extra (under
        EPISODE_MIN), or a fake title replaying a segment (a real one plays each once)."""
        segments = list(t.segments)
        if t.duration < EPISODE_MIN:
            log.debug("%s: extra (under %d minutes)", self.name(t), EPISODE_MIN // 60)
            return None
        if len({s.key for s in segments}) != len(segments):
            log.debug("%s: fake title (plays a segment twice)", self.name(t))
            return None
        return {s.key: s.duration for s in segments}

    def choose(self, parsed: Sequence[T]) -> list[T]:
        """What to offer from the disc: the movie, or the episodes of a series.
        Judged on the content of the titles (their segments and their time), not on
        their order or on the menus; passes in this order:
        1. short titles (extras) and titles replaying a segment (fake titles of copy
           protections: a real title plays each segment once) are left out;
        2. titles with the same segments are one: version() picks it, by default
           the first;
        3. a title playing all of another one plus at most VARIANT_EXTRA seconds is
           a variant of it (a clip added to each episode): left out (#349);
        4. a title with >= 80% of its time inside each of two or more others that
           barely overlap each other is a "play all": left out;
        5. titles sharing half of the shorter one's time are versions (cuts) of one
           thing: version() picks one, by default the longest;
        6. of the rest, those of similar length (>= half the longest) are the
           episodes, as series() orders them, if more than one; else the longest
           is the movie.
        Only the titles candidates() returns are looked at, by default all. A disc
        where nothing passes gets its longest title. Each title left out is logged
        at debug level with the reason."""
        candidates = self.candidates(parsed)
        by_number = {t.number: t for t in candidates}
        content = self._contents(candidates)
        content = self._without_variants(content, by_number)
        content = self._without_play_alls(content, by_number)
        kept = self._versions(content, by_number)
        if not kept:
            return [max(candidates, key=lambda t: t.duration)]
        longest = max(kept, key=lambda t: t.duration)
        episodes = [t for t in kept if t.duration >= EPISODE_RATIO * longest.duration]
        for t in kept:
            if t not in episodes:
                log.debug("%s: short (under half of %s)", self.name(t), self.name(longest))
        return self.series(episodes, parsed) if len(episodes) > 1 else [longest]

    def _contents(self, candidates: Sequence[T]) -> dict[Ordered, Content]:
        """Passes 1 and 2: the candidates' content, extras, fake titles and
        duplicates left out."""
        content: dict[Ordered, Content] = {}
        seen: dict[frozenset[Hashable], T] = {}
        for t in candidates:
            c = self._content(t)
            if c is None:
                continue
            key = frozenset(c)
            if key in seen:
                first = seen[key]
                chosen = self.version([first, t])
                left_out = t if chosen.number == first.number else first
                log.debug("%s: duplicate of %s", self.name(left_out), self.name(chosen))
                if left_out is t:
                    continue
                del content[first.number]
            seen[key] = t
            content[t.number] = c
        return content

    def _without_variants(self, content: dict[Ordered, Content],
                          by_number: dict[Ordered, T]) -> dict[Ordered, Content]:
        """Pass 3: a title playing all of another one plus at most VARIANT_EXTRA
        seconds is left out; it is logged as a variant of the closest such one."""
        totals = {n: sum(c.values()) for n, c in content.items()}
        variants: dict[Ordered, Ordered] = {}
        for n, plays in content.items():
            inside = [m for m, c in content.items() if m != n and c.keys() < plays.keys()
                      and totals[n] - totals[m] <= VARIANT_EXTRA]
            if inside:
                variants[n] = max(inside, key=lambda m: totals[m])
        for n, closest in variants.items():
            kept = closest
            while kept in variants:            # a chain A < B < C: C is a variant of A
                kept = variants[kept]
            log.debug("%s: variant of %s (+%.0f s)", self.name(by_number[n]),
                      self.name(by_number[kept]), totals[n] - totals[kept])
        return {n: c for n, c in content.items() if n not in variants}

    def _without_play_alls(self, content: dict[Ordered, Content],
                           by_number: dict[Ordered, T]) -> dict[Ordered, Content]:
        """Pass 4: a title with >= CONTAINED of each of two or more titles that
        barely overlap each other is a play-all, left out."""
        totals = {n: sum(c.values()) for n, c in content.items()}

        def play_all(n: Ordered) -> bool:
            inside = [m for m in content
                      if m != n and shared(content[m], content[n]) >= CONTAINED * totals[m]]
            return sum(1 for m in inside if all(
                shared(content[m], content[o]) < DISJOINT * min(totals[m], totals[o])
                for o in inside if o != m)) >= 2

        found = [n for n in content if play_all(n)]
        for n in found:
            log.debug("%s: play-all", self.name(by_number[n]))
        return {n: c for n, c in content.items() if n not in found}

    def _versions(self, content: dict[Ordered, Content], by_number: dict[Ordered, T]) -> list[T]:
        """Pass 5: titles sharing DISJOINT of the shorter one's time are versions
        of one thing, grouped around the longest; version() keeps one of each group."""
        totals = {n: sum(c.values()) for n, c in content.items()}
        groups: list[list[Ordered]] = []                  # longest first
        for n in sorted(content, key=lambda n: (-totals[n], n)):
            group = next((g for g in groups if shared(content[n], content[g[0]])
                          >= DISJOINT * min(totals[n], totals[g[0]])), None)
            if group is None:
                groups.append([n])
            else:
                group.append(n)
        kept: list[T] = []
        for group in groups:
            chosen = self.version([by_number[n] for n in group])
            kept.append(chosen)
            for n in group:
                if n != chosen.number:
                    log.debug("%s: version of %s", self.name(by_number[n]), self.name(chosen))
        return kept
