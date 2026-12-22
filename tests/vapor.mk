# tests/vapor.mk — VAPOR x Abra Verification Harness Rules
# Include from the main Makefile (`include tests/vapor.mk`) or run with
#   make -f Makefile -f tests/vapor.mk test-vapor
# (also works standalone: `make -f tests/vapor.mk test-vapor` after bootstrap).

SAPPHIRE        ?= $(HOME)/Sharkk/sapphire/sapphire
HYDRO           ?= $(HOME)/Sharkk/sapphire/hydro
SAPPHIRE_STD    ?= $(HOME)/Sharkk/sapphire/std
CHAI_DIR        ?= $(HOME)/Sharkk/chai
SAPPHIRE_OPT    ?= max
BUILD_DIR       ?= build
QEMU_A64        ?= qemu-aarch64
VAPOR_DIR       ?= $(firstword $(wildcard ../vapor $(HOME)/Sharkk/vapor))
HYDRO_FLAGS     ?= -t portable -I . -I abra -I src -I $(CHAI_DIR) -S $(SAPPHIRE_STD)

VAPOR_CAP_GEN     := tests/vapor_cap.asm
VAPOR_HARNESS_GEN := tests/vapor_harness.asm
VAPOR_HARNESS_X64 := $(BUILD_DIR)/vapor_harness_x64
VAPOR_HARNESS_A64 := $(BUILD_DIR)/vapor_harness_a64
VAPOR_HARNESS_SRC := tests/vapor_harness.hydro tests/vapor_cap.hydro
VAPOR_ABRA_DEPS   := abra/buf.asm abra/session.asm abra/compact.asm

ifdef HYDRO_MODS
VAPOR_HYDRO_DEPS := $(VAPOR_ABRA_DEPS)
else
VAPOR_HYDRO_DEPS :=
endif

.PHONY: vapor-harness vapor-check test-vapor test-vapor-py test-vapor-prod vapor-selftest vapor-campaigns vapor-clean

$(VAPOR_CAP_GEN): tests/vapor_cap.hydro asm/host.asm $(VAPOR_HYDRO_DEPS)
	@if [ ! -f abra/session.asm ] || [ ! -f abra/compact.asm ] || [ ! -f abra/buf.asm ]; then \
		$(MAKE) -f Makefile hydro || exit 1; \
	fi
	@mkdir -p $(dir $@)
	$(HYDRO) compile $(HYDRO_FLAGS) -I $(VAPOR_DIR) tests/vapor_cap.hydro -o $@

$(VAPOR_HARNESS_GEN): tests/vapor_harness.hydro $(VAPOR_CAP_GEN) $(VAPOR_HARNESS_SRC) asm/host.asm $(VAPOR_HYDRO_DEPS)
	@if [ ! -f abra/session.asm ] || [ ! -f abra/compact.asm ] || [ ! -f abra/buf.asm ]; then \
		$(MAKE) -f Makefile hydro || exit 1; \
	fi
	@mkdir -p $(dir $@)
	$(HYDRO) compile $(HYDRO_FLAGS) -I $(VAPOR_DIR) tests/vapor_harness.hydro -o $@

$(VAPOR_HARNESS_X64): tests/vapor_host.asm $(VAPOR_HARNESS_GEN) $(VAPOR_CAP_GEN)
	@mkdir -p $(BUILD_DIR)
	$(SAPPHIRE) build --opt $(SAPPHIRE_OPT) --target sysv_x64 -I . -I $(VAPOR_DIR) -o $@.tmp tests/vapor_host.asm
	@chmod +x $@.tmp && mv -f $@.tmp $@

$(VAPOR_HARNESS_A64): tests/vapor_host.asm $(VAPOR_HARNESS_GEN) $(VAPOR_CAP_GEN)
	@mkdir -p $(BUILD_DIR)
	$(SAPPHIRE) build --opt $(SAPPHIRE_OPT) --target aapcs64 -I . -I $(VAPOR_DIR) -o $@.tmp tests/vapor_host.asm
	@chmod +x $@.tmp && mv -f $@.tmp $@

vapor-harness: $(VAPOR_HARNESS_X64) $(VAPOR_HARNESS_A64)

vapor-check: $(VAPOR_HARNESS_GEN) $(VAPOR_CAP_GEN)
	$(SAPPHIRE) check --profile fast --failures-only --check-unemitted --target sysv_x64,aapcs64 tests/vapor_host.asm

