#!/usr/bin/env bash
# tunnel.sh <platform|sshr|frp> [args...] — expose the proxy port publicly.
#
#  platform (default): provider maps port 6006 (e.g. AutoDL "自定义服务").
#      OpenAI and Claude dialects BOTH go through :6006 — claude_proxy.py
#      reverse-proxies /v1/chat/completions etc. to llama-server internally.
#  sshr <host> <port> <user> <pass> [rport]: reverse tunnel through another
#      server you own. Public endpoint = http://<host>:<rport>
#  frp: needs FRPS_ADDR / FRPS_TOKEN / FRPS_RPORT envs, downloads frpc once.
set -uo pipefail

ROOT=/root/autodl-tmp/qwen-deploy
LOGS=$ROOT/logs
STATE=$ROOT/state.json
mkdir -p "$LOGS"

state_set() {
    python3 - "$STATE" "$1" "$2" <<'PY'
import json, os, sys, time
p, k, v = sys.argv[1], sys.argv[2], sys.argv[3]
d = json.load(open(p)) if os.path.exists(p) else {}
d[k] = v; d["updated_at"] = time.strftime("%F %T")
json.dump(d, open(p, "w"), indent=1)
PY
}

MODE="${1:-platform}"; shift || true

case "$MODE" in
platform)
    state_set public_hint "provider console port map -> :6006 (OpenAI+Claude)"
    log_t() { echo "[tunnel $(date +%F\ %T)] $*" >> "$LOGS/tunnel.log"; }
    log_t "platform mode: map internal port 6006 in the provider console
           (AutoDL: 自定义服务). Both APIs then live at that public URL:
             POST <public>/v1/chat/completions   (OpenAI)
             POST <public>/v1/messages           (Claude)"
    ;;

sshr)
    H="$1"; P="$2"; U="$3"; PW="$4"; RP="${5:-16006}"
    LP="${LP:-8082}"; [ "$LP" = 8082 ] || true
    command -v sshpass >/dev/null || { echo "sshpass missing"; exit 1; }
    pkill -f "ssh.*-R 0.0.0.0:$RP" 2>/dev/null; sleep 1
    export SSHPASS="$PW" T_H="$H" T_P="$P" T_U="$U" T_RP="$RP" T_LP="$LP"
    nohup bash -c 'while true; do
        sshpass -e ssh -N -o StrictHostKeyChecking=no -o ServerAliveInterval=30 \
            -o ServerAliveCountMax=3 -o ExitOnForwardFailure=yes \
            -p "$T_P" -R 0.0.0.0:"$T_RP":127.0.0.1:"$T_LP" "$T_U"@"$T_H"
        sleep 5
    done' >>"$LOGS/tunnel.log" 2>&1 &
    sleep 3
    pgrep -f "ssh.*-R 0.0.0.0:$RP" >/dev/null \
        || { echo "[tunnel] ssh -R failed — check relay server creds"; exit 1; }
    state_set tunnel_mode sshr
    state_set public_hint "http://$H:$RP"
    echo "[tunnel] sshr up: http://$H:$RP"
    ;;

frp)
    [ -n "${FRPS_ADDR:-}" ] && [ -n "${FRPS_TOKEN:-}" ] || { echo "need FRPS_ADDR + FRPS_TOKEN"; exit 1; }
    # [L5] provider egress firewalls often allow only common ports (22/80/443).
    # Default the frps control port to 443; a 7000 default caused a silent
    # "dial tcp ...:7000 i/o timeout" on a fresh AutoDL machine while 443 worked.
    SP="${FRPS_PORT:-443}"
    RP="${FRPS_RPORT:-16006}"; LP="${LP:-8082}"
    # outbound sanity check before blaming frp
    if ! timeout 6 bash -c "echo > /dev/tcp/$FRPS_ADDR/$SP" 2>/dev/null; then
        curl -s -m 8 -o /dev/null -w "" https://www.baidu.com 2>/dev/null \
            && echo "[tunnel] outbound OK but $FRPS_ADDR:$SP blocked — open SG/port or move frps to 443" \
            || echo "[tunnel] machine egress blocked entirely (no 443) — network-level issue"
        exit 1
    fi
    if ! command -v frpc >/dev/null 2>&1; then
        [ -f /etc/network_turbo ] && . /etc/network_turbo
        curl -sfL "${FRPC_URL:-https://ghfast.top/https://github.com/fatedier/frp/releases/download/v0.61.1/frp_0.61.1_linux_amd64.tar.gz}" \
            -o /tmp/frp.tgz && tar -xzf /tmp/frp.tgz -C /tmp \
            && install /tmp/frp_0.61.1_linux_amd64/frpc /usr/local/bin/frpc \
            || { echo "frpc download failed — set FRPC_URL"; exit 1; }
    fi
    pkill -f "frpc -c $ROOT/frpc.toml" 2>/dev/null; sleep 1
    cat > "$ROOT/frpc.toml" <<EOF
serverAddr = "$FRPS_ADDR"
serverPort = $SP
auth.token = "$FRPS_TOKEN"

[[proxies]]
name = "qwen-api"
type = "tcp"
localIP = "127.0.0.1"
localPort = $LP
remotePort = $RP
EOF
    nohup frpc -c "$ROOT/frpc.toml" >>"$LOGS/tunnel.log" 2>&1 &
    for _ in $(seq 1 10); do
        grep -q "login to server success" "$LOGS/tunnel.log" 2>/dev/null && break; sleep 2
    done
    pgrep -f "frpc -c" >/dev/null || { echo "[tunnel] frpc failed — see tunnel.log"; exit 1; }
    state_set tunnel_mode frp
    state_set public_hint "http://$FRPS_ADDR:$RP"
    echo "[tunnel] frp up: http://$FRPS_ADDR:$RP (control $SP)"
    ;;

*) echo "unknown tunnel mode: $MODE"; exit 1 ;;
esac
