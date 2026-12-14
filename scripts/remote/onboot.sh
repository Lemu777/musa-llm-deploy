#!/usr/bin/env bash
# onboot.sh — instance boot entrypoint (registered as @reboot cron and meant
# to be pasted into the provider's console boot-script field). Only does work
# in carded mode; in cardless mode serve.sh exits cleanly after the GPU check.
ROOT=/root/autodl-tmp/qwen-deploy
mkdir -p "$ROOT/logs"
echo "[onboot $(date +%F\ %T)] boot, triggering serve.sh" >> "$ROOT/logs/onboot.log"
if [ -f "$ROOT/scripts/serve.sh" ]; then
    nohup bash "$ROOT/scripts/serve.sh" platform >> "$ROOT/logs/onboot.log" 2>&1 &
else
    echo "[onboot] scripts not deployed yet — run prepare first" >> "$ROOT/logs/onboot.log"
fi
