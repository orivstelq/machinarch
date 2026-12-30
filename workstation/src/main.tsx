import { replaySelection } from './case-links';
import { StrictMode, Suspense, lazy, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter, NavLink, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import emblem from '../../assets/brand-v2/emblem.svg';
import wordmark from '../../assets/brand-v2/wordmark.svg';
import wordmarkDark from '../../assets/brand-v2/wordmark-dark.svg';
import { ThemeContext } from './design';
import type { Theme } from './design';
import { clockText, detectorName, displayName } from './format';
import { workbench } from './store';
import { useWorkbench } from './ui';
import './engineering.css';

const Operations = lazy(() => import('./WorkstationMode'));
const Cases = lazy(() => import('./CasesMode'));
const Validation = lazy(() => import('./ValidationMode'));
const Registry = lazy(() => import('./RegistryMode'));
const links = [
  ['workstation', 'Workstation'], ['cases', 'Cases'], ['validation', 'Validation'], ['registry', 'Registry'],
];

function Login() {
  const state = useWorkbench();
  const input = useRef<HTMLInputElement>(null);
  return <main id="main" className="login">
    <div className="gate">
      <img src={emblem} alt="" width="54" height="54" />
      <h1>Connect to the local engine</h1>
      <p>Paste the credential from the private file printed by <code>machinarch serve</code>.</p>
      <form onSubmit={event => {
        event.preventDefault();
        const token = input.current?.value.trim();
        if (input.current) input.current.value = '';
        if (token) void workbench.authenticate(token);
      }}>
        <label>Local bearer credential<input ref={input} type="password" autoComplete="off" spellCheck={false}
          required minLength={16} maxLength={256} placeholder="Paste credential" /></label>
        <button className="primary" disabled={state.connection === 'loading'}>{state.connection === 'loading' ? 'Connecting' : 'Connect'}</button>
      </form>
      <p className="note">The credential stays in this tab’s memory. Refreshing the page requires reconnecting.</p>
    </div>
  </main>;
}

function Workstation() {
  const state = useWorkbench();
  const navigate = useNavigate();
  const location = useLocation();
  const [theme, setTheme] = useState<Theme>(() => localStorage.getItem('machinarch-theme') === 'control-room' ? 'control-room' : 'alabaster');
  const [filter, setFilter] = useState('');
  const palette = useRef<HTMLDialogElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const source = new URLSearchParams(location.search).get('source') ?? 'replay';
  const activeCount = state.incidents.filter(item => item.state !== 'finalized').length;
  useLayoutEffect(() => { document.documentElement.dataset.theme = theme; }, [theme]);
  useEffect(() => {
    function toggle(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k' && state.engine) {
        event.preventDefault();
        if (palette.current?.open) palette.current.close();
        else { palette.current?.showModal(); field.current?.focus(); }
      }
    }
    window.addEventListener('keydown', toggle);
    return () => window.removeEventListener('keydown', toggle);
  }, [state.engine]);
  function jump(to: string) {
    palette.current?.close();
    setFilter('');
    navigate(to);
  }
  return <ThemeContext.Provider value={theme}>
    <a className="skip" href="#main">Skip to workspace</a>
    <header className="masthead">
      <NavLink to="/workstation" className="brand" aria-label="Machinarch home"><img className="wordmark" src={theme === 'control-room' ? wordmarkDark : wordmark} alt="Machinarch" width="122" height="28" /></NavLink>
      <nav className="modes" aria-label="Engineering modes">{links.map(([path, label]) =>
        <NavLink key={path} to={'/' + path}>{label}</NavLink>)}</nav>
      <div className="system-status">
        <span className="connection"><i className={state.connection === 'connected' ? 'ready' : 'attention'} />{state.engine ? 'Local engine' : displayName(state.connection)}</span>
        {state.session && <span className="shell-selection mono">{source === 'replay' || location.pathname !== '/workstation' ? `${state.session.dataset === 'metropt3' ? 'MetroPT-3' : 'Synthetic'} / ${detectorName(state.session.detector)}` : displayName(source)}</span>}
      </div>
      <div className="mast-actions">
        {state.engine && <><NavLink className={'indicator ' + (activeCount ? 'alert' : '')} to="/cases">{activeCount} active replay</NavLink>
          <button className="compact" onClick={() => { palette.current?.showModal(); field.current?.focus(); }}>Commands <kbd>⌘K</kbd></button></>}
        <button className="compact" aria-label="Switch theme" onClick={() => {
          const next = theme === 'alabaster' ? 'control-room' : 'alabaster';
          setTheme(next); localStorage.setItem('machinarch-theme', next);
        }}>{theme === 'alabaster' ? 'Alabaster Slate' : 'Control-Room Dark'}</button>
        {state.engine && <button className="compact" onClick={() => workbench.lock()}>Lock</button>}
      </div>
    </header>
    <div className="workspace">
      {state.notice && <div className="global-notice" role="alert">{state.notice}</div>}
      {!state.engine ? <Login /> : <Suspense fallback={<p className="notice" role="status">Loading workspace</p>}>
        <Routes>
          <Route path="/workstation" element={<Operations />} />
          <Route path="/cases" element={<Cases />} />
          <Route path="/validation" element={<Validation />} />
          <Route path="/registry" element={<Registry />} />
          <Route path="/telemetry" element={<Navigate to="/workstation?source=history" replace />} />
          <Route path="/incidents" element={<Navigate to="/cases" replace />} />
            <Route path="/evaluation" element={<Navigate to="/validation?view=accepted" replace />} />
          <Route path="/experiments" element={<Navigate to="/registry?tab=models" replace />} />
          <Route path="*" element={<Navigate to="/workstation" replace />} />
        </Routes>
      </Suspense>}
    </div>
    {state.engine && <dialog ref={palette} className="palette" aria-labelledby="command-title"
      onClose={() => setFilter('')}>
      <div className="panel-head"><h2 id="command-title">Jump to</h2><button className="compact" onClick={() => palette.current?.close()}>Close</button></div>
      <form onSubmit={event => {
        event.preventDefault();
        const session = state.session;
        const input = filter.trim();
        const stamp = Date.parse(/(?:Z|[+-]\d\d:\d\d)$/.test(input) ? input : input + 'Z');
        if (session && /^\d{4}-\d\d-\d\dT/.test(input) && Number.isFinite(stamp)) {
          jump(`/workstation?asset=${session.dataset}&partition=${session.partition}&clock=${Math.floor(stamp / 1000)}`);
        }
      }}>
        <label>Mode, asset, incident, or ISO timestamp<input ref={field} value={filter} onChange={e => setFilter(e.currentTarget.value)} /></label>
      </form>
      <div className="command-options">
        {[...links.map(([path, label]) => [label!, `/${path}`]),
          ['Live collector', '/workstation?source=live'], ['Historical range', '/workstation?source=history'],
          ...state.datasets.filter(asset => asset.available).map(asset => [asset.id, `/workstation?asset=${asset.id}`]),
          ...state.incidents.slice(0, 24).map(item => [`Incident ${item.id} · ${clockText(item.start, state.session?.dataset === 'synthetic')}`, state.session ? '/cases?' + new URLSearchParams(replaySelection(state.session, item.id)) : '/cases']),
        ].filter(([label]) => label!.toLowerCase().includes(filter.toLowerCase())).map(([label, to], index) =>
          <button key={index} onClick={() => jump(to!)}>{label}</button>)}
      </div>
    </dialog>}
  </ThemeContext.Provider>;
}

const root = document.getElementById('root');
if (!root) throw new Error('Missing workstation root');
if (location.pathname === '/') history.replaceState(null, '', '/workstation');
createRoot(root).render(<StrictMode><BrowserRouter><Workstation /></BrowserRouter></StrictMode>);
