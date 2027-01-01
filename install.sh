#!/usr/bin/env bash
# Dialocal installer — clone (if needed) and set up the phone AI stack.
#
# One-liner:
#   curl -fsSL https://raw.githubusercontent.com/razajahangir/dialocal/main/install.sh | bash
# Or host the same file at https://dialocal.razajahangir.dev/install.sh (see docs/WEB_INSTALL.md).
#
# From a checkout: ./install.sh
# Inspect this file before piping it to bash.
# Env: DIALOCAL_DIR DIALOCAL_REPO DIALOCAL_BRANCH DIALOCAL_PULL DIALOCAL_YES
# Non-interactive: -y or DIALOCAL_YES=1  (curl … | bash -s -- -y)
#
# Repo: https://github.com/razajahangir/dialocal

set -euo pipefail

REPO="${DIALOCAL_REPO:-https://github.com/razajahangir/dialocal.git}"
BRANCH="${DIALOCAL_BRANCH:-main}"
DEFAULT_DIR="${DIALOCAL_DIR:-$HOME/dialocal}"

COMPOSE=(docker compose)
RAG_DB_VOLUME="dialocal_rag-db-data"
PG_IMAGE="pgvector/pgvector:pg17"

YES="${DIALOCAL_YES:-0}"
DO_RECONFIGURE=0
DO_DOCTOR_ONLY=0
RESET_RAG_DB=0
FROM_LOCAL_CHECKOUT=0
FRESH_ENV=0
ROOT=""

# Accumulated post-setup issues (plain English + fix). Printed at the end.
BLOCKERS=()
PREFLIGHT_NOTES=()

add_blocker() {
  BLOCKERS+=("$1")
}

add_preflight() {
  PREFLIGHT_NOTES+=("$1")
}

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]
       curl -fsSL https://raw.githubusercontent.com/razajahangir/dialocal/main/install.sh | bash -s -- [options]

  (default)          Clone (if needed), then full install / safe re-run
  --reconfigure      Change the LLM model only
  --doctor           Health check only
  --reset-rag-db     Drop the rag-db-data volume during install (keeps model caches)
  -y, --yes          Non-interactive defaults where safe
  -h, --help         Show this help

Env:
  DIALOCAL_DIR       Install path when curling (default: ~/dialocal)
  DIALOCAL_REPO      Git URL (default: https://github.com/razajahangir/dialocal.git)
  DIALOCAL_BRANCH    Branch (default: main)
  DIALOCAL_PULL=0    Skip git pull on an existing remote checkout
  DIALOCAL_YES=1     Same as -y
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --reconfigure) DO_RECONFIGURE=1 ;;
    --doctor) DO_DOCTOR_ONLY=1 ;;
    --reset-rag-db) RESET_RAG_DB=1 ;;
    -y|--yes) YES=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
  shift
done

# ---------- helpers ----------

say() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '    WARNING: %s\n' "$*" >&2; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "Need '$1' on PATH. Install it and re-run."
}

# Prompts must use /dev/tty so `curl | bash` still works (stdin is the script).
have_tty() {
  { true < /dev/tty; } 2>/dev/null
}

ask() {
  # ask "prompt" ["default"] → prints answer
  local prompt="$1" default="${2:-}" answer=""
  if [ "$YES" -eq 1 ] && [ -n "$default" ]; then
    printf '%s' "$default"
    return
  fi
  if ! have_tty; then
    [ -n "$default" ] || die "Need a TTY to ask: $prompt (or pass -y / set a default)."
    printf '%s' "$default"
    return
  fi
  if [ -n "$default" ]; then
    printf '%s [%s]: ' "$prompt" "$default" > /dev/tty
  else
    printf '%s: ' "$prompt" > /dev/tty
  fi
  IFS= read -r answer < /dev/tty || true
  if [ -z "$answer" ]; then
    answer="$default"
  fi
  printf '%s' "$answer"
}

ask_yn() {
  local q="$1" def="${2:-default_n}" ans
  if [ "$YES" -eq 1 ]; then
    [ "$def" = default_y ] && return 0 || return 1
  fi
  if [ "$def" = default_y ]; then
    ans="$(ask "    $q [Y/n]" "Y")"
    case "$ans" in [Yy]|[Yy][Ee][Ss]) return 0 ;; *) return 1 ;; esac
  else
    ans="$(ask "    $q [y/N]" "N")"
    case "$ans" in [Yy]|[Yy][Ee][Ss]) return 0 ;; *) return 1 ;; esac
  fi
}

is_repo_root() {
  local d="$1"
  [ -f "$d/docker-compose.yml" ] \
    && [ -d "$d/voice-service" ] \
    && [ -d "$d/asterisk" ] \
    && [ -f "$d/scripts/setup-env.sh" ] \
    && [ -f "$d/scripts/doctor.sh" ]
}

env_get() {
  local key="$1" line
  [ -f .env ] || { printf ''; return 0; }
  line="$(grep -E "^${key}=" .env | tail -n1 || true)"
  printf '%s' "${line#*=}" | sed 's/[[:space:]]*#.*//;s/^[[:space:]]*//;s/[[:space:]]*$//'
}

