# FT-710 Panel

A native Linux front panel for the Yaesu FT-710, drawn to match the radio's own screen: S-meter,
VFOs, filter display, 3DSS / waterfall scope, oscilloscope and AF-FFT. Live data comes straight from
the radio. No Wine, no FTDI binary drivers. A built-in decoder shows CW, RTTY and PSK31 as text.

![FT-710 Panel](docs/screenshot.png)

**Transmitting.** The program can only send commands on an allow-list (`ft710panel/cat.py`). There is no PTT,
MOX, VOX or tuner command in it. The one thing that can transmit is a message key (FUNC > MESSAGE) while BK-IN is ON,
as on the radio; the screen shows a red bar then. STOP ends the message, and so does closing the window.

## Setup

1. Radio: OPERATION SETTING > GENERAL > SCU-LAN10 = ON, CAT-1 RATE = 38400. Power-cycle the radio
   and unplug USB for 10 seconds.
2. USB access for the scope (once):

       sudo cp udev/70-ft710-scope.rules /etc/udev/rules.d/
       sudo udevadm control --reload && sudo udevadm trigger --action=add --attr-match=idVendor=0403

   Your user must be in the `dialout` group.
3. The decoder needs `parec` and `pactl` (package `pulseaudio-utils`); PulseAudio and PipeWire both work.
4. Python environment (already done if `.venv` exists):

       uv venv --python /usr/bin/python3 .venv
       uv pip install PySide6-Essentials numpy pyserial pytest

## Run

    ./ft710-panel            # real radio
    ./ft710-panel --demo     # simulated radio

Only one program can use the CAT port and the scope at a time.

## Layout

Needle gauges (S, PO, ALC, COMP, ID, VDD) | the radio's screen, with S and SWR above the scope | MODE, DNR, FUNC and STEP/DSP knobs | main dial |
SPLIT, CLAR, ZIN/SPOT, QMB, V/M, M▸V, RF GAIN/SQL and AF GAIN sliders

- **Knobs:** drag around them or scroll. Press FUNC for the function screen; press STEP/DSP for the next one, hold it
  to reset that function.
- **DSP keys:** the first press selects; pressing NOTCH, CONTOUR or APF again turns it on or off. A green dot
  means it is in use. APF is CW only. Hold DSP RESET to reset them all.
- **DNR:** press for on/off, scroll for the level, hold for a level menu.
- **Dial steps** follow the manual: SSB/CW 20 Hz, data 10 Hz, AM/FM 100 Hz; FINE and FAST change them. 200 steps
  per turn.
- FUNC and the DSP selection are shared with the real knobs. STEP is not: CAT cannot select it.
- The main dial leads while you turn it; the radio follows within a few hundredths of a second.
- **SPLIT** on/off. **CLAR** steps OFF, RX, TX, RXTX; while it is on the main dial moves the offset; hold to clear it.
- **ZIN/SPOT** (CW): press to zero in, hold for the spot tone. **QMB:** press to recall, hold to store.
- **V/M** switches between VFO and memories; the STEP knob then picks the channel (MCH). **M▸V** copies the memory to
  the main VFO, hold for the sub VFO.
