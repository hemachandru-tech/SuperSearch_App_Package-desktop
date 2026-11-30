/* Dashboard — KPIs, players against their data, and library breakdowns.
   Loads once when opened (no background auto-refresh); use Refresh to reload. */

function DashKpi({ label, value, sub, tone }) {
  return (
    <div className="dash-kpi">
      <div className="dash-kpi-label">{label}</div>
      <div className="dash-kpi-value" style={tone ? { color: tone } : null}>{value}</div>
      {sub && <div className="dash-kpi-sub">{sub}</div>}
    </div>
  );
}

/* Horizontal bar list: label · bar · count · % of total */
function DashBars({ items, total, empty }) {
  if (!items || !items.length) return <div className="dash-empty">{empty || 'No data yet.'}</div>;
  const max = Math.max(...items.map(i => i.count), 1);
  return (
    <div className="dash-bars">
      {items.map(i => (
        <div key={i.label} className="dash-bar-row">
          <span className="dash-bar-label" title={i.label}>{i.label}</span>
          <span className="dash-bar-track"><i style={{ width: (i.count / max * 100) + '%' }} /></span>
          <span className="dash-bar-num">{i.count}</span>
          <span className="dash-bar-pct">{total ? Math.round(i.count * 100 / total) + '%' : ''}</span>
        </div>
      ))}
    </div>
  );
}

function DashCard({ title, note, children, wide }) {
  return (
    <section className={'dash-card' + (wide ? ' wide' : '')}>
      <div className="dash-card-head">
        <h3>{title}</h3>
        {note && <span className="dash-card-note">{note}</span>}
      </div>
      {children}
    </section>
  );
}

function monthLabel(m) {
  const [y, mo] = (m || '').split('-');
  const names = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  return names[+mo - 1] ? names[+mo - 1] + ' ' + y : m;
}

