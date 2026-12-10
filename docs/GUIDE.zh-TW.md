# jks 使用指南

## 一分鐘看懂

jks 把寫程式的工作切成一張張票。每張票走固定三步：**工作者**實作 → **腳本關卡**檢查 → **審查者**驗證。通過與否由腳本算，不由模型說。你只在兩個地方出手：開票時寫清楚要什麼，核准後決定要不要合併。

```bash
jks new "幫 slugify 加上最大長度參數"
```

```bash
jks queue T-1
```

```bash
jks tick
```

```bash
git merge jks/T-1
```

```bash
jks close T-1
```

`jks new` 之後要先在 `.jks/tasks/T-1/task.json` 補上驗收條件與範圍，才能 `queue`。

## 機制

### 誰負責什麼

| 誰 | 負責 | 不負責 |
|---|---|---|
| 你 | 驗收條件、範圍、回答問題、合併 | 盯著過程 |
| 工作者（模型） | 在自己的 worktree 裡實作、寫實作筆記 | 判斷自己做完了沒 |
| 腳本關卡 | 範圍、金鑰、受保護檔案、專案的檢查指令 | 判斷做得好不好 |
| 審查者（模型，全新對話） | 逐條驗收條件回報結果、證據等級、發現 | 決定通過與否 |
| 判定腳本 | 依規則把審查結果算成核准、退回或找你 | — |

三個設計原則：

1. **判定由腳本算**。審查者只回報事實，腳本依固定規則得出結論。
2. **審查者永遠是全新的對話**，只看票與 diff，不看工作者的筆記。
3. **能用腳本強制的就不寫進提示詞**。範圍、金鑰、花費上限、票的格式都由腳本擋。

### 一輪裡發生什麼

![流程](pipeline.svg)

1. `jks start` 為這張票開一個 git worktree 與分支 `jks/<票號>`。
2. 工作者實作並 commit，寫 `impl-notes.md`。
3. 腳本關卡檢查。任何一項沒過，直接把失敗輸出交回工作者，進入下一輪，不花審查者的錢。
4. 關卡通過後，審查者拿到票、diff，以及允許用來操作產品的指令。
5. 判定腳本算出結果：核准 → `review`；退回 → 下一輪；無法判定 → `needs_you`。
6. 輪數用完（預設 3）還沒核准 → `needs_you`。

### 三層防線

| 層 | 什麼時候生效 | 擋什麼 | 設定在哪裡 |
|---|---|---|---|
| 權限 | 模型每次要執行指令時 | 不在允許清單的指令；`git push`、`git reset --hard`、`gh pr merge`、部署、`sudo`；工作者與審查者執行 `jks` | `.jks/settings/`、`.agents/plugins/jks/hooks/` |
| 腳本關卡 | 每輪工作者做完之後 | 見下一節 | `.jks/checks.json`、票的 `scope.paths` |
| 審查判定 | 關卡通過之後 | 見「判定規則」 | 票的 `acceptance` |

設定檔、角色提示與 `checks.json` 都從主 checkout 讀取，不從票的 worktree 讀，所以工作者改不到正在生效的那一份。

### 腳本關卡擋什麼

- 沒有寫實作筆記，或有未提交的變更
- 改到 `scope.paths` 之外的檔案
- 改到定義或放行檢查的檔案：`.jks/checks.json`、`.jks/settings/`、`.agents/plugins/jks/` 底下任何檔案；外部版面的專案則是 `.jks/` 底下任何檔案
- 新增的內容看起來像金鑰或權杖
- 新增的程式碼行（含改名檔 `AMR` 與 UTF-8 檔名）引入行內 lint／型別／跳測消音（`eslint-disable`、`@ts-ignore`、`// ignore:`、`# noqa`、`# type: ignore`、`pylint: disable`、`@SuppressWarnings`、`pytest.mark.skip/xfail`、`@unittest.skip(`、Dart `@Skip(`／`skip: true`、`it.skip(`、`t.Skip(`、`//nolint`、`#[allow(`；不掃設定檔與既有舊債；可另透過 `herdr-plugin/jks/lib/silencers.sh --staged` 掛進 git `pre-commit`）
- `checks.json` 的 `commands` 裡任何一個指令失敗
- 票屬於某個功能時，票資料夾裡的契約副本 `contract/` 跟功能的快照不一樣（失敗名稱 `contract`，見「跨 repo 的功能」）

真的需要改受保護的檔案時，工作者要回報 `BLOCKED`，由你動手。

另外兩項只提示審查者，本身不擋：

- **新測試在舊程式上也會過**：新增或改動的測試檔會拿到基準版本上跑一次，結果寫進 `fail-first.json`。
- **既有測試被改動**：被修改、改名或刪掉的既有測試檔列在 `test-changes.json`，連同刪掉的行數。

### 判定規則

依序檢查，先符合的先算：

| 情況 | 結果 |
|---|---|
| 審查者回報的驗收條件與票上的不一致 | 找你 |
| 有驗收條件是 `blocked` 或 `not_run` | 找你 |
| 標了 `exercise: true` 的條件通過了，但證據等級不是 `exercised` | 找你 |
| 有驗收條件是 `pass`，但沒附實際執行的指令（`command`） | 找你 |
| 既有測試被改動，審查者漏掉沒交代 | 找你 |
| 有驗收條件 `fail` | 退回 |
| 有 `blocker` 或 `major` 發現，且附了實際執行的指令 | 退回 |
| 既有測試的改動被判定為 `weakened` | 退回 |
| 其他 | 核准 |

