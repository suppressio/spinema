"""procchain.py — chain subprocess stages like a shell pipe (`a | b | c`), but
from Python, with no shell and no process group: one subprocess.Popen per
stage, each stage's stdout wired into the next one's stdin. The same on Linux,
Windows and macOS (no os.killpg, no job object): stopping ends every process
in the list this module keeps, straight from Python — every stage after the
first at once, so stage 0's output is closed and it can end by itself and
clean up what it holds (the disc), a SIGKILL only for what does not end.

`failed()` mirrors bash's `pipefail`: a stage that exits nonzero fails the
whole chain even once a later stage has gone on to read its (truncated)
output and exited 0 itself, which naive piping would otherwise hide.
"""
import contextlib
import logging
import os
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path
from typing import IO, Any

log = logging.getLogger("bd3d_fs")
KILL_WAIT = 5      # seconds killed stages get to exit (library.py has its own, for Generator)
CLOSE_GRACE = 2.0  # seconds stage 0 gets to end by itself once the later stages are killed (#356)


def _stage_name(argv: Sequence[str]) -> str:
    """A stage as the log names it: the script an interpreter runs (disc_reader.py,
    dvd_reader.py), else its program (ffmpeg, edge264mvc_test)."""
    script = next((a for a in argv if a.endswith(".py")), None)
    return Path(script if script is not None else argv[0]).name


class ProcessChain:
    """`stages`: one argv per stage, stage 0 first. `env`: extra variables over
    `os.environ`, for every stage (only disc_reader.py reads them; the rest
    ignore what they don't know). `stderr`: where every stage's standard error
    goes, shared, as when bash's own pipe stages all inherit one fd."""

    def __init__(self, stages: Sequence[Sequence[str]], *, env: dict[str, str] | None = None,
                 stderr: IO[Any] | int | None = None) -> None:
        if not stages:
            raise ValueError("a chain needs at least one stage")
        full_env = {**os.environ, **env} if env else None
        self.processes: list[subprocess.Popen[bytes]] = []
        upstream: IO[bytes] | None = None
        try:
            for argv in stages:
                # start_new_session: a Ctrl+C in the terminal goes to the program,
                # which stops its pipelines itself (POSIX; ignored on Windows)
                proc = subprocess.Popen(
                    list(argv), stdin=upstream if upstream is not None else subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=stderr, env=full_env,
                    start_new_session=True,
                )
                self.processes.append(proc)  # first: whatever fails next, stop() reaches it
                if upstream is not None:
                    upstream.close()  # the child inherited it already
                upstream = proc.stdout
        except BaseException:
            # a stage that cannot start (its program missing) must not leave the
            # earlier ones running, with nothing left to stop them
            if upstream is not None:
                upstream.close()
            self.stop(KILL_WAIT)
            raise
        if upstream is None:
            raise RuntimeError("the chain has no output pipe")
        self.stdout = upstream
        self.names = [_stage_name(argv) for argv in stages]   # one per stage, in order

    def failed(self) -> bool:
        return any(p.poll() not in (None, 0) for p in self.processes)

    def exit_codes(self) -> list[int | None]:
        """How each stage ended, in chain order: None while it runs, a negative
        code for the signal that killed it. Only meaningful once they exited
        (finish()) or were stopped."""
        return [p.poll() for p in self.processes]

    def failures(self) -> list[tuple[str, int]]:
        """(name, exit code) of each stage that ended nonzero, in chain order: what
        a failed pipeline's warning says (#273)."""
        return [(name, code) for name, code in zip(self.names, self.exit_codes(), strict=True)
                if code not in (None, 0)]

    def finish(self, timeout: float) -> bool:
        """Once the output reached EOF: wait up to `timeout` in all for every stage
        to exit, then say whether one failed (pipefail). An earlier stage can close
        its output before it exits with an error, so polling it right after the last
        stage exits could miss that. A stage still running at the deadline is not
        counted as failed, and is left to stop()."""
        deadline = time.monotonic() + timeout
        for p in self.processes:
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.wait(max(0.0, deadline - time.monotonic()))
        return self.failed()

    def stop(self, timeout: float) -> None:
        """End the chain: kill every stage after the first at once, so stage 0 sees
        its output closed and gets up to min(CLOSE_GRACE, timeout) to end by itself
        and clean up what it holds (the disc, #356); then kill whatever is still
        running and wait up to `timeout` for each. A chain of one stage is killed at
        once: nobody closes its output. The last wait must not hang an eject or the
        exit on a process stuck in the kernel (a drive that does not answer)."""
        if not self.processes:
            return
        for p in self.processes[1:]:
            if p.poll() is None:
                with contextlib.suppress(OSError):
                    p.kill()
        if len(self.processes) > 1:
            # stage 0's output is closed now (EOF or EPIPE on its next write):
            # it may end by itself, cleaning up what it holds
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.processes[0].wait(min(CLOSE_GRACE, timeout))
        # last resort: kill whatever is still running
        for p in self.processes:
            if p.poll() is None:
                with contextlib.suppress(OSError):
                    p.kill()
        for p in self.processes:
            try:
                p.wait(timeout)
            except subprocess.TimeoutExpired:
                log.warning("%s: did not exit %ds after being killed: left behind",
                            p.args, timeout)
