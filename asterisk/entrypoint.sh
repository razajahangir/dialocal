#!/bin/sh
# Render Asterisk config from templates using environment variables, then run Asterisk in the foreground.
set -eu

: "${SIP_USER:?SIP_USER must be set}"
: "${SIP_PASSWORD:?SIP_PASSWORD must be set (see .env.example)}"
: "${HOST_LAN_IP:?HOST_LAN_IP must be set}"

if [ "${#SIP_PASSWORD}" -lt 12 ]; then
  echo "SIP_PASSWORD must be at least 12 characters" >&2
  exit 1
fi

export SIP_PORT="${SIP_PORT:-5060}"
export RTP_START="${RTP_START:-10000}"
export RTP_END="${RTP_END:-10099}"
export ASSISTANT_EXTEN="${ASSISTANT_EXTEN:-600}"
export ECHO_TEST_EXTEN="${ECHO_TEST_EXTEN:-601}"
export AUDIOSOCKET_ADDR="${AUDIOSOCKET_ADDR:-127.0.0.1:9092}"

# SIP is accepted only from this subnet. Unset means the /24 that contains HOST_LAN_IP,
# which is the usual home LAN Zoiper sits on.
if [ -z "${SIP_ALLOW_CIDR:-}" ]; then
  case "$HOST_LAN_IP" in
    *.*.*.*) SIP_ALLOW_CIDR="$(printf '%s' "$HOST_LAN_IP" | cut -d. -f1-3).0/24" ;;
    *) echo "SIP_ALLOW_CIDR must be set when HOST_LAN_IP is not an IPv4 address" >&2; exit 1 ;;
  esac
fi
case "$SIP_ALLOW_CIDR" in
  *.*.*.*/*) ;;
  *) echo "SIP_ALLOW_CIDR must look like 192.168.1.0/24" >&2; exit 1 ;;
esac
export SIP_ALLOW_CIDR

# Only substitute our variables, so Asterisk's own ${...} dialplan variables are left alone.
VARS='${SIP_USER} ${SIP_PASSWORD} ${HOST_LAN_IP} ${SIP_PORT} ${RTP_START} ${RTP_END} ${ASSISTANT_EXTEN} ${ECHO_TEST_EXTEN} ${AUDIOSOCKET_ADDR} ${SIP_ALLOW_CIDR}'

for src in /etc/asterisk/templates/*; do
  name="$(basename "$src")"
  dst="/etc/asterisk/${name%.template}"
  if [ "${name%.template}" != "$name" ]; then
    envsubst "$VARS" < "$src" > "$dst"
  else
    cp "$src" "$dst"
  fi
done
chown -R asterisk:asterisk /etc/asterisk
chmod 640 /etc/asterisk/pjsip.conf

echo "Asterisk: SIP user ${SIP_USER} on ${HOST_LAN_IP}:${SIP_PORT}/udp, RTP ${RTP_START}-${RTP_END}, assistant ext ${ASSISTANT_EXTEN} -> AudioSocket ${AUDIOSOCKET_ADDR}"

exec asterisk -f -U asterisk -G asterisk -vvv
