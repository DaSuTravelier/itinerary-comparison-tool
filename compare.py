#!/usr/bin/env python3
"""
Flixbus Itinerary Comparison Tool
Compares TC (FLIXBUSF) and 12go (FLIXBUSX) data from the itinerary search API.
Generates an interactive HTML report with side-by-side diff view.
"""

import json
import urllib.request
import urllib.parse
import urllib.error
import webbrowser
import os
import sys
import ssl
import time
import signal
import subprocess
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler

# ═══════════════════════════════════════════════════════════════════════════════
# CONFIGURATION
# ═══════════════════════════════════════════════════════════════════════════════

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(SCRIPT_DIR, "config.json")
LOG_PATH = os.path.join(SCRIPT_DIR, "api_responses.log")
REPORT_PATH = os.path.join(SCRIPT_DIR, "comparison_report.html")

API_URL = "https://api.travelier.com/v1/tc_automation/itineraries"
API_KEY = None  # Populated by load_config()

TC_PREFIX = "FLIXBUSF"
X_PREFIX = "FLIXBUSX"
NORM_PREFIX = "FLIXBUS_"
XGO_ID_MARKER = "xKB2TLpL"


def _itinerary_detail_headers():
    return {
        "x-api-key": API_KEY,
        "Content-Type": "application/json",
        "x-correlation-id": "coorelationid-from-client",
        "x-travelier-version": "2023-07-01",
    }


BOOKINGS_URL = "https://api.travelier.com/v1/tc_automation/bookings"


def _booking_headers():
    return {
        "x-api-key": API_KEY,
        "Content-Type": "application/json",
        "x-travelier-version": "2023-07-01",
    }


SERVER_PORT = 8787


def _kill_port(port):
    try:
        result = subprocess.run(
            ["lsof", "-ti", f":{port}"], capture_output=True, text=True
        )
        pids = result.stdout.strip().split()
        for pid in pids:
            if pid:
                os.kill(int(pid), signal.SIGKILL)
                print(f"  Killed old process on port {port} (PID {pid})")
        if pids and pids[0]:
            time.sleep(0.5)
    except Exception:
        pass


def load_config():
    global API_KEY
    with open(CONFIG_PATH, "r") as f:
        config = json.load(f)
    api_key = config.get("api_key")
    if not api_key:
        raise ValueError(
            "'api_key' missing from config.json. Add your Travelier API key under the 'api_key' field."
        )
    API_KEY = api_key
    return config

# ═══════════════════════════════════════════════════════════════════════════════
# LOGGING — raw API responses written to api_responses.log
# ═══════════════════════════════════════════════════════════════════════════════

def init_log():
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        f.write(f"=== API Response Log — {datetime.now().isoformat()} ===\n\n")


def log_response(label, url, data, request_body=None):
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(f"{'=' * 80}\n")
        f.write(f"  {label}\n")
        f.write(f"  URL: {url}\n")
        f.write(f"{'=' * 80}\n")
        if request_body is not None:
            f.write("── REQUEST BODY ──\n")
            f.write(json.dumps(request_body, indent=2, default=str, ensure_ascii=False))
            f.write("\n\n── RESPONSE ──\n")
        f.write(json.dumps(data, indent=2, default=str, ensure_ascii=False))
        f.write("\n\n")
    print(f"    [logged to api_responses.log]")

# ═══════════════════════════════════════════════════════════════════════════════
# API
# ═══════════════════════════════════════════════════════════════════════════════

def _api_call(req, timeout=30):
    try:
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return json.loads(resp.read().decode())
    except ssl.SSLError:
        ctx = ssl._create_unverified_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return json.loads(resp.read().decode())


def fetch_search(params):
    query = urllib.parse.urlencode(params)
    url = f"{API_URL}?{query}"
    req = urllib.request.Request(url, headers={
        "x-api-key": API_KEY,
        "x-api-use-new-si-in-search-engine": "true",
    })
    print(f"  URL: {url}")
    data = _api_call(req)
    log_response("SEARCH RESPONSE", url, data)
    return data


def fetch_itinerary_detail(itinerary_id, label=""):
    url = f"{API_URL}/{itinerary_id}"
    req = urllib.request.Request(url, headers=_itinerary_detail_headers())
    data = _api_call(req)
    log_response(f"DETAIL: {label} — id={itinerary_id[:70]}...", url, data)
    return data


def _api_call_safe(req, timeout=30):
    try:
        return _api_call(req, timeout=timeout), None
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return json.loads(body), f"HTTP {e.code}"
        except json.JSONDecodeError:
            return {"error": body, "status_code": e.code}, f"HTTP {e.code}"
    except Exception as e:
        return {"error": str(e)}, str(e)


def make_booking(booking_token, seat_id, booking_data_template):
    body = {
        "booking_token": booking_token,
        "booking_data": {
            **booking_data_template,
            "seat_selection": [seat_id],
        },
    }
    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        BOOKINGS_URL, data=payload, headers=_booking_headers(), method="POST"
    )
    resp, err = _api_call_safe(req)
    return resp, err, body

# ═══════════════════════════════════════════════════════════════════════════════
# NORMALIZATION & MATCHING
# ═══════════════════════════════════════════════════════════════════════════════

def norm_str(s):
    if isinstance(s, str):
        return s.replace(TC_PREFIX, NORM_PREFIX).replace(X_PREFIX, NORM_PREFIX)
    return s


def deep_norm(obj):
    if isinstance(obj, str):
        return norm_str(obj)
    if isinstance(obj, dict):
        return {k: deep_norm(v) for k, v in obj.items()}
    if isinstance(obj, list):
        items = [deep_norm(x) for x in obj]
        try:
            items.sort(key=lambda x: json.dumps(x, sort_keys=True, default=str))
        except TypeError:
            pass
        return items
    return obj


def source_of(val):
    s = str(val)
    if TC_PREFIX in s:
        return "tc"
    if X_PREFIX in s:
        return "12go"
    return None


def split_by_source(items, id_field="id"):
    tc, xgo = [], []
    for item in items:
        s = source_of(item.get(id_field, ""))
        if s == "tc":
            tc.append(item)
        elif s == "12go":
            xgo.append(item)
    return tc, xgo


def split_itineraries_by_source(itineraries):
    tc, xgo = [], []
    for it in itineraries:
        segs = it.get("departure_segments", [])
        if not segs:
            continue
        s = source_of(segs[0])
        if s == "tc":
            tc.append(it)
        elif s == "12go":
            xgo.append(it)
    return tc, xgo


def match_by_id(item):
    return norm_str(item.get("id", ""))


def match_by_departure_segments(item):
    return "|".join(sorted(norm_str(s) for s in item.get("departure_segments", [])))


