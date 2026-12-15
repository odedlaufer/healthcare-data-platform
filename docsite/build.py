"""Build the documentation site for GitHub Pages (PRD 8.4, docs.yml).

The site is the dbt docs (generated with --static into one page), and the project's documents
as pages: the mapping specification, the DQD sample report, the fault-injection results, the
benchmarks, the data sources and every ADR, under one index. The index opens with the data's
path through the zones, with the de-identification boundary drawn where it is, and the
evidence that the platform does what it says, read from the committed reports.

Markdown is rendered with the ``markdown`` package, which the workflow adds for this step only
(uv run --with markdown).

Usage (docs.yml, after dbt docs generate --static):
    uv run --with markdown python -m docsite.build _site
"""

import html
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from docsite.showcase import CHECKS, FIGURES, PARTS, SHOTS, STACK, ZONE_LABEL

DOCS = Path("docs")
DBT_DOCS = Path("dbt/target/static_index.html")
REPO = "https://github.com/odedlaufer/healthcare-data-platform"
FONTS = (
    "https://fonts.googleapis.com/css2?family=Fira+Sans:wght@400;500;600"
    "&family=Lora:wght@600&display=swap"
)


@dataclass(frozen=True, slots=True)
class Document:
    path: Path
    title: str
    summary: str


REFERENCE = (
    Document(
        DOCS / "mapping-spec.md",
        "Mapping specification",
        "How each FHIR resource becomes raw, de-identified and OMOP rows, and the rules for "
        "people, visits, codes, units and dates.",
    ),
    Document(
        DOCS / "dqd-report.md",
        "Data quality report",
        "The last OHDSI Data Quality Dashboard run on the CDM, by category and table, with "
        "the checks that failed.",
    ),
    Document(
        DOCS / "requirements.md",
        "Requirements",
        "Every requirement of the product brief, where it is built and tested, and the few "
        "deferred, with what stands in for them.",
    ),
    Document(
        DOCS / "runbook.md",
        "Runbook",
        "Rotating keys and passwords, re-identifying on legal request, rebuilding the CDM, "
        "replaying the ADT feed, and what to do when a gate fails.",
    ),
    Document(
        DOCS / "fault-injection.md",
        "Fault injection",
        "Five faults injected into the running platform, and what it did with each.",
    ),
    Document(
        DOCS / "benchmarks.md",
        "Benchmarks",
        "How long the source build and the rebuild from FHIR to OMOP take, at laptop scale.",
    ),
    Document(
        DOCS / "data-sources.md",
        "Data sources",
        "Every dataset and model used, its licence and how to cite it. All synthetic or open.",
    ),
)

