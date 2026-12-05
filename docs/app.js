// Ski Status — single-page site with tabs (Home, Resorts) and one page per resort.
//
// Pages (the part of the address after #):
//   #/                 Home: find-resort search, pinned resorts, resort table by region
//   #/resorts          Resorts: search + directory of all resorts by region
//   #/resort/<id>      One resort: boxes (lifts, runs, snow, temperatures), lifts and runs, trail map
//   #/resort/<id>/<date>  The same resort on a past day (historical record)
//
// Data: data/lifts.json (index: groups, resorts, season summaries). Each group (Japan, Europe,
// North America) has its own files, listed in the index: a live file (latest lift/run status)
// and one file per season (daily records). Each resort records on its own LOCAL day, so the
// "latest day" is per resort. Live temperatures come straight from Open-Meteo in the visitor's browser.
// Pins and recently viewed resorts are saved in the visitor's browser (localStorage).

"use strict";

const NA = "N/A";
const MAX_PINS = 5;
const MAX_SUGGESTIONS = 3;
const MAX_RECENT = 10;
const LIVE_REFRESH_MS = 15 * 60 * 1000; // Open-Meteo updates "current" values every 15 minutes
const STATUS_REFRESH_MS = 5 * 60 * 1000; // re-check the live files (the scraper updates them every 45 minutes)

const STATUS_LABEL = { open: "Open", hold: "On hold", closed: "Closed", unknown: "Unknown" };
const RUN_STATUS_LABEL = { open: "Open", partial: "Partly open", closed: "Closed", unknown: "Unknown" };

// Run grades. Japan: green / red / black, orange for expert. Europe: blue / red / black.
// North America: green circle, blue square (double blue counts as blue), black diamond,
// double black diamond, terrain park. Runs labelled with two Japanese levels
// (e.g. "Intermediate/Advanced") count under the harder one. `word` is the short name.
const GRADES = [
  { key: "green", word: "green", label: "Green (beginner)", levels: ["First timer", "Beginner", "Green", "Green circle"] },
  { key: "blue", word: "blue", label: "Blue (easy / intermediate)", levels: ["Blue", "Blue square", "Double blue square"] },
  { key: "red", word: "red", label: "Red (intermediate)", levels: ["Intermediate", "Beginner/Intermediate", "Red"] },
  { key: "black", word: "black", label: "Black (advanced)", levels: ["Advanced", "Intermediate/Advanced", "Black", "Black diamond"] },
  { key: "double", word: "double black", label: "Double black (expert)", levels: ["Double black diamond"] },
  { key: "orange", word: "expert", label: "Orange (expert)", levels: ["Expert"] },
  { key: "park", word: "park", label: "Terrain park", levels: ["Terrain park"] },
  { key: "other", word: "level not published", label: "Level not published", levels: [] },
];

const view = document.getElementById("view");
const toastEl = document.getElementById("toast");

const state = {
  index: null,        // data/lifts.json
  latestDate: null,   // newest date with data (any resort)
  latestDay: null,    // each resort's latest record: {date, results: {id: {...}}}
  latestDates: {},    // id -> date of that resort's latest record (its local day)
  liveStatus: null,   // all groups' live files merged: {updated, results: {id: {..., date, changed}}}
  live: {},           // {id: {summit: {temp, time}, base: {temp, time}}}
  forecast: {},       // {id: {summit: {min_c, max_c}, base: {...}, outlook, snow24}} today's, from Open-Meteo
  seasons: new Map(), // season label -> Promise of season file
};

// ------------------------------------------------------------------ small helpers

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}

function num(value, unit = "") {
  return value === null || value === undefined ? NA : `${value}${unit}`;
}

/** Temperatures always with one decimal: 1 -> "1.0". */
function deg(v) {
  return Number(v).toFixed(1);
}

/** The resort's time zone (Japan for resorts from before time zones were recorded). */
function tzOf(id) {
  return state.index?.resorts[id]?.timezone || "Asia/Tokyo";
}

/** "28 Nov 2026, 14:30 CET" in the given time zone (the resort's own). */
function formatLocal(iso, tz = "Asia/Tokyo") {
  if (!iso) return NA;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return NA;
  const date = d.toLocaleDateString("en-GB", { timeZone: tz, day: "numeric", month: "short", year: "numeric" });
  return `${date}, ${timeLocal(iso, tz)}`;
}

/** "14:30 CET" */
function timeLocal(iso, tz = "Asia/Tokyo") {
  const d = new Date(iso);
  const time = d.toLocaleTimeString("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit" });
  return `${time} ${zoneName(d, tz)}`;
}

/** Short zone name: JST, CET, MST, PST... (browsers say "GMT+1" for some; keep what they say). */
function zoneName(d, tz) {
  const named = { "Asia/Tokyo": "JST", "Asia/Shanghai": "CST" }; // CST: China Standard Time
  if (named[tz]) return named[tz];
  const part = new Intl.DateTimeFormat("en-US", { timeZone: tz, timeZoneName: "short" })
    .formatToParts(d).find(p => p.type === "timeZoneName");
  const euro = { "GMT+1": "CET", "GMT+2": "CEST" };
  return euro[part?.value] || part?.value || tz;
}

function formatDay(day) {
  const d = new Date(`${day}T12:00:00Z`);
  return d.toLocaleDateString("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short", year: "numeric" });
}

function seasonOf(day) {
  const year = Number(day.slice(0, 4));
  const start = Number(day.slice(5, 7)) >= 7 ? year : year - 1;
  return `${start}-${String((start + 1) % 100).padStart(2, "0")}`;
}

let toastTimer;
function toast(message) {
  toastEl.textContent = message;
  toastEl.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toastEl.hidden = true; }, 3500);
}

// ------------------------------------------------------------------ saved in the browser

function readList(key) {
  try { return JSON.parse(localStorage.getItem(key)) || []; } catch { return []; }
}
function writeList(key, list) {
  try { localStorage.setItem(key, JSON.stringify(list)); } catch { /* private mode: ignore */ }
}

const pins = {
  list: () => readList("pinnedResorts").filter(id => state.index?.resorts[id]),
  has: id => pins.list().includes(id),
  toggle(id) {
    // low data mode only knows the pinned resorts it could load: don't drop the others
    const list = state.lowData ? readList("pinnedResorts") : pins.list();
    if (list.includes(id)) {
      writeList("pinnedResorts", list.filter(x => x !== id));
      return true;
    }
    if (list.length >= MAX_PINS) {
      toast(`You can pin up to ${MAX_PINS} resorts. Unpin one first.`);
      return false;
    }
    writeList("pinnedResorts", [...list, id]);
    return true;
  },
};

const recent = {
  list: () => readList("recentResorts").filter(id => state.index?.resorts[id]),
  add(id) {
    writeList("recentResorts", [id, ...recent.list().filter(x => x !== id)].slice(0, MAX_RECENT));
  },
};

// ------------------------------------------------------------------ data

/** The season's files, one per group: {japan: "seasons/2026-27.json", europe: ...}. */
function seasonFiles(label) {
  const s = state.index.seasons[label];
  return s?.files || (s?.file ? { japan: s.file } : {});
}

/** Difficulties the resorts' status pages don't give: data/run_levels.json (from
 *  scraper/run_details.py: the spreadsheet, or inferred from steepness), {resort id: {run name:
 *  [difficulty, "sheet" | "inferred"]}}. Fetched once; an empty list if it can't be had. */
let runLevelsP = null;
function loadRunLevels() {
  runLevelsP ||= fetch("data/run_levels.json").then(r => (r.ok ? r.json() : {})).catch(() => ({}));
  return runLevelsP;
}

/** Give a resort's runs the difficulty their status page leaves out (and where it came from,
 *  `level_src`), so every page counts and shows them: grade circles, sorting, the runs lists. */
function addRunLevels(levels, id, runs) {
  const own = levels?.[id];
  if (!own || !runs) return;
  for (const x of runs) {
    const found = !LEVEL_GRADE[x.level] && own[x.name];
    if (found) [x.level, x.level_src] = found;
  }
}

/** One season: every group's file, merged into one list of days {date, results} (a group
 *  that has no file yet, or fails to load, is left out). */
function loadSeason(label) {
  if (!state.seasons.has(label)) {
    const files = Object.values(seasonFiles(label));
    const p = Promise.all([loadRunLevels(), ...files.map(file => fetch(`data/${file}`, { cache: "no-cache" }).then(r => {
      if (!r.ok) throw new Error(`HTTP ${r.status} for ${file}`);
      return r.json();
    }).catch(err => (files.length === 1 ? Promise.reject(err) : { days: [] })))])
      .then(([levels, ...parts]) => {
        const byDate = new Map();
        for (const part of parts) {
          for (const d of part.days || []) {
            for (const [id, r] of Object.entries(d.results || {})) addRunLevels(levels, id, r?.runs);
            const day = byDate.get(d.date) || { date: d.date, results: {} };
            Object.assign(day.results, d.results);
            byDate.set(d.date, day);
          }
        }
        const days = [...byDate.values()].sort((a, b) => a.date.localeCompare(b.date));
        addAreaRecords(days); // connected resorts (Niseko United): one combined record per day
        return { season: label, days };
      });
    p.catch(() => state.seasons.delete(label));
    state.seasons.set(label, p);
  }
  return state.seasons.get(label);
}

/** Every single resort (not the areas of connected resorts; see areas.js). */
function resortIds() {
  return Object.keys(state.index.resorts).filter(id => !state.index.resorts[id].area);
}

function countryOf(id) {
  return state.index.resorts[id]?.country || "Japan";
}

/** "Hokkaido", or "Montana, USA" for resorts outside Japan. */
function placeOf(id) {
  const info = state.index.resorts[id];
  const country = countryOf(id);
  return country === "Japan" ? info.region : `${info.region}, ${country}`;
}

/** Resorts grouped by country, then region, in the order of the data file:
 *  Map(country -> Map(region -> [ids])). The tables pass tableIds() (areas instead of their resorts). */
function countries(ids = resortIds()) {
  const map = new Map();
  for (const id of ids) {
    const country = countryOf(id), region = state.index.resorts[id].region;
    if (!map.has(country)) map.set(country, new Map());
    const regionsOf = map.get(country);
    if (!regionsOf.has(region)) regionsOf.set(region, []);
    regionsOf.get(region).push(id);
  }
  return map;
}

/** Resorts grouped by region ("Hokkaido", "Montana, USA"), in the order of the data file. */
function regions() {
  const map = new Map();
  for (const id of resortIds()) {
    const region = placeOf(id);
    if (!map.has(region)) map.set(region, []);
    map.get(region).push(id);
  }
  return map;
}

function todayResult(id) {
  return state.latestDay?.results?.[id];
}

/** The resort's latest recorded day (its local date). */
function latestDateOf(id) {
  return state.latestDates[id] || state.latestDate;
}

/** Latest lift/run status for a resort from its group's live file (if it's from the
 *  resort's latest day or newer). */
function liveStatusFor(id) {
  if (isArea(id)) return null;
  const e = state.liveStatus?.results?.[id];
  const latest = latestDateOf(id);
  if (!e || (latest && e.date && e.date < latest)) return null;
  return e.ok ? e : null;
}

/** The latest picture of a resort: lift and run status from live.json (every 45 min),
 *  snow and weather from the day's permanent record (once a day). Lifts that ran today but
 *  are closed now because it's after hours count as open (see withAfterHours). An area
 *  (connected resorts) combines its resorts' current pictures. */
function currentResult(id) {
  if (isArea(id)) return combineRecords(id, membersOf(id).map(m => [m, currentResult(m)]));
  const base = todayResult(id);
  const live = liveStatusFor(id);
  if (!live) return base;
  return withAfterHours(id, {
    ...(base || {}),
    ok: true,
    lifts: live.lifts, runs: live.runs, lifts_open: live.lifts_open, runs_open: live.runs_open,
    snow_depth_cm: base?.ok ? base.snow_depth_cm : null,
    new_snow_cm: base?.ok ? base.new_snow_cm : null,
    liveStatus: true,
  }, live);
}

