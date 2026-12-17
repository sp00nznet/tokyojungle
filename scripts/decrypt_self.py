#!/usr/bin/env python3
"""Validated Tokyo Jungle EU SELF CLI.

Uses the pinned standalone reference implementation and the corrected RAP
derivation shared with prepare_native_inputs.py. No guessed keys, raw-segment
fallback or licence values in logs. Use prepare_native_inputs.py for the full
PKG/RAP + authenticated EDAT asset preparation workflow.
"""
import argparse
import hashlib
import os
from pathlib import Path
import sys
from rap_license import rap_to_klicensee
from prepare_native_inputs import decrypt_eboot, pinned_tools

def decrypt_self(self_data, *, rap_bytes, key_vault_h=None, key_vault_cpp=None):
    pinned_tools()
    return decrypt_eboot(self_data, rap_bytes, key_vault_h, key_vault_cpp)

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--rap", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--key-vault-h", type=Path)
    parser.add_argument("--key-vault-cpp", type=Path)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.output.exists() or args.output.resolve() in (args.input.resolve(), args.rap.resolve()):
            raise ValueError("Output must be a new file, separate from original inputs")
        elf = decrypt_self(args.input.read_bytes(), rap_bytes=args.rap.read_bytes(),
                           key_vault_h=args.key_vault_h, key_vault_cpp=args.key_vault_cpp)
        with args.output.open("xb") as out:
            out.write(elf)
    except (OSError, ValueError) as error:
        print("SELF preparation failed:", str(error) if isinstance(error, ValueError) else type(error).__name__, file=sys.stderr)
        return 1
    print("Validated EU ELF:", len(elf), "bytes; SHA-256", hashlib.sha256(elf).hexdigest())
    return 0

if __name__ == "__main__":
    sys.exit(main())