function DashboardScreen() {
  const [d, setD] = React.useState(null);
  const [err, setErr] = React.useState('');
  const [loading, setLoading] = React.useState(false);
  const [showAll, setShowAll] = React.useState(false);

  const load = () => {
    setLoading(true); setErr('');
    fetch('/api/dashboard').then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(setD).catch(e => setErr(String(e.message || e))).finally(() => setLoading(false));
  };
  React.useEffect(load, []);

  if (err) return <div className="dash"><div className="dash-empty">Could not load the dashboard: {err}</div></div>;
  if (!d) return <div className="dash"><div className="dash-empty">Loading dashboard…</div></div>;

  const k = d.kpis;
  const canSeeCost = (window.SS_USER || '').trim().toLowerCase() === 'chandru';   // token / rupee cost: chandru only
  const players = showAll ? d.players : d.players.slice(0, 10);
  const maxFiles = Math.max(...d.players.map(p => p.files), 1);
  const sceneNote = (n) => n < k.total ? `${n} of ${k.total} files have this tag` : null;

  return (
    <div className="dash">
      <div className="dash-head">
        <div>
          <h1>Dashboard</h1>
          <p>Overview of everything tagged in your library.</p>
        </div>
        <button className="btn" onClick={load} disabled={loading}>
          <Icon name="refresh" size={15} /> {loading ? 'Refreshing…' : 'Refresh'}
        </button>
      </div>

      {/* KPIs */}
      <div className="dash-kpis">
        <DashKpi label="Total files" value={k.total} sub={`${k.photos} photos · ${k.videos} videos`} />
        <DashKpi label="Tagged" value={k.tagged_pct + '%'} sub={`${k.tagged} of ${k.total} files`} />
        <DashKpi label="Players recognised" value={k.players} sub="distinct players" />
        <DashKpi label="No player identified" value={k.unknown_files} sub="files with no known player"
                 tone={k.unknown_files ? 'var(--warn)' : null} />
        <DashKpi label="Needs review" value={k.needs_review} sub="faces to confirm"
                 tone={k.needs_review ? 'var(--warn)' : null} />
        <DashKpi label="Errors" value={k.errors} sub="files that failed to tag"
                 tone={k.errors ? 'var(--danger, #D94E57)' : null} />
      </div>

      {/* Gemini usage and cost in rupees (counted from the next tagging run onwards).
          Shown only to the user "chandru". */}
      {canSeeCost && (
      <DashCard title="AI usage and cost" wide
                note={d.usage.files ? `${d.usage.files} files with token counts` : null}>
        {d.usage.files === 0 ? (
          <div className="dash-empty">Token counts and rupee cost are recorded for every file tagged from now on. Run tagging to see them here.</div>
        ) : (
          <>
            <div className="dash-kpis" style={{ marginBottom: 14 }}>
              <DashKpi label="Total cost" value={'₹' + d.usage.inr.toFixed(2)} sub={`${d.usage.files} files`} />
              <DashKpi label="Average per file" value={'₹' + d.usage.avg_inr.toFixed(3)} sub="Gemini tokens x price" />
              <DashKpi label="Input tokens" value={d.usage.input.toLocaleString('en-IN')} />
              <DashKpi label="Output tokens" value={d.usage.output.toLocaleString('en-IN')} sub="includes thinking" />
            </div>
            <div className="dash-table-wrap">
              <table className="dash-table">
                <thead><tr><th>File</th><th>Type</th><th>Input tokens</th><th>Output tokens</th><th>Total</th><th>Cost (₹)</th></tr></thead>
                <tbody>
                  {d.usage.top.map(u => (
                    <tr key={u.file}>
                      <td className="name">{u.file}</td><td>{u.kind}</td>
                      <td>{u.input.toLocaleString('en-IN')}</td><td>{u.output.toLocaleString('en-IN')}</td>
                      <td>{u.total.toLocaleString('en-IN')}</td>
                      <td>{u.inr == null ? '–' : '₹' + Number(u.inr).toFixed(3)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </DashCard>
      )}

      {/* Players against their data */}
      <DashCard title="Players" note={`${d.players.length} players · sorted by files`} wide>
        {d.players.length === 0 ? <div className="dash-empty">No players recognised yet.</div> : (
          <div className="dash-table-wrap">
            <table className="dash-table">
              <thead>
                <tr>
                  <th>Player</th><th className="files">Files</th><th>Photos</th><th>Videos</th>
                  <th>Match kit</th><th>Practice kit</th><th>Off-field</th><th>Usual shot</th><th>Last seen</th>
                </tr>
              </thead>
              <tbody>
                {players.map(p => (
                  <tr key={p.name}>
                    <td className="name">{p.name}</td>
                    <td className="files">
                      <span className="dash-mini-track"><i style={{ width: (p.files / maxFiles * 100) + '%' }} /></span>
                      <b>{p.files}</b>
                    </td>
                    <td>{p.photos || '–'}</td>
                    <td>{p.videos || '–'}</td>
                    <td>{p.match || '–'}</td>
                    <td>{p.practice || '–'}</td>
                    <td>{p.casual || '–'}</td>
                    <td>{p.top_shot || '–'}</td>
                    <td>{p.last ? monthLabel(p.last) : '–'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {d.players.length > 10 && (
              <button className="btn ghost sm dash-more" onClick={() => setShowAll(v => !v)}>
                {showAll ? 'Show top 10' : `Show all ${d.players.length} players`}
              </button>
            )}
          </div>
        )}
      </DashCard>

      {/* Breakdowns */}
      <div className="dash-grid">
        <DashCard title="Kit type"><DashBars items={d.kit} total={k.total} /></DashCard>
        <DashCard title="Shot type"><DashBars items={d.shot} total={k.total} /></DashCard>
        <DashCard title="Captured by month">
          <DashBars items={d.months.map(m => ({ label: monthLabel(m.label), count: m.count }))} total={k.total}
                    empty="No capture dates found." />
        </DashCard>
        <DashCard title="Solo vs group"><DashBars items={d.focus} total={k.total} /></DashCard>
        <DashCard title="Event" note={sceneNote(d.event_described)}>
          <DashBars items={d.event} total={k.total} empty="No events tagged yet." />
        </DashCard>
        <DashCard title="Action" note={sceneNote(d.action_described)}>
          <DashBars items={d.action} total={k.total} empty="No actions tagged yet." />
        </DashCard>
      </div>
    </div>
  );
}

Object.assign(window, { DashboardScreen });
