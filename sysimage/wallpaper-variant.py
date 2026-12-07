#!/usr/bin/env python3
"""Build a display-class variant of the iOS 16 WWDC layered wallpaper.

Run with a locally extracted Library/Wallpaper directory. Only the new .wallpaper
directory is staged. The system's default and collection indices keep their
original UUID and wallpaper identifier. No Apple resources ship with this tool.
"""

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import plistlib
import re
import shutil
import sys
import tempfile
from urllib.parse import unquote
import xml.etree.ElementTree as ET


COLLECTION = "iOS_16~iphone.wallpaperCollection"
WALLPAPER_ID = 7400
ASSET_KEYS = {
    "backgroundAnimationFileName": "Background",
    "foregroundAnimationFileName": "Foreground",
    "floatingAnimationFileNameKey": "Floating",
}
CAML = "http://www.apple.com/CoreAnimation/1.0"
CLASS = r"([1-9]\d*)w-([1-9]\d*)h@([1-9]\d*)x~iphone"
VARIANT = re.compile(rf"7400\.WWDC_2022-({CLASS})\.wallpaper")
SCALE = re.compile(r"scale\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*1\s*\)")


@dataclass(frozen=True)
class ScreenClass:
    width: int
    height: int
    scale: int

    def __post_init__(self):
        if min(self.width, self.height, self.scale) < 1 or self.width > self.height:
            raise ValueError("expected positive portrait dimensions and an integer scale")

    def __str__(self):
        return f"{self.width}w-{self.height}h@{self.scale}x~iphone"

    @property
    def bounds(self):
        return 0, 0, self.width, self.height

    @property
    def center(self):
        return self.width / 2, self.height / 2


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_plist(path):
    with path.open("rb") as stream:
        return plistlib.load(stream)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def choose_variant(wallpaper_root, target):
    collections = wallpaper_root / "Collections"
    collection = collections / COLLECTION
    index = load_plist(collection / "WallpaperCollection.plist")
    defaults = load_plist(wallpaper_root / "DefaultWallpapers~iphone.plist")["default"]
    order = load_plist(collections / "Collections~iphone.plist")["order"]
    require(defaults["collectionIdentifier"] == index["identifier"]
            and defaults["wallpaperIdentifier"] == WALLPAPER_ID
            and index["identifier"] in order and WALLPAPER_ID in index["order"],
            "the default and collection indices do not resolve to the WWDC wallpaper")

    candidates = {}
    variants = collection / "Wallpapers"
    for path in sorted(variants.glob(f"{WALLPAPER_ID}.*.wallpaper")):
        match = VARIANT.fullmatch(path.name)
        require(match and path.is_dir() and not path.is_symlink(), f"unknown variant layout: {path.name}")
        screen = ScreenClass(*map(int, match.groups()[1:]))
        require(screen not in candidates, f"duplicate variant for {screen}")
        candidates[screen] = path
    require(candidates, "no WWDC wallpaper variants found")
    if target in candidates:
        return target, candidates[target]

    def distance(screen):
        return ((screen.width - target.width) ** 2 + (screen.height - target.height) ** 2,
                abs(screen.scale - target.scale), str(screen))

    nearest = min(candidates, key=distance)
    return nearest, candidates[nearest]


def layout_nodes(scene, screen, layer_name):
    root = scene.find(f"{{{CAML}}}CALayer")
    require(root is not None and root.get("name") == "Root Layer", f"{layer_name}: missing root layer")
    layers = root.findall(f"{{{CAML}}}sublayers/{{{CAML}}}CALayer")
    require(len(layers) == 1 and layers[0].get("id") == layer_name, f"{layer_name}: unexpected layer tree")
    published = layers[0]
    art = published.findall(f"{{{CAML}}}sublayers/{{{CAML}}}CALayer")
    require(len(art) == 1 and art[0].get("name") == "Overall Scale", f"{layer_name}: missing Overall Scale")
    artwork = art[0]
    require(all(tuple(map(float, node.get("bounds", "").split())) == screen.bounds
                for node in (root, published)), f"{layer_name}: bounds disagree with {screen}")
    for layer, center in ((root, screen.center), (published, (0, 0)), (artwork, screen.center)):
        require(tuple(map(float, layer.get("position", "").split())) == center,
                f"{layer_name}: unexpected {layer.get('name')} position")
    scale = SCALE.fullmatch(artwork.get("transform", ""))
    require(scale is not None, f"{layer_name}: unsupported Overall Scale transform")
    xy = tuple(map(float, scale.groups()))
    require(all(n > 0 and math.isfinite(n) for n in xy), f"{layer_name}: invalid artwork scale")
    return root, published, artwork, xy


def numbers(values):
    return " ".join(f"{value:.9f}".rstrip("0").rstrip(".") for value in values)


