# Copyright (C) 2026 EQQX2. SPDX-License-Identifier: GPL-3.0-or-later
"""Wallpaper Engine control (wallpaper.py), against a made-up install folder. Starts nothing.

  python -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("RGB_LOG_DIR", tempfile.mkdtemp(prefix="rgb-test-logs-"))  # keep logs out of the checkout
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import wallpaper  # noqa: E402


def write(path, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def steam_library():
    """A Steam folder with Wallpaper Engine, two subscribed wallpapers, one of your own and one broken one."""
    root = tempfile.mkdtemp(prefix="rgb-test-steam-")
    app = os.path.join(root, "steamapps", "common", "wallpaper_engine")
    shop = os.path.join(root, "steamapps", "workshop", "content", "431960")
    write(os.path.join(app, "wallpaper64.exe"))
    for folder, doc in ((os.path.join(shop, "111"), {"title": "Waves", "type": "Video", "file": "w.mp4", "preview": "preview.gif"}),
                        (os.path.join(shop, "222"), {"title": "Forest", "type": "scene", "file": "scene.json",
                                                     "preview": "../111/preview.gif"}),
                        (os.path.join(app, "projects", "myprojects", "mine"), {"title": "", "type": "web", "file": "i.html"})):
        write(os.path.join(folder, "project.json"), json.dumps(doc))
    write(os.path.join(shop, "111", "preview.gif"))
    write(os.path.join(shop, "333", "project.json"), "{not json")
    return root, app, shop


class ListTest(unittest.TestCase):
    def setUp(self):
        self.root, self.app, self.shop = steam_library()
        p = mock.patch.object(wallpaper, "install_dir", return_value=self.app)
        p.start()
        self.addCleanup(p.stop)

    def by_title(self):
        return {w["title"]: w for w in wallpaper.wallpapers()}

    def test_lists_what_is_there_and_skips_broken_folders(self):
        self.assertEqual(sorted(self.by_title()), ["Forest", "Waves", "mine"])
        self.assertEqual(self.by_title()["Waves"]["type"], "video")

    def test_a_preview_outside_the_wallpapers_folder_is_refused(self):
        self.assertTrue(self.by_title()["Waves"]["preview"].endswith("preview.gif"))
        self.assertEqual(self.by_title()["Forest"]["preview"], "")

    def test_applying_runs_wallpaper_engine_once_per_screen(self):
        w = self.by_title()["Waves"]
        with mock.patch.object(wallpaper.subprocess, "Popen") as popen:
            wallpaper.apply({0: w["id"], 1: w["id"]})
        self.assertEqual(popen.call_count, 2)
        args = popen.call_args_list[1].args[0]
        self.assertEqual(args[1:], ["-control", "openWallpaper", "-file", os.path.join(self.shop, "111", "project.json"),
                                    "-monitor", "1"])
        self.assertTrue(args[0].endswith("wallpaper64.exe"))

    def test_an_unknown_id_starts_nothing(self):
        with mock.patch.object(wallpaper.subprocess, "Popen") as popen:
            with self.assertRaises(RuntimeError):
                wallpaper.apply({0: "nope"})
        popen.assert_not_called()

    def test_current_is_read_from_wallpaper_engines_settings(self):
        shown = os.path.join(self.shop, "222", "scene.pkg").replace("\\", "/")
        write(os.path.join(self.app, "config.json"), json.dumps(
            {"?installdirectory": "x", "me": {"general": {"wallpaperconfig": {"selectedwallpapers": {
                "Monitor1": {"file": shown}, "Monitor0": {"file": "C:/gone/scene.pkg"}}}}}}))
        self.assertEqual(wallpaper.current(), {1: self.by_title()["Forest"]["id"]})


class FindTest(unittest.TestCase):
    def test_found_in_a_second_steam_library(self):
        root, app, _ = steam_library()
        steam = tempfile.mkdtemp(prefix="rgb-test-steam-main-")
        write(os.path.join(steam, "steamapps", "libraryfolders.vdf"),
              '"libraryfolders"\n{\n "1"\n {\n  "path"  "%s"\n }\n}\n' % root.replace("\\", "\\\\"))
        with mock.patch.object(wallpaper, "steam_dir", return_value=steam), mock.patch.object(wallpaper, "_configured", None):
            self.assertEqual(os.path.normcase(wallpaper.install_dir()), os.path.normcase(app))

    def test_no_steam_means_not_installed(self):
        with mock.patch.object(wallpaper, "steam_dir", return_value=None), mock.patch.object(wallpaper, "_configured", None):
            self.assertIsNone(wallpaper.install_dir())
            self.assertEqual(wallpaper.wallpapers(), [])


if __name__ == "__main__":
    unittest.main()
