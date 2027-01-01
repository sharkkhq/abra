// asm/host.asm — Abra Portable 6-ABI Host Bridge (0 bytes emitted on import)
// Unified zero-libc OS, VM, FS, Process, Socket, TLS 1.3, Time, Random,
// Crypto (BLAKE3, CRC32C), Compression (Corphish), and JSON/TOML/URL/Chunked FFI.
//
// All Hydro modules import "asm/host.asm" as host and compile with `-t portable`.
// Binaries/tests emit `host.rodata` and `host.text` once.

module_version 1, 0, 0

import "std/mem.hydro" as smem
import "std/os/io.asm" as osio
import "std/os/fs.asm" as osfs
import "std/os/proc.asm" as osproc
import "std/os/net.asm" as osnet
import "std/os/poll.asm" as ospoll
import "std/os/thread.asm" as osthread
import "std/os/sync.asm" as ossync
import "std/os/vm.asm" as osvm
import "std/os/time.asm" as ostime
import "std/crypto/random.asm" as osrand
import "std/crypto/sha256.hydro" as sha256
import "std/crypto/sha512.hydro" as sha512
import "std/crypto/blake3.hydro" as blake3
import "std/hash/crc32c.hydro" as crc32c
import "std/enc/codec.hydro" as codec
import "std/compress/corphish/format.hydro" as cfmt
import "std/compress/corphish/aquajet.hydro" as caq
import "std/net/url.hydro" as url
import "std/net/http_chunked.hydro" as hchunk
import "std/unicode.hydro" as unicode
import "std/parse/asn1.hydro" as asn1
import "std/parse/pem.hydro" as pem
import "std/crypto/fe25519.hydro" as fe25519
import "std/crypto/aes_gcm.hydro" as aes_gcm
import "std/crypto/chacha20_poly1305.hydro" as cc_poly
import "std/crypto/x25519.hydro" as x25519
import "std/crypto/p256.hydro" as p256
import "std/crypto/p384.hydro" as p384
import "std/crypto/ed25519.hydro" as ed25519
import "std/crypto/rsa_verify.hydro" as rsa_verify
import "std/crypto/x509.hydro" as x509
import "std/crypto/csprng.hydro" as csprng
import "std/net/tls13_record.hydro" as tls13_rec
import "std/net/tls13.hydro" as tls13
import "std/net/tls12.hydro" as tls12
import "std/net/ca_bundle.hydro" as ca_bundle
import "std/net/tls.hydro" as tls
import "std/hash/crc32.hydro" as crc32
import "std/compress/deflate.hydro" as deflate
import "std/compress/gzip.hydro" as gzip

if_abi linux
	import "std/abi/linux.asm" as sys
	_O_RDONLY     = sys.O_RDONLY
	_O_WRONLY     = sys.O_WRONLY
	_O_CREAT      = sys.O_CREAT
	_O_TRUNC      = sys.O_TRUNC
	_O_APPEND     = sys.O_APPEND
	_AT_FDCWD     = sys.AT_FDCWD
	_SIGKILL      = 9
	_SIGTERM      = 15
	_TCGETS_REQ   = 0x5401
	_TCSETS_REQ   = 0x5402
	_TCSETSW_REQ  = 0x5403
	_TCFLSH_REQ   = 0x540B
	_TIOCGWINSZ   = 0x5413
	_SA_NODEFER   = 0x40000000
	_SA_RESETHAND = 0x80000000
elseif_abi darwin
	import "std/abi/darwin.asm" as dar
	_O_RDONLY     = dar.O_RDONLY
	_O_WRONLY     = dar.O_WRONLY
	_O_CREAT      = dar.O_CREAT
	_O_TRUNC      = dar.O_TRUNC
	_O_APPEND     = dar.O_APPEND
	_AT_FDCWD     = dar.AT_FDCWD
	_SIGKILL      = 9
	_SIGTERM      = 15
	_TCGETS_REQ   = 0x40487413
	_TCSETS_REQ   = 0x80487414
	_TCSETSW_REQ  = 0x80487415
	_TIOCGWINSZ   = 0x40087468
end

if_arch x86
	bits 64
end

// ---- Portable Constants ----
// hydro: const STDIN_FD: i64 = 0
// hydro: const STDOUT_FD: i64 = 1
// hydro: const STDERR_FD: i64 = 2
// hydro: const SEEK_SET: u32 = 0
// hydro: const SEEK_CUR: u32 = 1
// hydro: const SEEK_END: u32 = 2
// hydro: const POLL_READ: u32 = 1
// hydro: const POLL_WRITE: u32 = 2
// hydro: const POLL_ERR: u32 = 4
// hydro: const POLL_HUP: u32 = 8
// hydro: const AQUAJET_SCRATCH_SZ: usize = 16384

STDIN_FD           = 0
STDOUT_FD          = 1
STDERR_FD          = 2
SEEK_SET           = 0
SEEK_CUR           = 1
SEEK_END           = 2
POLL_READ          = 1
POLL_WRITE         = 2
POLL_ERR           = 4
POLL_HUP           = 8
AQUAJET_SCRATCH_SZ = 16384

// ============================================================================
// Hydro Typed FFI Surface (Zero-Byte Aliases + Portable Wrappers)
// ============================================================================

// ---- Virtual Memory ----
// hydro: function vm_alloc(size: usize): *u8
alias vm_alloc = osvm.alloc_rw
// hydro: function vm_remap(ptr: *u8, old_size: usize, new_size: usize): *u8
alias vm_remap = osvm.remap
// hydro: function vm_free(ptr: *u8, size: usize): i64
alias vm_free = osvm.free

// ---- Stdio / FD I/O ----
// hydro: function fd_read(fd: i64, buf: *u8, len: usize): isize
alias fd_read = osio.read
// hydro: function fd_write(fd: i64, buf: *const u8, len: usize): isize
alias fd_write = osio.write
// hydro: function fd_write_all(fd: i64, buf: *const u8, len: usize): i64
alias fd_write_all = osio.write_all
// hydro: function fd_isatty(fd: i64): i64
alias fd_isatty = osio.isatty

// ---- Filesystem ----
// Open mode (0 read, 1 directory, 2 read/write, 3 /proc pipe writer, 4 private append/create). Linux flag values
// differ on x64 and ARM64, so keep those constants at the ABI boundary.
// hydro: function fs_open_existing(dir: i32, path: *const u8, kind: i32): i32
contract fs_open_existing
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   abi.ret0
	clobbers  abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end
// hydro: function fs_open_ro(path: *const u8): i64
alias fs_open_ro = osfs.open_ro
// hydro: function fs_open_rw_create(path: *const u8): i64
alias fs_open_rw_create = osfs.open_rw_create
// hydro: function fs_open_write_trunc(path: *const u8): i64
alias fs_open_write_trunc = osfs.open_write_trunc
// hydro: function fs_open_excl_temp(path: *const u8): i64
alias fs_open_excl_temp = osfs.open_excl_temp
// hydro: function fs_memfd(name: *const u8, flags: u64): i64
contract fs_memfd
	inputs    abi.arg0, abi.arg1
	outputs   abi.ret0
	clobbers  abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end
// hydro: function fs_flock(fd: i64, op: u32): i64
alias fs_flock = osfs.flock
// hydro: function fs_close(fd: i64): i64
alias fs_close = osfs.close
// hydro: function fs_pread(fd: i64, dst: *u8, len: usize, offset: u64): isize
alias fs_pread = osfs.pread
// hydro: function fs_pwrite(fd: i64, src: *const u8, len: usize, offset: u64): isize
alias fs_pwrite = osfs.pwrite
// hydro: function fs_seek(fd: i64, offset: i64, whence: u32): i64
alias fs_seek = osfs.seek
// hydro: function fs_fsync(fd: i64): i64
alias fs_fsync = osfs.flush
// hydro: function fs_ftruncate(fd: i64, size: u64): i64
alias fs_ftruncate = osfs.ftruncate
// hydro: function fs_file_size(path: *const u8): i64
alias fs_file_size = osfs.file_size
// hydro: function fs_path_metadata(path: *const u8, out: *u64): i64
alias fs_path_metadata = osfs.path_metadata
// hydro: function fs_handle_size(fd: i64): i64
alias fs_handle_size = osfs.handle_size
// hydro: function fs_exists(path: *const u8): u64
alias fs_exists = osfs.exists
// hydro: function fs_is_dir(path: *const u8): i64
alias fs_is_dir = osfs.is_dir
// hydro: function fs_mkdir(path: *const u8, mode: u32): i64
alias fs_mkdir = osfs.mkdir
// hydro: function fs_unlink(path: *const u8): i64
alias fs_unlink = osfs.unlink
// hydro: function fs_unlinkat(dir: i32, path: *const u8, flags: i32): i32
alias fs_unlinkat = osfs.unlinkat
// hydro: function fs_owned_mode(fd: i32): i32
contract fs_owned_mode
	inputs    abi.arg0
	outputs   abi.ret0
	clobbers  abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end
