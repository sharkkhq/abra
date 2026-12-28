// asm/chai_bridge.asm — Abra Portable 6-ABI Bridge to Embedded Chai Python 3.12 VM
// Emits 0 bytes on import (`region rodata` + `region text`).
// Sandboxed by construction: wires page hooks + stdout/stderr capture hooks + host_ctx +
// host_dispatch ONLY. Deliberately omits read_file, write_file, host_ops, and cpy_load hooks.

module_version 1, 0, 0

import "chai/lib.asm" as chai
import "asm/host.asm" as host
import "src/buf.hydro" as abuf

if_arch x86
	bits 64
end

// ---- Portable Constants ----
// hydro: const CHAI_VM_SIZE: u64 = 768
// hydro: const CHAI_STATUS_OK: i32 = 0
// hydro: const CHAI_STATUS_SYNTAX_ERR: i32 = 1
// hydro: const CHAI_STATUS_RUNTIME_ERR: i32 = 2
// hydro: const CHAI_STATUS_FUEL: i32 = 3
// hydro: const CHAI_STATUS_OOM: i32 = 4
// hydro: const CHAI_EXC_TYPE: u32 = 3
// hydro: const CHAI_EXC_VALUE: u32 = 4
// hydro: const CHAI_EXC_RUNTIME: u32 = 11
// hydro: const VAL_NONE: u64 = 0xFFF9000000000000
// hydro: const VAL_FALSE: u64 = 0xFFF9000000000002
// hydro: const VAL_TRUE: u64 = 0xFFF9000000000003
// hydro: const VAL_EXC: u64 = 0xFFF9000000000006
// hydro: const TAG_MASK: u64 = 0xFFFF000000000000
// hydro: const PTR_MASK: u64 = 0x0000FFFFFFFFFFFF
// hydro: const TAG_SMALLINT: u64 = 0xFFFA000000000000
// hydro: const TAG_STR: u64 = 0xFFFB000000000000

CHAI_VM_SIZE            = 768
CHAI_STATUS_OK          = 0
CHAI_STATUS_SYNTAX_ERR  = 1
CHAI_STATUS_RUNTIME_ERR = 2
CHAI_STATUS_FUEL        = 3
CHAI_STATUS_OOM         = 4
CHAI_EXC_TYPE           = 3
CHAI_EXC_VALUE          = 4
CHAI_EXC_RUNTIME        = 11

VAL_NONE     = 0xFFF9000000000000
VAL_FALSE    = 0xFFF9000000000002
VAL_TRUE     = 0xFFF9000000000003
VAL_EXC      = 0xFFF9000000000006
TAG_MASK     = 0xFFFF000000000000
PTR_MASK     = 0x0000FFFFFFFFFFFF
TAG_SMALLINT = 0xFFFA000000000000
TAG_STR      = 0xFFFB000000000000

// Verified offsets from chai/chai/core.asm & chai/src/core.hydro:
//   VmState.host_ctx == 472
//   PyStr.byte_len   == 28
//   PyStr.data       == 32
_VM_OFF_HOST_CTX   = 472
_PYSTR_OFF_BYTELEN = 28
_PYSTR_OFF_DATA    = 32

// ============================================================================
// Zero-Byte Aliases
// ============================================================================

// hydro: function cb_destroy(vm: *u8)
alias cb_destroy = chai.chai_destroy

// hydro: function cb_set_fuel(vm: *u8, fuel: u64)
alias cb_set_fuel = chai.chai_set_fuel

// hydro: function cb_set_max_memory(vm: *u8, max_bytes: u64)
alias cb_set_max_memory = chai.chai_set_max_memory

// hydro: function cb_register_native(vm: *u8, name: *const u8, name_len: u64, id: u32): i32
alias cb_register_native = chai.chai_register_native

// hydro: function cb_set_dispatch(vm: *u8, fn_ptr: u64)
alias cb_set_dispatch = chai.chai_set_host_dispatch

// hydro: function cb_format_exception(vm: *u8, dst: *u8, cap: u64): u64
alias cb_format_exception = chai.chai_format_exception

// hydro: function cb_raise(vm: *u8, kind: u32, msg: *const u8, len: u32): u64
alias cb_raise = chai.chai_raise

