/**
 * Records chat: ask anything, however vaguely, and follow up ("what about England?").
 *
 * A small local model (Ollama) only rephrases the message into a search the records interpreter
 * understands. The engine computes every figure and the reply is written from its rows, so nothing
 * shown here is made up by the model. Each answer links to the full, editable search in the explorer.
 */
import { useEffect, useRef, useState } from 'react';
import { recordsChat, recordsChatStatus } from '../../services/api';
import { Button } from '../../components/ui';
import Icon from '../../components/icons';
import { MetricCell } from './recordsUi';

const CHAT_KEY = 'cpi.records.chat';
const readJson = (k, d) => { try { const v = JSON.parse(localStorage.getItem(k) || 'null'); return v ?? d; } catch { return d; } };
const writeJson = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* storage unavailable */ } };

const STARTERS = [
  "Who's the best spinner in India?",
  'How good was Kohli down under?',
  'Who scored big on Test debut?',
  'Best finisher in the IPL',
  'Most ODI runs chasing since 2015',
  'Rohit Sharma ODI runs year by year',
];

/** Keep only what the conversation needs (results are large; the last few stay for display). */
const slim = turns => turns.slice(-30).map((t, i, all) => (i < all.length - 6 ? { ...t, result: null } : t));

export default function RecordsChat({ onOpenSearch }) {
  const [turns, setTurns] = useState(() => readJson(CHAT_KEY, []));
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState(null);
  const end = useRef(null);
  const ctrl = useRef(null);

  useEffect(() => { recordsChatStatus().then(setStatus).catch(() => setStatus({ available: false, reason: "Couldn't reach the CPI API." })); }, []);
  useEffect(() => { writeJson(CHAT_KEY, slim(turns)); end.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }); }, [turns]);
  useEffect(() => () => ctrl.current?.abort(), []);

  const send = async raw => {
    const message = (raw ?? text).trim();
    if (!message || busy) return;
    setText('');
    const history = turns.flatMap(t => [{ role: 'user', content: t.message },
      ...(t.answer ? [{ role: 'assistant', content: t.answer, question: t.question || null }] : [])]).slice(-10);
    const pending = { id: Date.now(), message, pending: true };
    setTurns(ts => [...ts, pending]);
    setBusy(true);
    ctrl.current = new AbortController();
    try {
      const res = await recordsChat({ message, history }, ctrl.current.signal);
      setTurns(ts => ts.map(t => (t.id === pending.id ? { ...res, id: t.id, query: res.interpretation?.query || null } : t)));
      if (res.llm_available !== undefined) setStatus(s => ({ ...(s || {}), available: res.llm_available, model: res.model || s?.model }));
    } catch (e) {
      if (e.name === 'AbortError') return;
      setTurns(ts => ts.map(t => (t.id === pending.id ? { ...t, pending: false, error: e.message } : t)));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="panel flex min-h-[32rem] flex-col overflow-hidden p-0">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-line-soft px-4 py-3 sm:px-5">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold text-white">Ask the records assistant</h2>
          <p className="text-2xs text-slate-500">Ask loosely and follow up. Every number comes from CPI's match data, not from the model.</p>
        </div>
        <div className="flex items-center gap-2">
          <ModelStatus status={status} />
          {turns.length > 0 && <Button size="xs" variant="ghost" onClick={() => { ctrl.current?.abort(); setTurns([]); setBusy(false); }}>New chat</Button>}
        </div>
      </header>

      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-5 sm:px-5" aria-live="polite">
        {!turns.length && (
          <div className="space-y-3">
            <p className="text-sm text-slate-300">Try one of these, or ask your own:</p>
            <div className="flex flex-wrap gap-2">
              {STARTERS.map(q => <button key={q} type="button" onClick={() => send(q)} className="chip hover:border-line-strong hover:text-white"><Icon name="sparkle" size={11} />{q}</button>)}
            </div>
          </div>
        )}
        {turns.map(t => <Turn key={t.id} turn={t} onOpenSearch={onOpenSearch} />)}
        <div ref={end} />
      </div>

      <form onSubmit={e => { e.preventDefault(); send(); }} className="flex items-center gap-2 border-t border-line-soft p-3">
        <input value={text} onChange={e => setText(e.target.value)} maxLength={400} disabled={busy}
          placeholder={turns.length ? 'Follow up, e.g. “what about in England?”' : 'Ask anything about records, players or teams'}
          aria-label="Message the records assistant" className="h-11 min-w-0 flex-1 rounded-full px-4 text-sm" />
        <Button type="submit" variant="primary" disabled={!text.trim() || busy} className="h-11 shrink-0 rounded-full px-5">{busy ? 'Thinking…' : 'Send'}</Button>
      </form>
    </div>
  );
}

