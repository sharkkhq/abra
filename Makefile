# Abra — Hyper-Minimal, Infinitely Extensible Native Coding Agent Harness
# Built on Sapphire + Hydro + Embedded Chai (Python 3.12)

SAPPHIRE     ?= $(HOME)/Sharkk/sapphire/sapphire
SAPPHIRE_OPT ?= safe
BUILD_DIR    ?= build
QEMU_A64     ?= qemu-aarch64

HYDRO_SRCS := $(wildcard src/*.hydro) abra/bundled.hydro abra/version.hydro

.PHONY: all gen check cli test test-acp test-steering test-history test-branches test-copilot test-server test-road test-activity clean

all: gen check cli test

$(BUILD_DIR):
	@mkdir -p $(BUILD_DIR)

abra:
	@mkdir -p abra

gen: abra/bundled.hydro abra/version.hydro

abra/bundled.hydro: tools/embed_skills.py install.sh src/plugins.hydro src/allonsy.py skills $(wildcard skills/* skills/*/SKILL.md skills/*/references/*.md skills/*/references) | abra
	python3 tools/embed_skills.py $@

abra/version.hydro: VERSION | abra
	@version=$$(awk 'NR != 1 || !/^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$$/ {exit 1} {print} END {if (!NR) exit 1}' $<) || \
		{ echo 'Expected VERSION in X.Y.Z format' >&2; exit 1; }; \
	printf 'module_version 1, 0, 0\nregion text\nexport function version(): *const u8\n\treturn "%s"\nend\nend\n' "$$version" > $@

check: gen
	$(SAPPHIRE) check --profile fast --failures-only --check-unemitted --target sysv_x64,aapcs64 asm/host.asm
	$(SAPPHIRE) check --profile fast --failures-only --check-unemitted --target sysv_x64,aapcs64 asm/chai_bridge.asm
	$(SAPPHIRE) check --profile fast --failures-only --check-unemitted --target sysv_x64,aapcs64 copilot_sdk/lib.asm
	$(SAPPHIRE) check --profile fast --failures-only --check-unemitted --target sysv_x64,aapcs64 src/agent.hydro

cli: $(BUILD_DIR)/abra_x64 $(BUILD_DIR)/abra_a64

$(BUILD_DIR)/abra_x64: cli/abra.asm $(HYDRO_SRCS) asm/host.asm asm/chai_bridge.asm | $(BUILD_DIR)
	$(SAPPHIRE) build --opt $(SAPPHIRE_OPT) --target sysv_x64 -o $@.tmp cli/abra.asm
	@chmod +x $@.tmp && mv -f $@.tmp $@

$(BUILD_DIR)/abra_a64: cli/abra.asm $(HYDRO_SRCS) asm/host.asm asm/chai_bridge.asm | $(BUILD_DIR)
	$(SAPPHIRE) build --opt $(SAPPHIRE_OPT) --target aapcs64 -o $@.tmp cli/abra.asm
	@chmod +x $@.tmp && mv -f $@.tmp $@

$(BUILD_DIR)/test_suite_x64: tests/test_suite.asm tests/test_suite.hydro $(HYDRO_SRCS) asm/host.asm asm/chai_bridge.asm | $(BUILD_DIR)
	$(SAPPHIRE) build --target sysv_x64 -o $@.tmp tests/test_suite.asm
	@chmod +x $@.tmp && mv -f $@.tmp $@

$(BUILD_DIR)/test_suite_a64: tests/test_suite.asm tests/test_suite.hydro $(HYDRO_SRCS) asm/host.asm asm/chai_bridge.asm | $(BUILD_DIR)
	$(SAPPHIRE) build --target aapcs64 -o $@.tmp tests/test_suite.asm
	@chmod +x $@.tmp && mv -f $@.tmp $@

test: $(BUILD_DIR)/test_suite_x64 $(BUILD_DIR)/test_suite_a64
	@mkdir -p $(BUILD_DIR)/test-home
	HOME=$(abspath $(BUILD_DIR))/test-home ./$(BUILD_DIR)/test_suite_x64
	HOME=$(abspath $(BUILD_DIR))/test-home $(QEMU_A64) ./$(BUILD_DIR)/test_suite_a64

.PHONY: test-mcp
test-mcp: cli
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
	python3 tests/test_milestone_p0.py $(abspath $(BUILD_DIR)/abra_x64)
	python3 tests/test_milestone_p0.py $(QEMU_A64) $(abspath $(BUILD_DIR)/abra_a64)
	python3 tests/test_milestone_p1.py $(abspath $(BUILD_DIR)/abra_x64)
	python3 tests/test_milestone_p1.py $(QEMU_A64) $(abspath $(BUILD_DIR)/abra_a64)
	python3 tests/test_milestone_p2.py $(abspath $(BUILD_DIR)/abra_x64)
	python3 tests/test_milestone_p2.py $(QEMU_A64) $(abspath $(BUILD_DIR)/abra_a64)
	python3 tests/test_metrics.py $(abspath $(BUILD_DIR)/abra_x64)
	python3 tests/test_metrics.py $(QEMU_A64) $(abspath $(BUILD_DIR)/abra_a64)

test-activity: cli
	python3 tests/test_activity.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_activity.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

test-copilot: cli
	python3 tests/test_copilot.py ./$(BUILD_DIR)/abra_x64
	python3 tests/test_copilot.py $(QEMU_A64) ./$(BUILD_DIR)/abra_a64

clean:
	rm -rf $(BUILD_DIR) abra/bundled.hydro abra/version.hydro

include tests/vapor.mk
