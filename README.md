# Grok Register Multithread

> 置顶信息
>
> 生图站: https://vip.yman.cc/
>
> 中转站: https://yman.cc/
>
> QQ 群: 750912289
>
> QQ 号: 79540457

Grok Register Multithread 是一个面向批量注册流程管理的 Web 控制台。项目提供代理订阅管理、邮箱取件适配、注册任务调度、账号池状态展示、日志追踪、导出与后续转换推送等能力。

本仓库是脱敏后的开源源码包，只包含程序源码、示例配置和文档，不包含任何真实运行账号、邮箱池、代理池、服务器地址、密钥、token、日志、数据库或导出文件。

## Screenshots

### 概览面板

![Overview](docs/screenshots/overview.svg)

### 注册引擎

![Register Engine](docs/screenshots/register-engine.svg)

### 账号池

![Account Pool](docs/screenshots/account-pool.svg)

### 系统设置

![System Settings](docs/screenshots/system-settings.svg)

## 核心功能

### 任务控制台

- 支持 Web 控制台启动、停止和观察任务状态。
- 支持注册轮数、并发数、注册路径和运行模式配置。
- 支持运行日志实时展示，便于排查邮箱、代理、验证码、转换和推送阶段的问题。
- 支持将注册引擎和日志区域集中展示，降低操作时页面切换成本。

### 代理订阅与节点管理

- 支持 Clash / mihomo 本地 API。
- 支持订阅链接加载、节点刷新、节点切换、延迟检测和出口 IP 探测。
- 支持内置 mihomo 模式，也可以对接已有本机代理。
- 示例配置只保留占位地址，真实订阅链接和密钥需要在本地配置中填写。

### 邮箱取件适配

- 提供邮箱抽象层，方便接入不同邮箱来源。
- 支持邮箱可用性检测、邮件读取和验证码提取流程。
- 支持按邮箱类型做差异化处理，例如 API 型邮箱、Microsoft OAuth 邮箱、iCloud IMAP 邮箱等。
- 开源包不包含真实邮箱池和邮箱凭据。

### 账号池与导出

- 支持账号状态展示，包括成功、失败、未出库、已出库、转换状态、推送状态等。
- 支持分页、搜索、筛选和单账号日志查看。
- 支持按数量导出，避免重复导出已出库账号。
- 支持多种导出格式，具体格式可按业务需要扩展。

### 转换与推送

- 支持注册成功后的后续处理流程。
- 支持将账号转换为目标系统需要的结构化格式。
- 支持配置目标服务 URL、管理员账号和管理员密码后进行自动推送。
- 推送配置在 `config.json` 中填写，开源包只提供 `config.example.json`。

### 安全与脱敏

- `.gitignore` 默认排除运行数据、账号导出、token、日志、数据库和本地配置。
- 仓库内置 `scripts/scan_secrets.py`，提交前可扫描邮箱、公网 IP、真实域名、代理地址和硬编码密钥。
- 本开源包已经移除 `data/`、`console/`、`sub/`、`txt/`、`.venv/`、`token.json`、账号导出文件和运行日志。

## 目录结构

```text
.
├── panel/
│   ├── app.py              # Web 控制台主入口
│   ├── concurrency.py      # 并发控制辅助逻辑
│   └── pagination.py       # 分页辅助逻辑
├── lib/
│   ├── base_mailbox.py     # 邮箱基础抽象与适配逻辑
│   ├── mail_providers.py   # 邮箱来源适配
│   ├── mailbox_core.py     # 邮件读取与验证码提取核心逻辑
│   ├── clash_manager.py    # Clash / mihomo 管理逻辑
│   ├── proxy_utils.py      # 代理解析与出口检测
│   ├── sso2cpa_core.py     # 账号转换辅助逻辑
│   └── luckmail/           # 邮箱供应商客户端封装
├── docs/
│   ├── screenshots/        # 脱敏示意截图
│   └── RELEASE_NOTES_*.md  # 版本说明
├── scripts/
│   └── scan_secrets.py     # 本地脱敏扫描工具
├── config.example.json     # 示例配置
├── start.sh                # Linux 启动示例
├── start.bat               # Windows 启动示例
└── requirements.txt
```

## 快速开始

### Linux / macOS

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp config.example.json config.json
python panel/app.py
```

### Windows

```bat
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy config.example.json config.json
python panel\app.py
```

也可以参考 `start.bat` 和 `start.sh`，根据自己的目录结构调整路径。

## 配置说明

复制 `config.example.json` 为 `config.json` 后再填写真实配置。

| 配置区域 | 说明 |
| --- | --- |
| `host` / `port` | Web 控制台监听地址与端口 |
| `admin_password` | 控制台登录密码，必须本地设置 |
| `proxy.subscription_url` | 代理订阅地址，开源包中仅为示例 |
| `proxy.clash_api` | Clash / mihomo API 地址 |
| `proxy.clash_secret` | Clash API Secret，如未设置可留空 |
| `mail` | 邮箱来源配置，例如 API、OAuth、IMAP |
| `captcha` | 验证码服务配置，例如 CapMonster |
| `push` | 账号转换后推送到目标系统的配置 |

不要提交以下文件:

- `config.json`
- `.env`
- `token.json`
- 邮箱池
- 代理池
- 账号导出文件
- 运行日志
- 数据库文件

## 脱敏检查

提交或发布前运行:

```bash
python scripts/scan_secrets.py
```

如果发现真实邮箱、公网 IP、真实代理地址、私有域名、API key、token 或密码，请先处理后再发布。

## 常见问题

### 为什么仓库里没有 data 目录？

`data/` 是运行时目录，通常包含账号池、邮箱池、代理缓存、日志、转换结果和导出文件。为了避免泄露，开源包不会包含这些内容。

### 为什么 `config.example.json` 不能直接使用？

示例配置只用于说明结构。真实服务地址、代理订阅、邮箱凭据、验证码服务 key 和推送目标都需要在本地 `config.json` 中填写。

### 可以接入其他邮箱吗？

可以。建议在 `lib/base_mailbox.py` 和 `lib/mail_providers.py` 中新增 provider，统一实现检测、取件、验证码解析等接口。

### 可以接入其他目标系统推送吗？

可以。推送逻辑应读取本地配置，不要把目标服务账号密码硬编码进源码。

## License

MIT
