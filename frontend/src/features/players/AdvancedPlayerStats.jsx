/**
 * Advanced Player Search: one player's batting, bowling and fielding under any combination of
 * conditions (formats, venue countries and groups, home/away, opposition, years, innings, results,
 * series), shown combined, country by country, home/away/neutral, or as the full career.
 *
 * Uses the same records engine and the same FilterPanel as Records Explorer, so a split here always
 * agrees with the corresponding ranking there. State lives in the URL (player, view, filters).
 */
import { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { recordsOptions, recordsPlayer, suggestPlayers } from '../../services/api';
import { Button, EmptyState, ErrorState, PanelSkeleton, Segmented } from '../../components/ui';
import { GroupedBarChart } from '../../components/charts';
import Icon from '../../components/icons';
import {
  activeFilterCount, CoverageNotes, emptyFilters, FilterPanel, FilterSheet, fmtMetric, MetricCell, PlayerCell,
} from '../records/recordsUi';

const VIEWS = [
  { id: 'combined', label: 'Combined' }, { id: 'country', label: 'Country-wise' }, { id: 'career', label: 'Career' },
  { id: 'home', label: 'Home' }, { id: 'away', label: 'Away' }, { id: 'neutral', label: 'Neutral' },
  { id: 'opposition', label: 'By opposition' }, { id: 'year', label: 'By year' }, { id: 'season', label: 'By season' },
  { id: 'format', label: 'By format' }, { id: 'tournament', label: 'By series' }, { id: 'ground', label: 'By ground' },
  { id: 'team', label: 'By team' },
];
const GROUP_LABEL = {
  country: 'Venue country', opposition: 'Opposition', year: 'Year', season: 'Season', format: 'Format',
  tournament: 'Series / tournament', ground: 'Ground', team: 'Team', relation: 'Venue',
};
const TOTAL_VIEWS = new Set(['combined', 'career', 'home', 'away', 'neutral']);
const SORTED_BY_USE = new Set(['country', 'opposition', 'tournament', 'ground', 'team']);
const VIEW_NOTE = {
  career: 'Every match in the selected formats; other conditions are ignored.',
  home: 'Selected conditions, home venues only (venue filters are replaced by home).',
  away: 'Selected conditions, away venues only (venue filters are replaced by away).',
  neutral: 'Selected conditions, neutral venues only (venue filters are replaced by neutral).',
};
const FMT_LABEL = { T20: 'T20 franchise', ODM: 'List A', MDM: 'First-class' };
/** Axis labels: "Sydney Cricket Ground" → "Sydney Cricket…", "WACA, Perth" → "WACA". Tables keep full names. */
const shortLabel = g => { const t = String(g).split(',')[0]; return t.length > 14 ? `${t.slice(0, 13)}…` : t; };
const DISC_LABEL = { batting: 'Batting', bowling: 'Bowling', fielding: 'Fielding' };
const HEADLINE = {
  batting: ['matches', 'innings', 'runs', 'highest_score', 'batting_average', 'strike_rate', 'hundreds', 'fifties', 'ducks', 'balls'],
  bowling: ['bowl_matches', 'wickets', 'best_bowling', 'bowling_average', 'economy', 'bowling_strike_rate', 'five_wickets', 'ten_wickets'],
  fielding: ['field_matches', 'catches', 'stumpings', 'run_outs'],
};
const enc = o => { try { return btoa(unescape(encodeURIComponent(JSON.stringify(o)))).replace(/=+$/, ''); } catch { return ''; } };
const dec = s => { try { return JSON.parse(decodeURIComponent(escape(atob(s)))); } catch { return null; } };

export default function AdvancedPlayerStats() {
  const [params, setParams] = useSearchParams();
  const playerId = params.get('player') || '';
  const view = params.get('view') || 'combined';
  const filters = useMemo(() => ({ ...emptyFilters(), ...(dec(params.get('f') || '') || {}) }), [params]);
  const [draft, setDraft] = useState(filters);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [player, setPlayer] = useState(null);
  const options = useRecordsOptions(filters);
  useEffect(() => setDraft(filters), [filters]);

  const set = patch => setParams(prev => {
    const next = new URLSearchParams(prev);
    next.set('mode', 'advanced');
    Object.entries(patch).forEach(([k, v]) => (v ? next.set(k, v) : next.delete(k)));
    return next;
  }, { replace: false });

  const apply = f => { set({ f: enc(f) }); setFiltersOpen(false); };
  const dirty = JSON.stringify(draft) !== JSON.stringify(filters);
  const nFilters = activeFilterCount(filters);

  return (
    <div className="space-y-5">
      <div className="panel relative z-20 flex flex-col gap-3 p-3 lg:flex-row lg:items-center">
        <PlayerPicker value={player} onPick={p => set({ player: p.id })} />
        <div className="flex flex-wrap items-center gap-2 lg:ml-auto">
          <div className="flex flex-wrap gap-1.5">
            {['Test', 'ODI', 'T20I', 'T20'].map(fmt => (
              <button key={fmt} type="button" aria-pressed={filters.formats.length === 1 && filters.formats[0] === fmt}
                onClick={() => apply({ ...filters, formats: [fmt] })}
                className={`rounded-full border px-3 py-1 text-xs transition-colors ${filters.formats.length === 1 && filters.formats[0] === fmt ? 'border-accent/50 bg-accent-muted text-white' : 'border-line text-slate-400 hover:border-line-strong hover:text-slate-200'}`}>{FMT_LABEL[fmt] || fmt}</button>
            ))}
          </div>
          <Button size="sm" icon="filter" onClick={() => setFiltersOpen(o => !o)} aria-expanded={filtersOpen}>
            Conditions{nFilters ? <span className="num rounded-full bg-accent/20 px-1.5 text-2xs text-accent-soft">{nFilters}</span> : null}
          </Button>
        </div>
      </div>

      <FilterSheet open={filtersOpen} onClose={() => { setDraft(filters); setFiltersOpen(false); }} title="Conditions"
        footer={<>
          <Button variant="ghost" size="sm" onClick={() => setDraft({ ...emptyFilters(), formats: draft.formats, gender: draft.gender })}>Reset</Button>
          <Button variant="primary" size="sm" disabled={!dirty} onClick={() => apply(draft)}>Apply</Button>
        </>}>
        <FilterPanel value={draft} onChange={setDraft} options={options} showPlayerFilters={false} />
      </FilterSheet>

      {playerId && <ViewPicker view={view} onChange={v => set({ view: v === 'combined' ? '' : v })} />}

      {!playerId && (
        <div className="panel">
          <EmptyState icon="search" message="Choose a player to break down their statistics."
            hint="For example Virat Kohli, then Test, then Australia, England and South Africa under Conditions. Switch between combined, country-wise, career and home/away views." />
        </div>
      )}
      {playerId && <PlayerBreakdown playerId={playerId} filters={filters} view={view} showPlayer onPlayer={setPlayer} />}
    </div>
  );
}

/** Records-explorer options (countries, teams, seasons…) for the selected formats. */
export function useRecordsOptions(filters) {
  const [options, setOptions] = useState(null);
  const formatsKey = filters.formats.join(',');
  useEffect(() => {
    let live = true;
    recordsOptions({ formats: formatsKey, gender: filters.gender }).then(o => { if (live) setOptions(o); }).catch(() => {});
    return () => { live = false; };
  }, [formatsKey, filters.gender]);
  return options;
}

/** Totals (combined / career / home / away / neutral) plus a "Split by" choice. */
export function ViewPicker({ view, onChange }) {
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Segmented label="Totals" value={view} onChange={onChange} options={VIEWS.filter(v => TOTAL_VIEWS.has(v.id))} />
        <label className="flex items-center gap-2 text-2xs text-slate-500">
          Split by
          <select value={TOTAL_VIEWS.has(view) ? '' : view} onChange={e => onChange(e.target.value || 'combined')} aria-label="Split by"
            className={`h-8 rounded-full px-3 text-xs ${TOTAL_VIEWS.has(view) ? 'text-slate-400' : 'border-accent/50 text-white'}`}>
            <option value="">No split</option>
            {VIEWS.filter(v => !TOTAL_VIEWS.has(v.id)).map(v => <option key={v.id} value={v.id}>{GROUP_LABEL[v.id]}</option>)}
          </select>
        </label>
      </div>
      {VIEW_NOTE[view] && <p className="pl-1 text-2xs text-slate-500">{VIEW_NOTE[view]}</p>}
    </div>
  );
}

