import hashlib
import itertools
import json
import logging
import os
import random
import re
import shutil
import socket
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, override
from unittest.mock import Mock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import bd3d_fs
import bluray as bluray_module
import dvd
import lookup
import osplatform
import sources
from bdmv import AudioStream, Clip, PlayItem, m2ts_seek, ssif_seek
from bluray import DiscInfo, Title
from builders import (
    DvdAudioAttr,
    DvdCell,
    DvdSubAttr,
    Item,
    Stream,
    clpi,
    mpls,
    nav_pack,
    vmg_ifo,
    vts_ifo,
)
from fakes import EPS, PGS, FakeBluray, FakeDvd, FakeVobs, mkv_probe, opener, pack
from library import Library, VirtualFile
from lookup import Role
from sources import (
    BlurayDiscSource,
    DvdSource,
    MkvSource,
    Source,
    SubTrack,
    _content_hash,
    _episode_name,
    _first_per_lang,
    _parse_season,
    _pick_audio,
    _safe_name,
    discover,
    find_sidecars,
    is_bluray,
    is_dvd,
    open_disc,
)
from tree import ROOT_ID, Tree


@pytest.fixture(autouse=True)
def private_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """IFO copies go in the test's own temporary folder."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    sources._run_dir.cache_clear()


@pytest.mark.parametrize(("name", "expected"), [
    ("Tron: Legacy - Blu-ray", "Tron - Legacy"),
    ("Ready Player One \u2013 Blu-ray 3D\u2122", "Ready Player One"),    # en dash, trademark
    ('A/B "C" <D>?', "A - B - C - D"),
    ("  Spaces   everywhere . ", "Spaces everywhere"),
    ("Blu-ray", "Blu-ray"),
    ("", "Blu-ray"),
])
def test_safe_name(name: str, expected: str) -> None:
    assert _safe_name(name) == expected


@pytest.mark.parametrize(("name", "expected"), [
    ("Rick_and_Morty_Staffel1", (1, "Rick and Morty")),
    ("Rick and Morty - Staffel 01", (1, "Rick and Morty")),
    ("RICK_AND_MORTY_S1", (1, "RICK AND MORTY")),
    ("Westworld Season 2", (2, "Westworld")),
    ("Il Trono Di Spade Stagione 3", (3, "Il Trono Di Spade")),
    ("Dix Pour Cent Saison 1", (1, "Dix Pour Cent")),
    ("Serie_Temporada_2", (2, "Serie")),
    ("Show Season 1 Disc 2", None),           # split over discs: unreliable
    ("Show Vol. 2 Season 1", None),
    ("Show Stagione 1 Disco 2", None),
    ("Dix Pour Cent Saison 1 Disque 2", None),
    ("Firefly", None),                         # no season recognised
])
def test_parse_season(name: str, expected: tuple[int, str] | None) -> None:
    assert _parse_season(name) == expected


@pytest.mark.parametrize(("names", "expected"), [
    (("Show", "SHOW_S1"), (1, "Show")),                     # season from the label
    (("Show Season 2", "SHOW_S1"), (2, "Show")),            # the disc's name wins
    (("Show Season 1", "SHOW_S1_DISC_2"), None),            # part marker in the label
    (("", "SHOW_S1"), (1, "SHOW")),                         # no name: the label alone
])
def test_parse_season_name_and_label(names: tuple[str, str],
                                     expected: tuple[int, str] | None) -> None:
    assert _parse_season(*names) == expected


@pytest.mark.parametrize(("raw_names", "online_title", "expected"), [
    # #84: a title from --lookup is appended to whichever name #27 already picked
    (["Rick_and_Morty_Staffel1", "RICK_AND_MORTY_S1"], "Pilot",
     ("S01E01 - Rick and Morty - Pilot", "")),
    (["Firefly", "FIREFLY"], "Serenity",
     ("E01 - Firefly - Serenity", "")),
    (["Il Prigioniero Disco 1", "IL_PRIGIONIERO_D1"], "Arrivo",
     ("E01 - Il Prigioniero (Disco 1) - Arrivo", "")),
    # no online title: today's naming, unchanged
    (["Rick_and_Morty_Staffel1", "RICK_AND_MORTY_S1"], None,
     ("S01E01 - Rick and Morty", "")),
    # SMB-forbidden characters in the online title are stripped like everywhere else
    (["Firefly", "FIREFLY"], 'The Train Job: Part "2"',
     ("E01 - Firefly - The Train Job - Part - 2", "")),
])
def test_episode_name_online_title(raw_names: list[str], online_title: str | None,
                                   expected: tuple[str, str]) -> None:
    assert _episode_name("Firefly", raw_names, 1, False, online_title) == expected


def test_episode_name_extra_with_online_title() -> None:
    """An extra keeps #39's numbering, and its online title (#69) is appended as an
    episode's is."""
    assert _episode_name("Show", ["Show"], 2, True, "Behind the Scenes") == \
        ("Show - Extra 2 - Behind the Scenes", "Extra")
    assert _episode_name("Show", ["Show"], 2, True) == ("Show - Extra 2", "Extra")


A = [AudioStream(1, "truehd", "eng"), AudioStream(2, "dts-hd ma", "eng"),
     AudioStream(3, "ac3", "ita"), AudioStream(4, "dts", "ita"), AudioStream(5, "ac3", "deu")]


def test_pick_audio() -> None:
    assert [a.pid for a in _pick_audio(A, None)] == [2, 4, 5]        # every language, best codec
    assert [a.pid for a in _pick_audio(A, ["ita", "eng"])] == [4, 2]  # requested order
    assert [a.pid for a in _pick_audio(A, ["jpn"])] == [1]            # none found: the first
    assert _pick_audio([], ["ita"]) == []


def test_pick_audio_logs_fallback(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="bd3d_fs")
    _pick_audio(A, ["jpn"], log_as="Episode 1")
    assert "Episode 1: no jpn audio track, using eng" in caplog.text
    caplog.clear()
    _pick_audio(A, ["ita"], log_as="Episode 1")   # found: nothing logged
    assert not caplog.text
    _pick_audio(A, ["jpn"])                        # no log_as: nothing logged
    assert not caplog.text


def test_first_per_lang() -> None:
    tracks = [SubTrack(1, "ita"), SubTrack(2, "eng"), SubTrack(3, "ita")]
    assert _first_per_lang(tracks) == [SubTrack(1, "ita"), SubTrack(2, "eng")]


def test_find_sidecars(tmp_path: Path) -> None:
    for name in ("Movie.mkv", "Movie.srt", "Movie.ita.srt", "Movie.eng.SUP", "Movie.txt",
                 "Movie2.srt", "Other.srt"):
        (tmp_path / name).write_text("x")
    assert find_sidecars(str(tmp_path / "Movie.mkv")) == [
        (".eng.SUP", str(tmp_path / "Movie.eng.SUP")),
        (".ita.srt", str(tmp_path / "Movie.ita.srt")),
        (".srt", str(tmp_path / "Movie.srt"))]


def test_is_bluray_is_dvd(tmp_path: Path) -> None:
    (tmp_path / "bd" / "BDMV").mkdir(parents=True)
    (tmp_path / "bd" / "BDMV" / "index.bdmv").write_text("")
    (tmp_path / "dvd" / "VIDEO_TS").mkdir(parents=True)
    (tmp_path / "dvd" / "VIDEO_TS" / "VIDEO_TS.IFO").write_text("")
    (tmp_path / "x.ISO").write_text("")
    assert is_bluray(tmp_path / "bd") and not is_dvd(tmp_path / "bd")
    assert is_dvd(tmp_path / "dvd") and not is_bluray(tmp_path / "dvd")
    assert is_bluray(tmp_path / "x.ISO")
    assert not is_bluray(tmp_path / "missing")


# --- Blu-ray -----------------------------------------------------------------

def bluray(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, disc: FakeBluray,
           langs: list[str] | None = None, env: dict[str, str] | None = None) -> BlurayDiscSource:
    iso = tmp_path / "Tron.iso"
    iso.write_text("")
    (tmp_path / "Tron.ita.srt").write_text("1")
    monkeypatch.setattr(sources, "_open_disc", opener(disc, env))
    return BlurayDiscSource(str(iso), langs)


def test_bluray_3d(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    disc = FakeBluray()
    s = bluray(monkeypatch, tmp_path, disc)
    assert disc.closed
    assert not s.two_d and s.playlist == "00070"       # the longest title with MVC in every clip
    assert (s.category, s.name_suffix, s.quality_key) == ("Blu-ray 3D", " - 3D SBS", "3d")
    assert s.name == "Tron - Legacy"
    assert s.duration == pytest.approx(3600.0 + 3599.0)
    assert s.starts == [0.0, 3600.0]
    assert (s.audio_pids, s.audio_langs) == ([0x1101, 0x1102, 0x1103], ["eng", "ita", "deu"])
    assert s.audio_desc == "0x1101 eng dts-hd ma, 0x1102 ita dts, 0x1103 deu ac3"
    assert [(t.stream, t.lang) for t in s.subs] == [(0x1200, "ita"), (0x1201, "eng")]
    assert s.sidecars == [(".ita.srt", str(tmp_path / "Tron.ita.srt"))]

    v = s.variants()
    assert [(x.label, x.audio_pids, x.audio_desc) for x in v] == [
        ("ENG", [0x1101], "0x1101 eng dts-hd ma"), ("ITA", [0x1102], "0x1102 ita dts"),
        ("DEU", [0x1103], "0x1103 deu ac3")]
    assert s.audio_map() == ["-map", "1:i:0x1101", "-metadata:s:a:0", "language=eng",
                             "-map", "1:i:0x1102", "-metadata:s:a:1", "language=ita",
                             "-map", "1:i:0x1103", "-metadata:s:a:2", "language=deu"]


def test_bluray_keyframes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    s = bluray(monkeypatch, tmp_path, FakeBluray())
    assert s.keyframe_at_or_before(0) == 0.0
    assert s.keyframe_at_or_before(-3) == 0.0
    ms = 0.006                                   # EP_map precision (256 / 45 kHz)
    # clip 1 has its in time at 1 s: keyframes at -1, 1, 3 ... s of the title
    assert s.keyframe_at_or_before(101.5) == pytest.approx(101.0, abs=ms)
    # clip 2 starts at 3600 s with in time 2 s: keyframes at 3600, 3602 ...
    assert s.keyframe_at_or_before(3605.0) == pytest.approx(3604.0, abs=ms)
    # the truncated EP_map time falls a few ms before the in time: never before the clip
    assert s.keyframe_at_or_before(3600.5) == 3600.0


def test_bluray_keyframe_within_its_clip(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # a keyframe before its clip's start sends the decoder to a time no clip holds
    # (371d80a); one after the requested time leaves a gap the pipeline never covers
    s = bluray(monkeypatch, tmp_path, FakeBluray())
    ends = [*s.starts[1:], s.duration]

    @settings(max_examples=200, deadline=None)
    @given(clip=st.integers(0, len(s.starts) - 1), into=st.floats(0.0, 1.0, exclude_max=True))
    def within_clip(clip: int, into: float) -> None:
        seconds = s.starts[clip] + into * (ends[clip] - s.starts[clip])
        assert s.starts[clip] <= s.keyframe_at_or_before(seconds) <= seconds

    within_clip()


@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_bluray_3d_commands(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                            platform: str) -> None:
    s = bluray(monkeypatch, tmp_path, FakeBluray(), ["ita"],
               env={"LIBAACS_PATH": "libmmbd", "LIBBDPLUS_PATH": "libmmbd"})
    s.sub = s.subs[1]
    # 3D audio over loopback TCP: the same commands on every platform (#192)
    monkeypatch.setattr(sources.sys, "platform", platform)
    # the decrypt backend's variables are not an argv prefix: the caller (library.py,
    # procchain.ProcessChain) passes them as the process environment
    assert s.env == {"LIBAACS_PATH": "libmmbd", "LIBBDPLUS_PATH": "libmmbd"}
    cmd = s.video_command(100.0)
    assert cmd[0] == sys.executable
    assert cmd[1].endswith("disc_reader.py")
    assert cmd[2:] == [str(tmp_path / "Tron.iso"), "--playlist", "00070", "--start", "100.002",
                       "--audio-pid", "0x1102", "--audio-pid", "0x1201", "--audio-port", cmd[-1]]
    port = int(cmd[-1])
    assert 0 < port < 65536
    with socket.socket() as free:        # nobody holds the port: ffmpeg can listen on it
        free.bind(("127.0.0.1", port))
    assert s.audio_input(100.0) == \
        ["-f", "mpegts", "-analyzeduration", "1000000", "-probesize", "5000000",
         "-i", f"tcp://127.0.0.1:{port}?listen=1&listen_timeout=60000"]
    # every pipeline start gets its own port, and audio_input() follows it
    port2 = int(s.video_command(0.0)[-1])
    assert s.audio_input(0.0)[-1] == f"tcp://127.0.0.1:{port2}?listen=1&listen_timeout=60000"


def test_bluray_2d(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    disc = FakeBluray(three_d=False, name="", volume_id="READY_PLAYER_ONE")
    monkeypatch.setattr(disc, "titles", lambda: [Title("00080", 7300.0)])
    s = bluray(monkeypatch, tmp_path, disc,
               ["ita", "eng"])
    assert s.two_d and s.playlist == "00080"
    assert (s.category, s.name_suffix, s.frame_size, s.quality_key) == \
        ("Blu-ray", "", "1920x1080", "2d")
    assert s.name == "Ready Player One"
    assert s.audio_langs == ["ita", "eng"]
    cmd = s.video_command(10.0)
    assert cmd[-6:] == ["--audio-pid", "0x1102", "--audio-pid", "0x1101", "--mode", "2d"]
    assert "--audio-port" not in cmd


@pytest.mark.parametrize("three_d", [False, True])
def test_bluray_longest_playlist_malformed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                           caplog: pytest.LogCaptureFixture,
                                           three_d: bool) -> None:
    """#65: the longest playlist (00080) is malformed: the movie is the next readable
    title, 00070 (in 3D when the disc has it), instead of the disc failing."""
    read_file = FakeBluray.read_file
    broken = {"BDMV/PLAYLIST/00080.mpls"}

    def read(self: FakeBluray, path: str) -> bytes:
        return b"not MPLS" if path in broken else read_file(self, path)

    monkeypatch.setattr(FakeBluray, "read_file", read)
    caplog.set_level(logging.WARNING, logger="bd3d_fs")
    disc = FakeBluray(three_d=three_d)
    s = bluray(monkeypatch, tmp_path, disc)
    assert (s.playlist, s.two_d) == ("00070", not three_d)
    assert f"{tmp_path / 'Tron.iso'}: playlist 00080 skipped: not an MPLS file" in caplog.text
    assert disc.closed

    broken.add("BDMV/PLAYLIST/00070.mpls")              # nothing readable left
    with pytest.raises(OSError, match="no readable title"):
        bluray(monkeypatch, tmp_path, disc)


@dataclass
class RegionVariantsBluray(FakeBluray):
    """#280 (The Dark Knight Rises): two playlists of the same movie, the same play
    items on one clip that carries every audio track, each listing in its STN only
    the tracks of its market. libbluray lists the Japanese one first."""
    three_d: bool = False
    name: str = "The Dark Knight Rises"
    volume_id: str = "DARK_KNIGHT_RISES"

    @override
    def titles(self) -> list[Title]:
        return [Title("00092", 10650.0), Title("00091", 10650.0)]

    @override
    def read_file(self, path: str) -> bytes:
        stn = {"00091": [Stream(0x1100, "eng", 0x86), Stream(0x1105, "ita", 0x81),
                         Stream(0x1104, "fre", 0x81)],
               "00092": [Stream(0x1100, "eng", 0x86), Stream(0x1101, "eng", 0x81),
                         Stream(0x1108, "jpn", 0x81)]}
        name = path.rsplit("/", 1)[1][:5]
        if path.startswith("BDMV/PLAYLIST/"):
            return mpls([Item("00004", 0, 45_000 * 10650, stn[name], PGS)])
        return clpi(3_000_000, EPS)


@pytest.mark.parametrize(("langs", "playlist", "chosen"), [
    (["ita"], "00091", ["ita"]),           # the playlist that offers the language asked for
    (["jpn"], "00092", ["jpn"]),
    (["eng"], "00091", ["eng"]),           # both offer it: the lowest number
    (None, "00091", ["eng", "ita", "fra"]),  # all: the one with the most languages
])
def test_bluray_region_variants_requested_audio(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, langs: list[str] | None,
        playlist: str, chosen: list[str]) -> None:
    s = bluray(monkeypatch, tmp_path, RegionVariantsBluray(), langs)
    assert (s.playlist, s.audio_langs) == (playlist, chosen)


def test_bluray_region_variants_every_language_listed(monkeypatch: pytest.MonkeyPatch,
                                                      tmp_path: Path) -> None:
    """#285: the languages the tray's Options menu can offer are those of every
    variant of the movie, not only of the playlist chosen (here, jpn is in 00092)."""
    s = bluray(monkeypatch, tmp_path, RegionVariantsBluray(), ["ita"])
    assert s.playlist == "00091"
    assert s.all_audio_langs == ["eng", "ita", "fra", "jpn"]


def test_bluray_variant_with_other_content_is_not_taken(monkeypatch: pytest.MonkeyPatch,
                                                         tmp_path: Path) -> None:
    """#280: only a playlist with the same play items is the same movie: an equally
    long title on another clip is not a variant of it: the lowest number is taken,
    whatever the language."""
    read_file = RegionVariantsBluray.read_file

    def read(self: RegionVariantsBluray, path: str) -> bytes:
        if path == "BDMV/PLAYLIST/00092.mpls":
            return mpls([Item("00005", 0, 45_000 * 10650, [Stream(0x1108, "jpn", 0x81)], PGS)])
        return read_file(self, path)

    monkeypatch.setattr(RegionVariantsBluray, "read_file", read)
    s = bluray(monkeypatch, tmp_path, RegionVariantsBluray(), ["jpn"])
    assert s.playlist == "00091"


def test_bluray_all_on_series_lists_the_variants_languages(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#318: a series chosen offline lists in the status file the languages of every
    region variant of each episode, not only of the playlist played."""
    iso = tmp_path / "Series.iso"
    iso.write_text("")
    disc = _region_variant_series()

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso), ["ita"])
             if isinstance(s, BlurayDiscSource)]
    assert [s.playlist for s in found] == ["00001", "00003"]
    assert [s.all_audio_langs for s in found] == [["eng", "ita", "jpn"]] * 2
    # the status file (#250), as the tray reads it: both markets' languages
    assert bd3d_fs.ready_report(list(found)).audio_langs == ("eng", "ita", "jpn")


def test_bluray_all_on_series_plays_the_variant_with_the_asked_language(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#318/#280: a language only another market's playlist of an episode lists makes
    the next load play that variant, and the status file still lists every language."""
    iso = tmp_path / "Series.iso"
    iso.write_text("")
    disc = _region_variant_series()

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso), ["jpn"])
             if isinstance(s, BlurayDiscSource)]
    assert [(s.playlist, s.audio_langs) for s in found] == [("00002", ["jpn"]),
                                                            ("00004", ["jpn"])]
    assert bd3d_fs.ready_report(list(found)).audio_langs == ("eng", "jpn", "ita")


