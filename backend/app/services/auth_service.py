"""认证服务。

生产安全增强：
1. 引入服务端 Refresh Session 注册与轮换（Rotation）：每次 refresh 消费旧 jti 并签发新 jti，
   支持主动登出吊销（revoke_refresh_token）与重放拦截；
2. 支持账号启停状态（is_active）即时校验：员工离职或被禁用后，即使持有未过期的令牌也无法继续刷新或访问。
"""

from __future__ import annotations

from functools import lru_cache
from uuid import uuid4

from app.core.security import (
    CurrentUser,
    create_access_token,
    create_refresh_token,
    decode_refresh_token_payload,
    hash_password,
    verify_password,
)
from app.models.auth import TokenResponse, UserProfile
from app.services.seed_data import EMPLOYEES


class AuthService:
    """处理登录、Refresh Session 轮换、登出吊销与账号状态核验。"""

    def __init__(self) -> None:
        self._users: list[dict[str, object]] = []
        # 记录已吊销的 refresh token jti，以及已签发的活跃 jti -> user_id 映射
        self._active_refresh_jtis: dict[str, str] = {}
        self._revoked_refresh_jtis: set[str] = set()
        for item in EMPLOYEES:
            copied = dict(item)
            copied["password_hash"] = hash_password(str(copied.pop("password")))
            copied.setdefault("is_active", True)
            self._users.append(copied)

    def is_user_active(self, user_id: str) -> bool:
        """检查用户账号是否处于有效启用状态。"""
        user = next((item for item in self._users if item["user_id"] == user_id), None)
        return bool(user and user.get("is_active", True))

    def set_user_active(self, user_id: str, active: bool) -> None:
        """启用或禁用账号；禁用时同步吊销该用户名下所有活跃 Refresh Session。"""
        user = self.get_user_by_id(user_id)
        user["is_active"] = active
        if not active:
            to_revoke = [jti for jti, uid in self._active_refresh_jtis.items() if uid == user_id]
            for jti in to_revoke:
                self._active_refresh_jtis.pop(jti, None)
                self._revoked_refresh_jtis.add(jti)

    def authenticate(self, username: str, password: str) -> TokenResponse | None:
        """校验账号密码与启用状态。"""
        user = next((item for item in self._users if item["username"] == username), None)
        if not user or not user.get("is_active", True):
            return None
        if not verify_password(password, str(user["password_hash"])):
            return None
        return self._build_token_response(user)

    def refresh(self, refresh_token: str) -> TokenResponse:
        """刷新访问令牌，并执行 Refresh Token Rotation（旧令牌立即作废防重放）。"""
        token_payload = decode_refresh_token_payload(refresh_token)
        if token_payload.jti and token_payload.jti in self._revoked_refresh_jtis:
            raise ValueError("刷新令牌已失效或已登出")

        user = self.get_user_by_id(token_payload.sub)
        if not user.get("is_active", True):
            raise ValueError("当前账号已被禁用")

        # 若该 jti 已在服务端登记，执行单次消费轮换
        if token_payload.jti:
            self._active_refresh_jtis.pop(token_payload.jti, None)
            self._revoked_refresh_jtis.add(token_payload.jti)

        return self._build_token_response(user)

    def revoke_refresh_token(self, refresh_token: str) -> bool:
        """主动吊销刷新令牌（登出）。"""
        token_payload = decode_refresh_token_payload(refresh_token)
        if not token_payload.jti:
            return False
        self._active_refresh_jtis.pop(token_payload.jti, None)
        self._revoked_refresh_jtis.add(token_payload.jti)
        return True

    def get_user_by_id(self, user_id: str) -> dict[str, object]:
        """按 ID 查询用户。"""
        user = next((item for item in self._users if item["user_id"] == user_id), None)
        if user is None:
            raise ValueError("用户不存在")
        return user

    def get_current_user_profile(self, user: CurrentUser) -> UserProfile:
        """把当前用户转成公开资料。"""
        return UserProfile(
            user_id=user.user_id,
            username=user.username,
            name=user.name,
            role=user.role,
            department=user.department,
            manager_id=user.manager_id,
        )

    def _build_token_response(self, user: dict[str, object]) -> TokenResponse:
        user_id = str(user["user_id"])
        payload = {
            "sub": user_id,
            "username": str(user["username"]),
            "name": str(user["name"]),
            "role": str(user["role"]),
            "department": str(user["department"]),
            "manager_id": str(user["manager_id"]) if user["manager_id"] is not None else None,
        }
        refresh_jti = uuid4().hex
        access_token = create_access_token(payload)
        refresh_token = create_refresh_token(payload, jti=refresh_jti)
        self._active_refresh_jtis[refresh_jti] = user_id
        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            user=UserProfile(
                user_id=user_id,
                username=str(user["username"]),
                name=str(user["name"]),
                role=str(user["role"]),
                department=str(user["department"]),
                manager_id=str(user["manager_id"]) if user["manager_id"] is not None else None,
            ),
        )


@lru_cache
def get_auth_service() -> AuthService:
    """获取认证服务单例。"""
    return AuthService()
