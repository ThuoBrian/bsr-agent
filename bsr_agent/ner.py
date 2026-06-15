"""
NER-based name and vendor detection for GL redaction.

Uses presidio-analyzer with spaCy (en_core_web_lg) to auto-detect PERSON and
ORGANIZATION entities in free-text GL columns, then generates a Name/Type/ID
mapping compatible with the existing redaction pipeline (build_pattern_list /
process_dataframe). Detection never replaces text directly: consistent
per-unique-name IDs are required by the downstream matching pipeline.

All presidio/spaCy imports are lazy so commands that don't redact (reconcile,
init, validate-config) never pay the model load cost.
"""

from __future__ import annotations

import importlib.util
import re
from collections import Counter
from dataclasses import dataclass, field

import pandas as pd

from .redact import ID_PATTERNS, STOP_WORDS

SUPPORTED_ENTITIES = ["PERSON", "ORGANIZATION"]
DEFAULT_CONFIDENCE = 0.35  # below PERSON defaults but above ORGANIZATION floor
PERSON_PREFIX = "PRSN"
ORG_PREFIX = "VEND"
PERSON_TYPE = "Third Party"
ORG_TYPE = "Vendor"

_MODEL_NAME = "en_core_web_lg"
_TOKEN_PATTERN = re.compile(r"\[[A-Z][A-Z-]*\]")  # e.g. [PHONE-KE], [EMAIL]

MODEL_INSTALL_HINT = (
    "The NLP model is not installed. Re-run run.bat (Windows) or run.sh "
    "(macOS/Linux), or install it manually with:\n"
    "    python -m bsr_agent.install_model"
)


class NerModelNotAvailable(RuntimeError):
    """Raised when presidio/spaCy or the language model is missing."""

    def __init__(self, message: str = MODEL_INSTALL_HINT):
        super().__init__(message)


@dataclass
class DetectedEntity:
    """A unique entity found across the scanned columns."""

    text: str            # canonical casing (most frequent observed)
    entity_type: str     # "PERSON" | "ORGANIZATION"
    count: int           # total occurrences, weighted by cell frequency
    max_score: float     # highest Presidio confidence seen
    _casings: Counter = field(default_factory=Counter, repr=False, compare=False)


_ANALYZER = None


def is_model_available() -> bool:
    """Cheap check that presidio and the spaCy model are installed (no model load)."""
    return (
        importlib.util.find_spec("presidio_analyzer") is not None
        and importlib.util.find_spec(_MODEL_NAME) is not None
    )


def get_analyzer():
    """Build (once) and return the Presidio AnalyzerEngine backed by spaCy."""
    global _ANALYZER
    if _ANALYZER is not None:
        return _ANALYZER
    try:
        from presidio_analyzer import AnalyzerEngine
        from presidio_analyzer.nlp_engine import NlpEngineProvider

        configuration = {
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": "en", "model_name": _MODEL_NAME}],
        }
        provider = NlpEngineProvider(nlp_configuration=configuration)
        _ANALYZER = AnalyzerEngine(
            nlp_engine=provider.create_engine(), supported_languages=["en"]
        )
    except (ImportError, OSError) as exc:
        raise NerModelNotAvailable() from exc
    return _ANALYZER


def _clean_span(span: str) -> str:
    """Normalize a detected span so it survives word-boundary regex matching."""
    cleaned = span.strip()
    # Strip leading/trailing non-alphanumerics ("Ltd.", "(Acme", quotes) so the
    # \b anchors in build_pattern_list can match.
    cleaned = re.sub(r"^[^\w]+|[^\w]+$", "", cleaned)
    return cleaned.strip()


def _is_redactable(cleaned: str, from_split: bool = False) -> bool:
    """Filter out spans that are too short, IDs, tokens, or all stop words."""
    if len(cleaned) < 3:
        return False
    if any(pat.fullmatch(cleaned) for pat in ID_PATTERNS):
        return False
    # Fragments produced by splitting a |-joined span are only trustworthy if
    # they still look name-like (contain an uppercase letter).
    if from_split and not any(ch.isupper() for ch in cleaned):
        return False
    words = cleaned.split()
    if words and all(w.lower() in STOP_WORDS for w in words):
        return False
    return True


def detect_entities(
    df: pd.DataFrame,
    target_columns: list,
    confidence: float = DEFAULT_CONFIDENCE,
    analyzer=None,
) -> list[DetectedEntity]:
    """Scan target columns and return unique PERSON/ORGANIZATION entities.

    Each unique cell text is analyzed once and entity counts are weighted by
    how many cells contained that text (GL memos repeat heavily).
    """
    if analyzer is None:
        analyzer = get_analyzer()

    cell_counts: Counter = Counter()
    for col in target_columns:
        if col not in df.columns:
            continue
        for value in df[col]:
            text = str(value).strip()
            if text and text.lower() not in ("nan", "none"):
                cell_counts[text] += 1

    found: dict[str, DetectedEntity] = {}
    for text, cell_freq in cell_counts.items():
        results = analyzer.analyze(
            text=text,
            language="en",
            entities=SUPPORTED_ENTITIES,
            score_threshold=confidence,
        )
        for r in results:
            span = text[r.start:r.end]
            # NetSuite joins Memo | Description; never let a span bridge fields.
            parts = span.split("|")
            for part in parts:
                # Check replacement tokens like [EMAIL] before stripping brackets.
                if _TOKEN_PATTERN.fullmatch(part.strip()):
                    continue
                cleaned = _clean_span(part)
                if not _is_redactable(cleaned, from_split=len(parts) > 1):
                    continue
                key = cleaned.lower()
                entity = found.get(key)
                if entity is None:
                    entity = DetectedEntity(
                        text=cleaned, entity_type=r.entity_type,
                        count=0, max_score=0.0,
                    )
                    found[key] = entity
                entity.count += cell_freq
                entity._casings[cleaned] += cell_freq
                if r.score > entity.max_score:
                    entity.max_score = r.score
                    # On PERSON/ORGANIZATION conflict keep the higher-scored type.
                    entity.entity_type = r.entity_type

    entities = list(found.values())
    for e in entities:
        e.text = e._casings.most_common(1)[0][0]
    entities.sort(key=lambda e: (-e.count, e.text.lower()))
    return entities


def generate_ner_mapping(
    entities: list[DetectedEntity],
    prior_mapping: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Build a Name/Type/ID mapping from detected entities.

    PERSON -> Third Party / PRSN-###, ORGANIZATION -> Vendor / VEND-###.
    Output round-trips through load_mapping() validation. When a prior mapping
    is given, its rows win on name collisions and ID numbering continues from
    its highest suffix per prefix, so the same entity keeps the same ID across
    monthly runs.
    """
    counters = {PERSON_PREFIX: 0, ORG_PREFIX: 0}
    prior_names: set[str] = set()
    prior_rows: list[dict] = []

    if prior_mapping is not None and len(prior_mapping):
        for r in prior_mapping.to_dict("records"):
            prior_rows.append({"Name": r["Name"], "Type": r["Type"], "ID": r["ID"]})
            prior_names.add(str(r["Name"]).strip().lower())
            m = re.fullmatch(r"([A-Z]+)-(\d+)", str(r["ID"]).strip())
            if m and m.group(1) in counters:
                counters[m.group(1)] = max(counters[m.group(1)], int(m.group(2)))

    new_rows = []
    for e in entities:
        if e.text.lower() in prior_names:
            continue
        prefix = PERSON_PREFIX if e.entity_type == "PERSON" else ORG_PREFIX
        counters[prefix] += 1
        new_rows.append({
            "Name": e.text,
            "Type": PERSON_TYPE if e.entity_type == "PERSON" else ORG_TYPE,
            "ID": f"{prefix}-{counters[prefix]:03d}",
        })

    return pd.DataFrame(prior_rows + new_rows, columns=["Name", "Type", "ID"])
