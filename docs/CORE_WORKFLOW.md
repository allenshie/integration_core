# 核心工作流程（分層與客製化）

本文件目標是協助使用 integration core 的開發者快速理解：
1. 系統整體如何運作。
2. 需求變動時該從哪一層進行客製化。
3. 如何替換預設實作並驗證是否生效。

## 最短上手路徑

1. 先看「第一層：Workflow Runner 外層流程」，建立全局觀。  
2. 再看「第二層：Loop Task（PhaseTask）」，理解 phase 切換與 pipeline 選擇。  
3. 最後看「可客製化點與替換方式」，依需求選擇調整點。  

若你只需要修改「某個 phase 跑哪條 pipeline」，優先調整 `pipeline_schedule.json`；
若你要改行為邏輯，再替換對應 `*_ENGINE_CLASS`。

## 第一層：Workflow Runner 外層流程

外層流程可視為三步驟：

1. `set store`  
啟動 edge 通訊 adapter，持續接收 edge 推理結果並更新 store/context。  
同一個 adapter 同時負責 phase publish（預設跟隨 `EDGE_EVENT_BACKEND`，可由 `PHASE_PUBLISH_BACKEND` 覆寫）。

2. `build_workflow`  
建立兩個核心任務：
- `InitPipelineTask`：初始化 pipeline，建立 phase 與 pipeline 的映射註冊。
- `LoopTask`（內含 `PhaseTask`）：主循環任務。

3. `WorkflowRunner.run`  
先執行初始化任務；初始化完成後，才會進入 loop 任務並重複執行。

## 第二層：Loop Task（PhaseTask）流程

每一輪 loop 主要邏輯如下：

1. 執行 `BasePhaseEngine`（或其子類）取得當前 phase。  
2. 若 phase 改變，觸發 phase change 事件處理（如通知外部系統）。  
3. 需要時推播 phase：phase 改變時，以及每 `PHASE_HEARTBEAT_SECONDS` 秒重送一次（backend 見 `docs/ENV.md`「phase 與 matching 廣播」）。步驟 1～3 記錄在 `phase` 健康節點。  
4. 依當前 phase 從 registry 取得對應 pipeline task。  
5. 執行該 pipeline task；各節點的健康狀態見 `docs/HEALTH.md`。  

主循環間隔由 `LOOP_INTERVAL_SECONDS` 控制。

## 第三層：Pipeline Task 與 Task/Engine 關係

在 integration core 中：

1. phase 只決定「執行哪條 pipeline task」。  
2. pipeline task 由多個節點 `Task` 組成（例如 ingestion、tracking、rules、dispatch）。  
3. `Task` 本身是流程節點封裝；實際業務邏輯由對應 `Engine` 類執行。  

可將職責理解為：
- `Workflow/Task`：編排與流程控制。
- `Engine`：可替換的實作邏輯（插件化擴充點）。

## 補充：FormatConversionTask 的角色

在正式的 MC-MOT 流程中，`FormatConversionTask` 位於 `MCMOTTask` 與
`RuleEvaluationTask` 之間：

`IngestionTask -> MCMOTTask -> FormatConversionTask -> RuleEvaluationTask -> EventDispatchTask`

它的責任不是做規則判斷，而是把 tracking / edge event 的輸出整理成規則引擎可直接
消費的 `rules_payload`。

常見輸出包含：
- `overall_metadata`
- `mcmot_data`
- `camera_data`
- `object_id_mapping`

不同場域若對 `overall_metadata` 或 schema 有額外要求，應優先考慮替換
`FORMAT_STRATEGY_CLASS`，而非把資料修補邏輯放進規則引擎。

## Pipeline 排程設定

`PIPELINE_SCHEDULE_PATH` 指向 `pipeline_schedule.json`，用於定義：
1. 有哪些可用 pipelines。
2. 每個 phase 要執行哪條 pipeline。
3. 每個 phase 的節流頻率（`interval_seconds`）。

### 範例

```json
{
  "pipelines": {
    "working": {
      "class": "integration.pipeline.tasks.pipelines.mcmot_pipeline:MCMOTPipelineTask"
    },
    "warehouse_modeling": {
      "class": "smart_warehouse_app.app.pipelines.warehouse_modeling:WarehouseModelingPipelineTask"
    }
  },
  "phases": {
    "working": { "pipeline": "working", "interval_seconds": 5 },
    "non_working": { "pipeline": "warehouse_modeling", "interval_seconds": 300 }
  }
}
```

說明：
- `phases.<name>.pipeline`：對應 `pipelines` 內 pipeline 名稱。
- `phases.<name>.interval_seconds`：該 phase 的執行節流秒數（可省略）。

## 可客製化點與替換方式

### 1) Phase 判斷策略（何時切 phase）