// hydro: function fs_rename(old_path: *const u8, new_path: *const u8): i64
alias fs_rename = osfs.rename
// hydro: function fs_readlinkat(dirfd: i32, path: *const u8, dst: *u8, size: usize): isize
alias fs_readlinkat = osfs.readlinkat
// hydro: function proc_exec(path: *const u8, argv: *const u64, envp: *const u64): i64
alias proc_exec = osproc.execve
// hydro: function fs_getcwd(buf: *u8, size: usize): isize
alias fs_getcwd = osfs.getcwd
// hydro: function fs_chdir(path: *const u8): i64
alias fs_chdir = osfs.chdir
// hydro: function fs_read_buf(path: *const u8, dst: *u8, cap: usize): isize
alias fs_read_buf = osfs.read_file_buf
// hydro: function fs_write_all(path: *const u8, src: *const u8, len: usize): i64
alias fs_write_all = osfs.write_file_all
// hydro: function fs_mmap_ro(path: *const u8, max_size: usize): (i64, u64)
alias fs_mmap_ro = osfs.mmap_file_ro
// hydro: function fs_unmap_ro(addr: u64, len: usize): i64
alias fs_unmap_ro = osfs.unmap_file_ro
// hydro: function fs_getdents64(fd: i32, buf: *u8, len: usize): isize
alias fs_getdents64 = osfs.getdents64

// ---- Time & Random ----
// hydro: function time_mono_ns(): u64
alias time_mono_ns = ostime.clock_monotonic_ns
// hydro: function time_real_ns(): u64
alias time_real_ns = ostime.clock_realtime_ns
// hydro: function sleep_ns(duration_ns: u64): i64
alias sleep_ns = ostime.sleep_ns
// hydro: function rand_fill(dst: *u8, len: usize): i64
alias rand_fill = osrand.fill_bytes

// ---- Networking & TLS 1.3 ----
// hydro: function net_resolve_ipv4(host_cstr: *const u8): i64
alias net_resolve_ipv4 = osnet.resolve_ipv4
// hydro: function net_tcp_open(): i64
contract net_tcp_open
	outputs   abi.ret0
	clobbers  abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end
// hydro: function net_unix_open(): i64
contract net_unix_open
	outputs   abi.ret0
	clobbers  abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end
// hydro: function net_bind_device(fd: i64, name: *const u8): i64
contract net_bind_device
	inputs    abi.arg0, abi.arg1
	outputs   abi.ret0
	clobbers  abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end
// hydro: function net_peer4(fd: i64, address: *u32, len: *u32): i64
contract net_peer4
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   abi.ret0
	clobbers  abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end
// hydro: function net_listen4(fd: i64, address: *const u32): i64
contract net_listen4
	inputs    abi.arg0, abi.arg1
	outputs   abi.ret0
	clobbers  abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end
// hydro: function net_connect4(fd: i64, address: *const u32): i64
contract net_connect4
	inputs    abi.arg0, abi.arg1
	outputs   abi.ret0
	clobbers  abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end
// hydro: function net_connect_unix(fd: i64, addr: *const u8, addrlen: usize): i64
contract net_connect_unix
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   abi.ret0
	clobbers  abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end
// hydro: function net_tcp_connect(ipv4_net: u32, port_host: u16): i64
alias net_tcp_connect = osnet.tcp_connect
// hydro: function net_tcp_connect_nonblock(ipv4_net: u32, port_host: u16): i64
alias net_tcp_connect_nonblock = osnet.tcp_connect_nonblock
// hydro: function net_socket_error(fd: i64): i64
alias net_socket_error = osnet.socket_error
// hydro: function net_shutdown(fd: i32, how: i32): i32
alias net_shutdown = osnet.shutdown
// hydro: function net_tcp_listen(ipv4_net: u32, port_host: u16, backlog: i32): i64
alias net_tcp_listen = osnet.tcp_listen
// hydro: function net_tcp_accept(listen_fd: i64, nonblock: u32): i64
alias net_tcp_accept = osnet.tcp_accept
// hydro: function net_set_nonblock(fd: i64, enable: u32): i64
alias net_set_nonblock = osnet.set_nonblock
// hydro: function net_send_all(fd: i64, buf: *const u8, len: usize): isize
alias net_send_all = osnet.send_all
// hydro: function net_recv_some(fd: i64, buf: *u8, len: usize): isize
alias net_recv_some = osnet.recv_some
// hydro: function net_close(fd: i32): i32
alias net_close = osnet.close

// ---- Crypto & Compression ----
// hydro: function blake3_hash(data: *const u8, len: usize, out: *u8, out_len: usize)
alias blake3_hash = blake3.hash
// hydro: function crc32c_hash(src: *const u8, len: usize): u32
alias crc32c_hash = crc32c.hash
// hydro: function crc32c_update(crc: u32, src: *const u8, len: usize): u32
alias crc32c_update = crc32c.update

// ---- Ed25519 (RFC 8032) ----
// Derive the 32-byte public key from a 32-byte seed.
// hydro: function ed25519_pubkey(pub32: *u8, seed32: *const u8)
alias ed25519_pubkey = ed25519.pubkey
// Sign msg with a 32-byte seed; sig64 and pub32 are 32/64 raw-byte buffers (no hex here).
// hydro: function ed25519_sign(sig64: *u8, msg: *const u8, msg_len: usize, seed32: *const u8, pub32: *const u8)
contract ed25519_sign
	inputs    abi.arg0, abi.arg1, abi.arg2, abi.arg3, abi.arg4
	outputs   none
	clobbers  abi.volatile_gp, flags
	stack_max 2496
	stack_net 0
end
// Verify sig64 over msg under pub32; returns 1 only for a canonical valid signature.
// hydro: function ed25519_verify(sig64: *const u8, msg: *const u8, msg_len: usize, pub32: *const u8): bool
alias ed25519_verify = ed25519.verify

// ---- Process & Poll ----
// hydro: function proc_fork(): i64
alias proc_fork = osproc.fork
// hydro: function proc_setsid(): i32
alias proc_setsid = osproc.setsid
// hydro: function proc_dup2(oldfd: i32, newfd: i32): i32
alias proc_dup2 = osproc.dup2
// hydro: function worker_isolate(read_owner: i64): i64
contract worker_isolate
	inputs abi.arg0
	outputs abi.ret0
	clobbers abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end
// hydro: function local_pair(fds: *i32): i64
contract local_pair
	inputs abi.arg0
	outputs abi.ret0
	clobbers abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end
// hydro: function pipe_create(fds: *i32): i32
alias pipe_create = osproc.pipe_create
// hydro: function proc_kill(pid: i64, sig: i64): i64
alias proc_kill = osproc.kill
// hydro: function proc_getpid(): i64
alias proc_getpid = osproc.getpid
// hydro: function proc_sigpipe_set(ignore: u64): i64
alias proc_sigpipe_set = osproc.sigpipe_set
// hydro: function proc_sigmask(how: i32, set: *const u64, old: *u64, size: usize): i64
alias proc_sigmask = osproc.rt_sigprocmask
// hydro: function proc_exit(code: i64)
alias proc_exit = osproc.exit
// hydro: function proc_fcntl(fd: i32, cmd: i32, arg: u64): i64
alias proc_fcntl = osproc.fcntl
// hydro: function proc_find_on_path(name_cstr: *const u8, envp: **const u8, dst_buf: *u8, cap: usize): usize
alias proc_find_on_path = osproc.find_on_path

// ---- Custom Portable Wrappers (Contracts) ----

