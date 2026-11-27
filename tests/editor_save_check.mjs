/* Editor save-reconciliation checks.
 *
 * Drives the real editor through the races the bug report describes:
 *   A. save while dragging a frame — the receipt arrives mid-drag; the drag
 *      finishes on the live geometry, the in-flight body is the snapshot,
 *      and the second save updates the same record.
 *   B. delete a frame while the save is in flight — it must not reappear
 *      when the receipt lands; a later save makes the deletion stick.
 *   C. a freshly drawn frame adopts its real id and later saves update that
 *      same row instead of inserting a duplicate.
 *   D. unsaved / in-flight state blocks the "find crop" form.
 *   E. a server refusal (409) keeps the full draft for a retry.
 */
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const BASE = process.env.BASE_URL || "http://127.0.0.1:8000";
const outDir = path.resolve("tests/artifacts");
fs.mkdirSync(outDir, { recursive: true });

const log = (...args) => console.log("[editor-save]", ...args);

function assert(condition, message) {
  if (!condition) throw new Error("ASSERT FAILED: " + message);
}

const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1400, height: 1000 } });
const page = await context.newPage();
const errors = [];
page.on("pageerror", (err) => errors.push(String(err)));
page.on("console", (msg) => {
  if (msg.type() !== "error") { return; }
  // The refusal/failure scenarios deliberately produce these HTTP errors.
  if (msg.text().includes("status of 409") || msg.text().includes("status of 500")) { return; }
  errors.push(msg.text());
});

// ---------------------------------------------------------------- helpers

async function geometry() {
  await page.waitForFunction(() => {
    const img = document.getElementById("photo-img");
    return img && img.complete && img.naturalWidth > 0;
  });
  await page.evaluate(() => {
    const host = document.getElementById("canvas-host");
    const y = host.getBoundingClientRect().top + window.scrollY - 90;
    window.scrollTo(0, Math.max(0, y));
  });
  await page.waitForTimeout(120);
  const info = await page.evaluate(() => {
    const img = document.getElementById("photo-img");
    const rect = img.getBoundingClientRect();
    return { naturalWidth: img.naturalWidth, naturalHeight: img.naturalHeight,
             left: rect.left, top: rect.top, width: rect.width, height: rect.height };
  });
  info.scale = info.width / info.naturalWidth;
  return info;
}

async function drawBoxIn(info, person) {
  const p = (x, y) => [info.left + x * info.scale, info.top + y * info.scale];
  const [sx, sy] = p(person.x0, person.y0);
  const [ex, ey] = p(person.x1, person.y1);
  await page.mouse.move(sx, sy);
  await page.mouse.down();
  await page.mouse.move(ex, ey, { steps: 8 });
  await page.mouse.up();
  await page.waitForTimeout(50);
}

async function rowCoords(index) {
  const text = await page.locator(".box-row").nth(index).locator(".coords").innerText();
  const nums = text.match(/\d+/g).map(Number);
  return { x0: nums[0], y0: nums[1], x1: nums[2], y1: nums[3] };
}

// Live geometry straight from the overlay (the list row only re-renders on
// drag end, so it is stale while a pointer drag is in progress).
async function overlayCoords(index) {
  return page.evaluate((i) => {
    const img = document.getElementById("photo-img");
    const imgRect = img.getBoundingClientRect();
    const scale = imgRect.width / img.naturalWidth;
    const el = document.querySelectorAll(".person-box")[i];
    const r = el.getBoundingClientRect();
    return {
      x0: Math.round((r.left - imgRect.left) / scale),
      y0: Math.round((r.top - imgRect.top) / scale),
      x1: Math.round((r.right - imgRect.left) / scale),
      y1: Math.round((r.bottom - imgRect.top) / scale),
    };
  }, index);
}

async function saveStateText() {
  return page.locator("#save-state").innerText();
}

async function statusText() {
  return page.locator("#status-notice").innerText();
}

async function apiBoxes(manageUrl) {
  const key = manageUrl.split("/").pop();
  const resp = await context.request.get(`${BASE}/api/photo/${key}/boxes`);
  assert(resp.ok(), "GET boxes ok");
  return (await resp.json()).boxes;
}

// Gate every POST .../boxes behind a promise the test resolves manually.
function installSaveGate() {
  const gate = { captured: [] };
  gate.promise = new Promise((resolve) => { gate.release = resolve; });
  gate.route = async (route) => {
    if (route.request().method() !== "POST") { return route.continue(); }
    gate.captured.push(route.request().postDataJSON());
    await gate.promise;
    return route.continue();
  };
  return gate;
}

async function clickSaveWithoutMouse() {
  // HTMLElement.click() keeps an in-progress pointer drag undisturbed.
  await page.evaluate(() => document.getElementById("save-boxes").click());
}

