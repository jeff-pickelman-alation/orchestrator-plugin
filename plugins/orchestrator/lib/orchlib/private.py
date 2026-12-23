"""Owner-only writes: the one way the plugin creates a file or a folder.

Every mode here is explicit at the call, never taken from the process umask: a umask is inherited by every child a bin
starts (`git`, `superset`) and applies to every later write in the process, so it would change files the plugin does
not own. A new file is 0600 and a new folder 0700.

What changes on a path that already exists: a file written by `write_replace` becomes 0600 at that write (the temp
sibling is 0600 and replaces it); append-only files (`open_append`), lock files (`open_lock`) and existing folders keep
the mode they have. `test_private_writes` keeps new writers on these functions.
"""
import errno
import os
import stat
import tempfile

NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
DIRECTORY = getattr(os, "O_DIRECTORY", 0)


def make_dirs(path):
    """`os.makedirs(path, exist_ok=True)` with every folder it creates 0700 (`makedirs(mode=)` sets only the leaf).
    A folder that already exists is left as it is."""
    missing = []
    current = os.path.abspath(path)
    while not os.path.lexists(current):
        missing.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    for folder in reversed(missing):
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            pass  # another process made it first
    if not os.path.isdir(path):
        raise FileExistsError(17, "not a directory", path)


def safe_dir(directory):
    """Create a state dir 0700, or accept ours (tightening it to 0700); False for a symlink or another user's folder."""
    try:
        make_dirs(directory)
        info = os.lstat(directory)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return False
        os.chmod(directory, 0o700)
    except OSError:
        return False
    return True


def _write_all(fd, data):
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def open_new(path):
    """An fd on a new file `path`, 0600; `FileExistsError` when the name exists, and a symlink is never followed."""
    return os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | NOFOLLOW, 0o600)


def write_new(path, data):
    """Create `path` 0600 holding `data`; `FileExistsError` when the name exists, and a symlink is never followed."""
    _write_all(open_new(path), data)


