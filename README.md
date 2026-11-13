# Medanta Hospital - Hand Hygiene & Scrub Station Monitor

> Automated surgical scrub and hand hygiene compliance monitoring system for hospital operating rooms (OT), intensive care units (ICU), and washbasin stations. Ensures adherence to WHO 20-40 second scrub protocols.

---

## 🚀 Key Features
- YOLO11 person detection for real-time scrub sink occupancy monitoring
- **Dual-zone architecture**: Corridor movement vs Active Washbasin Station zone
- Automated scrub duration timer tracking compliance against the recommended duration
- **Real-time visual HUD**: Green (Compliant Scrub), Amber (Washing in progress), Red (Incomplete/Missed)
- Hourly compliance rate tracking and violation incident snapshot log
- Multi-station support with custom boundary configuration
- Zero-setup bundled web dashboard (runs directly via Python backend)

---

## 🧠 Pre-Installed Models
The repository includes all required pre-trained weights and ONNX model files:
- `backend/models/yolo11n.pt`: Fast lightweight YOLOv11 person detector

---

## 🛠️ Quick Start Guide

### 1. Prerequisites
- **Python**: Version `3.9`, `3.10`, or `3.11` recommended.
- **Hardware**: Compatible with standard CPU. A CUDA-capable NVIDIA GPU is recommended for high-FPS multi-stream processing.
- **Node.js**: *(Optional)* The production UI is **pre-compiled** inside `backend/dist` and served automatically by the Python backend. Node.js is only required if you want to modify the React frontend.

---

### 2. Installation

1. **Clone the repository**:
   ```bash
   git clone https://github.com/Bhavesh-BW/medanta-hospital-handwash-monitor.git
   cd medanta-hospital-handwash-monitor
   ```

2. **Create and activate a virtual environment**:
   - **Windows**:
     ```bash
     python -m venv venv
     venv\Scripts\activate
     ```
   - **Linux / macOS**:
     ```bash
     python3 -m venv venv
     source venv/bin/activate
     ```

3. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

---

### 3. Running the Service

#### Option A: One-Click Launch Script
- **Windows**: Double-click `start.bat` (or run `start.bat` in CMD)
- **Linux / macOS**: Run `./start.sh`

#### Option B: Direct Python Execution
```bash
cd backend
python handwash_tracker.py
```

---

### 4. Accessing the Dashboard

Once started, open your web browser and navigate to:
```
http://localhost:8196
```

---

## ⚙️ Configuration & Customization

The service can be customized using environment variables or directly in the UI:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `TRACKER_BIND` | `0.0.0.0` | Host IP interface to bind the web server |
| `TRACKER_PORT` / `PORT` | `8196` | Port for HTTP API and Web Dashboard |
| `DEVICE` | Auto (`cuda:0` / `cpu`) | Inference device execution provider |

---

## 📁 Repository Structure
```
├── backend/
│   ├── handwash_tracker.py      # Main engine and HTTP server
│   ├── dist/                 # Pre-built production web dashboard
│   ├── models/               # Neural network weights & ONNX models
│   └── requirements.txt      # Python dependencies
├── ui/                       # Frontend source code (React / Vite / Tailwind)
│   ├── src/                  # Components, hooks, and views
│   └── package.json          # Node.js dependencies (for UI development)
├── start.bat                 # Windows one-click launcher
├── start.sh                  # Linux / macOS one-click launcher
├── .gitignore                # Excludes node_modules, temp files & databases
└── README.md                 # Project documentation
```

---

## 🔒 Database & Privacy Notice
Local runtime databases (`*.db`), temporary snapshot photos, and security tokens are excluded from this repository via `.gitignore`. 
When running for the first time, SQLite database tables are automatically initialized with fresh schema structures.
