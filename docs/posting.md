# Posting

Posts go out through [Zernio](https://zernio.com). `zernio.py` is the only file that knows its addresses and field names; `publisher.py` holds the rules. No model runs here.

**To set up, once:** connect your TikTok, Instagram, YouTube and Pinterest accounts in Zernio, make an API key there, and put `ZERNIO_API_KEY=...` in `.env` in this folder (git ignores it), next to `ALERT_EMAIL_TO=...`. Then run `desk accounts`: every line should say `connected`.

**Approval happens at Zernio.** `desk publish --send` puts finished posts there up to 6 days ahead, each one on hold (`requiresApproval`). Zernio never publishes a post on hold. A person looks at the real video or pictures and caption there and approves it or turns it down; `desk results` reads the answer back.

- If Zernio ever answers with anything other than "on hold", the post is taken off again at once and reported.
- Nothing in the daily run can approve a post. Only `desk approve --post N`, typed by a person, sends a yes; it is there for when Zernio's page is not at hand.
- A post approved after its time goes out within a couple of minutes. That is how Zernio works.
- Turning down a TikTok post also withdraws its Instagram copy, unless that copy was already approved.
- A post that is turned down, corrected at Zernio and scheduled there is followed again.

A post is not sent, and the reason is given, unless all of these are true: every file is finished and on disk; its facts checked out; its account is not paused; its time is at least 2 hours away; the connected account has the exact name in the account file; and Zernio's own check of the post against the platform's rules finds no error.

A post cannot go out twice: each has a fixed name at Zernio that is looked up first, and a repeated request returns the first answer. `desk publish --pull-back --post 7` takes one off again.

**No labels or disclaimers**: no post says it is AI-made or carries any other disclaimer, and the platforms' own AI switches are never set. The desk researches, makes and schedules; it does not judge a post against platform rules. The person who approves it at Zernio decides. Files are not altered to avoid a platform's detection. `checks.py` refuses such wording when a draft is written, and the publisher refuses it again before sending. TikTok's "promotional content" switch is not set either.

`desk results` also marks posts live, or reports why one failed, then stores the day's numbers for every post of the last 30 days. For a pin, `views` holds how often it was shown, because Pinterest reports no views.

Not done yet: visits and signups are not collected (pin links are already tagged with the post's number).

## What each platform gets

| Platform | Takes | Notes |
|---|---|---|
| TikTok | Videos and photo sets | |
| Instagram | Videos and photo sets | The video's cover picture is sent with it. |
| YouTube | Videos | They become Shorts: YouTube treats an upright video under 3 minutes as one. Photo sets are skipped. |
| Pinterest | Pins | Each pin goes to its topic's board, with a link when the account has a site. |