def test_bluray_all_on_movie_lists_the_variants_languages(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#318: a movie with region variants (#280) lists every variant's languages in
    the status file, whichever of them is played."""
    iso = tmp_path / "Dkr.iso"
    iso.write_text("")
    monkeypatch.setattr(sources, "_open_disc", opener(RegionVariantsBluray()))
    found = [s for s in BlurayDiscSource.all_on(str(iso), ["ita"])
             if isinstance(s, BlurayDiscSource)]
    assert [s.playlist for s in found] == ["00091"]
    assert bd3d_fs.ready_report(list(found)).audio_langs == ("eng", "ita", "fra", "jpn")
    found = [s for s in BlurayDiscSource.all_on(str(iso), ["jpn"])
             if isinstance(s, BlurayDiscSource)]
    assert [(s.playlist, s.audio_langs) for s in found] == [("00092", ["jpn"])]
    assert bd3d_fs.ready_report(list(found)).audio_langs == ("eng", "jpn", "ita", "fra")


def test_bluray_no_title(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    disc = FakeBluray()
    def no_titles(self: FakeBluray) -> list[Title]:
        return []

    monkeypatch.setattr(FakeBluray, "titles", no_titles)
    with pytest.raises(OSError, match="no title"):
        bluray(monkeypatch, tmp_path, disc)
    assert disc.closed


@dataclass
class MultiEpisodeBluray:
    """A disc whose titles are given directly as {playlist: items}, for all_on();
    3D when `dep_clips` gives the MVC dependent view clips of some playlists."""
    playlists: dict[str, list[Item]]
    name: str = "Rick and Morty Staffel1 - Blu-ray"
    volume_id: str = "RICK_AND_MORTY_S1"
    closed: bool = False
    dep_clips: dict[str, list[str]] = field(default_factory=dict[str, list[str]])

    def info(self) -> DiscInfo:
        return DiscInfo(self.name, self.volume_id, bool(self.dep_clips), True, 0, "AACS")

    def titles(self) -> list[Title]:
        return [Title(pl, sum((it.out_time - it.in_time) / 45_000 for it in items))
                for pl, items in self.playlists.items()]

    def read_file(self, path: str) -> bytes:
        name = path.rsplit("/", 1)[1][:5]
        if path.endswith(".mpls"):
            return mpls(self.playlists[name], self.dep_clips.get(name))
        dep = any(name in clips for clips in self.dep_clips.values())
        return clpi(3_000_000, EPS, extents=list(range(0, 3_000_000, 50_000)),
                    pid=0x1012 if dep else 0x1011)

    def list_dir(self, path: str) -> list[str]:
        assert path == "BDMV/STREAM"
        clips = {it.clip for items in self.playlists.values() for it in items}
        clips |= {c for deps in self.dep_clips.values() for c in deps}
        return [f"{c}.m2ts" for c in clips] + ["SSIF"]

    def close(self) -> None:
        self.closed = True


def _region_variant_series() -> MultiEpisodeBluray:
    """#280: every episode of this series has a region variant playlist, the same play
    items with only its market's audio tracks in the STN (europe eng+ita, japan eng+jpn)."""
    def ep(clip: str, audio: list[Stream]) -> Item:
        return Item(clip, 0, 45_000 * 1200, audio=audio)

    europe = [Stream(0x1100, "eng", 0x81), Stream(0x1101, "ita", 0x81)]
    japan = [Stream(0x1100, "eng", 0x81), Stream(0x1108, "jpn", 0x81)]
    return MultiEpisodeBluray({
        "00001": [ep("00010", europe)], "00002": [ep("00010", japan)],
        "00003": [ep("00020", europe)], "00004": [ep("00020", japan)],
    })


def test_bluray_all_on_dedup_and_audio_fallback(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Reproduces #25, shaped like the real disc (Rick_Morty_S1, MPLS dump in PR #34):
    episodes with ita+eng, a variant playlist per episode with a near-empty clip appended
    (same episode, must not be listed twice), and further titles with their own clips and
    no Italian track (must still show up, with the audio fallback made visible)."""
    iso = tmp_path / "Rick.iso"
    iso.write_text("")

    def ep(clip: str, audio: list[Stream]) -> Item:
        return Item(clip, 0, 45_000 * 1200, audio=audio)

    def card(clip: str) -> Item:
        return Item(clip, 0, 45_000 * 5)

    ita_and_eng = [Stream(0x1100, "eng", 0x81), Stream(0x1101, "ita", 0x81)]
    eng_only = [Stream(0x1100, "eng", 0x81)]
    disc = MultiEpisodeBluray({
        "00001": [ep("00010", ita_and_eng)],
        "00002": [ep("00020", ita_and_eng)],
        # the same two episodes with a short clip appended (01004... on the real disc)
        "00013": [ep("00010", ita_and_eng), card("00099")],
        "00014": [ep("00020", ita_and_eng), card("00099")],
        # a separate pair of titles, really without an Italian track
        "00021": [ep("00030", eng_only)],
        "00022": [ep("00040", eng_only)],
    })
    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    caplog.set_level(logging.WARNING, logger="bd3d_fs")

    found = [s for s in BlurayDiscSource.all_on(str(iso), ["ita"])
             if isinstance(s, BlurayDiscSource)]

    assert [s.playlist for s in found] == ["00001", "00002", "00021", "00022"]
    assert [s.audio_langs for s in found] == [["ita"], ["ita"], ["eng"], ["eng"]]
    assert caplog.text.count("no ita audio track, using eng") == 2
    assert "Rick and Morty - Extra 1: no ita audio track, using eng" in caplog.text
    assert "Rick and Morty - Extra 2: no ita audio track, using eng" in caplog.text
    # #27: the season from the disc name ("Staffel1"), episodes in play-all order;
    # #39: the eng-only titles are the disc's extras, numbered apart in Extra/;
    # #81: named after the show like the episodes, no episode number applies to them
    assert [(s.name, s.subfolder) for s in found] == [
        ("S01E01 - Rick and Morty", ""), ("S01E02 - Rick and Morty", ""),
        ("Rick and Morty - Extra 1", "Extra"),
        ("Rick and Morty - Extra 2", "Extra")]
    # the same split whatever language is asked for (#39: eng would number them 3, 4)
    for langs in (["eng"], None):
        again = BlurayDiscSource.all_on(str(iso), langs)
        assert [s.subfolder for s in again] == ["", "", "Extra", "Extra"]


def _ep(clip: str) -> Item:
    return Item(clip, 0, 45_000 * 1200, audio=[Stream(0x1100, "eng", 0x81)])


def _card(clip: str) -> Item:
    return Item(clip, 0, 45_000 * 5)


def test_bluray_all_on_single_title(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    iso = tmp_path / "Movie.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray({"00001": [_ep("00010")]})

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = BlurayDiscSource.all_on(str(iso))
    assert len(found) == 1
    assert isinstance(found[0], BlurayDiscSource)
    assert (found[0].playlist, found[0].name, found[0].subfolder) == \
        ("00001", "Rick and Morty Staffel1", "")
    assert disc.closed


@pytest.mark.parametrize(("duration", "count"), [(599, 1), (600, 4)])
def test_bluray_all_on_short_titles(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                    duration: int, count: int) -> None:
    iso = tmp_path / "Movie.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray({
        f"{i:05}": [Item(f"{i * 10:05}", 0, 45_000 * duration,
                         audio=[Stream(0x1100, "eng", 0x81)])]
        for i in range(1, 5)
    })

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = BlurayDiscSource.all_on(str(iso))
    assert len(found) == count
    assert [s.name for s in found] == (["Rick and Morty Staffel1"] if count == 1 else
                                      [f"S01E{i:02} - Rick and Morty" for i in range(1, 5)])


@pytest.mark.parametrize(("longest", "count"), [(1951, 1), (1950, 2)])
def test_bluray_all_on_duration_ratio(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                      longest: int, count: int) -> None:
    iso = tmp_path / "Movie.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray({
        "00001": [Item("00010", 0, 45_000 * 1300, audio=[Stream(0x1100, "eng", 0x81)])],
        "00002": [Item("00020", 0, 45_000 * longest, audio=[Stream(0x1100, "eng", 0x81)])],
    })

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]
    assert len(found) == count
    assert [(s.playlist, s.name) for s in found] == (
        [("00002", "Rick and Morty Staffel1")] if count == 1 else
        [("00001", "S01E01 - Rick and Morty"), ("00002", "S01E02 - Rick and Morty")])


def test_bluray_all_on_variants_of_one_episode(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    iso = tmp_path / "Movie.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray({
        "00001": [_ep("00010")],
        "00002": [_ep("00010"), _card("00099")],
        "00003": [_ep("00010"), _card("00098")],
    })

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = BlurayDiscSource.all_on(str(iso))
    assert len(found) == 1
    assert isinstance(found[0], BlurayDiscSource)
    # the one without the short clip appended (#349)
    assert (found[0].playlist, found[0].name) == ("00001", "Rick and Morty Staffel1")


@pytest.mark.parametrize(("dep_clips", "expected"), [
    ({"00002": ["00011"], "00004": ["00021"]}, ["00002", "00004"]),
    ({}, ["00001", "00003"]),
])
def test_bluray_all_on_3d_variant_of_episode(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        dep_clips: dict[str, list[str]], expected: list[str]) -> None:
    """#189: each episode has a 2D playlist (the lower number) and a 3D one sharing its
    opening clip. On a 3D disc (dep_clips set, has_3d True) the dedup must keep the 3D
    variant of each episode, not the lowest number; on a 2D disc nothing changes."""
    iso = tmp_path / "Series.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray({
        "00001": [_ep("00010")],
        "00002": [_ep("00010")],
        "00003": [_ep("00020")],
        "00004": [_ep("00020")],
    }, dep_clips=dep_clips)

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]
    assert [s.playlist for s in found] == expected


@pytest.mark.parametrize("duration", [1200, 200])
def test_bluray_all_on_malformed_mpls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                      caplog: pytest.LogCaptureFixture, duration: int) -> None:
    """#63: a malformed playlist is skipped (logged), long or short, and the disc loads
    with the other titles; the short one no longer turns a series into a movie."""
    iso = tmp_path / "Movie.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray({
        "00001": [_ep("00010")], "00002": [_ep("00020")],
        "00003": [Item("00030", 0, 45_000 * duration)],
    })
    read_file = MultiEpisodeBluray.read_file
    malformed_reads = 0

    def read(self: MultiEpisodeBluray, path: str) -> bytes:
        nonlocal malformed_reads
        if path == "BDMV/PLAYLIST/00003.mpls":
            malformed_reads += 1
            return b"not MPLS"
        return read_file(self, path)

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(MultiEpisodeBluray, "read_file", read)
    monkeypatch.setattr(sources, "_open_disc", open_disc)
    caplog.set_level(logging.WARNING, logger="bd3d_fs")
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]
    assert [(s.playlist, s.name) for s in found] == [
        ("00001", "S01E01 - Rick and Morty"), ("00002", "S01E02 - Rick and Morty")]
    assert f"{iso}: playlist 00003 skipped: not an MPLS file" in caplog.text
    assert malformed_reads == 1
    assert disc.closed


def test_playlist_titles_are_the_bluray_candidates(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """#305: the Blu-ray adapter of title_choice.TitleChoice: one candidate per
    playlist libbluray lists, by number, its segments its play items keyed by (clip,
    in time, out time). A playlist whose MPLS cannot be parsed is left out, logged,
    as all_on() does (#63)."""
    disc = FakeBluray()
    candidates = sources.playlist_titles(disc, "/x/Tron.iso")  # type: ignore[arg-type]
    assert [(c.number, c.duration, [(s.key, s.duration) for s in c.segments])
            for c in candidates] == [
        ("00070", 7200.0, [(("00131", 45_000, 45_000 * 3601), 3600.0),
                            (("00133", 90_000, 90_000 + 45_000 * 3599), 3599.0)]),
        ("00080", 7300.0, [(("00200", 0, 45_000 * 7300), 7300.0)])]
    # they are candidate titles as they are: the shared function takes them (what it
    # picks from the recorded discs is test_recorded.py's subject)
    assert sources.PlaylistChoice(has_3d=True).choose(candidates)

    read_file = FakeBluray.read_file

    def read(self: FakeBluray, path: str) -> bytes:
        return b"not MPLS" if path.endswith("00080.mpls") else read_file(self, path)

    monkeypatch.setattr(FakeBluray, "read_file", read)
    caplog.set_level(logging.WARNING, logger="bd3d_fs")
    kept = sources.playlist_titles(disc, "/x/Tron.iso")  # type: ignore[arg-type]
    assert [c.number for c in kept] == ["00070"]
    assert "/x/Tron.iso: playlist 00080 skipped: not an MPLS file" in caplog.text


def _playlist(number: str, *items: tuple[str, float], langs: tuple[str, ...] = ("eng",),
              three_d: bool = False) -> sources.PlaylistTitle:
    """A playlist playing these (clip, minutes), each with these audio languages."""
    audio = [AudioStream(pid=0x1100 + n, codec="ac3", lang=lang) for n, lang in enumerate(langs)]
    played = [PlayItem(clip, 0, int(45_000 * 60 * minutes), f"d{clip}" if three_d else "", audio)
              for clip, minutes in items]
    return sources.PlaylistTitle(number, sum(it.duration for it in played), played)


def _offer(*titles: sources.PlaylistTitle, has_3d: bool = False,
           langs: list[str] | None = None) -> tuple[list[str], list[str]]:
    choice = sources.PlaylistChoice(has_3d, langs).choose(titles)
    return [t.playlist for t in choice.titles], [t.playlist for t in choice.extras]


@pytest.mark.parametrize(("langs", "expected"), [
    (["ita"], ["00002", "00004"]),
    (["jpn"], ["00001", "00003"]),
    (["eng"], ["00001", "00003"]),              # both offer it: the first
    (["jpn", "ita"], ["00001", "00003"]),       # one each: the first
    (None, ["00002", "00004"]),                 # every language: the one with the most
])
def test_playlist_choice_region_variants_of_a_series(langs: list[str] | None,
                                                     expected: list[str]) -> None:
    """#280 on a series: each episode has two playlists with the same play items, each
    listing its market's audio tracks: the one with the language asked for is kept."""
    japan, europe = ("eng", "jpn"), ("eng", "ita", "fra")
    assert _offer(_playlist("00001", ("a", 40), langs=japan),
                  _playlist("00002", ("a", 40), langs=europe),
                  _playlist("00003", ("b", 42), langs=japan),
                  _playlist("00004", ("b", 42), langs=europe), langs=langs) == (expected, [])


@pytest.mark.parametrize("two_d", [
    [("a", 60), ("b", 40)],                     # the same content
    [("a", 60), ("b", 40), ("bumper", 0.3)],    # 2D the longer one: a near-identical variant
    [("a", 60), ("b", 40), ("scenes", 15)],     # and another version
    [("a", 60)],                                # a part of the movie
])
def test_playlist_choice_keeps_the_3d_version(two_d: list[tuple[str, float]]) -> None:
    """On a 3D disc the 2D version of a 3D title is left out, whichever is longer
    or listed first."""
    flat = _playlist("00001", *two_d)
    deep = _playlist("00002", ("a", 60), ("b", 40), three_d=True)
    assert _offer(flat, deep, has_3d=True) == (["00002"], [])


def test_playlist_choice_3d_with_a_few_seconds_more_than_the_2d(
        caplog: pytest.LogCaptureFixture) -> None:
    """Review of #349: a 3D playlist that is the 2D one plus a short 3D-only clip is
    not dropped as its near-identical variant."""
    caplog.set_level(logging.DEBUG, logger="bd3d_fs")
    flat = _playlist("00001", ("a", 100))
    deep = _playlist("00002", ("glasses", 0.2), ("a", 100), three_d=True)
    assert _offer(flat, deep, has_3d=True) == (["00002"], [])
    assert caplog.messages == ["playlist 00001: 2D version of playlist 00002"]


def test_playlist_choice_a_3d_excerpt_does_not_replace_the_2d_movie() -> None:
    movie = _playlist("00001", ("a", 25), ("b", 75))
    assert _offer(movie, _playlist("00002", ("a", 25), three_d=True), has_3d=True) == \
        (["00001"], [])


@pytest.mark.parametrize(("whole_3d", "expected"), [
    (True, ["00070"]),                          # #67, Tron: Legacy 3D
    (False, ["00083", "00082"]),                # a 2D play-all only gives the order (#189)
])
def test_playlist_choice_3d_play_all(whole_3d: bool, expected: list[str]) -> None:
    """On a 3D disc a 3D play-all of every part is the movie."""
    halves = [_playlist("00082", ("b", 60), three_d=True),
              _playlist("00083", ("a", 65), three_d=True)]
    whole = _playlist("00070", ("a", 65), ("b", 60), three_d=whole_3d)
    assert _offer(whole, *halves, has_3d=True) == (expected, [])


def test_playlist_choice_order_from_a_play_all_with_a_repeated_card() -> None:
    """The play-all gives the order even if it repeats a card after each episode."""
    assert _offer(_playlist("00001", ("b", 40)), _playlist("00002", ("a", 40)),
                  _playlist("00009", ("a", 40), ("card", 0.1), ("b", 40), ("card", 0.1))) == \
        (["00002", "00001"], [])


def test_playlist_choice_extras_by_language() -> None:
    """Rick and Morty (#137): the episodes dubbed, a second set in one language only is
    the extras, with the titles of another length; not a trailer, nor their play-all.
    The episodes in the order of theirs."""
    both = ("ita", "eng")
    episodes = [_playlist(f"0000{n}", (f"e{n}", 22), langs=both) for n in (1, 2)]
    animatics = [_playlist(f"0001{n}", (f"x{n}", 22)) for n in (1, 2)]
    assert _offer(*episodes, *animatics, _playlist("00020", ("featurette", 19)),
                  _playlist("00021", ("trailer", 3)),
                  _playlist("00022", ("dubbed", 13), langs=both),
                  _playlist("00023", ("x1", 22), ("x2", 22)),
                  _playlist("00024", ("featurette", 19)),
                  _playlist("00030", ("e2", 22), ("e1", 22), langs=both)) == \
        (["00002", "00001"], ["00011", "00012", "00020", "00022"])


def test_bluray_all_on_same_content_in_another_order(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    iso = tmp_path / "Series.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray({
        "00001": [_ep("00010"), _ep("00030"), _ep("00020")],
        "00002": [_ep("00020"), _ep("00010"), _ep("00030")],
        "00003": [_ep("00030"), _ep("00020"), _ep("00010")],
    })

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]
    # one thing three times, not three episodes: the lowest number
    assert [(s.playlist, s.name, s.duration) for s in found] == [
        ("00001", "Rick and Morty Staffel1", 3600)]
    assert disc.closed


def test_bluray_all_on_obfuscated_playlists(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#306, #63: a movie in 12 clips among 300 fake playlists of the same clips in
    shuffled order, each replaying some or missing some, and unreadable ones. The real
    playlist, neither the first nor the longest, is the one offered. (A fake with every
    clip exactly once, in another order, has the same content: nothing in the playlist
    tells it apart; a real disc is recorded in #323.)"""
    iso = tmp_path / "Movie.iso"
    iso.write_text("")
    rng = random.Random(306)      # noqa: S311 — the same disc every run
    clips = [_movie(f"{n:05}", 8 + n % 3) for n in range(100, 112)]
    playlists = {"00417": clips}
    for n in range(300):
        shuffled = rng.sample(clips, len(clips))
        fake = shuffled[:-rng.randint(1, 4)] if n % 2 else shuffled + shuffled[:rng.randint(1, 4)]
        playlists[f"{200 + n + (n >= 217):05}"] = fake
    unreadable = {f"{n:05}" for n in range(600, 650)}
    disc = MultiEpisodeBluray(dict(sorted((playlists | dict.fromkeys(unreadable, clips)).items())),
                              name="Movie", volume_id="MOVIE")
    read_file = MultiEpisodeBluray.read_file

    def read(self: MultiEpisodeBluray, path: str) -> bytes:
        return b"not MPLS" if path[-10:-5] in unreadable else read_file(self, path)

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(MultiEpisodeBluray, "read_file", read)
    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]
    assert [(s.playlist, s.name) for s in found] == [("00417", "Movie")]


def test_bluray_all_on_no_play_all_keeps_playlist_order(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#17: with no play-all playlist on the disc, episodes keep today's order:
    sorted by playlist number."""
    iso = tmp_path / "Series.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray({"00001": [_ep("00020")], "00002": [_ep("00010")]})

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]
    assert [s.playlist for s in found] == ["00001", "00002"]


def test_bluray_all_on_uses_play_all_order(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#17: a play-all playlist (PlayItems visiting each episode's opening clip in
    sequence) gives the authoritative episode order, even when playlist numbers run
    the other way; the play-all itself is not exposed as an episode."""
    iso = tmp_path / "Series.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray({
        "00001": [_ep("00020")],              # playlist number says "episode 1"...
        "00002": [_ep("00010")],              # ... but its clip is episode 2's
        "00003": [_ep("00010"), _ep("00020")],  # play-all: clip 00010, then clip 00020
    })

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]

    assert [s.playlist for s in found] == ["00002", "00001"]
    assert [s.name for s in found] == \
        ["S01E01 - Rick and Morty", "S01E02 - Rick and Morty"]


