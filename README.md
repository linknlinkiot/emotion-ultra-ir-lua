# eMotion Ultra IR Lua

基于 **eMotion Ultra (ESP32-S3)** 的空调红外学码、协议逆向分析、Lua 脚本生成（兼容 `ir_in_flash/irfile/*/origin.lua`）与真机闭环验证工具链。

## 目录结构

```text
emotion-ultra-ir-lua/
├── linknlink-dev-components/  # Git 子模块 (复用 board_input, board_led, lua_ir)
├── firmware/                  # ESP32-S3 轻量学码/发码/Lua闭环固件 (ESP-IDF v6.0.2)
│   ├── partitions.csv         # 保留 LinknLink 工厂分区 u_kv_sys
│   ├── components/
│   │   ├── board_pins/        # eMotion Ultra 引脚定义 (IR RX=GPIO15, TX=GPIO9)
│   │   ├── studio_ir/         # PSRAM 4096 脉冲缓冲、200ms 帧结束间隔、多脉冲载波测频
│   │   ├── studio_wifi/       # Wi-Fi AP+STA 配网、NVS 持久化、mDNS (ac-ir-studio.local)
│   │   ├── studio_protocol/   # USB 串口与 HTTP 共用的 JSON 指令处理器
│   │   └── studio_http/       # HTTP REST API + 内置 Web 调试面板 (/)
│   └── main/app_main.c        # USB Serial/JTAG JSON-line 服务 + RGB LED/按键控制
├── host/                      # PC 端采集、匹配、逆向、Lua 生成与校验工具
│   ├── lua_runner/            # 本地原生 Lua 5.4.7 执行器 (lua_eval)
│   ├── transport.py           # USB Serial / Wi-Fi HTTP 统一通信客户端
│   ├── capture.py             # 引导式正交采码 CLI
│   ├── library_match.py       # 与本地 irfile 库做波形相似度检索（码库不随仓库提交）
│   ├── analyze.py             # 时序聚类、帧切分、bit/byte 差分与校验和推测
│   ├── generate_lua.py        # 生成标准 origin.lua
│   ├── generate_decode_lua.py # 生成 esp32s3_4g 兼容反解码脚本 decode.lua
│   ├── verify.py              # Lua 5.4.7 回归对比 + 硬件真机发码验证
│   └── tests/test_pipeline.py # 端到端自动化测试
├── captures/                  # 本地采集会话 (已在 .gitignore 忽略)
└── output/                    # 本地生成的 origin.lua / decode.lua (已在 .gitignore 忽略)
```

> 说明：文档与专有红外码库目录（`doc/`）以及本地实测采样/生成结果（`captures/`、`output/`）已通过 `.gitignore` 忽略，不包含在公开 Git 仓库中。

---

## 1. 拉取子模块与编译烧录固件

Windows 上请先开启 Git 长路径支持，再递归克隆子模块：

```bash
git config --global core.longpaths true
git clone --recurse-submodules https://github.com/StarStarDust/emotion-ultra-ir-lua.git
cd emotion-ultra-ir-lua/firmware
```

若已克隆主仓库但尚未初始化子模块，可执行：

```bash
git submodule update --init --recursive
```

编译与烧录（ESP-IDF v6.0.2）：

```bash
idf.py set-target esp32s3
idf.py build
idf.py -p <PORT> flash
```

> 说明：固件启动后默认开启红外接收（**绿色 LED** 常亮）；按机身按键 `GPIO18` 可切换待机（**蓝色 LED**）与学码模式，收到一帧信号时 **红色 LED** 闪烁一次。

---

## 2. 编译本地 Lua 验证器

```bash
cd emotion-ultra-ir-lua/host/lua_runner
make
```

---

## 3. Wi-Fi 配置与 HTTP API

### 通过 USB 串口一键配置 Wi-Fi：
```bash
PY=/Users/linknlink/.espressif/python_env/idf6.0_py3.13_env/bin/python3
$PY host/transport.py --port /dev/cu.usbmodem1101 wifi-set --ssid "你的WiFi" --password "密码"
$PY host/transport.py --port /dev/cu.usbmodem1101 info
```

