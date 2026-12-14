---
name: reels-fabric-hyperframes
description: Use Reels Fabric with the official local HyperFrames CLI for motion graphics, website captures, video references, scene rendering, previews, and hybrid Remotion/HyperFrames timelines.
---

# Reels Fabric + HyperFrames

Use the official HyperFrames CLI pinned by `config/hyperframes.dependencies.json`. Its local renderer converts editable HTML/CSS/JavaScript timelines into video and supports deterministic frame seeking. The upstream project is Apache-2.0: <https://github.com/heygen-com/hyperframes>.

## Select a workflow

- Keep existing Reels, voiceover, subtitles, ReelKit, and brand-profile jobs on the current Remotion pipeline (`fabric.py inspect/plan/render --job …`).
- Use `fabric.py motion --id <id>` for a new motion-graphics project.
- Use a `fabric.timeline.json` project for per-scene Remotion, HyperFrames, source video, and transparent HyperFrames overlay clips.
- Use `fabric.py reference --video <file>` for local technical measurements, then inspect the frames yourself before writing a storyboard.
- Use `fabric.py website --url <url> --project <folder>` only when the user supplies or approves that site URL. Keep login cookies, credentials, and private local pages out of external tools.
- Use `fabric.py effects` to search the live official registry. Install a selected official item with `fabric.py effects --add <registry-id> --project <folder>`; do not invent a substitute for an available registry component.

## HyperFrames composition rules

- Keep all project files and client assets in the project folder. Do not alter input media.
- Use one root composition or one sub-composition per scene. Timed elements have stable IDs, `class="clip"`, `data-start`, and `data-duration` in seconds.
- Register a paused GSAP timeline as `window.__timelines[compositionId]`. Use `fromTo` so seeking backward yields the same frame.
- Make every visible state a function of timeline time. Do not use wall-clock timers, unseeded randomness, network requests, or infinite animation loops.
- Follow the official composition format, lint, and render checks: <https://hyperframes.heygen.com/introduction> and <https://hyperframes.heygen.com/catalog/blocks/data-chart>.
- Add local asset dependencies to each scene's `assets` list so only affected scene cache entries are invalidated.
- In a mixed project, put shared music/voiceover in `audio_tracks`; scene audio is not mixed by the Reels Fabric hybrid assembler. Transparent overlays render to WebM with alpha; never use H.264 MP4 for alpha.
- Preview HyperFrames scenes with `fabric.py preview --project <folder>`. A hybrid preview is assembled and opened as a local video; it is not an interactive HyperFrames Studio timeline.

## Skills and services

Use the project's local instructions first. To install or refresh upstream skills in the user's agent environment, the user can run `npx hyperframes skills update`; this upstream command changes its configured skill folders. Do not send HyperFrames beacons or telemetry from this skill. Do not use cloud rendering, paid APIs, HeyGen Cloud, external stock, or hosted generation unless the user explicitly asks and authorizes it.