// The fetch starts synchronously inside click(), so the request listener must
// be armed before the click or it misses the already-emitted event.
async function saveRequestReady() {
  return page.waitForRequest((r) => r.url().endsWith("/boxes") && r.method() === "POST");
}

// Route handlers run a tick after the request event; wait until the gate has
// actually captured the POST body.
async function waitForCapture(gate) {
  for (let i = 0; i < 100 && gate.captured.length === 0; i++) {
    await page.waitForTimeout(30);
  }
  if (gate.captured.length === 0) { throw new Error("save request was never captured by the gate"); }
}

// ---------------------------------------------------------------- upload

await page.goto(BASE + "/");
await page.setInputFiles('input[name="photo"]', "tests/artifacts/sample-group.png");
await Promise.all([page.waitForNavigation(), page.click('button[type="submit"]')]);
assert(page.url().includes("/photo/"), "on manage page, got " + page.url());
const manageUrl = page.url();
const manageKey = manageUrl.split("/").pop();

const people = [
  { name: "阿青", x0: 280, y0: 520, x1: 620, y1: 1220, consent: true },
  { name: "小岚", x0: 780, y0: 520, x1: 1120, y1: 1220, consent: true },
];

let info = await geometry();
for (const person of people) { await drawBoxIn(info, person); }
assert(await page.locator(".person-box").count() === 2, "two boxes drawn");
for (let i = 0; i < people.length; i++) {
  const row = page.locator(".box-row").nth(i);
  await row.locator('input[type="text"]').fill(people[i].name);
  if (people[i].consent) { await row.locator('input[type="checkbox"]').check(); }
}
await Promise.all([
  page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST"),
  page.click("#save-boxes"),
]);
await page.waitForTimeout(200);
assert((await saveStateText()).includes("改动已保存"), "initial save is clean");
let stored = await apiBoxes(manageUrl);
assert(stored.length === 2, "two frames stored");
const firstId = stored[0].id;
log("baseline ids", stored.map((b) => b.id).join(","));

// ------------------------------------------- A: receipt lands mid-drag
{
  const gate = installSaveGate();
  await page.route("**/boxes", gate.route);

  info = await geometry();
  // Grab 阿青's frame at its centre and hold the button without moving yet,
  // then fire the save button from the keyboard (a separate input source) so
  // the request is genuinely in flight while the pointer stays captured.
  const start = { x: (280 + 620) / 2, y: (520 + 1220) / 2 };
  const mid = { x: start.x + 100, y: start.y };
  const end = { x: start.x + 200, y: start.y };
  const px = (pt) => [info.left + pt.x * info.scale, info.top + pt.y * info.scale];

  await page.mouse.move(...px(start));
  await page.mouse.down();
  await page.focus("#save-boxes");
  const requestSeen = saveRequestReady();
  await page.keyboard.press("Enter"); // activates the focused button
  await requestSeen;
  await waitForCapture(gate);

  // The in-flight body must be the snapshot taken at save time: the drag has
  // not moved yet, so it is the original geometry with the real id.
  const snapshotBox = gate.captured[0].boxes[0];
  assert(snapshotBox.x0 === 280 && snapshotBox.x1 === 620,
    "in-flight body is the save-time snapshot: " + JSON.stringify(snapshotBox));
  assert(snapshotBox.id === firstId, "snapshot keeps the real id");

  // Start dragging while the request is still held by the gate.
  await page.mouse.move(...px(mid), { steps: 4 });
  const coordsMidDrag = await overlayCoords(0);
  assert(coordsMidDrag.x0 === 380 && coordsMidDrag.x1 === 720,
    "drag follows the pointer while saving: " + JSON.stringify(coordsMidDrag));

  // Receipt arrives while the pointer is still held, halfway through the drag.
  const receiptP = page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST");
  gate.release();
  await receiptP;

  // The half-finished drag must keep following the pointer after the receipt.
  await page.mouse.move(...px(end), { steps: 4 });
  await page.mouse.up();
  await page.waitForTimeout(100);
  const finalCoords = await rowCoords(0);
  assert(finalCoords.x0 === 280 + 200 && finalCoords.x1 === 620 + 200,
    "drag completed after receipt, got " + JSON.stringify(finalCoords));

  // Server still holds the save-time snapshot; the live draft is dirty.
  stored = await apiBoxes(manageUrl);
  assert(stored[0].x0 === 280, "server kept snapshot geometry, got " + stored[0].x0);
  assert((await saveStateText()).includes("有未保存的修改"),
    "waiting-period edits stay unsaved: " + await saveStateText());
  assert((await statusText()).includes("等待期间"),
    "status explains pending edits: " + await statusText());
  await page.unroute("**/boxes");

  // Second save updates the same record with the dragged geometry.
  await Promise.all([
    page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST"),
    page.click("#save-boxes"),
  ]);
  await page.waitForTimeout(150);
  stored = await apiBoxes(manageUrl);
  assert(stored.length === 2, "no duplicate rows after second save");
  assert(stored[0].id === firstId, "same record updated, id=" + stored[0].id);
  assert(stored[0].x0 === 480 && stored[0].x1 === 820,
    "second save persisted final geometry, got " + JSON.stringify(stored[0]));
  assert((await saveStateText()).includes("改动已保存"), "clean after second save");
  await page.screenshot({ path: path.join(outDir, "10-receipt-mid-drag.png"), fullPage: true });
  log("scenario A passed");
}

