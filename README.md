# semantic-layer-bench

**English** | [繁體中文](README.zh-TW.md)

A semantic layer is a file that tells a computer what the tables in a database mean: which tables join, what each column stands for, how "revenue" is calculated. AI models can now write this file for you. This project checks when the file they write runs without any error but gives a wrong number, and who would notice.

The format tested here is MDL (Modeling Definition Language), the one used by [WrenAI](https://github.com/Canner/WrenAI) (version 0.18.0). The data is a public set of about 100,000 orders from the Brazilian marketplace Olist.

This is an early pilot with 5 definitions. It is too small to say how often AI gets semantic layers wrong in general.

## What we found so far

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

### 2. The models got the facts right, but did not ask about the business rule

Claude Sonnet and Claude Haiku each wrote 18 MDLs with 5 requested numbers. Half of the runs used a copy of the database with different table and column names, to see if the models only remembered Olist.

- Four of the numbers can be worked out from the data. Out of 144 answers, 140 were correct, 4 failed with an error, and none was silently wrong. Renaming did not change this.
- The fifth, revenue, depends on a choice: do canceled orders count? Nothing in the data says. When we did not ask for a list of assumptions, 11 of 12 MDLs counted every order and 1 failed. Only 3 of the 11 mentioned it in a description.
- When we did ask for assumptions, the models listed nearly everything: 91 of the 94 correct answers were flagged too. A warning on every number does not tell you where to look. Part of this is our fault: the questions did not say whether canceled orders count, so some of those warnings were fair. The next round fixes the wording.

### 3. The checker found a mistake we did not plant

In 7 of the 18 MDLs written by Haiku, `review_id` was declared as a unique key. It is not: 814 rows repeat. WrenAI's validation accepted all 7. In the three queries we tried, this did not change a number, so for now it is a hidden problem, not a wrong result.

## Run it

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run python -m bench.data          # download the data (about 45 MB) and build the databases
uv run python -m bench.plant_test    # the 20 planted mistakes
uv run python -m bench.score         # score the MDLs in results/runs
uv run pytest
```

To generate new MDLs you also need the [Claude Code](https://claude.com/claude-code) command line tool, logged in. It uses your Claude plan, not an API key. Files that already exist in `results/runs` are kept, so delete the ones you want to redo.

```
uv run python -m bench.generate --model sonnet
```

To check an MDL, put its models, relationships and cubes in one YAML file, like `mdl/clean.yml`. For now the checker only connects to the two databases in this project.

```
uv run python -m bench.checker mdl/clean.yml
```

## Files

- `truth.yml`: the 5 correct answers, with the SQL behind them. Committed before any model was run.
- `truth-20.yml`: the 20 definitions for the next round, 10 that the data settles and 10 that need a person. No model has been run on them yet.
- `mdl/clean.yml`, `mdl/clean-20.yml`: correct MDLs for the 5 and the 20 definitions.
- `bench/planted.py`: the 20 mistakes.
- `bench/checker.py`: compares an MDL with the data.
- `names.yml`: the other table and column names.
- `results/`: every generated MDL and the scores.

## Limits

- Five definitions, one dataset, three runs per setup, and only Claude models.
- The revenue question did not mention canceled orders. Counting all orders is a fair reading. The point is that the choice was not pointed out.
- A first round of runs was thrown away because our prompt gave the models no way to declare primary keys. All 36 were run again after the fix.

## Data

[Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce), licensed CC BY-NC-SA 4.0. The data is not stored in this repository.