/** One player's batting, bowling and fielding from the records engine, for the given filters and view. */
export function PlayerBreakdown({ playerId, filters, view = 'combined', showPlayer = false, onPlayer, caption = null }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const reqKey = `${playerId}|${view}|${JSON.stringify(filters)}`;
  useEffect(() => {
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    recordsPlayer({ player_id: playerId, filters: { ...filters, player_ids: [] }, view }, ctrl.signal)
      .then(r => { setData(r); setLoading(false); onPlayer?.(r.player); })
      .catch(e => { if (e.name !== 'AbortError') { setError(e.message); setLoading(false); } });
    return () => ctrl.abort();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reqKey]);
  const rankHref = `/records?s=${enc({ metric: 'runs', filters: { ...filters, player_ids: [] } })}`;

  if (error) return <ErrorState message={error} />;
  if (!data) return loading ? <PanelSkeleton rows={6} /> : null;
  return (
    <div className={`space-y-5 transition-opacity duration-200 ${loading ? 'pointer-events-none opacity-50' : ''}`} aria-busy={loading}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        {showPlayer ? <PlayerCell player={data.player} /> : caption}
        <Link to={rankHref} className="btn btn-tertiary btn-xs"><Icon name="records" size={13} />Rank all players under these conditions</Link>
      </div>
      {['batting', 'bowling', 'fielding'].map(d => (
        <DisciplineBlock key={d} discipline={d} block={data.disciplines[d]} view={view} />
      ))}
    </div>
  );
}

