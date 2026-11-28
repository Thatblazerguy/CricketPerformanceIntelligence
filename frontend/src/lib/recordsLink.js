/**
 * Links into the Records Explorer. The encoding matches the Explorer's own
 * `?s=` parameter (base64 of the JSON query), so a dashboard search opens there
 * with every filter intact and editable.
 */
export const encodeRecordQuery = q => {
  try { return btoa(unescape(encodeURIComponent(JSON.stringify(q)))).replace(/=+$/, ''); } catch { return ''; }
};

/** `/records?s=…` for a structured query; adds `q` (the question) when given. */
export function recordsUrl(query, question) {
  const p = new URLSearchParams();
  if (question) p.set('q', question);
  if (query) p.set('s', encodeRecordQuery(query));
  return `/records?${p.toString()}`;
}

export const askUrl = question => `/records?${new URLSearchParams({ q: question }).toString()}`;
