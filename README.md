# Backdate

Is this bug report real, and is it your bug or did something under you change?

Paste an issue from a Python project. Backdate reproduces it in a sandbox, finds the upstream release that may be behind it, and runs the same script before and after that release. If one release turns the error on and off, it says so and shows both runs.

Live: https://backdate-six.vercel.app

Built for Hack the New Year 2027, track 3, "Works on My Machine". First working version on 30 December 2026.

## How it works

| Step | File | What happens |
|---|---|---|
| Read | `backdate/read.py` | A model pulls facts from the report. A fact is dropped unless its quote is in the report word for word. Comments are never read, because they often contain the answer |
| Reproduce | `backdate/script.py` | Code first tries the simplest scripts: import the package, run its command with `--help`. Then two models each write a script, up to 3 rounds. Each round sees the logs of the last |
| Find what changed | `backdate/scout.py` | Tavily searches for the error and for release notes. A suspect release is kept only if PyPI lists it and its quote is on a page Tavily returned |
| Test before and after | `backdate/check.py`, `backdate/runner.py` | The same script runs with the suspect release and the one before it. Everything else stays as it was on the day of the report. A pair that shows a cause is run again among older packages. The script also runs once with the newest version of everything |
| Search by date | `backdate/hunt.py` | Only if no release was shown to be the cause. Installs every dependency as it was on earlier dates and closes in on the release that brought the error |
| Judge | `backdate/judge.py` | Plain code decides the verdict from the saved runs. No model is involved |

You can also paste a report that is not on GitHub, correct what was read, or run your own script through the same checks.

## Verdicts

- **Caused by upstream release**: the reported error appears with the new release and the script passes with the previous one.
- **Reproduced, not caused by the releases tested**: the error also appears with older dependencies, or there are none.
- **Not reproduced here**: this never means the report is wrong.
- **Need one detail**: the report has no error message or no package we can identify.
- **Inconclusive**: the runs do not agree or could not finish, so no cause is named.

## Safety

- Every run gets its own throwaway Vercel Sandbox with no keys in it. During install it can reach only PyPI and the hosts that serve Python itself. The network is off before the script starts.
- Issue text and web pages go to models marked as data. The models have no tools.
- The browser carries signed state between steps, so nobody can submit made-up runs. Your own script goes through the same sandbox and the same rules as ours.
- An error counts only if its traceback goes through the reported package, or if the script uses no other package. A script that raises the error itself is refused.
- Nothing is posted to GitHub.

## Known limits

- Python packages only, and only bugs that do not need a real server, a screen or a compiler.
- "Matches" means the same exception and message, or the same wrong output line. A different bug with the same message would fool it.
- If two releases must change together to cause a bug, it will say "Inconclusive".
- Python 3.7 and older cannot be installed any more, so 3.8 is used and the report says so.
- "Not caused by the releases tested" covers the dates shown on the card, not all of history.

## Run it

```
uv venv -p 3.12 && uv pip install -r requirements.txt uvicorn pytest
cp .env.example .env      # fill in the values
vercel link && vercel env pull .env.local   # sandbox access
.venv/bin/uvicorn main:app
.venv/bin/python -m pytest
```

## Evaluation

40 real issues whose cause comes from the maintainers' own fix or statement were collected and split by hash before any was run: 13 for development, 27 held out. Results of the held-out run, with every miss, are at `/results` on the live site and in `evals/results/`.

EVALTABLE

Limits of this set: it is small, and most reports already name the release that broke them. That makes it a fair test of proving a cause and a weak test of discovering one.

```
.venv/bin/python evals/run.py test full no-tavily baseline   # needs keys and sandbox access
```

## Choosing the model

`z-ai/glm-5.3-flash` runs every step, and `thinkingmachines/inkling-2-small` writes scripts beside it, because the two fail on different issues. Five models wrote scripts for 8 real issues, twice each, through OpenRouter on 30 December 2026:

| Model | Solved | Cost per solved issue | 95th percentile reply |
|---|---|---|---|
| inkling-2-small | 16 of 16 | $0.0006 | 2.2 s |
| glm-5.3-flash | 15 of 16 | $0.0003 | 7.6 s |
| deepseek-v4.1-flash-1214 | 15 of 16 | $0.0007 | 29.8 s |
| glm-5.4 | 15 of 16 | $0.0024 | 3.7 s |
| deepseek-v4.1-flash-1017 | 14 of 16 | $0.0016 | 77.7 s |

The rule was set beforehand: drop models that miss a bar, keep those within one solved issue of the best, take the cheapest. Eight issues are too few to rank close results. The prompts changed after this run. Raw results are in `evals/results/`.

Models are set in `.env`; any provider with an OpenAI-style API works. `evals/bench_models.py` compares them on real issues.