def test_bluray_all_on_play_all_with_lowest_number(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#17: a play-all with the lowest playlist number shares its opening clip with an
    episode; it must not win the deduplication in that episode's place (its double
    length would then fail the similar-duration test and collapse the disc into one
    title)."""
    iso = tmp_path / "Series.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray({
        "00000": [_ep("00010"), _ep("00020")],  # play-all: clip 00010, then clip 00020
        "00001": [_ep("00020")],
        "00002": [_ep("00010")],
    })

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]

    assert [s.playlist for s in found] == ["00002", "00001"]


def test_bluray_all_on_play_all_order_with_variants(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#17: the play-all order and the alternate-audio/subtitle dedup compose: variant
    playlists (same opening clip, a short clip appended) are still deduplicated, and the
    surviving episodes are still reordered by the play-all."""
    iso = tmp_path / "Series.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray({
        "00001": [_ep("00020")],
        "00002": [_ep("00010")],
        "00011": [_ep("00020"), _card("00099")],   # variant of the "00020" episode
        "00012": [_ep("00010"), _card("00099")],   # variant of the "00010" episode
        "00020": [_ep("00010"), _ep("00020")],      # play-all: clip 00010, then clip 00020
    })

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]

    assert [s.playlist for s in found] == ["00002", "00001"]
    assert [s.name for s in found] == \
        ["S01E01 - Rick and Morty", "S01E02 - Rick and Morty"]


def _movie(clip: str, minutes: int, langs: tuple[str, ...] = ("eng",)) -> Item:
    return Item(clip, 0, 45_000 * 60 * minutes,
                audio=[Stream(0x1100 + n, lang, 0x81) for n, lang in enumerate(langs)])


@pytest.mark.parametrize(("playlists", "dep_clips", "expected"), [
    # #67, Tron: Legacy 3D: the movie (00070) and its two halves, each one in 3D
    ({"00070": [_movie("00131", 65), _movie("00133", 60)],
      "00082": [_movie("00131", 65)], "00083": [_movie("00133", 60)]},
     {"00070": ["00132", "00134"], "00082": ["00132"], "00083": ["00134"]},
     [("00070", 7500)]),
    # the same, plus a longer 3D title that repeats a half: not the movie (review of #67)
    ({"00070": [_movie("00131", 65), _movie("00133", 60)],
      "00082": [_movie("00131", 65)], "00083": [_movie("00133", 60)],
      "00090": [_movie("00131", 65), _movie("00133", 60), _movie("00131", 65)]},
     {"00070": ["00132", "00134"], "00082": ["00132"], "00083": ["00134"],
      "00090": ["00132", "00134", "00132"]},
     [("00070", 7500)]),
    # Star Trek Into Darkness 3D: one relevant title, a short 2D trailer
    ({"00800": [_movie("00800", 132)], "00801": [_movie("00900", 2)]},
     {"00800": ["00801"]}, [("00800", 7920)]),
    # Mad Max: Fury Road 3D: two playlists of the same clip, other audio languages;
    # every language wanted: the one that offers the most (#280)
    ({"00098": [_movie("00098", 120, ("eng", "jpn"))],
      "00103": [_movie("00098", 120, ("eng", "ita", "spa"))]},
     {"00098": ["00109"], "00103": ["00109"]}, [("00103", 7200)]),
])
def test_bluray_all_on_3d_movie(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                playlists: dict[str, list[Item]],
                                dep_clips: dict[str, list[str]],
                                expected: list[tuple[str, int]]) -> None:
    """#67: a 3D disc whose 3D play-all covers every part is one movie, in 3D."""
    iso = tmp_path / "Movie.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray(playlists, name="Movie 3D", volume_id="MOVIE_3D",
                              dep_clips=dep_clips)

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]
    assert [(s.playlist, s.duration) for s in found] == expected
    assert [(s.two_d, s.name, s.subfolder) for s in found] == [(False, "Movie 3D", "")]


@pytest.mark.parametrize("extra", [
    {},
    # a 3D montage of under 5 minutes from each episode: not a play-all of the whole parts
    {"00003": [Item("00010", 0, 45_000 * 299), Item("00020", 0, 45_000 * 300)]},
])
def test_bluray_all_on_3d_series_without_play_all(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extra: dict[str, list[Item]]) -> None:
    """#67: the 3D movie rule needs a play-all of the whole parts; without one, 3D
    episodes stay episodes."""
    iso = tmp_path / "Series.iso"
    iso.write_text("")
    disc = MultiEpisodeBluray({"00001": [_ep("00010")], "00002": [_ep("00020")]} | extra,
                              dep_clips={"00001": ["00011"], "00002": ["00021"],
                                         "00003": ["00011", "00021"]})

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]
    assert [(s.playlist, s.two_d) for s in found] == [("00001", False), ("00002", False)]


def _two_episode_disc(name: str, label: str) -> MultiEpisodeBluray:
    def ep(clip: str) -> Item:
        return Item(clip, 0, 45_000 * 1200, audio=[Stream(0x1100, "eng", 0x81)])

    return MultiEpisodeBluray({"00001": [ep("00010")], "00002": [ep("00020")]},
                              name=name, volume_id=label)


@pytest.mark.parametrize(("name", "label", "expected"), [
    # #27: a recognised, reliable season -> S<season>E<episode> first in the name
    ("Rick_and_Morty_Staffel1 - Blu-ray", "RICK_AND_MORTY_S1",
     ["S01E01 - Rick and Morty", "S01E02 - Rick and Morty"]),
    # no season, no disc marker recognised (#80): episode number first
    ("Firefly - Blu-ray", "FIREFLY", ["E01 - Firefly", "E02 - Firefly"]),
    # a season split over discs: the first episode number is not known, no S/E;
    # the disc marker shows in parentheses instead of reading as part of the show (#80)
    ("Rick and Morty Staffel 1 Disc 2 - Blu-ray", "RICK_AND_MORTY_S1_D2",
     ["E01 - Rick and Morty Staffel 1 (Disc 2)", "E02 - Rick and Morty Staffel 1 (Disc 2)"]),
    # the season only in the label: the show keeps the disc's own name
    ("Rick and Morty", "RICK_AND_MORTY_S1", ["S01E01 - Rick and Morty", "S01E02 - Rick and Morty"]),
    # "Disc 2" only in the label still marks a split season; the marker still shows
    ("Show Season 1", "SHOW_S1_DISC_2",
     ["E01 - Show Season 1 (Disc 2)", "E02 - Show Season 1 (Disc 2)"]),
])
def test_bluray_episode_naming(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                               name: str, label: str, expected: list[str]) -> None:
    iso = tmp_path / "disc.iso"
    iso.write_text("")
    disc = _two_episode_disc(name, label)

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]
    assert [s.name for s in found] == expected


def test_bluray_all_on_uniform_lang_label(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#80: "Il Prigioniero" Disco 1, Italian edition: two episodes with only an Italian
    track, one with Italian + English. The language prefix must be the same for every
    episode of the disc, not just the one that happens to carry two languages; the
    fallback name also shows the disc marker instead of baking "Disco 1" into the show
    name with an episode number that looks like a continuation of it."""
    iso = tmp_path / "Prigioniero.iso"
    iso.write_text("")

    def ep(clip: str, audio: list[Stream]) -> Item:
        return Item(clip, 0, 45_000 * 1200, audio=audio)

    ita_only = [Stream(0x1100, "ita", 0x81)]
    ita_and_eng = [Stream(0x1100, "ita", 0x81), Stream(0x1101, "eng", 0x81)]
    disc = MultiEpisodeBluray({
        "00001": [ep("00010", ita_only)],
        "00002": [ep("00020", ita_only)],
        "00003": [ep("00030", ita_and_eng)],
    }, name="Il Prigioniero Disco 1 - Blu-ray", volume_id="IL_PRIGIONIERO_D1")

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]
    assert [s.name for s in found] == [
        "E01 - Il Prigioniero (Disco 1)", "E02 - Il Prigioniero (Disco 1)",
        "E03 - Il Prigioniero (Disco 1)"]
    assert [[v.label for v in s.variants()] for s in found] == \
        [["ITA"], ["ITA"], ["ITA", "ENG"]]


def test_bluray_uniform_lang_label_episode_without_audio(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#80: an episode with no selected audio track (none in the chosen languages)
    has no language to put in front of its name: it keeps the plain name instead
    of failing on audio_langs[0] when another episode forces the prefix."""
    iso = tmp_path / "disc.iso"
    iso.write_text("")

    def ep(clip: str, audio: list[Stream]) -> Item:
        return Item(clip, 0, 45_000 * 1200, audio=audio)

    disc = MultiEpisodeBluray({
        "00001": [ep("00010", [])],
        "00002": [ep("00020", [Stream(0x1100, "ita", 0x81), Stream(0x1101, "eng", 0x81)])],
        "00003": [ep("00030", [Stream(0x1100, "ita", 0x81), Stream(0x1101, "eng", 0x81)])],
    }, name="Firefly - Blu-ray", volume_id="FIREFLY")

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]
    assert [[v.label for v in s.variants()] for s in found] == \
        [[""], ["ITA", "ENG"], ["ITA", "ENG"]]


@pytest.mark.parametrize(("name", "expected"), [
    ("Il Prigioniero Disco 1", ("Disco 1", "Il Prigioniero")),
    ("Rick and Morty Staffel 1 Disc 2", ("Disc 2", "Rick and Morty Staffel 1")),
    ("Show Vol. 2", ("Vol 2", "Show")),
    ("UTOPIA_S2_D2", ("Disc 2", "UTOPIA S2")),     # "D2": the short form some labels use
    ("Dune Part 2", ("Part 2", "Dune")),
    ("Dune 2", None),
    ("Firefly", None),
])
def test_parse_disc_part(name: str, expected: tuple[str, str] | None) -> None:
    assert sources._parse_disc_part(name) == expected


@pytest.mark.parametrize(("name", "raw_names", "expected"), [
    # #81: a recognised season names the extra after the show, not the raw disc name
    ("Rick_and_Morty_Staffel1", ["Rick_and_Morty_Staffel1", "RICK AND MORTY STAFFEL1"],
     ("Rick and Morty - Extra 1", "Extra")),
    # a disc-part marker still gives the cleaned show name (no marker for extras)
    ("Il_Prigioniero_Disco_1", ["Il_Prigioniero_Disco_1", "IL PRIGIONIERO DISCO 1"],
     ("Il Prigioniero - Extra 2", "Extra")),
    # neither recognised: underscores in the fallback name become spaces
    ("Firefly_Bonus", ["Firefly_Bonus", "FIREFLY BONUS"], ("Firefly Bonus - Extra 3", "Extra")),
])
def test_episode_name_extra(name: str, raw_names: list[str],
                            expected: tuple[str, str]) -> None:
    episode = int(expected[0].rsplit(" ", 1)[1])
    assert sources._episode_name(name, raw_names, episode, True) == expected


def test_bluray_lookup_disabled_by_default_touches_no_lookup(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#84: --lookup is opt-in. Without it, lookup.disc_roles() (and so any
    network access) is never called, even on a multi-episode disc."""
    iso = tmp_path / "disc.iso"
    iso.write_text("")
    disc = _two_episode_disc("Rick_and_Morty_Staffel1 - Blu-ray", "RICK_AND_MORTY_S1")

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("lookup.disc_roles() must not be called")

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    monkeypatch.setattr(sources.lookup, "disc_roles", fail)
    found = [s for s in BlurayDiscSource.all_on(str(iso)) if isinstance(s, BlurayDiscSource)]
    assert [s.name for s in found] == ["S01E01 - Rick and Morty", "S01E02 - Rick and Morty"]


def test_bluray_lookup_enabled_appends_online_titles(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """--lookup on: a title lookup.disc_roles() returns with no role is appended to
    the offline name, and it is called with this disc's content hash and playlists."""
    iso = tmp_path / "disc.iso"
    iso.write_text("")
    disc = _two_episode_disc("Rick_and_Morty_Staffel1 - Blu-ray", "RICK_AND_MORTY_S1")
    seen: dict[str, object] = {}

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    def fake_disc_roles(content_hash: str, playlists: list[str]) -> dict[str, Role]:
        seen.update(content_hash=content_hash, playlists=playlists)
        return {"00001": Role(None, "Pilot", None, None),
                "00002": Role(None, "Lawnmower Dog", None, None)}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    monkeypatch.setattr(sources.lookup, "disc_roles", fake_disc_roles)
    found = [s for s in BlurayDiscSource.all_on(str(iso), lookup_enabled=True)
            if isinstance(s, BlurayDiscSource)]

    assert [s.name for s in found] == \
        ["S01E01 - Rick and Morty - Pilot", "S01E02 - Rick and Morty - Lawnmower Dog"]
    assert seen["playlists"] == ["00001", "00002"]
    assert seen["content_hash"]            # computed from the clips just read


def test_bluray_lookup_no_titles_found_keeps_offline_naming(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
        ) -> None:
    """lookup.disc_roles() returning nothing (no match / network error, already
    logged there) must not break naming: the offline S01E.. names are kept, with
    one more log line here."""
    iso = tmp_path / "disc.iso"
    iso.write_text("")
    disc = _two_episode_disc("Rick_and_Morty_Staffel1 - Blu-ray", "RICK_AND_MORTY_S1")

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    def no_roles(content_hash: str, playlists: list[str]) -> dict[str, Role]:
        return {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    monkeypatch.setattr(sources.lookup, "disc_roles", no_roles)
    caplog.set_level(logging.INFO, logger="bd3d_fs")
    found = [s for s in BlurayDiscSource.all_on(str(iso), lookup_enabled=True)
            if isinstance(s, BlurayDiscSource)]

    assert [s.name for s in found] == ["S01E01 - Rick and Morty", "S01E02 - Rick and Morty"]
    assert "nothing found on TheDiscDB, using the offline names" in caplog.text


def _disc_facts(found: Sequence[Source]) -> set[tuple[str, str | None, str]]:
    """What the status file (#250) shows of a disc, the same on every source of it."""
    return {(s.disc_name, s.content_hash, s.lookup_outcome) for s in found}


@pytest.mark.parametrize(("lookup_enabled", "roles", "outcome"), [
    (False, None, "not_run"),        # no --lookup: the hash all the same, no network
    (True, {"00001": Role(None, "Pilot", None, None)}, "found"),
    (True, {}, "not_found"),
    (True, "unreachable", "failed"),  # could not ask: not the same as not catalogued
])
def test_bluray_disc_facts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                           caplog: pytest.LogCaptureFixture,
                           lookup_enabled: bool, roles: dict[str, Role] | str | None,
                           outcome: str) -> None:
    """#250: every source of a disc carries the disc's name, its TheDiscDB hash
    (computed with or without --lookup) and the lookup outcome, for the tray."""
    iso = tmp_path / "disc.iso"
    iso.write_text("")
    disc = _two_episode_disc("Rick_and_Morty_Staffel1 - Blu-ray", "RICK_AND_MORTY_S1")

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    def disc_roles(content_hash: str, playlists: list[str]) -> dict[str, Role] | None:
        assert roles is not None, "no --lookup: TheDiscDB must not be asked"
        return None if isinstance(roles, str) else roles

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    monkeypatch.setattr(sources.lookup, "disc_roles", disc_roles)
    caplog.set_level(logging.INFO, logger="bd3d_fs")
    found = BlurayDiscSource.all_on(str(iso), lookup_enabled=lookup_enabled)
    [(name, content_hash, lookup_outcome)] = _disc_facts(found)
    if outcome == "failed":
        assert "TheDiscDB not reachable, using the offline names" in caplog.text
    assert name == "Rick_and_Morty_Staffel1"      # the disc's own name, as a movie gets it
    assert content_hash is not None and len(content_hash) == 32
    assert lookup_outcome == outcome


