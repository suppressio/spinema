import errno
import io
import os
import runpy
import socket
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any, Self, cast, override
from unittest.mock import Mock

import pytest

import bluray
import disc_reader
from builders import clpi, pes, pmt_packet, pmt_section, source_packets, ts_packets
from disc_reader import (
    AudioTap,
    Remux2D,
    _crc32_mpeg2,
    _pmt_streams,
    filter_pmt,
    pes_pts,
    shift_timestamps,
)
from fakes import FakeBluray
from procchain import ProcessChain
from ssif_demux import BASE_PID, timestamp

AUDIO, OTHER_AUDIO, PGS = 0x1100, 0x1101, 0x1200
KEY_PTS = 900_000                        # the keyframe we start from (low 9 bits clear)


def test_crc32_mpeg2() -> None:
    assert _crc32_mpeg2(b"123456789") == 0x0376E6E7          # the standard check value
    section = pmt_section([(0x1B, BASE_PID)])
    assert _crc32_mpeg2(section) == 0                         # a section with its CRC


def test_filter_pmt() -> None:
    section = pmt_section([(0x1B, BASE_PID), (0x20, 0x1012), (0x81, AUDIO), (0x86, OTHER_AUDIO),
                           (0x90, PGS)])
    out = filter_pmt(section, {BASE_PID, AUDIO, PGS})
    assert [pid for _, _, pid in _pmt_streams(out)] == [BASE_PID, AUDIO, PGS]
    assert 3 + (((out[1] & 0x0F) << 8) | out[2]) == len(out)
    assert _crc32_mpeg2(out) == 0


def test_shift_timestamps() -> None:
    p = bytearray(ts_packets(AUDIO, pes(b"x", 1000, 900, stream_id=0xBD))[0])
    shift_timestamps(p, 500)
    assert pes_pts(p) == 1500
    hdr = 5 + p[4]                                              # after the stuffing
    assert timestamp(bytes(p[hdr + 14:hdr + 19])) == 1400      # DTS too
    shift_timestamps(p, -2000)                        # wraps around 2^33
    assert pes_pts(p) == (1 << 33) - 500
    assert pes_pts(ts_packets(AUDIO, b"\x00\x00\x02" + b"\x00" * 20)[0]) is None


def disc_stream(first_video_pts: int = KEY_PTS - 2 * 3754) -> list[bytes]:
    """PAT, PMT, then video frames every 3754 ticks and audio frames every 2880,
    audio PTS slightly behind the video in the stream (as in a real TS)."""
    packets = [ts_packets(0, b"\x00" + b"PAT" * 5)[0],
               pmt_packet(pmt_section([(0x1B, BASE_PID), (0x81, AUDIO), (0x86, OTHER_AUDIO),
                                       (0x90, PGS)]))]
    audio_pts = first_video_pts - 20_000
    for n in range(6):
        vpts = first_video_pts + n * 3754
        packets += ts_packets(BASE_PID, pes(bytes([n]) * 400, vpts, vpts - 3000))
        while audio_pts < vpts + 3754:
            packets += ts_packets(AUDIO, pes(b"A" + audio_pts.to_bytes(5, "big"), audio_pts,
                                             stream_id=0xBD))
            packets += ts_packets(OTHER_AUDIO, pes(b"B", audio_pts, stream_id=0xBD))
            audio_pts += 2880
    return packets


def pids_and_pts(ts: bytes) -> list[tuple[int, int | None]]:
    out: list[tuple[int, int | None]] = []
    for o in range(0, len(ts), 188):
        p = ts[o:o + 188]
        pid = ((p[1] & 0x1F) << 8) | p[2]
        out.append((pid, pes_pts(p) if p[1] & 0x40 else None))
    return out


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Receiver:
    """ffmpeg's side of the audio: listens on loopback, keeps every byte it gets."""

    def __init__(self, port: int = 0) -> None:
        self.server = socket.create_server(("127.0.0.1", port))
        self.port: int = self.server.getsockname()[1]
        self.data = bytearray()
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self) -> None:
        with self.server, self.server.accept()[0] as conn:
            while chunk := conn.recv(65536):
                self.data += chunk

    def received(self) -> bytes:
        self.thread.join(10)
        assert not self.thread.is_alive()
        return bytes(self.data)


