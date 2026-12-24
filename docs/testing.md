# Testing the agents

Every agent's instructions are a numbered file in `nightdesk/prompts/<agent>/`, and `CURRENT` names the one in use. Before new instructions are used, they are scored against the old ones on fixed cases.

    uv run desk eval critic accounts/<file>.yaml --split all     # dev, holdout or all
    uv run desk climb critic accounts/<file>.yaml --rounds 2
    uv run desk duel accounts/<file>.yaml <result a> <result b>  # two saved planner results, slot by slot

`uv run pytest` is separate: it tests the code, asks no model and needs none of the files below.

## Bring your own cases

The cases have to be about your subject, so none come with this repo. Without them `desk eval` names the file it is missing. They go in `evals/`. All but `scenarios.json` are lists, and every case has an `id` and a `split`: `dev`, or `holdout` for the ones kept back.

| Agent | File | Each case |
|---|---|---|
| Writer | `scenarios.json`, `judge.md` | A fixed week of slots. The drafts are marked by the rubric in `judge.md` |
| Critic | `critic_cases.json`, and the themes in `scenarios.json` | A `draft` with its `show`, `pillar`, `format` and `brand`, the right answer in `expect` (`pass` or `fail`) and the `rule` a bad one breaks |
| Fact checker | `fact_cases.json` | A `draft`, `expect`, and `why` |
| Checker | `checker_cases.json` | A `picture`, the `platform`, what was `meant` to be in it, whether room was left for words (`calm`), `expect` and `why` |
| Director | `director_cases.json` | A kept `draft` with its `show`, `platform`, `format` and `pillar`, and whether it needs colour `swatches` |
| Grader and picker | `real_cases.json` | Two real posts from one account, `A` and `B`, described without numbers, and which one was the `hit`. The `id` is the hit's own id, `~`, then the other's. Also the `account` and `hit_times_normal`, the hit's views over the account's usual |

`scenarios.json` is one object: `themes` (a [themes file](accounts.md#trends) inside `evals/`), `subject`, `show_about`, and `weeks`, each with an `id`, `split`, `show`, `earlier_weeks`, `first_slot` and `slots`.

`judge.md` must ask for `fatal`, `fatal_reason` and `note`, and a mark from 1 to 5 for `stop`, `respond`, `fits`, `fresh`, `filmable` and `voice`.

## How scores are kept fair

- **Both kinds of mistake count the same.** The critic, fact checker and checker are scored on the average of "bad ones stopped" and "good ones passed", so an agent that refuses everything scores 0.5.
- **A rewrite has to win twice.** `desk climb` asks a model to rewrite the instructions from the worst cases. The rewrite is kept only if it beats the old one on the dev cases and is not worse on the held-back ones.
- **The writer is judged on two numbers.** Its total is mostly luck, because a draft that breaks a counting rule scores 0 and how many do changes from run to run. So either the drafts that pass must be clearly better with no more failures, or there must be clearly fewer failures with drafts as good.
- **Graders are checked against real results.** The grader and the picker are models too, so they are scored on real pairs of posts whose outcome is known. A coin toss is 0.5.

## What we found

On 77 pairs of real videos from one subject, the picker named the hit 74 to 77% of the time and the grader 67 to 70%. Good enough to compare two versions of the instructions, not to predict views.

Asking for four ideas a slot and choosing the best was no better than the writer working alone, for about five times the model calls. It is built (`plan.candidates`) and switched off. The idea writer, grader and picker it uses were written for wedding accounts, so change their instructions before switching it on for another subject.

The instructions in daily use name no subject, but they were tuned on that one. On others they have only been tried once, on the example account.