def test_bluray_disc_facts_single_title_not_looked_up(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """One title: nothing to choose, so no query even with --lookup; the hash is
    still there, for the tray's TheDiscDB link."""
    iso = tmp_path / "disc.iso"
    iso.write_text("")
    disc = _two_episode_disc("Movie", "MOVIE")
    del disc.playlists["00002"]

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    def fail(*args: object) -> dict[str, Role]:
        raise AssertionError("one title: no query")

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    monkeypatch.setattr(sources.lookup, "disc_roles", fail)
    [(name, content_hash, outcome)] = _disc_facts(
        BlurayDiscSource.all_on(str(iso), lookup_enabled=True))
    assert (name, outcome) == ("Movie", "not_run")
    assert content_hash is not None


# the real Rick_Morty_S1 disc (#94): size of each BDMV/STREAM/000NN.m2ts, from
# stat() on the mounted disc, and the hash TheDiscDB's algorithm gives for them
RICK_MORTY_S1_SIZES = [
    4804608, 4866048, 1026048, 69826560, 552960, 523714560, 523714560, 2470379520,
    2461925376, 2455695360, 2368714752, 2376744960, 2452801536, 2466834432, 2551855104,
    2502463488, 2566785024, 2503913472, 732162048, 467828736, 464904192, 460517376,
    449009664, 457365504, 463251456, 470151168, 490199040, 479956992, 522608640, 55283712,
    8761344, 17491968, 20428800, 21983232, 25823232, 11569152, 18149376, 26480640, 11630592,
    268953600, 423751680, 229890048, 240175104, 1552078848, 2359296, 2383872, 380928,
    36526080, 2537472, 4190208, 511954944]
RICK_MORTY_S1_HASH = "B3A2F27396C687706049262309771947"


class StreamDirBluray:
    """Only what _content_hash() reads: the BDMV/STREAM listing (in disc order,
    not sorted) and a CLPI per clip with its packet count."""

    def __init__(self, sizes: dict[str, int], extra_names: list[str] | None = None) -> None:
        self.sizes = sizes
        self.extra_names = extra_names or []

    def list_dir(self, path: str) -> list[str]:
        assert path == "BDMV/STREAM"
        return list(reversed(self.sizes)) + self.extra_names

    def read_file(self, path: str) -> bytes:
        assert path.startswith("BDMV/CLIPINF/") and path.endswith(".clpi")
        clip = path.removeprefix("BDMV/CLIPINF/").removesuffix(".clpi")
        name = next(n for n in self.sizes if n[:-5] == clip)
        return clpi(self.sizes[name] // 192, [(0, 0)])


def test_content_hash_matches_thediscdb_on_a_real_disc() -> None:
    """#94: every .m2ts in BDMV/STREAM counts, menus and extras no playlist
    title uses included, sorted by name: the hash TheDiscDB's own scanner gives
    for the real Rick_Morty_S1 disc. SSIF (a folder) is not a stream file."""
    sizes = {f"{i:05d}.m2ts": size for i, size in enumerate(RICK_MORTY_S1_SIZES)}
    disc = StreamDirBluray(sizes, extra_names=["SSIF"])
    assert _content_hash(disc) == RICK_MORTY_S1_HASH  # type: ignore[arg-type]
    del sizes["00000.m2ts"]                           # one menu clip less: another disc
    assert _content_hash(disc) != RICK_MORTY_S1_HASH  # type: ignore[arg-type]


def test_content_hash_none_without_stream_files() -> None:
    assert _content_hash(StreamDirBluray({}, extra_names=["SSIF"])) is None  # type: ignore[arg-type]


def test_content_hash_none_on_read_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A clip or the folder that cannot be read (disc problem) must not fail the
    disc over the hash: None, so the caller just skips TheDiscDB (#84)."""
    disc = _two_episode_disc("Show", "SHOW")

    def fail(path: str) -> bytes:
        raise OSError(f"cannot read {path}")

    monkeypatch.setattr(disc, "read_file", fail)
    assert _content_hash(disc) is None  # type: ignore[arg-type]
    monkeypatch.setattr(disc, "list_dir", fail)
    assert _content_hash(disc) is None  # type: ignore[arg-type]


NO_EXTRAS: list[str] = []


def test_bluray_partial_injection_closes_own_disc(monkeypatch: pytest.MonkeyPatch,
                                                  tmp_path: Path) -> None:
    """A disc passed without info/env is not used: the source opens its own and must close
    it, leaving the passed one alone."""
    own, passed = FakeBluray(), FakeBluray()
    iso = tmp_path / "Tron.iso"
    iso.write_text("")
    monkeypatch.setattr(sources, "_open_disc", opener(own))
    BlurayDiscSource(str(iso), _disc=passed)  # type: ignore[arg-type]
    assert own.closed and not passed.closed


def test_bluray_all_on_opens_disc_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#24: a multi-episode disc must open once (one bd_open + AACS handshake), not
    once per episode: all_on() keeps its disc open and hands it down to every episode."""
    iso = tmp_path / "Rick.iso"
    iso.write_text("")

    def ep(clip: str) -> Item:
        return Item(clip, 0, 45_000 * 1200, audio=[Stream(0x1100, "eng", 0x81)])

    disc = MultiEpisodeBluray({
        "00001": [ep("00010")], "00002": [ep("00020")], "00003": [ep("00030")],
    })
    opens = 0

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        nonlocal opens
        opens += 1
        return disc, disc.info(), {}

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    found = BlurayDiscSource.all_on(str(iso))

    assert len(found) == 3
    assert opens == 1
    assert disc.closed


def test_decrypt_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    def nothing(name: str) -> str | None:
        return None

    def mmbd(name: str) -> str | None:
        return "libmmbd.so.0"

    def missing(self: Path) -> bool:
        return False

    # Linux's lookup, tested wherever this runs (Windows looks in MakeMKV's folder)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", nothing)
    monkeypatch.setattr(osplatform.Path, "exists", missing)
    assert sources._decrypt_backends() == [{}]
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", mmbd)
    assert sources._decrypt_backends()[1] == {"LIBAACS_PATH": "libmmbd",
                                              "LIBBDPLUS_PATH": "libmmbd"}


def test_makemkv_attempt_on_windows_names_and_loads_its_dll(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # MakeMKV's file is libmmbd64.dll there: named "libmmbd", libbluray used
    # libaacs and libbdplus again and a BD+ disc without a table was refused (#289)
    (tmp_path / "MakeMKV").mkdir()
    (tmp_path / "MakeMKV" / "libmmbd64.dll").touch()
    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path))
    for name in ("LIBAACS_PATH", "LIBBDPLUS_PATH"):
        monkeypatch.delenv(name, raising=False)
    events: list[str] = []

    class Disc(FakeBluray):
        def __init__(self, path: str) -> None:
            names = [os.environ.get(k, "") for k in ("LIBAACS_PATH", "LIBBDPLUS_PATH")]
            events.append(f"open {names}")
            mmbd = names == ["libmmbd64", "libmmbd64"]   # what libbluray can find
            super().__init__(protection="AACS + BD+",
                             aacs_library="libmmbd" if mmbd else "libaacs",
                             bdplus_library="libmmbd" if mmbd else "libbdplus")

    def no_table(path: str) -> bool:
        return False

    monkeypatch.setattr(bluray_module, "Disc", Disc)
    monkeypatch.setattr(bluray_module, "bdplus_table_found", no_table)
    monkeypatch.setattr(sources, "load_makemkv", lambda: events.append("load makemkv"))
    _, info, env = sources._open_disc("E:")
    assert info.bdplus_library == "libmmbd"
    assert env == {"LIBAACS_PATH": "libmmbd64", "LIBBDPLUS_PATH": "libmmbd64"}
    assert events == ["open ['', '']", "load makemkv", "open ['libmmbd64', 'libmmbd64']"]


MMBD_ENV = {"LIBAACS_PATH": "libmmbd", "LIBBDPLUS_PATH": "libmmbd"}


@pytest.mark.parametrize(("protection", "env", "used", "expected"), [
    ("", {}, ("", ""), "not encrypted"),
    ("AACS", {}, ("", ""), "AACS, decrypted with libaacs"),
    ("AACS + BD+", MMBD_ENV, ("", ""), "AACS + BD+, decrypted with MakeMKV (libmmbd)"),
    ("AACS + BD+", {}, ("", ""), "AACS + BD+, decrypted with libaacs + libbdplus"),
    # what libbluray says it used wins over the attempt's environment (#207):
    # it falls back to libmmbd by itself when libaacs has no key
    ("AACS", {}, ("libmmbd", ""), "AACS, decrypted with MakeMKV (libmmbd)"),
    ("AACS", MMBD_ENV, ("libaacs", ""), "AACS, decrypted with libaacs"),
    ("AACS + BD+", {}, ("libmmbd", "libbdplus"),
     "AACS + BD+, decrypted with MakeMKV (libmmbd) + libbdplus"),
    ("AACS + BD+", {}, ("libmmbd", "libmmbd"), "AACS + BD+, decrypted with MakeMKV (libmmbd)"),
    # LIBBDPLUS_PATH exported with a file name or a path: still MakeMKV
    # (libbluray then forces the AACS to libmmbd too, dec.c)
    ("AACS + BD+", {}, ("libmmbd", "/usr/lib/x86_64-linux-gnu/libmmbd.so.0"),
     "AACS + BD+, decrypted with MakeMKV (libmmbd)"),
    ("AACS + BD+", {}, ("libaacs", "libmmbd"),
     "AACS + BD+, decrypted with libaacs + MakeMKV (libmmbd)"),
])
def test_decrypted_with(protection: str, env: dict[str, str], used: tuple[str, str],
                        expected: str) -> None:
    info = FakeBluray(protection=protection, aacs_library=used[0],
                      bdplus_library=used[1]).info()
    assert sources._decrypted_with(info, env) == expected


def test_open_disc_accepts_bdplus_libbluray_gave_to_makemkv(
        monkeypatch: pytest.MonkeyPatch) -> None:
    # libbluray hands BD+ to libmmbd too when the AACS went through it
    # (bdplus.c), even in the attempt without LIBBDPLUS_PATH (#207). MakeMKV
    # 2.1.0's libmmbd stays clean after a seek (#274): accepted (#289), and no
    # libbdplus table is looked for
    class Disc(FakeBluray):
        def __init__(self, path: str) -> None:
            super().__init__(protection="AACS + BD+", aacs_library="libmmbd",
                             bdplus_library="libmmbd")

    def libaacs_only() -> list[dict[str, str]]:
        return [{}]

    def no_table_lookup(path: str) -> bool:
        raise AssertionError("libbdplus table looked up for a libmmbd BD+")

    monkeypatch.setattr(bluray_module, "Disc", Disc)
    monkeypatch.setattr(bluray_module, "bdplus_table_found", no_table_lookup)
    monkeypatch.setattr(sources, "_decrypt_backends", libaacs_only)
    _, info, env = sources._open_disc("/dev/sr0")
    assert info.decrypted and env == {}


def test_open_disc_loads_makemkv_only_for_its_own_attempt(
        monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows: libmmbd64 loaded only for the MakeMKV attempt, so libbluray cannot
    # fall back to it while libaacs is tried and the log names the right backend (#207)
    events: list[str] = []
    module = osplatform.makemkv_module()      # libmmbd64 when this runs on Windows

    class Disc(FakeBluray):
        def __init__(self, path: str) -> None:
            env = os.environ.get("LIBAACS_PATH")
            events.append(f"open {env}")
            super().__init__(decrypted=env == module)

    def load_makemkv() -> None:
        events.append("load makemkv")

    def both() -> list[dict[str, str]]:
        return [{}, {"LIBAACS_PATH": module, "LIBBDPLUS_PATH": module}]

    monkeypatch.setattr(bluray_module, "Disc", Disc)
    monkeypatch.setattr(sources, "load_makemkv", load_makemkv)
    monkeypatch.setattr(sources, "_decrypt_backends", both)
    monkeypatch.delenv("LIBAACS_PATH", raising=False)
    sources._open_disc("/dev/sr0")
    assert events == ["open None", "load makemkv", f"open {module}"]


def test_open_disc_tries_every_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    class Disc(FakeBluray):
        def __init__(self, path: str) -> None:
            super().__init__(decrypted=os.environ.get("LIBAACS_PATH") == "libmmbd")
            seen.append(os.environ.get("LIBAACS_PATH"))

    monkeypatch.setattr(bluray_module, "Disc", Disc)
    monkeypatch.setattr(sources, "_decrypt_backends",
                        lambda: [{}, {"LIBAACS_PATH": "libmmbd", "LIBBDPLUS_PATH": "libmmbd"}])
    monkeypatch.delenv("LIBAACS_PATH", raising=False)
    _, info, env = sources._open_disc("/dev/sr0")
    assert seen == [None, "libmmbd"] and info.decrypted and env["LIBAACS_PATH"] == "libmmbd"
    assert "LIBAACS_PATH" not in os.environ                  # restored

    def libaacs_only() -> list[dict[str, str]]:
        return [{}]

    monkeypatch.setattr(sources, "_decrypt_backends", libaacs_only)
    with pytest.raises(OSError, match="cannot decrypt"):
        sources._open_disc("/dev/sr0")


@pytest.mark.parametrize(("bdplus_by", "opens"), [
    ("libbdplus", {}),       # libaacs + libbdplus handle BD+: seeks stay clean
    ("libmmbd", MMBD_ENV),   # MakeMKV 2.1.0's libmmbd: clean after a seek too (#289)
    ("none", None),
])
def test_open_disc_bdplus_through_libbdplus_or_libmmbd(
        monkeypatch: pytest.MonkeyPatch, bdplus_by: str, opens: dict[str, str] | None) -> None:
    class Disc(FakeBluray):
        def __init__(self, path: str) -> None:
            mmbd = os.environ.get("LIBBDPLUS_PATH") == "libmmbd"
            handled = {"libbdplus": not mmbd, "libmmbd": mmbd, "none": False}[bdplus_by]
            super().__init__(decrypted=handled, protection="AACS + BD+")

    monkeypatch.delenv("LIBBDPLUS_PATH", raising=False)
    monkeypatch.setattr(bluray_module, "Disc", Disc)
    def table_found(path: str) -> bool:
        return True

    monkeypatch.setattr(bluray_module, "bdplus_table_found", table_found)
    monkeypatch.setattr(sources, "_decrypt_backends",
                        lambda: [{}, {"LIBAACS_PATH": "libmmbd", "LIBBDPLUS_PATH": "libmmbd"}])
    if opens is not None:
        _, _, env = sources._open_disc("/dev/sr0")
        assert env == opens
    else:
        with pytest.raises(sources.UnsupportedDiscError,
                           match="BD\\+ disc: not decrypted") as err:
            sources._open_disc("/dev/sr0")
        assert "KEYDB" not in str(err.value)
    assert "LIBBDPLUS_PATH" not in os.environ                # restored


def test_open_disc_refuses_bdplus_without_a_conversion_table(
        monkeypatch: pytest.MonkeyPatch) -> None:
    # libbdplus reports BD+ handled even when it has no cached table and its own
    # run of the disc's BD+ program fails: the picture would break up (#87)
    opened: list[FakeBluray] = []

    class Disc(FakeBluray):
        def __init__(self, path: str) -> None:
            super().__init__(protection="AACS + BD+")
            opened.append(self)

    monkeypatch.setattr(bluray_module, "Disc", Disc)
    def no_table(path: str) -> bool:
        return False

    def libaacs_only() -> list[dict[str, str]]:
        return [{}]

    monkeypatch.setattr(bluray_module, "bdplus_table_found", no_table)
    monkeypatch.setattr(sources, "_decrypt_backends", libaacs_only)
    with pytest.raises(sources.UnsupportedDiscError,
                       match=r"BD\+ disc: no conversion table.*MakeMKV 2\.1\.0"):
        sources._open_disc("/dev/sr0")
    assert len(opened) == 1 and opened[0].closed


def test_open_disc_bdplus_without_a_table_goes_on_to_makemkv(
        monkeypatch: pytest.MonkeyPatch) -> None:
    # no libbdplus table, MakeMKV installed: the libmmbd attempt runs instead of
    # the refusal (#289)
    opened: list[FakeBluray] = []

    class Disc(FakeBluray):
        def __init__(self, path: str) -> None:
            mmbd = os.environ.get("LIBBDPLUS_PATH") == "libmmbd"
            super().__init__(protection="AACS + BD+",
                             bdplus_library="libmmbd" if mmbd else "libbdplus")
            opened.append(self)

    def no_table(path: str) -> bool:
        return False

    monkeypatch.delenv("LIBBDPLUS_PATH", raising=False)
    monkeypatch.setattr(bluray_module, "Disc", Disc)
    monkeypatch.setattr(bluray_module, "bdplus_table_found", no_table)
    monkeypatch.setattr(sources, "load_makemkv", lambda: None)
    monkeypatch.setattr(sources, "_decrypt_backends", lambda: [{}, MMBD_ENV])
    disc, _, env = sources._open_disc("/dev/sr0")
    assert env == MMBD_ENV and disc is opened[1]
    assert opened[0].closed and not opened[1].closed


def test_open_disc_bdplus_without_a_table_and_makemkv_failing(
        monkeypatch: pytest.MonkeyPatch) -> None:
    # no libbdplus table, MakeMKV installed but not activated: the message names
    # the missing table and MakeMKV, not vm0/ (#289)
    class Disc(FakeBluray):
        def __init__(self, path: str) -> None:
            super().__init__(protection="AACS + BD+",
                             decrypted=os.environ.get("LIBBDPLUS_PATH") != "libmmbd")

    def no_table(path: str) -> bool:
        return False

    monkeypatch.delenv("LIBBDPLUS_PATH", raising=False)
    monkeypatch.setattr(bluray_module, "Disc", Disc)
    monkeypatch.setattr(bluray_module, "bdplus_table_found", no_table)
    monkeypatch.setattr(sources, "load_makemkv", lambda: None)
    monkeypatch.setattr(sources, "_decrypt_backends", lambda: [{}, MMBD_ENV])
    with pytest.raises(sources.UnsupportedDiscError,
                       match=r"no conversion table.*MakeMKV \(libmmbd\) could not open"):
        sources._open_disc("/dev/sr0")


@pytest.mark.parametrize("backends", [[{}], [{}, MMBD_ENV]])
def test_open_disc_accepts_bdplus_from_an_exported_libmmbd(
        monkeypatch: pytest.MonkeyPatch, backends: list[dict[str, str]]) -> None:
    # LIBBDPLUS_PATH=libmmbd exported by the user: the libaacs backend gets it
    # too, and MakeMKV 2.1.0 handles BD+ (#289)
    class Disc(FakeBluray):
        def __init__(self, path: str) -> None:
            super().__init__(decrypted=os.environ.get("LIBBDPLUS_PATH") == "libmmbd",
                             protection="AACS + BD+")

    monkeypatch.setattr(bluray_module, "Disc", Disc)
    monkeypatch.setattr(sources, "load_makemkv", lambda: None)
    monkeypatch.setattr(sources, "_decrypt_backends", lambda: backends)
    monkeypatch.setenv("LIBBDPLUS_PATH", "libmmbd")
    _, info, env = sources._open_disc("/dev/sr0")
    assert info.decrypted and env == {}
    assert os.environ["LIBBDPLUS_PATH"] == "libmmbd"         # restored


@pytest.mark.parametrize(("aacs_error", "expected", "unexpected"), [
    # AACS errors -1 (AACS files unreadable), -6 (drive/MMC open failed) and
    # -7 (drive/MMC command failed): drive or media problems, not a missing key
    # -> no KEYDB/MakeMKV hint
    (-1, "cannot read the disc", "KEYDB"),
    (-6, "cannot read the disc", "KEYDB"),
    (-7, "cannot read the disc", "KEYDB"),
    # any other AACS error: an actual key/decryption failure -> keep the hint
    (-3, r"cannot decrypt .*KEYDB\.cfg.*MakeMKV", "cannot read the disc"),
])
def test_open_disc_distinguishes_read_errors_from_missing_keys(
        monkeypatch: pytest.MonkeyPatch, aacs_error: int, expected: str, unexpected: str) -> None:
    class Disc(FakeBluray):
        def __init__(self, path: str) -> None:
            super().__init__(decrypted=False, aacs_error=aacs_error)

    def one_backend() -> list[dict[str, str]]:
        return [{}]

    monkeypatch.setattr(bluray_module, "Disc", Disc)
    monkeypatch.setattr(sources, "_decrypt_backends", one_backend)
    with pytest.raises(OSError, match=expected) as excinfo:
        sources._open_disc("/dev/sr0")
    assert unexpected not in str(excinfo.value)
    assert str(excinfo.value).count("/dev/sr0") == 0           # the caller adds the path once


# --- DVD -----------------------------------------------------------------------

def dvd_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
               langs: list[str] | None = None) -> DvdSource:
    folder = tmp_path / "BTTF"
    folder.mkdir()
    monkeypatch.setattr(dvd, "Dvd", FakeDvd)
    return DvdSource(str(folder), langs)


def test_dvd_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    s = dvd_source(monkeypatch, tmp_path)
    assert s.title.number == 2
    assert (s.name, s.category, s.two_d, s.quality_key) == \
        ("Back To The Future", "DVD", True, "dvd")
    assert s.duration == pytest.approx(6000.0)
    assert (s.frame_size, s.frame_rate) == ("1024x576", "25")
    assert s.pre_filter == "bwdif=deint=interlaced"
    assert s.post_filter == "scale=1024:576,setsar=1"
    # commentary left out; one normal subtitle track per language
    assert (s.audio_pids, s.audio_langs) == ([0x80, 0x81], ["ita", "eng"])
    assert [(t.stream, t.lang) for t in s.subs] == [(0x20, "ita"), (0x22, "eng")]
    assert [v.label for v in s.variants()] == ["ITA", "ENG"]
    assert s.audio_map() == ["-map", "0:i:0x80", "-metadata:s:a:0", "language=ita",
                             "-map", "0:i:0x81", "-metadata:s:a:1", "language=eng"]
    assert s.audio_input(0) == []


def test_dvd_css_without_libdvdcss(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(FakeDvd, "scrambled", True)
    with pytest.raises(OSError, match=r"encrypted \(CSS\) and libdvdcss is missing"):
        dvd_source(monkeypatch, tmp_path)


@pytest.mark.parametrize(("dvdcss", "expected"), [
    (True, "DVD, read through libdvdcss (for CSS)"), (False, "DVD not encrypted")])
def test_dvd_protection_logged(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                               caplog: pytest.LogCaptureFixture, dvdcss: bool,
                               expected: str) -> None:
    monkeypatch.setattr(dvd, "has_dvdcss", lambda: dvdcss)
    caplog.set_level(logging.INFO, logger="bd3d_fs")
    dvd_source(monkeypatch, tmp_path)
    assert expected in caplog.text


def test_scrambled() -> None:
    assert not dvd.scrambled(pack() * 4)
    assert dvd.scrambled(pack() + pack(0b01))
    assert not dvd.scrambled(b"\xff" * 2048)            # not a pack at all


def test_temp_files_share_one_folder_removed_at_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    at_exit: list[tuple[object, ...]] = []
    monkeypatch.setattr(sources.atexit, "register", lambda *args: at_exit.append(args))  # pyright: ignore[reportUnknownArgumentType, reportUnknownLambdaType]
    first, second = sources._temp_file("audio.ts"), sources._temp_file("audio.ts")
    folder = Path(first).parent
    assert first != second and Path(second).parent == folder
    assert at_exit == [(shutil.rmtree, str(folder), True)]


def test_dvd_commands(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    s = dvd_source(monkeypatch, tmp_path, ["eng"])
    s.sub = s.subs[1]
    cmd = s.video_command(61.5)
    assert cmd[1].endswith("dvd_reader.py")
    assert cmd[2:] == [str(tmp_path / "BTTF"), "--title", "2", "--start", "61.502",
                       "--audio", "0x81", "--sub", "0x22"]
    args = s.sub_decoder_args()
    assert args[0] == "-ifo_palette" and "-canvas_size" not in args
    ifo = Path(args[1]).read_bytes()
    # the main title's palette goes into the first PGC, where ffmpeg reads it
    pgci = int.from_bytes(ifo[0xCC:0xD0], "big") * 2048
    first = pgci + int.from_bytes(ifo[pgci + 12:pgci + 16], "big")
    assert ifo[first + 0xA4:first + 0xA4 + 64] == s.title.palette_raw
    s.forced_only = True
    assert s.sub_decoder_args()[-2:] == ["-forced_subs_only", "1"]


def test_open_disc_falls_back_to_dvd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def no_bluray(path: str) -> None:
        raise OSError("not a Blu-ray")

    monkeypatch.setattr(sources, "_open_disc", no_bluray)
    monkeypatch.setattr(dvd, "Dvd", FakeDvd)
    (tmp_path / "BTTF").mkdir()
    found = open_disc(str(tmp_path / "BTTF"))
    assert len(found) == 1 and isinstance(found[0], DvdSource)

    def no_dvd(path: str) -> None:
        raise OSError("not a DVD")

    monkeypatch.setattr(dvd, "Dvd", no_dvd)
    with pytest.raises(OSError, match="not a Blu-ray"):
        open_disc(str(tmp_path / "BTTF"))


def test_open_disc_shows_the_error_of_a_recognised_dvd(monkeypatch: pytest.MonkeyPatch,
                                                       tmp_path: Path) -> None:
    """A disc the DVD reader recognised (opened, VIDEO_TS.IFO read) that fails later
    (CSS without libdvdcss) shows its own error, not the Blu-ray one (#188)."""
    def no_bluray(path: str) -> None:
        raise OSError("not a Blu-ray")

    monkeypatch.setattr(sources, "_open_disc", no_bluray)
    monkeypatch.setattr(dvd, "Dvd", FakeDvd)
    monkeypatch.setattr(FakeDvd, "scrambled", True)
    (tmp_path / "BTTF").mkdir()
    with pytest.raises(OSError, match=r"encrypted \(CSS\)"):
        open_disc(str(tmp_path / "BTTF"))


def test_dvd_error_keeps_the_file_name(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A recognised DVD whose file goes missing: DvdError, errno and file name kept."""
    class NoVobs(FakeDvd):
        @override
        def title_vobs(self, vts: int) -> FakeVobs:
            raise FileNotFoundError(2, "No such file", "/x/VTS_02_1.VOB")

    monkeypatch.setattr(dvd, "Dvd", NoVobs)
    (tmp_path / "BTTF").mkdir()
    with pytest.raises(sources.DvdError, match=r"VTS_02_1\.VOB") as err:
        DvdSource.all_on(str(tmp_path / "BTTF"))
    assert err.value.errno == 2 and err.value.filename == "/x/VTS_02_1.VOB"


@pytest.mark.parametrize(("has_dvdcss", "message"), [
    (False, r"cannot open the DVD: libdvdcss is missing"),
    (True, r"cannot open the DVD"),
])
def test_open_disc_shows_a_dvd_error_when_video_ts_is_there_but_dvdopen_fails(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, has_dvdcss: bool, message: str) -> None:
    """VIDEO_TS/VIDEO_TS.IFO on the disc, but libdvdread cannot open it (on Windows
    a drive without libdvdcss: "Permission denied"): the DVD's error, not the
    Blu-ray one (#188)."""
    def no_bluray(path: str) -> None:
        raise OSError("cannot open Blu-ray: x")

    def cannot_open(path: str) -> None:
        raise dvd.DvdOpenError(f"cannot open DVD: {path}")

    monkeypatch.setattr(sources, "_open_disc", no_bluray)
    monkeypatch.setattr(dvd, "Dvd", cannot_open)
    monkeypatch.setattr(dvd, "has_dvdcss", lambda: has_dvdcss)
    (tmp_path / "SEME" / "VIDEO_TS").mkdir(parents=True)
    (tmp_path / "SEME" / "VIDEO_TS" / "VIDEO_TS.IFO").write_bytes(b"")
    with pytest.raises(sources.DvdError, match=message) as err:
        open_disc(str(tmp_path / "SEME"))
    assert "Blu-ray" not in str(err.value)
    assert ("libdvdcss is missing" in str(err.value)) is not has_dvdcss


def test_open_disc_keeps_a_library_error_on_a_video_ts_folder(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """libdvdread itself missing is not "cannot open the DVD": the error stays
    the one open_disc() showed before (review of #188's follow-up)."""
    bd_error = OSError("cannot open Blu-ray: x")

    def no_bluray(path: str) -> None:
        raise bd_error

    def no_library(path: str) -> None:
        raise OSError("libdvdread not found")

    monkeypatch.setattr(sources, "_open_disc", no_bluray)
    monkeypatch.setattr(dvd, "Dvd", no_library)
    (tmp_path / "SEME" / "VIDEO_TS").mkdir(parents=True)
    (tmp_path / "SEME" / "VIDEO_TS" / "VIDEO_TS.IFO").write_bytes(b"")
    with pytest.raises(OSError, match="cannot open Blu-ray") as err:
        open_disc(str(tmp_path / "SEME"))
    assert err.value is bd_error


@pytest.mark.parametrize(("path", "root"), [
    ("E:", "E:/"), ("e:", "e:/"), ("E:\\", "E:\\"),
    ("/dev/sr0", "/dev/sr0"), ("/x/SEME", "/x/SEME"),
])
def test_disc_root_reads_a_bare_drive_letter_as_its_root(path: str, root: str) -> None:
    """"E:" alone is the drive's current folder on Windows, not its root."""
    assert sources.disc_root(path) == root


@pytest.mark.parametrize("dvd_failure", ["open", "ifo"])
def test_open_disc_shows_the_bluray_error_when_no_dvd_is_recognised(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, dvd_failure: str) -> None:
    """DVDOpen fails, or VIDEO_TS.IFO cannot be read: the Blu-ray error, unchanged (#188)."""
    bd_error = OSError("cannot decrypt the Blu-ray (AACS)")

    def no_bluray(path: str) -> None:
        raise bd_error

    class NoIfo(FakeDvd):
        def ifo(self, vts: int) -> bytes:
            raise OSError("cannot read VIDEO_TS.IFO")

    def cannot_open(path: str) -> None:
        raise OSError("cannot open DVD")

    monkeypatch.setattr(sources, "_open_disc", no_bluray)
    monkeypatch.setattr(dvd, "Dvd", cannot_open if dvd_failure == "open" else NoIfo)
    (tmp_path / "BTTF").mkdir()
    with pytest.raises(OSError, match=r"cannot decrypt the Blu-ray \(AACS\)") as err:
        open_disc(str(tmp_path / "BTTF"))
    assert err.value is bd_error


# --- --dump-structure ----------------------------------------------------------

# keyframes at irregular times (an open GOP here, a scene cut there), as on real
# discs: the dump must keep them exact, not rounded to a regular grid
IRREGULAR_EPS = [((k * 90_000 + (k % 7) * 9_000 + (k % 3) * 1_311) & ~0xFF, k * 1000)
                 for k in range(3000)]
# what must never reach a dump: the source's path, the decryption backend, the
# payload of the streams, the commands that read them
PRIVATE_DIR = "Private Rips of Someone"
STREAM_PAYLOAD = b"PROTECTED-AV-PAYLOAD"


class RecordingBluray(FakeBluray):
    """FakeBluray with irregular keyframes, recording every file read; its
    streams hold a marker the dump must never contain."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: list[str] = []

    @override
    def read_file(self, path: str) -> bytes:
        self.reads.append(path)
        if path.startswith("BDMV/STREAM/"):
            return STREAM_PAYLOAD
        if path.startswith("BDMV/CLIPINF/"):
            dep = path.rsplit("/", 1)[1][:5] in ("00132", "00134")
            return clpi(3_000_000, IRREGULAR_EPS, extents=list(range(0, 3_000_000, 50_000)),
                        pid=0x1012 if dep else 0x1011)
        return super().read_file(path)


def dumped_bluray(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, disc: FakeBluray
                  ) -> tuple[str, str]:
    """(the folder the disc is read from, its dump), decrypted by libmmbd."""
    folder = tmp_path / PRIVATE_DIR
    folder.mkdir()
    monkeypatch.setattr(sources, "_open_disc", opener(
        disc, {"LIBAACS_PATH": "libmmbd", "LIBBDPLUS_PATH": "libmmbd"}))
    return str(folder), sources.dump_structure(str(folder))


def test_dump_structure_bluray(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    disc = RecordingBluray()
    _, text = dumped_bluray(monkeypatch, tmp_path, disc)
    data = json.loads(text)
    assert disc.closed
    assert {k: data[k] for k in ("format", "kind", "name", "volume_id", "has_3d")} == {
        "format": 1, "kind": "bluray", "name": "Tron: Legacy - Blu-ray",
        "volume_id": "TRON_LEGACY_3D", "has_3d": True}
    # every title in libbluray's order, before any choice (00080 is not the movie)
    assert [(t["playlist"], t["duration"]) for t in data["titles"]] == \
        [("00080", 7300.0), ("00070", 7200.0)]
    first = data["titles"][1]["items"][0]
    assert (first["clip"], first["dep_clip"], first["in_time"], first["out_time"]) == \
        ("00131", "00132", 45_000, 45_000 * 3601)
    assert [(a["pid"], a["codec"], a["lang"]) for a in first["audio"]] == [
        (0x1100, "truehd", "eng"), (0x1101, "dts-hd ma", "eng"), (0x1102, "dts", "ita"),
        (0x1103, "ac3", "deu")]
    assert [(s["stream"], s["lang"]) for s in first["subs"]] == \
        [(0x1200, "ita"), (0x1201, "eng"), (0x1202, "ita")]
    assert data["titles"][0]["items"][0]["dep_clip"] == ""
    # each clip once, the MVC ones with the dependent view's EP_map
    assert {c: data["clips"][c]["video_pid"] for c in data["clips"]} == {
        "00200": 0x1011, "00131": 0x1011, "00132": 0x1012, "00133": 0x1011, "00134": 0x1012}
    clip = data["clips"]["00131"]
    assert clip["ep_pts"] == [p for p, _ in IRREGULAR_EPS]
    assert clip["ep_spn"] == [s for _, s in IRREGULAR_EPS]
    assert clip["extent_start"] == list(range(0, 3_000_000, 50_000))
    assert clip["num_packets"] == 3_000_000
    # the navigation files only: never a stream
    assert all(r.startswith(("BDMV/PLAYLIST/", "BDMV/CLIPINF/")) for r in disc.reads)
    # a long EP_map is one line of the file, a title's fields one line each
    assert len(text.splitlines()) < 300


@pytest.mark.parametrize("three_d", [True, False])
def test_dump_structure_bluray_replays_keyframes(monkeypatch: pytest.MonkeyPatch,
                                                 tmp_path: Path, three_d: bool) -> None:
    """The dump holds what keyframe_at_or_before() needs: seeks computed from it
    alone land on the same keyframes as the source on the disc, 3D and 2D."""
    disc = RecordingBluray()
    disc.three_d = three_d
    folder, text = dumped_bluray(monkeypatch, tmp_path, disc)
    data = json.loads(text)
    s = BlurayDiscSource(folder)
    title = next(t for t in data["titles"] if t["playlist"] == s.playlist)
    items = [PlayItem(i["clip"], i["in_time"], i["out_time"], i["dep_clip"])
             for i in title["items"]]

    def clip(c: str) -> Clip:
        d = data["clips"][c]
        return Clip(d["num_packets"], d["ep_pts"], d["ep_spn"], d["extent_start"])

    starts = list(itertools.accumulate([0.0] + [it.duration for it in items[:-1]]))
    for t in (0.0, 1.0, 101.5, 1234.567, 3599.99, 3600.5, 3605.0, 7000.0):
        i = max(n for n, start in enumerate(starts) if start <= t)
        item, rel = items[i], t - starts[i]
        sp = m2ts_seek(item, clip(item.clip), rel) if s.two_d else \
            ssif_seek(item, clip(item.clip), clip(item.dep_clip), rel)
        assert starts[i] + max(0.0, sp.time) == s.keyframe_at_or_before(t)


def test_dump_structure_bluray_keeps_no_key_path_or_payload(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    folder, text = dumped_bluray(monkeypatch, tmp_path, RecordingBluray())
    for leak in (folder, PRIVATE_DIR, str(tmp_path), "libmmbd", "LIBAACS", "LIBBDPLUS", "AACS",
                 "decrypt", STREAM_PAYLOAD.decode(), "disc_reader", "python", "--playlist",
                 "m2ts", "ssif"):
        assert leak not in text, leak


def test_dump_structure_bluray_records_unreadable_files(monkeypatch: pytest.MonkeyPatch,
                                                        tmp_path: Path) -> None:
    """A broken playlist or clip is recorded as such, as the program skips it."""
    disc = RecordingBluray()
    normal = disc.read_file

    def read(path: str) -> bytes:
        if path in ("BDMV/PLAYLIST/00080.mpls", "BDMV/CLIPINF/00134.clpi"):
            raise OSError(f"cannot open {path} on the disc")
        return normal(path)

    monkeypatch.setattr(disc, "read_file", read)
    data = json.loads(dumped_bluray(monkeypatch, tmp_path, disc)[1])
    assert data["titles"][0] == {"playlist": "00080", "duration": 7300.0, "error": "OSError"}
    assert data["clips"]["00134"] == {"video_pid": 0x1012, "error": "OSError"}
    assert "00200" not in data["clips"]
    assert "ep_pts" in data["clips"]["00133"]


class NavVobs:
    """Title VOBs whose VOBU starts are navigation packs; records what is read
    and fills every other sector with stream payload."""

    def __init__(self, navs: dict[int, bytes]) -> None:
        self.navs, self.reads = navs, list[tuple[int, int]]()

    def read(self, sector: int, count: int) -> bytes:
        self.reads.append((sector, count))
        if sector in self.navs and count == 1:
            return self.navs[sector]
        if sector == 50_000:                         # a damaged spot
            return b""
        return b"".join(self.navs.get(s, STREAM_PAYLOAD.ljust(2048, b"\0"))
                        for s in range(sector, sector + count))

    def close(self) -> None:
        pass


# VTS 2 (the movie): VOBUs at 0, 50 000 (unreadable), 100 000 and 150 000;
# irregular times within each VOB cell, its PTS restarting at the second VOB
MOVIE_NAVS = {0: nav_pack(1, 1, 0.0, 90_000), 100_000: nav_pack(2, 1, 0.48, 7_000_000),
              150_000: nav_pack(2, 1, 1500.04, 7_000_000 + 135_003_600)}


class NavDvd(FakeDvd):
    vobs: ClassVar[dict[int, NavVobs]] = {}

    def __init__(self, path: str = "") -> None:
        super().__init__(path)
        self.movie = vts_ifo(
            [DvdCell(3000.0, 0, 99_999, 1, 1), DvdCell(3000.0, 100_000, 199_999, 2, 1)],
            [DvdAudioAttr(0, "it", 1, 0), DvdAudioAttr(0, "en", 3, 1)],
            [DvdSubAttr("it", 1, wide=0), DvdSubAttr("en", 9, wide=1)],
            palette=[(235, 128, 128)] * 16, pgcn=2, vobus=[0, 50_000, 100_000, 150_000])

    @override
    def title_vobs(self, vts: int) -> "NavVobs":  # type: ignore[override]
        return NavDvd.vobs.setdefault(vts, NavVobs(MOVIE_NAVS if vts == 2 else {}))


def dumped_dvd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[str, str]:
    """(the folder the DVD is read from, its dump), after Blu-ray failed on it."""
    def no_bluray(path: str) -> None:
        raise OSError("cannot open Blu-ray")

    folder = tmp_path / PRIVATE_DIR
    folder.mkdir()
    monkeypatch.setattr(sources, "_open_disc", no_bluray)
    monkeypatch.setattr(dvd, "Dvd", NavDvd)
    monkeypatch.setattr(NavDvd, "vobs", {})
    return str(folder), sources.dump_structure(str(folder))


def test_dump_structure_dvd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    data = json.loads(dumped_dvd(monkeypatch, tmp_path)[1])
    assert (data["format"], data["kind"], data["volume_id"]) == (1, "dvd", "BACK_TO_THE_FUTURE")
    # both titles, the trailer too: main_titles() has not chosen yet
    assert [(t["number"], t["vts"], t["ttn"], t["duration"]) for t in data["titles"]] == \
        [(1, 1, 1, 90.0), (2, 2, 1, 6000.0)]
    movie = data["titles"][1]
    assert (movie["frame_size"], movie["frame_rate"]) == ("1024x576", "25")
    assert movie["cells"] == [
        {"start": 0.0, "duration": 3000.0, "first": 0, "last": 99_999, "vob_id": 1, "cell_id": 1},
        {"start": 3000.0, "duration": 3000.0, "first": 100_000, "last": 199_999, "vob_id": 2,
         "cell_id": 1}]
    assert movie["audio"] == [
        {"stream": 0x80, "codec": "ac3", "lang": "ita", "commentary": False},
        {"stream": 0x81, "codec": "ac3", "lang": "eng", "commentary": True}]
    assert movie["subs"] == [{"stream": 0x20, "lang": "ita", "kind": "normal"},
                             {"stream": 0x21, "lang": "eng", "kind": "forced"}]
    sets = data["title_sets"]
    assert sets["1"] == {"vobus": [], "navs": {"vob_id": [], "cell_id": [], "cell_time": [],
                                               "pts": []}}
    assert sets["2"]["vobus"] == [0, 50_000, 100_000, 150_000]
    navs = sets["2"]["navs"]
    assert navs["vob_id"] == [1, None, 2, 2]
    assert navs["cell_id"] == [1, None, 1, 1]
    assert navs["pts"] == [90_000, None, 7_000_000, 7_000_000 + 135_003_600]
    # the times exactly as the navigation pack gives them
    assert navs["cell_time"] == [0.0, None, 0.48, dvd.parse_nav(MOVIE_NAVS[150_000]).cell_time]  # type: ignore[union-attr]
    # one sector at each VOBU start, nothing else
    assert sorted(NavDvd.vobs[2].reads) == [(0, 1), (50_000, 1), (100_000, 1), (150_000, 1)]


def test_dump_structure_dvd_replays_keyframes(monkeypatch: pytest.MonkeyPatch,
                                              tmp_path: Path) -> None:
    """The dump holds what DvdSource's seek needs: a title rebuilt from it, with
    navigation packs rebuilt from it, seeks to the same VOBUs as the disc."""
    folder, text = dumped_dvd(monkeypatch, tmp_path)
    data = json.loads(text)
    movie = data["titles"][1]
    title = dvd.DvdTitle(movie["number"], movie["vts"], movie["duration"],
                         cells=[dvd.Cell(**c) for c in movie["cells"]],
                         vobus=data["title_sets"]["2"]["vobus"])
    n = data["title_sets"]["2"]["navs"]
    rebuilt = NavVobs({s: nav_pack(v, c, t, p) for s, v, c, t, p in zip(
        title.vobus, n["vob_id"], n["cell_id"], n["cell_time"], n["pts"], strict=True)
        if v is not None})
    s = DvdSource(folder)
    assert s.title.number == title.number
    for t in (0.0, 10.0, 2999.0, 3000.2, 3000.5, 4600.0, 5999.0):
        assert dvd.seek(rebuilt, title, t) == dvd.seek(NavDvd.vobs[2], s.title, t)
        assert dvd.seek(rebuilt, title, t).time == s.keyframe_at_or_before(t)


def test_dump_structure_dvd_keeps_no_path_payload_or_palette(monkeypatch: pytest.MonkeyPatch,
                                                             tmp_path: Path) -> None:
    folder, text = dumped_dvd(monkeypatch, tmp_path)
    for leak in (folder, PRIVATE_DIR, str(tmp_path), STREAM_PAYLOAD.decode(), "palette",
                 "dvd_reader", "python", "--title", "ifo"):
        assert leak not in text, leak


def test_dump_structure_neither_bluray_nor_dvd(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_bluray(path: str) -> None:
        raise OSError("cannot open Blu-ray: x")

    def no_dvd(path: str) -> None:
        raise OSError("cannot open DVD: x")

    monkeypatch.setattr(sources, "_open_disc", no_bluray)
    monkeypatch.setattr(dvd, "Dvd", no_dvd)
    with pytest.raises(OSError, match="cannot open Blu-ray"):
        sources.dump_structure("x")


# --- MKV ---------------------------------------------------------------------

def mkv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        langs: list[str] | None = None) -> MkvSource:
    path = tmp_path / "Tron 3D.mkv"
    path.write_text("")
    monkeypatch.setattr(sources, "ffprobe_json", mkv_probe)
    return MkvSource(str(path), langs)


def test_mkv_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    s = mkv(monkeypatch, tmp_path)
    assert (s.name, s.duration) == ("Tron 3D", 7512.3)
    assert (s.audio_indexes, s.audio_langs) == ([1, 3], ["ita", "eng"])
    assert s.audio_desc == "#1 ita dts, #3 eng truehd"
    assert [(t.stream, t.lang) for t in s.subs] == [(4, "ita"), (6, "fra")]
    assert [(v.label, v.audio_indexes, v.audio_desc) for v in s.variants()] == [
        ("ITA", [1], "#1 ita dts"), ("ENG", [3], "#3 eng truehd")]
    assert s.audio_map() == ["-map", "1:1", "-map", "1:3"]
    s.sub = s.subs[0]
    assert s.sub_ref(1) == "1:4"
    assert mkv(monkeypatch, tmp_path, ["fra", "eng"]).audio_indexes == [3]
    assert mkv(monkeypatch, tmp_path, ["jpn"]).audio_indexes == [1]


def test_mkv_commands(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    s = mkv(monkeypatch, tmp_path)
    assert s.video_command(0) == ["ffmpeg", "-nostdin", "-v", "error", "-i", s.path,
                                  "-map", "0:v:0", "-c", "copy", "-bsf:v", "h264_mp4toannexb",
                                  "-f", "h264", "-"]
    # K + 0.2 lands on keyframe K (ffmpeg moves DTS seeks back by 3/23 s)
    cmd = s.video_command(42.125)
    i = cmd.index("-ss")
    assert cmd[i:i + 2] == ["-ss", "42.325"]
    assert s.audio_input(42.125) == ["-ss", "42.125", "-i", s.path]
    assert s.keyframe_at_or_before(42.5) == 42.125
    assert s.keyframe_at_or_before(0) == 0.0


def test_discover(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "b" / "3D.mkv").write_text("")
    (tmp_path / "a" / "2D.mkv").write_text("")
    (tmp_path / "a" / "notes.txt").write_text("")
    monkeypatch.setattr(sources, "ffprobe_json", mkv_probe)
    def has_mvc(path: str) -> bool:
        return path.endswith("3D.mkv")

    monkeypatch.setattr(MkvSource, "has_mvc", staticmethod(has_mvc))
    found = discover([str(tmp_path / "a")])
    assert [s.name for s in found] == ["3D"]
    with pytest.raises(SystemExit):
        discover([str(tmp_path / "missing")])


@pytest.mark.parametrize("prefixed", [False, True])
def test_discover_logs_the_failed_candidate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                            caplog: pytest.LogCaptureFixture,
                                            prefixed: bool) -> None:
    iso = tmp_path / "broken.iso"
    iso.write_text("")

    def fails(path: str, audio_langs: list[str] | None = None, *,
             lookup_enabled: bool = False) -> list[sources.Source]:
        # pathless (AACS) and path-bearing ("no title found", CSS) errors alike
        prefix = f"{path}: " if prefixed else ""
        raise OSError(prefix + "cannot read the disc (AACS error -1): drive or media problem")

    monkeypatch.setattr(sources, "open_disc", fails)
    with caplog.at_level(logging.INFO, logger=sources.log.name):
        assert discover([str(tmp_path)]) == []
    assert f"{iso}: skipped: cannot read the disc" in caplog.text   # the path, exactly once
    assert caplog.text.count(str(iso)) == 1


class UnlabeledDvd(NavDvd):
    """NavDvd with no volume label."""

    @override
    def volume_id(self) -> str:
        return ""


class UnlabeledTwoLanguages(FakeDvd):
    """FakeDvd (ita and eng, subtitles) with no volume label: another disc."""

    @override
    def volume_id(self) -> str:
        return ""


class UnlabeledSeries(FakeDvd):
    """Two 25-minute episodes, in VTS 1 and 2, and no volume label."""

    @override
    def ifo(self, vts: int) -> bytes:
        if vts == 0:
            return vmg_ifo([(1, 1), (2, 1)])
        first = (vts - 1) * 10_000
        return vts_ifo([DvdCell(1500.0, first, first + 9_999)], [DvdAudioAttr(0, "en")], [])

    @override
    def volume_id(self) -> str:
        return ""


def fingerprint(disc: dvd.IfoReader) -> str:
    return sources._dvd_fingerprint(*sources._dvd_titles(disc))


def library_paths(source_paths: list[str], tmp_path: Path) -> list[str]:
    tree = Tree()
    lib = Library(tree, "x264", str(tmp_path / "log"), "per-language", False, [])
    for p in source_paths:
        for s in DvdSource.all_on(p):
            lib.add(s)
    paths = sorted(f.path for f in tree.files())
    for f in tree.files():
        f.close()
    return paths


def test_dvd_fingerprint_is_its_navigation(monkeypatch: pytest.MonkeyPatch,
                                           tmp_path: Path) -> None:
    """Exactly what the fingerprint is made of: the dump's titles and the VOBU
    map of each title set (not the navigation packs, nor the label), as canonical
    JSON: a replay recomputes it from the dump, however the dump is formatted."""
    data = json.loads(dumped_dvd(monkeypatch, tmp_path)[1])
    vobus = {vts: s["vobus"] for vts, s in data["title_sets"].items()}
    for text in (json.dumps(data), json.dumps(data, indent=4, sort_keys=True)):
        again = json.loads(text)
        canonical = json.dumps({"titles": again["titles"], "vobus": vobus},
                               sort_keys=True, separators=(",", ":"))
        assert hashlib.sha256(canonical.encode()).hexdigest()[:12] == data["fingerprint"]
    assert re.fullmatch(r"[0-9a-f]{12}", data["fingerprint"])
    assert data["fingerprint"] == fingerprint(NavDvd())          # the same, live
    # other navigation, another fingerprint: one cell ends a sector earlier
    other = NavDvd()
    other.movie = vts_ifo(
        [DvdCell(3000.0, 0, 99_998, 1, 1), DvdCell(3000.0, 100_000, 199_999, 2, 1)],
        [DvdAudioAttr(0, "it", 1, 0), DvdAudioAttr(0, "en", 3, 1)],
        [DvdSubAttr("it", 1, wide=0), DvdSubAttr("en", 9, wide=1)],
        palette=[(235, 128, 128)] * 16, pgcn=2, vobus=[0, 50_000, 100_000, 150_000])
    assert fingerprint(other) != data["fingerprint"]
    # the label is not part of it: it only names discs that have none
    assert fingerprint(UnlabeledDvd()) == data["fingerprint"]


def test_dvd_without_label_is_named_after_the_disc_alone(monkeypatch: pytest.MonkeyPatch,
                                                         tmp_path: Path) -> None:
    """The same unlabeled DVD read from two differently named places: the same
    dump, without either name, and the same name in the library, the one the
    dump's fingerprint gives."""
    no_bluray = Mock(side_effect=OSError("cannot open Blu-ray"))
    monkeypatch.setattr(sources, "_open_disc", no_bluray)
    monkeypatch.setattr(dvd, "Dvd", UnlabeledDvd)
    places = [tmp_path / "Holiday Rips 2019", tmp_path / "bttf-copy"]
    dumps: list[str] = []
    for place in places:
        place.mkdir()
        monkeypatch.setattr(NavDvd, "vobs", {})
        dumps.append(sources.dump_structure(str(place)))
    assert no_bluray.call_count == 2
    assert dumps[0] == dumps[1]
    data = json.loads(dumps[0])
    assert data["volume_id"] == ""
    assert not any(p.name in dumps[0] for p in places)

    monkeypatch.setattr(NavDvd, "vobs", {})
    first, second = (DvdSource(str(p)) for p in places)
    name = f"DVD-{data['fingerprint']}"
    assert first.name == second.name == name
    assert first.fallback_name and second.fallback_name
    # naming it read the IFO files only: the one VOB read is the CSS check
    assert NavDvd.vobs[2].reads == [(0, 16), (0, 16)]
    for t in (0.0, 2999.0, 3000.5, 4600.0):
        assert first.keyframe_at_or_before(t) == second.keyframe_at_or_before(t)
    paths = [library_paths([str(p)], tmp_path) for p in places]
    assert paths[0] == paths[1] == [f"DVD/{name}.ts"]     # one language: no prefix


def test_dvd_with_label_is_named_as_before(monkeypatch: pytest.MonkeyPatch,
                                           tmp_path: Path) -> None:
    # no fingerprint work for a disc that names itself
    monkeypatch.setattr(sources, "_dvd_titles", Mock(side_effect=AssertionError("fingerprint")))
    s = dvd_source(monkeypatch, tmp_path)
    assert (s.name, s.fallback_name) == ("Back To The Future", False)


def test_dvd_series_without_label(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(dvd, "Dvd", UnlabeledSeries)
    place = tmp_path / "My Series Folder"
    place.mkdir()
    disc = f"DVD-{fingerprint(UnlabeledSeries())}"
    # one name for the disc, numbered like Blu-ray episodes (#80, #127)
    assert [s.name for s in DvdSource.all_on(str(place))] == [f"E01 - {disc}", f"E02 - {disc}"]
    assert library_paths([str(place)], tmp_path) == [f"DVD/E01 - {disc}.ts",
                                                     f"DVD/E02 - {disc}.ts"]


def disc_files(name: str) -> list[str]:
    """UnlabeledTwoLanguages' files in a Library with Light/ and English subtitles."""
    return sorted(f"DVD/{d}{v}" for d in ("", "Light/") for v in (
        f"ENG - {name}.ts", f"ENGsubENG - {name}.ts", f"ITA - {name}.ts",
        f"ITAsubENG - {name}.ts"))


def files_of(tree: Tree, place: str) -> list[str]:
    """Paths of the files read from `place`, each checked to be found by its path."""
    paths = sorted(f.path for f in tree.files()
                   if isinstance(f, VirtualFile) and f.source.path == place)
    for p in paths:
        found = tree.lookup(p)
        assert isinstance(found, VirtualFile) and found.source.path == place, p
    return paths


def unlabeled_library(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                      discs: list[type[FakeDvd]]) -> tuple[Tree, Library, list[str]]:
    """A real Library with Light/ copies, and one folder per disc of `discs`."""
    places = [str(tmp_path / f"disc {n}") for n in range(len(discs))]
    kind = dict(zip(places, discs, strict=True))
    for p in places:
        Path(p).mkdir()

    def open_dvd(path: str) -> FakeDvd:
        return kind[path](path)

    monkeypatch.setattr(dvd, "Dvd", open_dvd)
    monkeypatch.setattr(NavDvd, "vobs", {})
    tree = Tree()
    return tree, Library(tree, "x264", str(tmp_path / "log"), "per-language", True, ["eng"]), places


@pytest.mark.parametrize("removed", [0, 1])
def test_unlabeled_dvds_in_one_library(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                       removed: int) -> None:
    """Two copies of one unlabeled DVD and a different one, in one library: the
    different one has its own name, the second copy is numbered; whichever copy
    goes, the others are still found under their names."""
    tree, lib, places = unlabeled_library(
        monkeypatch, tmp_path, [UnlabeledTwoLanguages, UnlabeledTwoLanguages, UnlabeledDvd])
    entries = [[e for s in DvdSource.all_on(p) for e in lib.add(s)] for p in places]
    copy_name, other = (f"DVD-{fingerprint(d())}" for d in (UnlabeledTwoLanguages, UnlabeledDvd))
    assert copy_name != other
    assert files_of(tree, places[0]) == disc_files(copy_name)
    assert files_of(tree, places[1]) == disc_files(f"{copy_name} (2)")
    assert files_of(tree, places[2]) == [f"DVD/{other}.ts", f"DVD/Light/{other}.ts"]
    assert len(tree.files()) == 18

    lib.remove(entries[removed])
    kept = 1 - removed
    assert files_of(tree, places[kept]) == disc_files(copy_name if kept == 0
                                                      else f"{copy_name} (2)")
    assert files_of(tree, places[2]) == [f"DVD/{other}.ts", f"DVD/Light/{other}.ts"]
    lib.remove(entries[kept])
    lib.remove(entries[2])
    assert tree.files() == []


def test_unlabeled_dvd_copies_count_up_and_reuse(monkeypatch: pytest.MonkeyPatch,
                                                 tmp_path: Path) -> None:
    tree, lib, places = unlabeled_library(monkeypatch, tmp_path, [UnlabeledTwoLanguages] * 4)
    name = f"DVD-{fingerprint(UnlabeledTwoLanguages())}"
    entries = [[e for s in DvdSource.all_on(p) for e in lib.add(s)] for p in places[:3]]
    assert [files_of(tree, p)[0] for p in places[:3]] == \
        [f"DVD/ENG - {name}.ts", f"DVD/ENG - {name} (2).ts", f"DVD/ENG - {name} (3).ts"]
    lib.remove(entries[0])
    # the others keep their names; a copy inserted now takes the free one
    entries.append([e for s in DvdSource.all_on(places[3]) for e in lib.add(s)])
    assert [files_of(tree, p)[0] for p in places[1:]] == \
        [f"DVD/ENG - {name} (2).ts", f"DVD/ENG - {name} (3).ts", f"DVD/ENG - {name}.ts"]
    for e in entries[1:]:
        lib.remove(e)
    assert tree.files() == []


def test_unlabeled_name_in_another_folder_is_no_collision(monkeypatch: pytest.MonkeyPatch,
                                                          tmp_path: Path) -> None:
    tree, lib, places = unlabeled_library(monkeypatch, tmp_path, [UnlabeledTwoLanguages] * 2)
    movie, extra = DvdSource(places[0]), DvdSource(places[1])
    extra.subfolder = "Extra"
    added = lib.add(movie) + lib.add(extra)
    assert f"DVD/Extra/ENG - {extra.name}.ts" in files_of(tree, places[1])
    lib.remove(added)


def test_names_a_disc_gives_itself_are_not_numbered(monkeypatch: pytest.MonkeyPatch,
                                                    tmp_path: Path) -> None:
    # only names the program made up are numbered (the maintainer's scope for #134)
    _, lib, places = unlabeled_library(monkeypatch, tmp_path, [FakeDvd, FakeDvd])
    first = DvdSource(places[0])
    added = lib.add(first)
    second = DvdSource(places[1])
    assert lib._unique(second) is second
    lib.remove(added)


def _roles_disc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, disc: MultiEpisodeBluray,
                roles: dict[str, Role], langs: list[str] | None = None
                ) -> list[BlurayDiscSource]:
    """all_on() with --lookup on `disc`, TheDiscDB answering `roles` (#69)."""
    iso = tmp_path / "disc.iso"
    iso.write_text("")

    def open_disc(path: str) -> tuple[MultiEpisodeBluray, DiscInfo, dict[str, str]]:
        return disc, disc.info(), {}

    def disc_roles(content_hash: str, playlists: list[str]) -> dict[str, Role]:
        return roles

    monkeypatch.setattr(sources, "_open_disc", open_disc)
    monkeypatch.setattr(sources.lookup, "disc_roles", disc_roles)
    return [s for s in BlurayDiscSource.all_on(str(iso), langs, lookup_enabled=True)
            if isinstance(s, BlurayDiscSource)]


def test_bluray_lookup_roles_override_offline_split(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#69: four titles alike (offline: four episodes). TheDiscDB says two are episodes,
    in the other order, one an extra, and knows nothing of the fourth: episodes follow
    its numbers, the extra goes to Extra/, the unknown title is left out."""
    disc = MultiEpisodeBluray({"00001": [_ep("00010")], "00002": [_ep("00020")],
                               "00003": [_ep("00030")], "00004": [_ep("00040")]})
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00001": Role("Episode", "Lawnmower Dog", 1, 2),
        "00002": Role("Episode", "Pilot", 1, 1),
        "00003": Role("Extra", "Animatic", None, None),
    })
    assert [(s.playlist, s.name, s.subfolder) for s in found] == [
        ("00002", "S01E01 - Rick and Morty - Pilot", ""),
        ("00001", "S01E02 - Rick and Morty - Lawnmower Dog", ""),
        ("00003", "Rick and Morty - Extra 1 - Animatic", "Extra")]


def test_bluray_lookup_roles_episode_numbers_on_a_later_disc(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#69: on disc 2 of a season the offline numbering starts again from 1 and the
    season is unsure; TheDiscDB's season and episode numbers are the real ones."""
    disc = _two_episode_disc("Rick and Morty Staffel 1 Disc 2 - Blu-ray", "RICK_AND_MORTY_S1_D2")
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00001": Role("Episode", "Rixty Minutes", 1, 8),
        "00002": Role("Episode", "Something Ricked This Way Comes", 1, 9),
    })
    assert [s.name for s in found] == [
        "S01E08 - Rick and Morty - Rixty Minutes",
        "S01E09 - Rick and Morty - Something Ricked This Way Comes"]


def test_bluray_lookup_main_movie(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#69: titles that look like episodes, but TheDiscDB says one is the main movie:
    one source, that playlist."""
    disc = _two_episode_disc("Some Movie - Blu-ray", "SOME_MOVIE")
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00002": Role("MainMovie", "Some Movie", None, None),
        "00001": Role("Extra", "Trailer", None, None)})
    assert [s.playlist for s in found] == ["00002"]


def test_bluray_lookup_main_movie_in_2d_on_a_3d_disc_is_not_taken(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#69: on a 3D disc a main movie TheDiscDB points at in 2D would lose the 3D:
    the offline choice (the 3D playlist) stays."""
    long = 45_000 * 7200
    disc = MultiEpisodeBluray(
        # 2D and 3D playlists of one movie share the base-view clip, as on real discs
        {"00100": [Item("00010", 0, long)], "00200": [Item("00010", 0, long)]},
        name="Mad Max - Blu-ray", volume_id="MAD_MAX_3D", dep_clips={"00200": ["00021"]})
    found = _roles_disc(monkeypatch, tmp_path, disc,
                        {"00100": Role("MainMovie", "Mad Max", None, None)})
    assert [(s.playlist, s.two_d) for s in found] == [("00200", False)]


def test_bluray_lookup_roles_several_seasons(monkeypatch: pytest.MonkeyPatch,
                                             tmp_path: Path) -> None:
    """#69: a box-set disc across two seasons: each episode keeps its own season."""
    disc = _two_episode_disc("Rick and Morty - Blu-ray", "RICK_AND_MORTY")
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00001": Role("Episode", "Ricksy Business", 1, 11),
        "00002": Role("Episode", "A Rickle in Time", 2, 1)})
    assert [s.name for s in found] == ["S01E11 - Rick and Morty - Ricksy Business",
                                       "S02E01 - Rick and Morty - A Rickle in Time"]


def test_bluray_lookup_roles_movie_and_episode(monkeypatch: pytest.MonkeyPatch,
                                               tmp_path: Path) -> None:
    """#69: a movie disc with a bonus episode: the movie is not lost, and any other
    catalogued kind (a trailer) goes to Extra/ with the extras."""
    disc = MultiEpisodeBluray({"00001": [_ep("00010")], "00002": [_ep("00020")],
                               "00003": [_ep("00030")]}, name="Show Movie - Blu-ray",
                              volume_id="SHOW_MOVIE")
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00001": Role("MainMovie", "Show: The Movie", None, None),
        "00002": Role("Episode", "Bonus Episode", 1, 1),
        "00003": Role("Trailer", "Trailer", None, None)})
    assert [(s.playlist, s.subfolder) for s in found] == \
        [("00001", ""), ("00002", ""), ("00003", "Extra")]


def test_bluray_lookup_roles_prefer_the_3d_episode(monkeypatch: pytest.MonkeyPatch,
                                                   tmp_path: Path) -> None:
    """#69: a 3D disc where TheDiscDB lists both the 2D and the 3D playlist of an
    episode: the 3D one is kept, whatever its playlist number."""
    disc = MultiEpisodeBluray({"00001": [_ep("00010")], "00101": [_ep("00010")]},
                              name="Show 3D - Blu-ray", volume_id="SHOW_3D",
                              dep_clips={"00101": ["00011"]})
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00001": Role("Episode", "Part One", 1, 1),
        "00101": Role("Episode", "Part One", 1, 1)})
    assert [(s.playlist, s.two_d) for s in found] == [("00101", False)]


def test_bluray_lookup_roles_without_numbers_keep_the_offline_choice(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#69: episodes catalogued with no episode number cannot be ordered nor told
    apart: the offline split and order stay, the titles are still appended."""
    disc = _two_episode_disc("Rick_and_Morty_Staffel1 - Blu-ray", "RICK_AND_MORTY_S1")
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00001": Role("Episode", "Pilot", None, None),
        "00002": Role("Episode", "Lawnmower Dog", None, None)})
    assert [s.name for s in found] == ["S01E01 - Rick and Morty - Pilot",
                                       "S01E02 - Rick and Morty - Lawnmower Dog"]


OFFLINE = ["S01E01 - Rick and Morty - Pilot", "S01E02 - Rick and Morty - Lawnmower Dog"]


@pytest.mark.parametrize("roles", [
    # a kind the releases disagree on (merged to None): nowhere to put that title
    {"00001": Role("Episode", "Pilot", 1, 1), "00002": Role(None, "Lawnmower Dog", 1, 2)},
    # episode 0 (a special): not an episode number the names can carry
    {"00001": Role("Episode", "Pilot", 1, 0), "00002": Role("Episode", "Lawnmower Dog", 1, 2)},
    # a season known for some episodes only
    {"00001": Role("Episode", "Pilot", 1, 1), "00002": Role("Episode", "Lawnmower Dog", None, 2)},
    # numberless episodes next to a main movie: not the movie alone
    {"00001": Role("Episode", "Pilot", None, None),
     "00002": Role("MainMovie", "Lawnmower Dog", None, None)},
], ids=["kind-clash", "episode-0", "season-partly", "movie-numberless-episodes"])
def test_bluray_lookup_roles_unclear_keep_the_offline_choice(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, roles: dict[str, Role]) -> None:
    """#69: roles are used only when they make a whole picture; otherwise the offline
    choice and order stay, with the titles TheDiscDB gives."""
    disc = _two_episode_disc("Rick_and_Morty_Staffel1 - Blu-ray", "RICK_AND_MORTY_S1")
    found = _roles_disc(monkeypatch, tmp_path, disc, roles)
    assert [s.playlist for s in found] == ["00001", "00002"]
    assert [s.name.split(" - ")[0] for s in found] == ["S01E01", "S01E02"]


def test_bluray_lookup_roles_two_main_movies_and_an_episode(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#69: two cuts both called the main movie, plus a bonus episode: no single movie
    to keep next to the episode, so the offline choice decides, and no title is lost."""
    disc = MultiEpisodeBluray({"00001": [Item("00010", 0, 45_000 * 7200)],
                               "00002": [Item("00020", 0, 45_000 * 7500)],
                               "00003": [_ep("00030")]}, name="Film - Blu-ray",
                              volume_id="FILM")
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00001": Role("MainMovie", "Film", None, None),
        "00002": Role("MainMovie", "Film (Extended)", None, None),
        "00003": Role("Episode", "Bonus", 1, 1)})
    offline = _roles_disc(monkeypatch, tmp_path, disc, {})
    assert [s.playlist for s in found] == [s.playlist for s in offline]


