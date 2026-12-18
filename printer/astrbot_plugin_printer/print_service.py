"""
打印服务模块
负责与后端打印服务通信
"""
import base64
import json
import mimetypes
import os
from typing import Optional

import aiohttp

from astrbot.api import logger

from .config import (
    ExtractedResource,
    PrintErrorCode,
    PrintOptions,
    PrintRequest,
    PrintResourceType,
    PrintResponse,
    PrintSender,
)


class PrintService:
    def __init__(self, server_url: str, timeout: int = 60):
        self.server_url = server_url.rstrip("/")
        self.timeout = timeout

    def _resolve_url_to_printable(self, raw_url: str, filename: str = "") -> str:
        """将本地文件路径转为 base64 data URI，URL 原样返回。

        打印机后端仅接受 http(s)/data URI，weixin_oc 等平台
        发来的文件是本地临时路径，需要编码后以 data URI 形式发送。
        """
        if not raw_url:
            return raw_url
        low = raw_url.lower()
        if low.startswith(("http://", "https://", "data:")):
            return raw_url

        # 本地文件 → data URI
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
                data_uri = f"data:{mime};base64,{b64}"
                logger.info(
                    f"[打印机] 本地文件转 data URI: path={path}, size={len(b64)//1000}KB"
                )
                return data_uri
            except Exception as e:
                logger.error(f"[打印机] 读取本地文件失败: {path}, {e}")
                return raw_url
        logger.warning(f"[打印机] 本地文件不存在: {path}")
        return raw_url

    async def send_print_request(
        self,
        resource: ExtractedResource,
        sender: PrintSender,
        options: PrintOptions
    ) -> PrintResponse:
        printable_url = self._resolve_url_to_printable(
            resource.url, resource.filename or ""
        )

        url = f"{self.server_url}/api/print"
        payload = {
            "type": resource.type.value,
            "url": printable_url,
            "filename": resource.filename,
            "mimeType": resource.mime_type,
            "sender": {
                "userId": sender.user_id,
                "nickname": sender.nickname,
                "platform": sender.platform,
                "guildId": sender.group_id,
                "channelId": sender.group_id,
            },
            "timestamp": int(1000 * __import__("time").time()),
            "options": {
                "printerName": options.printer_name,
                "copies": options.copies,
                "color": options.color,
                "duplex": options.duplex,
            }
        }

        logger.info(f"[打印机] 发送打印请求: type={resource.type.value}, filename={resource.filename}, url={resource.url[:50] if resource.url else 'None'}...")

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=self.timeout),
                    headers={"Content-Type": "application/json"}
                ) as response:
                    data = await response.json()
                    return PrintResponse(
                        success=data.get("success", False),
                        message=data.get("message", ""),
                        job_id=data.get("jobId"),
                        error_code=PrintErrorCode(data.get("errorCode")) if data.get("errorCode") else None,
                        error_detail=data.get("errorDetail")
                    )
        except aiohttp.ClientError as e:
            logger.error(f"[打印机] 网络请求失败: {e}")
            return PrintResponse(
                success=False,
                message=f"网络请求失败: {str(e)}",
                error_code=PrintErrorCode.INTERNAL_ERROR,
                error_detail=str(e)
            )
        except Exception as e:
            logger.error(f"[打印机] 打印请求异常: {e}")
            return PrintResponse(
                success=False,
                message=f"打印请求异常: {str(e)}",
                error_code=PrintErrorCode.INTERNAL_ERROR,
                error_detail=str(e)
            )

    async def get_printers(self) -> list:
        url = f"{self.server_url}/api/printers"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as response:
                    data = await response.json()
                    return data.get("printers", [])
        except Exception as e:
            logger.error(f"[打印机] 获取打印机列表失败: {e}")
            return []

    async def get_job_status(self, job_id: str) -> Optional[dict]:
        url = f"{self.server_url}/api/job/{job_id}"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as response:
                    return await response.json()
        except Exception as e:
            logger.error(f"[打印机] 获取任务状态失败: {e}")
            return None

    async def get_all_jobs(self) -> list:
        url = f"{self.server_url}/api/jobs"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as response:
                    data = await response.json()
                    return data.get("jobs", [])
        except Exception as e:
            logger.error(f"[打印机] 获取任务列表失败: {e}")
            return []

    async def health_check(self) -> bool:
        url = f"{self.server_url}/api/health"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as response:
                    return response.status == 200
        except Exception as e:
            logger.error(f"[打印机] 健康检查失败: {e}")
            return False


class OneBotFileService:
    def __init__(self, http_url: str, token: str = ""):
        self.http_url = http_url.rstrip("/")
        self.token = token

    async def get_group_file_url(
        self,
        group_id: str,
        file_id: str,
        busid: int = 102
    ) -> Optional[str]:
        url = f"{self.http_url}/get_group_file_url"
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        payload = {
            "group_id": int(group_id),
            "file_id": file_id,
            "busid": busid
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as response:
                    data = await response.json()
                    if data.get("status") == "ok" and data.get("data", {}).get("url"):
                        return data["data"]["url"]
                    logger.info(f"[打印机] get_group_file_url 响应: {json.dumps(data)}")
                    return None
        except Exception as e:
            logger.error(f"[打印机] 获取文件URL失败: {e}")
            return None
