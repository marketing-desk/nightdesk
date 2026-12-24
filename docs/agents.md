# The agents

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="agents-dark.svg">
  <img src="agents-light.svg" alt="You sit at the top. Plain code runs every step. The Writer, Critic and Fact checker plan the week; the Director, Checker and Cover picker make each post; code puts it on hold at Zernio; you approve it there; code collects its results and feeds them back to the Writer.">
</picture>

Blue boxes are agents, black boxes are you, and outlined boxes are plain code or outside tools.

No agent is in charge. Code runs the steps in order and hands each agent its work. Agents never talk to each other: one agent's answer reaches the next only through code, and the SQLite database is the only memory between runs.

| Agent | Job | Instructions in use | Model setting |
|---|---|---|---|
| Writer | Drafts a week of posts for one show | `prompts/planner` v7 | `planner` |
| Critic | Refuses weak, copied or unsupported drafts; never sees the writer's reasons | `prompts/critic` v3 | `critic` |
| Fact checker | Searches the web for every claim a draft states as fact; refuses a wrong or unsupported one | `prompts/facts` v2 | `facts`, else `critic` |
| Director | Turns a kept draft into exact shot and clip instructions | `prompts/director` v2 | `planner` |
| Checker | Looks at every picture and at frames from every clip for signs of AI | `prompts/checker` v3 | `critic` |
| Cover picker | Chooses the frame a video's cover is made from | `prompts/cover` v1 | `critic` |
| Grader | Training only: scores drafts from 1 to 5 | `prompts/judge` v1, your `evals/judge.md` | `judge` |
| Picker | Training only: says which of two posts would do better | `prompts/picker` v1 | `judge` |
| Rewriter | Training only: suggests new instructions, kept only if they score higher | `evals/climber.md` | `climber` |
| Idea writer | Switched off (`plan.candidates: 1`): four ideas a slot did not beat the writer alone | `prompts/ideator` v2 | `planner` |

Every agent runs on Claude Fable 5.2 (`claude-fable-5-2`), set per account file under `models`. Pictures come from ChatGPT image generation and video from Seedance 2.6 through Higgsfield; neither is an agent.

When an agent, its version or the order changes, update this table and `docs/agents.py`, then run `python3 docs/agents.py`.

## From trend to finished draft

1. **Slots.** Code gives each post of the week a pillar, a time and a brand flag (`schedule.py`). Each pillar earns its share with every post and spends 1 when picked, so over the weeks a 10% pillar gets exactly 10%.
2. **Writer.** One model call per show writes a draft for each slot from the pillar, the day it posts and the [themes](accounts.md#trends) that are working (`planner.py`).
3. **Code rules.** `checks.py` refuses a draft for things code can decide: an AI disclosure, a presenter claiming an experience or a purchase of her own, an invented user count, the brand named when it should not be, a clip too long or too fast to say.
4. **Critic.** A second model call, which never sees the writer's reasons, refuses drafts for the rest: a copied example, an invented quote, a product claim the brand facts do not back, a weak hook, bad timing.
5. **Fact check.** A third model call, with web search as its only tool, lists what the draft states as true (rules, deadlines, prices, laws, dates) and looks each one up. Opinions and made-up situations are not claims. Code does not take the model's word for it: a claim is supported only if the page it names was really among the search results, and days of the week are worked out from the calendar. The page is kept with the post (`facts.py`).
6. **Rewrites.** A refused draft goes back to the writer with the reasons, twice at most. After that the slot is left empty and noted.
7. **Outbox.** Every kept post becomes a readable file in `outbox/<set>/<week>/`, with where it stands.

Rules enforced in code and covered by tests:

- An idea is used once, on any show. Two tests: half the words in common, or three quarters of the shorter hook.
- At most one post in five on a themed show names the brand.
- No two of our posts within an hour, across every account.
- A week is planned once; running `plan` again changes nothing.
- Every post is on hold at Zernio until a person approves it, and what they see there cannot change afterwards.
- Nothing is made, paid for or sent from a post whose facts were not checked or did not check out.
- An account in trouble pauses itself, and only a person starts it again ([Automatic stops](daily-run.md#automatic-stops)).
- No pillar above 40% or below 10%, no move of more than 10 points in one review, 20% of posts kept for trials when there is one.
