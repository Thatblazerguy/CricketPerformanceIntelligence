/**
 * Small building blocks shared by the dashboard's AI and Advanced search modes.
 */
import { useEffect, useId, useRef, useState } from 'react';
import Icon from '../../../components/icons';

export const fmtValue = (v, format) => {
  if (v === null || v === undefined || v === '') return '—';
  if (typeof v === 'string') return v;
  if (format === 'pct') return `${Number(v).toFixed(1)}%`;
  if (format === 'dec1') return Number(v).toFixed(1);
  if (format === 'dec2') return Number(v).toFixed(2);
  return Number(v).toLocaleString();
};

/** Session-scoped state, so search survives a visit to a result page and back. */
export function useSessionState(key, initial) {
  const [value, setValue] = useState(() => {
    try { const v = JSON.parse(sessionStorage.getItem(key) || 'null'); return v ?? initial; } catch { return initial; }
  });
  useEffect(() => {
    try { sessionStorage.setItem(key, JSON.stringify(value)); } catch { /* storage unavailable or full */ }
  }, [key, value]);
  return [value, setValue];
}

/** Removable filter pill. */
export function FilterPill({ label, value, onRemove }) {
  return (
    <span className="inline-flex h-7 max-w-full items-center gap-1.5 rounded-full border border-accent/25 bg-accent/[0.08] pl-3 pr-1 text-xs">
      <span className="shrink-0 text-slate-500">{label}</span>
      <span className="truncate font-medium text-slate-100">{value}</span>
      {onRemove && (
        <button type="button" onClick={onRemove} aria-label={`Remove ${label} filter`}
          className="grid h-5 w-5 shrink-0 place-items-center rounded-full text-slate-500 transition-colors hover:bg-white/[0.08] hover:text-slate-100">
          <Icon name="close" size={11} />
        </button>
      )}
    </span>
  );
}

/** Read-only interpretation chip (how the AI read a question). */
export function ReadChip({ label, value, assumed }) {
  return (
    <span title={assumed ? 'Assumed because the question did not say' : 'Read from your question'}
      className={`inline-flex h-7 items-center gap-1.5 rounded-full border px-3 text-xs ${assumed ? 'border-dashed border-line-strong text-slate-400' : 'border-line bg-white/[0.04] text-slate-200'}`}>
      <span className="text-slate-500">{label}</span><span className="font-medium">{value}</span>
      {assumed && <span className="text-3xs text-slate-500">assumed</span>}
    </span>
  );
}

/** A labelled row of clickable suggestions (suggested, recent, popular). */
export function SuggestionRow({ title, items, onPick, onClear, icon = 'search' }) {
  if (!items?.length) return null;
  return (
    <div className="min-w-0">
      <div className="mb-1.5 flex items-center justify-between gap-2 pl-1">
        <span className="text-2xs font-medium text-slate-500">{title}</span>
        {onClear && <button type="button" onClick={onClear} className="text-2xs text-slate-500 transition-colors hover:text-slate-200">Clear</button>}
      </div>
      <div className="flex flex-wrap gap-1.5">
        {items.map(it => (
          <button key={it.key || it.label} type="button" onClick={() => onPick(it)} title={it.label}
            className="inline-flex h-7 max-w-full items-center gap-1.5 rounded-full border border-line bg-surface-sunken/60 px-3 text-xs text-slate-300 transition-colors hover:border-line-strong hover:bg-white/[0.06] hover:text-slate-100">
            <Icon name={it.icon || icon} size={12} className="shrink-0 text-slate-500" />
            <span className="truncate">{it.label}</span>
            {it.tag && <span className="shrink-0 text-3xs text-slate-500">{it.tag}</span>}
          </button>
        ))}
      </div>
    </div>
  );
}

/**
 * Text input with an autocomplete list. `fetchItems(q, signal)` returns
 * [{ key, label, sub }]; local lists can return a filtered array synchronously.
 */
export function Autocomplete({ value, onChange, onPick, fetchItems, placeholder, className = '', inputClassName = '', ariaLabel, minChars = 2 }) {
  const [items, setItems] = useState([]);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const listId = useId();
  const ctrl = useRef(null);
  const wrap = useRef(null);

  useEffect(() => {
    const q = (value || '').trim();
    if (q.length < minChars) { setItems([]); return undefined; }
    const t = setTimeout(async () => {
      ctrl.current?.abort();
      ctrl.current = new AbortController();
      try {
        const out = await fetchItems(q, ctrl.current.signal);
        setItems((out || []).slice(0, 8));
        setActive(-1);
      } catch { /* aborted or failed: keep the field usable */ }
    }, 160);
    return () => clearTimeout(t);
  }, [value]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const close = e => { if (!wrap.current?.contains(e.target)) setOpen(false); };
    document.addEventListener('pointerdown', close);
    return () => document.removeEventListener('pointerdown', close);
  }, []);

  const pick = it => { onPick?.(it); setOpen(false); setItems([]); };
  const onKey = e => {
    if (!open || !items.length) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); setActive(i => (i + 1) % items.length); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(i => (i - 1 + items.length) % items.length); }
    else if (e.key === 'Enter' && active >= 0) { e.preventDefault(); pick(items[active]); }
    else if (e.key === 'Escape') setOpen(false);
  };

  const show = open && items.length > 0;
  return (
    <div ref={wrap} className={`relative min-w-0 ${className}`}>
      <input type="text" value={value} placeholder={placeholder} aria-label={ariaLabel} autoComplete="off"
        role="combobox" aria-expanded={show} aria-controls={listId} aria-autocomplete="list"
        onChange={e => { onChange(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)} onKeyDown={onKey}
        className={`h-9 w-full px-3.5 text-[13px] ${inputClassName}`} />
      {show && (
        <ul id={listId} role="listbox" className="glass-pop absolute left-0 right-0 top-full z-dropdown mt-1.5 max-h-72 overflow-y-auto rounded-2xl p-1.5 animate-pop-in">
          {items.map((it, i) => (
            <li key={it.key} role="option" aria-selected={i === active}>
              <button type="button" onMouseEnter={() => setActive(i)} onClick={() => pick(it)}
                className={`flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left transition-colors ${i === active ? 'bg-accent/10' : 'hover:bg-white/[0.05]'}`}>
                {it.icon && <Icon name={it.icon} size={14} className="shrink-0 text-slate-500" />}
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[13px] text-slate-100">{it.label}</span>
                  {it.sub && <span className="block truncate text-2xs text-slate-500">{it.sub}</span>}
                </span>
                {it.meta && <span className="num shrink-0 text-2xs text-slate-500">{it.meta}</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Wrapper for an inline result list with a header and an optional "open full page" link. */
export function ResultsFrame({ title, meta, action, children }) {
  return (
    <div className="mt-4 overflow-hidden rounded-2xl border border-line bg-surface">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line-soft px-4 py-2.5">
        <div className="min-w-0">
          <span className="text-[13px] font-semibold text-white">{title}</span>
          {meta && <span className="ml-2 text-2xs text-slate-500">{meta}</span>}
        </div>
        {action}
      </div>
      {children}
    </div>
  );
}
