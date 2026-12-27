"""title_choice.py: the choice of what to offer from a disc, on titles with no disc
behind them: a number, a duration and segments named by a letter. The same
letter in two titles is the same content (as one cell of a DVD, one clip range
of a Blu-ray)."""
import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

import pytest

import title_choice
from title_choice import Choice, Segment, TitleChoice


@dataclass(frozen=True)
class Fake:
    """A candidate title as title_choice.Candidate sees it: nothing more than the shape."""
    number: int | str
    duration: float
    parts: tuple[Segment, ...]
    audio_languages: frozenset[str] = frozenset({"eng"})
    subtitle_count: int = 0

    @property
    def segments(self) -> tuple[Segment, ...]:
        return self.parts


class Neutral(TitleChoice[Fake]):
    """The base class with every default: no disc type behind it."""

    def name(self, title: Fake) -> str:
        return f"title {title.number}"


def choose_titles(parsed: Sequence[Fake]) -> list[Fake]:
    return Neutral().choose(parsed).titles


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


def parts_of(t: Fake) -> tuple[tuple[str, float], ...]:
    """The (segment, seconds) a title plays, to build another title on them."""
    return tuple((str(p.key), p.duration) for p in t.parts)


def numbers(found: list[Fake]) -> list[int | str]:
    return [t.number for t in found]


def test_a_movie() -> None:
    """The movie, a 12-minute extra and a 45-minute documentary of its own content:
    the movie. The documentary is under half of the movie."""
    movie = title(1, *content("abcdefghijk", 110))
    extra = title(2, *content("xy", 12))
    documentary = title(3, *content("qrstuvwx", 45))
    assert numbers(choose_titles([movie, extra, documentary])) == [1]


def test_ten_minutes_is_the_least_a_title_lasts() -> None:
    short = title(1, *content("ab", 10 - 1 / 60))
    edge = title(2, *content("cd", 10))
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
    second = title(2, ("b", 500.0), ("c", 1600.0))     # 500 of 2000 s: 25%
    assert numbers(choose_titles([first, second])) == [1, 2]
    half = title(3, ("a", 650.0), ("b", 650.0))
    half_again = title(4, ("b", 650.0), ("c", 650.0))     # exactly half: versions
    assert choose_titles([half, half_again]) == [half]


def test_episodes_last_half_the_usual_length_or_more() -> None:
    """Not half of the longest: a double episode does not put the others out."""
    double = title(3, *content("abcdef", 100))
    usual = [title(4, *content("ghi", 45)), title(5, *content("jkl", 45))]
    half, under = title(1, *content("xyz", 22.5)), title(2, *content("uvw", 22.4))
    choice = Neutral().choose([double, under, half, *usual])
    assert (numbers(choice.titles), numbers(choice.extras)) == ([1, 3, 4, 5], [2])


def test_two_titles_are_a_series_if_close_in_length() -> None:
    first, second = title(1, *content("ab", 40)), title(2, *content("cd", 60))
    assert numbers(choose_titles([first, second])) == [1, 2]
    movie, bonus = title(1, *content("ab", 120)), title(2, *content("cd", 70))
    assert Neutral().choose([movie, bonus]) == Choice([movie])


def test_a_play_all_tells_the_episodes_whatever_their_length() -> None:
    """Clue 1 (#353): what a play-all lists is an episode, a short one and a double
    one too, in its order; a bonus of another length is an extra."""
    a, b = title(4, *content("abc", 19)), title(3, *content("def", 22))
    double = title(2, *content("ghijkl", 60))
    bonus = title(5, *content("xyz", 12))
    choice = Neutral().choose([joined(1, a, double, b), double, b, a, bonus])
    assert (numbers(choice.titles), numbers(choice.extras)) == ([4, 2, 3], [5])


def test_a_play_all_with_a_card_after_each_episode() -> None:
    """It still gives the order."""
    a, b = title(2, *content("abc", 45)), title(1, *content("def", 45))
    card = title(9, ("card", 5.0))
    assert numbers(choose_titles([a, b, joined(3, a, card, b, card)])) == [2, 1]


