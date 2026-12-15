# Reels Fabric

This repository is a local AI-assisted video production engine adapted from IT Reelsmaker.

## Runtime

- Windows 10/11
- Python
- Node.js
- FFmpeg and FFprobe
- Remotion
- faster-whisper

## Rules

- Reuse the existing editing engine.
- Never modify or delete source media.
- Keep every client's assets isolated.
- Do not require Claude or Anthropic API.
- Do not use paid APIs without explicit permission.
- Use Russian for user-facing messages.
- Resolve paths independently of the current working directory.
- Never report successful rendering unless a valid output video exists.
- Keep original license and attribution.

## Video production

For video editing requests, use the reels-fabric skill and existing rendering pipeline.

For external stock footage or AI-generated assets, use reels-fabric-online only when explicitly allowed.

## HyperFrames integration

- Keep existing voiceover jobs and ReelKit projects on their current Remotion path.
- Use `.agents/skills/reels-fabric-hyperframes/SKILL.md` for HTML motion design, reference measurement, website capture, official effects, and multi-engine timeline projects.
- Use the official pinned HyperFrames CLI and registry; do not build substitute registry components when an official one is available.
- Put each client's HyperFrames project and copied assets in its own folder. Never write to source media.
- Store multi-engine timelines as `fabric.timeline.json`; keep scene timing in integer frames and convert to seconds only when rendering HTML.
- Keep projects local by default. Do not send telemetry beacons, use cloud render, or call paid APIs without explicit user permission.
- Verify every rendered MP4 with FFprobe before reporting success. Record known limitations in project documentation.
- Never call a render visually reviewed based on FFprobe alone. Save a quality report and contact sheet for agent review.
- Use `fabric.py reference --video <file>` for a hash-keyed local analysis package; `--export` builds a ZIP, and audio enters it only with `--include-audio`.
- Review extracted reference frames before recording any visual style claim. Preserve measured values and mark unavailable transcript, camera motion, music accents, and typography as unknown.
- Extend an existing `workspace/brands/<slug>/brand.json` with style references and published topics; record performance statistics only when the user supplies them.
- Use integer frame offsets for scenes, audio, events, and transition overlap. Audio delay is applied in samples at 48 kHz.
- Source clips must match their scene length. Set `trim_source: true` to allow explicit trimming or `hold_last_frame: true` to allow an explicit tail hold.
- A transition is an explicit overlap: pair neighboring scenes in `transitions`, set `duration_frames`, and set the next scene's `start_frame` to reflect the overlap. The project duration includes the overlap once.
- A `creative_preset` applies distinct camera, transition, graphic, typography, and SFX guardrails. Declare scene values under `creative_metrics`; validation enforces them before render and passes policy to Remotion/ReelKit and HyperFrames HTML. Report arbitrary custom JS/React motion as unverified unless measured.
- When HyperFrames/Chrome is blocked by the Codex sandbox on Windows, Codex and OpenCode should submit the validated project to `fabric.py runner submit`, monitor it with runner status/logs, and retrieve the final path with runner result. The Task Scheduler runner is user-level, accepts only factory-validated timeline projects and fixed render choices, and must only be installed after the user explicitly approves the one-time setup. Do not ask for a PowerShell launch per video.
- Use the runner's `cancel` and `resume` operations for queued/running or interrupted render requests. Keep the per-project scene cache and the user's Chrome profile untouched.
- Use `--quick-preview` to create a separate preview under `.fabric/preview/`; keep the final master separate. Cancel a timeline project with `fabric.py cancel --project <project>`; stop only the process tree recorded by that project.
- Keep HyperFrames and GSAP dependencies local in demo/client projects. Do not rely on remote CDN scripts or fonts during a local render.
- Before delivery, inspect `.fabric/quality-report.json` and its contact sheet, then correct visible defects and render again.
