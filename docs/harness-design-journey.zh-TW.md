# Harness 設計演進完整紀錄：從重型多角色構想到「保留 `jks`＋實證增量落地」

> **日期**：2026-11-29  
> **狀態**：已完成實測 A、增量 1–3 實作、兩輪紅隊審查修正、真實模型端到端驗證與穩定外掛部署  
> **適用範圍**：個人多端（MBP / Mac mini 多個 side projects）＋ 公司工作環境（多模組 legacy repos，設定與紀錄全留本機／公司私有庫，零回寫個人 `jks` repo）

---

## 一、最終定案結論（TL;DR）

經歷多輪第一性原理辯論、兩次 Fable-5.2 獨立審查與本機 `agy 1.5.20` 真實量測，我們**放棄「清空重寫 `jks`」的激進方案**，轉而落地一套**已被實測驗證、零目標 repo 汙染、可獨立開關做 A/B 對照**的增量架構：

1. **保留既有 `jks` 管線**：不刪除既有的 ~4,600 行實作與 ~2,850 行測試（含 fail-first、secret 掃描、受保護路徑、跨 repo contract snapshot、Claude Code / Codex 轉接層、單票成本上限與人工 push/merge 邊界）。
2. **以實測檢驗前提（實測 A）**：在本機 `agy 1.5.20` 實測未重現「自訂 `--agent` 必燒 4x 額度」（但 `N=1` 單次測試亦不足以宣稱特定百分比節省），因此不以未驗證的成本假設作為拆除多角色的理由。
3. **增量 1 — 全域自包含外掛 `plugins/jks-guard`＋解鎖 `agy` outside layout**：outside layout 工作區只留 `bin/run.sh`（不放 `plugin.json`），`agy.sh` 從外部注入角色與 `rules/AGENTS.md` 且不傳 `--agent`；`jks-guard` 在 `JKS_ROLE` 未設時靜默，啟用時以 `matcher: "*"` 實施角色工具預設拒絕白名單、worktree／受保護路徑邊界、唯讀角色 shell 寫檔防護，且完全自包含可複製至 `~/.local/share/jks/plugins` 穩定掛載。
4. **增量 2 — 外部 Gate 消音掃描＋Hook 繞過防護**：新增 `silencers.sh`（支援 `--range` 與 `pre-commit` 用的 `--staged`，含改名檔 `AMR` 偵測、不打既有舊債與文件、不自打自身、可 opt-out）；在 `pretool-guard.sh` 補擋 `--no-ver*`、`-n`/`-nm`/`-an`、`core.hooksPath`，維持人工 push/merge 政策。
5. **增量 3 — 精簡 5 條第一性原理常駐外掛 `plugins/first-principles`**：零 custom agent、零 `.jks/` 雜訊、納入 legacy repo 漸進式可驗證性（第 5 條），並實測可於 `~/.gemini/config/plugins.json` 用 `"exclude": ["first-principles"]` 獨立開關供後續 A/B 基線對照。

---

## 二、思路演進的 10 次關鍵轉折

