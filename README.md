# Vault Library

**Browse and search your Obsidian vault like a library.** Every note is a book, every folder is a shelf, and the card catalog is fast full-text search. Connect a vault folder or the git repo you already sync with the Obsidian Git plugin. You get a private web page you can open from your phone, a tablet or any computer, without installing Obsidian.

![The stacks: each folder of the vault is a shelf of book spines](docs/stacks.jpg)
![Card catalog search with highlighted matches](docs/search.jpg)

- **The stacks:** notes appear as book spines on wooden shelves, one shelf per folder. A spine's width grows with the note's length. Big folders split into subfolder shelves. You can also define your own topic shelves with regex rules.
- **Card catalog search:** SQLite FTS5 with stemming, prefix matching (`tomat` finds tomatoes), `"exact phrases"`, `-exclude`, `OR` and `#tag` filters. Results show highlighted snippets and per-shelf counts.
- **Reader:** renders Markdown with Obsidian `[[wikilinks]]`, `![[embedded images]]`, callouts, `==highlights==`, tables and task lists. Each note shows **See also** (its links) and **Cited by** (its backlinks), plus an **Open in Obsidian** button.
- **Subject index:** frontmatter `tags:` and inline `#tags` become a clickable tag index.
- **Always current:** it watches the folder, or pulls the git remote on a timer, and re-indexes when something changes.
- **Read-only and tiny:** a single Python file using only the standard library, plus static HTML. It never writes to your vault.

## Quick start

Try it with the bundled demo vault:

```bash
git clone https://github.com/ronnieseruya/vault-library && cd vault-library
LIBRARY_VAULT=examples/demo-vault python3 server.py
```

Open http://127.0.0.1:8793. Python 3.10+ is required and there's nothing to `pip install`.

## Connect your vault

Choose whichever matches how you keep your vault.

### A) The vault is a folder on the server

This covers a vault synced by Syncthing, iCloud, Dropbox, Obsidian Sync on a desktop, or a NAS share.

```bash
docker run -d --name vault-library -p 127.0.0.1:8793:8793 \
  -v /path/to/your/vault:/vault:ro \
  ghcr.io/ronnieseruya/vault-library
```

Or use `docker compose` with [`docker-compose.yml`](docker-compose.yml):
`VAULT_PATH=/path/to/your/vault docker compose up -d`

### B) The vault lives in git (Obsidian Git plugin)

