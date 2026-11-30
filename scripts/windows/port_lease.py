"""Coordinate Windows service and operator lifetimes with kernel file locks."""
from contextlib import ExitStack, contextmanager
import errno
import os
from pathlib import Path
import subprocess
import time


def _lease(path):
    import msvcrt

    handle = path.open("a+b")
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as error:
        handle.close()
        if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise
        return None
    return handle


def _stop_task(task):
    executable = Path(os.environ["SystemRoot"]) / "System32" / "schtasks.exe"
    subprocess.run([str(executable), "/End", "/TN", task], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=10, check=True)


@contextmanager
def coordinated(root, operator=False, task=None):
    """Hold the listener lease in the actual serving process."""
    if root is None:
        yield True
        return
    if not root.is_dir():
        raise ValueError("Provision the protected coordination directory first")
    gate = _lease(root / "operator.lock")
    if gate is None:
        yield False
        return
    listener = None
    with gate:
        if operator and task:
            _stop_task(task)
        deadline = time.monotonic() + (20 if operator and task else 0)
        while (listener := _lease(root / "listener.lock")) is None and time.monotonic() < deadline:
            time.sleep(.1)
        if operator and listener is not None:
            with listener:
                yield True
            return
    with ExitStack() as lifetime:
        if listener is not None:
            lifetime.enter_context(listener)
        yield listener is not None
