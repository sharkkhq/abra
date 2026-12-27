# Abra — Hyper-Minimal, Infinitely Extensible Native Coding Agent Harness
# Built on Sapphire + Hydro + Embedded Chai (Python 3.12)

SAPPHIRE     ?= $(HOME)/Sharkk/sapphire/sapphire
HYDRO        ?= $(HOME)/Sharkk/sapphire/hydro
SAPPHIRE_STD ?= $(HOME)/Sharkk/sapphire/std
CHAI_DIR     ?= $(HOME)/Sharkk/chai
SAPPHIRE_OPT ?= max
BUILD_DIR    ?= build
QEMU_A64     ?= qemu-aarch64

HYDRO_FLAGS  := -t portable -I . -I abra -I src -I $(CHAI_DIR) -S $(SAPPHIRE_STD)

HYDRO_MODS := \
	abra/buf.asm \
	abra/bundled.asm \
	abra/version.asm \
	abra/progress.asm \
	abra/metrics.asm \
	abra/markdown.asm \
	abra/shades.asm \
	abra/json.asm \
	abra/attachments.asm \
	abra/tools.asm \
	abra/session.asm \
	abra/journal.asm \
	abra/recall.asm \
	abra/storage.asm \
	abra/context.asm \
	abra/identity.asm \
	abra/road.asm \
	abra/pairing.asm \
	abra/http.asm \
	abra/fetch.asm \
	abra/search.asm \
	abra/config.asm \
	abra/prompts.asm \
	abra/mcp.asm \
	abra/tool_server.asm \
	abra/acp.asm \
	abra/copilot_sdk.asm \
	abra/compact.asm \
	abra/provider.asm \
	abra/providers_store.asm \
	abra/codemode.asm \
	abra/plugins.asm \
	abra/tui.asm \
	abra/rpc.asm \
	abra/server.asm \
	abra/client.asm \
	abra/agent.asm

.PHONY: all hydro check cli test test-acp test-steering test-history test-branches test-copilot test-server test-activity clean

all: hydro check cli test

$(BUILD_DIR):
	@mkdir -p $(BUILD_DIR)

abra:
	@mkdir -p abra

hydro: abra $(HYDRO_MODS)

abra/bundled.hydro: tools/embed_skills.py install.sh src/plugins.hydro src/allonsy.py skills $(wildcard skills/* skills/*/SKILL.md skills/*/references/*.md skills/*/references) | abra
	python3 tools/embed_skills.py $@

$(HYDRO_MODS): | abra/bundled.hydro abra/version.hydro
abra/bundled.asm: abra/bundled.hydro src/buf.hydro
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/version.hydro: VERSION | abra
	@version=$$(awk 'NR != 1 || !/^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$$/ {exit 1} {print} END {if (!NR) exit 1}' $<) || \
		{ echo 'Expected VERSION in X.Y.Z format' >&2; exit 1; }; \
	printf 'module_version 1, 0, 0\nregion text\nexport function version(): *const u8\n\treturn "%s"\nend\nend\n' "$$version" > $@

abra/version.asm: abra/version.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/tools.asm abra/prompts.asm abra/plugins.asm abra/agent.asm: abra/bundled.hydro
abra/http.asm abra/mcp.asm abra/tool_server.asm abra/acp.asm abra/provider.asm abra/server.asm abra/agent.asm: abra/version.hydro

abra/buf.asm: src/buf.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/progress.asm: src/progress.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/metrics.asm: src/metrics.hydro src/buf.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/http.asm abra/provider.asm abra/tools.asm abra/codemode.asm abra/client.asm abra/acp.asm abra/tui.asm abra/agent.asm: src/progress.hydro

abra/json.asm: src/json.hydro src/buf.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/tools.asm: src/tools.hydro src/buf.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/session.asm: src/session.hydro src/json.hydro src/buf.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/journal.asm: src/journal.hydro src/session.hydro src/buf.hydro src/json.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/agent.asm abra/server.asm: src/journal.hydro src/session.hydro src/context.hydro
abra/agent.asm abra/server.asm: src/identity.hydro src/road.hydro src/pairing.hydro
abra/pairing.asm: src/identity.hydro src/providers_store.hydro
abra/road.asm: src/road.hydro src/buf.hydro src/json.hydro src/http.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@
abra/pairing.asm: src/pairing.hydro src/buf.hydro src/http.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@
abra/agent.asm: src/recall.hydro src/storage.hydro
abra/tools.asm: src/session.hydro

abra/storage.asm: src/storage.hydro src/buf.hydro src/session.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/recall.asm: src/recall.hydro src/buf.hydro src/json.hydro src/tools.hydro | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/context.asm: src/context.hydro src/buf.hydro src/json.hydro | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/identity.asm: src/identity.hydro src/buf.hydro src/providers_store.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/fetch.asm abra/search.asm: abra/%.asm: src/%.hydro src/http.hydro src/tools.hydro src/buf.hydro src/json.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/search.asm abra/codemode.asm abra/agent.asm: src/fetch.hydro
abra/codemode.asm abra/agent.asm: src/search.hydro

