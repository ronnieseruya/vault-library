#!/usr/bin/env python3
"""Vault Library: browse and search an Obsidian vault like a library.

Every Markdown note is a "book", folders (or your own rules) become "shelves", and
the card catalog is SQLite FTS5 full-text search. Pure Python standard library.

Connect a vault in one of two ways:
  * a folder:      LIBRARY_VAULT=/path/to/vault          (watched for changes)
  * a git remote:  LIBRARY_REMOTE=https://github.com/you/vault.git  (pulled on a timer;
                   works with the Obsidian Git plugin)

See README.md for every setting.
"""
import base64, hashlib, hmac, json, mimetypes, os, re, sqlite3, subprocess, sys, threading, time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

__version__ = "1.1.0"

HERE = Path(__file__).resolve().parent
PUBLIC = HERE / "public"
env = os.environ.get
VAULT_DIR = Path(env("LIBRARY_VAULT", "/vault")).expanduser()
REMOTE = env("LIBRARY_REMOTE", "")
BRANCH = env("LIBRARY_BRANCH", "")
HOST = env("LIBRARY_HOST", "127.0.0.1")
PORT = int(env("LIBRARY_PORT", "8793"))
SYNC_SECONDS = int(env("LIBRARY_SYNC_SECONDS", "300" if REMOTE else "30"))
TITLE = env("LIBRARY_TITLE", "Vault Library")
SUBTITLE = env("LIBRARY_SUBTITLE", "Every note in the vault, shelved by subject")
PASSWORD = env("LIBRARY_PASSWORD", "")
TOKENS = [t.strip() for t in env("LIBRARY_READ_TOKENS", "").split(",") if t.strip()]
ALLOWED = {u.strip().lower() for u in env("LIBRARY_ALLOWED_USERS", "").split(",") if u.strip()}
TOPICS_FILE = env("LIBRARY_TOPICS", "")
SPLIT_AT = int(env("LIBRARY_SPLIT_FOLDERS_OVER", "40"))
OBSIDIAN_VAULT = env("LIBRARY_OBSIDIAN_VAULT", "")
TITLE_INDEX = env("LIBRARY_TITLE_INDEX", "")
IGNORE = {x.strip() for x in env("LIBRARY_IGNORE", ".git,.obsidian,.trash,node_modules").split(",") if x.strip()}
ATTACH_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif", ".bmp", ".pdf", ".mp3", ".m4a", ".wav", ".mp4", ".webm"}
STATIC = {"": ("index.html", "text/html; charset=utf-8"), "marked.min.js": ("marked.min.js", "text/javascript"),
          "purify.min.js": ("purify.min.js", "text/javascript"), "icon.svg": ("icon.svg", "image/svg+xml"),
          "manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json")}
PALETTE = ["#7a2e2e", "#5b4a8a", "#3f5f8a", "#2f6b5a", "#8a3b5c", "#b4452f", "#2d6e8e", "#3d6b3a",
           "#a0702a", "#55606e", "#6a4f8f", "#8c5a3c", "#7c6a2c", "#4d6a7a", "#9a6b1f", "#6b6355"]

lock = threading.Lock()
state = {"db": None, "sig": None, "head": None, "indexed_at": None, "books": 0, "error": None,
         "shelves": [], "attachments": {}}


def load_topics():
    if not TOPICS_FILE:
        return []
    shelves = json.loads(Path(TOPICS_FILE).read_text())["shelves"]
    for i, s in enumerate(shelves):
        s.setdefault("color", PALETTE[i % len(PALETTE)])
        s["_re"] = [re.compile(p) for p in s.get("match", [])]
    return shelves


TOPICS = load_topics()


def scrub(s):
    """Hide credentials embedded in git URLs before showing an error."""
    return re.sub(r"(://)[^/@\s]+@", r"\1***@", s)


