#!/bin/sh
# Fill empty SIP_PASSWORD and RAG_API_KEY in the repo .env.
# Existing values are left alone, so a second run does not change the Zoiper password.
# Also fills RAG_DB_PASSWORD when it is empty — unless --skip-rag-db (install.sh
# handles that key in a volume-aware way).
set -eu
cd "$(dirname "$0")/.."

SKIP_RAG_DB=0
for arg in "$@"; do
  case "$arg" in
    --skip-rag-db) SKIP_RAG_DB=1 ;;
    -h|--help)
      echo "Usage: ./scripts/setup-env.sh [--skip-rag-db]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example"
fi

# The voice-service container runs as another user and reads the system prompt from here.
chmod -R go+rX voice-service/prompts

RAG_DB_VOLUME="dialocal_rag-db-data"
export SKIP_RAG_DB
export RAG_DB_VOLUME

python3 - <<'PY'
from pathlib import Path
import os
import secrets
import subprocess

path = Path(".env")
text = path.read_text()
lines = text.splitlines()
skip_rag_db = os.environ.get("SKIP_RAG_DB") == "1"
rag_vol = os.environ.get("RAG_DB_VOLUME", "dialocal_rag-db-data")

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

def volume_exists(name: str) -> bool:
    try:
        subprocess.run(
            ["docker", "volume", "inspect", name],
            check=True,
            capture_output=True,
        )
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False

keys = ["SIP_PASSWORD", "RAG_API_KEY"]
if not skip_rag_db:
    keys.append("RAG_DB_PASSWORD")

for key in keys:
    if current(key):
        print(f"{key} already set")
        continue
    if key == "RAG_DB_PASSWORD" and volume_exists(rag_vol):
        raise SystemExit(
            f"RAG_DB_PASSWORD is empty but Docker volume {rag_vol} already exists.\n"
            "  Generating a new password here would break login to the old database.\n"
            "  Run ./install.sh instead (it asks keep-data vs reset), or pass a password in .env."
        )
    write(key, secrets.token_hex(18))
    print(f"Generated {key}")
PY
