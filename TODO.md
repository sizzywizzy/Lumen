# TODO

What is still open. Last checked against the working tree on 15 December
2026, when all 404 backend tests and all 76 frontend tests passed offline.

Everything left needs an account, a key or a deploy — nothing in the code is
waiting on a decision.

## Needs your accounts

- [ ] **Finish the audience evaluation on Groq.** The single-prompt
  baseline has scored all 31 films live. The panel has scored 2 of 31, on
  15 December 2026, before the day's token budget ran out; `REPORT.md` says so
  and withholds its headline until 90% of films are live.

  The run is `python -m eval.run predict --predictor lumen --provider groq`,
  then `report`. It resumes: films already scored live are skipped. Groq's free
  tier allows 8,000 tokens a minute and 200,000 a day, and the panel needs five
  or six calls a film, so a full sweep may take more than one day's budget.
  `predict` stops by itself when the day is spent.

  The leakage check is already done against the same model
  (`groq:openai/gpt-oss-20b`, 31 films, none recalled). It only needs
  re-running if the model changes.

- [ ] **Set up the actor knowledge base, if you want it hosted.** The
  Supabase database has no `actors` table and no pgvector extension — checked
  on 15 December 2026 — so the knowledge base has only ever existed locally
  and in the evaluation. To host it: enable pgvector, run
  `backend/migrations/001_actor_knowledge_base.sql`, ingest actors through
  `/api/casting/actors/ingest`, then `scripts/generate_actor_embeddings.py`.
  The hosted API also has no `sentence-transformers` (it is commented out of
  `requirements.txt` for its size), so search would need that installed too.
  Nothing else in Lumen depends on it.

- [ ] **Recapture with a live model.** The README screenshots and
  `assets/screenshots/pipeline.gif` still come from the offline demo, so the
  cast, scenes and reviews in them are Lumen's sample film.

  Attempted on 19 September 2026 and stopped by Gemini's daily quota. Groq
  has the room now: seed a production from an original screenplay, run it,
  confirm every entry in `model_use` reports `live`, then capture the six
  stills in headless Chrome at 1440x900. The GIF needs a terminal recorder
  (asciinema with agg, or vhs); none is installed. A short screen recording of
  the web app would also help, because the hosted API takes about a minute to
  wake.

- [ ] **A second model for the structured-output result.** It ran on
  `groq:openai/gpt-oss-20b`: replies in the wrong shape fell from 25.9% to 0%
  over 255 prompts. One model is one data point. The Gemini arm never got a
  paired prompt (rate limited), and latency was not recorded cleanly in that
  run. To add a model: `python -m eval.structured.run run --provider groq
  --model openai/gpt-oss-120b`, then `report`. It is 510 calls, so it cannot
  share a day's Groq budget with the audience sweep.

### Providers, as of September 2026

- **Groq** works, and is what both evaluations run on. `openai/gpt-oss-20b`
  and `openai/gpt-oss-120b` are what this account has.
- **Gemini** is on the roughly 20-requests-a-day tier, enough for a demo run
  and not for a sweep.
- **Cerebras** answers `402 payment_required`: the free allowance on this
  account is spent and it wants a card, so it is out under the
  free-plans-only rule. The code still supports it for anyone with quota.

## Done

December 2026:

- The actor search defaults to `BAAI/bge-small-en-v1.5`. The evaluation in
  `backend/eval/casting` measured the old default at 19% recall@10 against
  33% for this one and 35% for TF-IDF. No database held vectors from the old
  model, so nothing needed re-embedding.
- A live reply that skips cohorts is asked for them once more. Found by the
  audience evaluation: the model answered a batch of five cohorts with one
  verdict, and the other four took sample output without saying so. The
  re-ask happens once (`elicit_cohorts` in
  `backend/domains/launch/agents/audience_sim.py`), and the stage's trace
  now records why any cohort ended up on sample output.
- An evaluation row that is not counted says why, and `predict` tries a
  rate-limited call five times instead of twice (`--attempts`).
- Groq's "Failed to validate JSON" reply is retried instead of falling back,
  and `report` no longer crashes on the leakage file's `audited_by` header.
- The structured-output report gives a model with no paired prompts one line
  instead of a table of dashes.
- Frontend tests for signing in, creating a production and the shared
  status, money and date helpers.

The September 2026 audit is cleared. Since the last entry:

- The hosted demo is up: <https://lumen-beige-five.vercel.app>, API at
  <https://lumen-api-mwip.onrender.com>, state in Supabase, cross-origin
  access restricted to the Vercel address, all three optional keys set.
  Linked from the README.
- The sign-in rate limit counts per network on Render, as
  `LUMEN_TRUSTED_PROXY_HOPS=1` assumed. Checked on the live deploy: an address
  driven past the limit gets 429 while a second network still gets the plain
  "incorrect password" answer, so one network cannot lock out another.
- The old intake form is gone. `/new` had replaced it; `/intake` was reachable
  by address only, so the page, its route, the context call only it made and
  its styles were removed.
- An invite hands out exactly `max_uses` places. The count is claimed in one
  step before an account or a membership is written, and handed back if the
  redemption then fails, so two people redeeming the last place at the same
  moment no longer both get in.
- A pipeline run's record outlives the process. It is written to
  `backend/services/pipeline_store.py` at every phase change, so a run cut
  short by a restart is reported as failed instead of vanishing. A store that
  cannot be written costs the record, never the run.
- Sign-up is one transaction. `cn_register_producer` (in
  `backend/schema_auth.sql`) commits the account, the production, the owner
  membership and the production's first state together. A database without the
  function falls back to the four writes with the account removed again on
  failure.
- The frontend has tests: `npm test` covers the background-run polling, the
  words the sign-off queue puts on screen and the paged log reader. CI runs
  them before the build.
- The two documentation chores are checks now, in
  `backend/tests/test_contracts_in_step.py`: one fails when a phase writes a
  `GlobalState` field its `owns` list does not declare (a background run would
  drop it) or raises an escalation it does not declare, the other when an
  advisor's run controls, `skills.md` and AGENT.md Section 8 disagree.

Before that: async runs polled at 202, saves merged under the production's
lock, slim state reads with ETags and a paged event log, one budget behind the
ledger, Phase V on a panel with no sensitive attributes, crash-safe local JSON,
sign-in rate limits, `defusedxml` for `.fdx` uploads, the agent layer back in
the menu with the sign-off queue on the Overview, a plan that says when it is
Lumen's sample output, and a setup that costs nothing — Tavily plus Gemini's
free tier for the scout, TMDb photos, and a poster Lumen draws itself.

## Not planned

Each of these is cut on purpose: it costs money or prep time and adds nothing
to the system's logic.

- Video, music and rendered campaign assets in Phase VI (Veo, Lyria).
  `agent_visual` and `agent_reel_cutter` produce art-direction specs that go
  through the PR gate; the production's poster is art Lumen draws itself (image
  generation is not in Gemini's free tier).
- Tape decoding and transcription in Phase II (FFmpeg, Whisper).
  `agent_media_proc` passes the tape reference through.
- A LangGraph or Google Cloud Agent Builder rewrite of the orchestrator. The
  explicit state machine in `backend/core/orchestrator/graph.py` stays.
- Billing, workspace transfers and further team administration: a second
  production, leaving one, role changes, ownership transfer, self-service
  password reset, expense editing. The invite flow that exists is complete
  and tested, and that is where it stops.
- A pipeline run history in the API or the dashboard. The records are kept, but
  nothing reads more than the production's last run, so there is no endpoint
  for them.
- Cloud Storage for media.
