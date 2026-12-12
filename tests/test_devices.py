# Copyright (C) 2026 EQQX2. SPDX-License-Identifier: GPL-3.0-or-later
"""Each connected device (and each fan header) with its own colour: ids, names, what apply() sends, and what it records.
Against the stub SDK server: no OpenRGB, no hardware."""
import tempfile
import unittest
from unittest import mock

import sdk_stub as st
from sdk_stub import u
import rgb
import rgbcore_client as rc

PER_LED = u.ModeFlags.HAS_PER_LED_COLOR
SPECIFIC = u.ModeFlags.HAS_MODE_SPECIFIC_COLOR


def modes():
    return [st.mode(0, "Direct", PER_LED, u.ModeColors.PER_LED),
            st.mode(1, "Static", SPECIFIC, u.ModeColors.MODE_SPECIFIC, [st.BLACK])]


def stick(address):
    return st.device("Corsair Vengeance RGB DDR5", u.DeviceType.DRAM, modes(), 1, 2, location="I2C: address " + address)


def devices():
    return [stick("0x1A"), stick("0x18"),
            st.device("ASUS B650E MAX", u.DeviceType.MOTHERBOARD, modes(), 1, 6,
                      zones=[st.zone("Header 1", 3), st.zone("Header 2", 3)], location="HID: board"),
            st.device("G515 RAPID TKL", u.DeviceType.KEYBOARD, modes(), 1, 4, location="HID: kb")]


def colours(dev):
    return [(c.red, c.green, c.blue) for c in dev.colors]


def mode_colour(dev):
    c = dev.modes[1].colors[0]
    return (c.red, c.green, c.blue)


RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)