function ModelStatus({ status }) {
  if (!status) return null;
  const on = status.available;
  return (
    <span className="chip text-3xs" title={on ? `Vague questions and follow-ups are rephrased by ${status.model} running locally in Ollama.` : status.reason}>
      <span className={`h-1.5 w-1.5 rounded-full ${on ? 'bg-pos' : 'bg-warn'}`} aria-hidden="true" />
      {on ? `${status.model} · local` : 'Model offline · plain questions only'}
    </span>
  );
}

function Turn({ turn, onOpenSearch }) {
  return (
    <div className="space-y-2">
      <div className="flex justify-end">
        <p className="max-w-[85%] rounded-[18px] rounded-br-md bg-accent-muted px-3.5 py-2 text-sm text-white">{turn.message}</p>
      </div>
      <div className="flex gap-2.5">
        <span className="mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-full bg-accent/10 text-accent-soft" aria-hidden="true"><Icon name="records" size={14} /></span>
        <div className="min-w-0 flex-1 space-y-2.5">
          {turn.pending && <p className="animate-pulse text-sm text-slate-400">Searching the records…</p>}
          {turn.error && <p className="text-sm text-warn-soft">{turn.error}</p>}
          {turn.answer && <p className="text-sm leading-relaxed text-slate-100">{turn.answer}</p>}
          {turn.note && <p className="text-2xs text-slate-500"><Icon name="info" size={11} className="mr-1 inline" />{turn.note}</p>}
          {turn.interpretation?.ok && (
            <div className="flex flex-wrap gap-1.5">
              {turn.interpretation.chips.map((c, i) => (
                <span key={`${c.field}-${i}`} className={`chip text-3xs ${c.source === 'default' ? 'border-dashed text-slate-400' : ''}`}><span className="text-slate-500">{c.label}</span>{c.value}</span>
              ))}
            </div>
          )}
          {turn.result && <MiniResult result={turn.result} />}
          {turn.query && (
            <button type="button" onClick={() => onOpenSearch(turn.query, turn.question || turn.message)}
              className="inline-flex items-center gap-1 text-2xs font-medium text-accent-soft hover:text-white">
              Open full table and filters<Icon name="arrowRight" size={12} />
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

/** The first few rows of an engine result, read-only. */
function MiniResult({ result }) {
  const m = result.metric;
  if (result.groups) {
    const groups = result.groups.filter(g => g.rows.length).slice(0, 8);
    return (
      <Table head={['Group', 'Player', m.short || m.label]}
        rows={groups.map(g => [g.group, g.rows[0].player.name, <MetricCell key="v" meta={m} value={g.rows[0].metric_value} status={g.rows[0].status?.[m.key]} />])}
        more={result.groups.length > 8 ? `${result.groups.length - 8} more groups` : null} />
    );
  }
  const rows = (result.rows || []).slice(0, 5);
  if (!rows.length) return null;
  if (result.kind !== 'player') {
    return (
      <Table head={['#', 'Player', m.short || 'Value', 'Opposition', 'Date']}
        rows={rows.map(r => [r.rank, r.player.name, <span key="v" className="font-semibold text-white">{r.metric_value}</span>, r.match.opposition ? `v ${r.match.opposition}` : '—', String(r.match.date).slice(0, 10)])}
        more={result.total > 5 ? `${(result.total - 5).toLocaleString()} more` : null} />
    );
  }
  return (
    <Table head={['#', 'Player', m.short || m.label]}
      rows={rows.map(r => [`${r.tied ? '=' : ''}${r.rank}`, r.player.name, <MetricCell key="v" meta={m} value={r.metric_value} status={r.status?.[m.key]} strong />])}
      more={result.total > 5 ? `${(result.total - 5).toLocaleString()} more` : null} />
  );
}

function Table({ head, rows, more }) {
  return (
    <div className="overflow-x-auto rounded-2xl border border-line-soft">
      <table className="w-full text-xs">
        <thead><tr className="bg-surface-raised text-3xs text-slate-500">{head.map((h, i) => <th key={h} className={`px-3 py-1.5 font-medium ${i === head.length - 1 || h === '#' ? 'text-right' : 'text-left'}`}>{h}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-t border-line-soft">
              {r.map((c, j) => <td key={j} className={`num px-3 py-1.5 ${j === 0 && head[0] === '#' ? 'text-right text-slate-500' : ''} ${j === r.length - 1 ? 'text-right' : 'text-slate-300'}`}>{c}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
      {more && <p className="border-t border-line-soft px-3 py-1.5 text-3xs text-slate-500">{more}</p>}
    </div>
  );
}