def pair_items(tc_list, xgo_list, key_fn):
    xgo_idx = {}
    for i, item in enumerate(xgo_list):
        xgo_idx.setdefault(key_fn(item), []).append(i)

    pairs, unmatched_tc, used = [], [], set()
    for tc in tc_list:
        k = key_fn(tc)
        if k in xgo_idx and xgo_idx[k]:
            i = xgo_idx[k].pop(0)
            used.add(i)
            pairs.append((tc, xgo_list[i]))
        else:
            unmatched_tc.append(tc)

    unmatched_xgo = [xgo_list[i] for i in range(len(xgo_list)) if i not in used]
    return pairs, unmatched_tc, unmatched_xgo

# ═══════════════════════════════════════════════════════════════════════════════
# ITINERARY ID DECODER (TLV cipher used across integrations)
# ═══════════════════════════════════════════════════════════════════════════════

import re

_CYPHER_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-:"
_CYPHER_KEY = 547
_CYPHER_INDEX = {c: i for i, c in enumerate(_CYPHER_CHARS)}


def _cypher(text, key):
    n = len(_CYPHER_CHARS)
    return "".join(
        _CYPHER_CHARS[(_CYPHER_INDEX[ch] + key) % n] if ch in _CYPHER_INDEX else ch
        for ch in text
    )


def decode_itinerary_id(coded):
    return _cypher(urllib.parse.unquote(coded), -_CYPHER_KEY)


def parse_tlv(decoded):
    components = {}
    i = 0
    while i + 4 <= len(decoded):
        tag = decoded[i:i + 2]
        try:
            val_len = int(decoded[i + 2:i + 4])
        except ValueError:
            break
        if i + 4 + val_len > len(decoded):
            break
        components[tag] = decoded[i + 4:i + 4 + val_len]
        i += 4 + val_len
    return components


def get_itinerary_integration(itin_id):
    try:
        return parse_tlv(decode_itinerary_id(itin_id)).get("03", "").lower()
    except Exception:
        return ""


# ═══════════════════════════════════════════════════════════════════════════════
# ROUTE-BASED MATCHING (Deonibus and other non-prefix integrations)
# ═══════════════════════════════════════════════════════════════════════════════

_SEG_ID_RE = re.compile(
    r'^([^-]+)-([^-]+)-([^-]+)-'
    r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})-'
    r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})-(.+)$'
)


def segment_route_key(seg):
    return f"{seg['from_station']}-{seg['to_station']}-{seg['departure_time']}-{seg['arrival_time']}"


def seg_id_route_key(seg_id_str):
    m = _SEG_ID_RE.match(seg_id_str)
    if not m:
        return seg_id_str
    return f"{m.group(2)}-{m.group(3)}-{m.group(4)}-{m.group(5)}"


def itin_dep_seg_route_key(itin):
    keys = [seg_id_route_key(sid) for sid in itin.get("departure_segments", [])]
    return "|".join(sorted(keys))


def detect_carrier_sources(itineraries, segments):
    seg_lookup = {s["id"]: s for s in segments}
    tc_carriers, xgo_carriers = set(), set()
    for itin in itineraries:
        is_xgo = get_itinerary_integration(itin.get("id", "")) == "onetwogo"
        for sid in itin.get("departure_segments", []):
            seg = seg_lookup.get(sid)
            if seg:
                c = seg.get("operating_carrier_id", "")
                if c:
                    (xgo_carriers if is_xgo else tc_carriers).add(c)
    return tc_carriers, xgo_carriers, seg_lookup


def build_carrier_pairs(tc_segs, xgo_segs):
    tc_by_route = {}
    for s in tc_segs:
        tc_by_route.setdefault(segment_route_key(s), set()).add(
            s.get("operating_carrier_id", "")
        )
    xgo_by_route = {}
    for s in xgo_segs:
        xgo_by_route.setdefault(segment_route_key(s), set()).add(
            s.get("operating_carrier_id", "")
        )
    pairs = {}
    for rk in tc_by_route:
        if rk in xgo_by_route:
            for tc_c in tc_by_route[rk]:
                for xgo_c in xgo_by_route[rk]:
                    pairs.setdefault(tc_c, xgo_c)
    return pairs

# ═══════════════════════════════════════════════════════════════════════════════
# DIFF ENGINE
# ═══════════════════════════════════════════════════════════════════════════════

def compute_diffs(a, b):
    diffs = []
    _diff(a, b, "", diffs)
    return diffs


def _diff(a, b, path, diffs):
    an, bn = deep_norm(a), deep_norm(b)
    if an == bn:
        return

    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            p = f"{path}.{k}" if path else k
            if k not in a:
                diffs.append({"path": p, "tc": None, "12go": b[k], "type": "missing_in_tc"})
            elif k not in b:
                diffs.append({"path": p, "tc": a[k], "12go": None, "type": "missing_in_12go"})
            else:
                _diff(a[k], b[k], p, diffs)
    elif isinstance(a, list) and isinstance(b, list):
        _diff_lists(a, b, path, diffs)
    else:
        diffs.append({"path": path or "root", "tc": a, "12go": b, "type": "value_diff"})


def _diff_lists(a_list, b_list, path, diffs):
    _nk = lambda x: json.dumps(deep_norm(x), sort_keys=True, default=str)

    b_pool = {}
    for item in b_list:
        key = _nk(item)
        b_pool.setdefault(key, []).append(item)

    unmatched_a = []
    for item in a_list:
        key = _nk(item)
        if key in b_pool and b_pool[key]:
            b_pool[key].pop(0)
        else:
            unmatched_a.append(item)

    unmatched_b = []
    for items in b_pool.values():
        unmatched_b.extend(items)

    if not unmatched_a and not unmatched_b:
        return

    # Identifier fields tried in priority order when full-value match fails
    ID_FIELDS = ["id", "const", "seat_id"]

    def find_identifier(obj):
        if not isinstance(obj, dict):
            return None, None
        for field in ID_FIELDS:
            if field in obj:
                return field, norm_str(str(obj[field]))
        return None, None

    # Pass 1: match by known identifier field (id, const, seat_id, ...)
    paired, no_id_a, b_used = [], [], set()
    for a_item in unmatched_a:
        field, a_key = find_identifier(a_item)
        if field is not None:
            found = False
            for j, b_item in enumerate(unmatched_b):
                if j not in b_used:
                    _, b_key = find_identifier(b_item)
                    if b_key == a_key:
                        paired.append((a_item, b_item, f"{field}={a_key}"))
                        b_used.add(j)
                        found = True
                        break
            if not found:
                no_id_a.append(a_item)
        else:
            no_id_a.append(a_item)

    no_id_b = [unmatched_b[j] for j in range(len(unmatched_b)) if j not in b_used]

    # Pass 2: items with no identifier — match positionally (last resort)
    positional_pairs = list(zip(no_id_a, no_id_b))
    remaining_a = no_id_a[len(positional_pairs):]
    remaining_b = no_id_b[len(positional_pairs):]

    for a_item, b_item, label in paired:
        _diff(a_item, b_item, f"{path}[{label}]", diffs)

    for i, (a_item, b_item) in enumerate(positional_pairs):
        _diff(a_item, b_item, f"{path}[{i}]", diffs)

    for item in remaining_a:
        diffs.append({"path": path, "tc": item, "12go": None, "type": "extra_in_tc"})
    for item in remaining_b:
        diffs.append({"path": path, "tc": None, "12go": item, "type": "extra_in_12go"})

