// tests/test_suite.asm — Dual-Arch Native Executable Harness for Abra Test Suite
// Targets: sysv_x64, aapcs64 (Linux ELF64), darwin_*, win64_* via std/host_exe.asm

import "std/host_exe.asm" as exe
import "std/net/mcp.hydro" as mcp
import "std/parse/code_scan.hydro" as code_scan
import "std/scan.hydro" as scan_std
import "std/toml.hydro" as toml_std
import "asm/host.asm" as host
import "asm/chai_bridge.asm" as chai_bridge
import "src/buf.hydro" as abuf
import "src/progress.hydro" as progress
import "src/metrics.hydro" as metrics
import "src/json.hydro" as ajson
import "src/attachments.hydro" as attachments
import "src/tools.hydro" as atools
import "src/session.hydro" as asess
import "src/journal.hydro" as journal
import "src/storage.hydro" as astorage
import "src/identity.hydro" as aidentity
import "src/compact.hydro" as acompact
import "src/prompts.hydro" as aprompts
import "abra/bundled.hydro" as bundled
import "abra/version.hydro" as version
import "src/config.hydro" as aconfig
import "src/codemode.hydro" as acodemode
import "src/mcp.hydro" as amcp
import "src/plugins.hydro" as aplugins
import "src/copilot_sdk.hydro" as acopilot
import "src/http.hydro" as ahttp
import "src/fetch.hydro" as fetch
import "src/search.hydro" as search
import "src/provider.hydro" as aprov
import "src/providers_store.hydro" as apstore
import "src/tui.hydro" as atui
import "src/markdown.hydro" as md
import "src/shades.hydro" as shades
import "src/road.hydro" as aroad
import "src/pairing.hydro" as apairing
import "src/submissions.hydro" as submissions
import "src/server.hydro" as aserver
import "src/sync.hydro" as sync
import "src/client.hydro" as aclient
import "src/bridge.hydro" as bridge
import "src/acp.hydro" as aacp
import "tests/test_suite.hydro" as tsuite

if_arch x86
	bits 64
end

org exe.ORG_BASE

emit exe.header(entry=exe._start, text_end=text_end, data_start=data_start, data_end=data_end, mem_end=mem_end)
emit exe.start_main(entry_fn=main)

contract main
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   abi.ret0
	clobbers  abi.volatile, flags
	stack_net 0
end

align 16
main:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let r0 @ abi.ret0, t0 @ abi.t0, i @ abi.s0
		let argc @ abi.s1, argv @ abi.s2, envp @ abi.s3
		frame save abi.lr, abi.s0, abi.s1, abi.s2, abi.s3, locals(ring: u8[536]), align 16
			argc := a0
			argv := a1
			envp := a2
			addr_stack @a0, frame.ring
			a1 = metrics.SampleRing.SIZE
			invoke host.mem_zero
			addr_stack @a0, frame.ring
			invoke metrics.sample_p95
			if r0 ~= 0 then
				goto .failed
			end
			i = 64
		.loop:
			addr_stack @a0, frame.ring
			a1 := i
			invoke metrics.record_sample
			i -= 1
			if i ~= 0 then
				goto .loop
			end
			addr_stack @a0, frame.ring
			invoke metrics.sample_p95
			if r0 ~= 61 then
				goto .failed
			end
			addr_stack @a0, frame.ring
			a1 = 0
			invoke metrics.record_sample
			addr_stack @a0, frame.ring
			invoke metrics.sample_p95
			if r0 ~= 60 then
				goto .failed
			end
			addr_stack @t0, frame.ring
			t0 = mem64[t0 + metrics.SampleRing.count]
			if t0 ~= 64 then
				goto .failed
			end
			addr_stack @t0, frame.ring
			t0 = mem64[t0 + metrics.SampleRing.total]
			if t0 ~= 65 then
				goto .failed
			end
			a0 = 1
			addr @a1, metrics_pass
			a2 = 15
			invoke host.fd_write_all
			a0 := argc
			a1 := argv
			a2 := envp
			invoke tsuite.test_main
			goto .done
		.failed:
			a0 = 2
			addr @a1, metrics_fail
			a2 = 28
			invoke host.fd_write_all
			r0 = 1
		.done:
		end
		ret
	end

emit_once scan_std.text
emit_once scan_std.rodata
emit_once host.text
emit_once host.rodata
emit_once chai_bridge.text
emit_once mcp.text
emit_once code_scan.text
emit_once toml_std.text
emit_once abuf.text
emit_once progress.text
emit_once metrics.text
emit_once ajson.text
emit_once attachments.text
emit_once atools.text
emit_once asess.text
emit_once journal.text
emit_once astorage.text
emit_once aidentity.text
emit_once acompact.text
emit_once aprompts.text
emit_once bundled.text
emit_once version.text
emit_once aconfig.text
emit_once acodemode.text
emit_once amcp.text
emit_once aplugins.text
emit_once acopilot.text
emit_once ahttp.text
emit_once fetch.text
emit_once search.text
emit_once aprov.text
emit_once apstore.text
emit_once atui.text
emit_once md.text
emit_once shades.text
emit_once aroad.text
emit_once apairing.text
emit_once submissions.text
emit_once aserver.text
emit_once sync.text
emit_once aclient.text
emit_once bridge.text
emit_once aacp.text
emit_once tsuite.text

emit_once progress.rodata
emit_once metrics.rodata
align 1
metrics_pass: byte "[PASS] metrics", 10
metrics_fail: byte "[FAIL] metrics ring samples", 10
emit_once attachments.rodata
emit_once chai_bridge.rodata
emit_once mcp.rodata
emit_once atools.rodata
emit_once asess.rodata
emit_once journal.rodata
emit_once astorage.rodata
emit_once aidentity.rodata
emit_once acompact.rodata
emit_once aprompts.rodata
emit_once bundled.rodata
emit_once version.rodata
emit_once aconfig.rodata
emit_once acodemode.rodata
emit_once amcp.rodata
emit_once aplugins.rodata
emit_once acopilot.rodata
emit_once ahttp.rodata
emit_once fetch.rodata
emit_once search.rodata
emit_once aprov.rodata
emit_once apstore.rodata
emit_once atui.rodata
emit_once md.rodata
emit_once shades.rodata
emit_once aroad.rodata
emit_once apairing.rodata
emit_once submissions.rodata
emit_once aserver.rodata
emit_once sync.rodata
emit_once aclient.rodata
emit_once bridge.rodata
emit_once aacp.rodata
emit_once tsuite.rodata

text_end:

align exe.PAGE_SIZE
data_start:
emit_once host.data
data_end:
emit exe.footer
mem_end:
