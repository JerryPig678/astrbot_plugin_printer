"""
资源解析与本地化模块

负责把 QQ/微信消息中的图片、文件统一落地到插件本地缓存目录，
避免后续打印时因为 URL 过期、file:// 路径、平台字段差异而找不到文件。
"""
import asyncio
import base64
import html
import mimetypes
import os
import re
import uuid
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, unquote_to_bytes, urlparse
from urllib.request import url2pathname

import aiohttp
from astrbot.api import logger

from .config import ExtractedResource, PrintResourceType

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
IMAGE_MIME_BY_EXT = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}
GENERIC_NAME_HINTS = {"", "图片", "image", "file", "文件", "unnamed"}


def _sniff_image_ext(data: bytes) -> Optional[str]:
    """通过文件头识别常见图片格式。"""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"BM"):
        return ".bmp"
    return None


def _brief(raw) -> str:
    """日志用：截断可能很长的 base64/data URI。"""
    if raw is None:
        return "None"
    s = str(raw).strip()
    if not s:
        return "''"
    if s.startswith("base64://"):
        return f"base64://<{len(s) - 9} chars>"
    if s.startswith("data:"):
        return f"data:<{len(s)} chars>"
    return s[:120] + ("..." if len(s) > 120 else "")


class ResourceResolver:
    def __init__(self, cache_dir: str, onebot_service=None, timeout: int = 60):
        self.cache_dir = os.path.abspath(cache_dir)
        self.onebot_service = onebot_service
        self.timeout = timeout
        os.makedirs(self.cache_dir, exist_ok=True)

    # ============================================================
    # 对外入口
    # ============================================================

    async def resolve_image(self, component, event) -> Optional[ExtractedResource]:
        return await self._resolve(component, event, is_image=True)

    async def resolve_file(self, component, event) -> Optional[ExtractedResource]:
        return await self._resolve(component, event, is_image=False)

    # ============================================================
    # 统一解析流程
    # ============================================================

    async def _resolve(self, component, event, is_image: bool) -> Optional[ExtractedResource]:
        name_hint = self._first_attr(component, ("name", "file_name", "filename"))
        raw_url = self._attr(component, "url")
        raw_path = self._attr(component, "path")
        raw_file = self._get_raw_file(component)

        # 1. 优先使用 AstrBot 组件自带能力（自动处理 http / file:// / base64:// / data:）
        if is_image:
            convert = getattr(component, "convert_to_file_path", None)
            if callable(convert):
                try:
                    path = await convert()
                    res = await self._from_string_source(path, name_hint, is_image=True)
                    if res:
                        return res
                except Exception as e:
                    logger.debug(f"[打印机] convert_to_file_path 兜底: {e}")
        else:
            get_file = getattr(component, "get_file", None)
            if callable(get_file):
                try:
                    try:
                        path = await get_file(allow_return_url=True)
                    except TypeError:
                        path = await get_file()
                    res = await self._from_string_source(path, name_hint, is_image=False)
                    if res:
                        return res
                except Exception as e:
                    logger.debug(f"[打印机] get_file 兜底: {e}")

        # 2. 依次尝试本地路径、file://、base64、data:、http(s) URL
        for candidate in (raw_path, raw_file, raw_url):
            res = await self._from_string_source(candidate, name_hint, is_image=is_image)
            if res:
                return res

        # 3. OneBot(aiocqhttp) 的 QQ 图片没有 URL 时，通过 get_image 换取本地文件或新 URL
        if is_image and self._is_onebot_platform(event):
            res = await self._resolve_via_get_image(component, event, raw_file, name_hint)
            if res:
                return res

        # 4. OneBot(aiocqhttp) 的 QQ 群文件没有 URL 时，通过 get_group_file_url 换取下载地址
        if not is_image and self._is_onebot_platform(event):
            res = await self._resolve_group_file(component, event, name_hint)
            if res:
                return res

        logger.warning(
            "[打印机] 无法解析%s资源: platform=%s, component=%s, "
            "file=%s, url=%s, path=%s"
            % (
                "图片" if is_image else "文件",
                self._platform_name(event),
                type(component).__name__,
                _brief(raw_file),
                _brief(raw_url),
                _brief(raw_path),
            )
        )
        return None

    # ============================================================
    # 数据来源处理
    # ============================================================

    async def _from_string_source(
        self, raw, name_hint: Optional[str], is_image: bool
    ) -> Optional[ExtractedResource]:
        if not isinstance(raw, str):
            return None
        s = raw.strip()
        if not s:
            return None
        s = html.unescape(s)

        low = s.lower()

        if low.startswith("base64://"):
            try:
                data = base64.b64decode(s[9:], validate=False)
            except Exception as e:
                logger.debug(f"[打印机] base64:// 解码失败: {e}")
                return None
            return await self._from_bytes(data, name_hint, is_image)

        if low.startswith("data:"):
            header, _, payload = s.partition(",")
            if not payload:
                return None
            mime_hint = header[5:].split(";")[0].strip() or None
            try:
                if ";base64" in header.lower():
                    data = base64.b64decode(payload, validate=False)
                else:
                    data = unquote_to_bytes(payload)
            except Exception as e:
                logger.debug(f"[打印机] data URI 解析失败: {e}")
                return None
            return await self._from_bytes(data, name_hint, is_image, mime_hint)

        if low.startswith("//"):
            s = f"https:{s}"

        if low.startswith(("http://", "https://", "//")):
            return await self._download_url(s, name_hint, is_image)

        if low.startswith("file://"):
            path = self._file_uri_to_path(s)
        else:
            path = s

        if path and os.path.isfile(path):
            try:
                data = await asyncio.to_thread(Path(path).read_bytes)
            except Exception as e:
                logger.warning(f"[打印机] 读取本地文件失败: {path}, {e}")
                return None
            return await self._from_bytes(
                data, name_hint or os.path.basename(path), is_image
            )

        return None

    async def _download_url(
        self, url: str, name_hint: Optional[str], is_image: bool
    ) -> Optional[ExtractedResource]:
        base_headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
            ),
            "Accept": "*/*",
        }
        referer = self._referer_for_url(url)
        headers = dict(base_headers)
        # 微信公众号图片（mmbiz.qpic.cn）通常需要 Referer，否则可能返回 403
        if referer == "https://mp.weixin.qq.com/":
            headers["Referer"] = referer

        content_type = ""
        data = None
        try:
            async with aiohttp.ClientSession() as session:
                for attempt in range(2):
                    try:
                        async with session.get(
                            url,
                            headers=headers,
                            timeout=aiohttp.ClientTimeout(total=self.timeout),
                        ) as resp:
                            status = resp.status
                            if (
                                status in (401, 403)
                                and attempt == 0
                                and referer
                                and headers.get("Referer") != referer
                            ):
                                headers = dict(base_headers)
                                headers["Referer"] = referer
                                continue
                            if status < 200 or status >= 300:
                                logger.warning(
                                    f"[打印机] 下载资源失败: HTTP {status}, url={_brief(url)}"
                                )
                                return None
                            content_type = (
                                (resp.headers.get("Content-Type") or "")
                                .split(";")[0]
                                .strip()
                            )
                            data = await resp.read()
                            break
                    except Exception as e:
                        if attempt == 0 and referer and headers.get("Referer") != referer:
                            headers = dict(base_headers)
                            headers["Referer"] = referer
                            continue
                        logger.warning(f"[打印机] 下载资源异常: url={_brief(url)}, {e}")
                        return None
        except Exception as e:
            logger.warning(f"[打印机] 下载资源异常: url={_brief(url)}, {e}")
            return None

        if not data:
            logger.warning(f"[打印机] 下载资源为空: url={_brief(url)}")
            return None

        filename = name_hint or self._filename_from_url(url)
        mime_hint = content_type if content_type else None
        return await self._from_bytes(data, filename, is_image, mime_hint)

    # ============================================================
    # OneBot 兜底
    # ============================================================

    async def _resolve_via_get_image(
        self, component, event, raw_file: Optional[str], name_hint: Optional[str]
    ) -> Optional[ExtractedResource]:
        file_id = (
            self._attr(component, "file_id")
            or self._attr(component, "id")
            or raw_file
        )
        if not isinstance(file_id, str) or not file_id.strip():
            return None
        file_id = file_id.strip()
        if file_id.startswith(("http://", "https://", "file://", "base64://", "data:")):
            return None
        if os.path.isfile(file_id):
            return None

        result = None
        bot = getattr(event, "bot", None)
        call_action = getattr(bot, "call_action", None)
        if callable(call_action):
            try:
                result = await call_action(action="get_image", file=file_id)
            except Exception as e:
                logger.warning(f"[打印机] OneBot get_image 调用失败: {e}")

        if not isinstance(result, dict) and self.onebot_service:
            try:
                result = await self.onebot_service.get_image(file_id)
            except Exception as e:
                logger.warning(f"[打印机] OneBot HTTP get_image 失败: {e}")

        if not isinstance(result, dict):
            return None
        if isinstance(result.get("data"), dict) and not any(
            k in result for k in ("file", "url", "base64")
        ):
            result = result["data"]

        b64 = result.get("base64")
        if isinstance(b64, str) and b64.strip():
            b64 = b64.strip()
            if b64.startswith("base64://"):
                b64 = b64[9:]
            try:
                data = base64.b64decode(b64, validate=False)
                res = await self._from_bytes(data, name_hint, is_image=True)
                if res:
                    return res
            except Exception as e:
                logger.debug(f"[打印机] get_image base64 解码失败: {e}")

        for key in ("file", "url"):
            res = await self._from_string_source(
                result.get(key), name_hint, is_image=True
            )
            if res:
                return res
        return None

    async def _resolve_group_file(
        self, component, event, name_hint: Optional[str]
    ) -> Optional[ExtractedResource]:
        if not self.onebot_service:
            return None
        group_id = None
        try:
            group_id = event.get_group_id()
        except Exception:
            pass
        if not group_id:
            return None

        file_id = self._attr(component, "file_id") or self._attr(component, "id")
        if not file_id:
            return None
        busid = self._attr(component, "busid") or 102
        try:
            file_url = await self.onebot_service.get_group_file_url(
                group_id=group_id,
                file_id=str(file_id),
                busid=busid if isinstance(busid, int) else 102,
            )
        except Exception as e:
            logger.warning(f"[打印机] 获取群文件URL失败: {e}")
            return None
        if not file_url:
            return None
        return await self._from_string_source(file_url, name_hint, is_image=False)

    # ============================================================
    # 落地到本地缓存
    # ============================================================

    async def _from_bytes(
        self,
        data: bytes,
        original_name: Optional[str],
        is_image: bool,
        mime_hint: Optional[str] = None,
    ) -> Optional[ExtractedResource]:
        if not data:
            return None

        original = self._safe_display_name(original_name)
        ext = os.path.splitext(original)[1].lower()
        mime = mime_hint if mime_hint and mime_hint != "application/octet-stream" else ""

        if is_image:
            sniffed = _sniff_image_ext(data)
            if sniffed:
                ext = sniffed
            elif ext not in IMAGE_EXTS:
                ext = self._ext_from_mime(mime) or ext or ".jpg"
            if not ext:
                ext = ".jpg"
            filename = self._image_display_name(original, ext)
            mime = IMAGE_MIME_BY_EXT.get(ext) or mime or "image/jpeg"
        else:
            if not ext and mime:
                ext = self._ext_from_mime(mime) or ""
            if not original:
                original = f"文件_{uuid.uuid4().hex[:6]}"
            filename = original if (not ext or original.lower().endswith(ext)) else f"{original}{ext}"
            mime = mimetypes.guess_type(filename)[0] or mime or "application/octet-stream"

        safe_name = self._safe_filename(filename)
        cached_path = os.path.join(self.cache_dir, f"{uuid.uuid4().hex[:8]}_{safe_name}")
        try:
            await asyncio.to_thread(Path(cached_path).write_bytes, data)
        except Exception as e:
            logger.error(f"[打印机] 写入缓存文件失败: {cached_path}, {e}")
            return None

        return ExtractedResource(
            type=PrintResourceType.IMAGE if is_image else PrintResourceType.FILE,
            url=cached_path,
            filename=filename,
            mime_type=mime,
        )

    # ============================================================
    # 小工具
    # ============================================================

    @staticmethod
    def _attr(component, name: str):
        try:
            value = getattr(component, name, None)
        except Exception:
            value = None
        if isinstance(value, str):
            value = value.strip()
        return value if value else None

    def _first_attr(self, component, names) -> Optional[str]:
        for name in names:
            value = self._attr(component, name)
            if isinstance(value, str) and value:
                return value
        return None

    def _get_raw_file(self, component) -> Optional[str]:
        raw_file = self._attr(component, "file_")
        if raw_file:
            return raw_file

        data = getattr(component, "__dict__", {}) or {}
        if "file" in data:
            value = data.get("file")
            if isinstance(value, str) and value.strip():
                return value.strip()
            return None

        # AstrBot File.file 是 property，异步上下文中读它可能触发同步下载警告；
        # 只有非 property 的 file 字段才直接读取。
        if not isinstance(getattr(type(component), "file", None), property):
            value = self._attr(component, "file")
            if isinstance(value, str) and value:
                return value
        return None

    @staticmethod
    def _file_uri_to_path(uri: str) -> str:
        parsed = urlparse(uri)
        path = url2pathname(unquote(parsed.path))
        if os.name == "nt" and re.match(r"^/[A-Za-z]:", path):
            path = path[1:]
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            path = f"//{parsed.netloc}{path}"
        return path

    @staticmethod
    def _filename_from_url(url: str) -> str:
        try:
            path = unquote(urlparse(url).path)
            name = os.path.basename(path.rstrip("/"))
            return name or ""
        except Exception:
            return ""

    @staticmethod
    def _safe_display_name(name: Optional[str]) -> str:
        if not name:
            return ""
        value = str(name).replace("\\", "/").split("/")[-1].strip()
        value = re.sub(r'[\x00-\x1f]', "", value)
        return value[:120]

    @staticmethod
    def _safe_filename(name: str) -> str:
        value = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(". ")
        return value[:150] or "file"

    @classmethod
    def _image_display_name(cls, original: str, ext: str) -> str:
        stem = os.path.splitext(original)[0] if original else ""
        if stem.lower() in GENERIC_NAME_HINTS:
            stem = f"图片_{uuid.uuid4().hex[:6]}"
        return f"{stem}{ext}"

    @staticmethod
    def _ext_from_mime(mime: str) -> Optional[str]:
        if not mime:
            return None
        # 常见图片 MIME 优先走固定映射
        for ext, image_mime in IMAGE_MIME_BY_EXT.items():
            if mime == image_mime:
                return ext
        return mimetypes.guess_extension(mime.split(";")[0].strip())

    @staticmethod
    def _platform_name(event) -> str:
        try:
            return event.get_platform_name()
        except Exception:
            return "unknown"

    @staticmethod
    def _referer_for_url(url: str) -> Optional[str]:
        try:
            host = (urlparse(url).hostname or "").lower()
        except Exception:
            return None
        if host.endswith("mmbiz.qpic.cn") or host.endswith("weixin.qq.com"):
            return "https://mp.weixin.qq.com/"
        if host.endswith("qq.com") or host.endswith("qq.com.cn"):
            return "https://q.qq.com/"
        return None

    @classmethod
    def _is_onebot_platform(cls, event) -> bool:
        name = (cls._platform_name(event) or "").lower()
        if "aiocqhttp" in name or "onebot" in name:
            return True
        if name in ("", "unknown"):
            bot = getattr(event, "bot", None)
            return callable(getattr(bot, "call_action", None))
        return False
