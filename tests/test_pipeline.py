import subprocess
import tempfile
from pathlib import Path

import pytest

import dvd
import pipeline
import sources
from fakes import FakeBluray, FakeDvd, mkv_probe, opener
from pipeline import QUALITIES, decode_command, encoder_args, pick_encoder, quality_for
from sources import BlurayDiscSource, DvdSource, MkvSource

VAAPI_SUFFIX = pipeline.FILTER_SUFFIX["vaapi"]


@pytest.fixture(autouse=True)
def private_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    pipeline.RUN._fallback = None       # no pipeline fell back to x264 in this test


def test_the_run_keeps_the_encoder_a_pipeline_fell_back_to() -> None:
    """#273: a pipeline whose encoder cannot open makes the run fall back to x264
    once; from then on every pipeline is built with x264, whatever was chosen at
    start, so no seek pays a failed GPU attempt first."""
    assert pipeline.encoder_in_use("nvenc") == "nvenc"
    assert pipeline.fall_back_to_x264() is True       # the first pipeline that asks
    assert pipeline.encoder_in_use("nvenc") == "x264"
    assert pipeline.encoder_in_use("vaapi") == "x264"
    assert pipeline.fall_back_to_x264() is False      # another one, a moment later


def test_qualities() -> None:
    for (kind, level), q in QUALITIES.items():
        assert q.name == level and kind in ("3d", "2d", "dvd")
        assert q.video < q.muxrate                       # room for audio and the muxer
        assert q.bytes_per_sec == q.muxrate // 8
    assert QUALITIES[("3d", "normal")].muxrate == 24_000_000


@pytest.mark.parametrize(("kind", "video", "muxrate"), [
    ("2d", 27_000_000, 32_000_000), ("3d", 37_000_000, 44_000_000),
])
def test_heavy_quality(kind: str, video: int, muxrate: int) -> None:
    q = QUALITIES[(kind, "heavy")]
    assert (q.name, q.video, q.muxrate) == ("heavy", video, muxrate)
    assert ("dvd", "heavy") not in QUALITIES


def test_encoder_args() -> None:
    assert encoder_args("x264", 20_000_000) == [
        "-c:v", "libx264", "-preset", "veryfast", "-b:v", "20000k", "-maxrate", "20000k",
        "-bufsize", "10000k", "-x264-params", "nal-hrd=cbr"]
    nvenc = encoder_args("nvenc", 8_000_000)
    assert nvenc[nvenc.index("-rc") + 1] == "cbr"
    assert nvenc[nvenc.index("-b:v") + 1] == "8000k"
    assert nvenc[nvenc.index("-maxrate") + 1] == "8000k"
    assert nvenc[nvenc.index("-bufsize") + 1] == "4000k"
    assert encoder_args("vaapi", 8_000_000, "/dev/dri/renderD128") == [
        "-vaapi_device", "/dev/dri/renderD128", "-c:v", "h264_vaapi", "-rc_mode", "CBR",
        "-b:v", "8000k", "-maxrate", "8000k", "-bufsize", "4000k"]


def test_filter_suffix() -> None:
    assert pipeline.filter_suffix("nvenc") == pipeline.filter_suffix("x264") == ""
    assert pipeline.filter_suffix("vaapi") == "format=nv12,hwupload"
    assert pipeline.with_filter_suffix("[0:v]null[v]", "") == "[0:v]null[v]"
    assert pipeline.with_filter_suffix("[0:v]null[v]", "format=nv12,hwupload") == \
        "[0:v]null,format=nv12,hwupload[v]"


def _runner(codec_result: dict[str, bool]) -> object:
    """A fake subprocess.run: succeeds for the -c:v codec named in codec_result
    (True), fails for the others, independent of the real test host."""
    def run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[bytes]:
        codec = cmd[cmd.index("-c:v") + 1]
        return subprocess.CompletedProcess(cmd, 0 if codec_result.get(codec) else 1)
    return run


def _fake_glob(devices: list[str]) -> object:
    """A fake glob.glob: the /dev/dri/renderD* devices found, independent of
    the real test host."""
    def glob(pattern: str) -> list[str]:
        return list(devices)
    return glob


