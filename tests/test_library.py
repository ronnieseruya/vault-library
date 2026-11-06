"""Run with:  python3 -m unittest discover -s tests"""
import os, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["LIBRARY_VAULT"] = str(ROOT / "examples" / "demo-vault")
os.environ.pop("LIBRARY_REMOTE", None)
sys.path.insert(0, str(ROOT))
import server  # noqa: E402


class LibraryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server.refresh(force=True)
        cls.db = server.state["db"]
        import sqlite3
        cls.db.row_factory = sqlite3.Row

    def test_shelves_follow_folders(self):
        names = [s["name"] for s in server.api_shelves(self.db)["shelves"]]
        self.assertEqual(names[0], "Front Desk")
        for n in ("Garden", "Kitchen", "Reading", "Projects", "Daily"):
            self.assertIn(n, names)

    def test_ignores_obsidian_config(self):
        paths = [b["path"] for s in server.api_shelves(self.db)["shelves"] for b in s["books"]]
        self.assertFalse(any(p.startswith(".obsidian") for p in paths))
        self.assertEqual(len(paths), 55)

    def test_prefix_search(self):
        titles = [r["title"] for r in server.api_search(self.db, "tomat", "")["results"]]
        self.assertIn("Tomatoes", titles)

    def test_phrase_and_exclude(self):
        r = server.api_search(self.db, '"cast iron"', "")["results"]
        self.assertTrue(r and all("<mark>" in (x["snippet"] + x["htitle"]) for x in r))
        r = [x["title"] for x in server.api_search(self.db, "flour -rye", "")["results"]]
        self.assertNotIn("Sourdough starter", r)

    def test_tag_filter(self):
        r = {x["title"] for x in server.api_search(self.db, "#recipe", "")["results"]}
        self.assertEqual(len(r), 11)
        self.assertIn("Sourdough starter", r)
        r = {x["title"] for x in server.api_search(self.db, "#bread", "")["results"]}
        self.assertEqual(r, {"Sourdough starter"})
        r = {x["title"] for x in server.api_search(self.db, "#garden tomat", "")["results"]}
        self.assertEqual(r, {"Tomatoes", "Watering schedule"})

    def test_hostile_queries_do_not_error(self):
        for q in ['"', "OR", "-", "NOT", "a OR", "-x", "*", "((", "#", "AND OR NOT", "café"]:
            self.assertNotIn("error", server.api_search(self.db, q, ""), q)

    def test_book_links_backlinks_and_embeds(self):
        b = server.api_book(self.db, "Garden/Tomatoes.md")
        self.assertEqual(b["resolve"]["Composting"], "Garden/Composting.md")
        back = {x["title"] for x in b["backlinks"]}
        self.assertIn("Tomato sauce", back)
        w = server.api_book(self.db, "Welcome.md")
        self.assertEqual(w["resolve"]["library-sketch.svg"], "attachments/library-sketch.svg")
        self.assertEqual(w["title"], "Welcome to the library")

    def test_path_traversal_blocked(self):
        self.assertIsNone(server.api_book(self.db, "../server.py"))
        self.assertIsNone(server.inside_vault("../../etc/passwd"))

    def test_scrub_hides_tokens(self):
        self.assertNotIn("secret", server.scrub("https://user:secret@github.com/x.git"))


class OfflineStartTest(unittest.TestCase):
    def test_serves_local_clone_when_remote_unreachable(self):
        import shutil, subprocess, tempfile
        tmp = Path(tempfile.mkdtemp())
        try:
            src = tmp / "src"
            shutil.copytree(ROOT / "examples" / "demo-vault", src)
            g = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
            subprocess.run(["git", "init", "-q"], cwd=src, check=True)
            subprocess.run(["git", "add", "-A"], cwd=src, check=True)
            subprocess.run(g + ["commit", "-qm", "init"], cwd=src, check=True)
            subprocess.run(["git", "clone", "-q", str(src), str(tmp / "clone")], check=True)
            subprocess.run(["git", "remote", "set-url", "origin", "https://invalid.invalid/x.git"], cwd=tmp / "clone", check=True)
            saved = (server.REMOTE, server.VAULT_DIR, dict(server.state))
            server.REMOTE, server.VAULT_DIR = "https://invalid.invalid/x.git", tmp / "clone"
            server.state.update(db=None, sig=None, error=None)
            server.refresh(force=True)
            self.assertIsNotNone(server.state["db"])
            self.assertEqual(server.state["books"], 55)
            self.assertIn("git fetch failed", server.state["error"])
        finally:
            server.REMOTE, server.VAULT_DIR = saved[0], saved[1]
            server.state.clear(); server.state.update(saved[2])
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
