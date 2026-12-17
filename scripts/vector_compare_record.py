"""Restore VMX floating compare Rc effects without relifting game code.

The manifest is derived from the verified original ELF. Every comparison,
including non-record forms, must retain its function, order, and operands.
Only the missing CR6 side effect is appended; vector results are unchanged.

Each verified input has its own manifest. vector_compare_record.json is the
US reference. Another release's manifest (--make-manifest with that ELF) is
derived from its own instruction words. Every entry must then map one-to-one
onto the reference entry with the same ordinal, operation, registers and
record bit, at the PC and owner given by input_identity's verified bands.
"""
import argparse
import bisect
import collections
import hashlib
import json
from pathlib import Path
import re
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import input_identity as identity

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path(__file__).with_name("vector_compare_record.json")
ELF_SHA256 = identity.US_NPUA80523_SHA256
MANIFESTS = {
    identity.US.sha256: MANIFEST,
    identity.EU.sha256: Path(__file__).with_name("vector_compare_record.eu-npea00275.json"),
}
OPCODES = {198: "==", 454: ">=", 710: ">"}
TOTAL = 578
EXPECTED = {"==": 423, ">=": 19, ">": 136}
EXPECTED_RECORD = {"==": 48, ">=": 19, ">": 105}
FUNC_RE = re.compile(rb"(?m)^void func_([0-9A-F]{8})\(ppu_context\* ctx\) \{")
CMP_RE = re.compile(
    rb"(?m)^[ \t]*(?P<body>\{ float a\[4\],b\[4\]; "
    rb"ppu_vldf4\(&ctx->vr\[(?P<a>\d+)\],a\); "
    rb"ppu_vldf4\(&ctx->vr\[(?P<b>\d+)\],b\); "
    rb"uint32_t\* d=\(uint32_t\*\)&ctx->vr\[(?P<d>\d+)\]; "
    rb"for\(int i=0;i<4;i\+\+\) d\[i\]=a\[i\](?P<op>==|>=|>)b\[i\]\?~0u:0; \})"
    rb"(?P<tail>[^\r\n]*)"
)


def collect_sources(files):
    sources, sites = {}, []
    for path in sorted(map(Path, files)):
        data = path.read_bytes()
        sources[path] = data
        functions = list(FUNC_RE.finditer(data))
        positions = [match.start() for match in functions]
        ordinal = collections.Counter()
        for match in CMP_RE.finditer(data):
            index = bisect.bisect_right(positions, match.start()) - 1
            if index < 0:
                raise ValueError("vector compare outside generated function")
            function = functions[index][1].decode()
            signature = [function, ordinal[function], match["op"].decode(),
                         int(match["d"]), int(match["a"]), int(match["b"])]
            ordinal[function] += 1
            sites.append((path, match, signature))
    return sources, sites


def record_suffix(vd, pc):
    return (
        " { const uint32_t* m=(const uint32_t*)&ctx->vr[%d]; "
        "uint32_t all=m[0]&m[1]&m[2]&m[3]; "
        "uint32_t any=m[0]|m[1]|m[2]|m[3]; "
        "ctx->cr=(ctx->cr&~0xF0u)|(all==0xFFFFFFFFu?0x80u:0u)|(any==0?0x20u:0u); "
        "} /* tj-ppu-vcmp-record pc=%08X */" % (vd, pc)
    ).encode()


def original_comparisons(elf_path):
    data = Path(elf_path).read_bytes()
    if hashlib.sha256(data).hexdigest() != ELF_SHA256:
        raise ValueError("original EBOOT.ELF SHA256 mismatch")
    if data[:6] != b"\x7fELF\x02\x02":
        raise ValueError("expected ELF64 big-endian image")
    phoff = struct.unpack_from(">Q", data, 32)[0]
    entsize, count = struct.unpack_from(">HH", data, 54)
    segments = []
    for index in range(count):
        kind, flags, offset, address, _, size, _, _ = struct.unpack_from(
            ">IIQQQQQQ", data, phoff + index * entsize)
        if kind == 1 and flags & 1:
            segments.append((address, size, offset))
    functions = json.loads((ROOT / "generated/EBOOT.functions.json").read_text())
    instructions = {}
    opcodes = {198: "==", 454: ">=", 710: ">"}
    for function in functions:
        start, end = int(function["start"], 16), int(function["end"], 16)
        for address, size, offset in segments:
            if address <= start < end <= address + size:
                for pc in range(start, end, 4):
                    word = struct.unpack_from(">I", data, offset + pc - address)[0]
                    if word >> 26 == 4 and (word & 1023) in opcodes:
                        instructions[pc] = [opcodes[word & 1023],
                                            (word >> 21) & 31,
                                            (word >> 16) & 31,
                                            (word >> 11) & 31,
                                            bool(word & 1024)]
                break
    return [(pc, *instructions[pc]) for pc in sorted(instructions)]