// hydro: function proc_spawn_pg(args: *const u64, envp: *const u64): i64
// args[0]=exe_cstr, args[1]=argv, args[2]=envp_override_or_0, args[3]=cwd_or_0,
// args[4]=flags (bit0:in_pipe, bit1:out_pipe, bit2:err_pipe, bit3:merge_err_to_out, bit4:in_null, bit7:setsid),
// args[5]=out_fds (*i64[3] -> [in_w, out_r, err_r])
contract proc_spawn_pg
	inputs    abi.arg0, abi.arg1
	outputs   abi.ret0
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function proc_wait(pid: i64, nohang: i64): i64
// Returns: exit code (0..255), -2 if still running (nohang=1), -(sig)-1000 if signaled, -1 on error
contract proc_wait
	inputs    abi.arg0, abi.arg1
	outputs   abi.ret0
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function proc_pidfd_open(pid: i64): i64
// Linux pidfd_open(2). Returns a pollable fd (readable once the process exits,
// including while it is a zombie) or -errno (-3 ESRCH when no such process).
contract proc_pidfd_open
	inputs    abi.arg0
	outputs   abi.ret0
	clobbers  abi.volatile_gp, abi.syscall_clobbers, flags
	stack_net 0
end

// hydro: function poll_fds(fds: *const i64, count: u64, timeout_ms: i64, out_ready: *u32): i64
// Polls up to 16 fds for POLL_READ; writes 1/0 into out_ready[i]; returns ready count or -errno
contract poll_fds
	inputs    abi.arg0, abi.arg1, abi.arg2, abi.arg3
	outputs   abi.ret0
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function poll_fd_write(fd: i64, timeout_ms: i64): i64
contract poll_fd_write
	inputs    abi.arg0, abi.arg1
	outputs   abi.ret0
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function aquajet_compress(src: *const u8, src_len: usize, dst: *u8, dst_cap: usize, scratch: *u8): (usize, bool)
contract aquajet_compress
	inputs    abi.arg0, abi.arg1, abi.arg2, abi.arg3, abi.arg4
	outputs   abi.ret0, abi.ret1
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function aquajet_decompress(src: *const u8, src_len: usize, dst: *u8, dst_cap: usize): (usize, bool)
contract aquajet_decompress
	inputs    abi.arg0, abi.arg1, abi.arg2, abi.arg3
	outputs   abi.ret0, abi.ret1
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function url_parse(src: *const u8, len: usize, out_u32_12: *u32): bool
contract url_parse
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   abi.ret0
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function chunk_init(dec_u64_3: *u64)
alias chunk_init = hchunk.init
// hydro: function chunk_feed(dec_u64_3: *u64, in_ptr: *const u8, in_len: usize, out_ptr: *u8, out_cap: usize, consumed_out: *usize): (usize, i64)
alias chunk_feed = hchunk.feed

// hydro: function mem_copy(dst: *u8, src: *const u8, len: usize)
contract mem_copy
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   none
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function mem_zero(dst: *u8, len: usize)
contract mem_zero
	inputs    abi.arg0, abi.arg1
	outputs   none
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function unicode_width(cp: u32): i64
alias unicode_width = unicode.display_width

// hydro: function term_raw_enter(orig_tios_72: *u8): i64
// Enters native-scrollback raw input mode (NO alt-screen, keeps OPOST so \n works naturally).
contract term_raw_enter
	inputs    abi.arg0
	outputs   abi.ret0
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function term_raw_leave(orig_tios_72: *const u8): i64
contract term_raw_leave
	inputs    abi.arg0
	outputs   abi.ret0
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function term_winsize(out_cols: *u32, out_rows: *u32): i64
contract term_winsize
	inputs    abi.arg0, abi.arg1
	outputs   abi.ret0
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function term_install_signals(orig_tios_72: *const u8)
contract term_install_signals
	inputs    abi.arg0
	outputs   none
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function term_clear_signals()
contract term_clear_signals
	inputs    none
	outputs   none
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

// hydro: function term_take_winch(): u64
contract term_take_winch
	inputs    none
	outputs   abi.ret0
	clobbers  abi.t0, abi.t1, flags
	stack_net 0
end

// hydro: function term_take_cont(): u64
contract term_take_cont
	inputs    none
	outputs   abi.ret0
	clobbers  abi.t0, abi.t1, flags
	stack_net 0
end

// hydro: function term_set_kitty_pushed(pushed: u64)
contract term_set_kitty_pushed
	inputs    abi.arg0
	outputs   none
	clobbers  abi.t0, flags
	stack_net 0
end

contract _host_emergency_restore
	inputs    none
	outputs   none
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

contract _host_sigwinch_handler
	inputs    abi.arg0
	outputs   none
	clobbers  abi.t0, abi.t1
	stack_max 0
	stack_net 0
end

contract _host_sigcont_handler
	inputs    abi.arg0
	outputs   none
	clobbers  abi.t0, abi.t1
	stack_max 0
	stack_net 0
end

contract _host_sigterm_handler
	inputs    abi.arg0
	outputs   none
	clobbers  abi.volatile_gp, abi.s0, abi.lr, flags
	stack_net 0
	noreturn
end

contract _host_sigcrash_handler
	inputs    abi.arg0
	outputs   none
	clobbers  abi.volatile_gp, abi.s0, abi.lr, flags
	stack_net 0
	noreturn
end

contract _host_sigtstp_handler
	inputs    abi.arg0
	outputs   none
	clobbers  abi.volatile_gp, flags
	stack_net 0
end

if_arch x86
	contract _host_sigreturn
		inputs    none
		outputs   none
		clobbers  rax, rcx, r11, flags
		stack_max 0
		noreturn
	end
end

// hydro: function call_stream_cb(fn_ptr: u64, ctx: u64, ptr: *const u8, len: usize): i32
contract call_stream_cb
	inputs    abi.arg0, abi.arg1, abi.arg2, abi.arg3
	outputs   abi.ret0
	clobbers  abi.volatile, flags
	stack_net 0
end

contract _stream_cb_sig
	callback
	inputs    abi.arg0, abi.arg1, abi.arg2
	outputs   abi.ret0
	clobbers  abi.volatile, flags
	stack_net 0
end

// ============================================================================
// Regions
// ============================================================================

region rodata, align=16
	emit_once sha512.rodata
	emit_once codec.rodata
	emit_once crc32c.rodata
	emit_once hchunk.rodata
	emit_once unicode.rodata
	emit_once aes_gcm.rodata
	emit_once p256.rodata
	emit_once p384.rodata
	emit_once ed25519.rodata
	emit_once rsa_verify.rodata
	emit_once x509.rodata
	emit_once tls13_rec.rodata
	emit_once tls13.rodata
	emit_once tls12.rodata
	emit_once ca_bundle.rodata
	emit_once crc32.rodata
	emit_once deflate.rodata
_host_dev_null:
	byte "/dev/null", 0
// Complete async-signal-safe reset sequence (ends sync output first, disables paste/mouse/focus,
// pops Kitty keyboard protocol if pushed, resets modifyOtherKeys, normal cursor keys, progress,
// full SGR + explicit default fg/bg, visible cursor, clean CR+EL).
_host_term_restore_kitty_seq:
	byte 0x1B, "[?2026l"
	byte 0x1B, "[?2004l"
	byte 0x1B, "[?1000l", 0x1B, "[?1002l", 0x1B, "[?1003l", 0x1B, "[?1006l", 0x1B, "[?1004l"
	byte 0x1B, "[<u"
	byte 0x1B, "[>4;0m"
	byte 0x1B, "[?1l"
	byte 0x1B, "]9;4;0", 0x07
	byte 0x1B, "[0m", 0x1B, "[39;49m"
	byte 0x1B, "[?1049l", 0x1B, "[23;0t"
	byte 0x1B, "[?25h"
_HOST_TERM_RESTORE_KITTY_LEN = ($ - _host_term_restore_kitty_seq)

_host_term_restore_nokitty_seq:
	byte 0x1B, "[?2026l"
	byte 0x1B, "[?2004l"
	byte 0x1B, "[?1000l", 0x1B, "[?1002l", 0x1B, "[?1003l", 0x1B, "[?1006l", 0x1B, "[?1004l"
	byte 0x1B, "[>4;0m"
	byte 0x1B, "[?1l"
	byte 0x1B, "]9;4;0", 0x07
	byte 0x1B, "[0m", 0x1B, "[39;49m"
	byte 0x1B, "[?1049l", 0x1B, "[23;0t"
	byte 0x1B, "[?25h"
