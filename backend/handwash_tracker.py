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
import math
import time
import json
import uuid
import sqlite3
import threading
import collections
import select
import socket
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote

os.environ.setdefault('OMP_NUM_THREADS', '2')
os.environ.setdefault('MKL_NUM_THREADS', '2')
os.environ.setdefault('OPENBLAS_NUM_THREADS', '2')
os.environ.setdefault('OMP_WAIT_POLICY', 'PASSIVE')
os.environ.setdefault('OPENCV_FFMPEG_CAPTURE_OPTIONS', 'rtsp_transport;tcp')
import cv2
import numpy as np
import torch
from ultralytics import YOLO

cv2.setNumThreads(2)
if not torch.cuda.is_available():
    torch.set_num_threads(2)

# ── Paths & Globals ──────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / 'dist'
if not DIST_DIR.exists():
    DIST_DIR = ROOT.parent / 'backend' / 'dist'
SNAPSHOTS_DIR = ROOT / 'snapshots'
MODELS_DIR = ROOT / 'models'
if not MODELS_DIR.exists():
    MODELS_DIR = ROOT.parent.parent / 'medanta-hospital-counter-monitor' / 'backend' / 'models'
LIVE_DB_PATH = Path(os.environ.get('HANDWASH_MONITOR_DB', str(ROOT / 'handwash_monitor.db')))
DEMO_DB_PATH = Path(str(ROOT / 'handwash_monitor_demo.db'))
RECORDINGS_DIR = ROOT / "recordings"
if not RECORDINGS_DIR.exists() and Path(r"d:\Python Projects\recordings").exists():
    RECORDINGS_DIR = Path(r"d:\Python Projects\recordings")

def get_playlist(path_or_dir):
    if not path_or_dir:
        return []
    p = str(path_or_dir)
    if os.path.isdir(p):
        files = sorted([
            os.path.join(p, f) for f in os.listdir(p)
            if f.lower().endswith(('.mp4', '.avi', '.mkv', '.mov', '.ts'))
        ])
        if files:
            return files
    if not os.path.exists(p) and os.path.isdir(os.path.dirname(p)):
        parent = os.path.dirname(p)
        prefix = os.path.basename(p)
        matched = sorted([
            os.path.join(parent, f) for f in os.listdir(parent)
            if f.lower().startswith(prefix.lower()) and f.lower().endswith(('.mp4', '.avi', '.mkv', '.mov', '.ts'))
        ])
        if matched:
            return matched
    if os.path.isfile(p):
        return [p]
    return [p]

def _resolve_demo_source(folder_name, file_prefix):
    folder = RECORDINGS_DIR / folder_name
    if folder.is_dir():
        return str(folder)
    return str(RECORDINGS_DIR / file_prefix)


DEMO_HANDWASH_RECORDINGS = {
    'cathlab_scrub': _resolve_demo_source("cathlab_scrub", "CathlabNS"),
    'near_ot_scrub': _resolve_demo_source("near_ot_scrub", "NearOT"),
    'CathlabNS': _resolve_demo_source("cathlab_scrub", "CathlabNS"),
    'NearOT': _resolve_demo_source("near_ot_scrub", "NearOT"),
}
MODE_STATE_FILE = ROOT / "feed_mode.json"
CURRENT_FEED_MODE = 'live'
if os.path.exists(MODE_STATE_FILE):
    try:
        with open(MODE_STATE_FILE, 'r') as fp:
            CURRENT_FEED_MODE = json.load(fp).get('mode', 'live')
    except Exception:
        pass

