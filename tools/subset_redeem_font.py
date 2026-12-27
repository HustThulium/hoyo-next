"""Rebuild the vendored redemption-code font. See THIRD_PARTY_NOTICES.md."""
import hashlib
from pathlib import Path
import sys

from fontTools import subset
from fontTools.ttLib import TTFont


ROOT = Path(__file__).resolve().parents[1]
SOURCE_SHA256 = "aa601a2d57c23c79f2d5ada7e25b525efdb25dd7b111a448834a179f7cce8dd4"
TARGET = ROOT / "planner/static/planner/redeem.woff2"


def build(source):
    if hashlib.sha256(source.read_bytes()).hexdigest() != SOURCE_SHA256:
        raise SystemExit("Expected SarasaFixedSC-SemiBold.ttf 1.0.30")
    notice = (ROOT / "licenses/Sarasa-OFL.txt").read_text(encoding="utf-8")
    font = TTFont(source, recalcTimestamp=False)
    options = subset.Options()
    # This single-width ASCII run needs no substitutions or vertical metrics.
    options.drop_tables += ["GDEF", "GPOS", "GSUB", "VORG", "vhea", "vmtx"]
    options.hinting = False
    subsetter = subset.Subsetter(options)
    subsetter.populate(unicodes=range(0x20, 0x7F))
    subsetter.subset(font)

    # Keep the license with the downloadable font as well as in the repository.
    names = font["name"]
    for key, value in {
        1: "HoYo Code SemiBold", 2: "Regular", 3: "HoYoCode-SemiBold-1.0.30-ASCII",
        4: "HoYo Code SemiBold", 6: "HoYoCode-SemiBold", 13: notice,
        16: "HoYo Code", 17: "SemiBold",
    }.items():
        names.setName(value, key, 3, 1, 0x409)
    font.flavor = "woff2"
    font.save(TARGET)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
