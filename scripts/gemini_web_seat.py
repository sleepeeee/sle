#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gemini Web Council seat, using only the ordinary logged-in Ego Lite UI.

This adapter has its own wire format (sle-council-gemini/v1). It shares the
provider-neutral state, log, locking, and command lifecycle with other web seats.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import web_seat_core as core
import chatgpt_seat as _fmt  # 格式類白名單與 baseline 比對與 ChatGPT 席共用同一份實作（不複製第二份清單）

SEAT = "gemini_web"
SOURCE = "gemini-web"
PROTOCOL = "sle-council-gemini/v1"
TASKSPACE_NAME = "SLE Adaptive Council & Research Continuity - Gemini verification"
GEMINI_URL = "https://gemini.google.com/app"
DID = re.compile(r"[A-Za-z0-9_.-]{8,64}")
SHA40 = re.compile(r"[0-9a-f]{40}")
VALID_WORK = {"review", "drift_hunt", "drift-hunt", "muse"}
TRANSIENT = re.compile(r"^(ego_timeout|ego_unresponsive|ego_no_output|gemini_ui_error)")
DEFAULT_TIMEOUT_MIN = 90
MAX_REPORT_CHARS = 2_000_000
MAX_INPUT_BYTES = 1_500_000


class SeatError(Exception):
    """Caller error: invalid inputs or state transition."""