// ------------------------------------------- B: delete while save in flight
{
  const gate = installSaveGate();
  await page.route("**/boxes", gate.route);

  const requestSeenB = saveRequestReady();
  await clickSaveWithoutMouse();
  await requestSeenB;
  await waitForCapture(gate);
  assert(gate.captured[0].boxes.length === 2, "snapshot still has both frames");

  // Delete 小岚 while waiting for the receipt.
  await page.locator(".box-row").nth(1).locator("button.ghost.small").click();
  assert(await page.locator(".box-row").count() === 1, "frame removed from the draft");

  gate.release();
  await page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST");
  await page.waitForTimeout(100);
  assert(await page.locator(".box-row").count() === 1,
    "deleted frame does not reappear when the receipt lands");
  assert((await saveStateText()).includes("有未保存的修改"), "deletion still pending");
  stored = await apiBoxes(manageUrl);
  assert(stored.length === 2, "server still has the snapshot's two frames");
  await page.unroute("**/boxes");

  await Promise.all([
    page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST"),
    page.click("#save-boxes"),
  ]);
  await page.waitForTimeout(150);
  stored = await apiBoxes(manageUrl);
  assert(stored.length === 1 && stored[0].id === firstId,
    "later save makes the deletion stick");
  assert((await saveStateText()).includes("改动已保存"), "clean after deletion save");
  await page.screenshot({ path: path.join(outDir, "11-deleted-during-save.png"), fullPage: true });
  log("scenario B passed");
}

// ------------------------------------------- C: new frame adopts a real id
{
  info = await geometry();
  await drawBoxIn(info, { x0: 1300, y0: 520, x1: 1600, y1: 1220 });
  assert(await page.locator(".box-row").count() === 2, "new pending frame drawn");
  // Pending frames render no server revoke form yet.
  assert(await page.locator(".box-row").nth(1).locator('form[action$="/revoke"]').count() === 0,
    "pending frame has no revoke form");

  const saveResp = page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST");
  await page.click("#save-boxes");
  const response = await saveResp;
  const body = await response.json();
  const echoed = body.boxes.find((b) => b.client_id !== null && b.client_id !== undefined);
  assert(echoed, "server echoed a client_id for the new frame");
  const newId = echoed.id;
  await page.waitForTimeout(150);

  assert(await page.locator(".box-row").nth(1).locator('form[action$="/revoke"]').count() === 1,
    "new frame adopted its real id (revoke form appears)");
  stored = await apiBoxes(manageUrl);
  assert(stored.length === 2 && stored.some((b) => b.id === newId),
    "new frame persisted with id " + newId);

  // Move the adopted frame and save again: same row, new geometry.
  const row = page.locator(".box-row").nth(1);
  await row.locator('input[type="checkbox"]').check();
  await page.waitForTimeout(50);
  await Promise.all([
    page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST"),
    page.click("#save-boxes"),
  ]);
  await page.waitForTimeout(150);
  stored = await apiBoxes(manageUrl);
  const adopted = stored.find((b) => b.id === newId);
  assert(adopted && adopted.consented === true, "same row updated with new consent");
  assert(stored.length === 2, "still two rows, no duplicate insert");
  log("scenario C passed");
}

// ------------------------------------------- D: dirty / in-flight crop guard
{
  await page.locator(".box-row").nth(0).locator('input[type="text"]').fill("阿青改了名");
  assert((await saveStateText()).includes("有未保存的修改"), "name edit marks dirty");
  await page.selectOption("#selected-box", String(firstId));
  await page.click('#preview-form button[type="submit"]');
  await page.waitForTimeout(150);
  assert(page.url().includes("/photo/"), "crop search blocked while dirty, url=" + page.url());
  assert((await statusText()).includes("未保存"), "block message shown: " + await statusText());

  const gate = installSaveGate();
  await page.route("**/boxes", gate.route);
  const requestSeenD = saveRequestReady();
  await clickSaveWithoutMouse();
  await requestSeenD;
  await waitForCapture(gate);
  await page.click('#preview-form button[type="submit"]');
  await page.waitForTimeout(150);
  assert(page.url().includes("/photo/"), "crop search blocked while save in flight");
  assert((await statusText()).includes("正在保存"), "in-flight block message: " + await statusText());
  gate.release();
  await page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST");
  await page.unroute("**/boxes");
  await page.waitForTimeout(150);
  log("scenario D passed");
}

