#!/usr/bin/env bash
# deploy.sh — local orchestrator. Uploads scripts/remote to the GPU box and
# drives one phase over ssh (nohup + log, safe to disconnect), polling
# state.json until the phase lands.
#
# usage:
#   deploy.sh <host> <port> <user> <pass> prepare            # cardless full prep
#   deploy.sh <host> <port> <user> <pass> serve [mode args]  # carded start
#            mode args: platform | sshr <h> <p> <u> <pass> [rport] | frp
#   deploy.sh <host> <port> <user> <pass> status
set -uo pipefail

[ $# -ge 5 ] || { echo "usage: deploy.sh <host> <port> <user> <pass> <prepare|serve|status> [args]"; exit 2; }
H="$1" P="$2" U="$3" PW="$4" CMD="$5"; shift 5
ROOT=/root/autodl-tmp/qwen-deploy
DIR="$(cd "$(dirname "$0")" && pwd)/remote"

command -v sshpass >/dev/null || { echo "local dep missing: sshpass"; exit 1; }
SSHOPTS="-o StrictHostKeyChecking=no -o ServerAliveInterval=30"
# Sandboxed/CI environments often have no direct egress: route ssh through an
# HTTP CONNECT helper by exporting SSH_PROXY_CMD (e.g. "python3 http_connect.py %h %p").
[ -n "${SSH_PROXY_CMD:-}" ] && SSHOPTS="$SSHOPTS -o ProxyCommand=$SSH_PROXY_CMD"
SSH() { sshpass -p "$PW" ssh $SSHOPTS -p "$P" "$U@$H" "$@"; }
SCP() { sshpass -p "$PW" scp $SSHOPTS -P "$P" "$@"; }

phase() {  # read phase from remote state.json
    SSH "python3 -c \"import json;print(json.load(open('$ROOT/state.json')).get('phase',''))\" 2>/dev/null" \
        || echo ""
}

upload() {
    SSH "mkdir -p $ROOT/scripts $ROOT/logs $ROOT/models"
    SCP "$DIR"/* "$U@$H:$ROOT/scripts/"
    echo "uploaded $(ls "$DIR" | wc -l) files -> $ROOT/scripts/"
}

case "$CMD" in
prepare)
    upload
    SSH "cd $ROOT && nohup bash scripts/prepare.sh </dev/null >logs/prepare-driver.log 2>&1 & echo started"
    for i in $(seq 1 600); do        # download dominates: allow ~10h
        sleep 60
        ph=$(phase)
        echo "[poll $i] phase=$ph"
        case "$ph" in
            prepared) SSH "tail -4 $ROOT/logs/prepare.log"; echo "OK: prepared — switch to carded mode and run: deploy.sh ... serve"; exit 0 ;;
            building) SSH "tail -4 $ROOT/logs/prepare.log"; echo "OK: cardless prep done (build deferred to carded boot)"; exit 0 ;;
        esac
    done
    echo "TIMEOUT: prepare still running — check $ROOT/logs/prepare.log"; exit 1
    ;;
serve)
    upload
    SSH "cd $ROOT && nohup bash scripts/serve.sh $* </dev/null >logs/serve-driver.log 2>&1 & echo started"
    for i in $(seq 1 90); do         # first carded boot may compile: allow ~90min
        sleep 60
        ph=$(phase)
        echo "[poll $i] phase=$ph"
        case "$ph" in
            serving) SSH "python3 -c \"import json;print(json.load(open('$ROOT/state.json')).get('public_hint',''))\" 2>/dev/null; tail -4 $ROOT/logs/serve.log"; exit 0 ;;
        esac
    done
    echo "TIMEOUT — check $ROOT/logs/serve.log"; SSH "tail -20 $ROOT/logs/serve.log 2>/dev/null"; exit 1
    ;;
status)
    # hostname/uptime fingerprint: after an instance reset the provider assigns
    # a new ssh port — hitting a recycled container looks exactly like "no GPU".
    SSH "echo host=\$(hostname) up=\$(uptime -p 2>/dev/null || echo '?'); cat $ROOT/state.json 2>/dev/null; echo; pgrep -af 'ollama|llama-server|claude_proxy' || echo '(not running)'; tail -3 $ROOT/logs/*.log 2>/dev/null | tail -20"
    ;;
run)
    # ad-hoc remote script (uploaded flat into $ROOT/scripts/), e.g.
    #   deploy.sh ... run scripts/build_musa.sh
    upload
    SSH "cd $ROOT && nohup bash $1 ${*:2} </dev/null >logs/run-driver.log 2>&1 & echo started"
    sleep 3
    SSH "tail -5 $ROOT/logs/run-driver.log 2>/dev/null; echo '(poll with: deploy.sh ... status / tail logs/run-driver.log)'"
    ;;
*)
    echo "unknown phase: $CMD"; exit 2 ;;
esac