def make_manifest(files, elf_path):
    sources, sites = collect_sources(files)
    function_starts = sorted({int(m[1], 16) for data in sources.values()
                              for m in FUNC_RE.finditer(data)})
    instructions = original_comparisons(elf_path)
    if len(sites) != len(instructions) or len(sites) != 578:
        raise ValueError("original/generated float compare count mismatch: %d/%d" %
                         (len(instructions), len(sites)))
    entries = []
    for (_, match, signature), (pc, op, vd, va, vb, record) in zip(sites, instructions):
        if signature[2:] != [op, vd, va, vb]:
            raise ValueError("original/generated compare mismatch at %08X" % pc)
        if pc < int(signature[0], 16):
            raise ValueError("original compare precedes generated owning function")
        next_function = bisect.bisect_right(function_starts, int(signature[0], 16))
        if next_function < len(function_starts) and pc >= function_starts[next_function]:
            raise ValueError("original compare exceeds generated owning function")
        if match["tail"] not in (b"", record_suffix(vd, pc) if record else b""):
            raise ValueError("unexpected comparison suffix")
        entries.append({"signature": signature, "pc": "%08X" % pc, "record": record})
    result = {"elf_sha256": ELF_SHA256, "entries": entries}
    validate_manifest(result)
    return result


def validate_manifest(manifest, expected_sha256=None):
    sha = manifest.get("elf_sha256")
    if sha not in MANIFESTS or (expected_sha256 and sha != expected_sha256):
        raise ValueError("vector compare manifest provenance mismatch")
    ident = identity.KNOWN[sha]
    if not ident.is_reference and manifest.get("reference_manifest_sha256") != \
            hashlib.sha256(MANIFEST.read_bytes()).hexdigest():
        raise ValueError("vector compare manifest reference mismatch")
    entries = manifest["entries"]
    if dict(collections.Counter(e["signature"][2] for e in entries)) != EXPECTED:
        raise ValueError("vector compare manifest cohort mismatch")
    if dict(collections.Counter(e["signature"][2] for e in entries if e["record"])) != EXPECTED_RECORD:
        raise ValueError("vector compare record cohort mismatch")
    sentinel = [e for e in entries if e["pc"] == ident.hex("00133B64")]
    if len(sentinel) != 1 or not sentinel[0]["record"] or sentinel[0]["signature"][2:] != ["==", 0, 0, 28]:
        raise ValueError("FLT_MAX sentinel guard mapping mismatch")


def load_manifest(ident=None):
    """Manifest for the active (or given) verified input identity."""
    ident = ident or identity.active()
    path = MANIFESTS[ident.sha256]
    if not path.exists():
        raise ValueError("no vector compare manifest for %s; run "
                         "vector_compare_record.py --make-manifest input/EBOOT.ELF" % ident.name)
    manifest = json.loads(path.read_text())
    validate_manifest(manifest, ident.sha256)
    return manifest


def executable_comparisons(elf_path):
    """Every VMX float compare word in the executable PT_LOAD, in PC order."""
    data = Path(elf_path).read_bytes()
    if data[:6] != b"\x7fELF\x02\x02":
        raise ValueError("expected ELF64 big-endian image")
    phoff = struct.unpack_from(">Q", data, 32)[0]
    entsize, count = struct.unpack_from(">HH", data, 54)
    found = []
    for index in range(count):
        kind, flags, offset, address, _, size, _, _ = struct.unpack_from(
            ">IIQQQQQQ", data, phoff + index * entsize)
        if kind != 1 or not flags & 1:
            continue
        for pc in range(address, address + size, 4):
            word = struct.unpack_from(">I", data, offset + pc - address)[0]
            if word >> 26 == 4 and (word & 1023) in OPCODES:
                found.append((pc, OPCODES[word & 1023], (word >> 21) & 31,
                              (word >> 16) & 31, (word >> 11) & 31, bool(word & 1024)))
    return found


