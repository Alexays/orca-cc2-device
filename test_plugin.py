"""Tests of the built plugin against a fake Elegoo cloud. Usage: python3.12 -m unittest -v test_plugin"""

import base64
import contextlib
import hashlib
import http.client
import http.server
import importlib.util
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

# Orca's audit rules are checked below: Python must not write its own cache meanwhile.
sys.dont_write_bytecode = True

import build

HERE = Path(__file__).resolve().parent
ONE_COLOR = HERE / "fixtures" / "one-color.gcode.3mf"
TWO_COLORS = HERE / "fixtures" / "two-colors.gcode.3mf"
PAGE = '<!doctype html><title>x</title><script>const a = """\'\'\'\\n\\N{x} \\u0041", b = `é\r\n`</script>'
GCODE = b"""; HEADER_BLOCK_START
; total layer number: 12
; filament: 3,1
; HEADER_BLOCK_END
G1 X1
; filament used [g] = 1.50, 0.00, 2.25
; estimated printing time (normal mode) = 1d 2h 3m 4s
; filament_colour = #112233;#445566;#778899
; filament_type = PLA;PETG;TPU
; curr_bed_type = Cool Plate
"""
BOUNDARY = "----frontier"


def form(*parts, boundary=BOUNDARY, end="--\r\n"):
    body = b""
    for headers, content in parts:
        body += f"--{boundary}\r\n{headers}\r\n\r\n".encode() + content + b"\r\n"
    return body + f"--{boundary}{end}".encode()


def upload_form(content, name="part.gcode", **fields):
    fields = {"print": "true", "path": "", **fields}
    parts = [(f'Content-Disposition: form-data; name="{key}"', value.encode()) for key, value in fields.items()]
    file_headers = (
        f'Content-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: application/octet-stream'
    )
    return form(*parts, (file_headers, content))


def bundle(plates):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as archive:
        for number, content in plates.items():
            archive.writestr(f"Metadata/plate_{number}.gcode", content)
    return raw.getvalue()


class FakeCloud(http.server.ThreadingHTTPServer):
    """The Elegoo API, its storage and its sign-in page on one port."""

    request_queue_size = 64

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeCloudHandler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        threading.Thread(target=self.serve_forever, daemon=True).start()
        self.reset()

    def reset(self):
        self.token, self.refresh_token, self.generation = "access-0", "refresh-0", 0
        self.refreshes, self.stored, self.requests = 0, [], []
        self.storage_status, self.failures = 200, {}
        self.storage_open = threading.Event()
        self.storage_open.set()


class FakeCloudHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, content, status=200, kind="application/json"):
        content = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Set-Cookie", "tracker=1")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        cloud, url = self.server, urlsplit(self.path)
        cloud.requests.append(("GET", self.path, dict(self.headers)))
        if url.path == "/account/slicer-login":
            return self.reply(b"<!doctype html><html><head><title>Elegoo</title></head></html>", kind="text/html")
        if url.path == "/assets/app.js":
            return self.reply(b"let app", kind="text/javascript")
        if self.headers["Authorization"] != f"Bearer {cloud.token}":
            return self.reply({"code": 401, "msg": "expired", "data": None})
        query = {key: value[0] for key, value in parse_qs(url.query).items()}
        action = url.path.removeprefix("/api/v1/device-management-server/")
        if action in cloud.failures:
            return self.reply({"code": cloud.failures[action], "msg": "system busy", "data": None})
        if action == "device/list":
            data = [{"serialNo": "SN1", "deviceName": "Workshop"}, {"serialNo": "SN2", "deviceName": ""}]
        elif action == "device/list/agora-token":
            data = {
                "agoraToken": {
                    "userId": 7,
                    "rtmUserId": "7_slicer",
                    "rtmToken": "rtm",
                    "rtcUserId": 70,
                    "rtcToken": "rtc",
                }
            }
        elif action == "oss/biz-entrypoint":
            cloud.entry = query
            data = {"entrypoint": f"{cloud.url}/bucket/x?sig=1", "accessUrl": f"{cloud.url}/get/x?sig=2"}
        elif action == "local-file/page":
            colors = json.dumps([{"color": "#FF0000", "t": 1, "type": "PLA"}])
            item = {
                "filename": "a.gcode",
                "printTime": 60,
                "layer": 5,
                "size": 9,
                "createTime": 8,
                "totalFilamentUsed": 1.5,
            }
            data = {"total": 21, "list": [{**item, "colorMap": colors}]}
        elif action == "device/event-data/page":
            task = json.dumps({"task_name": "a.gcode", "begin_time": 1, "end_time": 2, "task_status": 3})
            data = {"total": 1, "list": [{"id": 5, "eventValue": task}]}
        else:
            return self.reply({"code": 404, "msg": "unknown", "data": None})
        self.reply({"code": 0, "msg": "", "data": data})

    def do_POST(self):
        cloud = self.server
        cloud.requests.append(("POST", self.path, dict(self.headers)))
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/token/refresh"):
            time.sleep(0.05)
            cloud.refreshes += 1
            if "refresh" in cloud.failures:
                return self.reply({"code": cloud.failures["refresh"], "msg": "system busy", "data": None})
            if body != {"refreshToken": cloud.refresh_token, "clientId": "Slicer"}:
                return self.reply({"code": 400, "msg": "bad token", "data": None})
            cloud.generation += 1
            cloud.token, cloud.refresh_token = f"access-{cloud.generation}", f"refresh-{cloud.generation}"
            return self.reply({"code": 0, "data": {"accessToken": cloud.token, "refreshToken": cloud.refresh_token}})
        self.reply({"code": 0, "data": None})

    def do_PUT(self):
        cloud, digest, content = self.server, hashlib.md5(), b""
        length = int(self.headers["Content-Length"])
        content = self.rfile.read(min(length, 1024))
        cloud.storage_open.wait(20)
        content += self.rfile.read(length - len(content))
        digest.update(content)
        cloud.stored.append((content, dict(self.headers)))
        good = base64.b64encode(digest.digest()).decode() == self.headers["Content-MD5"]
        self.reply(b"", cloud.storage_status if good else 400)


