"""
FabLab Winterthur - Lötkurs Handlöten, Release 2.1
Firmware for the Raspberry Pi Pico (MicroPython)

Praxis 2:
    GP0..GP5   led1..led6   -> BSS138 Q60..Q65 -> LEDs (high = LED on)
    GP8        led_bus_din  -> BSS138 Q73 (level shifter, INVERTING!)
                               -> 3x WS2812-type RGB LEDs (LED66..LED68)

Praxis 3 (all through 1k series resistors R80..R83, 10k pull-ups to +3V3_SW):
    GP16  data    -> IC60 DATA            (button SW64 pulls it low)
    GP17  clk     -> U60 Schmitt trigger -> IC60/IC61 CLOCK
                                          (button SW63 pulls it low,
                                           C64 100n debounces it)
    GP18  strobe  -> IC60/IC61 STROBE
    GP19  en      -> IC60/IC61 OUTPUT_ENABLE

    16-bit shift register chain, visible LEDs:
        bit 0..5 (IC60 Q1..Q6) -> LED69..LED74   (labels 0..5)
        bit 15   (IC61 Q8)     -> LED75          (label 15)
        bit 6..14 only on test points TP60..TP68

    Praxis 3 is powered through SW60 ("Power Enable"). The Pico only drives
    the four lines while SW60 is on; otherwise they stay high impedance, so
    the shift registers are never powered through their inputs.
    With the lines released, the pull-ups hold clk/strobe/en high, so the
    buttons work on their own: SW64 sets the data bit (released = 1,
    pressed = 0), every release of SW63 shifts one bit.
"""

import array
import math
import rp2
from machine import Pin
from time import sleep_ms, ticks_ms, ticks_diff
import uasyncio as asyncio


# ============================================================
# Configuration parameters
# ============================================================

# --- Praxis 2: RGB LEDs ---
NUM_LEDS = 3                      # Number of WS2812-type LEDs
WS2812_PIN_NUM = 8                # GPIO to the level shifter Q73
WS2812_INVERTED = True            # Q73 inverts: GPIO high = DIN low
RGB_MAX_BRIGHTNESS = 0.25         # 0.0 ... 1.0 (full brightness is glaring)
BRIGHTNESS_PERIOD_MS = 10 * 1000  # Full brightness cycle: 10 seconds

# --- Praxis 2: single LEDs ---
NUM_DEBUG_LEDS = 6
DEBUG_PIN_NUMS = [0, 1, 2, 3, 4, 5]

# --- Praxis 3: shift registers ---
SR_DATA_PIN = 16
SR_CLK_PIN = 17
SR_STROBE_PIN = 18
SR_EN_PIN = 19
SR_BITS = 16                      # Two cascaded 74HCT4094
SR_STEP_MS = 150                  # Running-light speed in auto mode
SR_PHASE_MS = 1                   # Clock low/high time. The CLK line has an
                                  # RC filter (1k / 100n, ~0.1 ms) in front of
                                  # the Schmitt trigger: keep this >= 1 ms.
SR_MANUAL_TIMEOUT_MS = 20 * 1000  # Back to auto mode after 20 s without a
                                  # button press
SR_POLL_MS = 10                   # Button / power switch polling interval


# ============================================================
# WS2812 PIO program
# ============================================================
#
# One bit = 10 PIO cycles at 8 MHz = 1.25 us:
#   "0": 3 cycles high (375 ns), 7 cycles low
#   "1": 7 cycles high (875 ns), 3 cycles low
#
# The "0" high time is a bit longer than in the usual MicroPython example
# (250 ns), because the level shifter Q73 shortens the high pulses slightly
# (turn-off delay plus the rise time through the 1k pull-up R79).
#
# Two variants: the inverted one drives the opposite levels, because Q73
# inverts the signal. Its idle level is high, which keeps DIN low (= reset).

# T1 = high time of every bit, T2 = additional high time of a "1",
# T3 = low time. They are defined inside the PIO functions, because the
# PIO assembler runs these functions without the module globals.


@rp2.asm_pio(
    sideset_init=rp2.PIO.OUT_LOW,
    out_shiftdir=rp2.PIO.SHIFT_LEFT,
    autopull=True,
    pull_thresh=24
)
def ws2812():
    T1 = 3
    T2 = 4
    T3 = 3

    wrap_target()
    label('bitloop')
    out(x, 1).side(0) [T3 - 1]
    jmp(not_x, 'do_zero').side(1) [T1 - 1]
    jmp('bitloop').side(1) [T2 - 1]
    label('do_zero')
    nop().side(0) [T2 - 1]
    wrap()


@rp2.asm_pio(
    sideset_init=rp2.PIO.OUT_HIGH,
    out_shiftdir=rp2.PIO.SHIFT_LEFT,
    autopull=True,
    pull_thresh=24
)
def ws2812_inverted():
    T1 = 3
    T2 = 4
    T3 = 3

    wrap_target()
    label('bitloop')
    out(x, 1).side(1) [T3 - 1]
    jmp(not_x, 'do_zero').side(0) [T1 - 1]
    jmp('bitloop').side(0) [T2 - 1]
    label('do_zero')
    nop().side(1) [T2 - 1]
    wrap()


