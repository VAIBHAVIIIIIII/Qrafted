# Pilot hosting on PythonAnywhere (free, no credit card)

The app runs at `https://<your-username>.pythonanywhere.com`, day and night, with its data kept on PythonAnywhere's
disk. About 20 minutes the first time.

## 1. Account
Sign up at https://www.pythonanywhere.com (the free "Beginner" account). The username becomes the address.

## 2. A GitHub token (the repository is private)
On GitHub: Settings > Developer settings > Personal access tokens > Fine-grained tokens > Generate new token.
Repository access: only `Qrafted`. Permissions: Contents, Read-only. Copy the token (it is shown once). (The repository is public, so a token is only needed for a private copy.)

## 3. Get the code
PythonAnywhere: Dashboard > "New console" > **Bash**. Paste, putting your token in place of TOKEN:

    git clone https://TOKEN@github.com/VAIBHAVIIIIIII/Qrafted.git
    cd qrafted
    git checkout claude/clever-einstein-5fcj5r
    pip3 install --user pypdf pillow

## 4. Settings
Still in the console:

    cp .env.example .env
    nano .env

Make it look like this (Ctrl+O, Enter to save, Ctrl+X to close):

    GEMINI_API_KEY=your-gemini-key
    QRAFTED_SECURE=1
    QRAFTED_SQLITE_JOURNAL=DELETE

## 5. Create the institute (once)

    python3 tools/new_institute.py --code sunrise --name "Sunrise Classes" --admin-password 'choose-a-long-password'

It also prints the platform owner's password (the `/owner` page): keep it somewhere safe.

## 6. The web app
Web tab > **Add a new web app** > Next > **Manual configuration** > the newest Python 3 > Next.
On the Web tab:
- Click the **WSGI configuration file** link, delete everything in it, and paste (put your username in):

      import os, sys
      path = "/home/YOUR-USERNAME/qrafted"
      sys.path.insert(0, path)
      os.chdir(path)
      from wsgi import application

  Save.
- Turn **Force HTTPS** on.
- Press the green **Reload** button.

Open `https://YOUR-USERNAME.pythonanywhere.com` and sign in as `admin` with the password from step 5.

## 7. Reminders (exam reminders, "send to printing")
Tasks tab > Scheduled tasks: add a daily task at 03:00 UTC (08:30 in India):

    cd /home/YOUR-USERNAME/qrafted && python3 tools/send_reminders.py

## Updating to a new version

    cd ~/qrafted && git pull

then **Reload** on the Web tab.

## What to know about the free plan
- **Gemini:** free accounts may only reach an approved list of websites. If reading files with Gemini fails with a
  "403" or "proxy" error, ask PythonAnywhere to allow `generativelanguage.googleapis.com` (help page "Requesting
  allowlist additions", with the link https://ai.google.dev/gemini-api/docs), or upgrade the account (paid accounts
  reach any site).
- **No LibreOffice:** Word files with MathType or ChemDraw objects cannot be converted there. Teachers should open the
  Word file and **Save as PDF**, then upload the PDF: Gemini reads it with its equations. Typed Word files without such
  objects work as they are.
- **Keep it alive:** a free web app stops after 3 months unless you press "Run until 3 months from today" on the
  Web tab. 512 MB of disk is plenty for a pilot.
- **Backups:** download a copy now and then: in a Bash console run `python3 tools/backup.py`, then download the file
  from the Files tab (folder `backups`).
