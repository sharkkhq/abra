// copilot_sdk/lib.asm — Standalone Pure Sapphire/Hydro Copilot SDK Public Facade
// 0 bytes emitted on import (`region rodata` + `region text`, zero-byte `alias` exports).
// Freestanding, zero-libc, zero-global, dual-arch (`sysv_x64`, `aapcs64`, `darwin_*`, `win64_*`).

module_version 1, 0, 0

import "std/net/mcp.hydro" as mcp
import "src/buf.hydro" as buf
import "src/json.hydro" as json
import "src/copilot_sdk.hydro" as impl

alias TRANSPORT_FDS                  = impl.TRANSPORT_FDS
alias TRANSPORT_STDIO                = impl.TRANSPORT_STDIO
alias TRANSPORT_TCP                  = impl.TRANSPORT_TCP
alias PERM_DENY                      = impl.PERM_DENY
alias PERM_APPROVE                   = impl.PERM_APPROVE
alias MIN_PROTO_VER                  = impl.MIN_PROTO_VER

alias copilot_client_init            = impl.copilot_client_init
alias copilot_client_start           = impl.copilot_client_start
alias copilot_client_stop            = impl.copilot_client_stop
alias copilot_call_raw               = impl.copilot_call_raw
alias copilot_ping                   = impl.copilot_ping
alias copilot_list_models            = impl.copilot_list_models
alias copilot_session_create         = impl.copilot_session_create
alias copilot_session_send_and_wait  = impl.copilot_session_send_and_wait
alias copilot_session_destroy        = impl.copilot_session_destroy

region rodata, align=16
	emit_once mcp.rodata
	emit_once impl.rodata
end

region text, align=16
	emit_once mcp.text
	emit_once buf.text
	emit_once json.text
	emit_once impl.text
end
