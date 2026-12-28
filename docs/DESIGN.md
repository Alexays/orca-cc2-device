# Elegoo CC2 in Orca's Device tab

An OrcaSlicer 2.5.x plugin that makes the stock **Device** tab control an Elegoo Centauri Carbon 2 through the Elegoo
cloud, and makes Orca's **Upload and Print** button start the print. No extra tab.

## How

The printer preset uses host type **OctoPrint** with hostname `127.0.0.1:47891`. Orca then shows
`http://127.0.0.1:47891/` in the Device tab and uploads with the OctoPrint API. (With host type *Elegoo Link*, Orca
shows its bundled LAN page instead, which connects to `ws://<ip>:9001` and cannot reach a cloud-bound printer.)

- `plugin.py`: loopback HTTP server started when Orca loads the plugin. Elegoo account, OctoPrint upload endpoint,
  upload to the cloud storage, the job. Never talks to the printer.
- `page.html`: the Device page. Holds the only link to the printer (Agora RTM, Agora RTC for the camera), sends every
  printer command, starts the job.
- `build.py`: writes `dist/cc2_device.py`, the single file Orca installs, with the page inside.

The Python side does nothing at idle; the page gets its state over one server-sent event stream. The page reads the
printer status every 15 seconds while it is visible or a print runs, and retries a lost link at the same pace.

The Agora SDK accepts one client per user until the page is loaded again, even after a logout. The page therefore keeps its
client and signs it in again for every reconnection.

## HTTP contract (all on 127.0.0.1:47891)

Every request: `Host` must be `127.0.0.1:47891` or `localhost:47891`, else 403. Any request whose `Origin` header is
present and is not one of those two origins, or whose `Sec-Fetch-Site` names another site: 403. No CORS headers. This
stops web pages, not local programs: nothing on this port asks for a credential.

| Request | Answer |
|---|---|
| `GET /` | the page |
| `GET /api/version` | `{"api":"0.1","server":"1.0","text":"OctoPrint (Elegoo CC2 cloud)"}` |
| `POST /api/files/local` | Orca's multipart upload, fields `print` (`true`/`false`), `path`, optional `plateindex`, `file` (`.gcode` or `.gcode.3mf`; streamed to a file under the data dir, never held in memory twice). 201 `{"done":true,"files":{"local":{"name":...}}}` as soon as the file is received; the cloud upload continues in the background. 409 when a job is already uploading. |
| `GET /ui/events` | SSE. Event `state` (full state, sent at once and on every change) and `replaced` (a newer page took over; this page must drop its printer link and offer a "Use here" button). |
| `GET /ui/link` | Agora credentials for the bound printer: `{appId, userId, sn, name, rtmUserId, rtmToken, rtcUserId, rtcToken}`; 401 when signed out, 404 when no printer is bound, 502 when the cloud does not answer. Reads the printer list when it is not known yet |
| `GET /ui/files?page=` , `GET /ui/history?page=` | cloud lists, normalized `{items:[...], more:bool}` |
| `POST /ui/job/done` `{id}` / `POST /ui/job/drop` `{id}` | the page claims the job just before it starts it (or hands it over) / the user dismissed it. `done` answers 409 when `id` is not the current job, so two pages can never start the same one |
| `POST /ui/job/hold` `{id}` | the page asked the user about this job: sets `held`, and no page starts it by itself any more |
| `POST /ui/prefs` | `{plate, level:bool, timelapse:bool, camera:bool, sn}`, any subset; `plate` is `"A"` or `"B"`, and `""` in the state until the user picks one; `sn` picks one of several printers |
| `POST /ui/signout` | ends the session |
| `GET /signin` | goes to Elegoo's own sign-in page, relayed from `account.elegoo.com` under `/account/`, `/assets/`, `/icons/` and `/terms`, with `/signin/shim.js` added: it presents the browser as ElegooSlicer, receives the session and clears the web storage |
| `POST /signin/session` | the session that the shim received |

State: `{account:{signedIn,name}, printers:[{sn,name}], sn, prefs, job}`; `job` is null or
`{id, name, size, md5, print:bool, held:bool, sn, received:<epoch s>, phase:"uploading"|"ready"|"failed", progress:0..1, url, error,
filaments:[{index,type,color,grams}], seconds, plate:<curr_bed_type>, layers}`. Access and refresh tokens never reach the page
or a log. `job.sn` is the printer selected when the upload began. `printers` is empty until `/ui/link` has read the list,
which happens for every new page. Whatever ends or replaces the session also drops the job. A failed token renewal ends
the session only when the cloud rejects it, not when it is busy (423, 429, 5xx, 900 to 999).

## Starting a job (page)

`phase:"ready"`: ask the printer to download it (`1058` old task, then `1057`, wait for `6006`). Then, when `print` is true,
start by itself (`1020`) only if all hold: received less than 10 minutes ago, sent for this printer, never held, no other
start under way, printer idle, a plate side chosen, every used filament has one clear slot. Otherwise hold the job in the plugin, open the
start sheet, filled in, with the reason, and wait for the user. With `print` false: the
file is on the printer, no start. A newer job ends the download of the one before it.

Slot match, per used filament, on all loaded trays of the same type: nearest colour (Euclidean RGB); unclear when the
distance is over 90, another *different* colour is less than 25 further, or every tray of that colour already serves
another filament. An unclear slot is never started.

A start is sent once, never retried. "Did not start" is said only when the printer refused it or is offline; after any
other error the page reads the status and says what it sees.
