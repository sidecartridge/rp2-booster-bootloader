#!/usr/bin/env python3
"""The ST's terminal program on an emulated ST, TT and Falcon, with EmuMD.

Runs the image Booster ships (booster/src/include/term_firmware.h) against a
small stand-in for Booster and checks what the computer shows. Needs Atari's
TOS images, so it runs on a developer's computer, not in CI. See README.md.

  tests/emu/emu_tests.py                     everything
  tests/emu/emu_tests.py tt falcon-vga       the cases whose names start so
  tests/emu/emu_tests.py --list              the cases
  tests/emu/emu_tests.py --image FILE        another terminal: an .IMG or .h
"""

import argparse
import concurrent.futures
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
CACHE = os.path.join(HERE, "cache")
OUT = os.path.join(HERE, "out")
STANDIN = os.path.join(HERE, "standin")
PLUGIN = os.path.join(STANDIN, "build", "stand-in.mdfw")
TERMINAL = os.path.join(REPO, "booster", "src", "include", "term_firmware.h")
TERMINAL_MAX_SIZE = 2048

EMUMD_GIT = "https://github.com/neilrackett/emumd.git"
EMUMD_COMMIT = "6b1cde1fcdc7670de363753c6ea190bc7b13b2a5"
EMUMD = os.path.join(CACHE, "emumd")

# TOS for each machine, found by the version in its header, not by its name
TOS_VERSIONS = {"st": 0x0104, "ste": 0x0162, "tt": 0x0306, "falcon": 0x0404,
                "st-1.00": 0x0100, "st-1.02": 0x0102}
MEMORY_MB = {"st": "1", "ste": "1", "tt": "4", "falcon": "4"}

# When to look, in frames, and when to send the command, in emulated ms:
# the terminal is on the screen, and it has been left. The desktop comes later.
SHOWN = {"st": 300, "ste": 300, "tt": 200, "falcon": 250}
COMMAND_MS = {"st": 6000, "ste": 6000, "tt": 4000, "falcon": 5000}
LEFT = {"st": 600, "ste": 600, "tt": 450, "falcon": 600}
RESTARTED = {"st": 2500, "ste": 2500, "tt": 560, "falcon": 800}
DESKTOP = {"st": 9000, "ste": 9000, "tt": 3300, "falcon": 3800}
TIMEOUT_S = 900

# Falcon video modes (XBIOS VsetMode), as its NVRAM keeps the one to start in
VGA_640X480X16 = 0x001A
VGA_TRUE_COLOUR = 0x0114
VGA_ST_LOW = 0x0192
VGA_ST_MEDIUM = 0x0199
VGA_ST_HIGH = 0x0098
RGB_640X400X16 = 0x012A

# XBIOS Setscreen numbers
ST_LOW, ST_MEDIUM, TT_LOW = 0, 1, 7

# YM port A, bit 6: the speaker on a TT, something else on other machines
TT_SPEAKER_OFF = 0x40

# Odd: a 68000 crashes when it reads a word there
STALE_ADDRESS = 0x12345


def case(machine, what="leave", monitor=None, setrez=None, vmode=None,
         memory=None, porta=None, tos=None, cold=False, known=None):
    return dict(machine=machine, what=what, monitor=monitor, setrez=setrez,
                vmode=vmode, memory=memory or MEMORY_MB[machine], porta=porta,
                tos=tos or machine, cold=cold, known=known)


