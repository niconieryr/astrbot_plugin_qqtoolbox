# QQ工具箱

让 AstrBot 在当前 QQ 会话中检索聊天记录、回看引用消息、查看用户头像。通过自然语言使用，模型自行决定何时调用工具。

| 你可以这样问 | 工具 | 能做什么 |
| --- | --- | --- |
| 「刚才谁提到了柠檬茶？把前后几句找出来。」 | `qq_history` | 查当前群或好友私聊，按关键词、发送者、北京时间筛选，向前翻页 |
| 「我引用的这条长消息写了什么？」 | `qq_message` | 读取当前引用或按真实 QQ 消息 ID 回看单条 |
| 「看看我 @ 的人用的什么头像。」 | `qq_avatar` | 将头像作为图片返回给当前模型，不自动发到聊天里 |

## 安装与配置

在 AstrBot WebUI 的插件管理中从仓库地址安装 `https://github.com/niconieryr/astrbot_plugin_qqtoolbox`。使用 Python 3.12+、AstrBot 4.30.5 至 4.30.x 和 aiocqhttp（OneBot v11）。按 [AstrBot 工具接口](https://docs.astrbot.app/dev/star/guides/ai/tools.html) 注册，需模型支持工具调用，看头像还需图像理解能力。

WebUI 中可分别开关群历史、私聊历史和头像，默认均开启。无需填写密钥。工具受 AstrBot 的插件和模型工具授权限制，不额外要求管理员权限。关闭插件的群历史开关不会改变 AstrBot 内置的本地群历史功能。

适配 SnowLuma 2.4.0。其他 OneBot 实现需要支持 `get_group_msg_history`、`get_friend_msg_history`、`get_msg` 和按需使用的 `get_group_member_list`。历史翻页依赖 `message_id` 锚点及 `reverse_order` 行为，历史接口并非所有 OneBot 实现均提供。

## 查询范围

- 历史查询固定使用触发事件的机器人账号和会话。不能指定其他群或私聊对象。单条回查同样核对会话。私聊中缺少接收方的机器人发言会被丢弃。
- `qq_history` 支持 `keyword`、`sender`、`since`、`until`、`limit`、`before_id`。起止时间包含边界，可用日期或精确到分、秒。内容关键词按字面匹配，发送者可用完整 QQ 号、昵称或群名片片段。
- 每次从最新消息或指定锚点向前扫描最多 3 页，每页请求 50 条。默认返回最近 20 条匹配项，最多 50 条，按从旧到新排列。查询时间只用于筛选已扫描的记录。空结果且有 `next_before_id` 时可继续向前查，漫游记录可能不完整。
- `before_id` 可用返回的 `next_before_id` 或 `reply`，不包含锚点。请保留消息 ID 的负号。AstrBot 本地群历史的编号仅用于本地记录。
- 列表内每条显示最多 800 字，长消息可用 `qq_message` 读至 12000 字。附件显示类型，图片、语音和视频不会随历史批量发给模型。
- 头像目标支持 `sender`、`mention`、`reply`、`bot`、纯数字 QQ 号，或群内的 `name:小林`。按名查找仅在当前群内精确匹配，遇到重名请用 @ 或 QQ 号。头像来自 QQ 头像服务，可能返回缓存或默认图，不能用于验证身份。

## 数据与权限

本插件只读，不发送 QQ 消息，不自行建立聊天记录库。工具结果会进入当前模型请求，AstrBot、其他插件和模型服务可能记录或缓存内容。按名查头像时在插件内匹配群成员，只把选中的头像和目标账号交给模型。请根据使用场景设置会话访问权限。

## 测试

在安装了依赖和 AstrBot 的隔离环境中，于插件目录运行 `python -m unittest discover -s tests -v`。测试使用模拟数据和本地生成的图片，不连接 QQ。
