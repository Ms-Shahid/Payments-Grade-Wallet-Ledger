"""
APScheduler job: nightly fraud analysis.

For each risk_flag created today that has no llm_explanation:
  1. Fetch the fired rule and the last 10 transfers for that source account.
  2. Build a prompt and call llm_provider.complete().
  3. Parse the JSON response (label must be: likely_ok | review | likely_fraud).
  4. UPDATE risk_flags with llm_label and llm_explanation.

Errors are caught per flag so a single LLM failure does not abort the whole job.
"""

import json
import logging

from sqlalchemy import text

from app.database import engine
from app.services.llm import get_llm_provider

logger = logging.getLogger(__name__)

VALID_LABELS = {"likely_ok", "review", "likely_fraud"}


def fraud_analysis_job() -> None:
    """Entry point called by APScheduler at 03:00 UTC daily."""
    logger.info("Starting nightly fraud analysis job")

    llm_provider = get_llm_provider()

    try:
        with engine.connect() as conn:
            # Fetch flags created today that have not yet been analysed
            flags = conn.execute(
                text(
                    """
                    SELECT rf.id AS flag_id,
                           rf.transfer_id,
                           rf.rule_id,
                           t.source_account_id
                    FROM risk_flags rf
                    JOIN transfers t ON t.id = rf.transfer_id
                    WHERE rf.flagged_at::date = current_date
                      AND rf.llm_explanation IS NULL
                    ORDER BY rf.id
                    """
                )
            ).mappings().all()

            logger.info("Found %d unanalysed risk flags for today", len(flags))

            for flag in flags:
                try:
                    _analyse_flag(conn, llm_provider, flag)
                    conn.commit()
                except Exception:
                    logger.exception(
                        "Failed to analyse risk flag id=%d", flag["flag_id"]
                    )
                    conn.rollback()

    except Exception:
        logger.exception("Fraud analysis job raised an unhandled exception")


def _analyse_flag(conn, llm_provider, flag) -> None:
    """Analyse a single risk flag and persist the LLM result."""
    flag_id = flag["flag_id"]
    transfer_id = flag["transfer_id"]
    rule_id = flag["rule_id"]
    source_account_id = flag["source_account_id"]

    # Fetch rule details
    rule = conn.execute(
        text(
            """
            SELECT id, name, rule_type, threshold_amount, threshold_count,
                   window_minutes, action
            FROM risk_rules
            WHERE id = :rid
            """
        ),
        {"rid": rule_id},
    ).mappings().fetchone()

    if rule is None:
        logger.warning("Rule id=%d not found for flag id=%d", rule_id, flag_id)
        return

    # Fetch last 10 completed transfers for the source account
    recent_transfers = conn.execute(
        text(
            """
            SELECT id, amount, transfer_type, status, note, created_at
            FROM transfers
            WHERE source_account_id = :src
              AND status = 'completed'
            ORDER BY created_at DESC
            LIMIT 10
            """
        ),
        {"src": source_account_id},
    ).mappings().all()

    # Fetch the flagged transfer
    flagged_transfer = conn.execute(
        text(
            """
            SELECT id, amount, transfer_type, status, note, created_at
            FROM transfers
            WHERE id = :tid
            """
        ),
        {"tid": transfer_id},
    ).mappings().fetchone()

    # Build prompt
    system_prompt = "You are a fraud analyst. Classify this transfer."
    user_message = json.dumps(
        {
            "classify": True,
            "flagged_transfer": dict(flagged_transfer) if flagged_transfer else {},
            "fired_rule": {
                "name": rule["name"],
                "rule_type": rule["rule_type"],
                "threshold_amount": rule["threshold_amount"],
                "threshold_count": rule["threshold_count"],
                "window_minutes": rule["window_minutes"],
                "action": rule["action"],
            },
            "recent_transfers_last_10": [dict(t) for t in recent_transfers],
        },
        default=str,
    )

    response_text = llm_provider.complete(system_prompt, user_message)

    # Parse JSON response
    try:
        parsed = json.loads(response_text)
        label = parsed.get("label", "")
        explanation = parsed.get("explanation", "")
    except (json.JSONDecodeError, AttributeError):
        logger.warning(
            "LLM returned non-JSON for flag id=%d: %r", flag_id, response_text
        )
        label = "review"
        explanation = "LLM response could not be parsed."

    # Validate label
    if label not in VALID_LABELS:
        logger.warning(
            "Unexpected label %r for flag id=%d, defaulting to 'review'",
            label,
            flag_id,
        )
        label = "review"

    # Persist result
    conn.execute(
        text(
            """
            UPDATE risk_flags
            SET llm_label = :label,
                llm_explanation = :explanation
            WHERE id = :fid
            """
        ),
        {"label": label, "explanation": str(explanation), "fid": flag_id},
    )

    logger.info(
        "Flag id=%d analysed: label=%s", flag_id, label
    )
