# jstack 使用指南

## TL;DR

- **它是什麼**：把寫程式的工作切成一張張票，每張票走固定三步：工作者實作、腳本關卡檢查、審查者審查。你只處理需要你決定的事。
- **你在哪裡操作**：Herdr App。中間跟協調者說要做什麼，右邊的控制中心面板看進度、回答問題、結案。
- **狀態放哪裡**：全部在 agent 之外。票與執行紀錄在 SQLite，程式碼在每張票自己的 git worktree 與分支。agent 掛了或重開機，狀態都還在。
- **用哪個模型**：每張票自己指定，Claude Code、Codex、agy 都可以。Claude Code 與 Codex 用真實模型跑完過整張票；agy 只驗證到工作者。
- **最短流程**：開票 → 補上驗收條件與範圍 → 排入 → 啟動 → 核准後你自己合併 → 結案。

```bash
jstack new "幫 slugify 加上最大長度參數"
```

```bash
jstack queue T-1
```

```bash
jstack tick
```

```bash
jstack close T-1
```

## 架構

![架構](architecture.svg)

| 板塊 | 做什麼 | 位置 |
|---|---|---|
| `jstack` CLI | 唯一的操作入口。面板的每顆按鈕、協調者開票，背後都是它。舊名稱 `team` 仍可使用 | `herdr-plugin/agent-team/bin/jstack` |
| 狀態庫 | 票、執行、事件、待回答的問題、花費與 token | `$TEAM_HOME/state.db` |
| 流程腳本 | 啟動 worktree、跑三步、算判定 | `herdr-plugin/agent-team/lib/` |
| harness 轉接層 | 把同一組參數翻成各家 CLI 的呼叫 | `herdr-plugin/agent-team/adapters/` |
| 控制中心面板 | Herdr App 的 mod，每 3 秒讀一次狀態 | `herdr-app/mods/team-centre/` |
| 專案範本 | 專案要放的設定與角色定義 | `project-template/` |
| kb | 跨專案的筆記，git 管理的 markdown | `$TEAM_KB_DIR` |

三個設計原則：

1. **判定由腳本算，不由模型說**。審查者只回報每條驗收條件的結果與發現，通過與否是腳本依規則算出來的。
2. **審查者永遠是全新的對話**，只看 diff 與票，不看工作者的筆記。
3. **能用腳本強制的就不寫進提示詞**。範圍、金鑰、花費上限、票的格式都是腳本在擋。

## 一張票的流程

![流程](pipeline.svg)

| 狀態 | 意思 | 你要做的 |
|---|---|---|
| `draft` | 草稿，還沒準備好 | 補上驗收條件與範圍 |
| `queued` | 排隊中 | 無，或按「啟動下一張」 |
| `running` | 執行中 | 無 |
| `needs_you` | 卡住，等你 | 回答問題，或改票後重跑 |
| `review` | 已核准，還沒合併 | 看過後自己合併，再結案 |
| `done` / `cancelled` | 結束 | 無 |

會轉成 `needs_you` 的情況：輪數用完還沒通過、有驗收條件審查者無法驗證（含標了 `exercise: true` 卻只靠測試通過）、花費到上限、工作者自己回報被擋住、模型呼叫失敗、審查者改動了檔案或分支、執行中斷（租約過期，用 `jstack retry` 從分支上的工作繼續）。

## 第一次設定

需要 `bash`、`git`、`jq`、`python3`，至少一個 harness 的 CLI，以及 Herdr App。

**1. 把 `jstack` 放進 PATH，設定預設模型**

```bash
export PATH="$HOME/Workspace/GitHub/jstack/herdr-plugin/agent-team/bin:$PATH"
```

```bash
export TEAM_HARNESS=claude TEAM_WORKER_MODEL=claude-opus-5-5 TEAM_REVIEWER_MODEL=claude-opus-5-5 TEAM_WORKER_EFFORT=medium TEAM_REVIEWER_EFFORT=medium
```

**2. 讓專案可以跑票**

```bash
cp -R ~/Workspace/GitHub/jstack/project-template/.team ~/Workspace/GitHub/jstack/project-template/.agents /path/to/project/
```

然後改兩個檔案：

- `.team/project.md`：專案的指令與慣例，例如怎麼跑測試。
- `.team/checks.json`：腳本關卡要跑的指令。任何一個失敗，這一輪就不會送審。

**3. 裝控制中心面板**

```bash
~/Workspace/GitHub/jstack/herdr-app/install.sh --repo /path/to/project
```

```bash
herdr-app do layout.switch --name team
```

`Ctrl-Shift-L` 可以切回 Herdr 原本的版面。

## 日常使用

### 開票

三種方式，結果一樣：