沒有附指令的 `blocker`/`major` 發現不會退回，而是列在 `unproven.md`，票會標示「核准，含 N 項未證實發現」。

**證據等級**：審查者對每條驗收條件回報 `exercised`（實際跑過產品並看到結果）、`test`（只有自動測試或靜態檢查）或 `none`。各等級的條數記在 `evidence-levels` 事件，`jks show` 看得到。

### 票的狀態

| 狀態 | 意思 | 你要做的 |
|---|---|---|
| `draft` | 草稿 | 補上驗收條件與範圍 |
| `queued` | 排隊中 | 無，或 `jks tick` |
| `running` | 執行中 | 無（或 `jks pause` 暫停） |
| `paused` | 已暫停（保留 worktree 與對話 ID） | `jks resume` 恢復排隊 |
| `needs_you` | 卡住，等你 | 回答，或改票後重跑 |
| `review` | 已核准，還沒合併 | 看過後合併，再結案 |
| `done` / `cancelled` | 結束 | 無 |

除了上面判定規則的「找你」，這些情況也會轉成 `needs_you`：輪數用完、花費到上限、工作者回報 `BLOCKED`、模型呼叫失敗、審查者改動了檔案或分支、執行中斷。

### 狀態放在哪裡

全部在 agent 之外，agent 掛掉或重開機都還在。

| 東西 | 位置 |
|---|---|
| 票、執行紀錄、事件、提問、花費 | `$JKS_HOME/state.db`（預設 `~/.local/share/jks`） |
| 每張票的程式碼 | `$JKS_HOME/worktrees/<專案>/<票號>`，分支 `jks/<票號>` |
| 票本身（`task.json`） | 專案內版面：主 checkout 的 `.jks/tasks/<票號>/`；外部版面：`$JKS_HOME/projects/<專案>/tasks/<票號>/` |
| 每輪產生的檔案（筆記、審查結果、`run.log`） | worktree 的 `.jks/tasks/<票號>/` |
| 功能與它的契約快照 | 功能記在 `state.db`，快照在 `$JKS_HOME/features/F-<n>/contract/` |

![架構](architecture.svg)

## 第一次設定

需要 `bash`、`git`、`jq`、Rust（`cargo` 1.78+，用來建置內含 SQLite 的原生 `jks-core` 執行檔；執行期不需 Python），以及至少一個 harness 的 CLI（Claude Code、Codex 或 agy）。面板另外需要 Herdr App。

**0. 建置 `jks-core` 原生引擎**

```bash
bash /path/to/jks/herdr-plugin/jks/build.sh --install
```

會在 `herdr-plugin/jks/bin/jks-core` 產出單一靜態執行檔並同步一份到 `$JKS_HOME/bin/jks-core`（供獨立複製的 `plugins/jks-guard` hook 使用）。之後 `git pull` 更新 `rust/` 原始碼時，重新執行 `build.sh --install`、`jks setup` 或 `herdr-app/install.sh` 都會透過 `build.sh --if-stale --install` 自動偵測過期、重新編譯並同步 `$JKS_HOME/bin/jks-core`（若背景 `jks daemon` 正在執行，會提示重啟）。

**1. 把 `jks` 放進 PATH，設定預設模型**

```bash
export PATH="/path/to/jks/herdr-plugin/jks/bin:$PATH"
```

```bash
export JKS_HARNESS=claude JKS_WORKER_MODEL=claude-opus-5-5 JKS_REVIEWER_MODEL=claude-opus-5-5 JKS_WORKER_EFFORT=medium JKS_REVIEWER_EFFORT=medium
```

沒設 `JKS_HARNESS` 時預設是 `agy`。

**2. 讓專案可以跑票**

有兩種版面，擇一：

- **專案內版面**：`.jks/` 與 `.agents/plugins/jks/` 放進 repository，跟著程式碼一起版控。
- **外部版面**：repository 不多任何 jks 檔案（沒有 `.jks/`、沒有 `.agents/plugins/jks/`、`.gitignore` 不變），jks 的檔案都放在 `$JKS_HOME/projects/<專案>/`，角色、規則、hook 與 `run.sh` 直接用 jks 安裝目錄裡的 `project-template/.agents/plugins/jks/`。適合不能或不想加檔案的 repository。

專案內版面：

```bash
cp -R /path/to/jks/project-template/.jks /path/to/jks/project-template/.agents /path/to/project/
```

外部版面：

```bash
jks setup --repo /path/to/project
```

`jks setup` 在 `$JKS_HOME/projects/<專案>/` 建立 `checks.json`、`project.md` 與 `settings/`（內容取自 `project-template/.jks/`），不碰 repository，跑完 `git status --porcelain` 仍是空的。已經設定過就什麼都不改。`<專案>` 是主 checkout 資料夾的名稱，兩個同名的 repository 會共用同一個目錄。jks 安裝目錄搬過或只裝了 `herdr-plugin/jks/` 時，用 `JKS_TEMPLATE` 指向 `project-template/`。

然後改三處（外部版面把 `.jks/` 換成 `$JKS_HOME/projects/<專案>/`）：