# ---------------------------------------------------------------- vault source
def git(*args, cwd=None, timeout=180):
    p = subprocess.run(["git", "-c", "safe.directory=*", *args], cwd=cwd or VAULT_DIR, capture_output=True,
                       text=True, timeout=timeout, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if p.returncode:
        raise RuntimeError(scrub(f"git {args[0]} failed: {(p.stderr or p.stdout).strip()[:300]}"))
    return p.stdout


def walk():
    """Yield (relative posix path, Path) for every file we care about."""
    for root, dirs, files in os.walk(VAULT_DIR):
        dirs[:] = [d for d in dirs if d not in IGNORE and not d.startswith(".")]
        for f in files:
            p = Path(root, f)
            if p.suffix.lower() == ".md" or p.suffix.lower() in ATTACH_EXT:
                yield p.relative_to(VAULT_DIR).as_posix(), p


def signature():
    if REMOTE:
        if not (VAULT_DIR / ".git").exists():
            VAULT_DIR.parent.mkdir(parents=True, exist_ok=True)
            args = ["clone", "--quiet"] + (["--branch", BRANCH] if BRANCH else []) + [REMOTE, str(VAULT_DIR)]
            git(*args, cwd=VAULT_DIR.parent)
        else:
            git("fetch", "--quiet", "origin")
            git("reset", "--quiet", "--hard", "@{u}")
        state["head"] = git("rev-parse", "HEAD").strip()
        return state["head"]
    if not VAULT_DIR.is_dir():
        raise RuntimeError(f"vault folder not found: {VAULT_DIR}")
    h = hashlib.sha1()
    for rel, p in sorted(walk()):
        st = p.stat()
        h.update(f"{rel}\0{st.st_mtime_ns}\0{st.st_size}\n".encode())
    return h.hexdigest()


def git_times():
    out = {}
    if not (VAULT_DIR / ".git").exists():
        return out
    try:
        log = git("log", "--format=@%ct", "--name-only", "--no-renames", timeout=120)
    except Exception:
        return out
    t = 0
    for line in log.splitlines():
        if line.startswith("@"):
            t = int(line[1:])
        elif line and line not in out:
            out[line] = t
    return out


# ---------------------------------------------------------------- parsing
FM_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)
WIKI_RE = re.compile(r"!?\[\[([^\]|#^]+)(?:[#^][^\]|]*)?(?:\|[^\]]*)?\]\]")
MDLINK_RE = re.compile(r"\]\(([^)\s]+?\.md)(?:#[^)]*)?\)")
INDEX_RE = re.compile(r"^\s*[-*] \[([^\]]+)\]\(([^)]+\.md)\)\s*[—–-]?\s*(.*)$", re.M)
CODE_RE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
TAG_RE = re.compile(r"(?<![\w/&#)\]])#([A-Za-z_][\w/-]*)")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def frontmatter(text):
    m = FM_RE.match(text)
    if not m:
        return {}, text
    meta, key = {}, None
    for line in m.group(1).splitlines():
        kv = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if kv:
            key, val = kv.group(1).lower(), kv.group(2).strip()
            if val.startswith("[") and val.endswith("]"):
                meta[key] = [v.strip().strip("\"'") for v in val[1:-1].split(",") if v.strip()]
            elif val:
                meta[key] = val.strip("\"'")
            continue
        item = re.match(r"^\s+-\s+(.*)$", line)
        if item and key:
            cur = meta.get(key)
            meta[key] = (cur if isinstance(cur, list) else []) + [item.group(1).strip().strip("\"'")]
    return meta, text[m.end():]


def as_list(v):
    if not v:
        return []
    if isinstance(v, list):
        return v
    return [x for x in re.split(r"[,\s]+", v) if x]


def humanize(stem):
    if DATE_RE.fullmatch(stem):
        return stem
    s = re.sub(r"[-_]+", " ", stem).strip()
    return s[:1].upper() + s[1:]


def auto_shelves(paths):
    """Shelf per top-level folder; big folders split into their subfolders."""
    top = {}
    for rel in paths:
        parts = rel.split("/")
        top.setdefault(parts[0] if len(parts) > 1 else "", []).append(parts)
    out = {}
    for t, items in top.items():
        if not t:
            for parts in items:
                out["/".join(parts)] = "Front Desk"
            continue
        split = len(items) > SPLIT_AT
        subs = {}
        for parts in items:
            sub = parts[1] if split and len(parts) > 2 else ""
            subs.setdefault(sub, []).append(parts)
        for sub, group in subs.items():
            name = f"{t} › {sub}" if sub and len(group) >= 3 else t
            for parts in group:
                out["/".join(parts)] = name
    return out


