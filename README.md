# Kolektywnie — Plan tygodnia

Use Python 3.12. On Uberspace 7 unzip the archive in your home directory, outside the web root.

    cd ~/plan
    umask 077
    python3.12 -m venv .venv
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -r requirements.txt
    .venv/bin/python -m unittest -v
    touch .env
    chmod 600 .env
    nano .env

Put these two lines in .env, replacing both values. Use a long random ASCII password. Copy the secret address in iCal format from Google Calendar settings → your calendar → Integrate calendar. Keep the quotes.

    export ICAL_URL='https://calendar.google.com/calendar/ical/REPLACE-WITH-FULL-PATH'
    export PLAN_PASSWORD='REPLACE-WITH-RANDOM-PASSWORD'

For local use run from the project directory in a shell with the virtual environment installed.

    . ./.env
    .venv/bin/uvicorn app:app

Open http://127.0.0.1:8000 and sign in as **plan** with your chosen password.

## Uberspace 7

From ~/plan run the following to create a Supervisor service. Choose another unused port in both places if 8765 is taken.

    cat > ~/etc/services.d/kolektywnie.ini <<EOF_SERVICE
    [program:kolektywnie]
    directory=$HOME/plan
    command=/bin/bash $HOME/plan/start.sh
    autostart=true
    autorestart=true
    EOF_SERVICE
    supervisorctl reread
    supervisorctl update
    supervisorctl status kolektywnie

The following command routes the account root to this app. If hosting an existing site, use a dedicated configured domain in place of / (for example plan.example.org/). Check existing routes first.

    uberspace web backend list
    uberspace web backend set / --http --port 8765

Visit the HTTPS address and log in as **plan**. Only share credentials with trusted editors. Restart with `supervisorctl restart kolektywnie` after configuration changes. Keep .env private and back up plan.sqlite. Never enable HTTP client debug logging with a real feed.

## Data

The dropdown offers last week, next week (default), and the following two weeks in Europe/Warsaw. Each selection and successful edit reloads the feed. A failed download shows a retry button. Google feed updates may lag.

GET /week?monday=YYYY-MM-DD returns build_week() as JSON. Reuse this dictionary for additional sections. ISO dates map to label and events. Imported entries have id, name, source, time, start, end and all_day. Local entries have id, name, source and time. Timed entries also have start, end and all_day. A multi-day occurrence appears on every affected date with its time on the first day. End dates are exclusive.

All editors share SQLite changes. Removing an imported occurrence hides it across its days in the selected week using its UID and recurrence identity. Other occurrences remain visible. Local additions are deleted permanently on removal. No writes go to Google. No automatic pruning or undo. Use a separate database if switching calendars.

Each event has three colored radio buttons. The selected color has a dark ring. The publication text uses 🟢 zajęcia bezpłatne, 🟠 zajęcia płatne or 🟡 grupa zamknięta. Existing title rules supply the default until an editor chooses a category. Choices are shared and saved in plan.sqlite for the selected week and occurrence. Changing a category updates all days of that occurrence in the displayed week without downloading the feed again.

Reset requires confirmation. It fetches the latest calendar first, then clears the selected week's local additions, removals and category choices for all editors. Other weeks and Google Calendar stay unchanged. Reload the page after deploying so the browser sends the selected Monday with removal requests.

When adding an entry, use Od and Do for optional 24-hour times (HH:MM). Leave both blank for an untimed entry or enter just Od for a start time. Do must be later on the same day. Untimed entries appear first, followed by local and imported events together in start-time order.