vapor-selftest: $(VAPOR_HARNESS_X64) $(VAPOR_HARNESS_A64)
	@set -e; \
	X64=$$(./$(VAPOR_HARNESS_X64) --self-test-shrink --repro-out $(BUILD_DIR)/vapor_selftest_repro.toml); \
	printf '%s\n' "$$X64"; \
	A64=$$($(QEMU_A64) ./$(VAPOR_HARNESS_A64) --self-test-shrink); \
	printf '%s\n' "$$A64"; \
	printf '%s\n' "$$X64" | grep -q '^SELFTEST=PASS$$'; \
	printf '%s\n' "$$A64" | grep -q '^SELFTEST=PASS$$'; \
	XH=$$(printf '%s\n' "$$X64" | grep '^SELFTEST_TRACE_HASH='); \
	AH=$$(printf '%s\n' "$$A64" | grep '^SELFTEST_TRACE_HASH='); \
	test -n "$$XH" && test "$$XH" = "$$AH"; \
	R64=$$(./$(VAPOR_HARNESS_X64) --replay $(BUILD_DIR)/vapor_selftest_repro.toml --expect-fail); \
	RARM=$$($(QEMU_A64) ./$(VAPOR_HARNESS_A64) --replay $(BUILD_DIR)/vapor_selftest_repro.toml --expect-fail); \
	XTH=$$(printf '%s\n' "$$R64" | grep '^TRACE_HASH='); \
	ATH=$$(printf '%s\n' "$$RARM" | grep '^TRACE_HASH='); \
	test -n "$$XTH" && test "$$XTH" = "$$ATH"; \
	RH=$$(printf '%s\n' "$$XH" | sed 's/^SELFTEST_TRACE_HASH=/TRACE_HASH=/'); \
	test "$$RH" = "$$XTH"; \
	echo "[PASS] VAPOR harness shrink + dual-arch minimal replay parity ($$RH)"

vapor-campaigns: $(VAPOR_HARNESS_X64) $(VAPOR_HARNESS_A64)
	@set -e; \
	for c in mixed tree tools crash partial sync pressure; do \
		X1=$$(./$(VAPOR_HARNESS_X64) --campaign $$c --seed 0x5641504f52414241 --steps 32); \
		X2=$$(./$(VAPOR_HARNESS_X64) --campaign $$c --seed 0x5641504f52414241 --steps 32); \
		A1=$$($(QEMU_A64) ./$(VAPOR_HARNESS_A64) --campaign $$c --seed 0x5641504f52414241 --steps 32); \
		printf '%s\n' "$$X1" | grep -q '^RESULT=PASS$$' || { printf '%s\n' "$$X1"; exit 1; }; \
		printf '%s\n' "$$A1" | grep -q '^RESULT=PASS$$' || { printf '%s\n' "$$A1"; exit 1; }; \
		test "$$X1" = "$$X2" || { echo "FAIL: x64 nondeterminism campaign $$c"; exit 1; }; \
		XH=$$(printf '%s\n' "$$X1" | grep '^TRACE_HASH='); \
		AH=$$(printf '%s\n' "$$A1" | grep '^TRACE_HASH='); \
		test -n "$$XH" && test "$$XH" = "$$AH" || { echo "FAIL: cross-arch mismatch campaign $$c $$XH vs $$AH"; exit 1; }; \
		echo "[PASS] vapor campaign $$c ($$XH)"; \
	done

test-vapor: vapor-harness vapor-check vapor-selftest vapor-campaigns
	@echo "[PASS] VAPOR x Abra harness suite passed"

test-vapor-py: vapor-harness
	python3 tests/vapor_prod.py --x64 $(VAPOR_HARNESS_X64) --a64 $(VAPOR_HARNESS_A64) --qemu $(QEMU_A64)

test-vapor-prod: vapor-harness
	@if [ ! -x $(BUILD_DIR)/abra_x64 ]; then \
		echo "ERR: production CLI missing; build it first (e.g. make cli)"; exit 1; \
	fi
	python3 tests/vapor_prod.py --x64 $(VAPOR_HARNESS_X64) --a64 $(VAPOR_HARNESS_A64) --qemu $(QEMU_A64) \
		--abra $(BUILD_DIR)/abra_x64 --require-prod

vapor-clean:
	rm -f $(VAPOR_CAP_GEN) $(VAPOR_HARNESS_GEN) $(BUILD_DIR)/vapor_selftest_repro.toml
