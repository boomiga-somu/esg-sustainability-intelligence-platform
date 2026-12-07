@echo off
REM One-click start on Windows (after the one-time setup in README.md)
if not exist .venv\Scripts\python.exe ( python -m venv .venv && .venv\Scripts\python -m pip install -r requirements.txt )
if not exist samples\ground_truth.json .venv\Scripts\python scripts\generate_samples.py --stress 500
.venv\Scripts\python run.py
