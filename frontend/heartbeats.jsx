// Heartbeats view of the dashboard: every node seen by the heartbeat receiver,
// its history (1 minute to 30 days) as a chart, breaks, and CSV export for one,
// the selected or all nodes. Loaded before dashboard.js; exposes
// window.SenseHiveHeartbeats. All URLs are relative (ingress, /sensehive/).
(function () {
    const { useState, useEffect, useMemo, useCallback } = React;

    const RANGES = [['1m', '1 min'], ['1h', '1 hour'], ['1d', '1 day'], ['7d', '7 days'], ['30d', '30 days']];
    const SPAN = { '1m': 60, '1h': 3600, '1d': 86400, '7d': 604800, '30d': 2592000 };
    const STATE = {
        online: { label: 'online', dot: 'bg-green-500', text: 'text-green-600', fill: '#059669' },
        offline: { label: 'offline', dot: 'bg-red-500', text: 'text-red-500', fill: '#dc2626' },
        silent: { label: 'silent', dot: 'bg-yellow-500', text: 'text-yellow-600', fill: '#d97706' },
    };

    function ago(t) {
        if (!t) return 'never';
        const s = Math.max(0, Math.round(Date.now() / 1000 - t));
        if (s < 60) return s + ' s ago';
        if (s < 3600) return Math.round(s / 60) + ' min ago';
        if (s < 86400) return Math.round(s / 3600) + ' h ago';
        return Math.round(s / 86400) + ' d ago';
    }
    function duration(sec) {
        if (sec == null) return '-';
        if (sec < 90) return Math.round(sec) + ' s';
        if (sec < 5400) return Math.round(sec / 60) + ' min';
        if (sec < 172800) return (sec / 3600).toFixed(1) + ' h';
        return (sec / 86400).toFixed(1) + ' d';
    }
    function clock(t, span) {
        const d = new Date(t * 1000);
        if (span <= 3600) return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: span <= 60 ? '2-digit' : undefined });
        if (span <= 86400) return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
        return d.toLocaleDateString([], { month: 'short', day: 'numeric' });
    }
    const WHATS = ['beats', 'minutes', 'events'];
    // Only known values reach the URL, every value is encoded, and the link can only
    // point at this SenseHive (same origin): nothing from the page can steer it.
    function exportUrl(names, what, seconds, period) {
        const now = Math.floor(Date.now() / 1000);
        const span = Math.max(60, Math.min(Math.floor(Number(seconds)) || 86400, 31 * 86400));
        const q = new URLSearchParams();
        q.set('nodes', names === 'all' ? 'all' : names.join(','));
        q.set('what', WHATS.includes(what) ? what : 'beats');
        q.set('since', String(period ? period.since : now - span));
        q.set('until', String(period ? period.until : now));
        return 'api/heartbeat/export.csv?' + q.toString();
    }
    // From / to (1.9.1): datetime-local values in the browser's time, sent as Unix seconds
    const pad = (n) => String(n).padStart(2, '0');
    function localInput(t) {
        const d = new Date(t * 1000);
        return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
    }
    function readPeriod(from, to) {
        const since = Math.floor(new Date(from).getTime() / 1000), until = Math.floor(new Date(to).getTime() / 1000);
        if (!Number.isFinite(since) || !Number.isFinite(until)) return { error: 'Pick both dates.' };
        if (until - since < 60) return { error: 'To must be at least a minute after From.' };
        if (until - since > 366 * 86400) return { error: 'Pick at most 366 days.' };
        return { since, until };
    }
    function download(path) {
        const url = new URL(path, window.location.href);
        if (url.origin !== window.location.origin || !url.pathname.endsWith('/api/heartbeat/export.csv')) return;
        const a = document.createElement('a');
        a.href = url.href; a.rel = 'noopener'; a.download = '';
        document.body.appendChild(a); a.click(); a.remove();
    }

    // ------------------------------------------------------------- chart
    function Chart({ data, dark }) {
        const W = 760, H = 230, L = 44, R = 12, T = 14, B = 46;
        const iw = W - L - R, ih = H - T - B;
        const span = data.until - data.since;
        const x = (t) => L + ((t - data.since) / span) * iw;
        const grid = dark ? '#374151' : '#e5e7eb', ink = dark ? '#9ca3af' : '#6b7280';
        const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => data.since + f * span);

        // status band from the events (the first may start before the range)
        const band = [];
        const ev = data.events || [];
        for (let i = 0; i < ev.length; i++) {
            const from = Math.max(ev[i].at, data.since), to = i + 1 < ev.length ? ev[i + 1].at : data.until;
            if (to > from && STATE[ev[i].status]) band.push({ from, to, s: ev[i].status });
        }

        let body = null, yTicks = [], yLabel = '';
        if (data.kind === 'beats') {
            const pts = data.points.filter((p) => p[1] !== 2);
            const gaps = pts.slice(1).map((p, i) => [p[0], p[0] - pts[i][0]]);
            const top = Math.max(30, (data.interval || 10) * 3, ...gaps.map((g) => g[1]).filter((g) => g < (data.interval || 10) * 12));
            const y = (v) => T + ih - (Math.min(v, top) / top) * ih;
            yTicks = [0, top / 2, top].map((v) => ({ v, y: y(v), label: Math.round(v) + ' s' }));
            yLabel = 'seconds between heartbeats';
            body = (
                <g>
                    {(data.breaks || []).map((b, i) => (
                        <rect key={'b' + i} x={x(Math.max(b.from, data.since))} y={T}
                            width={Math.max(2, x(b.to || data.until) - x(Math.max(b.from, data.since)))} height={ih}
                            fill="#dc2626" opacity="0.12" />
                    ))}
                    {data.interval && <line x1={L} x2={L + iw} y1={y(data.interval)} y2={y(data.interval)} stroke="#1a56db" strokeDasharray="4 4" strokeWidth="1" opacity="0.6" />}
                    {gaps.length > 1 && <polyline fill="none" stroke="#1a56db" strokeWidth="1.5" strokeLinejoin="round"
                        points={gaps.map((g) => `${x(g[0]).toFixed(1)},${y(g[1]).toFixed(1)}`).join(' ')} />}
                    {gaps.length <= 400 && gaps.map((g, i) => (
                        <circle key={i} cx={x(g[0])} cy={y(g[1])} r="2.6"
                            fill={data.interval && g[1] > Math.max(2.5 * data.interval, data.interval + 5) ? '#dc2626' : '#1a56db'} />
                    ))}
                    {data.points.filter((p) => p[1] === 2).map((p, i) => (
                        <line key={'w' + i} x1={x(p[0])} x2={x(p[0])} y1={T} y2={T + ih} stroke="#dc2626" strokeWidth="1.5" />
                    ))}
                </g>
            );
        } else {
            const y = (pct) => T + ih - (pct / 100) * ih;
            yTicks = [0, 50, 100].map((v) => ({ v, y: y(v), label: v + ' %' }));
            yLabel = 'uptime per hour';
            const bw = Math.max(0.6, iw / Math.max(data.points.length, 1) - 0.4);
            body = (
                <g>
                    {data.points.map((p, i) => {
                        const pct = p[2] ? (100 * p[1]) / p[2] : 0;
                        const fill = pct >= 99 ? '#059669' : pct >= 50 ? '#d97706' : '#dc2626';
                        return <rect key={i} x={x(p[0])} y={y(pct)} width={bw} height={Math.max(0, T + ih - y(pct))} fill={fill} opacity={p[2] ? 0.9 : 0.15} />;
                    })}
                </g>
            );
        }
        return (
            <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto" role="img" aria-label={'Heartbeat history, ' + yLabel}>
                {yTicks.map((t, i) => (
                    <g key={'y' + i}>
                        <line x1={L} x2={L + iw} y1={t.y} y2={t.y} stroke={grid} strokeWidth="1" />
                        <text x={L - 6} y={t.y + 4} fontSize="10" textAnchor="end" fill={ink}>{t.label}</text>
                    </g>
                ))}
                {ticks.map((t, i) => (
                    <text key={'x' + i} x={x(t)} y={T + ih + 14} fontSize="10" fill={ink}
                        textAnchor={i === 0 ? 'start' : i === ticks.length - 1 ? 'end' : 'middle'}>{clock(t, span)}</text>
                ))}
                {body}
                {band.map((b, i) => (
                    <rect key={'s' + i} x={x(b.from)} y={T + ih + 22} width={Math.max(1, x(b.to) - x(b.from))} height="8" rx="2" fill={STATE[b.s].fill} />
                ))}
                <text x={L} y={H - 4} fontSize="10" fill={ink}>status (green online, amber silent, red offline)</text>
            </svg>
        );
    }

    // ------------------------------------------------------------- history dialog
    function History({ node, dark, cardBg, borderClass, onClose }) {
        const [range, setRange] = useState('1h');
        const [data, setData] = useState(null);
        const [error, setError] = useState('');
        const nowS = () => Math.floor(Date.now() / 1000);
        const [from, setFrom] = useState(() => localInput(nowS() - 86400));
        const [to, setTo] = useState(() => localInput(nowS()));
        const [period, setPeriod] = useState(null);      // the From / to period shown, once Show is pressed
        const custom = range === 'custom';
        useEffect(() => {
            let live = true;
            if (custom && !period) { setData(null); return () => { live = false; }; }
            const q = custom ? `since=${period.since}&until=${period.until}` : `range=${range}`;
            const load = () => fetch(`api/heartbeat/history?node=${encodeURIComponent(node.name)}&${q}`)
                .then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
                .then((d) => { if (live) { setData(d); setError(''); } })
                .catch(() => live && setError('Could not load the history.'));
            setData(null); load();
            const timer = custom ? null : setInterval(load, range === '1m' ? 5000 : 30000);
            return () => { live = false; if (timer) clearInterval(timer); };
        }, [node.name, range, period]);
        const show = () => {
            const p = readPeriod(from, to);
            if (p.error) { setError(p.error); return; }
            setError(''); setPeriod(p);
        };
        useEffect(() => {
            const onKey = (e) => e.key === 'Escape' && onClose();
            window.addEventListener('keydown', onKey);
            return () => window.removeEventListener('keydown', onKey);
        }, [onClose]);
        const st = STATE[node.status] || STATE.silent;
        const stat = (label, value) => (
            <div className={`${dark ? 'bg-gray-900' : 'bg-gray-50'} rounded-lg px-3 py-2 min-w-0`}>
                <div className="text-xs text-gray-500 whitespace-nowrap">{label}</div>
                <div className="font-semibold truncate">{value}</div>
            </div>
        );
        const span = custom ? (period ? period.until - period.since : 86400) : SPAN[range];
        const what = span <= 86400 ? 'beats' : 'minutes';
        const field = `rounded-lg border px-2 py-1 text-sm ${dark ? 'bg-gray-900 border-gray-600' : 'bg-white border-gray-300'}`;
        // On document.body, outside the animated view, so "fixed" always means the screen.
        return ReactDOM.createPortal(
            <div className="sh-overlay fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50 p-3 sm:p-4" onClick={onClose}>
                <div className={`sh-modal ${cardBg} rounded-xl w-full max-w-3xl min-w-0`} role="dialog" aria-modal="true"
                    aria-label={'Heartbeat history of ' + node.name} onClick={(e) => e.stopPropagation()}>
                    <div className={`flex items-start justify-between gap-3 p-4 sm:p-5 border-b ${borderClass} flex-shrink-0`}>
                        <div className="min-w-0">
                            <h2 className="text-lg sm:text-xl font-bold break-all">{node.name}</h2>
                            <div className="text-sm flex items-center gap-2 mt-1">
                                <span className={`w-2.5 h-2.5 rounded-full ${st.dot}`} />
                                <span className={st.text}>{st.label}</span>
                                <span className="text-gray-500">since {ago(node.since)}</span>
                            </div>
                        </div>
                        <button data-close onClick={onClose} title="Close" className={`p-2 rounded-lg ${dark ? 'hover:bg-gray-700' : 'hover:bg-gray-100'} flex-shrink-0`}>
                            <svg className="w-5 h-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M18 6 6 18M6 6l12 12" /></svg>
                        </button>
                    </div>
                    <div className="sh-modal-body p-4 sm:p-5 space-y-4">
                        <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="Period">
                            {RANGES.map(([r, label]) => (
                                <button key={r} role="tab" aria-selected={range === r} data-range={r}
                                    onClick={() => { if (r !== range) { setData(null); setError(''); setRange(r); } }}
                                    className={`px-3 py-1.5 rounded-lg text-sm font-medium whitespace-nowrap transition-colors ${range === r ? 'bg-blue-600 text-white' : dark ? 'bg-gray-700 hover:bg-gray-600' : 'bg-gray-100 hover:bg-gray-200'}`}>
                                    {label}
                                </button>
                            ))}
                            <button role="tab" aria-selected={custom} data-range="custom"
                                onClick={() => { if (!custom) { setData(null); setError(''); setPeriod(null); setRange('custom'); } }}
                                className={`px-3 py-1.5 rounded-lg text-sm font-medium whitespace-nowrap transition-colors ${custom ? 'bg-blue-600 text-white' : dark ? 'bg-gray-700 hover:bg-gray-600' : 'bg-gray-100 hover:bg-gray-200'}`}>
                                From / to
                            </button>
                        </div>
                        {custom && (
                            <div className="flex flex-wrap items-end gap-2 text-sm" id="hbPeriod">
                                <label className="flex flex-col gap-1">From
                                    <input id="hbFrom" type="datetime-local" className={field} value={from} max={to} onChange={(e) => setFrom(e.target.value)} /></label>
                                <label className="flex flex-col gap-1">To
                                    <input id="hbTo" type="datetime-local" className={field} value={to} min={from} onChange={(e) => setTo(e.target.value)} /></label>
                                <button id="hbShow" onClick={show} className="bg-blue-600 hover:bg-blue-700 text-white px-4 py-1.5 rounded-lg font-medium">Show</button>
                                <span className="text-xs text-gray-500 basis-full">Up to 366 days. Every heartbeat is shown for a day or less within the hours SenseHive keeps them; longer or older periods are drawn by the hour.</span>
                            </div>
                        )}
                        {error && <div className="text-red-500 text-sm">{error}</div>}
                        {!data && !error && <div className="h-56 flex items-center justify-center text-gray-500 text-sm">{custom && !period ? 'Pick From and To, then press Show.' : 'Loading...'}</div>}
                        {data && (
                            <div className="sh-fade-up space-y-4" key={custom && period ? 'c' + period.since + '-' + period.until : range}>
                                <div className={`rounded-lg border ${borderClass} p-2`}><Chart data={data} dark={dark} /></div>
                                <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-sm">
                                    {stat('Uptime', data.uptime + ' %')}
                                    {data.kind === 'beats' && stat('Heartbeats received', data.received)}
                                    {data.kind === 'beats' && stat('Typical interval', data.interval ? data.interval + ' s' : '-')}
                                    {data.kind === 'beats' && stat('Longest break', duration(data.longest_break))}
                                    {data.kind === 'beats' && stat('Breaks', data.breaks.length)}
                                    {data.kind === 'beats' && stat('Delay (median)', data.lag_ms == null ? '-' : data.lag_ms + ' ms')}
                                    {data.kind === 'hours' && stat('Hours with a gap', data.points.filter((p) => p[2] && p[1] < p[2]).length)}
                                </div>
                                {data.current_break && (
                                    <div id="hbDownNow" className={`text-sm rounded-lg border px-3 py-2 ${dark ? 'border-red-800 bg-gray-900 text-red-300' : 'border-red-300 bg-red-50 text-red-700'}`}>
                                        <b>{data.current_break.status === 'offline' ? 'Offline' : 'Silent'} for {duration(data.current_break.seconds)}</b>
                                        {' '}since the last heartbeat at {new Date(data.current_break.from * 1000).toLocaleString()}
                                        {data.current_break.lwt_at ? '; last will received ' + new Date(data.current_break.lwt_at * 1000).toLocaleString() : ''}
                                        {data.current_break.from < data.since ? ' (before this range)' : ''}
                                    </div>
                                )}
                                {data.kind === 'beats' && data.breaks.length > 0 && (
                                    <div>
                                        <h3 className="font-semibold text-sm mb-1">Breaks</h3>
                                        <ul className="text-sm space-y-1">
                                            {data.breaks.slice(-20).reverse().map((b, i) => (
                                                <li key={i} className="flex flex-wrap gap-x-2">
                                                    <span className="text-red-500 font-medium">{duration(b.seconds)}</span>
                                                    <span className="text-gray-500">{new Date(b.from * 1000).toLocaleString()}{b.to ? '' : ' (still going)'}</span>
                                                    {b.lwt_at && <span className="text-gray-500">last will {new Date(b.lwt_at * 1000).toLocaleTimeString()}</span>}
                                                </li>
                                            ))}
                                        </ul>
                                    </div>
                                )}
                            </div>
                        )}
                    </div>
                    <div className={`flex flex-wrap justify-end gap-2 p-4 sm:p-5 border-t ${borderClass} flex-shrink-0`}>
                        <button id="hbExportOne" disabled={custom && !period} onClick={() => download(exportUrl([node.name], what, span, custom ? period : null))}
                            className="bg-blue-600 hover:bg-blue-700 text-white px-4 py-2 rounded-lg text-sm font-medium transition-colors">
                            Export CSV ({what === 'beats' ? 'every heartbeat' : 'online minutes'})
                        </button>
                        <button onClick={onClose} className={`px-4 py-2 rounded-lg text-sm ${dark ? 'bg-gray-700 hover:bg-gray-600' : 'bg-gray-200 hover:bg-gray-300'} transition-colors`}>Close</button>
                    </div>
                </div>
            </div>,
            document.body
        );
    }

    // ------------------------------------------------------------- recycle bin
    // Nodes moved here are hidden, still checked, and nothing is stored for them;
    // "came back" marks one that sent heartbeats again. Emptied after 30 days.
    function Bin({ list, days, darkMode, cardBg, borderClass, onClose, onAction }) {
        const [picked, setPicked] = useState(new Set());
        const [sure, setSure] = useState(false);
        const [msg, setMsg] = useState('');
        const names = [...picked];
        const act = (action) => onAction(action, names).then((n) => { setMsg((action === 'restore' ? 'Restored ' : 'Deleted ') + n); setPicked(new Set()); setSure(false); })
            .catch((e) => setMsg(e.message));
        const btn = `px-3 py-2 rounded-lg text-sm font-medium border ${borderClass} ${darkMode ? 'hover:bg-gray-700' : 'hover:bg-gray-100'} disabled:opacity-50 transition-colors`;
        return ReactDOM.createPortal(
            <div className="sh-overlay fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50 p-3 sm:p-4" onClick={onClose}>
                <div id="hbBinDialog" className={`sh-modal ${cardBg} rounded-xl max-w-2xl w-full min-w-0`} role="dialog" aria-modal="true" aria-label="Recycle bin"
                    onClick={(e) => e.stopPropagation()}>
                    <div className="px-5 sm:px-6 pt-5 sm:pt-6 pb-3 flex-shrink-0">
                        <h2 className="text-xl font-bold">Recycle bin</h2>
                        <p className="text-sm text-gray-500 mt-1">Dead nodes wait here {days} days, then they are deleted. They are still checked but nothing is stored.</p>
                    </div>
                    <div className="sh-modal-body px-5 sm:px-6 pb-3 text-sm">
                        {list.length === 0 ? <p className="text-gray-500 py-6">The recycle bin is empty.</p> : (
                            <div className="overflow-x-auto">
                                <table id="hbBinTable" className="w-full">
                                    <thead><tr className={`text-left text-xs uppercase tracking-wide text-gray-500 border-b ${borderClass}`}>
                                        <th className="py-2 pr-2 w-8" /><th className="py-2 pr-3">Node</th><th className="py-2 pr-3 whitespace-nowrap">In the bin since</th>
                                        <th className="py-2 pr-3 whitespace-nowrap">Deleted in</th><th className="py-2" />
                                    </tr></thead>
                                    <tbody>{list.map((n) => (
                                        <tr key={n.name} className={`border-b last:border-b-0 ${borderClass}`}>
                                            <td className="py-2 pr-2"><input type="checkbox" aria-label={'Select ' + n.name} checked={picked.has(n.name)}
                                                onChange={() => setPicked((s) => { const x = new Set(s); x.has(n.name) ? x.delete(n.name) : x.add(n.name); return x; })} /></td>
                                            <td className="py-2 pr-3 font-medium break-all">{n.name}</td>
                                            <td className="py-2 pr-3 whitespace-nowrap">{ago(n.binned_at)}</td>
                                            <td className="py-2 pr-3 whitespace-nowrap">{n.days_left} days</td>
                                            <td className="py-2 whitespace-nowrap">{n.came_back_at &&
                                                <span className="hb-came-back px-2 py-0.5 rounded-full text-xs font-semibold bg-green-100 text-green-800" title={'Heartbeat ' + ago(n.came_back_at)}>came back</span>}</td>
                                        </tr>
                                    ))}</tbody>
                                </table>
                            </div>
                        )}
                    </div>
                    <div className={`flex flex-wrap items-center justify-end gap-2 px-5 sm:px-6 py-4 border-t ${borderClass} flex-shrink-0`}>
                        <span className="mr-auto text-sm text-gray-500">{msg}</span>
                        {sure ? (<>
                            <span className="text-sm text-red-600">Delete {names.length} for good, with all their history?</span>
                            <button type="button" className={btn} onClick={() => setSure(false)}>No</button>
                            <button id="hbBinDeleteYes" type="button" className="px-3 py-2 rounded-lg text-sm font-medium bg-red-600 hover:bg-red-700 text-white" onClick={() => act('delete')}>Delete</button>
                        </>) : (<>
                            <button id="hbBinDelete" type="button" className={btn} disabled={!names.length} onClick={() => setSure(true)}>Delete for good</button>
                            <button id="hbBinRestore" type="button" className={btn} disabled={!names.length} onClick={() => act('restore')}>Restore ({names.length})</button>
                            <button type="button" className="px-4 py-2 rounded-lg text-sm font-medium bg-blue-600 hover:bg-blue-700 text-white" onClick={onClose}>Close</button>
                        </>)}
                    </div>
                </div>
            </div>,
            document.body
        );
    }

    // Add a node without EdgeShell: a join token for the agent's setup.py on the node
    function Join({ darkMode, cardBg, borderClass, onClose }) {
        const [info, setInfo] = useState(null);
        const [name, setName] = useState('');
        const [made, setMade] = useState(null);
        const [many, setMany] = useState(false);                    // one node or many (a CSV)
        const [names, setNames] = useState('');
        const [prefix, setPrefix] = useState('pi-node-');
        const [range, setRange] = useState({ from: 1, to: 10 });
        const [bulk, setBulk] = useState(null);
        const [error, setError] = useState('');
        const [note, setNote] = useState('');
        useEffect(() => { fetch('api/heartbeat/join').then((r) => r.json()).then(setInfo).catch(() => setError('Could not reach SenseHive')); }, []);
        useEffect(() => {
            const k = (e) => { if (e.key === 'Escape') onClose(); };
            document.addEventListener('keydown', k);
            return () => document.removeEventListener('keydown', k);
        }, [onClose]);
        const create = () => {
            setError(''); setNote('');
            if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$/.test(name.trim())) {
                setError('A node name is 1 to 63 letters, digits, dots, dashes or underscores, starting with a letter or digit.');
                return;
            }
            fetch('api/heartbeat/join', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ node: name.trim() }) })
                .then((r) => r.json().then((d) => { if (!r.ok) throw new Error(d.error || 'Failed'); setMade(d); }))
                .catch((e) => setError(e.message));
        };
        const NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$/;
        const list = names.split(/[\s,;]+/).map((x) => x.trim()).filter(Boolean);
        const fill = () => {
            const from = Math.max(0, parseInt(range.from, 10) || 0), to = Math.min(from + 499, parseInt(range.to, 10) || 0);
            const width = String(to).length < 2 ? 2 : String(to).length;
            const out = [];
            for (let i = from; i <= to; i++) out.push(prefix + String(i).padStart(width, '0'));
            setNames(out.join('\n'));
        };
        const createMany = () => {
            setError(''); setNote('');
            const bad = list.filter((x) => !NAME.test(x));
            if (!list.length || list.length > 500) { setError('Give 1 to 500 node names.'); return; }
            if (bad.length) { setError('Not valid names: ' + bad.slice(0, 5).join(', ')); return; }
            if (new Set(list).size !== list.length) { setError('A node name is listed twice.'); return; }
            fetch('api/heartbeat/join', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ nodes: list }) })
                .then((r) => r.json().then((d) => { if (!r.ok) throw new Error(d.error || 'Failed'); setBulk(d); }))
                .catch((e) => setError(e.message));
        };
        const saveCsv = () => {
            const body = 'node,token\n' + bulk.tokens.map((t) => t.node + ',' + t.token).join('\n') + '\n';
            const a = document.createElement('a');
            a.href = URL.createObjectURL(new Blob([body], { type: 'text/csv' }));
            a.download = 'heartbeat-tokens-' + bulk.fleet + '.csv';
            document.body.appendChild(a); a.click(); a.remove();
            setTimeout(() => URL.revokeObjectURL(a.href), 1000);
            setNote('CSV saved');
        };
        const copy = (text, what) => {
            const done = (ok) => setNote(ok ? what + ' copied' : 'Copy failed: select it and copy');
            if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(() => done(true), () => done(false));
            else done(false);
        };
        const cmds = 'git clone https://github.com/855princekumar/mqtt-heartbeat-service\ncd mqtt-heartbeat-service\nsudo python3 setup.py';
        const btn = `px-3 py-2 rounded-lg text-sm font-medium border ${borderClass} ${darkMode ? 'hover:bg-gray-700' : 'hover:bg-gray-100'} disabled:opacity-50 transition-colors`;
        const pri = 'px-4 py-2 rounded-lg text-sm font-medium bg-blue-600 hover:bg-blue-700 text-white disabled:opacity-50';
        const field = `w-full px-3 py-2 rounded-lg border ${borderClass} ${darkMode ? 'bg-gray-700 text-white' : 'bg-white text-gray-900'}`;
        const code = `block font-mono text-xs break-all whitespace-pre-wrap rounded-lg p-3 ${darkMode ? 'bg-gray-900' : 'bg-gray-100'}`;
        return ReactDOM.createPortal(
            <div className="sh-overlay fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50 p-3 sm:p-4" onClick={onClose}>
                <div id="hbJoinDialog" className={`sh-modal ${cardBg} rounded-xl max-w-2xl w-full min-w-0`} role="dialog" aria-modal="true" aria-label="Add a node"
                    onClick={(e) => e.stopPropagation()}>
                    <div className="px-5 sm:px-6 pt-5 sm:pt-6 pb-3 flex-shrink-0">
                        <h2 className="text-xl font-bold">Add a node</h2>
                        <p className="text-sm text-gray-500 mt-1">On any Linux node (Raspberry Pi, gateway, server), no EdgeShell needed. The node then appears here by itself.</p>
                    </div>
                    <div className="sh-modal-body px-5 sm:px-6 pb-3 text-sm space-y-3">
                        {info && !info.enabled && (
                            <p id="hbJoinOff" className="text-amber-700">The heartbeat receiver is off. Set <code className="font-mono">HEARTBEAT_MASTER_KEY=auto</code> (a
                                private fleet key for this SenseHive, kept with its data) or your fleet key, and restart SenseHive.</p>
                        )}
                        {info && info.enabled && !made && !bulk && (
                            <div className="flex gap-2" role="tablist">
                                <button id="hbJoinOne" type="button" role="tab" aria-selected={!many} onClick={() => { setMany(false); setError(''); }}
                                    className={`px-3 py-1.5 rounded-lg font-medium border ${borderClass} ${!many ? 'bg-blue-600 text-white border-blue-600' : ''}`}>One node</button>
                                <button id="hbJoinMany" type="button" role="tab" aria-selected={many} onClick={() => { setMany(true); setError(''); }}
                                    className={`px-3 py-1.5 rounded-lg font-medium border ${borderClass} ${many ? 'bg-blue-600 text-white border-blue-600' : ''}`}>Many nodes (CSV)</button>
                            </div>
                        )}
                        {info && info.enabled && many && !bulk && (<>
                            <label className="block">
                                <span className="font-medium">Node names</span>
                                <textarea id="hbJoinNames" rows={6} className={field + ' mt-1 font-mono text-xs'} value={names} placeholder={'pi-node-01\npi-node-02\ngateway-01'}
                                    onChange={(e) => setNames(e.target.value)} />
                                <span className="text-xs text-gray-500">One per line (or commas), up to 500. {list.length} listed.</span>
                            </label>
                            <div className="flex flex-wrap items-end gap-2 text-xs">
                                <label>Prefix <input id="hbJoinPrefix" className={field + ' w-32'} value={prefix} onChange={(e) => setPrefix(e.target.value)} /></label>
                                <label>From <input type="number" min="0" className={field + ' w-20'} value={range.from} onChange={(e) => setRange({ ...range, from: e.target.value })} /></label>
                                <label>To <input id="hbJoinTo" type="number" min="0" className={field + ' w-20'} value={range.to} onChange={(e) => setRange({ ...range, to: e.target.value })} /></label>
                                <button id="hbJoinFill" type="button" className={btn} onClick={fill}>Fill the list</button>
                            </div>
                            <p className="text-xs text-gray-500">Fleet <b className="font-mono">{info.fleet}</b>. Each node gets its own token: a copied token speaks for one node only.</p>
                        </>)}
                        {bulk && (<>
                            <p id="hbJoinMade"><b>{bulk.tokens.length}</b> tokens made, one per node. They are shown only now: download the CSV and keep it private.
                                {bulk.tokens.some((t) => t.known) && ' Some nodes are already known: a node set up with its new token takes its place.'}</p>
                            <p>Set the nodes up with the agent's bulk tool (SSH, no EdgeShell), from a clone of the
                                <a className="text-blue-600 underline mx-1" href={info.agent} target="_blank" rel="noopener noreferrer">heartbeat agent</a>:</p>
                            <code className={code}>{'python tools/bulk_setup.py     # set up nodes: pick this CSV and your nodes CSV'}</code>
                            <p className="text-xs text-gray-500">Or one by one: on each node <code className="font-mono">sudo python3 setup.py</code> with its row's token. The nodes appear here by themselves.</p>
                        </>)}
                        {info && info.enabled && !many && !made && (<>
                            <label className="block">
                                <span className="font-medium">Node name</span>
                                <input id="hbJoinName" className={field + ' mt-1'} value={name} maxLength={63} autoFocus placeholder="pi-node-01"
                                    onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && name.trim()) create(); }} />
                                <span className="text-xs text-gray-500">Letters, digits, dots, dashes, underscores: the name shown on this page.</span>
                            </label>
                            <p className="text-xs text-gray-500">Fleet <b id="hbFleet" className="font-mono">{info.fleet}</b>, broker {info.broker}:{info.port}{info.tls ? ' (TLS)' : ''}.
                                Only nodes with a token from this SenseHive can appear here.</p>
                        </>)}
                        {made && (<>
                            {made.known && <p className="text-amber-700">{made.node} is already known: a node set up with this token takes its place.</p>}
                            <p><b>1.</b> On the node, over SSH or at its own screen:</p>
                            <code className={code}>{cmds}</code>
                            <p><b>2.</b> Paste this join token when asked, then the broker username and password. The token is a secret for <b>{made.node}</b> only: do not share it or save it in a file.</p>
                            <code id="hbJoinToken" className={code}>{made.token}</code>
                            <p className="text-xs text-gray-500">setup.py checks the token and installs the agent as a system service; the node never holds the
                                fleet master key. It shows fleet <b className="font-mono">{made.fleet}</b> with <code className="font-mono">sudo python3 setup.py --status</code>.</p>
                        </>)}
                        {error && <p className="text-red-600">{error}</p>}
                    </div>
                    <div className={`flex flex-wrap items-center justify-end gap-2 px-5 sm:px-6 py-4 border-t ${borderClass} flex-shrink-0`}>
                        <span className="mr-auto text-sm text-green-600">{note}</span>
                        {bulk ? (<>
                            <button id="hbJoinCsv" type="button" className={pri} onClick={saveCsv}>Download CSV</button>
                            <button type="button" className={btn} onClick={onClose}>Done</button>
                        </>) : many ? (<>
                            <button type="button" className={btn} onClick={onClose}>Cancel</button>
                            {info && info.enabled && <button id="hbJoinMakeMany" type="button" className={pri} disabled={!list.length} onClick={createMany}>Create {list.length || ''} tokens</button>}
                        </>) : made ? (<>
                            <button type="button" className={btn} onClick={() => copy(cmds, 'Commands')}>Copy commands</button>
                            <button id="hbJoinCopy" type="button" className={btn} onClick={() => copy(made.token, 'Token')}>Copy token</button>
                            <button type="button" className={btn} onClick={() => { setMade(null); setName(''); setNote(''); }}>Another node</button>
                            <button type="button" className={pri} onClick={onClose}>Done</button>
                        </>) : (<>
                            <button type="button" className={btn} onClick={onClose}>Cancel</button>
                            {info && info.enabled && <button id="hbJoinGo" type="button" className={pri} disabled={!name.trim()} onClick={create}>Create token</button>}
                        </>)}
                    </div>
                </div>
            </div>,
            document.body
        );
    }

    // ------------------------------------------------------------- brokers
    // One row per heartbeat broker from /api/heartbeat/status: never a login (the API
    // has none). The state is written out in words; the dot only repeats it.
    function since(sec) {
        if (sec == null) return 'never';
        if (sec < 60) return sec + ' s ago';
        if (sec < 3600) return Math.round(sec / 60) + ' min ago';
        if (sec < 86400) return Math.round(sec / 3600) + ' h ago';
        return Math.round(sec / 86400) + ' d ago';
    }
    function Brokers({ status, cardBg, borderClass }) {
        const list = (status && status.brokers) || [];
        if (!list.length) return null;
        const up = list.filter((b) => b.healthy).length;
        return (
            <section id="hbBrokers" aria-labelledby="hbBrokersTitle" className={`${cardBg} border ${borderClass} rounded-xl px-4 py-3 text-sm`}>
                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 mb-2">
                    <h2 id="hbBrokersTitle" className="font-semibold">Brokers</h2>
                    <span className="text-gray-500">{up} of {list.length} connected</span>
                    <span className="text-gray-500 ml-auto whitespace-nowrap" title="Messages heard again over another broker, counted once">
                        Duplicates: {status.duplicates || 0}
                    </span>
                </div>
                <p id="hbBrokersSource" className="text-xs text-gray-500 mb-2">
                    {status.brokers_source === 'edgeshell'
                        ? 'This list is managed in EdgeShell (Node Fleet, Fleet Setup, Heartbeat settings): add, remove, order and switch brokers there.'
                        : "This list comes from SenseHive's settings (HEARTBEAT_BROKERS). With HEARTBEAT_CONFIG_TOKEN set, EdgeShell manages it from Fleet Setup."}
                </p>
                <ul className="space-y-2">
                    {list.map((b, i) => {
                        const ok = b.healthy;
                        const state = ok ? 'connected' : 'not connected';
                        return (
                            <li key={i} className={`hb-broker border-t ${borderClass} pt-2 first:border-t-0 first:pt-0`} data-state={ok ? 'connected' : 'down'}>
                                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                                    <span className="font-medium break-all min-w-0">{b.name}</span>
                                    <span className="font-mono text-xs text-gray-500 break-all min-w-0">
                                        {b.host}:{b.port}{b.transport === 'websockets' ? ' (websockets)' : ''}{b.tls ? ' TLS' : ''}
                                    </span>
                                    <span className={`hb-broker-state inline-flex items-center gap-1.5 font-semibold whitespace-nowrap ${ok ? 'text-green-600' : 'text-red-500'}`}>
                                        <span aria-hidden="true" className={`w-2 h-2 rounded-full ${ok ? 'bg-green-500' : 'bg-red-500'}`} />{state}
                                    </span>
                                </div>
                                {!ok && b.reason && <p className="hb-broker-reason text-xs text-gray-500 break-words mt-0.5">Reason: {b.reason}</p>}
                                <dl className="flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-gray-500 mt-1">
                                    <div className="whitespace-nowrap"><dt className="inline">Last message: </dt><dd className="inline">{since(b.last_message_seconds)}</dd></div>
                                    {b.messages != null && <div className="whitespace-nowrap"><dt className="inline">Messages since start: </dt><dd className="inline">{b.messages}</dd></div>}
                                    {b.duplicates != null && <div className="whitespace-nowrap"><dt className="inline">Duplicates: </dt><dd className="inline">{b.duplicates}</dd></div>}
                                </dl>
                            </li>
                        );
                    })}
                </ul>
            </section>
        );
    }

    // ------------------------------------------------------------- view
    function HeartbeatsView({ darkMode, cardBg, borderClass }) {
        const [info, setInfo] = useState(null);
        const [selected, setSelected] = useState(new Set());
        const [open, setOpen] = useState(null);
        const [what, setWhat] = useState('beats');
        const [period, setPeriod] = useState('86400');
        const [state, setState] = useState('all');                 // all | online | offline | silent
        const [bin, setBin] = useState({ nodes: [], days: 30 });
        const [binOpen, setBinOpen] = useState(false);
        const [joinOpen, setJoinOpen] = useState(false);
        const [status, setStatus] = useState(null);
        const load = useCallback(() => {
            fetch('api/heartbeat/nodes').then((r) => r.json()).then(setInfo).catch(() => {});
            fetch('api/heartbeat/status').then((r) => r.ok ? r.json() : null).then(setStatus).catch(() => {});
            fetch('api/heartbeat/bin').then((r) => r.ok ? r.json() : null).then((d) => d && setBin(d)).catch(() => {});
        }, []);
        useEffect(() => { load(); const t = setInterval(load, 10000); return () => clearInterval(t); }, [load]);
        const binAction = (action, names) => fetch('api/heartbeat/bin', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action, names }),
        }).then((r) => r.json().then((d) => { if (!r.ok) throw new Error(d.error || 'Failed'); load(); return d.changed; }));
        const closeJoin = useCallback(() => { setJoinOpen(false); load(); }, [load]);
        const toBin = () => binAction('bin', [...selected]).then(() => setSelected(new Set())).catch(() => {});
        const all = info ? info.nodes : [];
        const counts = useMemo(() => all.reduce((c, n) => (c[n.status] = (c[n.status] || 0) + 1, c), {}), [all]);
        const nodes = state === 'all' ? all : all.filter((n) => n.status === state);
        const allOn = nodes.length > 0 && nodes.every((n) => selected.has(n.name));
        const toggle = (name) => setSelected((s) => { const n = new Set(s); n.has(name) ? n.delete(name) : n.add(name); return n; });
        const field = `px-2 py-1.5 rounded-lg border ${borderClass} ${darkMode ? 'bg-gray-700 text-white' : 'bg-white text-gray-900'}`;

        if (!info) return <div className="text-center py-16 text-gray-500">Loading heartbeats...</div>;
        return (
            <div className="space-y-4">
                <div className={`sh-bar ${cardBg} border ${borderClass} rounded-xl px-4 py-3 flex flex-wrap items-center gap-3 text-sm`}>
                    <span className="text-gray-500 mr-auto min-w-0">
                        {!info.enabled ? 'Receiver off: set HEARTBEAT_MASTER_KEY' : info.connected ? 'Connected to the heartbeat broker' : 'Not connected to the heartbeat broker'}
                    </span>
                    <label className="flex items-center gap-2 text-gray-500">Status
                        <select id="hbState" value={state} onChange={(e) => setState(e.target.value)} className={field}>
                            <option value="all">All ({all.length})</option>
                            <option value="online">Online ({counts.online || 0})</option>
                            <option value="offline">Offline ({counts.offline || 0})</option>
                            <option value="silent">Silent ({counts.silent || 0})</option>
                        </select>
                    </label>
                    <label className="flex items-center gap-2 text-gray-500">Export
                        <select id="hbWhat" value={what} onChange={(e) => setWhat(e.target.value)} className={field}>
                            <option value="beats">every heartbeat</option>
                            <option value="minutes">online minutes</option>
                            <option value="events">status changes</option>
                        </select>
                    </label>
                    <select id="hbPeriod" value={period} onChange={(e) => setPeriod(e.target.value)} className={field} aria-label="Period">
                        <option value="3600">last hour</option>
                        <option value="86400">last day</option>
                        <option value="604800">last 7 days</option>
                        <option value="2592000">last 30 days</option>
                    </select>
                    <button id="hbExportSelected" disabled={!selected.size} onClick={() => download(exportUrl([...selected], what, +period))}
                        className="bg-blue-600 hover:bg-blue-700 text-white px-3 py-1.5 rounded-lg font-medium whitespace-nowrap disabled:opacity-50 disabled:cursor-not-allowed transition-colors">
                        Selected ({selected.size})
                    </button>
                    <button id="hbExportAll" disabled={!nodes.length} onClick={() => download(exportUrl('all', what, +period))}
                        className={`px-3 py-1.5 rounded-lg font-medium whitespace-nowrap border ${borderClass} ${darkMode ? 'hover:bg-gray-700' : 'hover:bg-gray-100'} disabled:opacity-50 transition-colors`}>
                        All nodes
                    </button>
                    <button id="hbToBin" disabled={!selected.size} onClick={toBin} title="Move dead nodes to the recycle bin"
                        className={`px-3 py-1.5 rounded-lg font-medium whitespace-nowrap border ${borderClass} ${darkMode ? 'hover:bg-gray-700' : 'hover:bg-gray-100'} disabled:opacity-50 transition-colors`}>
                        Move to bin ({selected.size})
                    </button>
                    <button id="hbAddNode" onClick={() => setJoinOpen(true)} title="Add a node without EdgeShell"
                        className="bg-blue-600 hover:bg-blue-700 text-white px-3 py-1.5 rounded-lg font-medium whitespace-nowrap transition-colors">
                        Add node
                    </button>
                    <button id="hbBinOpen" onClick={() => setBinOpen(true)} title="Nodes in the recycle bin"
                        className={`px-3 py-1.5 rounded-lg font-medium whitespace-nowrap border ${borderClass} ${darkMode ? 'hover:bg-gray-700' : 'hover:bg-gray-100'} transition-colors`}>
                        Recycle bin ({bin.nodes.length})
                        {bin.nodes.some((n) => n.came_back_at) && (
                            <span className="ml-1.5 px-1.5 py-0.5 rounded text-xs bg-amber-100 text-amber-800" title="A node in the bin is sending heartbeats again">came back</span>
                        )}
                    </button>
                </div>

                {info.enabled && <Brokers status={status} cardBg={cardBg} borderClass={borderClass} />}

                {nodes.length === 0 ? (
                    <div className="text-center py-16 text-gray-500">
                        {all.length ? 'No node is ' + state + ' right now.' : 'No heartbeats yet. Nodes appear here by themselves on their first heartbeat.'}
                    </div>
                ) : (
                    <div className={`${cardBg} border ${borderClass} rounded-xl overflow-x-auto`}>
                        <table id="hbTable" className="w-full text-sm">
                            <thead>
                                <tr className={`text-left text-xs uppercase tracking-wide text-gray-500 border-b ${borderClass}`}>
                                    <th className="px-3 py-2.5 w-8">
                                        <input id="hbSelectAll" type="checkbox" aria-label="Select all" checked={allOn}
                                            onChange={() => setSelected(allOn ? new Set() : new Set(nodes.map((n) => n.name)))} />
                                    </th>
                                    <th className="px-3 py-2.5">Node</th>
                                    <th className="px-3 py-2.5">Status</th>
                                    <th className="px-3 py-2.5 whitespace-nowrap">Last heartbeat</th>
                                    <th className="px-3 py-2.5">Since</th>
                                    <th className="px-3 py-2.5 whitespace-nowrap">Last will</th>
                                    <th className="px-3 py-2.5">Agent</th>
                                    <th className="px-3 py-2.5" />
                                </tr>
                            </thead>
                            <tbody>
                                {nodes.map((n) => {
                                    const st = STATE[n.status] || STATE.silent;
                                    return (
                                        <tr key={n.name} className={`border-b last:border-b-0 ${borderClass}`}>
                                            <td className="px-3 py-2.5"><input type="checkbox" aria-label={'Select ' + n.name}
                                                checked={selected.has(n.name)} onChange={() => toggle(n.name)} /></td>
                                            <td className="px-3 py-2.5 font-medium break-all min-w-[9rem]">{n.name}</td>
                                            <td className="px-3 py-2.5 whitespace-nowrap">
                                                <span className={`hb-state inline-flex items-center gap-1.5 font-semibold ${st.text}`} data-state={n.status}>
                                                    <span className={`w-2 h-2 rounded-full ${st.dot}`} />{st.label}
                                                </span>
                                            </td>
                                            <td className="px-3 py-2.5 whitespace-nowrap">{ago(n.last_seen)}</td>
                                            <td className="px-3 py-2.5 whitespace-nowrap">{ago(n.since)}</td>
                                            <td className="px-3 py-2.5 whitespace-nowrap">{n.lwt_at ? ago(n.lwt_at) : 'never'}</td>
                                            <td className="px-3 py-2.5 text-gray-500 whitespace-nowrap">{n.agent_version || ''}</td>
                                            <td className="px-3 py-2.5 text-right">
                                                <button className="hb-history px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-xs font-medium whitespace-nowrap transition-colors"
                                                    onClick={() => setOpen(n)}>History</button>
                                            </td>
                                        </tr>
                                    );
                                })}
                            </tbody>
                        </table>
                    </div>
                )}
                <p className="text-xs text-gray-500">
                    {all.length} nodes: {counts.online || 0} online, {counts.silent || 0} silent, {counts.offline || 0} offline.
                    Every heartbeat is kept for 48 hours, online minutes and status changes for 30 days.
                </p>
                {open && <History node={open} dark={darkMode} cardBg={cardBg} borderClass={borderClass} onClose={() => setOpen(null)} />}
                {binOpen && <Bin list={bin.nodes} days={bin.days} darkMode={darkMode} cardBg={cardBg} borderClass={borderClass}
                    onClose={() => setBinOpen(false)} onAction={binAction} />}
                {joinOpen && <Join darkMode={darkMode} cardBg={cardBg} borderClass={borderClass} onClose={closeJoin} />}
            </div>
        );
    }

    window.SenseHiveHeartbeats = HeartbeatsView;
})();
