import hashlib
import json
import os
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from solarrebate.tariff_catalog.contracts import TariffGuideCatalogItem
from solarrebate.experiment_audit.contracts import TariffGuideEditionVector, TariffGuideReceiptCheck


def slr_compute_edition_digest(
    slr_editions: TariffGuideEditionVector,
    slr_iids: Sequence[str],
    slr_outc: str,
    slr_scope: Optional[Dict[str, object]] = None,
) -> str:
    slr_body = json.dumps(
        {
            "editions": slr_editions.serialize_slr_editions(),
            "items": list(slr_iids),
            "outcome": slr_outc,
            "scope": slr_scope or {},
            "pkg": "solarrebate",
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(slr_body.encode("utf-8")).hexdigest()[:24]


def slr_build_receipt_id(slr_at: str, rebate_query: str, slr_dig: str) -> str:
    slr_seed = f"{slr_at}|{rebate_query}|{slr_dig}|SPL"
    return "SPL-" + hashlib.sha256(slr_seed.encode("utf-8")).hexdigest()[:12].upper()


def slr_compute_county_digest(
    tariff_plans: Sequence[TariffGuideCatalogItem],
    slr_plan_cats: Dict[str, Sequence[str]],
    slr_county: str,
    slr_qcats: Sequence[str],
) -> str:
    """按 核账县域 + 引导类目 圈定方案集合并计算内容摘要。

    仅本县且属于引导类目（或未归属任何类目）的方案进入摘要；他县调价、
    他类（如工商业峰谷）方案变更不会改变本回执摘要，从而实现选择性失效。
    """
    slr_qset = {c for c in slr_qcats if c}
    slr_rows: List[Dict[str, object]] = []
    for tariff_plan in sorted(tariff_plans, key=lambda x: x.plan_id):
        if slr_county and tariff_plan.grid_county != slr_county:
            continue
        slr_pcats = {c for c in slr_plan_cats.get(tariff_plan.plan_id, ()) if c}
        if slr_qset and slr_pcats and slr_pcats.isdisjoint(slr_qset):
            continue
        slr_rows.append(
            {
                "plan_id": tariff_plan.plan_id,
                "title": tariff_plan.rebate_title,
                "county": tariff_plan.grid_county,
                "code": tariff_plan.rebate_code,
                "tags": sorted(tariff_plan.slr_tags),
                "settle_error_rate": tariff_plan.settle_error_rate,
                "base_score": tariff_plan.slr_base_score,
                "exposure_pos": tariff_plan.rebate_exp_pos,
                "is_new": tariff_plan.rebate_is_new,
                "win_start": tariff_plan.slr_win_start,
                "win_end": tariff_plan.slr_win_end,
                "meta": tariff_plan.slr_meta,
                "categories": sorted(slr_pcats),
            }
        )
    slr_body = json.dumps(
        {"scope": {"county": slr_county, "categories": sorted(slr_qset)}, "plans": slr_rows, "pkg": "solarrebate"},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(slr_body.encode("utf-8")).hexdigest()[:24]


def slr_compare_editions(
    slr_receipt_id: str,
    slr_bound: TariffGuideEditionVector,
    slr_live: TariffGuideEditionVector,
) -> TariffGuideReceiptCheck:
    slr_bm = slr_bound.serialize_slr_editions()
    slr_lm = slr_live.serialize_slr_editions()
    slr_diffs: List[str] = [sl for sl in ("lexicon", "catalog", "restriction", "telemetry") if slr_bm[sl] != slr_lm[sl]]
    if slr_diffs:
        return TariffGuideReceiptCheck(
            slr_receipt_id=slr_receipt_id,
            slr_valid=False,
            slr_block_reason="SLR_STALE_EDITION_MISMATCH",
            slr_mismatched=tuple(slr_diffs),
            slr_bound_ed=slr_bm,
            slr_live_ed=slr_lm,
        )
    return TariffGuideReceiptCheck(
        slr_receipt_id=slr_receipt_id,
        slr_valid=True,
        slr_block_reason="SLR_RECEIPT_VALID",
        slr_mismatched=(),
        slr_bound_ed=slr_bm,
        slr_live_ed=slr_lm,
    )


def slr_atomic_write_json(slr_dst: Path, slr_payload: Dict[str, object]) -> Path:
    slr_dst.parent.mkdir(parents=True, exist_ok=True)
    slr_tmp = slr_dst.with_suffix(slr_dst.suffix + ".tmp")
    slr_tmp.write_text(json.dumps(slr_payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(slr_tmp, slr_dst)
    return slr_dst
