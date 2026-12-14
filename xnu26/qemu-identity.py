#!/usr/bin/env python3
"""Emit only the public model fields needed by the emulated 23G90 platform."""
import argparse
import hashlib
from pathlib import Path
import runpy


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("tree", type=Path, help="decompressed V57AP device tree from 23G90")
    args = cli.parse_args()
    with args.tree.open("rb") as fp:
        data = fp.read(359172 + 1)
    if hashlib.sha256(data).hexdigest() != "ae8c2623c8e24540d1b1ad1ee693bd8c4337f33523ec91557b509e3e5406782f":
        cli.error("unexpected V57AP tree")
    mk = runpy.run_path(str(Path(__file__).resolve().parents[1] / "xnuloader/mkidentity.py"))
    root, end = mk["parse"](data)
    if end != len(data) or mk["name_of"](root) != "device-tree":
        cli.error("invalid device tree")
    # hw.target reads the first compatible string, hw.product reads model.
    # Do not import another board's hardware topology or peripheral properties.
    fields = ("model", "compatible", "target-type")
    selected = [(name, value) for name, value in root[0] if name in fields]
    if len(selected) != len(fields) or set(dict(selected)) != set(fields):
        cli.error("missing or duplicate property")
    print("struct identity_prop { const char *name; unsigned offset, length; };")
    mk["emit"]("identity_root", selected, ())
    for label in ("identity_product", "identity_haptics", "identity_camera"):
        mk["emit_empty"](label)


if __name__ == "__main__":
    main()
