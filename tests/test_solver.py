"""核心求解器单元测试：定序范围、零界、缺证、多跳、矛盾定位、解析兼容。"""

import unittest

from app import solver


def make_probe(pid, src, dst, s_src, r_dst, s_dst, r_src):
    return solver.Probe(
        id=pid, src=src, dst=dst,
        t_req_send_src=s_src, t_req_recv_dst=r_dst,
        t_resp_send_dst=s_dst, t_resp_recv_src=r_src,
    )


def ev(eid, host, ts):
    return solver.Event(id=eid, host=host, ts_ms=ts)


class SingleProbeRangeTests(unittest.TestCase):
    def setUp(self):
        # U = 100 - 0 = 100；L = 10 - 60 = -50 => X = o_h2-o_h1 ∈ [-50, 100]
        self.p = make_probe("p1", "h1", "h2", 0, 100, 10, 60)
        self.by = {"a": ev("a", "h1", 0), "b": ev("b", "h2", 0)}

    def test_undetermined_when_range_contains_zero(self):
        r = solver.evaluate_pair(self.by, [self.p], "a", "b")
        self.assertEqual(r["status"], solver.UNDETERMINED)
        self.assertEqual(r["offset_diff_range"], [-50, 100])
        # raw=0 -> D ∈ [-100, 50]
        self.assertEqual(r["true_diff_range"], [-100, 50])

    def test_strict_after_when_lower_bound_positive(self):
        self.by["b"] = ev("b", "h2", 200)  # raw=200 -> D ∈ [100, 250]
        r = solver.evaluate_pair(self.by, [self.p], "a", "b")
        self.assertEqual(r["status"], solver.DECISIVE_B_AFTER_A)
        self.assertEqual(r["true_diff_range"], [100, 250])

    def test_strict_before_when_upper_bound_negative(self):
        self.by["b"] = ev("b", "h2", -200)  # raw=-200 -> D ∈ [-300, -150]
        r = solver.evaluate_pair(self.by, [self.p], "a", "b")
        self.assertEqual(r["status"], solver.DECISIVE_B_BEFORE_A)
        self.assertEqual(r["true_diff_range"], [-300, -150])

    def test_range_touching_zero_is_not_strict(self):
        self.by["b"] = ev("b", "h2", 100)  # raw=U=100 -> D ∈ [0, 150]
        r = solver.evaluate_pair(self.by, [self.p], "a", "b")
        self.assertEqual(r["true_diff_range"], [0, 150])
        self.assertEqual(r["status"], solver.UNDETERMINED)

    def test_same_host_needs_no_probe(self):
        by = {"a": ev("a", "h1", 1000), "b": ev("b", "h1", 1250)}
        r = solver.evaluate_pair(by, [], "a", "b")
        self.assertTrue(r["same_host"])
        self.assertEqual(r["status"], solver.DECISIVE_B_AFTER_A)
        self.assertEqual(r["true_diff_range"], [250, 250])

    def test_disconnected_host_is_missing_evidence(self):
        by = {"a": ev("a", "h1", 0), "b": ev("b", "h3", 0)}
        r = solver.evaluate_pair(by, [self.p], "a", "b")
        self.assertEqual(r["status"], solver.MISSING_EVIDENCE)
        self.assertIsNone(r["true_diff_range"])
        self.assertIn("h3", r["host_reachability"]["reachable"])


class MultiHopTests(unittest.TestCase):
    """复现样例 incident.json 的两跳构造，数值可手算。"""

    def setUp(self):
        # P1 gateway-01 -> mesh-relay-03：L=-205, U=-130
        self.p1 = make_probe("probe-gw-relay-01", "gateway-01", "mesh-relay-03",
                             1_730_000_010_120, 1_730_000_009_990,
                             1_730_000_009_995, 1_730_000_010_200)
        # P2 mesh-relay-03 -> downstream-02：L=265, U=310
        self.p2 = make_probe("probe-relay-ds-01", "mesh-relay-03", "downstream-02",
                             1_730_000_019_960, 1_730_000_020_270,
                             1_730_000_020_278, 1_730_000_020_013)
        self.by = {
            "gw_retry": ev("gw_retry", "gateway-01", 1_730_000_015_120),
            "ds_disc": ev("ds_disc", "downstream-02", 1_730_000_014_250),
            "ds_reconn": ev("ds_reconn", "downstream-02", 1_730_000_015_250),
        }

    def test_two_hop_headline_range(self):
        r = solver.evaluate_pair(self.by, [self.p1, self.p2], "gw_retry", "ds_disc")
        self.assertEqual(r["status"], solver.DECISIVE_B_BEFORE_A)
        self.assertEqual(r["offset_diff_range"], [60, 180])
        self.assertEqual(r["true_diff_range"], [-1050, -930])
        # 两条最短路链都应被返回，且引用两条探测
        upper_ids = {s["probe_id"] for s in r["bound_chains"]["upper"]}
        lower_ids = {s["probe_id"] for s in r["bound_chains"]["lower"]}
        self.assertEqual(upper_ids, {"probe-gw-relay-01", "probe-relay-ds-01"})
        self.assertEqual(lower_ids, {"probe-relay-ds-01", "probe-gw-relay-01"})

    def test_two_hop_ambiguous_pair(self):
        r = solver.evaluate_pair(self.by, [self.p1, self.p2], "gw_retry", "ds_reconn")
        self.assertEqual(r["status"], solver.UNDETERMINED)
        self.assertEqual(r["true_diff_range"], [-50, 70])

    def test_tightening_direct_supplement(self):
        # 直连紧区间 [118,140]
        p3 = make_probe("probe-direct", "gateway-01", "downstream-02",
                        1_730_000_030_120, 1_730_000_030_260,
                        1_730_000_030_270, 1_730_000_030_152)
        report = solver.find_conflicts([self.p1, self.p2, p3])
        self.assertTrue(report["feasible"])
        r = solver.evaluate_pair(self.by, [self.p1, self.p2, p3], "gw_retry", "ds_disc")
        self.assertEqual(r["offset_diff_range"], [118, 140])
        self.assertEqual(r["true_diff_range"], [-1010, -988])


