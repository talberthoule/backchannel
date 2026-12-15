"""Search stored, shielded meeting text locally. No provider or vault lookups."""

import uuid
from weakref import WeakKeyDictionary
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.indexes_029 import HAS_ICU
from app.models import Question, Session, TranscriptEntry


class MeetingSearch(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    query: str = Field(default="", max_length=160, pattern=r"^[^\x00]*$")
    mode: Literal["all", "questions", "commitments", "recurring"] = "all"
    offset: int = Field(default=0, ge=0, le=2_147_483_647)
    limit: int = Field(default=20, ge=1, le=50)


class MeetingMatch(BaseModel):
    session_id: uuid.UUID
    name: str
    date: datetime
    kind: Literal["meeting", "transcript", "insight"]
    id: uuid.UUID
    item_type: str
    snippet: str
    meetings: int


class MeetingResults(BaseModel):
    matches: list[MeetingMatch]
    has_more: bool


def _rows(kind, model, body, at, item_type=literal(""), meetings=literal(1)):
    stmt = select(
        Session.id.label("session_id"), Session.name,
        func.coalesce(Session.started_at, Session.created_at).label("date"),
        literal(kind).label("kind"), model.id.label("id"),
        item_type.label("item_type"), body.label("body"), at.label("at"),
        meetings.label("meetings"),
    ).select_from(Session).where(Session.state == "completed")
    if model is not Session:
        stmt = stmt.join(model, model.session_id == Session.id)
    return stmt


def _fold(value, use_icu):
    return func.lower(value.collate("und-x-icu") if use_icu else value)


def _matches(value, query, use_icu):
    return _fold(value, use_icu).contains(query.lower(), autoescape=True)


def _recurrences(use_icu):
    # Match the same wording across distinct calls. Preserve amounts, dates,
    # word order and internal punctuation. Shield aliases are session scoped.
    key = _fold(func.rtrim(func.trim(Question.question), " .!?"), use_icu)
    for space in ("\n", "\t", "\r", "  ", "  ", "  "):
        key = func.replace(key, space, " ")
    actions = (
        select(Question.id, Question.session_id, key.label("wording"))
        .join(Session, Session.id == Question.session_id)
        .where(
            Session.state == "completed", Question.item_type == "action_item",
            Question.dismissed.is_(False), key != "",
            ~func.upper(Question.question).regexp_match(r"[A-Z]+_[0-9]+"),
        ).cte("actions")
    )
    count = func.count(func.distinct(actions.c.session_id))
    repeated = (
        select(actions.c.wording, count.label("meetings")).group_by(actions.c.wording)
        .having(count > 1).subquery()
    )
    return (
        _rows("insight", Question, Question.question, Question.created_at, Question.item_type, repeated.c.meetings)
        .join(actions, actions.c.id == Question.id)
        .join(repeated, repeated.c.wording == actions.c.wording)
    )


def _all_insights(query, use_icu):
    # Filter the actual indexed columns first. Pick the first visible hit
    # for the snippet only after filtering, never search a computed CASE.
    columns = (
        (Question.question, None),
        (Question.answer_summary, Question.answered),
        (Question.followup_question, Question.needs_followup),
        (Question.rationale, None),
        (Question.source_context, None),
    )
    choices = []
    for column, visible in columns:
        match = _matches(column, query, use_icu)
        choices.append((match if visible is None else visible & match, column))
    body = case(*choices[:-1], else_=Question.source_context)
    return _rows("insight", Question, body, Question.created_at, Question.item_type).where(
        Question.dismissed.is_(False), or_(*(match for match, _ in choices))
    )


def _insights(mode, query, use_icu):
    if mode == "all":
        return _all_insights(query, use_icu)
    if mode == "recurring":
        rows = _recurrences(use_icu)
        return rows.where(_matches(Question.question, query, use_icu)) if query else rows

    followup = Question.needs_followup.is_(True) & (Question.followup_question != "")
    body = Question.question
    if mode == "questions":
        body = case((followup, Question.followup_question), else_=body)
    rows = _rows("insight", Question, body, Question.created_at, Question.item_type).where(
        Question.dismissed.is_(False)
    )
    if mode == "questions":
        rows = rows.where(
            Question.item_type == "question", Question.answered.is_(False) | Question.needs_followup.is_(True)
        )
        if query:
            rows = rows.where(
                (followup & _matches(Question.followup_question, query, use_icu))
                | (followup.is_not(True) & _matches(Question.question, query, use_icu))
            )
        return rows
    rows = rows.where(Question.item_type == "action_item")
    return rows.where(_matches(Question.question, query, use_icu)) if query else rows


def _statement(search, use_icu=False):
    if search.mode == "all":
        rows = _rows("meeting", Session, Session.name, Session.created_at)
        if search.query:
            transcripts = _rows("transcript", TranscriptEntry, TranscriptEntry.text, TranscriptEntry.timestamp)
            rows = union_all(
                rows.where(_matches(Session.name, search.query, use_icu)),
                transcripts.where(_matches(TranscriptEntry.text, search.query, use_icu)),
                _insights(search.mode, search.query, use_icu),
            )
    else:
        rows = _insights(search.mode, search.query, use_icu)
    hits = rows.subquery()
    return select(hits).order_by(
        hits.c.date.desc(), hits.c.session_id, hits.c.kind, hits.c.at, hits.c.id,
    ).offset(search.offset).limit(search.limit + 1)


def _snippet(body: str, query: str) -> str:
    start = max(0, body.lower().find(query.lower()) - 65)
    end = start + 260
    return ("..." if start else "") + body[start:end] + ("..." if len(body) > end else "")


_icu_by_engine = WeakKeyDictionary()


async def _use_icu(db):
    # Match the expression indexes for ASCII and Unicode searches alike.
    # Some desktop databases use --no-locale and ship without ICU.
    engine = db.get_bind().engine
    if engine.dialect.name != "postgresql":
        return False
    if engine not in _icu_by_engine:
        _icu_by_engine[engine] = bool(await db.scalar(HAS_ICU))
    return _icu_by_engine[engine]


async def search_meetings(db: AsyncSession, search: MeetingSearch) -> MeetingResults:
    use_icu = await _use_icu(db) if search.query or search.mode == "recurring" else False
    rows = (await db.execute(_statement(search, use_icu))).mappings().all()
    return MeetingResults(
        matches=[
            MeetingMatch(**row, snippet=_snippet(row.body, search.query))
            for row in rows[:search.limit]
        ],
        has_more=len(rows) > search.limit,
    )
