import subprocess
import time
import urllib.request
import json
import os

# Start app.py in background
os.chdir("/home/hatch/workspace/hackathons/dark-factory/result/stage-1")
if os.path.exists("state.json"):
    os.remove("state.json")

proc = subprocess.Popen(["python3", "app.py"], env={**os.environ, "PORT": "8089"})
time.sleep(2)

base_url = "http://localhost:8089"

try:
    # 1. Health
    req = urllib.request.urlopen(f"{base_url}/health")
    assert req.status == 200
    print("GET /health PASSED")

    # 2. Reset test state
    reset_data = {
        "teams": [{"team_id": "t1", "token": "t1-token"}],
        "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]}],
        "feed_token": "feed-token",
        "scanner_token": "scanner-token",
        "ops_token": "ops-token"
    }
    req = urllib.request.urlopen(urllib.request.Request(
        f"{base_url}/_test/reset",
        data=json.dumps(reset_data).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST"
    ))
    assert req.status == 204
    print("POST /_test/reset PASSED")

    # 3. Post release (feed token)
    rel_data = {"package": "libz", "version": "1.0.0", "day": 0}
    req = urllib.request.urlopen(urllib.request.Request(
        f"{base_url}/releases",
        data=json.dumps(rel_data).encode("utf-8"),
        headers={"Authorization": "Bearer feed-token", "Content-Type": "application/json", "Idempotency-Key": "key-rel-1"},
        method="POST"
    ))
    assert req.status == 201
    print("POST /releases PASSED")

    # 4. Post advisory (feed token)
    adv_data = {
        "advisory_id": "A1",
        "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
        "severity": 75,
        "likelihood": 120,
        "day": 1
    }
    req = urllib.request.urlopen(urllib.request.Request(
        f"{base_url}/advisories",
        data=json.dumps(adv_data).encode("utf-8"),
        headers={"Authorization": "Bearer feed-token", "Content-Type": "application/json", "Idempotency-Key": "key-adv-1"},
        method="POST"
    ))
    assert req.status == 201
    print("POST /advisories PASSED")

    # 5. Report scan (scanner token)
    scan_data = {"day": 2, "packages": [{"package": "libz", "version": "1.0.0"}]}
    req = urllib.request.urlopen(urllib.request.Request(
        f"{base_url}/deployments/d1/scans",
        data=json.dumps(scan_data).encode("utf-8"),
        headers={"Authorization": "Bearer scanner-token", "Content-Type": "application/json", "Idempotency-Key": "key-scan-1"},
        method="POST"
    ))
    assert req.status == 200
    print("POST /deployments/d1/scans PASSED")

    # 6. Get exposures (ops token)
    req = urllib.request.urlopen(urllib.request.Request(
        f"{base_url}/exposures",
        headers={"Authorization": "Bearer ops-token"},
        method="GET"
    ))
    resp = json.loads(req.read().decode("utf-8"))
    assert len(resp["exposures"]) == 1
    assert resp["exposures"][0]["deployment_id"] == "d1"
    print("GET /exposures PASSED")

    # 7. Get summary (ops token)
    req = urllib.request.urlopen(urllib.request.Request(
        f"{base_url}/summary",
        headers={"Authorization": "Bearer ops-token"},
        method="GET"
    ))
    resp = json.loads(req.read().decode("utf-8"))
    assert resp["open_exposures"] == 1
    print("GET /summary PASSED")

    print("ALL STAGE 1 TESTS PASSED SUCCESSFULLY!")

finally:
    proc.terminate()
    proc.wait()
