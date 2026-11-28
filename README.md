# code27-bridge

Local bridge between a Code27 device and Alisu's ecosystem.

- **Bridge**: WebSocket executor thread with auto-reconnect (ping → connect → retry every 60 s).
- **API**: FastAPI server exposing `speak` and `chat` (`0.0.0.0`, no auth, local use only).

## Requirements

- Linux with systemd
- Python 3 virtualenv with the project dependencies
- Code27 device reachable on the network

## Installation

1. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```

2. Fill in your config (`cfg.common.python_path`, `cfg.common.code27.ip`, `cfg.common.code27.bridge_port`, `cfg.code27_bridge.integration_id`, ...).
   A missing `cfg.code27_bridge.*` parameter makes the service crash on purpose.

3. Create the credentials file (`.credentials.json`):

   ```bash
   python local_api.py
   ```

4. Install the service (from your virtualenv):

   ```bash
   sudo BOOTSTRAP_PYTHON="$(which python)" ./install.sh
   ```

   The service runs as your user, using `cfg.common.python_path`, and starts at boot.

## Uninstall

```bash
sudo ./uninstall.sh
```

Project files, config and credentials are left untouched.

## Usage

```bash
systemctl status code27-bridge
journalctl -u code27-bridge -f
```

### API

| Method | Endpoint          | Description                                    |
|--------|-------------------|------------------------------------------------|
| GET    | `/health`         | Bridge state and last error                    |
| POST   | `/chat`           | `{"text": "...", "timeout": 120, "speech": "none"}` |
| POST   | `/speak`          | `{"text": "...", "timeout": 180}`              |
| POST   | `/bridge/restart` | Restart bridge + reload credentials |

```bash
curl http://localhost:8001/health
```

### Bridge states

`starting` → `waiting_device` → `connected`, or `stopped` (user action required, check the logs).

## Troubleshooting

- **`stopped` state**: invalid credentials or config error. Fix it, then `POST /bridge/restart`.
- **Credentials missing/invalid**: re-run `python local_api.py`.
- **Install fails on `python_path`**: check that `cfg.common.python_path` points to your virtualenv's Python and is executable.
