# AstrBot 插件开发指南 🌠

---

## 目录

- [简介](#简介)
- [环境准备](#环境准备)
  - [获取插件模板](#获取插件模板)
  - [克隆项目到本地](#克隆项目到本地)
  - [设置插件 Logo](#设置插件-logo)
  - [插件元数据配置](#插件元数据配置)
- [最小实例](#最小实例)
- [开发原则](#开发原则)
- [消息事件监听](#消息事件监听)
  - [指令注册](#指令注册)
  - [带参指令](#带参指令)
  - [指令组](#指令组)
  - [事件类型过滤](#事件类型过滤)
  - [事件钩子](#事件钩子)
- [消息链](#消息链)
- [AI/LLM 接口](#ai-llm-接口)
  - [获取当前会话的聊天模型 ID](#获取当前会话的聊天模型-id)
  - [调用大语言模型](#调用大语言模型)
  - [定义工具](#定义工具)
  - [注册工具](#注册工具)
  - [调用 Agent](#调用-agent)
- [会话管理器](#会话管理器)
- [Persona 管理器](#persona-管理器)
- [插件国际化](#插件国际化)

---

## 简介 

欢迎来到 AstrBot 插件开发指南！本章节将引导您如何开发 AstrBot 插件。在开始之前，希望您具备以下基础知识：

1. 有一定的 Python 编程经验
2. 有一定的 Git、GitHub 使用经验

欢迎加入开发者专用 QQ 群: `975206796`

---

## 环境准备 

### 获取插件模板 

1. 打开 AstrBot 插件模板: [helloworld](https://github.com/Soulter/helloworld)
2. 点击右上角的 `Use this template`
3. 然后点击 `Create new repository`
4. 在 `Repository name` 处填写您的插件名，格式要求：
   - 推荐以 `astrbot_plugin_` 开头
   - 不能包含空格
   - 保持全部字母小写
   - 尽量简短
5. 点击右下角的 `Create repository`

### 克隆项目到本地 

```bash
git clone https://github.com/AstrBotDevs/AstrBot
mkdir -p AstrBot/data/plugins
cd AstrBot/data/plugins
git clone 插件仓库地址
```

使用 VSCode 打开 AstrBot 项目，找到 `data/plugins/<你的插件名字>` 目录。

### 设置插件 Logo（可选） 

可以在插件目录下添加 `logo.png` 文件作为插件的 Logo。请保持长宽比为 1:1，推荐尺寸为 256x256。

### 插件元数据配置 

更新 `metadata.yaml` 文件，填写插件的元数据信息：

```yaml
name: astrbot_plugin_your_plugin
desc: 插件描述
author: 作者名
version: 1.0.0
repo: https://github.com/your/repo
display_name: 插件展示名（可选）
short_desc: 一句话介绍你的插件（可选）
support_platforms:
  - telegram
  - discord
astrbot_version: ">=4.16,<5"
```

**支持的平台适配器**：
- `aiocqhttp`、`qq_official`、`qq_official_webhook`
- `telegram`、`wecom`、`wecom_ai_bot`
- `lark`、`dingtalk`、`discord`
- `slack`、`kook`、`vocechat`
- `weixin_official_account`、`weixin_oc`、`satori`
- `misskey`、`line`、`matrix`、`mattermost`

---

## 最小实例 

插件模板中的 `main.py` 是一个最小的插件实例：

```python
from astrbot.api.event import filter, AstrMessageEvent, MessageEventResult
from astrbot.api.star import Context, Star, register
from astrbot.api import logger

@register("helloworld", "author", "一个简单的 Hello World 插件", "1.0.0", "repo url")
class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)

    @filter.command("helloworld")
    async def helloworld(self, event: AstrMessageEvent):
        '''这是一个 hello world 指令'''
        user_name = event.get_sender_name()
        message_str = event.message_str
        logger.info("触发hello world指令!")
        yield event.plain_result(f"Hello, {user_name}!")

    async def terminate(self):
        '''可选择实现 terminate 函数，当插件被卸载/停用时会调用'''
        pass
```

**关键说明**：
- 插件需要继承 `Star` 类
- `Context` 类用于插件与 AstrBot Core 交互
- Handler 必须在插件类中注册，前两个参数必须为 `self` 和 `event`
- 插件类所在的文件名必须命名为 `main.py`

---

## 开发原则 

开发插件请遵守以下原则：

1. **功能需经过测试**
2. **需包含良好的注释**
3. **持久化数据请存储于 `data` 目录下**，而非插件自身目录
4. **良好的错误处理机制**，不要让插件因一个错误而崩溃
5. **使用 [ruff](https://docs.astral.sh/ruff/) 工具格式化代码**
6. **不要使用 `requests` 库**，可以使用 `aiohttp`, `httpx` 等异步库
7. **优先提交 PR 到原插件**，除非原插件作者已经停止维护

---

## 消息事件监听 

### 指令注册 

```python
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.star import Context, Star

class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)

    @filter.command("helloworld")
    async def helloworld(self, event: AstrMessageEvent):
        '''这是 hello world 指令'''
        user_name = event.get_sender_name()
        yield event.plain_result(f"Hello, {user_name}!")
```

### 带参指令 

AstrBot 会自动解析指令的参数：

```python
@filter.command("echo")
async def echo(self, event: AstrMessageEvent, message: str):
    yield event.plain_result(f"你发了: {message}")

@filter.command("add")
async def add(self, event: AstrMessageEvent, a: int, b: int):
    # /add 1 2 -> 结果是: 3
    yield event.plain_result(f"结果是: {a + b}")
```

### 指令组 

指令组可以帮助组织指令：

```python
@filter.command_group("math")
def math(self):
    pass

@math.command("add")
async def add(self, event: AstrMessageEvent, a: int, b: int):
    # /math add 1 2 -> 结果是: 3
    yield event.plain_result(f"结果是: {a + b}")

@math.command("sub")
async def sub(self, event: AstrMessageEvent, a: int, b: int):
    # /math sub 1 2 -> 结果是: -1
    yield event.plain_result(f"结果是: {a - b}")
```

### 事件类型过滤 

#### 接收所有事件
```python
@filter.event_message_type(filter.EventMessageType.ALL)
async def on_all_message(self, event: AstrMessageEvent):
    yield event.plain_result("收到了一条消息。")
```

#### 群聊和私聊
```python
@filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
async def on_private_message(self, event: AstrMessageEvent):
    yield event.plain_result("收到了一条私聊消息。")
```

#### 消息平台
```python
@filter.platform_adapter_type(filter.PlatformAdapterType.AIOCQHTTP | filter.PlatformAdapterType.QQOFFICIAL)
async def on_aiocqhttp(self, event: AstrMessageEvent):
    yield event.plain_result("收到了一条信息")
```

#### 管理员指令
```python
@filter.permission_type(filter.PermissionType.ADMIN)
@filter.command("test")
async def test(self, event: AstrMessageEvent):
    pass
```

### 事件钩子 

#### Bot 初始化完成时
```python
@filter.on_astrbot_loaded()
async def on_astrbot_loaded(self):
    print("AstrBot 初始化完成")
```

#### LLM 请求时
```python
from astrbot.api.provider import ProviderRequest

@filter.on_llm_request()
async def my_custom_hook_1(self, event: AstrMessageEvent, req: ProviderRequest):
    # 可以对请求进行修改
    pass
```

---

## 消息链 

消息链描述一个消息的结构，是一个有序列表，列表中每一个元素称为消息段。

```python
import astrbot.api.message_components as Comp

# 构造消息链
message_chain = [
    Comp.Plain(text="Hello"),
    Comp.At(qq=123456),
    Comp.Image(file="https://example.com/image.jpg")
]
```

**常用消息类型**：

| 类型 | 说明 |
|---|---|
| `Plain` | 文本消息 |
| `Face` | QQ 表情 |
| `Record` | 语音 |
| `Video` | 视频 |
| `At` | At 消息发送者 |
| `Music` | 音乐 |
| `Image` | 图片 |
| `Reply` | 回复消息 |
| `Forward` | 转发消息 |
| `Poke` | 戳一戳 |

---

## AI/LLM 接口 

### 获取当前会话的聊天模型 ID 

```python
umo = event.unified_msg_origin
provider_id = await self.context.get_current_chat_provider_id(umo=umo)
```

### 调用大语言模型 

```python
llm_resp = await self.context.llm_generate(
    chat_provider_id=provider_id,
    prompt="Hello, world!",
)
print(llm_resp.completion_text)
```

### 定义工具 

```python
from pydantic import Field
from pydantic.dataclasses import dataclass
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import FunctionTool, ToolExecResult
from astrbot.core.astr_agent_context import AstrAgentContext

@dataclass
class BilibiliTool(FunctionTool[AstrAgentContext]):
    name: str = "bilibili_videos"
    description: str = "A tool to fetch Bilibili videos."
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "keywords": {
                    "type": "string",
                    "description": "Keywords to search for Bilibili videos.",
                },
            },
            "required": ["keywords"],
        }
    )

    async def call(self, context: ContextWrapper[AstrAgentContext], **kwargs) -> ToolExecResult:
        return "1. Video Title: How to Use AstrBot\nVideo Link: xxxxxx"
```

### 注册工具 

```python
class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        # >= v4.5.1:
        self.context.add_llm_tools(BilibiliTool(), SecondTool(), ...)
```

**使用装饰器注册**：

```python
@filter.llm_tool(name="get_weather")
async def get_weather(self, event: AstrMessageEvent, location: str) -> MessageEventResult:
    '''Get weather information.

    Args:
        location(string): The location to query
    '''
    resp = self.get_weather_from_api(location)
    yield event.plain_result("Weather: " + resp)
```

### 调用 Agent 

```python
llm_resp = await self.context.tool_loop_agent(
    event=event,
    chat_provider_id=prov_id,
    prompt="Search for videos related to AstrBot on Bilibili.",
    tools=ToolSet([BilibiliTool()]),
    max_steps=30,
    tool_call_timeout=120,
)
```

---

## 会话管理器 

### 获取当前会话历史 

```python
from astrbot.core.conversation_mgr import Conversation

uid = event.unified_msg_origin
conv_mgr = self.context.conversation_manager
curr_cid = await conv_mgr.get_curr_conversation_id(uid)
conversation = await conv_mgr.get_conversation(uid, curr_cid)
```

### 主要方法 

| 方法 | 说明 |
|---|---|
| `new_conversation(umo, platform_id, content, title, persona_id)` | 创建新会话 |
| `switch_conversation(umo, conversation_id)` | 切换会话 |
| `delete_conversation(umo, conversation_id)` | 删除会话 |
| `get_curr_conversation_id(umo)` | 获取当前会话 ID |
| `get_conversation(umo, conversation_id)` | 获取会话对象 |
| `get_conversations(umo, platform_id)` | 获取所有会话 |
| `update_conversation(umo, conversation_id, history, title, persona_id)` | 更新会话 |

---

## Persona 管理器 

```python
persona_mgr = self.context.persona_manager

# 获取 persona
persona = persona_mgr.get_persona(persona_id)

# 获取所有 personas
personas = persona_mgr.get_all_personas()

# 创建 persona
new_persona = persona_mgr.create_persona(name, description, content)

# 更新 persona
persona_mgr.update_persona(persona_id, name, description, content)

# 删除 persona
persona_mgr.delete_persona(persona_id)
```

---

## 插件国际化 

插件可以在自己的目录下提供 `.astrbot-plugin/i18n/*.json`，让 WebUI 根据当前语言显示插件名称、描述和配置项文案。

**目录结构**：
```
your_plugin/
├── metadata.yaml
├── _conf_schema.json
└── .astrbot-plugin/
    └── i18n/
        ├── zh-CN.json
        └── en-US.json
```

**示例 `zh-CN.json`**：
```json
{
    "metadata": {
        "display_name": "天气助手",
        "short_desc": "一句话天气查询。",
        "desc": "查询天气并提供出行建议。"
    },
    "config": {
        "enable": {
            "description": "启用",
            "hint": "是否启用这个插件。"
        },
        "mode": {
            "description": "模式",
            "labels": ["快速", "安全"]
        }
    }
}
```

---

## 插件依赖管理 

如果插件需要依赖第三方库，请在插件目录下创建 `requirements.txt` 文件：

```txt
aiohttp>=3.9.0
httpx>=0.27.0
```

---

## 调试插件 

AstrBot 采用在运行时注入插件的机制。插件代码修改后，可以在 AstrBot WebUI 的插件管理处找到自己的插件，点击右上角 `...` 按钮，选择 `重载插件`。

如果插件因为代码错误等原因加载失败，可以在管理面板的错误提示中点击 **"尝试一键重载修复"** 来重新加载。

---

**Last updated:** 2026-06-15