- **跟協調者說**：在 Herdr App 中間的分頁用中文描述，它會開票並補上驗收條件。在專案裡執行 `jstack orch` 可以啟動它。
- **面板上方的輸入框**：打標題按 Enter，得到一張草稿。
- **指令**：`jstack new "<標題>"`。

草稿要補兩樣東西才能排入，檔案在 `.team/tasks/<票號>/task.json`：

```json
{
  "scope": { "paths": ["lib/", "tests/"] },
  "acceptance": [
    { "id": "A1", "text": "不傳 max_length 時，輸出與現在完全相同。" },
    { "id": "A2", "text": "傳入 max_length 時，結果長度不超過它，結尾不留分隔符號。" }
  ]
}
```

寫驗收條件的兩個原則：

- 寫**觀察得到的結果**，不要寫做法。
- 不要寫「測試全過」或指定測試指令。腳本關卡已經會跑 `checks.json`；寫了別的指令，審查者可能沒有權限執行，票會卡在 `needs_you`。

### 啟動與追蹤

- 面板的「啟動下一張」，或 `jstack tick`：挑優先度最高的排隊票，開一個新分頁執行。
- 面板「總覽」只列需要注意的：待你、待審、執行中、剛完成。點任一列會在原地展開細節與可用的按鈕。
- 核准的票，分頁會自動關閉；卡住的會留著。完整輸出在該票資料夾的 `run.log`。

### 處理「待你」

點開那張票，上面會寫卡在哪裡。

| 情況 | 做法 |
|---|---|
| 工作者或審查者有問題要你回答 | 「回答」。答案會交給下一輪，票重新排隊 |
| 實作沒問題，是驗收條件寫錯 | 改 `task.json`，再按「只重審」。只花審查者的錢 |
| 想給方向後整個重跑 | 「重試」，可附一段指示 |
| 不做了 | 「取消」 |

### 核准之後

`review` 表示程式在分支 `team/<票號>` 上，還沒進主線。合併是你手動做的：

```bash
git merge team/T-1
```

合併後按「已合併，結案」，或執行 `jstack close T-1`。

如果票標示「核准，含 N 項未證實發現」，代表審查者提了重大問題但沒有實際執行驗證。合併前請看一下那張票資料夾裡的 `unproven.md`。

### 回顧

面板的「回顧」頁可切換期間，顯示完成數、首輪通過率、花費、時間、token、重工原因、重複出現的失敗、工作者提出的心得，以及完成的票的清單。

## 每張票可以調的設定

都寫在 `task.json`，不寫就用環境變數的預設值。

| 欄位 | 作用 |
|---|---|
| `limits.max_rounds` | 最多重工幾輪，預設 3 |
| `limits.max_cost_usd` | 這次執行的花費上限，到了就停下來問你。Codex 與 agy 不回報花費，用它們時上限無法執行：每次執行記一筆 `cost-unknown` 事件並在 `run.log` 印一行，但不會擋 |
| `agents.worker.harness` / `model` / `effort` | 這張票的工作者用誰 |
| `agents.worker.models` | 每輪用不同模型，例如 `"claude-opus-5-5,claude-opus-5-5,claude-fable-5-2"` |
| `agents.worker.efforts` | 每輪用不同思考深度 |
| `agents.<角色>.mode` | 交給 harness 的權限模式。agy 可設 `unattended`（見「目前的限制」） |
| `agents.reviewer.*` | 審查者用誰。想讓不同廠商互相檢查時，在這裡換 |
| `verify.fail_first: false` | 關掉「新測試必須在舊程式上失敗」的提示 |
| `acceptance[].exercise: true` | 這條驗收條件必須實際跑起產品來驗證。審查者回報的證據等級不是 `exercised`（只有 `test` 或 `none`）時，不算通過，票轉成 `needs_you` |

審查者對每條驗收條件都會回報證據等級：`exercised`（用 `checks.json` 的 `exercise` 指令或同等方式跑過產品並看到結果）、`test`（只有自動測試或靜態檢查）、`none`。各等級的條數記在票的事件 `evidence-levels`，`jstack show` 看得到，`run.log` 也有一行。

## 腳本關卡會擋什麼

每一輪工作者做完，送審之前：

- 沒有寫實作筆記，或有未提交的變更
- 改到 `scope.paths` 之外的檔案
- 改到定義或放行檢查的檔案：`.team/checks.json`、`.team/settings/` 底下任何檔案、`.agents/plugins/agent-team/` 底下任何檔案（角色定義、hooks、rules）。真的需要改時，工作者要回報 `BLOCKED`
- 新增的內容看起來像金鑰或權杖
- `checks.json` 裡任何一個指令失敗

另外有一項只提示不擋：如果專案在 `checks.json` 設了 `tests`，新增的測試會被拿到基準版本上跑一次；在舊程式上也會通過的測試，會提醒審查者這個測試證明不了什麼。

