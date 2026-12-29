# Troubleshooting

## The Device tab

| What you see | What to do |
|---|---|
| *Another app is using the printer with your Elegoo account* | Elegoo allows one connection per account. Close ElegooSlicer or the phone app, then press **Use here**. If the button does nothing, you have version 0.1.0: update. |
| *The printer is now controlled from another window of this page* | The page is open twice, for example in Orca and in a browser. **Use here** brings it back. |
| *The printer is offline* | Turn it on and check its internet connection. The page looks again every 15 seconds. |
| *The plugin stopped answering* | Keep Orca open. If it stays, restart Orca. |
| *Could not load the Agora library* | Something blocks `cdn.jsdelivr.net`: a firewall, an ad blocker on the network, or no internet. |
| An empty tab or a connection error | Check that the plugin is on, and that the printer preset has host type **Octo/Klipper** and hostname `127.0.0.1:47891`. |
| *Failed to connect to 127.0.0.1 port 47891* when sending a file | The plugin did not start, often because another OrcaSlicer was still open. Quit every OrcaSlicer window, then open one again. |

## The file is sent, but nothing prints

The page starts prints, and Orca loads it only when the Device tab is shown. Open the tab: the start sheet says what is
missing. To avoid it, keep **Switch to Device tab after upload** checked in the upload dialog.

The [conditions of an automatic start](../README.md#when-a-print-starts-by-itself) are strict on purpose.

## The first layer is too high or too low

Check the plate side in the start sheet: A is the textured side, B the smooth one. The plugin reuses your last choice and
does not compare it with the plate the file was sliced for.

## Permissions

| Orca asks for | Why |
|---|---|
| `account.elegoo.com`, `matrix.elegoo.com`, `iot.elegoo.com` | sign-in, printer list, file upload |
| `127.0.0.1` | the local server behind the Device tab |
| `/usr/bin/security` (macOS) | keeps the session in the keychain |
| another host during the first upload | Elegoo's file storage: allow it, then send the file again |

## Update or remove

To update, install the new `cc2_device.py` the same way, then restart Orca.

To remove it, press **Sign out** first, which deletes the stored session, then remove the plugin in Orca.

## Report a bug

Open an [issue](https://github.com/Alexays/orca-cc2-device/issues/new/choose) with your system, your Orca version and what the
Device tab says. **Remove your account name and the printer's serial number** from logs and screenshots.