env_set() {
  local key="$1" value="$2"
  python3 - "$key" "$value" <<'PY'
from pathlib import Path
import sys
key, value = sys.argv[1], sys.argv[2]
path = Path(".env")
lines = path.read_text().splitlines() if path.exists() else []
prefix = key + "="
out, found = [], False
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
PY
}

run_explained() {
  local why="$1"
  shift
  info "$why"
  info "Running: $*"
  # With `curl | bash`, stdin is this script. `docker compose run` would read the
  # rest of it and the install would stop silently, so give commands an empty stdin.
  if [ -t 0 ]; then
    "$@"
  else
    "$@" < /dev/null
  fi
}

volume_exists() {
  docker volume inspect "$1" >/dev/null 2>&1
}

lan_candidates() {
  hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^(192\.168\.|10\.)' || true
}

detect_lan_ip() {
  local -a ips=()
  local ip
  while IFS= read -r ip; do
    [ -n "$ip" ] && ips+=("$ip")
  done < <(lan_candidates)

  if [ "${#ips[@]}" -eq 0 ]; then
    warn "Could not auto-detect a 192.168.* or 10.* LAN address."
    if [ "$YES" -eq 1 ]; then
      die "HOST_LAN_IP is empty and -y was set. Set HOST_LAN_IP in .env and re-run."
    fi
    ip="$(ask "    Enter this machine's LAN IP (Zoiper will dial this)")"
    [ -n "${ip:-}" ] || die "HOST_LAN_IP is required."
    printf '%s' "$ip"
    return
  fi

  if [ "${#ips[@]}" -eq 1 ]; then
    printf '%s' "${ips[0]}"
    return
  fi

  # stdout is the answer saved in .env, so the menu goes to stderr.
  info "Several LAN addresses found:" >&2
  local i=1
  for ip in "${ips[@]}"; do
    info "  $i) $ip" >&2
    i=$((i + 1))
  done
  if [ "$YES" -eq 1 ]; then
    info "Using the first one (${ips[0]}) because -y was set." >&2
    printf '%s' "${ips[0]}"
    return
  fi
  local choice
  choice="$(ask "    Which IP should phones use? [1-${#ips[@]}]" "1")"
  case "$choice" in
    ''|*[!0-9]*) die "Invalid choice." ;;
  esac
  if [ "$choice" -lt 1 ] || [ "$choice" -gt "${#ips[@]}" ]; then
    die "Invalid choice."
  fi
  printf '%s' "${ips[$((choice - 1))]}"
}

cidr_from_ip() {
  local ip="$1"
  printf '%s' "$ip" | awk -F. '{printf "%s.%s.%s.0/24", $1, $2, $3}'
}

ensure_rag_db_password() {
  local existing
  existing="$(env_get RAG_DB_PASSWORD)"
  if [ -n "$existing" ]; then
    info "RAG_DB_PASSWORD already set — leaving it alone (re-runs never rotate secrets)."
    return 0
  fi

  local new_pass
  new_pass="$(python3 -c 'import secrets; print(secrets.token_hex(18))')"

  if volume_exists "$RAG_DB_VOLUME"; then
    say "Found an existing knowledge-base database volume ($RAG_DB_VOLUME)"
    info "Postgres only learns its password the first time that volume is created."
    info "A new password in .env would not match the old volume (auth would fail)."

    local action=""
    if [ "$RESET_RAG_DB" -eq 1 ]; then
      action=reset
    elif [ "$YES" -eq 1 ]; then
      action=keep
      info "-y set: keeping the volume and updating its password to match .env."
    else
      info "Choose:"
      info "  (k)eep  — keep your documents; set the DB password to a new value in-place"
      info "  (r)eset — delete only this DB volume (model downloads stay); start empty"
      local ans
      ans="$(ask "    keep or reset? [k/r]" "k")"
      case "${ans:-}" in
        [Kk]|[Kk][Ee][Ee][Pp]) action=keep ;;
        [Rr]|[Rr][Ee][Ss][Ee][Tt]) action=reset ;;
        *) die "Expected k or r." ;;
      esac
    fi

    if [ "$action" = reset ]; then
      info "Removing volume $RAG_DB_VOLUME only (models/llm-cuda-cache/rag-models untouched)."
      "${COMPOSE[@]}" stop rag-service rag-db 2>/dev/null || true
      "${COMPOSE[@]}" rm -f rag-service rag-db 2>/dev/null || true
      docker volume rm "$RAG_DB_VOLUME"
      env_set RAG_DB_PASSWORD "$new_pass"
      info "Generated a new RAG_DB_PASSWORD for a clean database."
      return 0
    fi

    env_set RAG_DB_PASSWORD "$new_pass"
    alter_rag_db_password "$new_pass"
    info "Kept existing documents; database password now matches .env."
    return 0
  fi

  env_set RAG_DB_PASSWORD "$new_pass"
  info "Generated RAG_DB_PASSWORD (new database volume)."
}

