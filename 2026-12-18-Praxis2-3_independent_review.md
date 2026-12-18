# Independent design review: Praxis 2 and Praxis 3

- **Date:** 2026-12-18
- **Scope:** `Praxis2.kicad_sch` (sheet "/Praxis 2/", "Lötfeld 2: Fingerfertigkeit") and `Praxis3.kicad_sch` (sheet "/Praxis 3/", "Lötfeld 3: Verschiedene Komponententypen"), working-tree state (uncommitted changes included).
- **Context used:** root sheet `FLW_EkGk_Handlöten_PCB1.kicad_sch` (U2 = Raspberry Pi Pico), `Praxis1.kicad_sch` (only for the BOM and net context), `FLW_EkGk_Handlöten_PCB1.kicad_pcb`, `main.py`, git history of these files.
- **Independence:** I did not open any earlier review document or tool folder (`*review*.md`, `.opencode/`, backups, `.history`). Everything below comes from the design files.
- **Method:**
  - `kicad-cli` 10.0.8 (Flatpak): ran `sch erc --severity-all` on the root (336 violations in total, most of them library-path warnings that come from the CLI environment), exported the netlist (`kicadsexpr`), the BOM and SVG plots of both sheets.
  - Parsed the netlist with Python and compared it pad by pad with the `.kicad_pcb`. **Result: every pad of every Praxis 2/3 part and of U2 is on the same net in the schematic and the PCB (no differences).**
  - Datasheet figures are quoted from memory of the standard datasheets (onsemi/ST/TI 2N7002, ST HCF4094 / TI CD4094B, RP2040, WS2812-class LEDs). Items marked *(verify)* should be checked against the exact datasheet before you rely on them.

---

## 1. What the circuits do

### Praxis 2 ("Fingerfertigkeit")
- **Six discrete red LEDs** LED60–LED65 (Lumex SML-LX1206SIC-TR, 1206). Each is wired +5V (VBUS, U2 pin 40) → 620 Ω (R60–R65) → LED (pin 2 = anode, pin 1 = cathode) → drain of Q60–Q65 (2N7002, SOT-23, low-side switch) → GND.
  - The gates connect directly to Pico GP0–GP5 (nets `led1`…`led6`, U2 pins 1, 2, 4, 5, 6, 7). This matches `DEBUG_PIN_NUMS = [0..5]` in main.py, which runs the "comet" effect on them.
- **Three addressable RGB LEDs** LED66–LED68 (Lite-On LTST-E563CEGBW), daisy-chained DIN→DOUT and powered from +5V.
  - DIN of LED66 is driven by **Q73 (2N7002, common source) with R79 = 10 kΩ pull-up to +5V**. The gate is on GP8 (`led_bus_din`, U2 pin 11), which matches `WS2812_PIN_NUM = 8`.
  - DOUT of LED68 is left open.

### Praxis 3 ("Verschiedene Komponententypen")
- **SW60 (MSS6-V-T/R, DPDT slide switch, "Power Enable")** switches the Pico's 3V3 (pin 36) to a local `+3v3` rail and VBUS to a local `+5v0` rail.
- **Two HCF4094 8-bit shift-and-store registers** IC60 and IC61 (SOIC-16), VDD = `+5v0`, each with 100 nF (C61, C62).
  - They are cascaded through QS (pin 9) of IC60 → DATA of IC61. This is the correct output for a fast cascade; Q'S (pin 10) is no-connect on both.
  - DATA, CLK, STROBE and EN come from GP16, GP17, GP18 and GP19 (U2 pins 21, 22, 24, 25). Each line has a 10 kΩ pull-up to the switched `+3v3` (R75–R78) and 100 nF to GND (C63–C66).
- **Manual entry:** SW63 pulls `clk` and SW64 pulls `data` to GND through 330 Ω (R74, R66). Because STROBE and EN are pulled high (latch transparent, outputs enabled), you can clock bits in by hand with no firmware. Data idles high, so a plain click shifts in a "1"; holding SW64 while clicking shifts in a "0".
- **Seven LED outputs:** IC60 Q1–Q6 (`led0`…`led5`) and IC61 Q8 (`led15`) drive the gates of Q66–Q72 (2N7002). These switch LED69–LED75 (+5v0 → 620 Ω → LED → drain).
  - The other nine outputs (IC60 Q7, Q8; IC61 Q1–Q7, QS) go to test points TP60–TP69.

