# Copyright (C) 2026 EQQX2. SPDX-License-Identifier: GPL-3.0-or-later
"""The GravaStar mouse driver (compx.py) against a mouse in memory. Nothing here opens a real HID device.

  python -m unittest discover -s tests -v
"""
import importlib
import threading
import time
import unittest
from unittest import mock

importlib.import_module("sdk_stub")  # puts the repo on sys.path, keeps logs out of the checkout
import compx
import rgb
import rgbcore_client as rc

RAINBOW = bytes.fromhex("01 00ff00 05 07 49 01 54")


class FakeMouse:
    """The mouse and its receiver, and the HID channel to them."""

    def __init__(self, customer=18, model=2):
        self.flash = bytearray(256)
        self.flash[160:169] = RAINBOW
        self.customer, self.model = customer, model
        self.awake = self.plugged = self.keeps = True
        self.control = False  # a real mouse ignores reads and writes until a program has taken control
        self.busy = 0
        self.dozing = False  # no answer to reads and writes, while the receiver still calls it awake
        self.noise = []
        self.sent, self.replies = [], []

    def find(self):
        return ["path"] if self.plugged else []

    def writes(self):
        return [s for s in self.sent if s[1] == compx.WRITE]

    def colour(self):
        return bytes(self.flash[160:164])

    def write(self, out):
        self.sent.append(bytes(out))
        self.replies = list(self.noise)
        cmd, addr, n, data, status = out[1], out[3] << 8 | out[4], out[5], out[6:16], 0
        if cmd == compx.IDENTIFY:
            data = bytes([1, 2, 3, 4, self.customer, self.model])
        elif cmd == compx.ONLINE:
            self.control = data[0] == 1
            data = bytes([self.awake, 0, 0, 0, self.busy > 0])
            self.busy = max(0, self.busy - 1)
        elif not self.awake or self.dozing or not self.control:
            return  # as the real receiver does: no answer at all
        elif cmd == compx.READ:
            data = bytes(self.flash[addr:addr + n])
        elif cmd == compx.WRITE and self.keeps:
            self.flash[addr:addr + n] = data[:n]
        self.replies.append(compx.closed(bytes([8, cmd, status, out[3], out[4], n]) + bytes(data).ljust(10, b"\0")))

    def read(self, seconds):
        return self.replies.pop(0) if self.replies else None

    def close(self):
        pass


class Core:
    """Stands in for SdkBackend, with one keyboard."""
    core_dir = "openrgb"

    def __init__(self):
        self.calls = []

    def devices(self):
        return [{"index": 0, "name": "Keyboard", "location": "HID: k", "type": 5, "led_count": 1, "modes": ["Static"], "zones": []}]

    def snapshot(self):
        return [{"key": ["Keyboard", "HID: k"], "name": "Keyboard", "mode": "Static"}]

    def restore(self, saved):
        return {"restored": [s["name"] for s in saved], "missing": [], "failed": []}

    def debug(self):
        return {"started": True}

    def __getattr__(self, name):
        return lambda *a, **kw: self.calls.append((name, a, kw))


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMouse()
        self.mouse = compx.Mouse(self.fake)
        self.mouse.take_control()
        self.fake.sent.clear()

    def test_a_static_colour_is_sent_as_the_documented_bytes(self):
        self.assertTrue(self.mouse.set_lighting(lambda now: compx.static(0x102030, now)))
        self.assertEqual([w.hex() for w in self.fake.writes()], ["080700" "00a007" "03102030" "05" "09" "e4" "000000" + "%02x" % (
            (0x55 - (8 + 7 + 0xa0 + 7 + 0x55)) & 0xFF)])

    def test_every_report_adds_up_to_0x55(self):
        self.mouse.is_ours()
        self.mouse.take_control()
        self.mouse.set_lighting(lambda now: compx.static(0xFFFFFF, now))
        for out in self.fake.sent:
            self.assertEqual((len(out), sum(out) & 0xFF), (17, 0x55))

    def test_what_is_already_stored_is_not_written(self):
        self.mouse.set_lighting(lambda now: compx.static(0xFF0000, now))
        n = len(self.fake.writes())
        self.assertFalse(self.mouse.set_lighting(lambda now: compx.static(0xFF0000, now)))
        self.assertEqual(len(self.fake.writes()), n)

    def test_lighting_switched_off_in_the_mouse_is_switched_on_for_a_colour(self):
        self.fake.flash[167:169] = compx.closed([0])
        self.mouse.set_lighting(lambda now: compx.static(0xFF0000, now))
        self.assertEqual(bytes(self.fake.flash[167:169]), compx.closed([1]))

    def test_other_commands_and_addresses_are_refused_before_anything_is_sent(self):
        for cmd, addr, data in ((0x09, 0, b""), (0x05, 0, b""), (compx.WRITE, 0, b"\1\x54"), (compx.WRITE, 160, b"\0" * 10)):
            with self.assertRaises(ValueError):
                self.mouse.request(cmd, addr, data)
        self.assertEqual(self.fake.sent, [])

    def test_reports_that_are_not_the_reply_are_skipped(self):
        other = compx.closed(bytes([8, compx.READ, 0, 0, 0, 9]) + bytes(10))
        self.fake.noise = [compx.closed(bytes([8, 0x0A]) + bytes(14)), other, b"\x08\x08"]
        self.assertEqual(self.mouse.lighting(), RAINBOW)

    def test_control_is_asked_for_again_while_the_receiver_is_busy(self):
        self.fake.busy = 2
        self.assertTrue(self.mouse.take_control())
        self.assertEqual(len(self.fake.sent), 3)

    def test_a_sleeping_mouse_gives_no_control(self):
        self.fake.awake = False
        self.assertFalse(self.mouse.take_control())

    def test_unexpected_lighting_bytes_are_never_written_over(self):
        self.fake.flash[166] ^= 1
        with self.assertRaises(compx.Refused):
            self.mouse.set_lighting(lambda now: compx.static(0xFF0000, now))
        self.assertEqual(self.fake.writes(), [])


