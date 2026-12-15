---
name: reels-fabric
description: >
  Create professional vertical videos, Reels, Shorts and TikTok from local footage, narration, photos and brand assets. Use for video editing, subtitles, motion graphics, transitions, voice-over synchronization and rendering.
---

# Reels Fabric

Use the existing IT Reelsmaker engine located at:

`plugins/it-reelsmaker/skills/it-reelsmaker/`

Read the original workflow and relevant references before editing. The original skill is the craft specification; its scripts and Remotion components are the implementation. Keep client media in `workspace/jobs/<job_id>/` and brand data in `workspace/brands/`. Never overwrite or delete user inputs.

Do not require Claude Code or any Anthropic API. Use Codex file reading, PowerShell, image inspection, code editing and ordinary conversation. Run commands from the repository root with `.venv/Scripts/python.exe fabric.py ...`; never rely on a globally installed Python. Engine paths are resolved from this skill/repository, not the current shell directory.

The supported factory runtime is Python 3.12.x. `setup.ps1` selects only Python 3.12, and a direct `fabric.py` launch through another Python re-executes through the local `.venv` when available. Relative CLI paths resolve from the repository root. Use `fabric.py doctor --deep` or `fabric.py browser check` for one isolated system Chrome launch; these commands report browser errors and do not retry automatically. If Chrome fails under Codex GPU restrictions, run the same command from ordinary PowerShell.

Use local `faster-whisper` by default. Do not download footage or send client media to an external service without explicit permission. Do not use paid APIs without explicit permission. A local, CPU-only workflow is supported; CUDA is optional.

## Voice-over production workflow

1. Read `AGENTS.md`, this skill, the original `SKILL.md`, `references/scripts.md`, `references/no-speaker.md`, `references/brands.md`, `references/profiles.md`, `references/typography.md`, `references/camera.md`, `references/scenes.md`, `references/pitfalls.md`, and other relevant craft references. Inspect existing brand rules and assets.
2. Ask ordinary concise questions for missing creative decisions: intended audience/goal, style (`premium`, `dynamic`, `advertising`), CTA, whether identifiable strangers may appear, brand and logo preferences. Respect `approval_mode`. Never invoke Claude slash commands or `AskUserQuestion`.
3. Run `.venv/Scripts/python.exe fabric.py doctor`. Create an isolated job using `.venv/Scripts/python.exe fabric.py create-job --id <id>`, copy provided media into `workspace/jobs/<id>/input/`, and edit `job.json`. Input paths are relative to the job directory. Never use source media in place.
4. Run `.venv/Scripts/python.exe fabric.py inspect --job <id>`. It validates inputs, probes media, copies them to isolated engine work, extracts a local word-timed transcript and video contact frames. Review transcript and frames yourself. Correct transcription errors from listening/evidence; do not invent speech.
5. Build a semantic shot plan on the narration timeline. Every narration word must remain; do not stretch video or trim voice to fit. Select footage spans that match the spoken idea, vary shot scale and camera motion deliberately, mute source video audio, and use stills/graphics when footage is insufficient. Never fetch stock automatically. Keep strangers out unless permission is established.
6. Write a valid original-engine `cut.json` with voice ranges and picture blocks (see `references/no-speaker.md`). Use `visual_plan.py init`, then `visual_plan.py validate` and `visual_plan.py md`. Apply the job style by mapping it to an existing brand tone/profile in `reel.json`; do not replace kit styles.
7. Honor manual approval before rendering. Review the plan/contact sheets with the user and record `{"approved": true}` in `work/approved.json` only after the user says yes. Auto approval is allowed only when the job explicitly says `approval_mode: auto`.
8. Run `.venv/Scripts/python.exe fabric.py render --job <id>` for the existing Remotion voiceover workflow. For frame-based HyperFrames/Remotion projects on Windows, submit through the approved local render runner (`fabric.py runner submit --project <path>`), then poll status and inspect the result. The runner setup is a one-time user-level Scheduled Task that requires explicit user approval; do not ask the user to start PowerShell for each render. Reuse `cut.py`, `visual_plan.py`, `kit.py`, Remotion and the original kit. Preserve narration and apply subtitles, transitions, virtual camera, graphics and music only when their job settings and valid engine data support them.
9. Review the rendered MP4 and run the available original checks. Verify output with `ffprobe`; never claim success unless a valid 1080x1920 video with audio exists. Record failures and limitations in `status.json` / `report.json`.

The adapter can prepare a draft engine file, but Codex must supply semantic decisions. Do not claim that CLI-generated placeholder shots are a finished montage plan. Remotion transitions supported by the existing kit and scene tones should be used intentionally; do not assign random effects. Premium means calm motion and sparse effects, dynamic means faster motivated changes, advertising means a clear hook, benefits and CTA.

## Commands and deliverables

- `.venv/Scripts/python.exe fabric.py doctor`
- `.venv/Scripts/python.exe fabric.py create-job --id demo-001`
- `.venv/Scripts/python.exe fabric.py inspect --job demo-001`
- `.venv/Scripts/python.exe fabric.py plan --job demo-001`
- `.venv/Scripts/python.exe fabric.py render --job demo-001`
- `.venv/Scripts/python.exe fabric.py status --job demo-001`
- `.venv/Scripts/python.exe fabric.py cancel --job demo-001`

Store final MP4, cover, subtitles and report under `workspace/jobs/<id>/output/`; analysis artifacts and logs under `work/`. Explain any deliverable the underlying pipeline could not create. Never report successful rendering unless a valid output MP4 exists.

## References

The original engine's references are in `plugins/it-reelsmaker/skills/it-reelsmaker/references/`. For voice-over always read `no-speaker.md`; for graphics, brands, scenes, camera, typography, scripts, profiles, and pitfalls read their corresponding reference files before making decisions.

## Codex migration map

The original `SKILL.md` has complete numbered workflows for environment/brands, editing rules, frame grid, styles, subtitles, content/profile, inspection, transcript/cut, visual plan, skits/CTA, camera, techniques/scenes, asset libraries, mastering, delivery, quality checklist and hardware limits. Read and apply the relevant numbered sections before each matching stage; the reference table at its end is the routing map. Where the original instructions refer to `${CLAUDE_SKILL_DIR}`, use the repository path above. Replace `AskUserQuestion` with a concise normal Codex message, `/config` with `config/reels-fabric.json` and job/brand JSON, `CLAUDE.md` with `AGENTS.md`, plugin version metadata with `plugins/it-reelsmaker/CHANGELOG.md`, and plugin doctor invocation with `.venv/Scripts/python.exe fabric.py doctor`. Do not use `.claude-plugin` as runtime config. Treat legacy migration notes involving `~/.claude/` as inapplicable unless a user explicitly requests recovery of old data.

Never require Claude Code or Anthropic API. Support Windows PowerShell and local execution. Preserve original license and attribution.