// ------------------------------------------------------------------ after hours

function localDateIn(tz) {
  return new Date().toLocaleDateString("en-CA", { timeZone: tz });
}
function localTimeIn(tz) {
  return new Date().toLocaleTimeString("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
}
/** "08:30-16:00" -> "16:00" */
function closingTime(hours) {
  return /-(\d{2}:\d{2})$/.exec(hours || "")?.[1] || null;
}

/** Resorts mark lifts (and runs) closed once they shut for the day. A lift that was open at
 *  some check today (live file: open_today) and is closed now, after its closing time, is
 *  shown as open with a "closed after hours" note. Lifts without published hours use the
 *  resort's: after the last closing time of its other lifts, or once nothing is running after
 *  the first closing time (15:00 if no hours are published). Runs follow the resort. A closure
 *  during the day (e.g. wind) stays closed. */
function withAfterHours(id, r, live) {
  const ot = live?.open_today;
  if (!ot || !r?.ok) return r;
  const tz = tzOf(id);
  const pastDay = !!live.date && live.date < localDateIn(tz);
  const now = localTimeIn(tz);
  const ends = r.lifts.map(l => closingTime(l.hours)).filter(Boolean).sort();
  const firstEnd = ends[0] || "15:00", lastEnd = ends[ends.length - 1] || "15:00";
  const anyOpen = r.lifts.some(l => l.status === "open");
  const resortDone = pastDay || now >= lastEnd || (!anyOpen && now >= firstEnd);
  const liftsOpened = new Set(ot.lifts || []), runsOpened = new Set(ot.runs || []);
  let n = 0;
  const lifts = r.lifts.map(l => {
    if (l.status !== "closed" || !liftsOpened.has(l.name)) return l;
    const end = closingTime(l.hours);
    if (!(pastDay || (end ? now >= end : resortDone))) return l;
    n += 1;
    return { ...l, status: "open", afterHours: true };
  });
  const runs = (r.runs || []).map(x => x.status === "closed" && runsOpened.has(x.name) && resortDone
    ? { ...x, status: "open", afterHours: true } : x);
  if (!n && !runs.some(x => x.afterHours)) return r;
  return {
    ...r, lifts, runs, afterHours: n,
    lifts_open: lifts.filter(l => l.status === "open").length,
    runs_open: runs.length ? runs.filter(x => x.status === "open" || x.status === "partial").length : r.runs_open,
  };
}

/** Small note under a lift count when some of the open lifts have closed for the day. */
function afterHoursNote(r) {
  if (!r?.afterHours) return "";
  const all = r.afterHours >= r.lifts_open;
  return `<span class="cell-note after-hours-note" title="These lifts ran today and have closed for the day">${
    all ? "open today · now after hours" : `${r.afterHours} now after hours`}</span>`;
}

function afterHoursTag(x) {
  return x.afterHours ? ` <span class="after-hours" title="It ran today; the resort now lists it as closed for the day">closed after hours</span>` : "";
}

function scheduleText() {
  const [from, to] = state.index.schedule?.hours || ["09:00", "21:00"];
  return `${from}–${to}`;
}

/** Resort page: "Lift & run status: last change 14:30 CET (checked every 45 min, 09:00–21:00
 *  local time)". Tables (no id): when anything last changed, in the visitor's own time. */
function statusTimeHtml(id = null) {
  const ls = state.liveStatus;
  if (id) {
    const e = ls?.results?.[id];
    const when = e?.changed || ls?.updated;
    if (!when) return "";
    const tz = tzOf(id);
    const today = new Date().toLocaleDateString("en-CA", { timeZone: tz });
    const day = e?.date && e.date !== today ? ` ${formatDay(e.date)}` : "";
    return `Lift &amp; run status: last change <strong>${esc(timeLocal(when, tz))}${esc(day)}</strong> (checked every 45 min, ${scheduleText()} local time)`;
  }
  if (!ls?.updated) return "";
  const time = new Date(ls.updated).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  return `Lift &amp; run status: last change <strong>${esc(time)}</strong> your time (each resort is checked every 45 min, ${scheduleText()} its local time)`;
}

function seasonSummary(id) {  // areas: combined in injectAreas()
  const latest = latestDateOf(id);
  return latest ? state.index.seasons[seasonOf(latest)]?.summary?.[id] || {} : {};
}

// ------------------------------------------------------------------ live temperatures (Open-Meteo)

async function fetchLive() {
  const points = [];
  for (const id of resortIds()) {
    const info = state.index.resorts[id];
    if (!info.location || !info.elevation_m) continue;
    for (const level of ["summit", "base"]) points.push({ id, level, info });
  }
  if (!points.length) return;
  const params = new URLSearchParams({
    latitude: points.map(p => p.info.location.lat).join(","),
    longitude: points.map(p => p.info.location.lon).join(","),
    elevation: points.map(p => p.info.elevation_m[p.level]).join(","),
    current: "temperature_2m,snowfall,weather_code",
    // today's forecast and the snow outlook (the scraper stores them in the daily record once a
    // day; this covers resorts whose record isn't written yet), plus the last 24 hours of snowfall
    daily: "temperature_2m_min,temperature_2m_max,snowfall_sum",
    hourly: "snowfall",
    past_hours: 24,
    forecast_hours: 1,
    forecast_days: 16,
    timezone: "auto", // each resort's own day; current.time is local (converted to UTC below)
  });
  try {
    const resp = await fetch(`https://api.open-meteo.com/v1/forecast?${params}`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    let data = await resp.json();
    if (!Array.isArray(data)) data = [data];
    const live = {}, forecast = {};
    points.forEach((p, i) => {
      const e = data[i];
      const cur = e?.current;
      // local time "2026-11-28T15:15" -> UTC, using the location's offset
      const utc = cur?.time ? new Date(Date.parse(`${cur.time}:00Z`) - (e.utc_offset_seconds || 0) * 1000).toISOString().slice(0, 16) : null;
      if (cur && cur.temperature_2m !== null && cur.temperature_2m !== undefined) {
        (live[p.id] ||= {})[p.level] = { temp: cur.temperature_2m + 0, snowfall: cur.snowfall ?? 0, code: cur.weather_code, time: utc };
      }
      const daily = e?.daily;
      if (daily?.time?.length) {
        const f = (forecast[p.id] ||= {});
        if (daily.temperature_2m_min[0] != null) f[p.level] = { min_c: daily.temperature_2m_min[0] + 0, max_c: daily.temperature_2m_max[0] + 0 };
        if (p.level === "summit") {
          const k = daily.snowfall_sum.findIndex(v => v != null && v >= 1);
          f.outlook = k >= 0 ? { date: daily.time[k], days: k, cm: Math.round(daily.snowfall_sum[k] * 10) / 10 }
            : { date: null, days: null, within_days: daily.time.length };
          const past = (e.hourly?.snowfall || []).slice(0, 24).filter(v => v != null);
          if (past.length) f.snow24 = Math.round(past.reduce((a, b) => a + b, 0) * 10) / 10;
        }
      }
    });
    for (const aid of areaIds()) {
      const ms = membersOf(aid);
      live[aid] = combineLevels(ms.map(m => live[m]));
      const fs = ms.map(m => forecast[m]).filter(Boolean);
      if (fs.length) {
        forecast[aid] = { ...combineLevels(fs), outlook: fs.map(f => f.outlook).filter(o => o?.date).sort((a, b) => a.date.localeCompare(b.date))[0] || fs[0].outlook,
          snow24: avgOf(fs.map(f => f.snow24)) };
      }
    }
    state.live = live;
    state.forecast = forecast;
  } catch (err) {
    console.warn("Live temperatures unavailable:", err.message); // fall back to the forecast range
  }
  // Update temperature cells in place (re-rendering would interrupt typing in the search box).
  document.querySelectorAll("[data-base-temp]").forEach(el => { el.innerHTML = baseTempHtml(el.dataset.baseTemp); });
  refreshLiveBoxes();
}

/** "(12 min ago)" for a live reading. Open-Meteo gives UTC without a zone, e.g.
 *  "2026-11-27T06:15" (the 15-minute slot the value is for). Updated every minute by tickAgo(). */
function agoText(utcTime) {
  const t = Date.parse(`${utcTime}:00Z`);
  if (Number.isNaN(t)) return "";
  const min = Math.max(0, Math.round((Date.now() - t) / 60000));
  if (min < 1) return "(just now)";
  if (min < 60) return `(${min} min ago)`;
  const h = Math.floor(min / 60), m = min % 60;
  return `(${h} h${m ? ` ${m} min` : ""} ago)`;
}

function agoHtml(utcTime) {
  if (!utcTime) return "";
  const shown = new Date(`${utcTime}:00Z`).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
  return `<span class="ago" data-time="${esc(utcTime)}" title="Updated ${esc(shown)} (your time)">${agoText(utcTime)}</span>`;
}

function tickAgo() {
  document.querySelectorAll(".ago[data-time]").forEach(el => { el.textContent = agoText(el.dataset.time); });
}

/** Base temperature for the table: live if we have it, otherwise today's forecast low / high. */
function baseTempHtml(id) {
  const live = state.live[id]?.base;
  if (live) return `${deg(live.temp)} °C<span class="cell-note">live ${agoHtml(live.time)}</span>`;
  const t = todayResult(id)?.temps;
  if (t?.base) {
    const note = t.kind === "forecast" ? "forecast low / high" : "low / high";
    return `${deg(t.base.min_c)} / ${deg(t.base.max_c)} °C<span class="cell-note">${note}</span>`;
  }
  const f = state.forecast[id]?.base;
  if (f) return `${deg(f.min_c)} / ${deg(f.max_c)} °C<span class="cell-note">forecast low / high</span>`;
  return NA;
}

// ------------------------------------------------------------------ night skiing (moon symbol)

const MOON_ICON = `<svg class="moon-icon" viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z" fill="currentColor"/></svg>`;

/** The resort's night skiing for the season `date` falls in (from resorts.yaml), or null. */
function nightSkiing(id, date) {
  const all = state.index.resorts[id]?.night_skiing;
  return all && date ? all[seasonOf(date)] || null : null;
}

function nightDescription(ns) {
  const d = iso => new Date(`${iso}T12:00:00Z`).toLocaleDateString("en-GB", { timeZone: "UTC", day: "numeric", month: "short", year: "numeric" });
  const period = ns.from ? `${d(ns.from)} – ${ns.to ? d(ns.to) : ns.to_note || "end not announced"}` : ns.to_note || "dates not announced";
  return [period, ns.hours ? ns.hours.replace("-", "–") : "", ns.note || ""].filter(Boolean).join(" · ");
}

/** Moon symbol; hovering shows the night skiing dates. `what` = "Night skiing" or "Night skiing lift". */
function nightIcon(ns, what = "Night skiing") {
  if (!ns) return "";
  const text = `${what}: ${nightDescription(ns)}`;
  return `<span class="night" title="${esc(text)}" role="img" aria-label="${esc(text)}">${MOON_ICON}</span>`;
}

function isNightLift(ns, l) {
  return !!ns?.lifts?.some(n => n === l.name_en || n === l.name);
}

// ------------------------------------------------------------------ resort rows (table and search)

/** Open runs per grade, for the grades this resort has. */
function runsByGrade(runs) {
  const counts = new Map();
  for (const run of runs) {
    const grade = GRADES.find(g => g.levels.includes(run.level)) || GRADES[GRADES.length - 1];
    const c = counts.get(grade.key) || { grade, open: 0, total: 0, added: 0 };
    c.total += 1;
    if (run.level_src) c.added += 1;   // graded by the spreadsheet or inferred, not by the resort
    if (run.status === "open" || run.status === "partial") c.open += 1;
    counts.set(grade.key, c);
  }
  return GRADES.map(g => counts.get(g.key)).filter(Boolean);
}

/** True when the resort lists runs as open although no lifts are running
 *  (e.g. Hakuba's run page is updated once in the morning; lifts may have closed since). */
function runsWithoutLifts(r) {
  return !!(r?.ok && r.lifts_open === 0 && r.runs_open > 0);
}

const ALERT_ICON = `<svg class="alert-icon" viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M12 3l10 18H2z" fill="currentColor"/><path d="M12 10v5" stroke="var(--card)" stroke-width="2" stroke-linecap="round"/><circle cx="12" cy="18" r="1.2" fill="var(--card)"/></svg>`;

function runsAlertHtml(r, long = false) {
  if (!runsWithoutLifts(r)) return "";
  const text = `No lifts are open, but ${r.runs_open} run${r.runs_open === 1 ? " is" : "s are"} listed as open`;
  return long
    ? `<div class="box-alert" role="note">${ALERT_ICON}<span>${esc(text)}. The runs may not be reachable.</span></div>`
    : `<span class="alert-inline" title="${esc(text)}" role="img" aria-label="${esc(text)}">${ALERT_ICON}</span>`;
}

const STALE_WARNING_HOURS = 48; // warn on the site only after 2 days of failed checks

/** When the resort's status page has been failing for at least STALE_WARNING_HOURS: the time
 *  of the first failed check in a row (live.json's failing_since), otherwise null. Shorter
 *  outages show nothing (the last status we got is usually still close enough). */
function failingSince(id) {
  if (isArea(id)) return membersOf(id).map(failingSince).filter(Boolean).sort()[0] || null;
  const since = state.liveStatus?.results?.[id]?.failing_since;
  return since && Date.now() - new Date(since).getTime() >= STALE_WARNING_HOURS * 3600e3 ? since : null;
}

/** Warning that the status shown may be out of date because the resort's page can't be read.
 *  `long`: a sentence for the resort page; otherwise a small icon with a tooltip (tables). */
function staleHtml(id, long = false) {
  const since = failingSince(id);
  if (!since) return "";
  const shown = !!liveStatusFor(id) || !!todayResult(id)?.ok;
  const text = `Couldn't reach the resort's status page since ${formatLocal(since, tzOf(id))}`;
  return long
    ? `<div class="stale-note" role="note">${ALERT_ICON}<span>${esc(text)} (it's checked every 45 min).${
        shown ? " The lift and run status below is the last one we got, so it may be out of date." : ""}</span></div>`
    : `<span class="alert-inline" title="${esc(text)}. Status may be out of date." role="img"
        aria-label="${esc(text)}. Status may be out of date.">${ALERT_ICON}</span>`;
}

function runsHtml(result) {
  const runs = result?.runs || [];
  if (!result?.ok || !runs.length) return NA;
  return `<span class="grades">${runsByGrade(runs).map(c =>
    `<span class="grade grade-${c.grade.key}" title="${esc(c.grade.label)}: ${c.open} of ${c.total} runs open${
      c.added ? ` (${c.added} graded by the run details spreadsheet or by steepness, not by the resort)` : ""}">${c.open}</span>`
  ).join("")}${runsAlertHtml(result)}</span>`;
}

function liftsHtml(id, result) {
  if (!result) return NA;
  if (!result.ok) return `<span class="warn">Couldn't read page</span>`;
  const total = seasonSummary(id).lifts_total ?? result.lifts.length;
  return `<strong>${result.lifts_open}</strong> / ${total}${afterHoursNote(result)}`;
}

