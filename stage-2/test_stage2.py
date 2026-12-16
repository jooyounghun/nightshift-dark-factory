import unittest
import threading
import time
import urllib.request
import json
import subprocess
import os

from app import run_server, validate_version, compare_versions, parse_wren_version, parse_heron_version, parse_crane_version

class TestStage2Logic(unittest.TestCase):
    def test_version_validation(self):
        # plain
        self.assertTrue(validate_version("plain", "1.2.3"))
        self.assertFalse(validate_version("plain", "1.2"))
        
        # wren
        self.assertTrue(validate_version("wren", "1.4.0-rc.2+exp.7"))
        self.assertTrue(validate_version("wren", "2.1.0"))
        
        # heron
        self.assertTrue(validate_version("heron", "1!0.3"))
        self.assertTrue(validate_version("heron", "2.0rc1"))
        self.assertTrue(validate_version("heron", "3.1.dev0"))
        
        # crane
        self.assertTrue(validate_version("crane", "1.2-3"))
        self.assertTrue(validate_version("crane", "2:0.9~rc1-1"))
        self.assertTrue(validate_version("crane", "1.10+dfsg.1"))

    def test_version_comparisons(self):
        # wren comparison: numeric vs alphanumeric pre-release
        # Spec: numeric identifier is newer than an alphanumeric one.
        # But wait, let's check compare_wren("1.0.0-1", "1.0.0-alpha")
        self.assertGreater(compare_wren("1.0.0-1", "1.0.0-alpha"), 0)
        self.assertLess(compare_wren("1.0.0-alpha", "1.0.0-1"), 0)

        # heron comparison
        self.assertGreater(compare_heron("2.0", "1.9"), 0)
        self.assertGreater(compare_heron("2.0.post3", "2.0"), 0)
        self.assertLess(compare_heron("2.0.dev0", "2.0"), 0)

        # crane comparison
        self.assertGreater(compare_crane("2:0.9-1", "1:1.0-1"), 0)
        self.assertGreater(compare_crane("1.2-3", "1.2-2"), 0)

from app import compare_wren, compare_heron, compare_crane

class TestStage2Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server_thread = threading.Thread(target=run_server, kwargs={"port": 8092}, daemon=True)
        cls.server_thread.start()
        time.sleep(0.5)
        cls.base_url = "http://localhost:8092"
        cls.reset_server()

    @classmethod
    def reset_server(cls):
        req = urllib.request.Request(
            f"{cls.base_url}/_test/reset",
            data=json.dumps({"feed_token": "feed-tok", "scanner_token": "scan-tok", "ops_token": "ops-tok"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        urllib.request.urlopen(req)

    def test_01_health_and_dashboard(self):
        req = urllib.request.Request(f"{self.base_url}/health")
        resp = urllib.request.urlopen(req)
        self.assertEqual(resp.status, 200)

        req_dash = urllib.request.Request(f"{self.base_url}/dashboard")
        resp_dash = urllib.request.urlopen(req_dash)
        html = resp_dash.read().decode("utf-8")
        self.assertIn("data-testid=\"dashboard-token\"", html)
        self.assertIn("data-testid=\"dashboard-open\"", html)
        self.assertIn("data-testid=\"exposures-ecosystem\"", html)

    def test_02_ecosystem_releases_and_yanks(self):
        # Create token for team1
        req = urllib.request.Request(
            f"{self.base_url}/tokens",
            data=json.dumps({"team_id": "team1"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        resp = urllib.request.urlopen(req)
        team_token = json.loads(resp.read().decode("utf-8"))["token"]

        # Release heron libz 1.0 and 2.0
        req_rel = urllib.request.Request(
            f"{self.base_url}/releases",
            data=json.dumps({"release": {"ecosystem": "heron", "package": "libz", "version": "1.0", "day": 1}}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer feed-tok", "Idempotency-Key": "k1"},
            method="POST"
        )
        urllib.request.urlopen(req_rel)

        req_rel2 = urllib.request.Request(
            f"{self.base_url}/releases",
            data=json.dumps({"release": {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": 2}}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer feed-tok", "Idempotency-Key": "k2"},
            method="POST"
        )
        urllib.request.urlopen(req_rel2)

        # Yank version 2.0
        req_yank = urllib.request.Request(
            f"{self.base_url}/yanks",
            data=json.dumps({"yank": {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": 3}}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer feed-tok", "Idempotency-Key": "k3"},
            method="POST"
        )
        resp_yank = urllib.request.urlopen(req_yank)
        self.assertEqual(resp_yank.status, 200)

if __name__ == "__main__":
    unittest.main()
