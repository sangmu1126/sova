"""Stage mounted keys as UID-owned files accepted by Sova's private reader."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile


source_root = Path("/projected").resolve()
destination = Path("/run/sova/intake")
for key in sorted(source_root.iterdir()):
    if key.name.startswith("."):
        continue
    source = key.resolve(strict=True)
    if not source.is_relative_to(source_root) or not source.is_file():
        raise SystemExit("Invalid private intake input")
    with source.open("rb") as stream:
        value = stream.read(65537)
    if not 0 < len(value) <= 65536:
        raise SystemExit("Invalid private intake input size")
    with NamedTemporaryFile(dir=destination, delete=False) as output:
        output.write(value)
        output.flush()
        os.fchmod(output.fileno(), 0o600)
    os.replace(output.name, destination / key.name)