const HISTORY_ICON = `<svg class="history-icon" viewBox="0 0 24 24" width="14" height="14" role="img" aria-label="Recently viewed">
  <title>Recently viewed</title>
  <path d="M3 12a9 9 0 1 0 3-6.7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>
  <path d="M3 4v5h5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M12 7v5l3 2" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;

/** The cells shared by the resort table and the search suggestions.
 *  `recentlyViewed` adds a small history symbol before the name (search suggestions). */
function resortCells(id, recentlyViewed = false) {
  const info = state.index.resorts[id];
  const r = currentResult(id);
  return `
    <span class="cell cell-name">${recentlyViewed ? HISTORY_ICON : ""}${esc(info.name)}${nightIcon(nightSkiing(id, latestDateOf(id)))}<span class="cell-note">${esc(placeOf(id))}</span>${sortNoteHtml(id)}</span>
    <span class="cell" data-label="Lifts open">${liftsHtml(id, r)}${staleHtml(id)}</span>
    <span class="cell" data-label="Runs open">${runsHtml(r)}</span>
    <span class="cell" data-label="Base temp" data-base-temp="${esc(id)}">${baseTempHtml(id)}</span>
    <span class="cell" data-label="Snow depth">${r?.ok ? num(r.snow_depth_cm, " cm") : NA}</span>`;
}

function pinIcon(filled) {
  return `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M15 3l6 6-3 1-4 4 1 5-2 2-4-4-5 5-1-1 5-5-4-4 2-2 5 1 4-4z"
    fill="${filled ? "currentColor" : "none"}" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>`;
}

function resortRow(id) {
  const pinned = pins.has(id);
  const name = state.index.resorts[id].name;
  return `
    <div class="resort-row">
      <a class="resort-link" href="#/resort/${esc(id)}">${resortCells(id)}</a>
      <button class="pin${pinned ? " is-pinned" : ""}" type="button" data-pin="${esc(id)}"
        aria-pressed="${pinned}" title="${pinned ? "Unpin" : "Pin"} ${esc(name)}"
        aria-label="${pinned ? "Unpin" : "Pin"} ${esc(name)}">${pinIcon(pinned)}</button>
    </div>`;
}

const TABLE_HEAD = `
  <div class="table-head" aria-hidden="true">
    <span>Resort</span><span>Lifts open</span><span>Runs open</span><span>Base temp</span><span>Snow depth</span><span></span>
  </div>`;

// ------------------------------------------------------------------ find resort (search with suggestions)

function normalize(s) {
  return String(s).toLowerCase().normalize("NFKC").replace(/[\s\-・/]+/g, " ").trim();
}

/** How well a resort matches what was typed; -1 = no match. */
function matchScore(id, query) {
  const info = state.index.resorts[id];
  const name = normalize(info.name);
  const words = name.split(" ");
  const q = normalize(query);
  const tokens = q.split(" ");
  if (name.startsWith(q)) return 3;                                       // "hakuba h…"
  if (tokens.every(t => words.some(w => w.startsWith(t)))) return 2;      // "hap" -> Happo-one
  if (name.replace(/ /g, "").includes(q.replace(/ /g, ""))) return 1;     // inside a word
  if (normalize(info.region).startsWith(q)) return 0.5;                   // "nagano"
  if (normalize(countryOf(id)).startsWith(q)) return 0.4;                 // "italy"
  return -1;
}

function suggestions(query) {
  const recentIds = recent.list();
  const byName = (a, b) => state.index.resorts[a].name.localeCompare(state.index.resorts[b].name);
  if (!normalize(query)) {
    // Nothing typed: recently viewed first, then fill up alphabetically.
    const rest = searchIds().filter(id => !recentIds.includes(id)).sort(byName);
    return [...recentIds, ...rest].slice(0, MAX_SUGGESTIONS);
  }
  const rank = id => (recentIds.includes(id) ? recentIds.indexOf(id) : Infinity);
  return searchIds()
    .map(id => ({ id, score: matchScore(id, query) }))
    .filter(x => x.score >= 0)
    .sort((a, b) => (rank(a.id) - rank(b.id)) || (b.score - a.score) || (isArea(b.id) - isArea(a.id)) || byName(a.id, b.id))
    .slice(0, MAX_SUGGESTIONS)
    .map(x => x.id);
}

function searchHtml() {
  return `
    <div class="search" role="search">
      <svg class="search-icon" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" stroke-width="2"/><path d="M20 20l-4-4" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>
      <input type="search" class="search-input" placeholder="Find resort" autocomplete="off" spellcheck="false"
        role="combobox" aria-expanded="false" aria-controls="search-list" aria-autocomplete="list" aria-label="Find resort">
      <div class="search-list" id="search-list" role="listbox" hidden></div>
    </div>`;
}

const PRESENT_SEARCH = { cells: (id, recentlyViewed) => resortCells(id, recentlyViewed), href: id => `#/resort/${id}` };

/** `opts`: which cells to show in the suggestions and where they link (present or Historical tab). */
function setupSearch(root, opts = PRESENT_SEARCH) {
  const box = root.querySelector(".search");
  if (!box) return;
  const input = box.querySelector(".search-input");
  const list = box.querySelector(".search-list");
  let items = [];
  let active = -1;

  function render() {
    items = suggestions(input.value);
    const recentIds = recent.list();
    active = Math.min(active, items.length - 1);
    list.innerHTML = items.length
      ? items.map((id, i) => `
          <a class="search-option${i === active ? " is-active" : ""}" role="option" id="opt-${esc(id)}"
            aria-selected="${i === active}" href="${esc(opts.href(id))}" data-id="${esc(id)}">${opts.cells(id, recentIds.includes(id))}</a>`).join("")
      : `<div class="search-empty">No resort matches “${esc(input.value)}”.</div>`;
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    input.setAttribute("aria-activedescendant", active >= 0 ? `opt-${items[active]}` : "");
  }

  function close() {
    list.hidden = true;
    active = -1;
    input.setAttribute("aria-expanded", "false");
  }

  function go(id) {
    close();
    input.value = "";
    location.hash = opts.href(id);
  }

  input.addEventListener("focus", render);
  input.addEventListener("input", () => { active = -1; render(); });
  input.addEventListener("keydown", e => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (list.hidden) render();
      if (!items.length) return;
      active = e.key === "ArrowDown" ? (active + 1) % items.length : (active - 1 + items.length) % items.length;
      render();
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (active >= 0) go(items[active]);
      else if (items.length === 1) go(items[0]);
    } else if (e.key === "Escape") {
      close();
      input.blur();
    }
  });
  // Keep the list open while clicking an option (blur would otherwise close it first).
  list.addEventListener("mousedown", e => e.preventDefault());
  list.addEventListener("click", e => {
    const opt = e.target.closest(".search-option");
    if (opt) { e.preventDefault(); go(opt.dataset.id); }
  });
  input.addEventListener("blur", close);
}

// ------------------------------------------------------------------ pages

function updatedLine() {
  if (!state.latestDate) return "";
  const status = statusTimeHtml(), note = seasonNoteHtml();
  return status || note ? `<p class="muted small updated">${status}${note}</p>` : "";
}

/** "Off-season" note when no group is in season (each group has its own months). */
function seasonNoteHtml() {
  const groups = Object.values(state.index.groups || {}).map(g => g.season_months).filter(Boolean);
  const months = groups.length ? groups : state.index.season_months ? [state.index.season_months] : [];
  if (!months.length) return "";
  const now = new Date().getMonth() + 1;
  const inSeason = m => (m.start <= m.end ? now >= m.start && now <= m.end : now >= m.start || now <= m.end);
  if (months.some(inSeason)) return "";
  const name = n => new Date(2000, n - 1, 1).toLocaleString("en-GB", { month: "long" });
  const [first] = months;
  return `<span class="season-note">Off-season: lift status is collected ${name(first.start)}–${name(first.end)}. Showing the last day recorded.</span>`;
}

/** Country dropdowns the visitor closed (kept in the browser). */
function closedCountries() {
  return readList("closedCountries");
}

/** Remember open/closed country dropdowns. */
function rememberCountryToggles(root) {
  root.querySelectorAll("details.country").forEach(d => d.addEventListener("toggle", () => {
    const list = closedCountries().filter(c => c !== d.dataset.country);
    writeList("closedCountries", d.open ? list : [...list, d.dataset.country]);
  }));
}

