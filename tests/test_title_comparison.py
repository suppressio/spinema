"""#305: on every recorded Blu-ray (tests/discs/), the shared choice of the titles
(title_choice.TitleChoice through its Blu-ray subclass, sources.PlaylistChoice)
against the rules BlurayDiscSource.all_on() uses today (#181).

The choice itself is asserted (#350): the same titles as all_on(). The report is a
measurement of why, printed, never a failure. The whole of it, per disc:

    .venv/bin/python -m pytest -q -s tests/test_title_comparison.py
"""
import itertools
from pathlib import Path
from typing import Any

import pytest

import sources
import title_choice
from recorded import RecordedSource, recorded_discs
from sources import BlurayDiscSource, PlaylistTitle, Source

MIN_SHARED = 0.1        # a pair of playlists is listed when it shares this much of the shorter


def recorded_blurays() -> list[Path]:
    return [p for p in recorded_discs() if RecordedSource.load(p).data["kind"] == "bluray"]


def shared(a: PlaylistTitle, b: PlaylistTitle) -> float:
    """Seconds the two playlists have in common: play items with the same (clip,
    in time, out time)."""
    other = {s.key: s.duration for s in b.segments}
    return sum(s.duration for s in a.segments if s.key in other)


def share(part: float, whole: float) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "0%"


def count(n: int, thing: str) -> str:
    return f"{n} {thing}{'' if n == 1 else 's'}"


def picks(found: list[Source], chosen: list[PlaylistTitle]) -> list[str]:
    """What each side takes: all_on()'s titles in its order (those in Extra/ apart),
    then choose_titles()'s."""
    current = [s for s in found if isinstance(s, BlurayDiscSource)]
    episodes = [s.playlist for s in current if not s.subfolder]
    extras = [s.playlist for s in current if s.subfolder]
    line = f"    {' '.join(episodes)}"
    lines = [(f"  all_on():        {count(len(current), 'title')}: {len(episodes)} in the disc's "
              f"folder, {len(extras)} in Extra/")]
    lines.append(line + (f"   | in Extra/: {' '.join(extras)}" if extras else ""))
    lines.append(f"  choose_titles(): {count(len(chosen), 'title')}")
    lines.append(f"    {' '.join(c.number for c in chosen)}")
    return lines


def differences(found: list[Source], chosen: list[PlaylistTitle],
                by_number: dict[str, PlaylistTitle]) -> list[str]:
    """The titles one side takes and the other does not, each next to the one it
    shares most content with on the other side."""
    current = {s.playlist: s for s in found if isinstance(s, BlurayDiscSource)}
    shared_picks = {c.number for c in chosen}
    lines: list[str] = []
    left = [c for c in chosen if c.number not in current]
    for playlist, s in current.items():
        if playlist in shared_picks:
            continue
        near = max(left, key=lambda c: shared(by_number[playlist], c), default=None)
        common = shared(by_number[playlist], near) if near is not None else 0.0
        if near is not None and common > 0:
            lines.append(f"    {playlist} (all_on) <-> {near.number} (choose_titles): "
                         f"{common:.1f} s in common, {share(common, s.duration)} of {playlist}, "
                         f"{share(common, near.duration)} of {near.number}; "
                         f"{near.duration - s.duration:+.1f} s")
            left.remove(near)
        else:
            lines.append(f"    {playlist} (all_on only): {s.duration:.1f} s, "
                         f"{count(len(by_number[playlist].items), 'play item')}")
    lines += [f"    {c.number} (choose_titles only): {c.duration:.1f} s, "
              f"{count(len(c.items), 'play item')}" for c in left]
    return lines


def relations(candidates: list[PlaylistTitle]) -> list[str]:
    """The pairs of playlists that share content, and how much of each: where the
    DVD rules see a title inside another (a play-all, a variant) or versions of
    one thing."""
    lines: list[str] = []
    for a, b in itertools.combinations(candidates, 2):
        common = shared(a, b)
        if common >= MIN_SHARED * min(a.duration, b.duration):
            lines.append(f"    {a.number} / {b.number}: {common:.1f} s in common, "
                         f"{share(common, a.duration)} of {a.number}, "
                         f"{share(common, b.duration)} of {b.number}")
    return lines


