# Security checklist for a live Qrafted server

What the code already does is in `docs/DEPLOY.md` section 8. This page is what *you* must set up and check on the real
server, because no code can do it for you. Run each check, compare with "You should see", and fix anything that differs.
Never paste `/etc/qrafted/env` or a password into a chat or a ticket.

## 1. Lock the owner panel (do this first)

The owner panel (`/owner`) can extend, shorten or suspend every institute's licence. Only you should reach it.

**Without Cloudflare in front:** in `/etc/caddy/Caddyfile`, remove the `#` at the start of the five `@owner_blocked`
lines and put your own address in place of `203.0.113.7` (your address: search "what is my IP"). Then
`sudo systemctl reload caddy`. If your home address changes often, use a VPN with a fixed address, or the next option.

**With Cloudflare in front:** the address Caddy sees is Cloudflare's, so use Cloudflare Zero Trust, *Access*, and add an
application for `your-domain/owner*` and `your-domain/api/owner/*` that lets in only your e-mail (a one-time code is
sent to it). That also gives the owner panel a second factor.

Check from a phone on mobile data (not your usual network):
`curl -s -o /dev/null -w '%{http_code}\n' https://your-domain/owner` -> You should see `404` (or the Access login).

## 2. Cloudflare in front (optional, recommended for test days)

1. In `/etc/qrafted/env` add `QRAFTED_CLOUDFLARE=1` (next to `QRAFTED_TRUST_PROXY=1`), then
   `sudo systemctl restart qrafted`. Without this, every visitor looks like one of Cloudflare's addresses and the
   sign-in limits are shared by everybody.
2. In Cloudflare: SSL/TLS mode *Full (strict)*; turn on *Always use HTTPS*; Security -> Bots -> *Bot Fight Mode*.
3. Add a rate-limiting rule on `/api/cbt/s/login` and `/api/login` (for example 20 requests a minute per address).
4. Let only Cloudflare reach ports 80 and 443 (ufw: allow those ports from Cloudflare's published ranges only;
   `https://www.cloudflare.com/ips`). Then nobody can skip Cloudflare by using your server's address directly.
5. Only turn `QRAFTED_CLOUDFLARE=1` on when *every* visit goes through Cloudflare.
6. Institutes live on subdomains (`sicd.your-domain`). Check in Cloudflare's DNS page that they are proxied (orange
   cloud). If your plan does not proxy the `*` wildcard record, add each new institute's subdomain as its own record.

## 3. Checks on the server (ssh in)

| Check | Command | You should see |
|---|---|---|
| Firewall | `sudo ufw status verbose` | Status active; only 22 (or OpenSSH), 80, 443 allowed |
| Python not public | `ss -tlnp \| grep -E ':8000\|:80 \|:443 '` | port 8000 on `127.0.0.1` only |
| SSH keys only | `sudo sshd -T \| grep -Ei 'passwordauthentication\|permitrootlogin'` | `passwordauthentication no`, `permitrootlogin no` (or `prohibit-password`) |
| Secrets file | `sudo ls -l /etc/qrafted/env` | `-rw-r----- root qrafted` (640) |
| Settings on | `sudo grep -cE '^(QRAFTED_SECURE=1\|QRAFTED_TRUST_PROXY=1)' /etc/qrafted/env` | `2` |
| Data private | `sudo ls -ld /var/lib/qrafted /var/lib/qrafted/data` | `drwx------ ... qrafted qrafted` |
| Running | `systemctl is-active qrafted caddy` | `active` twice |
| Sandbox | `sudo systemd-analyze security qrafted \| tail -1` | overall exposure level `SAFE` or `OK` |
| Updates | `systemctl is-enabled unattended-upgrades; apt list --upgradable 2>/dev/null \| wc -l` | `enabled`; a short list |
| Reboot due | `[ -f /var/run/reboot-required ] && echo REBOOT` | nothing (if REBOOT: reboot on a quiet night) |
| Clock | `timedatectl \| grep -E 'synchronized'` | `System clock synchronized: yes` (licence dates and test timers use it) |

## 4. Checks from outside (your laptop)

- `curl -sI https://your-domain | grep -iE 'strict-transport|content-security|x-frame'` -> all three headers present.
- `curl -m 5 http://YOUR_SERVER_IP:8000` -> fails (timeout or refused).
- `curl -s -o /dev/null -w '%{http_code}\n' https://your-domain/api/internal/tls-check` -> `404`.
- Open `https://your-domain/data/` and `/server.py` -> "Page not found".

## 5. Accounts and secrets

- Sign in at `/owner`, change the owner password (10+ characters, only used here), store it in a password manager.
- Every institute admin: a unique password of 12+ characters. No `admin / admin`.
- The demo accounts (`phys.a`, `maths.a`, `phys.b`, password `demo-pass-1`) must not exist on a live server: open
  People in each institute and delete them if present.
- If a Gemini or SMTP key was ever pasted anywhere public (a chat, a screenshot, a commit), make a new one and replace
  it in `/etc/qrafted/env`, then `sudo systemctl restart qrafted`.

## 6. Backups (the check people skip)

- `systemctl list-timers | grep qrafted` -> the backup timer is listed with a next run.
- `sudo journalctl -u qrafted-backup -n 20 --no-pager` -> last run succeeded and the copy off the server ran. The
  owner panel also warns when the last backup failed or was not copied off.
- **Once a month, rehearse a restore** on a scratch folder (docs/DEPLOY.md section 4, "on a spare machine"): a backup you
  have never restored is a hope, not a backup.

## 7. Before every online test

1. Open the test as a student on a phone and on a laptop from outside the institute's network.
2. Check that the test's start and end are right (India time) and the shuffle is on.
3. Every student has a date of birth on file (needed when they use the shared default password).
4. Tell students the test runs on supervised devices only if you can enforce it; otherwise accept that screens can be
   photographed. A kiosk browser (Safe Exam Browser) on lab computers is the only strong control; per-student shuffles
   and the key being released only after the test closes for everyone are already built in.
5. Watch `sudo journalctl -u qrafted -f` and `sudo tail -f /var/log/caddy/qrafted.log` during the first minutes.
