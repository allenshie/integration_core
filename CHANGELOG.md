# Changelog

## 未發布

導入 smart_health 健康回報（預設開啟），啟動時檢查環境變數，統一布林值的解析，並移除不再使用的 monitoring 設定。

### 依賴

- smart-workflow 改為 `aed9c8df0e7b09566628b4dfa6e2ef9bf073a916`（tag `v0.2.2`），並由它帶入 smart-health-record（PyPI，`>=0.2.0`）。
- `requirements.txt` 和 `pyproject.toml` 一致：MCMOT 從 `20d4c93` 改為 `c056c2c4c8d919384822041392612b1a87e44c90`，repo 搬到 `allenshie/MCMOT`（private，要有讀取權限），並補上 `loguru>=0.7.3`。
- smart-workflow 0.2.1／0.2.2 的相容性差異：`HealthState` 的時間差改用 monotonic 時鐘；`MonitoringClient` 也攔截 `OSError`（例如逾時）。0.2.2 把 smart-health-record 的版本範圍改為 `>=0.2.0`（不設上限），程式沒有改變；smart-health-record 0.2.0 只新增外部節點相關的 API，沒有外部節點時 `/topology`、`/status` 的輸出和 0.1.1 相同。

### 效能

- edge 事件寫入軌跡庫時移除重複的 `deepcopy`：`models` 每個事件只複製一次，同事件的偵測共用；快照內容不變。

### 新增

- **全域物件新增 `new_points`：** 配對成功的那一輪，`mc_mot_global_objects` 的每個物件多帶上次配對成功之後新增的軌跡點（`timestamp`、`x`、`y`，由舊到新；沒有新點時為空清單）。物件第一次出現時會包含 MCMOT 已保留的整段軌跡。`trajectory` 仍只有最後一點，全域地圖與 matching broadcast 不變，錄製檔不寫入 `new_points`。
- **健康回報（預設開啟）：** pipeline 的每個節點都有燈號、原因與 metrics，定期寫健康摘要 log。節點、燈號的判讀與 log 格式見 `docs/HEALTH.md`。
  - MCMOT pipeline 的節點：`ingest`、`mcmot`、`matching`、`format`、`rules`、`dispatch`（lane `main`）；另有 `phase` 節點（lane `control`），只記錄 phase 的判斷與推播，不包含 pipeline。
  - 目前 phase 不使用的節點、`MCMOT_ENABLED=0` 時 `mcmot` 之後的節點，顯示為停用。
  - `main` lane 的節點 10 秒算卡住（`stuck`）；主迴圈節點的 stale 門檻為 `max(11, 3 × LOOP_INTERVAL_SECONDS)`。卡住的節點先轉紅，其他節點顯示 `lane_blocked`。
  - 健康回報的 instance 先轉小寫再檢查，主機名稱含大寫字母時不會變成 `default`。
  - smart-workflow 與 smart_health 的 log（狀態改變、健康摘要、CRITICAL）轉到 loguru，和其他 log 一起輸出。
- **新的環境變數 `INTEGRATION_HEALTH_*`**（說明見 `docs/ENV.md`「smart_health 回報」）：

  | 變數 | 預設 | 說明 |
  | --- | --- | --- |
  | `INTEGRATION_HEALTH_ENABLED` | `1` | 總開關 |
  | `INTEGRATION_HEALTH_EXIT_ON_FAILURE` | `1` | `0` 為觀察模式：只寫 CRITICAL，不結束程式 |
  | `INTEGRATION_HEALTH_STATUS_HOST` | `127.0.0.1` | StatusServer 綁定位址 |
  | `INTEGRATION_HEALTH_STATUS_PORT` | *(未設定)* | 設定時啟動 StatusServer（`GET /status`） |
  | `INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS` | `120` | 主迴圈多久沒有跑完一輪算 `main_loop_stalled` |
  | `INTEGRATION_HEALTH_STALE_AFTER_SECONDS` | *(推算)* | 覆寫主迴圈節點的 stale 門檻 |
  | `INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS` | `5` | 有異常時的健康摘要間隔 |
  | `INTEGRATION_HEALTH_SUMMARY_INTERVAL_SECONDS` | `60` | 全部正常時的健康摘要間隔 |
  | `INTEGRATION_HEALTH_SERVICE` | `integration` | HealthMonitor 的 service |
  | `INTEGRATION_HEALTH_INSTANCE` | *(主機名稱)* | HealthMonitor 的 instance |

  `INTEGRATION_HEALTH_SERVER_*`（k8s probe）的名稱、預設值不變；健康回報開啟而且不是觀察模式時，`/healthz` 改依「無法恢復」的判斷回應。
