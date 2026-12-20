// ---------- Quote card under the weather ----------
// Off until dashboard.quote_url is set in config.yaml. The address answers {"quote": "...", "author": "..."} and must allow this page (CORS).
// The last quote is kept on the phone so the page opens without jumping. A failed or empty answer hides the card.
function paintQuote(q) {
  const box = $('#quote');
  box.hidden = !q;
  box.querySelector('.q').textContent = q ? q.quote : '';
  box.querySelector('.by').textContent = q ? q.author : '';
}
async function loadQuote() {
  const url = CFG.layout?.quote_url;
  if (!url) return;
  let q = null;
  try {
    const r = await getJSON(url), quote = String(r.quote || '').trim(), author = String(r.author || '').trim();
    if (quote && author) q = { url, quote, author };
  } catch (e) {}
  paintQuote(q);
  try { if (q) localStorage.setItem('quote', JSON.stringify(q)); else localStorage.removeItem('quote'); } catch (e) {}
}
const quoteWait = (d = new Date()) => { const t = new Date(d); t.setMinutes(1, 0, 0); if (t <= d) t.setHours(t.getHours() + 1); return t - d; };  // to a minute past the hour
function quoteHourly() { setTimeout(() => { if (!document.hidden) loadQuote(); quoteHourly(); }, quoteWait()); }
CFG_READY.then(() => {
  if (!CFG.layout?.quote_url) return;
  const last = stored('quote');
  if (last && last.url === CFG.layout.quote_url) paintQuote(last);
  loadQuote(); quoteHourly();
  document.addEventListener('visibilitychange', () => { if (!document.hidden) loadQuote(); });
  $('#home-refresh').addEventListener('click', loadQuote);
});