def shelf_rules(rel):
    low = rel.lower()
    for s in TOPICS:
        if any(r.search(low) for r in s["_re"]):
            return s["name"]
    return None


def build_index():
    files = dict(walk())
    md = sorted(r for r in files if r.lower().endswith(".md"))
    attachments = {}
    for rel in files:
        if not rel.lower().endswith(".md"):
            attachments.setdefault(rel.rsplit("/", 1)[-1].lower(), rel)
    times = git_times()
    auto = auto_shelves(md)
    titles = {}
    if TITLE_INDEX and (VAULT_DIR / TITLE_INDEX).exists():
        base = TITLE_INDEX.rsplit("/", 1)[0] + "/" if "/" in TITLE_INDEX else ""
        for t, f, hook in INDEX_RE.findall((VAULT_DIR / TITLE_INDEX).read_text(errors="replace")):
            titles[base + f] = (t.strip(), hook.strip())

    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.executescript("""
      CREATE TABLE books(id INTEGER PRIMARY KEY, path TEXT UNIQUE, stem TEXT, title TEXT, shelf TEXT, folder TEXT,
                         description TEXT, tags TEXT, updated TEXT, mtime INTEGER, words INTEGER, links TEXT);
      CREATE VIRTUAL TABLE fts USING fts5(title, description, body, path, tags, tokenize='porter unicode61');
    """)
    rows = []
    for rel in md:
        p = files[rel]
        raw = p.read_text(errors="replace")
        meta, body = frontmatter(raw)
        h1 = re.search(r"^#\s+(.+)$", body, re.M)
        t, hook = titles.get(rel, (None, None))
        title = meta.get("title") if isinstance(meta.get("title"), str) else None
        title = title or t or (h1.group(1).strip() if h1 else None) or humanize(p.stem)
        desc = meta.get("description") or meta.get("summary") or hook or ""
        if isinstance(desc, list):
            desc = " ".join(desc)
        if not desc:
            heads = [re.sub(r"^\d{1,2}:\d{2}\s*[—-]\s*", "", x).strip() for x in re.findall(r"^##\s+(.+)$", body, re.M)]
            desc = " · ".join(heads)[:260]
        if not desc:
            para = next((l.strip() for l in body.splitlines() if l.strip() and not l.lstrip().startswith(("#", "|", "```", ">", "!["))), "")
            desc = re.sub(r"[*_`\[\]]|^[-*+]\s+", "", para)[:220]
        plain = CODE_RE.sub(" ", body)
        tags = {x.lstrip("#").lower() for x in as_list(meta.get("tags")) + as_list(meta.get("tag"))}
        tags |= {x.lower() for x in TAG_RE.findall(plain)}
        links = sorted({l.strip().split("/")[-1].removesuffix(".md") for l in WIKI_RE.findall(body)} |
                       {l.split("/")[-1].removesuffix(".md") for l in MDLINK_RE.findall(body)})
        mtime = times.get(rel) or int(p.stat().st_mtime)
        upd = meta.get("updated") or meta.get("modified") or ""
        shelf = shelf_rules(rel) or auto[rel]
        rows.append((rel, p.stem, title, shelf, rel.rsplit("/", 1)[0] if "/" in rel else "", desc,
                     " ".join(sorted(tags)), upd if isinstance(upd, str) else "", mtime,
                     len(re.findall(r"\w+", body)), json.dumps(links), body))
    rows.sort(key=lambda r: (r[3], r[2].lower()))
    for r in rows:
        cur = db.execute("INSERT INTO books(path,stem,title,shelf,folder,description,tags,updated,mtime,words,links) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?,?)", r[:11])
        db.execute("INSERT INTO fts(rowid,title,description,body,path,tags) VALUES(?,?,?,?,?,?)",
                   (cur.lastrowid, r[2], r[5], r[11], r[0], r[6]))
    db.commit()
    # shelf order: topics.json order, then auto shelves alphabetically (Front Desk first)
    present = {r[3] for r in rows}
    order = [s["name"] for s in TOPICS if s["name"] in present]
    order += sorted(present - set(order), key=lambda n: (n != "Front Desk", n.lower()))
    colors = {s["name"]: s["color"] for s in TOPICS}
    spare = [c for c in PALETTE if c not in colors.values()] or PALETTE
    shelves, i = [], 0
    for n in order:  # auto shelves take palette colours in turn so neighbours never match
        if n not in colors:
            colors[n] = spare[i % len(spare)]
            i += 1
        shelves.append({"name": n, "color": colors[n]})
    return db, len(rows), shelves, attachments