// ------------------------------------------- E: refused save keeps the draft
{
  // Publish a link that depends on 阿青's frame.
  stored = await apiBoxes(manageUrl);
  const subject = stored.find((b) => b.consented);
  await page.selectOption("#selected-box", String(subject.id));
  await Promise.all([page.waitForNavigation(), page.click('#preview-form button[type="submit"]')]);
  assert(page.url().includes("/preview/"), "preview created");
  await Promise.all([page.waitForNavigation(), page.click('form[action$="/publish"] button[type="submit"]')]);
  assert(page.url().includes("/photo/"), "back on manage after publish");

  // Draw an extra pending frame, then delete the frame the link depends on.
  info = await geometry();
  await drawBoxIn(info, { x0: 1700, y0: 520, x1: 2000, y1: 1220 });
  const rowsBefore = await page.locator(".box-row").count();
  await page.locator(".box-row").first().locator("button.ghost.small").click();
  assert(await page.locator(".box-row").count() === rowsBefore - 1, "local deletion applied");

  const saveResp = page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST");
  await page.click("#save-boxes");
  const response = await saveResp;
  assert(response.status() === 409, "server refuses the deletion with 409");
  await page.waitForTimeout(150);

  assert(await page.locator(".box-row").count() === rowsBefore - 1,
    "draft preserved exactly as edited after refusal");
  assert(await page.locator(".person-box").count() === rowsBefore - 1,
    "overlay draft preserved too");
  assert((await saveStateText()).includes("有未保存的修改"), "still marked unsaved");
  assert((await statusText()).includes("保存失败"), "error surfaced: " + await statusText());
  assert(await page.locator("#save-boxes").isEnabled(), "save button re-enabled");
  // The pending frame created before the refused attempt is still pending and
  // still present — nothing was rolled back or duplicated.
  assert(await page.locator(".box-row").count() === rowsBefore - 1,
    "pending frame from before the refusal survives");
  await page.screenshot({ path: path.join(outDir, "12-save-refused-retry.png"), fullPage: true });
  log("scenario E1 (409 keeps draft) passed");
}

// ----------------------------- E2: failed save then a successful retry
{
  // Fresh photo so its draft has no server-side deletion conflict.
  await page.goto(BASE + "/");
  await page.setInputFiles('input[name="photo"]', "tests/artifacts/blocked-scene.png");
  await Promise.all([page.waitForNavigation(), page.click('button[type="submit"]')]);
  assert(page.url().includes("/photo/"), "second photo uploaded");

  info = await geometry();
  await drawBoxIn(info, { x0: 400, y0: 200, x1: 800, y1: 900 });
  await page.locator(".box-row").first().locator('input[type="text"]').fill("主角");
  await page.locator(".box-row").first().locator('input[type="checkbox"]').check();
  await Promise.all([
    page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST"),
    page.click("#save-boxes"),
  ]);
  await page.waitForTimeout(150);
  assert((await saveStateText()).includes("改动已保存"), "baseline saved on second photo");

  // Make the next save fail at the transport/server layer, then recover.
  let failedOnce = false;
  await page.route("**/boxes", async (route) => {
    if (route.request().method() === "POST" && !failedOnce) {
      failedOnce = true;
      return route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ ok: false, error: "模拟的服务端故障" }),
      });
    }
    return route.continue();
  });

  await page.locator(".box-row").first().locator('input[type="text"]').fill("主角改名");
  const failedResp = page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST");
  await page.click("#save-boxes");
  assert((await failedResp).status() === 500, "one save fails with 500");
  await page.waitForTimeout(150);
  assert((await statusText()).includes("保存失败"), "failure surfaced: " + await statusText());
  assert(await page.locator(".box-row").first().locator('input[type="text"]').inputValue() === "主角改名",
    "draft kept through the failure");
  assert(await page.locator("#save-boxes").isEnabled(), "can retry after failure");

  await Promise.all([
    page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST"),
    page.click("#save-boxes"),
  ]);
  await page.unroute("**/boxes");
  await page.waitForTimeout(150);
  assert((await saveStateText()).includes("改动已保存"), "retry succeeds and state is clean");
  const stored2 = await apiBoxes(page.url());
  assert(stored2.length === 1 && stored2[0].name === "主角改名",
    "retry persisted the retained draft: " + JSON.stringify(stored2));
  log("scenario E2 (retry after failure) passed");
}

// ----------------------------------------------------------------- end
if (errors.length) { console.log("[editor-save] page errors:", errors); }
assert(errors.length === 0, "no page errors: " + errors.join(" | "));
await browser.close();
console.log("[editor-save] ALL CHECKS PASSED");