def test_bluray_lookup_roles_extras_once(monkeypatch: pytest.MonkeyPatch,
                                         tmp_path: Path) -> None:
    """#69: an extra catalogued in two playlists with the same opening clip (an audio
    card variant) is listed once, as offline."""
    disc = MultiEpisodeBluray({"00001": [_ep("00010")], "00002": [_ep("00020")],
                               "00021": [_ep("00020"), _card("00099")]})
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00001": Role("Episode", "Pilot", 1, 1),
        "00002": Role("Extra", "Featurette", None, None),
        "00021": Role("Extra", "Featurette", None, None)})
    assert [(s.playlist, s.subfolder) for s in found] == [("00001", ""), ("00002", "Extra")]


def test_bluray_lookup_roles_movie_audio_does_not_label_the_episodes(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#69: the language prefix rule (#80) is for a series' episodes: a dubbed movie next
    to an eng-only bonus episode does not make the episode "ENG - ..."."""
    dubbed = [Stream(0x1100, "ita", 0x81), Stream(0x1101, "eng", 0x81)]
    disc = MultiEpisodeBluray({"00001": [Item("00010", 0, 45_000 * 7200, audio=dubbed)],
                               "00002": [_ep("00020")]}, name="Film - Blu-ray",
                              volume_id="FILM")
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00001": Role("MainMovie", "Film", None, None),
        "00002": Role("Episode", "Bonus", 1, 1)})
    assert [[v.label for v in s.variants()] for s in found][1] == [""]


def test_bluray_lookup_roles_uniform_lang_label(monkeypatch: pytest.MonkeyPatch,
                                                tmp_path: Path) -> None:
    """#69/#191: the disc-wide language prefix (#80) applies to the episodes TheDiscDB
    chooses exactly as it does to the offline split (test_bluray_all_on_uniform_lang_label):
    one episode dubbed on its own still prefixes every episode, named with its online
    title."""
    ita_only = [Stream(0x1100, "ita", 0x81)]
    ita_and_eng = [Stream(0x1100, "ita", 0x81), Stream(0x1101, "eng", 0x81)]
    disc = MultiEpisodeBluray({
        "00001": [Item("00010", 0, 45_000 * 1200, audio=ita_only)],
        "00002": [Item("00020", 0, 45_000 * 1200, audio=ita_and_eng)],
    }, name="Show - Blu-ray", volume_id="SHOW")
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00001": Role("Episode", "Pilot", 1, 1),
        "00002": Role("Episode", "Second", 1, 2)})
    assert [s.name for s in found] == ["S01E01 - Show - Pilot", "S01E02 - Show - Second"]
    assert [[v.label for v in s.variants()] for s in found] == [["ITA"], ["ITA", "ENG"]]


def test_bluray_lookup_roles_light_and_label_through_library(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#69/#191: the files Library builds for a disc TheDiscDB catalogues keep their
    language prefix (#80), their subtitle variants' prefix (ITAsubENG) and their Light/
    copies, under the online names, exactly as for an uncatalogued disc
    (test_library_both_light_and_removal)."""
    ita_only = [Stream(0x1100, "ita", 0x81)]
    ita_and_eng = [Stream(0x1100, "ita", 0x81), Stream(0x1101, "eng", 0x81)]
    disc = MultiEpisodeBluray({
        "00001": [Item("00010", 0, 45_000 * 1200, audio=ita_only,
                       pgs=[Stream(0x1200, "eng", 0x90)])],
        "00002": [Item("00020", 0, 45_000 * 1200, audio=ita_and_eng,
                       pgs=[Stream(0x1200, "eng", 0x90)])],
    }, name="Show - Blu-ray", volume_id="SHOW")
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00001": Role("Episode", "Pilot", 1, 1),
        "00002": Role("Episode", "Second", 1, 2)})

    tree = Tree()
    lib = Library(tree, "x264", str(tmp_path / "log"), "per-language", True, ["eng"])
    for s in found:
        lib.add(s)
    paths = sorted(tree.path_of(e.inode) for e in tree.nodes.values() if e.inode != ROOT_ID)
    for f in tree.files():
        f.close()
    assert paths == sorted([
        "Blu-ray", "Blu-ray/Light",
        "Blu-ray/ITA - S01E01 - Show - Pilot.ts", "Blu-ray/Light/ITA - S01E01 - Show - Pilot.ts",
        "Blu-ray/ITA - S01E02 - Show - Second.ts",
        "Blu-ray/ENG - S01E02 - Show - Second.ts",
        "Blu-ray/Light/ITA - S01E02 - Show - Second.ts",
        "Blu-ray/Light/ENG - S01E02 - Show - Second.ts",
        "Blu-ray/ITAsubENG - S01E01 - Show - Pilot.ts",
        "Blu-ray/ITAsubENG - S01E02 - Show - Second.ts",
        "Blu-ray/ENGsubENG - S01E02 - Show - Second.ts",
        "Blu-ray/Light/ITAsubENG - S01E01 - Show - Pilot.ts",
        "Blu-ray/Light/ITAsubENG - S01E02 - Show - Second.ts",
        "Blu-ray/Light/ENGsubENG - S01E02 - Show - Second.ts"])


