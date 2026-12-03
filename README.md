# 小夜Saya

纺星萌战的只读 AstrBot 插件。命令 `/saya`，读取公开的 `https://sayagal.top/api/battle`，展示赛程、对阵、票数、特别赛和结果。

- **只读**：不投票、不投稿、不审核，不写入纺星。
- **不需要令牌**：不涉及 QQ 绑定，不保存用户身份、IP 或邮箱。
- **全平台可读**：OneBot（NapCat）和 QQ 官方机器人适配器均可使用；官方机器人无需额外配置主动消息权限。

## 安装

把仓库放入 AstrBot 的 `data/plugins/`（目录名保持 `astrbot_plugin_sayabot`），安装依赖并重启 AstrBot。

```bash
pip install -r requirements.txt
```

在 AstrBot 插件配置中确认站点地址（默认 `https://sayagal.top`）即可。

## 命令

| 命令 | 内容 |
| --- | --- |
| `/saya` | 当前阶段、倒计时、进行中的对阵与特别赛 |
| `/saya 赛程` | 完整赛程与阶段状态 |
| `/saya 资格赛` | 16 个小组的晋级角色 |
| `/saya 32强` | 32 强对阵与票数 |
| `/saya 16强` | 16 强对阵与票数 |
| `/saya 8强` | 8 强对阵与票数 |
| `/saya 半决赛` | 半决赛对阵与票数 |
| `/saya 决赛` | 季军赛与总决赛 |
| `/saya 结果` | 冠亚季军、四强、已公布特别赛 |
| `/saya 特别赛` | 特别赛事状态与票数榜 |
| `/saya 查 <名字>` | 搜索提名/对阵中的角色 |
| `/saya 帮助` | 命令说明 |

示例：

```text
/saya
/saya 半决赛
/saya 特别赛
/saya 查 空門
```

## 配置

- `site_url`：纺星站点地址，默认 `https://sayagal.top`。
- `request_timeout`：请求超时秒数，默认 15。
- `cache_seconds`：萌战数据缓存秒数，默认 12；设为 0 关闭。

## 说明

- 只读取公开接口；数据以站点当前公开状态为准。
- 票数为公开聚合结果，不展示投票人身份。
- 若站点暂时不可访问，插件只回复“暂时读不到萌战数据”，不会影响 AstrBot 其他功能。

## License

MIT
