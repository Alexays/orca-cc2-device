// Tests page.html against a fake plugin, a fake Agora SDK and a simulated printer. No network, no real printer.
// PLAYWRIGHT=<dir holding node_modules/playwright> [SHOTS=<dir>] node test_page.mjs [chromium|webkit]
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { availableParallelism } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

export const playwright = createRequire(join(process.env.PLAYWRIGHT ?? process.cwd(), "x.js"))("playwright");
const HTML = readFileSync(new URL("page.html", import.meta.url));
const LINK = { appId: "app", userId: "7", sn: "SN1", name: "Workshop", rtmUserId: "rtm7", rtmToken: "t", rtcUserId: "9", rtcToken: "t" };
const COLORS = [["PLA", "#F2F2EE"], ["PLA", "#D8452E"], ["PETG", "#2C5FA8"], ["PLA", "#26282B"]];

function fakePlugin() {
  const streams = new Set(), posts = [];
  const state = {
    account: { signedIn: true, name: "Tester" }, printers: [{ sn: "SN1", name: "Workshop" }], sn: "SN1",
    prefs: { plate: "A", level: false, timelapse: false, camera: true }, job: null,
  };
  const emit = () => streams.forEach(stream => stream.write(`event: state\ndata: ${JSON.stringify(state)}\n\n`));
  const files = [
    { name: "vase_ribbed.gcode", seconds: 13320, layers: 612, grams: 61.4, filaments: [{ index: 0, color: "#D8452E", type: "PLA" }] },
    { name: "cable-stand.gcode", seconds: 5400, layers: 180, grams: 34, filaments: [{ index: 0, color: "#FFFFFF", type: "PLA" }, { index: 1, color: "#26282B", type: "PLA" }] },
    { name: "drawer_front_with_a_really_long_name_that_does_not_fit_on_one_line_of_the_list_v12_final.gcode", seconds: 2400, layers: 90, grams: 12, filaments: [{ index: 0, color: "#2C5FA8", type: "PETG" }] },
  ];
  const server = createServer(async (request, response) => {
    const url = new URL(request.url, "http://x"), json = (value, code = 200) => {
      response.writeHead(code, { "Content-Type": "application/json" }).end(JSON.stringify(value));
    };
    if (url.pathname === "/") return response.writeHead(200, { "Content-Type": "text/html; charset=utf-8" }).end(HTML);
    if (url.pathname === "/ui/events") {
      response.writeHead(200, { "Content-Type": "text/event-stream" });
      for (const old of streams) old.end("event: replaced\ndata: {}\n\n");
      streams.clear();
      streams.add(response);
      request.on("close", () => streams.delete(response));
      return response.write(`event: state\ndata: ${JSON.stringify(state)}\n\n`);
    }
    if (url.pathname === "/ui/link") return state.account.signedIn ? plugin.linkError ? json({ error: plugin.linkError }, 502) : json({ ...LINK, sn: state.sn }) : json({}, 401);
    if (url.pathname === "/ui/files") return json({ items: files, more: false });
    if (url.pathname === "/ui/history") return json({ items: [{ name: files[0].name, begin: 1.7e9, end: 1.7e9 + 9000 }, { name: "gone.gcode", begin: 1.7e9, end: 1.7e9 }], more: false });
    if (request.method !== "POST") return json({}, 404);
    let body = "";
    for await (const chunk of request) body += chunk;
    posts.push([url.pathname, JSON.parse(body)]);
    if (url.pathname === "/ui/job/done" && JSON.parse(body).id !== state.job?.id) return json({}, 409);
    if (url.pathname === "/ui/job/hold") state.job.held = true;
    else if (url.pathname.startsWith("/ui/job/")) state.job = null;
    if (url.pathname === "/ui/prefs") Object.assign(state.prefs, JSON.parse(body));
    json({ ok: true });
    emit();
  });
  const plugin = { server, state, posts, files, emit };
  return plugin;
}

