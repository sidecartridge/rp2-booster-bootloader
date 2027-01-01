/**
 * Stand-in for Booster in EmuMD: what the ST's terminal program
 * (term/atarist) needs to find on the other side of the cartridge port.
 *
 * It serves the terminal's image, a test picture in the framebuffer and the
 * high resolution table, answers the terminal's commands, and tells it to
 * leave or to reset at a given time. Booster's own code does not run here,
 * except for its command parser (tprotocol.h).
 *
 * Options (--md-option key=value):
 *   image, picture, after   files: the terminal, the picture to show, and the
 *                           one that replaces it once told to leave
 *   leave_ms, reset_ms      when to send the command, in emulated time
 *   setrez                  screen mode to set before the terminal starts
 *   porta                   bits of the YM's port A to set before it starts
 */

#include <stdio.h>
#include <string.h>

#include "mdfw.h"

// Apple silicon defines it too, and tprotocol.h then uses the RP2040's assembly
#undef __ARM_ARCH
#include "tprotocol.h"

// Where the terminal program looks for each thing, from $FA0000 (main.s)
#define TERMINAL_MAX_SIZE 2048
#define BEFORE_OFFSET 0x0C00
#define TRANSTABLE_OFFSET 0x1000
#define FRAMEBUFFER_OFFSET 0x8000
#define FRAMEBUFFER_SIZE 8000
#define COMMAND_OFFSET (FRAMEBUFFER_OFFSET + FRAMEBUFFER_SIZE)
#define TOKEN_OFFSET 0xF000
#define TOKEN_SEED_OFFSET 0xF004

#define COMMAND_NOP 0
#define COMMAND_RESET 1
#define COMMAND_CONTINUE 2
#define COMMAND_TERMINAL 3

// What the terminal sends when ESC is pressed
#define APP_TERMINAL_START 0

// Well after the terminal has read the command, which it does every frame
#define AFTER_COMMAND_MS 500

static uint8_t *rom;
static uint64_t command_ms;
static bool settled;
static TransmissionProtocol last_command;
static bool command_received;
static bool in_terminal;

static void write32(uint32_t offset, uint32_t value) {
  memcpy(rom + offset, &value, sizeof(value));
}

static void send_command(uint32_t command) {
  write32(COMMAND_OFFSET, (command << 16) | (command >> 16));
}

static size_t load(const char *option, uint8_t *to, size_t size) {
  const char *name = mdfw_option(option);
  FILE *file = name ? fopen(name, "rb") : NULL;
  if (!file) return 0;
  size_t count = fread(to, 1, size, file);
  fclose(file);
  return count;
}

static void on_command(const TransmissionProtocol *protocol) {
  last_command = *protocol;
  command_received = true;
}

static void on_checksum_error(const TransmissionProtocol *protocol) {
  mdfw_log("checksum error, command %u\n", protocol->command_id);
}

static void on_rom3_read(void) {
  uint16_t address;
  while (mdfw_rom3_pop(&address)) {
    tprotocol_parse(address ^ 0x8000, on_command, on_checksum_error);
  }
}

// Starts a small program before the terminal, then goes on to the terminal's
// own start, whose address is in the cartridge header.
static void run_before(uint16_t *words, int resolution, int port_bits) {
  uint16_t *code = words + BEFORE_OFFSET / 2;
  if (resolution >= 0) {
    const uint16_t setscreen[] = {
        0x3F3C, 0,                     // move.w #0,-(sp)
        0x3F3C, (uint16_t)resolution,  // move.w #resolution,-(sp)
        0x2F3C, 0xFFFF, 0xFFFF,        // move.l #-1,-(sp): same screen
        0x2F3C, 0xFFFF, 0xFFFF,        // move.l #-1,-(sp)
        0x3F3C, 5,                     // move.w #5,-(sp): Setscreen
        0x4E4E,                        // trap #14
        0x4FEF, 14};                   // lea 14(sp),sp
    memcpy(code, setscreen, sizeof(setscreen));
    code += sizeof(setscreen) / 2;
  }
  if (port_bits) {
    const uint16_t ongibit[] = {
        0x3F3C, (uint16_t)port_bits,  // move.w #port_bits,-(sp)
        0x3F3C, 30,                   // move.w #30,-(sp): Ongibit
        0x4E4E,                       // trap #14
        0x588F};                      // addq.l #4,sp
    memcpy(code, ongibit, sizeof(ongibit));
    code += sizeof(ongibit) / 2;
  }
  const uint16_t jump[] = {0x4EF9, words[4] & 0xFF, words[5]};  // jmp
  memcpy(code, jump, sizeof(jump));
  words[5] = BEFORE_OFFSET;
}

