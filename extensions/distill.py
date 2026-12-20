"""Abra optional extension: boundary-only operational/semantic distillation (/distill)."""


def setup(abra):
    @abra.command("distill", description="Distill durable project notes (.abra/NOTES.md) or recipes from this session")
    def cmd_distill(args, ctx):
        focus = args.strip() if args else "architecture gotchas, verified build/test commands, and reusable Chai recipes"
        prompt = (
            "Review our completed work in this session and distill ONLY durable, verified facts:\n"
            f"- Focus: {focus}\n"
            "- Update `.abra/NOTES.md` with concise bullet points prefixed by `[relative/path]` anchors for staleness detection.\n"
            "- If a multi-step Chai script proved reusable, save it under `.abra/recipes/<name>.py`.\n"
            "- Omit ephemeral task status or anything already obvious from README/AGENTS.md."
        )
        abra.send_user_message(prompt)
