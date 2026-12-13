# Local meeting agent comparison

The [library pilot](fixtures/library_pilot.json) is an invented meeting.
Four people discuss one book return machine. The 40 turns form ten independent
objection checks and one continuous transcript for the two briefing lenses and
the arbiter. Five windows contain new objections. The rest cover clarifications,
settled concerns, actions and open questions.

The `expected` object is an answer key for evaluation only. Its one-based turn
numbers identify the person who raised each objection and the evidence for
nine facts in four briefing sections. Keep the fixture fictional. The script
prints the generated briefing text for human review.

## Running the comparison

Use a dedicated, authenticated llama.cpp server on loopback with a local
GGUF file. Use a fresh random key for this server only. The script deliberately
has no provider URL or transcript argument. It does not follow redirects.
Keep the endpoint isolated from cloud routing and private recordings.

1. Install the backend requirements. Set `PYTHONPATH` to the absolute
   `backend` directory of the checkout under test. Run the current script for
   each checkout so that the fixture and scoring code stay the same.
2. Use `LLAMA_API_KEY` in the server process and the same value in
   `LIBRARY_PILOT_KEY` in the test process. Set `LIBRARY_PILOT_PORT` to the
   server port. Keep credentials out of command arguments and result files.
3. Start the local server with the model path and an unused port. For example,
   in a shell with the two variables below defined, use

   ```sh
   llama-server -m "$GGUF" --alias library-pilot --host 127.0.0.1 \
     --port "$LIBRARY_PILOT_PORT" --offline --no-webui --log-disable \
     -c 24576 -np 1 --no-cache-prompt --cache-ram 0 --reasoning off
   ```

4. From the current repository root, run
   `python backend/scripts/library_pilot.py`. Stop the server and discard the
   temporary key when finished. The script fixes the seed at 885, temperature
   at zero, top-k at one and the output limit at 8,192 tokens.

## Reading the JSON lines

The default run has ten objection decisions, two lens calls, one arbitration
call and four settled sections. Each window starts with an empty recent
objection list. The briefing uses the same transcript and roster without
saved insights, directives or documents. Keep the model and settings fixed.

* `--scope live` runs the ten objection decisions plus one call each to the
  analyst, strategic signals and synthesizer. These three calls see turns
  11 through 40. The synthesizer also sees the question from turn 2 with
  a fixed timestamp. No model output from another live call feeds these
  requests. The operation count measures suggestions before persistence.
* `--scope brief` runs only the two lenses and arbiter. `--scope all` runs all
  16 calls across the seven sources.
* `--repeat` sends each request body twice in sequence. Only the first parsed
  result feeds the scoring and downstream calls. In particular, both arbiter
  calls see identical drafts. `same_output` compares parsed responses.
  Each attempt logs its own local token counts. A first attempt can already
  have a warm model. Neither attempt establishes a cache hit or a saving.
* A failed or truncated response or invalid usage stops the run. Record
  incomplete runs separately. Never count an error as a neutral decision.

## Reviewing quality

* `correct_detection` checks whether any item was returned in a labeled
  objection window or no items in a neutral one. Two items for one objection
  pass this check. Inspect the substance of the reply separately.
* `assigned` counts parsed items with roster IDs. In a positive window,
  `correct_ids` counts items attributed to the labeled speaker and
  `single_correct_speaker` requires exactly one such item and no extras.
  Both are null for a neutral window. Detection and assignment scores use
  the items before deduplication.
* For objections and the analyst, `raw_tags` counts bare participant tags in
  question, rationale and source context. The script applies the checkout's
  speaker name replacement and similarity check within each cycle. Compare
  `duplicates`, `retained` and `retained_tags` with the raw outputs. There is
  no cross-window deduplication, database write or scheduler.
* Compare each settled section with the facts, owners and deadlines in
  `expected`. The reference check resolves transcript UUIDs in v0.6.3 and
  line numbers in v0.6.4. An empty list means the item has no references.
  Check `transcript_id_turn` and `general_id_turn` separately. A resolvable
  transcript ID takes precedence. A general ID can supply the row when the
  dedicated field contains a placeholder. `quote_turns` lists every matching
  row, without changing the citation to make a quote fit. A null `literal_quote`
  means there was no quote or resolvable row. True means a substring matched
  after case and whitespace normalization. Read the turn to judge support
  for the claim, even when the quote matches.

All counts come from the loopback model. Provider cache usage, thinking
tokens, billing and savings require separate evidence.