def write_replace(path, data, stage_dir=None):
    """Replace `path` with `data`, landing as 0600: a 0600 temp file (a `mkstemp` sibling named
    `<basename>.tmp.<random>`, in `stage_dir` when given) is synced and renamed over it. A failure removes the temp file."""
    folder = stage_dir or os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".tmp.", dir=folder)
    try:
        _write_all(fd, data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _link_refused(path, flags, mode, dir_fd=None):
    """`os.open` with `NOFOLLOW`; a symlink at `path` is one `OSError(ELOOP, "a symlink is refused", path)`, so a caller's
    one-line `OSError` report names the path and the reason on every platform."""
    try:
        return os.open(path, flags | NOFOLLOW, mode, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise OSError(errno.ELOOP, "a symlink is refused", path) from None
        raise


def _open_own_dir_at(name, parent_fd, shown):
    try:
        fd = os.open(name, os.O_RDONLY | DIRECTORY | NOFOLLOW, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR) and os.path.islink(shown):
            raise OSError(errno.ELOOP, "a symlink is refused", shown) from None
        raise OSError(exc.errno, exc.strerror, shown) from None  # the whole path, not the last part opened by dir_fd
    try:
        if os.fstat(fd).st_uid != os.getuid():
            raise OSError(errno.EPERM, "another user's folder is refused", shown)
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_own_dir(path, root=None, create=False):
    """An fd on the folder `path`, for listing, reading, creating and unlinking inside it by `dir_fd=`: a symlink at
    `path` is refused, never followed, and so is another user's folder. Working through the fd binds every later step
    to the folder that was checked, so a name swapped for a link afterwards is not followed either.

    With `root` (a folder above `path`, such as the config dir, which may itself be a link and is followed), every
    folder from `root` down to `path` is opened that way, each through its parent's fd, so a link anywhere below `root`
    is refused too; with `create` a missing one is made 0700 through its parent's fd (and `root` by `make_dirs`).

    A symlink is one `OSError(ELOOP, "a symlink is refused", <that folder>)` (macOS reports `O_DIRECTORY |
    O_NOFOLLOW` on a link as ENOTDIR, so the name is looked at); another user's folder is `OSError(EPERM, ...)`; a
    missing one is `FileNotFoundError`."""
    if root is None:
        return _open_own_dir_at(path, None, path)
    parts = os.path.relpath(path, root).split(os.sep)
    if parts[0] in (os.curdir, os.pardir):
        raise ValueError("%s is not below %s" % (path, root))
    if create:
        make_dirs(root)
    fd = os.open(root, os.O_RDONLY | DIRECTORY)
    shown = root
    try:
        for part in parts:
            shown = os.path.join(shown, part)
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass  # there already, or made by another process first: it is checked like any other
            child = _open_own_dir_at(part, fd, shown)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_to_others(info):
    """Whether the mode in the `os.stat_result` `info` lets anyone but the owner in."""
    return bool(info.st_mode & 0o077)


KEPT = "kept"  # `tighten_own_dir` left a folder that looks shared


def looks_shared(info):
    """Whether the mode in the `os.stat_result` `info` lets a group in the way a folder shared on purpose does: the group
    has some access, and the folder is setgid (new files take its group) or group-writable. One every user can write to
    is never such a folder: anyone could rename a folder in it or plant one. A umask of 002, or a setgid folder above on
    Linux, gives an unshared folder the same bits, so this is a reason to leave it and say so, not a proof."""
    mode = info.st_mode
    return bool(mode & stat.S_IRWXG) and not mode & stat.S_IWOTH and bool(mode & (stat.S_ISGID | stat.S_IWGRP))


def tighten_own_dir(path, keep_shared=False):
    """Make the folder `path` owner-only (0700) when its mode lets anyone else in; True when it changed the mode, False
    when there was nothing to change. With `keep_shared` a folder that `looks_shared` keeps its mode, and the result is
    `KEPT`. The mode is read and set on an fd from `open_own_dir`, never by path, so a symlink or another user's folder is refused (the
    `OSError` `open_own_dir` raises) and a name swapped for a link after the check is not followed."""
    fd = open_own_dir(path)
    try:
        info = os.fstat(fd)
        if not open_to_others(info):
            return False
        if keep_shared and looks_shared(info):
            return KEPT
        os.fchmod(fd, 0o700)
        return True
    finally:
        os.close(fd)


def read_regular(path, root=None, own_only=False):
    """The bytes of the regular file `path`, read through an fd. `path` itself is never followed when it is a symlink
    (`OSError(ELOOP, "a symlink is refused")`), and anything but a regular file is `OSError(EINVAL, "not a regular
    file")`; `O_NONBLOCK` keeps a FIFO from holding the open.

    With `root` (a resolved folder that `path`, also resolved, lies below), every folder from `root` down is opened by
    `open_own_dir`, so a folder swapped for a link after the caller resolved the path is refused too. With `own_only`
    the file must also be this user's (`OSError(EPERM, ...)`) with one link (`OSError(EMLINK, ...)`): a hard link is the
    same file under a second name, so a file elsewhere linked into an allowed folder would pass every other check. The
    two have their own errno, so a caller that skips a link does not skip a whole folder of another user's."""
    folder, name = os.path.split(path)
    if root is None:
        dir_fd = None
    elif folder == root:
        dir_fd = os.open(root, os.O_RDONLY | DIRECTORY)
    else:
        dir_fd = open_own_dir(folder, root=root)
    try:
        try:
            fd = os.open(name if dir_fd is not None else path, os.O_RDONLY | os.O_NONBLOCK | NOFOLLOW, dir_fd=dir_fd)
        except OSError as exc:
            if exc.errno == errno.ELOOP or (exc.errno == errno.ENOTDIR and os.path.islink(path)):
                raise OSError(errno.ELOOP, "a symlink is refused", path) from None
            raise OSError(exc.errno, exc.strerror, path) from None
    finally:
        if dir_fd is not None:
            os.close(dir_fd)
    try:  # checked on the fd before it is wrapped: `os.fdopen` on a folder fails with its own EISDIR first
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "not a regular file", path)
        if own_only and info.st_uid != os.getuid():
            raise OSError(errno.EPERM, "another user's file is refused", path)
        if own_only and info.st_nlink != 1:
            raise OSError(errno.EMLINK, "a file with another hard link is refused", path)
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "rb") as fh:
        return fh.read()


def open_append(path, dir_fd=None):
    """An fd for appending to `path` (a name in the folder `dir_fd` when given), created 0600 when absent; an existing
    file keeps its mode. A symlink is refused."""
    return _link_refused(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600, dir_fd)


def open_lock(path):
    """An fd on the lock file `path`, created 0600 when absent; an existing file keeps its mode. A symlink is refused."""
    return _link_refused(path, os.O_RDWR | os.O_CREAT, 0o600)