def test_audio_tap() -> None:
    ffmpeg = Receiver()
    tap = AudioTap(ffmpeg.port, {AUDIO}, KEY_PTS + 77)
    data = source_packets(disc_stream())
    for i in range(0, len(data), 6144):
        tap.feed(data[i:i + 6144])
    tap.close()
    ts = ffmpeg.received()
    got = pids_and_pts(ts)
    assert tap.anchor_pts == KEY_PTS
    assert {pid for pid, _ in got} == {0, 0x100, BASE_PID, AUDIO}   # OTHER_AUDIO dropped
    video = [pts for pid, pts in got if pid == BASE_PID and pts is not None]
    assert video == [KEY_PTS]                                   # only the anchor frame
    audio = [pts for pid, pts in got if pid == AUDIO and pts is not None]
    assert audio and audio[0] >= KEY_PTS and audio[0] - KEY_PTS < 2880
    assert audio == sorted(audio)
    # the PMT announces only the forwarded streams
    pmt = next(ts[o:o + 188] for o in range(0, len(got) * 188, 188)
               if ts[o + 2] == 0x00 and ts[o + 1] & 0x1F == 1)
    assert [pid for _, _, pid in _pmt_streams(pmt[5:])] == [BASE_PID, AUDIO]


def test_audio_tap_clip_range_and_shift() -> None:
    ffmpeg = Receiver()
    tap = AudioTap(ffmpeg.port, {AUDIO}, KEY_PTS)
    tap.set_clip(1_000_000, KEY_PTS, KEY_PTS + 10_000)
    tap.feed(source_packets(disc_stream()))
    tap.close()
    audio = [pts for pid, pts in pids_and_pts(ffmpeg.received()) if pid == AUDIO and pts]
    # only the PES inside [in, out) of the clip, moved by delta
    assert audio and all(KEY_PTS + 1_000_000 <= a < KEY_PTS + 1_010_000 for a in audio)


def test_audio_tap_connects_before_ffmpeg_listens() -> None:
    """procchain starts disc_reader before ffmpeg: the first attempts are refused,
    the tap tries again and every byte still arrives (#192)."""
    port = free_port()
    tap = AudioTap(port, {AUDIO}, KEY_PTS)
    data = source_packets(disc_stream())
    tap.feed(data)                       # queued while nobody listens
    time.sleep(0.5)                      # a few refused attempts
    ffmpeg = Receiver(port)
    tap.feed(data)
    tap.close()
    ts = ffmpeg.received()
    assert ts and AUDIO in {pid for pid, _ in pids_and_pts(ts)}


def test_audio_tap_gives_up_after_the_deadline(capfd: pytest.CaptureFixture[str]) -> None:
    """Nobody ever listens: past the deadline the tap logs it and drops the audio,
    and feeding it never blocks (the video must go on) (#192)."""
    tap = AudioTap(free_port(), {AUDIO}, KEY_PTS, connect_timeout=0.3)
    time.sleep(0.6)
    data = source_packets(disc_stream())
    for _ in range(5000):                # more than the queue holds
        tap.feed(data)
    tap.close()
    assert "no audio reader" in capfd.readouterr().err


def test_audio_tap_abort_stops_waiting_for_ffmpeg() -> None:
    """The video consumer is gone before ffmpeg listens: close(abort=True) does not
    wait for the whole deadline."""
    tap = AudioTap(free_port(), {AUDIO}, KEY_PTS, connect_timeout=60)
    began = time.monotonic()
    tap.close(abort=True)
    assert time.monotonic() - began < 5


def test_audio_tap_ffmpeg_goes_away() -> None:
    """ffmpeg closes its end (seek, stop): the tap keeps draining, close() returns."""
    server = socket.create_server(("127.0.0.1", 0))
    tap = AudioTap(server.getsockname()[1], {AUDIO}, KEY_PTS)
    server.settimeout(10)
    conn = server.accept()[0]
    conn.close()
    server.close()
    data = source_packets(disc_stream())
    for _ in range(5000):
        tap.feed(data)
    tap.close()


class FakeSocket:
    """A connected socket for AudioTap: its own address and peer, what sendall does."""

    def __init__(self, me: tuple[str, int], peer: tuple[str, int] | None,
                 fail: OSError | None = None) -> None:
        self.me, self.peer, self.fail, self.closed = me, peer, fail, False

    def getsockname(self) -> tuple[str, int]:
        return self.me

    def getpeername(self) -> tuple[str, int]:
        if self.peer is None:            # reset by the other side as soon as accepted
            raise OSError(107, "Transport endpoint is not connected")
        return self.peer

    def settimeout(self, value: float | None) -> None:
        pass

    def sendall(self, data: bytes) -> None:
        if self.fail:
            raise self.fail

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


