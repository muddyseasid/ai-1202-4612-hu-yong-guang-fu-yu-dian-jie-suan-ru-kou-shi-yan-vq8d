"""核账回执选择性核验专项测试：类目隔离、县域摘要、词义漂移、授权窗口与停办拦截。"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Tuple

from solarrebate.db_store import SolarGridLedger
from solarrebate.http_app import create_slr_http_server
from solarrebate.pipeline import RebateRouterPipeline
from solarrebate.seed_loader import load_slr_baseline_seed


def _slr_plan_row(item_id: str, zone: str, code: str, tags: list, title: str) -> Dict[str, Any]:
    return {
        "item_id": item_id,
        "title": title,
        "zone": zone,
        "code": code,
        "tags": tags,
        "base_metric": 0.009,
        "base_score": 0.9,
        "exposure_pos": 2,
        "is_new": True,
        "arm": "control",
        "layer": "rebate_flow",
        "window_start": "2026-01-01T00:00:00Z",
        "window_end": "2027-06-01T00:00:00Z",
    }


class TestSettleVerify(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "solarrebate_verify.sqlite3"
        self.store = SolarGridLedger(self.db_path)
        load_slr_baseline_seed(self.store.connection)
        self.pipe = RebateRouterPipeline(self.store)
        self.server = create_slr_http_server("127.0.0.1", 0, self.pipe)
        self.port = int(self.server.server_address[1])
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=2.0)
        self.store.close()
        self._tmp.cleanup()

    def _http(self, method: str, path: str, body: Dict[str, Any] | None = None) -> Tuple[int, Dict[str, Any]]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return int(resp.status), json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return int(err.code), json.loads(err.read().decode("utf-8"))

    def _query_receipt(self, **over: Any) -> Dict[str, Any]:
        body = {"text": "屋顶卖电核对 余电", "at": "2026-12-02T10:00:00Z", "zone": "鲁南农网", "subject_id": "meter-7041"}
        body.update(over)
        st, qr = self._http("POST", "/api/v1/rebates", body)
        self.assertEqual(st, 200)
        return qr

    def _catalog_gen(self) -> int:
        st, ed = self._http("GET", "/api/v1/editions")
        self.assertEqual(st, 200)
        return int(ed["editions"]["catalog"])

    def _stage_and_publish(self, batch_id: str, rows: list, at: str) -> None:
        st, stg = self._http("POST", "/api/v1/catalog/stage", {"batch_id": batch_id, "rows": rows, "at": at})
        self.assertEqual(st, 200)
        self.assertEqual(stg["accepted_count"], len(rows))
        st_pub, _ = self._http(
            "POST",
            "/api/v1/catalog/publish",
            {"batch_id": batch_id, "expected_generation": self._catalog_gen(), "at": at},
        )
        self.assertEqual(st_pub, 200)

    def test_namespace_isolation_blocks_cross_category_recall(self) -> None:
        """屋顶卖电核对同时登记户用余电与工商业峰谷词义时，召回不串进另一类方案。"""
        qr = self._query_receipt()
        hit_ids = {h["plan_id"] for h in qr["recall"]["hits"]}
        guide_ids = {g["plan_id"] for g in qr["settlement_guides"]}
        self.assertNotIn("SLR-1301", hit_ids)
        self.assertNotIn("SLR-1301", guide_ids)
        self.assertIn("SLR-1301", qr["recall"]["namespace_excluded_ids"])
        self.assertEqual(qr["recall"]["guidance_categories"], ["solar-surplus"])
        self.assertTrue(any("namespace_isolated" in t for t in qr["recall"]["relaxation_trace"]))

    def test_reverse_namespace_keeps_ci_category_clean(self) -> None:
        """工商业峰谷类查询同样隔离户用余电方案，互不串类。"""
        st, _ = self._http(
            "POST",
            "/api/v1/lexicon",
            {
                "rule_id": "L-CI-01",
                "source": "峰谷电价核对",
                "canonical": "工商业峰谷电费查询",
                "priority": 30,
                "equiv_group": "solar-ci",
                "at": "2026-12-02T09:00:00Z",
            },
        )
        self.assertEqual(st, 200)
        st, qr = self._http(
            "POST",
            "/api/v1/rebates",
            {"text": "峰谷电价核对", "at": "2026-12-02T10:00:00Z", "zone": "鲁南农网", "subject_id": "meter-7042"},
        )
        self.assertEqual(st, 200)
        hit_ids = {h["plan_id"] for h in qr["recall"]["hits"]}
        self.assertIn("SLR-1301", hit_ids)
        self.assertNotIn("SLR-1201", hit_ids)
        self.assertNotIn("SLR-1202", hit_ids)
        self.assertEqual(qr["recall"]["guidance_categories"], ["solar-ci"])

    def test_receipt_exposes_county_and_applied_semantics(self) -> None:
        """回执可查核账县域与签发时采用的词义。"""
        qr = self._query_receipt()
        receipt = qr["receipt"]
        self.assertEqual(receipt["grid_county"], "鲁南农网")
        self.assertEqual(receipt["guidance_category"], "solar-surplus")
        terms = {t["rule_id"]: t for t in receipt["lexicon_terms"]}
        self.assertIn("G-01", terms)
        self.assertEqual(terms["G-01"]["canonical"], "户用分布式光伏余电上网结算")
        st, chk = self._http("GET", f"/api/v1/receipts/{receipt['receipt_id']}")
        self.assertEqual(st, 200)
        self.assertEqual(chk["grid_county"], "鲁南农网")
        self.assertTrue(any(t["rule_id"] == "G-01" for t in chk["lexicon_terms"]))

    def test_other_county_price_change_keeps_receipt_valid(self) -> None:
        """他县电价调整后，本县有效回执照常核验。"""
        rid = self._query_receipt()["receipt"]["receipt_id"]
        self._stage_and_publish(
            "v-other-county",
            [_slr_plan_row("SLR-1401", "冀中农网", "PV-RUR-NEW", ["农网低压并网脱硫煤基准价核对", "农网"], "农网低压并网脱硫煤基准价核对 调价页")],
            "2026-12-02T12:00:00Z",
        )
        st, chk = self._http("GET", f"/api/v1/receipts/{rid}")
        self.assertEqual(st, 200)
        self.assertTrue(chk["valid"])
        self.assertTrue(chk["details"]["catalog"]["county_digest_kept"])

    def test_same_county_other_category_change_keeps_receipt_valid(self) -> None:
        """本县工商业峰谷方案调整不串入户用余电回执的核验。"""
        rid = self._query_receipt()["receipt"]["receipt_id"]
        self._stage_and_publish(
            "v-ci-county",
            [_slr_plan_row("SLR-1302", "鲁南农网", "CI-PEAK-NEW", ["工商业峰谷电费查询", "峰谷"], "工商业峰谷电费查询 新分时页")],
            "2026-12-02T12:05:00Z",
        )
        st, chk = self._http("GET", f"/api/v1/receipts/{rid}")
        self.assertEqual(st, 200)
        self.assertTrue(chk["valid"])

    def test_same_county_same_category_publish_invalidates(self) -> None:
        """本县发布户用余电新方案后，旧引导可能失效，核验给出明确判定。"""
        rid = self._query_receipt()["receipt"]["receipt_id"]
        self._stage_and_publish(
            "v-pv-county",
            [_slr_plan_row("SLR-1206", "鲁南农网", "PV-SET-NEW", ["户用分布式光伏余电上网结算", "余电"], "户用分布式光伏余电上网结算 新结算页")],
            "2026-12-02T12:10:00Z",
        )
        st, chk = self._http("GET", f"/api/v1/receipts/{rid}")
        self.assertEqual(st, 409)
        self.assertFalse(chk["valid"])
        self.assertEqual(chk["reason_code"], "SLR_CATALOG_COUNTY_DRIFT")
        self.assertIn("catalog", chk["mismatched_slots"])

    def test_grant_expired_blocks_verify_and_feedback(self) -> None:
        """核账授权过期后，原核验接口拦住越权核账（403）。"""
        rid = self._query_receipt()["receipt"]["receipt_id"]
        st, _ = self._http(
            "POST",
            "/api/v1/grants",
            {
                "user_id": "farmer-01",
                "tenant": "county-ops",
                "role": "verifier",
                "win_start": "2026-12-01T00:00:00Z",
                "win_end": "2026-12-03T00:00:00Z",
                "at": "2026-12-02T10:00:00Z",
            },
        )
        self.assertEqual(st, 200)
        st_ok, chk_ok = self._http("GET", f"/api/v1/receipts/{rid}?user_id=farmer-01&at=2026-12-02T10:30:00Z")
        self.assertEqual(st_ok, 200)
        self.assertTrue(chk_ok["valid"])
        st_exp, chk_exp = self._http("GET", f"/api/v1/receipts/{rid}?user_id=farmer-01&at=2026-12-04T10:00:00Z")
        self.assertEqual(st_exp, 403)
        self.assertEqual(chk_exp["reason_code"], "SLR_GRANT_EXPIRED")
        self.assertIn("grant", chk_exp["mismatched_slots"])
        st_fb, fb = self._http(
            "POST",
            f"/api/v1/receipts/{rid}/feedback",
            {"note": "late-verify", "at": "2026-12-04T10:05:00Z", "user_id": "farmer-01"},
        )
        self.assertEqual(st_fb, 403)
        self.assertEqual(fb["check"]["reason_code"], "SLR_GRANT_EXPIRED")

    def test_revoked_grant_blocks_verify(self) -> None:
        rid = self._query_receipt()["receipt"]["receipt_id"]
        self._http(
            "POST",
            "/api/v1/grants",
            {
                "user_id": "farmer-02",
                "tenant": "county-ops",
                "role": "verifier",
                "win_start": "2026-01-01T00:00:00Z",
                "win_end": "2027-01-01T00:00:00Z",
                "revoked": True,
                "at": "2026-12-02T10:00:00Z",
            },
        )
        st, chk = self._http("GET", f"/api/v1/receipts/{rid}?user_id=farmer-02&at=2026-12-02T10:30:00Z")
        self.assertEqual(st, 403)
        self.assertEqual(chk["reason_code"], "SLR_OPERATOR_SUSPENDED")

    def test_guided_item_blocked_fails_verify(self) -> None:
        """引导方案被停办后，该户不能照原引导核账。"""
        qr = self._query_receipt()
        rid = qr["receipt"]["receipt_id"]
        guided = qr["receipt"]["item_ids"]
        self.assertTrue(guided)
        st, _ = self._http(
            "POST",
            "/api/v1/restrictions",
            {
                "item_id": guided[0],
                "reason": "SUBSIDY_PROGRAM_DISCONTINUED",
                "win_start": "2026-12-02T00:00:00Z",
                "win_end": "2027-01-01T00:00:00Z",
                "suspended": True,
                "at": "2026-12-02T12:20:00Z",
            },
        )
        self.assertEqual(st, 200)
        st, chk = self._http("GET", f"/api/v1/receipts/{rid}?at=2026-12-02T12:30:00Z")
        self.assertEqual(st, 409)
        self.assertEqual(chk["reason_code"], "SLR_GUIDED_ITEM_BLOCKED")
        blocked = chk["details"]["restriction"]["blocked_items"]
        self.assertEqual(blocked[0]["plan_id"], guided[0])

    def test_legacy_receipt_falls_back_to_edition_compare(self) -> None:
        """升级前签发的旧回执（无县域摘要与词义快照）仍按四维世代比对核验。"""
        qr = self._query_receipt()
        rid = qr["receipt"]["receipt_id"]
        with self.store.connection:
            self.store.connection.execute(
                "UPDATE slr_issued_receipts SET slr_county_digest = '', slr_lexicon_terms_json = '[]' WHERE slr_receipt_id = ?",
                (rid,),
            )
        st, chk = self._http("GET", f"/api/v1/receipts/{rid}")
        self.assertEqual(st, 200)
        self.assertTrue(chk["valid"])
        self.assertTrue(chk["details"]["legacy_edition_compare"])
        self._http(
            "POST",
            "/api/v1/lexicon",
            {
                "rule_id": "L-LEG-01",
                "source": "旧版验证词",
                "canonical": "旧版规范词",
                "priority": 9,
                "equiv_group": "grp-legacy",
                "at": "2026-12-02T12:40:00Z",
            },
        )
        st2, chk2 = self._http("GET", f"/api/v1/receipts/{rid}")
        self.assertEqual(st2, 409)
        self.assertEqual(chk2["reason_code"], "SLR_STALE_EDITION_MISMATCH")


if __name__ == "__main__":
    unittest.main()
