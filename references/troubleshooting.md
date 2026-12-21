# Engine-Level Troubleshooting (macOS)

Engine-maintainer knowledge — not needed to *run* workflows. Read this when the MCP server, the F9 recorder, or template resolution breaks at the engine layer, or when migrating/reinstalling the engine.

## 1. pynput `Key.insert` guard (macOS)

macOS pynput has no `Key.insert`. Every reference in `vision_engine.py` / `record_actions.py` must be guarded with `hasattr(keyboard.Key, "insert")` (conditional dict entry). Unguarded references crash the module import, which kills the MCP server AND the F9 recorder together. Upstream packages ship it unguarded — re-check this guard after every rebuild/reinstall.

## 2. Template resolution & shadowing order

Templates resolve in this order:

1. ref-as-is
2. `APP_DIR/templates/` (portable)
3. `recordings/<source_session>/templates/`
4. any `session_*/templates/`

A portable template with the same basename **shadows** a session template. When migrating recordings between installs: rename colliding templates to unique names and rewrite `template_path` refs to live paths. Absolute paths from the previous install location are dead; the session fallback only rescues them when `source_session` matches and the basename is unambiguous.

## 3. Installer nesting behaviour

The installer's Finder-trash step can silently fail when run headless; the subsequent `cp -R` then **nests** the new copy inside the old skill directory. Move the old skill copy OUT of `~/.hermes/skills/` yourself before installing. The installer's `python3` follows PATH — verify Python 3.10+ first.

## 4. Reinstall / migration

- `saved_workflows/*.json` + `recordings/` are **user data** living in the APP_DIR, not package content — migrate them before the installer replaces the old skill directory.
- MCP mount via `hermes config set mcp_servers.0-tokens.*` lands in NEW sessions only; `run_0tokens.sh` CLI works immediately.
