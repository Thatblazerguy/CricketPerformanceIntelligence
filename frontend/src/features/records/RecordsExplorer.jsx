/**
 * Records Explorer: ask a cricket records question in plain English, see exactly how it was read,
 * edit any part of that reading, and rank players from CPI's ball-by-ball and scorecard data.
 *
 * The question is interpreted server-side by a deterministic parser into a structured query; every
 * statistic comes from the records engine (the same one behind Advanced Player Search). The current
 * question / edited query live in the URL so results can be shared and survive reloads.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { recordsAsk, recordsCsv, recordsInterpret, recordsOptions, recordsSearch } from '../../services/api';
import { Button, EmptyState, ErrorState, PageHeader, PanelSkeleton, Segmented } from '../../components/ui';
import { BarChart, GroupedBarChart } from '../../components/charts';
import Icon from '../../components/icons';
import {
  activeFilterCount, ColumnPicker, CoverageNotes, emptyFilters, FilterPanel, FilterSheet, fmtMetric,
  InningsRecordTable, MetricCell, PlayerCell, queryChips, RankingTable,
} from './recordsUi';
import RecordsChat from './RecordsChat';

const HISTORY_KEY = 'cpi.records.history';
const COLUMNS_KEY = 'cpi.records.columns';
const readJson = (k, d) => { try { const v = JSON.parse(localStorage.getItem(k) || 'null'); return v ?? d; } catch { return d; } };
const writeJson = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* storage unavailable */ } };
const encodeQuery = q => { try { return btoa(unescape(encodeURIComponent(JSON.stringify(q)))).replace(/=+$/, ''); } catch { return ''; } };
const decodeQuery = s => { try { return JSON.parse(decodeURIComponent(escape(atob(s)))); } catch { return null; } };

const SPLITS = [
  { id: 'venue_country', label: 'Host country' }, { id: 'venue_relation', label: 'Home / away' },
  { id: 'opposition', label: 'Opposition' }, { id: 'year', label: 'Year' }, { id: 'season', label: 'Season' },
  { id: 'tournament', label: 'Series' }, { id: 'ground', label: 'Ground' }, { id: 'team', label: 'Team' },
  { id: 'format', label: 'Format' },
];
const VIEWS = [
  { id: 'overall', label: 'Overall figures' }, { id: 'innings', label: 'Innings by innings' },
  { id: 'match', label: 'Match totals' }, { id: 'split', label: 'Split' },
];
const DEFAULT_METRIC = { batting: 'runs', bowling: 'wickets', fielding: 'dismissals' };
const LIST_METRIC = { innings: { batting: 'innings_score', bowling: 'innings_figures' }, match: { batting: 'match_runs', bowling: 'match_figures' } };

/** Which Statsguru-style "view format" a query is in. */
function viewOf(query, metricMeta) {
  const level = metricMeta?.level || 'player';
  if (level === 'innings') return 'innings';
  if (level === 'match') return 'match';
  return query.aggregation === 'split' ? 'split' : 'overall';
}

/** Patch that moves a query to another view format, keeping its discipline and filters. */
function viewPatch(view, query, discipline) {
  const onePlayer = (query.filters?.player_ids || []).length === 1;
  if (view === 'innings' || view === 'match') {
    const metric = LIST_METRIC[view][discipline === 'bowling' ? 'bowling' : 'batting'];
    return { metric, aggregation: 'combined', order_by: onePlayer ? 'date' : 'value', sort_dir: onePlayer ? 'asc' : null };
  }
  // Leaving an innings / match list goes back to the discipline's headline career statistic.
  const isList = Object.values(LIST_METRIC).some(m => Object.values(m).includes(query.metric));
  const playerMetric = isList ? DEFAULT_METRIC[discipline] : query.metric;
  return { metric: playerMetric, order_by: 'value', sort_dir: null, aggregation: view === 'split' ? 'split' : 'combined' };
}
const SPLIT_LABEL = Object.fromEntries(SPLITS.map(s => [s.id, s.label]));
const DISCIPLINES = [{ id: 'batting', label: 'Batting' }, { id: 'bowling', label: 'Bowling' }, { id: 'fielding', label: 'Fielding' }];