alter_rag_db_password() {
  local new_pass="$1"
  local running=0
  if "${COMPOSE[@]}" ps --status running --services 2>/dev/null | grep -qx rag-db; then
    running=1
  fi

  info "Updating the Postgres password inside the existing volume (local socket, no old password needed)..."
  if [ "$running" -eq 1 ]; then
    "${COMPOSE[@]}" exec -T rag-db \
      psql -U rag -d rag -v ON_ERROR_STOP=1 \
      -c "ALTER USER rag WITH PASSWORD '${new_pass}';" < /dev/null >/dev/null
    return 0
  fi

  local cid
  cid="$(docker run -d --rm \
    -v "${RAG_DB_VOLUME}:/var/lib/postgresql/data" \
    "$PG_IMAGE")"
  cleanup_tmp() { docker rm -f "$cid" >/dev/null 2>&1 || true; }
  trap cleanup_tmp EXIT

  local i
  for i in $(seq 1 40); do
    if docker exec "$cid" pg_isready -U rag -d rag >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
  docker exec "$cid" pg_isready -U rag -d rag >/dev/null \
    || die "Temporary Postgres did not become ready; cannot alter password. Try --reset-rag-db."
  docker exec "$cid" \
    psql -U rag -d rag -v ON_ERROR_STOP=1 \
    -c "ALTER USER rag WITH PASSWORD '${new_pass}';" >/dev/null
  docker stop "$cid" >/dev/null
  trap - EXIT
}

ufw_status_line() {
  sudo -n ufw status 2>/dev/null | head -n1 || sudo ufw status 2>/dev/null | head -n1 || true
}

ufw_is_active() {
  case "$(ufw_status_line)" in
    *"Status: active"*) return 0 ;;
    *) return 1 ;;
  esac
}

ufw_has_sip_rule() {
  local sip_port="$1"
  sudo ufw status 2>/dev/null | grep -q "${sip_port}/udp"
}

ufw_has_rtp_rule() {
  local rtp_start="$1" rtp_end="$2"
  sudo ufw status 2>/dev/null | grep -E -q "${rtp_start}:${rtp_end}/udp|${rtp_start}:${rtp_end} "
}

# Check firewall / ports up front so the user knows before a long download.
preflight_network() {
  local lan_ip sip_port rtp_start rtp_end subnet
  lan_ip="$(env_get HOST_LAN_IP)"
  sip_port="$(env_get SIP_PORT)"
  rtp_start="$(env_get RTP_START)"
  rtp_end="$(env_get RTP_END)"
  sip_port="${sip_port:-5060}"
  rtp_start="${rtp_start:-10000}"
  rtp_end="${rtp_end:-10099}"
  subnet="$(cidr_from_ip "$lan_ip")"

  say "Preflight: firewall and SIP/RTP ports"
  info "Softphones need UDP ${sip_port} (SIP) and UDP ${rtp_start}-${rtp_end} (call audio) open from ${subnet}."

  # Port already in use (something other than our stack)?
  if command -v ss >/dev/null 2>&1; then
    if ss -uln 2>/dev/null | grep -qE ":${sip_port}\\b"; then
      info "UDP ${sip_port} is already bound on this machine (fine if Asterisk from a previous Dialocal run is up)."
    fi
  fi

  if ! command -v ufw >/dev/null 2>&1; then
    info "UFW is not installed. If you use another firewall, open those UDP ports for ${subnet} before testing a call."
    add_preflight "No UFW — confirm your firewall allows UDP ${sip_port} and ${rtp_start}-${rtp_end} from ${subnet}."
    return 0
  fi

  local status
  status="$(ufw_status_line)"
  if [ -z "$status" ]; then
    warn "Could not read UFW status (need sudo). Call audio often fails silently when RTP is blocked."
    add_preflight "UFW status unknown (sudo). After install, run the two 'ufw allow' commands printed at the end if calls have no audio."
    add_blocker "Firewall: could not verify UFW. If Zoiper registers but you hear nothing, open UDP ${sip_port} and ${rtp_start}-${rtp_end} for ${subnet}:
  sudo ufw allow from ${subnet} to any port ${sip_port} proto udp
  sudo ufw allow from ${subnet} to any port ${rtp_start}:${rtp_end} proto udp"
    return 0
  fi

  if ! ufw_is_active; then
    info "UFW is installed but not active — nothing to open right now."
    return 0
  fi

  info "UFW is active."
  local need_sip=0 need_rtp=0
  if ufw_has_sip_rule "$sip_port"; then
    info "SIP UDP ${sip_port}: rule present."
  else
    warn "SIP UDP ${sip_port}: no matching UFW allow rule — phones may fail to register."
    need_sip=1
  fi
  if ufw_has_rtp_rule "$rtp_start" "$rtp_end"; then
    info "RTP UDP ${rtp_start}-${rtp_end}: rule present."
  else
    warn "RTP UDP ${rtp_start}-${rtp_end}: no matching UFW allow rule — calls often register with NO AUDIO."
    need_rtp=1
  fi

  if [ "$need_sip" -eq 0 ] && [ "$need_rtp" -eq 0 ]; then
    return 0
  fi

  add_preflight "UFW was blocking (or missing rules for) SIP/RTP before install."
  if [ "$YES" -eq 1 ] || ask_yn "Open the missing UFW rules for ${subnet} now?" default_y; then
    configure_ufw
  else
    warn "Leaving UFW unchanged. Softphone tests will likely fail until you open the ports."
    add_blocker "Firewall: UFW is active but SIP/RTP rules were not added. Fix:
  sudo ufw allow from ${subnet} to any port ${sip_port} proto udp comment 'dialocal-sip'
  sudo ufw allow from ${subnet} to any port ${rtp_start}:${rtp_end} proto udp comment 'dialocal-rtp'"
  fi
}

