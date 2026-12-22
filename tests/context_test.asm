// Standalone dual-arch executable harness for the context module.

import "std/host_exe.asm" as exe
import "asm/host.asm" as host
import "abra/buf.asm" as buf
import "abra/json.asm" as json
import "abra/context.asm" as context
import "abra/context_test.asm" as test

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