STYLE = """
:root {
  --ink: #14213d; --text: #2b3443; --muted: #5e6878; --rule: #dce1e8; --surface: #f5f7fa;
  --identified: #a23b3b; --identified-tint: #f7ecec; --deid: #1f7a6b; --deid-tint: #e8f3f1;
  --serif: "Lora", Georgia, serif; --sans: "Fira Sans", system-ui, sans-serif;
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body { margin: 0; font: 17px/1.6 var(--sans); color: var(--text); background: #fff; }
a { color: var(--ink); text-decoration-color: #9aa6b8; text-underline-offset: 3px; }
a:hover { text-decoration-color: var(--ink); }
a:focus-visible { outline: 3px solid var(--deid); outline-offset: 2px; border-radius: 2px; }
h1, h2, h3 { font-family: var(--serif); font-weight: 600; color: var(--ink); line-height: 1.2; }
h1 { font-size: 2.6rem; margin: 0 0 1rem; letter-spacing: -0.01em; }
h2 { font-size: 1.6rem; margin: 3rem 0 1rem; }
h3 { font-size: 1.2rem; margin: 2rem 0 0.5rem; }
p, li { max-width: 70ch; }
code { font-size: 0.88em; background: var(--surface); padding: 0.1em 0.3em; border-radius: 3px; }
table { border-collapse: collapse; margin: 1.25rem 0; font-size: 0.92rem; width: 100%; }
th, td { border-bottom: 1px solid var(--rule); padding: 0.5rem 0.75rem 0.5rem 0;
         text-align: left; vertical-align: top; }
th { font-weight: 600; color: var(--ink); border-bottom: 2px solid var(--ink); }
.bar { border-bottom: 1px solid var(--rule); }
.bar div { max-width: 72rem; margin: 0 auto; padding: 0.9rem 1.5rem; display: flex;
           flex-wrap: wrap; gap: 0.4rem 1.5rem; align-items: baseline; }
.bar a { white-space: nowrap; }
.bar .name { font-family: var(--serif); font-weight: 600; font-size: 1.05rem;
             text-decoration: none; margin-right: auto; }
main { max-width: 72rem; margin: 0 auto; padding: 3rem 1.5rem 5rem; }
.lede { font-size: 1.2rem; color: var(--muted); max-width: 60ch; margin: 0; }
figure { margin: 2.5rem 0 0; overflow-x: auto; }
figure svg { display: block; min-width: 760px; width: 100%; height: auto; }
figcaption { color: var(--muted); font-size: 0.9rem; margin-top: 0.75rem; max-width: 70ch; }
.pass { color: var(--deid); font-weight: 600; }
.fail { color: var(--identified); font-weight: 600; }
dl.docs { display: grid; grid-template-columns: minmax(12rem, 16rem) 1fr; gap: 0.9rem 2rem;
          margin: 1rem 0; }
dl.docs dt { font-weight: 600; } dl.docs dd { margin: 0; color: var(--muted); }
table.adrs td:first-child { white-space: nowrap; color: var(--muted); width: 6rem; }
.hero { padding: 1rem 0 0; } .nowrap { white-space: nowrap; }
.hero h1 { font-size: 3.2rem; max-width: 24ch; }
.hero .lede { font-size: 1.25rem; max-width: 62ch; }
.actions { display: flex; gap: 0.75rem; flex-wrap: wrap; margin: 1.75rem 0 0; }
.actions a { padding: 0.6rem 1.1rem; border-radius: 4px; font-weight: 600;
             text-decoration: none; border: 1.5px solid var(--ink); }
.actions a.primary { background: var(--ink); color: #fff; }
.figures { display: grid; grid-template-columns: repeat(4, 1fr); gap: 0 2rem;
           border-top: 2px solid var(--ink); margin: 3.5rem 0 0; padding: 1.25rem 0 0; }
.figures div { margin: 0; }
.figures strong { display: block; font-family: var(--serif); font-size: 2rem; color: var(--ink);
                  font-weight: 600; line-height: 1.1; }
.figures span { display: block; color: var(--muted); font-size: 0.92rem; margin-top: 0.4rem; }
.shots { display: grid; grid-template-columns: 1fr 1fr; gap: 2.5rem 2rem; margin-top: 1.5rem; }
.shots figure { margin: 0; overflow: visible; }
.shots figure:first-child { grid-column: 1 / -1; }
.shots img { display: block; width: 100%; height: auto; border-radius: 6px;
             border: 1px solid var(--rule); background: #1b2531; }
.shots h3 { margin: 0.9rem 0 0.25rem; font-family: var(--sans); font-size: 1.02rem; }
.shots p { margin: 0; color: var(--muted); font-size: 0.95rem; }
.parts { display: grid; grid-template-columns: 1fr 1fr; gap: 2.25rem 3rem; margin-top: 1.5rem; }
.parts section { border-left: 4px solid var(--ink); padding-left: 1.1rem; }
.parts section.identified { border-color: var(--identified); }
.parts section.deidentified { border-color: var(--deid); }
.parts section.boundary { border-left-style: dashed; }
.parts .zone { font-size: 0.85rem; color: var(--muted); margin: 0; }
.parts section.identified .zone { color: var(--identified); }
.parts section.deidentified .zone { color: var(--deid); }
.parts h3 { margin: 0.15rem 0 0.4rem; font-size: 1.3rem; }
.parts p { margin: 0 0 0.6rem; }
.parts .with { font-size: 0.9rem; color: var(--muted); }
.checks { padding-left: 1.1rem; } .checks li { margin: 0.6rem 0; }
dl.stack { display: grid; grid-template-columns: 13rem 1fr; gap: 0.5rem 2rem; }
dl.stack dt { font-weight: 600; color: var(--ink); } dl.stack dd { margin: 0; }
.intro { color: var(--muted); max-width: 66ch; margin-top: -0.25rem; }
.page { display: grid; grid-template-columns: 15rem minmax(0, 1fr); gap: 3rem; }
.page nav { font-size: 0.9rem; position: sticky; top: 1.5rem; align-self: start; }
.page nav ul { list-style: none; padding: 0; margin: 0 0 1.5rem; }
.page nav li { margin: 0.3rem 0; }
.page nav [aria-current] { font-weight: 600; text-decoration: none; }
.page nav h3 { font-family: var(--sans); font-size: 0.85rem; color: var(--muted);
               margin: 0 0 0.4rem; }
article { min-width: 0; }
article h1 { font-size: 2.1rem; }
@media (max-width: 900px) {
  .page { grid-template-columns: 1fr; }
  .page nav { position: static; border-bottom: 1px solid var(--rule); padding-bottom: 1rem; }
  dl.docs { grid-template-columns: 1fr; gap: 0.2rem; } dl.docs dd { margin-bottom: 0.8rem; }
  h1, .hero h1 { font-size: 2.1rem; }
  .bar .name { flex-basis: 100%; }
  .figures, .shots, .parts { grid-template-columns: 1fr; }
  .figures div { margin-bottom: 1.25rem; }
  dl.stack { grid-template-columns: 1fr; gap: 0.1rem; } dl.stack dd { margin-bottom: 0.7rem; }
  figure::after { content: "Scroll sideways to follow the path."; display: block;
                  color: var(--muted); font-size: 0.85rem; margin-top: 0.5rem; }
}
@media (prefers-reduced-motion: reduce) { .record { display: none; } }
"""

