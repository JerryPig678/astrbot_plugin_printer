"""
缓存管理模块
负责管理待打印资源的缓存
"""
import json
import os
import time
from dataclasses import asdict
from typing import Optional

from astrbot.api import logger

from .config import CachedMessage, ExtractedResource, PrintResourceType


class CacheManager:
    def __init__(self, cache_dir: str, cache_timeout: int, fixed_cache_id: str = "print-cache"):
        self.cache_dir = cache_dir
        self.cache_timeout = cache_timeout * 1000
        self.fixed_cache_id = fixed_cache_id
        self._ensure_cache_dir()

    def _ensure_cache_dir(self):
        if not os.path.exists(self.cache_dir):
            os.makedirs(self.cache_dir, exist_ok=True)
            logger.info(f"[打印机] 创建缓存目录: {self.cache_dir}")

    def _get_cache_file_path(self, key: str) -> str:
        return os.path.join(self.cache_dir, f"{key}.json")

    def get_cache_key(self, group_id: Optional[str], user_id: str, use_fixed: bool = False) -> str:
        if use_fixed and self.fixed_cache_id:
            return self.fixed_cache_id
        return group_id or user_id or "default"

    def load_cache(self, key: str) -> list:
        file_path = self._get_cache_file_path(key)
        try:
            if not os.path.exists(file_path):
                return []
            with open(file_path, "r", encoding="utf-8") as f:
                messages = json.load(f)
            now = int(time.time() * 1000)
            valid_messages = []
            expired_messages = []
            for msg in messages:
                cached = self._dict_to_cached_message(msg)
                if now - msg.get("timestamp", 0) <= self.cache_timeout:
                    valid_messages.append(cached)
                else:
                    expired_messages.append(cached)
            if expired_messages:
                self._cleanup_messages(expired_messages)
                if valid_messages:
                    self.save_cache(key, valid_messages)
                else:
                    self.clear_cache(key, cleanup_media=False)
            return valid_messages
        except Exception as e:
            logger.error(f"[打印机] 加载缓存失败: {e}")
            return []

    def save_cache(self, key: str, messages: list):
        try:
            self._ensure_cache_dir()
            file_path = self._get_cache_file_path(key)
            data = [self._cached_message_to_dict(msg) for msg in messages]
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"[打印机] 保存缓存失败: {e}")

    def add_message(self, key: str, message: CachedMessage) -> list:
        messages = self.load_cache(key)
        messages.append(message)
        self.save_cache(key, messages)
        logger.info(f"[打印机] 已缓存 {len(message.resources)} 个资源")
        return messages

    def remove_messages(self, key: str, indices: set) -> list:
        messages = self.load_cache(key)
        removed = [msg for idx, msg in enumerate(messages) if idx in indices]
        updated = [msg for idx, msg in enumerate(messages) if idx not in indices]
        self._cleanup_messages(removed)
        if not updated:
            self.clear_cache(key, cleanup_media=False)
        else:
            self.save_cache(key, updated)
        return updated

    def clear_cache(self, key: str, cleanup_media: bool = True):
        file_path = self._get_cache_file_path(key)
        try:
            if cleanup_media and os.path.exists(file_path):
                try:
                    with open(file_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    urls = [
                        r.get("url")
                        for msg in data
                        for r in msg.get("resources", [])
                    ]
                    self._cleanup_urls(urls)
                except Exception:
                    pass
            if os.path.exists(file_path):
                os.remove(file_path)
            logger.info(f"[打印机] 缓存已清除: {key}")
        except Exception as e:
            logger.error(f"[打印机] 清除缓存失败: {e}")

    def _cleanup_messages(self, messages: list):
        urls = [
            getattr(r, "url", None)
            for msg in messages
            for r in getattr(msg, "resources", [])
        ]
        self._cleanup_urls(urls)

    def _cleanup_urls(self, urls: list):
        """只清理本插件 media 目录下的缓存文件，避免误删原始文件。"""
        media_dir = os.path.abspath(os.path.join(self.cache_dir, "media"))
        for raw in urls:
            if not isinstance(raw, str) or not raw or raw.startswith("file://"):
                continue
            path = os.path.abspath(raw)
            try:
                if os.path.commonpath([media_dir, path]) != media_dir:
                    continue
            except ValueError:
                continue
            if os.path.isfile(path):
                try:
                    os.remove(path)
                except OSError:
                    pass

    def get_all_resources(self, messages: list) -> list:
        all_resources = []
        for msg_idx, msg in enumerate(messages):
            for resource in msg.resources:
                all_resources.append({
                    "resource": resource,
                    "message": msg,
                    "message_index": msg_idx
                })
        return all_resources

    def _dict_to_cached_message(self, data: dict) -> CachedMessage:
        resources = []
        for r in data.get("resources", []):
            type_val = r.get("type")
            if isinstance(type_val, str):
                try:
                    resource_type = PrintResourceType(type_val)
                except ValueError:
                    resource_type = PrintResourceType.FILE
            else:
                resource_type = type_val
            resources.append(ExtractedResource(
                type=resource_type,
                url=r.get("url"),
                filename=r.get("filename"),
                mime_type=r.get("mime_type")
            ))
        return CachedMessage(
            resources=resources,
            timestamp=data.get("timestamp", 0),
            user_id=data.get("user_id", ""),
            username=data.get("username"),
            group_id=data.get("group_id"),
            message_id=data.get("message_id", "")
        )

    def _cached_message_to_dict(self, msg: CachedMessage) -> dict:
        return {
            "resources": [
                {
                    "type": r.type.value if hasattr(r.type, "value") else r.type,
                    "url": r.url,
                    "filename": r.filename,
                    "mime_type": r.mime_type
                }
                for r in msg.resources
            ],
            "timestamp": msg.timestamp,
            "user_id": msg.user_id,
            "username": msg.username,
            "group_id": msg.group_id,
            "message_id": msg.message_id
        }