abra/http.asm: src/http.hydro src/buf.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/config.asm: src/config.hydro src/buf.hydro src/prompts.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/prompts.asm: src/prompts.hydro src/buf.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/mcp.asm: src/mcp.hydro src/buf.hydro src/http.hydro src/json.hydro src/progress.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/tool_server.asm: src/tool_server.hydro src/buf.hydro src/json.hydro src/tools.hydro src/rpc.hydro src/progress.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/acp.asm: src/acp.hydro src/buf.hydro src/json.hydro src/tools.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/copilot_sdk.asm: src/copilot_sdk.hydro src/buf.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/compact.asm: src/compact.hydro src/buf.hydro src/session.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/attachments.asm: src/attachments.hydro src/buf.hydro src/json.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/agent.asm abra/provider.asm abra/server.asm: src/attachments.hydro
abra/provider.asm: src/provider.hydro src/acp.hydro src/buf.hydro src/json.hydro src/http.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/providers_store.asm: src/providers_store.hydro src/buf.hydro src/provider.hydro src/acp.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/codemode.asm: src/codemode.hydro src/mcp.hydro src/buf.hydro src/tools.hydro asm/chai_bridge.asm asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/plugins.asm: src/plugins.hydro src/buf.hydro src/json.hydro src/tui.hydro src/provider.hydro src/providers_store.hydro asm/chai_bridge.asm asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/markdown.asm: src/markdown.hydro src/buf.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/shades.asm: src/shades.hydro src/buf.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/tui.asm: src/tui.hydro src/shades.hydro src/markdown.hydro src/buf.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/rpc.asm: src/rpc.hydro src/buf.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/server.asm: src/server.hydro src/tools.hydro src/buf.hydro src/json.hydro src/http.hydro src/provider.hydro src/providers_store.hydro src/acp.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/client.asm: src/client.hydro src/buf.hydro src/json.hydro src/http.hydro src/provider.hydro src/providers_store.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

abra/agent.asm: src/agent.hydro src/metrics.hydro src/tool_server.hydro src/acp.hydro src/buf.hydro src/json.hydro src/tools.hydro src/session.hydro src/config.hydro src/provider.hydro src/providers_store.hydro src/codemode.hydro src/plugins.hydro src/compact.hydro src/prompts.hydro src/mcp.hydro src/copilot_sdk.hydro src/tui.hydro src/shades.hydro src/rpc.hydro src/server.hydro src/client.hydro asm/host.asm | abra
	$(HYDRO) compile $(HYDRO_FLAGS) $< -o $@

check: hydro
	$(SAPPHIRE) check --profile fast --failures-only --check-unemitted --target sysv_x64,aapcs64 asm/host.asm
	$(SAPPHIRE) check --profile fast --failures-only --check-unemitted --target sysv_x64,aapcs64 asm/chai_bridge.asm
	$(SAPPHIRE) check --profile fast --failures-only --check-unemitted --target sysv_x64,aapcs64 copilot_sdk/lib.asm
	$(SAPPHIRE) check --profile fast --failures-only --check-unemitted --target sysv_x64,aapcs64 abra/agent.asm

cli: $(BUILD_DIR)/abra_x64 $(BUILD_DIR)/abra_a64

$(BUILD_DIR)/abra_x64: cli/abra.asm $(HYDRO_MODS) asm/host.asm asm/chai_bridge.asm | $(BUILD_DIR)
	$(SAPPHIRE) build --opt $(SAPPHIRE_OPT) --target sysv_x64 -o $@.tmp cli/abra.asm
	@chmod +x $@.tmp && mv -f $@.tmp $@

$(BUILD_DIR)/abra_a64: cli/abra.asm $(HYDRO_MODS) asm/host.asm asm/chai_bridge.asm | $(BUILD_DIR)
	$(SAPPHIRE) build --opt $(SAPPHIRE_OPT) --target aapcs64 -o $@.tmp cli/abra.asm
	@chmod +x $@.tmp && mv -f $@.tmp $@

$(BUILD_DIR)/test_suite_x64: tests/test_suite.asm tests/test_suite.hydro $(HYDRO_MODS) asm/host.asm asm/chai_bridge.asm | $(BUILD_DIR)
	$(HYDRO) compile $(HYDRO_FLAGS) tests/test_suite.hydro -o abra/test_suite.asm
	$(SAPPHIRE) build --target sysv_x64 -o $@.tmp tests/test_suite.asm
	@chmod +x $@.tmp && mv -f $@.tmp $@

