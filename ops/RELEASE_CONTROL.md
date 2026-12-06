# 居盾｜唯一現行發布作業

本頁是日常發布操作入口；[Issue #22](https://github.com/momopuke/judun-deploy/issues/22) 是即時進度、唯一候選、阻擋原因及驗收證據的主線。不要把本頁、舊版文件或 CI 成功當成即時實機證據。產品合理性與實用性優先，沿用原發布機制，不為維運工具任意升產品版本。

修改前及開 PR 前先核對 #22、最新 main commit 與進行中的 PR 變更範圍；同一阻擋點只保留一個活躍 PR，沿用先行修正及驗收。合併前再次核對確切 head、base 與原 gate，主線移動或平行修正已完成時，停止重複寫入並接續已驗證結果。不增設平行發布流程或人工接棒。只改確切已簽測試站控制資料時，保留 PR 階段原離線測試，合併後不重跑相同測試集；正式三檔純發布及測試站純控制資料合併，依確切事件 diff／第一父節點辨識，只省略不涉及程式變更的離線回歸，原簽章、現場 QA、正式功能檢查與雙站複驗一律照常。混合變更、未知基準、手動診斷保留完整測試。

## 1. 每輪先確認原 Gate 0（沿用有效、同範圍證據）

| 必要條件 | 驗收證據 |
| --- | --- |
| 原受信簽章器 | 原授權環境可實際 CMS／Ed25519 安全自測，公鑰 pin 不變；公鑰存在或舊簽章不算本次可操作。 |
| 原 VPS／部署代理 | 原授權操作通道、目前安裝狀態及可回退基準；Droplet active、HTTP 或單一 CI PASS 不足。 |
| 隔離測試站／獨立 QA | 原隔離程式、資料與測試金流可實際啟動；獨立實機 QA 能執行、傳輸並核對回執。 |
| 原發布保護 | main 的 strict `judun/release-gate`、原 App 身分、無 bypass；確切 PR head 受驗。 |

缺少、過期、候選不一致或不適用的證據一律 HOLD，先修復原阻擋點，不重做已通過且仍有效的關卡，不改信任根，不另建發布器。正常流程不要求站主每次操作 FinalShell。

## 2. 唯一正常流程

1. 工程沿最新私有完整原始碼修正已確認需求，建置唯一候選，核對 ZIP、source tree、artifact、build instance、精確檔數及上一版基準，保存可覆核證據。先通過相關來源與回歸測試。
2. 原受信簽章器簽測試候選清單；以既有 stage 專用公開 CMS 憑證加密。候選 immutable commit 提供 `staging/candidate.json`、`staging/candidate.json.sig.b64` 及 `staging/candidate.cms`；原 installer 核對簽章、CMS/ZIP SHA、基準 snapshot。從已有 Git 寫入權的發布工作區，直接使用含原簽章計畫 `feature-plan.json` 及其簽章的既有 SIGNED_STAGE.zip 執行 `python3 p3/staging_candidate_push.py SIGNED_STAGE.zip --base MAIN_SHA --expected-tree SOURCE_TREE --push --request`，使用原有 Git 寫入及 `GITHUB_TOKEN` 權限，一次傳輸完整 CMS 並直接建立／沿用同一受保護測試站 PR；不必另外手組指標或為計畫開 PR。一般對話若既有整檔傳輸確定失敗，沿用已實測的 ciphertext 分片備援（每片 768000 bytes，`chunk-00` 起連號、末片可短，僅原 `candidate.json`、`candidate.json.sig.b64` 及成對原計畫）。不再複製／替換任何舊版 assembler 的版本、build ID、固定分片數或 CMS digest。從**受保護原 main checkout**執行同一工具 `python3 p3/staging_candidate_push.py CHUNK_DIR --chunks --expected-manifest-sha ORIGINAL_MANIFEST_SHA --base MAIN_SHA --expected-tree SOURCE_TREE --push`；資料目錄只取既有傳輸分支的密文及公開控制資料，不執行該分支程式。工具使用原簽章驗證與原 Git immutable branch 建置／重用規則；原有合法 Git 寫入入口才可推送，原 owner 沿原受保護 PR 送件（不能用自動 token 繞開 gate）。已有可用整檔 Git push 時不使用分片，不為驗證工具重傳正式版本。一般對話的既有傳輸分支組裝，固定取受保護 main 的 `p3/stage-chunk-assembly.template.yml` 原樣複製至該分支 `.github/workflows/judun-stage-assemble.yml`（不在 main 啟用）。單一 `stage/transfer-<ORIGINAL_MANIFEST_SHA>` 分支與 `stage-transfer/request.json`（僅 `base`、`tree`、`manifest_sha` 三個完整雜湊），資料置 `stage-transfer/chunks/`。固定範本僅 original owner、原 repository、精確事件 commit 執行，先唯讀核對 current main 再 checkout 受保護 base，使用原 sender，不執行資料分支程式；只產生或重用候選分支，不會建立或合併正式／測試指標 PR。原 owner 再以原 gate 送件。用輸出的候選 commit 核對原簽章；中斷後用相同參數續接：已傳候選／已開 PR 重用，已選相同候選且計畫一致只回報已送件；main 已改為其他候選則 HOLD，禁止覆蓋。正常只開**一個測試站 PR**：原簽章計畫兩檔放入 `ops/feature-qa-plans/<SOURCE_TREE>.json[.sig.b64]`，同一 commit 改 `ops/staging-request.json` 指向候選完整 40 位 commit。原受保護 gate 從 Git objects 核對原 key、精確計畫/候選身分、CMS SHA 與三檔邊界；不執行候選程式。僅既有已登記的同一計畫可使用 pointer-only 續接，不得覆寫計畫。此步是測試站請求，不是正式發布批准。
3. 原 `judun-staging-pull.timer`（每三分鐘檢查）、原 installer 及隔離快照機制自動拉取、切換或安全恢復。保留原 `judun-staging-isolated.service`、測試資料與 `test_unlock`。同候選已啟用時不重裝；過期基準、已失敗嘗試或切換中斷依原安全停止／恢復處理。取得綁定同候選的兩次健康回執。已經由原簽章正式通道指向的相同候選，在測試指標未變且逐欄身分一致時，不再重跑單獨的 staging 雙讀／QA 觀察器；正式發布仍必須通過原雙站初驗及至少 60 秒後複驗。候選指標變更或未發布者維持原讀回。
4. 獨立品管實測上傳、辨識確認、合理評分、Basic／ProMax 解鎖與付款權益、完整／精華報告與 PDF、Email（以實際驗收範圍為準）、資料遷移及回退。原 native QA 回執必須 PASS，精確檔數及 SHA 核對一致；v1.2.195 起原 feature policy 還要求全部既定專題測項、原簽章計畫及獨立簽章審查（按候選 source tree 綁定），包含 `vendor_markup`、`native_model_trace`、`preview_110`。測試站送件、回執觀察及正式 gate 共用同一原簽章計畫驗證函式，避免重複解析及規則分歧；若使用 V2 計畫，僅接受原簽章明定的模型路由及功能範圍。證據 READY 不等於獨立批准。品管一次接收綁定同候選的現行索引、原始回執、各項證據 SHA、必要 PDF 聯絡表及疑義頁原圖的可直接讀取私人檔案引用；先確認 reviewer 可讀再交棒。不要先傳僅有 SHA 的摘要、再補圖、再重做裁決，也不重複封存相同原始 ZIP。QA 回執觀察器單次總等待上限 300 秒（含前置查驗及阻塞傳輸，正常每 30 秒觀察）；逾時立即 HOLD 並走原失敗回執／根因診斷，不能延長等待或自動重播業務 QA。此上限不是取消已授權執行中的業務測試，也不縮短原至少 60 秒的兩次驗證、已簽功能測試時限或獨立批准門檻。 若原觀察已結束且同候選回執後到，使用同一既有 `verify-v1286-live.yml` 的明確 `workflow_dispatch` 參數 `qa_candidate_commit`（完整 40 位目前測試 commit），只走原唯讀 staging/QA 證據路徑，不重跑正式 smoke／雙站／離線回歸；先確認原觀察不在途、回執已就緒及目前指標一致。此明確唯讀模式不取消正式驗證、無新排程、不重播業務、不開 PR、不批准發布；空參數維持原完整手動驗證。原加密 Feature QA 傳輸成功事件（原工作流程 ID 438849515）自動喚醒同一唯讀續接入口；只在受保護 main 執行原簽章／精確候選／計畫／在途與已完成證據核對，不執行傳輸分支程式或取得主機權限。原觀察仍在途時最多 120 秒 GitHub 狀態等待（不增加 VPS 輪詢）；逾限或傳輸喚醒失敗由原 #22 失敗回執通報。若原觀察已完成或候選已發布則略過。一般對話備援僅由原 owner 在 Issue #22 留言 `JUDUN_QA_RESUME <完整40位目前候選commit>`，同樣沿原入口；先核對新證據且無在途任務，送出一次並讀回 run，不盲重送。新事件僅是喚醒提示，不是獨立 QA 批准。
5. 獨立 QA 通過後，由原私有簽章器產生正式三檔：`channel/stable.json`、`channel/stable.json.sig.b64`、新唯一 CMS payload。正式清單綁定 source tree、檔數及私有 QA 回執原始 SHA256。原六檔已簽私有 ZIP 可直接交原 sender：`python3 p3/direct_deploy_publish.py --signed-package SIGNED_RELEASE.zip --package-sha ZIP_SHA256 --public-key keys/release_signing_public.pem --expected-base-artifact BASE_ARTIFACT --expected-source-tree-sha256 BASE_TREE --publish`。不需人工拆檔；完整 ZIP SHA、固定六檔集合、原正式清單簽章、CMS、私有驗收回執及獨立 review 簽章/身分先核對。`--check-package` 可唯讀離線檢查，不代表 live QA 或可發布。正式送件前仍須原獨立 review 兩檔已在受保護 main、精確比對原簽章計畫及 review；未登記時原 `--publish` 仍 HOLD；若需要連續送件，改用同一六檔 ZIP 的 `--submit` 入口。只有 review 兩檔均不存在且原簽章、原 plan、受保護 main 與當前 signed staging 候選完全一致，才建立／重用唯一兩檔 review PR（回報 REVIEW_PR_OPEN_NOT_RELEASE_APPROVAL，不簽章、不合併、不送正式 CMS）；原保護 gate 通過並正常合併後再執行相同 `--submit`，自動接續原正式三檔 PR。部分登記、內容不符、舊 PR 關閉或 main 漂移均 HOLD；不得覆蓋、強制推送或盲重送。完整流程仍保留兩個獨立 PR，不代替獨立裁決，不將私有 acceptance 上傳 Git、不改正式三檔邊界。原 owner 的既有授權發布工作區可在相同 `--submit` 指令加 `--advance`，僅限原 owner token（不在 Actions 使用）、原 main no-bypass 保護 ruleset 與原 gate App 不變；每階段核對精確 PR owner/repo/head/base、完整兩檔或三檔 blob、原 gate workflow 的成功狀態，再核對目前 signed stage 身分，正式階段再核對原審查及計畫，使用原受保護 merge API 的 exact head SHA 合併。每關卡至多120秒 GitHub 狀態觀察（非業務QA或全程網路硬限），失敗、逾時、主線漂移或回應不明立即 HOLD，不盲重送、不重跑關卡。審查合併後同一指令直接接續正式三檔；成功僅代表 PR 已合併，原部署、雙站>=60秒複驗及封存仍由原機制驗收。預設 `--submit` 和 `--publish` 不自動合併；不修改全域 auto-merge 設定、不新增權限或金鑰。原 `p3/direct_deploy_publish.py --publish --candidate-acceptance PATH` 核對原正式基準、包及回執後開 PR；開 PR 不等於批准部署。 同一命令中斷重試時，若 main 已合併完全相同的原簽章、清單及 CMS，先唯讀核對同一穩定 commit 的三檔精確 Git blob，不再檢查過期的舊 live 基準、不重傳或再開 PR；結果只代表已合併送件，不代表實機驗收。新送件在 Git 寫入前只做一次原正式基準查核。
6. 原 `judun/release-gate` 只執行受信 base 程式，核對確切 head、三檔、原 pin／簽章／CMS SHA、正式基準與原短效 OIDC 所讀的同候選測試站、native QA 及適用的 feature 審查。OIDC 唯讀請求發生 429/502/503/504 時僅允許一次短暫重試（尊重有界 Retry-After）；只記錄階段及 HTTP 狀態，不輸出 URL 或憑證，認證拒絕、身分或 QA 不符仍立即 HOLD。全部通過才合併；原 `judun-autodeploy.timer` 安裝正式站，原回退不變。
7. 原 `.github/workflows/verify-v1286-live.yml` 核對正式簽章、build/deep/ready 一次，將同一已驗證身分交給既有首頁、公司、報告、隱私 smoke；基本與完整 scope 共用首頁及保護路由回應，完整 scope 保留較嚴格的 401 條件，最後只讀一次精確身分與郵件可用狀態；`probe-live.yml` 僅保留明確手動唯讀診斷，不再與正式驗證並行重複等待。正式與測試站身分、source tree、精確檔數、零差異、就緒完全符合清單，各自金流為 `ecpay_live`／`test_unlock`。原 `postrelease-dual-site-recheck` 初驗後等 65 秒再驗；`p3/release_postcheck.py` 只在兩次結果一致且至少間隔 60 秒時產生最終雙站證據。唯讀 smoke 不替代獨立業務 QA。
8. 總管核對所有實際回執，將完整可解壓私有來源、候選與發布包、獨立 QA／雙站複驗／必要回退證據封存，Issue #22 回寫確切版本、SHA、結果及唯一下一步。只有完整通過才可宣告本版上線；正常發布與可安全恢復異常均實測、無需人工操作才可宣告全自動機制達標。

## 3. 固定安全邊界

- GitHub 使用 `p3/stage_oidc_client.py` 的每次工作短效 OIDC，既有 gateway 只接受原受信工作流及三條健康 GET；不使用 Sites owner bypass、長效 stage token 或將原私鑰交給 CI。不得公開客戶資料、付款紀錄、私有 QA 內容。
- 正式 release PR 僅三檔；維運 PR 不混入 signed release surface。原 Ed25519、CMS 兩站收件私鑰、VPS 代理、獨立裁決與資料保護均不替換。
- 私有正式 QA JSON schema：`judun-candidate-acceptance-v1`。包含 `release_id`、`base_artifact_id`、`target_artifact_id`、`target_build_instance_id`、`payload_sha256`、`source_tree_sha256`、`managed_file_count`，以及 `checks` 中 `isolated_startup`、`quote_scoring`、`basic_to_promax`、`report_pdf`、`rollback_after_migration` 各自的實測 `status: pass` 與非空 `evidence`。簽章前計算原始回執 SHA；原私有原始證據隨包保留。
- 受信初始化只在必要時使用：[既有代理](AUTOMATION_BRIDGE.md)、[測試站隔離](JUDUN_STAGING_ISOLATION.md)、[OIDC gateway](JUDUN_STAGE_OIDC_GATEWAY.md)。這些早期啟用手冊的版本與初始狀態是歷史；不能不經現況核對直接重跑 bootstrap、覆蓋設定、重設 token 或切換版本。

## 4. 失敗／恢復（僅實際異常啟動）

- HOLD：保留精確候選、失敗 run、非秘密回執、原日誌及根因；原 `report-failed-release` 將相關失敗事件寫回 #22。CI 不具 VPS、簽章或回退權限；不得假造恢復。
- 同一異常先查原因，再以最小修正與反例測試消除，保留已通過結果。未知或不可安全恢復時停止正式發布並告警，不無限重試。
- 既有代理負責原安全回退；驗證原 snapshot／資料遷移兼容性及回退後身分、完整性與就緒。不得因測試站異常擅自回退正常正式站。
- `SOURCE_READY` → `GATE0_PASS` → `QA_PASS` → `SIGNED` → `DEPLOYED` → `LIVE_VERIFIED` 是證據狀態，不是要求人工逐段接棒。發布後 30 天 Actions 留存不是永久封存；原私有完整程式與驗收證據仍須封存。

歷史 RCA、被 OIDC 取代的早期權限設計與初始化細節保存在 [原文件固定 Git 版本](https://github.com/momopuke/judun-deploy/blob/c6d6ac90b35af1a4e358156e43a666ba77f13f3d/ops/RELEASE_CONTROL.md)。本頁不再重複過時的登入設定或發布指令。
