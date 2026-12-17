#!/usr/bin/env python3
"""End-to-end tests for analyze -> generate_lua -> verify using real irfile/origin.lua protocols."""

import json
import os
import random
import re
import struct
import subprocess
import sys
import tempfile
import unittest

HOST_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT_DIR = os.path.dirname(HOST_DIR)
sys.path.insert(0, HOST_DIR)

from analyze import analyze_session  # noqa: E402
from generate_decode_lua import (  # noqa: E402
    IR_PROTOCOL_SIZE,
    generate_decode_lua_source,
    sample_origin_lua,
)
from generate_lua import generate_lua_source  # noqa: E402
from verify import compare_waveforms, eval_lua_info, eval_lua_output  # noqa: E402

LUA_EVAL = os.path.join(HOST_DIR, "lua_runner", "lua_eval")
REF_1324 = "/Users/linknlink/dev/projects/ir_in_flash/irfile/1324/origin.lua"
REF_5851 = "/Users/linknlink/dev/projects/ir_in_flash/irfile/5851/origin.lua"
LANGDE_LUA = os.path.join(ROOT_DIR, "output", "朗得_小雪人", "origin.lua")
LANGDE_SESSION = os.path.join(ROOT_DIR, "output", "朗得_小雪人_session.json")
HESHAN_LUA = os.path.join(ROOT_DIR, "output", "合山", "origin.lua")
HESHAN_SESSION = os.path.join(ROOT_DIR, "output", "合山_session.json")


def parse_with_ir_protocol(decode_lua_src: str, durations: list) -> list:
    """Pure-Python mirror of esp32s3_4g ir_parse_durations() against ir_protocol words."""
    m = re.search(r"ir_protocol\s*=\s*\{([^}]+)\}", decode_lua_src)
    assert m is not None, "ir_protocol table not found"
    words = [int(x.strip()) for x in m.group(1).split(",") if x.strip()]
    assert len(words) == IR_PROTOCOL_SIZE // 4
    raw = struct.pack(f"<{len(words)}I", *words)
    size, _name, _rep, endian, _tf, pad_cnt = struct.unpack_from("<I24s25sB2xII", raw, 0)
    assert size == IR_PROTOCOL_SIZE

    def unpack_pattern(off: int):
        cnt = struct.unpack_from("<I", raw, off)[0]
        levels = [struct.unpack_from("<III", raw, off + 4 + 12 * i) for i in range(cnt)]
        return levels

    paddings = [unpack_pattern(64 + 100 * i) for i in range(pad_cnt)]
    bit_cnt = struct.unpack_from("<I", raw, 864)[0]
    bits = [unpack_pattern(868 + 100 * i) for i in range(bit_cnt)]
    comp_cnt = struct.unpack_from("<I", raw, 1268)[0]
    comps = [struct.unpack_from("<II", raw, 1272 + 8 * i) for i in range(comp_cnt)]

    def match_pat(idx: int, expected_lt: int, pat: list):
        for lv_type, dur, tol in pat:
            if lv_type != expected_lt:
                return None
            if idx >= len(durations):
                return None
            if abs(durations[idx] - dur) > tol:
                return None
            idx += 1
            expected_lt ^= 1
        return idx, expected_lt

    idx = 0
    lt = 0
    irdata = []
    for bc, idx_or_type in comps:
        if bc == 0:
            res = match_pat(idx, lt, paddings[idx_or_type])
            if res is None:
                return []
            idx, lt = res
            irdata.append(0)
        else:
            val = 0
            for j in range(bc):
                matched = False
                for bit_val, b_pat in enumerate(bits):
                    res = match_pat(idx, lt, b_pat)
                    if res is not None:
                        idx, lt = res
                        val |= (bit_val << j) if endian == 1 else (bit_val << (bc - 1 - j))
                        matched = True
                        break
                if not matched:
                    return []
            irdata.append(val)
    return irdata


def eval_lua_decode(decode_lua_path: str, irdata: list) -> dict:
    out = subprocess.check_output(
        [LUA_EVAL, decode_lua_path, "decode", *(str(x) for x in irdata)],
        timeout=3.0,
    )
    return json.loads(out.decode("utf-8"))