| 階段 | 當時起點／主張 | 遭遇的反例、審查或實測證據 | 最終轉向與收斂 |
|---|---|---|---|
| **1. 起點：重型多角色構想** | 參考 `Orca Bots`（Main / Dev / QA 三角色、多份規則檔、4 區 `mem` CLI、SQLite 票務） | Orca 經過第三方雲端、自動寫 `MEMORY.md` 易失控；技術型記憶庫容易過時誤導模型 | 拒絕以 Orca 當底座，不建自動寫入型 `MEMORY.md` |
| **2. 吸收 `pstack` 精髓** | 以為核心在於下游編排外殼 | `pstack` 關鍵在 **Deep First, Then Fast**、**Encode Lessons in Structure**、依任務型態分流與實物驗證 | 把重心拉回上游問題定義與「把教訓編進結構化檢查」 |
| **3. 誤信「`agy` custom agent 必 4x」** | 看到社群討論稱 custom agent / `agents/` 以 4x 燒額度，一度主張立刻拔除 `jks` 所有角色與管線 | Fable-5.2 第一輪審查指出：本機 `agy` binary 與 changelog 查無 4x 依據，且本機既有 `firebase` plugin 本來就帶 agent | **停止憑傳聞動刀**，改以本機實測 A 驗證 |
| **4. 釐清「模型無法繞過的防線」** | 一度將 `PreToolUse`、`--sandbox`、`Stop` hook 稱為「四層無法繞過防線」 | Fable-5.2 指出：`--sandbox` 只限終端不含寫檔工具、`Stop` hook 跑在 agent session 且熔斷後放行、公司 repo 無權管 CI | 誠實區分**機器強制層**（外部 `checks.sh`、default-deny `PreToolUse`、人類 merge 門檻）與**模型自律層** |
| **5. 解決「規則膨脹 vs 個人進化」** | 質疑「10–12 條原則哪夠？未來累積上百上千條怎麼辦？」 | 將「常駐公理」與「專案規格／Linter／判例」分層；過度龐大的常駐規則與 Active Skills 會稀釋注意力 | 壓縮為 **5 條不可再減公理**（常駐 `O(1)`）；可機器判定的規則下沉到 Linter/Gate；專案知識留各專案 `docs/specs/` |
| **6. 納入 Legacy Repo 現實** | 思考多數實戰專案為既有 legacy repo，如何在不掀桌的前提下導入 agentic workflow | 單次任務大改架構風險高且難審；但放任舊反模式會被模型複製 | 寫入第 5 條公理：**在 touched scope 內漸進提升可驗證性、標記 legacy 反模式、大型結構債另開 PR** |
| **7. Fable-5.2 第一輪紅隊審查** | 原本提案打算 Phase 0 直接清掉 `jks`、用 `ship` 讓 agent 建/合 PR、建跨專案 `precedents/` + FTS5、加 5 秒 `Stop` hook | 審查點出：違反「無失效證據不重寫」、悄悄反轉人工 push/merge 政策、`precedents/` 有公司程式碼外洩合規洞、5 秒 `Stop` hook 在 Flutter 等冷啟動環境不切實際 | **採納「保留 `jks`＋實測 A＋增量 1–3」**；釐清 `jks` 僅是安裝到各機器的通用工具，公司資料留公司本機／私有庫 |
| **8. 實測 A＋增量 1–3 實作與踩坑** | 實測 `agy 1.5.20` 額度與 `plugins.json` 掛載機制 | 實測發現：(1) 未重現 4x 額度；(2) `agy 1.5.20` 的 `plugins.json` **不展開 `~/`**，必須用絕對路徑；(3) `agy` 寫檔工具名為 `write_file`（參數 `Path`）；(4) `agy plugin disable` 不管 `plugins.json` 項目，須用 `"exclude"` | 全面改用真實觀測到的介面實作並以活體探針與真實模型 `jks start` 跑通整張票（含 `agy` reviewer 首輪合法 `structured_output`） |
| **9. Fable-5.2 第二輪程式碼審查** | 初版增量交付後，請 Fable-5.2 靜態審查未提交 diff | 抓出 3 個實質漏洞：(1) `--diff-filter=AM` 會漏掉改名檔 `R`；(2) 不傳 `--agent` 後 `reviewer` 失去工具白名單且可用 shell 重導向/`sed -i` 寫檔；(3) outside layout 移除 worktree plugin 後遺漏 `rules/AGENTS.md`。另指出 `repo` layout 重複記 `JKS_CMD_LOG`、`-nm`/`--no-veri` 漏網、`jks` 自打、`plugins.json` 指 dev checkout 與 `N=1` 統計過推 | **全數修正 3 項必修與 4 項次要問題**：`silencers.sh` 改 `AMR`＋單字元字元類防自打、`jks-guard` 升級 `matcher: "*"` 角色白名單預設拒絕＋唯讀 shell 防護＋`JKS_LAYOUT=repo` 去重、`agy.sh` 外部注入 `rules/AGENTS.md`、更正實測 A 統計解讀 |
| **10. 自包含遷移與最終驗證** | 準備將 `plugins/` 複製到 `~/.local/share/jks/plugins` 穩定掛載 | 檢查發現 `jks-guard` 原本用 `../../../project-template/...` 委派 shell guard，複製出 repo 後會斷裂 | 將 `plugins/jks-guard/hooks/pretool-guard.sh` 改為**完全自包含**、補上異地複製單元測試，完成 `~/.local/share/jks/plugins` 部署與活體探針驗證 |
| **11. Herdr 整合與控制中心增量修補** | 盤點 `herdr-app` 控制中心（`jks-centre`）是否需重設計並與新版 `agy` 接軌 | 389 行既有面板架構與保留管線高度吻合，不需重寫；實查發現 3 個接縫（`install.sh` 缺 GUI `PATH` 與 `agy` 預設、`orch.sh` 寫死 `claude`、`setup` 新專案未進面板）與 `agy` token 未映射 | 不重設計面板，直接落實 4 項增量修補（`agy.sh` `.usage` 映射、`install.sh --harness`＋`PATH`、`orch.sh` 支援 `agy`/`claude`、`setup.sh`/`ui_json.py` 自動發現＋抽屜「開 worktree」），166 tests（含 Node）零略過全數通過 |

