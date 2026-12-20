"""Abra optional extension: interactive confirmation gate for destructive commands & protected paths."""

PROTECTED_SUFFIXES = (".env", ".env.local", "id_rsa", "id_ed25519")
DANGEROUS_PATTERNS = ("rm -rf", "rm -fr", "mkfs.", "dd if=", "> /dev/sd", "git push --force", "git reset --hard")


def setup(abra):
    @abra.on("tool_call")
    def guard_destructive(event, ctx):
        tool = event.get("tool", "")
        inp = event.get("input", {})
        if tool == "bash":
            cmd = inp.get("command", "")
            for pat in DANGEROUS_PATTERNS:
                if pat in cmd:
                    if not ctx.ui.confirm("Dangerous command", f"Allow bash command?\n{cmd}"):
                        return {"block": True, "reason": f"Blocked destructive pattern '{pat}' by user"}
        elif tool in ("write", "edit"):
            path = inp.get("path", "")
            for suf in PROTECTED_SUFFIXES:
                if path.endswith(suf):
                    if not ctx.ui.confirm("Protected path", f"Allow modifying {path}?"):
                        return {"block": True, "reason": f"Blocked modification to protected path '{path}'"}
        return None