// ============================================================================
// Contracts
// ============================================================================

contract _cb_alloc_pages
	inputs    abi.arg0, abi.arg1
	outputs   abi.ret0
	clobbers  abi.volatile, flags
	stack_net 0
end

contract _cb_free_pages
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   abi.ret0
	clobbers  abi.volatile, flags
	stack_net 0
end

contract _cb_write_stdout
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   abi.ret0
	clobbers  abi.volatile, flags
	stack_net 0
end

contract _cb_write_stderr
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   abi.ret0
	clobbers  abi.volatile, flags
	stack_net 0
end

// hydro: function cb_init(vm: *u8, heap: *u8, heap_bytes: u64, ctx: u64): i32
contract cb_init
	inputs    abi.arg0, abi.arg1, abi.arg2, abi.arg3
	outputs   abi.ret0
	clobbers  abi.volatile, flags
	stack_net 0
end

// hydro: function cb_eval(vm: *u8, src: *const u8, len: u64): (u64, i32)
contract cb_eval
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   abi.ret0, abi.ret1
	clobbers  abi.volatile, flags
	stack_net 0
end

// hydro: function cb_str_new(vm: *u8, ptr: *const u8, len: u64): u64
contract cb_str_new
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   abi.ret0
	clobbers  abi.volatile, flags
	stack_net 0
end

// hydro: function cb_val_as_str(val: u64): (*const u8, usize)
contract cb_val_as_str
	inputs    abi.arg0
	outputs   abi.ret0, abi.ret1
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function cb_val_as_i64(val: u64): (i64, bool)
contract cb_val_as_i64
	inputs    abi.arg0
	outputs   abi.ret0, abi.ret1
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function cb_get_host_ctx(vm: *const u8): u64
contract cb_get_host_ctx
	inputs    abi.arg0
	outputs   abi.ret0
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// ============================================================================
// Regions
// ============================================================================

region rodata, align=16
	emit_once chai.rodata
end

region text, align=16
	emit_once chai.text

// Page allocator hook: fn(host_ctx, size) -> ptr
align 16
_cb_alloc_pages:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1
		frame save abi.lr, align 16
			a0 := a1
			invoke host.vm_alloc
		end
		ret
	end

// Page free hook: fn(host_ctx, ptr, size) -> i64
align 16
_cb_free_pages:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		frame save abi.lr, align 16
			a0 := a1
			a1 := a2
			invoke host.vm_free
		end
		ret
	end

// Stdout capture hook: fn(host_ctx, ptr, len) -> bool
// host_ctx points to CodeModeCtx whose offset 0 is stdout_buf: buf.Buf.
// Capped at 65536 bytes to prevent unbounded host RAM DoS while keeping full 32 KiB output budget.
align 16
_cb_write_stdout:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let r0 @ abi.ret0, t0 @ abi.t0, t1 @ abi.t1
		frame save abi.lr, align 16
			if a0 == 0 then
				r0 = 0
				goto .done
			end
			if a2 == 0 then
				r0 = 1
				goto .done
			end
			t0 = mem64[a0 + 8] // stdout_buf.len
			movi @t1, 65536
			if t0 >=u t1 then
				r0 = 1
				goto .done
			end
			t1 -= t0
			if a2 >u t1 then
				a2 := t1
			end
			invoke abuf.buf_push_bytes
		.done:
		end
		ret
	end

// Stderr capture hook: fn(host_ctx, ptr, len) -> bool
// host_ctx + 24 points to CodeModeCtx.stderr_buf: buf.Buf.
// Capped at 65536 bytes to prevent unbounded host RAM DoS.
align 16
_cb_write_stderr:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let r0 @ abi.ret0, t0 @ abi.t0, t1 @ abi.t1
		frame save abi.lr, align 16
			if a0 == 0 then
				r0 = 0
				goto .done
			end
			if a2 == 0 then
				r0 = 1
				goto .done
			end
			a0 += 24
			t0 = mem64[a0 + 8] // stderr_buf.len
			movi @t1, 65536
			if t0 >=u t1 then
				r0 = 1
				goto .done
			end
			t1 -= t0
			if a2 >u t1 then
				a2 := t1
			end
			invoke abuf.buf_push_bytes
		.done:
		end
		ret
	end

