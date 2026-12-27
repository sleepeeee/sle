// 用假網頁跑真正的 web_plugin.mjs，不開瀏覽器、不連網。由 `python deploy/deploy.py --self-check` 呼叫。
// 假網頁照 2026-12-28 看到的樣子演。網站真的改版時這裡仍會過，那只能靠實際部署發現。
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const timer = globalThis.setTimeout;
let clock = 0, round = 0, bad = 0;
Date.now = () => clock; // 等待用假時鐘，整份一秒內跑完
globalThis.setTimeout = (f, ms = 0) => { clock += ms; return timer(f, 0); };

const el = (text, attrs = {}, more = {}) => ({ innerText: text, disabled: false, getAttribute: (k) => attrs[k] ?? null, ...more });

// site：{ url, find(選擇器) → 元素陣列, click(目標), file(選擇器) }。紀錄在 log
async function go(site, op, make) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "web-plugin-"));
  const log = [];
  const s = { url: "", at: clock, ...make(log) };
  const page = {
    goto: async (u) => { s.url = u; s.at = clock; },
    url: async () => s.url,
    evaluate: async (f, arg) => f(arg),
    click: async (t) => {
      const [, css, name] = t.match(/^loc=(?:css:(.+)|role:\w+\[name='(.+)'\])$/);
      const hit = css ? s.find(css, s) : ["[role=menuitem]", "main button", "[role=dialog] button"].flatMap((q) => s.find(q, s)).filter((e) => e.innerText === name);
      if (hit.length !== 1 || hit[0].disabled) throw Error(`畫面上按不到 ${t}`);
      log.push(["按", css ?? name]);
      s.click?.(css ?? name, s);
    },
    setInputFiles: async (sel, files) => {
      if (s.find(sel, s).length !== 1) throw Error(`畫面上沒有 ${sel}`);
      log.push(["送檔", sel, s.url, files[0]]);
      s.file?.(s);
    },
    // 先開始等、再按下載，才接得到
    waitForEvent: () => new Promise((ok) => { s.download = () => ok({ saveAs: async (f) => log.push(["存檔", f]) }); }),
    screenshot: async () => log.push(["截圖"]),
  };
  globalThis.document = { querySelectorAll: (q) => s.find(q, s), querySelector: (q) => s.find(q, s)[0] ?? null };
  globalThis.createTaskSpace = async () => ({ page: () => page, finish: async () => log.push(["收分頁"]) });
  globalThis.REQ_URI = pathToFileURL(dir).href;
  fs.writeFileSync(path.join(dir, "req.json"), JSON.stringify({ site, op, name: site === "claude" ? "Sle" : "SLE", id: "p-1", file: "新版.zip" }));
  await import(new URL(`web_plugin.mjs?${++round}`, import.meta.url).href);
  const res = JSON.parse(fs.readFileSync(path.join(dir, "res.json"), "utf8"));
  fs.rmSync(dir, { recursive: true });
  return { res, log, did: (what) => log.filter((x) => x[0] === what), clicked: (t) => log.some((x) => x[0] === "按" && x[1] === t) };
}
const seen = new Set();
const t = (name, ok, r) => { r?.did("按").forEach((x) => seen.add(x[1])); console.log(ok ? "ok  " : "FAIL", `頁面：${name}`); if (!ok) { bad++; console.log("     ", JSON.stringify(r?.res), JSON.stringify(r?.log)); } };

// ---------- ChatGPT ----------
const link = (name, id, late = 0) => ({ late, e: el(`${name}\n說明`, { href: `/settings/plugins-settings/${id}?tab=1` }) });
const list = (...rows) => () => ({ find: (q, s) => q.startsWith("a[href") ? rows.filter((r) => clock - s.at >= r.late).map((r) => r.e) : [] });
let r = await go("chatgpt", "find", list(link("SLE", "plugins_a"), link("SLE Council Reviewer", "plugins_b")));
t("名稱要完全相同，編號不帶網址尾巴", r.res.ok && r.res.ids.join() === "plugins_a", r);
for (const late of [900, 1600]) {
  r = await go("chatgpt", "find", list(link("SLE", "plugins_a"), link("甲", "plugins_c", late), link("SLE", "plugins_b", 2500)));
  t(`清單 ${late} 毫秒還在變長就繼續等，第二個同名數得到`, r.res.ids?.length === 2, r);
}
r = await go("chatgpt", "find", list());
t("清單是空的（沒登入）：停下，不說成零個", !r.res.ok && r.did("截圖").length === 1 && !r.did("收分頁").length, r);

