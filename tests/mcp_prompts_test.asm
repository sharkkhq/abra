// Standalone dual-arch executable harness for MCP resilience & lazy skill cache tests.

import "std/host_exe.asm" as exe
import "std/net/mcp.hydro" as net_mcp
import "std/toml.hydro" as toml_std
import "asm/host.asm" as host
import "src/buf.hydro" as abuf
import "src/progress.hydro" as progress
import "src/json.hydro" as ajson
import "src/http.hydro" as ahttp
import "abra/version.hydro" as version
import "abra/bundled.hydro" as bundled
import "src/mcp.hydro" as amcp
import "src/prompts.hydro" as aprompts
import "tests/mcp_prompts_test.hydro" as test

if_arch x86
	bits 64
end

org exe.ORG_BASE
emit exe.header(entry=exe._start, text_end=text_end, data_start=data_start, data_end=data_end, mem_end=mem_end)
emit exe.start_main(entry_fn=main)
alias main = test.main

emit_once host.text
emit_once net_mcp.text
emit_once toml_std.text
emit_once abuf.text
emit_once progress.text
emit_once ajson.text
emit_once ahttp.text
emit_once version.text
emit_once bundled.text
emit_once amcp.text
emit_once aprompts.text
emit_once test.text

emit_once host.rodata
emit_once progress.rodata
emit_once net_mcp.rodata
emit_once ahttp.rodata
emit_once version.rodata
emit_once bundled.rodata
emit_once amcp.rodata
emit_once aprompts.rodata
emit_once test.rodata

text_end:
align exe.PAGE_SIZE
data_start:
emit_once host.data
data_end:
emit exe.footer
mem_end:
