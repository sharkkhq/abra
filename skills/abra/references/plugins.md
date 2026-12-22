Chai (embedded Python 3.12). ~/.abra/plugins/<id>.py or <id>/plugin.py; project .abra/plugins requires --trust. /reload, /plugins, then test the command. --no-plugins disables plugins.
```python
COMMANDS = ["/hello"]
def on_command(cmd, args, ctx):
    abra.ui.notify("info", args or ctx.cwd)
```
Injected API (no import):
{{plugin_api}}
Optional hooks: on_system_prompt(ctx) returns extra instructions; on_user_prompt(text, ctx) returns replacement text. Keep both short. ctx: plugin_id, cwd, home.
select takes strings or {label,desc}, returns index or -1. input/pick_model cancel → None; persist model["id"] including effort. Dialogs need TUI. Store JSON strings keyed by ctx.plugin_id; get defaults to "". Share settings via store across terminal and worker. Example: plugins/allonsy/plugin.py.
