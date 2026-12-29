# Mevrik active users dashboard

Shows the active users of each Mevrik app. Data loads when you press **Fetch now** or on a schedule.
Needs Python 3.9 or newer and nothing else.

    python3 server.py          # real data
    python3 server.py --demo   # made-up data, no API key needed

Open http://localhost:8765, then **Connection settings**, and paste the API keys.
The main server and the WhatsApp server can have different keys.

## Settings

Everything in the dashboard is saved to `config.json`, which only your user account can read. You can
also edit the file while the server is stopped.

| Setting | Meaning |
|---|---|
| `port` | Dashboard port (restart needed) |
| `timeout_seconds` | How long to wait for each app |
| `servers.*.base_url`, `servers.*.api_key` | Address and key of each Mevrik server |
| `apps` | Apps to fetch |
| `schedule` | `mode` is `off`, `interval` or `daily`. Days run from 0 (Monday) to 6 (Sunday) |

To keep keys out of the file, set `MEVRIK_MAIN_API_KEY` and `MEVRIK_WHATSAPP_API_KEY` instead.

## User counts API

`GET http://localhost:8765/api/v1/mevrik/active-users` returns, for each of the six apps and overall:
`in_service`, `on_break`, `total` (every status except `agent_offline`; users with no status are not counted) and `all_users` (everyone).
`statuses` gives the number of users in each status, including `agent_offline`.
Add `?app_id=` for one app, with the same values as the Excel export.

It reports the last data fetched and does not fetch by itself, so turn on a schedule to keep it current.
`fetched` shows how old the data is and `error` is the app's last failure. Counts are `null` if there is no data.
It only accepts requests from this computer.

## Excel export

`GET http://localhost:8765/api/v1/mevrik/active-user-export` downloads users in every status except logged out (`agent_offline`),
with the columns Username, Status and App. A user in several apps has one row for each.
Add `?app_id=` for one app: `1` Live Chat, `2` Social Media, `3` Chatbot, `4` Email, `17` Signline, `whatsapp` WhatsApp.
A second sheet, Summary, counts the users of each app in each status.
`api_id` and the spelling `mervik` also work. It uses the last data fetched.

## Good to know

- The schedule runs in `server.py`, not in the browser. The browser can be closed, but the server must be running.
  Set times missed while it was off are skipped; an overdue repeat runs at startup.
- All times are Bangladesh time.
- A user who is in several apps is counted once in the headline and table. Task counts cover every app on the
  user's server, because that is what the API reports.
- If an app fails, its last good data stays on screen, marked with its age.
- The dashboard has no login, so it only accepts connections from this computer.

Tests: `python3 -m unittest`
