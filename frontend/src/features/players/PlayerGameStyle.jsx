/**
 * Game style & DNA: how a player bats and bowls, not just how much.
 * Data: GET /players/{id}/game-style (ball-by-ball sequences benchmarked against the format's peer group).
 */
import { useEffect, useState } from 'react';
import { getPlayerGameStyle } from '../../services/api';
import { Badge, Callout, DashboardSkeleton, DataTable, EmptyState, ErrorState, KpiGrid, Panel, SampleBadge, Segmented } from '../../components/ui';
import { BarChart, ColumnChart, DonutChart, PALETTE, RadarChart } from '../../components/charts';
import { DASH, fmtDec, fmtInt, fmtPct, fmtSigned, isValue } from '../../lib/format';

const cache = new Map();
const inflight = new Map();

/** Shared by the Overview cards and the Game style tab so the profile is computed once per filter set. */
export function useGameStyle(playerId, params, enabled = true) {
  const key = JSON.stringify([playerId, params]);
  const [state, setState] = useState(() => (cache.has(key) ? { data: cache.get(key), loading: false, error: null } : { data: null, loading: enabled, error: null }));
  const [nonce, setNonce] = useState(0);
  useEffect(() => {
    if (!enabled) return undefined;
    if (cache.has(key)) { setState({ data: cache.get(key), loading: false, error: null }); return undefined; }
    let live = true;
    setState(s => ({ ...s, loading: true, error: null }));
    if (!inflight.has(key)) {
      inflight.set(key, getPlayerGameStyle(playerId, params).then(d => { cache.set(key, d); return d; }).finally(() => inflight.delete(key)));
    }
    inflight.get(key)
      .then(d => { if (live) setState({ data: d, loading: false, error: null }); })
      .catch(e => { if (live) setState({ data: null, loading: false, error: e.message || 'Could not load the game-style profile.' }); });
    return () => { live = false; };
  }, [key, enabled, nonce]); // eslint-disable-line react-hooks/exhaustive-deps
  return { ...state, retry: () => { cache.delete(key); setNonce(n => n + 1); } };
}

const KIND = {
  strength: { label: 'Strength', tone: 'green', dot: 'bg-pos', text: 'text-pos-soft' },
  weakness: { label: 'Vulnerability', tone: 'red', dot: 'bg-neg', text: 'text-neg-soft' },
  neutral: { label: 'Pattern', tone: 'blue', dot: 'bg-electric', text: 'text-electric-soft' },
};
const CONF = { high: 'High confidence', medium: 'Medium confidence', low: 'Small sample' };
const AREA = { benchmark: 'vs peers', tempo: 'Innings tempo', pressure: 'Pressure', matchup: 'Bowler type', conversion: 'Conversion', situation: 'Match situation', spells: 'Workload', wickets: 'Wicket profile', discipline: 'Discipline' };

function InsightRow({ item }) {
  const k = KIND[item.kind] || KIND.neutral;
  return (
    <li className="flex items-start gap-2.5 py-2">
      <span className={`dot mt-1.5 shrink-0 ${k.dot}`} />
      <div className="min-w-0 flex-1">
        <p className="text-[13px] font-medium leading-snug text-slate-100">{item.title}</p>
        <p className="mt-0.5 text-xs leading-relaxed text-slate-400">{item.detail}</p>
        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-3xs text-slate-500">
          <span>{AREA[item.area] || item.area}</span><span aria-hidden>·</span>
          <span className={item.confidence === 'low' ? 'text-warn-soft' : ''}>{CONF[item.confidence]}</span><span aria-hidden>·</span>
          <span className="num">n={fmtInt(item.sample)} {item.sample_unit}</span>
        </div>
      </div>
    </li>
  );
}

