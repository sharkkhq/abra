Create .abra/skills/review/SKILL.md (or review.md):
```md
---
name: review
description: Review a diff for regressions
---
Review $ARGUMENTS. Report concrete failures with file:line and tests.
```
/skills lists; /skill review src/ runs. Arguments: $1, ${1:-default}, $@, ${@:2:3}. Keep descriptions short; disable-model-invocation: true hides the index entry. Put optional details in sibling files and give read paths relative to cwd.
First name wins: cwd then home, each .abra/skills, .agents/skills, .claude/skills; bundled last. /reload refreshes context.