class SeatEnvError(SeatError):
    """Transport, local environment, or persisted state failure."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(value):
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


# 研究席只核對對話中的發話者、原題、順序與完成控制項，不檢查回答措辭。
_RESEARCH_TURN = r'''({prompt, conversation, engineering}) => {
  // 實測 2026-12-17 改版：題目／回覆從 <user-query>／<model-response> 元素改成 section[data-test-id=…]；新舊都認。
  const kind = e => e?.localName === "user-query" || e?.getAttribute?.("data-test-id") === "user-query" ? "q"
    : e?.localName === "model-response" || e?.getAttribute?.("data-test-id") === "model-response" ? "a" : "";
  const turns = [...document.querySelectorAll("user-query, model-response, [data-test-id=user-query], [data-test-id=model-response]")];
  const [question, answer] = turns;
  if (kind(question) !== "q" || (answer && kind(answer) !== "a")) return false;
  const replyText = () => answer.querySelector("message-content, [data-model-response-turn-id]")?.innerText || "";
  const editorEmpty = () => { const e = document.querySelector('[contenteditable="true"]'); return !!e && !(e.innerText || "").trim(); };
  // 第一則回覆寫完：全頁無停止鍵、該節點不 busy、該節點有複製鈕。
  // 新版有 data-turn-status（settled＝寫完）就以它為準；舊版看複製鈕。
  const firstDone = () => location.href === conversation && !!answer &&
    !document.querySelector('button[aria-label*="停止"], button[aria-label*="Stop"]') && answer.getAttribute("aria-busy") !== "true" && !answer.querySelector('[aria-busy="true"]') &&
    (answer.hasAttribute?.("data-turn-status") ? answer.getAttribute("data-turn-status") === "settled"
      : !!answer.querySelector('button[data-test-id="copy-response-button"], message-actions button[aria-label*="複製"], message-actions button[aria-label*="Copy"]'));
  // 工程審查（2026-12-16 使用者定案）：身分只看網址、完成只看第一則回覆停止生成，不比題目內容。
  // 題目比對換一種排版就收不到（同日卡兩次：讀 47、29 次）；多輪等差異由收件附註交主代理看。派發前已確認是新對話，第一則就是本派發的。
  if (engineering) return conversation ? (firstDone() ? replyText() : false) : editorEmpty();
  // 研究派發照舊：單一問答、畫面題目與送出原文逐字相符（朗讀摘要標籤除外）。
  if (turns.length > 2 || !prompt) return false;
  const normalize = text => text.replace(/\r\n?/g, "\n").trim();
  const query = question.querySelector(".query-text, [data-testid=user-prompt-content]") || question;
  if (normalize(query.innerText || "") !== normalize(prompt)) {
    if ([...(query.childNodes || [])].some(n => n.nodeType === 3 && n.textContent.trim())) return false;
    const lines = [];
    for (const node of query.children || []) {
      if (node.matches("h5.screen-reader-user-query-label")) continue;
      if (!node.matches("p.query-text-line")) return false;
      lines.push(node.textContent);
    }
    const expected = normalize(prompt).split("\n");
    if (!lines.length || lines.length !== expected.length || lines.some((line, i) => line !== expected[i])) return false;
  }
  if (!conversation) return editorEmpty();
  return firstDone() ? replyText() : false;
}'''


# 額度用盡頁判斷：樣式沿用 web-consult 的 gemini_page.mjs（已達…上限、用量…上限、reached your … limit、upgrade to continue；
# shortcut: 文字樣式未實測，只能驗「不誤判」）。只在新對話的空白頁比對，對話內容裡的同樣字不算額度頁。
_QUOTA_PAGE = r'''({url, text, hasTurns}) => /^https:\/\/gemini\.google\.com\/app\/?(\?.*)?$/.test(url) && !hasTurns &&
  /已達.{0,12}上限|用量.{0,6}上限|reached your .{0,20}limit|upgrade to continue/i.test(text)'''


# Runs inside Ego Lite's documented Node runtime. It touches only the visible
# Gemini page through TaskSpace/Page APIs; it does not call Gemini APIs or inspect
# browser storage, cookies, or network traffic.
_EGO_JS = r'''import fs from "node:fs/promises";
const p = JSON.parse(Buffer.from("__PAYLOAD_B64__", "base64").toString("utf8"));
// 依序試候選模式（design D1／D3）。回傳 {model, effort}＝選單 aria-checked 核對到的值（不讀挑選器 aria-label，實測它是「Neon 高」）。
// 全部候選都不可用才丟 model_unavailable；點選後核對失敗或付費對話框關不掉丟 model_unverified，不試下一個。絕不點「升級」。
async function selectGemini(page, {models, effort, effort_explicit: effortExplicit}) {
  // 實測 2026-12-17 改版：aria-label 從「開啟模式挑選器，目前為「X」模式」變成「所選模型：X」；新舊都認。
  const picker = 'button[data-test-id="bard-mode-menu-button"], button[aria-label*="開啟模式挑選器"], button[aria-label^="所選模型"]';
  // 僅接受模型列的標籤欄，無法確認結構時不猜。
  const modelRow = (target = null) => page.evaluate(name => {
    const menu = document.querySelector('[role=menuitemradio]')?.closest('[role=menu], .cdk-overlay-pane');
    const rows = [...(menu?.querySelectorAll('[role=menuitemradio]') || [])].map(el => {
      const lines = el.innerText.split("\n").map(x => x.trim()).filter(x => x && x !== "check_small");
      const locked = el.disabled || el.getAttribute("aria-disabled") === "true" || lines.includes("lock") ||
        [...el.querySelectorAll("mat-icon, .material-symbols-outlined, [data-mat-icon-name], [aria-label]")].some(i =>
          [i.textContent.trim(), i.getAttribute("data-mat-icon-name"), i.getAttribute("aria-label")].some(x => /^(lock|locked|鎖定|上鎖)$/i.test(x)));
      const auto = ["自動", "Auto"].includes(lines[0]);
      const raw = auto ? lines[0] : lines.length === 2 || (lines.length === 3 && ["全新","New"].includes(lines[1])) ? lines.at(-1) : null;
      // 實測 2026-12-23：中文介面把 Hydrogen 譯成「氦」，Neon 仍是英文。
      const label = {"氦":"Hydrogen", "氖":"Neon", "碳":"Carbon"}[raw] || raw;
      // 只認已核對的描述在前、標籤在後的版型。未知英文雙行可能是反序。
      const knownOrder = auto || /[\u3400-\u9fff]/.test(lines[0]) || lines[0] === "Deep analysis";
      const valid = knownOrder && !locked && !["低","中等","高","Low","Medium","High"].includes(lines[0]) &&
        label && !["Low","Medium","High","lock"].includes(label) && (auto || /^[A-Za-z0-9][A-Za-z0-9. -]{0,63}$/.test(label));
      return {el, label:valid ? label : null, checked:el.getAttribute("aria-checked") === "true"};
    });
    const hits = rows.filter(r => name === null ? r.checked : r.label === name);
    if (hits.length !== 1 || !hits[0].label || rows.filter(r => r.label === hits[0].label).length !== 1) return null;
    if (name !== null && !hits[0].checked) hits[0].el.click();
    return hits[0].label;
  }, target);
  const checkedLevel = () => page.evaluate(() => {
    const labels = [...document.querySelectorAll('[role=menuitemradio][aria-checked=true]')]
      .map(e => e.innerText.split("\n").map(x => x.trim()).find(x => x && x !== "check_small"))
      .filter(x => ["低", "中等", "高"].includes(x));
    return labels.length === 1 ? labels[0] : null;
  });
  const LEVELS = {"低":"low", "中等":"medium", "高":"high"};
  // 實測 2026-12-17 改版：已勾選項目的第一行是圖示名 check_small（全小寫英文＋底線），比對文字時略過這類圖示行。
  const openMenu = async () => {
    await page.click(picker, {timeout:15000});
    await page.waitForSelector('[role=menuitemradio][aria-checked=true]', {timeout:5000});
  };
  // 關完要等選單真的卸載，下一個候選的 openMenu 才不會讀到正在淡出的舊選單。
  const closeMenu = async () => {
    await page.keyboard.press("Escape"); await page.keyboard.press("Escape");
    await page.waitForFunction(() => !document.querySelector('[role=menuitemradio]'), null, {timeout:2000}).catch(() => {});
  };
  // 只看模式選單本身，不看整頁：對話內容或側欄標題也可能出現「思考程度」。
  const hasEffortMenu = () => page.evaluate(() => {
    const menu = document.querySelector('[role=menuitemradio]')?.closest('[role=menu], .cdk-overlay-pane');
    return !!menu && (menu.innerText || "").includes("思考程度");
  });
  // 點開子選單後等強度項目掛上再讀（page.evaluate 不會自動等待）。
  // 實測 2026-12-16：「思考程度」是模式選單（role=menu）裡的 role=menuitem；只在該選單內找、恰好一個才點。
  const openEffort = async () => {
    const hit = await page.evaluate(() => {
      const menu = document.querySelector('[role=menuitemradio]')?.closest('[role=menu], .cdk-overlay-pane');
      const items = [...(menu?.querySelectorAll('[role=menuitem]') || [])].filter(e => (e.innerText || "").split("\n")[0].trim() === "思考程度");
      if (items.length !== 1) return false;
      items[0].click(); return true;
    });
    if (!hit) throw Error("effort_menu_not_found");
    await page.waitForFunction(() => [...document.querySelectorAll('[role=menuitemradio]')].some(e => ["低", "中等", "高"].includes(e.innerText.split("\n").map(x => x.trim()).find(x => x && !/^[a-z_]+$/.test(x)))), null, {timeout:2000}).catch(() => {});
  };
  const upgradeDialog = () => page.evaluate(() => [...document.querySelectorAll('[role=dialog]')]
    .some(d => [...d.querySelectorAll("button")].some(b => b.innerText.includes("升級"))));
  const dismissUpgrade = async () => {
    await page.evaluate(() => {
      const d = [...document.querySelectorAll('[role=dialog]')].find(x => [...x.querySelectorAll("button")].some(b => b.innerText.includes("升級")));
      [...(d?.querySelectorAll("button") || [])].find(b => b.innerText.includes("暫時不要"))?.click();
    });
    await page.waitForTimeout(600);
    if (await upgradeDialog()) { await page.keyboard.press("Escape"); await page.waitForTimeout(600); }
    if (await upgradeDialog()) throw Error("model_unverified");
  };
  for (const model of models.length ? models : [null]) {
    await openMenu();
    if (model !== null && await modelRow() !== model) {
      if (!await modelRow(model)) { await closeMenu(); continue; }
      await page.waitForTimeout(800);
      if (await upgradeDialog()) { await dismissUpgrade(); continue; }  // 點下去才跳付費解鎖框：關掉，視為此候選不可用
      await openMenu();
    }
    const seenModel = await modelRow();
    if (model !== null && seenModel !== model) throw Error("model_unverified");
    let level = null, seenEffort = null;
    if (effort) {
      let supported = await hasEffortMenu();
      if (supported) {
        level = {low:"低", medium:"中等", high:"高"}[effort];
        await openEffort();
        supported = await page.evaluate(v => [...document.querySelectorAll('[role=menuitemradio]')].some(e => e.innerText.split("\n").map(x => x.trim()).find(x => x && !/^[a-z_]+$/.test(x)) === v), level);
      }
      if (!supported) {
        if (effortExplicit) { await closeMenu(); continue; }  // 呼叫端明確要求的強度此模式沒有：換下一個候選
        level = null;  // 偏好檔來的強度：不設，effort 記 null
      }
    }
    if (level) {
      if (await checkedLevel() !== level) {
        const label = {low:"低 快速高效", medium:"中等 適中", high:"高 詳盡"}[effort];
        await page.click('loc=role:menuitemradio[name="' + label + '"]');
        await closeMenu();  // 點強度後舊選單可能還在淡出：先等它卸載再重開
        await openMenu();
        await openEffort();
      }
      await page.waitForFunction(value => [...document.querySelectorAll('[role=menuitemradio][aria-checked=true]')].some(e => e.innerText.split("\n").map(x => x.trim()).find(x => x && !/^[a-z_]+$/.test(x)) === value), level, {timeout:3000});
      if (await checkedLevel() !== level || (model !== null && await modelRow() !== model)) throw Error("model_or_effort_mismatch");
      seenEffort = LEVELS[level];
    } else if (!effort && await hasEffortMenu()) {
      try { await openEffort(); seenEffort = LEVELS[await checkedLevel()] ?? null; } catch {}  // 只讀不動；讀不到記 null
    }
    await closeMenu();
    return {model: seenModel, effort: seenEffort};
  }
  throw Error("model_unavailable");
}
const researchTurn = __RESEARCH_TURN__;
const quotaPage = __QUOTA_PAGE__;
// 同一段文字連讀四次都沒變才算寫完；離開原對話或時間到還沒寫完回 null。
const readTurn = async (page, until) => {
  let prev = "", stable = 0;
  do {
    if (await page.url() !== p.conv_url) return null;
    const reply = await page.evaluate(researchTurn, {prompt:p.prompt, conversation:p.conv_url, engineering:p.engineering});
    stable = reply && reply.trim() && reply === prev ? stable + 1 : 0;
    prev = reply;
    if (stable >= 3) return reply;
    if (Date.now() < until) await page.waitForTimeout(1200);
  } while (Date.now() <= until);
  return null;
};
const emit = (value) => console.log("SLE_RESULT:" + Buffer.from(JSON.stringify(value), "utf8").toString("base64"));
{
let task, page, opened, picked;  // picked 放外層：送出後任何例外都能帶回已核對的模式
let editing = false;
let entered = false;  // 派發按下 Enter 之前的任何例外都證明沒送出（2026-12-17：找不到新對話按鈕被當成送達不明，卡住不換席）
// 收件自己開的臨時頁：所有收件出口（成功、待收、例外）都關，免得每次輪詢多佔一頁。登入／真人驗證交給使用者的出口不走這裡。
const closeTemp = async () => { if (["collect", "probe"].includes(p.action) && opened) { try { await opened.close(); } catch {} } };
const fail = (status, error, extra={}) => emit({status, error, taskspace_id:task?.spaceId, page:page?.label, ...extra});
// 本次派發自己開、確定沒送出任何字的空白頁：結束前關掉，不佔 TaskSpace 分頁額度。
// 先清空輸入框：實測 2026-12-15 有未送出的派發全文殘留在別處的 Gemini 輸入框，被後來的送件一起送出（來源未定）。
// 結果已先 emit；最多等 10 s，卡住的分頁不得拖到 Python 逾時、把「確定沒送出」翻成「可能已送出」。
const discard = async () => {
  if (p.action !== "dispatch" || !opened) return;
  await Promise.race([(async () => {
    if (editing) try { await opened.focus('loc=role:textbox[name*="Gemini"]'); await opened.keyboard.press("Control+a"); await opened.keyboard.press("Delete"); } catch {}
    try { await opened.close(); } catch {}
  })(), new Promise((done) => setTimeout(done, 10000))]);
};
async function openPage() {
  page = undefined;
  try { return opened = await task.newPage(); }
  catch (e) {
    // Only this call site proves the dispatch has not touched the editor.
    const error = String(e?.message || e).slice(0,300);
    if (p.action !== "dispatch") throw e;
    fail("error", error, {stage:"pre_input", operation:"new_page",
      reason:/\bPage budget reached\b/i.test(error) ? "web_page_budget_exhausted" : "page_creation_failed"});
    process.exit(0);
  }
}
try {
  const entries = await listTaskSpaces();
  let entry = entries.find((x) => x.name === p.taskspace);
  if (!entry && p.create_space) task = await taskSpace(p.taskspace);
  else if (!entry) { fail("error", "taskspace_missing"); process.exit(0); }
  else if (entry.ownership === "user") task = await claimTaskSpace(entry.id);
  else task = await taskSpace(entry.id);
  let pages = await task.pages();
  if (p.action === "close") {
    // 只關仍停在本派發對話網址的分頁；標籤可能被重用，裸 /app 認不出是誰的，一律保留。
    const target = pages.find((x) => x.label === p.page_label);
    const own = !!target && /^https:\/\/gemini\.google\.com\/app\/[\w-]{6,}$/.test(p.conv_url || "") && await target.url() === p.conv_url;
    if (own) await target.close();
    emit({status: own ? "closed" : "kept"}); process.exit(0);
  }
  // 並行派發不得導走別人的待收件頁。
  // probe 也自開一頁、用完關閉：不借用既有分頁（可能正顯示別的待收對話）。
  page = p.new_page || (entry && (p.action === "dispatch" || p.action === "probe")) ? await openPage() : pages.find((x) => x.label === p.page_label);
  if (p.recover_space) {
    // 僅回到原工作區與頁籤，不能改用第一個分頁或把裸 /app 當作對話。
    if (!page || task.spaceId !== p.recover_space) { fail("pending","original_page_missing"); process.exit(0); }
    const current = await page.url();
    if (!/^https:\/\/gemini\.google\.com\/app\/[\w-]{6,}$/.test(current)) { fail("pending","waiting_for_url"); process.exit(0); }
    p.conv_url = current;
  }
  // 實測 2026-12-16：原收件頁被關後借用 pages[0] 會把別的派發的分頁導走。原頁不在、或同名標籤已被重用到別的網址時，
  // 收件與補件改開自己的新頁：收件頁收完關掉（closeTemp），補件頁留著當之後的對話頁。
  const ownConv = ["collect", "supplement"].includes(p.action) && !p.recover_space && /^https:\/\/gemini\.google\.com\/app\/[\w-]{6,}$/.test(p.conv_url || "");
  if (ownConv && (!page || await page.url() !== p.conv_url)) page = await openPage();
  if (!page) page = pages[0] || await openPage();
  let url = await page.url();
  if (!url || !url.startsWith("https://gemini.google.com/")) {
    await page.goto(p.url || "https://gemini.google.com/app", {timeout: 30000});
    url = await page.url();
  }
  let inspect = async () => {
    const current = await page.url();
    const title = await page.title();
    const text = await page.evaluate(() => (document.body?.innerText || "").slice(-120000));
    const snap = await page.snapshot();
    const low = (p.native && p.action === "collect" ? current : current + "\n" + title + "\n" + text).toLowerCase();
    if (/accounts\.google\.com\/servicelogin|sign in to continue|登入以繼續|要求登入/.test(low)) return {status:"login_required", url:current, title};
    if (/captcha|人機驗證|驗證你是人類|unusual traffic|verify you are human/.test(low)) return {status:"human_verification", url:current, title};
    const model = (snap.match(/目前為「([^」\n]+)」/) || snap.match(/所選模型[：:]\s*([^"\]\n]+)/) || [])[1]?.trim() || "";  // 模式挑選器的 aria-label：「開啟模式挑選器，目前為「X」模式」；取不到就空字串（reviewer.model 不猜）
    const input = /textfield|textbox/.test(snap) && /Gemini|prompt|提示詞/i.test(snap);
    if (["dispatch", "probe"].includes(p.action) && quotaPage({url: current, text, hasTurns: await page.evaluate(() => !!document.querySelector("user-query, model-response, [data-test-id=user-query], [data-test-id=model-response]"))}))
      return {status:"quota_exhausted", url:current, title};
    return {status: input ? "ready" : "ui_unavailable", url:current, title, model, snapshot:snap};
  };
  // 裸的 /app（送出瞬間網址還沒變成 /app/<對話 id>）不是對話網址：不能據此導航，否則會跳去一個空白新對話。
  const convTarget = !!p.conv_url && !/^https:\/\/gemini\.google\.com\/app\/?$/.test(p.conv_url);
  let probe;
  try { probe = await inspect(); }
  catch (e) {
    // 實測 2026-12-01：分頁 renderer 卡死時 evaluate 逾時，之後每次探測都會挑到它。關掉自己的卡死分頁、換新分頁重試一次。
    if (p.recover_space || !/did not answer|timed out|renderer/i.test(String(e?.message || e))) throw e;
    try { await page.close(); } catch {}
    page = await openPage();
    await page.goto(p.url || "https://gemini.google.com/app", {timeout: 30000});
    url = await page.url();  // 換頁後以新頁網址為準，後面才會依 conv_url 導回原對話
    probe = await inspect();
  }
  if (probe.status === "login_required" || probe.status === "human_verification") await task.handOff();
  if (p.action === "probe") {
    emit({ ...probe, taskspace_id: task.spaceId, page: page.label });
    if (!["login_required", "human_verification"].includes(probe.status)) await closeTemp();  // 登入／人機驗證的頁交給使用者，不關
    process.exit(0);
  }
  if (probe.status !== "ready") {
    emit({...probe, taskspace_id:task.spaceId,page:page.label});
    if (["ui_unavailable", "quota_exhausted"].includes(probe.status)) await discard();  // 登入／人機驗證要把頁交給使用者，不關
    process.exit(0);
  }
  if (p.action === "dispatch" || p.action === "supplement") {
    if (p.action === "supplement" && convTarget && url !== p.conv_url) {
      if (!p.conv_url.startsWith("https://gemini.google.com/")) { emit({status:"error",error:"invalid_conversation_url"}); process.exit(0); }
      await page.goto(p.conv_url, {timeout:30000});
    }
    // 派發一定要在空白新對話：網址不是裸 /app（已有對話 id）就導回 /app。實測 2026-12-01：舊對話頁的整頁文字也含 "Ask Gemini"（輸入框標籤），
    // 只看文字會誤判成已在新對話，結果後面的派發全接在同一個對話裡（context_id 相同、回程混在一起、被判重複報告）。
    if (p.action === "dispatch" && !/^https:\/\/gemini\.google\.com\/app\/?(\?.*)?$/.test(await page.url())) {
      await page.goto("https://gemini.google.com/app", {timeout: 30000});
    }
    // 實測 2026-12-17：首頁問候語與「新對話」連結的文字、aria-label 都改版過（舊選擇器 a[aria-label="新對話"] 找到 0 個）。
    // 改看結構：裸 /app 且頁上沒有任何對話紀錄＝空白新對話；不是就再導一次 /app，仍不是就判無法確認（沒碰輸入框，確定沒送出）。
    const fresh = async () => /^https:\/\/gemini\.google\.com\/app\/?(\?.*)?$/.test(await page.url())
      && !(await page.evaluate(() => !!document.querySelector("user-query, model-response, [data-test-id=user-query], [data-test-id=model-response]")));
    if (p.action === "dispatch" && !(await fresh())) {
      await page.goto("https://gemini.google.com/app", {timeout: 30000});
      await page.waitForTimeout(2000);
      if (!(await fresh())) { emit({status:"error",error:"cannot_confirm_new_chat",taskspace_id:task.spaceId,page:page.label}); await discard(); process.exit(0); }
    }
    if (p.native && (!/^https:\/\/gemini\.google\.com\/app\/?(\?.*)?$/.test(await page.url()) ||
        await page.evaluate(() => !!document.querySelector("user-query, model-response, [data-test-id=user-query], [data-test-id=model-response]")))) {
      fail("error","cannot_confirm_new_chat"); await discard(); process.exit(0);
    }
    const filenames = (p.upload || []).map(x => x.split(/[\\/]/).pop()).sort();
    const guardComposer = async (expected="", names=[]) => {
      const ready = await page.evaluate(({expected, names}) => {
        const visible = e => e.getClientRects().length > 0;
        const editors = [...document.querySelectorAll('[contenteditable=true]')].filter(visible);
        const normalize = s => s.replace(/\s+/g," ").trim();
        const form = editors[0]?.closest("form");
        if (!form) return false;
        const tiles = [...form.querySelectorAll('[data-test-id="attachment-tile"]')];
        const entries = [...form.querySelectorAll('ul[aria-label="附加檔案"] > *, ul[aria-label="Attachments"] > *')];
        const buttons = [...form.querySelectorAll('button[aria-label]')].filter(b => /^(移除|Remove)/i.test(b.getAttribute("aria-label")));
        if (tiles.length !== names.length || entries.length !== names.length ||
            !entries.every(item => tiles.filter(tile => item.contains(tile)).length === 1) ||
            !tiles.every(tile => buttons.filter(b => tile.contains(b)).length === 1)) return false;
        const chips = buttons.map(b => b.getAttribute("aria-label"));
        const files = [...document.querySelectorAll('input[type=file]')].flatMap(e => [...e.files].map(f=>f.name)).sort();
        return editors.length === 1 && normalize(editors[0].innerText) === normalize(expected) &&
          ![...document.querySelectorAll('[role=dialog],[role=menu],[role=menuitemradio],[aria-modal=true]')].some(visible) &&
          chips.length === names.length && new Set(names).size === names.length &&
          names.every(n => chips.includes("移除「"+n+"」") || chips.includes("Remove file "+n)) &&
          (!files.length || JSON.stringify(files) === JSON.stringify(names));
      }, {expected, names}).catch(() => false);
      if (!ready || (p.action === "dispatch" && !await fresh().catch(() => false))) {
        fail("error","unsafe_composer",{stage:"pre_input",block_fallback:true});
        process.exit(0);
      }
    };
    await guardComposer();
    if (p.select && !p.select.current) {
      try {
        picked = await selectGemini(page, p.select);
      } catch (e) {
        const reason = e.message === "model_unavailable" ? "web_model_unavailable" : "web_model_unverified";
        if (p.action !== "dispatch" || (p.select.models.length && !p.select.prefer)) {
          fail("error", reason + ":" + (reason === "web_model_unavailable" ? "model_unavailable" : "selection_failed"), {stage:"pre_input",block_fallback:true});
          await discard(); process.exit(0);
        }
        for (const _ of [1, 2]) await page.keyboard.press("Escape").catch(() => {});
        picked = {model:null, effort:null, deviation:reason};
      }
    }
    await guardComposer();
    const box = 'loc=role:textbox[name*="Gemini"]';
    // 附件用頁面內建的多檔上傳框（實測 2026-12-17：.md、.diff 都收，附上後出現「移除「檔名」」鈕）。還沒按 Enter，失敗可證明沒送出。
    // 空白檢查後不再清除草稿，僅清理自己貼入的內容。
    if (p.upload?.length) {
      try {
        await page.setInputFiles('input[type=file][multiple]:not([accept])', p.upload);
        const names = p.upload.map((x) => x.split(/[\\/]/).pop());
        await page.waitForFunction((ns) => !document.querySelector('[role=progressbar]') && ns.every((n) =>
          [...document.querySelectorAll("button[aria-label]")].some((b) => /移除|Remove/.test(b.getAttribute("aria-label")) && b.getAttribute("aria-label").includes(n))), names, {timeout: 90000});
        await page.waitForTimeout(3000);  // 檔案鈕出現後伺服器端可能還在處理；立刻送出曾兩次拿到罐頭拒答（2026-12-17）
      } catch (e) { emit({status:"error",error:"upload_failed:"+String(e?.message||e).slice(0,250),stage:"pre_input",taskspace_id:task.spaceId,page:page.label}); await discard(); process.exit(0); }
    }
    // 實測 2026-12-01：page.fill() 的 Input.insertText 在 Gemini 輸入框 15 s 內不回（字其實已進框、確認不回）；keyboard.paste 約 1 s 完成。
    try {
      await page.focus(box);
      await guardComposer("", filenames);
      editing = true;
      await page.keyboard.paste(p.prompt);
    } catch (e) { emit({status:"error",error:"page_input_failed:editor",deviation:picked?.deviation,stage:"pre_input",taskspace_id:task.spaceId,page:page.label}); await discard(); process.exit(0); }  // 還沒按 Enter：可證明沒送出
    await guardComposer(p.prompt, filenames);
    // No exception after this point can prove non-delivery, even with a familiar message.
    entered = true;
    await page.press(box, "Enter");
    // 頁面可能暫顯新發言又退回草稿。只送一次，同時核對新發言與輸入框，未知交給原派發收回。
    const id = p.native ? {prompt:p.prompt, engineering:p.engineering} : p.supplement_id || p.dispatch_id;
    const submitted = p.native ? researchTurn : (key) => {
      const queries = document.querySelectorAll("user-query, [data-test-id=user-query]");
      const editor = document.querySelector('[contenteditable="true"]');
      return !!editor && !(editor.innerText || "").trim() &&
        (queries[queries.length - 1]?.innerText || "").includes(key);
    };
    try {
      await page.waitForFunction(submitted, id, {timeout: 8000});
      await page.waitForTimeout(1200);
      if (!(await page.evaluate(submitted, id))) throw new Error("draft restored");
    } catch {
      emit({status:"error",error:"send_unconfirmed",taskspace_id:task.spaceId,page:page.label,conv_url:await page.url(),model:picked?.model,effort:picked?.effort,deviation:picked?.deviation});
      process.exit(0);
    }
    // 送出瞬間網址還是 /app；等它變成 /app/<對話 id> 才能讓 collect／supplement 回到同一個對話（等不到就維持原樣，collect 仍會在同一分頁找）
    for (let i = 0; i < 90; i++) {  // 輪詢 page.url()（實測 drift 這類長 prompt 要 >30 s 才變成 /app/<id>，等太短會留下裸 /app 而收錯對話）（waitForFunction 實測抓不到 SPA 的網址變化）；等不到就維持裸 /app，collect 不會據此導航
      if (/^https:\/\/gemini\.google\.com\/app\/[0-9a-zA-Z_-]{6,}/.test(await page.url())) break;
      await page.waitForTimeout(1000);
    }
    const sentUrl = await page.url();
    if (p.native && (!/^https:\/\/gemini\.google\.com\/app\/[\w-]{6,}$/.test(sentUrl) ||
        !(await page.evaluate(submitted, id)))) {
      fail("error","send_unconfirmed",{conv_url:sentUrl,taskspace_id:task.spaceId,page:page.label,model:picked?.model,effort:picked?.effort,deviation:picked?.deviation}); process.exit(0);
    }
    emit({status:"sent",conv_url:sentUrl,taskspace_id:task.spaceId,page:page.label,model:picked?.model,effort:picked?.effort,deviation:picked?.deviation});
    process.exit(0);
  }
  if (p.action === "collect") {
    if (convTarget && url !== p.conv_url) {
      if (!p.conv_url.startsWith("https://gemini.google.com/")) { fail("error","invalid_conversation_url"); process.exit(0); }
      await page.goto(p.conv_url, {timeout:30000});
    }
    const waitMs = Math.max(p.native ? 5000 : 0, Math.min(p.wait_ms || 0, 120000));
    const until = Date.now() + waitMs;
    if (p.native) {
      const label = opened ? null : page.label;  // 臨時收件頁會關掉，待收時只回報原分頁
      let reply = await readTurn(page, until);
      // 實測 2026-12-23：原分頁可能停在「思考中」，回覆其實早已寫完。另開一頁再讀一次；原分頁不重新載入，生成中重載會離開對話。
      if (!reply && !opened) {
        try {
          page = await openPage();
          await page.goto(p.conv_url, {timeout:15000});
          reply = await readTurn(page, Date.now() + 12000);
        } catch {}  // 開不了或逾時就維持待收，下次再試
      }
      if (reply) {
        const counts = await page.evaluate(() => ({questions:document.querySelectorAll("user-query, [data-test-id=user-query]").length, replies:document.querySelectorAll("model-response, [data-test-id=model-response]").length}));
        emit({status:"ok",native_complete:true,reply_text:reply,conv_url:await page.url(),...counts});
      } else emit({status:"pending",taskspace_id:task.spaceId,page:label});
      await closeTemp();
      process.exit(0);
    }
    let prevText = "", stable = 0;
    do {
      const visible = await page.evaluate(() => {
        const selectors = ["model-response", "message-content", "[data-model-response-turn-id]", "[data-message-author-role='assistant']"];
        for (const selector of selectors) {
          const values = [...document.querySelectorAll(selector)].map((n) => (n.innerText || n.textContent || "").trim()).filter(Boolean);
          if (values.length) return values;
        }
        return [];
      });
      const latest = visible[visible.length - 1] || "";
      const busy = /正在思考|Thinking|Generating/i.test((await page.evaluate(() => document.body?.innerText || "")).slice(-2000));
      // 實測 2026-12-01：Gemini 長 JSON 是邊寫邊長，「出現 dispatch id 且沒在思考」會在寫到第 223 字時就收走。
      // 改成：文字連續 3 次輪詢（約 3.6 s）不再變化，且花括號配平，才算寫完。
      if (latest.includes(p.supplement_id || p.dispatch_id) && !busy) {
        stable = latest === prevText ? stable + 1 : 0;
        prevText = latest;
        const balanced = (latest.match(/{/g) || []).length === (latest.match(/}/g) || []).length;
        if ((stable >= 3 || waitMs === 0) && balanced) {
          emit({status:"ok",reply_text:latest,conv_url:await page.url(),taskspace_id:task.spaceId,page:opened && p.action === "collect" ? null : page.label});
          await closeTemp();
          process.exit(0);
        }
      } else { stable = 0; prevText = ""; }
      if (Date.now() >= until) break;
      await page.waitForTimeout(1200);
    } while (Date.now() <= until);
    emit({status:"pending",taskspace_id:task.spaceId,page:opened ? null : page.label});  // 臨時收件頁會關掉，不回報死標籤
    await closeTemp();
    process.exit(0);
  }
  fail("error", "unknown_action");
} catch (e) {
  let conv_url;
  try { conv_url = await page?.url(); } catch {}
  const preInput = p.action === "dispatch" && !entered;
  fail("error", String(e?.message || e).slice(0,300), {stage: preInput ? "pre_input" : "unknown", conv_url, model:picked?.model, effort:picked?.effort,deviation:picked?.deviation});
  if (preInput) await discard();
  await closeTemp();
}
}
'''.replace("__RESEARCH_TURN__", _RESEARCH_TURN).replace("__QUOTA_PAGE__", _QUOTA_PAGE)


# 這些結果都發生在 JS 碰輸入框之前（或 ego 行程根本沒起來）：可證明沒送出。其餘錯誤（逾時、ego 結束碼、未知例外）一律視同可能已送出。
_PRE_INPUT_STATUS = frozenset({"login_required", "human_verification", "ui_unavailable", "quota_exhausted"})
_PRE_INPUT_ERROR = re.compile(r"^(ego_browser_not_found|ego_start_failed.*|taskspace_missing|cannot_confirm_new_chat|"
                              r"invalid_conversation_url)$")
# JS 在按下 Enter 之前自己證明的頁面輸入失敗（focus／paste 丟例外）：由 JS 明確帶 stage，不靠錯誤文字比對。
_PAGE_INPUT_FAILED = "page_input_failed"


def _typed(result: dict) -> dict:
    """Annotate a transport result with `stage: pre_input` when it provably happened before any text reached the page."""
    if not result.get("stage") and (result.get("status") in _PRE_INPUT_STATUS or (
            result.get("status") == "error" and _PRE_INPUT_ERROR.search(str(result.get("error", ""))))):
        return {**result, "stage": "pre_input"}
    return result


def _pre_input(result: dict) -> bool:
    return _typed(result).get("stage") == "pre_input" and not core.delivery_possible(result)


def _run_ego(*args, **kwargs) -> dict:
    try:
        return _typed(_ego_exec(*args, **kwargs))
    except OSError as exc:  # _ego_exec 已自行把「行程啟動前」的失敗標成 pre_input；跑到這裡的例外發生在行程啟動之後或原因不明：視同可能已送出
        return {"status": "error", "error": f"ego_post_start_oserror:{type(exc).__name__}:{exc}"}


def _start_failed(exc: OSError) -> dict:
    return {"status": "error", "error": f"ego_start_failed:{type(exc).__name__}:{exc}", "stage": "pre_input"}


def _ego_exec(action: str, *, prompt: str = "", dispatch_id: str = "", supplement_id: str | None = None, conv_url: str | None = None,
             wait_ms: int = 0, create_space: bool = False, page_label: str = "p1", new_page: bool = False,
             timeout_s: int = 45, native: bool = False, recover_space=None, engineering=False, select: dict | None = None,
             upload: list | None = None) -> dict:
    cli = shutil.which("ego-browser")
    if not cli:
        return {"status": "error", "error": "ego_browser_not_found"}
    payload = {"action": action, "taskspace": TASKSPACE_NAME, "page_label": page_label, "new_page": new_page,
               "url": GEMINI_URL, "native": native, "engineering": engineering,
               "prompt": prompt, "dispatch_id": dispatch_id, "supplement_id": supplement_id,
               "conv_url": conv_url, "wait_ms": wait_ms,
               "create_space": create_space, "recover_space": recover_space}
    if action in ("dispatch", "supplement"):
        payload["select"] = select  # 候選模式與強度（_web_request／_supplement_select 決定）；None＝不碰模式選單
        payload["upload"] = upload or []
    encoded = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    script = _EGO_JS.replace("__PAYLOAD_B64__", encoded)
    # 只有「暫存模組寫不出、行程起不來」才是 pre_input；行程一旦啟動，之後任何狀況（逾時、結束碼、清理暫存目錄失敗）都不能再當成沒送出。
    # 結果在 with 外面才處理：Windows 上暫存目錄清理的 PermissionError 不得改寫已經送出的結果。
    result, early = None, None
    try:
        with tempfile.TemporaryDirectory(prefix="sle-gemini-ego-", ignore_cleanup_errors=True) as tmp:
            module = Path(tmp) / "run.mjs"
            try:
                module.write_text(script, encoding="utf-8")
                uri = module.as_uri()
            except OSError as exc:
                early = _start_failed(exc)
            else:
                try:  # subprocess.run 的 OSError 只來自行程起不來（找不到／拒絕執行）；通訊階段的失敗是 TimeoutExpired 或結束碼
                    result = subprocess.run([cli, "nodejs", "-e", f"await import('{uri}')"], capture_output=True, text=True,
                                            encoding="utf-8", errors="replace", timeout=timeout_s)
                except subprocess.TimeoutExpired:
                    early = {"status": "error", "error": "ego_timeout"}
                except OSError as exc:
                    early = _start_failed(exc)
    except OSError as exc:
        if result is None and early is None:  # 連暫存目錄都建不出來：模組還沒寫
            return _start_failed(exc)
        # 否則是離開 with 時清理失敗：結果已定，不受影響
    if early is not None:
        return early
    if result.returncode:
        return {"status": "error", "error": f"ego_exit_{result.returncode}:{result.stderr[-1200:]}"}
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    marker = re.search(r"SLE_RESULT:([A-Za-z0-9+/=]+)", output)
    if marker:
        try:
            decoded = base64.b64decode(marker.group(1), validate=True).decode("utf-8")
            return json.loads(decoded)
        except (ValueError, UnicodeDecodeError) as exc:
            decode_error = f"result_decode:{type(exc).__name__}:{exc}"
    else:
        decode_error = "result_marker_missing"
    for line in reversed(output.splitlines()):
        try:
            out = json.loads(line)
            if isinstance(out, str):
                out = json.loads(out)
            if isinstance(out, dict):
                return out
        except ValueError:
            continue
    return {"status": "error", "error": f"ego_no_json:{decode_error}:{output[-300:]}"}


def _dispatch_with_page_recovery(prompt: str, dispatch_id: str, *, native: bool = False, engineering=False, select: dict | None = None,
                                  cwd: Path | None = None, upload: list | None = None) -> dict:
    result = _run_ego("dispatch", prompt=prompt, dispatch_id=dispatch_id, native=native, engineering=engineering, create_space=True,
                      page_label="p1", new_page=False, timeout_s=240, select=select, upload=upload)
    # 只有 JS 證明「按 Enter 之前」輸入失敗（stage=pre_input 且 page_input_failed）才換新頁重試，最多兩個新頁；其他錯誤一律不重送。
    for page_label in ("p2", "p3"):
        if not (result.get("status") == "error" and _pre_input(result) and not result.get("operation")
                and str(result.get("error", "")).startswith(_PAGE_INPUT_FAILED)):
            break
        if cwd is not None and core.web_send_allowed(cwd, SEAT):  # 前一頁確定沒送出：換頁重送前再核對一次外送同意與席位啟用
            break
        if result.get("deviation") and (select or {}).get("prefer"):
            select = {"current": True}
        result = _run_ego("dispatch", prompt=prompt, dispatch_id=dispatch_id, native=native, engineering=engineering, page_label=page_label,
                          new_page=True, timeout_s=240, select=select, upload=upload)
    return result


def _cdir(cwd: Path) -> Path:
    return core.council_dir(cwd)


def _state_path(cwd: Path, did: str) -> Path:
    return core.state_path(cwd, did, SeatError)


def _save(cwd: Path, state: dict) -> None:
    state["provider"] = SEAT
    core.write_state(cwd, state, SeatError, expected_seat=SEAT)


def _load(cwd: Path, did: str) -> dict:
    return core.read_state(cwd, did, SeatError, expected_seat=SEAT)


def _log(cwd: Path, state: dict, **fields) -> None:
    pending = state.get("log_pending") or []
    if isinstance(pending, dict):
        pending = [pending]
    pending.append(core.build_log_row(state, seat=SEAT, source=SOURCE, now=now(), **fields))
    state["log_pending"] = pending
    _save(cwd, state)
    core.flush_log(cwd, state, SEAT, _save)


def _read_text(path: str) -> str:
    try:
        p = Path(path)
        raw = p.read_bytes()
        if len(raw) > MAX_INPUT_BYTES:
            raise SeatError(f"輸入證據超過 {MAX_INPUT_BYTES} bytes：{p}")
        return raw.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise SeatError(f"證據檔無法讀取或不是 UTF-8：{path}: {exc}")


def _input_files(a: argparse.Namespace, upload: bool = False, bare: bool = False) -> tuple[str, dict[str, str]]:
    """upload=True：--attach 檔改用網頁上傳，prompt 只留檔名（內容不貼進輸入框）。
    bare=True（自然語言回程）：不加「輸入證據」「sha256」這類機器標頭，摘要照記在 digests。"""
    chunks = []
    digests = {}
    paths = [getattr(a, "context_file", None), getattr(a, "inventory_file", None), *(getattr(a, "attach", None) or [])]
    for index, path in enumerate(paths):
        if not path:
            continue
        resolved = Path(path).resolve()
        raw = resolved.read_bytes()
        if len(raw) > MAX_INPUT_BYTES:
            raise SeatError(f"輸入證據超過 {MAX_INPUT_BYTES} bytes：{resolved}")
        digest = hashlib.sha256(raw).hexdigest()
        digests[str(resolved)] = digest
        suffix = f"（sha256={digest}）" if index >= 2 else " "
        if upload and index >= 2:
            chunks.append(f"\n\n（附件 {resolved.name} 我上傳了，麻煩打開完整讀過。）" if bare
                          else f"\n\n--- 上傳附件：{resolved.name}{suffix}：內容在同名上傳檔，請開檔完整閱讀 ---")
            continue
        if bare:
            chunks.append("\n\n" + raw.decode("utf-8-sig"))
            continue
        chunks.append(f"\n\n--- 輸入證據：{resolved.name}{suffix}---\n{raw.decode('utf-8-sig')}")
    if sum(len(x.encode("utf-8")) for x in chunks) > MAX_INPUT_BYTES:
        raise SeatError(f"內嵌證據總量超過 {MAX_INPUT_BYTES} bytes")
    return "".join(chunks), digests


def _identity(a: argparse.Namespace) -> dict:
    if a.command not in VALID_WORK:
        raise SeatError(f"Gemini seat 不支援 command: {a.command}")
    if not SHA40.fullmatch(a.head_sha or "") or not SHA40.fullmatch(a.sle_sha or ""):
        raise SeatError("head_sha 與 sle_sha 必須是完整 40 位小寫 Git SHA")
    if a.base_sha and not SHA40.fullmatch(a.base_sha):
        raise SeatError("base_sha 必須是完整 40 位小寫 Git SHA 或省略")
    a.dispatch_id = a.dispatch_id or f"gemini-{uuid.uuid4().hex[:12]}"
    if not DID.fullmatch(a.dispatch_id):
        raise SeatError("dispatch_id 只可含英數與 ._-，長度 8–64")
    authorized = []
    for item in (getattr(a, "authorized_repo", None) or []):
        try:
            repo, sha = item.rsplit("@", 1)
        except ValueError:
            raise SeatError(f"authorized repo 格式錯誤：{item}")
        if not repo.strip() or not SHA40.fullmatch(sha):
            raise SeatError(f"authorized repo 格式錯誤：{item}")
        authorized.append({"repo": repo, "sha": sha})
    return {"dispatch_id": a.dispatch_id, "command": "drift_hunt" if a.command == "drift-hunt" else a.command,
            "target_repo": a.target_repo, "head_sha": a.head_sha, "base_sha": a.base_sha,
            "contract_repo": a.sle_repo, "contract_sha": a.sle_sha, "stage": a.stage, "change": a.change,
            "round": a.round, "phase": a.phase, "authorized_repos": authorized}


def _prompt(identity: dict, a: argparse.Namespace, evidence: str, *, supplement_id: str | None = None) -> str:
    action = "補充審查" if supplement_id else "獨立審查"
    contract = {
        "protocol": PROTOCOL,
        "identity": {**identity, **({"supplement_id": supplement_id} if supplement_id else {})},
        "analysis": {
            "status": "COMPLETE | NEED_EVIDENCE | INCOMPLETE",
            "report_markdown": "繁體中文完整報告，至少 50 個有意義文字字元",
            "coverage_checked": ["實際檢查的範圍"],
            "limitations": [],
            "findings": [{"severity": "Critical | Major | Minor", "title": "發現標題", "claim": "可核對的主張",
                           "evidence": [{"repo": "owner/name", "sha": "40 位 SHA", "path": "倉庫相對路徑", "lines": "1-5"}]}],
            "evidence_requests": [], "score": (5 if identity["command"] == "review" else None),
            "recommendation": "可放行 | 有條件 | 阻擋"
        }
    }
    return (f"你是 SLE 的獨立 Gemini Web 審查席，執行{action}。請只根據以下固定版本與提供的證據工作；不可假稱讀過未提供的檔案，"
            "不可捏造引用、路徑、行號或實驗結果。用繁體中文撰寫。若材料不足，回 NEED_EVIDENCE 並明確列出需要的證據；若發現未解 blocking finding，回 INCOMPLETE 或在 findings 清楚標示 Critical/Major。"
            "只有完成可核查的報告時才回 COMPLETE。請只輸出一個 fenced JSON 區塊，不要在區塊外補充文字。回程物件須符合以下 Gemini 專用格式，原值回顯 protocol 與 identity；不可省略欄位：\n"
            + "```json\n" + json.dumps(contract, ensure_ascii=False, indent=2) + "\n```\n\n"
            + f"使命：{a.mission}\n任務：{a.task}\n階段：{a.stage}\n審查命令：{identity['command']}\n關注方向：{a.focus}\n"
            + f"目標倉庫：{a.target_repo}@{a.head_sha}\nSLE 契約倉庫：{a.sle_repo}@{a.sle_sha}\n"
            + (f"比較基準：{a.target_repo}@{a.base_sha}\n" if a.base_sha else "")
            + ("\n提供的原始證據：\n" + evidence
               + "\n\n引用上面「提供的原始證據」裡的檔案時（它們不在倉庫），finding 的 evidence 請用附件形式："
               '{"source_type": "uploaded_attachment", "path": "檔名", "sha256": "該檔標頭給的 sha256"}；引用倉庫檔案才用 repo／sha／path／lines。'
               if evidence else "\n未附原始檔案；不可聲稱檢查過本機或倉庫內容。"))


# 格式修正（design 決策 6）：Gemini 的單一問題碼對應到 chatgpt_seat 白名單的等價碼，白名單判斷只留 chatgpt_seat 一處。
# 只列語意明確等價的碼；coverage_missing／report_too_short／review_score_invalid／evidence_reference_invalid 等同時涵蓋「缺」與「值不合法」，
# 單碼分不出來，保守維持 INVALID（見回報）。身分類（identity_mismatch、missing_or_duplicate_gemini_report、補證世代）本來就在 analysis 之前先驗。
_FORMAT_EQUIV = {"analysis_missing": "missing:results", "findings_missing": "missing:findings",
                 "finding_severity_invalid": "finding_severity_invalid", "evidence_requests_missing": "need_evidence_without_requests"}


def _is_format(problem: str) -> bool:
    return _fmt.is_format_problem(_FORMAT_EQUIV.get(problem, ""))


def _view(src: dict) -> dict:
    """analysis（或攤平的頂層）換成 chatgpt_seat 指紋用的欄位名（recommendation 對 verdict）；有出現才記。"""
    return {v: src[k] for k, v in (("status", "status"), ("score", "score"), ("recommendation", "verdict"), ("findings", "findings")) if k in src}


def _parse_response(text: str, expected: dict, raw: list | None = None) -> tuple[dict | None, str]:
    blocks = []
    for match in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text or "", flags=re.I):
        try:
            obj = json.loads(match.group(1))
        except (ValueError, RecursionError):
            continue
        if isinstance(obj, dict) and obj.get("protocol") == PROTOCOL:
            blocks.append(obj)
    if not blocks:
        # Gemini renders JSON as a labelled code block in the visible response;
        # its DOM text omits Markdown fences, so recover one balanced JSON object.
        source = text or ""
        for start, char in enumerate(source):
            if char != "{":
                continue
            depth, quoted, escaped = 0, False, False
            for end in range(start, len(source)):
                ch = source[end]
                if quoted:
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == '"':
                        quoted = False
                elif ch == '"':
                    quoted = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            obj = json.loads(source[start:end + 1])
                        except (ValueError, RecursionError):
                            break
                        if isinstance(obj, dict) and obj.get("protocol") == PROTOCOL:
                            blocks.append(obj)
                        break
    if len(blocks) != 1:
        return None, "missing_or_duplicate_gemini_report"
    response = blocks[0]
    if raw is not None:
        raw.append(response)  # 呼叫端要原回覆（失敗時也要）來記 baseline
    if response.get("identity") != expected:
        return None, "identity_mismatch"
    analysis = response.get("analysis")
    if not isinstance(analysis, dict):
        return None, "analysis_missing"
    status = analysis.get("status")
    if status not in ("COMPLETE", "NEED_EVIDENCE", "INCOMPLETE"):
        return None, "invalid_status"
    report = analysis.get("report_markdown")
    if not isinstance(report, str) or len(re.sub(r"[\W_]", "", report, flags=re.UNICODE)) < 50:
        return None, "report_too_short"
    checked = analysis.get("coverage_checked")
    if status == "COMPLETE" and (not isinstance(checked, list) or not checked or any(not isinstance(x, str) or len(x.strip()) < 2 for x in checked)):
        return None, "coverage_missing"
    findings = analysis.get("findings")
    if not isinstance(findings, list):
        return None, "findings_missing"
    for finding in findings:
        if not isinstance(finding, dict) or not all(isinstance(finding.get(k), str) and finding[k].strip() for k in ("title", "claim")):
            return None, "finding_shape_invalid"
        if finding.get("severity") not in ("Critical", "Major", "Minor"):
            return None, "finding_severity_invalid"
        evidence = finding.get("evidence")
        if status == "COMPLETE" and (not isinstance(evidence, list) or not evidence):
            return None, "finding_evidence_missing"
        for item in evidence or []:
            if isinstance(item, dict) and item.get("source_type") in ("attachment", "uploaded_attachment"):
                # 附件型證據（研究證據是本地檔、不在授權 SHA 的倉庫裡）：只收 path＋sha256，是否對得上送出的檔由 _verify_evidence 驗
                if not all(isinstance(item.get(k), str) and item[k].strip() for k in ("path", "sha256")) or not re.fullmatch(r"[0-9a-fA-F]{64}", item["sha256"].strip()):
                    return None, "evidence_reference_invalid"
                continue
            if not isinstance(item, dict) or not all(isinstance(item.get(k), str) and item[k].strip() for k in ("repo", "sha", "path", "lines")):
                return None, "evidence_reference_invalid"
            if not SHA40.fullmatch(item["sha"]):
                return None, "evidence_sha_invalid"
    reqs = analysis.get("evidence_requests")
    if status == "NEED_EVIDENCE" and (not isinstance(reqs, list) or not reqs or any(not isinstance(x, str) or not x.strip() for x in reqs)):
        return None, "evidence_requests_missing"
    score = analysis.get("score")
    if expected["command"] == "review":
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 10:
            return None, "review_score_invalid"
    elif score is not None:
        return None, "non_review_score_must_be_null"
    return response, ""


def _web_request(a: argparse.Namespace) -> tuple[dict, dict | None]:
    """候選模式與強度（design D1）：回 (web_model_request, 偏好檔)。缺省鏈：--web-model 清單 → 偏好檔模式 → 不選模式；
    強度：--web-effort → 偏好檔強度 → 不動。非法參數、只有強度卻沒有模式來源丟 SeatError（呼叫端在建立狀態前接住，確定未送）。"""
    models = list(getattr(a, "web_model", None) or [])
    effort = getattr(a, "web_effort", None)
    if any(not isinstance(m, str) or not core.WEB_MODEL_RE.fullmatch(m) for m in models) \
            or (effort is not None and effort not in core.WEB_EFFORTS):
        raise SeatError("invalid_web_model_arg: --web-model 須為網頁完整模式名（英數、空白、.、-，最多 64 字），--web-effort 只能是 low／medium／high")
    try:
        preferred = core.web_model(SEAT) or None
    except (ValueError, OSError) as exc:
        raise SeatError(f"invalid_web_model_config: {exc}")
    selection = core.web_selection(preferred, getattr(a, "web_current", False))
    if effort and not models and not (preferred or {}).get("model"):
        raise SeatError("invalid_web_model_arg: --web-effort 需要模式來源（--web-model 或 ~/.sle/web-models.json 的 gemini_web 設定）")
    if selection == "current" and not (models or effort) and preferred:
        return {"models": [], "effort": None, "effort_explicit": False, "override_args": False, "current": True}, preferred
    candidates = models or ([preferred["model"]] if preferred else [])
    return ({"models": candidates, "effort": (effort or (preferred or {}).get("effort")) if candidates else None,
             "effort_explicit": effort is not None or selection == "require", "override_args": bool(models or effort),
             **({"prefer": True} if selection == "prefer" and not (models or effort) else {})}, preferred)


def _model_deviation(request: dict, preferred: dict | None, model: str | None, effort: str | None) -> list[str]:
    """與使用者偏好不同的原因（design D2）：override＝呼叫端帶了參數且核對值與偏好不同（偏好檔沒有 Gemini 設定一律算不同）；
    fallback_candidate＝用到的不是候選清單第一個。無偏離為 []。"""
    out = []
    if request.get("current"):
        return ["web_current"]
    if request.get("prefer") and model != preferred["model"]:
        return ["web_model_unverified"]
    if request.get("prefer") and effort != preferred["effort"]:
        return ["web_effort_unverified"]
    if request["override_args"] and (not preferred or model != preferred.get("model") or effort != preferred.get("effort")):
        out.append("override")
    if request["models"] and model is not None and model != request["models"][0]:
        out.append("fallback_candidate")
    return out


def _supplement_select(state: dict) -> dict | None:
    """補件只沿用派發時核對成功的單一模式與強度；派發時沒選模式就不選。"""
    req = state.get("web_model_request") or {}
    if state.get("model") in req.get("models", []) and state.get("model"):
        return {"models": [state["model"]], "effort": req.get("effort") if req.get("effort") == state.get("effort") else None,
                "effort_explicit": bool(req.get("effort_explicit"))}
    return None


def _not_sent(cwd: Path, state: dict, reason: str) -> None:
    """確定沒送出：同一次狀態轉換寫下終態與終態列（研究派發），dispatch_start 不會永遠懸著。"""
    state.update(send_state="not_sent", send_uncertain=False, awaiting="done", not_sent_reason=reason,
                 finished={"ts": now(), "status": "not_sent", "outcome": "UNAVAILABLE", "phase": state["expected_phase"], "code": 3},
                 final={"outcome": "UNAVAILABLE", "dispatch_id": state["request"]["dispatch_id"], "reason": reason})
    _save(cwd, state)
    _not_sent_row(cwd, state)


def _not_sent_row(cwd: Path, state: dict) -> None:
    if (state.get("finished") or {}).get("status") == "not_sent":
        core.ensure_not_sent_row(cwd, state, SEAT, SOURCE, now(), _save, str(state.get("not_sent_reason") or "not_sent"))


def _send(a: argparse.Namespace) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    if not cwd.is_absolute():
        raise SeatError("--cwd 必須是絕對路徑")
    identity = _identity(a)
    natural = core.natural_review()
    evidence, input_digests = _input_files(a, upload=True, bare=natural)
    uploads = [Path(x).resolve().as_posix() for x in (getattr(a, "attach", None) or [])]
    web_request, web_preferred = getattr(a, "_web", None) or _web_request(a)
    if natural and os.environ.get("SLE_COUNCIL_TRACE") == "0":
        raise SeatError("自然語言回程需要 SLE_COUNCIL_TRACE=1，未送出")
    prompt = core.review_prompt(a, evidence, github=False) if natural else _prompt(identity, a, evidence)
    msg = core.council_dir(cwd) / "web" / f"{a.dispatch_id}.request.md"
    state = {"request": identity, "input_digests": input_digests,
             "sle_repo_dir": str(Path(a.sle_repo_dir).resolve()) if getattr(a, "sle_repo_dir", None) else None,
             "started": now(), "bridge_cwd": str(Path(a.repo_dir or a.cwd).resolve()),
             "session": os.environ.get("SLE_SESSION_TAG", ""), "natural_reply": natural,
             "expected_phase": identity["phase"],
             "collected": [], "replies": [], "supplements": [], "send_uncertain": False, "awaiting": "reply",
             "finished": None, "final": None, "pending": None, "ack_pending": None, "last_need": None,
             "cross_used": False, "row_n": 0, "deadline": time.time()+60*(a.timeout_min or DEFAULT_TIMEOUT_MIN),
             "send_state": "intent", "read_stats": {"read":0,"r429":0,"r5xx":0,"timeout":0,"waited_s":0},
             "log_pending": None, "request_file": str(msg), "request_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
             "web_model_preferred": web_preferred, "web_model_request": web_request, "effort": None, "model_deviation": [],
             "reply_hashes": [], "warnings": [], "model": None, "taskspace_id": None, "page_label": None,
             "conv_url": None, "supplement_rounds": 0, "supplement_id": None}
    state["provider"] = SEAT
    core.create_state(cwd, state, SeatError, expected_seat=SEAT)
    msg.write_bytes(prompt.encode("utf-8"))
    _log(cwd, state, status="dispatch_start", phase="dispatch", dispatch_id=a.dispatch_id,
         prompt_sha256=state["request_sha256"],
         web_model_preferred=web_preferred, web_model_request=web_request)
    # 取送出權前先落盤 sending＋send_uncertain（同 ChatGPT）：只有 intent 能判確定沒送出；此後崩潰一律視同可能已送，status 不得收尾
    state["send_state"], state["send_uncertain"] = "sending", True
    _save(cwd, state)
    result = _dispatch_with_page_recovery(prompt, a.dispatch_id, native=core.natural_reply(state),
                                          engineering=True, select=web_request, cwd=cwd, upload=uploads)
    deviation = _model_deviation(web_request, web_preferred, result.get("model"), result.get("effort"))
    if result.get("deviation") in ("web_model_unavailable", "web_model_unverified"):
        deviation = [result["deviation"]]
    state["model_deviation"] = deviation
    if result.get("status") != "sent":
        status = result.get("status", "error")
        state.update(taskspace_id=result.get("taskspace_id"), page_label=result.get("page"),
                     conv_url=result.get("conv_url"), failure_stage=result.get("stage"),
                     failure_operation=result.get("operation"))
        if result.get("model"):  # 送達未確認時模式已核對過：保留，collect 對帳後的揭露才不會丟掉降級
            state.update(model=result["model"], effort=result.get("effort"))
        definitely_not_sent = _pre_input(result)
        capacity = (definitely_not_sent and status == "error" and result.get("operation") == "new_page"
                    and result.get("reason") == "web_page_budget_exhausted")
        if definitely_not_sent:
            _not_sent(cwd, state, result["reason"] if capacity else f"{status}:{result.get('error') or ''}")
        else:
            state.update(send_state="uncertain", send_uncertain=True)
            _save(cwd, state)
        if not definitely_not_sent:
            return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "send_unconfirmed": True,
                    "reason": status, "error": result.get("error"),
                    "send_state": "uncertain", "deadline": state["deadline"],
                    "note": "送達未確認，按原編號 collect。不重派本席。選配網頁對帳期間，CLI 派遣與獨立子代理補位照常進行。"}, 0
        strict = bool(web_request["models"] and not web_request.get("prefer"))
        if capacity:
            return {**state["final"], "block_fallback": strict, "send_state": "not_sent", "stage": "pre_input",
                    "operation": "new_page", "taskspace_id": state["taskspace_id"], "error": result["error"]}, 3
        return {"outcome": "HUMAN_INPUT" if status in ("login_required", "human_verification") else "UNAVAILABLE",
                "dispatch_id": a.dispatch_id, "reason": status, "error": result.get("error"),
                "block_fallback": bool(result.get("block_fallback") or status in ("login_required", "human_verification")
                                       or result.get("error") == "cannot_confirm_new_chat"
                                       or strict),
                "handoff_required": status in ("login_required", "human_verification")}, 2 if status in ("login_required", "human_verification") else 3
    state.update(send_state="sent", conv_url=result.get("conv_url"), model=result.get("model"), effort=result.get("effort"),
                 taskspace_id=result.get("taskspace_id"), page_label=result.get("page"), send_uncertain=False)
    _save(cwd, state)
    return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "conv_url": state["conv_url"],
            "taskspace_id": state["taskspace_id"], "reviewer": _reviewer(state), "warnings": []}, 0


def _reviewer(state: dict) -> dict:
    url = state.get("conv_url")
    if not (isinstance(url, str) and re.match(r"https://gemini\.google\.com/app/[0-9a-zA-Z_-]{6,}", url)):
        # 派發時網址還沒變成真對話 id（裸 /app）：不能拿它算 context_id——所有這類派發會得到同一個值，「席位獨立」的判斷就失效
        # （2026-12-01 實測，四次派發同一個 context_id）。改用 dispatch_id；每次派發都開新對話（見 _EGO_JS），所以 dispatch_id 一對一對應一個對話。
        url = "dispatch:" + str((state.get("request") or {}).get("dispatch_id") or "")
    context = f"taskspace:{state.get('taskspace_id')}/{state.get('page_label')}/conversation:{hashlib.sha256(url.encode('utf-8')).hexdigest()[:16]}"
    return {"host": "google-gemini-web", "model": state.get("model") or "Gemini web UI model unreported",
            "model_family": "gemini", "context_id": context,
            **({k: state.get(k) for k in ("effort", "web_model_preferred", "web_model_request", "model_deviation")}
               if "web_model_request" in state else {})}


def _verify_evidence(state: dict, response: dict) -> list[str]:
    warnings = []
    identity = state["request"]
    allowed = {(identity["target_repo"].lower(), identity["head_sha"]),
               (identity["contract_repo"].lower(), identity["contract_sha"])}
    if identity.get("base_sha"):
        allowed.add((identity["target_repo"].lower(), identity["base_sha"]))
    allowed.update((item["repo"].lower(), item["sha"]) for item in identity.get("authorized_repos", []))
    inputs = [state.get("input_digests") or {}, *(s.get("input_digests") or {} for s in state.get("supplements", []))]
    sent = {(Path(k).name, v.lower()) for group in inputs for k, v in group.items()}
    findings = response["analysis"].get("findings", [])
    for finding in findings:
        for ref in finding.get("evidence", []):
            if ref.get("source_type") in ("attachment", "uploaded_attachment"):
                if (Path(ref["path"].strip()).name, ref["sha256"].strip().lower()) not in sent:
                    same_bytes = any(digest == ref["sha256"].strip().lower() for _, digest in sent)
                    reason = "摘要相符但檔名不同" if same_bytes else "查無此版本"
                    raise SeatError(f"evidence_attachment_unmatched:{ref['path']} {reason}，請核對原派件及補件")
                continue
            pair = (ref["repo"].lower(), ref["sha"])
            if pair not in allowed:
                raise SeatError("evidence_not_authorized")
            repo_dir = Path(state["bridge_cwd"])
            sle_dir = state.get("sle_repo_dir")  # Path("").is_dir() 是 True（當前目錄）：空值必須先排除，否則下一行 KeyError
            if pair[0] == identity["contract_repo"].lower() and sle_dir and Path(sle_dir).is_dir():
                repo_dir = Path(sle_dir)
            if not (repo_dir / ".git").exists():
                warnings.append(f"evidence_unverified:{ref['repo']}:{ref['path']}")
                continue
            try:
                blob = subprocess.run(["git", "-C", str(repo_dir), "cat-file", "-p", f"{ref['sha']}:{ref['path']}"],
                                      capture_output=True, timeout=30, check=True).stdout
            except (OSError, subprocess.SubprocessError):
                raise SeatError(f"evidence_path_missing:{ref['path']}")
            lines = [int(x) for x in re.findall(r"\d+", ref["lines"])]
            if not lines or any(line < 1 or line > len(blob.splitlines()) for line in lines):
                raise SeatError(f"evidence_line_range_invalid:{ref['path']}")
    return warnings


def _persist_raw_reply(cwd: Path, state: dict, text: str, attributable: bool = False) -> str:
    directory = _cdir(cwd) / "web"
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
    path = directory / f"{state['request']['dispatch_id']}.reply.{digest}.txt"
    if path.is_file():
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise SeatError("immutable_reply_digest_collision")
    else:
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(text, encoding="utf-8", newline="")
        os.replace(temp, path)
    state["reply_file"] = str(path)
    state["reply_sha256"] = digest
    replies = state.setdefault("reply_hashes", [])
    if digest not in [item.get("sha256") if isinstance(item, dict) else item for item in replies]:
        replies.append({"sha256": digest, "path": str(path), "reply_id": digest[:16], "supplement_id": state.get("supplement_id")})
        core.capture_authorization(state, replies[-1], "gemini-web", now(), cwd=cwd)
    if attributable:  # 身分（含補證世代）與本派發完全相符的回覆
        for item in replies:
            if isinstance(item, dict) and item.get("sha256") == digest:
                item["attributable"] = True
    return digest


def _pending(cwd: Path, state: dict, did: str, result: dict) -> tuple[dict, int]:
    """"This generation has nothing to read yet": keep the dispatch open — a late genuine reply is still COMPLETE."""
    _save(cwd, state)
    return {"outcome": "PENDING", "dispatch_id": did}, 0


INSPECT_AFTER_MIN = 20
INSPECT_ACTION = ("用瀏覽器打開 conv_url（沒有就到 taskspace_id／page 找原頁）看實況：還在寫就稍後再 collect；"
                  "已寫完就讀頁面內容並判斷（收件程式沒存檔的原文只當參考，並標明親讀與網址）；"
                  "額度或錯誤頁照網頁席自行找路原則。送達不明時不得重送原席。")
INSPECT_SAVED_ACTION = ("原文已存成 reply_file，但本機結清失敗（見 reason）：讀 reply_file 原文自行判斷，並修本機問題後再 collect；"
                        "不要重送原席，也不必開網頁。")
CHECK_BEFORE_USE = ("採用前先開 conv_url 看原對話：送達曾未確認就核對這是不是本派發的題目；"
                    "多輪就把使用者插話與後續回覆一起納入；核對不了就只當參考。")


def _collect_original(cwd: Path, state: dict, wait_s: int) -> tuple[dict, int]:
    """原生收件。久候仍未收下時把 PENDING 換成 INSPECT（exit 3）：原文已存檔就叫主代理讀檔修本機，否則開瀏覽器看。

    design D3（gemini-web-collect-by-url）：只看時間、節流，不改帳本、不終結派發；原 reason 保留。
    """
    result, code = _collect_native(cwd, state, wait_s)
    if result.get("outcome") != "PENDING" or not state.get("started") or not state.get("deadline"):
        return result, code
    now_s, started = time.time(), datetime.fromisoformat(state["started"]).timestamp()
    gap = min(INSPECT_AFTER_MIN * 60, max(300.0, (state["deadline"] - started) / 2))  # 期限一半，最少 5 分鐘、最多 20 分鐘
    if now_s - max(started, state.get("last_inspect_at") or 0) < gap:
        return result, code
    state["last_inspect_at"] = now_s
    _save(cwd, state)
    url = state.get("conv_url")
    return {**result, "outcome": "INSPECT",
            "conv_url": url if re.fullmatch(r"https://gemini\.google\.com/app/[a-zA-Z0-9_-]{6,}", url or "") else None,
            "taskspace_id": state.get("taskspace_id"), "page": state.get("page_label"),
            "elapsed_min": round((now_s - started) / 60, 1),
            # 原文已存檔、只是本機結清失敗：不叫人看網頁，叫人讀存檔原文並修本機問題（Gemini ship r1 Major-3、r2 Major-2）。
            "action": INSPECT_SAVED_ACTION if result.get("reply_file") else INSPECT_ACTION}, 3


def _collect_native(cwd: Path, state: dict, wait_s: int) -> tuple[dict, int]:
    did, url = state["request"]["dispatch_id"], state.get("conv_url")
    pending = {"outcome": "PENDING", "dispatch_id": did}
    if os.environ.get("SLE_COUNCIL_TRACE") == "0":
        return {**pending, "reason": "原件保存已關閉，請核對原對話，勿重送"}, 0
    conversation = r"https://gemini\.google\.com/app/[a-zA-Z0-9_-]{6,}"
    recover = (url in ("https://gemini.google.com/app", "https://gemini.google.com/app/")
               and state.get("send_uncertain") and state.get("page_label") and state.get("taskspace_id"))
    if ((state.get("send_state"), state.get("send_uncertain")) not in (("sent", False), ("uncertain", True))
            or state.get("awaiting") != "reply" or state.get("supplement_id") or state.get("supplements")
            or state.get("format_repair") or not (recover or re.fullmatch(conversation, url or ""))):
        return {**pending, "reason": "unconfirmed_research_turn", "waiting_for_identity": True}, 0
    try:
        replies = state.get("reply_hashes") or []
        if replies:  # 上次已存妥原話，收尾中斷。只重讀同一份原件，不抓網頁新內容。
            if len(replies) != 1 or replies[0].get("native_conversation") != url:
                return {**pending, "reason": "ambiguous_research_reply"}, 0
            digest = replies[0]["sha256"]
        else:
            prompt = core.engineering_question(cwd, state)
            result = _run_ego("collect", native=True, prompt=prompt, conv_url=url, page_label=state.get("page_label") or "p1",
                              wait_ms=wait_s*1000, timeout_s=wait_s+75, recover_space=recover or None,
                              engineering=True)
            state["read_stats"]["read"] += 1
            text = result.get("reply_text")
            if recover and re.fullmatch(conversation, result.get("conv_url") or ""):
                url = result["conv_url"]
            if (not re.fullmatch(conversation, url or "") or result.get("status") != "ok" or result.get("native_complete") is not True or result.get("conv_url") != url
                    or not isinstance(text, str) or not text.strip()):
                _save(cwd, state)
                if time.time() > state["deadline"] and not text:  # 過期限仍讀不到（含橋接錯誤）就終結，不讓派發與分頁永遠佔著
                    return _finalize(cwd, state, "UNAVAILABLE", "timeout", {}, 3)
                if result.get("status") in ("login_required", "human_verification"):  # 交給使用者，不偽裝成還在等（派發端同規則）
                    return {"outcome": "HUMAN_INPUT", "dispatch_id": did, "reason": result["status"],
                            "conv_url": url if re.fullmatch(conversation, url or "") else None,
                            "taskspace_id": result.get("taskspace_id") or state.get("taskspace_id"), "page": result.get("page") or state.get("page_label")}, 2
                return {**pending, "reason": result.get("error") or "unconfirmed_research_reply",
                        "waiting_for_identity": bool(recover and not text and result.get("status") == "pending"
                                                     and result.get("error") in ("original_page_missing", "waiting_for_url"))}, 0
            digest = _persist_raw_reply(cwd, state, text)
            late = time.time() > state["deadline"]
            state["reply_hashes"][-1]["late"] = late
            # 只核對網址與第一則回覆寫完，其餘差異記成附註交主代理（design D2）。
            notes = {}
            if (result.get("questions") or 1) > 1 or (result.get("replies") or 1) > 1:
                notes["extra_turns"] = {"questions": result.get("questions"), "replies": result.get("replies")}
            if state.get("send_uncertain") or recover:
                notes["send_uncertain"] = True
            state["collect_notes"] = notes
            state.update(send_state="sent", send_uncertain=False, conv_url=url)
            state["reply_hashes"][-1]["native_conversation"] = url
            _save(cwd, state)
        original = core.receive_original(cwd, state, digest)
    except (ValueError, OSError) as exc:
        return {**pending, "reason": str(exc), "reply_file": state.get("reply_file")}, 0
    notes = state.get("collect_notes") or {}
    return _finalize(cwd, state, "OK_PARTIAL", "trust_original_received",
                     {**original, **({"notes": notes, "check_before_use": CHECK_BEFORE_USE} if notes else {})}, 0)


def _collect(a: argparse.Namespace) -> tuple[dict, int]:
    cwd, did = Path(a.cwd), a.dispatch_id
    state = _load(cwd, did)
    if core.natural_reply(state) and (state.get("finished") or {}).get("outcome") == "OK_PARTIAL":
        if getattr(a, "replay", False) and not core.replay_original(cwd, state, state.get("final")):
            return {"outcome": "RESULT_LOST", "dispatch_id": did, "reason": "原件無法核對，查原對話勿重送"}, 3
    core.flush_log(cwd, state, SEAT, _save)
    _not_sent_row(cwd, state)  # 確定未送出的派發若缺終態列（寫入前崩潰），在任何 collect／--give-up 路徑冪等補上
    if state.get("finished"):  # 已終結的派發先於 --give-up：不得把已收妥的 COMPLETE 改寫成 INCOMPLETE，也不結清 reservation
        if getattr(a, "replay", False) and state.get("final"):
            return {**state["final"], "recovered": True}, int(state["finished"].get("code", 0))
        if (state.get("send_state") in ("intent", "sending") and state.get("reply_sha256") and state.get("conv_url")
                and (state.get("final") or {}).get("outcome") in ("COMPLETE", "NEED_EVIDENCE", "INCOMPLETE", "INVALID")):
            state["send_state"] = "sent"
            _save(cwd, state)
        return {**(state.get("final") or {}), "outcome": "DUPLICATE", "reason": "already_finalized"}, 0
    if getattr(a, "give_up", False):  # 只終結仍開著的派發（含停在 NEED_EVIDENCE 的當前世代）
        state["finished"] = {"ts": now(), "status": "incomplete", "outcome": "INCOMPLETE", "phase": state["expected_phase"], "code": 3}
        state["final"] = {"outcome": "INCOMPLETE", "dispatch_id": did, "reason": "abandoned_by_caller"}
        state["log_pending"] = [core.build_log_row(state, seat=SEAT, source=SOURCE, now=now(), status="incomplete",
             outcome="INCOMPLETE", reason="abandoned_by_caller", phase=state["expected_phase"])]
        _save(cwd, state)
        core.flush_log(cwd, state, SEAT, _save)
        _close_page(cwd, state)
        return state["final"], 3
    wait_s = max(0, min(int(getattr(a, "wait_min", 0))*60, 120))
    if core.natural_reply(state):
        return _collect_original(cwd, state, wait_s)
    fr = state.get("format_repair")
    if state.get("awaiting") == "format" and isinstance(state.get("final"), dict):  # 修正訊息還沒送：瀏覽器不會有新回覆，直接重述 NEED_FORMAT
        return {**state["final"], "recovered": True}, 0
    repairing = bool(fr and fr.get("used") == 1 and not fr.get("collected") and state.get("awaiting") == "reply")  # 這一則是格式修正的回程（收過一次就不再是：之後的一般補證回程不得沿用修正代號）
    result = _run_ego("collect", dispatch_id=did, supplement_id=fr["fid"] if repairing else state.get("supplement_id"), conv_url=state.get("conv_url"),
                      page_label=state.get("page_label") or "p1", wait_ms=wait_s*1000,
                      timeout_s=max(30, wait_s+30))
    state.update(conv_url=result.get("conv_url") or state.get("conv_url"), model=result.get("model") or state.get("model"),
                 taskspace_id=result.get("taskspace_id") or state.get("taskspace_id"),
                 page_label=result.get("page") or state.get("page_label"))
    if result.get("status") == "ok" and state.get("send_state") in ("intent", "sending"):
        state["send_state"] = "sent"
    state.setdefault("read_stats", {"read":0,"r429":0,"r5xx":0,"timeout":0,"waited_s":0})["read"] += 1
    if result.get("status") == "pending":
        return _pending(cwd, state, did, result)
    if result.get("status") != "ok":
        return {"outcome": "UNAVAILABLE", "dispatch_id": did, "reason": result.get("status"), "error": result.get("error")}, 3
    text = result.get("reply_text") or ""
    late = time.time() > state.get("deadline", 0)
    if len(text) > MAX_REPORT_CHARS:
        _persist_raw_reply(cwd, state, text)  # 超長回覆無法解析身分：不算可歸屬
        return _finalize(cwd, state, "INVALID", "reply_too_large", result, 3)
    expected = dict(state["request"])
    if state.get("supplement_id"):
        expected["supplement_id"] = state["supplement_id"]
    raw: list = []
    response, problem = _parse_response(text, expected, raw)
    if repairing and not problem:  # 修正回程：必須回顯修正代號、且不得改內容（比對原回覆的 baseline）
        if response.get("format_repair_id") != fr["fid"]:
            problem = "format_repair_id_not_echoed"
        elif _fmt.baseline_changed(fr["baseline"], _view(response["analysis"]), state["request"]["command"], ()):
            problem = "repair_changed_content"
    if problem == "identity_mismatch" and state.get("supplement_id"):
        prior = [state["request"], *({**state["request"], "supplement_id": s["supplement_id"]}
                                    for s in state.get("supplements", [])[:-1])]
        if any(_parse_response(text, identity)[0] for identity in prior):
            return _pending(cwd, state, did, result)
    # identity 與（含補證世代的）expected 完全相符＝這份回覆屬於本派發；其餘問題碼代表串錯或根本不是結構化回程
    attributable = problem not in ("missing_or_duplicate_gemini_report", "identity_mismatch")
    reply_hash = _persist_raw_reply(cwd, state, text, attributable)
    if repairing:
        fr["collected"] = True  # 修正回程已收；後續存檔落地（NEED_EVIDENCE／INVALID／終態都會 _save）
    sid = state.get("supplement_id")
    if attributable and state.get("send_uncertain"):  # 本派發自己的回覆已回來＝先前「送達未確認」已對帳完成
        state["send_uncertain"] = False
        if state.get("send_state") in ("sending", "uncertain"):
            state["send_state"] = "sent"
        for item in state.get("supplements") or []:
            if item.get("send") == "uncertain" and item.get("supplement_id") == sid:
                item["send"] = "sent"
    if problem:
        if attributable and not repairing and not fr and _is_format(problem):
            return _need_format(cwd, state, did, problem, raw, reply_hash)  # 身分已過、只有格式類問題：第一次不終結
        return _finalize(cwd, state, "INVALID", problem, result, 3)
    try:
        warnings = _verify_evidence(state, response)
    except SeatError as exc:
        return _finalize(cwd, state, "INVALID", str(exc), result, 3)
    analysis = response["analysis"]
    status = analysis["status"]
    digest = reply_hash
    for item in state.get("reply_hashes") or []:  # the one return the parser accepted, recorded next to the owner's reply
        if isinstance(item, dict) and item.get("sha256") == digest:
            item["formal_return"] = response
    state["replies"].append({"sha256": digest, "reply_id": digest[:16], "ts": now()})
    if status == "NEED_EVIDENCE":
        state.update(awaiting="evidence", last_need=analysis.get("evidence_requests"), finished=None)
        final = {"outcome": status, "dispatch_id": did, "supplement_id": state.get("supplement_id"),
                 "evidence_requests": analysis["evidence_requests"],
                 "report_markdown": analysis["report_markdown"], "reviewer": _reviewer(state), "warnings": warnings,
                 **({"format_repaired": True} if repairing else {})}
        state["final"] = final
        state["log_pending"] = [core.build_log_row(state, seat=SEAT, source=SOURCE, now=now(), status="need_evidence",
             outcome=status, reply_id=digest[:16], reply_sha256=digest, phase=state["expected_phase"],
             reviewer=_reviewer(state), warnings=warnings, **({"format_repaired": True} if repairing else {}))]
        _save(cwd, state)
        core.flush_log(cwd, state, SEAT, _save)
        return final, 0
    if status == "INCOMPLETE":
        return _finalize(cwd, state, status, "review_incomplete", result, 3, response=response, warnings=warnings, format_repaired=repairing)
    return _finalize(cwd, state, status, "", result, 0, response=response, warnings=warnings, format_repaired=repairing)


def _need_format(cwd: Path, state: dict, did: str, problem: str, raw: list, digest: str) -> tuple[dict, int]:
    """格式類問題第一次出現：不終結、不算完成席；記 baseline（原回覆能解析多少記多少），等 supplement --format-repair。"""
    first = raw[0] if raw else {}
    src = first.get("analysis") if isinstance(first.get("analysis"), dict) else first
    out = {"outcome": "NEED_FORMAT", "dispatch_id": did, "format_problems": [problem], "not_for_verdict": True,
           "supplement_id": state.get("supplement_id"), "reviewer": _reviewer(state), "warnings": []}
    state["format_repair"] = {"used": 0, "after_reply": digest[:16], "problems": [problem], "carried_supplement_id": state.get("supplement_id"),
                              "components": None, "baseline": {"top": _fmt._snap(_view(src))}}
    state.update(awaiting="format", final=out)
    state["log_pending"] = [core.build_log_row(state, seat=SEAT, source=SOURCE, now=now(), status="need_format", outcome="NEED_FORMAT",
         reply_id=digest[:16], reply_sha256=digest, phase=state["expected_phase"], reviewer=_reviewer(state), warnings=[])]
    _save(cwd, state)
    core.flush_log(cwd, state, SEAT, _save)
    return out, 0


def _finalize(cwd: Path, state: dict, outcome: str, reason: str, transport_result: dict, code: int,
              *, response: dict | None = None, warnings: list[str] | None = None, format_repaired: bool = False) -> tuple[dict, int]:
    did = state["request"]["dispatch_id"]
    analysis = response.get("analysis", {}) if response else {}
    status = {"COMPLETE": "ok", "OK_PARTIAL": "ok_partial", "NEED_EVIDENCE": "need_evidence", "INCOMPLETE": "incomplete", "INVALID": "invalid"}.get(outcome, "unavailable")
    result = {"outcome": outcome, "dispatch_id": did, "reason": reason or None,
              "reviewer": _reviewer(state), "report_markdown": analysis.get("report_markdown"),
              "score": analysis.get("score"), "recommendation": analysis.get("recommendation"),
              "coverage_checked": analysis.get("coverage_checked"), "findings": analysis.get("findings"),
              "reply_file": state.get("reply_file"), "reply_sha256": state.get("reply_sha256"),
              "supplement_id": state.get("supplement_id"), "warnings": warnings or [],
              **({"format_repaired": True} if format_repaired else {})}
    if outcome == "OK_PARTIAL" and core.natural_reply(state):
        result = {"dispatch_id": did, "reply_sha256": state["reply_sha256"], **transport_result}
    state["finished"] = {"ts": now(), "status": status, "outcome": outcome, "phase": state["expected_phase"], "code": code}
    state["final"] = result
    state["awaiting"] = "done"
    last_reply = (state.get("reply_hashes") or [None])[-1]
    reply_hash = last_reply.get("sha256") if isinstance(last_reply, dict) else last_reply
    state["log_pending"] = [core.build_log_row(state, seat=SEAT, source=SOURCE, now=now(), status=status, outcome=outcome,
         reason=reason or None, reply_id=(reply_hash[:16] if reply_hash else None), reply_sha256=reply_hash,
         phase=state["expected_phase"], elapsed_s=max(0, time.time()-datetime.fromisoformat(state["started"]).timestamp()),
         reviewer=_reviewer(state), warnings=warnings or [], **({"format_repaired": True} if format_repaired else {}),
         **({"collect_notes": state["collect_notes"]} if state.get("collect_notes") else {}))]
    _save(cwd, state)
    core.flush_log(cwd, state, SEAT, _save)
    _close_page(cwd, state)
    return result, code


def _close_page(cwd: Path, state: dict) -> None:
    """派發結清後關掉它自己的對話分頁（ego 每個 TaskSpace 上限 8 頁）。盡力而為：關不掉只留著，不改結果。"""
    if state.get("page_closed") or not (state.get("finished") and state.get("taskspace_id") and state.get("page_label")
                                        and re.fullmatch(r"https://gemini\.google\.com/app/[\w-]{6,}", state.get("conv_url") or "")):
        return  # 裸 /app 認不出是哪個派發的分頁：寧可留著
    if _run_ego("close", conv_url=state.get("conv_url"), page_label=state["page_label"], timeout_s=30).get("status") == "closed":
        state["page_closed"] = True
        _save(cwd, state)


def _repair_text(state: dict, fr: dict, fid: str) -> str:
    """格式修正訊息全文（程式依 problems 產生）。修正代號 fid 放在回程頂層 format_repair_id：收集端靠它區分新舊回覆。"""
    ident = dict(state["request"], **({"supplement_id": fr["carried_supplement_id"]} if fr.get("carried_supplement_id") else {}))
    contract = {"protocol": PROTOCOL, "format_repair_id": fid, "identity": ident,
                "analysis": {"status": "COMPLETE | NEED_EVIDENCE | INCOMPLETE", "report_markdown": "繁體中文完整報告，至少 50 個有意義文字字元",
                             "coverage_checked": ["實際檢查的範圍"], "limitations": [],
                             "findings": [{"severity": "Critical | Major | Minor", "title": "發現標題", "claim": "可核對的主張",
                                           "evidence": [{"repo": "owner/name", "sha": "40 位 SHA", "path": "倉庫相對路徑", "lines": "1-5"}]}],
                             "evidence_requests": [], "score": 5 if ident["command"] == "review" else None, "recommendation": "可放行 | 有條件 | 阻擋"}}
    return ("你上一則回覆的格式不合格，問題：\n" + "\n".join(f"- {p}" for p in fr["problems"])
            + "\n\n請照你上一則的審查內容重新輸出一個合格 JSON 區塊（只輸出一個 fenced JSON 區塊）。不重審、不改 status／recommendation／score／findings"
            + "（內容與數量都不變），只調整欄位位置、補包裝、補缺的欄位。原值回顯 protocol、identity"
            + (f"（含 supplement_id {fr['carried_supplement_id']}）" if fr.get("carried_supplement_id") else "")
            + f" 與頂層的 format_repair_id（{fid}）。欄位格式：\n```json\n" + json.dumps(contract, ensure_ascii=False, indent=2) + "\n```")


def _format_repair(a: argparse.Namespace, cwd: Path, state: dict) -> tuple[dict, int]:
    """supplement --format-repair：對 NEED_FORMAT 的派發在同一對話送一次格式修正訊息（每派發最多 1 次，不動補證額度與世代）。"""
    did, fr = state["request"]["dispatch_id"], state.get("format_repair")
    if fr and fr.get("used") == 1 and fr.get("send") in ("intent", "uncertain") and state.get("awaiting") == "reply":
        fr["send"] = "uncertain"  # 上次送出途中中止：視同可能已送達，先 collect 對帳
        state["send_uncertain"] = True
        _save(cwd, state)
        return {"outcome": "SENT", "dispatch_id": did, "format_repair": True, "send_unconfirmed": True,
                "note": "上次格式修正可能已送達；先 collect 對帳，不要重送"}, 0
    if not fr or state.get("finished") or state.get("awaiting") != "format" or fr.get("used") != 0:
        raise SeatError("只有收到 NEED_FORMAT 且還沒修正過才能 --format-repair（每個派發最多 1 次）")
    core.require_web_send(cwd, SEAT, SeatError)  # 送出前重核外送同意與席位啟用（--format-repair 不經一般補證路徑）
    fid = f"{did}-f1"
    prompt = _repair_text(state, fr, fid)
    msg = core.council_dir(cwd) / "web" / f"{did}.format-repair.md"
    msg.parent.mkdir(parents=True, exist_ok=True)
    msg.write_bytes(prompt.encode("utf-8"))
    before = {key: state.get(key) for key in ("awaiting", "deadline", "final")}
    fr.update(used=1, send="intent", fid=fid, file=str(msg), backup=before)
    state.update(awaiting="reply", final=None, deadline=time.time() + 60 * (getattr(a, "timeout_min", None) or DEFAULT_TIMEOUT_MIN))
    _save(cwd, state)
    result = _run_ego("supplement", prompt=prompt, dispatch_id=did, supplement_id=fid, conv_url=state.get("conv_url"),
                      page_label=state.get("page_label") or "p1", timeout_s=60, select=_supplement_select(state))
    if result.get("status") != "sent":
        if _pre_input(result):  # 可證明沒碰輸入框：整個退回，額度不算
            fr.update(used=0, send=None)
            state.update(before)
            _save(cwd, state)
            return {"outcome": "UNAVAILABLE", "dispatch_id": did, "reason": result.get("status"), "error": result.get("error")}, 3
        fr["send"] = "uncertain"
        state["send_uncertain"] = True
        _save(cwd, state)
        return {"outcome": "SENT", "dispatch_id": did, "format_repair": True, "send_unconfirmed": True,
                "note": "原派發待對帳，不重送"}, 0
    fr["send"] = "sent"
    state.update(conv_url=result.get("conv_url") or state.get("conv_url"), model=result.get("model") or state.get("model"),
                 taskspace_id=result.get("taskspace_id") or state.get("taskspace_id"), page_label=result.get("page") or state.get("page_label"))
    _save(cwd, state)
    return {"outcome": "SENT", "dispatch_id": did, "format_repair": True, "reviewer": _reviewer(state)}, 0


def _supplement(a: argparse.Namespace) -> tuple[dict, int]:
    cwd, did = Path(a.cwd), a.dispatch_id
    state = _load(cwd, did)
    if getattr(a, "format_repair", False):
        return _format_repair(a, cwd, state)
    last = (state.get("supplements") or [None])[-1]
    if last and last.get("send") == "intent" and last.get("backup") and state.get("awaiting") == "reply":
        # 上次補證在送出途中中止：視同可能已送達，先 collect 對帳。
        last["send"] = "uncertain"
        state["send_uncertain"] = True
        _save(cwd, state)
        return {"outcome": "SENT", "dispatch_id": did, "supplement_id": last["supplement_id"], "send_unconfirmed": True,
                "note": "上次補證可能已送達；先 collect 對帳，不要重送"}, 0
    if state.get("awaiting") == "format":
        raise SeatError("這個派發在等格式修正：請用 supplement --format-repair（補證額度不受影響）")
    if state.get("finished") or state.get("awaiting") != "evidence":
        raise SeatError("只有 NEED_EVIDENCE 派發可以補證")
    if not getattr(a, "evidence_file", None):
        raise SeatError("補證需要 --evidence-file（只有 --format-repair 不用）")
    if state.get("supplement_rounds", 0) >= 2:
        raise SeatError("同一派發補證已達 2 次；使用 collect --give-up 終結後降級")
    evidence_path = Path(a.evidence_file)
    evidence_bytes = evidence_path.read_bytes()
    if len(evidence_bytes) > MAX_INPUT_BYTES:
        raise SeatError(f"輸入證據超過 {MAX_INPUT_BYTES} bytes：{evidence_path}")
    evidence_digest = hashlib.sha256(evidence_bytes).hexdigest()
    text = evidence_bytes.decode("utf-8-sig")
    evidence = f"\n\n--- 輸入證據：{evidence_path.name}（sha256={evidence_digest}）---\n"
    extra_evidence, extra_digests = _input_files(a)
    evidence += text + extra_evidence
    if len(evidence.encode("utf-8")) > MAX_INPUT_BYTES:
        raise SeatError(f"內嵌證據總量超過 {MAX_INPUT_BYTES} bytes")
    rid = state["request"]["dispatch_id"]
    sid = f"{rid}-s{state.get('supplement_rounds',0)+1}"
    ident = dict(state["request"], supplement_id=sid)
    prompt = ("以下是同一個 Gemini review 派發的補證。只使用新提供的證據回答尚缺項目，並維持原身分欄位；輸出格式與首次派發完全相同，"
              "在 identity 中原值回顯 supplement_id。\n" + json.dumps({"protocol": PROTOCOL, "identity": ident,
              "analysis": {"status":"COMPLETE | NEED_EVIDENCE | INCOMPLETE", "report_markdown":"完整繁體中文報告至少50字",
              "coverage_checked":[],"limitations":[],"findings":[],"evidence_requests":[],
              "score":5 if ident["command"] == "review" else None,"recommendation":""}},
              ensure_ascii=False, indent=2) + "\n\n前次待補項目：\n" + json.dumps(state.get("last_need"), ensure_ascii=False)
              + "\n\n新證據：\n" + evidence)
    supplement_inputs = {**extra_digests, str(evidence_path.resolve()): evidence_digest}
    msg = core.council_dir(cwd) / "web" / f"{rid}.supplement{state['supplement_rounds'] + 1}.md"
    msg.write_bytes(prompt.encode("utf-8"))
    before_send = {key: state.get(key) for key in ("supplement_rounds", "supplement_id", "awaiting", "deadline", "final")}
    state["supplements"].append({"kind": "evidence", "supplement_id": sid, "file": str(msg), "sha256": hashlib.sha256(msg.read_bytes()).hexdigest(),
                                 "input_digests": supplement_inputs, "send": "intent", "backup": before_send})
    state["supplement_rounds"] += 1
    state["supplement_id"] = sid
    state["awaiting"] = "reply"
    state["final"] = None  # 上一世代的 NEED_EVIDENCE 不能被 recovery replay 當成本世代結果
    state["deadline"] = time.time()+60*(getattr(a,"timeout_min",None) or DEFAULT_TIMEOUT_MIN)
    _save(cwd, state)

    def undo(reason: str | None = None) -> None:
        state["supplements"].pop()
        state.update(before_send)
        _save(cwd, state)

    if why := core.web_send_allowed(cwd, SEAT):  # 附件備妥、呼叫瀏覽器前最後一次重核外送同意與席位啟用
        undo()
        return {"outcome": "ERROR", "error": f"policy_denied: {why}"}, 4
    result = _run_ego("supplement", prompt=prompt, dispatch_id=rid, supplement_id=sid, conv_url=state.get("conv_url"),
                      page_label=state.get("page_label") or "p1", timeout_s=60, select=_supplement_select(state))
    if result.get("status") != "sent":
        # 只有可證明尚未送出的失敗才退回。
        if _pre_input(result):
            undo(f"browser_{result.get('status')}:{result.get('error') or ''}_before_input")
            return {"outcome": "UNAVAILABLE", "dispatch_id": rid, "reason": result.get("status"), "error": result.get("error")}, 3
        state["supplements"][-1]["send"] = "uncertain"
        state["send_uncertain"] = True
        _save(cwd, state)
        return {"outcome": "SENT", "dispatch_id": rid, "supplement_id": sid, "send_unconfirmed": True,
                "reason": result.get("status"), "error": result.get("error"),
                "note": "送達未確認；先 collect 對帳，不要重送"}, 0
    state["supplements"][-1]["send"] = "sent"
    state.update(conv_url=result.get("conv_url") or state.get("conv_url"), model=result.get("model") or state.get("model"),
                 taskspace_id=result.get("taskspace_id") or state.get("taskspace_id"), page_label=result.get("page") or state.get("page_label"))
    _save(cwd,state)
    return {"outcome":"SENT","dispatch_id":rid,"supplement_id":sid,"reviewer":_reviewer(state)},0


def _with_lock(handler):
    def run(a):
        def tracking(cwd, did):
            return contextlib.nullcontext()
        return core.run_locked(a, error_type=SeatError, state_path_fn=_state_path, lock=lambda cwd,did: _dispatch_lock(cwd,did),
                               holder_pid=lambda cwd,did: None, orphan=lambda cwd,did: None, orphan_note="",
                               tracking=tracking, handler=handler)
    return run


@contextlib.contextmanager
def _dispatch_lock(cwd: Path, did: str):
    path = _state_path(cwd, did).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with core.file_lock(path, SeatEnvError) as acquired:
        yield acquired


def cmd_dispatch(a):
    why = core.authorize_dispatch(a, SEAT)
    if why:
        return {"outcome": "ERROR", "error": f"policy_denied: {why}"}, 4
    cwd = Path(a.cwd)
    identity = _identity(a)
    if not cwd.is_absolute():
        raise SeatError("--cwd 必須是絕對路徑")
    try:  # 非法候選／強度在建立任何狀態前拒絕：確定未送，入口可作廢輪數登記
        a._web = _web_request(a)
    except SeatError as exc:
        return {"outcome": "ERROR", "error": str(exc), "stage": "pre_input", "send_state": "not_sent"}, 4
    return core.run_dispatch(a, seat=SEAT, lock=lambda path,did: _new_dispatch_lock(path,did), holder_pid=lambda *_: None,
                             tracking=lambda *_: contextlib.nullcontext(), handler=lambda: _send(a))


@contextlib.contextmanager
def _new_dispatch_lock(cwd: Path, did: str):
    path = _state_path(cwd, did).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with core.file_lock(path, SeatEnvError) as acquired:
        yield acquired


cmd_collect = _with_lock(_collect)

cmd_supplement = _with_lock(_supplement)


def cmd_status(a):
    cwd=Path(a.cwd)
    rows, open_ids = core.status_rows(cwd, load=_load, send_state=lambda s:s.get("send_state"), lock=_dispatch_lock, expected_seat=SEAT)
    if a.dispatch_id:
        rows = [row for row in rows if row.get("dispatch_id") == a.dispatch_id]
        open_ids = [dispatch_id for dispatch_id in open_ids if dispatch_id == a.dispatch_id]
    return {"outcome":"STATUS","dispatches":rows,"open":open_ids},0


def cmd_probe(_a):
    result = _run_ego("probe", create_space=True, timeout_s=30)  # TaskSpace 是暫時的（agent 擁有，會消失）；沒有就建，不能因此判橋接不可用
    ready = result.get("status") == "ready"
    return {"outcome":"PROBE","seat":SEAT,"ready":ready,
            **({"model":result.get("model"),"taskspace_id":result.get("taskspace_id"),"page":result.get("page")} if ready else {"reason":result.get("status"),"error":result.get("error")})}, 0 if ready else 3


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        print(json.dumps({"outcome":"ERROR","error":f"參數錯誤：{message}"},ensure_ascii=False))
        raise SystemExit(4)


def parser():
    ap=_Parser(description=__doc__)
    ap.add_argument("--self-check",action="store_true")
    sub=ap.add_subparsers(dest="cmd")
    d=sub.add_parser("dispatch")
    for flag in ("--cwd","--target-repo","--head-sha","--sle-sha","--mission","--task","--stage","--focus"):
        d.add_argument(flag,required=True)
    d.add_argument("--repo-dir")
    d.add_argument("--sle-repo-dir")
    d.add_argument("--command",required=True,choices=sorted(VALID_WORK))
    d.add_argument("--dispatch-id")
    d.add_argument("--base-sha")
    d.add_argument("--sle-repo",default="sleepeeee/sle")
    d.add_argument("--change",default="")
    d.add_argument("--round",type=int,default=1)
    d.add_argument("--phase",choices=["independent"],default="independent")
    d.add_argument("--context-file")
    d.add_argument("--inventory-file")
    d.add_argument("--inventory-inline",action="store_true")
    d.add_argument("--attach",nargs="*")
    d.add_argument("--timeout-min",type=int)
    d.add_argument("--authorized-repo",action="append")
    d.add_argument("--continue-from")
    d.add_argument("--prior-id")
    d.add_argument("--ack-human",action="store_true")
    d.add_argument("--web-current",action="store_true",help="本次略過非強制選模")
    d.add_argument("--web-model",action="append",metavar="MODE",help="候選網頁模式（完整名，可重複，依序試；僅 gemini_web 支援）。缺省＝~/.sle/web-models.json 的模式")
    d.add_argument("--web-effort",metavar="LEVEL",help="思考程度 low|medium|high（需有模式來源；此模式不支援時換下一個候選）。非法值回 invalid_web_model_arg")
    c=sub.add_parser("collect")
    c.add_argument("--cwd",required=True); c.add_argument("--dispatch-id",required=True)
    c.add_argument("--wait-min",type=int,default=1); c.add_argument("--retry",action="store_true")
    c.add_argument("--replay",action="store_true"); c.add_argument("--give-up",action="store_true")
    c.add_argument("--ack-human",action="store_true")
    s=sub.add_parser("supplement")
    s.add_argument("--cwd",required=True); s.add_argument("--dispatch-id",required=True)
    s.add_argument("--evidence-file"); s.add_argument("--timeout-min",type=int)
    s.add_argument("--format-repair",action="store_true",help="NEED_FORMAT 之後送一次格式修正訊息（不需 --evidence-file；每派發 1 次，與補證額度分開）")
    s.add_argument("--phase",choices=["independent","cross_review"]); s.add_argument("--component",action="append")
    s.add_argument("--inventory-file"); s.add_argument("--inventory-inline",action="store_true")
    s.add_argument("--attach",nargs="*"); s.add_argument("--ack-human",action="store_true"); s.add_argument("--resend",action="store_true")
    st=sub.add_parser("status"); st.add_argument("--cwd",required=True); st.add_argument("--dispatch-id")
    sub.add_parser("probe")
    return ap


def _research_turn_self_check() -> None:
    """以離線頁面元素檢查實際送件、收件判斷。"""
    if node := shutil.which("node"):
        fixture = r'''
const assert = require("node:assert/strict");
const prompt = "問題\n證據", conversation = "https://gemini.google.com/app/selfcheck";
const options = {prompt, conversation};
let busy = false, done = true, answerBusy = false, innerBusy = false, editorText = "";
const question = {localName:"user-query", querySelector:() => ({innerText:prompt})};
const answer = {localName:"model-response", getAttribute:a => a === "aria-busy" && answerBusy ? "true" : null,
                querySelector:s => s.startsWith("message-content") ? {innerText:"反例 {"} : s.includes("aria-busy") ? (innerBusy ? {} : null) : done};
let turns = [question, answer];
const location = {href:conversation};
const document = {querySelectorAll:() => turns, querySelector:s => s.includes("contenteditable") ? {innerText:editorText} : busy};
// 研究派發照舊：單一問答、逐字相符才收
assert.equal(turn({prompt}), true);
assert.equal(turn(options), "反例 {");
assert.ok(!turn({...options, prompt:"問題"}));
assert.ok(!turn({...options, conversation:conversation+"2"}));
for (turns of [[answer,question], [question,question], [question,answer,question], [question,answer,answer]]) {
  assert.ok(!turn(options));
}
turns = [question, answer];
busy = true;
assert.ok(!turn(options));
busy = false;
const part = (tag, textContent, children=[]) => ({matches:x => x===tag, textContent, children});
const extra = {nodeType:3, textContent:"ADDITIONAL INSTRUCTION"};
const plain = {children:prompt.split("\n").map(text=>part("p.query-text-line", text)), innerText:prompt + extra.textContent};
plain.childNodes = [...plain.children, extra];
question.querySelector = () => plain;
assert.ok(!turn(options), "研究：夾帶裸文字不收");
delete plain.childNodes;
assert.equal(turn(options), "反例 {", "研究：朗讀標籤外逐行相符可收");
question.querySelector = () => ({children:[part("p.query-text-line", "問題"), part("ul.query-bullet-list", "", [part("li.query-bullet-item", "證據")])]});
assert.ok(!turn(options), "研究：清單渲染不收（照舊）");
question.querySelector = () => ({innerText:prompt});
done = false;
assert.ok(!turn(options));
done = true;
// 工程審查（2026-12-16 定案）：只看網址與第一則回覆寫完，不比題目
const eng = {prompt, conversation, engineering:true};
question.querySelector = () => ({innerText:"完全不同的題目"});
assert.equal(turn(eng), "反例 {", "工程：題目不同仍收");
assert.equal(turn({...eng, prompt:""}), "反例 {", "工程：不需要原題");
for (turns of [[question, answer, question], [question, answer, question, answer]]) assert.equal(turn(eng), "反例 {", "工程：多輪仍收第一則");
turns = [question, answer];
assert.ok(!turn({...eng, conversation:conversation+"2"}), "工程：網址不符不收");
busy = true; assert.ok(!turn(eng), "工程：生成中不收"); busy = false;
answerBusy = true; assert.ok(!turn(eng), "工程：第一則 busy 不收"); answerBusy = false;
innerBusy = true; assert.ok(!turn(eng), "工程：第一則內部 busy 不收"); innerBusy = false;
done = false; assert.ok(!turn(eng), "工程：第一則無複製鈕不收"); done = true;
turns = [question]; assert.ok(!turn(eng), "工程：還沒有回覆不收");
turns = [answer, question]; assert.ok(!turn(eng), "工程：第一個節點不是題目不收");
turns = [question, answer];
// 工程送出確認：輸入框清空＋有題目，不比文字
assert.equal(turn({prompt:"別的", engineering:true}), true, "工程：送出確認不比文字");
editorText = "殘字"; assert.ok(!turn({prompt, engineering:true}), "工程：輸入框有殘字判送達未確認"); editorText = "";
turns = []; assert.ok(!turn({prompt, engineering:true}), "工程：沒有題目判未確認");
// 2026-12-17 改版後的 DOM：section[data-test-id=user-query／model-response]，寫完以 data-turn-status=settled 判定
let status = "settled";
const attrs = (id, extra={}) => a => ({"data-test-id":id, ...extra})[a] ?? null;
const q2 = {localName:"section", getAttribute:attrs("user-query"), querySelector:() => ({innerText:prompt})};
const a2 = {localName:"section", hasAttribute:a => a === "data-turn-status", getAttribute:a => a === "data-turn-status" ? status : attrs("model-response")(a),
            querySelector:s => s.includes("data-model-response-turn-id") ? {innerText:"新版回覆"} : null};
turns = [q2, a2];
assert.equal(turn(eng), "新版回覆", "新版：settled 就收，回覆取自 data-model-response-turn-id");
status = "streaming"; assert.ok(!turn(eng), "新版：還在寫（非 settled）不收"); status = "settled";
assert.equal(turn({prompt:"別的", engineering:true}), true, "新版：送出確認認得新題目節點");
turns = [a2, q2]; assert.ok(!turn(eng), "新版：第一個節點不是題目不收");
'''
        subprocess.run([node, "-"], input="const turn = " + _RESEARCH_TURN + ";\n" + fixture,
                       encoding="utf-8", timeout=10, check=True)


def _quota_page_self_check() -> None:
    """額度頁判斷（只在新對話空白頁比對）、probe 自開頁並關閉、quota_exhausted 與 ui_unavailable 一樣關自己開的頁。"""
    if node := shutil.which("node"):
        fixture = r'''
const assert = require("node:assert/strict");
const blank = "https://gemini.google.com/app";
for (const text of ["您已達到每日用量上限", "你已達用量上限，請稍後", "You've reached your daily limit", "Upgrade to continue"])
  assert.ok(quota({url: blank, text, hasTurns: false}), "空白新對話頁出現額度字樣＝額度用盡：" + text);
assert.ok(!quota({url: blank + "/abcdef123456", text: "已達用量上限", hasTurns: false}), "對話網址不比對");
assert.ok(!quota({url: blank, text: "已達用量上限", hasTurns: true}), "頁內已有對話內容不比對");
assert.ok(!quota({url: blank, text: "你想從哪裡著手？", hasTurns: false}), "正常空白頁不誤判");
'''
        subprocess.run([node, "-"], input="const quota = " + _QUOTA_PAGE + ";\n" + fixture,
                       encoding="utf-8", timeout=10, check=True)
        guard = _EGO_JS[_EGO_JS.index("const guardComposer ="): _EGO_JS.index("    await guardComposer();")]
        fixture = r"""