export function fakePrinter() {
  const commands = [], quiet = new Set(), refuse = {};
  const status = {
    machine_status: { status: 1, sub_status: 0, progress: 0 }, print_status: { filename: "", state: "" },
    extruder: { temperature: 24.6, target: 0 }, heater_bed: { temperature: 23.2, target: 0 }, ztemperature_sensor: { temperature: 25.1 },
    fans: { fan: { speed: 0 }, aux_fan: { speed: 0 }, box_fan: { speed: 77 } }, led: { status: 1 },
    gcode_move: { x: 128, y: 128, z: 20, speed_mode: 1 }, tool_head: { homed_axes: "xyz" }, exception: { exception_code: {} },
  };
  const canvas = { canvas_list: [{ canvas_id: 0, connected: 1, tray_list: COLORS.map(([type, color], i) => ({ tray_id: i, filament_type: type, filament_name: type === "PLA" ? "PLA Matte" : type, filament_color: color, status: i === 1 ? 2 : 1 })) }] };
  const printer = { commands, status, canvas, quiet, refuse, online: true, logins: 0, loginError: 0, push: () => {}, sent: method => commands.filter(command => command.method === method) };
  printer.publish = async text => {
    if (!printer.online) return { error: -11033 };
    if (printer.publishError) return { error: printer.publishError };
    const { id, method, params } = JSON.parse(text);
    commands.push({ method, params });
    const reply = result => printer.push({ id, method, result: { error_code: 0, ...result } });
    if (method === 1020 && !refuse[1020] && !printer.ignoreStart) {
      Object.assign(status.machine_status, { status: 2, sub_status: 1405, progress: 0 });
      status.print_status.filename = params.filename;
    }
    if (printer.lateError?.[method]) return { error: printer.lateError[method] };
    if (quiet.has(method)) return {};
    if (refuse[method]) reply({ error_code: refuse[method] });
    else if (method === 1002) reply(structuredClone(status));
    else if (method === 2005) reply({ canvas_info: canvas });
    else reply({});
    if (method === 1057 && !printer.silentDownload) {
      for (const [progress, done] of [[40, 0], [100, 0], [0, 1]]) printer.push({ id: 0, method: 6006, result: { taskID: params.taskID, progress, status: done } });
    }
    return {};
  };
  return printer;
}

// Like the real SDK, refuses a second client for the same user until the page is loaded again.
const FAKE_RTM = `window.AgoraRTM = { RTM: class {
  static users = new Set();
  constructor(app, user) {
    if (AgoraRTM.RTM.users.has(user)) throw { code: -10027, message: "The user ID is already in use by another active RTM instance" };
    AgoraRTM.RTM.users.add(user);
    this.on = {}; window.fakeRtm = this;
  }
  addEventListener(name, fn) { this.on[name] = fn; }
  removeEventListener(name, fn) { if (this.on[name] === fn) delete this.on[name]; }
  async login() { const code = await window.fakeLogin(); if (code) throw { code, message: "login refused" }; }
  async subscribe() {} async logout() {}
  async publish(channel, text, options) {
    if (!/^7SN[12]$/.test(channel) || options.channelType !== "USER") throw { code: -1, message: "wrong channel" };
    const { error } = await window.fakePublish(text);
    if (error) throw { code: error, message: "publish failed" };
  } } };
window.fakePush = message => window.fakeRtm?.on.message?.({ publisher: "7SN1", ...window.fakeFrom, message: new TextEncoder().encode(JSON.stringify(message)) });`;
const FAKE_RTC = `window.rtcLog = []; window.AgoraRTC = { setLogLevel() {}, createClient() { const on = {}; return {
  on(name, fn) { on[name] = fn; }, removeAllListeners() {}, async setClientRole() {}, async subscribe() {},
  async leave() { rtcLog.push("leave"); },
  async join() { rtcLog.push("join"); setTimeout(() => on["user-published"]({ uid: 1, videoTrack: { play(el) {
    const c = document.createElement("canvas"); c.width = 1280; c.height = 720; c.style = "width:100%;height:100%;object-fit:contain";
    const g = c.getContext("2d"), top = 300, base = 610;
    const fill = (stops, x0, y0, x1, y1) => { const f = g.createLinearGradient(x0, y0, x1, y1); stops.forEach((s, i) => f.addColorStop(i / (stops.length - 1), s)); g.fillStyle = f; };
    const shape = points => { g.beginPath(); points.forEach(([x, y]) => g.lineTo(x, y)); g.fill(); };
    fill(["#15191c", "#2b3237", "#1b2023"], 0, 0, 0, 720); g.fillRect(0, 0, 1280, 720);
    fill(["#ffffff22", "#ffffff00"], 0, 0, 0, 420); shape([[180, 0], [1100, 0], [960, 420], [320, 420]]);
    fill(["#3d464c", "#545f66"], 0, 520, 0, 700); shape([[300, 520], [980, 520], [1180, 700], [100, 700]]);
    g.fillStyle = "#0006"; g.beginPath(); g.ellipse(660, 616, 190, 26, 0, 0, 7); g.fill();
    const radius = y => 105 + 48 * Math.sin((y - top) / (base - top) * 2.6 + .35);
    for (let y = base; y >= top; y -= 3) for (let i = 0; i < 26; i++) {
      const x = j => 640 + radius(y) * Math.cos(Math.PI * (1 - j / 26)), ribbed = y < base - 88;
      const light = 34 + 20 * Math.sin(i / 26 * Math.PI) + (ribbed ? 9 * Math.sin((i + (base - y) / 34) * 2.1) : 0);
      g.fillStyle = "hsl(9 68% " + light + "%)"; g.fillRect(x(i), y, x(i + 1) - x(i) + 1, 3.5);
    }
    fill(["#8b979e", "#59646b"], 0, 236, 0, 300); shape([[690, 236], [738, 236], [738, 268], [720, 296], [708, 296], [690, 268]]);
    fill(["#30373c", "#4a545b", "#30373c"], 620, 0, 808, 0); g.fillRect(624, 70, 180, 170);
    fill(["#6b767d", "#3a4247"], 0, 110, 0, 134); g.fillRect(0, 110, 1280, 20);
    el.append(c); } } }, "video"), 20); } }; } };`;

