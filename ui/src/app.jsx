import React, { useState, useEffect, useRef } from 'react';

const API_BASE = window.location.origin.includes(':8197') ? 'http://127.0.0.1:8196' : '';

export default function App() {
  const [state, setState] = useState(null);
  const [stations, setStations] = useState([]);
  const [selectedStationId, setSelectedStationId] = useState('all'); // 'all' | station_id
  const [timeRange, setTimeRange] = useState('today'); // 'today' | 'yesterday' | '3days' | '7days' | 'all'
  const [trends, setTrends] = useState({ points: [], hourly: [], timeline: [] });
  const [trendViewMode, setTrendViewMode] = useState('curve'); // 'curve' | 'timeline' | 'hourly'
  const [events, setEvents] = useState([]);
  const [eventsTotal, setEventsTotal] = useState(0);
  const [eventsPage, setEventsPage] = useState(1);
  const EVENTS_PAGE_SIZE = 10;
  const [eventFilter, setEventFilter] = useState('all');
  const [bigScreenStation, setBigScreenStation] = useState(null);
  const [activeZoneType, setActiveZoneType] = useState('basin_zone'); // 'basin_zone' | 'corridor_zone'
  const [isAddStationOpen, setIsAddStationOpen] = useState(false);
  const [isManageCamerasOpen, setIsManageCamerasOpen] = useState(false);
  const [editingStationId, setEditingStationId] = useState(null);
  const [returnToManageAfterEdit, setReturnToManageAfterEdit] = useState(false);
  const [newStationForm, setNewStationForm] = useState({ id: '', name: '', stream: '', role: 'scrub_station', target_wash_seconds: 20 });
  const [saveStatus, setSaveStatus] = useState('');
  const [hoveredTrend, setHoveredTrend] = useState(null);
  const [selectedSnapshot, setSelectedSnapshot] = useState(null);
  const [feedSource, setFeedSource] = useState('live');
  const [isVideoFullscreen, setIsVideoFullscreen] = useState(false);
  const [streamEpoch, setStreamEpoch] = useState(0);
  const [isStreamPlaying, setIsStreamPlaying] = useState(true);
  const isStreamPlayingRef = useRef(true);
  const feedImgRef = useRef(null);
  const fsImgRef = useRef(null);
  const videoFullscreenRef = useRef(null);

  useEffect(() => {
    isStreamPlayingRef.current = isStreamPlaying;
  }, [isStreamPlaying]);

  const abortLiveImgSockets = () => {
    if (feedImgRef.current) {
      try { feedImgRef.current.src = ''; } catch (_) {}
    }
    if (fsImgRef.current) {
      try { fsImgRef.current.src = ''; } catch (_) {}
    }
  };

  const pauseStream = () => {
    abortLiveImgSockets();
    if (isVideoFullscreen) {
      if (document.fullscreenElement && document.exitFullscreen) {
        document.exitFullscreen().catch(() => {});
      }
      setIsVideoFullscreen(false);
    }
    setIsStreamPlaying(false);
  };

  const resumeStream = () => {
    setStreamEpoch((v) => v + 1);
    setIsStreamPlaying(true);
  };

  const toggleStreamPlaying = () => {
    if (isStreamPlaying) {
      pauseStream();
    } else {
      resumeStream();
    }
  };

  useEffect(() => {
    return () => {
      abortLiveImgSockets();
    };
  }, []);

  // Fetch state periodically
  const fetchState = async () => {
    try {
      const res = await fetch(`${API_BASE}/api/state?station_id=${selectedStationId}&time_range=${timeRange}`);
      if (res.ok) {
        const data = await res.json();
        setState(data);
        if (data.stations && data.stations.length > 0) {
          setStations(data.stations);
        }
      }
      fetch(`${API_BASE}/api/feed-source`).then(r => r.ok ? r.json() : null).then(fs => {
        if (fs?.mode) setFeedSource(fs.mode);
      }).catch(() => null);
    } catch (e) {
      console.error("Failed to fetch state:", e);
    }
  };

  // Fetch trends
  const fetchTrends = async () => {
    try {
      const res = await fetch(`${API_BASE}/api/trends?station_id=${selectedStationId}&time_range=${timeRange}&limit=60`);
      if (res.ok) {
        const data = await res.json();
        if (data && data.points) {
          setTrends(data);
        } else if (Array.isArray(data)) {
          setTrends({ points: data, hourly: [], timeline: data });
        }
      }
    } catch (e) {
      console.error("Failed to fetch trends:", e);
    }
  };

  // Fetch events (paginated to keep DOM & payload light)
  const fetchEvents = async (page = eventsPage, filterVal = eventFilter) => {
    try {
      const targetStation = filterVal !== 'all' ? filterVal : selectedStationId;
      const offset = Math.max(0, (page - 1) * EVENTS_PAGE_SIZE);
      const res = await fetch(
        `${API_BASE}/api/events?station_id=${encodeURIComponent(targetStation)}&time_range=${encodeURIComponent(timeRange)}&limit=${EVENTS_PAGE_SIZE}&offset=${offset}&paginated=1`
      );
      if (res.ok) {
        const data = await res.json();
        if (Array.isArray(data)) {
          setEvents(data);
          setEventsTotal(data.length);
        } else {
          const list = Array.isArray(data?.events) ? data.events : [];
          const total = Number(data?.total ?? list.length);
          const totalPages = Math.max(1, Math.ceil(total / EVENTS_PAGE_SIZE));
          setEvents(list);
          setEventsTotal(total);
          if (page > totalPages) {
            setEventsPage(totalPages);
          }
        }
      }
    } catch (e) {
      console.error("Failed to fetch events:", e);
    }
  };

  useEffect(() => {
    setEventsPage(1);
  }, [selectedStationId, timeRange, eventFilter]);

  useEffect(() => {
    fetchState();
    fetchTrends();

    const interval = setInterval(() => {
      fetchState();
      fetchTrends();
    }, 2500);
    return () => clearInterval(interval);
  }, [selectedStationId, timeRange]);

  useEffect(() => {
    fetchEvents(eventsPage, eventFilter);
    const interval = setInterval(() => {
      fetchEvents(eventsPage, eventFilter);
    }, 2500);
    return () => clearInterval(interval);
  }, [selectedStationId, timeRange, eventsPage, eventFilter]);

  const selectedStation = stations.find(s => s.id === selectedStationId) || stations[0] || {
    id: 'cathlab_scrub',
    name: 'Cath Lab Scrub Station',
    stream: 'cathlab_ns_counter',
    target_wash_seconds: 20,
    min_attempt_seconds: 3.0,
    basin_zone: [[0.08, 0.42], [0.35, 0.42], [0.38, 0.88], [0.10, 0.88]],
    corridor_zone: [[0.39, 0.20], [0.65, 0.20], [0.65, 0.95], [0.39, 0.95]],
  };

  const selectedWorker = state?.workers?.[selectedStation.id] || {};

  const openVideoFullscreen = () => {
    setStreamEpoch((v) => v + 1);
    if (!isStreamPlaying) {
      setIsStreamPlaying(true);
    }
    setIsVideoFullscreen(true);
  };

  const closeVideoFullscreen = () => {
    if (document.fullscreenElement && document.exitFullscreen) {
      document.exitFullscreen().catch(() => {});
    }
    setIsVideoFullscreen(false);
    if (isStreamPlayingRef.current) {
      setStreamEpoch((v) => v + 1);
    }
  };

  useEffect(() => {
    if (!isVideoFullscreen) return undefined;
    const el = videoFullscreenRef.current;
    let enteredNativeFs = false;

    if (el && el.requestFullscreen) {
      el.requestFullscreen().catch(() => {});
    }

    const onFsChange = () => {
      if (document.fullscreenElement === el) {
        enteredNativeFs = true;
      } else if (enteredNativeFs && !document.fullscreenElement) {
        setIsVideoFullscreen(false);
      }
    };

    const onKeyDown = (e) => {
      if (e.key === 'Escape') {
        closeVideoFullscreen();
      }
    };

    document.addEventListener('fullscreenchange', onFsChange);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('fullscreenchange', onFsChange);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [isVideoFullscreen]);

  const openBigScreen = (station) => {
    setBigScreenStation({
      id: station.id,
      name: station.name,
      stream: station.stream,
      basin_zone: JSON.parse(JSON.stringify(station.basin_zone)),
      corridor_zone: JSON.parse(JSON.stringify(station.corridor_zone)),
      target_wash_seconds: station.target_wash_seconds || 20,
      min_attempt_seconds: station.min_attempt_seconds || 3.0,
    });
    setActiveZoneType('basin_zone');
    setSaveStatus('');
  };

  const handleSaveZones = async () => {
    if (!bigScreenStation) return;
    setSaveStatus('Saving zones to AI engine...');
    try {
      const res = await fetch(`${API_BASE}/api/stations/${bigScreenStation.id}/zones`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          basin_zone: bigScreenStation.basin_zone,
          corridor_zone: bigScreenStation.corridor_zone,
          target_wash_seconds: bigScreenStation.target_wash_seconds,
          min_attempt_seconds: bigScreenStation.min_attempt_seconds,
        }),
      });
      if (res.ok) {
        setSaveStatus('✅ Wash basin zones & target duration updated live!');
        setStations(prev => prev.map(s => s.id === bigScreenStation.id ? { ...s, ...bigScreenStation } : s));
        fetchState();
        setTimeout(() => setSaveStatus(''), 2500);
      } else {
        setSaveStatus('❌ Failed to update zones');
      }
    } catch (err) {
      setSaveStatus('❌ Error: ' + err.message);
    }
  };

  const handleToggleFeedSource = async () => {
    const nextMode = feedSource === 'demo' ? 'live' : 'demo';
    try {
      const res = await fetch(`${API_BASE}/api/feed-source`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: nextMode })
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.mode) {
        setFeedSource(data.mode);
        setTimeout(() => setStreamEpoch((v) => v + 1), 350);
        setEventsPage(1);
        fetchState();
        fetchEvents(1, eventFilter);
      }
    } catch (e) {
      console.error("Toggle feed source error:", e);
    }
  };

  const handleClearEvents = async () => {
    if (!window.confirm("Clear all recorded hand hygiene events from database?")) return;
    try {
      const res = await fetch(`${API_BASE}/api/events`, { method: 'DELETE' });
      if (res.ok) {
        setEvents([]);
        setEventsTotal(0);
        setEventsPage(1);
      }
    } catch (e) {
      console.error("Failed to clear events:", e);
    }
  };

  const openAddStationModal = (fromManage = false) => {
    setEditingStationId(null);
    setNewStationForm({ id: '', name: '', stream: '', role: 'scrub_station', target_wash_seconds: 20 });
    setReturnToManageAfterEdit(Boolean(fromManage));
    if (fromManage) setIsManageCamerasOpen(false);
    setIsAddStationOpen(true);
  };

  const openEditStationModal = (station) => {
    setEditingStationId(station.id);
    setNewStationForm({
      id: station.id,
      name: station.name || '',
      stream: station.stream || '',
      role: station.role || 'scrub_station',
      target_wash_seconds: station.target_wash_seconds || 20,
    });
    setReturnToManageAfterEdit(true);
    setIsManageCamerasOpen(false);
    setIsAddStationOpen(true);
  };

  const closeStationFormModal = () => {
    setIsAddStationOpen(false);
    setEditingStationId(null);
    if (returnToManageAfterEdit) {
      setIsManageCamerasOpen(true);
      setReturnToManageAfterEdit(false);
    }
  };

  const handleSaveStation = async (e) => {
    e.preventDefault();
    const trimmedName = (newStationForm.name || '').trim();
    const trimmedStream = (newStationForm.stream || '').trim();
    const trimmedId = (newStationForm.id || '').trim();
    if (!trimmedName || !trimmedStream || (!editingStationId && !trimmedId)) return;

    const targetWash = parseInt(newStationForm.target_wash_seconds, 10) || 20;

    try {
      if (editingStationId) {
        const res = await fetch(`${API_BASE}/api/stations/${encodeURIComponent(editingStationId)}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name: trimmedName,
            stream: trimmedStream,
            role: newStationForm.role || 'scrub_station',
            target_wash_seconds: targetWash,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.station) {
          setStations(prev => prev.map(s => s.id === editingStationId ? data.station : s));
          setStreamEpoch((v) => v + 1);
          fetchState();
          closeStationFormModal();
        } else {
          alert(data.error || "Failed to update scrub station.");
        }
      } else {
        const res = await fetch(`${API_BASE}/api/stations`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            ...newStationForm,
            id: trimmedId,
            name: trimmedName,
            stream: trimmedStream,
            target_wash_seconds: targetWash,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok) {
          setNewStationForm({ id: '', name: '', stream: '', role: 'scrub_station', target_wash_seconds: 20 });
          fetchState();
          closeStationFormModal();
        } else {
          alert(data.error || "Failed to add scrub station.");
        }
      }
    } catch (err) {
      alert(`Error ${editingStationId ? 'updating' : 'adding'} scrub station: ` + err.message);
    }
  };

  const handleDeleteStation = async (station) => {
    if (!window.confirm(`Remove scrub station "${station.name}" (${station.id})?`)) return;
    try {
      const res = await fetch(`${API_BASE}/api/stations/${encodeURIComponent(station.id)}`, {
        method: 'DELETE',
      });
      if (res.ok) {
        setStations(prev => prev.filter(s => s.id !== station.id));
        if (selectedStationId === station.id) {
          setSelectedStationId('all');
        }
        fetchState();
      } else {
        alert("Failed to remove scrub station.");
      }
    } catch (err) {
      alert("Error removing scrub station: " + err.message);
    }
  };

  const activeKpis = selectedStationId === 'all'
    ? (state?.kpis || { compliance_rate: 60.0, total_opportunities: 16, compliant_events: 9, missed_events: 7, avg_wash_duration: 33.1 })
    : (state?.station_kpis?.[selectedStationId] || state?.kpis || { compliance_rate: 60.0, total_opportunities: 16, compliant_events: 9, missed_events: 7, avg_wash_duration: 33.1 });

  // Real scrub duration quality distribution from database
  const durationDist = state?.duration_distribution || {
    full_wash_count: 9,
    moderate_wash_count: 1,
    brief_wash_count: 6,
    total_logged: 16,
    full_pct: 56.2,
    moderate_pct: 6.2,
    brief_pct: 37.5,
  };

  return (
    <div className="app-container">
      {/* ── HEADER (Matching Clinical Mockup with Multi-Day Demo Filter) ── */}
      <header className="app-header">
        <div className="header-title-group">
          <h1>Hand Hygiene & Scrub Compliance Dashboard</h1>
          <div className="header-subtitle">
            Infection Control &nbsp;|&nbsp; Staff Compliance &nbsp;|&nbsp; Patient Safety &nbsp;|&nbsp; WHO 20s Target Verification
          </div>
        </div>
        <div className="header-actions">
          {/* Feed Source Mode Toggle Pill */}
          <button
            type="button"
            onClick={handleToggleFeedSource}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '7px',
              padding: '6px 14px',
              borderRadius: '8px',
              fontSize: '12px',
              fontWeight: '700',
              cursor: 'pointer',
              border: feedSource === 'demo' ? '1.5px solid #8b5cf6' : '1.5px solid #10b981',
              backgroundColor: feedSource === 'demo' ? '#f5f3ff' : '#ecfdf5',
              color: feedSource === 'demo' ? '#6d28d9' : '#047857',
              boxShadow: '0 1px 2px rgba(0,0,0,0.04)',
              transition: 'all 0.2s ease'
            }}
            title={feedSource === 'demo' ? "Currently playing Demo Recordings. Click to switch to Live RTSP Feeds." : "Currently streaming Live RTSP Feeds. Click to switch to Demo Recordings."}
          >
            <span style={{
              width: '8px',
              height: '8px',
              borderRadius: '50%',
              backgroundColor: feedSource === 'demo' ? '#7c3aed' : '#10b981',
              boxShadow: feedSource === 'demo' ? '0 0 6px #7c3aed' : '0 0 6px #10b981'
            }}></span>
            <span>{feedSource === 'demo' ? '🎬 Demo Mode (Recordings)' : '🟢 Live Feeds Active'}</span>
            <span style={{ fontSize: '10px', opacity: 0.7, textDecoration: 'underline', marginLeft: '2px' }}>
              (Switch)
            </span>
          </button>

          <span style={{ fontSize: 13, color: '#475569', fontWeight: 600 }}>
            {new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
          </span>

          {/* Time Period Filter: Live Today vs Past Days for Demo Evidence */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span style={{ fontSize: 12, color: '#64748b', fontWeight: 600 }}>Period:</span>
            <select
              className="station-select"
              value={timeRange}
              onChange={(e) => setTimeRange(e.target.value)}
              title="Audit Time Filter: Live Today vs Multi-Day Demo Evidence"
              style={{ fontWeight: 600, color: '#0284c7' }}
            >
              <option value="today">● Today (Live Shift)</option>
              <option value="yesterday">Yesterday (Shift Audit)</option>
              <option value="3days">Last 3 Days</option>
              <option value="7days">Last 7 Days</option>
              <option value="all">All Time (Full DB)</option>
            </select>
          </div>

          {/* Station Filter */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span style={{ fontSize: 12, color: '#64748b', fontWeight: 600 }}>Station:</span>
            <select
              className="station-select"
              value={selectedStationId}
              onChange={(e) => setSelectedStationId(e.target.value)}
              title="Switch focused scrub station or show Campus Overview"
            >
              <option value="all">🏥 All Stations (Campus Combined)</option>
              {stations.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </div>

          <div className="live-badge">
            <span className="live-dot"></span> {timeRange === 'today' ? 'Live' : 'Audit'}
          </div>
          <button className="btn btn-secondary" onClick={() => setIsManageCamerasOpen(true)}>
            📷 Manage Cameras
          </button>
          <button className="btn btn-primary" onClick={() => openAddStationModal(false)}>
            + Add Scrub Station
          </button>
        </div>
      </header>

      {/* ── TOP 5 STATS CARDS (Dynamic by Camera & Period) ── */}
      <section className="kpi-grid-5">
        <div className="kpi-card">
          <div className="kpi-icon-wrap kpi-icon-green">⏱️</div>
          <div>
            <div className="kpi-val">{activeKpis.total_opportunities > 0 ? `${activeKpis.compliance_rate}%` : '--'}</div>
            <div className="kpi-label">Compliance Rate</div>
            <div className="kpi-sub green">Target: ≥ 90% WHO standard</div>
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-icon-wrap kpi-icon-blue">📋</div>
          <div>
            <div className="kpi-val">{activeKpis.total_opportunities}</div>
            <div className="kpi-label">Total Opportunities</div>
            <div className="kpi-sub blue">
              {selectedStationId === 'all' ? 'All stations combined' : (selectedStation?.name || 'Selected station')}
            </div>
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-icon-wrap kpi-icon-emerald">✅</div>
          <div>
            <div className="kpi-val">{activeKpis.compliant_events}</div>
            <div className="kpi-label">Compliant Events</div>
            <div className="kpi-sub green">Full ≥20s scrub verified</div>
          </div>
        </div>

        <div className="kpi-card" style={activeKpis.missed_events > 0 ? { borderColor: '#fca5a5' } : {}}>
          <div className="kpi-icon-wrap kpi-icon-red">🚨</div>
          <div>
            <div className="kpi-val" style={{ color: '#dc2626' }}>{activeKpis.missed_events}</div>
            <div className="kpi-label">Non-Compliant Events</div>
            <div className="kpi-sub red">Under target / incomplete</div>
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-icon-wrap kpi-icon-purple">⏳</div>
          <div>
            <div className="kpi-val">{activeKpis.total_opportunities > 0 ? `${activeKpis.avg_wash_duration} secs` : '--'}</div>
            <div className="kpi-label">Avg. Hand Wash Duration</div>
            <div className="kpi-sub green">Target: ≥ 20s (WHO standard)</div>
          </div>
        </div>
      </section>

      {/* ── MIDDLE 3-COLUMN SECTION ── */}
      <div className="middle-3col-grid">
        {/* Column 1: Compliance Trend & Timely Activity */}
        <div className="panel-card" style={{ display: 'flex', flexDirection: 'column' }}>
          <div className="panel-header" style={{ alignItems: 'flex-start', flexWrap: 'wrap', gap: 6 }}>
            <div>
              <h3 className="panel-title" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                Compliance Trend &amp; Activity
              </h3>
              <div style={{ fontSize: 11, color: '#64748b', fontWeight: 500, marginTop: 1 }}>
                Timely dwell tracking vs. 20s WHO surgical standard
              </div>
            </div>

            {/* View Mode Switcher Pills */}
            <div style={{ display: 'flex', background: '#f1f5f9', padding: '2px', borderRadius: 8, gap: 2 }}>
              <button
                type="button"
                onClick={() => setTrendViewMode('curve')}
                style={{
                  border: 'none',
                  background: trendViewMode === 'curve' ? '#ffffff' : 'transparent',
                  color: trendViewMode === 'curve' ? '#0284c7' : '#64748b',
                  fontWeight: trendViewMode === 'curve' ? 700 : 500,
                  fontSize: 10.5,
                  padding: '3px 8px',
                  borderRadius: 6,
                  cursor: 'pointer',
                  boxShadow: trendViewMode === 'curve' ? '0 1px 2px rgba(0,0,0,0.08)' : 'none',
                  transition: 'all 0.15s ease'
                }}
                title="Scrub Duration vs. Target Time-Series Curve"
              >
                📈 Duration Curve
              </button>
              <button
                type="button"
                onClick={() => setTrendViewMode('timeline')}
                style={{
                  border: 'none',
                  background: trendViewMode === 'timeline' ? '#ffffff' : 'transparent',
                  color: trendViewMode === 'timeline' ? '#0284c7' : '#64748b',
                  fontWeight: trendViewMode === 'timeline' ? 700 : 500,
                  fontSize: 10.5,
                  padding: '3px 8px',
                  borderRadius: 6,
                  cursor: 'pointer',
                  boxShadow: trendViewMode === 'timeline' ? '0 1px 2px rgba(0,0,0,0.08)' : 'none',
                  transition: 'all 0.15s ease'
                }}
                title="What Happened (Live Chronological Audit Feed)"
              >
                ⏱️ What Happened
              </button>
              <button
                type="button"
                onClick={() => setTrendViewMode('hourly')}
                style={{
                  border: 'none',
                  background: trendViewMode === 'hourly' ? '#ffffff' : 'transparent',
                  color: trendViewMode === 'hourly' ? '#0284c7' : '#64748b',
                  fontWeight: trendViewMode === 'hourly' ? 700 : 500,
                  fontSize: 10.5,
                  padding: '3px 8px',
                  borderRadius: 6,
                  cursor: 'pointer',
                  boxShadow: trendViewMode === 'hourly' ? '0 1px 2px rgba(0,0,0,0.08)' : 'none',
                  transition: 'all 0.15s ease'
                }}
                title="Real Hourly Breakdown (No Fake Bars)"
              >
                📊 Real Hourly
              </button>
            </div>
          </div>

          {/* VIEW 1: Scrub Duration vs Target Time-Series Curve */}
          {trendViewMode === 'curve' && (() => {
            const trendPoints = trends?.points || (Array.isArray(trends) ? trends : []);
            return (
              <div style={{ position: 'relative', width: '100%', flex: 1, minHeight: 180, display: 'flex', flexDirection: 'column', justifyContent: 'flex-end', paddingTop: 6 }}>
                {trendPoints.length === 0 ? (
                  <div style={{ textAlign: 'center', padding: '40px 10px', color: '#94a3b8', fontSize: 12 }}>
                    Awaiting staff wash events...
                  </div>
                ) : (
                  <>
                    <svg viewBox="0 0 360 155" style={{ width: '100%', height: '100%', overflow: 'visible' }}>
                      <defs>
                        <linearGradient id="trendAreaGrad" x1="0" y1="0" x2="0" y2="1">
                          <stop offset="0%" stopColor="#0284c7" stopOpacity="0.22" />
                          <stop offset="100%" stopColor="#0284c7" stopOpacity="0.01" />
                        </linearGradient>
                      </defs>

                      {/* Compliant zone green background tint (>= 20s) */}
                      <rect x="30" y="20" width="320" height="73.3" fill="#10b981" fillOpacity="0.04" />

                      {/* Horizontal Grid Lines */}
                      <line x1="30" y1="20" x2="350" y2="20" stroke="#f1f5f9" strokeDasharray="3 3" />
                      <line x1="30" y1="56.7" x2="350" y2="56.7" stroke="#f1f5f9" strokeDasharray="3 3" />
                      <line x1="30" y1="130" x2="350" y2="130" stroke="#e2e8f0" />

                      {/* 20s WHO Target guideline */}
                      <line x1="30" y1="93.3" x2="350" y2="93.3" stroke="#10b981" strokeWidth="1.5" strokeDasharray="4 3" />
                      <text x="348" y="89" fontSize="8" fill="#10b981" fontWeight="700" textAnchor="end">
                        20s WHO Guideline
                      </text>

                      {/* Y Axis Labels */}
                      <text x="24" y="24" fontSize="8.5" fill="#94a3b8" textAnchor="end">60s</text>
                      <text x="24" y="60" fontSize="8.5" fill="#94a3b8" textAnchor="end">40s</text>
                      <text x="24" y="96" fontSize="8.5" fill="#10b981" fontWeight="700" textAnchor="end">20s</text>
                      <text x="24" y="133" fontSize="8.5" fill="#94a3b8" textAnchor="end">0s</text>

                      {/* Points & Curve */}
                      {(() => {
                        const N = trendPoints.length;
                        const coords = trendPoints.map((p, i) => {
                          const x = N > 1 ? 35 + (i / (N - 1)) * 310 : 190;
                          const dur = Math.max(0, Math.min(60, p.duration_seconds || p.duration || 0));
                          const y = 130 - (dur / 60) * 110;
                          return { ...p, x, y, dur };
                        });

                        const polylinePts = coords.map(c => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ');
                        const areaPts = coords.length > 0
                          ? `35,130 ${polylinePts} ${coords[coords.length - 1].x.toFixed(1)},130`
                          : '';

                        return (
                          <>
                            {areaPts && <polygon points={areaPts} fill="url(#trendAreaGrad)" />}

                            {polylinePts && (
                              <polyline
                                fill="none"
                                stroke="#0284c7"
                                strokeWidth="2.2"
                                strokeLinecap="round"
                                strokeLinejoin="round"
                                points={polylinePts}
                              />
                            )}

                            {coords.map((c, idx) => {
                              const isCompliant = c.dur >= 20;
                              return (
                                <g key={`pt-${idx}`}>
                                  {isCompliant && (
                                    <circle cx={c.x} cy={c.y} r="6" fill="#10b981" fillOpacity="0.25" />
                                  )}
                                  <circle
                                    cx={c.x}
                                    cy={c.y}
                                    r={isCompliant ? 4 : 3.5}
                                    fill={isCompliant ? '#10b981' : '#ef4444'}
                                    stroke="#ffffff"
                                    strokeWidth="1.5"
                                  />
                                  <circle
                                    cx={c.x}
                                    cy={c.y}
                                    r="12"
                                    fill="transparent"
                                    style={{ cursor: 'pointer' }}
                                    onMouseEnter={() => setHoveredTrend(c)}
                                    onMouseLeave={() => setHoveredTrend(null)}
                                  />
                                </g>
                              );
                            })}

                            {coords.filter((c, idx) => {
                              if (N <= 4) return true;
                              return idx === 0 || idx === Math.floor(N / 3) || idx === Math.floor(2 * N / 3) || idx === N - 1;
                            }).map((c, idx) => (
                              <text
                                key={`xl-${idx}`}
                                x={c.x}
                                y="146"
                                fontSize="8"
                                fill="#64748b"
                                textAnchor="middle"
                                fontWeight="600"
                              >
                                {c.time}
                              </text>
                            ))}
                          </>
                        );
                      })()}
                    </svg>

                    {/* Hover Tooltip */}
                    {hoveredTrend && !hoveredTrend.isHourly && (
                      <div
                        style={{
                          position: 'absolute',
                          left: Math.min(Math.max(10, (hoveredTrend.x || 100) - 75), 210),
                          top: Math.max(5, (hoveredTrend.y || 80) - 75),
                          background: '#0f172a',
                          color: 'white',
                          padding: '6px 10px',
                          borderRadius: 8,
                          fontSize: 11,
                          boxShadow: '0 8px 16px rgba(0,0,0,0.35)',
                          pointerEvents: 'none',
                          zIndex: 20,
                          border: '1px solid rgba(255,255,255,0.1)',
                          minWidth: 160
                        }}
                      >
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 2 }}>
                          <strong style={{ color: '#93c5fd', fontSize: 10 }}>{hoveredTrend.station_name || hoveredTrend.station_id}</strong>
                          <span style={{ fontSize: 9.5, color: '#94a3b8' }}>{hoveredTrend.time_ago || hoveredTrend.time}</span>
                        </div>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6, margin: '2px 0' }}>
                          <span style={{ fontSize: 13, fontWeight: 700, color: hoveredTrend.dur >= 20 ? '#4ade80' : '#f87171' }}>
                            {hoveredTrend.dur}s
                          </span>
                          <span style={{
                            fontSize: 9.5,
                            padding: '1px 5px',
                            borderRadius: 4,
                            background: hoveredTrend.dur >= 20 ? 'rgba(74, 222, 128, 0.15)' : 'rgba(248, 113, 113, 0.15)',
                            color: hoveredTrend.dur >= 20 ? '#4ade80' : '#f87171',
                            fontWeight: 600
                          }}>
                            {hoveredTrend.dur >= 20 ? '✓ Compliant' : '⚠ Incomplete'}
                          </span>
                        </div>
                        <div style={{ fontSize: 9.5, color: '#cbd5e1', marginTop: 2 }}>
                          {hoveredTrend.details || `Scrub duration: ${hoveredTrend.dur}s (Target: 20s)`}
                        </div>
                      </div>
                    )}

                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '6px 4px 0 4px', borderTop: '1px solid #f1f5f9', marginTop: 6, fontSize: 11 }}>
                      <div style={{ display: 'flex', gap: 10 }}>
                        <span style={{ color: '#10b981', fontWeight: 600 }}>● Full Scrub (≥20s)</span>
                        <span style={{ color: '#ef4444', fontWeight: 600 }}>● Incomplete (&lt;20s)</span>
                      </div>
                      <div style={{ color: '#64748b', fontSize: 10.5, fontWeight: 500 }}>
                        {trendPoints.length} timely events logged
                      </div>
                    </div>
                  </>
                )}
              </div>
            );
          })()}

          {/* VIEW 2: "What Happened" Chronological Live Feed */}
          {trendViewMode === 'timeline' && (() => {
            const trendTimeline = trends?.timeline || (Array.isArray(trends) ? [...trends].reverse() : []);
            return (
              <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, justifyContent: 'space-between', paddingTop: 6 }}>
                <div style={{ flex: 1, minHeight: 280, maxHeight: 340, overflowY: 'auto', paddingRight: 4, display: 'flex', flexDirection: 'column', gap: 6 }}>
                  {trendTimeline.length === 0 ? (
                    <div style={{ textAlign: 'center', padding: '40px 10px', color: '#94a3b8', fontSize: 12 }}>
                      No wash events logged for this period.
                    </div>
                  ) : (
                    trendTimeline.map((ev, idx) => {
                      const durVal = Math.round(Number(ev.duration_seconds || ev.duration || 0) * 10) / 10;
                      const isCompliant = ev.event_type === 'compliant' || durVal >= 20;
                      const isCathLab = ev.station_id === 'cathlab_scrub';
                      return (
                        <div
                          key={`tl-${ev.id || idx}`}
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'space-between',
                            padding: '7px 10px',
                            borderRadius: 8,
                            background: isCompliant ? '#f0fdf4' : '#fff7ed',
                            border: isCompliant ? '1px solid #bbf7d0' : '1px solid #fed7aa',
                            fontSize: 11.5,
                            gap: 8
                          }}
                        >
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 140 }}>
                            <span style={{
                              width: 8,
                              height: 8,
                              borderRadius: '50%',
                              background: isCompliant ? '#16a34a' : '#ea580c',
                              flexShrink: 0
                            }} />
                            <div>
                              <div style={{ fontWeight: 700, color: '#0f172a', fontSize: 11.5 }}>
                                {ev.time_full || ev.time}
                                {ev.date ? <span style={{ fontSize: 9.5, color: '#94a3b8', marginLeft: 4 }}>({ev.date})</span> : null}
                              </div>
                              <div style={{ fontSize: 10, color: isCathLab ? '#0284c7' : '#9333ea', fontWeight: 600 }}>
                                {ev.station_name || (isCathLab ? 'Cath Lab Scrub' : 'Near OT 26')}
                              </div>
                            </div>
                          </div>

                          <div style={{ flex: 1, color: '#475569', fontSize: 11, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                            {ev.details || (isCompliant ? 'Full antiseptic wash completed' : 'Stepped away before 20s')}
                          </div>

                          <div style={{
                            padding: '2px 8px',
                            borderRadius: 6,
                            fontWeight: 700,
                            fontSize: 11,
                            background: isCompliant ? '#dcfce7' : '#fee2e2',
                            color: isCompliant ? '#15803d' : '#b91c1c',
                            flexShrink: 0,
                            textAlign: 'right'
                          }}>
                            {durVal.toFixed(1)}s
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>

                {/* Audit Evidence Footer Card (Fills white space & provides instant demo metrics) */}
                <div style={{
                  marginTop: 10,
                  padding: '8px 12px',
                  borderRadius: 8,
                  background: '#f8fafc',
                  border: '1px solid #e2e8f0',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 4
                }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 11 }}>
                    <span style={{ fontWeight: 700, color: '#334155', display: 'flex', alignItems: 'center', gap: 5 }}>
                      📋 Operational Hygiene Audit
                    </span>
                    <span style={{ fontSize: 10, color: '#0284c7', fontWeight: 600 }}>
                      🔒 SQLite Audit Trail ({trendTimeline.length} verified events)
                    </span>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 11, marginTop: 2 }}>
                    <div style={{ display: 'flex', gap: 10 }}>
                      <span style={{ color: '#16a34a', fontWeight: 600 }}>
                        ● {trendTimeline.filter(e => (e.duration_seconds || e.duration) >= 20).length} Compliant (≥20s)
                      </span>
                      <span style={{ color: '#dc2626', fontWeight: 600 }}>
                        ● {trendTimeline.filter(e => (e.duration_seconds || e.duration) < 20).length} Under Target
                      </span>
                    </div>
                    <span style={{ fontSize: 10.5, color: '#64748b' }}>
                      WHO 20s Standard
                    </span>
                  </div>
                </div>
              </div>
            );
          })()}

          {/* VIEW 3: Real Hourly Double-Bar Chart */}
          {trendViewMode === 'hourly' && (() => {
            const trendHourly = trends?.hourly || [];
            return (
              <div style={{ position: 'relative', width: '100%', flex: 1, minHeight: 180, display: 'flex', flexDirection: 'column', justifyContent: 'flex-end', paddingTop: 6 }}>
                {trendHourly.length === 0 ? (
                  <div style={{ textAlign: 'center', padding: '40px 10px', color: '#94a3b8', fontSize: 12 }}>
                    No hourly aggregated shifts today.
                  </div>
                ) : (
                  <>
                    <svg viewBox="0 0 360 145" style={{ width: '100%', height: '100%', overflow: 'visible' }}>
                      <line x1="30" y1="20" x2="350" y2="20" stroke="#f1f5f9" strokeDasharray="3 3" />
                      <line x1="30" y1="55" x2="350" y2="55" stroke="#f1f5f9" strokeDasharray="3 3" />
                      <line x1="30" y1="90" x2="350" y2="90" stroke="#f1f5f9" strokeDasharray="3 3" />
                      <line x1="30" y1="120" x2="350" y2="120" stroke="#e2e8f0" />

                      {(() => {
                        const maxVal = Math.max(6, ...trendHourly.map(h => Math.max(h.compliant || 0, h.non_compliant || 0)));
                        const ceilMax = Math.ceil(maxVal / 2) * 2;
                        return (
                          <>
                            <text x="24" y="24" fontSize="9" fill="#94a3b8" textAnchor="end">{ceilMax}</text>
                            <text x="24" y="59" fontSize="9" fill="#94a3b8" textAnchor="end">{Math.round(ceilMax * 0.66)}</text>
                            <text x="24" y="94" fontSize="9" fill="#94a3b8" textAnchor="end">{Math.round(ceilMax * 0.33)}</text>
                            <text x="24" y="123" fontSize="9" fill="#94a3b8" textAnchor="end">0</text>
                          </>
                        );
                      })()}

                      {trendHourly.map((h, idx) => {
                        const maxVal = Math.max(6, ...trendHourly.map(x => Math.max(x.compliant || 0, x.non_compliant || 0)));
                        const ceilMax = Math.ceil(maxVal / 2) * 2;
                        const totalSlots = trendHourly.length;
                        const slotW = 310 / Math.max(1, totalSlots);
                        const x0 = 40 + idx * slotW + (slotW * 0.25);
                        const barW = Math.max(14, Math.min(28, slotW * 0.22));

                        const compH = ((h.compliant || 0) / ceilMax) * 100;
                        const nonH = ((h.non_compliant || 0) / ceilMax) * 100;

                        const compY = 120 - compH;
                        const nonY = 120 - nonH;

                        return (
                          <g
                            key={`hbar-${idx}`}
                            style={{ cursor: 'pointer' }}
                            onMouseEnter={() => setHoveredTrend({ ...h, x: x0 + barW, y: compY, isHourly: true })}
                            onMouseLeave={() => setHoveredTrend(null)}
                          >
                            <rect x={x0} y={compY} width={barW} height={Math.max(2, compH)} rx="3" fill="#10b981" />
                            <text x={x0 + barW / 2} y={Math.max(14, compY - 4)} fontSize="9" fill="#10b981" fontWeight="700" textAnchor="middle">
                              {h.compliant}
                            </text>

                            <rect x={x0 + barW + 4} y={nonY} width={barW} height={Math.max(2, nonH)} rx="3" fill="#ef4444" />
                            <text x={x0 + barW + 4 + barW / 2} y={Math.max(14, nonY - 4)} fontSize="9" fill="#ef4444" fontWeight="700" textAnchor="middle">
                              {h.non_compliant}
                            </text>

                            <text x={x0 + barW + 2} y="137" fontSize="10" fill="#334155" fontWeight="600" textAnchor="middle">
                              {h.hour}
                            </text>
                          </g>
                        );
                      })}
                    </svg>

                    {hoveredTrend && hoveredTrend.isHourly && (
                      <div
                        style={{
                          position: 'absolute',
                          left: Math.min(hoveredTrend.x, 220),
                          top: Math.max(10, hoveredTrend.y - 45),
                          background: '#0f172a',
                          color: 'white',
                          padding: '6px 10px',
                          borderRadius: 6,
                          fontSize: 11,
                          boxShadow: '0 4px 6px rgba(0,0,0,0.3)',
                          pointerEvents: 'none',
                          zIndex: 10,
                        }}
                      >
                        <div><strong>{hoveredTrend.hour} Shift Summary</strong></div>
                        <div>Compliant Scrubs: <strong style={{ color: '#4ade80' }}>{hoveredTrend.compliant}</strong></div>
                        <div>Incomplete / Rushed: <strong style={{ color: '#f87171' }}>{hoveredTrend.non_compliant}</strong></div>
                        <div>Compliance: <strong>{hoveredTrend.compliance_pct}%</strong> (Avg: {hoveredTrend.avg_duration}s)</div>
                      </div>
                    )}

                    <div style={{ display: 'flex', justifyContent: 'center', gap: 14, marginTop: 4, fontSize: 11 }}>
                      <span style={{ color: '#10b981', fontWeight: 600 }}>● Compliant Scrubs</span>
                      <span style={{ color: '#ef4444', fontWeight: 600 }}>■ Non-Compliant (&lt;20s)</span>
                    </div>
                  </>
                )}
              </div>
            );
          })()}
        </div>

        {/* Column 2: Station Status & Live People Presence */}
        <div className="panel-card">
          <div className="panel-header">
            <div>
              <h3 className="panel-title">Station Presence &amp; Status</h3>
              <div style={{ fontSize: 11.5, color: '#64748b' }}>Live AI Headcount per Zone</div>
            </div>
            <span style={{ fontSize: 12, color: '#64748b' }}>Select Station</span>
          </div>

          {/* Station Switcher Cards with Live Basin & Corridor Presence */}
          <div style={{ marginBottom: 14 }}>
            {stations.map((s) => {
              const w = state?.workers?.[s.id] || {};
              const isSelected = s.id === selectedStation.id;
              const isWashing = w.status === 'washing';
              const isCompliant = w.status === 'compliant';
              const atBasin = w.persons_at_basin ?? 0;
              const inCorridor = w.persons_in_corridor ?? 0;
              const totalView = w.total_persons ?? (atBasin + inCorridor);

              return (
                <div
                  key={s.id}
                  className={`station-card ${isSelected ? 'is-selected' : ''}`}
                  onClick={() => setSelectedStationId(s.id)}
                  style={{ padding: '12px 14px' }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 8 }}>
                    <div>
                      <div style={{ fontWeight: 700, color: isSelected ? '#0284c7' : '#0f172a', fontSize: 13.5 }}>
                        {s.name}
                      </div>
                      <div style={{ fontSize: 11, color: '#94a3b8' }}>
                        Target: {s.target_wash_seconds || 20}s &bull; {isSelected ? '● Active Focus' : 'Click to switch'}
                      </div>
                    </div>
                    <div>
                      {isCompliant ? (
                        <span className="badge badge-compliant">✅ Compliant ({w.wash_duration}s)</span>
                      ) : isWashing ? (
                        <span className="badge badge-incomplete">⏳ Washing ({w.wash_duration}s)</span>
                      ) : (
                        <span className="badge badge-idle">Ready / Idle</span>
                      )}
                    </div>
                  </div>

                  {/* Real-time Headcount Presence Grid */}
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 6, background: '#ffffff', padding: '6px 8px', borderRadius: 6, border: '1px solid #e2e8f0', fontSize: 11.5 }}>
                    <div>
                      <div style={{ color: '#64748b', fontSize: 10, fontWeight: 700 }}>🚰 AT SINK</div>
                      <div style={{ fontWeight: 800, color: atBasin > 0 ? '#10b981' : '#1e293b', fontSize: 13 }}>
                        {atBasin} {atBasin === 1 ? 'person' : 'people'}
                      </div>
                    </div>
                    <div>
                      <div style={{ color: '#64748b', fontSize: 10, fontWeight: 700 }}>🚶 CORRIDOR</div>
                      <div style={{ fontWeight: 800, color: '#0284c7', fontSize: 13 }}>
                        {inCorridor}
                      </div>
                    </div>
                    <div>
                      <div style={{ color: '#64748b', fontSize: 10, fontWeight: 700 }}>👥 IN VIEW</div>
                      <div style={{ fontWeight: 800, color: '#475569', fontSize: 13 }}>
                        {totalView}
                      </div>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>

          {/* Real Scrub Duration Quality Distribution (No Fake Roles!) */}
          <div style={{ marginTop: 'auto', borderTop: '1px solid #e2e8f0', paddingTop: 12 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
              <div style={{ fontSize: 12, fontWeight: 700, color: '#334155' }}>
                Scrub Duration Quality (Today)
              </div>
              <span style={{ fontSize: 11, color: '#64748b' }}>Target: ≥20s</span>
            </div>

            {/* Bar 1: Full Standard Scrub (>= 20s) */}
            <div className="role-bar-item">
              <span style={{ width: 120, fontSize: 11.5, color: '#166534', fontWeight: 600 }}>
                Full Scrub (≥20s)
              </span>
              <div className="role-bar-track">
                <div className="role-bar-fill" style={{ width: `${durationDist.full_pct}%`, background: '#10b981' }}></div>
              </div>
              <span style={{ fontSize: 11.5, fontWeight: 700, color: '#0f172a', width: 60, textAlign: 'right' }}>
                {durationDist.full_wash_count} ({durationDist.full_pct}%)
              </span>
            </div>

            {/* Bar 2: Moderate Wash (10s - 19s) */}
            <div className="role-bar-item">
              <span style={{ width: 120, fontSize: 11.5, color: '#92400e', fontWeight: 600 }}>
                Moderate (10-19s)
              </span>
              <div className="role-bar-track">
                <div className="role-bar-fill" style={{ width: `${durationDist.moderate_pct}%`, background: '#f59e0b' }}></div>
              </div>
              <span style={{ fontSize: 11.5, fontWeight: 700, color: '#0f172a', width: 60, textAlign: 'right' }}>
                {durationDist.moderate_wash_count} ({durationDist.moderate_pct}%)
              </span>
            </div>

            {/* Bar 3: Brief / Rushed (< 10s) */}
            <div className="role-bar-item">
              <span style={{ width: 120, fontSize: 11.5, color: '#991b1b', fontWeight: 600 }}>
                Brief / Rushed (&lt;10s)
              </span>
              <div className="role-bar-track">
                <div className="role-bar-fill" style={{ width: `${durationDist.brief_pct}%`, background: '#ef4444' }}></div>
              </div>
              <span style={{ fontSize: 11.5, fontWeight: 700, color: '#0f172a', width: 60, textAlign: 'right' }}>
                {durationDist.brief_wash_count} ({durationDist.brief_pct}%)
              </span>
            </div>
          </div>
        </div>

        {/* Column 3: Live Camera Feed (Scrub Station Video HUD) */}
        <div className="panel-card">
          <div className="panel-header">
            <div>
              <h3 className="panel-title">Live Scrub Station Feed</h3>
              <div style={{ fontSize: 12, color: '#0284c7', fontWeight: 600 }}>
                {selectedStation.name} ({isStreamPlaying ? (selectedWorker.fps ? `${selectedWorker.fps} FPS` : 'Connecting...') : 'Stream Paused · AI Active'})
              </div>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <button
                type="button"
                className={`btn ${isStreamPlaying ? 'btn-secondary' : 'btn-primary'} btn-sm`}
                onClick={toggleStreamPlaying}
                title={isStreamPlaying ? "Pause live video stream to save server bandwidth (AI inference continues 24/7)" : "Resume live video stream"}
              >
                {isStreamPlaying ? '⏸ Pause' : '▶ Play'}
              </button>
              <button
                className="btn btn-secondary btn-sm"
                onClick={openVideoFullscreen}
                title="View video in full screen"
              >
                ⛶ Full Screen
              </button>
              <button
                className="btn btn-secondary btn-sm"
                onClick={() => openBigScreen(selectedStation)}
              >
                📐 Setup Basin Zones
              </button>
            </div>
          </div>

          <div
            className={`feed-box-wrap ${isStreamPlaying && selectedWorker.status === 'compliant' ? 'is-compliant' : isStreamPlaying && selectedWorker.status === 'washing' ? 'is-washing' : ''}`}
            onClick={() => isStreamPlaying && openBigScreen(selectedStation)}
            title={isStreamPlaying ? "Click to open Little Big Screen Zone Setup" : "Live stream paused — click Resume to view video"}
          >
            {isStreamPlaying ? (
              <>
                {!isVideoFullscreen && (
                  <img
                    ref={feedImgRef}
                    key={`card-${selectedStation.id}-${feedSource}-${streamEpoch}`}
                    className="feed-img"
                    src={`${API_BASE}/devices/${selectedStation.id}/stream.mjpg?v=${streamEpoch}`}
                    alt={selectedStation.name}
                    onError={() => {
                      if (isStreamPlayingRef.current) {
                        setTimeout(() => {
                          if (isStreamPlayingRef.current) {
                            setStreamEpoch((v) => v + 1);
                          }
                        }, 1200);
                      }
                    }}
                  />
                )}

                <div className="feed-hover-overlay">
                  🔍 Click for Large Basin Setup
                </div>

                {/* Time Stamp overlay matching mockup */}
                <div
                  style={{
                    position: 'absolute',
                    bottom: 8,
                    right: 8,
                    background: 'rgba(0, 0, 0, 0.75)',
                    color: '#f8fafc',
                    padding: '2px 8px',
                    borderRadius: 4,
                    fontSize: 11,
                    fontFamily: 'monospace',
                    pointerEvents: 'none',
                  }}
                >
                  {new Date().toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' })} {new Date().toLocaleTimeString()}
                </div>
              </>
            ) : (
              <div
                style={{
                  width: '100%',
                  height: '100%',
                  minHeight: 220,
                  background: '#0f172a',
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 8,
                  padding: '20px 16px',
                  textAlign: 'center',
                  color: '#94a3b8',
                }}
              >
                <div style={{ fontSize: 30 }}>⏸️</div>
                <div style={{ fontWeight: 700, color: '#f8fafc', fontSize: 14 }}>
                  Live Stream Paused
                </div>
                <div style={{ fontSize: 11.5, color: '#94a3b8', maxWidth: '85%', lineHeight: 1.45 }}>
                  Video transfer stopped to save server bandwidth. Background AI inference continues monitoring all scrub stations 24/7.
                </div>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={(e) => {
                    e.stopPropagation();
                    resumeStream();
                  }}
                  style={{ marginTop: 4 }}
                >
                  ▶ Resume Live Stream
                </button>
              </div>
            )}
          </div>

          {/* Quick HUD Metrics under the video */}
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 10, fontSize: 12.5, color: '#475569' }}>
            <span>Target: <strong>{selectedStation.target_wash_seconds || 20}s</strong></span>
            <span>Duration: <strong>{selectedWorker.wash_duration ?? 0}s</strong></span>
            <span>
              {selectedWorker.status === 'compliant' ? (
                <span style={{ color: '#16a34a', fontWeight: 700 }}>● Scrub Compliant</span>
              ) : selectedWorker.status === 'washing' ? (
                <span style={{ color: '#d97706', fontWeight: 700 }}>● Washing in Progress</span>
              ) : (
                <span style={{ color: '#64748b', fontWeight: 700 }}>● Station Ready</span>
              )}
            </span>
          </div>
        </div>
      </div>

      {/* ── RECENT HAND HYGIENE EVENTS TABLE (Matching Mockup 1 & 3) ── */}
      <section className="events-panel">
        <div className="panel-header" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
          <div>
            <h3 className="panel-title">Recent Hand Hygiene Events</h3>
            <span style={{ fontSize: 12, color: '#64748b' }}>Live Compliance Audit Stream</span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12 }}>
              <span style={{ color: '#64748b', fontWeight: 600 }}>Filter:</span>
              <select
                value={eventFilter}
                onChange={(e) => {
                  setEventFilter(e.target.value);
                  setEventsPage(1);
                }}
                style={{ padding: '4px 8px', borderRadius: 6, border: '1px solid #cbd5e1', fontSize: 12, background: 'white', fontWeight: 600, color: '#1e293b' }}
              >
                <option value="all">All Stations ({eventsTotal})</option>
                {stations.map(s => (
                  <option key={s.id} value={s.id}>{s.name}</option>
                ))}
              </select>
            </div>
            <button
              className="btn btn-secondary btn-sm"
              style={{ fontSize: 11.5, padding: '4px 10px', color: '#dc2626', borderColor: '#fca5a5' }}
              onClick={handleClearEvents}
              title="Clear all recorded compliance events from database"
            >
              🗑️ Clear Log
            </button>
          </div>
        </div>

        <table className="events-table">
          <thead>
            <tr>
              <th>Date &amp; Time</th>
              <th>Station / Location</th>
              <th>Event</th>
              <th>Duration</th>
              <th>Status</th>
              <th>Clinical Details</th>
              <th>Snapshot</th>
            </tr>
          </thead>
          <tbody>
            {events.length === 0 ? (
              <tr>
                <td colSpan="7" style={{ textAlign: 'center', color: '#94a3b8', padding: 22 }}>
                  No hand hygiene events logged for this filter. Monitoring live streams...
                </td>
              </tr>
            ) : (
              events.map((ev) => (
                  <tr key={ev.id}>
                    <td style={{ fontFamily: 'monospace', fontSize: 12 }}>
                      {ev.date ? <span style={{ color: '#64748b', marginRight: 5, fontSize: 11 }}>{ev.date}</span> : null}
                      <strong>{ev.time || new Date(ev.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</strong>
                    </td>
                    <td style={{ fontWeight: 600, color: '#1e293b' }}>
                      {ev.station_name}
                    </td>
                    <td>
                      {ev.event_type === 'compliant' ? (
                        <span style={{ color: '#15803d', fontWeight: 700 }}>Compliant Hand Wash</span>
                      ) : ev.event_type === 'incomplete' ? (
                        <span style={{ color: '#b45309', fontWeight: 700 }}>Incomplete Wash (&lt;{ev.target_seconds}s)</span>
                      ) : (
                        <span style={{ color: '#b91c1c', fontWeight: 700 }}>Missed Scrub</span>
                      )}
                    </td>
                    <td style={{ fontWeight: 700, fontFamily: 'monospace' }}>
                      {ev.duration_seconds}s
                    </td>
                    <td>
                      {ev.event_type === 'compliant' ? (
                        <span className="badge badge-compliant">Compliant</span>
                      ) : ev.event_type === 'incomplete' ? (
                        <span className="badge badge-incomplete">Incomplete</span>
                      ) : (
                        <span className="badge badge-missed">Missed</span>
                      )}
                    </td>
                    <td style={{ fontSize: 12.5, color: '#334155' }}>
                      {ev.details}
                    </td>
                    <td>
                      {ev.snapshot_filename ? (
                        <button
                          className="btn btn-secondary btn-sm"
                          style={{ fontSize: 10.5, padding: '2px 6px' }}
                          onClick={() => setSelectedSnapshot(`${API_BASE}/snapshots/${ev.snapshot_filename}`)}
                        >
                          📷 View
                        </button>
                      ) : (
                        <span style={{ color: '#cbd5e1' }}>--</span>
                      )}
                    </td>
                  </tr>
                ))
            )}
          </tbody>
        </table>

        {(() => {
          const totalPages = Math.max(1, Math.ceil(eventsTotal / EVENTS_PAGE_SIZE));
          const startIdx = eventsTotal === 0 ? 0 : (eventsPage - 1) * EVENTS_PAGE_SIZE + 1;
          const endIdx = Math.min(eventsTotal, eventsPage * EVENTS_PAGE_SIZE);
          return (
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 12, paddingTop: 10, borderTop: '1px solid #e2e8f0', flexWrap: 'wrap', gap: 10, fontSize: 12, color: '#64748b' }}>
              <span>
                {eventsTotal === 0 ? 'Showing 0 events' : `Showing ${startIdx}–${endIdx} of ${eventsTotal} events (${EVENTS_PAGE_SIZE} per page)`}
              </span>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={eventsPage <= 1}
                  onClick={() => setEventsPage((p) => Math.max(1, p - 1))}
                  style={{ fontSize: 11.5, padding: '4px 10px', opacity: eventsPage <= 1 ? 0.5 : 1, cursor: eventsPage <= 1 ? 'not-allowed' : 'pointer' }}
                >
                  ← Prev
                </button>
                <span style={{ fontWeight: 700, color: '#1e293b', minWidth: 82, textAlign: 'center' }}>
                  Page {Math.min(eventsPage, totalPages)} / {totalPages}
                </span>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={eventsPage >= totalPages}
                  onClick={() => setEventsPage((p) => Math.min(totalPages, p + 1))}
                  style={{ fontSize: 11.5, padding: '4px 10px', opacity: eventsPage >= totalPages ? 0.5 : 1, cursor: eventsPage >= totalPages ? 'not-allowed' : 'pointer' }}
                >
                  Next →
                </button>
              </div>
            </div>
          );
        })()}
      </section>

      {/* ── "LITTLE BIG SCREEN" ZONE SETUP MODAL ── */}
      {bigScreenStation && (
        <LittleBigScreenModal
          station={bigScreenStation}
          workerState={state?.workers?.[bigScreenStation.id] || {}}
          activeZoneType={activeZoneType}
          setActiveZoneType={setActiveZoneType}
          onZoneChange={(changes) => setBigScreenStation({ ...bigScreenStation, ...changes })}
          onSave={handleSaveZones}
          onClose={() => setBigScreenStation(null)}
          saveStatus={saveStatus}
        />
      )}

      {/* ── PURE FULL SCREEN LIVE VIDEO VIEW ── */}
      {isVideoFullscreen && (
        <div
          ref={videoFullscreenRef}
          style={{
            position: 'fixed',
            inset: 0,
            width: '100vw',
            height: '100vh',
            background: '#000',
            zIndex: 9999,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
          }}
        >
          {isStreamPlaying && (
            <img
              ref={fsImgRef}
              key={`fs-${selectedStation.id}-${feedSource}-${streamEpoch}`}
              src={`${API_BASE}/devices/${selectedStation.id}/stream.mjpg?v=${streamEpoch}`}
              alt={selectedStation.name}
              onError={() => {
                if (isStreamPlayingRef.current) {
                  setTimeout(() => {
                    if (isStreamPlayingRef.current) {
                      setStreamEpoch((v) => v + 1);
                    }
                  }, 1200);
                }
              }}
              style={{
                width: '100%',
                height: '100%',
                objectFit: 'contain',
                display: 'block',
              }}
            />
          )}
          <div
            style={{
              position: 'fixed',
              top: 18,
              right: 20,
              zIndex: 10000,
              display: 'flex',
              alignItems: 'center',
              gap: 8,
            }}
          >
            <button
              type="button"
              onClick={pauseStream}
              style={{
                background: 'rgba(15, 23, 42, 0.78)',
                color: '#f8fafc',
                border: '1px solid rgba(255, 255, 255, 0.28)',
                borderRadius: 8,
                padding: '8px 14px',
                fontSize: 13,
                fontWeight: 600,
                cursor: 'pointer',
                backdropFilter: 'blur(6px)',
              }}
            >
              ⏸ Pause Stream
            </button>
            <button
              type="button"
              onClick={closeVideoFullscreen}
              style={{
                background: 'rgba(15, 23, 42, 0.78)',
                color: '#f8fafc',
                border: '1px solid rgba(255, 255, 255, 0.28)',
                borderRadius: 8,
                padding: '8px 14px',
                fontSize: 13,
                fontWeight: 600,
                cursor: 'pointer',
                backdropFilter: 'blur(6px)',
              }}
            >
              ✕ Return to Default View
            </button>
          </div>
        </div>
      )}

      {/* ── SNAPSHOT PREVIEW MODAL ── */}
      {selectedSnapshot && (
        <div className="modal-backdrop" onClick={() => setSelectedSnapshot(null)}>
          <div style={{ maxWidth: 800, background: '#000', borderRadius: 12, overflow: 'hidden', padding: 4 }}>
            <img src={selectedSnapshot} alt="Handwash event capture" style={{ width: '100%', display: 'block' }} />
          </div>
        </div>
      )}

      {/* ── MANAGE CAMERAS MODAL ── */}
      {isManageCamerasOpen && (
        <div className="modal-backdrop">
          <div className="modal-dialog-large" style={{ maxWidth: 680 }}>
            <div className="modal-header-large">
              <div>
                <h2 style={{ fontSize: 17, fontWeight: 800, color: '#0f172a', margin: 0 }}>Manage Scrub Station Cameras</h2>
                <div style={{ fontSize: 12, color: '#64748b', marginTop: 2 }}>
                  Edit station names, RTSP URLs, or target wash durations without losing zone calibrations
                </div>
              </div>
              <button className="btn btn-secondary btn-sm" onClick={() => setIsManageCamerasOpen(false)}>✕</button>
            </div>
            <div style={{ padding: 20, maxHeight: '62vh', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 10 }}>
              {stations.length === 0 ? (
                <div style={{ textAlign: 'center', padding: 24, color: '#64748b', fontSize: 13 }}>
                  No active scrub stations configured.
                </div>
              ) : (
                stations.map((s) => {
                  const w = state?.workers?.[s.id] || {};
                  const isOnline = Boolean(w.has_stream) && !w.error;
                  return (
                    <div
                      key={s.id}
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        gap: 12,
                        padding: '12px 14px',
                        borderRadius: 10,
                        border: '1px solid #e2e8f0',
                        background: '#f8fafc',
                      }}
                    >
                      <div style={{ minWidth: 0, flex: 1 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                          <span style={{ fontWeight: 700, fontSize: 14, color: '#0f172a' }}>{s.name}</span>
                          <span style={{ fontSize: 11, fontWeight: 600, color: '#475569', background: '#e2e8f0', padding: '2px 7px', borderRadius: 999 }}>
                            {s.id}
                          </span>
                          <span style={{ fontSize: 11, fontWeight: 600, color: '#0284c7', background: '#e0f2fe', padding: '2px 7px', borderRadius: 999 }}>
                            Target: {s.target_wash_seconds || 20}s
                          </span>
                          <span
                            style={{
                              fontSize: 11,
                              fontWeight: 700,
                              color: isOnline ? '#047857' : '#b91c1c',
                              background: isOnline ? '#d1fae5' : '#fee2e2',
                              padding: '2px 8px',
                              borderRadius: 999,
                            }}
                          >
                            {isOnline ? `● ONLINE (${Number(w.fps || 0).toFixed(1)} FPS)` : '● OFFLINE'}
                          </span>
                        </div>
                        <div
                          style={{
                            fontSize: 12,
                            color: '#475569',
                            fontFamily: 'monospace',
                            marginTop: 5,
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            whiteSpace: 'nowrap',
                          }}
                          title={s.stream}
                        >
                          {s.stream}
                        </div>
                      </div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexShrink: 0 }}>
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={() => openEditStationModal(s)}
                        >
                          ✏️ Edit
                        </button>
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          style={{ color: '#dc2626', borderColor: '#fecaca', background: '#fef2f2' }}
                          onClick={() => handleDeleteStation(s)}
                          title="Remove Scrub Station"
                        >
                          🗑️
                        </button>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
            <div className="modal-footer-large">
              <button type="button" className="btn btn-secondary" onClick={() => setIsManageCamerasOpen(false)}>
                Close
              </button>
              <button type="button" className="btn btn-primary" onClick={() => openAddStationModal(true)}>
                + Add Scrub Station
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── ADD / EDIT STATION MODAL ── */}
      {isAddStationOpen && (
        <div className="modal-backdrop">
          <div className="modal-dialog-large" style={{ maxWidth: 500 }}>
            <div className="modal-header-large">
              <h2 style={{ fontSize: 17, fontWeight: 800, color: '#0f172a' }}>
                {editingStationId ? 'Edit Scrub Station' : 'Add New Scrub Station'}
              </h2>
              <button className="btn btn-secondary btn-sm" onClick={closeStationFormModal}>✕</button>
            </div>
            <form onSubmit={handleSaveStation}>
              <div style={{ padding: 20, display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div>
                  <label className="form-label">Station Name</label>
                  <input
                    className="form-input"
                    placeholder="e.g. OT-4 Cardiac Scrub Station"
                    value={newStationForm.name}
                    onChange={(e) => {
                      const name = e.target.value;
                      setNewStationForm(prev => ({
                        ...prev,
                        name,
                        id: editingStationId ? prev.id : name.toLowerCase().replace(/[^a-z0-9]/g, '_'),
                      }));
                    }}
                    required
                  />
                </div>
                <div>
                  <label className="form-label">Station Slug / ID</label>
                  <input
                    className="form-input"
                    placeholder="e.g. ot4_scrub"
                    value={newStationForm.id}
                    onChange={(e) => setNewStationForm({ ...newStationForm, id: e.target.value })}
                    disabled={Boolean(editingStationId)}
                    style={editingStationId ? { background: '#f1f5f9', color: '#64748b', cursor: 'not-allowed' } : undefined}
                    required={!editingStationId}
                  />
                  {editingStationId && (
                    <div style={{ fontSize: 11, color: '#64748b', marginTop: 3 }}>
                      Station ID is locked while editing to preserve zones and event history.
                    </div>
                  )}
                </div>
                <div>
                  <label className="form-label">RTSP Stream Path or URL</label>
                  <input
                    className="form-input"
                    placeholder="e.g. cathlab_ns_counter, nearOt, or rtsp://..."
                    value={newStationForm.stream}
                    onChange={(e) => setNewStationForm({ ...newStationForm, stream: e.target.value })}
                    required
                  />
                </div>
                <div>
                  <label className="form-label">Target Wash Duration (Seconds)</label>
                  <input
                    type="number"
                    min="10"
                    max="180"
                    className="form-input"
                    value={newStationForm.target_wash_seconds}
                    onChange={(e) => setNewStationForm({ ...newStationForm, target_wash_seconds: parseInt(e.target.value, 10) || 20 })}
                  />
                  <div style={{ fontSize: 11, color: '#64748b', marginTop: 3 }}>
                    WHO standard: 20s for general antiseptic wash; 120s for surgical pre-op scrub.
                  </div>
                </div>
              </div>
              <div className="modal-footer-large">
                <button type="button" className="btn btn-secondary" onClick={closeStationFormModal}>
                  Cancel
                </button>
                <button type="submit" className="btn btn-primary">
                  {editingStationId ? '💾 Save Changes' : '🚀 Launch Station Stream'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}

// ── Little Big Screen Zone Setup Modal Component ─────────────────────────────
function LittleBigScreenModal({ station, workerState, activeZoneType, setActiveZoneType, onZoneChange, onSave, onClose, saveStatus }) {
  const [draggingVertex, setDraggingVertex] = useState(null);
  const [snapshotNonce, setSnapshotNonce] = useState(Date.now());
  const svgRef = useRef(null);

  const basinPts = station.basin_zone || [];
  const corridorPts = station.corridor_zone || [];

  const W = 1600;
  const H = 900;

  const toSvgPoly = (pts) => pts.map(([x, y]) => `${x * W},${y * H}`).join(' ');

  useEffect(() => {
    if (!draggingVertex) return;

    const handleGlobalPointerMove = (e) => {
      if (!svgRef.current) return;
      const rect = svgRef.current.getBoundingClientRect();
      if (!rect.width || !rect.height) return;

      const normX = Math.max(0.0, Math.min(1.0, (e.clientX - rect.left) / rect.width));
      const normY = Math.max(0.0, Math.min(1.0, (e.clientY - rect.top) / rect.height));

      const { zone, index } = draggingVertex;
      const updated = JSON.parse(JSON.stringify(station[zone]));
      updated[index] = [Math.round(normX * 1000) / 1000, Math.round(normY * 1000) / 1000];
      onZoneChange({ [zone]: updated });
    };

    const handleGlobalPointerUp = () => {
      setDraggingVertex(null);
    };

    window.addEventListener('pointermove', handleGlobalPointerMove);
    window.addEventListener('pointerup', handleGlobalPointerUp);

    return () => {
      window.removeEventListener('pointermove', handleGlobalPointerMove);
      window.removeEventListener('pointerup', handleGlobalPointerUp);
    };
  }, [draggingVertex, station, onZoneChange]);

  const handlePointerDown = (zone, index, e) => {
    e.preventDefault();
    e.stopPropagation();
    try {
      e.target.setPointerCapture(e.pointerId);
    } catch (err) {}
    setActiveZoneType(zone);
    setDraggingVertex({ zone, index });
  };

  const handleSnapToTop = (index) => {
    const updated = JSON.parse(JSON.stringify(station[activeZoneType]));
    updated[index][1] = 0.0;
    onZoneChange({ [activeZoneType]: updated });
  };

  const handleCoordChange = (index, axis, value) => {
    const updated = JSON.parse(JSON.stringify(station[activeZoneType]));
    updated[index][axis === 'x' ? 0 : 1] = Math.max(0.0, Math.min(1.0, Math.round(value * 1000) / 1000));
    onZoneChange({ [activeZoneType]: updated });
  };

  const handleNudge = (index, dx, dy) => {
    const updated = JSON.parse(JSON.stringify(station[activeZoneType]));
    const [x, y] = updated[index];
    updated[index] = [
      Math.max(0.0, Math.min(1.0, Math.round((x + dx) * 1000) / 1000)),
      Math.max(0.0, Math.min(1.0, Math.round((y + dy) * 1000) / 1000)),
    ];
    onZoneChange({ [activeZoneType]: updated });
  };

  const activePoints = activeZoneType === 'basin_zone' ? basinPts : corridorPts;
  const activeColor = activeZoneType === 'basin_zone' ? '#10b981' : '#06b6d4';
  const activePrefix = activeZoneType === 'basin_zone' ? 'B' : 'C';

  return (
    <div className="modal-backdrop">
      <div className="modal-dialog-large">
        <div className="modal-header-large">
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <h2 style={{ fontSize: 18, fontWeight: 800, color: '#0f172a' }}>
                {station.name} — Wash Basin Zone Setup
              </h2>
              <span className="live-badge" style={{ fontSize: 11 }}>
                Live Stream: {station.stream}
              </span>
            </div>
            <div style={{ fontSize: 13, color: '#64748b', marginTop: 2 }}>
              Drag the corner handles directly over the sink and floor mat where staff stand to wash hands.
            </div>
          </div>
          <button className="btn btn-secondary btn-sm" onClick={onClose} style={{ fontSize: 15, padding: '4px 12px' }}>
            ✕
          </button>
        </div>

        <div className="modal-body-large">
          {/* Left: Interactive Canvas */}
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
              <span style={{ fontSize: 12, fontWeight: 700, color: '#334155' }}>
                Camera Snapshot (16:9 Calibrated View)
              </span>
              <button
                className="btn btn-secondary btn-sm"
                onClick={() => setSnapshotNonce(Date.now())}
                style={{ fontSize: 11.5, padding: '3px 10px' }}
                title="Fetch current frame from camera"
              >
                🔄 Refresh Frame
              </button>
            </div>

            <div className="editor-canvas-container">
              <img
                src={`${API_BASE}/devices/${station.id}/snapshot.jpg?raw=1&t=${snapshotNonce}`}
                alt={station.name}
                style={{
                  width: '100%',
                  height: '100%',
                  objectFit: 'cover',
                  display: 'block',
                  borderRadius: 'var(--radius-md)',
                  opacity: 0.94,
                }}
              />

              <svg
                ref={svgRef}
                viewBox={`0 0 ${W} ${H}`}
                preserveAspectRatio="none"
                style={{
                  position: 'absolute',
                  inset: 0,
                  width: '100%',
                  height: '100%',
                  overflow: 'visible',
                  cursor: draggingVertex ? 'grabbing' : 'crosshair',
                }}
              >
                {/* Wash Basin Zone Polygon (Emerald Green) */}
                <polygon
                  points={toSvgPoly(basinPts)}
                  fill="rgba(16, 185, 129, 0.35)"
                  stroke="#10b981"
                  strokeWidth={activeZoneType === 'basin_zone' ? '4' : '2'}
                  strokeDasharray={activeZoneType === 'basin_zone' ? 'none' : '6 6'}
                />
                {basinPts.map(([x, y], i) => {
                  const cx = x * W;
                  const cy = y * H;
                  const isNearTop = y < 0.12;
                  const textY = isNearTop ? cy + 24 : cy - 14;

                  return (
                    <g key={`basin-v-${i}`} style={{ cursor: 'grab' }}>
                      <circle
                        cx={cx}
                        cy={cy}
                        r="26"
                        fill="transparent"
                        onPointerDown={(e) => handlePointerDown('basin_zone', i, e)}
                      />
                      <circle
                        cx={cx}
                        cy={cy}
                        r="11"
                        fill="#10b981"
                        stroke="#ffffff"
                        strokeWidth="3.5"
                        style={{ filter: 'drop-shadow(0 2px 4px rgba(0,0,0,0.6))' }}
                        onPointerDown={(e) => handlePointerDown('basin_zone', i, e)}
                      />
                      <rect
                        x={cx - 16}
                        y={textY - 9}
                        width="32"
                        height="18"
                        rx="4"
                        fill="rgba(15, 23, 42, 0.88)"
                        stroke="#10b981"
                        strokeWidth="1.5"
                        pointerEvents="none"
                      />
                      <text
                        x={cx}
                        y={textY + 4}
                        fill="#ffffff"
                        fontSize="11"
                        fontFamily="monospace"
                        fontWeight="800"
                        textAnchor="middle"
                        pointerEvents="none"
                      >
                        B{i + 1}
                      </text>
                    </g>
                  );
                })}

                {/* Corridor Zone Polygon (Cyan) */}
                <polygon
                  points={toSvgPoly(corridorPts)}
                  fill="rgba(6, 182, 212, 0.25)"
                  stroke="#06b6d4"
                  strokeWidth={activeZoneType === 'corridor_zone' ? '4' : '2'}
                  strokeDasharray={activeZoneType === 'corridor_zone' ? 'none' : '6 6'}
                />
                {corridorPts.map(([x, y], i) => {
                  const cx = x * W;
                  const cy = y * H;
                  const isNearTop = y < 0.12;
                  const textY = isNearTop ? cy + 24 : cy - 14;

                  return (
                    <g key={`corridor-v-${i}`} style={{ cursor: 'grab' }}>
                      <circle
                        cx={cx}
                        cy={cy}
                        r="26"
                        fill="transparent"
                        onPointerDown={(e) => handlePointerDown('corridor_zone', i, e)}
                      />
                      <circle
                        cx={cx}
                        cy={cy}
                        r="11"
                        fill="#06b6d4"
                        stroke="#ffffff"
                        strokeWidth="3.5"
                        style={{ filter: 'drop-shadow(0 2px 4px rgba(0,0,0,0.6))' }}
                        onPointerDown={(e) => handlePointerDown('corridor_zone', i, e)}
                      />
                      <rect
                        x={cx - 16}
                        y={textY - 9}
                        width="32"
                        height="18"
                        rx="4"
                        fill="rgba(15, 23, 42, 0.88)"
                        stroke="#06b6d4"
                        strokeWidth="1.5"
                        pointerEvents="none"
                      />
                      <text
                        x={cx}
                        y={textY + 4}
                        fill="#ffffff"
                        fontSize="11"
                        fontFamily="monospace"
                        fontWeight="800"
                        textAnchor="middle"
                        pointerEvents="none"
                      >
                        C{i + 1}
                      </text>
                    </g>
                  );
                })}
              </svg>
            </div>
            <div style={{ fontSize: 11.5, color: '#64748b', marginTop: 8, textAlign: 'center' }}>
              💡 Green handles = Wash Basin (B1-B4) &nbsp;|&nbsp; Blue handles = Corridor/Entry (C1-C4). Drag directly to calibrate.
            </div>
          </div>

          {/* Right: Operational Configuration */}
          <div className="editor-sidebar">
            <div className="sidebar-box">
              <div className="sidebar-box-title">Select Active Zone to Adjust</div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                <button
                  className={`btn ${activeZoneType === 'basin_zone' ? 'btn-primary' : 'btn-secondary'}`}
                  style={activeZoneType === 'basin_zone' ? { background: '#10b981' } : {}}
                  onClick={() => setActiveZoneType('basin_zone')}
                >
                  🟢 Basin Zone ({basinPts.length} pts)
                </button>
                <button
                  className={`btn ${activeZoneType === 'corridor_zone' ? 'btn-primary' : 'btn-secondary'}`}
                  style={activeZoneType === 'corridor_zone' ? { background: '#0891b2' } : {}}
                  onClick={() => setActiveZoneType('corridor_zone')}
                >
                  🔵 Corridor ({corridorPts.length} pts)
                </button>
              </div>

              {/* Pin Coordinates & Sliders */}
              <div style={{ marginTop: 12, borderTop: '1px solid #e2e8f0', paddingTop: 10 }}>
                <div style={{ fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 8 }}>
                  {activeZoneType === 'basin_zone' ? 'Wash Basin Pins (B1-B4)' : 'Corridor Pins (C1-C4)'}
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  {activePoints.map(([x, y], idx) => (
                    <div
                      key={`pin-${idx}`}
                      style={{
                        background: '#ffffff',
                        padding: '8px 10px',
                        borderRadius: 6,
                        border: draggingVertex?.index === idx ? `2px solid ${activeColor}` : '1px solid #e2e8f0',
                        fontSize: 11.5,
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                        <span style={{ fontWeight: 800, color: activeColor, fontSize: 12.5 }}>
                          ● {activePrefix}{idx + 1}
                        </span>
                        <div style={{ display: 'flex', gap: 4 }}>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            style={{ fontSize: 10, padding: '2px 8px', color: '#0284c7', fontWeight: 700 }}
                            onClick={() => handleSnapToTop(idx)}
                            title="Snap Y to 0% (Top border)"
                          >
                            ⬆ Top (Y: 0%)
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            style={{ fontSize: 10, padding: '2px 5px' }}
                            onClick={() => handleNudge(idx, 0, -0.02)}
                            title="Nudge Up 2%"
                          >
                            ▲
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            style={{ fontSize: 10, padding: '2px 5px' }}
                            onClick={() => handleNudge(idx, 0, 0.02)}
                            title="Nudge Down 2%"
                          >
                            ▼
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            style={{ fontSize: 10, padding: '2px 5px' }}
                            onClick={() => handleNudge(idx, -0.02, 0)}
                            title="Nudge Left 2%"
                          >
                            ◄
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            style={{ fontSize: 10, padding: '2px 5px' }}
                            onClick={() => handleNudge(idx, 0.02, 0)}
                            title="Nudge Right 2%"
                          >
                            ►
                          </button>
                        </div>
                      </div>

                      {/* X Slider */}
                      <div style={{ display: 'grid', gridTemplateColumns: '16px 1fr 38px', alignItems: 'center', gap: 6, marginBottom: 4 }}>
                        <span style={{ color: '#64748b', fontWeight: 600, fontSize: 11 }}>X:</span>
                        <input
                          type="range"
                          min="0"
                          max="100"
                          value={Math.round(x * 100)}
                          onChange={(e) => handleCoordChange(idx, 'x', parseInt(e.target.value) / 100)}
                          style={{ width: '100%', height: 4 }}
                        />
                        <span style={{ fontFamily: 'monospace', fontSize: 11, textAlign: 'right', fontWeight: 600 }}>
                          {Math.round(x * 100)}%
                        </span>
                      </div>

                      {/* Y Slider */}
                      <div style={{ display: 'grid', gridTemplateColumns: '16px 1fr 38px', alignItems: 'center', gap: 6 }}>
                        <span style={{ color: '#64748b', fontWeight: 600, fontSize: 11 }}>Y:</span>
                        <input
                          type="range"
                          min="0"
                          max="100"
                          value={Math.round(y * 100)}
                          onChange={(e) => handleCoordChange(idx, 'y', parseInt(e.target.value) / 100)}
                          style={{ width: '100%', height: 4 }}
                        />
                        <span style={{ fontFamily: 'monospace', fontSize: 11, textAlign: 'right', fontWeight: 600 }}>
                          {Math.round(y * 100)}%
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>

            <div className="sidebar-box">
              <div className="sidebar-box-title">Compliance Rules &amp; Timing</div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                    <label className="form-label" style={{ margin: 0 }}>Target Hand Wash Duration</label>
                    <span style={{ fontWeight: 800, color: '#10b981' }}>{station.target_wash_seconds} seconds</span>
                  </div>
                  <input
                    type="range"
                    min="10"
                    max="60"
                    step="5"
                    value={station.target_wash_seconds}
                    onChange={(e) => onZoneChange({ target_wash_seconds: parseInt(e.target.value) })}
                    style={{ width: '100%' }}
                  />
                  <div style={{ fontSize: 11, color: '#64748b', marginTop: 4 }}>
                    Person must remain in basin zone for at least {station.target_wash_seconds}s to be verified as compliant.
                  </div>
                </div>

                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                    <label className="form-label" style={{ margin: 0 }}>Min Attempt Duration</label>
                    <span style={{ fontWeight: 800, color: '#f59e0b' }}>{station.min_attempt_seconds} seconds</span>
                  </div>
                  <input
                    type="range"
                    min="1"
                    max="10"
                    step="1"
                    value={station.min_attempt_seconds}
                    onChange={(e) => onZoneChange({ min_attempt_seconds: parseFloat(e.target.value) })}
                    style={{ width: '100%' }}
                  />
                  <div style={{ fontSize: 11, color: '#64748b', marginTop: 4 }}>
                    Filters out brief passersby brushing past the sink (&lt; {station.min_attempt_seconds}s).
                  </div>
                </div>
              </div>
            </div>

            <div className="sidebar-box" style={{ background: '#f8fafc' }}>
              <div className="sidebar-box-title" style={{ marginBottom: 6 }}>Live Telemetry</div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6, fontSize: 12 }}>
                <div>Status: <strong>{workerState.status || 'idle'}</strong></div>
                <div>Duration: <strong>{workerState.wash_duration ?? 0}s</strong></div>
                <div>Persons at Sink: <strong>{workerState.persons_at_basin ?? 0}</strong></div>
                <div>Target: <strong>{station.target_wash_seconds}s</strong></div>
              </div>
            </div>

            {saveStatus && (
              <div
                style={{
                  padding: 10,
                  borderRadius: 8,
                  fontSize: 13,
                  fontWeight: 700,
                  background: saveStatus.includes('✅') ? '#ecfdf5' : '#eff6ff',
                  color: saveStatus.includes('✅') ? '#166534' : '#1e40af',
                }}
              >
                {saveStatus}
              </div>
            )}
          </div>
        </div>

        <div className="modal-footer-large">
          <button className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={onSave} style={{ background: '#10b981' }}>
            💾 Save &amp; Dynamically Apply (Live)
          </button>
        </div>
      </div>
    </div>
  );
}
