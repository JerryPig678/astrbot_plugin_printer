"""
本地打印服务模块

插件与 CUPS 同机运行时，直接通过 lp/lpstat 调用本地 CUPS，
并通过 LibreOffice 将 Office 文档转换为 PDF 后打印。
"""
import asyncio
import base64
import json
import mimetypes
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, unquote_to_bytes, urlparse
from urllib.request import url2pathname

import aiohttp

from astrbot.api import logger

from .config import (
    ExtractedResource,
    PrintErrorCode,
    PrintOptions,
    PrintResponse,
)

OFFICE_EXTS = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"}
OFFICE_MIMES = {
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
IMAGE_MIME_BY_EXT = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}


def _file_uri_to_path(uri: str) -> str:
    parsed = urlparse(uri)
    path = url2pathname(unquote(parsed.path))
    if os.name == "nt" and re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    if parsed.netloc and parsed.netloc not in ("", "localhost"):
        path = f"//{parsed.netloc}{path}"
    return path


class PrintService:
    """直接调用本机 CUPS 的打印服务。"""

    def __init__(self, temp_dir: str = "data/printer_cache/spool", timeout: int = 120):
        self.temp_dir = os.path.abspath(temp_dir)
        self.timeout = timeout
        os.makedirs(self.temp_dir, exist_ok=True)

    # ============================================================
    # 对外接口
    # ============================================================

    async def send_print_request(
        self,
        resource: ExtractedResource,
        sender,  # PrintSender，仅保留签名兼容
        options: PrintOptions,
    ) -> PrintResponse:
        temp_files: list[str] = []
        converted_dir: Optional[str] = None
        try:
            local_path, is_temp = await self._resolve_to_local_file(resource)
            if is_temp:
                temp_files.append(local_path)

            file_to_print = local_path
            if self._is_office_file(local_path, resource):
                logger.info(f"[打印机] 检测到 Office 文档，转换 PDF: {local_path}")
                file_to_print = await self._convert_office_to_pdf(local_path)
                temp_files.append(file_to_print)
                converted_dir = os.path.dirname(file_to_print)

            logger.info(
                f"[打印机] 提交本地 CUPS 任务: {resource.filename}, "
                f"双面={'是' if options.duplex else '否'}, 文件={file_to_print}"
            )
            return await self._execute_print(file_to_print, options)
        except Exception as e:
            logger.error(f"[打印机] 打印失败: {e}")
            return PrintResponse(
                success=False,
                message=str(e) or "打印失败",
                error_code=PrintErrorCode.PRINT_FAILED,
                error_detail=str(e),
            )
        finally:
            for path in temp_files:
                try:
                    if os.path.isfile(path):
                        os.remove(path)
                except Exception:
                    pass
            if converted_dir and os.path.basename(converted_dir).startswith("conv_"):
                try:
                    shutil.rmtree(converted_dir, ignore_errors=True)
                except Exception:
                    pass

    async def get_printers(self) -> list:
        lpstat = shutil.which("lpstat") or "lpstat"
        try:
            rc, stdout, stderr = await self._run_command([lpstat, "-p", "-d"], 5)
        except Exception as e:
            logger.error(f"[打印机] 获取打印机列表失败: {e}")
            return []
        if rc != 0:
            logger.error(f"[打印机] lpstat -p -d 失败: {stderr.strip()}")
            return []
        return self._parse_printers(stdout)

    async def get_default_printer(self) -> Optional[str]:
        lpstat = shutil.which("lpstat") or "lpstat"
        try:
            rc, stdout, _ = await self._run_command([lpstat, "-d"], 5)
        except Exception:
            return None
        if rc != 0:
            return None
        match = re.search(
            r"(?:system default destination:\s*|系统默认目标[：:]\s*)(\S+)",
            stdout,
            re.IGNORECASE,
        )
        return match.group(1) if match else None

    async def get_job_status(self, job_id: str) -> Optional[dict]:
        lpstat = shutil.which("lpstat") or "lpstat"
        try:
            rc, stdout, _ = await self._run_command([lpstat, "-l", "-o", job_id], 5)
        except Exception as e:
            logger.error(f"[打印机] 获取任务状态失败: {e}")
            return None
        text = stdout.strip()
        if rc == 0 and text:
            return {"success": True, "jobId": job_id, "status": text}
        return None

    async def get_all_jobs(self) -> list:
        lpstat = shutil.which("lpstat") or "lpstat"
        try:
            rc, stdout, _ = await self._run_command([lpstat, "-o"], 5)
        except Exception as e:
            logger.error(f"[打印机] 获取任务列表失败: {e}")
            return []
        if rc != 0:
            return []

        jobs = []
        for line in stdout.splitlines():
            line = line.strip()
            if not line:
                continue

            # 英文: printer user 123 ... pending/processing/held
            en = re.match(
                r"^(\S+)\s+(\S+)\s+(\d+)\s+.*?(pending|processing|held|completed|canceled)",
                line,
                re.IGNORECASE,
            )
            if en:
                jobs.append({
                    "id": f"{en.group(1)}-{en.group(3)}",
                    "name": en.group(2),
                    "status": en.group(4).lower(),
                })
                continue

            # 中文: 打印机-123 用户名 ...
            cn = re.match(r"^(\S+)-(\d+)\s+", line)
            if cn:
                status = "pending"
                if "打印中" in line or "processing" in line.lower():
                    status = "processing"
                elif "保持" in line or "held" in line.lower():
                    status = "held"
                jobs.append({"id": f"{cn.group(1)}-{cn.group(2)}", "status": status})
                continue

            simple = re.match(r"^(\S+-\d+)\s+\S+\s+\d+\s+", line)
            if simple:
                jobs.append({"id": simple.group(1), "status": "pending"})
        return jobs

    async def cancel_job(self, job_id: str) -> bool:
        cancel = shutil.which("cancel") or "cancel"
        try:
            rc, _, _ = await self._run_command([cancel, job_id], 10)
            return rc == 0
        except Exception as e:
            logger.error(f"[打印机] 取消任务失败 ({job_id}): {e}")
            return False

    async def health_check(self) -> bool:
        if not shutil.which("lp"):
            return False
        lpstat = shutil.which("lpstat") or "lpstat"
        try:
            rc, stdout, _ = await self._run_command([lpstat, "-r"], 5)
        except Exception as e:
            logger.error(f"[打印机] 健康检查失败: {e}")
            return False
        text = stdout.lower()
        if "not running" in text or "未运行" in text:
            return False
        return rc == 0

    # ============================================================
    # 资源落地
    # ============================================================

    async def _resolve_to_local_file(self, resource: ExtractedResource) -> tuple[str, bool]:
        """把资源统一转为本地文件路径，返回 (路径, 是否为临时文件)。"""
        raw = (resource.url or "").strip()
        if not raw:
            raise ValueError("资源没有可用的本地路径或 URL")

        low = raw.lower()

        if low.startswith("data:"):
            header, _, payload = raw.partition(",")
            if not payload:
                raise ValueError("无效的 data URI")
            mime = header[5:].split(";")[0].strip() or None
            if ";base64" in header.lower():
                data = base64.b64decode(payload, validate=False)
            else:
                data = unquote_to_bytes(payload)
            path = self._write_temp_bytes(data, resource.filename, resource.type.value == "image", mime)
            return path, True

        if low.startswith("base64://"):
            data = base64.b64decode(raw[9:], validate=False)
            path = self._write_temp_bytes(data, resource.filename, resource.type.value == "image")
            return path, True

        path = _file_uri_to_path(raw) if low.startswith("file://") else raw
        if os.path.isfile(path):
            return path, False

        if low.startswith(("http://", "https://")):
            return await self._download_to_temp(raw, resource), True

        raise FileNotFoundError(f"找不到文件: {raw[:120]}")

    def _write_temp_bytes(
        self,
        data: bytes,
        filename: Optional[str],
        is_image: bool,
        mime_hint: Optional[str] = None,
    ) -> str:
        name = os.path.basename((filename or "").replace("\\", "/")) or ("图片" if is_image else "文件")
        ext = os.path.splitext(name)[1].lower()
        if not ext and mime_hint:
            ext = mimetypes.guess_extension(mime_hint) or ""
        elif is_image and ext not in IMAGE_MIME_BY_EXT:
            ext = mimetypes.guess_extension(mime_hint or "") or ext or ".jpg"
        if not ext and is_image:
            ext = ".jpg"
        safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(". ") or "file"
        if ext and not safe.lower().endswith(ext):
            safe = f"{safe}{ext}"
        path = os.path.join(self.temp_dir, f"{uuid.uuid4().hex[:8]}_{safe}")
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    async def _download_to_temp(self, url: str, resource: ExtractedResource) -> str:
        logger.info(f"[打印机] 下载资源: {url[:120]}")
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
            ),
            "Accept": "*/*",
        }
        async with aiohttp.ClientSession() as session:
            async with session.get(
                url,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=60),
            ) as resp:
                if resp.status < 200 or resp.status >= 300:
                    raise RuntimeError(f"下载资源失败: HTTP {resp.status}")
                data = await resp.read()
                content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip()

        if not data:
            raise RuntimeError("下载的资源为空")

        filename = resource.filename
        if not filename:
            try:
                filename = os.path.basename(unquote(urlparse(url).path).rstrip("/"))
            except Exception:
                filename = ""
        is_image = resource.type.value == "image"
        mime = resource.mime_type or content_type or None
        return self._write_temp_bytes(data, filename, is_image, mime)

    # ============================================================
    # Office 转 PDF
    # ============================================================

    def _is_office_file(self, path: str, resource: ExtractedResource) -> bool:
        ext = os.path.splitext(path)[1].lower()
        if ext in OFFICE_EXTS:
            return True
        if resource.filename:
            if os.path.splitext(resource.filename)[1].lower() in OFFICE_EXTS:
                return True
        return bool(resource.mime_type and resource.mime_type in OFFICE_MIMES)

    async def _convert_office_to_pdf(self, input_path: str) -> str:
        office = shutil.which("soffice") or shutil.which("libreoffice")
        if not office:
            raise RuntimeError(
                "未安装 LibreOffice，无法打印 Office 文档。请运行: apt install libreoffice"
            )

        outdir = os.path.join(self.temp_dir, f"conv_{uuid.uuid4().hex[:8]}")
        os.makedirs(outdir, exist_ok=True)
        safe_input = os.path.join(outdir, f"office_input{os.path.splitext(input_path)[1].lower()}")
        await asyncio.to_thread(shutil.copyfile, input_path, safe_input)

        profile = os.path.join(tempfile.gettempdir(), f"astrbot_lo_{uuid.uuid4().hex[:8]}")
        cmd = [
            office,
            "--headless",
            "--norestore",
            "--nologo",
            "--nodefault",
            "--nofirststartwizard",
            f"-env:UserInstallation=file://{profile}",
            "--convert-to",
            "pdf",
            "--outdir",
            outdir,
            safe_input,
        ]

        try:
            rc, stdout, stderr = await self._run_command(cmd, 120)
            if rc != 0:
                raise RuntimeError(f"Office 文档转换失败: {stderr.strip() or stdout.strip()}")
            expected = os.path.join(outdir, "office_input.pdf")
            if os.path.isfile(expected):
                return expected
            pdfs = sorted(
                Path(outdir).glob("*.pdf"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if pdfs:
                return str(pdfs[0])
            raise RuntimeError(f"Office 文档转换未生成 PDF: {stderr.strip() or stdout.strip()}")
        except Exception:
            shutil.rmtree(outdir, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(profile, ignore_errors=True)

    # ============================================================
    # lp 执行
    # ============================================================

    def _build_lp_args(self, file_path: str, options: PrintOptions) -> list[str]:
        args = [shutil.which("lp") or "lp"]
        if options.printer_name:
            args.extend(["-d", options.printer_name])
        if options.copies and options.copies > 1:
            copies = min(max(int(options.copies), 1), 999)
            args.extend(["-n", str(copies)])
        if options.paper_size:
            args.extend(["-o", f"media={options.paper_size}"])
        if options.color is False:
            args.extend(["-o", "ColorModel=Gray"])
        if options.orientation == "landscape":
            args.extend(["-o", "landscape"])
        if options.duplex:
            args.extend(["-o", "sides=two-sided-long-edge"])
        args.append(file_path)
        return args

    async def _execute_print(self, file_path: str, options: PrintOptions) -> PrintResponse:
        args = self._build_lp_args(file_path, options)
        logger.info(f"[打印机] 执行命令: {' '.join(args)}")

        try:
            rc, stdout, stderr = await self._run_command(args, self.timeout)
        except Exception as e:
            return PrintResponse(
                success=False,
                message=f"打印命令执行失败: {e}",
                error_code=PrintErrorCode.PRINT_FAILED,
                error_detail=str(e),
            )

        if stderr.strip():
            logger.info(f"[打印机] lp stderr: {stderr.strip()}")

        if rc != 0:
            error = stderr.strip() or stdout.strip() or f"lp 退出码 {rc}"
            return PrintResponse(
                success=False,
                message="打印命令执行失败",
                error_code=PrintErrorCode.PRINT_FAILED,
                error_detail=error,
            )

        match = re.search(r"request id is\s+(\S+)", stdout, re.IGNORECASE) or re.search(
            r"(?:请求\s*ID\s*为|请求ID为)\s*[:：]?\s*(\S+)", stdout
        )
        if not match:
            logger.error(f"[打印机] 未获取到任务ID, stdout: {stdout}")
            return PrintResponse(
                success=False,
                message="打印任务提交失败",
                error_code=PrintErrorCode.PRINT_FAILED,
                error_detail=f"lp 输出: {stdout or '(空)'}",
            )

        job_id = match.group(1).strip(".,;。；)")
        logger.info(f"[打印机] 打印任务已提交: {job_id}")
        return PrintResponse(
            success=True,
            message=f"打印任务已提交，任务ID: {job_id}",
            job_id=job_id,
        )

    async def _run_command(self, args: list[str], timeout: int) -> tuple[int, str, str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            raise RuntimeError(f"未找到命令: {args[0]}，请确认已安装 CUPS 客户端(cups-client)")

        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
            raise RuntimeError(f"命令执行超时: {args[0]}")

        return (
            proc.returncode if proc.returncode is not None else 1,
            out.decode("utf-8", "replace"),
            err.decode("utf-8", "replace"),
        )

    # ============================================================
    # lpstat 解析
    # ============================================================

    def _parse_printers(self, output: str) -> list:
        default_match = re.search(
            r"(?:system default destination:\s*|系统默认目标[：:]\s*)(\S+)",
            output,
            re.IGNORECASE,
        )
        default_printer = default_match.group(1) if default_match else ""

        printers = []
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if not line:
                continue

            m = re.match(r"^printer\s+(\S+)\s+is\s+(\w+)", line, re.IGNORECASE)
            if m:
                printers.append(self._build_printer_info(m.group(1), m.group(2), default_printer))
                continue

            m = re.match(r"^打印机\s+(\S+)\s+目前(空闲|打印中|已禁用|已停止)", line)
            if m:
                printers.append(self._build_printer_info(m.group(1), m.group(2), default_printer))
                continue

            m = re.match(
                r"^printer\s+(\S+)\s+(idle|printing|disabled|enabled|stopped)",
                line,
                re.IGNORECASE,
            )
            if m:
                printers.append(self._build_printer_info(m.group(1), m.group(2), default_printer))
        return printers

    def _build_printer_info(self, name: str, status_raw: str, default_printer: str) -> dict:
        is_chinese = bool(re.search(r"[\u4e00-\u9fff]", status_raw))
        if is_chinese:
            available = status_raw in ("空闲", "打印中")
            status = status_raw
        else:
            lower = status_raw.lower()
            available = lower in ("idle", "printing")
            status = {
                "idle": "空闲",
                "printing": "打印中",
                "disabled": "已禁用",
                "enabled": "已启用",
                "stopped": "已停止",
            }.get(lower, lower)
        return {
            "name": name,
            "isAvailable": available,
            "status": status,
            "isDefault": name == default_printer,
        }


class OneBotFileService:
    def __init__(self, http_url: str, token: str = ""):
        self.http_url = http_url.rstrip("/")
        self.token = token

    def _headers(self) -> dict:
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    async def get_group_file_url(
        self,
        group_id: str,
        file_id: str,
        busid: int = 102
    ) -> Optional[str]:
        url = f"{self.http_url}/get_group_file_url"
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
                    headers=self._headers(),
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

    async def get_image(self, file_id: str) -> Optional[dict]:
        """通过 OneBot HTTP 接口获取图片信息（本地路径 / URL / base64）。"""
        url = f"{self.http_url}/get_image"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    json={"file": file_id},
                    headers=self._headers(),
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as response:
                    data = await response.json()
                    if isinstance(data, dict):
                        inner = data.get("data")
                        if isinstance(inner, dict) and any(
                            k in inner for k in ("file", "url", "base64")
                        ):
                            return inner
                    logger.info(f"[打印机] get_image 响应异常: {json.dumps(data)[:200]}")
                    return None
        except Exception as e:
            logger.error(f"[打印机] get_image 请求失败: {e}")
            return None
