import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from solarrebate.grid_query.contracts import TariffGuideParsedQuery
from solarrebate.grid_query.service import TariffGuideLexiconService
from solarrebate.tariff_catalog.service import TariffGuideCatalogService
from solarrebate.eligibility_fence.contracts import TariffGuideVisibilitySnapshot
from solarrebate.eligibility_fence.service import TariffGuideRestrictionService
from solarrebate.plan_recall.tariff_recall import slr_resolve_plan_categories
from solarrebate.traffic_splitter.contracts import TariffGuideRankingPlan
from solarrebate.experiment_audit.contracts import TariffGuideEditionVector, TariffGuideReceiptCheck, SplitReceipt
from solarrebate.experiment_audit.split_receipt import (
    slr_atomic_write_json,
    slr_build_receipt_id,
    slr_compare_editions,
    slr_compute_county_digest,
    slr_compute_edition_digest,
)

SLR_GRANT_BLOCK_REASONS = ("SLR_GRANT_EXPIRED", "SLR_OPERATOR_SUSPENDED")


class TariffGuideStaleReceiptError(RuntimeError):
    def __init__(self, slr_chk: TariffGuideReceiptCheck) -> None:
        super().__init__(slr_chk.slr_block_reason)
        self.slr_check = slr_chk


class TariffGuideAuditService:
    def __init__(self, slr_conn: sqlite3.Connection) -> None:
        self._slr_conn = slr_conn
        self._slr_lex = TariffGuideLexiconService(slr_conn)
        self._slr_cat = TariffGuideCatalogService(slr_conn)
        self._slr_rest = TariffGuideRestrictionService(slr_conn)

    def read_slr_editions(self) -> TariffGuideEditionVector:
        slr_rows = self._slr_conn.execute("SELECT slr_domain_slot, slr_generation FROM slr_edition_ledger").fetchall()
        slr_vals = {str(sl): int(gn) for sl, gn in slr_rows}
        return TariffGuideEditionVector(
            slr_lex_g=slr_vals.get("lexicon", 1),
            slr_cat_g=slr_vals.get("catalog", 1),
            slr_res_g=slr_vals.get("restriction", 1),
            slr_tel_g=slr_vals.get("telemetry", 1),
        )

    def _slr_plan_cat_map(self, slr_canon_groups: Dict[str, str]) -> Dict[str, Tuple[str, ...]]:
        return {
            it.plan_id: slr_resolve_plan_categories(it, slr_canon_groups)
            for it in self._slr_cat.list_slr_items()
        }

    def issue_slr_receipt(
        self,
        slr_parsed: TariffGuideParsedQuery,
        slr_vis: TariffGuideVisibilitySnapshot,
        slr_plan: TariffGuideRankingPlan,
        slr_cat_gen: int,
        slr_tel_gen: int,
        slr_at: str,
        slr_export: Optional[Path] = None,
        slr_county: str = "",
        slr_user_id: str = "",
    ) -> SplitReceipt:
        slr_editions = TariffGuideEditionVector(
            slr_lex_g=slr_parsed.slr_lex_gen,
            slr_cat_g=slr_cat_gen,
            slr_res_g=slr_vis.slr_rest_gen,
            slr_tel_g=slr_tel_gen,
        )
        slr_iids = tuple(e.plan_id for e in slr_plan.slr_entries)
        slr_terms = tuple(dict(t) for t in slr_parsed.slr_applied_rules)
        slr_cats = tuple(slr_parsed.slr_categories)
        slr_plan_cats = self._slr_plan_cat_map(slr_parsed.slr_canon_groups)
        slr_cty_dig = slr_compute_county_digest(
            self._slr_cat.list_slr_items(),
            slr_plan_cats,
            slr_county,
            slr_cats,
        )
        slr_scope = {"county": slr_county, "categories": list(slr_cats)}
        slr_dig = slr_compute_edition_digest(slr_editions, slr_iids, slr_plan.slr_outcome_code, slr_scope=slr_scope)
        slr_rid = slr_build_receipt_id(slr_at, slr_parsed.rebate_query, slr_dig)
        with self._slr_conn:
            self._slr_conn.execute(
                "INSERT OR REPLACE INTO slr_issued_receipts "
                "(slr_receipt_id, slr_issued_at, slr_query_text, slr_outcome_code, slr_editions_json, slr_edition_digest, "
                "slr_result_ids_json, slr_feedback_cnt, slr_grid_county, slr_category, slr_categories_json, "
                "slr_lexicon_terms_json, slr_county_digest, slr_user_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE((SELECT slr_feedback_cnt FROM slr_issued_receipts WHERE slr_receipt_id = ?), 0), ?, ?, ?, ?, ?, ?)",
                (
                    slr_rid,
                    slr_at,
                    slr_parsed.rebate_query,
                    slr_plan.slr_outcome_code,
                    json.dumps(slr_editions.serialize_slr_editions(), sort_keys=True),
                    slr_dig,
                    json.dumps(list(slr_iids), ensure_ascii=False),
                    slr_rid,
                    slr_county,
                    slr_parsed.slr_category,
                    json.dumps(list(slr_cats), ensure_ascii=False),
                    json.dumps(list(slr_terms), ensure_ascii=False),
                    slr_cty_dig,
                    slr_user_id,
                ),
            )
        slr_slip = SplitReceipt(
            slr_receipt_id=slr_rid,
            slr_issued_at=slr_at,
            slr_query_text=slr_parsed.rebate_query,
            slr_outcome_code=slr_plan.slr_outcome_code,
            slr_editions=slr_editions,
            slr_edition_digest=slr_dig,
            slr_item_ids=slr_iids,
            slr_feedback_cnt=0,
            slr_grid_county=slr_county,
            slr_category=slr_parsed.slr_category,
            slr_categories=slr_cats,
            slr_lexicon_terms=slr_terms,
            slr_county_digest=slr_cty_dig,
            slr_user_id=slr_user_id,
        )
        if slr_export is not None:
            slr_atomic_write_json(slr_export, slr_slip.serialize_slr_receipt())
        return slr_slip

    def load_slr_receipt(self, slr_receipt_id: str) -> Optional[SplitReceipt]:
        slr_row = self._slr_conn.execute(
            "SELECT slr_receipt_id, slr_issued_at, slr_query_text, slr_outcome_code, slr_editions_json, slr_edition_digest, "
            "slr_result_ids_json, slr_feedback_cnt, slr_grid_county, slr_category, slr_categories_json, "
            "slr_lexicon_terms_json, slr_county_digest, slr_user_id "
            "FROM slr_issued_receipts WHERE slr_receipt_id = ?",
            (slr_receipt_id,),
        ).fetchone()
        if slr_row is None:
            return None
        slr_ed = json.loads(slr_row[4])
        return SplitReceipt(
            slr_receipt_id=slr_row[0],
            slr_issued_at=slr_row[1],
            slr_query_text=slr_row[2],
            slr_outcome_code=slr_row[3],
            slr_editions=TariffGuideEditionVector(
                slr_lex_g=int(slr_ed["lexicon"]),
                slr_cat_g=int(slr_ed["catalog"]),
                slr_res_g=int(slr_ed["restriction"]),
                slr_tel_g=int(slr_ed["telemetry"]),
            ),
            slr_edition_digest=slr_row[5],
            slr_item_ids=tuple(json.loads(slr_row[6])),
            slr_feedback_cnt=int(slr_row[7]),
            slr_grid_county=str(slr_row[8] or ""),
            slr_category=str(slr_row[9] or ""),
            slr_categories=tuple(json.loads(slr_row[10] or "[]")),
            slr_lexicon_terms=tuple(dict(t) for t in json.loads(slr_row[11] or "[]")),
            slr_county_digest=str(slr_row[12] or ""),
            slr_user_id=str(slr_row[13] or ""),
        )

    def _slr_check_grant(self, slr_user_id: str, slr_at: str) -> Tuple[str, Dict[str, Any]]:
        """核账授权闸门：授权被撤销或核账时刻已出授权窗 [start, end) 时拦截越权核账。"""
        if not slr_user_id:
            return "", {}
        slr_grant = self._slr_rest.get_slr_grant(slr_user_id)
        if slr_grant is None:
            return "", {}
        slr_info = {
            "user_id": slr_grant.slr_user_id,
            "win_start": slr_grant.slr_win_start,
            "win_end": slr_grant.slr_win_end,
            "revoked": slr_grant.slr_revoked,
        }
        if slr_grant.slr_revoked:
            return "SLR_OPERATOR_SUSPENDED", slr_info
        if not (slr_grant.slr_win_start <= slr_at < slr_grant.slr_win_end):
            return "SLR_GRANT_EXPIRED", slr_info
        return "", slr_info

    def _slr_blocked_guided_items(self, slr_iids: Sequence[str], slr_at: str) -> List[Dict[str, str]]:
        slr_imap = {it.plan_id: it for it in self._slr_cat.list_slr_items()}
        slr_rules = self._slr_rest.list_slr_restrictions()
        slr_blocked: List[Dict[str, str]] = []
        for slr_pid in slr_iids:
            tariff_plan = slr_imap.get(slr_pid)
            if tariff_plan is None:
                slr_blocked.append({"plan_id": slr_pid, "reason_code": "SLR_GUIDED_ITEM_REMOVED"})
                continue
            slr_hit = ""
            for slr_rule in sorted(slr_rules, key=lambda r: (r.plan_id, r.slr_win_start, r.slr_block_reason)):
                if (
                    slr_rule.plan_id == slr_pid
                    and slr_rule.slr_is_blocked
                    and slr_rule.slr_win_start <= slr_at < slr_rule.slr_win_end
                ):
                    slr_hit = slr_rule.slr_block_reason
                    break
            if slr_hit:
                slr_blocked.append({"plan_id": slr_pid, "reason_code": slr_hit})
            elif not (tariff_plan.slr_win_start <= slr_at < tariff_plan.slr_win_end):
                slr_blocked.append({"plan_id": slr_pid, "reason_code": "SLR_GUIDED_ITEM_EXPIRED"})
        return slr_blocked

    def verify_slr_receipt(
        self,
        slr_receipt_id: str,
        slr_at: Optional[str] = None,
        slr_user_id: str = "",
    ) -> TariffGuideReceiptCheck:
        """判定该户还能不能照原引导核账：授权闸门 + 词义/县域目录/停办三维选择性校验。"""
        slr_slip = self.load_slr_receipt(slr_receipt_id)
        if slr_slip is None:
            return TariffGuideReceiptCheck(slr_receipt_id=slr_receipt_id, slr_valid=False, slr_block_reason="SLR_RECEIPT_NOT_FOUND")
        slr_at_eff = slr_at or slr_slip.slr_issued_at
        slr_live = self.read_slr_editions()
        slr_bound_map = slr_slip.slr_editions.serialize_slr_editions()
        slr_live_map = slr_live.serialize_slr_editions()
        slr_base = {
            "slr_receipt_id": slr_receipt_id,
            "slr_grid_county": slr_slip.slr_grid_county,
            "slr_category": slr_slip.slr_category,
            "slr_lexicon_terms": slr_slip.slr_lexicon_terms,
            "slr_bound_ed": slr_bound_map,
            "slr_live_ed": slr_live_map,
        }

        slr_grant_reason, slr_grant_info = self._slr_check_grant(slr_user_id, slr_at_eff)
        if slr_grant_reason:
            return TariffGuideReceiptCheck(
                **slr_base,
                slr_valid=False,
                slr_block_reason=slr_grant_reason,
                slr_mismatched=("grant",),
                slr_details={"verified_at": slr_at_eff, "grant": slr_grant_info},
            )

        if not slr_slip.slr_county_digest and not slr_slip.slr_lexicon_terms:
            slr_legacy = slr_compare_editions(slr_receipt_id, slr_slip.slr_editions, slr_live)
            return TariffGuideReceiptCheck(
                **slr_base,
                slr_valid=slr_legacy.slr_valid,
                slr_block_reason=slr_legacy.slr_block_reason,
                slr_mismatched=slr_legacy.slr_mismatched,
                slr_details={"verified_at": slr_at_eff, "legacy_edition_compare": True, "grant": slr_grant_info},
            )

        slr_mismatched: List[str] = []
        slr_reasons: Dict[str, str] = {}

        slr_parsed_now = self._slr_lex.parse_slr_request(slr_slip.slr_query_text, slr_at_eff)
        slr_terms_now = [dict(t) for t in slr_parsed_now.slr_applied_rules]
        slr_terms_then = [dict(t) for t in slr_slip.slr_lexicon_terms]
        slr_lex_ok = slr_terms_now == slr_terms_then
        if not slr_lex_ok:
            slr_mismatched.append("lexicon")
            slr_reasons["lexicon"] = "SLR_LEXICON_SEMANTICS_DRIFT"

        slr_plan_cats = self._slr_plan_cat_map(dict(slr_parsed_now.slr_canon_groups))
        slr_cty_now = slr_compute_county_digest(
            self._slr_cat.list_slr_items(),
            slr_plan_cats,
            slr_slip.slr_grid_county,
            slr_slip.slr_categories,
        )
        slr_cat_ok = slr_cty_now == slr_slip.slr_county_digest
        if not slr_cat_ok:
            slr_mismatched.append("catalog")
            slr_reasons["catalog"] = "SLR_CATALOG_COUNTY_DRIFT"

        slr_blocked_items = self._slr_blocked_guided_items(slr_slip.slr_item_ids, slr_at_eff)
        if slr_blocked_items:
            slr_mismatched.append("restriction")
            slr_reasons["restriction"] = "SLR_GUIDED_ITEM_BLOCKED"

        slr_details = {
            "verified_at": slr_at_eff,
            "grant": slr_grant_info,
            "lexicon": {
                "semantics_kept": slr_lex_ok,
                "applied_then": slr_terms_then,
                "applied_now": slr_terms_now,
            },
            "catalog": {
                "county_digest_kept": slr_cat_ok,
                "county_digest_then": slr_slip.slr_county_digest,
                "county_digest_now": slr_cty_now,
                "scope_county": slr_slip.slr_grid_county,
                "scope_categories": list(slr_slip.slr_categories),
            },
            "restriction": {"blocked_items": slr_blocked_items},
            "telemetry": {
                "bound_generation": slr_bound_map["telemetry"],
                "live_generation": slr_live_map["telemetry"],
                "blocking": False,
            },
        }
        if slr_mismatched:
            return TariffGuideReceiptCheck(
                **slr_base,
                slr_valid=False,
                slr_block_reason=slr_reasons[slr_mismatched[0]],
                slr_mismatched=tuple(slr_mismatched),
                slr_details=slr_details,
            )
        return TariffGuideReceiptCheck(
            **slr_base,
            slr_valid=True,
            slr_block_reason="SLR_RECEIPT_VALID",
            slr_mismatched=(),
            slr_details=slr_details,
        )

    def submit_slr_feedback(self, slr_receipt_id: str, slr_note: str, slr_at: str, slr_user_id: str = "") -> Dict[str, Any]:
        slr_chk = self.verify_slr_receipt(slr_receipt_id, slr_at=slr_at, slr_user_id=slr_user_id)
        if not slr_chk.slr_valid:
            raise TariffGuideStaleReceiptError(slr_chk)
        with self._slr_conn:
            self._slr_conn.execute(
                "UPDATE slr_issued_receipts SET slr_feedback_cnt = slr_feedback_cnt + 1 WHERE slr_receipt_id = ?",
                (slr_receipt_id,),
            )
            self._slr_conn.execute(
                "INSERT INTO slr_runtime_state (slr_state_key, slr_state_json, slr_updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(slr_state_key) DO UPDATE SET slr_state_json=excluded.slr_state_json, slr_updated_at=excluded.slr_updated_at",
                (f"slr_fb:{slr_receipt_id}", json.dumps({"note": slr_note, "at": slr_at}, ensure_ascii=False), slr_at),
            )
        slr_upd = self.load_slr_receipt(slr_receipt_id)
        return {
            "receipt_id": slr_receipt_id,
            "accepted": True,
            "feedback_count": slr_upd.slr_feedback_cnt if slr_upd else 1,
            "live_editions": slr_chk.slr_live_ed,
        }