---

## 2. Verdict

The topology is clean and the schematic and PCB agree. LED currents, gate drive at 5 V and the shift-register cascade are fine.

**It is not ready as-is.** Two problems will likely stop the board from working, and two more make it unreliable:

1. **Praxis 2:** the level-shifter FET Q73 inverts the WS2812 data signal, but main.py drives it non-inverted, so the RGB LEDs cannot work (P2-H1). On top of that, the 10 kΩ pull-up is too slow for the 800 kHz protocol (P2-H2).
2. **Praxis 3:** the 3.3 V control signals do not meet the HCF4094's 5 V input-high limit (P3-H1). The 100 nF capacitors on CLOCK and STROBE make edges far slower than the CMOS inputs allow, so a button press can clock more than once (P3-H2).

Both sheets need changes before release.

---

## 3. Findings — Praxis 2

### High

**P2-H1 — Q73 inverts the WS2812 data line, but the firmware does not compensate**
- **Problem:** Q73 with R79 is a common-source stage, so DIN(LED66) is the inverse of GP8 (GP8 high → Q73 on → DIN low). The PIO program in main.py produces standard non-inverted WS2812 timing (`sideset_init=OUT_LOW`, high phase on `side(1)`). With the inverter in between:
  - every bit is inverted;
  - the line idles **high** (GP8 idles low with the reset pull-down, so Q73 is off and R79 pulls DIN high), so the LEDs never see the >50 µs low reset/latch.
  - Result: the RGB LEDs show garbage or nothing.
- **Evidence:** netlist `/led_bus_din` = U2.11 → Q73.1 (G). `Net-(LED66-DIN)` = Q73.3 (D), R79.2, LED66.2; R79.1 = /+5V; Q73.2 = GND. SOT-23 pinout G=1, S=2, D=3 matches the symbol. Q73/R79 and the current main.py were both introduced in commit 27a9df0 "resolved RGB issue", and the PIO program was not inverted.
- **Fix (pick one):**
  - **(a) Firmware:** invert the PIO program: `sideset_init=rp2.PIO.OUT_HIGH` and swap `side(0)`/`side(1)`. Alternatively set the GPIO output-invert override after creating the state machine: `machine.mem32[0x40014000 + 8*8 + 4] |= 1 << 8` (IO_BANK0 GPIO8_CTRL, OUTOVER = 1 = invert).
  - **(b) Hardware, recommended:** replace Q73/R79 with a non-inverting 5 V buffer that has TTL input levels, e.g. 74AHCT1G125 or SN74AHCT1G125 (VIH = 2.0 V at VCC = 5 V). Then no firmware change is needed and the edges are fast.

**P2-H2 — 10 kΩ pull-up R79 is too slow for 800 kHz WS2812 timing**
- **Problem:** with the FET stage, the rising edges at DIN come only from R79.
  - Node capacitance is Coss(2N7002) ≈ 10–25 pF, plus the LED input and the trace, so roughly 20–40 pF in total. That gives τ = 10 kΩ × 20–40 pF ≈ 0.2–0.4 µs.
  - Reaching VIH ≈ 0.7·VDD = 3.5 V (typical for WS2812-class LEDs, *verify* for LTST-E563C) takes 1.2 τ ≈ 0.24–0.48 µs.
  - The "0" high pulse in the firmware is T1 = 2 cycles at 8 MHz = 250 ns, so it may never reach VIH, and "0" bits get lost or merged.
- **Evidence:** R79 = 10k (netlist); T1/T2/T3 = 2/5/3 at `freq=8_000_000` in main.py.
- **Fix:** best is the buffer from P2-H1(b). If you keep the FET: R79 = 1 kΩ (τ ≈ 20–40 ns; 5 mA while Q73 is on, which is fine), invert in firmware, and check the edges with a scope.

### Medium

**P2-M1 — No decoupling on the addressable LEDs**
- **Problem:** LED66–LED68 have VDD pin 4 tied straight to /+5V with no local capacitor. WS2812-class parts switch their internal constant-current drivers with PWM at kHz rates, and the datasheets recommend 100 nF per LED (*verify* for Lite-On). Without it, supply noise on VBUS can corrupt data or reset the LED controllers. The nearest bulk capacitance is on the Pico module.
- **Evidence:** the /+5V net contains no capacitor at all (netlist).
- **Fix:** one 100 nF (1206, matching the course parts) per LED, close to pins 4/1, plus about 10 µF near LED66. It is also good soldering practice.

