"""Tests for JWT auth, Argon2id rehash upgrade, refresh token rotation, reuse detection, and user profiles."""

from __future__ import annotations

from argon2 import PasswordHasher
import httpx
import pytest
from sqlalchemy import select

from app.core.database import db_manager
from app.models.user import User


@pytest.mark.asyncio
async def test_register_login_and_profile_lifecycle(client: httpx.AsyncClient) -> None:
    # 1. Register
    resp = await client.post(
        "/api/v1/auth/register",
        json={"name": "Priya Sharma", "email": "PRIYA@example.com", "password": "StrongPassword1"},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["token_type"] == "bearer"
    assert data["access_token"]
    assert data["refresh_token"]
    assert data["user"]["email"] == "priya@example.com"
    assert "password" not in data["user"]

    # 2. Duplicate email rejected with 409 JSON error envelope
    dup = await client.post(
        "/api/v1/auth/register",
        json={"name": "Priya Two", "email": "priya@example.com", "password": "StrongPassword1"},
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"
    assert dup.json()["error"]["request_id"]

    # 3. Profile read & update
    headers = {"Authorization": f"Bearer {data['access_token']}"}
    me = await client.get("/api/v1/users/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["name"] == "Priya Sharma"

    upd = await client.patch("/api/v1/users/me", json={"name": "Priya S."}, headers=headers)
    assert upd.status_code == 200
    assert upd.json()["name"] == "Priya S."


@pytest.mark.asyncio
async def test_weak_password_rejected_with_validation_envelope(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/register",
        json={"name": "Weak User", "email": "weak@example.com", "password": "passwordonly"},
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["request_id"]


@pytest.mark.asyncio
async def test_argon2id_parameter_rehash_upgrade_on_login(
    client: httpx.AsyncClient,
) -> None:
    low_cost_hasher = PasswordHasher(time_cost=1, memory_cost=65536, parallelism=2)
    older_hash = low_cost_hasher.hash("StrongRehash99")
    async with db_manager.session_factory() as session:
        session.add(
            User(
                name="Rehash User",
                email="rehash@example.com",
                password=older_hash,
                role="customer",
            )
        )
        await session.commit()

    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "rehash@example.com", "password": "StrongRehash99"},
    )
    assert resp.status_code == 200
    assert resp.json()["access_token"]

    async with db_manager.session_factory() as session:
        user = (
            await session.execute(select(User).where(User.email == "rehash@example.com"))
        ).scalar_one()
        assert user.password.startswith("$argon2")
        assert user.password != older_hash
        assert "t=2," in user.password


@pytest.mark.asyncio
async def test_refresh_token_rotation_and_reuse_attack_revocation(
    client: httpx.AsyncClient,
) -> None:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"name": "Token Tester", "email": "tokens@example.com", "password": "TokenPass123"},
    )
    assert reg.status_code == 201
    rt1 = reg.json()["refresh_token"]

    # Rotate rt1 -> rt2
    rot = await client.post("/api/v1/auth/refresh", json={"refresh_token": rt1})
    assert rot.status_code == 200
    rt2 = rot.json()["refresh_token"]
    assert rt2 != rt1

    # Replay stolen rt1 -> MUST fail with REFRESH_TOKEN_REUSED and revoke entire family (including rt2!)
    replay = await client.post("/api/v1/auth/refresh", json={"refresh_token": rt1})
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "REFRESH_TOKEN_REUSED"

    # Now rt2 must ALSO be revoked!
    after_compromise = await client.post("/api/v1/auth/refresh", json={"refresh_token": rt2})
    assert after_compromise.status_code == 401
    assert after_compromise.json()["error"]["code"] == "REFRESH_TOKEN_REUSED"


@pytest.mark.asyncio
async def test_logout_revokes_refresh_token_and_unauth_rejected(
    client: httpx.AsyncClient,
) -> None:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"name": "Logout User", "email": "logout@example.com", "password": "LogoutPass123"},
    )
    token = reg.json()["access_token"]
    rt = reg.json()["refresh_token"]

    out = await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": rt},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert out.status_code == 200

    # Refresh after logout fails
    rot = await client.post("/api/v1/auth/refresh", json={"refresh_token": rt})
    assert rot.status_code == 401

    # Unauthenticated access to protected route returns 401 JSON envelope
    unauth = await client.get("/api/v1/users/me")
    assert unauth.status_code == 401
    assert unauth.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"