static int app_init(void) {
  static uint8_t image[TERMINAL_MAX_SIZE];
  uint16_t *words = mdfw_rom4();
  rom = (uint8_t *)words;
  command_ms = 0;
  settled = false;
  command_received = false;
  in_terminal = false;

  // No image: no cartridge program, to compare with a bare machine
  size_t size = load("image", image, sizeof(image));
  for (size_t i = 0; i < size / 2; i++) {
    words[i] = (uint16_t)(image[2 * i] << 8 | image[2 * i + 1]);
  }
  int resolution = mdfw_option_int("setrez", -1);
  int port_bits = mdfw_option_int("porta", 0);
  if (size && (resolution >= 0 || port_bits)) {
    run_before(words, resolution, port_bits);
  }

  // Each bit twice, as display_generate_mask_table() does
  for (unsigned i = 0; i < 256; i++) {
    uint16_t mask = 0;
    for (unsigned b = 0; b < 8; b++) {
      if (i & (1u << b)) mask |= (uint16_t)(3u << (2 * b));
    }
    words[TRANSTABLE_OFFSET / 2 + i] = mask;
  }

  load("picture", rom + FRAMEBUFFER_OFFSET, FRAMEBUFFER_SIZE);
  send_command(COMMAND_NOP);
  write32(TOKEN_SEED_OFFSET, 0x12345678);
  mdfw_rom3_set_irq(on_rom3_read);
  return 0;
}

static bool app_poll(void) {
  uint64_t now_ms = mdfw_time_us() / 1000;
  uint64_t leave_ms = (uint64_t)mdfw_option_int("leave_ms", 0);
  uint64_t reset_ms = (uint64_t)mdfw_option_int("reset_ms", 0);
  uint64_t due_ms = leave_ms ? leave_ms : reset_ms;

  if (due_ms && !command_ms && now_ms > due_ms) {
    command_ms = now_ms;
    send_command(leave_ms ? COMMAND_CONTINUE : COMMAND_RESET);
  }
  if (command_ms && !settled && now_ms > command_ms + AFTER_COMMAND_MS) {
    settled = true;
    if (leave_ms) {
      // Seen on the screen only if the terminal is still drawing
      load("after", rom + FRAMEBUFFER_OFFSET, FRAMEBUFFER_SIZE);
    } else {
      send_command(COMMAND_NOP);
    }
  }

  if (!command_received) return false;
  command_received = false;
  uint32_t token = TPROTO_GET_RANDOM_TOKEN(last_command.payload);
  const uint16_t *payload = (const uint16_t *)last_command.payload + 2;
  mdfw_log("command %u, %08x\n", last_command.command_id,
           last_command.payload_size > 4 ? TPROTO_GET_PAYLOAD_PARAM32(payload)
                                         : 0);
  // As in Booster, ESC opens the terminal, where SHIFT does not leave; here it
  // also closes it
  if (last_command.command_id == APP_TERMINAL_START) {
    in_terminal = !in_terminal;
    send_command(in_terminal ? COMMAND_TERMINAL : COMMAND_NOP);
  }
  write32(TOKEN_OFFSET, token);
  write32(TOKEN_SEED_OFFSET, token * 1103515245u + 12345u);
  return true;
}

const mdfw_app_t mdfw_app = {
    .name = MDFW_NAME,
    .version = MDFW_VERSION,
    .init = app_init,
    .poll = app_poll,
};