configure_ufw() {
  local lan_ip sip_port rtp_start rtp_end subnet
  lan_ip="$(env_get HOST_LAN_IP)"
  sip_port="$(env_get SIP_PORT)"
  rtp_start="$(env_get RTP_START)"
  rtp_end="$(env_get RTP_END)"
  sip_port="${sip_port:-5060}"
  rtp_start="${rtp_start:-10000}"
  rtp_end="${rtp_end:-10099}"

  if ! command -v ufw >/dev/null 2>&1; then
    info "UFW not installed — skipping firewall rules."
    return 0
  fi
  if ! ufw_is_active; then
    info "UFW is not active — no rules added."
    return 0
  fi

  subnet="$(cidr_from_ip "$lan_ip")"
  info "Opening SIP and RTP UDP for ${subnet}."
  if ! ufw_has_sip_rule "$sip_port"; then
    sudo ufw allow from "$subnet" to any port "$sip_port" proto udp comment 'dialocal-sip' || \
      warn "Could not add SIP rule."
  else
    info "SIP UDP ${sip_port} already has a UFW rule."
  fi
  if ! ufw_has_rtp_rule "$rtp_start" "$rtp_end"; then
    sudo ufw allow from "$subnet" to any port "${rtp_start}:${rtp_end}" proto udp comment 'dialocal-rtp' || \
      warn "Could not add RTP rule. Without it, calls often register but have no audio."
  else
    info "RTP UDP ${rtp_start}-${rtp_end} already has a UFW rule."
  fi
}

# ---------- GPU + model choice ----------

detect_gpu() {
  # Sets GPU_NAME, GPU_VRAM_MIB (0 if unknown), GPU_DOCKER_OK (0/1), GPU_SMI_FAILED (0/1)
  GPU_NAME=""
  GPU_SMI_FAILED=0
  GPU_VRAM_MIB=0
  GPU_DOCKER_OK=0

  if ! command -v nvidia-smi >/dev/null 2>&1; then
    return 0
  fi
  local line
  # When the driver is broken, nvidia-smi prints its error on stdout. Only trust output on success.
  if line="$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>/dev/null)"; then
    line="${line%%$'\n'*}"
  else
    line=""
    GPU_SMI_FAILED=1
  fi
  if [ -n "$line" ]; then
    GPU_NAME="$(printf '%s' "$line" | awk -F',' '{gsub(/^ +| +$/,"",$1); print $1}')"
    GPU_VRAM_MIB="$(printf '%s' "$line" | awk -F',' '{gsub(/^ +| +$/,"",$2); print int($2)}')"
  fi

  if docker info 2>/dev/null | grep -qiE 'Runtimes:.*nvidia|nvidia.com/gpu'; then
    GPU_DOCKER_OK=1
  fi
}

apply_model_choice() {
  local key="$1"
  case "$key" in
    4b)
      env_set LLM_MODEL_REPO "unsloth/Qwen3-4B-GGUF"
      env_set LLM_MODEL_FILE "Qwen3-4B-Q4_K_M.gguf"
      env_set LLM_MODEL_NAME "qwen3-4b"
      ;;
    1_7b)
      env_set LLM_MODEL_REPO "unsloth/Qwen3-1.7B-GGUF"
      env_set LLM_MODEL_FILE "Qwen3-1.7B-Q4_K_M.gguf"
      env_set LLM_MODEL_NAME "qwen3-1.7b"
      ;;
    *) die "Unknown model key: $key" ;;
  esac
}

recommend_model_key() {
  # Prints 4b or 1_7b
  if [ "${GPU_VRAM_MIB:-0}" -le 0 ]; then
    printf '1_7b'
    return
  fi
  if [ "$GPU_VRAM_MIB" -lt 3500 ]; then
    printf '1_7b'
    return
  fi
  # 4 GB GTX 1650 and up: 4B is the tested phone model (~3.1 GB VRAM).
  printf '4b'
}

