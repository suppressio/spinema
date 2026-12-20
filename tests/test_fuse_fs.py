"""fuse_fs.py: Bd3dFS, the thin FUSE adapter over a Tree library.py builds —
getattr/readdir/open/read/statfs by path, that a read failing on one file does
not take the program down, and a real mount on libfuse3 when /dev/fuse is
usable (mount, two readers at once, unmount with a file still open)."""
import ctypes
import errno
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

try:
    import fuse_fs
except (ImportError, OSError) as e:      # no libfuse3, or no WinFsp (mfusepy: OSError)
    pytest.skip(f"no FUSE here: {e}", allow_module_level=True)
import osplatform
from fuse_fs import Bd3dFS
from library import SidecarFile
from test_library import DiscSource, make_library, movies
from tree import ROOT_ID, Tree, current_reader

# through fuse_fs: it picks libfuse3 before mfusepy is first imported
mfusepy = fuse_fs.mfusepy


def fi(flags: int = os.O_RDONLY) -> Any:  # noqa: ANN401  what mfusepy hands open() with raw_fi
    return SimpleNamespace(flags=flags, fh=0, direct_io=0)


def errno_of(call: Any) -> int:  # noqa: ANN401
    with pytest.raises(mfusepy.FuseOSError) as e:
        call()
    return e.value.errno or 0


@pytest.fixture
def context(monkeypatch: pytest.MonkeyPatch) -> None:
    # open() asks libfuse who is calling: outside a request there is nobody
    monkeypatch.setattr(mfusepy, "fuse_get_context", lambda: (0, 0, os.getpid()))


@pytest.mark.usefixtures("context")
def test_file_system_operations(tmp_path: Path) -> None:
    tree, lib = make_library(tmp_path, audio_files="single", sub_langs=[])
    fs = Bd3dFS(tree)
    source = DiscSource(str(tmp_path / "d"))
    source.sidecars = [(".srt", str(tmp_path / "x.srt"))]
    (tmp_path / "x.srt").write_text("hello")
    lib.add(source)
    movie = movies(tree)[0]
    sidecar = next(e for e in tree.files() if isinstance(e, SidecarFile))

    attr = fs.getattr("/Blu-ray/Movie.ts")
    assert attr["st_size"] == movie.size and attr["st_mode"] & 0o777 == 0o444
    assert attr["st_ino"] == movie.inode
    assert fs.getattr("/Blu-ray")["st_mode"] & 0o040000
    assert fs.getattr("/")["st_ino"] == ROOT_ID
    assert errno_of(lambda: fs.getattr("/Blu-ray/missing.ts")) == errno.ENOENT
    # a name that is not UTF-8 reaches us with surrogates: not found
    assert errno_of(lambda: fs.getattr("/Blu-ray/Movie\udcff.ts")) == errno.ENOENT
    # every entry comes with its inode: with use_ino a names-only listing is an
    # EMPTY directory on macFUSE (#290); "." and ".." are the folder and its parent
    listing = fs.readdir("/Blu-ray", 0)
    assert [name for name, _attrs, _offset in listing] == [".", "..", "Movie.ts", "Movie.srt"]
    inodes = {name: attrs["st_ino"] for name, attrs, _offset in listing}
    assert inodes["Movie.ts"] == movie.inode and inodes["Movie.srt"] == sidecar.inode
    assert inodes["."] == fs.getattr("/Blu-ray")["st_ino"] and inodes[".."] == ROOT_ID
    assert all(attrs["st_mode"] and offset == 0 for _name, attrs, offset in listing)
    assert errno_of(lambda: fs.readdir("/Blu-ray/Movie.ts", 0)) == errno.ENOTDIR
    # movies bypass the page cache (their bytes can change), subtitles do not
    f = fi()
    fs.open("/Blu-ray/Movie.ts", f)
    assert f.direct_io == 1
    f = fi()
    fs.open("/Blu-ray/Movie.srt", f)
    assert f.direct_io == 0
    assert errno_of(lambda: fs.open("/Blu-ray/Movie.ts", fi(os.O_WRONLY))) == errno.EROFS
    assert errno_of(lambda: fs.open("/Blu-ray", fi())) == errno.EISDIR
    assert fs.read("/Blu-ray/Movie.srt", 100, 0, f) == b"hello"
    fs.release("/Blu-ray/Movie.srt", f)
    assert errno_of(lambda: fs.read("/Blu-ray/Movie.srt", 10, 0, f)) == errno.EIO  # closed
    assert errno_of(lambda: fs.read("/x", 10, 0, SimpleNamespace(fh=12345))) == errno.EIO
    s = fs.statfs("/")
    assert s["f_bavail"] == 0 and s["f_blocks"] >= movie.size // s["f_frsize"]
    assert sidecar.size == 5


