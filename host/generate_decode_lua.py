#!/usr/bin/env python3
"""Generate esp32s3_4g-compatible decode.lua (ir_protocol + get_air_paras) from analysis.json or origin.lua."""

import argparse
import json
import os
import struct
import sys
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

HOST_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(HOST_DIR)
OUTPUT_DIR = os.path.join(ROOT_DIR, "output")

from analyze import analyze_session  # noqa: E402
from verify import eval_lua_info, eval_lua_output  # noqa: E402

# Constants matching esp32s3_4g/main/test/lua_ir/_ir_parse/inc/ir_types.h (IR_4_AC)
IR_PROTOCOL_SIZE = 1512
IR_PROTOCOL_NAME_LEN = 24
IR_REPEAT_NAME_LEN = 25
IR_PADDING_SIZE = 8
IR_BIT_SIZE = 4
IR_PATTERN_SIZE = 8
IR_COMPONENT_SIZE = 30

LT_HIGH = 0
LT_LOW = 1
BE_HF = 0
BE_LF = 1
CT_DATA = 2
IREND = 0xFF


def _pack_pattern(levels: List[Tuple[int, int, int]]) -> bytes:
    """Pack one IR_PATTERN (100 bytes: uint32 count + 8 * (type, duration, tol))."""
    if len(levels) > IR_PATTERN_SIZE:
        raise ValueError(f"IR_PATTERN exceeds max {IR_PATTERN_SIZE} levels: {len(levels)}")
    padded = list(levels) + [(0, 0, 0)] * (IR_PATTERN_SIZE - len(levels))
    if len(levels) < IR_PATTERN_SIZE:
        # Place IREND sentinel on the first unused IR_LEVEL slot for ir_load_protocols()
        padded[len(levels)] = (IREND, 0, 0)
    parts: List[bytes] = [struct.pack("<I", len(levels))]
    for lv_type, dur, tol in padded:
        parts.append(struct.pack("<III", int(lv_type), int(dur), int(tol)))
    return b"".join(parts)


def _pack_sentinel_pattern() -> bytes:
    """Pack an unused IR_PATTERN slot starting with IREND (255)."""
    return struct.pack("<I", IREND) + b"\x00" * 96


