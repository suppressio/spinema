"""title_choice.py — what to offer from a disc: the movie, or the episodes of a series.

Disc-neutral. TitleChoice.choose() sees the titles of a disc through a small shape
(Candidate): a number, a duration, the audio languages, how many subtitles, and
segments (Segment), each a piece of content with a hashable key and a duration. The
same content played by two titles has the same key: a DVD cell is keyed by (VTS,
first sector, last sector) (dvd.py), a Blu-ray play item by (clip, in time, out
time) (sources.py). Pure: no disc access, no I/O.

No field of a disc says what a title is, so it is told from clues, the strongest
first (#353, measured on the discs TheDiscDB catalogues: docs/RESEARCH.md):
1. the content: a play-all lists the episodes, in order; shared content tells
   duplicates, variants and cuts of one thing;
2. the tracks: a bonus has fewer audio languages or subtitles than the main titles;
3. the length, only for what is left: the episodes of a disc last about the same.

TitleChoice is a template method (#181, #349): the rule is the same for every disc
type. A disc type subclasses it to name its titles in the log and, where it needs
to, to override a hook with what only it knows (Blu-ray: 3D, region variants).
"""
import logging
from abc import ABC, abstractmethod
from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol, Self

log = logging.getLogger("bd3d_fs")

LEAST = 10 * 60          # seconds: shorter titles are not looked at
VARIANT_EXTRA = 30       # seconds: a title's content plus at most this is a variant of it
CONTAINED = 0.8          # share of a title inside another: it is part of it
DISJOINT = 0.5           # sharing less than this of the shorter: different content
PARTS_RATIO = 4          # a play-all's longest part to its shortest: a double episode, yes
EPISODE_RATIO = 0.5      # an episode lasts at least this share of the usual length
PAIR_RATIO = 1.5         # two titles alone are a series only if this close in length
SAME_LENGTH = 0.05       # as long as an episode, give or take this share
FILM_LENGTH = 80 * 60    # seconds: two titles this long, equal to the second, are one film
SECOND_SET = (0.8, 1.5)  # extras / episodes: a second set of them, in fewer languages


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

    @property
    def audio_languages(self) -> frozenset[str]: ...

    @property
    def subtitle_count(self) -> int: ...


type Content = dict[Hashable, float]     # seconds of a title's content, by segment key


def content_of(title: Candidate[Ordered]) -> Content:
    return {s.key: s.duration for s in title.segments}


def shared(a: Content, b: Content) -> float:
    """Seconds of content the two titles have in common."""
    return sum(a[k] for k in a.keys() & b.keys())


def _in_same_order(a: Content, b: Content) -> bool:
    """Whether two titles play what they have in common in the same order."""
    return [k for k in a if k in b] == [k for k in b if k in a]


def _poorer(title: Candidate[Ordered], than: Candidate[Ordered]) -> bool:
    """Clue 2: a bonus is not dubbed or subtitled like the main titles. Fewer audio
    languages, or at most half the subtitles."""
    return title.audio_languages < than.audio_languages or \
        2 * title.subtitle_count <= than.subtitle_count > 0


def _usual_length(titles: Iterable[Candidate[Ordered]]) -> float:
    """How long the title in the middle of the disc's time lasts: the movie among its
    bonuses, an episode among the others, however many short titles there are."""
    lengths = sorted((t.duration for t in titles), reverse=True)
    left = sum(lengths) / 2
    for length in lengths:
        left -= length
        if left <= 0:
            return length
    return 0.0


@dataclass(frozen=True)
class Choice[T]:
    """What to offer from a disc: the movie alone, or a series' episodes in order and
    the other titles of the disc (`extras`)."""
    titles: list[T]
    extras: list[T] = field(default_factory=list["T"])


