/**
 * Advanced (structured) search across players, teams, venues, matches,
 * competitions and records. Each category shows only the filters its existing
 * endpoint supports, and results load inline as filters change:
 *
 *   Players       GET  /players/search          (+ /players/search/options, /players/search/suggest)
 *   Teams         GET  /competition/teams       (scope: format, gender, competition, years)
 *   Venues        GET  /competition/venues      (same scope)
 *   Matches       GET  /matches
 *   Competitions  GET  /tournaments
 *   Records       POST /records/search          (+ /records/options)
 */
import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import {
  getMatches, getPlayerSearchOptions, getTeamDirectory, getTournaments, getVenueDirectory,
  recordsOptions, recordsSearch, searchPlayers, suggestPlayers,
} from '../../../services/api';
import { Badge, Select } from '../../../components/ui';
import MatchCentreLink from '../../../components/MatchCentreLink';
import Icon from '../../../components/icons';
import { FORMATS, fmtInt } from '../../../lib/format';
import { readJson, rememberSearch, SEARCH_HISTORY_KEY, writeJson } from '../../../lib/activity';
import { recordsUrl } from '../../../lib/recordsLink';
import { AnswerRows } from './AiSearch';
import { Autocomplete, FilterPill, ResultsFrame, SuggestionRow, useSessionState } from './searchUi';

const FORMAT_OPTS = FORMATS.map(f => ({ id: f.id, label: f.label }));
const GENDER_OPTS = [{ id: 'male', label: 'Men' }, { id: 'female', label: 'Women' }];
const clean = o => Object.fromEntries(Object.entries(o).filter(([, v]) => v !== '' && v !== null && v !== undefined));
const qs = o => new URLSearchParams(clean(o)).toString();
const contains = (hay, needle) => !needle || (hay || '').toLowerCase().includes(needle.trim().toLowerCase());
const yearOk = (y, from, to) => (!from || y >= Number(from)) && (!to || y <= Number(to));
const PAGE = 12;

/* Directory responses are reused across keystrokes for the same scope. */
const cache = new Map();
const cached = (key, fn) => { if (!cache.has(key)) cache.set(key, fn().catch(e => { cache.delete(key); throw e; })); return cache.get(key); };

/* ------------------------------------------------------------ categories */

const CATEGORIES = [
  { id: 'players', label: 'Players', icon: 'players' },
  { id: 'teams', label: 'Teams', icon: 'teams' },
  { id: 'venues', label: 'Venues', icon: 'venues' },
  { id: 'matches', label: 'Matches', icon: 'matches' },
  { id: 'competitions', label: 'Competitions', icon: 'tournaments' },
  { id: 'records', label: 'Records', icon: 'records' },
];

const DEFAULTS = {
  players: { q: '', format: '', gender: '', nationality: '', role: '', batting_style: '', bowling_type: '', bowling_style: '', team_id: '', competition: '', status: '', min_matches: '' },
  teams: { q: '', format: 'T20I', gender: 'male', competition: '', start_year: '', end_year: '' },
  venues: { q: '', country: '', city: '', format: 'Test', gender: 'male', min_matches: '', start_year: '', end_year: '' },
  matches: { search: '', team: '', opponent: '', format: '', gender: 'male', competition: '', venue: '', country: '', start_date: '', end_date: '', result: '' },
  competitions: { q: '', format: '', gender: '' },
  records: { metric: 'runs', format: 'Test', gender: 'male', nationality: '', where: '', relation: '', venue_id: '', tournament_id: '', date_from: '', date_to: '', minimum: '' },
};

/** Fields the user cannot "remove" (they always have a value), so no pill is shown for them. */
const REQUIRED = { teams: ['format', 'gender'], venues: ['format', 'gender'], records: ['metric', 'format', 'gender'] };
/** The free-text field that sits in the main search bar for each category. */
const PRIMARY = { players: 'q', teams: 'q', venues: 'q', matches: 'search', competitions: 'q', records: null };
const PLACEHOLDER = {
  players: 'Player name, e.g. Kohli or Root',
  teams: 'Team name, e.g. India or Mumbai Indians',
  venues: "Venue name, e.g. Lord's or Eden Gardens",
  matches: 'Team, venue or competition, e.g. Wankhede',
  competitions: 'Competition name, e.g. IPL, Ashes, World Cup',
};

