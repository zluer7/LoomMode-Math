# LoomMode-Math 快速开始

使用普通 Windows 用户会话和 PowerShell，准备 Python 3.11 或更高版本。源码获取与受管任务需要 Git。现有构建与安装证据来自 Python 3.13.5。真实运行另需可用的 Codex app-server 和合法登录，具体版本以实际预检为准。

### 确认 Codex 可执行文件

离线检查可跳过本节。启动 Host 前，在普通 Windows PowerShell 会话中检查准备写入本机配置的可执行文件。若有多个安装，选用通过检查且已登录的那一个。

```powershell
Get-Command codex.exe -All | Select-Object Source
$codexExe = (Get-Command codex.exe).Source
& $codexExe --version
& $codexExe app-server --stdio --help
```

本次用 Codex CLI `0.160.1` 验证了启动和关闭。`0.132.0` 会拒绝 `--stdio`，即使静态预检通过也无法启动。若首选版本不兼容，将 `$codexExe` 改为其他已安装版本的绝对路径并重试。将核实的路径、SHA-256 和版本写入启动配置。实际连接以 `serve` 和 `status` 的返回为准。

## 方式一：从 GitHub 源码安装

在你有权使用的普通本地目录克隆仓库，从仓库根目录运行。离线构建需要预先具备 pip、setuptools（至少 68）和 wheel。复现实测结果使用 Python 3.13.5、pip 25.1、setuptools 72.1.0、wheel 0.45.1。若 `$workRoot` 已存在，先改用新的目录名。

```powershell
git clone -c core.autocrlf=false --branch v1.1.0-rc.1 https://github.com/zluer7/LoomMode-Math.git
Set-Location LoomMode-Math
python --version
git --version
python -m pip show setuptools wheel

$workRoot = Join-Path $env:LOCALAPPDATA 'LoomMode-Math-1.1.0-rc.1'
$candidateRoot = Join-Path $workRoot 'candidate'
$evidenceRoot = Join-Path $workRoot 'verification'
python -B tools/agent_test_package.py --source . `
  --specification config/agent_test_package.json --target $candidateRoot `
  --evidence (Join-Path $workRoot 'build-evidence') `
  --archive (Join-Path $workRoot 'LoomMode-Math-1.1.0-rc.1.zip') `
  --source-date-epoch 1798070400
```

