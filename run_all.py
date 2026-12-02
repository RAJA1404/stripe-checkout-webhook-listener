"""One-command test run: creates temporary random secrets, starts receiver + listener,
runs the 12 cases (run_matrix.py), then stops the servers. Secrets are never saved.
Usage:  python run_all.py
"""
import os, subprocess, sys, time, secrets
from pathlib import Path

BASE = Path(__file__).resolve().parent
env = dict(os.environ,
           WEBHOOK_SECRET=secrets.token_hex(24),
           RECEIVER_TOKEN=secrets.token_hex(24),
           RECEIVER_URL='http://127.0.0.1:8766/notify')

# Fresh state for a clean run (see README: resetting state).
for name in ('receipts.jsonl', 'receiver_fail.flag', 'receiver_timeout.flag'):
    (BASE / name).unlink(missing_ok=True)
for p in BASE.glob('processed_events.sqlite3*'):
    p.unlink()

servers = [subprocess.Popen([sys.executable, s], cwd=BASE, env=env) for s in ('receiver.py', 'listener.py')]
try:
    time.sleep(2)
    code = subprocess.run([sys.executable, 'run_matrix.py'], cwd=BASE, env=env).returncode
finally:
    for s in servers:
        s.terminate()
print('Finished. Open testing_logs.txt and Test_Case_Matrix.csv to see the results.')
sys.exit(code)