@pytest.mark.usefixtures("context")
def test_a_read_of_an_ejected_file_is_an_io_error(tmp_path: Path) -> None:
    tree, lib = make_library(tmp_path, audio_files="single", sub_langs=[])
    fs = Bd3dFS(tree)
    lib.add(DiscSource(str(tmp_path / "d")))
    movie = movies(tree)[0]
    f = fi()
    fs.open("/Blu-ray/Movie.ts", f)
    tree.remove(movie)
    assert errno_of(lambda: fs.read("/Blu-ray/Movie.ts", 10, 0, f)) == errno.EIO


@pytest.mark.usefixtures("context")
def test_a_failing_read_does_not_stop_the_program(tmp_path: Path,
                                                   caplog: pytest.LogCaptureFixture) -> None:
    tree, lib = make_library(tmp_path, audio_files="single", sub_langs=[])
    fs = Bd3dFS(tree)
    lib.add(DiscSource(str(tmp_path / "d")))
    movie = movies(tree)[0]

    def broken(offset: int, size: int) -> bytes:
        raise OSError("no navigation pack at sector 35546")

    movie.read = broken  # type: ignore[method-assign]
    f = fi()
    fs.open("/Blu-ray/Movie.ts", f)
    assert errno_of(lambda: fs.read("/Blu-ray/Movie.ts", 10, 0, f)) == errno.EIO
    assert "read at 0 failed" in caplog.text and "navigation pack" in caplog.text

    def crashing(offset: int, size: int) -> bytes:
        raise ValueError("a bug")

    movie.read = crashing  # type: ignore[method-assign]
    assert errno_of(lambda: fs.read("/Blu-ray/Movie.ts", 10, 0, f)) == errno.EIO


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc, which only Linux has")
@pytest.mark.usefixtures("context")
def test_a_read_names_the_process_that_opened_the_file(tmp_path: Path) -> None:
    # read() gets no request context: who opened the handle is remembered (#78)
    tree, lib = make_library(tmp_path, audio_files="single", sub_langs=[])
    fs = Bd3dFS(tree)
    lib.add(DiscSource(str(tmp_path / "d")))
    movie = movies(tree)[0]
    seen: list[str] = []

    def read(offset: int, size: int) -> bytes:
        seen.append(current_reader())
        return b"x"

    movie.read = read  # type: ignore[method-assign]
    f = fi()
    fs.open("/Blu-ray/Movie.ts", f)
    # read in another thread, as libfuse does: still named after the process
    t = threading.Thread(target=fs.read, args=("/Blu-ray/Movie.ts", 1, 0, f))
    t.start()
    t.join()
    with open(f"/proc/{os.getpid()}/comm") as comm:
        assert seen == [f"pid {os.getpid()} ({comm.read().strip()})"]
    assert current_reader() == "an unknown reader"


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc, which only Linux has")
def test_the_reader_keeps_the_whole_smbd_title(tmp_path: Path) -> None:
    # smbd's name stops at 15 characters ("smbd[192.168.68"), cutting the client's IP
    title = "smbd: client [192.168.68.65]"
    smbd = tmp_path / "smbd[192.168.68.65]"
    smbd.symlink_to("/bin/cat")
    cmd = ["bash", "-c", f'exec -a "{title}" "{smbd}"']
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as p:
        try:
            expected = f"pid {p.pid} ({title})"
            got = ""
            for _ in range(500):  # until bash has exec'd cat and its argv is set
                got = fuse_fs._process(p.pid)  # pyright: ignore[reportPrivateUsage]
                if got == expected:
                    break
                time.sleep(0.01)
            assert got == expected
        finally:
            p.kill()