DB_PATH = DEMO_DB_PATH if CURRENT_FEED_MODE == 'demo' else LIVE_DB_PATH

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
            [0.159, 0.32],
            [0.332, 0.327],
            [0.341, 0.778],
            [0.16, 0.767]
        ],
        # Corridor path walking down the hallway
        'corridor_zone': [
            [0.355, 0.174],
            [0.513, 0.114],
            [0.733, 0.817],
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
            [0.752, 0.365],
            [0.789, 0.151],
            [0.847, 0.293],
            [0.794, 0.569]
        ],
        # Corridor leading to OT doors
        'corridor_zone': [
            [0.495, 0.039],
            [0.709, 0.08],
            [0.698, 0.781],
            [0.414, 0.807]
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


def _infer_sink_side(basin_poly, corridor_poly):
    """Determine whether the wash basin sits on the 'left' or 'right' side of the corridor."""
    if not basin_poly:
        return 'left'
    basin_cx = sum(p[0] for p in basin_poly) / len(basin_poly)
    if corridor_poly:
        corr_cx = sum(p[0] for p in corridor_poly) / len(corridor_poly)
        return 'left' if basin_cx <= corr_cx else 'right'
    return 'left' if basin_cx < 0.5 else 'right'


def _angle_deg(a, b, c):
    """Compute interior angle ABC in degrees for 2D points a, b, c."""
    ba = (a[0] - b[0], a[1] - b[1])
    bc = (c[0] - b[0], c[1] - b[1])
    nba = math.hypot(ba[0], ba[1])
    nbc = math.hypot(bc[0], bc[1])
    if nba < 1e-3 or nbc < 1e-3:
        return 180.0
    cos_v = max(-1.0, min(1.0, (ba[0] * bc[0] + ba[1] * bc[1]) / (nba * nbc)))
    return math.degrees(math.acos(cos_v))


class Track:
    def __init__(self, track_id, bbox, conf, now, keypoints=None):
        self.track_id = track_id
        self.bbox = bbox
        self.conf = conf
        self.keypoints = keypoints
        self.prev_keypoints = keypoints
        self.created_at = now
        self.last_seen = now
        self.last_tick_ts = now
        self.misses = 0

        # Movement & camera-axis direction tracking
        self.history = collections.deque(maxlen=60)
        self.movement_state = 'initializing'   # 'stationary' | 'towards_camera' | 'away_from_camera' | 'moving'
        self.last_direction = 'stationary'

        # 3-Layer Active Wash Verification state
        self.prev_upper_roi = None
        self.motion_ema = 0.0
        self.kp_motion_ema = 0.0
        self.facing_sink = True
        self.wash_posture = False
        self.scrub_active = False
        self.wash_reason = 'stationary'        # 'active_scrub' | 'idle_no_motion' | 'not_facing_sink' | 'arms_down'

        # Hand wash state
        self.in_basin = False
        self.outside_basin_since = None
        self.occluded_wash_start = None
        self.basin_entry_time = None
        self.zone_entry_pt = None
        self.stationary_duration = 0.0
        self.facing_sink_duration = 0.0
        self.last_stationary_ts = None
        self.active_wash_duration = 0.0
        self.last_active_scrub_ts = None
        self.wash_duration = 0.0
        self.is_compliant = False
        self.logged_event = False
        self.wash_snapshots = []
        self.wash_snap_interval = 2.0
        self.last_wash_snap_ts = 0.0
        self.idle_snapshots = []
        self.last_idle_snap_ts = 0.0

        # Corridor bypass tracking
        self.in_corridor = False
        self.corridor_entry_time = None
        self.ever_visited_basin = False

    def update(self, bbox, conf, now, keypoints=None):
        self.bbox = bbox
        self.conf = conf
        self.prev_keypoints = self.keypoints
        if keypoints is not None:
            self.keypoints = keypoints
        self.last_seen = now
        self.misses = 0

    def evaluate_pose_for_wash(self, sink_side='left'):
        """Layer 1: Strictly verify person is facing the sink, hands on sink side, and arms in wash posture."""
        kps = self.keypoints
        x1, y1, x2, y2 = self.bbox
        bw = max(1.0, float(x2 - x1))
        bh = max(1.0, float(y2 - y1))

        if kps is None or len(kps) < 13:
            self.facing_sink = False
            self.wash_posture = False
            return self.facing_sink, self.wash_posture

        nose, le, re, lear, rear, l_sho, r_sho = [kps[i] for i in range(7)]
        l_wri, r_wri, l_hip, r_hip = kps[9], kps[10], kps[11], kps[12]

        # 1) Strict sink-facing / torso + head + sink-side arm orientation check
        facing = False
        if l_sho[2] >= 0.25 and r_sho[2] >= 0.25:
            sink_dir = -1.0 if sink_side == 'left' else 1.0
            sho_cx = 0.5 * (float(l_sho[0]) + float(r_sho[0]))
            hip_cx = 0.5 * (float(l_hip[0]) + float(r_hip[0])) if (l_hip[2] >= 0.20 and r_hip[2] >= 0.20) else sho_cx
            torso_cx = 0.5 * (sho_cx + hip_cx)
            sho_w_bw = abs(float(l_sho[0]) - float(r_sho[0])) / bw

            # Collect sink-side reach from wrists (or elbows if wrists occluded)
            arm_pts = [
                sink_dir * (float(wk[0]) - torso_cx) / bw
                for wk in (l_wri, r_wri) if wk[2] >= 0.25
            ]
            if not arm_pts:
                arm_pts = [
                    sink_dir * (float(ek[0]) - torso_cx) / bw
                    for ek in (kps[7], kps[8]) if ek[2] >= 0.25
                ]
            arms_on_sink_side = (not arm_pts) or (max(arm_pts) >= 0.04 and (sum(arm_pts) / len(arm_pts)) >= -0.10)

            # Reject flat front-facing / back-facing corridor stance (wide shoulders square to hallway)
            if sho_w_bw <= 0.36 and arms_on_sink_side:
                head_pts_x = [float(kp[0]) for kp in (nose, le, re) if kp[2] >= 0.25]
                # Sideways profile with surgical cap/mask on far sink: allow faint nose/eye when near-ear + arms confirm sink direction
                if not head_pts_x and sho_w_bw <= 0.30 and arm_pts and max(arm_pts) >= 0.05:
                    near_ear = lear if sink_side == 'left' else rear
                    far_ear = rear if sink_side == 'left' else lear
                    if float(near_ear[2]) >= float(far_ear[2]) + 0.15:
                        head_pts_x = [float(kp[0]) for kp in (nose, le, re) if kp[2] >= 0.15]
                        # Deep recessed bay (face completely turned into sink/cap): side profile + sink-side arm reach confirms facing sink
                        if not head_pts_x and max(arm_pts) >= 0.06 and (sum(arm_pts) / len(arm_pts)) >= 0.0:
                            facing = True

                if head_pts_x:
                    head_mean_x = sum(head_pts_x) / len(head_pts_x)
                    head_shift = sink_dir * (head_mean_x - torso_cx) / bw
                    nose_shift = sink_dir * (float(nose[0]) - torso_cx) / bw if nose[2] >= 0.15 else head_shift
                    both_eyes_clear = (le[2] >= 0.35 and re[2] >= 0.35)
                    looking_straight_cam = both_eyes_clear and sho_w_bw > 0.28 and head_shift < 0.08
                    if not looking_straight_cam and head_shift >= 0.03 and nose_shift >= 0.02:
                        facing = True

        # 2) Wash posture check: bent elbow or forearm/elbow raised forward (not hanging straight down)
        posture_ok = False
        has_arm_kps = False
        for (si, ei, wi, hi) in ((5, 7, 9, 11), (6, 8, 10, 12)):
            s, e, w_kp, h_kp = kps[si], kps[ei], kps[wi], kps[hi]
            if s[2] < 0.25 or e[2] < 0.25:
                continue
            has_arm_kps = True
            if w_kp[2] >= 0.25:
                ang = _angle_deg((float(s[0]), float(s[1])), (float(e[0]), float(e[1])), (float(w_kp[0]), float(w_kp[1])))
                hip_y = float(h_kp[1]) if h_kp[2] >= 0.25 else (float(y1) + 0.58 * bh)
                wrist_above_hip = float(w_kp[1]) < (hip_y + 0.04 * bh)
                if ang < 152.0 or wrist_above_hip:
                    posture_ok = True
                    break
            else:
                # Distant/recessed bay (wrist occluded): check elbow elevation or sink-side extension
                elbow_elevated = float(e[1]) < (float(s[1]) + 0.36 * bh)
                if elbow_elevated:
                    posture_ok = True
                    break

        if not has_arm_kps:
            posture_ok = False

        self.facing_sink = facing
        self.wash_posture = posture_ok
        return facing, posture_ok

    def update_upper_motion(self, frame, sink_side='left'):
        """Layer 2: Compute upper-body sink-side ROI motion energy + elbow/wrist keypoint variance."""
        fh, fw = frame.shape[:2]
        x1, y1, x2, y2 = self.bbox
        bw = max(1, x2 - x1)
        bh = max(1, y2 - y1)

        ry1 = max(0, y1 + int(0.18 * bh))
        ry2 = min(fh, y1 + int(0.66 * bh))
        if sink_side == 'left':
            rx1 = max(0, x1)
            rx2 = min(fw, x1 + int(0.75 * bw))
        else:
            rx1 = max(0, x1 + int(0.25 * bw))
            rx2 = min(fw, x2)

        if (rx2 - rx1) >= 16 and (ry2 - ry1) >= 16:
            crop = frame[ry1:ry2, rx1:rx2]
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            small = cv2.resize(gray, (48, 48), interpolation=cv2.INTER_AREA)
            if self.prev_upper_roi is not None:
                diff = float(np.mean(cv2.absdiff(small, self.prev_upper_roi)))
                self.motion_ema = 0.60 * self.motion_ema + 0.40 * diff
            self.prev_upper_roi = small

        # Arm keypoint jitter (elbows 7,8 & wrists 9,10)
        if self.keypoints is not None and self.prev_keypoints is not None:
            deltas = []
            for idx in (7, 8, 9, 10):
                c_kp = self.keypoints[idx]
                p_kp = self.prev_keypoints[idx]
                if c_kp[2] >= 0.25 and p_kp[2] >= 0.25:
                    deltas.append(math.hypot(float(c_kp[0]) - float(p_kp[0]), float(c_kp[1]) - float(p_kp[1])) / bh)
            if deltas:
                kp_m = sum(deltas) / len(deltas)
                self.kp_motion_ema = 0.65 * self.kp_motion_ema + 0.35 * kp_m

        facing, posture_ok = self.evaluate_pose_for_wash(sink_side)
        has_motion = (self.motion_ema >= 3.2) or (self.kp_motion_ema >= 0.014)

        if not facing:
            self.scrub_active = False
            self.wash_reason = 'not_facing_sink'
        elif not posture_ok:
            self.scrub_active = False
            self.wash_reason = 'arms_down'
        elif not has_motion:
            self.scrub_active = False
            self.wash_reason = 'idle_no_motion'
        else:
            self.scrub_active = True
            self.wash_reason = 'active_scrub'

        return self.scrub_active

    def update_movement(self, norm_pt, box_h_norm, now):
        """Classify person motion over a ~0.75s window as stationary vs towards/away from camera."""
        self.history.append((now, norm_pt[0], norm_pt[1], box_h_norm))

        ref = None
        for sample in self.history:
            dt = now - sample[0]
            if 0.35 <= dt <= 1.5:
                ref = sample
                if dt <= 0.9:
                    break
        if ref is None and len(self.history) >= 2:
            oldest = self.history[0]
            if (now - oldest[0]) >= 0.25:
                ref = oldest

        if ref is None:
            self.movement_state = 'initializing'
            return self.movement_state

        dt = max(0.001, now - ref[0])
        dx = norm_pt[0] - ref[1]
        dy = norm_pt[1] - ref[2]
        speed = math.hypot(dx, dy) / dt
        vy = dy / dt

        if speed < 0.028:
            self.movement_state = 'stationary'
        elif vy >= 0.022:
            self.movement_state = 'towards_camera'
            self.last_direction = 'towards_camera'
        elif vy <= -0.022:
            self.movement_state = 'away_from_camera'
            self.last_direction = 'away_from_camera'
        else:
            self.movement_state = 'moving'
            self.last_direction = 'moving'

        return self.movement_state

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
        self.lock = threading.RLock()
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

    def deactivate_station(self, station_id):
        with self.lock:
            conn = self._get_conn()
            cur = conn.execute(
                'UPDATE stations_config SET active = 0, updated_at = ? WHERE id = ? AND active = 1',
                (int(time.time() * 1000), station_id)
            )
            conn.commit()
            changed = cur.rowcount > 0
            conn.close()
            return changed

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

    def get_events(self, limit=100, offset=0, station_id=None, time_range='today', include_total=False):
        limit = max(1, min(200, int(limit or 100)))
        offset = max(0, int(offset or 0))
        with self.lock:
            conn = self._get_conn()
            cur = conn.cursor()
            start_ts, end_ts = _get_time_window(time_range)

            if station_id and station_id != 'all':
                if include_total:
                    cur.execute(
                        'SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ?',
                        (start_ts, end_ts, station_id)
                    )
                    total = cur.fetchone()[0] or 0
                cur.execute('''
                    SELECT id, timestamp, station_id, station_name, event_type, severity, duration_seconds, target_seconds, snapshot_filename, details
                    FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? AND station_id = ? ORDER BY timestamp DESC LIMIT ? OFFSET ?
                ''', (start_ts, end_ts, station_id, limit, offset))
            else:
                if include_total:
                    cur.execute(
                        'SELECT COUNT(*) FROM handwash_events WHERE timestamp >= ? AND timestamp <= ?',
                        (start_ts, end_ts)
                    )
                    total = cur.fetchone()[0] or 0
                cur.execute('''
                    SELECT id, timestamp, station_id, station_name, event_type, severity, duration_seconds, target_seconds, snapshot_filename, details
                    FROM handwash_events WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp DESC LIMIT ? OFFSET ?
                ''', (start_ts, end_ts, limit, offset))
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
            if include_total:
                return {'events': events, 'total': total, 'limit': limit, 'offset': offset}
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


class _RTSPGrabber(threading.Thread):
    """Decoupled live RTSP reader keeping only the freshest frame without buffer stall."""
    def __init__(self, stream_url):
        super().__init__(daemon=True)
        self.stream_url = stream_url
        self.lock = threading.Lock()
        self.running = True
        self.latest_frame = None
        self.frame_seq = 0
        self.error = None

    def stop(self):
        self.running = False

    def get_latest(self):
        with self.lock:
            return self.latest_frame, self.frame_seq, self.error

    def run(self):
        while self.running:
            cap = cv2.VideoCapture(self.stream_url, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                with self.lock:
                    self.error = f"Cannot open stream: {self.stream_url}"
                time.sleep(2.5)
                continue
            try:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            except Exception:
                pass
            with self.lock:
                self.error = None

            fail_streak = 0
            while self.running:
                ret, frame = cap.read()
                if not ret or frame is None:
                    fail_streak += 1
                    if fail_streak >= 15:
                        with self.lock:
                            self.error = "Stream disconnected, retrying..."
                        break
                    time.sleep(0.05)
                    continue
                fail_streak = 0
                with self.lock:
                    self.latest_frame = frame
                    self.frame_seq += 1
                    self.error = None
            cap.release()
            if self.running:
                time.sleep(1.0)


# ── Camera Worker & Handwash Detection Engine ────────────────────────────────
class StationWorker(threading.Thread):
    def __init__(self, station_config, store, model_pool):
        super().__init__(name=f"StationWorker-{station_config['id']}", daemon=True)
        self.config = station_config
        self.store = store
        self.model_pool = model_pool
        self.lock = threading.Condition()
        self.running = True

        self.latest_jpeg = None
        self.jpeg_seq = 0
        self.latest_snapshot = None
        self._last_mjpeg_ts = 0.0
        self.mjpeg_clients = 0
        self._last_pub_ts = None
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
        self.active_movements = []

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
        with self.lock:
            self.lock.notify_all()
        grabber = getattr(self, '_grabber', None)
        if grabber is not None:
            grabber.stop()

    def run(self):
        stream_url = self.config['stream']
        if CURRENT_FEED_MODE == 'demo':
            station_id = self.config.get('id', '')
            stream_url = DEMO_HANDWASH_RECORDINGS.get(station_id, str(RECORDINGS_DIR / "cathlab_scrub"))

        playlist = get_playlist(stream_url)
        playlist_idx = 0
        current_source = playlist[playlist_idx] if playlist else stream_url
        is_file = (playlist and len(playlist) > 0 and os.path.isfile(playlist[0])) or os.path.isfile(current_source)
        is_cpu = (DEVICE == 'cpu')
        detect_interval = 0.25 if is_cpu else 0.12
        infer_imgsz = 480 if is_cpu else 640

        if not is_file:
            self._grabber = _RTSPGrabber(stream_url)
            self._grabber.start()
            frame_times = collections.deque(maxlen=30)
            last_seq = -1
            last_detect_ts = 0.0
            last_scan_ms = 0.0

            while self.running:
                frame_ref, seq, err = self._grabber.get_latest()
                if err:
                    with self.lock:
                        self.error = err
                if frame_ref is None or seq == last_seq:
                    time.sleep(0.02)
                    continue
                last_seq = seq
                frame = frame_ref.copy()
                t0 = time.time()
                h, w = frame.shape[:2]
                now = t0

                with self.lock:
                    self.error = None
                    if self.latest_snapshot is None or (now % 3.0 < 0.15):
                        _, snap_buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                        self.latest_snapshot = snap_buf.tobytes()

                ran_detect = False
                if (now - last_detect_ts) >= detect_interval:
                    ran_detect = True
                    last_detect_ts = now
                    last_scan_ms = self._detect_and_associate(frame, now, infer_imgsz)

                self._step_tracks_and_publish(frame, w, h, now, t0, last_scan_ms, frame_times, update_motion=ran_detect)
                if is_cpu:
                    time.sleep(0.03)
            self._grabber.stop()
            return

        last_detect_ts = 0.0
        last_scan_ms = 0.0
        while self.running:
            current_source = playlist[playlist_idx] if (playlist and playlist_idx < len(playlist)) else stream_url
            cap = cv2.VideoCapture(current_source, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                with self.lock:
                    self.error = f"Cannot open stream: {current_source}"
                time.sleep(3.0)
                continue

            with self.lock:
                self.error = None

            video_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            frame_delay = 1.0 / max(10.0, min(25.0, video_fps))
            frame_times = collections.deque(maxlen=30)
            last_frame = None
            last_raw_snap_ts = 0.0
            next_tick = None

            while self.running:
                t0 = time.time()
                ret, frame = cap.read()
                if not ret or frame is None:
                    if is_file and playlist:
                        self._flush_active_tracks(last_frame, time.time(), exit_reason='clip ended')
                        playlist_idx = (playlist_idx + 1) % len(playlist)
                        current_source = playlist[playlist_idx]
                        self.tracks = []
                        last_frame = None
                        cap.release()
                        cap = cv2.VideoCapture(current_source, cv2.CAP_FFMPEG)
                        video_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
                        frame_delay = 1.0 / max(10.0, min(25.0, video_fps))
                        next_tick = None
                        time.sleep(0.02)
                        continue
                    with self.lock:
                        self.error = "Stream disconnected, retrying..."
                    break

                last_frame = frame

                h, w = frame.shape[:2]
                now = time.time()

                # Cache snapshot periodically for zone editor
                if self.latest_snapshot is None or (now - last_raw_snap_ts) >= 3.0:
                    _, snap_buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                    with self.lock:
                        self.latest_snapshot = snap_buf.tobytes()
                    last_raw_snap_ts = now

                ran_detect = False
                if (now - last_detect_ts) >= detect_interval:
                    ran_detect = True
                    last_detect_ts = now
                    last_scan_ms = self._detect_and_associate(frame, now, infer_imgsz)

                self._step_tracks_and_publish(frame, w, h, now, t0, last_scan_ms, frame_times, update_motion=ran_detect)

                now_end = time.time()
                if next_tick is None:
                    next_tick = t0 + frame_delay
                else:
                    next_tick += frame_delay
                sleep_for = next_tick - now_end
                if sleep_for > 0:
                    time.sleep(sleep_for)
                elif sleep_for < -frame_delay * 3:
                    next_tick = now_end

            cap.release()
            time.sleep(1.0)

    def _infer_detections(self, frame, infer_imgsz):
        """Run YOLO person inference and return detections plus inference duration in ms."""
        t_inf = time.time()
        with self.model_pool.lock:
            results = self.model_pool.model.predict(
                frame,
                classes=[0],
                conf=0.25,
                verbose=False,
                device=DEVICE,
                imgsz=infer_imgsz
            )
        scan_ms = (time.time() - t_inf) * 1000

        detections = []
        for r in results:
            if r.boxes is not None and len(r.boxes) > 0:
                xyxy = r.boxes.xyxy.cpu().numpy().astype(int)
                confs = r.boxes.conf.cpu().numpy()
                kps_arr = None
                if getattr(r, 'keypoints', None) is not None and getattr(r.keypoints, 'data', None) is not None:
                    kps_arr = r.keypoints.data.cpu().numpy()
                for idx, (box, conf) in enumerate(zip(xyxy, confs)):
                    kp = kps_arr[idx] if (kps_arr is not None and idx < len(kps_arr)) else None
                    detections.append((box, float(conf), kp))
        return detections, scan_ms

    def _associate_detections(self, detections, now):
        """Associate person detections to active tracks via IoU, protecting stationed basin washers from passerby steals."""
        with self.lock:
            basin_poly = self.basin_zone
        snap_shape = getattr(self, '_last_frame_shape', None)
        fw, fh = (snap_shape[1], snap_shape[0]) if snap_shape else (None, None)

        def _pt_in_basin(box):
            if not basin_poly or not fw or not fh:
                return False
            fx = (box[0] + box[2]) / 2.0
            fy = float(box[3]) - 2.0
            return _point_in_norm_poly((fx / fw, fy / fh), basin_poly)

        # Match stationed basin tracks first so passersby don't steal their detections
        ordered_tracks = sorted(
            self.tracks,
            key=lambda t: (0 if (t.in_basin and t.stationary_duration >= 1.0) else 1, t.track_id),
        )
        matched_dets = set()
        for tr in ordered_tracks:
            is_stationed_washer = tr.in_basin and tr.stationary_duration >= 1.0
            old_area = max(1.0, float((tr.bbox[2] - tr.bbox[0]) * (tr.bbox[3] - tr.bbox[1])))
            old_cx = 0.5 * (tr.bbox[0] + tr.bbox[2])
            old_cy = float(tr.bbox[3])

            best_score = 0.0
            best_di = -1
            for di, (box, conf, kp) in enumerate(detections):
                if di in matched_dets:
                    continue
                iou = _iou(tr.bbox, box)
                if iou <= 0.25:
                    continue
                cand_in_basin = _pt_in_basin(box)
                if is_stationed_washer and not cand_in_basin:
                    new_area = max(1.0, float((box[2] - box[0]) * (box[3] - box[1])))
                    area_ratio = max(new_area / old_area, old_area / new_area)
                    shift_norm = (
                        math.hypot((0.5 * (box[0] + box[2]) - old_cx) / fw, (float(box[3]) - old_cy) / fh)
                        if (fw and fh) else 0.0
                    )
                    # Reject foreground bed-pushers/passersby overlapping an occluded sink track
                    if (iou < 0.62 and (area_ratio > 1.45 or shift_norm > 0.045)) or tr.misses > 0:
                        continue
                score = iou + (0.25 if (is_stationed_washer and cand_in_basin) else 0.0)
                if score > best_score:
                    best_score = score
                    best_di = di
            if best_di >= 0:
                det_box, det_conf, det_kp = detections[best_di]
                tr.update(det_box, det_conf, now, keypoints=det_kp)
                matched_dets.add(best_di)
            else:
                tr.misses += 1

        for di, (box, conf, kp) in enumerate(detections):
            if di not in matched_dets and conf >= 0.35:
                new_tr = Track(self.next_track_id, box, conf, now, keypoints=kp)
                self.next_track_id += 1
                self.tracks.append(new_tr)

    def _detect_and_associate(self, frame, now, infer_imgsz):
        """Run YOLO person inference and associate detections to active tracks via IoU."""
        detections, scan_ms = self._infer_detections(frame, infer_imgsz)
        self._associate_detections(detections, now)
        return scan_ms

    def _sample_track_snapshot(self, tr, frame, now):
        """Sample clean frames during active scrubbing (or facing sink) for middle-action snapshots."""
        if frame is None:
            return
        if tr.scrub_active and tr.facing_sink:
            if not tr.wash_snapshots or (now - tr.last_wash_snap_ts) >= tr.wash_snap_interval:
                ok, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                if ok:
                    tr.wash_snapshots.append(buf.tobytes())
                    tr.last_wash_snap_ts = now
                    if len(tr.wash_snapshots) >= 16:
                        tr.wash_snapshots = tr.wash_snapshots[::2]
                        tr.wash_snap_interval = min(10.0, tr.wash_snap_interval * 2.0)
        elif tr.facing_sink and tr.stationary_duration >= 1.0:
            if not tr.idle_snapshots or (now - tr.last_idle_snap_ts) >= 2.0:
                ok, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                if ok:
                    tr.idle_snapshots.append(buf.tobytes())
                    tr.last_idle_snap_ts = now
                    if len(tr.idle_snapshots) >= 10:
                        tr.idle_snapshots = tr.idle_snapshots[::2]

    def _save_mid_action_snapshot(self, tr, fallback_frame, now, prefer_wash=True):
        """Persist the temporal midpoint snapshot of the wash action to snapshots/."""
        pool = (tr.wash_snapshots or tr.idle_snapshots) if prefer_wash else (tr.idle_snapshots or tr.wash_snapshots)
        snap_filename = f"{self.config['id']}_{int(now)}.jpg"
        snap_path = SNAPSHOTS_DIR / snap_filename
        try:
            if pool:
                snap_path.write_bytes(pool[len(pool) // 2])
                return snap_filename
            if fallback_frame is not None:
                cv2.imwrite(str(snap_path), fallback_frame)
                return snap_filename
        except Exception:
            return None
        return None

    def _finalize_basin_track(self, tr, frame, now, target_sec, min_sec, exit_reason=None):
        """Finalize and log an unlogged basin session on zone exit, occlusion loss, or clip end."""
        tr.in_basin = False
        tr.outside_basin_since = None
        tr.occluded_wash_start = None
        completed_wash = tr.active_wash_duration
        stood_duration = tr.stationary_duration
        faced_duration = tr.facing_sink_duration
        total_zone_time = max(0.0, now - (tr.basin_entry_time or now))
        dir_label = exit_reason or tr.last_direction.replace('_', ' ')

        if not tr.logged_event:
            tr.logged_event = True
            if completed_wash >= target_sec:
                snap_filename = self._save_mid_action_snapshot(tr, frame, now, prefer_wash=True)
                self.store.log_event({
                    'station_id': self.config['id'],
                    'station_name': self.config['name'],
                    'event_type': 'compliant',
                    'severity': 'low',
                    'duration_seconds': completed_wash,
                    'target_seconds': target_sec,
                    'snapshot_filename': snap_filename,
                    'details': f"Full {int(completed_wash)}s active scrub verified (facing sink + arm motion; stood {int(stood_duration)}s)"
                })
            elif completed_wash >= min_sec:
                snap_filename = self._save_mid_action_snapshot(tr, frame, now, prefer_wash=True)
                self.store.log_event({
                    'station_id': self.config['id'],
                    'station_name': self.config['name'],
                    'event_type': 'incomplete',
                    'severity': 'medium',
                    'duration_seconds': completed_wash,
                    'target_seconds': target_sec,
                    'snapshot_filename': snap_filename,
                    'details': f"Active scrub {int(completed_wash)}s / {target_sec}s target (stood {int(stood_duration)}s), exited ({dir_label})"
                })
            elif faced_duration >= min_sec:
                snap_filename = self._save_mid_action_snapshot(tr, frame, now, prefer_wash=False)
                self.store.log_event({
                    'station_id': self.config['id'],
                    'station_name': self.config['name'],
                    'event_type': 'missed',
                    'severity': 'high',
                    'duration_seconds': completed_wash,
                    'target_seconds': target_sec,
                    'snapshot_filename': snap_filename,
                    'details': f"Faced sink {int(faced_duration)}s with no wash motion (active {int(completed_wash)}s, {tr.wash_reason.replace('_', ' ')})"
                })
            else:
                print(
                    f"[NON-HYGIENE STAND/PASS IGNORED] {self.config['id']} Track #{tr.track_id}: "
                    f"direction={tr.last_direction} zone_time={total_zone_time:.1f}s "
                    f"stationary={stood_duration:.1f}s faced_sink={faced_duration:.1f}s (< {min_sec}s)"
                )

        tr.wash_snapshots.clear()
        tr.idle_snapshots.clear()

    def _flush_active_tracks(self, frame, now, exit_reason='clip ended'):
        with self.lock:
            target_sec = self.target_wash_seconds
            min_sec = self.min_attempt_seconds
        for tr in self.tracks:
            if tr.in_basin and not tr.logged_event:
                self._finalize_basin_track(tr, frame, now, target_sec, min_sec, exit_reason=exit_reason)

    def _step_tracks_and_publish(self, frame, w, h, now, t0, scan_elapsed, frame_times, update_motion=True):
                self._last_frame_shape = (h, w)

                with self.lock:
                    basin_poly = self.basin_zone
                    corridor_poly = self.corridor_zone
                    target_sec = self.target_wash_seconds
                    min_sec = self.min_attempt_seconds

                sink_side = _infer_sink_side(basin_poly, corridor_poly)

                # Process tracks & state changes
                active_washing_duration = 0.0
                active_washers = 0
                active_is_compliant = False
                active_corridor = 0
                active_movements = []

                for tr in self.tracks:
                    dt_step = min(0.5, max(0.0, now - tr.last_tick_ts))
                    tr.last_tick_ts = now

                    # Ground-contact foot position
                    foot_x = (tr.bbox[0] + tr.bbox[2]) / 2.0
                    foot_y = float(tr.bbox[3]) - 2.0
                    norm_pt = (foot_x / w, foot_y / h)
                    box_h_norm = max(0.0, (tr.bbox[3] - tr.bbox[1]) / float(h))

                    if update_motion and tr.misses == 0:
                        tr.update_movement(norm_pt, box_h_norm, now)

                    in_basin = _point_in_norm_poly(norm_pt, basin_poly)
                    in_corridor = _point_in_norm_poly(norm_pt, corridor_poly)

                    if in_basin:
                        tr.ever_visited_basin = True
                        tr.outside_basin_since = None
                        if not tr.in_basin:
                            # Just entered basin zone!
                            tr.in_basin = True
                            tr.outside_basin_since = None
                            tr.basin_entry_time = now
                            tr.zone_entry_pt = norm_pt
                            tr.stationary_duration = 0.0
                            tr.facing_sink_duration = 0.0
                            tr.last_stationary_ts = None
                            tr.active_wash_duration = 0.0
                            tr.last_active_scrub_ts = None
                            tr.prev_upper_roi = None
                            tr.motion_ema = 0.0
                            tr.kp_motion_ema = 0.0
                            tr.wash_duration = 0.0
                            tr.is_compliant = False
                            tr.logged_event = False
                            tr.occluded_wash_start = None
                            tr.wash_snapshots.clear()
                            tr.idle_snapshots.clear()
                            tr.wash_snap_interval = 2.0
                            tr.last_wash_snap_ts = 0.0
                            tr.last_idle_snap_ts = 0.0
                        else:
                            # Layer 0: Gate out walk-throughs (must be stationary at sink)
                            if tr.misses == 0:
                                # Commit paused occlusion wash time once the occluded washer re-appears in the basin
                                if tr.occluded_wash_start is not None:
                                    occ_dt = max(0.0, now - tr.occluded_wash_start)
                                    tr.stationary_duration += occ_dt
                                    tr.facing_sink_duration += occ_dt
                                    tr.active_wash_duration += occ_dt
                                    tr.last_stationary_ts = now
                                    tr.last_active_scrub_ts = now
                                    tr.occluded_wash_start = None

                                is_stationary_now = (tr.movement_state == 'stationary')
                                scrub_shift_grace = (
                                    tr.last_stationary_ts is not None
                                    and (now - tr.last_stationary_ts) <= 1.0
                                    and tr.stationary_duration >= 1.0
                                )
                                if is_stationary_now:
                                    tr.stationary_duration += dt_step
                                    tr.last_stationary_ts = now
                                elif scrub_shift_grace:
                                    tr.stationary_duration += dt_step

                                # Layer 1 + 2: Once stopped at sink, require sink-facing pose + upper-body scrub motion
                                tr.update_upper_motion(frame, sink_side=sink_side)
                                if tr.facing_sink and (is_stationary_now or scrub_shift_grace):
                                    tr.facing_sink_duration += dt_step
                                if tr.stationary_duration >= 1.0:
                                    scrub_pause_grace = (
                                        tr.last_active_scrub_ts is not None
                                        and (now - tr.last_active_scrub_ts) <= 1.5
                                        and tr.active_wash_duration >= 1.0
                                        and tr.facing_sink
                                    )
                                    if tr.scrub_active:
                                        tr.active_wash_duration += dt_step
                                        tr.last_active_scrub_ts = now
                                    elif scrub_pause_grace:
                                        tr.active_wash_duration += dt_step
                            else:
                                # Keep counting wash timer live while an active washer is temporarily occluded (e.g. bed crossing)
                                if (
                                    tr.occluded_wash_start is None
                                    and tr.active_wash_duration >= 1.0
                                    and tr.last_active_scrub_ts is not None
                                    and (tr.last_seen - tr.last_active_scrub_ts) <= 2.0
                                ):
                                    tr.occluded_wash_start = tr.last_seen

                            occ_elapsed = max(0.0, now - tr.occluded_wash_start) if tr.occluded_wash_start is not None else 0.0
                            tr.wash_duration = tr.active_wash_duration + occ_elapsed
                            if tr.misses == 0:
                                self._sample_track_snapshot(tr, frame, now)

                        if tr.wash_duration >= target_sec:
                            tr.is_compliant = True

                        # Strict rule: treat as active hand hygiene ONLY once facing sink AND wash motion has started
                        if tr.active_wash_duration > 0.0 or (tr.stationary_duration >= 1.0 and tr.scrub_active) or tr.is_compliant:
                            active_washers += 1
                            active_washing_duration = max(active_washing_duration, tr.wash_duration)
                            if tr.is_compliant:
                                active_is_compliant = True

                    else:
                        # Person is outside basin zone (debounce 1.5s to ignore momentary box-overlap jitter)
                        if tr.in_basin:
                            if (
                                tr.occluded_wash_start is None
                                and tr.active_wash_duration >= 1.0
                                and tr.last_active_scrub_ts is not None
                                and (tr.last_seen - tr.last_active_scrub_ts) <= 2.0
                            ):
                                tr.occluded_wash_start = now
                            if tr.misses == 0:
                                if tr.outside_basin_since is None:
                                    tr.outside_basin_since = now
                                if (now - tr.outside_basin_since) >= 1.5:
                                    self._finalize_basin_track(tr, frame, now, target_sec, min_sec)
                            if tr.in_basin:
                                occ_elapsed = max(0.0, now - tr.occluded_wash_start) if tr.occluded_wash_start is not None else 0.0
                                tr.wash_duration = tr.active_wash_duration + occ_elapsed
                                if tr.wash_duration >= target_sec:
                                    tr.is_compliant = True
                                if tr.active_wash_duration > 0.0 or tr.is_compliant:
                                    active_washers += 1
                                    active_washing_duration = max(active_washing_duration, tr.wash_duration)
                                    if tr.is_compliant:
                                        active_is_compliant = True
                        else:
                            tr.in_corridor = in_corridor
                            if in_corridor:
                                active_corridor += 1

                    if tr.misses == 0:
                        active_movements.append({
                            'track_id': tr.track_id,
                            'movement_state': tr.movement_state,
                            'in_basin': tr.in_basin,
                            'stationary_seconds': round(tr.stationary_duration, 1),
                            'active_wash_seconds': round(tr.active_wash_duration, 1),
                            'facing_sink': tr.facing_sink,
                            'wash_posture': tr.wash_posture,
                            'scrub_active': tr.scrub_active,
                            'motion_score': round(tr.motion_ema, 2),
                            'wash_reason': tr.wash_reason
                        })

                # Finalize and cleanup old dead tracks (longer occlusion grace while stationed in basin)
                alive_tracks = []
                for t in self.tracks:
                    prune_age = 10.0 if (t.in_basin and t.stationary_duration >= 1.0) else 3.0
                    if t.is_dead(now, max_age_seconds=prune_age):
                        if t.in_basin and not t.logged_event:
                            self._finalize_basin_track(t, frame, now, target_sec, min_sec, exit_reason='left view')
                    else:
                        alive_tracks.append(t)
                self.tracks = alive_tracks

                # Compute station status
                if active_washers > 0:
                    status = 'compliant' if active_is_compliant else 'washing'
                else:
                    status = 'idle'

                # Render HUD lazily: skip draw/resize/JPEG encode when no dashboard viewer is watching
                need_hud = (
                    (self.latest_jpeg is None)
                    or (getattr(self, 'mjpeg_clients', 0) > 0)
                    or ((now - getattr(self, '_last_mjpeg_ts', 0.0)) < 2.0)
                )
                jpeg_bytes = None
                if need_hud:
                    hud_frame = frame.copy()
                    self._render_hud(hud_frame, basin_poly, corridor_poly, self.tracks, status, active_washing_duration, target_sec)
                    if w > 854:
                        target_h = max(2, int(round(h * (854.0 / w))))
                        hud_frame = cv2.resize(hud_frame, (854, target_h), interpolation=cv2.INTER_AREA)

                    _, enc = cv2.imencode('.jpg', hud_frame, [cv2.IMWRITE_JPEG_QUALITY, 58])
                    jpeg_bytes = enc.tobytes()

                pub_now = time.time()
                if self._last_pub_ts is not None:
                    frame_times.append(max(0.001, pub_now - self._last_pub_ts))
                self._last_pub_ts = pub_now
                fps = round(1.0 / (sum(frame_times) / len(frame_times)), 1) if frame_times else 0.0

                with self.lock:
                    if jpeg_bytes is not None:
                        self.latest_jpeg = jpeg_bytes
                        self.jpeg_seq += 1
                        self.lock.notify_all()
                    self.fps = fps
                    self.scan_ms = round(scan_elapsed, 1)
                    self.station_status = status
                    self.current_wash_duration = round(active_washing_duration, 1)
                    self.persons_at_basin = active_washers
                    self.persons_in_corridor = active_corridor
                    self.total_persons = len([t for t in self.tracks if t.misses == 0])
                    self.active_movements = active_movements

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

        # 3. Draw Track Bounding Boxes, Movement Direction & Live Progress
        dir_text_map = {
            'towards_camera': 'TOWARDS CAM',
            'away_from_camera': 'AWAY FROM CAM',
            'moving': 'MOVING',
            'stationary': 'STATIONARY',
            'initializing': 'TRACKING'
        }
        for tr in tracks:
            if tr.misses > 0:
                continue
            x1, y1, x2, y2 = tr.bbox
            mv_label = dir_text_map.get(getattr(tr, 'movement_state', 'stationary'), 'TRACKING')

            # Draw short floor-path breadcrumb trail
            hist = list(getattr(tr, 'history', []))
            if len(hist) >= 2:
                trail_pts = [(int(pt[1] * w), int(pt[2] * h)) for pt in hist[-15:]]
                for i in range(1, len(trail_pts)):
                    cv2.line(img, trail_pts[i - 1], trail_pts[i], COLOR_CORRIDOR, 2, cv2.LINE_AA)

            if tr.in_basin:
                # Draw upper-body arm skeleton (shoulders -> elbows -> wrists) inside sink zone
                kps = getattr(tr, 'keypoints', None)
                if kps is not None and len(kps) >= 13:
                    skel_col = COLOR_COMPLIANT if tr.scrub_active else COLOR_MISSED
                    for (a_i, b_i) in ((5, 6), (5, 7), (7, 9), (6, 8), (8, 10)):
                        ka, kb = kps[a_i], kps[b_i]
                        if ka[2] >= 0.25 and kb[2] >= 0.25:
                            cv2.line(img, (int(ka[0]), int(ka[1])), (int(kb[0]), int(kb[1])), skel_col, 2, cv2.LINE_AA)
                    for idx in (5, 6, 7, 8, 9, 10):
                        kp = kps[idx]
                        if kp[2] >= 0.25:
                            cv2.circle(img, (int(kp[0]), int(kp[1])), 3, (255, 255, 255), -1, cv2.LINE_AA)

                if tr.is_compliant:
                    color = COLOR_COMPLIANT
                    label = f"COMPLIANT: {int(tr.wash_duration)}s [OK]"
                    thick = 3
                elif tr.stationary_duration >= 1.0:
                    if tr.scrub_active:
                        color = COLOR_WASHING
                        pct = min(100, int((tr.wash_duration / target_sec) * 100))
                        label = f"WASHING (ACTIVE): {int(tr.wash_duration)}s / {target_sec}s ({pct}%)"
                        thick = 2
                    elif not tr.facing_sink and tr.wash_duration <= 0.0:
                        color = (140, 140, 140)
                        label = "IN ZONE - NOT FACING SINK"
                        thick = 1
                    else:
                        color = COLOR_MISSED
                        reason_txt = {
                            'not_facing_sink': 'NOT FACING SINK',
                            'arms_down': 'ARMS DOWN (IDLE)',
                            'idle_no_motion': 'IDLE - NO WASH MOTION',
                        }.get(tr.wash_reason, 'IDLE AT SINK')
                        label = f"{reason_txt} ({int(tr.wash_duration)}s/{target_sec}s PAUSED)"
                        thick = 2
                else:
                    color = COLOR_CORRIDOR
                    label = f"PASSING ({mv_label})"
                    thick = 2

                # Draw timer progress bar above head only once hand hygiene wash starts
                if tr.active_wash_duration > 0.0 or tr.is_compliant:
                    bar_w = x2 - x1
                    bar_h = 7
                    bar_y = max(0, y1 - 18)
                    fill_w = int(bar_w * min(1.0, tr.wash_duration / target_sec))
                    cv2.rectangle(img, (x1, bar_y), (x2, bar_y + bar_h), (40, 40, 40), -1)
                    cv2.rectangle(img, (x1, bar_y), (x1 + fill_w, bar_y + bar_h), color, -1)
                    cv2.rectangle(img, (x1, bar_y), (x2, bar_y + bar_h), (255, 255, 255), 1)

            else:
                color = (140, 140, 140)
                label = f"#{tr.track_id} {mv_label}"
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
        model_path = None
        for cand in (
            MODELS_DIR / 'yolo11n-pose.pt',
            ROOT / 'yolo11n-pose.pt',
            MODELS_DIR / 'yolo11n.pt',
            ROOT / 'yolo11n.pt',
            ROOT.parent.parent / 'medanta-hospital-counter-monitor' / 'backend' / 'models' / 'yolo11n.pt',
            Path('yolo11n.pt'),
        ):
            if cand.exists():
                model_path = cand
                break
        if model_path is None:
            model_path = Path('yolo11n-pose.pt')
        print(f"Loading YOLO person/pose detector from {model_path} on {DEVICE}...")
        self.model = YOLO(str(model_path))
        self.has_pose = ('pose' in str(model_path).lower())
        print(f"YOLO detector loaded successfully (pose={self.has_pose}) for Handwash Monitor!")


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

    def get_feed_mode(self):
        global CURRENT_FEED_MODE
        return CURRENT_FEED_MODE

    def set_feed_mode(self, mode=None):
        global CURRENT_FEED_MODE, DB_PATH
        if not mode:
            mode = 'demo' if CURRENT_FEED_MODE == 'live' else 'live'
        mode = 'demo' if str(mode).lower() == 'demo' else 'live'
        
        if mode == CURRENT_FEED_MODE:
            return {'ok': True, 'mode': mode, 'active_db': os.path.basename(str(DB_PATH))}
            
        print(f"[HANDWASH TRACKER] Switching feed mode: {CURRENT_FEED_MODE} -> {mode}")
        CURRENT_FEED_MODE = mode
        
        try:
            with open(MODE_STATE_FILE, 'w') as f:
                json.dump({'mode': mode}, f)
        except Exception:
            pass
            
        # Stop existing workers
        with self.lock:
            for sid, w in list(self.workers.items()):
                w.stop()
            self.workers.clear()

        if mode == 'demo':
            DB_PATH = DEMO_DB_PATH
            new_store = Store(DEMO_DB_PATH)
            # Sync user-drawn zones and settings from live store into demo store
            try:
                for ls in self.store.get_stations():
                    sid = ls['id']
                    ds = next((s for s in new_store.get_stations() if s['id'] == sid), None)
                    if ds:
                        ds['basin_zone'] = ls['basin_zone']
                        ds['corridor_zone'] = ls['corridor_zone']
                        ds['target_wash_seconds'] = ls.get('target_wash_seconds', 20)
                        ds['min_attempt_seconds'] = ls.get('min_attempt_seconds', 3.0)
                        new_store.save_station(ds)
                    else:
                        new_store.save_station(ls)
            except Exception as e:
                print("Handwash zone sync note:", e)
            self.store = new_store
        else:
            DB_PATH = LIVE_DB_PATH
            new_store = Store(LIVE_DB_PATH)
            self.store = new_store

        # Start fresh workers
        with self.lock:
            stations = self.store.get_stations()
            for st in stations:
                worker = StationWorker(st, self.store, self.model_pool)
                self.workers[st['id']] = worker
                worker.start()

        return {'ok': True, 'mode': mode, 'active_db': os.path.basename(str(DB_PATH))}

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
                        'movements': list(getattr(w, 'active_movements', [])),
                        'error': w.error,
                        'has_stream': w.latest_jpeg is not None,
                        'mjpeg_viewers': getattr(w, 'mjpeg_clients', 0)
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

            old_worker = self.workers.pop(sid, None)
            if old_worker is not None:
                old_worker.stop()

            self.store.save_station(config)
            worker = StationWorker(config, self.store, self.model_pool)
            self.workers[sid] = worker
            worker.start()
            return True, config

    def update_station(self, station_id, updates):
        with self.lock:
            stations = self.store.get_stations()
            existing = next((s for s in stations if s['id'] == station_id), None)
            if not existing:
                return False, "Station not found"

            updated = dict(existing)
            if 'name' in updates and updates['name'] is not None:
                updated['name'] = str(updates['name']).strip()
            if 'stream' in updates and updates['stream'] is not None:
                updated['stream'] = str(updates['stream']).strip()
            if 'role' in updates and updates['role'] is not None:
                updated['role'] = str(updates['role']).strip() or existing.get('role', 'scrub_station')
            if 'target_wash_seconds' in updates and updates['target_wash_seconds'] is not None:
                updated['target_wash_seconds'] = int(updates['target_wash_seconds'])
            if 'min_attempt_seconds' in updates and updates['min_attempt_seconds'] is not None:
                updated['min_attempt_seconds'] = float(updates['min_attempt_seconds'])

            if not updated.get('name') or not updated.get('stream'):
                return False, "Station name and RTSP stream are required"

            self.store.save_station(updated)
            stream_changed = updated['stream'] != existing.get('stream')
            worker = self.workers.get(station_id)
            if stream_changed or worker is None:
                if worker is not None:
                    worker.stop()
                new_worker = StationWorker(updated, self.store, self.model_pool)
                self.workers[station_id] = new_worker
                new_worker.start()
            else:
                worker.config = updated
                worker.update_zones(updated)
            return True, updated

    def delete_station(self, station_id):
        with self.lock:
            removed = self.store.deactivate_station(station_id)
            if not removed:
                return False, "Station not found"
            worker = self.workers.pop(station_id, None)
            if worker is not None:
                worker.stop()
            return True, "Station deleted"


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

        # 0. Feed Source API
        if path in ('/api/feed-source', '/feed-source'):
            data = json.dumps({
                'mode': GLOBAL_SERVER.get_feed_mode(),
                'active_db': os.path.basename(str(DB_PATH))
            }).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_cors()
            self.end_headers()
            self.wfile.write(data)
            return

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
            offset = int(query.get('offset', [0])[0])
            sid = query.get('station_id', ['all'])[0]
            tr = query.get('time_range', ['today'])[0]
            paginated = query.get('paginated', ['0'])[0] in ('1', 'true', 'True') or ('offset' in query)
            payload = GLOBAL_SERVER.store.get_events(
                limit=limit, offset=offset, station_id=sid, time_range=tr, include_total=paginated
            )
            data = json.dumps(payload).encode('utf-8')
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
            if station_id not in GLOBAL_SERVER.workers:
                self.send_response(404)
                self.end_headers()
                return

            self.send_response(200)
            self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
            self.send_header('Pragma', 'no-cache')
            self.send_cors()
            self.end_headers()

            last_seq = -1
            bound_worker = None
            try:
                while GLOBAL_SERVER.running:
                    worker = GLOBAL_SERVER.workers.get(station_id)
                    if worker is None or not worker.running:
                        if bound_worker is not None:
                            with bound_worker.lock:
                                bound_worker.mjpeg_clients = max(0, bound_worker.mjpeg_clients - 1)
                            bound_worker = None
                        last_seq = -1
                        time.sleep(0.1)
                        continue
                    if worker is not bound_worker:
                        if bound_worker is not None:
                            with bound_worker.lock:
                                bound_worker.mjpeg_clients = max(0, bound_worker.mjpeg_clients - 1)
                        bound_worker = worker
                        with bound_worker.lock:
                            bound_worker.mjpeg_clients += 1
                    jpeg = None
                    seq = last_seq
                    with worker.lock:
                        if worker.jpeg_seq == last_seq or worker.latest_jpeg is None:
                            worker.lock.wait_for(
                                lambda: (not GLOBAL_SERVER.running) or (not worker.running) or (worker.jpeg_seq != last_seq and worker.latest_jpeg is not None),
                                timeout=0.25,
                            )
                        if worker.running and worker.latest_jpeg is not None and worker.jpeg_seq != last_seq:
                            jpeg = worker.latest_jpeg
                            seq = worker.jpeg_seq
                    if not GLOBAL_SERVER.running:
                        break
                    try:
                        rlist, _, _ = select.select([self.connection], [], [], 0)
                        if rlist:
                            peek = self.connection.recv(1, socket.MSG_PEEK)
                            if not peek:
                                break
                    except Exception:
                        break
                    if jpeg is not None and seq != last_seq:
                        try:
                            self.wfile.write(b"--frame\r\n")
                            self.wfile.write(b"Content-Type: image/jpeg\r\n")
                            self.wfile.write(f"Content-Length: {len(jpeg)}\r\n\r\n".encode('ascii'))
                            self.wfile.write(jpeg)
                            self.wfile.write(b"\r\n")
                            self.wfile.flush()
                            last_seq = seq
                        except Exception:
                            break
            finally:
                if bound_worker is not None:
                    with bound_worker.lock:
                        bound_worker.mjpeg_clients = max(0, bound_worker.mjpeg_clients - 1)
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
            if not is_raw:
                worker._last_mjpeg_ts = time.time()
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

        # Update station details (name, stream, target duration): /api/stations/<id>
        if path.startswith('/api/stations/') and not path.endswith('/zones'):
            parts = [p for p in path.split('/') if p]
            if len(parts) == 3:
                station_id = unquote(parts[2])
                length = int(self.headers.get('Content-Length', 0))
                body = self.rfile.read(length).decode('utf-8') if length > 0 else '{}'
                try:
                    updates = json.loads(body)
                    ok, res = GLOBAL_SERVER.update_station(station_id, updates)
                    status = 200 if ok else (404 if res == "Station not found" else 400)
                    self.send_response(status)
                    self.send_header('Content-Type', 'application/json')
                    self.send_cors()
                    self.end_headers()
                    payload = {'success': ok, 'station': res} if ok else {'success': False, 'error': res}
                    self.wfile.write(json.dumps(payload).encode('utf-8'))
                except Exception as e:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.send_cors()
                    self.end_headers()
                    self.wfile.write(json.dumps({'error': str(e)}).encode('utf-8'))
                return

        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        # Feed Source Toggle API
        if path in ('/api/feed-source', '/feed-source', '/api/feed-source/toggle', '/feed-source/toggle'):
            length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(length).decode('utf-8') if length > 0 else '{}'
            data = json.loads(body) if body else {}
            res = GLOBAL_SERVER.set_feed_mode(data.get('mode'))
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_cors()
            self.end_headers()
            self.wfile.write(json.dumps(res).encode('utf-8'))
            return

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

        if path.startswith('/api/stations/'):
            parts = [p for p in path.split('/') if p]
            if len(parts) == 3:
                station_id = unquote(parts[2])
                ok, msg = GLOBAL_SERVER.delete_station(station_id)
                self.send_response(200 if ok else 404)
                self.send_header('Content-Type', 'application/json')
                self.send_cors()
                self.end_headers()
                self.wfile.write(json.dumps({'success': ok, 'message': msg}).encode('utf-8'))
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