### Low

**P2-L1 — 2N7002 is not specified at VGS = 3.3 V**
- **Problem:** Q60–Q65 (and Q73) are driven straight from 3.3 V GPIOs. The 2N7002 has VGS(th) = 1.0–2.5 V, and RDS(on) is only specified at 10 V and 5 V. A worst-case part at 3.3 V has only about 0.8 V of overdrive.
- **Assessment:** at ID ≈ 5 mA a typical part is fully on, so this works in practice. It is just not guaranteed by the datasheet.
- **Fix (optional):** a part rated at 2.5 V, e.g. BSS138 (VGS(th) 0.8–1.5 V) or DMG2302U, in the same SOT-23 footprint.

**P2-L2 — LED current**
- **Calculation:** (5.0 V − ~2.0 V Vf) / 620 Ω ≈ 4.8 mA, or 4.4–5.3 mA over the VBUS tolerance. The resistor dissipates about 15 mW.
- **Assessment:** well inside the LED rating (20 mA class) and bright enough for an indicator. **OK.** Note that the LEDs only work on USB power (VBUS); VSYS is unconnected on U2.

**P2-L3 — Polarity marking on the LED footprints**
- **Problem:** the cathode mark of the SML-LX1206 footprint is a 0.15 mm stroke circle about 0.3 mm across, roughly 1.4 mm off pad 1. That is easy to miss or confuse with a "pin-1/anode" dot, and this is the most likely beginner mistake on the sheet.
- **Assumption:** pad 1 = cathode. This is consistent with the symbol (pin 1 = bar side), but *verify* against the Lumex drawing.
- **Fix:** a clear cathode bar, "K" or "−" next to pad 1. For LED66–68, *verify* that pad 1 = VSS (the dot marks pad 1) matches the LTST-E563CEGBW datasheet.

**P2-L4 — LED68 DOUT is unconnected without a no-connect flag**
- **Evidence:** ERC `pin_not_connected` error.
- **Fix:** add an NC flag, or better a pad or test point so the chain can be extended or probed.

### Notes
- **P2-N1:** Q60–Q65 gates have no pull-downs. The RP2040 GPIOs come out of reset with internal pull-downs (50–80 kΩ), so the LEDs stay off during boot and BOOTSEL. Acceptable.
- **P2-N2:** ERC on this sheet:
  - 12 `pin_to_pin` "Unspecified–Passive" warnings: LED symbol pins are type *unspecified*; set them to passive in `Niks_LED`.
  - `power_pin_not_driven` on GND: no PWR_FLAG on GND, /+5V or /+3V3 at root level; add PWR_FLAGs.
  - Case-only label clashes `led1`/`LED1` etc. (the root uses lower case, the sheet pins upper case). These are harmless but noisy.
- **P2-N3:** Hierarchical pins `LED1..LED6` are 1-based, while Praxis 3 uses `led0..led5` and the firmware uses GP0–5. Consider using one numbering scheme everywhere to make debugging easier for participants.

---

## 4. Findings — Praxis 3

### High

**P3-H1 — 3.3 V logic into HCF4094 at VDD = 5 V is outside the specified input-high level**
- **Problem:** at VDD = 5 V the HCF4094 / CD4094B input-high threshold is VIH(min) = 3.5 V (VIL(max) = 1.5 V). Every control input here reaches at most 3.3 V:
  - The Pico drives 3.3 V.
  - The pull-ups R75–R78 go to the switched 3.3 V rail.
  - main.py does not touch GP16–19, so they keep the RP2040 reset pull-down (50–80 kΩ). That forms a divider with the 10 kΩ pull-ups, so the idle "high" is only **3.3 × Rpd/(Rpd + 10k) ≈ 2.75–2.93 V**.
  - That is only a few hundred mV above the typical CMOS switching point (~VDD/2 = 2.5 V). The result is marginal noise margin, extra supply current in the input stages, and unreliable behaviour from part to part.
