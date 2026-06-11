import subprocess
import time
from collections import deque
from threading import Thread

import click
from PIL import Image
from loguru import logger
from pystray import Menu, MenuItem, Icon


# 托盘图标颜色状态（线程安全，通过属性访问）
_tray_icon: Icon | None = None
_tray_current_color: str = "#FF8899"
_tray_color_good = "#77BBDD"
_tray_color_default = "#FF8899"


def _set_tray_color(color: str):
    """如果颜色与当前不同，立即设置托盘图标颜色。"""
    global _tray_current_color
    if _tray_icon is None or color == _tray_current_color:
        return
    _tray_current_color = color
    _tray_icon.icon = Image.new("RGB", (16, 16), color=color)


def show_notification(program: str, title: str, message: str, silent: bool = False):
    """显示 Windows 通知，可选静音"""
    audio_tag = "" if silent else '<audio src="ms-winsoundevent:Notification.Default" />'
    ps_script = f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null

$template = @"
<toast>
    <visual>
        <binding template="ToastText02">
            <text id="1">{title}</text>
            <text id="2">{message}</text>
        </binding>
    </visual>
    {audio_tag}
</toast>
"@

$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($template)
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("{program}")
$notifier.Show($toast)
"""
    subprocess.run(
        ["powershell", "-Command", ps_script],
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def run_nvidia_smi(command: list, timeout: int = 10) -> str:
    """Execute the provided nvidia-smi SSH command and return stdout as a string.

    Raises RuntimeError on failure or timeout.
    """
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            text=True,
            check=True,
            timeout=timeout,
        )
        return result.stdout
    except subprocess.TimeoutExpired as e:
        logger.warning(f"nvidia-smi 命令超时 ({timeout}s): {e}")
        raise RuntimeError("nvidia-smi command timed out") from e
    except subprocess.CalledProcessError as e:
        logger.warning(f"nvidia-smi 命令失败: {e}")
        raise RuntimeError("nvidia-smi command failed") from e


def parse_nvidia_smi_util(output: str) -> list[float]:
    """Parse nvidia-smi CSV output (index, utilization.gpu) and return a list of GPU util floats.

    Lines that cannot be parsed are skipped with a debug log.
    """
    lines = output.strip().splitlines()
    utils: list[float] = []
    for line in lines:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            logger.debug(f"无法解析 nvidia-smi 行（跳过）: {line}")
            continue
        try:
            util = float(parts[1])
        except ValueError:
            logger.debug(f"无法将利用率转为 float（跳过）: {parts[1]}")
            continue
        utils.append(util)
    return utils


def query_gpu_mem_util(gpu_index: int, ssh_host: str) -> float | None:
    """查询指定 GPU 的当前显存占用百分比，失败返回 None。"""
    command = [
        "ssh", ssh_host, "nvidia-smi",
        f"--id={gpu_index}",
        "--query-gpu=memory.used,memory.total",
        "--format=csv,noheader,nounits",
    ]
    try:
        stdout = run_nvidia_smi(command)
    except RuntimeError:
        return None
    parts = [p.strip() for p in stdout.strip().split(",")]
    if len(parts) < 2:
        return None
    try:
        mem_used = float(parts[0])
        mem_total = float(parts[1])
        return mem_used / mem_total * 100.0 if mem_total > 0 else 0.0
    except (ValueError, ZeroDivisionError):
        return None


def monitor_low_gpu_utilization(ssh_host: str, threshold: float = 10.0, duration_seconds: int = 10, cooldown_seconds: int = 20) -> None:
    """
    持久监控 GPU 利用率，一旦任意 GPU 连续 duration_seconds 秒利用率低于 threshold，
    立即触发日志提示和 Windows 通知（20 秒内同一 GPU 最多通知一次）。

    :param ssh_host: SSH 主机名或地址
    :param threshold: 利用率阈值，默认 10.0%
    :param duration_seconds: 连续检测时间窗口（秒），默认 10 秒
    :param cooldown_seconds: 同一张 GPU 的通知冷却时间（秒），默认 20 秒
    """
    # 首次获取 GPU 数量
    command_util = ["ssh", ssh_host, "nvidia-smi", "--query-gpu=index,utilization.gpu", "--format=csv,noheader,nounits"]

    try:
        stdout = run_nvidia_smi(command_util)
    except RuntimeError:
        logger.error("首次运行 nvidia-smi 失败，退出监控")
        return

    utils = parse_nvidia_smi_util(stdout)
    if not utils:
        logger.error("未检测到任何 NVIDIA GPU，退出监控")
        return

    gpu_count = len(utils)
    util_windows: list[deque[float]] = [deque(maxlen=duration_seconds) for _ in range(gpu_count)]
    last_notified: dict[int, float] = {}  # GPU索引 -> 最近通知时间戳（Unix 时间戳）

    logger.info("通知器已初始化")

    logger.info(f"开始持久监控 {gpu_count} 张 GPU，连续 {duration_seconds} 秒利用率 < {threshold}% 即触发提示")

    while True:
        try:
            stdout = run_nvidia_smi(command_util)
        except RuntimeError:
            # 临时失败：记录并短暂退避后继续，同时恢复默认颜色
            _set_tray_color(_tray_color_default)
            logger.warning("获取 GPU 利用率失败，1 秒后重试")
            time.sleep(1.0)
            continue

        utils = parse_nvidia_smi_util(stdout)
        if not utils:
            _set_tray_color(_tray_color_default)
            logger.warning("解析到空的 nvidia-smi 输出，跳过本次采样")
            time.sleep(1.0)
            continue

        if len(utils) != gpu_count:
            logger.warning(f"GPU 数量变化（当前 {len(utils)}，原为 {gpu_count}），继续使用原配置")

        current_time = time.time()
        logger.debug(utils)

        # 检查是否有任意 GPU 满足双小于条件（利用率连续低于阈值 + 显存占用低于阈值）
        found = False

        for i, util in enumerate(utils):
            if i >= gpu_count:
                break
            util_windows[i].append(util)

            # 仅当窗口满时才检测是否连续低于阈值
            if len(util_windows[i]) == duration_seconds and all(u < threshold for u in util_windows[i]):
                # 利用率条件满足，查询显存占用
                mem_util = query_gpu_mem_util(i, ssh_host)
                if mem_util is not None and mem_util < threshold:
                    found = True
                    _set_tray_color(_tray_color_good)

                    # 检查是否在冷却期内
                    if i in last_notified and (current_time - last_notified[i]) < cooldown_seconds:
                        continue

                    # 触发通知与日志
                    util_list = list(util_windows[i])
                    logger.info(f"🍉 GPU {i} 连续 {duration_seconds} 秒利用率低于 {threshold}%（显存占用 {mem_util:.1f}%）：{util_list}")

                    # 始终尝试发送通知
                    show_notification(
                        program="🍉 GPU Monitor",
                        title="🍉 GPU 利用率低",
                        message=f"GPU {i} 连续 {duration_seconds} 秒利用率低于 {threshold}%（显存占用 {mem_util:.1f}%）：{util_list}",
                        silent=False,
                    )
                    logger.debug(f"已发送通知（GPU {i}）")

                    last_notified[i] = current_time  # 更新通知时间戳

        # 没有 GPU 满足条件时恢复默认色（短路，颜色没变时跳过）
        if not found:
            _set_tray_color(_tray_color_default)

        time.sleep(1.0)


def tray_main():
    global _tray_icon

    # 创建一个最小的图标（16x16 像素的纯色图）
    image = Image.new("RGB", (16, 16), color=_tray_color_default)

    # 定义托盘菜单（仅包含退出选项）
    menu = Menu(
        MenuItem("退出", lambda: icon.stop())
    )

    # 创建托盘图标实例
    icon = Icon("最小托盘", image, "最小托盘程序", menu)
    _tray_icon = icon

    # 启动托盘图标（阻塞主线程）
    logger.info("托盘图标已启动")
    icon.run()


def launch_tray_icon_in_thread() -> None:
    """
    在新线程中启动托盘图标主循环
    """
    tray_thread = Thread(target=tray_main, daemon=True)
    tray_thread.start()
    logger.info("托盘图标已启动于独立线程")


@click.command()
@click.option("--host", default="619", help="SSH 主机名或地址，用于连接 nvidia-smi")
@click.option("--threshold", default=10.0, type=float, help="利用率与显存阈值（百分比）")
@click.option("--duration", default=10, type=int, help="连续检测时间窗口（秒）")
@click.option("--cooldown", default=30, type=int, help="同一 GPU 通知冷却时间（秒）")
def main(host: str, threshold: float, duration: int, cooldown: int):
    launch_tray_icon_in_thread()
    monitor_low_gpu_utilization(
        ssh_host=host,
        threshold=threshold,
        duration_seconds=duration,
        cooldown_seconds=cooldown,
    )


if __name__ == "__main__":
    main()