def pack_ir_protocol(
    name: str,
    templates: List[Dict[str, Any]],
    primary_seg_idx: int,
    endian: int = BE_LF,
) -> Tuple[List[int], List[Tuple[int, int, int]]]:
    """Serialize IR_PROTOCOL struct (1512 bytes = 378 uint32 words) and return component map.

    Returns (words_378, component_map) where component_map lists
    (seg_idx, 1_based_irdata_idx, bit_count) for each CT_DATA component.
    """
    if not templates:
        raise ValueError("No segment templates provided")

    p_tpl = templates[primary_seg_idx]
    low_mk = int(p_tpl["bit_low"]["level0"])
    low_sp = int(p_tpl["bit_low"]["level1"])
    high_mk = int(p_tpl["bit_high"]["level0"])
    high_sp = int(p_tpl["bit_high"]["level1"])

    if p_tpl["encoding"] == "mark_pwm":
        mk_tol = min(max(220, int(max(low_mk, high_mk) * 0.30)), max(120, int(abs(high_mk - low_mk) * 0.42)))
        sp_tol = max(220, int(max(low_sp, high_sp) * 0.45))
        bit0_levels = [(LT_HIGH, low_mk, mk_tol), (LT_LOW, low_sp, sp_tol)]
        bit1_levels = [(LT_HIGH, high_mk, mk_tol), (LT_LOW, high_sp, sp_tol)]
    else:
        mk_tol = max(220, int(max(low_mk, high_mk) * 0.45))
        sp_tol = min(max(220, int(max(low_sp, high_sp) * 0.30)), max(120, int(abs(high_sp - low_sp) * 0.42)))
        bit0_levels = [(LT_HIGH, low_mk, mk_tol), (LT_LOW, low_sp, sp_tol)]
        bit1_levels = [(LT_HIGH, high_mk, mk_tol), (LT_LOW, high_sp, sp_tol)]

    paddings: List[Tuple[Tuple[int, int, int], ...]] = []
    components: List[Tuple[int, int]] = []  # (bitCount, index_or_type)
    component_map: List[Tuple[int, int, int]] = []  # (seg_idx, 1-based irdata idx, bit_count)

    def add_padding(levels: List[Tuple[int, int, int]]) -> int:
        key = tuple((int(t), int(d), int(tol)) for t, d, tol in levels)
        # Merge near-identical paddings (e.g. startup leaders across segments)
        for idx, existing in enumerate(paddings):
            if len(existing) == len(key) and all(
                e[0] == k[0] and abs(e[1] - k[1]) <= max(80, int(e[1] * 0.04)) and e[2] == k[2]
                for e, k in zip(existing, key)
            ):
                return idx
        if len(paddings) >= IR_PADDING_SIZE:
            raise ValueError(f"Protocol needs more than {IR_PADDING_SIZE} paddings")
        paddings.append(key)
        return len(paddings) - 1

    last_seg = len(templates) - 1
    for seg_idx, tpl in enumerate(templates):
        if tpl.get("has_startup") and tpl.get("startup_code"):
            sc = tpl["startup_code"]
            s_mk = int(sc["level0"])
            s_sp = int(sc["level1"])
            pad_idx = add_padding([
                (LT_HIGH, s_mk, max(400, int(s_mk * 0.15))),
                (LT_LOW, s_sp, max(300, int(s_sp * 0.18))),
            ])
            components.append((0, pad_idx))

        rem = int(tpl["bit_count"])
        while rem > 0:
            chunk = min(32, rem)
            components.append((chunk, CT_DATA))
            component_map.append((seg_idx, len(components), chunk))
            rem -= chunk

        if tpl.get("end_code"):
            ec = tpl["end_code"]
            e_mk = int(ec["level0"])
            e_sp = int(ec["level1"])
            e_mk_tol = max(250, int(e_mk * 0.40))
            if seg_idx < last_seg and e_sp > 0:
                pad_idx = add_padding([
                    (LT_HIGH, e_mk, e_mk_tol),
                    (LT_LOW, e_sp, max(2000, int(e_sp * 0.25))),
                ])
            else:
                # Single-level stop mark accepts both odd raw arrays and trailing RX timeout gaps
                pad_idx = add_padding([(LT_HIGH, e_mk, e_mk_tol)])
            components.append((0, pad_idx))

    if len(components) > IR_COMPONENT_SIZE:
        raise ValueError(f"Protocol needs {len(components)} components (max {IR_COMPONENT_SIZE})")

    ascii_name = "".join(ch for ch in name.upper() if ch.isascii() and (ch.isalnum() or ch in "_-")).strip("_-")
    if not ascii_name:
        ascii_name = "CUSTOM_AC"
    name_bytes = ascii_name.encode("ascii")[: IR_PROTOCOL_NAME_LEN - 1]
    header = struct.pack(
        "<I24s25sB2xII",
        IR_PROTOCOL_SIZE,
        name_bytes,
        b"",
        endian,
        0xFFFFFFFF,
        len(paddings),
    )

    pad_bytes = b"".join(_pack_pattern(list(p)) for p in paddings)
    for idx in range(len(paddings), IR_PADDING_SIZE):
        pad_bytes += _pack_sentinel_pattern() if idx == len(paddings) else _pack_pattern([])

    bits_list = [bit0_levels, bit1_levels]
    bit_bytes = struct.pack("<I", len(bits_list))
    bit_bytes += b"".join(_pack_pattern(b) for b in bits_list)
    for idx in range(len(bits_list), IR_BIT_SIZE):
        bit_bytes += _pack_sentinel_pattern() if idx == len(bits_list) else _pack_pattern([])

    comp_bytes = struct.pack("<I", len(components))
    for bc, idx_or_type in components:
        comp_bytes += struct.pack("<II", bc, idx_or_type)
    for idx in range(len(components), IR_COMPONENT_SIZE):
        comp_bytes += struct.pack("<II", IREND if idx == len(components) else 0, 0)

    raw = header + pad_bytes + bit_bytes + comp_bytes
    if len(raw) != IR_PROTOCOL_SIZE:
        raise AssertionError(f"Internal struct size mismatch: {len(raw)} != {IR_PROTOCOL_SIZE}")

    words = list(struct.unpack(f"<{IR_PROTOCOL_SIZE // 4}I", raw))
    return words, component_map