/** "Runs open by grade: (green) green (blue) blue ..." for the grades the listed resorts use. */
function gradeLegendHtml(ids, intro = "Runs open by grade:") {
  const used = new Set();
  for (const id of ids) {
    const runs = todayResult(id)?.runs || liveStatusFor(id)?.runs || [];
    for (const g of runsByGrade(runs)) used.add(g.grade.key);
  }
  if (!used.size) ["green", "red", "black", "orange", "other"].forEach(k => used.add(k));
  return `${intro} ${GRADES.filter(g => used.has(g.key)).map(g =>
    `<span class="grade grade-${g.key}"></span> ${esc(g.word)}`).join(" ")}.`;
}

/** Home: the big "Ski Status" title over contour lines, a way to the resorts, and the
 *  visitor's pinned resorts (or a prompt to pin some). */
function renderHome() {
  const pinned = pins.list();
  view.innerHTML = `
    <section class="hero">
      <h1 class="hero-title">Ski Status</h1>
      ${lowDataOn() ? `<p class="lowdata-note">Low data mode: only your pinned resorts are shown and loaded.</p>`
        : `<a class="button hero-button" href="#/resorts">Find resorts</a>`}
    </section>
    <section class="home-pinned" aria-labelledby="pinned-title">
      <h2 class="home-section-title" id="pinned-title">${pinIcon(true)} Pinned resorts
        ${pinned.length ? `<span class="count">${pinned.length} / ${MAX_PINS}</span>` : ""}</h2>
      ${pinned.length ? `
        ${updatedLine()}
        <div class="resort-table">
          ${TABLE_HEAD}
          <div class="group group-pinned">${pinned.map(resortRow).join("")}</div>
        </div>` : lowDataOn() ? `
        <button type="button" class="pin-prompt" data-lowdata-off>
          <span class="pin-prompt-icon">${pinIcon(false)}</span>
          <span><strong>No pinned resorts</strong>
            <span class="pin-prompt-note">Low data mode only shows pinned resorts. Turn it off to find and pin some (up to ${MAX_PINS}).</span></span>
          <span class="pin-prompt-go" aria-hidden="true">›</span>
        </button>` : `
        <a class="pin-prompt" href="#/resorts">
          <span class="pin-prompt-icon">${pinIcon(false)}</span>
          <span><strong>Pin a resort to see it here</strong>
            <span class="pin-prompt-note">Tap the pin beside any resort on the Resorts page. You can pin up to ${MAX_PINS}.</span></span>
          <span class="pin-prompt-go" aria-hidden="true">›</span>
        </a>`}
    </section>`;
  view.querySelectorAll("button[data-pin]").forEach(btn => btn.addEventListener("click", () => {
    if (pins.toggle(btn.dataset.pin)) renderHome();
  }));
  view.querySelector("[data-lowdata-off]")?.addEventListener("click", () => setLowData(false));
}

/** Resorts tab: every resort's status today, with search, pins and regions. */
function renderResorts() {
  let html = `
    <h1 class="page-title">Resorts</h1>
    ${updatedLine()}
    ${searchRowHtml(false)}
    <div class="resort-table">
      ${TABLE_HEAD}
      ${resortGroupsHtml(resortRow, presentSortValue, false)}`;
  html += `</div>
    <p class="muted small legend">${gradeLegendHtml(shownIds())} Partly open runs count as open.</p>`;
  view.innerHTML = html;
  setupSearch(view);
  setupSort(view, renderResorts);

  view.querySelectorAll("button[data-pin]").forEach(btn => btn.addEventListener("click", () => {
    if (pins.toggle(btn.dataset.pin)) renderResorts();
  }));
  rememberCountryToggles(view);
}

// ------------------------------------------------------------------ resort page

// Which resort page is showing (so live updates can refresh its boxes).
let currentPage = null; // {id, date, result, isLatest}

const SNOW_CODES = [71, 73, 75, 77, 85, 86]; // Open-Meteo weather codes for snow
const TYPE_LABEL = { Gondola: "Gondola", Ropeway: "Ropeway (cable car)", "Magic carpet": "Magic carpet",
  Single: "Single chair", Pair: "Pair chair", Triple: "Triple chair", Quad: "Quad chair", Six: "Six chair",
  Eight: "Eight chair", Chairlift: "Chairlift", "Surface lift": "Drag lift", Train: "Train" };
const SEATS = { Single: 1, Pair: 2, Triple: 3, Quad: 4, Six: 6, Eight: 8 };
// Dots shown beside a run's difficulty (two levels = two dots).
const LEVEL_GRADE = { "First timer": ["green"], Beginner: ["green"], Intermediate: ["red"], Advanced: ["black"],
  Expert: ["orange"], "Beginner/Intermediate": ["green", "red"], "Intermediate/Advanced": ["red", "black"],
  Green: ["green"], Blue: ["blue"], Red: ["red"], Black: ["black"],
  "Green circle": ["green"], "Blue square": ["blue"], "Double blue square": ["blue", "blue"],
  "Black diamond": ["black"], "Double black diamond": ["black", "black"], "Terrain park": ["park"] };

function pct(part, whole) {
  if (part == null || !whole) return null;
  return Math.max(0, Math.min(100, (part / whole) * 100));
}

/** A box; `fill` (0-100) fills the box from the left like a progress bar. */
function box(key, label, inner, fill = null, extraClass = "") {
  return `
    <div class="box ${extraClass}" data-box="${key}">
      ${fill > 0 ? `<div class="box-fill" style="width:${fill.toFixed(1)}%"></div>` : ""}
      <div class="box-body"><div class="box-label">${label}</div>${inner}</div>
    </div>`;
}

/** Horizontal scale from lo to hi with a marker at `value` (optional fill and a tick mark). */
function scale({ lo, hi, value, fillFrom = null, tick = null, loLabel, hiLabel, valueLabel, tickLabel }) {
  if (lo == null || hi == null || value == null) return "";
  const span = hi - lo || 1;
  const at = v => Math.max(0, Math.min(100, ((v - lo) / span) * 100));
  const outside = value < lo ? "below" : value > hi ? "above" : "";
  return `
    <div class="scale" role="img" aria-label="${esc(valueLabel)} on a scale from ${esc(loLabel)} to ${esc(hiLabel)}">
      <div class="scale-track">
        ${fillFrom != null ? `<div class="scale-fill" style="left:${at(fillFrom)}%;width:${Math.max(0, at(value) - at(fillFrom))}%"></div>` : ""}
        ${tick != null ? `<div class="scale-tick" style="left:${at(tick)}%" title="${esc(tickLabel)}"></div>` : ""}
        <div class="scale-marker${outside ? " is-outside" : ""}" style="left:${at(value)}%"></div>
      </div>
      <div class="scale-labels"><span>${esc(loLabel)}</span>${tickLabel ? `<span class="scale-tick-label">${esc(tickLabel)}</span>` : ""}<span>${esc(hiLabel)}</span></div>
      ${outside ? `<div class="stat-note">${esc(valueLabel)} is ${outside} this range</div>` : ""}
    </div>`;
}

function liftsBox(id, r, more = "") {
  if (!r?.ok) return box("lifts", "Lifts open", `<div class="box-value">${NA}</div>`);
  const total = (r.date === latestDateOf(id) ? seasonSummary(id).lifts_total : null) ?? r.lifts.length;
  const p = pct(r.lifts_open, total);
  return box("lifts", "Lifts open",
    `<div class="box-value">${r.lifts_open} <small>/ ${total}</small></div>
     <div class="box-note">${Math.round(p)}% open${r.afterHours ? ` · ${r.afterHours} now closed after hours` : ""}</div>${more ? `<div class="box-note box-more">${more}</div>` : ""}`, p, "fill-green");
}

function runsBox(id, r, more = "") {
  const runs = r?.runs || [];
  if (!r?.ok || !runs.length) {
    return box("runs", "Runs open", `<div class="box-value">${NA}</div><div class="box-note">Not published by the resort</div>`);
  }
  const p = pct(r.runs_open, runs.length);
  return box("runs", "Runs open",
    `<div class="box-value">${r.runs_open} <small>/ ${runs.length}</small></div>
     <div class="box-grades">${runsHtml(r)}</div>${runsAlertHtml(r, true)}${more ? `<div class="box-note box-more">${more}</div>` : ""}`, p, "fill-green");
}

function snowDepthBox(id, r, date, isLatest) {
  const depth = r?.ok ? r.snow_depth_cm : null;
  const label = seasonOf(date);
  let ref, refText;
  if (isLatest) {
    const start = Number(label.slice(0, 4)) - 1;
    const prev = `${start}-${String((start + 1) % 100).padStart(2, "0")}`;
    const lastMax = state.index.seasons[prev]?.summary?.[id]?.snow_depth_max_cm;
    if (lastMax != null) {
      ref = lastMax;
      refText = `Last season's max: ${lastMax} cm`;
    } else {
      ref = state.index.seasons[label]?.summary?.[id]?.snow_depth_max_cm;
      refText = `Last season's max: no records yet${ref != null ? ` (bar: this season's max so far, ${ref} cm)` : ""}`;
    }
  } else {
    ref = state.index.seasons[label]?.summary?.[id]?.snow_depth_max_cm;
    refText = `Season ${label} max: ${num(ref, " cm")}`;
  }
  const p = depth != null ? pct(depth, ref) : null;
  return box("depth", "Snow depth",
    `<div class="box-value">${num(depth, " cm")}</div><div class="box-note">${esc(refText)}</div>`, p, "fill-blue");
}

function weatherIcon(snowing) {
  if (snowing) {
    return `<div class="wx wx-snow" role="img" aria-label="Snowing" title="Snowing">${"<span></span>".repeat(14)}</div>`;
  }
  const rays = [0, 45, 90, 135, 180, 225, 270, 315].map(a =>
    `<line x1="24" y1="5" x2="24" y2="11" stroke="currentColor" stroke-width="3" stroke-linecap="round" transform="rotate(${a} 24 24)"/>`).join("");
  return `<div class="wx wx-sun" role="img" aria-label="Not snowing" title="Not snowing"><svg viewBox="0 0 48 48" width="44" height="44" aria-hidden="true">
    <circle cx="24" cy="24" r="9" fill="currentColor"/>${rays}</svg></div>`;
}

function outlookText(o) {
  if (!o) return "";
  if (o.date == null) return `No snow in the ${o.within_days}-day forecast`;
  if (o.days === 0) return `Snow expected today (~${o.cm} cm)`;
  const when = new Date(`${o.date}T12:00:00Z`).toLocaleDateString("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" });
  return `Next snow in ${o.days} day${o.days === 1 ? "" : "s"} (${when}, ~${o.cm} cm)`;
}

