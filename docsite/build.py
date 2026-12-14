"""Build the documentation site for GitHub Pages (PRD 8.4, docs.yml).

The site is the dbt docs (generated with --static into one page), and the project's documents
as pages: the mapping specification, the DQD sample report, the fault-injection results, the
benchmarks, the data sources and every ADR, under one index. Markdown is rendered with the
``markdown`` package, which the workflow adds for this step only (uv run --with markdown).

Usage (docs.yml, after dbt docs generate --static):
    uv run --with markdown python -m docsite.build _site
"""

import html
import re
import shutil
import sys
from pathlib import Path

DOCS = Path("docs")
DBT_DOCS = Path("dbt/target/static_index.html")
REPO = "https://github.com/odedlaufer/healthcare-data-platform"
PAGES = (
    ("mapping-spec.md", "Mapping specification: FHIR R4 to OMOP CDM 5.4"),
    ("dqd-report.md", "OHDSI Data Quality Dashboard: sample report"),
    ("fault-injection.md", "Fault injection: CH-1 to CH-5"),
    ("benchmarks.md", "Benchmarks"),
    ("data-sources.md", "Data sources"),
)
STYLE = """
body { font: 16px/1.55 system-ui, sans-serif; max-width: 58rem; margin: 2rem auto; padding: 0 1rem;
       color: #1f2328; }
a { color: #0b5cad; } h1 { font-size: 1.7rem; } h2 { margin-top: 2rem; }
table { border-collapse: collapse; margin: 1rem 0; font-size: 0.92rem; }
th, td { border: 1px solid #d0d7de; padding: 0.35rem 0.6rem; text-align: left;
         vertical-align: top; }
th { background: #f6f8fa; } code { background: #f6f8fa; padding: 0 0.25rem; border-radius: 4px; }
nav { margin-bottom: 1.5rem; font-size: 0.9rem; }
"""


def page(title: str, body: str) -> str:
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{STYLE}</style></head><body>"
        '<nav><a href="index.html">Healthcare Data Platform</a>'
        f' · <a href="{REPO}">GitHub</a></nav>'
        f"{body}</body></html>\n"
    )


def render(markdown_text: str) -> str:
    import markdown  # the workflow adds it: uv run --with markdown

    rendered: str = markdown.markdown(markdown_text, extensions=["tables", "fenced_code"])
    # Links between documents point at their pages.
    return re.sub(r'href="(?:\.\./)?(?:adr/)?([\w.-]+)\.md"', r'href="\1.html"', rendered)


def build(out: Path) -> list[str]:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    written = []
    documents = [(DOCS / name, title) for name, title in PAGES]
    documents += [
        (path, path.read_text().splitlines()[0].lstrip("# "))
        for path in sorted((DOCS / "adr").glob("ADR-*.md"))
    ]
    links = []
    for path, title in documents:
        if not path.is_file():
            continue
        name = f"{path.stem}.html"
        (out / name).write_text(page(title, render(path.read_text())))
        written.append(name)
        links.append((path.parent.name == "adr", name, title))
    if DBT_DOCS.is_file():
        shutil.copy(DBT_DOCS, out / "dbt-docs.html")
        written.append("dbt-docs.html")
    body = [
        "<h1>Healthcare Data Platform: FHIR to OMOP with governance</h1>",
        "<p>A local, synthetic-data platform: FHIR R4 sources through a patient index and",
        " de-identification to the OMOP CDM 5.4, with lineage, audit and data quality.",
        f' Source and README on <a href="{REPO}">GitHub</a>.</p>',
        "<h2>Reference</h2><ul>",
    ]
    if "dbt-docs.html" in written:
        body.append('<li><a href="dbt-docs.html">dbt docs</a>: every model, test and source</li>')
    body += [f'<li><a href="{n}">{html.escape(t)}</a></li>' for adr, n, t in links if not adr]
    body.append("</ul><h2>Decisions</h2><ul>")
    body += [f'<li><a href="{n}">{html.escape(t)}</a></li>' for adr, n, t in links if adr]
    body.append("</ul>")
    (out / "index.html").write_text(page("Healthcare Data Platform", "".join(body)))
    (out / ".nojekyll").write_text("")
    return ["index.html", *written]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    written = build(Path(args[0]) if args else Path("_site"))
    print(f"{len(written)} pages: {', '.join(written)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
