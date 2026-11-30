"""Generate Clinic B and its ground truth (FR-SRC3).

Usage (normally through `make clinic-b`):
    uv run python -m sources.clinic_b --unique-dir DIR --out DIR --seed N --as-of YYYYMMDD
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

import httpx

from sources.clinic_b.generate import generate
from sources.clinic_b.io import fetch_hospital_a, read_synthea_patients, write_clinic_b, write_truth
from sources.clinic_b.noise import NOISE_LEVELS


def main(argv: list[str] | None = None, transport: httpx.BaseTransport | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fhir-url", default="http://127.0.0.1:48090/fhir")
    parser.add_argument(
        "--unique-dir", type=Path, required=True, help="Synthea output for unique patients"
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="directory for patients.csv and truth"
    )
    parser.add_argument("--sample-rate", type=float, default=0.15)
    parser.add_argument("--noise-level", choices=sorted(NOISE_LEVELS), default="medium")
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True, help="e.g. 20261101")
    args = parser.parse_args(argv)

    with httpx.Client(
        base_url=args.fhir_url.rstrip("/") + "/", timeout=60.0, transport=transport
    ) as client:
        hospital_a = fetch_hospital_a(client)
    unique = read_synthea_patients(args.unique_dir)
    patients, truth = generate(
        hospital_a, unique, args.sample_rate, NOISE_LEVELS[args.noise_level], args.seed, args.as_of
    )
    summary = {
        "hospital_a_living": len(hospital_a),
        "unique_available": len(unique),
        "clinic_b_patients": write_clinic_b(args.out / "patients.csv", patients),
        "linked_to_hospital_a": sum(link.hospital_a_id is not None for link in truth),
        "truth_rows": write_truth(args.out / "truth_patient_links.csv", truth),
        "records_with_noise": sum(bool(link.noise) for link in truth),
        "noise_level": args.noise_level,
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
