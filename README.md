# JUDUN signed deployment channel

This repository holds deployment metadata, public verification material, and encrypted release payloads. The original pinned Ed25519/CMS trust root, protected release PR, isolated staging agent, and production pull agent remain the only supported deployment route. Never put private keys, customer data, or reusable owner credentials in this repository.

## 唯一現行發布入口

- 日常發布依 [發布作業](ops/RELEASE_CONTROL.md)；即時版本、阻擋原因、原始回執與交接只看 [Issue #22](https://github.com/momopuke/judun-deploy/issues/22)。
- 一份候選 → 原簽章隔離測試站 → 同候選獨立業務 QA → 原三檔正式簽章 PR → 原代理安裝 → 雙站驗收及至少一分鐘複驗 → 私有完整封存。
- GitHub Actions 使用短效 OIDC 讀取測試站專用健康入口；不配置 Sites owner bypass 或長效測試站登入 token。原金流隔離、安全停止與回退不變。
- 先查真實現況，不重建已驗收候選、不重啟已啟用的基礎服務。CI 綠燈、唯讀健康 PASS、簽章完成或 PR 合併都不是完整業務 QA／上線完成。

歷史版本、早期設定與故障分析保留在 Git 歷史；初始化或維護手冊不是每次發布必做的步驟。
