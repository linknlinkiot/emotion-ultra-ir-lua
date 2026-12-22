# eMotion Ultra IR Lua

An air-conditioner IR learning, protocol reverse-engineering, Lua script generation (compatible with `ir_in_flash/irfile/*/origin.lua`), and hardware closed-loop verification toolchain built for **eMotion Ultra (ESP32-S3)**.

## Directory Structure

```text
emotion-ultra-ir-lua/
├── linknlink-dev-components/  # Git submodule (reuses board_input, board_led, lua_ir)
├── firmware/                  # Lightweight ESP32-S3 IR capture/TX/Lua firmware (ESP-IDF v6.0.2)
│   ├── partitions.csv         # Preserves LinknLink factory partition u_kv_sys
│   ├── components/
│   │   ├── board_pins/        # eMotion Ultra pin definitions (IR RX=GPIO15, TX=GPIO9)
│   │   ├── studio_ir/         # PSRAM 4096-pulse buffer, 200ms end-of-frame gap, multi-pulse carrier measurement
│   │   ├── studio_wifi/       # Wi-Fi AP+STA provisioning, NVS persistence, mDNS (ac-ir-studio.local)
│   │   ├── studio_protocol/   # Shared JSON command handler for USB Serial and HTTP
│   │   └── studio_http/       # HTTP REST API + built-in web debug panel (/)
│   └── main/app_main.c        # USB Serial/JTAG JSON-line service + RGB LED / button control
├── host/                      # Host PC capture, matching, analysis, Lua generation, and verification tools
│   ├── lua_runner/            # Native host Lua 5.4.7 runner (lua_eval)
│   ├── transport.py           # Unified USB Serial / Wi-Fi HTTP transport client
│   ├── capture.py             # Guided orthogonal IR capture CLI
│   ├── library_match.py       # Waveform similarity search against local irfile library (not committed)
│   ├── analyze.py             # Timing clustering, frame splitting, bit/byte diffing, and checksum inference
│   ├── generate_lua.py        # Generates standard origin.lua
│   ├── generate_decode_lua.py # Generates esp32s3_4g-compatible decoder script decode.lua
│   ├── verify.py              # Lua 5.4.7 regression check + hardware IR transmit verification
│   └── tests/test_pipeline.py # End-to-end automated tests
├── captures/                  # Local capture sessions (ignored via .gitignore)
└── output/                    # Locally generated origin.lua / decode.lua (ignored via .gitignore)
```

> Note: Proprietary docs/IR libraries (`doc/`) and local capture/output artifacts (`captures/`, `output/`) are excluded via `.gitignore` and are not included in the public Git repository.

---

## 1. Clone Submodules & Build/Flash Firmware

On Windows, enable Git long paths before recursively cloning the repository:

```bash
git config --global core.longpaths true
git clone --recurse-submodules https://github.com/linknlinkiot/emotion-ultra-ir-lua.git
cd emotion-ultra-ir-lua/firmware
```

If you already cloned the main repository without initializing submodules:

```bash
git submodule update --init --recursive
```

Build and flash (ESP-IDF v6.0.2):

```bash
idf.py set-target esp32s3
idf.py build
idf.py -p <PORT> flash
```

> Note: IR receiving is enabled by default on boot (solid **green LED**). Press the onboard button `GPIO18` to toggle between standby (**blue LED**) and capture mode; the **red LED** blinks once whenever a frame is received.

---

## 2. Build Native Lua Verifier

```bash
cd emotion-ultra-ir-lua/host/lua_runner
make
```

---

## 3. Wi-Fi Provisioning & HTTP API

### One-command Wi-Fi provisioning over USB Serial:
```bash
PY=/Users/linknlink/.espressif/python_env/idf6.0_py3.13_env/bin/python3
$PY host/transport.py --port /dev/cu.usbmodem1101 wifi-set --ssid "YOUR_WIFI" --password "YOUR_PASSWORD"
$PY host/transport.py --port /dev/cu.usbmodem1101 info
```

