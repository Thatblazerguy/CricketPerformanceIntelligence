/**
 * AI search: natural-language cricket questions, answered on the dashboard.
 *
 * Uses the existing Records assistant (POST /records/chat): the deterministic
 * interpreter reads the question (a local model may rephrase follow-ups), and
 * the records engine computes every figure. Nothing is calculated here.
 * Each answer shows how the question was read and opens in the Records
 * Explorer with every filter editable.
 */
import { useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { recordsChat } from '../../../services/api';
import { MatchLink, PlayerLink } from '../../../components/ui';
import Icon from '../../../components/icons';
import { readJson, rememberQuestion, RECORDS_HISTORY_KEY, writeJson } from '../../../lib/activity';
import { askUrl, recordsUrl } from '../../../lib/recordsLink';
import { fmtValue, ReadChip, ResultsFrame, SuggestionRow, useSessionState } from './searchUi';

/** Shown until the records catalogue's own popular questions load. */
const STARTERS = [
  'Most Test hundreds by Indians in SENA',
  'Best Indian Test batters in Australia since 2010',
  'Highest strike rates in T20Is in India',
  'Most wickets in overseas Tests between 2010 and 2025',
];

/** Keep stored replies small: the dashboard shows ten rows and links to the rest. */
const slimReply = r => r && ({ ...r, result: r.result ? { ...r.result, rows: (r.result.rows || []).slice(0, 10), chart: undefined } : null });

export function AnswerRows({ result, initial = 5 }) {
  const [expanded, setExpanded] = useState(false);
  const all = result.rows || [];
  if (!all.length) return null;
  const rows = expanded ? all : all.slice(0, initial);
  const more = all.length > initial && (
    <button type="button" onClick={() => setExpanded(e => !e)} className="w-full border-t border-line-soft py-2 text-center text-2xs font-medium text-slate-400 transition-colors hover:bg-white/[0.03] hover:text-slate-100">
      {expanded ? 'Show fewer' : `Show ${all.length - initial} more`}
    </button>
  );
  const metric = result.metric || {};
  if (rows[0]?.match) {
    // Single-innings / single-match records.
    return (
      <>
      <ol className="divide-y divide-line-soft">
        {rows.map((r, i) => (
          <li key={`${r.player?.id}-${r.match?.match_id}-${i}`} className="grid grid-cols-[1.75rem_1fr_auto] items-center gap-x-3 px-4 py-2">
            <span className="num text-2xs text-slate-500">{r.rank}</span>
            <div className="min-w-0">
              <PlayerLink id={r.player?.id} name={r.player?.name} className="truncate text-[13px]" />
              <div className="truncate text-2xs text-slate-500">
                {r.match?.team} v {r.match?.opposition} · {r.match?.venue?.split(',')[0]} · {r.match?.format}
              </div>
            </div>
            <div className="text-right">
              <div className="num text-[13px] font-semibold text-white">{fmtValue(r.metric_value, metric.format)}</div>
              {r.match?.match_id && <MatchLink id={r.match.match_id} className="num text-3xs text-slate-500">{r.match.date}</MatchLink>}
            </div>
          </li>
        ))}
      </ol>
      {more}
      </>
    );
  }
  const extra = (result.columns || []).filter(c => c.key !== metric.key && ['matches', 'innings', 'bowl_innings', 'batting_average', 'strike_rate', 'bowling_average', 'economy', 'runs', 'wickets'].includes(c.key)).slice(0, 3);
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[30rem] text-[13px]">
        <thead>
          <tr className="text-2xs text-slate-500">
            <th className="w-10 px-4 py-2 text-left font-medium">#</th>
            <th className="py-2 text-left font-medium">Player</th>
            {extra.map(c => <th key={c.key} className="py-2 pl-3 text-right font-medium">{c.short || c.label}</th>)}
            <th className="py-2 pl-3 pr-4 text-right font-medium text-accent">{metric.short || metric.label}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(r => (
            <tr key={r.player?.id || r.rank} className="border-t border-line-soft">
              <td className="num px-4 py-2 text-2xs text-slate-500">{r.rank}{r.tied ? '=' : ''}</td>
              <td className="max-w-0 py-2">
                <PlayerLink id={r.player?.id} name={r.player?.name} className="block truncate" />
                <span className="block truncate text-2xs text-slate-500">{(r.teams || []).join(', ') || r.player?.nationality || ''}</span>
              </td>
              {extra.map(c => <td key={c.key} className="num py-2 pl-3 text-right text-slate-400">{fmtValue(r.values?.[c.key], c.format)}</td>)}
              <td className="num py-2 pl-3 pr-4 text-right font-semibold text-white">{fmtValue(r.metric_value ?? r.values?.[metric.key], metric.format)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {more}
    </div>
  );
}

export default function AiSearch({ popular = [] }) {
  const [text, setText] = useState('');
  const [turns, setTurns] = useSessionState('cpi.dashboard.ai.turns', []);
  const [reply, setReply] = useSessionState('cpi.dashboard.ai.reply', null);
  const [history, setHistory] = useState(() => readJson(RECORDS_HISTORY_KEY, []));
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const ctrl = useRef(null);
  const input = useRef(null);

  const ask = async raw => {
    const message = (raw ?? text).trim();
    if (!message || loading) return;
    ctrl.current?.abort();
    ctrl.current = new AbortController();
    setLoading(true); setError(null);
    try {
      const r = await recordsChat({ message, history: turns.slice(-10) }, ctrl.current.signal);
      setReply(slimReply(r));
      setTurns(t => [...t, { role: 'user', content: message }, { role: 'assistant', content: r.answer || '', question: r.question || null }].slice(-20));
      if (r.result) setHistory(rememberQuestion(r.question || message));
      setText('');
    } catch (e) {
      if (e.name !== 'AbortError') setError(e.message || 'The records assistant could not answer.');
    } finally { setLoading(false); }
  };

  const reset = () => { ctrl.current?.abort(); setReply(null); setTurns([]); setText(''); setError(null); input.current?.focus(); };

  const interp = reply?.interpretation;
  const result = reply?.result;
  const followUp = turns.length > 0;
  const suggested = (popular.length ? popular.map(p => ({ label: p.question, tag: p.tag })) : STARTERS.map(q => ({ label: q }))).slice(0, 6);
  const recent = history.slice(0, 5).map(h => ({ key: h.q, label: h.q, icon: 'refresh' }));

  return (
    <div>
      <form onSubmit={e => { e.preventDefault(); ask(); }} className="flex flex-col gap-2 sm:flex-row">
        <div className="relative min-w-0 flex-1">
          <Icon name="sparkle" size={17} className="pointer-events-none absolute left-4 top-1/2 -translate-y-1/2 text-accent" />
          <input ref={input} type="search" value={text} onChange={e => setText(e.target.value)} maxLength={400}
            aria-label={followUp ? 'Ask a follow-up question' : 'Ask a cricket question'}
            placeholder={followUp ? 'Ask a follow-up, e.g. “what about England?” or “only since 2015”' : 'Ask anything, e.g. Most hundreds by Indian players in SENA countries'}
            className="h-12 w-full pl-11 pr-4 text-[15px]" />
        </div>
        <div className="flex gap-2">
          <button type="submit" disabled={loading || !text.trim()} className="btn btn-primary h-12 flex-1 px-6 text-[14px] sm:flex-none">
            {loading ? <span className="h-4 w-4 animate-spin rounded-full border-2 border-current border-r-transparent" aria-hidden="true" /> : <Icon name="arrowRight" size={16} />}
            {loading ? 'Reading…' : followUp ? 'Follow up' : 'Ask'}
          </button>
          {followUp && <button type="button" onClick={reset} className="btn btn-secondary h-12 px-4" title="Start a new question">New</button>}
        </div>
      </form>

      {!reply && !loading && (
        <div className="mt-3 grid gap-3 lg:grid-cols-[1.4fr_1fr]">
          <SuggestionRow title="Suggested questions" items={suggested} icon="sparkle" onPick={it => { setText(it.label); ask(it.label); }} />
          <SuggestionRow title="Recent questions" items={recent} onPick={it => ask(it.label)}
            onClear={() => { writeJson(RECORDS_HISTORY_KEY, []); setHistory([]); }} />
        </div>
      )}

      {error && <p role="alert" className="mt-3 rounded-xl border border-neg/30 bg-neg/[0.08] px-3.5 py-2.5 text-[13px] text-neg-soft">{error}</p>}

      {reply && (
        <div className={`transition-opacity duration-200 ${loading ? 'opacity-60' : ''}`} aria-live="polite">
          <div className="mt-4 flex gap-3">
            <span className="mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-full bg-accent/[0.12] text-accent"><Icon name="sparkle" size={14} /></span>
            <div className="min-w-0 flex-1">
              <p className="text-[14px] leading-relaxed text-slate-100">{reply.answer}</p>
              {reply.source === 'model' && reply.question && reply.question !== reply.message && (
                <p className="mt-1 text-2xs text-slate-500">Rephrased by the local model as “{reply.question}”. The figures come from the records engine.</p>
              )}
              {reply.note && <p className="mt-1 text-2xs text-slate-500">{reply.note}</p>}
            </div>
          </div>

          {interp?.chips?.length > 0 && (
            <div className="mt-3 pl-10">
              <div className="mb-1.5 text-2xs font-medium text-slate-500">How CPI read this</div>
              <div className="flex flex-wrap gap-1.5">
                {interp.chips.map((c, i) => <ReadChip key={`${c.field}-${i}`} label={c.label} value={c.value} assumed={c.source === 'default'} />)}
              </div>
              {(interp.warnings?.length > 0 || interp.ignored?.length > 0) && (
                <div className="mt-2 space-y-1 text-2xs text-warn">
                  {interp.warnings?.map(w => <p key={w} className="flex gap-1.5"><Icon name="info" size={12} className="mt-px shrink-0" />{w}</p>)}
                  {interp.ignored?.length > 0 && <p className="flex gap-1.5 text-slate-500"><Icon name="info" size={12} className="mt-px shrink-0" />Not used: {interp.ignored.join(', ')}. Rephrase or refine the filters in the Records Explorer.</p>}
                </div>
              )}
            </div>
          )}

          {result && (
            <ResultsFrame title={result.metric?.label || 'Results'}
              meta={`${(result.total ?? 0).toLocaleString()} ${result.total === 1 ? 'result' : 'results'}${result.elapsed_ms != null ? ` · ${result.cached ? 'cached' : `${Math.round(result.elapsed_ms)} ms`}` : ''}`}
              action={<Link to={recordsUrl(result.query, reply.question || reply.message)} className="btn btn-ghost btn-xs">Refine in Records Explorer <Icon name="arrowRight" size={12} /></Link>}>
              {(result.rows || []).length ? <AnswerRows result={result} />
                : <p className="px-4 py-6 text-center text-[13px] text-slate-500">No players match these filters. Try a wider format or date range.</p>}
            </ResultsFrame>
          )}

          {!result && interp?.ok === false && (
            <p className="mt-3 pl-10 text-2xs text-slate-500">
              Try naming a statistic (runs, hundreds, wickets, average…) and a place, format or team. <Link to={askUrl(reply.message)} className="link">Open in Records Explorer</Link>
            </p>
          )}
        </div>
      )}
    </div>
  );
}
