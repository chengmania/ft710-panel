# Install FT-710 Panel

From nothing to a running panel. Pick your system: [Linux](#linux) or [Windows](#windows).

## First, the radio

1. Connect the radio to the computer with a USB cable and turn it on.
2. On the radio, open FUNC > OPERATION SETTING > GENERAL and set
   - **SCU-LAN10** to **ON** (this sends the scope picture over USB)
   - **CAT-1 RATE** to **38400**
3. Turn the radio off, unplug the USB cable for 10 seconds, plug it back in and turn the radio on.

You can skip this and try the demo first.

## Linux

These commands are for Ubuntu 22.04 or newer, Kubuntu, Linux Mint and Debian 12 or newer. Open a terminal and paste one block at a time.

**1. Install what it needs**

    sudo apt update
    sudo apt install git python3-venv libusb-1.0-0 libxcb-cursor0 pulseaudio-utils

**2. Download the panel**

    cd ~
    git clone https://github.com/chengmania/ft710-panel.git
    cd ft710-panel

**3. Set up Python for it**

    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt

**4. Try the demo** (no radio needed)

    ./ft710-panel --demo

**5. Allow access to the radio** (once)

    sudo cp udev/70-ft710-scope.rules /etc/udev/rules.d/
    sudo udevadm control --reload
    sudo udevadm trigger --action=add --attr-match=idVendor=0403
    sudo usermod -aG dialout $USER

Restart the computer now, so that the last command takes effect.

**6. Start it**

    cd ~/ft710-panel
    ./ft710-panel

**7. Put it in the application menu** (optional)

    mkdir -p ~/.local/share/applications
    printf '[Desktop Entry]\nType=Application\nName=FT-710 Panel\nExec="%s"\nIcon=audio-radio\nCategories=AudioVideo;Audio;HamRadio;\nStartupWMClass=ft710panel\n' "$HOME/ft710-panel/ft710-panel" > ~/.local/share/applications/ft710panel.desktop

**Update later**

    cd ~/ft710-panel
    git pull
    .venv/bin/python -m pip install -r requirements.txt

## Windows

**Testers wanted.** The program's own tests pass on Windows, but it has not been tried there with a real radio yet. Please report how
it goes in the [testers' thread](https://github.com/chengmania/ft710-panel/issues/1). Every step you get through helps.

**1. Install Python** from [python.org](https://www.python.org/downloads/windows/), the 64-bit version, 3.10 or newer.

**2. Install the radio's serial port driver:** the CP210x driver from [Yaesu](https://www.yaesu.com) (on the FT-710's Files page) or
Silicon Labs. In Device Manager, "Ports (COM & LPT)" should then show an *Enhanced COM Port*. That is the one the panel uses.

**3. Download the panel:** on the [releases page](https://github.com/chengmania/ft710-panel/releases/latest), get *Source code
(zip)* and unpack it, for example to your Documents folder.

**4. Set up Python for it.** Open the unpacked folder (the one with `ft710-panel.bat` in it), click the address bar, type `cmd` and
press Enter. Then type:

    py -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt

**5. Try the demo** (no radio needed)

    ft710-panel --demo

**6. Start it with the radio**

    ft710-panel

The meters, buttons and dial should work now. If it does not find the radio, name the port from step 2:
`ft710-panel --port COM5`. Close other programs that use that port first.

**7. The decoder** (optional). Windows cannot tell the panel which sound input is the radio, so you name it. Unplug USB
headsets, look in Settings > System > Sound for the radio's input, usually "USB Audio Device", and start with:

    ft710-panel --audio "USB Audio Device"

**8. The scope** (optional, for the adventurous). The panel needs Microsoft's WinUSB driver on the radio's scope device.

> **Read this first:** this replaces the FTDI driver for the scope only. Other programs that show the FT-710's scope over
> USB will stop seeing it until you undo it. The serial port and the sound are not affected if you pick the right device.

1. Get [Zadig](https://zadig.akeo.ie) and start it. Choose Options > List All Devices.
2. Pick **FT4222**, *Interface 0*. Check that the USB ID shows **0403 601C**. Do not touch any other device.
3. Choose **WinUSB** as the new driver and press Replace Driver. Start the panel again.

To undo it: in Device Manager, right-click that device, choose Uninstall device, tick the box that removes the driver,
then unplug the radio and plug it in again.

## If something does not work

| You see | Try |
|---|---|
| "FT-710 USB port not found" | Is the radio on and plugged in? On Linux: did you restart after step 5? |
| "Scope not found on USB" | SCU-LAN10 must be ON. Then do step 3 of "First, the radio" again. |
| "No permission for the scope USB device" | Linux step 5 |
| "needs the WinUSB driver" | Windows step 8 |
| The port is busy | Close flrig, `rigctld`, WSJT-X, fldigi's RigCAT or any other program that uses the radio's port. |
| fldigi keys the radio, but no power | The radio's USB sound output may be muted in the computer's sound settings. |

Still stuck? [Open an issue](https://github.com/chengmania/ft710-panel/issues) and say what the panel shows.
