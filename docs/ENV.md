# 環境變數說明

本文件列出 integration_core 讀取的環境變數、預設值與用途。

- 程式讀取的鍵都登記在鍵清單 `src/integration/env_rules/`（型別、分類、預設值、舊名、已移除的鍵），本文件的表格和鍵清單由測試比對（`tests/test_env_rules_docs.py`、`tests/test_env_docs_defaults.py`），兩邊要一起改。
- 範本是 `.env.example`，只列常用的鍵；其他鍵依需要加入。
- 使用 integration_core 的 app 會讀自己的鍵（例如 smart_intersection_safety_app 的 `EVENT_API_*`），寫在該 app 的文件，不在本文件。

**布林值的寫法：** `1`、`true`、`yes`、`on` 為開啟，`0`、`false`、`no`、`off` 為關閉（不分大小寫，前後空白不影響）。未設定或空白時用預設值；其他值也用預設值，啟動時會記警告（見[啟動時的檢查](#啟動時的檢查)）。

**預設欄：** `值` 是未設定時程式使用的值；*(…)* 表示沒有固定的預設值（未設定時不使用，或由程式推算）。

**分類：** 鍵清單把每個鍵分成 8 類，給部署工具與部署前檢查使用：

| 分類 | 意思 | 例子 |
| --- | --- | --- |
| A 每台主機 | 每台主機各自不同 | `INTEGRATION_HEALTH_INSTANCE`、`MQTT_CLIENT_ID` |
| B 機密 | 帳密，放在 Secret | `MQTT_USERNAME`、`MQTT_PASSWORD` |
| C 場域 | 每個場域要確認的設定 | `EDGE_EVENT_BACKEND`、`PHASE_PUBLISH_BACKEND`、`MQTT_HOST`、`MCMOT_*_CONFIG_PATH` |
| D 專案 | 專案決定，通常和程式一起固定 | `PIPELINE_SCHEDULE_PATH`、`*_ENGINE_CLASS`、`MCMOT_ENABLED` |
| E 平台 | 部署平台（k8s、docker）決定 | `INTEGRATION_HEALTH_SERVER_*` |
| F 調校 | 通常不用改 | `LOOP_INTERVAL_SECONDS`、`TRAJECTORY_*` |
| G 舊名 | 見[舊名](#舊名) | |
| H 已移除 | 見[已移除](#已移除) | |

## 啟動與路徑

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `PIPELINE_SCHEDULE_PATH` | *(未設定)* | pipeline 排程 JSON（見 [CORE_WORKFLOW.md](CORE_WORKFLOW.md#pipeline-排程設定)）。相對路徑以 `CONFIG_ROOT` 為基準。integration_core 單獨執行時必須設定；smart_intersection_safety_app 未設定時用 app 目錄的 `pipeline_schedule.json`。 |
| `CONFIG_ROOT` | *(integration_core 目錄)* | 相對路徑的基準目錄：排程檔、`MCMOT_*_CONFIG_PATH`、`GLOBAL_MAP_VIS_CONFIG_PATH`、`MATCHING_BROADCAST_RECORDING_PATH`。 |
| `SW_CORE_ROOT` | *(程式啟動時寫入)* | integration_core 目錄，由 `main.py` 啟動時寫入，不需要設定。 |
| `APP_TIMEZONE` | `Asia/Taipei` | 排程時間窗使用的時區；無法辨識時改用 UTC。 |
| `LOG_LEVEL` | `INFO` | log 等級：`TRACE`、`DEBUG`、`INFO`、`SUCCESS`、`WARNING`、`ERROR`、`CRITICAL`（不分大小寫）；其他值改用 `INFO`。 |
| `CONFIG_SUMMARY` | `0` | 啟動時是否輸出設定摘要（排程、engine、phase 與 matching 廣播）。 |

## 主迴圈與 phase

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `LOOP_INTERVAL_SECONDS` | `5` | 主迴圈每輪的間隔秒數（最小 0.01）。也決定主迴圈健康節點的 stale 門檻（見[健康回報](#smart_health-回報)）。 |
| `RETRY_BACKOFF_SECONDS` | `10` | 一輪失敗後的退避秒數。 |
| `PIPELINE_SUMMARY_INTERVAL_SECONDS` | `60` | MCMOT pipeline 摘要 log（`pipeline_summary`）的間隔秒數；不大於 0 時用 60。格式見 [PIPELINE_SUMMARY.md](PIPELINE_SUMMARY.md)。 |
| `NON_WORKING_IDLE_SECONDS` | `30` | 會讀取，但目前沒有程式使用。 |
| `PHASE_ENGINE_CLASS` | *(未設定)* | phase engine 類別（`module:Class`）；未設定時用 `TimeBasedPhaseEngine`（由 scheduler 決定 phase）。 |
| `SCHEDULER_ENGINE_CLASS` | *(未設定)* | scheduler engine 類別（`module:Class`）；未設定時用 `SinglePhaseSchedulerEngine`，phase 一律是 `working`。 |
| `PHASE_CHANGE_ENGINE_CLASS` | *(未設定)* | phase 改變時的處理 engine（`module:Class`）；未設定時用 `DefaultPhaseChangeEngine`（只寫 log）。 |
| `PHASE_STABLE_SECONDS` | `180` | `DebouncedPhaseEngine` 的穩定時間：新的 phase 持續這麼久才切換。這個鍵與 `EDGE_EVENT_STALE_SECONDS` 在建立 engine 時轉成整數，格式錯誤時每一輪的 phase 判斷都會失敗。 |
| `EDGE_EVENT_STALE_SECONDS` | `0` | `DebouncedPhaseEngine`：超過這個秒數沒有新的 edge 事件時視為 stale；`0` 為不判斷。 |
| `EDGE_EVENT_STALE_MODE` | `freeze` | `DebouncedPhaseEngine` 在 stale 時的處理：`freeze` 維持目前的穩定 phase，`unknown` 改回傳 `EDGE_EVENT_UNKNOWN_PHASE`。 |
| `EDGE_EVENT_UNKNOWN_PHASE` | `unknown` | `EDGE_EVENT_STALE_MODE=unknown` 時回傳的 phase 名稱。 |

## Pipeline 插件

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `INGESTION_ENGINE_CLASS` | *(未設定)* | ingestion engine 類別（`module:Class`）；未設定時用 `DefaultIngestionEngine`。 |
| `FORMAT_TASK_ENABLED` | `1` | 是否執行格式轉換節點（`FormatConversionTask`）。 |
| `FORMAT_STRATEGY_CLASS` | *(未設定)* | 格式轉換 engine 類別（`module:Class`）；未設定時用 `DefaultFormatEngine`。 |
| `RULES_ENGINE_CLASS` | *(未設定)* | 規則 engine 類別（`module:Class`）；未設定時用 `DefaultRuleEngine`。 |
| `RULES_DETAIL` | *(未設定)* | 附在規則節點 log 後面的說明文字，只用於 log。 |
| `EVENT_DISPATCH_ENGINE_CLASS` | *(未設定)* | 事件派送 engine 類別（`module:Class`）；未設定時用 `DefaultEventDispatchEngine`。 |
| `PIPELINE_SELECTOR_CLASS` | *(未設定)* | 會讀取，但目前沒有程式使用；phase 對應的 pipeline 由排程檔決定。 |
| `PIPELINE_TASK_CLASSES` | *(未設定)* | 會讀取（格式 `名稱=module:Class`，以逗號分隔），但目前沒有程式使用。 |
| `PIPELINE_SLEEP_SECONDS` | *(未設定)* | 會讀取（格式 `名稱=秒數`，以逗號分隔），但目前沒有程式使用；各 phase 的節流用排程檔的 `interval_seconds`。 |

## MC-MOT

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `MCMOT_ENABLED` | `1` | 是否執行跨相機追蹤（MCMOT）。關閉時 MCMOT pipeline 每輪只接收 edge 事件，之後的節點不執行（健康節點顯示停用）。 |
| `MCMOT_TRACKING_CONFIG_PATH` | *(未設定)* | MCMOT 追蹤策略設定檔。`MCMOT_ENABLED` 開啟時必填，缺少時啟動失敗。相對路徑以 `CONFIG_ROOT` 為基準。 |
| `MCMOT_CAMERA_CONFIG_PATH` | *(未設定)* | MCMOT camera／scene 設定檔。`MCMOT_ENABLED` 開啟時必填，缺少時啟動失敗。相對路徑以 `CONFIG_ROOT` 為基準。 |
| `MCMOT_LOG_LEVEL` | `WARNING` | 只限制 MCMOT 的 log 等級，可選值同 `LOG_LEVEL`；其他值改用 `WARNING`。設為 `INFO` 時多出 MCMOT 的啟動過程、每批摘要（`matching_batch_summary`）與單一物件的發號、接續結果；不會比 `LOG_LEVEL` 輸出更多，要看 `DEBUG` 時兩個都要設。每 60 秒一行的 `gallery_state_sizes`，以及下面三個開關的報表不受它限制。 |
| `MCMOT_MATCHING_SUMMARY` | `0` | 由 MCMOT 讀取：每次 matching 輸出詳細摘要表格（見 [MCMOT_MATCHING_SUMMARY.md](MCMOT_MATCHING_SUMMARY.md)）。MCMOT 只認 `1`、`true`、`yes`、`on`。 |
| `MCMOT_MATCHING_DIAGNOSTICS` | `0` | 由 MCMOT 讀取：輸出 matching 診斷表格（cost matrix、候選、對應）。 |
| `MCMOT_MATCHING_DIAGNOSTICS_CAMERAS` | *(全部相機)* | 由 MCMOT 讀取：只對這些相機輸出 matching 診斷，以逗號分隔；未設定、`all` 或 `*` 為全部相機。 |
| `MCMOT_MATCHING_REPORT_DIAGNOSTICS` | `0` | 由 MCMOT 讀取：輸出報表流程的追蹤 log。 |

MCMOT 的兩份設定檔由部署環境提供，不放在 integration_core repo；MCMOT 的執行實體固定為 `MCMOTEngine`。

## 軌跡保存

沒有追蹤編號的偵測框（edge 的追蹤器還沒確認的物件）不會寫入，每 60 秒合併成一行 INFO：`untracked_edge_detections window=60s total=<總數> <camera_id>=<數量> …`；逐筆內容為 DEBUG。

edge 事件寫入的軌跡資料（`TrajectoryStore`）的保留與生命週期。

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `TRAJECTORY_RETENTION_SECONDS` | `30` | 每個物件保留多久內的軌跡點。 |
| `TRAJECTORY_MAX_POINTS` | `4096` | 每個物件最多保留的軌跡點數。 |
| `TRAJECTORY_IDLE_AFTER_SECONDS` | `5` | 物件多久沒有更新轉為 idle。 |
| `TRAJECTORY_GRACE_AFTER_SECONDS` | `15` | 物件多久沒有更新轉為 grace。 |
| `TRAJECTORY_EXPIRE_AFTER_SECONDS` | `30` | 物件多久沒有更新轉為 expired。 |
| `TRAJECTORY_REMOVE_AFTER_SECONDS` | `60` | 物件多久沒有更新後移除。 |
| `TRAJECTORY_MAX_REMOVED_RECORDS` | `1024` | 保留多少筆已移除物件的紀錄。 |
| `TRAJECTORY_INCLUDE_BOXES` | `0` | 保留每個軌跡點的偵測框，並一起送給 MCMOT。MCMOT 設定開啟 `policies.continuity.edge_cut` 時需要。 |

四個生命週期門檻不能是負數，而且要 idle ≤ grace ≤ expire ≤ remove；`TRAJECTORY_RETENTION_SECONDS`、`TRAJECTORY_MAX_POINTS`、`TRAJECTORY_MAX_REMOVED_RECORDS` 必須大於 0。不符合時啟動失敗。

**`TRAJECTORY_INCLUDE_BOXES` 的前提與開關順序：**

- MCMOT 需為 `allenshie/MCMOT` 的任一版本（或舊 repo 的 `37c4c2e` 以上）才可開啟。舊版 MCMOT 不認得偵測框欄位，會拒收每個物件，結果是完全沒有全域編號，而且程式不會停止。
- 升級時最後開啟；退回舊版時最先關閉。
- MCMOT 設定開啟 `edge_cut` 時，camera scene config 中每台啟用的相機都要設定 `image_size: [寬, 高]`，單位和 edge 送來的偵測框座標相同；缺少時 MCMOT 初始化失敗。
- 設定檔已開啟 `edge_cut` 但沒有開啟這個變數時，MCMOT 照常執行，但畫面邊緣的切斷沒有作用，log 會出現警告 `edge_cut_without_boxes`。

## 全域地圖視覺化（可選）

全域地圖視覺化已從 MCMOT 分離，由 integration_core 自己的設定檔控制。啟用後，`load_config()` 讀取 `GLOBAL_MAP_VIS_CONFIG_PATH` 指向的 YAML，建立 `GlobalMapVisualizationConfig`。範例檔：`data/config/global_map_vis.example.yaml`。

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `GLOBAL_MAP_VIS_ENABLED` | `0` | 是否啟用全域地圖視覺化。 |
| `GLOBAL_MAP_VIS_CONFIG_PATH` | *(未設定)* | 視覺化 YAML 路徑，相對路徑以 `CONFIG_ROOT` 為基準。啟用時必填，缺少或讀不到時啟動失敗。 |

視覺化 YAML 範例：

```yaml
map:
  image_path: data/assets/global_map.png
  width_meters: 120.0
  height_meters: 60.0

render:
  mode: write
  output_dir: output/global_map
  window_name: global-map
  marker_radius: 6
  label_font_scale: 0.5
  label_thickness: 1
  show_global_id: true
  show_class_name: false
  show_legend: true
  global_radius_ratio: 0.008
  local_radius_ratio: 0.004

cameras:
  - camera_id: cam01
    display_name: Camera 1
    aliases: [cam01, edge_cam01]
```

- `map.image_path`：底圖路徑。
- `map.width_meters`／`map.height_meters`：地圖對應的實際尺寸。
- `render.*`：`GlobalMapRenderer` 的顯示參數；顏色由 renderer 自動分配。
- `cameras`：至少提供 `camera_id`；`display_name` 與 `aliases` 為選填，用於圖例與別名比對。

## edge 事件接收

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `EDGE_EVENT_BACKEND` | `http` | 接收 edge 推理事件的方式：`http` 或 `mqtt`。 |
| `EDGE_EVENT_HOST` | `0.0.0.0` | `http` 時，接收事件的 HTTP server 綁定位址。 |
| `EDGE_EVENT_PORT` | `9000` | `http` 時，接收事件的 HTTP server port。 |
| `EDGE_EVENTS_TOPIC` | `edge/events` | 事件的通道：`mqtt` 時為 topic；`http` 時 edge 送到 `POST /edge/events`。 |
| `EDGE_EVENT_MAX_AGE` | `5` | 超過這個秒數的事件會被丟棄（`ingest` 的 `dropped`）。 |
| `EDGE_EVENT_DEDUP_TTL_SECONDS` | `60` | 判斷重複事件（同一個 `camera_id`、`session_id`、`frame_seq`）時保留紀錄的秒數。 |
| `EDGE_EVENT_DEDUP_MAX_ENTRIES` | `4096` | 判斷重複事件時最多保留的紀錄數。 |

## phase 與 matching 廣播

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `PHASE_BROADCAST_ENABLED` | `1` | 是否對外廣播 phase。關閉後仍會判斷 phase 與執行 pipeline。 |
| `PHASE_PUBLISH_BACKEND` | *(跟隨 `EDGE_EVENT_BACKEND`，再沒有設定時為 `mqtt`)* | phase 廣播的方式：`http` 或 `mqtt`，見下方「backend 怎麼決定」。 |
| `PHASE_TOPIC` | `integration/phase` | phase 廣播的通道。 |
| `PHASE_HEARTBEAT_SECONDS` | `600` | phase 沒有改變時，每隔這麼久重送一次；`0` 為不重送。 |
| `PHASE_HTTP_BASE_URL` | *(空)* | `http` 廣播的目的地 base URL，例如 `http://localhost:9001`。只有 phase 或 matching 廣播走 `http` 時才需要；需要卻沒有設定時，啟動檢查會警告，每次推播都會失敗。 |
| `PHASE_HTTP_TIMEOUT_SECONDS` | `5` | `http` 廣播的逾時秒數。 |
| `MATCHING_BROADCAST_ENABLED` | `0` | 是否對外廣播 matching 結果。關閉後仍會執行 MCMOT 與後續節點。 |
| `MATCHING_BROADCAST_BACKEND` | *(跟隨 phase 廣播)* | matching 廣播的方式：`http` 或 `mqtt`。 |
| `MATCHING_BROADCAST_TOPIC` | `integration/matching` | matching 廣播的通道。 |
| `MATCHING_BROADCAST_RECORDING_ENABLED` | `0` | 是否同時把 matching observation 寫入 JSONL。 |
| `MATCHING_BROADCAST_RECORDING_PATH` | `output/matching/matching_observations.jsonl` | matching observation 的 JSONL 路徑，相對路徑以 `CONFIG_ROOT` 為基準。 |

### backend 怎麼決定

| 用途 | 依序採用 | 都沒有設定時 |
| --- | --- | --- |
| edge 事件接收 | `EDGE_EVENT_BACKEND` | `http` |
| phase 廣播 | `PHASE_PUBLISH_BACKEND` → `EDGE_EVENT_BACKEND` | `mqtt` |
| matching 廣播 | `MATCHING_BROADCAST_BACKEND` → phase 廣播的 backend | `mqtt` |

- **edge 事件接收與 phase 廣播的預設不同：** 兩者都沒有設定時，edge 事件用 `http` 接收，phase 卻用 `mqtt` 廣播。建議明確寫出 `PHASE_PUBLISH_BACKEND`。
- 只設定 `EDGE_EVENT_BACKEND=http` 時，phase 也會走 `http`，這時需要 `PHASE_HTTP_BASE_URL`。正式環境的 phase 走 `mqtt`，範本寫明 `PHASE_PUBLISH_BACKEND=mqtt`，並需要下方的 MQTT 連線設定。
- `http` 推播目前沒有其他自動檢查：base URL 寫錯時，只會在每次推播時寫 WARNING，`phase` 健康節點顯示 `publish_failed`。

## MQTT 連線

phase、matching 廣播或 edge 事件任一個走 `mqtt` 時使用。broker 的連線狀態在健康回報的外部節點 `mqtt`（見 [HEALTH.md「外部節點」](HEALTH.md#外部節點)）。

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `MQTT_HOST` | `localhost` | broker host。 |
| `MQTT_PORT` | `1883` | broker port。 |
| `MQTT_QOS` | `1` | QoS：`0`、`1`、`2`。 |
| `MQTT_RETAIN` | `1` | 發布時是否設定 retain。 |
| `MQTT_CLIENT_ID` | *(未設定)* | MQTT client id；未設定時由 client 產生。 |
| `MQTT_AUTH_ENABLED` | `0` | 是否使用帳密驗證。 |
| `MQTT_USERNAME` | *(未設定)* | 帳號；`MQTT_AUTH_ENABLED` 開啟時必填。 |
| `MQTT_PASSWORD` | *(未設定)* | 密碼；`MQTT_AUTH_ENABLED` 開啟時必填。建議由 Secret 注入。 |

## 健康

integration_core 對外提供兩種健康資訊，各自設定，可以任意組合：

| | k8s probe | smart_health 回報 |
| --- | --- | --- |
| 端點 | `/startupz`、`/healthz`、`/readyz` | `/status`、`/topology` |
| 給誰看 | kubelet | Health App、維運人員 |
| 內容 | 200／503 | 各節點的燈號、原因、metrics |
| 提供者 | smart-workflow `HealthServer` | smart-health-record `StatusServer` |
| 設定 | `INTEGRATION_HEALTH_SERVER_*`，預設關閉 | `INTEGRATION_HEALTH_*`，預設開啟；設定 port 才啟動 StatusServer |

兩者的關係在 `/healthz`：`INTEGRATION_HEALTH_ENABLED=1` 且不是觀察模式時，`/healthz` 依回報執行緒的「無法恢復」判斷；否則依主迴圈心跳。說明見 [HEALTH.md](HEALTH.md#端點合約)。

### k8s probe

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `INTEGRATION_HEALTH_SERVER_ENABLED` | `0` | 是否啟動 probe server（`/startupz`、`/healthz`、`/readyz`）。 |
| `INTEGRATION_HEALTH_SERVER_HOST` | `0.0.0.0` | probe server 綁定位址。 |
| `INTEGRATION_HEALTH_SERVER_PORT` | `8081` | probe server port。 |
| `INTEGRATION_HEALTH_LIVENESS_TIMEOUT_SECONDS` | `30` | `/healthz` 的主迴圈心跳逾時。只在觀察模式或停用健康回報時使用。 |
| `INTEGRATION_HEALTH_READINESS_TIMEOUT_SECONDS` | `30` | `/readyz` 的最近進度逾時。 |
| `INTEGRATION_HEALTH_STARTUP_GRACE_SECONDS` | `10` | 啟動完成後，第一次心跳與進度的寬限秒數。 |

### smart_health 回報

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `INTEGRATION_HEALTH_ENABLED` | `1` | 總開關。`0` 時不建立 HealthMonitor、StatusServer 與回報執行緒，也不會以代碼 70 結束；MCMOT 失效時改以代碼 1 結束。 |
| `INTEGRATION_HEALTH_EXIT_ON_FAILURE` | `1` | `0` 為觀察模式：判斷為無法恢復時只寫 CRITICAL log（每 `INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS` 秒一行），不結束程式。 |
| `INTEGRATION_HEALTH_STATUS_HOST` | `127.0.0.1` | StatusServer 綁定位址；要讓其他主機讀取時設 `0.0.0.0`，只開放內網。 |
| `INTEGRATION_HEALTH_STATUS_PORT` | *(未設定)* | 設定時啟動 StatusServer（`GET /status`、`/topology`）；`0` 由系統選一個可用 port。綁定失敗時寫 ERROR，程式繼續執行。 |
| `INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS` | `120` | 主迴圈超過這個秒數沒有跑完一輪，判斷為無法恢復（`main_loop_stalled`）。必須大於 `LOOP_INTERVAL_SECONDS` 加 `RETRY_BACKOFF_SECONDS`，否則啟動失敗。也是 `phase` 節點的 stale 門檻。 |
| `INTEGRATION_HEALTH_STALE_AFTER_SECONDS` | *(由 `LOOP_INTERVAL_SECONDS` 推算)* | 覆寫主迴圈節點的 stale 門檻；未設定時為 `max(11, 3 × LOOP_INTERVAL_SECONDS)`。 |
| `INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS` | `5` | 有節點異常或等待時，健康摘要 log 的間隔秒數；也是觀察模式 CRITICAL log 的間隔。 |
| `INTEGRATION_HEALTH_SUMMARY_INTERVAL_SECONDS` | `60` | 全部節點正常（`ok` 或 `disabled`）時，健康摘要 log 的間隔秒數。`0` 或不大於 `INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS` 時，一律用 `INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS`。 |
| `INTEGRATION_HEALTH_SERVICE` | `integration` | HealthMonitor 的 service 名稱，需符合 `[a-z][a-z0-9_-]*`，否則啟動失敗。 |
| `INTEGRATION_HEALTH_INSTANCE` | *(主機名稱)* | HealthMonitor 的 instance。先轉小寫，仍不符合 `[a-z][a-z0-9_-]*` 時寫 WARNING，改用 `default`。 |

`INTEGRATION_HEALTH_*` 的數字格式錯誤，或不在允許範圍（逾時與間隔必須大於 0，`INTEGRATION_HEALTH_SUMMARY_INTERVAL_SECONDS` 可以是 0，port 在 0～65535）時，啟動失敗並寫出鍵名。

## 設定範例

### phase 廣播走 MQTT（正式環境）

```bash
PHASE_BROADCAST_ENABLED=1
PHASE_PUBLISH_BACKEND=mqtt
PHASE_TOPIC=integration/phase
PHASE_HEARTBEAT_SECONDS=600
MQTT_HOST=localhost
MQTT_PORT=1883
MQTT_QOS=1
MQTT_RETAIN=1
MQTT_AUTH_ENABLED=1
MQTT_USERNAME=<MQTT_USERNAME>
MQTT_PASSWORD=<MQTT_PASSWORD>
```

`<MQTT_USERNAME>` 這類佔位字串要換成實際值；忘了換時，啟動檢查會警告。

### edge 事件與 phase 都走 HTTP

```bash
EDGE_EVENT_BACKEND=http
EDGE_EVENT_HOST=0.0.0.0
EDGE_EVENT_PORT=9000
PHASE_PUBLISH_BACKEND=http
PHASE_HTTP_BASE_URL=http://localhost:9001
```

### edge 事件與 phase 都走 MQTT

```bash
EDGE_EVENT_BACKEND=mqtt
EDGE_EVENTS_TOPIC=edge/events
PHASE_PUBLISH_BACKEND=mqtt
PHASE_TOPIC=integration/phase
MQTT_HOST=localhost
MQTT_PORT=1883
```

### matching 結果廣播

```bash
MATCHING_BROADCAST_ENABLED=1
# 未設定時跟隨 phase 廣播的 backend
MATCHING_BROADCAST_BACKEND=mqtt
MATCHING_BROADCAST_TOPIC=integration/matching

# 同時寫入 matching observation（JSONL）
MATCHING_BROADCAST_RECORDING_ENABLED=1
MATCHING_BROADCAST_RECORDING_PATH=output/matching/matching_observations.jsonl
```

edge 事件接收與 phase 廣播一般用相同的協定；只有特殊整合需求才分開。新增協定請參考 `smart_messaging_core` 的協定文件與 route 設計。

## 舊名

仍然讀取，但啟動時會記警告，請改用新名稱。新名稱有值時以新名稱為準；同一組的舊名都有值時，以表格中排在前面的為準。

| 舊名 | 新名稱 |
| --- | --- |
| `EDGE_EVENTS_MQTT_TOPIC` | `EDGE_EVENTS_TOPIC` |
| `PHASE_MQTT_TOPIC` | `PHASE_TOPIC` |
| `MATCHING_BROADCAST_CHANNEL` | `MATCHING_BROADCAST_TOPIC` |
| `MATCHING_BROADCAST_RECORD_PATH` | `MATCHING_BROADCAST_RECORDING_PATH` |
| `MATCHING_BROADCAST_OBSERVATION_PATH` | `MATCHING_BROADCAST_RECORDING_PATH` |
| `INGESTION_HANDLER_CLASS` | `INGESTION_ENGINE_CLASS` |

## 已移除

程式不再讀取，設定了也沒有作用；啟動時會記警告「程式不再讀取，可以刪除」，可以從 env 檔、ConfigMap 刪除。

| 變數 | 原因 |
| --- | --- |
| `MONITOR_ENDPOINT` | 健康狀態改由 smart_health 回報（見 [HEALTH.md](HEALTH.md)），舊的 monitoring client 不再帶 endpoint，不送任何資料。 |
| `INTEGRATION_MONITOR_SERVICE_NAME` | 同上。 |
| `MONITOR_SERVICE_NAME` | 同上（原本是 `INTEGRATION_MONITOR_SERVICE_NAME` 的舊名）。 |
| `MQTT_ENABLED` | 程式讀取但沒有作用：是否使用 MQTT 由 `EDGE_EVENT_BACKEND`、`PHASE_PUBLISH_BACKEND`、`MATCHING_BROADCAST_BACKEND` 決定。 |
| `MQTT_HEARTBEAT_SECONDS` | 改用 `PHASE_HEARTBEAT_SECONDS`。 |
| `MCMOT_CONFIG_PATH` | 改用 `MCMOT_TRACKING_CONFIG_PATH` 與 `MCMOT_CAMERA_CONFIG_PATH`；不再支援單一設定檔或 `road_config.yaml`。 |
| `TRACKING_ENGINE_CLASS` | MCMOT 的執行實體固定為 `MCMOTEngine`，不能替換。 |
| `GLOBAL_MAP_VIS_CAMERAS` | 視覺化參數改由 `GLOBAL_MAP_VIS_CONFIG_PATH` 指向的 YAML 設定。 |
| `GLOBAL_MAP_VIS_CLASS_COLORS` | 同上。 |
| `GLOBAL_MAP_VIS_GLOBAL_COLOR` | 同上。 |
| `GLOBAL_MAP_VIS_GLOBAL_RADIUS_RATIO` | 同上。 |
| `GLOBAL_MAP_VIS_LABEL_SCALE` | 同上。 |
| `GLOBAL_MAP_VIS_LABEL_THICKNESS` | 同上。 |
| `GLOBAL_MAP_VIS_LOCAL_RADIUS_RATIO` | 同上。 |
| `GLOBAL_MAP_VIS_MODE` | 同上。 |
| `GLOBAL_MAP_VIS_OUTPUT` | 同上。 |
| `GLOBAL_MAP_VIS_RADIUS` | 同上。 |
| `GLOBAL_MAP_VIS_SHOW_CLASS` | 同上。 |
| `GLOBAL_MAP_VIS_SHOW_ID` | 同上。 |
| `GLOBAL_MAP_VIS_SHOW_LEGEND` | 同上。 |
| `GLOBAL_MAP_VIS_WINDOW` | 同上。 |

## 啟動時的檢查

啟動時、載入設定之前，依鍵清單 `src/integration/env_rules/` 檢查環境變數：

- 沒有問題時一行 INFO：`環境變數檢查：N 個鍵，沒有問題`。
- 有問題時一行 WARNING 摘要：`環境變數檢查：N 項警告（不影響啟動；各鍵說明見 docs/ENV.md）`，接著每項一行 WARNING，格式為 `鍵: 說明`。
- 同一個程序只檢查一次。app 先檢查時，integration_core `main()` 的檢查不再執行。
- 直接執行 `python main.py` 時，檢查在載入設定之前；被 app 載入時由 app 先檢查。

**只警告，不擋啟動**，也不影響 `/status`、`/healthz` 與 `INTEGRATION_HEALTH_EXIT_ON_FAILURE`。原本就會讓啟動失敗的值照舊失敗，檢查的警告會先出現在 log 裡，看得出是哪個鍵：

- 載入設定時轉成數字的鍵：`MQTT_PORT`、`MQTT_QOS`、`PHASE_HEARTBEAT_SECONDS`、`PHASE_HTTP_TIMEOUT_SECONDS`、`EDGE_EVENT_PORT`、`EDGE_EVENT_MAX_AGE`、`EDGE_EVENT_DEDUP_TTL_SECONDS`、`EDGE_EVENT_DEDUP_MAX_ENTRIES`、`LOOP_INTERVAL_SECONDS`、`RETRY_BACKOFF_SECONDS`、`PIPELINE_SUMMARY_INTERVAL_SECONDS`、`NON_WORKING_IDLE_SECONDS`、`TRAJECTORY_*`（布林鍵 `TRAJECTORY_INCLUDE_BOXES` 除外）。這些鍵寫成空白（`KEY=`）也會失敗，不會用預設值。
- `INTEGRATION_HEALTH_*` 的數字與 service（見[smart_health 回報](#smart_health-回報)）；這些鍵空白時用預設值。
- `INTEGRATION_HEALTH_SERVER_ENABLED` 開啟時，`INTEGRATION_HEALTH_SERVER_PORT` 與三個 `INTEGRATION_HEALTH_*_SECONDS` 逾時。
- 條件式必填的路徑：`MCMOT_ENABLED` 開啟時的兩個 MCMOT 設定檔、`GLOBAL_MAP_VIS_ENABLED` 開啟時的 `GLOBAL_MAP_VIS_CONFIG_PATH`。

| 規則 | 內容 |
| --- | --- |
| 型別 | 整數、小數、port（1～65535）轉換失敗或超出範圍；布林值無法辨識；列舉不在可選值（`EDGE_EVENT_BACKEND`、`PHASE_PUBLISH_BACKEND`、`MATCHING_BROADCAST_BACKEND` 為 `http`／`mqtt`，`MQTT_QOS` 為 `0`～`2`，`EDGE_EVENT_STALE_MODE` 為 `freeze`／`unknown`，`LOG_LEVEL`）。空白視為未設定，不警告。 |
| 條件必填 | 程式沒有預設值、缺了會失敗或沒有作用的組合：`MCMOT_ENABLED` 開啟時的 `MCMOT_TRACKING_CONFIG_PATH`、`MCMOT_CAMERA_CONFIG_PATH`；`GLOBAL_MAP_VIS_ENABLED` 開啟時的 `GLOBAL_MAP_VIS_CONFIG_PATH`；`MQTT_AUTH_ENABLED` 開啟時的 `MQTT_USERNAME`、`MQTT_PASSWORD`；phase 廣播開啟且走 `http`，或 matching 廣播開啟且走 `http` 時的 `PHASE_HTTP_BASE_URL`。 |
| 佔位字串 | 值含範本的佔位寫法 `<大寫字母、數字、底線>`，例如 `<MQTT_PASSWORD>`。 |
| 未知鍵 | 符合下列前綴、但不在清單的鍵；只差一兩個字時附上最相近的現行鍵名。前綴：`INTEGRATION_`、`EDGE_EVENT_`、`EDGE_EVENTS_`、`MCMOT_`、`MATCHING_BROADCAST_`、`PHASE_`、`PIPELINE_`、`TRAJECTORY_`、`MQTT_`、`GLOBAL_MAP_VIS_`、`MONITOR_`、`RULES_`、`FORMAT_`、`INGESTION_`、`SCHEDULER_`、`NON_WORKING_`、`RETRY_`、`LOOP_`。其他前綴的鍵（例如 edge 的 `EDGE_` 鍵）不檢查。 |
| 舊名 | 見[舊名](#舊名)，訊息會說明目前哪個鍵生效。 |
| 已移除 | 見[已移除](#已移除)。 |

- **排程檔的 `enabled_env`：** 排程檔中 pipeline 的 `enabled_env` 指定的鍵視為布林鍵（預設開啟）；只有明確關閉時才停用該 pipeline。
- **k8s 連結變數不算未知鍵：** k8s 依 Service 名稱自動加入的變數（`*_SERVICE_HOST`、`*_SERVICE_PORT*`、`*_PORT_<數字>_TCP*` 等，以及值為 `tcp://…` 的 `*_PORT`），例如 Service 名稱為 `mqtt` 時的 `MQTT_SERVICE_HOST`。注意：這時 k8s 也會注入 `MQTT_PORT=tcp://…`，程式讀 `MQTT_PORT` 時會啟動失敗；檢查會先寫一行 `MQTT_PORT` 的型別警告。
- **訊息不印值：** 只有整數、小數、布林、port、列舉型別的鍵會印出收到的值（方便看出打錯什麼）；佔位字串只印 `<…>` 本身。其他鍵（路徑、URL、帳密等）一律不印值。

**app 補上自己的鍵：** 使用 integration_core 的 app 在載入 integration_core 之前，以 `integration.env_rules.register()` 加入自己讀的鍵、`register_prefixes()` 加入自己的前綴，就不會被當成未知鍵（smart_intersection_safety_app 的做法見 `src/smart_intersection_safety_app/app/env_keys.py`）。沒有註冊的 app 鍵如果落在上面的前綴內，會出現「不是程式認得的鍵」的警告，只是警告。`integration.env_rules` 只用標準函式庫，只要把 `src` 加進 `sys.path` 就能單獨 import，部署工具可以直接用 `check_env()` 檢查一份設定。
