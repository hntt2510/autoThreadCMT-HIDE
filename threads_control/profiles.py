from __future__ import annotations

import asyncio
import os
import re
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import quote, unquote, urlparse

from .models import Candidate
from .security import redact_sensitive
from .selectors import (
    ACCOUNT_PROFILE_LINK_SELECTORS,
    AUTHENTICATED_SELECTORS,
    EXTRACT_CANDIDATES_JS,
    LOGIN_SELECTORS,
    HIDE_REPLY_SELECTORS,
    MORE_MENU_SELECTORS,
    REPLY_BUTTON_SELECTORS,
    REPLY_EDITOR_SELECTORS,
    SUBMIT_REPLY_SELECTORS,
)


THREADS_BASE_URL = "https://www.threads.com/"
SAFE_PROFILE_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
PROFILE_ALIASES = {"decor": "DECOR", "fitness": "FITNESS", "hub": "HUB", "nang": "NANG", "nàng": "NANG", "gu_cua_nang": "GU_CUA_NANG"}


class ProfileError(RuntimeError):
    pass


class ProfileBusyError(ProfileError):
    pass


class LoginRequiredError(ProfileError):
    pass


class AccountMismatchError(ProfileError):
    pass


class AccountDetectionError(AccountMismatchError):
    pass


def canonical_profile_name(value: str) -> str:
    stripped = value.strip()
    return PROFILE_ALIASES.get(stripped.casefold(), stripped)


def normalize_username(value: str) -> str:
    return value.strip().casefold().lstrip("@").strip()


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def resolve_profile_dir(profile_name: str, profile_dir: str = "", *, project_root: Path, local_app_data: str | None = None) -> Path:
    safe_name = canonical_profile_name(profile_name)
    if not SAFE_PROFILE_NAME.fullmatch(safe_name):
        raise ValueError("Tên profile chỉ được chứa chữ, số, dấu gạch ngang và gạch dưới.")
    local = local_app_data or os.environ.get("LOCALAPPDATA")
    if profile_dir:
        resolved = Path(profile_dir).expanduser().resolve()
    else:
        if not local:
            raise ValueError("Không tìm thấy LOCALAPPDATA; hãy chọn profile-dir riêng ngoài repository.")
        resolved = (Path(local) / "ThreadsCommunityTool" / "profiles" / safe_name).resolve()
    if _is_within(resolved, project_root.resolve()):
        raise ValueError("Profile phải nằm ngoài repository.")
    if local:
        chrome_data = (Path(local) / "Google" / "Chrome" / "User Data").resolve()
        if _is_within(resolved, chrome_data):
            raise ValueError("Không được dùng Chrome User Data hoặc profile Chrome cá nhân.")
    return resolved


def _file_lock(profile_dir: Path) -> Any:
    profile_dir.mkdir(parents=True, exist_ok=True)
    handle = (profile_dir / ".threads-control.lock").open("a+b")
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"\0")
        handle.flush()
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise ProfileBusyError("Profile đang được pipeline hoặc Chrome khác sử dụng.") from exc
    return handle


def _unlock_file(handle: Any) -> None:
    with suppress(OSError):
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    handle.close()


async def _visible(page: Any, selector: str) -> bool:
    try:
        locator = page.locator(selector)
        return await locator.count() > 0 and await locator.first.is_visible()
    except Exception:
        return False


def _username_from_url(value: str) -> str:
    match = re.match(r"^/@([^/]+)(?:/|$)", unquote(urlparse(value).path))
    return normalize_username(match.group(1)) if match else ""


async def ensure_threads_login(page: Any) -> None:
    url = str(page.url).casefold()
    if "accounts.instagram.com" in url or "/login" in url:
        raise LoginRequiredError("Chưa đăng nhập Threads; hãy login lại profile.")
    for selector in LOGIN_SELECTORS:
        if await _visible(page, selector):
            raise LoginRequiredError("Chưa đăng nhập Threads; hãy login lại profile.")
    if not any([await _visible(page, selector) for selector in AUTHENTICATED_SELECTORS]):
        raise LoginRequiredError("Không xác nhận được trạng thái đăng nhập Threads.")


