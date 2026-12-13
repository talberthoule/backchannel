"""Run only the fictional library meeting against an authenticated local llama-server.

Import the chosen backend checkout using PYTHONPATH. No production provider
client, database, live endpoint configuration or meeting export is needed.
"""
from __future__ import annotations

import asyncio
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

from app.services import briefing_synthesis as briefing, llm, meeting_context
from app.services.agents import objection_handler, speaker_context as speakers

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
        "correct_detection": bool(items) == bool(targets),
        "single_correct_speaker": (
            len(items) == 1 and assigned == [targets[0].speaker_id] if targets else None
        ),
    }


def local_generation(source, system, prompt, schema, hint=None):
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
    # A literal loopback address and HTTPConnection avoid proxies and redirects.
    conn = HTTPConnection("127.0.0.1", port, timeout=300)
    try:
        conn.request("POST", "/v1/chat/completions", json.dumps(payload),
                     {"Content-Type": "application/json", "Authorization": "Bearer " + key})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{source} returned HTTP {response.status}")
        result = json.loads(response.read())
    finally:
        conn.close()
    choice = result["choices"][0]
    if choice["finish_reason"] != "stop":
        raise RuntimeError(f"Incomplete {source} response")
    usage = result["usage"]
    print(json.dumps(dict(source=source, input_tokens=usage["prompt_tokens"],
                          output_tokens=usage["completion_tokens"])), flush=True)
    return llm.parse_json_response(choice["message"]["content"], schema)


def render(template, context, **kwargs):
    if hasattr(meeting_context, "format_prompt_layers"):
        return meeting_context.format_prompt_layers(template, context, mode="post_call", **kwargs)
    return None, meeting_context.format_prompt_with_meeting_context(template, context, mode="post_call", **kwargs)


def settled_brief(context, roster, rows, aliases):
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
        system, prompt = render(template, context, **common)
        result = local_generation(f"brief_{name}_lens", system, prompt, lens, briefing._response_contract(lens))
        drafts[f"{name}_lens_json"] = briefing._model_json(result)
    system, prompt = render(briefing.BRIEF_ARBITER_PROMPT, context, **drafts)
    schema = briefing.BriefArbiterOutput
    return local_generation("brief_arbiter", system, prompt, schema, briefing._response_contract(schema))


async def run():
    context, roster, windows, expected = load_meeting()
    compact = hasattr(speakers, "build_speaker_aliases")
    aliases = speakers.build_speaker_aliases(roster) if compact else {}

    async def generate(_model, prompt, schema, **kwargs):
        return local_generation("objection_handler", kwargs.get("system"), prompt, schema)

    # Fresh instances isolate each decision from previous generations.
    with patch.object(objection_handler, "generate_json", generate):
        for i, rows in enumerate(windows, 1):
            agent = objection_handler.ObjectionHandlerAgent(meeting_context_text=context)
            lines = [
                speakers.format_transcript_segment(
                    r.text, r.speaker.name, r.speaker_id, r.speaker.speaker_type,
                    **({"alias": aliases[r.speaker_id]} if compact else {}),
                ) for r in rows
            ]
            items = await agent.run_cycle("\n".join(lines), [], roster)
            if (agent.last_outcome or {}).get("kind") not in ("insights", "no_findings"):
                raise RuntimeError(f"Objection trial {i} failed")
            print(json.dumps(dict(window=i, **score_window(rows, items, expected))), flush=True)
    report = settled_brief(context, roster, [r for window in windows for r in window], aliases)
    for name in expected:
        if name == "objection_turns":
            continue
        # Human review of these fictional sections is separate from the counters.
        items = [dict(title=x.title, summary=x.summary, owner=x.owner) for x in getattr(report, name)]
        print(json.dumps({"section": name, "items": items}), flush=True)


if __name__ == "__main__":
    asyncio.run(run())