@pytest.mark.usefixtures("context")
def test_two_opens_of_a_file_have_their_own_handles(tmp_path: Path) -> None:
    # Samba opens a file many times: closing one must not break the others
    tree, lib = make_library(tmp_path, audio_files="single", sub_langs=[])
    fs = Bd3dFS(tree)
    source = DiscSource(str(tmp_path / "d"))
    source.sidecars = [(".srt", str(tmp_path / "x.srt"))]
    (tmp_path / "x.srt").write_text("hello")
    lib.add(source)
    a, b = fi(), fi()
    fs.open("/Blu-ray/Movie.srt", a)
    fs.open("/Blu-ray/Movie.srt", b)
    assert a.fh != b.fh
    fs.release("/Blu-ray/Movie.srt", a)
    assert fs.read("/Blu-ray/Movie.srt", 100, 0, b) == b"hello"


def test_init_sets_up_libfuse(monkeypatch: pytest.MonkeyPatch) -> None:
    fs = Bd3dFS(Tree())
    exited: list[int | None] = []

    def fuse_exit(ptr: ctypes.c_void_p) -> None:
        exited.append(ptr.value)

    fake = SimpleNamespace(
        fuse_get_context=lambda: SimpleNamespace(contents=SimpleNamespace(fuse=1234)),
        fuse_exit=fuse_exit,
    )
    monkeypatch.setattr(fuse_fs, "_libfuse", fake)
    assert not fs.end_loop()                    # not mounted yet
    # mfusepy calls it on FUSE 2 too (WinFsp), with no config: the options
    # are given to mfusepy.FUSE() instead, the same on every platform
    fs.init_with_config(None, None)
    assert fs.mounted.is_set()
    assert fs.end_loop() and exited == [1234]
    fs.destroy("/")
    assert not fs.end_loop() and exited == [1234]    # never after libfuse freed it


@pytest.mark.usefixtures("context")
def test_the_times_reach_libfuse(tmp_path: Path) -> None:
    # mfusepy reads st_mtime & co. (in ns with use_ns): other keys are dropped
    tree, lib = make_library(tmp_path, audio_files="single", sub_langs=[])
    fs = Bd3dFS(tree)
    lib.add(DiscSource(str(tmp_path / "d")))
    movie = movies(tree)[0]
    movie.mtime_ns = 1_700_000_000_123_456_789
    st = mfusepy.c_stat()
    mfusepy.set_st_attrs(st, fs.getattr("/Blu-ray/Movie.ts"), use_ns=True)  # pyright: ignore[reportUnknownMemberType]
    assert (st.st_mtimespec.tv_sec, st.st_mtimespec.tv_nsec) == (1_700_000_000, 123_456_789)
    assert st.st_size == movie.size and st.st_ino == movie.inode


@pytest.mark.usefixtures("context")
def test_an_open_file_keeps_its_own_attributes(tmp_path: Path) -> None:
    # the disc is swapped while Samba holds the old file open: fstat() on it
    # must not describe the new disc's file at the same path
    tree, lib = make_library(tmp_path, audio_files="single", sub_langs=[])
    fs = Bd3dFS(tree)
    lib.add(DiscSource(str(tmp_path / "d")))
    old = movies(tree)[0]
    f = fi()
    fs.open("/Blu-ray/Movie.ts", f)
    assert fs.getattr("/Blu-ray/Movie.ts", f)["st_ino"] == old.inode
    tree.remove(old)
    lib.add(DiscSource(str(tmp_path / "d")))
    new = movies(tree)[0]
    assert new.inode != old.inode
    assert errno_of(lambda: fs.getattr("/Blu-ray/Movie.ts", f)) == errno.ENOENT
    assert fs.getattr("/Blu-ray/Movie.ts")["st_ino"] == new.inode     # by path: the new one
    assert errno_of(lambda: fs.getattr(None)) == errno.ENOENT


def test_mount_options_are_the_same_everywhere(monkeypatch: pytest.MonkeyPatch) -> None:
    # tree ids as inode numbers, short caches (discs come and go), files owned
    # by the user who mounts: as mount options, which libfuse3 and WinFsp
    # both read (WinFsp drops entry_timeout and use_ino)
    fuse = Mock()
    monkeypatch.setattr(fuse_fs.mfusepy, "FUSE", fuse)
    fuse_fs._Mount(Bd3dFS(Tree()), "/mnt")._run()
    options = fuse.call_args.kwargs
    assert (options["attr_timeout"], options["entry_timeout"], options["use_ino"]) == (5, 5, True)
    assert (options["uid"], options["gid"]) == osplatform.fuse_owner()
    assert options["ro"] and options["raw_fi"]


def test_attributes_leave_the_owner_to_the_mount_options() -> None:
    # os.getuid() does not exist on Windows: the owner is a mount option
    fs = Bd3dFS(Tree())
    assert not {"st_uid", "st_gid"} & fs.getattr("/").keys()


def test_mount_waits_for_the_mount_point(monkeypatch: pytest.MonkeyPatch,
                                         tmp_path: Path) -> None:
    # WinFsp calls init before its folder is there: mount() must not return
    # (and the program say "mounted") while a reader would find nothing
    mount = tmp_path / "Disks"
    release = threading.Event()

    def fake_fuse(fs: Bd3dFS, mount_point: str, **_: object) -> None:
        fs.init_with_config(None, None)
        time.sleep(0.3)
        Path(mount_point).mkdir()
        release.wait(10)

    monkeypatch.setattr(fuse_fs, "_libfuse", SimpleNamespace(
        fuse_get_context=lambda: SimpleNamespace(contents=SimpleNamespace(fuse=1))))
    monkeypatch.setattr(fuse_fs.mfusepy, "FUSE", fake_fuse)
    monkeypatch.setattr(fuse_fs, "_mounted", None)
    try:
        fuse_fs.mount(Tree(), str(mount))
        assert mount.is_dir()
    finally:
        release.set()


def test_mount_fails_when_the_mount_point_never_appears(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    release = threading.Event()

    def fake_fuse(fs: Bd3dFS, mount_point: str, **_: object) -> None:
        fs.init_with_config(None, None)
        release.wait(10)

    monkeypatch.setattr(fuse_fs, "_libfuse", SimpleNamespace(
        fuse_get_context=lambda: SimpleNamespace(contents=SimpleNamespace(fuse=1))))
    monkeypatch.setattr(fuse_fs.mfusepy, "FUSE", fake_fuse)
    monkeypatch.setattr(fuse_fs, "MOUNT_WAIT", 0.2)
    monkeypatch.setattr(fuse_fs, "_mounted", None)
    try:
        with pytest.raises(SystemExit, match="the folder did not appear"):
            fuse_fs.mount(Tree(), str(tmp_path / "Disks"))
    finally:
        release.set()


def test_serve_fails_when_libfuse_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    # libfuse ending on an error after the mount must fail the program, not
    # look like an unmount from outside
    m = fuse_fs._Mount(Bd3dFS(Tree()), "/nowhere")  # pyright: ignore[reportPrivateUsage]
    m.error = RuntimeError(1)
    monkeypatch.setattr(fuse_fs, "_mounted", m)    # its thread never started: not alive
    with pytest.raises(RuntimeError):
        fuse_fs.serve(threading.Event())
    m.error = None
    fuse_fs.serve(threading.Event())                # unmounted from outside: just returns


def _fuse_usable() -> bool:
    # the program mounts with allow_other (smbd reads as another user), which
    # a normal user may only do with user_allow_other in /etc/fuse.conf
    try:
        conf = Path("/etc/fuse.conf").read_text()
    except OSError:
        return False
    return (shutil.which("fusermount3") is not None
            and os.access("/dev/fuse", os.R_OK | os.W_OK)
            and any(line.strip() == "user_allow_other" for line in conf.splitlines()))


MOUNT_SCRIPT = """
import os, sys, threading, time
sys.path[:0] = [{src!r}, {tests!r}]
import fuse_fs
from library import SidecarFile
from tree import ROOT_ID, Tree

class Slow(SidecarFile):
    def read(self, offset, size):
        time.sleep(0.2)                       # a disc-speed backend
        return super().read(offset, size)

tree = Tree()
for name in ("a", "b"):
    tree.add(Slow(tree.new_id(), name, {data!r}, ROOT_ID))
fuse_fs.mount(tree, {mount!r})
stop = threading.Event()
serving = threading.Thread(target=fuse_fs.serve, args=(stop,))
serving.start()
print("mounted", flush=True)
sys.stdin.readline()
stop.set()
serving.join()
fuse_fs.unmount()
print("unmounted", os.path.ismount({mount!r}), flush=True)
"""

READER = ("import sys, time; t = time.monotonic(); open(sys.argv[1], 'rb').read(); "
          "print(time.monotonic() - t)")


@pytest.mark.skipif(not _fuse_usable(), reason="needs /dev/fuse, fusermount3 and user_allow_other")
def test_a_real_mount(tmp_path: Path) -> None:
    # in a process of its own, as the program runs it; the readers are other
    # processes, as smbd is
    data = tmp_path / "data"
    data.write_bytes(b"x" * 4096)
    mount = tmp_path / "mnt"
    mount.mkdir()
    src = str(Path(fuse_fs.__file__).parent)
    code = MOUNT_SCRIPT.format(src=src, tests=str(Path(__file__).parent), data=str(data),
                               mount=str(mount))
    server = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True)
    try:
        assert server.stdout is not None and server.stdin is not None
        assert server.stdout.readline().strip() == "mounted"
        assert sorted(os.listdir(mount)) == ["a", "b"]
        assert (mount / "a").stat().st_size == 4096
        if sys.platform != "win32":
            assert (mount / "a").stat().st_uid == os.getuid()   # the uid= mount option
        # two readers at once are served at once, not one after the other
        readers = [subprocess.Popen([sys.executable, "-c", READER, str(mount / n)],
                                    stdout=subprocess.PIPE, text=True) for n in ("a", "b")]
        took = [float(r.communicate(timeout=20)[0]) for r in readers]
        assert min(took) >= 0.2
        assert max(took) < 0.2 * 2                 # one after the other would take 0.4 s
        # a file still open (Samba keeps them open) does not hold the unmount
        holder = (mount / "a").open("rb")
        try:
            out, _ = server.communicate("\n", timeout=30)
        finally:
            holder.close()
        assert out.strip().endswith("unmounted False")
        assert not os.path.ismount(mount)
    finally:
        if server.poll() is None:
            server.kill()
            subprocess.run(["fusermount3", "-u", "-z", str(mount)], check=False)


def _running_mount(monkeypatch: pytest.MonkeyPatch, ends_on: threading.Event) -> Any:  # noqa: ANN401
    """A _Mount whose loop thread is alive until `ends_on` is set, with a file system
    that records end_loop()."""
    m = fuse_fs._Mount(Bd3dFS(Tree()), "/mnt/Disks")  # pyright: ignore[reportPrivateUsage]
    m.thread = threading.Thread(target=ends_on.wait, daemon=True)
    m.thread.start()
    m.fs.end_loop = Mock(return_value=True)  # type: ignore[method-assign]
    monkeypatch.setattr(fuse_fs, "_mounted", m)
    return m


def test_unmount_on_macos_unmounts_the_volume_and_nothing_else(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """macFUSE (#296): the loop ends when the volume is unmounted. fuse_exit and a
    request to wake it took 120 s, and with the exit flag set `umount` itself hung
    (macOS 14, macFUSE 5.5): neither is done."""
    ends_on = threading.Event()
    m = _running_mount(monkeypatch, ends_on)
    unmounted: list[str] = []

    def force_unmount(mount_point: str) -> None:
        unmounted.append(mount_point)
        ends_on.set()                     # the loop ends once the volume is gone

    lookups = Mock()
    monkeypatch.setattr(osplatform, "fuse_loop_ends_by_unmount", lambda: True)
    monkeypatch.setattr(osplatform, "force_unmount", force_unmount)
    monkeypatch.setattr(fuse_fs, "os", SimpleNamespace(
        path=SimpleNamespace(join=os.path.join, exists=lookups)))   # only fuse_fs sees it
    fuse_fs.unmount()
    assert unmounted == ["/mnt/Disks"]
    m.fs.end_loop.assert_not_called()
    lookups.assert_not_called()


def test_unmount_elsewhere_ends_the_loop_with_a_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """libfuse3 and WinFsp see the exit flag with the next request: one is sent, and
    nothing is unmounted while the loop stops by itself."""
    ends_on = threading.Event()
    m = _running_mount(monkeypatch, ends_on)
    unmounted = Mock()

    def lookup(path: str) -> bool:
        ends_on.set()
        return False

    monkeypatch.setattr(osplatform, "fuse_loop_ends_by_unmount", lambda: False)
    monkeypatch.setattr(osplatform, "force_unmount", unmounted)
    monkeypatch.setattr(fuse_fs, "os", SimpleNamespace(
        path=SimpleNamespace(join=os.path.join, exists=lookup)))    # only fuse_fs sees it
    fuse_fs.unmount()
    m.fs.end_loop.assert_called_once_with()
    unmounted.assert_not_called()