const assert = require("node:assert/strict");
const p = {action:"dispatch"}, fresh = async()=>true;
let files=[];
const editor = {innerText:"",getClientRects:()=>[1],closest:()=>({querySelectorAll:()=>files})};
const document = {querySelectorAll:q=>q.includes("contenteditable")?[editor]:[]};
const page = {evaluate:async(fn,arg)=>fn(arg)};
const fail = ()=>{throw Error("unsafe")};
(async()=>{
  await guardComposer();
  editor.innerText="草稿";
  await assert.rejects(guardComposer(),/unsafe/);
  editor.innerText="題目\n\n內容";
  files=[{contains(x){return this===x},getAttribute:()=>"移除「a.txt」"}];
  await guardComposer("題目\n內容",["a.txt"]);
  await assert.rejects(guardComposer("題目",["a.txt"]),/unsafe/);
  await assert.rejects(guardComposer("題目 內容",[]),/unsafe/);
  await assert.rejects(guardComposer("題目 內容",["b.txt"]),/unsafe/);
  files.push({contains(x){return this===x},getAttribute:()=>"Remove attachment private.pdf"});
  await assert.rejects(guardComposer("題目 內容",["a.txt"]),/unsafe/);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        subprocess.run([node, "-"], input=guard + fixture, encoding="utf-8", timeout=10, check=True)
        reader = _EGO_JS[_EGO_JS.index("const readTurn ="): _EGO_JS.index("const emit =")]
        native = _EGO_JS[_EGO_JS.index("    if (p.native) {\n      const label ="): _EGO_JS.index("    let prevText =")]
        fixture = r"""
const assert = require("node:assert/strict");
const p = {native:true, conv_url:"U"}, researchTurn = 1, task = {spaceId:7};
const tab = (label, text, url="U") => ({label, closed:false, reads:0, async goto(u){ this.at = url === "slow" ? "" : url === "V" ? "V" : u; if (url === "slow") throw Error("timeout"); },
  url:async function(){ return this.at }, async waitForTimeout(){},
  evaluate:async function(f){ this.reads++; return f !== researchTurn ? {questions:1,replies:1} : text === "growing" ? "字".repeat(Math.ceil(this.reads / 3)) : text; }});
const at = t => (t.at = "U", t);  // 原分頁已停在原對話；另開的頁要 goto 之後才在
const run = async (page, fresh) => {
  let opened, out, waitMs = 0, until = Date.now() + 30;
  const openPage = async()=>{ page = undefined; if (!fresh) throw Error("Page budget reached"); return opened = fresh; };
  const emit = v=>{out=v}, closeTemp = async()=>{ if (opened) opened.closed = true; }, process = {exit(){throw "exit"}};
  const now = Date.now; let t = now(); Date.now = ()=>t += 5;
  try { await (async()=>{ __NATIVE__ })(); } catch (e) { if (e !== "exit") throw e; } finally { Date.now = now; }
  return out;
};
(async()=>{
  const spare = tab("p9","另頁"), later = {status:"pending",taskspace_id:7,page:"p1"};
  assert.equal((await run(at(tab("p1","原頁")), spare)).reply_text, "原頁");
  assert.deepEqual([spare.reads, spare.closed], [0, false]);
  assert.equal((await run(at(tab("p1",false)), spare)).reply_text, "另頁");
  assert.equal(spare.closed, true);
  // 還沒寫完、還在變動、被導到別處、開頁逾時：都繼續待收，另開的頁要關
  for (const t of [tab("p9",false), tab("p9","growing"), tab("p9","別的對話","V"), tab("p9","另頁","slow")]) {
    assert.deepEqual(await run(at(tab("p1","growing")), t), later);
    assert.equal(t.closed, true);
  }
  assert.deepEqual(await run(at(tab("p1",false)), null), later);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        subprocess.run([node, "-"], input=reader + fixture.replace("__NATIVE__", native), encoding="utf-8", timeout=10, check=True)
        selector = _EGO_JS[_EGO_JS.index("async function selectGemini"): _EGO_JS.index("const researchTurn =")]
        fixture = r"""
const assert = require("node:assert/strict");
let clicks = 0, rows;
const row = (innerText, checked=false, disabled=false) => ({
  innerText, disabled, getAttribute:k=>k==="aria-checked"?String(checked):null, querySelectorAll:()=>[],
  click(){clicks++; rows=[row(innerText,true)]}
});
const menu = {innerText:"",querySelectorAll:()=>rows};
const document = {querySelector:()=>({closest:()=>menu}),querySelectorAll:()=>[]};
const page = {evaluate:(fn,arg)=>fn(arg),click(){},waitForSelector(){},waitForTimeout(){},keyboard:{press(){}},async waitForFunction(){}};
const select = (...models) => selectGemini(page,{models});
(async()=>{
  rows=[row("check_small\nDeep analysis\nNeon", true)];
  assert.equal((await select()).model,"Neon");
  assert.equal((await select("Neon")).model,"Neon");
  rows=[row("全天候貼心協助\n氦"),row("check_small\n深入分析\nNeon", true)];
  assert.equal((await select("Hydrogen")).model,"Hydrogen"); clicks=0;
  rows=[row("check_small\nDeep analysis\nNeon", true)];
  for(const name of ["4 Neon","Deep analysis","check_small"]) await assert.rejects(select(name),/model_unavailable/);
  rows=[row("自動\n簡介",true),row("說明\nCarbon",false,true),row("中等\nMedium")];
  assert.equal((await select()).model,"自動");
  for(const name of ["Carbon","Medium"]) await assert.rejects(select(name),/model_unavailable/);
  rows=[row("說明\nNeon",true),row("說明\nNeon")];
  assert.equal((await select()).model,null);
  await assert.rejects(select("Neon"),/model_unavailable/);
  assert.equal(clicks,0);
  rows=[row("Neon\nFast",true)];
  await assert.rejects(select("Fast"),/model_unavailable/);
  rows=[row("說明\n4 Neon")];
  assert.equal((await select("4 Neon")).model,"4 Neon");
  assert.equal(clicks,1);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        subprocess.run([node, "-"], input=selector + fixture, encoding="utf-8", timeout=10, check=True)
    assert "quota_exhausted" in _PRE_INPUT_STATUS, "額度頁要算送出前失敗（確認沒送出，才會換家）"
    assert 'p.action === "dispatch" || p.action === "probe"' in _EGO_JS, "probe 自開一頁，不借用既有（可能正顯示別的待收對話的）分頁"
    assert '["collect", "probe"].includes(p.action) && opened' in _EGO_JS and \
        'if (!["login_required", "human_verification"].includes(probe.status)) await closeTemp();' in _EGO_JS, "probe 用完要關自己開的頁（登入／驗證頁除外）"
    assert '["ui_unavailable", "quota_exhausted"].includes(probe.status)) await discard();' in _EGO_JS, "quota_exhausted 與 ui_unavailable 一樣關閉自己開的頁"
    assert "ownConv && (!page ||" in _EGO_JS, "收件／補件遇到被借用的既有對話頁時改開自己的頁，不導走它"
    assert "page.click('css=a[aria-label=\"新對話\"]'" not in _EGO_JS and "const fresh = async () =>" in _EGO_JS, \
        "新對話判定看結構（裸 /app、無對話紀錄），不靠會改版的文字與按鈕標籤"
    assert 'entered = true;\n    await page.press(box, "Enter");' in _EGO_JS and \
        'const preInput = p.action === "dispatch" && !entered;' in _EGO_JS, "派發按 Enter 前的例外一律標 pre_input（確定沒送出），可換席"
    for conflict in ({"after_send":True}, {"send_message_id":"x"}, {"message_id":"id"}, {"conv_url":GEMINI_URL+"/example"}, {"phase":"after_send"}, {"send_uncertain":True}):
        assert not _pre_input({"status":"error", "stage":"pre_input", **conflict})
    assert _pre_input({"status": "error", "error": "page.click timed out after 3015ms", "stage": "pre_input"}), "JS 帶 pre_input 的未知例外視為沒送出"
    assert 'e.innerText.split("\\n")[0]' not in _EGO_JS, "比對選單項目文字要略過勾選圖示行（check_small），不能只取第一行"
    assert 'button[aria-label^="所選模型"]' in _EGO_JS and "所選模型[：:]" in _EGO_JS, "模式挑選器認得 2026-12-17 改版後的「所選模型：X」標籤"
    assert _EGO_JS.index("unsafe_composer") < _EGO_JS.index("page.setInputFiles(") < _EGO_JS.index("keyboard.paste(p.prompt)") < _EGO_JS.index("entered = true;") \
        and 'await page.keyboard.press("Delete")' not in _EGO_JS, "空白檢查後才上傳，不能先刪草稿"
    assert _EGO_JS.index("page.setInputFiles(") < _EGO_JS.index("entered = true;") and '"upload_failed:"' in _EGO_JS, \
        "附件在按 Enter 前上傳；上傳失敗標 pre_input（確定沒送出）"
    with tempfile.TemporaryDirectory() as tmp:
        ctx, att = Path(tmp) / "ctx.md", Path(tmp) / "own__repo.diff"
        ctx.write_text("題目", encoding="utf-8"); att.write_text("DIFF-BODY", encoding="utf-8")
        text, dig = _input_files(argparse.Namespace(context_file=str(ctx), inventory_file=None, attach=[str(att)]), upload=True)
        assert "題目" in text and "DIFF-BODY" not in text and "上傳附件：own__repo.diff（sha256=" in text and str(att.resolve()) in dig, \
            "上傳模式：附件內容不貼進 prompt，只列檔名與 sha256，摘要照記"


def _self_check():
    global _run_ego, _identity, _input_files
    from types import SimpleNamespace
    _research_turn_self_check()
    _quota_page_self_check()
    core.self_check()
    # 派發必須在空白新對話：判斷看網址（裸 /app），不能只看整頁文字（舊對話頁也含 "Ask Gemini"，2026-12-01 實測會接在舊對話後面）
    # 裸 /app 的派發：不同 dispatch_id 必須得到不同 context_id（否則所有席位算成同一個 context）
    _s = lambda d: {"conv_url": "https://gemini.google.com/app", "taskspace_id": 1, "page_label": "p1", "request": {"dispatch_id": d}}
    assert _reviewer(_s("a"))["context_id"] != _reviewer(_s("b"))["context_id"], "裸 /app 的兩次派發不得共用 context_id"
    assert _reviewer({**_s("a"), "conv_url": "https://gemini.google.com/app/abcdef123456"})["context_id"] != _reviewer(_s("a"))["context_id"]
    guard = _EGO_JS.index('p.action === "dispatch" && !/^https:')
    assert 'await page.goto("https://gemini.google.com/app"' in _EGO_JS[guard:guard + 400], "dispatch 前的網址守門被改掉了"
    transport_calls = []
    real_transport = _run_ego
    saved_policy_env = {k: os.environ.pop(k, None) for k in (core.WEB_TOKEN_ENV,)}
    real_identity, real_inputs = _identity, _input_files
    try:
        _identity = lambda *_: (_ for _ in ()).throw(AssertionError("identity read before token denial"))
        _input_files = lambda *_: (_ for _ in ()).throw(AssertionError("inputs read before token denial"))
        denied, rc = cmd_dispatch(SimpleNamespace(cwd=str(Path(tempfile.gettempdir()).resolve()), command="review"))
        assert rc == 4 and denied["outcome"] == "ERROR" and "seats.py" in denied["error"], "沒有派發權杖必須在讀輸入之前拒絕"
    finally:
        _identity, _input_files = real_identity, real_inputs
        for key, value in saved_policy_env.items():
            if value is not None:
                os.environ[key] = value

    def dispatch(a_):  # 派發權杖是一次性的，每次派發前重設
        os.environ[core.WEB_TOKEN_ENV] = "t" * 16
        return cmd_dispatch(a_)
    try:
        def flaky_transport(action, **kw):
            transport_calls.append((action, kw.get("page_label"), kw.get("new_page")))
            if len(transport_calls) < 3:
                return {"status":"error", "error":"page_input_failed:Input.insertText timeout", "stage":"pre_input"}
            return {"status":"sent", "page":"p2"}
        _run_ego = flaky_transport
        assert _dispatch_with_page_recovery("fixture", "gemini-recovery-check")["status"] == "sent"
        assert transport_calls == [("dispatch", "p1", False), ("dispatch", "p2", True),
                                   ("dispatch", "p3", True)], transport_calls
        transport_calls.clear()
        _run_ego = lambda action, **kw: {"status":"error", "error":"submit state uncertain"}
        assert _dispatch_with_page_recovery("fixture", "gemini-no-retry-check")["status"] == "error"
    finally:
        _run_ego = real_transport
    ident={"dispatch_id":"gemini-1234567890ab","command":"review","target_repo":"o/r","head_sha":"a"*40,
           "base_sha":None,"contract_repo":"sleepeeee/sle","contract_sha":"b"*40,"stage":"ship","change":"x","round":1,"phase":"independent"}
    good={"protocol":PROTOCOL,"identity":ident,"analysis":{"status":"COMPLETE","report_markdown":"這是一份完整的繁體中文審查報告，說明實際覆蓋、限制與證據。"*2,
        "coverage_checked":["source code"],"limitations":[],"findings":[],"evidence_requests":[],"score":5,"recommendation":"有條件"}}
    text="```json\n"+json.dumps(good,ensure_ascii=False)+"\n```"
    assert _parse_response(text,ident)[1]==""
    stale=dict(good,identity={**ident,"dispatch_id":"wrong-id"})
    assert _parse_response("```json\n"+json.dumps(stale)+"\n```",ident)[1]=="identity_mismatch"
    assert _parse_response(text+"\n"+text,ident)[1]=="missing_or_duplicate_gemini_report"
    bad={**good,"analysis":{**good["analysis"],"report_markdown":"no"}}
    assert _parse_response("```json\n"+json.dumps(bad)+"\n```",ident)[1]=="report_too_short"
    unframed = "Gemini 說了\nJSON\n" + json.dumps(good, ensure_ascii=False)
    assert _parse_response(unframed, ident)[1] == ""
    with tempfile.TemporaryDirectory(prefix="sle-gemini-input-pin-") as temp:
        root = Path(temp)
        payload = b"exact input bytes"
        digest = hashlib.sha256(payload).hexdigest()
        source = root / "input.md"
        source.write_bytes(payload)
        body, pinned = _input_files(argparse.Namespace(context_file=str(source), inventory_file=None, attach=[]))
        assert payload.decode() in body and pinned == {str(source.resolve()): digest}, "派發記下的雜湊就是內嵌進 prompt 的位元組"
    # 附件型證據（2026-12-01 真實 Gemini 往返：研究證據是內嵌的本地檔，不在授權 SHA 的倉庫裡，原驗證只認倉庫檔 → evidence_path_missing）
    att = {"source_type": "uploaded_attachment", "path": "C:/x/criteria.md", "sha256": "ab" * 32}
    with_att = {**good, "analysis": {**good["analysis"], "status": "COMPLETE", "findings": [
        {"severity": "Major", "title": "判準缺拒絕條件", "claim": "未指定何時算不通過", "evidence": [att]}]}}
    resp_att, prob_att = _parse_response("```json\n" + json.dumps(with_att, ensure_ascii=False) + "\n```", ident)
    assert prob_att == "" and resp_att, f"附件型證據應通過解析：{prob_att}"
    st_att = {"request": {**ident, "authorized_repos": []}, "bridge_cwd": ".", "input_digests": {"C:/y/criteria.md": "AB" * 32}}
    assert _verify_evidence(st_att, resp_att) == [], "名稱與雜湊對得上送出的附件就接受（不查倉庫）"
    assert _verify_evidence({**st_att, "input_digests": {}, "supplements": [{"input_digests": st_att["input_digests"]}]}, resp_att) == []
    for label, st_bad in (("雜湊不符", {**st_att, "input_digests": {"C:/y/criteria.md": "cd" * 32}}), ("沒有送出附件", {**st_att, "input_digests": {}}),
                          ("檔名不符", {**st_att, "input_digests": {"C:/y/other.md": "ab" * 32}})):
        try:
            _verify_evidence(st_bad, resp_att)
            raise AssertionError(f"附件型證據必須拒絕：{label}")
        except SeatError:
            pass
    bad_sha = {**with_att, "analysis": {**with_att["analysis"], "findings": [{**with_att["analysis"]["findings"][0], "evidence": [{**att, "sha256": "zz"}]}]}}
    assert _parse_response("```json\n" + json.dumps(bad_sha, ensure_ascii=False) + "\n```", ident)[1] == "evidence_reference_invalid"
    # state 沒有 sle_repo_dir：Path("").is_dir() 是 True，舊程式會 KeyError（真實 Gemini collect 踩到）
    st_repo = {"request": {**ident, "authorized_repos": []}, "bridge_cwd": ".", "input_digests": {}}
    repo_resp = {**good, "analysis": {**good["analysis"], "findings": [{"severity": "Minor", "title": "x", "claim": "y",
                                                                         "evidence": [{"repo": "sleepeeee/sle", "sha": "b" * 40, "path": "a.py", "lines": "1"}]}]}}
    try:
        _verify_evidence(st_repo, repo_resp)
    except SeatError:
        pass  # 查不到檔是合法的拒絕；重點是不得 KeyError
    real_transport = _run_ego
    try:
        from unittest.mock import patch
        with tempfile.TemporaryDirectory(prefix="sle-gemini-selfcheck-") as temp, patch.dict(os.environ):
            root = Path(temp)
            (root / ".rsx").mkdir()
            config = root / "global.json"
            config.write_text(json.dumps({"consent": {"web_transfer": "allow"}}), encoding="utf-8")
            os.environ["SLE_POLICY_GLOBAL"] = str(config)
            os.environ.pop("SLE_POLICY_SET", None)
            reply_state = {"request": {"dispatch_id": "gemini-reply-immutable"}, "reply_hashes": []}
            first_reply = _persist_raw_reply(root, reply_state, "first reply")
            second_reply = _persist_raw_reply(root, reply_state, "supplement reply")
            assert first_reply != second_reply and Path(reply_state["reply_hashes"][0]["path"]).read_text(encoding="utf-8") == "first reply"
            assert Path(reply_state["reply_hashes"][1]["path"]).read_text(encoding="utf-8") == "supplement reply"
            dispatch_id = "gemini-selfcheck-1234"
            def fake_transport(action, **kw):
                if action in ("dispatch", "supplement"):
                    return {"status":"sent","conv_url":"https://gemini.google.com/app/selfcheck",
                            "taskspace_id":5,"page":"p1","model":"Hydrogen"}
                if action == "collect":
                    collected = _load(root, dispatch_id)
                    request = collected["request"]
                    if collected["supplement_id"]:
                        request = {**request, "supplement_id": collected["supplement_id"]}
                    response = {"protocol":PROTOCOL,"identity":request,"analysis":{
                        "status":"COMPLETE","report_markdown":"這是足夠完整的模擬報告，確認 state、log 與原始回程保存正常。"*3,
                        "coverage_checked":["provided fixture"],"limitations":[],"findings":[],
                        "evidence_requests":[],"score":None,"recommendation":"可放行"}}
                    return {"status":"ok","reply_text":"Gemini 說了\nJSON\n"+json.dumps(response,ensure_ascii=False),
                            "conv_url":"https://gemini.google.com/app/selfcheck","taskspace_id":5,"page":"p1","model":"Hydrogen"}
                if action == "close":  # 結清後只關本派發對話所在的分頁
                    assert kw == {"conv_url": "https://gemini.google.com/app/selfcheck", "page_label": "p1", "timeout_s": 30}, kw
                    return {"status": "closed"}
                raise AssertionError(action)
            _run_ego = fake_transport
            initial = root / "initial.md"
            initial.write_text("initial input", encoding="utf-8")
            args = argparse.Namespace(cwd=str(root), repo_dir=str(root), sle_repo_dir=None, command="muse",
                dispatch_id=dispatch_id, target_repo="local/fixture", head_sha="a"*40, base_sha=None,
                sle_repo="sleepeeee/sle", sle_sha="b"*40, mission="smoke", task="transport check",
                stage="muse", change="selfcheck", round=1, focus="verify lifecycle", phase="independent",
                authorized_repo=[], context_file=str(initial), inventory_file=None, inventory_inline=False, attach=[], timeout_min=1)
            sent, sent_code = dispatch(args)
            assert sent["outcome"] == "SENT" and sent_code == 0, sent
            state = _load(root, dispatch_id)
            assert state["input_digests"][str(initial.resolve())] == hashlib.sha256(initial.read_bytes()).hexdigest(), \
                "Gemini dispatch must bind the exact bytes embedded in the transmitted prompt"
            state["awaiting"] = "evidence"
            _save(root, state)
            evidence = root / "requested.md"
            evidence.write_text("requested evidence", encoding="utf-8")
            attach = root / "annex.md"
            attach.write_text("supplement annex", encoding="utf-8")
            supplement_args = SimpleNamespace(cwd=str(root), dispatch_id=dispatch_id,
                evidence_file=str(evidence), attach=[str(attach)], timeout_min=1)
            _run_ego = lambda *_args, **_kwargs: {"status": "ui_unavailable"}
            failed, failed_code = _supplement(supplement_args)
            after_failure = _load(root, dispatch_id)
            assert failed["outcome"] == "UNAVAILABLE" and failed_code == 3
            assert after_failure["awaiting"] == "evidence" and not after_failure["supplements"]
            _run_ego = fake_transport
            supplemented, sup_code = _supplement(supplement_args)
            assert supplemented["outcome"] == "SENT" and sup_code == 0
            receipt = _load(root, dispatch_id)["supplements"][0]
            assert "supplement annex" in Path(receipt["file"]).read_text(encoding="utf-8")
            assert set(receipt["input_digests"]) == {str(evidence.resolve()), str(attach.resolve())}
            out, code = _collect(argparse.Namespace(cwd=str(root), dispatch_id=dispatch_id, wait_min=0, give_up=False))
            assert out["outcome"] == "COMPLETE" and code == 0 and out["reply_sha256"], out
            assert _load(root, dispatch_id).get("page_closed") is True
            log_path = _cdir(root) / f"log.{SEAT}.jsonl"
            calls_before_replay = len(log_path.read_text(encoding="utf-8").splitlines())
            replayed, replay_code = _collect(argparse.Namespace(cwd=str(root), dispatch_id=dispatch_id,
                                                               wait_min=0, give_up=False, replay=True))
            assert replayed["outcome"] == "COMPLETE" and replayed["recovered"] and replay_code == 0
            assert len(log_path.read_text(encoding="utf-8").splitlines()) == calls_before_replay
            state = _load(root, dispatch_id)
            assert state["send_state"] == "sent" and Path(state["reply_file"]).is_file(), state
            assert state["request_sha256"] == hashlib.sha256(Path(state["request_file"]).read_bytes()).hexdigest()
            rows = [json.loads(line) for line in (_cdir(root)/f"log.{SEAT}.jsonl").read_text(encoding="utf-8").splitlines()]
            assert [row["status"] for row in rows] == ["dispatch_start","ok"], rows
            # --- 格式容錯（design 決策 6）：身分先驗、白名單、一次修正、baseline、NEED_FORMAT ---
            for code_, want in (("analysis_missing", True), ("findings_missing", True), ("finding_severity_invalid", False), ("evidence_requests_missing", True),
                                ("identity_mismatch", False), ("missing_or_duplicate_gemini_report", False), ("report_too_short", False), ("coverage_missing", False),
                                ("review_score_invalid", False), ("invalid_status", False), ("evidence_reference_invalid", False), ("repair_changed_content", False),
                                ("format_repair_id_not_echoed", False), ("reply_too_large", False)):
                assert _is_format(code_) is want, f"白名單歸類 {code_}：應為 {want}"
            gscript: dict = {}
            fmt_sends: list = []

            def fmt_transport(action, **kw):
                if action in ("dispatch", "supplement"):
                    fmt_sends.append((action, kw.get("supplement_id")))
                    return {"status": "sent", "conv_url": "https://gemini.google.com/app/selfcheck", "taskspace_id": 5, "page": "p1", "model": "Hydrogen"}
                if action == "collect":
                    text_ = gscript.get("reply", "")
                    if (kw.get("supplement_id") or kw.get("dispatch_id")) not in text_:  # 模擬 JS：只回含本世代代號的最新回覆
                        return {"status": "pending"}
                    return {"status": "ok", "reply_text": text_, "conv_url": "https://gemini.google.com/app/selfcheck", "taskspace_id": 5, "page": "p1", "model": "Hydrogen"}
                if action == "close":
                    return {"status": "kept"}
                raise AssertionError(action)
            _run_ego = fmt_transport

            def mk(did, **kw):
                a_ = argparse.Namespace(**{**vars(args), "dispatch_id": did, "command": "review", "stage": "review", **kw})
                out_, code_ = dispatch(a_)
                assert out_["outcome"] == "SENT", out_
                return did

            fnd = lambda sev="Minor", t="t1": {"severity": sev, "title": t, "claim": "c1",
                                               "evidence": [{"repo": "local/fixture", "sha": "a"*40, "path": "a.py", "lines": "1"}]}

            def greply(did, sid=None, fid=None, drop=(), top=None, **an):
                ident_ = dict(_load(root, did)["request"], **({"supplement_id": sid} if sid else {}))
                analysis_ = {"status": "COMPLETE", "report_markdown": "這是足夠完整的模擬報告，確認格式修正流程正常運作。" * 3, "coverage_checked": ["fixture"],
                             "limitations": [], "findings": [fnd()], "evidence_requests": [], "score": 5, "recommendation": "有條件"}
                analysis_.update(an)
                for k_ in drop:
                    analysis_.pop(k_, None)
                body_ = {"protocol": PROTOCOL, "identity": ident_, **({"format_repair_id": fid} if fid else {}), "analysis": analysis_, **(top or {})}
                return "```json\n" + json.dumps(body_, ensure_ascii=False) + "\n```"

            gcol = lambda did: _collect(argparse.Namespace(cwd=str(root), dispatch_id=did, wait_min=0, give_up=False))
            gfix = lambda did, **kw: _supplement(argparse.Namespace(cwd=str(root), dispatch_id=did, format_repair=True, evidence_file=None, timeout_min=1, **kw))
            glog = lambda did: [r for r in (json.loads(l) for l in (_cdir(root) / f"log.{SEAT}.jsonl").read_text(encoding="utf-8").splitlines()) if r["dispatch_id"] == did]

            # G1 缺 findings（格式類）→ NEED_FORMAT（非終態、不算完成席）→ 修正 → COMPLETE 且標 format_repaired
            d1 = mk("gemini-fmt-000001")
            gscript["reply"] = greply(d1, drop=("findings",))
            out, code = gcol(d1)
            st1 = _load(root, d1)
            assert out["outcome"] == "NEED_FORMAT" and code == 0 and out["not_for_verdict"] and out["format_problems"] == ["findings_missing"], out
            assert st1["awaiting"] == "format" and not st1.get("finished") and not st1["supplements"] and st1["format_repair"]["used"] == 0, st1
            assert st1["format_repair"]["baseline"]["top"] == {"status": "COMPLETE", "verdict": "有條件", "score": 5}, st1["format_repair"]
            assert [r["status"] for r in glog(d1)] == ["dispatch_start", "need_format"], glog(d1)
            assert gcol(d1)[0]["outcome"] == "NEED_FORMAT" and gcol(d1)[0].get("recovered"), "還沒送修正時 collect 只重述"
            try:
                _supplement(argparse.Namespace(cwd=str(root), dispatch_id=d1, evidence_file=str(evidence), timeout_min=1))
                raise AssertionError("等格式修正時一般補證應被拒")
            except SeatError:
                pass
            out, code = gfix(d1)
            assert out["outcome"] == "SENT" and out["format_repair"] and fmt_sends[-1] == ("supplement", f"{d1}-f1"), out
            msg1 = Path(_load(root, d1)["format_repair"]["file"]).read_text(encoding="utf-8")
            assert "findings_missing" in msg1 and f"{d1}-f1" in msg1 and "不重審" in msg1, msg1
            try:
                gfix(d1)
                raise AssertionError("第二次 --format-repair 應被拒")
            except SeatError:
                pass
            assert gcol(d1)[0]["outcome"] == "PENDING", "修正回覆還沒到：舊回覆不含修正代號，不得被當成新回覆"
            gscript["reply"] = greply(d1, fid=f"{d1}-f1")
            out, code = gcol(d1)
            assert out["outcome"] == "COMPLETE" and code == 0 and out["format_repaired"] is True, out
            assert [r["status"] for r in glog(d1)] == ["dispatch_start", "need_format", "ok"] and glog(d1)[-1]["format_repaired"], glog(d1)
            # G2 修正後仍不合格／沒回顯修正代號／改了內容 → INVALID
            for label, tag, kw in (("仍缺", "findings_missing", dict(drop=("findings",))), ("修正代號只在內文", "format_repair_id_not_echoed", dict(fid=None)),
                                   ("改 score", "repair_changed_content", dict(score=9)), ("改 recommendation", "repair_changed_content", dict(recommendation="阻擋"))):
                d2 = mk(f"gemini-fmt-g2{abs(hash(label)) % 10**6:06d}")
                gscript["reply"] = greply(d2, drop=("findings",))
                assert gcol(d2)[0]["outcome"] == "NEED_FORMAT"
                gfix(d2)
                gscript["reply"] = greply(d2, **{"fid": f"{d2}-f1", **kw})
                if kw.get("fid", 1) is None:  # 代號沒放在頂層欄位：JS 的子字串比對仍會收到，驗證端必須擋
                    gscript["reply"] = greply(d2, limitations=[f"{d2}-f1"])
                out, code = gcol(d2)
                assert out["outcome"] == "INVALID" and code == 3 and tag in out["reason"] and not out.get("format_repaired"), (label, out)
            # G3 baseline 有 finding 數：修正多一條 finding 算改內容；不合法嚴重度不給修正（baseline 防不了降級），直接 INVALID
            d3 = mk("gemini-fmt-000003")
            gscript["reply"] = greply(d3, status="NEED_EVIDENCE", evidence_requests=[], findings=[fnd()])
            out, _ = gcol(d3)
            assert out["format_problems"] == ["evidence_requests_missing"] and _load(root, d3)["format_repair"]["baseline"]["top"]["findings"] == 1, out
            gfix(d3)
            gscript["reply"] = greply(d3, fid=f"{d3}-f1", status="NEED_EVIDENCE", evidence_requests=["提供 council.md"], findings=[fnd(), fnd("Minor", "t2")])
            out, _ = gcol(d3)
            assert out["outcome"] == "INVALID" and "repair_changed_content" in out["reason"], out
            d3 = mk("gemini-fmt-000033")
            gscript["reply"] = greply(d3, findings=[fnd("blocker")])
            out, _ = gcol(d3)
            assert out["outcome"] == "INVALID" and "finding_severity_invalid" in out["reason"] and not _load(root, d3).get("format_repair"), out
            # G3b 修正回程把 status 從 COMPLETE 改 NEED_EVIDENCE → INVALID repair_changed_content
            d3 = mk("gemini-fmt-000034")
            gscript["reply"] = greply(d3, drop=("findings",))
            gcol(d3)
            gfix(d3)
            gscript["reply"] = greply(d3, fid=f"{d3}-f1", status="NEED_EVIDENCE", evidence_requests=["提供 council.md"])
            out, _ = gcol(d3)
            assert out["outcome"] == "INVALID" and "repair_changed_content" in out["reason"], out
            # G3c（M-1）修正回程本身是 NEED_EVIDENCE：之後一般補證的回程不得再被當成修正回程（否則永遠 PENDING）
            d3 = mk("gemini-fmt-000035")
            gscript["reply"] = greply(d3, status="NEED_EVIDENCE", evidence_requests=[], findings=[fnd()])
            gcol(d3)
            gfix(d3)
            gscript["reply"] = greply(d3, fid=f"{d3}-f1", status="NEED_EVIDENCE", evidence_requests=["提供 council.md"], findings=[fnd()])
            out, _ = gcol(d3)
            assert out["outcome"] == "NEED_EVIDENCE" and out["format_repaired"] is True and _load(root, d3)["format_repair"]["collected"], out
            sid3 = _supplement(argparse.Namespace(cwd=str(root), dispatch_id=d3, evidence_file=str(evidence), attach=[], timeout_min=1))[0]["supplement_id"]
            gscript["reply"] = greply(d3, sid=sid3)
            out, _ = gcol(d3)
            assert out["outcome"] == "COMPLETE" and out.get("supplement_id") == sid3, out
            # G4 身分不過、非白名單問題一律直接 INVALID，不留格式修正狀態
            d4 = mk("gemini-fmt-000004")
            gscript["reply"] = greply(d4, drop=("findings",)).replace(d4, "gemini-other-000099")
            out, code = gcol(d4)
            assert out["outcome"] in ("INVALID", "PENDING") and out["outcome"] != "NEED_FORMAT" and not _load(root, d4).get("format_repair"), out
            d4 = mk("gemini-fmt-000044")
            gscript["reply"] = greply(d4, report_markdown="no")
            out, code = gcol(d4)
            assert out["outcome"] == "INVALID" and out["reason"] == "report_too_short" and not _load(root, d4).get("format_repair"), out
            # G5 補證回程格式錯：NEED_FORMAT 沿用原 supplement_id；修正回程要回顯同一世代；補證次數不變
            d5 = mk("gemini-fmt-000005")
            gscript["reply"] = greply(d5, status="NEED_EVIDENCE", evidence_requests=["提供 council.md"], findings=[])
            assert gcol(d5)[0]["outcome"] == "NEED_EVIDENCE"
            out, _ = _supplement(argparse.Namespace(cwd=str(root), dispatch_id=d5, evidence_file=str(evidence), attach=[], timeout_min=1))
            assert out["outcome"] == "SENT", out
            sid5 = out["supplement_id"]
            gscript["reply"] = greply(d5, sid=sid5, drop=("findings",))
            out, _ = gcol(d5)
            st5 = _load(root, d5)
            assert out["outcome"] == "NEED_FORMAT" and st5["format_repair"]["carried_supplement_id"] == sid5 and st5["supplement_rounds"] == 1, out
            gfix(d5)
            assert _load(root, d5)["supplement_rounds"] == 1 and _load(root, d5)["supplement_id"] == sid5, "格式修正不動補證世代與次數"
            gscript["reply"] = greply(d5, fid=f"{d5}-f1")  # 缺 supplement_id 的 identity：身分不符 → 直接 INVALID
            out, _ = gcol(d5)
            assert out["outcome"] in ("INVALID", "PENDING") and not out.get("format_repaired"), out
            d5 = mk("gemini-fmt-000055")
            gscript["reply"] = greply(d5, status="NEED_EVIDENCE", evidence_requests=["提供 council.md"], findings=[])
            gcol(d5)
            sid5 = _supplement(argparse.Namespace(cwd=str(root), dispatch_id=d5, evidence_file=str(evidence), attach=[], timeout_min=1))[0]["supplement_id"]
            gscript["reply"] = greply(d5, sid=sid5, drop=("findings",))
            gcol(d5)
            gfix(d5)
            gscript["reply"] = greply(d5, sid=sid5, fid=f"{d5}-f1")
            out, _ = gcol(d5)
            assert out["outcome"] == "COMPLETE" and out["format_repaired"] is True and out["supplement_id"] == sid5 and _load(root, d5)["supplement_rounds"] == 1, out
            # G6 送出前失敗不吃修正額度
            d6 = mk("gemini-fmt-000006")
            gscript["reply"] = greply(d6, drop=("findings",))
            gcol(d6)
            _run_ego = lambda action, **kw: {"status": "ui_unavailable"}
            out, code = gfix(d6)
            assert out["outcome"] == "UNAVAILABLE" and code == 3 and _load(root, d6)["format_repair"]["used"] == 0 and _load(root, d6)["awaiting"] == "format", out
            _run_ego = fmt_transport
            assert gfix(d6)[0]["outcome"] == "SENT", "退回後可重送"
            # 工程原生收件（gemini-web-collect-by-url D2／D3）：題目不同照收、附註、久候 INSPECT 與節流。
            def eng(did, **extra):
                d = mk(did)
                st = _load(root, d)
                st.update(natural_reply=True, **extra)
                _save(root, st)
                return d, st
            def restart(d, ago_min, **extra):
                st = _load(root, d)
                st.update(started=datetime.fromtimestamp(time.time() - ago_min * 60, timezone.utc).isoformat(), **extra)
                _save(root, st)
            de, st = eng("gemini-eng-natural-01")
            ereply = {"status": "ok", "native_complete": True, "conv_url": st["conv_url"], "reply_text": "工程意見"}
            with (patch.object(core, "engineering_question", return_value="題"),
                  patch.object(core, "receive_original", return_value={"outcome": "OK_PARTIAL"}),
                  patch.object(sys.modules[__name__], "_run_ego", return_value={"status": "pending"}) as read):
                restart(de, 10, deadline=time.time() + 80 * 60)
                assert gcol(de)[0]["outcome"] == "PENDING", "門檻前照舊 PENDING"
                restart(de, 21)
                out, code = gcol(de)
                assert out["outcome"] == "INSPECT" and code == 3 and out["conv_url"] == st["conv_url"] and out["action"] and out["elapsed_min"] >= 21, out
                assert gcol(de)[0]["outcome"] == "PENDING", "節流期間照舊 PENDING"
                restart(de, 21, last_inspect_at=time.time() - 21 * 60)
                assert gcol(de)[0]["outcome"] == "INSPECT", "隔滿門檻再提醒"
                read.return_value = {"status": "error", "error": "bridge boom"}
                restart(de, 4, deadline=time.time() + 2 * 60, last_inspect_at=None)
                assert gcol(de)[0]["outcome"] == "PENDING", "短期限最少也要 5 分鐘才提醒"
                restart(de, 6, deadline=time.time() + 4 * 60, last_inspect_at=None)
                out = gcol(de)[0]
                assert out["outcome"] == "INSPECT" and out["reason"] == "bridge boom", "期限 10 分鐘時 5 分鐘就提醒，原 reason 保留"
                read.return_value = {"status": "human_verification", "taskspace_id": 9, "page": "p3"}
                restart(de, 25, deadline=time.time() + 60 * 60, last_inspect_at=None)
                out, code = gcol(de)
                assert (out["outcome"] == "HUMAN_INPUT" and code == 2 and out["reason"] == "human_verification" and out["page"] == "p3"
                        and out["taskspace_id"] == 9 and out["conv_url"] == st["conv_url"]), "門檻後收件遇真人驗證仍交使用者，不轉 INSPECT"
                read.return_value = {"status": "pending"}
                restart(de, 4.5, deadline=time.time() + 3.5 * 60, last_inspect_at=None)
                assert gcol(de)[0]["outcome"] == "PENDING", "期限 8 分鐘時一半是 4 分鐘，但最少 5 分鐘才提醒"
                restart(de, 5.5, deadline=time.time() + 2.5 * 60, last_inspect_at=None)
                assert gcol(de)[0]["outcome"] == "INSPECT", "滿 5 分鐘提醒"
                read.return_value = {**ereply, "questions": 2, "replies": 2}
                out = gcol(de)[0]
                assert out["outcome"] == "OK_PARTIAL" and out["notes"] == {"extra_turns": {"questions": 2, "replies": 2}} and out["check_before_use"], out
                assert _load(root, de)["collect_notes"]["extra_turns"], "附註落盤"
                assert any(json.loads(l).get("collect_notes") for p_ in root.rglob("log.gemini_web*.jsonl")
                           for l in p_.read_text(encoding="utf-8").splitlines() if de in l), "附註寫進 log 列"
                dz, _ = eng("gemini-eng-natural-04", send_state="sent", send_uncertain=False, conv_url="https://gemini.google.com/app",
                            taskspace_id=114, page_label="p9")
                restart(dz, 25, deadline=time.time() + 60 * 60)
                read.return_value = {"status": "pending"}
                out = gcol(dz)[0]
                assert out["outcome"] == "INSPECT" and out["conv_url"] is None and out["taskspace_id"] == 114 and out["page"] == "p9", out
                dr, str_ = eng("gemini-eng-natural-05", send_state="sent", send_uncertain=False, conv_url="https://gemini.google.com/app/selfcheck05")
                restart(dr, 30, deadline=time.time() + 60 * 60)
                read.return_value = {**ereply, "conv_url": str_["conv_url"]}
                with patch.object(core, "receive_original", side_effect=ValueError("本機結清失敗")):
                    out, code = gcol(dr)
                assert out["outcome"] == "INSPECT" and code == 3 and out["reply_file"] and out["action"].startswith("原文已存成 reply_file"), \
                    "原文已存檔、結清失敗：門檻後也提醒，但叫人讀存檔原文而不是看網頁"
                # 附註落盤後中斷（本機結清失敗），隔次重收仍帶回附註
                dk, stk = eng("gemini-eng-natural-06", send_state="sent", send_uncertain=False, conv_url="https://gemini.google.com/app/selfcheck06")
                read.return_value = {**ereply, "conv_url": stk["conv_url"], "questions": 3, "replies": 2}
                with patch.object(core, "receive_original", side_effect=ValueError("中斷")):
                    gcol(dk)
                read.return_value = {"status": "pending"}
                out = gcol(dk)[0]
                assert out["outcome"] == "OK_PARTIAL" and out["notes"] == {"extra_turns": {"questions": 3, "replies": 2}} and out["check_before_use"], out
                d1, st1 = eng("gemini-eng-natural-02", send_state="sent", send_uncertain=False, conv_url="https://gemini.google.com/app/selfcheck02")
                read.return_value = {**ereply, "conv_url": st1["conv_url"], "questions": 1, "replies": 1}
                out = gcol(d1)[0]
                assert out["outcome"] == "OK_PARTIAL" and "notes" not in out and "check_before_use" not in out, out
                d2, st2 = eng("gemini-eng-natural-03", send_state="uncertain", send_uncertain=True, conv_url="https://gemini.google.com/app/selfcheck03")
                read.return_value = {**ereply, "conv_url": st2["conv_url"], "questions": 1, "replies": 1}
                out = gcol(d2)[0]
                assert out["outcome"] == "OK_PARTIAL" and out["notes"] == {"send_uncertain": True}, out
            # D1b 外送邊界（真 adapter main()＋離線橋接 stub；不 patch capture_authorization）
            from unittest.mock import patch as _p
            tok = "tok-" + uuid.uuid4().hex
            deny_web = json.dumps({"consent": {"web_transfer": "deny"}})
            seat_off = json.dumps({"council": {"seats": {"gemini_web": {"enabled": False}}}})
            d1b_calls: list = []

            def d1b_transport(action, **kw):
                d1b_calls.append(action)
                if action in ("dispatch", "supplement"):
                    return {"status": "sent", "conv_url": "https://gemini.google.com/app/d1bconv", "taskspace_id": 5, "page": "p1", "model": "Hydrogen"}
                if action == "collect":
                    return {"status": "ok", "native_complete": True, "conv_url": "https://gemini.google.com/app/d1bconv", "reply_text": "自然語言審查回覆"}
                return {"status": "kept"}

            class _Cap(io.StringIO):
                def reconfigure(self, **_):
                    pass

            def d1b_main(argv, token=tok, env=None, natural=True):
                cap = _Cap()
                if not token:
                    os.environ.pop(core.WEB_TOKEN_ENV, None)
                with _p.dict(os.environ, {**({core.WEB_TOKEN_ENV: token} if token else {}), **(env or {})}), contextlib.redirect_stdout(cap):
                    with core.gateway_dispatch_context(natural=natural):
                        code_ = main(argv)
                return code_, json.loads(cap.getvalue().strip().splitlines()[-1])

            _run_ego = d1b_transport
            dargv = lambda did: ["dispatch", "--cwd", str(root), "--command", "review", "--target-repo", "o/r", "--head-sha", "a" * 40,
                                 "--sle-sha", "b" * 40, "--mission", "m", "--task", "t", "--stage", "review", "--focus", "f",
                                 "--change", "ch", "--context-file", str(initial), "--dispatch-id", did]
            # (a) 無 SLE_POLICY_*、無鎖、無 governance.mode；權杖正確且已同意 → 自然語言回程，收件用真的 capture_authorization
            d1b_calls.clear()
            code_, out_ = d1b_main(dargv("d1b-a-0001"))
            assert code_ == 0 and out_["outcome"] == "SENT" and d1b_calls == ["dispatch"], (code_, out_, d1b_calls)
            assert _load(root, "d1b-a-0001").get("natural_reply") is True, "(a) 自然語言回程"
            code_, out_ = d1b_main(["collect", "--cwd", str(root), "--dispatch-id", "d1b-a-0001", "--wait-min", "0"])
            assert out_["outcome"] == "OK_PARTIAL" and out_["completion_authorization"] == {"status": "unknown"}, (code_, out_)
            # (b) 權杖正確但未同意外送／席位停用 → policy_denied，橋接 0 次
            for label, layer in (("未同意外送", deny_web), ("席位停用", seat_off)):
                d1b_calls.clear()
                code_, out_ = d1b_main(dargv("d1b-b-0001"), env={"SLE_POLICY_SET": layer})
                assert code_ == 4 and "policy_denied" in out_["error"] and not d1b_calls, (label, code_, out_, d1b_calls)
            # (c) 巢狀審查臂環境（已同意、無權杖）→ policy_denied，橋接 0 次；專案內搜不到權杖值
            d1b_calls.clear()
            code_, out_ = d1b_main(dargv("d1b-c-0001"), token=None, env={"SLE_COUNCIL_NESTED": "1", "SLE_INTERNAL_CALL": "1"})
            assert code_ == 4 and "policy_denied" in out_["error"] and not d1b_calls, (code_, out_, d1b_calls)
            assert not [f_ for f_ in root.rglob("*") if f_.is_file() and tok in f_.read_text(encoding="utf-8", errors="replace")], "(c) 權杖值不得落在專案內任何檔案"
            # (d) SLE_COUNCIL_TRACE=0：自然語言分支不送，不退回嚴格 JSON
            d1b_calls.clear()
            code_, out_ = d1b_main(dargv("d1b-d-0001"), env={"SLE_COUNCIL_TRACE": "0"})
            assert code_ == 4 and "SLE_COUNCIL_TRACE" in out_["error"] and not d1b_calls, (code_, out_, d1b_calls)
            # (e) 授權通過後、呼叫橋接前撤回同意：dispatch、一般補證、--format-repair 三條路徑橋接都是 0 次
            real_identity_, real_inputs_ = _identity, _input_files
            try:
                def revoke():
                    os.environ["SLE_POLICY_SET"] = deny_web
                _identity = lambda a_: (revoke(), real_identity_(a_))[1]
                d1b_calls.clear()
                code_, out_ = d1b_main(dargv("d1b-e-0001"))
                assert code_ == 4 and "policy_denied" in out_["error"] and not d1b_calls, ("(e) dispatch", code_, out_, d1b_calls)
                _identity = real_identity_
                os.environ.pop("SLE_POLICY_SET", None)
                _run_ego = fmt_transport
                d_ = mk("gemini-d1b-sup001")
                st_ = _load(root, d_)
                st_["awaiting"] = "evidence"
                _save(root, st_)
                _run_ego = d1b_transport
                _input_files = lambda *a_, **k_: (revoke(), real_inputs_(*a_, **k_))[1]
                d1b_calls.clear()
                out_, code_ = _supplement(SimpleNamespace(cwd=str(root), dispatch_id=d_, evidence_file=str(evidence), attach=[], timeout_min=1))
                assert code_ == 4 and "policy_denied" in out_["error"] and "supplement" not in d1b_calls, ("(e) 補證", out_, d1b_calls)
                assert _load(root, d_)["awaiting"] == "evidence" and not _load(root, d_)["supplements"], "(e) 補證被擋後狀態退回"
                _input_files = real_inputs_
                os.environ.pop("SLE_POLICY_SET", None)
                _run_ego = fmt_transport
                d_ = mk("gemini-d1b-fix001")
                gscript["reply"] = greply(d_, drop=("findings",))
                assert gcol(d_)[0]["outcome"] == "NEED_FORMAT"
                _run_ego = d1b_transport
                d1b_calls.clear()
                os.environ["SLE_POLICY_SET"] = deny_web
                try:
                    gfix(d_)
                    raise AssertionError("(e) --format-repair 撤回同意後必須被擋")
                except SeatError as exc_:
                    assert "policy_denied" in str(exc_) and "supplement" not in d1b_calls, (exc_, d1b_calls)
            finally:
                _identity, _input_files = real_identity_, real_inputs_
                os.environ.pop("SLE_POLICY_SET", None)
            # D5 額度頁：dispatch 前就認出＝確認沒送出（not_sent），與 ui_unavailable 同樣可換家；probe 回 quota_exhausted
            _run_ego = lambda action, **kw: {"status": "quota_exhausted"}
            out_, code_ = dispatch(argparse.Namespace(**{**vars(args), "dispatch_id": "gemini-quota-0001", "command": "review", "stage": "review"}))
            q_state = _load(root, "gemini-quota-0001")
            assert code_ == 3 and out_["outcome"] == "UNAVAILABLE" and q_state["send_state"] == "not_sent" and not q_state["send_uncertain"], (out_, q_state)
            assert cmd_probe(None)[0]["reason"] == "quota_exhausted" and cmd_probe(None)[0]["ready"] is False
            # --- 候選模式清單與記錄（design D1／D2；tasks 1.1、1.2、1.4）。JS 選單分支無法離線測（見 tasks 已知風險 2），這裡只測 Python 端 ---
            fake_home = root / "fakehome"
            (fake_home / ".sle").mkdir(parents=True)
            pref_file = fake_home / ".sle" / "web-models.json"
            sel_calls, sel_result = [], {"model": "4 Hydrogen", "effort": None}

            def sel_transport(action, **kw):
                if action in ("dispatch", "supplement"):
                    sel_calls.append((action, kw.get("select")))
                    if sel_result.get("error"):
                        return {"status": "error", "error": sel_result["error"], "stage": "pre_input"}
                    return {"status": "sent", "conv_url": "https://gemini.google.com/app/selfcheck", "taskspace_id": 5, "page": "p1",
                            "model": sel_result["model"], "effort": sel_result["effort"]}
                if action == "close":
                    return {"status": "kept"}
                raise AssertionError(action)
            _run_ego = sel_transport

            def sel_dispatch(did, **kw):
                out_, code_ = dispatch(argparse.Namespace(**{**vars(args), "dispatch_id": did, "command": "review", "stage": "review", **kw}))
                return out_, code_, (_load(root, did) if _state_path(root, did).exists() else None)

            sel_supplement = lambda did: _supplement(SimpleNamespace(cwd=str(root), dispatch_id=did, evidence_file=str(evidence), attach=[], timeout_min=1))

            def sel_awaiting(did):
                st_ = _load(root, did)
                st_["awaiting"] = "evidence"
                _save(root, st_)

            with patch.object(Path, "home", return_value=fake_home):
                # 1.1 非法值：invalid_web_model_arg、stage=pre_input、確定未送（沒有狀態檔、沒呼叫傳輸），且入口視為可作廢登記
                for label, kw in (("非法模式名", {"web_model": ["bad;name"]}), ("模式名過長", {"web_model": ["A" * 65]}),
                                  ("非法強度", {"web_model": ["4 Neon"], "web_effort": "extreme"}),
                                  ("只帶強度且無模式來源", {"web_effort": "high"})):
                    sel_calls.clear()
                    out_, code_, st_ = sel_dispatch("gemini-sel-bad0001", **kw)
                    assert code_ == 4 and out_["outcome"] == "ERROR" and out_["error"].startswith("invalid_web_model_arg: ") \
                        and out_["stage"] == "pre_input" and st_ is None and not sel_calls, (label, out_)
                    assert "web_model_unavailable" not in out_["error"], label
                # supplement 不收這兩個參數
                for flag in ("--web-model", "--web-effort"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        try:
                            parser().parse_args(["supplement", "--cwd", "x", "--dispatch-id", "y", flag, "m"])
                            raise AssertionError(f"supplement 不應接受 {flag}")
                        except SystemExit:
                            pass
                # 偏好檔本身壞掉：同樣在建立狀態前拒絕（原本是送出階段才回 invalid_web_model_config）
                pref_file.write_text("{bad", encoding="utf-8")
                out_, code_, st_ = sel_dispatch("gemini-sel-bad0002")
                assert code_ == 4 and out_["error"].startswith("invalid_web_model_config: ") and st_ is None and not sel_calls
                # 1.2（c）兩者皆無：不選模式，仍要求席位讀選單；強度不動
                pref_file.unlink()
                sel_result.update(model="4 Auto", effort=None)
                out_, code_, st_ = sel_dispatch("gemini-sel-none001")
                assert out_["outcome"] == "SENT" and sel_calls[-1] == ("dispatch", {"models": [], "effort": None, "effort_explicit": False, "override_args": False}), sel_calls
                assert st_["web_model_preferred"] is None and st_["model"] == "4 Auto" and st_["effort"] is None and st_["model_deviation"] == [], st_
                sel_awaiting("gemini-sel-none001")  # 補件：派發時沒選模式就不選
                assert sel_supplement("gemini-sel-none001")[0]["outcome"] == "SENT" and sel_calls[-1] == ("supplement", None), sel_calls[-1]
                # 1.2（a）有清單、無偏好檔：清單原樣送進傳輸並存進 state；用到第二個 → override＋fallback_candidate
                sel_result.update(model="4 Hydrogen", effort=None)
                out_, code_, st_ = sel_dispatch("gemini-sel-list001", web_model=["4 Carbon", "4 Hydrogen"])
                want = {"models": ["4 Carbon", "4 Hydrogen"], "effort": None, "effort_explicit": False, "override_args": True}
                assert out_["outcome"] == "SENT" and sel_calls[-1] == ("dispatch", want) and st_["web_model_request"] == want, sel_calls[-1]
                assert st_["web_model_preferred"] is None and st_["model"] == "4 Hydrogen" and st_["model_deviation"] == ["override", "fallback_candidate"], st_
                rev = out_["reviewer"]
                assert (rev["model"], rev["effort"], rev["web_model_preferred"], rev["web_model_request"], rev["model_deviation"]) == \
                    ("4 Hydrogen", None, None, want, ["override", "fallback_candidate"]), rev
                start_row = next(r for r in glog("gemini-sel-list001") if r["status"] == "dispatch_start")
                assert start_row["web_model_request"] == want and start_row["web_model_preferred"] is None, start_row
                sel_awaiting("gemini-sel-list001")  # 補件只沿用核對成功的單一模式與強度，不重跑清單
                assert sel_supplement("gemini-sel-list001")[0]["outcome"] == "SENT" \
                    and sel_calls[-1] == ("supplement", {"models": ["4 Hydrogen"], "effort": None, "effort_explicit": False}), sel_calls[-1]
                # 1.2（b）無清單、有偏好檔：候選＝偏好模式，強度取偏好；核對值同偏好＝無偏離；補件沿用
                pref_file.write_text(json.dumps({"gemini_web": {"model": "4 Neon", "effort": "high"}}), encoding="utf-8")
                sel_result.update(model="4 Neon", effort="high")
                out_, code_, st_ = sel_dispatch("gemini-sel-pref001")
                want = {"models": ["4 Neon"], "effort": "high", "effort_explicit": False, "override_args": False, "prefer": True}
                assert sel_calls[-1] == ("dispatch", want) and st_["web_model_preferred"] == {"model": "4 Neon", "effort": "high"} \
                    and st_["model_deviation"] == [] and st_["effort"] == "high", (sel_calls[-1], st_)
                sel_awaiting("gemini-sel-pref001")
                assert sel_supplement("gemini-sel-pref001")[0]["outcome"] == "SENT" \
                    and sel_calls[-1] == ("supplement", {"models": ["4 Neon"], "effort": "high", "effort_explicit": False}), sel_calls[-1]
                # 單次覆寫不改偏好檔；下一次未帶清單的派發回到偏好
                before_pref = pref_file.read_bytes()
                sel_result.update(model="4 Hydrogen", effort=None)
                out_, code_, st_ = sel_dispatch("gemini-sel-over001", web_model=["4 Hydrogen"])
                assert sel_calls[-1][1]["models"] == ["4 Hydrogen"] and sel_calls[-1][1]["effort"] == "high" and st_["model_deviation"] == ["override"], (sel_calls[-1], st_)
                assert pref_file.read_bytes() == before_pref
                sel_dispatch("gemini-sel-back001")
                assert sel_calls[-1][1]["models"] == ["4 Neon"], "未帶清單的下一次派發要回到偏好"
                # 明確的強度會標 effort_explicit（JS 據此決定「不支援就換下一個候選」）；只改強度也算偏離
                sel_result.update(model="4 Neon", effort="low")
                out_, code_, st_ = sel_dispatch("gemini-sel-eff0001", web_effort="low")
                assert sel_calls[-1][1] == {"models": ["4 Neon"], "effort": "low", "effort_explicit": True, "override_args": True} \
                    and st_["model_deviation"] == ["override"], (sel_calls[-1], st_)
                # JS 端要讀得到 Python 送的每個選取欄位（ship r1 抓到 effort_explicit／effortExplicit 名稱不符，明確強度被靜默忽略）
                sig = re.search(r"async function selectGemini\(page, \{([^}]*)\}\)", _EGO_JS).group(1)
                assert {k.split(":")[0].strip() for k in sig.split(",")} >= set(sel_calls[-1][1]) - {"override_args"}, sig

                # 1.4 model_deviation 真值表（經 _web_request 走完整缺省鏈）
                def dev(preferred, models=(), effort=None, got=(None, None)):
                    if preferred:
                        pref_file.write_text(json.dumps({"gemini_web": preferred}), encoding="utf-8")
                    else:
                        pref_file.unlink(missing_ok=True)
                    request, pref = _web_request(argparse.Namespace(web_model=list(models), web_effort=effort))
                    return _model_deviation(request, pref, *got)
                neon_high = {"model": "4 Neon", "effort": "high"}
                assert dev(neon_high, got=("4 Neon", "high")) == [], "無參數、核對值同偏好"
                assert dev(neon_high, got=("4 Neon", "low")) == ["web_effort_unverified"], "沒帶參數不算 override（網站殘留的強度不同也一樣）"
                assert dev(neon_high, ["4 Hydrogen"], got=("4 Hydrogen", None)) == ["override"]
                assert dev(neon_high, ["4 Carbon", "4 Neon"], got=("4 Neon", "high")) == ["fallback_candidate"], "遞補回偏好只有 fallback_candidate"
                assert dev(neon_high, ["4 Carbon", "4 Hydrogen"], got=("4 Hydrogen", None)) == ["override", "fallback_candidate"]
                assert dev(neon_high, ["4 Neon"], got=("4 Neon", "high")) == [], "帶了參數但與偏好一致"
                assert dev(neon_high, [], "low", got=("4 Neon", "low")) == ["override"], "只改強度"
                assert dev(None, ["4 Hydrogen"], got=("4 Hydrogen", None)) == ["override"], "偏好為 null 帶清單一律 override"

                # 1.3（Python 端）全部候選都不可用：回 web_model_unavailable、確定未送、登記可作廢
                sel_result["error"] = "web_model_unavailable:model_unavailable"
                out_, code_, st_ = sel_dispatch("gemini-sel-gone001", web_model=["4 Carbon"])
                assert out_["outcome"] == "UNAVAILABLE" and code_ == 3 and st_["send_state"] == "not_sent", out_
                assert st_["not_sent_reason"] == "error:web_model_unavailable:model_unavailable"
                assert next(r for r in glog("gemini-sel-gone001") if r["status"] == "not_sent")["reason"] == "web_model_unavailable"
                assert out_["block_fallback"]
                sel_result.pop("error")
                for mode in ("prefer", "current", "require"):
                    pref_file.write_text(json.dumps({"gemini_web": {**neon_high, "selection": mode}}), encoding="utf-8")
                    request, _ = _web_request(argparse.Namespace(web_current=True))
                    if mode == "require":
                        assert request["models"] == ["4 Neon"] and request["effort_explicit"] and not request.get("prefer")
                    else:
                        assert request["current"] and not request["models"]
                assert _supplement_select({"web_model_request": request, "model": "other"}) is None
    finally:
        _run_ego = real_transport
    print("gemini_web_seat self-check: ALL PASS")
    return 0


def main(argv=None):
    ap=parser(); a=ap.parse_args(argv)
    if a.self_check: return _self_check()
    if not a.cmd:
        ap.print_usage(sys.stderr); return 2
    try:
        out,code={"dispatch":cmd_dispatch,"collect":cmd_collect,"supplement":cmd_supplement,
                  "status":cmd_status,"probe":cmd_probe}[a.cmd](a)
    except SeatError as exc:
        out,code={"outcome":"ERROR","error":str(exc)},4
    except (OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError) as exc:
        out,code={"outcome":"ENV_ERROR","error":f"{type(exc).__name__}: {exc}"[:300]},3
    print(json.dumps(_clean(out),ensure_ascii=False))
    return code


if __name__=="__main__":
    sys.exit(main())
