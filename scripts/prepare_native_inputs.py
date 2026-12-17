#!/usr/bin/env python3
"""Prepare a private, authenticated EU input tree from the user's PKG and RAP.

No credentials or plaintext assets are printed. Existing assets are compared
byte-for-byte with freshly decrypted package entries before symlink reuse.
"""
import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from Crypto.Cipher import AES
from rap_license import reference_header, material_array, rap_to_klicensee

ROOT = Path(__file__).resolve().parents[2]
PINS = {
    "ps3recomp-upstream/tools/pkg_extract.py": "ecf4c1abc6e0ce7d88ceff5792a34cccd9b23ca37634d5049687d805ceb9104a",
    "ps3recomp-upstream/libs/filesystem/edat.c": "3d72cf6398fcb134a753173bbfe29976f97642faff7bbfbb8fb52307ceb8dea2",
    "ps3recomp-upstream/libs/filesystem/edat.h": "64bb6f71aa2f5ea68cecdc8ef57f12d13152f1922048058a198cc9ec856b9a01",
    "research/resistance-recomp/tools/decrypt_self.py": "5bb6cf1b11617eadce7cd159a54044af19b602034d21d12ac0406e6ed1f8a5f6",
}
CPP_SHA = "a2947ff6b681258c198552ec6344e16685e2df649018206daa3f41a0a1aadbd7"
EU_ELF_SHA = "afd07ed514f7812029e7a12c3c9d843f9f5ddfb008558d7c02bdc3741c4a83f0"
EXPECTED_ID = "NPEA00275"
CHUNK = 4 << 20

def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()

def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result

def pinned_tools():
    for relative, expected in PINS.items():
        if digest(ROOT / relative) != expected:
            raise ValueError("Preparation reference tool changed: " + relative)

def decrypt_eboot(data, rap, key_vault_h=None, key_vault_cpp=None):
    cpp = Path(key_vault_cpp or ROOT / "experiments/key_vault.cpp")
    if digest(cpp) != CPP_SHA:
        raise ValueError("SELF key-vault reference identity mismatch")
    source = reference_header(key_vault_h)
    reference = module("native_self_reference", ROOT / "research/resistance-recomp/tools/decrypt_self.py")
    keys = reference.Keys()
    pattern = (r"sk_NPDRM_arr\.emplace_back\(\s*0x[0-9A-Fa-f]+\s*,\s*0x[0-9A-Fa-f]+"
               r"\s*,\s*0x([0-9A-Fa-f]+)\s*,\s*KEY_NPDRM\s*,\s*\"([0-9A-Fa-f]+)\"\s*,\s*\"([0-9A-Fa-f]+)\"")
    for revision, erk, riv in re.findall(pattern, cpp.read_text()):
        keys.self_keys.append(("NPDRM", int(revision, 16), bytes.fromhex(erk), bytes.fromhex(riv)))
    keys.named["np_klic_key"] = material_array(source, "NP_KLIC_KEY")
    keys.named["rap_key"] = material_array(source, "RAP_KEY")
    reference.RAP_KEY_SHA256 = hashlib.sha256(keys.named["rap_key"]).hexdigest()
    reference.rap_to_rif = lambda value, unused: rap_to_klicensee(value, key_vault_h)
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            elf = reference.Self(data).to_elf(keys, rap=rap)
            if reference.check_elf(elf, False) is not None:
                raise ValueError("Invalid reconstructed ELF")
    except Exception as error:
        raise ValueError("SELF decryption/structure validation failed with supplied inputs") from error
    if hashlib.sha256(elf).hexdigest() != EU_ELF_SHA:
        raise ValueError("Decrypted ELF does not match the verified EU build")
    return elf

