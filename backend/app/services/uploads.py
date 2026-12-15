"""Bound multipart ingestion, Office expansion and temporary audio storage."""

import csv
import io
import tempfile
import zipfile
from pathlib import Path

from fastapi import HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

MIB = 1024 * 1024
DOCUMENT_LIMIT = 20 * MIB
AUDIO_LIMIT = 250 * MIB
IMPORT_SECONDS = 2 * 60 * 60
ARCHIVE_LIMIT = 80 * MIB
ENTRY_LIMIT = 2048
OFFICE_TYPES = (".docx", ".xlsx", ".pptx")


class MultipartLimitMiddleware:
    """Cap the request before FastAPI finishes spooling any multipart files."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        if not headers.get("content-type", "").lower().strip().startswith("multipart/"):
            return await self.app(scope, receive, send)

        audio = scope["path"].rstrip("/").endswith("/import/audio")
        limit = (AUDIO_LIMIT if audio else DOCUMENT_LIMIT) + MIB  # Form headers and fields.
        detail = "Upload exceeds the request size limit."
        length = headers.get("content-length")
        if length and length.isdecimal() and (len(length) > 20 or int(length) > limit):
            return await JSONResponse({"detail": detail}, status_code=413)(scope, receive, send)

        received = 0

        async def bounded_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(413, detail)
            return message

        return await self.app(scope, bounded_receive, send)


async def read_upload(file: UploadFile) -> bytes:
    content = await file.read(DOCUMENT_LIMIT + 1)
    if len(content) > DOCUMENT_LIMIT:
        raise HTTPException(413, "File exceeds the 20 MiB limit.")
    return content


def _inspect_archive(content: bytes, filename: str) -> None:
    office = filename.lower().endswith(OFFICE_TYPES)
    stream = io.BytesIO(content)
    if not office and not zipfile.is_zipfile(stream):
        return
    if not office:
        raise HTTPException(400, "Upload Office files using .docx, .xlsx or .pptx.")
    try:
        with zipfile.ZipFile(stream) as archive:
            entries = archive.infolist()
            if len(entries) > ENTRY_LIMIT or sum(e.file_size for e in entries) > ARCHIVE_LIMIT:
                raise HTTPException(413, "Office archive exceeds 2,048 entries or 80 MiB expanded.")
            if any(e.flag_bits & 1 for e in entries):
                raise HTTPException(400, "Encrypted Office archives cannot be imported.")
            if "[Content_Types].xml" not in archive.namelist():
                raise HTTPException(400, "Expected an Office document.")
    except (zipfile.BadZipFile, UnicodeError, NotImplementedError) as exc:
        raise HTTPException(400, "Invalid Office archive.") from exc


async def read_document(file: UploadFile) -> bytes:
    content = await read_upload(file)
    await run_in_threadpool(_inspect_archive, content, file.filename or "")
    return content


def parse_table(content: bytes, filename: str) -> list[dict]:
    """Parse an already bounded and inspected table on a worker thread."""
    if filename.endswith(".csv"):
        return list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
    if not filename.endswith((".xlsx", ".xls")):
        raise HTTPException(400, "Unsupported file format. Use .csv or .xlsx")

    import openpyxl
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True)
        try:
            sheet = workbook.active
            if sheet is None:
                raise HTTPException(400, "Workbook has no active sheet.")
            rows = sheet.iter_rows(values_only=True)
            headers = [str(v or "").strip().lower().replace(" ", "_") for v in next(rows, ())]
            return [
                {key: str(value) if value is not None else "" for key, value in zip(headers, row)}
                for row in rows
            ]
        finally:
            workbook.close()
    except (InvalidFileException, zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        raise HTTPException(400, "Invalid Excel workbook.") from exc


def _copy_audio(source, target: Path) -> None:
    remaining = AUDIO_LIMIT
    with target.open("xb") as output:
        while chunk := source.read(min(MIB, remaining + 1)):
            remaining -= len(chunk)
            if remaining < 0:
                raise HTTPException(413, "Audio exceeds the 250 MiB limit.")
            output.write(chunk)


async def stage_audio(file: UploadFile) -> tempfile.TemporaryDirectory:
    """Transfer ownership to the job, independent of the request file lifetime."""
    directory = await run_in_threadpool(tempfile.TemporaryDirectory, prefix="backchannel-import-")
    try:
        await run_in_threadpool(_copy_audio, file.file, Path(directory.name) / "audio")
        return directory
    except BaseException:
        await run_in_threadpool(directory.cleanup)
        raise
