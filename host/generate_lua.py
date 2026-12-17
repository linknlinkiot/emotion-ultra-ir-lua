#!/usr/bin/env python3
"""Generate standard origin.lua (matching ir_in_flash/irfile format) from analysis.json."""

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_DIR = os.path.join(ROOT_DIR, "output")


def try_fit_temp_formula(pairs: List[Tuple[int, int]], mask: int) -> Optional[Tuple[int, int]]:
    """Try fitting (val & mask) == (base + step * temp) & mask."""
    if len(pairs) < 2:
        return None
    for step in range(-32, 33):
        if step == 0:
            continue
        bases = {((v & mask) - step * t) & mask for t, v in pairs}
        if len(bases) == 1:
            return next(iter(bases)), step
    return None


def synthesize_byte_expr(
    byte_idx: int,
    samples: List[Dict[str, Any]],
    seg_idx: int,
    bit_order_key: str,
    checksums: List[Dict[str, Any]],
) -> Tuple[List[str], bool]:
    """Return Lua code lines setting `data[byte_idx]` and whether synthesis is exact."""
    # 1. Checksum rule first
    for cs in checksums:
        if cs.get("type") == "complement_pair" and cs.get("byte_b") == byte_idx:
            a = cs["byte_a"]
            return [f"\tdata[{byte_idx}] = (~data[{a}]) & 0xff"], True
        if cs.get("target") == byte_idx:
            ctype = cs["type"]
            if ctype == "sum_u8":
                s, e, off = cs["start"], cs["end"], cs["offset"]
                return [
                    f"\tlocal sum_{byte_idx} = {off}",
                    f"\tfor i={s}, {e} do sum_{byte_idx} = sum_{byte_idx} + data[i] end",
                    f"\tdata[{byte_idx}] = sum_{byte_idx} & 0xff",
                ], True
            if ctype == "xor_u8":
                s, e, off = cs["start"], cs["end"], cs["offset"]
                return [
                    f"\tlocal xor_{byte_idx} = {off}",
                    f"\tfor i={s}, {e} do xor_{byte_idx} = xor_{byte_idx} ~ data[i] end",
                    f"\tdata[{byte_idx}] = xor_{byte_idx} & 0xff",
                ], True

    vals = [s["segments"][seg_idx][bit_order_key][byte_idx] for s in samples]
    if len(set(vals)) == 1:
        return [f"\tdata[{byte_idx}] = 0x{vals[0]:02x}"], True

    # 2. Try single-field direct mapping
    for field in ("state", "mode", "speed", "direct", "temperature", "key"):
        mapping: Dict[int, int] = {}
        ok = True
        for s, v in zip(samples, vals):
            fv = s.get(field)
            if fv is None:
                ok = False
                break
            if fv in mapping and mapping[fv] != v:
                ok = False
                break
            mapping[int(fv)] = v
        if ok and len(mapping) >= 2:
            if field == "temperature":
                fit = try_fit_temp_formula(sorted(mapping.items()), 0xFF)
                if fit is not None:
                    base, step = fit
                    return [f"\tdata[{byte_idx}] = ({base} + ({step}) * temperature) & 0xff"], True
            lines = []
            items = sorted(mapping.items())
            for idx, (k, v) in enumerate(items):
                kw = "if" if idx == 0 else "elseif"
                lines.append(f"\t{kw} ({field} == {k}) then")
                lines.append(f"\t\tdata[{byte_idx}] = 0x{v:02x}")
            lines.append(f"\telse")
            lines.append(f"\t\tdata[{byte_idx}] = 0x{items[0][1]:02x}")
            lines.append("\tend")
            return lines, True

    # 3. Try bit-disjoint decomposition across (state, mode, speed, direct, temperature)
    # Find bits that vary with temperature vs other discrete fields
    # Baseline = first sample with cool(1) / state(1) if present
    base_sample = next(
        (s for s in samples if s.get("state") == 1 and s.get("mode") == 1),
        samples[0],
    )
    base_val = base_sample["segments"][seg_idx][bit_order_key][byte_idx]

    # Identify bits affected solely by temperature in cool mode
    cool_temp_samples = [
        (int(s["temperature"]), s["segments"][seg_idx][bit_order_key][byte_idx])
        for s in samples
        if s.get("state") == 1 and s.get("mode") == 1 and s.get("temperature") is not None
        and s.get("speed") == base_sample.get("speed") and s.get("direct") == base_sample.get("direct")
    ]
    temp_bitmask = 0
    if len({t for t, _ in cool_temp_samples}) >= 2:
        all_t_vals = [v for _, v in cool_temp_samples]
        for bit in range(8):
            if len({(v >> bit) & 1 for v in all_t_vals}) > 1:
                temp_bitmask |= (1 << bit)

    if temp_bitmask != 0:
        fit = try_fit_temp_formula(cool_temp_samples, temp_bitmask)
        if fit is not None:
            t_base, t_step = fit
            rem_mask = (~temp_bitmask) & 0xFF

            def eval_temp_part(t: int) -> int:
                return (t_base + t_step * t) & temp_bitmask

            # Check if any modes (e.g. humidity/wind) override the entire byte to a constant
            normal_samples = []
            mode_overrides: Dict[int, int] = {}
            by_mode: Dict[int, List[Tuple[Dict[str, Any], int]]] = {}
            for s, v in zip(samples, vals):
                m = s.get("mode")
                if m is not None:
                    by_mode.setdefault(int(m), []).append((s, v))
            for m, items in by_mode.items():
                # Does this mode have constant value that disagrees with temperature formula?
                m_vals = {v for _, v in items}
                if len(m_vals) == 1:
                    only_v = next(iter(m_vals))
                    # Check if the temperature formula predicts something different for any item
                    if any(
                        s.get("temperature") is not None
                        and (only_v & temp_bitmask) != eval_temp_part(int(s["temperature"]))
                        for s, _ in items
                    ):
                        mode_overrides[m] = only_v
                        continue
                normal_samples.extend(items)

            if not normal_samples:
                normal_samples = list(zip(samples, vals))

            rem_vals_norm = [v & rem_mask for _, v in normal_samples]
            if len(set(rem_vals_norm)) == 1:
                const_part = rem_vals_norm[0]
                # Verify 100% against all samples before accepting
                all_ok = True
                for s, v in zip(samples, vals):
                    m = s.get("mode")
                    if m is not None and int(m) in mode_overrides:
                        pred = mode_overrides[int(m)]
                    else:
                        t = int(s.get("temperature") or 26)
                        pred = (const_part | eval_temp_part(t)) & 0xFF
                    if pred != v:
                        all_ok = False
                        break
                if all_ok:
                    expr = f"(0x{const_part:02x} | (({t_base} + ({t_step}) * temperature) & 0x{temp_bitmask:02x})) & 0xff"
                    if not mode_overrides:
                        return [f"\tdata[{byte_idx}] = {expr}"], True
                    lines = []
                    for idx, (mk, mv) in enumerate(sorted(mode_overrides.items())):
                        kw = "if" if idx == 0 else "elseif"
                        lines.append(f"\t{kw} (mode == {mk}) then")
                        lines.append(f"\t\tdata[{byte_idx}] = 0x{mv:02x}")
                    lines.append("\telse")
                    lines.append(f"\t\tdata[{byte_idx}] = {expr}")
                    lines.append("\tend")
                    return lines, True

            # Check if remaining bits on normal_samples depend on a single discrete field
            for field in ("state", "mode", "speed", "direct", "key"):
                fmap: Dict[int, int] = {}
                ok = True
                for s, rv in zip([s for s, _ in normal_samples], rem_vals_norm):
                    fv = s.get(field)
                    if fv is None or (int(fv) in fmap and fmap[int(fv)] != rv):
                        ok = False
                        break
                    fmap[int(fv)] = rv
                if ok and fmap:
                    all_ok = True
                    for s, v in zip(samples, vals):
                        m = s.get("mode")
                        if m is not None and int(m) in mode_overrides:
                            pred = mode_overrides[int(m)]
                        else:
                            t = int(s.get("temperature") or 26)
                            rv = fmap.get(int(s[field]), rem_vals_norm[0])
                            pred = (rv | eval_temp_part(t)) & 0xFF
                        if pred != v:
                            all_ok = False
                            break
                    if all_ok:
                        lines = []
                        indent = "\t"
                        if mode_overrides:
                            for idx, (mk, mv) in enumerate(sorted(mode_overrides.items())):
                                kw = "if" if idx == 0 else "elseif"
                                lines.append(f"\t{kw} (mode == {mk}) then")
                                lines.append(f"\t\tdata[{byte_idx}] = 0x{mv:02x}")
                            lines.append("\telse")
                            indent = "\t\t"
                        lines.append(f"{indent}local rem_{byte_idx} = 0x{rem_vals_norm[0]:02x}")
                        items = sorted(fmap.items())
                        for idx, (k, v) in enumerate(items):
                            kw = "if" if idx == 0 else "elseif"
                            lines.append(f"{indent}{kw} ({field} == {k}) then rem_{byte_idx} = 0x{v:02x}")
                        lines.append(f"{indent}end")
                        lines.append(
                            f"{indent}data[{byte_idx}] = (rem_{byte_idx} | (({t_base} + ({t_step}) * temperature) & 0x{temp_bitmask:02x})) & 0xff"
                        )
                        if mode_overrides:
                            lines.append("\tend")
                        return lines, True

    # 4. Exact-state lookup fallback keyed by (state, mode, speed, direct, temperature)
    # Guarantees 100% accuracy on all captured states and flags for manual review
    lines = [f"\t-- TODO: 字节 {byte_idx} 存在多字段耦合，使用已采样状态查找表 + 默认值 0x{base_val:02x}"]
    seen_keys = set()
    first = True
    for s, v in zip(samples, vals):
        k = (s.get("state"), s.get("mode"), s.get("speed"), s.get("direct"), s.get("temperature"))
        if None in k or k in seen_keys:
            continue
        seen_keys.add(k)
        kw = "if" if first else "elseif"
        first = False
        cond = (
            f"state == {k[0]} and mode == {k[1]} and speed == {k[2]} "
            f"and direct == {k[3]} and temperature == {k[4]}"
        )
        lines.append(f"\t{kw} ({cond}) then")
        lines.append(f"\t\tdata[{byte_idx}] = 0x{v:02x}")
    if not first:
        lines.append("\telse")
        lines.append(f"\t\tdata[{byte_idx}] = 0x{base_val:02x}")
        lines.append("\tend")
    else:
        lines.append(f"\tdata[{byte_idx}] = 0x{base_val:02x}")
    return lines, False