def test_pick_encoder_auto_nvenc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "MACOS", False)  # a Linux run on any host, the macOS runner too
    monkeypatch.setattr(pipeline.subprocess, "run", _runner({"h264_nvenc": True}))
    assert pick_encoder() == ("nvenc", "")


def test_pick_encoder_auto_vaapi(monkeypatch: pytest.MonkeyPatch) -> None:
    # the NVIDIA card's render node exists but does not encode (the test PC, SPN#156);
    # the next one does
    monkeypatch.setattr(pipeline, "MACOS", False)  # a Linux run on any host, the macOS runner too
    monkeypatch.setattr(pipeline.glob, "glob",
                        _fake_glob(["/dev/dri/renderD128", "/dev/dri/renderD129"]))
    calls: list[list[str]] = []

    def run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(cmd)
        ok = "-c:v" in cmd and cmd[cmd.index("-c:v") + 1] == "h264_vaapi" \
            and "/dev/dri/renderD129" in cmd
        return subprocess.CompletedProcess(cmd, 0 if ok else 1)

    monkeypatch.setattr(pipeline.subprocess, "run", run)
    assert pick_encoder("auto") == ("vaapi", "/dev/dri/renderD129")
    vaapi_calls = [c for c in calls if "h264_vaapi" in c]
    assert [c[c.index("-vaapi_device") + 1] for c in vaapi_calls] == \
        ["/dev/dri/renderD128", "/dev/dri/renderD129"]
    assert all("-vf" in c and "format=nv12,hwupload" in c for c in vaapi_calls)
    # the probe encodes with the real configuration (CBR), not the encoder's
    # defaults: a device that only does CQP must not be picked (SPN#158 review)
    assert all("-rc_mode" in c and c[c.index("-rc_mode") + 1] == "CBR" for c in vaapi_calls)


def test_probe_uses_the_real_encoder_args(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(pipeline.subprocess, "run", run)
    pick_encoder("nvenc")
    assert "-rc" in calls[-1] and calls[-1][calls[-1].index("-rc") + 1] == "cbr"
    pick_encoder("x264")
    assert "nal-hrd=cbr" in calls[-1]


def test_vaapi_compose_does_not_need_a_render_group_in_the_image() -> None:
    # the image has no "render" group: group_add by name would stop the
    # container before pick_encoder() could fall back (SPN#158 review)
    text = (Path(__file__).parent.parent / "docker-compose.vaapi.yml").read_text()
    entries = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("- ")]
    assert "- render" not in entries
    assert any("RENDER_GID" in e for e in entries)


def test_pick_encoder_auto_falls_back_to_x264(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline.glob, "glob", _fake_glob([]))
    monkeypatch.setattr(pipeline.subprocess, "run", _runner({}))
    assert pick_encoder("auto") == ("x264", "")


def test_pick_encoder_forced_nvenc_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline.subprocess, "run", _runner({}))
    with pytest.raises(SystemExit):
        pick_encoder("nvenc")


def test_pick_encoder_forced_vaapi_no_device(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline.glob, "glob", _fake_glob([]))
    monkeypatch.setattr(pipeline.subprocess, "run", _runner({}))
    with pytest.raises(SystemExit):
        pick_encoder("vaapi")


def test_pick_encoder_forced_vaapi_device_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    # a device exists (e.g. the NVIDIA card's render node) but does not encode
    monkeypatch.setattr(pipeline.glob, "glob", _fake_glob(["/dev/dri/renderD128"]))
    monkeypatch.setattr(pipeline.subprocess, "run", _runner({}))
    with pytest.raises(SystemExit):
        pick_encoder("vaapi")


def test_pick_encoder_forced_vaapi_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline.glob, "glob", _fake_glob(["/dev/dri/renderD128"]))
    monkeypatch.setattr(pipeline.subprocess, "run", _runner({"h264_vaapi": True}))
    assert pick_encoder("vaapi") == ("vaapi", "/dev/dri/renderD128")


def test_pick_encoder_forced_x264(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline.subprocess, "run", _runner({"libx264": True}))
    assert pick_encoder("x264") == ("x264", "")
    monkeypatch.setattr(pipeline.subprocess, "run", _runner({}))
    with pytest.raises(SystemExit):
        pick_encoder("x264")