function newSnowBox(id, r, date, isLatest) {
  // Today: Open-Meteo's snowfall at the summit over the last 24 hours, the same for every
  // resort (fetched by the browser). Past days: the resort's own figure from that day's record,
  // or, where it has none, the weather model's snowfall at the summit that day.
  const reported = !isLatest && r?.ok ? r.new_snow_cm ?? null : null;
  const modelDay = !isLatest && reported == null && r?.temps?.kind === "final" ? r.temps.snowfall_cm ?? null : null;
  const value = isLatest ? state.forecast[id]?.snow24 ?? null : reported ?? modelDay;
  const t = r?.temps;
  let snowing = false, wxNote = "";
  if (isLatest) {
    const live = state.live[id]?.summit;
    if (live) {
      snowing = live.snowfall > 0 || SNOW_CODES.includes(live.code);
      wxNote = snowing ? "Snowing at the summit now" : "Not snowing at the summit now";
    }
  } else if (t?.snow_hours != null) {
    snowing = !!t.snowed;
    wxNote = `Snowed ${t.snow_hours} hour${t.snow_hours === 1 ? "" : "s"} at the summit that day`;
  }
  // Next snow: whenever it isn't snowing at the summit right now (the browser's own forecast,
  // which is fresher than the one stored with the morning's record).
  const outlook = isLatest && !snowing ? outlookText(state.forecast[id]?.outlook || r?.snow_outlook) : "";
  const s = state.index.seasons[seasonOf(date)]?.summary?.[id] || {};
  let graphic = "";
  if (reported != null) { // the season's min / mean / max are the resort's own figures
    graphic = s.new_snow_max_cm != null && s.new_snow_max_cm > s.new_snow_min_cm
      ? scale({ lo: s.new_snow_min_cm, hi: s.new_snow_max_cm, value, fillFrom: s.new_snow_min_cm, tick: s.new_snow_mean_cm,
          loLabel: `min ${s.new_snow_min_cm}`, hiLabel: `max ${s.new_snow_max_cm} cm`, valueLabel: `${value} cm`,
          tickLabel: `mean ${s.new_snow_mean_cm}` })
      : `<div class="stat-note">Compared with the season's min, mean and max new snow once there are a few days of records.</div>`;
  }
  const source = isLatest
    ? (value != null ? `<div class="box-note">Snowfall at the summit in the last 24 hours (Open-Meteo weather model)</div>`
                     : `<div class="box-note">Loading…</div>`)
    : reported != null ? `<div class="box-note">${state.index.resorts[id]?.area ? "Average of its resorts' reports" : "Reported by the resort"}</div>`
    : modelDay != null ? `<div class="box-note">Snowfall at the summit that day (Open-Meteo weather model; the resort gave no figure)</div>` : "";
  return box("snow", isLatest ? "New snow (24h)" : "New snow",
    `${weatherIcon(snowing)}
     <div class="box-value">${num(value, " cm")}</div>
     ${source}
     ${outlook ? `<div class="box-note box-outlook">${esc(outlook)}</div>` : ""}
     ${wxNote ? `<div class="box-note">${esc(wxNote)}</div>` : ""}
     ${graphic}`, null, "box-snow");
}

function tempBox(id, level, r, date, isLatest) {
  const info = state.index.resorts[id];
  // Today without a daily record yet (or its weather missing): the browser's own forecast.
  const t = r?.temps?.[level] || (isLatest ? state.forecast[id]?.[level] : null);
  const elevation = t?.elevation_m ?? info.elevation_m?.[level] ?? avgOf((info.members || []).map(m => state.index.resorts[m].elevation_m?.[level]), 0);
  const title = `${level === "summit" ? "Summit" : "Base"} at ${elevation ? `${Number(elevation).toLocaleString("en-GB")} m` : NA}${info.area ? " (average)" : ""}`;
  if (!t) return box(level, title, `<div class="box-value">${NA}</div>`);
  const kind = (r?.temps?.[level] ? r.temps.kind : "forecast") === "forecast" ? "forecast min / max" : "min / max";
  let below = "";
  if (isLatest) {
    const live = state.live[id]?.[level];
    below = live
      ? `<div class="box-note">Live: <strong>${deg(live.temp)} °C</strong> ${agoHtml(live.time)}</div>
         ${scale({ lo: t.min_c, hi: t.max_c, value: live.temp, loLabel: `${deg(t.min_c)}°`, hiLabel: `${deg(t.max_c)}°`,
                   valueLabel: `Live ${deg(live.temp)} °C` })}`
      : `<div class="box-note">Live: loading…</div>`;
  } else if (t.mean_c != null) {
    const s = state.index.seasons[seasonOf(date)]?.summary?.[id] || {};
    const lowest = s[`${level}_lowest_mean_c`], highest = s[`${level}_highest_mean_c`];
    below = `<div class="box-note">Day's mean: <strong>${deg(t.mean_c)} °C</strong>${lowest != null ? ` · season's lowest mean ${deg(lowest)} °C` : ""}</div>
      ${lowest != null && highest != null && highest > lowest
        ? scale({ lo: lowest, hi: highest, value: t.mean_c, loLabel: `lowest mean ${deg(lowest)}°`, hiLabel: `highest ${deg(highest)}°`,
                  valueLabel: `Mean ${deg(t.mean_c)} °C` })
        : ""}`;
  }
  return box(level, title,
    `<div class="box-value">${deg(t.min_c)} <small>/</small> ${deg(t.max_c)} <small>°C</small></div>
     <div class="box-note">${kind}</div>${below}`);
}

function boxesHtml(id, r, date, isLatest) {
  return liftsBox(id, r) + runsBox(id, r) + snowDepthBox(id, r, date, isLatest)
    + newSnowBox(id, r, date, isLatest) + tempBox(id, "base", r, date, isLatest) + tempBox(id, "summit", r, date, isLatest);
}

/** After live data arrives, redraw only the boxes that use it. */
function refreshLiveBoxes() {
  if (!currentPage?.isLatest) return;
  const { id, date, result } = currentPage;
  const redraw = {
    snow: () => newSnowBox(id, result, date, true),
    base: () => tempBox(id, "base", result, date, true),
    summit: () => tempBox(id, "summit", result, date, true),
  };
  for (const [key, html] of Object.entries(redraw)) {
    const el = view.querySelector(`[data-box="${key}"]`);
    if (el) el.outerHTML = html();
  }
}

function typeIcon(type, compact = false) {
  const seats = SEATS[type];
  let svg;
  if (type === "Gondola") {
    svg = `<path d="M3 5l18-2M12 4v4" stroke="currentColor" stroke-width="1.6"/>
      <rect x="6" y="8" width="12" height="11" rx="3" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M6 12h12" stroke="currentColor" stroke-width="1.6"/>`;
  } else if (type === "Ropeway") {
    svg = `<path d="M2 5l20-2M2 7l20-2" stroke="currentColor" stroke-width="1.4"/><path d="M12 6v3" stroke="currentColor" stroke-width="1.6"/>
      <rect x="4" y="9" width="16" height="11" rx="2" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M4 13h16M9 13v7M15 13v7" stroke="currentColor" stroke-width="1.4"/>`;
  } else if (type === "Magic carpet") {
    svg = `<path d="M3 18l18-6" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>
      <circle cx="12" cy="7" r="2" fill="currentColor"/><path d="M12 9v4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>`;
  } else if (seats || type === "Chairlift") {
    svg = `<path d="M12 2v6" stroke="currentColor" stroke-width="1.6"/><path d="M7 8h10v6H7z" fill="none" stroke="currentColor" stroke-width="1.6"/>
      <path d="M6 14h12l-1 4H7z" fill="currentColor"/><path d="M7 18v3M17 18v3" stroke="currentColor" stroke-width="1.6"/>`;
  } else if (type === "Surface lift") {
    svg = `<path d="M3 4l18 14" stroke="currentColor" stroke-width="1.6"/><path d="M11 10v6M8 16h6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>
      <circle cx="16" cy="13" r="1.8" fill="currentColor"/><path d="M16 15v4l-2 2" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" fill="none"/>`;
  } else if (type === "Train") {
    svg = `<rect x="6" y="3" width="12" height="13" rx="3" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M6 10h12" stroke="currentColor" stroke-width="1.6"/>
      <circle cx="9.5" cy="13" r="1" fill="currentColor"/><circle cx="14.5" cy="13" r="1" fill="currentColor"/><path d="M8 16l-2 5M16 16l2 5M5 21h14" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>`;
  } else {
    return `<span class="muted">${NA}</span>`;
  }
  return `<span class="type${compact ? " type-compact" : ""}"${compact ? ` title="${esc(TYPE_LABEL[type] || type)}"` : ""}><svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">${svg}</svg>${
    seats ? `<span class="seats" title="${seats}-seat">${seats}</span>` : ""}${compact ? "" : `<span class="type-label">${esc(TYPE_LABEL[type] || type)}</span>`}</span>`;
}

const CJK_RE = /[\u3040-\u30ff\u4e00-\u9fff]/;
// Language of the original (non-English) lift and run names in the lists being drawn: set by
// the page from the resort's country, so browsers pick Chinese or Japanese character forms.
let listLang = "ja";
function setListLang(id) {
  listLang = countryOf(id) === "China" ? "zh" : "ja";
}

function difficultyHtml(level) {
  const grades = LEVEL_GRADE[level];
  if (!grades) return `<span class="muted">${NA}</span>`;
  return `<span class="difficulty">${grades.map(g => `<span class="dot grade-${g}"></span>`).join("")}${esc(level)}</span>`;
}

function liftsTable(lifts, startOpen = false, ns = null) {
  const open = lifts.filter(l => l.status === "open").length;
  return `
    <details class="detail-table" data-list="lifts"${startOpen ? " open" : ""}>
      <summary><span class="summary-title">Lifts <span class="muted">· ${open} of ${lifts.length} open</span></span>
        ${liftTypeTotalsHtml(lifts)}</summary>
      <table>
        <thead><tr><th>Lift</th><th>Status</th><th>Operating hours</th><th>Type</th></tr></thead>
        <tbody>${lifts.map(l => `
          <tr>
            <td>${esc(l.name_en)}${isNightLift(ns, l) ? nightIcon(ns, "Night skiing lift") : ""}${l.name !== l.name_en ? `<span class="cell-note"${CJK_RE.test(l.name) ? ` lang="${listLang}"` : ""}>${esc(l.name)}</span>` : ""}</td>
            <td><span class="badge s-${esc(l.status)}" title="Resort's wording: ${esc(l.raw)}">${esc(STATUS_LABEL[l.status])}</span>${afterHoursTag(l)}</td>
            <td class="num">${esc(l.hours)}</td>
            <td>${typeIcon(l.lift_type)}</td>
          </tr>`).join("")}</tbody>
      </table>
    </details>`;
}

/** `steepId`: the resort whose run steepness to show (resort and Historical pages; Compare's
 *  narrow columns leave it out). The column stays hidden unless the resort has figures in
 *  steepness.yaml; fillSteepness() fills it in once the page is drawn. */
function runsTable(runs, startOpen = false, liftsOpen = null, steepId = null) {
  if (!runs.length) return `<p class="muted small">Runs: ${NA} (the resort doesn't publish run status).</p>`;
  const open = runs.filter(x => x.status === "open" || x.status === "partial").length;
  return `
    <details class="detail-table" data-list="runs"${startOpen ? " open" : ""}>
      <summary><span class="summary-title">Runs <span class="muted">· ${open} of ${runs.length} open</span>
        ${runsAlertHtml({ ok: true, lifts_open: liftsOpen, runs_open: open })}</span>
        ${runGradeTotalsHtml(runs)}</summary>
      ${steepId ? runFilterHtml(runs) : ""}
      <table${steepId ? ` class="steep-off len-off"` : ""}>
        <thead><tr><th>Run</th><th>Status</th><th>Difficulty</th>${steepId ? `<th class="steep-col">Steepness <span class="th-sub">avg / max</span>${steepUnitToggleHtml()}</th><th class="len-col">Length</th>` : ""}</tr></thead>
        <tbody>${runs.map(x => `
          <tr data-status="${esc(x.status)}" data-grade="${esc(gradeOf(x.level).key)}" data-level="${esc(x.level || "")}">
            <td>${esc(x.name_en)}${x.name !== x.name_en ? `<span class="cell-note"${CJK_RE.test(x.name) ? ` lang="${listLang}"` : ""}>${esc(x.name)}</span>` : ""}</td>
            <td><span class="badge s-${esc(x.status)}" title="Resort's wording: ${esc(x.raw)}">${esc(RUN_STATUS_LABEL[x.status])}</span>${afterHoursTag(x)}</td>
            <td class="diff-cell">${levelHtml(x.level, x.level_src)}</td>${steepId ? steepCell(steepId, x) + `<td class="num len-col"></td>` : ""}
          </tr>`).join("")}</tbody>
      </table>
      ${steepId ? `<p class="muted small steep-note" data-steep-note hidden></p>` : ""}
    </details>`;
}

// ------------------------------------------------------------------ run details (data/runs/<id>.json, from scraper/run_details.py)

