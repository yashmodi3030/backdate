<img src="docs/logo.png" alt="Backdate" height="96">

# Backdate

Is this bug report real, and is it your bug or did something under you change?

Paste an issue from a Python project. Backdate reproduces it in a sandbox, finds the upstream release that may be behind it, and runs the same script before and after that release. If one release turns the error on and off, it says so and shows both runs.

Live: https://backdate-six.vercel.app

Built for Hack the New Year 2027, track 3, "Works on My Machine". First working version on 30 December 2026.

## How it works

| Step | File | What happens |
|---|---|---|
| Read | `backdate/read.py` | A model pulls facts from the report. A fact is dropped unless its quote is in the report word for word. Comments are never read, because they often contain the answer |
| Reproduce | `backdate/script.py` | Code first tries the simplest scripts: import the package, run its command with `--help`, or else run the code the reporter pasted, unchanged. Only if none of these shows the error do two models each write a script, up to 3 rounds. Each round sees the logs of the last |
| Find what changed | `backdate/scout.py` | Tavily searches for the error and for release notes. A suspect release is kept only if PyPI lists it and its quote is on a page Tavily returned |
| Test before and after | `backdate/check.py`, `backdate/runner.py` | The same script runs with the suspect release and the one before it. Everything else stays as it was on the day of the report. A pair that shows a cause is run again among older packages. The script also runs once with the newest version of everything |
| Search by date | `backdate/hunt.py` | Only if no release was shown to be the cause. Installs every dependency as it was on earlier dates and closes in on the release that brought the error |
| Judge | `backdate/judge.py` | Plain code decides the verdict from the saved runs. No model is involved |

You can also paste a report that is not on GitHub, correct what was read, or run your own script through the same checks.

## Tavily and Nebius

- **Tavily, live today.** It searches the web for the error, release notes and similar reports. That is how Backdate names suspect releases (`backdate/scout.py`).
- **Nebius, next.** Our Token Factory access is still waiting for approval, so today every model call goes through OpenRouter. This is the part Nebius replaces: the same three models (GLM-5.3-Flash, Inkling 2 Small, GLM-5.4) are listed on Token Factory, and every call goes through `backdate/llm.py`. The move is a change of the `LLM_*` settings in `.env.example`. Then we run the evaluation again.

## Verdicts

- **Caused by upstream release**: the reported error appears with the new release and the script passes with the previous one.
- **Reproduced, not caused by the releases tested**: the error also appears with older dependencies, or there are none.
- **Not reproduced here**: this never means the report is wrong.
- **Need one detail**: the report has no error message or no package we can identify.
- **Inconclusive**: the runs do not agree or could not finish, so no cause is named.

## Safety

- Every run gets its own throwaway E2B sandbox with no keys in it (without an `E2B_API_KEY`, a Vercel Sandbox). During install it can reach only PyPI and the hosts that serve Python itself. The network is off before the script starts.
- Issue text and web pages go to models marked as data. The models have no tools.
- The browser carries signed state between steps, so nobody can submit made-up runs. Your own script goes through the same sandbox and the same rules as ours.
- An error counts only if its traceback goes through the reported package, or if the script uses no other package. A script that raises the error itself, or imitates or changes the library the error is about, is refused.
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
.venv/bin/python evals/make_e2b_template.py   # once, builds the E2B image. Without an E2B key: vercel link && vercel env pull .env.local
.venv/bin/uvicorn main:app
.venv/bin/python -m pytest
```

## Evaluation

**1 January 2027, current version, on E2B:** 95 issues with a known cause. Backdate gave a verdict on 54 and was right on all 54. In the other 41 it could not prove a cause and said so.

| Set | Variant | Right | No answer | Wrong | First run, 30 and 31 December |
|---|---|---|---|---|---|
| Breakages from the last 15 months | without web search | 4 of 10 | 6 | 0 | 4 |
| Reports that do not name the release | without web search | 14 of 28 | 14 | 0 | 10 |
| First set | without web search | 18 of 27 | 9 | 0 | 16 |
| Development set | without web search | 10 of 13 | 3 | 0 | 7 |
| Crashes while importing | with Tavily | 14 of 21 | 7 | 0 | not run |

Read this with care:

- We had seen most of these issues and used earlier misses to improve the code. Only 16 of the last set were new to Backdate.
- "Right" in the table also counts six reports with no clear cause or a user mistake, where no release was blamed. The 54 of 54 leaves those out.
- In the first round that morning one answer was wrong (pyseekdb #312). The model's script had deleted a method from the library itself, so the "bug" was there with every version and the real cause was cleared. Scripts that change the library the error names are now refused. We replayed the rule over every saved script, ran the issues it can affect again, and kept the other runs. Two of the last set (S5 and S7, both without an answer) still have to be run again.
- Our free Tavily credits for December ran out, so four sets ran without web search and found releases by date.

On the last set, a model that only reads the report named the right package in 20 of 21. It knows famous breaking releases. It cannot show that it is right, and one false sentence can change its answer: with an innocent package blamed in 14 reports, it was wrong 4 times and Backdate 0 times (31 December, earlier version).

Every cause comes from the maintainers' own fix or statement, or from the release dates on PyPI. Every issue, with every miss, is at `/results` on the live site and in `evals/results/`. The first runs, each on code frozen beforehand, are there too.

Limits: the sets are small. The recent set has no bugs in the project's own code. In the misled set, only reports that Backdate had reproduced were used, and four of its 14 decoys were picked from runs of later code.

```
.venv/bin/python evals/run.py recent full baseline   # needs keys and sandbox access
```

## Choosing the model

`z-ai/glm-5.3-flash` runs every step, and `thinkingmachines/inkling-2-small` writes scripts beside it, because the two fail on different issues. `z-ai/glm-5.4` joins from the second round, for the reports the first two could not reproduce. Five models wrote scripts for 8 real issues, twice each, through OpenRouter on 30 December 2026:

| Model | Solved | Cost per solved issue | 95th percentile reply |
|---|---|---|---|
| inkling-2-small | 16 of 16 | $0.0006 | 2.2 s |
| glm-5.3-flash | 15 of 16 | $0.0003 | 7.6 s |
| deepseek-v4.1-flash-1214 | 15 of 16 | $0.0007 | 29.8 s |
| glm-5.4 | 15 of 16 | $0.0024 | 3.7 s |
| deepseek-v4.1-flash-1017 | 14 of 16 | $0.0016 | 77.7 s |

The rule was set beforehand: drop models that miss a bar, keep those within one solved issue of the best, take the cheapest. Eight issues are too few to rank close results. The prompts changed after this run. Raw results are in `evals/results/`.

Models are set in `.env`; any provider with an OpenAI-style API works. `evals/bench_models.py` compares them on real issues.