def resize_scene(directory, layer_name, source, target):
    index_path = directory / "index.xml"
    original_index = load_plist(index_path)
    require(original_index["documentWidth"] == source.width and original_index["documentHeight"] == source.height
            and original_index["publishedObjectNames"] == [layer_name]
            and original_index["rootDocument"] == "main.caml" and original_index["assetManifest"] == "assetManifest.caml"
            and not original_index["unitsInPixelsInPlayer"], f"{layer_name}: unsupported CAML index")
    require(ET.parse(directory / "assetManifest.caml").getroot().tag == f"{{{CAML}}}caml",
            f"{layer_name}: invalid asset manifest")
    scene_path = directory / original_index["rootDocument"]
    scene = ET.parse(scene_path, parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True)))
    require(scene.getroot().tag == f"{{{CAML}}}caml", f"{layer_name}: wrong CAML namespace")
    root, published, artwork, (x, y) = layout_nodes(scene.getroot(), source, layer_name)
    references = set()
    for element in scene.iter():
        if (src := element.get("src")) is not None:
            filename = unquote(src).removeprefix("assets/")
            require(src.startswith("assets/") and filename and filename not in (".", "..")
                    and not any(char in filename for char in "/\\:\0"), f"{layer_name}: unsafe asset reference")
            references.add(filename)
    require(references and references == {path.name for path in (directory / "assets").iterdir() if path.is_file()},
            f"{layer_name}: the scene and asset directory do not agree")
    if source == target:
        return

    root.set("bounds", numbers(target.bounds))
    root.set("position", numbers(target.center))
    published.set("bounds", numbers(target.bounds))
    artwork.set("position", numbers(target.center))
    scaled_x = x * target.width / source.width
    scaled_y = y * target.height / source.height
    artwork.set("transform", f"scale({scaled_x:.9f}, {scaled_y:.9f}, 1)")
    ET.register_namespace("", CAML)
    scene.write(scene_path, encoding="utf-8", xml_declaration=True)
    layout_nodes(ET.parse(scene_path).getroot(), target, layer_name)

    # Keep Mica's existing XML spelling of all other values (including +infinity).
    index_xml = index_path.read_bytes()
    for name, value in (("documentWidth", target.width), ("documentHeight", target.height)):
        field = rb"(<key>" + name.encode() + rb"</key>\s*<real>)[^<]+(</real>)"
        index_xml, count = re.subn(field, lambda match: match[1] + str(value).encode() + match[2], index_xml)
        require(count == 1, f"{layer_name}: expected exactly one real {name}")
        original_index[name] = value
    require(plistlib.loads(index_xml) == original_index, f"{layer_name}: unexpected CAML index change")
    index_path.write_bytes(index_xml)


def build_variant(wallpaper_root, target, output):
    source, template = choose_variant(wallpaper_root, target)
    descriptor = load_plist(template / "Wallpaper.plist")
    require(descriptor["identifier"] == WALLPAPER_ID and descriptor["family"] == "WWDC22"
            and descriptor["logicalScreenClass"] == str(source) and descriptor["version"] == 1,
            "source descriptor and screen class do not agree")
    entry = descriptor["assets"]["lockAndHome"]["default"]
    require(entry["type"] == "LayeredAnimation" and entry["identifier"] == WALLPAPER_ID
            and set(entry) == {*ASSET_KEYS, "type", "name", "identifier"}, "unsupported WWDC asset descriptor")
    require(all(entry[key] == f"7400.WWDC_2022_{layer}-{source}.ca" for key, layer in ASSET_KEYS.items()),
            "scene path does not match the source descriptor")
    require({p.name for p in template.iterdir()} == {"Wallpaper.plist", *(entry[key] for key in ASSET_KEYS)},
            "unrecognized files in the source variant")
    require(all(not p.is_symlink() and (p.is_dir() or p.is_file()) for p in template.rglob("*")),
            "expected regular files and directories in the source variant")

    name = f"7400.WWDC_2022-{target}.wallpaper"
    require(not output.exists() and not output.is_symlink(), f"refusing to replace {output}")
    require(not output.resolve().is_relative_to(wallpaper_root.resolve()), "stage outside the input wallpaper tree")
    with tempfile.TemporaryDirectory(prefix=".wallpaper-", dir=output.parent) as temp:
        staged = Path(temp) / name
        shutil.copytree(template, staged)
        for key, layer in ASSET_KEYS.items():
            old = staged / entry[key]
            resize_scene(old, layer, source, target)
            if source != target:
                entry[key] = f"7400.WWDC_2022_{layer}-{target}.ca"
                old.rename(staged / entry[key])
        if source != target:
            descriptor["logicalScreenClass"] = str(target)
            path = staged / "Wallpaper.plist"
            fmt = plistlib.FMT_BINARY if path.read_bytes().startswith(b"bplist00") else plistlib.FMT_XML
            path.write_bytes(plistlib.dumps(descriptor, fmt=fmt, sort_keys=False))
            require(load_plist(path) == descriptor, "descriptor did not round-trip")
        hashes = {p.relative_to(staged).as_posix(): sha256(p) for p in sorted(staged.rglob("*")) if p.is_file()}
        output.mkdir()
        try:
            staged.rename(output / name)
        except OSError:
            output.rmdir()
            raise
    return {
        "source_class": str(source),
        "target_class": str(target),
        "selection": "exact" if source == target else "nearest",
        "logical_bounds": [target.width, target.height],
        "native_bounds": [target.width * target.scale, target.height * target.scale],
        "scale": target.scale,
        "variant": name,
        "files": hashes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wallpaper_root", type=Path, help="local extracted Library/Wallpaper")
    parser.add_argument("output", type=Path, help="new staging directory")
    parser.add_argument("--width", type=int, required=True)
    parser.add_argument("--height", type=int, required=True)
    parser.add_argument("--scale", type=int, required=True)
    args = parser.parse_args()
    try:
        target = ScreenClass(args.width, args.height, args.scale)
        result = build_variant(args.wallpaper_root, target, args.output)
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError) as error:
        print(f"wallpaper-variant: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