const steepFiles = new Map(); // resort id -> Promise of its file (or null)

function loadSteepness(id) {
  if (!steepFiles.has(id)) {
    steepFiles.set(id, fetch(`data/runs/${encodeURIComponent(id)}.json`).then(r => (r.ok ? r.json() : null)).catch(() => null));
  }
  return steepFiles.get(id);
}

/** A run's steepness cell, filled in later. Runs of an area (Niseko United) look themselves up
 *  in their own resort's file, under their own name. */
function steepCell(pageId, x) {
  return `<td class="num steep steep-col" data-steep-resort="${esc(x.resort || pageId)}" data-steep-run="${esc(x.orig || x.name)}"${
    x.tag ? ` data-run-tag="${esc(x.tag)}"` : ""}>…</td>`;
}

/** Steepness in % (as stored) or degrees: the visitor's choice, kept in the browser. */
function steepUnit() {
  try { return localStorage.getItem("steepUnit") === "deg" ? "deg" : "pct"; } catch { return "pct"; }
}

/** 17.6 (%) -> "17.6%", or in degrees "10.0°". Missing -> "–". */
function steepFormatter(unit = steepUnit()) {
  return v => (v == null ? "–" : unit === "deg" ? `${(Math.atan(v / 100) * 180 / Math.PI).toFixed(1)}°` : `${v}%`);
}

/** The "% | °" switch in the Steepness column header. */
function steepUnitToggleHtml() {
  const unit = steepUnit();
  return `<span class="unit-toggle" role="group" aria-label="Steepness unit">${[["pct", "%"], ["deg", "°"]].map(([u, label]) =>
    `<button type="button" data-steep-unit="${u}" aria-pressed="${u === unit}"${u === unit ? ` class="is-on"` : ""}
      title="${u === "pct" ? "Percent (100% = 45°)" : "Degrees"}">${label}</button>`).join("")}</span>`;
}

// One click handler for every switch on every page.
document.addEventListener("click", e => {
  const b = e.target.closest("[data-steep-unit]");
  if (!b) return;
  e.preventDefault();
  e.stopPropagation();
  try { localStorage.setItem("steepUnit", b.dataset.steepUnit); } catch { /* ignore */ }
  document.querySelectorAll("[data-steep-unit]").forEach(x => {
    const on = x.dataset.steepUnit === b.dataset.steepUnit;
    x.classList.toggle("is-on", on);
    x.setAttribute("aria-pressed", String(on));
  });
  document.querySelectorAll("table").forEach(t => t.classList.contains("steep-off") || t.classList.add("steep-refresh"));
  fillSteepness(view);
});

/** Fill in the run details from data/runs/<id>.json (scraper/run_details.py): steepness and
 *  length, run numbers (where the resort numbers its runs), difficulty where the resort gives
 *  none (from the spreadsheet, or inferred from steepness: marked "unofficial"), and runs made
 *  of several sections on the status page (one row per run, its sections in a dropdown).
 *  Columns stay hidden for lists without figures; the sources go under the list. */
async function fillSteepness(root) {
  const cells = [...root.querySelectorAll("td[data-steep-run]")];
  if (!cells.length) return;
  const ids = [...new Set(cells.map(c => c.dataset.steepResort))];
  const files = Object.fromEntries(await Promise.all(ids.map(async id => [id, await loadSteepness(id)])));
  const fmt = steepFormatter();
  const steepHtml = s => (s && (s.avg != null || s.max != null)
    ? `<span title="Average ${fmt(s.avg)}, steepest ${fmt(s.max)}">${fmt(s.avg)} / ${fmt(s.max)}</span>${
      s.steep_src === "estimate" ? `<span class="tag-est" title="${esc(ESTIMATE_NOTE)}">est.</span>` : ""}`
    : `<span class="muted">${NA}</span>`);
  const lenHtml = s => (s?.len != null ? `${Number(s.len).toLocaleString("en-GB")} m` : `<span class="muted">${NA}</span>`);

  for (const c of cells) {
    const s = files[c.dataset.steepResort]?.runs?.[c.dataset.steepRun];
    c.innerHTML = steepHtml(s);
    const row = c.parentElement, lenCell = row.querySelector("td.len-col");
    row.dataset.steep = s?.avg ?? "";
    row.dataset.steepMax = s?.max ?? "";
    row.dataset.len = s?.len ?? "";
    if (lenCell) lenCell.innerHTML = lenHtml(s);
    // difficulty the resort doesn't publish
    const diff = row.querySelector("td.diff-cell");
    if (s?.level && diff && !row.dataset.levelFilled && row.dataset.grade === "other") {
      row.dataset.levelFilled = "1";
      row.dataset.grade = gradeOf(s.level).key;
      row.dataset.level = s.level;
      diff.innerHTML = levelHtml(s.level, s.level_src);
    }
  }
  for (const c of root.querySelectorAll("td[data-steep-group]")) {   // grouped runs' own figures (unit switch)
    const [id, i] = c.dataset.steepGroup.split("|");
    c.innerHTML = steepHtml(files[id]?.groups?.[+i]);
  }
  root.querySelectorAll("table").forEach(table => {
    if (!table.querySelector("td[data-steep-run]")) return;
    groupRuns(table, files, steepHtml, lenHtml);
    numberRuns(table, files);
    refreshGrades(table);
  });
  // a column (and its filter) only for lists that have some figures
  root.querySelectorAll("table.len-off").forEach(table => {
    if (![...table.querySelectorAll("tbody tr")].some(r => r.dataset.len)) return;
    table.classList.remove("len-off");
    table.closest("details")?.querySelector('[data-rf-needs="len"]')?.removeAttribute("hidden");
  });
  root.querySelectorAll("table").forEach(table => {
    if ([...table.querySelectorAll("tbody tr")].some(r => r.dataset.steep || r.dataset.steepMax)) {
      table.closest("details")?.querySelector('[data-rf-needs="steep"]')?.removeAttribute("hidden");
    }
  });
  root.querySelectorAll("table").forEach(table => {
    if (!table.querySelector("td[data-steep-run]")) return;
    const used = [...new Set([...table.querySelectorAll("td[data-steep-run]")].map(c => c.dataset.steepResort))]
      .filter(id => files[id]);
    const hasSteep = [...table.querySelectorAll("tbody tr")].some(r => r.dataset.steep || r.dataset.steepMax);
    if (hasSteep) table.classList.remove("steep-off");
    const note = table.closest("details")?.querySelector("[data-steep-note]");
    if (note) note.innerHTML = detailsNote(table, used.map(id => files[id]), hasSteep);
    if (note) note.hidden = !note.innerHTML;
  });
  syncRunFilterInputs(root);
  applyRunFilters(root);
}

const ESTIMATE_NOTE = "Estimated from OpenStreetMap run lines and terrain heights. Unofficial: it can be several points off.";
const INFERRED_NOTE = "Unofficial: the resort doesn't publish a difficulty for this run, so it's inferred from the run's steepness using the region's usual grading.";

/** A difficulty, with "unofficial" when inferred from steepness. */
function levelHtml(level, src) {
  return difficultyHtml(level) + (src === "inferred"
    ? `<span class="tag-unofficial" title="${esc(INFERRED_NOTE)}">unofficial</span>`
    : src === "sheet" ? `<span class="tag-src" title="From the run details spreadsheet (the resort's status page gives none)">*</span>` : "");
}

/** Text under a runs list: what the columns mean and where the figures come from. */
function detailsNote(table, files, hasSteep) {
  const parts = [];
  const srcs = new Set();
  files.forEach(f => Object.entries(f.sources || (f.source ? { resort: f.source } : {}))
    .forEach(([k, v]) => k !== "estimate" && srcs.add(v)));
  if (hasSteep) {
    parts.push(`Steepness: average / steepest part, in ${steepUnit() === "deg" ? "degrees" : "% (100% = 45°)"}${
      table.classList.contains("len-off") ? "" : "; length in metres"}`);
  }
  if (srcs.size && (hasSteep || !table.classList.contains("len-off") || table.querySelector(".tag-src, td.no-col"))) {
    parts.push(`From ${[...srcs].map(esc).join("; ")}`);
  }
  if (table.querySelector(".tag-est")) parts.push(`<span class="tag-est">est.</span> ${esc(ESTIMATE_NOTE.replace(/\.$/, ""))}`);
  if (table.querySelector(".tag-src")) parts.push(`* Difficulty from the spreadsheet (the resort's status page gives none)`);
  if (table.querySelector(".tag-unofficial")) {
    parts.push(`<span class="tag-unofficial">unofficial</span> difficulty: the resort gives none, so it's inferred from the run's steepness by the region's usual grading`);
  }
  if (table.querySelector("tr.run-group")) parts.push("▸ opens a run made of several sections on the resort's status page");
  return parts.length ? parts.join(". ") + "." : "";
}

/** Runs that are one run in the spreadsheet but several sections on the status page (Rusutsu's
 *  Bambi = Upper + Lower Bambi): one row for the run, "Partly open" when only some sections
 *  are, and the sections in a dropdown under it. */
function groupRuns(table, files, steepHtml, lenHtml) {
  if (table.dataset.grouped) return;
  table.dataset.grouped = "1";
  const hist = table.hasAttribute("data-hist");
  const rows = [...table.querySelectorAll("tbody tr[data-status]")];
  const rowOf = (id, name) => rows.find(r => {
    const c = r.querySelector("td[data-steep-run]");
    return c && c.dataset.steepResort === id && c.dataset.steepRun === name;
  });
  for (const [id, f] of Object.entries(files)) {
    (f?.groups || []).forEach((g, gi) => {
      const members = g.members.map(n => rowOf(id, n)).filter(Boolean);
      if (members.length < 2) return;
      const key = `${id}|${gi}`;
      const tag = members[0].querySelector("td[data-steep-run]").dataset.runTag;
      const st = members.map(r => r.dataset.status);
      const some = st.filter(s => s === "open" || s === "partial").length;
      const status = some === 0 ? (st.every(s => s === st[0]) ? st[0] : "closed")
        : some === st.length && st.every(s => s === "open") ? "open" : "partial";
      // the sections' own wording when they all say the same ("Closed up till now" on Historical)
      const words = [...new Set(members.map(r => r.querySelector(".badge")?.textContent || ""))];
      const label = words.length === 1 && words[0] ? words[0]
        : hist ? { open: "Open", partial: "Partly opened", closed: "Closed" }[status] || NA
        : RUN_STATUS_LABEL[status] || NA;
      const levels = [...new Set(members.filter(r => r.dataset.grade !== "other").map(r => r.querySelector("td.diff-cell")?.innerHTML))];
      const own = g.level ? levelHtml(g.level, g.level_src) : levels.join(" ") || difficultyHtml(null);
      const grade = g.level ? gradeOf(g.level).key
        : (members.map(r => r.dataset.grade).find(k => k !== "other") || "other");
      const tr = document.createElement("tr");
      tr.className = "run-group";
      const hardest = members.map(r => r.dataset.level).filter(l => LEVEL_RANK[l] != null)
        .sort((a, b) => LEVEL_RANK[b] - LEVEL_RANK[a])[0] || "";
      Object.assign(tr.dataset, { status, grade, level: g.level || hardest, steep: g.avg ?? "", steepMax: g.max ?? "", len: g.len ?? "", group: key });
      tr.innerHTML = `
        <td><button type="button" class="seg-toggle" data-seg-toggle="${esc(key)}" aria-expanded="false"
          title="Show its ${members.length} sections"><span class="seg-arrow" aria-hidden="true">▸</span>${
          esc(g.name)}${tag ? ` (${esc(tag)})` : ""}</button><span class="cell-note">${members.length} sections</span></td>
        <td><span class="badge s-${esc(status)}" title="${some} of ${members.length} sections open">${esc(label)}</span></td>
        <td class="diff-cell">${own}</td>
        <td class="num steep steep-col" data-steep-group="${esc(key)}">${steepHtml(g)}</td>
        <td class="num len-col">${lenHtml(g)}</td>`;
      if (members[0].dataset.order != null) tr.dataset.order = members[0].dataset.order;
      members[0].before(tr);
      let at = tr;
      for (const m of members) {
        m.classList.add("seg-row");
        m.dataset.segOf = key;
        m.hidden = true;
        at.after(m);
        at = m;
      }
    });
  }
}