- **外部節點（smart-health-record 0.2.0）：** 用到的外部服務在 `/status`、`/topology` 的 `externals` 呈現（Health App 0.4.0 以上的「外部」區），和程式自己的問題分開。說明見 `docs/HEALTH.md`「外部節點」。
  - `mqtt`（`MQTT broker`，連線型）：有節點用到 mqtt route 時登記，掛在 `ingest`（`EDGE_EVENT_BACKEND=mqtt`）、`matching`（匹配廣播走 `mqtt`）、`phase`（`PHASE_BROADCAST_ENABLED=1` 且走 `mqtt`）。所有 mqtt route 共用同一條 broker 連線，所以只有一個。
  - 連線狀態由獨立的背景執行緒每秒讀一次 `is_connected`，改變時才記錄；主迴圈卡住時仍會更新。
  - broker 斷線時 `mqtt` 轉紅（`disconnected`），用到它的節點顯示灰色 `waiting(external_unavailable)`，不會另外轉紅；外部服務無法使用不會讓程式結束。
  - 健康摘要 log 不列外部節點（smart-workflow 0.2.2）；外部節點的狀態改變由 smart_health 寫一行，例如 `external mqtt: ok -> unavailable (reason=disconnected)`。
  - `HealthNodeSpec.externals` 宣告節點用到的外部服務（`HealthExternalSpec`，`mqtt_external(route)`）；app 可以登記請求型的外部節點，並以 `health_external(context, id)` 取得 recorder 記錄結果。
- **app 擴充用的三個 context resource**（都是選填，沒有設定時行為不變；用法見 `docs/HEALTH.md`「app 擴充」）：
  - `health_extra_externals`：替既有節點加上外部節點（例如無號誌路口告示牌走 `mqtt` 時的 `dispatch`）。
  - `health_extra_nodes`：登記背景工作的節點，lane 只能是新的 `background`（非循序）或 `control`。`HealthNodeSpec` 新增 `track_stale`，`False` 時不判 stale。
  - `background_services`：在 workflow 開始前依序啟動、結束時反序停止的服務。
- pipeline 可以用 classmethod `health_nodes(config)` 宣告自己的節點；沒有宣告的 pipeline 不貢獻節點，啟動時寫一行 INFO。
- **啟動時的環境變數檢查：** 新的 `integration.env_rules`（只用標準函式庫）登記程式讀取的所有鍵（型別、分類、預設值、舊名、已移除），`main()` 在載入設定之前檢查，直接執行 `python main.py` 時也在載入設定之前。只寫 log、**不擋啟動**：沒有問題時一行 INFO，有問題時一行 WARNING 摘要加每項一行（型別錯誤、條件式必填、範本的佔位字串、前綴內的未知鍵與最相近的鍵名、舊名、已移除的鍵）。str 與帳密的值不寫進 log。app 以 `register()`、`register_prefixes()` 加入自己的鍵與前綴。規則見 `docs/ENV.md`「啟動時的檢查」。
- **`TRAJECTORY_INCLUDE_BOXES`（預設 `0`）：** 開啟時 `TrajectoryStore` 保留每個軌跡點的偵測框，並以 `local_boxes` 送給 MCMOT，供 `policies.continuity.edge_cut`（畫面邊緣換車時切斷軌跡）使用。關閉時不保留也不送出。
- **`MCMOT_LOG_LEVEL`（預設 `WARNING`）：** 只限制 MCMOT 的 log 等級，說明見 `docs/ENV.md`「MC-MOT」。

### 行為改變

