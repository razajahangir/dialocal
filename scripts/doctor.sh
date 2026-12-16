#!/usr/bin/env bash
# Dialocal health check — containers, voice /health, RAG ready.
# Usage: ./scripts/doctor.sh [--quiet] [--no-phone-hint]
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

QUIET=0
PHONE_HINT=1
while [ $# -gt 0 ]; do
  case "$1" in
    --quiet) QUIET=1 ;;
    --no-phone-hint) PHONE_HINT=0 ;;
    -h|--help)
      echo "Usage: ./scripts/doctor.sh [--quiet] [--no-phone-hint]"
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
  shift
done

info() { [ "$QUIET" -eq 1 ] || printf '    %s\n' "$*"; }
ok() { [ "$QUIET" -eq 1 ] || printf '  OK  %s\n' "$*"; }
bad() { [ "$QUIET" -eq 1 ] || printf '  FAIL %s\n' "$*" >&2; }

env_get() {
  local key="$1" line
  [ -f .env ] || { printf ''; return 0; }
  line="$(grep -E "^${key}=" .env | tail -n1 || true)"
  printf '%s' "${line#*=}" | sed 's/[[:space:]]*#.*//;s/^[[:space:]]*//;s/[[:space:]]*$//'
}

FAILS=0

check_service() {
  local svc="$1"
  local require_healthy="${2:-0}"
  local line state health
  line="$(docker compose ps --format '{{.Service}} {{.State}} {{.Health}}' 2>/dev/null | awk -v s="$svc" '$1==s {print; exit}')"
  if [ -z "$line" ]; then
    bad "$svc — not found (is the stack started?)"
    FAILS=$((FAILS + 1))
    return
  fi
  state="$(printf '%s' "$line" | awk '{print $2}')"
  health="$(printf '%s' "$line" | awk '{print $3}')"
  if [ "$state" != "running" ]; then
    bad "$svc — state=$state (expected running)"
    FAILS=$((FAILS + 1))
    return
  fi
  if [ "$require_healthy" -eq 1 ]; then
    if [ "$health" != "healthy" ]; then
      bad "$svc — health=${health:-none} (expected healthy)"
      FAILS=$((FAILS + 1))
      return
    fi
    ok "$svc — running (healthy)"
    return
  fi
  if [ -n "$health" ] && [ "$health" != "healthy" ] && [ "$health" != "none" ]; then
    # Health column present but not healthy yet
    if [ "$health" = "starting" ] || [ "$health" = "unhealthy" ]; then
      bad "$svc — health=$health"
      FAILS=$((FAILS + 1))
      return
    fi
  fi
  ok "$svc — running${health:+ ($health)}"
}

[ "$QUIET" -eq 1 ] || printf '\n==> Dialocal doctor\n'

check_service rag-db 1
check_service rag-service 0
check_service llm 1
check_service voice-service 0
check_service asterisk 0

http_port="$(env_get HTTP_PORT)"
http_port="${http_port:-8080}"
voice_json="$(curl -fsS -m 5 "http://127.0.0.1:${http_port}/health" 2>/dev/null || true)"
if printf '%s' "$voice_json" | grep -q '"status"[[:space:]]*:[[:space:]]*"ok"'; then
  ok "voice-service /health — ok"
  [ "$QUIET" -eq 1 ] || info "$voice_json"
else
  bad "voice-service /health on 127.0.0.1:${http_port} — not ok (${voice_json:-no response})"
  FAILS=$((FAILS + 1))
fi

rag_port="$(env_get RAG_PORT)"
rag_port="${rag_port:-8090}"
rag_json="$(curl -fsS -m 5 "http://127.0.0.1:${rag_port}/health/ready" 2>/dev/null || true)"
if printf '%s' "$rag_json" | grep -q '"status"[[:space:]]*:[[:space:]]*"ok"'; then
  ok "rag-service /health/ready — reachable"
else
  bad "rag-service /health/ready on 127.0.0.1:${rag_port} — not ok (${rag_json:-no response})"
  FAILS=$((FAILS + 1))
fi

collection="$(env_get RAG_COLLECTION)"
collection="${collection:-docs}"
rag_url="$(env_get RAG_URL)"
if [ -z "$rag_url" ]; then
  info "RAG_URL is empty — knowledge base is intentionally off for calls."
else
  info "Configured RAG_COLLECTION=${collection} — create that collection and upload your documents (see README)."
fi

if [ "$FAILS" -gt 0 ]; then
  [ "$QUIET" -eq 1 ] || {
    printf '\n%d check(s) failed. Try:\n' "$FAILS"
    printf '  docker compose ps\n'
    printf '  docker compose logs --tail=80 voice-service rag-service llm asterisk\n'
  }
  exit 1
fi

if [ "$QUIET" -eq 0 ] && [ "$PHONE_HINT" -eq 1 ]; then
  lan="$(env_get HOST_LAN_IP)"
  user="$(env_get SIP_USER)"
  exten="$(env_get ASSISTANT_EXTEN)"
  user="${user:-1001}"
  exten="${exten:-600}"
  cat <<EOF

All automated checks passed.
Call ${exten} from Zoiper now to confirm audio (UDP, server ${lan:-HOST_LAN_IP}, user ${user}, password = SIP_PASSWORD in .env).
EOF
fi

exit 0
