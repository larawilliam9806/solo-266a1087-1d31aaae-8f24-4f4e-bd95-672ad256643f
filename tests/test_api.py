"""Flask API 测试：样例载入、反复核对、补交校验通过/拦截与原结论保留。"""

import io
import json
import unittest

from app import create_app


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.testing = True
        self.client = self.app.test_client()

    def load_incident(self):
        resp = self.client.post("/api/workspace/load", json={"sample": "incident"})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        return resp.get_json()

    def check(self, a, b, headers=None):
        return self.client.post("/api/check", json={"event_a": a, "event_b": b},
                               headers=headers or {})

    def test_health_and_initial_state(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])
        r2 = self.client.get("/api/state")
        self.assertEqual(r2.get_json()["workspace"], None)

    def test_sample_headline_ordering(self):
        data = self.load_incident()
        self.assertTrue(data["wid"])
        ws = data["workspace"]
        self.assertEqual(len(ws["events"]), 6)
        self.assertEqual(len(ws["probes"]), 2)

        r = self.check("evt-gw-retry-01", "evt-ds-disconnect-01")
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        res = body["result"]
        self.assertEqual(res["status"], "strict_b_before_a")
        self.assertEqual(res["true_diff_range"], [-1050, -930])
        self.assertEqual(body["using"], "original")
        # 原记录锚点与主结论一致
        self.assertEqual(body["base_result"]["true_diff_range"], [-1050, -930])

    def test_ambiguous_missing_and_same_host(self):
        self.load_incident()

        r = self.check("evt-gw-retry-01", "evt-ds-reconnect-01").get_json()["result"]
        self.assertEqual(r["status"], "undetermined")
        self.assertEqual(r["true_diff_range"], [-50, 70])

        r = self.check("evt-gw-retry-01", "evt-billing-job-01").get_json()["result"]
        self.assertEqual(r["status"], "missing_evidence")
        self.assertIsNone(r["true_diff_range"])

        r = self.check("evt-gw-timeout-01", "evt-gw-retry-01").get_json()["result"]
        self.assertEqual(r["status"], "strict_b_after_a")
        self.assertEqual(r["true_diff_range"], [2000, 2000])

    def test_repeated_checks_and_validation_errors(self):
        self.load_incident()
        # 同一对事件反复核对，结果稳定
        for _ in range(3):
            r = self.check("evt-ds-disconnect-01", "evt-gw-retry-01")
            res = r.get_json()["result"]
            self.assertEqual(res["status"], "strict_b_after_a")
            self.assertEqual(res["true_diff_range"], [930, 1050])  # 交换 A/B 后符号反转

        r = self.check("evt-gw-retry-01", "evt-gw-retry-01")
        self.assertEqual(r.status_code, 400)
        r = self.check("nope", "evt-ds-disconnect-01")
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/check", json={"event_a": "x"})
        self.assertEqual(r.status_code, 400)

    def test_check_without_workspace_404(self):
        r = self.client.post("/api/check",
                             json={"event_a": "evt-gw-retry-01", "event_b": "evt-ds-disconnect-01"})
        self.assertEqual(r.status_code, 404)

    def test_supplement_pending_then_verify_pass_merges(self):
        self.load_incident()

        # 提交一致补交样例 -> pending
        r = self.client.post("/api/supplements", json={"sample": "supplement_ok"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        batch = r.get_json()["batch"]
        bid = batch["id"]
        self.assertEqual(batch["status"], "pending")
        self.assertEqual(batch["probe_count"], 1)

        # 校验期间：核对仍用原记录，范围不变
        body = self.check("evt-gw-retry-01", "evt-ds-disconnect-01").get_json()
        self.assertEqual(body["using"], "original")
        self.assertEqual(body["result"]["true_diff_range"], [-1050, -930])
        self.assertEqual(len(body["pending_batches"]), 1)

        # 执行校验 -> 通过并合并
        r = self.client.post(f"/api/supplements/{bid}/verify", json={})
        self.assertEqual(r.status_code, 200)
        batch = r.get_json()["batch"]
        self.assertEqual(batch["status"], "verified")
        self.assertTrue(batch["verification"]["ok"])

        # 校验通过后：使用合并记录，范围收紧
        body = self.check("evt-gw-retry-01", "evt-ds-disconnect-01").get_json()
        self.assertEqual(body["using"], "merged")
        self.assertEqual(body["result"]["status"], "strict_b_before_a")
        self.assertEqual(body["result"]["true_diff_range"], [-1010, -988])
        self.assertEqual(body["base_result"]["true_diff_range"], [-1050, -930])
        self.assertEqual(body["pending_batches"], [])
        self.assertEqual(len(body["verified_batches"]), 1)

    def test_conflicting_supplement_rejected_and_original_kept(self):
        self.load_incident()
        r = self.client.post("/api/supplements", json={"sample": "supplement_bad"})
        bid = r.get_json()["batch"]["id"]

        r = self.client.post(f"/api/supplements/{bid}/verify", json={})
        self.assertEqual(r.status_code, 200)
        batch = r.get_json()["batch"]
        self.assertEqual(batch["status"], "rejected")
        self.assertFalse(batch["verification"]["ok"])
        conflicts = batch["verification"]["conflicts"]
        self.assertTrue(conflicts)
        ids = conflicts[0]["probe_ids"]
        self.assertIn("probe-gw-ds-conflict", ids)
        # 冲突组同时包含原记录探测，便于值班员定位相互冲突的记录
        self.assertTrue({"probe-gw-relay-01", "probe-relay-ds-01"} & set(ids))

        # 被拒批次未合并：结论仍是原记录范围
        body = self.check("evt-gw-retry-01", "evt-ds-disconnect-01").get_json()
        self.assertEqual(body["using"], "original")
        self.assertEqual(body["result"]["true_diff_range"], [-1050, -930])

        # 丢弃批次后状态依旧
        r = self.client.post(f"/api/supplements/{bid}/discard", json={})
        self.assertEqual(r.status_code, 200)
        ws = r.get_json()["workspace"]
        self.assertEqual(ws["batches"], [])

    def test_invalid_supplement_rejected(self):
        self.load_incident()
        bid = self.client.post("/api/supplements",
                               json={"sample": "supplement_invalid"}).get_json()["batch"]["id"]
        batch = self.client.post(f"/api/supplements/{bid}/verify", json={}).get_json()["batch"]
        self.assertEqual(batch["status"], "rejected")
        self.assertFalse(batch["verification"]["ok"])
        self.assertTrue(batch["verification"]["conflicts"])

    def test_multipart_upload_events_and_probes(self):
        events = [{
            "id": "e1", "host": "h-a", "ts_ms": 1000, "type": "retry",
            "message": "重试",
        }, {
            "id": "e2", "host": "h-b", "ts_ms": 1300, "type": "disconnect",
            "message": "断连",
        }]
        probes = [{
            "id": "q1", "src_host": "h-a", "dst_host": "h-b",
            "t_req_send_src": 0, "t_req_recv_dst": 40,
            "t_resp_send_dst": 45, "t_resp_recv_src": 90,
        }]
        data = {
            "events": (io.BytesIO(json.dumps(events).encode()), "events.json"),
            "probes": (io.BytesIO(json.dumps(probes).encode()), "probes.json"),
        }
        r = self.client.post("/api/workspace/upload", data=data,
                            content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        ws = r.get_json()["workspace"]
        self.assertEqual(len(ws["events"]), 2)
        self.assertEqual(len(ws["probes"]), 1)

        body = self.check("e1", "e2").get_json()
        res = body["result"]
        # U=40 -> X<=40；L=45-90=-45 -> X>=-45；raw=300
        # D ∈ [300-40, 300-(-45)] = [260, 345] -> B 晚于 A
        self.assertEqual(res["status"], "strict_b_after_a")
        self.assertEqual(res["true_diff_range"], [260, 345])

    def test_session_cookie_persists_workspace(self):
        # 不使用显式 wid 头：载入后同一 client 的 cookie 应保持工作区
        self.load_incident()
        r = self.client.get("/api/state")
        self.assertEqual(r.status_code, 200)
        self.assertIsNotNone(r.get_json()["workspace"])

    def test_unknown_sample_404(self):
        r = self.client.get("/api/samples/nope")
        self.assertEqual(r.status_code, 404)
        r = self.client.post("/api/workspace/load", json={"sample": "nope"})
        self.assertEqual(r.status_code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
