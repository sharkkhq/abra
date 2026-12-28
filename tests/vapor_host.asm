// tests/vapor_host.asm — Dual-Arch Native Abra x VAPOR Verification Harness
// Targets: sysv_x64 and aapcs64 (Linux ELF64), zero libc, zero external runtime deps.

import "std/host_exe.asm" as host_exe
import "asm/host.asm" as host
import "std/toml.hydro" as toml_std
import "src/buf.hydro" as abuf
import "src/json.hydro" as ajson
import "src/session.hydro" as asess
import "src/compact.hydro" as acompact
import "src/journal.hydro" as ajournal
import "src/context.hydro" as acontext
import "vapor/types.asm" as vt
import "vapor/dispatch.asm" as vdisp
import "vapor/net.asm" as vnet
import "vapor/storage.asm" as vsto
import "vapor/clock.asm" as vclk
import "vapor/coverage.asm" as vcov
import "vapor/engine.asm" as veng
import "vapor/scenario.asm" as vscn
import "tests/vapor_cap.hydro" as vcap
import "tests/vapor_harness.hydro" as vh

org host_exe.ORG_BASE

emit host_exe.header(entry=host_exe._start, text_end=text_end, data_start=data_start, data_end=data_end, mem_end=mem_end)
emit host_exe.start_main(entry_fn=main)

contract main
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   abi.ret0
	clobbers  abi.volatile, flags
	stack_net 0
end

align 16
main:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, a3 @ abi.arg3
		let r0 @ abi.ret0
		let t0 @ abi.t0, t1 @ abi.t1
		frame save abi.lr, align 16
			// Populate PC-relative callback table for vapor/dispatch.asm.
			addr @t0, cb_table
			addr @t1, vcap.cap_apply_move
			mem64[t0 + vcap.VaporCbTable.apply_move_fn] = t1
			addr @t1, vcap.cap_step
			mem64[t0 + vcap.VaporCbTable.step_fn] = t1
			addr @t1, vcap.cap_check_inv
			mem64[t0 + vcap.VaporCbTable.check_inv_fn] = t1
			addr @t1, vcap.cap_snap_hash
			mem64[t0 + vcap.VaporCbTable.snap_hash_fn] = t1
			addr @t1, vcap.cap_reset_cb
			mem64[t0 + vcap.VaporCbTable.reset_fn] = t1

			a3 := t0
			invoke vh.vapor_main
		end
		ret
	end

emit_once host.text
emit_once abuf.text
emit_once ajson.text
emit_once asess.text
emit_once acompact.text
emit_once ajournal.text
emit_once acontext.text
emit_once toml_std.text
emit_once vdisp.text
emit_once vt.text
emit_once vnet.text
emit_once vsto.text
emit_once vclk.text
emit_once vcov.text
emit_once veng.text
emit_once vscn.text
emit_once vcap.text
emit_once vh.text

align 8
emit_once host.rodata
emit_once asess.rodata
emit_once acompact.rodata
emit_once ajournal.rodata
emit_once acontext.rodata
emit_once vscn.rodata
emit_once vcap.rodata
emit_once vh.rodata

align host_exe.PAGE_SIZE
text_end:

align host_exe.PAGE_SIZE
data_start:
emit_once host.data
data_end:
emit host_exe.footer

region bss, nobits
	align 16
	cb_table: reserve u8[vcap.VaporCbTable.SIZE], align=8
mem_end:
end
emit bss