export default function RecordsExplorer() {
  const [params, setParams] = useSearchParams();
  const [question, setQuestion] = useState(params.get('q') || '');
  const [interpretation, setInterpretation] = useState(null);   // last successful or failed reading
  const [query, setQuery] = useState(null);                     // structured query being edited
  const [ranQuery, setRanQuery] = useState(null);               // query behind the current results
  const [result, setResult] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [options, setOptions] = useState(null);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [history, setHistory] = useState(() => readJson(HISTORY_KEY, []));
  const [columnsByDiscipline, setColumnsByDiscipline] = useState(() => readJson(COLUMNS_KEY, {}));
  const [selected, setSelected] = useState([]);
  const ctrl = useRef(null);
  const retry = useRef(null);   // the last action, so "Try again" repeats what actually failed

  const dirty = query && ranQuery && JSON.stringify(query) !== JSON.stringify(ranQuery);
  const canRun = Boolean(query) && (!ranQuery || dirty);
  const optionFormats = (query?.filters?.formats || ['Test']).join(',');
  const gender = query?.filters?.gender || 'male';

  useEffect(() => {
    let live = true;
    recordsOptions({ formats: optionFormats, gender }).then(o => { if (live) setOptions(o); }).catch(() => {});
    return () => { live = false; };
  }, [optionFormats, gender]);

  const remember = q => {
    const t = q.trim();
    if (!t) return;
    const next = [{ q: t, at: Date.now() }, ...history.filter(h => h.q.toLowerCase() !== t.toLowerCase())].slice(0, 12);
    setHistory(next);
    writeJson(HISTORY_KEY, next);
  };

  const begin = () => { ctrl.current?.abort(); ctrl.current = new AbortController(); setLoading(true); setError(null); return ctrl.current.signal; };

  const ask = useCallback(async (text, { push = true } = {}) => {
    const t = (text ?? question).trim();
    if (!t) return;
    const signal = begin();
    retry.current = () => ask(t, { push });
    setQuestion(t);
    // A new question replaces the previous reading straight away, so a failure can't leave
    // the old chips and results on screen as if they belonged to this question.
    setInterpretation(null); setResult(null); setQuery(null); setRanQuery(null);
    try {
      const res = await recordsAsk(t, signal);
      setInterpretation(res.interpretation);
      setSelected([]);
      if (res.interpretation.ok) {
        setQuery(res.interpretation.query);
        setRanQuery(res.interpretation.query);
        setResult(res.result);
        remember(t);
      } else {
        setResult(null);
      }
      if (push) setParams({ q: t }, { replace: false });
    } catch (e) {
      if (e.name !== 'AbortError') setError(e.message);
    } finally {
      setLoading(false);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [question, history]);

  const runQuery = useCallback(async (q, { push = true } = {}) => {
    const signal = begin();
    retry.current = () => runQuery(q, { push });
    try {
      const res = await recordsSearch(q, signal);
      setQuery(q);
      setRanQuery(q);
      setResult(res);
      if (push) setParams({ ...(question ? { q: question } : {}), s: encodeQuery(q) }, { replace: false });
    } catch (e) {
      if (e.name !== 'AbortError') setError(e.message);
    } finally {
      setLoading(false);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [question]);

  // Restore from the URL (shared links, back/forward).
  const urlKey = params.toString();
  useEffect(() => {
    const s = params.get('s');
    const q = params.get('q');
    if (s) {
      const decoded = decodeQuery(s);
      if (decoded && JSON.stringify(decoded) !== JSON.stringify(ranQuery)) {
        if (q) setQuestion(q);
        runQuery(decoded, { push: false });
      }
    } else if (q && q !== interpretation?.question) {
      ask(q, { push: false });
    } else if (!q && !s && result) {
      setResult(null); setInterpretation(null); setQuery(null); setRanQuery(null); setQuestion('');
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlKey]);

  const editQuery = patch => setQuery(q => ({ ...(q || { metric: 'runs', filters: emptyFilters() }), ...patch }));
  // Build a search from filters alone, starting from the current one (or a blank Test batting ranking).
  const openBuilder = () => {
    if (!query) {
      setError(null);
      setQuery({ metric: 'runs', sort_dir: null, aggregation: 'combined', filters: { ...emptyFilters(), formats: ['Test'], gender: 'male' } });
    }
    setFiltersOpen(true);
  };
  const discipline = result?.discipline || (query ? options?.metrics?.find(m => m.key === query.metric)?.discipline : null) || 'batting';
  const columnMetas = useMemo(() => {
    const all = options?.all_columns?.[discipline] || [];
    const metas = Object.fromEntries((options?.metrics || []).map(m => [m.key, m]));
    return all.map(k => metas[k]).filter(Boolean);
  }, [options, discipline]);
  const columns = columnsByDiscipline[discipline] || options?.default_columns?.[discipline] || result?.columns?.map(c => c.key) || [];
  const setColumns = cols => { const next = { ...columnsByDiscipline, [discipline]: cols }; setColumnsByDiscipline(next); writeJson(COLUMNS_KEY, next); };

  const toggleSelect = p => setSelected(s => (s.includes(p.id) ? s.filter(x => x !== p.id) : s.length >= 4 ? s : [...s, p.id]));

  const hasResults = Boolean(result);
  const chatMode = params.get('mode') === 'chat';
  const setMode = m => setParams(m === 'chat' ? { mode: 'chat' } : (question ? { q: question } : {}), { replace: false });
  // Chat answers open here as an ordinary, fully editable search.
  const openFromChat = (q, text) => {
    setQuestion(text || '');
    setInterpretation(null);
    setParams({ ...(text ? { q: text } : {}), s: encodeQuery(q) }, { replace: false });
  };
  const modeSwitch = (
    <Segmented label="Mode" value={chatMode ? 'chat' : 'search'} onChange={setMode}
      options={[{ id: 'search', label: 'Search & filters' }, { id: 'chat', label: 'Ask the assistant' }]} />
  );
  if (chatMode) {
    return (
      <div className="space-y-6">
        <PageHeader eyebrow="Players" title="Records Explorer" actions={modeSwitch}
          subtitle="Ask anything, however loosely, and follow up. A local model rephrases your question; every figure is calculated from CPI's match data." />
        <RecordsChat onOpenSearch={openFromChat} />
      </div>
    );
  }
  return (
    <div className="space-y-6">
      <PageHeader eyebrow="Players" title="Records Explorer" actions={modeSwitch}
        subtitle="Ask a cricket records question. Every ranking is calculated from CPI's match data, and you can see and change how your question was read." />

      <SearchHero question={question} setQuestion={setQuestion} onAsk={ask} history={history} loading={loading}
        onClearHistory={() => { setHistory([]); writeJson(HISTORY_KEY, []); }} popular={options?.popular || []} />

      <div className="-mt-3 flex flex-wrap items-center gap-x-2 gap-y-1 px-2 text-2xs text-slate-500">
        <span>Prefer to pick everything yourself?</span>
        <button type="button" onClick={openBuilder} className="inline-flex items-center gap-1 font-medium text-accent-soft hover:text-white">
          <Icon name="filter" size={12} />Build a custom search
        </button>
      </div>

      {(interpretation || (query && ranQuery)) && (
        <Interpretation interpretation={interpretation} query={ranQuery} pending={query} options={options}
          activeFilters={activeFilterCount(query?.filters)} onOpenFilters={() => setFiltersOpen(true)}
          onRun={() => runQuery(query)} dirty={dirty} loading={loading} />
      )}

      {query && (
        <FilterSheet open={filtersOpen} onClose={() => setFiltersOpen(false)} title={ranQuery ? 'Filters' : 'Custom search'}
          footer={<>
            <Button variant="ghost" size="sm" onClick={() => editQuery({ filters: { ...emptyFilters(), formats: query.filters.formats, gender: query.filters.gender } })}>Reset</Button>
            <Button variant="primary" size="sm" disabled={!canRun || loading} onClick={() => { runQuery({ ...query, offset: 0 }); setFiltersOpen(false); }}>
              {ranQuery ? 'Update results' : 'Show results'}
            </Button>
          </>}>
          <StatisticPicker query={query} options={options} onChange={editQuery} />
          <FilterPanel value={query.filters} onChange={filters => editQuery({ filters })} options={options}
            qualification={query.qualification} onQualification={qualification => editQuery({ qualification })} />
        </FilterSheet>
      )}

      {error && <ErrorState message={error} onRetry={() => retry.current?.()} />}

      {!hasResults && !loading && !interpretation && <PopularSearches popular={options?.popular || []} onPick={ask} history={history} />}
      {loading && !hasResults && <PanelSkeleton rows={8} />}

      {hasResults && query && (
        <div className={`space-y-5 transition-opacity duration-200 ${loading ? 'pointer-events-none opacity-50' : ''}`} aria-busy={loading}>
          <ResultsToolbar result={result} query={query} options={options} discipline={discipline}
            onChange={patch => runQuery({ ...query, ...patch, offset: 0 })}
            columns={columns} columnMetas={columnMetas} setColumns={setColumns}
            selected={selected} onExport={() => recordsCsv(ranQuery).catch(e => setError(e.message))} />
          <CoverageNotes notes={result.notes} coverage={result.coverage} />
          <Results result={result} columns={columns} allColumns={columnMetas} selected={selected} onSelect={toggleSelect} query={ranQuery}
            onMore={() => runQuery({ ...ranQuery, limit: Math.min(500, (ranQuery.limit || 50) + 100) })} />
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ search */

function SearchHero({ question, setQuestion, onAsk, history, loading, onClearHistory, popular }) {
  const [focus, setFocus] = useState(false);
  const [preview, setPreview] = useState(null);
  const [active, setActive] = useState(-1);
  const wrap = useRef(null);
  const text = question.trim();

  // Live reading of the question as the user types (no statistics are run until they submit).
  useEffect(() => {
    if (text.length < 6) { setPreview(null); return undefined; }
    const c = new AbortController();
    const t = setTimeout(() => recordsInterpret(text, c.signal).then(setPreview).catch(() => {}), 350);
    return () => { clearTimeout(t); c.abort(); };
  }, [text]);

  useEffect(() => {
    const onDoc = e => { if (wrap.current && !wrap.current.contains(e.target)) setFocus(false); };
    document.addEventListener('mousedown', onDoc);
    return () => document.removeEventListener('mousedown', onDoc);
  }, []);

  const suggestions = useMemo(() => {
    const t = text.toLowerCase();
    const h = history.map(x => ({ q: x.q, kind: 'recent' }));
    const p = popular.map(x => ({ q: x.question, kind: 'popular' }));
    const all = [...h, ...p.filter(x => !h.some(y => y.q.toLowerCase() === x.q.toLowerCase()))];
    return (t ? all.filter(x => x.q.toLowerCase().includes(t) && x.q.toLowerCase() !== t) : all).slice(0, 8);
  }, [text, history, popular]);

  const submit = q => { setFocus(false); setActive(-1); onAsk(q); };
  const onKey = e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setFocus(true); setActive(a => Math.min(suggestions.length - 1, a + 1)); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(a => Math.max(-1, a - 1)); }
    else if (e.key === 'Enter') { e.preventDefault(); submit(active >= 0 ? suggestions[active].q : question); }
    else if (e.key === 'Escape') setFocus(false);
  };
  const open = focus && (suggestions.length > 0 || preview);

  return (
    <div ref={wrap} className="relative z-30">
      <div className="panel-hero relative overflow-hidden rounded-[28px] border border-line p-2 shadow-card"
        style={{ backgroundImage: 'radial-gradient(120% 140% at 0% 0%, rgb(var(--accent) / 0.12), transparent 55%), radial-gradient(90% 120% at 100% 100%, rgb(var(--electric) / 0.08), transparent 60%)' }}>
        <form onSubmit={e => { e.preventDefault(); submit(question); }} className="flex items-center gap-2" role="search">
          <Icon name="search" size={18} className="ml-3 shrink-0 text-slate-400" />
          <input value={question} onChange={e => { setQuestion(e.target.value); setFocus(true); setActive(-1); }} onFocus={() => setFocus(true)} onKeyDown={onKey}
            placeholder="Most Test hundreds by Indians in SENA countries"
            aria-label="Ask a records question" aria-autocomplete="list" aria-expanded={Boolean(open)}
            className="h-12 min-w-0 flex-1 !border-0 !bg-transparent px-1 text-[15px] text-white !shadow-none !ring-0 placeholder:text-slate-500 sm:text-base" />
          {question && <button type="button" onClick={() => { setQuestion(''); setPreview(null); }} className="btn btn-ghost btn-icon btn-sm" aria-label="Clear"><Icon name="close" size={14} /></button>}
          <Button type="submit" variant="primary" disabled={!text || loading} className="h-11 shrink-0 rounded-full px-5">{loading ? 'Searching…' : 'Search'}</Button>
        </form>
      </div>
      {open && (
        <div className="glass-pop absolute inset-x-0 top-full mt-2 overflow-hidden rounded-[22px] border border-line animate-fade-in" role="listbox">
          {preview && (
            <div className="border-b border-line-soft px-4 py-3">
              <p className="eyebrow mb-1.5">{preview.ok ? 'Reading your question as' : 'Not understood yet'}</p>
              {preview.ok ? <ChipRow chips={preview.chips} /> : <p className="text-xs text-slate-400">{preview.error} {preview.hint}</p>}
            </div>
          )}
          {suggestions.length > 0 && (
            <ul className="max-h-80 overflow-y-auto py-1.5">
              {suggestions.map((s, i) => (
                <li key={s.kind + s.q}>
                  <button type="button" role="option" aria-selected={i === active} onMouseEnter={() => setActive(i)} onClick={() => submit(s.q)}
                    className={`flex w-full items-center gap-3 px-4 py-2 text-left text-sm ${i === active ? 'bg-white/[0.06] text-white' : 'text-slate-300'}`}>
                    <Icon name={s.kind === 'recent' ? 'refresh' : 'sparkle'} size={13} className="shrink-0 text-slate-500" />
                    <span className="truncate">{s.q}</span>
                    <span className="ml-auto shrink-0 text-3xs text-slate-500">{s.kind === 'recent' ? 'Recent' : 'Popular'}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {history.length > 0 && !text && (
            <div className="border-t border-line-soft px-4 py-2 text-right">
              <button type="button" onClick={onClearHistory} className="text-3xs font-medium text-slate-500 hover:text-slate-200">Clear search history</button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function ChipRow({ chips = [], onClick }) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {chips.map((c, i) => (
        <button key={`${c.field}-${i}`} type="button" onClick={onClick} disabled={!onClick}
          className={`chip ${c.source === 'default' ? 'border-dashed text-slate-400' : ''} ${onClick ? 'hover:border-line-strong hover:text-white' : 'cursor-default'}`}
          title={c.source === 'default' ? 'Default — not in your question' : undefined}>
          <span className="text-slate-500">{c.label}</span>{c.value}
        </button>
      ))}
    </div>
  );
}

/** What to rank: discipline, statistic and order. Shown at the top of the filter sheet. */
function StatisticPicker({ query, options, onChange }) {
  const all = options?.metrics || [];
  const current = all.find(m => m.key === query.metric);
  const discipline = current?.discipline || 'batting';
  const metrics = all.filter(m => m.discipline === discipline);
  const groups = [
    { level: 'player', label: 'Career totals and rates' },
    { level: 'innings', label: 'Best single innings' },
    { level: 'match', label: 'Best single match' },
  ].map(g => ({ ...g, items: metrics.filter(m => (m.level || 'player') === g.level) })).filter(g => g.items.length);
  const pick = key => {
    const m = all.find(x => x.key === key);
    onChange({ metric: key, sort_dir: null, ...(m && m.level && m.level !== 'player' ? { aggregation: 'combined' } : {}) });
  };
  const lowerBetter = current && current.higher_is_better === false;
  const dir = query.sort_dir || (lowerBetter ? 'asc' : 'desc');
  return (
    <section className="mb-5 space-y-3 border-b border-line-soft pb-5">
      <p className="eyebrow">Rank players by</p>
      <Segmented size="xs" label="Discipline" value={discipline} options={DISCIPLINES}
        onChange={d => pick(d === 'batting' ? 'runs' : d === 'bowling' ? 'wickets' : 'dismissals')} />
      <div className="flex flex-wrap items-center gap-2">
        <select value={query.metric} onChange={e => pick(e.target.value)} className="h-9 min-w-0 flex-1 px-3 text-sm" aria-label="Statistic">
          {groups.map(g => (
            <optgroup key={g.level} label={g.label}>
              {g.items.map(m => <option key={m.key} value={m.key}>{m.label}</option>)}
            </optgroup>
          ))}
        </select>
        {(current?.level || 'player') === 'player' && (
          <button type="button" className="btn btn-secondary btn-xs h-9" onClick={() => onChange({ sort_dir: dir === 'desc' ? 'asc' : 'desc' })}>
            {dir === 'desc' ? (lowerBetter ? 'Worst first' : 'Highest first') : (lowerBetter ? 'Best first' : 'Lowest first')}
          </button>
        )}
      </div>
      <ViewFormat query={query} metricMeta={current} discipline={discipline} onChange={onChange} />
    </section>
  );
}

/** Statsguru's "view format": overall figures, innings list, match totals, or split by a grouping. */
function ViewFormat({ query, metricMeta, discipline, onChange }) {
  const view = viewOf(query, metricMeta);
  const listed = view === 'innings' || view === 'match';
  return (
    <div className="space-y-2">
      <p className="eyebrow">View format</p>
      <div className="flex flex-wrap gap-1.5">
        {VIEWS.map(v => {
          const disabled = discipline === 'fielding' && (v.id === 'innings' || v.id === 'match');
          return (
            <button key={v.id} type="button" disabled={disabled} aria-pressed={view === v.id}
              title={disabled ? 'Fielding is only available as overall or split figures' : undefined}
              onClick={() => onChange(viewPatch(v.id, query, discipline))}
              className={`rounded-full border px-3 py-1 text-xs transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${view === v.id ? 'border-accent/50 bg-accent-muted text-white' : 'border-line text-slate-400 hover:border-line-strong hover:text-slate-200'}`}>
              {v.label}
            </button>
          );
        })}
      </div>
      {view === 'split' && (
        <select value={query.split_by || 'venue_country'} onChange={e => onChange({ split_by: e.target.value })} className="h-8 px-3 text-xs" aria-label="Split by">
          {SPLITS.map(sp => <option key={sp.id} value={sp.id}>by {sp.label.toLowerCase()}</option>)}
        </select>
      )}
      {listed && (
        <Segmented size="xs" label="Order" value={query.order_by === 'date' ? `date-${query.sort_dir === 'desc' ? 'desc' : 'asc'}` : 'value'}
          onChange={v => onChange(v === 'value' ? { order_by: 'value', sort_dir: null } : { order_by: 'date', sort_dir: v.endsWith('desc') ? 'desc' : 'asc' })}
          options={[{ id: 'value', label: 'Best first' }, { id: 'date-asc', label: 'Oldest first' }, { id: 'date-desc', label: 'Newest first' }]} />
      )}
    </div>
  );
}

function Interpretation({ interpretation, query, pending, options, onOpenFilters, onRun, dirty, loading, activeFilters }) {
  if (!interpretation) {
    // A search built from filters, with no question behind it.
    return (
      <div className="glass rounded-[24px] border border-line px-4 py-3.5 sm:px-5">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
          <div className="min-w-0 space-y-2">
            <p className="eyebrow">{dirty ? 'Custom search (edited)' : 'Custom search'}</p>
            <ChipRow chips={queryChips(dirty ? pending : query, options)} onClick={onOpenFilters} />
            {dirty && <p className="text-2xs font-medium text-warn-soft">Filters changed. The results below are from the previous filters until you update.</p>}
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <Button size="sm" icon="filter" onClick={onOpenFilters}>
              Edit filters{activeFilters ? <span className="num rounded-full bg-accent/20 px-1.5 text-2xs text-accent-soft">{activeFilters}</span> : null}
            </Button>
            {dirty && <Button size="sm" variant="primary" onClick={onRun} disabled={loading}>Update results</Button>}
          </div>
        </div>
      </div>
    );
  }
  if (!interpretation.ok) {
    return (
      <div className="panel flex flex-col gap-3 p-5 sm:flex-row sm:items-start">
        <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-warn/10 text-warn"><Icon name="alert" size={16} /></span>
        <div className="space-y-2">
          <p className="text-sm font-medium text-white">{interpretation.error}</p>
          <p className="text-xs text-slate-400">{interpretation.hint}</p>
          {interpretation.chips?.length > 0 && <div><p className="eyebrow mb-1.5">Understood so far</p><ChipRow chips={interpretation.chips} /></div>}
          {interpretation.ignored?.length > 0 && <p className="text-2xs text-slate-500">Couldn't use: {interpretation.ignored.map(w => `“${w}”`).join(', ')}</p>}
        </div>
      </div>
    );
  }
  const editedNote = dirty ? 'Filters changed. The results below are from the previous filters until you update.' : null;
  const edited = query && JSON.stringify(query) !== JSON.stringify(interpretation.query);
  const chips = edited ? queryChips(dirty ? pending : query, options) : interpretation.chips;
  return (
    <div className="glass rounded-[24px] border border-line px-4 py-3.5 sm:px-5">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
        <div className="min-w-0 space-y-2">
          <p className="eyebrow">{edited || dirty ? 'Current filters (edited)' : 'Interpreted as'}</p>
          <ChipRow chips={dirty && !edited ? queryChips(pending, options) : chips} onClick={onOpenFilters} />
          {!edited && !dirty && interpretation.warnings?.map(w => <p key={w} className="flex gap-1.5 text-2xs text-slate-400"><Icon name="info" size={12} className="mt-0.5 shrink-0" />{w}</p>)}
          {editedNote && <p className="text-2xs font-medium text-warn-soft">{editedNote}</p>}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Button size="sm" icon="filter" onClick={onOpenFilters}>
            Edit filters{activeFilters ? <span className="num rounded-full bg-accent/20 px-1.5 text-2xs text-accent-soft">{activeFilters}</span> : null}
          </Button>
          {dirty && <Button size="sm" variant="primary" onClick={onRun} disabled={loading}>Update results</Button>}
        </div>
      </div>
    </div>
  );
}

function PopularSearches({ popular, onPick, history }) {
  const tags = [...new Set(popular.map(p => p.tag))];
  return (
    <div className="space-y-6">
      <section>
        <h2 className="mb-3 text-sm font-semibold text-white">Popular records</h2>
        <div className="grid gap-2.5 sm:grid-cols-2 xl:grid-cols-3">
          {popular.map(p => (
            <button key={p.question} type="button" onClick={() => onPick(p.question)}
              className="card-link group flex items-center gap-3 rounded-[20px] border border-line bg-surface px-4 py-3 text-left shadow-card transition-colors hover:border-line-strong">
              <span className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-accent/10 text-accent-soft">
                <Icon name={p.tag === 'Bowling' ? 'ball' : p.tag === 'Fielding' ? 'stumps' : 'bat'} size={15} />
              </span>
              <span className="min-w-0 flex-1 text-sm text-slate-200">{p.question}</span>
              <Icon name="arrowRight" size={14} className="shrink-0 text-slate-600 transition-transform group-hover:translate-x-0.5 group-hover:text-slate-300" />
            </button>
          ))}
        </div>
        {tags.length > 0 && <p className="mt-3 text-2xs text-slate-500">Rankings are worked out from match records when you open them; nothing here is pre-written.</p>}
      </section>
      {history.length > 0 && (
        <section>
          <h2 className="mb-3 text-sm font-semibold text-white">Your recent searches</h2>
          <div className="flex flex-wrap gap-2">
            {history.slice(0, 8).map(h => <button key={h.q} type="button" className="chip hover:border-line-strong hover:text-white" onClick={() => onPick(h.q)}><Icon name="refresh" size={11} />{h.q}</button>)}
          </div>
        </section>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ results */

function ResultsToolbar({ result, query, options, discipline, onChange, columns, columnMetas, setColumns, selected, onExport }) {
  const metrics = (options?.metrics || []).filter(m => m.discipline === discipline);
  const playerLevel = result.kind === 'player';
  const total = result.total ?? 0;
  const metric = result.metric;
  const lowerBetter = !metric.higher_is_better;
  const dir = result.sort_dir;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="eyebrow">{playerLevel ? 'Ranking' : result.order_by === 'date' ? (metric.level === 'match' ? 'Match by match' : 'Innings by innings') : metric.level === 'match' ? 'Single-match records' : 'Single-innings records'}</p>
          <h2 className="text-xl font-semibold tracking-tight text-white">{metric.label}</h2>
          <p className="text-2xs text-slate-500">
            <span className="num text-slate-300">{total.toLocaleString()}</span> {playerLevel ? (total === 1 ? 'player' : 'players') : 'entries'}
            {Object.keys(result.qualification || {}).length > 0 && <> · minimum {Object.entries(result.qualification).map(([k, v]) => `${v} ${k.replace('min_', '')}`).join(', ')}</>}
            {result.excluded_by_qualification > 0 && <> · {result.excluded_by_qualification.toLocaleString()} below the threshold hidden</>}
            {result.elapsed_ms != null && <> · {result.cached ? 'cached' : `${result.elapsed_ms} ms`}</>}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Segmented size="xs" label="Discipline" value={discipline} options={DISCIPLINES}
            onChange={d => onChange({ metric: d === 'batting' ? 'runs' : d === 'bowling' ? 'wickets' : 'dismissals', sort_dir: null, aggregation: 'combined' })} />
          <label className="flex items-center gap-1.5 text-2xs text-slate-500">
            <span className="hidden sm:inline">Rank by</span>
            <select value={query.metric} onChange={e => onChange({ metric: e.target.value, sort_dir: null, ...(['innings', 'match'].includes(options?.metrics?.find(m => m.key === e.target.value)?.level) ? { aggregation: 'combined' } : {}) })}
              className="h-8 px-3 text-xs" aria-label="Rank by">
              {metrics.map(m => <option key={m.key} value={m.key}>{m.label}</option>)}
            </select>
          </label>
          {playerLevel && (
            <button type="button" className="btn btn-secondary btn-xs h-8" onClick={() => onChange({ sort_dir: dir === 'desc' ? 'asc' : 'desc' })}>
              {dir === 'desc' ? (lowerBetter ? 'Worst first' : 'Highest first') : (lowerBetter ? 'Best first' : 'Lowest first')}
            </button>
          )}
        </div>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        {playerLevel ? (
          <div className="flex flex-wrap items-center gap-2">
            <Segmented size="xs" label="Aggregation" value={query.aggregation} onChange={a => onChange({ aggregation: a })}
              options={[{ id: 'combined', label: 'Combined' }, { id: 'split', label: 'Split' }, { id: 'comparison', label: 'Comparison' }]} />
            {query.aggregation !== 'combined' && (
              <select value={query.split_by} onChange={e => onChange({ split_by: e.target.value })} className="h-7 px-2.5 text-2xs" aria-label="Split by">
                {SPLITS.map(s => <option key={s.id} value={s.id}>by {s.label.toLowerCase()}</option>)}
              </select>
            )}
          </div>
        ) : (
          <Segmented size="xs" label="Order" value={query.order_by === 'date' ? `date-${query.sort_dir === 'desc' ? 'desc' : 'asc'}` : 'value'}
            onChange={v => onChange(v === 'value' ? { order_by: 'value', sort_dir: null } : { order_by: 'date', sort_dir: v.endsWith('desc') ? 'desc' : 'asc' })}
            options={[{ id: 'value', label: 'Best first' }, { id: 'date-asc', label: 'Oldest first' }, { id: 'date-desc', label: 'Newest first' }]} />
        )}
        <div className="flex items-center gap-2">
          {playerLevel && selected.length >= 2 && (
            <Link to={`/compare?players=${selected.join(',')}`} className="btn btn-tertiary btn-xs"><Icon name="compare" size={13} />Compare {selected.length}</Link>
          )}
          {playerLevel && <ColumnPicker all={columnMetas} value={columns} onChange={setColumns} metricKey={metric.key} />}
          <Button size="xs" icon="download" onClick={onExport}>CSV</Button>
        </div>
      </div>
    </div>
  );
}

function Results({ result, columns, allColumns, selected, onSelect, query, onMore }) {
  if (result.kind !== 'player') {
    return (
      <div className="space-y-3">
        <InningsRecordTable result={result} />
        <MoreButton shown={result.rows.length} total={result.total} onMore={onMore} />
      </div>
    );
  }
  if (query.aggregation === 'split') {
    if (!result.groups?.length) return <div className="panel"><EmptyState message="No players meet these conditions." hint="Loosen a filter or the minimum qualification." /></div>;
    return (
      <div className="space-y-5">
        {result.groups.map(g => (
          <section key={g.group} className="space-y-2">
            <h3 className="flex items-baseline gap-2 text-sm font-semibold text-white">{groupName(g.group, query.split_by)}<span className="num text-2xs font-normal text-slate-500">{g.total} players</span></h3>
            <RankingTable result={{ ...result, rows: g.rows }} columns={columns} allColumns={allColumns} pageSize={10} selected={selected} onSelect={onSelect} />
          </section>
        ))}
      </div>
    );
  }
  if (query.aggregation === 'comparison') return <ComparisonView result={result} query={query} />;
  if (!result.rows.length) return <div className="panel"><EmptyState message="No players meet these conditions." hint="Loosen a filter or the minimum qualification." /></div>;
  const chartData = (result.chart || []).slice(0, 12);
  return (
    <div className="space-y-5">
      <Podium rows={result.rows.slice(0, 3)} metric={result.metric} />
      <div className="panel p-3 sm:p-4">
        <RankingTable result={result} columns={columns} allColumns={allColumns} selected={selected} onSelect={onSelect} />
        <MoreButton shown={result.rows.length} total={result.total} onMore={onMore} />
      </div>
      {chartData.length > 2 && (
        <BarChart title={`${result.metric.label}: top ${chartData.length}`} data={chartData} labelKey="label" valueKey="value"
          formatter={v => fmtMetric(result.metric, v)} footnote="Bars show the ranked statistic for the players above." />
      )}
    </div>
  );
}

const groupName = (g, split) => (split === 'venue_relation' ? ({ home: 'Home', away: 'Away', neutral: 'Neutral', unclassified: 'Unclassified' }[g] || g) : g);

function MoreButton({ shown, total, onMore }) {
  if (!total || shown >= total || shown >= 500) return null;
  return (
    <div className="pt-3 text-center">
      <Button size="sm" onClick={onMore}>Load more <span className="num text-slate-500">({shown.toLocaleString()} of {total.toLocaleString()})</span></Button>
    </div>
  );
}

function Podium({ rows, metric }) {
  if (rows.length < 1) return null;
  return (
    <div className="grid gap-3 sm:grid-cols-3">
      {rows.map((r, i) => (
        <div key={r.player.id} className={`panel relative overflow-hidden p-4 ${i === 0 ? 'sm:order-none' : ''}`}
          style={i === 0 ? { backgroundImage: 'linear-gradient(135deg, rgb(var(--gold) / 0.10), transparent 60%)' } : undefined}>
          <div className="flex items-start justify-between gap-3">
            <PlayerCell player={r.player} flags={r.flags} />
            <span className={`num grid h-7 w-7 shrink-0 place-items-center rounded-full text-xs font-semibold ${i === 0 ? 'bg-gold/20 text-gold-soft' : 'bg-white/[0.06] text-slate-400'}`}>{r.tied ? '=' : ''}{r.rank}</span>
          </div>
          <p className="display-num mt-3 text-3xl"><MetricCell meta={metric} value={r.metric_value} status={r.status[metric.key]} /></p>
          <p className="text-2xs text-slate-500">{metric.label}{r.values.innings != null ? ` · ${r.values.innings} inns` : r.values.bowl_innings != null ? ` · ${r.values.bowl_innings} inns` : ''}</p>
        </div>
      ))}
    </div>
  );
}

function ComparisonView({ result, query }) {
  const groups = result.groups_list || [];
  const top = result.rows.slice(0, 15);
  const metric = result.metric;
  if (!top.length) return <div className="panel"><EmptyState message="No players meet these conditions." /></div>;
  const chartPlayers = top.slice(0, 5);
  return (
    <div className="space-y-5">
      {groups.length > 0 && groups.length <= 16 && (
        <GroupedBarChart title={`${metric.label} by ${SPLIT_LABEL[query.split_by].toLowerCase()}`} subtitle="Top five on the combined ranking"
          categories={groups.map(g => groupName(g, query.split_by))}
          series={chartPlayers.map(r => ({ name: r.player.name, values: groups.map(g => r.by_group?.[g]?.value ?? null) }))}
          formatter={v => fmtMetric(metric, v)} />
      )}
      <div className="panel overflow-x-auto p-0">
        <table className="w-full text-[13px]">
          <thead className="bg-surface-raised">
            <tr className="border-b border-line text-2xs text-slate-500">
              <th className="px-3 py-2 text-right">#</th>
              <th className="px-3 py-2 text-left">Player</th>
              <th className="bg-accent/[0.06] px-3 py-2 text-right text-accent-soft">All</th>
              {groups.map(g => <th key={g} className="whitespace-nowrap px-3 py-2 text-right">{groupName(g, query.split_by)}</th>)}
            </tr>
          </thead>
          <tbody>
            {top.map(r => (
              <tr key={r.player.id} className="border-b border-line-soft last:border-0 hover:bg-surface-hover">
                <td className="num px-3 py-2 text-right text-slate-500">{r.rank}</td>
                <td className="px-3 py-2"><PlayerCell player={r.player} flags={r.flags} /></td>
                <td className="bg-accent/[0.06] px-3 py-2 text-right"><MetricCell meta={metric} value={r.metric_value} status={r.status[metric.key]} strong /></td>
                {groups.map(g => (
                  <td key={g} className="px-3 py-2 text-right text-slate-300">
                    {r.by_group?.[g] ? <MetricCell meta={metric} value={r.by_group[g].value} status={r.by_group[g].status} /> : <span className="text-slate-600">—</span>}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-2xs text-slate-500">Players are chosen by the combined ranking; each column shows the same statistic for that group alone (no minimum applied per group).</p>
    </div>
  );
}
