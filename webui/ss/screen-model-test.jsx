/* Model Testing — pick ONE backend model, upload images / videos / folders, see only the player
   names that model identifies (boxes + names on the image, or synced with the playing video). */

const MT_BOX = '#22C55E';

/* Boxes + names drawn over an image or video. W/H = size of the analysed frame. */
function MTBoxes({ W, H, faces }) {
  if (!W || !H) return null;
  const fs = Math.max(14, H * 0.035), sw = Math.max(2, H * 0.004);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMidYMid meet"
         style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', pointerEvents: 'none' }}>
      {faces.map((f, i) => {
        const [x1, y1, x2, y2] = f.bbox, label = f.name;
        const tw = label.length * fs * 0.58 + fs * 0.6, ty = Math.max(fs * 1.4, y1), lx = Math.max(0, Math.min(x1, W - tw));
        return (
          <g key={f.name + i}>
            <rect x={x1} y={y1} width={x2 - x1} height={y2 - y1} fill="none" stroke={MT_BOX} strokeWidth={sw} />
            <rect x={lx} y={ty - fs * 1.35} width={tw} height={fs * 1.35} fill={MT_BOX} />
            <text x={lx + fs * 0.25} y={ty - fs * 0.38} fontSize={fs} fontWeight="700" fill="#06210f" fontFamily="system-ui, sans-serif">{label}</text>
          </g>
        );
      })}
    </svg>
  );
}

/* Boxes for time t: blend between the two sampled frames around t so the box follows the player. */
function mtBoxesAt(frames, t) {
  if (!frames.length) return [];
  let i = 0;
  while (i + 1 < frames.length && frames[i + 1].t <= t) i++;
  const a = frames[i], b = frames[i + 1];
  const gap = b ? b.t - a.t : 1;
  const k = b ? Math.min(1, Math.max(0, (t - a.t) / (gap || 1))) : 0;
  const out = [];
  for (const fa of a.faces) {
    const fb = b && b.faces.find(f => f.name === fa.name);
    if (fb) out.push({ name: fa.name, bbox: fa.bbox.map((v, j) => v + (fb.bbox[j] - v) * k) });
    else if (t - a.t <= gap * 0.6) out.push({ name: fa.name, bbox: fa.bbox });   // hold briefly if not seen next
  }
  return out;
}

