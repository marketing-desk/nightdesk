<img src="docs/img/banner.jpg" alt="Nightdesk. Plans, writes and makes your social posts. You approve every one." width="100%">

Nightdesk runs social accounts on any subject. Each week it reads what is working right now, writes the posts, looks up every fact in them, and makes the pictures and video. Finished posts wait on hold until you approve them.

**[Quick start](#quick-start)** · **[How it works](#how-it-works)** · **[What the code guarantees](#what-the-code-guarantees)** · **[Guides](#guides)**

## A post it made

<p>
  <img src="docs/img/example/1.jpg" alt="Slide 1: New kitten, toxic plant: high shelf or it goes?" width="32%">
  <img src="docs/img/example/2.jpg" alt="Slide 2: Out of reach only works until the kitten learns to climb." width="32%">
  <img src="docs/img/example/3.jpg" alt="Slide 3: And leaves fall. The floor is never out of reach." width="32%">
  <img src="docs/img/example/4.jpg" alt="Slide 4: A closed room works until somebody leaves the door open once." width="32%">
  <img src="docs/img/example/5.jpg" alt="Slide 5: I'd rehome it. A friend with no pets gets a free plant." width="32%">
  <img src="docs/img/example/6.jpg" alt="Slide 6: Overcautious, or the obvious call?" width="32%">
</p>

This came from [`examples/houseplants.yaml`](examples/houseplants.yaml), an account described in about 30 lines: who it is for, one show and two topics. Nightdesk chose the situation, wrote the six slides, made each photo and set the words. The caption it wrote:

> Out of reach is a theory, and kittens test theories. I'd give the plant away. Not sure if yours is toxic to cats? Ask your vet before you decide.

## Where it posts

| | Posts to | What it can post |
|:-:|---|---|
| <img src="docs/img/tiktok.svg" alt="" height="28"> | TikTok | Videos and photo sets |
| <img src="docs/img/instagram.svg" alt="" height="28"> | Instagram | Videos and photo sets |
| <img src="docs/img/youtube.svg" alt="" height="24"> | YouTube | Videos, as Shorts |
| <img src="docs/img/pinterest.png" alt="" height="28"> | Pinterest | Pins that link to your site |

A post made for one platform can follow on another a day or more later.

## Quick start

You need [uv](https://docs.astral.sh/uv/) and Claude Code, signed in.

```bash
uv sync
uv run desk init examples/houseplants.yaml        # create the account's database
uv run desk signals examples/houseplants.yaml     # read what is working; empty for this example
uv run desk plan examples/houseplants.yaml        # write and check next week's posts
uv run desk calendar examples/houseplants.yaml    # see the week
```

The posts are in `outbox/houseplants/`, one readable file each. Nothing has been sent, and nothing can be until you connect an account.

To go further, copy the example to `accounts/`, make it yours, then add:

| For | You need | Guide |
|---|---|---|
| Pictures | Codex, signed in with ChatGPT | [Pictures and video](docs/media.md) |
| Video | A Higgsfield account and a presenter | [Pictures and video](docs/media.md) |
| Posting | A Zernio account with your social accounts connected | [Posting](docs/posting.md) |
| Running every day | Any machine that stays on | [The daily run](docs/daily-run.md) |
| Trends | A file of themes that are working in your subject | [Account files](docs/accounts.md#trends) |

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/agents-dark.svg">
  <img src="docs/agents-light.svg" alt="You sit at the top. Plain code runs every step. The Writer, Critic and Fact checker plan the week; the Director, Checker and Cover picker make each post; code puts it on hold at Zernio; you approve it there; code collects its results and feeds them back to the Writer." width="100%">
</picture>

Six agents do the weekly work, and plain code is in charge of all of them. It hands each agent one job, checks what comes back and keeps the only memory. The agents never talk to each other. [What each one does](docs/agents.md).

## What the code guarantees

These are enforced in code and tested, not only asked for in a prompt.

- **Nothing goes out without your yes.** Every post waits on hold, and what you approve cannot change afterwards.
- **Facts are looked up.** Each claim needs a source that was really found. A post with a wrong or unsupported one is never made or sent.
- **An idea is used once**, on any of your accounts.
- **Video has a spending cap**, for each post and for each week, with retries included.
- **An account in trouble pauses itself** when posts fail to go out or views collapse, emails you, and waits for you to start it again.

## Guides

| Guide | Covers |
|---|---|
| [Account files](docs/accounts.md) | Describing an account: audience, shows, topics and times |
| [The agents](docs/agents.md) | Who does what, and the path from trend to finished draft |
| [Pictures and video](docs/media.md) | How a draft becomes finished media, and what it costs |
| [Posting](docs/posting.md) | Approval, scheduling and results |
| [The daily run](docs/daily-run.md) | What happens each morning, limits, automatic stops and alerts |
| [Testing the agents](docs/testing.md) | How instructions are scored before they are used |

## Status

Alpha. Planning, fact checking, pictures and video work today. Posting is built and tested against a stand-in for Zernio, and has not yet posted to a live account.

## Licence

Free for any noncommercial use, under the [PolyForm Noncommercial License 1.0.0](LICENSE.md). Running a business's accounts with it is commercial use. For that, [open an issue](https://github.com/marketing-desk/nightdesk/issues) and ask.
