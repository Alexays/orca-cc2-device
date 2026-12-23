# Elegoo CC2 Device

An OrcaSlicer 2.5 plugin that puts an Elegoo Centauri Carbon 2 in Orca's own **Device** tab, through the Elegoo cloud,
and makes **Upload and Print** start the print.

![Device tab with a simulated printer](preview/device.png)

> **Unofficial and experimental.** This project is not made, approved or supported by Elegoo or OrcaSlicer. It drives a
> machine that heats and moves: stay near it, and use it at your own risk.
>
> **Read Elegoo's terms first.** The [user agreement](https://www.elegoo.com/pages/terms) forbids reverse engineering
> and automated data collection, and lets Elegoo suspend an account that breaks it. It says nothing about unofficial
> clients like this one, so nobody can promise that your account is safe. Elegoo can also change its cloud at any time
> and break the plugin.

It is for printers bound to an Elegoo account, for example to keep the phone app. A printer in LAN mode does not need it:
Orca's own *Elegoo Link* host type covers that.

## Install

1. Get this repository and run `python3 build.py`. It writes the plugin as one file, `dist/cc2_device.py`.
2. In Orca, open **Plugins**, choose **Install local plugin** (the arrow next to *Install plugin*) and pick that file.
   Turn the plugin on.
3. Allow what Orca asks for: the Elegoo hosts, `127.0.0.1` and, on macOS, `/usr/bin/security`, which keeps the session in
   the keychain. If Orca asks about another host during the first upload, that is Elegoo's file storage: allow it, then
   send the file again.

## Printer settings

In the printer preset, open the connection settings (Wi-Fi icon):

- Host type: **Octo/Klipper** (OctoPrint)
- Hostname: `127.0.0.1:47891`
- API key: empty

Open the **Device** tab and press **Sign in to Elegoo**. The sign-in page opens in your browser.

The address bar then shows `127.0.0.1:47891`, not Elegoo: the plugin relays Elegoo's own page, adds a script to it and
presents itself as ElegooSlicer, because that is how the page hands over a session. The plugin keeps the session, never
the password. Only sign in on a page you opened with that button.

The session is stored in the keychain on macOS, in an encrypted file on Windows, and in a **plain file** that only you can
read on Linux. Programs running as you can read it. **Sign out** deletes it: do that before you remove the plugin.

## What it does

- **Upload and Print:** the file goes to the Elegoo cloud, then to the printer. The print starts by itself when the file
  was sent less than 10 minutes ago, the printer is idle, you have chosen a plate side once and every filament has one clear CANVAS slot (same type, near
  color, no similar color). Otherwise a start sheet says why, and the print waits for you from then on.
- **Upload:** the file goes to the printer and nothing starts.
- **Device tab:** camera, progress, pause, resume, stop, temperatures, fans, speed, light, motion, slots, files and
  history.

Good to know:

- The page sends the commands, and Orca loads it only when the Device tab is shown. In the upload dialog, keep
  **Switch to Device tab after upload** checked.
- Elegoo allows one connection per account. While ElegooSlicer or the phone app holds it, the page says so and offers
  **Use here**.
- While Orca runs, every program and every user of this computer can control the printer, watch its camera and read its
  files and history through `127.0.0.1:47891`: web pages are refused, local programs are not. Do not use this on a shared computer.
- The first print asks which plate side is up, A or B. Later automatic starts reuse that choice, and nothing checks it
  against the plate the file was sliced for: change it in the start sheet when you turn the plate over.
- **Cancel** in the Device tab stops a sent file until the moment its print starts.
- The plugin cannot see whether the plate is empty. Clear it before every **Upload and Print**.
- The camera and printer libraries are loaded from `cdn.jsdelivr.net`, at fixed versions with checked hashes.

## Status

| | |
|---|---|
| Used for real | macOS on Apple Silicon, OrcaSlicer 2.5: install, sign-in, and a first print on a Centauri Carbon 2 |
| Only tested against a simulated printer | pause, resume, stop, motion, loading and unloading filament, prints in several colors, connection loss, takeover by another Elegoo app |
| Never run inside Orca | Windows, Linux, Intel Macs |

Watch your first prints from start to first layer, with the printer in sight. Bug reports are welcome; there is no
promise of support. Remove your account name and the printer's serial number from logs and screenshots.

## Development

`plugin.py` is the local server, `page.html` the Device tab, and `build.py` puts one inside the other. [DESIGN.md](DESIGN.md)
describes how they talk and when a print may start.

The tests need Python 3.12, Node 24, `curl` and `unzip`. They use a fake cloud, a fake Agora and a simulated printer, never a
real account.

    npm install --no-save playwright && npx playwright install chromium webkit
    python3.12 build.py
    python3.12 -m unittest test_plugin
    node test_page.mjs
    node test_e2e.mjs

## License

[MIT](LICENSE). Elegoo and Centauri Carbon are trademarks of their owner, named here only to say what the plugin works with.
