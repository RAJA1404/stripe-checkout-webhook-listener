"""Supplementary checks: duplicate after restart, and concurrent delivery of one event.
Usage: python extra_tests.py restart | concurrent   (servers running; env vars set)"""
import os, sys, json, hmac, hashlib, time, threading, urllib.request, urllib.error
from pathlib import Path
BASE = Path(__file__).resolve().parent

def post(event):
    raw = json.dumps(event, separators=(',', ':')).encode(); ts = str(int(time.time()))
    sig = hmac.new(os.environ['WEBHOOK_SECRET'].encode(), ts.encode() + b'.' + raw, hashlib.sha256).hexdigest()
    req = urllib.request.Request('http://127.0.0.1:8765/webhook', data=raw, headers={'Stripe-Signature': 't=%s,v1=%s' % (ts, sig)})
    try:
        with urllib.request.urlopen(req, timeout=10) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read())

def receipts():
    p = BASE / 'receipts.jsonl'
    return len(p.read_text().splitlines()) if p.exists() else 0

mode = sys.argv[1]
if mode == 'restart':      # evt_local_001 was forwarded before the listener was restarted
    ev = json.loads((BASE / 'events' / 'event1.json').read_text()); b = receipts()
    print(json.dumps({'case': 'restart-duplicate', 'result': post(ev), 'receipt_delta': receipts() - b}))
else:
    ev = json.loads((BASE / 'events' / 'event2.json').read_text()); ev['id'] = 'evt_local_002_concurrent'
    b, out = receipts(), []
    ts = [threading.Thread(target=lambda: out.append(post(ev))) for _ in range(10)]
    [t.start() for t in ts]; [t.join() for t in ts]
    st = sorted(s['status'] for _, s in out)
    print(json.dumps({'case': 'concurrent-x10', 'http': sorted({c for c, _ in out}), 'statuses': {k: st.count(k) for k in set(st)}, 'receipt_delta': receipts() - b}))
