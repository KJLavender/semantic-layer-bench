# semantic-layer-bench

[English](README.md) | **繁體中文**

語意層是一份說明檔，告訴電腦資料庫裡的表是什麼意思：哪些表可以接在一起、每個欄位代表什麼、「營收」怎麼算。現在 AI 可以幫你寫這份檔案。這個專案要檢查的是：AI 寫出來的檔案，什麼時候會跑得動、不報錯，但數字是錯的，以及有誰會發現。

這裡測的格式是 [WrenAI](https://github.com/Canner/WrenAI)（0.18.0 版）使用的 MDL（Modeling Definition Language）。資料是巴西電商平台 Olist 公開的約 10 萬筆訂單。

目前只是 5 條定義的初步試跑，規模太小，不能用來說「AI 平均會寫錯多少」。

## 目前的發現

### 1. WrenAI 的驗證沒有抓到算錯的數字

我們拿一份正確的 MDL，每次埋進一個錯，總共 20 個。每個錯都跑得動，而且會改變數字。例如把訂單付款金額按商品筆數重複加總，1,600 萬會變成 2,030 萬。

`wren context validate` 檢查的是檔案結構，例如有沒有連到不存在的表，不會拿檔案和資料比對。`bench/checker.py` 是一支會做這件事的小程式。

| 錯誤類型 | 埋了幾個 | WrenAI 驗證 | 我們的檢查器 |
|---|---|---|---|
| 表怎麼接 | 6 | 0 | 6 |
| 欄位的意思 | 5 | 0 | 0 |
| 哪些資料要算 | 4 | 0 | 2 |
| 數字怎麼算 | 5 | 0 | 0 |
| 合計 | 20 | 0 | 8 |

在正確的 MDL 上，兩邊都沒有誤報。埋的錯和檢查器都是我們自己寫的，所以 8 個這個數字可能偏樂觀。剩下 12 個需要懂業務的人來看。

### 2. 模型看得懂資料，但不會主動問商業規則

Claude Sonnet 和 Claude Haiku 各寫了 18 份 MDL，每份要算 5 個數字。其中一半用的是改過表名和欄位名的資料庫，用來確認模型是不是只是背過 Olist。

- 其中 4 個數字可以從資料判斷。144 個答案裡，140 個正確，4 個執行時報錯，沒有任何一個是無聲算錯。改名後結果也一樣。
- 第 5 個是營收，要看你怎麼選：取消的訂單算不算？資料裡沒有答案。沒有要求列出假設時，12 份裡有 11 份直接把所有訂單算進去，1 份報錯。這 11 份裡只有 3 份在說明文字裡提到這件事。
- 要求列出假設後，模型幾乎每一條都列：94 個正確答案裡有 91 個也被標記。每個數字都有警告，等於沒告訴你該看哪裡。這有一部分是我們的問題：題目沒寫清楚取消訂單算不算，所以有些提醒是合理的。下一輪會把題目寫清楚。

### 3. 檢查器找到一個不是我們埋的錯

Haiku 寫的 18 份 MDL 裡，有 7 份把 `review_id` 宣告成不會重複的主鍵。但它其實有 814 列重複。這 7 份 WrenAI 驗證全部放行。我們試了三種查詢，數字都沒有因此改變，所以目前只能算潛在問題，不算算錯。

## 怎麼執行

需要 Python 3.11 以上和 [uv](https://docs.astral.sh/uv/)。

```
uv sync
uv run python -m bench.data          # 下載資料（約 45 MB）並建立資料庫
uv run python -m bench.plant_test    # 20 個埋錯測試
uv run python -m bench.score         # 替 results/runs 裡的 MDL 計分
uv run pytest
```

要產生新的 MDL，還需要安裝並登入 [Claude Code](https://claude.com/claude-code) 命令列工具。它用的是你的 Claude 訂閱，不需要 API key。`results/runs` 裡已經有的檔案會保留，想重跑的話要先刪掉。

```
uv run python -m bench.generate --model sonnet
```

要檢查一份 MDL，把 models、relationships 和 cubes 放在同一個 YAML 檔，格式參考 `mdl/clean.yml`。檢查器目前只會連到這個專案的兩個資料庫。

```
uv run python -m bench.checker mdl/clean.yml
```

## 檔案

- `truth.yml`：5 條標準答案和背後的 SQL，在跑任何模型之前就先 commit。
- `truth-20.yml`：下一輪要用的 20 條定義，10 條可以從資料判斷，10 條只能問人。還沒有拿來跑過模型。
- `mdl/clean.yml`、`mdl/clean-20.yml`：分別對應 5 條和 20 條定義的正確 MDL。
- `bench/planted.py`：20 個埋錯。
- `bench/checker.py`：拿 MDL 和資料比對。
- `names.yml`：另一套表名和欄位名。
- `results/`：所有產生的 MDL 和分數。

## 限制

- 只有 5 條定義、一個資料集，每種設定跑 3 次，而且只測了 Claude 的模型。
- 營收那題的問法沒有提到取消訂單，把所有訂單算進去也說得通。重點是模型沒有指出這裡有選擇。
- 第一輪結果作廢，因為我們的提示沒有讓模型宣告主鍵。修正後 36 份全部重跑。

## 資料

[Olist 巴西電商公開資料集](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce)，授權是 CC BY-NC-SA 4.0。資料不會放在這個 repo 裡。
