// The built plugin and its page together: fake Elegoo cloud, fake Agora SDK, simulated printer, uploads sent by curl like Orca.
// Run build.py first. PLAYWRIGHT=<dir holding node_modules/playwright> [SHOTS=<dir>] node test_e2e.mjs [chromium|webkit]
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { fakePrinter, run, view } from "./test_page.mjs";

const HERE = fileURLToPath(new URL(".", import.meta.url));
const BUNDLE = join(HERE, "fixtures/one-color.gcode.3mf");
const work = mkdtempSync(join(tmpdir(), "cc2e2e"));
const GCODE = join(work, "plate.gcode");
writeFileSync(GCODE, execFileSync("unzip", ["-p", BUNDLE, "Metadata/plate_1.gcode"], { maxBuffer: 1 << 28 }));

// Loads the built file as Orca does, then evaluates one expression per input line.
const HOST = `
import http.server, importlib.util, json, os, shutil, sys, tempfile
from pathlib import Path
import test_plugin
cloud = test_plugin.FakeCloud()
with http.server.HTTPServer(("127.0.0.1", 0), None) as probe:
    port = probe.server_port
folder = Path(os.path.realpath(tempfile.mkdtemp(prefix="cc2e2e")))
os.environ.update(CC2_PORT=str(port), CC2_API=cloud.url, CC2_LOGIN=cloud.url)
path = folder / "orca_plugins" / "cc2" / "cc2_device.py"
path.parent.mkdir(parents=True)
shutil.copy(Path("dist") / path.name, path)
orca = sys.modules["orca"] = test_plugin.orca_stub()
spec = importlib.util.spec_from_file_location("cc2_device", path)
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)
# The user's keychain stays out of the tests; test_plugin.py covers the storage with its own.
plugin.load_session = lambda path: None
plugin.save_session = plugin.delete_session = lambda *_: None
orca.package().register_capabilities()
capability = orca.capabilities[0]()
capability.on_load()
device = capability.service.device
print(port, flush=True)
for line in sys.stdin:
    print(json.dumps(eval(line)), flush=True)
capability.on_unload()
shutil.rmtree(folder)
`;

async function start(browser, setup = () => {}) {
  const host = spawn("python3.12", ["-B", "-c", HOST], { cwd: HERE, stdio: ["pipe", "pipe", "inherit"] });
  const lines = createInterface({ input: host.stdout })[Symbol.asyncIterator]();
  const port = (await lines.next()).value;
  const python = async expression => { host.stdin.write(`${expression}\n`); return JSON.parse((await lines.next()).value); };
  const printer = fakePrinter();
  setup(printer);
  const t = await view(browser, `http://127.0.0.1:${port}/`, printer);
  const signIn = async () => {
    const opened = t.page.waitForEvent("popup");
    await t.page.getByRole("button", { name: "Sign in to Elegoo" }).click();
    const popup = t.watch(await opened);
    await popup.waitForFunction(() => window.wx);
    const session = { accessToken: await python("cloud.token"), refreshToken: await python("cloud.refresh_token"), nickname: "Ada" };
    // Elegoo's own page defines HandleStudio and keeps the session in web storage.
    await popup.evaluate(params => { window.HandleStudio = () => {}; localStorage.setItem("elegoo", params.accessToken); wx.postMessage(JSON.stringify({ id: "1", method: "report.userInfo", type: "request", params })); }, session);
    await popup.getByText("You can close this tab").waitFor();
    assert.equal(await popup.evaluate(() => localStorage.getItem("elegoo")), null);
    await popup.close();
  };
  await python('device.set_prefs({"plate": "A"})');
  await signIn();
  await t.see(printer.online ? "Ready to print" : "The printer is offline.");
  const upload = (print, name = "Little tree.gcode") => new Promise((done, fail) => {
    const bundle = name.endsWith(".3mf");
    const curl = spawn("curl", ["-sS", "-H", "Expect:", "-H", "X-Api-Key: ", "-F", `print=${print}`, "-F", "path=", ...bundle ? ["-F", "plateindex=1"] : [],
      "-F", `file=@${bundle ? BUNDLE : GCODE};filename=${name};type=application/octet-stream`, "-w", "\n%{http_code}", `http://127.0.0.1:${port}/api/files/local`]);
    let text = "";
    curl.stdout.on("data", data => { text += data; });
    curl.on("error", fail).on("close", () => done(text));
  });
  return { ...t, printer, python, signIn, upload, shot: async (page, name) => process.env.SHOTS && page.screenshot({ path: join(process.env.SHOTS, `e2e-${name}-${browser.browserType().name()}.png`) }),
    close: async () => { await t.context.close(); host.stdin.end(); await new Promise(done => host.on("close", done)); } };
}

const sentSlots = printer => printer.sent(1020).map(({ params }) => [params.filename, params.config.slot_map]);
const until = async test => { for (let i = 0; !await test(); i++) { assert.ok(i < 400, `never true: ${test}`); await new Promise(done => setTimeout(done, 20)); } };

