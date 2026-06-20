"""
AstrBot 打印插件
支持通过 QQ/微信机器人远程打印图片和文档，支持 PDF 双面打印

功能说明:
1. 监听群聊/私聊消息中的图片和文件，静默缓存
2. 用户发"打印"指令查看缓存列表
3. 用户发"确认打印 N"指令执行打印
4. LLM 可通过 list_print_cache / print_from_cache / continue_duplex_print 工具触发打印
5. LLM 触发打印需算术验证码确认（2分钟超时/3次尝试）
6. 支持 PDF 双面打印 (自动分离奇偶页)
7. 支持多平台: aiocqhttp (OneBot QQ) + weixin_oc (微信个人号)
8. 权限控制 (用户/群组白名单)
9. 缓存机制 (5分钟内可重复打印)
"""
import asyncio
import time

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageEventResult, filter
from astrbot.api.star import Context, Star

from .cache_manager import CacheManager
from .config import (
    CachedMessage,
    ExtractedResource,
    PrintOptions,
    PrintResourceType,
    PrintSender,
    PrinterConfig,
)
from .duplex_handler import DuplexHandler
from .print_service import OneBotFileService, PrintService
from .verification import VerificationManager


class PrinterPlugin(Star):
    def __init__(self, context: Context, config: dict):
        super().__init__(context)
        self.config = PrinterConfig.from_dict(config)
        self.cache_dir = "data/printer_cache"
        self.cache_manager = CacheManager(
            cache_dir=self.cache_dir,
            cache_timeout=self.config.cache_timeout
        )
        self.print_service = PrintService(server_url=self.config.server_url)
        self.onebot_service = OneBotFileService(
            http_url=self.config.onebot_http_url,
            token=self.config.onebot_token
        )
        self.duplex_handler = DuplexHandler(server_url=self.config.server_url)
        self.verification_mgr = VerificationManager()

        logger.info("[打印机] 打印插件已加载")
        logger.info(f"[打印机] 后端服务地址: {self.config.server_url}")
        logger.info(f"[打印机] 自动打印模式: {'开启' if self.config.auto_print else '关闭'}")
        logger.info(f"[打印机] 缓存目录: {self.cache_dir}")

    @staticmethod
    def _normalize_id(raw: str) -> str:
        """规范化 ID：去空白、转小写、去 @im.wechat 等平台后缀。"""
        if not raw:
            return ""
        s = raw.strip().lower()
        if "@" in s:
            s = s.split("@")[0]
        return s

    def _check_permission(self, event: AstrMessageEvent) -> bool:
        if not self.config.allowed_users and not self.config.allowed_groups:
            return True

        user_id = event.get_sender_id()
        group_id = event.get_group_id()

        # 先做精确匹配（向后兼容）
        if self.config.allowed_users and user_id in self.config.allowed_users:
            return True

        if self.config.allowed_groups and group_id in self.config.allowed_groups:
            return True

        # 再做规范化模糊匹配（兼容微信 @im.wechat 等平台后缀）
        if self.config.allowed_users and user_id:
            norm_uid = self._normalize_id(user_id)
            for cfg_id in self.config.allowed_users:
                if self._normalize_id(cfg_id) == norm_uid:
                    return True

        if self.config.allowed_groups and group_id:
            norm_gid = self._normalize_id(group_id)
            for cfg_id in self.config.allowed_groups:
                if self._normalize_id(cfg_id) == norm_gid:
                    return True

        return False

    def _check_target_group(self, event: AstrMessageEvent) -> bool:
        if not self.config.target_groups:
            return True
        group_id = event.get_group_id()
        return group_id in self.config.target_groups

    async def _extract_resources(self, event: AstrMessageEvent) -> list:
        resources = []
        message_obj = event.message_obj

        if not message_obj or not message_obj.message:
            return resources

        for component in message_obj.message:
            # 优先取 type 属性（适配 weixin_oc 等平台），
            # 再兜底用 Python 类名（如 aiocqhttp 的 Image/File 类）
            raw_type = getattr(component, "type", None)
            if isinstance(raw_type, str):
                comp_type = raw_type.lower()
            else:
                comp_type = type(component).__name__.lower()

            # 规范化类型名：处理枚举值 ComponentType.File 等情况
            if "file" in comp_type:
                comp_type = "file"
            elif "image" in comp_type or "img" in comp_type:
                comp_type = "image"

            if comp_type in ["image", "img"]:
                url = None
                filename = None
                
                if hasattr(component, "url") and component.url:
                    url = component.url
                elif hasattr(component, "file") and component.file:
                    url = component.file
                elif hasattr(component, "path") and component.path:
                    url = component.path
                
                if hasattr(component, "name") and component.name:
                    filename = component.name
                elif hasattr(component, "file_name") and component.file_name:
                    filename = component.file_name
                elif hasattr(component, "filename") and component.filename:
                    filename = component.filename
                
                if url:
                    if not filename:
                        if url.startswith("http"):
                            try:
                                from urllib.parse import urlparse, unquote
                                parsed = urlparse(url)
                                path = unquote(parsed.path)
                                filename = path.split("/")[-1] or "图片"
                            except:
                                filename = "图片"
                        else:
                            filename = "图片"
                    
                    logger.info(f"[打印机] 发现图片: url={url[:50]}..., filename={filename}")
                    resources.append(ExtractedResource(
                        type=PrintResourceType.IMAGE,
                        url=url,
                        filename=filename
                    ))

            elif comp_type == "file":
                url = None
                file_id = None
                busid = None
                filename = None
                local_path = None

                if hasattr(component, "url") and component.url:
                    url = component.url
                if hasattr(component, "file") and component.file:
                    local_path = component.file
                if hasattr(component, "path") and component.path:
                    local_path = local_path or component.path

                if hasattr(component, "name") and component.name:
                    filename = component.name
                elif hasattr(component, "file_name") and component.file_name:
                    filename = component.file_name
                elif hasattr(component, "filename") and component.filename:
                    filename = component.filename

                file_id = getattr(component, "file_id", None) or getattr(component, "id", None)
                busid = getattr(component, "busid", None)

                if url and (url.startswith("http") or url.startswith("file") or url.startswith("data:")):
                    if not filename:
                        filename = url.split("/")[-1].split("?")[0] or "文件"
                    logger.info(f"[打印机] 发现文件: url={url[:50]}..., filename={filename}")
                    resources.append(ExtractedResource(
                        type=PrintResourceType.FILE,
                        url=url,
                        filename=filename
                    ))
                elif local_path:
                    if not filename:
                        import os as _os
                        filename = _os.path.basename(local_path) or "文件"
                    logger.info(f"[打印机] 发现本地文件: path={local_path}, filename={filename}")
                    resources.append(ExtractedResource(
                        type=PrintResourceType.FILE,
                        url=local_path,
                        filename=filename
                    ))
                elif file_id and event.get_group_id():
                    logger.info(f"[打印机] 尝试获取文件URL, fileId: {file_id}, groupId: {event.get_group_id()}")
                    file_url = await self.onebot_service.get_group_file_url(
                        group_id=event.get_group_id(),
                        file_id=file_id,
                        busid=busid or 102
                    )
                    if file_url:
                        if not filename:
                            filename = file_url.split("/")[-1].split("?")[0] or "文件"
                        logger.info(f"[打印机] 获取到文件URL: {file_url[:50]}..., filename={filename}")
                        resources.append(ExtractedResource(
                            type=PrintResourceType.FILE,
                            url=file_url,
                            filename=filename
                        ))
                    else:
                        logger.warning(f"[打印机] 无法获取文件URL, fileId: {file_id}")
                elif url:
                    if not filename:
                        filename = url.split("/")[-1].split("?")[0] or "文件"
                    logger.info(f"[打印机] 发现文件(无http前缀): url={url[:50] if url else 'None'}..., filename={filename}")
                    resources.append(ExtractedResource(
                        type=PrintResourceType.FILE,
                        url=url,
                        filename=filename
                    ))

        return resources

    def _get_cache_key(self, event: AstrMessageEvent) -> str:
        group_id = event.get_group_id()
        user_id = event.get_sender_id()
        if group_id:
            return self.cache_manager.get_cache_key(
                group_id=group_id,
                user_id=user_id,
                use_fixed=True
            )
        return self.cache_manager.get_cache_key(
            group_id=None,
            user_id=user_id,
            use_fixed=False
        )

    def _build_print_list_message(self, messages: list) -> str:
        lines = ["📄 待打印列表:", ""]
        count = 0

        for msg in messages:
            for r in msg.resources:
                count += 1
                type_text = "📷" if r.type == PrintResourceType.IMAGE else "📄"
                age = int((time.time() * 1000 - msg.timestamp) / 1000)
                lines.append(f"{count}. {type_text} {r.filename or '未命名'}")
                lines.append(f"   发送者: {msg.username or '未知'} | {age}秒前")

        lines.extend(["", "💡 发送 \"确认打印 序号\" 打印指定图片/文档", "💡 发送 \"确认打印 all\" 打印全部"])
        return "\n".join(lines)

    def _get_session_key(self, event: AstrMessageEvent) -> str:
        """获取会话唯一标识（群聊或私聊）"""
        group_id = event.get_group_id()
        user_id = event.get_sender_id()
        if group_id:
            return f"group_{group_id}_{user_id}"
        return f"private_{user_id}"

    def _is_private_chat(self, event: AstrMessageEvent) -> bool:
        """判断是否为私聊消息"""
        group_id = event.get_group_id()
        return not group_id or group_id == ""

    def _get_umo(self, event: AstrMessageEvent) -> str:
        """获取 unified_msg_origin，用于主动消息发送"""
        return event.unified_msg_origin

    # ========== LLM 工具 ==========

    def _unwrap_llm_event(self, ctx: any) -> AstrMessageEvent:
        if hasattr(ctx, "context") and hasattr(ctx.context, "event"):
            return ctx.context.event
        return ctx

    async def _send_msg(self, event: AstrMessageEvent, text: str):
        """主动发消息给当前会话（不依赖 yield）"""
        from astrbot.api.event import MessageChain
        umo = event.unified_msg_origin
        chain = MessageChain().message(text)
        await self.context.send_message(umo, chain)

    # ── list_print_cache ──

    @filter.llm_tool(name="list_print_cache")
    async def list_print_cache(self, event: AstrMessageEvent) -> MessageEventResult:
        """列出当前会话缓存待打印的图片/文档。返回结构化数据给大模型决策。"""
        event = self._unwrap_llm_event(event)
        cache_key = self._get_cache_key(event)
        messages = self.cache_manager.load_cache(cache_key)

        if not messages:
            return "当前没有待打印的图片或文档。请让用户先发送文件或图片。"

        lines = []
        count = 0
        for msg in messages:
            for r in msg.resources:
                count += 1
                t = "图片" if r.type == PrintResourceType.IMAGE else "文档"
                lines.append(
                    f'{count}. [{t}] {r.filename or "未命名"}'
                    f' (来自 {msg.username or "未知"})'
                )

        result = "\n".join(lines)
        result += (
            f"\n\n共 {count} 项。用户确认后，用 print_from_cache(index=\"N\") 打印。"
        )
        return result

    # ── print_from_cache ──

    @filter.llm_tool(name="print_from_cache")
    async def print_from_cache(
        self, event: AstrMessageEvent, index: str
    ) -> MessageEventResult:
        """从缓存中选取资源打印。每个文件独立打印任务（PDF自动双面奇数页先打）。

        Args:
            index(string): 序号如 "1"、"2"，或 "all" 打印全部（序号来自 list_print_cache）
        """
        event = self._unwrap_llm_event(event)

        if not self.config.enabled:
            return "打印功能已禁用。"

        if not self._check_permission(event):
            return "用户没有打印权限。"

        cache_key = self._get_cache_key(event)
        messages = self.cache_manager.load_cache(cache_key)

        if not messages:
            return "当前没有待打印的图片或文档。请让用户先发送文件。"

        all_resources = self.cache_manager.get_all_resources(messages)

        to_print = []
        if index.lower() in ("all", "全部"):
            to_print = all_resources
        else:
            try:
                idx = int(index)
                if idx < 1 or idx > len(all_resources):
                    return (
                        f"无效序号 {idx}，范围 1-{len(all_resources)}。"
                    )
                to_print = [all_resources[idx - 1]]
            except ValueError:
                return (
                    f"无效序号 '{index}'，请输入数字 1-{len(all_resources)} 或 all。"
                )

        session_key = self._get_session_key(event)
        user_id = event.get_sender_id()

        # 信任窗口
        skip_verification = (
            self.config.verification_enabled
            and self.verification_mgr.is_trusted(session_key)
        )

        if self.config.verification_enabled and not skip_verification:
            resources_for_print = [item["resource"] for item in to_print]
            question = self.verification_mgr.create_verification(
                session_key=session_key,
                user_id=user_id,
                resources=resources_for_print,
                timeout=self.config.verification_timeout,
                max_attempts=3,
            )

            desc = []
            for item in to_print:
                r = item["resource"]
                icon = "📷" if r.type.value == "image" else "📄"
                desc.append(f"  {icon} {r.filename or '未命名'}")

            await self._send_msg(
                event,
                f"🔐 **打印验证**\n\n"
                f"待打印:\n{chr(10).join(desc)}\n\n"
                f"请计算: {question}\n\n"
                f"⏰ {self.config.verification_timeout // 60} 分钟内回答，输入数字即可。"
            )

            # 轮询等待答案
            deadline = time.time() + self.config.verification_timeout
            while time.time() < deadline:
                v = self.verification_mgr.get(session_key)
                if v is None:
                    return "验证会话异常消失，请重新发起打印。"
                if v.status == "verified":
                    break
                if v.status == "failed":
                    return f"验证失败（{v.max_attempts}次用尽），打印已取消。"
                if v.status == "timeout":
                    return "验证超时，打印已取消。"
                await asyncio.sleep(1.0)

            self.verification_mgr.grant_trust(
                session_key, self.config.verification_trust_window
            )

        # ── 执行打印 ──
        sender = PrintSender(
            user_id=user_id,
            nickname=event.get_sender_name(),
            platform="aiocqhttp",
            group_id=event.get_group_id(),
        )
        print_options = PrintOptions(
            printer_name=self.config.default_printer or None,
            copies=self.config.copies,
            color=self.config.color,
        )

        results = []
        printed_indices = set()
        duplex_pending = []

        for item in to_print:
            resource = item["resource"]
            msg_idx = item["message_index"]
            printed_indices.add(msg_idx)

            filename = resource.filename or "未命名"
            ext = filename.lower().split(".")[-1] if "." in filename else ""
            is_duplex_candidate = (
                self.config.duplex_mode
                and ext in ("pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx")
                and resource.type == PrintResourceType.FILE
            )

            if is_duplex_candidate:
                sid = f"{user_id}_{int(time.time() * 1000)}"
                success, message = await self.duplex_handler.handle_duplex_print(
                    resource=resource,
                    user_id=user_id,
                    group_id=sender.group_id,
                    printer_name=self.config.default_printer or None,
                )
                results.append(f"{'✅' if success else '❌'} {filename}: {message}")
                if success:
                    duplex_pending.append(sid)
            else:
                resp = await self.print_service.send_print_request(
                    resource, sender, print_options
                )
                if resp.success:
                    t = "📷" if resource.type == PrintResourceType.IMAGE else "📄"
                    results.append(f"✅ {t} {filename} 已打印 job={resp.job_id}")
                else:
                    results.append(f"❌ {filename}: {resp.message}")

        if printed_indices:
            self.cache_manager.remove_messages(cache_key, printed_indices)

        summary = "\n".join(results)
        summary += f"\n\n共 {len(to_print)} 项。"
        if duplex_pending:
            summary += (
                "\n⚠️ 以下文件双面打印奇数页已完成，需翻面后继续偶数页:\n"
                + "\n".join(f"  session: {s}" for s in duplex_pending)
                + "\n用户翻面后调用 continue_duplex_print。"
            )
        return summary

    # ── continue_duplex_print ──

    @filter.llm_tool(name="continue_duplex_print")
    async def continue_duplex_print(self, event: AstrMessageEvent) -> MessageEventResult:
        """继续双面打印的偶数页。用户确认翻面后调用，无需验证码。

        前提：print_from_cache 已打过奇数页并提示了待续 session。
        """
        event = self._unwrap_llm_event(event)

        if not self.config.enabled:
            return "打印功能已禁用。"

        user_id = event.get_sender_id()
        # 找该用户最近的 waiting_even session
        session_id = None
        for sid, s in self.duplex_handler.sessions.items():
            if s.user_id == user_id and s.step == "waiting_even":
                session_id = sid
                break

        if not session_id:
            return (
                "当前没有待继续的双面打印任务。"
                "请先通过 print_from_cache 打印 PDF/Office 文件。"
            )

        success, message = await self.duplex_handler.continue_print(
            session_id=session_id,
            printer_name=self.config.default_printer or None,
        )
        return message

    # ========== 验证答案监听（瘦身版）==========

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_verification_answer(self, event: AstrMessageEvent):
        """监听纯数字消息，匹配验证码。只标记 verified，不执行打印。"""
        session_key = self._get_session_key(event)
        v = self.verification_mgr.get_pending(session_key)
        if v is None:
            return

        if event.get_sender_id() == event.get_self_id():
            return

        text = event.message_str.strip() if event.message_str else ""
        if not text:
            return

        try:
            answer = int(text)
        except ValueError:
            return

        _is_correct, msg, _status = self.verification_mgr.check_answer(
            session_key, answer
        )
        yield event.plain_result(msg)

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent):
        """监听群聊和私聊消息，静默缓存图片/文件（不自动打印）"""
        if not self.config.enabled:
            return

        if self.config.bot_id and event.get_self_id() != self.config.bot_id:
            return

        if not self._is_private_chat(event) and not self._check_target_group(event):
            return

        if event.get_sender_id() == event.get_self_id():
            return

        resources = await self._extract_resources(event)

        if resources:
            cache_key = self._get_cache_key(event)
            cached_message = CachedMessage(
                resources=resources,
                timestamp=int(time.time() * 1000),
                user_id=event.get_sender_id(),
                username=event.get_sender_name(),
                group_id=event.get_group_id(),
                message_id=message_obj.message_id if (message_obj := event.message_obj) else ""
            )
            self.cache_manager.add_message(cache_key, cached_message)
            logger.info(f"[打印机] 缓存 {len(resources)} 个资源, 发送者: {cached_message.username}")

    @filter.command("打印")
    async def print_cmd(self, event: AstrMessageEvent):
        """查看待打印的图片/文档列表"""
        if not self.config.enabled:
            yield event.plain_result("打印功能已禁用")
            return

        if not self._check_permission(event):
            yield event.plain_result("你没有权限使用打印功能")
            return

        cache_key = self._get_cache_key(event)
        messages = self.cache_manager.load_cache(cache_key)

        if messages:
            yield event.plain_result(self._build_print_list_message(messages))
        else:
            yield event.plain_result(
                "暂无待打印的图片/文档。\n\n使用方法:\n"
                "1. 在群内发送图片/文档\n"
                "2. 发送 \"打印\"\n"
                "3. 确认打印"
            )

    @filter.command("确认打印")
    async def confirm_print(self, event: AstrMessageEvent, index: str = ""):
        """确认打印指定图片/文档。用法: 确认打印 1 或 确认打印 all"""
        if not self.config.enabled:
            yield event.plain_result("打印功能已禁用")
            return

        if not self._check_permission(event):
            yield event.plain_result("你没有权限使用打印功能")
            return

        cache_key = self._get_cache_key(event)
        messages = self.cache_manager.load_cache(cache_key)

        if not messages:
            yield event.plain_result("暂无待打印的图片/文档")
            return

        all_resources = self.cache_manager.get_all_resources(messages)
        logger.info(f"[确认打印] 总资源数: {len(all_resources)}, 用户输入: {index}")

        to_print = []
        if index.lower() in ("all", "全部"):
            to_print = all_resources
        elif index:
            try:
                idx = int(index)
                if idx < 1 or idx > len(all_resources):
                    yield event.plain_result(f"无效的序号，请输入 1-{len(all_resources)}")
                    return
                to_print = [all_resources[idx - 1]]
                logger.info(f"[确认打印] 用户选择序号 {idx}")
            except ValueError:
                yield event.plain_result("请输入有效的序号或 'all'")
                return
        else:
            yield event.plain_result("请指定要打印的序号，例如:\n- 确认打印 1\n- 确认打印 all")
            return

        print_options = PrintOptions(
            printer_name=self.config.default_printer or None,
            copies=self.config.copies,
            color=self.config.color
        )
        sender = PrintSender(
            user_id=event.get_sender_id(),
            nickname=event.get_sender_name(),
            platform="aiocqhttp",
            group_id=event.get_group_id()
        )

        results = ["🖨️ 打印结果:", ""]

        for item in to_print:
            resource = item["resource"]
            logger.info(f"[打印机] 打印请求: {resource.filename} by {sender.user_id}")

            ext = (resource.filename or "").lower().split(".")[-1] if resource.filename else ""
            is_pdf = ext == "pdf" or resource.mime_type == "application/pdf"
            is_office = ext in ("doc", "docx", "xls", "xlsx", "ppt", "pptx") or \
                (resource.mime_type and any(t in resource.mime_type for t in ["officedocument", "msword", "ms-excel", "ms-powerpoint"]))

            supports_duplex = is_pdf or is_office

            if self.config.duplex_mode and supports_duplex and resource.type == PrintResourceType.FILE:
                success, message = await self.duplex_handler.handle_duplex_print(
                    resource=resource,
                    user_id=sender.user_id,
                    group_id=sender.group_id,
                    printer_name=self.config.default_printer or None
                )
                if success:
                    results.append(f"✅ {message}")
                else:
                    results.append(f"❌ \"{resource.filename or '未命名'}\" {message}")
            else:
                response = await self.print_service.send_print_request(resource, sender, print_options)
                if response.success:
                    type_text = "📷 图片" if resource.type == PrintResourceType.IMAGE else "📄 文档"
                    results.append(f"✅ {type_text} \"{resource.filename or '未命名'}\" 已发送打印")
                    results.append(f"   任务ID: {response.job_id}")
                else:
                    results.append(f"❌ \"{resource.filename or '未命名'}\" 打印失败")
                    results.append(f"   原因: {response.message}")
                    if response.error_detail:
                        results.append(f"   详情: {response.error_detail}")

        printed_indices = {item["message_index"] for item in to_print}
        self.cache_manager.remove_messages(cache_key, printed_indices)

        yield event.plain_result("\n".join(results))

    @filter.command("继续打印")
    async def continue_print_cmd(self, event: AstrMessageEvent):
        """继续双面打印的偶数页"""
        if not self.config.enabled:
            yield event.plain_result("打印功能已禁用")
            return

        user_id = event.get_sender_id()
        session_id = self.duplex_handler._user_sessions.get(user_id)
        if not session_id:
            for sid, s in self.duplex_handler.sessions.items():
                if s.user_id == user_id and s.step == "waiting_even":
                    session_id = sid
                    break

        if not session_id:
            yield event.plain_result("没有待继续的双面打印任务")
            return

        success, message = await self.duplex_handler.continue_print(
            session_id=session_id,
            printer_name=self.config.default_printer or None
        )

        if success:
            yield event.plain_result(f"✅ {message}")
        else:
            yield event.plain_result(f"❌ {message}")

    @filter.command("打印列表")
    async def print_list(self, event: AstrMessageEvent):
        """查看当前缓存的图片/文档列表"""
        cache_key = self._get_cache_key(event)
        messages = self.cache_manager.load_cache(cache_key)

        if not messages:
            yield event.plain_result("当前没有缓存的图片/文档。\n请发送: [图片/文档]")
            return

        yield event.plain_result(self._build_print_list_message(messages))

    @filter.command("打印机列表")
    async def printer_list(self, event: AstrMessageEvent):
        """查看可用打印机列表"""
        printers = await self.print_service.get_printers()

        if not printers:
            yield event.plain_result("未检测到可用打印机")
            return

        lines = ["🖨️ 可用打印机列表:", ""]
        for p in printers:
            default_tag = " [默认]" if p.get("isDefault") else ""
            status_tag = "✅" if p.get("isAvailable") else "❌"
            lines.append(f"{status_tag} {p.get('name')}{default_tag} - {p.get('status', '未知')}")

        yield event.plain_result("\n".join(lines))

    @filter.command("打印进度")
    async def print_status(self, event: AstrMessageEvent, job_id: str = ""):
        """查询打印任务进度。用法: 打印进度 [任务ID]"""
        if not self.config.enabled:
            yield event.plain_result("打印功能已禁用")
            return

        if job_id:
            result = await self.print_service.get_job_status(job_id)
            if result and result.get("success"):
                yield event.plain_result(f"任务 {job_id}:\n{result.get('status', '进行中')}")
            else:
                yield event.plain_result(f"未找到任务 {job_id}")
        else:
            jobs = await self.print_service.get_all_jobs()
            if not jobs:
                yield event.plain_result("当前没有打印任务")
                return

            lines = ["📋 打印队列:"]
            for job in jobs[:10]:
                lines.append(f"  {job.get('id')}: {job.get('status')}")
            yield event.plain_result("\n".join(lines))

    @filter.command("测试打印服务")
    async def test_print_service(self, event: AstrMessageEvent):
        """测试打印服务连接"""
        is_healthy = await self.print_service.health_check()
        if is_healthy:
            yield event.plain_result("✅ 打印服务正常")
        else:
            yield event.plain_result("❌ 打印服务连接失败，请检查服务是否运行")

    @filter.command("清除打印缓存")
    async def clear_cache(self, event: AstrMessageEvent):
        """清除当前群的打印缓存"""
        cache_key = self._get_cache_key(event)
        self.cache_manager.clear_cache(cache_key)
        yield event.plain_result("缓存已清除")

    async def terminate(self):
        logger.info("[打印机] 打印插件已卸载")
