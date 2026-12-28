// Standalone dual-arch executable harness for bench/tui_bench.hydro.

import "std/host_exe.asm" as exe
import "asm/host.asm" as host
import "src/buf.hydro" as buf
import "src/markdown.hydro" as md
import "src/shades.hydro" as shade
import "src/progress.hydro" as progress
import "src/tui.hydro" as tui
import "bench/tui_bench.hydro" as bench

if_arch x86
	bits 64
end

org exe.ORG_BASE
emit exe.header(entry=exe._start, text_end=text_end, data_start=data_start, data_end=data_end, mem_end=mem_end)
emit exe.start_main(entry_fn=main)
alias main = bench.main

emit_once host.text
emit_once buf.text
emit_once md.text
emit_once shade.text
emit_once progress.text
emit_once tui.text
emit_once bench.text

text_end:
emit_once host.rodata
emit_once progress.rodata
emit_once md.rodata
emit_once shade.rodata
emit_once tui.rodata
emit_once bench.rodata

data_start:
emit_once host.data
data_end:
mem_end:
emit exe.footer
