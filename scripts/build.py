"""Build the catalogue (README.md, topics/, data/) from the public QCA API.

Usage: python3 scripts/build.py [--offline]

The paper list is read on every run. The links to the code and to the original paper are in each paper's own
record, so they are requested only for papers that data/papers.json does not have yet.
--offline renders the pages again from data/papers.json without any request.

Nothing is written when the API answer is incomplete, so a failed run leaves the last good catalogue in place.
"""
import argparse
import csv
import datetime
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = "https://qca-api.limex.pro/api/v1/papers"
SITE = "https://qca.limex.pro"
PRODUCT = "https://limex.pro/qca"
GITHUB_OWNER = "QuantCodeAutomata"
PAGE_SIZE = 100
WORKERS = 4  # the API has a small connection pool
SOURCE_HOSTS = ("arxiv.org", "ssrn.com", "doi.org")
MAX_SHRINK = 0.2  # a list this much shorter than the last one is taken for a failure
VERDICTS = {
    "FULLY REPRODUCED": "Fully reproduced",
    "PARTIALLY REPRODUCED": "Partially reproduced",
    "NOT REPRODUCED": "Not reproduced",
    "INCONCLUSIVE": "Inconclusive",
}
NO_TOPIC = "Other"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# A file name instead of a title, such as "Ssrn 4346906".
# LaTeX accents, such as P\'olya, and the combining character of each.
LATEX_ACCENT = re.compile(r"""\\(['`^"~])\{?([A-Za-z])\}?""")
ACCENTS = {"'": "\u0301", "`": "\u0300", "^": "\u0302", '"': "\u0308", "~": "\u0303"}
UNTITLED = re.compile(r"^(ssrn|arxiv)?[\s\-_:]*(id)?[\s\-_:]*[\d.]+(v\d+)?$", re.I)


def get_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "quant-finance-papers-with-code/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except OSError:
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))


def fetch_list():
    items, total = [], None
    while total is None or len(items) < total:
        page = get_json(f"{API}/marketplace?limit={PAGE_SIZE}&offset={len(items)}")
        total = page["total"]
        if not page["items"]:
            break
        items += page["items"]
    if not items or len({item["id"] for item in items}) != total:
        raise RuntimeError(f"incomplete list: {len(items)} of {total} papers")
    return items


def allowed_url(candidates, hosts):
    for candidate in candidates:
        url = urllib.parse.urlsplit(candidate if isinstance(candidate, str) else "")
        host = (url.hostname or "").lower()
        if url.scheme == "https" and any(host == h or host.endswith("." + h) for h in hosts):
            return candidate
    return None


def links_of(detail):
    """The code and original-paper links; copies of PDFs in our storage are never published."""
    metadata = detail["thread"].get("metadata") or {}
    values = detail["state"].get("values") or {}
    code = allowed_url([values.get("github_url")], ["github.com"])
    if code and not code.startswith(f"https://github.com/{GITHUB_OWNER}/"):
        code = None
    source = allowed_url([metadata.get("source_url"), metadata.get("paper_url"), values.get("paper_url")], SOURCE_HOSTS)
    return {"code": code, "source": source}


def exists(url):
    """False only when the page is gone: any other failure stops the build."""
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "quant-finance-papers-with-code/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30):
                return True
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return False
            if attempt == 2:
                raise
        except OSError:
            if attempt == 2:
                raise
        time.sleep(5 * (attempt + 1))


def fetch_links(item):
    links = links_of(get_json(f"{API}/by-slug/{urllib.parse.quote(item['slug'])}"))
    if links["code"] and not exists(links["code"]):
        links["code"] = None
    return links


def clean_title(title):
    title = LATEX_ACCENT.sub(lambda match: unicodedata.normalize("NFC", match[2] + ACCENTS[match[1]]), title)
    return " ".join(title.split())


def to_paper(item, links):
    verdict = item.get("reproduction_verdict") or {}
    return {
        "id": item["id"],
        "title": clean_title(item["title"]),
        "topics": item["tags"] or [NO_TOPIC],
        "verdict": VERDICTS.get(verdict.get("status"), "Inconclusive"),
        "confidence": (verdict.get("confidence") or "").capitalize() or None,
        "analysed": item["created_at"][:10],
        "report": f"{SITE}/file/{item['slug']}",
        **links,
    }