async function open(browser, setup = () => {}, options = {}) {
  const plugin = fakePlugin(), printer = fakePrinter();
  setup(plugin.state, printer, plugin);
  await new Promise(done => plugin.server.listen(Number(process.env.CC2_TEST_PORT ?? 0), "127.0.0.1", done));
  const seen = await view(browser, `http://127.0.0.1:${plugin.server.address().port}/`, printer, options);
  return { ...seen, plugin, printer, close: async () => { await seen.context.close(); plugin.server.closeAllConnections(); plugin.server.close(); } };
}

/* A page at url, linked to the simulated printer through the fake Agora. */
export async function view(browser, url, printer, options = {}) {
  const errors = [];
  const context = await browser.newContext({ viewport: { width: 1200, height: 860 }, ...options });
  await context.exposeFunction("fakePublish", printer.publish);
  await context.exposeFunction("fakeLogin", () => { printer.logins++; return printer.loginError; });
  // Fulfilled scripts differ from the pinned ones, so the integrity attribute is checked here, then dropped.
  await context.addInitScript(() => {
    const append = Element.prototype.append;
    HTMLHeadElement.prototype.append = function (...nodes) {
      for (const node of nodes) if (node.src) { (window.integrities ??= []).push(node.integrity); node.removeAttribute("integrity"); }
      append.apply(this, nodes);
    };
  });
  const cors = { "Access-Control-Allow-Origin": "*" };
  await context.route(/^(https|wss):/, route => {
    const url = route.request().url();
    if (url.includes("agora-rtm@2.3.0/agora-rtm.js")) return route.fulfill({ contentType: "text/javascript", headers: cors, body: FAKE_RTM });
    if (url.includes("agora-rtc-sdk-ng@4.22.0/AgoraRTC_N-production.js")) return route.fulfill({ contentType: "text/javascript", headers: cors, body: FAKE_RTC });
    errors.push(`unexpected request: ${url}`);
    return route.abort();
  });
  const watch = page => {
    page.on("console", message => ["error", "warning"].includes(message.type()) && errors.push(message.text()));
    page.on("pageerror", error => errors.push(String(error)));
    return page;
  };
  const page = watch(await context.newPage());
  printer.push = message => Promise.all(context.pages().map(open => open.evaluate(value => window.fakePush?.(value), message).catch(() => {})));
  await page.goto(url);
  return { page, errors, context, url, watch, see: text => page.getByText(text).first().waitFor({ timeout: 8e3 }).catch(async () => {
      throw new Error(`"${text}" never appeared. Errors: ${errors.join("; ")}\nPage: ${(await page.innerText("body")).replace(/\s+/g, " ")}`);
    }) };
}

