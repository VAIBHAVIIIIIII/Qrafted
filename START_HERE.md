# Start here: run Qrafted on your computer

## 1. One time: install Python
Download Python 3 from https://www.python.org/downloads/ and install it.
On Windows, tick **"Add Python to PATH"** on the first screen of the installer.

## 2. Get the code
On GitHub open the repository, then **Code > Download ZIP** and unzip it (or `git clone` it).

## 3. Start it
- **Windows:** double-click `start.bat`
- **Mac:** double-click `start.command` (or in Terminal: `python3 start.py`)
- **Linux:** `python3 start.py`

The browser opens http://127.0.0.1:8000 by itself. Sign in with:

| Who | Username | Password |
|---|---|---|
| Head admin | `admin` | `admin-pass-1` |
| Sample staff | `phys.a`, `maths.a`, `phys.b` | `demo-pass-1` |

Keep the black window open while you use the app. Close it to stop. Run `start.bat` again any time.

## 4. Gemini key
After the first start there is a file called `.env` in the folder. Open it with Notepad (Windows) or TextEdit (Mac):

    GEMINI_API_KEY=paste-your-key-here

Save it, close the black window, and start again. (Make a key at https://aistudio.google.com/apikey)

## 5. Logo
Each institute's admin uploads its own logo under Admin, Printing. The sign-in page, the top bar and the student
test screen then show it; until then the Qrafted logo shows.

## 6. Check Gemini's accuracy
Make a CSV (Excel > Save As > CSV) with these columns:

    subject,question,topic,difficulty
    physics,"A ball is thrown up at 20 m/s. Find the maximum height.",Motion in a plane,easy

`topic` must be a topic name from the files in the `syllabus` folder. Then open a terminal in the folder and run:

    python tools/eval_tagging.py --file my_questions.csv

(on Mac/Linux: `python3 ...`). It prints how often the topic and difficulty were tagged right.

## "Wrong username or password"
Your `data` folder may come from an earlier run with other passwords. Set them again (the app may stay open):

    python3 tools/reset_password.py                       # lists the usernames
    python3 tools/reset_password.py admin admin-pass-1
    python3 tools/reset_password.py phys.a demo-pass-1

## A pilot for others (no server, no card)
Run the app on your computer and share it with a free Cloudflare quick tunnel (no account, no credit card):

    # once (Ubuntu/Debian):
    wget https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb
    sudo dpkg -i cloudflared-linux-amd64.deb
    # every time:
    python3 start.py --share

It prints a link like `https://something.trycloudflare.com`: send it to the teachers. It works while your computer is
on, awake and the window is open, and the link changes each time you start. Fine for a few days of trying it; for real
use, move to a server (docs/DEPLOY.md). Before sharing, change the admin password (Account) and delete or re-password
the sample staff.

## Hosting a pilot without your laptop
Follow docs/PYTHONANYWHERE.md: free, no credit card, the app stays online at https://<you>.pythonanywhere.com.

## Starting over
Close the app and delete the `data` folder: the next start creates the demo institute again, with the sample staff and
practice questions (delete those staff under Admin, People before real use).
