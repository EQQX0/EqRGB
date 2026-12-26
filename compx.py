"""The GravaStar Mercury M2 mouse, which OpenRGB 1.0 does not know: its lighting over HID, and Backend, which adds it to
the devices of rgbcore_client.SdkBackend, so everything above the daemon sees one list.

The mouse keeps its lighting in flash memory, and flash wears with writes. So a colour is written only once it has
stopped changing, and only when it differs from what the mouse already holds.

One request or reply is report 8 with 16 bytes: command, status, address (2, big endian), length, 10 data bytes, check.
The report id and the 16 bytes add up to 0x55. The mouse answers reads and writes only after a program took control with
ONLINE. The protocol was worked out by oh-my-gravastar, VitruvianSoftware and OpenMouse (see THIRD_PARTY_LICENSES.md); no
code of theirs is used.

Copyright (C) 2026 EQQX2
SPDX-License-Identifier: GPL-3.0-or-later
"""
import ctypes
import os
import secrets
import threading
import time
from ctypes import wintypes

import applog

_log = applog.get("compx")

VENDOR = 0x3554
PRODUCTS = (0xF576, 0xF575)  # on its cable, through its receiver; the cable first, as it answers while the mouse charges
USAGE = (0xFF02, 0x02)
REPORT, SIZE = 8, 17  # the report id and the bytes in a report, with the id
CUSTOMER, MODEL = 18, 2  # GravaStar, Mercury M2: other mice share these USB ids

IDENTIFY, ONLINE, WRITE, READ = 0x01, 0x03, 0x07, 0x08
COMMANDS = {IDENTIFY, ONLINE, WRITE, READ}  # nothing else is ever sent: others pair, reset or update the mouse
LIGHT, SWITCH = 160, 167  # flash addresses: [mode, r, g, b, speed, brightness, check] and [on, check]
WRITABLE = {(LIGHT, 7), (SWITCH, 2)}
RECORD = 9  # both together, as read in one go
MODE_OFF, MODE_STATIC = 0, 3
BRIGHTEST = 9  # EqRGB dims the colour itself


def closed(data):
    """data with the byte that makes it add up to 0x55, as every record and report ends."""
    return bytes(data) + bytes([(0x55 - sum(data)) & 0xFF])


def valid(record):
    """Whether these are the lighting bytes of a mouse like this one."""
    return (len(record) == RECORD and sum(record[:7]) & 0xFF == 0x55 and sum(record[7:]) & 0xFF == 0x55
            and record[0] <= 6)


