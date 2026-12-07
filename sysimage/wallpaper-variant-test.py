#!/usr/bin/env python3
"""Test the wallpaper generator without distributing Apple assets."""

from pathlib import Path
import plistlib
import runpy
import tempfile
import unittest
import xml.etree.ElementTree as ET


GENERATOR = runpy.run_path(str(Path(__file__).with_name("wallpaper-variant.py")))
ScreenClass = GENERATOR["ScreenClass"]
CAML = GENERATOR["CAML"]
TARGET = ScreenClass(360, 780, 3)
NEAREST = ScreenClass(375, 812, 3)


def write_plist(path, value):
    path.write_bytes(plistlib.dumps(value, fmt=plistlib.FMT_XML))


class WallpaperVariantTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name)
        self.wallpapers = self.directory / "Wallpaper"
        collections = self.wallpapers / "Collections"
        self.collection = collections / GENERATOR["COLLECTION"]
        self.variants = self.collection / "Wallpapers"
        self.variants.mkdir(parents=True)
        write_plist(self.wallpapers / "DefaultWallpapers~iphone.plist",
                    {"default": {"collectionIdentifier": "fixture", "wallpaperIdentifier": 7400}})
        write_plist(collections / "Collections~iphone.plist", {"order": ["fixture"]})
        write_plist(self.collection / "WallpaperCollection.plist", {"order": [7400], "identifier": "fixture"})
        self.source = self.add_variant(NEAREST)
        self.add_variant(ScreenClass(393, 852, 3))
        self.add_variant(ScreenClass(430, 932, 3))
        self.output = self.directory / "output"

    def add_variant(self, screen):
        variant = self.variants / f"7400.WWDC_2022-{screen}.wallpaper"
        variant.mkdir()
        entry = {"type": "LayeredAnimation", "identifier": 7400, "name": "Fixture wallpaper"}
        for key, layer in GENERATOR["ASSET_KEYS"].items():
            entry[key] = f"7400.WWDC_2022_{layer}-{screen}.ca"
            scene = variant / entry[key]
            (scene / "assets").mkdir(parents=True)
            (scene / "assets/Layer Image.HEIC").write_bytes(f"fixture for {layer}".encode())
            write_plist(scene / "index.xml", {
                "documentWidth": float(screen.width), "documentHeight": float(screen.height),
                "rootDocument": "main.caml", "assetManifest": "assetManifest.caml", "publishedObjectNames": [layer],
                "unitsInPixelsInPlayer": False, "loopEnd": 10.0,
            })
            (scene / "assetManifest.caml").write_text(f'<caml xmlns="{CAML}"/>', encoding="utf-8")
            w, h = screen.width, screen.height
            (scene / "main.caml").write_text(f'''<caml xmlns="{CAML}">
  <CALayer name="Root Layer" bounds="0 0 {w} {h}" position="{w / 2} {h / 2}">
    <sublayers><CALayer id="{layer}" bounds="0 0 {w} {h}" position="0 0">
      <sublayers><CALayer name="Overall Scale" position="{w / 2} {h / 2}" transform="scale(1, 1, 1)">
        <contents type="CGImage" src="assets/Layer%20Image.HEIC"/>
      </CALayer></sublayers>
    </CALayer></sublayers>
    <states><LKState name="Unlock"/></states>
  </CALayer>
</caml>''', encoding="utf-8")
        write_plist(variant / "Wallpaper.plist", {
            "assets": {"lockAndHome": {"default": entry}}, "version": 1, "identifier": 7400,
            "family": "WWDC22", "logicalScreenClass": str(screen),
        })
        return variant

    def call(self):
        return GENERATOR["build_variant"](self.wallpapers, TARGET, self.output)

    def test_nearest_template_resizes_each_scene_in_place_of_its_original_geometry(self):
        old_digest = GENERATOR["sha256"](self.source / "Wallpaper.plist")
        result = self.call()
        self.assertEqual(result["source_class"], str(NEAREST))
        self.assertEqual(result["native_bounds"], [1080, 2340])
        variant = self.output / result["variant"]
        descriptor = GENERATOR["load_plist"](variant / "Wallpaper.plist")
        self.assertEqual(descriptor["logicalScreenClass"], str(TARGET))
        self.assertEqual(GENERATOR["sha256"](self.source / "Wallpaper.plist"), old_digest)
        for key, layer in GENERATOR["ASSET_KEYS"].items():
            filename = descriptor["assets"]["lockAndHome"]["default"][key]
            scene = variant / filename
            self.assertIn(str(TARGET), filename)
            index = GENERATOR["load_plist"](scene / "index.xml")
            self.assertEqual((index["documentWidth"], index["documentHeight"]), (360, 780))
            self.assertEqual(index["loopEnd"], 10.0)
            caml = ET.parse(scene / "main.caml").getroot()
            _, _, _, (x, y) = GENERATOR["layout_nodes"](caml, TARGET, layer)
            self.assertAlmostEqual(x, 360 / 375)
            self.assertAlmostEqual(y, 780 / 812)
            self.assertEqual(caml.find(f".//{{{CAML}}}LKState").get("name"), "Unlock")
            self.assertEqual((scene / "assets/Layer Image.HEIC").read_bytes(), f"fixture for {layer}".encode())

    def test_existing_exact_match_keeps_original_bytes(self):
        original = self.add_variant(TARGET)
        result = self.call()
        self.assertEqual(result["selection"], "exact")
        self.assertEqual(result["files"], {p.relative_to(original).as_posix(): GENERATOR["sha256"](p)
                                          for p in original.rglob("*") if p.is_file()})

    def test_missing_asset_does_not_publish_a_partial_variant(self):
        next(self.source.rglob("*.HEIC")).unlink()
        with self.assertRaisesRegex(ValueError, "the scene and asset directory do not agree"):
            self.call()
        self.assertFalse(self.output.exists())

    def test_duplicate_build_does_not_replace_previous_output(self):
        first = self.call()
        with self.assertRaisesRegex(ValueError, "refusing to replace"):
            self.call()
        self.assertEqual(GENERATOR["sha256"](self.output / first["variant"] / "Wallpaper.plist"),
                         first["files"]["Wallpaper.plist"])


if __name__ == "__main__":
    unittest.main()
