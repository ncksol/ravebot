"""Container heartbeat: the bot writes a file every 30 s; Docker checks its age."""

import logging
import os
import stat
import sys
import tempfile
import time

MAX_AGE_SECONDS = 90
MAX_FUTURE_SKEW_SECONDS = 30

logger = logging.getLogger("utils.healthcheck")


def default_heartbeat_file() -> str:
    if os.name == "posix":
        return "/tmp/ravebot-heartbeat"
    return os.path.join(tempfile.gettempdir(), "ravebot-heartbeat")


def canonical_path(path: "str | os.PathLike[str]") -> str:
    """The absolute path the OS opens for ``path``.

    The directory is resolved with ``realpath`` without a lexical ``abspath``
    first, so ``link/..`` follows ``link`` the way the kernel does. The file
    name is kept, so a symlinked file is still seen as a symlink.
    """
    raw = os.fspath(path)
    directory, name = os.path.split(raw)
    if name in ("", os.curdir, os.pardir):
        return os.path.realpath(raw)
    return os.path.join(os.path.realpath(directory or os.curdir), name)


def heartbeat_path() -> str:
    return canonical_path(
        (os.environ.get("HEALTHCHECK_FILE") or "").strip() or default_heartbeat_file()
    )


def write_heartbeat(path: str) -> None:
    fd, temp_path = tempfile.mkstemp(dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(str(time.time()))
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def remove_heartbeat(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("Could not remove heartbeat file (%s)", type(exc).__name__)


def is_fresh(
    path: str, *, max_age: float = MAX_AGE_SECONDS, now: float | None = None
) -> bool:
    try:
        st = os.stat(path)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    age = (time.time() if now is None else now) - st.st_mtime
    return -MAX_FUTURE_SKEW_SECONDS <= age < max_age


def main() -> int:
    return 0 if is_fresh(heartbeat_path()) else 1


if __name__ == "__main__":
    sys.exit(main())
