"""Publish a verified file without replacing an existing output."""

from contextlib import contextmanager
import os
from pathlib import Path
from secrets import token_hex

from sova.domain.contracts import ContractError


@contextmanager
def new_owned_output(destination, *, label, directory_mode_mask=0o077):
    destination = Path(destination)
    parent = destination.parent
    invalid = f"{label} output belongs in an owned absolute directory with restricted permissions"
    changed = f"{label} directory changed while the output was being verified"
    if not destination.is_absolute() or not destination.name:
        raise ContractError(invalid)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(directory)
        if opened.st_uid != os.geteuid() or opened.st_mode & directory_mode_mask:
            raise ContractError(invalid)
        try:
            os.stat(destination.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError(destination)

        temporary = ".sova-output-" + token_hex(16)
        staged_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        try:
            with os.fdopen(staged_fd, "wb") as staged:
                yield staged
                staged.flush()
                os.fsync(staged.fileno())
            try:
                current = os.stat(parent, follow_symlinks=False)
            except OSError as exc:
                raise ContractError(changed) from exc
            if ((current.st_dev, current.st_ino, current.st_uid) != (opened.st_dev, opened.st_ino, opened.st_uid)
                    or current.st_mode & directory_mode_mask):
                raise ContractError(changed)
            os.link(temporary, destination.name, src_dir_fd=directory, dst_dir_fd=directory,
                    follow_symlinks=False)
        finally:
            os.unlink(temporary, dir_fd=directory)
            os.fsync(directory)
    finally:
        os.close(directory)