const RESULT_OPTS = [{ id: 'draw', label: 'Drawn' }, { id: 'tie', label: 'Tied' }, { id: 'no result', label: 'No result' }];
const RELATION_OPTS = [{ id: 'home', label: 'Home' }, { id: 'away', label: 'Away' }, { id: 'neutral', label: 'Neutral' }];

/** Minimum-qualification field for the selected records metric. */
function thresholdFor(metric) {
  if (!metric || metric.level !== 'player') return null;
  if (metric.discipline === 'bowling') return { key: 'min_wickets', label: 'Min. wickets' };
  if (metric.discipline === 'fielding') return { key: 'min_matches', label: 'Min. matches' };
  return { key: 'min_innings', label: 'Min. innings' };
}

/* ---------------------------------------------------------- data loaders */

async function runCategory(cat, f, ctx) {
  switch (cat) {
    case 'players': {
      const d = await searchPlayers({ ...clean(f), page_size: PAGE, sort: f.q ? 'relevance' : 'matches' });
      return { rows: d.players || [], total: d.total ?? (d.players || []).length, fullUrl: `/players?${qs({ ...f, min_matches: undefined })}` };
    }
    case 'teams': {
      const scope = clean({ format: f.format, gender: f.gender, competition: f.competition, start_year: f.start_year, end_year: f.end_year });
      const d = await cached(`teams:${qs(scope)}`, () => getTeamDirectory(scope));
      const rows = (d.teams || []).filter(t => contains(t.team, f.q)).sort((a, b) => b.matches - a.matches);
      return { rows, total: rows.length, scope, fullUrl: `/teams?${qs(scope)}` };
    }
    case 'venues': {
      const scope = clean({ format: f.format, gender: f.gender, start_year: f.start_year, end_year: f.end_year });
      const d = await cached(`venues:${qs(scope)}`, () => getVenueDirectory(scope));
      const min = Number(f.min_matches) || 0;
      const rows = (d.venues || []).filter(v => contains(v.venue, f.q) && (!f.country || v.country === f.country) && contains(v.city, f.city) && v.matches >= min)
        .sort((a, b) => b.matches - a.matches);
      return { rows, total: rows.length, scope, fullUrl: `/venues?${qs(scope)}` };
    }
    case 'matches': {
      const d = await getMatches(clean({ ...f, page: 1, page_size: PAGE }));
      return { rows: d.matches || [], total: d.total ?? (d.matches || []).length, fullUrl: '/matches' };
    }
    case 'competitions': {
      const d = await cached(`tourn:${qs({ gender: f.gender, format: f.format })}`, () => getTournaments(clean({ gender: f.gender, format: f.format })));
      const rows = (d.tournaments || []).filter(t => contains(t.name, f.q)).sort((a, b) => (b.last_match || '').localeCompare(a.last_match || '') || b.matches - a.matches);
      return { rows, total: rows.length, fullUrl: '/tournaments' };
    }
    case 'records': {
      const query = buildRecordQuery(f, ctx.recordsOpts);
      const result = await recordsSearch(query);
      return { result, rows: result.rows || [], total: result.total ?? 0, fullUrl: recordsUrl(query) };
    }
    default: return { rows: [], total: 0 };
  }
}

function buildRecordQuery(f, opts) {
  const metric = opts?.metrics?.find(m => m.key === f.metric);
  const groups = new Set((opts?.groups || []).map(g => g.id));
  const filters = clean({
    formats: [f.format || 'Test'],
    gender: f.gender || 'male',
    nationality: f.nationality ? [f.nationality] : undefined,
    venue_groups: f.where && groups.has(f.where) ? [f.where] : undefined,
    venue_countries: f.where && !groups.has(f.where) ? [f.where] : undefined,
    venue_relation: f.relation ? [f.relation] : undefined,
    venue_ids: f.venue_id ? [f.venue_id] : undefined,
    tournament_ids: f.tournament_id ? [f.tournament_id] : undefined,
    date_from: f.date_from || undefined,
    date_to: f.date_to || undefined,
  });
  const th = thresholdFor(metric);
  const qualification = th && f.minimum ? { [th.key]: Number(f.minimum) } : {};
  return { metric: f.metric || 'runs', aggregation: 'combined', filters, qualification, use_default_qualification: !(th && f.minimum), limit: 10 };
}

