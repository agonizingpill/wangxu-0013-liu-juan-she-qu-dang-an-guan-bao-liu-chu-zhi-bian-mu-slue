"""Split one copied intake summary into Chinese and English evidence lanes.

The intake column historically copies the Chinese body text and the English
transfer sheet into a single field.  The catalog policy treats the two scripts
as independent evidence lanes: each lane is scored by the same verified-example
model and its hits are persisted separately.  Adjudication rules are versioned
so that later rule updates never rewrite an existing suggestion.
"""
import re
from hashlib import sha256
from unicodedata import normalize

from domain.retention_policy import MIN_CONFIDENCE

LANE_ZH = "zh"
LANE_EN = "en"
LANES = (LANE_ZH, LANE_EN)

# Stamped on every assessment and triage result produced by this rule set.
RULE_VERSION = "bilingual-triage-v1"
# Assessments created before bilingual lanes existed keep this stamp and are
# still honoured by the proposal and manifest workflows.
LEGACY_RULE_VERSION = "legacy-single-v0"
DEFAULT_REVIEW_CAPACITY = 5

LANE_LABELS = {LANE_ZH: "中文正文", LANE_EN: "英文移交单"}
CATEGORY_LABELS = {
    "short": "短期处置(short)",
    "extended": "延长保存(extended)",
    "permanent": "永久保存(permanent)",
}

# Route values persisted on box_triage_results.
ROUTE_PROPOSAL_READY = "proposal_ready"
ROUTE_MANUAL_REVIEW = "manual_review"
ROUTE_REVIEW_WAITING = "review_waiting"

# Decision codes.
CODE_AGREE = "sides_agree"
CODE_CONFLICT = "category_conflict"
CODE_MISSING_ZH = "missing_zh"
CODE_MISSING_EN = "missing_en"
CODE_ZERO_TERMS = "zero_recognizable_terms"
CODE_LOW_CONFIDENCE = "low_confidence"
CODE_CAPACITY_DEFERRED = "review_capacity_deferred"

# Priority for limited review slots: lower number wins the slot.
PRIORITY_CONFLICT = 0
PRIORITY_MISSING_SIDE = 1
PRIORITY_WEAK_EVIDENCE = 2
PRIORITY_AGREE = 3

_RUN_RE = re.compile(r"[a-z0-9]+|[㐀-鿿]+")
_CJK_RE = re.compile(r"[㐀-鿿]")


def text_digest(text: str) -> str:
    return sha256((text or "").encode("utf-8")).hexdigest()


def lane_runs(text: str) -> list[str]:
    """Return script runs using the same NFKC/casefold normalization as the model."""
    normalized = normalize("NFKC", text or "").casefold()
    return _RUN_RE.findall(normalized)


def split_lanes(text: str) -> dict[str, str]:
    """Split mixed copy into ``zh`` (CJK runs) and ``en`` (Latin/digit runs)."""
    lanes = {LANE_ZH: [], LANE_EN: []}
    for run in lane_runs(text):
        lane = LANE_ZH if _CJK_RE.search(run) else LANE_EN
        lanes[lane].append(run)
    return {lane: " ".join(parts) for lane, parts in lanes.items()}


def merge_lanes(description: str, supplements: list[dict] | None = None) -> tuple[dict[str, str], list[int]]:
    """Merge the intake column and late supplement records into lane texts.

    Supplements are additive inputs for a *new* assessment only; callers never
    mutate earlier assessment rows with the result.
    """
    collected = {LANE_ZH: [], LANE_EN: []}
    supplement_ids: list[int] = []
    sources = [description or ""]
    for supplement in supplements or []:
        sources.append(supplement["text"] or "")
        supplement_ids.append(supplement["id"])
    for source in sources:
        parts = split_lanes(source)
        collected[LANE_ZH].append(parts[LANE_ZH])
        collected[LANE_EN].append(parts[LANE_EN])
    lane_texts = {
        lane: " ".join(part for part in collected[lane] if part)
        for lane in LANES
    }
    return lane_texts, supplement_ids