`-c core.autocrlf=false` 只用于新检出，保留构建器校验的原始文件字节，包括 `LICENSE`。也可下载 GitHub 的 `Source code (zip)`，解压后进入源码根目录，从 `python --version` 开始。构建器按选定源码清单生成工作包及同名 `.sha256`。工具链及核验方式见 [构建说明](../BUILD.md)。构建完成后，从 [离线安装与核验](#离线安装与核验) 继续。

## 方式二：下载发行包

在 [GitHub Release](https://github.com/zluer7/LoomMode-Math/releases/tag/v1.1.0-rc.1) 的 Assets 下载产品 ZIP、同名 `.zip.sha256` 和交付清单。在下载目录执行 `Get-FileHash -Algorithm SHA256 -LiteralPath <已下载的文件>`，逐个与同一 Release 的校验值比对。校验一致后再解压或安装。

- `LoomMode-Math-1.1.0-rc.1.zip` 是完整工作包，包含 wheel、工具、配置、角色和定向测试。选用 Release Assets 中的这个 ZIP。GitHub 自动生成的 `Source code (zip)` 走源码路线。
- `loommode-2.0.0-py3-none-any.whl` 位于完整工作包内。受管任务使用随包工具和配置。

将 ZIP 解压到新目录，把 `$candidateRoot` 指向含 `MANIFEST.json` 的解压根，并为 `$evidenceRoot` 选择一个独立的新目录。本流程使用 Release 校验文件与包内 `MANIFEST.json`、`SHA256SUMS`，无需历史交接件 `HANDOFF.json`。普通数学委托见 [用户指南](User_Guide_zh.md)。

包内 `MANIFEST.json` 的 `release=false` 表示构建时生成的是待发布的冻结产物，GitHub 发布状态以 Release 页面为准。`runtime_acceptance=false` 表示该构建清单未记录真实项目运行验收，安装和只读预检可以照常进行。保留这些字段原值，才能继续校验原始 ZIP 和清单。

例如，假设当前目录是下载目录，以下两个目标目录均尚未使用，且已核对 ZIP 摘要。

```powershell
$candidateRoot = Join-Path $env:LOCALAPPDATA 'LoomMode-Math-1.1.0-rc.1-package'
$evidenceRoot = Join-Path $env:LOCALAPPDATA 'LoomMode-Math-1.1.0-rc.1-verify'
Expand-Archive -LiteralPath '.\LoomMode-Math-1.1.0-rc.1.zip' -DestinationPath $candidateRoot
```

## 从旧版升级

保留旧安装、旧绑定及正在运行的 Host。在新目录创建独立 venv，安装本发行 ZIP 中的 wheel。新委托用新安装生成绑定。已有研究按合法检查点、当前有效授权与原累计记录接续。开放 Phase 的跨 Host 恢复需要适用的可信交接。 [启动与接续](LoomMode_Math_Phase1_Startup.md)

## 离线安装与核验

使用完整工作包时，先运行包内完整性检查，再设置 `$wheelPath`。

```powershell
python -B "$candidateRoot\tools\agent_test_integrity.py" --directory $candidateRoot
$wheelPath = Join-Path $candidateRoot 'wheels\loommode-2.0.0-py3-none-any.whl'
```

只安装独立 wheel 时，先按上文校验下载文件，将 `$wheelPath` 指向该文件的绝对路径，并为 `$evidenceRoot` 选择一个独立的新目录。随后执行以下命令。ZIP 和 wheel 均需用 Python 环境与以下步骤完成安装，受管运行还需项目配置。

```powershell
python -m venv "$evidenceRoot\venv"
$testPython = Join-Path $evidenceRoot 'venv\Scripts\python.exe'
& $testPython -m pip install --no-index --no-deps $wheelPath
& $testPython -I -B -c "import loommode, importlib.metadata; from loommode.version import __version__; print(loommode.__file__, __version__, importlib.metadata.version('loommode'))"
```

检查每条命令的结果。导入路径应位于新 venv，两个版本值均为 `2.0.0`。完整工作包可运行 `python -B "$candidateRoot\tools\loommode.py" --help` 核对命令入口。需要离线定向测试时，参考 [构建时安装指南第 2 节](Agent_Test_Install.md#2-offline-install-and-tests-no-model) 的 `agent_test_verify.py` 示例。该检查使用合成协议进程。

## 交给 Codex 协助安装

把源码目录，或下载的产品 ZIP 和 `.zip.sha256` 交给 Codex，复制 [INSTALL_WITH_CODEX.txt](../INSTALL_WITH_CODEX.txt) 中的提示词。两种路线都可以用它来完成安装准备。

## 启动第一个数学项目

离线安装成功后，把新目录、冻结题面、交付要求及整体授权交给协调者。在完整工作包根目录执行启动命令，使用上文的 `$testPython` 作为 Python 解释器。以书面证明开始时，依次使用 `loommode_coordinate.py prepare`、`control --op preflight` 和普通 Windows 持久终端中的 `control --op serve`。用另一窗口查询原 Host 并发起自动委托。需要检索及动态后继时，采用新设备组合场景。[普通用户指南](User_Guide_zh.md) · [启动命令](LoomMode_Math_Phase1_Startup.md) · [新设备验证](New_Device_Verification_Guide.md)

可用轻量示例核对安装后的工具操作。

```powershell
& $testPython -B "$candidateRoot/examples/math/progression-margin/check_margin.py"
```

该示例输出精确有理数余量，用于检查引用定理后的有限区间算术。随包的 Lean 奇数和示例及审计用法见 [数学研究指南](Math_Research_Workflow_zh.md)。