def orca_stub():
    orca = types.ModuleType("orca")
    orca.permissions, orca.capabilities = {}, []
    orca.base = type("base", (), {})
    orca.script = types.SimpleNamespace(ScriptPluginCapabilityBase=type("ScriptPluginCapabilityBase", (), {}))
    orca.ExecutionResult = types.SimpleNamespace(success=lambda message: message)
    orca.request_permissions = orca.permissions.update
    orca.register_capability = orca.capabilities.append
    orca.plugin = lambda cls: setattr(orca, "package", cls) or cls
    return orca


class Audit:
    """Orca's audit rules for a plugin: denies what Orca would ask the user about, and records it."""

    # Orca covers what runs below the frame that raised one of these, as long as only the standard library is between.
    ROOTS = {"Popen._execute_child": "subprocess.Popen", "HTTPConnection.connect": "http.client.connect"}
    PATHS = ("open", "os.listdir", "os.mkdir", "os.remove", "os.rename")

    def __init__(self, plugin_path, data_root, permissions):
        self.plugin_path, self.root = str(plugin_path), os.path.realpath(data_root)
        self.library = os.path.realpath(os.path.dirname(os.__file__))
        self.standard = (os.path.dirname(os.__file__), self.library, "<frozen ")
        self.hosts = {urlsplit(url).hostname for url in permissions["network"]}
        self.processes, self.denied, self.active = permissions["process"], [], True
        sys.addaudithook(self.hook)

    def hook(self, event, args):
        if not self.active or not event.startswith(
            (*self.PATHS, "socket.", "http.", "subprocess.", "shutil.", "tempfile.")
        ):
            return
        frame, codes = sys._getframe(1), []
        while frame:
            codes.append(frame.f_code)
            frame = frame.f_back
        if not any(code.co_filename == self.plugin_path for code in codes):
            return
        for code in codes:
            if event != self.ROOTS.get(code.co_qualname, event):
                return
            if not code.co_filename.startswith(self.standard):
                break
        if event == "subprocess.Popen" and str(args[1]) not in self.processes:
            self.deny(event, str(args[1]))
        if event == "http.client.connect" and args[1] not in self.hosts:
            self.deny(event, args[1])
        if event in self.PATHS:
            for path in args[: 2 if event == "os.rename" else 1]:
                real = "" if isinstance(path, int) else os.path.realpath(path)
                read_library = event == "open" and set(args[1] or "w") <= set("rb") and real.startswith(self.library)
                inside = real.startswith(self.root) or read_library
                if not inside:
                    self.deny(event, path)
        elif event in ("socket.bind", "socket.connect", "socket.getaddrinfo"):
            host = args[0] if event == "socket.getaddrinfo" else args[1][0]
            if host not in self.hosts:
                self.deny(event, host)
        elif event.startswith(("shutil.", "tempfile.")):
            self.deny(event, args)

    def deny(self, event, target):
        self.denied.append((event, target))
        raise PermissionError(f"audited operation {event} without permission")