_HOST_TERM_RESTORE_NOKITTY_LEN = ($ - _host_term_restore_nokitty_seq)
end

region data, align=8
_host_winch_flag:
	qword 0
_host_cont_flag:
	qword 0
_host_saved_active:
	qword 0
_host_kitty_pushed:
	qword 0
_host_saved_tios:
	fill 72, 0
end

region text, align=16
	emit_once smem.text
	emit_once osio.text
	emit_once osfs.text
	emit_once osproc.text
	emit_once osnet.text
	emit_once ospoll.text
	emit_once ossync.text
	emit_once osthread.text
	emit_once osvm.text
	emit_once ostime.text
	emit_once osrand.text
	emit_once sha256.text
	emit_once sha512.text
	emit_once blake3.text
	emit_once crc32c.text
	emit_once codec.text
	emit_once caq.text
	emit_once url.text
	emit_once hchunk.text
	emit_once unicode.text
	emit_once asn1.text
	emit_once pem.text
	emit_once fe25519.text
	emit_once aes_gcm.text
	emit_once cc_poly.text
	emit_once x25519.text
	emit_once p256.text
	emit_once p384.text
	emit_once ed25519.text
	emit_once rsa_verify.text
	emit_once x509.text
	emit_once csprng.text
	emit_once tls13_rec.text
	emit_once tls13.text
	emit_once tls12.text
	emit_once ca_bundle.text
	emit_once tls.text
	emit_once crc32.text
	emit_once deflate.text
	emit_once gzip.text

align 16
mem_copy:
	do
		let dst @ abi.arg0, src @ abi.arg1, len @ abi.arg2
		let i @ abi.t0, b @ abi.t1
		i = 0
		while i <u len do
			b = mem8[src + i]
			mem8[dst + i] = b
			i += 1
		end
		ret
	end

align 16
mem_zero:
	do
		let dst @ abi.arg0, len @ abi.arg1
		let i @ abi.t0, z @ abi.t1
		i = 0
		z = 0
		while i <u len do
			mem8[dst + i] = z
			i += 1
		end
		ret
	end

align 16
net_tcp_open:
	if_abi linux
	do
		let family @ abi.arg0, kind @ abi.arg1, proto @ abi.arg2
		family = sys.AF_INET
		movi @kind, sys.SOCK_STREAM | sys.SOCK_NONBLOCK | sys.SOCK_CLOEXEC
		proto = 0
		sys_trap sys.SYS_SOCKET
		ret
	end
	else
	do
		let rv @ abi.ret0
		rv = -38
		ret
	end
	end

align 16
net_unix_open:
	if_abi linux
	do
		let family @ abi.arg0, kind @ abi.arg1, proto @ abi.arg2
		family = 1 // AF_UNIX
		movi @kind, sys.SOCK_STREAM | sys.SOCK_NONBLOCK | sys.SOCK_CLOEXEC
		proto = 0
		sys_trap sys.SYS_SOCKET
		ret
	end
	else
	do
		let rv @ abi.ret0
		rv = -38
		ret
	end
	end

align 16
net_bind_device:
	if_abi linux
	do
		let level @ abi.arg1, option @ abi.arg2, name @ abi.arg3, len @ abi.arg4
		name := level
		level = 1
		option = 25 // SO_BINDTODEVICE
		len = 16 // IFNAMSIZ
		if_arch x86
			mov r10, @name
		elseif_arch aarch64
		end
		sys_trap sys.SYS_SETSOCKOPT
		ret
	end
	else
	do
		let rv @ abi.ret0
		rv = -38
		ret
	end
	end

align 16
net_peer4:
	if_abi linux
	do
		if_arch x86
			sys_trap 52 // getpeername
		elseif_arch aarch64
			sys_trap 205
		end
		ret
	end
	else
	do
		let rv @ abi.ret0
		rv = -38
		ret
	end
	end

align 16
net_listen4:
	if_abi linux
	do
		let fd @ abi.arg0, backlog @ abi.arg1, len @ abi.arg2, rv @ abi.ret0, saved @ abi.s0
		frame save abi.s0, align 16
			saved := fd
			len = sys.SockAddrIn.SIZE
			sys_trap sys.SYS_BIND
			if rv == 0 then
				fd := saved
				backlog = 128
				sys_trap sys.SYS_LISTEN
			end
		end
		ret
	end
	else
	do
		let rv @ abi.ret0
		rv = -38
		ret
	end
	end

align 16
net_connect4:
	if_abi linux
	do
		let len @ abi.arg2
		len = sys.SockAddrIn.SIZE
		sys_trap sys.SYS_CONNECT
		ret
	end
	else
	do
		let rv @ abi.ret0
		rv = -38
		ret
	end
	end

align 16
net_connect_unix:
	if_abi linux
	do
		sys_trap sys.SYS_CONNECT
		ret
	end
	else
	do
		let rv @ abi.ret0
		rv = -38
		ret
	end
	end

align 16
fs_owned_mode:
	if_abi linux
	do
		let dst @ abi.arg1, res @ abi.ret0, uid @ abi.t0
		frame save abi.lr, locals(st: sys.LinuxStat), align 16
			addr_stack @dst, frame.st
			sys_trap sys.SYS_FSTAT
			if res == 0 then
				invoke osproc.geteuid
				uid = mem32[stack + frame.st + sys.LinuxStat.st_uid]
				if uid == res then
					res = mem32[stack + frame.st + sys.LinuxStat.st_mode]
				else
					res = -1
				end
			end
		end
		ret
	end
	else
	do
		let res @ abi.ret0
		res = -38
		ret
	end
	end

align 16
fs_open_existing:
	if_abi linux
	do
		let kind @ abi.arg2, mode @ abi.arg3
		if kind == 1 then
			movi @kind, sys.O_DIRECTORY | sys.O_NOFOLLOW | sys.O_CLOEXEC
		elseif kind == 2 then
			movi @kind, sys.O_RDWR | sys.O_NOFOLLOW | sys.O_CLOEXEC | sys.O_NONBLOCK
		elseif kind == 4 then
			movi @kind, sys.O_WRONLY | sys.O_APPEND | sys.O_CREAT | sys.O_NOFOLLOW | sys.O_CLOEXEC | sys.O_NONBLOCK
			mode = 384
			tail_invoke osfs.openat
		elseif kind == 3 then
			movi @kind, sys.O_WRONLY | sys.O_CLOEXEC | sys.O_NONBLOCK
		else
			movi @kind, sys.O_RDONLY | sys.O_NOFOLLOW | sys.O_CLOEXEC | sys.O_NONBLOCK
		end
		mode = 0
		tail_invoke osfs.openat
	end
	else
	do
		let r0 @ abi.ret0
		r0 = -38
		ret
	end
	end

align 16
fs_memfd:
	if_abi linux
	do
		sys_trap sys.SYS_MEMFD_CREATE
		ret
	end
	else
	do
		let r0 @ abi.ret0
		r0 = -38
		ret
	end
	end

align 16
call_stream_cb:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, a3 @ abi.arg3
		let r0 @ abi.ret0
		let fn_s @ abi.s0
		frame save abi.lr, abi.s0, align 16
			if a0 == 0 then
				r0 = 0
				goto .done
			end
			fn_s := a0
			a0 := a1
			a1 := a2
			a2 := a3
			invoke_ind @fn_s // advise:contract _stream_cb_sig
		.done:
		end
		ret
	end