If you already back up your vault with the [Obsidian Git](https://github.com/Vinzent03/obsidian-git) plugin, point the library at the same repo:

```bash
docker run -d --name vault-library -p 127.0.0.1:8793:8793 \
  -e LIBRARY_REMOTE=https://github.com/you/your-vault.git \
  -e LIBRARY_VAULT=/data/vault \
  ghcr.io/ronnieseruya/vault-library
```

For a **private** repo, create a fine-grained GitHub token with read-only *Contents* access to just that repo, and use `https://<token>@github.com/you/your-vault.git`. Tokens are masked in logs and in the UI.

## Make it private and reachable from anywhere

The library shows everything in your vault, so **don't put it on the open internet without a password.** Pick one:

| Option | How |
|---|---|
| **Tailscale** (recommended) | [`deploy/tailscale/`](deploy/tailscale): a compose file with a Tailscale sidecar gives you `https://library.<tailnet>.ts.net` with a real certificate, reachable only from your own devices. Set `LIBRARY_ALLOWED_USERS` to limit it to specific Tailscale logins. |
| **Password** | Set `LIBRARY_PASSWORD`. The browser will ask for it (HTTP Basic auth, any username). Use HTTPS in front of it. |
| **Your own proxy** | Caddy, nginx, Cloudflare Access, Authelia… point them at port 8793. |

### Proxmox (LXC + Tailscale)

Run this on the Proxmox host. It creates a 512 MB Debian container, installs the library, and puts it on your tailnet:

```bash
curl -fsSLO https://raw.githubusercontent.com/ronnieseruya/vault-library/main/deploy/proxmox/create-lxc.sh
sh create-lxc.sh --remote https://github.com/you/your-vault.git --authkey tskey-auth-XXXX
```

### Any Debian/Ubuntu machine or VM (systemd)

```bash
curl -fsSL https://raw.githubusercontent.com/ronnieseruya/vault-library/main/install.sh | \
  sudo sh -s -- --remote https://github.com/you/your-vault.git --tailscale
```

Use `--vault /path/to/vault` instead of `--remote` for a local folder. `--allow you@example.com` limits access to that Tailscale login.

## Settings

All settings are environment variables:

| Variable | Default | What it does |
|---|---|---|
| `LIBRARY_VAULT` | `/vault` | Vault folder. With `LIBRARY_REMOTE`, this is where the clone is kept. |
| `LIBRARY_REMOTE` | – | Git URL to clone and keep pulling. |
| `LIBRARY_BRANCH` | remote default | Branch to follow. |
| `LIBRARY_SYNC_SECONDS` | `30` folder / `300` git | How often to check for changes. |
| `LIBRARY_HOST` / `LIBRARY_PORT` | `127.0.0.1` / `8793` | Listen address (Docker image: `0.0.0.0`). |
| `LIBRARY_PASSWORD` | – | Require this password (HTTP Basic). |
| `LIBRARY_ALLOWED_USERS` | – | Comma-separated Tailscale logins allowed in. **Only safe behind `tailscale serve`**, which sets the identity header. |
| `LIBRARY_READ_TOKENS` | – | Comma-separated tokens. A `GET` with `Authorization: Bearer <token>` skips the login and password checks (read-only). For a trusted server that relays the library to a device that can't sign in, such as a wall tablet. Use long random tokens. |
| `LIBRARY_TITLE` / `LIBRARY_SUBTITLE` | Vault Library | Page heading. |
| `LIBRARY_OBSIDIAN_VAULT` | – | Your vault's name in Obsidian. Turns on the "Open in Obsidian" button. |
| `LIBRARY_TOPICS` | – | Path to a shelves file (see below). |
| `LIBRARY_SPLIT_FOLDERS_OVER` | `40` | A top-level folder with more notes than this is split into subfolder shelves. |
| `LIBRARY_IGNORE` | `.git,.obsidian,.trash,node_modules` | Folders to skip. Hidden folders are always skipped. |
| `LIBRARY_TITLE_INDEX` | – | Optional note with lines like `- [Nice title](file.md) — summary`, used for titles and descriptions. |

### Custom shelves

By default, shelves follow your folders. To shelve by subject instead, copy [`topics.example.json`](topics.example.json) and set `LIBRARY_TOPICS` to its path. Each note goes on the first shelf whose regex matches its lowercased path. Notes that match no rule stay on their folder shelf.

```json
{"shelves": [
  {"name": "Food & Cooking", "color": "#a0702a", "match": ["^kitchen/", "recipe"]},
  {"name": "Daily Notes", "match": ["^daily/", "^\\d{4}-\\d{2}-\\d{2}"]}
]}
```

## How notes are read

- **Title:** frontmatter `title`, then the first `# Heading`, then the file name.
- **Description:** frontmatter `description` or `summary`, then the `##` headings, then the first paragraph.
- **Date:** frontmatter `updated`/`modified`, then the last git commit that touched the file, then the file's modification time.
- **Tags:** frontmatter `tags`/`tag` (list or inline), plus inline `#tags` outside code.

## API

Every endpoint is behind the same password or Tailscale check, except `/healthz`.

`GET /api/shelves` · `GET /api/search?q=…&shelf=…` · `GET /api/book?path=…` · `GET /api/file?path=…` (attachments) · `GET /api/random` · `POST /api/refresh` (header `X-Library: 1`) · `GET /healthz`

## Development

```bash
python3 -m unittest discover -s tests -v
LIBRARY_VAULT=examples/demo-vault python3 server.py
```

The whole app is [`server.py`](server.py) and [`public/index.html`](public/index.html). It vendors [marked](https://github.com/markedjs/marked) and [DOMPurify](https://github.com/cure53/DOMPurify), so it works offline. Issues and pull requests are welcome.

*Obsidian is a trademark of Dynalist Inc. This project is not affiliated with or endorsed by Obsidian.*

## License

[MIT](LICENSE)
