# NightShift — Exposure service

Built by a four-seat Band dark factory (Planner / Builder / Checker /
Driver, Gemini CLI seats) for the Dark Factory hackathon. See
`FACTORY.md` for how the factory works and `room.json` for the full,
unedited room session that produced this code.

## Layout

- `mandates/` — generic seat mandates (no task-specific detail)
- `stage-1/` … `stage-4/` — complete, self-contained services; each
  stage widens the previous one. Each folder has its own `Dockerfile`,
  `RUN.md`, and source (`app.py`, Python 3.12 standard library only).
- `room.json` — full Band room export (1,577 messages, unedited)
- `usage.json` — harness usage note (Gemini seats; spend in FACTORY.md)

## Run a stage

```sh
cd stage-4
docker build -t exposure-stage4 .
docker run --rm -p 8080:8080 -e PORT=8080 exposure-stage4
curl http://localhost:8080/health
```

The service needs no outbound network at runtime and keeps its state
on disk so it survives restarts.

## What it does

Exposure tracks which software a fleet runs, which published
advisories it is exposed to, and which upgrades to make each day with
the maintenance slots available: fleet/feed/scans/exposures/daily plan
(stage 1), four package ecosystems with their own version rules,
yanks, freezes and a dashboard (stage 2), dependencies and reading
the past (stage 3), amended/withdrawn advisories, late scans,
accepted risk and failed upgrades (stage 4).
