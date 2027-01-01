# Build settings for EmuMD's Hatari, given to CMake by emu_tests.py through
# CMAKE_TOOLCHAIN_FILE (EmuMD's build script takes no CMake options).

# An old XQuartz in /opt/X11 puts libpng 1.5's header ahead of 1.6's, and
# every screenshot then fails. Hatari needs no X11 on macOS.
list(APPEND CMAKE_IGNORE_PREFIX_PATH /opt/X11)
list(APPEND CMAKE_IGNORE_PATH /opt/X11/include /opt/X11/lib)

# SDL2 may be a framework there, which Hatari's build leaves out of the
# program's search path.
list(APPEND CMAKE_BUILD_RPATH /Library/Frameworks)
