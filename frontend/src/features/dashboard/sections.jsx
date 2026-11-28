/**
 * Dashboard sections below the search: database KPIs, the intelligence
 * grid, "continue where you left off" and trending records.
 * Every figure comes from the API; activity comes only from this device.
 */
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { recordsSearch } from '../../services/api';
import { MatchLink, PlayerLink, Skeleton } from '../../components/ui';
import Icon from '../../components/icons';
import { fmtInt } from '../../lib/format';
import { clearActivity, readActivity, readJson, RECORDS_HISTORY_KEY, SEARCH_HISTORY_KEY } from '../../lib/activity';
import { askUrl, recordsUrl } from '../../lib/recordsLink';
import { fmtValue } from './search/searchUi';

/* ------------------------------------------------------------ KPI strip */

export function KpiStrip({ c, yoy, lastYear, prevYear, activeCount }) {
  const items = [
    { label: 'Matches', value: fmtInt(c.total_matches), sub: lastYear ? `${fmtInt(lastYear.matches)} in ${lastYear.year}` : null, trend: yoy, trendSub: prevYear ? `vs ${prevYear.year}${lastYear?.year === new Date().getFullYear() ? ' YTD' : ''}` : null, to: '/matches' },
    { label: 'Players indexed', value: fmtInt(c.total_players), sub: 'Unique identities', to: '/players' },
    { label: 'Teams', value: fmtInt(c.total_teams), sub: 'International and franchise', to: '/teams' },
    { label: 'Competitions', value: fmtInt(c.total_tournaments), sub: activeCount ? `${activeCount} active in last 90 days` : 'Stored tournaments', to: '/tournaments' },
    { label: 'Venues', value: fmtInt(c.total_venues), sub: 'Grounds with matches', to: '/venues' },
  ];
  return (
    <section aria-label="Database overview" className="panel grid grid-cols-2 gap-px overflow-hidden bg-line-soft sm:grid-cols-5">
      {items.map((k, i) => (
        <Link key={k.label} to={k.to}
          className={`group min-w-0 bg-surface px-4 py-3 transition-colors duration-150 hover:bg-surface-raised ${i === 4 ? "col-span-2 sm:col-span-1" : ""}`}>
          <div className="flex items-center justify-between gap-2">
            <span className="truncate text-2xs font-medium text-slate-500">{k.label}</span>
            <Icon name="arrowUpRight" size={12} className="shrink-0 text-slate-600 opacity-0 transition-opacity group-hover:opacity-100" />
          </div>
          <div className="display-num mt-1 text-[22px] leading-none text-white">{k.value ?? '—'}</div>
          <div className="mt-1.5 truncate text-2xs text-slate-500">
            {k.trend != null && <span className={`num font-medium ${k.trend >= 0 ? 'text-pos' : 'text-neg'}`}>{k.trend >= 0 ? '▲' : '▼'} {Math.abs(k.trend).toFixed(0)}% {k.trendSub} · </span>}
            {k.sub}
          </div>
        </Link>
      ))}
    </section>
  );
}

/* ---------------------------------------------------- intelligence grid */

const INTELLIGENCE = [
  { to: '/players', title: 'Player Intelligence', icon: 'players', text: 'Profiles, splits and career analytics for every indexed player' },
  { to: '/records', title: 'Records Explorer', icon: 'records', text: 'Rank players under any combination of conditions' },
  { to: '/compare', title: 'Player Comparison', icon: 'compare', text: 'Side-by-side profiles, format by format' },
  { to: '/matchups', title: 'Matchups Analysis', icon: 'matchups', text: 'Batter v bowler and team v team history' },
  { to: '/matches', title: 'Match Centre', icon: 'matches', text: 'Scorecards, ball-by-ball and win probability' },
  { to: '/simulator', title: 'Match Simulator', icon: 'simulator', text: 'Simulate a match or run Monte Carlo' },
  { to: '/auction', title: 'Auction Intelligence', icon: 'auction', text: 'Player valuation and live auction rooms' },
  { to: '/scouting', title: 'Scouting', icon: 'scouting', text: 'Find players by role, profile and form' },
];

export function IntelligenceGrid() {
  return (
    <section aria-labelledby="cpi-intel">
      <SectionTitle id="cpi-intel" title="Cricket intelligence" />
      <nav className="grid grid-cols-2 gap-2 sm:gap-2.5 lg:grid-cols-4">
        {INTELLIGENCE.map(i => (
          <Link key={i.to} to={i.to} className="panel card-link group flex items-center gap-2.5 p-3 sm:items-start sm:gap-3 sm:p-3.5">
            <span className="hidden h-8 w-8 shrink-0 place-items-center rounded-[10px] bg-white/[0.06] text-slate-300 transition-colors group-hover:text-accent sm:grid"><Icon name={i.icon} size={16} /></span>
            <span className="min-w-0 flex-1">
              <span className="flex items-center justify-between gap-2 text-[13px] font-semibold tracking-[-0.01em] text-white">
                <span className="leading-tight sm:truncate">{i.title}</span>
                <Icon name="arrowRight" size={13} className="shrink-0 text-slate-600 transition-[transform,color] duration-200 group-hover:translate-x-0.5 group-hover:text-accent" />
              </span>
              <span className="mt-0.5 hidden text-2xs leading-snug text-slate-500 sm:block">{i.text}</span>
            </span>
          </Link>
        ))}
      </nav>
    </section>
  );
}