同樣靠 `tests.paths`：分支改到、改名或刪掉的既有測試檔，會連同刪掉的行數列在 `test-changes.json` 並交給審查者。這一步本身不擋，但審查者必須逐一交代每個檔案（`justified` 並指出是哪條驗收條件要求的，或 `weakened` 並提出 `major` 發現）；判定為 `weakened` 的，腳本會退回重做；審查者漏掉沒交代的，票轉成 `needs_you`，用「只重審」重跑即可。

`checks.json` 可以另外設 `exercise`：`{"commands": [{"name": "...", "run": "..."}], "notes": "怎麼啟動與操作產品"}`。腳本關卡不跑這些指令，而是放進審查者的提示，當作允許用來實際操作產品的方式。這些指令也要加進 `.team/settings/` 的審查者權限設定。

## 指令速查

| 指令 | 用途 |
|---|---|
| `jstack new "<標題>"` | 開草稿票 |
| `jstack queue <票>` | 排入，會先檢查票的格式 |
| `jstack tick` | 啟動下一張排隊的票 |
| `jstack start <票號>` | 立刻執行指定的票 |
| `jstack show <票>` | 票的狀態、執行紀錄、最近事件 |
| `jstack answer <提問編號> --text "…"` | 回答並重新排隊 |
| `jstack retry <票> ["指示"]` | 整個重跑 |
| `jstack review <票>` | 只重跑審查 |
| `jstack note <票> "…"` | 留給下一輪的備註 |
| `jstack prio <票> <1\|2\|3>` | 改優先度，1 最高 |
| `jstack close <票>` / `jstack cancel <票>` | 合併後結案 / 取消 |
| `jstack tidy` | 關掉已結束的票留下的分頁 |
| `jstack board` / `jstack report` | 終端機版的現況與摘要 |
| `jstack orch` | 啟動協調者 |
| `jstack kb search <關鍵字>` | 查筆記 |

`<票>` 在專案資料夾裡可以只寫票號，在別處要寫 `<專案>/<票號>`。

## 用 jstack 開發 jstack

這個 repo 自己也是一個可以跑票的專案：`.team/` 放它的檢查與權限，`.agents` 是指向 `project-template/.agents` 的符號連結，所以角色定義只有一份。

- 在這個 repo 裡 `jstack new`、補上驗收條件與範圍、`jstack queue`、`jstack tick`，跟其他專案一樣。
- 腳本關卡跑三項：所有 shell 檔的語法、JSON 檔格式、整套測試。
- 工作者與審查者不能直接執行 `jstack`（會動到你真正的狀態目錄）。要實際操作 CLI 時用 `bash tests/try-team.sh <參數>`，它會用一個暫存的狀態目錄。
- **有票在執行時不要合併到 `main`**。流程腳本是從主 checkout 執行的，執行到一半被改掉可能讓那次執行出錯。票的工作都在各自的 worktree，不會影響正在跑的流程。

## 目前的限制

- **各 harness 的驗證程度不同**。Claude Code（2.1.332）與 Codex（0.172.0）用真實模型跑完過整張票，含退回重做。agy（1.5.18）的工作者跑通了，審查者的結構化輸出還沒有完整跑通一次。
- **Codex 的沙箱不能寫 `.git`**，所以用 Codex 當工作者時由流程在每輪結束後代為 commit，提示也會告訴它不要自己 stage 或 commit。
- **agy 只要有一個指令不在允許清單，那一輪就沒有任何輸出**。轉接層會把這種情況回報成失敗，並在 `.err` 檔寫出是哪個指令。提示裡也會列出允許的指令。
- **agy 的 `unattended` 模式是選用的**：在票的 `agents.<角色>.mode` 設 `"unattended"`，會帶上 `--dangerously-skip-permissions --sandbox`。所有工具呼叫都自動核准，hook 的拒絕清單照常生效，`.git` 唯讀（工作者改由流程代為 commit）。這個沙箱不會擋寫到專案資料夾以外，啟用前請先衡量。
- **合併是手動的**，沒有合併佇列。
- **排程是手動觸發**：`jstack tick` 一次啟動一張，沒有常駐的排程器。
- **重開機後 agent 的對話不會自動接回**。票的狀態與分支上的工作都在，重跑時工作者會被告知從既有的工作繼續。
- **幾項新關卡只用假模型測過**：花費上限、金鑰掃描、審查發現須附指令、同樣失敗兩次的處理、檢查定義保護、既有測試變更交代、`exercise` 證據等級。
- **worktree 與分支不會自動清除**，要自己刪。
- **kb 還沒接上自動寫入**：工作者提出的心得目前只顯示在回顧頁。
