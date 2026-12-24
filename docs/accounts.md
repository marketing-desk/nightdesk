# Account sets

One YAML file per account set in `accounts/`, on any subject. It names who the posts are for (`audience`), the shows, their accounts, weekly slots and starting pillar shares.

Only that is required; `examples/houseplants.yaml` is the smallest one that works, and `tests/account.yaml` uses every setting. Optional: `brand` with `brand_facts` (without them no post names a product), `site` (without it pins carry no link), and trend data ([below](#trends)).

After `init`, pillar shares live in the database, and only `review` moves them.

| Setting | What it does |
|---|---|
| `audience` | Who the posts are for, in a sentence. Required. |
| `shows` | One entry per account theme: title, voice, accounts, weekly slots and pillars. Required. |
| `pillars` | The show's topics, each with a starting share of the posts. Together they add up to 1. |
| `follow` | Copies a post to a second platform, a set number of days later. |
| `presenter` | Who appears in talking clips: portrait, looks, voice and room. Needed only for video. |
| `brand`, `brand_facts` | A product to name now and then, and the only things that may be said about it. |
| `trend` | Where to read [themes](#trends) from. |
| `produce` | Which machine makes the pictures and video, how many at once, and the video spending cap. |
| `daily` | When the week is written, how far ahead posts are made, and the weekly video budget. |
| `alerts` | Where alert emails come from. |
| `models` | Which Claude model each agent uses. |

## Trends

Nightdesk does not collect trend data. It reads a file of themes: what several accounts in your subject have had hits with, each with a few example posts. Without one, the writer works with no outside examples, and your own results alone move the mix.

    uv run desk signals accounts/<file>.yaml --from themes.json

`tests/themes.json` shows the format. A pillar lists the theme numbers it covers under `themes`, and `never_themes` lists the ones to leave alone. A strong theme that no pillar covers can be given a trial.

The `trend` setting reads the same themes from trend-engine, a separate tool that is not public yet. With it, the brand, its facts and the audience can come from trend-engine's file for the subject.
