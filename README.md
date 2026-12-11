# File Library — port 2137

A small home-LAN file sharing site. No accounts, no registration, no passwords.

- **Host (you, on this Mac):** open `http://localhost:2137`. Files are shown
  in two columns — **Sent by users** and **Sent by host**. You can download,
  rename, and delete **every** file, and use **Download all as ZIP** to get
  every file (yours and all users') in one archive with a `_manifest.txt`.
- **Basic users (anyone else on your Wi-Fi/LAN):** open
  `http://<this Mac's LAN IP printed at startup>:2137`.
  They can upload **one file at a time** — uploading a new file overrides
  (replaces) their previous one — and can delete the file they uploaded at
  any time. They only see/download host files and their own file.
  Other users' files are invisible and return 404, even by direct link.
  (The host is not limited to one file.)
- **File name:** at upload, anyone may type a name (e.g. “Tax return 2026”
  for `IMG_4021.pdf`). That rewrites the file name while keeping the
  original ending, so it is saved and downloaded as
  `Tax return 2026.pdf`. Leave it blank to keep the uploaded name. Renaming
  later works the same way (the ending stays; clearing the field restores
  the originally uploaded name). Basic users see the host's files in one
  column and their own single file in another.

## Run

```sh
git clone https://github.com/Jakub-Jakobczak/WebFileManager.git
cd WebFileManager
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
# Host: http://localhost:2137
# LAN:  http://<LAN IP printed at startup>:2137
```

Press `Ctrl+C` to stop. The first run may prompt you to allow incoming
connections through the macOS firewall — allow it for the LAN address above.

Optional environment variables: `PORT` (default `2137`), `HOST` (bind address,
default `0.0.0.0`), `DATA_DIR`, `SECRET_KEY`, `ALLOWED_HOSTS` (extra hostnames,
comma-separated).

## How “users” are told apart without registration

On a LAN user's first visit, the site sets a random identity cookie in that
browser (no sign-up form). Files uploaded from that browser belong to that
identity. Switching browser/device, using a private window, or clearing
cookies creates a new identity — previous uploads then remain visible only
to the host. There are no visitor names: users are anonymous, and the host
sees their files together in the “Sent by users” column.

## Data & backup

Everything persistent lives in `data/`:

- `data/app.db` — SQLite metadata (owners, file names, identities)
- `data/uploads/` — the uploaded files themselves
- `data/secret.key` — session secret; losing it signs everyone out and resets
  browser identities

Back up by stopping the app and copying the whole `data/` folder.

## Notes & limits

Pages update live when files are added, renamed, or deleted — no manual
refresh needed (updates pause while you are renaming or have a file selected
for upload). You can also paste a copied file/screenshot into the upload
form with `Ctrl+V`. When a basic user uploads while already having a file,
the upload button requires a second confirming click before replacing it.

- Trusted home LAN only. Do **not** port-forward 2137 to the internet:
  there are no passwords.
- Any file type/size is accepted (no limit configured), so watch disk space.
  Files are always served as downloads (never rendered in the browser).
- Your router may change this Mac's LAN IP (DHCP). Give the Mac a DHCP
  reservation in your router, or just use the new IP printed at startup.
