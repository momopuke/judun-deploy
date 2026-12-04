# 居盾 P3｜發布與驗收工具

2026-10-23 的 v1.2.130 修正、原始 SHA、報告／PDF 實測與當時金流範圍，完整保留在 [原文件固定 Git 版本](https://github.com/momopuke/judun-deploy/blob/799b5b5e0aa5256d55991e7a11b36b1352860bc7/p3/README.md) 及 [當時驗收紀錄](../validation/v1.2.130-acceptance.json)。舊版身分與 TEST 金流不是現行基準。

- 日常操作只依 [唯一現行發布作業](../ops/RELEASE_CONTROL.md)；即時版本、候選、阻擋及回執只依 [Issue #22](https://github.com/momopuke/judun-deploy/issues/22) 與受信實機核對。
- `direct_deploy_publish.py`、`release_pr_gate.py`：原簽章正式發布及受保護 PR。
- `staging_deploy_request.py`、`staging_release.py`：原隔離候選與安裝；`staging_request_readback.py`、`staging_qa_wait.py`：唯讀回讀與等待證據。
- `stage_oidc_client.py`、`release_postcheck.py`、`release_failure_report.py`：原短效 OIDC、雙站複驗及異常回報。

歷史修補與 fixture 不表示現行產品原始碼；完整私有來源、金鑰及私有驗收回執不公開。不得把 CI、候選或唯讀健康檢查當成正式部署或獨立業務 QA。
