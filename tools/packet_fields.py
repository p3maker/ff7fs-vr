"""List the response fields each PK_* packet handler reads in the recovered Lua sources.

For every Lua file defining `function MyClass:PK_X( data ...)` (or `param`), collects every
`data.<field>` access in that file and classifies it as an array (`#data.f`, `data.f[ i ]`,
`ipairs( data.f )`) or a scalar. Over-approximates (fields of other handlers in the same file
can appear) but never misses a direct access, which is what crashes the client.

Usage:
    python tools/packet_fields.py PK_LOBBY_LOCKER_LOAD [PK_...]
    python tools/packet_fields.py --json > work/packet_fields.json
"""
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LUA_DIR = ROOT / "build" / "work_lua" / "orig"

HANDLER_RE = re.compile(r"function\s+\w+:(PK_[A-Z0-9_]+)\s*\(\s*(\w+)")


def collect():
    result = defaultdict(lambda: {"files": set(), "fields": {}})
    for path in LUA_DIR.rglob("*.lua"):
        src = path.read_text(encoding="utf-8", errors="replace")
        handlers = HANDLER_RE.findall(src)
        if not handlers:
            continue
        rel = path.relative_to(LUA_DIR).as_posix()
        for packet, var in handlers:
            entry = result[packet]
            entry["files"].add(rel)
            for v in {var, "data"}:
                for m in re.finditer(rf"\b{v}\.(\w+)", src):
                    field = m.group(1)
                    tail = src[m.end():m.end() + 3]
                    head = src[max(0, m.start() - 8):m.start()]
                    is_array = tail.lstrip().startswith("[") or head.rstrip().endswith("#") or "pairs(" in head.replace(" ", "")
                    prev = entry["fields"].get(field)
                    entry["fields"][field] = "array" if (is_array or prev == "array") else "scalar"
    return result


def main():
    data = collect()
    if "--json" in sys.argv:
        print(json.dumps({k: {"files": sorted(v["files"]), "fields": v["fields"]} for k, v in sorted(data.items())}, indent=1))
        return
    for packet in sys.argv[1:]:
        entry = data.get(packet)
        if not entry:
            print(f"{packet}: no handler found")
            continue
        print(f"{packet}  ({', '.join(sorted(entry['files']))})")
        for field, kind in sorted(entry["fields"].items()):
            print(f"   {kind:6} {field}")


if __name__ == "__main__":
    main()
