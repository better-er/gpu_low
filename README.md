# GPU Low

监控远程服务器 GPU 利用率，低负载时通过 Windows 通知提醒并在托盘图标变色。

## 用法

```bash
# 默认 SSH 主机为 619
uv run gpu_low.py

# 指定 SSH 主机
uv run gpu_low.py --host your-server

# 自定义阈值（百分比）
uv run gpu_low.py --threshold 10 --duration 10 --cooldown 20
```

## 参数

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--host` | `619` | SSH 主机名或地址 |
| `--threshold` | `10` | 利用率和显存阈值（%） |
| `--duration` | `10` | 连续检测时间窗口（秒） |
| `--cooldown` | `30` | 同一 GPU 通知冷却时间（秒） |

## 功能

- 托盘颜色：GPU 满足低利用率 + 低显存条件时变蓝 (`#77BBDD`)，否则默认粉
- Windows 通知：GPU 持续低负载时弹出提示
