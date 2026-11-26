# WatchDeck

A local-first visual movie and TV series library for Obsidian. Search titles with posters, track your watchlist and rewatches, log reviews to your notes and Daily Notes, and keep everything stored as clean, portable Markdown files.

## Screenshots

### Library
![WatchDeck Library](pictures/1%20-%20library.png)

### Find Title
![WatchDeck Search](pictures/2%20-%20search.png)

### Preview & Create Note
![WatchDeck Preview](pictures/3%20-%20preview.png)

### Settings
![WatchDeck Settings](pictures/4%20-%20settings.png)

## Features

- **Visual Poster Grid & Compact List:** Browse movies and TV series with type and rating badges, filter by status, media type (Movie / TV Series), streaming service/format, or genre, and sort by recently changed, title, release year, or rating.
- **Preview Before Creating:** Edit title, year, director, genre, status, format, rating, and inspect the exact filename and Markdown/YAML preview before creating a note.
- **Zero-Config Online Search + Optional TMDB:** Search movies and TV series instantly using IMDb suggestions, iTunes, and TVMaze with no API key required—or supply your own optional TMDB v3 API key.
- **Offline Posters & Full Offline Mode:** Download validated poster images (max 3 MiB) locally into your vault, or disable all network requests completely to work 100% offline.
- **Annual Watch Goal:** Track watched titles for the current year and total watched runtime.
- **Daily Note Mirroring:** Optionally log watched titles into today's Daily Note YAML properties and/or under a custom heading, automatically supporting nested date folders (e.g., `YYYY/MM/`).
- **Custom Structure:** Supports Swedish or English schemas, custom filename templates, custom statuses, custom streaming services/formats, custom Markdown body templates, and JSON property remapping.
- **Safe Metadata Refresh:** Updating missing posters or metadata never overwrites your personal ratings, status, dates, or written reviews.
- **CSV Import:** Import watch history from Letterboxd or IMDb CSV exports without overwriting existing notes.
- **Optional Desktop Video Archive Scan:** On desktop, optionally scan a local folder for video files (MKV, MP4, AVI, MOV) and launch them in your default media player.

## Installation

### Manual Installation
1. Download `main.js`, `manifest.json`, and `styles.css` from the latest [GitHub Release](../../releases).
2. Create a folder at `<your-vault>/.obsidian/plugins/watchdeck/`.
3. Copy the three files into that folder.
4. Reload Obsidian and enable **WatchDeck** under **Settings -> Community plugins**.

## Privacy, Networking & Upstream Limits

WatchDeck is local-first and sends **no vault contents, personal reviews, ratings, or telemetry** to any external service. There is no background crawling, analytics, or advertising.

Online features are user-initiated only and can be turned off completely via **Settings -> WatchDeck -> Core Setup -> Online search & remote posters**.

| Destination | Purpose |
| --- | --- |
| `v3.sg.media-imdb.com` | User-initiated movie and TV series search suggestions (default) |
| `m.media-amazon.com` | Poster previews and optional local poster downloads from IMDb results |
| `itunes.apple.com` | Fallback movie metadata and poster lookups |
| `api.tvmaze.com` | Fallback TV series metadata and poster lookups |
| `api.themoviedb.org` / `image.tmdb.org` | Optional search and poster downloads only when a TMDB API key is configured |

- **Poster download protection:** Downloaded posters are verified against supported image signatures (JPEG, PNG, WebP, GIF) and capped at 3 MiB before saving.
- **Desktop vs. Mobile:** Library management, online search, offline posters, CSV import, and Daily Note mirroring work on both desktop and mobile. Optional external video archive scanning and local playback are strictly guarded behind `Platform.isDesktopApp`.

## License & Attribution

Released under the [MIT License](LICENSE).

**Inspiration:** The library layout and workflow were inspired by [Game Shelf](https://github.com/tetsuya-dev-jp/obsidian-game-shelf) by `tetsuya-dev-jp`. All code in WatchDeck is written from scratch for movies and TV series; no code was copied.

WatchDeck is an independent community plugin and is not affiliated with Obsidian, IMDb, Apple/iTunes, TVMaze, or TMDB. Movie and TV metadata and poster artwork belong to their respective rights holders.
