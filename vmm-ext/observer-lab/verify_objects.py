#!/usr/bin/env python3
"""Inspect actual BPF instructions, without requiring pyelftools or llvm-objdump."""

from pathlib import Path
import json
import struct
import sys

HERE = Path(__file__).resolve().parent


def functions(path):
    b = path.read_bytes()
    if b[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", b, 18)[0] != 247:
        raise ValueError(f"{path} is not an ELF64 little-endian BPF object")
    off = struct.unpack_from("<Q", b, 40)[0]
    size, count, shstr = struct.unpack_from("<HHH", b, 58)
    sections = [struct.unpack_from("<IIQQQQIIQQ", b, off + i * size) for i in range(count)]

    def content(i):
        s = sections[i]
        return b[s[4] : s[4] + s[5]]

    def name(i, start):
        return content(i)[start:].split(b"\0", 1)[0].decode()

    if ".BTF" not in [name(shstr, s[0]) for s in sections]:
        raise ValueError(f"{path} is missing BTF")
    result = {}
    for i, s in enumerate(sections):
        if s[1] != 2:
            continue
        for n, info, _, idx, offset, length in struct.iter_unpack("<IBBHQQ", content(i)):
            if info & 15 != 2 or not idx:
                continue
            fn = name(s[6], n)
            if not fn.startswith("on_"):
                continue
            ins = content(idx)[offset : offset + length]
            calls = [
                imm
                for op, regs, _, imm in struct.iter_unpack("<BBhi", ins)
                if op == 0x85 and regs >> 4 == 0
            ]
            result[fn] = {
                "section": name(shstr, sections[idx][0]),
                "insns": len(ins) // 8,
                "clock": calls.count(5),
                "lookup": calls.count(1),
                "calls": calls,
            }
    return result


def check(root):
    out = {}
    sites = {
        "on_kick",
        "on_pop_ret",
        "on_submit_r",
        "on_submit_w",
        "on_done",
        "on_push",
        "on_notify",
    }
    for line in (HERE / "profiles.tsv").read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        tag, kind, _, extra = line.split()
        info = functions(root / (tag + ".bpf.o"))
        expected = sites if kind != "MQ" else {"on_pop_in", "on_pop_ret", "on_push"}
        if set(info) != expected:
            raise ValueError((tag, "sites", list(info)))
        for fn, d in info.items():
            if d["section"] != ("uretprobe" if fn == "on_pop_ret" else "uprobe"):
                raise ValueError((tag, fn, d))
            micro = {"EMPTY": [], "CLOCK_ONLY": [5], "HIT": [5, 1], "MISS": [5, 1]}
            if kind in micro and d["calls"] != micro[kind]:
                raise ValueError((tag, fn, "helper calls changed", d))
            if kind.startswith("COUNT_"):
                if d["clock"] != 1 or d["lookup"] < (1 if kind == "COUNT_CLOCK" else 2):
                    raise ValueError((tag, fn, "missing companion work", d))
            if fn == "on_pop_ret" and kind in ("COUNT", "HIST", "CAPTURE", "RING"):
                if d["clock"] != int(extra) + (kind != "COUNT"):
                    raise ValueError((tag, "wrong work dose", d))
        out[tag] = info
    (root / "objects.json").write_text(json.dumps(out, indent=2) + "\n")
    print(f"PASS: {len(out)} objects. All sites, helper sequences and work doses verified.")
    return out


if __name__ == "__main__":
    check(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / ".build")
