<h1 align="center">Elegoo CC2 Device</h1>

<p align="center">
  <b>Your Centauri Carbon 2, inside OrcaSlicer's own Device tab.</b><br>
  Slice, press <i>Upload and Print</i>, watch the first layer. No second slicer, and the phone app still works.
</p>

<p align="center">
  <a href="https://github.com/Alexays/orca-cc2-device/actions/workflows/test.yml"><img alt="Tests" src="https://github.com/Alexays/orca-cc2-device/actions/workflows/test.yml/badge.svg"></a>
  <a href="https://github.com/Alexays/orca-cc2-device/releases/latest"><img alt="Release" src="https://img.shields.io/github/v/release/Alexays/orca-cc2-device"></a>
  <img alt="OrcaSlicer 2.5" src="https://img.shields.io/badge/OrcaSlicer-2.5-009688">
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-blue"></a>
</p>

<p align="center">
  <a href="#install">Install</a> |
  <a href="#when-a-print-starts-by-itself">Automatic start</a> |
  <a href="docs/TROUBLESHOOTING.md">Troubleshooting</a> |
  <a href="docs/DESIGN.md">How it works</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="preview/device-dark.png">
  <img alt="The Device tab during a print: camera, progress, filament slots, temperatures, speed and fans" src="preview/device-light.png">
</picture>

<p align="center"><sub>The real page, linked to the simulated printer of the test suite.</sub></p>

> [!WARNING]
> **Unofficial and experimental.** Elegoo and OrcaSlicer did not make, approve or support this project. It drives a machine
> that heats and moves: stay near it, and use it at your own risk.
>
> **Your Elegoo account is your call.** The [user agreement](https://www.elegoo.com/pages/terms) forbids reverse engineering
> and automated data collection, and lets Elegoo suspend an account that breaks it. It says nothing about unofficial clients
> like this one, so nobody can promise that your account is safe. Elegoo can also change its cloud and break the plugin at
> any time.

## Features

- **Upload and Print, for real.** Orca's button sends the file and the print starts, in the CANVAS slot that has the right
  color.
- **It asks when in doubt.** Two similar reds, a missing color, a busy printer: nothing starts until you choose.
- **Everything in one tab.** Camera, progress, pause and stop, temperatures, fans, speed, light, motion, filament slots,
  files and history.
- **Light.** One file, no dependency to install, and no work while nothing happens. Light and dark themes.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="preview/start-sheet-dark.png">
  <img alt="The start sheet: two slots have similar colors, so the print waits for a choice" src="preview/start-sheet-light.png">
</picture>

**Is it for you?** Yes if your printer is bound to an Elegoo account, for example to keep the phone app. A printer in LAN mode
does not need it: Orca's own *Elegoo Link* host type covers that.

## Install

**1. Add the plugin.** Download `cc2_device.py` from the [latest release](https://github.com/Alexays/orca-cc2-device/releases/latest).
In Orca, open **Plugins**, choose **Install local plugin** (the arrow next to *Install plugin*), pick the file and turn the
plugin on. Allow what Orca asks for ([what each permission is for](docs/TROUBLESHOOTING.md#permissions)).

**2. Point the printer preset at it.** Open the connection settings (Wi-Fi icon):

| Setting | Value |
|---|---|
| Host type | **Octo/Klipper** (OctoPrint) |
| Hostname | `127.0.0.1:47891` |
| API key | empty |

**3. Sign in.** Open the **Device** tab and press **Sign in to Elegoo**. The page opens in your browser.

**4. Print.** Slice, then **Upload and Print**. Keep **Switch to Device tab after upload** checked: the Device tab is what
sends the start. The first print asks which side of the plate is up.

## When a print starts by itself

Only when all of this is true:

- the file was sent less than 10 minutes ago, for this printer;
- the printer is idle;
- you have already chosen a plate side once;
- every filament has one clear slot: same type, near color, no other slot with a similar color.

Otherwise the start sheet says why, and the print waits for you. **Cancel** stops a sent file until its print starts.
**Upload** alone sends the file and starts nothing.

> [!IMPORTANT]
> The plugin cannot see the plate. **Clear it before every Upload and Print**, and change the plate side in the start sheet
> when you turn the plate over: the wrong side means a wrong first layer height.

## Security

- **Your password never reaches the plugin's storage.** The sign-in address shows `127.0.0.1:47891` because the plugin relays
  Elegoo's own page, adds a script to it and presents itself as ElegooSlicer: that is how the page hands over a session. Only
  sign in on a page you opened with the button.
- **The session** is kept in the keychain on macOS, in an encrypted file on Windows, and in a **plain file** that only you can
  read on Linux. Programs running as you can read it. **Sign out** deletes it: do that before you remove the plugin.
- **Not for a shared computer.** While Orca runs, any program or user of the computer can control the printer, watch its
  camera and read its files through `127.0.0.1:47891`. Web pages are refused.
- **Third-party code:** the camera and printer libraries come from `cdn.jsdelivr.net`, at fixed versions with checked hashes.

## Status

| | |
|---|---|
| Used for real | macOS on Apple Silicon with OrcaSlicer 2.5: install, sign-in and a first print on a Centauri Carbon 2 |
| Tested against a simulated printer only | pause, resume, stop, motion, filament loading, prints in several colors, reconnection, takeover by another Elegoo app |
| Never run inside Orca | Windows, Linux, Intel Macs |

Watch your first prints from start to first layer. If you try it on Windows or Linux, [tell us how it went](https://github.com/Alexays/orca-cc2-device/issues/new/choose):
that is the most useful report right now.

## Development

`plugin.py` is the local server, `page.html` the Device tab, and `build.py` puts one inside the other as `dist/cc2_device.py`.
[docs/DESIGN.md](docs/DESIGN.md) describes how they talk.

The tests need Python 3.12, Node 24, `curl` and `unzip`. They use a fake cloud and a simulated printer, never a real account.

```sh
npm install --no-save playwright && npx playwright install chromium webkit
python3.12 build.py
python3.12 -m unittest test_plugin
node test_page.mjs
node test_e2e.mjs
```

Pull requests are welcome. A fix comes with a test that fails without it.

## Credits

[0xpraet0rian/orca-elegoo-cc2-cloud](https://github.com/0xpraet0rian/orca-elegoo-cc2-cloud) brought the Centauri Carbon 2 cloud
to Orca first, with its own tab and public protocol notes. This is a separate plugin that works in Orca's stock Device tab.

[MIT](LICENSE). Elegoo and Centauri Carbon are trademarks of their owner, named here only to say what the plugin works with.