def _region_variant_movie(japan: list[Stream]) -> MultiEpisodeBluray:
    """#280 on a movie disc: 00091 and 00092 play the same clip (region variants), each
    listing only its market's audio tracks in the STN; 00091 is the catalogued one."""
    europe = [Stream(0x1100, "eng", 0x86), Stream(0x1105, "ita", 0x81),
              Stream(0x1104, "fra", 0x81)]
    return MultiEpisodeBluray({
        "00091": [Item("00004", 0, 45_000 * 10650, audio=europe, pgs=PGS)],
        "00092": [Item("00004", 0, 45_000 * 10650, audio=japan, pgs=PGS)],
    }, name="The Dark Knight Rises - Blu-ray", volume_id="DARK_KNIGHT_RISES")


@pytest.mark.parametrize(("japan", "langs", "playlist", "audio"), [
    ([Stream(0x1100, "eng", 0x86), Stream(0x1108, "jpn", 0x81)], None,
     "00091", ["eng", "ita", "fra"]),          # every language: the one with the most stays
    ([Stream(0x1100, "eng", 0x86), Stream(0x1108, "jpn", 0x81)], ["eng"],
     "00091", ["eng"]),                         # both offer it: the catalogued one stays
    ([Stream(0x1100, "eng", 0x86), Stream(0x1108, "jpn", 0x81)], ["jpn"],
     "00092", ["jpn"]),                         # only the variant offers it: that one plays
    ([Stream(0x1100, "eng", 0x86), Stream(0x1108, "jpn", 0x81), Stream(0x1109, "deu", 0x81),
      Stream(0x110A, "spa", 0x81)], None,
     "00092", ["eng", "jpn", "deu", "spa"]),    # the variant offers more: it plays
])
def test_bluray_lookup_region_variants_movie(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, japan: list[Stream],
        langs: list[str] | None, playlist: str, audio: list[str]) -> None:
    """#318: on a disc TheDiscDB knows, the movie played is, among the region variants
    of the catalogued title, the one offering the most of the languages asked for
    (the catalogued one on a tie); the status file lists every variant's languages
    either way, and the name is the catalogued one's."""
    disc = _region_variant_movie(japan)
    found = _roles_disc(monkeypatch, tmp_path, disc,
                        {"00091": Role("MainMovie", "The Dark Knight Rises", None, None)},
                        langs=langs)
    assert [(s.playlist, s.audio_langs, s.name) for s in found] == \
        [(playlist, audio, "The Dark Knight Rises")]
    all_langs = tuple(dict.fromkeys(
        a.lang for a in [*disc.playlists["00091"][0].audio, *japan]))
    assert bd3d_fs.ready_report(list(found)).audio_langs == all_langs