- **log 變少：** MCMOT 的 INFO（啟動過程、每批摘要、單一物件的發號與接續結果）預設不再輸出，要看時設 `MCMOT_LOG_LEVEL=INFO`。沒有追蹤編號的偵測框原本每筆兩行 WARNING，改為每 60 秒一行 INFO `untracked_edge_detections`，逐筆內容降為 DEBUG；格式錯誤的偵測框照舊逐筆寫 WARNING，但不再多寫一行數量。
- 軌跡只從最舊的一端移除過期的點，已是標準格式的軌跡整條檢查一次就送出，不再逐點重建；`MCMOTEngine` 送出的 `local_trajectory` 因此是 tuple（原本是 list），內容不變。
- **以代碼 70 結束：** 健康回報開啟時（預設），下列情況判斷為無法恢復，寫一行 CRITICAL 後以代碼 70 結束程式，交給 k8s 或 systemd 重啟。觀察模式（`INTEGRATION_HEALTH_EXIT_ON_FAILURE=0`）只寫 CRITICAL，不結束。

  | reason | 情況 |
  | --- | --- |
  | `main_loop_stalled` | 主迴圈超過 `INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS`（預設 120）沒有跑完一輪 |
  | `mcmot_failed` | MCMOT 進入失效狀態 |
  | `background_dead` | app 登記的背景執行緒在該工作時死掉 |

- **MCMOT 失效狀態的結束代碼：** 健康回報開啟時為 70（原本是 1）；`INTEGRATION_HEALTH_ENABLED=0` 時維持 1。
- 健康回報開啟時，`INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS` 必須大於 `LOOP_INTERVAL_SECONDS + RETRY_BACKOFF_SECONDS`，否則啟動失敗（訊息寫出三個值與鍵名）。預設 120 > 5 + 10。
- **節點 task 的 status 改成 `success`／`skipped`／`failed`**（payload 不變）。`MCMOTPipelineTask`、`PhaseTask` 的 status 不變。

  | task | 原本 | 現在 |
  | --- | --- | --- |
  | `IngestionTask` | `ingestion_done` | 有新事件 `success`，沒有 `skipped` |
  | `MCMOTTask` | `mc_mot_done`、`mc_mot_failed`、`mc_mot_skipped` | 有 matching 而且成功 `success`；cadence 未到或停用 `skipped`；失敗 `failed`（`reason` 為失敗原因） |
  | `MatchingBroadcastTask` | `matching_broadcast_done`／`_failed`／`_skipped` | `success`／`failed`／`skipped` |
  | `FormatConversionTask` | `format_conversion_done` | `success` |
  | `RuleEvaluationTask` | `rules_done` | `success` |
  | `EventDispatchTask` | `event_dispatch_done` | 沒有失敗 `success`；有失敗 `failed`（`reason=dispatch_failed`） |

- **布林值的解析統一**（升級前請確認）：所有布林鍵改用同一套規則，`1`／`true`／`yes`／`on` 為開啟，`0`／`false`／`no`／`off` 為關閉（去空白、不分大小寫）；未設定、空白與無法辨識的值用預設值，無法辨識時啟動檢查會警告。

  | 值 | 原本 | 現在 |
  | --- | --- | --- |
  | 空白（`KEY=`） | 開啟 | 預設值 |
  | 無法辨識（例如 `enable`、`flase`） | 開啟 | 預設值，並寫 WARNING |

  預設為開啟的鍵不受影響。預設為關閉的鍵在這兩種情況下從開啟變成關閉：
  - `MQTT_AUTH_ENABLED`
  - `MATCHING_BROADCAST_ENABLED`
  - `MATCHING_BROADCAST_RECORDING_ENABLED`
  - `GLOBAL_MAP_VIS_ENABLED`
  - `INTEGRATION_HEALTH_SERVER_ENABLED`：例如 `INTEGRATION_HEALTH_SERVER_ENABLED=`（空白）原本會啟動 probe server，現在不會，k8s 的 probe 會失敗。

  `CONFIG_SUMMARY` 原本只認 `1`／`true`／`yes`（空白與無法辨識本來就是關閉），現在也認 `on`。排程檔的 `enabled_env` 維持原本的行為（只有明確關閉才停用該 pipeline）。升級前請確認布林鍵都寫成明確的 `0` 或 `1`。
- 設定 `MONITOR_ENDPOINT` 時，啟動不再出現 `MonitoringClient` 的淘汰 WARNING 與 `DeprecationWarning`（改為啟動檢查的「程式不再讀取」警告，見下方「移除」）。

### 移除