| 檔案 | 放什麼 |
|---|---|
| `.jks/project.md` | 模型從程式碼讀不出來的事：怎麼跑測試、專案慣例、不能碰的東西。越短越好 |
| `.jks/checks.json` | 腳本關卡要跑的指令；選用的 `tests` 與 `exercise` |
| `.jks/settings/` | 各角色允許與禁止的指令。寫在 `checks.json` 的指令經由執行腳本跑，不必再加；其他要讓工作者與審查者直接執行的指令才加進允許清單 |

**外部版面的檔案位置**

| 東西 | 位置 |
|---|---|
| 檢查、專案筆記、各角色權限 | `$JKS_HOME/projects/<專案>/checks.json`、`project.md`、`settings/` |
| 票 | `$JKS_HOME/projects/<專案>/tasks/<票號>/task.json` |
| 手動附加的設計稿（選用，`design.md`） | `$JKS_HOME/projects/<專案>/tasks/<票號>/design.md` |
| 角色、規則、hook、`run.sh` | jks 安裝目錄的 `project-template/.agents/plugins/jks/` |
| 每輪產生的檔案（筆記、審查結果、`run.log`） | worktree 的 `.jks/tasks/<票號>/` |

角色的提示只寫 worktree 裡找得到的路徑，所以 `jks start` 與每一輪開始前，會把 `checks.json`、`project.md`、票與 `.agents/plugins/jks/` 複製到 worktree 的 `.jks/` 與 `.agents/plugins/jks/`，並在 repository 的 `.git/info/exclude` 加上 `/.jks/` 與 `/.agents/plugins/jks/`，讓它們不會被追蹤或 commit。這些只是工作副本：腳本關卡、權限設定、角色提示、`run.sh` 找指令與票都讀外部那份，工作者改了 worktree 裡的副本不會改變實際執行的內容，副本會在下一輪與送審前被換回；改了票的副本，腳本關卡照樣以 `task-json` 退回。分支上出現 `.jks/` 底下的檔案也會被腳本關卡擋下。

兩種版面同時存在時用外部那份，`jks start` 一開始會印出這次用的是哪個目錄。

**公司電腦安裝與積累（兩階段，不需一開始就多管一個 repo）**

- **Day 1（先跑起來）**：在公司電腦單向 `git clone` 個人 `jks`（只拉工具更新，絕不推公司內容回個人遠端）→ 將 `plugins/` 複製到 `~/.local/share/jks/plugins` 並以絕對路徑掛進 `~/.gemini/config/plugins.json` → 對每個公司 repo 執行 `jks setup --repo <路徑>`。所有公司設定與紀錄都自動留在公司機本機的 `~/.local/share/jks/`，零汙染公司 repo。
- **Day N（需要換機備份或跟同事共享時）**：在公司私有 Git 開一個設定庫（例如 `jks-work-projects`），**只版控 `projects/` 底下的設定**（`checks.json`、`project.md`、`settings/`、自訂檢查腳本），掛載或 symlink 至 `~/.local/share/jks/projects/`。**不要進版控**：`state.db`、`worktrees/`、`tasks/` 暫存日誌，以及各機路徑不同的 `repo.path`（新機器對各 repo 跑一次 `jks setup --repo <本地路徑>` 會自動補寫 `repo.path` 且保留既有設定）。

**3. 裝控制中心面板（選用）**

```bash
/path/to/jks/herdr-app/install.sh --repo /path/to/project --harness agy
```

`--harness` 預設為 `agy`（可選 `agy`、`claude`、`codex`，自動帶入對應預設模型並寫入包含 CLI 路徑的 `PATH` 給 Herdr App 背景分頁使用）。

```bash
herdr-app do layout.switch --name jks
```

`Ctrl-Shift-L` 切回 Herdr 原本的版面。

面板列出狀態資料庫裡所有專案的票（每列以 `<專案>/T-<n>` 標示）以及已跑過 `jks setup` 的外部版面專案，每個動作都在那張票自己的 repository 執行。`--repo` 只決定開票時預設開到哪個專案。工單展開後在 `待審`／`待你` 狀態可直接點「開 worktree」開啟終端機分頁檢視 diff。

## 日常使用

### 開票

三種方式，結果一樣：

- **指令**：`jks new "<標題>"`。
- **跟協調者說**：`jks orch` 啟動單一專案協調者，或用 `jks orch --feature <F-id>`（協調該功能的所有成員 repo）與 `jks orch --global`（協調 `$JKS_HOME/projects/` 下所有已註冊專案），兩者皆可在非 git 目錄啟動；設定檔優先讀取 `$JKS_HOME/settings/orchestrator.json`（`claude` 為 `claude-orchestrator.json`，內建 `claude-orch-guard.sh` PreToolUse 寫入護欄），不存在時回退至範本，寫入邊界限於 `$JKS_HOME/projects/` 與 `$JKS_HOME/features/`（並保護 `features/*/contract/` 契約快照不被直接修改）。支援 `agy`、`claude` 與 `codex`（依 `JKS_ORCHESTRATOR_HARNESS` 或 `JKS_HARNESS` 切換，預設 `agy`），並可傳 `--mode accept-edits|auto|plan`、`--dangerously-skip-permissions` 或環境變數 `JKS_ORCHESTRATOR_MODE` 設定權限模式（`agy` 在 `auto`／`bypass` 同步匯出 `JKS_SETTINGS` 鎖住 shell 白名單；`claude` 對應 `--permission-mode` 並保留寫入護欄；`codex` 以 `-C` 將可寫根目錄鎖在 `$JKS_HOME/projects` 或該專案設定目錄、`auto` 對應 `--approve-for-me`、`plan` 預先注入看板快照、`--dangerously-skip-permissions` 對應 `--dangerously-bypass-approvals-and-sandbox`），用中文描述即可開票並補上驗收條件。
- **面板上方的輸入框**：打標題按 Enter。面板知道不只一個專案時，輸入框左邊會有「→ <專案> ▾」顯示草稿要開到哪個專案，預設是安裝時 `--repo` 指定的那個；點它選別的專案，再按 Enter 就會在那個專案的 repository 跑 `jks new`，草稿以 `<專案>/T-<n>` 出現在清單。面板認得的專案是狀態資料庫裡有票的專案加上安裝時的 repository，目錄已不存在的不列出。只有一個專案時沒有這個選項，跟以前一樣直接開。