const job = (over = {}) => ({
  id: "job1", name: "ribbed.gcode", size: 9e6, md5: "0".repeat(32), print: true, received: Date.now() / 1e3, phase: "ready", progress: 1,
  url: "https://storage.example/x", error: "", held: false, sn: "SN1", filaments: [{ index: 1, type: "PLA", color: "#D8452E", grams: 21.4 }], seconds: 5400, plate: "Textured PEI Plate", layers: 210, ...over,
});
const ready = over => state => { state.job = job(over); };
const printing = (state, printer) => {
  Object.assign(printer.status.machine_status, { status: 2, sub_status: 2075, progress: 62 });
  Object.assign(printer.status, { print_status: { filename: "vase_ribbed.gcode", state: "printing", current_layer: 379, total_layer: 612, remaining_time_sec: 5040 },
    extruder: { temperature: 219.7, target: 220 }, heater_bed: { temperature: 60.1, target: 60 }, ztemperature_sensor: { temperature: 34 } });
  printer.status.fans.fan.speed = 255;
};
const closeColours = (state, printer) => {
  state.job = job();
  printer.canvas.canvas_list[0].tray_list[0].filament_color = "#C94A36";
};

/* Runs the page's fake clock until test holds. */
async function advance(page, test) {
  for (let i = 0; !test(); i++) { assert.ok(i < 300, `never true: ${test}`); await page.clock.runFor(500); await new Promise(done => setTimeout(done, 20)); }
}