choose_llm_model() {
  detect_gpu

  say "Choose the on-device AI model"
  if [ -n "$GPU_NAME" ]; then
    info "Detected GPU: ${GPU_NAME} (${GPU_VRAM_MIB} MiB VRAM)"
  elif [ "$GPU_SMI_FAILED" -eq 1 ]; then
    warn "nvidia-smi is installed but failed, so the GPU and its memory could not be read."
    add_blocker "GPU: nvidia-smi failed. The NVIDIA driver is not working, so the LLM container cannot use the GPU.
  Check: nvidia-smi
  Fix: if you updated the driver, restart this machine. Then pick the model again: ./install.sh --reconfigure"
  else
    warn "No NVIDIA GPU detected via nvidia-smi."
    add_blocker "GPU: nvidia-smi not available. The LLM container needs an NVIDIA GPU + drivers.
  Fix: install NVIDIA drivers, then: nvidia-smi"
  fi
  if [ -n "$GPU_NAME" ] && [ "$GPU_DOCKER_OK" -ne 1 ]; then
    warn "Docker does not list an NVIDIA runtime. The llm service will fail to start."
    add_blocker "GPU: NVIDIA Container Toolkit not visible to Docker.
  Fix: install nvidia-container-toolkit, then: sudo systemctl restart docker
  Check: docker info | grep -i nvidia"
  elif [ "$GPU_DOCKER_OK" -eq 1 ]; then
    info "Docker can see the NVIDIA runtime — good."
  fi

  local current_file recommended force="${CHOOSE_MODEL_FORCE:-0}"
  current_file="$(env_get LLM_MODEL_FILE)"
  # A new .env only holds the template's model, not a choice the user made.
  [ "$FRESH_ENV" -eq 1 ] && current_file=""
  recommended="$(recommend_model_key)"

  info "Options (Q4 GGUF, English phone assistant):"
  info "  1) Qwen3-4B  — ~2.5 GB download, ~3.1 GB VRAM. Recommended default for ~4 GB GPUs."
  info "  2) Qwen3-1.7B — ~1.1 GB download, ~1.7 GB VRAM. Faster / fits tighter cards; weaker answers."
  info "  3) Keep whatever is already in .env (${current_file:-none yet})"
  info "  4) Custom Hugging Face repo + filename (advanced)"

  local rec_label="4B"
  [ "$recommended" = "1_7b" ] && rec_label="1.7B"
  if [ "$GPU_VRAM_MIB" -gt 0 ] && [ "$GPU_VRAM_MIB" -lt 3500 ]; then
    info "Recommendation for your ${GPU_VRAM_MIB} MiB card: option 2 (1.7B) — 4B usually needs ~3.1 GB free."
  elif [ "$GPU_VRAM_MIB" -ge 3500 ]; then
    info "Recommendation for your hardware: option 1 (4B) — validated on a GTX 1650 4 GB."
  elif [ "$GPU_SMI_FAILED" -eq 1 ]; then
    info "GPU memory is unknown, so option 2 (1.7B) is the safe choice for now. Once nvidia-smi works, run ./install.sh --reconfigure to choose again."
  else
    info "Recommendation without a detected GPU: option 2 (1.7B), but Dialocal still expects NVIDIA for llama.cpp CUDA."
  fi

  # Normal re-run with -y: never rotate an existing model choice.
  if [ "$force" -ne 1 ] && [ -n "$current_file" ] && [ "$YES" -eq 1 ]; then
    info "-y set: keeping existing LLM_MODEL_FILE=${current_file}"
    return 0
  fi

  local default_choice="1"
  [ "$recommended" = "1_7b" ] && default_choice="2"
  if [ "$force" -ne 1 ] && [ -n "$current_file" ] && [ "$YES" -ne 1 ]; then
    default_choice="3"
    info "Existing .env already points at ${current_file}."
  fi

  if [ "$YES" -eq 1 ]; then
    info "-y set: selecting recommended ${rec_label}"
    apply_model_choice "$recommended"
    return 0
  fi

  local choice
  choice="$(ask "    Which model? [1/2/3/4]" "$default_choice")"
  case "$choice" in
    1)
      apply_model_choice 4b
      if [ "$GPU_VRAM_MIB" -gt 0 ] && [ "$GPU_VRAM_MIB" -lt 3500 ]; then
        warn "Your GPU reports ${GPU_VRAM_MIB} MiB — 4B may fail to load. If llm stays unhealthy, re-run: ./install.sh --reconfigure and pick 1.7B."
        add_blocker "Model: 4B may be tight for ${GPU_VRAM_MIB} MiB VRAM. If llm is unhealthy:
  cd ${ROOT:-.} && ./install.sh --reconfigure   # pick Qwen3-1.7B"
      fi
      ;;
    2) apply_model_choice 1_7b ;;
    3)
      if [ -z "$current_file" ]; then
        warn "Nothing in .env yet — applying recommended ${rec_label}."
        apply_model_choice "$recommended"
      else
        info "Keeping LLM_MODEL_FILE=${current_file}"
      fi
      ;;
    4)
      local nrepo nfile nname
      nrepo="$(ask "    LLM_MODEL_REPO (Hugging Face)" "$(env_get LLM_MODEL_REPO)")"
      nfile="$(ask "    LLM_MODEL_FILE (gguf name)" "$(env_get LLM_MODEL_FILE)")"
      nname="$(ask "    LLM_MODEL_NAME (alias)" "$(env_get LLM_MODEL_NAME)")"
      [ -n "$nrepo" ] && env_set LLM_MODEL_REPO "$nrepo"
      [ -n "$nfile" ] && env_set LLM_MODEL_FILE "$nfile"
      [ -n "$nname" ] && env_set LLM_MODEL_NAME "$nname"
      info "Custom model set. Download size depends on the file you chose."
      ;;
    *)
      die "Expected 1, 2, 3, or 4."
      ;;
  esac

  info "Using $(env_get LLM_MODEL_FILE) from $(env_get LLM_MODEL_REPO)"
}

wait_healthy() {
  local timeout="${1:-300}"
  local start now elapsed
  start="$(date +%s)"
  info "Waiting up to ${timeout}s for containers to become healthy (LLM warm-up can take a few minutes the first time)..."
  while true; do
    if scripts/doctor.sh --quiet; then
      return 0
    fi
    now="$(date +%s)"
    elapsed=$((now - start))
    if [ "$elapsed" -ge "$timeout" ]; then
      return 1
    fi
    sleep 5
  done
}

