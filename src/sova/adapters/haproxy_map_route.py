"""One registered HAProxy route with durable restart state and live readback.

The map directory and Runtime API socket belong to a dedicated trusted edge
operator. A disk/runtime split is uncertain and requires reconciliation; a
generic retry never silently rewrites either side after a partial result.
"""

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
from secrets import token_hex
import socket
import stat
from time import monotonic

from sova.adapters.local_output import recheck_owned_directory
from sova.domain.contracts import ContractError

_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_PATH = re.compile(r"/[a-zA-Z0-9_./-]{1,300}")
_MAX_MAP_BYTES = 1024
_RUNTIME_TIMEOUT = 2


class HAProxyMapRoute:
    def __init__(self, *, map_file, runtime_map, socket_path, sides, observe):
        for path in (map_file, runtime_map, socket_path):
            if (type(path) is not str or not _PATH.fullmatch(path)
                    or str(Path(path)) != path or ".." in Path(path).parts):
                raise ContractError("Canonical local HAProxy paths required")
        if len(os.fsencode(socket_path)) >= 104:
            raise ContractError("HAProxy Unix socket path too long")
        if (type(sides) is not dict or len(sides) != 2
                or any(type(v) is not str or not _NAME.fullmatch(v) for v in (*sides, *sides.values()))
                or len(set(sides.values())) != 2 or not callable(observe)):
            raise ContractError("Two distinct registered HAProxy backends and a live probe required")
        self.map_file, self.runtime_map = Path(map_file), runtime_map
        self.socket_path, self.sides = Path(socket_path), dict(sides)
        self.observe = observe

    def _require_directory(self, directory):
        opened = os.fstat(directory)
        if opened.st_uid != os.geteuid():
            raise ContractError("HAProxy map directory ownership changed during route verification")
        recheck_owned_directory(self.map_file.parent, opened, 0o022,
                                "HAProxy map directory changed during route verification")

    @contextmanager
    def _lock(self):
        parent = self.map_file.parent
        directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(directory)
            if parent.resolve(strict=True) != parent or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise ContractError("HAProxy map requires a protected operator directory")
            self._require_directory(directory)
            lock = os.open(self.map_file.name + ".lock", os.O_CREAT | os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW,
                           0o600, dir_fd=directory)
            try:
                info = os.fstat(lock)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                    raise ContractError("HAProxy route lock is outside the operator boundary")
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise ContractError("HAProxy route already has a writer") from exc
                self._require_directory(directory)
                yield directory
            finally:
                os.close(lock)
        finally:
            os.close(directory)

    def _disk(self, directory):
        fd = os.open(self.map_file.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise ContractError("HAProxy route map is outside the operator boundary")
            value = source.read(_MAX_MAP_BYTES + 1)
        return next((side for side, backend in self.sides.items()
                     if value == f"active {backend}\n".encode("ascii")), None)

    def _exchange(self, command):
        info = self.socket_path.stat()
        if (self.socket_path.resolve(strict=True) != self.socket_path
                or not stat.S_ISSOCK(info.st_mode) or info.st_mode & 0o007):
            raise ContractError("Protected HAProxy Unix socket required")
        deadline = monotonic() + _RUNTIME_TIMEOUT

        def remaining():
            seconds = deadline - monotonic()
            if seconds <= 0:
                raise TimeoutError("HAProxy runtime exchange exceeded its deadline")
            return seconds

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(remaining())
            client.connect(str(self.socket_path))
            client.settimeout(remaining())
            client.sendall((command + "\n").encode("ascii"))
            client.shutdown(socket.SHUT_WR)
            reply = bytearray()
            while len(reply) <= _MAX_MAP_BYTES:
                client.settimeout(remaining())
                data = client.recv(_MAX_MAP_BYTES + 1 - len(reply))
                if not data:
                    remaining()
                    return reply.decode("ascii").strip()
                reply.extend(data)
        raise ContractError("HAProxy runtime reply exceeds its bound")

    def _runtime(self):
        reply = self._exchange("show map " + self.runtime_map)
        match = re.fullmatch(r"0x[0-9a-fA-F]+\s+active\s+([a-zA-Z0-9_-]{1,64})", reply)
        return next((side for side, backend in self.sides.items()
                     if match is not None and backend == match[1]), None)

    def get(self):
        try:
            with self._lock() as directory:
                disk = self._disk(directory)
                if (disk is None or self._runtime() != disk or self.observe() != disk
                        or self.observe() != disk or self._runtime() != disk or self._disk(directory) != disk):
                    return None
                self._require_directory(directory)
                return disk
        except (ContractError, OSError, UnicodeError):
            return None

    def _persist(self, directory, current, side):
        name = self.map_file.name
        pending = ".sova-route-" + token_hex(16)
        mode = os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode & 0o644
        fd = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as output:
                os.fchmod(output.fileno(), mode)
                output.write(f"active {self.sides[side]}\n".encode("ascii"))
                output.flush()
                os.fsync(output.fileno())
            self._require_directory(directory)
            if self._disk(directory) != current:
                raise ContractError("HAProxy map changed before route publication")
            os.replace(pending, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(pending, dir_fd=directory)
            except FileNotFoundError:
                pass

    def set(self, side):
        if type(side) is not str or side not in self.sides:
            raise ContractError("Unregistered HAProxy route side")
        with self._lock() as directory:
            current = self._disk(directory)
            if current is None or self._runtime() != current:
                raise ContractError("Durable and live HAProxy routes disagree")
            self._require_directory(directory)
            if current == side:
                return
            # Write the approved target before sending the external effect. A
            # restart also loads this selection; source writes stay fenced.
            self._persist(directory, current, side)
            self._require_directory(directory)
            reply = self._exchange("set map " + self.runtime_map + " active " + self.sides[side])
            if reply or self._runtime() != side:
                raise ContractError("HAProxy may have applied an unconfirmed route")
            self._require_directory(directory)