- 可調整點：`PHASE_ENGINE_CLASS`、`SCHEDULER_ENGINE_CLASS`
- 適用情境：需要根據場域訊號（例如設備狀態）判斷工作階段，而非固定時間窗。
- 風險：phase 名稱與 schedule 不一致時會找不到對應 pipeline。

### 2) Phase 對應 Pipeline（每個 phase 跑什麼）

- 可調整點：`pipeline_schedule.json`
- 適用情境：working/non_working 要跑不同 pipeline 或不同執行頻率。
- 優點：不改程式碼即可生效，是最低風險調整入口。

### 3) 節點實作邏輯（Task 背後的 Engine）

- 可調整點：各種 `*_ENGINE_CLASS`（如 `RULES_ENGINE_CLASS`、`EVENT_DISPATCH_ENGINE_CLASS`）
- 適用情境：需要替換預設邏輯以符合專案場景需求。
- 重點：Task 不需重寫，通常只替換 Engine 即可。

### 4) 格式轉換策略（FormatConversionTask 背後的 Engine）

- 可調整點：`FORMAT_STRATEGY_CLASS`
- 適用情境：規則引擎或下游模組需要特定 schema，例如額外的 `location_id`、
  `signal_groups`、或場域特定 metadata。
- 建議方式：以自訂 format engine 繼承或替換預設 `DefaultFormatEngine`，重用既有欄位
  整理邏輯，並補足場域 metadata。
- 不建議做法：在 `RuleEngine` 內回頭修補格式，這會讓規則層同時承擔資料整形責任。

### 5) 輸入/輸出協議

- 可調整點：edge events backend、phase publish backend、dispatch engine。
- 適用情境：對接不同來源（HTTP/MQTT）或不同下游 API 協議。
- 預設策略：`PHASE_PUBLISH_BACKEND` 未設定時，會跟隨 `EDGE_EVENT_BACKEND`，讓 store 與 phase publish 使用相同協議。
- 新增協議請參考 `smart_messaging_core` 的協議文件與 route 設計。

## 客製化決策指南

1. 需求是「切換時機不對」：先調 `PHASE_ENGINE_CLASS` / `SCHEDULER_ENGINE_CLASS`。  
2. 需求是「某 phase 應跑另一條流程」：改 `pipeline_schedule.json`。  
3. 需求是「規則引擎輸入格式不符合場域需求」：優先替換 `FORMAT_STRATEGY_CLASS`。  
4. 需求是「流程節點行為要改」：替換該節點對應 `*_ENGINE_CLASS`。  
5. 需求是「外部協議不同」：調整 ingestion/dispatch/publish 對應 engine 或 backend 設定。  

## 客製化替換步驟模板

1. 建立自訂 Engine 類（例如 `my_project.engines.xxx:MyXxxEngine`）。  
2. 透過 `.env` 設定對應 `*_ENGINE_CLASS`（或修改 `pipeline_schedule.json`）。  
3. 啟動服務，確認 log 顯示已載入自訂 class path。  
4. 觀察節點輸入輸出與下游回應，確認行為符合預期。  

## Event Dispatch 結果語意

事件派送節點的結果可分為三類：

- `dispatched`：事件已交給下游通報對象（由派送 engine 決定；smart_intersection_safety_app 把外部 API 交給背景執行緒送出，`dispatched` 代表「已放進佇列」，實際送出結果看該 API 的健康節點與 log）
- `skipped`：事件依商業規則判定不需送出
- `failed`：事件應送出但未成功送出，或無法轉換為有效請求

`skipped` 與 `failed` 的區別很重要：
- `skipped` 代表系統行為符合規則
- `failed` 代表流程或資料存在缺口，需要追查

## 驗證清單與回退建議

### 驗證清單

1. 啟動時確認 config summary（engine class / schedule）正確。  
2. phase 切換時確認 `phase changed` log 與 phase 推播正常（`phase` 健康節點沒有 `publish_failed`）。  
3. 當前 phase 執行到預期 pipeline task。  
4. 關鍵節點（rules/dispatch 等）有正確輸出與錯誤處理。  

### 回退建議

1. 保留上一版 `pipeline_schedule.json` 與 `.env`。  
2. 若新 Engine 行為異常，先切回預設 `*_ENGINE_CLASS`。  
3. 若 phase mapping 異常，先回退 schedule，再排查 phase 名稱與鍵值。  

## 相關設定索引

- `PIPELINE_SCHEDULE_PATH`：pipeline 排程 JSON 路徑（必填）。  
- `PHASE_ENGINE_CLASS`：phase engine 類別路徑（可選）。  
- `SCHEDULER_ENGINE_CLASS`：scheduler engine 類別路徑（可選）。  
- `FORMAT_TASK_ENABLED`：是否啟用格式轉換節點。  
- `FORMAT_STRATEGY_CLASS`：格式轉換策略類別路徑。  
- `RULES_ENGINE_CLASS`、`EVENT_DISPATCH_ENGINE_CLASS` 等：節點實作替換入口。  
