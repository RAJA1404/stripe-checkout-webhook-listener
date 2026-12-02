"""Local Stripe-format checkout webhook listener (standard library only).

POST /webhook on 127.0.0.1:8765. See reference/API_CONTRACT.md and README.md.
"""
import os, csv, json, hmac, hashlib, time, socket, sqlite3, threading, logging
import urllib.request, urllib.error
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = Path(__file__).resolve().parent
TOLERANCE_SECONDS = 300
FORWARD_TIMEOUT = 2
REFERENCE_CSV = BASE / 'checkout_transactions.csv'
# Durable record of successfully forwarded event IDs. Override with DEDUP_DB.
DEDUP_DB = Path(os.environ.get('DEDUP_DB') or BASE / 'processed_events.sqlite3')
HANDLED_TYPE = 'checkout.session.completed'

log = logging.getLogger('listener')

# ---------------------------------------------------------------- dedup state
_state_lock = threading.Lock()      # guards _event_locks and DB access
_event_locks = {}                   # event_id -> [Lock, refcount]


def _db():
    conn = sqlite3.connect(str(DEDUP_DB), timeout=10)
    conn.execute('CREATE TABLE IF NOT EXISTS processed ('
                 'event_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, completed_at REAL NOT NULL)')
    return conn


def _already_done(event_id):
    with _state_lock:
        conn = _db()
        try:
            return conn.execute('SELECT 1 FROM processed WHERE event_id=?', (event_id,)).fetchone() is not None
        finally:
            conn.close()


def _mark_done(event_id, session_id):
    with _state_lock:
        conn = _db()
        try:
            with conn:  # commit (durable) before we report success
                conn.execute('INSERT OR IGNORE INTO processed VALUES (?,?,?)', (event_id, session_id, time.time()))
        finally:
            conn.close()


class _EventLock:
    """Per-event-ID lock so concurrent deliveries of the same event serialize."""
    def __init__(self, event_id):
        self.event_id = event_id
    def __enter__(self):
        with _state_lock:
            entry = _event_locks.setdefault(self.event_id, [threading.Lock(), 0])
            entry[1] += 1
        entry[0].acquire()
    def __exit__(self, *exc):
        with _state_lock:
            entry = _event_locks[self.event_id]
            entry[0].release()
            entry[1] -= 1
            if entry[1] == 0:
                del _event_locks[self.event_id]


# ----------------------------------------------------------------- signature
def verify_signature(raw, header, secret, now=None):
    """Return (ok, reason). Never includes secret or signature values."""
    if not header:
        return False, 'missing signature'
    timestamp, candidates = None, []
    for part in header.split(','):
        key, sep, value = part.strip().partition('=')
        if not sep:
            continue
        if key == 't':
            timestamp = value
        elif key == 'v1':
            candidates.append(value)
    if not timestamp or not timestamp.isascii() or not timestamp.isdigit() or not candidates:
        return False, 'malformed signature header'
    now = time.time() if now is None else now
    if abs(now - int(timestamp)) > TOLERANCE_SECONDS:
        return False, 'timestamp outside tolerance'
    expected = hmac.new(secret.encode(), timestamp.encode() + b'.' + raw, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, c) for c in candidates):
        return False, 'signature mismatch'
    return True, ''


# ---------------------------------------------------------------- validation
def _nonempty_str(v):
    return isinstance(v, str) and v.strip() != ''


def load_reference():
    with open(REFERENCE_CSV, newline='', encoding='utf-8') as f:
        return {row['session_id']: row for row in csv.DictReader(f)}


def forward(notification):
    """POST the four-field notification. Returns (ok, code, error_message)."""
    body = json.dumps(notification, separators=(',', ':')).encode()
    req = urllib.request.Request(
        os.environ['RECEIVER_URL'], data=body, method='POST',
        headers={'Content-Type': 'application/json',
                 'Authorization': 'Bearer ' + os.environ['RECEIVER_TOKEN']})
    try:
        with urllib.request.urlopen(req, timeout=FORWARD_TIMEOUT) as res:
            res.read()
            if res.status == 200:
                return True, 200, ''
            return False, 502, 'receiver returned HTTP %d' % res.status
    except urllib.error.HTTPError as err:
        return False, 502, 'receiver returned HTTP %d' % err.code
    except (socket.timeout, TimeoutError):
        return False, 504, 'receiver timed out'
    except urllib.error.URLError as err:
        if isinstance(err.reason, (socket.timeout, TimeoutError)):
            return False, 504, 'receiver timed out'
        return False, 502, 'receiver unreachable'
    except OSError:
        return False, 502, 'receiver connection failed'


