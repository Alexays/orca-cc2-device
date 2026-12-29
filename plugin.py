# /// script
# requires-python = ">=3.12"
#
# [tool.orcaslicer.plugin]
# name = "Elegoo CC2 Device"
# description = "Controls an Elegoo Centauri Carbon 2 through the Elegoo cloud from the Device tab, and starts prints sent with Upload and Print."
# author = "Alexays"
# version = "0.1.2"
# ///
"""Loopback server behind Orca's Device tab for a cloud-bound Elegoo Centauri Carbon 2."""

import base64
import hashlib
import http.client
import http.server
import json
import os
import re
import socket
import socketserver
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import orca

# Filled in by build.py.
PAGE = ""

HOST = "127.0.0.1"
PORT = int(os.environ.get("CC2_PORT", 47891))
# Seconds left to a closing OrcaSlicer to free the port: a new one can start before the old one is gone.
PORT_WAIT = 20
API = os.environ.get("CC2_API", "https://matrix.elegoo.com")
LOGIN = os.environ.get("CC2_LOGIN", "https://account.elegoo.com")
STORAGE = "https://iot.elegoo.com"
AGENT = "OrcaSlicer-CC2-Device/0.1.2"
AGORA_APP_ID = "d035320941e34cd5bc4ec106eff05580"

ACCOUNTS = "/api/v1/account-center-server/account-auth"
DEVICES = "/api/v1/device-management-server"
EXPIRED = (401, 30010, 30012)
# Elegoo's codes for "try again later": locked, too many requests, server errors.
BUSY = (423, 429, *range(500, 1000))

MAX_FILE = 500 * 1024 * 1024
CHUNK = 256 * 1024
SCAN = 512 * 1024
PER_PAGE = 20

SECURITY = ["/usr/bin/security", "-i"]
# Tests name another keychain; empty means the user's own.
KEYCHAIN = ""
KEYCHAIN_ITEM = "Elegoo CC2 Device for OrcaSlicer"
# `security -i` cuts its input lines at 4096 bytes, so the session is stored in parts. The record has a
# fixed size: every write replaces every part.
PARTS, PART_SIZE = 4, 3000

# No plate side until the user picks one: the wrong side means a wrong first layer height.
DEFAULT_PREFS = {"plate": "", "level": False, "timelapse": False, "camera": True}

SIGNED_IN = """<!doctype html><meta charset="utf-8"><title>Signed in</title>
<meta name="viewport" content="width=device-width"><meta name="color-scheme" content="light dark">
<body style="font:16px system-ui;display:grid;place-content:center;height:90vh;text-align:center">
<h1 style="font-size:20px">Signed in</h1><p>You can close this tab and go back to OrcaSlicer.</p>"""

# Elegoo's page builds window.nativeIpc itself: it posts JSON to window.wx and expects the answer in
# window.HandleStudio. It also logs every message, tokens included, and keeps the session in web storage.
SIGNIN_SHIM = """(() => {
  const agent = navigator.userAgent + " ElegooSlicer";
  Object.defineProperty(navigator, "userAgent", { get: () => agent });
  console.log = () => {};
  const forget = () => { localStorage.clear(); sessionStorage.clear(); };
  forget();
  addEventListener("pagehide", forget);
  const notice = (text, url) => {
    const box = document.createElement(url ? "a" : "div");
    box.textContent = text;
    if (url) { box.href = url; box.target = "_blank"; box.rel = "noopener"; box.onclick = () => box.remove(); }
    box.style.cssText = "position:fixed;inset:16px 16px auto;z-index:99999;padding:14px;border-radius:8px;" +
      "background:#1f5fd0;color:#fff;font:16px system-ui;text-align:center";
    document.body.append(box);
  };
  const handlers = {
    "report.userInfo": async (info) => {
      const answer = await fetch("/signin/session", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(info),
      });
      if (!answer.ok) {
        notice((await answer.json()).error);
        throw new Error("session refused");
      }
      location.replace("/signin/done");
    },
    "report.websiteOpen": async ({ url }) => {
      if (!/^https:/.test(url)) throw new Error("not a web address");
      const tab = window.open(url);
      if (tab) tab.opener = null;
      else notice("Continue in a new tab", url);
    },
  };
  window.wx = {
    async postMessage(text) {
      const { id, method, type, params } = JSON.parse(text);
      if (type !== "request") return;
      let code = 0;
      try { await handlers[method]?.(params); } catch { code = 1; }
      window.HandleStudio({ id, method, type: "response", code, message: code ? "failed" : "success", data: null });
    },
  };
})();
"""
# No third-party script may run on this origin: it could call the /ui routes.
SIGNIN_POLICY = (
    f"script-src 'self'; connect-src 'self' {API}; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
)