/** A "No." column for resorts that number their runs (run_details.yaml: show_numbers). */
function numberRuns(table, files) {
  if (table.dataset.numbered) return;
  const no = r => {
    if (r.dataset.group) {
      const [id, i] = r.dataset.group.split("|");
      return files[id]?.groups?.[+i]?.no;
    }
    const c = r.querySelector("td[data-steep-run]");
    const f = c && files[c.dataset.steepResort];
    return f?.numbers ? f.runs?.[c.dataset.steepRun]?.no : null;
  };
  const rows = [...table.querySelectorAll("tbody tr")];
  if (!rows.some(r => r.dataset.group ? files[r.dataset.group.split("|")[0]]?.numbers : no(r) != null)) return;
  table.dataset.numbered = "1";
  table.querySelector("thead tr").insertAdjacentHTML("afterbegin", `<th class="no-col">No.</th>`);
  for (const r of rows) {
    const n = r.classList.contains("seg-row") ? null : no(r);
    r.insertAdjacentHTML("afterbegin", `<td class="num no-col">${n != null ? esc(String(n)) : ""}</td>`);
  }
}

/** After difficulties were filled in: the grade circles in the list's heading and the
 *  Difficulty filter's buttons. */
function refreshGrades(table) {
  const details = table.closest("details");
  if (!details) return;
  const rows = [...table.querySelectorAll("tbody tr[data-status]")];
  const segs = rows.filter(r => !r.classList.contains("run-group"));
  const counts = new Map();
  for (const r of segs) counts.set(r.dataset.grade, (counts.get(r.dataset.grade) || 0) + 1);
  const totals = details.querySelector("summary .grades");
  if (totals) {
    totals.innerHTML = GRADES.filter(g => counts.has(g.key)).map(g =>
      `<span class="grade grade-${g.key}" title="${esc(g.label)}: ${counts.get(g.key)} runs">${counts.get(g.key)}</span>`).join("");
  }
  const order = details.querySelector('[data-rf-needs="grades"]');
  if (order) {
    const ranks = new Set(rows.filter(r => !r.classList.contains("seg-row")).map(r => LEVEL_RANK[r.dataset.level]).filter(v => v != null));
    order.hidden = ranks.size < 2;
  }
}

// Open / close a grouped run's sections.
document.addEventListener("click", e => {
  const b = e.target.closest("[data-seg-toggle]");
  if (!b) return;
  e.preventDefault();
  const open = b.getAttribute("aria-expanded") !== "true";
  b.setAttribute("aria-expanded", String(open));
  b.closest("tr").classList.toggle("is-open", open);
  const table = b.closest("table");
  table.querySelectorAll(`tr[data-seg-of="${CSS.escape(b.dataset.segToggle)}"]`).forEach(r => { r.hidden = !open; });
});

// ------------------------------------------------------------------ runs list: search, status, order

// Shared by every runs list and kept while browsing (not saved): the status shown and the order
// ("" = the resort's own; "level-desc" hardest first, "level-asc" easiest first, "steep-desc" /
// "steep-asc" by average steepness, "len-desc" / "len-asc" by length). Ordering hides nothing:
// runs without the figure go last. The search box belongs to its list (empty on a new page).
const runFilter = { status: "all", sort: "" };
const RUN_SORTS = [
  { key: "level", label: "Difficulty", needs: "grades", desc: "Hardest first", asc: "Easiest first" },
  { key: "steep", label: "Steepness", needs: "steep", desc: "Steepest first", asc: "Least steep first" },
  { key: "len", label: "Length", needs: "len", desc: "Longest first", asc: "Shortest first" },
];
// Difficulty from easy to hard, for ordering (one list only has one region's grades).
const LEVEL_RANK = {
  "First timer": 0, Beginner: 1, Green: 1, "Green circle": 1, "Beginner/Intermediate": 1.5,
  Blue: 2, "Blue square": 2, "Double blue square": 2.5, Intermediate: 3, Red: 3, "Intermediate/Advanced": 3.5,
  Advanced: 4, Black: 4, "Black diamond": 4, Expert: 5, "Double black diamond": 5,
};

function runFilterHtml(runs, hist = false) {
  if (runs.length < 2) return "";
  const labels = hist ? { all: "All", open: "Opened", closed: "Didn't open" } : { all: "All", open: "Open", closed: "Closed" };
  const ranked = new Set(runs.map(x => LEVEL_RANK[x.level]).filter(v => v != null));
  const btn = (key, label, title) =>
    `<button type="button" class="seg-btn" data-rf-sort="${key}" title="${esc(title)}">${esc(label)}</button>`;
  return `
    <div class="run-filter" data-run-filter>
      <div class="rf-group rf-search">
        <input type="search" data-rf-search placeholder="Search runs" aria-label="Search runs" autocomplete="off" spellcheck="false">
      </div>
      <div class="rf-group">
        <span class="rf-label">Status</span>
        <div class="seg">${Object.entries(labels).map(([k, l]) =>
          `<button type="button" class="seg-btn" data-rf-status="${k}">${esc(l)}</button>`).join("")}</div>
      </div>
      <div class="rf-group">
        <span class="rf-label">Order</span>
        <div class="seg">${btn("", "Resort's order", "The order of the resort's status page")}</div>
      </div>
      ${RUN_SORTS.map(s => `
      <div class="rf-group" data-rf-needs="${s.needs}"${s.needs !== "grades" || ranked.size < 2 ? " hidden" : ""}>
        <span class="rf-label">${s.label}</span>
        <div class="seg">${btn(`${s.key}-desc`, s.desc, `Order the runs: ${s.desc.toLowerCase()} (runs without it last)`)}${
          btn(`${s.key}-asc`, s.asc, `Order the runs: ${s.asc.toLowerCase()} (runs without it last)`)}</div>
      </div>`).join("")}
      <div class="rf-group rf-end">
        <span class="rf-count" data-rf-count></span>
        <button type="button" class="rf-reset" data-rf-reset hidden>Reset</button>
      </div>
    </div>`;
}

function runFilterActive(bar) {
  return runFilter.status !== "all" || !!runFilter.sort || !!bar?.querySelector("[data-rf-search]")?.value.trim();
}

/** Kept for callers (the old range inputs needed it); nothing to sync now. */
function syncRunFilterInputs() {}

