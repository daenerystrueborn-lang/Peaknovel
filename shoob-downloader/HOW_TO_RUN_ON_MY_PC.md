# How to download all Shoob card images on your own computer

Colab and GitHub Actions are blocked by Cloudflare (403). Your home
computer is not. Follow the steps for your computer. You only need
Python — nothing else.

## Windows

1. **Install Python:** go to https://www.python.org/downloads/
   Download and install Python. On the first screen, **tick the box
   "Add python.exe to PATH"**, then click Install. If you already
   installed Python but see `'pip' is not recognized` / `'python' is
   not recognized`, run the installer again, tick that box, and click
   **Modify** (or uninstall and reinstall with the box ticked).
   **Close and reopen PowerShell** after installing — the new PATH
   only loads in a fresh window. Test it: `python --version` and
   `pip --version` should both print a version number. If `python`
   works but `pip` does not, use `python -m pip` instead of `pip`
   everywhere (it does the same thing). If you already
   installed Python but see `'pip' is not recognized` / `'python' is
   not recognized`, run the installer again, tick that box, and click
   **Modify** (or uninstall and reinstall with the box ticked).
   **Close and reopen PowerShell** after installing — the new PATH
   only loads in a fresh window. Test it: `python --version` and
   `pip --version` should both print a version number. If `python`
   works but `pip` does not, use `python -m pip` instead of `pip`
   everywhere (it does the same thing).
2. **Get the files:** go to
   https://github.com/daenerystrueborn-lang/Peaknovel
   Click the green **Code** button → **Download ZIP**. Unzip it
   (right-click → Extract All).
3. **Open a terminal in the folder:** open the unzipped `Peaknovel`
   folder, click the address bar at the top, type `powershell`, press
   Enter.
4. **Copy-paste these lines, one at a time:**
   ```powershell
   pip install curl_cffi
   python shoob-downloader\download_cards.py --limit 10
   ```
   If you see 10 images appear in a new `shoob-cards\cards` folder —
   good. If it says `403` or an error, wait 10 minutes and try again.
5. **Download everything:**
   ```powershell
   python shoob-downloader\download_cards.py
   ```
   This takes a while (36,183 cards). **Do not close the window.**
   If the computer restarts or you stop it, just run the same line
   again — already-downloaded cards are skipped.
6. **Make the zip (images only):**
   ```powershell
   cd shoob-cards\cards
   Compress-Archive -Path * -DestinationPath ..\..\shoob-cards-images.zip
   ```
   The file `shoob-cards-images.zip` is now in the `Peaknovel` folder.

## Mac / Linux

1. **Install Python** (Mac: download from https://www.python.org/downloads/
   Linux: it is usually already installed — check with `python3 --version`).
2. **Get the files:**
   ```sh
   git clone https://github.com/daenerystrueborn-lang/Peaknovel.git
   cd Peaknovel
   ```
3. **Test with 10 cards:**
   ```sh
   python3 -m pip install curl_cffi
   python3 shoob-downloader/download_cards.py --limit 10
   ```
4. **Download everything** (keep the terminal open; safe to re-run):
   ```sh
   python3 shoob-downloader/download_cards.py
   ```
5. **Make the zip (images only):**
   ```sh
   cd shoob-cards/cards && zip -r ../../shoob-cards-images.zip *
   ```

## If it still says 403 on your computer

Wait 15–30 minutes and re-run the same command. Your home connection
should work — the 403s we saw were from datacenter servers, not home
ones. The script resumes, so nothing is lost.

## Notes

- Images are saved as `shoob-cards/cards/<card-id>.png` (named by ID,
  not by card name — that is normal).
- The download uses `--image-source cardr` only if you pass it; the
  default is the full-resolution original image from the CDN.
- `manifest.jsonl` (in `shoob-cards/`) is a list of everything that was
  downloaded. It is **not** included in the zip above — the zip is
  images only, as requested.
