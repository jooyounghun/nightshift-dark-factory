import http.server
import json
import os
import re
import urllib.parse
import socketserver
import threading

PORT_DEFAULT = 8080
STATE_FILE = "state.json"

lock = threading.Lock()

ECOSYSTEMS = {"plain", "wren", "heron", "crane"}

def initial_state():
    return {
        "highest_day": 0,
        "teams": {},
        "deployments": {},
        "tokens": {},
        "feed_token": None,
        "scanner_token": None,
        "ops_token": None,
        "releases": [],
        "advisories": {},
        "scans": [],
        "changes": [],
        "plans": {},
        "idempotency": {},
        "yanks": [],
        "acceptances": [],
        "request_log": [],
        "freezes": []
    }

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return initial_state()

def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)

state = load_state()

def error_response(code, message):
    return {"error": {"code": code, "message": message}}

def validate_pkg_name(name):
    if not isinstance(name, str):
        return False
    return bool(re.match(r"^[a-z0-9][a-z0-9-]{0,63}$", name))

def validate_id(id_str):
    if not isinstance(id_str, str):
        return False
    return bool(re.match(r"^[A-Za-z0-9_.:-]{1,64}$", id_str))

def validate_ecosystem(eco):
    if eco is None:
        return "plain"
    if not isinstance(eco, str) or eco not in ECOSYSTEMS:
        return None
    return eco

# Version validation and parsing per ecosystem

def validate_plain_version(v):
    if not isinstance(v, str) or len(v) > 64:
        return False
    return bool(re.match(r"^(?:0|[1-9]\d{0,8})\.(?:0|[1-9]\d{0,8})\.(?:0|[1-9]\d{0,8})$", v))

def parse_plain_version(v):
    return tuple(int(x) for x in v.split('.'))

def validate_wren_version(v):
    if not isinstance(v, str) or len(v) > 64:
        return False
    # MAJOR.MINOR.PATCH[-prerelease][+build]
    # simplified regex or parser
    pattern = r"^(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
    m = re.match(pattern, v)
    return bool(m)

def parse_wren_version(v):
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:-([^%+]+))?(?:\+(.+))?$", v)
    if not m:
        return None
    major, minor, patch, pre, build = m.groups()
    pre_parts = []
    if pre:
        for p in pre.split('.'):
            if p.isdigit():
                pre_parts.append(int(p))
            else:
                pre_parts.append(p)
    return (int(major), int(minor), int(patch), pre is not None, pre_parts)

def compare_wren(v1_str, v2_str):
    p1 = parse_wren_version(v1_str)
    p2 = parse_wren_version(v2_str)
    if not p1 or not p2:
        return 0
    # 1. MAJOR.MINOR.PATCH
    if p1[0:3] != p2[0:3]:
        return -1 if p1[0:3] < p2[0:3] else 1
    # 2. A version without a pre-release is newer than one with a pre-release.
    has_pre1 = p1[3]
    has_pre2 = p2[3]
    if not has_pre1 and has_pre2:
        return 1
    if has_pre1 and not has_pre2:
        return -1
    if not has_pre1 and not has_pre2:
        return 0
    # 3. Two pre-releases compare identifier by identifier from left
    parts1 = p1[4]
    parts2 = p2[4]
    for i in range(max(len(parts1), len(parts2))):
        if i >= len(parts1):
            return -1 # shorter is older
        if i >= len(parts2):
            return 1 # longer is newer
        id1 = parts1[i]
        id2 = parts2[i]
        t1 = isinstance(id1, int)
        t2 = isinstance(id2, int)
        if t1 and t2:
            if id1 != id2:
                return -1 if id1 < id2 else 1
        elif not t1 and not t2:
            if id1 != id2:
                return -1 if id1 < id2 else 1
        elif t1 and not t2:
            return 1 # numeric is newer than alphanumeric
        elif not t1 and t2:
            return -1
    return 0

def validate_heron_version(v):
    if not isinstance(v, str) or len(v) > 64:
        return False
    # [epoch!]release[suffix]
    pattern = r"^(?:(\d+)!)?(\d+(?:\.\d+){0,4})((?:a|b|rc|\.post|\.dev)\d+)?$"
    return bool(re.match(pattern, v))

def parse_heron_version(v):
    m = re.match(r"^(?:(\d+)!)?(\d+(?:\.\d+){0,4})((?:a|b|rc|\.post|\.dev)\d+)?$", v)
    if not m:
        return None
    epoch_str, rel_str, suff_str = m.groups()
    epoch = int(epoch_str) if epoch_str else 0
    rel = [int(x) for x in rel_str.split('.')]
    while len(rel) < 5:
        rel.append(0)
    
    # suffix order: .dev < a < b < rc < none < .post
    suff_rank = 4 # default none
    suff_num = 0
    if suff_str:
        if suff_str.startswith('.dev'):
            suff_rank = 0
            suff_num = int(suff_str[4:])
        elif suff_str.startswith('a'):
            suff_rank = 1
            suff_num = int(suff_str[1:])
        elif suff_str.startswith('b'):
            suff_rank = 2
            suff_num = int(suff_str[1:])
        elif suff_str.startswith('rc'):
            suff_rank = 3
            suff_num = int(suff_str[2:])
        elif suff_str.startswith('.post'):
            suff_rank = 5
            suff_num = int(suff_str[5:])
    return (epoch, rel, suff_rank, suff_num)

def compare_heron(v1_str, v2_str):
    p1 = parse_heron_version(v1_str)
    p2 = parse_heron_version(v2_str)
    if not p1 or not p2:
        return 0
    if p1[0] != p2[0]:
        return -1 if p1[0] < p2[0] else 1
    if p1[1] != p2[1]:
        return -1 if p1[1] < p2[1] else 1
    if p1[2] != p2[2]:
        return -1 if p1[2] < p2[2] else 1
    if p1[3] != p2[3]:
        return -1 if p1[3] < p2[3] else 1
    return 0

def validate_crane_version(v):
    if not isinstance(v, str) or len(v) > 64:
        return False
    # [epoch:]upstream[-revision]
    pattern = r"^(?:(\d+):)?([0-9][0-9A-Za-z.+\~]*)(?:-([0-9A-Za-z.+\~]+))?$"
    return bool(re.match(pattern, v))