未配置 Wi-Fi 时，设备同时开启 SoftAP `ac-ir-studio-XXXX`（默认 `http://192.168.4.1`）；连上路由器后可通过 `http://<STA_IP>` 或 `http://ac-ir-studio.local` 访问内置网页和 API：

- `GET /`：内置网页学码/发码面板
- `GET /api/info`：设备、IR 参数与 Wi-Fi 状态
- `POST /api/capture/start` / `POST /api/capture/stop` / `POST /api/capture/clear`
- `GET /api/captures?since=0`：轮询捕获帧
- `POST /api/tx`：`{"freq_hz": 38000, "durations": [...]}`
- `POST /api/wifi`：`{"ssid": "...", "password": "..."}`
- `POST /api/config`：`{"end_gap_us": 200000}`
- `GET /api/lua/status`：查看板载 PSRAM Lua 5.4.7 VM 与 `ir_parse` 加载状态
- `POST /api/lua/load`：`{"origin_lua": "...", "decode_lua": "..."}` 下发发码/解码脚本到设备内存
- `POST /api/lua/clear`：卸载已加载的 Lua 脚本
- `POST /api/lua/tx`：`{"state": 1, "mode": 1, "speed": 0, "direct": 0, "temperature": 26, "key": 0, "dry_run": false}` 在设备端执行 `rmac_output` 并发射
- `POST /api/lua/decode`：`{"durations": [...]}` 在设备端通过 `ir_parse_durations` + `get_air_paras` 解码红外时序

---

## 4. 采码 -> 分析 -> 生成 -> 校验工作流

以下既可用 `--port /dev/cu.usbmodem1101`（USB），也可替换为 `--url http://ac-ir-studio.local`（Wi-Fi）：

```bash
PY=/Users/linknlink/.espressif/python_env/idf6.0_py3.13_env/bin/python3
cd emotion-ultra-ir-lua

# 1. 引导式采码（或加 --free 自由采样）
$PY host/capture.py --name my_special_ac --port /dev/cu.usbmodem1101

# 2. （可选）与现有 2656 份 irfile 库比对最相似协议
$PY host/library_match.py --session captures/my_special_ac/session.json

# 3. 逆向分析（生成 analysis.json 和 report.md）
$PY host/analyze.py --session captures/my_special_ac/session.json

# 4. 生成标准 origin.lua（加 --with-decode 可同步生成 decode.lua）
$PY host/generate_lua.py --analysis captures/my_special_ac/analysis.json --with-decode

# 4b. 或从已验证的 origin.lua 生成 esp32s3_4g 反解码脚本 decode.lua
$PY host/generate_decode_lua.py --lua output/my_special_ac/origin.lua

# 5. Lua 软件回归 + 硬件发射实测空调（加 --tx）
$PY host/verify.py --lua output/my_special_ac/origin.lua --session captures/my_special_ac/session.json --tx --port /dev/cu.usbmodem1101
```

---

## 5. 配套桌面客户端（LinknLink PicoClaw Studio）

如果不想只用命令行操作，可以直接使用配套的 Windows 图形化客户端 **`LinknLink_PicoClaw_Studio_Win64_Setup_v1.0.0.exe`**，可在 GitHub [Releases](https://github.com/StarStarDust/emotion-ultra-ir-lua/releases) 页面下载安装。

### 主要功能与使用流程

1. **连接设备（Step 1）**：支持发现并连接处于 SoftAP（`ac-ir-studio-XXXX`）或局域网（`ac-ir-studio.local` / 设备 IP）的 `eMotion Ultra (ESP32-S3)` 设备。
2. **引导式采码与少键推导（Step 2）**：提供按键采样向导，支持离线码库相似度匹配（候选码试发验证）、少键快速推导以及精简正交采码流程，并自动过滤异常采样帧。
3. **协议分析与 Lua 生成（Step 3）**：自动生成并预览 `origin.lua`、`decode.lua` 与分析报告，内置本地 Lua 引擎回归校验，支持一键导出 `origin.lua` 和 `decode.lua` 到本地目录。
4. **真机下发与闭环测试（Step 4）**：支持将生成的 `origin.lua` / `decode.lua` 一键下发到设备内存，进行远程发码测试与实时红外接收解码监控。

---

## 开源协议

本项目基于 [GNU General Public License v3.0 (GPL-3.0)](LICENSE) 协议开源。
