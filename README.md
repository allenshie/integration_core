# Integration Daemon

整合端為常駐工作流程服務：接收 edge 事件、依據工作階段切換 pipeline，並以 smart_health 回報各節點的健康狀態。

## 文件

- [核心工作流程（分層與客製化）](docs/CORE_WORKFLOW.md)
- [環境變數說明（含協議範例）](docs/ENV.md)
- [健康檢查與健康回報](docs/HEALTH.md)
- [Pipeline 排程設定](docs/CORE_WORKFLOW.md#pipeline-排程設定)
- [pipeline_summary 輸出說明](docs/PIPELINE_SUMMARY.md)
- [部署指南（Docker/K8s）](docs/DEPLOYMENT.md)
- [MC-MOT 外部專案說明](https://github.com/ChenPingChen/MCMOT)
- [變更紀錄](CHANGELOG.md)

## 快速開始

```bash
cd integration
cp .env.example .env
uv venv --python /usr/bin/python3.10
source .venv/bin/activate
uv pip install -e .
python main.py
```

## Core Concepts

`integration_core` 提供的是可重用的流程編排骨架，將資料流拆分為：

1. phase / pipeline 選擇
2. pipeline 內節點 task 執行
3. task 背後 engine 的可插拔實作

典型正式流程如下：

`IngestionTask -> MCMOTTask -> FormatConversionTask -> RuleEvaluationTask -> EventDispatchTask`

其中：
- `IngestionTask`：接收 edge 端推理事件
- `MCMOTTask`：執行跨相機追蹤與全域物件整理
- `FormatConversionTask`：將 tracking 結果轉為規則引擎可消費的 `rules_payload`
- `RuleEvaluationTask`：執行場域規則判定
- `EventDispatchTask`：將規則事件分流到外部通報對象

## Customization

場域專案通常不直接修改 core task，而是透過設定替換對應 engine：

- `FORMAT_STRATEGY_CLASS`
- `RULES_ENGINE_CLASS`
- `EVENT_DISPATCH_ENGINE_CLASS`

若需調整 phase 對應 pipeline，則修改 `PIPELINE_SCHEDULE_PATH` 指向的排程設定。

更多流程與擴充說明請見：
- `docs/CORE_WORKFLOW.md`

## 安裝成套件（建議）

若作為子模組或需要在 Docker/K8s 使用，建議安裝成套件（避免手動設定 PYTHONPATH）。
透過 `pip install -e .` 安裝時，`pyproject.toml` 會一併安裝外部 `MCMOT` Git 依賴，因此不需要再另外安裝內建版本的 MC-MOT 模組。
若需要啟用全局地圖視覺化，請參考 `data/config/global_map_vis.example.yaml`，再依環境另存為實際使用的視覺化設定檔，並在 `.env` 或啟動環境中明確設定 `GLOBAL_MAP_VIS_CONFIG_PATH`。

```bash
cd integration
pip install -e .
```

## 測試驗證

若要驗證 `integration_core` 在安裝成套件後可正常載入外部 `MCMOT` 與相關依賴，可先安裝測試額外套件，再執行現有的 `test_mcmot_adapter`：

```bash
cd integration
pip install -e ".[test]"
pytest tests/test_mcmot_adapter.py -q
```

## 目錄結構

```
integration/
├── main.py
├── .env(.example)
├── src/integration/
├── data/
└── README.md
```

## 子專案使用

若作為子模組導入，建議以套件方式安裝（`pip/uv install -e .`），避免手動設定
`PYTHONPATH`。並於 `.env` 設定 `CONFIG_ROOT`、`PIPELINE_SCHEDULE_PATH` 及需要的
plugin class path。

### 範例（主專案使用）

主專案目錄結構：

```
my_project/
├── integration/  # core 子模組
├── pipeline_schedule.json
└── .env
```

主專案 `.env`：

```
CONFIG_ROOT=/app/my_project
PIPELINE_SCHEDULE_PATH=pipeline_schedule.json
PHASE_ENGINE_CLASS=integration.pipeline.control.phase_engine:DebouncedPhaseEngine
SCHEDULER_ENGINE_CLASS=smart_warehouse_app.app.schedulers.iron_gate:IronGateSchedulerEngine
```

容器啟動時可直接執行：

```
python /app/my_project/integration/main.py
```

## 健康檢查與健康回報

**健康回報預設開啟**（`INTEGRATION_HEALTH_ENABLED=1`）：pipeline 的每個節點（`ingest`、`mcmot`、`matching`、`format`、`rules`、`dispatch`，以及 `phase`）都有燈號、原因與 metrics，定期寫健康摘要 log；判斷為無法恢復（主迴圈卡住、MCMOT 失效等）時以代碼 70 結束程式，交給 k8s 或 systemd 重啟。

- 設定 `INTEGRATION_HEALTH_STATUS_PORT` 時啟動 StatusServer，可以用 `GET /status` 查看各節點的狀態。
- `INTEGRATION_HEALTH_EXIT_ON_FAILURE=0` 為觀察模式：只寫 CRITICAL log，不結束程式。
- `INTEGRATION_HEALTH_ENABLED=0` 關閉健康回報。

k8s probe 端點另外開啟（預設關閉）：

```
INTEGRATION_HEALTH_SERVER_ENABLED=1
INTEGRATION_HEALTH_SERVER_HOST=0.0.0.0
INTEGRATION_HEALTH_SERVER_PORT=8081
```

啟用後提供 `GET /startupz`、`GET /healthz`、`GET /readyz`。

端點的意義、節點、燈號的判讀與 log 格式見 [docs/HEALTH.md](docs/HEALTH.md)；環境變數見 [docs/ENV.md 的「健康」](docs/ENV.md#健康)。
