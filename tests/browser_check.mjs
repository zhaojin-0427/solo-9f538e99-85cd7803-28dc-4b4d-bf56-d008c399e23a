import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const BASE = process.env.BASE_URL || "http://127.0.0.1:8000";
const outDir = path.resolve("tests/artifacts");
fs.mkdirSync(outDir, { recursive: true });

const log = (...args) => console.log("[browser]", ...args);

function assert(condition, message) {
  if (!condition) throw new Error("ASSERT FAILED: " + message);
}

const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1400, height: 1000 } });
const page = await context.newPage();
const errors = [];
page.on("pageerror", (err) => errors.push(String(err)));
page.on("console", (msg) => { if (msg.type() === "error") errors.push(msg.text()); });

// ---------------------------------------------------------------- upload
await page.goto(BASE + "/");
await page.setInputFiles('input[name="photo"]', "tests/artifacts/sample-group.png");
await Promise.all([page.waitForNavigation(), page.click('button[type="submit"]')]);
assert(page.url().includes("/photo/"), "redirected to manage page, got " + page.url());
const manageUrl = page.url();

async function geometry() {
  await page.waitForFunction(() => {
    const img = document.getElementById("photo-img");
    return img && img.complete && img.naturalWidth > 0;
  });
  // Bring the editable canvas to a known position so pointer targets are
  // inside the viewport and unaffected by card heights above it.
  await page.evaluate(() => {
    const host = document.getElementById("canvas-host");
    const y = host.getBoundingClientRect().top + window.scrollY - 90;
    window.scrollTo(0, Math.max(0, y));
  });
  await page.waitForTimeout(150);
  const info = await page.evaluate(() => {
    const img = document.getElementById("photo-img");
    const rect = img.getBoundingClientRect();
    return { naturalWidth: img.naturalWidth, naturalHeight: img.naturalHeight,
             left: rect.left, top: rect.top, width: rect.width, height: rect.height };
  });
  info.scale = info.width / info.naturalWidth;
  return info;
}

let imgInfo = await geometry();
log("image layout", JSON.stringify(imgInfo));
await page.screenshot({ path: path.join(outDir, "01-manage-empty.png"), fullPage: true });

// ---------------------------------------------------------- draw boxes
// Boxes in original-image pixels, matching figures in sample-group.png.
const people = [
  { name: "阿青", x0: 280, y0: 520, x1: 620, y1: 1220, consent: true },
  { name: "小岚", x0: 780, y0: 520, x1: 1120, y1: 1220, consent: true },
  { name: "阿蓝", x0: 1260, y0: 520, x1: 1600, y1: 1220, consent: false },
  { name: "老周", x0: 1740, y0: 520, x1: 2080, y1: 1220, consent: false },
  { name: "阿澄", x0: 2180, y0: 560, x1: 2350, y1: 1180, consent: false },
];

async function drawBox(person) {
  const info = await geometry();
  return drawBoxIn(info, person);
}

async function drawBoxIn(info, person) {
  const p = (x, y) => [info.left + x * info.scale, info.top + y * info.scale];
  const [sx, sy] = p(person.x0, person.y0);
  const [ex, ey] = p(person.x1, person.y1);
  await page.mouse.move(sx, sy);
  await page.mouse.down();
  await page.mouse.move(ex, ey, { steps: 8 });
  await page.mouse.up();
  await page.waitForTimeout(60);
}

for (const person of people) { await drawBox(person); }
let boxCount = await page.locator(".person-box").count();
assert(boxCount === people.length, `expected ${people.length} boxes, got ${boxCount}`);

for (let i = 0; i < people.length; i++) {
  const row = page.locator(".box-row").nth(i);
  await row.locator('input[type="text"]').fill(people[i].name);
  if (people[i].consent) { await row.locator('input[type="checkbox"]').check(); }
}
await page.screenshot({ path: path.join(outDir, "02-boxes-drawn.png"), fullPage: true });

// ---------------------------------------------------------------- save
await Promise.all([
  page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST"),
  page.click("#save-boxes"),
]);
await page.waitForTimeout(350);
const statusText = await page.locator("#status-notice").innerText();
assert(statusText.includes("已保存"), "save status reported, got: " + statusText);

// Read back what the server actually persisted.
const storedResp = await context.request.get(`${BASE}/api/photo/${manageUrl.split("/").pop()}/boxes`);
assert(storedResp.ok(), "GET boxes ok");
const stored = (await storedResp.json()).boxes;
log("stored boxes", JSON.stringify(stored));
assert(stored.length === people.length, "server kept all boxes");
for (const box of stored) {
  for (const field of ["x0", "y0", "x1", "y1"]) {
    assert(Number.isInteger(box[field]), `${field} is an integer`);
  }
}
assert(stored.find((b) => b.name === "阿青").consented, "阿青 consented on server");
assert(!stored.find((b) => b.name === "阿蓝").consented, "阿蓝 not consented on server");
await page.screenshot({ path: path.join(outDir, "03-boxes-saved.png"), fullPage: true });

