import unittest
import urllib.request
import json
import subprocess
import time
import os

PORT = 8098
BASE_URL = f"http://localhost:{PORT}"

class Stage4Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proc = subprocess.Popen(
            ["python3", "app.py"],
            env={**os.environ, "PORT": str(PORT)},
            cwd="/home/hatch/workspace/hackathons/dark-factory/result/stage-4"
        )
        time.sleep(2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait()

    def request(self, method, path, headers=None, data=None):
        url = BASE_URL + path
        req_headers = {"Content-Type": "application/json"}
        if headers:
            req_headers.update(headers)
        body = json.dumps(data).encode("utf-8") if data is not None else None
        req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req) as resp:
                body_data = resp.read()
                return resp.status, json.loads(body_data.decode("utf-8")) if body_data else None
        except urllib.error.HTTPError as e:
            body_data = e.read()
            return e.code, json.loads(body_data.decode("utf-8")) if body_data else None

    def test_01_health_and_reset(self):
        status, data = self.request("GET", "/health")
        self.assertEqual(status, 200)

        reset_body = {
            "teams": [{"team_id": "t1", "token": "team-token"}],
            "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]}],
            "feed_token": "feed-token",
            "scanner_token": "scanner-token",
            "ops_token": "ops-token"
        }
        status, _ = self.request("POST", "/_test/reset", data=reset_body)
        self.assertEqual(status, 200)

    def test_02_advisory_amendment_and_withdrawal(self):
        # Publish advisory
        status, data = self.request("POST", "/advisories",
            headers={"Authorization": "Bearer feed-token", "Idempotency-Key": "adv-1"},
            data={"advisory": {"advisory_id": "A1", "ecosystem": "wren", "package": "libz", "day": 5, "severity": 50, "weight": 50, "ranges": [{"introduced": "1.0.0", "fixed": "1.5.0"}]}})
        self.assertEqual(status, 201)

        # Amend advisory
        status, data = self.request("POST", "/advisories/A1/amendments",
            headers={"Authorization": "Bearer feed-token", "Idempotency-Key": "amd-1"},
            data={"day": 10, "severity": 75})
        self.assertEqual(status, 200)
        self.assertEqual(data["advisory"]["severity"], 75)
        self.assertEqual(data["advisory"]["amended_day"], 10)

        # Withdraw advisory
        status, data = self.request("POST", "/advisories/A1/withdrawal",
            headers={"Authorization": "Bearer feed-token", "Idempotency-Key": "wth-1"},
            data={"day": 12})
        self.assertEqual(status, 200)
        self.assertEqual(data["advisory"]["withdrawn_day"], 12)

        # Trying to amend withdrawn advisory should fail 409
        status, data = self.request("POST", "/advisories/A1/amendments",
            headers={"Authorization": "Bearer feed-token", "Idempotency-Key": "amd-2"},
            data={"day": 13, "severity": 80})
        self.assertEqual(status, 409)

if __name__ == "__main__":
    unittest.main()