print_phone_hint() {
  local lan sip_user sip_pass sip_port exten
  lan="$(env_get HOST_LAN_IP)"
  sip_user="$(env_get SIP_USER)"
  sip_pass="$(env_get SIP_PASSWORD)"
  sip_port="$(env_get SIP_PORT)"
  exten="$(env_get ASSISTANT_EXTEN)"
  sip_user="${sip_user:-1001}"
  sip_port="${sip_port:-5060}"
  exten="${exten:-600}"
  cat <<EOF

Phone check (Zoiper / Linphone):
  Server:    ${lan}
  Port:      ${sip_port}
  User:      ${sip_user}
  Password:  SIP_PASSWORD in .env (installer never rotates it on re-run)
  Transport: UDP   Codecs: PCMU or PCMA   STUN/ICE/SRTP: off

  Then dial ${exten} to confirm you hear the assistant.
EOF
  if [ -n "$sip_pass" ]; then
    info "SIP_PASSWORD is set (${#sip_pass} characters). Open .env if you need to copy it into Zoiper."
  fi
}

collect_post_setup_blockers() {
  local http_port rag_port voice_json lan sip_port rtp_start rtp_end subnet
  http_port="$(env_get HTTP_PORT)"
  rag_port="$(env_get RAG_PORT)"
  http_port="${http_port:-8080}"
  rag_port="${rag_port:-8090}"
  lan="$(env_get HOST_LAN_IP)"
  sip_port="$(env_get SIP_PORT)"
  rtp_start="$(env_get RTP_START)"
  rtp_end="$(env_get RTP_END)"
  sip_port="${sip_port:-5060}"
  rtp_start="${rtp_start:-10000}"
  rtp_end="${rtp_end:-10099}"
  subnet="$(cidr_from_ip "$lan")"

  # Container health
  local svc state health line
  for svc in llm rag-db voice-service rag-service asterisk; do
    line="$(docker compose ps --format '{{.Service}} {{.State}} {{.Health}}' 2>/dev/null | awk -v s="$svc" '$1==s {print; exit}')"
    if [ -z "$line" ]; then
      add_blocker "Service '${svc}' is not running.
  Fix: cd ${ROOT} && docker compose up -d && docker compose logs --tail=80 ${svc}"
      continue
    fi
    state="$(printf '%s' "$line" | awk '{print $2}')"
    health="$(printf '%s' "$line" | awk '{print $3}')"
    if [ "$state" != "running" ]; then
      add_blocker "Service '${svc}' state=${state}.
  Fix: cd ${ROOT} && docker compose logs --tail=100 ${svc}
  Then: docker compose up -d ${svc}"
      continue
    fi
    if [ "$svc" = llm ] || [ "$svc" = rag-db ]; then
      if [ "$health" != "healthy" ]; then
        if [ "$svc" = llm ]; then
          add_blocker "LLM is not healthy yet (health=${health:-none}). Common causes: GPU/toolkit missing, model file missing, VRAM too small.
  Fix: docker compose logs --tail=100 llm
  GPU check: nvidia-smi && docker info | grep -i nvidia
  Smaller model: ./install.sh --reconfigure   # pick Qwen3-1.7B
  Re-download: docker compose --profile setup run --rm llm-download && docker compose up -d llm"
        else
          add_blocker "rag-db is not healthy (health=${health:-none}) — often a wrong RAG_DB_PASSWORD vs an old volume.
  Fix: docker compose logs --tail=50 rag-db
  Or reset only the DB volume: ./install.sh --reset-rag-db"
        fi
      fi
    fi
  done

  voice_json="$(curl -fsS -m 5 "http://127.0.0.1:${http_port}/health" 2>/dev/null || true)"
  if ! printf '%s' "$voice_json" | grep -q '"status"[[:space:]]*:[[:space:]]*"ok"'; then
    add_blocker "voice-service /health is not ok on 127.0.0.1:${http_port}.
  Fix: docker compose logs --tail=100 voice-service
  Wait for first-time Whisper/Kokoro download, then: docker compose restart voice-service"
  else
    if printf '%s' "$voice_json" | grep -q '"llm_ok"[[:space:]]*:[[:space:]]*false'; then
      add_blocker "voice-service reports llm_ok=false — the phone path cannot reach the model.
  Fix: docker compose ps llm; docker compose logs --tail=80 llm; docker compose restart llm voice-service"
    fi
    if printf '%s' "$voice_json" | grep -q '"rag_ok"[[:space:]]*:[[:space:]]*false'; then
      local rag_url coll
      rag_url="$(env_get RAG_URL)"
      coll="$(env_get RAG_COLLECTION)"
      coll="${coll:-docs}"
      if [ -z "$rag_url" ]; then
        info "rag_ok=false is expected when RAG_URL is empty (knowledge base off)."
      else
        add_blocker "voice-service reports rag_ok=false — collection '${coll}' is missing or unreachable (answers will not use your documents).
  Fix: curl -s http://127.0.0.1:${rag_port}/health/ready
  Create/upload into RAG_COLLECTION=${coll}; see README Knowledge base.
  Or turn RAG off: set RAG_URL= in .env and docker compose up -d voice-service"
      fi
    fi
  fi

  if ! curl -fsS -m 5 "http://127.0.0.1:${rag_port}/health/ready" >/dev/null 2>&1; then
    add_blocker "rag-service /health/ready failed on 127.0.0.1:${rag_port}.
  Fix: docker compose logs --tail=80 rag-service rag-db
  Prefetch models: docker compose --profile setup run --rm rag-prefetch && docker compose up -d rag-service"
  fi

  # Firewall still wrong after configure attempt?
  if command -v ufw >/dev/null 2>&1 && ufw_is_active; then
    if ! ufw_has_sip_rule "$sip_port" || ! ufw_has_rtp_rule "$rtp_start" "$rtp_end"; then
      add_blocker "UFW is active but SIP/RTP allow rules are still missing — expect register-ok / no-audio.
  Fix:
  sudo ufw allow from ${subnet} to any port ${sip_port} proto udp comment 'dialocal-sip'
  sudo ufw allow from ${subnet} to any port ${rtp_start}:${rtp_end} proto udp comment 'dialocal-rtp'"
    fi
  fi

  if [ -z "$(env_get HOST_LAN_IP)" ]; then
    add_blocker "HOST_LAN_IP is empty — Asterisk cannot bind for SIP.
  Fix: put your LAN IP in .env (hostname -I), then: docker compose up -d asterisk"
  fi
}

