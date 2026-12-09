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
