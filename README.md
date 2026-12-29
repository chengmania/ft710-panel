# FT-710 Panel

Your Yaesu FT-710's front panel on your computer screen: live scope and waterfall, all meters at once, the knobs and
buttons, and a decoder for CW, RTTY and PSK31. It also shares the radio with fldigi and other programs, the way flrig does.

Free and open source. It runs on Linux. **Windows is new and needs testers** (see below).

![FT-710 Panel](docs/screenshot.png)

## Why it looks like the radio

On purpose. The panel copies the front of the FT-710 instead of inventing a new interface, so it feels familiar from the
first minute: the same screen, the same buttons and knobs, the same names. If you know the radio, you already know the program, and
what you learn here helps you at the radio.

It departs from the radio only where a computer screen can do more, such as showing all meters at once or adding the decoder.

## Install

Follow **[INSTALL.md](INSTALL.md)**: from nothing to a running panel, step by step. No radio at hand? The
demo has a simulated one.

## Use it like flrig

fldigi, logging programs and others can control and key the radio through the panel. You do not need flrig.

1. Close flrig and start the panel.
2. **fldigi:** Configure > Rig Control > flrig, tick *Enable flrig xcvr control with fldigi as client*, address `127.0.0.1`,
   port `12345`. Turn off RigCAT and Hamlib there.
3. For digital modes put the radio in DATA-U and set fldigi's sound to the radio's USB audio device, for both capture and
   playback.

Other programs: choose "flrig" with the same address and port, or Hamlib's model 2 "NET rigctl" with
`localhost:4532`.

**It keys the radio but there is no power?** The radio's USB sound output is probably muted or turned down in your
computer's sound settings. Then check that MOD SOURCE in the radio's DATA menu is USB.

Try transmitting into a dummy load or at low power first.

## Windows testers wanted

The program's own tests pass on Windows, but nobody has tried it there with a real FT-710 yet. If you have one, please follow the
[Windows steps](INSTALL.md#windows) and tell us what works and what does not in the
[testers' thread](https://github.com/chengmania/ft710-panel/issues/1).

## More

- [Manual](docs/manual.md): every button, the decoder, technical notes
- [Report a problem](https://github.com/chengmania/ft710-panel/issues)

## Credits and license

GPL-3.0-or-later, see `LICENSE`. Frame layout and SPI settings: wfview (GPL-3.0). FT4222 USB requests:
flashprog, (C) 2024 Nico Huber (GPL-2.0-or-later). Meter calibration values: Hamlib. CAT commands:
Yaesu's CAT manual. Varicode table: checked against fldigi. Not affiliated with Yaesu.