草稿要補兩樣東西才能排入，檔案在 `.jks/tasks/<票號>/task.json`（外部版面在 `$JKS_HOME/projects/<專案>/tasks/<票號>/task.json`；`jks new` 會印出完整路徑）：

```json
{
  "scope": { "paths": ["lib/", "tests/"] },
  "acceptance": [
    { "id": "A1", "text": "不傳 max_length 時，輸出與現在完全相同。" },
    { "id": "A2", "text": "傳入 max_length 時，結果長度不超過它，結尾不留分隔符號。", "exercise": true }
  ]
}
```

寫驗收條件的原則：

- 寫**觀察得到的結果**，不寫做法。
- 不寫「測試全過」或指定測試指令。腳本關卡已經會跑 `checks.json`；指定別的指令，審查者可能沒有權限執行，票會卡住。
- 行為要靠實際操作才看得出來的，加 `"exercise": true`。
- `scope.paths` 盡量窄。票要動的檔案都要列進去，否則關卡會擋。

### 啟動與追蹤

- `jks tick` 或面板的「啟動下一張」：啟動優先度最高的排隊票。同時最多 `JKS_MAX_ACTIVE` 張在跑（預設 3）；在 Herdr App / `herdr` 非同步開分頁前會先在 SQLite 寫入佔位租約，連續呼叫 `jks tick` 不會重複啟動同一張票。
- `jks daemon start|status|stop|run`（選用常駐排程器）：啟動 Rust 常駐引擎 `jksd`，透過 `$JKS_HOME/jksd.sock` 集中序列化 SQLite WAL 寫入、自動持續派工排隊票與清理過期租約，並即時推送 `jks watch` 事件；未啟動時（或設定 `JKS_NO_DAEMON=1`）所有指令會自動透明回退為直連 SQLite。
- `jks board`：現在在跑的、等你的（附失敗分類標籤）。
- `jks watch [--since <事件編號>] [--feature <功能>] [--json] [--once]`：從游標串流或讀取新事件，供外部協調者反應狀態變化而不必輪詢 `jks board`。
- Codex 協調者的 `--mode plan` 從看板快照、票據與失敗紀錄規劃。取得快照時會保留租約原狀，一般 `jks board` 仍會回收過期租約。
- `jks show <票> [--json]`：狀態、每輪結果、最近事件，以及失敗分類（`kind`）與遮蔽金鑰後的診斷摘錄（`diagnostic`）。
- 在 Herdr App（`hc`）或 `herdr` 內啟動 `jks orch`（含 `--feature <F-id>` 與 `--global`）會自動把終端機／窗格註冊進 `state.db`，成員 repo 的票結束或轉入 `needs_you` 時會透過 `hc send` 或 `herdr agent prompt` 喚醒對應協調者進行有界分診。
- 完整輸出在 `.jks/tasks/<票號>/run.log`。

### 處理「待你」

`jks show <票>` 或面板會寫卡在哪裡，並自動分類 `kind`（`quota_rate_limit`、`harness_config`、`permission_denied`、`gate_misconfig`、`check_failed`、`worker_blocked`、`review_failed`、`cost_cap`、`interrupted`、`harness_error`）與保存最多 20 行診斷摘錄；協調者分診過程會記錄 `triage-attempted`、`triage-resolved`、`triage-escalated` 事件供 `jks report` 與面板回顧頁追蹤；同一張票同一種 `kind` 只能記一次 `triage-attempted`，第二次會被拒絕，協調者改為交給你。

| 情況 | 做法 |
|---|---|
| 有問題要你回答 | `jks answer <提問編號> --text "…"`，票重新排隊 |
| 實作沒問題，是驗收條件寫錯 | 改主 checkout 的 `task.json`，再 `jks review <票>`。只花審查者的錢 |
| 審查者漏交代測試變更，或證據等級不足 | `jks review <票>` |
| 工作者回報 `BLOCKED`，你已在 worktree 動手解決並 commit | `jks review <票>`。跳過工作者，直接跑腳本關卡與審查者 |
| 想給方向後重跑 | `jks retry <票> "指示"`。工作者會從分支上既有的工作繼續 |
| 工作者缺某個指令的權限 | 自己在 `.jks/settings/` 加上，再 `jks retry` |
| 不做了 | `jks cancel <票>` |

### 核准之後

