"""Exercise reduced limits against small, synthetic files."""

import io
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient

from app.routers import imports
from app.services import uploads
from app.services.audio_utils import convert_to_pcm16, make_wav_header


def _upload(content, name="file.txt"):
    return UploadFile(filename=name, file=io.BytesIO(content))


def _archive():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as folder:
        folder.writestr("[Content_Types].xml", "test")
        folder.writestr("part.xml", "data")
    return data.getvalue()


class UploadLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_limit_includes_exact_boundary(self):
        file = AsyncMock()
        file.read.return_value = b"abcde"
        with patch.object(uploads, "DOCUMENT_LIMIT", 4):
            self.assertEqual(await uploads.read_upload(_upload(b"abcd")), b"abcd")
            with self.assertRaises(HTTPException) as error:
                await uploads.read_upload(file)
        file.read.assert_awaited_once_with(5)
        self.assertEqual(error.exception.status_code, 413)

    async def test_office_size_and_count_checked_before_parsing(self):
        data = _archive()
        for name in ("file.docx", "file.XLSX", "file.pptx"):
            self.assertEqual(await uploads.read_document(_upload(data, name)), data)
            for option in ("ENTRY_LIMIT", "ARCHIVE_LIMIT"):
                with patch.object(uploads, option, 1), self.assertRaises(HTTPException) as error:
                    await uploads.read_document(_upload(data, name))
                self.assertEqual(error.exception.status_code, 413)
        for data, name in ((b"invalid", "file.docx"), (data, "file.pdf")):
            with self.assertRaises(HTTPException) as error:
                await uploads.read_document(_upload(data, name))
            self.assertEqual(error.exception.status_code, 400)

    async def test_office_rejected_before_parser_or_database(self):
        with patch.object(uploads, "ENTRY_LIMIT", 1), patch.object(imports, "_parse_docx") as parse:
            with self.assertRaises(HTTPException) as error:
                await imports.import_transcript(uuid.uuid4(), _upload(_archive(), "sample.docx"), None)
            self.assertEqual(error.exception.status_code, 413)
            parse.assert_not_called()

    async def test_oversized_audio_cleans_partial_output(self):
        with tempfile.TemporaryDirectory() as parent:
            with patch.object(uploads, "AUDIO_LIMIT", 3), patch.object(tempfile, "tempdir", parent):
                with self.assertRaises(HTTPException) as error:
                    await uploads.stage_audio(_upload(b"abcd"))
                self.assertEqual(error.exception.status_code, 413)
                self.assertEqual(list(Path(parent).iterdir()), [])

    async def test_staged_audio_is_seekable_and_removed_even_on_job_failure(self):
        pcm = b"\x01\x00" * 16001
        wav = make_wav_header(pcm) + pcm
        file = _upload(wav, "fixture.wav")
        directory = await uploads.stage_audio(file)
        await file.close()
        path = Path(directory.name) / "audio"
        self.assertEqual(convert_to_pcm16(path, "wav", max_seconds=2), pcm)
        with patch.object(uploads, "AUDIO_LIMIT", len(wav)), patch.object(imports, "IMPORT_SECONDS", 1):
            with self.assertRaisesRegex(ValueError, "two hours"):
                await imports._transcribe_audio_diarized(path, "wav", uuid.uuid4(), None)
        with patch.object(imports, "_process_audio_import", side_effect=RuntimeError("test")):
            with self.assertRaises(RuntimeError):
                await imports._run_audio_import_job(uuid.uuid4(), uuid.uuid4(), directory, "wav")
        self.assertFalse(path.parent.exists())

    def test_multipart_size_checked_with_and_without_content_length(self):
        app = FastAPI()
        app.add_middleware(uploads.MultipartLimitMiddleware)

        @app.post("/upload")
        async def upload(file: UploadFile):
            return {"ok": True}

        with TestClient(app) as client, patch.object(uploads, "MIB", 128), patch.object(uploads, "DOCUMENT_LIMIT", 256):
            self.assertEqual(client.post("/upload", files={"file": ("a", b"abc")}).status_code, 200)
            self.assertEqual(client.post("/upload", files={"file": ("a", b"a" * 500)}).status_code, 413)
            response = client.post(
                "/upload", headers={"content-type": "multipart/form-data; boundary=example"},
                content=iter([b"--example\r\n", b"b" * 500]),
            )
            self.assertEqual(response.status_code, 413)