if_abi linux
align 16
term_raw_enter:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let r0 @ abi.ret0, t0 @ abi.t0, t1 @ abi.t1
		let orig_s @ abi.s0
		frame save abi.lr, abi.s0, locals(raw: u8[72]), align 16
			orig_s := a0
			// ioctl(0, TCGETS=0x5401, orig_s)
			a0 = 0
			movi @a1, _TCGETS_REQ
			a2 := orig_s
			invoke osfs.ioctl
			if r0 <s 0 then
				goto .done
			end
			// Copy 60 bytes orig -> raw
			addr_stack @a0, frame.raw
			a1 := orig_s
			a2 = 60
			invoke mem_copy
			// c_iflag (+0): clear ICRNL(0x100) | INLCR(0x40) | ISTRIP(0x20) | IXON(0x400) | BRKINT(0x2)
			t0 = mem32[stack + frame.raw + 0]
			movi @t1, 0xFFFFFA9D
			t0 &= t1
			mem32[stack + frame.raw + 0] = t0:32
			// c_lflag (+12): clear ISIG(0x1) | ICANON(0x2) | ECHO(0x8) | ECHONL(0x40) | IEXTEN(0x8000)
			t0 = mem32[stack + frame.raw + 12]
			movi @t1, 0xFFFF7FB4
			t0 &= t1
			mem32[stack + frame.raw + 12] = t0:32
			// c_cc[VMIN=6] (+23) = 1, c_cc[VTIME=5] (+22) = 0
			t0 = 0
			mem8[stack + frame.raw + 22] = t0
			t0 = 1
			mem8[stack + frame.raw + 23] = t0
			// ioctl(0, TCSETS=0x5402, &raw)
			a0 = 0
			movi @a1, _TCSETS_REQ
			addr_stack @a2, frame.raw
			invoke osfs.ioctl
		.done:
		end
		ret
	end
elseif_abi darwin
align 16
term_raw_enter:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let r0 @ abi.ret0, t0 @ abi.t0, t1 @ abi.t1
		let orig_s @ abi.s0
		frame save abi.lr, abi.s0, locals(raw: u8[72]), align 16
			orig_s := a0
			// ioctl(0, TIOCGETA=0x40487413, orig_s)
			a0 = 0
			movi @a1, _TCGETS_REQ
			a2 := orig_s
			invoke osfs.ioctl
			if r0 <s 0 then
				goto .done
			end
			// Copy 72 bytes orig -> raw
			addr_stack @a0, frame.raw
			a1 := orig_s
			a2 = 72
			invoke mem_copy
			// Darwin c_iflag (+0, u64): clear BRKINT(0x2)|ISTRIP(0x20)|INLCR(0x40)|ICRNL(0x100)|IXON(0x200)
			t0 = mem64[stack + frame.raw + 0]
			movi @t1, 0x362
			t1 = ~t1
			t0 &= t1
			mem64[stack + frame.raw + 0] = t0
			// Darwin c_lflag (+24, u64): clear ECHO(0x8)|ECHONL(0x10)|ISIG(0x80)|ICANON(0x100)|IEXTEN(0x400)
			t0 = mem64[stack + frame.raw + 24]
			movi @t1, 0x598
			t1 = ~t1
			t0 &= t1
			mem64[stack + frame.raw + 24] = t0
			// Darwin c_cc at +32: VMIN=16 (+48) = 1, VTIME=17 (+49) = 0
			t0 = 1
			mem8[stack + frame.raw + 48] = t0
			t0 = 0
			mem8[stack + frame.raw + 49] = t0
			// ioctl(0, TIOCSETA=0x80487414, &raw)
			a0 = 0
			movi @a1, _TCSETS_REQ
			addr_stack @a2, frame.raw
			invoke osfs.ioctl
		.done:
		end
		ret
	end
else
align 16
term_raw_enter:
	do
		let r0 @ abi.ret0
		r0 = -1
		ret
	end
end

if_abi linux
align 16
term_raw_leave:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let t0 @ abi.t0, z @ abi.t1
		let orig_s @ abi.s0
		frame save abi.lr, abi.s0, align 16
			orig_s := a0
			// Discard any unread terminal replies / stray key events in kernel PTY input queue (TCIFLUSH = 0)
			a0 = 0
			movi @a1, _TCFLSH_REQ
			a2 = 0
			invoke osfs.ioctl
			// Restore cooked termios with TCSADRAIN (TCSETSW) so stdout reset sequences finish transmitting first
			a0 = 0
			movi @a1, _TCSETSW_REQ
			a2 := orig_s
			invoke osfs.ioctl
			addr @t0, _host_saved_active
			z = 0
			mem64[t0] = z
			addr @t0, _host_kitty_pushed
			mem64[t0] = z
		end
		ret
	end
else
align 16
term_raw_leave:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let t0 @ abi.t0, z @ abi.t1
		frame save abi.lr, align 16
			a2 := a0
			a0 = 0
			movi @a1, _TCSETSW_REQ
			invoke osfs.ioctl
			addr @t0, _host_saved_active
			z = 0
			mem64[t0] = z
			addr @t0, _host_kitty_pushed
			mem64[t0] = z
		end
		ret
	end
end

align 16
term_winsize:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let r0 @ abi.ret0, t0 @ abi.t0
		let cols_s @ abi.s0, rows_s @ abi.s1
		frame save abi.lr, abi.s0, abi.s1, locals(ws: u16[4]), align 16
			cols_s := a0
			rows_s := a1
			a0 = 1
			movi @a1, _TIOCGWINSZ
			addr_stack @a2, frame.ws
			invoke osfs.ioctl
			if r0 <s 0 then
				t0 = 80
				mem32[cols_s] = t0:32
				t0 = 24
				mem32[rows_s] = t0:32
			else
				t0 = mem16[stack + frame.ws + 0] // ws_row
				if t0 == 0 then
					t0 = 24
				end
				mem32[rows_s] = t0:32
				t0 = mem16[stack + frame.ws + 2] // ws_col
				if t0 == 0 then
					t0 = 80
				end
				mem32[cols_s] = t0:32
			end
		end
		ret
	end

align 16
_host_sigwinch_handler:
	do
		let ptr @ abi.t0, one @ abi.t1
		addr @ptr, _host_winch_flag
		one = 1
		mem64[ptr] = one
		ret
	end

align 16
_host_sigcont_handler:
	do
		let ptr @ abi.t0, one @ abi.t1
		one = 1
		addr @ptr, _host_cont_flag
		mem64[ptr] = one
		addr @ptr, _host_winch_flag
		mem64[ptr] = one
		ret
	end

if_arch x86
align 16
_host_sigreturn:
	mov eax, 15
	syscall
	ud2
end

if_abi linux
align 16
_host_emergency_restore:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let t0 @ abi.t0, z @ abi.t1
		frame save abi.lr, align 16
			addr @t0, _host_saved_active
			t0 = mem64[t0]
			if t0 ~= 0 then
				// Mark inactive immediately so re-entrant signals cannot loop or double-pop
				addr @t0, _host_saved_active
				z = 0
				mem64[t0] = z
				// Write full reset sequence (with or without Kitty pop)
				addr @t0, _host_kitty_pushed
				t0 = mem64[t0]
				if t0 ~= 0 then
					addr @t0, _host_kitty_pushed
					z = 0
					mem64[t0] = z
					a0 = 1
					addr @a1, _host_term_restore_kitty_seq
					movi @a2, _HOST_TERM_RESTORE_KITTY_LEN
					invoke osio.write
				else
					a0 = 1
					addr @a1, _host_term_restore_nokitty_seq
					movi @a2, _HOST_TERM_RESTORE_NOKITTY_LEN
					invoke osio.write
				end
				// Flush unread PTY input queue (TCIFLUSH) so escape replies never leak to parent shell
				a0 = 0
				movi @a1, _TCFLSH_REQ
				a2 = 0
				invoke osfs.ioctl
				// Restore saved cooked termios immediately (TCSETS / TCSANOW — non-blocking in signal context)
				a0 = 0
				movi @a1, _TCSETS_REQ
				addr @a2, _host_saved_tios
				invoke osfs.ioctl
			end
		end
		ret
	end
else
align 16
_host_emergency_restore:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let t0 @ abi.t0, z @ abi.t1
		frame save abi.lr, align 16
			addr @t0, _host_saved_active
			t0 = mem64[t0]
			if t0 ~= 0 then
				addr @t0, _host_saved_active
				z = 0
				mem64[t0] = z
				addr @t0, _host_kitty_pushed
				t0 = mem64[t0]
				if t0 ~= 0 then
					addr @t0, _host_kitty_pushed
					z = 0
					mem64[t0] = z
					a0 = 1
					addr @a1, _host_term_restore_kitty_seq
					movi @a2, _HOST_TERM_RESTORE_KITTY_LEN
					invoke osio.write
				else
					a0 = 1
					addr @a1, _host_term_restore_nokitty_seq
					movi @a2, _HOST_TERM_RESTORE_NOKITTY_LEN
					invoke osio.write
				end
				a0 = 0
				movi @a1, _TCSETS_REQ
				addr @a2, _host_saved_tios
				invoke osfs.ioctl
			end
		end
		ret
	end