`review` 表示程式在分支 `jks/<票號>` 上，還沒進主線。合併由你手動做：

```bash
git diff main...jks/T-1
```

```bash
git merge jks/T-1
```

```bash
jks close T-1
```

合併前值得看的三樣東西，都在 `.jks/tasks/<票號>/`：

- `review.json` 的 `not_checked`：審查者自己說沒檢查的部分。
- `unproven.md`：沒有實際驗證的重大發現（有才會出現）。
- 證據等級：只有 `test` 的條件，代表沒有人實際跑過那個行為。

### 回顧

面板的「回顧」頁或 `jks report`：完成數、首輪通過率、花費、時間、重工原因、在兩張以上的票重複出現的失敗、工作者提出的心得。

**被拒絕的指令**也是一個訊號：Claude 的工作者或審查者每次有工具呼叫被權限層擋下，每一筆都記成一個 `refused` 事件（角色、第幾輪、被擋的指令或工具，太長會截斷，看起來像金鑰或 token 的部分會遮成 `[redacted]`），run.log 會多一行寫這次被擋了幾筆（沒被擋就不寫）。單張票看 `jks show <票>` 的「REFUSED TOOL CALLS」；跨票看 `jks report` 的「Refused commands」，依指令前兩個字分組，列出次數與票數，最常見的在最上面。同一個指令一再被擋時，決定要把它包成具名指令、在 `.jks/settings/` 允許它，還是繼續擋。其他 harness 沒有這份清單，所以不會有這類事件。

## 跨 repo 的功能

一個功能要同時改好幾個 repo 時（例如後端 API 與前端），每個 repo 各開一張票，再用「功能」把它們綁在同一份契約上。契約是一組檔案，格式不限：OpenAPI、protobuf、JSON Schema、型別定義檔、請求與回應的範例都可以。jks 只保存快照和它的內容雜湊，不解讀內容。設計與後續階段見 [design-cross-repo-feature.zh-TW.md](design-cross-repo-feature.zh-TW.md)。

### 流程

```bash
jks feature new "登入"                      # 印出 F-1
jks feature add F-1 api/T-3                 # 任何專案的票都可以，一張票最多屬於一個功能
jks feature add F-1 web/T-7
jks feature snapshot F-1 ../api/openapi.yaml ../api/schemas/
jks queue api/T-3 && jks queue web/T-7
jks feature show F-1
```

- **快照**：`jks feature snapshot <功能> <檔案或資料夾>...` 把指定的檔案複製到 `$JKS_HOME/features/F-<n>/contract/`，整個取代上一份。檔案以檔名存放，資料夾以資料夾名稱連同底下的檔案存放。雜湊只看相對路徑與檔案內容，跟來源位置、修改時間、權限無關。
- **還沒有快照的功能**：成員票不能排入（`jks queue`、`jks retry`、`jks review`），也不能 `jks start`；訊息會指名功能和要執行的 `jks feature snapshot` 指令。
- **執行時**：每輪開始前，快照被複製成唯讀的 `.jks/tasks/<票號>/contract/`，工作者與審查者的提示都會指出它在哪裡、工作必須符合它。腳本關卡比對這份副本與快照，不一樣就以 `contract` 失敗退回；下一輪開始前副本會被還原。
- **核准時**：jks 記下這張票核准時對的是哪個雜湊。

### 契約改了

重新執行 `jks feature snapshot`。雜湊變了的話，對舊雜湊核准的票在 `jks feature show` 裡標成 `STALE`，功能退回 `building`。對每張過期的票執行 `jks review <票>`：只重跑腳本關卡和審查者，兩者都對著新的快照，核准後記下新的雜湊。已經 `jks close`（`done`）的過期票也可以這樣重審，核准後回到 `review`，看過再結案一次；它的分支如果已經合併、對基準沒有新的 commit，流程會照現有規則改成跑工作者。

### 功能的狀態

由腳本計算，`jks feature show` 顯示：

| 狀態 | 條件 |
|---|---|
| `draft` | 沒有成員票，或還沒有快照 |
| `needs_you` | 有任何一張成員票在 `needs_you` |
| `ready` | 每張成員票都已核准（`review` 或 `done`），而且核准時對的是目前的雜湊 |
| `building` | 其他情況，包括有過期的票 |
| `done` | 你執行過 `jks feature close` |

`jks feature close <功能>` 只有在 `ready` 時才會接受。合併各 repo 的順序由你決定，合併完再結案。

### 第一階段沒有的

專案的 `contract` 檢查指令、跨 repo 的整合檢查、面板依功能分組、把票移出功能，都還沒有做。成員票取消後功能就到不了 `ready`。

## 把重複的問題變成檢查

jks 沒有另外的原則資料庫。同一個問題出現第二次時，依它的性質放到對應的位置：

| 問題的性質 | 放哪裡 | 效果 |
|---|---|---|
| 機器能判斷對錯（格式、禁用的 API、型別、測試） | `.jks/checks.json` 的 `commands` | 每輪必過，不過就不送審 |
| 不該執行的指令 | `.jks/settings/` 的 deny，或 hook | 當下就被擋 |
| 不該碰的檔案 | 票的 `scope.paths` | 關卡擋 |
| 機器判斷不了，但模型讀程式碼也看不出來（你的意圖、限制、理由） | `.jks/project.md` | 每次都會讀到，所以要短 |
| 只跟這張票有關 | 票的驗收條件或 `jks note` | 只影響這張票 |

