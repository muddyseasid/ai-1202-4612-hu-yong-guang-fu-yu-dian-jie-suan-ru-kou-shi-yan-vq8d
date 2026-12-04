from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class TariffGuideEditionVector:
    slr_lex_g: int
    slr_cat_g: int
    slr_res_g: int
    slr_tel_g: int

    def serialize_slr_editions(self) -> Dict[str, int]:
        return {
            "lexicon": self.slr_lex_g,
            "catalog": self.slr_cat_g,
            "restriction": self.slr_res_g,
            "telemetry": self.slr_tel_g,
        }


@dataclass(frozen=True)
class SplitReceipt:
    slr_receipt_id: str
    slr_issued_at: str
    slr_query_text: str
    slr_outcome_code: str
    slr_editions: TariffGuideEditionVector
    slr_edition_digest: str
    slr_item_ids: Tuple[str, ...] = field(default_factory=tuple)
    slr_feedback_cnt: int = 0
    slr_grid_county: str = ""
    slr_category: str = ""
    slr_categories: Tuple[str, ...] = field(default_factory=tuple)
    slr_lexicon_terms: Tuple[Dict[str, str], ...] = field(default_factory=tuple)
    slr_county_digest: str = ""
    slr_user_id: str = ""

    def serialize_slr_receipt(self) -> Dict[str, Any]:
        return {
            "receipt_id": self.slr_receipt_id,
            "issued_at": self.slr_issued_at,
            "query_text": self.slr_query_text,
            "outcome_code": self.slr_outcome_code,
            "editions": self.slr_editions.serialize_slr_editions(),
            "edition_digest": self.slr_edition_digest,
            "item_ids": list(self.slr_item_ids),
            "feedback_count": self.slr_feedback_cnt,
            "grid_county": self.slr_grid_county,
            "guidance_category": self.slr_category,
            "guidance_categories": list(self.slr_categories),
            "lexicon_terms": [dict(t) for t in self.slr_lexicon_terms],
            "county_digest": self.slr_county_digest,
            "user_id": self.slr_user_id,
        }


@dataclass(frozen=True)
class TariffGuideReceiptCheck:
    slr_receipt_id: str
    slr_valid: bool
    slr_block_reason: str
    slr_mismatched: Tuple[str, ...] = field(default_factory=tuple)
    slr_bound_ed: Dict[str, int] = field(default_factory=dict)
    slr_live_ed: Dict[str, int] = field(default_factory=dict)
    slr_grid_county: str = ""
    slr_category: str = ""
    slr_lexicon_terms: Tuple[Dict[str, str], ...] = field(default_factory=tuple)
    slr_details: Dict[str, Any] = field(default_factory=dict)

    def serialize_slr_check(self) -> Dict[str, Any]:
        return {
            "receipt_id": self.slr_receipt_id,
            "valid": self.slr_valid,
            "reason_code": self.slr_block_reason,
            "mismatched_slots": list(self.slr_mismatched),
            "bound_editions": dict(self.slr_bound_ed),
            "live_editions": dict(self.slr_live_ed),
            "grid_county": self.slr_grid_county,
            "guidance_category": self.slr_category,
            "lexicon_terms": [dict(t) for t in self.slr_lexicon_terms],
            "details": dict(self.slr_details),
        }
