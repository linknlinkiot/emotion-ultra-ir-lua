#!/usr/bin/env python3
"""Guided interactive AC remote capture workflow."""

import argparse
import json
import os
import sys
import time
from typing import Any, Dict, List

from transport import connect_device

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAPTURES_DIR = os.path.join(ROOT_DIR, "captures")


def default_plan(temp_min: int, temp_max: int) -> List[Dict[str, Any]]:
    mid = (temp_min + temp_max) // 2
    plan: List[Dict[str, Any]] = [
        {"label": "baseline_cool_1", "prompt": f"开机 -> 制冷(cool) {mid}°C 自动风 固定风向", "state": 1, "mode": 1, "speed": 0, "direct": 0, "temperature": mid, "key": 0},
        {"label": "baseline_cool_repeat", "prompt": f"再次发送相同状态（检查是否有滚动位/双帧切换）: 制冷 {mid}°C 自动风", "state": 1, "mode": 1, "speed": 0, "direct": 0, "temperature": mid, "key": 0},
        {"label": "power_off", "prompt": "按电源键 -> 关机(close)", "state": 0, "mode": 1, "speed": 0, "direct": 0, "temperature": mid, "key": 0},
        {"label": "power_on_restore", "prompt": f"再次开机 -> 回到制冷 {mid}°C 自动风 固定风向", "state": 1, "mode": 1, "speed": 0, "direct": 0, "temperature": mid, "key": 0},
    ]
    # Temperature sweep (key points + consecutive steps to reveal bit offset and carry)
    temps = sorted(set([temp_min, temp_min + 1, temp_min + 2, mid - 1, mid + 1, temp_max - 1, temp_max]))
    for t in temps:
        if t < temp_min or t > temp_max or t == mid:
            continue
        key = 2 if t > mid else 3
        plan.append({
            "label": f"temp_{t}",
            "prompt": f"制冷模式 调温至 {t}°C (自动风, 固定风向)",
            "state": 1, "mode": 1, "speed": 0, "direct": 0, "temperature": t, "key": key,
        })

    # Modes
    for mode_id, mode_name in [(0, "auto 自动"), (2, "humidity 除湿"), (3, "wind 送风"), (4, "heat 制热")]:
        plan.append({
            "label": f"mode_{mode_name.split()[0]}",
            "prompt": f"切换模式 -> {mode_name} (目标温度尽量设为 {mid}°C)",
            "state": 1, "mode": mode_id, "speed": 0, "direct": 0, "temperature": mid, "key": 1,
        })

    # Return to cool for speed & swing tests
    for speed_id, speed_name in [(1, "low 低风"), (2, "middle 中风"), (3, "high 高风")]:
        plan.append({
            "label": f"speed_{speed_name.split()[0]}",
            "prompt": f"切回制冷 {mid}°C, 切换风速 -> {speed_name}",
            "state": 1, "mode": 1, "speed": speed_id, "direct": 0, "temperature": mid, "key": 4,
        })

    plan.append({
        "label": "direct_auto",
        "prompt": f"制冷 {mid}°C 自动风, 切换风向 -> 自动扫风(auto)",
        "state": 1, "mode": 1, "speed": 0, "direct": 1, "temperature": mid, "key": 5,
    })
    return plan


def print_frame_summary(frame: Dict[str, Any]) -> None:
    durs = frame["durations"]
    gaps = [d for i, d in enumerate(durs) if i % 2 == 1 and d >= 4000]
    print(
        f"  捕获成功 seq={frame['seq']} | 载波={frame['freq_hz']} Hz | "
        f"脉冲数={frame['count']} | 前4个={durs[:4]} | 长间隔(>4ms)={gaps}"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Guided IR capture for AC remotes")
    ap.add_argument("--name", required=True, help="Remote folder name under captures/")
    ap.add_argument("--port", help="USB serial port")
    ap.add_argument("--url", help="Device HTTP URL")
    ap.add_argument("--temp-min", type=int, default=16)
    ap.add_argument("--temp-max", type=int, default=30)
    ap.add_argument("--end-gap-us", type=int, default=200000)
    ap.add_argument("--free", action="store_true", help="Free capture mode without preset steps")
    args = ap.parse_args()

    out_dir = os.path.join(CAPTURES_DIR, args.name)
    os.makedirs(out_dir, exist_ok=True)
    session_path = os.path.join(out_dir, "session.json")

    dev = connect_device(port=args.port, url=args.url)
    try:
        info = dev.info()
        dev.capture_enable(True, end_gap_us=args.end_gap_us)
        seq = int(info["ir"]["latest_seq"])
        print(f"已连接设备: {info.get('device')} | 串口/URL 就绪 | end_gap_us={args.end_gap_us}")

        samples: List[Dict[str, Any]] = []
        if os.path.exists(session_path):
            ans = input(f"发现已有 {session_path}，是否追加？(y/N): ").strip().lower()
            if ans == "y":
                samples = json.load(open(session_path, "r", encoding="utf-8")).get("samples", [])

        if args.free:
            print("自由采码模式：先输入标签(如 cool_26)，或直接回车自动编号，q 退出。")
            idx = len(samples) + 1
            while True:
                label = input(f"[#{idx}] label (q退出): ").strip()
                if label.lower() == "q":
                    break
                if not label:
                    label = f"sample_{idx}"
                print("  请对准 eMotion Ultra 按遥控器（15秒内）...")
                frame = dev.wait_for_frame(seq, timeout=15.0)
                if not frame:
                    print("  超时未收到信号，请重试。")
                    continue
                seq = int(frame["seq"])
                print_frame_summary(frame)
                samples.append({"label": label, "frame": frame})
                idx += 1
        else:
            steps = default_plan(args.temp_min, args.temp_max)
            print(f"共 {len(steps)} 个引导采样步骤。操作说明：按遥控器即可自动录入；输入 s 跳过，q 提前结束。\n")
            for idx, step in enumerate(steps, 1):
                while True:
                    print(f"[{idx}/{len(steps)}] {step['label']}: {step['prompt']}")
                    cmd = input("  按回车开始等待15秒录码 (s=跳过, q=结束): ").strip().lower()
                    if cmd == "s":
                        break
                    if cmd == "q":
                        steps = []
                        break
                    print("  >>> 等待红外信号...")
                    frame = dev.wait_for_frame(seq, timeout=15.0)
                    if not frame:
                        print("  ! 超时未收到信号，请重试或跳过。")
                        continue
                    seq = int(frame["seq"])
                    print_frame_summary(frame)
                    confirm = input("  保留此帧？(Y=保留 / r=重采 / s=跳过): ").strip().lower()
                    if confirm == "r":
                        continue
                    if confirm == "s":
                        break
                    samples.append({
                        "label": step["label"],
                        "state": step["state"],
                        "mode": step["mode"],
                        "speed": step["speed"],
                        "direct": step["direct"],
                        "temperature": step["temperature"],
                        "key": step["key"],
                        "frame": frame,
                    })
                    break
                if not steps:
                    break

        payload = {
            "name": args.name,
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "temp_min": args.temp_min,
            "temp_max": args.temp_max,
            "end_gap_us": args.end_gap_us,
            "samples": samples,
        }
        with open(session_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        print(f"\n已保存 {len(samples)} 条样本到 {session_path}")
    finally:
        dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