/** Evidence-backed strengths / vulnerabilities for the Overview tab (replaces the old threshold bullets). */
export function StyleInsightCards({ playerId, params, role, fallback }) {
  const { data, loading, error } = useGameStyle(playerId, params);
  if (loading) return <div className="grid gap-4 md:grid-cols-2"><div className="panel h-36 animate-pulse" /><div className="panel h-36 animate-pulse" /></div>;
  if (error || !data) return fallback;
  const sections = pickDisciplines(data, role);
  if (!sections.length) return fallback;
  const take = (kind) => sections.flatMap(([label, p]) => (p.insights || []).filter(i => i.kind === kind).slice(0, sections.length > 1 ? 3 : 5).map(i => ({ ...i, section: label })));
  const strengths = [...take('strength'), ...take('neutral')];
  const weaknesses = take('weakness');
  const card = (title, items, tone, empty) => (
    <div className={`rounded-xl border p-4 ${tone === 'pos' ? 'border-emerald-800/40 bg-emerald-950/20' : 'border-rose-800/40 bg-rose-950/20'}`}>
      <h3 className={`mb-1 text-xs font-semibold ${tone === 'pos' ? 'text-emerald-400' : 'text-rose-400'}`}>{title}</h3>
      {items.length ? <ul className="divide-y divide-line-soft">{items.map((i, n) => <li key={n} className="list-none">{sections.length > 1 && <span className="text-3xs uppercase tracking-wide text-slate-500">{i.section}</span>}<ul><InsightRow item={i} /></ul></li>)}</ul>
        : <p className="py-2 text-xs text-slate-500">{empty}</p>}
    </div>
  );
  return (
    <div className="space-y-3">
      <StyleStrip sections={sections} />
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        {card('Strengths & tactical edges', strengths, 'pos', 'No trait stands out from the peer group in this sample.')}
        {card('Vulnerabilities & caveats', weaknesses, 'neg', 'No clear vulnerability in this sample.')}
      </div>
    </div>
  );
}

function pickDisciplines(data, role = '') {
  const bat = data.batting && data.batting.totals.balls >= 60 ? data.batting : null;
  const bowl = data.bowling && data.bowling.totals.legal_balls >= 60 ? data.bowling : null;
  if (/all-rounder/i.test(role)) return [['Batting', bat], ['Bowling', bowl]].filter(([, p]) => p);
  if (/bowler/i.test(role)) return [['Bowling', bowl || bat]].filter(([, p]) => p);
  return [['Batting', bat || bowl]].filter(([, p]) => p);
}

function StyleStrip({ sections }) {
  return (
    <div className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-xl border border-line bg-surface px-4 py-3">
      {sections.map(([label, p]) => (
        <div key={label} className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="text-2xs font-medium text-slate-500">{label} style</span>
          <span className="text-[13px] font-semibold text-white">{p.archetype?.primary || 'No dominant style'}</span>
          {(p.archetype?.tags || []).slice(1, 4).map(t => <Badge key={t.tag} variant="indigo" className="max-sm:hidden">{t.tag}</Badge>)}
        </div>
      ))}
    </div>
  );
}

/* =================================================================== tab */

export default function GameStyleTab({ playerId, params, role }) {
  const { data, loading, error, retry } = useGameStyle(playerId, params);
  const [mode, setMode] = useState(null);
  if (loading) return <DashboardSkeleton panels={5} />;
  if (error) return <ErrorState message={error} onRetry={retry} />;
  const hasBat = data?.batting?.totals?.balls > 0;
  const hasBowl = data?.bowling?.totals?.legal_balls > 0;
  if (!hasBat && !hasBowl) return <EmptyState message="No ball-by-ball innings for the selected filters." hint="Try widening the format, year or opponent filters." />;
  const preferred = /bowler/i.test(role || '') && hasBowl ? 'bowling' : hasBat ? 'batting' : 'bowling';
  const active = mode && ((mode === 'batting' && hasBat) || (mode === 'bowling' && hasBowl)) ? mode : preferred;
  const options = [hasBat && { id: 'batting', label: 'Batting style' }, hasBowl && { id: 'bowling', label: 'Bowling style' }].filter(Boolean);
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        {options.length > 1 ? <Segmented label="Discipline" value={active} onChange={setMode} options={options} /> : <span />}
        <p className="text-2xs text-slate-500">Opponent, venue, season and year filters apply; phase and bowling-type filters are ignored because they split innings.</p>
      </div>
      {data.peer_note && <Callout tone="warn">{data.peer_note}</Callout>}
      {active === 'batting' ? <BattingStyle p={data.batting} plan={data.plan.bowling_to_batter} fam={data.format_family} /> : <BowlingStyle p={data.bowling} plan={data.plan.using_bowler} fam={data.format_family} />}
      <p className="text-2xs leading-relaxed text-slate-500">{data.method_note}</p>
    </div>
  );
}

