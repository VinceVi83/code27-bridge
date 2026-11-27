#!/usr/bin/env bash
set -euo pipefail

SERVICE_NAME="code27-bridge"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

if [[ $EUID -ne 0 ]]; then
    echo "This script must be run with sudo: sudo ./uninstall.sh" >&2
    exit 1
fi

if [[ ! -f "$SERVICE_FILE" ]]; then
    echo "Service $SERVICE_NAME is not installed (no $SERVICE_FILE), nothing to do"
    exit 0
fi

echo "==> Stopping $SERVICE_NAME"
systemctl stop "$SERVICE_NAME" 2>/dev/null || true

echo "==> Disabling $SERVICE_NAME"
systemctl disable "$SERVICE_NAME" 2>/dev/null || true

echo "==> Removing $SERVICE_FILE"
rm -f "$SERVICE_FILE"

systemctl daemon-reload
systemctl reset-failed "$SERVICE_NAME" 2>/dev/null || true

echo "==> Service $SERVICE_NAME removed"
