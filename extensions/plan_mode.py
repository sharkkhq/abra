"""Abra optional extension: /plan toggle for read-only analysis + PLAN.md workflow."""


def setup(abra):
    state = {"active": False}

    @abra.command("plan", description="Toggle read-only plan mode")
    def cmd_plan(args, ctx):
        state["active"] = not state["active"]
        if state["active"]:
            ctx.ui.set_status("plan", "PLAN (read-only)")
            ctx.ui.notify("Plan mode ON (writes/edits blocked except PLAN.md)", "info")
        else:
            ctx.ui.set_status("plan", None)
            ctx.ui.notify("Plan mode OFF", "info")

    @abra.on("tool_call")
    def enforce_plan_mode(event, ctx):
        if not state["active"]:
            return None
        tool = event.get("tool", "")
        inp = event.get("input", {})
        if tool in ("write", "edit"):
            path = inp.get("path", "")
            if path.endswith("PLAN.md"):
                return None
            return {"block": True, "reason": "Plan mode is active; only PLAN.md may be modified"}
        if tool == "bash":
            return {"block": True, "reason": "Plan mode is active; bash is disabled (run /plan to exit)"}
        return None
