"""并发行为测试：核对与校验交错、两批补交同时校验。

覆盖的需求
----------
1. 补交尚在 ``verifying`` 时，核对无需等待校验即可完成，且响应中的
   时间差范围、所用探测、批次状态来自同一快照（不会把旧范围标成合并结果）。
2. 校验通过后，新发起的核对使用合并记录。
3. 两批补交同时校验且相互相容时，两批都能并入。
4. 两批分开可行、合起来矛盾时，只并入一批，另一批被拒绝并列出相互冲突
   的探测（包含两批各自的探测）。

测试通过 Flask 配置 ``VERIFY_STARTED_HOOK`` 在“批次已进入 verifying、
求解尚未开始”的窗口内注入同步点；该钩子默认不存在，生产路径不受影响。
"""

import threading
import time
import unittest

from app import create_app, solver


class ConcurrentSupplementTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.testing = True
        self.client = self.app.test_client()
        r = self.client.post("/api/workspace/load", json={"sample": "incident"})
        self.assertEqual(r.status_code, 200)
        self.wid = r.get_json()["wid"]

    def new_client(self):
        return self.app.test_client()

    def auth_headers(self, client):
        return {"X-Workspace-Id": self.wid}

    def add_batch(self, sample):
        r = self.client.post("/api/supplements",
                             headers=self.auth_headers(self.client),
                             json={"sample": sample})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()["batch"]["id"]

    def check_body(self, client=None):
        c = client or self.client
        r = c.post("/api/check", headers=self.auth_headers(c),
                   json={"event_a": "evt-gw-retry-01",
                         "event_b": "evt-ds-disconnect-01"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()

    def verify(self, bid, client=None):
        c = client or self.client
        r = c.post(f"/api/supplements/{bid}/verify",
                   headers=self.auth_headers(c), json={})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()["batch"]

    def run_concurrently(self, funcs):
        """并发执行若干无参函数，返回 (结果列表, 异常列表)。"""
        barrier = threading.Barrier(len(funcs), timeout=5)
        results, errors = [None] * len(funcs), [None] * len(funcs)

        def wrap(i, fn):
            try:
                barrier.wait()
                results[i] = fn()
            except BaseException as exc:  # noqa: BLE001 - 线程内异常需带回主线程
                errors[i] = exc

        threads = [threading.Thread(target=wrap, args=(i, fn), daemon=True)
                   for i, fn in enumerate(funcs)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
            self.assertFalse(t.is_alive(), "并发请求未在 10s 内结束")
        for exc in errors:
            if exc is not None:
                raise exc
        return results

    def assert_snapshot_consistent(self, body):
        """范围、using、有效探测集合、批次状态必须自洽。"""
        snap = body["snapshot"]
        result_ids = body["effective_probe_ids"]
        self.assertEqual(snap["effective_probe_count"], len(result_ids))
        self.assertEqual(len(body["pending_batches"]), snap["pending_count"])
        self.assertEqual(len(body["verified_batches"]), snap["verified_count"])
        if body["using"] == "original":
            # 未合并任何批次时，有效探测必须恰好是原记录。
            self.assertEqual(result_ids, body["base_probe_ids"])
            self.assertEqual(len(body["verified_batches"]), 0)
        else:
            self.assertGreaterEqual(len(result_ids), len(body["base_probe_ids"]))
            self.assertGreaterEqual(len(body["verified_batches"]), 1)

    # ------------------------------------------------------------------
    # 1) 校验进行中：核对立即返回，且快照自洽（原记录结论，不标合并）
    # ------------------------------------------------------------------
    def test_check_during_verify_does_not_wait_and_snapshot_is_consistent(self):
        bid = self.add_batch("supplement_ok")
        started = threading.Event()
        release = threading.Event()

        def hook(workspace_id, batch_id, candidate_count):
            started.set()
            # 模拟“校验较慢”，等测试完成核对后再放行。
            self.assertTrue(release.wait(timeout=5))

        self.app.config["VERIFY_STARTED_HOOK"] = hook
        verify_result = {}

        def run_verify():
            verify_result["batch"] = self.verify(bid, self.new_client())

        t = threading.Thread(target=run_verify, daemon=True)
        t.start()
        self.assertTrue(started.wait(timeout=5), "校验未进入 verifying 窗口")

        # 校验仍停在钩子里时发起核对：必须在有限时间内返回。
        t0 = time.monotonic()
        body = self.check_body(self.new_client())
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.5, f"核对等待了校验：{elapsed:.2f}s")

        # 同一时点：pending 批次为 verifying，使用原记录，范围为原两跳范围。
        self.assertEqual(body["using"], "original")
        self.assertEqual(body["result"]["true_diff_range"], [-1050, -930])
        self.assertEqual(body["base_result"]["true_diff_range"], [-1050, -930])
        self.assertEqual([p["status"] for p in body["pending_batches"]],
                         ["verifying"])
        self.assertEqual(body["verified_batches"], [])
        self.assert_snapshot_consistent(body)

        # 放行校验，等待完成；随后新发起的核对必须使用合并记录。
        release.set()
        t.join(timeout=5)
        self.assertFalse(t.is_alive())
        self.assertEqual(verify_result["batch"]["status"], "verified")

        after = self.check_body(self.new_client())
        self.assertEqual(after["using"], "merged")
        self.assertEqual(after["result"]["true_diff_range"], [-1010, -988])
        self.assertEqual(after["pending_batches"], [])
        self.assertEqual(len(after["verified_batches"]), 1)
        self.assertIn("probe-gw-ds-direct-ok", after["effective_probe_ids"])
        self.assert_snapshot_consistent(after)
        # 校验后快照版本严格大于校验期间那次核对。
        self.assertGreater(after["snapshot"]["revision"], body["snapshot"]["revision"])

    # ------------------------------------------------------------------
    # 1b) 核对计算较慢、期间校验完成：结果仍须对应核对开始时的快照
    #      （旧实现先算范围、后读 using，会把旧范围标成“合并记录”）
    # ------------------------------------------------------------------
    def test_slow_check_started_before_merge_keeps_its_own_snapshot(self):
        bid = self.add_batch("supplement_ok")
        check_started = threading.Event()
        release_check = threading.Event()

        original_eval = solver.evaluate_pair

        def slow_eval(events_by_id, probes, a_id, b_id):
            # 第一次调用（base_result）时暂停核对，让校验在此期间完成。
            check_started.set()
            self.assertTrue(release_check.wait(timeout=5))
            return original_eval(events_by_id, probes, a_id, b_id)

        solver.evaluate_pair = slow_eval
        result_box = {}

        def run_check():
            try:
                result_box["body"] = self.check_body(self.new_client())
            finally:
                solver.evaluate_pair = original_eval

        t = threading.Thread(target=run_check, daemon=True)
        t.start()
        self.assertTrue(check_started.wait(timeout=5))
        # 快照已抓取（此时批次仍是 pending），随后校验完成。
        self.verify(bid, self.new_client())
        release_check.set()
        t.join(timeout=5)
        self.assertFalse(t.is_alive())

        body = result_box["body"]
        # 核对开始于合并之前：范围、using、批次状态必须都对应合并前时点。
        self.assertEqual(body["using"], "original")
        self.assertEqual(body["result"]["true_diff_range"], [-1050, -930])
        self.assertEqual([p["status"] for p in body["pending_batches"]], ["pending"])
        self.assertEqual(body["verified_batches"], [])
        self.assert_snapshot_consistent(body)
        # 之后新发起的核对使用合并记录。
        after = self.check_body(self.new_client())
        self.assertEqual(after["using"], "merged")
        self.assertEqual(after["result"]["true_diff_range"], [-1010, -988])

    # ------------------------------------------------------------------
    # 2) 两批同时校验、相互相容 -> 两批都并入
    # ------------------------------------------------------------------
    def test_two_compatible_batches_verifying_together_both_merge(self):
        ok_id = self.add_batch("supplement_ok")
        peer_id = self.add_batch("supplement_peer_ok")

        def overlap_hook(workspace_id, batch_id, candidate_count):
            # 让先进入校验的计算稍慢，使第二批请求已抵达并排队。
            time.sleep(0.15)

        self.app.config["VERIFY_STARTED_HOOK"] = overlap_hook

        results = self.run_concurrently([
            lambda: self.verify(ok_id, self.new_client()),
            lambda: self.verify(peer_id, self.new_client()),
        ])
        self.assertEqual(results[0]["status"], "verified")
        self.assertEqual(results[1]["status"], "verified")

        body = self.check_body(self.new_client())
        self.assertEqual(body["using"], "merged")
        # 原两跳 + 两条直连：X ∈ [120,138]（交集）
        self.assertEqual(body["result"]["true_diff_range"], [-1008, -990])
        effective = set(body["effective_probe_ids"])
        self.assertTrue({"probe-gw-ds-direct-ok", "probe-gw-ds-direct-peer"} <= effective)
        self.assertEqual(len(body["verified_batches"]), 2)
        self.assert_snapshot_consistent(body)

    # ------------------------------------------------------------------
    # 3) 两批分开可行、合起来矛盾 -> 只并入一批，另一批列出冲突探测
    # ------------------------------------------------------------------
    def test_two_individually_feasible_but_conflicting_batches_only_one_merges(self):
        ok_id = self.add_batch("supplement_ok")
        bad_id = self.add_batch("supplement_peer_bad")

        def overlap_hook(workspace_id, batch_id, candidate_count):
            time.sleep(0.15)

        self.app.config["VERIFY_STARTED_HOOK"] = overlap_hook

        results = self.run_concurrently([
            lambda: self.verify(ok_id, self.new_client()),
            lambda: self.verify(bad_id, self.new_client()),
        ])
        statuses = {ok_id: results[0]["status"], bad_id: results[1]["status"]}
        # 恰好一批通过、一批拒绝（先后由并发调度决定，两种归属都合法）。
        self.assertEqual(sorted(statuses.values()), ["rejected", "verified"])
        rejected = results[0] if statuses[ok_id] == "rejected" else results[1]
        verified = results[0] if statuses[ok_id] == "verified" else results[1]
        self.assertTrue(verified["verification"]["ok"])
        self.assertFalse(rejected["verification"]["ok"])

        # 被拒批次列出相互冲突的探测：必须同时包含两批自己的探测。
        conflicts = rejected["verification"]["conflicts"]
        self.assertEqual(len(conflicts), 1, conflicts)
        ids = set(conflicts[0]["probe_ids"])
        self.assertIn("probe-gw-ds-direct-ok", ids)
        self.assertIn("probe-gw-ds-peer-conflict", ids)
        # 冲突项标明来源批次，便于值班员定位。
        src_batches = {p["batch_id"] for p in conflicts[0]["probes"]}
        self.assertEqual(src_batches, {ok_id, bad_id})

        body = self.check_body(self.new_client())
        self.assertEqual(body["using"], "merged")
        self.assertEqual(len(body["verified_batches"]), 1)
        expected = ([-1010, -988] if statuses[ok_id] == "verified"
                    else [-1040, -1020])
        self.assertEqual(body["result"]["true_diff_range"], expected)
        self.assertEqual(body["snapshot"]["verified_count"], 1)
        self.assert_snapshot_consistent(body)

    # ------------------------------------------------------------------
    # 4) 校验期间丢弃应被拒绝（409），完成后丢弃仍可用
    # ------------------------------------------------------------------
    def test_discard_while_verifying_is_rejected(self):
        bid = self.add_batch("supplement_ok")
        started = threading.Event()
        release = threading.Event()

        def hook(workspace_id, batch_id, candidate_count):
            started.set()
            self.assertTrue(release.wait(timeout=5))

        self.app.config["VERIFY_STARTED_HOOK"] = hook
        holder = {}

        def run_verify():
            holder["batch"] = self.verify(bid, self.new_client())

        t = threading.Thread(target=run_verify, daemon=True)
        t.start()
        self.assertTrue(started.wait(timeout=5))
        r = self.client.post(f"/api/supplements/{bid}/discard",
                             headers=self.auth_headers(self.client), json={})
        self.assertEqual(r.status_code, 409)
        release.set()
        t.join(timeout=5)
        self.assertEqual(holder["batch"]["status"], "verified")
        r = self.client.post(f"/api/supplements/{bid}/discard",
                             headers=self.auth_headers(self.client), json={})
        self.assertEqual(r.status_code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
