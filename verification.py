"""
打印算术验证模块
负责 LLM 触发打印时的算术验证码生成与校验，支持信任窗口
"""
import random
import time
from dataclasses import dataclass, field
from typing import Optional

from astrbot.api import logger


@dataclass
class PrintVerification:
    """待处理的打印验证会话"""

    user_id: str
    session_key: str
    resources: list  # list of ExtractedResource / dict
    correct_answer: int
    created_at: float
    max_attempts: int = 3
    timeout: int = 120
    attempts: int = 0
    verified: bool = False
    status: str = "pending"  # pending | verified | failed | timeout | printed


class VerificationManager:
    """打印验证码管理器（含信任窗口）"""

    def __init__(self):
        self._pending: dict[str, PrintVerification] = {}
        self._trusted: dict[str, float] = {}  # session_key → 信任到期时间戳

    # ── 算术题生成 ──────────────────────────

    @staticmethod
    def generate_question() -> tuple[str, int]:
        a = random.randint(1, 20)
        b = random.randint(1, 20)
        op = random.choice(["+", "-", "*"])
        if op == "+":
            answer = a + b
        elif op == "-":
            if a < b:
                a, b = b, a
            answer = a - b
        else:
            answer = a * b
        return f"{a} {op} {b} = ?", answer

    # ── 信任窗口 ──────────────────────────

    def is_trusted(self, session_key: str) -> bool:
        """会话是否在信任窗口内"""
        deadline = self._trusted.get(session_key)
        if deadline is None:
            return False
        if time.time() > deadline:
            del self._trusted[session_key]
            return False
        return True

    def grant_trust(self, session_key: str, window_seconds: int = 300):
        """授予信任窗口"""
        self._trusted[session_key] = time.time() + window_seconds
        logger.info(
            f"[打印机验证] 信任窗口授予: session={session_key[:20]}..., "
            f"window={window_seconds}s"
        )

    def revoke_trust(self, session_key: str):
        self._trusted.pop(session_key, None)

    # ── 验证生命周期 ──────────────────────────

    def create_verification(
        self,
        session_key: str,
        user_id: str,
        resources: list,
        timeout: int = 120,
        max_attempts: int = 3,
    ) -> str:
        """创建验证会话，返回算术题文本"""
        question, answer = self.generate_question()
        self._pending[session_key] = PrintVerification(
            user_id=user_id,
            session_key=session_key,
            resources=resources,
            correct_answer=answer,
            created_at=time.time(),
            timeout=timeout,
            max_attempts=max_attempts,
        )
        logger.info(
            f"[打印机验证] 创建: session={session_key[:20]}..., "
            f"q={question}, a={answer}"
        )
        return question

    def check_answer(self, session_key: str, user_answer: int) -> tuple[bool, str, str]:
        """校验答案。返回 (是否正确, 提示消息, status)

        status: "correct" | "wrong" | "timeout" | "maxed_out" | "no_pending"
        正确时不删除 pending（留给轮询消费），status 已设为 verified。
        """
        verification = self._pending.get(session_key)
        if not verification or verification.status in ("verified", "printed", "failed", "timeout"):
            return False, "⏰ 没有待验证的打印请求，请重新发起打印。", "no_pending"

        elapsed = time.time() - verification.created_at
        if elapsed > verification.timeout:
            verification.status = "timeout"
            logger.info(f"[打印机验证] 超时: session={session_key[:20]}...")
            return False, (
                f"⏰ 验证已超时（{verification.timeout // 60}分钟），打印请求已取消。请重新发起打印。"
            ), "timeout"

        verification.attempts += 1

        if user_answer == verification.correct_answer:
            verification.verified = True
            verification.status = "verified"
            logger.info(f"[打印机验证] 通过: session={session_key[:20]}...")
            return True, "✅ 验证通过！正在打印...", "correct"

        remaining = verification.max_attempts - verification.attempts
        if remaining <= 0:
            verification.status = "failed"
            logger.info(f"[打印机验证] 次数耗尽: session={session_key[:20]}...")
            return False, (
                f"❌ 答案错误，已达到最大尝试次数（{verification.max_attempts}次），"
                f"打印请求已取消。请重新发起打印。"
            ), "maxed_out"

        logger.info(
            f"[打印机验证] 错误: session={session_key[:20]}..., 剩余={remaining}"
        )
        return False, (
            f"❌ 答案错误，还剩 {remaining} 次机会，请重新输入正确答案。\n"
            f"（超时剩余: {int(verification.timeout - elapsed)}秒）"
        ), "wrong"

    # ── 查询 ──────────────────────────

    def get(self, session_key: str) -> Optional[PrintVerification]:
        """获取验证会话（含超时自动标记）"""
        verification = self._pending.get(session_key)
        if not verification:
            return None
        if verification.status in ("failed", "timeout", "printed"):
            return verification
        if time.time() - verification.created_at > verification.timeout:
            verification.status = "timeout"
            return verification
        return verification

    def get_pending(self, session_key: str) -> Optional[PrintVerification]:
        """获取待验证会话（仅 status=pending 或 verified）"""
        v = self.get(session_key)
        if v and v.status in ("pending", "verified"):
            return v
        return None

    def mark_printed(self, session_key: str):
        """标记已打印"""
        v = self._pending.get(session_key)
        if v:
            v.status = "printed"

    def cleanup(self, session_key: str):
        """清理验证会话及信任"""
        self._pending.pop(session_key, None)
        self._trusted.pop(session_key, None)
