"""Capability matching for Compass — decide WHICH feature, never dispatch it."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from config.capabilities import (
    CAPABILITIES,
    CapabilityEntry,
    public_capability_summaries,
)


@dataclass
class CapabilityMatch:
    key: str
    capability: CapabilityEntry
    missing_fields: list[str] = field(default_factory=list)
    filled_fields: dict[str, Any] = field(default_factory=dict)
    score: float = 0.0


# Stopwords ignored when scoring trigger example overlap.
_STOP = frozenset(
    {
        "a",
        "an",
        "the",
        "me",
        "my",
        "to",
        "for",
        "of",
        "and",
        "or",
        "in",
        "on",
        "at",
        "is",
        "are",
        "do",
        "you",
        "your",
        "i",
        "new",
        "this",
        "that",
    }
)

# Minimum score to accept a match (avoids joke/false-positive hits).
_MATCH_THRESHOLD = 2.5


def _tokens(text: str) -> set[str]:
    return {
        t
        for t in re.findall(r"[a-z0-9]+", (text or "").lower())
        if t not in _STOP and len(t) > 1
    }


def _field_present(intent: dict[str, Any], name: str) -> bool:
    value = intent.get(name)
    if value is None:
        return False
    if isinstance(value, str) and not value.strip():
        return False
    if isinstance(value, (list, dict)) and len(value) == 0:
        return False
    return True


def _utterance(intent: dict[str, Any]) -> str:
    for key in ("transcript", "utterance", "text", "command"):
        raw = intent.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


class CapabilityRegistryService:
    """
    Maps structured voice intent → a registered capability.

    STRICT: only decides which capability matches. Never calls handlers.
    """

    def __init__(self, capabilities: list[CapabilityEntry] | None = None) -> None:
        self._capabilities = list(capabilities) if capabilities is not None else list(
            CAPABILITIES
        )

    def list_descriptions(self) -> list[dict[str, Any]]:
        """Live registry summaries — used for 'what can you do, Compass?'."""
        return public_capability_summaries(self._capabilities)

    def describe_for_speech(self) -> str:
        lines = [
            f"{item['key']}: {item['description']} "
            f"(e.g. {', '.join(item['trigger_examples'][:2])})"
            for item in self.list_descriptions()
        ]
        return "I can help with: " + "; ".join(lines)

    def match(self, extracted_intent: dict[str, Any]) -> CapabilityMatch | None:
        if not extracted_intent:
            return None

        utterance = _utterance(extracted_intent)
        utter_tokens = _tokens(utterance)
        best: CapabilityMatch | None = None

        for entry in self._capabilities:
            score = self._score(entry, utter_tokens, extracted_intent)
            if score < _MATCH_THRESHOLD:
                continue
            missing = [
                f for f in entry["required_fields"] if not _field_present(extracted_intent, f)
            ]
            filled = {
                f: extracted_intent.get(f)
                for f in entry["required_fields"]
                if _field_present(extracted_intent, f)
            }
            # Also retain useful optional ICP fields for dispatch later.
            for optional in (
                "company_size",
                "keywords",
                "flag",
                "pipeline_id",
                "lead_id",
                "industry",
                "location",
                "target_count",
            ):
                if optional not in filled and _field_present(extracted_intent, optional):
                    filled[optional] = extracted_intent[optional]

            candidate = CapabilityMatch(
                key=entry["key"],
                capability=entry,
                missing_fields=missing,
                filled_fields=filled,
                score=score,
            )
            if best is None or candidate.score > best.score:
                best = candidate

        return best

    def _score(
        self,
        entry: CapabilityEntry,
        utter_tokens: set[str],
        intent: dict[str, Any],
    ) -> float:
        score = 0.0

        # Trigger example keyword overlap.
        for example in entry["trigger_examples"]:
            example_tokens = _tokens(example)
            if not example_tokens:
                continue
            overlap = example_tokens & utter_tokens
            if overlap:
                score += 1.5 * (len(overlap) / len(example_tokens))
                # Strong boost when a short example is essentially present.
                if example_tokens <= utter_tokens:
                    score += 2.0

        # Explicit capability key in utterance (e.g. "run_pipeline").
        if entry["key"].replace("_", " ") in " ".join(sorted(utter_tokens)) or entry[
            "key"
        ] in (_utterance(intent).lower()):
            score += 3.0

        # Field-signal boost for ICP-heavy capabilities (run_pipeline).
        present_required = sum(
            1 for f in entry["required_fields"] if _field_present(intent, f)
        )
        if entry["required_fields"]:
            score += 1.2 * present_required
        else:
            # Prefer empty-required capabilities when their trigger words hit.
            pass

        # Pipeline-start lexical cues without a strong alternative match.
        if entry["key"] == "run_pipeline":
            pipeline_cues = {"find", "leads", "lead", "companies", "company", "pipeline", "search", "brands"}
            if utter_tokens & pipeline_cues:
                score += 1.5
            if present_required >= 2:
                score += 1.0

        if entry["key"] == "list_capabilities":
            help_cues = {"what", "can", "capabilities", "help", "commands", "compass"}
            if len(utter_tokens & help_cues) >= 2 or "capabilities" in utter_tokens:
                score += 4.0

        return score


def build_capability_registry_service(
    capabilities: list[CapabilityEntry] | None = None,
) -> CapabilityRegistryService:
    return CapabilityRegistryService(capabilities=capabilities)
