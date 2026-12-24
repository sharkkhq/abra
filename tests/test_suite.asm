// tests/test_suite.asm — Dual-Arch Native Executable Harness for Abra Test Suite
// Targets: sysv_x64, aapcs64 (Linux ELF64), darwin_*, win64_* via std/host_exe.asm

import "std/host_exe.asm" as exe
import "std/net/mcp.asm" as mcp
import "std/parse/code_scan.asm" as code_scan
import "std/toml.asm" as toml_std
import "asm/host.asm" as host
import "asm/chai_bridge.asm" as chai_bridge
import "abra/buf.asm" as abuf
import "abra/progress.asm" as progress
import "abra/json.asm" as ajson
import "abra/attachments.asm" as attachments
import "abra/tools.asm" as atools
import "abra/session.asm" as asess
import "abra/journal.asm" as journal
import "abra/identity.asm" as aidentity
import "abra/compact.asm" as acompact
import "abra/prompts.asm" as aprompts
import "abra/bundled.asm" as bundled
import "abra/version.asm" as version
import "abra/config.asm" as aconfig
import "abra/codemode.asm" as acodemode
import "abra/mcp.asm" as amcp
import "abra/plugins.asm" as aplugins
import "abra/copilot_sdk.asm" as acopilot
import "abra/http.asm" as ahttp
import "abra/fetch.asm" as fetch
import "abra/search.asm" as search
import "abra/provider.asm" as aprov
import "abra/providers_store.asm" as apstore
import "abra/tui.asm" as atui
import "abra/markdown.asm" as md
import "abra/shades.asm" as shades
import "abra/road.asm" as aroad
import "abra/pairing.asm" as apairing
import "abra/server.asm" as aserver
import "abra/client.asm" as aclient
import "abra/acp.asm" as aacp
import "abra/test_suite.asm" as tsuite

if_arch x86
	bits 64
end

org exe.ORG_BASE

emit exe.header(entry=exe._start, text_end=text_end, data_start=data_start, data_end=data_end, mem_end=mem_end)
emit exe.start_main(entry_fn=main)

alias main = tsuite.test_main

emit_once host.text
emit_once chai_bridge.text
emit_once mcp.text
emit_once code_scan.text
emit_once toml_std.text
emit_once abuf.text
emit_once progress.text
emit_once ajson.text
emit_once attachments.text
emit_once atools.text
emit_once asess.text
emit_once journal.text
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
emit_once aserver.text
emit_once aclient.text
emit_once aacp.text
emit_once tsuite.text

emit_once host.rodata
emit_once attachments.rodata
emit_once chai_bridge.rodata
emit_once mcp.rodata
emit_once atools.rodata
emit_once asess.rodata
emit_once journal.rodata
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
emit_once aserver.rodata
emit_once aclient.rodata
emit_once aacp.rodata
emit_once tsuite.rodata

text_end:

align exe.PAGE_SIZE
data_start:
emit_once host.data
data_end:
emit exe.footer
mem_end:
