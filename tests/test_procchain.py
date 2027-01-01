"""procchain.ProcessChain: chaining stages without a shell, pipefail semantics
(failed()) and stopping every process in the chain without a process group."""
import logging
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest

import procchain
from procchain import ProcessChain

CAT = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"]
# exits at once without reading or writing: the chain's output reaches EOF for sure,
# on every OS, while the stages before it may still be running
QUIT = [sys.executable, "-c", "pass"]

SRC = Path(procchain.__file__).resolve().parent


def _cleaner(marker: Path) -> list[str]:
    """A stage of disc_reader.py's shape: writes until its output is closed, then
    writes `marker`, points stdout at /dev/null and exits 0. It writes through
    osplatform.stage_output(), so it also works on Windows, where a write to a pipe
    with no reader raises OSError(EINVAL), not BrokenPipeError (#356)."""
    return [sys.executable, "-c", (
        "import os, sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "from osplatform import stage_output\n"
        "out = stage_output()\n"
        "try:\n"
        "    while True:\n"
        "        out.write(b'x' * 65536)\n"
        "        out.flush()\n"
        "except BrokenPipeError:\n"
        f"    open({str(marker)!r}, 'w').write('closed')\n"
        "    os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())\n"
        "    sys.exit(0)\n"
    )]


def test_stdout_flows_through_every_stage() -> None:
    chain = ProcessChain([
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'hello')"],
        CAT,
        CAT,
    ])
    try:
        assert chain.stdout.read() == b"hello"
        assert chain.processes[-1].wait(5) == 0
    finally:
        chain.stop(5)


def test_single_stage() -> None:
    chain = ProcessChain([[sys.executable, "-c", "print('ok')"]])
    try:
        assert chain.stdout.read().strip() == b"ok"
    finally:
        chain.stop(5)


def test_empty_chain_is_rejected() -> None:
    with pytest.raises(ValueError, match="at least one stage"):
        ProcessChain([])


def test_env_reaches_every_stage() -> None:
    code = "import os, sys; sys.stdout.write(os.environ.get('SPINEMA_TEST', '?'))"
    chain = ProcessChain([[sys.executable, "-c", code]], env={"SPINEMA_TEST": "yes"})
    try:
        assert chain.stdout.read() == b"yes"
    finally:
        chain.stop(5)


def test_a_stage_failing_fails_the_chain() -> None:
    """pipefail: stage 0 fails; stage 1 still reads its (empty) output to a clean
    exit, which naive piping would read as the whole chain having succeeded."""
    chain = ProcessChain([
        [sys.executable, "-c", "import sys; sys.exit(1)"],
        CAT,
    ])
    try:
        assert chain.stdout.read() == b""
        chain.processes[-1].wait(5)
        assert chain.processes[-1].returncode == 0        # the last stage itself is fine
        assert chain.failed()
    finally:
        chain.stop(5)


def test_failures_name_each_failed_stage_and_its_exit_code(tmp_path: Path) -> None:
    """What a failed pipeline's warning says (#273): the stage, by the name a
    person knows it by (the script an interpreter runs, else the program), and
    how it ended. The stage that read the failed one's output to a clean exit is
    not one of them."""
    script = tmp_path / "disc_reader.py"
    script.write_text("import sys\nsys.exit(2)\n")
    chain = ProcessChain([[sys.executable, str(script)], CAT])
    try:
        assert chain.stdout.read() == b""
        assert chain.finish(5) is True
        assert chain.names == ["disc_reader.py", Path(sys.executable).name]
        assert chain.failures() == [("disc_reader.py", 2)]
        assert chain.exit_codes() == [2, 0]
    finally:
        chain.stop(5)