print_blockers_report() {
  say "Setup notes"
  if [ "${#PREFLIGHT_NOTES[@]}" -gt 0 ]; then
    info "Earlier warnings:"
    local n
    for n in "${PREFLIGHT_NOTES[@]}"; do
      info "  - $n"
    done
  fi

  if [ "${#BLOCKERS[@]}" -eq 0 ]; then
    info "No blockers detected. Next step: register Zoiper and dial the assistant extension."
    return 0
  fi

  warn "Found ${#BLOCKERS[@]} item(s) that can block a working phone call:"
  local i=1 b
  for b in "${BLOCKERS[@]}"; do
    printf '\n  %d) %s\n' "$i" "$b"
    i=$((i + 1))
  done
  printf '\n'
  info "Re-check after fixes: cd ${ROOT} && ./install.sh --doctor"
}

do_reconfigure() {
  say "Reconfigure LLM model (does not reset Zoiper password or wipe the knowledge base)"
  [ -f .env ] || die ".env missing — run the installer once first."

  CHOOSE_MODEL_FORCE=1
  choose_llm_model
  CHOOSE_MODEL_FORCE=0

  say "Building voice-service image if needed (llm-download reuses it)"
  run_explained \
    "These images are built on your machine, not downloaded from a registry." \
    "${COMPOSE[@]}" build voice-service

  say "Downloading the LLM weights if this file is not already in the models volume"
  run_explained \
    "One-time download into the shared models volume; skips if the file is already there." \
    "${COMPOSE[@]}" --profile setup run --rm llm-download

  say "Restarting the LLM container so it loads the new file"
  run_explained \
    "Restart only the model server; phone stack and knowledge base stay up." \
    "${COMPOSE[@]}" up -d llm

  info "Waiting for the model to load and warm up..."
  local i
  for i in $(seq 1 60); do
    if "${COMPOSE[@]}" ps llm 2>/dev/null | grep -qi healthy; then
      info "llm is healthy."
      BLOCKERS=()
      collect_post_setup_blockers
      print_blockers_report
      scripts/doctor.sh || true
      return 0
    fi
    sleep 5
  done
  warn "llm did not report healthy in time — check: docker compose logs llm"
  BLOCKERS=()
  collect_post_setup_blockers
  print_blockers_report
  exit 1
}

# ---------- bootstrap: resolve checkout (curl|bash vs ./install.sh) ----------

ensure_checkout() {
  local src="${BASH_SOURCE[0]:-}"
  local here=""

  # Running the file from a real path (./install.sh). Piped `curl | bash` has no
  # on-disk script next to docker-compose.yml, so this stays false and we clone.
  if [ -n "$src" ] && [ -f "$src" ]; then
    here="$(cd "$(dirname "$src")" && pwd)"
    if is_repo_root "$here"; then
      ROOT="$here"
      FROM_LOCAL_CHECKOUT=1
      return 0
    fi
  fi

  # Already sitting in a checkout (cd dialocal && bash install.sh from elsewhere)
  if is_repo_root "$(pwd)"; then
    ROOT="$(pwd)"
    FROM_LOCAL_CHECKOUT=1
    return 0
  fi

  ROOT="$DEFAULT_DIR"
  need_cmd git

  if [ -d "$ROOT/.git" ] && is_repo_root "$ROOT"; then
    info "Using existing checkout at ${ROOT}"
    if [ "${DIALOCAL_PULL:-1}" != "0" ]; then
      git -C "$ROOT" fetch --quiet origin "$BRANCH" || true
      git -C "$ROOT" checkout --quiet "$BRANCH"
      git -C "$ROOT" pull --ff-only --quiet origin "$BRANCH" \
        || info "Could not fast-forward; leaving the working tree as-is."
    fi
    return 0
  fi

  if [ -e "$ROOT" ]; then
    die "$ROOT exists and is not a Dialocal checkout. Set DIALOCAL_DIR to another path."
  fi

  say "Downloading Dialocal"
  info "Cloning ${REPO} (${BRANCH}) into ${ROOT}"
  git clone --branch "$BRANCH" --depth 1 "$REPO" "$ROOT"
}