class Package:
    def __init__(self, path):
        self.file = Path(path).open("rb")
        header = self.file.read(0xA0)
        if len(header) != 0xA0 or header[:4] != b"\x7fPKG" or struct.unpack_from(">H", header, 4)[0] != 0x8000:
            raise ValueError("Expected a finalized retail PS3 PKG; no keystream fallback")
        self.offset, self.size = struct.unpack_from(">QQ", header, 0x20)
        if self.offset + self.size > Path(path).stat().st_size:
            raise ValueError("Truncated package payload")
        self.content_id = header[0x30:0x60].split(b"\0", 1)[0].decode("ascii")
        self.iv = int.from_bytes(header[0x70:0x80], "big")
        ref = module("native_pkg_reference", ROOT / "ps3recomp-upstream/tools/pkg_extract.py")
        self.key = ref.PS3_GPKG_KEY
        count = struct.unpack_from(">I", header, 0x14)[0]
        if not 0 < count < 100000:
            raise ValueError("Invalid package entry count")
        table = self.read(0, count * 32)
        self.entries = {}
        for i in range(count):
            no, ns, off, size, flags = struct.unpack_from(">IIQQI", table, i * 32)
            if not 0 < ns <= 4096 or off + size > self.size or flags & 0x10000000:
                raise ValueError("Invalid or unsupported package entry")
            name = self.read(no, ns).decode("ascii")
            parts = PurePosixPath(name).parts
            if (not parts or name.startswith("/") or "\\" in name or name != "/".join(parts)
                or any(p in (".", "..") or ":" in p for p in parts)):
                raise ValueError("Unsafe package entry path")
            if name in self.entries:
                raise ValueError("Duplicate package entry path")
            self.entries[name] = (off, size, (flags & 255) == 4)

    def read(self, offset, size):
        if offset < 0 or size < 0 or offset + size > self.size:
            raise ValueError("Package entry range exceeds payload")
        start, skip = divmod(offset, 16)
        self.file.seek(self.offset + start * 16)
        data = self.file.read(skip + size)
        if len(data) != skip + size:
            raise ValueError("Truncated package entry")
        return AES.new(self.key, AES.MODE_CTR, nonce=b"", initial_value=(self.iv + start) % (1 << 128)).decrypt(data)[skip:]

    def blob(self, name):
        off, size, directory = self.entries[name]
        if directory or size > 64 << 20:
            raise ValueError("Invalid required package input")
        return self.read(off, size)

def sfo_values(data):
    if data[:4] != b"\0PSF":
        raise ValueError("Invalid PARAM.SFO")
    key_base, data_base, count = struct.unpack_from("<III", data, 8)
    values = {}
    for i in range(count):
        key, kind, size, capacity, offset = struct.unpack_from("<HHIII", data, 20 + 16*i)
        if data_base + offset + size > len(data):
            raise ValueError("PARAM.SFO value outside file")
        name = data[key_base+key:].split(b"\0", 1)[0].decode("ascii")
        values[name] = data[data_base+offset:data_base+offset+size].rstrip(b"\0")
    return values