class Base(unittest.TestCase):
    def setUp(self):
        self.srv = st.Server(devices())
        self.addCleanup(self.srv.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(rc.SdkBackend, "SETTLE", 0):
            backend = rc.SdkBackend(config_dir=tmp.name, port=self.srv.port, spawn=False)
        self.addCleanup(backend.shutdown)
        self.client = rc.Client(backend)
        self.inventory = rgb.describe(self.client.devices)

    def state(self, **kw):
        s = {"color": "0000FF", "mode": "static", "groups": {}, "device_colors": {}, "brightness": 100}
        s.update(kw)
        return s

    def apply(self, state):
        self.client.update()
        return rgb.apply(self.client, state, log=lambda msg: None)

    def entry(self, name, index=0):
        return [d for d in self.inventory if d["name"] == name][index]


class DescribeTest(Base):
    def test_every_device_is_listed_with_group_brand_and_its_own_id(self):
        self.assertEqual([d["group"] for d in self.inventory], ["ram", "ram", "fans", "keyboard"])
        self.assertEqual(len({d["id"] for d in self.inventory}), 4)
        for d in self.inventory:
            self.assertRegex(d["id"], "^%s-[0-9a-f]{8}$" % d["group"])
        self.assertEqual(self.entry("G515 RAPID TKL")["label"], "G515 RAPID TKL")

    def test_identical_sticks_are_numbered_by_slot_address(self):
        sticks = [d for d in self.inventory if d["group"] == "ram"]
        self.assertEqual({d["location"][-4:]: d["label"] for d in sticks},
                         {"0x18": "Vengeance RGB DDR5 1", "0x1A": "Vengeance RGB DDR5 2"})

    def test_brand_comes_from_the_vendor_or_the_name(self):
        def dev(name, vendor):
            return rc.Device(None, {"index": 0, "name": name, "vendor": vendor, "type": 0, "led_count": 0,
                                    "modes": [], "zones": []})
        self.assertEqual(rgb.brand_of(dev("Vengeance", "Corsair")), "Corsair")
        self.assertEqual(rgb.brand_of(dev("Razer Basilisk V3", "")), "Razer")
        self.assertEqual(rgb.brand_of(dev("Mystery pad", "")), "Other")

    def test_fan_headers_are_parts_and_a_keyboard_has_none(self):
        board = self.entry("ASUS B650E MAX")
        self.assertEqual([p["name"] for p in board["parts"]], ["Header 1", "Header 2"])
        self.assertEqual(board["parts"][1]["id"], board["id"] + ":1")
        self.assertEqual(self.entry("G515 RAPID TKL")["parts"], [])


class ApplyTest(Base):
    def test_one_stick_takes_its_own_colour(self):
        first = self.entry("Corsair Vengeance RGB DDR5", 0)  # the 0x1A one
        self.assertEqual(self.apply(self.state(device_colors={first["id"]: "FF0000"})), 0)
        d = self.srv.devices
        self.assertEqual((mode_colour(d[0]), mode_colour(d[1])), (RED, BLUE))

    def test_device_beats_group_beats_all(self):
        kb = self.entry("G515 RAPID TKL")
        self.apply(self.state(groups={"keyboard": "00FF00"}, device_colors={kb["id"]: "FF0000"}))
        self.assertEqual(mode_colour(self.srv.devices[3]), RED)

    def test_one_fan_header_uses_direct_mode_and_leaves_the_other(self):
        board = self.entry("ASUS B650E MAX")
        self.assertEqual(self.apply(self.state(device_colors={board["parts"][1]["id"]: "FF0000"})), 0)
        d = self.srv.devices[2]
        self.assertEqual(d.active_mode, 0)  # Direct: the only way to give LEDs different colours
        self.assertEqual(colours(d), [BLUE] * 3 + [RED] * 3)

    def test_headers_alike_keep_the_static_mode(self):
        self.apply(self.state(color="00FF00"))
        self.assertEqual((self.srv.devices[2].active_mode, mode_colour(self.srv.devices[2])), (1, GREEN))

    def test_what_happened_to_each_device_is_recorded(self):
        self.apply(self.state())
        self.assertEqual({k: v["ok"] for k, v in rgb.LAST_APPLY.items()},
                         {d["id"]: True for d in self.inventory})

    def test_a_failing_device_is_recorded_and_logged_by_name(self):
        kb = self.entry("G515 RAPID TKL")
        with mock.patch.object(rc.Device, "set_mode", autospec=True,
                               side_effect=lambda dev, mode: (_ for _ in ()).throw(OSError("unplugged"))
                               if dev.name == "G515 RAPID TKL" else None), \
                mock.patch.object(rgb.applog, "event") as event:
            self.assertEqual(self.apply(self.state()), 1)
        self.assertEqual(rgb.LAST_APPLY[kb["id"]], {"ok": False, "note": "OSError: unplugged"})
        event.assert_any_call("device_apply", ok=False, name="G515 RAPID TKL", id=kb["id"], error="OSError: unplugged")

    def test_the_same_failure_is_logged_once(self):
        with mock.patch.object(rc.Device, "set_mode", side_effect=OSError("unplugged")), \
                mock.patch.object(rgb.applog, "event") as event:
            rgb.LAST_APPLY.clear()
            self.apply(self.state())
            self.apply(self.state())
        self.assertEqual(len([c for c in event.call_args_list if c.args[0] == "device_apply"]), 4)

    def test_identify_blinks_only_that_device_then_puts_colours_back(self):
        first = self.entry("Corsair Vengeance RGB DDR5", 0)
        seen = []
        rgb.identify(self.client, self.state(brightness=10), first["id"],
                     sleep=lambda s: seen.append((mode_colour(self.srv.devices[0]), mode_colour(self.srv.devices[1]))))
        self.assertIn(WHITE, [a for a, _ in seen])
        self.assertIn((0, 0, 0), [a for a, _ in seen])
        self.assertEqual({b for _, b in seen}, {(0, 0, 0)})  # the other stick was never touched
        self.assertEqual(mode_colour(self.srv.devices[0]), (0, 0, 26))  # back to blue at 10 %


class TargetTest(unittest.TestCase):
    def setUp(self):
        self.s = {"color": "0000FF", "mode": "off", "groups": {}, "brightness": 100}

    def test_a_device_or_header_can_be_targeted(self):
        rgb.set_group_color(self.s, "ram-0123abcd", "red")
        rgb.set_group_color(self.s, "fans-0123abcd:2", "00FF00")
        self.assertEqual(self.s["device_colors"], {"ram-0123abcd": "FF0000", "fans-0123abcd:2": "00FF00"})
        self.assertEqual(self.s["mode"], "static")

    def test_a_wider_choice_clears_the_narrower_ones(self):
        for t in ("ram-0123abcd", "fans-0123abcd:1", "fans-0123abcd:2"):
            rgb.set_group_color(self.s, t, "red")
        rgb.set_group_color(self.s, "fans-0123abcd", "white")  # the whole board clears its headers
        self.assertEqual(sorted(self.s["device_colors"]), ["fans-0123abcd", "ram-0123abcd"])
        rgb.set_group_color(self.s, "ram", "white")
        self.assertEqual(sorted(self.s["device_colors"]), ["fans-0123abcd"])
        rgb.set_group_color(self.s, "all", "white")
        self.assertEqual(self.s["device_colors"], {})

    def test_bad_targets_are_refused(self):
        for bad in ("ram-zzzzzzzz", "toaster-0123abcd", "ram-0123abcd:x", "ram:1", "", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                rgb.set_group_color(self.s, bad, "red")

    def test_saved_looks_keep_device_colours_and_refuse_bad_ones(self):
        p = rgb.clean_lighting({"color": "0000FF", "devices": {"ram-0123abcd": "red"}})
        self.assertEqual(p["devices"], {"ram-0123abcd": "FF0000"})
        for bad in ({"nope": "FF0000"}, {"ram-0123abcd": "zz"}, ["ram-0123abcd"]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                rgb.clean_lighting({"color": "0000FF", "devices": bad})


if __name__ == "__main__":
    unittest.main()