def sample_origin_lua(lua_path: str) -> Dict[str, Any]:
    """Evaluate origin.lua over orthogonal + mode-coupled grid to capture ground-truth analysis."""
    info = eval_lua_info(lua_path)
    t_min = int(info.get("temp_min", 16))
    t_max = int(info.get("temp_max", 30))
    statuses = [int(x) for x in info.get("status", [0, 1])] or [0, 1]
    modes = [int(x) for x in info.get("mode", [0, 1, 2, 3, 4])] or [1]
    speeds = [int(x) for x in info.get("speed", [0, 1, 2, 3])] or [0]
    directs = [int(x) for x in info.get("direct", [0, 1])] or [0]

    mid_t = (t_min + t_max) // 2
    base_m = 1 if 1 in modes else modes[0]
    base_sp = speeds[0]
    base_d = directs[0]

    queries = set()
    for st in statuses:
        queries.add((st, base_m, base_sp, base_d, mid_t))
        if st == 0:
            # Also sample off with another temp/mode to detect whether off carries state
            queries.add((0, modes[-1], speeds[-1], directs[-1], t_min))
    for m in modes:
        for t in range(t_min, t_max + 1):
            queries.add((1, m, base_sp, base_d, t))
        for sp in speeds:
            queries.add((1, m, sp, base_d, mid_t))
    for sp in speeds:
        for d in directs:
            queries.add((1, base_m, sp, d, mid_t))

    samples = []
    freq = 38000
    for seq, (st, mo, sp, di, te) in enumerate(sorted(queries), 1):
        res = eval_lua_output(lua_path, st, mo, sp, di, te, 0, freq)
        samples.append({
            "label": f"s{st}_m{mo}_sp{sp}_d{di}_t{te}",
            "state": st,
            "mode": mo,
            "speed": sp,
            "direct": di,
            "temperature": te,
            "key": 0,
            "frame": {
                "seq": seq,
                "freq_hz": int(res.get("freq") or freq),
                "count": len(res["pulses"]),
                "durations": res["pulses"],
            },
        })

    session = {
        "name": os.path.basename(os.path.dirname(os.path.abspath(lua_path))) or "custom_ac",
        "temp_min": t_min,
        "temp_max": t_max,
        "samples": samples,
    }
    return analyze_session(session)


def _find_single_mask_mapping(
    rows: List[Tuple[Dict[str, int], List[int]]],
    field: str,
    indices: List[int],
) -> Optional[Tuple[int, int, Dict[int, int]]]:
    """Find minimal-popcount (byte_idx, mask) that maps (bytes[bi] & mask) -> field uniquely."""
    if not indices:
        return None
    n_bytes = len(rows[0][1])
    var_bytes = [bi for bi in range(n_bytes) if len({rows[i][1][bi] for i in indices}) > 1]
    target_vals = {rows[i][0][field] for i in indices}

    best: Optional[Tuple[int, int, int, int, Dict[int, int]]] = None
    for bi in var_bytes:
        for mask in range(1, 256):
            mapping: Dict[int, int] = {}
            ok = True
            for i in indices:
                fv = rows[i][0][field]
                v = rows[i][1][bi] & mask
                if v in mapping and mapping[v] != fv:
                    ok = False
                    break
                mapping[v] = fv
            if ok and len(set(mapping.values())) == len(target_vals):
                score = (bin(mask).count("1"), len(mapping), bi)
                if best is None or score < best[:3]:
                    best = (*score, bi, mask, mapping)
    if best is None:
        return None
    return best[3], best[4], best[5]


