"""
双面打印处理模块
负责 PDF 双面打印的奇偶页分离处理
"""
import base64
import mimetypes
import os
from typing import Optional

import aiohttp

from astrbot.api import logger

from .config import DuplexSession, ExtractedResource, PrintOptions, PrintSender


def _resolve_url_to_printable(raw_url: str, filename: str = "") -> str:
    """将本地文件路径转为 base64 data URI，URL 原样返回。"""
    if not raw_url:
        return raw_url
    low = raw_url.lower()
    if low.startswith(("http://", "https://", "data:")):
        return raw_url
    path = raw_url
    if os.path.isfile(path):
        try:
            with open(path, "rb") as fh:
                b64 = base64.b64encode(fh.read()).decode("ascii")
            mime = None
            if filename:
                mime, _ = mimetypes.guess_type(filename)
            if not mime:
                mime, _ = mimetypes.guess_type(path)
            if not mime:
                mime = "application/octet-stream"
            return f"data:{mime};base64,{b64}"
        except Exception as e:
            logger.error(f"[打印机] 读取本地文件失败: {path}, {e}")
            return raw_url
    return raw_url


class DuplexHandler:
    def __init__(self, server_url: str, timeout: int = 60):
        self.server_url = server_url.rstrip("/")
        self.timeout = timeout
        self.sessions: dict[str, DuplexSession] = {}  # session_id → session
        self._user_sessions: dict[str, str] = {}  # user_id → session_id (for manual flow)

    async def prepare_duplex(
        self,
        resource: ExtractedResource,
        session_id: str
    ) -> dict:
        url = f"{self.server_url}/api/duplex/prepare"
        payload = {
            "url": _resolve_url_to_printable(resource.url, resource.filename or ""),
            "filename": resource.filename,
            "mimeType": resource.mime_type,
            "sessionId": session_id
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=self.timeout)
                ) as response:
                    data = await response.json()
                    logger.info(f"[打印机] 双面打印准备响应: {data}")
                    return data
        except Exception as e:
            logger.error(f"[打印机] 双面打印准备失败: {e}")
            return {"success": False, "message": str(e)}

    async def print_odd_pages(
        self,
        session_id: str,
        printer_name: Optional[str] = None
    ) -> dict:
        url = f"{self.server_url}/api/duplex/print-odd"
        payload = {
            "sessionId": session_id,
            "printerName": printer_name
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=self.timeout)
                ) as response:
                    data = await response.json()
                    logger.info(f"[打印机] 打印奇数页响应: {data}")
                    return data
        except Exception as e:
            logger.error(f"[打印机] 打印奇数页失败: {e}")
            return {"success": False, "message": str(e)}

    async def print_even_pages(
        self,
        session_id: str,
        printer_name: Optional[str] = None
    ) -> dict:
        url = f"{self.server_url}/api/duplex/print-even"
        payload = {
            "sessionId": session_id,
            "printerName": printer_name
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=self.timeout)
                ) as response:
                    data = await response.json()
                    logger.info(f"[打印机] 打印偶数页响应: {data}")
                    return data
        except Exception as e:
            logger.error(f"[打印机] 打印偶数页失败: {e}")
            return {"success": False, "message": str(e)}

    def create_session(
        self,
        user_id: str,
        group_id: Optional[str],
        filename: str,
        session_id: str,
        total_pages: int,
        is_odd: bool
    ) -> DuplexSession:
        import time
        session = DuplexSession(
            session_id=session_id,
            user_id=user_id,
            group_id=group_id,
            filename=filename,
            total_pages=total_pages,
            is_odd=is_odd,
            created_at=int(time.time() * 1000),
            step="waiting_even"
        )
        self.sessions[session_id] = session
        return session

    def get_session(self, session_id: str) -> Optional[DuplexSession]:
        return self.sessions.get(session_id)

    def remove_session(self, session_id: str):
        if session_id in self.sessions:
            del self.sessions[session_id]

    def has_pending_session(self, session_id: str) -> bool:
        session = self.sessions.get(session_id)
        return session is not None and session.step == "waiting_even"

    async def handle_duplex_print(
        self,
        resource: ExtractedResource,
        user_id: str,
        group_id: Optional[str],
        printer_name: Optional[str]
    ) -> tuple[bool, str]:
        import time
        session_id = f"{user_id}_{int(time.time() * 1000)}"

        logger.info(f"[打印机] 准备双面打印: {resource.filename}, sessionId: {session_id}")

        prepare_result = await self.prepare_duplex(resource, session_id)
        if not prepare_result.get("success"):
            return False, f"双面打印准备失败: {prepare_result.get('message', '未知错误')}"

        if prepare_result.get("singlePage"):
            return True, f"单页文档已直接打印，任务ID: {prepare_result.get('jobId')}"

        odd_result = await self.print_odd_pages(session_id, printer_name)
        if not odd_result.get("success"):
            return False, f"打印奇数页失败: {odd_result.get('message', '未知错误')}"

        self.create_session(
            user_id=user_id,
            group_id=group_id,
            filename=resource.filename or "未命名",
            session_id=session_id,
            total_pages=odd_result.get("totalPages", 0),
            is_odd=odd_result.get("isOdd", False)
        )

        lines = [
            f"📄 \"{resource.filename}\" 奇数页已打印",
            f"   共 {odd_result.get('totalPages', 0)} 页",
            "",
            "📋 双面打印说明:",
            "1. 请将打印出的纸张整体翻面",
            "2. 不要改变纸张顺序",
            "3. 翻面后发送 \"继续打印\" 完成偶数页打印"
        ]

        if odd_result.get("isOdd"):
            lines.append("")
            lines.append("⚠️ 注意: 文档为奇数页，偶数页会自动添加空白页")

        return True, "\n".join(lines)

    async def continue_print(
        self, session_id: str, printer_name: Optional[str]
    ) -> tuple[bool, str]:
        session = self.get_session(session_id)
        if not session:
            return False, "没有待继续的双面打印任务。\n请先发送PDF文件并使用\"确认打印\"命令。"

        if session.step != "waiting_even":
            return False, "当前没有待打印的偶数页。"

        logger.info(f"[打印机] 继续打印偶数页: {session.filename}, sessionId: {session.session_id}")

        result = await self.print_even_pages(session.session_id, printer_name)
        self.remove_session(session.session_id)

        if result.get("success"):
            return True, f"📄 \"{session.filename}\" 双面打印完成！\n   共 {session.total_pages} 页"
        else:
            return False, f"打印偶数页失败: {result.get('message', '未知错误')}\n详情: {result.get('errorDetail', '')}"