CASES = {
    "st-low": case("st"),
    "st-medium": case("st", setrez=ST_MEDIUM),
    "st-mono": case("st", monitor="mono"),
    "st-keys": case("st", "keys"),
    "st-mono-keys": case("st", "keys", monitor="mono"),
    "st-mono-reset": case("st", "reset", monitor="mono"),
    "st-keys-port-a": case("st", "keys", porta=TT_SPEAKER_OFF),
    # The reset button after a program left an address in $5A0, the cookie jar's
    "st-stale-cookies": case("st", "stale", cold=True),
    "st-stale-cookies-1.02": case("st", "stale", tos="st-1.02", cold=True),
    "st-stale-cookies-1.00": case("st", "stale", tos="st-1.00", cold=True),
    "ste-stale-cookies": case("ste", "stale", cold=True),
    "st-reset": case("st", "reset"),
    "st-desktop": case("st", "desktop"),
    "ste-low": case("ste"),
    "ste-medium": case("ste", setrez=ST_MEDIUM),
    "ste-mono": case("ste", monitor="mono"),
    "ste-keys": case("ste", "keys"),
    "ste-mono-keys": case("ste", "keys", monitor="mono"),
    "ste-reset": case("ste", "reset"),
    "ste-desktop": case("ste", "desktop"),
    "tt-medium": case("tt"),  # how a TT starts
    # Cold starts, with TOS's memory test. Hatari skips it with over 4 MB
    "tt-cold": case("tt", cold=True),
    "falcon-cold": case("falcon", monitor="vga", vmode=VGA_640X480X16,
                        cold=True),
    "tt-low": case("tt", setrez=TT_LOW),
    "tt-st-low": case("tt", setrez=ST_LOW),
    "tt-st-medium": case("tt", setrez=ST_MEDIUM),
    "tt-mono": case("tt", monitor="mono"),  # 1280x960
    "tt-keys": case("tt", "keys"),
    "tt-mono-keys": case("tt", "keys", monitor="mono"),
    "tt-keys-speaker-off": case("tt", "keys", porta=TT_SPEAKER_OFF),
    "tt-reset": case("tt", "reset"),
    "tt-desktop": case("tt", "desktop"),
    "falcon-vga": case("falcon", monitor="vga", vmode=VGA_640X480X16),
    "falcon-true-colour": case("falcon", monitor="vga", vmode=VGA_TRUE_COLOUR),
    "falcon-st-low": case("falcon", monitor="vga", vmode=VGA_ST_LOW),
    "falcon-st-medium": case("falcon", monitor="vga", vmode=VGA_ST_MEDIUM),
    "falcon-st-high": case("falcon", monitor="vga", vmode=VGA_ST_HIGH),
    "falcon-rgb": case("falcon", monitor="rgb", vmode=RGB_640X400X16),
    "falcon-rgb-14mb": case("falcon", monitor="rgb", vmode=RGB_640X400X16,
                            memory="14"),
    "falcon-vga-14mb": case("falcon", monitor="vga", vmode=VGA_640X480X16,
                            memory="14"),
    "falcon-mono": case("falcon", monitor="mono"),
    "falcon-keys": case("falcon", "keys", monitor="vga", vmode=VGA_640X480X16),
    "falcon-keys-port-a": case("falcon", "keys", monitor="vga",
                               vmode=VGA_640X480X16, porta=TT_SPEAKER_OFF),
    "falcon-reset": case("falcon", "reset", monitor="vga",
                         vmode=VGA_640X480X16),
    "falcon-desktop": case("falcon", "desktop", monitor="vga",
                           vmode=VGA_640X480X16),
}


# In Hatari's log when the computer has crashed
CRASHES = re.compile(r"Halt dialog|CPU halted|double bus|"
                     r"Bus Error writing at address \$1000000", re.I)


class Failure(Exception):
    pass


# ---------------------------------------------------------------------------
# EmuMD, the terminal and TOS
# ---------------------------------------------------------------------------

def prepare(rebuild):
    """EmuMD at its pinned commit, its Hatari and the stand-in."""
    def git(*args):
        subprocess.run(("git", "-C", EMUMD) + args, check=True)

    env = dict(os.environ, EMUMD_CACHE=CACHE,
               CMAKE_TOOLCHAIN_FILE=os.path.join(HERE, "hatari.cmake"))
    if not os.path.isdir(os.path.join(EMUMD, ".git")):
        os.makedirs(EMUMD)
        git("init", "-q")
    head = subprocess.run(["git", "-C", EMUMD, "rev-parse", "-q", "--verify",
                           "HEAD"], capture_output=True, text=True)
    if head.stdout.strip() != EMUMD_COMMIT:
        git("fetch", "-q", "--depth", "1", EMUMD_GIT, EMUMD_COMMIT)
        git("-c", "advice.detachedHead=false", "checkout", "-q", "-f",
            "FETCH_HEAD")
        rebuild = True
    build = os.path.join(CACHE, "hatari-fork", "build", "src")
    bundled = os.path.join(build, "Hatari.app", "Contents", "MacOS", "Hatari")
    plain = os.path.join(build, "hatari")
    if rebuild or not (os.path.exists(bundled) or os.path.exists(plain)):
        print("Building EmuMD's Hatari (a few minutes, once)", flush=True)
        subprocess.run([os.path.join(EMUMD, "hatari", "build-hatari.sh")],
                       env=env, check=True)
    subprocess.run([os.path.join(EMUMD, "tools", "mdfw"), "build", "-f",
                    os.path.join(STANDIN, "mdfw.ini"), "-o", PLUGIN],
                   env=env, check=True)
    return bundled if os.path.exists(bundled) else plain