function PlayerPicker({ value, onPick }) {
  const [text, setText] = useState('');
  const [list, setList] = useState([]);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const t = text.trim();
    if (t.length < 2) { setList([]); return undefined; }
    const c = new AbortController();
    const h = setTimeout(() => suggestPlayers(t, c.signal).then(r => setList((r.suggestions || []).filter(s => s.type === 'player'))).catch(() => {}), 160);
    return () => { clearTimeout(h); c.abort(); };
  }, [text]);
  return (
    <div className="relative w-full lg:max-w-md">
      <Icon name="search" size={15} className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-slate-500" />
      <input value={text} onChange={e => { setText(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)} onBlur={() => setTimeout(() => setOpen(false), 150)}
        placeholder={value ? `${value.name} — search another player` : 'Search a player (e.g. Virat Kohli)'} aria-label="Search a player"
        className="h-10 w-full rounded-full pl-10 pr-4 text-sm" />
      {open && list.length > 0 && (
        <ul className="glass-pop absolute inset-x-0 top-full z-30 mt-2 overflow-hidden rounded-2xl border border-line py-1 animate-fade-in" role="listbox">
          {list.map(p => (
            <li key={p.id}>
              <button type="button" role="option" aria-selected="false" onMouseDown={e => e.preventDefault()} onClick={() => { onPick(p); setText(''); setOpen(false); }}
                className="flex w-full items-center gap-2 px-4 py-2 text-left text-sm text-slate-200 hover:bg-white/[0.06]">
                <span className="truncate">{p.name}</span>
                <span className="ml-auto shrink-0 text-3xs text-slate-500">{[p.nationality, p.role, p.matches ? `${p.matches} matches` : null].filter(Boolean).join(' · ')}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function DisciplineBlock({ discipline, block, view }) {
  if (!block) return null;
  const rows = block.rows || [];
  const metas = Object.fromEntries(block.columns.map(c => [c.key, c]));
  const split = rows.some(r => r.group != null);
  if (!rows.length) {
    if (discipline === 'batting') return <div className="panel"><EmptyState message="No innings under these conditions." hint="Remove a condition or choose another format." /></div>;
    return null;   // bowling / fielding: nothing to show for this player here
  }
  const headline = HEADLINE[discipline].map(k => metas[k]).filter(Boolean);
  const cols = block.columns;
  const chartMetric = discipline === 'batting' ? metas.batting_average : discipline === 'bowling' ? metas.bowling_average : metas.catches;
  const countMetric = discipline === 'batting' ? metas.runs : discipline === 'bowling' ? metas.wickets : metas.dismissals;
  return (
    <section className="panel overflow-hidden">
      <header className="flex items-center justify-between gap-3 border-b border-line-soft px-4 py-3">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-white">
          <Icon name={discipline === 'batting' ? 'bat' : discipline === 'bowling' ? 'ball' : 'stumps'} size={15} className="text-accent-soft" />{DISC_LABEL[discipline]}
        </h3>
      </header>
      {!split && (
        <div className="grid grid-cols-2 gap-px bg-line-soft sm:grid-cols-5">
          {headline.map(m => (
            <div key={m.key} className="bg-surface px-4 py-3">
              <p className="text-3xs text-slate-500">{m.label}</p>
              <p className="display-num mt-0.5 text-xl"><MetricCell meta={m} value={rows[0].values[m.key]} status={rows[0].status[m.key]} /></p>
            </div>
          ))}
        </div>
      )}
      {split && (
        <div className="overflow-x-auto">
          <table className="w-full text-[13px]">
            <thead className="bg-surface-raised">
              <tr className="border-b border-line text-2xs text-slate-500">
                <th className="sticky left-0 bg-surface-raised px-3 py-2 text-left">{GROUP_LABEL[view] || 'Group'}</th>
                {cols.map(c => <th key={c.key} title={c.label} className="whitespace-nowrap px-3 py-2 text-right">{c.short}</th>)}
              </tr>
            </thead>
            <tbody>
              {rows.map(r => (
                <tr key={r.group} className="border-b border-line-soft last:border-0 hover:bg-surface-hover">
                  <td className="sticky left-0 min-w-[9rem] max-w-[15rem] bg-surface px-3 py-2 font-medium text-slate-200 sm:min-w-[12rem]">{r.group}</td>
                  {cols.map(c => <td key={c.key} className="px-3 py-2 text-right text-slate-300"><MetricCell meta={c} value={r.values[c.key]} status={r.status[c.key]} /></td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {split && rows.length >= 2 && chartMetric && countMetric && (rows.length <= 16 || SORTED_BY_USE.has(view)) && (() => {
        const shown = rows.slice(0, 16);
        return (
        <div className="border-t border-line-soft p-3">
          <GroupedBarChart title={`${countMetric.label} by ${(GROUP_LABEL[view] || view).toLowerCase()}`} height={200}
            categories={shown.map(r => shortLabel(r.group))} series={[{ name: countMetric.label, values: shown.map(r => r.values[countMetric.key]) }]}
            formatter={v => fmtMetric(countMetric, v)}
            footnote={`${rows.length > 16 ? `Top 16 of ${rows.length} by matches. ` : ''}${chartMetric.label}: ${shown.map(r => `${r.group} ${fmtMetric(chartMetric, r.values[chartMetric.key])}`).join(' · ')}`} />
        </div>
        );
      })()}
      <div className="border-t border-line-soft px-4 py-3">
        <CoverageNotes notes={block.notes.filter(n => n.level === 'warning' || discipline === 'batting')} coverage={discipline === 'batting' ? block.coverage : null} />
        {rows.some(r => Object.values(r.status).includes('incomplete')) && <p className="mt-2 text-3xs text-slate-500"><span className="text-warn">†</span> computed from the innings that record the needed fields.</p>}
      </div>
    </section>
  );
}