def test_a_protected_disc_gives_no_order() -> None:
    """A fake title replays an episode: the one that plays them in another order is
    fake too."""
    a, b = title(1, *content("abc", 45)), title(2, *content("def", 45))
    assert numbers(choose_titles([joined(8, b, a), a, b])) == [2, 1]
    assert numbers(choose_titles([joined(8, b, a), joined(9, b, a, b), a, b])) == [1, 2]


def test_the_extras_are_offered_one_by_one() -> None:
    """Not the title that plays them all."""
    episodes = [title(n, *content(keys, 45)) for n, keys in enumerate(("abc", "def", "ghi"), 1)]
    bonuses = [title(n, *content(keys, 15)) for n, keys in enumerate(("jk", "lm"), 4)]
    assert Neutral().choose([*episodes, *bonuses, joined(9, *bonuses)]) == \
        Choice(episodes, bonuses)


def test_a_play_all_may_leave_out_an_episode() -> None:
    episodes = [title(n, *content(keys, 45)) for n, keys in enumerate(("abc", "def", "ghi"), 1)]
    assert numbers(choose_titles([*episodes, joined(9, *episodes[:2])])) == [1, 2, 3]


def test_a_play_all_of_the_extras_does_not_hide_the_movie() -> None:
    movie = title(1, *content("abcdef", 110))
    bonuses = [title(n, *content(keys, 12)) for n, keys in enumerate(("gh", "ij", "kl"), 2)]
    assert Neutral().choose([movie, *bonuses, joined(9, *bonuses)]) == Choice([movie])
    # nor when it is longer than the movie: its parts have fewer languages
    dubbed = replace(movie, audio_languages=frozenset({"eng", "ita"}))
    long = [title(n, *content(keys, 40)) for n, keys in enumerate(("mn", "op", "qr"), 5)]
    assert Neutral().choose([dubbed, *long, joined(9, *long)]) == Choice([dubbed])


def test_a_film_offered_in_clips_too_is_the_film() -> None:
    """Its clips are of any length, not of lengths that go together."""
    clips = [title(2, *content("ab", 70)), title(3, *content("cd", 12))]
    film = joined(1, *clips)
    assert Neutral().choose([film, *clips]) == Choice([film])


@pytest.mark.parametrize("poor", [
    {"audio_languages": frozenset({"eng"})},                     # not dubbed
    {"audio_languages": frozenset({"eng", "ita"}), "subtitle_count": 2},   # few subtitles
])
def test_a_bonus_has_fewer_tracks(poor: dict[str, Any]) -> None:
    """Clue 2 (#353): of any length, on a movie disc and on a series' disc."""
    rich = {"audio_languages": frozenset({"eng", "ita"}), "subtitle_count": 5}
    movie = replace(title(1, *content("abc", 100)), **rich)
    bonus = replace(title(2, *content("xyz", 90)), **poor)
    assert Neutral().choose([movie, bonus]) == Choice([movie])
    episodes = [replace(title(n, *content(keys, 50)), **rich)
                for n, keys in enumerate(("abc", "def", "ghi"), 3)]
    assert Neutral().choose([bonus, *episodes]) == Choice(episodes, [bonus])


def test_episodes_that_were_not_dubbed() -> None:
    """Three dubbed episodes and one as long that is not: four. As many again that are
    not: a second set of them, the extras (Rick and Morty's animatics, #137)."""
    dubbed = [replace(title(n, *content(keys, 22)), audio_languages=frozenset({"eng", "ita"}))
              for n, keys in enumerate(("abc", "def", "ghi"), 1)]
    others = [title(n, *content(keys, 22)) for n, keys in enumerate(("jkl", "mno", "pqr"), 4)]
    assert Neutral().choose([*dubbed, others[0]]) == Choice([*dubbed, others[0]])
    assert Neutral().choose([*dubbed, *others]) == Choice(dubbed, others)