---

## 三、已驗證事實 vs 暫緩項目（誠實邊界）

### 已實測驗證
- **實測 A（`agy 1.5.20`）**：小額 1-turn 實驗兩組均落於 ~1% 單次扣額階梯下限；大額 2-turn（~110 KB 語料，`gemini-4-neon-high`）實驗未重現 4x（`5h` bucket 實測比值 `1.368x` 絕對值／`1.417x` 單位成本，但屬 `N=1` 且系統提示與工具集不同，不外推為固定節省百分比）。
- **自動化測試**：`bash .agents/plugins/jks/bin/run.sh tests` 全數通過（**166 tests OK, 0 skipped**，含 Node 驅動的 `jks-centre` 測試、改名檔消音、純改名舊債不誤報、零自打、`pretool-guard` 繞過指令、`agy` outside layout 規則注入與 token 累計、`jks orch`、`jks setup` 面板自動發現、`jks-guard` 預設拒絕與異地複製自包含測試），`syntax`、`json`、`herdr-app check`、`agy plugin validate` 均為 0 錯誤。
- **真實 `agy 1.5.20` 活體探針**：
  - 穩定路徑 `~/.local/share/jks/plugins` 載入成功；`JKS_ROLE=reviewer` 下 `read_file` 放行、`search_web` 拒絕、`cat hello.txt > copy.txt` 拒絕；`JKS_ROLE` 未設時一般寫檔不受影響。
  - `~/.gemini/config/plugins.json` 加上 `"exclude": ["first-principles"]` 後，確認公理停止載入而 `jks-guard` 仍持續阻擋寫檔。
- **真實模型端到端票據**：在零 `.jks/`/`.agents/` 的暫存 repo 上以 `gemini-4-neon-medium` 跑完 `jks start T-1`（Round 1 觸發 `uncommitted` 退回 → Round 2 於 `scope.paths` 內自癒 → `agy` reviewer 首輪輸出合法 `structured_output` 且 `evidence: exercised 1, test 1, none 0` → `APPROVED jks/T-1 @ a55aeab`，主 repo 與分支零汙染）。

### 明確暫緩（等真實任務數據再決定）
- **不刪除既有 `jks` 管線**：待 5–10 個真實任務跑完 A/B 對照（開／關 `first-principles`、對比現行流程）有客觀數據再決定刪減。
- **不引入全域 `Stop` hook 同步快檢**：避免每次互動純問答與 Flutter 等慢冷啟動專案受阻。
- **不建跨專案 `precedents/`＋FTS5 與自動化 `ship` PR 合併**：避免公司程式碼外洩合規風險，並維持「push／建 PR／合併／部署由人類執行」的既有安全邊界。
- **不自動掃 `.json` 設定檔變更**：`silencers.sh` 聚焦於程式碼行內消音指令，設定檔放寬仍由 PR/reviewer 審查把關。
- **不重設計 `herdr-app` 控制中心**：現有 4 分頁架構已符合實戰觀測需求，已完成 `agy` token、GUI `PATH`、`orch`、外部專案發現與「開 worktree」修補。