def test_bluray_lookup_region_variants_series(monkeypatch: pytest.MonkeyPatch,
                                               tmp_path: Path) -> None:
    """#318: a series TheDiscDB knows: an episode plays the region variant that offers
    the language asked for; role, numbers and title stay the catalogued playlist's; the
    status file lists every variant's languages."""
    disc = _region_variant_series()
    roles = {"00001": Role("Episode", "Pilot", 1, 1),
             "00003": Role("Episode", "Second", 1, 2)}
    found = _roles_disc(monkeypatch, tmp_path, disc, roles, langs=["jpn"])
    assert [(s.playlist, s.name, s.audio_langs, s.all_audio_langs) for s in found] == [
        ("00002", "S01E01 - Rick and Morty - Pilot", ["jpn"], ["eng", "ita", "jpn"]),
        ("00004", "S01E02 - Rick and Morty - Second", ["jpn"], ["eng", "ita", "jpn"])]
    assert bd3d_fs.ready_report(list(found)).audio_langs == ("eng", "ita", "jpn")
    # no language asked: the catalogued playlists stay, every language still listed
    found = _roles_disc(monkeypatch, tmp_path, disc, roles)
    assert [(s.playlist, s.name) for s in found] == [
        ("00001", "S01E01 - Rick and Morty - Pilot"),
        ("00003", "S01E02 - Rick and Morty - Second")]
    assert bd3d_fs.ready_report(list(found)).audio_langs == ("eng", "ita", "jpn")


