# Contributing / 参与

Thanks for looking. open-coo is a real company's system that we opened up, so the most valuable contributions are the ones that make it usable by a second company.
谢谢关注。open-coo 是一家公司的真实系统，最有价值的贡献，是让第二家公司也能用起来。

## Good first contributions / 适合上手的事

- **Run the deploy on fresh accounts** and report what broke (`python tools/deploy/deploy.py`, template: "Deploy report").
  用新账号跑一遍一键部署，告诉我们哪一步坏了。
- **Demo fixtures** for pages that are still empty in `node demo/start.mjs`. Open the browser dev tools, see which `/api/...` calls a page makes, and add a key to `demo/fixtures/*.json` following `demo/fixtures/UNIVERSE.md`.
  给演示里还空着的页面补假数据。
- **English translations** of the UI strings or the docs.
  把界面文字或文档翻成英文。
- **Chat adapters** beyond Feishu: DingTalk, WeCom, Slack. The entry point lives in `dsh/runtime/`.
  钉钉、企业微信、Slack 适配。

## Before you open a PR / 提 PR 之前

```bash
# frontend
cd frontend/soai-frontend && npm ci && npx tsc --noEmit
# backend (Python 3.9–3.11)
pip install -r backend/requirements.txt pytest
cd backend && PYTHONPATH=tests python -m pytest tests -q
# assistant (Python 3.12)
pip install -r dsh/requirements.txt -r coo/requirements.txt pytest
python -m pytest coo dsh -q
```

CI runs the same commands.

## Rules that matter here / 这里有几条硬规矩

- **Never commit secrets** (`.env`, keys, tokens). Configuration is read from environment variables or `site_config.json` (only the empty `.example` files are in the repo).
  不提交任何密钥。
- **New tables enable row-level security**, and new SQL files are added to `backend/sql/ORDER.txt`.
  新表必须开行级权限，新 SQL 文件要加进 ORDER.txt。
- **New backend routes go through `backend/auth_gate.py`.** A route is public only if you add it to the public list on purpose.
  新接口默认要身份，公开要明确加白名单。
- **The assistant reads facts from the ERP and writes through prepare → execute → receipt.** Don't give it direct database access. See [docs/lessons.md](docs/lessons.md).
  助手只通过 ERP 接口读写，不直连数据库。

By contributing you agree that your contribution is licensed under the [AGPL-3.0](LICENSE).
