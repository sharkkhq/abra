// cli/abra.asm — Cross-Platform Single Static Native Abra Binary
// Targets: sysv_x64, aapcs64 (Linux ELF64), darwin_a64, darwin_x64, win64_x64, win64_a64.
// Pure Sapphire + Hydro + Embedded Chai Python 3.12 · Zero libc · Zero linker.

import "std/host_exe.asm" as host_exe
import "std/net/mcp.asm" as mcp_std
import "std/parse/code_scan.asm" as code_scan
import "std/scan.asm" as scan_std
import "std/toml.asm" as toml_std
import "asm/host.asm" as host
import "asm/chai_bridge.asm" as cb
import "abra/buf.asm" as buf
import "abra/progress.asm" as progress
import "abra/metrics.asm" as metrics
import "abra/json.asm" as json
import "abra/attachments.asm" as attachments
import "abra/tools.asm" as tools
import "abra/session.asm" as sess
import "abra/journal.asm" as journal
import "abra/recall.asm" as recall
import "abra/storage.asm" as storage
import "abra/context.asm" as context
import "abra/identity.asm" as identity
import "abra/http.asm" as http
import "abra/fetch.asm" as fetch
import "abra/search.asm" as search
import "abra/config.asm" as cfgmod
import "abra/prompts.asm" as prompts
import "abra/bundled.asm" as bundled
import "abra/version.asm" as version
import "abra/mcp.asm" as mcp
import "abra/acp.asm" as acp
import "abra/tool_server.asm" as tool_server
import "abra/copilot_sdk.asm" as copilot_sdk
import "abra/compact.asm" as comp
import "abra/provider.asm" as prov
import "abra/providers_store.asm" as pstore
import "abra/codemode.asm" as cm
import "abra/plugins.asm" as plugins
import "abra/tui.asm" as tui
import "abra/markdown.asm" as md
import "abra/shades.asm" as shades
import "abra/rpc.asm" as rpc
import "abra/road.asm" as road
import "abra/pairing.asm" as pairing
import "abra/server.asm" as server
import "abra/client.asm" as client
import "abra/agent.asm" as agent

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
		frame save abi.lr, align 16
			invoke agent.abra_main
		end
		ret
	end

emit_once scan_std.text
emit_once scan_std.rodata
emit_once host.text
emit_once cb.text
emit_once buf.text
emit_once progress.text
emit_once metrics.text
emit_once json.text
emit_once attachments.text
emit_once tools.text
emit_once sess.text
emit_once journal.text
emit_once recall.text
emit_once storage.text
emit_once context.text
emit_once identity.text
emit_once http.text
emit_once fetch.text
emit_once search.text
emit_once cfgmod.text
emit_once prompts.text
emit_once bundled.text
emit_once version.text
emit_once mcp.text
emit_once acp.text
emit_once tool_server.text
emit_once copilot_sdk.text
emit_once comp.text
emit_once prov.text
emit_once pstore.text
emit_once cm.text
emit_once plugins.text
emit_once tui.text
emit_once md.text
emit_once shades.text
emit_once rpc.text
emit_once road.text
emit_once pairing.text
emit_once server.text
emit_once client.text
emit_once agent.text
emit_once mcp_std.text
emit_once code_scan.text
emit_once toml_std.text

emit_once host.rodata
emit_once progress.rodata
emit_once metrics.rodata
emit_once attachments.rodata
emit_once cb.rodata
emit_once mcp_std.rodata
emit_once tools.rodata
emit_once sess.rodata
emit_once journal.rodata
emit_once recall.rodata
emit_once storage.rodata
emit_once context.rodata
emit_once identity.rodata
emit_once http.rodata
emit_once fetch.rodata
emit_once search.rodata
emit_once cfgmod.rodata
emit_once prompts.rodata
emit_once bundled.rodata
emit_once version.rodata
emit_once mcp.rodata
emit_once acp.rodata
emit_once tool_server.rodata
emit_once copilot_sdk.rodata
emit_once comp.rodata
emit_once prov.rodata
emit_once pstore.rodata
emit_once cm.rodata
emit_once plugins.rodata
emit_once tui.rodata
emit_once md.rodata
emit_once shades.rodata
emit_once rpc.rodata
emit_once road.rodata
emit_once pairing.rodata
emit_once server.rodata
emit_once client.rodata
emit_once agent.rodata

text_end:

align host_exe.PAGE_SIZE
data_start:
emit_once host.data
data_end:
emit host_exe.footer
mem_end:
