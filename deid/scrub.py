"""Scrub PHI from clinical note text with Presidio and the deterministic detectors (FR-DE4).

Each note is analysed three ways and every finding is replaced by its entity type
(``<PERSON>``, ``<DATE_TIME>``, ``<PHONE_NUMBER>``...), ages over 89 by ``90+``:

- Presidio's analyzer with a spaCy model (``en_core_web_md``): names, locations and dates by
  named-entity recognition, and Presidio's recognisers for phones, e-mail, SSNs, URLs, IP
  addresses, licences, passports, cards and bank numbers.
- The deterministic detectors (deid.patterns): written formats of phones, SSNs, e-mail,
  record numbers (custom recognisers for MRN formats), dates, street addresses, ages over 89.
- The note's patient's own identifiers from the raw record: names (with and without
  Synthea's digits), record number, phone, address and city.

The scrubbed text is checked again with the deterministic detectors and the patient's
identifiers; a note in which anything is still found is dropped (its text is not published),
which is the PRD's rule for low confidence. Nothing here reads the planted-PHI truth.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from presidio_analyzer import AnalyzerEngine, RecognizerResult
from presidio_analyzer.nlp_engine import NlpEngineProvider
from presidio_anonymizer import AnonymizerEngine
from presidio_anonymizer.entities import OperatorConfig

from deid.patterns import PatientIdentifiers, Span, detect

DEFAULT_MODEL = "en_core_web_md"
SCORE_THRESHOLD = 0.35
# Presidio's entities to look for; the deterministic detectors add MRN, STREET_ADDRESS and
# AGE_90_PLUS, and the patient's identifiers PERSON, MRN, PHONE_NUMBER and LOCATION.
PRESIDIO_ENTITIES = (
    "PERSON",
    "LOCATION",
    "DATE_TIME",
    "PHONE_NUMBER",
    "EMAIL_ADDRESS",
    "US_SSN",
    "URL",
    "IP_ADDRESS",
    "MEDICAL_LICENSE",
    "US_DRIVER_LICENSE",
    "US_PASSPORT",
    "CREDIT_CARD",
    "IBAN_CODE",
)
REPLACEMENTS = {"AGE_90_PLUS": "90+"}


@dataclass(frozen=True, slots=True)
class ScrubResult:
    text: str | None  # None: dropped, or there was no text
    status: str  # scrubbed, dropped or empty
    entities: dict[str, int] = field(default_factory=dict)


def residual(text: str, patient: PatientIdentifiers) -> list[Span]:
    """What the deterministic detectors still find in scrubbed text."""
    return detect(text, patient)


class Scrubber:
    """Presidio's engines, built once per process (loading the spaCy model takes seconds)."""

    def __init__(
        self, model: str = DEFAULT_MODEL, score_threshold: float = SCORE_THRESHOLD
    ) -> None:
        provider = NlpEngineProvider(
            nlp_configuration={
                "nlp_engine_name": "spacy",
                "models": [{"lang_code": "en", "model_name": model}],
            }
        )
        self._analyzer = AnalyzerEngine(
            nlp_engine=provider.create_engine(), supported_languages=["en"]
        )
        self._anonymizer = AnonymizerEngine()  # type: ignore[no-untyped-call]
        self._operators = {
            entity: OperatorConfig("replace", {"new_value": value})
            for entity, value in REPLACEMENTS.items()
        }
        self._threshold = score_threshold

    def findings(self, text: str, patient: PatientIdentifiers) -> list[Any]:
        """Presidio's results plus the deterministic spans, as Presidio RecognizerResults."""
        results: list[Any] = list(
            self._analyzer.analyze(
                text=text,
                language="en",
                entities=list(PRESIDIO_ENTITIES),
                score_threshold=self._threshold,
            )
        )
        results += [
            RecognizerResult(entity_type=s.entity, start=s.start, end=s.end, score=1.0)
            for s in detect(text, patient)
        ]
        return results

    def scrub(self, text: str | None, patient: PatientIdentifiers) -> ScrubResult:
        if not text or not text.strip():
            return ScrubResult(None, "empty")
        results = self.findings(text, patient)
        scrubbed: str = self._anonymizer.anonymize(
            text=text, analyzer_results=results, operators=self._operators
        ).text
        entities = dict(sorted(Counter(r.entity_type for r in results).items()))
        if residual(scrubbed, patient):
            return ScrubResult(None, "dropped", entities)
        return ScrubResult(scrubbed, "scrubbed", entities)


# One scrubber per worker process ------------------------------------------------------------

_SCRUBBER: Scrubber | None = None


def init_worker(model: str, score_threshold: float) -> None:
    global _SCRUBBER
    _SCRUBBER = Scrubber(model, score_threshold)


def scrub_in_worker(item: tuple[str | None, PatientIdentifiers]) -> ScrubResult:
    if _SCRUBBER is None:
        raise RuntimeError("init_worker was not called in this process")
    return _SCRUBBER.scrub(*item)


def entity_totals(results: Iterable[ScrubResult]) -> dict[str, int]:
    totals: Counter[str] = Counter()
    for result in results:
        totals.update(result.entities)
    return dict(sorted(totals.items()))