class Refused(Exception):
    """An error with an HTTP status and a text the user can read."""

    def __init__(self, status, text):
        super().__init__(text)
        self.status = status


class Dropped(Exception):
    """The job was dismissed while its file was being sent."""


def fetch(method, url, headers, body=None, timeout=30):
    parts = urlsplit(url)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    connection = kind(parts.hostname, parts.port, timeout=timeout)
    try:
        target = f"{parts.path or '/'}?{parts.query}" if parts.query else parts.path or "/"
        connection.request(method, target, body, {"User-Agent": AGENT, **headers})
        answer = connection.getresponse()
        return answer.status, answer.headers, answer.read()
    except PermissionError:
        raise Refused(
            502,
            f"OrcaSlicer blocked the connection to {parts.hostname}. Allow it when OrcaSlicer asks, then try again.",
        ) from None
    except (OSError, http.client.HTTPException) as error:
        reason = getattr(error, "strerror", None) or type(error).__name__
        raise Refused(502, f"No connection to {parts.hostname}: {reason}") from None
    finally:
        connection.close()


def ask_cloud(method, path, token="", body=None):
    """One call to the Elegoo API: (code, message, data)."""
    headers = {"Accept": "application/json", "User-Lang": "en"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    status, _, raw = fetch(method, API + path, headers, body)
    try:
        answer = json.loads(raw)
        return int(answer["code"]), str(answer.get("msg") or ""), answer.get("data")
    except (ValueError, KeyError, TypeError):
        if status == 401:
            return 401, "", None
        raise Refused(502, f"The Elegoo cloud answered HTTP {status}") from None


# Session storage


def dpapi(data, protect):
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    buffer = ctypes.create_string_buffer(data, len(data))
    source, result = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), Blob()
    crypt = ctypes.windll.crypt32
    call = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    ui_forbidden = 1
    if not call(ctypes.byref(source), None, None, None, None, ui_forbidden, ctypes.byref(result)):
        raise OSError("DPAPI refused the session")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(result.data)


def run_security(command, values=("",) * PARTS):
    lines = [f'{command} -a session-{i} -s "{KEYCHAIN_ITEM}"{value} {KEYCHAIN}\n' for i, value in enumerate(values)]
    ours, theirs = socket.socketpair()
    with ours:
        with theirs:
            # Not PIPE: subprocess opens its pipes by descriptor, which Orca denies.
            process = subprocess.Popen(SECURITY, stdin=theirs, stdout=theirs, stderr=theirs)
        # The keychain may be asking the user for a password.
        ours.settimeout(120)
        ours.sendall("".join(lines).encode())
        ours.shutdown(socket.SHUT_WR)
        output = bytearray()
        while data := ours.recv(CHUNK):
            output += data
    process.wait()
    return output


def replace_file(path, data):
    fresh = path.with_suffix(".new")
    # Not open(): Orca asks the user about a file opened by descriptor.
    file = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(file, data)
    finally:
        os.close(file)
    os.replace(fresh, path)


def load_session(path):
    try:
        if sys.platform == "darwin":
            raw = base64.b64decode(run_security("find-generic-password", (" -w",) * PARTS))
        else:
            raw = path.read_bytes()
            if sys.platform == "win32":
                raw = dpapi(raw, False)
        return json.loads(raw) if raw else None
    except (OSError, ValueError):
        return None