def static(rgb, now):
    speed = now[4] if 1 <= now[4] <= 9 else 5
    return closed([MODE_STATIC, (rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF, speed, BRIGHTEST]) + closed([1])


def off(now):
    return closed([MODE_OFF, *now[1:6]]) + now[7:]


class Refused(Exception):
    """The mouse did not take or keep a write. Not tried forever: every try wears its flash."""


class Mouse:
    """The requests, over an open HID channel with write(bytes), read(seconds) -> bytes or None, and close()."""
    TIMEOUT, TRIES = 0.25, 3

    def __init__(self, hid):
        self._hid = hid

    def request(self, cmd, addr=0, data=b"", length=None):
        """The 16 bytes of the reply. TimeoutError when there is none (the mouse sleeps or is out of range)."""
        length = len(data) if length is None else length
        if cmd not in COMMANDS or (cmd == WRITE and (addr, len(data)) not in WRITABLE):
            raise ValueError("not sending command %d for address %d" % (cmd, addr))
        out = closed(bytes([REPORT, cmd, 0, addr >> 8, addr & 0xFF, length]) + bytes(data).ljust(10, b"\0"))
        for _ in range(1 if cmd == WRITE else self.TRIES):
            self._hid.write(out)
            until = time.monotonic() + self.TIMEOUT
            while (left := until - time.monotonic()) > 0:
                got = self._hid.read(left)
                if got is None:
                    break
                # the mouse also reports on its own (its DPI button), and another program's replies arrive here too
                if (len(got) == SIZE and got[0] == REPORT and got[1] == cmd and sum(got) & 0xFF == 0x55
                        and (cmd not in (READ, WRITE) or got[3:6] == out[3:6])):
                    if got[2]:
                        raise Refused("the mouse refused command %d (status %d)" % (cmd, got[2]))
                    return got[1:]
        raise TimeoutError("the mouse did not answer")

    def is_ours(self):
        r = self.request(IDENTIFY, data=secrets.token_bytes(4) + bytes(4))
        return (r[9], r[10]) == (CUSTOMER, MODEL)

    def _control(self, on):
        return self.request(ONLINE, data=bytes([on]), length=0)

    def take_control(self):
        """Make the mouse answer reads and writes. False when it sleeps or is out of range."""
        for _ in range(20):
            r = self._control(1)
            if r[9] != 1:  # else the receiver is busy
                return r[5] == 1
            time.sleep(0.01)
        raise TimeoutError("the mouse's receiver stays busy")

    def give_back(self):
        try:
            self._control(0)
        except (OSError, Refused):  # TimeoutError too: unplugged, or gone to sleep
            pass

    def lighting(self):
        record = self.request(READ, LIGHT, length=RECORD)[5:5 + RECORD]
        if not valid(record):
            raise Refused("unexpected lighting bytes %s" % record.hex())
        return record

    def set_lighting(self, make):
        """Store make(the current bytes), writing only what differs. Returns whether anything was written."""
        now = self.lighting()
        want = make(now)
        if not valid(want):
            raise ValueError("not writing %s" % want.hex())
        for addr, a, b in ((LIGHT, 0, 7), (SWITCH, 7, 9)):
            if now[a:b] != want[a:b]:
                try:
                    self.request(WRITE, addr, want[a:b])
                except TimeoutError:
                    pass  # it may have been stored all the same: the reading below tells
        if now == want:
            return False
        if self.lighting() != want:
            raise Refused("the mouse did not keep the lighting written to it")
        return True

    def close(self):
        self._hid.close()


# ---------------------------------------------------------------- Windows HID
class _Guid(ctypes.Structure):
    _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]


class _Interface(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("guid", _Guid), ("flags", wintypes.DWORD), ("reserved", ctypes.c_void_p)]


class _Caps(ctypes.Structure):
    _fields_ = [("usage", wintypes.USHORT), ("page", wintypes.USHORT), ("input", wintypes.USHORT),
                ("output", wintypes.USHORT), ("rest", wintypes.USHORT * 60)]


class _Overlapped(ctypes.Structure):
    _fields_ = [("internal", ctypes.c_void_p), ("internal_high", ctypes.c_void_p), ("offset", ctypes.c_uint64),
                ("event", ctypes.c_void_p)]


_INVALID = ctypes.c_void_p(-1).value
_dlls = None


def _win():
    """kernel32, hid and setupapi with the argument types of what is used here."""
    global _dlls
    if _dlls is None:
        k, h, s = (ctypes.WinDLL(n, use_last_error=True) for n in ("kernel32", "hid", "setupapi"))
        p, dw = ctypes.c_void_p, wintypes.DWORD
        for dll, name, res, args in (
                (k, "CreateFileW", p, (wintypes.LPCWSTR, dw, dw, p, dw, dw, p)), (k, "CloseHandle", wintypes.BOOL, (p,)),
                (k, "CreateEventW", p, (p, wintypes.BOOL, wintypes.BOOL, p)), (k, "CancelIoEx", wintypes.BOOL, (p, p)),
                (k, "ReadFile", wintypes.BOOL, (p, p, dw, p, p)), (k, "WriteFile", wintypes.BOOL, (p, p, dw, p, p)),
                (k, "WaitForSingleObject", dw, (p, dw)), (k, "GetOverlappedResult", wintypes.BOOL, (p, p, p, wintypes.BOOL)),
                (h, "HidD_GetHidGuid", None, (p,)), (h, "HidD_GetPreparsedData", ctypes.c_ubyte, (p, p)),
                (h, "HidD_FreePreparsedData", ctypes.c_ubyte, (p,)), (h, "HidP_GetCaps", ctypes.c_long, (p, p)),
                (s, "SetupDiGetClassDevsW", p, (p, wintypes.LPCWSTR, p, dw)),
                (s, "SetupDiEnumDeviceInterfaces", wintypes.BOOL, (p, p, p, dw, p)),
                (s, "SetupDiGetDeviceInterfaceDetailW", wintypes.BOOL, (p, p, p, dw, p, p)),
                (s, "SetupDiDestroyDeviceInfoList", wintypes.BOOL, (p,))):
            f = getattr(dll, name)
            f.restype, f.argtypes = res, args
        _dlls = k, h, s
    return _dlls