@pytest.mark.parametrize(("langs", "extras"), [
    (["ie"] * 11 + ["e"] * 12, 12),            # a second set plus a bonus (Rick and Morty S1)
    (["ie"] * 3 + ["e"] * 3, 3),
    (["ji"] * 7 + ["j"] * 3, 0),               # the last episodes were never dubbed
    (["eis"] * 2 + ["ei"] * 7, 0),             # two episodes carry one more dub
    (["ie"] * 3 + ["e"], 0),                   # a single episode misses a dub
    (["ie", "ie", "ef", "ef"], 0),             # no one has every other's languages
    (["ie"] * 2, 0),
])
def test_a_second_set_of_episodes(langs: list[str], extras: int) -> None:
    """Titles of the same length: the ones in fewer languages are extras only if they
    are about as many as the others."""
    titles = [Fake(n, 1320.0, (Segment(n, 1320.0),), frozenset(ls))
              for n, ls in enumerate(langs, 1)]
    kept = len(titles) - extras
    assert Neutral().choose(titles) == Choice(titles[:kept], titles[kept:])


def test_a_film_in_two_versions_with_no_content_in_common() -> None:
    """As long to the second, and as long as a film; two episodes may be."""
    assert numbers(choose_titles([title(1, *content("abc", 100)),
                                  title(2, *content("def", 100))])) == [1]
    assert numbers(choose_titles([title(1, *content("abc", 60)),
                                  title(2, *content("def", 60))])) == [1, 2]


def test_a_film_with_scenes_in_each_language() -> None:
    """As long, with a fifth or more in common: versions, though most scenes differ."""
    common = ("s", 1200.0)
    assert numbers(choose_titles([title(1, common, *content("abc", 55)),
                                  title(2, common, *content("def", 55))])) == [1]


def test_a_title_with_no_content_is_never_chosen() -> None:
    """A dummy of a copy protection: it has a duration and nothing to play."""
    dummy = Fake(1, 45 * 60.0, ())
    episodes = [title(n, *content(keys, 45)) for n, keys in enumerate(("abc", "def"), 2)]
    assert Neutral().choose([dummy, *episodes]) == Choice(episodes)
    short = title(2, *content("x", 5))
    assert choose_titles([dummy, short]) == [short]


def test_fake_titles_with_pieces_missing_are_no_episodes() -> None:
    """A movie and the fake titles of a copy protection, each without some of its
    pieces and in a scrambled order. Two of them may be apart and fill the movie, but
    it is no play-all."""
    a, b, c, d, e, g, h, i = content("abcdefgh", 120)
    movie = title(5, a, b, c, d, e, g, h, i)
    fakes = [title(1, c, a, d, b), title(2, i, e, h, g), title(3, g, b, a, c, e)]
    assert Neutral().choose([*fakes, movie]) == Choice([movie])


def test_a_play_all_of_episodes_with_content_in_common() -> None:
    """Three episodes with one long recap, that the play-all plays once."""
    recap, own = ("recap", 360.0), [("a", 840.0), ("b", 870.0), ("c", 900.0)]
    episodes = [title(n, recap, part) for n, part in enumerate(own, 1)]
    play_all = title(4, recap, *own)
    assert Neutral().choose([*episodes, play_all]) == Choice(episodes)


def test_short_episodes() -> None:
    episodes = [title(n, *content(keys, 11)) for n, keys in enumerate(("ab", "cd", "ef"), 1)]
    assert choose_titles(episodes) == episodes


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
    short = title(2, *content("x", 9))
    assert choose_titles([short, replayed]) == [replayed]


def test_the_shape_it_reads() -> None:
    """Only the shape is looked at: a title is given back as it came, and a
    segment needs no more than a key and a duration."""
    segment = Segment(("clip", 45000, 4050000), 89.0)
    assert (segment.key, segment.duration) == (("clip", 45000, 4050000), 89.0)
    lone = title(7, ("a", 3600.0))
    assert choose_titles([lone])[0] is lone        # the very object, not a copy


def test_a_near_identical_variant_is_its_title() -> None:
    """#349: the same content plus a few seconds (a 1 s clip on Rick and Morty) is
    a variant of the title: the title without the extra is kept, wherever the
    variant comes on the disc. More than VARIANT_EXTRA seconds is another cut."""
    episode = title(5, *content("abc", 45))
    variant = title(1, *parts_of(episode), ("z", 1.0))
    assert choose_titles([variant, episode]) == [episode]
    edge = title(2, *parts_of(episode), ("z", title_choice.VARIANT_EXTRA))
    assert choose_titles([edge, episode]) == [episode]
    extended = title(3, *parts_of(episode), ("z", title_choice.VARIANT_EXTRA + 1))
    assert choose_titles([extended, episode]) == [extended]    # versions: the longest


