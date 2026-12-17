#!/usr/bin/env python3
"""Fingerprint captured AC waveforms against /Users/linknlink/dev/projects/ir_in_flash/irfile."""

import argparse
import glob
import json
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

HOST_DIR = os.path.dirname(os.path.abspath(__file__))
LUA_EVAL = os.path.join(HOST_DIR, "lua_runner", "lua_eval")
DEFAULT_IRFILE_DIR = "/Users/linknlink/dev/projects/ir_in_flash/irfile"
DEFAULT_AC_INDEX = "/Users/linknlink/dev/projects/ir_in_flash/ac_index/ac_brand_ircode_with_model.json"


def summarize_waveform(durations: List[int]) -> Dict[str, Any]:
    d = list(durations)
    if len(d) >= 2 and d[-1] >= 80000:
        d = d[:-1]  # strip capture timeout trailing space for comparison
    marks = [d[i] for i in range(0, len(d), 2)]
    spaces = [d[i] for i in range(1, len(d), 2)]
    long_spaces = [s for s in spaces if s >= 4000]
    short_spaces = [s for s in spaces if 200 <= s < 4000]
    return {
        "len": len(d),
        "head": d[:4],
        "long_spaces": long_spaces,
        "median_mark": sorted(marks)[len(marks) // 2] if marks else 0,
        "min_short_space": min(short_spaces) if short_spaces else 0,
        "max_short_space": max(short_spaces) if short_spaces else 0,
    }


def score_similarity(cap_sig: Dict[str, Any], lib_pulses: List[int]) -> float:
    lib_sig = summarize_waveform(lib_pulses)
    # Length difference penalty
    len_diff = abs(cap_sig["len"] - lib_sig["len"])
    score = 100.0 - min(60.0, len_diff * 0.5)

    # Header similarity
    if len(cap_sig["head"]) >= 2 and len(lib_sig["head"]) >= 2:
        for a, b in zip(cap_sig["head"][:2], lib_sig["head"][:2]):
            rel = abs(a - b) / max(1.0, float(max(a, b)))
            score -= min(20.0, rel * 40.0)

    # Bit mark similarity
    if cap_sig["median_mark"] and lib_sig["median_mark"]:
        rel = abs(cap_sig["median_mark"] - lib_sig["median_mark"]) / max(1.0, float(lib_sig["median_mark"]))
        score -= min(15.0, rel * 30.0)

    # Long inter-frame space count similarity
    score -= abs(len(cap_sig["long_spaces"]) - len(lib_sig["long_spaces"])) * 8.0
    return score


def eval_lua_sample(lua_path: str) -> Optional[List[int]]:
    if not os.path.exists(LUA_EVAL):
        return None
    try:
        out = subprocess.check_output(
            [LUA_EVAL, lua_path, "eval", "1", "1", "0", "0", "26", "0", "38000"],
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        data = json.loads(out.decode("utf-8"))
        return data.get("pulses")
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Find closest matches in ir_in_flash/irfile")
    ap.add_argument("--session", required=True, help="Path to captures/<name>/session.json")
    ap.add_argument("--irfile-dir", default=DEFAULT_IRFILE_DIR)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--limit", type=int, default=0, help="Limit number of scripts scanned (0=all)")
    args = ap.parse_args()

    session = json.load(open(args.session, "r", encoding="utf-8"))
    samples = session.get("samples") or []
    if not samples:
        print("session 中没有样本", file=sys.stderr)
        return 1

    target_sample = samples[0]
    cap_sig = summarize_waveform(target_sample["frame"]["durations"])
    print(f"待匹配样本: {target_sample.get('label')} | sig={cap_sig}")

    lua_files = sorted(glob.glob(os.path.join(args.irfile_dir, "*", "origin.lua")))
    if args.limit > 0:
        lua_files = lua_files[: args.limit]
    if not lua_files:
        print(f"未找到 Lua 库: {args.irfile_dir}", file=sys.stderr)
        return 1

    results: List[Tuple[float, str, int]] = []
    for i, path in enumerate(lua_files):
        pulses = eval_lua_sample(path)
        if not pulses:
            continue
        sc = score_similarity(cap_sig, pulses)
        tid = os.path.basename(os.path.dirname(path))
        results.append((sc, tid, len(pulses)))
        if (i + 1) % 500 == 0:
            print(f"  已扫描 {i + 1}/{len(lua_files)}...", file=sys.stderr)

    results.sort(key=lambda x: x[0], reverse=True)
    print(f"\nTop {args.top} 最相似协议 ID:")
    for sc, tid, plen in results[: args.top]:
        print(f"  ID={tid:<8s} score={sc:6.2f} lua_len={plen} path={args.irfile_dir}/{tid}/origin.lua")
    return 0


if __name__ == "__main__":
    sys.exit(main())