/* ------------------------------------------- continue where you left off */

const timeAgo = at => {
  const s = Math.max(0, (Date.now() - at) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  const d = Math.floor(s / 86400);
  return d === 1 ? 'yesterday' : `${d} days ago`;
};

export function ContinueSection() {
  const [tick, setTick] = useState(0);
  const players = readActivity('player');
  const legacyPlayers = readJson('cpi.players.recentPlayers', []).filter(p => p?.id && !players.some(x => x.key === p.id))
    .map(p => ({ key: p.id, label: p.name, sub: [p.nationality, p.role !== 'Unclassified' && p.role].filter(Boolean).join(' · '), href: `/players/${p.id}` }));
  const searches = [
    ...readJson(RECORDS_HISTORY_KEY, []).filter(h => h?.q).map(h => ({ key: `q|${h.q}`, label: h.q, sub: 'AI search', href: askUrl(h.q), at: h.at, icon: 'sparkle' })),
    ...readJson(SEARCH_HISTORY_KEY, []).filter(h => h?.label).map(h => ({ key: `s|${h.id}`, label: h.label, sub: 'Advanced search', at: h.at, icon: 'filter', search: h })),
  ].sort((a, b) => (b.at || 0) - (a.at || 0));

  const groups = [
    { id: 'players', title: 'Recently viewed players', icon: 'players', items: [...players, ...legacyPlayers] },
    { id: 'searches', title: 'Recent searches', icon: 'search', items: searches },
    { id: 'matchups', title: 'Matchups', icon: 'matchups', items: readActivity('matchup') },
    { id: 'comparisons', title: 'Comparisons', icon: 'compare', items: readActivity('comparison') },
    { id: 'simulations', title: 'Simulations', icon: 'simulator', items: readActivity('simulation') },
  ].filter(g => g.items.length);
  void tick;
  if (!groups.length) return null;

  const openSearch = s => {
    // Restore a structured search in the dashboard's Advanced mode.
    try {
      sessionStorage.setItem('cpi.dashboard.search.mode', JSON.stringify('advanced'));
      sessionStorage.setItem('cpi.dashboard.adv.cat', JSON.stringify(s.category));
      const all = JSON.parse(sessionStorage.getItem('cpi.dashboard.adv.filters') || '{}') || {};
      sessionStorage.setItem('cpi.dashboard.adv.filters', JSON.stringify({ ...all, [s.category]: s.filters }));
    } catch { /* storage unavailable */ }
    window.dispatchEvent(new Event('cpi:restore-search'));
    document.getElementById('cpi-search-title')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  return (
    <section aria-labelledby="cpi-continue">
      <SectionTitle id="cpi-continue" title="Continue where you left off"
        action={<button type="button" onClick={() => { clearActivity(); setTick(t => t + 1); }} className="text-2xs text-slate-500 transition-colors hover:text-slate-200">Clear activity</button>} />
      <div className="grid items-start gap-2.5 md:grid-cols-2 xl:grid-cols-[repeat(auto-fit,minmax(15rem,1fr))]">
        {groups.map(g => (
          <div key={g.id} className="panel min-w-0 p-3">
            <div className="mb-1.5 flex items-center gap-1.5 px-1 text-2xs font-medium text-slate-500"><Icon name={g.icon} size={12} />{g.title}</div>
            <ul className="space-y-0.5">
              {g.items.slice(0, 4).map(it => {
                const body = (
                  <>
                    {it.icon && <Icon name={it.icon} size={12} className="mt-0.5 shrink-0 text-slate-500" />}
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[13px] text-slate-100">{it.label}</span>
                      {(it.sub || it.at) && <span className="block truncate text-2xs text-slate-500">{[it.sub, it.at && timeAgo(it.at)].filter(Boolean).join(' · ')}</span>}
                    </span>
                  </>
                );
                return (
                  <li key={it.key}>
                    {it.search
                      ? <button type="button" onClick={() => openSearch(it.search)} className="flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-white/[0.05]">{body}</button>
                      : <Link to={it.href} className="flex items-start gap-2 rounded-lg px-2 py-1.5 transition-colors hover:bg-white/[0.05]">{body}</Link>}
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </div>
    </section>
  );
}

/* ------------------------------------------------------ trending records */

const INTL = ['Test', 'ODI', 'T20I'];
const isoDaysBefore = (iso, days) => { const d = new Date(`${iso}T00:00:00Z`); d.setUTCDate(d.getUTCDate() - days); return d.toISOString().slice(0, 10); };

/** Record queries for the trending cards, anchored to the latest data rather than today's date. */
export function trendingQueries(latestDate) {
  if (!latestDate) return [];
  const year = Number(latestDate.slice(0, 4));
  const yearAgo = isoDaysBefore(latestDate, 365);
  const q = (metric, formats, date_from, extra = {}) => ({ metric, aggregation: 'combined', filters: { formats, gender: 'male', date_from }, limit: 5, ...extra });
  return [
    { id: 'runs', title: `Most runs in ${year}`, sub: 'Men’s internationals: Test, ODI and T20I', query: q('runs', INTL, `${year}-01-01`) },
    { id: 'wickets', title: `Most wickets in ${year}`, sub: 'Men’s internationals: Test, ODI and T20I', query: q('wickets', INTL, `${year}-01-01`) },
    { id: 'scores', title: 'Highest individual scores', sub: `Men’s internationals since ${yearAgo}`, query: q('innings_score', INTL, yearAgo) },
    { id: 'figures', title: 'Best bowling figures', sub: `Men’s internationals since ${yearAgo}`, query: q('innings_figures', INTL, yearAgo) },
    { id: 'average', title: `Best Test batting averages since ${year - 4}`, sub: 'Default qualification applies', query: q('batting_average', ['Test'], `${year - 4}-01-01`) },
    { id: 'sixes', title: `Most T20 sixes in ${year}`, sub: 'T20I, franchise and domestic T20', query: q('sixes', ['T20', 'T20I'], `${year}-01-01`) },
  ];
}

function TrendingCard({ def }) {
  const [state, setState] = useState({ loading: true, result: null, error: null });
  useEffect(() => {
    let alive = true;
    recordsSearch(def.query).then(r => alive && setState({ loading: false, result: r, error: null }))
      .catch(e => alive && setState({ loading: false, result: null, error: e.message }));
    return () => { alive = false; };
  }, [JSON.stringify(def.query)]); // eslint-disable-line react-hooks/exhaustive-deps
  const r = state.result;
  const rows = (r?.rows || []).slice(0, 5);
  const fmt = r?.metric?.format;
  return (
    <article className="panel flex min-w-0 flex-col p-3.5">
      <header className="mb-2 flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="truncate text-[13px] font-semibold text-white">{def.title}</h3>
          <p className="truncate text-2xs text-slate-500">{def.sub}</p>
        </div>
        <Link to={recordsUrl(def.query)} className="btn btn-ghost btn-xs shrink-0" aria-label={`Explore ${def.title} in Records Explorer`}>Explore <Icon name="arrowRight" size={12} /></Link>
      </header>
      {state.loading ? <div className="space-y-2">{Array.from({ length: 5 }, (_, i) => <Skeleton key={i} className="h-5" />)}</div>
        : state.error ? <p className="py-4 text-center text-2xs text-slate-500">Could not load: {state.error}</p>
        : !rows.length ? <p className="py-4 text-center text-2xs text-slate-500">No qualifying records in this window.</p>
        : (
          <ol className="space-y-0.5">
            {rows.map((row, i) => (
              <li key={`${row.player?.id}-${row.match?.match_id || i}`} className="grid grid-cols-[1.25rem_1fr_auto] items-center gap-2 rounded-lg px-1 py-1">
                <span className={`num grid h-5 w-5 place-items-center rounded-full text-3xs ${i === 0 ? 'bg-gold/15 font-semibold text-gold-soft' : 'text-slate-500'}`}>{row.rank}</span>
                <span className="min-w-0">
                  <PlayerLink id={row.player?.id} name={row.player?.name} className="block truncate text-[13px]" />
                  <span className="block truncate text-3xs text-slate-500">
                    {row.match ? <>{row.match.team} v {row.match.opposition} · <MatchLink id={row.match.match_id} className="text-slate-500">{row.match.date}</MatchLink></> : (row.teams || []).slice(0, 2).join(', ')}
                  </span>
                </span>
                <span className="num text-[13px] font-semibold text-white">{fmtValue(row.metric_value, fmt)}</span>
              </li>
            ))}
          </ol>
        )}
    </article>
  );
}

export function TrendingRecords({ latestDate }) {
  const defs = trendingQueries(latestDate);
  if (!defs.length) return null;
  return (
    <section aria-labelledby="cpi-trending">
      <SectionTitle id="cpi-trending" title="Trending cricket records" subtitle={`Computed live by the records engine from matches through ${latestDate}.`}
        action={<Link to="/records" className="btn btn-ghost btn-xs">Records Explorer <Icon name="arrowRight" size={12} /></Link>} />
      <div className="grid gap-2.5 md:grid-cols-2 xl:grid-cols-3">
        {defs.map(d => <TrendingCard key={d.id} def={d} />)}
      </div>
    </section>
  );
}

/* --------------------------------------------------------------- shared */

export function SectionTitle({ id, title, subtitle, action }) {
  return (
    <div className="mb-2.5 flex flex-wrap items-end justify-between gap-x-4 gap-y-1">
      <div className="min-w-0">
        <h2 id={id} className="text-[15px] font-semibold tracking-[-0.015em] text-white">{title}</h2>
        {subtitle && <p className="mt-0.5 text-2xs text-slate-500">{subtitle}</p>}
      </div>
      {action}
    </div>
  );
}