# ═══════════════════════════════════════════════════════════════════════════════
# LOCAL SERVER — serves report + handles /api/reserve
# ═══════════════════════════════════════════════════════════════════════════════

class ReportServer(BaseHTTPRequestHandler):
    booking_data = {}

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            with open(REPORT_PATH, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path == "/api/reserve":
            self._handle_reserve()
        else:
            self.send_error(404)

    def _handle_reserve(self):
        content_len = int(self.headers.get("Content-Length", 0))
        req_body = json.loads(self.rfile.read(content_len))

        tc_token = req_body["tc_token"]
        xgo_token = req_body["xgo_token"]
        tc_seat = req_body["tc_seat"]
        xgo_seat = req_body["xgo_seat"]

        print(f"\n  Booking TC (seat: {tc_seat})...")
        tc_resp, tc_err, tc_req_body = make_booking(tc_token, tc_seat, self.__class__.booking_data)
        log_response(f"BOOKING TC — seat={tc_seat}", BOOKINGS_URL, tc_resp, request_body=tc_req_body)
        if tc_err:
            print(f"    ⚠ TC booking error: {tc_err}")
        else:
            print(f"    ✓ TC booking OK")

        print(f"  Waiting 2 seconds...")
        time.sleep(2)

        print(f"  Booking 12go (seat: {xgo_seat})...")
        xgo_resp, xgo_err, xgo_req_body = make_booking(xgo_token, xgo_seat, self.__class__.booking_data)
        log_response(f"BOOKING 12go — seat={xgo_seat}", BOOKINGS_URL, xgo_resp, request_body=xgo_req_body)
        if xgo_err:
            print(f"    ⚠ 12go booking error: {xgo_err}")
        else:
            print(f"    ✓ 12go booking OK")

        diffs = compute_diffs(tc_resp, xgo_resp)
        print(f"  Booking comparison: {len(diffs)} differences")

        result = {
            "tc": tc_resp,
            "xgo": xgo_resp,
            "diffs": [
                {"path": d["path"], "tc": d["tc"], "12go": d["12go"], "type": d["type"]}
                for d in diffs
            ],
            "tc_seat": tc_seat,
            "xgo_seat": xgo_seat,
            "tc_error": tc_err,
            "xgo_error": xgo_err,
        }

        resp_bytes = json.dumps(result, default=str, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp_bytes)))
        self.end_headers()
        self.wfile.write(resp_bytes)

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def log_message(self, format, *args):
        pass


# ═══════════════════════════════════════════════════════════════════════════════
# HTML REPORT
# ═══════════════════════════════════════════════════════════════════════════════

HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Comparison Report</title>
<style>
:root {
  --bg: #0f172a; --surface: #1e293b; --surface2: #334155; --border: #475569;
  --text: #e2e8f0; --dim: #94a3b8; --accent: #3b82f6; --green: #22c55e;
  --red: #ef4444; --orange: #f97316; --yellow: #eab308; --purple: #a855f7;
  --mono: 'SF Mono','Fira Code','JetBrains Mono','Cascadia Code',monospace;
  --sans: -apple-system,BlinkMacSystemFont,'Segoe UI',system-ui,sans-serif;
}
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:var(--sans);background:var(--bg);color:var(--text);line-height:1.6}