// --------------------------------------------------- find crop + preview
const selected = stored.find((b) => b.name === "阿青");
await page.selectOption("#selected-box", String(selected.id));
await Promise.all([page.waitForNavigation(), page.click('#preview-form button[type="submit"]')]);
assert(page.url().includes("/preview/"), "on preview page, got " + page.url());
const previewKey = page.url().split("/").pop();
log("preview", page.url());

const previewMeta = await page.locator("dl.meta").innerText();
log("preview meta:\n" + previewMeta);
const cropCaption = await page.locator(".preview-figure figcaption").innerText();
log("crop caption:", cropCaption);
await page.screenshot({ path: path.join(outDir, "04-preview.png"), fullPage: true });

const previewPng = await context.request.get(`${BASE}/preview/${previewKey}.png`);
assert(previewPng.ok(), "preview PNG responds 200");
fs.writeFileSync(path.join(outDir, "preview.png"), await previewPng.body());
const dims = await page.evaluate(async (url) => {
  const img = new Image(); img.src = url; await img.decode();
  return { w: img.naturalWidth, h: img.naturalHeight };
}, `${BASE}/preview/${previewKey}.png`);
log("preview png size", JSON.stringify(dims));
assert(dims.w * 5 === dims.h * 4, "preview is exact 4:5");

// Largest allowed crop anchored on 阿青 (280..620) while avoiding unconsented
// 阿蓝 (x0=1260) is width 1260, height 1575, x=0, y=25 (centred on 阿青's
// vertical midpoint then clamped to the image's bottom edge).
assert(dims.w === 1260 && dims.h === 1575, `unexpected crop size ${dims.w}x${dims.h}`);
assert(cropCaption.includes("(0, 25)"), "crop origin is (0, 25): " + cropCaption);

// ---------------------------------------------------------------- publish
await Promise.all([page.waitForNavigation(), page.click('form[action$="/publish"] button[type="submit"]')]);
assert(page.url().includes("/photo/"), "back on manage page after publish");
const linkHref = await page.locator('#links a[href^="/s/"]').first().getAttribute("href");
assert(linkHref && linkHref.startsWith("/s/"), "fixed link present");
const linkKey = linkHref.split("/").pop();
log("published link", BASE + linkHref);
await page.screenshot({ path: path.join(outDir, "05-published.png"), fullPage: true });

const served = await context.request.get(`${BASE}${linkHref}`);
assert(served.status() === 200, "shared link serves 200, got " + served.status());
assert(served.headers()["content-type"].startsWith("image/png"), "shared link is PNG");
fs.writeFileSync(path.join(outDir, "served.png"), await served.body());
const servedDims = await page.evaluate(async (url) => {
  const img = new Image(); img.src = url; await img.decode();
  return { w: img.naturalWidth, h: img.naturalHeight };
}, `${BASE}${linkHref}`);
log("served dims", JSON.stringify(servedDims));
assert(servedDims.w * 5 === servedDims.h * 4, "served image is 4:5");

await page.goto(`${BASE}${linkHref}/view`);
assert(await page.locator("img").count() === 1, "shared view shows one image");
await page.screenshot({ path: path.join(outDir, "06-reader-view.png"), fullPage: true });

// Verify the served pixels really are a crop of the original: compare the
// centre of the served PNG against the same location in the source image.
const pixelCheck = await page.evaluate(async ({ linkKey, x, y }) => {
  function load(src) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = reject;
      img.src = src;
    });
  }
  const [servedImg, srcImg] = await Promise.all([
    load(`/s/${linkKey}`),
    load(document.querySelector("img") ? document.querySelector("img").src : ""),
  ]);
  const sample = (img, sx, sy) => {
    const canvas = document.createElement("canvas");
    canvas.width = 1; canvas.height = 1;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(img, sx, sy, 1, 1, 0, 0, 1, 1);
    return Array.from(ctx.getImageData(0, 0, 1, 1).data);
  };
  return {
    servedAtCropOrigin: sample(servedImg, 5, 5),
    sourceAtSameSpot: sample(srcImg, 5 + 0, 5 + 25),
    size: [servedImg.naturalWidth, servedImg.naturalHeight],
  };
}, { linkKey, x: 0, y: 25 });
log("pixel comparison", JSON.stringify(pixelCheck));
const close = (a, b) => a.every((v, i) => Math.abs(v - b[i]) <= 2);
assert(close(pixelCheck.servedAtCropOrigin, pixelCheck.sourceAtSameSpot),
  "served pixels match original at crop origin");

async function rowFor(name) {
  const index = await page.evaluate((personName) => {
    const inputs = [...document.querySelectorAll(".box-row input[type=text]")];
    return inputs.findIndex((input) => input.value === personName);
  }, name);
  assert(index >= 0, `found row for ${name}`);
  return page.locator(".box-row").nth(index);
}

