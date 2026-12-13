"""Run only the fictional library meeting against an authenticated local llama-server.

Import the chosen backend checkout using PYTHONPATH. No production provider
client, database, live endpoint configuration or meeting export is needed.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

from app.services import briefing_synthesis as briefing, llm, meeting_context
from app.services.agents import (
    consolidated_analyst, objection_handler, speaker_context as speakers, strategic_signals, synthesizer,
)
from app.services.agents.orchestrator import _texts_similar
from app.services.speaker_name_rewriter import replace_speaker_labels

TAG = re.compile(r"\bS[0-9]+\b", re.IGNORECASE)

FIXTURE = Path(__file__).parent / "fixtures" / "library_pilot.json"


def load_meeting():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    # Never add the answer key to the context passed to a model.
    expected = data.pop("expected")
    roster = [
        dict(person, id=str(uuid5(NAMESPACE_URL, "library-pilot/" + person["name"])),
             display_name="", display_name_enabled=False)
        for person in data["speakers"]
    ]
    by_name = {person["name"]: SimpleNamespace(**person) for person in roster}
    windows = []
    sequence = 0
    for window in data["windows"]:
        rows = []
        for name, text in window:
            sequence += 1
            person = by_name[name]
            rows.append(SimpleNamespace(
                id=str(uuid5(NAMESPACE_URL, f"library-pilot/turn/{sequence}")),
                sequence=sequence, text=text, speaker_id=person.id, speaker=person,
            ))
        windows.append(rows)
    return data["context"], roster, windows, expected


def score_window(rows, items, expected):
    targets = [r for r in rows if r.sequence in expected["objection_turns"]]
    if len(targets) > 1:
        raise ValueError("Only one labeled objection per trial is supported")
    assigned = [item["speaker_id"] for item in items if item.get("speaker_id")]
    return {
        "positive": bool(targets), "items": len(items), "assigned": len(assigned),
        "correct_ids": assigned.count(targets[0].speaker_id) if targets else None,
        "correct_detection": bool(items) == bool(targets),
        "single_correct_speaker": (
            len(items) == 1 and assigned == [targets[0].speaker_id] if targets else None
        ),
    }


def local_generation(source, system, prompt, schema, hint=None, *, repeat=False):
    port = int(os.environ["LIBRARY_PILOT_PORT"])
    key = os.environ["LIBRARY_PILOT_KEY"]
    if not key:
        raise ValueError("Supply the temporary local server key")
    messages = [{"role": "system", "content": system}] if system else []
    contract = llm._contract_prompt(prompt, hint or llm._default_schema_hint(schema))
    messages.append({"role": "user", "content": contract})
    payload = {
        "model": "library-pilot", "temperature": 0, "top_k": 1, "seed": 885,
        "max_tokens": 8192, "cache_prompt": False, "messages": messages,
        "response_format": llm._response_format("json_schema", schema),
    }
    body = json.dumps(payload)
    first = _ask(source, port, key, body, schema, "first")
    if repeat:
        second = _ask(source, port, key, body, schema, "repeat")
        emit(comparison=source, same_output=first == second)
    return first


def _ask(source, port, key, body, schema, attempt):
    # A literal loopback address and HTTPConnection avoid proxies and redirects.
    conn = HTTPConnection("127.0.0.1", port, timeout=300)
    try:
        conn.request("POST", "/v1/chat/completions", body,
                     {"Content-Type": "application/json", "Authorization": "Bearer " + key})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{source} returned HTTP {response.status}")
        result = json.loads(response.read())
    finally:
        conn.close()
    choice = result["choices"][0]
    usage = result.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    tokens = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
    valid = all(type(value) is int and value >= 0 for value in tokens)
    if choice["finish_reason"] != "stop":
        reason = "length" if choice["finish_reason"] == "length" else "incomplete"
        emit(source=source, attempt=attempt, error=reason,
             input_tokens=tokens[0] if valid else None, output_tokens=tokens[1] if valid else None)
        raise RuntimeError(f"Incomplete {source} response")
    if not valid:
        raise RuntimeError(f"Missing or invalid {source} usage on {attempt}")
    emit(source=source, attempt=attempt, input_tokens=tokens[0], output_tokens=tokens[1])
    return llm.parse_json_response(choice["message"]["content"], schema)


def render(template, context, **kwargs):
    if hasattr(meeting_context, "format_prompt_layers"):
        return meeting_context.format_prompt_layers(template, context, **kwargs)
    return None, meeting_context.format_prompt_with_meeting_context(template, context, **kwargs)


def settled_brief(context, roster, rows, aliases, request):
    args = (aliases,) if aliases else ()
    common = dict(
        speakers_text=speakers.format_speakers_list(roster, *args),
        transcript_text=briefing._format_transcript_entries(rows, *args),
        directives_text="(No directives set)", document_summaries="(No documents)",
        insights_text="(No insights yet)",
    )
    lens = briefing.BriefLensOutput
    drafts = {}
    for name, template in (("meeting", briefing.BRIEF_MEETING_LENS_PROMPT),
                           ("discovery", briefing.BRIEF_DISCOVERY_LENS_PROMPT)):
        system, prompt = render(template, context, mode="post_call", **common)
        result = request(f"brief_{name}_lens", system, prompt, lens, briefing._response_contract(lens))
        drafts[f"{name}_lens_json"] = briefing._model_json(result)
    system, prompt = render(briefing.BRIEF_ARBITER_PROMPT, context, mode="post_call", **drafts)
    schema = briefing.BriefArbiterOutput
    return request("brief_arbiter", system, prompt, schema, briefing._response_contract(schema))


def insight_counts(items, roster, aliases):
    """Replay the pre-save prose scrub and similarity check within one cycle."""
    names = {aliases[p["id"]]: p["name"] for p in roster if p["id"] in aliases}
    before = after = 0
    kept = []
    for item in items:
        fields = [item.get(key) or "" for key in ("question", "rationale", "source_context")]
        before += sum(len(TAG.findall(value)) for value in fields)
        if names:
            fields = [replace_speaker_labels(value, names) for value in fields]
        if any(_texts_similar(fields[0], seen) for seen in kept):
            continue
        kept.append(fields[0])
        after += sum(len(TAG.findall(value)) for value in fields)
    return dict(duplicates=len(items) - len(kept), retained=len(kept),
                raw_tags=before, retained_tags=after)


def transcript(rows, aliases):
    return "\n".join(
        speakers.format_transcript_segment(
            r.text, r.speaker.name, r.speaker_id, r.speaker.speaker_type,
            **({"alias": aliases[r.speaker_id]} if aliases else {}),
        ) for r in rows
    )


def prior_question(row):
    # A fixed earlier question keeps the synthesizer input independent of
    # differences in generated replies, wall-clock time and the answer key.
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    question = SimpleNamespace(
        id=uuid5(NAMESPACE_URL, "library-pilot/question"), item_type="question",
        question=row.text, speaker=row.speaker, speaker_id=row.speaker_id,
        rationale="", agent_source="consolidated_analyst", answered=False,
        answer_summary="", starred=False, enrichment_notes="", created_at=now, updated_at=now,
    )
    return synthesizer._build_insights_json([question], now=now)


async def live_checks(context, roster, rows, aliases, generate, request):
    args = (aliases,) if aliases else ()
    recent = rows[-30:]
    window = transcript(recent, aliases)
    with patch.object(consolidated_analyst, "generate_json", generate):
        agent = consolidated_analyst.ConsolidatedAnalystAgent(meeting_context_text=context)
        items = await agent.run_cycle(window, [], "", roster)
    if (agent.last_outcome or {}).get("kind") not in ("insights", "no_findings"):
        raise RuntimeError("Analyst trial failed")
    emit(cycle="consolidated_analyst", items=len(items),
         assigned=sum(bool(item.get("speaker_id")) for item in items),
         **insight_counts(items, roster, aliases))

    system, prompt = render(
        synthesizer.PRINCIPAL_AGENT_PROMPT, context,
        insights_json=prior_question(rows[1]),
        transcript_text=synthesizer._format_transcript_entries(recent, *args),
    )
    updates = request("synthesizer", system, prompt, synthesizer.SynthesizerOutput)
    emit(cycle="synthesizer", operations=len(updates.items))

    system, prompt = render(
        strategic_signals.STRATEGIC_SIGNALS_PROMPT, context, mode="live",
        speakers_text=speakers.format_speakers_list(roster, *args), transcript_text=window,
        directives_text="(No directives set)", document_summaries="(No documents uploaded)",
        insights_text=briefing._format_insights([]),
    )
    schema = briefing.BriefArbiterOutput
    signals = request("strategic_signals", system, prompt, schema, briefing._response_contract(schema))
    sections = (getattr(signals, k) for k in briefing.BriefLensOutput.model_fields)
    emit(cycle="strategic_signals", items=sum(len(items) for items in sections if isinstance(items, list)))


def _reference_key(value):
    key = value.strip()
    if key.startswith("[") and key.endswith("]"):
        return key[1:-1]
    return key


def check_references(item, by_id):
    """Audit the declared row and the alternate ID without repairing either."""
    checks = []
    for ref in item.evidence_refs:
        key = _reference_key(ref.transcript_id)
        declared = by_id.get(key)
        # The arbiter can move the actual row to id, leaving a non-empty
        # schema example in transcript_id. Never use an insight as a row.
        kind = ref.type.strip().casefold()
        alternate = None
        if kind == "transcript" or (not kind and not ref.insight_id and not ref.source_id):
            alternate = by_id.get(_reference_key(ref.id))
        row = declared or alternate
        quote = " ".join(ref.quote.split()).casefold()
        matches = [r.sequence for r in by_id.values()
                   if quote and quote in " ".join(r.text.split()).casefold()]
        checks.append(dict(
            turn=row.sequence if row else None,
            reference="found" if row else "unknown" if key else "missing",
            transcript_id_turn=declared.sequence if declared else None,
            general_id_turn=alternate.sequence if alternate else None,
            literal_quote=(row.sequence in matches if quote and row else None),
            quote_turns=matches if quote else None,
        ))
    return checks


def emit(**record):
    print(json.dumps(record), flush=True)


async def objection_checks(context, roster, windows, expected, aliases, generate):
    # Fresh instances isolate each decision from previous generations.
    with patch.object(objection_handler, "generate_json", generate):
        for i, window in enumerate(windows, 1):
            agent = objection_handler.ObjectionHandlerAgent(meeting_context_text=context)
            items = await agent.run_cycle(transcript(window, aliases), [], roster)
            if (agent.last_outcome or {}).get("kind") not in ("insights", "no_findings"):
                raise RuntimeError(f"Objection trial {i} failed")
            emit(window=i, **score_window(window, items, expected), **insight_counts(items, roster, aliases))


async def run(*, scope="baseline", repeat=False):
    context, roster, windows, expected = load_meeting()
    aliases = speakers.build_speaker_aliases(roster) if hasattr(speakers, "build_speaker_aliases") else {}
    rows = [row for window in windows for row in window]

    def request(*args):
        if repeat:
            return local_generation(*args, repeat=True)
        return local_generation(*args)

    async def generate(_model, prompt, schema, **kwargs):
        return request(kwargs["source"], kwargs.get("system"), prompt, schema)

    if scope != "brief":
        await objection_checks(context, roster, windows, expected, aliases, generate)
    if scope in ("live", "all"):
        await live_checks(context, roster, rows, aliases, generate, request)
    if scope == "live":
        return

    report = settled_brief(context, roster, rows, aliases, request)
    by_id = {str(row.sequence) if aliases else row.id: row for row in rows}
    for name in expected:
        if name == "objection_turns":
            continue
        # Human review of these fictional sections is separate from the counters.
        items = [dict(title=x.title, summary=x.summary, owner=x.owner,
                      references=check_references(x, by_id)) for x in getattr(report, name)]
        emit(section=name, items=items)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=("baseline", "live", "brief", "all"), default="baseline")
    parser.add_argument("--repeat", action="store_true", help="Send each frozen request twice.")
    asyncio.run(run(**vars(parser.parse_args())))
