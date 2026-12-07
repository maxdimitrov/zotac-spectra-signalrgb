#!/usr/bin/env python3
"""zotac - set the ZOTAC SPECTRA 2.0 lighting on Linux, no SignalRGB needed.

Talks to the controller over the NVIDIA driver's I2C buses (/dev/i2c-N, address
0x49), with the same packets the SignalRGB plugin sends. The card keeps what it
is given through power loss, so one command is enough: nothing has to keep
running. Every setting goes to all five areas (four on the card plus
the external ARGB header), in both the active and the idle
config (the controller switches between them on its own).

Each write is most likely stored in the controller's flash, so zotac reads the
stored config first and skips areas that already match.

Needs read/write access to /dev/i2c-* (group `i2c` on Arch/CachyOS) and the
i2c-dev module. Pure Python, no dependencies.

  zotac static 009bde              one colour, all areas
  zotac slide ff0040 --speed 30    the card's Slide effect
  zotac rainbow --speed 30         the card's moving rainbow
  zotac off                        lights off (stored black)
  zotac dump                       print the stored configs
  zotac id                         find the controller and print its id
"""
import argparse
import ctypes
import fcntl
import glob
import os
import sys
import time

ADDR = 0x49
CONTROLLER_ID = "N666E-1017"
REG = 0xA0
I2C_RDWR = 0x0707
I2C_M_RD = 0x0001

AREAS = {0: "side stripes", 1: "side logo", 2: "backplate stripes", 3: "backplate logo",
         4: "external ARGB"}  # the card's 3-pin 5V header (support bracket)
STATES = (1, 0)  # active, idle
MODES = {"static": 0x00, "slide": 0x07, "rainbow": 0x08}
RAINBOW_COLOUR = (0xFF, 0x00, 0x00)  # the card uses its own colours; this is never shown
MODE_NAMES = {v: k for k, v in MODES.items()}
DEFAULT_SPEED = 20  # the plugin's default Card Effect Speed


class _Msg(ctypes.Structure):
    _fields_ = [("addr", ctypes.c_uint16), ("flags", ctypes.c_uint16),
                ("len", ctypes.c_uint16), ("buf", ctypes.POINTER(ctypes.c_uint8))]


class _RdwrData(ctypes.Structure):
    _fields_ = [("msgs", ctypes.POINTER(_Msg)), ("nmsgs", ctypes.c_uint32)]


# ---------------------------------------------------------------- packets

def parse_hex(text):
    """'009bde' or '#009BDE' -> (0x00, 0x9b, 0xde)."""
    s = text.strip().lstrip("#")
    if len(s) != 6:
        raise ValueError(f"colour must be 6 hex digits, got {text!r}")
    try:
        return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        raise ValueError(f"colour must be 6 hex digits, got {text!r}") from None


def build_packet(rgb, area, state, mode, speed=DEFAULT_SPEED, forward=True, on=True):
    """30-byte config packet, byte for byte what the SignalRGB plugin's
    BuildPacket sends for a one-colour mode (field names from OpenRGB's
    ZotacV2GPUController)."""
    p = [0] * 30
    p[0] = 0x01 if on else 0x00   # on
    p[4] = state                  # 1 = active config, 0 = idle config
    p[5] = area                   # 0-4, syncMode off
    p[6] = mode
    p[7], p[8], p[9] = rgb        # colour1
    p[10] = speed                 # 0x00-0x64
    p[11] = 0x64                  # brightness 100
    p[12] = 1 if forward else 0   # direction
    p[14] = 0x00                  # syncMode off: areas are independent
    p[15] = 0x00                  # circuit
    p[16], p[17], p[18] = 0x93, 0x34, 0xC2  # FireStorm's unused colour2
    p[19] = 0x00                  # colorPreset
    return p


def matches(stored, packet):
    """True if a 32-byte readback already holds what packet would write.
    Compares on, mode, colour, speed, brightness, direction; the readback's
    byte 2 differs from the write packet by design."""
    keep = (0, 6, 7, 8, 9, 10, 11, 12)
    return all(stored[i] == packet[i] for i in keep)


# ---------------------------------------------------------------- I2C

class Controller:
    def __init__(self, bus):
        self.bus = bus
        self.fd = os.open(f"/dev/i2c-{bus}", os.O_RDWR)

    def close(self):
        os.close(self.fd)

    def _xfer(self, parts):
        msgs = (_Msg * len(parts))()
        bufs = []
        for i, (read, data) in enumerate(parts):
            n = data if read else len(data)
            buf = (ctypes.c_uint8 * n)(*(() if read else data))
            bufs.append(buf)
            msgs[i] = _Msg(ADDR, I2C_M_RD if read else 0, n, buf)
        fcntl.ioctl(self.fd, I2C_RDWR, _RdwrData(msgs, len(parts)))
        return [bytes(b) for (read, _), b in zip(parts, bufs) if read]

    def _query(self, cmd):
        self._xfer([(False, cmd)])
        time.sleep(0.005)
        (reply,) = self._xfer([(False, [REG]), (True, 32)])
        time.sleep(0.01)
        return reply

    def identify(self):
        reply = self._query([REG, 0xF1, 0, 0, 0, 0, 0, 0])
        return reply.split(b"\0")[0].decode("ascii", "replace")

    def read_config(self, area, state):
        return self._query([REG, 0xF0, 0, 0, 0, state, area, 0])

    def write(self, packet):
        self._xfer([(False, [REG] + packet)])
        time.sleep(0.05)