def test_pick_encoder_unknown() -> None:
    with pytest.raises(ValueError, match="quicksync"):
        pick_encoder("quicksync")


def three_d(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> BlurayDiscSource:
    (tmp_path / "t.iso").write_text("")
    monkeypatch.setattr(sources, "_open_disc", opener(FakeBluray()))
    return BlurayDiscSource(str(tmp_path / "t.iso"), ["ita"])


def test_decode_3d(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    s = three_d(monkeypatch, tmp_path)
    assert quality_for(s, "light") == QUALITIES[("3d", "light")]
    stages = decode_command(s, 12.0, ["OUT"])
    assert len(stages) == 3
    assert any("disc_reader.py" in part for part in stages[0])
    assert stages[1] == ["edge264mvc_test", "-", "-O"]
    assert stages[2] == ["ffmpeg", "-nostdin", "-v", "warning", "-i", "-", *s.audio_input(12.0),
                         "-map", "0:v", *s.audio_map(), "OUT"]


def test_decode_3d_subtitles(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    s = three_d(monkeypatch, tmp_path)
    s.sub, s.sub_depth = s.subs[0], 10
    ffmpeg = decode_command(s, 12.0, ["OUT"])[2]
    # the subtitle comes with the audio (input 1), on a 1920x1080 canvas, drawn in
    # both eyes, each copy moved inward
    assert ffmpeg[ffmpeg.index("-canvas_size") + 1] == "1920x1080"
    assert ffmpeg.index("-canvas_size") < ffmpeg.index("-f")      # "-f" opens audio_input()
    graph = ffmpeg[ffmpeg.index("-filter_complex") + 1]
    assert graph == ("[1:i:0x1200]split[sa][sb];[0:v][sa]overlay=x=10:y=0:eof_action=pass[l];"
                     "[l][sb]overlay=x=1910:y=0:eof_action=pass[v]")
    s.forced_only = True
    ffmpeg = decode_command(s, 0, ["OUT"])[2]
    i = ffmpeg.index("-canvas_size")
    assert ffmpeg[i:i + 4] == ["-canvas_size", "1920x1080", "-forced_subs_only", "1"]


def test_decode_3d_filter_suffix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The 3D path without subtitles has no filter_complex at all today (plain
    -map 0:v): a non-empty filter_suffix (VAAPI) must still get one, with the
    suffix appearing exactly once."""
    s = three_d(monkeypatch, tmp_path)
    ffmpeg = decode_command(s, 12.0, ["OUT"], VAAPI_SUFFIX)[2]
    graph = ffmpeg[ffmpeg.index("-filter_complex") + 1]
    assert graph.count(VAAPI_SUFFIX) == 1
    assert "0:v" not in ffmpeg
    assert graph == f"[0:v]{VAAPI_SUFFIX}[v]"

    s.sub, s.sub_depth = s.subs[0], 10
    ffmpeg = decode_command(s, 12.0, ["OUT"], VAAPI_SUFFIX)[2]
    graph = ffmpeg[ffmpeg.index("-filter_complex") + 1]
    assert graph.count(VAAPI_SUFFIX) == 1
    assert graph == ("[1:i:0x1200]split[sa][sb];[0:v][sa]overlay=x=10:y=0:eof_action=pass[l];"
                     f"[l][sb]overlay=x=1910:y=0:eof_action=pass,{VAAPI_SUFFIX}[v]")


def test_decode_2d_bluray(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "t.iso").write_text("")
    monkeypatch.setattr(sources, "_open_disc", opener(FakeBluray(three_d=False)))
    s = BlurayDiscSource(str(tmp_path / "t.iso"), ["ita"])
    stages = decode_command(s, 5.0, ["OUT"])
    assert len(stages) == 2
    assert not any("edge264" in part for stage in stages for part in stage)
    ffmpeg = stages[1]
    i = ffmpeg.index("-f")
    assert ffmpeg[i:i + 8] == ["-f", "mpegts", "-analyzeduration", "2000000",
                              "-probesize", "10000000", "-i", "-"]
    assert ffmpeg[ffmpeg.index("-filter_complex") + 1] == "[0:i:0x1011]null,null[v]"
    s.sub = s.subs[1]
    ffmpeg = decode_command(s, 5.0, ["OUT"])[1]
    assert ffmpeg[ffmpeg.index("-filter_complex") + 1] == \
        "[0:i:0x1011]null[pre];[pre][0:i:0x1201]overlay=eof_action=pass[ov];[ov]null[v]"
    assert ffmpeg[ffmpeg.index("-canvas_size") + 1] == "1920x1080"
    assert ffmpeg[-5:] == ["-map", "0:i:0x1102", "-metadata:s:a:0", "language=ita", "OUT"]


def test_decode_2d_bluray_filter_suffix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "t.iso").write_text("")
    monkeypatch.setattr(sources, "_open_disc", opener(FakeBluray(three_d=False)))
    s = BlurayDiscSource(str(tmp_path / "t.iso"), ["ita"])
    ffmpeg = decode_command(s, 5.0, ["OUT"], VAAPI_SUFFIX)[1]
    graph = ffmpeg[ffmpeg.index("-filter_complex") + 1]
    assert graph.count(VAAPI_SUFFIX) == 1
    assert graph == f"[0:i:0x1011]null,null,{VAAPI_SUFFIX}[v]"
    s.sub = s.subs[1]
    ffmpeg = decode_command(s, 5.0, ["OUT"], VAAPI_SUFFIX)[1]
    graph = ffmpeg[ffmpeg.index("-filter_complex") + 1]
    assert graph.count(VAAPI_SUFFIX) == 1
    assert graph == (
        "[0:i:0x1011]null[pre];[pre][0:i:0x1201]overlay=eof_action=pass[ov];"
        f"[ov]null,{VAAPI_SUFFIX}[v]")


def test_decode_dvd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "BTTF").mkdir()
    monkeypatch.setattr(dvd, "Dvd", FakeDvd)
    s = DvdSource(str(tmp_path / "BTTF"), ["ita"])
    s.sub = s.subs[0]
    ffmpeg = decode_command(s, 5.0, ["OUT"])[1]
    assert "-ifo_palette" in ffmpeg
    assert ffmpeg[ffmpeg.index("-f") + 1] == "mpeg"
    # DVD titles often open with seconds without audio: ffmpeg looks further for it
    i = ffmpeg.index("-analyzeduration")
    assert ffmpeg[i:i + 6] == ["-analyzeduration", "8000000", "-probesize", "20000000", "-i", "-"]
    assert ffmpeg[ffmpeg.index("-filter_complex") + 1] == (
        "[0:i:0x1e0]bwdif=deint=interlaced[pre];[pre][0:i:0x20]overlay=eof_action=pass[ov];"
        "[ov]scale=1024:576,setsar=1[v]")


def test_decode_mkv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "m.mkv").write_text("")
    monkeypatch.setattr(sources, "ffprobe_json", mkv_probe)
    s = MkvSource(str(tmp_path / "m.mkv"))
    s.sub = s.subs[0]
    ffmpeg = decode_command(s, 42.125, ["OUT"])[2]
    graph = ffmpeg[ffmpeg.index("-filter_complex") + 1]
    assert "[1:4]split[sa][sb]" in graph
    i = ffmpeg.index("-ss")
    assert ffmpeg[i:i + 4] == ["-ss", "42.125", "-i", s.path]


def test_encoder_codec() -> None:
    assert [pipeline.encoder_codec(e) for e in ("nvenc", "vaapi", "x264")] == \
        ["h264_nvenc", "h264_vaapi", "libx264"]


def test_only_ffmpeg_saying_so_counts_as_an_encoder_that_could_not_open() -> None:
    """ffmpeg's own words in fftools/ffmpeg_enc.c, the same since 4.0. A stream that
    ended before its encoder was needed ("Could not open encoder before EOF": an
    empty input) is no reason to leave the GPU (#273)."""
    assert pipeline.encoder_could_not_open([
        "[h264_nvenc @ 0x55e8] No capable devices found",
        ("[vost#0:0/h264_nvenc @ 0x55e8] [enc:h264_nvenc @ 0x55e8] Error while opening encoder - "
         "maybe incorrect parameters such as bit_rate, rate, width or height.")])
    assert pipeline.encoder_could_not_open([
        ("[vost#0:0/libx264 @ 0x55e8] Error while opening encoder for output stream #0:0 -- "
         "maybe incorrect parameters such as bit_rate, rate, width or height")])   # ffmpeg 6.x
    assert not pipeline.encoder_could_not_open([
        "[vost#0:0/libx264 @ 0x55e8] [enc:libx264 @ 0x55e8] Could not open encoder before EOF"])
    assert not pipeline.encoder_could_not_open([])


# --- #99: the encoder list per platform, h264_videotoolbox only when forced --------

def test_auto_tries_the_gpus_then_x264_on_linux_and_windows(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "MACOS", False)
    assert pipeline.auto_encoders() == ["nvenc", "vaapi", "x264"]


def test_auto_is_x264_on_macos_without_any_test_encode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Until #308 checks it on a real Mac, an untested h264_videotoolbox that went
    over muxrate would break the byte <-> time mapping: auto does not try it."""
    monkeypatch.setattr(pipeline, "MACOS", True)
    calls: list[list[str]] = []

    def run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(pipeline.subprocess, "run", run)
    assert pipeline.auto_encoders() == ["x264"]
    assert pick_encoder("auto") == ("x264", "")
    assert calls == []


@pytest.mark.parametrize(("apple_silicon", "constant"), [(True, True), (False, False)])
def test_videotoolbox_args(monkeypatch: pytest.MonkeyPatch, apple_silicon: bool,
                           constant: bool) -> None:
    """Constant bitrate where VideoToolbox has it (Apple Silicon); elsewhere the
    target and its ceiling, the TS muxer's muxrate padding the rest, as for the others."""
    monkeypatch.setattr(pipeline, "APPLE_SILICON", apple_silicon)
    args = encoder_args("videotoolbox", 20_000_000)
    assert args[args.index("-c:v") + 1] == "h264_videotoolbox"
    assert args[args.index("-b:v") + 1] == args[args.index("-maxrate") + 1] == "20000k"
    assert args[args.index("-bufsize") + 1] == "10000k"
    assert ("-constant_bit_rate" in args) == constant
    if constant:
        assert args[args.index("-constant_bit_rate") + 1] == "1"
    assert pipeline.filter_suffix("videotoolbox") == ""


def test_forced_videotoolbox_on_macos(monkeypatch: pytest.MonkeyPatch,
                                      caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(pipeline, "MACOS", True)
    monkeypatch.setattr(pipeline.subprocess, "run", _runner({"h264_videotoolbox": True}))
    assert pick_encoder("videotoolbox") == ("videotoolbox", "")
    assert "never run on a real Mac" in caplog.text
    monkeypatch.setattr(pipeline.subprocess, "run", _runner({}))
    with pytest.raises(SystemExit, match="videotoolbox: the test encode failed"):
        pick_encoder("videotoolbox")


def test_forced_videotoolbox_elsewhere_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "MACOS", False)
    monkeypatch.setattr(pipeline.subprocess, "run", _runner({"h264_videotoolbox": True}))
    with pytest.raises(SystemExit, match="videotoolbox: only on macOS"):
        pick_encoder("videotoolbox")


@pytest.mark.parametrize(("macos", "windows", "expected"), [
    (False, False, ("auto", "nvenc", "vaapi", "x264")),
    (False, True, ("auto", "nvenc", "x264")),       # no VAAPI stack on Windows
    (True, False, ("auto", "x264", "videotoolbox")),  # no nvenc/vaapi on macOS
])
def test_encoder_choices_are_what_this_system_can_have(
        monkeypatch: pytest.MonkeyPatch, macos: bool, windows: bool,
        expected: tuple[str, ...]) -> None:
    """#284: the tray's window offers only the --encoder values pick_encoder can
    deliver on this system; the parser's list is the superset they come from."""
    monkeypatch.setattr(pipeline, "MACOS", macos)
    monkeypatch.setattr(pipeline, "WINDOWS", windows)
    assert pipeline.encoder_choices() == expected
    assert set(pipeline.encoder_choices()) <= {"auto", *pipeline.ENCODERS}
