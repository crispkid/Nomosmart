# 更新紀錄

[English](CHANGELOG.md) | 繁體中文

這份文件列出 NomoSmart 每一版的重要變更，最新版在最上面。格式參考
[Keep a Changelog](https://keepachangelog.com/zh-TW/1.1.0/)，版本號遵循
[語意化版本](https://semver.org/lang/zh-TW/)。日期為台北時間的發佈日。

版本之間怎麼升級（含資料庫移轉目標）請見 [UPGRADING.zh-TW.md](UPGRADING.zh-TW.md)。
每一版的 GitHub Release 另外列出安裝包、映像摘要與已知限制。

## [未發佈]

### 新增

- `NOMOSMART_DEPENDENCY_TIMEOUT_SECONDS`（預設 30，可設 10–300）：每次操作等待 PostgreSQL（建立連線）、Redis、S3、OpenSearch 或 Neo4j 的秒數。
- 與周邊軟體的操作失敗時，服務的紀錄檔會寫明是哪個軟體與原因（`dependency_failed`）。

### 變更

- Neo4j 無法使用時，圖譜畫面與發布會在上述時間內回 503（0.6.7 為 15 秒），圖譜同步會結束為失敗；Neo4j 恢復後按重試即可完成。
- 圖譜無法顯示時，畫面只顯示一句簡短的說明。

## [0.6.7]

資料庫移轉目標：**095**（新增移轉 V095，只新增一個索引）。對呼叫 NomoSmart 的程式，有三個回應改變：整合 API 引用的標題、沒有答案時回覆的開頭，以及 `/api/v1/ready/serving` 檢查的項目。升級前請閱讀 [UPGRADING.zh-TW.md](UPGRADING.zh-TW.md) 的 0.6.7 說明。

### 新增

- 批次驗證紀錄：專案問答與文件問答會列出自己跑過的批次與統計。每一批都可以開啟、下載，確認後也能用同一份題目重跑，原本的結果會保留。兩批可以互相比較，分別列出變好與變差的題目。
- 報表：「待補知識的問題」列出沒有答案，或回答標為需修正的問題與被問次數。專案負責人看得到自己的專案，可看全系統報表的人看得到全部。「重新提問」會開啟該專案的問答並填好問題。
- 專案問答與文件問答：可用標題或問題搜尋以前的對話。
- 知識萃取檢視：可用編號、標題、內文或標籤搜尋這份文件的切片。
- API：報表主題 `unanswered_questions` 與 `askable_project_ids`；`GET /api/v1/projects/{project_id}/chat/conversations` 的選填參數 `q`；驗證批次的 `status_counts`、`rerun_of_run_id`（建立時選填）與每題的 `no_answer`；簽核紀錄的 `reviewer_name`；`GET /api/v1/projects/{project_id}/documents/pipelines` 可一次讀取最多 200 個處理流程的進度。

### 變更

- **整合 API：**`url_citation` 的 `title` 改為引用文件的名稱。之前是引用內容的前 24 個字，這段文字仍在 `nomosmart:citation` 的 `title`。同一份文件的多個引用標題相同。
- **就緒檢查：**`/api/v1/ready/serving` 不再包含 `neo4j`。Neo4j 停止時，登入、提問與匯入照常使用，Kubernetes 也會讓後端 Pod 繼續服務；圖譜畫面與發布在 Neo4j 恢復前，會在 15 秒內回 503，查詢服務名稱變慢時也一樣。等待 Neo4j 的圖譜同步不再耽擱同一個專案的發布與上傳。`/api/v1/ready` 維持完整檢查；兩者的每一項檢查最多 5 秒。
- 報表：無答案率同時計算繁體中文與英文沒有答案的提問，各報表定義一致；總覽不再把標為需修正的回答算成沒有答案。
- 報表與首頁：有引用率只計算回答裡真的附有引用的提問，所以可能比之前低，過去的期間也一樣。
- 報表：日期範圍以瀏覽器的時區計算，CSV 的起日與迄日會寫出時區。
- 更新文件：選好檔案後先確認檔名與新的版號，才會建立版本。
- 回答：文件無法回答問題時，中文提問的回覆通常以「無法確認」開頭，其他語言通常以「This cannot be confirmed」開頭，報表與批次驗證才認得出來。整合 API 的回覆也一樣，`nomosmart:answer_status` 不變。文件與提問的語言不同時，回答更能跟著提問的語言。
- 服務狀態：分頁讀取時顯示上次圖譜同步記錄的狀態，不再每次讀取都和 Neo4j 比對。圖譜畫面仍會比對。
- Compose：入口服務（edge）每 2 秒重新查詢 Backend 與 Frontend 的位址，容器更換後不需重新啟動就能跟上。自訂的 `EDGE_IMAGE` 必須以官方 nginx 1.27.3 以上版本為基底。
- 大型安裝：發布、圖譜同步與圖譜畫面不再隨全系統文件數變慢；匯入頁用一個請求讀取各文件的處理進度。
- 資料庫：移轉 V095 為服務狀態新增一個索引，建立期間不會停止寫入，也不會改變資料。

### 修正

- 安裝包：Helm chart 補上 CloudNativePG 連線池的範本，`postgresql.pooler.enabled=true` 會建立連線池。0.6.5 與 0.6.6 的安裝包缺少這個範本。
- 安裝工具：檢查失敗時，`detail` 顯示真正的原因，不再只有 `Traceback`。
- 升級說明：補上 Helm 部署停止與啟動應用程式的方法。
- 編輯文件內容：儲存失敗時保留已輸入的文字。
- 匯入：同一個專案正在處理文件時，上傳 PDF 照常完成。引用單一文件後會前往新文件，並持續更新進度。
- 批次驗證：從文件上傳的 CSV 會使用預期答案、關鍵字、分類與優先級。重新開啟重跑的批次時，預設和原本的批次比較。預覽依實際提問的順序列出題目，紀錄與重跑前會顯示提問範圍。執行中的批次可以停止；重新開啟已結束的批次時，可以只重試失敗的題目；停止的批次用同一份題目整批重跑。CSV 的右引號後面直接接文字，或資料列的欄位比標題多時，會說明原因並拒絕上傳。
- 文件：停用、刪除文件或切換生效版本前，會列出使用該文件的專案。
- 知識萃取：沒有切片的文件會停在原本的站，建立切片後才能繼續；內容檢查清單可以在閱讀版與 Markdown 找到點選的表格與圖片。
- 整合 API Key：新產生的金鑰預設隱藏，按下顯示才看得到；關閉視窗前會再確認一次。
- 簽核：已退回與已發布的文件顯示正確狀態；改派後，紀錄顯示實際決定的人。優先級與來源類型改用選單篩選。畫面會顯示發布時間，驗證對話的 CSV 會寫出引用的文件名稱。
- 提示詞：超過 8,000 個字元的內容會保留在欄位內並說明上限，不再被截斷。
- 問答：再次開啟「需修正」時帶入已儲存的建議；問題太長時保留文字並說明上限。
- 服務狀態：最近錯誤只列出沒有成功的操作。
- 手機版面、鍵盤操作與多處提示文字。
- 登入文件：補上目錄員工編號的格式。

### 相依套件

- 後端映像（amd64）：Ubuntu 套件改用 2026-12-30 的 snapshot（`UBUNTU_SNAPSHOT=20261230T040000Z`）。

## [0.6.6]

資料庫移轉目標：**094**（新增移轉 V094）。整合 API 有不相容的變更：升級前，請先為呼叫它的應用程式閱讀下方第一項。移轉需要的備份與版本回復，請見 [UPGRADING.zh-TW.md](UPGRADING.zh-TW.md) 的 0.6.6 說明。

### 變更

- **整合 API（不相容）：**`POST /api/public/v1/responses` 一律搜尋專案當下所有可提問的生效文件。請求帶有非 null 的 `nomosmart:scope` 時回 `400 unsupported_parameter`，不會呼叫模型。移除回應欄位 `nomosmart:selected_document_ids` 與 `nomosmart:selected_document_version_ids`；新欄位 `nomosmart:referenced_documents` 列出答案引用的文件（`document_id`、`document_version_id`、`title` 為文件名稱），每份只列一次，沒有引用時為空陣列；串流時在 `response.completed` 才有內容。需要區隔內容時，請使用不同的專案，並讓每把 API Key 只能使用自己的專案。
- 專案問答：在專案中提問時，一律搜尋當下所有可提問的生效文件，不再挑選文件。從某份文件開啟的問答只問那一份。列出 2 份以上文件的舊對話可以查看與匯出，不能繼續提問；要繼續請新增對話。
- 批次驗證：CSV 範本不再有 `selected_document_ids` 欄。在專案問答中，這一欄有值的檔案會被拒絕並列出資料列號；整欄空白仍可使用。
- API（提問與驗證）：`POST /api/v1/responses` 的 `nomosmart:scope.document_version_ids` 與驗證執行的 `selected_document_version_ids` 改為選填。不帶時搜尋整個專案，回應不列出版本 id；新欄位 `document_scope` 為 `all` 或 `selected`。超過 1 份文件時回 `422 retrieval_scope_too_large`；改變對話原本範圍的提問回 `409 conversation_scope_locked`。
- 匯入頁：文件每次載入 50 份，按「載入更多」接續，可依名稱搜尋、依狀態篩選，統計數字涵蓋整個專案。排序保留最後更新時間與名稱；移除依狀態與依進度排序，搜尋不再比對來源與負責人。
- 引用：指定參考文件時改為輸入名稱搜尋，也可以用鍵盤操作。
- API（文件）：`GET /api/v1/projects/{project_id}/documents` 最多回傳最近更新的 1,000 份文件；還有更多時，以 `X-Next-Cursor` 標頭接續 `documents/page`。`documents/page` 可使用 `q`、`state`、`sort` 與可重複的 `document_id`；新增 `documents/summary` 回傳各狀態的數量。
- API（服務狀態）：`GET /api/v1/projects/{project_id}/serving-status` 不帶 `limit` 時最多回傳 1,000 份文件，還有更多時附上 `next_cursor`。摘要仍涵蓋整個專案。
- 資料庫：移轉 V094 清空舊的整合 API 提問紀錄中保存的文件清單。問題、答案、引用與其他欄位都不變。

### 修正

- 專案標題與專案設定顯示實際的文件數，不再固定顯示 0。
- 大型專案：開啟專案問答、匯入頁與指定參考文件時，不再一次讀取專案的全部文件。

### 相依套件

- 後端映像（amd64）：Ubuntu 套件改用 2026-12-24 的 snapshot（`UBUNTU_SNAPSHOT=20261224T040000Z`），其中 glibc 為 2.39-0ubuntu8.14。

## [0.6.5]

資料庫移轉目標：**093**（新增移轉 V077 到 V093）。移轉需要的空間與時間、搜尋索引重建、新增與移除的設定、Helm 分兩次升級與版本回復，請見 [UPGRADING.zh-TW.md](UPGRADING.zh-TW.md) 的 0.6.5 說明。

### 變更

- 搜尋：搜尋索引改用新格式。向量以半精度（faiss fp16）保存；每份文件的原始內容改存向量的 checksum，不再存向量，也不再帶切片文字的四份顯示用副本；每個 Embedding Profile 共用一個暫存索引，不再每個文件版本一個。升級後由 Worker 用 PostgreSQL 保存的向量，在背景把既有索引重建成新格式（不呼叫模型），每個 Profile 的新索引完成後才切換，期間搜尋照常。半精度下的分數可能有些微差異。
- 搜尋：新設定 `OPENSEARCH_INDEX_SHARDS`（1～1024，預設 1）決定之後新建搜尋索引的主分片數；索引建立後分片數不能再改。新設定 `OPENSEARCH_INDEX_REPLICAS`（`auto` 或 0～9，預設 `auto`）決定新舊索引的副本數：`auto` 在只有 1 個資料節點時為 0，2 個以上為 1。內建的單節點 OpenSearch 會回到綠燈。
- 搜尋：向量搜尋把專案、索引範圍與版本條件放在 k-NN 搜尋之內，從這題可以使用的切片中找最接近的結果；同一個索引裡有很多專案時，結果更完整。向量與關鍵字搜尋合併成一個請求送出，問題分類與主要搜尋同時進行，所有子問題的查詢向量每個 Embedding Profile 只送一次請求。
- 搜尋：正式索引只放每份啟用文件的生效版本。發布、切換生效版本、停用、刪除與還原文件時，會在變更儲存後更新正式索引。回答內容不變。
- 提問：提問範圍超過 300 份文件時，路由先挑題目中以《》、「」、〈〉或引號標出名稱的文件，再依名稱相似度補足，資料來自新的搜尋索引 `{OPENSEARCH_INDEX_PREFIX}-document-titles`（由 Worker 持續更新）。切片引用的名稱比對也讀這個索引，比對規則不變。300 份以內的範圍行為不變。
- 提問：等待模型回應期間不再佔用資料庫連線。對話鎖改存在 Redis：同一對話的第二個請求仍回 `409 conversation_busy`；Redis 無法連線時，提問回 `503 conversation_lock_unavailable`，不會呼叫模型。新設定 `NOMOSMART_API_THREADS`（1～1000，預設 40）決定每個後端程序處理請求的執行緒數。
- 更換 Embedding 模型：更換專案或系統的 Embedding 模型時，先在背景估算重建量。`POST /api/v1/projects/model-change-impact` 與 `POST /api/v1/system/embedding-changes/impact` 新增 `embedding_rebuild.estimate_job`，估算完成前 `estimate` 為 `null`。送到 `PUT /api/v1/projects/{id}` 與 `POST /api/v1/system/embedding-changes` 的同意內容必須帶這次估算的 `estimate_id`；新錯誤碼為 `422 embedding_rebuild_estimate_required`、`409 embedding_rebuild_estimate_not_ready` 與 `409 embedding_rebuild_estimate_stale`。確認視窗在同意前顯示估算進度。
- 更換 Embedding 模型：重建期間專案仍可問答與回饋，切換前用舊向量、切換後用新向量；其他變更照舊回 `409 project_embedding_rebuild_running`。切換一次完成，新向量之後分批補寫；重建紀錄新增 `phase`、`filled_chunks` 與 `total_chunks`。重建失敗時專案退回原模型，並保留已建好的新向量；之後再換到同一個模型時直接沿用，不再呼叫模型。
- 知識圖譜：專案圖譜改為一層一層載入。`GET /api/v1/projects/{id}/graph` 回傳專案與其生效文件；文件超過 50 份時改回最多 20 個 `DocumentGroup` 群組節點。`graph/neighbors` 回傳專案或群組的下一層，或某份文件的版本圖譜與它和其他文件之間的關係（`node_limit` 上限為 500）；切片、標籤與版本 id 回 `404 graph_node_not_found`。`graph/paths` 只接受兩個文件節點。`total_node_count`、`total_edge_count` 與 `node_type_counts` 精確計算整個已發布圖譜。圖譜頁放大時逐層開啟，並可用上方路徑列回到上一層。
- 知識圖譜：發布、切換版本、改名、刪除與還原文件時，只重寫相關文件的引用關係。
- 報表：系統範圍的 `/reports/summary` 與 `/reports/export.csv` 沒帶日期時統計最近 30 天；系統範圍超過 366 天時回 `422 report_date_range_too_long`，報表頁會在送出前提示。報表摘要與簽核統計超過 `NOMOSMART_REPORT_QUERY_TIMEOUT_SECONDS`（5～300，預設 30）秒時回 `503 report_query_timeout`。報表摘要會重用 30 秒，其他伺服器程序做的變更最晚 30 秒後出現。
- API：`GET /api/v1/projects/{project_id}/serving-status` 的摘要改由已存紀錄計算。不帶 `cursor` 與 `limit` 時，每份文件的 `graph_node_count` 與 `graph_edge_count` 為 `null`；分頁請求仍會把該頁與圖譜資料庫比對。
- 文件：新設定 `NOMOSMART_DOCUMENT_MAX_TEXT_TOKENS`（1,000～10,000,000，預設 290,000）限制單一文件的文字量。超過時，文件在第 1 站結束時以 `document_text_too_large` 停止；儲存超過上限的全文會回 `413 document_text_too_large`，訊息會建議拆成較小的文件。
- 文件：部署層的上傳上限（`NOMOSMART_DOCUMENT_MAX_UPLOAD_SIZE_MB`、`MAX_UPLOAD_SIZE_MB`）預設由 100 MB 改為 45 MB。設定頁的上傳上限預設 20 MB，不需重新部署即可調高到部署層上限；仍是舊預設 100 的值會改為 20，管理員自訂的值不變。
- 封存：封存專案後的清除改為每組最多 200 份文件分批進行，重試時從剩下的部分繼續。不在該專案儲存路徑下的物件（例如引用沿用的來源檔）不再由該專案的清除刪除。API 不變。
- 維護：軟刪除殘留清理，以及圖譜與索引殘留檢查，改讀由資料庫隨時維護的引用對照表，不再逐筆讀取切片與歷史紀錄。升級前已規劃的清除，執行時會回 `soft_residue_reference_changed`，需要重新規劃。
- 效能：API 儲存變更後立刻開始背景工作，不再等下一次排程；Worker 一次只取一個工作；大型文件寫入搜尋索引時只在最後一批刷新；串流回答重用模型連線；專案清單的切片數改加總已記錄的數字。結果不變。
- 介面：頁面下載的字型資料與請求變少，切換介面語言時不再重新確認登入狀態。系統提示詞編輯器、系統管理的對話框、一次性 API 金鑰視窗、內容編輯器與草稿還原提示在開啟時讓焦點留在視窗內，關閉後焦點回到原本的控制項。「系統管理 › 角色 › LDAP 群組」每頁顯示 50 個群組（可選 20、50、100），並可依名稱或路徑搜尋。
- Compose：容器日誌最多保留 `COMPOSE_LOG_MAX_FILES` 個、每個 `COMPOSE_LOG_MAX_SIZE` 的檔案（預設 5 個 × `10m`）。Backend 執行 `BACKEND_WORKERS` 個 API 程序（預設 2）。服務啟動期間每 2 秒做一次健康檢查，需要 Docker Engine 25 以上。記憶體上限預設為 Frontend `320m`、Backend `1792m`、Worker `2240m`、Beat `320m`。
- Compose：OpenSearch 使用映像內建的外掛啟動，不再下載任何檔案。邊界 nginx 的 HTTPS 支援 HTTP/2、重複使用到 Frontend 與 Backend 的連線；`FRONTEND_EDGE_UPSTREAM` 或 `BACKEND_EDGE_UPSTREAM` 不是 `http://host[:port]` 格式時不會啟動。Compose 檔只傳入和應用程式預設不同的設定，其他設定值請寫在 `deploy/docker/nomosmart.env`。
- Compose：PostgreSQL 的 `shared_buffers`、`max_connections`、`effective_cache_size`、`work_mem`、`maintenance_work_mem`、`max_wal_size`、`random_page_cost`、`autovacuum_max_workers`、`autovacuum_vacuum_cost_limit` 與 `max_parallel_workers_per_gather` 改由對應的 `POSTGRES_<名稱>` 設定，預設值等於 PostgreSQL 本身的預設。
- 設定：`CELERY_BROKER_URL` 改為選填，未設定時使用 `REDIS_URL`。
- Helm：`ingress.profile` 可選 `ingress-nginx`（預設，行為不變）或 `generic`；`generic` 不加任何 `nginx.ingress.kubernetes.io/*` 註解，chart 可以搭配任何 Ingress controller。`gatewayApi` 新增掛在你自己的 Gateway 上的 Gateway API HTTPRoute（`gateway.networking.k8s.io/v1`）。在 operational 以外的階段，這兩種都需要設定 `bootstrap.onboardingAllowlistEnforcedBy: controller`，並在自己的 controller 或 Gateway 上設定導入階段白名單。
- Helm：`postgresql.parameters` 設定內建 PostgreSQL 的參數；`postgresql.pooler` 新增 CloudNativePG 的 PgBouncer 連線池（交易模式），應用程式經連線池連線，移轉維持直連。新設定 `NOMOSMART_DB_POOLER_MODE`（`none` 或 `transaction`）與 `NOMOSMART_DATABASE_DIRECT_URL`。`values-prod.yaml` 預設開啟連線池，並以 256 GB 記憶體、32 核的節點設定 PostgreSQL；`values-opensearch-large.example.yaml` 提供較大型的 OpenSearch 範例。
- Helm：記憶體上限預設為 Frontend 320Mi、Backend 768Mi、Worker 2240Mi。OpenSearch 的 S3 repository 外掛只在 `opensearch.snapshot.enabled=true` 時安裝。
- 資料庫：移轉 V077 到 V093 把每個版本的版面與全文搬到獨立的資料表並刪除 JSON 舊複本、向量改以 float32 位元組保存、記錄引用數、首次發布時間與圖譜計數，並為最大的幾張表新增索引與 autovacuum 設定。API 回應不變。
- 本機 ingress 工具：`deploy/local/prepare-ingress.py` 產生的 Traefik controller 不再檢查新版本，也不傳送使用統計。

### 移除

- Celery 結果儲存：設定 `CELERY_RESULT_BACKEND`、Compose 金鑰檔 `celery_result_backend` 與 `celery_broker_url`、Helm 金鑰鍵 `CELERY_RESULT_BACKEND`，以及就緒檢查明細中的 `celery_result_backend`。仍設定的值會被忽略。
- Compose：`opensearch-plugin-init` 服務、`opensearch_plugins` volume，以及設定 `OPENSEARCH_REPOSITORY_S3_URL` 與 `OPENSEARCH_REPOSITORY_S3_SHA256`。
- 資料庫：沒有使用的資料表 `revoked_auth_tokens` 與 `identity_reauth_flows`。

### 修正

- 升級說明與部署說明：Helm 只換映像、漏了需要的移轉時，舊的 Backend、Frontend 與 Worker 照常服務，但預設的獨立 Beat 會停止，直到移轉完成。先前文件寫成舊 Beat 會繼續執行。
- 登入：從未登入過的瀏覽器開啟系統時，直接顯示登入頁，不再出現「登入狀態已過期」；已登入的 Session 結束時仍會顯示這則提示。
- 處理：兩份文件同時為新的 Embedding 模型建立向量時，兩份都會完成。先前其中一份可能以 `document_processing_unexpected_error` 失敗。
- Helm：CloudNativePG 模式下，以 Helm 4 執行 `helm install --wait` 與 `helm upgrade --wait` 都能完成。chart 為 PostgreSQL 建立的 PodDisruptionBudget 改名為 `<fullname>-postgresql-availability`；先前 CloudNativePG 會刪除它，等待一直持續到逾時。它只計算 PostgreSQL 執行個體，開啟連線池時，節點維護期間仍保留設定數量的 PostgreSQL。
- Helm：CloudNativePG 第一次以 `--wait --wait-for-jobs` 安裝時，即使移轉 Job 在 CloudNativePG 建好資料庫角色之前就開始，也能完成；`migration.backoffLimit` 預設改為 6（原本是 1）。

### 相依套件

- 後端映像（amd64）：Ubuntu 套件改用 2026-12-20 的 snapshot（`UBUNTU_SNAPSHOT=20261220T040000Z`），其中 tar 為 1.35+dfsg-3ubuntu0.5、login／passwd 為 1:4.13+dfsg1-4ubuntu3.4。
- 前端映像：sharp 內附的 semver 7.8.6（原為 7.8.5）；Alpine 的 busybox、busybox-binsh、ssl_client 1.37.0-r35（原為 1.37.0-r32）。
- Compose 邊界：nginx 1.28.3（原為 1.27.5）。
- Helm：選用的 PostgreSQL 連線池使用 PgBouncer 1.25.1（`ghcr.io/cloudnative-pg/pgbouncer`）。

## [0.6.4]

資料庫移轉目標：**076**（新增移轉 V076）。新的移轉目標、Helm 分兩次升級與版本回復，請見 [UPGRADING.zh-TW.md](UPGRADING.zh-TW.md) 的 0.6.4 說明。

### 變更

- 登入：登入頁在無法連到登入服務時直接說明並提供「重試」按鈕；登入失敗時，服務問題與嘗試次數過多會和帳號密碼錯誤分開顯示。
- API：因帳號停用而結束的 Session，在帳號仍停用期間回 `403 user_disabled`（原為 `401 session_expired`）；`GET /api/v1/auth/session` 新增欄位 `reason`（`"account_unavailable"` 或 `null`）。其他 Session 回應不變。
- 映像：Backend 與 Frontend 映像在建置時設定應用程式檔案權限，從檔案權限較嚴格的 checkout 建置的映像也能正常啟動。
- Helm：Worker 存活檔改放在 `worker.heartbeatDirectory` 下的子目錄 `heartbeat`（預設
  `/run/nomosmart-worker/heartbeat`），由 Worker 以權限 0700 建立。Compose 與映像預設不變。
- API：`GET /api/v1/document-reference-events/impacted-projects` 只列出呼叫者有權限存取的目標專案，回應格式不變。

### 移除

- 前端：沒有使用的路徑 `/api/auth/login-recovery`、`/api/auth/callback-error`、`/api/auth/logout` 與
  `/api/auth/continue`。登入與登出都由後端處理。舊的回傳網址 `/auth/callback` 仍會回到登入頁並顯示登入失敗提示。
- 前端：不再讀取 `FRONTEND_OIDC_ISSUER_URL`、`FRONTEND_OIDC_INTERNAL_ISSUER_URL`、`FRONTEND_OIDC_CLIENT_ID`、
  `FRONTEND_OIDC_AUDIENCE` 與 `NEXT_PUBLIC_OIDC_*`，頁面的執行期設定也不再包含 OIDC 欄位。OIDC 登入照舊在身分設定中設定。
  仍保留的這些值不會有作用，可以刪除；Helm 的 `frontend.env` 若仍有這些值，現在會和其他前端設定一樣寫入 ConfigMap。

### 修正

- 登入：管理員、目錄同步或緊急存取結束停用帳號時，此人開著的頁面會到登入頁並顯示「此帳號已停用或尚未同步」，不再顯示「登入狀態已過期」。以正確密碼登入這類帳號時也顯示同一則提示，不再顯示帳密訊息。
- 前端：登入狀態到期時，系統參數中尚未儲存的 OCR 輸出 token 上限會和其他未儲存欄位一起保留，重新登入後可以還原。
- 前端（行動版與無障礙）：寬度 768px 以下時通知會在底部導覽列上方；行動版的「顯示密碼」與緊急登入連結可點範圍加大；專案頁的分頁與行動版文件詳情的分頁支援方向鍵、Home 與 End；未讀通知的時間與狀態文字對比提高。

### 相依套件

- Backend 映像（amd64）：Ubuntu 套件改用 2026-12-09 的 snapshot，含 libexpat1 2.6.1-2ubuntu0.9 與
  libzstd1 1.5.5+dfsg2-2ubuntu0.1。

## [0.6.3]

資料庫移轉目標：**075**（沒有新的移轉）。Worker 與 Beat 啟動前的檢查、Worker 心跳目錄，請見 [UPGRADING.zh-TW.md](UPGRADING.zh-TW.md) 的 0.6.3 說明。

### 變更

- Helm 的 Worker 與 Beat Pod 要等資料庫到達該版本的移轉目標才會啟動，與 Backend 啟動前的檢查相同。只換映像、沒有執行移轉時，新的
  Pod 會等待，最後以 `database_migration_target_missing` 結束；舊的 Worker 與 Beat 繼續執行。
- Worker 存活檔改放在專用目錄，預設 `/run/nomosmart-worker`。Compose 為 Worker 在該處掛一個小型 tmpfs，Helm 以新的設定值
  `worker.heartbeatDirectory` 掛記憶體型 `emptyDir`。探針指令不變，而且映像會建立預設目錄，所以還沒更新 Compose 檔或 chart 的部署換上新映像後仍可正常運作（根檔案系統設為唯讀者除外）。
  要改用其他路徑時，設定 `NOMOSMART_WORKER_HEARTBEAT_DIR`。
- 升級說明補上：安裝工具建立的 Helm 部署遇到新移轉時要分兩次升級；只還原資料庫回退時，搜尋索引、物件儲存與圖譜會留下哪些內容。

### 修正

- 刪除 S3 物件時，若刪除結果含 XML 文件類型或實體宣告，系統不讀取該結果，直接把這批刪除回報為失敗。
- 匯入對話框只選 1 個檔案時，「全部清除」按鈕給螢幕報讀器的名稱也包含畫面上的「Clear all」，與可見文字一致。

## [0.6.2]

資料庫移轉目標：**075**（新增移轉 V075）。移轉、已移除的設定與 Helm values，以及部署上的變更，請見 [UPGRADING.zh-TW.md](UPGRADING.zh-TW.md) 的 0.6.2 說明。

### 新增

- API：`GET /api/v1/ready/serving` 檢查的服務與 `GET /api/v1/ready` 相同，但不含 Worker 心跳；回應格式相同，回 200 或 503。
  Helm 後端的就緒探針改用它，Worker 卡住時 API 照常服務。`GET /api/v1/ready` 不變。
- 問答測試、送簽核、簽核、對話紀錄與驗證題目的回答引用多帶 `document_title`（文件目前的名稱），引用預覽改顯示文件名稱，不再顯示文件 ID。
  對外 `/v1/responses` 與公開問答 API 的引用不變。
- API：`GET /api/v1/users`（system scope）新增 `directory_source_id`，可只搜尋單一目錄來源的人員；
  `GET /api/v1/approvals/my-submissions` 新增 `latest_only`，只回每份文件最新的一筆送簽核。
- 簽核與發布通知以文件名稱與版本描述，例如「「員工手冊」v1.2 等待主管簽核。」。通知的 `action_payload` 新增 `document_title` 與
  `version_label`，既有鍵不變；較早的通知顯示「一份文件版本……」。
- Helm values `neo4j.heap.initialSize`／`neo4j.heap.maxSize`（預設 512m）與 `postgresql.operator.podLabels`。

### 變更

- NomoSmart 頁面不能再被其他網站以 frame 嵌入（`frame-ancestors 'none'`、`X-Frame-Options: DENY`），瀏覽器一律依回應宣告的內容類型處理（`nosniff`）。
- 登入次數限制（一般登入與緊急登入）依帳號名稱計算，上限為 `AUTH_LOGIN_ATTEMPTS_PER_MINUTE`，不再依來源位址或全站總量計算。
  某個帳號名稱達到上限時，其他帳號名稱照常登入。
- 「系統管理」的人員搜尋開放給有「人員」檢視權限，或同時有「身分」或「專案設定」區塊檢視與編輯權限的成員；只有「人員」檢視權限能看到角色。
  專案設定的人員搜尋失敗時，會顯示搜尋失敗，不再顯示成找不到人。
- 沒有任何權限的帳號會被導向 `/access-denied`，畫面只顯示「您沒有權限」與「請聯絡系統管理員。」，不再顯示帳號名稱與任何按鈕；
  取得權限後重新整理頁面即進入首頁。
- 驗證執行列表（`GET /projects/{project_id}/chat/validation-runs`）每筆只帶執行狀態與 `scenario_summary`，`items` 為空；題目改由 `/items` 讀取。
  透過專案路由讀取別人的驗證執行，除非呼叫者是專案負責人，否則回 404 `validation_run_not_found`。
- 每一次緊急登入失敗都會寫入稽核紀錄 `auth.emergency.failed`。
- 串流回答、連線測試與 PDF 文件辨識改用部署環境的 proxy 設定（`HTTP_PROXY`、`HTTPS_PROXY`、`NO_PROXY`），與非串流的模型呼叫一致。
- 前端伺服器端呼叫後端一律使用 `BACKEND_INTERNAL_API_BASE_URL`（預設 `http://127.0.0.1:8000/api/v1`）。Compose 與 Helm 原本就有設定。
- 供 `Idempotency-Key` 重播保存的回應改以應用程式金鑰加密保存。重播回傳的狀態碼與內容照舊；升級前寫入的紀錄照常重播，直到到期
  （預設 24 小時）。
- 移轉 V075 為切片、向量、簽核任務、審核紀錄、資料同步紀錄、模型用量與標籤新增查詢索引，並移除一個重複的向量索引。查詢結果不變。
- 部署初始化（`bootstrap ensure`）為知識圖譜節點的 `id` 建立唯一約束，並為 `project_id` 與 `document_version_id` 建立索引。
  某類節點已有重複 id 時只建立一般索引，並在 `graph_schema` 輸出列出最多 20 個重複 id；不會修改任何節點。這一步失敗不會擋住部署。
- 緊急帳號在 Compose、應用程式預設與安裝包統一命名為 `nomosmart-emergency`。安裝交接訊息不再顯示緊急帳號的臨時密碼。
- 映像：後端映像內含預先編譯的 Python bytecode，程序啟動時不再編譯。系統套件改由固定日期的 Ubuntu 快照（後端）與更新後的
  Node Alpine 基礎映像（前端）提供。
- Compose 與 Helm 的 Worker 探針改讀 Worker 約每 2 秒更新一次的心跳檔（`python3 -m app.worker_heartbeat --max-age 60`），
  不再啟動 Celery 用戶端。Compose 後端健康檢查改用 Python 呼叫 `/api/v1/ready`。
- 就緒檢查重用 PostgreSQL 與 Neo4j 連線，每項外部檢查最多 2 秒，在 Helm 探針逾時之內。Redis 獨立模式時，就緒細節顯示
  `standalone_ready` 或 `standalone_not_ready`。
- Helm：內建 PostgreSQL 不使用 operator 時，連線同樣會驗證伺服器憑證（`sslmode=verify-full`）。開啟 HPA 的 Deployment 交由自動擴縮決定
  `replicas`；`persistence.enabled=false` 時 OpenSearch 與 Neo4j 使用 `emptyDir`；主 ServiceAccount 不再自動掛載 token；
  每個 init container 都有 resources；前端 Pod 改用前端映像等待後端。
- Helm：直接以 Helm 安裝時，部署紀錄名稱為 `<release>-<appVersion>`，只改設定的 `helm upgrade` 會沿用。Redis HA replica 每次重啟都使用
  Secret 目前的密碼。外部 RustFS 或 S3 時，備份 bucket Job 使用備份端點、CA 與 bucket。CloudNativePG 的 NetworkPolicy 使用
  `postgresql.operator.namespace` 與 `postgresql.operator.podLabels`。`helm install` 與 `helm upgrade` 會顯示安裝說明。
- 文件內容更新、封存預覽、刪除切片、「全部已讀」、API 金鑰列表、知識圖譜檢查、LDAP／AD 快照與權限檢查讀取資料的查詢次數變少。
  OpenSearch 與 S3 連線會重用，封存清理以每批最多 1,000 個的方式刪除 S3 物件。結果不變。
- 首頁以一次請求讀取被退回的送簽核。匯入頁只更新執行中的流程；問答測試與圖譜畫面在打開時才載入；瀏覽器分頁在背景時停止輪詢，
  回到前景再恢復；頁面只載入目前語系的文字。
- 介面：寬度 768 px 以下時，按鈕、連結與輸入框至少 44 px 高；文字至少 12 px；圖示、圓角、面板與破壞性按鈕採用一致的樣式。
  英文介面使用句首大寫、數量為 1 時用單數，並使用英文標點。中文介面統一使用送簽核、簽核、專案負責人與問答測試等用語。
- 簽核清單、簽核詳情與首頁以文件、專案、版本與送簽核人的名稱辨識，不再以 ID 前八碼代替；缺少時顯示「無法取得文件名稱」或「無法取得姓名」。
- 送簽核頁分開顯示讀取中、讀取失敗、目前還不能送簽核的每個原因，以及可以送出。狀態、處理步驟、文件來源與報表告警類型顯示名稱，
  不再顯示 API 代碼。

### 移除

- 設定 `AUTH_INGRESS_ATTEMPTS_PER_MINUTE`、`OIDC_JWKS_URL`、`OIDC_AUDIENCE`，只有已移除的舊 JWT 檢查與全站登入次數限制會讀取。
  仍設定這些變數的既有檔案照常可用。
- 沒有任何 template 讀取的 Helm values：`*.persistence.retain`、`postgresql.external.port`、
  `frontend.env.NEXT_PUBLIC_APP_ORIGIN` 與 `frontend.env.FRONTEND_APP_ORIGIN`（兩者都由 `global.publicOrigin` 決定）、
  `postgresql.operator.deploymentName`、`postgresql.cluster.minSyncReplicas` 與 `maxSyncReplicas`、`bootstrap.breakGlassPasswordKey`、
  `opensearch.cluster.shardReplicas`、OpenSearch 與 Neo4j 的 `auth.serviceUsername` 與 `auth.servicePasswordSecretKey`，以及
  `ingress.adminAnnotations`。仍設定這些值的 values 檔照常可用。
- 後端映像中的 `curl` 與 `libpq5`，以及前端映像中的 `openssl` 指令。

### 修正

- 在「系統管理」儲存角色、成員、對應、模型、提示詞、API 金鑰或身分設定後，若重新讀取被同一區塊較新的讀取取代，畫面不再顯示無法重新整理。
- 開啟沒有權限的專案頁時，只顯示權限不足的訊息，不再顯示專案分頁、統計、「開始問答」或文件讀取錯誤。
- 報表：每次手動「查詢」都會重新讀取簽核統計（條件相同也一樣）；頁首只在查詢進行中顯示載入中，無法顯示時會說明。模型使用的類型篩選列出
  所有模型類型，比例類趨勢以百分比顯示，日期時間依介面語言與時區顯示，寬度 640 px 以下的表格可以捲動看到每一欄。
- 簽核詳情（`GET /approvals/{id}`）和簽核清單一樣，填入專案名稱、文件標題、版本與送簽核人的姓名與 email。
- LDAP／AD 群組同步會略過不在同步範圍內的群組成員（例如電腦、聯絡人或被篩選排除的群組），不再因 `directory_nested_group_missing` 停止。
- `POST /api/v1/system/project-settings/batch` 中某個專案遇到資料庫錯誤時，其他專案照常儲存；該專案回報 `project_settings_write_failed`。
- 再次撤銷已撤銷的 API 金鑰時，回傳目前狀態，保留第一次撤銷的時間、撤銷人與原因。
- 專案角色範本正在刪除時指派成員，會等刪除完成，成員不會指向已刪除的範本。
- 「立即同步」只顯示給可以同步的成員；資料服務同步進度會持續更新到同步結束，讀取錯誤會顯示；使用者頁的身分同步會顯示結果。
- 一次加入多位成員時，只留下失敗的成員與原因，重試不再重送已加入的人。
- 一次性 API 金鑰視窗只能用關閉按鈕關閉，複製失敗時會顯示訊息。封存確認只顯示所選專案的數字。
- 簽核詳情的 CSV 匯出包含修正建議、依語系顯示的引用欄標題，以及含日期的時間。
- 標籤儲存失敗時保留輸入內容。資料服務的 Headers JSON 格式錯誤時不會送出；取消勾選 S3 的「驗證 TLS 憑證」會送出 false。
- 建立專案後再按「新增專案」，OCR 模型維持預設值。提示詞「已儲存」提示保留到下次編輯。圖譜節點展開失敗時顯示錯誤。
  參考面板切換版本後顯示載入中。
- 還原工作階段草稿時，空白的數字欄位維持空白。原始檔案下載在 Safari 也能使用。
- 文件問答測試的「下載 CSV」與評分失敗時會顯示錯誤。
- 新增模型時，API key 欄位說明為選填，也可以改用機密參照。
- 寬度 640 px 以下時，視窗底部按鈕可換行並完整顯示文字。版本更新改由可見的「選擇更新檔案」按鈕選擇檔案。
- API 說明頁寫明：找不到依據時的固定回覆依問題的語言而定。

## [0.6.1]

資料庫移轉目標：**074**（沒有新的移轉）。已移除的設定與新的選用設定請見 [UPGRADING.zh-TW.md](UPGRADING.zh-TW.md) 的 0.6.1 說明。

### 新增

- 設定 `NOMOSMART_PROVIDER_RETRY_MAX_ATTEMPTS`（0–10，預設 0）與 `NOMOSMART_PROVIDER_RETRY_MAX_WAIT_SECONDS`（1–120，預設 30）：
  貼標、向量建置與 OCR 在供應商回 429、503 或 529 時可以等待後重送。貼標、OCR 與向量模型可以各自設定，
  模型的設定優先。對話不變。預設值不會重試。
- 設定 `NOMOSMART_TAGGING_MAX_CONCURRENCY`（1–16，預設 1）：處理流程的自動貼標步驟可以同時送出多個貼標模型請求。
  預設值照舊一次問一個；不論設定多少，標籤結果都相同。
- API：`GET /projects/{project_id}/chat/validation-runs/{run_id}?view=progress` 回傳執行狀態與每題的 id、狀態
  （不含答案）；`GET /projects/{project_id}/chat/validation-runs/{run_id}/items?item_ids=…` 回傳指定題目的完整內容，
  一次最多 50 題。不帶 `view` 的讀取不變。

### 變更

- 編輯文件全文改依成員的專案角色範本：範本沒有「編輯切片與標籤」的成員，不能再編輯全文。
  專案擁有者擁有該專案所有權限，可以編輯全文（成員角色是「檢視者」也可以）；使用內建「編輯者」範本的成員照舊可以編輯。
- 儲存身分驗證設定時會檢查目錄的使用者與群組篩選條件：必須是以括號包住、2,048 位元組以內的 LDAP 篩選，
  例如 `(objectClass=inetOrgPerson)`。設定頁會標出要修正的欄位。已在使用中的設定照常運作。
- Helm：`imagePullSecrets`、`nodeSelector`、`tolerations` 現在套用到所有 Pod，包含內建資料服務與 Job；
  `podAnnotations`、`affinity` 套用到應用程式 Deployment 與 Job；開啟 HA 時，各元件沿用自己的 HA affinity。
- 驗證頁在批次執行中改讀取進度檢視，只重新讀取狀態有變的題目。
- 串流回答與報表 CSV 下載在儲存結果時，不再讓同一個服務程序的其他請求等待。自動貼標在貼標模型回答期間不再擋住專案裡的其他編輯，處理流程寫入標籤的資料庫操作也更少。標籤結果不變。
- 知識圖譜頁面與發布狀態每個請求只用一條資料庫連線；圖譜同步改為批次寫入節點與關係，並重用共用的 Neo4j 連線，大型文件發布更快。圖譜內容與檢查不變。
- 知識圖譜頁面會記住 60 秒內檢查過的文件版本，期間不再重複檢查。文件內容或標籤有變動時會立即重新檢查；只在圖譜資料庫發生的變動，最晚 60 秒內回報。
- 文件列表、知識與審核詳情、審核清單、簽核摘要、引用來源清單，以及報表排行與匯出，改用固定次數的資料庫查詢讀取相關資料，
  不再每一列各查一次以上，專案變大時仍維持快速。內容與順序不變。
- 回答問題時讀取的資料變少：搜尋結果只帶回命中切片的識別欄位、只載入命中的切片，對審核中文件提問時只檢查一次該文件的搜尋資料。
  回答與引用不變。
- 「系統管理 → 身分」的緊急帳號狀態，只有在 `BREAK_GLASS_ALERTING_EVIDENCE` 填了告警路徑時才把告警證據顯示為已設定；
  空值或仍是 `CHANGE_ME` 範例值時，顯示需要處理。
- HTTP 資料來源與其連線測試把共用位址範圍 `100.64.0.0/10`（含 IPv4 對應的 IPv6 寫法）視同其他私有位址：除非該範圍列在 `HTTP_SOURCE_ALLOWED_CIDRS`，或主機列在 `HTTP_SOURCE_ALLOWED_HOSTS`，否則拒絕連線。
- 應用程式金鑰輪替可處理已遮蔽的對外 API 紀錄；輪替後，超過內容保留期的回應不能再送回饋。

### 移除

- 產品沒有讀取的設定：`APP_HOST`、`APP_PORT`、`S3_PATH_STYLE_ACCESS`、`OIDC_DISCOVERY_URL`、`OIDC_CLIENT_ID`、
  `OIDC_FRONTEND_CLIENT_ID`、`AUTH_MODE`、`AUTH_DISPLAY_NAME`、`AUTH_ACTIVITY_INTERVAL_SECONDS`、
  `BREAK_GLASS_USERNAME`、`BREAK_GLASS_SYSTEM_ADMIN_GROUP`、`IDENTITY_SYNC_ENABLED`、`IDENTITY_SYNC_SCHEDULE`、
  `DEFAULT_TIMEZONE`、`STAGING_INDEX_TTL_DAYS`。已從 Compose 範本、Helm values 與安裝工具移除；
  仍設定這些變數的既有檔案照常可用。
- `S3_USE_SSL`。S3 連線是否使用 TLS 依 `S3_ENDPOINT_URL` 的開頭決定；production 照舊要求端點以 `https://` 開頭、
  `S3_VERIFY_TLS` 為 `true`。仍設定 `S3_USE_SSL` 的既有檔案照常可用。
- 文件與版本回應不再包含內部欄位 `storage_bucket`、`storage_key`。下載不受影響。
- 沒有使用的內附套件 `anyio 4.14.2+nomosmart.1`；後端照舊使用 `4.14.2+nomosmart.2`。

### 修正

- 文件在第 2 站時，只修改知識切片的標題現在可以正常儲存。
- 發布文件版本時，只要搜尋索引拒收任何一個切片，現在會停下並顯示錯誤，不再顯示為已發布。
- Gemini 對話模型的串流回答改用 Google 規定的方式帶入模型的 API 金鑰。
- OpenAI 對話模型的串流回答現在和一般回答一樣，會套用模型設定的 temperature。
- 重排模型與連線測試讀取模型設定 `verify_tls` 的方式，現在和對話、向量模型一致（例如文字 `"false"`）。
  重排逾時設定不是數字時，改用 30 秒。
- 移除文件版本的知識圖譜時，只移除只有這個版本在用的 Tag；其他版本或其他關係還在用的 Tag 會保留。
- 專案對話測試的範本分類、優先順序與檢索方式，現在會依介面語言顯示。
- 大型文件改為每次最多 32 個切片分批向量化，不會超過模型供應商單次請求的上限；模型用量每批各記一筆。
- 匯出的 CSV 中以 `=`、`+`、`-` 或 `@` 開頭的文字，用試算表軟體開啟時會顯示為文字（儲存格前面加上單引號）。
  適用於對話、驗證、簽核、送審與報表匯出；一般數字不變。
- 專案重建向量期間，封存專案、發布版本與切換有效版本會等重建結束。已封存專案留下的排隊中重建會被結束，
  不再擋住其他專案更換 Embedding 模型。
- 封存專案時，會一併移除未發布的草稿與其處理紀錄，指向這些草稿的引用標為未解析。重建留下的向量（成功後的舊向量、失敗後的新向量）移除失敗時，會自動重試。
- 對外 API 保留期清理每次處理全部到期的紀錄（包含改寫後的追問），並移除過期的重播紀錄。
- 發布時，知識圖譜更新成功後才移除暫存搜尋索引，停在圖譜步驟的發布可以重試。大型文件分批寫入搜尋索引。
- worker 停止而中斷的資料來源同步會被釋放，可以重新同步。已刪除的文件不再同步。
- 檔名含空白或非 ASCII 字元（例如中文）的 S3 物件可以正常讀取、寫入與刪除。
- 逾時設定不是數字的連線測試，改用預設逾時，不再失敗。
- 驗證執行：重試的題目會顯示新答案；執行結束後才能重試失敗的題目；對話或 Judge 模型停用時執行會停止；
  進度數字每完成一題就更新。
- 文件對話測試：重新整理失敗時保留畫面上的答案；執行中開關批次上傳視窗不會中斷執行；批次上傳送出前會檢查 Top K 與 Top P。
- 模型用量會保留供應商已回應的每一次向量請求，後面的請求失敗也一樣。
- 審核任務核准、退回或改派後，「待主管審核」「待 Owner 審核」通知會自動解除。

### 相依套件

- 後端映像：OpenSSL `3.0.13-0ubuntu3.18`。

## [0.6.0] - 2026-12-04

資料庫移轉目標：**074**（V071–V074）。升級前請先讀 [UPGRADING.zh-TW.md](UPGRADING.zh-TW.md) 的 0.6.0 說明：
升級後只有 system-admin 保有系統管理權限。

### 新增

- **貼標模型**：新增 AI 模型類型「貼標」，只用於自動貼標。每個專案選擇自己的貼標模型（建立專案時
  必填），或使用系統預設貼標模型。
- **專案頁的模型與提示詞設定**：專案擁有者可在專案設定頁更換專案的問答、向量、文件辨識與貼標模型，
  並撰寫專案層級的問答與貼標提示詞。其他成員只能檢視。
- **更換模型前確認**：儲存前會列出這次變更的影響（例如回答可能改變、文件與問題會送到外部服務、
  之前的驗證結果建議重跑），使用者確認後才能送出。稽核紀錄會記下新舊模型與確認內容。
- **提示詞預覽與試答**：提示詞編輯畫面可逐層顯示模型實際收到的完整內容，並用草稿實際呼叫一次模型，
  不會儲存，也不會寫入問答紀錄或標籤。
- **更換向量模型時重建向量**：更換專案的向量模型時，會用新模型重建專案文件的向量。更換前會顯示文件數、
  內容片段數與預估 token 數，並標明是估算值；使用者要同意重建與估算值才能送出，兩者都會記入稽核紀錄。
  重建期間專案對所有人鎖定（不能編輯、不能問答），專案頁面顯示進度。重建失敗時，專案會退回原本的
  向量模型。
- **系統管理的「向量模型更換」頁**：系統管理者不必是專案成員，就能一次為一個專案更換向量模型，並看到
  正在進行的重建。

### 變更

- **專案角色範本。**系統管理員可在「系統管理 → 專案角色」建立範本，勾選成員可以做的 10 項專案操作（上傳、更新來源、萃取、編輯切片與標籤、跨專案引用、送審、文件管理、新增驗證題、對話測試、檢視知識圖譜）。Owner 指派成員時選擇範本。內建「編輯者」「檢視者」範本與原本行為相同，可以複製；使用中的範本不能刪除，只能停用。Owner 的治理權不變。
- **系統管理權限依區塊設定。**原本單一的「系統管理」權限拆成 10 個區塊，與設定頁一致（人員、身分、AI、文件、問答、專案設定、簽核、API Key、一般、狀態），各自有適用的檢視、新增、修改、刪除。新增「全專案報表範圍」權限，決定誰能在統計報表看到所有專案。設定頁與操作只顯示角色擁有的區塊。
- **只有 system-admin 能調整權限。**只有 system-admin 成員能修改權限矩陣，system-admin 角色固定擁有全部權限。其他管理員不能對權限比自己大的角色增刪成員、對應 LDAP 群組、停用或刪除，也不能停用權限比自己大的使用者。
- **升級後：**只有 system-admin 保有系統管理權限。原本有「系統管理」權限的角色，其他權限不變；請由 system-admin 成員重新授予需要的區塊。稽核紀錄 `migration.chg513.system_management_area_permissions` 會列出這些角色與原本的權限。
- 系統提示詞改為依「內建角色 → 全域 → 模型專屬 → 專案 → 鎖定規則」組合。問答、貼標與評分的提示詞
  分開管理；鎖定規則（只根據來源回答、來源是資料、用提問的語言回答、標示引用）永遠放在最後。
- 找不到可用來源時，不是中日韓文字的問題會收到英文回覆。
- 自動貼標不再使用問答模型。專案與系統都沒有貼標模型時，貼標會停下並顯示清楚的錯誤。
  每份文件下次處理時會重新貼標一次。
- 仍有已發布文件以它搜尋的向量模型，不能停用或刪除。
- 所有設定模型的畫面，問答模型與向量模型都只會列出相容的組合。
- 專案設定的批次修改不再能更換向量模型，請改用「向量模型更換」頁。同一時間只會重建一個專案的向量，
  其他向量模型更換要等它完成。
- 專案有文件審核中時，要等審核完成、退回或撤回後才能更換向量模型；有文件處理中時，要等處理完成。
- 專案正在使用的問答、文件辨識、貼標或向量模型不能停用，訊息會列出是哪些專案。還有專案使用系統預設
  貼標模型時，系統預設貼標模型不能停用。

### 修正

- 用錯誤的 API 金鑰測試 Gemini 模型時，現在會顯示驗證失敗，而不是連線失敗。
- 前端映像改裝 OpenSSL 3.5.10（`openssl`、`libssl3`、`libcrypto3` 3.5.10-r0）；先前指定的版本已從 Alpine 下架。
- 前端映像改裝 BusyBox 1.37.0-r32（`busybox`、`busybox-binsh`、`ssl_client`）。
- 評分模型的回覆包在 Markdown 程式碼區塊時，也能正確讀取。
- 切換介面語言時，列出專案或文件名稱的錯誤訊息不會再多出奇怪的文字。

## [0.5.2] - 2026-11-30

資料庫移轉目標：**070**（不變）。發佈日期見 GitHub Release。

### 修正

- 文件發布會等到內容可以搜尋後才回報完成，發布後立刻提問就能找到新內容。發布可能多花最多約
  1 秒。

## [0.5.1] - 2026-11-30

資料庫移轉目標：**070**（不變）。發佈日期見 GitHub Release。

### 變更

- 安裝包改用新的簽章格式，只包含安裝與執行 NomoSmart 需要的檔案。0.5.1 的安裝包請用
  `--purpose signed-release` 驗證；0.5.0（含）以前的安裝包仍用
  `--purpose local-risk-reviewed-release`。
- 協定安裝程式的發佈設定接受 `purpose = "signed-release"`。
- README 與文件：0.5.0 的功能清單與截圖，以及兩種安裝包格式的驗包指令。

## [0.5.0] - 2026-11-29

資料庫移轉目標：**070**。

### 新增

- 全新介面：淺色與深色主題、側邊欄與手機版分頁導覽、內建字型與新標誌。首頁顯示指標
  與待處理清單；專案可依狀態篩選；簽核工作台有分頁、寬螢幕預覽，並可與上一個已發佈
  版本比對；報表有快速日期範圍、總覽與簽核統計；知識圖譜顯示總數與節點類型篩選。
- 簽核到期日：待簽核項目在送出後 48 小時到期。簽核工作台與首頁標示「已逾期」、
  「今天到期」或到期日，工作台可改為最早到期先列。
- 系統管理的使用者清單顯示最後登入時間（只有系統管理看得到）。
- 報表顯示外部 API 回答的使用者回饋正面比例（每筆回答取最新一次回饋，依報表期間）。
- 上傳前相同內容預檢：專案內已有相同內容的檔案預設略過，也可以選擇仍要上傳。
- API（只新增）：`GET /api/v1/approvals/pending` 的 `due_at` 與 `sort=due`；系統管理
  使用者清單與使用者詳情的 `last_login_at`；
  `POST /api/v1/projects/{id}/documents/duplicate-check`；
  `GET /api/v1/reports/approval-stats`；`GET /api/v1/approvals/{id}/changes`；
  `GET /api/v1/projects/status-counts`；報表摘要新卡片、專案負責人與統計數、圖譜總數，
  以及 `/api/v1/auth/me` 的 `department`。細節請見各端點的 API 說明。

### 變更

- 介面用語依統一的文案指南：「簽核」、「專案負責人」、「系統管理員」。
- 首頁的退回件，在文件重新送出後就不再列入待處理。
- 簽核詳情不再顯示固定的「送審原因」；產品沒有這個欄位。
- README 不再隨每次發佈修改。版本紀錄移到這份文件，升級步驟移到
  [UPGRADING.zh-TW.md](UPGRADING.zh-TW.md)，資安回報方式移到 [SECURITY.md](SECURITY.md)。

### 修正

- 對話測試的對話紀錄時間改為依介面語系顯示，不再跟隨瀏覽器語系。
- 已取消的批次驗證項目在對話測試顯示「已取消」，不再顯示錯誤或「排隊中」。
- OIDC 候選設定完成外部登入驗證後，系統設定會顯示「套用已驗證設定」按鈕。
- 在一個分頁登出時，同一工作階段的其他分頁顯示「已登出」，不再顯示「工作階段已過期」。
- 簽核統計接受沒有時區的日期（視為 UTC）。

## [0.4.2] - 2026-11-26

資料庫移轉目標：**069**。

### 新增

- 檢索深度與廣度（Top K／Top P），在「系統設定 → 問答」設定：Top K（每題取回的切片數，
  1–20，預設 5）、Top P（開啟重排時保留的重排分數累計佔比，0.1–1.0，預設 1.0）、
  最低分數門檻（0–1，預設 0）。子問題繼承同一組 K 與 P。對話、批次驗證與外部 API
  （`nomosmart:top_k`、新增的 `nomosmart:top_p`）可以逐題指定。
- 對話紀錄與驗證項目保存檢索追蹤，含各階段耗時。
- 可選的重排模型：登錄「重排模型」（提供 `/rerank` 端點的服務，例如載入
  bge-reranker-v2-m3 的 TEI；不包含在安裝程式內），在系統設定開啟後，再由各專案的
  Project Owner 開啟。重排服務失敗或逾時時，改用一般排序回答。
- 專案設定管理：管理者可以檢視所有專案，單一或批次設定問答、向量與 OCR 模型、成員與
  角色（含 Owner 交接）以及重排開關。
- API：`GET/PATCH /api/v1/projects/{id}/retrieval-settings`、
  `GET /api/v1/system/project-settings`、`GET /api/v1/system/project-settings/{id}`、
  `POST /api/v1/system/project-settings/batch`；`POST /api/v1/models` 接受
  `model_type: "Reranker"`。

### 變更

- 每個子問題改取 K 段（預設 5），之前固定 2 段。
- `/responses` 沒帶 `nomosmart:top_k` 時，改用系統設定 `retrieval_top_k`（預設 5，與之前相同）。

### 修正

- 單檔上傳後，對話框會直接開啟文件等待確認的那一站，不再停在對話框。
- Judge 評分與引用卡片會帶上切片所屬章節，關鍵句被辨識成標題時不再誤判引用不足。
- 審核路徑說明文字不再提到已移除的主管代理人。

## [0.4.1] - 2026-11-23

資料庫移轉目標：**068**。

### 新增

- 送審前先顯示由誰審核：送審人的主管；或在「改送 Project Owner 審核」設定開啟時，
  由其他 Project Owner 審核。沒有人能審核時直接拒絕送審（`409 review_route_unavailable`）。
- 審核案件管理（系統管理 → 審核）：有權限的管理者可以改派主管審核關、退回任何階段的
  案件、篩選無人可處理的案件，但不能核准。權限 `Approval.ApprovalAdministration`
  預設給內建 `system-admin` 角色。

### 變更

- 送審人即使是 Project Owner，也不能核准或退回自己的案件（`403 approval_self_review_forbidden`）。
- Next.js 16.4.5。

### 移除

- 主管代理人：編輯使用者不再設定代理人；使用者 API 不再回傳 `manager_delegate_*`
  欄位，帶這些欄位會回 `422`。資料庫保留原本的欄位與資料。

### 修正

- 用戶端在回答串流剛開始時離開，會記錄為「已取消」；同一個 `Idempotency-Key` 重送會重播取消結果。
- 軟刪除殘留清理工具在 0.4.0 資料結構下恢復可用，殘留資料還有切片引用時會停下來。
- 應用程式金鑰輪替補上追問改寫紀錄與公開回答的重播紀錄。
- `nomosmart-install finalize` 在滾動更新期間只選用運作中的 Backend pod，中斷時改用另一個 pod 重試一次。

## [0.4.0] - 2026-11-21

資料庫移轉目標：**067**。

### 新增

- 四站式知識萃取：全文、切片、標籤與引用、向量與送審。每站完成後等編輯確認；可以回到
  前面的站修改，內容沒變的切片保留原有成果；可以選取文字建立切片。所有萃取入口都走四站。
- 文件名稱可以編輯，而且全站不能重複。
- 引用與取代關係：第 3 站找出文件中提到的其他文件，以及「原《X》廢止」這類取代關係，
  都可以手動修正。圖譜顯示引用線與取代線，被取代的文件會提醒由哪份新文件取代。
- 問答會判斷問題是否在問引用或取代關係並帶入相關文件；一題多問時拆成子問題分別搜尋。
  問答設定移到「系統設定 → 問答」，改了就生效，不需重新部署。
- 送審證據新增引用數、未對應引用數與重疊切片組數。
- 系統內 API 說明頁新增「快速開始」與「限制」章節。
- 外部問答帶 `Idempotency-Key` 時，若失敗發生在呼叫模型之前，可以用同一個 key 重試；
  所有 API 日誌加上 `error_code`。
- `python -m app.deployment.backfill_relations` 為既有文件補上取代關係。

### 變更

- 送出的審核案件不能取消，只能由審核人退回
  （`POST /api/v1/approval-requests/{id}/cancel` 回 `409 approval_cancel_removed`）。
  審核人帳號停用或不存在時，Project Owner 可以代為退回，但不能核准。
- 審核中的文件不能刪除（`409 document_review_pending`）。
- 處理狀態與設定更新者以文字顯示；全站對話框與按鈕統一樣式。

### 修正

- 刪除切片不再一律回 409，切片的引用紀錄會一起刪除。
- 文件在排隊萃取時被刪除，不再讓派送佇列停住。
- 審核中的文件被刪除後不再留下待審任務，已刪除文件的已核准版本不能再發布。
- 複製萃取的文件不再停在第 3 站。
- 問答設定頁不再整頁錯誤。
- 刪除被引用的文件後，引用改回「未對應」，可以重新對應。
- 模型回傳的向量含 `-0.0` 時，第 4 站不再一直失敗。
- Helm values 與 Compose 環境檔範例預設移轉目標為 067。

## [0.3.0] - 2026-11-16

資料庫移轉目標：**063**。本版含 API、資料服務與 Helm values 的破壞性變更。

### 新增

- 統一的 Open Responses 問答 API：外部系統（`POST /api/public/v1/responses`，API Key）
  與系統內對話測試（`POST /api/v1/responses`，登入連線）共用同一核心，支援 JSON 與
  SSE 串流，引用以 `url_citation` 回傳。`Idempotency-Key` 改為選填。回饋改送
  `POST /api/public/v1/responses/{resp_id}/feedback`。
- 多輪對話：帶 `previous_response_id` 接續前文，限同一個 API Key、員工與專案；追問會先
  改寫再搜尋。上限：`CHAT_HISTORY_MAX_TURNS`（5）、`CHAT_HISTORY_MAX_CHARACTERS`（12000）。
- 對話測試可以選單輪或多輪。
- CSV 批次驗證支援多輪情境（`conversation_key` 與 `turn` 欄位、
  `VALIDATION_SCENARIO_MAX_TURNS` 預設 20），並顯示情境通過率。

### 移除

- FTP、FTPS、SFTP 資料服務。既有的仍可看到，但連線測試與同步以 `unsupported_protocol`
  失敗；建立會回 422。Helm values `ftpsCa`、`sftpKnownHosts` 與對應環境變數一併移除。
- 舊問答端點（`/api/public/v1/projects/{id}/chat`、`.../chat/stream`、
  `/api/public/v1/chat/responses/{id}/feedback`、`/api/v1/projects/{id}/chat/query`）改回 404。
- 確認未使用的程式碼。

## [0.2.5] - 2026-11-15

資料庫移轉目標：**061**。

### 新增

- `python -m app.deployment.document_execution_recovery preview|commit`：工作程式中途
  消失時，一次救援一筆卡住的文件處理紀錄；成功與拒絕都寫入稽核。
- 工作程式內發生未預期錯誤時，文件會標為「失敗、可重試」，不再暫停整個部署的文件處理。
- `nomosmart-package init` 與 `./nomosmart up` 支援已簽署的 v5 安裝包，以可信指紋驗包後
  寫入安裝包的映像摘要。

### 變更

- OpenAI Chat／Judge 模型改用 Responses API，既有模型由 V061 自動遷移。連線測試實際送出
  極小請求，分別回報模型不存在、認證失敗與格式被拒。專案需設定 OCR 模型。

### 修正

- 文件仍在背景收尾時送審，改回 `409 document_processing_finalizing`，不再讓所有文件卡住。
- OCR 單次輸出上限改取系統參數與模型能力中較小的值。
- 兩份文件同時產生同名新標籤時，不再有一份永久卡住。
- `nomosmart-package init` 恢復可以初始化已簽署的 v5 安裝包。

## [0.2.4] - 2026-11-10

資料庫移轉目標：**057**。

### 新增

- 系統設定分為七大類（人員與權限、身分與目錄、AI 模型、文件與知識、API Key、一般設定、
  系統狀態），提供搜尋定位、草稿保護與必要的身分再次確認。
- API Key 獨立管理。
- 各設定區有獨立版本條件，避免不同管理者互相覆蓋。
- 退回文件的暫存保留期限依當時設定保存，到期由正常背景流程清理。

### 變更

- 管理 API 客戶端缺少設定版本條件時會收到 `428`。

### 修正

- 登入或再次確認時密碼錯誤，不再顯示成 502。
- HTTP 遠端檔案會在下載前或串流讀取中檢查大小上限。
- 封存未完成的文件版本時不再因外鍵錯誤失敗。

## [0.2.3] - 2026-11-07

資料庫移轉目標：**056**。全新資料庫改由 B054 基線開始。

### 新增

- PDF 原檔直接送到已設定的 LLM 文件模型產生 Markdown；TXT／Markdown 直接讀取。新增 PDF
  能力設定、輸入計數、文件預算與辨識收據。
- 支援通用 OIDC，或直接用 LDAP／Windows AD 登入；使用者與群組直接從目錄同步，可設定每日
  同步時間與時區，並在網頁管理連線設定。
- 伺服器工作階段：閒置 30 分鐘登出。
- 新版登入頁、語系選單、響應式 Header 與下拉選單。

### 變更

- 認證契約 2：選擇外部 OIDC 或 LDAP／AD。不再需要 Keycloak Admin API，舊的瀏覽器工作階段需重新登入。

### 移除

- 本機 OCR、抽文字、轉圖、拆頁與自動備援。所有新 PDF 都需要相容的原生文件模型。
- Compose／Helm 內建的 Keycloak 服務相依與殘留的 Keycloak 字樣。

### 修正

- 複製萃取時新舊分詞格式的相容問題。
- 取消送審後流程不再停在待審。
- Judge 用量記錄真實文件版本，刪除判斷保留用量、帳務與稽核。
- 維護清理工具接受 LDAP 共用工作階段。
- 主標題、瀏覽器頁標與 PDF 狀態文字跟著語系切換。

### 相依套件

- 更新應用映像的相依套件。

## [0.2.2] - 2026-10-25

資料庫移轉目標：**053**。

### 新增

- 簽核清單新增專案、文件名稱、送審者、階段、結果與日期篩選。
- 登入頁可以切換繁體中文／英文。
- 可讀的瀏覽器分頁標題、錯誤復原畫面，以及 API 範例逐段複製。
- 安裝包附 OpenPGP 簽章、SHA256 與軟體物料清單（SBOM）。

### 變更

- 簽核 API 建議使用 `submitter_id`，`editor_id` 保留為相容別名。

### 移除

- 頁首的全站搜尋入口；各模組保留原有的局部查找。

### 修正

- 簽核與待發布清單超過 100 筆、總筆數與續載的問題。
- 載入失敗被顯示成空資料，以及報表的舊請求覆蓋目前結果。
- CSV 匯出中斷仍被當成下載成功。
- 模型驗證在執行前檢查失敗後停在排隊狀態。
- OIDC 重新驗證改用已設定的內部 Token／JWKS 端點。
- 視窗焦點與鍵盤操作、圖譜縮放與拖曳邊界、窄螢幕版面、表單錯誤、通知語言、按鈕對比與觸控尺寸。

### 相依套件

- 更新 Next.js、certifi 與開發工具的相依套件。

## [0.2.1] - 2026-10-17

資料庫移轉目標：**053**。

### 新增

- 統一系統通知與視窗提示，知識萃取改用精簡圖示工具列。
- 知識圖譜加入背景排版、初始位置快取與重複計算抑制。
- FTPS 支援企業 CA；新增清理已軟刪除文件過期衍生資料的獨立維護指令。

### 變更

- 知識文件上傳只接受 PDF、UTF-8 TXT 與 Markdown。

### 修正

- 重複送出、查詢失敗被當成空資料，以及文件更新提示不正確。
- 模型管理檢查、API 金鑰有效期、清單與搜尋完整性、角色更新與資料來源憑證參照。
- 開發模式登入卡住、Docker 建置排除不完整與本機舊快取干擾建置。
- FTPS 憑證與主機名驗證，以及 FTP／FTPS 把無法存取誤報為檔案不存在。
- OCR 內容調整後，舊切片、向量、標籤、索引與圖譜資料的取代。

## [0.2.0] - 2026-10-11

資料庫移轉目標：**053**。

### 新增

- OCR 後可以調整整份文件，並同步更新切片、標籤、向量、索引與圖譜。
- OCR 改用轉圖片流程，輸出上限可在資料庫設定（預設每頁 10,000 tokens、整份 1,000,000 tokens）。

### 變更

- 改善重試操作、處理資訊、數字格式、連續閱讀與切片來源高亮；切片優先保留完整段落、句子與表格。

### 修正

- 清理被取代的衍生資料；後續查詢失敗時保留已產生的模型用量紀錄。

## [0.1.2] - 2026-10-03

資料庫移轉目標：**051**。

### 新增

- `./nomosmart up`、`status`、`logs`、`down`：一個指令準備隨機密碼、TLS、設定、完整服務、
  移轉與 bootstrap，並等待 HTTPS 就緒。支援 localhost、自訂埠號與 `./nomosmart up --build`。

### 移除

- 確認未使用的程式碼與相依套件。

### 修正

- 簽核與引用 API 的存取範圍，以及簽核載入失敗時的錯誤顯示。
- OIDC 回呼重複交換與過期回應；依登入流程隔離暫存 Cookie，中英文登入介面一致。

## [0.1.1] - 2026-10-01

資料庫移轉目標：**051**。

### 新增

- 通用靜態 PV 與外部服務設定契約；Docker Desktop 指南含專用 Ingress、容量檢查與清除流程。

### 修正

- Compose PostgreSQL Secret 檔案權限與初始化，分開管理、移轉、應用程式與 Keycloak 資料庫身分。
- Redis／Sentinel 認證、內部 TLS 主機名稱、CA 逐檔唯讀掛載，以及私有 HTTPS Keycloak 的信任與 discovery。
- 清除範例中的個人名稱與內網位址；安裝密碼改以受保護檔案產生與保存。

### 相依套件

- Next.js 16.3.8、PyJWT 2.15.0。

## [0.1.0] - 2026-09-30

資料庫移轉目標：**051**。第一個版本。

### 新增

- 匯入文件與連線資料來源；解析、OCR、Markdown 轉換與向量化。
- 文件版本、審核與發布、搜尋、關聯圖譜，以及附來源引用的問答。
- Keycloak OIDC、LDAP 與 Windows AD，搭配專案權限與本機角色。
- 以 Docker Compose 或 Kubernetes 安裝，可使用內建或既有的外部服務。
- 全新資料庫使用 B051 基線；既有資料庫保留 V001–V051 歷史。

[未發佈]: https://github.com/crispkid/Nomosmart/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/crispkid/Nomosmart/releases/tag/v0.5.0
[0.4.2]: https://github.com/crispkid/Nomosmart/releases/tag/v0.4.2
[0.4.1]: https://github.com/crispkid/Nomosmart/releases/tag/v0.4.1
[0.4.0]: https://github.com/crispkid/Nomosmart/releases/tag/v0.4.0
[0.3.0]: https://github.com/crispkid/Nomosmart/releases/tag/v0.3.0
[0.2.5]: https://github.com/crispkid/Nomosmart/releases/tag/v0.2.5
[0.2.4]: https://github.com/crispkid/Nomosmart/releases/tag/v0.2.4
[0.2.3]: https://github.com/crispkid/Nomosmart/releases/tag/v0.2.3
[0.2.2]: https://github.com/crispkid/Nomosmart/releases/tag/v0.2.2
[0.2.1]: https://github.com/crispkid/Nomosmart/releases/tag/v0.2.1
[0.2.0]: https://github.com/crispkid/Nomosmart/releases/tag/v0.2.0
[0.1.2]: https://github.com/crispkid/Nomosmart/releases/tag/v0.1.2
[0.1.1]: https://github.com/crispkid/Nomosmart/releases/tag/v0.1.1
[0.1.0]: https://github.com/crispkid/Nomosmart/releases/tag/v0.1.0
