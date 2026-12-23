import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build  # noqa: E402


def item(n, **extra):
    return {"id": str(n), "slug": f"{n}--x", "title": f"Paper {n}", "tags": ["Risk Management"],
            "created_at": "2026-12-21T06:00:00Z",
            "reproduction_verdict": {"status": "FULLY REPRODUCED", "confidence": "HIGH"}, **extra}


class BuildTest(unittest.TestCase):
    def test_storage_copies_and_foreign_repositories_are_not_published(self):
        links = build.links_of({
            "thread": {"metadata": {"source_url": "https://x.blob.core.windows.net/a.pdf"}},
            "state": {"values": {"github_url": "https://github.com/someone/repo"}}})
        self.assertEqual(links, {"code": None, "source": None})

    def test_lookalike_hosts_are_rejected(self):
        self.assertIsNone(build.allowed_url(["https://notarxiv.org/abs/1", "http://arxiv.org/abs/1"], ["arxiv.org"]))
        self.assertEqual(build.allowed_url(["https://www.arxiv.org/abs/1"], ["arxiv.org"]), "https://www.arxiv.org/abs/1")

    def test_incomplete_list_is_an_error(self):
        pages = [{"total": 3, "items": [item(1), item(2)]}, {"total": 3, "items": []}]
        with mock.patch.object(build, "get_json", side_effect=pages), self.assertRaises(RuntimeError):
            build.fetch_list()

    def test_shrunk_list_is_an_error(self):
        known = {str(n): {"code": "c", "source": None} for n in range(10)}
        with mock.patch.object(build, "fetch_list", return_value=[item(1)]), self.assertRaises(RuntimeError):
            build.collect(known)

    def test_only_new_papers_are_requested_and_untitled_are_left_out(self):
        known = {"1": {"code": "c1", "source": "s1"}}
        items = [item(1), item(2), item(3, title="Ssrn 4346906")]
        with mock.patch.object(build, "fetch_list", return_value=items), \
                mock.patch.object(build, "fetch_links", return_value={"code": "c2", "source": None}) as fetch:
            papers = build.collect(known)
        self.assertEqual([paper["code"] for paper in papers], ["c1", "c2"])
        fetch.assert_called_once()

    def test_paper_whose_repository_is_gone_is_left_out(self):
        detail = {"thread": {}, "state": {"values": {"github_url": "https://github.com/QuantCodeAutomata/x"}}}
        with mock.patch.object(build, "fetch_list", return_value=[item(1)]), \
                mock.patch.object(build, "get_json", return_value=detail), \
                mock.patch.object(build, "exists", return_value=False):
            self.assertEqual(build.collect({}), [])

    def test_latex_accents_become_letters(self):
        self.assertEqual(build.clean_title(r"P\'olya  and It\^{o}"), "Pólya and Itô")

    def test_verdict_and_date_stay_on_one_line(self):
        row = build.table([build.to_paper(item(1), {"code": "c", "source": None})]).splitlines()[-1]
        self.assertIn("| Fully&nbsp;reproduced |", row)
        self.assertTrue(row.endswith("| 21&nbsp;Dec&nbsp;2026 |"))

    def test_title_cannot_break_the_table(self):
        paper = build.to_paper(item(1, title="A | [B](x) $\\alpha$"), {"code": "c", "source": None})
        self.assertIn(r"| A \| \[B\](x) \$\\alpha\$ |", build.table([paper]))


if __name__ == "__main__":
    unittest.main()
