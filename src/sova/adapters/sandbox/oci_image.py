"""Verify platform manifests and a registered multi-platform OCI image index."""

import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
import re
import stat

from sova.domain.contracts import ContractError
from sova.domain.json_documents import json_document


_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
_INDEX = "application/vnd.oci.image.index.v1+json"
_CONFIG = "application/vnd.oci.image.config.v1+json"
_LAYERS = frozenset("application/vnd.oci.image.layer.v1.tar" + suffix for suffix in ("", "+gzip", "+zstd"))
_METADATA_BYTES = 1024 * 1024
_IMAGE_BYTES = 512 * 1024 * 1024
_CHUNK = 1024 * 1024
_SUPPORTED_VARIANTS = {"amd64": (None, "v1"), "arm64": (None, "v8")}


@contextmanager
def _open(directory, name, *, is_dir=False):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags | (os.O_DIRECTORY if is_dir else 0), dir_fd=directory)
    try:
        info = os.fstat(fd)
        if not is_dir and not stat.S_ISREG(info.st_mode):
            raise ContractError("OCI layout accepts regular files without following symbolic links")
        yield fd, info.st_size
    finally:
        os.close(fd)


def _small_document(directory, name):
    with _open(directory, name) as (fd, size):
        if not 0 < size <= _METADATA_BYTES:
            raise ContractError("OCI metadata exceeds its limit")
        with os.fdopen(os.dup(fd), "rb") as file:
            data = file.read(_METADATA_BYTES + 1)
        return json_document(data.decode(), _METADATA_BYTES)