# The data's path (docsite/path.svg). Left of the dashed line the zones hold identifiers and
# only the steward reads them; right of it everything is pseudonymous, dates shifted, places
# generalised.
DIAGRAM = Path(__file__).with_name("path.svg")
IMAGES = Path(__file__).with_name("images")


def _shell(title: str, body: str) -> str:
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)}</title>"
        '<link rel="preconnect" href="https://fonts.googleapis.com">'
        '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
        f'<link rel="stylesheet" href="{FONTS}"><style>{STYLE}</style></head><body>'
        '<header class="bar"><div><a class="name" href="index.html">Healthcare Data Platform</a>'
        f'<a href="dbt-docs.html">dbt docs</a><a href="{REPO}">Source on GitHub</a></div></header>'
        f"{body}</body></html>\n"
    )


def render(markdown_text: str) -> str:
    import markdown  # the workflow adds it: uv run --with markdown

    rendered: str = markdown.markdown(markdown_text, extensions=["tables", "fenced_code"])
    # Links between documents point at their pages.
    return re.sub(r'href="(?:\.\./)?(?:adr/)?([\w.-]+)\.md"', r'href="\1.html"', rendered)


def _title(path: Path) -> str:
    return path.read_text().splitlines()[0].lstrip("# ").strip()


def _adr_parts(title: str) -> tuple[str, str]:
    ident, _, rest = title.partition(":")
    return ident.strip(), rest.strip()


def evidence(docs: Path = DOCS) -> list[tuple[str, str, str, bool]]:
    """What the committed reports show: (check, result, page, passed)."""
    rows: list[tuple[str, str, str, bool]] = []
    faults = docs / "fault-injection.md"
    if faults.is_file():
        results = re.findall(r"^\| CH-\d \|.*\| (PASS|FAIL|not run) \|", faults.read_text(), re.M)
        passed = results.count("PASS")
        rows.append(
            (
                "Faults injected into the running platform",
                f"{passed} of {len(results)} handled as expected",
                "fault-injection.html",
                bool(results) and passed == len(results),
            )
        )
    report = docs / "dqd-report.md"
    if report.is_file():
        text = report.read_text()
        rate = re.search(r"Pass rate: \*\*([\d.]+%)\*\*; DQ-12 (passed|failed)", text)
        if rate:
            rows.append(
                (
                    "OHDSI data quality checks on the CDM",
                    f"{rate[1]} passed; the gate needs 95%",
                    "dqd-report.html",
                    rate[2] == "passed",
                )
            )
    rows.append(
        (
            "200 synthetic patients, FHIR to OMOP, on every change",
            "accounting balances, nothing identifying leaks",
            f"{REPO}/actions/workflows/pipeline.yml",
            True,
        )
    )
    return rows


