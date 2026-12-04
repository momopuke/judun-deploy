# 居盾｜既有代理一次性初始化（非日常發布）

本頁保留 2026-11-22 的初始化證據及原安全操作條件；舊版本、NEXUS 狀態與當時 HOLD 均不是現況。已啟用的原代理不得重跑 bootstrap。日常發布、完整驗收與異常恢復只依 [RELEASE_CONTROL.md](RELEASE_CONTROL.md)，現況以 [Issue #22](https://github.com/momopuke/judun-deploy/issues/22) 為準。

## 2026-11-22 公開憑證驗證與簽章器交棒

使用者 VPS 一次性 bootstrap 原始回報：`bridge=READY`、12/12 PASS，`STAGE_REQUEST=NONE`，`FULL_RELEASE_GATE0=NOT_VERIFIED`。站台本機生成的 **CMS 收件公開憑證** 已按原始 PEM 位元組重新計算 SHA256：

- 只含**公開憑證**：`ops/staging_recipient_public.pem`
- PEM SHA256：`8af33e638d5ba58efa24c192fb11e46f24ef7b2a5125460c2a63d5b668a2833e`
- X.509 Subject：`CN=Judun Staging CMS Recipient`
- 有效期：2026-11-22 09:59:07 UTC 至 2029-02-24 09:59:07 UTC
- 本輪加入準確 SHA 鎖定；若 VPS 本機憑證與此公開 PEM 不符，原一鍵啟用器及 bridge 必須拒絕，絕不靜默轉換加密接收對象。
- **嚴禁**把 `/etc/judun-staging-pull/recipient-key.pem` 任何私鑰上傳、傳入 AI 或放進公開 repo。
- 原受信任**私有簽章器**須用此**公開** PEM 對相同候選 ZIP 執行 CMS 加密，繼續用原 Ed25519 signing key 真正簽 `staging/candidate.json`；只有該簽章的 immutable commit 才能由 staging agent 接收。本動作不表示已取得原 signer 金鑰／權限。
- 獨立 QA 與簽章器可用已核對的公開 cert；正式站與 private signer 設定、正式客戶資料、v190 候選來源 SHA 不得因此改動。

# 居盾現有簽章代理：GitHub 受保護發布請求

> 本操作**不是** v1.2.190 上線。部署 Gate0、獨立 QA、原 CMS+Ed25519 signer、正式站發布、回退仍全部照原 `ops/RELEASE_CONTROL.md`。任何失敗都拒絕發布。

## 2026-11-22 VPS 原始探測

- production `judun-autodeploy.timer` enabled/active PASS
- isolated staging service/marker PASS，既有 stage agent/manager PASS，原 Ed25519 公鑰固定 PASS
- NEXUS token/授權 FAIL；staging CMS recipient pair FAIL；stage pull timer disabled/inactive
- `bridge=BLOCKED`，`full_release_gate0=NOT_VERIFIED`
- 決策：NEXUS connector 不提供 staging request 寫入，不另建第二套機制；只把既有 `p3/staging_deploy_request.py` 的**請求指標**改為受保護 GitHub `main/ops/staging-request.json`，其餘候選的 CMS 加密／Ed25519 驗簽／SHA256／基準校驗／stage rollback 均不變。
- 原 `main` 的 release gate 僅對 `channel/`、`keys/`、`releases/` 強制已簽三檔；`ops/staging-request.json` 是「候選請求」不是正式 release channel。需要受保護 PR 才修改，且候選本身必須由原簽章器簽署。

## 一次性初始化（原 VPS root，**無需每版重作**）

在已核對 SHA 的固定 Git commit 檔案集內運行：

```sh
bash ops/bootstrap_staging_github_pull.sh --check-only
bash ops/bootstrap_staging_github_pull.sh --enable
python3 -I -B ops/automation_bridge.py --json
```

- 僅接受 root、stage already isolated 且正在運行、釘死的 Ed25519 公鑰；比對既有 stage agent 的 Git blob ID。任何陌生版本不覆蓋。
- 若 stage **專用** CMS 收件憑證與私鑰都不存在，可在 VPS 當地**只建立一次**；私鑰權限 0600，不上傳 GitHub；自測真 CMS 加密→解密，公開證書 fingerprint 可交既有 authorized signer 做加密。不是簽章器私鑰，不改正式金流。
- 僅在受保護 main 目前 `ops/staging-request.json` 嚴格等於 `{"candidate_commit":null}` 才啟用 timer，避免初始化時立即套用任何候選。
- 舊 staging agent 若恰好是原 main `10222d8a...`，留 root-only 備份後以新版覆蓋；未知 SHA 嚴格 STOP。這是**唯一一次** agent 升級，不影響正式應用服務。
- 最後確認 `judun-staging-pull.timer` enabled/active，並用原代理的 `request_commit(fetch)` 真讀回 no_request。
- `ops/automation_bridge.py` 12 項檢查不再需要 NEXUS token；仍只判斷**必要前置**，不能將 bridge READY 當作完整發布能力。

## 後續發布

後續 Gate、完整業務 QA、原簽章、雙站複驗、回退及正常／異常全自動實測依 [唯一現行發布作業](RELEASE_CONTROL.md)。不在本初始化手冊重列發布步驟或判定現況。完整歷史條件（含早期演練要求）保留於 [原文件固定 Git 版本](https://github.com/momopuke/judun-deploy/blob/799b5b5e0aa5256d55991e7a11b36b1352860bc7/ops/AUTOMATION_BRIDGE.md)。
