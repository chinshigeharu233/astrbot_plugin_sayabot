"""小夜Saya：只读的纺星萌战助手。

从纺星的公开 /api/battle 读取赛程、对阵、票数和结果，
不写站点、不需要 Bot 令牌，也不绑定 QQ 账号。

设计边界：
- 只调用公开只读接口。
- 不保存投票人身份、IP、邮箱。
- 任何命令失败都只回复可读错误，不影响 AstrBot。
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import httpx

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

PLUGIN_NAME = "astrbot_plugin_sayabot"
PLUGIN_VERSION = "v0.4.0"
USER_AGENT = f"{PLUGIN_NAME}/{PLUGIN_VERSION} (+https://sayagal.top)"
try:
    TZ = ZoneInfo("Asia/Shanghai")
except Exception:
    # 极简 Windows / 未安装 tzdata 的环境；萌战固定使用北京时间。
    TZ = timezone(timedelta(hours=8))

PHASE_LABELS = {
    "nomination": "提名",
    "voting": "正赛投票",
    "results": "结果公布",
}

ROUND_STAGES = {
    16: "round-32",
    8: "round-16",
    4: "round-8",
    2: "semi",
    1: "final",
}

STAGE_ALIASES = {
    "资格": "qualifier",
    "资格赛": "qualifier",
    "qualifier": "qualifier",
    "q": "qualifier",
    "32": "round-32",
    "32强": "round-32",
    "r32": "round-32",
    "16": "round-16",
    "16强": "round-16",
    "r16": "round-16",
    "8": "round-8",
    "8强": "round-8",
    "r8": "round-8",
    "半决赛": "semi",
    "4强": "semi",
    "semi": "semi",
    "决赛": "final",
    "总决赛": "final",
    "final": "final",
    "结果": "results",
    "result": "results",
    "特别": "specials",
    "特别赛": "specials",
    "specials": "specials",
    "special": "specials",
}

HELP = """【小夜Saya · 萌战只读助手】
/saya            当前阶段与正在进行的对阵
/saya 赛程       完整赛程
/saya 资格赛     小组晋级情况
/saya 32强       32 强对阵
/saya 16强       16 强对阵
/saya 8强        8 强对阵
/saya 半决赛     半决赛对阵
/saya 决赛       季军赛/总决赛
/saya 结果       冠亚季军与四强
/saya 特别赛     特别赛事与票数
/saya 查 <名字>  搜索角色
/saya 帮助       本说明
/年报            发送年度小结分享图
"""


def _as_str(value: Any) -> str:
    return str(value or "").strip()


def _parse_time(value: Any) -> Optional[datetime]:
    text = _as_str(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(TZ)
    except ValueError:
        return None


def _fmt_time(value: Any, pattern: str = "%m/%d %H:%M") -> str:
    parsed = _parse_time(value)
    return parsed.strftime(pattern) if parsed else "—"


def _fmt_countdown(seconds: float) -> str:
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, _ = divmod(rest, 60)
    if days:
        return f"{days}天{hours:02d}:{minutes:02d}"
    return f"{hours:02d}:{minutes:02d}"


def _clip(text: str, limit: int = 1800) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class SayaPlugin(Star):
    def __init__(self, context: Context, config: Optional[AstrBotConfig] = None):
        super().__init__(context)
        self.config = config or {}
        self._cache: Optional[tuple[float, dict[str, Any]]] = None

    # ------------------------------------------------------------ config
    def _conf(self, key: str, default: Any) -> Any:
        if isinstance(self.config, dict):
            value = self.config.get(key)
        else:
            try:
                value = self.config.get(key)
            except Exception:
                value = None
        return default if value in (None, "") else value

    @property
    def site_url(self) -> str:
        return _as_str(self._conf("site_url", "https://sayagal.top")).rstrip("/")

    @property
    def timeout(self) -> float:
        try:
            return float(self._conf("request_timeout", 15))
        except (TypeError, ValueError):
            return 15.0

    @property
    def cache_seconds(self) -> float:
        try:
            return max(0.0, float(self._conf("cache_seconds", 12)))
        except (TypeError, ValueError):
            return 12.0

    @property
    def annual_year(self) -> str:
        year = _as_str(self._conf("annual_year", 2026))
        return year if re.fullmatch(r"20\d{2}", year) else "2026"

    # ------------------------------------------------------------ data
    async def _battle(self) -> dict[str, Any]:
        cache_seconds = self.cache_seconds
        if self._cache and time.monotonic() - self._cache[0] < cache_seconds:
            return self._cache[1]
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
            response = await client.get(
                f"{self.site_url}/api/battle",
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("萌战接口返回格式不正确")
        self._cache = (time.monotonic(), payload)
        return payload

    async def _annual_share(self, year: Optional[str] = None) -> str:
        year = year or self.annual_year
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
            response = await client.get(
                f"{self.site_url}/api/annual/{year}/share",
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict) or not payload.get("url"):
            raise ValueError("年度分享图接口返回格式不正确")
        url = str(payload["url"]).strip()
        if url.startswith("/"):
            url = f"{self.site_url}{url}"
        version = payload.get("updatedAt") or payload.get("version")
        if version:
            url += f"{'&' if '?' in url else '?'}v={httpx.QueryParams({'v': str(version)})['v']}"
        return url

    # ------------------------------------------------------------ command
    @filter.command("年报")
    async def annual_report(self, event: AstrMessageEvent):
        raw = self._strip_annual_command(event.message_str or "")
        year = raw.strip() if re.fullmatch(r"20\d{2}", raw.strip()) else None
        try:
            url = await self._annual_share(year)
            if not hasattr(event, "image_result"):
                yield event.plain_result("当前 AstrBot 版本不支持发送图片，请升级后再使用 /年报。")
                return
            yield event.image_result(url)
        except httpx.HTTPError as exc:
            logger.warning("小夜Saya：年度分享图请求失败：%s", exc)
            yield event.plain_result("暂时读不到年度分享图：站点接口请求失败。")
        except Exception as exc:
            logger.warning("小夜Saya：年报命令失败：%s", exc)
            yield event.plain_result("读取年度分享图失败，请稍后再试。")

    @filter.command("saya")
    async def saya(self, event: AstrMessageEvent):
        raw = self._strip_command(event.message_str or "")
        try:
            data = await self._battle()
            yield event.plain_result(_clip(self._dispatch(data, raw)))
        except httpx.HTTPError as exc:
            logger.warning("小夜Saya：萌战接口请求失败：%s", exc)
            yield event.plain_result("暂时读不到萌战数据：站点接口请求失败。")
        except Exception as exc:
            logger.warning("小夜Saya：命令失败：%s", exc)
            yield event.plain_result("读取萌战信息失败，请稍后再试。")

    def _strip_command(self, text: str) -> str:
        text = text.strip()
        for name in ("saya", "小夜", "萌战"):
            match = re.match(rf"^[/!！]?{re.escape(name)}(?:\s+|$)", text, re.IGNORECASE)
            if match:
                return text[match.end() :].strip()
        return text

    def _strip_annual_command(self, text: str) -> str:
        text = text.strip()
        match = re.match(r"^[/!！]?年报(?:\s+|$)", text)
        return text[match.end() :].strip() if match else text

    def _dispatch(self, data: dict[str, Any], raw: str) -> str:
        text = raw.strip()
        if not text:
            return self._overview(data)
        first, _, rest = text.partition(" ")
        token = first.strip()
        if token in {"帮助", "help", "?", "？"}:
            return HELP
        if token in {"状态", "status", "总览"}:
            return self._overview(data)
        if token in {"赛程", "schedule"}:
            return self._schedule(data)
        if token in {"查", "查询", "search"}:
            return self._search(data, rest.strip())
        stage = STAGE_ALIASES.get(token.lower()) or STAGE_ALIASES.get(token)
        if stage == "qualifier":
            return self._qualifier(data)
        if stage == "results":
            return self._results(data)
        if stage == "specials":
            return self._specials(data)
        if stage:
            return self._round(data, stage)
        return "没有这个命令。\n" + HELP

    # ------------------------------------------------------------ views
    def _overview(self, data: dict[str, Any]) -> str:
        edition = data.get("edition") or {}
        phase = PHASE_LABELS.get(_as_str(data.get("phase")), _as_str(data.get("phase")) or "未知")
        countdown = data.get("countdown") or {}
        stage_id = _as_str(countdown.get("stageId"))
        stage_name = self._stage_name(edition, stage_id)
        lines = [
            f"【{_as_str(edition.get('name')) or '萌战'}】",
            f"当前阶段：{phase}" + (f" · {stage_name}" if stage_name else ""),
        ]
        at = _parse_time(countdown.get("at"))
        if at:
            now = _parse_time(data.get("serverNow")) or datetime.now(TZ)
            left = (at - now).total_seconds()
            lines.append(f"{'距结束' if countdown.get('kind') == 'end' else '距开始'}：{_fmt_countdown(left)}（{_fmt_time(at)}）")

        tournament = data.get("tournament") or {}
        rounds = tournament.get("rounds") or []
        open_rounds = [r for r in rounds if _as_str(r.get("status")) == "open"]
        if open_rounds:
            lines.append("")
            lines.append("进行中的对阵：")
            for round_ in open_rounds:
                lines.append(f"{_as_str(round_.get('name')) or '本轮'}：")
                lines.extend(self._match_lines(round_, limit=3))
        elif tournament:
            status = _as_str(tournament.get("status")) or "等待赛程"
            lines.append(f"正赛：{status}")
            lines.append("用 /saya 32强、/saya 半决赛 等查看具体对阵。")

        open_specials = [
            item
            for item in (tournament.get("specials") or [])
            if _as_str(item.get("status")) == "open"
        ]
        if open_specials:
            lines.append("")
            lines.append("特别赛进行中：")
            for item in open_specials[:3]:
                lines.append(f"· {_as_str(item.get('title')) or '特别赛'}（{_as_str(item.get('stage'))}）")
                lines.append(f"  我的票数：{item.get('myCount', 0)}/{item.get('maxVotes', 0)}")
        return "\n".join(lines)

    def _schedule(self, data: dict[str, Any]) -> str:
        edition = data.get("edition") or {}
        stages = edition.get("stages") or []
        now = _parse_time(data.get("serverNow")) or datetime.now(TZ)
        lines = [f"【{_as_str(edition.get('name')) or '萌战'} · 赛程】"]
        for stage in stages:
            start = _parse_time(stage.get("start"))
            end = _parse_time(stage.get("end"))
            if end and now > end:
                state = "已结束"
            elif start and now < start:
                state = "未开始"
            else:
                state = "进行中"
            lines.append(f"{_as_str(stage.get('name')) or '阶段'}：{_fmt_time(stage.get('start'))} — {_fmt_time(stage.get('end'))}（{state}）")
            note = _as_str(stage.get("note"))
            if note:
                lines.append(f"  {note}")
        return "\n".join(lines)

    def _round(self, data: dict[str, Any], stage_id: str) -> str:
        tournament = data.get("tournament") or {}
        rounds = tournament.get("rounds") or []
        target_size = {"round-32": 16, "round-16": 8, "round-8": 4, "semi": 2, "final": 1}.get(stage_id)
        round_ = next((r for r in rounds if int(r.get("size") or 0) == target_size), None)
        if stage_id == "final":
            third = tournament.get("thirdPlace")
            final = round_
            if final or third:
                lines = ["【季军赛 · 总决赛】"]
                if third:
                    lines.append("季军赛：")
                    third_round = third if isinstance(third, dict) and third.get("matches") else {"matches": [third]}
                    lines.extend(self._match_lines(third_round, limit=1))
                if final:
                    lines.append("总决赛：")
                    lines.extend(self._match_lines(final, limit=2))
                return "\n".join(lines)
        if not round_:
            stage_name = self._stage_name(data.get("edition") or {}, stage_id) or stage_id
            return f"{stage_name}还没有生成对阵。"
        lines = [f"【{_as_str(round_.get('name')) or stage_id} · {_as_str(round_.get('status'))}】"]
        lines.extend(self._match_lines(round_, limit=16))
        return "\n".join(lines)

    def _match_lines(self, round_: dict[str, Any], limit: int = 8) -> list[str]:
        lines: list[str] = []
        for match in (round_.get("matches") or [])[:limit]:
            a = (match.get("a") or {}).get("character") or {}
            b = (match.get("b") or {}).get("character") or {}
            tally = match.get("tally") or {}
            left = _as_str(a.get("name")) or "待定"
            right = _as_str(b.get("name")) or "待定"
            score = f"{tally.get('a', 0)}:{tally.get('b', 0)}"
            if tally.get("abstain"):
                score += f"（弃权 {tally.get('abstain')}）"
            winner = _as_str(match.get("winnerId"))
            mark = ""
            if winner:
                mark = " · 胜：" + (_as_str(a.get("name")) if winner == _as_str(a.get("id")) else _as_str(b.get("name")))
            lines.append(f"{left} {score} {right} · {_as_str(match.get('status')) or '—'}{mark}")
        return lines

    def _qualifier(self, data: dict[str, Any]) -> str:
        qualifier = data.get("qualifier") or {}
        groups = qualifier.get("groups") or []
        if not groups:
            return "资格赛还没有生成。"
        lines = [f"【分组资格赛 · {_as_str(qualifier.get('status')) or '—'}】"]
        for group in groups:
            candidates = sorted(group.get("candidates") or [], key=lambda c: int(c.get("rank") or 999))
            names = [
                _as_str((c.get("character") or {}).get("name")) or "?"
                for c in candidates
                if c.get("qualified")
            ]
            line = f"{_as_str(group.get('name')) or '组'}：{' / '.join(names[:group.get('slots', 2)])}"
            lines.append(line)
        return "\n".join(lines)

    def _results(self, data: dict[str, Any]) -> str:
        tournament = data.get("tournament") or {}
        names = self._character_names(data)
        fields = [
            ("冠军", tournament.get("championId")),
            ("亚军", tournament.get("runnerUpId")),
            ("季军", tournament.get("thirdPlaceId")),
            ("第四名", tournament.get("fourthPlaceId")),
        ]
        lines = ["【萌战结果】"]
        if not any(value for _, value in fields):
            lines.append("结果尚未公布。")
        else:
            for label, value in fields:
                lines.append(f"{label}：{names.get(_as_str(value), '—')}")
        specials = tournament.get("specials") or []
        published = [item for item in specials if _as_str(item.get("status")) == "published"]
        if published:
            lines.append("")
            lines.append("特别赛结果：")
            for item in published:
                winner = _as_str(item.get("winner")) or "—"
                lines.append(f"· {_as_str(item.get('title')) or '特别赛'}：{winner}")
        return "\n".join(lines)

    def _specials(self, data: dict[str, Any]) -> str:
        tournament = data.get("tournament") or {}
        specials = tournament.get("specials") or []
        if not specials:
            return "当前没有特别赛事。"
        lines = ["【特别赛事】"]
        for item in specials:
            status = _as_str(item.get("status"))
            lines.append(f"{_as_str(item.get('title')) or '特别赛'} · {_as_str(item.get('stage'))} · {status}")
            ranking = item.get("ranking") or []
            if ranking:
                top = " / ".join(f"{entry.get('name')} {entry.get('votes', 0)}票" for entry in ranking[:3])
                lines.append(f"  {top}")
            if status == "published" and item.get("winner"):
                lines.append(f"  冠军：{item.get('winner')}")
        return "\n".join(lines)

    def _search(self, data: dict[str, Any], query: str) -> str:
        if not query:
            return "用法：/saya 查 角色名"
        terms = [term.lower() for term in re.split(r"\s+", query) if term]
        matches: list[tuple[str, str]] = []
        names = self._character_names(data)
        for character_id, name in names.items():
            if all(term in name.lower() for term in terms):
                matches.append((character_id, name))
        if not matches:
            return f"没有找到包含「{query}」的角色。"
        lines = [f"【搜索：{query}】"]
        for character_id, name in matches[:12]:
            lines.append(f"{name}（{character_id}）")
        if len(matches) > 12:
            lines.append(f"共 {len(matches)} 个，只显示前 12 个。")
        return "\n".join(lines)

    # ------------------------------------------------------------ helpers
    def _stage_name(self, edition: dict[str, Any], stage_id: str) -> str:
        for stage in edition.get("stages") or []:
            if _as_str(stage.get("id")) == stage_id:
                return _as_str(stage.get("name"))
        return ""

    def _character_names(self, data: dict[str, Any]) -> dict[str, str]:
        names: dict[str, str] = {}
        for nomination in data.get("nominations") or []:
            character = nomination.get("character") or {}
            if character.get("id"):
                names[_as_str(character.get("id"))] = _as_str(character.get("name"))
        for group in (data.get("qualifier") or {}).get("groups") or []:
            for candidate in group.get("candidates") or []:
                character = candidate.get("character") or {}
                if character.get("id"):
                    names[_as_str(character.get("id"))] = _as_str(character.get("name"))
        for round_ in (data.get("tournament") or {}).get("rounds") or []:
            for match in round_.get("matches") or []:
                for side in ("a", "b"):
                    character = (match.get(side) or {}).get("character") or {}
                    if character.get("id"):
                        names[_as_str(character.get("id"))] = _as_str(character.get("name"))
        return names
