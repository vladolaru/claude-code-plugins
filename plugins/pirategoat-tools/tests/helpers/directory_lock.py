"""Coordinate two real directory-lock users around a paused write."""

import queue
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from review import atomic_io


def contend_during_write(monkeypatch, holder, contender, pause_before_write):
    """Run the contender while the holder is paused inside its write.

    The holder resumes after the kernel denies the contender's lock, or after
    the contender finishes if exclusion is broken. This forces the interleaving
    in the second case. The callbacks and lock calls run in both cases.
    """
    fcntl = atomic_io.fcntl
    if fcntl is None:
        pytest.skip("directory lock contention requires POSIX flock")

    real_flock = fcntl.flock
    holder_progress = queue.Queue()
    contender_progress = threading.Event()
    release_holder = threading.Event()
    holder_finished = threading.Event()
    participant = threading.local()

    def pause():
        if getattr(participant, "role", None) == "holder":
            holder_progress.put("paused")
            release_holder.wait()

    def run(operation, role):
        participant.role = role
        return operation()

    def observe_flock(fd, operation):
        if (
            getattr(participant, "role", None) != "contender"
            or operation != fcntl.LOCK_EX
        ):
            return real_flock(fd, operation)
        try:
            return real_flock(fd, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            contender_progress.set()
            assert holder_finished.wait(timeout=5), "lock holder did not finish"
        # Try the kernel again after the holder finishes so a leaked lock
        # raises in the worker instead of hanging executor shutdown.
        return real_flock(fd, operation | fcntl.LOCK_NB)

    def note_holder_finished(_future):
        holder_finished.set()
        holder_progress.put("finished")

    pause_before_write(pause)
    monkeypatch.setattr(fcntl, "flock", observe_flock)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(run, holder, "holder")
        first.add_done_callback(note_holder_finished)
        try:
            if holder_progress.get(timeout=5) == "finished":
                first.result()
                pytest.fail("lock holder never reached the write")
            second = workers.submit(run, contender, "contender")
            second.add_done_callback(lambda _: contender_progress.set())
            assert contender_progress.wait(timeout=5), (
                "contender neither reached a held lock nor finished"
            )
        except queue.Empty:
            pytest.fail("lock holder did not reach the write")
        finally:
            release_holder.set()

    return first.result(), second