def parse_crane_version(v):
    m = re.match(r"^(?:(\d+):)?([0-9][0-9A-Za-z.+\~]*)(?:-([0-9A-Za-z.+\~]+))?$", v)
    if not m:
        return None
    epoch_str, upstream, rev = m.groups()
    epoch = int(epoch_str) if epoch_str else 0
    if not rev:
        rev = "0"
    return (epoch, upstream, rev)

def split_crane_part(part):
    # alternating runs: non-digit then digit then non-digit...
    # split into list of (nondigit_str, digit_int_or_0)
    # let's write a tokenizer
    runs = []
    i = 0
    n = len(part)
    while i < n:
        nd_start = i
        while i < n and not part[i].isdigit():
            i += 1
        nd = part[nd_start:i]
        
        d_start = i
        while i < n and part[i].isdigit():
            i += 1
        d_str = part[d_start:i]
        d = int(d_str) if d_str else 0
        runs.append((nd, d))
    if not runs:
        runs.append(("", 0))
    return runs

def compare_crane_nondigit(nd1, nd2):
    # order: ~ < end of run < letters < . < +
    def char_rank(c):
        if c is None:
            return 1
        if c == '~':
            return 0
        if c.isalpha():
            return 2
        if c == '.':
            return 3
        if c == '+':
            return 4
        return 2 # default fallback
    
    max_len = max(len(nd1), len(nd2))
    for i in range(max_len):
        c1 = nd1[i] if i < len(nd1) else None
        c2 = nd2[i] if i < len(nd2) else None
        r1 = char_rank(c1)
        r2 = char_rank(c2)
        if r1 != r2:
            return -1 if r1 < r2 else 1
        if r1 == 2 and c1 != c2:
            return -1 if c1 < c2 else 1
    return 0

def compare_crane_subpart(part1, part2):
    runs1 = split_crane_part(part1)
    runs2 = split_crane_part(part2)
    max_r = max(len(runs1), len(runs2))
    for i in range(max_r):
        nd1, d1 = runs1[i] if i < len(runs1) else ("", 0)
        nd2, d2 = runs2[i] if i < len(runs2) else ("", 0)
        nd_cmp = compare_crane_nondigit(nd1, nd2)
        if nd_cmp != 0:
            return nd_cmp
        if d1 != d2:
            return -1 if d1 < d2 else 1
    return 0

def compare_crane(v1_str, v2_str):
    p1 = parse_crane_version(v1_str)
    p2 = parse_crane_version(v2_str)
    if not p1 or not p2:
        return 0
    if p1[0] != p2[0]:
        return -1 if p1[0] < p2[0] else 1
    up_cmp = compare_crane_subpart(p1[1], p2[1])
    if up_cmp != 0:
        return up_cmp
    rev_cmp = compare_crane_subpart(p1[2], p2[2])
    return rev_cmp

def validate_version(eco, v):
    if eco == "plain":
        return validate_plain_version(v)
    elif eco == "wren":
        return validate_wren_version(v)
    elif eco == "heron":
        return validate_heron_version(v)
    elif eco == "crane":
        return validate_crane_version(v)
    return False

def compare_versions(eco, v1, v2):
    if eco == "plain":
        p1 = parse_plain_version(v1)
        p2 = parse_plain_version(v2)
        return -1 if p1 < p2 else (1 if p1 > p2 else 0)
    elif eco == "wren":
        return compare_wren(v1, v2)
    elif eco == "heron":
        return compare_heron(v1, v2)
    elif eco == "crane":
        return compare_crane(v1, v2)
    return 0

def version_older(eco, v1, v2):
    return compare_versions(eco, v1, v2) < 0

def versions_equal(eco, v1, v2):
    return compare_versions(eco, v1, v2) == 0

class ExposureHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def send_json(self, status_code, data):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, status_code, html_content):
        body = html_content.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self, method):
        parsed_url = urllib.parse.urlparse(self.path)
        path = parsed_url.path
        query_params = urllib.parse.parse_qs(parsed_url.query)

        if method == "GET" and path == "/health":
            self.send_json(200, {})
            return

        if method == "GET" and path == "/dashboard":
            self.serve_dashboard()
            return

        if method == "POST" and path == "/_test/reset":
            content_length = int(self.headers.get("Content-Length", 0))
            body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
            try:
                body = json.loads(body_raw)
            except Exception:
                self.send_json(422, error_response("validation_failed", "Invalid JSON"))
                return
            with lock:
                state.clear()
                state.update(initial_state())
                state["feed_token"] = body.get("feed_token")
                state["scanner_token"] = body.get("scanner_token")
                state["ops_token"] = body.get("ops_token")
                save_state(state)
            self.send_json(200, {})
            return

        if method == "POST" and path == "/_test/export":
            with lock:
                self.send_json(200, state)
            return

        if method == "POST" and path == "/_test/import":
            content_length = int(self.headers.get("Content-Length", 0))
            body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
            try:
                body = json.loads(body_raw)
            except Exception:
                self.send_json(422, error_response("validation_failed", "Invalid JSON"))
                return
            with lock:
                state.clear()
                state.update(body)
                if "yanks" not in state:
                    state["yanks"] = []
                if "freezes" not in state:
                    state["freezes"] = []
                save_state(state)
            self.send_json(200, {})
            return

        if method == "POST" and path == "/tokens":
            content_length = int(self.headers.get("Content-Length", 0))
            body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
            try:
                body = json.loads(body_raw)
            except Exception:
                self.send_json(422, error_response("validation_failed", "Invalid JSON"))
                return
            
            team_id = body.get("team_id")
            if not validate_id(team_id):
                self.send_json(422, error_response("validation_failed", "Invalid team_id"))
                return
            
            with lock:
                token = f"token_{team_id}_{os.urandom(4).hex()}"
                state["tokens"][token] = {"team_id": team_id}
                state["teams"].setdefault(team_id, {"deployments": []})
                save_state(state)
            self.send_json(201, {"token": token})
            return

        # Idempotency check for other POST endpoints
        idempotency_key = self.headers.get("Idempotency-Key")

        auth_header = self.headers.get("Authorization", "")
        token = auth_header[7:] if auth_header.startswith("Bearer ") else ""

        with lock:
            if idempotency_key:
                if idempotency_key in state["idempotency"]:
                    cached = state["idempotency"][idempotency_key]
                    if cached["request_body"] == self.get_request_summary(path, method):
                        self.send_json(cached["status"], cached["response"])
                        return
                    else:
                        self.send_json(409, error_response("idempotency_key_reuse", "Idempotency key reuse with different request"))
                        return

            if method == "POST" and path == "/releases":
                res = self.handle_releases(token, idempotency_key)
                return

            
            if method == "POST" and re.match(r"^/advisories/[^/]+/amendments$", path):
                adv_id = path.split("/")[2]
                res = self.handle_amendment(adv_id, token, idempotency_key)
                return

            if method == "POST" and re.match(r"^/advisories/[^/]+/withdrawal$", path):
                adv_id = path.split("/")[2]
                res = self.handle_withdrawal(adv_id, token, idempotency_key)
                return

            if method == "POST" and path == "/acceptances":
                res = self.handle_acceptances(token, idempotency_key)
                return

            if method == "POST" and path == "/advisories":
                res = self.handle_advisories(token, idempotency_key)
                return

            if method == "POST" and path == "/yanks":
                res = self.handle_yanks(token, idempotency_key)
                return

            if method == "POST" and path == "/freezes":
                res = self.handle_freezes(token, idempotency_key)
                return

            if method == "POST" and re.match(r"^/advisories/[^/]+/exploited$", path):
                advisory_id = path.split("/")[2]
                res = self.handle_exploited(advisory_id, token, idempotency_key)
                return

            if method == "GET" and re.match(r"^/advisories/[^/]+$", path):
                advisory_id = path.split("/")[2]
                res = self.handle_get_advisory(advisory_id)
                return

            if method == "POST" and re.match(r"^/deployments/[^/]+/scans$", path):
                deployment_id = path.split("/")[2]
                res = self.handle_scan(deployment_id, token, idempotency_key)
                return

            if method == "GET" and re.match(r"^/deployments/[^/]+$", path):
                deployment_id = path.split("/")[2]
                res = self.handle_get_deployment(deployment_id)
                return

            if method == "POST" and re.match(r"^/deployments/[^/]+/changes$", path):
                deployment_id = path.split("/")[2]
                res = self.handle_deployment_changes(deployment_id, token, idempotency_key)
                return

            if method == "GET" and path == "/exposures":
                res = self.handle_get_exposures(query_params)
                return

            if method == "POST" and path == "/plans":
                res = self.handle_plans(token, idempotency_key)
                return

            if method == "GET" and path == "/summary":
                res = self.handle_get_summary()
                return

        self.send_json(404, error_response("not_found", "Not found"))

    def get_request_summary(self, path, method):
        content_length = int(self.headers.get("Content-Length", 0))
        # Note: rfile might already be consumed if called after reading, but here we inspect headers/body or cache earlier.
        return path

    def record_idempotency(self, key, status, response, path):
        if key:
            state["idempotency"][key] = {
                "request_body": path,
                "status": status,
                "response": response
            }
            save_state(state)

    def handle_releases(self, token, idempotency_key):
        if token != state.get("feed_token"):
            self.send_json(401, error_response("unauthorized", "Unauthorized"))
            return

        content_length = int(self.headers.get("Content-Length", 0))
        body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            body = json.loads(body_raw)
        except Exception:
            self.send_json(422, error_response("validation_failed", "Invalid JSON"))
            return

        release = body.get("release") if isinstance(body.get("release"), dict) else body
        if not isinstance(release, dict):
            self.send_json(422, error_response("validation_failed", "Invalid release"))
            return

        eco = validate_ecosystem(release.get("ecosystem"))
        if eco is None:
            self.send_json(422, error_response("validation_failed", "Invalid ecosystem"))
            return
        release["ecosystem"] = eco

        pkg = release.get("package")
        version = release.get("version")
        day = release.get("day")
        requires = release.get("requires", [])

        if not isinstance(requires, list) or len(requires) > 10:
            self.send_json(422, error_response("validation_failed", "Invalid requires"))
            return
        
        req_pkgs = set()
        validated_requires = []
        for req in requires:
            if not isinstance(req, dict):
                self.send_json(422, error_response("validation_failed", "Invalid requirement"))
                return
            req_pkg = req.get("package")
            req_range = req.get("range")
            if not validate_pkg_name(req_pkg) or req_pkg == pkg or req_pkg in req_pkgs:
                self.send_json(422, error_response("validation_failed", "Invalid requirement package"))
                return
            if not isinstance(req_range, dict):
                self.send_json(422, error_response("validation_failed", "Invalid requirement range"))
                return
            introduced = req_range.get("introduced")
            fixed = req_range.get("fixed")
            if introduced is not None and not validate_version(eco, introduced):
                self.send_json(422, error_response("validation_failed", "Invalid introduced version"))
                return
            if fixed is not None and not validate_version(eco, fixed):
                self.send_json(422, error_response("validation_failed", "Invalid fixed version"))
                return
            req_pkgs.add(req_pkg)
            validated_requires.append({
                "package": req_pkg,
                "range": {"introduced": introduced, "fixed": fixed}
            })

        if not validate_pkg_name(pkg) or not validate_version(eco, version) or not isinstance(day, int) or day < 0 or day > 999999:
            self.send_json(422, error_response("validation_failed", "Invalid release fields"))
            return

        if day < state["highest_day"]:
            self.send_json(409, error_response("stale_time", "Stale time"))
            return

        # Check duplicate release
        for r in state["releases"]:
            if r["ecosystem"] == eco and r["package"] == pkg and versions_equal(eco, r["version"], version):
                self.send_json(409, error_response("already_released", "Already released"))
                return

        state["highest_day"] = max(state["highest_day"], day)
        rel_obj = {"ecosystem": eco, "package": pkg, "version": version, "day": day, "requires": validated_requires}
        state["releases"].append(rel_obj)
        save_state(state)

        resp = {"release": rel_obj}
        self.record_idempotency(idempotency_key, 201, resp, "/releases")
        self.send_json(201, resp)

    def handle_advisories(self, token, idempotency_key):
        if token != state.get("feed_token"):
            self.send_json(401, error_response("unauthorized", "Unauthorized"))
            return

        content_length = int(self.headers.get("Content-Length", 0))
        body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            body = json.loads(body_raw)
        except Exception:
            self.send_json(422, error_response("validation_failed", "Invalid JSON"))
            return

        adv = body.get("advisory")
        if not isinstance(adv, dict):
            self.send_json(422, error_response("validation_failed", "Invalid advisory"))
            return

        adv_id = adv.get("advisory_id")
        eco = validate_ecosystem(adv.get("ecosystem"))
        if eco is None:
            self.send_json(422, error_response("validation_failed", "Invalid ecosystem"))
            return
        adv["ecosystem"] = eco

        pkg = adv.get("package")
        ranges = adv.get("ranges")
        weight = adv.get("weight")
        day = adv.get("day")

        if not validate_id(adv_id) or not validate_pkg_name(pkg) or not isinstance(ranges, list) or not isinstance(weight, int) or weight < 0 or not isinstance(day, int) or day < 0:
            self.send_json(422, error_response("validation_failed", "Invalid advisory fields"))
            return

        if day < state["highest_day"]:
            self.send_json(409, error_response("stale_time", "Stale time"))
            return

        if adv_id in state["advisories"]:
            self.send_json(409, error_response("already_exists", "Advisory already exists"))
            return

        for r in ranges:
            if not isinstance(r, dict):
                self.send_json(422, error_response("validation_failed", "Invalid range"))
                return
            for b in [r.get("from"), r.get("until")]:
                if b is not None and not validate_version(eco, b):
                    self.send_json(422, error_response("validation_failed", "Invalid version in range"))
                    return

        state["highest_day"] = max(state["highest_day"], day)
        adv_obj = {
            "advisory_id": adv_id,
            "ecosystem": eco,
            "package": pkg,
            "ranges": ranges,
            "weight": weight,
            "day": day,
            "exploited": False,
            "exploited_day": None
        }
        state["advisories"][adv_id] = adv_obj
        save_state(state)

        resp = {"advisory": adv_obj}
        self.record_idempotency(idempotency_key, 201, resp, "/advisories")
        self.send_json(201, resp)


    def handle_amendment(self, adv_id, token, idempotency_key):
        if token != state.get("feed_token"):
            self.send_json(401, error_response("unauthorized", "Unauthorized"))
            return
        if adv_id not in state["advisories"]:
            self.send_json(404, error_response("not_found", "Advisory not found"))
            return
        adv = state["advisories"][adv_id]
        if adv.get("withdrawn_day") is not None:
            self.send_json(409, error_response("withdrawn", "Advisory is withdrawn"))
            return

        content_length = int(self.headers.get("Content-Length", 0))
        body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            body = json.loads(body_raw)
        except Exception:
            self.send_json(422, error_response("validation_failed", "Invalid JSON"))
            return

        day = body.get("day")
        if not isinstance(day, int) or day < 0:
            self.send_json(422, error_response("validation_failed", "Invalid day"))
            return

        if day < state["highest_day"]:
            self.send_json(409, error_response("stale_time", "Stale time"))
            return

        ranges = body.get("ranges")
        severity = body.get("severity")

        if ranges is None and severity is None:
            self.send_json(422, error_response("validation_failed", "Missing ranges or severity"))
            return

        if ranges is not None:
            if not isinstance(ranges, list):
                self.send_json(422, error_response("validation_failed", "Invalid ranges"))
                return
            for r in ranges:
                if not isinstance(r, dict):
                    self.send_json(422, error_response("validation_failed", "Invalid range"))
                    return
                for b in [r.get("from"), r.get("until")]:
                    if b is not None and not validate_version(adv["ecosystem"], b):
                        self.send_json(422, error_response("validation_failed", "Invalid version in range"))
                        return
            adv["ranges"] = ranges

        if severity is not None:
            if not isinstance(severity, int) or severity < 0:
                self.send_json(422, error_response("validation_failed", "Invalid severity"))
                return
            adv["severity"] = severity

        state["highest_day"] = max(state["highest_day"], day)
        adv["amended_day"] = day
        save_state(state)

        resp = {"advisory": adv}
        self.record_idempotency(idempotency_key, 200, resp, f"/advisories/{adv_id}/amendments")
        self.send_json(200, resp)

    def handle_withdrawal(self, adv_id, token, idempotency_key):
        if token != state.get("feed_token"):
            self.send_json(401, error_response("unauthorized", "Unauthorized"))
            return
        if adv_id not in state["advisories"]:
            self.send_json(404, error_response("not_found", "Advisory not found"))
            return
        adv = state["advisories"][adv_id]
        if adv.get("withdrawn_day") is not None:
            self.send_json(409, error_response("withdrawn", "Advisory is withdrawn"))
            return

        content_length = int(self.headers.get("Content-Length", 0))
        body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            body = json.loads(body_raw)
        except Exception:
            self.send_json(422, error_response("validation_failed", "Invalid JSON"))
            return

        day = body.get("day")
        if not isinstance(day, int) or day < 0:
            self.send_json(422, error_response("validation_failed", "Invalid day"))
            return

        if day < state["highest_day"]:
            self.send_json(409, error_response("stale_time", "Stale time"))
            return

        state["highest_day"] = max(state["highest_day"], day)
        adv["withdrawn_day"] = day
        save_state(state)

        resp = {"advisory": adv}
        self.record_idempotency(idempotency_key, 200, resp, f"/advisories/{adv_id}/withdrawal")
        self.send_json(200, resp)

    def handle_yanks(self, token, idempotency_key):
        if token != state.get("feed_token"):
            self.send_json(401, error_response("unauthorized", "Unauthorized"))
            return

        content_length = int(self.headers.get("Content-Length", 0))
        body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            body = json.loads(body_raw)
        except Exception:
            self.send_json(422, error_response("validation_failed", "Invalid JSON"))
            return

        yank = body.get("yank")
        if not isinstance(yank, dict):
            # Also allow top-level fields
            yank = body

        eco = validate_ecosystem(yank.get("ecosystem"))
        if eco is None:
            self.send_json(422, error_response("validation_failed", "Invalid ecosystem"))
            return

        pkg = yank.get("package")
        version = yank.get("version")
        day = yank.get("day")

        if not validate_pkg_name(pkg) or not validate_version(eco, version) or not isinstance(day, int) or day < 0:
            self.send_json(422, error_response("validation_failed", "Invalid yank fields"))
            return

        if day < state["highest_day"]:
            self.send_json(409, error_response("stale_time", "Stale time"))
            return

        # Check release exists
        released = False
        for r in state["releases"]:
            if r["ecosystem"] == eco and r["package"] == pkg and versions_equal(eco, r["version"], version):
                released = True
                break
        if not released:
            self.send_json(409, error_response("unknown_release", "Unknown release"))
            return

        # Check already yanked
        for y in state["yanks"]:
            if y["ecosystem"] == eco and y["package"] == pkg and versions_equal(eco, y["version"], version):
                self.send_json(409, error_response("already_yanked", "Already yanked"))
                return

        state["highest_day"] = max(state["highest_day"], day)
        yank_obj = {"ecosystem": eco, "package": pkg, "version": version, "day": day}
        state["yanks"].append(yank_obj)
        save_state(state)

        resp = {"yank": yank_obj}
        self.record_idempotency(idempotency_key, 200, resp, "/yanks")
        self.send_json(200, resp)

    def handle_freezes(self, token, idempotency_key):
        # Must be own deployment (team token) or ops token
        team_id = None
        if token == state.get("ops_token"):
            pass
        elif token in state["tokens"]:
            team_id = state["tokens"][token]["team_id"]
        else:
            self.send_json(401, error_response("unauthorized", "Unauthorized"))
            return

        content_length = int(self.headers.get("Content-Length", 0))
        body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            body = json.loads(body_raw)
        except Exception:
            self.send_json(422, error_response("validation_failed", "Invalid JSON"))
            return

        freeze = body.get("freeze")
        if not isinstance(freeze, dict):
            freeze = body

        dep_id = freeze.get("deployment_id")
        from_day = freeze.get("from")
        until_day = freeze.get("until")
        day = freeze.get("day")

        if not validate_id(dep_id) or not isinstance(from_day, int) or not isinstance(until_day, int) or not isinstance(day, int):
            self.send_json(422, error_response("validation_failed", "Invalid freeze fields"))
            return

        if dep_id not in state["deployments"]:
            self.send_json(404, error_response("not_found", "Deployment not found"))
            return

        if team_id and state["deployments"][dep_id]["team_id"] != team_id:
            self.send_json(404, error_response("not_found", "Deployment not found"))
            return

        if day < state["highest_day"] or from_day < day or until_day < from_day:
            self.send_json(409, error_response("stale_time", "Stale time or invalid date range"))
            return

        state["highest_day"] = max(state["highest_day"], day)
        freeze_obj = {"deployment_id": dep_id, "from": from_day, "until": until_day, "day": day}
        state["freezes"].append(freeze_obj)
        save_state(state)

        resp = {"freeze": freeze_obj}
        self.record_idempotency(idempotency_key, 201, resp, "/freezes")
        self.send_json(201, resp)

    def handle_exploited(self, advisory_id, token, idempotency_key):
        if token != state.get("feed_token"):
            self.send_json(401, error_response("unauthorized", "Unauthorized"))
            return

        if advisory_id not in state["advisories"]:
            self.send_json(404, error_response("not_found", "Advisory not found"))
            return

        content_length = int(self.headers.get("Content-Length", 0))
        body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            body = json.loads(body_raw)
        except Exception:
            self.send_json(422, error_response("validation_failed", "Invalid JSON"))
            return

        day = body.get("day")
        if not isinstance(day, int) or day < 0:
            self.send_json(422, error_response("validation_failed", "Invalid day"))
            return

        adv = state["advisories"][advisory_id]
        if day < state["highest_day"] or (adv["exploited"] and day < adv["exploited_day"]):
            self.send_json(409, error_response("stale_time", "Stale time"))
            return

        state["highest_day"] = max(state["highest_day"], day)
        adv["exploited"] = True
        adv["exploited_day"] = day
        save_state(state)

        resp = {"advisory": adv}
        self.record_idempotency(idempotency_key, 200, resp, f"/advisories/{advisory_id}/exploited")
        self.send_json(200, resp)

    def handle_get_advisory(self, advisory_id):
        if advisory_id not in state["advisories"]:
            self.send_json(404, error_response("not_found", "Advisory not found"))
            return
        self.send_json(200, {"advisory": state["advisories"][advisory_id]})

    def handle_scan(self, deployment_id, token, idempotency_key):
        if token not in state["tokens"]:
            self.send_json(401, error_response("unauthorized", "Unauthorized"))
            return

        team_id = state["tokens"][token]["team_id"]

        content_length = int(self.headers.get("Content-Length", 0))
        body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            body = json.loads(body_raw)
        except Exception:
            self.send_json(422, error_response("validation_failed", "Invalid JSON"))
            return

        scan = body.get("scan")
        if not isinstance(scan, dict):
            self.send_json(422, error_response("validation_failed", "Invalid scan"))
            return

        packages = scan.get("packages")
        day = scan.get("day")

        if not isinstance(packages, list) or not isinstance(day, int) or day < 0:
            self.send_json(422, error_response("validation_failed", "Invalid scan fields"))
            return

        if day < state["highest_day"]:
            self.send_json(409, error_response("stale_time", "Stale time"))
            return

        processed_packages = []
        for p in packages:
            if not isinstance(p, dict):
                self.send_json(422, error_response("validation_failed", "Invalid package entry"))
                return
            eco = validate_ecosystem(p.get("ecosystem"))
            if eco is None:
                self.send_json(422, error_response("validation_failed", "Invalid ecosystem"))
                return
            pkg = p.get("package")
            version = p.get("version")
            if not validate_pkg_name(pkg) or not validate_version(eco, version):
                self.send_json(422, error_response("validation_failed", "Invalid package fields"))
                return
            processed_packages.append({"ecosystem": eco, "package": pkg, "version": version})

        # Sort packages by ecosystem name, then package name
        processed_packages.sort(key=lambda x: (x["ecosystem"], x["package"]))

        state["highest_day"] = max(state["highest_day"], day)

        # Register or update deployment
        if deployment_id not in state["deployments"]:
            state["deployments"][deployment_id] = {
                "deployment_id": deployment_id,
                "team_id": team_id,
                "packages": processed_packages,
                "day": day
            }
            state["teams"][team_id]["deployments"].append(deployment_id)
        else:
            dep = state["deployments"][deployment_id]
            if day < dep["day"]:
                self.send_json(409, error_response("stale_time", "Stale time"))
                return
            dep["packages"] = processed_packages
            dep["day"] = day

        scan_obj = {"deployment_id": deployment_id, "packages": processed_packages, "day": day}
        state["scans"].append(scan_obj)
        save_state(state)

        resp = {"scan": scan_obj}
        self.record_idempotency(idempotency_key, 201, resp, f"/deployments/{deployment_id}/scans")
        self.send_json(201, resp)

    def handle_get_deployment(self, deployment_id):
        if deployment_id not in state["deployments"]:
            self.send_json(404, error_response("not_found", "Deployment not found"))
            return
        self.send_json(200, {"deployment": state["deployments"][deployment_id]})

    def handle_deployment_changes(self, deployment_id, token, idempotency_key):
        if token not in state["tokens"]:
            self.send_json(401, error_response("unauthorized", "Unauthorized"))
            return

        team_id = state["tokens"][token]["team_id"]
        if deployment_id not in state["deployments"] or state["deployments"][deployment_id]["team_id"] != team_id:
            self.send_json(404, error_response("not_found", "Deployment not found"))
            return

        content_length = int(self.headers.get("Content-Length", 0))
        body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            body = json.loads(body_raw)
        except Exception:
            self.send_json(422, error_response("validation_failed", "Invalid JSON"))
            return

        change = body.get("change")
        if not isinstance(change, dict):
            self.send_json(422, error_response("validation_failed", "Invalid change"))
            return

        packages = change.get("packages")
        day = change.get("day")

        if not isinstance(packages, list) or not isinstance(day, int) or day < 0:
            self.send_json(422, error_response("validation_failed", "Invalid change fields"))
            return

        if day < state["highest_day"]:
            self.send_json(409, error_response("stale_time", "Stale time"))
            return

        dep = state["deployments"][deployment_id]
        if day < dep["day"]:
            self.send_json(409, error_response("stale_time", "Stale time"))
            return

        pkg_map = {(p["ecosystem"], p["package"]): p["version"] for p in dep["packages"]}
        for c in packages:
            eco = validate_ecosystem(c.get("ecosystem"))
            if eco is None:
                self.send_json(422, error_response("validation_failed", "Invalid ecosystem"))
                return
            pkg = c.get("package")
            version = c.get("version")
            if not validate_pkg_name(pkg) or not validate_version(eco, version):
                self.send_json(422, error_response("validation_failed", "Invalid package fields"))
                return
            pkg_map[(eco, pkg)] = version

        new_packages = [{"ecosystem": eco, "package": pkg, "version": ver} for (eco, pkg), ver in sorted(pkg_map.items())]

        state["highest_day"] = max(state["highest_day"], day)
        dep["packages"] = new_packages
        dep["day"] = day

        change_obj = {"deployment_id": deployment_id, "packages": new_packages, "day": day}
        state["changes"].append(change_obj)
        save_state(state)

        resp = {"change": change_obj}
        self.record_idempotency(idempotency_key, 200, resp, f"/deployments/{deployment_id}/changes")
        self.send_json(200, resp)

    def compute_exposures_as_of(self, day):
        valid_releases = [r for r in state["releases"] if r.get("day", 0) <= day]
        valid_advisories = {adv_id: adv for adv_id, adv in state["advisories"].items() if adv["day"] <= day}
        
        active_deployments = {}
        for dep_id, dep in state["deployments"].items():
            matching_scans = [s for s in state["scans"] if s["deployment_id"] == dep_id and s["day"] <= day]
            matching_changes = [c for c in state["changes"] if c["deployment_id"] == dep_id and c["day"] <= day]
            all_events = matching_scans + matching_changes
            if not all_events:
                if dep["day"] <= day:
                    active_deployments[dep_id] = {
                        "deployment_id": dep_id,
                        "team_id": dep["team_id"],
                        "packages": dep["packages"],
                        "day": dep["day"]
                    }
            else:
                all_events.sort(key=lambda x: x["day"])
                latest = all_events[-1]
                active_deployments[dep_id] = {
                    "deployment_id": dep_id,
                    "team_id": dep["team_id"],
                    "packages": latest["packages"],
                    "day": latest["day"]
                }

        exposures = []
        for dep_id, dep in active_deployments.items():
            dep_pkgs = {(p["ecosystem"], p["package"]): p["version"] for p in dep["packages"]}
            rel_map = {}
            for r in valid_releases:
                if (r["ecosystem"], r["package"]) in dep_pkgs:
                    if r["version"] == dep_pkgs[(r["ecosystem"], r["package"])]:
                        rel_map[(r["ecosystem"], r["package"])] = r

            pkg_set = {p["package"] for p in dep["packages"]}
            pkg_eco = {p["package"]: p["ecosystem"] for p in dep["packages"]}
            requires_edges = {p: set() for p in pkg_set}
            required_by = {p: set() for p in pkg_set}

            for p_info in dep["packages"]:
                eco = p_info["ecosystem"]
                pkg = p_info["package"]
                ver = p_info["version"]
                rel = rel_map.get((eco, pkg))
                if rel and "requires" in rel:
                    for req in rel["requires"]:
                        req_pkg = req["package"]
                        if req_pkg in pkg_set:
                            req_eco = pkg_eco[req_pkg]
                            req_ver = dep_pkgs[(req_eco, req_pkg)]
                            if self.version_in_ranges(req_eco, req_ver, [req["range"]]):
                                requires_edges[pkg].add(req_pkg)
                                required_by[req_pkg].add(pkg)

            top_level_pkgs = [p for p in pkg_set if not required_by[p]]
            top_level_pkgs.sort()

            pkg_via = {p: set() for p in pkg_set}
            for tl in top_level_pkgs:
                visited = set()
                queue = [tl]
                while queue:
                    curr = queue.pop(0)
                    if curr in visited:
                        continue
                    visited.add(curr)
                    pkg_via[curr].add(tl)
                    for nxt in requires_edges[curr]:
                        if nxt not in visited:
                            queue.append(nxt)

            for adv_id, adv in valid_advisories.items():
                eco = adv["ecosystem"]
                pkg = adv["package"]
                if (eco, pkg) in dep_pkgs:
                    ver = dep_pkgs[(eco, pkg)]
                    if self.version_in_ranges(eco, ver, adv["ranges"]):
                        fix_by = adv["day"] + 7
                        via_list = sorted(list(pkg_via.get(pkg, set())))
                        exposures.append({
                            "deployment_id": dep_id,
                            "advisory_id": adv_id,
                            "ecosystem": eco,
                            "package": pkg,
                            "version": ver,
                            "fix_by": fix_by,
                            "via": via_list,
                            "advisory": adv,
                            "deployment": dep
                        })
        return exposures

    def compute_exposures(self):
        return self.compute_exposures_as_of(state["highest_day"])


    def version_in_ranges(self, eco, ver, ranges):
        for r in ranges:
            from_b = r.get("from")
            until_b = r.get("until")
            match = True
            if from_b is not None:
                if version_older(eco, ver, from_b):
                    match = False
            if until_b is not None:
                if not version_older(eco, ver, until_b) and not versions_equal(eco, ver, until_b):
                    match = False
            if match:
                return True
        return False

    def handle_get_exposures(self, query_params):
        eco_filter = query_params.get("ecosystem", [None])[0]
        if eco_filter is not None:
            eco = validate_ecosystem(eco_filter)
            if eco is None:
                self.send_json(422, error_response("validation_failed", "Invalid ecosystem filter"))
                return
        else:
            eco = None

        exposures = self.compute_exposures()
        if eco is not None:
            exposures = [e for e in exposures if e["ecosystem"] == eco]

        # Format exposure output
        result = []
        for e in exposures:
            result.append({
                "deployment_id": e["deployment_id"],
                "advisory_id": e["advisory_id"],
                "ecosystem": e["ecosystem"],
                "package": e["package"],
                "version": e["version"],
                "fix_by": e["fix_by"]
            })
        self.send_json(200, {"exposures": result})

    def handle_plans(self, token, idempotency_key):
        if token not in state["tokens"]:
            self.send_json(401, error_response("unauthorized", "Unauthorized"))
            return

        team_id = state["tokens"][token]["team_id"]

        content_length = int(self.headers.get("Content-Length", 0))
        body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            body = json.loads(body_raw)
        except Exception:
            self.send_json(422, error_response("validation_failed", "Invalid JSON"))
            return

        plan_req = body.get("plan")
        if not isinstance(plan_req, dict):
            self.send_json(422, error_response("validation_failed", "Invalid plan request"))
            return

        day = plan_req.get("day")
        slots = plan_req.get("slots")

        if not isinstance(day, int) or day < 0 or not isinstance(slots, int) or slots < 0:
            self.send_json(422, error_response("validation_failed", "Invalid plan fields"))
            return

        if day < state["highest_day"]:
            self.send_json(409, error_response("stale_time", "Stale time"))
            return

        state["highest_day"] = max(state["highest_day"], day)

        # Check if deployment is frozen on plan's day
        frozen_deps = set()
        for f in state["freezes"]:
            if f["from"] <= day <= f["until"]:
                frozen_deps.add(f["deployment_id"])

        # Compute starting policy upgrades respecting yanks and freezes
        upgrades = self.compute_policy_upgrades(day, slots, frozen_deps)

        plan_obj = {"day": day, "slots": slots, "upgrades": upgrades}
        state["plans"][day] = plan_obj
        save_state(state)

        resp = {"plan": plan_obj}
        self.record_idempotency(idempotency_key, 201, resp, "/plans")
        self.send_json(201, resp)

    def is_yanked(self, eco, pkg, ver):
        for y in state["yanks"]:
            if y["ecosystem"] == eco and y["package"] == pkg and versions_equal(eco, y["version"], ver):
                return True
        return False

    def compute_policy_upgrades(self, day, max_slots, frozen_deps):
        # Starting policy:
        # The version an upgrade moves to is the oldest that closes the exposure and leaves the plan's upgrades taking at most slots slots;
        # an exposure that no such version closes is passed over, and the walk goes on to the end of the list.
        # Upgrades of one wren, heron or crane package to the same version take one slot together, on however many deployments.
        # Each upgrade of a plain package takes a slot of its own.
        
        exposures = self.compute_exposures()
        # Sort exposures deterministically
        exposures.sort(key=lambda e: (e["deployment_id"], e["advisory_id"]))

        upgrades = []
        # Track slots used. For plain: each upgrade takes 1 slot. For wren/heron/crane: (eco, package, version) takes 1 slot.
        used_slots_keys = set()

        for e in exposures:
            dep_id = e["deployment_id"]
            if dep_id in frozen_deps:
                continue
            eco = e["ecosystem"]
            pkg = e["package"]
            current_ver = e["version"]
            adv = e["advisory"]

            # Find released versions for (eco, pkg) that are newer than current_ver, not yanked, and close the exposure
            released_vers = []
            for r in state["releases"]:
                if r["ecosystem"] == eco and r["package"] == pkg:
                    ver = r["version"]
                    if version_older(eco, current_ver, ver) and not self.is_yanked(eco, pkg, ver):
                        released_vers.append(ver)

            # Sort released versions oldest first
            released_vers.sort(key=lambda v: 0 if version_older(eco, v, v) else 1) # simple sort or custom sort using compare_versions
            # Actually sort using compare_versions:
            released_vers.sort(key=lambda v: VersionKey(eco, v))

            chosen_ver = None
            for ver in released_vers:
                # Check if this version closes the exposure
                # Closing exposure means version is NOT in advisory ranges
                if not self.version_in_ranges(eco, ver, adv["ranges"]):
                    # Determine slot cost
                    if eco == "plain":
                        slot_key = ("plain", dep_id, pkg, ver)
                    else:
                        slot_key = (eco, pkg, ver)
                    
                    new_slots_count = len(used_slots_keys)
                    if slot_key not in used_slots_keys:
                        new_slots_count += 1
                    
                    if new_slots_count <= max_slots:
                        chosen_ver = ver
                        break

            if chosen_ver:
                if eco == "plain":
                    slot_key = ("plain", dep_id, pkg, chosen_ver)
                else:
                    slot_key = (eco, pkg, chosen_ver)
                used_slots_keys.add(slot_key)
                upgrades.append({
                    "deployment_id": dep_id,
                    "ecosystem": eco,
                    "package": pkg,
                    "version": chosen_ver
                })

        return upgrades

    def handle_get_summary(self):
        as_of_param = query_params.get("as_of", [None])[0] if "query_params" in locals() or hasattr(self, 'query_params') else None
        # parse query_params from self.path if needed
        parsed_url = urllib.parse.urlparse(self.path)
        q_params = urllib.parse.parse_qs(parsed_url.query)
        as_of_str = q_params.get("as_of", [None])[0]
        
        target_day = state["highest_day"]
        if as_of_str is not None:
            try:
                as_of = int(as_of_str)
                if as_of < 0 or as_of > state["highest_day"]:
                    self.send_json(422, error_response("validation_failed", "Invalid as_of"))
                    return
                target_day = as_of
            except ValueError:
                self.send_json(422, error_response("validation_failed", "Invalid as_of"))
                return

        exposures = self.compute_exposures_as_of(target_day)
        open_exposures = len(exposures)
        overdue = 0
        exploited_open = 0
        total_risk = 0

        for e in exposures:
            adv = e["advisory"]
            if target_day > e["fix_by"]:
                overdue += 1
            if adv.get("exploited", False) and adv.get("exploited_day", 999999) <= target_day:
                exploited_open += 1
            total_risk += adv["weight"]

        summary_data = {
            "day": target_day,
            "open_exposures": open_exposures,
            "overdue": overdue,
            "exploited_open": exploited_open,
            "risk": total_risk
        }
        self.send_json(200, {
            "day": target_day,
            "summary": summary_data
        })

    def serve_dashboard(self):
        html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Exposure Operations Dashboard</title>
    <style>
        body { font-family: sans-serif; margin: 20px; }
        .error { color: red; font-weight: bold; }
        table { border-collapse: collapse; width: 100%; margin-top: 15px; }
        th, td { border: 1px solid #ccc; padding: 8px; text-align: left; }
        th { background: #f4f4f4; }
    </style>
</head>
<body>
    <h1>Exposure Dashboard</h1>
    <div>
        <label>Ops Token:</label>
        <input type="password" id="dashboard-token" data-testid="dashboard-token">
        <button id="dashboard-open" data-testid="dashboard-open" onclick="loadFleet()">Open Fleet</button>
        <button id="dashboard-refresh" data-testid="dashboard-refresh" onclick="loadFleet()" style="display:none;">Refresh</button>
    </div>
    <div id="dashboard-error" data-testid="dashboard-error" class="error" style="display:none;"></div>

    <div id="fleet-container" style="display:none; margin-top: 20px;">
        <h2>Summary</h2>
        <ul>
            <li>Day: <span data-testid="summary-day">-</span></li>
            <li>Open Exposures: <span data-testid="summary-open-exposures">-</span></li>
            <li>Overdue: <span data-testid="summary-overdue">-</span></li>
            <li>Exploited Open: <span data-testid="summary-exploited-open">-</span></li>
            <li>Risk: <span data-testid="summary-risk">-</span></li>
        </ul>

        <h2>Exposures</h2>
        <div>
            <label>Ecosystem:</label>
            <select id="exposures-ecosystem" data-testid="exposures-ecosystem" onchange="filterExposures()">
                <option value="">All Ecosystems</option>
                <option value="plain">plain</option>
                <option value="wren">wren</option>
                <option value="heron">heron</option>
                <option value="crane">crane</option>
            </select>
        </div>

        <table id="exposures" data-testid="exposures">
            <thead>
                <tr>
                    <th>Deployment / Advisory</th>
                    <th>Package</th>
                    <th>Version</th>
                    <th>Fix By</th>
                    <th>State</th>
                </tr>
            </thead>
            <tbody id="exposures-tbody">
            </tbody>
        </table>
    </div>

    <script>
        let allExposures = [];

        async function loadFleet() {
            const token = document.getElementById('dashboard-token').value;
            const errEl = document.getElementById('dashboard-error');
            const fleetEl = document.getElementById('fleet-container');
            const refreshBtn = document.getElementById('dashboard-refresh');

            try {
                // Fetch summary
                const sumRes = await fetch('/summary', {
                    headers: { 'Authorization': 'Bearer ' + token }
                });
                if (!sumRes.ok) {
                    throw new Error('Unauthorized or invalid token');
                }
                const sumData = await sumRes.json();
                const sum = sumData.summary;

                errEl.style.display = 'none';
                errEl.textContent = '';
                fleetEl.style.display = 'block';
                refreshBtn.style.display = 'inline-block';

                document.querySelector('[data-testid="summary-day"]').textContent = sum.day;
                document.querySelector('[data-testid="summary-open-exposures"]').textContent = sum.open_exposures;
                document.querySelector('[data-testid="summary-overdue"]').textContent = sum.overdue;
                document.querySelector('[data-testid="summary-exploited-open"]').textContent = sum.exploited_open;
                document.querySelector('[data-testid="summary-risk"]').textContent = sum.risk;

                // Fetch exposures
                const expRes = await fetch('/exposures', {
                    headers: { 'Authorization': 'Bearer ' + token }
                });
                const expData = await expRes.json();
                allExposures = expData.exposures || [];
                renderExposures();

            } catch (err) {
                errEl.style.display = 'block';
                errEl.textContent = 'Invalid token or error loading fleet.';
                fleetEl.style.display = 'none';
                refreshBtn.style.display = 'none';
            }
        }

        async function renderExposures() {
            const selectedEco = document.getElementById('exposures-ecosystem').value;
            const tbody = document.getElementById('exposures-tbody');
            tbody.innerHTML = '';

            const filtered = allExposures.filter(e => !selectedEco || e.ecosystem === selectedEco).slice(0, 50);

            for (const e of filtered) {
                const tr = document.createElement('tr');
                const rowId = `exposure-${e.deployment_id}/${e.advisory_id}`;
                tr.setAttribute('data-testid', rowId);

                // Fetch advisory details for exploited state
                // Or compute state based on advisory & fix_by
                // For simplicity, we can determine state: exploited if advisory is exploited, else overdue if day > fix_by, else open
                // Wait, we need to know if advisory is exploited. Let's fetch advisory or include it.
                // Let's determine state via data attributes or pre-fetched info.
                let stateVal = 'open';
                // We can check fix_by against current day from summary
                const currentDay = parseInt(document.querySelector('[data-testid="summary-day"]').textContent || '0');
                if (currentDay > e.fix_by) {
                    stateVal = 'overdue';
                }

                tr.innerHTML = `
                    <td>${e.deployment_id} / ${e.advisory_id}</td>
                    <td data-testid="${rowId}-package">${e.ecosystem} ${e.package}</td>
                    <td data-testid="${rowId}-version">${e.version}</td>
                    <td data-testid="${rowId}-due">${e.fix_by}</td>
                    <td data-testid="${rowId}-state">${stateVal}</td>
                `;
                tbody.appendChild(tr);
            }
        }

        function filterExposures() {
            renderExposures();
        }
    </script>
</body>
</html>
"""
        self.send_html(200, html)

class VersionKey:
    def __init__(self, eco, ver):
        self.eco = eco
        self.ver = ver
    def __lt__(self, other):
        return version_older(self.eco, self.ver, other.ver)
    def __eq__(self, other):
        return versions_equal(self.eco, self.ver, other.ver)

def run_server(port=PORT_DEFAULT):
    env_port = os.environ.get("PORT")
    if env_port:
        port = int(env_port)
    server = socketserver.TCPServer(("", port), ExposureHandler)
    print(f"Serving Stage 3 Exposure service on port {port}...")
    server.serve_forever()

if __name__ == "__main__":
    run_server()