const failed = await run({
  async "print=true: uploads, downloads and starts once in the red slot"(browser) {
    const t = await start(browser);
    await t.page.evaluate(() => {
      window.shown = [];
      new MutationObserver(() => { const percent = /Uploading.*?(\d+) %/.exec(document.getElementById("job-note").textContent); if (percent) shown.push(+percent[1]); })
        .observe(document.getElementById("job-note"), { childList: true });
    });
    await t.python("cloud.storage_open.clear()");
    assert.match(await t.upload(true, "Little tree.gcode.3mf"), /"done": true.*"Little tree\.gcode".*\n201$/s);
    await t.see(/Uploading to the Elegoo cloud, [1-9]\d* %/);
    await t.shot(t.page, "uploading");
    assert.match(await t.upload(true), /still being sent.*\n409$/s);
    assert.equal(t.printer.sent(1057).length, 0);
    await t.python("cloud.storage_open.set()");
    await t.see("Heating the bed");
    await t.shot(t.page, "started");
    const shown = await t.page.evaluate(() => shown);
    assert.deepEqual(shown, shown.toSorted((a, b) => a - b));
    const [url, md5] = await t.python('[cloud.url + "/get/x?sig=2", test_plugin.hashlib.md5(cloud.stored[-1][0]).hexdigest()]');
    assert.equal(md5, execFileSync("unzip", ["-p", BUNDLE, "Metadata/plate_1.gcode.md5"], { encoding: "utf8" }).toLowerCase());
    assert.deepEqual(t.printer.sent(1057).map(command => command.params), [{ filename: "Little tree.gcode", url, md5, taskID: "SN1" }]);
    assert.deepEqual(sentSlots(t.printer), [["Little tree.gcode", [{ t: 0, canvas_id: 0, tray_id: 1 }]]]);
    await t.page.reload();
    await t.see("Heating the bed");
    assert.equal(t.printer.sent(1020).length, 1);
    assert.equal(await t.python("device.job"), null);
    return t;
  },
  async "print=false: the file goes to the printer and nothing starts"(browser) {
    const t = await start(browser);
    assert.match(await t.upload(false), /\n201$/);
    await t.see("Little tree.gcode is on the printer.");
    assert.equal(t.printer.sent(1057).length, 1);
    assert.equal(t.printer.sent(1020).length, 0);
    assert.equal(await t.python("device.job"), null);
    return t;
  },
  async "a wrong color stops at the start sheet, then the user chooses"(browser) {
    const t = await start(browser, printer => { printer.canvas.canvas_list[0].tray_list[1].filament_color = "#1FA84A"; });
    assert.match(await t.upload(true), /\n201$/);
    await t.page.getByRole("dialog").waitFor();
    await t.see("Not started yet. No slot has the color of the PLA filament.");
    await t.shot(t.page, "wrong-color");
    assert.equal(t.printer.sent(1020).length, 0);
    await t.page.getByRole("radio", { name: "Slot 4, PLA Matte" }).check({ force: true });
    await t.page.getByRole("button", { name: "Start print" }).click();
    await t.see("Heating the bed");
    assert.deepEqual(sentSlots(t.printer), [["Little tree.gcode", [{ t: 0, canvas_id: 0, tray_id: 3 }]]]);
    return t;
  },
  async "signing out leaves the printer and forgets the waiting job"(browser) {
    const t = await start(browser, printer => { printer.online = false; });
    await t.upload(true);
    await t.see("Waiting for the printer");
    await until(() => t.python('device.job["phase"] == "ready"'));
    await t.page.getByRole("button", { name: "Sign out" }).click();
    await t.see("Sign in to reach your printer");
    assert.deepEqual(await t.page.evaluate(() => Object.keys(fakeRtm.on)), []);
    assert.deepEqual(await t.python("[device.job, device.session]"), [null, null]);
    await until(() => t.python('any(path.endswith("/logout") for _, path, _ in cloud.requests)'));
    assert.match(await t.upload(true), /^Sign in to your Elegoo account.*\n401$/s);
    t.printer.online = true;
    await t.signIn();
    await t.see("Ready to print");
    assert.equal(t.printer.sent(1057).length + t.printer.sent(1020).length, 0);
    return t;
  },
  async "a refused sign-in leaves no token in the browser"(browser) {
    const t = await start(browser);
    const page = t.watch(await t.context.newPage());
    await page.goto(new URL("/signin", t.url).href);
    await page.evaluate(() => {
      window.HandleStudio = answer => { window.answered = answer; };
      localStorage.setItem("elegoo", "secret");
      wx.postMessage(JSON.stringify({ id: "1", method: "report.userInfo", type: "request", params: {} }));
    });
    await page.getByText("Elegoo's page sent no usable session").waitFor();
    assert.equal(await page.evaluate(() => answered.code), 1);
    await page.goto(new URL("/signin/done", t.url).href);
    assert.equal(await page.evaluate(() => localStorage.getItem("elegoo")), null);
    assert.match(t.errors.splice(0).join(), /400/);
    return t;
  },
  async "a second page takes over during the download, and the print starts once"(browser) {
    const t = await start(browser);
    t.printer.quiet.add(1057);
    await t.upload(true);
    await until(() => t.printer.sent(1057).length === 1);
    t.printer.quiet.clear();
    const second = t.watch(await t.context.newPage());
    await second.goto(t.page.url());
    await t.see("controlled from another window");
    assert.equal(await t.page.getByRole("button", { name: "Dismiss" }).count(), 0);
    await second.getByText("Heating the bed").first().waitFor();
    await t.shot(t.page, "replaced");
    await t.page.getByRole("button", { name: "Use here" }).click();
    await t.see("Heating the bed");
    await second.getByText("controlled from another window").waitFor();
    assert.equal(t.printer.sent(1057).length, 2);
    assert.equal(t.printer.sent(1020).length, 1);
    return t;
  },
});
rmSync(work, { recursive: true });
process.exit(failed ? 1 : 0);
