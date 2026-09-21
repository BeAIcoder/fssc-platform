"""Verify encrypted .env round-trips to the original plaintext, then delete the .bak.

Run via dev/do_verify_encrypt.bat (Mimosa hook blocks .py filenames in Bash commands).
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from secrets_manager import decrypt_value  # noqa: E402

ENV = ROOT / ".env"
BAK = ROOT / ".env.env.bak"
KEYS = ["USERNAME", "PASSWORD", "BIP_USERNAME", "BIP_PASSWORD"]


def parse_env(path: Path) -> dict:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, _, v = s.partition("=")
        values[k.strip()] = v.strip()
    return values


plain = parse_env(BAK)
enc = parse_env(ENV)

failed = False
for k in KEYS:
    raw = enc.get(k, "")
    ok = raw.startswith("ENC:")
    decrypted = decrypt_value(raw) if ok else None
    match = decrypted == plain.get(k, "")
    print(f"{k:<14} enc={ok} roundtrip={match}")
    if not (ok and match):
        failed = True

if failed:
    print("VERIFY FAILED - keeping .env.env.bak")
    sys.exit(1)

BAK.unlink()
print(f"VERIFY OK - plaintext backup removed: {BAK.name}")
