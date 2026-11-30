"""Plant PHI into a sample of Hospital A's notes and write the ground truth (FR-SRC4).

Usage (normally through `make plant-phi`):
    uv run python -m sources.phi --out FILE --seed N --as-of YYYYMMDD
"""

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import httpx

from sources.phi.hapi import document_ids, is_sampled, plant_note, write_truth


def main(argv: list[str] | None = None, transport: httpx.BaseTransport | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fhir-url", default="http://127.0.0.1:48090/fhir")
    parser.add_argument("--out", type=Path, required=True, help="truth CSV to write")
    parser.add_argument("--sample-rate", type=float, default=0.02)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True, help="e.g. 20261101")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)

    base_url = args.fhir_url.rstrip("/") + "/"
    headers = {"Accept": "application/fhir+json"}
    with httpx.Client(
        base_url=base_url, headers=headers, timeout=60.0, transport=transport
    ) as client:
        all_ids = list(document_ids(client))
        sampled = [d for d in all_ids if is_sampled(d, args.seed, args.sample_rate)]
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            notes = list(pool.map(lambda d: plant_note(client, d, args.seed, args.as_of), sampled))

    summary = {
        "notes": len(all_ids),
        "notes_sampled": len(sampled),
        "notes_written": sum(note.written for note in notes),
        "planted_values": write_truth(args.out, notes),
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
