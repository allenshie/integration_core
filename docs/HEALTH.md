# 健康檢查與健康回報

integration_core 對外提供兩種健康資訊：給 kubelet 的 **k8s probe**（`/startupz`、`/healthz`、`/readyz`，回 200／503），以及給 Health App 與維運人員的 **smart_health 回報**（`/status`、`/topology`，各節點的燈號、原因與 metrics）。兩者各自設定、可以任意組合：

| | k8s probe | smart_health 回報 |
| --- | --- | --- |
| 提供者 | smart-workflow `HealthServer` | smart-health-record `StatusServer` |
| 開關 | `INTEGRATION_HEALTH_SERVER_ENABLED=1`（預設關閉） | `INTEGRATION_HEALTH_ENABLED=1`（預設開啟）；設定 `INTEGRATION_HEALTH_STATUS_PORT` 才啟動 StatusServer |

健康回報預設開啟：沒有設定任何 `INTEGRATION_HEALTH_*` 時，各節點照常記錄、定期寫健康摘要 log，判斷為無法恢復時以代碼 70 結束程式；只是沒有 `/status` 可以查。環境變數見 [ENV.md 的「健康」](ENV.md#健康)。

## 端點合約

| 端點 | 用途 | 判定 |
| --- | --- | --- |
| `GET /startupz` | startupProbe | 啟動任務（pipeline 初始化）是否完成。 |
| `GET /healthz` | livenessProbe | 程式是否仍能正常運作，見下方。 |
| `GET /readyz` | readinessProbe | 啟動完成、沒有在退避中，而且 `INTEGRATION_HEALTH_READINESS_TIMEOUT_SECONDS` 內有進度。 |

`/healthz` 依模式不同：

| 模式 | `/healthz` 回 200 的條件 |
| --- | --- |
| 健康回報開啟、不是觀察模式（預設） | 啟動完成、沒有在關閉，而且回報執行緒的「無法恢復」判斷正常，判斷在 5 秒內更新過。 |
| 觀察模式（`INTEGRATION_HEALTH_EXIT_ON_FAILURE=0`）或關閉健康回報 | 啟動完成、沒有在關閉，而且主迴圈在 `INTEGRATION_HEALTH_LIVENESS_TIMEOUT_SECONDS` 內跑完過一輪。 |

- 回報執行緒每秒判斷一次。剛啟動約 1 秒內還沒有判斷結果，`/healthz` 會回 503。
- 判斷為無法恢復時，程式自己以代碼 70 結束（見[無法恢復時](#無法恢復時)），`/healthz` 的 503 只在結束前存在一瞬間。liveness probe 處理的是程式沒有結束、但已經無法回應或判斷停止更新的情況，例如整個程序凍結。
- 三個端點都回傳 JSON，`checks` 列出每個條件的結果，`verdict_reason` 是判斷為無法恢復的原因（正常時為 `null`）。

## 狀態語意

`/status` 每個節點有 `state`、`reason`、`message`、`since` 與 `metrics`。`state` 有 5 種：

| state | 燈號 | 意思 | 例子 |
| --- | --- | --- | --- |
| `ok` | 綠 | 正常 | 最近有成功紀錄，30 秒內沒有錯誤。 |
| `degraded` | 黃 | 還在運作，但 30 秒內有錯誤 | `dispatch` 有一筆事件轉換失敗（`dispatch_failed`）；`phase` 推播失敗（`publish_failed`）。 |
| `waiting` | 灰 | 還不能判斷，或在等別的節點 | 剛啟動（`starting`）；用到的外部服務無法使用（`external_unavailable`，見[外部節點](#外部節點)）；上游不是 `ok`／`degraded`（`upstream_not_ready`）；同一條 lane 有其他節點卡住（`lane_blocked`）。 |
| `unavailable` | 紅 | 無法運作 | 卡住（`stuck`）；太久沒有成功（`no_edge_events`、`stale_success`）；節點被設為 fatal（`mcmot_failed`）。 |
| `disabled` | 灰 | 這個節點目前不使用 | `MCMOT_ENABLED=0` 時 `mcmot` 之後的節點；目前 phase 對應的 pipeline 不含這個節點。 |

smart_health 由上往下判斷，符合第一條就決定：停用 → fatal → 啟動寬限（30 秒內還沒有成功時為 `waiting(starting)`）→ 卡住（`stuck`）→ 用到的外部節點為 `unavailable`（`waiting(external_unavailable)`）→ lane 被擋（`lane_blocked`）→ 上游未就緒（`upstream_not_ready`）→ 從未成功（`never_succeeded`）或太久沒有成功（stale reason）→ 30 秒內有錯誤（`degraded`，reason 為該錯誤）→ `ok`。

所以 `waiting(upstream_not_ready)` 的節點不會顯示自己的 stale：先看最上游的紅燈。`waiting(external_unavailable)` 也一樣：先看 `/status` 的 `externals`，是對方的問題，不是節點本身。

## 節點

### MCMOT pipeline（lane `main`）

`MCMOTPipelineTask` 宣告 6 個節點，依執行順序：`ingest` → `mcmot` → `matching`／`format` → `rules` → `dispatch`。`main` 是循序（sequential）lane：同一個執行緒依序執行，一個節點卡住，其他節點也不會有新的成功。

| 節點 | 上游 | 外部節點 | 啟用條件 | 記錄方式 | 常見 reason |
| --- | --- | --- | --- | --- | --- |
| `ingest` | — | `mqtt`（`EDGE_EVENT_BACKEND=mqtt` 時；`http` 沒有） | 一律 | 這一輪有新事件為成功；沒有新事件為 skipped（不算成功） | `no_edge_events`（stale）、`external_unavailable`、`exception` |
| `mcmot` | `ingest` | — | `MCMOT_ENABLED` | 有執行 matching 且成功為成功；cadence 未到為 skipped；matching 回報失敗為錯誤；進入失效狀態為 fatal | `schema_error`、`commit_failed`、`matching_failed`、`mcmot_failed`（fatal）、`exception` |
| `matching` | `mcmot` | `mqtt`（匹配廣播走 `mqtt` 時） | `MCMOT_ENABLED` 且 `MATCHING_BROADCAST_ENABLED` | 有送出為成功；送出失敗為錯誤；沒有送出（例如 messaging client 還沒好）為 skipped | `publish_rejected`、`publish_exception`、`invalid_batch_identity`、`external_unavailable` |
| `format` | `mcmot` | — | `MCMOT_ENABLED` 且 `FORMAT_TASK_ENABLED` | 每次執行為成功 | `exception` |
| `rules` | `format`（`format` 停用時為 `mcmot`） | — | `MCMOT_ENABLED` | 每次執行為成功 | `exception` |
| `dispatch` | `rules` | app 可加（例如無號誌路口告示牌走 `mqtt` 時的 `mqtt`） | `MCMOT_ENABLED` | 這一輪沒有失敗為成功；有失敗為錯誤，`message` 寫 `失敗數/事件數` | `dispatch_failed`、`external_unavailable`、`exception` |

- 沒有執行到的節點記為 skipped：沒有新資料、cadence 未到、`mcmot` 失敗而提早結束時，之後的節點這一輪記 skipped，不會什麼都不記。
- `exception`：節點拋出例外（`task_error` 為 `TaskError`）。這一輪會中斷，主迴圈在 `RETRY_BACKOFF_SECONDS` 後重試。
- **MCMOT 停用時**（`MCMOT_ENABLED=0`）：pipeline 每輪只接收 edge 事件就結束，所以 `mcmot`、`matching`、`format`、`rules`、`dispatch` 都顯示 `disabled`，只有 `ingest` 照常判斷。
- **phase 條件：** 目前 phase 對應的 pipeline 不包含某個節點時，該節點顯示 `disabled`；還沒判斷出 phase 時視為啟用。

### `phase`（lane `control`）

| 節點 | 外部節點 | 記錄方式 | 常見 reason |
| --- | --- | --- | --- |
| `phase` | `mqtt`（`PHASE_BROADCAST_ENABLED=1` 且走 `mqtt` 時） | 只記錄「判斷 phase＋需要時推播」，不包含 pipeline 的執行。推播成功或這一輪不需要推播為成功；推播失敗為錯誤 | `publish_failed`、`external_unavailable`、`task_error`、`exception` |

- phase 只在改變時，以及每 `PHASE_HEARTBEAT_SECONDS` 秒推播一次；其他輪次不推播，記為成功。所以 `degraded(publish_failed)` 在 30 秒錯誤視窗過後會回到 `ok`，即使下一次推播還沒有發生。要確認推播是否成功，看 log 的 `phase publish failed`。
- `phase` 和 pipeline 在同一個執行緒：pipeline 卡住時，`phase` 也沒有新的成功。`phase` 在獨立的 `control` lane，不會顯示 `lane_blocked`。

### 背景節點（lane `background`）

由 app 以 `health_extra_nodes` 登記（見 [app 擴充](#app-擴充)），例如 smart_intersection_safety_app 的 `event-sender`、`lifecycle-sender`（每個外部 API 一條背景派送執行緒，各掛一個外部節點 `event-api`、`lifecycle-api`，見該 app 的 docs/DISPATCH.md）。`background` lane 不是循序的，有節點用到才登記；不套用 phase 條件。

### 外部節點

外部節點代表 integration_core 與 app 用到的**外部服務**，從這一端記錄「能不能使用對方」，和程式自己的問題分開呈現（smart-health-record 0.2.0）。在 `/status` 的 `externals`、`/topology` 的 `externals`；用到它的節點在 `/topology` 的 `externals` 列出 id。需要 Health App 0.4.0 以上才會在服務畫面的「外部」區看到；較舊的 Health App 會忽略這些欄位，不會出錯。

| 外部節點 | label | kind | 模式 | 何時存在 | 掛在哪些節點 |
| --- | --- | --- | --- | --- | --- |
| `mqtt` | `MQTT broker` | `mqtt` | 連線型 | 有節點用到 mqtt route 時 | `ingest`（`EDGE_EVENT_BACKEND=mqtt`）、`matching`（匹配廣播開啟且走 `mqtt`）、`phase`（`PHASE_BROADCAST_ENABLED=1` 且走 `mqtt`），以及 app 加上的節點（例如 smart_intersection_safety_app 無號誌路口告示牌走 `mqtt` 時的 `dispatch`） |
| 由 app 登記 | 由 app 決定 | 由 app 決定 | 多為請求型 | 由 app 決定 | 例如 smart_intersection_safety_app 的 `event-api`、`lifecycle-api`（http，掛在 `event-sender`、`lifecycle-sender`，見該 app 的 docs/DISPATCH.md） |

- 所有 mqtt route 共用同一個 messaging client，也就是同一條 broker 連線，所以只有一個 `mqtt`。
- **連線型的記錄：** 獨立的背景執行緒每秒讀一次用到的 mqtt route 的 `is_connected`，任一個為 False 就記為斷線（reason `disconnected`），結果改變時才記錄；讀不到（None 或例外）時不更新。放在獨立執行緒，主迴圈卡住或在退避時，broker 的狀態仍會更新。
- **判斷：** 斷線為 `unavailable`；啟動 30 秒後仍沒有任何結果為 `unavailable(never_connected)`；重新連上後 30 秒內為 `degraded`，之後 `ok`。
- **掛在節點上的效果：** 外部節點為 `unavailable` 時，用到它的節點顯示灰色 `waiting`，reason `external_unavailable`，說明為 `外部 mqtt 無法使用`，不會另外轉紅；節點本身卡住（`stuck`）或 fatal 時仍照常轉紅。節點剛啟動、30 秒寬限期內還沒有成功時先顯示 `waiting(starting)`。
- 對方恢復後，外部節點先黃再綠；用到它的節點在下一次成功後轉綠。有 stale 門檻的節點（例如 `ingest`）在恢復到下一次成功之間，可能短暫顯示 stale 的紅燈。
- 靜態停用的節點（例如 `MCMOT_ENABLED=0` 時的 `dispatch`）不使用外部節點；沒有任何節點用到時不登記外部節點，`/status` 也沒有 `externals`。

### 門檻

| 節點 | stuck | stale |
| --- | --- | --- |
| `main` lane 的節點 | 10 秒 | `max(11, 3 × LOOP_INTERVAL_SECONDS)`，可用 `INTEGRATION_HEALTH_STALE_AFTER_SECONDS` 覆寫 |
| `phase` | 10 秒 | `INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS`（預設 120） |
| 背景節點 | 由 app 宣告 | 由 app 宣告（可以不判 stale） |

所有節點與外部節點的啟動寬限與錯誤視窗都是 30 秒。

- **stale 大於 stuck：** 某個 `main` 節點卡住時，10 秒後它先轉紅（`stuck`），其他 `main` 節點顯示 `waiting(lane_blocked)`；stale 門檻至少 11 秒，不會讓上游的 `ingest` 先誤報 `no_edge_events`。
- **`phase` 的 stale 用 loop timeout：** pipeline 卡住時 `phase` 也沒有新的成功；它在 loop timeout 才轉紅，和 `main_loop_stalled` 同時，不會比真正卡住的節點早。

## 無法恢復時

下列情況由 smart-workflow 判斷為無法恢復，寫一行 CRITICAL log 後以代碼 70 結束程式，交給 k8s 或 systemd 重啟：

| reason | 情況 |
| --- | --- |
| `main_loop_stalled` | 主迴圈超過 `INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS`（預設 120）沒有跑完一輪。 |
| `mcmot_failed` | MCMOT 進入失效狀態（之後每次呼叫都會失敗，只能重啟）。`mcmot` 節點為 fatal。 |
| `background_dead` | app 登記的背景執行緒在該工作時死掉（例如外部 API 的派送執行緒）。 |

外部服務（外部節點）無法使用不會讓程式結束：重啟也修不好對方的問題。

- **觀察模式**（`INTEGRATION_HEALTH_EXIT_ON_FAILURE=0`）：照常判斷，只寫 CRITICAL log（每 `INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS` 秒一行），不結束程式；恢復時寫一行 `判斷已恢復正常（觀察模式）`。`/healthz` 改依主迴圈心跳，所以 MCMOT 失效時 `/healthz` 仍是 200、`/readyz` 變成 503，**需要手動重啟**。
- **關閉健康回報**（`INTEGRATION_HEALTH_ENABLED=0`）：沒有判斷，不會以代碼 70 結束。MCMOT 失效時改以代碼 1 結束。
- 代碼 70 以 `os._exit` 結束，`finally` 不會執行。
- **SIGTERM**（k8s 停止 Pod）：目前沒有 handler，程式以 exit 143 結束，`finally` 不會執行；app 背景派送佇列中還沒送出的事件會消失，沒有 log。Ctrl+C（SIGINT）會走 `finally`：依序停止背景服務、外部節點的連線輪詢、messaging、probe server 與健康回報（輪詢先停，messaging 關閉時不會多記一筆 `mqtt` 斷線）。

## StatusServer

設定 `INTEGRATION_HEALTH_STATUS_PORT` 時啟動，綁定 `INTEGRATION_HEALTH_STATUS_HOST`（預設 `127.0.0.1`，只有本機能讀）。要讓 Health App 等其他主機讀取時設 `0.0.0.0`，只開放內網。

- `GET /status`：各節點的 `state`、`reason`、`message`、`since`、`metrics`，有外部節點時另有 `externals`（欄位相同），以及最近的狀態改變（`recent_transitions`，有外部節點時每筆多一個 `scope`：`node` 或 `external`）。
- `GET /topology`：lane、節點的架構（上游、門檻、用到的外部節點）與外部節點（id、label、kind）。
- 綁定失敗時寫 ERROR `健康狀態服務無法綁定 …，程式繼續執行`；成功時寫 INFO `健康狀態服務已啟動：<host>:<port>`。

以下是 smart_intersection_safety_app 用模擬排程（`pipeline_schedule.simulation.json`，`LOOP_INTERVAL_SECONDS=1`，phase 廣播走 `mqtt`，兩個外部 API 都回 201）啟動約 34 秒時的 `/status`（`recent_transitions` 只列前兩筆）：

```json
{
  "schema_version": 1,
  "service": "integration",
  "instance": "demo-host",
  "topology_version": "044dd44eaeeee05e",
  "started_at": "2026-12-18T12:31:43.989+08:00",
  "ready_at": "2026-12-18T12:31:43.992+08:00",
  "evaluated_at": "2026-12-18T12:32:18.009+08:00",
  "evaluation_age_s": 0.173,
  "nodes": {
    "load-data": {
      "state": "ok",
      "reason": null,
      "message": null,
      "since": "2026-12-18T12:31:44.990+08:00",
      "metrics": {
        "duration_ms": 0.13045099331066012,
        "rate_per_s": 0.9993809374901378
      }
    },
    "rules": {
      "state": "ok",
      "reason": null,
      "message": null,
      "since": "2026-12-18T12:31:44.990+08:00",
      "metrics": {
        "warnings": 0,
        "duration_ms": 3.724421956576407,
        "rate_per_s": 0.9993809374901378
      }
    },
    "dispatch": {
      "state": "ok",
      "reason": null,
      "message": null,
      "since": "2026-12-18T12:31:44.990+08:00",
      "metrics": {
        "dispatched": 0,
        "skipped": 0,
        "failed": 0,
        "failed_total": 0,
        "duration_ms": 0.033885997254401445,
        "rate_per_s": 0.9993809374901378
      }
    },
    "phase": {
      "state": "ok",
      "reason": null,
      "message": null,
      "since": "2026-12-18T12:31:44.990+08:00",
      "metrics": {
        "duration_ms": 0.030308030545711517,
        "rate_per_s": 0.9993809374901378
      }
    },
    "event-sender": {
      "state": "ok",
      "reason": null,
      "message": null,
      "since": "2026-12-18T12:32:14.007+08:00",
      "metrics": {
        "rate_per_s": 0.0
      }
    },
    "lifecycle-sender": {
      "state": "ok",
      "reason": null,
      "message": null,
      "since": "2026-12-18T12:32:00.999+08:00",
      "metrics": {
        "rate_per_s": 0.0,
        "queue": 0,
        "sent_total": 3,
        "failed_total": 0,
        "dropped_total": 0
      }
    }
  },
  "externals": {
    "mqtt": {
      "state": "ok",
      "reason": null,
      "message": null,
      "since": "2026-12-18T12:31:44.990+08:00",
      "metrics": {
        "reconnects": 0,
        "disconnected_for_s": null
      }
    },
    "event-api": {
      "state": "ok",
      "reason": null,
      "message": null,
      "since": "2026-12-18T12:31:44.990+08:00",
      "metrics": {
        "consecutive_failures": 0,
        "last_success_age_s": null
      }
    },
    "lifecycle-api": {
      "state": "ok",
      "reason": null,
      "message": null,
      "since": "2026-12-18T12:31:44.990+08:00",
      "metrics": {
        "last_status": 201,
        "elapsed_ms": 1,
        "consecutive_failures": 0,
        "last_success_age_s": 3.7111039540031925
      }
    }
  },
  "recent_transitions": [
    {
      "node": "event-sender",
      "scope": "node",
      "from": "waiting",
      "to": "ok",
      "reason": null,
      "at": "2026-12-18T12:32:14.007+08:00"
    },
    {
      "node": "lifecycle-sender",
      "scope": "node",
      "from": "waiting",
      "to": "ok",
      "reason": null,
      "at": "2026-12-18T12:32:00.999+08:00"
    }
  ]
}
```

模擬 pipeline 的節點是 `load-data` → `rules` → `dispatch`；`event-sender`、`lifecycle-sender` 是 app 的背景節點。`externals` 是外部節點：`phase` 用到 `mqtt`，兩個背景節點各用到 `event-api`、`lifecycle-api`。這段模擬資料只會產生 SL01～SL03，所以 `event-api` 只有啟動時的探測結果（`last_success_age_s` 只算實際送出的成功，為 `null`）；背景節點的 `queue`、`sent_total` 等 metrics 在第一次送出後才出現。

## Metrics

在 `/status` 的 `nodes.<節點>.metrics`，健康摘要 log 也會列出。

| 節點 | metric | 內容 |
| --- | --- | --- |
| 各節點 | `rate_per_s`、`duration_ms` | 每秒成功次數、這一輪的執行時間（背景節點只有 `rate_per_s`）。 |
| `ingest` | `raw`、`accepted`、`dropped`、`duplicates` | 這一輪收到的事件數、接受的、丟棄的（格式不對、過期等）、重複的。 |
| `ingest` | `cameras` | 這一輪有新事件的相機數。 |
| `mcmot` | `tracked`、`global_objects` | 這一輪的追蹤物件數、全域物件數（cadence 未到的輪次不更新）。 |
| `rules` | `warnings` | 這一輪的規則事件數。 |
| `dispatch` | `dispatched`、`skipped`、`failed` | 這一輪的派送結果（意義由 app 的派送 engine 決定；smart_intersection_safety_app 的 `dispatched` 是「已放進佇列」）。 |
| `dispatch` | `failed_total` | 啟動以來的失敗總數。 |

背景節點的 metrics 由 app 決定，smart_intersection_safety_app 的 `event-sender`／`lifecycle-sender` 見該 app 的 docs/DISPATCH.md。metrics 名稱不含場域資料。

外部節點的 metrics 在 `/status` 的 `externals.<id>.metrics`，健康摘要 log 不列出：

| 外部節點 | metric | 內容 |
| --- | --- | --- |
| `mqtt` | `reconnects`、`disconnected_for_s` | 斷線後再連上的次數、目前斷線了幾秒（smart-health-record 自動產生）。 |
| 請求型（app 登記） | `consecutive_failures`、`last_success_age_s` | 目前的連續失敗次數、距離最後一次實際請求成功的秒數（smart-health-record 自動產生）；其他由 app 決定。 |

## Log

smart-workflow 與 smart_health 的 log 會轉到 loguru，和其他 log 一起輸出（logger 名稱 `smart_workflow.health`、`smart_health_record`）。

- **啟動：**
  - `健康回報已啟用：service=integration 節點 <節點>、phase、<背景節點>；外部 <外部節點>；loop timeout 120 秒（沒有外部節點時不寫 `；外部 …`）`
  - 觀察模式另有 WARNING `健康回報為觀察模式（INTEGRATION_HEALTH_EXIT_ON_FAILURE=0）：判斷為無法恢復時不結束程式`。
- **狀態改變：** 每次改變一行，例如 `node ingest: ok -> unavailable (reason=no_edge_events)`；外部節點為 `external mqtt: ok -> unavailable (reason=disconnected)`。轉成 `unavailable` 為 WARNING，其他為 INFO。
- **健康摘要：** 一行 INFO，以 ` | ` 分隔。全部節點 `ok` 或 `disabled` 時每 `INTEGRATION_HEALTH_SUMMARY_INTERVAL_SECONDS` 秒（預設 60）一行；有節點異常或 `waiting` 時每 `INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS` 秒（預設 5）一行。

  ```
  健康摘要 | 4/6 ok，等待 2 | load-data ok 1.0/s 0.3ms/輪 | rules ok 1.0/s 5.2ms/輪 warnings=0 | dispatch ok 1.0/s 0.0ms/輪 dispatched=0 failed=0 failed_total=0 skipped=0 | phase ok 1.0/s 0.1ms/輪 | event-sender waiting(starting) 0.0/s | lifecycle-sender waiting(starting) 0.0/s
  健康摘要 | 5/6 ok，等待 1 | load-data ok 1.0/s 0.3ms/輪 | rules ok 1.0/s 8.4ms/輪 warnings=3 | dispatch ok 1.0/s 0.3ms/輪 dispatched=3 failed=0 failed_total=0 skipped=0 | phase ok 1.0/s 0.1ms/輪 | event-sender ok 0.0/s | lifecycle-sender waiting(external_unavailable) 0.0/s dropped_total=0 failed_total=5 queue=0 sent_total=3
  ```

  （上面兩行取自模擬排程：第一行剛啟動，兩個背景節點還在寬限期；第二行 Lifecycle API 一直回 503，外部節點 `lifecycle-api` 轉紅，`lifecycle-sender` 為 `waiting(external_unavailable)`，計入 `等待 1`，不列在 `異常`。）

  第二段是總覽：`M/N ok` 的 N 不含 `disabled` 的節點；`異常：` 列出不是 `ok`、`disabled`、`waiting` 的節點，`等待 N` 是 `waiting` 的節點數。健康摘要只列節點，**不列外部節點**（smart-workflow 0.2.2）；外部服務無法使用時，用到它的節點為 `waiting(external_unavailable)`，計入 `等待 N`。每個節點一段 `<節點> <狀態>(<reason>)`，接著是 metrics：`/s` 為 `rate_per_s`，`ms/輪` 為 `duration_ms`，其他 `_ms` 結尾的 metric 寫成 `名稱=數值ms`（例如 `elapsed_ms` → `elapsed=1.0ms`），其餘依名稱排序寫成 `名稱=值`。格式由 smart-workflow 0.2.1 決定。
- **無法恢復：** `smart_workflow.health` 的 CRITICAL，例如：

  ```
  判斷為無法恢復：reason=main_loop_stalled 節點=- 持續 120.1 秒，結束程式（代碼 70）
  判斷為無法恢復：reason=mcmot_failed 節點=mcmot 持續 0.0 秒，結束程式（代碼 70）；訊息：MC-MOT 已進入失效狀態：…
  ```

  觀察模式時結尾是 `（觀察模式，不結束程式）`。
- MCMOT pipeline 另外每 `PIPELINE_SUMMARY_INTERVAL_SECONDS` 秒寫一份 `pipeline_summary`（吞吐量與各階段統計，見 [PIPELINE_SUMMARY.md](PIPELINE_SUMMARY.md)），和健康摘要並存。

## 從 `/status` 與 log 判斷

| 狀況 | `/status` | log |
| --- | --- | --- |
| 剛啟動 | 30 秒內還沒有成功的節點為 `waiting(starting)`；沒有工作的背景節點會維持到 30 秒後轉 `ok`。約 1 秒內 `/healthz` 可能是 503 | `健康回報已啟用`、各節點 `None -> waiting (reason=starting)` |
| edge 沒有送事件 | `ingest` 在 stale 門檻後轉紅 `no_edge_events`，之後的節點 `waiting(upstream_not_ready)`；`ingest.raw` 為 0 | `node ingest: ok -> unavailable (reason=no_edge_events)` |
| edge 事件走 `mqtt` 而 broker 斷線 | `externals.mqtt` 轉紅 `disconnected`；`ingest`（以及用到 `mqtt` 的 `matching`、`phase`、`dispatch`）為 `waiting(external_unavailable)`，下游 `waiting(upstream_not_ready)` | `external mqtt: ok -> unavailable (reason=disconnected)`、messaging client 的重連 log |
| `main` 某個節點卡住 | 該節點 10 秒後轉紅 `stuck`，其他 `main` 節點 `waiting(lane_blocked)` | 超過 loop timeout 後 `main_loop_stalled`，代碼 70 |
| 上游紅燈 | 下游 `waiting(upstream_not_ready)`，不是下游本身的問題 | 先找最上游的紅燈 |
| phase 推播失敗 | `phase` 為 `degraded(publish_failed)`，`message` 寫 backend 與原因；30 秒後回 `ok`（見上方「節點」的 `phase`）。啟動後第一次推播失敗時（例如 `http` 的目的地沒有回應），約 30 秒內是這個狀態 | `phase publish failed: backend=… phase=…` |
| phase 走 `mqtt` 而 broker 斷線 | `externals.mqtt` 轉紅，`phase` 為 `waiting(external_unavailable)` | `external mqtt: ok -> unavailable (reason=disconnected)` |
| 派送有失敗 | `dispatch` 為 `degraded(dispatch_failed)`，`message` 為 `失敗數/事件數` | app 派送 engine 的 WARNING |
| MCMOT 失效 | `mcmot` 為 `unavailable(mcmot_failed)` | `MC-MOT 已進入失效狀態`、CRITICAL，代碼 70 |
| 節點灰色 `disabled` | `MCMOT_ENABLED=0`、`FORMAT_TASK_ENABLED=0`、`MATCHING_BROADCAST_ENABLED=0`，或目前 phase 不用這個節點 | — |

外部 API 的背景節點與外部節點（`api_unreachable`、`api_rejected` 等）見 smart_intersection_safety_app 的 docs/DISPATCH.md。

## app 擴充

app（例如 smart_intersection_safety_app、smart_warehouse_app）可以用下列方式加入自己的健康資訊。都是選填，沒有設定時行為不變。

**pipeline 的節點：** pipeline 類別以 classmethod `health_nodes(config) -> list[HealthNodeSpec]` 宣告節點；task 設定 `health_node = "<節點 id>"`，並回傳 `TaskResult(status="success" | "skipped" | "failed", reason=..., message=...)`，smart-workflow 會自動記錄。

- 啟動時從 `PIPELINE_SCHEDULE_PATH` 收集排程中所有 pipeline 的節點，同 id 只登記一次；同 id 但定義不同時啟動失敗。
- 沒有 `health_nodes` 的 pipeline 不貢獻節點，啟動時寫一行 INFO。
- 宣告 `health_node` 的 task，其他 status 字串（例如舊的 `xxx_done`）會被記為 `invalid_status`。

**外部節點：** `HealthNodeSpec.externals` 宣告節點用到的外部服務（`integration.runtime.health_externals.HealthExternalSpec`）：

| 欄位 | 預設 | 說明 |
| --- | --- | --- |
| `external_id`、`label`、`kind` | 必填 | id 和節點共用命名空間；`kind` 只用來顯示，例如 `http`、`mqtt` |
| `mode` | `request` | `request`（請求型）或 `connection`（連線型） |
| `failure_threshold` | `3` | 請求型：連續失敗幾次轉 `unavailable` |
| `probe_idle_s` | `None` | 請求型：閒置多久要探測；`None` 不探測 |
| `route` | `None` | 連線型：輪詢這個 messaging route 的 `is_connected`（由 integration_core 每秒讀取） |

- `mqtt_external(route)` 產生 `mqtt` 外部節點的宣告。同 id 的外部節點只登記一次，多個 route 一起輪詢；同 id 但 `route` 以外的欄位不同時啟動失敗。
- 請求型的結果由 app 自己記錄：用 `health_external(context, 外部節點 id)` 取得 smart-health-record 的 `ExternalRecorder`（沒有監控時是 no-op，`next_probe_in_s()` 回 None），呼叫 `record_success()`、`record_failure(reason, message)`、`record_probe_success()`。

**三個 context resource**（在呼叫 integration_core `main()` 之前設定）：

| resource | 內容 | 處理 |
| --- | --- | --- |
| `health_extra_externals` | `{節點 id: [HealthExternalSpec, ...]}` | 替既有節點加上外部節點。節點不存在、元素不是 `HealthExternalSpec` 時寫 WARNING 並忽略。例：smart_intersection_safety_app 在無號誌路口、看板走 `mqtt` 時加上 `{"dispatch": [mqtt_external("board_command")]}`。 |
| `health_extra_nodes` | `list[HealthNodeSpec]` | 和 pipeline 的節點一起登記，`externals` 照樣有效。lane 只能是 `background` 或 `control`；id 需符合 `[a-z][a-z0-9_-]*`，不能和既有節點重複，否則啟動失敗。不套用 phase 條件；stuck 依宣告；`track_stale=False` 時不判 stale（也不判 `never_succeeded`），適合「沒有工作不算異常」的節點。 |
| `background_services` | `list`，元素有 `start(context)`、`stop()` | 健康回報建立之後、workflow 開始之前依序 `start`，結束時（`finally`）反序 `stop`，再停止健康回報。`start` 拋例外時先停掉已啟動的服務，再讓啟動失敗；`stop` 的例外只寫 WARNING。 |

- 背景節點的記錄：用 `context.health.recorder(節點 id)` 取得 recorder（沒有監控時是 no-op），或在 `start()` 中呼叫 `context.health.bind_background(節點 id, status_fn, stuck_exit_s=...)`，由回報執行緒讀取 `EngineStatus`。執行緒死掉時判為 `background_dead`、以代碼 70 結束；`stuck_exit_s` 不是 None 時，單次工作卡住超過這個秒數判為 `background_stuck`、也以代碼 70 結束。外部服務壞掉這類重啟也修不好的問題，記在外部節點（見上方「外部節點」），背景節點只呈現自己有沒有在做事。
- **smart_warehouse_app 升級 integration_core 時：**
  - 它讀的環境變數要用 `integration.env_rules.register()` 註冊，否則落在 integration_core 前綴內的鍵會出現「不是程式認得的鍵」警告（只是警告，見 [ENV.md「啟動時的檢查」](ENV.md#啟動時的檢查)）。
  - `MONITOR_ENDPOINT` 不再有作用，健康狀態改看 `/status` 與健康摘要 log。
  - integration_core 節點 task 的 status 改成 `success`／`skipped`／`failed`（payload 不變）；比對舊字串（例如 `rules_done`）的程式或測試要修改。
  - 自己的 pipeline 沒有 `health_nodes` 時不貢獻節點，健康回報照常運作。
  - `HealthNodeSpec` 沒有 `dependencies` 欄位，也沒有 `health_extra_dependencies`；外部服務的連線狀態改用 `externals`、`health_extra_externals`。

## 相關設定

- [ENV.md 的「健康」](ENV.md#健康)：[k8s probe](ENV.md#k8s-probe)、[smart_health 回報](ENV.md#smart_health-回報)。
- 主迴圈的間隔與退避：[ENV.md 的「主迴圈與 phase」](ENV.md#主迴圈與-phase)。
- phase 廣播與 backend：[ENV.md 的「phase 與 matching 廣播」](ENV.md#phase-與-matching-廣播)。
- k8s probe 的實際設定值依部署環境決定，這裡只說明端點的意義。
