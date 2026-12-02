// Low data mode: the site shows only the visitor's pinned resorts (Home, and each one's
// present page) and downloads only their data.
//
// Normal mode loads lifts.json, the whole season's daily records for every resort and every
// group's live status. Low data mode loads instead one small file per pinned resort,
// data/now/<id>.json (written by the scraper: the resort's details, latest lift/run status,
// latest daily record and season summary), plus, for a pinned area such as Niseko United,
// data/now/<area>.json and its resorts' files, and data/run_levels.json (difficulties the
// resorts don't publish, a few KB). Live temperatures are asked for these
// resorts only. The Resorts, Historical and Compare tabs are hidden (they fold into the
// toggle button with an animation); pins are made in normal mode beforehand.
// The choice is kept in the browser. Loaded before app.js; uses its helpers at run time.

"use strict";

const LOW_DATA_KEY = "lowData";
const LOW_DATA_ICON = `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M3 20h3v-4H3zM9.5 20h3v-8h-3zM16 20h3V8h-3z" fill="currentColor" opacity=".25"/><path d="M3 20h3v-4H3z" fill="currentColor"/><path d="M4 4l16 16" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>`;

function lowDataOn() {
  try { return localStorage.getItem(LOW_DATA_KEY) === "1"; } catch { return false; }
}
function saveLowData(on) {
  try { on ? localStorage.setItem(LOW_DATA_KEY, "1") : localStorage.removeItem(LOW_DATA_KEY); } catch { /* ignore */ }
}

/** Pages allowed in low data mode: Home, and the present page of a pinned resort (or of a
 *  resort in a pinned area). */
function lowDataAllows(id) {
  const pinned = pins.list();
  return pinned.includes(id) || pinned.some(p => isArea(p) && membersOf(p).includes(id));
}

// ------------------------------------------------------------------ loading only the pinned resorts

async function fetchNowFile(id) {
  const resp = await fetch(`data/now/${encodeURIComponent(id)}.json`, { cache: "no-cache" });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return resp.json();
}

/** The pinned resorts' files (and, for pinned areas, their resorts'): {id: file or null}. */
async function fetchPinnedFiles(ids = readList("pinnedResorts")) {
  const files = {};
  const get = async id => {
    if (id in files) return;
    files[id] = null;
    try { files[id] = await fetchNowFile(id); } catch (err) { console.warn(`Low data: no file for ${id}:`, err.message); }
  };
  await Promise.all(ids.map(get));
  await Promise.all(Object.values(files).filter(f => f?.area).flatMap(f => f.area.resorts.map(get)));
  return files;
}

/** Build the same state the pages use (index, each resort's latest record, live status) from
 *  the small files only. */
function buildLowDataState(files, levels = {}) {
  const index = { resorts: {}, areas: {}, seasons: {}, groups: {}, schedule: null, lowData: true };
  const results = {}, live = {};
  state.latestDates = {};
  let updated = null;
  for (const f of Object.values(files)) {
    if (!f) continue;
    index.schedule ||= f.schedule;
    if (f.area) { index.areas[f.id] = f.area; continue; }
    index.resorts[f.id] = f.info;
    const season = (index.seasons[f.season] ||= { summary: {} });
    if (f.summary) season.summary[f.id] = f.summary;
    if (f.prev_snow_depth_max_cm != null) {
      (index.seasons[f.prev_season] ||= { summary: {} }).summary[f.id] = { snow_depth_max_cm: f.prev_snow_depth_max_cm };
    }
    addRunLevels(levels, f.id, f.live?.runs);
    addRunLevels(levels, f.id, f.record?.runs);
    if (f.live) {
      live[f.id] = f.live;
      const when = f.live.changed;
      if (when && (!updated || when > updated)) updated = when;
    }
    if (f.record) {
      // the scraper leaves the lists out of the record when the live status has them
      results[f.id] = f.record.lifts ? f.record : { ...f.record, lifts: f.live?.lifts || [], runs: f.live?.runs || [] };
      state.latestDates[f.id] = f.record_date;
    }
  }
  index.seasons = Object.fromEntries(Object.entries(index.seasons).sort());
  state.index = index;
  state.seasons = new Map();
  injectAreas();
  for (const aid of areaIds()) {
    const members = membersOf(aid);
    const rec = combineRecords(aid, members.map(m => [m, results[m] || null]));
    if (rec) results[aid] = rec;
    const dates = members.map(m => state.latestDates[m]).filter(Boolean).sort();
    if (dates.length) state.latestDates[aid] = dates[dates.length - 1];
  }
  const all = Object.values(state.latestDates).sort();
  state.latestDate = all[all.length - 1] || null;
  state.latestDay = { date: state.latestDate, results };
  state.liveStatus = { updated, results: live };
  state.lowData = true;
}

/** What changes when a resort's status or daily record changes (to know when to redraw). */
function lowDataStamp(files) {
  return JSON.stringify(Object.values(files).map(f => f && [f.id, f.record_date, f.live?.changed, f.live?.date]));
}