class Events:
    def __init__(self, port):
        self.connection = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        self.connection.request("GET", "/ui/events")
        self.answer = self.connection.getresponse()

    def read(self):
        """The next event: (name, data), or None at the end of the stream."""
        lines = []
        while line := self.answer.readline().decode().rstrip("\n"):
            lines.append(line.split(": ", 1)[1])
        return (lines[0], json.loads(lines[1])) if lines else None

    def until(self, test):
        while True:
            name, state = self.read()
            if name == "state" and test(state):
                return state

    def close(self):
        self.connection.close()
        self.answer.close()


class PluginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(os.path.realpath(tempfile.mkdtemp(prefix="cc2test")))
        cls.addClassCleanup(shutil.rmtree, cls.folder)
        cls.cloud = FakeCloud()
        cls.addClassCleanup(cls.cloud.server_close)
        cls.addClassCleanup(cls.cloud.shutdown)
        with http.server.HTTPServer(("127.0.0.1", 0), None) as probe:
            cls.port = probe.server_port
        os.environ.update(CC2_PORT=str(cls.port), CC2_API=cls.cloud.url, CC2_LOGIN=cls.cloud.url)
        cls.path = cls.folder / "orca_plugins" / "cc2" / "cc2_device.py"
        cls.path.parent.mkdir(parents=True)
        cls.path.write_text(build.build(PAGE), encoding="utf-8")
        cls.keychain = ""
        if sys.platform == "darwin":
            cls.keychain = str(cls.folder / "test.keychain")
            subprocess.run(["security", "create-keychain", "-p", "x", cls.keychain], check=True)
            cls.addClassCleanup(subprocess.run, ["security", "delete-keychain", cls.keychain])
        cls.load()
        cls.audit = Audit(cls.path, cls.folder, cls.orca.permissions)
        cls.addClassCleanup(setattr, cls.audit, "active", False)

    @classmethod
    def load(cls):
        cls.orca = sys.modules["orca"] = orca_stub()
        spec = importlib.util.spec_from_file_location("cc2_device", cls.path)
        cls.plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.plugin)
        cls.plugin.KEYCHAIN = cls.keychain
        cls.orca.package().register_capabilities()
        return cls.orca.capabilities[0]()

    def setUp(self):
        self.cloud.reset()
        self.logged = io.StringIO()
        redirect = contextlib.redirect_stderr(self.logged)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        self.capability = self.load()
        self.capability.on_load()
        self.addCleanup(self.capability.on_unload)
        self.device = self.capability.service.device
        self.addCleanup(self.device.set_session, None)

    def tearDown(self):
        self.cloud.storage_open.set()
        self.assertEqual(self.audit.denied, [])
        self.assertNotRegex(self.logged.getvalue(), r"access-|refresh-")

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        self.addCleanup(connection.close)
        if isinstance(body, dict):
            body = json.dumps(body)
        connection.request(method, path, body, headers or {})
        answer = connection.getresponse()
        return answer.status, answer.headers, answer.read()

    def send(self, body, boundary=BOUNDARY):
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        status, _, content = self.request("POST", "/api/files/local", body, headers)
        return status, content.decode()

    def events(self):
        events = Events(self.port)
        self.addCleanup(events.close)
        return events

    def sign_in(self):
        info = {"accessToken": self.cloud.token, "refreshToken": self.cloud.refresh_token, "nickname": "Ada"}
        headers = {"Origin": f"http://127.0.0.1:{self.port}"}
        self.assertEqual(self.request("POST", "/signin/session", info, headers)[0], 200)

    def wait_job(self, phase):
        return self.events().until(lambda state: state["job"] and state["job"]["phase"] == phase)["job"]

    # Page, permissions, access

    def test_page_and_version(self):
        self.assertEqual(self.request("GET", "/")[2].decode(), PAGE)
        version = json.loads(self.request("GET", "/api/version")[2])
        self.assertTrue(version["api"] and version["text"].startswith("OctoPrint"))
        self.assertIn(f"127.0.0.1:{self.port}", self.capability.execute())

    def test_shipped_permissions(self):
        self.assertEqual(self.orca.permissions["threading"], True)
        source = (HERE / "plugin.py").read_text()
        for host in ("https://matrix.elegoo.com", "https://account.elegoo.com", "https://iot.elegoo.com"):
            self.assertIn(f'"{host}"', source)

    def test_host_and_origin(self):
        good = f"localhost:{self.port}"
        own = f"http://127.0.0.1:{self.port}"
        paths = [
            "/",
            "/api/version",
            "/ui/events",
            "/ui/link",
            "/ui/files",
            "/signin",
            "/signin/shim.js",
            "/assets/app.js",
        ]
        bad = [
            {"Host": "evil.example"},
            {"Host": f"evil.example:{self.port}"},
            {"Host": "127.0.0.1"},
            {"Host": f"127.0.0.1:{self.port + 1}"},
            {"Origin": "https://evil.example"},
            {"Origin": "null"},
            {"Origin": f"https://127.0.0.1:{self.port}"},
            {"Origin": f"{own}.evil.example"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site"},
        ]
        for headers in bad:
            for path in paths:
                self.assertEqual(self.request("GET", path, headers=headers)[0], 403, (path, headers))
            for path in ("/api/files/local", "/ui/prefs", "/ui/signout", "/ui/job/drop", "/signin/session"):
                self.assertEqual(self.request("POST", path, {}, headers)[0], 403, (path, headers))
        # A target that would extend the host name of Elegoo's page.
        self.assertEqual(self.request("GET", "a.evil.example:/account/x")[0], 400)
        self.assertEqual(self.request("GET", "/", headers={"Host": good, "Origin": f"http://{good}"})[0], 200)
        _, headers, _ = self.request("GET", "/", headers={"Origin": own, "Sec-Fetch-Site": "same-origin"})
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    # Upload parsing

    def parse(self, body, piece):
        class Trickle(io.BytesIO):
            def read(self, size):
                return super().read(min(size, piece))

        output = types.SimpleNamespace(data=bytearray())
        output.write = output.data.extend
        fields, name = self.plugin.read_form(self.plugin.Body(Trickle(body), len(body)), BOUNDARY.encode(), output)
        return fields, name, bytes(output.data)

    def test_multipart_split_anywhere(self):
        near = b"\r\n--" + BOUNDARY[:-1].encode()
        contents = [b"", b"\r\n", b"\r\n--", near, near * 3 + b"\r", b"--" + BOUNDARY.encode(), bytes(range(256)) * 3]
        for content in contents:
            body = upload_form(content, plateindex="2")
            for piece in (*range(1, 80), len(body)):
                fields, name, data = self.parse(body, piece)
                self.assertEqual((name, data), ("part.gcode", content), piece)
                self.assertEqual(fields, {"print": "true", "path": "", "plateindex": "2"})

    def test_multipart_variants(self):
        headers = 'content-disposition:form-data; name="file"; filename="a\\"b%22 \\\\ \u00e9;.gcode"'
        body = b"preamble\r\n" + form((headers, b"x"), end="--") + b"\r\nepilogue"
        self.assertEqual(self.parse(body, 7), ({}, 'a"b" \\ \u00e9;.gcode', b"x"))
        for cut in range(len(upload_form(b"abc")) - 4):
            with self.assertRaises(self.plugin.Refused):
                self.parse(upload_form(b"abc")[:cut], 5)

    def test_refused_uploads(self):
        self.assertEqual(self.send(upload_form(GCODE)), (401, "Sign in to your Elegoo account in the Device tab first"))
        self.sign_in()
        cases = {
            400: [
                upload_form(b""),
                upload_form(GCODE, "part.stl"),
                upload_form(b"not a zip", "a.gcode.3mf"),
                upload_form(bundle({}), "a.gcode.3mf"),
                upload_form(bundle({1: GCODE}), "a.gcode.3mf", plateindex="2"),
                upload_form(GCODE)[:-60],
                form(('Content-Disposition: form-data; name="print"', b"true")),
                b"",
            ]
        }
        for body in cases[400]:
            status, text = self.send(body)
            self.assertEqual(status, 400, text)
            self.assertNotIn("{", text)
        self.plugin.MAX_FILE = 1000
        for body in (upload_form(b"x" * 300000), upload_form(bundle({1: b"x" * 300000}), "a.gcode.3mf")):
            self.assertEqual(self.send(body)[0], 413)
        self.assertEqual(self.request("POST", "/api/files/local", b"x", {"Content-Type": "text/plain"})[0], 400)
        self.assertEqual(list(self.device.uploads.iterdir()), [])
        self.assertIsNone(self.device.job)

    # Jobs

    def test_large_binary_upload(self):
        self.sign_in()
        content = random.Random(1).randbytes(30 << 20)
        self.assertEqual(self.send(upload_form(content))[0], 201)
        job = self.wait_job("ready")
        md5 = hashlib.md5(content)
        self.assertEqual((job["size"], job["md5"], job["print"]), (len(content), md5.hexdigest(), True))
        stored, headers = self.cloud.stored[0]
        self.assertTrue(stored == content)
        self.assertEqual(headers["Content-MD5"], base64.b64encode(md5.digest()).decode())
        self.assertNotIn("Authorization", headers)
        self.assertEqual(self.cloud.entry["fileMd5"], headers["Content-MD5"])
        self.assertEqual(list(self.device.uploads.iterdir()), [])

    def curl(self, path, name, *fields):
        command = ["curl", "-sS", "-H", "Expect:", "-H", "X-Api-Key: ", "-F", "print=true", "-F", "path="]
        for field in fields:
            command += ["-F", field]
        command += ["-F", f"file=@{path};filename={name};type=application/octet-stream", "-w", "\n%{http_code}"]
        answer = subprocess.run(
            [*command, f"http://127.0.0.1:{self.port}/api/files/local"], capture_output=True, text=True
        )
        body, status = answer.stdout.rsplit("\n", 1)
        self.assertEqual(status, "201", body)
        return json.loads(body)["files"]["local"]["name"]

    def test_curl_with_slicer_files(self):
        self.sign_in()
        one = [{"index": 0, "type": "PLA", "color": "#C8102E", "grams": 47.66}]
        two = [
            {"index": 0, "type": "PLA", "color": "#FFFFFF", "grams": 32.07},
            {"index": 1, "type": "PLA", "color": "#6B4226", "grams": 14.21},
        ]
        for path, filaments, seconds, layers in ((ONE_COLOR, one, 9002, 489), (TWO_COLORS, two, 9575, 160)):
            self.assertEqual(self.curl(path, "My part.gcode.3mf", "plateindex=1"), "My part.gcode")
            job = self.wait_job("ready")
            with zipfile.ZipFile(path) as archive:
                content = archive.read("Metadata/plate_1.gcode")
                self.assertEqual(job["md5"], archive.read("Metadata/plate_1.gcode.md5").decode().lower())
            self.assertTrue(self.cloud.stored[-1][0] == content)
            self.assertEqual((job["filaments"], job["seconds"], job["layers"]), (filaments, seconds, layers))
            self.assertEqual(job["plate"], "Textured PEI Plate")
            self.request("POST", "/ui/job/done", {"id": job["id"]})

    def test_plate_choice_and_facts(self):
        self.sign_in()
        content = bundle({2: GCODE, 10: GCODE + b"; ten\n"})
        for fields, stored in (({"plateindex": "10"}, GCODE + b"; ten\n"), ({}, GCODE)):
            self.assertEqual(self.send(upload_form(content, "../x/a.gcode.3mf", print="false", **fields))[0], 201)
            job = self.wait_job("ready")
            self.assertEqual(self.cloud.stored[-1][0], stored)
            self.assertEqual((job["name"], job["print"]), ("a.gcode", False))
            self.assertEqual(
                job["filaments"],
                [
                    {"index": 0, "type": "PLA", "color": "#112233", "grams": 1.5},
                    {"index": 2, "type": "TPU", "color": "#778899", "grams": 2.25},
                ],
            )
            self.assertEqual((job["seconds"], job["layers"], job["plate"]), (93784, 12, "Cool Plate"))

    def test_long_comment_lines_are_read_quickly(self):
        path = self.folder / "long.gcode"
        for filler in (b"x" + b" " * 500_000 + b"y", b"1" * 500_000):
            path.write_bytes(b"; estimated printing time (normal mode) = " + filler + b"\n; filament_type = PLA")
            start = time.monotonic()
            self.plugin.read_gcode_facts(path)
            self.assertLess(time.monotonic() - start, 1)

    def test_held_job_and_its_printer(self):
        self.sign_in()
        self.request("GET", "/ui/link")
        self.request("POST", "/ui/prefs", {"sn": "SN2"})
        self.addCleanup(self.device.prefs_path.unlink, missing_ok=True)
        self.send(upload_form(GCODE))
        job = self.wait_job("ready")
        self.assertEqual((job["sn"], job["held"]), ("SN2", False))
        self.assertEqual(self.request("POST", "/ui/job/hold", {"id": "another"})[0], 200)
        self.assertFalse(self.device.job["held"])
        self.assertEqual(self.request("POST", "/ui/job/hold", {"id": job["id"]})[0], 200)
        self.assertTrue(self.events().read()[1]["job"]["held"])

    def test_job_lifecycle(self):
        self.sign_in()
        events = self.events()
        self.cloud.storage_open.clear()
        self.assertEqual(self.send(upload_form(bytes(20 << 20)))[0], 201)
        job = events.until(lambda state: state["job"])["job"]
        self.assertEqual((job["phase"], job["url"]), ("uploading", ""))
        self.assertEqual(self.send(upload_form(GCODE))[0], 409)
        self.cloud.storage_open.set()
        progress = [job["progress"]]
        while job["phase"] == "uploading":
            job = events.until(lambda state: True)["job"]
            progress.append(job["progress"])
        self.assertEqual(progress, sorted(progress))
        self.assertTrue(any(0 < value < 1 for value in progress))
        self.assertEqual((job["phase"], job["progress"], job["url"]), ("ready", 1, f"{self.cloud.url}/get/x?sig=2"))
        self.assertAlmostEqual(job["received"], time.time(), delta=20)
        self.assertEqual(self.request("POST", "/ui/job/done", {"id": "another"})[0], 409)
        self.assertIsNotNone(self.device.job)
        self.assertEqual(self.request("POST", "/ui/job/done", {"id": job["id"]})[0], 200)
        self.assertEqual(self.request("POST", "/ui/job/done", {"id": job["id"]})[0], 409)
        events.until(lambda state: state["job"] is None)

    def test_failed_upload_then_retry(self):
        self.sign_in()
        self.cloud.storage_status = 403
        self.assertEqual(self.send(upload_form(GCODE))[0], 201)
        job = self.wait_job("failed")
        self.assertIn("HTTP 403", job["error"])
        self.cloud.storage_status = 200
        self.assertEqual(self.send(upload_form(GCODE))[0], 201)
        self.assertNotEqual(self.wait_job("ready")["id"], job["id"])

    def test_dropped_job_stops_its_upload(self):
        self.sign_in()
        self.cloud.storage_open.clear()
        self.send(upload_form(bytes(40 << 20)))
        dropped = self.device.job["id"]
        self.request("POST", "/ui/job/drop", {"id": dropped})
        self.cloud.storage_open.set()
        self.assertEqual(self.send(upload_form(GCODE))[0], 201)
        self.assertNotEqual(self.wait_job("ready")["id"], dropped)
        deadline = time.monotonic() + 10
        while list(self.device.uploads.iterdir()) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(list(self.device.uploads.iterdir()), [])
        self.assertNotIn(40 << 20, [len(content) for content, _ in self.cloud.stored])

    # Page stream and account

    def test_newer_page_takes_over(self):
        first = self.events()
        self.assertEqual(first.read()[0], "state")
        second = self.events()
        self.assertEqual(second.read()[0], "state")
        while (event := first.read())[0] == "state":
            pass
        self.assertEqual(event, ("replaced", {}))
        self.assertIsNone(first.read())
        self.request("POST", "/ui/prefs", {"plate": "B"})
        self.assertEqual(second.until(lambda state: state["prefs"]["plate"] == "B")["prefs"]["camera"], True)

    def test_account_and_lists(self):
        events = self.events()
        self.assertFalse(events.read()[1]["account"]["signedIn"])
        self.assertEqual(self.request("GET", "/ui/link")[0], 401)
        self.sign_in()
        self.cloud.failures["device/list"] = 500
        self.assertEqual(self.request("GET", "/ui/link")[0], 502)
        self.cloud.failures.clear()
        self.assertEqual(self.request("GET", "/ui/link")[0], 200)
        state = events.until(lambda state: state["printers"])
        self.assertEqual(state["account"], {"signedIn": True, "name": "Ada"})
        self.assertEqual(state["printers"], [{"sn": "SN1", "name": "Workshop"}, {"sn": "SN2", "name": "SN2"}])
        self.assertEqual(state["sn"], "SN1")
        self.assertEqual(
            json.loads(self.request("GET", "/ui/link")[2]),
            {
                "appId": self.plugin.AGORA_APP_ID, "userId": "7", "sn": "SN1", "name": "Workshop",
                "rtmUserId": "7_slicer", "rtmToken": "rtm", "rtcUserId": 70, "rtcToken": "rtc",
            },
        )  # fmt: skip
        files = json.loads(self.request("GET", "/ui/files?page=1")[2])
        self.assertEqual(files["items"][0]["filaments"], [{"index": 1, "type": "PLA", "color": "#FF0000"}])
        self.assertTrue(files["more"])
        self.assertFalse(json.loads(self.request("GET", "/ui/files?page=2")[2])["more"])
        history = json.loads(self.request("GET", "/ui/history")[2])
        self.assertEqual(history["items"], [{"name": "a.gcode", "begin": 1, "end": 2}])
        self.assertEqual(self.request("GET", "/ui/files?page=0")[0], 400)
        self.assertEqual(self.request("POST", "/ui/signout", {})[0], 200)
        state = events.until(lambda state: not state["account"]["signedIn"])
        self.assertEqual((state["printers"], state["sn"]), ([], ""))
        self.assertTrue(any(path.endswith("/logout") for _, path, _ in self.cloud.requests))

    @unittest.skipUnless(sys.platform == "darwin", "macOS keychain")
    def test_a_storage_failure_is_reported(self):
        self.sign_in()
        run_security = self.plugin.run_security
        self.addCleanup(setattr, self.plugin, "run_security", run_security)
        self.plugin.run_security = lambda command, *values: (
            b"" if command == "delete-generic-password" else run_security(command, *values)
        )
        status, _, text = self.request("POST", "/ui/signout", {})
        self.assertEqual((status, b"could not be deleted" in text), (500, True))
        self.assertFalse(self.events().read()[1]["account"]["signedIn"])
        self.plugin.run_security = lambda *_: b""
        self.assertFalse(self.device.set_session({"accessToken": "a", "refreshToken": "r", "name": ""}))
        self.plugin.run_security = run_security
        self.assertTrue(self.device.set_session(None))

    def test_prefs(self):
        for bad in ({"plate": "C"}, {"level": 1}, {"other": True}, {"sn": "SN9"}):
            self.assertEqual(self.request("POST", "/ui/prefs", bad)[0], 400)
        self.assertEqual(self.request("POST", "/ui/prefs", "[]")[0], 400)
        self.assertEqual(self.request("POST", "/ui/prefs", {"level": True})[0], 200)
        self.capability.on_unload()
        self.capability = self.load()
        self.capability.on_load()
        self.addCleanup(self.capability.on_unload)
        self.assertTrue(self.events().read()[1]["prefs"]["level"])
        self.request("POST", "/ui/prefs", {"level": False})

    def test_expired_session_is_refreshed_once(self):
        self.sign_in()
        self.cloud.token = "access-other"
        results = []
        threads = [
            threading.Thread(target=lambda: results.append(self.request("GET", "/ui/files")[0])) for _ in range(8)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual((results, self.cloud.refreshes), ([200] * 8, 1))
        # The new tokens are the ones stored.
        self.assertEqual(self.plugin.load_session(self.device.session_path)["refreshToken"], "refresh-1")

    def test_busy_cloud_keeps_the_session(self):
        self.sign_in()
        self.cloud.token = "access-other"
        for code in (429, 500, 999):
            self.cloud.failures["refresh"] = code
            status, _, text = self.request("GET", "/ui/link")
            self.assertEqual((status, b"system busy" in text), (502, True))
        self.cloud.failures.clear()
        self.assertEqual(self.request("GET", "/ui/link")[0], 200)

    def test_dead_session_signs_out_and_drops_the_job(self):
        self.sign_in()
        self.send(upload_form(GCODE))
        self.wait_job("ready")
        self.cloud.token = self.cloud.refresh_token = "gone"
        self.assertEqual(self.request("GET", "/ui/link")[0], 401)
        state = self.events().read()[1]
        self.assertEqual((state["account"]["signedIn"], state["job"]), (False, None))
        self.assertIsNone(self.plugin.load_session(self.device.session_path))

    def test_session_survives_a_restart_and_large_tokens(self):
        self.sign_in()
        session = {"accessToken": "access-0", "refreshToken": "r" * 6000, "name": "\u00c9 \"'\\"}
        self.device.set_session(session)
        self.device.set_session({**session, "refreshToken": "refresh-0"})
        self.capability.on_unload()
        self.capability = self.load()
        self.capability.on_load()
        self.addCleanup(self.capability.on_unload)
        self.assertEqual(self.events().read()[1]["account"]["name"], session["name"])
        self.assertEqual(self.request("GET", "/ui/link")[0], 200)
        self.device = self.capability.service.device
        self.device.set_session(session)
        self.assertEqual(self.plugin.load_session(self.device.session_path), session)

    def test_tokens_stay_inside(self):
        events = self.events()
        self.sign_in()
        self.send(upload_form(GCODE))
        self.wait_job("ready")
        self.cloud.token = "access-other"
        self.request("GET", "/ui/files")
        texts = [
            self.request("GET", path)[2].decode()
            for path in ("/", "/ui/files", "/ui/history", "/ui/link", "/signin/done")
        ]
        with contextlib.suppress(TypeError):
            while True:
                name, state = events.read()
                texts.append(json.dumps(state))
        self.assertGreater(len(texts), 6)
        for text in texts:
            self.assertNotRegex(text, r"access-\w|refresh-\w")
        for file in (self.folder / "plugin_data").rglob("*"):
            if file.is_file() and sys.platform == "darwin":
                self.assertNotRegex(file.read_bytes().decode("latin-1"), r"access-\w|refresh-\w")

    # Sign-in page

    def test_signin_pass_through(self):
        status, headers, _ = self.request("GET", "/signin?theme=dark")
        self.assertEqual(status, 302)
        self.assertRegex(headers["Location"], r"^/account/slicer-login\?region=global&theme=dark&deviceId=\w+$")
        cookie = {"Cookie": "other=1", "User-Agent": "Browser/1"}
        status, page_headers, page = self.request("GET", headers["Location"], headers=cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'<head><script src="/signin/shim.js"></script><title>', page)
        self.assertIn("script-src 'self'", page_headers["Content-Security-Policy"])
        self.assertNotIn("Set-Cookie", page_headers)
        self.assertEqual(self.request("GET", "/assets/app.js", headers=cookie)[2], b"let app")
        sent = self.cloud.requests[-1][2]
        self.assertEqual((sent["User-Agent"], sent.get("Cookie")), ("Browser/1", None))
        self.assertIn(b"HandleStudio", self.request("GET", "/signin/shim.js")[2])

    def test_unusable_session_is_refused(self):
        for bad in ({}, {"accessToken": 1, "refreshToken": "x"}, {"accessToken": "a\r\nb", "refreshToken": "x"}):
            self.assertEqual(self.request("POST", "/signin/session", bad)[0], 400)
        self.assertIsNone(self.device.session)

    # Life of the server

    def test_unload_closes_the_page_stream_and_the_port(self):
        events = self.events()
        events.read()
        self.capability.on_unload()
        self.assertIsNone(events.read())
        with self.assertRaises(ConnectionRefusedError):
            self.request("GET", "/")

    def test_port_freed_by_a_closing_orca(self):
        self.capability.on_unload()
        closing = http.server.HTTPServer(("127.0.0.1", self.port), None)
        timer = threading.Timer(1, closing.server_close)
        timer.start()
        self.addCleanup(timer.join)
        capability = self.load()
        self.addCleanup(capability.on_unload)
        capability.on_load()
        self.assertEqual(self.request("GET", "/api/version")[0], 200)

    def test_port_taken(self):
        self.capability.on_unload()
        with http.server.HTTPServer(("127.0.0.1", self.port), None):
            capability = self.load()
            self.plugin.PORT_WAIT = 0
            with self.assertRaisesRegex(RuntimeError, f"Port {self.port} is already used"):
                capability.on_load()
            capability.on_unload()

    def test_blocked_connection_is_explained(self):
        self.sign_in()
        url = "https://storage.example/x"
        original = http.client.HTTPSConnection.connect

        def deny(_):
            raise PermissionError("audit")

        http.client.HTTPSConnection.connect = deny
        self.addCleanup(setattr, http.client.HTTPSConnection, "connect", original)
        with self.assertRaisesRegex(self.plugin.Refused, "OrcaSlicer blocked the connection to storage.example"):
            self.plugin.fetch("GET", url, {})


class BuildTest(unittest.TestCase):
    def test_same_code_and_metadata_first(self):
        built = build.build(PAGE)
        self.assertRegex(built, re.compile(r"\A# /// script\n# requires-python.*?^# ///$", re.S | re.M))
        compile(built, "built", "exec")
        self.assertTrue(built.isascii())


if __name__ == "__main__":
    unittest.main()
