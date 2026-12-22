# Test-only dependency. The production CLI never imports the VAPOR engine.
VAPOR_DIR ?= ../vapor
VAPOR_CAP_GEN := tests/vapor_cap.asm
VAPOR_HARNESS_GEN := tests/vapor_harness.asm
VAPOR_MODULES := abra/buf.asm abra/json.asm abra/session.asm abra/journal.asm abra/context.asm abra/compact.asm
VAPOR_X64 := $(BUILD_DIR)/vapor_harness_x64
VAPOR_A64 := $(BUILD_DIR)/vapor_harness_a64
VAPOR_FLAGS := -I . -I $(VAPOR_DIR)
VAPOR_RUN := python3 tests/vapor_prod.py --x64 $(VAPOR_X64) --a64 $(VAPOR_A64) --qemu $(QEMU_A64)

$(VAPOR_CAP_GEN): tests/vapor_cap.hydro $(VAPOR_MODULES) $(wildcard $(VAPOR_DIR)/vapor/*.asm)
	$(HYDRO) compile $(HYDRO_FLAGS) -I $(VAPOR_DIR) $< -o $@

$(VAPOR_HARNESS_GEN): tests/vapor_harness.hydro $(VAPOR_CAP_GEN)
	$(HYDRO) compile $(HYDRO_FLAGS) -I $(VAPOR_DIR) $< -o $@

$(VAPOR_X64) $(VAPOR_A64): tests/vapor_host.asm $(VAPOR_HARNESS_GEN) | $(BUILD_DIR)
	$(SAPPHIRE) build --opt $(SAPPHIRE_OPT) --target $(if $(filter $(VAPOR_X64),$@),sysv_x64,aapcs64) $(VAPOR_FLAGS) -o $@.tmp $<
	@chmod +x $@.tmp && mv -f $@.tmp $@

.PHONY: vapor-harness vapor-check test-vapor test-vapor-py test-vapor-prod
vapor-harness: $(VAPOR_X64) $(VAPOR_A64)
vapor-check: $(VAPOR_HARNESS_GEN)
	$(SAPPHIRE) check --profile fast --failures-only --check-unemitted --target sysv_x64,aapcs64 $(VAPOR_FLAGS) tests/vapor_host.asm

test-vapor-py: vapor-harness
	$(VAPOR_RUN) --skip-prod

test-vapor-prod: cli vapor-harness
	$(VAPOR_RUN) --abra $(BUILD_DIR)/abra_x64 --abra-a64 $(BUILD_DIR)/abra_a64 --require-prod

test-vapor: vapor-check test-vapor-prod test-durable test-context test-storage test-acp