const tests = {
  async "a clear job starts by itself, once, with the slot of its colour"(browser) {
    const t = await open(browser, ready());
    await t.see("Heating the bed");
    assert.deepEqual(t.printer.sent(1020).map(command => command.params), [{ filename: "ribbed.gcode", storage_media: "local", config: {
      delay_video: false, printer_check: false, print_layout: "A", bedlevel_force: false, slot_map: [{ t: 1, canvas_id: 0, tray_id: 1 }] } }]);
    const order = t.printer.commands.map(command => command.method);
    assert.ok(order.indexOf(1058) < order.indexOf(1057) && order.indexOf(1057) < order.indexOf(1020));
    assert.deepEqual(t.plugin.posts, [["/ui/job/done", { id: "job1" }]]);
    assert.deepEqual(await t.page.evaluate(() => integrities.toSorted()), ["sha384-SnlzD5kVi6mj+Ynn1eiYHVK+0Z6jVXQcdQ9TBn5JrrflGJTXn3aVUunPsXBLW2p7", "sha384-nEBEVgyI2NqZovBo9hYEVNyLzraxk3s+sBckZTrRBrQmzrOlRjbPxWAB/xT9U54s"].toSorted());
    return t;
  },
  async "a job can be cancelled until it starts"(browser) {
    const stages = [
      [state => { state.job = job({ phase: "uploading", progress: .4 }); }, "Uploading to the Elegoo cloud"],
      [(state, printer) => { state.job = job(); printer.silentDownload = true; }, "The printer is downloading the file"],
      [(state, printer) => { state.job = job(); printer.quiet.add(2005); }, "checking the slots"],
    ];
    await Promise.all(stages.map(async ([setup, note]) => {
      const t = await open(browser, setup);
      await t.see(note);
      await t.page.getByRole("button", { name: "Cancel", exact: true }).click();
      await t.page.locator("#job").waitFor({ state: "hidden" });
      t.printer.quiet.clear();
      t.printer.push({ id: 0, method: 6006, result: { taskID: "SN1", progress: 100, status: 1 } });
      t.printer.push({ id: 0, method: 6000, result: { canvas_info: t.printer.canvas } });
      await new Promise(done => setTimeout(done, 1500));
      assert.deepEqual([t.plugin.posts, t.printer.sent(1020).length], [[["/ui/job/drop", { id: "job1" }]], 0], note);
      await t.context.close();
    }));
  },
  async "the first job asks for the plate side"(browser) {
    const t = await open(browser, state => { state.job = job(); state.prefs.plate = ""; });
    await t.see("Choose the side of the plate that is on the printer.");
    const go = t.page.getByRole("button", { name: "Start print" });
    assert.ok(await go.isDisabled());
    assert.equal(t.printer.sent(1020).length, 0);
    await t.page.getByRole("radio", { name: "B, smooth" }).check();
    await go.click();
    await t.see("Heating the bed");
    assert.equal(t.printer.sent(1020)[0].params.config.print_layout, "B");
    return t;
  },
  async "a job that another page claimed is not started"(browser) {
    const t = await open(browser, ready({ received: 0 }));
    await t.see("It was sent more than 10 minutes ago.");
    t.plugin.state.job = null;
    await t.page.getByRole("button", { name: "Start print" }).click();
    await t.see("ribbed.gcode did not start.");
    assert.equal(t.printer.sent(1020).length, 0);
    assert.match(t.errors.splice(0).join(), /409/);
    return t;
  },
  async "a reload does not download the file again"(browser) {
    const t = await open(browser, ready({ received: 0 }));
    await t.see("It was sent more than 10 minutes ago.");
    await t.page.reload();
    await t.see("It was sent more than 10 minutes ago.");
    assert.equal(t.printer.sent(1057).length, 1);
    return t;
  },
  async "an unanswered start is not retried and says what the printer shows"(browser) {
    const t = await open(browser, (state, printer) => { state.job = job(); printer.quiet.add(1020); printer.ignoreStart = true; });
    await t.page.clock.install();
    await advance(t.page, () => t.printer.sent(1020).length);
    await t.page.clock.runFor(21e3);
    await t.see('The printer reports "Ready"');
    await t.page.clock.runFor(60e3);
    assert.equal(t.printer.sent(1020).length, 1);
    return t;
  },
  async "an old job waits, and the sheet starts it"(browser) {
    const t = await open(browser, ready({ received: Date.now() / 1e3 - 601 }));
    await t.see("It was sent more than 10 minutes ago.");
    assert.equal(t.printer.sent(1020).length, 0);
    await t.page.getByRole("radio", { name: "B, smooth" }).check();
    await t.page.getByRole("switch", { name: /Level the bed/ }).check();
    await t.page.getByRole("button", { name: "Start print" }).click();
    await t.see("Heating the bed");
    const { config } = t.printer.sent(1020)[0].params;
    assert.deepEqual([config.print_layout, config.bedlevel_force, config.slot_map], ["B", true, [{ t: 1, canvas_id: 0, tray_id: 1 }]]);
    return t;
  },
  async "similar colours, a wrong colour, a wrong type and a busy printer all wait"(browser) {
    const cases = [
      [closeColours, "Slots 2 and 1 have similar colors."],
      [ready({ filaments: [{ index: 1, type: "PLA", color: "#00FF00", grams: 5 }] }), "No slot has the color of the PLA filament."],
      [ready({ filaments: [{ index: 1, type: "ASA", color: "#D8452E", grams: 5 }] }), "No slot holds ASA."],
      // The first filament is nearer to slot 2, which the second one matches exactly.
      [(state, printer) => {
        state.job = job({ filaments: [{ index: 0, type: "PLA", color: "#B02818", grams: 5 }, { index: 1, type: "PLA", color: "#D8452E", grams: 5 }] });
        printer.canvas.canvas_list[0].tray_list[0].filament_color = "#FF7A50";
      }, "Slot 2 is the closest match for two filaments."],
      [ready({ filaments: [] }), "The file does not say which filaments it uses."],
      [(state, printer) => { printing(state, printer); state.job = job(); }, "The printer is not ready: printing."],
    ];
    await Promise.all(cases.map(async ([setup, reason]) => {
      const t = await open(browser, setup);
      await t.see(reason);
      assert.equal(t.printer.sent(1020).length, 0, reason);
      assert.deepEqual(t.errors, []);
      await t.close();
    }));
  },
  async "a held job waits for the user after a reload and on another printer"(browser) {
    const t = await open(browser, (state, printer) => {
      printing(state, printer);
      state.job = job();
      state.printers.push({ sn: "SN2", name: "Attic" });
    });
    await t.see("The printer is not ready: printing.");
    await t.page.getByRole("button", { name: "Not now" }).click();
    Object.assign(t.printer.status.machine_status, { status: 1, sub_status: 0 });
    await t.page.reload();
    await t.see("It was already waiting for you.");
    await t.page.getByRole("button", { name: "Not now" }).click();
    t.plugin.state.sn = "SN2";
    t.plugin.state.job.held = false;
    await t.page.evaluate(() => { window.fakeFrom = { publisher: "7SN2" }; });
    t.plugin.emit();
    await t.see("It was sent for another printer.");
    assert.equal(t.printer.sent(1020).length, 0);
    return t;
  },
  async "a newer job replaces a download at any point and starts once"(browser) {
    const newer = { id: "job2", url: "https://storage.example/new" };
    const urls = t => t.printer.sent(1057).map(command => command.params.url.split("/").at(-1));
    await Promise.all([1058, 1057].map(async stuck => {
      const t = await open(browser, (state, printer) => { state.job = job(); printer.quiet.add(stuck); });
      await t.page.clock.install();
      await advance(t.page, () => t.printer.sent(stuck).length);
      t.printer.quiet.clear();
      t.plugin.state.job = job(newer);
      t.plugin.emit();
      await advance(t.page, () => t.printer.sent(1020).length);
      await t.page.clock.runFor(70e3);
      assert.deepEqual(urls(t), stuck === 1058 ? ["new"] : ["x", "new"]);
      assert.equal(t.printer.sent(1020).length, 1);
      assert.deepEqual(t.errors, []);
      await t.close();
    }));
    // The replaced download's watchdog must not end the newer one, which takes longer than it.
    const t = await open(browser, (state, printer) => { state.job = job(); printer.silentDownload = true; });
    await t.page.clock.install();
    const report = (progress, status) => t.printer.push({ id: 0, method: 6006, result: { taskID: "SN1", progress, status } });
    await advance(t.page, () => t.printer.sent(1057).length === 1);
    t.plugin.state.job = job(newer);
    t.plugin.emit();
    await advance(t.page, () => t.printer.sent(1057).length === 2);
    for (let progress = 5; progress < 100; progress += 5) { await report(progress, 0); await t.page.clock.runFor(5e3); }
    await report(100, 0);
    await advance(t.page, () => t.printer.sent(1020).length === 1);
    return t;
  },
  async "a start whose delivery is unknown is not called a failure"(browser) {
    const t = await open(browser, (state, printer) => { state.job = job(); printer.lateError = { 1020: -11026 }; });
    await t.see("The printer did not confirm, but it is printing ribbed.gcode.");
    assert.equal(await t.page.getByText("did not start").count(), 0);
    assert.equal(t.printer.sent(1020).length, 1);
    return t;
  },
  async "a job that arrives during another start waits"(browser) {
    const t = await open(browser, (state, printer) => { printer.quiet.add(1020); printer.ignoreStart = true; });
    await t.see("Ready to print");
    await t.page.getByRole("button", { name: "Start vase_ribbed.gcode" }).click();
    await t.page.getByRole("button", { name: "Start print" }).click();
    await t.see("Sending the start to the printer");
    t.plugin.state.job = job();
    t.plugin.emit();
    await t.page.getByRole("dialog").getByText("Another print is starting.").waitFor();
    assert.equal(t.printer.sent(1020).length, 1);
    return t;
  },
  async "a slot read that fails after the download keeps the job on the printer"(browser) {
    const t = await open(browser);
    await t.see("Ready to print");
    t.printer.refuse[2005] = 1009;
    t.plugin.state.job = job();
    t.plugin.emit();
    await t.see("On the printer, not started. The printer is busy.");
    await t.page.getByRole("button", { name: "Review and start" }).click();
    await t.see("The slots could not be read.");
    t.printer.refuse[2005] = 0;
    await t.page.getByRole("button", { name: "Review and start" }).click();
    await t.page.getByRole("button", { name: "Start print" }).click();
    await t.see("Heating the bed");
    return t;
  },
  async "a failed link says why and comes back by itself"(browser) {
    const t = await open(browser, (state, printer, plugin) => { state.printers = []; state.sn = ""; plugin.linkError = "The Elegoo cloud refused: system busy"; });
    await t.see("Not connected to the printer. The Elegoo cloud refused: system busy");
    assert.ok(await t.page.getByRole("button", { name: "Try again" }).isVisible());
    t.plugin.linkError = "";
    Object.assign(t.plugin.state, { printers: [{ sn: "SN1", name: "Workshop" }], sn: "SN1" });
    await t.page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    // The real plugin sends the list as soon as the link request has read it.
    t.plugin.emit();
    await t.see("Ready to print");
    t.printer.publishError = -10025;
    await t.page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await t.see("Not connected to the printer. -10025");
    t.printer.publishError = 0;
    await t.page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await t.see("Ready to print");
    assert.match(t.errors.splice(0).join(), /502/);
    return t;
  },
  async "a printer that downloads shows no print progress"(browser) {
    const t = await open(browser, (state, printer) => { printing(state, printer); printer.status.machine_status.sub_status = 1081; });
    await t.see("Downloading");
    for (const text of ["62%", "Layer 379 of 612", "1 h 24 min left"]) assert.ok(!await t.page.getByText(text).isVisible(), text);
    return t;
  },
  async "a job sent without print stays on the printer"(browser) {
    const t = await open(browser, ready({ print: false }));
    await t.see("ribbed.gcode is on the printer.");
    assert.equal(t.printer.sent(1057).length, 1);
    assert.equal(t.printer.sent(1020).length, 0);
    return t;
  },
  async "a hostile file name stays text"(browser) {
    const name = `<img src=x onerror="window.hacked=1">"'.gcode`;
    const t = await open(browser, (state, printer, plugin) => {
      state.job = job({ name, received: 0, filaments: [{ index: 1, type: "<b>PLA</b>", color: "red;background:url(https://evil.example)", grams: 1 }] });
      printer.canvas.canvas_list[0].tray_list[0].filament_name = name;
      plugin.files[0].name = name;
    });
    await t.page.getByRole("dialog").waitFor();
    assert.equal(await t.page.locator("img, b:not(.temp b)").count(), 0);
    assert.equal(await t.page.evaluate(() => window.hacked), undefined);
    await t.see(name);
    return t;
  },
  async "offline, taken, replaced and signed out say what to do"(browser) {
    const offline = await open(browser, (state, printer) => { printer.online = false; state.job = job(); });
    await offline.see("The printer is offline.");
    offline.printer.online = true;
    await offline.page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await offline.see("Heating the bed");
    assert.equal(offline.printer.sent(1020).length, 1);
    await offline.close();

    const taken = await open(browser, (state, printer) => { printer.loginError = -10010; });
    await taken.see("Not connected to the printer.");
    taken.printer.loginError = 0;
    await taken.page.getByRole("button", { name: "Try again" }).click();
    await taken.see("Ready to print");
    for (let i = 0; i < 2; i++) {
      await taken.page.evaluate(() => fakeRtm.on.linkState({ currentState: "FAILED", reason: "SAME_UID_LOGIN" }));
      await taken.see("Another app is using the printer");
      await taken.page.getByRole("button", { name: "Use here" }).click();
      await taken.see("Ready to print");
    }
    const { logins } = taken.printer;
    await taken.page.evaluate(() => fakeRtm.on.tokenPrivilegeWillExpire());
    await taken.see("Ready to print");
    assert.equal(taken.printer.logins, logins + 1);
    await taken.close();

    const first = await open(browser);
    await first.see("Ready to print");
    const second = first.watch(await first.context.newPage());
    await second.goto(first.url);
    await first.see("controlled from another window");
    await second.getByText("Connecting").first().waitFor({ state: "attached" });
    await first.page.waitForTimeout(3500);  // longer than the reconnection delay of EventSource
    assert.equal(await first.page.getByText("controlled from another window").count(), 1);
    await second.close();
    await first.page.getByRole("button", { name: "Use here" }).click();
    await first.see("Ready to print");
    assert.deepEqual(first.errors, []);
    await first.close();

    const out = await open(browser, state => { state.account = { signedIn: false, name: "" }; state.printers = []; state.sn = ""; });
    const popup = out.page.waitForEvent("popup");
    await out.page.getByRole("button", { name: "Sign in to Elegoo" }).click();
    assert.match((await popup).url(), /\/signin/);
    Object.assign(out.plugin.state, { account: { signedIn: true, name: "Tester" }, printers: [{ sn: "SN1", name: "Workshop" }], sn: "SN1" });
    out.plugin.emit();
    await out.see("Ready to print");
    await out.close();
  },
  async "controls send their command, show failure, and partial updates merge"(browser) {
    const t = await open(browser, printing);
    await t.see("Layer 379 of 612");
    await t.printer.push({ id: 5, method: 6000, result: { print_status: { current_layer: 380 }, extruder: { temperature: 221 } } });
    await t.see("Layer 380 of 612");
    assert.equal(await t.page.getByLabel("Nozzle target").inputValue(), "220");
    await t.page.getByLabel("Bed target").fill("65");
    await t.page.getByLabel("Bed target").press("Enter");
    await t.page.getByRole("radio", { name: "Sport" }).check();
    await t.page.getByRole("slider", { name: /Side/ }).fill("50");
    await t.page.getByRole("switch", { name: "Light" }).uncheck();
    await t.page.getByText("Motion").click();
    assert.ok(await t.page.getByRole("button", { name: "Home all" }).isDisabled());
    t.printer.refuse[1021] = 1009;
    await t.page.getByRole("button", { name: "Pause" }).click();
    await t.see("The print was not paused. The printer is busy.");
    await t.page.getByRole("button", { name: "Stop" }).click();
    assert.equal(t.printer.sent(1022).length, 0);
    await t.page.getByRole("button", { name: "Stop the print" }).click();
    await assert.doesNotReject(async () => { for (let i = 0; !t.printer.sent(1022).length; i++) { assert.ok(i < 100); await t.page.waitForTimeout(20); } });
    assert.deepEqual([1028, 1031, 1030, 1029].map(method => t.printer.sent(method)[0]?.params),
      [{ heater_bed: 65 }, { mode: 2 }, { fan: 255, box_fan: 77, aux_fan: 128 }, { power: 0 }]);
    assert.deepEqual(await t.page.evaluate(() => rtcLog), ["join"]);
    await t.page.evaluate(() => { Object.defineProperty(document, "hidden", { value: true, configurable: true }); document.dispatchEvent(new Event("visibilitychange")); });
    await t.page.waitForFunction(() => rtcLog.at(-1) === "leave");
    return t;
  },
  async "files and history open the start sheet, a missing file does not"(browser) {
    const t = await open(browser);
    await t.see("Ready to print");
    await t.page.getByRole("button", { name: "History" }).click();
    await t.page.getByRole("button", { name: "Start gone.gcode" }).click();
    await t.see("no longer on the printer");
    await t.page.getByRole("button", { name: "Start vase_ribbed.gcode" }).click();
    await t.page.getByRole("dialog").waitFor();
    await t.page.getByRole("button", { name: "Start print" }).click();
    await t.see("Heating the bed");
    assert.deepEqual(t.printer.sent(1020)[0].params.config.slot_map, [{ t: 0, canvas_id: 0, tray_id: 1 }]);
    return t;
  },
};

