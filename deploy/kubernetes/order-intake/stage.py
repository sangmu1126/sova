"""Stage mounted keys as UID-owned files accepted by Sova's private reader."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile


projection = Path("/projected").resolve()
source_root = (projection / "..data").resolve(strict=True)
if source_root.parent != projection or not source_root.is_dir():
    raise SystemExit("Invalid private intake input generation")
destination = Path("/run/sova/intake")
for source in sorted(source_root.iterdir()):
    if source.is_symlink() or not source.is_file():
        raise SystemExit("Invalid private intake input")
    with source.open("rb") as stream:
        value = stream.read(65537)
    if not 0 < len(value) <= 65536:
        raise SystemExit("Invalid private intake input size")
    with NamedTemporaryFile(dir=destination, delete=False) as output:
        output.write(value)
        output.flush()
        os.fchmod(output.fileno(), 0o600)
    os.replace(output.name, destination / source.name)
