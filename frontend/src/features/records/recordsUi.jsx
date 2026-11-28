/**
 * Shared building blocks for Records Explorer and Advanced Player Search.
 * Both features edit the same structured query (backend `RecordQuery.filters`) with the same
 * FilterPanel, so a filter means exactly the same thing in both places. No statistic is computed
 * here; values are formatted only.
 */
import { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router-dom';
import Icon from '../../components/icons';
import { Avatar, Badge, DataTable, Segmented } from '../../components/ui';
import { DASH } from '../../lib/format';

export const FORMAT_OPTIONS = [
  { id: 'Test', label: 'Test', group: 'International' },
  { id: 'ODI', label: 'ODI', group: 'International' },
  { id: 'T20I', label: 'T20I', group: 'International' },
  { id: 'T20', label: 'T20 franchise', group: 'Domestic' },
  { id: 'ODM', label: 'One-day domestic', group: 'Domestic' },
  { id: 'MDM', label: 'First-class', group: 'Domestic' },
];
const RESULTS = [{ id: 'won', label: 'Won' }, { id: 'lost', label: 'Lost' }, { id: 'drawn', label: 'Drawn' }, { id: 'tied', label: 'Tied' }, { id: 'no_result', label: 'No result' }];
const ROLES = [{ id: 'batter', label: 'Batters' }, { id: 'bowler', label: 'Bowlers' }, { id: 'all_rounder', label: 'All-rounders' }, { id: 'wicketkeeper', label: 'Wicketkeepers' }];
const RELATIONS = [{ id: 'home', label: 'Home' }, { id: 'away', label: 'Away' }, { id: 'neutral', label: 'Neutral' }];
const TOURNAMENT_SIZES = [{ id: 'two', label: '2-team series' }, { id: 'three_four', label: '3–4 teams' }, { id: 'five_plus', label: '5+ teams' }];
const POSITION_PRESETS = [{ label: 'Openers', from: 1, to: 2 }, { label: 'Top order', from: 1, to: 3 }, { label: 'Middle order', from: 4, to: 7 }, { label: 'Lower order', from: 8, to: 11 }];

export const emptyFilters = () => ({
  formats: ['Test'], gender: 'male', nationality: [], exclude_nationality: [], teams: [], opposition: [], venue_countries: [], venue_groups: [],
  venue_relation: [], venue_ids: [], tournament_ids: [], tournament_query: null, date_from: null, date_to: null,
  innings_numbers: [], results: [], player_ids: [], roles: [], bowling_types: [], batting_hands: [], status: null,
  debut_from: null, debut_to: null, age_from: null, age_to: null,
  toss: null, bat_first: null, seasons: [], tournament_sizes: [], involving_player_ids: [], career_match: [],
  batting_position_from: null, batting_position_to: null, runs_from: null, runs_to: null, dismissed: null, dismissal_types: [],
});

const yearOf = d => (d ? Number(String(d).slice(0, 4)) : '');
const toggle = (list, id) => (list.includes(id) ? list.filter(x => x !== id) : [...list, id]);

/** Number of user-set filters (format and gender always have a value and are not counted). */
export function activeFilterCount(f) {
  if (!f) return 0;
  const lists = ['nationality', 'exclude_nationality', 'teams', 'opposition', 'venue_countries', 'venue_groups', 'venue_relation', 'tournament_ids',
    'innings_numbers', 'results', 'roles', 'bowling_types', 'batting_hands', 'seasons', 'tournament_sizes', 'career_match',
    'dismissal_types', 'involving_player_ids'];
  return lists.reduce((n, k) => n + ((f[k] || []).length ? 1 : 0), 0)
    + ['tournament_query', 'date_from', 'date_to', 'status', 'debut_from', 'debut_to', 'toss', 'bat_first', 'dismissed'].filter(k => f[k]).length
    + ((f.age_from != null || f.age_to != null) ? 1 : 0)
    + ((f.batting_position_from || f.batting_position_to) ? 1 : 0)
    + ((f.runs_from != null || f.runs_to != null) ? 1 : 0);
}

/* ------------------------------------------------------------------ value formatting */

export function fmtMetric(meta, v) {
  if (v === null || v === undefined || v === '') return DASH;
  const f = meta?.format;
  if (typeof v === 'string') return v;
  if (f === 'dec2') return Number(v).toFixed(2);
  if (f === 'dec1') return Number(v).toFixed(1);
  if (f === 'pct') return `${Number(v).toFixed(1)}%`;
  return Number(v).toLocaleString();
}

const STATUS_HINT = {
  incomplete: 'Some innings in scope do not record the fields this needs; computed from the innings that do.',
  unavailable: 'Not recorded in the sources for these innings.',
};

export function MetricCell({ meta, value, status, strong }) {
  const text = fmtMetric(meta, value);
  return (
    <span className={`num inline-flex items-center gap-1 ${strong ? 'font-semibold text-white' : ''}`} title={STATUS_HINT[status]}>
      {text}
      {status === 'incomplete' && <span className="text-warn" aria-label="incomplete">†</span>}
    </span>
  );
}

/* ------------------------------------------------------------------ pills */

export function Pill({ active, onClick, children, title, size = 'sm' }) {
  return (
    <button type="button" onClick={onClick} aria-pressed={active} title={title}
      className={`shrink-0 whitespace-nowrap rounded-full border transition-[background-color,border-color,color] duration-150 ${size === 'xs' ? 'px-2.5 py-0.5 text-2xs' : 'px-3 py-1 text-xs'} ${active ? 'border-accent/50 bg-accent-muted text-white' : 'border-line text-slate-400 hover:border-line-strong hover:text-slate-200'}`}>
      {children}
    </button>
  );
}

/** Searchable multi-select rendered as pills: chosen items first, then the most common options. */
export function MultiPick({ options = [], value = [], onChange, placeholder = 'Search…', limit = 14, renderLabel = o => o.name, idOf = o => o.name, countOf = o => o.matches }) {
  const [q, setQ] = useState('');
  const shown = useMemo(() => {
    const t = q.trim().toLowerCase();
    const pool = t ? options.filter(o => renderLabel(o).toLowerCase().includes(t)) : options;
    const chosen = options.filter(o => value.includes(idOf(o)));
    const rest = pool.filter(o => !value.includes(idOf(o))).slice(0, t ? 30 : limit);
    return [...chosen, ...rest];
  }, [q, options, value, limit, renderLabel, idOf]);
  return (
    <div className="space-y-2">
      {options.length > limit && (
        <div className="relative">
          <Icon name="search" size={12} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-500" />
          <input type="search" value={q} onChange={e => setQ(e.target.value)} placeholder={placeholder} aria-label={placeholder}
            className="h-8 w-full rounded-full pl-7 pr-3 text-xs" />
        </div>
      )}
      <div className="flex flex-wrap gap-1.5">
        {shown.map(o => (
          <Pill key={idOf(o)} size="xs" active={value.includes(idOf(o))} onClick={() => onChange(toggle(value, idOf(o)))}
            title={countOf(o) ? `${countOf(o).toLocaleString()} matches in scope` : undefined}>
            {renderLabel(o)}
          </Pill>
        ))}
        {!shown.length && <span className="text-2xs text-slate-500">No matches for “{q}”.</span>}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ filter panel */

function Section({ title, children, hint }) {
  return (
    <section className="space-y-2.5">
      <div className="flex items-baseline justify-between gap-2">
        <h3 className="eyebrow">{title}</h3>
        {hint && <span className="text-3xs text-slate-500">{hint}</span>}
      </div>
      {children}
    </section>
  );
}

function NumberInput({ value, onChange, label, min, max, placeholder }) {
  return (
    <label className="flex flex-1 flex-col gap-1">
      <span className="pl-1 text-3xs text-slate-500">{label}</span>
      <input type="number" inputMode="numeric" min={min} max={max} value={value ?? ''} placeholder={placeholder}
        onChange={e => onChange(e.target.value === '' ? null : Number(e.target.value))} className="h-8 w-full px-3 text-xs" />
    </label>
  );
}

/** Choose one of a few values; clicking the active one clears it ("either"). */
function OneOf({ options, value, onChange }) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {options.map(o => <Pill key={o.id} size="xs" active={value === o.id} onClick={() => onChange(value === o.id ? null : o.id)}>{o.label}</Pill>)}
    </div>
  );
}

function YearInput({ value, onChange, label, min, max, placeholder }) {
  return (
    <label className="flex flex-1 flex-col gap-1">
      <span className="pl-1 text-3xs text-slate-500">{label}</span>
      <input type="number" inputMode="numeric" min={min} max={max} value={value} placeholder={placeholder ?? (label === 'From' ? String(min || '') : String(max || ''))}
        onChange={e => onChange(e.target.value ? Number(e.target.value) : null)} className="h-8 w-full px-3 text-xs" />
    </label>
  );
}

/**
 * The shared filter editor. `value` is the backend Filters object; `onChange` receives the next one.
 * `qualification` / `onQualification` are optional (Records Explorer ranking thresholds).
 */
/** `hideBasics`: the host already offers format, years and opponent (the player profile), so leave them out. */
export function FilterPanel({ value, onChange, options, qualification, onQualification, showPlayerFilters = true, compact = false, hideBasics = false }) {
  const f = value;
  const set = patch => onChange({ ...f, ...patch });
  const nationalTeams = useMemo(() => (options?.teams || []).filter(t => t.national), [options]);
  const otherTeams = useMemo(() => (options?.teams || []).filter(t => !t.national), [options]);
  const span = options?.span || {};
  const minY = yearOf(span.first) || 2001;
  const maxY = yearOf(span.last) || new Date().getFullYear();
  const domestic = f.formats.some(x => ['T20', 'ODM', 'MDM'].includes(x));
  const franchiseOnly = f.formats.length > 0 && f.formats.every(x => x === 'T20');
  const unsupported = options?.unsupported || [];

  return (
    <div className={`grid gap-6 ${compact ? '' : 'lg:grid-cols-2 xl:grid-cols-3'}`}>
      <div className="space-y-5">
        {!hideBasics && <Section title="Format">
          <div className="flex flex-wrap gap-1.5">
            {FORMAT_OPTIONS.map(o => (
              <Pill key={o.id} active={f.formats.includes(o.id)} title={o.group}
                onClick={() => { const next = toggle(f.formats, o.id); if (next.length) set({ formats: next }); }}>{o.label}</Pill>
            ))}
          </div>
          <Segmented size="xs" label="Gender" value={f.gender} onChange={g => set({ gender: g })} options={[{ id: 'male', label: 'Men' }, { id: 'female', label: 'Women' }]} />
        </Section>}
        {!hideBasics && <Section title="Years" hint={`Data ${minY}–${maxY}`}>
          <div className="flex gap-2">
            <YearInput label="From" min={minY} max={maxY} value={yearOf(f.date_from)} onChange={y => set({ date_from: y ? `${y}-01-01` : null })} />
            <YearInput label="To" min={minY} max={maxY} value={yearOf(f.date_to)} onChange={y => set({ date_to: y ? `${y}-12-31` : null })} />
          </div>
        </Section>}
        <Section title="Innings" hint="Batting / bowling innings in the match">
          <div className="flex flex-wrap gap-1.5">
            {[1, 2, 3, 4].map(n => <Pill key={n} size="xs" active={f.innings_numbers.includes(n)} onClick={() => set({ innings_numbers: toggle(f.innings_numbers, n).sort() })}>{['1st', '2nd', '3rd', '4th'][n - 1]}</Pill>)}
          </div>
        </Section>
        <Section title="Result" hint="For the player's side">
          <div className="flex flex-wrap gap-1.5">
            {RESULTS.map(r => <Pill key={r.id} size="xs" active={f.results.includes(r.id)} onClick={() => set({ results: toggle(f.results, r.id) })}>{r.label}</Pill>)}
          </div>
        </Section>
        <Section title="Toss and batting order" hint="For the player's side">
          <OneOf value={f.toss} onChange={v => set({ toss: v })} options={[{ id: 'won', label: 'Won the toss' }, { id: 'lost', label: 'Lost the toss' }]} />
          <OneOf value={f.bat_first} onChange={v => set({ bat_first: v })} options={[{ id: 'batting_first', label: 'Batting first' }, { id: 'fielding_first', label: 'Fielding first' }]} />
        </Section>
        <Section title="Series / tournament">
          <MultiPick options={options?.tournaments || []} value={f.tournament_ids} onChange={v => set({ tournament_ids: v })}
            idOf={o => o.id} limit={8} placeholder="Search series and tournaments" />
          <div className="flex flex-wrap gap-1.5">
            {TOURNAMENT_SIZES.map(t => <Pill key={t.id} size="xs" active={f.tournament_sizes.includes(t.id)} onClick={() => set({ tournament_sizes: toggle(f.tournament_sizes, t.id) })}>{t.label}</Pill>)}
          </div>
        </Section>
        <Section title="Season" hint="As the source labels it">
          <MultiPick options={(options?.seasons || []).map(x => ({ name: x }))} value={f.seasons} onChange={v => set({ seasons: v })}
            limit={10} placeholder="Search seasons" countOf={() => null} />
        </Section>
      </div>

      <div className="space-y-5">
        <Section title="Venue" hint="Actual country of the ground">
          <div className="flex flex-wrap gap-1.5">
            {(options?.groups || []).map(g => (
              <Pill key={g.id} active={f.venue_groups.includes(g.id)} title={g.description} onClick={() => set({ venue_groups: toggle(f.venue_groups, g.id) })}>{g.label}</Pill>
            ))}
          </div>
          <MultiPick options={options?.countries || []} value={f.venue_countries} onChange={v => set({ venue_countries: v })} placeholder="Search venue countries" limit={12} />
        </Section>
        <Section title="Home / away" hint={franchiseOnly ? 'Not classified for franchise teams' : domestic ? 'Partly classified for domestic teams' : "Relative to the player's side"}>
          <div className={`flex flex-wrap gap-1.5 ${franchiseOnly ? 'pointer-events-none opacity-40' : ''}`} aria-disabled={franchiseOnly || undefined}
            title={franchiseOnly ? 'Franchise sides have no home country in the data, so no match is home, away or neutral.' : undefined}>
            {RELATIONS.map(r => <Pill key={r.id} size="xs" active={f.venue_relation.includes(r.id)} onClick={() => set({ venue_relation: toggle(f.venue_relation, r.id) })}>{r.label}</Pill>)}
            <Pill size="xs" active={f.venue_relation.length === 2 && f.venue_relation.includes('away') && f.venue_relation.includes('neutral')}
              onClick={() => set({ venue_relation: f.venue_relation.length === 2 && !f.venue_relation.includes('home') ? [] : ['away', 'neutral'] })}
              title="Away + neutral">Overseas</Pill>
          </div>
        </Section>
        {!hideBasics && <Section title="Opposition">
          <MultiPick options={nationalTeams.length && !domestic ? nationalTeams : options?.teams || []} value={f.opposition} onChange={v => set({ opposition: v })} placeholder="Search opponents" limit={10} />
        </Section>}
        <Section title="Batting innings" hint="Applies to batting figures only">
          <div className="flex flex-wrap gap-1.5">
            {POSITION_PRESETS.map(pr => {
              const on = f.batting_position_from === pr.from && f.batting_position_to === pr.to;
              return <Pill key={pr.label} size="xs" active={on} title={`Positions ${pr.from}–${pr.to}`}
                onClick={() => set(on ? { batting_position_from: null, batting_position_to: null } : { batting_position_from: pr.from, batting_position_to: pr.to })}>{pr.label}</Pill>;
            })}
          </div>
          <div className="flex gap-2">
            <NumberInput label="Position from" min={1} max={11} placeholder="1" value={f.batting_position_from} onChange={v => set({ batting_position_from: v })} />
            <NumberInput label="Position to" min={1} max={11} placeholder="11" value={f.batting_position_to} onChange={v => set({ batting_position_to: v })} />
          </div>
          <div className="flex gap-2">
            <NumberInput label="Runs in innings from" min={0} placeholder="0" value={f.runs_from} onChange={v => set({ runs_from: v })} />
            <NumberInput label="Runs to" min={0} placeholder="any" value={f.runs_to} onChange={v => set({ runs_to: v })} />
          </div>
          <OneOf value={f.dismissed} onChange={v => set({ dismissed: v })} options={[{ id: 'out', label: 'Out' }, { id: 'not_out', label: 'Not out' }]} />
          <div className="flex flex-wrap gap-1.5">
            {(options?.dismissal_types || []).map(d => <Pill key={d.id} size="xs" active={f.dismissal_types.includes(d.id)} onClick={() => set({ dismissal_types: toggle(f.dismissal_types, d.id) })}>{d.label}</Pill>)}
          </div>
        </Section>
        <Section title="Career" hint="First / last match in the selected formats">
          <div className="flex flex-wrap gap-1.5">
            <Pill size="xs" active={f.career_match.includes('debut')} onClick={() => set({ career_match: toggle(f.career_match, 'debut') })}
              title="Only counted once the source is reasonably complete; earlier first appearances are not real debuts">Career debut</Pill>
            <Pill size="xs" active={f.career_match.includes('last')} onClick={() => set({ career_match: toggle(f.career_match, 'last') })}>Last career match</Pill>
          </div>
        </Section>
      </div>

      <div className="space-y-5">
        {showPlayerFilters && (
          <Section title="Players from" hint={domestic ? 'Side in internationals; recorded nationality elsewhere' : 'Side represented'}>
            <MultiPick options={nationalTeams} value={f.nationality} onChange={v => set({ nationality: v })} placeholder="Search countries" limit={10} />
          </Section>
        )}
        {showPlayerFilters && (
          <Section title="Players not from" hint="e.g. visiting players in India">
            <MultiPick options={nationalTeams} value={f.exclude_nationality || []} onChange={v => set({ exclude_nationality: v })} placeholder="Search countries to exclude" limit={8} />
          </Section>
        )}
        {domestic && otherTeams.length > 0 && (
          <Section title="Played for">
            <MultiPick options={otherTeams} value={f.teams} onChange={v => set({ teams: v })} placeholder="Search franchises and teams" limit={8} />
          </Section>
        )}
        {showPlayerFilters && (
          <Section title="Player">
            <div className="flex flex-wrap gap-1.5">
              {ROLES.map(r => <Pill key={r.id} size="xs" active={f.roles.includes(r.id)} onClick={() => set({ roles: toggle(f.roles, r.id) })}>{r.label}</Pill>)}
            </div>
            <div className="flex flex-wrap gap-1.5">
              <Pill size="xs" active={f.bowling_types.includes('pace')} onClick={() => set({ bowling_types: toggle(f.bowling_types, 'pace') })}>Pace bowlers</Pill>
              <Pill size="xs" active={f.bowling_types.includes('spin')} onClick={() => set({ bowling_types: toggle(f.bowling_types, 'spin') })}>Spinners</Pill>
              <Pill size="xs" active={f.status === 'active'} onClick={() => set({ status: f.status === 'active' ? null : 'active' })}>Active</Pill>
              <Pill size="xs" active={f.status === 'inactive'} onClick={() => set({ status: f.status === 'inactive' ? null : 'inactive' })} title="No match in the last 12 months of data">Not active</Pill>
            </div>
            <div className="flex gap-2">
              <YearInput label="Debut from" min={minY} max={maxY} value={f.debut_from || ''} onChange={y => set({ debut_from: y })} />
              <YearInput label="Debut to" min={minY} max={maxY} value={f.debut_to || ''} onChange={y => set({ debut_to: y })} />
            </div>
            <div className="flex gap-2" title="Age at the start of the match. Players with no recorded date of birth are left out.">
              <YearInput label="Age from" min={10} max={60} placeholder="Any" value={f.age_from ?? ''} onChange={a => set({ age_from: a })} />
              <YearInput label="Age to" min={10} max={60} placeholder="Any" value={f.age_to ?? ''} onChange={a => set({ age_to: a })} />
            </div>
          </Section>
        )}
        {onQualification && (
          <Section title="Minimum qualification" hint="Blank = default for rate stats">
            <div className="grid grid-cols-3 gap-2">
              {[['min_matches', 'Matches'], ['min_innings', 'Innings'], ['min_runs', 'Runs'], ['min_balls', 'Balls'], ['min_wickets', 'Wickets']].map(([k, label]) => (
                <label key={k} className="flex flex-col gap-1">
                  <span className="pl-1 text-3xs text-slate-500">{label}</span>
                  <input type="number" min="0" inputMode="numeric" value={qualification?.[k] ?? ''} className="h-8 w-full px-2.5 text-xs"
                    onChange={e => onQualification({ ...qualification, [k]: e.target.value === '' ? null : Number(e.target.value) })} />
                </label>
              ))}
            </div>
          </Section>
        )}
        {unsupported.length > 0 && (
          <Section title="Not available" hint="No source data">
            <ul className="divide-y divide-line-soft overflow-hidden rounded-2xl border border-line-soft bg-surface-sunken">
              {unsupported.map(u => (
                <li key={u.filter} aria-disabled="true" className="flex cursor-not-allowed items-start gap-2 px-3 py-2 opacity-60" title={u.reason}>
                  <span className="mt-0.5 h-3 w-3 shrink-0 rounded-[4px] border border-line-strong" aria-hidden="true" />
                  <span className="min-w-0">
                    <span className="block text-2xs font-medium text-slate-400 line-through decoration-slate-600">{u.label}</span>
                    <span className="block text-3xs leading-snug text-slate-500">{u.reason}</span>
                  </span>
                </li>
              ))}
            </ul>
          </Section>
        )}
      </div>
    </div>
  );
}

function useIsMobile(query = '(max-width: 1023px)') {
  const get = () => (typeof window !== 'undefined' && window.matchMedia ? window.matchMedia(query).matches : false);
  const [mobile, setMobile] = useState(get);
  useEffect(() => {
    if (!window.matchMedia) return undefined;
    const mq = window.matchMedia(query);
    const on = () => setMobile(mq.matches);
    mq.addEventListener?.('change', on);
    return () => mq.removeEventListener?.('change', on);
  }, [query]);
  return mobile;
}

/**
 * Desktop: inline glass panel. Mobile: bottom sheet with its own scroll and a sticky apply bar.
 * The mobile sheet is portalled to <body>: the page wrapper keeps a transform from its enter
 * animation, which would otherwise make `position: fixed` relative to the page instead of the screen.
 */
export function FilterSheet({ open, onClose, title = 'Filters', children, footer }) {
  const mobile = useIsMobile();
  useEffect(() => {
    if (!open) return undefined;
    const onKey = e => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    const prev = document.body.style.overflow;
    if (mobile) document.body.style.overflow = 'hidden';
    return () => { window.removeEventListener('keydown', onKey); document.body.style.overflow = prev; };
  }, [open, onClose, mobile]);
  if (!open) return null;
  const sheet = (
    <>
      <div className="fixed inset-0 z-40 bg-black/40 backdrop-blur-[2px] animate-fade-in lg:hidden" onClick={onClose} aria-hidden="true" />
      <div role="dialog" aria-label={title}
        className="fixed inset-x-0 bottom-0 z-50 flex max-h-[86vh] flex-col rounded-t-[28px] border-t border-line bg-surface shadow-pop animate-fade-up lg:static lg:z-auto lg:max-h-none lg:rounded-[24px] lg:border lg:shadow-card lg:animate-none glass-strong">
        <div className="flex items-center justify-between gap-3 border-b border-line-soft px-5 py-3">
          <div className="mx-auto h-1 w-10 rounded-full bg-white/20 lg:hidden" aria-hidden="true" />
          <h2 className="hidden text-sm font-semibold text-white lg:block">{title}</h2>
          <button type="button" onClick={onClose} className="btn btn-ghost btn-icon btn-sm absolute right-3 lg:static" aria-label="Close filters"><Icon name="close" size={15} /></button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">{children}</div>
        {footer && <div className="pb-safe flex items-center justify-end gap-2 border-t border-line-soft px-5 py-3">{footer}</div>}
      </div>
    </>
  );
  return mobile && typeof document !== 'undefined' ? createPortal(sheet, document.body) : sheet;
}

/* ------------------------------------------------------------------ coverage */

const COVERAGE_TONE = { warning: 'border-warn/30 bg-warn/[0.07] text-warn-soft', info: 'border-line bg-surface-sunken text-slate-400' };

export function CoverageNotes({ notes = [], coverage }) {
  const [open, setOpen] = useState(false);
  if (!notes.length && !coverage) return null;
  const warnings = notes.filter(n => n.level === 'warning');
  const shown = open ? notes : warnings.slice(0, 2);
  const full = coverage?.full_ball_by_ball ?? 0;
  const total = coverage?.matches ?? 0;
  return (
    <div className="space-y-2">
      {coverage && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-2xs text-slate-500">
          <span className="inline-flex items-center gap-1.5"><span className="dot bg-pos" />
            <span className="num text-slate-300">{total.toLocaleString()}</span> matches in scope
            {total > 0 && <> · <span className="num text-slate-300">{full === total ? 'all' : full.toLocaleString()}</span> fully ball-by-ball</>}
          </span>
          {coverage.first_date && <span className="num">{String(coverage.first_date).slice(0, 4)}–{String(coverage.last_date).slice(0, 4)}</span>}
          {notes.length > shown.length && <button type="button" className="font-medium text-accent-soft hover:text-white" onClick={() => setOpen(true)}>Data notes ({notes.length})</button>}
          {open && <button type="button" className="font-medium text-accent-soft hover:text-white" onClick={() => setOpen(false)}>Hide notes</button>}
        </div>
      )}
      {shown.map(n => (
        <p key={n.code + n.text} className={`flex gap-2 rounded-2xl border px-3 py-2 text-2xs leading-relaxed ${COVERAGE_TONE[n.level] || COVERAGE_TONE.info}`}>
          <Icon name={n.level === 'warning' ? 'alert' : 'info'} size={13} className="mt-0.5 shrink-0" />{n.text}
        </p>
      ))}
    </div>
  );
}

