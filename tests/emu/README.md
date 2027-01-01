# The ST's terminal program on an emulated ST, STE, TT and Falcon

`emu_tests.py` uses [EmuMD](https://github.com/neilrackett/emumd), by
[Neil Rackett](https://neilrackett.com/atarist). It starts each computer in EmuMD's fork of Hatari, with the
terminal program that Booster ships (`booster/src/include/term_firmware.h`, built from `term/atarist/`)
in the cartridge port, and checks:

- the picture on the screen, pixel by pixel, in each screen mode the computer can start in;
- that every key reaches Booster, held down too, and that SHIFT, the continue command and the reset work;
- that the screen mode, the TT's speaker and `_conterm` are put back on leaving;
- that the terminal starts again after the reset button, even if a program left a wrong address where TOS
  1.06 and newer keep the cookie jar;
- that the desktop comes up as it does without the cartridge.

**Booster itself does not run here.** A small stand-in (`standin/`) serves the picture and answers the
terminal. EmuMD says nothing about timing or the cartridge bus either: test those on a real computer.

## Running it

It needs Python 3, CMake, a C compiler, SDL2 and libpng (macOS: `brew install cmake sdl2 libpng`), and your
own images of TOS 1.00, 1.02 and 1.04 (ST), 1.62 (STE), 3.06 (TT) and 4.04 (Falcon). They are found by the
version inside, whatever their names, in a `TOS` folder beside this repository, in `$TOS_DIR` or in
`--tos FOLDER`.

```sh
tests/emu/emu_tests.py                      # everything
tests/emu/emu_tests.py tt falcon-vga        # the cases whose names start so
tests/emu/emu_tests.py -j 1                 # one at a time (4 by default)
tests/emu/emu_tests.py --image term/atarist/dist/FIRMWARE.IMG   # a terminal just built
```

All the cases, one at a time, take about half an hour. The first run downloads EmuMD at a fixed commit to `cache/` and builds its Hatari, which takes a few
minutes. Screens and logs are left in `out/`.

A case listed as `known` fails for a reason already understood. When it starts passing, the run fails
until its `known` is taken off.
