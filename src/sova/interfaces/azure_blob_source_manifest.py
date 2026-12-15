"""Capture independently staged on-premises files for Azure Blob comparison."""

from hashlib import sha256
import os
from pathlib import Path

from sova.adapters.azure_blob_verification import registered_blob_path
from sova.adapters.kubernetes.https import private_file, private_text
from sova.adapters.local_output import new_owned_output
from sova.domain.contracts import ContractError, canonical_json, digest, identifier
from sova.domain.json_documents import json_document


_MAX_BYTES = 32 * 1024**2
_LIMIT = 65536


def _file_stamp(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def capture_blob_source_manifest(registration, pin, output):
    config = json_document(private_text(registration, limit=_LIMIT), _LIMIT)
    if (sha256(canonical_json(config, limit=_LIMIT).encode()).hexdigest() != digest(pin)
            or type(config) is not dict or set(config) != {"version", "tenant_id", "application_id", "environment_id", "prefix", "files"}
            or type(config["version"]) is not int or config["version"] != 1
            or type(config["files"]) is not list or len(config["files"]) > 32):
        raise ContractError("An exact private source file registration is required")
    for key in ("tenant_id", "application_id", "environment_id"):
        identifier(config[key])
    prefix = config["prefix"]
    if type(prefix) is not str or len(prefix.encode("utf-8")) > 1024 or not prefix.endswith("/"):
        raise ContractError("An exact source directory prefix is required")
    registered_blob_path(prefix[:-1])
    selected = {}
    total = 0
    for row in config["files"]:
        if type(row) is not dict or set(row) != {"blob", "file", "size"}:
            raise ContractError("Each source object requires one explicitly registered staged file")
        name, path, size = row["blob"], row["file"], row["size"]
        registered_blob_path(name)
        if (not name.startswith(prefix) or name in selected or type(path) is not str
                or not Path(path).is_absolute() or Path(path).resolve(strict=True) != Path(path)
                or type(size) is not int or not 0 <= size <= _MAX_BYTES - total):
            raise ContractError("Invalid source file scope or byte budget")
        selected[name] = (Path(path), size)
        total += size

    with new_owned_output(output, label="Azure comparison source manifest") as destination:
        items, stamps = [], {}
        for name, (path, expected) in sorted(selected.items()):
            fingerprint = sha256()
            with private_file(path) as source:
                before = _file_stamp(os.fstat(source.fileno()))
                if path in stamps and stamps[path] != before:
                    raise ContractError("Source file changed between registered objects")
                remaining = expected
                while block := source.read(min(65536, remaining + 1)):
                    remaining -= len(block)
                    if remaining < 0:
                        raise ContractError("Source file exceeds its registered length")
                    fingerprint.update(block)
                if remaining or _file_stamp(os.fstat(source.fileno())) != before:
                    raise ContractError("Source file changed during manifest capture")
                stamps[path] = before
            items.append({"blob": name, "size": expected, "content_sha256": fingerprint.hexdigest()})
        if any(path.resolve(strict=True) != path or _file_stamp(path.stat(follow_symlinks=False)) != original
               for path, original in stamps.items()):
            raise ContractError("Source files changed before their manifest was sealed")
        manifest = {key: value for key, value in config.items() if key != "files"} | {"objects": items}
        raw = canonical_json(manifest, limit=_LIMIT).encode()
        destination.write(raw)
    return {"source_manifest_sha256": sha256(raw).hexdigest(), "object_count": len(items), "bytes": total,
            "authorizes_execution": False}
