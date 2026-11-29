"""The sender's portable SHA-256 must match hashlib.

A sender page opened from the receiver over the LAN is not a secure context,
so crypto.subtle is missing there and this fallback hashes every file.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "src" / "interfaces" / "browser_sender" / "app.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def test_portable_sha256_matches_hashlib_at_block_boundaries():
    sizes = [0, 1, 55, 56, 63, 64, 65, 119, 120, 1000, 70000]
    script = """
const src = require('fs').readFileSync(process.argv[1], 'utf8');
const fn = new Function(src.slice(src.indexOf('  const SHA256_K'), src.indexOf('  // ── DOM'))
  + '; return sha256Portable;')();
const out = JSON.parse(process.argv[2]).map((n) => {
  const bytes = new Uint8Array(n);
  for (let i = 0; i < n; i++) bytes[i] = (i * 131 + 7) & 255;
  return Buffer.from(fn(bytes)).toString('hex');
});
console.log(JSON.stringify(out));
"""
    result = subprocess.run(
        ["node", "-e", script, str(APP_JS), json.dumps(sizes)],
        capture_output=True, text=True, check=True, timeout=60,
    )
    expected = [
        hashlib.sha256(bytes((i * 131 + 7) & 255 for i in range(n))).hexdigest() for n in sizes
    ]
    assert json.loads(result.stdout) == expected
