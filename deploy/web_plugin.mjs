// 操作 claude.ai 與 chatgpt.com 的外掛頁，只做三件事：find 數同名、pull 下載整包、push 換成新版。
// 不做判斷。能不能送、送對了沒，都由 deploy.py 決定。沒有「新建」和「刪除」。
// 由 deploy.py 以 `globalThis.REQ_URI='file:///…'; await import('file:///…/web_plugin.mjs')` 執行。
// 請求：<dir>/req.json；結果：<dir>/res.json。失敗時分頁留著，另存 screen.png，給代理打開看。
// 用假網頁跑這一份的檢查在 web_plugin.check.mjs，改這裡要一起看。
const fs = await import("node:fs/promises");
const { fileURLToPath } = await import("node:url");
const DIR = fileURLToPath(globalThis.REQ_URI);
const req = JSON.parse(await fs.readFile(`${DIR}/req.json`, "utf8"));
const task = await createTaskSpace(`SLE 部署 ${req.site} ${req.op} ${Date.now()}`);
const page = task.page("p1");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let sent = false; // 按下會改到線上的那一步之前才變 true。停在它之前就是沒動到線上

const until = async (what, look, seconds = 25) => {
  for (const end = Date.now() + seconds * 1000; Date.now() < end; await sleep(500)) {
    const got = await look();
    if (got) return got;
  }
  throw Error(`等不到：${what}`);
};
// 頁面剛畫好時按了沒反應，所以按到選單真的出現為止
const openMenu = async (button, item) => {
  await until(`選單「${item}」`, async () => {
    const has = () => page.evaluate((t) => [...document.querySelectorAll("[role=menuitem]")].some((e) => e.innerText.trim() === t), item);
    if (await has()) return true;
    if (!(await page.evaluate((b) => !!document.querySelector(b), button))) return false;
    await page.click(`loc=css:${button}`);
    await sleep(800);
    return has();
  });
};
const download = async (item) => {
  const wait = page.waitForEvent("download", { timeout: 40000 });
  await page.click(`loc=role:menuitem[name='${item}']`);
  await (await wait).saveAs(req.file);
  return {};
};
// 清單連續兩次一樣才算載完。look 要帶上清單總數，不然別的外掛還在冒出來時看不出來
const settled = async (what, look) => {
  let last = null;
  return until(what, async () => {
    await sleep(700); // 先等再看，看完馬上決定，不拿舊的結果放行
    const now = JSON.stringify(await look());
    const same = now === last && now !== "null";
    last = now;
    return same && JSON.parse(now);
  });
};

const SITES = {
  claude: {
    async find() {
      await page.goto("https://claude.ai/plugins/yours");
      const label = `檢視 ${req.name}`;
      // 頁上一個外掛都沒有就是還沒載入或沒登入，回 null 繼續等
      const { n } = await settled("您的外掛程式清單", () => page.evaluate((l) => {
        const all = [...document.querySelectorAll("[aria-label^='檢視 ']")].map((e) => e.getAttribute("aria-label"));
        return all.length ? { n: all.filter((x) => x === l).length, all: all.length } : null;
      }, label));
      if (n !== 1) return { ids: Array(n).fill("?") };
      await page.click(`loc=css:[aria-label='${label}']`);
      return { ids: [await until("外掛編號", async () => ((await page.url()).match(/\/plugins\/id\/(plugin_[\w-]+)/) || [])[1])] };
    },
    async pull() {
      await page.goto(`https://claude.ai/plugins/id/${req.id}`);
      await openMenu(`button[aria-label='${req.name} 的更多選項']`, "下載");
      return download("下載");
    },
    async push() {
      await page.goto("https://claude.ai/plugins/new/upload");
      await until("選檔的地方", () => page.evaluate(() => !!document.querySelector("input[type=file]")));
      await page.setInputFiles("input[type=file]", [req.file]);
      const ready = () => page.evaluate(() => [...document.querySelectorAll("main button")].some((b) => b.innerText.trim() === "上傳" && !b.disabled));
      await until("「上傳」可以按", ready);
      sent = true; // 名稱沒對上的話，這一步就會直接多建一個
      await page.click("loc=role:button[name='上傳']");
      await until("「要取代現有的外掛程式嗎」視窗", () => page.evaluate((n) => [...document.querySelectorAll("[role=dialog],[role=alertdialog]")]
        .some((d) => d.innerText.includes("要取代現有的外掛程式嗎") && d.innerText.includes(`「${n}」`)), req.name));
      await page.click("loc=role:button[name='取代']");
      await until("換完離開上傳頁", async () => !(await page.url()).endsWith("/upload"), 60);
      return {};
    },
  },
  chatgpt: {
    async find() {
      await page.goto("https://chatgpt.com/settings/plugins-settings");
      // 第一行是外掛名稱，要完全相同：只比開頭會把「SLE Council Reviewer」算進來
      const { ids } = await settled("外掛程式設定清單", () => page.evaluate((n) => {
        const all = [...document.querySelectorAll("a[href*='/plugins-settings/plugin']")];
        const mine = all.filter((a) => (a.innerText || "").trim().split("\n")[0].trim() === n);
        return all.length ? { ids: [...new Set(mine.map((a) => a.getAttribute("href").match(/plugins-settings\/([\w-]+)/)[1]))], all: all.length } : null;
      }, req.name));
      return { ids };
    },
    async pull() {
      await page.goto(`https://chatgpt.com/plugins/${req.id}/edit`);
      await openMenu("button[aria-label='更多動作']", "下載 ZIP");
      return download("下載 ZIP");
    },
    // 選檔就等於發布，沒有確認視窗，也不能取消（2026-12-28 實測）。呼叫前一切都要核對完
    async push() {
      await page.goto(`https://chatgpt.com/plugins/${req.id}/edit`);
      await openMenu("button[aria-label='更多動作']", "上傳新版本");
      await page.click("loc=role:menuitem[name='上傳新版本']");
      const box = "[role=dialog] input[type=file]";
      await until("上傳視窗", () => page.evaluate((b) => !!document.querySelector(b), box));
      if (!(await page.url()).endsWith(`/plugins/${req.id}/edit`)) throw Error("已經不在原外掛的編輯頁");
      sent = true;
      await page.setInputFiles(box, [req.file]);
      // 視窗可能一直停在「正在上傳」，其實已經發布。到時間就把視窗上的字帶回去，由 deploy.py 下載來看
      try {
        await until("上傳視窗關閉", () => page.evaluate((b) => !document.querySelector(b), box), 20);
        return {};
      } catch {
        return { note: `視窗還寫著：${String(await page.evaluate(() => document.querySelector("[role=dialog]")?.innerText || "")).replace(/\s+/g, " ").slice(0, 200)}` };
      }
    },
  },
};

let res;
try {
  res = { ok: true, ...(await SITES[req.site][req.op]()) };
} catch (e) {
  res = { ok: false, sent, error: String(e?.message ?? e).slice(0, 400) };
  try {
    res.url = await page.url();
    await page.screenshot({ path: `${DIR}/screen.png` });
    res.screen = `${DIR}/screen.png`;
  } catch {}
}
await fs.writeFile(`${DIR}/res.json`, JSON.stringify(res), "utf8");
if (res.ok) await task.finish({ keep: [] });
