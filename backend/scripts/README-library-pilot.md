# Local objection and briefing comparison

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

Expect ten objection calls, two lens calls, one arbitration call and four
settled sections. Each window starts with an empty recent-objection list.
The briefing uses the same transcript and roster without saved insights,
directives or documents. Compare like-for-like runs with the same model.
Record a failure rather than counting a failed call as a correct rejection.

* `correct_detection` means the presence or absence of any item matches the
  window label. Reporting two items for one objection passes that test.
* `assigned` counts items with roster IDs. `single_correct_speaker` is stricter.
  It requires exactly one item and the expected speaker in a positive window.
  It is null on neutral windows. Check the content separately.
* Compare the settled sections with `expected`. Check each fact, owner and
  deadline against the referenced turns. Watch for a resolved concern
  reappearing as a blocker or an open question becoming a commitment.

These are isolated local calls. The test omits live orchestration, cross-window
deduplication, signals and the synthesizer. It measures local token counts.
Provider cache hits, costs and savings require separate evidence.