class ConflictTests(unittest.TestCase):
    def test_self_empty_interval_is_contradiction(self):
        bad = make_probe("bad-self", "h1", "h2", 0, 100, 300, 150)  # L=150>U=100
        issues = bad.structural_issues()
        self.assertTrue(any(i["code"] == "empty_interval" for i in issues))
        report = solver.find_conflicts([bad])
        self.assertFalse(report["feasible"])
        self.assertEqual(report["conflicts"][0]["probe_ids"], ["bad-self"])
        by = {"a": ev("a", "h1", 0), "b": ev("b", "h2", 0)}
        r = solver.evaluate_pair(by, [bad], "a", "b")
        self.assertEqual(r["status"], solver.CONFLICT)
        self.assertTrue(r["conflicts"])

    def test_cross_probe_negative_cycle_lists_both(self):
        # 同一对主机上两条互斥区间 [0,10] 与 [100,200]
        p1 = make_probe("p1", "h1", "h2", 0, 10, 10, 10)
        p2 = make_probe("p2", "h1", "h2", 0, 200, 300, 200)
        report = solver.find_conflicts([p1, p2])
        self.assertFalse(report["feasible"])
        ids = set(report["conflicts"][0]["probe_ids"])
        self.assertEqual(ids, {"p1", "p2"})
        # 负环边权和为负
        total = sum(e["weight"] for e in report["conflicts"][0]["cycle"])
        self.assertLess(total, 0)

    def test_consistent_probes_no_conflict(self):
        p1 = make_probe("p1", "h1", "h2", 0, 100, 10, 60)
        p2 = make_probe("p2", "h2", "h3", 0, 50, 55, 20)
        report = solver.find_conflicts([p1, p2])
        self.assertTrue(report["feasible"])
        self.assertEqual(report["conflicts"], [])


class ParseTests(unittest.TestCase):
    def test_alias_fields(self):
        raw = {
            "probe_id": "x1", "source_host": "a", "destination_host": "b",
            "t1": 1000, "t2": 1040, "t3": 1050, "t4": 1120,
        }
        p, issues = solver.parse_probe(raw, 0)
        self.assertIsNotNone(p)
        self.assertEqual((p.src, p.dst), ("a", "b"))
        self.assertEqual((p.t_req_send_src, p.t_req_recv_dst,
                          p.t_resp_send_dst, p.t_resp_recv_src),
                         (1000, 1040, 1050, 1120))
        self.assertEqual(p.interval(), (-70, 40))
        self.assertEqual([i for i in issues if i["code"].endswith("generated")], [])

    def test_nested_endpoint_shape(self):
        raw = {
            "id": "nested",
            "a": {"host": "ha", "req_send_ms": 1, "resp_recv_ms": 9},
            "b": {"host": "hb", "req_recv_ms": 3, "resp_send_ms": 5},
        }
        p, _ = solver.parse_probe(raw, 0)
        self.assertEqual((p.src, p.dst), ("ha", "hb"))
        self.assertEqual((p.t_req_send_src, p.t_req_recv_dst,
                          p.t_resp_send_dst, p.t_resp_recv_src), (1, 3, 5, 9))

    def test_string_ms_and_missing_fields_skipped(self):
        ev, issues = solver.parse_event(
            {"id": "e1", "host": "h", "ts_ms": "1730000000000"}, 0)
        self.assertEqual(ev.ts_ms, 1_730_000_000_000)
        bad, issues2 = solver.parse_probe({"id": "bad", "src_host": "a",
                                           "dst_host": "b"}, 1)
        self.assertIsNone(bad)
        self.assertTrue(any(i["code"] == "probe_time_invalid" for i in issues2))

    def test_extract_records_shapes(self):
        self.assertEqual(solver.extract_records([1, 2]), ([1, 2], []))
        ev, pr = solver.extract_records({"events": [{"id": 1}], "probes": [{"id": 2}]})
        self.assertEqual(len(ev), 1)
        self.assertEqual(len(pr), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