end

align 16
_host_sigterm_handler:
	do
		let a0 @ abi.arg0
		let sig_s @ abi.s0
		frame save abi.lr, abi.s0, align 16
			sig_s := a0
			invoke _host_emergency_restore
			a0 = 128
			a0 += sig_s
			invoke osproc.exit
		end
	end

align 16
_host_sigcrash_handler:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1
		let r0 @ abi.ret0
		let sig_s @ abi.s0
		frame save abi.lr, abi.s0, align 16
			sig_s := a0
			invoke _host_emergency_restore
			// Re-raise with SIG_DFL (SA_RESETHAND already reset it) so authentic signal/core dump occurs
			invoke osproc.getpid
			a0 := r0
			a1 := sig_s
			invoke osproc.kill
			a0 = 128
			a0 += sig_s
			invoke osproc.exit
		end
	end

if_abi linux
align 16
_host_sigtstp_handler:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, a3 @ abi.arg3
		let r0 @ abi.ret0
		frame save abi.lr, locals(sa: u8[32]), align 16
			invoke _host_emergency_restore
			// Reset SIGTSTP (20) to SIG_DFL and re-raise so shell suspends cleanly with cooked terminal
			addr_stack @a0, frame.sa
			a1 = 32
			invoke mem_zero
			a0 = 20
			addr_stack @a1, frame.sa
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			invoke osproc.getpid
			a0 := r0
			a1 = 20
			invoke osproc.kill
		end
		ret
	end
else
align 16
_host_sigtstp_handler:
	do
		ret
	end
end

align 16
term_take_winch:
	do
		let ptr @ abi.t0, z @ abi.t1
		let r0 @ abi.ret0
		addr @ptr, _host_winch_flag
		r0 = mem64[ptr]
		if r0 ~= 0 then
			z = 0
			mem64[ptr] = z
		end
		ret
	end

align 16
term_take_cont:
	do
		let ptr @ abi.t0, z @ abi.t1
		let r0 @ abi.ret0
		addr @ptr, _host_cont_flag
		r0 = mem64[ptr]
		if r0 ~= 0 then
			z = 0
			mem64[ptr] = z
		end
		ret
	end

align 16
term_set_kitty_pushed:
	do
		let a0 @ abi.arg0, ptr @ abi.t0
		addr @ptr, _host_kitty_pushed
		mem64[ptr] = a0
		ret
	end

if_abi linux
align 16
term_clear_signals:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, a3 @ abi.arg3
		let t0 @ abi.t0
		frame save abi.lr, locals(sa: u8[32]), align 16
			addr @t0, _host_saved_active
			a0 = 0
			mem64[t0] = a0
			// Restore SIG_DFL for SIGHUP(1), SIGINT(2), SIGQUIT(3), SIGILL(4), SIGABRT(6),
			// SIGBUS(7), SIGFPE(8), SIGSEGV(11), SIGTERM(15), SIGCONT(18), SIGTSTP(20)
			addr_stack @a0, frame.sa
			a1 = 32
			invoke mem_zero
			a0 = 1
			addr_stack @a1, frame.sa
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			a0 = 2
			addr_stack @a1, frame.sa
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			a0 = 3
			addr_stack @a1, frame.sa
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			a0 = 4
			addr_stack @a1, frame.sa
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			a0 = 6
			addr_stack @a1, frame.sa
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			a0 = 7
			addr_stack @a1, frame.sa
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			a0 = 8
			addr_stack @a1, frame.sa
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			a0 = 11
			addr_stack @a1, frame.sa
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			a0 = 15
			addr_stack @a1, frame.sa
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			a0 = 18
			addr_stack @a1, frame.sa
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			a0 = 20
			addr_stack @a1, frame.sa
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
		end
		ret
	end

align 16
term_install_signals:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, a3 @ abi.arg3
		let t0 @ abi.t0, t1 @ abi.t1
		frame save abi.lr, locals(sa: u8[32]), align 16
			// Copy 72-byte orig_tios into static _host_saved_tios by value (never dangles!)
			a1 := a0
			addr @a0, _host_saved_tios
			a2 = 72
			invoke mem_copy
			addr @t0, _host_saved_active
			t1 = 1
			mem64[t0] = t1
			// Zero sa[0..32]
			addr_stack @a0, frame.sa
			a1 = 32
			invoke mem_zero
			// Build common flags/restorer
			addr_stack @a1, frame.sa
			t0 = 0
			t1 = 0
			if_arch x86
				mov @t0, sys.SA_RESTORER
				lea @t1, [rel _host_sigreturn]
			elseif_arch aarch64
				mov @t0, 0
				mov @t1, 0
			end
			mem64[a1 + 8] = t0
			mem64[a1 + 16] = t1
			// SIGWINCH (28)
			addr @t0, _host_sigwinch_handler
			mem64[a1 + 0] = t0
			a0 = 28
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			// SIGCONT (18)
			addr_stack @a1, frame.sa
			addr @t0, _host_sigcont_handler
			mem64[a1 + 0] = t0
			a0 = 18
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			// SIGTSTP (20) with SA_NODEFER | SA_RESETHAND so re-raising SIGTSTP stops immediately
			addr_stack @a1, frame.sa
			addr @t0, _host_sigtstp_handler
			mem64[a1 + 0] = t0
			t0 = mem64[a1 + 8]
			movi @t1, _SA_NODEFER | _SA_RESETHAND
			t0 |= t1
			mem64[a1 + 8] = t0
			a0 = 20
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			// Restore base flags (without SA_NODEFER/SA_RESETHAND) for termination signals
			addr_stack @a1, frame.sa
			t0 = 0
			if_arch x86
				mov @t0, sys.SA_RESTORER
			elseif_arch aarch64
				mov @t0, 0
			end
			mem64[a1 + 8] = t0
			// Termination signals: SIGHUP(1), SIGINT(2), SIGQUIT(3), SIGTERM(15)
			addr @t0, _host_sigterm_handler
			mem64[a1 + 0] = t0
			a0 = 1
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			addr_stack @a1, frame.sa
			a0 = 2
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			addr_stack @a1, frame.sa
			a0 = 3
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			addr_stack @a1, frame.sa
			a0 = 15
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			// Fatal crash signals with SA_NODEFER | SA_RESETHAND: SIGILL(4), SIGABRT(6), SIGBUS(7), SIGFPE(8), SIGSEGV(11)
			addr_stack @a1, frame.sa
			addr @t0, _host_sigcrash_handler
			mem64[a1 + 0] = t0
			t0 = mem64[a1 + 8]
			movi @t1, _SA_NODEFER | _SA_RESETHAND
			t0 |= t1
			mem64[a1 + 8] = t0
			a0 = 4
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			addr_stack @a1, frame.sa
			a0 = 6
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			addr_stack @a1, frame.sa
			a0 = 7
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			addr_stack @a1, frame.sa
			a0 = 8
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
			addr_stack @a1, frame.sa
			a0 = 11
			a2 = 0
			a3 = 8
			invoke osproc.rt_sigaction
		end
		ret
	end
else
align 16
term_clear_signals:
	do
		let ptr @ abi.t0, z @ abi.t1
		addr @ptr, _host_saved_active
		z = 0
		mem64[ptr] = z
		ret
	end

align 16
term_install_signals:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let t0 @ abi.t0, t1 @ abi.t1
		frame save abi.lr, align 16
			a1 := a0
			addr @a0, _host_saved_tios
			a2 = 72
			invoke mem_copy
			addr @t0, _host_saved_active
			t1 = 1
			mem64[t0] = t1
		end
		ret
	end
end

align 16
url_parse:
	do
		frame save abi.lr, align 16
			invoke url.parse
		end
		ret
	end

// Ed25519 signing: std/crypto/ed25519.asm takes a 40-byte C-layout SignParams record,
// so stage it in this frame and hand it to the constant-time signer.
align 16
ed25519_sign:
	do
		let sig_p @ abi.arg0, msg_p @ abi.arg1, mlen @ abi.arg2, seed_p @ abi.arg3, pub_p @ abi.arg4
		let a0 @ abi.arg0
		frame save abi.lr, locals(sp: ed25519.SignParams), align 16
			mem64[stack + frame.sp + ed25519.SignParams.sig] = sig_p
			mem64[stack + frame.sp + ed25519.SignParams.msg] = msg_p
			mem64[stack + frame.sp + ed25519.SignParams.msg_len] = mlen
			mem64[stack + frame.sp + ed25519.SignParams.seed] = seed_p
			mem64[stack + frame.sp + ed25519.SignParams.pub] = pub_p
			addr_stack @a0, frame.sp
			invoke ed25519.sign
		end
		ret
	end