def _hid_paths():
    _, h, s = _win()
    guid = _Guid()
    h.HidD_GetHidGuid(ctypes.byref(guid))
    devs = s.SetupDiGetClassDevsW(ctypes.byref(guid), None, None, 0x12)  # present, device interfaces
    if devs == _INVALID:
        return
    try:
        for n in range(4096):
            it = _Interface(size=ctypes.sizeof(_Interface))
            if not s.SetupDiEnumDeviceInterfaces(devs, None, ctypes.byref(guid), n, ctypes.byref(it)):
                return
            need = wintypes.DWORD()
            s.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(it), None, 0, ctypes.byref(need), None)
            if need.value < 8:
                continue
            buf = ctypes.create_string_buffer(need.value)
            size = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6  # cbSize of the fixed part, then the path at 4
            ctypes.memmove(buf, ctypes.byref(wintypes.DWORD(size)), 4)
            if s.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(it), buf, need, None, None):
                yield ctypes.wstring_at(ctypes.addressof(buf) + 4)
    finally:
        s.SetupDiDestroyDeviceInfoList(devs)


def _is_channel(path):
    """Whether this is the collection that takes our reports. Asks Windows; sends the device nothing."""
    k, h, _ = _win()
    f = k.CreateFileW(path, 0, 3, None, 3, 0, None)
    if f in (None, _INVALID):
        return False
    try:
        data, caps = ctypes.c_void_p(), _Caps()
        if not h.HidD_GetPreparsedData(f, ctypes.byref(data)):
            return False
        h.HidP_GetCaps(data, ctypes.byref(caps))
        h.HidD_FreePreparsedData(data)
        return (caps.page, caps.usage) == USAGE and caps.input == caps.output == SIZE
    finally:
        k.CloseHandle(f)


def find():
    """The HID paths a Mercury M2 may be behind, the cable's first."""
    if os.name != "nt":
        return []
    ids = ["vid_%04x&pid_%04x" % (VENDOR, p) for p in PRODUCTS]
    found = [(i, path) for path in _hid_paths() for i, text in enumerate(ids) if text in path.lower()]
    return [path for _, path in sorted(found) if _is_channel(path)]


class WinHid:
    def __init__(self, path):
        self._k = _win()[0]
        # read and write, shared, so GravaStar's own web page can stay open
        self._f = self._k.CreateFileW(path, 0xC0000000, 3, None, 3, 0x40000000, None)
        if self._f in (None, _INVALID):
            raise ctypes.WinError(ctypes.get_last_error())
        self._event = self._k.CreateEventW(None, True, False, None)

    def _io(self, fn, buf, seconds):
        """The number of bytes moved, or None when it took longer than `seconds`."""
        over, done = _Overlapped(event=self._event), wintypes.DWORD()
        if not fn(self._f, buf, SIZE, None, ctypes.byref(over)):
            if ctypes.get_last_error() != 997:  # ERROR_IO_PENDING
                raise ctypes.WinError(ctypes.get_last_error())
            if self._k.WaitForSingleObject(self._event, max(1, int(seconds * 1000))) != 0:
                self._k.CancelIoEx(self._f, ctypes.byref(over))
        # waits for a cancelled request to end too: Windows writes to `over` and `buf` until then
        if not self._k.GetOverlappedResult(self._f, ctypes.byref(over), ctypes.byref(done), True):
            if ctypes.get_last_error() == 995:  # ERROR_OPERATION_ABORTED
                return None
            raise ctypes.WinError(ctypes.get_last_error())
        return done.value

    def write(self, data):
        if self._io(self._k.WriteFile, ctypes.create_string_buffer(bytes(data), SIZE), 1) is None:
            raise TimeoutError("the mouse's receiver did not take the request")

    def read(self, seconds):
        buf = ctypes.create_string_buffer(SIZE)
        n = self._io(self._k.ReadFile, buf, seconds)
        return None if n is None else buf.raw[:n]

    def close(self):
        self._k.CloseHandle(self._event)
        self._k.CloseHandle(self._f)