回顧頁的「重複出現的失敗」就是找候選的地方。換了模型之後，值得把 `project.md` 裡針對模型弱點寫的規則拿掉試跑一次，不再需要的就刪。

## 設定參考

### task.json

jks 讀的是主 checkout 的 `.jks/tasks/<票號>/task.json`（外部版面是 `$JKS_HOME/projects/<專案>/tasks/<票號>/task.json`）：腳本關卡、審查結果、輪數與花費上限、harness 設定都以它為準。`jks show <票>` 的 `ticket` 一行、終端機介面與面板的票詳情都會列出這個路徑。`jks start` 複製到 worktree 的那份只給角色閱讀；worktree 裡那份被改動，腳本關卡會以 `task-json` 失敗退回，下一輪開始前會換回原本的內容。要改票，改原本那份，再 `jks review` 或 `jks retry`。

| 欄位 | 作用 |
|---|---|
| `scope.paths` | 允許改動的路徑，必填 |
| `acceptance[].id` / `text` | 驗收條件，必填 |
| `acceptance[].exercise: true` | 這條必須實際跑過產品才算通過 |
| `limits.max_rounds` | 最多幾輪，預設 3 |
| `limits.max_cost_usd` | 這次執行的花費上限，到了就停下來問你（暫停後繼續會接續累計，重試重新起算）。只有 Claude Code 回報花費；Codex 與 agy 會記一筆 `cost-unknown` 事件，不會擋 |
| `agents.worker.harness` / `model` / `effort` | 這張票的工作者用誰 |
| `agents.worker.models` / `efforts` | 每輪用不同模型或思考深度，例如 `"a,a,b"`，最後一個會重複 |
| `agents.reviewer.*` | 審查者用誰。想讓不同廠商互相檢查時在這裡換 |
| `agents.<角色>.mode` | 交給 harness 的權限模式。agy 可設 `unattended`。所選 harness 不認得的值會在呼叫模型前被拒絕 |
| `verify.fail_first: false` | 關掉「新測試在舊程式上跑一次」 |
| `verify.allow_silencers: true` | 單票允許行內 lint／型別／跳測消音 |

### checks.json

| 欄位 | 作用 |
|---|---|
| `commands[]`（`name`、`run`） | 腳本關卡依序執行，任何一個失敗就退回 |
| `silencers: false` | 關閉此專案的行內消音關卡（預設開啟） |
| `tests.paths` | 哪些路徑算測試檔。用於既有測試變更的追蹤 |
| `tests.run` | 怎麼跑指定的測試檔，`{files}` 會被換成檔名。用於在舊程式上試跑新測試 |
| `exercise.commands[]`、`exercise.notes` | 關卡不跑。交給審查者，當作允許用來實際操作產品的方式，透過下面的執行腳本跑 |

**配置原則（依專案與本機環境調整，不寫進單張 `task.json`）**：
- `commands[]` 每輪關卡必跑，應保持快且不踩本機資源上限（例如嵌入式 DB 套件撞到 macOS `SHMMNI=32`）。若測試需要連共用本機測試 DB、調整併發數或帶入環境變數，直接包在該專案的 `checks.json` 指令或外部版面 `$JKS_HOME/projects/<專案>/` 的 wrapper 腳本裡。
- 重型或耗時的整合測試套件請拆到 `exercise.commands[]`（用 `"$@"` 支援指定單檔或子集），只在需要的票加上 `"exercise": true` 驗收條目才觸發。

### 用執行腳本跑專案指令

工作者在開發時選跑與變更相關的檢查，交件後由腳本關卡跑完 `commands` 清單。驗收條件標有 `exercise: true`，或單靠測試無法證明結果時，審查者要實際操作產品。兩個角色都用下面的腳本執行設定好的指令。

```bash
bash .agents/plugins/jks/bin/run.sh [--tail N | --full] <名稱> [參數…]
```

- 依名稱在主 checkout 那份 `.jks/checks.json`（外部版面是 `$JKS_HOME/projects/<專案>/checks.json`）的 `commands`、再到 `exercise.commands` 裡找，所以票的分支改不到實際執行的內容。
- 不管從 worktree 的哪個子目錄呼叫，都以 worktree 根目錄為工作目錄，用 `bash -c` 執行。
- 後面的參數以位置參數交給指令：在 `run` 裡需要的地方寫 `"$@"`（或 `$1`、`"${@:-預設值}"`），例如 `"run": "bash tests/try-jks.sh \"$@\""`。參數是分開傳的，裡面就算有 `$(…)` 或 `;` 也不會被腳本執行。
- 先印出指令的輸出，最後一行是 `exit status: N`，並以 N 結束。輸出超過 `JKS_RUN_MAX_LINES`（預設 `200` 行，設 `0` 關閉）時，會將完整輸出寫入 `.jks/tasks/.run-logs/`（唯讀環境改寫暫存檔）並只印出路徑與最後 N 行；加 `--tail N` 只印輸出的最後 N 行再接狀態行；加 `--full` 印出全部輸出。
- 沒給名稱或名稱不存在時，列出所有定義的名稱，什麼都不跑，以非零結束。

工作者與審查者的設定已經放行這支腳本，所以 `checks.json` 裡定義的指令不必再各自加進允許清單，角色也不用自己組 `cd … &&`、管線或 `echo $?`。

