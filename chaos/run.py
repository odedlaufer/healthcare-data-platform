"""Run fault-injection scenarios and write docs/fault-injection.md (PRD 8.5, CH-1 to CH-5).

Prerequisites: the core stack (make up); CH-1 needs HAPI FHIR with Hospital A (make fhir-up);
CH-3 needs the ADT intake (make adt-up); CH-4 reads the last vocab_refresh run.

Usage (normally through `make chaos`):
    uv run python -m chaos.run all|ch1|ch2|ch3|ch4|ch5 [...]
"""

import argparse
import json
import sys
import traceback

from chaos import report
from chaos.scenarios import SCENARIOS, now


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("scenarios", nargs="+")
    args = parser.parse_args(argv)
    unknown = set(args.scenarios) - {"all", *SCENARIOS}
    if unknown:
        parser.error(f"unknown scenario(s): {', '.join(sorted(unknown))}")
    chosen = list(SCENARIOS) if "all" in args.scenarios else args.scenarios
    failed = 0
    for name in chosen:
        try:
            result = SCENARIOS[name]()
        except Exception as error:  # a crash is a result too: record it and go on
            result = report.Result(
                name.upper().replace("CH", "CH-"),
                False,
                now(),
                observed=[f"The scenario stopped with {type(error).__name__}: {error}"],
                details={"traceback": traceback.format_exc()[-3000:]},
            )
            print(traceback.format_exc(), file=sys.stderr)
        report.save(result)
        failed += not result.passed
        print(
            json.dumps(
                {"scenario": result.id, "passed": result.passed, "observed": result.observed},
                indent=2,
            )
        )
    print(f"wrote {report.write()}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
