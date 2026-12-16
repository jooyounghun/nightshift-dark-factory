import unittest
import urllib.request
import json
import subprocess
import time
import os

PORT = 8096
BASE_URL = f"http://localhost:{PORT}"

class Stage3Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proc = subprocess.Popen(
            ["python3", "app.py"],
            env={**os.environ, "PORT": str(PORT)},
            cwd="/home/hatch/workspace/hackathons/dark-factory/result/stage-3"
        )
        time.sleep(1.5)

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

    def test_02_release_requires(self):
        # Publish release with valid requires
        status, data = self.request("POST", "/releases",
            headers={"Authorization": "Bearer feed-token", "Idempotency-Key": "rel-1"},
            data={"ecosystem": "wren", "package": "app", "version": "1.0.0", "day": 0,
                  "requires": [{"package": "libz", "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}]})
        self.assertEqual(status, 201)
        self.assertEqual(data["release"]["requires"][0]["package"], "libz")

    def test_03_as_of_query(self):
        status, data = self.request("GET", "/summary?as_of=0",
            headers={"Authorization": "Bearer ops-token"})
        self.assertEqual(status, 200)
        self.assertEqual(data["summary"]["day"], 0)

        # Invalid as_of (negative or non-int or greater than max day)
        status, data = self.request("GET", "/summary?as_of=999",
            headers={"Authorization": "Bearer ops-token"})
        self.assertEqual(status, 422)

if __name__ == "__main__":
    unittest.main()