const BOX = "[role=dialog] input[type=file]";
const editor = (over = {}) => () => {
  let menu = false, box = false;
  return {
    find: (q) => q === "button[aria-label='更多動作']" ? [el("")] : q === "[role=menuitem]" ? (menu ? ["下載 ZIP", "上傳新版本", "刪除"].map((x) => el(x)) : [])
      : q === BOX ? (box ? [el("")] : []) : q === "[role=dialog]" ? (box ? [el("正在\n上傳")] : []) : [],
    click: (x, s) => { if (x.includes("更多動作")) menu = !over.noMenu; if (x === "下載 ZIP") s.download?.(); if (x === "上傳新版本") { box = true; if (over.jump) s.url = "https://chatgpt.com/plugins/別的/edit"; } },
    file: () => { if (!over.stuck) box = false; },
  };
};
r = await go("chatgpt", "push", editor());
t("換新版：在原外掛的編輯頁送一次檔", r.res.ok && !r.res.note && r.did("送檔").length === 1 && r.did("送檔")[0][1] === BOX && r.did("送檔")[0][2].endsWith("/plugins/p-1/edit") && r.did("送檔")[0][3] === "新版.zip", r);
r = await go("chatgpt", "push", editor({ jump: true }));
t("選檔前頁面跳走：不送檔，回報沒動到線上", !r.res.ok && r.res.sent === false && !r.did("送檔").length, r);
r = await go("chatgpt", "push", editor({ noMenu: true }));
t("選單打不開：回報沒動到線上", !r.res.ok && r.res.sent === false && !r.did("送檔").length, r);
r = await go("chatgpt", "push", editor({ stuck: true }));
t("送完視窗沒關：把視窗上的字帶回來", r.res.ok && r.res.note.includes("正在 上傳"), r);
r = await go("chatgpt", "pull", editor());
t("下載存到指定的檔", r.res.ok && r.did("存檔")[0]?.[1] === "新版.zip", r);

// ---------- Claude ----------
const mine = (n) => () => ({
  find: (q) => [...Array(n).fill("檢視 Sle"), "檢視 Sleep"].filter((x) => q.startsWith("[aria-label^=") || q === `[aria-label='${x}']`).map((x) => el("", { "aria-label": x })),
  click: (x, s) => { s.url = "https://claude.ai/plugins/id/plugin_0-A?x=1"; },
});
r = await go("claude", "find", mine(1));
t("Claude 剛好一個：回它的編號", r.res.ids?.join() === "plugin_0-A", r);
r = await go("claude", "find", mine(2));
t("Claude 有兩個同名：數得到，不點進去", r.res.ids?.length === 2 && !r.did("按").length, r);

r = await go("claude", "pull", () => {
  let menu = false;
  return {
    find: (q) => q === "button[aria-label='Sle 的更多選項']" ? [el("")] : q === "[role=menuitem]" && menu ? ["下載", "刪除"].map((x) => el(x)) : [],
    click: (x, s) => { if (x.includes("更多選項")) menu = true; if (x === "下載") s.download?.(); },
  };
});
t("Claude 下載存到指定的檔", r.res.ok && r.did("存檔")[0]?.[1] === "新版.zip", r);

const upload = (dialog) => () => {
  let open = false, file = false;
  return {
    find: (q) => q === "input[type=file]" ? [el("")] : q === "main button" ? [el("上傳", {}, { disabled: !file })] // 選了檔才能按
      : open && dialog ? (q === "[role=dialog] button" ? [el("取代"), el("取消")] : q.startsWith("[role=dialog],") ? [el(dialog)] : []) : [],
    click: (x, s) => { if (x === "上傳") open = true; if (x === "取代") s.url = "https://claude.ai/plugins/yours"; },
    file: () => { file = true; },
  };
};
r = await go("claude", "push", upload("要取代現有的外掛程式嗎？\n「Sle」已經存在"));
t("Claude 換新版：看到取代視窗才按取代", r.res.ok && r.did("送檔")[0]?.[3] === "新版.zip" && r.did("按").map((x) => x[1]).join() === "上傳,取代", r);
r = await go("claude", "push", upload("要取代現有的外掛程式嗎？\n「Other」已經存在"));
t("Claude 問的是別的外掛：不按取代，回報可能已送出", !r.res.ok && r.res.sent === true && !r.clicked("取代"), r);
r = await go("claude", "push", upload(""));
t("Claude 沒跳取代視窗：停下來", !r.res.ok && r.res.sent === true && !r.clicked("取代"), r);

const allowed = ["button[aria-label='更多動作']", "[aria-label='檢視 Sle']", "button[aria-label='Sle 的更多選項']", "下載", "下載 ZIP", "上傳新版本", "上傳", "取代"];
t(`整份只按過這些：${[...seen].join("、")}`, seen.size > 0 && [...seen].every((x) => allowed.includes(x)));
process.exitCode = bad ? 1 : 0;
