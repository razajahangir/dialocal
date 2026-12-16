#!/bin/sh
# Fill an empty SIP_PASSWORD and RAG_API_KEY in the repo .env.
# Existing values are left alone, so a second run does not change the Zoiper password.
# Also fills RAG_DB_PASSWORD when it is empty (Compose requires it).
set -eu
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example"
fi

python3 - <<'PY'
from pathlib import Path
import secrets

path = Path(".env")
text = path.read_text()
lines = text.splitlines()

def current(key: str) -> str | None:
    prefix = key + "="
    for line in lines:
        if line.startswith(prefix):
            return line[len(prefix):].strip()
    return None

def write(key: str, value: str) -> None:
    prefix = key + "="
    found = False
    out = []
    for line in lines:
        if line.startswith(prefix):
            out.append(prefix + value)
            found = True
        else:
            out.append(line)
    if not found:
        if out and out[-1] != "":
            out.append("")
        out.append(prefix + value)
    path.write_text("\n".join(out) + "\n")
    lines[:] = out

for key in ("SIP_PASSWORD", "RAG_API_KEY", "RAG_DB_PASSWORD"):
    if current(key):
        print(f"{key} already set")
        continue
    write(key, secrets.token_hex(18))
    print(f"Generated {key}")
PY
