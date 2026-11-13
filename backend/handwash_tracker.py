#!/usr/bin/env python3
"""
Medanta Hospital — Hand Hygiene & OT Scrub Compliance Monitoring System
======================================================================
Monitors surgical scrub & washbasin stations in real time using YOLO11 person detection,
spatial basin zone dwell tracking, and compliance duration verification.

Streams:
  - rtsp://124.123.89.162:31554/live/cathlab_ns_counter (Cath Lab Scrub Station)
  - rtsp://124.123.89.162:31554/live/nearOt (Near OT 26 Scrub Station)

Standard: WHO Surgical Hand Preparation & Hand Rub Compliance (Configurable: 20-30s target)
Port: 8196
"""

import sys
import os
import time
import json
import uuid
import sqlite3
import threading
import collections
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

os.environ.setdefault('OPENCV_FFMPEG_CAPTURE_OPTIONS', 'rtsp_transport;tcp')
import cv2
import numpy as np
import torch
from ultralytics import YOLO

# ── Paths & Globals ──────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / 'dist'
if not DIST_DIR.exists():
    DIST_DIR = ROOT.parent / 'backend' / 'dist'
SNAPSHOTS_DIR = ROOT / 'snapshots'
MODELS_DIR = ROOT / 'models'
if not MODELS_DIR.exists():
    MODELS_DIR = ROOT.parent.parent / 'medanta-hospital-counter-monitor' / 'backend' / 'models'
DB_PATH = Path(os.environ.get('HANDWASH_MONITOR_DB', str(ROOT / 'handwash_monitor.db')))

os.makedirs(SNAPSHOTS_DIR, exist_ok=True)

PORT = int(os.environ.get('PORT', 8196))
DEVICE = os.environ.get('DEVICE', 'cuda:0' if torch.cuda.is_available() else 'cpu')

# Theme Colors (BGR for OpenCV)
COLOR_COMPLIANT = (72, 199, 116)     # Emerald Green #10b981
COLOR_WASHING = (40, 180, 245)       # Amber/Orange #f59e0b
COLOR_MISSED = (68, 68, 239)         # Crimson Red #ef4444
COLOR_CORRIDOR = (235, 175, 40)      # Cyan #06b6d4
COLOR_TEXT = (245, 245, 245)
COLOR_BG_DARK = (24, 18, 15)

DEFAULT_INITIAL_STATIONS = [
    {
        'id': 'cathlab_scrub',
        'name': 'Cath Lab Scrub Station',
        'stream': 'rtsp://124.123.89.162:31554/live/cathlab_ns_counter',
        'role': 'cathlab',
        'target_wash_seconds': 20,
        'min_attempt_seconds': 3.0,
        'active': True,
        # Basin zone covers the stainless steel scrub sink and rubber mat on the left
        'basin_zone': [
            [0.08, 0.42],
            [0.35, 0.42],
            [0.38, 0.88],
            [0.10, 0.88]
        ],
        # Corridor path walking down the hallway
        'corridor_zone': [
            [0.39, 0.20],
            [0.65, 0.20],
            [0.65, 0.95],
            [0.39, 0.95]
        ]
    },
    {
        'id': 'near_ot_scrub',
        'name': 'Near OT 26 Scrub Station',
        'stream': 'rtsp://124.123.89.162:31554/live/nearOt',
        'role': 'ot_entry',
        'target_wash_seconds': 20,
        'min_attempt_seconds': 3.0,
        'active': True,
        # Basin recess and floor mat on right wall near OT 26
        'basin_zone': [
            [0.72, 0.26],
            [0.95, 0.26],
            [0.95, 0.68],
            [0.72, 0.68]
        ],
        # Corridor leading to OT doors
        'corridor_zone': [
            [0.32, 0.15],
            [0.68, 0.15],
            [0.68, 0.95],
            [0.32, 0.95]
        ]
    }
]


# ── Geometry & Tracking Helpers ──────────────────────────────────────────────
def _point_in_norm_poly(norm_pt, norm_poly):
    """Ray casting point-in-polygon algorithm."""
    x, y = norm_pt
    inside = False
    n = len(norm_poly)
    if n < 3:
        return False
    p1x, p1y = norm_poly[0]
    for i in range(1, n + 1):
        p2x, p2y = norm_poly[i % n]
        if y > min(p1y, p2y):
            if y <= max(p1y, p2y):
                if x <= max(p1x, p2x):
                    if p1y != p2y:
                        xinters = (y - p1y) * (p2x - p1x) / (p2y - p1y) + p1x
                    else:
                        xinters = p1x
                    if p1x == p2x or x <= xinters:
                        inside = not inside
        p1x, p1y = p2x, p2y
    return inside


def _iou(boxA, boxB):
    xA = max(boxA[0], boxB[0])
    yA = max(boxA[1], boxB[1])
    xB = min(boxA[2], boxB[2])
    yB = min(boxA[3], boxB[3])
    interW = max(0, xB - xA)
    interH = max(0, yB - yA)
    interArea = interW * interH
    boxAArea = (boxA[2] - boxA[0]) * (boxA[3] - boxA[1])
    boxBArea = (boxB[2] - boxB[0]) * (boxB[3] - boxB[1])
    union = float(boxAArea + boxBArea - interArea)
    return interArea / union if union > 0 else 0.0


class Track:
    def __init__(self, track_id, bbox, conf, now):
        self.track_id = track_id
        self.bbox = bbox
        self.conf = conf
        self.created_at = now
        self.last_seen = now
        self.misses = 0

        # Hand wash state
        self.in_basin = False
        self.basin_entry_time = None
        self.wash_duration = 0.0
        self.is_compliant = False
        self.logged_event = False

        # Corridor bypass tracking
        self.in_corridor = False
        self.corridor_entry_time = None
        self.ever_visited_basin = False

    def update(self, bbox, conf, now):
        self.bbox = bbox
        self.conf = conf
        self.last_seen = now
        self.misses = 0

    def is_dead(self, now, max_age_seconds=3.0):
        return (now - self.last_seen) > max_age_seconds