async def detect_current_username(page: Any) -> str:
    for selector in ACCOUNT_PROFILE_LINK_SELECTORS:
        try:
            locator = page.locator(selector)
            for index in range(min(await locator.count(), 5)):
                username = _username_from_url(await locator.nth(index).get_attribute("href") or "")
                if username:
                    return username
        except Exception:
            continue
    return _username_from_url(str(page.url))


async def verify_expected_account(page: Any, expected_username: str, manual_username: str = "") -> str:
    await ensure_threads_login(page)
    expected = normalize_username(expected_username)
    detected = normalize_username(await detect_current_username(page))
    if not detected:
        manual = normalize_username(manual_username)
        if not manual:
            raise AccountDetectionError("Không đọc được username; cần xác nhận thủ công trong giao diện.")
        if manual != expected:
            raise AccountMismatchError(f"Sai account: dự kiến @{expected}, người dùng xác nhận @{manual}.")
        return manual
    if detected != expected:
        raise AccountMismatchError(f"Sai account: dự kiến @{expected}, phát hiện @{detected}.")
    return detected


@dataclass
class BrowserSession:
    playwright: Any
    context: Any
    page: Any
    lock_handle: Any
    lock: asyncio.Lock


class ProfileManager:
    def __init__(self):
        self._locks: dict[str, asyncio.Lock] = {}
        self._login_sessions: dict[str, BrowserSession] = {}

    def _lock(self, profile_id: str) -> asyncio.Lock:
        return self._locks.setdefault(profile_id, asyncio.Lock())

    async def _launch(self, profile: dict[str, Any], lock: asyncio.Lock) -> BrowserSession:
        if lock.locked():
            raise ProfileBusyError("Profile đang được sử dụng bởi pipeline khác.")
        await lock.acquire()
        handle = None
        playwright = None
        try:
            handle = _file_lock(Path(profile["profile_dir"]))
            from playwright.async_api import async_playwright
            playwright = await async_playwright().start()
            context = await playwright.chromium.launch_persistent_context(
                user_data_dir=profile["profile_dir"], channel="chrome", headless=False,
                no_viewport=True, locale="vi-VN", args=["--start-maximized"],
            )
            page = context.pages[0] if context.pages else await context.new_page()
            return BrowserSession(playwright, context, page, handle, lock)
        except Exception as exc:
            if playwright:
                with suppress(Exception):
                    await playwright.stop()
            if handle:
                _unlock_file(handle)
            lock.release()
            message = redact_sensitive(str(exc))
            if any(part in message.casefold() for part in ("singleton", "already in use", "processsingleton")):
                raise ProfileBusyError("Chrome profile đang được sử dụng; hãy đóng cửa sổ Chrome của profile đó.") from exc
            if "executable doesn't exist" in message.casefold() or "channel 'chrome'" in message.casefold():
                raise ProfileError("Không tìm thấy Google Chrome Stable.") from exc
            if isinstance(exc, ProfileError):
                raise
            raise ProfileError(f"Không mở được profile: {message}") from exc

    async def _close(self, session: BrowserSession) -> None:
        with suppress(Exception):
            await session.context.close()
        with suppress(Exception):
            await session.playwright.stop()
        _unlock_file(session.lock_handle)
        if session.lock.locked():
            session.lock.release()

    @asynccontextmanager
    async def session(self, profile: dict[str, Any]) -> AsyncIterator[BrowserSession]:
        session = await self._launch(profile, self._lock(profile["id"]))
        try:
            yield session
        finally:
            await self._close(session)

    async def start_login(self, profile: dict[str, Any]) -> None:
        if profile["id"] in self._login_sessions:
            raise ProfileBusyError("Profile đang chờ xác nhận login.")
        session = await self._launch(profile, self._lock(profile["id"]))
        self._login_sessions[profile["id"]] = session
        await session.page.goto(THREADS_BASE_URL, wait_until="domcontentloaded", timeout=60_000)

    async def confirm_login(self, profile: dict[str, Any], manual_username: str = "") -> str:
        session = self._login_sessions.get(profile["id"])
        if not session:
            raise ProfileError("Chưa có phiên login đang mở.")
        try:
            return await verify_expected_account(session.page, profile["expected_username"], manual_username)
        finally:
            self._login_sessions.pop(profile["id"], None)
            await self._close(session)

    async def cancel_login(self, profile_id: str) -> None:
        session = self._login_sessions.pop(profile_id, None)
        if session:
            await self._close(session)

    async def close_all(self) -> None:
        for profile_id in list(self._login_sessions):
            await self.cancel_login(profile_id)


