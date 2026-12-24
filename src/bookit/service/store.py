"""Where files are kept.

With BOOKIT_S3_BUCKET set everything lives in an S3-compatible store (the
homelab's Garage): finished audio and covers, unfinished work and page scans.
The data directory is then only scratch space, so the API and the workers can
run anywhere and be replaced at any time. In the bucket:

    articles/<id>/<file>       finished audio and cover
    articles/<id>/work/...     the article's work directory
    scans/<user>/<scan>/work/  a scan's work directory

Without a bucket the same files live under the data directory, which the API
and the workers must then share. Finished files are looked for in the bucket
first and then on disk, so ones made before a bucket was set up keep playing.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import boto3
from boto3.exceptions import Boto3Error
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse

from .settings import get_settings

TYPES = {".m4a": "audio/mp4", ".jpg": "image/jpeg", ".png": "image/png"}
CHUNK = 256 * 1024
UNAVAILABLE = (BotoCoreError, ClientError, Boto3Error)

log = logging.getLogger("bookit.store")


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
    """Store finished files. False when there is no bucket and they stay on disk."""
    bucket = get_settings().s3_bucket
    if not bucket:
        return False
    for f in files:
        _client().upload_file(str(f), bucket, _prefix(article_id) + f.name, ExtraArgs={"ContentType": TYPES[f.suffix]})
    return True


def delete(where: str) -> None:
    """Remove everything kept for an article or a scan."""
    if get_settings().s3_bucket:
        _remove([o["Key"] for o in _list(f"{where}/")])
    shutil.rmtree(get_settings().data_dir / where, ignore_errors=True)


def _list(prefix: str) -> list[dict]:
    pages = _client().get_paginator("list_objects_v2").paginate(Bucket=get_settings().s3_bucket, Prefix=prefix)
    return [o for page in pages for o in page.get("Contents", [])]


def _remove(keys: list[str]) -> None:
    for i in range(0, len(keys), 1000):  # the most one request takes
        gone = _client().delete_objects(
            Bucket=get_settings().s3_bucket,
            Delete={"Objects": [{"Key": k} for k in keys[i : i + 1000]], "Quiet": True})
        if gone.get("Errors"):
            raise OSError(f"couldn't delete {gone['Errors'][0]['Key']}: {gone['Errors'][0].get('Message')}")


# --- work directories -----------------------------------------------------------


def article(article_id: uuid.UUID | str) -> str:
    return f"articles/{article_id}"


def _download(prefix: str, to: Path, skip: str | None = None) -> list[str]:
    names = [o["Key"].removeprefix(prefix) for o in _list(prefix)]
    names = [n for n in names if not (skip and n.startswith(skip))]
    for n in names:
        (to / n).parent.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda n: _client().download_file(get_settings().s3_bucket, prefix + n, str(to / n)), names))
    return names


@contextmanager
def reading(where: str) -> Iterator[Path]:
    """A work directory to look at, without its speech. Changes to it are not kept."""
    s = get_settings()
    if not s.s3_bucket:
        yield s.data_dir / where
        return
    with tempfile.TemporaryDirectory(prefix="bookit-") as d:
        _download(f"{where}/work/", Path(d), skip="audio/")
        yield Path(d)


class Work:
    """A work directory being written to: a local copy, saved to the bucket as it goes.

    Without a bucket it is simply the directory, and there is nothing to save.
    """

    def __init__(self, where: str):
        s = get_settings()
        self.path = s.data_dir / where
        self._prefix = f"{where}/work/" if s.s3_bucket else None
        self._saved: dict[str, tuple[int, int] | None] = {}  # what the bucket has: size and time of each file
        self.ready = False

    def _files(self) -> dict[str, tuple[int, int]]:
        found = {}
        for p in self.path.rglob("*"):
            # Skip half-written files, and the finished ones, which keep() stores.
            if p.is_file() and p.suffix not in (".tmp", ".part", ".m4a") and p.stem != "cover":
                st = p.stat()
                found[p.relative_to(self.path).as_posix()] = (st.st_size, st.st_mtime_ns)
        return found

    def open(self) -> None:
        """Fetch what earlier runs left, possibly on another machine."""
        if self._prefix:
            shutil.rmtree(self.path, ignore_errors=True)
            self.path.mkdir(parents=True)
            _download(self._prefix, self.path)
            self._saved = dict(self._files())
        self.ready = True

    def save(self) -> None:
        """Bring the bucket up to date with the files that were added, changed or removed."""
        if not self._prefix or not self.ready:
            return
        files = self._files()
        # Speech goes last: a chapter counts as spoken once its audio is there.
        for name in sorted(files, key=lambda n: (n.endswith(".wav"), n)):
            if self._saved.get(name) != files[name]:
                _client().upload_file(str(self.path / name), get_settings().s3_bucket, self._prefix + name)
                self._saved[name] = files[name]
        if gone := [n for n in self._saved if n not in files]:
            _remove([self._prefix + n for n in gone])
            for n in gone:
                del self._saved[n]

    def try_save(self, attempts: int = 1) -> None:
        """Save, but let the run go on if the store is away for a moment: the next save catches up."""
        for n in range(1, attempts + 1):
            try:
                return self.save()
            except (*UNAVAILABLE, OSError) as e:
                log.warning("couldn't save the work in %s: %s", self._prefix, e)
                if n < attempts:
                    time.sleep(5)

    def close(self) -> None:
        """Drop the local copy."""
        if self._prefix:
            shutil.rmtree(self.path, ignore_errors=True)


def scans_of(user_id: uuid.UUID, keep_seconds: float) -> int:
    """How many scans a user has. Clears out everyone's old ones first."""
    s = get_settings()
    newest: dict[str, float] = {}
    if s.s3_bucket:
        for o in _list("scans/"):
            where = "/".join(o["Key"].split("/")[:3])
            newest[where] = max(newest.get(where, 0), o["LastModified"].timestamp())
    else:
        for d in (s.data_dir / "scans").glob("*/*"):
            try:
                newest[d.relative_to(s.data_dir).as_posix()] = d.stat().st_mtime
            except FileNotFoundError:  # another request got there first
                pass
    for where, at in list(newest.items()):
        if time.time() - at > keep_seconds:
            delete(where)
            del newest[where]
    return sum(where.startswith(f"scans/{user_id}/") for where in newest)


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