def read_terminal(path):
    """The terminal's image as the ST reads it, from an .IMG or the .h."""
    with open(path, "rb") as handle:
        data = handle.read()
    if path.endswith(".h"):
        words = re.findall(rb"0x([0-9A-Fa-f]{4})\b", data)
        data = b"".join(int(w, 16).to_bytes(2, "big") for w in words)
    if data[:4] != b"\xab\xcd\xef\x42" or len(data) > TERMINAL_MAX_SIZE:
        sys.exit("%s is not a terminal image" % path)
    return data


def find_tos(folder):
    """Each machine's TOS image in the folder."""
    found = {}
    if os.path.isdir(folder):
        for name in sorted(os.listdir(folder)):
            path = os.path.join(folder, name)
            if not os.path.isfile(path) or not name.lower().endswith(
                    (".img", ".rom", ".tos")):
                continue
            with open(path, "rb") as handle:
                header = handle.read(0x30)
            # EmuTOS has the same header, and "ETOS" in it
            if len(header) < 0x30 or header[0x2C:0x30] == b"ETOS":
                continue
            for machine, version in TOS_VERSIONS.items():
                if header[2:4] == version.to_bytes(2, "big"):
                    found.setdefault(machine, path)
    return found


# ---------------------------------------------------------------------------
# The picture
# ---------------------------------------------------------------------------

WIDTH, HEIGHT = 320, 200


