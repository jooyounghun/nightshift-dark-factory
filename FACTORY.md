# NightShift — a four-seat dark factory

NightShift is a small autonomous software factory: four coding-agent seats
that plan, build, check, and hand over a finished product in one shared room,
with no human steering during the run.

## Seats

| Seat | Role | Mandate |
| --- | --- | --- |
| Planner | Turns the job into staged work items with verifiable acceptance checks; keeps the stage board; never writes code | `mandates/planner.md` |
| Builder | Implements one item at a time, runs tests, hands off with evidence; never accepts its own work | `mandates/builder.md` |
| Checker | Independently re-runs acceptance checks from a clean state, probes edge cases, accepts or rejects with reproducible evidence | `mandates/checker.md` |
| Driver | Posts the job, owns integration and packaging, closes stages only on Checker acceptance, writes the final handover | `mandates/driver.md` |

## How collaboration works

- Every handoff is a structured message (`HANDOFF / DONE / VERIFIED /
  REJECTED / BLOCKED / NEXT`) routed with @mentions, so the room transcript
  reads like a factory log.
- The Checker is independent of the Builder and reproduces results instead
  of trusting reports. Reject → fix → re-check loops are expected and kept
  visible; they are how quality is enforced, not a failure of the process.
- The Planner keeps a living stage board. The Driver closes a stage only on
  a Checker VERIFIED verdict.
- Mandates are fully generic: roles, handoff formats, stop rules, and quality
  bars only. Everything specific to a job lives in the job message posted to
  the room, never in a mandate.

## Quality bar

- The product builds and runs from a clean container with no outbound
  network access, via a Dockerfile or a single documented start script.
- Every stage has acceptance checks that are run, not asserted.
- No secrets in code, messages, or commits.
- Scope is cut from the end of the plan under pressure, never from
  verification.

## Run record (submitted run, 2026-12-15 to 2026-12-16 KST)

- Fresh room `821bd1a2-d9ab-4404-b912-bb66fccc0fc5`, fresh result repo.
  Stage specs were opened one at a time, only when each stage started.
  The only human input per stage was the dispatched task + spec;
  pacing nudges (single-seat, generic "continue") were used when the
  free-tier quota killed a turn, and are visible in `room.json`.
- Stage 1 VERIFIED 2026-12-15 17:31 KST (39af7c1). Stage 2 VERIFIED
  18:09 KST (2e13b43). Stage 3 VERIFIED 21:40 KST (46c322f, Checker
  implemented after Builder stalled, Builder independently verified).
  Stage 4: Checker implemented and committed d45bcae, Builder rejected
  it with reproducible evidence (missing amendment handler), Checker
  fixed and committed 027bdf4, Driver independently VERIFIED
  2026-12-16 18:48 KST.
- Models, honestly: stages 1-3 ran on `gemini-3.5-flash-lite`. When
  its free daily quota was exhausted on 2026-12-15 evening, seat
  templates and mandate Model lines were switched to
  `gemini-flash-lite-latest` for stage 4 (mandates in this repo name
  the stage-4 model). Harness for every seat: Gemini CLI 0.72.1 (ACP).
- Cost: $0. All seats ran on the Gemini free tier (15 RPM /
  250k input TPM), with strict one-seat-at-a-time sequential pacing
  (`sleep 20` before shell work, `sleep 60` before handoffs). Quota
  deaths, VM replacements (ephemeral installs lost and restored),
  and reject/fix loops are all in the room log; total wall clock was
  about 25 hours including an overnight quota-reset wait.
- Work distribution: Planner dispatched and handed off specs, Builder
  implemented stages 1-2 and verified stage 3, Checker verified
  stages 1-2 and implemented stages 3-4, Driver verified stage 4
  and closed stages. Git history is unamended.
