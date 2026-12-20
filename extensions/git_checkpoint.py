"""Abra optional extension: lightweight per-turn git stash checkpoints."""


def setup(abra):
    @abra.command("checkpoint", description="Save a non-destructive git stash snapshot")
    def cmd_checkpoint(args, ctx):
        label = args.strip() if args else "abra-checkpoint"
        res = ctx.exec(["git", "stash", "create", label])
        sha = (res.get("stdout") or "").strip()
        if not sha:
            ctx.ui.notify("Working tree clean; no checkpoint needed", "info")
            return
        ctx.exec(["git", "stash", "store", "-m", label, sha])
        abra.append_entry("git_checkpoint", {"sha": sha, "label": label})
        ctx.ui.notify(f"Saved checkpoint {sha[:10]} ({label})", "info")