/* ----------------------------------------------------------- result rows */

const rowCls = 'row-link grid items-center gap-x-3 px-4 py-2.5';

function Rows({ cat, data, filters }) {
  const navigate = useNavigate();
  const shown = data.rows.slice(0, PAGE);
  if (cat === 'records') {
    return data.result?.rows?.length ? <AnswerRows result={data.result} /> : null;
  }
  return (
    <ul className="divide-y divide-line-soft">
      {shown.map(r => {
        if (cat === 'players') {
          const s = r.stats || {};
          return (
            <li key={r.id}><Link to={`/players/${r.id}${filters.format ? `?format=${filters.format}` : ''}`} className={`${rowCls} grid-cols-[1fr_auto]`}>
              <span className="min-w-0">
                <span className="block truncate text-[13px] font-medium text-slate-100">{r.full_name && r.full_name !== r.name ? r.full_name : r.name}</span>
                <span className="block truncate text-2xs text-slate-500">{[r.nationality, r.role !== 'Unclassified' && r.role, (r.formats || []).join(' · ')].filter(Boolean).join(' · ')}</span>
              </span>
              <span className="num text-right text-2xs text-slate-400">
                <span className="block text-[13px] font-semibold text-white">{fmtInt(s.matches)} <span className="font-normal text-slate-500">M</span></span>
                {fmtInt(s.runs)} runs · {fmtInt(s.wickets)} wkts
              </span>
            </Link></li>
          );
        }
        if (cat === 'teams') {
          return (
            <li key={r.team_id}><Link to={`/teams/${r.team_id}?${qs(data.scope)}`} className={`${rowCls} grid-cols-[1fr_auto]`}>
              <span className="min-w-0">
                <span className="block truncate text-[13px] font-medium text-slate-100">{r.team}</span>
                <span className="block truncate text-2xs text-slate-500">Won {fmtInt(r.won)} · lost {fmtInt(r.lost)}{r.last_played ? ` · last played ${r.last_played}` : ''}</span>
              </span>
              <span className="num text-right text-2xs text-slate-400"><span className="block text-[13px] font-semibold text-white">{r.win_percentage == null ? '—' : `${r.win_percentage}%`}</span>{fmtInt(r.matches)} matches</span>
            </Link></li>
          );
        }
        if (cat === 'venues') {
          return (
            <li key={r.venue_id}><Link to={`/venues/${r.venue_id}?${qs(data.scope)}`} className={`${rowCls} grid-cols-[1fr_auto]`}>
              <span className="min-w-0">
                <span className="block truncate text-[13px] font-medium text-slate-100">{r.venue}</span>
                <span className="block truncate text-2xs text-slate-500">{[r.city, r.country].filter(Boolean).join(', ')}</span>
              </span>
              <span className="num text-right text-2xs text-slate-400"><span className="block text-[13px] font-semibold text-white">{fmtInt(r.matches)} <span className="font-normal text-slate-500">M</span></span>{r.average_first_innings ? `1st inns avg ${Math.round(r.average_first_innings)}` : ''}</span>
            </Link></li>
          );
        }
        if (cat === 'matches') {
          const res = r.winner ? `${r.winner} won${r.result_margin_runs ? ` by ${r.result_margin_runs} runs` : r.result_margin_wickets ? ` by ${r.result_margin_wickets} wkts` : ''}` : (r.result_type ? r.result_type[0].toUpperCase() + r.result_type.slice(1) : 'No result recorded');
          return (
            <li key={r.id}><MatchCentreLink matchId={r.id} className="!no-underline">
              <div className={`${rowCls} grid-cols-[4.5rem_1fr_auto]`}>
                <span className="num text-2xs text-slate-500">{r.start_date}</span>
                <span className="min-w-0">
                  <span className="block truncate text-[13px] text-slate-100">{r.team1} <span className="text-slate-600">v</span> {r.team2}</span>
                  <span className="block truncate text-2xs text-slate-500">{[r.competition, r.venue?.split(',')[0]].filter(Boolean).join(' · ')}</span>
                </span>
                <span className="flex flex-col items-end gap-1"><span className="hidden max-w-[14rem] truncate text-2xs text-slate-400 sm:block">{res}</span><Badge>{r.match_format}</Badge></span>
              </div>
            </MatchCentreLink></li>
          );
        }
        // competitions
        return (
          <li key={`${r.name}|${r.format}|${r.gender}`}>
            <button type="button" onClick={() => navigate(`/tournaments?gender=${r.gender}&tournament=${encodeURIComponent(`${r.name}|${r.format}|${r.gender}`)}`)} className={`${rowCls} w-full grid-cols-[1fr_auto] text-left`}>
              <span className="min-w-0">
                <span className="block truncate text-[13px] font-medium text-slate-100">{r.name}</span>
                <span className="block truncate text-2xs text-slate-500">{r.format}{r.gender === 'female' ? ' · Women' : ''} · {r.seasons?.length || 0} seasons · {r.first_match?.slice(0, 4)}–{r.last_match?.slice(0, 4)}</span>
              </span>
              <span className="num text-right text-[13px] font-semibold text-white">{fmtInt(r.matches)} <span className="text-2xs font-normal text-slate-500">M</span></span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

/* ------------------------------------------------------------- component */

export default function AdvancedSearch() {
  const [cat, setCat] = useSessionState('cpi.dashboard.adv.cat', 'players');
  const [all, setAll] = useSessionState('cpi.dashboard.adv.filters', DEFAULTS);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [panelOpen, setPanelOpen] = useState(false);
  const [recent, setRecent] = useState(() => readJson(SEARCH_HISTORY_KEY, []));
  const [playerOpts, setPlayerOpts] = useState(null);
  const [recordsOpts, setRecordsOpts] = useState(null);
  const [tournaments, setTournaments] = useState([]);
  const [venueList, setVenueList] = useState([]);
  const navigate = useNavigate();
  const reqId = useRef(0);
  const tabsRef = useRef(null);
  // Keep the selected category visible in the horizontally scrolling strip (phones).
  useEffect(() => {
    const strip = tabsRef.current;
    const el = strip?.querySelector('[aria-selected="true"]');
    if (strip && el && (el.offsetLeft < strip.scrollLeft || el.offsetLeft + el.offsetWidth > strip.scrollLeft + strip.clientWidth)) {
      strip.scrollLeft = el.offsetLeft - 8;
    }
  }, [cat]);

  const f = { ...DEFAULTS[cat], ...(all?.[cat] || {}) };
  const set = (k, v) => setAll(prev => ({ ...prev, [cat]: { ...DEFAULTS[cat], ...(prev?.[cat] || {}), [k]: v } }));
  const clearAll = () => setAll(prev => ({ ...prev, [cat]: DEFAULTS[cat] }));

  /* Option lists, loaded for the categories that need them. */
  useEffect(() => {
    if (cat !== 'players') return;
    getPlayerSearchOptions(clean({ format: f.format, gender: f.gender })).then(setPlayerOpts).catch(() => {});
  }, [cat, f.format, f.gender]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if ((cat === 'records' || cat === 'matches') && !recordsOpts) recordsOptions().then(setRecordsOpts).catch(() => {});
  }, [cat]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (cat !== 'teams' && cat !== 'matches') return;
    const scope = cat === 'teams' ? clean({ gender: f.gender, format: f.format }) : {};
    cached(`tourn:${qs(scope)}`, () => getTournaments(scope)).then(d => setTournaments(d.tournaments || [])).catch(() => {});
  }, [cat, f.gender, f.format]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (cat !== 'records') return;
    const scope = { format: f.format || 'Test', gender: f.gender || 'male' };
    cached(`venues:${qs(scope)}`, () => getVenueDirectory(scope)).then(d => setVenueList(d.venues || [])).catch(() => {});
  }, [cat, f.format, f.gender]); // eslint-disable-line react-hooks/exhaustive-deps

  /* Results follow the filters (debounced); stale responses are dropped. */
  const key = `${cat}|${JSON.stringify(f)}|${cat === 'records' ? Boolean(recordsOpts) : ''}`;
  useEffect(() => {
    if (cat === 'records' && !recordsOpts) return undefined;
    const id = ++reqId.current;
    setLoading(true); setError(null);
    const t = setTimeout(() => {
      runCategory(cat, f, { recordsOpts })
        .then(d => { if (id === reqId.current) setData({ ...d, cat }); })
        .catch(e => { if (id === reqId.current) { setError(e.message || 'Search failed'); setData(null); } })
        .finally(() => { if (id === reqId.current) setLoading(false); });
    }, 320);
    return () => clearTimeout(t);
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps

  /* Labels for pills and the recent-search summary. */
  const metric = recordsOpts?.metrics?.find(m => m.key === f.metric);
  const threshold = thresholdFor(metric);
  const labelOf = (k, v) => {
    const find = (list, idKey = 'id', labelKey = 'label') => list?.find(o => String(o[idKey]) === String(v))?.[labelKey];
    if (k === 'format') return find(FORMAT_OPTS) || v;
    if (k === 'gender') return find(GENDER_OPTS) || v;
    if (k === 'team_id') return find(playerOpts?.teams, 'value', 'label') || v;
    if (k === 'metric') return metric?.label || v;
    if (k === 'venue_id') return find(venueList, 'venue_id', 'venue') || 'Selected ground';
    if (k === 'tournament_id') return find(recordsOpts?.tournaments, 'id', 'name') || v;
    if (k === 'where') return find(recordsOpts?.groups) || v;
    if (k === 'result') return find(RESULT_OPTS) || v;
    if (k === 'relation') return find(RELATION_OPTS) || v;
    return v;
  };
  const FIELD_LABEL = {
    q: 'Name', search: 'Search', format: 'Format', gender: 'Gender', nationality: 'Nationality', role: 'Role', batting_style: 'Batting',
    bowling_type: 'Bowling type', bowling_style: 'Bowling style', team_id: 'Team', competition: 'Competition', status: 'Status',
    min_matches: 'Min. matches', start_year: 'From', end_year: 'To', country: 'Country', city: 'City', team: 'Team', opponent: 'Opponent',
    venue: 'Venue', start_date: 'From', end_date: 'To', result: 'Result', metric: 'Statistic', where: 'Played in', relation: 'Home/away',
    venue_id: 'Ground', tournament_id: 'Competition', date_from: 'From', date_to: 'To', minimum: threshold?.label || 'Minimum',
  };
  const pills = Object.entries(f).filter(([k, v]) => v !== '' && !(REQUIRED[cat] || []).includes(k) && !(k === 'minimum' && !threshold));
  const summary = () => {
    const req = (REQUIRED[cat] || []).map(k => labelOf(k, f[k]));
    const rest = pills.map(([k, v]) => (k === PRIMARY[cat] ? `“${v}”` : `${FIELD_LABEL[k]}: ${labelOf(k, v)}`));
    return [CATEGORIES.find(c => c.id === cat)?.label, ...req, ...rest].join(' · ');
  };
  const save = () => setRecent(rememberSearch({ category: cat, label: summary(), filters: f }));

  /* Category-specific filter fields. */
  const sel = (k, options, placeholder = 'Any', cls = '') => (
    <Field label={FIELD_LABEL[k]} className={cls}><Select value={f[k]} onChange={v => set(k, v)} options={options || []} placeholder={placeholder === null ? undefined : placeholder} className="w-full" /></Field>
  );
  const num = (k, placeholder = '', cls = '') => (
    <Field label={FIELD_LABEL[k]} className={cls}><input type="number" min="0" inputMode="numeric" value={f[k]} onChange={e => set(k, e.target.value)} placeholder={placeholder} className="h-9 w-full px-3.5 text-[13px]" /></Field>
  );
  const date = k => <Field label={FIELD_LABEL[k]}><input type="date" value={f[k]} onChange={e => set(k, e.target.value)} className="h-9 w-full px-3.5 text-[13px]" /></Field>;
  const text = (k, placeholder) => <Field label={FIELD_LABEL[k]}><input type="text" value={f[k]} onChange={e => set(k, e.target.value)} placeholder={placeholder} className="h-9 w-full px-3.5 text-[13px]" /></Field>;
  const teamAuto = k => (
    <Field label={FIELD_LABEL[k]}>
      <Autocomplete value={f[k]} onChange={v => set(k, v)} onPick={it => set(k, it.label)} ariaLabel={FIELD_LABEL[k]} placeholder="Any team"
        fetchItems={(q, signal) => suggestPlayers(q, signal).then(d => (d.suggestions || []).filter(s => s.type === 'team').map(s => ({ key: s.id, label: s.name, sub: s.gender === 'female' ? 'Women' : undefined, icon: 'teams' })))} />
    </Field>
  );
  const opt = list => (list || []).map(o => ({ id: o.value, label: o.label || o.value }));
  const nationals = (recordsOpts?.teams || []).filter(t => t.national).map(t => t.name);
  const whereOpts = [...(recordsOpts?.groups || []).map(g => ({ id: g.id, label: `${g.label} (group)` })), ...(recordsOpts?.countries || []).map(c => ({ id: c.name, label: c.name }))];
  const [allVenueCountries, setAllVenueCountries] = useState([]);
  useEffect(() => {
    if (cat !== 'venues') return;
    const scope = clean({ format: f.format, gender: f.gender, start_year: f.start_year, end_year: f.end_year });
    cached(`venues:${qs(scope)}`, () => getVenueDirectory(scope)).then(d => setAllVenueCountries([...new Set((d.venues || []).map(v => v.country).filter(Boolean))].sort())).catch(() => {});
  }, [cat, f.format, f.gender, f.start_year, f.end_year]); // eslint-disable-line react-hooks/exhaustive-deps

  const fields = {
    players: <>
      {sel('format', FORMAT_OPTS, 'All formats')}
      {sel('gender', GENDER_OPTS, 'All')}
      {sel('nationality', opt(playerOpts?.nationalities))}
      {sel('role', opt(playerOpts?.roles))}
      {sel('batting_style', opt(playerOpts?.batting_styles))}
      {sel('bowling_type', opt(playerOpts?.bowling_types))}
      {sel('bowling_style', opt(playerOpts?.bowling_styles))}
      {sel('team_id', opt(playerOpts?.teams))}
      {sel('competition', opt(playerOpts?.competitions))}
      {sel('status', [{ id: 'active', label: 'Active (last 12 months)' }, { id: 'inactive', label: 'Inactive' }])}
      {num('min_matches', 'e.g. 20')}
    </>,
    teams: <>
      {sel('format', FORMAT_OPTS, null)}
      {sel('gender', GENDER_OPTS, null)}
      {sel('competition', [...new Set(tournaments.map(t => t.name))].map(n => ({ id: n, label: n })))}
      {num('start_year', 'Year')}
      {num('end_year', 'Year')}
    </>,
    venues: <>
      {sel('format', FORMAT_OPTS, null)}
      {sel('gender', GENDER_OPTS, null)}
      {sel('country', allVenueCountries.map(c => ({ id: c, label: c })))}
      {text('city', 'Any city')}
      {num('min_matches', 'e.g. 10')}
      {num('start_year', 'Year')}
      {num('end_year', 'Year')}
    </>,
    matches: <>
      {teamAuto('team')}
      {teamAuto('opponent')}
      {sel('format', FORMAT_OPTS, 'All formats')}
      {sel('gender', GENDER_OPTS, 'All')}
      {sel('competition', [...new Set(tournaments.map(t => t.name))].sort().map(n => ({ id: n, label: n })))}
      {text('venue', 'Any venue')}
      {sel('country', (recordsOpts?.countries || []).map(c => ({ id: c.name, label: c.name })))}
      {date('start_date')}
      {date('end_date')}
      {sel('result', RESULT_OPTS, 'Any result')}
    </>,
    competitions: <>
      {sel('format', FORMAT_OPTS, 'All formats')}
      {sel('gender', GENDER_OPTS, 'All')}
    </>,
    records: <>
      <Field label="Statistic" className="sm:col-span-2">
        <select value={f.metric} onChange={e => set('metric', e.target.value)} className="h-9 w-full text-[13px]">
          {['batting', 'bowling', 'fielding'].map(d => (
            <optgroup key={d} label={d[0].toUpperCase() + d.slice(1)}>
              {(recordsOpts?.metrics || []).filter(m => m.discipline === d && m.kind !== 'text').map(m => <option key={m.key} value={m.key}>{m.label}</option>)}
            </optgroup>
          ))}
          {!recordsOpts && <option value="runs">Runs</option>}
        </select>
      </Field>
      {sel('format', (recordsOpts?.formats || FORMAT_OPTS).map(x => ({ id: x.id, label: x.label })), null)}
      {sel('gender', GENDER_OPTS, null)}
      {sel('nationality', nationals.map(n => ({ id: n, label: n })), 'Any country')}
      {sel('where', whereOpts, 'Anywhere')}
      {sel('relation', RELATION_OPTS, 'Any')}
      {sel('venue_id', venueList.map(v => ({ id: v.venue_id, label: `${v.venue}${v.city ? `, ${v.city}` : ''}` })), 'Any ground')}
      {sel('tournament_id', (recordsOpts?.tournaments || []).map(t => ({ id: t.id, label: t.name })), 'Any competition')}
      {date('date_from')}
      {date('date_to')}
      {threshold && num('minimum', 'Default')}
    </>,
  };

  const primaryKey = PRIMARY[cat];
  const filterCount = pills.filter(([k]) => k !== primaryKey).length;
  const recentItems = recent.slice(0, 5).map(r => ({ key: r.id, label: r.label, entry: r, icon: CATEGORIES.find(c => c.id === r.category)?.icon }));

  return (
    <div>
      <div ref={tabsRef} className="scrollbar-none relative -mx-1 mb-3 flex gap-1 overflow-x-auto px-1" role="tablist" aria-label="Search category">
        {CATEGORIES.map(c => (
          <button key={c.id} type="button" role="tab" aria-selected={cat === c.id} onClick={() => { setCat(c.id); setData(null); }}
            className={`inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full px-3.5 text-[13px] transition-colors duration-150 ${cat === c.id ? 'bg-white/[0.09] font-medium text-white shadow-[inset_0_0_0_0.5px_rgb(var(--line-strong))]' : 'text-slate-400 hover:bg-white/[0.05] hover:text-slate-100'}`}>
            <Icon name={c.icon} size={14} className={cat === c.id ? 'text-accent' : 'text-slate-500'} />{c.label}
          </button>
        ))}
      </div>

      <form onSubmit={e => { e.preventDefault(); save(); }} className="flex flex-col gap-2 sm:flex-row">
        {primaryKey ? (
          <div className="relative min-w-0 flex-1">
            <Icon name="search" size={16} className="pointer-events-none absolute left-4 top-1/2 z-[1] -translate-y-1/2 text-slate-500" />
            {cat === 'players' || cat === 'teams' ? (
              <Autocomplete value={f[primaryKey]} onChange={v => set(primaryKey, v)} ariaLabel={PLACEHOLDER[cat]} placeholder={PLACEHOLDER[cat]} inputClassName="!h-12 !pl-11 !text-[15px]"
                onPick={it => { if (it.href) navigate(it.href); else set(primaryKey, it.label); }}
                fetchItems={(q, signal) => suggestPlayers(q, signal).then(d => (d.suggestions || [])
                  .filter(s => s.type === (cat === 'players' ? 'player' : 'team'))
                  .map(s => ({ key: s.id, label: s.full_name && s.full_name !== s.name ? s.full_name : s.name, sub: [s.nationality, s.role !== 'Unclassified' && s.role, s.gender === 'female' && 'Women'].filter(Boolean).join(' · '), meta: s.matches ? `${s.matches} M` : undefined, icon: cat === 'players' ? 'players' : 'teams', href: cat === 'players' ? `/players/${s.id}` : undefined })))} />
            ) : (
              <input type="search" value={f[primaryKey]} onChange={e => set(primaryKey, e.target.value)} aria-label={PLACEHOLDER[cat]} placeholder={PLACEHOLDER[cat]} className="h-12 w-full pl-11 pr-4 text-[15px]" />
            )}
          </div>
        ) : (
          <div className="flex min-w-0 flex-1 items-center gap-2 rounded-full border border-line bg-surface-sunken px-4 text-[13px] text-slate-400 h-12">
            <Icon name="records" size={16} className="shrink-0 text-slate-500" />
            <span className="truncate">Rank players by <span className="font-medium text-slate-100">{metric?.label || 'Runs'}</span> in {labelOf('format', f.format)} cricket. Combine the filters below.</span>
          </div>
        )}
        <div className="flex gap-2">
          <button type="button" onClick={() => setPanelOpen(o => !o)} aria-expanded={panelOpen} className="btn btn-secondary h-12 flex-1 px-4 md:hidden">
            <Icon name="filter" size={15} />Filters{filterCount ? <span className="num rounded-full bg-accent px-1.5 text-3xs text-on-accent">{filterCount}</span> : null}
          </button>
          <button type="submit" className="btn btn-primary h-12 flex-1 px-6 text-[14px] sm:flex-none"><Icon name="search" size={15} />Search</button>
        </div>
      </form>

      <div className={`${panelOpen ? 'grid' : 'hidden'} mt-3 grid-cols-2 gap-x-3 gap-y-2.5 rounded-2xl border border-line-soft bg-surface-sunken/40 p-3 md:grid md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6`}>
        {fields[cat]}
      </div>

      {(pills.length > 0 || recentItems.length > 0) && (
        <div className="mt-3 flex flex-wrap items-start justify-between gap-3">
          {pills.length > 0 ? (
            <div className="flex min-w-0 flex-wrap items-center gap-1.5">
              {pills.map(([k, v]) => <FilterPill key={k} label={FIELD_LABEL[k]} value={labelOf(k, v)} onRemove={() => set(k, '')} />)}
              <button type="button" onClick={clearAll} className="h-7 rounded-full px-2.5 text-xs text-slate-500 transition-colors hover:text-slate-100">Clear all</button>
            </div>
          ) : (
            <SuggestionRow title="Recent searches" items={recentItems}
              onPick={it => { setCat(it.entry.category); setAll(prev => ({ ...prev, [it.entry.category]: { ...DEFAULTS[it.entry.category], ...it.entry.filters } })); }}
              onClear={() => { writeJson(SEARCH_HISTORY_KEY, []); setRecent([]); }} />
          )}
        </div>
      )}

      {error && <p role="alert" className="mt-3 rounded-xl border border-neg/30 bg-neg/[0.08] px-3.5 py-2.5 text-[13px] text-neg-soft">{error}</p>}

      {data && data.cat === cat && (
        <div className={`transition-opacity duration-200 ${loading ? 'opacity-60' : ''}`}>
          <ResultsFrame title={cat === 'records' ? (data.result?.metric?.label || 'Records') : CATEGORIES.find(c => c.id === cat)?.label}
            meta={`${fmtInt(data.total)} ${data.total === 1 ? 'result' : 'results'}${data.total > PAGE && cat !== 'records' ? ` · showing ${PAGE}` : ''}`}
            action={data.fullUrl && <Link to={data.fullUrl} onClick={save} className="btn btn-ghost btn-xs">{cat === 'records' ? 'Open in Records Explorer' : 'Open full page'} <Icon name="arrowRight" size={12} /></Link>}>
            {data.rows.length ? <Rows cat={cat} data={data} filters={f} />
              : <p className="px-4 py-6 text-center text-[13px] text-slate-500">Nothing matches these filters. Remove one to widen the search.</p>}
          </ResultsFrame>
        </div>
      )}
      {!data && loading && <div className="mt-4 h-40 animate-pulse rounded-2xl border border-line bg-surface" aria-label="Loading results" />}
    </div>
  );
}

function Field({ label, children, className = '' }) {
  return (
    <label className={`flex min-w-0 flex-col gap-1 ${className}`}>
      <span className="pl-1 text-2xs font-medium text-slate-500">{label}</span>
      {children}
    </label>
  );
}