const FLAG_LABEL = { pre_coverage: 'Career predates data', sparse_era: 'Sparse-era matches', scorecard: 'Scorecard data', partial: 'Partial match data' };

export function RowFlags({ flags = [] }) {
  if (!flags.length) return null;
  return (
    <span className="inline-flex flex-wrap gap-1">
      {flags.map(f => (
        <span key={f.code} title={f.text} className="inline-flex cursor-help items-center gap-1 rounded-full border border-warn/30 bg-warn/[0.08] px-1.5 py-px text-3xs font-medium text-warn-soft">
          <Icon name="alert" size={10} />{FLAG_LABEL[f.code] || f.code}
        </span>
      ))}
    </span>
  );
}

/* ------------------------------------------------------------------ player cell */

const roleVariant = r => (r?.includes('Batter') ? 'blue' : r?.includes('Bowler') ? 'amber' : r?.includes('All-Rounder') ? 'green' : 'default');

export function PlayerCell({ player, flags, sub }) {
  return (
    <div className="flex min-w-0 items-center gap-2.5">
      {player.image ? <img src={player.image} alt="" className="h-8 w-8 shrink-0 rounded-full object-cover" loading="lazy" /> : <Avatar name={player.name} size="sm" />}
      <div className="min-w-0">
        <Link to={`/players/${player.id}`} className="block truncate font-medium text-slate-100 hover:text-accent-soft" onClick={e => e.stopPropagation()}>{player.name}</Link>
        <div className="flex flex-wrap items-center gap-1.5 text-3xs text-slate-500">
          {player.nationality && <span>{player.nationality}</span>}
          {player.role && player.role !== 'Unclassified' && <Badge variant={roleVariant(player.role)} className="!px-1.5 !py-0 !text-3xs">{player.role}</Badge>}
          {sub}
          <RowFlags flags={flags} />
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ tables */

/** Ranking of players. The ranked metric is emphasised; columns are chosen by the user. */
export function RankingTable({ result, columns, allColumns = [], selected = [], onSelect, pageSize = 25, groupLabel }) {
  const metricKey = result.metric.key;
  const metas = Object.fromEntries([...allColumns, ...result.columns, result.metric].map(c => [c.key, c]));
  const cols = [
    { key: 'rank', label: '#', align: 'right', sortValue: r => r.rank, render: r => <span className="num text-slate-500">{r.tied ? '=' : ''}{r.rank}</span>, className: 'w-10' },
    ...(onSelect ? [{
      key: 'select', label: '', sortable: false, className: 'w-8',
      render: r => <input type="checkbox" aria-label={`Select ${r.player.name} for comparison`} checked={selected.includes(r.player.id)}
        onChange={() => onSelect(r.player)} onClick={e => e.stopPropagation()} className="h-3.5 w-3.5 accent-[rgb(var(--accent))]" />,
    }] : []),
    ...(groupLabel ? [{ key: 'group', label: groupLabel, sortValue: r => r.group, render: r => <span className="text-slate-300">{r.group}</span> }] : []),
    { key: 'player', label: 'Player', sortValue: r => r.player.name, render: r => <PlayerCell player={r.player} flags={r.flags} sub={r.teams?.length > 1 ? <span>{r.teams.length} teams</span> : null} /> },
    ...[metricKey, ...columns.filter(k => k !== metricKey)].map(k => metas[k]).filter(Boolean).map(m => ({
      key: m.key, label: m.short, title: m.label, align: 'right',
      headerClassName: m.key === metricKey ? '!text-accent-soft' : '',
      className: m.key === metricKey ? 'bg-accent/[0.06]' : '',
      sortValue: r => sortable(r.values[m.key]),
      render: r => <MetricCell meta={m} value={r.values[m.key]} status={r.status[m.key]} strong={m.key === metricKey} />,
    })),
  ];
  return (
    <DataTable columns={cols} rows={result.rows} rowKey={r => `${r.group || ''}-${r.player.id}`} pageSize={pageSize}
      dense stickyFirst={false} emptyMessage="No players meet these conditions." />
  );
}

const sortable = v => {
  if (typeof v === 'string') {
    const m = v.match(/^(\d+)(?:\/(\d+))?(\*)?$/);
    if (m) return m[2] !== undefined ? Number(m[1]) * 1000 - Number(m[2]) : Number(m[1]) + (m[3] ? 0.5 : 0);
  }
  return v;
};

/** Single-innings / single-match records. */
export function InningsRecordTable({ result }) {
  const bowling = result.metric.discipline === 'bowling';
  const cols = [
    { key: 'rank', label: '#', align: 'right', render: r => <span className="num text-slate-500">{r.tied ? '=' : ''}{r.rank}</span>, sortValue: r => r.rank },
    { key: 'player', label: 'Player', sortValue: r => r.player.name, render: r => <PlayerCell player={r.player} /> },
    { key: 'value', label: bowling ? 'Figures' : 'Score', align: 'right', headerClassName: '!text-accent-soft', className: 'bg-accent/[0.06]',
      sortValue: r => sortable(r.metric_value), render: r => <span className="num font-semibold text-white">{r.metric_value}</span> },
    ...(bowling
      ? [{ key: 'overs', label: 'Overs', align: 'right', render: r => <span className="num">{r.values.overs ?? DASH}</span> },
        { key: 'economy', label: 'Econ', align: 'right', sortValue: r => r.values.economy, render: r => <span className="num">{r.values.economy?.toFixed(2) ?? DASH}</span> }]
      : [...(result.metric.key === 'match_runs'
        ? [{ key: 'scores', label: 'Innings', render: r => <span className="num text-slate-300">{r.values.scores ?? DASH}</span> }] : []),
        { key: 'balls', label: 'Balls', align: 'right', sortValue: r => r.values.balls, render: r => <span className="num">{r.values.balls ?? DASH}</span> },
        { key: 'fours', label: '4s', align: 'right', render: r => <span className="num">{r.values.fours ?? DASH}</span> },
        { key: 'sixes', label: '6s', align: 'right', render: r => <span className="num">{r.values.sixes ?? DASH}</span> },
        { key: 'sr', label: 'SR', align: 'right', sortValue: r => r.values.strike_rate, render: r => <span className="num">{r.values.strike_rate?.toFixed(2) ?? DASH}</span> }]),
    { key: 'opp', label: 'Opposition', sortValue: r => r.match.opposition, render: r => <span className="text-slate-300">v {r.match.opposition}</span> },
    { key: 'venue', label: 'Venue', sortValue: r => r.match.venue, render: r => <span className="block max-w-[14rem] truncate text-slate-400" title={r.match.venue}>{r.match.venue}{r.match.venue_country ? `, ${r.match.venue_country}` : ''}</span> },
    { key: 'date', label: 'Date', sortValue: r => r.match.date, render: r => <span className="num text-slate-400">{String(r.match.date).slice(0, 10)}</span> },
    { key: 'inn', label: 'Inn', align: 'right', render: r => <span className="num text-slate-500">{r.match.innings_number ?? DASH}</span> },
    { key: 'src', label: 'Source', sortable: false, render: r => r.provenance === 'scorecard' ? <Badge variant="amber">Scorecard</Badge> : <span className="text-3xs text-slate-500">Ball-by-ball</span> },
  ];
  return <DataTable columns={cols} rows={result.rows} rowKey={(r, i) => `${r.match.canonical_id}-${r.player.id}-${r.match.innings_number}-${i}`}
    rowHref={r => (r.match.match_id ? `/matches/${r.match.match_id}` : null)} rowLabel={r => `${r.player.name} v ${r.match.opposition}`}
    pageSize={25} dense emptyMessage="No innings meet these conditions." />;
}

/** Column chooser for player rankings. */
export function ColumnPicker({ all = [], value, onChange, metricKey }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="relative">
      <button type="button" className="btn btn-secondary btn-xs" onClick={() => setOpen(o => !o)} aria-expanded={open}>
        <Icon name="grid" size={13} />Columns
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-30" onClick={() => setOpen(false)} aria-hidden="true" />
          <div className="glass-pop absolute right-0 z-40 mt-2 w-60 rounded-2xl border border-line p-2 animate-fade-in">
            {all.map(c => (
              <label key={c.key} className={`flex items-center gap-2 rounded-xl px-2 py-1.5 text-xs ${c.key === metricKey ? 'text-slate-500' : 'text-slate-300 hover:bg-white/[0.05]'}`}>
                <input type="checkbox" disabled={c.key === metricKey} checked={c.key === metricKey || value.includes(c.key)}
                  onChange={() => onChange(value.includes(c.key) ? value.filter(k => k !== c.key) : all.map(x => x.key).filter(k => value.includes(k) || k === c.key))}
                  className="h-3.5 w-3.5 accent-[rgb(var(--accent))]" />
                {c.label}
              </label>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

/** Human-readable chips for the current structured query (used once the user has edited the reading). */
export function queryChips(query, options) {
  if (!query) return [];
  const f = query.filters || {};
  const metric = options?.metrics?.find(m => m.key === query.metric);
  const groups = Object.fromEntries((options?.groups || []).map(g => [g.id, g.label]));
  const tournaments = Object.fromEntries((options?.tournaments || []).map(t => [t.id, t.name]));
  const yr = d => (d ? String(d).slice(0, 4) : null);
  const out = [{ field: 'metric', label: 'Statistic', value: metric?.label || query.metric }];
  const add = (field, label, list, map = x => x) => { if (list?.length) out.push({ field, label, value: list.map(map).join(', ') }); };
  add('formats', 'Format', f.formats);
  add('nationality', 'Players from', f.nationality);
  add('exclude_nationality', 'Excluding players from', f.exclude_nationality);
  add('teams', 'Played for', f.teams);
  add('venue_groups', 'Venue group', f.venue_groups, g => groups[g] || g);
  add('venue_countries', 'Venue country', f.venue_countries);
  add('venue_relation', 'Venue', f.venue_relation, r => r[0].toUpperCase() + r.slice(1));
  add('opposition', 'Opposition', f.opposition);
  add('tournament_ids', 'Series', f.tournament_ids, t => tournaments[t] || 'Selected');
  add('innings_numbers', 'Innings', f.innings_numbers, n => ['1st', '2nd', '3rd', '4th'][n - 1]);
  add('results', 'Result', f.results, r => r.replace('_', ' '));
  add('roles', 'Role', f.roles, r => r.replace('_', '-'));
  add('bowling_types', 'Bowling type', f.bowling_types);
  if (f.date_from || f.date_to) out.push({ field: 'dates', label: 'Years', value: `${yr(f.date_from) || '…'}–${yr(f.date_to) || 'now'}` });
  if (f.age_from != null || f.age_to != null) {
    const ages = f.age_to == null ? `${f.age_from}+` : f.age_from == null ? `${f.age_to} or under` : `${f.age_from}–${f.age_to}`;
    out.push({ field: 'age', label: 'Age at match', value: ages });
  }
  if (f.status) out.push({ field: 'status', label: 'Status', value: f.status === 'active' ? 'Active' : 'Not active' });
  if (f.toss) out.push({ field: 'toss', label: 'Toss', value: f.toss === 'won' ? 'Won the toss' : 'Lost the toss' });
  if (f.bat_first) out.push({ field: 'bat_first', label: 'Batting order', value: f.bat_first === 'batting_first' ? 'Batting first' : 'Fielding first' });
  add('seasons', 'Season', f.seasons);
  add('tournament_sizes', 'Series type', f.tournament_sizes, t => TOURNAMENT_SIZES.find(x => x.id === t)?.label || t);
  add('career_match', 'Career', f.career_match, c => (c === 'debut' ? 'Debut' : 'Last match'));
  if (f.batting_position_from || f.batting_position_to) out.push({ field: 'batting_position', label: 'Batting position', value: `${f.batting_position_from || 1}–${f.batting_position_to || 11}` });
  if (f.runs_from != null || f.runs_to != null) out.push({ field: 'runs_range', label: 'Runs in innings', value: `${f.runs_from ?? 0}–${f.runs_to ?? 'any'}` });
  if (f.dismissed) out.push({ field: 'dismissed', label: 'Dismissed', value: f.dismissed === 'out' ? 'Out' : 'Not out' });
  add('dismissal_types', 'Dismissal', f.dismissal_types);
  out.push({ field: 'gender', label: 'Gender', value: f.gender === 'female' ? 'Women' : 'Men' });
  if (query.order_by === 'date') out.push({ field: 'sort_dir', label: 'Order', value: query.sort_dir === 'desc' ? 'Newest first' : 'Oldest first' });
  else if (query.sort_dir) out.push({ field: 'sort_dir', label: 'Order', value: query.sort_dir === 'asc' ? 'Lowest first' : 'Highest first' });
  return out;
}