### 環境變數

| 變數 | 作用 | 預設 |
|---|---|---|
| `JKS_HARNESS` | 預設的 harness | `agy` |
| `JKS_ORCHESTRATOR_HARNESS` / `JKS_ORCHESTRATOR_MODEL` / `JKS_ORCHESTRATOR_MODE` | `jks orch` 專用 harness（`agy`／`claude`／`codex`）、預設模型與權限模式（`accept-edits`／`auto`／`plan`／`bypass`） | 沿用 `JKS_HARNESS` 與對應預設模型／模式 |
| `JKS_ORCHESTRATOR_EFFORT` | `jks orch` 的思考深度 | harness 的預設 |
| `JKS_WORKER_MODEL`、`JKS_REVIEWER_MODEL` | 預設模型 | 無，必須設定或寫在票上 |
| `JKS_WORKER_EFFORT`、`JKS_REVIEWER_EFFORT` | 預設思考深度 | harness 的預設 |
| `JKS_MAX_COST_USD` | 預設花費上限 | 無 |
| `JKS_HOME` | 狀態、worktree 與外部版面專案目錄（`projects/`）的位置 | `~/.local/share/jks` |
| `JKS_TEMPLATE` | 外部版面用的專案範本（`jks setup` 的來源與角色檔） | jks 安裝目錄的 `project-template/` |
| `JKS_AGY_DEFAULT_AGENT` | 設為 `1` 時連專案內版面也不傳 `--agent`，改由外部注入角色 | 未設 |
| `JKS_FRESH_REWORK` | 設為 `1` 時每輪退回都開新對話，並參考上輪 `impl-notes`。預設僅在連續兩輪出現相同失敗時重開。兩次失敗只知道檢查名稱相同、缺乏相同錯誤的證據時，沿用目前對話。 | 未設 |
| `JKS_RUN_MAX_LINES` | `run.sh` 預設最多印出幾行，超過則截斷並將完整輸出寫入 log 檔（`0` 表示不限制） | `200` |
| `JKS_PRINT_TIMEOUT` | 單次模型呼叫的時限 | `60m` |
| `JKS_NO_DAEMON` | 設為 `1` 時不連常駐排程器，所有指令直連 SQLite | 未設定 |
| `JKS_MAX_ACTIVE` | 同時執行的票數上限，超過時 `jks tick`／`jks start` 回 `AT_CAPACITY` | `3` |
| `JKS_TASK_LEASE` | 一次執行的租約秒數，每輪開始時續約；租約過期仍未續約的執行會被標為中斷 | `14400` |
| `JKS_START_LEASE` | 在 Herdr App 或 `herdr` 非同步開分頁／窗格前，`jks start` 先寫入的佔位租約秒數 | `120` |
| `JKS_CHECK_TAIL` | 腳本關卡某項檢查失敗時，回饋裡附上的輸出末尾行數 | `30` |
| `JKS_PIPELINE_COMMIT` | 設為 `1` 時由流程替工作者提交（Codex 與 agy `unattended` 模式本來就由流程提交） | 未設 |
| `JKS_KEEP_TAB` | 設為 `1` 時票核准後不自動關閉它在 Herdr App 的分頁 | 未設 |

## 指令速查

| 指令 | 用途 |
|---|---|
| `jks setup [--repo <目錄>]` | 把專案設成外部版面，jks 檔案放在 `$JKS_HOME/projects/<專案>/` |
| `jks new "<標題>"` | 開草稿票 |
| `jks queue <票>` | 排入，會先檢查票的格式 |
| `jks tick` | 啟動下一張排隊的票 |
| `jks daemon start\|status\|stop\|run` | 選用的常駐排程器 `jksd`：序列化 SQLite 寫入、自動派工、即時推送事件 |
| `jks start <票>` | 立刻執行指定的票（專案內寫 `<票號>`，跨 repo 寫 `<專案>/<票號>`） |
| `jks show <票>` | 狀態、執行紀錄、最近事件 |
| `jks answer <提問編號> --text "…"` | 回答並重新排隊 |
| `jks retry <票> ["指示"] [--fresh]` | 重新排隊續跑（加 `--fresh` 捨棄先前的對話 ID 重開新對話） |
| `jks pause <票> ["原因"]` | 暫停執行中或排隊中的票，保留 worktree 與已存對話 ID（不觸發 `needs_you`） |
| `jks resume <票> ["指示"] [--fresh]` | 恢復已暫停或等待中的票（預設沿用對話 ID；加 `--fresh` 開新對話） |
| `jks review <票>` | 只重跑審查 |
| `jks note <票> "…"` | 留給下一輪的備註，接在既有備註之後；加 `--replace` 則整段取代（終端機介面與面板編輯備註時用這個） |
| `jks prio <票> <1\|2\|3>` | 改優先度，1 最高 |
| `jks close <票>` / `jks cancel <票>` | 合併後結案 / 取消 |
| `jks board` / `jks report` | 現況 / 摘要（含失敗分類與分診統計） |
| `jks watch [--since <ID>] [--feature <功能>] [--json] [--once]` | 依游標串流或讀取 SQLite 事件 |
| `jks orch [--feature <功能> \| --global] [--mode accept-edits\|auto\|plan] [--dangerously-skip-permissions]` | 啟動協調者（`agy`／`claude`／`codex`；支援單一 repo、跨 repo 功能或全域多專案與權限模式） |
| `jks tidy` | 關掉已結束的票留下的分頁 |
| `jks feature new "<標題>"` | 開功能 `F-<n>` |
| `jks feature add <功能> <票>` | 把票加進功能 |
| `jks feature snapshot <功能> <檔案或資料夾>...` | 取代契約快照並記下雜湊 |
| `jks feature show <功能>` / `jks feature list` | 功能的狀態、契約、成員 / 所有功能 |
| `jks feature close <功能>` | `ready` 的功能結案 |
| `jks task …` / `jks state …` | 低階的票與狀態指令（協調者與腳本使用） |