function DnaHeader({ p, kind, plan, planTitle }) {
  const traits = (p.traits || []).filter(t => isValue(t.percentile));
  return (
    <div className="grid gap-4 lg:grid-cols-5">
      <Panel className="lg:col-span-2" eyebrow={`${kind} DNA`} title={p.archetype?.primary || 'No dominant style yet'}
        subtitle={p.peer_group ? `Benchmarked against ${fmtInt(p.peer_group.players)} players with ${fmtInt(p.peer_group.min_balls)}+ balls in the same format and gender.` : 'Pick a format to benchmark this player against peers.'}>
        <div className="space-y-2.5">
          {(p.archetype?.tags || []).map(t => (
            <div key={t.tag} className="space-y-1">
              <Badge variant="indigo">{t.tag}</Badge>
              <p className="text-xs leading-relaxed text-slate-400">{t.why}</p>
            </div>
          ))}
          {!p.archetype?.tags?.length && <p className="text-xs text-slate-500">No trait reaches the top or bottom quartile of the peer group, so no style label is assigned.</p>}
        </div>
        {plan?.length > 0 && (
          <div className="mt-5 border-t border-line-soft pt-4">
            <h4 className="mb-2 text-xs font-semibold text-slate-200">{planTitle}</h4>
            <ol className="space-y-1.5">{plan.map((line, i) => <li key={i} className="flex gap-2 text-xs leading-relaxed text-slate-300"><span className="num text-slate-500">{i + 1}.</span>{line}</li>)}</ol>
          </div>
        )}
      </Panel>
      <div className="grid gap-4 lg:col-span-3 xl:grid-cols-2">
        <RadarChart title="Style radar" subtitle="Peer percentile on each trait (100 = best)." scaled
          series={[{ name: kind, values: Object.fromEntries(traits.map(t => [t.key, t.percentile])), display: Object.fromEntries(traits.map(t => [t.key, `${fmtDec(t.value, 1)} · ${Math.round(t.percentile)}th pct`])) }]}
          metrics={traits.map(t => ({ key: t.key, label: t.label }))} footnote="Lower-is-better traits (dots, economy, extras) are inverted so outward always means better." />
        <Panel title="Trait benchmarks" subtitle="Player value vs peer median; bar = percentile." bodyClassName="p-4">
          <ul className="space-y-3">
            {(p.traits || []).map(t => (
              <li key={t.key} title={t.description}>
                <div className="mb-1 flex items-baseline justify-between gap-2 text-xs">
                  <span className="truncate text-slate-300">{t.label}</span>
                  <span className="num shrink-0 text-slate-400"><span className="text-slate-100">{fmtDec(t.value, 1)}</span> · med {fmtDec(t.peer_median, 1)}</span>
                </div>
                <div className="relative h-1.5 rounded-full bg-[var(--chart-track)]">
                  <div className="absolute top-0 h-full w-px bg-slate-500/50" style={{ left: '50%' }} />
                  {isValue(t.percentile) && <div className={`h-full rounded-full ${t.percentile >= 75 ? 'bg-pos' : t.percentile <= 25 ? 'bg-neg' : 'bg-accent'}`} style={{ width: `${Math.max(2, t.percentile)}%` }} />}
                </div>
              </li>
            ))}
          </ul>
        </Panel>
      </div>
    </div>
  );
}

