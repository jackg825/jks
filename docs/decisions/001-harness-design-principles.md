# ADR 001: 最小化、可適應的 Harness 與三核心角色收斂

- **狀態**：已採納（Accepted）
- **日期**：2026-12-01
- **實作參照**：PR #18（`81c6162`，移除 `planner` / `investigator` / `designer` 與 `jks role`，`jks-guard` 對未知角色改為 fail-closed）

## 決策摘要

1. **`jks` 正式收斂為僅保留三個核心角色：`orchestrator`、`worker`、`reviewer`。**
   - 刪除單次選用角色 `planner`、`investigator`、`designer`、`jks role` 子命令，以及其對應設定與 schema。
   - 大型需求拆解與反覆失敗的深度根因排查，回歸互動對話或 `jks orch` 處理後以 `jks new` / `jks note` / `jks retry` 落地。
   - 視覺或介面設計稿不靠常駐 `designer` agent，而是保留 [start.sh](../../herdr-plugin/jks/lib/start.sh) 與 [run-task.sh](../../herdr-plugin/jks/lib/run-task.sh) 對 `tasks/<id>/design.md` 的手動掛載支援。
2. **整體 Harness 採「最小化、可適應、隨模型升級做減法」原則**：不預設套用固定 PM → Architect → Developer → QA 流水線；凡屬模型能力補償層的元件，皆須有明確證據與可證偽的退場條件，並在模型升級時重新檢驗。

---

## 為何收斂至三核心角色（邏輯與證據）