def format_ist_time(epoch_ms, fmt='%I:%M:%S %p'):
    dt = time.gmtime(epoch_ms / 1000.0 + 5.5 * 3600)
    return time.strftime(fmt, dt)


def format_ist_short(epoch_ms):
    dt = time.gmtime(epoch_ms / 1000.0 + 5.5 * 3600)
    h12 = dt.tm_hour % 12 or 12
    ampm = "AM" if dt.tm_hour < 12 else "PM"
    return f"{h12:02d}:{dt.tm_min:02d} {ampm}"


def _get_time_window(time_range):
    now = time.time()
    now_sec = int(now)
    ist_offset_sec = int(5.5 * 3600)
    seconds_today_in_ist = (now_sec + ist_offset_sec) % 86400
    start_today = (now_sec - seconds_today_in_ist) * 1000
    end_today = int(now * 1000)

    if time_range == 'today':
        return start_today, end_today
    elif time_range == 'yesterday':
        start_yesterday = start_today - (86400 * 1000)
        end_yesterday = start_today - 1
        return start_yesterday, end_yesterday
    elif time_range == '3days':
        return start_today - (3 * 86400 * 1000), end_today
    elif time_range == '7days':
        return start_today - (7 * 86400 * 1000), end_today
    elif time_range == 'all':
        return 0, end_today
    else:
        return start_today, end_today