def simulate_capture_from_lua(lua_path: str, rng: random.Random) -> dict:
    info = eval_lua_info(lua_path)
    t_min = int(info.get("temp_min", 16))
    t_max = int(info.get("temp_max", 30))
    mid = (t_min + t_max) // 2

    plan = [
        ("baseline_cool_1", 1, 1, 0, 0, mid, 0),
        ("power_off", 0, 1, 0, 0, mid, 0),
        ("temp_min", 1, 1, 0, 0, t_min, 3),
        ("temp_min_1", 1, 1, 0, 0, t_min + 1, 3),
        ("temp_mid_1", 1, 1, 0, 0, mid + 1, 2),
        ("temp_max", 1, 1, 0, 0, t_max, 2),
        ("mode_auto", 1, 0, 0, 0, mid, 1),
        ("mode_humidity", 1, 2, 0, 0, mid, 1),
        ("mode_wind", 1, 3, 0, 0, mid, 1),
        ("mode_heat", 1, 4, 0, 0, mid, 1),
        ("speed_low", 1, 1, 1, 0, mid, 4),
        ("speed_mid", 1, 1, 2, 0, mid, 4),
        ("speed_high", 1, 1, 3, 0, mid, 4),
        ("direct_auto", 1, 1, 0, 1, mid, 5),
    ]
    samples = []
    for seq, (label, st, mo, sp, di, te, ky) in enumerate(plan, 1):
        res = eval_lua_output(lua_path, st, mo, sp, di, te, ky, 38000)
        # Apply realistic +-1.5% RX measurement jitter; RX replaces trailing space with 200ms end-gap
        jittered = [max(50, int(round(d * rng.uniform(0.985, 1.015)))) for d in res["pulses"]]
        if len(jittered) % 2 == 0:
            jittered[-1] = 200000
        else:
            jittered.append(200000)
        samples.append({
            "label": label,
            "state": st,
            "mode": mo,
            "speed": sp,
            "direct": di,
            "temperature": te,
            "key": ky,
            "frame": {
                "seq": seq,
                "freq_hz": 38000,
                "count": len(jittered),
                "durations": jittered,
            },
        })
    return {
        "name": os.path.basename(os.path.dirname(lua_path)),
        "temp_min": t_min,
        "temp_max": t_max,
        "samples": samples,
    }


