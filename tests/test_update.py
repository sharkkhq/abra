"""Exercise the installed CLI against an offline GitHub Releases fixture."""
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


version = Path('VERSION').read_text().strip()
source = Path(sys.argv[-1]).resolve()
with tempfile.TemporaryDirectory(prefix='abra update ') as tmp:
    root = Path(tmp)
    exe = root / 'installed abra'
    link = root / 'abra'
    link.symlink_to(exe)
    asset = root / source.name
    shutil.copyfile(source, asset)
    # Simulate the previous installation without rebuilding the entire project.
    previous = '0.0.0'
    old = source.read_bytes().replace(version.encode() + b'\0', previous.encode().ljust(len(version) + 1, b'\0'))
    exe.write_bytes(old)
    exe.chmod(0o700)
    curl = root / 'curl'
    curl.write_text('''#!/bin/bash
set -eu
while [[ $1 != -o ]]; do shift; done
output=$2
base=https://github.com/sharkkhq/abra/releases
case ${!#} in
    "$base/latest") echo "$base/tag/$TAG" ;;
    "$base/download/$TAG/SHA256SUMS") cp "$HOME/SHA256SUMS" "$output" ;;
    "$base/download/$TAG/$ASSET") cp "$HOME/$ASSET" "$output" ;;
    *) exit 22 ;;
esac
''')
    curl.chmod(0o755)

    def run(*args, tag='v' + version, status=0):
        env = dict(os.environ, HOME=tmp, PATH=tmp + ':' + os.environ['PATH'], TAG=tag, ASSET=asset.name)
        p = subprocess.run([*sys.argv[1:-1], link, *args], env=env, capture_output=True, text=True, timeout=15)
        assert p.returncode == status, (args, p.stdout, p.stderr)
        assert not list(root.glob('.abra-update.*'))
        return p.stdout + p.stderr

    assert run('--version').startswith('abra ' + previous + ' ')
    run('update', '--bad', status=2)
    assert version in run('update', '--check')
    run('update', tag='v1.2.3-rc.1', status=1)
    with exe.open('rb') as active:
        fcntl.flock(active, fcntl.LOCK_EX)
        assert 'cannot lock' in run('update', status=1)
    manifest = root / 'SHA256SUMS'
    assert 'cannot download checksums' in run('update', status=1)
    other = 'abra_a64' if asset.name == 'abra_x64' else 'abra_x64'
    other_entry = '0' * 64 + '  ' + other + '\n'
    manifest.write_text(other_entry)
    assert 'invalid checksum manifest' in run('update', status=1)
    manifest.write_text('0' * 64 + '  ' + asset.name + '\n')
    assert 'checksum mismatch' in run('update', status=1)
    assert exe.read_bytes() == old
    entry = hashlib.sha256(asset.read_bytes()).hexdigest() + '  ' + asset.name + '\n'
    manifest.write_text(entry * 2)
    assert 'invalid checksum manifest' in run('update', status=1)
    manifest.write_text(other_entry + entry)
    if asset.name == 'abra_x64':
        env = dict(os.environ, HOME=tmp, PATH=tmp + ':' + os.environ['PATH'], TAG='v' + version, ASSET=asset.name)
        installer = Path('install.sh').read_bytes()
        installed = root / '.local/bin/abra'
        subprocess.run(['bash'], input=installer, env=env, check=True, capture_output=True)
        assert installed.read_bytes() == asset.read_bytes() and os.access(installed, os.X_OK)
        installed.write_bytes(b'existing')
        retry = subprocess.run(['bash'], input=installer, env=env, capture_output=True)
        assert retry.returncode == 1 and installed.read_bytes() == b'existing'
        assert not list(installed.parent.glob('.abra-update.*'))

    future = f'v{int(version.split(".")[0]) + 1}.0.0'
    assert 'version mismatch' in run('update', tag=future, status=1)
    assert exe.read_bytes() == old
    run('update')
    assert link.is_symlink() and exe.read_bytes() == asset.read_bytes()
    assert exe.stat().st_mode & 0o777 == 0o700
    manifest.unlink()
    assert 'up to date' in run('update')
    assert 'up to date' in run('update', tag='v0.0.0')
