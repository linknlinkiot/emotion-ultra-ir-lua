#!/usr/bin/env python3
"""Verify generated origin.lua against captured session and optionally replay via hardware TX."""

import argparse
import json
import os
import subprocess
import sys
from typing import Any, Dict, List, Tuple

from analyze import trim_trailing_capture_gap
from transport import connect_device

HOST_DIR = os.path.dirname(os.path.abspath(__file__))
LUA_EVAL = os.path.join(HOST_DIR, "lua_runner", "lua_eval")


def eval_lua_info(lua_path: str) -> Dict[str, Any]:
    out = subprocess.check_output([LUA_EVAL, lua_path, "info"], timeout=3.0)
    return json.loads(out.decode("utf-8"))


def eval_lua_output(
    lua_path: str, state: int, mode: int, speed: int, direct: int, temp: int, key: int, freq: int
) -> Dict[str, Any]:
    out = subprocess.check_output(
        [LUA_EVAL, lua_path, "eval", str(state), str(mode), str(speed), str(direct), str(temp), str(key), str(freq)],
        timeout=3.0,
    )
    return json.loads(out.decode("utf-8"))


def compare_waveforms(
    expected_raw: List[int], generated: List[int], tol_pct: float = 0.08, min_abs_us: int = 180
) -> Tuple[bool, str]:
    cap, _ = trim_trailing_capture_gap(expected_raw)
    gen, _ = trim_trailing_capture_gap(generated)
    # Hardware RX stops on silence, so an optional trailing frame-end space in Lua
    # (even length on gen vs odd length on cap after stripping RX timeout) is equivalent.
    if len(gen) == len(cap) + 1 and len(cap) % 2 == 1:
        gen = gen[:-1]
    elif len(cap) == len(gen) + 1 and len(gen) % 2 == 1:
        cap = cap[:-1]
    if len(cap) != len(gen):
        return False, f"长度不一致: captured={len(cap)} vs lua={len(gen)}"
    max_err = 0.0
    worst_idx = -1
    for i, (a, b) in enumerate(zip(cap, gen)):
        allowed = max(float(min_abs_us), a * tol_pct)
        diff = abs(a - b)
        if diff > allowed:
            return False, f"idx={i} 偏差过大: captured={a}µs vs lua={b}µs (diff={diff}µs > {allowed:.0f}µs)"
        rel = diff / max(1.0, float(a))
        if rel > max_err:
            max_err = rel
            worst_idx = i
    return True, f"len={len(gen)} max_rel={max_err * 100:.1f}% (idx={worst_idx})"


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify origin.lua against session.json and optional hardware TX")
    ap.add_argument("--lua", required=True, help="Path to origin.lua")
    ap.add_argument("--session", required=True, help="Path to captures/<name>/session.json")
    ap.add_argument("--tol-pct", type=float, default=0.08, help="Relative timing tolerance (default 0.08 = 8%%)")
    ap.add_argument("--min-abs-us", type=int, default=180)
    ap.add_argument("--tx", action="store_true", help="Interactively replay Lua pulses via device IR TX")
    ap.add_argument("--port", help="USB serial port for --tx")
    ap.add_argument("--url", help="Device HTTP URL for --tx")
    args = ap.parse_args()

    if not os.path.exists(LUA_EVAL):
        print(f"未找到 {LUA_EVAL}，请先在 host/lua_runner 目录执行 make", file=sys.stderr)
        return 1

    info = eval_lua_info(args.lua)
    print(f"rmac_information(): {json.dumps(info, ensure_ascii=False)}")

    session = json.load(open(args.session, "r", encoding="utf-8"))
    samples = session.get("samples") or []
    passed = 0
    failed = 0
    for s in samples:
        if any(s.get(k) is None for k in ("state", "mode", "speed", "direct", "temperature")):
            continue
        freq = int(s["frame"].get("freq_hz", 38000))
        res = eval_lua_output(
            args.lua,
            int(s["state"]),
            int(s["mode"]),
            int(s["speed"]),
            int(s["direct"]),
            int(s["temperature"]),
            int(s.get("key") or 0),
            freq,
        )
        ok, detail = compare_waveforms(
            s["frame"]["durations"], res["pulses"], tol_pct=args.tol_pct, min_abs_us=args.min_abs_us
        )
        status = "PASS" if ok else "FAIL"
        print(f"  [{status}] {s['label']}: {detail}")
        if ok:
            passed += 1
        else:
            failed += 1

    print(f"\n软件回归汇总: {passed} passed, {failed} failed")

    if args.tx:
        dev = connect_device(port=args.port, url=args.url)
        try:
            print("\n进入硬件发射验证模式（对准真实空调），输入编号发送，q 退出：")
            test_cases = [
                ("开机制冷 26°C 自动风", 1, 1, 0, 0, 26, 0),
                ("开机制冷 22°C 高风 扫风", 1, 1, 3, 1, 22, 0),
                ("关机", 0, 1, 0, 0, 26, 0),
            ]
            for i, tc in enumerate(test_cases, 1):
                print(f"  {i}. {tc[0]}")
            while True:
                choice = input("选择 (1-3 或自定义 s,m,sp,d,t,k / q退出): ").strip()
                if choice.lower() == "q":
                    break
                if choice in ("1", "2", "3"):
                    _, st, mo, sp, di, te, ky = test_cases[int(choice) - 1]
                else:
                    parts = [int(x) for x in choice.split(",")]
                    if len(parts) != 6:
                        print("格式: state,mode,speed,direct,temp,key")
                        continue
                    st, mo, sp, di, te, ky = parts
                freq = int(samples[0]["frame"].get("freq_hz", 38000)) if samples else 38000
                res = eval_lua_output(args.lua, st, mo, sp, di, te, ky, freq)
                tx_res = dev.tx(res["pulses"], freq_hz=res["freq"])
                print(f"  已发射 {tx_res['count']} 脉冲 @ {tx_res['freq_hz']} Hz")
        finally:
            dev.close()

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
