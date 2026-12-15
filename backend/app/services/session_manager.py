import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Directive, Document, TranscriptEntry
from app.services.gemini_files import summarize_document
from app.services.pii import shield

logger = logging.getLogger(__name__)


async def get_active_directives(session_id: uuid.UUID, db: AsyncSession) -> list[str]:
    result = await db.execute(
        select(Directive.text).where(Directive.session_id == session_id, Directive.active.is_(True))
    )
    return list(result.scalars().all())


async def get_document_summaries(session_id: uuid.UUID, db: AsyncSession) -> str:
    """Session document context, summarized at most once per document.

    Stored summaries (cloud-generated or Privacy First local extracts) are
    plain reads. A cloud-uploaded document without one is summarized via
    Gemini on first use and the result persisted (ALP-181); failures are not
    persisted, so a transient error retries on the next read.
    """
    result = await db.execute(
        select(Document).where(Document.session_id == session_id)
    )
    docs = result.scalars().all()
    if not docs:
        return ""

    summaries = []
    filled = False
    settings = await shield.get_settings(db)
    for doc in docs:
        filename = await shield.protect_text(db, session_id, doc.filename, settings=settings)
        if doc.summary:
            summary = await shield.protect_text(db, session_id, doc.summary, settings=settings)
            summaries.append(f"### {filename}\n{summary}")
            continue
        if settings.enabled or not doc.gemini_file_uri:
            continue
        try:
            summary = await summarize_document(doc.gemini_file_uri, session_id=session_id)
        except Exception as e:
            logger.error("Document summarization failed (%s)", type(e).__name__)
            summaries.append(f"### {filename}\n(Summary unavailable)")
            continue
        doc.summary = summary
        doc.summary_source = "gemini"
        filled = True
        summaries.append(f"### {filename}\n{summary}")

    # Protecting a pre-shield document can mint new tokens. Persist them
    # before a separate model session reads the vault.
    if filled or settings.enabled:
        await db.commit()

    return "\n\n".join(summaries)


async def get_next_sequence(session_id: uuid.UUID, db: AsyncSession) -> int:
    result = await db.execute(
        select(TranscriptEntry.sequence)
        .where(TranscriptEntry.session_id == session_id)
        .order_by(TranscriptEntry.sequence.desc())
        .limit(1)
    )
    last = result.scalar_one_or_none()
    return (last or 0) + 1
