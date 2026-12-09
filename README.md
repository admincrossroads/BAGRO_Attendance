# B-Agro Attendance

A Telegram bot reads the `መግቢያ` (check-in) and `መውጫ` (check-out) messages in the team group and logs them. A web dashboard then shows:

- **Daily:** who is in, at lunch, gone for the day, or not in yet, plus check-in, lunch, check-out, hours worked and late arrivals.
- **Monthly:** days present, total and average hours, average check-in time, late days, a day-by-day grid, and a CSV download that opens in Excel.
- **Per member:** each day of the month.
- **Message log:** every message the bot counted, for checking.

## How messages are read

| Message | Meaning |
|---|---|
| `መግቢያ` | Check-in at the time the message was sent |
| `መውጫ` | Check-out at the time the message was sent |
| `መውጫ 4:45` | Check-out at 4:45, for a late report. The bot picks the reading of the time closest to when the message was sent, so 4:45 PM, and Ethiopian-clock times like `መግቢያ 2:00` (8:00 AM) both work. |

- Lunch uses the same words. A check-out between `LUNCH_WINDOW_START` and `LUNCH_WINDOW_END` (default 11:00–14:30) followed by a check-in counts as lunch and isn't counted in hours worked.
- If someone sends check-in twice, only the first counts. If someone sends check-out twice, the later one counts.
- If someone edits a message, the record updates. If they edit it so it's no longer a check-in or check-out, the record is removed.
- Members are tracked by Telegram ID, so changing a display name doesn't split their history.

## Setup

### 1. Create the bot
1. In Telegram, message **@BotFather** and send `/newbot`. Copy the **token** it gives you.
2. Send `/setprivacy`, pick your bot, then choose **Disable**. Without this the bot can't see ordinary group messages.
3. Add the bot to the attendance group.

### 2. Database (Neon)
Render's free web services have no permanent disk, so the data lives in a Neon Postgres database. It's already linked: `neon.ts` and `.neon` point at the project, and `neon deploy` writes two connection strings into `.env`:
- `DATABASE_URL`: the **pooled** URL (host contains `-pooler`), used for all normal queries.
- `DATABASE_URL_UNPOOLED`: the **direct** URL, used only to create the tables on startup.

Copy both values from `.env` into Render. The database is in AWS US East (Ohio), so `render.yaml` puts the web service in Render's Ohio region too.

> `.env` points at the **production** database, so running the app locally writes real records. For experiments, create a throwaway branch with `neon checkout dev --create` first.

### 3. Deploy on Render
1. Push this folder to a GitHub repository.
2. In Render, go to **New + → Blueprint** and choose the repository. It reads `render.yaml`.
3. Fill in `BOT_TOKEN`, `DATABASE_URL`, `DATABASE_URL_UNPOOLED` and `DASHBOARD_PASSWORD`.
4. Once it's deployed, open `https://<your-service>.onrender.com` and log in as `admin` with your password.

On startup the service registers itself with Telegram as a webhook, so there's nothing else to configure. Send `መግቢያ` in the group and it shows up on the dashboard.

> On the free plan the service sleeps after 15 minutes of no traffic. A new Telegram message wakes it, and Telegram retries delivery until it succeeds, so no check-ins are lost. The first dashboard load after it has been asleep can take up to about a minute.

### 4. Optional: import older messages
The bot only sees messages sent after it joined the group. To load earlier history:
1. In **Telegram Desktop**, open the group, then **⋮ → Export chat history**. Untick media and choose format **JSON**.
2. On your computer, with `DATABASE_URL` set to the production database, run:
   ```
   python -m scripts.import_export "C:\path\to\result.json"
   ```
   It's safe to run more than once; messages already stored are skipped.

## Settings (environment variables)

| Variable | Default | |
|---|---|---|
| `BOT_TOKEN` | | From @BotFather |
| `DATABASE_URL` | `sqlite:///attendance.db` | Neon pooled URL in production |
| `DATABASE_URL_UNPOOLED` | | Neon direct URL, used to create tables |
| `DASHBOARD_USER` / `DASHBOARD_PASSWORD` | `admin` / *(none)* | Dashboard login. The dashboard stays locked until a password is set. |
| `WORK_START` | `08:30` | Check-ins after this time (plus `LATE_GRACE_MINUTES`) count as late |
| `LUNCH_WINDOW_START` / `LUNCH_WINDOW_END` | `11:00` / `14:30` | Check-outs in this window count as lunch |
| `ALLOWED_CHAT_IDS` | *(any)* | Only log this group. The group's ID is printed in the Render logs. |
| `EXTRA_CHECKIN_WORDS` / `EXTRA_CHECKOUT_WORDS` | | Extra spellings, separated by commas |

## Run locally
```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt pytest
copy .env.example .env      # then set DASHBOARD_PASSWORD
uvicorn app.main:app --reload
pytest
```
Locally there's no public URL, so Telegram can't reach the bot. You can still open the dashboard and run the tests and the import.