async def discover_keyword(page: Any, keyword: str, limit: int) -> list[Candidate]:
    await page.goto(f"{THREADS_BASE_URL}search?q={quote(keyword)}", wait_until="domcontentloaded", timeout=60_000)
    await page.wait_for_timeout(2200)
    await ensure_threads_login(page)
    found: dict[str, Candidate] = {}
    for _ in range(5):
        for raw in await page.evaluate(EXTRACT_CANDIDATES_JS):
            raw["matched_keyword"] = keyword
            raw["relevance_score"] = _keyword_relevance(keyword, raw.get("text", ""))
            found[raw["post_url"]] = Candidate(**raw)
        if len(found) >= limit:
            break
        await page.mouse.wheel(0, 1700)
        await page.wait_for_timeout(1000)
    return list(found.values())[:limit]


async def discover_url(page: Any, url: str) -> list[Candidate]:
    if urlparse(url).hostname not in {"threads.com", "www.threads.com", "threads.net", "www.threads.net"}:
        raise ValueError("Chỉ chấp nhận URL Threads công khai.")
    await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    await page.wait_for_timeout(1500)
    await ensure_threads_login(page)
    rows = await page.evaluate(EXTRACT_CANDIDATES_JS)
    return [Candidate(**row) for row in rows[:1]]


def _keyword_relevance(keyword: str, text: str) -> float:
    tokens = {token for token in re.findall(r"\w+", keyword.casefold()) if len(token) > 1}
    if not tokens:
        return 0.0
    matched = sum(token in text.casefold() for token in tokens)
    return round(min(1.0, 0.25 + 0.75 * matched / len(tokens)), 3)


async def publish_comment(page: Any, post_url: str, text: str) -> None:
    if not text.strip():
        raise ValueError("Draft rỗng; không thể xuất bản.")
    await page.goto(post_url, wait_until="domcontentloaded", timeout=60_000)
    await page.wait_for_timeout(1200)


async def hide_reply(page: Any, reply_url: str) -> None:
    await page.goto(reply_url, wait_until="domcontentloaded", timeout=60_000)
    await page.wait_for_timeout(1200)
    menu = await _first_visible(page, MORE_MENU_SELECTORS)
    if not menu:
        raise ProfileError("Không tìm thấy menu More của reply.")
    await menu.click()
    hide = await _first_visible(page, HIDE_REPLY_SELECTORS)
    if not hide:
        raise ProfileError("Không tìm thấy action Hide reply.")
    await hide.click()
    await page.wait_for_timeout(1000)
    reply_button = await _first_visible(page, REPLY_BUTTON_SELECTORS)
    if not reply_button:
        raise ProfileError("Không tìm thấy nút Reply bằng semantic selector.")
    await reply_button.click()
    editor = await _first_visible(page, REPLY_EDITOR_SELECTORS)
    if not editor:
        raise ProfileError("Không tìm thấy ô nhập reply.")
    await editor.fill(text)
    submit = await _first_visible(page, SUBMIT_REPLY_SELECTORS)
    if not submit:
        raise ProfileError("Không tìm thấy nút đăng reply.")
    await submit.click()
    await page.wait_for_timeout(1200)


async def _first_visible(page: Any, selectors: tuple[str, ...]) -> Any | None:
    for selector in selectors:
        try:
            locator = page.locator(selector).first
            if await locator.is_visible():
                return locator
        except Exception:
            continue
    return None