When Wi-Fi is unconfigured, the device starts SoftAP `ac-ir-studio-XXXX` (default `http://192.168.4.1`). Once connected to a router, access the built-in web UI and REST API via `http://<STA_IP>` or `http://ac-ir-studio.local`:

- `GET /`: Built-in web IR capture/TX panel
- `GET /api/info`: Device, IR configuration, and Wi-Fi status
- `POST /api/capture/start` / `POST /api/capture/stop` / `POST /api/capture/clear`
- `GET /api/captures?since=0`: Poll captured IR frames
- `POST /api/tx`: `{"freq_hz": 38000, "durations": [...]}`
- `POST /api/wifi`: `{"ssid": "...", "password": "..."}`
- `POST /api/config`: `{"end_gap_us": 200000}`
- `GET /api/lua/status`: Inspect onboard PSRAM Lua 5.4.7 VM and `ir_parse` status
- `POST /api/lua/load`: `{"origin_lua": "...", "decode_lua": "..."}` Load TX/decode scripts into device memory
- `POST /api/lua/clear`: Unload loaded Lua scripts
- `POST /api/lua/tx`: `{"state": 1, "mode": 1, "speed": 0, "direct": 0, "temperature": 26, "key": 0, "dry_run": false}` Execute `rmac_output` on-device and transmit IR
- `POST /api/lua/decode`: `{"durations": [...]}` Decode IR timings on-device via `ir_parse_durations` + `get_air_paras`

---

## 4. Capture -> Analyze -> Generate -> Verify Workflow

You can use `--port /dev/cu.usbmodem1101` (USB) or replace it with `--url http://ac-ir-studio.local` (Wi-Fi):

```bash
PY=/Users/linknlink/.espressif/python_env/idf6.0_py3.13_env/bin/python3
cd emotion-ultra-ir-lua

# 1. Guided capture (or add --free for free-form capture)
$PY host/capture.py --name my_special_ac --port /dev/cu.usbmodem1101

# 2. (Optional) Match against local 2,656-entry irfile library for similar protocols
$PY host/library_match.py --session captures/my_special_ac/session.json

# 3. Reverse-engineer protocol (generates analysis.json and report.md)
$PY host/analyze.py --session captures/my_special_ac/session.json

# 4. Generate standard origin.lua (add --with-decode to also generate decode.lua)
$PY host/generate_lua.py --analysis captures/my_special_ac/analysis.json --with-decode

# 4b. Or generate esp32s3_4g-compatible decode.lua from a verified origin.lua
$PY host/generate_decode_lua.py --lua output/my_special_ac/origin.lua

# 5. Lua software regression + live hardware IR transmit test (add --tx)
$PY host/verify.py --lua output/my_special_ac/origin.lua --session captures/my_special_ac/session.json --tx --port /dev/cu.usbmodem1101
```

---

## 5. Desktop Companion App (LinknLink PicoClaw Studio)

For a GUI workflow without using the CLI, download and install **`LinknLink_PicoClaw_Studio_Win64_Setup_v1.0.2.exe`** (Windows x64) from the GitHub [Releases](https://github.com/linknlinkiot/emotion-ultra-ir-lua/releases) page.

### Key Features & Workflow

1. **Device Connection (Step 1)**: Discover and connect to `eMotion Ultra (ESP32-S3)` devices over SoftAP (`ac-ir-studio-XXXX`) or LAN (`ac-ir-studio.local` / device IP).
2. **Guided IR Capture & Deduction (Step 2)**: Step-by-step remote key capture wizard with offline IR library similarity matching (try candidate codes), few-key protocol deduction, compact orthogonal capture, and malformed frame filtering.
3. **Protocol Analysis & Lua Generation (Step 3)**: Automatically generates and previews `origin.lua`, `decode.lua`, and `report.md`, with built-in local Lua regression verification and one-click export to a local folder.
4. **On-Device Deployment & Closed-Loop Verification (Step 4)**: Load generated `origin.lua` / `decode.lua` scripts into device memory, run remote IR transmit tests, and monitor real-time RX decoding.

---

## License

This project is licensed under the [GNU General Public License v3.0 (GPL-3.0)](LICENSE).