# ---------- main ----------

say "Dialocal"
info "Your phone line, answered by AI that stays on this machine."
info "Inspect: https://github.com/razajahangir/dialocal/blob/main/install.sh"

need_cmd docker
need_cmd python3
need_cmd curl
docker compose version >/dev/null 2>&1 || die "Need Docker Compose v2 (docker compose)."
if ! docker info >/dev/null 2>&1; then
  die "Docker is installed but not running, or this user cannot talk to the daemon."
fi
if ! command -v nvidia-smi >/dev/null 2>&1; then
  warn "nvidia-smi not found. Dialocal expects an NVIDIA GPU + Container Toolkit for the LLM."
fi

ensure_checkout
cd "$ROOT"
info "Checkout: ${ROOT}"

if [ "$DO_DOCTOR_ONLY" -eq 1 ]; then
  exec "$ROOT/scripts/doctor.sh"
fi

if [ "$DO_RECONFIGURE" -eq 1 ]; then
  do_reconfigure
  exit 0
fi

# ---------- full install ----------

say "Install"
info "Re-runs keep existing .env secrets and model volumes unless you pass --reset-rag-db."
if [ "$FROM_LOCAL_CHECKOUT" -eq 1 ]; then
  info "Running from a local checkout (no clone)."
fi

if [ ! -f .env ]; then
  say "Creating .env from the example template"
  run_explained \
    "Copying defaults; we will fill empty secrets and your LAN IP next." \
    cp .env.example .env
  FRESH_ENV=1
else
  info ".env already present — existing values will not be overwritten."
fi

say "LAN address for SIP (softphones dial this IP)"
if [ -n "$(env_get HOST_LAN_IP)" ]; then
  info "HOST_LAN_IP already set to $(env_get HOST_LAN_IP) — leaving it alone."
else
  detected="$(detect_lan_ip)"
  env_set HOST_LAN_IP "$detected"
  info "Wrote HOST_LAN_IP=$detected"
fi

# Ask which model before the long download; recommend from VRAM.
choose_llm_model

say "Filling empty secrets (SIP password, RAG API key)"
run_explained \
  "Only empty values are filled, so a second run will not change your Zoiper password." \
  "$ROOT/scripts/setup-env.sh" --skip-rag-db

say "Database password for the knowledge base"
ensure_rag_db_password

# Tell the user about firewall blocks *before* spending time on builds/downloads.
preflight_network

say "Building local images (voice-service + asterisk)"
run_explained \
  "These images are not on Docker Hub/GHCR — compose must build them here, or 'up' fails with a confusing 'access denied / repository does not exist'." \
  "${COMPOSE[@]}" build voice-service asterisk

say "Pulling published images (LLM runtime, RagFerret, Postgres)"
info "Downloading the pre-built images Dialocal does publish; skips layers you already have."
info "Running: docker compose pull llm rag-service rag-db"
if ! "${COMPOSE[@]}" pull llm rag-service rag-db; then
  warn "Pull of some images failed; compose will retry when services start."
fi

MODEL_FILE="$(env_get LLM_MODEL_FILE)"
say "Downloading the AI model ($(basename "${MODEL_FILE:-model}")) — one-time only"
run_explained \
  "Saves the LLM into the 'models' Docker volume. If that file is already there, this exits immediately." \
  "${COMPOSE[@]}" --profile setup run --rm llm-download

say "Downloading knowledge-base embedding models — one-time only"
run_explained \
  "Fetches the embedding (and reranker) models into the 'rag-models' volume so rag-service never downloads at runtime." \
  "${COMPOSE[@]}" --profile setup run --rm rag-prefetch

say "Starting Dialocal"
run_explained \
  "Brings the phone stack up in the background. First boot also loads Whisper/Kokoro into the models volume." \
  "${COMPOSE[@]}" up -d

INSTALL_OK=1
say "Checking that everything is up"
if wait_healthy 360; then
  "$ROOT/scripts/doctor.sh" --no-phone-hint || true
else
  INSTALL_OK=0
  warn "Timed out waiting for healthy services. Showing doctor output and recent logs:"
  "$ROOT/scripts/doctor.sh" --no-phone-hint || true
  "${COMPOSE[@]}" ps || true
fi

collect_post_setup_blockers
print_blockers_report
print_phone_hint

say "Done"
info "Checkout: ${ROOT}"
info "Later: cd ${ROOT} && ./install.sh --doctor"
info "Later: cd ${ROOT} && ./install.sh --reconfigure"
info "One-liner again: curl -fsSL https://raw.githubusercontent.com/razajahangir/dialocal/main/install.sh | bash"

if [ "$INSTALL_OK" -ne 1 ] || [ "${#BLOCKERS[@]}" -gt 0 ]; then
  # Still exit 0 if stack is up but has soft blockers (empty RAG); exit 1 only on hard health timeout.
  if [ "$INSTALL_OK" -ne 1 ]; then
    exit 1
  fi
fi
