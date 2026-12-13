[English](README.en.md)

# QQ 机器人 × AI 一键接入

一个文件（`bot.py`）+ 一个 `.env`，把 QQ 官方机器人接到任意 OpenAI 兼容的大模型。
只依赖 `aiohttp`，手机（proot Ubuntu）上就能跑。

```
QQ 用户 @机器人 ──► QQ 开放平台网关(WS) ──► bot.py ──► 你的大模型 API ──► 回消息
```

## 你要准备三样东西

| 项目 | 在哪拿 | 长什么样 |
|---|---|---|
| `QQ_APP_ID` | 开放平台 → 你的机器人 → 开发设置 | `1020xxxxxx` |
| `QQ_CLIENT_SECRET` | 同一页，AppSecret（旁边「重置」可重新生成） | 32 位十六进制串 |
| `LLM_API_KEY` | DeepSeek / 月之暗面 / 硅基流动 等着陆页的 API Keys | `sk-...` |

## 三步上线

```bash
cd /root/qq-ai-bot
python3 setup_wizard.py     # 三项粘一次，剩下的它问
./start.sh                  # 先自检，通过了才上线
```

向导也接受一次性粘贴：`AppID Secret APIKey` 用空格隔开，顺序随便；
带标签更好：`appid=1020xxxx secret=xxxx key=sk-xxxx model=deepseek-chat`。

不想用向导就手动：`cp .env.example .env`，填前三项，再 `./start.sh`。

## 开放平台上还要点几下

1. **开发设置** → 复制 AppID / AppSecret（就是上面两项）。
2. **IP 白名单**：把服务器的出口 IP 加进去；家用宽带/手机网络是动态 IP，
   这一步留空或先跳过，机器人不对劲时优先回来看这里。
3. **功能配置 → 消息列表**：勾选 **群聊@机器人消息**、**单聊消息**（想用哪个勾哪个）。
   没勾的场景，事件根本不会推过来，表现是「@了没反应」。
4. **沙箱配置**：把测试群 / 测试号加进沙箱，未上线的机器人只能在沙箱里用。
5. **发布上线**：审核通过后，群主在群里「设置 → 群机器人 → 添加」才搜得到。

## 跑起来之后

在群里 @机器人 说话，或私聊机器人直接说话。内置指令：

| 指令 | 作用 |
|---|---|
| `/reset`（也可 `重置`、`清空对话`） | 清掉这个群/私聊的上下文 |
| `/help` | 用法说明 |
| `/ping` | 看看它在不在 |

上下文按「群 / 私聊」分开存，默认记 10 轮、2 小时过期，存在 `data/history.sqlite3`。

## 换成别的模型

`.env` 里改三行就行，`LLM_PROVIDER` 支持预设 `deepseek` / `moonshot` / `siliconflow` / `openai`；
中转或自建就写全：

```ini
LLM_PROVIDER=custom
LLM_BASE_URL=https://你的服务/v1
LLM_MODEL=模型名
LLM_API_KEY=sk-xxx
```

## 常用开关

| 变量 | 默认 | 说明 |
|---|---|---|
| `SYSTEM_PROMPT` | 简洁口语化 | 人格设定，决定它说话的风格 |
| `BOT_NAME` | AI助手 | 帮助信息里显示的名字 |
| `HISTORY_TURNS` | 10 | 记多少轮 |
| `MAX_CHUNK_CHARS` / `MAX_CHUNKS` | 900 / 3 | 长回答怎么分段 |
| `REPLY_COOLDOWN` | 1.0 | 同群两次回复最小间隔，防刷屏 |
| `ENABLE_GUILD` / `ENABLE_GROUP` / `ENABLE_C2C` | true | 场景开关 |
| `HEALTH_PORT` | 0 | 设成 8080 就有 `GET /health`，方便托管的探活 |
| `LOG_LEVEL` | INFO | 调 DEBUG 能看到心跳和原始事件 |

## 群里没 @ 也要接话？

官方 API 不推群里的普通消息，这条得靠第三方协议端，**有封号风险**，
单独写在 [RISK.md](RISK.md) 里，含实测做法和四道闸门。适配器是 `onebot.py`，默认关闭。

## 自测与排错

```bash
python3 bot.py --check        # 只验配置、鉴权、模型连通，不上线
python3 tests/test_e2e.py     # 全链路：假 QQ 平台 + 假模型，不需要真凭据
```