$(BUILD_DIR)/test_suite_a64: tests/test_suite.asm tests/test_suite.hydro $(HYDRO_MODS) asm/host.asm asm/chai_bridge.asm | $(BUILD_DIR)
	$(HYDRO) compile $(HYDRO_FLAGS) tests/test_suite.hydro -o abra/test_suite.asm
	$(SAPPHIRE) build --target aapcs64 -o $@.tmp tests/test_suite.asm
	@chmod +x $@.tmp && mv -f $@.tmp $@

test: $(BUILD_DIR)/test_suite_x64 $(BUILD_DIR)/test_suite_a64
	@mkdir -p $(BUILD_DIR)/test-home
	HOME=$(abspath $(BUILD_DIR))/test-home ./$(BUILD_DIR)/test_suite_x64
	HOME=$(abspath $(BUILD_DIR))/test-home $(QEMU_A64) ./$(BUILD_DIR)/test_suite_a64

.PHONY: test-mcp
test-mcp: cli
	$(HYDRO) compile $(HYDRO_FLAGS) tests/mcp_prompts_test.hydro -o abra/mcp_prompts_test.asm
	$(SAPPHIRE) build --target sysv_x64 -o $(BUILD_DIR)/mcp_prompts_x64 tests/mcp_prompts_test.asm
	$(SAPPHIRE) build --target aapcs64 -o $(BUILD_DIR)/mcp_prompts_a64 tests/mcp_prompts_test.asm
	chmod +x $(BUILD_DIR)/mcp_prompts_x64 $(BUILD_DIR)/mcp_prompts_a64
	python3 -c 'import subprocess, tempfile; d = tempfile.TemporaryDirectory(); subprocess.run(["./$(BUILD_DIR)/mcp_prompts_x64", d.name], check=True)'
	python3 -c 'import subprocess, tempfile; d = tempfile.TemporaryDirectory(); subprocess.run(["$(QEMU_A64)", "./$(BUILD_DIR)/mcp_prompts_a64", d.name], check=True)'
	python3 tests/test_mcp.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_mcp.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

test-acp: cli
	python3 tests/test_acp.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_acp.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64
	python3 tests/test_acp_discovery.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_acp_discovery.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

.PHONY: test-model-interaction
test-model-interaction: cli
	python3 -m unittest discover -s bench -p test_model.py
	@set -e; for test in model_tools model_routing edit_feedback effort metrics; do \
		python3 tests/test_$$test.py ./$(BUILD_DIR)/abra_x64; \
		python3 tests/test_$$test.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64; \
	done

.PHONY: test-mcp-parallel
test-mcp-parallel: cli
	python3 tests/test_mcp_parallel.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_mcp_parallel.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64
	python3 tests/test_mcp_activity.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_mcp_activity.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

test-steering: cli
	python3 tests/test_queue.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_queue.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64
	python3 tests/test_steering.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_steering.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

.PHONY: test-update
test-update: cli
	python3 tests/test_update.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_update.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

.PHONY: test-durable test-context test-storage
test-storage: cli
	python3 tests/test_storage.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_storage.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

test-context: cli
	@set -e; for test in context_config_doctor recovery; do \
		python3 tests/test_$$test.py ./$(BUILD_DIR)/abra_x64; \
		python3 tests/test_$$test.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64; \
	done
	python3 tests/test_capabilities.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_capabilities.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64
	$(HYDRO) compile $(HYDRO_FLAGS) tests/context_test.hydro -o abra/context_test.asm
	$(SAPPHIRE) build --target sysv_x64 -o $(BUILD_DIR)/context_x64 tests/context_test.asm
	$(SAPPHIRE) build --target aapcs64 -o $(BUILD_DIR)/context_a64 tests/context_test.asm
	chmod +x $(BUILD_DIR)/context_x64 $(BUILD_DIR)/context_a64
	./$(BUILD_DIR)/context_x64
	$(QEMU_A64) ./$(BUILD_DIR)/context_a64
	python3 tests/test_recall.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_recall.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64
	python3 tests/test_projection.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_projection.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

test-durable: cli
	python3 tests/test_durable.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_durable.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64
	python3 tests/test_ephemeral.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_ephemeral.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

test-history: cli
	python3 tests/test_history.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_history.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

test-branches: cli
	python3 tests/test_branches.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_branches.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

test-server: cli
	python3 tests/test_server.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_server.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

test-road: cli
	python3 tests/test_road.py $(abspath $(BUILD_DIR)/abra_x64)
	python3 tests/test_road.py $(QEMU_A64) $(abspath $(BUILD_DIR)/abra_a64)

test-activity: cli
	python3 tests/test_activity.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_activity.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

test-copilot: cli
	python3 tests/test_copilot.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_copilot.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

clean:
	rm -rf $(BUILD_DIR) abra/*.asm abra/bundled.hydro abra/version.hydro $(VAPOR_CAP_GEN) $(VAPOR_HARNESS_GEN)

include tests/vapor.mk
