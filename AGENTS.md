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