def save_session(path, session):
    raw = json.dumps(session).encode()
    if sys.platform == "darwin":
        text = base64.b64encode(raw.ljust(PARTS * PART_SIZE * 3 // 4)).decode()
        if len(text) > PARTS * PART_SIZE:
            raise OSError("The session is too large for the keychain")
        parts = [f" -U -w {text[i * PART_SIZE : (i + 1) * PART_SIZE]}" for i in range(PARTS)]
        run_security("add-generic-password", parts)
        # `security -i` hides whether its commands worked.
        if load_session(path) != session:
            raise OSError("The keychain did not keep the session")
    else:
        replace_file(path, dpapi(raw, True) if sys.platform == "win32" else raw)


def delete_session(path):
    if sys.platform == "darwin":
        run_security("delete-generic-password")
        if b'"svce"' in run_security("find-generic-password"):
            raise OSError("The keychain did not delete the session")
    else:
        path.unlink(missing_ok=True)


# Files sent by Orca


class Body:
    """A request body, bounded by its Content-Length."""

    def __init__(self, stream, length):
        self.stream, self.left = stream, length

    def read(self):
        data = self.stream.read(min(CHUNK, self.left)) if self.left else b""
        self.left = self.left - len(data) if data else 0
        return data


class Output:
    """A file being written, with its size and MD5."""

    def __init__(self, path):
        self.file = open(path, "wb")
        self.md5 = hashlib.md5(usedforsecurity=False)
        self.size = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.file.close()

    def write(self, data):
        self.size += len(data)
        if self.size >= MAX_FILE:
            raise Refused(413, "The Elegoo cloud takes files under 500 MB")
        self.md5.update(data)
        self.file.write(data)


def read_form(body, boundary, output):
    """Parse multipart/form-data: returns (fields, file name), the file's bytes go to output."""
    marker = b"\r\n--" + boundary
    # The first boundary has no line break before it.
    pending = b"\r\n"

    def more():
        data = body.read()
        if not data:
            raise Refused(400, "The upload was cut off")
        return data

    def until(stop, sink):
        nonlocal pending
        while (at := pending.find(stop)) < 0:
            # The end of what was read may be the start of the stop sequence.
            sure = max(0, len(pending) - len(stop) + 1)
            sink(pending[:sure])
            pending = pending[sure:] + more()
        sink(pending[:at])
        pending = pending[at + len(stop) :]

    def small(stop):
        value = bytearray()

        def sink(data):
            value.extend(data)
            if len(value) > 16384:
                raise Refused(400, "The upload form is not valid")

        until(stop, sink)
        return bytes(value)

    fields, name = {}, None
    small(marker)
    while True:
        while len(pending) < 2:
            pending += more()
        if pending.startswith(b"--"):
            return fields, name
        small(b"\r\n")
        # Put the line break back, so that a part without headers is found too.
        pending = b"\r\n" + pending
        headers = small(b"\r\n\r\n").decode("utf-8", "replace")
        disposition = re.search(r"^content-disposition:(.*)$", headers, re.I | re.M)
        values = dict(re.findall(r';\s*(\w+)="((?:\\.|[^"\\])*)"', disposition[1] if disposition else ""))
        if "filename" in values and values.get("name") == "file":
            if name is not None:
                raise Refused(400, "Send one file at a time")
            name = re.sub(r"\\(.)", r"\1", values["filename"]).replace("%22", '"')
            until(marker, output.write)
        else:
            fields[values.get("name", "")] = small(marker).decode("utf-8", "replace")


def extract_plate(source, plate, target):
    """Write one plate's G-code from a .gcode.3mf to the target path."""
    try:
        with zipfile.ZipFile(source) as archive:
            plates = {
                int(found[1]): entry
                for entry in archive.namelist()
                if (found := re.fullmatch(r"Metadata/plate_(\d+)\.gcode", entry))
            }
            if not plates:
                raise Refused(400, "This 3MF holds no G-code: slice the plate first")
            entry = plates.get(int(plate)) if plate.isdecimal() else plates[min(plates)]
            if not entry:
                raise Refused(400, f"This 3MF holds no G-code for plate {plate}")
            with archive.open(entry) as stream, Output(target) as output:
                while data := stream.read(CHUNK):
                    output.write(data)
                return output
    except zipfile.BadZipFile:
        raise Refused(400, "This 3MF file is damaged") from None


def read_gcode_facts(path):
    """What the page shows about a G-code file, from the comments at its two ends."""
    with open(path, "rb") as file:
        text = file.read(SCAN)
        file.seek(max(len(text), os.path.getsize(path) - SCAN))
        text += b"\n" + file.read()
    # The length limit keeps the searches below fast on any file.
    found = re.findall(
        r"^; (filament|total layer number|total layers count|filament used \[g\]|filament_type|filament_colour"
        r"|curr_bed_type|estimated printing time \(normal mode\))[ \t]*[:=](.{0,1000})",
        text.decode("utf-8", "replace"),
        re.M,
    )
    facts = {key: value.strip() for key, value in found}
    types = [value.strip(' "') for value in facts.get("filament_type", "").split(";")]
    colors = [value.strip(' "') for value in facts.get("filament_colour", "").split(";")]
    grams = [float(value) for value in re.findall(r"[\d.]+", facts.get("filament used [g]", ""))]
    used = [int(value) for value in re.findall(r"\d+", facts.get("filament", ""))]
    used = used or [i for i, value in enumerate(grams, 1) if value > 0]
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    duration = facts.get("estimated printing time (normal mode)", "")
    layers = facts.get("total layers count") or facts.get("total layer number") or "0"
    return {
        "filaments": [
            {
                # The number of the G-code's T command.
                "index": i - 1,
                "type": types[i - 1] if i <= len(types) else "",
                "color": colors[i - 1] if i <= len(colors) else "",
                "grams": grams[i - 1] if i <= len(grams) else 0,
            }
            for i in sorted(set(used))
        ],
        "seconds": sum(int(n) * units[unit] for n, unit in re.findall(r"(\d+)([dhms])", duration)),
        "plate": facts.get("curr_bed_type", ""),
        "layers": int(layers) if layers.isdecimal() else 0,
    }


class Device:
    """The account, the job and the page's event stream."""

    def __init__(self, folder):
        self.session_path = folder / "session.bin"
        self.prefs_path = folder / "prefs.json"
        self.uploads = folder / "uploads"
        self.uploads.mkdir(parents=True, exist_ok=True)
        for leftover in self.uploads.iterdir():
            leftover.unlink()

        # Guards everything the page sees; notified on every change.
        self.changed = threading.Condition()
        self.version = 0
        self.closing = False
        self.page = None
        self.printers = []
        self.job = None
        self.receiving = False
        self.prefs = dict(DEFAULT_PREFS)
        try:
            self.prefs.update(json.loads(self.prefs_path.read_bytes()))
        except (OSError, ValueError):
            pass

        # Held across a refresh, so that concurrent calls share one. Taken before `changed`, never after.
        self.account = threading.RLock()
        self.session = None
        self.session_loaded = False

    def update(self, **values):
        with self.changed:
            for key, value in values.items():
                setattr(self, key, value)
            self.version += 1
            self.changed.notify_all()

    def close(self):
        self.update(closing=True, job=None)

    # Account

    def current_session(self):
        with self.account:
            if not self.session_loaded:
                self.session = load_session(self.session_path)
                self.session_loaded = True
            return self.session

    def set_session(self, session, same_account=False):
        """Returns whether the storage followed; the session itself changes in any case."""
        with self.account:
            self.session_loaded = True
            # Another account must not print this one's file.
            self.update(session=session, **({} if same_account else {"printers": [], "job": None}))
            try:
                if session:
                    save_session(self.session_path, session)
                else:
                    delete_session(self.session_path)
            except OSError as error:
                print(f"Elegoo CC2 Device: the session is not stored ({type(error).__name__})", file=sys.stderr)
                return False
            return True

    def renew_session(self, stale_token):
        with self.account:
            session = self.current_session()
            if session and session["accessToken"] == stale_token:
                code, message, data = ask_cloud(
                    "POST",
                    f"{ACCOUNTS}/token/refresh",
                    body={"refreshToken": session["refreshToken"], "clientId": "Slicer"},
                )
                token = (data or {}).get("accessToken") or (data or {}).get("token")
                if code == 0 and token:
                    refresh = data.get("refreshToken") or session["refreshToken"]
                    self.set_session({**session, "accessToken": token, "refreshToken": refresh}, same_account=True)
                elif code in BUSY:
                    raise Refused(502, f"The Elegoo cloud is not available: {message or code}")
                else:
                    self.set_session(None)
            return self.session

    def call(self, method, path):
        """An API call with the session, refreshed once when it has expired."""
        session = self.current_session()
        for last_try in (False, True):
            if not session:
                break
            code, message, data = ask_cloud(method, path, session["accessToken"])
            if code == 0:
                return data
            if code not in EXPIRED:
                raise Refused(502, f"The Elegoo cloud refused: {message or code}")
            if last_try:
                self.set_session(None)
                break
            session = self.renew_session(session["accessToken"])
        raise Refused(401, "Sign in to your Elegoo account in the Device tab first")

    def selected_printer(self):
        """The printer chosen in the preferences, else the first one."""
        chosen = [printer for printer in self.printers if printer["sn"] == self.prefs.get("sn")]
        return (chosen or self.printers or [None])[0]

    def bound_printer(self):
        if not self.printers:
            found = self.call("GET", f"{DEVICES}/device/list")
            if not found:
                raise Refused(404, "No printer is bound to this Elegoo account. Bind it from the printer's screen.")
            self.update(
                printers=[
                    {"sn": item["serialNo"], "name": item.get("deviceName") or item["serialNo"]} for item in found
                ]
            )
        return self.selected_printer()

    def sign_out(self):
        session = self.current_session()
        removed = self.set_session(None)
        if session:
            try:
                ask_cloud("POST", f"{ACCOUNTS}/logout", session["accessToken"], {})
            except Refused:
                pass
        if not removed:
            raise Refused(500, f'The stored session could not be deleted. Delete "{KEYCHAIN_ITEM}" in Keychain Access.')

    # Page

    def state(self):
        printer = self.selected_printer()
        return {
            "account": {"signedIn": bool(self.session), "name": self.session["name"] if self.session else ""},
            "printers": self.printers,
            "sn": printer["sn"] if printer else "",
            "prefs": {key: self.prefs[key] for key in DEFAULT_PREFS},
            "job": self.job,
        }

    def stream(self, output):
        """Send the state on every change until a newer page takes over."""
        page = object()
        self.current_session()
        # A new page asks for the link, which reads the printers again.
        self.update(page=page, printers=[])
        seen = -1
        while True:
            with self.changed:
                self.changed.wait_for(lambda: self.closing or self.page is not page or self.version != seen)
                if self.closing:
                    return
                if self.page is not page:
                    break
                seen, text = self.version, json.dumps(self.state())
            output.write(f"event: state\ndata: {text}\n\n".encode())
        output.write(b"event: replaced\ndata: {}\n\n")

    def link(self):
        printer = self.bound_printer()
        data = self.call("GET", f"{DEVICES}/device/list/agora-token?source=slicer")
        token = data["agoraToken"]
        return {
            "appId": AGORA_APP_ID,
            "userId": str(token["userId"]),
            **printer,
            **{key: token[key] for key in ("rtmUserId", "rtmToken", "rtcUserId", "rtcToken")},
        }

    def files(self, page):
        query = {"serialNo": self.bound_printer()["sn"], "pageNo": page, "pageSize": PER_PAGE}
        data = self.call("GET", f"{DEVICES}/local-file/page?{urlencode(query)}") or {}
        items = [
            {
                "name": item.get("filename", ""),
                "seconds": item.get("printTime") or 0,
                "layers": item.get("layer") or 0,
                "grams": item.get("totalFilamentUsed") or 0,
                "filaments": [
                    {"index": used.get("t", 0), "type": used.get("type", ""), "color": used.get("color", "")}
                    for used in json.loads(item.get("colorMap") or "[]")
                ],
            }
            for item in data.get("list") or []
        ]
        return {"items": items, "more": page * PER_PAGE < (data.get("total") or 0)}

    def history(self, page):
        query = {
            "deviceCode": self.bound_printer()["sn"],
            "pageNo": page,
            "pageSize": PER_PAGE,
            "eventKey": "history_task",
            "sort": "create_time,desc",
        }
        data = self.call("GET", f"{DEVICES}/device/event-data/page?{urlencode(query)}") or {}
        items = []
        for item in data.get("list") or []:
            task = json.loads(item.get("eventValue") or "{}")
            items.append(
                {
                    "name": task.get("task_name", ""),
                    "begin": task.get("begin_time") or 0,
                    "end": task.get("end_time") or 0,
                }
            )
        return {"items": items, "more": page * PER_PAGE < (data.get("total") or 0)}

    def set_prefs(self, values):
        for key, value in values.items():
            if key == "plate":
                valid = value in ("A", "B")
            elif key == "sn":
                valid = any(printer["sn"] == value for printer in self.printers)
            else:
                valid = key in DEFAULT_PREFS and isinstance(value, bool)
            if not valid:
                raise Refused(400, f"Not a valid preference: {key}")
        with self.changed:
            prefs = {**self.prefs, **values}
            replace_file(self.prefs_path, json.dumps(prefs).encode())
            self.update(prefs=prefs)

    # Job

    def receive(self, body, boundary):
        """Take Orca's upload and start sending it to the cloud. Returns the file name."""
        with self.changed:
            if self.receiving or (self.job and self.job["phase"] == "uploading"):
                raise Refused(409, "Another file is still being sent to the Elegoo cloud")
            self.receiving = True
        job_id = uuid.uuid4().hex
        upload, gcode = self.uploads / f"{job_id}.upload", self.uploads / f"{job_id}.gcode"
        try:
            if not self.current_session():
                raise Refused(401, "Sign in to your Elegoo account in the Device tab first")
            with Output(upload) as output:
                fields, name = read_form(body, boundary, output)
            name = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', "_", re.split(r"[/\\]", name or "")[-1])
            if not output.size:
                raise Refused(400, "The file is empty")
            if name.lower().endswith(".3mf"):
                output = extract_plate(upload, fields.get("plateindex", ""), gcode)
                upload.unlink()
                if not output.size:
                    raise Refused(400, "The G-code of this plate is empty")
                name = re.sub(r"(\.gcode)?\.3mf$", ".gcode", name, flags=re.I)
            elif name.lower().endswith(".gcode"):
                os.replace(upload, gcode)
            else:
                raise Refused(400, "Only .gcode and .gcode.3mf files can be printed")
            job = {
                "id": job_id,
                "name": name,
                "size": output.size,
                "md5": output.md5.hexdigest(),
                "print": fields.get("print") == "true",
                "held": False,
                "sn": "",
                "received": int(time.time()),
                "phase": "uploading",
                "progress": 0,
                "url": "",
                "error": "",
                **read_gcode_facts(gcode),
            }
            self.update(job=job)
            threading.Thread(target=self.send_to_cloud, args=(job, gcode, output.md5.digest()), daemon=True).start()
            return name
        except BaseException:
            upload.unlink(missing_ok=True)
            gcode.unlink(missing_ok=True)
            raise
        finally:
            self.receiving = False

    def update_job(self, job_id, **values):
        with self.changed:
            if self.closing or not self.job or self.job["id"] != job_id:
                raise Dropped
            self.update(job={**self.job, **values})

    def send_to_cloud(self, job, path, digest):
        def chunks():
            sent = shown = 0
            with open(path, "rb") as file:
                while data := file.read(CHUNK):
                    yield data
                    sent += len(data)
                    if sent * 100 // job["size"] > shown:
                        shown = sent * 100 // job["size"]
                        self.update_job(job["id"], progress=sent / job["size"])

        try:
            printer = self.bound_printer()
            md5 = base64.b64encode(digest).decode()
            query = {"filename": job["name"], "bucketAlias": "iot-private", "module": "gcode", "fileMd5": md5}
            place = self.call("GET", f"{DEVICES}/oss/biz-entrypoint?{urlencode(query)}")
            headers = {
                "Content-Type": "application/octet-stream",
                "Content-MD5": md5,
                "Content-Length": str(job["size"]),
            }
            status, _, _ = fetch("PUT", place["entrypoint"], headers, chunks(), timeout=120)
            if not 200 <= status < 300:
                raise Refused(502, f"The Elegoo storage refused the file (HTTP {status})")
            result = {"phase": "ready", "progress": 1, "url": place["accessUrl"], "sn": printer["sn"]}
        except Dropped:
            return
        except Refused as error:
            result = {"phase": "failed", "error": str(error)}
        except Exception as error:
            result = {"phase": "failed", "error": f"The upload failed ({type(error).__name__})"}
        finally:
            path.unlink(missing_ok=True)
        try:
            self.update_job(job["id"], **result)
        except Dropped:
            pass

    def hold_job(self, job_id):
        """The page asked the user about this job: no page may start it by itself any more."""
        try:
            self.update_job(job_id, held=True)
        except Dropped:
            pass

    def end_job(self, job_id):
        """False when another page already ended this job."""
        with self.changed:
            if not self.job or self.job["id"] != job_id:
                return False
            self.update(job=None)
            return True

    # Sign-in

    def finish_signin(self, info):
        fields = {key: info.get(key) for key in ("accessToken", "refreshToken")}
        if not all(isinstance(value, str) and re.fullmatch(r"[\x21-\x7e]+", value) for value in fields.values()):
            raise Refused(400, "Elegoo's page sent no usable session")
        self.set_session({**fields, "name": str(info.get("nickname") or info.get("email") or "Elegoo account")})


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "cc2-device"
    sys_version = ""
    timeout = 60

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.handle_route(self.get)

    def do_POST(self):
        self.handle_route(self.post)

    def handle_route(self, route):
        self.body = Body(self.rfile, 0)
        try:
            length = self.headers.get("Content-Length", "0")
            if "Transfer-Encoding" in self.headers or not length.isdecimal():
                raise Refused(411, "Content-Length is required")
            self.body.left = int(length)
            self.check_sender()
            if not self.path.startswith("/"):
                raise Refused(400, "Wrong address")
            url = urlsplit(self.path)
            route(url.path, parse_qs(url.query))
        except Refused as error:
            if self.path.startswith("/api/"):
                # Orca shows this body as it is.
                self.answer(error.status, str(error), "text/plain; charset=utf-8")
            else:
                self.answer(error.status, {"error": str(error)})
        except (ConnectionError, TimeoutError):
            pass
        except Exception as error:
            print(f"Elegoo CC2 Device: {type(error).__name__} on {urlsplit(self.path).path}", file=sys.stderr)
            self.answer(500, {"error": f"Unexpected error ({type(error).__name__})"})

    def check_sender(self):
        """Refuse any web page but ours, and any name that DNS could point at this server."""
        hosts = [f"{name}:{self.server.server_port}" for name in (HOST, "localhost")]
        sent = self.headers.get_all("Host", [])
        if len(sent) != 1 or sent[0].lower() not in hosts:
            raise Refused(403, "Wrong host")
        if any(origin not in [f"http://{host}" for host in hosts] for origin in self.headers.get_all("Origin", [])):
            raise Refused(403, "Wrong origin")
        # Images, scripts and links from other sites carry no Origin.
        if self.headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin"):
            raise Refused(403, "Wrong site")

    def answer(self, status, content, kind="application/json", *headers):
        # Closing with unread input would reset the connection before the client reads the answer.
        while self.body.read():
            pass
        if not isinstance(content, (str, bytes)):
            content = json.dumps(content)
        if isinstance(content, str):
            content = content.encode()
        self.start(status, kind, [("Content-Length", str(len(content))), *headers])
        self.wfile.write(content)

    def start(self, status, kind, headers=()):
        self.send_response(status)
        for name, value in (
            ("Content-Type", kind),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            ("X-Frame-Options", "DENY"),
            ("Cross-Origin-Resource-Policy", "same-origin"),
            *headers,
        ):
            self.send_header(name, value)
        self.end_headers()

    def read_json(self):
        if self.body.left > 65536:
            raise Refused(413, "Too much data")
        try:
            value = json.loads(self.body.read())
        except ValueError:
            value = None
        if not isinstance(value, dict):
            raise Refused(400, "A JSON object is expected")
        return value

    def get(self, path, query):
        device = self.server.device
        if path == "/":
            self.answer(200, PAGE, "text/html; charset=utf-8")
        elif path == "/api/version":
            self.answer(200, {"api": "0.1", "server": "1.0", "text": "OctoPrint (Elegoo CC2 cloud)"})
        elif path == "/ui/events":
            self.start(200, "text/event-stream")
            device.stream(self.wfile)
        elif path == "/ui/link":
            self.answer(200, device.link())
        elif path in ("/ui/files", "/ui/history"):
            page = query.get("page", ["1"])[0]
            if not page.isdecimal() or page == "0":
                raise Refused(400, "Wrong page number")
            self.answer(200, (device.files if path == "/ui/files" else device.history)(int(page)))
        elif path == "/signin":
            theme = "dark" if query.get("theme") == ["dark"] else "light"
            target = urlencode({"region": "global", "theme": theme, "deviceId": uuid.uuid4().hex})
            self.answer(302, "", "text/plain", ("Location", f"/account/slicer-login?{target}"))
        elif path == "/signin/shim.js":
            self.answer(200, SIGNIN_SHIM, "text/javascript; charset=utf-8")
        elif path == "/signin/done":
            self.answer(200, SIGNED_IN, "text/html; charset=utf-8")
        elif path.startswith(("/account/", "/assets/", "/icons/", "/terms")):
            self.pass_through()
        else:
            raise Refused(404, "Not found")

    def post(self, path, _):
        device = self.server.device
        if path == "/api/files/local":
            boundary = re.fullmatch(
                r'multipart/form-data;.*?boundary=("?)([^"\s;]{1,70})\1.*', self.headers.get("Content-Type", ""), re.I
            )
            if not boundary:
                raise Refused(400, "A multipart form is expected")
            name = device.receive(self.body, boundary[2].encode("latin-1"))
            self.answer(201, {"done": True, "files": {"local": {"name": name}}})
            return
        if path == "/signin/session":
            device.finish_signin(self.read_json())
        elif path in ("/ui/job/done", "/ui/job/drop"):
            # A page must own the job before it starts the print; dismissing twice does no harm.
            if not device.end_job(self.read_json().get("id")) and path == "/ui/job/done":
                raise Refused(409, "This job is already finished")
        elif path == "/ui/job/hold":
            device.hold_job(self.read_json().get("id"))
        elif path == "/ui/prefs":
            device.set_prefs(self.read_json())
        elif path == "/ui/signout":
            device.sign_out()
        else:
            raise Refused(404, "Not found")
        self.answer(200, {"ok": True})

    def pass_through(self):
        """Serve Elegoo's sign-in page from here. No cookie goes either way."""
        # Elegoo's CDN refuses unknown agents on pages.
        forwarded = {
            name: self.headers[name] for name in ("User-Agent", "Accept", "Accept-Language") if name in self.headers
        }
        status, headers, content = fetch("GET", LOGIN + self.path, {**forwarded, "Accept-Encoding": "identity"})
        kind = headers.get("Content-Type", "application/octet-stream")
        if kind.startswith("text/html"):
            content = re.sub(rb"<head[^>]*>", rb'\g<0><script src="/signin/shim.js"></script>', content, count=1)
        self.answer(status, content, kind, ("Content-Security-Policy", SIGNIN_POLICY))


class Server(http.server.ThreadingHTTPServer):
    # On Windows this option would let a second program take the port over.
    allow_reuse_address = os.name != "nt"
    request_queue_size = 64

    def server_bind(self):
        # HTTPServer.server_bind also looks the host name up, which can take seconds.
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, *_):
        # A client that left early; route errors are handled in Handler.
        pass


class Service:
    """The running server. `serve_forever` would wake up twice a second, so it has its own loop."""

    def __init__(self):
        deadline = time.monotonic() + PORT_WAIT
        while True:
            try:
                self.server = Server((HOST, PORT), Handler)
                break
            except PermissionError:
                raise
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        f"Port {PORT} is already used by another program or another OrcaSlicer window. "
                        "Close it, then load the plugin again."
                    ) from None
            time.sleep(0.25)
        folder = os.environ.get("CC2_DATA")
        if not folder:
            data = next(parent for parent in Path(__file__).parents if parent.name == "orca_plugins").parent
            folder = data / "plugin_data" / "cc2_device"
        try:
            self.device = self.server.device = Device(Path(folder))
        except BaseException:
            self.server.server_close()
            raise
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.device.closing:
            self.server.handle_request()

    def stop(self):
        self.device.close()
        try:
            socket.create_connection((HOST, self.server.server_port), 1).close()
        except OSError:
            pass
        self.thread.join(5)
        self.server.server_close()


class DeviceServer(orca.script.ScriptPluginCapabilityBase):
    service = None

    def get_name(self):
        return "Elegoo CC2 Device"

    def on_load(self):
        self.service = Service()

    def on_unload(self):
        if self.service:
            self.service.stop()

    def execute(self):
        return orca.ExecutionResult.success(
            f"Set the printer's host type to OctoPrint and its address to {HOST}:{PORT}, then open the Device tab."
        )


@orca.plugin
class ElegooDevice(orca.base):
    def register_capabilities(self):
        orca.request_permissions(
            network=[API, LOGIN, STORAGE, f"http://{HOST}"],
            process=[str(SECURITY)] if sys.platform == "darwin" else [],
            threading=True,
        )
        orca.register_capability(DeviceServer)