- **Evidence:** `/data`, `/clk`, `/strobe` and `/en` connect U2.21/22/24/25 with R75–R78 (to `/Praxis 3/+3v3`). IC60/IC61 pin 16 are on `/Praxis 3/+5v0`.
- **Fix (pick one):**
  - **(a)** Replace both ICs with **74HCT4094** (same pinout; VIH = 2.0 V at 4.5–5.5 V). This is the cleanest option.
  - **(b)** Power IC60/IC61 from the switched `+3v3` (HCF4094 works from 3 V), and keep the LED anodes on `+5v0`. The 2N7002 gates then see 3.3 V, the same as in Praxis 2.
  - **Also, in firmware:** explicitly set GP16–19 to `Pin.IN, pull=None` when not driving them, or drive them push-pull.

**P3-H2 — RC on CLOCK and STROBE: edges far slower than the non-Schmitt CMOS inputs allow**
- **Problem:** the HCF4094 CLOCK input has no Schmitt trigger. The datasheet limits clock rise/fall time to the order of 15 µs at VDD = 5 V (*verify* the exact value in the ST table). The 100 nF capacitors C64 (clk) and C65 (strobe) produce:
  - **Button release** (pull-up 10 kΩ ∥ Rpd, Thevenin about 8.3 kΩ / 2.75 V): τ ≈ 0.83 ms. The node creeps through the 2.5 V threshold at about 0.3 V/ms. This is about 100× too slow, so multiple clocking from noise or bounce is very likely. In manual mode one click can shift in several bits.
  - **Button press:** τ = 330 Ω × 100 nF = 33 µs, still above the limit.
  - **Firmware drive:** a GPIO at the default 4 mA drive slews 100 nF at about 40 V/ms, so roughly 60–80 µs per edge, also outside the limit.
- **Evidence:** C63–C66 = 100n directly on the four control nets (netlist); commit 457b344 "Added C for all digital signals".
- **Fix:**
  - Remove C64 and C65, or reduce them to ≤ 100 pF. C63 (data) and C66 (en) are less critical but are better reduced too.
  - To debounce SW63, add a Schmitt-trigger buffer (e.g. 74LVC1G17 or 74HC1G14, or the HCT inputs from P3-H1a) between the RC and CLOCK.
  - Alternatively, route SW63/SW64 to separate Pico GPIOs and let the firmware debounce and generate clean edges.

### Medium

**P3-M1 — Q66–Q72 gates float when the 4094 outputs are disabled**
- **Problem:** Q1–Q8 of the 4094 are 3-state outputs controlled by OUTPUT ENABLE (pin 15). When `en` is driven low by firmware (or sits near threshold, see P3-H1), the gates of Q66–Q72 float. LEDs can then glow, flicker or sit half-on with the FET in its linear region. There are no gate pull-downs.
- **Fix:** add 100 kΩ gate-to-source pull-downs on Q66–Q72, or tie EN permanently high if output blanking is not part of the exercise.

**P3-M2 — Back-powering through the 4094 inputs when SW60 is off**
- **Problem:** SW60 cuts `+5v0` (IC VDD) and `+3v3` (pull-ups), but GP16–19 stay connected to the IC inputs with no series resistance. If the firmware drives any of them high while SW60 is off, current flows through the input clamp diodes into the unpowered VDD rail (C61/C62 and the LED anode rail). This violates VI ≤ VDD + 0.5 V, and the current is limited only by the GPIO driver.
- **Assessment:** latent today, because main.py never drives these pins. There is also no way for the firmware to tell what position SW60 is in.
- **Fix:** 1 kΩ series resistors in the four lines (clamp current stays below 3 mA). Optionally feed the switched `+3v3` to a spare GPIO (e.g. GP20 via 10 kΩ) so the firmware can sense SW60 and tri-state the lines.

**P3-M3 — main.py has no Praxis 3 function**
- **Problem:** main.py never initialises GP16–19, so the shift register and its 7 LEDs cannot be tested from firmware. Only manual mode is possible, and that is degraded by P3-H1 and P3-H2. Participants get no "it works" check for the SOIC soldering, which is the hardest joint on this sheet.
- **Fix:** add a routine that, when SW60 is on, walks a single 1 through all 16 bits (data/clk/strobe bit-bang, EN high) and then releases the pins (`Pin.IN`, no pull) for manual mode.
- **Electrical note:** if a button is pressed while a GPIO drives high, the contention current is 3.3 V / 330 Ω ≈ 10 mA. That is harmless for the RP2040, and R66/R74 are sized correctly for it. The button just has no effect while the pin is driven.

