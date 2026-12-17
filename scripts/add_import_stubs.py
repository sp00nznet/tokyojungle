#!/usr/bin/env python3
"""Add the ELF's firmware-import thunks to the lifter's function list.

Every call to a firmware import goes through a 32-byte `.sceStub.text` thunk:

    li   r12,lo ; oris r12,r12,hi ; lwz r12,disp(r12)   # import slot
    std  r2,40(r1) ; lwz r0,0(r12) ; lwz r2,4(r12) ; mtctr r0 ; bctr

The title's runtime resolves each import slot (src/import_resolver.h,
src/hle_imports.h) and identifies the import by the slot-derived CTR, so these
thunks must be lifted as real functions. The current find_functions stops at
the end of .text, before the thunks. The lifter then derives its code window
from the last function end and emits every `bl` to a thunk as a comment
(`/* bl -> non-code ... */`), silently dropping the import call.

This pass reads the import table through ps3recomp's own loader
(proc_prx_param -> libstub descriptors) and checks every thunk word against the
pattern above. Each thunk is added as one standalone 0x20-byte function. It
refuses to change anything if a thunk does not match, if a thunk's slot lies
outside .data, or if an existing function overlaps a thunk.
No generated source is edited here; the lifter must be rerun.
"""
import argparse
import json
import os
import struct
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
THUNK_SIZE = 0x20
FIXED_TAIL = (0xF8410028, 0x800C0000, 0x804C0004, 0x7C0903A6, 0x4E800420)


def tools_dir():
    env = os.environ.get("PS3RECOMP_TOOLS")
    return Path(env) if env else PROJECT.parent / "ps3recomp" / "tools"


def load_imports(elf_path):
    sys.path.insert(0, str(tools_dir()))
    from elf_parser import ELFFile
    from ppu_loader import parse_imports
    elf = ELFFile(str(elf_path))
    elf.load()
    return parse_imports(elf)


def segments(data):
    phoff = struct.unpack_from(">Q", data, 32)[0]
    entsize, count = struct.unpack_from(">HH", data, 54)
    result = []
    for index in range(count):
        kind, flags, offset, address, _, size, memsize, _ = struct.unpack_from(
            ">IIQQQQQQ", data, phoff + index * entsize)
        if kind == 1 and size:
            result.append((address, size, offset, flags, memsize))
    return result


def thunk_slot(words):
    """Return the import slot a verified thunk reads, else raise ValueError."""
    li, oris, lwz = words[:3]
    if li >> 16 != 0x3980 or oris >> 16 != 0x658C or lwz >> 16 != 0x818C:
        raise ValueError("unexpected thunk address materialisation")
    if tuple(words[3:]) != FIXED_TAIL:
        raise ValueError("unexpected thunk dispatch tail")
    base = ((oris & 0xFFFF) << 16) + struct.unpack(">h", struct.pack(">H", li & 0xFFFF))[0]
    return (base + struct.unpack(">h", struct.pack(">H", lwz & 0xFFFF))[0]) & 0xFFFFFFFF


def thunk_functions(elf_path, imports=None):
    data = Path(elf_path).read_bytes()
    segs = segments(data)
    code = [s for s in segs if s[3] & 1]
    writable = [s for s in segs if s[3] & 2 and not s[3] & 1]
    if len(code) != 1 or not writable:
        raise ValueError("expected one executable and one writable PT_LOAD")
    imports = load_imports(elf_path) if imports is None else imports
    stubs = {}
    for entry in imports:
        stub = int(str(entry["stub"]), 0)
        address, size, offset = code[0][:3]
        if not (address <= stub and stub + THUNK_SIZE <= address + size) or stub & 3:
            raise ValueError("import thunk %08X outside executable segment" % stub)
        words = struct.unpack_from(">8I", data, offset + stub - address)
        slot = thunk_slot(words)
        if not any(a <= slot < a + m for a, _, _, _, m in writable):
            raise ValueError("import thunk %08X slot %08X outside data" % (stub, slot))
        if stub in stubs and stubs[stub] != slot:
            raise ValueError("conflicting import thunk %08X" % stub)
        stubs[stub] = slot
    starts = sorted(stubs)
    for left, right in zip(starts, starts[1:]):
        if right - left < THUNK_SIZE:
            raise ValueError("overlapping import thunks %08X/%08X" % (left, right))
    return stubs


def merge(functions, stubs):
    ranges = [(int(f["start"], 16), int(f["end"], 16)) for f in functions]
    existing = {start for start, _ in ranges}
    added = []
    for stub in sorted(stubs):
        end = stub + THUNK_SIZE
        if stub in existing:
            match = [r for r in ranges if r[0] == stub]
            if match != [(stub, end)]:
                raise ValueError("existing function at thunk %08X has another extent" % stub)
            continue
        for start, stop in ranges:
            if start < end and stub < stop:
                raise ValueError("function %08X-%08X overlaps import thunk %08X" %
                                 (start, stop, stub))
        added.append({"start": "0x%08X" % stub, "end": "0x%08X" % end})
    merged = functions + added
    merged.sort(key=lambda f: int(f["start"], 16))
    return merged, len(added)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--in", dest="inp", default=str(PROJECT / "generated/functions_with_opds.json"))
    parser.add_argument("--out", default=str(PROJECT / "generated/functions_with_imports.json"))
    parser.add_argument("--elf", default=str(PROJECT / "input/EBOOT.ELF"))
    args = parser.parse_args()
    functions = json.loads(Path(args.inp).read_text())
    stubs = thunk_functions(args.elf)
    merged, added = merge(functions, stubs)
    Path(args.out).write_text(json.dumps(merged, indent=2) + "\n")
    print("import thunks: %d verified, %d added, %d already present; "
          "range %08X..%08X; wrote %d functions to %s" %
          (len(stubs), added, len(stubs) - added, min(stubs),
           max(stubs) + THUNK_SIZE, len(merged), args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