def make_picture():
    """A frame, four different corners, a wedge and a chequerboard: a shift, a
    wrong line length or swapped bytes all show. Rows of 0 and 1."""
    rows = [[0] * WIDTH for _ in range(HEIGHT)]

    def box(left, top, width, height):
        for y in range(top, top + height):
            rows[y][left:left + width] = [1] * width

    box(0, 0, WIDTH, 1)
    box(0, HEIGHT - 1, WIDTH, 1)
    box(0, 0, 1, HEIGHT)
    box(WIDTH - 1, 0, 1, HEIGHT)
    box(4, 4, 24, 24)
    box(292, 4, 24, 8)
    box(4, 188, 8, 8)
    box(300, 172, 8, 24)
    for y in range(40, 160):
        box(40, y, y - 40, 1)
        for x in range(180, 280):
            rows[y][x] = (x // 10 + y // 10) % 2
    return rows


def pack(rows, invert=False):
    flip = 0xFF if invert else 0
    return bytes(int("".join(map(str, row[x:x + 8])), 2) ^ flip
                 for row in rows for x in range(0, WIDTH, 8))


def read_png(path):
    """(width, height, rows of colours), for the PNGs Hatari writes."""
    with open(path, "rb") as handle:
        data = handle.read()
    at, packed, palette = 8, b"", b""
    while at < len(data):
        size, kind = struct.unpack(">I4s", data[at:at + 8])
        chunk = data[at + 8:at + 8 + size]
        at += 12 + size
        if kind == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", chunk[:10])
        elif kind == b"PLTE":
            palette = chunk
        elif kind == b"IDAT":
            packed += chunk
    if depth != 8 or colour not in (2, 3, 6):
        raise Failure("unexpected PNG format in %s" % path)
    size = {2: 3, 3: 1, 6: 4}[colour]
    raw, stride, rows = zlib.decompress(packed), width * size, []
    before = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        kind = raw[start]
        line = bytearray(raw[start + 1:start + 1 + stride])
        for x in range(stride):
            left = line[x - size] if x >= size else 0
            up = before[x]
            corner = before[x - size] if x >= size else 0
            if kind == 1:
                add = left
            elif kind == 2:
                add = up
            elif kind == 3:
                add = (left + up) // 2
            elif kind == 4:
                guess = left + up - corner
                add = min((left, up, corner),
                          key=lambda value: abs(guess - value))
            else:
                break
            line[x] = (line[x] + add) & 0xFF
        before = line
        if colour == 3:
            rows.append([palette[3 * i:3 * i + 3] for i in line])
        else:
            rows.append([bytes(line[i:i + 3]) for i in range(0, stride, size)])
    return width, height, rows


def check_picture(path, picture, invert=False):
    """The whole picture in two colours: twice as wide and as high, or four
    times and centred on a TT's large monitor, with nothing around it."""
    width, height, rows = read_png(path)
    if (width, height) == (2 * WIDTH, 2 * HEIGHT):
        scale = 2
    elif (width, height) == (1280, 960):
        scale = 4
    else:
        raise Failure("the screen is %dx%d, a mode the terminal cannot draw in"
                      % (width, height))
    top = (height - scale * HEIGHT) // 2
    ink, paper = rows[top][0], rows[top + 2 * scale][2 * scale]
    if ink == paper:
        raise Failure("the screen has a single colour")
    if invert:
        ink, paper = paper, ink
    wrong = sum(rows[top + y][x] != (ink if picture[y // scale][x // scale]
                                     else paper)
                for y in range(scale * HEIGHT) for x in range(width))
    if not invert:
        wrong += sum(pixel != paper for row in rows[:top] + rows[height - top:]
                     for pixel in row) if top else 0
    if wrong:
        raise Failure("%d pixels of the picture are wrong" % wrong)


def is_picture(path, picture, invert=False):
    try:
        check_picture(path, picture, invert)
    except Failure:
        return False
    return True


def check_same_desktop(path, reference):
    """The desktop a machine without the cartridge shows, which only lacks the
    cartridge's icon."""
    width, height, rows = read_png(path)
    other = read_png(reference)
    for name, screen in (("this", rows), ("the bare", other[2])):
        pixels = [colour for row in screen for colour in row]
        plain = max(map(pixels.count, set(pixels)))
        if plain > 0.97 * len(pixels):
            raise Failure("%s machine has not reached the desktop" % name)
    if other[:2] != (width, height):
        raise Failure("the desktop is %dx%d, and %dx%d without the cartridge"
                      % ((width, height) + other[:2]))
    wrong = sum(a != b for mine, its in zip(rows, other[2])
                for a, b in zip(mine, its))
    if wrong > 0.05 * width * height:
        raise Failure("the desktop is not the one without the cartridge")


# ---------------------------------------------------------------------------
# A run
# ---------------------------------------------------------------------------

def nvram(vmode):
    """The Falcon's 50 bytes of NVRAM: English, and the video mode."""
    data = bytearray(50)
    data[8:17] = bytes((17, 46, 32, 1, 255, 0, vmode >> 8, vmode & 0xFF, 135))
    total = sum(data[:48]) & 0xFF
    data[48], data[49] = ~total & 0xFF, total
    return bytes(data)


class Run:
    """One machine, from power on. Hatari's debugger writes the machine's
    state to the log at set points: when the terminal starts ("start"), when it
    should be on the screen ("shown") and once it has been left ("left")."""

    STATE = ("echo STATE_%(name)s\\n\ninfo ym\nm $44c-$44d\n"
             "m $484-$485\nm $4f2-$4f6\nm $5a0-$5a4\n"
             "m $ff820e-$ff8212\nm $ff8266-$ff8268\n"
             "m $ff8282-$ff8290\nm $ff82a2-$ff82ae\nm $ff82c0-$ff82c4\n")
    SHOT = "screenshot %(work)s/%(name)s.png\necho DONE_%(name)s\\n\n"

    def __init__(self, tools, name, case, options, end, terminal=True):
        self.work = os.path.join(OUT, name)
        shutil.rmtree(self.work, ignore_errors=True)
        home = os.path.join(self.work, "home")
        # Hatari keeps its files in one of these
        for folder in (".config/hatari", "Library/Application Support/Hatari"):
            os.makedirs(os.path.join(home, folder))
            if case["vmode"]:
                self.write("home/%s/hatari.nvram" % folder,
                           nvram(case["vmode"]))
        os.makedirs(self.path("sd"))
        machine = case["machine"]
        for point in ("start", "shown", "left"):
            text = self.STATE + ("" if point == "start" else self.SHOT)
            self.write(point + ".ini",
                       (text % dict(name=point, work=self.work)).encode())
        points = "b VBL = %d :once :trace :file %s\n" % (SHOWN[machine],
                                                         self.path("shown.ini"))
        if end:
            points += "b VBL = %d :once :trace :file %s\n" % (
                end, self.path("left.ini"))
        if terminal:
            # The cartridge header holds the terminal's start
            points += "b pc & $ffffff = $%x :trace :file %s\n" % (
                tools["start"], self.path("start.ini"))
        self.write("points.ini", points.encode())

        command = [
            tools["hatari"], "--tos", tools["tos"][case["tos"]], "--machine",
            machine, "--memsize", case["memory"], "--harddrive", "none",
            "--md-sd", self.path("sd"), "--sound", "off",
            "--fast-boot", "off" if case["cold"] else "on",
            "--fast-forward", "on", "--statusbar", "off", "--drive-led", "off",
            "--borders", "off", "--screenshot-format", "png",
            "--parse", self.path("points.ini"),
            "--cmd-fifo", self.path("fifo")]
        if machine == "falcon":
            command += ["--dsp", "dummy"]
        if machine == "tt":
            command += ["--addr24", "off"]  # a TT has 32 address lines
        if case["monitor"]:
            command += ["--monitor", case["monitor"]]
        if end:
            command += ["--run-vbls", str(end + 20)]
        options = dict(options, picture=tools["picture"], after=tools["after"])
        if terminal:
            options["image"] = tools["image"]
        for key in ("setrez", "porta"):
            if case[key] is not None:
                options[key] = case[key]
        for key, value in options.items():
            command += ["--md-option", "%s=%s" % (key, value)]
        command += ["--md-firmware", PLUGIN]
        env = dict(os.environ, HOME=home, SDL_VIDEODRIVER="dummy",
                   SDL_AUDIODRIVER="dummy")
        env.pop("XDG_CONFIG_HOME", None)
        with open(self.path("log.txt"), "wb") as log:
            self.process = subprocess.Popen(
                command, cwd=self.work, env=env, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT)

    def path(self, name):
        return os.path.join(self.work, name)

    def write(self, name, data):
        with open(self.path(name), "wb") as handle:
            handle.write(data)

    def log(self):
        with open(self.path("log.txt"), errors="replace") as handle:
            return handle.read()

    def finish(self):
        try:
            code = self.process.wait(TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise Failure("Hatari did not end in %d s" % TIMEOUT_S)
        if code:
            raise Failure("Hatari ended with code %d" % code)
        self.check_alive()

    def check_alive(self):
        crash = CRASHES.search(self.log())
        if crash:
            raise Failure("the computer crashed: %s" % crash.group(0))

    def stop(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()

    def send(self, text):
        with open(self.path("fifo"), "w") as handle:
            handle.write(text + "\n")

    def wait_for(self, ready, what, ask=None):
        """Until the log satisfies ready(), asking Hatari for it if need be."""
        end = time.time() + 120
        while time.time() < end:
            if ready(self.log()):
                return
            if self.process.poll() is not None:
                break
            if ask:
                self.send(ask)
            time.sleep(0.5)
        raise Failure(what)

    def states(self, name):
        """Each time the machine got to a point: its screen mode, _conterm, the
        YM's port A and the Falcon's video registers."""
        found = []
        for part in re.split(r"^STATE_", self.log(), flags=re.M)[1:]:
            if part.split(None, 1)[0] != name:
                continue
            port = re.search(r"^Reg \$0E : \$([0-9A-F]{2})", part, re.M)
            mode = re.search(r"^0000044C: ([0-9a-f]{2})", part, re.M)
            conterm = re.search(r"^00000484: ([0-9a-f]{2})", part, re.M)
            cookies = re.search(r"^000005A0: ((?:[0-9a-f]{2} ){4})", part, re.M)
            header = re.search(r"^000004F2: ((?:[0-9a-f]{2} ){4})", part, re.M)
            if not (port and mode and conterm and cookies and header):
                raise Failure("no machine state in the log")
            found.append(dict(
                conterm=conterm.group(1),
                cookies=int(cookies.group(1).replace(" ", ""), 16),
                header=int(header.group(1).replace(" ", ""), 16),
                mode=int(mode.group(1), 16),
                port=int(port.group(1), 16),
                video=re.findall(r"^00FF82..: (?:[0-9a-f]{2} )+", part,
                                 re.M)))
        return found

    def state(self, name):
        states = self.states(name)
        if not states:
            raise Failure("the terminal did not start" if name == "start"
                          else "no \"%s\" state in the log" % name)
        return states[0]


def check_shown(run, tools, machine):
    check_picture(run.path("shown.png"), tools["rows"])
    if machine == "tt" and not run.state("shown")["port"] & TT_SPEAKER_OFF:
        raise Failure("the TT's speaker is on while the terminal is shown")


def check_put_back(run, machine):
    """The screen mode, the speaker and the keys' setting (_conterm), as they
    were at the start."""
    start, left = run.state("start"), run.state("left")
    faults = []
    if left["mode"] != start["mode"]:
        faults.append("the screen mode (%d, and it was %d)"
                      % (left["mode"], start["mode"]))
    if left["conterm"] != start["conterm"]:
        faults.append("_conterm ($%s, and it was $%s)"
                      % (left["conterm"], start["conterm"]))
    if machine == "falcon" and left["video"] != start["video"]:
        faults.append("the Falcon's video mode")
    if (left["port"] ^ start["port"]) & TT_SPEAKER_OFF:
        faults.append("bit 6 of the YM's port A (a TT's speaker)")
    if faults:
        raise Failure("not put back: " + ", ".join(faults))


def run_leave(tools, name, case):
    machine = case["machine"]
    run = Run(tools, name, case, {"leave_ms": COMMAND_MS[machine]},
              LEFT[machine])
    try:
        run.finish()
        check_shown(run, tools, machine)
        if is_picture(run.path("left.png"), tools["rows"], invert=True):
            raise Failure("the terminal is still on the screen")
        check_put_back(run, machine)
    finally:
        run.stop()


def run_desktop(tools, name, case):
    machine = case["machine"]
    shots = []
    for folder, options, terminal in (
            (name, {"leave_ms": COMMAND_MS[machine]}, True),
            (name + "-bare", {}, False)):
        run = Run(tools, folder, case, options, DESKTOP[machine], terminal)
        try:
            run.finish()
            if terminal:
                check_shown(run, tools, machine)
            shots.append(run.path("left.png"))
        finally:
            run.stop()
    check_same_desktop(*shots)


def run_reset(tools, name, case):
    machine = case["machine"]
    run = Run(tools, name, case, {"reset_ms": COMMAND_MS[machine]},
              RESTARTED[machine])
    try:
        run.finish()
        check_shown(run, tools, machine)
        starts = len(run.states("start"))
        if starts != 2:
            raise Failure("the terminal started %d times, not twice" % starts)
        check_picture(run.path("left.png"), tools["rows"])
    finally:
        run.stop()


def run_keys(tools, name, case):
    """Every key gets to Booster; SHIFT leaves, but not from the terminal."""
    machine = case["machine"]
    run = Run(tools, name, case, {}, None)

    def count(command, scancode="...."):
        return len(re.findall(r"command %d, %s" % (command, scancode),
                              run.log()))

    def press(key, command, scancode, what):
        before = count(command, scancode)
        run.send("hatari-event keypress " + key)
        run.wait_for(lambda log: count(command, scancode) > before, what)

    def press_shift():
        run.send("hatari-event keydown 0x2a")
        time.sleep(2)
        run.send("hatari-event keyup 0x2a")
        time.sleep(1)

    def press_letter(what):
        press("0x1e", 1, "001e", "the letter A did not arrive " + what)

    def press_escape(what):
        press("0x01", 0, "....", "ESC did not arrive " + what)

    try:
        run.wait_for(lambda log: "DONE_shown" in log, "no screen")
        check_shown(run, tools, machine)
        press_letter("from the first screen")
        press_escape("from the first screen")
        press_letter("from the terminal")
        before = count(1, "0030")
        run.send("hatari-event keydown 0x30")
        run.wait_for(lambda log: count(1, "0030") > before + 3,
                     "a key held down does not repeat")
        run.send("hatari-event keyup 0x30")
        press_shift()
        press_letter("after SHIFT in the terminal, which must not leave")
        press_escape("from the terminal")
        press_letter("after the terminal")
        press_shift()
        run.send("hatari-debug parse %s" % run.path("left.ini"))
        run.wait_for(lambda log: "DONE_left" in log, "no state after SHIFT")
        # Another letter: the log shortens lines that repeat
        run.send("hatari-event keypress 0x2e")
        time.sleep(3)
        if count(1, "002e"):
            raise Failure("SHIFT did not leave")
        run.check_alive()
        check_put_back(run, machine)
    finally:
        run.stop()


def run_stale(tools, name, case):
    """The reset button, after a program left wrong addresses in $5A0 and in
    $4F2, where the terminal finds TOS's version."""
    machine = case["machine"]
    run = Run(tools, name, case, {}, None)
    run.write("program.ini", b"w l $5a0 $%x\nw l $4f2 $%x\n" % (
        STALE_ADDRESS, STALE_ADDRESS))
    try:
        run.wait_for(lambda log: "DONE_shown" in log, "no screen")
        check_shown(run, tools, machine)
        run.send("hatari-event keydown 0x2a")  # SHIFT: go on to the desktop
        time.sleep(2)
        run.send("hatari-event keyup 0x2a")
        time.sleep(10)
        run.send("hatari-debug parse %s" % run.path("program.ini"))
        run.send("hatari-shortcut warmreset")
        run.wait_for(lambda log: len(run.states("start")) == 2,
                     "the terminal did not start after the reset")
        time.sleep(3)
        run.send("hatari-debug parse %s" % run.path("left.ini"))
        run.wait_for(lambda log: "DONE_left" in log, "no screen after reset")
        run.check_alive()
        before, after = run.states("start")
        if after["header"] != before["header"]:
            raise Failure("TOS did not put its header's address back in $4F2")
        if (after["cookies"] == STALE_ADDRESS) != (machine == "st"):
            raise Failure("$5A0 is $%x after the reset" % after["cookies"])
        check_picture(run.path("left.png"), tools["rows"])
    finally:
        run.stop()


RUNNERS = {"leave": run_leave, "desktop": run_desktop, "reset": run_reset,
           "keys": run_keys, "stale": run_stale}


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("cases", nargs="*", help="start of the cases' names")
    parser.add_argument("--list", action="store_true", help="list the cases")
    parser.add_argument("--image", default=TERMINAL, help="the terminal")
    parser.add_argument(
        "--tos", default=os.environ.get("TOS_DIR") or
        os.path.join(os.path.dirname(REPO), "TOS"),
        help="folder of TOS images (default: TOS_DIR, or TOS beside the "
             "repository)")
    parser.add_argument("-j", "--jobs", type=int, default=4,
                        help="cases at a time (default: 4)")
    parser.add_argument("--rebuild", action="store_true",
                        help="build EmuMD's Hatari again")
    args = parser.parse_args()

    names = [name for name in CASES
             if not args.cases or name.startswith(tuple(args.cases))]
    if args.list or not names:
        print("\n".join(CASES))
        return 0 if args.list else 1
    terminal = read_terminal(args.image)
    tos = find_tos(args.tos)
    missing = sorted({CASES[name]["tos"] for name in names} - set(tos))
    if missing:
        sys.exit("No TOS in %s for: %s" % (args.tos, ", ".join(
            "%s (%x.%02x)" % (machine, TOS_VERSIONS[machine] >> 8,
                              TOS_VERSIONS[machine] & 0xFF)
            for machine in missing)))

    hatari = prepare(args.rebuild)
    os.makedirs(OUT, exist_ok=True)
    rows = make_picture()
    tools = dict(hatari=hatari, tos=tos, rows=rows,
                 start=int.from_bytes(terminal[9:12], "big"))
    for key, data in (("image", terminal), ("picture", pack(rows)),
                      ("after", pack(rows, invert=True))):
        tools[key] = os.path.join(OUT, key + ".bin")
        with open(tools[key], "wb") as handle:
            handle.write(data)

    def run_case(name):
        try:
            RUNNERS[CASES[name]["what"]](tools, name, CASES[name])
        except Failure as failure:
            return str(failure)
        return None

    failed = 0
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        for name, problem in zip(names, pool.map(run_case, names)):
            known = CASES[name]["known"]
            if problem and known:
                print("known   %-20s %s" % (name, known))
            elif problem:
                failed += 1
                print("FAILED  %-20s %s" % (name, problem))
            elif known:
                failed += 1
                print("FAILED  %-20s passes now: take \"known\" off it" % name)
            else:
                print("ok      %s" % name)
            sys.stdout.flush()
    print("%d of %d failed; screens and logs in %s"
          % (failed, len(names), OUT) if failed
          else "All %d as expected" % len(names))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
