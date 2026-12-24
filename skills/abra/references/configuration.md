~/.abra/settings.toml via /config or /settings:
```toml
[code_mode]
chai = true
insist = false
[subagents]
enabled = true
default_model = ""
max_parallel = 0
timeout_sec = 0  # unlimited; positive seconds per wave
readonly_default = true
```
Hybrid is enabled by default. Use `abra doctor --json` for configuration diagnostics and `/reload` to validate and reload. `/allonsy` edits `~/.abra/allonsy.toml`: Git and delegation guidance, `[roles]` arrays of routed model IDs (`implementer`, `reviewer`, `problem_solver`) and `[triggers]` mapping quoted shortcuts to prompts. Insist on Code Mode enables Hybrid and asks the model to use chai first. For manual configuration set both chai and insist to true. --code-mode off or --readonly suppresses the instruction.
0 parallel = unlimited. --readonly exposes read/grep. /provider manages ~/.abra/providers.toml; prefer api_key_env. /model provider/id, /effort for supported levels. Copilot: abra copilot login; Gemini: `abra acp models` refreshes `~/.abra/agy-models` via `agy acp`; `/acp refresh` works locally. Restart the server for changed environment or catalog.
/context shows working usage. --context-window N or ABRA_CONTEXT_WINDOW sets capacity. /compact folds observations without losing history; /pivot starts fresh. read session:3-8 or grep path session: for original branch messages. abra storage reports usage; pin important spill logs before applying an explicit gc policy.
SYSTEM.md replaces the base; APPEND_SYSTEM.md adds instructions. Trusted project .abra precedes ~/.abra for each. Keep AGENTS.md local to its scope.