function InsightsPanel({ items }) {
  if (!items?.length) return null;
  const groups = ['strength', 'weakness', 'neutral'].map(k => [k, items.filter(i => i.kind === k)]).filter(([, l]) => l.length);
  return (
    <Panel title="Scouting read" subtitle="Each finding cites its sample; small-sample findings are flagged rather than hidden." bodyClassName="p-0">
      <div className={`grid divide-line-soft md:divide-x ${groups.length > 2 ? 'md:grid-cols-3' : groups.length === 2 ? 'md:grid-cols-2' : ''}`}>
        {groups.map(([k, list]) => (
          <div key={k} className="px-5 py-3">
            <h4 className={`text-xs font-semibold ${KIND[k].text}`}>{k === 'strength' ? 'Strengths' : k === 'weakness' ? 'Vulnerabilities' : 'Patterns'}</h4>
            <ul className="divide-y divide-line-soft">{list.map((i, n) => <InsightRow key={n} item={i} />)}</ul>
          </div>
        ))}
      </div>
    </Panel>
  );
}

/* ================================================================ batting */

function BattingStyle({ p, plan, fam }) {
  const t = p.totals, tempo = p.tempo, mix = p.scoring_mix, pr = p.pressure, sit = p.situations;
  return (
    <div className="space-y-5">
      <DnaHeader p={p} kind="Batting" plan={plan} planTitle="How to bowl to this batter" />
      <InsightsPanel items={p.insights} />

      <div className="grid gap-4 lg:grid-cols-5">
        <ColumnChart className="lg:col-span-3" title="Innings tempo" subtitle="Bars: strike rate by balls already faced in the innings. Line: balls per dismissal in that window (higher = safer)."
          sample={t.balls} sampleUnit="balls" xLabel="Ball of innings" yLabel="Strike rate" y2Label="Balls / dismissal"
          data={tempo.buckets.map(b => ({ label: b.label, value: b.strike_rate, line: b.balls_per_dismissal, color: PALETTE[0],
            tip: <TipBox title={`Balls ${b.label}`} rows={[['Balls', fmtInt(b.balls)], ['SR', fmtDec(b.strike_rate, 1)], ['Boundary %', fmtPct(b.boundary_percentage)], ['Dot %', fmtPct(b.dot_percentage)], ['Dismissals', `${b.dismissals} (${fmtPct(b.dismissal_share, 0)} of all)`]]} /> }))}
          barLabel="Strike rate" lineLabel="Balls per dismissal" formatter={v => fmtDec(v, 0)} lineFormatter={v => fmtDec(v, 0)} height={250} />
        <Panel className="lg:col-span-2" title="Starting vs set" subtitle={`Settling window = first ${tempo.settle_balls} balls of each innings.`}>
          <KpiGrid cols="grid-cols-2" items={[
            { label: `SR · first ${tempo.settle_balls}`, value: fmtDec(tempo.start.strike_rate, 1), sub: `${fmtInt(tempo.start.balls)} balls` },
            { label: 'SR · once set', value: fmtDec(tempo.settled.strike_rate, 1), sub: `${fmtInt(tempo.settled.balls)} balls` },
            { label: 'Acceleration', value: isValue(tempo.acceleration) ? `${fmtDec(tempo.acceleration, 2)}×` : DASH, sub: 'set SR ÷ start SR', highlight: true },
            { label: 'Balls / out · start', value: fmtDec(tempo.start.balls_per_dismissal, 0), sub: `vs ${fmtDec(tempo.settled.balls_per_dismissal, 0)} once set`, tone: tempo.start.balls_per_dismissal && tempo.settled.balls_per_dismissal && tempo.start.balls_per_dismissal < tempo.settled.balls_per_dismissal * 0.7 ? 'neg' : undefined },
            { label: 'First boundary', value: isValue(tempo.median_balls_to_first_boundary) ? `ball ${fmtDec(tempo.median_balls_to_first_boundary, 0)}` : DASH, sub: 'median per innings' },
            { label: 'No-boundary inns', value: fmtInt(tempo.innings_without_boundary), sub: `of ${fmtInt(p.innings)} innings` },
          ]} />
        </Panel>
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        <Panel title="Response to dot-ball pressure" subtitle="Outcome of the next ball faced after a run of consecutive dots. Baseline dismissal rate is the share of all balls that end in a dismissal." bodyClassName="p-3"
          footer={`${fmtPct(pr.dismissals_after_two_dots_share, 0)} of dismissals came after two or more dots (${pr.dismissals_after_two_dots} of ${t.dismissals}). After hitting a boundary: SR ${fmtDec(pr.after_boundary.strike_rate, 0)}, boundary ${fmtPct(pr.after_boundary.boundary_percentage)}, out ${fmtPct(pr.after_boundary.dismissal_rate, 2)} per ball.`}>
          <DataTable dense pageSize={0} rows={pr.by_dot_streak} rowKey={r => r.streak} columns={[
            { key: 'streak', label: 'Dots before', render: r => r.streak === '0' ? 'None' : `${r.streak} dot${r.streak === '1' ? '' : 's'}` },
            { key: 'balls', label: 'Balls', align: 'right', render: r => fmtInt(r.balls) },
            { key: 'strike_rate', label: 'SR', align: 'right', render: r => fmtDec(r.strike_rate, 0) },
            { key: 'boundary_percentage', label: 'Bnd %', align: 'right', render: r => fmtPct(r.boundary_percentage) },
            { key: 'dot_percentage', label: 'Dot %', align: 'right', render: r => fmtPct(r.dot_percentage) },
            { key: 'dismissal_rate', label: 'Out / ball', align: 'right', render: r => fmtPct(r.dismissal_rate, 2),
              className: r => (r.dismissal_rate ?? 0) > (pr.baseline_dismissal_rate ?? 0) * 1.4 && r.balls >= 40 ? 'text-neg' : '' },
          ]} />
          <p className="px-2 pt-2 text-2xs text-slate-500">Baseline: out on {fmtPct(pr.baseline_dismissal_rate, 2)} of balls.</p>
        </Panel>
        <div className="grid gap-4">
          <BarChart title="Where the runs come from" subtitle="Share of runs by scoring shot." sample={t.runs} sampleUnit="runs"
            data={mix.shots.map((s, i) => ({ label: `${s.shot} · ${fmtInt(s.balls)} balls`, value: s.run_share, color: PALETTE[i % PALETTE.length] }))} formatter={v => fmtPct(v, 0)} unit="Run share" />
          <KpiGrid cols="grid-cols-2 sm:grid-cols-4 xl:grid-cols-2 2xl:grid-cols-4" items={[
            { label: 'Scoring shots', value: fmtPct(mix.scoring_shot_percentage, 0), sub: 'balls not dots' },
            { label: 'Rotation', value: fmtPct(mix.rotation_percentage, 0), sub: '1s, 2s & 3s' },
            { label: 'Balls / boundary', value: fmtDec(mix.balls_per_boundary, 1) },
            { label: 'Balls / six', value: fmtDec(mix.balls_per_six, 0), sub: `${fmtPct(mix.six_share_of_boundaries, 0)} of boundaries` },
          ]} />
        </div>
      </div>

      {p.phases.length > 0 && (
        <Panel title="Phase profile" subtitle="Ball share shows where the batter does most of the work." bodyClassName="p-3">
          <DataTable dense pageSize={0} rows={p.phases} rowKey={r => r.phase} columns={[
            { key: 'phase', label: 'Phase', render: r => r.phase[0].toUpperCase() + r.phase.slice(1) },
            { key: 'ball_share', label: 'Ball share', align: 'right', render: r => fmtPct(r.ball_share, 0) },
            { key: 'balls', label: 'Balls', align: 'right', render: r => fmtInt(r.balls) },
            { key: 'strike_rate', label: 'SR', align: 'right', render: r => fmtDec(r.strike_rate, 1) },
            { key: 'average', label: 'Avg', align: 'right', render: r => fmtDec(r.average, 1) },
            { key: 'boundary_percentage', label: 'Bnd %', align: 'right', render: r => fmtPct(r.boundary_percentage) },
            { key: 'dot_percentage', label: 'Dot %', align: 'right', render: r => fmtPct(r.dot_percentage) },
            { key: 'balls_per_dismissal', label: 'Balls / out', align: 'right', render: r => fmtDec(r.balls_per_dismissal, 0) },
          ]} />
        </Panel>
      )}

      <Panel title="Against bowler types" subtitle={`Stored bowling styles grouped into tactical families; ${fmtPct(p.bowler_families.coverage_percentage, 0)} of balls faced come from classified bowlers.`} bodyClassName="p-3">
        <DataTable dense pageSize={0} rows={p.bowler_families.rows} rowKey={r => r.family} initialSort={{ key: 'balls', dir: 'desc' }} rowClassName={r => r.balls < 30 || r.family === 'Unclassified' ? 'opacity-60' : ''} columns={[
          { key: 'family', label: 'Bowler type' },
          { key: 'balls', label: 'Balls', align: 'right', render: r => fmtInt(r.balls) },
          { key: 'strike_rate', label: 'SR', align: 'right', render: r => fmtDec(r.strike_rate, 1), className: r => r.balls >= 60 && t.strike_rate && r.strike_rate ? (r.strike_rate >= t.strike_rate * 1.15 ? 'text-pos' : r.strike_rate <= t.strike_rate * 0.85 ? 'text-neg' : '') : '' },
          { key: 'average', label: 'Avg', align: 'right', render: r => fmtDec(r.average, 1) },
          { key: 'balls_per_dismissal', label: 'Balls / out', align: 'right', render: r => fmtDec(r.balls_per_dismissal, 0), className: r => r.dismissals >= 4 && t.balls_per_dismissal && r.balls_per_dismissal && r.balls_per_dismissal <= t.balls_per_dismissal * 0.7 ? 'text-neg' : '' },
          { key: 'dismissals', label: 'Outs', align: 'right' },
          { key: 'boundary_percentage', label: 'Bnd %', align: 'right', render: r => fmtPct(r.boundary_percentage) },
          { key: 'dot_percentage', label: 'Dot %', align: 'right', render: r => fmtPct(r.dot_percentage) },
          { key: 'sample', label: 'Sample', sortable: false, render: r => <SampleBadge n={r.balls} unit="balls" low={60} ok={200} /> },
        ]} />
      </Panel>

      <div className="grid gap-4 xl:grid-cols-2">
        <Panel title="Arrival situation" subtitle={`Typically bats at ${isValue(sit.typical_position) ? `No. ${fmtDec(sit.typical_position, 0)}` : DASH}, arriving around over ${fmtDec(sit.median_entry_over, 1)} with ${fmtDec(sit.median_wickets_at_entry, 0)} down (medians).`} bodyClassName="p-3">
          <SituationTable rows={sit.by_entry_stage} title="Arrived during" />
          <SituationTable rows={sit.by_wickets_at_entry} title="Wickets down on arrival" />
        </Panel>
        <Panel title={fam === 'long' ? 'By innings of the match' : 'Setting vs chasing, and in wins'} subtitle="Team result splits show what the batter's output looks like in winning causes." bodyClassName="p-3"
          footer={p.conversions.map(c => `${c.from}→${c.to}: ${fmtPct(c.rate, 0)} (${c.converted}/${c.innings_reaching})`).join(' · ') || null}>
          <SituationTable rows={sit.by_innings} title={fam === 'long' ? 'Innings' : 'Match innings'} />
          {sit.by_result && <SituationTable rows={sit.by_result} title="Team result" />}
        </Panel>
      </div>

      {p.dismissal_types.length > 0 && (
        <DonutChart title="How the batter gets out" subtitle="Dismissals by mode in this sample." data={p.dismissal_types.map(d => ({ label: d.type, value: d.count }))} sample={t.dismissals} sampleUnit="dismissals" centerLabel="OUTS" />
      )}
    </div>
  );
}