async function shots(browser, folder) {
  const scenes = {
    printing: [printing, "Layer 379"], idle: [() => {}, "Ready to print"], sheet: [closeColours, "have similar colors"],
    uploading: [state => { state.job = job({ phase: "uploading", progress: .43 }); }, "Uploading to the Elegoo cloud"],
    offline: [(state, printer) => { printer.online = false; }, "The printer is offline"],
    signedout: [state => { state.account = { signedIn: false }; state.printers = []; state.sn = ""; }, "Sign in to reach"],
  };
  const jobs = [];
  for (const [scene, [setup, text]] of Object.entries(scenes)) for (const colorScheme of ["light", "dark"]) {
    for (const width of scene === "printing" || scene === "sheet" ? [760, 1200, 1700] : [1200]) {
      jobs.push(async () => {
        const t = await open(browser, setup, { colorScheme, viewport: { width, height: 900 }, deviceScaleFactor: 2 });
        await t.see(text);
        await t.page.waitForTimeout(700);
        if (scene === "idle") await t.page.getByText("Motion").click();
        const overflow = await t.page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
        assert.ok(overflow <= 0, `${scene} ${width}: ${overflow} px too wide`);
        await t.page.screenshot({ path: join(folder, `${scene}-${colorScheme}-${width}.png`), fullPage: scene !== "sheet" });
        await t.close();
      });
    }
  }
  while (jobs.length) await Promise.all(jobs.splice(0, 6).map(run => run()));
}

export async function run(tests, after = () => {}) {
  let failed = 0;
  await Promise.all((process.argv[2] ? [process.argv[2]] : ["chromium", "webkit"]).map(async kind => {
    // A dead proxy: a request the routes miss fails instead of reaching the network.
    const browser = await playwright[kind].launch({ proxy: { server: "http://127.0.0.1:9", bypass: "127.0.0.1" } });
    const queue = Object.entries(tests);
    await Promise.all(Array.from({ length: availableParallelism() }, async () => {
      while (queue.length) {
        const [name, test] = queue.shift();
        try {
          const t = await test(browser);
          if (t) { assert.deepEqual(t.errors, []); await t.close(); }
          console.log(`ok   ${kind}: ${name}`);
        } catch (error) { failed++; console.log(`FAIL ${kind}: ${name}\n${error.stack.split("\n    at ", 3).join("\n    at ")}`); }
      }
    }));
    await after(browser, kind);
    await browser.close();
  }));
  return failed;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  process.exit(await run(tests, (browser, kind) => process.env.SHOTS && kind === "chromium" && shots(browser, process.env.SHOTS)) ? 1 : 0);
}

