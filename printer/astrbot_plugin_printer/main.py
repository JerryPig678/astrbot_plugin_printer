"""
AstrBot 打印插件
支持通过 QQ 机器人远程打印图片和文档，支持 PDF 双面打印

功能说明:
1. 监听群消息中的图片和文件
2. 自动识别消息中的图片和文件元素
3. 提取资源 URL 并发送到后端打印服务
4. 支持命令触发打印
5. 支持自动打印模式
6. 支持 PDF 双面打印 (自动分离奇偶页)
7. 提供权限控制 (用户/群组白名单)
8. 缓存机制 (5分钟内可重复打印)
"""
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

    def _check_permission(self, event: AstrMessageEvent) -> bool:
        if not self.config.allowed_users and not self.config.allowed_groups:
            return True

        user_id = event.get_sender_id()
        group_id = event.get_group_id()

        if self.config.allowed_users and user_id in self.config.allowed_users:
            return True

        if self.config.allowed_groups and group_id in self.config.allowed_groups:
            return True

        return bool(not self.config.allowed_users and not self.config.allowed_groups)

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
        """从 LLM 工具的 ContextWrapper 中取出真实 AstrMessageEvent"""
        if hasattr(ctx, "context") and hasattr(ctx.context, "event"):
            return ctx.context.event
        return ctx

    @filter.llm_tool(name="list_print_cache")
    async def list_print_cache(self, event: AstrMessageEvent) -> MessageEventResult:
        """列出当前会话中缓存待打印的图片和文档。当用户说"打印"但不确定有哪些可打印资源时调用此工具查看列表。"""
        event = self._unwrap_llm_event(event)
        cache_key = self._get_cache_key(event)
        messages = self.cache_manager.load_cache(cache_key)

        if not messages:
            yield event.plain_result(
                "📭 当前没有待打印的图片或文档。\n\n"
                "请先在聊天中发送需要打印的图片或文件，然后再发起打印请求。"
            )
            return

        yield event.plain_result(self._build_print_list_message(messages))

    @filter.llm_tool(name="print_from_cache")
    async def print_from_cache(self, event: AstrMessageEvent, index: str) -> MessageEventResult:
        """从打印缓存中选取资源进行打印。会先向用户发送算术验证码，验证通过后才执行打印。

        Args:
            index(string): 要打印的资源序号，如 "1"、"2"，或 "all" 打印全部。序号从 list_print_cache 返回的列表中获得。
        """
        event = self._unwrap_llm_event(event)
        if not self.config.enabled:
            yield event.plain_result("打印功能已禁用。")
            return

        if not self._check_permission(event):
            yield event.plain_result("你没有权限使用打印功能。")
            return

        cache_key = self._get_cache_key(event)
        messages = self.cache_manager.load_cache(cache_key)

        if not messages:
            yield event.plain_result(
                "📭 当前没有待打印的图片或文档。\n"
                "请先在聊天中发送需要打印的图片或文件。"
            )
            return

        all_resources = self.cache_manager.get_all_resources(messages)

        to_print = []
        if index.lower() in ("all", "全部"):
            to_print = all_resources
        else:
            try:
                idx = int(index)
                if idx < 1 or idx > len(all_resources):
                    yield event.plain_result(
                        f"⚠️ 无效的序号 {idx}，当前有 {len(all_resources)} 个资源（序号 1-{len(all_resources)}）。"
                    )
                    return
                to_print = [all_resources[idx - 1]]
            except ValueError:
                yield event.plain_result(
                    f"⚠️ 请输入有效的数字序号（1-{len(all_resources)}）或 \"all\"。\n\n"
                    f"{self._build_print_list_message(messages)}"
                )
                return

        session_key = self._get_session_key(event)
        user_id = event.get_sender_id()

        if self.config.verification_enabled:
            resources_for_print = [item["resource"] for item in to_print]
            question = self.verification_mgr.create_verification(
                session_key=session_key,
                user_id=user_id,
                resources=resources_for_print,
                timeout=self.config.verification_timeout,
                max_attempts=3,
            )

            resource_desc = []
            for item in to_print:
                r = item["resource"]
                type_icon = "📷" if r.type.value == "image" else "📄"
                resource_desc.append(f"  {type_icon} {r.filename or '未命名'}")

            yield event.plain_result(
                f"🔐 **打印验证**\n\n"
                f"待打印内容:\n"
                f"{chr(10).join(resource_desc)}\n\n"
                f"请计算: {question}\n\n"
                f"⏰ 请在 {self.config.verification_timeout // 60} 分钟内回答正确，超时将自动取消。"
            )
        else:
            yield event.plain_result("验证已关闭，请使用手动命令打印。")

    # ========== 验证答案监听 ==========

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_verification_answer(self, event: AstrMessageEvent):
        """监听验证码回答，处理 LLM 触发的打印验证流程"""
        session_key = self._get_session_key(event)

        if not self.verification_mgr.has_pending(session_key):
            return

        if event.get_sender_id() == event.get_self_id():
            return

        message_text = event.message_str.strip() if event.message_str else ""

        if not message_text:
            return

        try:
            user_answer = int(message_text)
        except ValueError:
            return

        # 在 check_answer 之前获取待打印资源（验证通过后会被删除）
        pending_verification = self.verification_mgr.get_pending(session_key)
        if not pending_verification:
            return
        pending_resources = pending_verification.resources

        is_correct, msg = self.verification_mgr.check_answer(session_key, user_answer)

        if not is_correct:
            yield event.plain_result(msg)
            return

        # 验证通过，执行打印
        if not pending_resources:
            yield event.plain_result("✅ 验证通过！但未找到待打印资源，请重新发起。")
            return

        sender = PrintSender(
            user_id=event.get_sender_id(),
            nickname=event.get_sender_name(),
            platform="aiocqhttp",
            group_id=event.get_group_id()
        )
        print_options = PrintOptions(
            printer_name=self.config.default_printer or None,
            copies=self.config.copies,
            color=self.config.color
        )

        results = ["✅ 验证通过！🖨️ 打印结果:", ""]

        for resource in pending_resources:
            if isinstance(resource, dict):
                resource_obj = resource.get("resource", resource)
            else:
                resource_obj = resource

            if hasattr(resource_obj, "url"):
                url = resource_obj.url
                filename = resource_obj.filename
                res_type = resource_obj.type
            else:
                url = resource_obj.get("url", "")
                filename = resource_obj.get("filename", "未命名")
                res_type = resource_obj.get("type", PrintResourceType.FILE)

            logger.info(f"[打印机验证] 执行打印: {filename}")

            ext = (filename or "").lower().split(".")[-1] if filename else ""
            is_pdf = ext == "pdf"
            is_office = ext in ("doc", "docx", "xls", "xlsx", "ppt", "pptx")
            supports_duplex = is_pdf or is_office

            if self.config.duplex_mode and supports_duplex and (
                hasattr(res_type, "value") and res_type.value == "file"
            ):
                success, message = await self.duplex_handler.handle_duplex_print(
                    resource=ExtractedResource(
                        type=res_type if hasattr(res_type, "value") else PrintResourceType.FILE,
                        url=url,
                        filename=filename,
                    ),
                    user_id=sender.user_id,
                    group_id=sender.group_id,
                    printer_name=self.config.default_printer or None,
                )
                if success:
                    results.append(f"✅ {message}")
                else:
                    results.append(f"❌ \"{filename or '未命名'}\" {message}")
            else:
                extracted = ExtractedResource(
                    type=res_type if hasattr(res_type, "value") else PrintResourceType.FILE,
                    url=url,
                    filename=filename,
                )
                response = await self.print_service.send_print_request(
                    extracted, sender, print_options
                )
                if response.success:
                    type_text = "📷 图片" if (
                        hasattr(res_type, "value") and res_type.value == "image"
                    ) else "📄 文档"
                    results.append(f"✅ {type_text} \"{filename or '未命名'}\" 已发送打印")
                    results.append(f"   任务ID: {response.job_id}")
                else:
                    results.append(f"❌ \"{filename or '未命名'}\" 打印失败")
                    results.append(f"   原因: {response.message}")

        yield event.plain_result("\n".join(results))

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent):
        """监听群聊和私聊消息，自动缓存图片/文件"""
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

            if self.config.auto_print and self._check_permission(event):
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

                for resource in resources:
                    logger.info(f"[自动打印] 处理: {resource.filename or resource.type.value}")
                    response = await self.print_service.send_print_request(resource, sender, print_options)

                    if response.success:
                        logger.info(f"[自动打印] 成功: {response.job_id}")
                    else:
                        logger.error(f"[自动打印] 失败: {response.message}")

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
    async def continue_print(self, event: AstrMessageEvent):
        """继续双面打印的偶数页"""
        if not self.config.enabled:
            yield event.plain_result("打印功能已禁用")
            return

        success, message = await self.duplex_handler.continue_print(
            user_id=event.get_sender_id(),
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