def test_a_play_all_holding_variants_is_still_a_play_all() -> None:
    """#305: each episode has a variant inside the play-all too, so no episode
    was apart from all the others and the play-all swallowed the series. The
    variants go first: the episodes, in title order."""
    episodes = [title(n, *content(keys, 21)) for n, keys in enumerate(("abc", "def", "ghi"), 7)]
    variants = [title(n, *parts_of(e), ("z" + str(n), 1.0)) for n, e in enumerate(episodes, 1004)]
    play_all = joined(1038, *episodes, *variants)
    assert numbers(choose_titles([*episodes, *variants, play_all])) == [7, 8, 9]


class Reversed(Neutral):
    """Hooks overridden: titles over 1000 are no candidates, the last version, and a
    title of two halves is one thing."""

    def candidates(self, parsed: Sequence[Fake]) -> Sequence[Fake]:
        return [t for t in parsed if int(t.number) <= 1000]

    def version(self, group: list[Fake]) -> Fake:
        return group[-1]

    def is_whole(self, title: Fake, parts: list[Fake]) -> bool:
        return len(parts) == 2


def test_hooks() -> None:
    """A disc type may leave titles out before the passes (Blu-ray: the 2D version of
    a 3D title), keep another version than the longest or another of the titles with
    the same content (the audio language), and take a title and its
    parts for one thing (a 3D movie in two halves): #350."""
    cut = content("abcd", 110)
    theatrical = title(1, *cut)
    director = title(2, cut[0], cut[1], ("x", 600.0), *cut[2:])
    assert Reversed().choose([theatrical, director]) == Choice([theatrical])
    first, second = title(1, *content("abc", 45)), title(2, *content("def", 45))
    again = title(3, *parts_of(first))
    longer = title(1002, *content("xyz", 200))
    assert numbers(Reversed().choose([first, second, again, longer]).titles) == [2, 3]
    halves = Reversed().choose([joined(4, first, second), first, second])
    assert halves == Choice([second])       # one thing, and version() takes the last


def test_the_base_class_is_abstract() -> None:
    """A disc type must say how its titles are named in the log."""
    with pytest.raises(TypeError):
        TitleChoice()  # type: ignore[abstract]  # pyright: ignore[reportAbstractUsage]


def test_the_debug_log_says_why_each_title_is_dropped(caplog: pytest.LogCaptureFixture) -> None:
    episodes = [title(n, *content(keys, 45)) for n, keys in enumerate(("abc", "def"), 2)]
    variant = title(4, *parts_of(episodes[0]), ("v", 1.0))
    again = title(5, *reversed(parts_of(episodes[1])))
    play_all = joined(1, *episodes)
    extra = title(6, *content("x", 5))
    fake = title(7, ("a", 1500.0), ("a", 1500.0))
    long_cut = title(8, *content("gh", 30), *content("ijk", 60))
    short_cut = title(9, *content("gh", 30))
    with caplog.at_level(logging.DEBUG, logger="bd3d_fs"):
        chosen = choose_titles([play_all, *episodes, variant, again, extra, fake,
                                long_cut, short_cut])
    assert numbers(chosen) == [2, 3, 8]
    assert caplog.messages == [
        "title 5: duplicate of title 3",
        "title 6: short (under 10 minutes)",
        "title 7: fake title (plays a segment twice)",
        "title 4: variant of title 2 (+1 s)",
        "title 1: play-all",
        "title 9: version of title 8",
    ]


def test_a_chain_of_variants_keeps_the_first(caplog: pytest.LogCaptureFixture) -> None:
    """A < B < C, each a few seconds more: A is kept, and the log names A, the
    title that stays, for both."""
    a = title(1, *content("abc", 45))
    b = title(2, *parts_of(a), ("x", 5.0))
    c = title(3, *parts_of(b), ("y", 5.0))
    with caplog.at_level(logging.DEBUG, logger="bd3d_fs"):
        assert choose_titles([c, b, a]) == [a]
    assert caplog.messages == ["title 3: variant of title 1 (+10 s)",
                               "title 2: variant of title 1 (+5 s)"]