function MTVideo({ sid, r }) {
  const ref = React.useRef(null);
  const [boxes, setBoxes] = React.useState([]);
  const [t, setT] = React.useState(0);
  React.useEffect(() => {
    let raf, last = 0;
    const tick = (ts) => {
      const v = ref.current;
      if (v && ts - last > 40) { last = ts; setBoxes(mtBoxesAt(r.frames, v.currentTime)); setT(v.currentTime); }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [r]);
  const seek = (s) => { if (ref.current) { ref.current.currentTime = s; } };
  const src = `/api/model-test/media?sid=${sid}&file=${encodeURIComponent(r.file)}`;
  return (
    <div>
      <div style={{ position: 'relative', maxWidth: 760, background: '#000', borderRadius: 12, overflow: 'hidden' }}>
        <video ref={ref} src={src} controls style={{ width: '100%', maxHeight: 520, display: 'block', objectFit: 'contain' }} />
        <MTBoxes W={r.width} H={r.height} faces={boxes} />
      </div>
      <div style={{ fontSize: 12, color: 'var(--text-3)', margin: '6px 0 14px', fontVariantNumeric: 'tabular-nums' }}>
        {t.toFixed(1)}s &middot; boxes follow the playing video ({r.sampled} frames sampled by the model)
      </div>
      <div className="md-label" style={{ marginBottom: 8 }}>Extracted frames</div>
      <div style={{ display: 'flex', gap: 10, overflowX: 'auto', paddingBottom: 8 }}>
        {r.frames.map(f => (
          <div key={f.n} onClick={() => seek(f.t)} style={{ flex: 'none', width: 190, cursor: 'pointer' }} title="Jump to this frame">
            <div style={{ position: 'relative', borderRadius: 8, overflow: 'hidden', border: '1px solid var(--line)', background: '#000' }}>
              <img src={`/api/model-test/frame?sid=${sid}&idx=${r.index}&file=${encodeURIComponent(f.file)}&w=380`} style={{ width: '100%', display: 'block' }} />
              <MTBoxes W={r.width} H={r.height} faces={f.faces} />
            </div>
            <div style={{ fontSize: 11.5, marginTop: 4, color: 'var(--text-2)' }}>
              <b>{f.t.toFixed(1)}s</b> &middot; {f.faces.length ? f.faces.map(x => x.name).join(', ') : 'no player named'}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function MTResult({ sid, r, model }) {
  const names = r.names || [];
  return (
    <div className="tag-card" data-testid="mt-result">
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 12, flexWrap: 'wrap' }}>
        <Icon name={r.kind === 'video' ? 'play' : 'image'} size={16} />
        <b style={{ fontFamily: 'var(--font-mono)', fontSize: 13 }}>{r.file}</b>
        <span style={{ color: 'var(--text-3)', fontSize: 12 }}>{r.kind} &middot; {r.seconds}s &middot; model: {model}</span>
      </div>
      {r.kind === 'error' && <div style={{ color: 'var(--danger)' }}>Could not process: {r.error}</div>}
      <div style={{ marginBottom: 12 }}>
        <span className="md-label" style={{ marginRight: 10 }}>Detected players</span>
        {names.length
          ? names.map(n => <span key={n} data-testid="mt-name" style={{ display: 'inline-block', margin: '0 6px 6px 0', padding: '5px 12px', borderRadius: 999, background: 'var(--accent-soft, #ffc72c33)', fontWeight: 700, fontSize: 13.5 }}>{n}</span>)
          : <span style={{ color: 'var(--text-3)' }}>No player identified by this model</span>}
      </div>
      {r.kind === 'image' && (
        <div style={{ position: 'relative', maxWidth: 760, display: 'inline-block', background: '#000', borderRadius: 12, overflow: 'hidden' }}>
          <img src={`/api/model-test/media?sid=${sid}&file=${encodeURIComponent(r.file)}`} style={{ display: 'block', maxWidth: '100%', maxHeight: 560 }} />
          <MTBoxes W={r.width} H={r.height} faces={r.faces} />
        </div>
      )}
      {r.kind === 'video' && r.frames && r.frames.length > 0 && <MTVideo sid={sid} r={r} />}
      {r.kind === 'image' && r.faces.length > 0 && (
        <table style={{ marginTop: 12, fontSize: 13, borderCollapse: 'collapse' }}>
          <thead><tr><th style={{ textAlign: 'left', paddingRight: 24 }}>Player</th><th style={{ textAlign: 'left' }}>Confidence</th></tr></thead>
          <tbody>{r.faces.map((f, i) => <tr key={i}><td style={{ paddingRight: 24 }}>{f.name}</td><td>{f.conf}%</td></tr>)}</tbody>
        </table>
      )}
      {r.kind === 'video' && r.picks && r.picks.length > 0 && (
        <div data-testid="mt-picks" style={{ marginTop: 14, padding: '14px 16px', borderRadius: 12, background: 'var(--surface-2)', maxWidth: 920 }}>
          <div style={{ fontWeight: 650, marginBottom: 4 }}>How the names were picked</div>
          <div style={{ fontSize: 12.5, color: 'var(--text-2)', marginBottom: 12, lineHeight: 1.55 }}>{r.rule}</div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {r.picks.map(p => (
              <div key={p.name} style={{ display: 'grid', gridTemplateColumns: 'minmax(130px,190px) minmax(90px,1fr) 92px minmax(200px,2fr)', gap: 12, alignItems: 'center', fontSize: 13 }}>
                <span style={{ fontWeight: 600, opacity: p.picked ? 1 : 0.65 }}>{p.name === 'Unknown' ? 'Unknown (face not recognised)' : p.name}</span>
                <span style={{ height: 8, borderRadius: 999, background: 'var(--surface-3)', overflow: 'hidden' }}>
                  <i style={{ display: 'block', height: '100%', width: (p.frames / Math.max(r.total_frames || r.sampled || 1, 1) * 100) + '%',
                              background: p.picked ? 'var(--accent)' : '#B9BDC9', borderRadius: 999 }} />
                </span>
                <span style={{ fontVariantNumeric: 'tabular-nums' }}><b>{p.frames}</b> frame{p.frames === 1 ? '' : 's'}</span>
                <span style={{ color: p.picked ? 'var(--ok, #2E9E6B)' : '#D94E57', fontWeight: 600 }}>
                  {p.picked ? '✓ Picked' : '✗ Skipped'} <span style={{ fontWeight: 400, color: 'var(--text-2)' }}>· {p.reason}</span>
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
      {r.kind === 'video' && r.frames && (
        <div style={{ marginTop: 6, fontSize: 12.5, color: 'var(--text-2)' }}>
          Inference: {r.sampled} frames analysed, {r.frames.filter(f => f.faces.length).length} with a named player.
        </div>
      )}
    </div>
  );
}

function ModelTestScreen() {
  const [access, setAccess] = React.useState(null);        // null = checking
  const [models, setModels] = React.useState([]);
  const [modelId, setModelId] = React.useState('');
  const [picked, setPicked] = React.useState([]);           // File[]
  const [sid] = React.useState(() => 'mt' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7));
  const [phase, setPhase] = React.useState('idle');         // idle | uploading | running | done
  const [up, setUp] = React.useState(0);
  const [job, setJob] = React.useState(null);
  const [err, setErr] = React.useState('');
  const fileIn = React.useRef(null), dirIn = React.useRef(null), modelIn = React.useRef(null);
  const [modelMsg, setModelMsg] = React.useState('');

  const loadModels = (select) => fetch('/api/model-test/models').then(r => r.json()).then(d => {
    setModels(d.models || []);
    if (select) setModelId(select);
  });
  async function uploadModel(file) {
    setModelMsg('Uploading model…');
    try {
      const r = await fetch('/api/model-test/upload-model?name=' + encodeURIComponent(file.name), { method: 'POST', body: file });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || 'Upload failed');
      await loadModels(d.id);
      setModelMsg(`Added "${d.name}" (${d.players} players). Selected for testing.`);
    } catch (e) { setModelMsg(e.message); }
  }
  async function removeModel() {
    await fetch('/api/model-test/model?id=' + encodeURIComponent(modelId), { method: 'DELETE' });
    setModelMsg('Removed.'); await loadModels(); setModelId((models.find(m => m.status === 'ACTIVE') || {}).id || '');
  }

  React.useEffect(() => {
    fetch('/api/model-test/access').then(r => r.json()).then(a => {
      setAccess(a.allowed);
      if (!a.allowed) return;
      fetch('/api/model-test/models').then(r => r.json()).then(d => {
        setModels(d.models || []);
        const act = (d.models || []).find(m => m.status === 'ACTIVE') || (d.models || [])[0];
        if (act) setModelId(act.id);
      });
    }).catch(() => setAccess(false));
  }, []);

  React.useEffect(() => {
    if (phase !== 'running') return;
    const id = setInterval(async () => {
      try {
        const j = await fetch('/api/model-test/status?sid=' + sid).then(r => r.json());
        setJob(j);
        if (j.state === 'done') { setPhase('done'); }
        if (j.state === 'error') { setErr(j.error); setPhase('idle'); }
      } catch (e) {}
    }, 1000);
    return () => clearInterval(id);
  }, [phase, sid]);

  const ok = (f) => /\.(jpe?g|png|bmp|webp|tiff?|heic|mp4|mov|m4v|avi|mkv|webm|mts)$/i.test(f.name);
  const addFiles = (list) => { const add = Array.from(list).filter(ok); setPicked(p => [...p, ...add]); };   // copy now: the input is cleared right after
  const model = models.find(m => m.id === modelId);

  async function run() {
    setErr(''); setJob(null); setPhase('uploading'); setUp(0);
    try {
      await fetch('/api/model-test/session?sid=' + sid, { method: 'DELETE' });
      for (let i = 0; i < picked.length; i++) {
        const f = picked[i];
        const res = await fetch(`/api/model-test/upload?sid=${sid}&name=${encodeURIComponent(f.webkitRelativePath || f.name)}`, { method: 'POST', body: f });
        if (!res.ok) throw new Error((await res.json()).error || 'Upload failed');
        setUp(i + 1);
      }
      const r = await fetch('/api/model-test/run', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sid, model_id: modelId }) });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || 'Could not start');
      setPhase('running');
    } catch (e) { setErr(e.message); setPhase('idle'); }
  }

  if (access === null) return <div className="screen-pad">Checking access…</div>;
  if (!access) return <div className="screen-pad"><h1>Model Testing</h1><p style={{ color: 'var(--text-2)' }}>This page is only available to Chandru and Siddharth.</p></div>;

  const busy = phase === 'uploading' || phase === 'running';
  return (
    <div className="screen-pad">
      <div className="section-head" style={{ marginBottom: 6 }}><h1>Model Testing</h1></div>
      <p style={{ color: 'var(--text-2)', fontSize: 14, margin: '0 0 22px', maxWidth: 660, lineHeight: 1.55 }}>
        Choose one recognition model, upload photos, videos or a whole folder, and see only the player names
        that model identifies. Nothing is tagged or saved to your library.
      </p>

      <div className="tag-card">
        <div className="md-label" style={{ marginBottom: 8 }}>1. Model to test</div>
        <div className="field" style={{ maxWidth: 520 }}>
          <Icon name="cpu" size={18} />
          <select value={modelId} disabled={busy} onChange={e => setModelId(e.target.value)} data-testid="mt-model"
                  style={{ width: '100%', background: 'transparent', border: 'none', color: 'inherit', outline: 'none', fontSize: 14 }}>
            {models.map(m => <option key={m.id} value={m.id}>{m.name}{m.status === 'ACTIVE' ? '  (active in app)' : m.status === 'UPLOADED' ? '  (uploaded)' : ''}</option>)}
          </select>
        </div>
        <input ref={modelIn} type="file" accept=".joblib" style={{ display: 'none' }} data-testid="mt-model-file"
               onChange={e => { const f = e.target.files[0]; e.target.value = ''; if (f) uploadModel(f); }} />
        <div style={{ display: 'flex', gap: 10, marginTop: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <button className="btn sm" disabled={busy} onClick={() => modelIn.current.click()}><Icon name="plus" size={14} /> Upload new model (.joblib)…</button>
          {model && model.status === 'UPLOADED' && <button className="btn ghost sm" disabled={busy} onClick={removeModel}>Remove this uploaded model</button>}
          {modelMsg && <span data-testid="mt-model-msg" style={{ fontSize: 12.5, color: 'var(--text-2)' }}>{modelMsg}</span>}
        </div>
        {model && <div style={{ fontSize: 12, color: 'var(--text-3)', marginTop: 6 }}>{model.players ? model.players + ' players · ' : ''}{model.samples ? model.samples + ' samples · ' : ''}only this model is used</div>}

        <div className="md-label" style={{ margin: '18px 0 8px' }}>2. Upload</div>
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
          <input ref={fileIn} type="file" multiple accept="image/*,video/*,.heic,.mts" style={{ display: 'none' }} data-testid="mt-files"
                 onChange={e => { addFiles(e.target.files); e.target.value = ''; }} />
          <input ref={dirIn} type="file" webkitdirectory="" directory="" multiple style={{ display: 'none' }} data-testid="mt-folder"
                 onChange={e => { addFiles(e.target.files); e.target.value = ''; }} />
          <button className="btn" disabled={busy} onClick={() => fileIn.current.click()}><Icon name="image" size={16} /> Choose images / videos…</button>
          <button className="btn" disabled={busy} onClick={() => dirIn.current.click()}><Icon name="folder" size={16} /> Choose folder…</button>
          {picked.length > 0 && <button className="btn ghost sm" disabled={busy} onClick={() => setPicked([])}>Clear</button>}
          <span style={{ flex: 1 }} />
          <button className="btn primary" style={{ minWidth: 150 }} disabled={busy || !picked.length || !modelId} onClick={run} data-testid="mt-run">
            {phase === 'uploading' ? `Uploading ${up}/${picked.length}…` : phase === 'running' ? 'Testing…' : 'Run test'}
          </button>
        </div>
        {picked.length > 0 && (
          <div style={{ marginTop: 10, fontSize: 13, color: 'var(--text-2)' }} data-testid="mt-picked">
            <b>{picked.length}</b> file{picked.length > 1 ? 's' : ''} ({picked.filter(f => /^video\//.test(f.type) || /\.(mp4|mov|m4v|avi|mkv|webm|mts)$/i.test(f.name)).length} video) &middot;{' '}
            {picked.slice(0, 4).map(f => f.webkitRelativePath || f.name).join(', ')}{picked.length > 4 ? '…' : ''}
          </div>
        )}
        {err && <div role="alert" style={{ marginTop: 12, color: 'var(--danger)', fontSize: 13 }}>{err}</div>}
      </div>

      {job && (
        <div style={{ margin: '4px 0 14px', fontSize: 13.5 }} data-testid="mt-summary">
          <b>Model:</b> {job.model && job.model.name}{job.model && job.model.players ? ` (${job.model.players} players)` : ''} &middot;{' '}
          <b>Input:</b> {job.total} file{job.total > 1 ? 's' : ''} &middot;{' '}
          {job.state === 'running' ? <span>Processing {job.done}/{job.total}{job.current ? ' — ' + job.current : ''}…</span> : <span>Done in {job.results.reduce((a, r) => a + (r.seconds || 0), 0).toFixed(1)}s</span>}
        </div>
      )}
      {job && job.results.map(r => <MTResult key={r.index} sid={sid} r={r} model={job.model.name} />)}
    </div>
  );
}

Object.assign(window, { ModelTestScreen });
