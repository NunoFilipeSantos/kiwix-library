# Kiwix Library

A clean, book-shop style front end for [Kiwix](https://kiwix.org), the offline reader for Wikipedia, Stack Exchange, Project Gutenberg, TED and thousands of other sites.

It runs next to the official `kiwix-serve` in Docker and adds:

- **Home** with "Start Reading", "New & Trending" and a shelf for each collection
- **Search** across your books, with one-click full-text search inside any of them
- **Library** grid with covers, sizes and a menu to **rename**, **download** or **remove** each book
- **Book Store** that browses the whole [library.kiwix.org](https://library.kiwix.org) catalogue and downloads books straight to your server
- **Podcast Store** that browses the [rss.com community](https://rss.com/community/) directory and turns any podcast into an offline book (or paste any podcast's RSS feed URL): every episode with its notes, artwork and an audio player, full-text searchable in Kiwix
- **Automatic updates** that replace a book with its newer release once the new file is verified

Everything is plain Python 3 and vanilla HTML/CSS/JS, with no build step. The only third-party packages are [python-libzim](https://github.com/openzim/python-libzim) and Pillow, used to write podcast ZIM files.

![Home](docs/screenshots/home.png)

| Search | Library |
| --- | --- |
| ![Search](docs/screenshots/search.png) | ![Library](docs/screenshots/library.png) |

![Book Store](docs/screenshots/store.png)

| Podcast Store | Podcast details |
| --- | --- |
| ![Podcast Store](docs/screenshots/podcasts.png) | ![Podcast details](docs/screenshots/podcast-show.png) |

## Quick start

You need Docker with Compose.

```bash
git clone https://github.com/<you>/kiwix-library.git
cd kiwix-library
mkdir zims            # or point the volumes in docker-compose.yml at your existing .zim folder
docker compose up -d --build
```

Open <http://localhost:8080>. Any `.zim` files already in the folder are picked up on start. Get more from the **Book Store**.

## How it works

```
browser ──► kiwix-library :8080 ──► kiwix-serve :8080 (internal)
                 │
                 ├── /                  Home, Search, Library (home.html)
                 ├── /nas-library/      Book Store (library.html)
                 ├── /nas-library/podcasts  Podcast Store (podcasts.html, podcasts.py)
                 ├── /classic           stock Kiwix home page
                 └── everything else    proxied to kiwix-serve (reading, search, OPDS)
```

- Books live in one folder (`ZIM_DIR`) together with `library.xml`. The front end adds and removes books with `kiwix-manage`. `kiwix-serve` runs with `--monitorLibrary`, so changes show up without a restart.
- Downloads come only from Kiwix's own servers and mirrors. Each file is checked against the SHA-256 in its Kiwix metalink before it is added.
- **Rename** changes the display title only. The file name stays the same, so automatic updates keep working. Titles are stored in `ZIM_DIR/.titles.json`.
- **Remove** asks for confirmation, unregisters the book and deletes its file.
- **Download** streams the `.zim` file to your computer.
- The update check runs once a week, or on demand from **Book Store → Automatic Updates → Check Now**. The old version is deleted only after the new one is verified and live.
- **Podcasts**: rss.com has no public directory API, so the Podcast Store reads its public community pages and each show's public RSS feed. **Get** downloads the latest 10, 25, 50 or all episodes (only from rss.com and the CDN it redirects audio to), then writes `podcast.rss.com_<show>_<YYYY-MM>.zim` with libzim: a show page, one page per episode with an `<audio>` player and notes, the cover, and a full-text index. Getting the same show again later builds a fresh file and replaces the old one once the new one is live. Episode notes are sanitised (no scripts, styles or remote images) before they go into the ZIM.
- **Any RSS feed**: paste a podcast's RSS feed address (`https://…`, `feed://…` or just `host/path`) into the Podcast Store search box and press Enter. The show opens in the same details sheet and **Get** works the same way, writing `podcast.feed-<id>_<YYYY-MM>.zim`. Pasted feeds are remembered in `.downloads/podcast-feeds.json` and shown under **Your Feeds** on the store front. Their feed, cover and episodes may come from any host, but only from public internet addresses: every request and redirect is checked, so a pasted URL cannot make the NAS fetch anything on your home network.
- Files you add to or delete from the folder by hand are picked up within an hour.

## Configuration

Environment variables of the `library` service:

| Variable | Default | Meaning |
| --- | --- | --- |
| `ZIM_DIR` | `/zims` | Folder with the `.zim` files and `library.xml` |
| `KIWIX_UPSTREAM` | `kiwix:8080` | Address of `kiwix-serve` |
| `PORT` | `8080` | Port the front end listens on |

## Security

There is no login. Anyone who can reach port 8080 can download, rename and delete books, and fetch podcasts. Keep it on your home network, or put it behind a reverse proxy with authentication.

## Credits

Built on [kiwix-tools](https://github.com/kiwix/kiwix-tools) and the [Kiwix library](https://library.kiwix.org). Kiwix and the content it serves are made by their own authors under their own licenses. This project is not affiliated with Kiwix or Apple.

## License

[MIT](LICENSE)