def derive_manifest(files, elf_path):
    """Manifest for a non-reference input, cross-checked entry by entry."""
    ident = identity.identify(elf_path)
    if ident.is_reference:
        raise ValueError("reference manifest is made with make_manifest")
    reference = json.loads(MANIFEST.read_text())
    validate_manifest(reference, ELF_SHA256)
    sources, sites = collect_sources(files)
    function_starts = sorted({int(m[1], 16) for data in sources.values()
                              for m in FUNC_RE.finditer(data)})
    instructions = executable_comparisons(elf_path)
    counts = (len(sites), len(instructions), len(reference["entries"]))
    if counts != (TOTAL,) * 3:
        raise ValueError("generated/original/reference compare count mismatch: %d/%d/%d" % counts)
    entries = []
    for (_, match, signature), (pc, op, vd, va, vb, record), ref in zip(
            sites, instructions, reference["entries"]):
        owner = int(signature[0], 16)
        if signature[2:] != [op, vd, va, vb]:
            raise ValueError("original/generated compare mismatch at %08X" % pc)
        following = bisect.bisect_right(function_starts, owner)
        if pc < owner or (following < len(function_starts) and pc >= function_starts[following]):
            raise ValueError("original compare %08X outside generated owner %08X" % (pc, owner))
        if ref["signature"][1:] != signature[1:] or ref["record"] != record:
            raise ValueError("compare %08X differs from reference %s" % (pc, ref["pc"]))
        if (ident.address(int(ref["pc"], 16)) != pc or
                ident.address(int(ref["signature"][0], 16)) != owner):
            raise ValueError("compare %08X/owner %08X is not the translated reference %s/%s"
                             % (pc, owner, ref["pc"], ref["signature"][0]))
        if match["tail"] not in (b"", record_suffix(vd, pc) if record else b""):
            raise ValueError("unexpected comparison suffix")
        entries.append({"signature": signature, "pc": "%08X" % pc, "record": record,
                        "reference_pc": ref["pc"]})
    result = {"elf_sha256": ident.sha256,
              "reference_manifest_sha256": hashlib.sha256(MANIFEST.read_bytes()).hexdigest(),
              "entries": entries}
    validate_manifest(result, ident.sha256)
    return result


def prepare_patches(files, manifest=None):
    manifest = manifest or load_manifest()
    validate_manifest(manifest)
    sources, sites = collect_sources(files)
    entries = manifest["entries"]
    if len(sites) != len(entries):
        raise ValueError("generated compare count changed; refusing partial repair")
    changes = collections.defaultdict(list)
    for (path, match, signature), entry in zip(sites, entries):
        if signature != entry["signature"]:
            raise ValueError("generated compare signature changed at %s" % entry["pc"])
        suffix = record_suffix(signature[3], int(entry["pc"], 16)) if entry["record"] else b""
        if match["tail"] == suffix:
            continue
        if match["tail"] != b"" or not entry["record"]:
            raise ValueError("unexpected generated compare modification at %s" % entry["pc"])
        changes[path].append((match.end("body"), suffix))
    prepared = {}
    for path, edits in changes.items():
        data = sources[path]
        chunks, cursor = [], 0
        for position, suffix in edits:
            chunks.extend((data[cursor:position], suffix))
            cursor = position
        chunks.append(data[cursor:])
        prepared[path] = b"".join(chunks)
    return prepared, sum(map(len, changes.values()))


def patch_files(files):
    # Validate every file before the first write. A partially applied repair is
    # safe to rerun; already marked instructions must match exactly.
    prepared, count = prepare_patches(files)
    for path, data in prepared.items():
        path.write_bytes(data)
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--make-manifest", metavar="ELF")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    files = sorted((ROOT / "generated").glob("ppu_recomp_*.cpp"))
    if args.make_manifest:
        ident = identity.identify(args.make_manifest)
        target = MANIFESTS[ident.sha256]
        if target.exists():
            raise ValueError("manifest already exists; refusing overwrite")
        if ident.is_reference:
            manifest = make_manifest(files, args.make_manifest)
        else:
            manifest = derive_manifest(files, args.make_manifest)
        # Derived instruction metadata, not regenerated game source.
        target.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print("vector compare manifest (%s): 578 mapped, 172 record instructions -> %s"
              % (ident.name, target.name))
    identity.activate()
    if args.apply:
        print("vector compare record: %d patches" % patch_files(files))
    else:
        _, count = prepare_patches(files)
        print("vector compare record audit: %d patches pending" % count)


if __name__ == "__main__":
    main()
