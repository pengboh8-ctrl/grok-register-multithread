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

一个用于集中管理注册流程、代理订阅、邮箱取件、账号状态、导出和运行日志的 Web 控制台。此仓库是脱敏后的开源源码包，只包含程序源码、示例配置和文档，不包含任何运行账号、邮箱池、代理池、服务器地址、密钥、token、日志或数据库。

## 功能

- Web 控制台: 任务启动、并发控制、日志查看、账号池展示。
- 代理配置: 支持本地 Clash / mihomo API 与订阅信息。
- 邮箱适配: 提供邮箱取件抽象层，具体凭据通过本地配置填写。
- 账号导出: 支持不同导出格式，开源包不包含实际账号数据。
- 运行日志: 前端实时展示任务状态，日志文件默认应写入本地 data 目录。

## 快速开始

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp config.example.json config.json
python panel/app.py
```

Windows 可参考 `start.bat`，Linux 可参考 `start.sh`。

## 配置

复制 `config.example.json` 为 `config.json` 后再填写真实配置。不要把 `config.json`、邮箱池、代理池、token、账号导出文件提交到仓库。

## 开源包说明

本包已排除以下内容:

- `data/`
- `accounts_*`
- `sso_*`
- `token.json`
- `console/`
- `sub/`
- `txt/`
- `.venv/`
- `*.log`
- `*.db`
- `*.bak*`

## 安全提交前检查

```bash
python scripts/scan_secrets.py
```

如果扫描发现真实邮箱、公网 IP、代理地址、私有域名、API key、token 或密码，请先处理后再发布。

## License

MIT
