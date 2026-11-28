/**
 * Unified cricket search: AI search (natural language, via the Records
 * assistant) and Advanced search (structured filters over the existing
 * endpoints) as two modes of one panel. The chosen mode, filters and last
 * answer persist for the browser session, so returning from a result keeps
 * the search where it was.
 */
import { useEffect, useState } from 'react';
import { recordsOptions } from '../../../services/api';
import Icon from '../../../components/icons';
import AiSearch from './AiSearch';
import AdvancedSearch from './AdvancedSearch';
import { useSessionState } from './searchUi';

const MODES = [
  { id: 'ai', label: 'AI search', icon: 'sparkle', hint: 'Ask in plain English' },
  { id: 'advanced', label: 'Advanced search', icon: 'filter', hint: 'Filter players, teams, venues, matches and records' },
];

export default function UnifiedSearch() {
  const [mode, setMode] = useSessionState('cpi.dashboard.search.mode', 'ai');
  const [popular, setPopular] = useState([]);
  const [restore, setRestore] = useState(0);
  useEffect(() => { recordsOptions().then(o => setPopular(o?.popular || [])).catch(() => {}); }, []);
  // "Continue where you left off" writes a saved search to session storage, then asks us to reload it.
  useEffect(() => {
    const onRestore = () => {
      try { setMode(JSON.parse(sessionStorage.getItem('cpi.dashboard.search.mode') || '"advanced"')); } catch { setMode('advanced'); }
      setRestore(n => n + 1);
    };
    window.addEventListener('cpi:restore-search', onRestore);
    return () => window.removeEventListener('cpi:restore-search', onRestore);
  }, [setMode]);
  const index = Math.max(0, MODES.findIndex(m => m.id === mode));

  return (
    <section aria-labelledby="cpi-search-title" className="glass rounded-[24px] p-4 sm:p-5">
      <div className="mb-3.5 flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h2 id="cpi-search-title" className="text-[17px] font-semibold tracking-[-0.02em] text-white">Search cricket</h2>
          <p className="mt-0.5 text-xs text-slate-500">{MODES[index].hint}. Every figure comes from CPI’s ball-by-ball database.</p>
        </div>
        <div role="tablist" aria-label="Search mode" className="segmented relative w-full sm:w-auto">
          <span aria-hidden="true" className="segment-thumb" style={{ left: 3, width: 'calc(50% - 4px)', transform: `translateX(calc(${index * 100}% + ${index * 2}px))` }} />
          {MODES.map(m => (
            <button key={m.id} type="button" role="tab" aria-selected={mode === m.id} onClick={() => setMode(m.id)}
              className="segment h-8 flex-1 gap-1.5 px-4 text-[13px] sm:w-[9.5rem] sm:flex-none">
              <Icon name={m.icon} size={14} className={mode === m.id ? 'text-accent' : ''} />{m.label}
            </button>
          ))}
        </div>
      </div>
      {mode === 'ai' ? <AiSearch popular={popular} /> : <AdvancedSearch key={restore} />}
    </section>
  );
}