// -------------------------------------------------- revoke inside crop
await page.goto(manageUrl);
const rowLan = await rowFor("小岚");
await Promise.all([
  page.waitForNavigation(),
  rowLan.locator('form[action$="/revoke"] button').click(),
]);
await page.waitForTimeout(200);
await page.screenshot({ path: path.join(outDir, "07-after-revoke.png"), fullPage: true });

const blocked = await context.request.get(`${BASE}${linkHref}`, { failOnStatusCode: false });
log("after revoke link status", blocked.status());
assert(blocked.status() === 410, "revoked crop stops serving with 410, got " + blocked.status());
assert((await blocked.text()).includes("停止供图"), "blocked body explains the stop");

const linkRowText = await page.locator("#links tbody tr").first().innerText();
log("link row after revoke:", linkRowText.replace(/\s+/g, " "));
assert(linkRowText.includes("停止供图"), "manage page flags link as stopped");

// ------------------------------------------------------- restore consent
const rowAgain = await rowFor("小岚");
await rowAgain.locator('input[type="checkbox"]').check();
await Promise.all([
  page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST"),
  page.click("#save-boxes"),
]);
const restored = await context.request.get(`${BASE}${linkHref}`, { failOnStatusCode: false });
log("after re-grant status", restored.status());
assert(restored.status() === 200, "re-granted crop serves again, got " + restored.status());

// ------------------------------------------------------- 20-person limit
await page.goto(manageUrl);
let guard = 0;
while ((await page.locator(".person-box").count()) < 20 && guard < 40) {
  const index = guard++;
  await drawBox({ x0: 40 + index * 120, y0: 1430, x1: 120 + index * 120, y1: 1540 });
}
const countNow = await page.locator(".person-box").count();
assert(countNow === 20, "box count capped at 20, got " + countNow);
await drawBox({ x0: 2260, y0: 1430, x1: 2340, y1: 1500 });
await page.waitForTimeout(150);
log("count after cap draw", await page.locator(".person-box").count());
const capNotice = await page.locator("#status-notice").innerText();
log("cap notice:", capNotice);
assert(capNotice.includes("20"), "cap message mentions 20");
assert(await page.locator(".person-box").count() === 20, "still 20 boxes");
await page.screenshot({ path: path.join(outDir, "08-box-cap.png"), fullPage: true });

// ------------------------------------- contradictory consent: no crop fits
// Reset to a clean photo: one consented person hemmed in by unconsented
// people so that no crop can keep the subject and avoid every revoked pixel.
await page.goto(BASE + "/");
await page.setInputFiles('input[name="photo"]', "tests/artifacts/blocked-scene.png");
await Promise.all([page.waitForNavigation(), page.click('button[type="submit"]')]);
const blockedManage = page.url();
await page.waitForFunction(() => {
  const img = document.getElementById("photo-img");
  return img && img.complete && img.naturalWidth > 0;
});
await page.waitForTimeout(200);
const blockedPeople = [
  { name: "主角", x0: 400, y0: 200, x1: 800, y1: 900, consent: true },
  { name: "左挡", x0: 0, y0: 0, x1: 360, y1: 1000, consent: false },
  { name: "右挡", x0: 840, y0: 0, x1: 1200, y1: 1000, consent: false },
];
const imForBlocked = await geometry();
for (const person of blockedPeople) { await drawBoxIn(imForBlocked, person); }
for (let i = 0; i < blockedPeople.length; i++) {
  const row = page.locator(".box-row").nth(i);
  await row.locator('input[type="text"]').fill(blockedPeople[i].name);
  if (blockedPeople[i].consent) { await row.locator('input[type="checkbox"]').check(); }
}
await Promise.all([
  page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST"),
  page.click("#save-boxes"),
]);
const blockedStored = await page.evaluate(async (url) => {
  const res = await fetch(url.replace("/photo/", "/api/photo/") + "/boxes");
  return (await res.json()).boxes;
}, blockedManage);
const subject = blockedStored.find((b) => b.name === "主角");
await page.selectOption("#selected-box", String(subject.id));
await Promise.all([page.waitForNavigation(), page.click('#preview-form button[type="submit"]')]);
const noFitText = await page.locator(".flashes").innerText();
log("no-fit message:", noFitText.replace(/\s+/g, " "));
assert(noFitText.includes("放不下"), "page explains that no crop fits");
assert(page.url().includes("/photo/"), "stays on the editor, no preview created");
await page.screenshot({ path: path.join(outDir, "09-no-fit.png"), fullPage: true });

// ----------------------------------------------------------------- end
if (errors.length) { console.log("[browser] page errors:", errors); }
assert(errors.length === 0, "no page errors: " + errors.join(" | "));
await browser.close();
console.log("[browser] ALL CHECKS PASSED");
