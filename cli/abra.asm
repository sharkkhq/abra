// cli/abra.asm — Cross-Platform Single Static Native Abra Binary
// Targets: sysv_x64, aapcs64 (Linux ELF64), darwin_a64, darwin_x64, win64_x64, win64_a64.
// Pure Sapphire + Hydro + Embedded Chai Python 3.12 · Zero libc · Zero linker.

import "std/host_exe.asm" as host_exe
import "std/net/mcp.hydro" as mcp_std
import "std/parse/code_scan.hydro" as code_scan
import "std/scan.hydro" as scan_std
import "std/toml.hydro" as toml_std
import "asm/host.asm" as host
import "asm/chai_bridge.asm" as cb
import "src/buf.hydro" as buf
import "src/progress.hydro" as progress
import "src/metrics.hydro" as metrics
import "src/json.hydro" as json
import "src/attachments.hydro" as attachments
import "src/tools.hydro" as tools
import "src/session.hydro" as sess
import "src/journal.hydro" as journal
import "src/recall.hydro" as recall
import "src/storage.hydro" as storage
import "src/context.hydro" as context
import "src/identity.hydro" as identity
import "src/http.hydro" as http
import "src/fetch.hydro" as fetch
import "src/search.hydro" as search
import "src/config.hydro" as cfgmod
import "src/prompts.hydro" as prompts
import "abra/bundled.hydro" as bundled
import "abra/version.hydro" as version
import "src/mcp.hydro" as mcp
import "src/bridge.hydro" as bridge
import "src/acp.hydro" as acp
import "src/tool_server.hydro" as tool_server
import "src/copilot_sdk.hydro" as copilot_sdk
import "src/compact.hydro" as comp
import "src/provider.hydro" as prov
import "src/turn.hydro" as turn
import "src/providers_store.hydro" as pstore
import "src/codemode.hydro" as cm
import "src/plugins.hydro" as plugins
import "src/tui.hydro" as tui
import "src/transcript.hydro" as transcript
import "src/tabs.hydro" as tabs
import "src/markdown.hydro" as md
import "src/shades.hydro" as shades
import "src/rpc.hydro" as rpc
import "src/road.hydro" as road
import "src/pairing.hydro" as pairing
import "src/submissions.hydro" as submissions
import "src/server.hydro" as server
import "src/sync.hydro" as sync
import "src/client.hydro" as client
import "src/agent.hydro" as agent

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
emit_once host.rodata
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
emit_once bridge.text
emit_once acp.text
emit_once tool_server.text
emit_once copilot_sdk.text
emit_once comp.text
emit_once prov.text
emit_once turn.text
emit_once pstore.text
emit_once cm.text
emit_once plugins.text
emit_once tui.text
emit_once transcript.text
emit_once tabs.text
emit_once md.text
emit_once shades.text
emit_once rpc.text
emit_once road.text
emit_once pairing.text
emit_once submissions.text
emit_once server.text
emit_once sync.text
emit_once client.text
emit_once agent.text
emit_once mcp_std.text
emit_once code_scan.text
emit_once toml_std.text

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
emit_once bridge.rodata
emit_once acp.rodata
emit_once tool_server.rodata
emit_once copilot_sdk.rodata
emit_once comp.rodata
emit_once prov.rodata
emit_once turn.rodata
emit_once pstore.rodata
emit_once cm.rodata
emit_once plugins.rodata
emit_once tui.rodata
emit_once transcript.rodata
emit_once tabs.rodata
emit_once md.rodata
emit_once shades.rodata
emit_once rpc.rodata
emit_once road.rodata
emit_once pairing.rodata
emit_once submissions.rodata
emit_once server.rodata
emit_once sync.rodata
emit_once client.rodata
emit_once agent.rodata

text_end:

align host_exe.PAGE_SIZE
data_start:
emit_once host.data
data_end:
emit host_exe.footer
mem_end:
