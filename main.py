"""纺星 × AstrBot 桥接插件。

把 AstrBot（NapCat / OneBot v11）里的文字、图片和审核通知，
接到纺星站点的 /api/bot/* 接口。

设计边界：
- 站点令牌只存在 AstrBot 配置中，不写日志、不回显。
- 新投稿永远是 pending；审核通过前不会发 XP / 星点。
- 只对 allowed_groups / allowed_users 生效。
- 自动推送失败不会阻塞命令；状态会写入插件数据目录。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import re
import uuid
from pathlib import Path
from typing import Any, Optional

import httpx

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star

try:
    import astrbot.api.message_components as Comp
except Exception:  # pragma: no cover - 兼容极旧版本
    Comp = None  # type: ignore[assignment]


PLUGIN_NAME = "astrbot_plugin_sayabot"
PLUGIN_VERSION = "v0.2.0"
USER_AGENT = f"{PLUGIN_NAME}/{PLUGIN_VERSION} (+https://sayagal.top)"

BLOG_CATEGORIES = {
    "chat": "杂谈",
    "review": "评鉴",
    "pilgrimage": "圣地巡礼",
    "shop": "探店",
    "life": "生活",
    "guide": "攻略",
}
PHOTO_GROUPS = {
    "pilgrimage": "圣地巡礼",
    "karaoke": "卡拉OK",
    "goods": "gal谷店",
    "scenery": "风景",
    "food": "美食",
    "other": "其他分享",
}
COMMAND_ALIASES = {
    "帮助": "help",
    "help": "help",
    "状态": "status",
    "status": "status",
    "最新": "latest",
    "latest": "latest",
    "我的": "mine",
    "mine": "mine",
    "投稿": "post",
    "手记": "post",
    "post": "post",
    "论语": "quote",
    "quote": "quote",
    "照片": "photo",
    "图片": "photo",
    "photo": "photo",
    # "绑定": "bind",  # QQ 机器人绑定暂停
    # "bind": "bind",
    "审核": "reviews",
    "待审": "reviews",
    "reviews": "reviews",
    "通过": "approve",
    "approve": "approve",
    "驳回": "reject",
    "reject": "reject",
}
STATUS_LABELS = {
    "pending": "待审核",
    "approved": "已通过",
    "rejected": "未通过",
}

HELP_TEXT = """【SayaBot 桥接】
/fx status                 查看站点连接与机器人身份
/fx latest [1-8]           看最近已公开内容
/fx mine [pending|approved|rejected]
                           查看本账号投稿审核状态
/fx post 标题 | 正文 [| 分区] [| 评分]
                           投一篇 Blog 手记
/fx quote 角色 | 台词      投一条论语（可同时发一张图）
/fx photo 标题 | 地点 | 纬度 | 经度 [| 感想]
                           向星图投一张旅途照片（必须带图）
/fx reviews                管理员查看待审核内容
/fx approve post:ID [说明] 管理员通过一条内容
/fx reject post:ID 原因    管理员驳回一条内容
                           （post / photo / quote 均可）

说明：
- 投稿仍使用已有的机器人绑定。
- 所有新投稿都会进入站点审核，审核通过后才公开、才发 XP/星点。
- 只对本群 / 本用户生效；私聊默认关闭。
- 图片会自动压缩到 2 MB 以内的 WebP。
"""


class BotApiError(Exception):
    """可展示给用户的桥接错误。"""


class SayaBotPlugin(Star):
    def __init__(self, context: Context, config: Optional[AstrBotConfig] = None):
        super().__init__(context)
        self.config = config or {}
        # 某些 AstrBot 启动器/版本只把插件配置写进 data/config，
        # 但没有把 AstrBotConfig 传给插件实例。这里做一次文件兜底，
        # 只读取配置，不记录令牌内容。
        self._file_config = self._load_file_config()
        self._state_dir = self._resolve_state_dir()
        self._state_path = self._state_dir / "state.json"
        self._state = self._load_state()
        self._tasks: list[asyncio.Task] = []
        self._started = False
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._int_config("request_timeout", 20, 5, 60)),
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        )
        try:
            asyncio.get_running_loop().create_task(self._delayed_start())
        except RuntimeError:
            # 单测 / 非事件循环加载时，不启动后台任务。
            pass

    # ------------------------------------------------------------------ 配置
    def _load_file_config(self) -> dict[str, Any]:
        """读取 data/config 下的插件配置，兼容未注入 AstrBotConfig 的启动器。"""
        candidates = [
            Path("data") / "config" / f"{PLUGIN_NAME}_config.json",
            Path(__file__).resolve().parents[3] / "data" / "config" / f"{PLUGIN_NAME}_config.json",
            Path(__file__).resolve().parents[2] / "config" / f"{PLUGIN_NAME}_config.json",
        ]
        for path in candidates:
            try:
                if not path.is_file():
                    continue
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError, TypeError):
                continue
        return {}

    def _config_value(self, key: str, default: Any = None) -> Any:
        try:
            value = self.config.get(key, None)
        except AttributeError:
            value = getattr(self.config, key, None)
        if value not in (None, ""):
            return value
        file_config = getattr(self, "_file_config", {})
        if key in file_config:
            return file_config.get(key, default)
        return default

    def _string_config(self, key: str, default: str = "") -> str:
        value = self._config_value(key, default)
        return str(value).strip() if value is not None else default

    def _int_config(self, key: str, default: int, low: int, high: int) -> int:
        try:
            value = int(self._config_value(key, default))
        except (TypeError, ValueError):
            value = default
        return max(low, min(high, value))

    def _bool_config(self, key: str, default: bool = False) -> bool:
        value = self._config_value(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)

    def _list_config(self, key: str) -> list[str]:
        value = self._config_value(key, [])
        if value is None:
            return []
        if isinstance(value, str):
            value = re.split(r"[\n,，]+", value)
        if not isinstance(value, (list, tuple, set)):
            return []
        return [str(item).strip() for item in value if str(item).strip()]

    @property
    def _site(self) -> str:
        site = self._string_config("site_url", "https://sayagal.top").rstrip("/")
        if not site:
            raise BotApiError("还没有配置 site_url。")
        if not re.match(r"^https?://", site, re.I):
            site = "https://" + site
        return site

    @property
    def _token(self) -> str:
        token = self._string_config("bot_token")
        if not token:
            raise BotApiError("还没有配置 Bot Token，请先在纺星管理中心创建。")
        return token

    def _resolve_state_dir(self) -> Path:
        candidates = [
            Path("data") / "plugin_data" / PLUGIN_NAME,
            Path(__file__).resolve().parent / "state",
        ]
        for candidate in candidates:
            try:
                candidate.mkdir(parents=True, exist_ok=True)
                return candidate
            except OSError:
                continue
        return Path(__file__).resolve().parent

    def _load_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _save_state(self) -> None:
        try:
            self._state_dir.mkdir(parents=True, exist_ok=True)
            temp = self._state_path.with_suffix(".tmp")
            temp.write_text(
                json.dumps(self._state, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            temp.replace(self._state_path)
        except OSError as exc:
            logger.warning("SayaBot 桥接：保存状态失败：%s", exc)

    # ------------------------------------------------------------------ 权限
    def _event_group(self, event: AstrMessageEvent) -> str:
        group = getattr(event.message_obj, "group_id", "") or ""
        return str(group).strip()

    def _event_sender(self, event: AstrMessageEvent) -> str:
        try:
            return str(event.get_sender_id()).strip()
        except Exception:
            return ""

    # def _bind_allowed(self, event: AstrMessageEvent) -> bool:
    #     if self._event_group(event):
    #         return False
    #     users = self._list_config("allowed_users")
    #     return not users or self._event_sender(event) in users

    def _allowed(self, event: AstrMessageEvent) -> bool:
        group = self._event_group(event)
        users = self._list_config("allowed_users")
        sender = self._event_sender(event)
        if users and sender not in users:
            return False
        if group:
            groups = self._list_config("allowed_groups")
            return not groups or group in groups
        if not self._bool_config("allow_private", False):
            return False
        return True

    def _deny_hint(self, event: AstrMessageEvent) -> str:
        if self._event_group(event):
            return "本群还没有开启SayaBot 桥接，请联系管理员配置 allowed_groups。"
        return "私聊投稿未开启；请在群里使用，或让管理员打开 allow_private。"

    def _remember_umo(self, event: AstrMessageEvent) -> None:
        """记住私聊会话，供审核消息主动私发管理员。"""
        if self._event_group(event) or not self._event_sender(event):
            return
        umo = str(getattr(event, "unified_msg_origin", "") or "").strip()
        if not umo:
            return
        inbox = self._state.setdefault("admin_umos", {})
        if not isinstance(inbox, dict):
            inbox = {}
            self._state["admin_umos"] = inbox
        if inbox.get(self._event_sender(event)) != umo:
            inbox[self._event_sender(event)] = umo
            self._save_state()

    # ------------------------------------------------------------------ HTTP
    async def _api(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json_body: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        url = self._site + (path if path.startswith("/api/") else "/api" + path)
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
        }
        try:
            response = await self._client.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise BotApiError(
                f"无法连接纺星（{exc.__class__.__name__}），请检查 site_url 和网络。"
            ) from exc

        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400:
            message = ""
            if isinstance(data, dict):
                message = str(data.get("error") or data.get("message") or "")
            if not message:
                message = f"纺星返回 HTTP {response.status_code}"
            raise BotApiError(message)
        if not isinstance(data, dict):
            raise BotApiError("纺星返回了无法解析的数据。")
        return data

    # ------------------------------------------------------------------ 命令
    @filter.command("fx", alias={"纺星"})
    async def fx(self, event: AstrMessageEvent):
        """纺星投稿与内容桥接。"""
        raw = self._strip_command(event.message_str or "")
        self._remember_umo(event)
        sub = ""
        if raw:
            sub = COMMAND_ALIASES.get(raw.partition(" ")[0].strip().lower(), raw.partition(" ")[0].strip().lower())
        privileged_private = sub in {"reviews", "approve", "reject"} and not self._event_group(event)
        if not self._allowed(event) and not privileged_private:
            yield event.plain_result(self._deny_hint(event))
            return

        try:
            if not raw:
                yield event.plain_result(HELP_TEXT)
                return
            sub, _, rest = raw.partition(" ")
            sub = COMMAND_ALIASES.get(sub.strip().lower(), sub.strip().lower())
            rest = rest.strip()
            if sub == "help":
                yield event.plain_result(HELP_TEXT)
            elif sub == "status":
                yield event.plain_result(await self._status_text())
            elif sub == "latest":
                yield event.plain_result(await self._latest_text(rest))
            elif sub == "mine":
                yield event.plain_result(await self._mine_text(rest))
            # elif sub == "bind":  # QQ 机器人绑定暂停
            #     yield event.plain_result(await self._bind_text(event, rest))
            elif sub == "reviews":
                yield event.plain_result(await self._reviews_text(event))
            elif sub == "approve":
                yield event.plain_result(await self._review_decision(event, rest, "approve"))
            elif sub == "reject":
                yield event.plain_result(await self._review_decision(event, rest, "reject"))
            elif sub == "post":
                yield event.plain_result(await self._submit_post(event, rest))
            elif sub == "quote":
                yield event.plain_result(await self._submit_quote(event, rest))
            elif sub == "photo":
                yield event.plain_result(await self._submit_photo(event, rest))
            else:
                yield event.plain_result(HELP_TEXT)
        except BotApiError as exc:
            yield event.plain_result(f"❌ {exc}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # 不把内部堆栈/令牌发到群
            logger.exception("SayaBot 桥接命令异常：%s", exc)
            yield event.plain_result("❌ 桥接出现异常，请稍后再试。")

    @staticmethod
    def _strip_command(text: str) -> str:
        raw = text.strip()
        # AstrBot 有的版本保留 /fx，有的版本已把命令本身剥掉。
        raw = re.sub(
            r"^[@\s]*[/!]?\s*(?:fx|纺星)(?=\s|$|[，,:：])[\s,，:：]*",
            "",
            raw,
            flags=re.I,
        )
        return raw.strip()

    async def _status_text(self) -> str:
        data = await self._api("GET", "/bot/me")
        user = data.get("user") or {}
        token = data.get("token") or {}
        scopes = "、".join(token.get("scopes") or [])
        return (
            "【SayaBot 桥接状态】\n"
            f"站点：{self._site}\n"
            f"机器人：{user.get('name') or '未知'}（@{user.get('username') or '?'}）\n"
            f"令牌：{token.get('name') or '未命名'} / {token.get('prefix') or '?'}…\n"
            f"权限：{scopes or '未知'}"
        )

    async def _latest_text(self, rest: str) -> str:
        try:
            limit = max(1, min(8, int(rest or "3")))
        except ValueError:
            limit = 3
        data = await self._api("GET", "/bot/feed", params={"limit": limit})
        items = data.get("items") or []
        if not items:
            return "纺星目前还没有已公开内容。"
        lines = ["【纺星最新公开内容】"]
        for item in reversed(items[-limit:]):
            lines.append(self._format_feed_item(item))
        return "\n\n".join(lines)

    async def _mine_text(self, rest: str) -> str:
        status = rest.strip().lower()
        status_map = {"待审核": "pending", "已通过": "approved", "未通过": "rejected"}
        status = status_map.get(status, status)
        if status not in {"pending", "approved", "rejected"}:
            status = ""
        params: dict[str, Any] = {"limit": 10}
        if status:
            params["status"] = status
        data = await self._api("GET", "/bot/submissions", params=params)
        items = data.get("items") or []
        if not items:
            return "还没有通过这个 Bot 账号投过内容。"
        lines = ["【我的投稿】"]
        for item in items[:10]:
            label = STATUS_LABELS.get(str(item.get("status")), str(item.get("status")))
            note = f" · {item.get('reviewNote')}" if item.get("reviewNote") else ""
            lines.append(
                f"- [{label}] {item.get('title') or '论语'}{note}\n  {self._absolute_url(item.get('url'))}"
            )
        return "\n".join(lines)

    # async def _bind_text(self, event: AstrMessageEvent, rest: str) -> str:
    #     group_id = getattr(getattr(event, "message_obj", None), "group_id", None)
    #     if group_id:
    #         return "请在私聊中发送绑定码，避免绑定码出现在群消息里。"
    #     code = rest.strip()
    #     if not re.fullmatch(r"\d{6}", code):
    #         return "用法：/fx bind 六位绑定码\n绑定码在纺星账号的「账号安全 → QQ 绑定」中生成。"
    #     qq = str(event.get_sender_id() or "").strip()
    #     if not qq:
    #         return "无法读取当前 QQ 号，请稍后再试。"
    #     data = await self._api(
    #         "POST",
    #         "/bot/qq/bind",
    #         json_body={
    #             "code": code,
    #             "qq": qq,
    #             "nickname": (event.get_sender_name() or "")[:40],
    #         },
    #     )
    #     user = data.get("user") or {}
    #     bound = data.get("qq") or {}
    #     name = user.get("name") or user.get("username") or "纺星账号"
    #     return f"✅ 已绑定：{bound.get('uin') or qq} → {name}\n之后可以直接用这个 QQ 投稿。"

    # ------------------------------------------------------------------ 审核
    def _review_admin_qqs(self, data: Optional[dict[str, Any]] = None) -> list[str]:
        values = list(self._list_config("review_admin_qqs"))
        for item in (data or {}).get("admins") or []:
            if isinstance(item, dict) and item.get("qq"):
                values.append(str(item["qq"]))
        return list(dict.fromkeys(value for value in values if re.fullmatch(r"[1-9]\d{4,11}", value)))

    def _is_review_admin(self, event: AstrMessageEvent, admins: list[str]) -> bool:
        if self._event_group(event):
            return False
        return self._event_sender(event) in admins

    async def _reviews_text(self, event: AstrMessageEvent) -> str:
        if self._event_group(event):
            return "审核消息只在私聊中处理，避免把待审内容发到群里。"
        data = await self._api("GET", "/bot/admin/reviews", params={"limit": 30})
        admins = self._review_admin_qqs(data)
        if not self._is_review_admin(event, admins):
            return "只有纺星管理员可以查看待审核内容。"
        items = data.get("items") or []
        if not items:
            return "当前没有待审核内容。"
        lines = [f"【纺星待审核】共 {data.get('total', len(items))} 条"]
        for item in items[:20]:
            lines.append(self._review_item_text(item, with_command=False))
        lines.append("处理：/fx approve post:ID [说明] 或 /fx reject post:ID 原因")
        return "\n\n".join(lines)

    async def _review_decision(self, event: AstrMessageEvent, rest: str, decision: str) -> str:
        if self._event_group(event):
            return "请在私聊中审核，避免处理原因出现在群里。"
        head, _, note = rest.partition(" ")
        match = re.fullmatch(r"(post|photo|quote)[:/](\S+)", head.strip(), re.I)
        if not match:
            raise BotApiError("格式：/fx approve post:ID [说明] 或 /fx reject photo:ID 原因")
        kind, item_id = match.group(1).lower(), match.group(2)
        data = await self._api("GET", "/bot/admin/reviews", params={"limit": 30})
        admins = self._review_admin_qqs(data)
        if not self._is_review_admin(event, admins):
            return "只有纺星管理员可以审核内容。"
        note = note.strip()
        if decision == "reject" and not note:
            raise BotApiError("驳回需要填写处理原因。")
        result = await self._api(
            "POST",
            f"/bot/admin/reviews/{kind}/{item_id}",
            json_body={"decision": decision, "note": note},
        )
        label = "已通过" if decision == "approve" else "已驳回"
        note_text = result.get("reviewNote") or ""
        suffix = f"\n说明：{note_text}" if note_text else ""
        removed = f"{kind}:{item_id}"
        seen = self._state.get("review_seen")
        if isinstance(seen, list):
            self._state["review_seen"] = [value for value in seen if value != removed][-300:]
            self._save_state()
        return f"✅ {label}：{kind}:{item_id}{suffix}\n{self._absolute_url(result.get('url'))}"

    def _review_item_text(self, item: dict[str, Any], with_command: bool = True) -> str:
        kind = str(item.get("type") or "")
        labels = {"post": "手记", "photo": "照片", "quote": "论语"}
        title = str(item.get("title") or "未命名")
        lines = [
            f"【待审 {labels.get(kind, kind)}】{kind}:{item.get('id')}",
            title,
            f"作者：{item.get('author') or '未知'}",
        ]
        summary = str(item.get("summary") or "").strip()
        if summary:
            lines.append(self._clip(summary, 180))
        lines.append(self._absolute_url(item.get("url")))
        if with_command:
            lines.append(
                f"通过：/fx approve {kind}:{item.get('id')} [说明]\n"
                f"驳回：/fx reject {kind}:{item.get('id')} 原因"
            )
        return "\n".join(lines)

    async def _review_loop(self) -> None:
        interval = self._int_config("review_interval", 60, 30, 600)
        try:
            me = await self._api("GET", "/bot/me")
            if str((me.get("user") or {}).get("role") or "") not in {"admin", "superadmin"}:
                logger.info("SayaBot 桥接：当前令牌不是管理员，审核私发未启动。")
                return
        except Exception as exc:
            logger.warning("SayaBot 桥接：审核私发初始化失败：%s", exc)
            return
        while True:
            try:
                data = await self._api("GET", "/bot/admin/reviews", params={"limit": 50})
                admins = self._review_admin_qqs(data)
                items = data.get("items") or []
                ids = {f"{item.get('type')}:{item.get('id')}" for item in items}
                seen = set(self._state.get("review_seen") or [])
                if not self._state.get("review_seeded"):
                    seen.update(ids)
                    self._state["review_seeded"] = True
                else:
                    fresh = [
                        item
                        for item in items
                        if f"{item.get('type')}:{item.get('id')}" not in seen
                    ]
                    for item in fresh:
                        text = "【纺星审核提醒】\n" + self._review_item_text(item)
                        for qq in admins:
                            await self._push_admin(qq, text)
                        seen.add(f"{item.get('type')}:{item.get('id')}")
                self._state["review_seen"] = list(seen)[-300:]
                self._save_state()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("SayaBot 桥接：拉取待审核内容失败：%s", exc)
            await asyncio.sleep(interval)

    async def _push_admin(self, qq: str, text: str) -> None:
        umos = self._state.get("admin_umos")
        if not isinstance(umos, dict):
            umos = {}
        target = str(umos.get(qq) or f"aiocqhttp:private:{qq}")
        try:
            await self.context.send_message(target, MessageChain().message(self._clip(text, 1800)))
        except Exception as exc:
            logger.warning("SayaBot 桥接：私发审核消息到 %s 失败：%s", qq, exc)

    async def _submit_post(self, event: AstrMessageEvent, rest: str) -> str:
        pieces = self._split_fields(rest)
        if len(pieces) < 2 or not pieces[0] or not pieces[1]:
            raise BotApiError("格式：/fx post 标题 | 正文 [| 分区] [| 评分 1-10]")
        title, content = pieces[0], pieces[1]
        category = pieces[2] if len(pieces) > 2 and pieces[2] else self._string_config(
            "default_category", "chat"
        )
        category = self._category_key(category)
        rating: Optional[int] = None
        if len(pieces) > 3 and pieces[3]:
            try:
                rating = int(pieces[3])
            except ValueError as exc:
                raise BotApiError("评分需要是 1 到 10 的整数。") from exc
            if not 1 <= rating <= 10:
                raise BotApiError("评分需要是 1 到 10 的整数。")
        if self._event_has_image(event):
            raise BotApiError("Blog 手记目前只收文字；图片请投到「星图」或「论语」。")
        result = await self._submit(
            event,
            {
                "type": "post",
                "title": title,
                "content": content,
                "category": category,
                "rating": rating,
            },
        )
        return self._submission_reply(result)

    async def _submit_quote(self, event: AstrMessageEvent, rest: str) -> str:
        pieces = self._split_fields(rest, maxsplit=1)
        if len(pieces) < 2 or not pieces[0] or not pieces[1]:
            raise BotApiError("格式：/fx quote 角色 | 台词（可以同时发一张图）")
        image = await self._event_image_data_url(event)
        payload: dict[str, Any] = {
            "type": "quote",
            "kind": "single",
            "speaker": pieces[0],
            "content": pieces[1],
            "image": image or "",
        }
        return self._submission_reply(await self._submit(event, payload))

    async def _submit_photo(self, event: AstrMessageEvent, rest: str) -> str:
        pieces = self._split_fields(rest)
        if len(pieces) < 4 or not pieces[0] or not pieces[1]:
            raise BotApiError(
                "格式：/fx photo 标题 | 地点 | 纬度 | 经度 [| 感想]，并同时发一张图。"
            )
        try:
            lat = float(pieces[2])
            lng = float(pieces[3])
        except ValueError as exc:
            raise BotApiError("纬度和经度需要是数字。") from exc
        if not -90 <= lat <= 90 or not -180 <= lng <= 180:
            raise BotApiError("纬度需要在 -90..90，经度需要在 -180..180。")
        image = await self._event_image_data_url(event)
        if not image:
            raise BotApiError("照片投稿需要同时发一张 JPG/PNG/WebP 图片。")
        group = self._string_config("default_group", "other")
        group = group if group in PHOTO_GROUPS else "other"
        payload = {
            "type": "photo",
            "title": pieces[0],
            "location": pieces[1],
            "lat": lat,
            "lng": lng,
            "coordSystem": "wgs84",
            "group": group,
            "displayMode": "grid",
            "reflection": pieces[4] if len(pieces) > 4 else "",
            "takenAt": "",
            "image": image,
        }
        return self._submission_reply(await self._submit(event, payload))

    def _submission_reply(self, result: dict[str, Any]) -> str:
        status = str(result.get("status") or "pending")
        label = STATUS_LABELS.get(status, status)
        url = self._absolute_url(result.get("url"))
        if result.get("duplicate"):
            head = "这条内容之前已经提交过，没有重复投稿。"
        elif status == "approved":
            head = "内容已发布。"
        else:
            head = "已提交，等待管理员审核；通过后才发 XP / 星点。"
        return f"{head}\n状态：{label}\n{url}"

    async def _submit(self, event: AstrMessageEvent, payload: dict[str, Any]) -> dict[str, Any]:
        payload = dict(payload)
        payload["idempotencyKey"] = self._idempotency_key(event)
        sender = str(self._event_sender(event) or "").strip()
        if sender:
            payload["qq"] = sender
        return await self._api("POST", "/bot/content", json_body=payload)

    # ------------------------------------------------------------------ 格式化
    @staticmethod
    def _split_fields(text: str, maxsplit: int = -1) -> list[str]:
        if maxsplit >= 0:
            parts = text.split("|", maxsplit)
        else:
            parts = text.split("|")
        return [part.strip() for part in parts]

    def _category_key(self, value: str) -> str:
        value = value.strip()
        by_label = {label: key for key, label in BLOG_CATEGORIES.items()}
        value = by_label.get(value, value)
        if value not in BLOG_CATEGORIES:
            raise BotApiError("分区可选：杂谈、评鉴、圣地巡礼、探店、生活、攻略。")
        return value

    def _absolute_url(self, value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            return self._site
        if re.match(r"^https?://", text, re.I):
            return text
        return self._site + "/" + text.lstrip("/")

    def _format_feed_item(self, item: dict[str, Any]) -> str:
        type_labels = {"post": "手记", "quote": "论语", "photo": "照片"}
        title = item.get("title") or "论语"
        kind = type_labels.get(str(item.get("type")), "内容")
        lines = [f"【{kind}】{title}"]
        meta = [str(item.get("author") or "")]
        if item.get("category"):
            meta.append(str(item["category"]))
        if item.get("location"):
            meta.append(str(item["location"]))
        lines.append(" · ".join(part for part in meta if part))
        summary = str(item.get("summary") or "").strip()
        if summary:
            lines.append(summary)
        lines.append(self._absolute_url(item.get("url")))
        return "\n".join(lines)

    @staticmethod
    def _idempotency_key(event: AstrMessageEvent) -> str:
        message_id = str(getattr(event.message_obj, "message_id", "") or "")
        safe = re.sub(r"[^A-Za-z0-9_-]", "", message_id)
        key = "qq-" + (safe or uuid.uuid4().hex)
        if len(key) < 8:
            key += "-" + uuid.uuid4().hex[:8]
        return key

    # ------------------------------------------------------------------ 图片
    def _event_has_image(self, event: AstrMessageEvent) -> bool:
        components = getattr(event.message_obj, "message", []) or []
        return any(self._is_image_component(component) for component in components)

    async def _event_image_data_url(self, event: AstrMessageEvent) -> str:
        raw = await self._first_image_source(event)
        if not raw:
            return ""
        return self._encode_image(raw[0], raw[1])

    async def _first_image_source(self, event: AstrMessageEvent) -> Optional[tuple[bytes, str]]:
        components = getattr(event.message_obj, "message", []) or []
        last_error: Optional[BotApiError] = None
        for component in components:
            if not self._is_image_component(component):
                continue
            for attr in ("url", "file", "path"):
                value = getattr(component, attr, None)
                if not value:
                    continue
                try:
                    found = await self._read_source(str(value))
                except BotApiError as exc:
                    # 同名组件里 url 可能失效，但 file 仍可能是可用的 base64/本地路径。
                    last_error = exc
                    continue
                if found:
                    return found
        if last_error:
            raise last_error
        return None

    @staticmethod
    def _is_image_component(component: Any) -> bool:
        if Comp is not None:
            try:
                if isinstance(component, Comp.Image):
                    return True
            except TypeError:
                pass
        return component.__class__.__name__.lower().endswith("image")

    async def _read_source(self, source: str) -> Optional[tuple[bytes, str]]:
        source = source.strip()
        if not source:
            return None
        data_match = re.match(r"^data:(image/[^;]+);base64,(.+)$", source, re.I | re.S)
        if data_match:
            raw = self._b64decode(data_match.group(2))
            return (raw, self._normalize_mime(data_match.group(1))) if raw else None
        if source.startswith("base64://"):
            raw = self._b64decode(source[len("base64://"):])
            return (raw, self._sniff_mime(raw)) if raw else None
        if source.startswith("file://"):
            source = source[len("file://"):]
        if re.match(r"^https?://", source, re.I):
            return await self._download_image(source)
        if len(source) < 4096:
            path = Path(source).expanduser()
            try:
                if path.is_file():
                    raw = path.read_bytes()
                    return raw, self._sniff_mime(raw)
            except OSError:
                pass
        # 某些适配器把图片直接塞成 base64 字符串
        if len(source) > 100 and re.fullmatch(r"[A-Za-z0-9+/=\s]+", source):
            raw = self._b64decode(source)
            if raw:
                return raw, self._sniff_mime(raw)
        return None

    async def _download_image(self, url: str) -> Optional[tuple[bytes, str]]:
        maximum = self._int_config("max_image_mb", 2, 1, 5) * 1024 * 1024
        try:
            response = await self._client.get(url)
        except httpx.HTTPError as exc:
            raise BotApiError(f"下载图片失败（{exc.__class__.__name__}）。") from exc
        if response.status_code >= 400:
            raise BotApiError("下载图片失败，图片链接不可访问。")
        raw = response.content
        if not raw or len(raw) > max(maximum * 6, 12 * 1024 * 1024):
            raise BotApiError("图片太大或为空，请压缩后再发。")
        mime = self._normalize_mime(response.headers.get("content-type", "").split(";")[0])
        return raw, mime or self._sniff_mime(raw)

    @staticmethod
    def _b64decode(value: str) -> Optional[bytes]:
        try:
            text = re.sub(r"\s+", "", value)
            text += "=" * (-len(text) % 4)
            return base64.b64decode(text, validate=False)
        except (ValueError, binascii.Error):
            return None

    @staticmethod
    def _normalize_mime(value: str) -> str:
        value = (value or "").strip().lower()
        if value in {"image/jpg", "image/pjpeg"}:
            return "image/jpeg"
        return value if value in {"image/jpeg", "image/png", "image/webp"} else ""

    @staticmethod
    def _sniff_mime(raw: bytes) -> str:
        if raw.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            return "image/webp"
        return ""

    def _encode_image(self, raw: bytes, mime: str) -> str:
        maximum = self._int_config("max_image_mb", 2, 1, 5) * 1024 * 1024
        mime = self._normalize_mime(mime) or self._sniff_mime(raw)
        if mime and len(raw) <= maximum:
            return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
        try:
            from PIL import Image, ImageOps
        except Exception as exc:
            raise BotApiError(
                "图片大于 2 MB，且当前环境没有 Pillow，无法自动压缩。"
            ) from exc
        Image.MAX_IMAGE_PIXELS = 40_000_000
        try:
            image = Image.open(io.BytesIO(raw))
            image.seek(0)
            image = ImageOps.exif_transpose(image)
            if image.mode not in {"RGB", "RGBA"}:
                image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
            for side in (1600, 1280, 1024, 800, 640):
                copy = image.copy()
                copy.thumbnail((side, side))
                for quality in (86, 80, 72, 64):
                    buffer = io.BytesIO()
                    copy.save(buffer, format="WEBP", quality=quality, method=4)
                    data = buffer.getvalue()
                    if len(data) <= maximum:
                        return "data:image/webp;base64," + base64.b64encode(data).decode("ascii")
        except BotApiError:
            raise
        except Exception as exc:
            raise BotApiError("图片无法读取或格式不受支持。") from exc
        raise BotApiError("图片压缩后仍超过 2 MB，请换一张更小的图片。")

    # ------------------------------------------------------------------ 自动推送
    async def _delayed_start(self) -> None:
        await asyncio.sleep(5)
        self._start_tasks()

    @filter.on_astrbot_loaded()
    async def _on_astrbot_loaded(self):
        self._start_tasks()

    def _start_tasks(self) -> None:
        if self._started:
            return
        self._started = True
        try:
            if not self._site or not self._token:
                logger.warning("SayaBot 桥接：尚未配置 site_url / bot_token，自动推送未启动。")
                return
        except BotApiError as exc:
            logger.warning("SayaBot 桥接：%s", exc)
            return
        if self._bool_config("enable_feed", False) and self._list_config("feed_targets"):
            self._tasks.append(asyncio.create_task(self._feed_loop()))
        if self._bool_config("enable_notifications", False) and self._list_config(
            "notification_targets"
        ):
            self._tasks.append(asyncio.create_task(self._notification_loop()))
        if self._bool_config("enable_review_notify", True):
            self._tasks.append(asyncio.create_task(self._review_loop()))

    async def _feed_loop(self) -> None:
        interval = self._int_config("feed_interval", 300, 60, 3600)
        targets = self._list_config("feed_targets")
        while True:
            try:
                if not self._state.get("feed_seeded"):
                    data = await self._api("GET", "/bot/feed", params={"limit": 20})
                    self._state["feed_cursor"] = data.get("nextCursor")
                    self._state["feed_seeded"] = True
                    self._save_state()
                else:
                    params: dict[str, Any] = {"limit": 20}
                    if self._state.get("feed_cursor"):
                        params["cursor"] = self._state["feed_cursor"]
                    data = await self._api("GET", "/bot/feed", params=params)
                    items = data.get("items") or []
                    for item in items:
                        await self._push_text(targets, self._format_feed_item(item))
                    if items:
                        self._state["feed_cursor"] = data.get("nextCursor") or self._state.get(
                            "feed_cursor"
                        )
                        self._save_state()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("SayaBot 桥接：拉取公开内容失败：%s", exc)
            await asyncio.sleep(interval)

    async def _notification_loop(self) -> None:
        interval = self._int_config("notification_interval", 120, 60, 3600)
        targets = self._list_config("notification_targets")
        while True:
            try:
                data = await self._api("GET", "/bot/notifications", params={"limit": 50})
                messages = data.get("messages") or []
                seen = set(self._state.get("notify_seen") or [])
                fresh = [
                    item
                    for item in reversed(messages)
                    if str(item.get("id") or "") and str(item.get("id")) not in seen
                ]
                if not self._state.get("notify_seeded"):
                    fresh = []
                    self._state["notify_seeded"] = True
                for item in fresh:
                    text = str(item.get("content") or "").strip()
                    if not text:
                        continue
                    await self._push_text(targets, f"【纺星通知】\n{self._clip(text, 1600)}")
                    seen.add(str(item.get("id")))
                self._state["notify_seen"] = list(seen)[-300:]
                self._save_state()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("SayaBot 桥接：拉取通知失败：%s", exc)
            await asyncio.sleep(interval)

    async def _push_text(self, targets: list[str], text: str) -> None:
        chain_text = self._clip(text, 1800)
        for target in targets:
            target = str(target).strip()
            if not target:
                continue
            try:
                await self.context.send_message(target, MessageChain().message(chain_text))
            except Exception as exc:
                logger.warning("SayaBot 桥接：发送到 %s 失败：%s", target, exc)

    @staticmethod
    def _clip(text: str, limit: int) -> str:
        text = str(text or "").strip()
        return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"

    async def terminate(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        try:
            await self._client.aclose()
        except Exception:
            pass
