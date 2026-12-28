// Standalone dual-arch executable harness for the context module.

import "std/host_exe.asm" as exe
import "asm/host.asm" as host
import "src/buf.hydro" as buf
import "src/json.hydro" as json
import "src/context.hydro" as context
import "tests/context_test.hydro" as test

if_arch x86
	bits 64
end

org exe.ORG_BASE
emit exe.header(entry=exe._start, text_end=text_end, data_start=data_start, data_end=data_end, mem_end=mem_end)
emit exe.start_main(entry_fn=main)
alias main = test.main

emit_once host.text
emit_once buf.text
emit_once json.text
emit_once context.text
emit_once test.text

text_end:
emit_once host.rodata
emit_once context.rodata
emit_once test.rodata

data_start:
emit_once host.data
data_end:
mem_end:
emit exe.footer
