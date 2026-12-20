"""Abra optional extension: Mingbird-style lightweight finish gate for small local models."""


def setup(abra):
    state = {"nudges": 0}

    @abra.on("agent_start")
    def reset_nudges(event, ctx):
        state["nudges"] = 0

    @abra.on("agent_before_settle")
    def check_progress(event, ctx):
        if state["nudges"] >= 1:
            return None
        tool_calls = event.get("total_tool_calls", 0)
        text = (event.get("last_text") or "").strip()
        if tool_calls == 0 and len(text) < 40:
            state["nudges"] += 1
            return {
                "continue": True,
                "message": "Verify you completed the user's request and created/checked any required files before finishing.",
            }
        return None
