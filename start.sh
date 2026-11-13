#!/usr/bin/env bash
echo "Starting Medanta Hospital - Hand Hygiene & Scrub Station Monitor on http://localhost:8196..."
cd "$(dirname "$0")/backend"
python3 handwash_tracker.py
