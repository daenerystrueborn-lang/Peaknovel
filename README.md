# AniLog

A small dark anime watchlist that searches AniList, lets you mark titles watched, and exports the count as JSON.

## Run locally

Serve this directory with any static web server. For example:

```sh
python3 -m http.server 4173 --bind 0.0.0.0
```

Open the served page in a browser. Anime search needs an internet connection to the AniList GraphQL API. The home page loads the first 100 anime from AniList automatically. Your list starts empty and is saved in this browser's local storage. Use **Export JSON** to download a copy at any time.

## Features

- Search anime and filter by AniList genre, format, year, release status, sort, and adult content.
- Mark titles watched or remove them from the list.
- Browse and search the local watched shelf.
- Import a JSON watch list and export the current list and count.
- Responsive layout with no account or backend required.