# ============================================================
# Create WS2812 StateMachine
# ============================================================

sm = rp2.StateMachine(
    0,
    ws2812_inverted if WS2812_INVERTED else ws2812,
    freq=8_000_000,
    sideset_base=Pin(WS2812_PIN_NUM)
)

sm.active(1)


# ============================================================
# Debug LEDs (Praxis 2)
# ============================================================

debug_leds = [
    Pin(pin_num, Pin.OUT, value=0)
    for pin_num in DEBUG_PIN_NUMS
]


# ============================================================
# Pico onboard LED
# ============================================================

pico_led = Pin("LED", Pin.OUT)


# ============================================================
# WS2812 functions
# ============================================================

def ws2812_write(led_data):
    """
    Send color data to the WS2812 LEDs.
    """
    ar = array.array("I", led_data)
    sm.put(ar, 8)
    # Short delay to ensure the data is latched (reset > 50 us)
    sleep_ms(1)


def rgb_to_grb(r, g, b):
    """
    Convert RGB values to the GRB format required by WS2812.
    """
    return (g << 16) | (r << 8) | b


# ============================================================
# HSV to RGB conversion
# ============================================================

def hsv_to_rgb(hue, saturation, value):
    """
    Convert HSV values (each 0.0 - 1.0) to RGB (each 0.0 - 1.0).
    """
    if saturation == 0.0:
        return (value, value, value)

    i = int(hue * 6.0)
    f = (hue * 6.0) - i
    p = value * (1.0 - saturation)
    q = value * (1.0 - (saturation * f))
    t = value * (1.0 - (saturation * (1.0 - f)))
    i = i % 6

    if i == 0:
        return (value, t, p)
    if i == 1:
        return (q, value, p)
    if i == 2:
        return (p, value, t)
    if i == 3:
        return (p, q, value)
    if i == 4:
        return (t, p, value)
    return (value, p, q)


# ============================================================
# Praxis 2: comet effect on GP0-5
# ============================================================

async def comet_effect():

    tail_length = 3
    delay = 100  # milliseconds

    while True:
        for i in range(NUM_DEBUG_LEDS):

            for led in debug_leds:
                led.off()

            for j in range(tail_length):
                index = (i - j + NUM_DEBUG_LEDS) % NUM_DEBUG_LEDS
                debug_leds[index].on()

            await asyncio.sleep_ms(delay)


# ============================================================
# Praxis 2: WS2812 smooth color transition
# ============================================================

async def smooth_color_transition_with_oscillating_brightness():

    # Different starting hue for each WS2812
    start_hues = [0.0, 0.33, 0.67]

    delay = 50
    start_time = ticks_ms()

    while True:

        elapsed_time = ticks_diff(ticks_ms(), start_time)

        # Brightness goes smoothly 0 -> 1 -> 0 over BRIGHTNESS_PERIOD_MS,
        # scaled down to RGB_MAX_BRIGHTNESS
        brightness = (
            math.sin(2 * math.pi * (elapsed_time / BRIGHTNESS_PERIOD_MS)) + 1
        ) / 2 * RGB_MAX_BRIGHTNESS

        led_colors = []

        for start_hue in start_hues:

            # Continuously rotate through the hue spectrum
            hue = (start_hue + (elapsed_time / 255.0)) % 1.0

            r, g, b = hsv_to_rgb(hue, 1.0, brightness)

            led_colors.append(
                rgb_to_grb(int(r * 255), int(g * 255), int(b * 255))
            )

        ws2812_write(led_colors)

        await asyncio.sleep_ms(delay)


# ============================================================
# Praxis 3: shift registers
# ============================================================

