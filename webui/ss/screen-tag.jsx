/* Tag & Import screen — folder picker → live processing pipeline */

const PIPELINE_STEPS = [
  ['folder', 'Scan folder', 'Find new photos to tag'],
  ['faces', 'Find people', 'Detect & recognise players'],
  ['sparkles', 'Read the scene', 'Action, event & caption'],
  ['layers', 'Confirm', 'Cross-check people with the scene'],
  ['save', 'Save tags', 'Write tags into each photo'],
  ['db', 'Add to library', 'Make it instantly searchable'],
];

function TagScreen({ images, onIndexed }) {
  const [path, setPath] = useState('');
  const [sub, setSub] = useState(true);
  const [retag, setRetag] = useState(true);
  const [disableAiTags, setDisableAiTags] = useState(false);
  const [tournamentContext, setTournamentContext] = useState("");
  const [teamContext, setTeamContext] = useState("");
  const [phase, setPhase] = useState('idle'); // idle | running | paused | done
  const [i, setI] = useState(0);
  const [total, setTotal] = useState(0);
  const [log, setLog] = useState([]);
  const [stats, setStats] = useState({ tagged: 0, skipped: 0, errors: 0, faces: 0 });
  const [t0, setT0] = useState(0);
  const [now, setNow] = useState(0);
  const [backendRate, setBackendRate] = useState(0);
  const [backendEta, setBackendEta] = useState(0);
  const [backendElapsed, setBackendElapsed] = useState(0);

  const [apiKey, setApiKey] = useState('');
  const [hasKey, setHasKey] = useState(true);
  const [hardware, setHardware] = useState('');         // which GPU / CPU the app picked
  useEffect(() => {
    const load = () => fetch('/api/status').then(r => r.json()).then(s => setHardware(s.hardware || '')).catch(() => {});
    load();
    const t = setTimeout(load, 8000);                     // once more: detection finishes shortly after launch
    return () => clearTimeout(t);
  }, []);
  // --- Verify the Gemini key (valid / invalid) ---
  const [verify, setVerify] = useState(null);            // null | 'checking' | { valid, message }
  async function verifyKey() {
    setVerify('checking');
    try {
      const r = await fetch('/api/verify-key', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                 body: JSON.stringify({ api_key: apiKey, model }) });
      setVerify(await r.json());
    } catch (e) {
      setVerify({ valid: null, message: 'Could not run the check. Is the app still running?' });
    }
  }

  // --- Player recognition model: shows the default, lets the user add a new model file and use it ---
  const [models, setModels] = useState([]);
  const [newModel, setNewModel] = useState(null);        // a model file just added but not used yet
  const [modelMsg, setModelMsg] = useState(null);        // { ok, text }
  const [modelBusy, setModelBusy] = useState(false);
  const modelFileRef = useRef(null);

  // Model folder: choose a folder, see which model files in it are valid, use one for tagging.
  const [mFolder, setMFolder] = useState({ folder: '', files: [] });
  const loadMFolder = () => fetch('/api/models/folder').then(r => r.json()).then(d => { if (d && d.folder !== undefined) setMFolder(d); }).catch(() => {});
  useEffect(() => { loadMFolder(); }, []);
  async function chooseModelFolder() {
    const picked = await window.openFolderPicker(mFolder.folder);
    if (!picked) return;
    setModelMsg(null);
    try {
      const r = await fetch('/api/models/folder', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ folder: picked }) });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || 'Could not open that folder');
      setMFolder(d);
    } catch (e) { setModelMsg({ ok: false, text: e.message }); }
  }
  async function useFromFolder(f) {
    setModelBusy(true); setModelMsg(null);
    try {
      const r = await fetch('/api/models/use', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: f.path }) });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || 'Could not use this model');
      setNewModel(null);
      setModelMsg({ ok: true, text: `Now using "${d.name}" for tagging. It is the new default.` });
      loadModels(); loadMFolder();
    } catch (e) { setModelMsg({ ok: false, text: e.message || 'Could not use this model.' }); }
    finally { setModelBusy(false); }
  }
  const loadModels = () => fetch('/api/models').then(r => r.json()).then(m => setModels(Array.isArray(m) ? m : [])).catch(() => {});
  useEffect(() => { loadModels(); }, []);
  const activeModel = models.find(m => m.status === 'ACTIVE') || models[0] || null;
  const modelFolder = activeModel && activeModel.model_path ? activeModel.model_path.replace(/[\\/][^\\/]*$/, '') : '';

  async function addModelFile(file) {
    if (!file) return;
    setModelMsg(null);
    if (!/\.joblib$/i.test(file.name)) { setModelMsg({ ok: false, text: 'Choose a .joblib model file.' }); return; }
    setModelBusy(true);
    try {
      const r = await fetch('/api/models/upload?name=' + encodeURIComponent(file.name), { method: 'POST', body: file });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || 'Upload failed');
      setNewModel(d);
      setModelMsg({ ok: true, text: `Added "${d.name}" (${d.players} players, checked and valid). Click "Use for tagging" to switch to it.` });
      loadModels();
    } catch (e) {
      setModelMsg({ ok: false, text: e.message || 'Could not add this model.' });
    } finally {
      setModelBusy(false);
      if (modelFileRef.current) modelFileRef.current.value = '';
    }
  }

  async function useModel(id, name) {
    setModelBusy(true); setModelMsg(null);
    try {
      const r = await fetch('/api/models/activate/' + id, { method: 'POST' });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || 'Could not switch the model');
      setNewModel(null);
      setModelMsg({ ok: true, text: `Now using "${name}" for tagging. It is the new default.` });
      loadModels();
    } catch (e) {
      setModelMsg({ ok: false, text: e.message || 'Could not switch the model.' });
    } finally {
      setModelBusy(false);
    }
  }
  const [keyHint, setKeyHint] = useState('');          // first 4 characters of the saved key + mask
  const [changingKey, setChangingKey] = useState(false); // user chose to replace the saved key
  const [model, setModel] = useState('gemini-3.5-flash-lite');

  const tick = useRef(null);
  const startedAt = useRef(0);                 // when Start Tagging was clicked
  const [startError, setStartError] = useState('');   // why the last run could not start
  const [files, setFiles] = useState([]);              // individually chosen files (empty = whole-folder mode)
  const [history, setHistory] = useState([]);          // previously processed folders / file sets
  const [dlg, setDlg] = useState(null);                // confirm dialog: {scan, choice, step, busy, error}

  async function loadHistory() {
    try { setHistory((await window.api.folderHistory()).history || []); } catch (e) {}
  }
  useEffect(() => { loadHistory(); }, [phase]);

  // On mount: resume a running job, otherwise default the folder to the LAST one used.
  useEffect(() => {
    async function init() {
      try {
        const p = await window.api.progress();
        const s = await fetch('/api/status').then(r => r.json());
        setTournamentContext(s.tournament || "");
        setHasKey(s.api_keys > 0); setKeyHint(s.api_key_hint || '');
        if (p.running) {
          setPhase('running');
          if (p.folder) setPath(p.folder);
          return;
        }
      } catch (err) {}
      try {
        const s = await fetch('/api/status').then(r => r.json());
        if (s && s.last_folder) setPath(s.last_folder);
        if (s) {
            setHasKey(s.api_keys > 0); setKeyHint(s.api_key_hint || '');
            if (s.gemini_model) setModel(s.gemini_model);
        }
      } catch (err) {}
    }
    init();
  }, []);

  // Poll progress from backend while running or stopping
  useEffect(() => {
    if (phase !== 'running' && phase !== 'stopping') return;
    
    const fetchProgress = async () => {
      try {
        const p = await window.api.progress();
        const s = await fetch('/api/status').then(r => r.json());
        setTournamentContext(s.tournament || "");
        setHasKey(s.api_keys > 0); setKeyHint(s.api_key_hint || '');
        
        if (phase === 'stopping') {
          if (!p.running) {
            setPhase('idle');
            setI(0);
            setTotal(0);
            setLog([]);
          }
          return;
        }

        // The server reports why a job failed (e.g. missing Gemini key) — show it and stop waiting.
        if (p.error) {
          setStartError(p.error);
          setPhase('idle');
          return;
        }
        // Nothing is running, nothing is loading, and it's been a while: the job never started.
        if (!p.running && !p.loading_models && !p.finished && !(p.total > 0) && Date.now() - startedAt.current > 8000) {
          setStartError('Tagging did not start. Check the folder and your Gemini API key, then try again.');
          setPhase('idle');
          return;
        }

        setI(p.done || 0);
        setTotal(p.total || 0);
        setStats({
          tagged: p.ok || 0,
          skipped: p.skipped || 0,
          errors: p.errors || 0,
          faces: p.faces || 0
        });
        setBackendRate(p.rate || 0);
        setBackendEta(p.eta_seconds || 0);
        setBackendElapsed(p.elapsed || 0);

        if (p.log) {
          // Log lines from server are sorted chronologically. Show newest on top:
          setLog([...p.log].reverse());
        }

        if (p.finished || (p.done >= p.total && p.total > 0 && !p.running)) {
          setPhase('done');
          if (onIndexed) onIndexed();
        }
      } catch (err) {
        console.error("Error fetching tagging progress:", err);
      }
    };

    fetchProgress();
    const timerId = setInterval(fetchProgress, 800);
    return () => clearInterval(timerId);
  }, [phase, onIndexed]);

  const source = () => (files.length ? { files } : { folder: path });

  // Step 1: look at what is already tagged, then ALWAYS ask the user what to do.
  async function start() {
    setStartError('');
    setDlg({ scan: null, choice: null, step: 'choose', busy: true });
    try {
      const sc = await window.api.scan({ ...source(), recursive: sub });
      setDlg({ scan: sc, choice: sc.previously_run ? (sc.new + sc.updated + sc.incomplete > 0 ? 'new' : 'test') : 'all', step: 'choose' });
    } catch (err) {
      setDlg(null);
      setStartError(err.message);
    }
  }

  // Step 2: the user confirmed -> run it. mode: 'all' | 'new'
  async function run(mode) {
    setDlg(null);
    setLog([]);
    startedAt.current = Date.now();
    setPhase('running');
    setI(0);
    setTotal(0);
    setT0(Date.now());
    setNow(Date.now());
    try {
      const res = await window.api.startTagging(files.length ? '' : path, { ...(files.length ? { files } : {}), mode, recursive: sub, disable_ai_tags: disableAiTags, tournament: tournamentContext, team: teamContext });
      if (res && res.nothing_to_do) { setPhase('idle'); setStartError('Nothing to tag - every file here is already tagged.'); }
    } catch (err) {
      setPhase('idle');
      setStartError("Failed to start tagging: " + err.message);
    }
  }

  // "Test the folder": check only, nothing is written. Then ask whether to retag.
  function runTest() {
    const sc = dlg.scan;
    setDlg({ ...dlg, step: 'tested' });
  }

  function useHistory(h) {
    if (h.kind === 'files') { setFiles(h.files || []); setPath(''); }
    else { setFiles([]); setPath(h.path); }
    setSub(h.recursive !== false);
  }

  function reset() {
    if (phase === 'running' || phase === 'paused') {
      setPhase('stopping');
      window.api.stopTagging().catch(console.error);
    } else {
      setPhase('idle');
      setI(0);
      setTotal(0);
      setLog([]);
    }
  }

  const pct = total > 0 ? Math.round((i / total) * 100) : 0;
  const activeStep = phase === 'running' ? (i % PIPELINE_STEPS.length) : -1;

  if (phase === 'idle' || phase === 'stopping') {
    return (
      <div className="screen-pad">
        <div className="section-head" style={{ marginBottom: 6 }}><h1>Tag &amp; Import</h1></div>
        <p style={{ color: 'var(--text-2)', fontSize: 14, margin: '0 0 26px', maxWidth: 620, lineHeight: 1.55 }}>
          Point Super Search at a folder of photos, or pick individual files. Your images stay on your computer — Super Search reads
          each one, recognises the players, and writes searchable tags right into the photo.
        </p>
        {hardware && (
          <p style={{ margin: '-14px 0 22px', fontSize: 12.5, color: 'var(--text-3)' }} title="Chosen automatically: GPU if this computer has one, otherwise all CPU cores">
            <Icon name="cpu" size={13} /> Processing on: {hardware}
          </p>
        )}

        <div className="tag-card">
          <div className="md-label" style={{ marginBottom: 8 }}>Folder or files to tag</div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ display: 'flex', gap: 10 }}>
              <div className="field" style={{ flex: 1 }}>
                <Icon name="folder" size={18} />
                {files.length ? (
                  <span style={{ flex: 1, fontSize: 13 }} data-testid="files-chip"><b>{files.length}</b> file{files.length > 1 ? 's' : ''} selected
                    <span style={{ color: 'var(--text-3)' }}> &middot; {files.slice(0, 2).map(f => f.split(/[\\/]/).pop()).join(', ')}{files.length > 2 ? '…' : ''}</span></span>
                ) : (
                  <input value={path} onChange={e => setPath(e.target.value)} placeholder="Paste a folder path, or use Choose folder... / Choose files..." style={{ fontFamily: 'var(--font-mono)', fontSize: 13 }} />
                )}
                {files.length > 0 && <button className="btn ghost sm" onClick={() => setFiles([])}>Clear</button>}
              </div>
              <button className="btn" onClick={async () => {
                try {
                  const res = await window.api.browse();
                  if (res.folder) { setPath(res.folder); setFiles([]); }
                } catch (e) {
                  alert("Error picking folder: " + e.message);
                }
              }}><Icon name="folder" size={16} /> Choose folder...</button>
              <button className="btn" onClick={async () => {
                try {
                  const res = await window.api.browseFiles(path || undefined);
                  if (res.files && res.files.length) { setFiles(res.files); setPath(''); }
                } catch (e) {
                  alert("Error picking files: " + e.message);
                }
              }}><Icon name="image" size={16} /> Choose files...</button>
            </div>
            <div style={{ display: 'flex', gap: 10 }}>
              <div className="field" style={{ flex: 1 }}>
                <Icon name="sparkles" size={18} />
                <input value={tournamentContext} onChange={e => setTournamentContext(e.target.value)} placeholder="Tournament Context (e.g. IPL 2026)" style={{ fontFamily: 'var(--font-mono)', fontSize: 13 }} />
              </div>
              <div className="field" style={{ flex: 1 }}>
                <Icon name="users" size={18} />
                <input value={teamContext} onChange={e => setTeamContext(e.target.value)} placeholder="Team Context (Optional)" style={{ fontFamily: 'var(--font-mono)', fontSize: 13 }} />
              </div>
              <button className="btn primary" style={{ minWidth: 140 }} onClick={start}
                disabled={(!path && !files.length) || phase === 'stopping' || (!hasKey && !disableAiTags)}
                title={(!hasKey && !disableAiTags) ? 'Add your Gemini API key below first' : ''}>
              {phase === 'stopping' ? (
                <span><span className="spin" style={{ display: 'inline-block', width: 14, height: 14, border: '2px solid rgba(255,255,255,0.15)', borderTopColor: '#fff', borderRadius: '50%', animation: 'spin 0.8s linear infinite', marginRight: 6 }} />Stopping...</span>
              ) : (
                <span><Icon name="sparkles" size={16} /> Start Tagging</span>
              )}
            </button>
            </div>
          </div>
          {startError && (
            <div role="alert" style={{ marginTop: 14, padding: '10px 14px', borderRadius: 10, fontSize: 13,
                                       background: 'rgba(217,78,87,0.10)', border: '1px solid rgba(217,78,87,0.35)', color: 'var(--text)' }}>
              <b>Tagging could not run.</b> {startError}
            </div>
          )}
          <div style={{ display: 'flex', gap: 22, marginTop: 16 }}>
            <Check checked={sub} onChange={setSub} label="Include sub-folders" />
            <Check checked={disableAiTags} onChange={setDisableAiTags} label="Disable AI Tags (Offline only)" />
          </div>
        </div>

        {history.length > 0 && (
          <div className="tag-card" style={{ marginTop: 16 }} data-testid="folder-history">
            <div className="md-label" style={{ marginBottom: 8 }}>Recent folders</div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {history.slice(0, 6).map(h => (
                <div key={h.id} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 10px', border: '1px solid var(--line)', borderRadius: 10, opacity: h.exists ? 1 : 0.55 }}>
                  <Icon name={h.kind === 'files' ? 'image' : 'folder'} size={16} />
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontFamily: 'var(--font-mono)', fontSize: 12.5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {h.kind === 'files' ? `${h.files.length} selected files in ${h.path}` : h.path}
                    </div>
                    <div style={{ fontSize: 11.5, color: 'var(--text-3)' }}>
                      Last run {h.last_run} &middot; {h.total} file{h.total === 1 ? '' : 's'} &middot; run {h.runs}&times;{h.exists ? '' : ' · not found on this computer'}
                    </div>
                  </div>
                  <button className="btn sm" disabled={!h.exists} onClick={() => useHistory(h)}>Use</button>
                  <button className="btn ghost sm" title="Remove from history" onClick={async () => { await window.api.forgetHistory(h.id); loadHistory(); }}>&times;</button>
                </div>
              ))}
            </div>
          </div>
        )}

        <div className="tag-card" style={{ marginTop: 16 }}>
          <div className="md-label" style={{ marginBottom: 8 }}>Player recognition model</div>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
            <div className="field" style={{ flex: 2, minWidth: 220 }}>
              <Icon name="faces" size={18} />
              {activeModel ? (
                <>
                  <span style={{ background: 'var(--accent)', color: 'var(--on-accent, #1A1606)', borderRadius: 999,
                                 padding: '3px 12px', fontWeight: 700, fontSize: 13 }} title="The model used for tagging">
                    {activeModel.version_name}
                  </span>
                  <span style={{ marginLeft: 10, fontSize: 12, color: 'var(--text-3)' }}>
                    Default{activeModel.players_count ? ` · ${activeModel.players_count} players` : ''}
                  </span>
                </>
              ) : <span style={{ fontSize: 13 }}>Built-in model</span>}
            </div>
            {models.filter(m => m.status !== 'ACTIVE').length > 0 && (
              <div className="field" style={{ flex: 1, minWidth: 170 }}>
                <select value="" disabled={modelBusy}
                        onChange={e => { const m = models.find(x => String(x.id) === e.target.value); if (m) useModel(m.id, m.version_name); }}
                        style={{ width: '100%', background: 'transparent', border: 'none', color: 'inherit', outline: 'none', fontSize: 13 }}>
                  <option value="">Switch to another model…</option>
                  {models.filter(m => m.status !== 'ACTIVE').map(m => (
                    <option key={m.id} value={m.id}>{m.version_name}{m.players_count ? ` (${m.players_count} players)` : ''}</option>
                  ))}
                </select>
              </div>
            )}
            <input ref={modelFileRef} type="file" accept=".joblib" style={{ display: 'none' }}
                   onChange={e => addModelFile(e.target.files && e.target.files[0])} />
            <button className="btn" disabled={modelBusy} onClick={() => modelFileRef.current && modelFileRef.current.click()}>
              <Icon name="folder" size={16} /> {modelBusy ? 'Working…' : 'Choose model file…'}
            </button>
            {newModel && (
              <button className="btn primary" disabled={modelBusy} onClick={() => useModel(newModel.id, newModel.name)}>
                Use for tagging
              </button>
            )}
          </div>
          <div style={{ marginTop: 12 }}>
            <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
              <span style={{ fontSize: 12.5, color: 'var(--text-3)', flex: 1, minWidth: 200, wordBreak: 'break-all' }} title={mFolder.folder}>
                <Icon name="folder" size={13} /> Model folder: <span style={{ fontFamily: 'var(--font-mono)' }}>{mFolder.folder || modelFolder || '-'}</span>
              </span>
              <button className="btn" disabled={modelBusy} onClick={chooseModelFolder}>
                <Icon name="folder" size={16} /> Choose model folder...
              </button>
            </div>
            {mFolder.files && mFolder.files.length > 0 ? (
              <div data-testid="model-folder-list" style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 6 }}>
                {mFolder.files.map(f => (
                  <div key={f.path} style={{ display: 'grid', gridTemplateColumns: 'minmax(150px,2fr) minmax(120px,2fr) 90px', gap: 12, alignItems: 'center',
                                             fontSize: 13, padding: '8px 12px', borderRadius: 10, background: 'var(--surface-2)' }}>
                    <span style={{ fontWeight: 600, opacity: f.valid ? 1 : 0.6, wordBreak: 'break-word' }} title={f.path}>{f.name}</span>
                    <span style={{ color: f.valid ? 'var(--text-2)' : '#D94E57', fontSize: 12.5 }}>
                      {f.valid ? `${f.players} players · ${f.size_mb} MB` : f.error}
                    </span>
                    {f.active
                      ? <span style={{ color: 'var(--ok, #2E9E6B)', fontWeight: 700 }}>✓ In use</span>
                      : f.valid
                        ? <button className="btn sm" disabled={modelBusy} onClick={() => useFromFolder(f)}>Use</button>
                        : <span style={{ color: 'var(--text-3)', fontSize: 12 }}>Can't use</span>}
                  </div>
                ))}
              </div>
            ) : (
              <p style={{ margin: '10px 0 0', fontSize: 12.5, color: 'var(--text-3)' }}>No model files (.joblib) found in this folder.</p>
            )}
          </div>
          {modelMsg && (
            <p role="status" style={{ margin: '10px 0 0', fontSize: 13, color: modelMsg.ok ? 'var(--ok, #2E9E6B)' : '#D94E57' }}>
              {modelMsg.ok ? '✓ ' : '✗ '}{modelMsg.text}
            </p>
          )}
          <p style={{ margin: '8px 0 0', fontSize: 12, color: 'var(--text-3)' }}>
            The highlighted model is the default used for tagging. Using a new model file makes it the new default. Only use model files you trust.
          </p>
        </div>

        <div className="tag-card" style={{ marginTop: 16 }}>
          <div className="md-label" style={{ marginBottom: 8 }}>Gemini API Settings</div>
          {!hasKey && <p style={{ color: 'var(--warn)', fontSize: 13, marginBottom: 10 }}>You need a Gemini API Key to use the AI tagging features.</p>}
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
            {hasKey && !changingKey ? (
              /* Key already saved once: show only its first 4 characters, masked. Asked for again only if changed. */
              <div className="field" style={{ flex: 2, minWidth: 200 }}>
                <Icon name="key" size={18} />
                <span style={{ flex: 1, fontFamily: 'var(--font-mono)', fontSize: 13 }}>{keyHint}</span>
                <span style={{ fontSize: 12, color: 'var(--ok, #2E9E6B)', fontWeight: 600, marginRight: 8 }}>Saved</span>
                <button className="btn ghost sm" onClick={() => setChangingKey(true)}>Change key</button>
              </div>
            ) : (
              <div className="field" style={{ flex: 2, minWidth: 200 }}>
                <Icon name="key" size={18} />
                <input type="password" value={apiKey} onChange={e => { setApiKey(e.target.value); setVerify(null); }}
                       placeholder="Paste your Gemini API key here" style={{ fontFamily: 'var(--font-mono)', fontSize: 13 }} />
                {hasKey && <button className="btn ghost sm" onClick={() => { setChangingKey(false); setApiKey(''); }}>Cancel</button>}
              </div>
            )}
            <div className="field" style={{ flex: 1, minWidth: 150 }}>
              <select value={model} onChange={e => setModel(e.target.value)} style={{ width: '100%', background: 'transparent', border: 'none', color: 'inherit', outline: 'none', fontSize: 13 }}>
                <option value="gemini-3.5-flash-lite">Gemini 3.5 Flash Lite</option>
                <option value="gemini-3.8-flash">Gemini 3.8 Flash</option>
                <option value="gemini-3.1-flash-lite">Gemini 3.1 Flash Lite</option>
              </select>
            </div>
            <button className="btn" onClick={verifyKey} disabled={verify === 'checking' || (!apiKey && !hasKey)}
                    title="Check with Google whether this key is valid">
              {verify === 'checking' ? 'Checking…' : 'Verify'}
            </button>
            <button className="btn" onClick={async () => {
              try {
                await fetch('/api/settings', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({api_keys: apiKey, gemini_model: model}) });
                setApiKey('');
                const s = await fetch('/api/status').then(r => r.json());
                setHasKey(s.api_keys > 0); setKeyHint(s.api_key_hint || ''); setChangingKey(false);
                alert("Settings saved. You can now start tagging.");
              } catch (e) {
                alert("Failed to save settings.");
              }
            }}>Save Settings</button>
          </div>
          {verify && verify !== 'checking' && (
            <p role="status" style={{ margin: '10px 0 0', fontSize: 13, fontWeight: 600,
                 color: verify.valid === true ? 'var(--ok, #2E9E6B)' : verify.valid === false ? '#D94E57' : 'var(--warn)' }}>
              {verify.valid === true ? '✓ ' : verify.valid === false ? '✗ ' : '! '}{verify.message}
            </p>
          )}
        </div>

        {dlg && <TagConfirm dlg={dlg} setDlg={setDlg} onRun={run} what={files.length ? `${files.length} selected file${files.length > 1 ? 's' : ''}` : 'this folder'} />}

        <div className="pipe-strip">
          {PIPELINE_STEPS.map(([icon, title, desc], n) => (
            <React.Fragment key={n}>
              <div className="pipe-step">
                <div className="pipe-ic"><Icon name={icon} size={18} /></div>
                <div><div className="pipe-t">{title}</div><div className="pipe-d">{desc}</div></div>
              </div>
              {n < PIPELINE_STEPS.length - 1 && <div className="pipe-arrow"><Icon name="chevRight" size={16} /></div>}
            </React.Fragment>
          ))}
        </div>
      </div>
    );
  }


  const done = i;
  const elapsed = backendElapsed;
  const rate = backendRate;
  const eta = backendEta;

  return (
    <div className="screen-pad">
      <div className="section-head" style={{ marginBottom: 18 }}>
        <h1>{phase === 'done' ? 'Tagging complete' : 'Tagging in progress'}</h1>
        <code style={{ fontSize: 12.5, color: 'var(--text-3)', fontFamily: 'var(--font-mono)' }}>{path}</code>
        <span style={{ flex: 1 }} />
        {phase === 'running' && <button className="btn sm" onClick={() => setPhase('paused')}><Icon name="pause" size={14} /> Pause</button>}
        {phase === 'paused' && <button className="btn primary sm" onClick={() => setPhase('running')}><Icon name="play" size={14} /> Resume</button>}
        {phase !== 'done' && <button className="btn ghost sm" onClick={reset} style={{ color: 'var(--danger)' }}>Stop</button>}
        {phase === 'done' && <button className="btn primary sm" onClick={reset}><Icon name="check" size={15} /> Done</button>}
      </div>

      {/* progress */}
      <div className="prog-wrap">
        <div className="prog-top">
          <span><b style={{ fontVariantNumeric: 'tabular-nums' }}>{done}</b> / {total} processed</span>
          <span style={{ color: 'var(--accent)', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }}>{pct}%</span>
        </div>
        <div className="prog-bar"><div style={{ width: pct + '%' }} className={phase === 'running' ? 'live' : ''} /></div>
      </div>

      {/* stat cards */}
      <div className="stat-row">
        <Stat icon="check" tone="ok" label="Photos tagged" value={stats.tagged} />
        <Stat icon="skip" tone="" label="Already tagged" value={stats.skipped} />
        <Stat icon="faces" tone="" label="People found" value={stats.faces} />
        <Stat icon="alert" tone="danger" label="Needs attention" value={stats.errors} />
        <Stat icon="bolt" tone="accent" label="Speed" value={rate ? rate.toFixed(1) : '—'} unit="/s" />
        <Stat icon="clock" tone="" label={phase === 'done' ? 'Elapsed' : 'ETA'} value={phase === 'done' ? elapsed + 's' : (eta ? eta + 's' : '—')} />
      </div>

      <div className="proc-grid">
        {/* live pipeline */}
        <div className="panel">
          <div className="panel-h"><Icon name="cpu" size={16} /> Steps</div>
          <div className="pipe-vert">
            {PIPELINE_STEPS.map(([icon, title], n) => (
              <div key={n} className={'pv-step' + (phase === 'running' && n === activeStep ? ' active' : '')}>
                <div className="pv-ic"><Icon name={icon} size={15} /></div>
                <span>{title}</span>
                {phase === 'running' && n === activeStep && <span className="pv-pulse" />}
              </div>
            ))}
          </div>
        </div>

        {/* live log */}
        <div className="panel" style={{ flex: 1 }}>
          <div className="panel-h"><Icon name="list" size={16} /> Activity log
            <span style={{ flex: 1 }} />
            {phase === 'running' && <span className="live-dot">live</span>}
          </div>
          <div className="log" style={{ overflowY: 'auto', maxHeight: '350px' }}>
            {log.length === 0 && <div className="log-empty">Waiting for first image…</div>}
            {log.map((line, n) => {
              let kind = 'ok';
              if (line.includes('ERROR') || line.includes('failed')) kind = 'error';
              else if (line.includes('skipped')) kind = 'skip';
              
              // Extract filename if format: "[1/10] filename.jpg -> Dhoni | ..." or "ERROR tagging filename.jpg: ..."
              let file = '';
              let msg = line;
              const matches = line.match(/\]\s+([^\s]+)\s+->\s+(.*)/) || line.match(/tagging\s+([^\s:]+):\s+(.*)/);
              if (matches) {
                file = matches[1];
                msg = matches[2];
              }

              return (
                <div key={n} className={'log-row ' + kind}>
                  <span className={'log-ic ' + kind}>
                    <Icon name={kind === 'ok' ? 'check' : kind === 'skip' ? 'skip' : 'alert'} size={13} stroke={2.2} />
                  </span>
                  {file ? <code className="log-file">{file}</code> : null}
                  <span className="log-msg">{msg}</span>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}


/* Always asks before tagging: what to do with what is already tagged. */
function TagConfirm({ dlg, setDlg, onRun, what }) {
  const sc = dlg.scan;
  const close = () => setDlg(null);
  const overlay = { position: 'fixed', inset: 0, zIndex: 9999, background: 'rgba(10,12,18,.55)', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24 };
  const box = { width: 'min(560px,100%)', background: 'var(--surface)', color: 'var(--text)', border: '1px solid var(--line)', borderRadius: 16, padding: 24, boxShadow: '0 24px 70px rgba(0,0,0,.35)' };
  const todo = sc ? sc.new + sc.updated + sc.incomplete : 0;
  const Row = ({ id, title, desc, disabled }) => (
    <label style={{ display: 'flex', gap: 12, padding: '11px 12px', marginTop: 8, border: '1px solid ' + (dlg.choice === id ? 'var(--accent)' : 'var(--line)'), borderRadius: 10, cursor: disabled ? 'not-allowed' : 'pointer', opacity: disabled ? 0.5 : 1 }}>
      <input type="radio" name="tagmode" checked={dlg.choice === id} disabled={disabled} onChange={() => setDlg({ ...dlg, choice: id })} />
      <span><b>{title}</b><br /><span style={{ fontSize: 12.5, color: 'var(--text-2)' }}>{desc}</span></span>
    </label>
  );
  const chip = (label, n) => <span style={{ marginRight: 14 }}><b data-testid={'n-' + label}>{n}</b> {label}</span>;

  return (
    <div style={overlay} role="dialog" aria-modal="true" data-testid="tag-confirm">
      <div style={box}>
        {!sc && <div style={{ padding: 20 }}>Checking {what}…</div>}

        {sc && dlg.step === 'choose' && !sc.previously_run && (<>
          <h2 style={{ margin: '0 0 8px', fontSize: 18 }}>Start tagging?</h2>
          <p style={{ margin: 0, color: 'var(--text-2)' }}>This is new — <b>{sc.total}</b> file{sc.total === 1 ? '' : 's'} in {what} have not been tagged yet.</p>
          <div style={{ display: 'flex', gap: 10, marginTop: 20, justifyContent: 'flex-end' }}>
            <button className="btn" onClick={close}>Cancel</button>
            <button className="btn primary" disabled={sc.total === 0} onClick={() => onRun('all')}>Tag {sc.total} file{sc.total === 1 ? '' : 's'}</button>
          </div>
        </>)}

        {sc && dlg.step === 'choose' && sc.previously_run && (<>
          <h2 style={{ margin: '0 0 6px', fontSize: 18 }}>You have tagged this before</h2>
          <p style={{ margin: '0 0 10px', color: 'var(--text-2)', fontSize: 13.5 }}>{sc.last_run ? 'Last run ' + sc.last_run + '. ' : ''}What should Super Search do with {what}?</p>
          <div style={{ fontSize: 13.5, padding: '8px 12px', background: 'var(--surface-2, rgba(128,128,128,.08))', borderRadius: 10 }}>
            {chip('files', sc.total)}{chip('already tagged', sc.tagged)}{chip('new', sc.new)}{chip('updated', sc.updated)}{sc.incomplete > 0 && chip('unfinished', sc.incomplete)}
          </div>
          <Row id="new" title={`Tag only new or updated files (${todo})`} desc="Keeps everything already tagged. Fastest and cheapest." disabled={todo === 0} />
          <Row id="all" title={`Retag the entire folder (${sc.total})`} desc="Runs the AI again on every file and replaces the old tags." />
          <Row id="test" title="Test the folder first" desc="Check only — nothing is changed. You then decide whether to retag." />
          <div style={{ display: 'flex', gap: 10, marginTop: 20, justifyContent: 'flex-end' }}>
            <button className="btn" onClick={close}>Cancel</button>
            <button className="btn primary" data-testid="confirm-choice" onClick={() => dlg.choice === 'test' ? setDlg({ ...dlg, step: 'tested' }) : setDlg({ ...dlg, step: 'sure' })}>Continue</button>
          </div>
        </>)}

        {sc && dlg.step === 'sure' && (<>
          <h2 style={{ margin: '0 0 8px', fontSize: 18 }}>Please confirm</h2>
          <p style={{ margin: 0, fontSize: 14 }}>
            {dlg.choice === 'all'
              ? <>Retag <b>all {sc.total}</b> files in {what}? Existing tags will be replaced.</>
              : <>Tag only the <b>{todo}</b> new or updated file{todo === 1 ? '' : 's'} in {what}? The {sc.tagged} already tagged are left alone.</>}
          </p>
          <div style={{ display: 'flex', gap: 10, marginTop: 20, justifyContent: 'flex-end' }}>
            <button className="btn" onClick={() => setDlg({ ...dlg, step: 'choose' })}>Back</button>
            <button className="btn primary" data-testid="confirm-run" onClick={() => onRun(dlg.choice)}>Yes, start tagging</button>
          </div>
        </>)}

        {sc && dlg.step === 'tested' && (<>
          <h2 style={{ margin: '0 0 8px', fontSize: 18 }}>Test result</h2>
          <div style={{ fontSize: 13.5, padding: '8px 12px', background: 'var(--surface-2, rgba(128,128,128,.08))', borderRadius: 10 }}>
            {chip('files', sc.total)}{chip('already tagged', sc.tagged)}{chip('new', sc.new)}{chip('updated', sc.updated)}{sc.incomplete > 0 && chip('unfinished', sc.incomplete)}
          </div>
          <p style={{ margin: '12px 0 0', fontSize: 14 }}>
            {todo === 0
              ? 'Every file is already tagged and unchanged. Do you still want to retag the entire folder?'
              : <>{todo} file{todo === 1 ? ' needs' : 's need'} tagging{sc.sample_new && sc.sample_new.length ? ' (e.g. ' + sc.sample_new.slice(0, 3).join(', ') + ')' : ''}. Retag the entire folder, or only these?</>}
          </p>
          <div style={{ display: 'flex', gap: 10, marginTop: 20, justifyContent: 'flex-end', flexWrap: 'wrap' }}>
            <button className="btn" onClick={close}>No, leave it</button>
            {todo > 0 && <button className="btn" data-testid="test-new" onClick={() => setDlg({ ...dlg, choice: 'new', step: 'sure' })}>Only the {todo}</button>}
            <button className="btn primary" data-testid="test-all" onClick={() => setDlg({ ...dlg, choice: 'all', step: 'sure' })}>Retag entire folder</button>
          </div>
        </>)}
      </div>
    </div>
  );
}

function Stat({ icon, label, value, unit, tone }) {
  const color = tone === 'ok' ? 'var(--ok)' : tone === 'danger' ? 'var(--danger)' : tone === 'accent' ? 'var(--accent)' : 'var(--text)';
  return (
    <div className="stat">
      <div className="stat-ic" style={{ color }}><Icon name={icon} size={16} /></div>
      <div className="stat-v" style={{ color }}>{value}{unit && <em>{unit}</em>}</div>
      <div className="stat-l">{label}</div>
    </div>
  );
}

Object.assign(window, { TagScreen });








