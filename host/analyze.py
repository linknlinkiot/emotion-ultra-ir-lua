#!/usr/bin/env python3
"""Analyze captured AC IR frames: timing clustering, bit/byte decode, diff matrix & checksums."""

import argparse
import json
import os
import statistics
import sys
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple


def trim_trailing_capture_gap(durations: List[int]) -> Tuple[List[int], int]:
    """Strip capture timeout end-gap (>= 80ms) at end of frame if present."""
    if len(durations) >= 2 and durations[-1] >= 80000:
        return list(durations[:-1]), int(durations[-1])
    return list(durations), 0


def cluster_1d(values: List[int], gap_ratio: float = 1.45, min_abs_gap: int = 180) -> List[int]:
    """Find cluster centers in sorted 1D timing values."""
    if not values:
        return []
    s = sorted(values)
    clusters: List[List[int]] = [[s[0]]]
    for v in s[1:]:
        prev_med = statistics.median(clusters[-1])
        if v > prev_med * gap_ratio and (v - prev_med) > min_abs_gap:
            clusters.append([v])
        else:
            clusters[-1].append(v)
    return [int(round(statistics.median(c))) for c in clusters]


def split_segments(durations: List[int], gap_threshold_us: int = 4000) -> List[Dict[str, Any]]:
    """Split alternating [mark, space, ...] stream into segments separated by long spaces."""
    trimmed, trailing_gap = trim_trailing_capture_gap(durations)
    segments: List[Dict[str, Any]] = []
    cur: List[int] = []
    i = 0
    while i < len(trimmed):
        mark = trimmed[i]
        space = trimmed[i + 1] if (i + 1) < len(trimmed) else 0
        if space >= gap_threshold_us and len(cur) >= 4:
            # End of a frame/segment: trailing mark + long gap
            segments.append({
                "pairs": list(zip(cur[0::2], cur[1::2])),
                "end_mark": mark,
                "end_space": space,
            })
            cur = []
        else:
            cur.append(mark)
            if (i + 1) < len(trimmed):
                cur.append(space)
        i += 2
    if cur:
        pairs = list(zip(cur[0::2], cur[1::2]))
        end_mark = cur[-1] if (len(cur) % 2 == 1) else 0
        segments.append({
            "pairs": pairs,
            "end_mark": end_mark,
            "end_space": trailing_gap,
        })
    return segments