function SituationTable({ rows, title }) {
  return (
    <DataTable dense pageSize={0} rows={rows} rowKey={r => r.label} rowClassName={r => (r.innings < 5 ? 'opacity-50' : '')} columns={[
      { key: 'label', label: title, sortable: false },
      { key: 'innings', label: 'Inns', align: 'right', sortable: false },
      { key: 'runs_per_innings', label: 'Runs / inns', align: 'right', sortable: false, render: r => fmtDec(r.runs_per_innings, 1) },
      { key: 'average', label: 'Avg', align: 'right', sortable: false, render: r => fmtDec(r.average, 1) },
      { key: 'strike_rate', label: 'SR', align: 'right', sortable: false, render: r => fmtDec(r.strike_rate, 1) },
    ]} />
  );
}

/* ================================================================ bowling */

function BowlingStyle({ p, plan, fam }) {
  const t = p.totals, pr = p.pressure, d = p.discipline, wp = p.wicket_profile;
  return (
    <div className="space-y-5">
      <DnaHeader p={p} kind="Bowling" plan={plan} planTitle="How to use this bowler" />
      <InsightsPanel items={p.insights} />

      {p.usage_by_over.length > 0 && (
        <ColumnChart title="When the captain turns to this bowler" subtitle="Bars: overs bowled at each over of the innings. Line: economy in that over (shown where 3+ overs bowled)."
          sample={t.overs} sampleUnit="overs" xLabel="Over of innings" yLabel="Overs bowled" y2Label="Economy"
          data={p.usage_by_over.map(o => ({ label: o.over, value: o.overs, line: o.overs >= 3 ? o.economy : null,
            tip: <TipBox title={`Over ${o.over}`} rows={[['Overs bowled', fmtInt(o.overs)], ['Economy', fmtDec(o.economy, 2)], ['Wickets', fmtInt(o.wickets)], ['Dot %', fmtPct(o.dot_percentage)]]} /> }))}
          barLabel="Overs bowled" lineLabel="Economy" formatter={v => fmtInt(v)} lineFormatter={v => fmtDec(v, 1)} color={PALETTE[2]} lineColor={PALETTE[3]} height={250} />
      )}

      <div className="grid gap-4 xl:grid-cols-2">
        {p.phases.length > 0 && (
          <Panel title="Phase profile" subtitle="Ball share shows how the bowler is deployed." bodyClassName="p-3">
            <DataTable dense pageSize={0} rows={p.phases} rowKey={r => r.phase} columns={[
              { key: 'phase', label: 'Phase', render: r => r.phase[0].toUpperCase() + r.phase.slice(1) },
              { key: 'ball_share', label: 'Share', align: 'right', render: r => fmtPct(r.ball_share, 0) },
              { key: 'economy', label: 'Econ', align: 'right', render: r => fmtDec(r.economy, 2) },
              { key: 'strike_rate', label: 'SR', align: 'right', render: r => fmtDec(r.strike_rate, 1) },
              { key: 'dot_percentage', label: 'Dot %', align: 'right', render: r => fmtPct(r.dot_percentage) },
              { key: 'boundary_percentage', label: 'Bnd %', align: 'right', render: r => fmtPct(r.boundary_percentage) },
              { key: 'wickets', label: 'Wkts', align: 'right' },
            ]} />
          </Panel>
        )}
        <Panel title={fam === 'long' ? 'Spell workload' : 'Workload: nth over of the innings'}
          subtitle={fam === 'long' ? `Economy by over within a spell (${fmtInt(p.spells.count)} spells, average ${fmtDec(p.spells.average_length, 1)} overs).` : `Phase-adjusted delta compares each over with the bowler's own economy in the same phase, so a 4th over at the death is judged against death bowling.`} bodyClassName="p-3">
          <DataTable dense pageSize={0} rows={p.spells.by_position} rowKey={r => r.position} columns={[
            { key: 'position', label: fam === 'long' ? 'Over of spell' : 'Bowler\'s over', sortable: false },
            { key: 'overs', label: 'Overs', align: 'right', sortable: false, render: r => fmtInt(r.overs) },
            { key: 'economy', label: 'Econ', align: 'right', sortable: false, render: r => fmtDec(r.economy, 2) },
            ...(fam === 'long' ? [] : [{ key: 'phase_adjusted_economy_delta', label: 'vs phase avg', align: 'right', sortable: false, render: r => fmtSigned(r.phase_adjusted_economy_delta),
              className: r => (r.phase_adjusted_economy_delta ?? 0) >= 0.5 ? 'text-neg' : (r.phase_adjusted_economy_delta ?? 0) <= -0.5 ? 'text-pos' : '' }]),
            { key: 'strike_rate', label: 'SR', align: 'right', sortable: false, render: r => fmtDec(r.strike_rate, 1) },
            { key: 'wickets', label: 'Wkts', align: 'right', sortable: false },
          ]} />
        </Panel>
      </div>

      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        <DonutChart title="Who the wickets are" subtitle="Victims by batting position in the innings." data={wp.victims.filter(v => v.count).map(v => ({ label: v.group, value: v.count }))} sample={t.wickets} sampleUnit="wickets" centerLabel="WICKETS" />
        <BarChart title="How wickets fall" subtitle={`Bowled + lbw = ${fmtPct(wp.stumps_share, 0)} of wickets (attacking the stumps).`} sample={t.wickets} sampleUnit="wickets"
          data={wp.types.map((x, i) => ({ label: `${x.type} · ${x.count}`, value: x.share, color: PALETTE[i % PALETTE.length] }))} formatter={v => fmtPct(v, 0)} unit="Share of wickets" />
        <Panel title="Pressure & discipline" subtitle="How the bowler reacts after being hit, and how often extras leak.">
          <KpiGrid cols="grid-cols-2" items={[
            { label: 'Dot % after a boundary', value: fmtPct(pr.after_boundary.dot_percentage, 0), sub: `overall ${fmtPct(t.dot_percentage, 0)}`, tone: (pr.after_boundary.dot_percentage ?? 0) >= (t.dot_percentage ?? 0) ? 'pos' : 'neg' },
            { label: 'Boundary % after a boundary', value: fmtPct(pr.after_boundary.boundary_percentage, 0), sub: `overall ${fmtPct(t.boundary_percentage, 0)}` },
            { label: 'Pressure wickets', value: fmtPct(pr.wickets_after_two_dots_share, 0), sub: 'after 2+ dots' },
            { label: 'Wides + no-balls', value: fmtDec(d.illegal_per_100, 1), sub: `per 100 balls · ${d.wides}w ${d.no_balls}nb` },
          ]} />
        </Panel>
      </div>

      <Panel title={fam === 'long' ? 'By innings of the match' : 'Bowling first vs defending'} bodyClassName="p-3">
        <DataTable dense pageSize={0} rows={p.situations} rowKey={r => r.label} columns={[
          { key: 'label', label: 'Situation', sortable: false },
          { key: 'legal_balls', label: 'Overs', align: 'right', sortable: false, render: r => `${Math.floor(r.legal_balls / 6)}.${r.legal_balls % 6}` },
          { key: 'economy', label: 'Econ', align: 'right', sortable: false, render: r => fmtDec(r.economy, 2) },
          { key: 'average', label: 'Avg', align: 'right', sortable: false, render: r => fmtDec(r.average, 1) },
          { key: 'strike_rate', label: 'SR', align: 'right', sortable: false, render: r => fmtDec(r.strike_rate, 1) },
          { key: 'wickets', label: 'Wkts', align: 'right', sortable: false },
        ]} />
      </Panel>
    </div>
  );
}

function TipBox({ title, rows }) {
  return (
    <div>
      <div className="mb-0.5 font-semibold text-white">{title}</div>
      {rows.map(([k, v]) => <div key={k} className="flex justify-between gap-3"><span className="text-slate-400">{k}</span><span className="num">{v}</span></div>)}
    </div>
  );
}