async function loadLowData() {
  const [files, levels] = await Promise.all([fetchPinnedFiles(), loadRunLevels()]);
  state.lowStamp = lowDataStamp(files);
  buildLowDataState(files, levels);
}

/** Every 5 minutes: fetch the same small files again (unchanged files cost almost nothing:
 *  the browser only checks they're the same) and redraw if anything changed. */
async function refreshLowData(redraw = false) {
  const files = await fetchPinnedFiles();
  const stamp = lowDataStamp(files);
  if (stamp === state.lowStamp) return;
  state.lowStamp = stamp;
  buildLowDataState(files, await loadRunLevels());
  if (redraw && !document.activeElement?.classList.contains("search-input")) route(false);
}

// ------------------------------------------------------------------ the toggle and its animation

function lowDataButton() {
  return document.querySelector(".lowdata-toggle");
}

/** The three tabs that low data mode hides. */
function foldingTabs() {
  return [...document.querySelectorAll('.tabs a[data-tab]:not([data-tab="home"])')];
}

const reducedMotion = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

/** Fold Resorts, Historical and Compare into the button (each slides to it and shrinks away),
 *  then hide them; the button glides over to where they were. */
async function foldTabs() {
  const btn = lowDataButton();
  const tabs = foldingTabs();
  if (!reducedMotion()) {
    const b = btn.getBoundingClientRect();
    const runs = tabs.map((a, i) => {
      const r = a.getBoundingClientRect();
      const dx = b.left + b.width / 2 - (r.left + r.width / 2), dy = b.top + b.height / 2 - (r.top + r.height / 2);
      return a.animate([
        { transform: "translate(0, 0) scale(1)", opacity: 1 },
        { transform: `translate(${dx}px, ${dy}px) scale(.25)`, opacity: 0 },
      ], { duration: 380, delay: (tabs.length - 1 - i) * 90, easing: "cubic-bezier(.55, 0, .8, .2)", fill: "forwards" }).finished;
    });
    await Promise.all(runs);
  }
  const before = btn.getBoundingClientRect();
  document.body.classList.add("low-data");
  tabs.forEach(a => a.getAnimations().forEach(x => x.cancel()));
  glide(btn, before);
  btn.animate([{ transform: "scale(1)" }, { transform: "scale(1.12)" }, { transform: "scale(1)" }],
    { duration: reducedMotion() ? 0 : 320, easing: "ease-out", composite: "add" });
}

/** Bring the tabs back out of the button (reverse of foldTabs). */
function unfoldTabs() {
  const btn = lowDataButton();
  const before = btn.getBoundingClientRect();
  document.body.classList.remove("low-data");
  glide(btn, before);
  if (reducedMotion()) return;
  const b = btn.getBoundingClientRect();
  foldingTabs().forEach((a, i) => {
    const r = a.getBoundingClientRect();
    const dx = before.left + before.width / 2 - (r.left + r.width / 2), dy = b.top + b.height / 2 - (r.top + r.height / 2);
    a.animate([
      { transform: `translate(${dx}px, ${dy}px) scale(.25)`, opacity: 0 },
      { transform: "translate(0, 0) scale(1)", opacity: 1 },
    ], { duration: 420, delay: i * 90, easing: "cubic-bezier(.2, .8, .3, 1)", fill: "backwards" });
  });
}

/** Animate an element from where it was (`before`) to where it is now. */
function glide(el, before) {
  if (reducedMotion()) return;
  const after = el.getBoundingClientRect();
  const dx = before.left - after.left, dy = before.top - after.top;
  if (dx || dy) el.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "translate(0, 0)" }],
    { duration: 360, easing: "cubic-bezier(.2, .8, .3, 1)" });
}

function showLowDataState() {
  const btn = lowDataButton();
  const on = lowDataOn();
  btn.setAttribute("aria-pressed", String(on));
  btn.title = on ? "Low data mode is on: only your pinned resorts are loaded. Click to turn it off."
    : "Low data mode: show and load only your pinned resorts";
}

async function setLowData(on) {
  if (on === lowDataOn()) return;
  saveLowData(on);
  showLowDataState();
  if (on) {
    await foldTabs();
    // the data already downloaded stays; from the next visit only the pinned resorts load
    const [page, id] = location.hash.replace(/^#\/?/, "").split("/");
    if (page && !(page === "resort" && id && lowDataAllows(decodeURIComponent(id)))) location.hash = "#/";
    else route(false);
    toast("Low data mode: only your pinned resorts are shown and loaded.");
  } else {
    unfoldTabs();
    if (state.lowData) { // this visit only has the pinned resorts: get everything now
      toast("Loading all resorts…");
      try {
        await loadFullData();
        fetchLive();
      } catch (err) {
        toast(`Couldn't load the data (${err.message}).`);
      }
    }
    route(false);
  }
}

function setupLowDataToggle() {
  const btn = lowDataButton();
  if (!btn) return;
  document.body.classList.toggle("low-data", lowDataOn());
  showLowDataState();
  btn.addEventListener("click", () => setLowData(!lowDataOn()));
}
