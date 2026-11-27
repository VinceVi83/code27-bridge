#!/usr/bin/env bash
set -euo pipefail

SERVICE_NAME="code27-bridge"
SCRIPT_NAME="code_bridge.py"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_USER="${SUDO_USER:-$(whoami)}"
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

if [[ $EUID -ne 0 ]]; then
    echo "This script must be run with sudo: sudo ./install.sh" >&2
    exit 1
fi

if [[ ! -f "$PROJECT_DIR/$SCRIPT_NAME" ]]; then
    echo "Error: $SCRIPT_NAME not found in $PROJECT_DIR" >&2
    exit 1
fi

if [[ -z "$RUN_HOME" || ! -d "$RUN_HOME" ]]; then
    echo "Error: could not determine home directory of user '$RUN_USER'" >&2
    exit 1
fi

# --- Bootstrap: a Python able to import common.conf_manager ---
if [[ -z "${BOOTSTRAP_PYTHON:-}" ]]; then
    echo "Error: BOOTSTRAP_PYTHON is not set." >&2
    echo 'Usage: sudo BOOTSTRAP_PYTHON="$(which python)" ./install.sh' >&2
    exit 1
fi

if [[ ! -x "$BOOTSTRAP_PYTHON" ]]; then
    echo "Error: BOOTSTRAP_PYTHON is not executable: '$BOOTSTRAP_PYTHON'" >&2
    exit 1
fi

# --- Read cfg.common.python_path as the real user (correct HOME / config dir) ---
echo "==> Reading cfg.common.python_path (as $RUN_USER)"
cd "$PROJECT_DIR"
if ! OUTPUT="$(sudo -u "$RUN_USER" -H env HOME="$RUN_HOME" \
        "$BOOTSTRAP_PYTHON" -c 'from common.conf_manager import cfg; print(cfg.common.python_path)' 2>&1)"; then
    echo "Error: failed to read cfg using $BOOTSTRAP_PYTHON:" >&2
    echo "$OUTPUT" >&2
    exit 1
fi
PYTHON_PATH="$(echo "$OUTPUT" | tail -n 1)"

if [[ -z "$PYTHON_PATH" || ! -x "$PYTHON_PATH" ]]; then
    echo "Error: cfg.common.python_path is empty or not executable: '$PYTHON_PATH'" >&2
    echo "Check your config file for user '$RUN_USER' (config dir is under $RUN_HOME)" >&2
    exit 1
fi

echo "==> Project : $PROJECT_DIR"
echo "==> User    : $RUN_USER"
echo "==> Home    : $RUN_HOME"
echo "==> Python  : $PYTHON_PATH"

# --- Dependencies ---
if [[ -f "$PROJECT_DIR/requirements.txt" ]]; then
    echo "==> Installing dependencies"
    sudo -u "$RUN_USER" -H env HOME="$RUN_HOME" \
        "$PYTHON_PATH" -m pip install -r "$PROJECT_DIR/requirements.txt"
else
    echo "Warning: requirements.txt not found, dependencies not installed" >&2
fi

# --- systemd service ---
echo "==> Creating $SERVICE_FILE"
cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=Code27 Bridge
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$PROJECT_DIR
Environment=HOME=$RUN_HOME
Environment=PYTHONUNBUFFERED=1
ExecStart=$PYTHON_PATH $SCRIPT_NAME
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$SERVICE_NAME"
systemctl restart "$SERVICE_NAME"

echo
echo "==> Installation complete"
systemctl --no-pager status "$SERVICE_NAME" | head -n 12 || true
echo
echo "Live logs: journalctl -u $SERVICE_NAME -f"