def test_bluray_lookup_variants_catalogued_with_another_title_text(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#318: both region variants of an episode catalogued with the same kind, season
    and episode but a different title text ("Pilot" and "Pilot (Japanese)") are still
    variants of one title: with Japanese asked, the Japanese variant is played, and the
    name keeps the title of the catalogued playlist chosen."""
    disc = _region_variant_series()
    roles = {"00001": Role("Episode", "Pilot", 1, 1),
             "00002": Role("Episode", "Pilot (Japanese)", 1, 1),
             "00003": Role("Episode", "Second", 1, 2),
             "00004": Role("Episode", "Second (Japanese)", 1, 2)}
    found = _roles_disc(monkeypatch, tmp_path, disc, roles, langs=["jpn"])
    assert [(s.playlist, s.name, s.audio_langs, s.all_audio_langs) for s in found] == [
        ("00002", "S01E01 - Rick and Morty - Pilot", ["jpn"], ["eng", "ita", "jpn"]),
        ("00004", "S01E02 - Rick and Morty - Second", ["jpn"], ["eng", "ita", "jpn"])]


def test_bluray_lookup_variant_with_other_content_is_not_taken(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#318: only a playlist with exactly the same play items is a region variant: an
    equally long catalogued title on another clip is never played for its language,
    and its languages are not listed as the movie's."""
    disc = _region_variant_movie([Stream(0x1108, "jpn", 0x81)])
    disc.playlists["00092"] = [Item("00005", 0, 45_000 * 10650,
                                     audio=[Stream(0x1108, "jpn", 0x81)], pgs=PGS)]
    found = _roles_disc(monkeypatch, tmp_path, disc,
                        {"00091": Role("MainMovie", "The Dark Knight Rises", None, None)},
                        langs=["jpn"])
    assert [(s.playlist, s.audio_langs) for s in found] == [("00091", ["eng"])]
    assert bd3d_fs.ready_report(list(found)).audio_langs == ("eng", "ita", "fra")


def test_bluray_lookup_variant_catalogued_as_another_role_is_not_taken(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#318: a region variant TheDiscDB catalogues as another title of the disc (here the
    bonus episode) is not played by the movie, even for its language; the extra plays
    it, and the movie still lists its languages."""
    disc = _region_variant_movie([Stream(0x1100, "eng", 0x86), Stream(0x1108, "jpn", 0x81)])
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00091": Role("MainMovie", "The Dark Knight Rises", None, None),
        "00092": Role("Episode", "Bonus", 1, 1)}, langs=["jpn"])
    assert [(s.playlist, s.name, s.subfolder) for s in found] == [
        ("00091", "The Dark Knight Rises", ""),
        ("00092", "S01E01 - The Dark Knight Rises - Bonus", "")]
    assert found[0].all_audio_langs == ["eng", "ita", "fra", "jpn"]
    assert bd3d_fs.ready_report(list(found)).audio_langs == ("eng", "ita", "fra", "jpn")


class LabeledSeriesDvd(FakeDvd):
    """Alias S1 on DVD: three 25-minute titles in VTS 1-3, and its files' sizes."""

    @override
    def ifo(self, vts: int) -> bytes:
        if vts == 0:
            return vmg_ifo([(1, 1), (2, 1), (3, 1)])
        first = (vts - 1) * 10_000
        return vts_ifo([DvdCell(1500.0, first, first + 9_999)], [DvdAudioAttr(0, "en")], [])

    @override
    def volume_id(self) -> str:
        return "ALIAS_S1"


ALIAS_FILES = {"VIDEO_TS.IFO": 12_288, "VTS_01_1.VOB": 1_000_000, "VTS_02_0.VOB": 0}


def _dvd_roles(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, roles: dict[str, Role] | None,
               ) -> list[DvdSource]:
    """DvdSource.all_on() on LabeledSeriesDvd; --lookup on when `roles` is given, with
    TheDiscDB answering them (#69)."""
    monkeypatch.setattr(dvd, "Dvd", LabeledSeriesDvd)
    def video_ts_sizes(path: str) -> dict[str, int]:
        return ALIAS_FILES

    monkeypatch.setattr(dvd, "video_ts_sizes", video_ts_sizes)
    seen: dict[str, object] = {}

    def disc_roles(content_hash: str, ids: list[str]) -> dict[str, Role]:
        seen.update(content_hash=content_hash, ids=ids)
        return roles or {}

    monkeypatch.setattr(sources.lookup, "disc_roles", disc_roles)
    place = tmp_path / "Alias"
    place.mkdir(exist_ok=True)
    found = DvdSource.all_on(str(place), lookup_enabled=roles is not None)
    if roles is not None:
        assert seen == {"content_hash": lookup.content_hash(ALIAS_FILES),
                        "ids": ["01", "02", "03"]}
    else:
        assert not seen
    return found


def test_dvd_lookup_off_asks_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    found = _dvd_roles(monkeypatch, tmp_path, None)
    assert [s.name for s in found] == ["S01E01 - Alias", "S01E02 - Alias", "S01E03 - Alias"]


def test_dvd_extras_of_a_series(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#353: as on Blu-ray, the other titles of a series' disc go to Extra/, numbered
    apart; here VTS 3, 12 minutes long."""
    ifo = LabeledSeriesDvd.ifo

    def with_a_bonus(self: LabeledSeriesDvd, vts: int) -> bytes:
        return vts_ifo([DvdCell(720.0, 20_000, 29_999)], [DvdAudioAttr(0, "en")], []) \
            if vts == 3 else ifo(self, vts)

    monkeypatch.setattr(LabeledSeriesDvd, "ifo", with_a_bonus)
    found = _dvd_roles(monkeypatch, tmp_path, None)
    assert [(s.name, s.subfolder) for s in found] == [
        ("S01E01 - Alias", ""), ("S01E02 - Alias", ""), ("Alias - Extra 1", "Extra")]


def test_dvd_and_bluray_choose_alike() -> None:
    """#353: the same titles, the same choice, whatever the disc."""
    clips = [("a", 45, ("eng", "ita")), ("b", 44, ("eng", "ita")), ("c", 19, ("eng", "ita")),
             ("d", 40, ("eng",)), ("e", 12, ("eng",))]
    whole = ("b", "a", "c")
    minutes = {clip: m for clip, m, _ in clips}
    playlists = [_playlist(f"{n:05}", (clip, m), langs=langs)
                 for n, (clip, m, langs) in enumerate(clips, 1)]
    playlists.append(_playlist("00006", *((c, minutes[c]) for c in whole), langs=("eng", "ita")))

    def cell(clip: str) -> dvd.Cell:
        first = ord(clip) * 1000
        return dvd.Cell(0.0, minutes[clip] * 60.0, first, first + 999, 1, ord(clip))

    dvds = [dvd.DvdTitle(n, 1, m * 60.0, [cell(clip)],
                         [dvd.DvdAudio(0x80 + i, "ac3", lang, commentary=False)
                          for i, lang in enumerate(langs)])
            for n, (clip, m, langs) in enumerate(clips, 1)]
    dvds.append(dvd.DvdTitle(6, 1, sum(minutes[c] for c in whole) * 60.0,
                             [cell(c) for c in whole], dvds[0].audio))
    on_dvd = dvd.choose_titles(dvds)
    assert ([t.number for t in on_dvd.titles], [t.number for t in on_dvd.extras]) == \
        ([2, 1, 3], [4, 5])
    assert _offer(*playlists) == (["00002", "00001", "00003"], ["00004", "00005"])


def test_dvd_lookup_roles(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#69 on DVD: TheDiscDB's episodes, order and titles, and its extra in Extra/."""
    found = _dvd_roles(monkeypatch, tmp_path, {
        "01": Role("Episode", "So It Begins", 1, 2),
        "02": Role("Episode", "Truth Be Told", 1, 1),
        "03": Role("Extra", "Gag Reel", None, None)})
    assert [(s.title.number, s.name, s.subfolder) for s in found] == [
        (2, "S01E01 - Alias - Truth Be Told", ""), (1, "S01E02 - Alias - So It Begins", ""),
        (3, "Alias - Extra 1 - Gag Reel", "Extra")]


def test_dvd_lookup_titles_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Titles with no role: the offline episodes, with the titles appended (#84 on DVD)."""
    found = _dvd_roles(monkeypatch, tmp_path, {"01": Role(None, "Truth Be Told", None, None)})
    assert [s.name for s in found] == ["S01E01 - Alias - Truth Be Told", "S01E02 - Alias",
                                       "S01E03 - Alias"]


@pytest.mark.parametrize(("roles", "outcome"), [
    (None, "not_run"), ({"01": Role(None, "Truth Be Told", None, None)}, "found"),
    ({}, "not_found")])
def test_dvd_disc_facts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                        roles: dict[str, Role] | None, outcome: str) -> None:
    """#250 on DVD: the disc's name, its hash with or without --lookup, the outcome."""
    found = _dvd_roles(monkeypatch, tmp_path, roles)
    assert _disc_facts(found) == {("Alias S1", lookup.content_hash(ALIAS_FILES), outcome)}


def test_dvd_lookup_encrypted_later_disc_still_checked(monkeypatch: pytest.MonkeyPatch,
                                                       tmp_path: Path) -> None:
    """#69: on disc 2 of a season TheDiscDB numbers the episodes from E08: the CSS
    check (once per disc) must still run, so a missing libdvdcss gives its clear error."""
    monkeypatch.setattr(LabeledSeriesDvd, "scrambled", True)
    monkeypatch.setattr(dvd, "has_dvdcss", lambda: False)
    with pytest.raises(OSError, match="encrypted"):
        _dvd_roles(monkeypatch, tmp_path, {
            "01": Role("Episode", "A", 1, 8), "02": Role("Episode", "B", 1, 9)})


def test_dvd_lookup_unreadable_listing_falls_back(monkeypatch: pytest.MonkeyPatch,
                                                  tmp_path: Path) -> None:
    """A damaged ISO9660 listing (an IndexError while parsing it) never breaks the disc:
    no fingerprint, the offline choice and names."""
    monkeypatch.setattr(dvd, "Dvd", LabeledSeriesDvd)

    def broken(path: str) -> dict[str, int]:
        raise IndexError("record cut short")

    monkeypatch.setattr(dvd, "video_ts_sizes", broken)
    place = tmp_path / "Alias"
    place.mkdir()
    found = DvdSource.all_on(str(place), lookup_enabled=True)
    assert [s.name for s in found] == ["S01E01 - Alias", "S01E02 - Alias", "S01E03 - Alias"]


@pytest.mark.parametrize(("title", "expected"), [
    ("Trailer - Blu-ray Exclusive", "Show - Extra 1 - Trailer - Blu-ray Exclusive"),
    ("What? Why: Now", "Show - Extra 1 - What - Why - Now"),
    ("???", "Show - Extra 1"),
])
def test_online_title_keeps_its_words(title: str, expected: str) -> None:
    """An online title only loses the characters SMB forbids: not a "Blu-ray" part,
    and nothing is added when nothing is left."""
    assert _episode_name("Show", ["Show"], 1, True, title)[0] == expected


class ZeroCellSeriesDvd(LabeledSeriesDvd):
    """Title 1 has no cell (a copy-protection dummy); titles 2 and 3 are episodes."""

    @override
    def ifo(self, vts: int) -> bytes:
        if vts == 1:
            return vts_ifo([], [DvdAudioAttr(0, "en")], [])
        return super().ifo(vts)


def test_dvd_lookup_title_without_cells_is_not_served(monkeypatch: pytest.MonkeyPatch,
                                                      tmp_path: Path) -> None:
    """A title TheDiscDB catalogues but that has no cell on this pressing is never built
    (it would fail the disc): the role choice works on titles that can play."""
    monkeypatch.setattr(dvd, "Dvd", ZeroCellSeriesDvd)

    def video_ts_sizes(path: str) -> dict[str, int]:
        return ALIAS_FILES

    def disc_roles(content_hash: str, ids: list[str]) -> dict[str, Role]:
        return {"01": Role("Episode", "Dummy", 1, 1), "02": Role("Episode", "A", 1, 2),
                "03": Role("Episode", "B", 1, 3)}

    monkeypatch.setattr(dvd, "video_ts_sizes", video_ts_sizes)
    monkeypatch.setattr(sources.lookup, "disc_roles", disc_roles)
    place = tmp_path / "Alias"
    place.mkdir()
    found = DvdSource.all_on(str(place), lookup_enabled=True)
    assert [s.title.number for s in found] == [2, 3]


def test_bluray_lookup_offline_extras_get_titles(monkeypatch: pytest.MonkeyPatch,
                                                 tmp_path: Path) -> None:
    """Roles unclear (an episode with no number): the offline split stays, and its extras
    get TheDiscDB's titles as its episodes do."""
    ita_eng = [Stream(0x1100, "ita", 0x81), Stream(0x1101, "eng", 0x81)]
    eng = [Stream(0x1100, "eng", 0x81)]
    disc = MultiEpisodeBluray({
        "00001": [Item("00010", 0, 45_000 * 1200, audio=ita_eng)],
        "00002": [Item("00020", 0, 45_000 * 1200, audio=ita_eng)],
        "00021": [Item("00030", 0, 45_000 * 1200, audio=eng)],
        "00022": [Item("00040", 0, 45_000 * 1200, audio=eng)]})
    found = _roles_disc(monkeypatch, tmp_path, disc, {
        "00001": Role("Episode", "Pilot", None, None),
        "00021": Role("Extra", "Animatic", None, None)})
    assert [(s.name, s.subfolder) for s in found] == [
        ("S01E01 - Rick and Morty - Pilot", ""), ("S01E02 - Rick and Morty", ""),
        ("Rick and Morty - Extra 1 - Animatic", "Extra"), ("Rick and Morty - Extra 2", "Extra")]



# --- every language of the title, for the tray's Options menu (#285) ---------

def test_all_audio_langs_beyond_the_requested_ones(monkeypatch: pytest.MonkeyPatch,
                                                   tmp_path: Path) -> None:
    """The status file lists every audio language of the title, so the tray can
    offer one --audio-lang leaves out."""
    assert bluray(monkeypatch, tmp_path, FakeBluray(), ["ita"]).all_audio_langs == \
        ["eng", "ita", "deu"]
    assert dvd_source(monkeypatch, tmp_path, ["eng"]).all_audio_langs == ["ita", "eng"]
    assert mkv(monkeypatch, tmp_path, ["eng"]).all_audio_langs == ["ita", "eng"]
