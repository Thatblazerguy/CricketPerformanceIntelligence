/**
 * Recent activity on this device, for the dashboard's "Continue where you left off".
 *
 * Only real actions are recorded (a profile opened, a comparison loaded, a
 * matchup analysed, a simulation run). Nothing is inferred or seeded, so an
 * empty list stays empty. Stored in localStorage like CPI's other recents.
 */
const KEY = 'cpi.activity.v1';
const MAX_PER_KIND = 6;

/** Kinds kept here. Records questions keep using the Records Explorer's own history key. */
export const ACTIVITY_KINDS = ['player', 'comparison', 'matchup', 'simulation'];

function readAll() {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) || '[]');
    return Array.isArray(v) ? v.filter(x => x && ACTIVITY_KINDS.includes(x.kind) && x.href) : [];
  } catch { return []; }
}

/**
 * Record one action. `key` identifies the thing (player id, the comparison's ids...),
 * so repeating an action moves it to the top instead of duplicating it.
 */
export function recordActivity(kind, { key, label, sub = '', href }) {
  if (!ACTIVITY_KINDS.includes(kind) || !key || !label || !href) return;
  const all = readAll().filter(x => !(x.kind === kind && x.key === key));
  const next = [{ kind, key, label, sub, href, at: Date.now() }, ...all];
  const counts = {};
  const trimmed = next.filter(x => (counts[x.kind] = (counts[x.kind] || 0) + 1) <= MAX_PER_KIND);
  try { localStorage.setItem(KEY, JSON.stringify(trimmed)); } catch { /* storage unavailable */ }
}

export function readActivity(kind) {
  const all = readAll();
  return kind ? all.filter(x => x.kind === kind) : all;
}

export function clearActivity() {
  try { localStorage.removeItem(KEY); } catch { /* storage unavailable */ }
}

/* ------------------------------------------------ search history (dashboard) */

/** AI questions share the Records Explorer's history, so both places show the same list. */
export const RECORDS_HISTORY_KEY = 'cpi.records.history';
/** Structured searches run from the dashboard. */
export const SEARCH_HISTORY_KEY = 'cpi.search.recent';

export const readJson = (k, d) => { try { const v = JSON.parse(localStorage.getItem(k) || 'null'); return v ?? d; } catch { return d; } };
export const writeJson = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* storage unavailable */ } };

export function rememberQuestion(q) {
  const t = (q || '').trim();
  if (!t) return readJson(RECORDS_HISTORY_KEY, []);
  const history = readJson(RECORDS_HISTORY_KEY, []);
  const next = [{ q: t, at: Date.now() }, ...history.filter(h => h?.q && h.q.toLowerCase() !== t.toLowerCase())].slice(0, 12);
  writeJson(RECORDS_HISTORY_KEY, next);
  return next;
}

/** `entry`: { category, label, filters } — label is the human summary shown in the list. */
export function rememberSearch(entry) {
  if (!entry?.label) return readJson(SEARCH_HISTORY_KEY, []);
  const list = readJson(SEARCH_HISTORY_KEY, []);
  const id = `${entry.category}|${JSON.stringify(entry.filters)}`;
  const next = [{ ...entry, id, at: Date.now() }, ...list.filter(x => x?.id !== id)].slice(0, 10);
  writeJson(SEARCH_HISTORY_KEY, next);
  return next;
}