- **Sliders:** drag the thumb or scroll. A click beside the thumb moves it 5 %, so the volume never jumps.
- SPLIT and CLAR TX transmit nothing, but they do change where the radio transmits when you key it.
- **FUNC screen:** the radio's functions except COLOR (it only changes the radio's own screen), plus MESSAGE, RECORD (to the radio's SD card), TXW, AESS and AESS-CF.
  PLAY is grey: Yaesu has no CAT command for it. MIC GAIN is not available in CW.
- **LOCK, FINE/FAST and FLYWHEEL** are below the dial. With FLYWHEEL on, flick the dial and let go to keep it
  turning; any click stops it.
- **SPEED:** the radio sends about 11 sweeps a second at every setting. FAST3 shows them all; FAST2, FAST1, SLOW2 and
  SLOW1 combine 2, 4, 6 and 10 into one row.
- PO, SWR, ALC and COMP show values only while the radio transmits.

## Controls

- Click the scope to tune there; wheel over it tunes in steps.
- Wheel over a frequency digit changes that digit. Click it, or just type, for direct entry in MHz.
- Click the mode, ATT, IPO, DNF, AGC, filter or LEVEL areas to change them. Wheel works on the filter
  width, LEVEL, AF, RF and SQL.
- 3DSS, MULTI/DECODE and EXPAND change only this window. CENTER, SPAN and SPEED also change the radio.
- Arrow keys: left/right 10 Hz, up/down 1 kHz. Esc closes pop-ups.

## Decoder

MULTI has three positions: off, the radio's own oscilloscope and AF-FFT, and the decoder.

- It listens to the radio's USB sound device, which other programs can use at the same time. It recognises that
  device by its USB hub and never listens to another one, such as a microphone.
- It follows the radio's mode: CW, RTTY (45 baud, 170 Hz) or PSK31, at the radio's own pitch. The keys choose
  another decoder. REV inverts RTTY.
- The picture on the left is the audio of the last seconds. Click on or near a signal to decode it, scroll there to
  fine-tune. In CW, a click on the scope tunes to the nearest signal and then finds its tone.
- White text is received, amber text was sent. While the radio transmits CW, a second decoder follows your own sending
  at the keyer's exact speed and pitch. It needs the radio's sidetone in the USB audio. Scroll the text to look back.

## Other programs

Only one program can hold the radio's serial port, so this one shares the radio with the others. It answers like
flrig and like Hamlib's `rigctld`, on this computer only. The window title shows which of the two are active.

| Program | Setting |
|---|---|
| fldigi | Configure > Rig Control > flrig: enable flrig control, address 127.0.0.1, port 12345. Turn off RigCAT and Hamlib. |
| QSSTV and other Hamlib programs | Model 2, "NET rigctl", address `localhost:4532` |
| Programs that support flrig | Address 127.0.0.1, port 12345 |

They can read and set frequency, mode, filter width and split, several of them at the same time, and they can key the
radio, as through flrig. A transmission lasts until the program ends it; there is no time limit here, but the radio has
its own (TX TIME OUT TIMER in its menu). Closing this program ends the transmission. For digital modes put the radio in
DATA-U and let the program play its sound to the radio's USB audio device. Close flrig and `rigctld` first, since they use the
same ports; `--flrig-port` and `--hamlib-port` choose others, 0 turns one off. With `--demo` both are off.

## Scope test

    .venv/bin/python -m ft710panel.probe 5

## Tests

    .venv/bin/python -m pytest -q

## Protocol notes

- CAT PR0/PR1 (processor, mic EQ): 0 is off and 1 is on, not 1/2 as in the manual. PR01 resets the level to 50;
  PLnnn also turns the processor on. AS1 (AESS) rounds down to steps of 5. TS (TXW) needs split.
- CAT SS00 (SPEED) does not change the stream; bits 4-7 of status byte 33 repeat the setting.
- The scope is an FT4222H (0403:601c) used as SPI master at 24 MHz / 64, clock idle high. It delivers
  4096-byte frames ending in `ff 01 ee 01`, about 11 per second. The chip must be read while dummy bytes
  are being written, or it stalls.
- Measured on a real radio: 790 of the 850 points cover the span (points 30 to 820). In CURSOR and FIX
  modes, status bytes 144-147 hold the window's start frequency. FIX keeps its own span setting.

## Credits and license

GPL-3.0-or-later, see `LICENSE`. Frame layout and SPI settings: wfview (GPL-3.0). FT4222 USB requests:
flashprog, (C) 2024 Nico Huber (GPL-2.0-or-later). Meter calibration values: Hamlib. CAT commands:
Yaesu's CAT manual. Varicode table: checked against fldigi. Not affiliated with Yaesu.
