"""title_choice.py: the choice of what to offer from a disc, on titles with no disc
behind them: a number, a duration and segments named by a letter. The same
letter in two titles is the same content (as one cell of a DVD, one clip range
of a Blu-ray)."""
from dataclasses import dataclass

import title_choice
from title_choice import Segment, choose_titles


@dataclass(frozen=True)
class Fake:
    """A candidate title as title_choice.Candidate sees it: nothing more than the shape."""
    number: int | str
    duration: float
    parts: tuple[Segment, ...]

    @property
    def segments(self) -> tuple[Segment, ...]:
        return self.parts


def content(keys: str, minutes: float) -> tuple[tuple[str, float], ...]:
    """`minutes` of content, one segment per character of `keys`."""
    return tuple((k, minutes * 60 / len(keys)) for k in keys)


def title(number: int | str, *parts: tuple[str, float], duration: float | None = None) -> Fake:
    """A title playing these (segment, seconds); its duration their sum unless given."""
    segments = tuple(Segment(k, s) for k, s in parts)
    return Fake(number, sum(s.duration for s in segments) if duration is None else duration,
                segments)


def joined(number: int | str, *titles_: Fake) -> Fake:
    """The title that plays all of these, one after the other (a play-all)."""
    parts = sum((t.parts for t in titles_), ())
    return Fake(number, sum(p.duration for p in parts), parts)


def numbers(found: list[Fake]) -> list[int | str]:
    return [t.number for t in found]


def test_a_movie() -> None:
    """The movie, a 12-minute extra and a 45-minute documentary of its own content:
    the movie. The extra is out at once (under 20 minutes), the documentary is long
    enough but under half of the movie."""
    movie = title(1, *content("abcdefghijk", 110))
    extra = title(2, *content("xy", 12))
    documentary = title(3, *content("qrstuvwx", 45))
    assert numbers(choose_titles([movie, extra, documentary])) == [1]


def test_twenty_minutes_is_the_least_a_title_lasts() -> None:
    short = title(1, *content("ab", 20 - 1 / 60))
    edge = title(2, *content("cd", 20))
    assert choose_titles([short]) == [short]           # nothing passes: the longest title
    assert numbers(choose_titles([short, edge])) == [2]


def test_a_title_replaying_a_segment_is_left_out() -> None:
    """Fake titles of copy protections replay a segment; a real one plays each once.
    The longest title is no exception."""
    fake = title(1, ("a", 900.0), ("b", 900.0), ("a", 900.0), ("c", 900.0))
    first, second = title(2, *content("abc", 45)), title(3, *content("def", 50))
    assert numbers(choose_titles([fake, first, second])) == [2, 3]


def test_titles_with_the_same_content_are_one() -> None:
    """The same segments, in another order: one title, the first."""
    movie = title(1, *content("abc", 110))
    again = title(2, ("c", 2200.0), ("a", 2200.0), ("b", 2200.0))
    assert choose_titles([movie, again]) == [movie]


def test_a_series_with_a_play_all() -> None:
    """Three episodes and the title that plays them all: the episodes, even with
    the play-all first on the disc. A short extra is out."""
    episodes = [title(n, *content(keys, minutes)) for n, (keys, minutes) in
                enumerate([("abc", 45), ("def", 50), ("ghi", 48)], 2)]
    play_all = joined(1, *episodes)
    extra = title(5, *content("x", 5))
    assert numbers(choose_titles([play_all, *episodes, extra])) == [2, 3, 4]


def test_a_play_all_holds_two_titles_that_barely_overlap() -> None:
    """A title with one title inside it is no play-all: a movie and its own first
    part, offered apart too. Nor is one whose titles overlap each other: a film
    and two cuts of its first half are one thing, the longest of them."""
    movie = title(1, *content("abc", 110))
    first_part = title(2, *content("a", 110 / 3))
    assert choose_titles([movie, first_part]) == [movie]
    film = title(3, ("a", 1200.0), ("b", 600.0))
    cut = title(4, ("a", 1200.0), ("c", 300.0))
    opening = title(5, ("a", 1200.0))
    assert choose_titles([film, cut, opening]) == [film]


def test_versions_of_one_film_are_not_episodes() -> None:
    """Sharing half of the shorter one's time: two cuts of one film, the longest."""
    cut = content("abcd", 110)
    theatrical = title(1, *cut)
    director = title(2, cut[0], cut[1], ("x", 600.0), *cut[2:])
    assert choose_titles([theatrical, director]) == [director]


def test_sharing_under_half_the_shorter_is_different_content() -> None:
    first = title(1, ("a", 1500.0), ("b", 500.0))
    second = title(2, ("b", 500.0), ("c", 1500.0))     # 500 of 2000 s: 25%
    assert numbers(choose_titles([first, second])) == [1, 2]
    half = title(3, ("a", 650.0), ("b", 650.0))
    half_again = title(4, ("b", 650.0), ("c", 650.0))     # exactly half: versions
    assert choose_titles([half, half_again]) == [half]


def test_episodes_last_half_the_longest_or_more() -> None:
    """Exactly half of the longest is an episode; under it is not."""
    longest = title(3, *content("abcdef", 100))
    half = title(1, *content("xyz", 50))
    under = title(2, *content("uvw", 49))
    assert numbers(choose_titles([longest, under, half])) == [1, 3]


def test_episodes_come_in_title_order() -> None:
    second, first = title(2, *content("def", 45)), title(1, *content("abc", 45))
    assert numbers(choose_titles([second, first])) == [1, 2]


def test_numbers_may_be_playlist_ids() -> None:
    """The number only names and orders the titles: a playlist id sorts as a string."""
    late = title("00010", *content("abc", 45))
    early = title("00002", *content("def", 45))
    assert numbers(choose_titles([late, early])) == ["00002", "00010"]


def test_nothing_passes_the_longest_title_is_offered() -> None:
    """A disc whose long titles all replay a segment: its longest one, as before."""
    replayed = title(1, *content("ab", 40), *content("ab", 40))
    short = title(2, *content("x", 10))
    assert choose_titles([short, replayed]) == [replayed]


def test_the_thresholds_are_the_dvd_ones() -> None:
    """Moved as they were from dvd.py: 20 minutes, half, 80%, 50%."""
    assert (title_choice.EPISODE_MIN, title_choice.EPISODE_RATIO, title_choice.CONTAINED,
            title_choice.DISJOINT) == (20 * 60, 0.5, 0.8, 0.5)


def test_the_shape_it_reads() -> None:
    """Only the shape is looked at: a title is given back as it came, and a
    segment needs no more than a key and a duration."""
    segment = Segment(("clip", 45000, 4050000), 89.0)
    assert (segment.key, segment.duration) == (("clip", 45000, 4050000), 89.0)
    lone = title(7, ("a", 3600.0))
    assert choose_titles([lone])[0] is lone        # the very object, not a copy
