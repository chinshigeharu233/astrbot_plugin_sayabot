# SayaBot 桥接（AstrBot 插件）

把 AstrBot 接到纺星（sayagal.top）的 Bot 桥接 API，支持 QQ 群与 QQ 官方机器人。

- QQ → 纺星：文字手记、论语单句（可带图）、星图投稿（必须带图）
- 纺星 → QQ：已公开内容自动推送、审核/举报等通知自动推送
- 所有新投稿强制进入审核，审核通过后才公开并发 XP / 星点
- 令牌只保存在 AstrBot 配置中，不写日志

> 站点侧建议 0.16.0-alpha.4 或更高版本；本插件版本 `v0.2.0`。

## 支持平台

- `aiocqhttp`：NapCat / OneBot v11
- `qq_official`：QQ 官方机器人（WebSocket）
- `qq_official_webhook`：QQ 官方机器人（Webhook）

QQ 官方机器人需要在 QQ 开放平台创建应用，并在 AstrBot 中配置 AppID / Secret；群聊主动推送要求机器人由群主加入群。官方适配器中的群/用户标识是 `group_openid` / 用户 openid，不是 QQ 群号或 QQ 号；`feed_targets` 请在 AstrBot 会话选择器中选择，不要手填 QQ 群号。

## 安装

1. 把整个 `astrbot_plugin_sayabot` 目录放到 AstrBot 的插件目录：

   ```text
   AstrBot/data/plugins/astrbot_plugin_sayabot/
   ```

2. 安装依赖（或在 AstrBot WebUI 的插件依赖中安装）：

   ```bash
   pip install -r requirements.txt
   ```

3. 在 AstrBot WebUI 中重载插件，打开「SayaBot 桥接」配置。

4. 在纺星管理中心 →「Bot 桥接」创建令牌：

   - 名称：例如 `astrbot-main`
   - 令牌所属的站内账号：建议单独建一个「纺星机器人」账号，不要用超级管理员
   - 复制一次性出现的 `fxb_...` 令牌，填入插件 `bot_token`

5. 配置 `site_url`、`bot_token`、允许的群/用户，保存并重载插件。

## 配置说明

| 配置 | 说明 |
| --- | --- |
| `site_url` | 站点地址，例如 `https://sayagal.top`，不要以 `/` 结尾 |
| `bot_token` | 管理中心签发的 `fxb_...` 令牌 |
| `allowed_groups` | 允许使用的群；OneBot 填 QQ 群号，官方机器人填 `group_openid`；留空表示所有群 |
| `allowed_users` | 允许使用的用户；OneBot 填 QQ 号，官方机器人填用户 openid；留空表示群内所有成员 |
| `allow_private` | 是否允许私聊投稿 |
| `enable_feed` | 自动推送已公开的新内容 |
| `feed_targets` | 推送目标会话，使用 AstrBot 的 UMO 选择器 |
| `feed_interval` | 内容拉取间隔，默认 300 秒 |
| `enable_notifications` | 自动推送全站通知 |
| `notification_targets` | 通知推送目标会话 |
| `enable_review_notify` | 有新待审内容时私发管理员 |
| `review_admin_qqs` | 额外接收审核消息的管理员；OneBot 填 QQ 号 |
| `review_interval` | 待审拉取间隔，默认 60 秒 |
| `request_timeout` | HTTP 请求超时 |
| `max_image_mb` | 图片最大体积，超过时自动压成 WebP |

第一次启动只记录 feed 游标，不会把历史内容全部刷屏；之后只推送审核通过的新内容。

## 命令

```text
/fx help
/fx status
/fx latest [1-8]
/fx mine [pending|approved|rejected]

/fx post 标题 | 正文 [| 分区] [| 评分]
/fx quote 角色 | 台词
/fx photo 标题 | 地点 | 纬度 | 经度 [| 感想]

/fx reviews
/fx approve post:ID [说明]
/fx reject post:ID 原因
```

示例：

```text
/fx post 第一次去秋叶原 | 今天逛了很多店，最喜欢的是……
/fx quote 小夜 | 今晚也在纺星等你。
/fx photo 海边合影 | 江之岛 | 35.299 | 139.480 | 风很大，但很开心。
```

- `/fx post` 的分区可写英文 key（`chat`、`review`、`pilgrimage`、`shop`、`life`、`guide`）或中文名；缺省用 `default_category`。
- `/fx quote` 可以同时发一张图片，作为论语配图。
- `/fx photo` 必须同时发一张图片；图片会自动压缩到 2 MB 以内的 WebP。
- 投稿人按发送者 QQ 对应的绑定账号归属；没有历史绑定的 QQ 会被拒绝。不传 QQ 的旧调用仍归 Bot 账号。

## 官方机器人注意事项

- 先在 QQ 开放平台配置好机器人，并在 AstrBot 中启用 `qq_official` / `qq_official_webhook` 适配器。
- 主动推送受官方配额与群权限限制；建议先用测试群验证 `feed_targets`。
- 官方平台的用户/群 ID 是 openid，`allowed_users` / `allowed_groups` / `review_admin_qqs` 中填 QQ 号不会匹配；需要按官方 ID 填写，或留空。
- 审核私发依赖管理员先在私聊中触发一次插件命令，让插件记录该管理员的 UMO。
- 当前版本官方适配器**优先支持 feed 转发**；投稿归属仍按站点 QQ 绑定，官方 openid 与 QQ 号的映射尚未完成，投稿/审核命令在官方适配器下可能不可用，后续版本再适配。

## 安全

- `bot_token` 是敏感配置，不要提交到 Git、截图或日志。
- 建议给机器人单独建一个普通站内账号，只授予必要的投稿权限。
- 不要使用超级管理员账号的令牌。

## 开发

```bash
python -m py_compile main.py
```

MIT License。
