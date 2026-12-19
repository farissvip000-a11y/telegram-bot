#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_DIR="$HOME/.config/apex-telegram-bot"
ENV_FILE="$ENV_DIR/env"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT_FILE="$UNIT_DIR/apex-telegram-bot.service"

mkdir -p "$ENV_DIR" "$UNIT_DIR"
chmod 700 "$ENV_DIR"

if [[ ! -x "$PROJECT_DIR/.venv/bin/python" ]]; then
  python3 -m venv "$PROJECT_DIR/.venv"
fi
"$PROJECT_DIR/.venv/bin/python" -m pip install --upgrade pip
"$PROJECT_DIR/.venv/bin/python" -m pip install -r "$PROJECT_DIR/requirements.txt"

if [[ ! -f "$ENV_FILE" ]]; then
  cat > "$ENV_FILE" <<EOF
BOT_MODE=polling
DATA_FILE=$PROJECT_DIR/data.json
LOG_LEVEL=INFO
# Egress proxy on the Muse VM (required for api.telegram.org + credential swap).
HTTP_PROXY=http://hatch-egress-proxy:3128
HTTPS_PROXY=http://hatch-egress-proxy:3128
http_proxy=http://hatch-egress-proxy:3128
https_proxy=http://hatch-egress-proxy:3128
NO_PROXY=localhost,127.0.0.1
# No TOKEN here: run_service.py fetches a Secure Vault surrogate at startup.
# Do not paste a real token into chat or commit it to GitHub.
EOF
fi
chmod 600 "$ENV_FILE"

cat > "$UNIT_FILE" <<EOF
[Unit]
Description=APEX Telegram bot (Sennar class library)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$PROJECT_DIR
EnvironmentFile=-$ENV_FILE
ExecStart=$PROJECT_DIR/.venv/bin/python $PROJECT_DIR/run_service.py
Restart=always
RestartSec=5
TimeoutStopSec=20
KillSignal=SIGINT
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
EOF

# Some VM images have no user bus until a runtime dir exists; start the
# user manager manually in that case so systemctl --user works.
if ! systemctl --user daemon-reload >/dev/null 2>&1; then
  RUNTIME_DIR="/run/user/$(id -u)"
  if [[ ! -d "$RUNTIME_DIR" ]]; then
    mkdir -p "$RUNTIME_DIR" 2>/dev/null || sudo mkdir -p "$RUNTIME_DIR" || true
    chmod 700 "$RUNTIME_DIR" 2>/dev/null || true
  fi
  if [[ -d "$RUNTIME_DIR" ]]; then
    (XDG_RUNTIME_DIR="$RUNTIME_DIR" setsid /usr/lib/systemd/systemd --user >/dev/null 2>&1 &)
    sleep 2
    export XDG_RUNTIME_DIR="$RUNTIME_DIR"
  fi
fi

systemctl --user daemon-reload
systemctl --user enable apex-telegram-bot.service

# Keep the user service alive after logout when the host permits it.
loginctl enable-linger "$USER" >/dev/null 2>&1 || true

# The launcher fetches the credential surrogate from Secure Vault at
# startup, so the service can start without any token in the env file.
systemctl --user restart apex-telegram-bot.service
systemctl --user --no-pager --full status apex-telegram-bot.service || true
