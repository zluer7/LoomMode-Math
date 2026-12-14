# LoomMode-Math 第一阶段离线构建

使用 [快速开始的源码构建步骤](docs/QUICK_START.md)。冻结的发布工作包以 GitHub Tag 和外部交付清单为准。已用 Python 3.13.5、pip 25.1、setuptools 72.1.0 和 wheel 0.45.1 构建，工具按本机安装。固定构建纪元 `1797093152`，作用是固定构建时间戳。构建器按 `config/agent_test_package.json` 选择载荷并生成 wheel、文件清单及 ZIP 散列。

包内 `version=2.0.0` 对应底层 Python 包。产品版本为 `v1.0.2-rc.1`。外部交付清单关联源码提交、ZIP 及验收候选。包内 `SHA256SUMS` 覆盖载荷及 `MANIFEST.json`，外部校验覆盖完整 ZIP。