class TitleChoice[T: Candidate[Ordered]](ABC):
    """The choice of what to offer, shared by every disc type. A subclass says
    how its titles are named in the log, and may override the hooks candidates(),
    version() and is_whole(); their defaults are the disc-neutral choice."""

    @abstractmethod
    def name(self, title: T) -> str:
        """The title as the log names it: "title 3", "playlist 00800"."""

    def candidates(self, parsed: Sequence[T]) -> Sequence[T]:
        """Hook: the titles to look at, at least one; default: all. An override logs
        those it leaves out."""
        return parsed

    def version(self, group: list[T]) -> T:
        """Hook: which of the versions (cuts) of one thing, or of two titles with
        the same content, is offered. `group` is longest first (the same content:
        in the disc's order); must return one of its members. Default: the first."""
        return group[0]

    def is_whole(self, title: T, parts: list[T]) -> bool:  # noqa: ARG002 — for overrides
        """Hook: whether a title that plays all of `parts` is one thing cut in parts,
        rather than a play-all of episodes. Default: never."""
        return False

    def choose(self, parsed: Sequence[T]) -> Choice[T]:
        """What to offer from the disc. Each title left out is logged at debug level
        with the reason. A disc where no title can be judged gets its longest one."""
        candidates = self.candidates(parsed)
        content = self._without_variants(self._contents(candidates))
        if not content:
            return Choice([max(candidates, key=lambda t: (bool(t.segments), t.duration))])
        play_alls = self._play_alls(content)
        listed = self._listed(content, play_alls)
        for n in play_alls:
            log.debug("%s: play-all", self.name(content[n][0]))
        sure = self._versions([content[n] for n in content if n in listed])
        rest = self._versions(
            [(t, c) for n, (t, c) in content.items()
             if n not in play_alls and n not in listed
             and not any(self._overlap((t, c), content[s.number]) for s in sure)])
        episodes = self._episodes(sure, rest)
        chosen = {t.number for t in episodes}
        extras = sorted((t for t in rest if t.number not in chosen), key=lambda t: t.number)
        if len(episodes) > 1:
            return Choice(self._in_order(episodes, parsed), extras)
        for t in extras:
            log.debug("%s: bonus of %s", self.name(t), self.name(episodes[0]))
        return Choice(episodes)

    def _contents(self, candidates: Sequence[T]) -> dict[Ordered, tuple[T, Content]]:
        """The titles worth a look, with their content: no short ones, no fake ones of
        copy protections, and of those with the same segments the one version() picks."""
        found: dict[Ordered, tuple[T, Content]] = {}
        seen: dict[frozenset[Hashable], T] = {}
        for t in candidates:
            content = content_of(t)
            if t.duration < LEAST:
                log.debug("%s: short (under %d minutes)", self.name(t), LEAST // 60)
                continue
            if not content:
                log.debug("%s: fake title (nothing to play)", self.name(t))
                continue
            if len(content) != len(t.segments):       # a real title plays each once
                log.debug("%s: fake title (plays a segment twice)", self.name(t))
                continue
            key = frozenset(content)
            if key in seen:
                first = seen[key]
                kept = self.version([first, t])
                left_out = t if kept.number == first.number else first
                log.debug("%s: duplicate of %s", self.name(left_out), self.name(kept))
                if left_out is t:
                    continue
                del found[first.number]
            seen[key] = t
            found[t.number] = (t, content)
        return found

    def _without_variants(self, content: dict[Ordered, tuple[T, Content]]
                          ) -> dict[Ordered, tuple[T, Content]]:
        """Without the titles playing all of another one plus at most VARIANT_EXTRA
        seconds (a clip added to each episode, #349); each is logged as a variant of
        the shortest such title."""
        kept: dict[Ordered, tuple[T, Content]] = {}
        for n, (t, plays) in content.items():
            inside = [o for m, (o, c) in content.items() if m != n and c.keys() < plays.keys()
                      and sum(plays.values()) - sum(c.values()) <= VARIANT_EXTRA]
            if not inside:
                kept[n] = (t, plays)
                continue
            base = min(inside, key=lambda o: o.duration)
            log.debug("%s: variant of %s (+%.0f s)", self.name(t), self.name(base),
                      t.duration - base.duration)
        return kept

    @staticmethod
    def _overlap(a: tuple[T, Content], b: tuple[T, Content]) -> bool:
        """Two titles with half of the shorter one's time in common."""
        return shared(a[1], b[1]) >= DISJOINT * min(a[0].duration, b[0].duration)

    def _parts(self, whole: tuple[T, Content], content: dict[Ordered, tuple[T, Content]]
               ) -> list[T]:
        """The titles a play-all is made of: two or more, apart from each other, of
        lengths that go together, that fill it. Empty when `whole` is none. Taken from
        the shortest or from the longest, whichever splits it in more parts: a double
        episode may be there with its halves. Where most of
        them play its pieces in another order they are the fake titles of a copy
        protection, and `whole` is the movie or one more of them."""
        title, plays = whole
        inside = [c for c in content.values() if c[0].duration < 0.9 * title.duration
                  and shared(c[1], plays) >= CONTAINED * c[0].duration]
        if 2 * sum(_in_same_order(c, plays) for _, c in inside) < len(inside):
            return []
        best: list[T] = []
        for longest_first in (False, True):
            found: list[tuple[T, Content]] = []
            for c in sorted(inside, key=lambda c: c[0].duration, reverse=longest_first):
                if not any(self._overlap(c, f) for f in found):
                    found.append(c)
            lengths = [t.duration for t, _ in found]
            if len(found) > max(1, len(best)) and max(lengths) <= PARTS_RATIO * min(lengths) \
                    and sum(shared(c, plays) for _, c in found) >= CONTAINED * title.duration:
                best = [t for t, _ in found]
        return best

    def _play_alls(self, content: dict[Ordered, tuple[T, Content]]) -> dict[Ordered, list[T]]:
        """The play-alls of the disc and their parts."""
        found = {n: parts for n, c in content.items() if (parts := self._parts(c, content))}
        return {n: parts for n, parts in found.items()
                if not self.is_whole(content[n][0], parts)}

    @staticmethod
    def _listed(content: dict[Ordered, tuple[T, Content]], play_alls: dict[Ordered, list[T]]
                ) -> set[Ordered]:
        """Clue 1: the main titles, as the play-alls list them. A play-all of the extras,
        or of some clips of a film, does not: the disc has a longer title than it, or
        one with more languages or subtitles than all its parts."""
        known = play_alls.keys() | {p.number for parts in play_alls.values() for p in parts}
        others = [t for n, (t, _) in content.items() if n not in known]
        return {p.number for n, parts in play_alls.items() if not any(
            o.duration > content[n][0].duration
            or (o.duration >= EPISODE_RATIO * _usual_length(parts)
                and all(_poorer(p, o) for p in parts)) for o in others)
                for p in parts} - play_alls.keys()

    def _versions(self, titles: list[tuple[T, Content]]) -> list[T]:
        """One title of each thing: those with half of the shorter one's time in common
        are cuts of it, and so are those of the same length that share a fifth (a film
        with its scenes in each language) or are as long as a film."""
        def one_thing(a: tuple[T, Content], b: tuple[T, Content]) -> bool:
            apart = abs(a[0].duration - b[0].duration)
            return self._overlap(a, b) or (a[0].duration >= FILM_LENGTH and apart <= 1) \
                or (apart <= 2 and shared(a[1], b[1]) >= 0.2 * a[0].duration)

        groups: list[list[tuple[T, Content]]] = []        # longest first
        for t in sorted(titles, key=lambda t: (-t[0].duration, t[0].number)):
            group = next((g for g in groups if one_thing(t, g[0])), None)
            if group is None:
                groups.append([t])
            else:
                group.append(t)
        kept: list[T] = []
        for group in groups:
            chosen = self.version([t for t, _ in group])
            kept.append(chosen)
            for t, _ in group:
                if t.number != chosen.number:
                    log.debug("%s: version of %s", self.name(t), self.name(chosen))
        return kept

    @staticmethod
    def _episodes(sure: list[T], rest: list[T]) -> list[T]:
        """The episodes, or the movie alone: the titles a play-all lists (`sure`), and
        those of the `rest` like them."""
        def richness(t: T) -> tuple[int, int, float]:
            return len(t.audio_languages), t.subtitle_count, t.duration

        longest = max(t.duration for t in sure or rest)
        richest = max(sure or [t for t in rest if t.duration >= 0.4 * longest], key=richness)
        main = [t for t in rest if not _poorer(t, richest)]
        usual = _usual_length(sure or main)
        # clue 3. A play-all leaves out few episodes: only what is as long as its parts
        least, most = (usual / PAIR_RATIO, 2.2 * usual) if sure else \
            (EPISODE_RATIO * usual, longest)
        episodes = sure + [t for t in main if least <= t.duration <= most]
        if not sure and len(episodes) == 2:
            short, long = sorted(episodes, key=lambda t: t.duration)
            if long.duration > PAIR_RATIO * short.duration:
                episodes = [long]                         # a movie and a long bonus
        # episodes that were not dubbed or subtitled like the others, unless they are
        # about as many: a second set of the same episodes (Rick and Morty, #137)
        usual = _usual_length(episodes)
        undubbed = [t for t in rest if t not in main
                    and abs(t.duration - usual) <= SAME_LENGTH * usual]
        low, high = SECOND_SET
        if not low * len(episodes) <= len(undubbed) <= high * len(episodes):
            episodes += undubbed
        return episodes

    @staticmethod
    def _in_order(episodes: list[T], parsed: Sequence[T]) -> list[T]:
        """The episodes in title order, unless a play-all has them in another: then in
        its order, and after them those it leaves out. An episode is known by its
        longest segment: the others may be a card or an intro that all have. Where a
        title plays an episode twice, the disc has the fake titles of a copy
        protection, and those play the episodes in a scrambled order too."""
        by_key = {max(t.segments, key=lambda s: s.duration).key: t for t in episodes}
        in_order = sorted(episodes, key=lambda t: t.number)
        best: list[T] = []
        for t in parsed:
            played = [by_key[s.key] for s in t.segments if s.key in by_key]
            if len({p.number for p in played}) != len(played):
                return in_order
            if len(played) > max(1, len(best)):
                best = played
        listed = [t.number for t in best]
        if listed == sorted(listed):
            return in_order
        return best + [t for t in in_order if t.number not in listed]