def extract_segment_template(segments_across_samples: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Infer startup_code, bit_low, bit_high, end_code for a given segment index."""
    first_pairs = [s["pairs"][0] for s in segments_across_samples if s["pairs"]]
    body_pairs_all = [p for s in segments_across_samples for p in s["pairs"][1:]]

    # Determine if first pair is a distinct startup leader
    body_marks = [p[0] for p in body_pairs_all]
    body_spaces = [p[1] for p in body_pairs_all]
    med_body_mark = statistics.median(body_marks) if body_marks else 500
    med_body_space = statistics.median(body_spaces) if body_spaces else 500

    first_mark_med = statistics.median([p[0] for p in first_pairs])
    first_space_med = statistics.median([p[1] for p in first_pairs])
    has_startup = (
        first_mark_med > med_body_mark * 1.45
        or first_space_med > max(body_spaces or [0]) * 1.35
    )

    startup_code = None
    data_pairs_list: List[List[Tuple[int, int]]] = []
    if has_startup:
        startup_code = {
            "type": 0,  # IRDA_LEVEL_H2L
            "level0": int(round(first_mark_med)),
            "level0dt": max(150, int(round(first_mark_med * 0.12))),
            "level1": int(round(first_space_med)),
            "level1dt": max(150, int(round(first_space_med * 0.12))),
        }
        for s in segments_across_samples:
            data_pairs_list.append(s["pairs"][1:])
    else:
        for s in segments_across_samples:
            data_pairs_list.append(s["pairs"])

    all_data_marks = [m for pairs in data_pairs_list for (m, _) in pairs]
    all_data_spaces = [sp for pairs in data_pairs_list for (_, sp) in pairs]

    mark_clusters = cluster_1d(all_data_marks)
    space_clusters = cluster_1d(all_data_spaces)

    # Typical AC PWM: constant mark, 2 space clusters (low vs high)
    encoding = "space_pwm"
    if len(space_clusters) >= 2:
        mark_val = int(round(statistics.median(all_data_marks)))
        low_sp, high_sp = space_clusters[0], space_clusters[-1]
        bit_low = {"type": 0, "level0": mark_val, "level0dt": 200, "level1": low_sp, "level1dt": max(150, int(low_sp * 0.25))}
        bit_high = {"type": 0, "level0": mark_val, "level0dt": 200, "level1": high_sp, "level1dt": max(200, int(high_sp * 0.25))}
        thresh = (low_sp + high_sp) / 2.0
    elif len(mark_clusters) >= 2:
        encoding = "mark_pwm"
        sp_val = int(round(statistics.median(all_data_spaces)))
        low_mk, high_mk = mark_clusters[0], mark_clusters[-1]
        bit_low = {"type": 0, "level0": low_mk, "level0dt": max(150, int(low_mk * 0.25)), "level1": sp_val, "level1dt": 200}
        bit_high = {"type": 0, "level0": high_mk, "level0dt": max(200, int(high_mk * 0.25)), "level1": sp_val, "level1dt": 200}
        thresh = (low_mk + high_mk) / 2.0
    else:
        mark_val = mark_clusters[0] if mark_clusters else 500
        sp_val = space_clusters[0] if space_clusters else 500
        bit_low = {"type": 0, "level0": mark_val, "level0dt": 200, "level1": sp_val, "level1dt": 200}
        bit_high = {"type": 0, "level0": mark_val, "level0dt": 200, "level1": sp_val * 2, "level1dt": 300}
        thresh = sp_val * 1.5

    end_marks = [s["end_mark"] for s in segments_across_samples if s["end_mark"] > 0]
    end_spaces = [s["end_space"] for s in segments_across_samples if s["end_space"] > 0 and s["end_space"] < 80000]
    end_code = None
    if end_marks:
        em = int(round(statistics.median(end_marks)))
        es = int(round(statistics.median(end_spaces))) if end_spaces else 0
        end_code = {
            "type": 0,
            "level0": em,
            "level0dt": max(150, int(em * 0.25)),
            "level1": es,
            "level1dt": max(200, int(es * 0.15)) if es > 0 else 0,
        }

    bit_count = len(data_pairs_list[0]) if data_pairs_list else 0
    return {
        "encoding": encoding,
        "threshold_us": thresh,
        "has_startup": has_startup,
        "startup_code": startup_code,
        "bit_low": bit_low,
        "bit_high": bit_high,
        "end_code": end_code,
        "bit_count": bit_count,
    }


def decode_bits(pairs: List[Tuple[int, int]], tpl: Dict[str, Any]) -> List[int]:
    thresh = tpl["threshold_us"]
    if tpl["encoding"] == "mark_pwm":
        return [1 if m >= thresh else 0 for (m, _) in pairs]
    return [1 if sp >= thresh else 0 for (_, sp) in pairs]


def bits_to_bytes(bits: List[int], order: str = "lsb") -> List[int]:
    out: List[int] = []
    for i in range(0, len(bits), 8):
        chunk = bits[i : i + 8]
        val = 0
        for b_idx, b in enumerate(chunk):
            if b:
                if order == "lsb":
                    val |= 1 << b_idx
                else:
                    val |= 1 << (7 - b_idx)
        out.append(val)
    return out


def detect_checksum(byte_rows: List[List[int]]) -> List[Dict[str, Any]]:
    """Test common AC checksum relationships across decoded byte rows."""
    if not byte_rows or len(byte_rows[0]) < 3:
        return []
    n_bytes = len(byte_rows[0])
    if any(len(r) != n_bytes for r in byte_rows):
        return []

    findings: List[Dict[str, Any]] = []
    # Check byte complement pairs: B[i] + B[j] == 0xFF
    for i in range(n_bytes):
        for j in range(i + 1, n_bytes):
            if all((r[i] ^ r[j]) == 0xFF for r in byte_rows) and len({r[i] for r in byte_rows}) > 1:
                findings.append({"type": "complement_pair", "byte_a": i, "byte_b": j})

    # Check last byte formulas
    target_idx = n_bytes - 1
    if len({r[target_idx] for r in byte_rows}) > 1:
        # 1. sum(0..N-2) + offset == B[N-1] (mod 256)
        diffs_sum8 = {(r[target_idx] - sum(r[:-1])) & 0xFF for r in byte_rows}
        if len(diffs_sum8) == 1:
            findings.append({"type": "sum_u8", "target": target_idx, "start": 0, "end": target_idx - 1, "offset": next(iter(diffs_sum8))})

        # 2. Try subranges sum(start..target-1) + offset == B[target]
        if len(diffs_sum8) > 1:
            for s in range(1, target_idx):
                d = {(r[target_idx] - sum(r[s:target_idx])) & 0xFF for r in byte_rows}
                if len(d) == 1:
                    findings.append({"type": "sum_u8", "target": target_idx, "start": s, "end": target_idx - 1, "offset": next(iter(d))})
                    break

        # 3. xor(0..N-2) ^ offset == B[N-1]
        diffs_xor = {r[target_idx] ^ eval_xor(r[:-1]) for r in byte_rows}
        if len(diffs_xor) == 1:
            findings.append({"type": "xor_u8", "target": target_idx, "start": 0, "end": target_idx - 1, "offset": next(iter(diffs_xor))})

        # 4. Nibble sum on high/low nibble (common in Gree/Midea/TCL)
        low_nib_diffs = {((r[target_idx] & 0x0F) - sum((x & 0x0F) + ((x >> 4) & 0x0F) for x in r[:-1])) & 0x0F for r in byte_rows}
        if len(low_nib_diffs) == 1:
            findings.append({"type": "nibble_sum_low4", "target": target_idx, "offset": next(iter(low_nib_diffs))})

        high_nib_diffs = {(((r[target_idx] >> 4) & 0x0F) - sum((x & 0x0F) + ((x >> 4) & 0x0F) for x in r[:-1])) & 0x0F for r in byte_rows}
        if len(high_nib_diffs) == 1:
            findings.append({"type": "nibble_sum_high4", "target": target_idx, "offset": next(iter(high_nib_diffs))})

    return findings


def eval_xor(vals: List[int]) -> int:
    acc = 0
    for v in vals:
        acc ^= v
    return acc


def analyze_session(session: Dict[str, Any]) -> Dict[str, Any]:
    samples = session.get("samples") or []
    if not samples:
        raise ValueError("No samples found in session")

    freqs = [int(s["frame"]["freq_hz"]) for s in samples if s.get("frame", {}).get("freq_hz")]
    carrier_freq = int(round(statistics.median(freqs))) if freqs else 38000

    parsed_segments = [split_segments(s["frame"]["durations"]) for s in samples]
    seg_counts = {len(segs) for segs in parsed_segments}
    if len(seg_counts) != 1:
        # Keep most common segment count for primary analysis, report anomaly
        target_seg_count = max(seg_counts, key=lambda c: sum(1 for s in parsed_segments if len(s) == c))
    else:
        target_seg_count = next(iter(seg_counts))

    # Extract templates per segment index
    seg_templates: List[Dict[str, Any]] = []
    for seg_idx in range(target_seg_count):
        segs = [ps[seg_idx] for ps in parsed_segments if len(ps) > seg_idx]
        seg_templates.append(extract_segment_template(segs))

    # Decode every sample under both LSB and MSB
    decoded_samples: List[Dict[str, Any]] = []
    for s, segs in zip(samples, parsed_segments):
        seg_results = []
        for seg_idx, seg in enumerate(segs):
            if seg_idx >= len(seg_templates):
                break
            tpl = seg_templates[seg_idx]
            data_pairs = seg["pairs"][1:] if tpl["has_startup"] else seg["pairs"]
            bits = decode_bits(data_pairs, tpl)
            seg_results.append({
                "seg_idx": seg_idx,
                "bit_count": len(bits),
                "bits": "".join(str(b) for b in bits),
                "bytes_lsb": bits_to_bytes(bits, "lsb"),
                "bytes_msb": bits_to_bytes(bits, "msb"),
            })
        decoded_samples.append({
            "label": s.get("label"),
            "state": s.get("state"),
            "mode": s.get("mode"),
            "speed": s.get("speed"),
            "direct": s.get("direct"),
            "temperature": s.get("temperature"),
            "key": s.get("key"),
            "freq_hz": s["frame"].get("freq_hz", carrier_freq),
            "raw_count": len(s["frame"]["durations"]),
            "segments": seg_results,
        })

    # Choose primary data segment (usually the longest segment)
    primary_seg_idx = max(range(len(seg_templates)), key=lambda i: seg_templates[i]["bit_count"])

    # Score LSB vs MSB on primary segment using checksum + temperature smoothness
    order_scores: Dict[str, Any] = {}
    for order_key in ("bytes_lsb", "bytes_msb"):
        rows = [
            ds["segments"][primary_seg_idx][order_key]
            for ds in decoded_samples
            if len(ds["segments"]) > primary_seg_idx
        ]
        checksums = detect_checksum(rows)
        const_bytes = [
            b for b in range(len(rows[0])) if len({r[b] for r in rows}) == 1
        ] if rows else []
        var_bytes = [
            b for b in range(len(rows[0])) if len({r[b] for r in rows}) > 1
        ] if rows else []
        order_scores[order_key] = {
            "checksums": checksums,
            "const_bytes": const_bytes,
            "var_bytes": var_bytes,
            "score": len(checksums) * 10 + len(const_bytes),
        }

    preferred_order = "lsb" if order_scores["bytes_lsb"]["score"] >= order_scores["bytes_msb"]["score"] else "msb"
    pref_key = f"bytes_{preferred_order}"

    # Per-field byte/bit sensitivity analysis on primary segment
    field_effects: Dict[str, List[int]] = defaultdict(list)
    rows_pref = [ds["segments"][primary_seg_idx][pref_key] for ds in decoded_samples if len(ds["segments"]) > primary_seg_idx]
    byte_len = len(rows_pref[0]) if rows_pref else 0

    for field in ("state", "mode", "speed", "direct", "temperature", "key"):
        affected_bytes = set()
        # Group samples where other fields match (or compare against baseline_cool_1)
        by_others: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = defaultdict(list)
        other_fields = [f for f in ("state", "mode", "speed", "direct", "temperature") if f != field]
        for ds in decoded_samples:
            if ds.get(field) is None or len(ds["segments"]) <= primary_seg_idx:
                continue
            k = tuple(ds.get(of) for of in other_fields)
            by_others[k].append(ds)
        for group in by_others.values():
            if len({g.get(field) for g in group}) < 2:
                continue
            for bi in range(byte_len):
                vals = {g["segments"][primary_seg_idx][pref_key][bi] for g in group}
                if len(vals) > 1:
                    affected_bytes.add(bi)
        field_effects[field] = sorted(affected_bytes)

    return {
        "name": session.get("name"),
        "temp_min": session.get("temp_min", 16),
        "temp_max": session.get("temp_max", 30),
        "carrier_freq_hz": carrier_freq,
        "segment_counts_seen": sorted(seg_counts),
        "primary_segment_idx": primary_seg_idx,
        "preferred_bit_order": preferred_order,
        "segment_templates": seg_templates,
        "order_analysis": order_scores,
        "field_byte_effects": dict(field_effects),
        "decoded_samples": decoded_samples,
    }


def render_markdown_report(analysis: Dict[str, Any]) -> str:
    lines = [
        f"# 红外协议逆向分析报告: {analysis['name']}",
        "",
        f"- **载波频率**: `{analysis['carrier_freq_hz']} Hz`",
        f"- **分段数**: `{analysis['segment_counts_seen']}`（主数据段索引: `{analysis['primary_segment_idx']}`）",
        f"- **推荐位序**: `{analysis['preferred_bit_order'].upper()}`",
        "",
        "## 1. 分段时序模板",
        "",
    ]
    for idx, tpl in enumerate(analysis["segment_templates"]):
        lines.append(f"### Segment {idx} ({tpl['bit_count']} bits, {tpl['encoding']})")
        lines.append(f"- `startup_code`: `{tpl['startup_code']}`")
        lines.append(f"- `bit_low`: `{tpl['bit_low']}`")
        lines.append(f"- `bit_high`: `{tpl['bit_high']}`")
        lines.append(f"- `end_code`: `{tpl['end_code']}`")
        lines.append("")

    pref_key = f"bytes_{analysis['preferred_bit_order']}"
    oa = analysis["order_analysis"][pref_key]
    lines.extend([
        "## 2. 字节与校验分析",
        "",
        f"- **常量字节索引**: `{oa['const_bytes']}`",
        f"- **变化字节索引**: `{oa['var_bytes']}`",
        f"- **识别到的校验规则**: `{oa['checksums']}`",
        f"- **各参数影响字节**: `{analysis['field_byte_effects']}`",
        "",
        "## 3. 解码明细表",
        "",
        "| Label | S/M/Sp/D/T/K | 主数据段 Hex (" + analysis["preferred_bit_order"].upper() + ") |",
        "|---|---|---|",
    ])
    p_idx = analysis["primary_segment_idx"]
    for ds in analysis["decoded_samples"]:
        if len(ds["segments"]) <= p_idx:
            continue
        hex_str = " ".join(f"{b:02X}" for b in ds["segments"][p_idx][pref_key])
        meta = f"{ds.get('state')}/{ds.get('mode')}/{ds.get('speed')}/{ds.get('direct')}/{ds.get('temperature')}/{ds.get('key')}"
        lines.append(f"| `{ds['label']}` | `{meta}` | `{hex_str}` |")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Analyze captured AC IR session")
    ap.add_argument("--session", required=True, help="Path to captures/<name>/session.json")
    ap.add_argument("--out-dir", help="Output directory (defaults to session.json parent)")
    args = ap.parse_args()

    session = json.load(open(args.session, "r", encoding="utf-8"))
    analysis = analyze_session(session)

    out_dir = args.out_dir or os.path.dirname(os.path.abspath(args.session))
    os.makedirs(out_dir, exist_ok=True)
    analysis_path = os.path.join(out_dir, "analysis.json")
    report_path = os.path.join(out_dir, "report.md")

    with open(analysis_path, "w", encoding="utf-8") as f:
        json.dump(analysis, f, indent=2, ensure_ascii=False)
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(render_markdown_report(analysis))

    print(f"分析完成:\n  JSON: {analysis_path}\n  报告: {report_path}")
    oa = analysis["order_analysis"][f"bytes_{analysis['preferred_bit_order']}"]
    print(f"  推荐位序: {analysis['preferred_bit_order'].upper()}, 变化字节: {oa['var_bytes']}, 校验: {oa['checksums']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