- **`MONITOR_ENDPOINT`、`INTEGRATION_MONITOR_SERVICE_NAME`、舊名 `MONITOR_SERVICE_NAME`：** 程式不再讀取。健康狀態改由 smart_health 回報；`build_context()` 建立的 `MonitoringClient` 不帶 endpoint（`TaskContext` 仍需要 monitor），不送任何資料。
- **`MQTT_ENABLED`：** 程式讀取但沒有作用；是否使用 MQTT 由 `EDGE_EVENT_BACKEND`、`PHASE_PUBLISH_BACKEND`、`MATCHING_BROADCAST_BACKEND` 決定。
- 上面四個鍵仍設定時，啟動檢查會警告「程式不再讀取，可以刪除」，不影響執行。請從 env 檔與 ConfigMap 刪除。
- `AppConfig.monitor_endpoint`、`AppConfig.monitor_service_name`、`MqttConfig.enabled` 欄位。
- `.env.example` 刪除上面四個鍵，以及註解掉的舊名 `EDGE_EVENTS_MQTT_TOPIC`、`PHASE_MQTT_TOPIC`。

### 文件

- `.env.example`：明確寫 `PHASE_PUBLISH_BACKEND=mqtt`（正式環境的 phase 走 MQTT）；`PHASE_HTTP_BASE_URL` 註明只有走 http 時才需要；加入 `INTEGRATION_HEALTH_ENABLED`、`INTEGRATION_HEALTH_EXIT_ON_FAILURE`、`INTEGRATION_HEALTH_STATUS_PORT`、`INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS`。範本的值通過啟動檢查，沒有警告（有測試）。
- `docs/ENV.md` 重寫：依鍵清單列出每個鍵的預設值與說明，新增「舊名」「已移除」「啟動時的檢查」與 backend 的推算方式。`tests/test_env_rules_docs.py`、`tests/test_env_docs_defaults.py` 檢查 ENV.md、範本和鍵清單一致。
- 新增 `docs/HEALTH.md`：端點合約、燈號、節點與門檻、無法恢復時的處理、StatusServer、metrics、log 與判讀方式、app 擴充。
- `README.md`：「健康檢查與健康回報」改寫，文件清單加上 HEALTH.md 與本檔，移除不存在的 `docs/EDGE_COMM_ADAPTER.md`。
- `docs/CORE_WORKFLOW.md`、`docs/PIPELINE_SUMMARY.md`：修正 heartbeat 與 `dispatched` 的描述。

### 升級注意事項（smart_warehouse_app 等使用 integration_core 的 app）

- **MCMOT 需先升級到舊 repo 的 `37c4c2e` 或 `allenshie/MCMOT` 的任一版本，才可開啟 `TRAJECTORY_INCLUDE_BOXES`**；舊版會拒收每個物件，沒有任何全域編號，而且程式不會停止。退回舊版時先關閉這個變數，再退回程式；MCMOT 設定檔也要一起退回，舊版不認得新的 `continuity` 設定，會啟動失敗。
- MCMOT 的新功能預設關閉，但沿用舊設定檔時，輸出仍和 `9b0a04b` 不同；要得到預期結果需同時更新 MCMOT 設定檔。開啟 `edge_cut` 時，每台啟用的相機都要設定 `image_size`，否則 MCMOT 初始化失敗（見 `docs/ENV.md`「軌跡保存」）。
- 健康回報預設開啟：判斷為無法恢復時程式會以代碼 70 結束。只想先觀察時設 `INTEGRATION_HEALTH_EXIT_ON_FAILURE=0`。
- app 自己讀的環境變數要用 `integration.env_rules.register()` 註冊（前綴用 `register_prefixes()`），否則落在 integration_core 前綴內的鍵（例如 `PIPELINE_`、`INTEGRATION_`）會出現「不是程式認得的鍵」警告；只是警告，不影響執行。
- `MONITOR_ENDPOINT` 不再有作用，健康狀態改看 `/status`（設定 `INTEGRATION_HEALTH_STATUS_PORT`）與健康摘要 log。用到 `AppConfig.monitor_endpoint`、`monitor_service_name` 或 `MqttConfig.enabled` 的程式要刪除這些參照。
- 節點 task 的 status 字串改了（見上方表格）；比對舊字串的程式或測試要修改。
- 布林鍵的空白與無法辨識的值改用預設值，特別是 `INTEGRATION_HEALTH_SERVER_ENABLED`。
