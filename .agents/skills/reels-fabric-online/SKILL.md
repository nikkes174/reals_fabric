---
name: reels-fabric-online
description: >
  Optional online sources for Reels Fabric, including stock footage, licensed memes, cloud transcription, translation, generated footage or voice. Use only when the user explicitly permits the named external service or paid action.
---

# Reels Fabric Online

This is an optional add-on to `.agents/skills/reels-fabric/SKILL.md`. Read that skill first, then use the existing scripts and references in `plugins/it-reelsmaker-online/skills/it-reelsmaker-online/`.

The core pipeline is local and remains the default. Before any upload, download, cloud processing or paid generation, state what data leaves the computer, the provider, license/price and purpose, then obtain explicit user permission. Never infer permission from `allow_external_services`; the user must explicitly allow the specific action. Never ask for keys in chat. Keep keys outside the repository and mask them in output/logs.

The existing add-on may support stock, Openverse, generation, cloud transcription/translation and hosted cut-outs. Read `references/sources.md`, `generation.md` or `voice.md` as applicable and inspect the actual scripts/CLI before use. Use only the original supported commands; never invent endpoints or commands. Ensure that external footage has commercial-use rights and attribution, and never upload client media without explicit permission.

For add-on linking, replace the old plugin-root variable with the absolute repository script path `plugins/it-reelsmaker-online/skills/it-reelsmaker-online/scripts/reels_online.py`. Invoke it with `.venv/Scripts/python.exe` and the current job workspace, and inspect `--help` first. Never use a globally installed Python. Add-on paths/keys must remain outside client assets and version control. The core `fabric.py` doctor does not automatically link or enable this add-on.

Codex uses ordinary conversation and local file/command/image capabilities. Do not use Claude-specific configuration, hooks, commands, plugin-root variables or Anthropic API. Anthropic translation is not part of the migrated default workflow; use it only if the user explicitly names and authorizes it.