// Initialize sandboxed Chai VM:
//   1. chai_init(vm, heap, heap_bytes)
//   2. chai_set_host_ctx(vm, ctx)
//   3. chai_set_page_hooks(vm, _cb_alloc_pages, _cb_free_pages)
//   4. chai_set_write_hooks(vm, _cb_write_stdout, _cb_write_stderr)
//   5. Deliberately leaves read_file/write_file/host_ops/cpy_load hooks NULL.
align 16
cb_init:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, a3 @ abi.arg3
		let r0 @ abi.ret0
		let vm_s @ abi.s0, ctx_s @ abi.s1
		frame save abi.lr, abi.s0, abi.s1, align 16
			vm_s := a0
			ctx_s := a3
			invoke chai.chai_init
			if r0 ~= 0 then
				goto .done
			end
			a0 := vm_s
			a1 := ctx_s
			invoke chai.chai_set_host_ctx
			a0 := vm_s
			addr @a1, _cb_alloc_pages
			addr @a2, _cb_free_pages
			invoke chai.chai_set_page_hooks
			a0 := vm_s
			addr @a1, _cb_write_stdout
			addr @a2, _cb_write_stderr
			invoke chai.chai_set_write_hooks
			r0 = 0
		.done:
		end
		ret
	end

// Evaluate Python source string: cb_eval(vm, src, len) -> (val, status)
align 16
cb_eval:
	do
		let a3 @ abi.arg3
		frame save abi.lr, align 16
			a3 = 0
			invoke chai.chai_eval
		end
		ret
	end

// Allocate NaN-boxed Chai string Val from UTF-8 bytes: cb_str_new(vm, ptr, len) -> Val
align 16
cb_str_new:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let r0 @ abi.ret0, t0 @ abi.t0
		frame save abi.lr, align 16
			movi @t0, 0xFFFFFFFF
			if a2 >u t0 then
				a2 := t0
			end
			invoke chai.chai_str_new_bytes
			if r0 == 0 then
				movi @r0, VAL_EXC
				goto .done
			end
			movi @t0, PTR_MASK
			r0 &= t0
			movi @t0, TAG_STR
			r0 |= t0
		.done:
		end
		ret
	end

// Safely extract (data_ptr, byte_len) if val is a PyStr; otherwise (0, 0).
align 16
cb_val_as_str:
	do
		let v @ abi.arg0
		let r0 @ abi.ret0, r1 @ abi.ret1
		let t0 @ abi.t0, t1 @ abi.t1
		movi @t0, TAG_MASK
		t1 := v
		t1 &= t0
		movi @t0, TAG_STR
		if t1 ~= t0 then
			r0 = 0
			r1 = 0
			ret
		end
		movi @t0, PTR_MASK
		t1 := v
		t1 &= t0
		if t1 == 0 then
			r0 = 0
			r1 = 0
			ret
		end
		r0 = mem64[t1 + _PYSTR_OFF_DATA]
		r1 = mem32[t1 + _PYSTR_OFF_BYTELEN]
		ret
	end

// Safely extract (i64, bool) if val is a small int or bool; otherwise (0, false).
align 16
cb_val_as_i64:
	do
		let v @ abi.arg0
		let r0 @ abi.ret0, r1 @ abi.ret1
		let t0 @ abi.t0, t1 @ abi.t1
		movi @t0, TAG_MASK
		t1 := v
		t1 &= t0
		movi @t0, TAG_SMALLINT
		if t1 == t0 then
			r0 := v
			r0 <<= 16
			r0 >>>= 16
			r1 = 1
			ret
		end
		movi @t0, 0xFFFFFFFFFFFFFFFE
		t1 := v
		t1 &= t0
		movi @t0, VAL_FALSE
		if t1 == t0 then
			r0 := v
			r0 &= 1
			r1 = 1
			ret
		end
		r0 = 0
		r1 = 0
		ret
	end

// Read VmState.host_ctx safely.
align 16
cb_get_host_ctx:
	do
		let vm @ abi.arg0
		let r0 @ abi.ret0
		if vm == 0 then
			r0 = 0
			ret
		end
		r0 = mem64[vm + _VM_OFF_HOST_CTX]
		ret
	end

end
