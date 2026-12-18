# CLAUDE.md — AstrBot 打印插件开发规范

## 项目结构

```
print/
├── printer/
│   └── astrbot_plugin_printer/   # AstrBot 插件源码
│       ├── main.py               # 插件主逻辑
│       ├── config.py             # 配置数据类
│       ├── cache_manager.py      # 缓存管理
│       ├── print_service.py      # 本地 CUPS 打印（lp/lpstat）
│       ├── resource_resolver.py  # QQ/微信资源解析与本地化
│       ├── verification.py       # 验证码管理
│       ├── metadata.yaml         # 插件元数据（name/version/platforms）
│       ├── _conf_schema.json     # 配置 schema（AstrBot 管理面板用）
│       └── requirements.txt      # Python 依赖
├── print-server/                 # 旧版 Node 后端（插件已直连本地 CUPS，不再依赖）
└── astrbot_plugin_printer.zip    # 打包产物（自动维护）
```

## 插件打包规则

AstrBot 插件以 zip 分发。**每次修改 `printer/astrbot_plugin_printer/` 下的代码后，自动重新打包：**

```bash
# 从 printer/ 目录打包，排除 __pycache__，使用正斜杠保证 Linux 兼容
cd printer && python -c "
import zipfile, os
zip_path = '../astrbot_plugin_printer.zip'
src_dir = 'astrbot_plugin_printer'
if os.path.exists(zip_path): os.remove(zip_path)
with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = [d for d in dirs if d != '__pycache__']
        for f in files:
            fp = os.path.join(root, f)
            zf.write(fp, fp.replace(os.sep, '/'))
"
```

## Git 管理规则

1. **插件代码改动后**：自动 `git add printer/astrbot_plugin_printer/` 并生成语义化 commit message
2. **打包产物 `astrbot_plugin_printer.zip`**：被 `.gitignore` 忽略，不纳入版本管理（可从源码随时重新生成）
3. **Commit 格式**：`feat: / fix: / refactor: / docs: / chore:` 前缀 + 简要中文描述
4. **不要自动 push**，除非明确要求

## 平台兼容性注意

- **aiocqhttp (QQ)**：sender_id 是纯数字（如 `123456789`）
- **weixin_oc (微信)**：sender_id 是 OpenID 格式（如 `o9cq...@im.wechat`）
- 权限匹配使用 `_normalize_id()` 自动去平台后缀，配置里填短格式即可

## 代码风格

- 中文注释和日志
- 配置变更需同步更新 `_conf_schema.json`（AstrBot 管理面板读取此文件）
- 新增/修改配置字段时更新 `config.py` 的 `PrinterConfig` 和 `from_dict()`
