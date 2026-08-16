"""
打印插件配置定义
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class PrintResourceType(Enum):
    IMAGE = "image"
    FILE = "file"


class PrintErrorCode(Enum):
    INVALID_REQUEST = "INVALID_REQUEST"
    UNSUPPORTED_TYPE = "UNSUPPORTED_TYPE"
    DOWNLOAD_FAILED = "DOWNLOAD_FAILED"
    PRINTER_UNAVAILABLE = "PRINTER_UNAVAILABLE"
    PRINT_FAILED = "PRINT_FAILED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    UNSUPPORTED_FORMAT = "UNSUPPORTED_FORMAT"


@dataclass
class PrintOptions:
    printer_name: Optional[str] = None
    copies: int = 1
    paper_size: Optional[str] = None
    color: bool = True
    orientation: Optional[str] = None


@dataclass
class PrintSender:
    user_id: str
    nickname: Optional[str] = None
    platform: str = "aiocqhttp"
    group_id: Optional[str] = None


@dataclass
class PrintRequest:
    type: PrintResourceType
    url: str
    filename: Optional[str] = None
    mime_type: Optional[str] = None
    sender: Optional[PrintSender] = None
    timestamp: int = 0
    options: Optional[PrintOptions] = None


@dataclass
class PrintResponse:
    success: bool
    message: str
    job_id: Optional[str] = None
    error_code: Optional[PrintErrorCode] = None
    error_detail: Optional[str] = None


@dataclass
class ExtractedResource:
    type: PrintResourceType
    url: str
    filename: Optional[str] = None
    mime_type: Optional[str] = None


@dataclass
class CachedMessage:
    resources: list
    timestamp: int
    user_id: str
    username: Optional[str] = None
    group_id: Optional[str] = None
    message_id: str = ""


@dataclass
class DuplexSession:
    session_id: str
    user_id: str
    group_id: Optional[str]
    filename: str
    total_pages: int
    is_odd: bool
    created_at: int
    step: str = "waiting_even"


@dataclass
class PrinterConfig:
    server_url: str = "http://localhost:3000"
    enabled: bool = True
    auto_print: bool = False
    print_command: str = "打印"
    default_printer: str = ""
    allowed_users: list = field(default_factory=list)
    allowed_groups: list = field(default_factory=list)
    target_groups: list = field(default_factory=list)
    copies: int = 1
    color: bool = True
    max_file_size: int = 10
    notify_on_success: bool = True
    notify_on_failure: bool = True
    cache_timeout: int = 300
    duplex_mode: bool = True
    onebot_http_url: str = "http://127.0.0.1:3001"
    onebot_token: str = ""
    bot_id: str = ""
    verification_enabled: bool = True
    verification_timeout: int = 120
    verification_trust_window: int = 300

    @classmethod
    def from_dict(cls, config: dict) -> "PrinterConfig":
        return cls(
            server_url=config.get("server_url", "http://localhost:3000"),
            enabled=config.get("enabled", True),
            auto_print=config.get("auto_print", False),
            print_command=config.get("print_command", "打印"),
            default_printer=config.get("default_printer", ""),
            allowed_users=config.get("allowed_users", []) or [],
            allowed_groups=config.get("allowed_groups", []) or [],
            target_groups=config.get("target_groups", []) or [],
            copies=config.get("copies", 1),
            color=config.get("color", True),
            max_file_size=config.get("max_file_size", 10),
            notify_on_success=config.get("notify_on_success", True),
            notify_on_failure=config.get("notify_on_failure", True),
            cache_timeout=config.get("cache_timeout", 300),
            duplex_mode=config.get("duplex_mode", True),
            onebot_http_url=config.get("onebot_http_url", "http://127.0.0.1:3001"),
            onebot_token=config.get("onebot_token", ""),
            bot_id=config.get("bot_id", ""),
            verification_enabled=config.get("verification_enabled", True),
            verification_timeout=config.get("verification_timeout", 120),
            verification_trust_window=config.get("verification_trust_window", 300),
        )