def build_side(lane: str, lane_text: str, result: dict) -> dict:
    """Shape one model scoring call into the persisted/serialized side record."""
    matched = int(result["matched_terms"])
    if matched > 0:
        status = "hit"
        recognizable = True
    elif lane_text.strip():
        status = "zero_terms"
        recognizable = False
    else:
        status = "absent"
        recognizable = False
    tokens = result.get("matched_tokens", [])
    return {
        "lane": lane,
        "language": lane,
        "lane_label": LANE_LABELS[lane],
        "lane_text": lane_text,
        "category": result["category"],
        "confidence": float(result["confidence"]),
        "scores": result["scores"],
        "matched_terms": matched,
        "hit_count": matched,
        "matched_tokens": tokens,
        "matched_words": tokens,
        "recognizable": recognizable,
        "evidence_status": status,
        "text_digest": text_digest(lane_text),
    }


def serialize_side(row: dict) -> dict:
    """Serialize a ``catalog_assessment_sides`` row with response aliases."""
    lane = row["lane"]
    matched = int(row["matched_terms"])
    return {
        "id": row["id"],
        "assessment_id": row["assessment_id"],
        "lane": lane,
        "language": lane,
        "lane_label": LANE_LABELS.get(lane, lane),
        "lane_text": row["lane_text"],
        "category": row["category"],
        "confidence": float(row["confidence"]),
        "scores": row["scores"],
        "matched_terms": matched,
        "hit_count": matched,
        "matched_tokens": row["matched_tokens"] or [],
        "matched_words": row["matched_tokens"] or [],
        "recognizable": bool(row["recognizable"]) and matched > 0,
        "evidence_status": row["evidence_status"],
        "text_digest": row["text_digest"],
        "created_at": row["created_at"],
    }


def _lane_name(lane: str) -> str:
    return LANE_LABELS.get(lane, lane)


