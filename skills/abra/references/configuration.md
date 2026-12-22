~/.abra/settings.toml via /settings:
```toml
[code_mode]
chai = false
[subagents]
enabled = true
default_model = ""
max_parallel = 0
timeout_sec = 300
readonly_default = true
```
0 parallel = unlimited. --readonly exposes read/grep. /provider manages ~/.abra/providers.toml; prefer api_key_env. /model provider/id, /effort for supported levels. Copilot: abra copilot login; Gemini: agy acp. Restart the server for changed environment or catalog.
/context shows working usage. --context-window N or ABRA_CONTEXT_WINDOW sets capacity. /compact folds observations without losing history; /pivot starts fresh. read session:3-8 or grep path session: for original branch messages. abra storage reports usage; pin important spill logs before applying an explicit gc policy.
SYSTEM.md replaces the base; APPEND_SYSTEM.md adds instructions. Trusted project .abra precedes ~/.abra for each. Keep AGENTS.md local to its scope.