def index(documents: list[tuple[Document, str]], adrs: list[tuple[str, str]], dbt: bool) -> str:
    rows = "".join(
        f"<tr><td>{html.escape(check)}</td>"
        f'<td class="{"pass" if ok else "fail"}">{html.escape(result)}</td>'
        f'<td><a href="{href}">Details</a></td></tr>'
        for check, result, href, ok in evidence()
    )
    docs = "".join(
        f'<dt><a href="{name}">{html.escape(doc.title)}</a></dt><dd>{html.escape(doc.summary)}</dd>'
        for doc, name in documents
    )
    if dbt:
        docs = (
            '<dt><a href="dbt-docs.html">dbt docs</a></dt>'
            "<dd>Every model, column, test and source of the CDM and the marts.</dd>" + docs
        )
    decisions = "".join(
        f'<tr><td>{html.escape(_adr_parts(title)[0])}</td><td><a href="{name}">'
        f"{html.escape(_adr_parts(title)[1])}</a></td></tr>"
        for name, title in adrs
    )
    figures = "".join(
        f"<div><strong>{html.escape(n)}</strong><span>{html.escape(t)}</span></div>"
        for n, t in FIGURES
    )
    shots = "".join(
        f'<figure><img src="images/{shot.image}" alt="{html.escape(shot.alt)}" loading="lazy">'
        f"<h3>{html.escape(shot.title)}</h3><p>{html.escape(shot.caption)}</p></figure>"
        for shot in SHOTS
    )
    parts = "".join(
        f'<section class="{part.zone}"><p class="zone">{ZONE_LABEL[part.zone]}</p>'
        f"<h3>{html.escape(part.title)}</h3><p>{html.escape(part.text)}</p>"
        f'<p class="with">Built with {html.escape(part.built_with)}</p></section>'
        for part in PARTS
    )
    checks = "".join(
        f'<li>{html.escape(text)} <a href="{href}">See it</a></li>' for text, href in CHECKS
    )
    stack = "".join(f"<dt>{html.escape(k)}</dt><dd>{html.escape(v)}</dd>" for k, v in STACK)
    body = (
        '<main><div class="hero"><h1>Hospital records in, '
        '<span class="nowrap">research-ready</span> data out</h1>'
        '<p class="lede">A data platform that takes patient records from hospital systems to '
        "the OMOP Common Data Model used in health research: it matches each patient across "
        "sources, removes what identifies them, and proves every step with audit, lineage "
        "and data-quality checks. Built end to end on synthetic data; it runs on a laptop.</p>"
        f'<p class="actions"><a class="primary" href="{REPO}">Read the code</a>'
        '<a href="#how-it-works">See how it works</a></p></div>'
        f"<figure>{DIAGRAM.read_text()}<figcaption>Identifiers stay left of the line. "
        "De-identification replaces them with keyed pseudonyms, moves each person's dates "
        "by a fixed number of days and keeps only state and 3-digit ZIP.</figcaption></figure>"
        f'<div class="figures">{figures}</div>'
        '<h2>See it running</h2><p class="intro">Screenshots from the platform on a laptop, '
        f'with synthetic data.</p><div class="shots">{shots}</div>'
        '<h2 id="how-it-works">How it works</h2><p class="intro">Six parts, in the order a '
        "record meets them, coloured by the zone they work in.</p>"
        f'<div class="parts">{parts}</div>'
        '<h2>How it is checked</h2><ul class="checks">'
        f"{checks}</ul>"
        "<table><thead><tr><th>Check</th><th>Result</th><th></th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
        f'<h2>Built with</h2><dl class="stack">{stack}</dl>'
        f'<h2>Reference</h2><dl class="docs">{docs}</dl>'
        '<h2 id="decisions">Decisions</h2><table class="adrs"><thead><tr><th>Record</th>'
        f"<th>Decision</th></tr></thead><tbody>{decisions}</tbody></table></main>"
    )
    return _shell("Healthcare Data Platform: FHIR to OMOP with governance", body)


def page(
    title: str,
    content: str,
    current: str,
    documents: list[tuple[Document, str]],
    adrs: list[tuple[str, str]],
) -> str:
    def item(name: str, label: str) -> str:
        mark = ' aria-current="page"' if name == current else ""
        return f'<li><a href="{name}"{mark}>{html.escape(label)}</a></li>'

    nav = (
        "<nav><h3>Reference</h3><ul>"
        + "".join(item(name, doc.title) for doc, name in documents)
        + "</ul><h3>Decisions</h3><ul>"
        + "".join(item(name, _adr_parts(t)[0]) for name, t in adrs)
        + "</ul></nav>"
    )
    return _shell(title, f'<main class="page">{nav}<article>{content}</article></main>')


def build(out: Path) -> list[str]:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    documents = [(doc, f"{doc.path.stem}.html") for doc in REFERENCE if doc.path.is_file()]
    adr_paths = sorted((DOCS / "adr").glob("ADR-*.md"))
    adrs = [(f"{path.stem}.html", _title(path)) for path in adr_paths]
    written = []
    for doc, name in documents:
        content = render(doc.path.read_text())
        (out / name).write_text(page(doc.title, content, name, documents, adrs))
        written.append(name)
    for path, (name, title) in zip(adr_paths, adrs, strict=True):
        (out / name).write_text(page(title, render(path.read_text()), name, documents, adrs))
        written.append(name)
    dbt = DBT_DOCS.is_file()
    if dbt:
        shutil.copy(DBT_DOCS, out / "dbt-docs.html")
        written.append("dbt-docs.html")
    (out / "index.html").write_text(index(documents, adrs, dbt))
    shutil.copytree(IMAGES, out / "images")
    (out / ".nojekyll").write_text("")
    return ["index.html", *written]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    written = build(Path(args[0]) if args else Path("_site"))
    print(f"{len(written)} pages: {', '.join(written)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
