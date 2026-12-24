# The daily run

`desk daily` does the whole day's work (`daily.py`). A timer starts it at 05:30 New York time. In order:

1. Read back answers and numbers from Zernio.
2. Pause any account that is in trouble ([Automatic stops](#automatic-stops)).
3. Give a finished post whose time went by unanswered a new time: the same hour, on the first day its account has nothing.
4. Every two weeks, once there are two weeks of results: move the pillar shares.
5. From Thursday (`daily.plan_from`): write next week's posts, if they are not written yet.
6. Look up the facts of any kept post still unchecked. A wrong one is corrected by the writer, or turned down. If its pictures or video are already made, it is held for a person: `desk facts --post N --accept` lets it go ahead.
7. Make pictures and video for the next 7 days (`daily.make_days`).
8. Put finished posts on hold at Zernio.

It sleeps until there is a Zernio key and a show's first account is connected, and works only on shows that are connected, so nothing is written or made for accounts that do not exist.

Limits:

- **Video** stays inside `daily.video_credits_per_week`, counted from Monday the moment a clip is ordered. At 0 the daily run makes no video. A video that was paid for and still failed its checks is left for a person; it is never paid for again by itself.
- **Pictures** that fail their checks on two days are left for a person.
- If a post has waited more than 10 days for an answer, nothing new is written or made until it gets one.
- One step failing does not stop the others. `desk status` shows the last run and anything that went wrong; `journalctl --user -u nightdesk-daily` has every run.

### Automatic stops

An account is paused when either of these is true (`stops.py`):

- Its last 2 posts did not go live.
- Each of its last 3 posts had under 30% of its normal views. Normal is the median of the 8 to 20 posts before them, and every post is measured after 3 days, so a new post is not compared with one that had a month to grow.

A paused account gets nothing new. If it is its show's first account, nothing is written or made for that show either; other shows carry on. Posts already approved at Zernio are left alone. `desk resume` starts it again, and what happened before then is not counted twice.

The 30% rule was tried on the real posts of 130 accounts (mostly YouTube, 13 TikTok, 12 Instagram, no Pinterest). It would have paused an account about once in 100 posts. Comparing averages instead would have paused one about 6 times in 100, because one hit lifts the average for weeks.

**Alerts.** One is raised, once, when an account pauses itself, when a connected account loses its connection, when a step of the daily run fails, and when posts have waited over 10 days for an answer. It closes by itself when the problem is over. Open alerts are the first thing in `desk status` and are in each day's report. New ones are emailed through Resend, all in one email per run (`mail.py`, `alerts` in the account file). The email can only go to `ALERT_EMAIL_TO` in this folder's `.env`; `RESEND_API_KEY` is read from `.env` or from `alerts.key_file`. If sending fails it is tried again on the next run. Only `desk daily` can send: tests and trial runs are never given the sender. If the machine it runs on is off, nothing runs and no alert comes.

**Where it lives.** The live copy sits on one machine, in `~/Developer/github/nightdesk`, because the database can only have one home. The database names its machine (`home` in the `state` table), and `desk` refuses to work on any other copy. To bring new code there: `git pull`.

To install the timer: name your account file in `deploy/nightdesk-daily.service`, copy the two files in `deploy/` to `~/.config/systemd/user/`, then `systemctl --user daemon-reload && systemctl --user enable --now nightdesk-daily.timer`. To stop it: `systemctl --user disable --now nightdesk-daily.timer`.
