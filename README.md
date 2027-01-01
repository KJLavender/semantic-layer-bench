# semantic-layer-bench

**English** | [繁體中文](README.zh-TW.md)

A semantic layer is a file that tells a computer what the tables in a database mean: which tables join, what each column stands for, how "revenue" is calculated. AI models can now write this file for you. This project checks when the file they write runs without any error but gives a wrong number, and who would notice.

The format tested here is MDL (Modeling Definition Language), the one used by [WrenAI](https://github.com/Canner/WrenAI) (version 0.18.0). Most tests use a public set of about 100,000 orders from the Brazilian marketplace Olist. A second, messier dataset holds reports of drug side effects from the US FDA.

This is a small test: 36 definitions, two datasets, two Claude models and one small local model. It cannot tell you how often AI gets semantic layers wrong in general.

## What we found

In short: the two Claude models did not get facts wrong without an error. A small local model did. What needs watching is the business rules nobody wrote down, and WrenAI's own validation does not look at numbers at all.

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

### 2. When the question was clear, the Claude models were not silently wrong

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

### 4. Problems we were not looking for

- WrenAI changes the SQL you write in a model's `ref_sql`. It reads it in its own SQL dialect instead of the database's. Some correct DuckDB queries then fail: `date_diff` gets its arguments in the wrong places, and whole-number division (`a // b`) cannot be read. 17 of the 60 MDLs were hit by the first. We replaced such calls with equal ones before scoring, otherwise the models would have been blamed for it.
- Others run and return a different value. `dayofweek` gives 4 instead of 3 for a Wednesday, and `2 ^ 3` gives 1 instead of 8. We found these by running 117 short DuckDB expressions with and without WrenAI: 9 came back different and 5 failed. Validation does not report it. Version 0.19.0 does the same. None of the numbers above changed because of this. We [reported it to WrenAI](https://github.com/Canner/WrenAI/issues/2997).
- The checker now looks for this. It compares every `ref_sql` with and without WrenAI and reports when the rows differ or the query fails. It found the same 14 of the 117 expressions. On the 60 MDLs as the models wrote them, before we replaced anything, it found the 17 with `date_diff` and raised no false alarm.
- In the pilot, the checker found 7 MDLs by Haiku that declared `review_id` as a unique key, although 814 rows repeat. In the three queries we tried, this did not change a number.

### 5. A messier dataset, and a small local model

Olist is tidy, so we repeated the test on two quarters of FDA side effect reports (FAERS). Here the mistakes are easy to make and large. The average of the age column is 133, because ages are stored in years, decades, months, weeks, days or hours. Converted to years it is 54. The files hold 816,362 reports, but only 784,523 different cases.

Each model wrote 10 MDLs with 16 numbers. For 10 of the numbers, the data settles the answer:

| Model | Correct | Failed with an error or missing | Wrong without any warning |
|---|---|---|---|
| Claude Sonnet | 100 | 0 | 0 |
| Claude Haiku | 86 | 14 | 0 |
| Qwen3.5 9B, on our own computer | 1 | 92 | 7 |

- Only 8 of Qwen's 100 numbers ran at all, and 7 of those were wrong. It averaged ages without looking at the unit and counted reports as cases. It gave no warning, and WrenAI's validation reported nothing in those files.
- This does not show that models from other companies are worse. Qwen is much smaller, ran without its thinking mode, and had no chance to fix its errors.
- 16 of the 20 Claude MDLs declared a unique key that is not unique, most often in the drug table. WrenAI's validation did not report any of these keys. Our checker did. The numbers we asked for were still right. We had made the same mistake in our own "correct" MDL, and the checker caught that too.
- On the 6 open choices, both Claude models mentioned about 5 of 6 whether we asked or not. None said that "average number of drugs" could leave out drugs that were only taken alongside.

### 6. The checker can now list what a person has to confirm

Most of what the checker cannot decide is a choice, not a mistake. So it now also lists the choices a file has made. It asks WrenAI for the SQL behind every number and looks for five things:

- some numbers leave rows out by a category, such as order status, and others do not
- a date was picked while the same table has other dates
- a cut-off decides what counts, such as a score of 2 or lower
- a time is compared with a date that has no time of day, so the last day may or may not count
- another column of the table holds the same kind of values, such as the country of the reporter and the country of the event

It does not call a model and it changes nothing. We ran it on the 80 MDLs the Claude models wrote. It brought up 417 of the 600 open choices in the Olist files (70%) and 99 of 120 in the FDA files (83%). Half of the files got 7 entries or fewer, and none got more than 10.

Asking the model for its assumptions finds more: 82 and 86 out of 100 on Olist. The list is for a file that is already there.

Two warnings about these numbers. We wrote the five rules knowing the 16 open choices, so expect less on other projects. And 3 of the 16 can never be found this way, because they leave no trace in the SQL. An order value without freight looks like any other sum. Not every entry is an open question either: "younger than 18" is listed too, although we had asked for exactly that.

## The decision

### First test: stop

Before the runs we wrote down when to continue with a bigger benchmark: at least 5 of the 10 open choices go unmentioned in most runs of both models, and less than 70% of the listed assumptions are useful. The result was 2 of 10, and 69.5% (166 of 239). So we stop here and keep the checker.

This depends on one definition. We had decided that a description saying which option was used counts as mentioning it. If only a request to confirm counted, all 10 would be unmentioned and the rule would say continue.

### Second dataset: do not expand

The rule said stop, but the evidence came from one tidy dataset and one company's models. So we chose to test one more dataset and one more model. This was a change of plan, not a result of the rule.

The new rule, also written down first: expand to 3 to 5 databases if at least 3 definitions are silently wrong in at least half of the runs for 2 of the 3 models. The result was 0. We will not add more databases. The checker is the part worth continuing.

## Run it

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run python -m bench.data          # download the data (about 45 MB) and build the databases
uv run python -m bench.plant_test    # the 20 planted mistakes
uv run python -m bench.score20       # score the 60 MDLs of the main test
uv run python -m bench.data_faers    # download the FDA data (about 135 MB)
uv run python -m bench.score20 --round faers
uv run python -m bench.score         # score the 36 MDLs of the pilot
uv run python -m bench.choices_test  # which open choices the checker brings up
uv run pytest
```

To generate new MDLs you also need the [Claude Code](https://claude.com/claude-code) command line tool, logged in. It uses your Claude plan, not an API key. Files that already exist in `results/runs-20` are kept, so delete the ones you want to redo.

```
uv run python -m bench.generate --model sonnet
uv run python -m bench.generate --round faers --model qwen   # needs Ollama with qwen3.5:9b
```

## Check your own WrenAI project

Point the checker at the project folder. It uses the connection profile you already set up with `wren profile add`.

```
uv run python -m bench.checker path/to/project
uv run python -m bench.checker path/to/project --profile other-profile
uv run --with "wrenai[postgres]==0.18.0" python -m bench.checker path/to/project   # databases other than DuckDB need their extra
```

It prints what is wrong, what a person has to confirm, and what it could not check. Wrong means that the data contradicts the file, or that WrenAI changes what a `ref_sql` returns. The exit code is 1 if something is wrong, 2 if only some parts could not be checked, and 0 otherwise.

It only runs SELECT queries, but it reads whole tables, and it may run each `ref_sql` several times. On a database that charges per query this costs money. We tested it on DuckDB and Postgres. Other databases go through WrenAI's own connectors and have not been tried.

To try it without a project, use one of the files in this repository: `uv run python -m bench.checker mdl/clean.yml`.

## Files

- `truth-20.yml`: the 20 definitions, with the SQL behind them. Locked before any model was run on them (git tag `truth-20-locked`).
- `truth-faers.yml`: the 16 definitions for the FDA data (git tag `truth-faers-locked`).
- `truth.yml`: the 5 definitions of the pilot.
- `mdl/`: a correct MDL for each set of definitions.
- `bench/planted.py`: the 20 mistakes.
- `bench/checker.py`: compares an MDL with the data.
- `bench/rewrite.py`: compares each `ref_sql` with and without WrenAI.
- `bench/choices.py`: lists what a person has to confirm. `bench/choices_test.py` measures it, and `results/choices.json` has every list.
- `bench/judge.py`: asks Sonnet whether a text mentions a given choice. Every verdict is in `results/judge.json`.
- `names.yml`: the other table and column names.
- `results/`: every generated MDL and the scores.

## Limits

- Two datasets, five runs per setup. Both datasets are public, so the models may have seen them. Renaming the Olist tables did not change the results much.
- We chose the definitions and which of them are open.
- Whether a text mentions a choice was judged by Sonnet, which is also one of the tested models. We compared all 486 verdicts of the main test with a simple keyword rule and read the 28 that differed. The unclear ones are mostly vague descriptions like "arrived after the due date". Judging those more strictly gives at most 4 unmentioned choices instead of 2, which does not change the decision.
- Four trial runs were thrown away because our prompt did not say which SQL functions WrenAI supports.
- One answer in `truth-faers.yml` was widened after the lock, before the full results were scored: the checker showed that "drug entries" can be counted in two fair ways. The change is marked in the file. It only makes answers easier to accept.
- The first FAERS runs were thrown away because our code dropped columns that a model added to its own new tables. All 30 were run again.
- The first version of the checker raised 12 false alarms on the 80 Claude MDLs, for example when a formula handled a unit that never appears in the data, or when a table was only filled for a few rows. Both kinds are fixed and the 12 are gone. What it reports on those files now is keys that repeat or do not exist, and one relationship declared the wrong way. Other projects may bring out new kinds.
- The comparison with and without WrenAI covers `ref_sql` only, not the expressions of calculated columns and measures. If a `ref_sql` returns other rows each time it runs, the checker says that it cannot compare it. This happened with one of the Claude files.
- The checker does not notice a wrong key whose numbers happen to match, such as two tables that both count from 1.
- A pilot with 5 definitions came first. Its questions did not say whether canceled orders count, so its numbers on warnings are not reliable and are not used here.

## Data

[Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce), licensed CC BY-NC-SA 4.0.

[FDA Adverse Event Reporting System, quarterly files](https://fis.fda.gov/extensions/FPD-QDE-FAERS/FPD-QDE-FAERS.html), 2024 Q3 and Q4. The FDA says content on its website is in the public domain unless noted otherwise. A report does not prove that a drug caused the effect, so do not read the numbers here as medical facts.

Neither dataset is stored in this repository.
