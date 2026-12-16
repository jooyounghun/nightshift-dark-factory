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
        "idempotency": {}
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

def validate_version(v):
    if not isinstance(v, str):
        return False
    if not re.match(r"^(?:0|[1-9]\d{0,8})\.(?:0|[1-9]\d{0,8})\.(?:0|[1-9]\d{0,8})$", v):
        return False
    return True

def validate_pkg_name(name):
    if not isinstance(name, str):
        return False
    return bool(re.match(r"^[a-z0-9][a-z0-9-]{0,63}$", name))

def validate_id(id_str):
    if not isinstance(id_str, str):
        return False
    return bool(re.match(r"^[A-Za-z0-9_.:-]{1,64}$", id_str))

class ExposureHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def handle_request(self, method):
        parsed_url = urllib.parse.urlparse(self.path)
        path = parsed_url.path
        query_params = urllib.parse.parse_qs(parsed_url.query)

        if method == "GET" and path == "/health":
            self.send_json(200, {})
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
                if not self.validate_reset_body(body):
                    self.send_json(422, error_response("validation_failed", "Invalid reset body"))
                    return
                new_st = {
                    "highest_day": 0,
                    "teams": {},
                    "deployments": {},
                    "tokens": {},
                    "feed_token": body.get("feed_token"),
                    "scanner_token": body.get("scanner_token"),
                    "ops_token": body.get("ops_token"),
                    "releases": [],
                    "advisories": {},
                    "scans": [],
                    "changes": [],
                    "plans": {},
                    "idempotency": {}
                }
                if body.get("feed_token"):
                    new_st["tokens"][body["feed_token"]] = {"role": "feed", "team_id": None, "caller_id": "feed"}
                if body.get("scanner_token"):
                    new_st["tokens"][body["scanner_token"]] = {"role": "scanner", "team_id": None, "caller_id": "scanner"}
                if body.get("ops_token"):
                    new_st["tokens"][body["ops_token"]] = {"role": "ops", "team_id": None, "caller_id": "ops"}
                
                for t in body.get("teams", []):
                    tid = t["team_id"]
                    tok = t["token"]
                    new_st["teams"][tid] = {"team_id": tid, "token": tok}
                    new_st["tokens"][tok] = {"role": "team", "team_id": tid, "caller_id": f"team_{tid}"}
                
                for d in body.get("deployments", []):
                    did = d["deployment_id"]
                    tid = d["team_id"]
                    crit = d["criticality"]
                    wins = d["windows"]
                    new_st["deployments"][did] = {
                        "deployment_id": did,
                        "team_id": tid,
                        "criticality": crit,
                        "windows": wins,
                        "packages": [],
                        "last_scan_day": None
                    }
                state.clear()
                state.update(new_st)
                save_state(state)
            self.send_response(204)
            self.end_headers()
            return

        if method == "GET" and path == "/_test/export":
            with lock:
                self.send_json(200, state)
            return

        if method == "POST" and path == "/_test/import":
            content_length = int(self.headers.get("Content-Length", 0))
            body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
            try:
                imported = json.loads(body_raw)
            except Exception:
                self.send_json(422, error_response("validation_failed", "Invalid JSON"))
                return
            with lock:
                if not isinstance(imported, dict) or "highest_day" not in imported:
                    self.send_json(422, error_response("validation_failed", "Invalid export format"))
                    return
                state.clear()
                state.update(imported)
                save_state(state)
            self.send_response(204)
            self.end_headers()
            return

        auth_header = self.headers.get("Authorization", "")
        token = None
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
        
        if not token:
            self.send_json(401, error_response("unauthenticated", "Missing or invalid token"))
            return

        with lock:
            token_info = state["tokens"].get(token)
            if not token_info:
                self.send_json(401, error_response("unauthenticated", "Unknown token"))
                return
            caller_role = token_info["role"]
            caller_id = token_info["caller_id"]
            caller_team_id = token_info["team_id"]

        body = None
        if method in ["POST", "PUT", "PATCH"]:
            content_length = int(self.headers.get("Content-Length", 0))
            body_raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
            try:
                body = json.loads(body_raw)
            except Exception:
                self.send_json(422, error_response("validation_failed", "Invalid JSON body"))
                return
            if not isinstance(body, dict):
                self.send_json(422, error_response("validation_failed", "Body must be a JSON object"))
                return

        idempotency_key = self.headers.get("Idempotency-Key")
        mutating = method == "POST"
        if mutating:
            if not idempotency_key or not isinstance(idempotency_key, str) or not (1 <= len(idempotency_key) <= 200):
                self.send_json(422, error_response("validation_failed", "Missing or invalid Idempotency-Key"))
                return
            
            with lock:
                if caller_id not in state["idempotency"]:
                    state["idempotency"][caller_id] = {}
                caller_idem = state["idempotency"][caller_id]
                
                if idempotency_key in caller_idem:
                    stored = caller_idem[idempotency_key]
                    if stored["path"] != path or stored["body"] != body:
                        self.send_json(409, error_response("idempotency_key_reuse", "Idempotency key reused with different request"))
                        return
                    self.send_json(stored["status"], stored["response"])
                    return

        request_day = None
        if body and "day" in body:
            request_day = body["day"]
            if not isinstance(request_day, int) or request_day < 0:
                self.send_json(422, error_response("validation_failed", "Invalid day"))
                return
            with lock:
                if request_day < state["highest_day"]:
                    self.send_json(409, error_response("stale_time", "Request day is lower than highest accepted day"))
                    return

        response_status, response_data = self.route_dispatch(method, path, query_params, body, caller_role, caller_id, caller_team_id, request_day)

        if mutating and idempotency_key:
            with lock:
                state["idempotency"][caller_id][idempotency_key] = {
                    "path": path,
                    "body": body,
                    "status": response_status,
                    "response": response_data
                }
                if request_day is not None and response_status in [200, 201]:
                    if request_day > state["highest_day"]:
                        state["highest_day"] = request_day
                save_state(state)
        elif response_status in [200, 201] and request_day is not None:
            with lock:
                if request_day > state["highest_day"]:
                    state["highest_day"] = request_day
                save_state(state)

        self.send_json(response_status, response_data)

    def validate_reset_body(self, body):
        if not isinstance(body, dict):
            return False
        if not all(k in body for k in ["teams", "deployments", "feed_token", "scanner_token", "ops_token"]):
            return False
        if not isinstance(body["teams"], list) or not isinstance(body["deployments"], list):
            return False
        for t in body["teams"]:
            if not isinstance(t, dict) or "team_id" not in t or "token" not in t:
                return False
            if not validate_id(t["team_id"]) or not isinstance(t["token"], str) or not t["token"]:
                return False
        for d in body["deployments"]:
            if not isinstance(d, dict) or not all(k in d for k in ["deployment_id", "team_id", "criticality", "windows"]):
                return False
            if not validate_id(d["deployment_id"]) or not validate_id(d["team_id"]):
                return False
            if not isinstance(d["criticality"], int) or not (1 <= d["criticality"] <= 5):
                return False
            if not isinstance(d["windows"], list) or not d["windows"]:
                return False
            if not all(isinstance(w, int) and 0 <= w <= 6 for w in d["windows"]):
                return False
        return True

    def route_dispatch(self, method, path, query_params, body, role, caller_id, team_id, request_day):
        if method == "POST" and path == "/tokens":
            if role != "ops":
                return 403, error_response("forbidden", "Only ops can issue tokens")
            if not self.check_extra_fields(body, ["team_id", "token", "day", "role", "feed", "scanner"]):
                return 422, error_response("validation_failed", "Invalid fields")
            
            target_tid = body.get("team_id")
            new_token = body.get("token")
            if not new_token or not isinstance(new_token, str):
                return 422, error_response("validation_failed", "Missing or invalid token")
            
            with lock:
                if new_token in state["tokens"]:
                    return 409, error_response("token_taken", "Token already taken")
                
                if target_tid:
                    if target_tid not in state["teams"]:
                        return 404, error_response("not_found", "Unknown team")
                    target_role = "team"
                elif body.get("feed") or body.get("role") == "feed":
                    target_role = "feed"
                    target_tid = None
                elif body.get("scanner") or body.get("role") == "scanner":
                    target_role = "scanner"
                    target_tid = None
                else:
                    return 422, error_response("validation_failed", "Must specify team_id, feed, or scanner")

                if target_role == "feed" and state["feed_token"]:
                    state["tokens"].pop(state["feed_token"], None)
                    state["feed_token"] = new_token
                elif target_role == "scanner" and state["scanner_token"]:
                    state["tokens"].pop(state["scanner_token"], None)
                    state["scanner_token"] = new_token
                elif target_role == "team":
                    old_tok = state["teams"][target_tid]["token"]
                    state["tokens"].pop(old_tok, None)
                    state["teams"][target_tid]["token"] = new_token

                state["tokens"][new_token] = {"role": target_role, "team_id": target_tid, "caller_id": f"team_{target_tid}" if target_role == "team" else target_role}
                save_state(state)

            return 200, {"token": {"team_id": target_tid, "day": request_day} if target_role == "team" else {"day": request_day}}

        if method == "POST" and path == "/releases":
            if role != "feed":
                return 403, error_response("forbidden", "Only feed can release packages")
            if not self.check_extra_fields(body, ["package", "version", "day"]):
                return 422, error_response("validation_failed", "Invalid fields")
            pkg = body.get("package")
            ver = body.get("version")
            if not validate_pkg_name(pkg) or not validate_version(ver):
                return 422, error_response("validation_failed", "Invalid package name or version")
            
            with lock:
                for r in state["releases"]:
                    if r["package"] == pkg and r["version"] == ver:
                        return 409, error_response("already_released", "Package version already released")
                rel = {"package": pkg, "version": ver, "day": request_day}
                state["releases"].append(rel)
                save_state(state)
            return 201, {"release": rel}

        if method == "POST" and path == "/advisories":
            if role != "feed":
                return 403, error_response("forbidden", "Only feed can publish advisories")
            if not self.check_extra_fields(body, ["advisory_id", "package", "ranges", "severity", "likelihood", "day"]):
                return 422, error_response("validation_failed", "Invalid fields")
            adv_id = body.get("advisory_id")
            pkg = body.get("package")
            ranges = body.get("ranges")
            severity = body.get("severity")
            likelihood = body.get("likelihood")

            if not validate_id(adv_id) or not validate_pkg_name(pkg):
                return 422, error_response("validation_failed", "Invalid advisory_id or package")
            if not isinstance(severity, int) or not (0 <= severity <= 100):
                return 422, error_response("validation_failed", "Invalid severity")
            if not isinstance(likelihood, int) or not (0 <= likelihood <= 1000):
                return 422, error_response("validation_failed", "Invalid likelihood")
            if not isinstance(ranges, list) or not (1 <= len(ranges) <= 10):
                return 422, error_response("validation_failed", "Invalid ranges count")

            parsed_ranges = []
            for rng in ranges:
                if not isinstance(rng, dict) or not all(k in rng for k in ["introduced", "fixed"]):
                    return 422, error_response("validation_failed", "Invalid range structure")
                intro = rng["introduced"]
                fixed = rng["fixed"]
                if intro is not None and not validate_version(intro):
                    return 422, error_response("validation_failed", "Invalid introduced version")
                if fixed is not None and not validate_version(fixed):
                    return 422, error_response("validation_failed", "Invalid fixed version")
                parsed_ranges.append({"introduced": intro, "fixed": fixed})

            with lock:
                if adv_id in state["advisories"]:
                    return 409, error_response("already_exists", "Advisory already exists")
                
                adv = {
                    "advisory_id": adv_id,
                    "package": pkg,
                    "ranges": parsed_ranges,
                    "severity": severity,
                    "likelihood": likelihood,
                    "published_day": request_day,
                    "exploited_day": None
                }
                state["advisories"][adv_id] = adv
                save_state(state)
            return 201, {"advisory": adv}

        m = re.match(r"^/advisories/([^/]+)/exploited$", path)
        if method == "POST" and m:
            if role != "feed":
                return 403, error_response("forbidden", "Only feed can flag exploited")
            adv_id = m.group(1)
            if not self.check_extra_fields(body, ["day"]):
                return 422, error_response("validation_failed", "Invalid fields")
            
            with lock:
                if adv_id not in state["advisories"]:
                    return 404, error_response("not_found", "Advisory not found")
                adv = state["advisories"][adv_id]
                if adv["exploited_day"] is not None:
                    return 409, error_response("already_exploited", "Advisory already exploited")
                adv["exploited_day"] = request_day
                save_state(state)
            return 200, {"advisory": adv}

        m = re.match(r"^/advisories/([^/]+)$", path)
        if method == "GET" and m:
            if role != "ops":
                return 403, error_response("forbidden", "Only ops can read advisory details")
            adv_id = m.group(1)
            with lock:
                if adv_id not in state["advisories"]:
                    return 404, error_response("not_found", "Advisory not found")
                return 200, {"advisory": state["advisories"][adv_id]}

        m = re.match(r"^/deployments/([^/]+)/scans$", path)
        if method == "POST" and m:
            if role != "scanner":
                return 403, error_response("forbidden", "Only scanner can report scans")
            did = m.group(1)
            if not self.check_extra_fields(body, ["day", "packages"]):
                return 422, error_response("validation_failed", "Invalid fields")
            pkgs = body.get("packages")
            if not isinstance(pkgs, list):
                return 422, error_response("validation_failed", "Packages must be a list")

            parsed_pkgs = []
            seen_pkgs = set()
            for p in pkgs:
                if not isinstance(p, dict) or not all(k in p for k in ["package", "version"]):
                    return 422, error_response("validation_failed", "Invalid package entry")
                pname = p["package"]
                pver = p["version"]
                if not validate_pkg_name(pname) or not validate_version(pver):
                    return 422, error_response("validation_failed", "Invalid package name or version")
                if pname in seen_pkgs:
                    return 422, error_response("validation_failed", "Duplicate package in scan")
                seen_pkgs.add(pname)
                parsed_pkgs.append({"package": pname, "version": pver})

            with lock:
                if did not in state["deployments"]:
                    return 404, error_response("not_found", "Deployment not found")
                
                released_set = {(r["package"], r["version"]) for r in state["releases"]}
                for p in parsed_pkgs:
                    if (p["package"], p["version"]) not in released_set:
                        return 409, error_response("unknown_release", f"Release {p['package']} {p['version']} not found")

                dep = state["deployments"][did]
                dep["packages"] = parsed_pkgs
                dep["last_scan_day"] = request_day
                save_state(state)
            return 200, {"deployment": dep}

        m = re.match(r"^/deployments/([^/]+)$", path)
        if method == "GET" and m:
            did = m.group(1)
            with lock:
                if did not in state["deployments"]:
                    return 404, error_response("not_found", "Deployment not found")
                dep = state["deployments"][did]
                if role == "team" and dep["team_id"] != team_id:
                    return 404, error_response("not_found", "Deployment not found")
                if role not in ["team", "ops"]:
                    return 403, error_response("forbidden", "Forbidden")
                return 200, {"deployment": dep}

        m = re.match(r"^/deployments/([^/]+)/changes$", path)
        if method == "POST" and m:
            if role != "ops":
                return 403, error_response("forbidden", "Only ops can change deployments")
            did = m.group(1)
            if not self.check_extra_fields(body, ["day", "criticality", "windows"]):
                return 422, error_response("validation_failed", "Invalid fields")
            
            crit = body.get("criticality")
            wins = body.get("windows")
            if crit is None and wins is None:
                return 422, error_response("validation_failed", "Must specify criticality or windows")
            if crit is not None and (not isinstance(crit, int) or not (1 <= crit <= 5)):
                return 422, error_response("validation_failed", "Invalid criticality")
            if wins is not None and (not isinstance(wins, list) or not wins or not all(isinstance(w, int) and 0 <= w <= 6 for w in wins)):
                return 422, error_response("validation_failed", "Invalid windows")

            with lock:
                if did not in state["deployments"]:
                    return 404, error_response("not_found", "Deployment not found")
                dep = state["deployments"][did]
                if crit is not None:
                    dep["criticality"] = crit
                if wins is not None:
                    dep["windows"] = wins
                save_state(state)
            return 200, {"deployment": dep}

        if method == "GET" and path == "/exposures":
            if role not in ["team", "ops"]:
                return 403, error_response("forbidden", "Forbidden")
            
            target_dep_id = query_params.get("deployment_id", [None])[0]
            limit_str = query_params.get("limit", ["100"])[0]
            after_str = query_params.get("after", [None])[0]

            try:
                limit = int(limit_str)
            except Exception:
                return 422, error_response("validation_failed", "Invalid limit")
            if not (1 <= limit <= 500):
                return 422, error_response("validation_failed", "Limit out of range")

            if after_str is not None:
                if "/" not in after_str:
                    return 422, error_response("validation_failed", "Invalid after parameter")

            with lock:
                if target_dep_id is not None:
                    if target_dep_id not in state["deployments"]:
                        return 404, error_response("not_found", "Deployment not found")
                    if role == "team" and state["deployments"][target_dep_id]["team_id"] != team_id:
                        return 404, error_response("not_found", "Deployment not found")

                exposures = self.compute_exposures(role, team_id, target_dep_id)
                exposures.sort(key=lambda x: (x["deployment_id"], x["advisory_id"]))

                if after_str is not None:
                    after_parts = after_str.split("/", 1)
                    after_key = (after_parts[0], after_parts[1])
                    exposures = [e for e in exposures if (e["deployment_id"], e["advisory_id"]) > after_key]

                has_more = len(exposures) > limit
                if has_more:
                    exposures = exposures[:limit]

            return 200, {"exposures": exposures, "has_more": has_more}

        if method == "POST" and path == "/plans":
            if role != "ops":
                return 403, error_response("forbidden", "Only ops can create plans")
            if not self.check_extra_fields(body, ["day", "slots"]):
                return 422, error_response("validation_failed", "Invalid fields")
            day = request_day
            slots = body.get("slots")
            if not isinstance(slots, int) or not (0 <= slots <= 1000):
                return 422, error_response("validation_failed", "Invalid slots")

            with lock:
                if str(day) in state["plans"] or day in state["plans"]:
                    return 409, error_response("already_planned", "Plan already exists for this day")

                plan = self.generate_plan(day, slots)
                state["plans"][str(day)] = plan
                save_state(state)
            return 201, {"plan": plan}

        if method == "GET" and path == "/summary":
            if role != "ops":
                return 403, error_response("forbidden", "Only ops can view summary")
            with lock:
                summary = self.compute_summary(state["highest_day"])
            return 200, summary

        return 404, error_response("not_found", "Endpoint not found")

    def check_extra_fields(self, body, allowed):
        if not isinstance(body, dict):
            return False
        for k in body.keys():
            if k not in allowed:
                return False
        return True

    def compute_exposures(self, role, team_id, filter_dep_id):
        open_exp = []
        highest_day = state["highest_day"]

        for did, dep in state["deployments"].items():
            if filter_dep_id and did != filter_dep_id:
                continue
            if role == "team" and dep["team_id"] != team_id:
                continue
            
            if dep["last_scan_day"] is None:
                continue

            run_map = {p["package"]: p["version"] for p in dep["packages"]}

            for adv_id, adv in state["advisories"].items():
                pkg = adv["package"]
                if pkg not in run_map:
                    continue
                ver = run_map[pkg]
                if self.version_in_ranges(ver, adv["ranges"]):
                    opened_day = max(adv["published_day"], dep["last_scan_day"])
                    severity = adv["severity"]
                    fix_by = opened_day + (7 if severity >= 90 else (30 if severity >= 70 else (90 if severity >= 40 else 180)))
                    exploited = adv["exploited_day"] is not None and adv["exploited_day"] <= highest_day
                    overdue = highest_day > fix_by

                    open_exp.append({
                        "deployment_id": did,
                        "advisory_id": adv_id,
                        "package": pkg,
                        "version": ver,
                        "opened_day": opened_day,
                        "fix_by": fix_by,
                        "exploited": exploited,
                        "overdue": overdue,
                        "severity": severity,
                        "criticality": dep["criticality"]
                    })
        return open_exp

    def version_in_ranges(self, ver, ranges):
        for rng in ranges:
            intro = rng["introduced"]
            fixed = rng["fixed"]
            if intro is not None and self.compare_versions(ver, intro) < 0:
                continue
            if fixed is not None and self.compare_versions(ver, fixed) >= 0:
                continue
            return True
        return False

    def compare_versions(self, v1, v2):
        parts1 = [int(x) for x in v1.split(".")]
        parts2 = [int(x) for x in v2.split(".")]
        if parts1 < parts2:
            return -1
        elif parts1 > parts2:
            return 1
        return 0

    def generate_plan(self, day, slots):
        d_mod_7 = day % 7
        exposures = self.compute_exposures("ops", None, None)
        
        candidates = []
        for e in exposures:
            did = e["deployment_id"]
            dep = state["deployments"][did]
            if d_mod_7 not in dep["windows"]:
                continue
            
            pkg = e["package"]
            current_ver = e["version"]
            adv = state["advisories"][e["advisory_id"]]

            newer_releases = [r["version"] for r in state["releases"] if r["package"] == pkg and self.compare_versions(r["version"], current_ver) > 0]
            newer_releases.sort(key=lambda v: [int(x) for x in v.split(".")])

            valid_upgrade = None
            for v in newer_releases:
                if not self.version_in_ranges(v, adv["ranges"]):
                    valid_upgrade = v
                    break

            if valid_upgrade:
                exploited_active = adv["exploited_day"] is not None and adv["exploited_day"] <= day
                overdue_active = day > e["fix_by"]
                weight = e["criticality"] * adv["severity"] * (10 if exploited_active else 1) * (5 if overdue_active else 1)
                candidates.append({
                    "deployment_id": did,
                    "advisory_id": e["advisory_id"],
                    "package": pkg,
                    "version": valid_upgrade,
                    "weight": weight
                })

        candidates.sort(key=lambda x: (-x["weight"], x["deployment_id"], x["advisory_id"]))

        upgrades = []
        taken_pairs = set()
        for c in candidates:
            if len(upgrades) >= slots:
                break
            pair = (c["deployment_id"], c["package"])
            if pair in taken_pairs:
                continue
            taken_pairs.add(pair)
            upgrades.append({
                "deployment_id": c["deployment_id"],
                "package": c["package"],
                "version": c["version"]
            })

        return {"day": day, "slots": slots, "upgrades": upgrades}

    def compute_summary(self, day):
        exposures = self.compute_exposures("ops", None, None)
        open_exposures_count = len(exposures)
        overdue_count = sum(1 for e in exposures if e["overdue"])
        exploited_open_count = sum(1 for e in exposures if e["exploited"])

        total_risk = 0
        for e in exposures:
            adv = state["advisories"][e["advisory_id"]]
            exploited_active = adv["exploited_day"] is not None and adv["exploited_day"] <= day
            overdue_active = day > e["fix_by"]
            weight = e["criticality"] * adv["severity"] * (10 if exploited_active else 1) * (5 if overdue_active else 1)
            total_risk += weight

        return {
            "day": day,
            "open_exposures": open_exposures_count,
            "overdue": overdue_count,
            "exploited_open": exploited_open_count,
            "risk": total_risk
        }

    def send_json(self, status, data):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        body = json.dumps(data).encode("utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

def run_server():
    port = int(os.environ.get("PORT", PORT_DEFAULT))
    server = socketserver.TCPServer(("0.0.0.0", port), ExposureHandler)
    print(f"Starting exposure server on port {port}...")
    server.serve_forever()

if __name__ == "__main__":
    run_server()