const searchKey = s => (s || "").normalize("NFKC").toLowerCase().replace(/[\s\-–—_.,'’・()（）/]+/g, "");

/** Put the list's runs in the chosen order (a grouped run moves with its sections). */
function sortRuns(details) {
  const body = details.querySelector("tbody");
  const tops = [...body.querySelectorAll("tr[data-status]:not(.seg-row)")];
  tops.forEach((r, i) => { if (r.dataset.order == null) r.dataset.order = i; });   // the resort's own order
  const [key, way] = runFilter.sort.split("-");
  const dir = way === "asc" ? 1 : way === "desc" ? -1 : 0;
  const num = v => (v === "" || v == null ? null : +v);
  const steepOf = r => num(r.dataset.steep) ?? num(r.dataset.steepMax);
  const value = {
    level: r => LEVEL_RANK[r.dataset.level] ?? null,
    steep: steepOf,
    len: r => num(r.dataset.len),
  }[key];
  // ties: difficulty by steepness then length; steepness by the steepest part; length by steepness
  const tie = { level: [steepOf, r => num(r.dataset.len)], steep: [r => num(r.dataset.steepMax)], len: [steepOf] }[key] || [];
  const cmp = (f, a, b) => {
    const [x, y] = [f(a), f(b)];
    if (x == null && y == null) return 0;
    if (x == null || y == null) return x == null ? 1 : -1;   // without the figure: last
    return dir * (x - y);
  };
  const sorted = [...tops].sort((a, b) => {
    if (dir && value) {
      const c = cmp(value, a, b);
      if (c) return c;
      for (const f of tie) { const t = cmp(f, a, b); if (t) return t; }
    }
    return a.dataset.order - b.dataset.order;
  });
  if (sorted.every((r, i) => r === tops[i])) return;
  for (const r of sorted) {
    body.append(r);
    if (r.dataset.group) body.querySelectorAll(`tr[data-seg-of="${CSS.escape(r.dataset.group)}"]`).forEach(s => body.append(s));
  }
}

/** Show the runs that pass the status and search, in the chosen order, in every runs list. */
function applyRunFilters(root = view) {
  root.querySelectorAll("[data-run-filter]").forEach(bar => {
    const details = bar.closest("details");
    const rows = [...details.querySelectorAll("tbody tr[data-status]:not(.seg-row)")]; // a grouped run counts once
    const q = searchKey(bar.querySelector("[data-rf-search]")?.value);
    const nameOf = r => searchKey(r.cells[r.querySelector("td.no-col") ? 1 : 0]?.textContent);
    const sectionsOf = g => [...details.querySelectorAll(`tr[data-seg-of="${CSS.escape(g.dataset.group)}"]`)];
    let shown = 0;
    for (const row of rows) {
      const open = row.dataset.status === "open" || row.dataset.status === "partial";
      let ok = runFilter.status === "all" || (runFilter.status === "open" ? open : !open);
      if (ok && q) ok = nameOf(row).includes(q) || (!!row.dataset.group && sectionsOf(row).some(s => nameOf(s).includes(q)));
      row.hidden = !ok;
      if (ok) shown += 1;
    }
    sortRuns(details);
    // a grouped run's sections: shown when the run is and its dropdown is open (or they match the search)
    details.querySelectorAll("tr.run-group").forEach(g => {
      const open = g.querySelector("[data-seg-toggle]")?.getAttribute("aria-expanded") === "true";
      const byName = q && nameOf(g).includes(q);
      sectionsOf(g).forEach(r => { r.hidden = g.hidden || !(open || (q && !byName && nameOf(r).includes(q))); });
    });
    // an order whose figures this list doesn't have counts as the resort's order here
    const usable = runFilter.sort && !bar.querySelector(`[data-rf-sort="${runFilter.sort}"]`)?.closest("[hidden]");
    bar.querySelectorAll("[data-rf-sort]").forEach(b => b.classList.toggle("is-active", b.dataset.rfSort === (usable ? runFilter.sort : "")));
    bar.querySelectorAll("[data-rf-status]").forEach(b => b.classList.toggle("is-active", b.dataset.rfStatus === runFilter.status));
    bar.querySelector("[data-rf-count]").textContent = shown === rows.length ? `${rows.length} runs` : `Showing ${shown} of ${rows.length} runs`;
    bar.querySelector("[data-rf-reset]").hidden = !runFilterActive(bar);
  });
}

document.addEventListener("click", e => {
  const status = e.target.closest("[data-rf-status]");
  const sort = e.target.closest("[data-rf-sort]");
  const reset = e.target.closest("[data-rf-reset]");
  if (!status && !sort && !reset) return;
  if (status) runFilter.status = status.dataset.rfStatus;
  if (sort) runFilter.sort = sort.dataset.rfSort;
  if (reset) {
    Object.assign(runFilter, { status: "all", sort: "" });
    view.querySelectorAll("[data-rf-search]").forEach(i => { i.value = ""; });
  }
  applyRunFilters(view);
});

document.addEventListener("input", e => {
  if (e.target.closest("[data-rf-search]")) applyRunFilters(view);
});

// A video camera, for the "Live cams" button (resorts.yaml: webcams).
const CAM_ICON = `<svg class="cam-icon" viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><rect x="2.5" y="6.5" width="13" height="11" rx="2" fill="none" stroke="currentColor" stroke-width="2"/><path d="M15.5 10.5l6-3.5v10l-6-3.5z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/><circle cx="6.5" cy="10" r="1.3" fill="#e5484d"/></svg>`;

function mapHtml(info) {
  const m = info.map;
  if (!m?.url) return "";
  const note = m.note ? `<p class="muted small">${esc(m.note)}.</p>` : "";
  const credit = `<p class="muted small">Map © ${esc(info.name)}, from the resort's website.</p>`;
  if (m.type === "image") {
    return `
      <section class="map">
        <h2>Trail map</h2>
        <a href="${esc(m.url)}" target="_blank" rel="noopener" title="Open full size">
          <img src="${esc(m.url)}" alt="Trail map of ${esc(info.name)}" loading="lazy">
        </a>
        ${note}${credit}
      </section>`;
  }
  const what = m.type === "pdf" ? "Open the trail map (PDF)" : "Open the trail map";
  return `
    <section class="map">
      <h2>Trail map</h2>
      <p><a class="button" href="${esc(m.url)}" target="_blank" rel="noopener">${what} ↗</a></p>
      ${note}${credit}
    </section>`;
}

async function renderResortPage(id, date) {
  const info = state.index.resorts[id];
  if (!info) {
    view.innerHTML = `<p class="error">There's no resort called “${esc(id)}”.</p><p><a href="#/resorts">See all resorts</a></p>`;
    return;
  }
  recent.add(id);
  setListLang(id);
  date = date || latestDateOf(id);
  const isLatest = date === latestDateOf(id);
  let day = state.latestDay;
  if (!isLatest) {
    try {
      const season = await loadSeason(seasonOf(date));
      day = season.days.find(d => d.date === date);
    } catch {
      day = null;
    }
  }
  const record = isLatest ? currentResult(id) : day?.results?.[id];
  const r = record ? { ...record, date } : record;
  currentPage = { id, date, result: r, isLatest };

  view.innerHTML = `
    <nav class="breadcrumb" aria-label="Breadcrumb">${lowDataOn() ? `<a href="#/">Home</a>` : `<a href="#/resorts">Resorts</a>`} › <span>${esc(info.name)}</span></nav>
    <div class="resort-head">
      <div>
        <h1 class="page-title">${esc(info.name)}${nightIcon(nightSkiing(id, date))}</h1>
        <p class="resort-links small">
          ${info.website ? `<a href="${esc(info.website)}" target="_blank" rel="noopener">Official website ↗</a> · ` : ""}
          <a href="${esc(info.source_url)}" target="_blank" rel="noopener">Lift status page ↗</a> · ${esc(placeOf(id))}${
            areaOfResort(id) ? ` · part of <a href="#/resort/${esc(areaOfResort(id))}">${esc(state.index.resorts[areaOfResort(id)].name)}</a>` : ""}
        </p>
        ${info.area ? `<p class="muted small">${membersOf(id).length} connected resorts: lifts and runs are totals; snow and temperatures are averages.</p>` : ""}
      </div>
      <div class="head-buttons">
        ${info.area ? `<button type="button" class="button" data-full-only data-compare-area title="Open Compare's graph with every resort of ${esc(info.name)}">Compare all ${membersOf(id).length}</button>` : ""}
        ${info.area ? `<button type="button" class="button button-secondary" data-full-only data-compare-whole title="Add ${esc(info.name)} (all its resorts together, this season) to Compare">+ Compare</button>` : ""}
        ${info.webcams ? `<a class="button button-secondary cam-button" href="${esc(info.webcams)}" target="_blank" rel="noopener"
          title="The resort's live camera page (opens in a new tab)">${CAM_ICON}Live cams ↗</a>` : ""}
        <a class="button button-secondary" data-full-only href="#/history/${esc(id)}">Switch to historical</a>
        <button class="pin pin-large${pins.has(id) ? " is-pinned" : ""}" type="button" data-pin="${esc(id)}"
          aria-pressed="${pins.has(id)}">${pinIcon(pins.has(id))}<span>${pins.has(id) ? "Pinned" : "Pin"}</span></button>
      </div>
    </div>
    <p class="muted small date-line">${[
      isLatest ? (r?.liveStatus ? statusTimeHtml(id) : "") : `Historical record: <strong>${esc(formatDay(date))}</strong>`,
      r?.source_updated ? `resort last updated ${esc(formatLocal(r.source_updated, tzOf(id)))}` : "",
    ].filter(Boolean).join(" · ")}</p>

    ${isLatest ? staleHtml(id, true) : ""}
    ${!r ? `<p class="warn">No data for this day.</p>` : !r.ok && !(isLatest && failingSince(id)) ? `<p class="warn">Couldn't read the resort's page this day.</p>` : ""}
    <div class="boxes">${boxesHtml(id, r, date, isLatest)}</div>

    ${info.area ? areaMembersHtml(id, m => {
      const mr = isLatest ? currentResult(m) : day?.results?.[m];
      return mr?.ok ? `Lifts ${liftsHtml(m, mr)} · Runs ${runsHtml(mr)}` : mr ? `<span class="warn">Couldn't read page</span>` : NA;
    }, m => isLatest ? `#/resort/${m}` : `#/resort/${m}/${date}`) : ""}
    ${r?.ok ? liftsTable(r.lifts, false, nightSkiing(id, date)) + runsTable(r.runs || [], false, r.lifts_open, id) : ""}
    ${mapHtml(info)}`;
  fillSteepness(view);

  view.querySelector("button[data-pin]").addEventListener("click", () => {
    if (pins.toggle(id)) renderResortPage(id, isLatest ? null : date);
  });
  if (info.area) setupAreaButtons(id, isLatest ? null : { unit: "season", value: seasonOf(date) });
  linkBoxesToLists();
}

/** Present page: clicking the Lifts / Runs box opens its dropdown below and scrolls to it. */
function linkBoxesToLists() {
  for (const key of ["lifts", "runs"]) {
    const boxEl = view.querySelector(`.boxes [data-box="${key}"]`);
    const list = view.querySelector(`details[data-list="${key}"]`);
    if (!boxEl || !list) continue;
    boxEl.classList.add("box-clickable");
    boxEl.setAttribute("role", "button");
    boxEl.setAttribute("tabindex", "0");
    boxEl.querySelector(".box-body").insertAdjacentHTML("beforeend",
      `<div class="box-note box-more">See all ${key} ›</div>`);
    const go = () => {
      list.open = true;
      list.scrollIntoView({ behavior: "smooth", block: "start" });
      list.querySelector("summary")?.focus({ preventScroll: true });
    };
    boxEl.addEventListener("click", go);
    boxEl.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
  }
}

// ------------------------------------------------------------------ router

function route(scrollTop = true) {
  const path = location.hash.replace(/^#\/?/, "");
  const [page, id, date, value] = path.split("/");
  const tab = page === "resorts" || page === "resort" ? "resorts" : page === "history" ? "history" : page === "compare" ? "compare" : "home";
  document.body.classList.toggle("is-home", tab === "home"); // mountain drawing behind the Home page
  document.querySelectorAll(".tabs a").forEach(a => {
    if (a.dataset.tab === tab) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  currentPage = null;
  if (lowDataOn() && page) {
    const rid = page === "resort" && id ? decodeURIComponent(id) : null;
    if (!rid || !state.index.resorts[rid] || !lowDataAllows(rid)) {
      if (page !== "") toast(rid ? "Low data mode only shows your pinned resorts." : "Not available in low data mode.");
      history.replaceState(null, "", "#/");
      return route(scrollTop);
    }
    if (date) { history.replaceState(null, "", `#/resort/${encodeURIComponent(rid)}`); return route(scrollTop); }
  }
  if (scrollTop) sortPanelOpen = false; // a real page change closes the Sort panel
  if (page !== "history" && historyUI) { historyUI.graph?.destroy(); historyUI = null; }
  if (page !== "compare" && compareGraph) { compareGraph.destroy(); compareGraph = null; }
  if (page === "history") id ? renderHistoryPage(decodeURIComponent(id), date, value) : renderHistoryDirectory();
  else if (page === "compare") { compareSeen(); renderCompare(); }
  else if (page === "resort" && id) renderResortPage(decodeURIComponent(id), /^\d{4}-\d{2}-\d{2}$/.test(date || "") ? date : null);
  else if (page === "resorts") renderResorts();
  else renderHome();
  if (scrollTop) window.scrollTo(0, 0);
}

/** The groups' live files (one per group; older data has only data/live.json). */
function liveFiles() {
  const groups = Object.values(state.index.groups || {});
  return groups.length ? groups.map(g => g.live).filter(Boolean) : ["live.json"];
}

/** Fetch every group's live file and merge them; if anything changed, redraw the page
 *  (unless the visitor is typing a search). Entries get their file's date if they have none. */
async function loadLiveStatus(redraw = false) {
  const parts = await Promise.all(liveFiles().map(async file => {
    try {
      const resp = await fetch(`data/${file}`, { cache: "no-cache" });
      return resp.ok ? await resp.json() : null; // no live file yet (e.g. off-season): use the daily record
    } catch (err) {
      console.warn(`Live lift status unavailable (${file}):`, err.message);
      return null;
    }
  }));
  const merged = { updated: null, results: {} };
  const levels = await loadRunLevels();
  for (const p of parts.filter(Boolean)) {
    if (!merged.updated || p.updated > merged.updated) merged.updated = p.updated;
    for (const [id, e] of Object.entries(p.results || {})) {
      addRunLevels(levels, id, e?.runs);
      merged.results[id] = { date: p.date, ...e };
    }
  }
  if (!parts.some(Boolean)) return;
  const changed = JSON.stringify(parts.map(p => p?.updated)) !== state.liveStamp;
  state.liveStamp = JSON.stringify(parts.map(p => p?.updated));
  state.liveStatus = merged;
  if (redraw && changed && !document.activeElement?.classList.contains("search-input")) route(false);
}

// ------------------------------------------------------------------ start

/** Normal mode: the index, the latest season's daily records and every live file. */
async function loadFullData() {
  const resp = await fetch("data/lifts.json", { cache: "no-cache" });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  state.index = await resp.json();
  state.seasons = new Map();
  state.latestDates = {};
  state.lowData = false;
  injectAreas(); // connected resorts (areas.js)
  const labels = Object.keys(state.index.seasons || {}).sort();
  const label = labels[labels.length - 1];
  if (label) {
    // Each resort's latest record (resorts record on their own local day).
    const season = await loadSeason(label);
    const results = {};
    for (const d of [...season.days].reverse()) {
      for (const [id, r] of Object.entries(d.results)) {
        if (!results[id]) { results[id] = r; state.latestDates[id] = d.date; }
      }
    }
    state.latestDate = season.days[season.days.length - 1]?.date || null;
    state.latestDay = { date: state.latestDate, results };
  }
  if (IS_DEMO) injectDemoSeason();
  await loadLiveStatus();
}

async function start() {
  setupLowDataToggle(); // lowdata.js
  try {
    if (lowDataOn()) await loadLowData(); // only the pinned resorts' small files
    else await loadFullData();
    showCompareBadge(); // resorts added to Compare since it was last opened
  } catch (err) {
    view.innerHTML = `<p class="error">Couldn't load the data (${esc(err.message)}).</p>
      <p class="muted small">If you opened this file directly, run <code>python -m http.server -d docs</code>
      in the project folder and visit <a href="http://localhost:8000">http://localhost:8000</a> instead.</p>`;
    return;
  }
  window.addEventListener("hashchange", () => route());
  route();
  setInterval(() => (state.lowData ? refreshLowData(true) : loadLiveStatus(true)), STATUS_REFRESH_MS);
  fetchLive();
  setInterval(fetchLive, LIVE_REFRESH_MS);
  setInterval(tickAgo, 60 * 1000); // keep "(x min ago)" current
}

start();
