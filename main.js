const { Plugin, ItemView, PluginSettingTab, Setting, Notice, requestUrl, Platform } = require("obsidian");

function getDesktopNode(mod) {
  if (typeof Platform === "undefined" || !Platform.isDesktopApp) return null;
  try {
    const req = window["require"];
    return typeof req === "function" ? req(mod) : null;
  } catch (e) {
    return null;
  }
}


function stripWikilink(val) {
  if (!val) return "";
  const s = String(val).trim();
  const m = s.match(/^\[\[([^\]|]+)(?:\|([^\]]+))?\]\]$/);
  return m ? (m[2] || m[1]).trim() : s;
}

function formatGraphValue(val, asWikilink) {
  const clean = stripWikilink(val);
  if (!clean) return "";
  return asWikilink ? `[[${clean}]]` : clean;
}

function renderFilename(template, data, fallbackTemplate) {
  let out = String(template || fallbackTemplate)
    .replace(/\{\{author\}\}/gi, stripWikilink(data.author || ""))
    .replace(/\{\{director\}\}/gi, stripWikilink(data.director || ""))
    .replace(/\{\{title\}\}/gi, stripWikilink(data.title || ""))
    .replace(/\{\{year\}\}/gi, data.year ? String(data.year) : "");
  out = out.replace(/\(\s*\)/g, "").replace(/\[\s*\]/g, "");
  out = out.replace(/[\\/*?:"<>|]/g, "").replace(/\s+/g, " ").trim();
  out = out.replace(/^[-–—\s]+|[-–—\s]+$/g, "").trim();
  return out || stripWikilink(data.title || "Untitled").replace(/[\\/*?:"<>|]/g, "").trim();
}

function parsePropertyMap(rawJson) {
  if (!rawJson || !String(rawJson).trim()) return {};
  try {
    const parsed = JSON.parse(rawJson);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch (e) {
    return {};
  }
}

function pKey(propMap, canonical, defaultKey) {
  const custom = propMap && typeof propMap[canonical] === "string" ? propMap[canonical].trim() : "";
  return custom || defaultKey;
}

function getAllDefs(baseDefs, customStr) {
  const list = [...baseDefs];
  const existingKeys = new Set(list.map(d => d.key));
  const parts = String(customStr || "").split(/[,\n]+/).map(s => s.trim()).filter(Boolean);
  for (const name of parts) {
    const key = "custom:" + name.toLowerCase();
    if (!existingKeys.has(key)) {
      list.push({ key, en: name, sv: name, aliases: [name.toLowerCase()] });
      existingKeys.add(key);
    }
  }
  return list;
}

function normalizeDefKey(rawVal, defs, fallbackKey) {
  const v = String(rawVal || "").trim().toLowerCase();
  if (!v) return fallbackKey;
  for (const d of defs) {
    if (d.key === v || d.en.toLowerCase() === v || d.sv.toLowerCase() === v || (d.aliases && d.aliases.includes(v))) {
      return d.key;
    }
  }
  return "custom:" + v;
}

function defKeyToUi(key, defs, fallbackRaw = "") {
  const found = defs.find(d => d.key === key);
  if (found) return found.en;
  if (fallbackRaw) return fallbackRaw;
  if (String(key).startsWith("custom:")) return String(key).slice(7);
  return defs[0]?.en || "";
}

function defKeyToYaml(key, schema, defs) {
  const found = defs.find(d => d.key === key);
  if (found) return schema === "en" ? found.en : found.sv;
  if (String(key).startsWith("custom:")) return String(key).slice(7);
  return schema === "en" ? defs[0].en : defs[0].sv;
}

function safeParseJson(resp) {
  if (!resp) return null;
  try {
    if (typeof resp.text === "string" && resp.text.trim()) return JSON.parse(resp.text);
    return resp.json || null;
  } catch (e) { return null; }
}

function detectValidImageExt(arrayBuffer) {
  if (!arrayBuffer || arrayBuffer.byteLength < 200 || arrayBuffer.byteLength > 3 * 1024 * 1024) return null;
  const b = new Uint8Array(arrayBuffer, 0, Math.min(12, arrayBuffer.byteLength));
  if (b[0] === 0xFF && b[1] === 0xD8 && b[2] === 0xFF) return "jpg";
  if (b[0] === 0x89 && b[1] === 0x50 && b[2] === 0x4E && b[3] === 0x47) return "png";
  if (b[0] === 0x47 && b[1] === 0x49 && b[2] === 0x46 && b[3] === 0x38) return "gif";
  if (b.length >= 12 && b[0] === 0x52 && b[1] === 0x49 && b[2] === 0x46 && b[3] === 0x46 &&
      b[8] === 0x57 && b[9] === 0x45 && b[10] === 0x42 && b[11] === 0x50) return "webp";
  return null;
}

function applyTemplateTokens(template, vars) {
  return String(template).replace(/\{\{(\w+)\}\}/g, (_, k) => (vars[k] !== undefined ? String(vars[k]) : ""));
}

function parseCsvText(text) {
  const rows = []; let row = []; let cur = ""; let inQuotes = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"') { if (text[i + 1] === '"') { cur += '"'; i++; } else inQuotes = false; }
      else cur += ch;
    } else {
      if (ch === '"') inQuotes = true;
      else if (ch === ",") { row.push(cur); cur = ""; }
      else if (ch === "\n") { row.push(cur); rows.push(row); row = []; cur = ""; }
      else if (ch !== "\r") cur += ch;
    }
  }
  if (cur.length > 0 || row.length > 0) { row.push(cur); rows.push(row); }
  if (rows.length < 2) return [];
  const headers = rows[0].map(h => h.replace(/^\uFEFF/, "").trim().toLowerCase());
  const records = [];
  for (let r = 1; r < rows.length; r++) {
    if (!rows[r].some(c => c.trim())) continue;
    const obj = {};
    headers.forEach((h, idx) => { obj[h] = (rows[r][idx] || "").trim(); });
    records.push(obj);
  }
  return records;
}

function normalizeCsvDate(raw) {
  if (!raw) return "";
  const m = raw.trim().replace(/\//g, "-").match(/^(\d{4})-(\d{1,2})-(\d{1,2})/);
  return m ? `${m[1]}-${m[2].padStart(2, "0")}-${m[3].padStart(2, "0")}` : "";
}

function insertUnderHeading(content, candidateHeadings, defaultHeading, newBlock) {
  let matchedHeading = null; let idx = -1;
  for (const h of candidateHeadings) {
    const pos = content.indexOf(h);
    if (pos !== -1) { matchedHeading = h; idx = pos; break; }
  }
  if (idx === -1) return content.trimEnd() + `\n\n${defaultHeading}\n${newBlock}\n`;
  const afterHeading = idx + matchedHeading.length;
  const nextMatch = content.slice(afterHeading).match(/\n##\s+/);
  if (nextMatch) {
    const pos = afterHeading + nextMatch.index;
    return `${content.slice(0, pos).trimEnd()}\n${newBlock}\n${content.slice(pos)}`;
  }
  return content.trimEnd() + `\n${newBlock}\n`;
}

async function ensureVaultFolder(app, folderPath) {
  const parts = String(folderPath || "").split("/").filter(Boolean);
  let curr = "";
  for (const p of parts) {
    curr = curr ? `${curr}/${p}` : p;
    if (!app.vault.getAbstractFileByPath(curr)) await app.vault.createFolder(curr);
  }
}

async function downloadCoverSafely(app, settings, url, baseName, fallbackFolder) {
  if (settings.onlineSearchEnabled === false) return "";
  if (!url || !String(url).startsWith("http")) return url || "";
  try {
    const resp = await requestUrl({ url });
    const ext = detectValidImageExt(resp.arrayBuffer);
    if (!ext) return url;
    const folder = (settings.coversFolder || fallbackFolder).replace(/^\/+|\/+$/g, "");
    await ensureVaultFolder(app, folder);
    const safe = baseName.replace(/[\\/*?:"<>|]/g, "").trim().slice(0, 120);
    const fileName = `${safe}.${ext}`;
    const dest = `${folder}/${fileName}`;
    const existing = app.vault.getAbstractFileByPath(dest);
    if (existing) await app.vault.modifyBinary(existing, resp.arrayBuffer);
    else await app.vault.createBinary(dest, resp.arrayBuffer);
    return `[[${fileName}]]`;
  } catch (e) {
    return url;
  }
}

function collectMarkdownInFolder(folder, out = []) {
  if (!folder || !Array.isArray(folder.children)) return out;
  for (const child of folder.children) {
    if (Array.isArray(child.children)) collectMarkdownInFolder(child, out);
    else if (child.extension === "md") out.push(child);
  }
  return out;
}

function collectFolderPaths(folder, out = []) {
  if (!folder || !Array.isArray(folder.children)) return out;
  for (const child of folder.children) {
    if (Array.isArray(child.children)) {
      if (child.path && child.path !== "/") out.push(child.path);
      collectFolderPaths(child, out);
    }
  }
  return out;
}

async function findOrCreateTodayDailyNote(app, settings) {
  const now = new Date();
  const yyyy = String(now.getFullYear());
  const mm = String(now.getMonth() + 1).padStart(2, "0");
  const dd = String(now.getDate()).padStart(2, "0");
  const coreDaily = app.internalPlugins?.plugins?.["daily-notes"]?.instance?.options || {};
  const fmt = (settings.dailyNoteFormat || coreDaily.format || "YYYY-MM-DD").trim();
  const formatted = typeof window.moment === "function"
    ? window.moment(now).format(fmt)
    : fmt.replace(/YYYY/g, yyyy).replace(/MM/g, mm).replace(/DD/g, dd);

  const baseName = formatted.split("/").pop();
  const folder = (settings.dailyNotesFolder || coreDaily.folder || "").replace(/^\/+|\/+$/g, "");
  const dailyRoot = folder ? app.vault.getAbstractFileByPath(folder) : app.vault.getRoot();
  const scopedMd = collectMarkdownInFolder(dailyRoot);

  let file = null;
  if (scopedMd.length > 0) {
    const matches = scopedMd.filter(f => f.basename === baseName);
    matches.sort((a, b) => b.path.split("/").length - a.path.split("/").length);
    file = matches[0] || null;
  }
  if (!file) {
    let targetDir = folder;
    if (folder) {
      const yearPrefix = `${folder}/${yyyy}/`;
      const sibling = scopedMd.find(f => {
        if (!f.path.startsWith(yearPrefix)) return false;
        const sub = f.path.slice(yearPrefix.length).split("/")[0] || "";
        return sub.startsWith(mm + " ") || sub === mm;
      });
      if (sibling?.parent) targetDir = sibling.parent.path;
    }
    const relPath = formatted.includes("/") ? formatted : (targetDir ? `${targetDir}/${baseName}` : baseName);
    const fullPath = relPath.endsWith(".md") ? relPath : `${relPath}.md`;
    const parentDir = fullPath.includes("/") ? fullPath.slice(0, fullPath.lastIndexOf("/")) : "";
    if (parentDir) await ensureVaultFolder(app, parentDir);
    file = await app.vault.create(fullPath, `# ${baseName}\n\n`);
  }
  return file;
}

const VIEW_TYPE_WATCHDECK = "watchdeck-view";

const DEFAULT_SETTINGS = {
  filmsFolder: "Movies & TV",
  saveCoversLocally: true,
  onlineSearchEnabled: true,
  coversFolder: "Attachments/Posters",
  annualGoal: 50,
  metadataSchema: "en",
  filenameTemplate: "{{title}} ({{year}})",
  customNoteTemplate: "",
  customStatuses: "",
  propertyMapJson: "",
  ratingScale: 5,
  defaultStatus: "watchlist",
  defaultFormat: "cinema",
  customFormats: "Netflix, Max, Disney+, Apple TV+, Prime Video, Plex",
  linkDirector: false,
  linkGenre: false,
  mirrorToDailyNote: false,
  dailyNotesFolder: "Daily Notes",
  dailyNoteFormat: "YYYY-MM-DD",
  dailyNoteMirrorProperties: true,
  dailyNoteFilmsProp: "movies",
  dailyNoteMirrorBody: true,
  dailyNoteHeading: "## 🎬 Movies & TV",
  externalMediaPath: "",
  tmdbApiKey: "",
  dismissedRecs: []
};

const BASE_STATUS_DEFS = [
  { key: "watchlist", en: "Watchlist", sv: "Att se",     aliases: ["watchlist", "att se", "plan to watch", "to watch"] },
  { key: "watching",  en: "Watching",  sv: "Tittar",     aliases: ["watching", "tittar", "ser på", "in progress"] },
  { key: "watched",   en: "Watched",   sv: "Sedd",       aliases: ["watched", "sedd", "sedda", "completed", "seen"] },
  { key: "paused",    en: "Paused",    sv: "Pausad",     aliases: ["paused", "pausad", "on hold"] },
  { key: "dropped",   en: "Dropped",   sv: "Avbruten",   aliases: ["dropped", "avbruten"] },
  { key: "wishlist",  en: "Wishlist",  sv: "Önskelista", aliases: ["wishlist", "önskelista"] }
];

const MEDIA_TYPE_DEFS = [
  { key: "movie",  en: "Movie",     sv: "film",  aliases: ["movie", "film"] },
  { key: "series", en: "TV Series", sv: "serie", aliases: ["series", "tv series", "tv", "serie", "tv-serie", "tvseries", "tvminiseries"] }
];

const BASE_FORMAT_DEFS = [
  { key: "cinema",  en: "Cinema",     sv: "Bio",       aliases: ["cinema", "bio", "theater", "theatre"] },
  { key: "uhd",     en: "4K UHD",     sv: "4K UHD",    aliases: ["4k uhd", "4k", "uhd"] },
  { key: "bluray",  en: "Blu-ray",    sv: "Blu-ray",   aliases: ["blu-ray", "bluray", "bd"] },
  { key: "dvd",     en: "DVD",        sv: "DVD",       aliases: ["dvd"] },
  { key: "local",   en: "Local File", sv: "Lokal fil", aliases: ["local file", "lokal fil", "mkv", "mp4", "digital"] }
];

function stripHtmlText(raw) {
  if (!raw) return "";
  return String(raw)
    .replace(/<[^>]+>/g, " ")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#0?39;|&apos;|&#x27;/gi, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&nbsp;/g, " ")
    .replace(/&#(\d+);/g, (_, n) => String.fromCharCode(Number(n)))
    .replace(/\s+/g, " ")
    .trim();
}

function normTitleKey(s) {
  return stripHtmlText(s || "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
}

function extractImdbId(url) {
  const m = String(url || "").match(/(tt\d{5,10})/i);
  return m ? m[1] : "";
}

function yamlQuote(val) {
  return String(val ?? "").replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\r?\n+/g, " ").trim();
}

function isGenericGenre(g) {
  const v = stripWikilink(g || "").toLowerCase();
  return !v || v === "movie" || v === "tv series" || v === "series" || v === "film" || v === "uncategorized";
}

function formatSeriesBadge(seasons, episodes, status) {
  const parts = [];
  if (seasons !== "" && seasons !== null && seasons !== undefined && Number(seasons) > 0) {
    const s = Number(seasons);
    parts.push(`${s} ${s === 1 ? "season" : "seasons"}`);
  }
  if (episodes !== "" && episodes !== null && episodes !== undefined && Number(episodes) > 0) {
    const e = Number(episodes);
    parts.push(`${e} ${e === 1 ? "episode" : "episodes"}`);
  }
  if (status) parts.push(status);
  return parts.join(" · ");
}

function formatSeriesShort(seasons, episodes) {
  const s = Number(seasons) || 0;
  const e = Number(episodes) || 0;
  if (s && e) return `${s}S · ${e}ep`;
  if (s) return `${s}S`;
  if (e) return `${e}ep`;
  return "";
}

async function fetchTvMazeDetails(imdbId, title) {
  let show = null;
  if (imdbId) {
    try {
      const resp = await requestUrl({ url: `https://api.tvmaze.com/lookup/shows?imdb=${encodeURIComponent(imdbId)}` });
      show = safeParseJson(resp);
    } catch (e) {}
  }
  if (!show && title) {
    try {
      const resp = await requestUrl({ url: `https://api.tvmaze.com/singlesearch/shows?q=${encodeURIComponent(title)}` });
      const cand = safeParseJson(resp);
      if (cand && normTitleKey(cand.name) === normTitleKey(title)) show = cand;
    } catch (e) {}
  }
  if (!show || !show.id) return null;
  let seasonsCount = "";
  let episodesCount = "";
  try {
    const epResp = await requestUrl({ url: `https://api.tvmaze.com/shows/${show.id}/episodes` });
    const eps = safeParseJson(epResp) || [];
    if (Array.isArray(eps) && eps.length > 0) {
      const sSet = new Set(eps.map(e => e.season).filter(n => n !== null && n !== undefined));
      seasonsCount = sSet.size;
      episodesCount = eps.length;
    }
  } catch (e) {}
  if (!seasonsCount) {
    try {
      const sResp = await requestUrl({ url: `https://api.tvmaze.com/shows/${show.id}/seasons` });
      const ss = safeParseJson(sResp) || [];
      if (Array.isArray(ss) && ss.length > 0) {
        seasonsCount = ss.length;
        const total = ss.reduce((acc, s) => acc + (Number(s.episodeOrder) || 0), 0);
        if (total > 0) episodesCount = total;
      }
    } catch (e) {}
  }
  const network = show.network?.name || show.webChannel?.name || "";
  return {
    seasons: seasonsCount,
    episodes: episodesCount,
    seriesStatus: show.status || "",
    runtime: show.averageRuntime || show.runtime || "",
    genre: Array.isArray(show.genres) && show.genres.length ? show.genres[0] : "",
    director: network,
    summary: stripHtmlText(show.summary || ""),
    imdbUrl: show.externals?.imdb ? `https://www.imdb.com/title/${show.externals.imdb}/` : ""
  };
}

function parseRtPageHtml(html, url) {
  const out = { rtUrl: url, rtCritics: "", rtAudience: "", summary: "", genre: "", director: "", seasons: "" };
  const scMatch = html.match(/<script[^>]+id="media-scorecard-json"[^>]*>([\s\S]*?)<\/script>/i);
  if (scMatch) {
    try {
      const sc = JSON.parse(scMatch[1]);
      const cPct = sc?.criticsScore?.scorePercent;
      const aPct = sc?.audienceScore?.scorePercent;
      if (cPct !== undefined && cPct !== null && String(cPct).replace("%", "") !== "") {
        const n = parseInt(String(cPct).replace("%", ""), 10);
        if (!isNaN(n)) out.rtCritics = n;
      }
      if (aPct !== undefined && aPct !== null && String(aPct).replace("%", "") !== "") {
        const n = parseInt(String(aPct).replace("%", ""), 10);
        if (!isNaN(n)) out.rtAudience = n;
      }
      if (sc?.description) out.summary = stripHtmlText(sc.description);
    } catch (e) {}
  }
  const ldRe = /<script type="application\/ld\+json">([\s\S]*?)<\/script>/gi;
  let m;
  while ((m = ldRe.exec(html)) !== null) {
    try {
      const obj = JSON.parse(m[1]);
      if (obj["@type"] === "TVSeries" || obj["@type"] === "Movie") {
        if (Array.isArray(obj.genre) && obj.genre.length) out.genre = obj.genre[0];
        else if (typeof obj.genre === "string" && obj.genre) out.genre = obj.genre;
        if (obj.director) {
          const dirs = Array.isArray(obj.director) ? obj.director : [obj.director];
          const names = dirs.map(d => d?.name).filter(Boolean);
          if (names.length) out.director = names.join(", ");
        }
        if (obj.numberOfSeasons) out.seasons = Number(obj.numberOfSeasons) || "";
        else if (Array.isArray(obj.containsSeason) && obj.containsSeason.length) out.seasons = obj.containsSeason.length;
        break;
      }
    } catch (e) {}
  }
  return out;
}

async function fetchRottenTomatoesDetails(title, year, mediaTypeKey, castStr = "") {
  if (!title) return null;
  const wantPrefix = mediaTypeKey === "series" ? "/tv/" : "/m/";
  let searchHtml = "";
  try {
    const resp = await requestUrl({ url: `https://www.rottentomatoes.com/search?search=${encodeURIComponent(title)}` });
    searchHtml = resp.text || "";
  } catch (e) { return null; }

  const wantNorm = normTitleKey(title);
  const wantYear = parseInt(String(year || ""), 10) || null;
  const castTokens = String(castStr || "").split(/[,&]/).map(s => s.trim().toLowerCase()).filter(Boolean);
  const candidates = [];
  const rowRe = /<search-page-media-row([^>]*)>([\s\S]*?)<\/search-page-media-row>/gi;
  let rm;
  while ((rm = rowRe.exec(searchHtml)) !== null) {
    const attrs = rm[1] || "";
    const inner = rm[2] || "";
    const hrefM = inner.match(/href="(https:\/\/www\.rottentomatoes\.com\/(?:m|tv)\/[^"]+)"/i);
    if (!hrefM || !hrefM[1].includes(wantPrefix)) continue;
    const tM = inner.match(/slot="title"[^>]*>\s*([^<]+?)\s*<\/a>/i);
    const rTitle = stripHtmlText(tM ? tM[1] : "");
    const rn = normTitleKey(rTitle);
    let score = 0;
    if (rn === wantNorm) score += 100;
    else if (rn && wantNorm && (rn.includes(wantNorm) || wantNorm.includes(rn))) score += 40;
    else continue;

    const syM = attrs.match(/start-?year="(\d{4})"/i) || attrs.match(/release-?year="(\d{4})"/i);
    const rYear = syM ? parseInt(syM[1], 10) : null;
    if (wantYear && rYear) {
      const diff = Math.abs(wantYear - rYear);
      if (diff === 0) score += 60;
      else if (diff === 1) score += 35;
      else if (diff <= 2) score += 10;
      else score -= 40;
    }
    const castM = attrs.match(/cast="([^"]*)"/i);
    const rCast = stripHtmlText(castM ? castM[1] : "").toLowerCase();
    if (castTokens.length && rCast) {
      for (const ct of castTokens) { if (rCast.includes(ct)) score += 40; }
    }
    if (/tomatometer-?score="\d+"/i.test(attrs)) score += 5;
    candidates.push({ score, url: hrefM[1] });
  }
  candidates.sort((a, b) => b.score - a.score);
  if (!candidates.length) return null;

  try {
    const pageResp = await requestUrl({ url: candidates[0].url });
    const parsed = parseRtPageHtml(pageResp.text || "", candidates[0].url);
    if (mediaTypeKey === "series" && parsed.rtCritics === "") {
      try {
        const s1Resp = await requestUrl({ url: `${candidates[0].url}/s01` });
        const s1 = parseRtPageHtml(s1Resp.text || "", `${candidates[0].url}/s01`);
        if (s1.rtCritics !== "") parsed.rtCritics = s1.rtCritics;
        if (parsed.rtAudience === "" && s1.rtAudience !== "") parsed.rtAudience = s1.rtAudience;
      } catch (e) {}
    }
    return parsed;
  } catch (e) { return null; }
}

async function fetchWikipediaSummary(title, year, mediaTypeKey) {
  if (!title) return "";
  try {
    const hint = mediaTypeKey === "series" ? "TV series" : "film";
    const q = `${title} ${year || ""} ${hint}`.trim();
    const sResp = await requestUrl({ url: `https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch=${encodeURIComponent(q)}&srlimit=3&format=json` });
    const hit = safeParseJson(sResp)?.query?.search?.[0];
    if (!hit?.title) return "";
    const sumResp = await requestUrl({ url: `https://en.wikipedia.org/api/rest_v1/page/summary/${encodeURIComponent(hit.title.replace(/ /g, "_"))}` });
    return stripHtmlText(safeParseJson(sumResp)?.extract || "");
  } catch (e) { return ""; }
}

async function enrichMediaItem(item) {
  const title = stripWikilink(item.title || item.titel || "");
  const year = item.year || item.ar || "";
  const mediaTypeKey = item.mediaTypeKey || "movie";
  const imdbId = extractImdbId(item.imdbUrl || item.imdb || "");
  const castStr = item.cast || "";

  const tasks = [
    fetchRottenTomatoesDetails(title, year, mediaTypeKey, castStr),
    mediaTypeKey === "series" ? fetchTvMazeDetails(imdbId, title) : Promise.resolve(null)
  ];
  const [rtRes, tvRes] = await Promise.allSettled(tasks);
  const rt = rtRes.status === "fulfilled" ? rtRes.value : null;
  const tv = tvRes.status === "fulfilled" ? tvRes.value : null;

  let summary = rt?.summary || tv?.summary || "";
  if (!summary) summary = await fetchWikipediaSummary(title, year, mediaTypeKey);

  return {
    rtCritics: rt?.rtCritics ?? "",
    rtAudience: rt?.rtAudience ?? "",
    rtUrl: rt?.rtUrl || "",
    summary,
    seasons: mediaTypeKey === "series" ? (tv?.seasons || rt?.seasons || "") : "",
    episodes: mediaTypeKey === "series" ? (tv?.episodes || "") : "",
    seriesStatus: mediaTypeKey === "series" ? (tv?.seriesStatus || "") : "",
    director: (mediaTypeKey === "movie" ? rt?.director : tv?.director) || rt?.director || tv?.director || "",
    genre: rt?.genre || tv?.genre || "",
    runtime: tv?.runtime || "",
    imdbUrl: tv?.imdbUrl || ""
  };
}

async function queryImdbSuggestions(query, typeFilter = "all") {
  const cleanQ = query.trim().toLowerCase().replace(/\s+/g, "_");
  if (!cleanQ) return [];
  const firstChar = (cleanQ.match(/[a-z0-9]/) || ["x"])[0];
  const resp = await requestUrl({ url: `https://v3.sg.media-imdb.com/suggestion/${firstChar}/${encodeURIComponent(cleanQ)}.json`, headers: { Accept: "application/json" } });
  const out = [];
  for (const it of (safeParseJson(resp)?.d || [])) {
    if (!it.id || !String(it.id).startsWith("tt")) continue;
    const qid = String(it.qid || it.q || "").toLowerCase();
    if (qid.includes("game") || qid.includes("podcast") || qid.includes("music")) continue;
    const isSeries = qid.includes("series") || (qid.includes("tv") && !qid.includes("tvmovie"));
    const mediaTypeKey = isSeries ? "series" : "movie";
    if (typeFilter !== "all" && mediaTypeKey !== typeFilter) continue;
    const poster = (it.i?.imageUrl || "").replace(/_V1_\.jpg$/i, "_V1_UX500_.jpg");
    out.push({
      title: it.l || "Untitled", year: it.y ? String(it.y) : "", director: "", cast: it.s || "",
      runtime: "", genre: isSeries ? "TV Series" : "Movie", mediaTypeKey,
      coverUrl: poster, imdbUrl: `https://www.imdb.com/title/${it.id}/`, summary: "", fullPath: ""
    });
  }
  return out;
}

class WatchDeckSettingTab extends PluginSettingTab {
  constructor(app, plugin) {
    super(app, plugin);
    this.plugin = plugin;
    this.openSections = new Set(["core"]);
  }

  createAccordion(containerEl, key, title) {
    const details = containerEl.createEl("details", { cls: "fs-accordion" });
    if (this.openSections.has(key)) details.setAttr("open", "");
    details.createEl("summary", { text: title });
    details.addEventListener("toggle", () => { if (details.open) this.openSections.add(key); else this.openSections.delete(key); });
    return details.createDiv({ cls: "fs-accordion-body" });
  }

  addFolderSetting(parentEl, { name, desc, placeholder, value, onSave, datalistId }) {
    return new Setting(parentEl).setName(name).setDesc(desc).addText(text => {
      text.setPlaceholder(placeholder).setValue(value || "").onChange(async val => onSave(val.trim()));
      text.inputEl.addClass("fs-wide-input");
      if (datalistId) text.inputEl.setAttr("list", datalistId);
    });
  }

  display() {
    const { containerEl } = this; containerEl.empty();
    new Setting(containerEl).setName("WatchDeck").setHeading();
    containerEl.createDiv({ cls: "fs-settings-hint", text: "Click any section below to expand. Folder fields suggest existing folders in your vault." });

    const datalistId = "fs-vault-folders-list";
    const datalist = containerEl.createEl("datalist", { attr: { id: datalistId } });
    collectFolderPaths(this.app.vault.getRoot())
      .sort((a, b) => a.localeCompare(b))
      .forEach(p => datalist.createEl("option", { attr: { value: p } }));

    // 1. CORE SETUP
    const coreBody = this.createAccordion(containerEl, "core", "📁 Core Setup");
    this.addFolderSetting(coreBody, {
      name: "Film & TV notes folder (.md)", desc: "Vault folder where new film and series notes are created.",
      placeholder: "Movies & TV", value: this.plugin.settings.filmsFolder, datalistId,
      onSave: async v => { this.plugin.settings.filmsFolder = v; await this.plugin.saveSettings(); }
    });

    new Setting(coreBody)
      .setName("Online search & remote posters")
      .setDesc("Allow IMDb/TVMaze/TMDB lookups and remote poster previews. Turn off for 100% offline mode.")
      .addToggle(t => t.setValue(this.plugin.settings.onlineSearchEnabled !== false).onChange(async v => {
        this.plugin.settings.onlineSearchEnabled = v; await this.plugin.saveSettings(); this.display();
      }));

    if (this.plugin.settings.onlineSearchEnabled !== false) {
      new Setting(coreBody)
        .setName("Save posters locally (Offline mode)")
        .setDesc("Download validated posters (max 3 MiB) into your vault instead of external URLs.")
        .addToggle(t => t.setValue(Boolean(this.plugin.settings.saveCoversLocally)).onChange(async v => {
          this.plugin.settings.saveCoversLocally = v; await this.plugin.saveSettings(); this.display();
        }));
      if (this.plugin.settings.saveCoversLocally) {
        this.addFolderSetting(coreBody, {
          name: "Local posters folder", desc: "Vault folder where downloaded posters are stored.",
          placeholder: "Attachments/Posters", value: this.plugin.settings.coversFolder, datalistId,
          onSave: async v => { this.plugin.settings.coversFolder = v; await this.plugin.saveSettings(); }
        });
      }
    }

    new Setting(coreBody).setName("Annual watch goal (titles)").setDesc("Set to 0 to hide the yearly progress bar.")
      .addText(t => t.setPlaceholder("50").setValue(String(this.plugin.settings.annualGoal ?? 50))
        .onChange(async v => { this.plugin.settings.annualGoal = Math.max(0, parseInt(v, 10) || 0); await this.plugin.saveSettings(); }));

    // 2. METADATA, TEMPLATES & GRAPH VIEW
    const metaBody = this.createAccordion(containerEl, "meta", "📝 Metadata, Templates & Graph View");
    new Setting(metaBody).setName("Metadata / YAML schema").addDropdown(d => d.addOption("sv", "Swedish (typ: film/serie, regissör, Sedd...)").addOption("en", "English (type: movie/series, director, Watched...)")
      .setValue(this.plugin.settings.metadataSchema || "en").onChange(async v => { this.plugin.settings.metadataSchema = v; await this.plugin.saveSettings(); }));

    new Setting(metaBody).setName("Filename template").setDesc("Tokens: {{title}}, {{year}}, {{director}}.")
      .addText(t => { t.setPlaceholder("{{title}} ({{year}})").setValue(this.plugin.settings.filenameTemplate || "{{title}} ({{year}})")
        .onChange(async v => { this.plugin.settings.filenameTemplate = v.trim() || "{{title}} ({{year}})"; await this.plugin.saveSettings(); }); t.inputEl.addClass("fs-wide-input"); });

    new Setting(metaBody).setName("Rating scale").addDropdown(d => d.addOption("5", "1 – 5 (half-steps)").addOption("10", "1 – 10 (half-steps)")
      .setValue(String(this.plugin.settings.ratingScale || 5)).onChange(async v => { this.plugin.settings.ratingScale = Number(v); await this.plugin.saveSettings(); }));

    const statusDefs = getAllDefs(BASE_STATUS_DEFS, this.plugin.settings.customStatuses);
    new Setting(metaBody).setName("Default status for new titles").addDropdown(d => {
      for (const s of statusDefs) d.addOption(s.key, s.en);
      d.setValue(this.plugin.settings.defaultStatus || "watchlist").onChange(async v => { this.plugin.settings.defaultStatus = v; await this.plugin.saveSettings(); });
    });

    new Setting(metaBody).setName("Custom watch statuses (Optional)").setDesc("Extra status labels (comma or line separated, e.g. Rewatching, Recommended).")
      .addTextArea(t => { t.setPlaceholder("Rewatching, Recommended").setValue(this.plugin.settings.customStatuses || "")
        .onChange(async v => { this.plugin.settings.customStatuses = v; await this.plugin.saveSettings(); }); t.inputEl.rows = 2; t.inputEl.addClass("fs-wide-input"); });

    const formatDefs = getAllDefs(BASE_FORMAT_DEFS, this.plugin.settings.customFormats);
    new Setting(metaBody).setName("Default format / service").addDropdown(d => {
      for (const f of formatDefs) d.addOption(f.key, f.en);
      d.setValue(this.plugin.settings.defaultFormat || "cinema").onChange(async v => { this.plugin.settings.defaultFormat = v; await this.plugin.saveSettings(); });
    });

    new Setting(metaBody).setName("Custom streaming services & formats").setDesc("Comma-separated services added to Format dropdown.")
      .addTextArea(t => { t.setPlaceholder("Netflix, Max, Disney+, Apple TV+, Prime Video, SVT Play, Plex").setValue(this.plugin.settings.customFormats || "")
        .onChange(async v => { this.plugin.settings.customFormats = v; await this.plugin.saveSettings(); }); t.inputEl.rows = 2; t.inputEl.addClass("fs-wide-input"); });

    new Setting(metaBody).setName("Custom note body template (Optional)")
      .setDesc("Leave blank for default. Tokens: {{title}}, {{year}}, {{director}}, {{cast}}, {{cover}}, {{summary}}, {{log_heading}}, {{quotes_heading}}.")
      .addTextArea(t => { t.setPlaceholder("# 🎬 {{title}} ({{year}})\n\n{{log_heading}}\n\n{{quotes_heading}}").setValue(this.plugin.settings.customNoteTemplate || "")
        .onChange(async v => { this.plugin.settings.customNoteTemplate = v; await this.plugin.saveSettings(); }); t.inputEl.rows = 4; t.inputEl.addClass("fs-wide-input"); });

    new Setting(metaBody).setName("Custom property names (Optional JSON)")
      .setDesc('Remap YAML keys for new notes, e.g. {"rating":"my_score","status":"watch_status"}.')
      .addTextArea(t => { t.setPlaceholder('{"rating":"my_score"}').setValue(this.plugin.settings.propertyMapJson || "")
        .onChange(async v => { this.plugin.settings.propertyMapJson = v.trim(); await this.plugin.saveSettings(); }); t.inputEl.rows = 2; t.inputEl.addClass("fs-wide-input"); });

    new Setting(metaBody).setName("Link Director in Graph View ([[Director]])").addToggle(t => t.setValue(Boolean(this.plugin.settings.linkDirector))
      .onChange(async v => { this.plugin.settings.linkDirector = v; await this.plugin.saveSettings(); }));
    new Setting(metaBody).setName("Link Genre in Graph View ([[Genre]])").addToggle(t => t.setValue(Boolean(this.plugin.settings.linkGenre))
      .onChange(async v => { this.plugin.settings.linkGenre = v; await this.plugin.saveSettings(); }));

    // 3. DAILY NOTES
    const dailyBody = this.createAccordion(containerEl, "daily", "📅 Daily Notes & Watch Log");
    new Setting(dailyBody).setName("Mirror watched films & logs to Daily Note").addToggle(t => t.setValue(Boolean(this.plugin.settings.mirrorToDailyNote))
      .onChange(async v => { this.plugin.settings.mirrorToDailyNote = v; await this.plugin.saveSettings(); this.display(); }));
    if (this.plugin.settings.mirrorToDailyNote) {
      this.addFolderSetting(dailyBody, {
        name: "Daily Notes root folder", desc: "Nested year/month folders are matched automatically.",
        placeholder: "Daily Notes", value: this.plugin.settings.dailyNotesFolder, datalistId,
        onSave: async v => { this.plugin.settings.dailyNotesFolder = v; await this.plugin.saveSettings(); }
      });
      new Setting(dailyBody).setName("Daily Note date format").addText(t => t.setPlaceholder("YYYY-MM-DD").setValue(this.plugin.settings.dailyNoteFormat || "YYYY-MM-DD")
        .onChange(async v => { this.plugin.settings.dailyNoteFormat = v.trim() || "YYYY-MM-DD"; await this.plugin.saveSettings(); }));
      new Setting(dailyBody).setName("Save to Daily Note Properties (YAML)").addToggle(t => t.setValue(this.plugin.settings.dailyNoteMirrorProperties !== false)
        .onChange(async v => { this.plugin.settings.dailyNoteMirrorProperties = v; await this.plugin.saveSettings(); this.display(); }));
      if (this.plugin.settings.dailyNoteMirrorProperties !== false) {
        new Setting(dailyBody).setName("Films property name").addText(t => t.setPlaceholder("movies").setValue(this.plugin.settings.dailyNoteFilmsProp ?? "movies")
          .onChange(async v => { this.plugin.settings.dailyNoteFilmsProp = v.trim(); await this.plugin.saveSettings(); }));
      }
      new Setting(dailyBody).setName("Also append log line in note body").addToggle(t => t.setValue(this.plugin.settings.dailyNoteMirrorBody !== false)
        .onChange(async v => { this.plugin.settings.dailyNoteMirrorBody = v; await this.plugin.saveSettings(); this.display(); }));
      if (this.plugin.settings.dailyNoteMirrorBody !== false) {
        new Setting(dailyBody).setName("Daily Note heading (Optional)").addText(t => t.setPlaceholder("## 🎬 Movies & TV").setValue(this.plugin.settings.dailyNoteHeading || "")
          .onChange(async v => { this.plugin.settings.dailyNoteHeading = v.trim(); await this.plugin.saveSettings(); }));
      }
    }

    // 4. LOCAL ARCHIVE, API & IMPORT
    const advBody = this.createAccordion(containerEl, "advanced", "🗄️ Local Archive, API & Import");
    new Setting(advBody).setName("External video archive path (Desktop)").setDesc("Local folder scanned recursively for MKV, MP4, AVI, and MOV.")
      .addText(t => { t.setPlaceholder("E:\\Media\\Movies").setValue(this.plugin.settings.externalMediaPath || "")
        .onChange(async v => { this.plugin.settings.externalMediaPath = v.trim(); await this.plugin.saveSettings(); }); t.inputEl.addClass("fs-wide-input"); });
    new Setting(advBody).setName("TMDB API Key (Optional)").setDesc("Leave blank for free IMDb/iTunes/TVMaze search.")
      .addText(t => { t.setPlaceholder("Optional TMDB v3 API key...").setValue(this.plugin.settings.tmdbApiKey || "")
        .onChange(async v => { this.plugin.settings.tmdbApiKey = v.trim(); await this.plugin.saveSettings(); }); t.inputEl.addClass("fs-wide-input"); });
    new Setting(advBody).setName("Import Letterboxd / IMDb CSV").setDesc("Existing notes are never overwritten.")
      .addButton(btn => btn.setButtonText("📥 Choose CSV & Import").setCta().onClick(() => {
        const inp = createEl("input", { attr: { type: "file", accept: ".csv,text/csv" } });
        inp.onchange = async e => { const f = e.target.files?.[0]; if (f) await this.plugin.importFromCsv(await f.text()); };
        inp.click();
      }));
  }
}

class WatchDeckView extends ItemView {
  constructor(leaf, plugin) {
    super(leaf);
    this.plugin = plugin;
    this.activeTab = "library";
    this.findMode = "online";
    this.selectedStatusKey = "all";
    this.selectedMediaType = "all";
    this.selectedFormatKey = "all";
    this.selectedGenre = "All genres";
    this.sortBy = "recent";
    this.searchQuery = "";
    this.compactMode = false;
    this.selectedFilmPath = null;
    this.pendingItem = null;
    this.onlineQuery = "";
    this.onlineTypeFilter = "all";
    this.onlineResults = [];
    this.onlineLoading = false;
    this.onlineStatusMsg = "";
    this.localQuery = "";
    this.localCache = [];
    this.editingSummaryPath = null;
    this.previewEnrichStatus = "";
    this.bulkEnriching = false;
    this.recsData = null;
    this.recsLoading = false;
    this.recsRefreshing = false;
    this.recsRefreshMode = "";
    this.recsSubTab = "picks";
    this.recsStreamFilter = "main";
    this.recsTypeFilter = "all";
    this.selectedRecId = null;
    this.sessionLoggedRecs = new Map();
  }

  getViewType() { return VIEW_TYPE_WATCHDECK; }
  getDisplayText() { return "WatchDeck"; }
  getIcon() { return "film"; }


  _initDeckMobileFix() {
    if (this._deckMobileInit || !this.contentEl) return;
    this._deckMobileInit = true;
    this.contentEl.addClass("deck-mobile-content");
    if (typeof Platform === "undefined" || !Platform.isMobileApp) return;

    const applyBox = () => {
      const root = this.contentEl?.querySelector(".fs-root");
      if (!root) return;
      const ae = document.activeElement;
      const editing = ae && (ae.tagName === "INPUT" || ae.tagName === "TEXTAREA") && this.contentEl.contains(ae);
      if (editing) {
        const rect = this.contentEl.getBoundingClientRect();
        const padTop = parseFloat(window.getComputedStyle(this.contentEl).paddingTop) || 0;
        const top = Math.max(0, Math.floor(rect.top + padTop));
        const vv = window.visualViewport;
        const vh = vv ? (vv.height + vv.offsetTop) : window.innerHeight;
        const avail = Math.max(200, Math.floor(vh - top));
        root.addClass("deck-kb-open");
        root.style.top = top + "px";
        root.style.height = avail + "px";
      } else {
        root.removeClass("deck-kb-open");
        root.style.top = "";
        root.style.height = "";
      }
    };

    this.contentEl.addEventListener("focusin", (ev) => {
      const el = ev.target;
      if (!el || (el.tagName !== "INPUT" && el.tagName !== "TEXTAREA")) return;
      applyBox();
      setTimeout(() => {
        applyBox();
        try { el.scrollIntoView({ block: "center", behavior: "smooth" }); } catch (e) {}
      }, 260);
    });

    this.contentEl.addEventListener("focusout", () => {
      setTimeout(applyBox, 180);
    });

    this.contentEl.addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter") return;
      const el = ev.target;
      if (!el || !el.classList?.contains("fs-search")) return;
      if (this.activeTab === "library" || this.findMode === "local") {
        ev.preventDefault();
        el.blur();
        this.render();
      }
    });

    this.contentEl.addEventListener("change", (ev) => {
      const el = ev.target;
      if (!el || !el.classList?.contains("fs-search")) return;
      if (this.activeTab === "library" || this.findMode === "local") this.render();
    });

    if (window.visualViewport) {
      window.visualViewport.addEventListener("resize", applyBox);
      this.register(() => window.visualViewport?.removeEventListener("resize", applyBox));
    }
  }

  async onOpen() {
    this._initDeckMobileFix();
    this.render();
    this._renderTimer = null;
    this.registerEvent(this.app.metadataCache.on("changed", () => {
      if (this.activeTab !== "library") return;
      if (this._renderTimer) window.clearTimeout(this._renderTimer);
      this._renderTimer = window.setTimeout(() => {
        this._renderTimer = null;
        if (this.containerEl && this.containerEl.isConnected && this.activeTab === "library" && !this.contentEl?.contains(document.activeElement)) this.render();
      }, 300);
    }));
  }

  getStatusDefs() { return getAllDefs(BASE_STATUS_DEFS, this.plugin.settings.customStatuses); }
  getFormatDefs() { return getAllDefs(BASE_FORMAT_DEFS, this.plugin.settings.customFormats); }

  getFilms() {
    const statusDefs = this.getStatusDefs();
    const formatDefs = this.getFormatDefs();
    const pm = parsePropertyMap(this.plugin.settings.propertyMapJson);
    const filmsFolder = (this.plugin.settings.filmsFolder || "").replace(/^\/+|\/+$/g, "");
    const baseFolder = filmsFolder ? this.app.vault.getAbstractFileByPath(filmsFolder) : this.app.vault.getRoot();
    const films = [];
    for (const file of collectMarkdownInFolder(baseFolder)) {
      const pLow = file.path.toLowerCase();
      if (pLow.includes("_mallar/") || pLow.includes("mallar/") || pLow.includes("templates/") || file.basename.toLowerCase().includes("filmmall")) continue;
      const fm = this.app.metadataCache.getFileCache(file)?.frontmatter || {};
      const rawTitle = fm[pm.title] ?? fm.titel ?? fm.title ?? file.basename;
      if (String(rawTitle).includes("{{")) continue;
      const rawTyp = String(fm[pm.type] ?? fm.typ ?? fm.type ?? "").toLowerCase();
      const inFolder = filmsFolder && file.path.startsWith(filmsFolder + "/") && !file.basename.toLowerCase().includes("översikt");
      if (["film", "serie", "tv-serie", "movie", "series"].includes(rawTyp) || inFolder) {
        const rawStatus = fm[pm.status] ?? fm.status ?? "Att se";
        const rawFormat = fm[pm.format] ?? fm.format ?? "Lokal fil";
        const rawGenre = fm[pm.genre] ?? (Array.isArray(fm.genre) ? fm.genre[0] : (fm.genre || fm.kategori)) ?? "Uncategorized";
        films.push({
          file, path: file.path,
          titel: stripWikilink(rawTitle),
          regissor: stripWikilink(fm[pm.director] ?? fm.regissör ?? fm.director ?? fm.skapare ?? ""),
          cast: String(fm[pm.cast] ?? fm.skådespelare ?? fm.cast ?? ""),
          imdb: String(fm.imdb || ""),
          mediaTypeKey: normalizeDefKey(rawTyp || "film", MEDIA_TYPE_DEFS, "movie"),
          ar: fm[pm.year] ?? fm.år ?? fm.year ?? "",
          langd: Number(fm[pm.runtime] ?? fm.längd_min ?? fm.runtime ?? 0) || "",
          genre: stripWikilink(rawGenre || "Uncategorized"),
          formatKey: normalizeDefKey(rawFormat, formatDefs, "local"),
          formatRaw: String(rawFormat),
          statusKey: normalizeDefKey(rawStatus, statusDefs, "watchlist"),
          betyg: fm[pm.rating] ?? fm.betyg ?? fm.rating ?? "",
          sett_datum: String(fm[pm.watched_date] ?? fm.sett_datum ?? fm.watched_date ?? ""),
          omvisningar: Number(fm[pm.rewatches] ?? fm.omvisningar ?? fm.rewatches ?? 0),
          progress: String(fm[pm.progress] ?? fm.progress ?? ""),
          omslag: fm[pm.cover] ?? fm.omslag ?? fm.cover ?? fm.poster ?? "",
          extern_fil: String(fm[pm.external_file] ?? fm.extern_fil ?? fm.external_file ?? "").replace(/^["']+|["']+$/g, ""),
          rt_critics: fm[pm.rt_critics] ?? fm.rt_critics ?? "",
          rt_audience: fm[pm.rt_audience] ?? fm.rt_audience ?? "",
          rt_url: String(fm[pm.rt_url] ?? fm.rt_url ?? ""),
          summary: String(fm[pm.summary] ?? fm.summary ?? ""),
          seasons: fm[pm.seasons] ?? fm.seasons ?? "",
          episodes: fm[pm.episodes] ?? fm.episodes ?? "",
          series_status: String(fm[pm.series_status] ?? fm.series_status ?? "")
        });
      }
    }
    return films;
  }

  resolveCoverUrl(omslagVal) {
    if (!omslagVal) return null;
    if (String(omslagVal).startsWith("http")) return this.plugin.settings.onlineSearchEnabled === false ? null : omslagVal;
    const target = this.app.metadataCache.getFirstLinkpathDest(String(omslagVal).replace(/[\[\]"]/g, "").trim(), "");
    return target ? this.app.vault.getResourcePath(target) : null;
  }

  async searchOnlineFilms() {
    if (this.plugin.settings.onlineSearchEnabled === false) { new Notice("Online search is disabled in WatchDeck settings."); return; }
    const q = this.onlineQuery.trim(); if (!q) return;
    this.onlineLoading = true; this.onlineStatusMsg = ""; this.render();
    const existing = new Set(this.getFilms().map(f => f.titel.toLowerCase()));
    let results = []; const errors = [];
    try {
      const tmdbKey = (this.plugin.settings.tmdbApiKey || "").trim();
      if (tmdbKey) {
        const ep = this.onlineTypeFilter === "movie" ? "movie" : this.onlineTypeFilter === "series" ? "tv" : "multi";
        const resp = await requestUrl({ url: `https://api.themoviedb.org/3/search/${ep}?api_key=${encodeURIComponent(tmdbKey)}&query=${encodeURIComponent(q)}` });
        for (const it of (safeParseJson(resp)?.results || [])) {
          const mt = ep === "multi" ? it.media_type : ep;
          if (mt !== "movie" && mt !== "tv") continue;
          const title = it.title || it.name || "Untitled";
          results.push({
            title, year: (it.release_date || it.first_air_date || "").slice(0, 4), director: "", cast: "", runtime: "",
            genre: mt === "tv" ? "TV Series" : "Movie", mediaTypeKey: mt === "tv" ? "series" : "movie",
            coverUrl: it.poster_path ? `https://image.tmdb.org/t/p/w500${it.poster_path}` : "",
            imdbUrl: "", summary: it.overview || "", fullPath: "", exists: existing.has(title.toLowerCase())
          });
        }
      } else {
        try { results = (await queryImdbSuggestions(q, this.onlineTypeFilter)).map(it => ({ ...it, exists: existing.has(it.title.toLowerCase()) })); }
        catch (err) { errors.push("IMDb: " + err.message); }
        if (results.length === 0) {
          if (this.onlineTypeFilter !== "series") {
            try {
              const resp = await requestUrl({ url: `https://itunes.apple.com/search?term=${encodeURIComponent(q)}&country=US&media=movie&entity=movie&limit=16` });
              for (const m of (safeParseJson(resp)?.results || [])) {
                const title = m.trackName || "Untitled";
                results.push({
                  title, year: (m.releaseDate || "").slice(0, 4), director: m.artistName || "", cast: "",
                  runtime: m.trackTimeMillis ? Math.round(m.trackTimeMillis / 60000) : "", genre: m.primaryGenreName || "Movie",
                  mediaTypeKey: "movie", coverUrl: m.artworkUrl100 ? m.artworkUrl100.replace(/100x100bb/i, "600x600bb") : "",
                  imdbUrl: "", summary: m.longDescription || m.shortDescription || "", fullPath: "", exists: existing.has(title.toLowerCase())
                });
              }
            } catch (err) { errors.push("iTunes: " + err.message); }
          }
          if (this.onlineTypeFilter !== "movie") {
            try {
              const resp = await requestUrl({ url: `https://api.tvmaze.com/search/shows?q=${encodeURIComponent(q)}` });
              for (const e of (safeParseJson(resp) || []).slice(0, 14)) {
                const s = e.show; if (!s) continue;
                const title = s.name || "Untitled";
                results.push({
                  title, year: (s.premiered || "").slice(0, 4), director: s.network?.name || s.webChannel?.name || "", cast: "",
                  runtime: s.averageRuntime || s.runtime || "", genre: Array.isArray(s.genres) && s.genres.length ? s.genres[0] : "TV Series",
                  mediaTypeKey: "series", coverUrl: s.image?.original || s.image?.medium || "",
                  imdbUrl: s.externals?.imdb ? `https://www.imdb.com/title/${s.externals.imdb}/` : "",
                  summary: String(s.summary || "").replace(/<[^>]+>/g, "").trim(), fullPath: "", exists: existing.has(title.toLowerCase())
                });
              }
            } catch (err) { errors.push("TVMaze: " + err.message); }
          }
        }
      }
      this.onlineResults = results;
      if (!results.length) this.onlineStatusMsg = errors.length ? `No results (${errors.join(" | ")})` : `No titles found for "${q}".`;
    } catch (e) { this.onlineStatusMsg = "Search error: " + e.message; this.onlineResults = []; }
    finally { this.onlineLoading = false; this.render(); }
  }

  async scanLocalArchive() {
    if (!Platform.isDesktopApp) { this.localCache = []; return; }
    const existing = new Set(this.getFilms().map(f => f.titel.toLowerCase()));
    const list = [];
    try {
      const fs = getDesktopNode("fs"); const path = getDesktopNode("path");
      const baseDir = (this.plugin.settings.externalMediaPath || "").trim();
      if (!baseDir || !fs.existsSync(baseDir)) { this.localCache = []; return; }
      let scannedDirs = 0; const stack = [baseDir];
      while (stack.length > 0) {
            if (++scannedDirs % 40 === 0) await new Promise(r => setTimeout(r, 0));
        const curr = stack.pop();
        if (path.basename(curr).startsWith("_")) continue;
        let items = []; try { items = fs.readdirSync(curr, { withFileTypes: true }); } catch (e) { continue; }
        for (const it of items) {
              if (it.isSymbolicLink && it.isSymbolicLink()) continue;
          const full = path.join(curr, it.name);
          if (it.isDirectory()) { stack.push(full); continue; }
          const m = it.name.match(/\.(mkv|mp4|avi|mov|m4v|wmv)$/i); if (!m) continue;
          const stem = path.parse(it.name).name;
          const ym = stem.match(/\b(19\d{2}|20\d{2})\b/);
          const cleanTitle = stem.replace(/[\.\_]+/g, " ").replace(/\b(1080p|2160p|720p|4k|uhd|bluray|webrip|web-dl|x264|x265|hevc|remux|hdr).*$/i, "").replace(/[\(\[]?(19\d{2}|20\d{2})[\)\]]?/, "").replace(/\s+/g, " ").trim() || stem;
          const isSeries = /S\d{1,2}E\d{1,2}/i.test(stem);
          list.push({ title: cleanTitle, year: ym ? ym[1] : "", director: "", cast: "", runtime: "", genre: isSeries ? "TV Series" : "Movie", mediaTypeKey: isSeries ? "series" : "movie", coverUrl: "", imdbUrl: "", ext: m[1].toUpperCase(), fullPath: full, exists: existing.has(cleanTitle.toLowerCase()) });
        }
      }
    } catch (e) {}
    this.localCache = list.sort((a, b) => a.title.localeCompare(b.title));
  }

  async safeRefreshPoster(film, silent = false) {
    if (this.plugin.settings.onlineSearchEnabled === false) { if (!silent) new Notice("Online search is disabled in WatchDeck settings."); return []; }
    const schema = this.plugin.settings.metadataSchema || "en";
    const pm = parsePropertyMap(this.plugin.settings.propertyMapJson);
    try {
      if (!silent) new Notice(`Refreshing metadata & Rotten Tomatoes for ${film.titel}...`);
      let hit = null;
      if (!film.omslag || !film.imdb || !film.cast || !film.ar) {
        try { hit = (await queryImdbSuggestions(film.titel, film.mediaTypeKey))[0] || null; } catch (e) {}
        if (!hit && film.mediaTypeKey === "series") {
          const s = safeParseJson(await requestUrl({ url: `https://api.tvmaze.com/search/shows?q=${encodeURIComponent(film.titel)}` }))?.[0]?.show;
          if (s) hit = { coverUrl: s.image?.original || s.image?.medium || "", year: (s.premiered || "").slice(0, 4), director: s.network?.name || s.webChannel?.name || "", runtime: s.averageRuntime || s.runtime || "", imdbUrl: s.externals?.imdb ? `https://www.imdb.com/title/${s.externals.imdb}/` : "" };
        } else if (!hit) {
          const m = safeParseJson(await requestUrl({ url: `https://itunes.apple.com/search?term=${encodeURIComponent(film.titel)}&country=US&media=movie&entity=movie&limit=1` }))?.results?.[0];
          if (m) hit = { coverUrl: m.artworkUrl100 ? m.artworkUrl100.replace(/100x100bb/i, "600x600bb") : "", year: (m.releaseDate || "").slice(0, 4), director: m.artistName || "", runtime: m.trackTimeMillis ? Math.round(m.trackTimeMillis / 60000) : "" };
        }
      }

      const enriched = await enrichMediaItem({
        title: film.titel, year: film.ar || hit?.year || "", mediaTypeKey: film.mediaTypeKey,
        imdbUrl: film.imdb || hit?.imdbUrl || "", cast: film.cast || hit?.cast || ""
      });

      let coverVal = "";
      if (!film.omslag && hit?.coverUrl) {
        coverVal = this.plugin.settings.saveCoversLocally
          ? await downloadCoverSafely(this.app, this.plugin.settings, hit.coverUrl, film.file.basename, "Attachments/Posters")
          : hit.coverUrl;
      }

      const updatedFields = [];
      await this.app.fileManager.processFrontMatter(film.file, (fm) => {
        const useSv = schema === "sv" || "typ" in fm || "omslag" in fm;
        const cK = pKey(pm, "cover", useSv ? "omslag" : "cover");
        const yK = pKey(pm, "year", useSv ? "år" : "year");
        const dK = pKey(pm, "director", useSv ? "regissör" : "director");
        const caK = pKey(pm, "cast", useSv ? "skådespelare" : "cast");
        const rK = pKey(pm, "runtime", useSv ? "längd_min" : "runtime");
        const gK = pKey(pm, "genre", "genre");
        const rtcK = pKey(pm, "rt_critics", "rt_critics");
        const rtaK = pKey(pm, "rt_audience", "rt_audience");
        const rtuK = pKey(pm, "rt_url", "rt_url");
        const sumK = pKey(pm, "summary", "summary");
        const seaK = pKey(pm, "seasons", "seasons");
        const epK = pKey(pm, "episodes", "episodes");
        const ssK = pKey(pm, "series_status", "series_status");

        if (coverVal && !fm[cK]) { fm[cK] = coverVal; updatedFields.push("poster"); }
        if (hit?.year && !fm[yK] && !fm.år && !fm.year) { fm[yK] = Number(hit.year); updatedFields.push("year"); }
        const dirVal = enriched.director || hit?.director || "";
        if (dirVal && !fm[dK] && !fm.regissör && !fm.director) { fm[dK] = formatGraphValue(dirVal, this.plugin.settings.linkDirector); updatedFields.push("director"); }
        if (hit?.cast && !fm[caK] && !fm.skådespelare && !fm.cast) { fm[caK] = hit.cast; updatedFields.push("cast"); }
        const runVal = enriched.runtime || hit?.runtime || "";
        if (runVal && !fm[rK] && !fm.längd_min && !fm.runtime) { fm[rK] = Number(runVal); updatedFields.push("runtime"); }
        if (enriched.genre && isGenericGenre(fm[gK] ?? fm.genre)) { fm[gK] = formatGraphValue(enriched.genre, this.plugin.settings.linkGenre); updatedFields.push("genre"); }
        const imdbVal = hit?.imdbUrl || enriched.imdbUrl || "";
        if (imdbVal && !fm.imdb) { fm.imdb = imdbVal; updatedFields.push("imdb"); }
        if (enriched.rtCritics !== "" && (fm[rtcK] === undefined || fm[rtcK] === null || fm[rtcK] === "")) { fm[rtcK] = Number(enriched.rtCritics); updatedFields.push("rt_critics"); }
        if (enriched.rtAudience !== "" && (fm[rtaK] === undefined || fm[rtaK] === null || fm[rtaK] === "")) { fm[rtaK] = Number(enriched.rtAudience); updatedFields.push("rt_audience"); }
        if (enriched.rtUrl && !fm[rtuK]) { fm[rtuK] = enriched.rtUrl; updatedFields.push("rt_url"); }
        if (enriched.summary && !fm[sumK]) { fm[sumK] = enriched.summary; updatedFields.push("summary"); }
        if (film.mediaTypeKey === "series") {
          if (enriched.seasons !== "" && !fm[seaK]) { fm[seaK] = Number(enriched.seasons); updatedFields.push("seasons"); }
          if (enriched.episodes !== "" && !fm[epK]) { fm[epK] = Number(enriched.episodes); updatedFields.push("episodes"); }
          if (enriched.seriesStatus && !fm[ssK]) { fm[ssK] = enriched.seriesStatus; updatedFields.push("series_status"); }
        }
      });

      if (!silent) {
        new Notice(updatedFields.length > 0
          ? `Updated: ${updatedFields.join(", ")} (personal fields preserved).`
          : "All metadata fields are already filled (nothing overwritten).");
        setTimeout(() => this.render(), 250);
      }
      return updatedFields;
    } catch (e) { if (!silent) new Notice("Could not refresh metadata: " + e.message); return []; }
  }

  async enrichAllMissing() {
    if (this.plugin.settings.onlineSearchEnabled === false) { new Notice("Online search is disabled in WatchDeck settings."); return; }
    if (this.bulkEnriching) { new Notice("Refresh already in progress..."); return; }
    const films = this.getFilms();
    const targets = films.filter(f =>
      f.rt_critics === "" || f.rt_critics === null || !f.summary ||
      (f.mediaTypeKey === "series" && (!f.seasons || !f.episodes))
    );
    if (!targets.length) { new Notice("All titles already have RT, overview, and episode metadata."); return; }
    this.bulkEnriching = true;
    this.render();
    let updated = 0;
    new Notice(`Refreshing metadata for ${targets.length} title(s)...`);
    try {
      for (const film of targets) {
        const fields = await this.safeRefreshPoster(film, true);
        if (fields.length > 0) updated++;
      }
      new Notice(`WatchDeck refresh complete: updated ${updated} of ${targets.length} title(s).`);
    } finally {
      this.bulkEnriching = false;
      setTimeout(() => this.render(), 250);
    }
  }

  openExternally(target) {
    if (String(target).startsWith("http")) { window.open(target, "_blank"); return; }
    if (!Platform.isDesktopApp) { new Notice("Local files can only be played on Desktop."); return; }
    try { const el = getDesktopNode("electron"); if (el?.shell?.openPath) { el.shell.openPath(target); } else { new Notice("Opening local files is only supported on desktop."); } } catch (e) { new Notice("Could not open file: " + e.message); }
  }

  render() {
    const container = this.containerEl.children[1]; container.empty();
    const root = container.createDiv({ cls: "fs-root" });
    const topbar = root.createDiv({ cls: "fs-topbar" });
    topbar.createDiv({ cls: "fs-brand", text: "🎬 WatchDeck" });
    const tabs = topbar.createDiv({ cls: "fs-tabs" });
    tabs.createEl("button", { cls: "fs-tab" + (this.activeTab === "library" ? " active" : ""), text: "Library" }).onclick = () => { this.activeTab = "library"; this.pendingItem = null; this.render(); };
    tabs.createEl("button", { cls: "fs-tab" + (this.activeTab === "recommended" ? " active" : ""), text: "Recommended" }).onclick = async () => {
      this.activeTab = "recommended";
      this.pendingItem = null;
      await this.loadRecommendations(false);
      this.render();
    };
    tabs.createEl("button", { cls: "fs-tab" + (this.activeTab === "find" ? " active" : ""), text: "Find Title" }).onclick = async () => {
      this.activeTab = "find";
      if (this.findMode === "local" && this.localCache.length === 0) await this.scanLocalArchive();
      this.render();
    };
    const workspace = root.createDiv({ cls: "fs-workspace" });
    const main = workspace.createDiv({ cls: "fs-main" });
    if (this.activeTab === "library") this.renderLibrary(main, workspace);
    else if (this.activeTab === "recommended") this.renderRecommended(main, workspace);
    else this.renderFindFilm(main);
  }

  renderLibrary(main, workspace) {
    const statusDefs = this.getStatusDefs();
    const formatDefs = this.getFormatDefs();
    const ratingScale = Number(this.plugin.settings.ratingScale || 5);
    const allFilms = this.getFilms();

    const headerRow = main.createDiv({ cls: "fs-header-row" });
    headerRow.createEl("h2", { text: "Library" });
    const headerBtns = headerRow.createDiv({ cls: "fs-side-actions" });
    if (this.plugin.settings.onlineSearchEnabled !== false) {
      const refBtn = headerBtns.createEl("button", { cls: "fs-btn", text: this.bulkEnriching ? "Refreshing..." : "🔄 Refresh missing", attr: { title: "Fetch missing Rotten Tomatoes scores, overview, and season/episode info" } });
      refBtn.disabled = Boolean(this.bulkEnriching);
      refBtn.onclick = () => this.enrichAllMissing();
    }
    headerBtns.createEl("button", { cls: "fs-btn fs-btn-accent", text: "+ Add film / series" }).onclick = () => { this.activeTab = "find"; this.render(); };

    const goalTarget = Number(this.plugin.settings.annualGoal ?? 50);
    if (goalTarget > 0) {
      const yr = String(new Date().getFullYear());
      const countYr = allFilms.filter(f => f.statusKey === "watched" && f.sett_datum.startsWith(yr)).length;
      const totalMins = allFilms.filter(f => f.statusKey === "watched").reduce((a, f) => a + (Number(f.langd) || 0), 0);
      const pct = Math.min(100, Math.round((countYr / goalTarget) * 100));
      const gc = main.createDiv({ cls: "fs-goal-card" });
      const top = gc.createDiv({ cls: "fs-goal-top" });
      top.createEl("strong", { text: `🎯 ${yr} Watch Goal: ${countYr} / ${goalTarget} watched (${pct}%)` });
      if (totalMins > 0) top.createDiv({ cls: "fs-goal-stats", text: `⏱️ ${Math.floor(totalMins / 60)}h ${totalMins % 60}m watched` });
      gc.createDiv({ cls: "fs-goal-track" }).createDiv({ cls: "fs-goal-fill" }).style.width = `${pct}%`;
    }

    const controls = main.createDiv({ cls: "fs-controls-row" });
    const inp = controls.createEl("input", { cls: "fs-search", attr: { type: "text", placeholder: "Search library by title, director, cast, or year...", value: this.searchQuery } });
    inp.oninput = (e) => { this.searchQuery = e.target.value; if (typeof Platform !== "undefined" && Platform.isMobileApp) return; this.render(); const el = this.containerEl.querySelector(".fs-search"); if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); } };

    const sortSel = controls.createEl("select", { cls: "fs-select" });
    [
      { label: "Sort: Recently changed", val: "recent" },
      { label: "Sort: Title A–Z", val: "title" },
      { label: "Sort: Year (newest)", val: "year" },
      { label: "Sort: Highest rated", val: "rating" },
      { label: "Sort: RT Critics (highest)", val: "rt_critics" },
      { label: "Sort: RT Audience (highest)", val: "rt_audience" }
    ].forEach(o => { const opt = sortSel.createEl("option", { text: o.label, value: o.val }); if (o.val === this.sortBy) opt.selected = true; });
    sortSel.onchange = (e) => { this.sortBy = e.target.value; this.render(); };

    controls.createEl("button", { cls: "fs-btn", text: this.compactMode ? "🔲 Poster grid" : "☰ Compact list" }).onclick = () => { this.compactMode = !this.compactMode; this.render(); };

    const pills = main.createDiv({ cls: "fs-pills" });
    pills.createDiv({ cls: "fs-pill" + (this.selectedStatusKey === "all" ? " active" : ""), text: `All ${allFilms.length}` }).onclick = () => { this.selectedStatusKey = "all"; this.render(); };
    for (const def of statusDefs) {
      const count = allFilms.filter(f => f.statusKey === def.key).length;
      pills.createDiv({ cls: "fs-pill" + (this.selectedStatusKey === def.key ? " active" : ""), text: `${def.en} ${count}` }).onclick = () => { this.selectedStatusKey = def.key; this.render(); };
    }

    const filterRow = main.createDiv({ cls: "fs-controls-row" });
    const typeSel = filterRow.createEl("select", { cls: "fs-select" });
    [{ l: "Movies & TV Series", v: "all" }, { l: "Movies only", v: "movie" }, { l: "TV Series only", v: "series" }].forEach(o => { const opt = typeSel.createEl("option", { text: o.l, value: o.v }); if (o.v === this.selectedMediaType) opt.selected = true; });
    typeSel.onchange = (e) => { this.selectedMediaType = e.target.value; this.render(); };

    const fmtSel = filterRow.createEl("select", { cls: "fs-select" });
    fmtSel.createEl("option", { text: "All formats & services", value: "all" });
    for (const def of formatDefs) { const o = fmtSel.createEl("option", { text: def.en, value: def.key }); if (def.key === this.selectedFormatKey) o.selected = true; }
    fmtSel.onchange = (e) => { this.selectedFormatKey = e.target.value; this.render(); };

    const genres = ["All genres", ...new Set(allFilms.map(f => f.genre).filter(Boolean))];
    const gSel = filterRow.createEl("select", { cls: "fs-select" });
    for (const g of genres) { const o = gSel.createEl("option", { text: g, value: g }); if (g === this.selectedGenre) o.selected = true; }
    gSel.onchange = (e) => { this.selectedGenre = e.target.value; this.render(); };

    const filtered = allFilms.filter(f => {
      if (this.selectedStatusKey !== "all" && f.statusKey !== this.selectedStatusKey) return false;
      if (this.selectedMediaType !== "all" && f.mediaTypeKey !== this.selectedMediaType) return false;
      if (this.selectedFormatKey !== "all" && f.formatKey !== this.selectedFormatKey) return false;
      if (this.selectedGenre !== "All genres" && f.genre !== this.selectedGenre) return false;
      if (this.searchQuery) {
        const q = this.searchQuery.toLowerCase();
        if (!f.titel.toLowerCase().includes(q) && !f.regissor.toLowerCase().includes(q) && !f.cast.toLowerCase().includes(q) && !String(f.ar).includes(q) && !f.summary.toLowerCase().includes(q) && !f.genre.toLowerCase().includes(q)) return false;
      }
      return true;
    });

    filtered.sort((a, b) => {
      if (this.sortBy === "title") return a.titel.localeCompare(b.titel);
      if (this.sortBy === "year") return (Number(b.ar) || 0) - (Number(a.ar) || 0);
      if (this.sortBy === "rating") return (Number(b.betyg) || -1) - (Number(a.betyg) || -1);
      if (this.sortBy === "rt_critics") return (b.rt_critics !== "" && b.rt_critics !== null ? Number(b.rt_critics) : -1) - (a.rt_critics !== "" && a.rt_critics !== null ? Number(a.rt_critics) : -1);
      if (this.sortBy === "rt_audience") return (b.rt_audience !== "" && b.rt_audience !== null ? Number(b.rt_audience) : -1) - (a.rt_audience !== "" && a.rt_audience !== null ? Number(a.rt_audience) : -1);
      return b.file.stat.mtime - a.file.stat.mtime;
    });

    if (!filtered.length) {
      main.createDiv({ cls: "fs-empty-msg", text: "No films or series in your library yet. Click '+ Add film / series'!" });
    } else if (!this.compactMode) {
      const grid = main.createDiv({ cls: "fs-grid" });
      for (const f of filtered) {
        const card = grid.createDiv({ cls: "fs-card" + (this.selectedFilmPath === f.path ? " selected" : "") });
        card.onclick = () => { this.selectedFilmPath = f.path; this.editingSummaryPath = null; this.render(); };
        const cov = card.createDiv({ cls: "fs-cover" });
        const url = this.resolveCoverUrl(f.omslag);
        if (url) cov.createEl("img", { attr: { src: url } }); else cov.createDiv({ cls: "fs-cover-placeholder", text: `🎬\n${f.titel}` });
        const topLabel = f.mediaTypeKey === "series" ? (formatSeriesShort(f.seasons, f.episodes) || "TV") : "FILM";
        cov.createDiv({ cls: "fs-badge-top", text: topLabel });
        if (f.betyg !== "" && f.betyg !== null) cov.createDiv({ cls: "fs-badge-rating", text: `★ ${f.betyg}/${ratingScale}` });
        if (f.rt_critics !== "" && f.rt_critics !== null) {
          cov.createDiv({ cls: "fs-badge-rt", text: `🍅 ${f.rt_critics}%`, attr: { title: `RT Critics ${f.rt_critics}%${f.rt_audience !== "" && f.rt_audience !== null ? ` · Audience ${f.rt_audience}%` : ""}` } });
        }
        card.createDiv({ cls: "fs-card-title", text: f.titel });
        card.createDiv({ cls: "fs-card-sub", text: [f.ar, f.regissor || f.cast].filter(Boolean).join(" • ") || f.genre });
        card.createDiv({ cls: "fs-card-meta" }).createSpan({ text: `${defKeyToUi(f.formatKey, formatDefs, f.formatRaw)} • ${defKeyToUi(f.statusKey, statusDefs)}` });
      }
    } else {
      const list = main.createDiv({ cls: "fs-compact-list" });
      for (const f of filtered) {
        const row = list.createDiv({ cls: "fs-compact-row" + (this.selectedFilmPath === f.path ? " selected" : "") });
        row.onclick = () => { this.selectedFilmPath = f.path; this.editingSummaryPath = null; this.render(); };
        const epTag = f.mediaTypeKey === "series" ? formatSeriesShort(f.seasons, f.episodes) : "";
        const rtTag = f.rt_critics !== "" && f.rt_critics !== null ? `🍅 ${f.rt_critics}%` : "";
        row.createDiv({ text: `${f.titel}${f.ar ? " (" + f.ar + ")" : ""} — ${epTag || defKeyToUi(f.mediaTypeKey, MEDIA_TYPE_DEFS)}` });
        row.createDiv({ text: [defKeyToUi(f.formatKey, formatDefs, f.formatRaw), defKeyToUi(f.statusKey, statusDefs), rtTag, f.betyg ? "★ " + f.betyg + "/" + ratingScale : "-"].filter(Boolean).join(" | ") });
      }
    }

    const sel = allFilms.find(f => f.path === this.selectedFilmPath);
    if (sel) this.renderSidebar(workspace, sel);
  }

  renderSidebar(workspace, film) {
    const schema = this.plugin.settings.metadataSchema || "en";
    const pm = parsePropertyMap(this.plugin.settings.propertyMapJson);
    const ratingScale = Number(this.plugin.settings.ratingScale || 5);
    const statusDefs = this.getStatusDefs();
    const formatDefs = this.getFormatDefs();
    const side = workspace.createDiv({ cls: "fs-sidebar" });

    side.createEl("button", { cls: "fs-btn", text: "✕ Close details" }).onclick = () => { this.selectedFilmPath = null; this.render(); };
    const top = side.createDiv({ cls: "fs-side-top" });
    const cov = top.createDiv({ cls: "fs-side-cover" });
    const url = this.resolveCoverUrl(film.omslag);
    if (url) cov.createEl("img", { attr: { src: url } }); else cov.createSpan({ text: "🎬" });

    const info = top.createDiv({ cls: "fs-side-info" });
    info.createEl("h3", { text: film.titel });
    info.createEl("p", { text: [film.ar, film.regissor, film.langd ? `${film.langd} min` : ""].filter(Boolean).join(" • ") || defKeyToUi(film.mediaTypeKey, MEDIA_TYPE_DEFS) });
    if (film.mediaTypeKey === "series") {
      const seriesLine = formatSeriesBadge(film.seasons, film.episodes, film.series_status);
      if (seriesLine) info.createEl("p", { cls: "fs-series-line", text: seriesLine });
    }
    if (film.cast) info.createEl("p", { cls: "fs-cast-line", text: film.cast });

    const acts = info.createDiv({ cls: "fs-side-actions" });
    acts.createEl("button", { cls: "fs-btn fs-btn-accent", text: "📄 Open note" }).onclick = () => this.app.workspace.getLeaf("tab").openFile(film.file);
    if (film.extern_fil && Platform.isDesktopApp) acts.createEl("button", { cls: "fs-btn fs-btn-accent", text: "▶️ Play file" }).onclick = () => this.openExternally(film.extern_fil);
    if (film.imdb) acts.createEl("button", { cls: "fs-btn", text: "⭐ IMDb" }).onclick = () => this.openExternally(film.imdb);
    if (film.rt_url) acts.createEl("button", { cls: "fs-btn", text: film.rt_critics !== "" && film.rt_critics !== null ? `🍅 ${film.rt_critics}%` : "🍅 RT", attr: { title: "Open on Rotten Tomatoes" } }).onclick = () => this.openExternally(film.rt_url);

    const sumWrap = side.createDiv({ cls: "fs-summary-box" });
    if (this.editingSummaryPath === film.path || !film.summary) {
      const sLbl = sumWrap.createEl("label", { text: "Overview" });
      const sArea = sumWrap.createEl("textarea", { cls: "fs-summary-input", attr: { placeholder: "Short description of what this movie or show is about..." } });
      sArea.value = film.summary || "";
      sArea.onchange = async (e) => {
        const val = e.target.value.trim();
        await this.app.fileManager.processFrontMatter(film.file, (fm) => { fm[pKey(pm, "summary", "summary")] = val; });
        this.editingSummaryPath = null;
      };
      if (film.summary) {
        const doneBtn = sumWrap.createEl("button", { cls: "fs-btn fs-summary-edit-btn", text: "Done" });
        doneBtn.onclick = () => { this.editingSummaryPath = null; this.render(); };
      }
    } else {
      const pEl = sumWrap.createEl("p", { cls: "fs-summary-text", text: film.summary });
      pEl.setAttr("title", "Click to edit overview");
      pEl.onclick = () => { this.editingSummaryPath = film.path; this.render(); };
    }

    const grid = side.createDiv({ cls: "fs-field-grid" });

    const stF = grid.createDiv({ cls: "fs-field" }); stF.createEl("label", { text: "Status" });
    const stS = stF.createEl("select");
    for (const d of statusDefs) { const o = stS.createEl("option", { text: d.en, value: d.key }); if (d.key === film.statusKey) o.selected = true; }
    stS.onchange = async (e) => {
      const next = e.target.value;
      await this.app.fileManager.processFrontMatter(film.file, (fm) => {
        const useSv = schema === "sv" || "typ" in fm;
        fm[pKey(pm, "status", "status")] = defKeyToYaml(next, useSv ? "sv" : "en", statusDefs);
        if (next === "watched" && !fm.sett_datum && !fm.watched_date) fm[pKey(pm, "watched_date", useSv ? "sett_datum" : "watched_date")] = new Date().toISOString().slice(0, 10);
      });
      if (next === "watched") await this.plugin.mirrorWatchToDailyNote(film, "");
    };

    const rtF = grid.createDiv({ cls: "fs-field" }); rtF.createEl("label", { text: `Rating (1–${ratingScale})` });
    rtF.createEl("input", { attr: { type: "number", step: "0.5", min: "1", max: String(ratingScale), value: film.betyg } }).onchange = async (e) => {
      await this.app.fileManager.processFrontMatter(film.file, (fm) => {
        const useSv = schema === "sv" || "betyg" in fm || "typ" in fm;
        fm[pKey(pm, "rating", useSv ? "betyg" : "rating")] = e.target.value === "" ? "" : Number(e.target.value);
      });
    };

    const fmtF = grid.createDiv({ cls: "fs-field" }); fmtF.createEl("label", { text: "Format / Service" });
    const fmS = fmtF.createEl("select"); let matched = false;
    for (const d of formatDefs) { const o = fmS.createEl("option", { text: d.en, value: d.key }); if (d.key === film.formatKey) { o.selected = true; matched = true; } }
    if (!matched && film.formatRaw) { const o = fmS.createEl("option", { text: film.formatRaw, value: film.formatKey }); o.selected = true; }
    fmS.onchange = async (e) => {
      await this.app.fileManager.processFrontMatter(film.file, (fm) => {
        const useSv = schema === "sv" || "typ" in fm;
        fm[pKey(pm, "format", "format")] = defKeyToYaml(e.target.value, useSv ? "sv" : "en", formatDefs);
      });
    };

    const tF = grid.createDiv({ cls: "fs-field" }); tF.createEl("label", { text: "Type" });
    const tS = tF.createEl("select");
    for (const d of MEDIA_TYPE_DEFS) { const o = tS.createEl("option", { text: d.en, value: d.key }); if (d.key === film.mediaTypeKey) o.selected = true; }
    tS.onchange = async (e) => {
      await this.app.fileManager.processFrontMatter(film.file, (fm) => {
        const useSv = schema === "sv" || "typ" in fm;
        const val = defKeyToYaml(e.target.value, useSv ? "sv" : "en", MEDIA_TYPE_DEFS);
        fm[pKey(pm, "type", useSv ? "typ" : "type")] = useSv ? val : e.target.value;
      });
    };

    const dF = grid.createDiv({ cls: "fs-field" }); dF.createEl("label", { text: "Watched date" });
    dF.createEl("input", { attr: { type: "date", value: film.sett_datum } }).onchange = async (e) => {
      await this.app.fileManager.processFrontMatter(film.file, (fm) => {
        const useSv = schema === "sv" || "sett_datum" in fm || "typ" in fm;
        fm[pKey(pm, "watched_date", useSv ? "sett_datum" : "watched_date")] = e.target.value;
      });
    };

    const exF = grid.createDiv({ cls: "fs-field" });
    if (film.mediaTypeKey === "series") {
      exF.createEl("label", { text: "Progress (S02E05)" });
      exF.createEl("input", { attr: { type: "text", placeholder: "S01E01", value: film.progress } }).onchange = async (e) => {
        await this.app.fileManager.processFrontMatter(film.file, (fm) => { fm[pKey(pm, "progress", "progress")] = e.target.value.trim(); });
      };
    } else {
      exF.createEl("label", { text: "Rewatches" });
      exF.createEl("input", { attr: { type: "number", min: "0", value: film.omvisningar } }).onchange = async (e) => {
        await this.app.fileManager.processFrontMatter(film.file, (fm) => {
          const useSv = schema === "sv" || "omvisningar" in fm || "typ" in fm;
          fm[pKey(pm, "rewatches", useSv ? "omvisningar" : "rewatches")] = Number(e.target.value);
        });
      };
    }

    const rtcF = grid.createDiv({ cls: "fs-field" }); rtcF.createEl("label", { text: "RT Critics (%)" });
    rtcF.createEl("input", { attr: { type: "number", min: "0", max: "100", placeholder: "—", value: film.rt_critics } }).onchange = async (e) => {
      await this.app.fileManager.processFrontMatter(film.file, (fm) => {
        fm[pKey(pm, "rt_critics", "rt_critics")] = e.target.value === "" ? "" : Number(e.target.value);
      });
    };

    const rtaF = grid.createDiv({ cls: "fs-field" }); rtaF.createEl("label", { text: "RT Audience (%)" });
    rtaF.createEl("input", { attr: { type: "number", min: "0", max: "100", placeholder: "—", value: film.rt_audience } }).onchange = async (e) => {
      await this.app.fileManager.processFrontMatter(film.file, (fm) => {
        fm[pKey(pm, "rt_audience", "rt_audience")] = e.target.value === "" ? "" : Number(e.target.value);
      });
    };

    if (film.mediaTypeKey === "series") {
      const seaF = grid.createDiv({ cls: "fs-field" }); seaF.createEl("label", { text: "Seasons" });
      seaF.createEl("input", { attr: { type: "number", min: "0", placeholder: "—", value: film.seasons } }).onchange = async (e) => {
        await this.app.fileManager.processFrontMatter(film.file, (fm) => {
          fm[pKey(pm, "seasons", "seasons")] = e.target.value === "" ? "" : Number(e.target.value);
        });
      };
      const epF = grid.createDiv({ cls: "fs-field" }); epF.createEl("label", { text: "Episodes" });
      epF.createEl("input", { attr: { type: "number", min: "0", placeholder: "—", value: film.episodes } }).onchange = async (e) => {
        await this.app.fileManager.processFrontMatter(film.file, (fm) => {
          fm[pKey(pm, "episodes", "episodes")] = e.target.value === "" ? "" : Number(e.target.value);
        });
      };
    }

    const logBox = side.createDiv({ cls: "fs-log-box" });
    logBox.createEl("strong", { text: "Log a watch / review" });
    const noteArea = logBox.createEl("textarea", { attr: { placeholder: "Thoughts, review, or who you watched it with..." } });
    logBox.createEl("button", { cls: "fs-btn fs-btn-accent", text: "Save log entry" }).onclick = async () => {
      const text = noteArea.value.trim(); if (!text) return;
      const today = new Date().toISOString().slice(0, 10);
      const entry = `- **${today}**${film.betyg ? ` *(★ ${film.betyg}/${ratingScale})*` : ""}: ${text}`;
      const content = await this.app.vault.read(film.file);
      const defH = schema === "en" ? "## 🎬 Review & Watch Log" : "## 🎬 Tankar & Recension";
      await this.app.vault.modify(film.file, insertUnderHeading(content, ["## 🎬 Tankar & Recension", "## 🎬 Review & Watch Log"], defH, entry));
      await this.plugin.mirrorWatchToDailyNote(film, text);
      new Notice("Watch log saved!"); noteArea.value = "";
    };

    if (this.plugin.settings.onlineSearchEnabled !== false) {
      side.createEl("button", { cls: "fs-btn", text: "🔄 Refresh missing metadata" }).onclick = () => this.safeRefreshPoster(film);
    }
  }

  openPreviewFor(item) {
    this.pendingItem = {
      title: item.title || "", year: item.year || "", director: item.director || "", cast: item.cast || "",
      runtime: item.runtime || "", genre: item.genre || (item.mediaTypeKey === "series" ? "TV Series" : "Movie"),
      mediaTypeKey: item.mediaTypeKey || "movie",
      formatKey: item.fullPath ? "local" : (item.formatKey || this.plugin.settings.defaultFormat || "cinema"),
      statusKey: item.statusKey || this.plugin.settings.defaultStatus || "watchlist",
      rating: item.rating ?? "", coverUrl: item.coverUrl || "", imdbUrl: item.imdbUrl || "",
      summary: item.summary || "", fullPath: item.fullPath || "",
      rtCritics: item.rtCritics ?? "", rtAudience: item.rtAudience ?? "", rtUrl: item.rtUrl || "",
      seasons: item.seasons ?? "", episodes: item.episodes ?? "", seriesStatus: item.seriesStatus || "",
      saveCoverLocal: Boolean(this.plugin.settings.saveCoversLocally && this.plugin.settings.onlineSearchEnabled !== false)
    };
    this.previewEnrichStatus = "";
    this.render();
    if (this.pendingItem.title && this.plugin.settings.onlineSearchEnabled !== false) {
      const ref = this.pendingItem;
      this.previewEnrichStatus = "Fetching Rotten Tomatoes, overview & episode info...";
      this.render();
      enrichMediaItem(ref).then((en) => {
        if (this.pendingItem !== ref) return;
        if (en.rtCritics !== "" && ref.rtCritics === "") ref.rtCritics = en.rtCritics;
        if (en.rtAudience !== "" && ref.rtAudience === "") ref.rtAudience = en.rtAudience;
        if (en.rtUrl && !ref.rtUrl) ref.rtUrl = en.rtUrl;
        if (en.summary && !ref.summary) ref.summary = en.summary;
        if (ref.mediaTypeKey === "series") {
          if (en.seasons !== "" && ref.seasons === "") ref.seasons = en.seasons;
          if (en.episodes !== "" && ref.episodes === "") ref.episodes = en.episodes;
          if (en.seriesStatus && !ref.seriesStatus) ref.seriesStatus = en.seriesStatus;
        }
        if (en.director && !ref.director) ref.director = en.director;
        if (en.genre && isGenericGenre(ref.genre)) ref.genre = en.genre;
        if (en.runtime && !ref.runtime) ref.runtime = en.runtime;
        if (en.imdbUrl && !ref.imdbUrl) ref.imdbUrl = en.imdbUrl;
        const got = [];
        if (ref.rtCritics !== "") got.push(`RT ${ref.rtCritics}%`);
        if (ref.seasons) got.push(formatSeriesShort(ref.seasons, ref.episodes));
        if (ref.summary) got.push("overview");
        this.previewEnrichStatus = got.length ? `Loaded: ${got.join(" · ")}` : "No extra RT/episode metadata found";
        this.render();
      }).catch(() => {
        if (this.pendingItem === ref) { this.previewEnrichStatus = ""; this.render(); }
      });
    }
  }

  renderCreatePreview(main) {
    const it = this.pendingItem;
    const statusDefs = this.getStatusDefs();
    const formatDefs = this.getFormatDefs();
    const ratingScale = Number(this.plugin.settings.ratingScale || 5);

    const card = main.createDiv({ cls: "fs-preview-card" });
    const header = card.createDiv({ cls: "fs-header-row" });
    header.createEl("button", { cls: "fs-btn", text: "← Back" }).onclick = () => { this.pendingItem = null; this.render(); };
    header.createEl("h2", { text: "Preview & Create Film / TV Note" });

    const top = card.createDiv({ cls: "fs-preview-top" });
    const cov = top.createDiv({ cls: "fs-preview-cover" });
    if (it.coverUrl && this.plugin.settings.onlineSearchEnabled !== false) cov.createEl("img", { attr: { src: it.coverUrl } });
    else cov.setText("🎬");

    const fields = top.createDiv({ cls: "fs-field-grid fs-preview-fields" });
    const pathBox = card.createDiv({ cls: "fs-preview-path" });
    const details = card.createEl("details");
    details.createEl("summary", { cls: "fs-preview-summary", text: "Note preview (YAML & Markdown)" });
    const previewCode = details.createEl("pre", { cls: "fs-preview-code" });

    const updateLive = () => {
      const built = this.plugin.buildFilmNoteData(it);
      const exists = Boolean(this.app.vault.getAbstractFileByPath(built.filePath));
      pathBox.setText((exists ? "⚠️ Already exists: " : "📄 File: ") + built.filePath);
      previewCode.setText(built.content);
    };

    const addInput = (label, key, type = "text", extra = {}) => {
      const f = fields.createDiv({ cls: "fs-field" }); f.createEl("label", { text: label });
      f.createEl("input", { attr: { type, value: it[key] ?? "", ...extra } }).oninput = (e) => { it[key] = e.target.value; updateLive(); };
    };

    addInput("Title", "title");
    addInput("Year", "year");
    addInput("Director / Network", "director");
    addInput("Genre", "genre");

    const tyF = fields.createDiv({ cls: "fs-field" }); tyF.createEl("label", { text: "Type" });
    const tyS = tyF.createEl("select");
    for (const d of MEDIA_TYPE_DEFS) { const o = tyS.createEl("option", { text: d.en, value: d.key }); if (d.key === it.mediaTypeKey) o.selected = true; }
    tyS.onchange = (e) => { it.mediaTypeKey = e.target.value; this.render(); };

    const stF = fields.createDiv({ cls: "fs-field" }); stF.createEl("label", { text: "Status" });
    const stS = stF.createEl("select");
    for (const d of statusDefs) { const o = stS.createEl("option", { text: d.en, value: d.key }); if (d.key === it.statusKey) o.selected = true; }
    stS.onchange = (e) => { it.statusKey = e.target.value; updateLive(); };

    const fmF = fields.createDiv({ cls: "fs-field" }); fmF.createEl("label", { text: "Format / Service" });
    const fmS = fmF.createEl("select");
    for (const d of formatDefs) { const o = fmS.createEl("option", { text: d.en, value: d.key }); if (d.key === it.formatKey) o.selected = true; }
    fmS.onchange = (e) => { it.formatKey = e.target.value; updateLive(); };

    addInput(`Rating (1–${ratingScale})`, "rating", "number", { step: "0.5", min: "1", max: String(ratingScale) });
    addInput("RT Critics (%)", "rtCritics", "number", { min: "0", max: "100", placeholder: "—" });
    addInput("RT Audience (%)", "rtAudience", "number", { min: "0", max: "100", placeholder: "—" });
    if (it.mediaTypeKey === "series") {
      addInput("Seasons", "seasons", "number", { min: "0", placeholder: "—" });
      addInput("Episodes", "episodes", "number", { min: "0", placeholder: "—" });
    }

    if (this.previewEnrichStatus) {
      card.createDiv({ cls: "fs-enrich-status", text: this.previewEnrichStatus });
    }

    const sumField = card.createDiv({ cls: "fs-field" });
    sumField.createEl("label", { text: "Overview / Description" });
    const sumArea = sumField.createEl("textarea", { cls: "fs-summary-input", attr: { placeholder: "Short description of what this movie or show is about..." } });
    sumArea.value = it.summary || "";
    sumArea.oninput = (e) => { it.summary = e.target.value; updateLive(); };

    if (it.coverUrl && this.plugin.settings.onlineSearchEnabled !== false) {
      const chkRow = card.createEl("label", { cls: "fs-checkbox-row" });
      const chk = chkRow.createEl("input", { attr: { type: "checkbox" } });
      chk.checked = Boolean(it.saveCoverLocal);
      chk.onchange = (e) => { it.saveCoverLocal = e.target.checked; updateLive(); };
      chkRow.createSpan({ text: "Save poster locally in vault for offline use" });
    }

    updateLive();

    card.createEl("button", { cls: "fs-btn fs-btn-accent fs-btn-create", text: "✓ Create note" }).onclick = async () => {
      if (!it.title.trim()) { new Notice("Please enter a title."); return; }
      const res = await this.plugin.createFilmNote(it, false);
      if (res?.file) {
        this.pendingItem = null;
        this.selectedFilmPath = res.file.path;
        this.activeTab = "library";
        this.render();
      }
    };
  }

  renderFindFilm(main) {
    if (this.pendingItem) { this.renderCreatePreview(main); return; }
    const subtabs = main.createDiv({ cls: "fs-subtabs" });
    subtabs.createEl("button", { cls: "fs-btn " + (this.findMode === "online" ? "fs-btn-accent" : ""), text: this.plugin.settings.tmdbApiKey ? "🌐 Search Online (TMDB)" : "🌐 Search Online (IMDb / TV)" }).onclick = () => { this.findMode = "online"; this.render(); };
    subtabs.createEl("button", { cls: "fs-btn " + (this.findMode === "local" ? "fs-btn-accent" : ""), text: "📁 Local Video Archive" }).onclick = async () => { this.findMode = "local"; if (!this.localCache.length) await this.scanLocalArchive(); this.render(); };
    subtabs.createEl("button", { cls: "fs-btn", text: "✏️ + Add manually" }).onclick = () => this.openPreviewFor({ title: "", mediaTypeKey: "movie" });
    if (this.findMode === "online") this.renderOnlineSearch(main); else this.renderLocalArchive(main);
  }

  renderOnlineSearch(main) {
    main.createDiv({ cls: "fs-header-row" }).createEl("h2", { text: "Find Film or TV Series" });
    if (this.plugin.settings.onlineSearchEnabled === false) {
      const box = main.createDiv({ cls: "fs-offline-banner" });
      box.createDiv({ text: "Online search is currently turned off in Settings → WatchDeck → Core Setup." });
      box.createEl("button", { cls: "fs-btn fs-btn-accent fs-align-start", text: "✏️ Create manual film / TV note" })
        .onclick = () => this.openPreviewFor({ title: "", mediaTypeKey: "movie" });
      return;
    }

    const controls = main.createDiv({ cls: "fs-controls-row" });
    const inp = controls.createEl("input", { cls: "fs-search", attr: { type: "text", placeholder: "Search any movie or TV series (press Enter)...", value: this.onlineQuery } });
    inp.oninput = (e) => { this.onlineQuery = e.target.value; };
    inp.onkeydown = (e) => { if (e.key === "Enter") this.searchOnlineFilms(); };
    const typeSel = controls.createEl("select", { cls: "fs-select" });
    [{ l: "Movies & TV", v: "all" }, { l: "Movies only", v: "movie" }, { l: "TV Series only", v: "series" }].forEach(o => { const opt = typeSel.createEl("option", { text: o.l, value: o.v }); if (o.v === this.onlineTypeFilter) opt.selected = true; });
    typeSel.onchange = (e) => { this.onlineTypeFilter = e.target.value; if (this.onlineQuery.trim()) this.searchOnlineFilms(); };
    controls.createEl("button", { cls: "fs-btn fs-btn-accent", text: this.onlineLoading ? "Searching..." : "🔍 Search" }).onclick = () => this.searchOnlineFilms();

    if (this.onlineLoading) { main.createDiv({ cls: "fs-empty-msg", text: "Searching for posters and metadata..." }); return; }
    if (!this.onlineResults.length) {
      main.createDiv({ cls: "fs-empty-msg", text: this.onlineStatusMsg || "Type a movie or TV series title above (e.g. Heat, The Sopranos) and press Enter." });
      return;
    }

    const grid = main.createDiv({ cls: "fs-online-grid" });
    for (const item of this.onlineResults) {
      const card = grid.createDiv({ cls: "fs-online-card" });
      const cov = card.createDiv({ cls: "fs-online-cover" });
      if (item.coverUrl) cov.createEl("img", { attr: { src: item.coverUrl } }); else cov.setText("🎬");
      const body = card.createDiv({ cls: "fs-online-body" });
      body.createDiv({ cls: "fs-online-title", text: item.title });
      body.createDiv({ cls: "fs-online-meta", text: [defKeyToUi(item.mediaTypeKey, MEDIA_TYPE_DEFS), item.year, item.runtime ? `${item.runtime} min` : ""].filter(Boolean).join(" • ") });
      const extra = [item.director, item.cast].filter(Boolean).join(" • ");
      if (extra) body.createDiv({ cls: "fs-online-meta", text: extra });
      body.createEl("button", { cls: "fs-btn fs-card-cta " + (item.exists ? "" : "fs-btn-accent"), text: item.exists ? "✓ In library" : "Preview & add" })
        .onclick = () => this.openPreviewFor(item);
    }
  }

  renderLocalArchive(main) {
    const headerRow = main.createDiv({ cls: "fs-header-row" });
    headerRow.createEl("h2", { text: `Local Video Archive (${this.localCache.length} files)` });
    headerRow.createEl("button", { cls: "fs-btn", text: "🔄 Rescan folder" }).onclick = async () => { await this.scanLocalArchive(); this.render(); };
    if (!this.plugin.settings.externalMediaPath) {
      main.createDiv({ cls: "fs-empty-msg", text: "No local video folder configured. Set your video archive path under Settings → WatchDeck → Local Archive." });
      return;
    }
    const inp = main.createDiv({ cls: "fs-controls-row" }).createEl("input", { cls: "fs-search", attr: { type: "text", placeholder: "Filter local video files...", value: this.localQuery } });
    inp.oninput = (e) => { this.localQuery = e.target.value; if (typeof Platform !== "undefined" && Platform.isMobileApp) return; this.render(); const el = this.containerEl.querySelector(".fs-search"); if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); } };
    const q = this.localQuery.toLowerCase().trim();
    const list = main.createDiv({ cls: "fs-local-list" });
    for (const item of this.localCache.filter(it => !q || it.title.toLowerCase().includes(q) || String(it.year).includes(q)).slice(0, 75)) {
      const row = list.createDiv({ cls: "fs-local-item" });
      const left = row.createDiv();
      left.createEl("strong", { text: `${item.title}${item.year ? " (" + item.year + ")" : ""}` });
      left.createDiv({ cls: "fs-local-meta", text: `${defKeyToUi(item.mediaTypeKey, MEDIA_TYPE_DEFS)} • [${item.ext}]` });
      row.createEl("button", { cls: "fs-btn " + (item.exists ? "" : "fs-btn-accent"), text: item.exists ? "✓ In library" : "Preview & add" }).onclick = () => this.openPreviewFor(item);
    }
  }

  async loadRecommendations(forceReload = false) {
    if (this.recsData && !forceReload) return;
    this.recsLoading = true;
    try {
      const rel = `${this.app.vault.configDir}/plugins/${this.plugin.manifest.id}/recommendations.json`;
      const adapter = this.app.vault.adapter;
      if (await adapter.exists(rel)) {
        const raw = await adapter.read(rel);
        this.recsData = JSON.parse(raw);
      } else {
        this.recsData = null;
      }
    } catch (e) {
      console.error("WatchDeck: Failed to load recommendations.json:", e);
      this.recsData = null;
    } finally {
      this.recsLoading = false;
    }
  }

  async runWatchrecsUpdate(mode = "update") {
    if (this.recsRefreshing) return;
    if (!Platform.isDesktopApp) {
      await this.loadRecommendations(true);
      this.render();
      new Notice("Reloaded recommendations.");
      return;
    }
    const cp = getDesktopNode("child_process");
    const os = getDesktopNode("os");
    if (!cp || !os) {
      await this.loadRecommendations(true);
      this.render();
      return;
    }
    const isFresh = mode === "refresh";
    const bin = `${os.homedir()}/.local/bin/watchrecs`;
    this.recsRefreshing = true;
    this.recsRefreshMode = mode;
    this.render();
    new Notice(isFresh
      ? "Discovering fresh candidates from TMDB/IMDb and scoring them (~2 min)..."
      : "Updating recommendations from your latest ratings..."
    );
    await new Promise((resolve) => {
      try {
        const args = isFresh ? ["refresh"] : [];
        const child = cp.spawn(bin, args, { env: { ...process.env, PATH: `/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:${os.homedir()}/.local/bin` } });
        let stderr = "";
        child.stderr?.on("data", (d) => { stderr += String(d); });
        child.on("error", (err) => {
          new Notice("Could not run watchrecs: " + err.message);
          resolve();
        });
        child.on("close", async (code) => {
          if (code === 0) {
            this.sessionLoggedRecs.clear();
            await this.loadRecommendations(true);
            new Notice(isFresh ? "Fresh candidates discovered & scored." : "Recommendations updated.");
          } else {
            console.error("watchrecs stderr:", stderr);
            new Notice("Recommendation update failed — check console.");
          }
          resolve();
        });
      } catch (e) {
        new Notice("Could not run watchrecs: " + e.message);
        resolve();
      }
    });
    this.recsRefreshing = false;
    this.recsRefreshMode = "";
    this.render();
  }

  _recProviderToFormatKey(rec) {
    const formatDefs = this.getFormatDefs();
    const first = (rec.active_providers && rec.active_providers[0]) || (rec.burst_providers && rec.burst_providers[0]) || "";
    if (!first) return this.plugin.settings.defaultFormat || "cinema";
    const norm = first.toLowerCase();
    for (const d of formatDefs) {
      const en = (d.en || "").toLowerCase();
      if (en && (norm.includes(en) || en.includes(norm.replace(/amazon /g, "")))) return d.key;
    }
    if (norm.includes("prime")) return normalizeDefKey("Prime Video", formatDefs, this.plugin.settings.defaultFormat || "cinema");
    if (norm.includes("max")) return normalizeDefKey("HBO Max", formatDefs, this.plugin.settings.defaultFormat || "cinema");
    if (norm.includes("apple")) return normalizeDefKey("Apple TV+", formatDefs, this.plugin.settings.defaultFormat || "cinema");
    if (norm.includes("britbox")) return normalizeDefKey("BritBox", formatDefs, this.plugin.settings.defaultFormat || "cinema");
    if (norm.includes("paramount")) return normalizeDefKey("Paramount+", formatDefs, this.plugin.settings.defaultFormat || "cinema");
    return this.plugin.settings.defaultFormat || "cinema";
  }

  async logRec(rec, statusKey, rating = "", badgeLabel = "") {
    const today = new Date().toISOString().slice(0, 10);
    const item = {
      title: rec.title || "",
      year: rec.year ? String(rec.year) : "",
      director: rec.director || "",
      cast: rec.cast || "",
      runtime: rec.runtime ? String(rec.runtime) : "",
      genre: rec.genre || (rec.type === "series" ? "TV Series" : "Movie"),
      mediaTypeKey: rec.type === "series" ? "series" : "movie",
      formatKey: this._recProviderToFormatKey(rec),
      statusKey: statusKey || "watchlist",
      rating: rating !== "" && rating !== null && rating !== undefined ? Number(rating) : "",
      watchedDate: statusKey === "watched" ? today : "",
      coverUrl: rec.poster_url || "",
      imdbUrl: rec.imdb_url || "",
      summary: rec.summary || "",
      rtCritics: rec.rt_critics !== null && rec.rt_critics !== undefined ? Number(rec.rt_critics) : "",
      rtAudience: rec.rt_audience !== null && rec.rt_audience !== undefined ? Number(rec.rt_audience) : "",
      rtUrl: rec.rt_url || "",
      seasons: rec.seasons || "",
      episodes: rec.episodes || "",
      seriesStatus: rec.series_status || "",
      saveCoverLocal: Boolean(this.plugin.settings.saveCoversLocally && this.plugin.settings.onlineSearchEnabled !== false)
    };
    const res = await this.plugin.createFilmNote(item, false);
    if (res?.file) {
      if (!res.created) {
        const schema = this.plugin.settings.metadataSchema || "en";
        const pm = parsePropertyMap(this.plugin.settings.propertyMapJson);
        const statusDefs = this.getStatusDefs();
        await this.app.fileManager.processFrontMatter(res.file, (fm) => {
          const useSv = schema === "sv" || "typ" in fm;
          fm[pKey(pm, "status", "status")] = defKeyToYaml(statusKey, useSv ? "sv" : "en", statusDefs);
          if (item.rating !== "") fm[pKey(pm, "rating", useSv ? "betyg" : "rating")] = item.rating;
          if (statusKey === "watched" && !fm.sett_datum && !fm.watched_date) {
            fm[pKey(pm, "watched_date", useSv ? "sett_datum" : "watched_date")] = today;
          }
        });
      }
      const lbl = badgeLabel || (item.rating !== "" ? `✓ ★ ${item.rating}` : "✓ Watchlist");
      this.sessionLoggedRecs.set(rec.imdb_id, { label: lbl, file: res.file });
      if (!res.created || item.rating !== "") new Notice(`Saved: ${rec.title} (${lbl.replace(/^✓\s*/, "")})`);
      this.render();
    }
  }

  async addRecToWatchlist(rec) {
    await this.logRec(rec, "watchlist", "", "✓ Watchlist");
  }

  _buildSeenSelect(parentEl, rec) {
    const sel = parentEl.createEl("select", {
      cls: "fs-select fs-rec-seen",
      attr: { title: "Already saw this? Log as Watched / Dropped with rating in one click" }
    });
    const opts = [
      { label: "Seen ★", value: "" },
      { label: "★ 5 — Favorite", value: "watched|5|✓ ★ 5" },
      { label: "★ 4.5", value: "watched|4.5|✓ ★ 4.5" },
      { label: "★ 4 — Loved", value: "watched|4|✓ ★ 4" },
      { label: "★ 3.5", value: "watched|3.5|✓ ★ 3.5" },
      { label: "★ 3 — Solid / Mid", value: "watched|3|✓ ★ 3" },
      { label: "★ 2 — Disliked", value: "watched|2|✓ ★ 2" },
      { label: "Dropped (2★)", value: "dropped|2|✓ Dropped" },
      { label: "Hard to get into (2★)", value: "hard|2|✓ Hard to get into" }
    ];
    for (const o of opts) {
      const opt = sel.createEl("option", { text: o.label, value: o.value });
      if (!o.value) opt.selected = true;
    }
    sel.onclick = (e) => e.stopPropagation();
    sel.onchange = async (e) => {
      e.stopPropagation();
      const val = e.target.value;
      if (!val) return;
      const [kind, rStr, lbl] = val.split("|");
      const statusDefs = this.getStatusDefs();
      const statusKey = kind === "hard"
        ? normalizeDefKey("Hard to get into", statusDefs, "dropped")
        : kind;
      await this.logRec(rec, statusKey, Number(rStr), lbl);
    };
    return sel;
  }

  async dismissRec(rec) {
    if (!rec?.imdb_id) return;
    const list = Array.isArray(this.plugin.settings.dismissedRecs) ? [...this.plugin.settings.dismissedRecs] : [];
    if (!list.includes(rec.imdb_id)) {
      list.push(rec.imdb_id);
      this.plugin.settings.dismissedRecs = list;
      await this.plugin.saveSettings();
    }
    if (this.selectedRecId === rec.imdb_id) this.selectedRecId = null;
    new Notice(`Hidden: ${rec.title}`);
    this.render();
  }

  _copyRecsMarkdown(items) {
    const lines = items.slice(0, 20).map((it, idx) => {
      const slow = it.slow_start_flag ? " · slow start" : "";
      const rt = it.rt_critics !== null && it.rt_critics !== undefined ? ` · RT ${Math.round(it.rt_critics)}%` : "";
      const stream = it.streaming_label ? ` · ${it.streaming_label}` : "";
      const drv = (it.drivers || []).slice(0, 2).map(d => `${d.delta >= 0 ? "+" : ""}${d.delta.toFixed(2)} ${d.label}`).join(", ");
      return `${idx + 1}. **${it.title}** (${it.year || "?"}) — ★ ${Number(it.pred_score).toFixed(2)}${rt}${stream}${slow}${drv ? ` — ${drv}` : ""}`;
    });
    if (navigator?.clipboard?.writeText) {
      navigator.clipboard.writeText(lines.join("\n")).then(() => new Notice(`Copied ${lines.length} recommendations as Markdown.`));
    }
  }

  renderRecommended(main, workspace) {
    const allFilms = this.getFilms();
    const existingImdb = new Set(allFilms.map(f => {
      const m = String(f.imdb || "").match(/tt\d{6,10}/);
      return m ? m[0] : "";
    }).filter(Boolean));
    const existingByTitle = new Map(allFilms.map(f => [f.titel.toLowerCase().trim(), f]));
    const dismissed = new Set(this.plugin.settings.dismissedRecs || []);

    const headerRow = main.createDiv({ cls: "fs-header-row" });
    headerRow.createEl("h2", { text: "Recommended" });
    const headerBtns = headerRow.createDiv({ cls: "fs-side-actions" });
    const updBtn = headerBtns.createEl("button", {
      cls: "fs-btn",
      text: this.recsRefreshing && this.recsRefreshMode === "update" ? "Updating..." : "↻ Update",
      attr: { title: "Re-score current shortlist against your latest ratings (~5s)" }
    });
    updBtn.disabled = Boolean(this.recsRefreshing);
    updBtn.onclick = () => this.runWatchrecsUpdate("update");
    if (Platform.isDesktopApp) {
      const freshBtn = headerBtns.createEl("button", {
        cls: "fs-btn",
        text: this.recsRefreshing && this.recsRefreshMode === "refresh" ? "Finding fresh..." : "✦ Find fresh",
        attr: { title: "Discover brand-new movies & shows from TMDB/IMDb and score them (~2 min)" }
      });
      freshBtn.disabled = Boolean(this.recsRefreshing);
      freshBtn.onclick = () => this.runWatchrecsUpdate("refresh");
    }

    if (this.recsLoading) {
      main.createDiv({ cls: "fs-empty-msg", text: "Loading recommendations..." });
      return;
    }
    if (!this.recsData) {
      const box = main.createDiv({ cls: "fs-offline-banner" });
      box.createDiv({ text: "No recommendation shortlist found yet. Click Update or run watchrecs to generate one." });
      return;
    }

    const subPills = main.createDiv({ cls: "fs-pills" });
    [
      { key: "picks", label: "New Picks" },
      { key: "watchlist", label: "Watchlist" },
      { key: "retries", label: "Worth Retrying" }
    ].forEach(t => {
      subPills.createDiv({ cls: "fs-pill" + (this.recsSubTab === t.key ? " active" : ""), text: t.label }).onclick = () => {
        this.recsSubTab = t.key;
        this.selectedRecId = null;
        this.render();
      };
    });

    let rawList = [];
    if (this.recsSubTab === "picks") {
      rawList = (this.recsData.picks || []).filter(it => !dismissed.has(it.imdb_id));
    } else if (this.recsSubTab === "watchlist") {
      rawList = this.recsData.watchlist_ranked || [];
    } else {
      rawList = this.recsData.retries_ranked || [];
    }

    if (this.recsSubTab === "picks") {
      const filters = main.createDiv({ cls: "fs-controls-row" });
      const fPills = filters.createDiv({ cls: "fs-pills fs-pills-inline" });
      [
        { key: "main", label: "All (EN/DE/FR)" },
        { key: "active", label: "Active Services" },
        { key: "de_fr", label: "German & French" },
        { key: "burst", label: "Burst" },
        { key: "subtitled", label: "Subtitled" }
      ].forEach(f => {
        fPills.createDiv({ cls: "fs-pill" + (this.recsStreamFilter === f.key ? " active" : ""), text: f.label }).onclick = () => {
          this.recsStreamFilter = f.key;
          this.render();
        };
      });
      const typeSel = filters.createEl("select", { cls: "fs-select" });
      [{ l: "Movies & TV", v: "all" }, { l: "TV Series", v: "series" }, { l: "Movies", v: "movie" }].forEach(o => {
        const opt = typeSel.createEl("option", { text: o.l, value: o.v });
        if (o.v === this.recsTypeFilter) opt.selected = true;
      });
      typeSel.onchange = (e) => { this.recsTypeFilter = e.target.value; this.render(); };
    }

    const filtered = rawList.filter(it => {
      if (this.recsSubTab === "picks") {
        if (this.recsStreamFilter === "main" && it.is_subtitled_other) return false;
        if (this.recsStreamFilter === "active" && (it.streaming_tier !== "Active" || it.is_subtitled_other)) return false;
        if (this.recsStreamFilter === "de_fr" && !it.is_german && !it.is_french) return false;
        if (this.recsStreamFilter === "burst" && it.streaming_tier !== "Burst") return false;
        if (this.recsStreamFilter === "subtitled" && !it.is_subtitled_other) return false;
        if (this.recsTypeFilter !== "all" && it.type !== this.recsTypeFilter) return false;
      }
      return true;
    });

    if (filtered.length) {
      headerBtns.createEl("button", {
        cls: "fs-btn",
        text: "Copy Markdown",
        attr: { title: "Copy visible shortlist to clipboard" }
      }).onclick = () => this._copyRecsMarkdown(filtered);
    }

    if (!filtered.length) {
      main.createDiv({ cls: "fs-empty-msg", text: "No titles match this filter." });
    } else {
      const grid = main.createDiv({ cls: "fs-rec-grid" });
      for (const rec of filtered) {
        const inLib = existingImdb.has(rec.imdb_id) || existingByTitle.has((rec.title || "").toLowerCase().trim());
        const existingFilm = existingByTitle.get((rec.title || "").toLowerCase().trim()) || allFilms.find(f => String(f.imdb || "").includes(rec.imdb_id));
        const card = grid.createDiv({ cls: "fs-rec-card" + (this.selectedRecId === rec.imdb_id ? " selected" : "") });
        card.onclick = () => { this.selectedRecId = rec.imdb_id; this.render(); };

        const cov = card.createDiv({ cls: "fs-rec-cover" });
        const localCover = existingFilm ? this.resolveCoverUrl(existingFilm.omslag) : "";
        const imgUrl = localCover || rec.poster_url || "";
        if (imgUrl) cov.createEl("img", { attr: { src: imgUrl, loading: "lazy" } });
        else cov.createDiv({ cls: "fs-cover-placeholder", text: "🎬" });
        cov.createDiv({ cls: "fs-badge-rating", text: `★ ${Number(rec.pred_score).toFixed(2)}` });
        if (rec.rt_critics !== null && rec.rt_critics !== undefined) {
          cov.createDiv({ cls: "fs-badge-rt", text: `🍅 ${Math.round(rec.rt_critics)}%` });
        }

        const body = card.createDiv({ cls: "fs-rec-body" });
        const titleRow = body.createDiv({ cls: "fs-rec-title-row" });
        titleRow.createDiv({ cls: "fs-rec-title", text: `${rec.title}${rec.year ? ` (${rec.year})` : ""}` });

        const metaParts = [
          rec.type === "series" ? (formatSeriesShort(rec.seasons, rec.episodes) || "TV Series") : "Movie",
          rec.genre || "",
          rec.imdb_rating ? `IMDb ${Number(rec.imdb_rating).toFixed(1)}` : ""
        ].filter(Boolean);
        body.createDiv({ cls: "fs-online-meta", text: metaParts.join(" • ") });

        const tags = body.createDiv({ cls: "fs-rec-tags" });
        if (rec.streaming_label) {
          const tierCls = rec.streaming_tier === "Active" ? "fs-tag-active" : (rec.streaming_tier === "Burst" ? "fs-tag-burst" : "fs-tag-muted");
          tags.createSpan({ cls: `fs-rec-tag ${tierCls}`, text: rec.streaming_label });
        }
        if (rec.is_german) tags.createSpan({ cls: "fs-rec-tag fs-tag-lang", text: "DE" });
        else if (rec.is_french) tags.createSpan({ cls: "fs-rec-tag fs-tag-lang", text: "FR" });
        else if (rec.is_subtitled_other) tags.createSpan({ cls: "fs-rec-tag fs-tag-muted", text: `${rec.language} sub` });
        if (rec.slow_start_flag) {
          tags.createSpan({
            cls: "fs-rec-tag fs-tag-slow",
            text: "⚠ Slow start",
            attr: { title: `Often takes 2–3 episodes to hook (p=${Number(rec.p_slow_start).toFixed(2)})` }
          });
        }

        const driversWrap = body.createDiv({ cls: "fs-rec-drivers" });
        for (const d of (rec.drivers || []).slice(0, 3)) {
          const sign = d.delta >= 0 ? "+" : "";
          driversWrap.createSpan({
            cls: "fs-rec-driver " + (d.delta >= 0 ? "pos" : "neg"),
            text: `${sign}${Number(d.delta).toFixed(2)} ${d.label}`
          });
        }

        const actions = body.createDiv({ cls: "fs-rec-actions" });
        const loggedInfo = this.sessionLoggedRecs.get(rec.imdb_id);
        if (this.recsSubTab === "picks") {
          if (inLib || loggedInfo) {
            const targetFile = loggedInfo?.file || existingFilm?.file;
            const doneBtn = actions.createEl("button", {
              cls: "fs-btn",
              text: loggedInfo?.label || "✓ In library",
              attr: { title: targetFile ? "Open note" : "" }
            });
            doneBtn.onclick = (e) => {
              e.stopPropagation();
              if (targetFile) this.app.workspace.getLeaf("tab").openFile(targetFile);
            };
          } else {
            const addBtn = actions.createEl("button", {
              cls: "fs-btn fs-btn-accent",
              text: "+ Watchlist"
            });
            addBtn.onclick = async (e) => {
              e.stopPropagation();
              await this.addRecToWatchlist(rec);
            };
            this._buildSeenSelect(actions, rec);
            const passBtn = actions.createEl("button", {
              cls: "fs-btn fs-btn-quiet",
              text: "Pass",
              attr: { title: "Hide from recommendations" }
            });
            passBtn.onclick = async (e) => {
              e.stopPropagation();
              await this.dismissRec(rec);
            };
          }
        } else if (existingFilm) {
          const openBtn = actions.createEl("button", { cls: "fs-btn fs-btn-accent", text: "Open note" });
          openBtn.onclick = (e) => {
            e.stopPropagation();
            this.app.workspace.getLeaf("tab").openFile(existingFilm.file);
          };
        }
      }
    }

    // Provenance footnote (dim, once)
    if (this.recsData.generated_at) {
      const genDate = String(this.recsData.generated_at).slice(0, 10);
      const st = this.recsData.library_stats || {};
      main.createDiv({
        cls: "fs-rec-footnote",
        text: `Updated ${genDate} · Trained on ${st.uncensored_train || 0} rated titles · ${filtered.length} shown`
      });
    }

    const selected = filtered.find(it => it.imdb_id === this.selectedRecId);
    if (selected) this.renderRecSidebar(workspace, selected, existingImdb, existingByTitle, allFilms);
  }

  renderRecSidebar(workspace, rec, existingImdb, existingByTitle, allFilms) {
    const side = workspace.createDiv({ cls: "fs-sidebar" });
    side.createEl("button", { cls: "fs-btn", text: "✕ Close details" }).onclick = () => { this.selectedRecId = null; this.render(); };

    const existingFilm = existingByTitle.get((rec.title || "").toLowerCase().trim()) || allFilms.find(f => String(f.imdb || "").includes(rec.imdb_id));
    const inLib = Boolean(existingFilm) || existingImdb.has(rec.imdb_id);

    const top = side.createDiv({ cls: "fs-side-top" });
    const cov = top.createDiv({ cls: "fs-side-cover" });
    const imgUrl = (existingFilm ? this.resolveCoverUrl(existingFilm.omslag) : "") || rec.poster_url || "";
    if (imgUrl) cov.createEl("img", { attr: { src: imgUrl } }); else cov.createSpan({ text: "🎬" });

    const info = top.createDiv({ cls: "fs-side-info" });
    info.createEl("h3", { text: rec.title });
    info.createEl("p", {
      text: [rec.year, rec.director, rec.runtime ? `${rec.runtime} min` : ""].filter(Boolean).join(" • ")
    });
    if (rec.type === "series") {
      const sLine = formatSeriesBadge(rec.seasons, rec.episodes, rec.series_status);
      if (sLine) info.createEl("p", { cls: "fs-series-line", text: sLine });
    }
    if (rec.cast) info.createEl("p", { cls: "fs-cast-line", text: rec.cast });

    const acts = info.createDiv({ cls: "fs-side-actions" });
    const loggedSide = this.sessionLoggedRecs.get(rec.imdb_id);
    const openTarget = loggedSide?.file || existingFilm?.file;
    if (openTarget) {
      acts.createEl("button", { cls: "fs-btn fs-btn-accent", text: loggedSide ? `${loggedSide.label} · Open` : "📄 Open note" }).onclick = () => this.app.workspace.getLeaf("tab").openFile(openTarget);
    } else {
      acts.createEl("button", { cls: "fs-btn fs-btn-accent", text: "+ Watchlist" }).onclick = () => this.addRecToWatchlist(rec);
      this._buildSeenSelect(acts, rec);
    }
    if (rec.imdb_url) acts.createEl("button", { cls: "fs-btn", text: rec.imdb_rating ? `IMDb ${Number(rec.imdb_rating).toFixed(1)}` : "IMDb" }).onclick = () => this.openExternally(rec.imdb_url);
    if (rec.rt_url) acts.createEl("button", { cls: "fs-btn", text: rec.rt_critics !== null && rec.rt_critics !== undefined ? `🍅 ${Math.round(rec.rt_critics)}%` : "🍅 RT" }).onclick = () => this.openExternally(rec.rt_url);

    // Predicted fit breakdown box (click adds verifiable detail)
    const fitBox = side.createDiv({ cls: "fs-summary-box" });
    fitBox.createEl("label", { text: "Predicted Taste Fit" });
    const scoreLine = fitBox.createDiv({ cls: "fs-rec-fit-line" });
    scoreLine.createEl("strong", { text: `★ ${Number(rec.pred_score).toFixed(2)} ± ${Number(rec.pred_std).toFixed(2)}` });
    if (rec.slow_start_flag) {
      scoreLine.createSpan({ cls: "fs-rec-tag fs-tag-slow", text: `⚠ Slow start (${Math.round(Number(rec.p_slow_start) * 100)}%)` });
    }
    if (rec.streaming_label) {
      fitBox.createDiv({ cls: "fs-online-meta", text: `Streaming: ${rec.streaming_label} (${rec.streaming_tier})` });
    }
    const drvList = fitBox.createDiv({ cls: "fs-rec-driver-list" });
    for (const d of (rec.drivers || [])) {
      const row = drvList.createDiv({ cls: "fs-rec-driver-row" });
      row.createSpan({ text: d.label });
      row.createSpan({ cls: d.delta >= 0 ? "pos" : "neg", text: `${d.delta >= 0 ? "+" : ""}${Number(d.delta).toFixed(2)}` });
    }
    if (rec.shared_fav_titles && rec.shared_fav_titles.length) {
      fitBox.createDiv({ cls: "fs-online-meta", text: `Shared crew with: ${rec.shared_fav_titles.join(", ")}` });
    }

    if (rec.summary) {
      const sumBox = side.createDiv({ cls: "fs-summary-box" });
      sumBox.createEl("label", { text: "Overview" });
      sumBox.createEl("p", { cls: "fs-summary-text", text: rec.summary });
    }
    if (rec.critics_consensus) {
      const rtBox = side.createDiv({ cls: "fs-summary-box" });
      rtBox.createEl("label", { text: "Critics Consensus" });
      rtBox.createEl("p", { cls: "fs-summary-text", text: rec.critics_consensus });
    }
    if (!inLib && this.recsSubTab === "picks") {
      side.createEl("button", { cls: "fs-btn fs-btn-quiet", text: "Pass / Hide recommendation" }).onclick = () => this.dismissRec(rec);
    }
  }
}

module.exports = class WatchDeckPlugin extends Plugin {
  async onload() {
    await this.loadSettings();
    this.registerView(VIEW_TYPE_WATCHDECK, (leaf) => new WatchDeckView(leaf, this));
    this.addSettingTab(new WatchDeckSettingTab(this.app, this));
    this.addRibbonIcon("film", "Open WatchDeck", () => this.activateView());
    this.addCommand({ id: "open-library", name: "Open watch library", callback: () => this.activateView() });
    this.addCommand({
      id: "open-recommended",
      name: "Open recommended shortlist",
      callback: async () => {
        await this.activateView();
        const leaf = this.app.workspace.getLeavesOfType(VIEW_TYPE_WATCHDECK)[0];
        if (leaf?.view) {
          leaf.view.activeTab = "recommended";
          await leaf.view.loadRecommendations(true);
          leaf.view.render();
        }
      }
    });
    this.addCommand({
      id: "enrich-all",
      name: "Refresh missing RT, overview & episode info for all notes",
      callback: async () => {
        await this.activateView();
        const leaf = this.app.workspace.getLeavesOfType(VIEW_TYPE_WATCHDECK)[0];
        if (leaf?.view && typeof leaf.view.enrichAllMissing === "function") await leaf.view.enrichAllMissing();
      }
    });
  }
  async loadSettings() { this.settings = Object.assign({}, DEFAULT_SETTINGS, await this.loadData()); }
  async saveSettings() { await this.saveData(this.settings); }

  buildFilmNoteData(item, coverOverride = null) {
    const schema = this.settings.metadataSchema || "en";
    const useSv = schema === "sv";
    const pm = parsePropertyMap(this.settings.propertyMapJson);
    const statusDefs = getAllDefs(BASE_STATUS_DEFS, this.settings.customStatuses);
    const formatDefs = getAllDefs(BASE_FORMAT_DEFS, this.settings.customFormats);
    const folderPath = (this.settings.filmsFolder || "Movies & TV").replace(/^\/+|\/+$/g, "");
    const safeFileName = renderFilename(this.settings.filenameTemplate, item, "{{title}} ({{year}})");
    const filePath = `${folderPath}/${safeFileName}.md`;

    const safeTitle = String(item.title || "Untitled").replace(/"/g, '\\"');
    const dirVal = formatGraphValue(item.director || "", this.settings.linkDirector).replace(/"/g, '\\"');
    const genreVal = formatGraphValue(item.genre || "", this.settings.linkGenre).replace(/"/g, '\\"');
    const safeCast = String(item.cast || "").replace(/"/g, '\\"');
    const fmtYaml = defKeyToYaml(item.fullPath ? "local" : (item.formatKey || this.settings.defaultFormat || "cinema"), schema, formatDefs);
    const statusKey = item.statusKey || this.settings.defaultStatus || "watchlist";
    const statusYaml = defKeyToYaml(statusKey, schema, statusDefs);
    const typeKey = item.mediaTypeKey || "movie";
    const typeYaml = useSv ? defKeyToYaml(typeKey, "sv", MEDIA_TYPE_DEFS) : typeKey;
    const today = new Date().toISOString().slice(0, 10);
    const watchedDate = item.watchedDate || (statusKey === "watched" ? today : "");
    const ratingVal = item.rating !== undefined && item.rating !== "" ? item.rating : "";
    const coverVal = coverOverride !== null ? coverOverride : (item.saveCoverLocal && item.coverUrl ? `[[${safeFileName}.jpg]]` : (item.coverUrl || ""));
    const extPath = (item.fullPath || "").replace(/\\/g, "\\\\");

    const rtCriticsVal = item.rtCritics !== undefined && item.rtCritics !== "" && item.rtCritics !== null ? item.rtCritics : "";
    const rtAudienceVal = item.rtAudience !== undefined && item.rtAudience !== "" && item.rtAudience !== null ? item.rtAudience : "";
    const rtUrlVal = yamlQuote(item.rtUrl || "");
    const seasonsVal = item.seasons !== undefined && item.seasons !== "" && item.seasons !== null ? item.seasons : "";
    const episodesVal = item.episodes !== undefined && item.episodes !== "" && item.episodes !== null ? item.episodes : "";
    const seriesStatusVal = yamlQuote(item.seriesStatus || "");
    const safeSummaryYaml = yamlQuote(item.summary || "");

    const fmLines = [
      "---",
      `${pKey(pm, "type", useSv ? "typ" : "type")}: ${typeYaml}`,
      `${pKey(pm, "title", useSv ? "titel" : "title")}: "${safeTitle}"`,
      `${pKey(pm, "director", useSv ? "regissör" : "director")}: "${dirVal}"`,
      `${pKey(pm, "cast", useSv ? "skådespelare" : "cast")}: "${safeCast}"`,
      `${pKey(pm, "year", useSv ? "år" : "year")}: ${item.year || ""}`,
      `${pKey(pm, "runtime", useSv ? "längd_min" : "runtime")}: ${item.runtime || ""}`,
      `${pKey(pm, "genre", "genre")}: "${genreVal}"`,
      `${pKey(pm, "format", "format")}: "${fmtYaml}"`,
      `${pKey(pm, "status", "status")}: "${statusYaml}"`,
      `${pKey(pm, "rating", useSv ? "betyg" : "rating")}: ${ratingVal}`,
      `${pKey(pm, "rt_critics", "rt_critics")}: ${rtCriticsVal}`,
      `${pKey(pm, "rt_audience", "rt_audience")}: ${rtAudienceVal}`,
      `${pKey(pm, "rt_url", "rt_url")}: "${rtUrlVal}"`,
      ...(typeKey === "series" ? [
        `${pKey(pm, "seasons", "seasons")}: ${seasonsVal}`,
        `${pKey(pm, "episodes", "episodes")}: ${episodesVal}`,
        `${pKey(pm, "series_status", "series_status")}: "${seriesStatusVal}"`
      ] : []),
      `${pKey(pm, "summary", "summary")}: "${safeSummaryYaml}"`,
      `${pKey(pm, "watched_date", useSv ? "sett_datum" : "watched_date")}: "${watchedDate}"`,
      `${pKey(pm, "rewatches", useSv ? "omvisningar" : "rewatches")}: 0`,
      `${pKey(pm, "progress", "progress")}: ""`,
      `${pKey(pm, "cover", useSv ? "omslag" : "cover")}: "${coverVal}"`,
      `imdb: "${item.imdbUrl || ""}"`,
      `${pKey(pm, "external_file", useSv ? "extern_fil" : "external_file")}: "${extPath}"`,
      "tags:",
      `  - media/${typeYaml}`,
      "---"
    ];

    const logH = useSv ? "## 🎬 Tankar & Recension" : "## 🎬 Review & Watch Log";
    const qH = useSv ? "## 💬 Citat & Scener" : "## 💬 Memorable Quotes";
    const summaryBlock = item.summary ? `> ${item.summary}\n\n` : "";
    const reviewLine = item.review ? `\n- **Imported review**: ${item.review}\n` : "";
    let body = "";
    if (this.settings.customNoteTemplate && this.settings.customNoteTemplate.trim()) {
      body = applyTemplateTokens(this.settings.customNoteTemplate, {
        title: item.title || "Untitled", year: item.year || "", director: item.director || "", cast: item.cast || "",
        cover: coverVal ? `![[${stripWikilink(coverVal)}]]` : "", summary: item.summary ? `> ${item.summary}` : "",
        rt_critics: rtCriticsVal !== "" ? `${rtCriticsVal}%` : "", rt_audience: rtAudienceVal !== "" ? `${rtAudienceVal}%` : "",
        seasons: seasonsVal, episodes: episodesVal,
        log_heading: logH + reviewLine, quotes_heading: qH
      });
    } else {
      body = `# 🎬 ${item.title || "Untitled"}${item.year ? ` (${item.year})` : ""}\n\n${summaryBlock}${logH}${reviewLine}\n\n${qH}\n`;
    }
    return { folderPath, safeFileName, filePath, content: fmLines.join("\n") + "\n\n" + body };
  }

  async createFilmNote(item, silent = false) {
    const pre = this.buildFilmNoteData(item);
    await ensureVaultFolder(this.app, pre.folderPath);
    let file = this.app.vault.getAbstractFileByPath(pre.filePath);
    if (file) return { file, created: false };

    let finalCover = item.coverUrl || "";
    const wantLocal = item.saveCoverLocal !== undefined ? item.saveCoverLocal : this.settings.saveCoversLocally;
    if (finalCover && wantLocal && !silent && this.settings.onlineSearchEnabled !== false) {
      finalCover = await downloadCoverSafely(this.app, this.settings, finalCover, pre.safeFileName, "Attachments/Posters");
    }
    const built = this.buildFilmNoteData(item, finalCover);
    file = await this.app.vault.create(built.filePath, built.content);
    if (!silent) new Notice(`Added to WatchDeck: ${item.title}`);
    return { file, created: true };
  }

  async mirrorWatchToDailyNote(film, noteText = "") {
    if (!this.settings.mirrorToDailyNote) return;
    try {
      const file = await findOrCreateTodayDailyNote(this.app, this.settings);
      const link = `[[${film.file.basename}]]`;
      if (this.settings.dailyNoteMirrorProperties !== false) {
        const key = (this.settings.dailyNoteFilmsProp ?? "movies").trim();
        if (key) {
          await this.app.fileManager.processFrontMatter(file, (fm) => {
            let arr = Array.isArray(fm[key]) ? fm[key] : (fm[key] ? [fm[key]] : []);
            if (!arr.includes(link)) arr.push(link);
            fm[key] = arr;
          });
        }
      }
      if (this.settings.dailyNoteMirrorBody !== false) {
        const rs = Number(this.settings.ratingScale || 5);
        const entry = `- 🎬 ${link}${film.betyg ? ` *(★ ${film.betyg}/${rs})*` : ""}${noteText ? `: ${noteText}` : ""}`;
        const content = await this.app.vault.read(file);
        const h = (this.settings.dailyNoteHeading || "").trim();
        await this.app.vault.modify(file, h ? insertUnderHeading(content, [h], h, entry) : content.trimEnd() + `\n${entry}\n`);
      }
    } catch (e) { console.error("WatchDeck: Daily Note mirror error:", e); }
  }

  async importFromCsv(csvText) {
    const records = parseCsvText(csvText);
    if (!records.length) { new Notice("No valid rows found in CSV."); return; }
    let created = 0, skipped = 0;
    const rs = Number(this.settings.ratingScale || 5);
    new Notice(`Importing ${records.length} titles...`);
    for (const r of records) {
      const title = r["name"] || r["title"]; if (!title) continue;
      const pr = parseFloat(r["rating"] || r["your rating"] || "");
      const rating = !isNaN(pr) && pr > 0 ? ((r["your rating"] && rs === 5 && pr > 5) ? Math.round((pr / 2) * 2) / 2 : pr) : "";
      const watchedDate = normalizeCsvDate(r["watched date"] || r["date rated"] || r["date"] || "");
      const mt = r["title type"] ? normalizeDefKey(r["title type"], MEDIA_TYPE_DEFS, "movie") : "movie";
      const res = await this.createFilmNote({
        title, year: (r["year"] || "").replace(/[^0-9]/g, "").slice(0, 4), director: r["directors"] || r["director"] || "",
        cast: "", runtime: parseInt(r["runtime (mins)"] || "", 10) || "",
        genre: (r["genres"] || r["genre"] || "").split(",")[0].trim() || (mt === "series" ? "TV Series" : "Movie"),
        mediaTypeKey: mt, statusKey: watchedDate || rating ? "watched" : (this.settings.defaultStatus || "watchlist"),
        rating, watchedDate, imdbUrl: (r["url"] || "").includes("imdb.com") ? r["url"] : "",
        review: (r["review"] || "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim(),
        coverUrl: "", saveCoverLocal: false, fullPath: ""
      }, true);
      if (res?.created) created++; else skipped++;
    }
    new Notice(`CSV Import complete: ${created} added, ${skipped} skipped.`);
  }

  async activateView() {
    const leaves = this.app.workspace.getLeavesOfType(VIEW_TYPE_WATCHDECK);
    if (leaves.length > 0) { this.app.workspace.revealLeaf(leaves[0]); return; }
    const leaf = this.app.workspace.getLeaf("tab");
    await leaf.setViewState({ type: VIEW_TYPE_WATCHDECK, active: true });
    this.app.workspace.revealLeaf(leaf);
  }
};