align 16
aquajet_compress:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, a3 @ abi.arg3, a4 @ abi.arg4
		let t0 @ abi.t0
		frame save abi.lr, locals(p: caq.AquaJetParams, rep: u32[3]), align 16
			mem64[stack + frame.p + caq.AquaJetParams.src] = a0
			mem64[stack + frame.p + caq.AquaJetParams.src_len] = a1
			mem64[stack + frame.p + caq.AquaJetParams.dst] = a2
			mem64[stack + frame.p + caq.AquaJetParams.dst_cap] = a3
			mem64[stack + frame.p + caq.AquaJetParams.scratch] = a4
			movi @t0, AQUAJET_SCRATCH_SZ
			mem64[stack + frame.p + caq.AquaJetParams.scratch_len] = t0
			t0 = 0
			mem64[stack + frame.p + caq.AquaJetParams.hist_base] = t0
			mem64[stack + frame.p + caq.AquaJetParams.hist_pos] = t0
			t0 = 1
			mem32[stack + frame.rep + 0] = t0:32
			t0 = 4
			mem32[stack + frame.rep + 4] = t0:32
			t0 = 8
			mem32[stack + frame.rep + 8] = t0:32
			addr_stack @t0, frame.rep
			mem64[stack + frame.p + caq.AquaJetParams.rep_ptr] = t0
			addr_stack @a0, frame.p
			invoke caq.encode_quantum
		end
		ret
	end

align 16
aquajet_decompress:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, a3 @ abi.arg3
		let t0 @ abi.t0
		frame save abi.lr, locals(p: caq.AquaJetParams, rep: u32[3]), align 16
			mem64[stack + frame.p + caq.AquaJetParams.src] = a0
			mem64[stack + frame.p + caq.AquaJetParams.src_len] = a1
			mem64[stack + frame.p + caq.AquaJetParams.dst] = a2
			mem64[stack + frame.p + caq.AquaJetParams.dst_cap] = a3
			t0 = 0
			mem64[stack + frame.p + caq.AquaJetParams.scratch] = t0
			mem64[stack + frame.p + caq.AquaJetParams.scratch_len] = t0
			mem64[stack + frame.p + caq.AquaJetParams.hist_base] = t0
			mem64[stack + frame.p + caq.AquaJetParams.hist_pos] = t0
			t0 = 1
			mem32[stack + frame.rep + 0] = t0:32
			t0 = 4
			mem32[stack + frame.rep + 4] = t0:32
			t0 = 8
			mem32[stack + frame.rep + 8] = t0:32
			addr_stack @t0, frame.rep
			mem64[stack + frame.p + caq.AquaJetParams.rep_ptr] = t0
			addr_stack @a0, frame.p
			invoke caq.decode_quantum
		end
		ret
	end

// Full-duplex session channel, closed on exec by provider and tool children.
align 16
local_pair:
	if_abi linux
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, a3 @ abi.arg3
		a3 = a0
		a0 = 1 // AF_UNIX
		movi @a1, 0x80001 // SOCK_STREAM | SOCK_CLOEXEC
		a2 = 0
		if_arch x86
			mov r10, @a3
			sys_trap 53
		elseif_arch aarch64
			sys_trap 199
		end
		ret
	end
	else
	do
		let rv @ abi.ret0
		rv = -38
		ret
	end
	end

// Called only in a forked worker after installing private stdin/stdout. A
// blocking file read cannot observe socket hangup. Arm its parent-death signal
// before checking for a parent that exited between fork and prctl.
align 16
worker_isolate:
	if_abi linux
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, rv @ abi.ret0
		if a0 ~= 0 then
			a2 := a0 // preserved by prctl and getppid
			a0 = 1 // PR_SET_PDEATHSIG
			a1 = 9 // SIGKILL
			sys_trap sys.SYS_PRCTL
			sys_trap sys.SYS_GETPPID
			if rv ~= a2 then
				a0 = 1
				sys_trap sys.SYS_EXIT
			end
		end
		a0 = 3
		a1 = -1
		a2 = 0
		sys_trap 436 // close_range(3, UINT_MAX, 0), Linux 5.9+
		ret
	end
	else
	do
		let rv @ abi.ret0
		rv = -38
		ret
	end
	end

align 16
proc_wait:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, a3 @ abi.arg3
		let r0 @ abi.ret0, t0 @ abi.t0, t1 @ abi.t1
		let pid_s @ abi.s0, nh_s @ abi.s1
		frame save abi.lr, abi.s0, abi.s1, locals(status: i32), align 16
			pid_s := a0
			nh_s := a1
		.retry_wait:
			t0 = 0
			mem32[stack + frame.status] = t0:32
			a0 := pid_s
			addr_stack @a1, frame.status
			a2 = 0
			if nh_s ~= 0 then
				a2 = 1 // WNOHANG
			end
			a3 = 0
			invoke osproc.wait4
			t0 = -4
			if r0 == t0 then
				goto .retry_wait // retry on -EINTR
			end
			if r0 <s 0 then
				r0 = -1
				goto .done
			end
			if r0 == 0 then
				r0 = -2
				goto .done
			end
			t0 = mem32[stack + frame.status]
			t1 := t0
			t1 &= 127
			if t1 == 0 then
				// WIFEXITED: (status >> 8) & 0xff
				t0 >>= 8
				t0 &= 255
				r0 := t0
			else
				// WIFSIGNALED: -(sig) - 1000
				r0 = 0
				r0 -= t1
				r0 -= 1000
			end
		.done:
		end
		ret
	end

align 16
proc_pidfd_open:
	if_abi linux
	do
		let a0 @ abi.arg0, a1 @ abi.arg1
		a1 = 0
		sys_trap 434 // pidfd_open(pid, 0)
		ret
	end
	else
	do
		let rv @ abi.ret0
		rv = -38
		ret
	end
	end

align 16
poll_fds:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, a3 @ abi.arg3
		let r0 @ abi.ret0, t0 @ abi.t0, t1 @ abi.t1
		let fds_s @ abi.s0, cnt_s @ abi.s1, tmo_s @ abi.s2, out_s @ abi.s3, i_s @ abi.s4
		frame save abi.lr, abi.s0, abi.s1, abi.s2, abi.s3, abi.s4, locals(p: ospoll.Poller, evs: ospoll.PollEvent[16]), align 16
			fds_s := a0
			cnt_s := a1
			tmo_s := a2
			out_s := a3
			if cnt_s >u 16 then
				cnt_s = 16
			end
			i_s = 0
			while i_s <u cnt_s do
				t0 = 0
				mem32[out_s + i_s * 4] = t0:32
				i_s += 1
			end
			addr_stack @a0, frame.p
			invoke ospoll.open
			if r0 <s 0 then
				goto .done
			end
			i_s = 0
			while i_s <u cnt_s do
				t0 = mem64[fds_s + i_s * 8]
				if t0 >=s 0 then
					addr_stack @a0, frame.p
					a1 := t0
					a2 = POLL_READ
					a3 := i_s
					invoke ospoll.add
				end
				i_s += 1
			end
			addr_stack @a0, frame.p
			addr_stack @a1, frame.evs
			a2 = 16
			a3 := tmo_s
			invoke ospoll.wait
			cnt_s := r0
			if cnt_s >s 0 then
				i_s = 0
				while i_s <u cnt_s do
					addr_stack @t0, frame.evs
					t1 := i_s
					t1 <<= 4 // * sizeof(PollEvent) == 16
					t0 += t1
					t1 = mem64[t0 + ospoll.PollEvent.user_data]
					if t1 <u 16 then
						a0 = 1
						mem32[out_s + t1 * 4] = a0:32
					end
					i_s += 1
				end
			end
			addr_stack @a0, frame.p
			invoke ospoll.close
			r0 := cnt_s
		.done:
		end
		ret
	end