def refresh(force=False):
    try:
        sig = signature()
        if force or sig != state["sig"] or state["db"] is None:
            db, n, shelves, att = build_index()
            with lock:
                old = state["db"]
                state.update(db=db, sig=sig, books=n, shelves=shelves, attachments=att, error=None,
                             indexed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            if old:
                old.close()
            print(f"indexed {n} books on {len(shelves)} shelves", flush=True)
        else:
            state["error"] = None
    except Exception as e:  # keep serving the last good index
        state["error"] = scrub(f"{type(e).__name__}: {e}")[:400]
        print("sync failed:", state["error"], file=sys.stderr, flush=True)
        if state["db"] is None and REMOTE and (VAULT_DIR / ".git").exists():
            # e.g. network not up yet at boot: serve the copy we already have
            try:
                db, n, shelves, att = build_index()
                with lock:
                    state.update(db=db, books=n, shelves=shelves, attachments=att,
                                 indexed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
                print(f"serving the local copy ({n} books) until the remote is reachable", flush=True)
            except Exception as e2:
                print("local index failed:", e2, file=sys.stderr, flush=True)


def sync_loop():
    while True:
        time.sleep(min(SYNC_SECONDS, 10) if state["error"] else SYNC_SECONDS)  # retry soon after a failure
        refresh()


# ---------------------------------------------------------------- queries
def parse_query(q):
    """Split free text into (FTS5 query, [tags]). Words are prefix-matched and AND-ed;
    "phrases", -exclude, OR and #tag filters are supported."""
    tags, terms = [], []
    for neg, phrase, word in re.findall(r'(-?)"([^"]+)"|(\S+)', q):
        if word.startswith("#") and len(word) > 1:
            tags.append(word[1:].lower())
            continue
        if phrase:
            t = '"' + phrase.replace('"', "") + '"'
        else:
            if word.upper() == "OR" and terms:
                terms.append("OR")
                continue
            neg = "-" if word.startswith("-") and len(word) > 1 else ""
            w = re.sub(r"[^\w]+", " ", word).strip()
            if not w:
                continue
            t = " ".join(f'"{x}"*' for x in w.split())
            if len(w.split()) > 1:
                t = f"({t})"
        terms.append(("NOT " if neg else "") + t)
    out = []
    for t in terms:
        if t.startswith("NOT ") and (not out or out[-1] == "OR"):
            continue  # FTS5 can't start with NOT
        if t == "OR" and (not out or out[-1] == "OR"):
            continue
        out.append(t)
    while out and out[-1] == "OR":
        out.pop()
    return " ".join(out), tags


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def book_row(r):
    return {"path": r["path"], "stem": r["stem"], "title": r["title"], "shelf": r["shelf"], "folder": r["folder"],
            "description": r["description"], "tags": r["tags"].split() if r["tags"] else [],
            "updated": r["updated"] or datetime.fromtimestamp(r["mtime"], timezone.utc).strftime("%Y-%m-%d"),
            "words": r["words"]}


def api_shelves(db):
    books = [book_row(r) for r in db.execute("SELECT * FROM books ORDER BY title COLLATE NOCASE")]
    by = {}
    for b in books:
        by.setdefault(b["shelf"], []).append(b)
    tagc = {}
    for b in books:
        for t in b["tags"]:
            tagc[t] = tagc.get(t, 0) + 1
    recent = [book_row(r) for r in db.execute("SELECT * FROM books ORDER BY mtime DESC LIMIT 12")]
    return {"title": TITLE, "subtitle": SUBTITLE, "version": __version__, "obsidian_vault": OBSIDIAN_VAULT,
            "shelves": [{**s, "books": by.get(s["name"], [])} for s in state["shelves"]],
            "tags": sorted(tagc.items(), key=lambda kv: (-kv[1], kv[0]))[:60], "recent": recent,
            "total": len(books), "head": state["head"], "indexed_at": state["indexed_at"],
            "sync_seconds": SYNC_SECONDS, "source": "git" if REMOTE else "folder", "error": state["error"]}


def tag_clause(tags):
    sql, args = "", []
    for t in tags:
        sql += " AND (' ' || b.tags || ' ' LIKE ? OR ' ' || b.tags || ' ' LIKE ?)"
        args += [f"% {t} %", f"% {t}/%"]
    return sql, args


def api_search(db, q, shelf):
    fq, tags = parse_query(q)
    if not fq and not tags:
        return {"query": q, "results": [], "facets": {}}
    tsql, targs = tag_clause(tags)
    ssql, sargs = (" AND b.shelf = ?", [shelf]) if shelf else ("", [])
    if fq:
        base = "FROM fts JOIN books b ON b.id = fts.rowid WHERE fts MATCH ?" + tsql
        sel = ("SELECT b.*, snippet(fts, 2, char(2), char(3), ' … ', 18) AS snip, "
               "highlight(fts, 0, char(2), char(3)) AS htitle, bm25(fts, 8.0, 3.0, 1.0, 2.0, 4.0) AS score ")
        args = [fq] + targs
        order = " ORDER BY score LIMIT 60"
    else:
        base = "FROM books b WHERE 1=1" + tsql
        sel = "SELECT b.*, NULL AS snip, NULL AS htitle "
        args = targs
        order = " ORDER BY b.mtime DESC LIMIT 200"
    try:
        rows = db.execute(sel + base + ssql + order, args + sargs).fetchall()
        facets = dict(db.execute("SELECT b.shelf, count(*) " + base + " GROUP BY b.shelf", args).fetchall())
    except sqlite3.OperationalError as e:
        return {"query": q, "results": [], "facets": {}, "error": str(e)}
    tidy = lambda s: re.sub(r"(^|\s)#{1,6}\s+|\*\*|__|`|!?\[\[|\]\]|==", r"\1", s)
    mark = lambda s: esc(tidy(s)).replace("\x02", "<mark>").replace("\x03", "</mark>")
    res = []
    for r in rows:
        d = book_row(r)
        if r["snip"] is not None:
            d.update(snippet=mark(r["snip"]), htitle=mark(r["htitle"]))
        res.append(d)
    return {"query": q, "fts": fq, "tags": tags, "results": res, "facets": facets}


def inside_vault(rel):
    p = (VAULT_DIR / rel).resolve()
    root = VAULT_DIR.resolve()
    return p if (root in p.parents and p.is_file()) else None


def api_book(db, path):
    r = db.execute("SELECT * FROM books WHERE path = ?", [path]).fetchone()
    p = r and inside_vault(r["path"])
    if not p:
        return None
    meta, body = frontmatter(p.read_text(errors="replace"))
    d = book_row(r)
    stems = {}
    for s, bp in db.execute("SELECT stem, path FROM books"):
        stems.setdefault(s.lower(), bp)
        stems.setdefault(bp.lower().removesuffix(".md"), bp)
    resolve = {}
    for l in WIKI_RE.findall(body):
        k = l.strip().removesuffix(".md")
        hit = stems.get(k.lower()) or stems.get(k.split("/")[-1].lower())
        if hit:
            resolve[l.strip()] = hit
            continue
        att = state["attachments"].get(k.split("/")[-1].lower())
        if att:
            resolve[l.strip()] = att
    d.update(body=body, meta={k: v for k, v in meta.items()}, resolve=resolve)
    stem = r["stem"]
    back = db.execute("SELECT * FROM books WHERE path != ? AND links LIKE ? ESCAPE '\\'",
                      [path, '%"' + stem.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + '"%']).fetchall()
    d["backlinks"] = [book_row(x) for x in back]
    return d


# ---------------------------------------------------------------- http
class H(BaseHTTPRequestHandler):
    server_version = f"VaultLibrary/{__version__}"

    def log_message(self, fmt, *a):
        pass

    def send(self, code, body, ctype="application/json", cache="no-store", extra=None):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def authed(self):
        # A read-only token (for a trusted relay, e.g. a wall tablet's server) skips the other checks on GET.
        h = self.headers.get("Authorization") or ""
        if TOKENS and self.command == "GET" and h.startswith("Bearer "):
            if any(hmac.compare_digest(h[7:].encode(), t.encode()) for t in TOKENS):
                return True
            self.send(403, {"error": "bad token"})
            return False
        if ALLOWED and (self.headers.get("Tailscale-User-Login") or "").lower() not in ALLOWED:
            self.send(403, {"error": "not allowed"})
            return False
        if PASSWORD:
            h = self.headers.get("Authorization") or ""
            ok = False
            if h.startswith("Basic "):
                try:
                    pw = base64.b64decode(h[6:]).decode().split(":", 1)[1]
                    ok = hmac.compare_digest(pw.encode(), PASSWORD.encode())
                except Exception:
                    ok = False
            if not ok:
                self.send(401, {"error": "password required"}, extra={"WWW-Authenticate": 'Basic realm="Vault Library"'})
                return False
        return True

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path.lstrip("/")
        if path == "healthz":  # no content, safe without auth
            return self.send(200 if state["db"] else 503, {"ok": state["db"] is not None, "books": state["books"]})
        if not self.authed():
            return
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if path in STATIC:
            f, ctype = STATIC[path]
            return self.send(200, (PUBLIC / f).read_bytes(), ctype, "no-cache")
        db = state["db"]
        if db is None:
            return self.send(503, {"error": state["error"] or "indexing, try again in a moment"})
        if path == "api/file":
            rel = q.get("path", "")
            p = inside_vault(rel)
            if not p or p.suffix.lower() not in ATTACH_EXT:
                return self.send(404, {"error": "no such file"})
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            return self.send(200, p.read_bytes(), ctype, "private, max-age=300",
                             {"Content-Security-Policy": "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"})
        with lock:
            db.row_factory = sqlite3.Row
            if path == "api/shelves":
                return self.send(200, api_shelves(db))
            if path == "api/search":
                return self.send(200, api_search(db, q.get("q", "")[:300], q.get("shelf", "")))
            if path == "api/book":
                b = api_book(db, q.get("path", ""))
                return self.send(200, b) if b else self.send(404, {"error": "no such book"})
            if path == "api/random":
                r = db.execute("SELECT path FROM books ORDER BY random() LIMIT 1").fetchone()
                return self.send(200, {"path": r[0] if r else None})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        if not self.authed():
            return
        if urlparse(self.path).path == "/api/refresh":
            if self.headers.get("X-Library") != "1":  # blocks cross-site form posts
                return self.send(400, {"error": "missing header"})
            refresh(force=True)
            return self.send(200, {"ok": state["error"] is None, "books": state["books"], "error": state["error"]})
        self.send(404, {"error": "not found"})


def main():
    print(f"Vault Library {__version__}: vault={VAULT_DIR} source={'git ' + scrub(REMOTE) if REMOTE else 'folder'}", flush=True)
    refresh(force=True)
    threading.Thread(target=sync_loop, daemon=True).start()
    if HOST not in ("127.0.0.1", "localhost", "::1") and not (PASSWORD or ALLOWED):
        print("WARNING: listening beyond localhost with no LIBRARY_PASSWORD or LIBRARY_ALLOWED_USERS set", file=sys.stderr, flush=True)
    print(f"Serving {state['books']} books on http://{HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()


if __name__ == "__main__":
    main()
