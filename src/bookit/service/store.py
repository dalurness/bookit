"""Where finished audio and covers are kept.

With BOOKIT_S3_BUCKET set they go to an S3-compatible store (the homelab's
Garage) and the data directory only holds work in progress. Without it they
stay in the article's work directory. Reads look in the bucket first and then
on disk, so files made before a bucket was set up keep playing.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse

from .settings import get_settings

TYPES = {".m4a": "audio/mp4", ".jpg": "image/jpeg", ".png": "image/png"}
CHUNK = 256 * 1024


@lru_cache
def _client():
    s = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=s.s3_endpoint or None,
        region_name=s.s3_region,
        aws_access_key_id=s.s3_access_key,
        aws_secret_access_key=s.s3_secret_key,
        config=Config(
            s3={"addressing_style": "path"},
            connect_timeout=5,
            read_timeout=60,
            retries={"mode": "standard", "max_attempts": 3},
            # One connection is held for as long as a listener's request streams.
            max_pool_connections=50,
            # The newer default checksums aren't understood by every S3-compatible store.
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


def _prefix(article_id: uuid.UUID) -> str:
    return f"articles/{article_id}/"


def keep(article_id: uuid.UUID, *files: Path) -> bool:
    """Upload finished files. False when there is no bucket and they stay on disk."""
    bucket = get_settings().s3_bucket
    if not bucket:
        return False
    for f in files:
        _client().upload_file(str(f), bucket, _prefix(article_id) + f.name, ExtraArgs={"ContentType": TYPES[f.suffix]})
    return True


def delete(article_id: uuid.UUID) -> None:
    bucket = get_settings().s3_bucket
    if not bucket:
        return
    found = _client().list_objects_v2(Bucket=bucket, Prefix=_prefix(article_id))
    for o in found.get("Contents", []):  # an article has two files at most
        _client().delete_object(Bucket=bucket, Key=o["Key"])


def serve(request: Request, article_id: uuid.UUID, name: str | None, headers: dict[str, str]) -> Response:
    """Answer with the file, or the part of it the browser asked for (Safari needs that to seek)."""
    if not name:
        raise HTTPException(404, "Not available.")
    if get_settings().s3_bucket and (r := _from_bucket(request, article_id, name, headers)):
        return r
    path = get_settings().work_root / str(article_id) / name
    if not path.is_file():
        raise HTTPException(404, "Not available.")
    return FileResponse(path, media_type=TYPES.get(path.suffix), headers=headers)


def _from_bucket(request: Request, article_id: uuid.UUID, name: str, headers: dict[str, str]) -> Response | None:
    where = {"Bucket": get_settings().s3_bucket, "Key": _prefix(article_id) + name}
    # Finished files never change, so a range can be honoured whatever If-Range says.
    # Several ranges at once would need a multipart answer: send the whole file, as HTTP allows.
    wanted = request.headers.get("range", "")
    if wanted.startswith("bytes=") and "," not in wanted:
        where["Range"] = wanted
    try:
        got = _client().get_object(**where)
    except ClientError as e:
        status = e.response["ResponseMetadata"]["HTTPStatusCode"]
        if status == 404:
            return None
        if status == 416:
            raise HTTPException(416, "That part of the file doesn't exist.") from e
        raise
    out = {**headers, "Accept-Ranges": "bytes", "Content-Length": str(got["ContentLength"]), "ETag": got["ETag"]}
    if "ContentRange" in got:
        out["Content-Range"] = got["ContentRange"]

    def body() -> Iterator[bytes]:
        try:
            yield from got["Body"].iter_chunks(CHUNK)
        finally:
            got["Body"].close()

    return StreamingResponse(body(), 206 if "ContentRange" in got else 200, out, TYPES.get(Path(name).suffix))