align 16
poll_fd_write:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2, a3 @ abi.arg3
		let r0 @ abi.ret0, rc @ abi.s0, fd_s @ abi.s1, tmo_s @ abi.s2
		frame save abi.lr, abi.s0, abi.s1, abi.s2, locals(p: ospoll.Poller, ev: ospoll.PollEvent), align 16
			fd_s := a0
			tmo_s := a1
			addr_stack @a0, frame.p
			invoke ospoll.open
			if r0 <s 0 then
				goto .done
			end
			addr_stack @a0, frame.p
			a1 := fd_s
			a2 = POLL_WRITE
			a3 = 0
			invoke ospoll.add
			if r0 <s 0 then
				rc := r0
				addr_stack @a0, frame.p
				invoke ospoll.close
				r0 := rc
				goto .done
			end
			addr_stack @a0, frame.p
			addr_stack @a1, frame.ev
			a2 = 1
			a3 := tmo_s
			invoke ospoll.wait
			rc := r0
			addr_stack @a0, frame.p
			invoke ospoll.close
			if rc >s 0 then
				r0 = 1
			elseif rc == 0 then
				r0 = 0
			else
				r0 := rc
			end
		.done:
		end
		ret
	end

align 16
proc_spawn_pg:
	do
		let a0 @ abi.arg0, a1 @ abi.arg1, a2 @ abi.arg2
		let r0 @ abi.ret0, t0 @ abi.t0, t1 @ abi.t1
		let args_s @ abi.s0, envp_s @ abi.s1, flags_s @ abi.s2, pid_s @ abi.s3
		frame save abi.lr, abi.s0, abi.s1, abi.s2, abi.s3, locals(pair: i32[2], in_r: i64, in_w: i64, out_r: i64, out_w: i64, err_r: i64, err_w: i64), align 16
			args_s := a0
			envp_s := a1
			flags_s = mem64[args_s + 32]
			t0 = -1
			mem64[stack + frame.in_r] = t0
			mem64[stack + frame.in_w] = t0
			mem64[stack + frame.out_r] = t0
			mem64[stack + frame.out_w] = t0
			mem64[stack + frame.err_r] = t0
			mem64[stack + frame.err_w] = t0

			// Pipe stdin (bit 0)
			t0 := flags_s
			t0 &= 1
			if t0 ~= 0 then
				addr_stack @a0, frame.pair
				invoke osproc.pipe_create
				if r0 <s 0 then
					pid_s := r0
					goto .err_close
				end
				t0 = mem32[stack + frame.pair + 0]
				t0 = sext32(t0)
				mem64[stack + frame.in_r] = t0
				t0 = mem32[stack + frame.pair + 4]
				t0 = sext32(t0)
				mem64[stack + frame.in_w] = t0
			end

			// Pipe stdout (bit 1)
			t0 := flags_s
			t0 &= 2
			if t0 ~= 0 then
				addr_stack @a0, frame.pair
				invoke osproc.pipe_create
				if r0 <s 0 then
					pid_s := r0
					goto .err_close
				end
				t0 = mem32[stack + frame.pair + 0]
				t0 = sext32(t0)
				mem64[stack + frame.out_r] = t0
				t0 = mem32[stack + frame.pair + 4]
				t0 = sext32(t0)
				mem64[stack + frame.out_w] = t0
			end

			// Pipe stderr (bit 2, unless merged via bit 3)
			t0 := flags_s
			t0 &= 8
			if t0 == 0 then
				t0 := flags_s
				t0 &= 4
				if t0 ~= 0 then
					addr_stack @a0, frame.pair
					invoke osproc.pipe_create
					if r0 <s 0 then
						pid_s := r0
						goto .err_close
					end
					t0 = mem32[stack + frame.pair + 0]
					t0 = sext32(t0)
					mem64[stack + frame.err_r] = t0
					t0 = mem32[stack + frame.pair + 4]
					t0 = sext32(t0)
					mem64[stack + frame.err_w] = t0
				end
			end

			invoke osproc.fork
			pid_s := r0
			if pid_s <s 0 then
				goto .err_close
			end

			if pid_s == 0 then
				// ---- Child ----
				t0 := flags_s
				t0 &= 128
				if t0 ~= 0 then
					invoke osproc.setsid
				end
				a0 = mem64[args_s + 24]
				if a0 ~= 0 then
					invoke osfs.chdir
					if r0 <s 0 then
						a0 = 127
						invoke osproc.exit
					end
				end
				// stdin
				t0 = mem64[stack + frame.in_r]
				if t0 >=s 0 then
					if t0 ~= 0 then
						a0 := t0
						a1 = 0
						invoke osproc.dup2
					end
					a0 = mem64[stack + frame.in_r]
					if a0 >s 2 then
						invoke osfs.close
					end
					a0 = mem64[stack + frame.in_w]
					if a0 >s 2 then
						invoke osfs.close
					end
				else
					t0 := flags_s
					t0 &= 16
					if t0 ~= 0 then
						addr @a0, _host_dev_null
						invoke osfs.open_ro
						if r0 >=s 0 then
							pid_s := r0 // save fd across dup2 (a0 overlaps r0 on aapcs64)
							if pid_s ~= 0 then
								a0 := pid_s
								a1 = 0
								invoke osproc.dup2
							end
							if pid_s >s 2 then
								a0 := pid_s
								invoke osfs.close
							end
						end
					end
				end
				// stdout
				t0 = mem64[stack + frame.out_w]
				if t0 >=s 0 then
					if t0 ~= 1 then
						a0 := t0
						a1 = 1
						invoke osproc.dup2
					end
					t0 := flags_s
					t0 &= 8
					if t0 ~= 0 then
						a0 = mem64[stack + frame.out_w]
						if a0 ~= 2 then
							a1 = 2
							invoke osproc.dup2
						end
					end
					a0 = mem64[stack + frame.out_r]
					if a0 >s 2 then
						invoke osfs.close
					end
					a0 = mem64[stack + frame.out_w]
					if a0 >s 2 then
						invoke osfs.close
					end
				end
				// stderr
				t0 = mem64[stack + frame.err_w]
				if t0 >=s 0 then
					if t0 ~= 2 then
						a0 := t0
						a1 = 2
						invoke osproc.dup2
					end
					a0 = mem64[stack + frame.err_r]
					if a0 >s 2 then
						invoke osfs.close
					end
					a0 = mem64[stack + frame.err_w]
					if a0 >s 2 then
						invoke osfs.close
					end
				end
				a0 = mem64[args_s + 0]
				a1 = mem64[args_s + 8]
				a2 = mem64[args_s + 16]
				if a2 == 0 then
					a2 := envp_s
				end
				invoke osproc.execve
				a0 = 127
				invoke osproc.exit
			end

			// ---- Parent ----
			t0 = mem64[stack + frame.in_r]
			if t0 >=s 0 then
				a0 := t0
				invoke osfs.close
			end
			t0 = mem64[stack + frame.out_w]
			if t0 >=s 0 then
				a0 := t0
				invoke osfs.close
			end
			t0 = mem64[stack + frame.err_w]
			if t0 >=s 0 then
				a0 := t0
				invoke osfs.close
			end
			t1 = mem64[args_s + 40]
			if t1 ~= 0 then
				t0 = mem64[stack + frame.in_w]
				mem64[t1 + 0] = t0
				t0 = mem64[stack + frame.out_r]
				mem64[t1 + 8] = t0
				t0 = mem64[stack + frame.err_r]
				mem64[t1 + 16] = t0
			end
			r0 := pid_s
			goto .done

		.err_close:
			t0 = mem64[stack + frame.in_r]
			if t0 >=s 0 then
				a0 := t0
				invoke osfs.close
			end
			t0 = mem64[stack + frame.in_w]
			if t0 >=s 0 then
				a0 := t0
				invoke osfs.close
			end
			t0 = mem64[stack + frame.out_r]
			if t0 >=s 0 then
				a0 := t0
				invoke osfs.close
			end
			t0 = mem64[stack + frame.out_w]
			if t0 >=s 0 then
				a0 := t0
				invoke osfs.close
			end
			t0 = mem64[stack + frame.err_r]
			if t0 >=s 0 then
				a0 := t0
				invoke osfs.close
			end
			t0 = mem64[stack + frame.err_w]
			if t0 >=s 0 then
				a0 := t0
				invoke osfs.close
			end
			r0 := pid_s
		.done:
		end
		ret
	end
end