def _non_frozen_indices(
    rows: List[Tuple[Dict[str, int], List[int]]],
    field: str,
    indices: List[int],
) -> List[int]:
    """Exclude modes in which changing `field` (with other fields fixed) never changes bytes."""
    by_mode: Dict[int, List[int]] = defaultdict(list)
    for i in indices:
        by_mode[rows[i][0]["mode"]].append(i)

    other_keys = [k for k in ("state", "mode", "speed", "direct", "temperature") if k != field]
    kept: List[int] = []
    for mo_indices in by_mode.values():
        by_others: Dict[Tuple[int, ...], List[int]] = defaultdict(list)
        for i in mo_indices:
            by_others[tuple(rows[i][0][ok] for ok in other_keys)].append(i)
        varies_in_mode = False
        has_multi_vals = False
        for grp in by_others.values():
            if len({rows[i][0][field] for i in grp}) > 1:
                has_multi_vals = True
                if len({tuple(rows[i][1]) for i in grp}) > 1:
                    varies_in_mode = True
                    break
        if not has_multi_vals or varies_in_mode:
            kept.extend(mo_indices)
    return kept


def _infer_field_decoder(
    rows: List[Tuple[Dict[str, int], List[int]]],
    field: str,
    indices: List[int],
    default_val: int,
) -> Dict[str, Any]:
    """Infer decoder rule (const / mask_map / tuple_map) for one AC parameter."""
    if not indices:
        return {"kind": "const", "value": default_val}

    uniq_f = sorted({rows[i][0][field] for i in indices})
    if len(uniq_f) == 1:
        return {"kind": "const", "value": uniq_f[0]}

    # Check if field is completely ignored by protocol bytes (e.g. direct on swingless remotes)
    by_others: Dict[Tuple[int, ...], set] = defaultdict(set)
    other_keys = [k for k in ("state", "mode", "speed", "direct", "temperature") if k != field]
    for i in indices:
        k = tuple(rows[i][0][ok] for ok in other_keys)
        by_others[k].add(tuple(rows[i][1]))
    if all(len(bset) == 1 for bset in by_others.values()):
        return {"kind": "const", "value": default_val}

    direct_fit = _find_single_mask_mapping(rows, field, indices)
    if direct_fit is not None:
        bi, mask, mapping = direct_fit
        return {"kind": "mask_map", "byte_idx": bi, "mask": mask, "mapping": mapping, "fallback": None}

    # Try excluding modes where this field is frozen (e.g. Daikin humidity freezes speed/temp)
    if field != "mode":
        nf_indices = _non_frozen_indices(rows, field, indices)
        if nf_indices and len(nf_indices) < len(indices):
            nf_fit = _find_single_mask_mapping(rows, field, nf_indices)
            if nf_fit is not None:
                bi, mask, mapping = nf_fit
                # Use most common value in frozen modes or default_val as fallback
                frozen_vals = [rows[i][0][field] for i in indices if i not in set(nf_indices)]
                fb = default_val if field == "temperature" else min(frozen_vals) if frozen_vals else default_val
                return {"kind": "mask_map", "byte_idx": bi, "mask": mask, "mapping": mapping, "fallback": fb}

    # Multi-byte fallback over minimal varying bytes
    n_bytes = len(rows[0][1])
    var_bytes = [bi for bi in range(n_bytes) if len({rows[i][1][bi] for i in indices}) > 1]
    key_bytes: List[int] = []
    for bi in var_bytes:
        cand = key_bytes + [bi]
        table: Dict[Tuple[int, ...], int] = {}
        ok = True
        for i in indices:
            key = tuple(rows[i][1][c] for c in cand)
            if key in table and table[key] != rows[i][0][field]:
                ok = False
                break
            table[key] = rows[i][0][field]
        key_bytes = cand
        if ok:
            return {"kind": "tuple_map", "byte_indices": key_bytes, "table": table, "fallback": default_val}

    # If still conflicting (e.g. non-primary segment carries field), use full primary-seg table
    table = {}
    for i in indices:
        key = tuple(rows[i][1][c] for c in var_bytes)
        table.setdefault(key, rows[i][0][field])
    return {"kind": "tuple_map", "byte_indices": var_bytes, "table": table, "fallback": default_val}


