.abra/agents/reviewer.md (project) or ~/.abra/agents/reviewer.md:
```md
---
name: reviewer
description: Check regressions
---
Inspect the diff. Cite failure cases and missing tests.
```
Optional model: provider/id in frontmatter. /agent reviewer activates, /agent off clears. Enforce restrictions with --readonly.
Enable --subagents. Native subagent arguments: {"tasks":[{"agent":"reviewer","prompt":"Check parser","readonly":true}]}. Optional model, description per task. Give independent tasks disjoint writes. Children cannot delegate.