def nvidia_buses():
    """/dev/i2c-N numbers of NVIDIA adapters, adapter 1 (DDC port 1) first."""
    found = []
    for path in glob.glob("/sys/bus/i2c/devices/i2c-*/name"):
        with open(path) as f:
            name = f.read().strip()
        if name.startswith("NVIDIA i2c adapter"):
            bus = int(path.split("/")[-2].split("-")[1])
            found.append((0 if name.startswith("NVIDIA i2c adapter 1 ") else 1, bus))
    return [bus for _, bus in sorted(found)]


def open_controller(bus=None):
    """Return a Controller on the bus that answers with CONTROLLER_ID."""
    buses = [bus] if bus is not None else nvidia_buses()
    if not buses:
        sys.exit("zotac: no NVIDIA I2C buses (is the nvidia driver loaded, and i2c-dev?)")
    errors = []
    for b in buses:
        try:
            c = Controller(b)
        except PermissionError:
            sys.exit(f"zotac: no access to /dev/i2c-{b}; add yourself to group i2c and log in again")
        except OSError as e:
            errors.append(f"i2c-{b}: {e.strerror}")
            continue
        try:
            cid = c.identify()
        except OSError as e:
            errors.append(f"i2c-{b}: {e.strerror}")
            c.close()
            continue
        if cid == CONTROLLER_ID:
            return c
        errors.append(f"i2c-{b}: answered {cid!r}")
        c.close()
    sys.exit(f"zotac: no {CONTROLLER_ID} controller found ({'; '.join(errors)})")


# ---------------------------------------------------------------- commands

def apply(c, rgb, mode, speed, forward):
    written = 0
    for state in STATES:
        for area in AREAS:
            packet = build_packet(rgb, area, state, mode, speed, forward)
            if matches(c.read_config(area, state), packet):
                continue
            c.write(packet)
            if not matches(c.read_config(area, state), packet):
                sys.exit(f"zotac: area {area} ({AREAS[area]}) did not take the setting")
            written += 1
    print(f"i2c-{c.bus}: {written} of {len(STATES) * len(AREAS)} configs written"
          + ("" if written else " (already set)"))


def dump(c):
    for state in STATES:
        for area in AREAS:
            r = c.read_config(area, state)
            mode = MODE_NAMES.get(r[6], f"0x{r[6]:02x}")
            print(f"{'active' if state else 'idle  '}  {AREAS[area]:<17}  "
                  f"{'on ' if r[0] else 'off'}  {mode:<6}  #{r[7]:02x}{r[8]:02x}{r[9]:02x}  "
                  f"speed {r[10]:<3} bright {r[11]:<3} {'fwd' if r[12] else 'rev'}")


def speed_arg(text):
    v = int(text)
    if not 1 <= v <= 100:
        raise argparse.ArgumentTypeError("speed must be 1-100")
    return v


def colour_arg(text):
    try:
        return parse_hex(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="zotac", description=__doc__.split("\n\n")[0])
    ap.add_argument("--bus", type=int, help="I2C bus number (default: find it)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("static", help="one steady colour")
    s.add_argument("colour", type=colour_arg, help="hex, e.g. 009bde")
    s = sub.add_parser("slide", help="the card's Slide effect in one colour")
    s.add_argument("colour", type=colour_arg, help="hex, e.g. 009bde")
    s.add_argument("--speed", type=speed_arg, default=DEFAULT_SPEED, help="1-100, default 20")
    s.add_argument("--reverse", action="store_true", help="flow the other way")
    s = sub.add_parser("rainbow", help="the card's moving rainbow, in its own colours")
    s.add_argument("--speed", type=speed_arg, default=DEFAULT_SPEED, help="1-100, default 20")
    s.add_argument("--reverse", action="store_true", help="flow the other way")
    sub.add_parser("off", help="lights off")
    sub.add_parser("dump", help="print the stored configs")
    sub.add_parser("id", help="print the bus and controller id")
    args = ap.parse_args(argv)

    c = open_controller(args.bus)
    try:
        if args.cmd == "static":
            apply(c, args.colour, MODES["static"], DEFAULT_SPEED, True)
        elif args.cmd == "slide":
            apply(c, args.colour, MODES["slide"], args.speed, not args.reverse)
        elif args.cmd == "rainbow":
            apply(c, RAINBOW_COLOUR, MODES["rainbow"], args.speed, not args.reverse)
        elif args.cmd == "off":
            apply(c, (0, 0, 0), MODES["static"], DEFAULT_SPEED, True)
        elif args.cmd == "dump":
            dump(c)
        elif args.cmd == "id":
            print(f"i2c-{c.bus}: {CONTROLLER_ID}")
    finally:
        c.close()


if __name__ == "__main__":
    main()