`--check` 和运行日志都会把 QQ 的返回码翻成人话，比如：

- `10004 机器人不存在` → AppID/Secret 不对
- `100016 AppSecret 不对` → 去开发设置重置
- `11244 该场景未开通` → 功能配置里没勾群聊/单聊
- `22009 被动回复窗口过期` → 用户发消息超过 5 分钟才回

## 后台常驻

```bash
./daemon.sh start     # 后台启动
./daemon.sh status    # 进程 + 内存 + 最近日志
./daemon.sh log       # 跟踪日志
./daemon.sh restart   # 改完 .env 用它生效
./daemon.sh stop      # 停止
```

pid 记在 `.bot.pid`，重复 start 不会起两个进程。
proot 里进程会随 App 回收，长期挂建议放服务器或路由器上跑。

## 本机现役配置

- 机器人：**大肥鱼**（AppID `你的AppID`）
- 模型：`deepseek-v4-flash-0731` @ `https://tokenrhythm.studio/v1`（约 1.5s 首字）
- 已开通场景：**私聊 + 群聊@**（频道事件位平台未开通，已在 `.env` 关掉 `ENABLE_GUILD`）
- 实测：私聊「你好」→ 4 秒内回复

如果哪天鉴权失败提示「会话失效」，多半是 intents 里带了平台没开的场景位；
`Gateway` 会自动降级重试，日志里会看到「事件订阅位被平台拒绝，降级为 XXX」。


---

# 服务器部署（推荐：24 小时不用管）

手机或电脑挂着，一关机或系统回收就断。放到 VPS 上才是长久方案。
这个项目**内存只要 43MB、CPU 2%**，最便宜的 1 核 1G 小鸡都够。

## 最快路径：一键脚本

买台 Ubuntu 22.04/24.04 的 VPS，把项目传上去，然后：

```bash
cd qq-ai-bot
sudo bash deploy.sh
```

脚本会做六件事：

1. 检查 Python ≥ 3.10
2. 建一个**无登录权限**的专用用户 `qqbot`
3. 复制文件到 `/opt/qq-ai-bot`（`.env` 权限设 600）
4. 用 venv 装依赖（失败自动回退系统 pip）
5. 写 systemd 服务，**崩溃 5 秒后自动重启**
6. 开机自启并验证

装完看状态：

```bash
systemctl status qq-ai-bot
journalctl -u qq-ai-bot -f        # 实时日志
```

## 为什么用 systemd 而不是 nohup

| | nohup | systemd |
|---|---|---|
| 崩溃自动重启 | ✗ | ✓（5 秒） |
| 开机自启 | ✗ | ✓ |
| 日志轮转 | 手动 | 自动 |
| 权限隔离 | ✗ | 专用用户 |

## 断线自愈

代码里有两层保护：

- **网关断线**：指数退避重连（3s → 60s），有 session_id 时恢复会话不丢消息
- **网关假死**：TCP 还连着但不推数据，2 分钟无任何帧就主动断开重连

服务器上的进程被 systemd 管着，进程级崩溃也能拉回来。

## 日志和健康检查

```bash
journalctl -u qq-ai-bot --since "1 hour ago"
journalctl -u qq-ai-bot -n 200 --no-pager
```

想加外部监控，`.env` 里设 `HEALTH_PORT=8080`，然后：

```bash
curl http://127.0.0.1:8080/health
# {"ok":true,"bot":"小鱼","model":"...","ts":...}
```

再挂个 cron 兜底（服务挂了或健康检查失败就重启）：

```bash
crontab -e
*/5 * * * * /opt/qq-ai-bot/healthcheck.sh >> /var/log/qqbot-health.log 2>&1
```

## 更新代码

```bash
# 本地改完传上去，或直接在服务器上改
systemctl restart qq-ai-bot
```

数据库在 `/opt/qq-ai-bot/data/history.sqlite3`，重启不影响。

## 不用了

```bash
systemctl disable --now qq-ai-bot
rm -rf /opt/qq-ai-bot /etc/systemd/system/qq-ai-bot.service
userdel -r qqbot
```

## 国内 VPS 注意

- QQ 网关在国内，**别买海外机**，延迟高还容易连不上
- 阿里云/腾讯云轻量最低配就够
- 记得在安全组**只放行必要端口**，这个项目不需要对外开放任何端口
