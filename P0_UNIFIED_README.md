# 居盾 P0–P3｜歷史整合與現行入口

2026-10-22 的 v1.2.126 整合紀錄已封存在 [原文件固定 Git 版本](https://github.com/momopuke/judun-deploy/blob/799b5b5e0aa5256d55991e7a11b36b1352860bc7/P0_UNIFIED_README.md) 與 [當時驗收紀錄](validation/v1.2.126-acceptance.json)。其中 Draft、版本、TEST 金流、測試數量與功能狀態僅代表當時，不是現況。

- 現行發布唯一操作指引：[ops/RELEASE_CONTROL.md](ops/RELEASE_CONTROL.md)；即時狀態、唯一候選與阻擋證據：[Issue #22](https://github.com/momopuke/judun-deploy/issues/22)。
- `p0/`：歷史首頁情境入口與瀏覽器驗收 fixture。
- `p1/`：公開來源分類、價格佐證及報告證據候選工具；不能代替伺服器核准紀錄。
- `p2/`：付款完成後導覽契約及公開流程觀察。
- `p3/`：發布、驗簽、隔離測試、回執與回歸工具，兼有歷史 fixture。

現行 unified acceptance 依實際變更範圍測試，並核對原簽章；不部署。歷史測試與現行業務 QA 不可互相代替。私人完整程式、金鑰、客戶資料及私有 QA 原始證據不得公開。