class BackendTest(unittest.TestCase):
    def setUp(self):
        self.fake, self.core = FakeMouse(), Core()
        self.originals, self.found = [], threading.Event()
        for obj, name, value in ((compx, "find", self.fake.find), (compx, "WinHid", lambda path: self.fake),
                                 (compx.Mouse, "TIMEOUT", 0.01), (compx.Backend, "SETTLE", 0.04),
                                 (compx.Backend, "LOOK", 0.03), (compx.Backend, "RETRY", 0.02)):
            p = mock.patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)

    def backend(self):
        b = compx.Backend(self.core, on_found=self.found.set, on_original=lambda b: self.originals.append(b.snapshot()))
        self.addCleanup(b.shutdown)
        return b

    def until(self, check, what):
        end = time.monotonic() + 5
        while not check():
            self.assertLess(time.monotonic(), end, "timed out waiting: " + what)
            time.sleep(0.005)

    def device(self, b):
        return next(d for d in rc.Client(b).devices if d.name == compx.NAME)

    def paint(self, b, colour):
        d = self.device(b)
        d.set_mode("static")
        return d.set_color(rc.RGBColor(*bytes.fromhex(colour)))

    def test_the_mouse_is_listed_after_openrgbs_devices_in_the_mouse_group(self):
        devs = rc.Client(self.backend()).devices
        self.assertEqual([d.name for d in devs], ["Keyboard", "GravaStar Mercury M2"])
        info = rgb.describe(devs)[1]
        self.assertEqual((info["group"], info["brand"], info["label"], info["detail"]), ("mouse", "GravaStar", "Mercury M2", "USB"))

    def test_apply_colours_and_switches_off_the_mouse(self):
        b = self.backend()
        client = rc.Client(b)
        state = {"mode": "static", "color": "FF0000", "groups": {}, "brightness": 50}
        rgb.apply(client, state, log=lambda m: None)
        self.until(lambda: self.fake.colour() == b"\x03\x80\0\0", "half red")
        rgb.apply(client, dict(state, mode="off"), log=lambda m: None)
        self.until(lambda: self.fake.colour()[0] == 0, "off")

    def test_a_slider_drag_is_one_write(self):
        b = self.backend()
        for v in range(20):
            self.assertEqual(self.paint(b, "0000%02X" % (v + 1)), 1)
        self.until(lambda: self.fake.colour() == b"\x03\0\0\x14", "the last colour")
        time.sleep(0.1)
        self.assertEqual(len(self.fake.writes()), 1)

    def test_a_sleeping_mouse_gets_the_latest_colour_when_it_wakes(self):
        self.fake.awake = False
        b = self.backend()
        self.paint(b, "FF0000")
        time.sleep(0.1)
        self.paint(b, "00FF00")
        time.sleep(0.1)
        self.assertEqual(self.fake.writes(), [])
        self.fake.awake = True
        self.until(lambda: self.fake.colour() == b"\x03\0\xff\0", "green after waking")
        self.assertEqual(len(self.fake.writes()), 1)

    def test_a_dozing_mouse_the_receiver_calls_awake_is_waited_for_and_is_no_error(self):
        b = self.backend()
        self.fake.dozing = True
        self.paint(b, "FF0000")
        time.sleep(0.3)
        info = b.debug()["gravastar"]
        self.assertEqual((info["waiting"], info["error"], self.fake.writes()), (True, None, []))
        self.fake.dozing = False
        self.until(lambda: self.fake.colour() == b"\x03\xff\0\0", "red after the doze")

    def test_the_original_of_a_sleeping_mouse_is_handed_over_before_the_first_write(self):
        self.fake.awake = False
        b = self.backend()
        self.assertEqual([s["name"] for s in b.snapshot()], ["Keyboard"])
        self.paint(b, "FF0000")
        seen = []
        b._on_original = lambda b: seen.append((b.snapshot()[1]["raw"], len(self.fake.writes())))
        self.fake.awake = True
        self.until(lambda: self.fake.writes(), "a write")
        self.assertEqual(seen, [(RAINBOW.hex(), 0)])

    def test_the_original_is_restored_byte_for_byte(self):
        b = self.backend()
        saved = b.snapshot()
        self.assertTrue(all(rgb.readable(s) for s in saved[1:]))
        self.paint(b, "FF0000")
        self.until(lambda: self.fake.writes(), "a write")
        self.assertEqual(b.restore(saved), {"restored": ["Keyboard", compx.NAME], "missing": [], "failed": []})
        self.until(lambda: bytes(self.fake.flash[160:169]) == RAINBOW, "the original")

    def test_an_original_that_was_off_still_counts_as_read(self):
        self.fake.flash[160:169] = compx.off(RAINBOW)
        self.assertTrue(rgb.readable(self.backend().snapshot()[1]))

    def test_damaged_saved_bytes_are_not_written(self):
        b = self.backend()
        for raw in ("", "zz", "00" * 9, 5):
            self.assertEqual(b.restore([dict(b.snapshot()[1], raw=raw)])["failed"], [compx.NAME])
        time.sleep(0.1)
        self.assertEqual(self.fake.writes(), [])

    def test_a_mouse_that_does_not_keep_a_write_is_not_written_to_forever(self):
        self.fake.keeps = False
        b = self.backend()
        self.paint(b, "FF0000")
        time.sleep(0.5)
        self.assertEqual(len(self.fake.writes()), compx.Backend.MAX_REFUSED)
        self.assertIn("did not keep", b.debug()["gravastar"]["error"])

    def test_control_is_given_back_afterwards(self):
        b = self.backend()
        self.assertFalse(self.fake.control)
        self.fake.keeps = False  # also when it goes wrong
        self.paint(b, "FF0000")
        self.until(lambda: b.debug()["gravastar"]["error"], "the failure")
        self.assertFalse(self.fake.control)

    def test_plugging_in_and_out(self):
        self.fake.plugged = False
        b = self.backend()
        self.assertEqual(len(b.devices()), 1)
        self.assertFalse(self.found.is_set())
        self.fake.plugged = True
        self.assertTrue(self.found.wait(5))
        self.assertEqual(len(b.devices()), 2)
        self.fake.plugged = False
        self.until(lambda: len(b.devices()) == 1, "the mouse to go")

    def test_another_mouse_with_the_same_usb_id_is_left_alone(self):
        self.fake.model = 3
        self.assertEqual(len(self.backend().devices()), 1)
        time.sleep(0.1)
        self.assertEqual({s[1] for s in self.fake.sent}, {compx.IDENTIFY})

    def test_everything_else_goes_to_openrgb(self):
        b = self.backend()
        b.set_mode(0, "Static", key=["Keyboard", "HID: k"])
        b.set_colors(0, [1], key=["Keyboard", "HID: k"], fill=True)
        b.resize_zone(0, 0, 5, key=["Keyboard", "HID: k"])
        self.assertEqual([c[0] for c in self.core.calls], ["set_mode", "set_colors", "resize_zone"])
        self.assertEqual((b.core_dir, b.debug()["started"]), ("openrgb", True))

    def test_a_driver_error_does_not_cost_the_other_devices(self):
        with mock.patch.object(compx, "find", side_effect=OSError("setupapi")):
            self.assertEqual(len(self.backend().devices()), 1)

    def test_shutdown_sends_the_last_colour_and_rescan_carries_on(self):
        b = self.backend()
        self.paint(b, "FF0000")
        b.shutdown()
        self.assertEqual(self.fake.colour(), b"\x03\xff\0\0")
        b.rescan()  # the RAM revive in rgbd shuts down and rescans the same backend
        self.paint(b, "0000FF")
        self.until(lambda: self.fake.colour() == b"\x03\0\0\xff", "blue after the rescan")
        self.assertEqual([c[0] for c in self.core.calls], ["shutdown", "rescan"])


if __name__ == "__main__":
    unittest.main()