def process_event(raw, signature):
    # 1. Authenticate the original body BEFORE any JSON parsing.
    ok, reason = verify_signature(raw, signature, os.environ['WEBHOOK_SECRET'])
    if not ok:
        return 401, {'error': 'invalid signature', 'detail': reason}

    # 2. Parse and validate envelope.
    try:
        event = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return 400, {'error': 'malformed JSON'}
    if not isinstance(event, dict):
        return 400, {'error': 'event must be a JSON object'}
    event_id, etype = event.get('id'), event.get('type')
    if not _nonempty_str(event_id):
        return 400, {'error': 'missing or invalid event id'}
    if not _nonempty_str(etype):
        return 400, {'error': 'missing or invalid event type'}

    # 3. Other event types are acknowledged and ignored.
    if etype != HANDLED_TYPE:
        return 200, {'status': 'ignored', 'type': etype}

    data = event.get('data')
    obj = data.get('object') if isinstance(data, dict) else None
    if not isinstance(obj, dict):
        return 400, {'error': 'missing data.object'}
    for field in ('id', 'customer_email', 'currency', 'payment_status'):
        if not _nonempty_str(obj.get(field)):
            return 400, {'error': 'missing or invalid field', 'field': field}
    amount = obj.get('amount_total')
    if type(amount) is not int or amount <= 0:   # bool is rejected too
        return 400, {'error': 'missing or invalid field', 'field': 'amount_total'}

    # 4. Payment status + reconciliation against the reference CSV.
    if obj['payment_status'] != 'paid':
        return 422, {'error': 'payment not completed', 'payment_status': obj['payment_status']}
    try:
        ref = load_reference().get(obj['id'])
    except (OSError, KeyError, csv.Error):
        log.error('reference CSV unavailable')
        return 500, {'error': 'reference data unavailable'}
    if (ref is None or ref['payment_status'] != 'paid'
            or ref['customer_email'] != obj['customer_email']
            or ref['currency'] != obj['currency']
            or not ref['amount_total'].isdigit() or int(ref['amount_total']) != amount):
        return 422, {'error': 'reference mismatch', 'session_id': obj['id']}

    notification = {'session_id': obj['id'], 'customer_email': obj['customer_email'],
                    'amount_total': amount, 'currency': obj['currency']}

    # 5. Duplicate protection + forwarding, serialized per event ID.
    with _EventLock(event_id):
        if _already_done(event_id):
            return 200, {'status': 'duplicate', 'event_id': event_id}
        sent, code, msg = forward(notification)
        if not sent:
            # Not marked complete: provider retries are eligible.
            return code, {'error': 'forwarding failed', 'detail': msg}
        _mark_done(event_id, obj['id'])
    return 200, {'status': 'forwarded', 'event_id': event_id}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != '/webhook':
            code, result = 404, {'error': 'route'}
        else:
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 65536:
                    raise ValueError()
                code, result = process_event(self.rfile.read(size), self.headers.get('Stripe-Signature', ''))
            except ValueError:
                code, result = 400, {'error': 'body length'}
            except NotImplementedError:
                code, result = 501, {'error': 'integration unfinished'}
            except Exception:
                log.exception('unexpected error')   # no secrets are ever in scope of the message
                code, result = 500, {'error': 'internal error'}
        data = json.dumps(result).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == '__main__':
    if not all(os.environ.get(k) for k in ('WEBHOOK_SECRET', 'RECEIVER_TOKEN', 'RECEIVER_URL')):
        raise SystemExit('Configure environment first')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    ThreadingHTTPServer(('127.0.0.1', 8765), Handler).serve_forever()