.header{background:linear-gradient(135deg,#1e293b,#0f172a);border-bottom:1px solid var(--surface2);padding:24px 32px}
.header h1{font-size:22px;font-weight:700;letter-spacing:-0.3px}
.header .meta{color:var(--dim);font-size:13px;margin-top:6px}
.header .meta span{color:var(--accent);font-weight:500}

.stats{display:flex;gap:12px;padding:16px 32px;background:var(--surface);border-bottom:1px solid var(--surface2);flex-wrap:wrap}
.stat{display:flex;align-items:center;gap:8px;padding:8px 16px;background:var(--bg);border-radius:8px;font-size:13px}
.stat .v{font-weight:700;font-size:18px}
.stat.green .v{color:var(--green)} .stat.red .v{color:var(--red)}
.stat.orange .v{color:var(--orange)} .stat.blue .v{color:var(--accent)}

.step-tabs{display:flex;padding:0 32px;background:var(--bg);border-bottom:2px solid var(--surface2)}
.step-tab{padding:14px 28px;cursor:pointer;font-size:15px;font-weight:600;color:var(--dim);border-bottom:3px solid transparent;transition:all .2s;user-select:none;margin-bottom:-2px}
.step-tab:hover{color:var(--text)} .step-tab.active{color:var(--accent);border-bottom-color:var(--accent)}
.step-panel{display:none} .step-panel.active{display:block}

.tabs{display:flex;padding:0 32px;background:var(--surface);border-bottom:1px solid var(--surface2)}
.tab{padding:12px 24px;cursor:pointer;font-size:14px;font-weight:500;color:var(--dim);border-bottom:2px solid transparent;transition:all .2s;user-select:none}
.tab:hover{color:var(--text)} .tab.active{color:var(--accent);border-bottom-color:var(--accent)}
.badge{display:inline-block;padding:2px 8px;border-radius:10px;font-size:11px;font-weight:600;margin-left:6px}
.badge.diff{background:rgba(239,68,68,.2);color:var(--red)} .badge.match{background:rgba(34,197,94,.2);color:var(--green)}
.badge.warn{background:rgba(249,115,22,.2);color:var(--orange)}

.content{padding:24px 32px}
.tab-panel{display:none} .tab-panel.active{display:block}

.controls{display:flex;gap:8px;margin-bottom:16px;flex-wrap:wrap}
.fbtn{padding:6px 14px;background:var(--bg);border:1px solid var(--surface2);border-radius:6px;color:var(--dim);font-size:12px;cursor:pointer;font-family:var(--sans);transition:all .15s}
.fbtn:hover{border-color:var(--accent);color:var(--text)} .fbtn.on{background:var(--accent);color:#fff;border-color:var(--accent)}

.card{background:var(--surface);border-radius:10px;margin-bottom:12px;border:1px solid var(--surface2);overflow:hidden}
.card-head{display:flex;align-items:center;justify-content:space-between;padding:14px 20px;cursor:pointer;user-select:none;transition:background .15s}
.card-head:hover{background:rgba(255,255,255,.02)}
.card-left{display:flex;align-items:center;gap:8px;min-width:0;flex:1}
.arrow{transition:transform .2s;color:var(--dim);font-size:11px;flex-shrink:0}
.seg-ids{display:flex;flex-direction:column;gap:3px;min-width:0}
.seg-id{font-family:var(--mono);font-size:11px;cursor:pointer;padding:2px 6px;border-radius:4px;transition:background .15s;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.seg-id:hover{background:rgba(255,255,255,.08)}
.seg-id.tc{color:#f87171} .seg-id.xg{color:#60a5fa}
.seg-id .copied{font-size:10px;color:var(--green);margin-left:4px;opacity:0;transition:opacity .2s}
.seg-id.just-copied .copied{opacity:1}
.card-right{display:flex;align-items:center;gap:8px;flex-shrink:0}
.status{padding:4px 12px;border-radius:6px;font-size:11px;font-weight:600;flex-shrink:0}
.status.match{background:rgba(34,197,94,.12);color:var(--green)} .status.diff{background:rgba(239,68,68,.12);color:var(--red)}

.reserve-btn{padding:6px 16px;background:linear-gradient(135deg,#7c3aed,#6d28d9);border:none;border-radius:6px;color:#fff;font-size:12px;font-weight:600;cursor:pointer;font-family:var(--sans);transition:all .15s;white-space:nowrap}
.reserve-btn:hover{background:linear-gradient(135deg,#8b5cf6,#7c3aed);transform:translateY(-1px);box-shadow:0 2px 8px rgba(124,58,237,.3)}
.reserve-btn:disabled{opacity:.6;cursor:not-allowed;transform:none;box-shadow:none}
.reserve-btn.done{background:var(--green)} .reserve-btn.fail{background:var(--red)}

.booking-section{margin-top:20px;padding-top:20px;border-top:2px solid var(--purple)}
.booking-section h3{font-size:14px;color:var(--purple);margin-bottom:12px;display:flex;align-items:center;gap:8px}
.booking-section .errors{padding:10px 14px;background:rgba(239,68,68,.08);border-radius:6px;margin-bottom:12px;font-size:12px;color:var(--red);font-family:var(--mono)}

.card-body{display:none;padding:0 20px 20px}
.card.open .card-body{display:block}
.card.open .arrow{transform:rotate(90deg)}

table.dtable{width:100%;border-collapse:collapse;font-size:13px;margin-bottom:16px}
.dtable th{text-align:left;padding:8px 12px;background:var(--bg);color:var(--dim);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.5px}
.dtable td{padding:8px 12px;border-top:1px solid var(--surface2);vertical-align:top}
.dtable .p{font-family:var(--mono);color:var(--accent);font-size:12px;white-space:nowrap}
.dtable .v{font-family:var(--mono);font-size:12px;max-width:420px;overflow-wrap:break-word;white-space:pre-wrap}
.dtable .v.tc{background:rgba(239,68,68,.06)} .dtable .v.xg{background:rgba(59,130,246,.06)}
.dtable .missing{color:var(--dim);font-style:italic}

.panels{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.panel{background:var(--bg);border-radius:8px;overflow:hidden;border:1px solid var(--surface2)}
.panel-hd{padding:6px 14px;font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.5px}
.panel-hd.tc{background:rgba(239,68,68,.08);color:var(--red)} .panel-hd.xg{background:rgba(59,130,246,.08);color:var(--accent)}
.panel-body{padding:14px;overflow:auto;font-family:var(--mono);font-size:12px;line-height:1.65;max-height:520px}

.jk{color:#7dd3fc} .js{color:#86efac} .jn{color:#fcd34d} .jb{color:#c084fc} .jnull{color:#64748b}
.jdiff{background:rgba(239,68,68,.1);display:inline;border-left:3px solid var(--red);padding-left:6px;margin-left:-9px}
.jfold{cursor:pointer;user-select:none}
.jfold>.jarrow{display:inline-block;width:1em;text-align:center;color:#64748b;transition:transform .15s}
.jfold>.jarrow:hover{color:#7dd3fc}
.jfold.collapsed>.jarrow{transform:rotate(-90deg)}
.jfold.collapsed>.jcontent{display:none}
.jfold.collapsed>.jpreview{display:inline;color:#64748b}

.unmatched{margin-top:20px;padding:16px;background:var(--surface);border-radius:8px;border-left:3px solid var(--orange)}
.unmatched h3{font-size:14px;color:var(--orange);margin-bottom:8px}
.unmatched pre{font-family:var(--mono);font-size:12px;line-height:1.6;overflow-x:auto;color:var(--dim);max-height:300px;overflow-y:auto}

.toggle-json{display:inline-flex;align-items:center;gap:6px;padding:5px 12px;background:var(--bg);border:1px solid var(--surface2);border-radius:6px;color:var(--dim);font-size:12px;cursor:pointer;font-family:var(--sans);margin-bottom:12px}
.toggle-json:hover{border-color:var(--accent);color:var(--text)}

::-webkit-scrollbar{width:6px;height:6px} ::-webkit-scrollbar-track{background:transparent} ::-webkit-scrollbar-thumb{background:var(--surface2);border-radius:3px}

@media(max-width:900px){.panels{grid-template-columns:1fr}.content{padding:16px}}
</style>
</head>
<body>

<div class="header">
  <h1 id="reportTitle"></h1>
  <div class="meta" id="meta"></div>
</div>
<div class="step-tabs" id="stepTabs"></div>
<div class="step-panel active" data-step="search" id="searchPanel">
  <div class="stats" id="searchStats"></div>
  <div class="tabs" id="searchTabs"></div>
  <div class="content" id="searchContent"></div>
</div>
<div class="step-panel" data-step="detail" id="detailPanel">
  <div class="stats" id="detailStats"></div>
  <div class="content" id="detailContent"></div>
</div>

<script>
const DATA = /*__DATA__*/null;
const PARAMS = /*__PARAMS__*/null;

const esc = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
const cap = s => s.charAt(0).toUpperCase()+s.slice(1);

function copyText(el, text){
  navigator.clipboard.writeText(text);
  el.classList.add('just-copied');
  setTimeout(()=>el.classList.remove('just-copied'), 1500);
}

let _foldId=0;

document.getElementById('reportTitle').textContent = PARAMS.title || 'Itinerary Comparison';
document.title = PARAMS.title || 'Comparison Report';
const TC_LABEL = PARAMS.tc_label || 'TC';
const XGO_LABEL = PARAMS.xgo_label || '12go';
document.getElementById('meta').innerHTML =
  `Route: <span>${esc(PARAMS.departures)}</span> → <span>${esc(PARAMS.arrivals)}</span> &nbsp;|&nbsp; `+
  `Date: <span>${esc(PARAMS.departure_date)}</span> &nbsp;|&nbsp; `+
  `Generated: <span>__TIMESTAMP__</span>`;

const SEARCH = DATA.search;
const DETAIL = DATA.detail;
const COUNTS = SEARCH.counts || {};

function switchStep(step){
  document.querySelectorAll('.step-tab').forEach(t=>t.classList.toggle('active',t.dataset.step===step));
  document.querySelectorAll('.step-panel').forEach(p=>p.classList.toggle('active',p.dataset.step===step));
}

(function(){
  const el=document.getElementById('stepTabs');
  [{id:'search',label:'Search Results'},{id:'detail',label:'Get Itinerary'}].forEach((s,i)=>{
    const t=document.createElement('div');
    t.className='step-tab'+(i===0?' active':'');
    t.dataset.step=s.id;
    t.textContent=s.label;
    t.onclick=()=>switchStep(s.id);
    el.appendChild(t);
  });
})();

function buildStats(container, dataObj, cats, showCounts){
  let totalPairs=0,totalMatch=0,totalDiffs=0,totalUnmatched=0;
  for(const cat of cats){
    const d=dataObj[cat];
    totalPairs+=d.pairs.length;
    totalMatch+=d.pairs.filter(p=>!p.diffs.length).length;
    totalDiffs+=d.pairs.filter(p=>p.diffs.length>0).length;
    totalUnmatched+=d.unmatched_tc.length+d.unmatched_12go.length;
  }
  let html=`<div class="stat blue"><span class="v">${totalPairs}</span> Matched Pairs</div>`+
    `<div class="stat green"><span class="v">${totalMatch}</span> Perfect Matches</div>`+
    `<div class="stat red"><span class="v">${totalDiffs}</span> With Differences</div>`+
    (totalUnmatched?`<div class="stat orange"><span class="v">${totalUnmatched}</span> Unmatched</div>`:'');
  if(showCounts){
    html+=`<div class="stat" style="margin-left:auto"><span class="v" style="color:var(--red)">${COUNTS.tc_itineraries}</span> ${esc(TC_LABEL)} itineraries</div>`+
      `<div class="stat"><span class="v" style="color:var(--accent)">${COUNTS.xgo_itineraries}</span> ${esc(XGO_LABEL)} itineraries</div>`;
  }
  container.innerHTML=html;
}

buildStats(document.getElementById('searchStats'),SEARCH,['vehicles','segments','itineraries'],true);
buildStats(document.getElementById('detailStats'),DETAIL,['itineraries'],false);

function buildUnmatched(items, label){
  if(!items.length) return '';
  const ids = items.map(it => it.id || JSON.stringify(it));
  let h=`<div class="unmatched"><h3>⚠ ${items.length} ${esc(label)}-only item${items.length>1?'s':''} (no match)</h3>`;
  h+=`<div style="display:flex;flex-direction:column;gap:4px;margin-top:8px">`;
  ids.forEach(id=>{
    h+=`<span class="seg-id" onclick="copyText(this,'${esc(id)}')" title="Click to copy" style="font-family:var(--mono);font-size:12px;color:var(--dim);cursor:pointer;padding:3px 8px;border-radius:4px;background:var(--bg)">${esc(id)}<span class="copied">copied!</span></span>`;
  });
  h+=`</div></div>`;
  return h;
}

function buildPairCards(d, cat, prefix, showReserve){
  const dc=d.pairs.filter(p=>p.diffs.length>0).length;
  const mc=d.pairs.length-dc;
  let h=`<div class="controls">`+
    `<button class="fbtn on" data-f="all" onclick="filt('${prefix}_${cat}',this,'all')">All (${d.pairs.length})</button>`+
    `<button class="fbtn" data-f="diff" onclick="filt('${prefix}_${cat}',this,'diff')">Differences (${dc})</button>`+
    `<button class="fbtn" data-f="match" onclick="filt('${prefix}_${cat}',this,'match')">Matches (${mc})</button>`+
    `</div>`;

  d.pairs.forEach((pair,pi)=>{
    const hasDiff=pair.diffs.length>0;
    h+=`<div class="card${hasDiff?' open':''}" data-diff="${hasDiff}" data-cat="${prefix}_${cat}" data-idx="${pi}">`;
    h+=`<div class="card-head" onclick="this.parentElement.classList.toggle('open')">`;
    h+=`<div class="card-left"><span class="arrow">▶</span><div class="seg-ids">`;

    const tcSeg=pair.tc_segment||pair.tc.id||'TC';
    const xgSeg=pair.xgo_segment||(pair['12go']||{}).id||'12go';
    h+=`<span class="seg-id tc" onclick="event.stopPropagation();copyText(this,'${esc(tcSeg)}')" title="Click to copy">TC: ${esc(tcSeg)}<span class="copied">copied!</span></span>`;
    h+=`<span class="seg-id xg" onclick="event.stopPropagation();copyText(this,'${esc(xgSeg)}')" title="Click to copy">12go: ${esc(xgSeg)}<span class="copied">copied!</span></span>`;
    h+=`</div></div>`;

    h+=`<div class="card-right">`;
    h+=`<span class="status ${hasDiff?'diff':'match'}">${hasDiff?'⚠ '+pair.diffs.length+' diff'+(pair.diffs.length>1?'s':''):'✓ Match'}</span>`;
    if(showReserve) h+=`<button class="reserve-btn" onclick="event.stopPropagation();doReserve(${pi},this)">Reserve</button>`;
    h+=`</div></div><div class="card-body">`;

    if(hasDiff){
      h+=`<table class="dtable"><thead><tr><th>Path</th><th>${esc(TC_LABEL)}</th><th>${esc(XGO_LABEL)}</th></tr></thead><tbody>`;
      pair.diffs.forEach(df=>{
        h+=`<tr><td class="p">${esc(df.path)}</td>`+
           `<td class="v tc">${fmtVal(df.tc)}</td>`+
           `<td class="v xg">${fmtVal(df['12go'])}</td></tr>`;
      });
      h+=`</tbody></table>`;
    }

    const diffPaths=new Set(pair.diffs.map(df=>df.path));
    const jid=`j_${prefix}_${cat}_${pi}`;
    h+=`<button class="toggle-json" onclick="document.getElementById('${jid}').style.display=document.getElementById('${jid}').style.display==='none'?'grid':'none'">⟨/⟩ Toggle Full JSON</button>`;
    h+=`<div class="panels" id="${jid}" style="display:${hasDiff?'grid':'none'}">`;
    h+=`<div class="panel"><div class="panel-hd tc">${esc(TC_LABEL)}</div><div class="panel-body"><pre>${renderJson(pair.tc,diffPaths,'')}</pre></div></div>`;
    h+=`<div class="panel"><div class="panel-hd xg">${esc(XGO_LABEL)}</div><div class="panel-body"><pre>${renderJson(pair['12go'],diffPaths,'')}</pre></div></div>`;
    h+=`</div>`;

    if(showReserve) h+=`<div class="booking-section" id="booking_${pi}" style="display:none"></div>`;
    h+=`</div></div>`;
  });

  h+=buildUnmatched(d.unmatched_tc, TC_LABEL);
  h+=buildUnmatched(d.unmatched_12go, XGO_LABEL);

  return h;
}

const SEARCH_CATS=['vehicles','segments','itineraries'];
(function(){
  const tabBar=document.getElementById('searchTabs');
  const wrap=document.getElementById('searchContent');
  SEARCH_CATS.forEach((cat,i)=>{
    const d=SEARCH[cat];
    const dc=d.pairs.filter(p=>p.diffs.length>0).length, mc=d.pairs.length-dc;
    const um=d.unmatched_tc.length+d.unmatched_12go.length;
    let badges='';
    if(dc) badges+=`<span class="badge diff">${dc} diff</span>`;
    if(mc) badges+=`<span class="badge match">${mc} ok</span>`;
    if(um) badges+=`<span class="badge warn">${um} solo</span>`;
    const t=document.createElement('div');
    t.className='tab'+(i===0?' active':'');
    t.dataset.cat='s_'+cat;
    t.innerHTML=cap(cat)+badges;
    t.onclick=()=>{
      tabBar.querySelectorAll('.tab').forEach(x=>x.classList.toggle('active',x.dataset.cat==='s_'+cat));
      wrap.querySelectorAll('.tab-panel').forEach(x=>x.classList.toggle('active',x.dataset.cat==='s_'+cat));
    };
    tabBar.appendChild(t);

    const panel=document.createElement('div');
    panel.className='tab-panel'+(i===0?' active':'');
    panel.dataset.cat='s_'+cat;
    panel.innerHTML=buildPairCards(d,cat,'s',false);
    wrap.appendChild(panel);
  });
})();

(function(){
  const wrap=document.getElementById('detailContent');
  const d=DETAIL.itineraries;
  const panel=document.createElement('div');
  panel.className='tab-panel active';
  panel.innerHTML=buildPairCards(d,'itineraries','d',true);
  wrap.appendChild(panel);
})();

function fmtVal(v){
  if(v===null||v===undefined) return '<span class="missing">— missing —</span>';
  if(typeof v==='object') return esc(JSON.stringify(v,null,2));
  return esc(String(v));
}

function filt(cat, btn, mode){
  const panel = document.querySelector(`.tab-panel[data-cat="${cat}"]`);
  panel.querySelectorAll('.fbtn').forEach(b=>b.classList.toggle('on',b.dataset.f===mode));
  panel.querySelectorAll('.card').forEach(c=>{
    const hasDiff = c.dataset.diff==='true';
    if(mode==='all') c.style.display='';
    else if(mode==='diff') c.style.display=hasDiff?'':'none';
    else c.style.display=hasDiff?'none':'';
  });
}

function renderJson(obj, diffPaths, path, indent){
  indent = indent||0;
  const pad = '  '.repeat(indent), pad1 = '  '.repeat(indent+1);
  const isDiff = diffPaths.has(path);

  if(obj===null) return wrapLeaf('null','jnull',isDiff);
  if(typeof obj==='boolean') return wrapLeaf(String(obj),'jb',isDiff);
  if(typeof obj==='number') return wrapLeaf(String(obj),'jn',isDiff);
  if(typeof obj==='string') return wrapLeaf('"'+esc(obj)+'"','js',isDiff);

  if(Array.isArray(obj)){
    if(!obj.length) return wrapLeaf('[]','',isDiff);
    let inner = [];
    obj.forEach((item,i)=>{
      const cp = path?path+'['+i+']':'['+i+']';
      const comma = i<obj.length-1?',':'';
      inner.push(pad1+renderJson(item,diffPaths,cp,indent+1)+comma);
    });
    const preview = `<span class="jpreview" style="display:none"> ${obj.length} item${obj.length>1?'s':''} ]</span>`;
    return `<span class="jfold" onclick="this.classList.toggle('collapsed');event.stopPropagation()"><span class="jarrow">▼</span>[${preview}<span class="jcontent">\n${inner.join('\n')}\n${pad}]</span></span>`;
  }

  if(typeof obj==='object'){
    const keys = Object.keys(obj).sort();
    if(!keys.length) return wrapLeaf('{}','',isDiff);
    let inner = [];
    keys.forEach((k,i)=>{
      const cp = path?path+'.'+k:k;
      const comma = i<keys.length-1?',':'';
      const keyStr = `<span class="jk">"${esc(k)}"</span>`;
      const valStr = renderJson(obj[k],diffPaths,cp,indent+1);
      const isLineDiff = diffPaths.has(cp) || [...diffPaths].some(p=>p.startsWith(cp+'.') || p.startsWith(cp+'['));
      if(isLineDiff){
        inner.push(`<span class="jdiff">${pad1}${keyStr}: ${valStr}${comma}</span>`);
      } else {
        inner.push(`${pad1}${keyStr}: ${valStr}${comma}`);
      }
    });
    const preview = `<span class="jpreview" style="display:none"> ${keys.length} key${keys.length>1?'s':''} }</span>`;
    return `<span class="jfold" onclick="this.classList.toggle('collapsed');event.stopPropagation()"><span class="jarrow">▼</span>{${preview}<span class="jcontent">\n${inner.join('\n')}\n${pad}}</span></span>`;
  }
  return esc(String(obj));
}

function wrapLeaf(text,cls,isDiff){
  if(isDiff) return `<span class="jdiff"><span class="${cls}">${text}</span></span>`;
  return `<span class="${cls}">${text}</span>`;
}

async function doReserve(pairIdx, btn){
  const pair = DETAIL.itineraries.pairs[pairIdx];
  const tcData = pair.tc || {};
  const xgoData = pair['12go'] || {};
  const tcItin = tcData.itinerary || {};
  const xgoItin = xgoData.itinerary || {};

  const tcToken = tcItin.booking_token;
  const xgoToken = xgoItin.booking_token;
  if(!tcToken || !xgoToken){ alert('Missing booking_token in one or both responses'); return; }

  const getSeats = (itin) => {
    try { return itin.extras.segments[0].availability_and_prices.available_seats || []; }
    catch(e){ return []; }
  };
  const tcSeats = getSeats(tcItin);
  const xgoSeats = getSeats(xgoItin);

  const tcMap = {};
  tcSeats.forEach(s => tcMap[s.seat_id] = parseFloat(s.seat_price?.amount || 0));
  const xgoMap = {};
  xgoSeats.forEach(s => xgoMap[s.seat_id] = parseFloat(s.seat_price?.amount || 0));

  const common = tcSeats.filter(s => s.seat_id in xgoMap).map(s => ({
    id: s.seat_id, tcPrice: tcMap[s.seat_id], xgoPrice: xgoMap[s.seat_id],
    avgPrice: (tcMap[s.seat_id] + xgoMap[s.seat_id]) / 2
  }));
  common.sort((a,b) => a.avgPrice - b.avgPrice);

  if(common.length < 2){ alert('Need at least 2 common seats to pick different ones for TC and 12go. Found: ' + common.length); return; }

  const tcSeat = common[0].id;
  let xgoSeat = null, bestDiff = Infinity;
  for(const s of common){
    if(s.id === tcSeat) continue;
    const diff = Math.abs(s.xgoPrice - common[0].tcPrice);
    if(diff < bestDiff){ bestDiff = diff; xgoSeat = s.id; }
  }
  if(!xgoSeat) xgoSeat = common[1].id;

  btn.disabled = true;
  btn.textContent = 'Reserving TC:' + tcSeat + ' 12go:' + xgoSeat + '...';

  try {
    const resp = await fetch('/api/reserve', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({tc_token: tcToken, xgo_token: xgoToken, tc_seat: tcSeat, xgo_seat: xgoSeat})
    });
    const result = await resp.json();
    renderBookingResult(pairIdx, result);
    btn.textContent = '\u2713 Reserved (TC:' + result.tc_seat + ' 12go:' + result.xgo_seat + ')';
    btn.classList.add('done');
  } catch(e){
    btn.textContent = 'Failed';
    btn.classList.add('fail');
    console.error(e);
    alert('Reserve failed: ' + e.message);
  }
}

function renderBookingResult(pairIdx, result){
  const el = document.getElementById('booking_'+pairIdx);
  if(!el) return;

  let h = `<h3>Booking Comparison (TC seat: ${esc(result.tc_seat)}, 12go seat: ${esc(result.xgo_seat)})</h3>`;

  if(result.tc_error || result.xgo_error){
    let errs = '';
    if(result.tc_error) errs += `TC: ${esc(result.tc_error)}<br>`;
    if(result.xgo_error) errs += `12go: ${esc(result.xgo_error)}<br>`;
    h += `<div class="errors">${errs}</div>`;
  }

  if(result.diffs && result.diffs.length){
    h += `<table class="dtable"><thead><tr><th>Path</th><th>${esc(TC_LABEL)} Booking</th><th>${esc(XGO_LABEL)} Booking</th></tr></thead><tbody>`;
    result.diffs.forEach(df => {
      h += `<tr><td class="p">${esc(df.path)}</td>`+
           `<td class="v tc">${fmtVal(df.tc)}</td>`+
           `<td class="v xg">${fmtVal(df['12go'])}</td></tr>`;
    });
    h += `</tbody></table>`;
  } else if(!result.tc_error && !result.xgo_error) {
    h += `<p style="color:var(--green);font-weight:600">\u2713 Booking responses are identical!</p>`;
  }

  const diffPaths = new Set((result.diffs||[]).map(d=>d.path));
  const bid = 'bj_'+pairIdx;
  h += `<button class="toggle-json" onclick="document.getElementById('${bid}').style.display=document.getElementById('${bid}').style.display==='none'?'grid':'none'">\u27E8/\u27E9 Toggle Booking JSON</button>`;
  h += `<div class="panels" id="${bid}" style="display:grid">`;
  h += `<div class="panel"><div class="panel-hd tc">${esc(TC_LABEL)} Booking</div><div class="panel-body"><pre>${renderJson(result.tc||{}, diffPaths,'')}</pre></div></div>`;
  h += `<div class="panel"><div class="panel-hd xg">${esc(XGO_LABEL)} Booking</div><div class="panel-body"><pre>${renderJson(result.xgo||{}, diffPaths,'')}</pre></div></div>`;
  h += `</div>`;

  el.innerHTML = h;
  el.style.display = 'block';

  const card = el.closest('.card');
  if(card && !card.classList.contains('open')) card.classList.add('open');
}
</script>
</body>
</html>"""


def generate_report(results, params):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    data_json = json.dumps(results, default=str, ensure_ascii=False)
    params_json = json.dumps(params, default=str, ensure_ascii=False)

    html = HTML_TEMPLATE
    html = html.replace("/*__DATA__*/null", data_json)
    html = html.replace("/*__PARAMS__*/null", params_json)
    html = html.replace("__TIMESTAMP__", timestamp)

    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write(html)
    return REPORT_PATH

# ═══════════════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════════════

def main():
    print()

    print("Loading config.json...")
    try:
        config = load_config()
    except Exception as e:
        print(f"  ✗ Error reading config.json: {e}")
        input("\nPress Enter to exit...")
        sys.exit(1)

    integration = config.get("integration", "flixbus")
    search_params = config["search"]
    max_pairs = config.get("max_pairs", 0)

    title = f"{integration.capitalize()} Itinerary Comparison Tool"
    print(f"╔{'═' * 58}╗")
    print(f"║  {title:<55} ║")
    print(f"╚{'═' * 58}╝")
    print()

    print(f"  Integration: {integration}")
    print(f"  Search: {search_params}")
    print(f"  Max pairs: {max_pairs if max_pairs > 0 else 'all'}")

    init_log()
    print(f"  Log file cleared: {LOG_PATH}")

    print("\nStep 1: Fetching search results...")
    try:
        data = fetch_search(search_params)
    except Exception as e:
        print(f"  ✗ Error: {e}")
        input("\nPress Enter to exit...")
        sys.exit(1)
    print("  ✓ Data received")

    vehicles = data.get("vehicles", [])
    segments = data.get("segments", [])
    itineraries = data.get("itineraries", [])
    print(f"  Total: {len(vehicles)} vehicles, {len(segments)} segments, {len(itineraries)} itineraries")

    print("\nStep 2: Separating by source...")
    itin_integrations = {}
    for i in itineraries:
        intg = get_itinerary_integration(i.get("id", ""))
        itin_integrations.setdefault(intg, 0)
        itin_integrations[intg] += 1
    print(f"  Detected integrations: {dict(itin_integrations)}")
    tc_i = [i for i in itineraries
            if get_itinerary_integration(i.get("id", "")) == integration]
    xgo_i = [i for i in itineraries
             if get_itinerary_integration(i.get("id", "")) == "onetwogo"]
    if integration == "flixbus":
        tc_v, xgo_v = split_by_source(vehicles)
        tc_s, xgo_s = split_by_source(segments)
    else:
        tc_carriers, xgo_carriers, seg_lookup = detect_carrier_sources(
            itineraries, segments
        )
        print(f"  TC carriers: {sorted(tc_carriers)}")
        print(f"  12go carriers: {sorted(xgo_carriers)}")
        tc_v = [v for v in vehicles if v["id"].split("-")[0] in tc_carriers]
        xgo_v = [v for v in vehicles if v["id"].split("-")[0] in xgo_carriers]
        tc_s = [s for s in segments if s.get("operating_carrier_id", "") in tc_carriers]
        xgo_s = [s for s in segments if s.get("operating_carrier_id", "") in xgo_carriers]
    print(f"  TC:   {len(tc_v)} vehicles, {len(tc_s)} segments, {len(tc_i)} itineraries")
    print(f"  12go: {len(xgo_v)} vehicles, {len(xgo_s)} segments, {len(xgo_i)} itineraries")

    print("\nStep 3: Matching similar objects...")
    if integration == "flixbus":
        v_pairs, v_utc, v_uxgo = pair_items(tc_v, xgo_v, match_by_id)
        s_pairs, s_utc, s_uxgo = pair_items(tc_s, xgo_s, match_by_id)
        i_pairs, i_utc, i_uxgo = pair_items(tc_i, xgo_i, match_by_departure_segments)
    else:
        carrier_pairs = build_carrier_pairs(tc_s, xgo_s)
        print(f"  Carrier mapping: {carrier_pairs}")

        def _vehicle_match_key(v):
            carrier = v["id"].split("-")[0]
            norm_c = carrier_pairs.get(carrier, carrier)
            return v["id"].replace(carrier, norm_c, 1)

        v_pairs, v_utc, v_uxgo = pair_items(tc_v, xgo_v, _vehicle_match_key)
        s_pairs, s_utc, s_uxgo = pair_items(tc_s, xgo_s, segment_route_key)
        i_pairs, i_utc, i_uxgo = pair_items(tc_i, xgo_i, itin_dep_seg_route_key)
    print(f"  Matched: {len(v_pairs)} vehicles, {len(s_pairs)} segments, {len(i_pairs)} itineraries")
    if i_utc or i_uxgo:
        key_fn = itin_dep_seg_route_key if integration != "flixbus" else match_by_departure_segments
        if i_utc:
            print(f"  Unmatched TC itinerary keys ({len(i_utc)}):")
            for it in i_utc:
                print(f"    {key_fn(it)}")
        if i_uxgo:
            print(f"  Unmatched 12go itinerary keys ({len(i_uxgo)}):")
            for it in i_uxgo:
                print(f"    {key_fn(it)}")

    if max_pairs > 0 and len(i_pairs) > max_pairs:
        print(f"  Limiting to first {max_pairs} itinerary pair(s)")
        extra_tc = [tc for tc, _ in i_pairs[max_pairs:]]
        extra_xgo = [xgo for _, xgo in i_pairs[max_pairs:]]
        i_utc.extend(extra_tc)
        i_uxgo.extend(extra_xgo)
        i_pairs = i_pairs[:max_pairs]

    for label, utc, uxgo in [("vehicles", v_utc, v_uxgo), ("segments", s_utc, s_uxgo), ("itineraries", i_utc, i_uxgo)]:
        if utc or uxgo:
            print(f"  Unmatched {label}: {len(utc)} TC-only, {len(uxgo)} 12go-only")

    print(f"\nStep 4: Fetching individual itinerary details ({len(i_pairs)} pair(s))...")
    fetched_itinerary_pairs = []
    for idx, (tc_search, xgo_search) in enumerate(i_pairs):
        tc_id = tc_search.get("id", "")
        xgo_id = xgo_search.get("id", "")
        tc_segs = tc_search.get("departure_segments", [])
        xgo_segs = xgo_search.get("departure_segments", [])
        tc_seg_label = tc_segs[0] if tc_segs else tc_id
        xgo_seg_label = xgo_segs[0] if xgo_segs else xgo_id
        tag = f"  [{idx + 1}/{len(i_pairs)}]"

        tc_detail, xgo_detail = None, None
        try:
            print(f"{tag} Fetching TC: {tc_seg_label}")
            tc_detail = fetch_itinerary_detail(tc_id, label=f"TC ({tc_seg_label})")
        except Exception as e:
            print(f"{tag}   ✗ TC fetch failed: {e}")
        print(f"{tag} Waiting 2 seconds before 12go fetch...")
        time.sleep(2)
        try:
            print(f"{tag} Fetching 12go: {xgo_seg_label}")
            xgo_detail = fetch_itinerary_detail(xgo_id, label=f"12go ({xgo_seg_label})")
        except Exception as e:
            print(f"{tag}   ✗ 12go fetch failed: {e}")

        if tc_detail is not None and xgo_detail is not None:
            fetched_itinerary_pairs.append((tc_detail, xgo_detail, tc_seg_label, xgo_seg_label))
        else:
            print(f"{tag}   ⚠ Falling back to search data for this pair")
            fetched_itinerary_pairs.append((tc_search, xgo_search, tc_seg_label, xgo_seg_label))
    print(f"  ✓ Fetched {len(fetched_itinerary_pairs)} itinerary pair(s)")

    print("\nStep 5: Computing differences...")

    def _build_pair_results(pairs_list, label):
        pair_results = []
        total_diffs = 0
        for tc, xgo in pairs_list:
            diffs = compute_diffs(tc, xgo)
            total_diffs += len(diffs)
            pair_results.append({
                "tc": tc, "12go": xgo, "diffs": diffs,
                "tc_segment": tc.get("id", ""),
                "xgo_segment": xgo.get("id", ""),
            })
        mc = sum(1 for p in pair_results if not p["diffs"])
        dc = sum(1 for p in pair_results if p["diffs"])
        print(f"  {label}: {mc} perfect matches, {dc} with differences ({total_diffs} field-level diffs)")
        return pair_results

    search_results = {}
    for name, pairs, utc, uxgo in [
        ("vehicles", v_pairs, v_utc, v_uxgo),
        ("segments", s_pairs, s_utc, s_uxgo),
        ("itineraries", i_pairs, i_utc, i_uxgo),
    ]:
        pr = _build_pair_results(pairs, f"search/{name}")
        search_results[name] = {"pairs": pr, "unmatched_tc": utc, "unmatched_12go": uxgo}

    search_results["counts"] = {
        "tc_vehicles": len(tc_v), "tc_segments": len(tc_s), "tc_itineraries": len(tc_i),
        "xgo_vehicles": len(xgo_v), "xgo_segments": len(xgo_s), "xgo_itineraries": len(xgo_i),
    }

    detail_results = {}
    detail_itin_pairs = []
    for tc_detail, xgo_detail, tc_seg, xgo_seg in fetched_itinerary_pairs:
        diffs = compute_diffs(tc_detail, xgo_detail)
        detail_itin_pairs.append({
            "tc": tc_detail, "12go": xgo_detail, "diffs": diffs,
            "tc_segment": tc_seg, "xgo_segment": xgo_seg,
        })
    detail_results["itineraries"] = {"pairs": detail_itin_pairs, "unmatched_tc": [], "unmatched_12go": []}
    imc = sum(1 for p in detail_itin_pairs if not p["diffs"])
    idc = sum(1 for p in detail_itin_pairs if p["diffs"])
    print(f"  detail/itineraries: {imc} perfect matches, {idc} with differences")

    report_data = {"search": search_results, "detail": detail_results}

    print("\nStep 6: Generating report...")
    if integration == "flixbus":
        tc_label, xgo_label = "TC (FLIXBUSF)", "12go (FLIXBUSX)"
    else:
        tc_label, xgo_label = f"TC ({integration.capitalize()})", "12go"
    report_params = {
        **search_params,
        "integration": integration,
        "title": f"{integration.capitalize()} Itinerary Comparison",
        "tc_label": tc_label,
        "xgo_label": xgo_label,
    }
    report_path = generate_report(report_data, report_params)
    print(f"  ✓ Saved: {report_path}")
    print(f"  ✓ API log: {LOG_PATH}")

    print(f"\nStep 7: Starting local server on port {SERVER_PORT}...")
    ReportServer.booking_data = config.get("booking_data", {})

    _kill_port(SERVER_PORT)

    server = HTTPServer(("127.0.0.1", SERVER_PORT), ReportServer)
    server.allow_reuse_address = True

    url = f"http://127.0.0.1:{SERVER_PORT}"
    print(f"  ✓ Server running at {url}")
    print(f"  ✓ Reserve buttons are active — click one in the report to book")
    print(f"  Press Ctrl+C to stop the server\n")

    webbrowser.open(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Server stopped.")
        server.shutdown()


if __name__ == "__main__":
    main()
