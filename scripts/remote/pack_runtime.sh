#!/usr/bin/env bash
# pack_runtime.sh — bundle the working runtime for reuse on a fresh instance
# (same MUSA 5.2.0 image): ollama-musa engine, scripts, tunnel configs.
# Skips the 121MB download AND any compilation on the next box.
set -e
R=/root/autodl-tmp/qwen-deploy
[ -x "$R/ollama/bin/ollama" ] || { echo "ollama runtime missing (run serve.sh once)"; exit 1; }
OUT=/tmp/runtime-pack
rm -rf "$OUT" /tmp/runtime-pack.tar.gz && mkdir -p "$OUT/ollama" "$OUT/scripts"
cp -a "$R/ollama/." "$OUT/ollama/"
cp -a "$R/scripts/." "$OUT/scripts/"
cp "$R/frps.env" "$OUT/" 2>/dev/null || true
cp "$R/frpc.toml" "$OUT/" 2>/dev/null || true
command -v frpc >/dev/null && cp "$(command -v frpc)" "$OUT/" || true
cat > "$OUT/RESTORE.md" <<'EOF'
# runtime pack restore (fresh instance, same MUSA 5.2.0 image)
1. mkdir -p /root/autodl-tmp/qwen-deploy/{scripts,logs,models}
2. cp scripts/* /root/autodl-tmp/qwen-deploy/scripts/
   cp frps.env frpc.toml /root/autodl-tmp/qwen-deploy/ 2>/dev/null || true
3. cp ollama /root/autodl-tmp/qwen-deploy/          # engine (~300MB unpacked)
4. install frpc: cp frpc /usr/local/bin/ && chmod +x /usr/local/bin/frpc
5. model: put Qwen4-35B-A3B-Uncensored-AD-Q4_K_M.gguf in models/ (hf-mirror, ~36GB)
6. bash scripts/serve.sh frp   (or platform / sshr — no build, no download)
7. autostart: @reboot cron + provider console boot script -> bash scripts/onboot.sh
EOF
tar -C "$OUT" -czf /tmp/runtime-pack.tar.gz .
md5sum /tmp/runtime-pack.tar.gz
ls -lh /tmp/runtime-pack.tar.gz
