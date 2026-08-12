# Grok Register · 服务器版（Server Edition）

本压缩包为 **服务器发行版**，在上游功能基础上增加：

- **内置 mihomo**（`bin/mihomo`），面板可填 **订阅链接** 并更新节点
- 节点测延迟 / 切换 / 出口探测
- **仅 Camoufox 无头**浏览器（适合无桌面的 Linux 服务器；不提供 Chromium 有头）

## 与本地版差异

| 项 | 服务器版（本包） | 本地 Windows 版 |
|----|------------------|-----------------|
| 订阅链接 | 面板内填写并更新 | 在本机 Clash 客户端管理 |
| mihomo | 内置 `bin/mihomo` | 使用本机 Clash Verge 等 |
| 浏览器 | **仅无头 Camoufox** | Chromium 有头 / Camoufox 可选 |
| 入口 | `start.sh`（Linux） | `start.bat` |

## 环境要求

- Linux x86_64，Python 3.10+
- 出网（拉依赖、访问 xAI / 邮箱 API / 订阅）
- 无需图形界面（DISPLAY）

## 快速开始

```bash
unzip grok-register-server-*.zip
cd grok-register-server
chmod +x start.sh bin/mihomo
./start.sh
```

浏览器打开：`https://example.com `0.0.0.0:8787`）

1. **邮箱服务**：配置你的邮箱源并保存  
2. **Clash 代理 / 订阅**：粘贴订阅 URL → **更新订阅** → **测延迟** → 选日本节点  
3. **开始注册**（固定 Camoufox 无头）

## 配置

首次运行会从 `config.example.json` 生成 `config.json`（**勿把含密钥的 config.json 发到公开处**）。

相关字段：

- `clash_subscription`：订阅链接  
- `clash_mixed_port`：默认 `7897`  
- `use_embedded_clash`：`true`  
- `browser_engine`：固定 `camoufox`

## 目录说明

```
bin/mihomo           内置内核
lib/clash_manager.py 订阅与节点控制
panel/app.py         Web 面板（含订阅 UI）
data/clash/          mihomo 运行时（自动生成）
data/cpa/            CPA 产出
```

## 注意

- 订阅链接、邮箱 Token 只保存在本机 `config.json`  
- 出站 IP 探测若 429 可忽略，不影响注册  
- 日本节点通常更稳  

## 版本

基于 grok-register-win v2.0.0 UI，服务器增强：订阅 + 内置 mihomo + 仅无头。
