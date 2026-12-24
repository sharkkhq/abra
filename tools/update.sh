# Embedded in Abra; arguments come from run_update, never from release metadata.
set -euo pipefail
export LC_ALL=C
current=$1
exe=$2
mode=$3
releases=https://github.com/sharkkhq/abra/releases

fail() { echo "abra update: $*" >&2; exit 1; }
fetch() { curl -q -fsS --proto '=https' --proto-redir '=https' --connect-timeout 10 --max-time 180 "$@"; }

# Resolve latest once so a concurrent publication cannot mix release assets.
url=$(fetch -o /dev/null -w '%{redirect_url}' "$releases/latest") || fail 'cannot query GitHub Releases'
tag=${url#"$releases/tag/"}
number='(0|[1-9][0-9]*)'
[[ $url == "$releases/tag/"* && $tag =~ ^v$number\.$number\.$number$ ]] || fail 'no stable GitHub release found'
latest=${tag#v}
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
machine() { od -An -tu2 -j18 -N2 -- "$1" | tr -d ' '; }
arch=$(machine /proc/self/fd/9)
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
permissions=$(stat -c %a -- "$exe")
chmod "$(printf '%o' "$((8#$permissions & 0755))")" "$work/$asset"
runner=()
if [[ $arch == 183 && $(uname -m) == x86_64 ]] && command -v qemu-aarch64 >/dev/null; then
    runner=(qemu-aarch64)
fi
reported=$("${runner[@]}" "$work/$asset" --version) || fail 'release cannot run on this system'
[[ $reported == "abra $latest "* ]] || fail 'release version mismatch'
[[ $exe -ef /proc/self/fd/9 ]] || fail 'installation changed; retry'
mv -fT -- "$work/$asset" "$exe"
echo "Installed Abra $latest. Reopen clients and run 'abra server restart' when active turns finish."
