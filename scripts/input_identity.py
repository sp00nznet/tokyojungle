"""Verified game-input identities and US->input guest code address translation.

Every post-lift repair in this directory was written against the tested US
release (NPUA80523, EBOOT.ELF SHA-256 6d253f64...). The EU PSN release
(NPEA00275 v1.00) has an identical data/BSS layout, but its PPU code differs in
a few places, so code from about 0x19C4C8 upward is shifted by small, varying
amounts. A post-lift hook must therefore be placed at the input's own guest
address, never at the US one.

This module translates US code addresses only inside bands that are backed by
evidence taken from the EU ELF itself (see BANDS). An address outside every band
raises UnmappedAddress. It is never extrapolated. Each repair still checks
its own code anchors after translation, so a wrong band shows up as a missing
anchor and the repair stops. Data addresses (>= DATA_START) are
returned unchanged: both releases map .data/.bss identically (checked through
OPD/TOC words in tests).

No address is translated without an identity: unknown ELF hashes are refused.
"""
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ELF = ROOT / "input" / "EBOOT.ELF"

US_NPUA80523_SHA256 = "6d253f6429485b43b816fd6884611377626ee95db5dd9200ea58395c93a0812d"
EU_NPEA00275_SHA256 = "afd07ed514f7812029e7a12c3c9d843f9f5ddfb008558d7c02bdc3741c4a83f0"

CODE_START = 0x00010000
DATA_START = 0x00340000

# (first US address, last US address, delta, evidence). Inclusive bounds are
# the outermost landmarks with that delta; addresses between bands are not
# mapped because the exact edit point inside the gap is unknown.
EU_BANDS = (
    (0x00010000, 0x0019C4C8, 0x0,
     "entry OPD 0x3428F0 -> 0x10230 / TOC 0x359220; 565 VMX float compares "
     "0x1CED4..0x195230 at identical PCs with identical owners; prompt hook "
     "0x198590 anchor; loader callees 0x19C470/0x19C4C8 lr-paired"),
    (0x001AC41C, 0x001B9570, -0x20,
     "data OPDs 0x34C210 -> 0x1AC3FC and 0x34C248 -> 0x1ACE98 (US 0x1AC41C/"
     "0x1ACEB8); compares 0x1B952C/0x1B956C/0x1B9570 in owner 0x1B93B4"),
    # Ends at the title-menu function entry: its body differs between the
    # releases (US lr 0x1E93E8 is EU 0x1E9358), so nothing inside it is mapped.
    (0x001E1854, 0x001E7404, 0x8,
     "loader callees 0x1E1854/0x1E1898 lr-paired; compares 0x1E2EF8.."
     "0x1E46D4 in owners 0x1E2B54/0x1E36BC; title-menu entry 0x1E7404 with "
     "its single return seam"),
    (0x001EF9C0, 0x001EFF74, 0x60,
     "loader owners 0x1EF9C0/0x1EFC5C with all 14 lr anchors; scene-call "
     "callee 0x1EFF74 lr-paired"),
    (0x001F0BC0, 0x0025FB80, 0xD0,
     "scene owner 0x1F0BC0 and lrs 0x1F0E40/0x1F0EBC; compares 0x1F2578.."
     "0x1F266C in owner 0x1F2448; GCM wait 0x1F8C4C..0x1F8CCC byte-identical "
     "(SHA-256 bfb0087c...); import stub pointers 0x342810/18/20 -> "
     "0x25FBD0/0x25FC10/0x25FC50 (US 0x25FB00/40/80); SPU task hooks "
     "0x25C904/0x25CA50/0x25CA9C anchors; heap wrappers 0x24DDC0/0x24DD94/"
     "0x24DCEC have exactly 25/100/50 direct call sites and load TOC+0x2A98"),
)


class UnmappedAddress(ValueError):
    pass


class UnknownInput(ValueError):
    pass


_TOKEN = re.compile(r"(0x|func_|loc_)(00[0-9A-F]{6})(?![0-9A-Fa-f])")


# Env-gated diagnostic seams (TJ_TITLE_GATE) inside the title-menu function,
# whose EU body differs. They are reported as not placed, never guessed.
EU_UNPLACED_DIAGNOSTICS = {
    "title-gate-input-poll": "US seam lr 0x1E93E8 lies in the title-menu body "
                             "that differs in EU (candidate lr 0x1E9358 unverified)",
    "main-menu-gate-input-poll": "US seam loc_001E9190 lies in the title-menu body "
                                 "that differs in EU (several candidate seams)",
}


class Identity:
    def __init__(self, name, sha256, bands, unplaced_diagnostics=None):
        self.name, self.sha256, self.bands = name, sha256, bands
        self.unplaced_diagnostics = dict(unplaced_diagnostics or {})

    @property
    def is_reference(self):
        return self.bands is None

    def address(self, us_address):
        """Translate one US guest address to this input's guest address."""
        us_address = int(us_address)
        if self.bands is None or us_address >= DATA_START or us_address < CODE_START:
            return us_address
        for first, last, delta, _ in self.bands:
            if first <= us_address <= last:
                return us_address + delta
        raise UnmappedAddress("%s: US code address %08X is outside every "
                              "verified band" % (self.name, us_address))

    def hex(self, us_hex):
        """Translate an 8-digit uppercase hex string, keeping its format."""
        return "%08X" % self.address(int(us_hex, 16))

    def text(self, value):
        """Translate every 0x00XXXXXX / func_00XXXXXX / loc_00XXXXXX token."""
        if self.bands is None:
            return value
        if isinstance(value, bytes):
            return self.text(value.decode("ascii")).encode("ascii")
        return _TOKEN.sub(lambda m: m[1] + self.hex(m[2]), value)


US = Identity("US NPUA80523 v1.00", US_NPUA80523_SHA256, None)
EU = Identity("EU NPEA00275 v1.00", EU_NPEA00275_SHA256, EU_BANDS,
              EU_UNPLACED_DIAGNOSTICS)
KNOWN = {US.sha256: US, EU.sha256: EU}

# Repairs default to the reference (identity) translation so unit fixtures
# written in US addresses keep working; pipeline entry points call activate().
_active = US


def identify(elf_path=DEFAULT_ELF):
    digest = hashlib.sha256(Path(elf_path).read_bytes()).hexdigest()
    try:
        return KNOWN[digest]
    except KeyError:
        raise UnknownInput("unverified EBOOT.ELF SHA-256 %s; refusing to place "
                           "US-address repairs" % digest) from None


def activate(identity_or_path=DEFAULT_ELF):
    global _active
    _active = (identity_or_path if isinstance(identity_or_path, Identity)
               else identify(identity_or_path))
    return _active


def active():
    return _active