# ---------------------------------------------------------------- the daemon's backend
NAME, WHERE = "GravaStar Mercury M2", "HID: GravaStar 3554"  # the same on its cable and its receiver, so its id is too
KEY = [NAME, WHERE]
MODES = ("Static", "Off")


class Backend:
    """SdkBackend (`core`) plus the mouse. Requests carry a device key; those for the mouse stay here and the rest go
    to core. Colours are handed to a thread, so a slow or sleeping mouse never holds up the other devices.

    on_found() is called when the mouse appears after the start. on_original(self) is called once its lighting is first
    read, if that was not possible at the start, and before anything is written to it."""
    SETTLE = 0.25  # seconds a colour must stay the same before it is written
    LOOK = 10      # seconds between looks for the mouse
    RETRY = 1      # seconds before trying a sleeping mouse again
    MAX_REFUSED = 3
    FLUSH = 1.5    # seconds shutdown() waits for a colour still to be written

    def __init__(self, core, on_found=None, on_original=None):
        self._core, self._on_found, self._on_original = core, on_found, on_original
        self._io = threading.Lock()  # one conversation with the mouse at a time; never held during a callback
        self._cond = threading.Condition()  # guards the fields below
        self._paths = None      # where find() last saw it
        self._listed = False
        self._original = None   # its lighting as first read
        self._want = None       # (a function for set_lighting, when to write it), or None
        self._refused = 0
        self._active = 0
        self._error = None
        self._look()
        self._start()

    def __getattr__(self, name):
        if name == "_core":
            raise AttributeError(name)
        return getattr(self._core, name)

    def _start(self):
        self._stop = threading.Event()
        threading.Thread(target=self._run, args=(self._stop,), daemon=True, name="gravastar").start()

    # -- the mouse
    def _talk(self, path, fn):
        with self._io:
            mouse = Mouse(WinHid(path))
            try:
                return fn(mouse) if mouse.is_ours() else None
            finally:
                mouse.close()

    def _awake(self, fn):
        """fn(mouse) with control of it, or None when no mouse of ours is awake."""
        def go(mouse):
            try:
                return (fn(mouse),) if mouse.take_control() else None
            except TimeoutError:  # it dozes after a few idle seconds, while its receiver still calls it awake
                return None
            finally:
                mouse.give_back()

        for path in find():
            got = self._talk(path, go)
            if got is not None:
                return got[0]
        return None

    def _look(self):
        """See whether the mouse is there. Its receiver says which mouse it has even while that sleeps."""
        try:
            paths = find()
            if paths != self._paths or (paths and not self._listed):
                listed = any([self._talk(p, lambda m: True) for p in paths])
                if listed != self._listed:
                    _log.info("%s %s", NAME, "found" if listed else "gone")
                self._paths, self._listed = paths, listed
            if self._listed and self._original is None:
                self._read_original()
        except Exception as e:
            self._note(e)

    def _read_original(self):
        record = self._awake(lambda m: m.lighting())
        if record is not None:
            _log.info("%s lighting was %s", NAME, record.hex())
            with self._cond:
                self._original = record
        return record is not None

    def _note(self, e):
        text = "%s: %s" % (type(e).__name__, e)
        if text != self._error:  # once, not at every try
            _log.warning("%s: %s", NAME, text)
        self._error = text

    def _ask(self, make, active):
        with self._cond:
            self._want, self._refused, self._active = (make, time.monotonic() + self.SETTLE), 0, active
            self._cond.notify_all()

    def _run(self, stop):
        look = time.monotonic() + self.LOOK
        while not stop.is_set():
            with self._cond:
                due = min(look, self._want[1] if self._want else look)
                if (left := due - time.monotonic()) > 0:
                    self._cond.wait(left)
                    continue  # look again: a newer colour moves the time
                want = self._want
            if time.monotonic() >= look:
                known, had = self._listed, self._original
                self._look()
                look = time.monotonic() + self.LOOK
                if self._original is not had:
                    self._call(self._on_original, self)
                if self._listed and not known:
                    self._call(self._on_found)
            elif want:
                self._deliver(want, stop)

    def _deliver(self, want, stop):
        done = refused = False
        try:
            if self._original is None and self._read_original():
                self._call(self._on_original, self)
            if self._original is not None and not stop.is_set():
                done = self._awake(lambda m: (m.set_lighting(want[0]),)) is not None
                if done:
                    self._error = None
        except Exception as e:
            self._note(e)
            refused = isinstance(e, Refused)
        with self._cond:
            if self._want is want:  # else a newer colour came in meanwhile
                self._refused += refused
                give_up = self._refused >= self.MAX_REFUSED
                self._want = None if done or give_up else (want[0], time.monotonic() + self.RETRY)
                self._cond.notify_all()

    @staticmethod
    def _call(fn, *args):
        try:
            if fn:
                fn(*args)
        except Exception:
            _log.exception("%s: a callback failed", NAME)

    # -- backend interface (same as SdkBackend)
    def _mine(self, key):
        return key is not None and list(key) == KEY

    def devices(self):
        out = self._core.devices()
        if self._listed:
            info = [{"name": m, "color_mode": 2 * (m == "Static"), "flags": 0, "colors": int(m == "Static"),
                     "colors_min": None, "colors_max": None, "brightness": None, "brightness_min": None,
                     "brightness_max": None} for m in MODES]
            out = out + [{"index": len(out), "name": NAME, "vendor": "GravaStar", "description": "GravaStar mouse",
                          "location": WHERE, "serial": "", "type": 6, "led_count": 1, "active_mode": self._active,
                          "modes": list(MODES), "mode_info": info,
                          "zones": [{"name": "Mouse", "type": 0, "leds": 1, "leds_min": 1, "leds_max": 1}]}]
        return out

    def set_mode(self, dev, name, key=None):
        if not self._mine(key):
            return self._core.set_mode(dev, name, key=key)
        if str(name).lower() == "off":
            self._ask(off, MODES.index("Off"))
        elif str(name).lower() == "static":
            self._active = MODES.index("Static")  # the colour that follows is what gets written
        else:
            raise ValueError("Mode %s not found on %s" % (name, NAME))

    def set_colors(self, dev, colors, key=None, fill=False):
        if not self._mine(key):
            return self._core.set_colors(dev, colors, key=key, fill=fill)
        if not isinstance(colors, (list, tuple)) or not colors:
            raise ValueError("no colours given")
        colour = colors[0]
        if not isinstance(colour, int) or isinstance(colour, bool) or not 0 <= colour <= 0xFFFFFF:
            raise ValueError("colours must be whole numbers from 0 to 0xFFFFFF")
        if MODES[self._active] == "Off":
            return 2
        self._ask(lambda now: static(colour, now), self._active)
        return 1

    def resize_zone(self, dev, zone, n, key=None):
        if self._mine(key):
            raise ValueError("%s has a fixed number of LEDs" % NAME)
        return self._core.resize_zone(dev, zone, n, key=key)

    def snapshot(self):
        out = self._core.snapshot()
        raw = self._original
        if self._listed and raw is not None:
            out = out + [{"key": KEY, "name": NAME, "type": 6, "mode": "Off" if raw[0] == MODE_OFF else "Static",
                          "raw": raw.hex()}]
        return out

    def restore(self, saved):
        mine = [s for s in saved if self._mine(s.get("key"))]
        res = self._core.restore([s for s in saved if not self._mine(s.get("key"))])
        for s in mine:
            try:
                raw = bytes.fromhex(s.get("raw"))
            except (TypeError, ValueError):
                raw = b""
            if not self._listed:
                res["missing"].append(NAME)
            elif not valid(raw):
                res["failed"].append(NAME)
            else:
                self._ask(lambda now, raw=raw: raw, MODES.index("Off" if raw[0] == MODE_OFF else "Static"))
                res["restored"].append(NAME)
        return res

    def debug(self):
        return dict(self._core.debug(), gravastar={
            "listed": self._listed, "waiting": self._want is not None, "error": self._error,
            "original": self._original.hex() if self._original else None})

    def rescan(self):
        self._core.rescan()
        self._look()
        if self._stop.is_set():
            self._start()

    def shutdown(self):
        """Write a colour still waiting, unless the mouse sleeps, then stop. rescan() starts it again."""
        with self._cond:
            if self._want:
                self._want = (self._want[0], 0)
                self._cond.notify_all()
                self._cond.wait_for(lambda: not self._want or self._want[1], self.FLUSH)
            self._stop.set()
            self._cond.notify_all()
        self._core.shutdown()
