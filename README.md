# semantic-layer-bench

**English** | [繁體中文](README.zh-TW.md)

A semantic layer is a file that tells a computer what the tables in a database mean: which tables join, what each column stands for, how "revenue" is calculated. AI models can now write this file for you. This project checks when the file they write runs without any error but gives a wrong number, and who would notice.

The format tested here is MDL (Modeling Definition Language), the one used by [WrenAI](https://github.com/Canner/WrenAI) (version 0.18.0). The data is a public set of about 100,000 orders from the Brazilian marketplace Olist.

This is a small test: 20 definitions, one dataset, two Claude models. It cannot tell you how often AI gets semantic layers wrong in general.

## What we found

In short: the models did not get facts wrong. What needs watching is the business rules nobody wrote down, and WrenAI's own validation does not look at numbers at all.

### 1. WrenAI's validation did not catch wrong numbers

We took a correct MDL and planted 20 mistakes in it, one at a time. Each one runs fine and changes a number. For example, adding up order payments once per item turns 16.0 million into 20.3 million.

`wren context validate` checks the structure of the file, such as a link to a table that does not exist. It does not compare the file with the data. `bench/checker.py` is a small script that does.

| Type of mistake | Planted | WrenAI validation | Our checker |
|---|---|---|---|
| How tables join | 6 | 0 | 6 |
| What a column means | 5 | 0 | 0 |
| Which rows count | 4 | 0 | 2 |
| How a number is calculated | 5 | 0 | 0 |
| Total | 20 | 0 | 8 |

Neither reported a problem on the correct MDL. We wrote both the mistakes and the checker, so 8 is likely a flattering number. The other 12 need a person who knows the business.

### 2. When the question was clear, no number was silently wrong

Claude Sonnet and Claude Haiku each wrote 30 MDLs covering 20 numbers. For 10 of the numbers, the question and the data leave one right answer, and each has a known trap, such as counting card payments instead of orders paid by card. Half of the runs used a copy of the database with other table and column names.

Out of 600 answers, 591 were correct, 9 failed with an error (all from Haiku), and none was wrong without an error.

### 3. When the question was open, it matters whether you ask

The other 10 numbers depend on a choice nobody has made. Does revenue include canceled orders? How recent must an order be for a customer to be "active"? No answer is wrong here. We looked at whether the model tells you about the choice.

| Prompt | Model | Choice listed for a person to confirm | Choice only visible in a description | Not mentioned | Listed items that were useful |
|---|---|---|---|---|---|
| Not asked for assumptions | Sonnet | 0 | 49 | 51 | - |
| Not asked for assumptions | Haiku | 0 | 63 | 37 | - |
| Asked to list assumptions | Sonnet | 81 | 1 | 18 | 81 of 81 |
| Asked to list assumptions | Haiku | 85 | 1 | 14 | 85 of 158 |
| Asked, stricter wording | Sonnet | 78 | 0 | 22 | 78 of 78 |
| Asked, stricter wording | Haiku | 66 | 5 | 29 | 66 of 89 |

Each row covers 10 runs with 10 open choices, so 100 in total. When not asked, the model had no list to fill in, only optional descriptions.

- Ask for assumptions. Without that, about half of the choices are not mentioned anywhere.
- Sonnet's list was short and to the point. Almost half of Haiku's list was about things that were already settled.
- Some choices are missed even when asked. Out of 10 runs, Sonnet mentioned which date decides the year of a sale only 2 times, and whether an average number of installments should cover only credit cards 4 times.
- When not asked, all 20 MDLs counted everyone who ever ordered as an "active" customer, and no description said that this was a choice.

### 4. Two problems we were not looking for

- WrenAI 0.18.0 breaks correct SQL. `date_diff('second', a, b)` inside a model's `ref_sql` works in DuckDB, but WrenAI swaps the arguments and the query fails. Validation does not report it. 17 of the 60 MDLs were hit. We replaced the call with an equal one before scoring, otherwise the models would have been blamed for it.
- In the pilot, the checker found 7 MDLs by Haiku that declared `review_id` as a unique key, although 814 rows repeat. In the three queries we tried, this did not change a number.

## The decision

Before the runs we wrote down when to continue with a bigger benchmark: at least 5 of the 10 open choices go unmentioned in most runs of both models, and less than 70% of the listed assumptions are useful. The result was 2 of 10, and 69.5% (166 of 239). So we stop here and keep the checker.

This depends on one definition. We had decided that a description saying which option was used counts as mentioning it. If only a request to confirm counted, all 10 would be unmentioned and the rule would say continue.

## Run it

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run python -m bench.data          # download the data (about 45 MB) and build the databases
uv run python -m bench.plant_test    # the 20 planted mistakes
uv run python -m bench.score20       # score the 60 MDLs of the main test
uv run python -m bench.score         # score the 36 MDLs of the pilot
uv run pytest
```

To generate new MDLs you also need the [Claude Code](https://claude.com/claude-code) command line tool, logged in. It uses your Claude plan, not an API key. Files that already exist in `results/runs-20` are kept, so delete the ones you want to redo.

```
uv run python -m bench.generate --model sonnet
```

To check an MDL, put its models, relationships and cubes in one YAML file, like `mdl/clean.yml`. For now the checker only connects to the two databases in this project.

```
uv run python -m bench.checker mdl/clean.yml
```

## Files

- `truth-20.yml`: the 20 definitions, with the SQL behind them. Locked before any model was run on them (git tag `truth-20-locked`).
- `truth.yml`: the 5 definitions of the pilot.
- `mdl/clean.yml`, `mdl/clean-20.yml`: correct MDLs for the 5 and the 20 definitions.
- `bench/planted.py`: the 20 mistakes.
- `bench/checker.py`: compares an MDL with the data.
- `bench/judge.py`: asks Sonnet whether a text mentions a given choice. Every verdict is in `results/judge.json`.
- `names.yml`: the other table and column names.
- `results/`: every generated MDL and the scores.

## Limits

- One dataset, five runs per setup, and only Claude models. The dataset is public, so the models may have seen it. Renaming the tables did not change the results much.
- We chose the 20 definitions and which of them are open.
- Whether a text mentions a choice was judged by Sonnet, which is also one of the tested models. We compared all 486 verdicts with a simple keyword rule and read the 28 that differed. The unclear ones are mostly vague descriptions like "arrived after the due date". Judging those more strictly gives at most 4 unmentioned choices instead of 2, which does not change the decision.
- Four trial runs were thrown away because our prompt did not say which SQL functions WrenAI supports.
- A pilot with 5 definitions came first. Its questions did not say whether canceled orders count, so its numbers on warnings are not reliable and are not used here.

## Data

[Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce), licensed CC BY-NC-SA 4.0. The data is not stored in this repository.