def adjudicate(sides: list[dict], min_confidence: float = MIN_CONFIDENCE) -> dict:
    """Apply the versioned bilingual routing rules to one assessment's sides.

    The verdict is deterministic and does not depend on any review capacity;
    capacity allocation happens afterward across the whole batch.
    """
    by_lane = {side["lane"]: side for side in sides if side.get("lane") in LANES}
    missing_sides = [lane for lane in LANES if not by_lane.get(lane) or not by_lane[lane]["recognizable"]]
    recognizable = {lane: by_lane[lane] for lane in LANES if lane not in missing_sides}

    if len(recognizable) == 2:
        zh = recognizable[LANE_ZH]
        en = recognizable[LANE_EN]
        if zh["category"] != en["category"]:
            permanent_involved = "permanent" in {zh["category"], en["category"]}
            weakest = min(float(zh["confidence"]), float(en["confidence"]))
            risk = 100.0 + (20.0 if permanent_involved else 0.0) + (1.0 - weakest) * 10.0
            return {
                "decision_code": CODE_CONFLICT,
                "reason_codes": [CODE_CONFLICT],
                "conflict": True,
                "missing_sides": [],
                "priority": PRIORITY_CONFLICT,
                "risk_score": round(risk, 4),
                "suggested_category": None,
                "reason": (
                    f"Chinese lane suggests {zh['category']} while the English transfer lane "
                    f"suggests {en['category']}; differing lane categories must not enter the "
                    "pending-signature desk directly"
                ),
                "message": (
                    f"两边类别不一致：中文正文建议「{CATEGORY_LABELS[zh['category']]}」，"
                    f"英文移交单建议「{CATEGORY_LABELS[en['category']]}」；须复核裁决，不得直接进入待签。"
                ),
            }
        agreed = zh["category"]
        weakest = min(float(zh["confidence"]), float(en["confidence"]))
        if weakest < min_confidence:
            return {
                "decision_code": CODE_LOW_CONFIDENCE,
                "reason_codes": [CODE_AGREE, CODE_LOW_CONFIDENCE],
                "conflict": False,
                "missing_sides": [],
                "priority": PRIORITY_WEAK_EVIDENCE,
                "risk_score": round(30.0 + (min_confidence - weakest) * 100.0, 4),
                "suggested_category": agreed,
                "reason": f"Both lanes agree on {agreed}, but the weakest confidence {weakest:.3f} is below {min_confidence:.2f}",
                "message": f"两边类别一致（{CATEGORY_LABELS[agreed]}），但置信度偏低（{weakest:.2f}），提交提议时须附人工复核说明。",
            }
        return {
            "decision_code": CODE_AGREE,
            "reason_codes": [CODE_AGREE],
            "conflict": False,
            "missing_sides": [],
            "priority": PRIORITY_AGREE,
            "risk_score": 0.0,
            "suggested_category": agreed,
            "reason": f"Chinese and English lanes both recognize evidence and agree on {agreed}",
            "message": f"中文正文与英文移交单命中一致，均建议「{CATEGORY_LABELS[agreed]}」，可进入提议通道。",
        }

    if len(recognizable) == 1:
        present_lane = next(iter(recognizable))
        missing_lane = missing_sides[0]
        present = recognizable[present_lane]
        codes = [f"missing_{missing_lane}"]
        priority = PRIORITY_MISSING_SIDE
        risk = 60.0 + (1.0 - float(present["confidence"])) * 10.0
        if float(present["confidence"]) < min_confidence:
            codes.append(CODE_LOW_CONFIDENCE)
            risk += 10.0
        return {
            "decision_code": f"missing_{missing_lane}",
            "reason_codes": codes,
            "conflict": False,
            "missing_sides": missing_sides,
            "priority": priority,
            "risk_score": round(risk, 4),
            "suggested_category": present["category"],
            "reason": (
                f"The {_lane_name(missing_lane)} lane has no recognizable catalog terms "
                f"(status {by_lane.get(missing_lane, {}).get('evidence_status', 'absent')}); "
                f"the {_lane_name(present_lane)} lane suggests {present['category']}"
            ),
            "message": (
                f"缺少{_lane_name(missing_lane)}侧可识别词：{_lane_name(missing_lane)}未检出可识别词，"
                f"已写明缺{LANE_LABELS[missing_lane]}边；现有{_lane_name(present_lane)}建议为"
                f"「{CATEGORY_LABELS[present['category']]}」，须按缺边情形复核。"
            ),
        }

    return {
        "decision_code": CODE_ZERO_TERMS,
        "reason_codes": [CODE_ZERO_TERMS],
        "conflict": False,
        "missing_sides": list(LANES),
        "priority": PRIORITY_WEAK_EVIDENCE,
        "risk_score": 40.0,
        "suggested_category": None,
        "reason": "Neither the Chinese nor the English lane contains recognizable catalog terms",
        "message": "中文正文与英文移交单两侧均未检出可识别词，无法形成类别建议，须人工复核。",
    }


def allocate_routes(items: list[dict], review_capacity: int) -> dict[str, tuple[str, int | None]]:
    """Allocate the limited review slots across one batch.

    ``items`` are ``{"accession": ..., "verdict": adjudicate(...)}``.
    Conflict boxes always stay out of the proposal-ready route: they take a
    slot first; any conflict that cannot fit waits in ``review_waiting``.
    Other review candidates that miss the quota are deferred to the proposal
    track with the capacity-deferred code still recorded on the box result.
    """
    allocation: dict[str, tuple[str, int | None]] = {}
    review_items = [item for item in items if item["verdict"]["priority"] < PRIORITY_AGREE]
    review_items.sort(key=lambda item: (
        item["verdict"]["priority"],
        -item["verdict"]["risk_score"],
        item["accession"],
    ))
    for index, item in enumerate(review_items):
        accession = item["accession"]
        verdict = item["verdict"]
        if index < review_capacity:
            allocation[accession] = (ROUTE_MANUAL_REVIEW, index + 1)
        elif verdict["conflict"]:
            allocation[accession] = (ROUTE_REVIEW_WAITING, None)
        else:
            verdict["reason_codes"] = [*verdict["reason_codes"], CODE_CAPACITY_DEFERRED]
            verdict["capacity_deferred"] = True
            allocation[accession] = (ROUTE_PROPOSAL_READY, None)
    for item in items:
        allocation.setdefault(item["accession"], (ROUTE_PROPOSAL_READY, None))
    return allocation