# ── SQLite Database Store ────────────────────────────────────────────────────
class Store:
    def __init__(self, db_path):
        self.db_path = db_path
        self.lock = threading.Lock()
        self._init_db()

    def _get_conn(self):
        return sqlite3.connect(self.db_path, check_same_thread=False)

    def _init_db(self):
        with self.lock:
            conn = self._get_conn()
            cur = conn.cursor()
            cur.execute('''
                CREATE TABLE IF NOT EXISTS stations_config (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    stream TEXT NOT NULL,
                    role TEXT DEFAULT 'scrub_station',
                    active INTEGER DEFAULT 1,
                    target_wash_seconds INTEGER DEFAULT 20,
                    min_attempt_seconds REAL DEFAULT 3.0,
                    basin_zone TEXT NOT NULL,
                    corridor_zone TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                )
            ''')
            cur.execute('''
                CREATE TABLE IF NOT EXISTS handwash_events (
                    id TEXT PRIMARY KEY,
                    timestamp INTEGER NOT NULL,
                    station_id TEXT NOT NULL,
                    station_name TEXT NOT NULL,
                    event_type TEXT NOT NULL, -- 'compliant', 'incomplete', 'missed'
                    severity TEXT NOT NULL,   -- 'low', 'medium', 'high'
                    duration_seconds REAL DEFAULT 0.0,
                    target_seconds INTEGER DEFAULT 20,
                    snapshot_filename TEXT,
                    details TEXT
                )
            ''')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_events_ts ON handwash_events(timestamp DESC)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_events_sid ON handwash_events(station_id)')

            cur.execute('''
                CREATE TABLE IF NOT EXISTS handwash_trends (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp INTEGER NOT NULL,
                    station_id TEXT NOT NULL,
                    compliant_count INTEGER DEFAULT 0,
                    non_compliant_count INTEGER DEFAULT 0,
                    compliance_pct REAL DEFAULT 100.0,
                    avg_duration_sec REAL DEFAULT 20.0
                )
            ''')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_trends_ts ON handwash_trends(timestamp DESC)')
            conn.commit()

            # Seed stations if empty
            cur.execute('SELECT COUNT(*) FROM stations_config')
            if cur.fetchone()[0] == 0:
                now_ts = int(time.time() * 1000)
                for st in DEFAULT_INITIAL_STATIONS:
                    cur.execute('''
                        INSERT INTO stations_config (id, name, stream, role, active, target_wash_seconds, min_attempt_seconds, basin_zone, corridor_zone, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        st['id'], st['name'], st['stream'], st['role'],
                        1 if st['active'] else 0,
                        st['target_wash_seconds'], st['min_attempt_seconds'],
                        json.dumps(st['basin_zone']),
                        json.dumps(st['corridor_zone']),
                        now_ts
                    ))
                conn.commit()

            conn.close()

    def get_stations(self):
        with self.lock:
            conn = self._get_conn()
            cur = conn.cursor()
            cur.execute('SELECT id, name, stream, role, active, target_wash_seconds, min_attempt_seconds, basin_zone, corridor_zone, updated_at FROM stations_config WHERE active = 1 ORDER BY id')
            rows = cur.fetchall()
            conn.close()
            stations = []
            for r in rows:
                stations.append({
                    'id': r[0],
                    'name': r[1],
                    'stream': r[2],
                    'role': r[3],
                    'active': bool(r[4]),
                    'target_wash_seconds': r[5],
                    'min_attempt_seconds': r[6],
                    'basin_zone': json.loads(r[7]),
                    'corridor_zone': json.loads(r[8]),
                    'updated_at': r[9]
                })
            return stations

    def save_station(self, st):
        with self.lock:
            conn = self._get_conn()
            conn.execute('''
                INSERT INTO stations_config (id, name, stream, role, active, target_wash_seconds, min_attempt_seconds, basin_zone, corridor_zone, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    stream=excluded.stream,
                    role=excluded.role,
                    active=excluded.active,
                    target_wash_seconds=excluded.target_wash_seconds,
                    min_attempt_seconds=excluded.min_attempt_seconds,
                    basin_zone=excluded.basin_zone,
                    corridor_zone=excluded.corridor_zone,
                    updated_at=excluded.updated_at
            ''', (
                st['id'], st['name'], st['stream'], st.get('role', 'scrub_station'),
                1 if st.get('active', True) else 0,
                int(st.get('target_wash_seconds', 20)),
                float(st.get('min_attempt_seconds', 3.0)),
                json.dumps(st['basin_zone']),
                json.dumps(st['corridor_zone']),
                int(time.time() * 1000)
            ))
            conn.commit()
            conn.close()

    def log_event(self, ev):
        with self.lock:
            conn = self._get_conn()
            conn.execute('''
                INSERT INTO handwash_events (id, timestamp, station_id, station_name, event_type, severity, duration_seconds, target_seconds, snapshot_filename, details)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                str(uuid.uuid4()),
                int(ev.get('timestamp', time.time() * 1000)),
                ev['station_id'],
                ev['station_name'],
                ev['event_type'],
                ev['severity'],
                float(ev.get('duration_seconds', 0.0)),
                int(ev.get('target_seconds', 20)),
                ev.get('snapshot_filename'),
                ev.get('details', '')
            ))
            conn.execute('DELETE FROM handwash_events WHERE id NOT IN (SELECT id FROM handwash_events ORDER BY timestamp DESC LIMIT 2000)')
            conn.commit()
            conn.close()

    def get_events(self, limit=100, station_id=None, time_range='today'):
        with self.lock:
            conn = self._get_conn()
            cur = conn.cursor()
            start_ts, end_ts = _get_time_window(time_range)

            if station_id and station_id != 'all':
                cur.execute('''
                    SELECT id, timestamp, station_id, station_name, event_type, severity, duration_seconds, target_seconds, snapshot_filename, details
                    FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ? ORDER BY timestamp DESC LIMIT ?
                ''', (start_ts, end_ts, station_id, limit))
            else:
                cur.execute('''
                    SELECT id, timestamp, station_id, station_name, event_type, severity, duration_seconds, target_seconds, snapshot_filename, details
                    FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp DESC LIMIT ?
                ''', (start_ts, end_ts, limit))
            rows = cur.fetchall()
            conn.close()
            events = []
            for r in rows:
                events.append({
                    'id': r[0],
                    'timestamp': r[1],
                    'time': format_ist_time(r[1], '%I:%M %p'),
                    'date': format_ist_time(r[1], '%d %b %Y'),
                    'station_id': r[2],
                    'station_name': r[3],
                    'event_type': r[4],
                    'severity': r[5],
                    'duration_seconds': round(r[6], 1),
                    'target_seconds': r[7],
                    'snapshot_filename': r[8],
                    'details': r[9]
                })
            return events

    def clear_events(self):
        with self.lock:
            conn = self._get_conn()
            conn.execute('DELETE FROM handwash_events')
            conn.commit()
            conn.close()

    def get_kpis(self, station_id=None, time_range='today'):
        with self.lock:
            conn = self._get_conn()
            cur = conn.cursor()
            start_ts, end_ts = _get_time_window(time_range)

            if station_id and station_id != 'all':
                cur.execute('SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ?', (start_ts, end_ts, station_id))
                total = cur.fetchone()[0] or 0
                cur.execute("SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ? AND event_type = 'compliant'", (start_ts, end_ts, station_id))
                compliant = cur.fetchone()[0] or 0
                cur.execute("SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ? AND event_type IN ('incomplete', 'missed')", (start_ts, end_ts, station_id))
                missed = cur.fetchone()[0] or 0
                cur.execute("SELECT AVG(duration_seconds) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ? AND event_type = 'compliant'", (start_ts, end_ts, station_id))
                avg_dur_row = cur.fetchone()[0]
            else:
                cur.execute('SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ?', (start_ts, end_ts))
                total = cur.fetchone()[0] or 0
                cur.execute("SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND event_type = 'compliant'", (start_ts, end_ts))
                compliant = cur.fetchone()[0] or 0
                cur.execute("SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND event_type IN ('incomplete', 'missed')", (start_ts, end_ts))
                missed = cur.fetchone()[0] or 0
                cur.execute("SELECT AVG(duration_seconds) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND event_type = 'compliant'", (start_ts, end_ts))
                avg_dur_row = cur.fetchone()[0]

            conn.close()

            avg_dur = round(avg_dur_row, 1) if avg_dur_row else 0.0
            rate = round((compliant / total * 100), 1) if total > 0 else 0.0

            return {
                'compliance_rate': rate,
                'total_opportunities': total,
                'compliant_events': compliant,
                'missed_events': missed,
                'avg_wash_duration': avg_dur,
                'station_id': station_id or 'all',
                'time_range': time_range
            }

    def record_trend_sample(self, sid, compliant, non_compliant, avg_dur):
        pass

    def get_trends(self, limit=50, station_id=None, time_range='today'):
        with self.lock:
            conn = self._get_conn()
            cur = conn.cursor()
            start_ts, end_ts = _get_time_window(time_range)

            if station_id and station_id != 'all':
                cur.execute('''
                    SELECT id, timestamp, station_id, station_name, event_type, severity, duration_seconds, target_seconds, details
                    FROM handwash_events
                    WHERE timestamp >= ? AND timestamp <= ? AND station_id = ?
                    ORDER BY timestamp ASC
                ''', (start_ts, end_ts, station_id))
            else:
                cur.execute('''
                    SELECT id, timestamp, station_id, station_name, event_type, severity, duration_seconds, target_seconds, details
                    FROM handwash_events
                    WHERE timestamp >= ? AND timestamp <= ?
                    ORDER BY timestamp ASC
                ''', (start_ts, end_ts))
            rows = cur.fetchall()
            conn.close()

            now_ms = time.time() * 1000
            points = []
            hourly_map = {}

            for r in rows:
                ev_id, ts, sid, sname, etype, sev, dur, target, details = r
                dur_val = round(float(dur or 0.0), 1)
                t_ist = time.gmtime(ts / 1000.0 + 5.5 * 3600)
                time_str = time.strftime('%I:%M %p', t_ist)
                time_full = time.strftime('%I:%M:%S %p', t_ist)
                date_str = time.strftime('%d %b', t_ist)
                h12 = t_ist.tm_hour % 12 or 12
                ampm = "AM" if t_ist.tm_hour < 12 else "PM"
                hour_str = f"{h12} {ampm}"
                diff_sec = max(0, int((now_ms - ts) / 1000))

                if diff_sec < 60:
                    time_ago = f"{diff_sec}s ago"
                elif diff_sec < 3600:
                    time_ago = f"{diff_sec // 60}m ago"
                elif diff_sec < 86400:
                    time_ago = f"{diff_sec // 3600}h ago"
                else:
                    time_ago = f"{diff_sec // 86400}d ago"

                is_compliant = (etype == 'compliant')

                point = {
                    'id': ev_id,
                    'timestamp': ts,
                    'time': time_str,
                    'time_full': time_full,
                    'date': date_str,
                    'time_ago': time_ago,
                    'station_id': sid,
                    'station_name': sname,
                    'event_type': etype,
                    'is_compliant': is_compliant,
                    'severity': sev,
                    'duration': dur_val,
                    'duration_seconds': dur_val,
                    'target_seconds': target or 20,
                    'details': details or ('Full antiseptic scrub completed' if is_compliant else f'Incomplete scrub: {int(dur_val)}s / 20s target'),
                    'compliant': 1 if is_compliant else 0,
                    'non_compliant': 0 if is_compliant else 1,
                    'compliance_pct': 100.0 if is_compliant else 0.0,
                    'hour': hour_str
                }
                points.append(point)

                group_key = f"{date_str} {hour_str}" if time_range in ('3days', '7days', 'all') else hour_str
                if group_key not in hourly_map:
                    hourly_map[group_key] = {
                        'hour': group_key,
                        'hour_int': t_ist.tm_hour,
                        'compliant': 0,
                        'non_compliant': 0,
                        'total_dur': 0.0,
                        'count': 0
                    }
                if is_compliant:
                    hourly_map[group_key]['compliant'] += 1
                else:
                    hourly_map[group_key]['non_compliant'] += 1
                hourly_map[group_key]['total_dur'] += dur_val
                hourly_map[group_key]['count'] += 1

            sorted_hourly = list(hourly_map.values())
            for h in sorted_hourly:
                tot = h['compliant'] + h['non_compliant']
                h['total'] = tot
                h['compliance_pct'] = round((h['compliant'] / tot * 100), 1) if tot > 0 else 100.0
                h['avg_duration'] = round((h['total_dur'] / tot), 1) if tot > 0 else 0.0

            recent_points = points[-limit:] if len(points) > limit else points
            timeline_feed = list(reversed(points))

            return {
                'points': recent_points,
                'hourly': sorted_hourly,
                'timeline': timeline_feed[:60],
                'raw': recent_points
            }

    def get_station_summary(self, station_id, time_range='today'):
        with self.lock:
            conn = self._get_conn()
            cur = conn.cursor()
            start_ts, end_ts = _get_time_window(time_range)

            cur.execute("SELECT COUNT(*), AVG(duration_seconds) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ?", (start_ts, end_ts, station_id))
            row = cur.fetchone()
            total = row[0] or 0
            avg_dur = round(row[1], 1) if row[1] else 0.0

            cur.execute("SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ? AND event_type = 'compliant'", (start_ts, end_ts, station_id))
            compliant = cur.fetchone()[0] or 0

            cur.execute("SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ? AND event_type IN ('incomplete', 'missed')", (start_ts, end_ts, station_id))
            incomplete = cur.fetchone()[0] or 0

            pct = round((compliant / total * 100), 1) if total > 0 else 0.0
            conn.close()
            return {
                'total_today': total,
                'compliant_today': compliant,
                'incomplete_today': incomplete,
                'avg_duration_today': avg_dur,
                'compliance_pct': pct
            }

    def get_duration_distribution(self, station_id=None, time_range='today'):
        with self.lock:
            conn = self._get_conn()
            cur = conn.cursor()
            start_ts, end_ts = _get_time_window(time_range)

            if station_id and station_id != 'all':
                cur.execute("SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ? AND duration_seconds >= 20.0", (start_ts, end_ts, station_id))
                c20 = cur.fetchone()[0] or 0
                cur.execute("SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ? AND duration_seconds >= 10.0 AND duration_seconds < 20.0", (start_ts, end_ts, station_id))
                c10_20 = cur.fetchone()[0] or 0
                cur.execute("SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ? AND duration_seconds < 10.0", (start_ts, end_ts, station_id))
                c_under10 = cur.fetchone()[0] or 0
            else:
                cur.execute("SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND duration_seconds >= 20.0", (start_ts, end_ts))
                c20 = cur.fetchone()[0] or 0
                cur.execute("SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND duration_seconds >= 10.0 AND duration_seconds < 20.0", (start_ts, end_ts))
                c10_20 = cur.fetchone()[0] or 0
                cur.execute("SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND duration_seconds < 10.0", (start_ts, end_ts))
                c_under10 = cur.fetchone()[0] or 0

            total = max(1, c20 + c10_20 + c_under10)
            conn.close()

            return {
                'full_wash_count': c20,
                'moderate_wash_count': c10_20,
                'brief_wash_count': c_under10,
                'total_logged': c20 + c10_20 + c_under10,
                'full_pct': round((c20 / total) * 100, 1),
                'moderate_pct': round((c10_20 / total) * 100, 1),
                'brief_pct': round((c_under10 / total) * 100, 1)
            }