def _emit_field_lua(var_name: str, rule: Dict[str, Any], indent: str = "\t") -> List[str]:
    kind = rule["kind"]
    if kind == "const":
        return [f"{indent}{var_name} = {int(rule['value'])}"]

    if kind == "mask_map":
        bi = rule["byte_idx"]
        mask = rule["mask"]
        mapping: Dict[int, int] = rule["mapping"]
        fb = rule.get("fallback")
        tbl = f"t_{var_name}"
        lines = [f"{indent}local {tbl} = {{}}"]
        for k, v in sorted(mapping.items()):
            lines.append(f"{indent}{tbl}[0x{k:02X}] = {int(v)}")
        lines.append(f"{indent}local v_{var_name} = b[{bi}] & 0x{mask:02X}")
        lines.append(f"{indent}if ({tbl}[v_{var_name}] ~= nil) then")
        lines.append(f"{indent}\t{var_name} = {tbl}[v_{var_name}]")
        if fb is not None:
            lines.append(f"{indent}else")
            lines.append(f"{indent}\t{var_name} = {int(fb)}")
        lines.append(f"{indent}end")
        return lines

    # tuple_map
    bis: List[int] = rule["byte_indices"]
    table: Dict[Tuple[int, ...], int] = rule["table"]
    fb = rule.get("fallback")
    lines = []
    for idx, (k_tup, v) in enumerate(sorted(table.items())):
        kw = "if" if idx == 0 else "elseif"
        cond = " and ".join(f"b[{bi}] == 0x{kv:02X}" for bi, kv in zip(bis, k_tup))
        lines.append(f"{indent}{kw} ({cond}) then")
        lines.append(f"{indent}\t{var_name} = {int(v)}")
    if table:
        if fb is not None:
            lines.append(f"{indent}else")
            lines.append(f"{indent}\t{var_name} = {int(fb)}")
        lines.append(f"{indent}end")
    else:
        lines.append(f"{indent}{var_name} = {int(fb if fb is not None else -1)}")
    return lines


