# Deploying Qrafted

One Linux server (a VPS), Caddy in front for HTTPS and the institutes' subdomains, Qrafted as a systemd
service, secrets in `/etc/qrafted/env`, and nightly backups copied off the machine. No billing, and no second
server.

```
visitor ──HTTPS──> Caddy :443 ──HTTP──> Qrafted 127.0.0.1:8000 ──> /var/lib/qrafted/data
                    (certificates,          (one process,                 control.db, library.db, syllabus.db,
                     sunrise.example.com)    reminders thread)             institutes/<code>/qrafted.db + pictures
```

## 1. Before you start

- **A server:** Ubuntu 22.04 or 24.04. 1 CPU, 2 GB of memory and 40 GB of disk are plenty for dozens of
  institutes. You need SSH access as a user who can use `sudo`.
- **A domain**, for example `example.com`, with two DNS records pointing at the server's IP address:

  | Type | Name | Value |
  | --- | --- | --- |
  | A | `example.com` | the server's IPv4 address |
  | A | `*.example.com` | the same address (each institute is `<code>.example.com`) |

  Add matching AAAA records if the server has IPv6.
- **The firewall:** allow ports 22, 80 and 443 and nothing else, for example
  `sudo ufw allow OpenSSH && sudo ufw allow 80,443/tcp && sudo ufw enable`. The program itself listens only on
  127.0.0.1.

**Domain on Cloudflare.** Add the two records in Cloudflare's DNS as **DNS only** (grey cloud), so Caddy can get its
certificates itself. For one institute you can also use just one name, for example `papers.example.com` (an A record
for it and for `*.papers.example.com`) and install with that name. You do not need R2 or any other Cloudflare product.

## 2. Install

```
git clone <your private repository> qrafted && cd qrafted
sudo bash deploy/install.sh example.com you@example.com
```

The script:

- installs Python, `python3-cryptography` (for web push), Pillow (for pictures) and Caddy, from Caddy's official
  package repository;
- creates the `qrafted` system user, the code folder `/opt/qrafted` (read-only for the service) and the data
  folder `/var/lib/qrafted`;
- writes `/etc/qrafted/env` from `deploy/env.example`, with your domain and new web push keys (it never
  overwrites an existing one);
- creates the data files and the owner account, and **prints the owner password once**;
- installs and starts `qrafted.service` and the nightly `qrafted-backup.timer`;
- installs the Caddy configuration and reloads Caddy.

Then:

1. Open `https://example.com/owner` and sign in as `owner` with the printed password. Change the password.
2. Create the first institute (for example the code `sunrise`) and pick its package: Full access, JEE (Main +
   Advanced), MHT CET or NEET. Its address is `https://sunrise.example.com`. The
   first visit to a new subdomain takes a few seconds while Caddy gets its certificate.
3. Fill in the rest of `/etc/qrafted/env` (next section), then run `sudo systemctl restart qrafted`.
4. Set up off-site backups (section 4) and run one: `sudo systemctl start qrafted-backup`.

**Updating** to a new version: `git pull`, then run the same `install.sh` line again. The code is replaced; the
settings and data stay. Databases are migrated at start. Take a backup first:
`sudo systemctl start qrafted-backup`.

## 3. Settings and secrets: `/etc/qrafted/env`

The file belongs to root, is readable by the `qrafted` group only (mode 640), and is never committed.
`deploy/env.example` lists every setting with comments. The ones to fill in:

| Setting | What for |
| --- | --- |
| `GEMINI_API_KEY` | AI difficulty tags, reading PDFs and photos. Empty turns AI off. |
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT` | Web push reminders. Written by `install.sh`. Keep the keys: new keys make every phone subscribe again. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TLS` | E-mail reminders when push does not reach a person. |
| `QRAFTED_BACKUP_COPY` | The command that copies each backup off the machine (section 4). |

Set by `install.sh`, and normally left alone:

- `QRAFTED_DATA`
- `QRAFTED_BACKUP_DIR`
- `QRAFTED_DOMAIN`
- `QRAFTED_BASE_URL`
- `QRAFTED_SECURE=1` (Secure cookies)
- `QRAFTED_TRUST_PROXY=1` (rate limits use the visitor's address that Caddy passes on)

## 4. Backups

**Every night at 02:30 India time**, `qrafted-backup.timer` runs `tools/backup.py`:

1. **Copy.** It copies every database (`control.db`, `library.db`, `syllabus.db` and each
   `institutes/<code>/qrafted.db`) with SQLite's online backup API. The copy is consistent while the server
   keeps working. It then copies each institute's pictures and uploaded pages.
2. **Check.** It runs SQLite's integrity check on every copied database, and writes `manifest.json` with each
   file's SHA-256.
3. **Pack.** It packs everything into `/var/lib/qrafted/backups/qrafted-YYYYMMDD-HHMMSS.tar.gz` (mode 600:
   it holds password hashes and every question bank), then unpacks it again to verify it.
4. **Copy off.** It runs `QRAFTED_BACKUP_COPY` to copy the archive off the machine.
5. **Prune.** It keeps the newest archive of each of the last 14 days and of each of the last 8 weeks
   (`QRAFTED_BACKUP_KEEP=14,8`).

The run fails (`systemctl status qrafted-backup`) when any step fails, including the copy off the machine. The
owner panel shows the last run, and warns when it failed, was not copied off, or is more than a day and a half
old.

**Copying off the machine: encrypted, with rclone.** A backup that stays on the server is lost with the server.
rclone copies to almost any storage (Backblaze B2, S3, Google Drive, another server over SFTP). Its "crypt" remote
encrypts the archive before it leaves.

```
sudo apt install rclone
sudo -u qrafted HOME=/var/lib/qrafted rclone config
#   1. a remote for the storage, for example "b2" (Backblaze B2: key ID and key from the B2 console)
#   2. a remote of type "crypt" named "offsite-crypt", wrapping b2:your-bucket/qrafted, with a new password
#      (keep the crypt password somewhere safe outside this server: without it the copies cannot be read)
sudo nano /etc/qrafted/env
#   QRAFTED_BACKUP_COPY=rclone copy {archive} offsite-crypt:
sudo systemctl start qrafted-backup && systemctl status qrafted-backup
```

Any other command works too. `{archive}` is replaced by the archive's path, and no shell is used. For example:
`rsync -a {archive} backup@other-host:qrafted/`.

**Restore drill.** Do this once after setting up, and then every few months:

```
sudo -u qrafted python3 /opt/qrafted/tools/backup.py --verify /var/lib/qrafted/backups/qrafted-....tar.gz
# on a spare machine (or a scratch folder): restore everything and start a server on it
python3 tools/restore.py qrafted-....tar.gz --data /tmp/drill/data
QRAFTED_DATA=/tmp/drill/data python3 server.py --port 8100
```

**Restoring on the server:**

```
sudo systemctl stop qrafted
# everything (the current data is moved aside, not deleted):
sudo -u qrafted python3 /opt/qrafted/tools/restore.py ARCHIVE --data /var/lib/qrafted/data --force
# or one institute only (its current folder is moved to data/before-restore/<code>-<time>):
sudo -u qrafted python3 /opt/qrafted/tools/restore.py ARCHIVE --data /var/lib/qrafted/data --institute sunrise
sudo systemctl start qrafted
```

## 5. Exporting one institute

```
cd /opt/qrafted
# readable files to hand to the institute (no passwords): questions (JSON and CSV), pictures, papers, exams, people
sudo -u qrafted python3 tools/export_institute.py --data /var/lib/qrafted/data --institute sunrise --out /var/lib/qrafted/sunrise-export.zip
# its database and files, to move it to another server (holds password hashes: keep private)
sudo -u qrafted python3 tools/export_institute.py --data /var/lib/qrafted/data --institute sunrise --full --out /var/lib/qrafted/backups
```

To move an institute: create it in the new server's owner panel with the same code, then
`tools/restore.py ARCHIVE --institute sunrise` there (with the service stopped).

## 6. Rate limits

Counted in memory, per visitor address. Caddy passes the address on, and the server reads it because
`QRAFTED_TRUST_PROXY=1`. A request over a limit gets HTTP 429 with `Retry-After`. The screens show "Too many
requests. Please wait N seconds and try again."

| Limit | Default | Setting |
| --- | --- | --- |
| Sign-in attempts per address | 20 in 5 minutes | `QRAFTED_RATE_LOGIN_IP` |
| Sign-in attempts per institute and username, from one address | 10 in 15 minutes | `QRAFTED_RATE_LOGIN_USER` |
| Wrong passwords per institute and username, from anywhere, before each sign-in for it waits 3 seconds (never blocked) | 30 in 15 minutes | `QRAFTED_RATE_LOGIN_USER_FAIL` |
| Owner panel sign-ins per address | 10 in 15 minutes | `QRAFTED_RATE_OWNER_LOGIN_IP` |
| Uploads and AI calls per address | 60 a minute | `QRAFTED_RATE_UPLOAD_IP` |
| All API requests per address | 600 a minute | `QRAFTED_RATE_API_IP` |

The values are written `<requests>/<seconds>`. A coaching centre where many teachers share one internet address
may need a higher `QRAFTED_RATE_LOGIN_IP`.

## 7. Day to day

| Task | Command |
| --- | --- |
| Status | `systemctl status qrafted caddy qrafted-backup.timer` |
| Program log | `journalctl -u qrafted -f` |
| Web log | `/var/log/caddy/qrafted.log` |
| Health check (for an uptime monitor) | `https://example.com/api/health` gives `{"ok": true}` |
| Reminders | The server sends them every 15 minutes. `tools/send_reminders.py` does one pass by hand. |
| After changing settings | `sudo systemctl restart qrafted` |

## 8. Security notes

- The service runs as `qrafted`, without privileges, under systemd's sandbox:
  - it can write only to `/var/lib/qrafted`;
  - the rest of the system is read-only;
  - `/home` is hidden;
  - no new privileges.
- The program listens on 127.0.0.1 only. Caddy is the only way in. The path Caddy uses to ask about certificates
  (`/api/internal/`) is closed to visitors in Caddy, and the program refuses it for forwarded requests too.
- HTTPS everywhere, with HSTS. Cookies are Secure, HttpOnly and SameSite=Lax, with no Domain attribute: an
  institute's cookie never goes to another subdomain.
- Secrets are only in `/etc/qrafted/env`. The data and backups are owner-only (mode 600/700). Off-site copies
  are encrypted by rclone crypt before they leave.
- Keep Ubuntu updated: `sudo apt install unattended-upgrades`.

## 9. Not built

- **Payments.** As the brief says, there is no billing. Licences are extended by hand in the owner panel. To add
  Razorpay later:
  1. Add a webhook route that checks Razorpay's signature (`X-Razorpay-Signature`, HMAC-SHA256 with the webhook
     secret) on `payment.captured`.
  2. Map the payment to an institute and plan.
  3. Call the same licence extension the owner panel uses, recording it in the licence history.
- **More than one server.** Rate limits and reminders are in this one process.
- **Play Store packaging** (Trusted Web Activity or Capacitor).