def edat_tool(directory):
    driver = directory / "edat_driver.c"
    driver.write_text('#include <stdio.h>\nint edat_decrypt_file(const char*,const char*);\nint main(int n,char**v){return n==3 && edat_decrypt_file(v[1],v[2])==0 ? 0:1;}\n')
    exe = directory / "edat_driver"
    subprocess.run(["cc", "-O2", str(driver), str(ROOT/"ps3recomp-upstream/libs/filesystem/edat.c"), "-o", str(exe)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return exe

def prepare(args):
    if not args.rap.is_file():
        raise ValueError("RAP licence file not found")
    if not args.pkg.is_file():
        raise ValueError("PKG input file not found")
    rap_path = args.rap.resolve()
    rap = rap_path.read_bytes()
    if len(rap) != 16:
        raise ValueError("RAP must contain exactly 16 bytes")
    pinned_tools()
    rif = rap_to_klicensee(rap, args.key_vault_h)
    package_path = args.pkg.resolve()
    initial_digests = {"pkg_sha256": digest(package_path), "rap_sha256": digest(rap_path)}
    output = args.output.resolve()
    if output.exists() or output.is_relative_to(package_path.parent):
        raise ValueError("Output must be new and outside the original download directory")
    package = Package(package_path)
    additional_edats = [name for name in package.entries if name.lower().endswith(".edat")
                        and name != "USRDIR/data/tj.edat"]
    if additional_edats:
        raise ValueError("Additional EDAT files require reviewed preparation; refusing unhandled licences")
    sfo = package.blob("PARAM.SFO")
    values = sfo_values(sfo)
    if values.get("TITLE_ID") != EXPECTED_ID.encode() or EXPECTED_ID not in package.content_id:
        raise ValueError("Package/SFO identity is not the verified EU title")
    edat_name = "USRDIR/data/tj.edat"
    edat = package.blob(edat_name)
    if edat[:4] != b"NPD\0" or struct.unpack_from(">I", edat, 8)[0] != 2:
        raise ValueError("Expected the EU local-licence EDAT")
    if edat[0x10:0x40].split(b"\0",1)[0].decode("ascii") != package.content_id:
        raise ValueError("EDAT content identity differs from package")
    input_stats = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in (package_path, rap_path)}
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".native-prep-", dir=output.parent) as temp:
        stage = Path(temp) / "prepared"
        stage.mkdir(mode=0o700)
        (stage/"input").mkdir()
        private = Path(temp)/"private"
        private.mkdir(mode=0o700)
        encrypted = private/"tj.edat"
        encrypted.write_bytes(edat)
        plain = private/"tj.plain"
        tool = edat_tool(private)
        env = os.environ.copy()
        env["PS3_RIF_KEY"] = rif.hex()  # ephemeral process environment; never log
        result = subprocess.run([str(tool), str(encrypted), str(plain)], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode or not plain.exists():
            raise ValueError("EDAT authentication failed: wrong/mismatched RAP or corrupt package")
        if plain.stat().st_size != struct.unpack_from(">Q", edat, 0x88)[0]:
            raise ValueError("Authenticated EDAT size mismatch")
        elf = decrypt_eboot(package.blob("USRDIR/EBOOT.BIN"), rap, args.key_vault_h, args.key_vault_cpp)
        (stage/"input/EBOOT.ELF").write_bytes(elf)
        (stage/"input/PARAM.SFO").write_bytes(sfo)
        assets = stage/"assets"
        assets.mkdir()
        existing = args.existing_assets.resolve() if args.existing_assets else None
        manifest_files = {}
        for name, (offset, size, directory) in package.entries.items():
            destination = assets/name
            if directory:
                destination.mkdir(parents=True, exist_ok=True)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            h = hashlib.sha256()
            if existing:
                source = (existing/name).resolve()
                if not source.is_relative_to(existing) or not source.is_file() or source.stat().st_size != size:
                    raise ValueError("Existing asset missing, unsafe or wrong size: " + name)
                with source.open("rb") as original:
                    for pos in range(0, size, CHUNK):
                        block = package.read(offset+pos, min(CHUNK,size-pos))
                        if original.read(len(block)) != block:
                            raise ValueError("Existing asset differs from package: " + name)
                        h.update(block)
                destination.symlink_to(source)
            else:
                with destination.open("wb") as extracted:
                    for pos in range(0, size, CHUNK):
                        block = package.read(offset+pos, min(CHUNK,size-pos))
                        extracted.write(block); h.update(block)
            manifest_files[name] = dict(size=size, source_sha256=h.hexdigest())
        target = assets/edat_name
        target.unlink()
        shutil.copyfile(plain, target)
        before_hashes = {"pkg_sha256": digest(package_path), "rap_sha256": digest(rap_path)}
        if initial_digests != before_hashes:
            raise ValueError("Original input digest changed during preparation")
        for path, stat in input_stats.items():
            if (path.stat().st_size, path.stat().st_mtime_ns) != stat:
                raise ValueError("Original inputs changed during preparation")
        script_hashes = {str(path.relative_to(ROOT)):digest(path) for path in
            (Path(__file__).resolve(), Path(__file__).with_name("rap_license.py"),
             Path(__file__).with_name("decrypt_self.py"))}
        manifest = dict(title_id=EXPECTED_ID, content_id=package.content_id,
            **before_hashes, tools=PINS, key_vault_h_sha256=hashlib.sha256(reference_header(args.key_vault_h).encode()).hexdigest(),
            preparation_scripts=script_hashes, source_revisions={
                "pkg_edat": "e85647a33ce5f9391788f0e3f52ab395a7fe6a89",
                "self_tool": "72fae9fdeed08c1ae4369aab3fcdde05c83b870d",
                "key_reference": "b8ca6d953f734900c23f2cfbe79a36e598171553"},
            key_vault_cpp_sha256=CPP_SHA, files=manifest_files,
            elf_sha256=hashlib.sha256(elf).hexdigest(),
            authenticated_overlay={edat_name: dict(plain_size=target.stat().st_size, plain_sha256=digest(target), block_hash_verified=True)},
            existing_assets=str(existing) if existing else None,
            pkg_all_reused_bytes_compared=bool(existing), originals_size_mtime_unchanged=True,
            originals_sha256_unchanged=True,
            derived_license_material_persisted=False, license_values_logged=False,
            reference_material_is_external=True, output_is_private=True)
        (stage/"manifest.json").write_text(json.dumps(manifest,indent=2)+"\n")
        os.replace(stage, output)
    print("Prepared verified EU ELF/SFO and authenticated private asset overlay:", output)

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pkg", type=Path, required=True)
    parser.add_argument("--rap", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--existing-assets", type=Path)
    parser.add_argument("--key-vault-h", type=Path)
    parser.add_argument("--key-vault-cpp", type=Path)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        prepare(args)
    except (ValueError, OSError, KeyError, struct.error, subprocess.CalledProcessError) as error:
        print("Preparation failed:", str(error) if isinstance(error,ValueError) else type(error).__name__, file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
