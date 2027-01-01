# NomoSmart 升級指南

[English](UPGRADING.md) | 繁體中文

這份指南說明如何升級既有的 NomoSmart 部署。請先讀[通用步驟](#通用步驟)，再讀**從目前版本到
目標版本之間每一版**的注意事項（最新版在最上面）。每一版改了什麼請見
[CHANGELOG.zh-TW.md](CHANGELOG.zh-TW.md)。

發佈新版本不會自動升級既有部署。請一次升級一個部署，升級前先讀該版的 GitHub Release
與安裝包內附的升級說明。

## 通用步驟

1. **驗證安裝包。** 核對公佈的 SHA-256、OpenPGP 簽章與映像摘要，並用經由獨立可信管道取得
   的簽署者指紋驗包（見[驗證安裝包](README.zh-TW.md#安裝前準備)）。
2. **保留復原所需的資料。** 保留既有資料、設定、加密金鑰與 TLS／CA 材料，並檢查目前與目標
   部署的差異。
3. **停止舊的寫入程序。** 暫停舊的匯入與目錄同步 producer，停止舊的 Worker 與 Beat。
   Frontend、Backend、Worker 與 Beat 一起更新，避免兩個版本同時寫入。
   - **Helm：** 需要停止應用程式時（例如版本說明要求先備份），把四個元件縮到 0，等到不再列出
     任何應用程式的 Pod。資料庫與其他內建服務會繼續執行，`beat.haEnabled` 的設定不影響做法。
     升級完成前，使用者無法登入。

     ```sh
     kubectl --context <context> -n <namespace> scale deployment --replicas=0 -l 'app.kubernetes.io/instance=<release>,app.kubernetes.io/component in (frontend,backend,worker,beat)'
     ```

     ```sh
     kubectl --context <context> -n <namespace> get pods --field-selector=status.phase=Running -l 'app.kubernetes.io/instance=<release>,app.kubernetes.io/component in (frontend,backend,worker,beat)'
     ```

     下一次 `helm upgrade` 會重新啟動 Worker 與 Beat；Frontend 與 Backend 沒有使用自動擴展時也會
     一起啟動。**設定 `autoscaling.frontend.enabled` 或 `autoscaling.backend.enabled` 時，該元件會
     停在 0**：自動擴展在 0 時暫停，chart 又把 Pod 數交給它決定。請自行調回 `replicaCount` 的
     數量，自動擴展就會恢復運作。

     - Frontend 使用自動擴展：`helm upgrade --wait` 會在該元件仍為 0 時回報成功。請在該版最後
       一次 `helm upgrade` 之後調整。
     - 只有 Backend 使用自動擴展：新的 Frontend 會等待 Backend，`helm upgrade --wait` 會逾時。
       請在指令執行期間調整 Backend。

     ```sh
     kubectl --context <context> -n <namespace> scale deployment --replicas=<replicaCount> -l 'app.kubernetes.io/instance=<release>,app.kubernetes.io/component=<frontend 或 backend>'
     ```

     不論哪種設定，最後都用 `kubectl get deployment` 確認四個元件都已就緒。
4. **資料庫向前移轉。** 用正常的移轉流程升到目標版本；全新資料庫從基線開始套用之後所有移轉。
   不可修改歷史 SQL，也不可手動刪除歷史欄位。
   - 目前的目標版本與 checksum 以[移轉契約](deploy/migrations/release-contract.json)為準。
   - **Compose：** 舊版建立的安裝會在 `deploy/docker/nomosmart.env` 固定舊目標。啟動新版前，
     請把 `MIGRATION_REQUIRED_VERSION` 與 `MIGRATION_REQUIRED_CHECKSUM` 改成目標版本的值
     （見[移轉目標](#移轉目標)），否則 bootstrap 會以 `database_migration_version_unexpected`
     停止（資料不受影響）。
   - **Helm：** 每一版的 chart 預設就是該版的目標。請用檢視過的完整 values 搭配
     `--reset-values`，不要用 `--reuse-values`。
   - **由安裝工具建立的 Helm 部署，目標版本有新移轉時：** 安裝工具完成後，部署的 values 是
     `installer.deploymentStage=operational`。這個階段 chart 不會產生 migration Job 與
     bootstrap Job，只改映像標籤升級時不會執行移轉：新的後端 Pod 會停在
     `database_migration_target_missing`，舊的 Backend、Frontend 與 Worker 照常服務，資料不受影響。
     預設的獨立 Beat（`beat.haEnabled=false`）在升級開始時就會停止，排程工作會暫停，直到完成下面
     兩個步驟。請用同一份檢視過的完整 values（含新的映像標籤）分兩次升級：
     1. 設定 `installer.deploymentStage=application`，`bootstrap.deploymentPhase` 維持
        `operational`、`bootstrap.finalize.enabled` 維持 `false`，用 `--wait --wait-for-jobs`
        升級。等 migration Job 顯示到達目標版本、bootstrap Job 完成、Pod 就緒。
     2. 把 `installer.deploymentStage` 改回 `operational`，用 `--wait` 再升級一次。

     可先用 `helm template` 加同樣的參數，確認第 1 次會產生 migration 與 bootstrap Job。
     版本說明沒有列出新移轉時，升級一次即可。

     新的 Pod 要等 `bootstrap.waitSeconds`（預設 600 秒）後才會回報
     `database_migration_target_missing`，所以 `helm upgrade --wait` 可能先逾時。如果已經試過
     只升級一次，直接從第 1 步開始即可，不需要先回復版本。
5. **完成並確認。** 確認服務就緒、可以登入、既有資料可以讀取。已經完成過 finalize 的部署
   （Helm 的 `bootstrap.deploymentPhase`、Compose 的 `DEPLOYMENT_PHASE` 是 `operational`）升級後
   不用再跑一次，除非該版說明要求。還沒完成過的部署，請先完成 bootstrap、一般管理員登入與
   finalize。

**版本回復。** 應用程式回復與資料庫結構回復是兩件不同的事。不要用刪表的方式降版，也不要讓
舊的 Worker 寫入新格式的資料。請用保留的快照與相容的版本復原。

只還原資料庫副本時，搜尋索引、物件儲存與圖譜仍保留升級後寫入的內容。還原後的資料庫不會
指向這些內容，所以舊版不會使用它們。升級後才發布的文件在回復後會消失，請重新發布。
升級後切換版本、停用或刪除的文件，要連同 OpenSearch snapshot 一起還原才搜尋得到。

## 移轉目標

| 版本 | 移轉目標 | Checksum（Flyway） | 新增的移轉 |
| --- | --- | --- | --- |
| 0.6.7 | 095 | `651259154` | V095 |
| 0.6.6 | 094 | `62678933` | V094 |
| 0.6.5 | 093 | `-1164497295` | V077–V093 |
| 0.6.4 | 076 | `1639485671` | V076 |
| 0.6.3 | 075 | `-676671939` | 無 |
| 0.6.2 | 075 | `-676671939` | V075 |
| 0.6.1 | 074 | `211231438` | 無 |
| 0.6.0 | 074 | `211231438` | V071–V074 |
| 0.5.2 | 070 | `135363118` | 無 |
| 0.5.1 | 070 | `135363118` | 無 |
| 0.5.0 | 070 | `135363118` | V070 |
| 0.4.2 | 069 | `-1562058873` | V069 |
| 0.4.1 | 068 | `-1307752697` | V068 |
| 0.4.0 | 067 | `1913543487` | V064–V067 |
| 0.3.0 | 063 | `1135291166` | V062–V063 |
| 0.2.5 | 061 | `1514288448` | V058–V061 |
| 0.2.4 | 057 | `-398616135` | V057 |
| 0.2.3 | 056 | `99561060` | V054–V056；全新資料庫改由 B054 基線開始 |
| 0.2.0–0.2.2 | 053 | — | V052–V053 |
| 0.1.0–0.1.2 | 051 | — | B051 基線；既有資料庫保留 V001–V051 |

「—」表示該版的移轉契約對基線與一般移轉各列一組 checksum，請以該版安裝包內的移轉契約為準。

## 各版注意事項

### 升級到 0.6.7（從 0.6.6）

- **整合 API：請檢查會讀取引用標題的應用程式。** `url_citation` 的 `title` 改為引用文件的名稱。需要引用內容開頭文字的應用程式，請改讀 `nomosmart:citation` 的 `title`；要把每份文件只列一次，請用 `nomosmart:referenced_documents`。使用升級前的 `Idempotency-Key` 重試時，會回傳當時儲存的回應與原本的標題。
- **監控：請用 `/api/v1/ready` 偵測 Neo4j 停止。** `/api/v1/ready/serving` 不再包含 `neo4j`，讓 Kubernetes 在 Neo4j 停止時仍保留後端 Pod 的服務。
- **執行 1 個移轉 V095。** `MIGRATION_REQUIRED_VERSION` 設為 `095`、`MIGRATION_REQUIRED_CHECKSUM` 設為 `651259154`（安裝包內的 Compose 範本與 Helm values 已帶入）。V095 為 `active_version_manifests` 新增一個索引，建立期間不會停止寫入，也不會改變資料。如果移轉中途停止，再執行一次即可，會取代未完成的索引。如果移轉回報有失敗的 095 移轉，請先在應用程式的資料庫刪除該筆紀錄，再執行一次移轉：`DELETE FROM public.flyway_schema_history WHERE version = '095' AND NOT success`。
- **升級前請備份 PostgreSQL，並建立 OpenSearch snapshot。** 先停止 Frontend、Backend、Worker 與 Beat，讓兩者停在同一個時間點。snapshot 的做法與 [0.6.5 說明](#升級到-065從-064)相同：0.6.6 內建的 OpenSearch 同樣需要該處說明的 override；snapshot 請命名為 `pre-0.6.7`。
- **由安裝工具建立的 Helm 部署**要分兩次升級，V095 才會執行；見[通用步驟](#通用步驟)第 4 步。
- **Compose 的入口服務（edge）。** `up -d` 會重建 `edge`，並等 Backend 與 Frontend 正常後才啟動，所以網站中斷的時間約等於這兩個服務的啟動時間（約半分鐘）。自訂的 `EDGE_IMAGE` 必須以官方 nginx 1.27.3 以上版本為基底。如果改過 `BACKEND_EDGE_UPSTREAM` 或 `FRONTEND_EDGE_UPSTREAM`，請使用 Compose 服務名稱或完整的 DNS 名稱，見[部署指南](deploy/README.md)。如果使用自己修改過的 `nginx.conf.template` 或 `17-public-origin-config.sh`，請以 0.6.7 的檔案重新修改。
- **使用 CloudNativePG 連線池的 Helm 部署。** 0.6.5 與 0.6.6 的安裝包缺少建立連線池的範本，所以設定 `postgresql.pooler.enabled=true` 時，應用程式沒有連線池可以連線。0.6.7 的安裝包已補上。如果曾關閉這個設定或自行建立連線池，升級前請檢查 values。
- **設定。** 沒有新增或移除的設定，也不會重建搜尋索引。部署時會在 Neo4j 新增四個索引。
- **升級後的行為。**
  - 報表的無答案率可能改變，過去的期間也一樣：現在會計算英文沒有答案的提問，總覽不再計入標為需修正的回答。
  - 有引用率可能變低，過去的期間也一樣：只計算回答裡真的附有引用的提問。報表的日期範圍改用瀏覽器的時區，所以同一天的數字可能和之前不同。
  - 文件無法回答問題時，中文提問的回覆現在通常以「無法確認」開頭，其他語言通常以「This cannot be confirmed」開頭，整合 API 的回覆也一樣（`nomosmart:answer_status` 不變）。無答案率、「待補知識的問題」與批次驗證都依這個開頭判斷；回覆由模型撰寫，少數可能用其他說法，這些不會計入。升級前儲存的回覆不會改寫，所以當時用其他說法回覆的問題，要再問一次才會列入。
  - 升級前跑過的批次會出現在批次驗證紀錄。重跑會呼叫模型，可能產生費用。原本指定多份文件的批次，重跑時會詢問整個專案。
  - 既有資料、登入工作階段與 API 金鑰都可繼續使用。
- **版本回復。** 資料庫已執行 V095 時，0.6.6 不會啟動。要回到 0.6.6，必須還原升級前的 PostgreSQL 備份，並搭配 0.6.6 的映像與設定；Compose 也要換回 0.6.6 的 edge 檔案。請在應用程式停止時刪除應用程式的資料庫，再把備份還原到新建的資料庫；不要直接還原到既有資料庫上。升級後如果曾發布、切換版本、停用或刪除文件，也要還原 OpenSearch snapshot，搜尋才會和還原後的資料庫一致。請使用 0.6.6 的設定與 snapshot `pre-0.6.7`：其中的索引都還在（可用 `GET _snapshot/pre-upgrade/pre-0.6.7` 列出），請逐一刪除，再照 0.6.5 說明的方式還原。圖譜資料庫不需要還原。升級後才發布的文件，回復後要重新發布（見[通用步驟](#通用步驟)的版本回復）。
- 以 `--purpose signed-release` 驗證安裝包，把映像標籤改為 0.6.7，重新啟動 Frontend、Backend、Worker 與 Beat。

### 升級到 0.6.6（從 0.6.5）

- **整合 API：請先修改呼叫它的應用程式。** `POST /api/public/v1/responses` 一律搜尋整個專案。請從請求中移除 `nomosmart:scope`；帶有非 null 的值會回 `400 unsupported_parameter`。`nomosmart:selected_document_ids` 與 `nomosmart:selected_document_version_ids` 已移除，請改讀 `nomosmart:referenced_documents`。0.6.5 本來就接受不帶 `nomosmart:scope` 的請求，所以可以在升級前先停止傳送。需要區隔內容時，請放在不同的專案，並讓每把 API Key 只能使用自己的專案。
- **執行 1 個移轉 V094。** `MIGRATION_REQUIRED_VERSION` 設為 `094`、`MIGRATION_REQUIRED_CHECKSUM` 設為 `62678933`（安裝包內的 Compose 範本與 Helm values 已帶入）。
  - V094 把既有整合 API 提問紀錄（`public_api_request_logs`）的 `selected_document_ids` 與 `selected_document_version_ids` 清空。法律保留的紀錄保留原清單。問題、答案、引用與其他欄位都不變，在 NomoSmart 內提出的問題也不受影響。直接從資料庫讀取這兩欄的報表，升級後會讀到空清單。
  - 清單無法重建，只有升級前的 PostgreSQL 備份還保有內容。
  - 移轉結束前，對 `public_api_request_logs` 的寫入會等待。所需時間與 WAL 隨清單大小增加。可以事先查詢大小：`SELECT count(*), sum(jsonb_array_length(selected_document_ids)) FROM public_api_request_logs WHERE jsonb_typeof(selected_document_ids) = 'array'`。Helm 上的資料庫很大時，請調高 `migration.activeDeadlineSeconds`（預設 900）。
  - 稽核紀錄 `migration.chg625.public_api_document_lists` 會記下清空與保留的筆數。
- **升級前請備份 PostgreSQL，並建立 OpenSearch snapshot。** 先停止 Frontend、Backend、Worker 與 Beat，讓兩者停在同一個時間點。snapshot 的做法與 [0.6.5 說明](#升級到-065從-064)相同：0.6.5 內建的 OpenSearch 同樣需要該處說明的 override；snapshot 請命名為 `pre-0.6.6`。
- **由安裝工具建立的 Helm 部署**要分兩次升級，V094 才會執行；見[通用步驟](#通用步驟)第 4 步。
- **設定。** 沒有新增或移除的設定，也不會重建搜尋索引。
- **升級後的行為。**
  - 專案問答不再挑選文件。列出 2 份以上文件的對話（包含舊版預設全選文件開始的對話）可以查看與匯出，不能繼續提問。
  - 專案問答的批次驗證檔案，請把 `selected_document_ids` 欄留空或刪除。
  - 一次讀取專案全部文件或服務狀態的 API 呼叫方，最多取得 1,000 筆，再以 `X-Next-Cursor` 或 `next_cursor` 接續。
  - 既有資料、登入工作階段與 API 金鑰都可繼續使用。使用升級前的 `Idempotency-Key` 重試時，會回傳當時儲存的 0.6.5 格式回應；若請求帶有非 null 的 `nomosmart:scope`，則回 `400 unsupported_parameter`。
- **版本回復。** V094 執行後，要回到 0.6.5 必須還原升級前的 PostgreSQL 備份，並搭配 0.6.5 的映像與設定。請在應用程式停止時刪除應用程式的資料庫，再把備份還原到新建的資料庫；不要直接還原到既有資料庫上。升級後如果曾發布、切換版本、停用或刪除文件，也要還原 OpenSearch snapshot，搜尋才會和還原後的資料庫一致。請使用 0.6.5 的設定與 snapshot `pre-0.6.6`：其中的索引都還在（可用 `GET _snapshot/pre-upgrade/pre-0.6.6` 列出），請逐一刪除，再照 0.6.5 說明的方式還原。圖譜資料庫不需要還原。升級後才發布的文件，回復後要重新發布（見[通用步驟](#通用步驟)的版本回復）。
- **Compose：只重新啟動 Backend 後，若整合 API 回 `502`**，請一併重新啟動 `edge`。
- 以 `--purpose signed-release` 驗證安裝包，把映像標籤改為 0.6.6，重新啟動 Frontend、Backend、Worker 與 Beat。

### 升級到 0.6.5（從 0.6.4）

- **執行 17 個移轉，V077 到 V093。** `MIGRATION_REQUIRED_VERSION` 設為 `093`、`MIGRATION_REQUIRED_CHECKSUM` 設為 `-1164497295`（安裝包內的 Compose 範本與 Helm values 已帶入）。較大的移轉請預留空間與維護時段：
  - V078 把每個版本的版面與全文複製到新資料表 `document_version_artifacts`，為提問紀錄補上引用數，並刪除沒有使用的資料表 `revoked_auth_tokens` 與 `identity_reauth_flows`。請預留約與這些內容等量的資料庫空間與 WAL。
  - V082 刪除 V078 已搬走的 JSON 舊複本。在 `VACUUM` 回收舊資料列之前，資料庫需要約 2 倍大型版本內容的空間。
  - V080 與 V090 從所有切片，以及提問、驗證、簽核與公開 API 紀錄建立引用對照表；V081 把所有已存的向量轉成 float32 位元組，並清理切片與處理步驟紀錄；V084 與 V085 回填圖譜計數與首次發布時間。所需時間隨資料量增加。
  - V086、V087（刪除路徑上的 48 個索引）、V089 與 V091 以 `CREATE INDEX CONCURRENTLY` 建立索引：不會擋住寫入，大型資料庫的移轉時間會比較久。中途中斷時，重新執行會換掉沒有完成的索引。自行執行 Flyway 的部署照舊要加上 `-postgresql.transactional.lock=false`（見 0.6.2 說明）。
  - V093 只調整最大幾張表的 autovacuum 設定，讀寫照常。
- **升級前請先備好 PostgreSQL 備份與 OpenSearch snapshot。** 回到 0.6.4 時兩者都需要（見下方的版本回復）。請先停止 Frontend、Backend、Worker 與 Beat：Backend 在發布文件時也會寫入 OpenSearch，停止後備份與 snapshot 才會是同一時刻的內容。
  - **Compose：** 0.6.4 內建的 OpenSearch 沒有 snapshot repository。請加一個 override：在 `opensearch` 服務設定 `path.repo: /usr/share/opensearch/snapshots`，並把一個主機資料夾掛到該路徑（uid 1000 要能寫入；Docker Desktop 的主機沒有 uid 1000，回復期間請讓所有使用者都能寫入這個資料夾，例如 `chmod 777`）；只重建 OpenSearch（`docker compose ... up -d --no-deps opensearch`），註冊這個資料夾（`PUT _snapshot/pre-upgrade`，內容 `{"type": "fs", "settings": {"location": "/usr/share/opensearch/snapshots"}}`），再以 `include_global_state: false` 對 `{OPENSEARCH_INDEX_PREFIX}-*`（沒有設定 `OPENSEARCH_INDEX_PREFIX` 時為 `nomosmart-*`）建立 snapshot，例如 `PUT _snapshot/pre-upgrade/pre-0.6.5?wait_for_completion=true`，內容 `{"indices": "nomosmart-*", "include_global_state": false}`。回復期間請保留 override 與資料夾：還原時需要同一個 override。
  - **Helm：** 用 chart 的 `opensearch.snapshot` repository（在 `values.yaml` 開啟時）或你自己的 OpenSearch snapshot repository，以 `include_global_state: false` 對 `{OPENSEARCH_INDEX_PREFIX}-*` 建立 snapshot。
- **升級後會重建搜尋索引。**
  - 升級前先決定 `OPENSEARCH_INDEX_SHARDS`（每個新搜尋索引的主分片數，1～1024，預設 1）：索引建立後分片數不能再改，重建時會用這個值建立新索引。每個主分片約 10～50 GB，分片數最好是資料節點數的整數倍（見 `deploy/README.md` 的 [Search index sizing](deploy/README.md#search-index-sizing)）。
  - 移轉完成後，Worker 用 PostgreSQL 保存的向量，約每 10 分鐘處理一次，把每個 Embedding Profile 的索引重建成新格式，直到全部完成。想立刻開始並等待完成，可以在後端容器執行 `python -m app.deployment.rebuild_search_indexes`。過程不呼叫模型。在某個 Profile 的新索引完成並核對之前，搜尋照舊使用舊索引；切換後刪除該 Profile 的舊索引。
  - 重建期間，OpenSearch 需要約等於既有索引大小的可用空間。
  - Worker 也會把舊版本、停用的文件與發布失敗的殘留從正式索引移除，並把所有既有文件寫進新的文件名稱索引 `{OPENSEARCH_INDEX_PREFIX}-document-titles`。這個索引完成前，提問路由與名稱比對也會讀取還在佇列中的文件，結果與升級前相同。`python -m app.deployment.retire_unpublished_index_documents` 可對全部文件重做一次正式索引整理，可以重複執行。
  - 只有 1 個資料節點時，既有索引的副本改為 0，叢集回到綠燈。
- **Compose。**
  - 需要 Docker Engine 25 以上：健康檢查使用 `start_interval`。
  - 以 `docker compose ... up -d --remove-orphans` 啟動 0.6.5，移除 0.6.4 留下的 `opensearch-plugin-init` 容器。
  - 要調整的設定請一律寫在 `deploy/docker/nomosmart.env`。Compose 檔不再列出預設值與應用程式相同的設定，所以這類設定若只在 shell 匯出，不會再傳給 Backend、Worker 與 Beat。
  - 新的選填設定，預設值可讓小型部署照常運作：`COMPOSE_LOG_MAX_SIZE`（`10m`）、`COMPOSE_LOG_MAX_FILES`（5）、`BACKEND_WORKERS`（2）、`OPENSEARCH_INDEX_REPLICAS`（`auto`）、`OPENSEARCH_INDEX_SHARDS`（1）、`NOMOSMART_DOCUMENT_MAX_TEXT_TOKENS`（290000）、`NOMOSMART_API_THREADS`（40）、`NOMOSMART_REPORT_QUERY_TIMEOUT_SECONDS`（30）與 `NOMOSMART_DB_POOLER_MODE`（`none`；Compose 直接連線 PostgreSQL）。
  - 選用的 PostgreSQL 調校：`POSTGRES_SHARED_BUFFERS`、`POSTGRES_MAX_CONNECTIONS`、`POSTGRES_EFFECTIVE_CACHE_SIZE`、`POSTGRES_WORK_MEM`、`POSTGRES_MAINTENANCE_WORK_MEM`、`POSTGRES_MAX_WAL_SIZE`、`POSTGRES_RANDOM_PAGE_COST`、`POSTGRES_AUTOVACUUM_MAX_WORKERS`、`POSTGRES_AUTOVACUUM_VACUUM_COST_LIMIT` 與 `POSTGRES_MAX_PARALLEL_WORKERS_PER_GATHER`。未設定時維持 PostgreSQL 本身的預設；範本附有 64 GB 主機的參考值。修改後請重新啟動 `postgresql` 服務。連線總數＝Backend 程序數 ×（`NOMOSMART_DB_POOL_SIZE`＋`NOMOSMART_DB_MAX_OVERFLOW`）＋Worker 與 Beat，請保持在 `max_connections` 以下。
  - 上傳上限：範本把 `NOMOSMART_DOCUMENT_MAX_UPLOAD_SIZE_MB` 與 `MAX_UPLOAD_SIZE_MB` 設為 45（原生 PDF OCR 的輸入上限）。從舊範本複製的 `nomosmart.env` 仍是 100；請把兩者改為 45。若管理員已把設定頁的上傳上限調到 45 以上，則部署層保留對應的值。
  - 記憶體上限：範本與 Compose 檔改為 `FRONTEND_MEM_LIMIT=320m`、`BACKEND_MEM_LIMIT=1792m`、`WORKER_MEM_LIMIT=2240m`、`BEAT_MEM_LIMIT=320m`。既有 `nomosmart.env` 中已設定的值維持不變。`BACKEND_MEM_LIMIT` 涵蓋所有 `BACKEND_WORKERS` 程序，增加程序數時請一併調高。
  - 升級後不再使用、可以刪除：`deploy/docker/generated/current/` 中的金鑰檔 `celery_result_backend` 與 `celery_broker_url`，設定 `CELERY_RESULT_BACKEND`、`OPENSEARCH_REPOSITORY_S3_URL` 與 `OPENSEARCH_REPOSITORY_S3_SHA256`，volume `<project>_opensearch_plugins`，以及 Redis 第 1 號資料庫。留著也沒有影響。如果你使用自己修改過的 `docker-compose.yml`，請以 0.6.5 的檔案重新修改。
- **Helm。**
  - **由安裝工具建立的 Helm 部署**要分兩次升級，移轉才會執行；見[通用步驟](#通用步驟)第 4 步。
  - **`values-prod.yaml`** 現在預設開啟 `postgresql.pooler`，並以 256 GB 記憶體、32 核的參考節點設定 PostgreSQL（requests 16 CPU 與 192Gi、limits 32 CPU 與 240Gi，以及對應的 `postgresql.parameters`）。節點較小時，請在升級前依檔內註解的比例調低參數與資源。
  - **PostgreSQL 連線池**（`postgresql.pooler.enabled=true`，需要 `postgresql.operator.enabled`）。開啟前請確認：`postgresql.tls.secretName` 的憑證也要包含 `<fullname>-postgresql-pooler-rw`；`postgresql.tls.replicationSecretName` 指定的 Secret 要含 `ca.key`，CloudNativePG 用它簽發 PgBouncer 的用戶端憑證，這把金鑰必須是 SEC1 格式的 ECDSA 金鑰（`BEGIN EC PRIVATE KEY`）；使用 `secrets.existingSecret` 時，要在該 Secret 加入 `NOMOSMART_DATABASE_DIRECT_URL`（直接連到 PostgreSQL 的網址），並把 `DATABASE_URL` 改指向 `<fullname>-postgresql-pooler-rw`。想維持直接連線，請設定 `postgresql.pooler.enabled=false`。移轉一律直接連線。chart 的網路政策以 CloudNativePG 設定的 `cnpg.io/poolerName` 標籤辨識 PgBouncer Pod；您自己的網路政策也請使用這個標籤。
  - CloudNativePG 模式下，chart 為 PostgreSQL 建立的 PodDisruptionBudget 改名為 `<fullname>-postgresql-availability`，只計算 PostgreSQL 執行個體、不計算 PgBouncer；升級時 Helm 會移除舊的。以 Helm 4 執行 `--wait` 現在可以完成。
  - `migration.backoffLimit` 預設改為 6（原本是 1）。CloudNativePG 第一次安裝時，移轉 Job 可能在 CloudNativePG 建好資料庫角色之前就開始，重試會等到角色建好。您自己設定的值會保留。
  - `postgresql.parameters` 可設定內建 PostgreSQL 的參數，單機與 CloudNativePG 都適用。chart 自己管理的 `ssl*`、`password_encryption`、`wal_level`、`synchronous_commit`、`listen_addresses` 與 `port` 不能在這裡設定。修改大部分參數會重新啟動 PostgreSQL。
  - 記憶體上限預設改為 Frontend 320Mi、Backend 768Mi、Worker 2240Mi；沒有設定 `beat.resources` 的 Beat 照舊沿用 Worker 的值。請檢查你覆寫過的這些值。
  - `ingress.profile` 預設為 `ingress-nginx`，產生的註解與 0.6.4 相同。在 operational 以外的階段使用 `ingress.profile: generic` 或 `gatewayApi.enabled=true` 時，請在自己的 controller 或 Gateway 上設定導入階段白名單，並設定 `bootstrap.onboardingAllowlistEnforcedBy: controller`，否則 chart 不會 render。HTTPS 轉址、上傳大小與 Public API 逾時也要在 controller 或 Gateway 上設定（見 `deploy/README.md`）。
  - Helm 金鑰鍵 `CELERY_RESULT_BACKEND` 不再使用，`CELERY_BROKER_URL` 改為選填；仍保有這些鍵的既有 Secret 照常可用。OpenSearch 的 S3 repository 外掛只在 `opensearch.snapshot.enabled=true` 時安裝。
- **升級後的行為。**
  - 更換 Embedding 模型時會先在背景估算；API 用戶端送出同意時要帶這次估算的 `estimate_id`。升級開始時仍在進行的向量重建會以 `embedding_rebuild_upgrade_restart` 結束，專案退回原本的模型；需要時請重新更換。
  - 升級前已規劃的軟刪除殘留清理，執行時會回 `soft_residue_reference_changed`，請重新規劃。
  - 系統範圍的報表沒帶日期時統計最近 30 天，系統範圍的日期區間最長 366 天。
  - 專案圖譜改為逐層開啟：原本從 `GET /api/v1/projects/{id}/graph` 讀取 DocumentVersion、Chunk 或 Tag 節點的用戶端，請改從文件的 `graph/neighbors` 讀取。
  - 不分頁的 `GET /api/v1/projects/{project_id}/serving-status` 回傳的圖譜節點數與邊數為 `null`；需要這些數字時請改用分頁。
  - 提問需要 Redis 保存對話鎖；Redis 無法使用時，提問回 `503 conversation_lock_unavailable`。
  - `NOMOSMART_DOCUMENT_MAX_TEXT_TOKENS` 在處理文件與儲存全文時套用：超過上限的文件在第 1 站結束時停止。已處理完成的文件維持原樣。
  - 既有資料、登入工作階段與 API 金鑰都可繼續使用。
- **版本回復。** 移轉執行後，要回到 0.6.4 必須還原升級前的 PostgreSQL 備份與 OpenSearch snapshot，並搭配 0.6.4 的映像與設定。搜尋索引重建在切換後會刪除舊索引，所以只還原資料庫備份並不足夠。升級後才發布的文件，回復後要重新發布（見[通用步驟](#通用步驟)的版本回復）。
  圖譜資料庫在 0.6.5 沒有改變資料格式，不需要還原。
  - **Compose：** 以 0.6.4 的設定加上 snapshot override 只啟動 OpenSearch，再以 `POST _snapshot/pre-upgrade/pre-0.6.5/_restore?wait_for_completion=true`、內容 `{"indices": "nomosmart-*", "include_global_state": false}` 還原（前綴與 snapshot 名稱請換成您使用的）；這個呼叫會等還原完成才回應，之後再啟動 0.6.4。只有同名索引還存在時才需要先刪除；索引重建切換後，舊索引已經刪除。0.6.5 建立的索引（名稱結尾為 `-l3`，以及 `{OPENSEARCH_INDEX_PREFIX}-document-titles`）會留著；0.6.4 不會讀取，回復期間結束後可以刪除。
- 以 `--purpose signed-release` 驗證安裝包，把映像標籤改為 0.6.5，重新啟動 Frontend、Backend、Worker 與 Beat。

### 升級到 0.6.4（從 0.6.3）

- 執行一個移轉 V076：在 `auth_sessions` 新增可為空的欄位 `revoke_reason`，記錄 Session 結束的原因。`MIGRATION_REQUIRED_VERSION` 設為 `076`、
  `MIGRATION_REQUIRED_CHECKSUM` 設為 `1639485671`（安裝包內的 Compose 範本與 Helm values 已帶入）。這個欄位沒有預設值，資料表不會重寫；升級前已結束的 Session 原因為空。
- **由安裝工具建立的 Helm 部署**要分兩次升級，V076 才會執行；見[通用步驟](#通用步驟)第 4 步。
- **版本回復。** V076 執行後，要回到 0.6.3 必須還原升級前的資料庫副本，並搭配 0.6.3 的映像與設定。請在升級前先備好這份副本。
  升級後才發布的文件，回復後要重新發布（見[通用步驟](#通用步驟)的版本回復）。
- **已停用的帳號。** 帳號仍停用期間，因帳號停用而結束的 Session 會回 `403 user_disabled`（原為 `401 session_expired`），
  `GET /api/v1/auth/session` 也會多一個欄位 `reason`（`"account_unavailable"` 或 `null`）。把所有 `401` 當成「重新登入」處理的用戶端，請一併處理這個 `403`。
- **沒有作用的前端設定。** 不再讀取 `FRONTEND_OIDC_ISSUER_URL`、`FRONTEND_OIDC_INTERNAL_ISSUER_URL`、`FRONTEND_OIDC_CLIENT_ID`、
  `FRONTEND_OIDC_AUDIENCE` 與 `NEXT_PUBLIC_OIDC_*`。可以從 `nomosmart.env` 與 Helm values 的 `frontend.env` 刪除；保留也不會有影響。OIDC 登入照舊在身分設定中設定。
- **Helm Worker 心跳。** Worker 的存活檔改寫在 `worker.heartbeatDirectory` 下的子目錄 `heartbeat`（預設 `/run/nomosmart-worker/heartbeat`）。
  設定值與探針指令不變，不需要任何操作。Compose 不變。

### 升級到 0.6.3（從 0.6.2）

- 沒有資料庫移轉；移轉目標維持 075（checksum `-676671939`）。Helm 部署升級一次即可（見[通用步驟](#通用步驟)第 4 步）。
- **Worker 與 Beat 等待移轉目標（Helm）。** Worker、Beat 與獨立 Beat Pod 的 `deployment-evidence` init 容器，現在也會以唯讀方式確認資料庫已到達該版本的移轉目標，與 Backend 相同。
  日後升級若只換映像、漏了需要的移轉，新的 Pod 會等待最多 `bootstrap.waitSeconds`，然後以 `database_migration_target_missing` 結束；舊的 Worker 繼續執行，資料不受影響。預設的獨立 Beat（`beat.haEnabled=false`）是先停再換，所以在移轉完成前會停止（見[通用步驟](#通用步驟)第 4 步）。
- **Worker 心跳目錄。** Worker 的存活檔改為 `/run/nomosmart-worker` 下的 `nomosmart-worker-heartbeat`，由 `NOMOSMART_WORKER_HEARTBEAT_DIR` 設定。探針指令不變。
  - **Compose：** 0.6.3 的 `docker-compose.yml` 為 Worker 在該處掛 1 MiB 的 tmpfs。如果你使用自己修改過的 Compose 檔，請一併加入 Worker 新的 `tmpfs` 項目與 `NOMOSMART_WORKER_HEARTBEAT_DIR`。
    要改用其他絕對路徑時，請在 shell 或 Compose 的 `.env` 設定 `NOMOSMART_WORKER_HEARTBEAT_DIR`，不要寫在 `nomosmart.env`，這樣掛載點和設定會一起改。
  - **Helm：** chart 在新的設定值 `worker.heartbeatDirectory`（預設 `/run/nomosmart-worker`）掛記憶體型 `emptyDir`。必須是絕對路徑，且不能是 `/`、`/tmp` 或 `/run`。
  - 映像會建立預設目錄，所以仍使用 0.6.2 Compose 檔或 chart 的部署換上 0.6.3 映像後仍可正常運作（根檔案系統設為唯讀者除外）。
- **回退到 0.6.2。** 沒有新移轉，回退就是改回 0.6.2 的映像、Compose 檔或 chart，並使用 0.6.2 的設定值；資料庫維持原樣。

### 升級到 0.6.2（從 0.6.1）

- 執行一個移轉 V075：新增查詢索引並移除一個重複的索引。`MIGRATION_REQUIRED_VERSION` 設為 `075`、
  `MIGRATION_REQUIRED_CHECKSUM` 設為 `-676671939`（安裝包內的 Compose 範本與 Helm values 已帶入）。V075 以
  `CREATE INDEX CONCURRENTLY` 建立每個索引：執行期間照常可以寫入，大型資料庫的移轉時間會比較久。中途中斷時，重新執行會換掉沒有完成的索引。
- **自行執行 Flyway 的部署**必須加上 `-postgresql.transactional.lock=false`，否則移轉會一直等待。Compose 的 migration 服務與
  Helm 的 migration Job 已經帶入。
- **由安裝工具建立的 Helm 部署**要分兩次升級，V075 才會執行；見[通用步驟](#通用步驟)第 4 步。
- **版本回復。** V075 執行後，要回到 0.6.1 必須還原升級前的資料庫副本，並搭配 0.6.1 的映像與設定。請在升級前先備好這份副本。
  升級後才發布的文件，回復後要重新發布（見[通用步驟](#通用步驟)的版本回復）。
- **緊急帳號名稱。** Compose、應用程式預設與安裝包統一使用緊急帳號名稱 `nomosmart-emergency`（Compose 先前為
  `emergency-admin`）。原本依賴舊預設、想沿用舊名稱的 Compose 部署，請在 `deploy/docker/nomosmart.env` 設定
  `AUTH_EMERGENCY_USERNAME=emergency-admin`。安裝交接訊息不再顯示緊急帳號的臨時密碼；緊急帳號仍只能透過部署 CLI 啟用。
- **沒有作用的設定。** `AUTH_INGRESS_ATTEMPTS_PER_MINUTE`、`OIDC_JWKS_URL`、`OIDC_AUDIENCE` 已不再讀取，可以從
  `nomosmart.env` 與 Helm values 覆寫檔刪除；留著也沒有影響。登入次數限制改依帳號名稱計算，上限為 `AUTH_LOGIN_ATTEMPTS_PER_MINUTE`。
- **沒有作用的 Helm values。** `*.persistence.retain`、`postgresql.external.port`、`frontend.env.NEXT_PUBLIC_APP_ORIGIN`、
  `frontend.env.FRONTEND_APP_ORIGIN`、`postgresql.operator.deploymentName`、`postgresql.cluster.minSyncReplicas`、
  `postgresql.cluster.maxSyncReplicas`、`bootstrap.breakGlassPasswordKey`、`opensearch.cluster.shardReplicas`、OpenSearch 與 Neo4j 的
  `auth.serviceUsername` 與 `auth.servicePasswordSecretKey`，以及 `ingress.adminAnnotations` 已從 chart 移除。仍設定這些值的
  values 檔照常可用，可以刪除。前端網址一律由 `global.publicOrigin` 決定。
- **不能被其他網站嵌入。** NomoSmart 頁面不能再被其他網站以 frame（`iframe`）嵌入，請改用連結開啟 NomoSmart。
- **Helm 內建 PostgreSQL。** 不使用 CloudNativePG operator 時，應用程式與 migration Job 現在會驗證資料庫伺服器憑證
  （`sslmode=verify-full`）。自備於 `postgresql.tls.secretName` 的憑證必須包含 Service 主機名稱 `<fullname>-postgresql`，升級前請先確認。
- **映像。** 後端映像不再包含 `curl`，前端映像不再包含 `openssl` 指令。在容器內呼叫它們的自訂探針或腳本需要修改，例如在後端容器改用 `python3`。
- **探針。** Helm 後端的就緒探針改用 `GET /api/v1/ready/serving`，不含 Worker 心跳，Worker 卡住時 API 照常服務。
  `GET /api/v1/ready` 不變，仍包含 Worker。Compose 與 Helm 的 Worker 探針改讀心跳檔（`python3 -m app.worker_heartbeat --max-age 60`）；
  Helm 的 Worker 為此在 `/tmp` 掛載 `emptyDir`。
- **Helm。** 開啟 HPA 時，後端與前端 Deployment 不再設定 `replicas`。`persistence.enabled=false` 時，OpenSearch 與 Neo4j 使用
  `emptyDir`、不建立 PVC。直接以 Helm 安裝時，部署紀錄名稱由 `<release>-<revision>` 改為 `<release>-<appVersion>`；透過安裝工具的部署不變。
  `neo4j.heap.initialSize` 與 `neo4j.heap.maxSize` 預設 512m，請維持在 Neo4j 的記憶體上限之內。
- **知識圖譜約束。** `bootstrap ensure` 會為知識圖譜節點建立唯一約束與索引。某類節點已有重複 id 時，改建一般索引，並在 stderr 的
  `graph_schema` 輸出列出最多 20 個重複 id。處理完這些節點後，下一次 `bootstrap ensure` 會建立唯一約束。這一步失敗不會擋住部署。
- **人員搜尋。** 「系統管理」的人員搜尋需要「人員」檢視權限，或同時有「身分」或「專案設定」區塊的檢視與編輯權限。有「人員」檢視權限的角色照舊可以搜尋；
  有「身分」或「專案設定」檢視與編輯權限的角色，現在也能在綁定身分或新增專案成員時搜尋。
- **API。** 新增 `GET /api/v1/ready/serving`。驗證執行列表每筆的 `items` 為空，題目改由 `/items` 讀取。透過專案路由讀取別人的驗證執行，
  除非呼叫者是專案負責人，否則回 404（原本為 403）。內部引用新增 `document_title`，通知新增 `document_title` 與 `version_label`；
  `GET /api/v1/users` 與 `GET /api/v1/approvals/my-submissions` 新增選填參數 `directory_source_id` 與 `latest_only`。對外 API 回應不變。
- 升級前寫入的 `Idempotency-Key` 重播紀錄會照常重播，直到到期（預設 24 小時）。既有資料、登入工作階段與 API 金鑰都可繼續使用。
- 以 `--purpose signed-release` 驗證安裝包，把映像標籤改為 0.6.2，重新啟動 Frontend、Backend、Worker 與 Beat。

### 升級到 0.6.1（從 0.6.0）

- 沒有資料庫移轉；移轉目標維持 074（checksum `211231438`）。
- **新的選用設定。** `NOMOSMART_TAGGING_MAX_CONCURRENCY`（預設 1）與
  `NOMOSMART_PROVIDER_RETRY_MAX_ATTEMPTS`／`NOMOSMART_PROVIDER_RETRY_MAX_WAIT_SECONDS`（預設 0／30）在調整前維持 0.6.0 的行為。
  調高前請先看 `deploy/README.md`：同時呼叫數要在模型供應商的速率限制內，503 或 529 後重送可能再次計費。
- **沒有作用的設定。** `APP_HOST`、`APP_PORT`、`S3_PATH_STYLE_ACCESS`、`OIDC_DISCOVERY_URL`、`OIDC_CLIENT_ID`、
  `OIDC_FRONTEND_CLIENT_ID`、`AUTH_MODE`、`AUTH_DISPLAY_NAME`、`AUTH_ACTIVITY_INTERVAL_SECONDS`、
  `BREAK_GLASS_USERNAME`、`BREAK_GLASS_SYSTEM_ADMIN_GROUP`、`IDENTITY_SYNC_ENABLED`、`IDENTITY_SYNC_SCHEDULE`、
  `DEFAULT_TIMEZONE`、`STAGING_INDEX_TTL_DAYS` 已不再讀取，可以從 `nomosmart.env` 與 Helm values 覆寫檔刪除；
  留著也沒有影響。目錄同步時間照舊在「系統管理 → 身分」設定。
- **`S3_USE_SSL` 已不再讀取。** S3 連線是否使用 TLS 依 `S3_ENDPOINT_URL` 的開頭決定；production 照舊要求端點以
  `https://` 開頭、`S3_VERIFY_TLS=true`。可以從 `nomosmart.env` 與 Helm values 覆寫檔刪除 `S3_USE_SSL`；留著也沒有影響。
- **緊急帳號狀態。** 只有在 `BREAK_GLASS_ALERTING_EVIDENCE` 填了告警路徑時，告警證據才顯示為已設定。這個值為空或仍是
  `CHANGE_ME` 範例值的環境（例如測試環境）現在會顯示需要處理；填入告警路徑即可。production 環境本來就必須設定。
- **全文編輯改依角色範本。** 自訂範本沒有「編輯切片與標籤」的成員，不能再編輯文件全文。需要保留這項能力的成員，
  請在其範本加上這項操作。專案擁有者可以編輯全文（成員角色是「檢視者」也可以）；內建「編輯者」範本不變。
- **目錄篩選條件。** 下次儲存身分驗證設定時，使用者與群組篩選條件必須是以括號包住的 LDAP 篩選
  （例如 `(objectClass=inetOrgPerson)`）。使用中的設定照常登入與同步。
- **Helm。** `imagePullSecrets`、`nodeSelector`、`tolerations` 現在會套用到所有 Pod，包含內建資料服務與 Job；
  `podAnnotations`、`affinity` 套用到應用程式 Deployment 與 Job。若這些值原本只想用在部分工作負載，升級前請先檢查。
- **API。** 文件與版本回應不再包含 `storage_bucket`、`storage_key`。新增驗證執行的進度檢視與題目讀取端點；
  既有讀取方式不變。
- **位於 `100.64.0.0/10` 的 HTTP 資料來源。** 這個範圍（部分 VPN 與電信 NAT 會使用）的 HTTP 資料來源，現在和其他私有位址一樣會被拒絕。
  若來源必須留在這個範圍，請在升級前把範圍加到 `HTTP_SOURCE_ALLOWED_CIDRS`，或把主機加到 `HTTP_SOURCE_ALLOWED_HOSTS`。

### 升級到 0.6.0（從 0.5.2）

- 依序執行四個移轉。V071 新增貼標模型類型、專案貼標模型與專案提示詞；V072 新增向量重建紀錄；V073
  把「系統管理」權限拆成區塊；V074 新增專案角色範本。`MIGRATION_REQUIRED_VERSION` 設為 `074`、
  `MIGRATION_REQUIRED_CHECKSUM` 設為 `211231438`（安裝包內的 Compose 範本與 Helm values 已帶入）。
- **重新授予系統管理權限。**升級後只有 system-admin 角色擁有系統管理權限。其他角色保留其他權限
  （知識專案、統計報表、專案封存、模型與成本明細、簽核管理），但失去系統管理。請由 system-admin
  成員到「系統管理 → 成員與角色 → 權限矩陣」為各角色授予需要的區塊（人員、身分、AI、文件、問答、
  專案設定、簽核、API Key、一般、狀態、專案角色），必要時加上「全專案報表範圍」。稽核紀錄
  `migration.chg513.system_management_area_permissions` 列出失去權限的角色與原本的權限。
- 只有 system-admin 成員能修改權限矩陣。管理人員的管理員不能變更權限比自己大的角色或使用者。
- 專案成員能做的事不變：編輯者與檢視者自動對應內建的「編輯者」「檢視者」範本。之後 Owner 可以改用
  自訂範本。
- **貼標需要貼標模型。**自動貼標不再使用問答模型。請先註冊貼標模型並設為系統預設（或在專案指定），
  再重新處理文件；否則貼標會停止並顯示 `tagging_model_required`。建立專案現在必須選貼標模型。
- 更換專案的 Embedding 模型會在使用者同意後重建向量，重建期間專案鎖定。大型專案請安排在非工作時間。
- 除了上述權限檢查之外，API 只新增欄位與端點。既有 API 金鑰、登入工作階段與資料都可繼續使用。
- 以 `--purpose signed-release` 驗證安裝包，把映像標籤改為 0.6.0，重新啟動 Frontend、Backend、
  Worker 與 Beat。

### 升級到 0.5.2（從 0.5.1）

- 沒有資料庫移轉。移轉目標維持 070，`MIGRATION_REQUIRED_VERSION` 與
  `MIGRATION_REQUIRED_CHECKSUM` 不用改。
- 驗包請用 `--purpose signed-release`，與 0.5.1 相同。
- 把映像標籤改為 0.5.2，重新啟動 Frontend、Backend、Worker 與 Beat；既有資料、登入工作階段與
  API 金鑰都可繼續使用。
- 升級後，文件發布會等到已發布內容可以搜尋後才回報完成。

### 升級到 0.5.1（從 0.5.0）

- 沒有資料庫移轉。移轉目標維持 070，`MIGRATION_REQUIRED_VERSION` 與
  `MIGRATION_REQUIRED_CHECKSUM` 不用改。
- 驗包請用 `--purpose signed-release`。安裝包不再含 `evidence/` 資料夾；
  `release-manifest.json` 列出執行用的檔案、映像與簽署者。
- 使用協定安裝程式時，在發佈設定填 `purpose = "signed-release"`。
- 把映像標籤改為 0.5.1，重新啟動 Frontend、Backend、Worker 與 Beat；既有資料、登入
  工作階段與 API 金鑰都可繼續使用。

### 升級到 0.5.0（從 0.4.2）

- V070 只新增 `users.last_login_at`（可為空），並依稽核紀錄回填每位使用者最近一次成功
  登入的時間。沒有新增資料表；從未登入的使用者維持空值。
- 介面全面改版。畫面、名稱與導覽都有變動，請更新使用手冊、截圖，以及依賴頁面結構的
  瀏覽器自動化。API 只新增欄位與端點，既有整合不受影響。
- 待簽核項目在送出後 48 小時到期，與既有「超過 48 小時」提醒相同；沒有新增設定。

### 升級到 0.4.2（從 0.4.1）

- V069 只新增 5 個問答設定（Top K 5、Top P 1.0、最低分數 0、重排關閉、未選模型）、專案
  重排開關（關閉）、兩個檢索追蹤欄位，並允許「重排模型」類型。不新增資料表。既有專案的
  重排開關都是關閉。
- 子問題改取 K 段（預設 5），之前固定 2 段，回答模型收到的內容可能變多。
- `/responses` 沒帶 `nomosmart:top_k` 時，改用系統設定 `retrieval_top_k`（預設 5，與之前相同）。
- 重排服務不包含在安裝程式內；要開啟重排時請另外部署。

### 升級到 0.4.1（從 0.4.0）

- 主管代理人已移除。`PUT /api/v1/users/{id}` 帶 `manager_delegate_*` 欄位會回 `422`，請從
  外部系統移除這些欄位。已經派給代理人的案件仍由該代理人處理。
- 送審人自己是專案唯一的 Project Owner 時，Owner 關沒有人能審核：新的送審會被拒絕
  （`no_other_project_owner`），請先加上第二位 Project Owner。已經走到 Owner 關的這類案件，
  可以在「審核案件管理」用「無人可處理」篩選後退回。
- V068 只新增審核路徑欄位、Owner 備援設定（預設關閉）與內建 `system-admin` 角色的審核案件
  管理權限。不新增資料表，既有案件保留原審核人。

### 升級到 0.4.0（從 0.3.0）

- **文件名稱全站不重複。** V064 要求現存文件名稱在所有專案中不重複（比對前去除前後空白、
  做 NFKC 正規化並轉小寫；已刪除的文件與專案引用文件不算）。有同名文件時 V064 會失敗並整筆
  回復，資料庫停在 063（Flyway 訊息為 `could not create unique index "uq_documents_title_key_live"`，
  SQL State 23505）。0.3.0 沒有改名畫面：請在 0.3.0 刪除多餘的同名文件，或請資料庫管理員
  改名後再升級。該版的升級說明附有升級前檢查用的 SQL。
- **既有文件**仍可問答，但沒有站別與引用資料。升級後在 Backend 容器執行一次
  `python -m app.deployment.backfill_relations` 補上取代關係（可以重複執行）。一般引用要
  重新萃取（建立新版本）後才會出現。升級前已退回的版本不能直接修改，請建立修訂。
- **審核。** 送出的案件不能取消，只能由審核人退回。審核中的文件不能刪除。
- 問答選項（引用路由、引用擴展、子問題）是系統設定，不是環境變數。

### 升級到 0.3.0（從 0.2.5）— 破壞性變更

- **資料服務。** FTP、FTPS、SFTP 資料服務已移除。升級前請改用 S3 或 HTTP API。既有的仍可
  看到，但會以 `unsupported_protocol` 失敗。
- **API。** 舊問答端點改回 404，請改用 Open Responses 端點：

  | 0.3.0 之前 | 0.3.0 起 |
  | --- | --- |
  | `POST /api/public/v1/projects/{id}/chat` | `POST /api/public/v1/responses`（`model: "nomosmart:project/{id}"`） |
  | `POST /api/public/v1/projects/{id}/chat/stream` | 同上，加 `"stream": true` |
  | `POST /api/public/v1/chat/responses/{id}/feedback` | `POST /api/public/v1/responses/resp_{id}/feedback` |
  | `POST /api/v1/projects/{id}/chat/query`（對話測試） | `POST /api/v1/responses` |

  `Idempotency-Key` 改為選填；回應與錯誤使用 Open Responses 格式。
- **Helm：** 刪除 values 中的 `ftpsCa` 與 `sftpKnownHosts`（values schema 已不接受）。
  **Compose：** 刪除 `FTPS_CA_CERT_PATH`、`FTPS_CA_DIRECTORY`、`SFTP_KNOWN_HOSTS_PATH`、
  `SFTP_KNOWN_HOSTS_FILE` 與對應掛載。
- 新的選用設定（皆有預設值）：`CHAT_HISTORY_MAX_TURNS`（5）、`CHAT_HISTORY_MAX_CHARACTERS`
  （12000）、`VALIDATION_SCENARIO_MAX_TURNS`（20）。
- V062、V063 只新增欄位。

### 升級到 0.2.5（從 0.2.4）

- V061 把既有的 OpenAI Chat 與 Judge 模型改用 Responses API，在 `config.api_mode_migrated_from`
  記下原本的模式、清除已存的連線測試結果，並為每個模型寫一筆 `ai_model.api_mode_migrated` 稽核紀錄。
  它的 NOTICE 輸出會標出 base URL 不是 `api.openai.com` 的模型：若該模型指向只支援 Chat Completions
  的代理，請把供應商改為 vLLM 或 Custom。升級後請重新測試每個被遷移的模型。
- V059 只移除已退役的 Keycloak 欄位預設值。V060 為沒有建立者的文件版本寫入已記錄的建立者，並標記
  `version_created_by_source = "V060"`。
- 每個專案都需要一個具備原生 PDF 能力、啟用中的 OCR 模型。沒有的話，建立專案或修改專案的
  Chat、Embedding、OCR 模型會被拒絕（`project_model_configuration_required`）。
- V058 只新增索引；建立索引時，寫入相關資料表會等待，請在正常的升級時段執行。

### 升級到 0.2.4（從 0.2.3）

- 管理 API 客戶端必須帶設定版本條件，否則會收到 `428`，請更新這類客戶端。

### 升級到 0.2.3（從 0.2.2）

- **PDF 處理。** 本機 OCR、抽文字、轉圖、拆頁與自動備援已退役。所有新 PDF（包含已有文字的
  PDF）都需要相容的原生文件模型；請設定它的能力、價格與輸出預算，輸入計數與生成可能產生
  費用。舊的 OCR 模型、收據、用量與政策保留為歷史，舊的未完成工作不會自動變成新的付費請求。
  詳見 [PDF 辨識維運](docs/NATIVE-PDF-OCR-OPERATIONS.md)。
- **登入。** 認證契約 2：選擇外部 OIDC 或 LDAP／AD，並補齊目錄同步與管理員群組設定。使用者、
  內部 UUID、角色與歷史都會保留，不再需要 Keycloak Admin API。請移除已退役的 `keycloak.*`
  Helm values。舊的瀏覽器工作階段需要重新登入。詳見[認證指南](docs/AUTHENTICATION.zh-TW.md)。
- 使用 GHCR 私有映像時，需要具讀取權限的登錄帳號或 `imagePullSecret`。

### 升級到 0.2.2（從 0.2.1）

- 套用新版 NGINX 代理模板。自訂代理需同步 CSV 路徑的 HTTP/1.1 串流設定；使用內部 OIDC
  Token 端點時，依新版範本設定 `OIDC_TOKEN_URL`。
- 簽核 API 建議使用 `submitter_id`，`editor_id` 保留為相容別名。
- 安裝包採 schema 5，請用包內驗證器與獨立可信的簽署者指紋驗包。

### 升級到 0.2.1（從 0.2.0）

- 知識文件上傳只接受 PDF、UTF-8 TXT 與 Markdown，其他檔案請先轉換。
- FTPS 需使用主機名稱相符的有效憑證。

### 升級到 0.2.0 與 0.1.x

- 除了[通用步驟](#通用步驟)之外沒有特別的步驟。保留現有設定、秘密、TLS／CA 與持久資料卷，
  不要執行重設或解除安裝步驟。