@pytest.mark.skipif(sys.platform == "win32", reason="a stage killed by a signal is POSIX")
def test_a_killed_stage_is_a_failure_with_its_signal() -> None:
    """Killing a pipeline's ffmpeg by hand (the check of #273 on a real disc): the
    warning says it was killed, and by which signal."""
    killed = [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"]
    chain = ProcessChain([killed, QUIT])
    try:
        assert chain.stdout.read() == b""
        assert chain.finish(5) is True
        assert chain.failures() == [(Path(sys.executable).name, -signal.SIGTERM)]
    finally:
        chain.stop(5)


def test_a_successful_chain_has_not_failed() -> None:
    chain = ProcessChain([CAT, CAT])
    try:
        chain.stdout.read()
        for p in chain.processes:
            p.wait(5)
        assert not chain.failed()
    finally:
        chain.stop(5)


def test_stop_kills_every_process() -> None:
    sleepy = [sys.executable, "-c", "import time; time.sleep(60)"]
    chain = ProcessChain([sleepy, sleepy])
    started = time.monotonic()
    chain.stop(5)
    assert time.monotonic() - started < 5                 # killed, not waited out
    assert all(p.poll() is not None for p in chain.processes)


@pytest.mark.parametrize("later_stages", [1, 2])
def test_stop_lets_the_first_stage_end_by_itself_when_its_output_is_closed(
        tmp_path: Path, later_stages: int) -> None:
    """#356: stop() kills every stage after the first at once, so stage 0 sees
    its output closed and gets the grace to end by itself, cleaning up what it
    holds (disc_reader closes the disc, which ends libmmbd's makemkvcon helper).
    A later stage that never reads must not keep stage 0 blocked on its pipe."""
    marker = tmp_path / "cleaned-up"
    sleepy = [sys.executable, "-c", "import time; time.sleep(60)"]   # never reads its input
    chain = ProcessChain([_cleaner(marker), *([sleepy] * later_stages)])
    started = time.monotonic()
    chain.stop(5)
    assert marker.read_text() == "closed"               # it got the time to clean up
    assert chain.processes[0].returncode == 0           # ended by itself, not killed
    assert all(p.poll() is not None for p in chain.processes)
    assert time.monotonic() - started < 5


def test_stop_of_a_one_stage_chain_does_not_wait_the_grace() -> None:
    """A chain of one stage (the loading animation's ffmpeg) has nobody closing its
    output: it is killed at once, with no grace (#356)."""
    sleepy = [sys.executable, "-c", "import time; time.sleep(60)"]
    chain = ProcessChain([sleepy])
    started = time.monotonic()
    chain.stop(5)
    assert time.monotonic() - started < procchain.CLOSE_GRACE
    assert chain.processes[0].poll() is not None


def test_stop_kills_a_stage_that_does_not_end_within_the_grace() -> None:
    """#356: a stage that never looks at its output (stuck on a drive read) is
    killed after the grace, and stop() still returns within the timeout."""
    sleepy = [sys.executable, "-c", "import time; time.sleep(60)"]
    chain = ProcessChain([sleepy, sleepy])
    started = time.monotonic()
    chain.stop(2)
    assert time.monotonic() - started < 2 + procchain.CLOSE_GRACE   # grace, then killed
    assert all(p.poll() is not None for p in chain.processes)
    assert chain.processes[0].returncode != 0           # killed, not exited by itself


def test_stop_does_not_hang_on_a_stuck_process(caplog: pytest.LogCaptureFixture) -> None:
    """A process stuck on the drive (uninterruptible sleep) survives SIGKILL:
    stop() still returns, and logs that one was left behind."""
    chain = object.__new__(ProcessChain)
    proc = Mock(pid=4242, args=["ffmpeg"])
    proc.poll.return_value = None
    proc.wait.side_effect = subprocess.TimeoutExpired(["ffmpeg"], 5)
    chain.processes = [proc]
    caplog.set_level(logging.WARNING, logger="bd3d_fs")
    chain.stop(5)
    proc.kill.assert_called_once()
    proc.wait.assert_called_once_with(5)
    assert "did not exit 5s after being killed" in caplog.text


def test_a_stage_that_cannot_start_leaves_no_process_behind(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """A stage whose program is missing raises from Popen: the stages already
    started must not be left running (stage 0 holding the drive, forever)."""
    started: list[subprocess.Popen[bytes]] = []
    real_popen = subprocess.Popen

    def recording_popen(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:  # noqa: ANN401
        proc = cast("subprocess.Popen[bytes]", real_popen(*args, **kwargs))
        started.append(proc)
        return proc

    monkeypatch.setattr(procchain.subprocess, "Popen", recording_popen)
    sleepy = [sys.executable, "-c", "import time; time.sleep(60)"]
    with pytest.raises(FileNotFoundError):
        ProcessChain([sleepy, ["/no/such/program-spinema-test"]])
    assert len(started) == 1
    assert started[0].poll() is not None                  # killed and reaped


def test_finish_sees_an_early_stage_failing_after_the_last_one_exited() -> None:
    """The last stage exits at once (the chain's output reaches EOF) while stage 0
    is still running, and only then exits 1: waiting for the last stage alone and
    polling the rest would miss that failure."""
    late_failure = [sys.executable, "-c", "import sys, time; time.sleep(0.5); sys.exit(1)"]
    chain = ProcessChain([late_failure, QUIT])
    try:
        assert chain.stdout.read() == b""
        assert chain.finish(5) is True
    finally:
        chain.stop(5)


def test_finish_is_bounded_when_a_stage_does_not_exit() -> None:
    """The output reached EOF but a stage is still alive (stuck on the drive)."""
    lingering = [sys.executable, "-c", "import time; time.sleep(60)"]
    chain = ProcessChain([lingering, QUIT])
    try:
        assert chain.stdout.read() == b""
        started = time.monotonic()
        assert chain.finish(0.5) is False                 # still running: not a failure
        assert time.monotonic() - started < 3
    finally:
        chain.stop(5)


def test_finish_of_a_successful_chain() -> None:
    chain = ProcessChain([CAT, CAT])
    try:
        chain.stdout.read()
        assert chain.finish(5) is False
    finally:
        chain.stop(5)


def test_stages_run_in_their_own_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """As before the chain left bash: a Ctrl+C in the terminal reaches the program,
    which stops its pipelines itself, not every ffmpeg straight away."""
    kwargs_seen: list[dict[str, Any]] = []
    real_popen = subprocess.Popen

    def recording_popen(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:  # noqa: ANN401
        kwargs_seen.append(kwargs)
        return cast("subprocess.Popen[bytes]", real_popen(*args, **kwargs))

    monkeypatch.setattr(procchain.subprocess, "Popen", recording_popen)
    chain = ProcessChain([CAT])
    chain.stop(5)
    assert kwargs_seen[0]["start_new_session"] is True