# ── Camera Worker & Handwash Detection Engine ────────────────────────────────
class StationWorker(threading.Thread):
    def __init__(self, station_config, store, model_pool):
        super().__init__(name=f"StationWorker-{station_config['id']}", daemon=True)
        self.config = station_config
        self.store = store
        self.model_pool = model_pool
        self.lock = threading.Lock()
        self.running = True

        self.latest_jpeg = None
        self.latest_snapshot = None
        self.fps = 0.0
        self.scan_ms = 0.0
        self.error = None

        # Tracking & operational state
        self.tracks = []
        self.next_track_id = 1
        self.station_status = 'idle'  # 'idle', 'washing', 'compliant'
        self.current_wash_duration = 0.0
        self.persons_at_basin = 0
        self.persons_in_corridor = 0
        self.total_persons = 0

        self.basin_zone = station_config['basin_zone']
        self.corridor_zone = station_config['corridor_zone']
        self.target_wash_seconds = station_config.get('target_wash_seconds', 20)
        self.min_attempt_seconds = station_config.get('min_attempt_seconds', 3.0)

    def update_zones(self, new_config):
        with self.lock:
            if 'basin_zone' in new_config:
                self.basin_zone = new_config['basin_zone']
            if 'corridor_zone' in new_config:
                self.corridor_zone = new_config['corridor_zone']
            if 'target_wash_seconds' in new_config:
                self.target_wash_seconds = int(new_config['target_wash_seconds'])
            if 'min_attempt_seconds' in new_config:
                self.min_attempt_seconds = float(new_config['min_attempt_seconds'])

    def stop(self):
        self.running = False

    def run(self):
        stream_url = self.config['stream']
        while self.running:
            cap = cv2.VideoCapture(stream_url, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                with self.lock:
                    self.error = f"Cannot open stream: {stream_url}"
                time.sleep(3.0)
                continue

            with self.lock:
                self.error = None

            frame_times = collections.deque(maxlen=30)

            while self.running:
                t0 = time.time()
                ret, frame = cap.read()
                if not ret or frame is None:
                    with self.lock:
                        self.error = "Stream disconnected, retrying..."
                    break

                h, w = frame.shape[:2]
                now = time.time()

                # Cache snapshot periodically for zone editor
                with self.lock:
                    if self.latest_snapshot is None or (now % 3.0 < 0.15):
                        _, snap_buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                        self.latest_snapshot = snap_buf.tobytes()

                # YOLO11 Person Inference
                with self.model_pool.lock:
                    results = self.model_pool.model.predict(
                        frame,
                        classes=[0],
                        conf=0.35,
                        verbose=False,
                        device=DEVICE,
                        imgsz=640
                    )
                scan_elapsed = (time.time() - t0) * 1000

                detections = []
                for r in results:
                    if r.boxes is not None and len(r.boxes) > 0:
                        xyxy = r.boxes.xyxy.cpu().numpy().astype(int)
                        confs = r.boxes.conf.cpu().numpy()
                        for box, conf in zip(xyxy, confs):
                            detections.append((box, float(conf)))

                # Track Association via IoU
                matched_tracks = set()
                matched_dets = set()

                for ti, tr in enumerate(self.tracks):
                    best_iou = 0.0
                    best_di = -1
                    for di, (box, conf) in enumerate(detections):
                        if di in matched_dets:
                            continue
                        iou = _iou(tr.bbox, box)
                        if iou > 0.25 and iou > best_iou:
                            best_iou = iou
                            best_di = di
                    if best_di >= 0:
                        tr.update(detections[best_di][0], detections[best_di][1], now)
                        matched_tracks.add(ti)
                        matched_dets.add(best_di)
                    else:
                        tr.misses += 1

                for di, (box, conf) in enumerate(detections):
                    if di not in matched_dets:
                        new_tr = Track(self.next_track_id, box, conf, now)
                        self.next_track_id += 1
                        self.tracks.append(new_tr)

                with self.lock:
                    basin_poly = self.basin_zone
                    corridor_poly = self.corridor_zone
                    target_sec = self.target_wash_seconds
                    min_sec = self.min_attempt_seconds

                # Process tracks & state changes
                active_washing_duration = 0.0
                active_washers = 0
                active_is_compliant = False
                active_corridor = 0

                for tr in self.tracks:
                    # Ground-contact foot position
                    foot_x = (tr.bbox[0] + tr.bbox[2]) / 2.0
                    foot_y = float(tr.bbox[3]) - 2.0
                    norm_pt = (foot_x / w, foot_y / h)

                    in_basin = _point_in_norm_poly(norm_pt, basin_poly)
                    in_corridor = _point_in_norm_poly(norm_pt, corridor_poly)

                    if in_basin:
                        tr.ever_visited_basin = True
                        if not tr.in_basin:
                            # Just entered basin zone!
                            tr.in_basin = True
                            tr.basin_entry_time = now
                            tr.wash_duration = 0.0
                            tr.is_compliant = False
                            tr.logged_event = False
                        else:
                            # Actively washing at basin!
                            tr.wash_duration = max(0.0, now - tr.basin_entry_time)

                        if tr.wash_duration >= target_sec:
                            tr.is_compliant = True

                        active_washers += 1
                        active_washing_duration = max(active_washing_duration, tr.wash_duration)
                        if tr.is_compliant:
                            active_is_compliant = True

                    else:
                        # Person is outside basin zone
                        if tr.in_basin:
                            # Person just stepped away from basin!
                            tr.in_basin = False
                            completed_duration = tr.wash_duration

                            if not tr.logged_event:
                                tr.logged_event = True
                                snap_filename = f"{self.config['id']}_{int(now)}.jpg"
                                snap_path = SNAPSHOTS_DIR / snap_filename
                                try:
                                    cv2.imwrite(str(snap_path), frame)
                                except Exception:
                                    snap_filename = None

                                if completed_duration >= target_sec:
                                    # COMPLIANT HAND WASH!
                                    self.store.log_event({
                                        'station_id': self.config['id'],
                                        'station_name': self.config['name'],
                                        'event_type': 'compliant',
                                        'severity': 'low',
                                        'duration_seconds': completed_duration,
                                        'target_seconds': target_sec,
                                        'snapshot_filename': snap_filename,
                                        'details': f"Full {int(completed_duration)}s antiseptic scrub completed (Target: {target_sec}s)"
                                    })
                                elif completed_duration >= min_sec:
                                    # INCOMPLETE SCRUB
                                    self.store.log_event({
                                        'station_id': self.config['id'],
                                        'station_name': self.config['name'],
                                        'event_type': 'incomplete',
                                        'severity': 'medium',
                                        'duration_seconds': completed_duration,
                                        'target_seconds': target_sec,
                                        'snapshot_filename': snap_filename,
                                        'details': f"Incomplete scrub: only {int(completed_duration)}s / {target_sec}s target"
                                    })

                        tr.in_corridor = in_corridor
                        if in_corridor:
                            active_corridor += 1

                # Cleanup old dead tracks
                self.tracks = [t for t in self.tracks if not t.is_dead(now, max_age_seconds=3.0)]

                # Compute station status
                if active_washers > 0:
                    status = 'compliant' if active_is_compliant else 'washing'
                else:
                    status = 'idle'

                # Render HUD
                hud_frame = frame.copy()
                self._render_hud(hud_frame, basin_poly, corridor_poly, self.tracks, status, active_washing_duration, target_sec)

                _, enc = cv2.imencode('.jpg', hud_frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
                jpeg_bytes = enc.tobytes()

                frame_times.append(time.time() - t0)
                fps = round(1.0 / (sum(frame_times) / len(frame_times)), 1) if frame_times else 0.0

                with self.lock:
                    self.latest_jpeg = jpeg_bytes
                    self.fps = fps
                    self.scan_ms = round(scan_elapsed, 1)
                    self.station_status = status
                    self.current_wash_duration = round(active_washing_duration, 1)
                    self.persons_at_basin = active_washers
                    self.persons_in_corridor = active_corridor
                    self.total_persons = len([t for t in self.tracks if t.misses == 0])

            cap.release()
            time.sleep(1.0)

    def _render_hud(self, img, basin_poly, corridor_poly, tracks, status, wash_dur, target_sec):
        h, w = img.shape[:2]
        overlay = img.copy()
        line_thick = max(3, int(w / 640))
        font_scale = max(0.65, round(w / 2200.0, 2))

        # 1. Draw Basin Zone Polygon (Emerald / Orange)
        basin_pts = np.array([[int(p[0] * w), int(p[1] * h)] for p in basin_poly], dtype=np.int32)
        basin_col = COLOR_COMPLIANT if status == 'compliant' else COLOR_WASHING
        cv2.fillPoly(overlay, [basin_pts], basin_col)
        cv2.polylines(img, [basin_pts], True, basin_col, line_thick, cv2.LINE_AA)
        for pt in basin_pts:
            cv2.circle(img, (int(pt[0]), int(pt[1])), 8, basin_col, -1, cv2.LINE_AA)
            cv2.circle(img, (int(pt[0]), int(pt[1])), 8, (255, 255, 255), 2, cv2.LINE_AA)

        # 2. Draw Corridor Zone (Cyan)
        corridor_pts = np.array([[int(p[0] * w), int(p[1] * h)] for p in corridor_poly], dtype=np.int32)
        cv2.fillPoly(overlay, [corridor_pts], COLOR_CORRIDOR)
        cv2.polylines(img, [corridor_pts], True, COLOR_CORRIDOR, 2, cv2.LINE_AA)

        cv2.addWeighted(overlay, 0.25, img, 0.75, 0, img)

        if len(basin_pts) > 0:
            by = min(h - 15, max(30, basin_pts[0][1] + 28))
            cv2.putText(img, "WASH BASIN ZONE", (basin_pts[0][0] + 8, by), cv2.FONT_HERSHEY_DUPLEX, font_scale, basin_col, 1, cv2.LINE_AA)
        if len(corridor_pts) > 0:
            cy = min(h - 15, max(30, corridor_pts[0][1] + 28))
            cv2.putText(img, "ENTRY / CORRIDOR", (corridor_pts[0][0] + 8, cy), cv2.FONT_HERSHEY_DUPLEX, font_scale, COLOR_CORRIDOR, 1, cv2.LINE_AA)

        # 3. Draw Track Bounding Boxes & Live Progress
        for tr in tracks:
            if tr.misses > 0:
                continue
            x1, y1, x2, y2 = tr.bbox

            if tr.in_basin:
                if tr.is_compliant:
                    color = COLOR_COMPLIANT
                    label = f"COMPLIANT: {int(tr.wash_duration)}s [OK]"
                    thick = 3
                else:
                    color = COLOR_WASHING
                    pct = min(100, int((tr.wash_duration / target_sec) * 100))
                    label = f"WASHING: {int(tr.wash_duration)}s / {target_sec}s ({pct}%)"
                    thick = 2

                # Draw timer progress bar above head
                bar_w = x2 - x1
                bar_h = 7
                bar_y = max(0, y1 - 18)
                fill_w = int(bar_w * min(1.0, tr.wash_duration / target_sec))
                cv2.rectangle(img, (x1, bar_y), (x2, bar_y + bar_h), (40, 40, 40), -1)
                cv2.rectangle(img, (x1, bar_y), (x1 + fill_w, bar_y + bar_h), color, -1)
                cv2.rectangle(img, (x1, bar_y), (x2, bar_y + bar_h), (255, 255, 255), 1)

            else:
                color = (140, 140, 140)
                label = f"Person #{tr.track_id}"
                thick = 1

            cv2.rectangle(img, (x1, y1), (x2, y2), color, thick)
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
            cv2.rectangle(img, (x1, max(0, y1 - th - 6)), (x1 + tw + 8, y1), color, -1)
            cv2.putText(img, label, (x1 + 4, max(th + 2, y1 - 3)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (10, 10, 10), 1, cv2.LINE_AA)

            # Draw Ground-Point (Foot contact dot on floor)
            foot_cx = int((x1 + x2) / 2)
            foot_cy = int(y2 - 2)
            cv2.circle(img, (foot_cx, foot_cy), 5, color, -1, cv2.LINE_AA)
            cv2.circle(img, (foot_cx, foot_cy), 5, (255, 255, 255), 1, cv2.LINE_AA)

        # 4. Top Header Banner
        header_h = 42
        cv2.rectangle(img, (0, 0), (w, header_h), COLOR_BG_DARK, -1)
        cv2.putText(img, f"{self.config['name'].upper()}", (14, 28), cv2.FONT_HERSHEY_DUPLEX, 0.60, (240, 240, 240), 1, cv2.LINE_AA)

        # Status text in center/right
        if status == 'compliant':
            st_text = f"COMPLIANT HAND WASH: {int(wash_dur)}s"
            st_col = COLOR_COMPLIANT
        elif status == 'washing':
            st_text = f"WASHING IN PROGRESS: {int(wash_dur)}s / {target_sec}s"
            st_col = COLOR_WASHING
        else:
            st_text = "STATION READY / IDLE"
            st_col = (180, 180, 180)

        dot_x = w - 380
        dot_y = 22
        cv2.circle(img, (dot_x, dot_y), 6, st_col, -1, cv2.LINE_AA)
        cv2.putText(img, st_text, (dot_x + 14, 28), cv2.FONT_HERSHEY_DUPLEX, 0.52, st_col, 1, cv2.LINE_AA)


# ── Shared Model Pool Singleton ──────────────────────────────────────────────
class ModelPool:
    def __init__(self):
        self.lock = threading.Lock()
        model_path = MODELS_DIR / 'yolo11n.pt'
        if not model_path.exists():
            model_path = ROOT / 'yolo11n.pt'
        if not model_path.exists():
            model_path = ROOT.parent.parent / 'medanta-hospital-counter-monitor' / 'backend' / 'models' / 'yolo11n.pt'
        if not model_path.exists():
            model_path = Path('yolo11n.pt')
        print(f"Loading YOLO person detector from {model_path} on {DEVICE}...")
        self.model = YOLO(str(model_path))
        print("YOLO person detector loaded successfully for Handwash Monitor!")


# ── Server State & Manager ───────────────────────────────────────────────────
class HandwashServer:
    def __init__(self):
        self.store = Store(DB_PATH)
        self.model_pool = ModelPool()
        self.workers = {}
        self.lock = threading.Lock()
        self.running = True

        stations = self.store.get_stations()
        for st in stations:
            worker = StationWorker(st, self.store, self.model_pool)
            self.workers[st['id']] = worker
            worker.start()

        # Trend sampler thread
        self.sampler_thread = threading.Thread(target=self._run_trend_sampler, daemon=True, name="TrendSampler")
        self.sampler_thread.start()

    def _run_trend_sampler(self):
        while self.running:
            time.sleep(30.0)
            # Trends and timeline are dynamically derived from real handwash_events
            pass

    def get_state(self, station_id=None, time_range='today'):
        with self.lock:
            worker_states = {}
            for sid, w in self.workers.items():
                with w.lock:
                    worker_states[sid] = {
                        'fps': w.fps,
                        'scan_ms': w.scan_ms,
                        'status': w.station_status,
                        'wash_duration': w.current_wash_duration,
                        'persons_at_basin': w.persons_at_basin,
                        'persons_in_corridor': getattr(w, 'persons_in_corridor', 0),
                        'total_persons': getattr(w, 'total_persons', 0),
                        'error': w.error,
                        'has_stream': w.latest_jpeg is not None
                    }

            stations = self.store.get_stations()
            kpis = self.store.get_kpis(station_id=station_id, time_range=time_range)

            station_kpis = {}
            for s in stations:
                station_kpis[s['id']] = self.store.get_kpis(station_id=s['id'], time_range=time_range)
            station_kpis['all'] = self.store.get_kpis(station_id='all', time_range=time_range)

            station_summaries = {}
            for s in stations:
                station_summaries[s['id']] = self.store.get_station_summary(s['id'], time_range=time_range)

            duration_dist = self.store.get_duration_distribution(station_id=station_id, time_range=time_range)

            return {
                'running': True,
                'device': DEVICE,
                'kpis': kpis,
                'station_kpis': station_kpis,
                'workers': worker_states,
                'stations': stations,
                'station_summaries': station_summaries,
                'duration_distribution': duration_dist,
                'time_range': time_range,
                'selected_station_id': station_id or 'all'
            }

    def update_station_zones(self, station_id, new_zones):
        with self.lock:
            worker = self.workers.get(station_id)
            if not worker:
                return False, "Station not found"

            worker.update_zones(new_zones)
            stations = self.store.get_stations()
            target = next((s for s in stations if s['id'] == station_id), None)
            if target:
                target.update(new_zones)
                self.store.save_station(target)
            return True, "Zones updated successfully"

    def add_station(self, config):
        with self.lock:
            sid = config.get('id') or f"station_{int(time.time())}"
            config['id'] = sid
            if 'basin_zone' not in config:
                config['basin_zone'] = [[0.10, 0.40], [0.35, 0.40], [0.35, 0.85], [0.10, 0.85]]
            if 'corridor_zone' not in config:
                config['corridor_zone'] = [[0.40, 0.20], [0.70, 0.20], [0.70, 0.95], [0.40, 0.95]]

            self.store.save_station(config)
            worker = StationWorker(config, self.store, self.model_pool)
            self.workers[sid] = worker
            worker.start()
            return True, config


# ── HTTP Request Handler ─────────────────────────────────────────────────────
GLOBAL_SERVER = None

class HandwashRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def send_cors(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_cors()
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        # 1. State API
        if path == '/api/state':
            sid = query.get('station_id', [None])[0]
            tr = query.get('time_range', ['today'])[0]
            state = GLOBAL_SERVER.get_state(station_id=sid, time_range=tr)
            data = json.dumps(state).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_cors()
            self.end_headers()
            self.wfile.write(data)
            return

        # 2. Stations API
        if path == '/api/stations':
            stations = GLOBAL_SERVER.store.get_stations()
            data = json.dumps(stations).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_cors()
            self.end_headers()
            self.wfile.write(data)
            return

        # 3. Trends API
        if path == '/api/trends':
            limit = int(query.get('limit', [60])[0])
            sid = query.get('station_id', [None])[0]
            tr = query.get('time_range', ['today'])[0]
            trends = GLOBAL_SERVER.store.get_trends(limit=limit, station_id=sid, time_range=tr)
            data = json.dumps(trends).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_cors()
            self.end_headers()
            self.wfile.write(data)
            return

        # 4. Events API
        if path == '/api/events':
            limit = int(query.get('limit', [100])[0])
            sid = query.get('station_id', ['all'])[0]
            tr = query.get('time_range', ['today'])[0]
            events = GLOBAL_SERVER.store.get_events(limit=limit, station_id=sid, time_range=tr)
            data = json.dumps(events).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_cors()
            self.end_headers()
            self.wfile.write(data)
            return

        # 5. Snapshots endpoint: /snapshots/<filename>
        if path.startswith('/snapshots/'):
            filename = os.path.basename(path)
            file_path = SNAPSHOTS_DIR / filename
            if file_path.exists():
                self.send_response(200)
                self.send_header('Content-Type', 'image/jpeg')
                self.send_cors()
                self.end_headers()
                with open(file_path, 'rb') as f:
                    self.wfile.write(f.read())
                return
            else:
                self.send_response(404)
                self.end_headers()
                return

        # 6. Device Live MJPEG Stream: /devices/<station_id>/stream.mjpg
        if path.startswith('/devices/') and path.endswith('/stream.mjpg'):
            parts = path.split('/')
            station_id = parts[2]
            worker = GLOBAL_SERVER.workers.get(station_id)
            if not worker:
                self.send_response(404)
                self.end_headers()
                return

            self.send_response(200)
            self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
            self.send_cors()
            self.end_headers()

            while GLOBAL_SERVER.running:
                with worker.lock:
                    jpeg = worker.latest_jpeg
                if jpeg is not None:
                    try:
                        self.wfile.write(b"--frame\r\n")
                        self.wfile.write(b"Content-Type: image/jpeg\r\n\r\n")
                        self.wfile.write(jpeg)
                        self.wfile.write(b"\r\n")
                    except Exception:
                        break
                time.sleep(0.08)
            return

        # 7. Device Snapshot: /devices/<station_id>/snapshot.jpg
        if path.startswith('/devices/') and path.endswith('/snapshot.jpg'):
            parts = path.split('/')
            station_id = parts[2]
            worker = GLOBAL_SERVER.workers.get(station_id)
            if not worker:
                self.send_response(404)
                self.end_headers()
                return

            is_raw = 'raw' in query
            with worker.lock:
                if is_raw:
                    snap = worker.latest_snapshot or worker.latest_jpeg
                else:
                    snap = worker.latest_jpeg or worker.latest_snapshot

            if snap is None:
                self.send_response(503)
                self.end_headers()
                return

            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_cors()
            self.end_headers()
            self.wfile.write(snap)
            return

        # 8. Static React Frontend Files from dist/
        req_path = path.lstrip('/')
        if not req_path:
            req_path = 'index.html'
        local_file = DIST_DIR / req_path

        if not local_file.exists() or local_file.is_dir():
            local_file = DIST_DIR / 'index.html'

        if local_file.exists() and local_file.is_file():
            mime = 'text/html'
            if str(local_file).endswith('.js'):
                mime = 'application/javascript'
            elif str(local_file).endswith('.css'):
                mime = 'text/css'
            elif str(local_file).endswith('.png'):
                mime = 'image/png'
            elif str(local_file).endswith('.svg'):
                mime = 'image/svg+xml'

            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_cors()
            self.end_headers()
            with open(local_file, 'rb') as f:
                self.wfile.write(f.read())
            return

        self.send_response(404)
        self.end_headers()

    def do_PUT(self):
        parsed = urlparse(self.path)
        path = parsed.path

        # Update station zones: /api/stations/<id>/zones
        if path.startswith('/api/stations/') and path.endswith('/zones'):
            station_id = path.split('/')[3]
            length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(length).decode('utf-8')
            try:
                new_zones = json.loads(body)
                ok, msg = GLOBAL_SERVER.update_station_zones(station_id, new_zones)
                self.send_response(200 if ok else 400)
                self.send_header('Content-Type', 'application/json')
                self.send_cors()
                self.end_headers()
                self.wfile.write(json.dumps({'success': ok, 'message': msg}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_cors()
                self.end_headers()
                self.wfile.write(json.dumps({'error': str(e)}).encode('utf-8'))
            return

        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        # Add station: /api/stations
        if path == '/api/stations':
            length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(length).decode('utf-8')
            try:
                config = json.loads(body)
                ok, res = GLOBAL_SERVER.add_station(config)
                self.send_response(200 if ok else 400)
                self.send_header('Content-Type', 'application/json')
                self.send_cors()
                self.end_headers()
                self.wfile.write(json.dumps({'success': ok, 'station': res}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_cors()
                self.end_headers()
                self.wfile.write(json.dumps({'error': str(e)}).encode('utf-8'))
            return

        self.send_response(404)
        self.end_headers()

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == '/api/events':
            GLOBAL_SERVER.store.clear_events()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_cors()
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode('utf-8'))
            return

        self.send_response(404)
        self.end_headers()


def run_server():
    global GLOBAL_SERVER
    print("=" * 70)
    print("  MEDANTA HOSPITAL — HAND HYGIENE & SCRUB COMPLIANCE MONITOR")
    print(f"  Port: {PORT} | Device: {DEVICE}")
    print("=" * 70)

    GLOBAL_SERVER = HandwashServer()
    server = ThreadingHTTPServer(('0.0.0.0', PORT), HandwashRequestHandler)
    print(f"\n🚀 Server running at: http://127.0.0.1:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...")
        GLOBAL_SERVER.running = False
        server.server_close()


if __name__ == '__main__':
    run_server()