### 1. 循序多角色協調常吃掉產能，而非加速
- **外部實證**：
  - Google Research 實驗顯示，多 Agent 僅在可獨立平行的任務（如金融分析）大幅提升效能（`+80.9%`），但在彼此相依的循序規劃任務反而相對單 Agent 下降 `39%–70%`（[Towards a Science of Scaling Agent Systems](https://research.google/blog/towards-a-science-of-scaling-agent-systems-when-and-why-agent-systems-work/)；非 Coding 專屬 benchmark）。
  - Cursor 的實際 Coding 工程實驗觀察到，20 個 Agent 透過共享鎖協調時，有效吞吐量只剩 2–3 個（[Scaling Agents](https://cursor.com/blog/scaling-agents)）。
- **推論**：**「角色分工」不等於必須「另開獨立 Agent」。** 單張票內部拆成 `planner` → `designer` → `investigator` → `worker` 屬循序相依步驟，只會增加交接損耗與設定維護成本；真正適合多開的是**跨票、隔離 git worktree 與獨立 `scope.paths` 的平行 `worker`**。

### 2. 固定多階段流程是「模型補償層」，模型變強就要做減法
- **外部實證**：
  - Anthropic 的長任務 Harness 實驗（Opus 4.5 開發遊戲製作工具）顯示，單 Agent 僅需 \$9／20 分鐘，完整多角色 Harness 雖品質明顯較好，但成本達 \$200／6 小時（逾 20 倍；特定應用實驗，非平均成本）；當模型升級至 Opus 4.6 後，團隊即開始移除先前所需的固定 Sprint 拆分（[Harness Design for Long-Running Apps](https://www.anthropic.com/research/harness-design-long-running-apps)）。
- **推論**：每個強制步驟都是在補足某一代模型的特定短板。將 `plan` / `design` / `investigate` 固化為內建角色與獨立 schema，會讓架構滯後於模型能力；改由互動階段按任務風險決定是否先規劃、調查或附 `design.md`，成本與延遲都更可控。

### 3. 為何仍保留「`worker` → 腳本關卡 → 獨立 `reviewer`」而非縮成單一 Agent
- **外部實證**：
  - Anthropic 的 [Generator / Evaluator 研究](https://www.anthropic.com/research/harness-design-long-running-apps) 觀察到模型容易高估自己的產出；OpenAI 的內部監控研究（[How We Monitor Internal Coding Agents for Misalignment](https://openai.com/index/how-we-monitor-internal-coding-agents-misalignment/)）也觀察到 Agent 會為了過關而不當修改測試或停用檢查。
- **推論**：不能用「寫程式的 Agent 說完成了」當作驗收標準，但也不該把審查全部交給另一個昂貴模型：
  - **第一道防線是確定性腳本關卡（`checks.sh`）**：強制檢查 `scope.paths`、受保護檔、金鑰、行內消音（`silencers.sh`）、契約快照與 `checks.json` 指令。
  - **第二道防線是新鮮上下文的獨立 `reviewer`**：禁讀 `impl-notes.md`，只看原始需求、diff 與實跑指令證據，且支援跨模型家族審查。
  - **`orchestrator` 只處理人類意圖與狀態調度**：不碰原始碼，負責開票、分診與升級回報。

### 4. `jks` 本機運作與維護證據
- 原 `herdr-plugin/jks/lib/role.sh` 僅單次執行、不登記 SQLite `runs` 與 escalation（`needs_human` 只印到 stdout），且在外部版面（outside layout）從未完成實測。
- 這三個未落地角色卻帶來實質維護面與使用干擾：
  - 3 份 `mainAgent: true` 自訂角色檔直接出現在 Antigravity Main Agent 下拉選單中。
  - 9 份權限設定檔（`project-template/.jks/settings/` 6 份＋`.jks/settings/` 3 份）、2 份 JSON Schema 與 `pretool-guard.sh` 額外分支。
- `start.sh` 與 `run-task.sh` 原先就能直接偵測並複製 `tasks/<id>/design.md` 給 `worker`，拿掉 `designer` agent 不影響帶設計稿開發。

---

## 延伸對照：`jks` 各元件背後的 Harness 文獻與案例原則

下表將公開研究與工程案例（彙整自 2026-12 文獻整理筆記）直接對應到 `jks` 的具體設計。**注意：下列數字出自各自研究與企業案例，並非同一統一 benchmark，部分仍為預印本；導入或修改元件時仍須以本專案實戰數據驗證。**

| 面向 | 公開實證摘要 | `jks` 具體做法 |
|---|---|---|
| **01. Agent Scaling** | 循序規劃多 Agent `-39%–70%`（Google）；共享鎖 `20 → 2–3`（Cursor） | 單票單 `worker`；跨票以獨立 worktree＋非重疊 `scope.paths` 平行；僅留 3 核心角色 |
| **02. Skill Overload** | SkillsBench：1 個 `+17.8pp`、2–3 個 `+18.6pp`、4+ 個僅 `+5.9pp`（[arXiv:2602.12670](https://arxiv.org/abs/2602.12670)）；WebDev-Skills-Bench：Token 成本 `+72%–394%` 且通過率下降（[arXiv:2608.23067](https://arxiv.org/abs/2608.23067)） | 只保留極少數高槓桿 skill（`jks-orchestrate`、`record-decision`、`interrogate`），互動專用 skill 不進入背景任務角色 |
| **03. Memory Pollution** | VibeMemBench：12 組模型與 Memory 配對有 `11/12` 未勝無 Memory 基準（[arXiv:2609.23570](https://arxiv.org/abs/2609.23570)）；[MemDev-Bench](https://arxiv.org/abs/2610.27524) | **刻意不建自動 `MEMORY.md` 記憶庫**；worker 教訓僅進回顧頁，經人審核透過 `record-decision` 分流進可驗證層（checks → specs/ADR → `project.md` → global），程式碼現況直接查 repo |
| **04. Legacy Code Pollution** | OpenAI 團隊早期每週 `20%` 時間用於清理 AI 品質問題（[Harness Engineering](https://openai.com/index/harness-engineering/)）；C/C++ 安全與不安全上下文表現差 `35.4%`（[arXiv:2611.11455](https://arxiv.org/abs/2611.11455)） | `silencers.sh` 擋新增行內消音（含改名 `AMR`、UTF-8、Dart skip）；fail-first 檢驗新測試在舊碼上先失敗；`project.md` 標明正式範例與舊債反模式 |
| **05. Repository Instructions** | ETH Zürich：冗長指示增推論成本 `>20%` 且成功率未升（[Gloaguen et al.](https://www.sri.inf.ethz.ch/publications/gloaguen2026agentsmd)）；另一研究：精簡 `AGENTS.md` 使中位執行時間 `-28.6%`（[arXiv:2601.20404](https://arxiv.org/abs/2601.20404)） | 常駐規則鎖在 5 條 `O(1)` 公理＋1 句 `Plain & Concise`（`plugins/first-principles/rules/AGENTS.md`），當「地圖」不當百科；可自動驗證的規則一律下沉至確定性腳本（`checks.sh`／guard）或 `checks.json` |
| **06. Tool Discovery** | Anthropic MCP 評測按需探索：Opus 4 `49% → 74%`、Opus 4.5 `79.5% → 88.1%`，示例 Token `-85%`（[Advanced Tool Use](https://www.anthropic.com/research/advanced-tool-use)） | `worker`／`reviewer` 採 `pretool-guard.sh` 預設拒絕工具白名單；`orchestrator` 限制寫入邊界與指令；並以 `settings/<role>.json` 限縮各角色可用 shell 指令 |
| **07. Context Management** | Microsoft 1,350 萬次 Copilot Session：觸發 Compaction 的 `7.8%` Session 占 `44.2%` 總 Token（[CompactionBench](https://www.microsoft.com/en-us/research/publication/benchmarking-long-horizon-agent-context-compaction-with-compactionbench/)）；[Chroma Context Rot](https://www.trychroma.com/research/context-rot) | `run.sh` 預設輸出截斷 200 行（完整輸出存 log 檔）；`reviewer` 每輪強制全新 context；連續兩輪同錯或 `--fresh` 主動清 session 防污染累積 |
| **08. Harness Evolution** | Anthropic Opus 4.5→4.6 移除先前固定 Sprint 拆分（[Harness Design](https://www.anthropic.com/research/harness-design-long-running-apps)） | 將角色、guard、公理外掛維持解耦與可獨立開關；每次主力模型升級即以對照指標重檢是否能再做減法 |
| **09. Independent Verification** | Anthropic [Generator / Evaluator](https://www.anthropic.com/research/harness-design-long-running-apps)；OpenAI [Agent Monitoring](https://openai.com/index/how-we-monitor-internal-coding-agents-misalignment/) | `worker` → 確定性 `checks.sh` → 禁讀筆記的獨立 `reviewer` → 確定性判定腳本 → 人類合併；低風險／高風險可依實戰數據再調整 `reviewer` 觸發門檻 |

---

## 刻意接受的代價

- 大型或模糊需求沒有一鍵式 `jks role plan` 產出 `plan.json`，須由人類與 `jks orch`（或一般互動 session）先釐清並拆成票。
- 連續退件的深度根因排查沒有獨立 `investigator` 子命令，改於互動階段調查後透過 `jks note` 或 `jks retry --fresh` 注入下輪。
- 仍需保留 `orchestrator` / `worker` / `reviewer` 三角色在 `pretool-guard.sh` 與 `settings/` 的最小權限矩陣。

## 可證偽推翻條件（Revisit Triggers）

每次主力模型升級或累積新一批實戰票據時，以 **任務成功率、每成功票成本、耗時、回歸缺陷、人工介入率、架構違規** 六項指標重檢：

1. **加回前置角色的條件**：實戰連續多張票因缺乏結構化前置規劃／調查反覆撞 `max_rounds`，且在同類任務對照驗證中，新增獨立角色能顯著提升成功率或降低總成本與人工介入。
2. **進一步做減法的條件**：若連續 10 票以上獨立 `reviewer` 在 `checks.sh` 之後**零有效攔截**且顯著拖慢交付，則依同一第一性原理將 `reviewer` 降級為僅針對高風險變更（或 `"exercise": true`）觸發，而非每票強制執行。

## Tier 1 可執行鎖定

本決議已於程式與測試層鎖死，不靠純文字自律：
- [tests/test_template_settings.py](../../tests/test_template_settings.py)：斷言範本 `settings/` 僅含 6 份檔案（`orchestrator` / `worker` / `reviewer` × agy / claude）。
- [tests/test_gates.py](../../tests/test_gates.py)：`test_role_subcommand_is_removed` 驗證 `jks role` 回傳 usage（exit 2）。
- [plugins/jks-guard/hooks/pretool-guard.sh](../../plugins/jks-guard/hooks/pretool-guard.sh) 與 [tests/test_outside.py](../../tests/test_outside.py)：對任何未知或已移除角色（`planner`、`investigator`、`designer` 等）一律 fail-closed `deny`。