def play_alls(candidates: list[PlaylistTitle]) -> list[str]:
    """The titles the DVD play-all rule looks at: two or more other playlists lying
    80% or more inside them. One is a play-all when two of those barely overlap each
    other (under half of the shorter): a variant of an episode, inside the play-all
    with the episode, keeps the rule from seeing one."""
    totals = {c.number: sum(s.duration for s in c.segments) for c in candidates}
    lines: list[str] = []
    for c in candidates:
        inside = [o for o in candidates if o.number != c.number
                  and shared(o, c) >= title_choice.CONTAINED * totals[o.number]]
        if len(inside) < 2:
            continue
        apart = [o for o in inside if all(
            shared(o, p) < title_choice.DISJOINT * min(totals[o.number], totals[p.number])
            for p in inside if p is not o)]
        lines.append(f"    {c.number}: {count(len(inside), 'playlist')} 80% or more inside it "
                     f"({inside[0].number} ... {inside[-1].number}); {len(apart)} of them share "
                     f"under half with every other one: "
                     f"{'a play-all' if len(apart) >= 2 else 'no play-all'}")
    return lines


def report(path: Path, data: dict[str, Any], listed: int, candidates: list[PlaylistTitle],
           found: list[Source], chosen: list[PlaylistTitle]) -> str:
    by_number = {c.number: c for c in candidates}
    kinds = "3D" if data["has_3d"] else "2D"
    name = data["name"] or "(no disc name)"
    lines = [(f"=== {path.stem}: {name} / label {data['volume_id']}, {kinds}: "
              f"{count(listed, 'playlist')} that libbluray lists, {len(candidates)} readable, "
              f"{sum(c.duration >= title_choice.LEAST for c in candidates)} of "
              f"{title_choice.LEAST // 60} minutes or more")]
    lines += picks(found, chosen)
    same = [s.playlist for s in found if isinstance(s, BlurayDiscSource)] == \
        [c.number for c in chosen]
    if same:
        lines.append("  SAME choice")
    else:
        lines += ["  DIFFERENT", *differences(found, chosen, by_number)]
    lines.append("  titles with other playlists 80% or more inside them (the DVD play-all rule):")
    lines += play_alls(candidates) or ["    none"]
    pairs = relations(candidates)
    lines.append(f"  pairs sharing content ({len(pairs)}):")
    lines += pairs
    return "\n".join(lines)


def both_choices(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, recorded: RecordedSource
                 ) -> tuple[list[Source], list[PlaylistTitle], list[PlaylistTitle],
                            list[PlaylistTitle]]:
    """all_on()'s sources, then the disc's playlists and what the shared choice
    makes of them: the episodes (or the movie) and the extras."""
    found = recorded.sources(monkeypatch, tmp_path)        # installs the replay, too
    disc, info, _ = sources._open_disc(str(tmp_path))
    try:
        candidates = sources.playlist_titles(disc, str(tmp_path))
    finally:
        disc.close()
    choice = sources.PlaylistChoice(info.has_3d).choose(candidates)
    return found, candidates, choice.titles, choice.extras


@pytest.mark.parametrize("path", recorded_blurays(), ids=lambda p: p.stem)
def test_shared_choice_against_all_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                      path: Path) -> None:
    """Printed, not asserted: what all_on() takes from the disc today and what
    the shared function takes through the Blu-ray adapter."""
    recorded = RecordedSource.load(path)
    found, candidates, episodes, extras = both_choices(monkeypatch, tmp_path, recorded)
    listed = len(recorded.data["titles"])
    chosen = episodes + extras
    print("\n" + report(path, recorded.data, listed, candidates, found, chosen))  # noqa: T201


@pytest.mark.parametrize("path", recorded_blurays(), ids=lambda p: p.stem)
def test_shared_choice_gives_all_on_s_titles(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                             path: Path) -> None:
    """#350, asserted: on every recorded Blu-ray the shared choice offers what
    all_on() does: the same episodes or movie in the same order, the same extras."""
    found, _, episodes, extras = both_choices(monkeypatch, tmp_path, RecordedSource.load(path))
    current = [s for s in found if isinstance(s, BlurayDiscSource)]
    assert [c.number for c in episodes] == [s.playlist for s in current if not s.subfolder]
    assert [c.number for c in extras] == [s.playlist for s in current if s.subfolder]
