"""Run the 12 matrix cases in order (then the optional retry regression) and record evidence.

Usage (servers already running, fresh receipts.jsonl and dedup DB, env vars set):
    python run_matrix.py
Writes testing_logs.txt and fills Test_Case_Matrix.csv. Secrets are never printed.
"""
import csv, json, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
MATRIX = BASE / 'Test_Case_Matrix.csv'
RECEIPTS = BASE / 'receipts.jsonl'
LOG = BASE / 'testing_logs.txt'


def receipts():
    if not RECEIPTS.exists():
        return []
    return [l for l in RECEIPTS.read_text(encoding='utf-8').splitlines() if l.strip()]


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def run(case, extra=()):
    before = receipts()
    out = subprocess.run([sys.executable, 'sign_and_send.py', case, *extra], cwd=BASE,
                         capture_output=True, text=True, timeout=30)
    after = receipts()
    rec = json.loads(out.stdout.strip().splitlines()[-1])
    return rec, after[len(before):], len(after) - len(before)


def main():
    if receipts():
        raise SystemExit('receipts.jsonl is not empty: reset state first')
    rows = list(csv.DictReader(open(MATRIX, newline='', encoding='utf-8')))
    fields = list(rows[0].keys())
    log = ['# testing_logs.txt - actual run output (local fixtures only; no live Stripe payments)',
           '# Run started ' + iso(time.time()),
           '# Secrets/tokens are not printed by any tool and are not present in this file.', '']
    passed = 0
    for row in rows:
        rec, new, delta = run(row['Case'])
        body = json.loads(rec['body'])
        ok = rec['http_status'] == int(row['Expected HTTP']) and delta == int(row['Expected new receipts'])
        row.update({'Actual HTTP': str(rec['http_status']), 'Actual receipt delta': str(delta),
                    'Timestamp': iso(rec['timestamp']), 'Result': 'PASS' if ok else 'FAIL',
                    'Evidence': 'testing_logs.txt section [%s]' % row['Case']})
        passed += ok
        log += ['[%s]' % row['Case'], '  command : ' + row['Command'],
                '  time    : ' + iso(rec['timestamp']),
                '  request : POST http://127.0.0.1:8765/webhook (Stripe-Signature header redacted)',
                '  response: HTTP %d %s' % (rec['http_status'], json.dumps(body)),
                '  expected: HTTP %s, new receipts %s' % (row['Expected HTTP'], row['Expected new receipts']),
                '  receipts.jsonl delta: %d' % delta]
        for n in new:
            log.append('  receipt : ' + n)
        log += ['  result  : ' + row['Result'], '']
    with open(MATRIX, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader(); w.writerows(rows)
    log += ['# Summary: %d/%d cases passed' % (passed, len(rows)), '',
            '# ---- Optional retry regression (run after the 12 cases) ----']
    time.sleep(6)  # contract: wait five seconds after the timeout case
    for case in ('receiver_failure', 'timeout'):
        rec, new, delta = run(case, ('--retry',))
        log += ['[retry:%s]' % case, '  command : python sign_and_send.py %s --retry' % case,
                '  time    : ' + iso(rec['timestamp']),
                '  response: HTTP %d %s' % (rec['http_status'], rec['body']),
                '  receipts.jsonl delta: %d' % delta]
        for n in new:
            log.append('  receipt : ' + n)
        log += ['  expected: HTTP 200 and 1 new receipt (failed event was not marked completed)',
                '  result  : ' + ('PASS' if rec['http_status'] == 200 and delta == 1 else 'FAIL'), '']
    LOG.write_text('\n'.join(log) + '\n', encoding='utf-8')
    print('%d/%d passed' % (passed, len(rows)))


if __name__ == '__main__':
    main()
