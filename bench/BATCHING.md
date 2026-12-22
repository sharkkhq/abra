# Tool batching on small models

Abra can save model round trips in two ways: send one request with several tool calls or use one native call with multiple items (`read.paths`, `edit.edits`, `edit.files`). Only adjacent shell calls and explicitly parallel subagent tasks execute concurrently. Grouping does not guarantee safe dependencies or atomicity across tools.

## Evidence and policy

- [BFCL](https://gorilla.cs.berkeley.edu/leaderboard.html) separates repeated calls to one tool from selecting and calling multiple tools. [TinyLLM, Table III](https://arxiv.org/html/2511.22138v1) reports Qwen3-0.6B at 72.5% and 66% on those two non-live AST tasks, respectively, and Qwen3-1.7B at 82% and 83.5%. These are syntax and selection results; they do not test whether a downstream write was justified.
- [Qwen's template documentation](https://github.com/QwenLM/Qwen3/blob/main/docs/source/getting_started/concepts.md) describes parallel tool support. [llama.cpp](https://github.com/ggml-org/llama.cpp/blob/master/docs/function-calling.md) documents `parallel_tool_calls` for supporting backends. [vLLM](https://docs.vllm.ai/en/latest/features/tool_calling/) identifies model, parser and template differences, including limitations for Llama 3 and Mistral 7B. A parameter count alone cannot determine the right behavior.
- [Anthropic's guidance](https://platform.claude.com/docs/en/agents-and-tools/tool-use/parallel-tool-use) emphasizes independent calls and returning all corresponding results in one user message. Abra already groups consecutive tool results for Anthropic. The new default wording separates independent calls from steps waiting on results. It drops the previous file-count suggestion and fixed check count.
- The model catalog is queried lazily and only for the selected route, with a two-second best-effort lookup budget. Abra recognizes context fields such as [DeepSeek `context_window`](https://api-docs.deepseek.com/api/list-models), [Anthropic `max_input_tokens`](https://platform.claude.com/docs/en/api/models/list), [Gemini `inputTokenLimit`](https://ai.google.dev/api/models), `context_length`, `max_model_len`, and llama.cpp `meta.n_ctx`. It ignores training and output limits. The official OpenAI ID-only catalog is skipped. ACP and Copilot can supply limits through session metadata or usage updates. If the first catalog response lacks the selected ID or limits, the fallback applies. No extra generation is requested.
- A provider's explicit `parallel_tool_calls` setting wins. Without one, Abra uses a model's explicit parallel-call boolean or a `supported_parameters` entry for `parallel_tool_calls`. Generic tool support is insufficient. In single-call mode the native loop admits only the first call, even when a backend ignores its option. OpenAI-style requests can carry the boolean; Anthropic uses `disable_parallel_tool_use` for an explicit opt-out. External ACP loops control their own execution.

## Local comparison, 2026-12-22

Baseline `873d1de` versus the prompt and schemas in `0cc0812`, before the later Allonsy changes. Captured native Core requests in a clean workspace; normalized the working directory and replayed them against llama.cpp **b13628** on CPU with the model's built-in Jinja template, 4,096 context, thinking off, temperature 0, seed 42 and a 256-token first-response budget. No proposed actions were executed. The 20 initial cases guided prompt selection; another 20 cases were held out. The score checks the first response's requested tool names and primary arguments, including multiplicity. A packed read and separate reads of exactly the same paths both qualify. Alternative shell commands and different search patterns can miss this narrow criterion even if useful. The no-tool controls check abstention only.

| First-response exact selections | Qwen3-0.6B before → after | Qwen3-1.7B before → after |
| --- | ---: | ---: |
| Independent work, initial 12 | 4 → 8 | 10 → 11 |
| Independent work, held-out 12 | 8 → 7 | 10 → 11 |
| Multi-file reads, both sets / 8 | 6 → 8 | 8 → 7 |
| Mixed tools, both sets / 8 | 1 → 0 | 8 → 7 |
| Repeated shell or search calls, both sets / 8 | 5 → 7 | 4 → 8 |
| Dependent work, correct first step only / 8 | 7 → 5 | 2 → 2 |
| Single-call and no-tool controls / 8 | 8 → 8 | 7 → 7 |

Default and explicitly enabled runs had the same aggregate counts on the initial set. In that set, the updated 0.6B model used `paths` for three of its four successful multi-file selections; 1.7B used multiple calls for all four. Even with the parallel flag explicitly disabled both returned multiple calls on some tasks. The CLI guard was tested separately with a mock that proposes two shell commands and checks that only the first took effect. Both models sometimes guessed a write before seeing the source. For those deployments, prefer single-call mode or `--readonly` during investigation. The experiment does not establish end-to-end speedups, generalization to other models, or a DeepSeek batching improvement.

System text decreased from 1,116 to 645 bytes. With `o200k_base`, the sum of system and compact JSON tool-schema tokens fell from 765 to 607 (293 + 472 versus 130 + 477). This excludes user content, protocol framing and template-specific token costs.

### Reproduction

Use the [0.6B](https://huggingface.co/unsloth/Qwen3-0.6B-GGUF) and [1.7B](https://huggingface.co/unsloth/Qwen3-1.7B-GGUF) Q4_K_M files from Unsloth. Run the server once per model, substituting the corresponding model name. Supply the paths to a saved baseline binary and the current build.

```sh
llama-server -m Qwen3-0.6B-Q4_K_M.gguf --alias Qwen3-0.6B -ngl 0 -np 1 -t 7 -tb 7 -c 4096 --reasoning off --jinja
python3 bench/batching.py /path/to/baseline build/abra_x64 --model Qwen3-0.6B
python3 bench/batching.py /path/to/baseline build/abra_x64 --model Qwen3-0.6B --holdout
```

Use `--mode true` or `--mode false` to enforce the same wire setting for both candidates. Only the updated binary recognizes the corresponding provider setting when building its prompt. `make test-context` runs the independent local mock tests on both architectures without requiring a model download.