`<票>` 在專案資料夾裡可以只寫票號，在別處寫 `<專案>/<票號>`。

## 用 jks 開發 jks

這個 repo 也用 jks 跑票。`.jks/` 存放檢查與權限設定。Codex 建立 worktree 時需要實體的 `.agents/` 目錄，因此只有 `.agents/plugins/jks` 透過符號連結共用模板裡的外掛。

- 腳本關卡跑五項：所有 shell 檔的語法（`syntax`）、不得用 bash 4 才有的語法（`bash3`）、JSON 檔格式（`json`）、Rust 單元測試（`rust-test`）、整套測試（`tests`）。
- 工作者與審查者不能直接執行 `jks`（會動到你真正的狀態目錄）。要操作 CLI 時用 `bash tests/try-jks.sh <參數>`，它使用暫存的狀態目錄；加 `--home <目錄>` 可以跨多次呼叫重用同一份狀態。
- **有票在執行時不要合併到 `main`**。流程腳本從主 checkout 執行，執行到一半被改掉可能讓那次執行出錯。
- 腳本關卡擋下票對 `.jks/checks.json`、`.jks/settings/` 與 `.agents/plugins/jks/` 的改動。這個 repo 的角色提示存放在 `project-template/.agents/plugins/jks/`，審查時須留意該目錄的改動。

## 目前的限制

- **各 harness 的驗證程度不同**。Claude Code、Codex 與 agy 皆有用真實模型跑完過整張票（含退回重做與審查者結構化輸出）；agy 外部版面另以 `gemini-4-neon-medium` 實跑通過一張完整票據。
- **外部版面實測範圍**：Claude Code、Codex 與 agy 的轉接層各用假的 `claude`、`codex`、`agy` 跑完過整張票（工作者、腳本關卡、審查者、判定）；真實模型目前僅驗證過 `agy` 一張完整票據，Claude Code 與 Codex 尚未在外部版面用真實模型跑過。`jks orch` 在外部版面尚未實測。
- **agy 外部版面需掛載全域保護外掛**：外部版面下工作區只放 `bin/run.sh`（不放 `plugin.json`），`agy.sh` 直接從外部注入角色提示與 `rules/AGENTS.md` 且不帶 `--agent`。請在 `~/.gemini/config/plugins.json` 以**絕對路徑**指向穩定的 `plugins` 目錄（實測 `agy 1.5.20` 不展開 `~/`；若常在 `jks` checkout 切換分支，建議複製到 `~/.local/share/jks/plugins` 等穩定路徑）以載入 `plugins/jks-guard`（僅在 `JKS_ROLE` 有值時啟用，對角色採工具預設拒絕白名單、路徑邊界與 shell 防護，不影響非 jks 對話）。`plugins/first-principles`（含 5 條工程公理與互動專用 `record-decision` 四層分流 skill）可一併載入或在 `plugins.json` 以 `"exclude": ["first-principles"]` 關閉（已實測驗證）。
- **Claude Code 這條路徑沒有作業系統層級的沙箱**，靠的是允許清單與 hook。 主 checkout 的 `checks.json`、設定與票只擋得住分支上與 worktree 內的修改；工作者查得到主 checkout 的路徑，刻意去改並不會被擋。
- **Codex 的沙箱不能寫 `.git`**，所以用 Codex 當工作者時由流程在每輪結束後代為 commit。
- **agy 只要有一個指令不在允許清單，那一輪就沒有輸出**。轉接層會回報成失敗，並在 `.err` 檔寫出是哪個指令。
- **agy 的 `unattended` 模式是選用的**：帶上 `--dangerously-skip-permissions --sandbox`，所有工具呼叫自動核准，hook 的拒絕清單照常生效。這個沙箱不會擋寫到專案資料夾以外，啟用前請先衡量。
- **合併與推送的人類邊界**：在 `jks` 背景任務角色（`JKS_ROLE` 有值）下，`git push`、開／合 PR、deploy 與 `git reset --hard` 一律硬拒絕（沒有合併佇列）；一般互動對話（未設 `JKS_ROLE`）在專案內版面放行常規 `git push` 與 `gh pr create/merge/close`（依對話授權執行、不再連彈確認窗），僅對破壞性／上線／繞過防線指令（如 `git push --force/-f`、`git reset --hard`、`deploy`、`sudo`、`--no-verify`）觸發 `force_ask`。
- **排程是手動觸發**：`jks tick` 一次啟動一張，沒有常駐的排程器。
- **幾項關卡只用假模型測過**：花費上限、金鑰掃描、同樣失敗兩次的處理。
- **worktree 與分支不會自動清除**。