class ShiftRegister:
    """
    Drives the 74HCT4094 chain through GP16..GP19.

    All four lines are released (high impedance) whenever the Pico does not
    actively shift, so that
      - nothing is driven while SW60 ("Power Enable") is off, and
      - the buttons SW63/SW64 can be read and used for manual mode.
    Released lines are pulled high by R75..R78 (only while SW60 is on).
    """

    def __init__(self):
        self.data = Pin(SR_DATA_PIN)
        self.clk = Pin(SR_CLK_PIN)
        self.strobe = Pin(SR_STROBE_PIN)
        self.en = Pin(SR_EN_PIN)
        self.release()

    def release(self):
        """
        Release all lines. No internal pulls on data/clk/strobe, they would
        form a divider with the 10k pull-ups. EN gets the internal pull-down
        to sense SW60: with SW60 on, the 10k pull-up wins (reads 1); with
        SW60 off, the pull-up rail is dead and the pull-down reads 0.
        """
        self.data.init(Pin.IN, None)
        self.clk.init(Pin.IN, None)
        self.strobe.init(Pin.IN, None)
        self.en.init(Pin.IN, Pin.PULL_DOWN)

    def powered(self):
        """True if SW60 is on (pull-up on the EN line is powered)."""
        return self.en.value() == 1

    def button_pressed(self):
        """
        True if SW63 (clock) or SW64 (data) is pressed.
        Only valid while the lines are released and SW60 is on.
        """
        return self.data.value() == 0 or self.clk.value() == 0

    async def _drive(self):
        # Idle levels equal the pull-up levels, so taking over and releasing
        # the lines never creates an edge (no stray clock).
        self.clk.init(Pin.OUT, value=1)
        self.strobe.init(Pin.OUT, value=1)
        self.en.init(Pin.OUT, value=1)
        self.data.init(Pin.OUT, value=1)

    async def _clock_bit(self, bit):
        # The 4094 shifts on the rising clock edge.
        self.data.value(bit)
        self.clk.value(0)
        await asyncio.sleep_ms(SR_PHASE_MS)
        self.clk.value(1)
        await asyncio.sleep_ms(SR_PHASE_MS)

    async def shift_in(self, bits, latch=True):
        """
        Shift a sequence of bits (first element is shifted in first).
        With latch=True, the outputs only change after all bits are in
        (STROBE low while shifting, high afterwards).
        """
        await self._drive()
        if latch:
            self.strobe.value(0)
        for bit in bits:
            await self._clock_bit(bit)
        self.strobe.value(1)
        await asyncio.sleep_ms(SR_PHASE_MS)
        self.release()

    async def show(self, word):
        """
        Show a 16-bit word: bit 0 -> IC60 Q1 (LED "0"),
        bit 15 -> IC61 Q8 (LED "15"). Bit 15 is shifted in first.
        """
        await self.shift_in(
            [(word >> i) & 1 for i in range(SR_BITS - 1, -1, -1)]
        )

    async def blink_enable(self, times, period_ms=300):
        """Toggle OUTPUT_ENABLE: all outputs off/on (tests the EN line)."""
        await self._drive()
        for _ in range(times):
            self.en.value(0)
            await asyncio.sleep_ms(period_ms // 2)
            self.en.value(1)
            await asyncio.sleep_ms(period_ms // 2)
        self.release()

    async def self_test(self):
        """
        Run after SW60 is switched on:
          1. all outputs on    (DATA, CLOCK and STROBE work)
          2. blink 3x          (OUTPUT_ENABLE works)
          3. all outputs off
        """
        await self.show(0xFFFF)
        await asyncio.sleep_ms(500)
        await self.blink_enable(3)
        await self.show(0x0000)
        await asyncio.sleep_ms(300)


async def shift_register_demo():
    """
    Auto mode: a single "1" travels through the whole 16-bit chain, one
    clock per step. It lights LED 0..5, disappears into the test points
    (bits 6..14) and comes back at LED 15 - which shows how the two shift
    registers are cascaded.

    Manual mode: as soon as SW63 or SW64 is pressed, the Pico releases all
    lines and only watches. After SR_MANUAL_TIMEOUT_MS without a press it
    returns to auto mode.
    """
    sr = ShiftRegister()
    was_powered = False
    manual = False
    last_press = ticks_ms()
    last_step = ticks_ms()
    step = 0

    while True:
        await asyncio.sleep_ms(SR_POLL_MS)

        # Lines are released here: read the power switch and the buttons.
        if not sr.powered():
            was_powered = False
            manual = False
            continue

        if not was_powered:
            # SW60 just switched on: let the supply settle, then test
            await asyncio.sleep_ms(100)
            await sr.self_test()
            was_powered = True
            step = 0
            last_step = ticks_ms()
            continue

        now = ticks_ms()

        if sr.button_pressed():
            manual = True
            last_press = now
            continue

        if manual:
            if ticks_diff(now, last_press) > SR_MANUAL_TIMEOUT_MS:
                manual = False
                await sr.show(0x0000)
                step = 0
            continue

        if ticks_diff(now, last_step) >= SR_STEP_MS:
            last_step = now
            # Live shifting (no latch), exactly like pressing the buttons
            await sr.shift_in([1 if step == 0 else 0], latch=False)
            step = (step + 1) % SR_BITS


# ============================================================
# Pico onboard LED blink
# ============================================================

async def blink_pico_led():

    while True:
        pico_led.on()
        await asyncio.sleep_ms(500)
        pico_led.off()
        await asyncio.sleep_ms(500)


# ============================================================
# Main asynchronous function
# ============================================================

async def main():

    await asyncio.gather(
        comet_effect(),                                         # Praxis 2
        smooth_color_transition_with_oscillating_brightness(),  # Praxis 2
        shift_register_demo(),                                  # Praxis 3
        blink_pico_led(),                                       # heartbeat
    )


# ============================================================
# Start everything
# ============================================================

asyncio.run(main())