class PipelineTest(unittest.TestCase):
    def _assert_roundtrip(self, ref_lua: str, check_generalization: bool = True) -> None:
        if not os.path.exists(ref_lua):
            self.skipTest(f"Missing reference {ref_lua}")
        rng = random.Random(42)
        session = simulate_capture_from_lua(ref_lua, rng)
        analysis = analyze_session(session)
        lua_code, _ = generate_lua_source(analysis)

        with tempfile.TemporaryDirectory() as tmp:
            gen_path = os.path.join(tmp, "origin.lua")
            with open(gen_path, "w", encoding="utf-8") as f:
                f.write(lua_code)

            gen_info = eval_lua_info(gen_path)
            self.assertEqual(gen_info["temp_min"], session["temp_min"])
            self.assertEqual(gen_info["temp_max"], session["temp_max"])

            for s in session["samples"]:
                res = eval_lua_output(
                    gen_path, s["state"], s["mode"], s["speed"], s["direct"], s["temperature"], s["key"], 38000
                )
                ok, detail = compare_waveforms(s["frame"]["durations"], res["pulses"], tol_pct=0.06)
                self.assertTrue(ok, f"{s['label']}: {detail}")

            if check_generalization:
                # Check uncaptured temperatures generalize accurately against ground-truth Lua
                for test_t in (19, 24, 29):
                    gt = eval_lua_output(ref_lua, 1, 1, 0, 0, test_t, 0, 38000)
                    gen = eval_lua_output(gen_path, 1, 1, 0, 0, test_t, 0, 38000)
                    ok, detail = compare_waveforms(gt["pulses"], gen["pulses"], tol_pct=0.05)
                    self.assertTrue(ok, f"Generalization temp={test_t}: {detail}")

    def test_1324_multiframe(self) -> None:
        self._assert_roundtrip(REF_1324, check_generalization=True)

    def test_5851_dualframe(self) -> None:
        self._assert_roundtrip(REF_5851, check_generalization=True)

    def test_decode_lua_from_origin_protocols(self) -> None:
        cases = [("朗得_小雪人", LANGDE_LUA), ("合山", HESHAN_LUA)]
        if os.path.exists(REF_1324):
            cases.append(("1324", REF_1324))
        if os.path.exists(REF_5851):
            cases.append(("5851", REF_5851))

        for name, origin_path in cases:
            if not os.path.exists(origin_path):
                continue
            with self.subTest(protocol=name):
                analysis = sample_origin_lua(origin_path)
                decode_src = generate_decode_lua_source(analysis)
                info = eval_lua_info(origin_path)
                with tempfile.TemporaryDirectory() as tmp:
                    dec_path = os.path.join(tmp, "decode.lua")
                    with open(dec_path, "w", encoding="utf-8") as f:
                        f.write(decode_src)
                    for st in info.get("status", [0, 1]):
                        for mo in info.get("mode", [1]):
                            for sp in info.get("speed", [0]):
                                for te in (info["temp_min"], (info["temp_min"] + info["temp_max"]) // 2, info["temp_max"]):
                                    res = eval_lua_output(origin_path, st, mo, sp, info["direct"][0], te, 0, 38000)
                                    irdata = parse_with_ir_protocol(decode_src, res["pulses"])
                                    self.assertTrue(len(irdata) > 0, f"{name}: ir_protocol failed to match")
                                    dec = eval_lua_decode(dec_path, irdata)
                                    self.assertEqual(dec["state"], st)
                                    if st == 1:
                                        self.assertEqual(dec["mode"], mo)
                                        if name != "1324" or mo not in (2, 3):
                                            self.assertEqual(dec["temperature"], te)
                                        if name != "1324" or mo != 2:
                                            self.assertEqual(dec["speed"], sp)

    def test_langde_captured_session_decode(self) -> None:
        if not (os.path.exists(LANGDE_LUA) and os.path.exists(LANGDE_SESSION)):
            self.skipTest("Missing 朗得_小雪人 files")
        analysis = sample_origin_lua(LANGDE_LUA)
        decode_src = generate_decode_lua_source(analysis)
        with open(LANGDE_SESSION, "r", encoding="utf-8") as sf:
            session = json.load(sf)
        with tempfile.TemporaryDirectory() as tmp:
            dec_path = os.path.join(tmp, "decode.lua")
            with open(dec_path, "w", encoding="utf-8") as f:
                f.write(decode_src)
            for s in session["samples"]:
                irdata = parse_with_ir_protocol(decode_src, s["frame"]["durations"])
                self.assertEqual(len(irdata), 10, s["label"])
                dec = eval_lua_decode(dec_path, irdata)
                self.assertIn(dec["state"], (0, 1), s["label"])
                self.assertIn(dec["mode"], (0, 1, 3, 4), s["label"])
                self.assertIn(dec["speed"], (0, 1, 3), s["label"])
                self.assertGreaterEqual(dec["temperature"], 16, s["label"])
                self.assertLessEqual(dec["temperature"], 30, s["label"])

    def test_heshan_captured_session_decode(self) -> None:
        if not (os.path.exists(HESHAN_LUA) and os.path.exists(HESHAN_SESSION)):
            self.skipTest("Missing 合山 files")
        analysis = sample_origin_lua(HESHAN_LUA)
        decode_src = generate_decode_lua_source(analysis)
        with open(HESHAN_SESSION, "r", encoding="utf-8") as sf:
            session = json.load(sf)
        with tempfile.TemporaryDirectory() as tmp:
            dec_path = os.path.join(tmp, "decode.lua")
            with open(dec_path, "w", encoding="utf-8") as f:
                f.write(decode_src)
            for s in session["samples"]:
                irdata = parse_with_ir_protocol(decode_src, s["frame"]["durations"])
                self.assertEqual(len(irdata), 6, s["label"])
                dec = eval_lua_decode(dec_path, irdata)
                self.assertEqual(dec["state"], s["state"], s["label"])
                self.assertEqual(dec["mode"], s["mode"], s["label"])
                self.assertEqual(dec["speed"], s["speed"], s["label"])
                self.assertEqual(dec["direct"], s["direct"], s["label"])
                self.assertEqual(dec["temperature"], s["temperature"], s["label"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