@pytest.mark.parametrize("case", ["itself", "reset"])
def test_audio_tap_drops_an_unusable_socket(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """TCP simultaneous open (source port == target port) connects a socket to itself,
    holding the port ffmpeg needs; or the connection is reset as soon as accepted:
    the tap closes it and tries again."""
    ffmpeg = Receiver()
    me = ("127.0.0.1", ffmpeg.port)
    itself = FakeSocket(me, me if case == "itself" else None)
    real = socket.create_connection
    attempts: list[object] = []

    def connect(address: tuple[str, int], timeout: float | None = None) -> object:
        attempts.append(address)
        return itself if len(attempts) == 1 else real(address, timeout=timeout)

    monkeypatch.setattr(disc_reader.socket, "create_connection", connect)
    tap = AudioTap(ffmpeg.port, {AUDIO}, KEY_PTS)
    tap.feed(source_packets(disc_stream()))
    tap.close()
    assert itself.closed and len(attempts) == 2
    assert AUDIO in {pid for pid, _ in pids_and_pts(ffmpeg.received())}


def test_audio_tap_survives_any_send_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Not only reset/broken pipe: any OSError while sending (a timeout, Windows'
    WSAENETRESET) leaves the tap draining, so the video never stalls."""
    failing = FakeSocket(("127.0.0.1", 1), ("127.0.0.1", 2), fail=TimeoutError("timed out"))

    def connect(address: tuple[str, int], timeout: float | None = None) -> object:
        return failing

    monkeypatch.setattr(disc_reader.socket, "create_connection", connect)
    tap = AudioTap(2, {AUDIO}, KEY_PTS)
    data = source_packets(disc_stream())
    for _ in range(5000):                # more than the queue holds
        tap.feed(data)
    tap.close()
    assert failing.closed


def test_remux_2d() -> None:
    buf = io.BytesIO()
    remux = Remux2D(buf, {AUDIO}, KEY_PTS)
    data = source_packets(disc_stream())
    for i in range(0, len(data), 6144):
        remux.feed(data[i:i + 6144])
    got = pids_and_pts(buf.getvalue())
    video = [pts for pid, pts in got if pid == BASE_PID and pts is not None]
    assert video == [KEY_PTS + n * 3754 for n in range(4)]     # from the keyframe on
    audio = [pts for pid, pts in got if pid == AUDIO and pts is not None]
    assert audio[0] >= KEY_PTS
    assert OTHER_AUDIO not in {pid for pid, _ in got}


def test_remux_2d_broken_pipe() -> None:
    class Closed(io.BytesIO):
        @override
        def write(self, b: object, /) -> int:
            raise BrokenPipeError

    remux = Remux2D(Closed(), {AUDIO}, KEY_PTS)
    remux.feed(source_packets(disc_stream()))
    assert remux.broken


# --- reading a disc: the process as the first stage of a pipeline ----------------

UNIT = 6144


class StreamFile:
    """A .m2ts or .ssif of a fake disc, read in 6144-byte units like bluray.DiscFile
    reads a real one: `data`, then the end of the file. A unit listed in `fail_at`
    is one the drive cannot read even again: what bluray.DiscFile.read_unit()
    raises after its retries."""

    def __init__(self, data: bytes, path: str = "", fail_at: set[int] | None = None) -> None:
        self.data, self.path, self.fail_at = data, path, fail_at or set()
        self.pos = 0

    def seek(self, offset: int) -> None:
        self.pos = offset

    def read_unit(self) -> bytes:
        if self.pos in self.fail_at:
            raise bluray.ReadError(errno.EIO, f"read error in {self.path} at offset {self.pos}")
        unit = self.data[self.pos:self.pos + UNIT]
        self.pos += len(unit)
        return unit

    def close(self) -> None:
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


KEYFRAME = 450_048                   # 45 kHz: disc_stream()'s frames start at 10.0s


class StreamDisc(FakeBluray):
    """FakeBluray's playlists, with every stream file holding `data`; its clips have
    two entry points, at 0 and at the keyframe disc_stream()'s video starts from."""

    def __init__(self, data: bytes, fail_at: set[int] | None = None) -> None:
        super().__init__()
        self.data, self.fail_at = data, fail_at
        self.files: dict[str, StreamFile] = {}

    def read_file(self, path: str) -> bytes:
        if not path.endswith(".clpi"):
            return super().read_file(path)
        dep = path.rsplit("/", 1)[1][:5] in ("00132", "00134")
        return clpi(3_000_000, [(0, 0), (KEYFRAME, 0)], extents=[0],
                    pid=0x1012 if dep else 0x1011)

    def open(self, path: str) -> StreamFile:
        return self.files.setdefault(path, StreamFile(self.data, path, self.fail_at))

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class Stdout:
    """sys.stdout while the reader's `__main__` runs: its bytes are the test's to
    read (pytest's text capture cannot hold them), and it has a file descriptor,
    which pytest's has not."""

    closed = False

    def __init__(self) -> None:
        self.buffer = io.BytesIO()

    def fileno(self) -> int:
        return 7

    def close(self) -> None:
        self.closed = True       # closing pytest's capture would break the other tests


def reader_process(disc: StreamDisc, mode: str, monkeypatch: pytest.MonkeyPatch,
                   playlist: str = "00080") -> tuple[Stdout, Mock, Mock]:
    """What to check once disc_reader.py's `__main__` ran for `disc`: its stdout,
    and the exit's os.dup2 and os.open (the reader points stdout at /dev/null)."""
    fake: Any = types.ModuleType("bluray")

    def open_disc(path: str) -> StreamDisc:
        return disc

    fake.Disc, fake.ReadError = open_disc, bluray.ReadError
    monkeypatch.setitem(sys.modules, "bluray", fake)
    monkeypatch.setattr(sys, "argv", ["disc_reader.py", "/dev/sr0", "--playlist", playlist,
                                      "--start", "0", "--mode", mode])
    monkeypatch.setenv("PYTHONUNBUFFERED", "1")
    stdout = Stdout()
    monkeypatch.setattr(sys, "stdout", stdout)
    dup2, open_ = Mock(), Mock(return_value=99)
    monkeypatch.setattr(os, "dup2", dup2)
    monkeypatch.setattr(os, "open", open_)
    return stdout, dup2, open_


@pytest.mark.parametrize("mode", ["2d", "3d"])
def test_reader_exits_0_after_the_end_of_the_title(monkeypatch: pytest.MonkeyPatch,
                                                   mode: str) -> None:
    """run_2d() and run_3d() closed sys.stdout at the end, and the exit's os.dup2
    then raised ValueError: a Traceback at the end of every pipeline log section
    and exit code 1, so every pipeline that reached its end looked failed (#273)."""
    data = source_packets(disc_stream())
    disc = StreamDisc(data + bytes(-len(data) % UNIT))       # whole units, then EOF
    stdout, dup2, open_ = reader_process(disc, mode, monkeypatch,
                                         "00080" if mode == "2d" else "00070")
    runpy.run_path(disc_reader.__file__, run_name="__main__")   # no exception: exit 0
    open_.assert_called_once_with(os.devnull, os.O_WRONLY)
    dup2.assert_called_once_with(99, 7)                        # stdout was still open
    assert not stdout.closed and disc.closed
    if mode == "2d":
        assert stdout.buffer.getvalue().startswith(b"\x47")     # the filtered TS


NULL_SOURCE_PACKET = b"\x00" * 4 + b"\x47\x1f\xff\x10" + b"\xff" * 184


def read_a_title(monkeypatch: pytest.MonkeyPatch, mode: str, fail_at: set[int],
                start: str = "0") -> int:
    """disc_reader.main() for a 2D (playlist 00080) or 3D (00070) fake title whose
    stream cannot be read at the given offsets: the exit code it raises."""
    data = source_packets(disc_stream())
    end_of_data = (len(data) + UNIT - 1) // UNIT * UNIT
    data += NULL_SOURCE_PACKET * ((end_of_data - len(data)) // 192)
    disc = StreamDisc(data, fail_at)

    def open_disc(path: str) -> StreamDisc:
        return disc

    monkeypatch.setattr(disc_reader, "Disc", open_disc)
    monkeypatch.setattr(sys, "argv", ["disc_reader.py", "/dev/sr0",
                                      "--playlist", "00080" if mode == "2d" else "00070",
                                      "--start", start, "--mode", mode])
    with pytest.raises(SystemExit) as e:
        disc_reader.main()
    return int(cast("int", e.value.code))


@pytest.mark.parametrize(("mode", "clip", "stream", "clock"), [
    # 2D: the last video timestamp forwarded says how far (10.1s); 3D: where the
    # clip was started from, its keyframe (9.9s into the title)
    ("2d", "00200", "BDMV/STREAM/00200.m2ts", "00:00:10"),
    ("3d", "00131", "BDMV/STREAM/SSIF/00131.ssif", "00:00:09")])
def test_a_read_error_ends_the_title_as_a_failure(
        monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], mode: str,
        clip: str, stream: str, clock: str) -> None:
    """A unit the drive cannot read ended the clip exactly like its last one, in
    silence (#273). Now the pipeline log says the clip, the offset and how far
    into the title it is, and the exit is nonzero: a failed stage, which the
    program reports and the player sees as an error, not the end of the movie."""
    data = source_packets(disc_stream())
    spot = (len(data) + UNIT - 1) // UNIT * UNIT        # the first unit past the data
    assert read_a_title(monkeypatch, mode, fail_at={spot}, start="10.01") == 1
    assert (f"disc_reader: read error in {stream} at offset {spot} "
            f"(clip {clip}, {clock} into the title): giving up, the title ends here"
            in capfd.readouterr().err)


def test_a_read_error_before_any_frame_names_the_keyframe(
        monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    """Nothing was forwarded yet: where the clip was started from says how far into
    the title the spot is."""
    assert read_a_title(monkeypatch, "2d", fail_at={0}) == 1
    assert "at offset 0 (clip 00200, 00:00:00 into the title)" in capfd.readouterr().err


# --- stop() on the real reader process: the disc gets closed, on every OS (#356) --------

READER_CHILD = """
import os, runpy, sys, types
sys.path.insert(0, {src!r})
sys.path.insert(0, {tests!r})
import bluray
from builders import source_packets
from test_disc_reader import StreamDisc, StreamFile, disc_stream
from test_ssif_demux import stream as ssif_stream

BIG = 192 * 5000     # one read_unit is bigger than any pipe: the reader blocks in write

class EndlessFile(StreamFile):
    def __init__(self, data, path, marker):
        super().__init__(data, path)
        self.marker, self.marked = marker, False

    def read_unit(self):
        if self.pos >= len(self.data):
            self.pos = 0                                   # an endless disc
        unit = self.data[self.pos:self.pos + BIG]
        self.pos += len(unit)
        if not self.marked:
            self.marked = True
            open(self.marker, "w").write("streaming")     # first unit read: it streams
        return unit

class EndlessDisc(StreamDisc):
    def __init__(self, data, stream_marker, close_marker):
        super().__init__(data)
        self.stream_marker, self.close_marker = stream_marker, close_marker

    def open(self, path):
        return self.files.setdefault(path, EndlessFile(self.data, path, self.stream_marker))

    def close(self):
        super().close()
        open(self.close_marker, "w").write("closed")

if os.environ["MODE"] == "3d":
    # frame 0 has PTS 0, the entry point the reader starts from
    data, playlist, start = ssif_stream(240, start_dts=-3000), "00070", "0"
else:
    # the keyframe at 10.01s has PTS 900096, as disc_stream(900096)'s first frame
    data, playlist, start = source_packets(disc_stream(900_096)) * 200, "00080", "10.01"
disc = EndlessDisc(data, os.environ["STREAM_MARKER"], os.environ["CLOSE_MARKER"])
fake = types.ModuleType("bluray")
fake.ReadError = bluray.ReadError
fake.Disc = lambda path: disc
sys.modules["bluray"] = fake
sys.argv = ["disc_reader.py", "/dev/sr0", "--playlist", playlist, "--start", start,
            "--mode", os.environ["MODE"]]
runpy.run_path(os.path.join({src!r}, "disc_reader.py"), run_name="__main__")
"""


@pytest.mark.parametrize("mode", ["2d", "3d"])
def test_stop_lets_the_real_reader_close_the_disc(tmp_path: Path, mode: str) -> None:
    """#356, the real thing: disc_reader.py as stage 0 of a chain whose next stage
    never reads, stopped mid-stream: the reader must see its output closed, end by
    itself (exit 0) and close the disc (the marker its fake close() writes)."""
    src = Path(disc_reader.__file__).resolve().parent
    script = tmp_path / "reader_child.py"
    script.write_text(READER_CHILD.format(src=str(src), tests=str(Path(__file__).parent)))
    stream_marker, close_marker = tmp_path / "streaming", tmp_path / "closed"
    never_reads = [sys.executable, "-c", "import time; time.sleep(60)"]
    chain = ProcessChain(
        [[sys.executable, str(script)], never_reads],
        env={"MODE": mode, "STREAM_MARKER": str(stream_marker),
             "CLOSE_MARKER": str(close_marker)})
    try:
        deadline = time.monotonic() + 15
        while not stream_marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)              # wait for the reader to stream, not a fixed sleep
        assert stream_marker.exists()    # the reader is streaming (its first unit is read)
        started = time.monotonic()
        chain.stop(5)
        assert time.monotonic() - started < 5
        assert close_marker.exists()                     # the disc was closed
        assert chain.processes[0].returncode == 0        # ended by itself, not killed
        assert chain.processes[1].returncode != 0
    finally:
        chain.stop(5)