### Low

**P3-L1 — Switched and unswitched rails differ only in letter case**
- **Problem:** the switched rails are local labels `+3v3`/`+5v0`, and the unswitched ones are hierarchical pins `+3V3`/`+5V0`. They are electrically different (SW60 sits between them), but a reader, or a participant measuring with a multimeter, cannot tell them apart. ERC also reports `multiple_net_names` and `similar_labels` for `data/DATA`, `clk/CLK`, `strobe/STROBE` and `enable/EN`; `enable` silently becomes net `/en`.
- **Fix:** rename the switched rails to e.g. `+3V3_SW`/`+5V_SW`, and use one spelling for the control nets.

**P3-L2 — ERC `power_pin_not_driven` on IC60/IC61 VDD**
- **Problem:** the switched rail comes through a passive switch, so ERC flags the VDD pins.
- **Fix:** add a PWR_FLAG on the switched `+5v0` (and on `+3v3`) after SW60.

**P3-L3 — Only 7 of the 16 bits have LEDs**
- **Observation:** bits 0–5 and bit 15 have LEDs; the other nine bits go to TP60–TP69. The "…" between Q71 and Q72 in the schematic shows this is deliberate. Note that a walking-bit test will look "dark" for 9 of 16 clocks, so the course material should explain it.

**P3-L4 — LED current and switch load**
- **LED current:** same as Praxis 2, about 4.8 mA per LED. **OK.**
- **SW60 load:** at most 7 × 4.8 mA + IC current ≈ 35 mA, which any signal-level slide switch handles. I did not verify the MSS6-V-T/R rating.

### Notes
- **P3-N1:** Correct points:
  - QS → DATA cascade and Q'S no-connect.
  - Decoupling C61/C62 is present and placed next to each IC on the PCB (C61 about 7 mm from the IC60 origin, C62 next to IC61).
  - The 5 V gate drive from the 4094 to the 2N7002 gives good RDS(on).
  - The 330 Ω contention limiters R66/R74 are a sensible choice.
- **P3-N2:** Manual mode depends on STROBE being pulled high, which makes the latch transparent: the LEDs follow the shift register live. This is intentional and works well for teaching, once P3-H1 and P3-H2 are fixed.
- **P3-N3:** Footprints suit the stated goal ("various component types"): 1206 passives, SOT-23, SOIC-16 (1.27 mm pitch, the hardest part on the sheet), slide switch, tact switches, SMD test points. Consider marking pin 1 of IC60/IC61 clearly on the silkscreen.

---

## 5. Summary table

| ID | Sheet | Severity | One-line |
|---|---|---|---|
| P2-H1 | P2 | High | Q73 inverts WS2812 data; main.py PIO is non-inverted, so the RGB LEDs cannot work |
| P2-H2 | P2 | High | 10 kΩ R79 pull-up: rise ≈ 0.24–0.48 µs vs 250 ns "0" pulse |
| P2-M1 | P2 | Medium | No 100 nF decoupling on LED66–68 |
| P2-L1 | P2 | Low | 2N7002 not specified at VGS = 3.3 V (works typically) |
| P2-L2 | P2 | Low | LED current ≈ 4.8 mA, OK; USB-only power |
| P2-L3 | P2 | Low | Tiny polarity dot on the LED footprints; verify pad mapping |
| P2-L4 | P2 | Low | LED68 DOUT open without NC flag |
| P3-H1 | P3 | High | 3.3 V logic (idle 2.75–2.93 V) into HCF4094 at 5 V (VIH 3.5 V) |
| P3-H2 | P3 | High | 100 nF on CLK/STROBE: ms-scale edges into non-Schmitt inputs, so multiple clocking |
| P3-M1 | P3 | Medium | Floating 2N7002 gates when EN low |
| P3-M2 | P3 | Medium | Back-powering through 4094 clamps when SW60 is off and GPIOs drive high |
| P3-M3 | P3 | Medium | No Praxis 3 test routine in main.py |
| P3-L1 | P3 | Low | Switched/unswitched rails and control nets differ only in case |
| P3-L2 | P3 | Low | Missing PWR_FLAG on switched rails (ERC error) |
| P3-L3 | P3 | Low | Only 7 of 16 bits have LEDs (deliberate; explain in the course) |
| P3-L4 | P3 | Low | Currents and switch load OK |
