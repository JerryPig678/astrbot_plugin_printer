"""
打印算术验证模块
负责 LLM 触发打印时的算术验证码生成与校验
"""
import random
import time
from dataclasses import dataclass
from typing import Optional

from astrbot.api import logger

from .config import ExtractedResource


@dataclass
class PrintVerification:
    """待处理的打印验证会话"""
    user_id: str
    session_key: str
    resources: list  # list of ExtractedResource
    correct_answer: int
    created_at: float
    attempts: int = 0
    max_attempts: int = 3
    timeout: int = 120


class VerificationManager:
    """打印验证码管理器"""

    def __init__(self):
        self._pending: dict[str, PrintVerification] = {}

    @staticmethod
    def generate_question() -> tuple[str, int]:
        """生成随机算术题。返回 (问题文本, 正确答案)"""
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

        question = f"{a} {op} {b} = ?"
        return question, answer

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
        verification = PrintVerification(
            user_id=user_id,
            session_key=session_key,
            resources=resources,
            correct_answer=answer,
            created_at=time.time(),
            timeout=timeout,
            max_attempts=max_attempts,
        )
        self._pending[session_key] = verification
        logger.info(
            f"[打印机验证] 创建验证: session={session_key[:20]}..., "
            f"question={question}, answer={answer}"
        )
        return question

    def check_answer(self, session_key: str, user_answer: int) -> tuple[bool, str]:
        """校验答案。返回 (是否正确, 提示消息)"""
        verification = self._pending.get(session_key)
        if not verification:
            return False, "⏰ 没有待验证的打印请求，请重新发起打印。"

        # 超时检查
        elapsed = time.time() - verification.created_at
        if elapsed > verification.timeout:
            del self._pending[session_key]
            logger.info(f"[打印机验证] 验证超时: session={session_key[:20]}...")
            return False, "⏰ 验证已超时（2分钟），打印请求已取消。请重新发起打印。"

        verification.attempts += 1

        if user_answer == verification.correct_answer:
            logger.info(f"[打印机验证] 验证通过: session={session_key[:20]}...")
            del self._pending[session_key]
            return True, "✅ 验证通过！正在打印..."

        remaining = verification.max_attempts - verification.attempts

        if remaining <= 0:
            del self._pending[session_key]
            logger.info(f"[打印机验证] 验证失败(超过最大尝试): session={session_key[:20]}...")
            return False, (
                f"❌ 答案错误，已达到最大尝试次数（{verification.max_attempts}次），"
                f"打印请求已取消。请重新发起打印。"
            )

        logger.info(
            f"[打印机验证] 答案错误: session={session_key[:20]}..., "
            f"剩余次数={remaining}"
        )
        return False, (
            f"❌ 答案错误，还剩 {remaining} 次机会，请重新输入正确答案。\n"
            f"（超时剩余: {int(verification.timeout - elapsed)}秒）"
        )

    def get_pending(self, session_key: str) -> Optional[PrintVerification]:
        """获取待验证会话，超时则自动清理"""
        verification = self._pending.get(session_key)
        if not verification:
            return None
        if time.time() - verification.created_at > verification.timeout:
            del self._pending[session_key]
            return None
        return verification

    def cancel(self, session_key: str):
        """取消验证会话"""
        if session_key in self._pending:
            del self._pending[session_key]
            logger.info(f"[打印机验证] 手动取消: session={session_key[:20]}...")

    def has_pending(self, session_key: str) -> bool:
        """是否有待验证的会话"""
        return self.get_pending(session_key) is not None