def format_logic_table(name: str, obj: Dict[str, Any]) -> str:
    return (
        f"local {name} = {{}}\n"
        f'{name}["type"] = irda_level_e["IRDA_LEVEL_H2L"]\n'
        f'{name}["level0"] = {int(obj["level0"])}\n'
        f'{name}["level0dt"] = {int(obj["level0dt"])}\n'
        f'{name}["level1"] = {int(obj["level1"])}\n'
        f'{name}["level1dt"] = {int(obj["level1dt"])}\n'
    )


def generate_lua_source(analysis: Dict[str, Any], spec: Optional[Dict[str, Any]] = None) -> Tuple[str, List[int]]:
    spec = spec or {}
    temp_min = int(spec.get("temp_min", analysis.get("temp_min", 16)))
    temp_max = int(spec.get("temp_max", analysis.get("temp_max", 30)))
    freq_default = int(spec.get("carrier_freq_hz", analysis.get("carrier_freq_hz", 38000)))
    templates = analysis["segment_templates"]
    samples = analysis["decoded_samples"]
    p_idx = int(analysis["primary_segment_idx"])
    # Always generate using LSB byte arrays so irda_merge_data_frame matches irfile/*/origin.lua
    bit_order_key = "bytes_lsb"
    checksums = analysis["order_analysis"][bit_order_key]["checksums"]

    # Filter samples that match primary segment structure
    valid_samples = [s for s in samples if len(s.get("segments", [])) == len(templates)]
    if not valid_samples:
        valid_samples = [s for s in samples if len(s.get("segments", [])) > p_idx]

    # Inspect observed states/modes/speeds/directs for rmac_information
    obs_status = sorted({int(s["state"]) for s in valid_samples if s.get("state") is not None}) or [0, 1]
    obs_mode = sorted({int(s["mode"]) for s in valid_samples if s.get("mode") is not None}) or [0, 1, 2, 3, 4]
    obs_speed = sorted({int(s["speed"]) for s in valid_samples if s.get("speed") is not None}) or [0, 1, 2, 3]
    obs_direct = sorted({int(s["direct"]) for s in valid_samples if s.get("direct") is not None}) or [0, 1]

    info_json = json.dumps({
        "temp_min": temp_min,
        "temp_max": temp_max,
        "status": spec.get("status", obs_status),
        "mode": spec.get("mode", obs_mode),
        "speed": spec.get("speed", obs_speed),
        "direct": spec.get("direct", obs_direct),
    }, separators=(",", ":"))

    out: List[str] = [
        f"-- Generated by ac-ir-lua-studio for {analysis.get('name', 'custom_ac')}",
        f"-- Carrier frequency observed: {freq_default} Hz",
        "irda_key = {}",
        'irda_key["switch"] = 0',
        'irda_key["mode"] = 1',
        'irda_key["tempadd"] = 2',
        'irda_key["tempsub"] = 3',
        'irda_key["speed"] = 4',
        'irda_key["direct"] = 5',
        "",
        "local irda_mode = {}",
        'irda_mode["auto"] = 0',
        'irda_mode["cool"] = 1',
        'irda_mode["humidity"] = 2',
        'irda_mode["wind"] = 3',
        'irda_mode["heat"] = 4',
        "",
        "local irda_state = {}",
        'irda_state["close"] = 0',
        'irda_state["open"] = 1',
        "",
        "local irda_speed = {}",
        'irda_speed["auto"] = 0',
        'irda_speed["low"] = 1',
        'irda_speed["middle"] = 2',
        'irda_speed["high"] = 3',
        "",
        "local irda_direct = {}",
        'irda_direct["fix"] = 0',
        'irda_direct["auto"] = 1',
        "",
        "local irda_level_e = {}",
        'irda_level_e["IRDA_LEVEL_H2L"] = 0',
        'irda_level_e["IRDA_LEVEL_L2H"] = 1',
        "",
    ]

    for idx, tpl in enumerate(templates):
        out.append(f"local data_stream_bit_{idx} = ({int(tpl['bit_count'])})")
    out.append("")

    for idx, tpl in enumerate(templates):
        if tpl.get("startup_code"):
            out.append(format_logic_table(f"startup_code_{idx}", tpl["startup_code"]))
        if tpl.get("end_code"):
            out.append(format_logic_table(f"end_code_{idx}", tpl["end_code"]))
        out.append(format_logic_table(f"bit_low_{idx}", tpl["bit_low"]))
        out.append(format_logic_table(f"bit_high_{idx}", tpl["bit_high"]))

    out.extend([
        "function irda_bit_switch( input )",
        "\tlocal output = 0x00",
        "\tfor i=0, 7 do",
        "\t\tif ( (input & ( 0x01 << i )) ~= 0 ) then",
        "\t\t\toutput = output | ( 0x01 << ( 8 - i - 1 ) )",
        "\t\tend",
        "\tend",
        "\treturn (output & 0xff)",
        "end",
        "",
        "function irda_add_level( pulse, level, len, result )",
        "\tif ( ( len & 0x01 ) == level ) then",
        "\t\tresult[len - 1] = result[len - 1] + pulse",
        "\telse",
        "\t\tresult[len] = pulse",
        "\tend",
        "\treturn len + 1, result",
        "end",
        "",
        "function irda_merge_basic_logic( len, result, bit )",
        '\tif ( bit["type"] == irda_level_e["IRDA_LEVEL_H2L"] ) then',
        '\t\tlen, result = irda_add_level(bit["level0"], 1, len, result)',
        '\t\tif (bit["level1"] ~= 0) then',
        '\t\t\tlen, result = irda_add_level(bit["level1"], 0, len, result)',
        "\t\tend",
        "\telse",
        '\t\tlen, result = irda_add_level(bit["level0"], 0, len, result)',
        '\t\tif (bit["level1"] ~= 0) then',
        '\t\t\tlen, result = irda_add_level(bit["level1"], 1, len, result)',
        "\t\tend",
        "\tend",
        "\treturn len, result",
        "end",
        "",
        "function irda_merge_data_frame( len, result, data, bit0, bit1, bit_count )",
        "\tlocal count = bit_count - 1",
        "\tfor i=0, count do",
        "\t\tif ( ( data[i >> 3] & ( 0x01 << ( i & 0x07 ) ) ) ~= 0 ) then",
        "\t\t\tlen, result = irda_merge_basic_logic(len, result, bit1)",
        "\t\telse",
        "\t\t\tlen, result = irda_merge_basic_logic(len, result, bit0)",
        "\t\tend",
        "\tend",
        "\treturn len, result",
        "end",
        "",
        "function irda_frame_local2network( len, result, freq )",
        "\tlocal tab_temp = {}",
        "\ttab_temp[1] = freq",
        "\ttab_temp[2] = len",
        "\tfor i=0, len-1 do",
        "\t\ttab_temp[3+i] = tonumber(result[i])",
        "\tend",
        "\treturn tab_temp",
        "end",
        "",
        "function rmac_output( state, mode, speed, direct, temperature, key, freq )",
        "\tlocal len = 0",
        "\tlocal result = {}",
        f"\tlocal use_freq = freq or {freq_default}",
        "\tif (use_freq == 0) then use_freq = " + str(freq_default) + " end",
    ])

    fallback_bytes: List[int] = []
    for seg_idx, tpl in enumerate(templates):
        out.append(f"\tlocal data_{seg_idx} = {{}}")
        if seg_idx != p_idx:
            # Non-primary segment: emit bytes from first sample (or synthesize if varying)
            seg_bytes_list = [s["segments"][seg_idx][bit_order_key] for s in valid_samples]
            n_b = len(seg_bytes_list[0])
            for bi in range(n_b):
                vals = [r[bi] for r in seg_bytes_list]
                if len(set(vals)) == 1:
                    out.append(f"\tdata_{seg_idx}[{bi}] = 0x{vals[0]:02x}")
                else:
                    out.append(f"\t-- Segment {seg_idx} byte {bi} varies; using first sample 0x{vals[0]:02x}")
                    out.append(f"\tdata_{seg_idx}[{bi}] = 0x{vals[0]:02x}")
        else:
            n_b = len(valid_samples[0]["segments"][seg_idx][bit_order_key])
            # Synthesize non-checksum bytes first, checksum bytes after
            cs_targets = {cs["target"] for cs in checksums if "target" in cs}
            cs_targets.update(cs["byte_b"] for cs in checksums if cs.get("type") == "complement_pair")
            order = [bi for bi in range(n_b) if bi not in cs_targets] + [bi for bi in range(n_b) if bi in cs_targets]
            byte_blocks: Dict[int, List[str]] = {}
            for bi in order:
                lines, exact = synthesize_byte_expr(bi, valid_samples, seg_idx, bit_order_key, checksums)
                # Rename `data[` to `data_<seg_idx>[`
                renamed = [ln.replace("data[", f"data_{seg_idx}[") for ln in lines]
                byte_blocks[bi] = renamed
                if not exact:
                    fallback_bytes.append(bi)
            for bi in order:
                out.extend(byte_blocks[bi])

        out.append("")
        if tpl.get("startup_code"):
            out.append(f"\tlen, result = irda_merge_basic_logic(len, result, startup_code_{seg_idx})")
        out.append(
            f"\tlen, result = irda_merge_data_frame(len, result, data_{seg_idx}, "
            f"bit_low_{seg_idx}, bit_high_{seg_idx}, data_stream_bit_{seg_idx})"
        )
        if tpl.get("end_code"):
            out.append(f"\tlen, result = irda_merge_basic_logic(len, result, end_code_{seg_idx})")
        out.append("")

    out.extend([
        "\treturn irda_frame_local2network(len, result, use_freq)",
        "end",
        "",
        "function rmac_information()",
        f"\treturn {json.dumps(info_json)}",
        "end",
        "",
    ])
    return "\n".join(out), fallback_bytes


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate origin.lua from analysis.json")
    ap.add_argument("--analysis", required=True, help="Path to captures/<name>/analysis.json")
    ap.add_argument("--spec", help="Optional spec.json overrides")
    ap.add_argument("--out", help="Output Lua file path (default: output/<name>/origin.lua)")
    ap.add_argument("--with-decode", action="store_true", help="Also generate esp32s3_4g-compatible decode.lua")
    args = ap.parse_args()

    analysis = json.load(open(args.analysis, "r", encoding="utf-8"))
    spec = json.load(open(args.spec, "r", encoding="utf-8")) if args.spec else None

    lua_code, fallback_bytes = generate_lua_source(analysis, spec=spec)
    out_path = args.out or os.path.join(OUTPUT_DIR, analysis["name"], "origin.lua")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(lua_code)

    print(f"已生成 Lua 脚本: {out_path}")
    if fallback_bytes:
        print(f"提示: 字节 {fallback_bytes} 存在多字段耦合，已回退为状态查找表；请结合 report.md 确认或补充采样。")

    if args.with_decode:
        from generate_decode_lua import generate_decode_lua_source

        decode_code = generate_decode_lua_source(analysis)
        decode_path = os.path.join(os.path.dirname(os.path.abspath(out_path)), "decode.lua")
        with open(decode_path, "w", encoding="utf-8") as f:
            f.write(decode_code)
        print(f"已生成 esp32s3_4g 反解码脚本: {decode_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
