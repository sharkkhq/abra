#!/usr/bin/env bash
set -euo pipefail
export LC_ALL=C
action=install
releases=https://github.com/sharkkhq/abra/releases

fail() { echo "abra $action: $*" >&2; exit 1; }
fetch() { curl -q -fsS --proto '=https' --proto-redir '=https' --connect-timeout 10 --max-time 180 "$@"; }

machine() { od -An -tu2 -j18 -N2 -- "$1" | tr -d ' '; }

# Parse the full installer before running it when piped into Bash.
main() {
    if (( $# == 0 )); then
        exe=${HOME:?}/.local/bin/abra
        [[ ! -e $exe && ! -L $exe ]] || fail "$exe already exists; use 'abra update' instead"
        case $(uname -sm) in
            'Linux x86_64') arch=62 ;;
            'Linux aarch64'|'Linux arm64') arch=183 ;;
            *) fail 'requires Linux x86-64 or ARM64' ;;
        esac
        perms=755
    elif (( $# == 3 )); then
        # The embedded updater receives the current version, path, mode and open fd 9.
        action=update
        current=$1
        exe=$2
        mode=$3
    else
        fail 'expected no arguments'
    fi

    # Resolve latest once so a concurrent publication cannot mix release assets.
    url=$(fetch -o /dev/null -w '%{redirect_url}' "$releases/latest") || fail 'cannot query GitHub Releases'
    tag=${url#"$releases/tag/"}
    number='(0|[1-9][0-9]*)'
    [[ $url == "$releases/tag/"* && $tag =~ ^v$number\.$number\.$number$ ]] || fail 'no stable GitHub release found'
    latest=${tag#v}
    if [[ $action == update ]]; then
        newest=$(printf '%s\n' "$current" "$latest" | sort -V | tail -1)
        if [[ $newest == "$current" ]]; then
            echo "Abra $current is up to date (latest stable: $latest)."
            exit 0
        fi
        echo "Abra $current -> $latest"
        if [[ $mode == --check ]]; then
            echo 'Run abra update to install.'
            exit 0
        fi

        flock -n 9 || fail 'cannot lock executable for update'
        [[ $exe -ef /proc/self/fd/9 ]] || fail 'installation changed; retry'
        [[ -O $exe && -f $exe && ! -L $exe ]] || fail 'install a user-owned copy of Abra before updating'

        # Select by the running ELF, including when launched under user-mode QEMU.
        arch=$(machine /proc/self/fd/9)
        permissions=$(stat -c %a -- "$exe")
        perms=$(printf '%o' "$((8#$permissions & 0755))")
    else
        mkdir -p -- "${exe%/*}"
    fi
    case $arch in
        62) asset=abra_x64 ;;
        183) asset=abra_a64 ;;
        *) fail 'unsupported executable architecture' ;;
    esac
    work=$(mktemp -d -- "${exe%/*}/.abra-update.XXXXXXXXXX") || fail 'install directory is not writable'
    trap 'rm -f -- "$work/SHA256SUMS" "$work/$asset"; rmdir -- "$work"' EXIT
    trap 'exit 1' HUP INT TERM
    base=$releases/download/$tag
    fetch -L -o "$work/SHA256SUMS" "$base/SHA256SUMS" || fail "cannot download checksums for $tag"
    expected=$(awk -v name="$asset" 'NF == 2 && $2 == name {print $1}' "$work/SHA256SUMS")
    [[ $expected =~ ^[0-9a-f]{64}$ ]] || fail "invalid checksum manifest for $asset"
    fetch -L -o "$work/$asset" "$base/$asset" || fail "cannot download $asset for $tag"
    actual=$(sha256sum < "$work/$asset")
    [[ ${actual%% *} == "$expected" ]] || fail "checksum mismatch for $asset"
    [[ $(machine "$work/$asset") == "$arch" ]] || fail 'release architecture mismatch'
    chmod "$perms" "$work/$asset"
    runner=()
    if [[ $arch == 183 && $(uname -m) == x86_64 ]] && command -v qemu-aarch64 >/dev/null; then
        runner=(qemu-aarch64)
    fi
    reported=$("${runner[@]}" "$work/$asset" --version) || fail 'release cannot run on this system'
    [[ $reported == "abra $latest "* ]] || fail 'release version mismatch'
    if [[ $action == update ]]; then
        [[ $exe -ef /proc/self/fd/9 ]] || fail 'installation changed; retry'
        mv -fT -- "$work/$asset" "$exe"
        echo "Installed Abra $latest. Reopen clients and run 'abra server restart' when active turns finish."
    else
        ln -T -- "$work/$asset" "$exe"
        echo "Installed Abra $latest at $exe"
        if [[ :$PATH: != *":${exe%/*}:"* ]]; then
            echo 'Add to your shell profile: export PATH="$HOME/.local/bin:$PATH"'
        fi
    fi
}

main "$@"