def generate_decode_lua_source(
    analysis: Dict[str, Any],
    extra_session: Optional[Dict[str, Any]] = None,
) -> str:
    """Build complete decode.lua source (ir_protocol + get_air_paras) from analysis dict."""
    name = analysis.get("name") or "custom_ac"
    templates = analysis["segment_templates"]
    p_idx = int(analysis["primary_segment_idx"])
    samples = analysis["decoded_samples"]
    valid_samples = [
        s for s in samples
        if len(s.get("segments", [])) == len(templates)
        and all(s.get(f) is not None for f in ("state", "mode", "speed", "direct", "temperature"))
    ]
    if not valid_samples:
        raise ValueError("No valid decoded samples available to synthesize get_air_paras")

    words, comp_map = pack_ir_protocol(name, templates, p_idx, endian=BE_LF)
    total_components = max(c_idx for _, c_idx, _ in comp_map) + (1 if templates[-1].get("end_code") else 0)
    # Count exact total components by checking segments length
    # Wait: pack_ir_protocol stores exact count at word index 313 in struct (or derive from templates)
    comp_count = sum(
        (1 if t.get("has_startup") and t.get("startup_code") else 0)
        + ((int(t["bit_count"]) + 31) // 32)
        + (1 if t.get("end_code") else 0)
        for t in templates
    )

    p_comps = [(c_idx, bc) for (seg_i, c_idx, bc) in comp_map if seg_i == p_idx]
    if any(bc % 8 != 0 for _, bc in p_comps):
        raise ValueError("Primary segment bit counts must be byte-aligned (multiple of 8)")

    rows: List[Tuple[Dict[str, int], List[int]]] = [
        (
            {k: int(s[k]) for k in ("state", "mode", "speed", "direct", "temperature")},
            list(s["segments"][p_idx]["bytes_lsb"]),
        )
        for s in valid_samples
    ]
    n_bytes = len(rows[0][1])

    # Identify constant prefix / checksum on primary segment
    const_bytes = [bi for bi in range(n_bytes) if len({r[1][bi] for r in rows}) == 1]
    checksums = analysis.get("order_analysis", {}).get("bytes_lsb", {}).get("checksums", [])
    header_checks = [bi for bi in const_bytes if bi < (2 if checksums else 4)]

    # Check if extra_session reveals a checksum delta on a constant byte (e.g. S1[3]=0xC7 in 朗得_小雪人)
    checksum_quirks: List[Tuple[int, int, int]] = []  # (byte_idx, alt_val, sum_delta)
    if extra_session and checksums:
        extra_analysis = analyze_session(extra_session)
        for cs in checksums:
            if cs.get("type") != "sum_u8":
                continue
            s_i, e_i, off, tgt = cs["start"], cs["end"], cs["offset"], cs["target"]
            for es in extra_analysis.get("decoded_samples", []):
                if len(es.get("segments", [])) <= p_idx:
                    continue
                eb = es["segments"][p_idx]["bytes_lsb"]
                if len(eb) != n_bytes:
                    continue
                calc = (off + sum(eb[s_i : e_i + 1])) & 0xFF
                delta = (eb[tgt] - calc) & 0xFF
                if delta != 0:
                    for bi in const_bytes:
                        if s_i <= bi <= e_i and ((rows[0][1][bi] - eb[bi]) & 0xFF) == delta:
                            q = (bi, eb[bi], delta)
                            if q not in checksum_quirks:
                                checksum_quirks.append(q)

    all_idx = list(range(len(rows)))
    on_idx = [i for i, (m, _) in enumerate(rows) if m["state"] == 1]
    off_idx = [i for i, (m, _) in enumerate(rows) if m["state"] == 0]
    off_carries_fields = len({tuple(rows[i][1]) for i in off_idx}) > 1

    state_rule = _infer_field_decoder(rows, "state", all_idx, 1)
    active_idx = all_idx if off_carries_fields else (on_idx or all_idx)
    mid_t = (int(analysis.get("temp_min", 16)) + int(analysis.get("temp_max", 30))) // 2
    mode_rule = _infer_field_decoder(rows, "mode", active_idx, 1)
    speed_rule = _infer_field_decoder(rows, "speed", active_idx, 0)
    direct_rule = _infer_field_decoder(rows, "direct", active_idx, 0)
    temp_rule = _infer_field_decoder(rows, "temperature", active_idx, mid_t)

    lines: List[str] = [
        f"-- Auto-generated esp32s3_4g decoder for {name}",
        f"-- Protocol: {name.upper()} | BE_LF | components={comp_count} | primary_seg={p_idx} ({n_bytes} bytes)",
        "",
        "ir_protocol = {",
        "\t" + ", ".join(str(w) for w in words),
        "}",
        "",
        "function get_air_paras(...)",
        "\tlocal irdata = {...}",
        "\tlocal state = -1",
        "\tlocal mode = -1",
        "\tlocal wind_speed = -1",
        "\tlocal wind_direct = -1",
        "\tlocal temperature = -1",
        "",
        f"\tif (#irdata ~= {comp_count}) then",
        "\t\treturn state, mode, wind_speed, wind_direct, temperature",
        "\tend",
        "",
        "\tlocal b = {}",
    ]

    byte_pos = 0
    for c_idx, bc in p_comps:
        n_c_bytes = bc // 8
        for k in range(n_c_bytes):
            lines.append(f"\tb[{byte_pos}] = (irdata[{c_idx}] >> {k * 8}) & 0xFF")
            byte_pos += 1

    if header_checks:
        cond = " or ".join(f"b[{bi}] ~= 0x{rows[0][1][bi]:02X}" for bi in header_checks)
        lines.extend([
            "",
            f"\tif ({cond}) then",
            "\t\treturn state, mode, wind_speed, wind_direct, temperature",
            "\tend",
        ])

    for cs in checksums:
        ctype = cs.get("type")
        if ctype == "sum_u8":
            s_i, e_i, off, tgt = cs["start"], cs["end"], cs["offset"], cs["target"]
            lines.extend([
                "",
                f"\tlocal chk_sum = {off}",
                f"\tfor i = {s_i}, {e_i} do chk_sum = chk_sum + b[i] end",
                f"\tif ((chk_sum & 0xFF) ~= b[{tgt}]) then",
            ])
            if checksum_quirks:
                q_cond = " or ".join(
                    f"(b[{q_bi}] == 0x{q_alt:02X} and ((chk_sum + 0x{q_delta:02X}) & 0xFF) == b[{tgt}])"
                    for q_bi, q_alt, q_delta in checksum_quirks
                )
                lines.extend([
                    f"\t\tif not ({q_cond}) then",
                    "\t\t\treturn state, mode, wind_speed, wind_direct, temperature",
                    "\t\tend",
                ])
            else:
                lines.append("\t\treturn state, mode, wind_speed, wind_direct, temperature")
            lines.append("\tend")
        elif ctype == "xor_u8":
            s_i, e_i, off, tgt = cs["start"], cs["end"], cs["offset"], cs["target"]
            lines.extend([
                "",
                f"\tlocal chk_xor = {off}",
                f"\tfor i = {s_i}, {e_i} do chk_xor = chk_xor ~ b[i] end",
                f"\tif ((chk_xor & 0xFF) ~= b[{tgt}]) then",
                "\t\treturn state, mode, wind_speed, wind_direct, temperature",
                "\tend",
            ])
        elif ctype == "complement_pair":
            a_i, b_i = cs["byte_a"], cs["byte_b"]
            lines.extend([
                "",
                f"\tif (((b[{a_i}] ~ b[{b_i}]) & 0xFF) ~= 0xFF) then",
                "\t\treturn state, mode, wind_speed, wind_direct, temperature",
                "\tend",
            ])

    lines.append("")
    lines.extend(_emit_field_lua("state", state_rule))
    lines.extend([
        "\tif (state == -1) then",
        "\t\treturn state, mode, wind_speed, wind_direct, temperature",
        "\tend",
    ])
    if not off_carries_fields:
        lines.extend([
            "\tif (state == 0) then",
            "\t\treturn state, mode, wind_speed, wind_direct, temperature",
            "\tend",
        ])

    lines.append("")
    lines.extend(_emit_field_lua("mode", mode_rule))
    lines.append("")
    lines.extend(_emit_field_lua("wind_speed", speed_rule))
    lines.append("")
    lines.extend(_emit_field_lua("wind_direct", direct_rule))
    lines.append("")
    lines.extend(_emit_field_lua("temperature", temp_rule))
    lines.extend([
        "",
        "\treturn state, mode, wind_speed, wind_direct, temperature",
        "end",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate esp32s3_4g-compatible decode.lua")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--lua", help="Path to existing origin.lua (evaluated via lua_eval)")
    src.add_argument("--analysis", help="Path to captures/<name>/analysis.json")
    ap.add_argument("--session", help="Optional session.json to detect real-world checksum quirks")
    ap.add_argument("--out", help="Output decode.lua path (default: output/<name>/decode.lua)")
    args = ap.parse_args()

    if args.lua:
        analysis = sample_origin_lua(args.lua)
        default_out = os.path.join(os.path.dirname(os.path.abspath(args.lua)), "decode.lua")
    else:
        analysis = json.load(open(args.analysis, "r", encoding="utf-8"))
        default_out = os.path.join(OUTPUT_DIR, analysis["name"], "decode.lua")

    extra_session = json.load(open(args.session, "r", encoding="utf-8")) if args.session else None
    code = generate_decode_lua_source(analysis, extra_session=extra_session)
    out_path = args.out or default_out
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(code)

    print(f"已生成 esp32s3_4g 反解码脚本: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