def _blob(directory, descriptor, media, *, metadata):
    if (type(descriptor) is not dict or descriptor.get("mediaType") not in media
            or "urls" in descriptor or "data" in descriptor or type(descriptor.get("size")) is not int
            or type(descriptor.get("digest")) is not str
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", descriptor["digest"])):
        raise ContractError("OCI descriptor rejected")
    digest = descriptor["digest"].removeprefix("sha256:")
    size = descriptor["size"]
    if not 0 < size <= (_METADATA_BYTES if metadata else _IMAGE_BYTES):
        raise ContractError("OCI blob exceeds its limit")
    with _open(directory, digest) as (fd, actual_size):
        if size != actual_size:
            raise ContractError("OCI blob length differs")
        measured = hashlib.sha256()
        body = bytearray() if metadata else None
        remaining = size
        while remaining > 0:
            chunk = os.read(fd, min(_CHUNK, remaining))
            if not chunk:
                raise ContractError("OCI blob ended early")
            measured.update(chunk)
            if body is not None:
                body.extend(chunk)
            remaining -= len(chunk)
        if os.read(fd, 1) or measured.hexdigest() != digest:
            raise ContractError("OCI blob digest differs")
    return json_document(body.decode(), _METADATA_BYTES) if body is not None else None


@contextmanager
def _image_layout(path):
    try:
        with ExitStack() as stack:
            root, _ = stack.enter_context(_open(None, path, is_dir=True))
            layout = _small_document(root, "oci-layout")
            index = _small_document(root, "index.json")
            if not isinstance(index, dict) or index.get("schemaVersion") != 2 or layout != {"imageLayoutVersion": "1.0.0"}:
                raise ContractError("OCI image layout metadata differs")
            manifests = index.get("manifests")
            if type(manifests) is not list or len(manifests) != 1:
                raise ContractError("One platform-specific manifest or one registered OCI image index is required")
            blobs, _ = stack.enter_context(_open(root, "blobs", is_dir=True))
            hashes, _ = stack.enter_context(_open(blobs, "sha256", is_dir=True))
            yield hashes, manifests[0]
    except (OSError, TypeError, UnicodeError):
        raise ContractError("Invalid or unavailable OCI image layout") from None


def _image_manifest(hashes, selected, architecture, *, indexed=False):
    manifest = _blob(hashes, selected, (_MANIFEST,), metadata=True)
    if (type(manifest) is not dict or manifest.get("schemaVersion") != 2 or "subject" in manifest
            or (indexed and ("artifactType" in manifest or manifest.get("mediaType", _MANIFEST) != _MANIFEST))):
        raise ContractError("OCI image manifest required")
    platform = selected.get("platform")
    if platform is not None and (type(platform) is not dict
            or (platform.get("os"), platform.get("architecture")) != ("linux", architecture)):
        raise ContractError("OCI index platform differs")
    config_ref = manifest.get("config")
    config = _blob(hashes, config_ref, (_CONFIG,), metadata=True)
    if type(config) is not dict or (config.get("os"), config.get("architecture")) != ("linux", architecture):
        raise ContractError("OCI image platform differs")
    if indexed and (config.get("variant") not in _SUPPORTED_VARIANTS[architecture]
            or (config.get("variant") is not None and platform.get("variant") != config["variant"])):
        raise ContractError("OCI image variant differs from its descriptor")
    layers = manifest.get("layers")
    if (type(layers) is not list or not 1 <= len(layers) <= 64
            or any(type(layer) is not dict or type(layer.get("size")) is not int for layer in layers)
            or sum(layer["size"] for layer in layers) > _IMAGE_BYTES):
        raise ContractError("OCI image layer bound exceeded")
    for layer in layers:
        _blob(hashes, layer, _LAYERS, metadata=False)
    rootfs = config.get("rootfs")
    diff_ids = None
    if rootfs is not None or indexed:
        if (type(rootfs) is not dict or rootfs.get("type") != "layers"
                or type(rootfs.get("diff_ids")) is not list or len(rootfs["diff_ids"]) != len(layers)
                or any(type(value) is not str or not re.fullmatch(r"sha256:[a-f0-9]{64}", value)
                       for value in rootfs["diff_ids"])):
            raise ContractError("OCI uncompressed layer configuration is invalid")
        diff_ids = tuple(rootfs["diff_ids"])
    return {"manifest_digest": selected["digest"], "config_digest": config_ref["digest"], "os": "linux",
            "architecture": architecture, "layer_count": len(layers), "diff_ids": diff_ids}


def image_identity(path, *, architecture):
    if architecture not in _SUPPORTED_VARIANTS:
        raise ContractError("Registered OCI Linux architecture required")
    with _image_layout(path) as (hashes, selected):
        return _image_manifest(hashes, selected, architecture)


def image_index_identity(path, *, index_digest, platforms):
    if (type(index_digest) is not str or not re.fullmatch(r"sha256:[a-f0-9]{64}", index_digest)
            or type(platforms) is not dict or not 1 <= len(platforms) <= len(_SUPPORTED_VARIANTS)
            or any(architecture not in _SUPPORTED_VARIANTS or type(manifest) is not str
                   or not re.fullmatch(r"sha256:[a-f0-9]{64}", manifest) for architecture, manifest in platforms.items())
            or len(set(platforms.values())) != len(platforms)):
        raise ContractError("One exact registered manifest per Linux architecture required")
    with _image_layout(path) as (hashes, root):
        if type(root) is not dict or root.get("digest") != index_digest or "platform" in root or "artifactType" in root:
            raise ContractError("The OCI index does not match its registered identity")
        index = _blob(hashes, root, (_INDEX,), metadata=True)
        if (type(index) is not dict or index.get("schemaVersion") != 2 or index.get("mediaType", _INDEX) != _INDEX
                or "subject" in index or "artifactType" in index or type(index.get("manifests")) is not list
                or len(index["manifests"]) != len(platforms)):
            raise ContractError("The OCI index must contain exactly the registered runtime platforms")
        images = {}
        for selected in index["manifests"]:
            fields = selected.get("platform") if type(selected) is dict else None
            if (type(fields) is not dict or set(fields) - {"os", "architecture", "variant"}
                    or fields.get("os") != "linux" or type(fields.get("architecture")) is not str):
                raise ContractError("A registered Linux platform descriptor is required")
            architecture = fields["architecture"]
            if (architecture not in platforms or architecture in images or "artifactType" in selected
                    or fields.get("variant") not in _SUPPORTED_VARIANTS[architecture]
                    or selected.get("digest") != platforms[architecture]):
                raise ContractError("OCI runtime platform set or digest differs")
            images[architecture] = _image_manifest(hashes, selected, architecture, indexed=True)
    return {"index_digest": index_digest, "platforms": images, "authorizes_execution": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layout")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--architecture", choices=tuple(_SUPPORTED_VARIANTS))
    mode.add_argument("--index-digest")
    parser.add_argument("--platform", action="append", default=[], metavar="ARCHITECTURE=MANIFEST")
    args = parser.parse_args()
    try:
        if args.architecture and args.platform:
            raise ContractError("The manifest list is only used with a registered index digest")
        platforms = dict(entry.split("=", 1) for entry in args.platform)
        if len(platforms) != len(args.platform):
            raise ContractError("Duplicate OCI architecture registration")
        result = (image_identity(args.layout, architecture=args.architecture) if args.architecture
                  else image_index_identity(args.layout, index_digest=args.index_digest, platforms=platforms))
    except ValueError:
        parser.exit(2, "OCI layout or registered image identity could not be verified\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