def collect(known):
    items = [item for item in fetch_list() if not UNTITLED.match(item["title"].strip())]
    if len(items) < len(known) * (1 - MAX_SHRINK):
        raise RuntimeError(f"the list shrank from {len(known)} to {len(items)} papers")
    new = [item for item in items if not (known.get(item["id"]) or {}).get("code")]
    with ThreadPoolExecutor(WORKERS) as pool:
        fetched = dict(zip([item["id"] for item in new], pool.map(fetch_links, new)))
    print(f"{len(items)} papers, {len(new)} requested", file=sys.stderr)
    papers = [
        to_paper(item, fetched.get(item["id"]) or {key: known[item["id"]][key] for key in ("code", "source")})
        for item in items
    ]
    # The list promises code for every paper; one whose repository is gone comes back once it has one.
    for paper in papers:
        if not paper["code"]:
            print(f"left out, no code: {paper['title']}", file=sys.stderr)
    return [paper for paper in papers if paper["code"]]


def cell(text):
    return re.sub(r"([\\|\[\]<>*_`$])", r"\\\1", text)


def one_line(text):
    """GitHub breaks narrow cells at spaces and hyphens; the title column is the one that should wrap."""
    return text.replace(" ", "&nbsp;")


def day(iso):
    date = datetime.date.fromisoformat(iso)
    return f"{date.day} {MONTHS[date.month - 1]} {date.year}"


def table(papers):
    rows = ["| Paper | Verdict | Code | Report | Analysed |", "| --- | --- | --- | --- | --- |"]
    for paper in papers:
        title = cell(paper["title"])
        title = f"[{title}]({paper['source']})" if paper["source"] else title
        verdict, analysed = one_line(paper["verdict"]), one_line(day(paper["analysed"]))
        rows.append(f"| {title} | {verdict} | [code]({paper['code']}) | [report]({paper['report']}) | {analysed} |")
    return "\n".join(rows)


def topic_file(topic):
    return re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-") + ".md"


def count(papers, verdict):
    return sum(paper["verdict"] == verdict for paper in papers)


def by_topic(papers):
    topics = {}
    for paper in papers:
        for topic in paper["topics"]:
            topics.setdefault(topic, []).append(paper)
    return dict(sorted(topics.items(), key=lambda pair: (pair[0] == NO_TOPIC, -len(pair[1]), pair[0])))


def render_readme(papers, updated):
    full = [paper for paper in papers if paper["verdict"] == "Fully reproduced"]
    topics = "\n".join(
        f"| [{topic}](topics/{topic_file(topic)}) | {len(group)} | "
        + " | ".join(str(count(group, verdict)) for verdict in VERDICTS.values()) + " |"
        for topic, group in by_topic(papers).items()
    )
    template = (ROOT / "scripts" / "README.template.md").read_text(encoding="utf-8")
    values = {
        "TOTAL": len(papers), "UPDATED": updated, "TOPICS": topics, "FULL_TABLE": table(full), "SITE": SITE,
        "PRODUCT": PRODUCT, "FULL": len(full), "PARTIAL": count(papers, "Partially reproduced"),
        "NOT": count(papers, "Not reproduced"), "INCONCLUSIVE": count(papers, "Inconclusive"),
    }
    return re.sub(r"\{\{(\w+)\}\}", lambda match: str(values[match[1]]), template)


def render_topic(topic, papers, updated):
    heading = "Other quantitative finance papers" if topic == NO_TOPIC else f"{topic} papers"
    return (
        f"# {heading} with Python code\n\n"
        f"{len(papers)} research papers replicated in Python by [QuantCode Automata]({PRODUCT}), newest analysis "
        f"first: {count(papers, 'Fully reproduced')} fully reproduced, {count(papers, 'Partially reproduced')} "
        f"partially reproduced, {count(papers, 'Not reproduced')} not reproduced. Updated {updated}.\n\n"
        f"[All topics and how to read the verdicts](../README.md)\n\n{table(papers)}\n"
    )


def write_all(papers, updated):
    pages = {ROOT / "README.md": render_readme(papers, updated)}
    for topic, group in by_topic(papers).items():
        pages[ROOT / "topics" / topic_file(topic)] = render_topic(topic, group, updated)
    (ROOT / "topics").mkdir(exist_ok=True)
    (ROOT / "data").mkdir(exist_ok=True)
    for old in (ROOT / "topics").glob("*.md"):
        if old not in pages:
            old.unlink()
    for path, text in pages.items():
        path.write_text(text, encoding="utf-8")
    data = {"updated": updated, "papers": papers}
    (ROOT / "data" / "papers.json").write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    with (ROOT / "data" / "papers.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(papers[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows({**paper, "topics": "; ".join(paper["topics"])} for paper in papers)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--offline", action="store_true", help="render from data/papers.json without requests")
    args = parser.parse_args()
    path = ROOT / "data" / "papers.json"
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"updated": None, "papers": []}
    if args.offline:
        papers, updated = saved["papers"], saved["updated"]
    else:
        papers = collect({paper["id"]: paper for paper in saved["papers"]})
        changed = papers != saved["papers"]
        updated = datetime.date.today().isoformat() if changed else saved["updated"]
    write_all(papers, updated)


if __name__ == "__main__":
    main()
