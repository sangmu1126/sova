"""Verify S3 inventory boundaries before treating a listing as complete."""

from botocore.exceptions import PaginationError

from sova.domain.contracts import ContractError

_MAX_PAGES = 1024
_MAX_ROWS_PER_PAGE = 1000


class S3InventoryError(ContractError):
    """The listing cannot establish the complete state of its registered scope."""


def inventory_identifier(row, field):
    value = row.get(field) if type(row) is dict else None
    if type(value) is not str or not 1 <= len(value) <= 2048:
        raise S3InventoryError("An object inventory row lacks its identity")
    return value


def inventory_pages(client, bucket, operation, *fields, prefix=None, expected_owner=None):
    name_field = "Bucket" if operation == "list_multipart_uploads" else "Name"
    params = {"Bucket": bucket}
    if prefix is not None:
        params["Prefix"] = prefix
    if expected_owner is not None:
        params["ExpectedBucketOwner"] = expected_owner
    pages = client.get_paginator(operation).paginate(**params)
    truncated = True
    try:
        for index, page in enumerate(pages, start=1):
            if (not truncated or index > _MAX_PAGES or type(page) is not dict
                    or page.get(name_field) != bucket or type(page.get("IsTruncated")) is not bool
                    or (prefix is not None and page.get("Prefix") != prefix)):
                raise S3InventoryError("Object inventory page identity or completeness differs")
            rows = [page.get(field, []) for field in fields]
            if any(type(group) is not list for group in rows) or sum(map(len, rows)) > _MAX_ROWS_PER_PAGE:
                raise S3InventoryError("Object inventory page size or shape differs")
            truncated = page["IsTruncated"]
            yield rows
    except PaginationError as error:
        raise S3InventoryError("Object inventory cursor could not advance") from error
    if truncated:
        raise S3InventoryError("Object inventory ended before its final page")
